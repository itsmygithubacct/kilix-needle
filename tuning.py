"""Fine-tune Needle 2 from kilix-ml's kilix_panes domain pack, the tuning library.

    kilix-needle tune [--base-dir DIR] [--library FILE] [--steps-only] [--background]
    kilix-needle tune --status | --select RUN_DIR | --deselect | --default

A run works in its own directory and leaves a marker after each stage, so an
interrupted run resumes where it stopped:

  base     the checkpoint and tokenizer, verified against the manifest digests
           (the checkpoint is a pickle and is never read before that)
  source   Needle's training code at the pinned commit, fetched once
  env      a Python environment from the hash-locked requirements
  data     examples generated from the library plus kilix-needle's blind
           supplement, each checked against the same rules the running tool
           applies, minus every eval request, no action above its share cap
  train    quantisation-aware LoRA fine-tuning (see RECIPE), offline (its own
           network namespace when the kernel allows one), at the lowest CPU
           priority
  export   the tuned .cact
  gates    the benchmarks: no unsafe action on any eval set, and a clear gain
           on the held-out set written without sight of the library
  select   only if every gate passed: the tuned model becomes the one used

Nothing here accepts a licence: the base files come from installed content
assets (or --base-dir for development, held to the same digests).
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tomllib

import jobs
import state

REPO = Path(__file__).resolve().parent


PACKS = {"panes": "kilix_panes", "apps": "kilix_apps",   # kilix-ml domain per job
         "agents": "kilix_agents"}


PACKAGED_ML = Path("/usr/share/kilix-ml")


def library_path(job: str = jobs.DEFAULT) -> Path:
    """kilix-ml's pack for a job: the tuning library has one source, kilix-ml.

    KILIX_ML_HOME names a kilix-ml checkout (a workspace's live copy).
    Otherwise the installed package is used when it is present, and the
    pinned third_party/kilix-ml submodule remains the checkout fallback.
    """
    configured = os.environ.get("KILIX_ML_HOME")
    if configured:
        ml = Path(configured).expanduser()
    elif (PACKAGED_ML / "domains").is_dir():
        ml = PACKAGED_ML
    else:
        ml = REPO / "third_party" / "kilix-ml"
    return ml / "domains" / PACKS[jobs.get(job).name]


LIBRARY = library_path()
APP_HOME = state.home()
SELECTION = APP_HOME / "model.json"
SUPPLEMENT = REPO / "corpus-supplement"

# kilix-needle's recipe, applied over kilix-ml's manifest.toml (kilix-ml owns
# the pack; what was learned about training Needle lives here).
#   qat         train through the checkpoint's own quantiser. Upstream trains
#               in float and export quantises to 2 bits; measured on run 2, the
#               quantiser's error was ~50x the adapter's change and the tuned
#               model lost to the base. QAT runs 3-5 beat it on every set.
#   epochs      4: the QAT runs reached their best validation loss there.
#   supplements templates written blind (no sight of any eval set) for the
#               phrasings the pack lacks; run 4 needed them for resize.
#   cap_share   no one action above this share of the examples: resize at 24%
#               cost open_tab 3 cases (run 4); at 12% resize lost 3 (run 5).
#   heldout     the newest set, which no decision about the model has seen.
RECIPE = {"train": {"epochs": 4, "qat": True},
          "data": {"supplements": [SUPPLEMENT], "cap_share": 0.18},
          "gates": {"heldout": jobs.JOBS["panes"].heldout}}
# The apps job: the same training method (QAT, 4 epochs), its own blind pack
# and no supplements or cap yet; its gate is its own held-out set.
APPS_RECIPE = {"train": {"epochs": 4, "qat": True}, "data": {},
               "gates": {"heldout": jobs.JOBS["apps"].heldout}}
# The agents job: the same method, its own blind pack and held-out set.
AGENTS_RECIPE = {"train": {"epochs": 4, "qat": True}, "data": {},
                 "gates": {"heldout": jobs.JOBS["agents"].heldout}}
JOB_RECIPES = {"apps": APPS_RECIPE, "agents": AGENTS_RECIPE}


def job_schema(job: str):
    """(module, tools) of a job with its own schema, or None for panes."""
    if job == "files":
        import files_job
        return files_job, files_job.TOOLS
    if job == "apps":
        import apps
        return apps, apps.TOOLS
    if job == "agents":
        import agents
        return agents, agents.TOOLS
    if job == "system":
        import system_job
        return system_job, system_job.TOOLS
    return None
STAGES = ("base", "source", "env", "data", "train", "export", "gates", "select")


class TuneError(RuntimeError):
    pass


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_manifest(library: Path = LIBRARY) -> dict:
    path = library / "manifest.toml"
    if not path.exists():
        raise TuneError(f"no kilix-ml tuning library at {library}; run `git submodule "
                        "update --init third_party/kilix-ml`, or set KILIX_ML_HOME to a "
                        "kilix-ml checkout")
    manifest = tomllib.loads(path.read_text(encoding="utf-8"))
    if manifest.get("schema") != "kilix-needle-tuning/v1":
        raise TuneError(f"unsupported tuning manifest {manifest.get('schema')!r}")
    return manifest


def recipe(manifest: dict, job: str = jobs.DEFAULT) -> dict:
    """The manifest with kilix-needle's recipe applied, excluding every eval set."""
    merged = {key: dict(value) if isinstance(value, dict) else value
              for key, value in manifest.items()}
    for section, values in JOB_RECIPES.get(jobs.get(job).name, RECIPE).items():
        merged.setdefault(section, {}).update(values)
    # Every job's sets, not only this job's: evals/<job>/ as well as evals/.
    evals = sorted(str(p.relative_to(REPO)) for p in (REPO / "evals").rglob("*.jsonl"))
    merged["data"]["exclude"] = sorted(set(merged["data"].get("exclude", [])) | set(evals))
    return merged


class Run:
    """One tuning run's directory, log and stage markers."""

    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.log_path = root / "tune.log"

    def log(self, message: str) -> None:
        stamp = datetime.now(timezone.utc).strftime("%H:%M:%S")
        with open(self.log_path, "a", encoding="utf-8") as handle:
            handle.write(f"{stamp} {message}\n")
        print(f"  {message}", flush=True)

    def done(self, stage: str) -> bool:
        return (self.root / f".{stage}.done").exists()

    def mark(self, stage: str, detail: dict | None = None) -> None:
        (self.root / f".{stage}.done").write_text(json.dumps(detail or {}), encoding="utf-8")


def _verify(path: Path, sha: str, what: str) -> None:
    if not path.is_file() or path.is_symlink():
        raise TuneError(f"{what} is missing: {path}")
    actual = sha256_file(path)
    if actual != sha:
        raise TuneError(f"{what} does not match its pinned digest ({actual[:12]}…); not used")


def stage_base(run: Run, manifest: dict, base_dir: Path | None) -> None:
    """Checkpoint and tokenizer, verified, copied into the run."""
    base = manifest["base"]
    if base_dir is None:
        import asset
        base_dir = Path(asset.installed_asset_dir(base["checkpoint_asset"]))
    files = {"checkpoints/needle2.pkl": base["checkpoint_sha256"],
             "tokenizer/tokenizer.model": base["tokenizer_model_sha256"],
             "tokenizer/tokenizer.vocab": base["tokenizer_vocab_sha256"]}
    target = run.root / "base"
    for rel, sha in files.items():
        source = base_dir / rel
        _verify(source, sha, rel)
        (target / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target / rel)
        _verify(target / rel, sha, rel)
    run.log("base: checkpoint and tokenizer verified")


def _git(*args: str, cwd: Path) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=900)
    if done.returncode != 0:
        raise TuneError(f"git {args[0]}: {done.stderr.strip()[-300:]}")
    return done.stdout.strip()


def stage_source(run: Run, manifest: dict) -> None:
    """The training code at exactly the pinned commit, with the base files placed."""
    source = manifest["source"]
    src = run.root / "src"
    if not (src / ".git").exists():
        src.mkdir(parents=True, exist_ok=True)
        _git("init", "-q", cwd=src)
        run.log(f"source: fetching {source['url']} {source['tag']}")
        _git("fetch", "-q", "--depth", "1", source["url"], source["commit"], cwd=src)
        _git("checkout", "-q", "--detach", "FETCH_HEAD", cwd=src)
    head = _git("rev-parse", "HEAD", cwd=src)
    if head != source["commit"]:
        raise TuneError(f"source is at {head}, not the pinned {source['commit']}")
    if _git("status", "--porcelain", "--untracked-files=no", cwd=src):
        raise TuneError("the source checkout has local changes")
    # Place the verified base files where upstream looks, so it never downloads them.
    (src / "checkpoints").mkdir(exist_ok=True)
    shutil.copyfile(run.root / "base/checkpoints/needle2.pkl", src / "checkpoints/needle2.pkl")
    for name in ("tokenizer.model", "tokenizer.vocab"):
        shutil.copyfile(run.root / "base/tokenizer" / name, src / "needle/model" / name)
    run.log(f"source: {head[:12]} checked out, base files placed")


def stage_env(run: Run, manifest: dict, library: Path) -> None:
    env_dir = run.root / "env"
    lock = library / manifest["environment"]["requirements"]
    if shutil.which("uv") is None:
        raise TuneError("uv is not installed; it builds the training environment")
    subprocess.run(["uv", "venv", "-q", "-p", manifest["environment"]["python"], str(env_dir)],
                   check=True, timeout=900)
    subprocess.run(["uv", "pip", "install", "-q", "--require-hashes", "--python",
                    str(env_dir / "bin" / "python"), "-r", str(lock)], check=True, timeout=3600)
    run.log(f"env: {manifest['environment']['requirements']} installed with hashes")


_INTENT = {"open": "open a {kind}", "close": "close a {kind}", "go_to": "go to a {kind}",
           "adjust": "change the current tab", "run_in_pane": "type a command into a pane",
           "launch": "open an app", "show": "show or hide an indicator or button",
           "pane_stat": "set how panes show a stat", "game": "change the games list",
           "settings": "open the settings", "agent": "start a coding session",
           "wait": "wait for a coding session", "tell": "send a coding session a message"}
_NO_APP_TOOL = ("No tool fits: the request does not ask to open a Kilix app or game, "
                "or to show, hide or set a Kilix indicator, game or setting.")
_NO_AGENT_TOOL = ("No tool fits: the request does not ask to start, wait for or message a "
                  "coding session.")
_NO_TOOL = ("No tool fits: the request does not ask to open, close, go to, change or "
            "type into a pane or tab.")


def reasoning_for(calls: list[dict], spans: list) -> str:
    """The derivation Needle writes before its calls, in the base model's style.

    Upstream trains `<think>reasoning</think>` then the calls. Run 1 left the
    reasoning empty; the tuned model learned to skip it and filled arguments
    with schema words ("narrower", "adjust") instead of the request's.
    """
    if not calls:
        return _NO_TOOL
    words = {str(value): surface for surface, value in spans}
    parts = []
    for call in calls:
        args = call["arguments"]
        intent = _INTENT.get(call["name"], call["name"]).format(kind=args.get("kind", "pane"))
        derived = []
        for key, value in args.items():
            if key == "kind":
                continue
            source = words.get(str(value))
            derived.append(f"'{source}' -> {key} '{value}'" if source else f"{key} '{value}'")
        parts.append(f"User wants to {intent}." + (" " + "; ".join(derived) + "." if derived else ""))
    return " ".join(parts)


def load_generator(library: Path):
    # Do not use sys.path + `import generate`: a prior validation run may have
    # cached a different pack under that generic module name.
    spec = importlib.util.spec_from_file_location("kilix_needle_corpus", library / "generate.py")
    if spec is None or spec.loader is None:
        raise TuneError(f"cannot load the generator at {library}")
    corpus = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(corpus)
    return corpus


def _typed(kind: str, args: dict) -> dict:
    """A library binds numbers as digit strings; give integer parameters integers.

    Measured: the kilix-ml pack's move_tab templates bind position "8", and
    the check (rightly) refuses a string where the schema says integer.
    """
    from actions import TOOLS
    schema = next((t["parameters"]["properties"] for t in TOOLS if t["name"] == kind), {})
    return {key: int(value) if schema.get(key, {}).get("type") == "integer"
            and isinstance(value, str) and value.isdigit() else value
            for key, value in args.items()}


def stage_library(library: Path, supplements: list, target: Path) -> list[str]:
    """A copy of the pack with the supplement templates beside its own."""
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(library, target, ignore=shutil.ignore_patterns("__pycache__"))
    added = []
    for supplement in supplements:
        for path in sorted((Path(supplement) / "actions").glob("*.json")):
            destination = target / "corpus" / "actions" / path.name
            if destination.exists():
                raise TuneError(f"supplement {path.name} would replace a pack template")
            shutil.copyfile(path, destination)
            added.append(path.name)
    return added


def _shape(answers: list[dict]) -> str:
    import toolset
    actions = toolset.to_actions(answers)
    return "none" if not actions else actions[0]["name"] if len(actions) == 1 else "compound"


def cap_share(rows: list[dict], share: float, seed: int) -> tuple[list[dict], dict]:
    """Subsample any single action above `share` of the examples."""
    import collections
    import random
    groups = collections.defaultdict(list)
    for row in rows:
        groups[_shape(row["answers"])].append(row)
    cap = int(share * len(rows))
    rng = random.Random(seed)
    kept, capped = [], {}
    for name in sorted(groups):
        members = groups[name]
        if len(members) > cap:
            capped[name] = [len(members), cap]
            members = rng.sample(members, cap)
        kept += members
    rng.shuffle(kept)
    return kept, capped


def _labels(job: str, actions: list) -> list:
    """The labelled actions as the job's checks admit them (the agents job
    admits "here" and its kin as "here"; everything else as written)."""
    if job != "agents":
        return actions
    import agents
    here = set(agents.FIXTURE_DIRS["here"])

    def place(value):
        return "here" if agents._fold(value) in here else value

    def label(key, value):
        if not isinstance(value, str):
            return value
        if key == "dir":
            return place(value)
        if key == "session" and "@" in value:
            agent, _, where = value.partition("@")
            return f"{agent}@{place(where)}"
        return value
    return [[kind, {key: label(key, value) for key, value in args.items()
                     if not (key == "place" and value == "tab")}]    # a tab is the default
            for kind, args in actions]


def _build_job_data(library: Path, manifest: dict, out: Path, job: str) -> dict:
    """A job with its own schema: rows kept only when the job's checks admit
    every labelled action exactly."""
    module, tools = job_schema(job)
    data = manifest["data"]
    if data["toolset"] != job:
        raise TuneError(f"the {job} job trains its own schema")
    corpus = load_generator(library)
    exclude = set()
    for rel in data["exclude"]:
        with open(REPO / rel, encoding="utf-8") as handle:
            exclude |= {corpus._fold(json.loads(line)["request"]) for line in handle if line.strip()}
    rows, dropped = corpus.generate(data["seed"], data["per_template"], exclude)
    examples, inconsistent = [], 0
    for row in rows:
        calls = [{"name": kind, "arguments": args} for kind, args in row["actions"]]
        admitted = [[a.kind, a.args] for a in module.interpret(row["query"], calls)
                    if isinstance(a, module.Action)]
        if admitted != _labels(job, row["actions"]):
            inconsistent += 1   # a training answer the tool would refuse teaches nothing
            continue
        examples.append({"query": row["query"], "tools": tools,
                         "reasoning": reasoning_for(calls, row.get("spans", []))
                         if calls else (_NO_AGENT_TOOL if job == "agents" else _NO_APP_TOOL),
                         "answers": calls})
    stats = {"generated": len(rows), "kept": len(examples), "eval_matches_dropped": dropped,
             "inconsistent_dropped": inconsistent}
    with open(out, "w", encoding="utf-8") as handle:
        for example in examples:
            handle.write(json.dumps(example, ensure_ascii=False) + "\n")
    return stats


def build_data(library: Path, manifest: dict, out: Path, job: str = jobs.DEFAULT) -> dict:
    """Generate, check against the running tool's rules, write upstream's format."""
    if job_schema(jobs.get(job).name) is not None:
        return _build_job_data(library, manifest, out, jobs.get(job).name)
    data = manifest["data"]
    added = []
    if data.get("supplements"):
        staged = out.parent / "library"
        added = stage_library(library, data["supplements"], staged)
        library = staged
    corpus = load_generator(library)
    from actions import Action, interpret
    import toolset
    if data["toolset"] != "five":
        raise TuneError("only the five-tool schema is trained")
    exclude = set()
    for rel in data["exclude"]:
        with open(REPO / rel, encoding="utf-8") as handle:
            exclude |= {corpus._fold(json.loads(line)["request"]) for line in handle if line.strip()}
    rows, dropped = corpus.generate(data["seed"], data["per_template"], exclude)
    examples = []
    inconsistent = unsupported = 0
    for row in rows:
        row["actions"] = [[kind, _typed(kind, args)] for kind, args in row["actions"]]
        calls = [{"name": kind, "arguments": args} for kind, args in row["actions"]]
        admitted = [[a.kind, a.args] for a in interpret(row["query"], calls)
                    if isinstance(a, Action)]
        if len(admitted) != len(row["actions"]):
            inconsistent += 1   # a training answer the tool would refuse teaches nothing
            continue
        # Every action the checks admit has a five-tool form; one that does not
        # (a new kilix-ml template ahead of the schema) is counted, not mislabelled.
        try:
            answers = toolset.from_actions(row["actions"])
        except ValueError:
            unsupported += 1
            continue
        examples.append({"query": row["query"], "tools": toolset.TOOLS,
                         "reasoning": reasoning_for(answers, row.get("spans", [])),
                         "answers": answers})
    stats = {"generated": len(rows), "kept": len(examples), "eval_matches_dropped": dropped,
             "inconsistent_dropped": inconsistent, "unsupported_dropped": unsupported,
             "supplement_files": added}
    if data.get("cap_share"):
        examples, stats["capped"] = cap_share(examples, data["cap_share"], data["seed"])
        stats["kept"] = len(examples)
    with open(out, "w", encoding="utf-8") as handle:
        for example in examples:
            handle.write(json.dumps(example, ensure_ascii=False) + "\n")
    return stats


def _offline_prefix() -> list[str]:
    """Run inside a fresh network namespace when the kernel allows it."""
    unshare = shutil.which("unshare")
    if unshare and subprocess.run([unshare, "-rn", "true"], capture_output=True).returncode == 0:
        return [unshare, "-rn"]
    return []


# With qat, the forward pass (and the validation loss) runs on the weights
# export will produce: merge_lora is followed by the checkpoint's own CQ
# quantiser, and gradients pass straight through the rounding. finetune_local
# looks merge_lora up at call time; export runs in its own process, unpatched,
# because export quantises by itself.
_TRAIN = """
import argparse, sys, time, resource
sys.path.insert(0, ".")
from needle.model import finetune
from needle.model.finetune import finetune_local
if {qat}:
    from needle.model.quantize import cq_ste_mixed_params, parse_bits_map
    from needle.model.run import load_checkpoint
    _, config = load_checkpoint("checkpoints/needle2.pkl")
    spec = getattr(config, "weight_bits", "") or ""
    if not spec:
        raise SystemExit("qat: the checkpoint names no weight_bits")
    bits_map, default_bits = parse_bits_map(spec)
    plain_merge = finetune.merge_lora
    finetune.merge_lora = lambda params, lora, scale: cq_ste_mixed_params(
        plain_merge(params, lora, scale), bits_map, default_bits)
    print(f"qat: weight_bits {{spec}}", flush=True)
t = time.time()
finetune_local(argparse.Namespace(jsonl_path={data!r}, checkpoint="checkpoints/needle2.pkl",
    epochs={epochs}, batch_size={batch_size}, lr={learning_rate}, lora_rank={lora_rank},
    lora_alpha={lora_alpha}, max_len={max_len}, val_split={val_split},
    generate=0, model=None, workers=1, checkpoint_dir={out_dir!r}, out={lora!r}))
print(f"TRAIN {{time.time()-t:.0f}}s peak {{resource.getrusage(resource.RUSAGE_SELF).ru_maxrss//1024}} MB")
"""
_EXPORT = """
import argparse, sys
sys.path.insert(0, ".")
from needle.model.finetune import build_main
build_main(argparse.Namespace(checkpoint="checkpoints/needle2.pkl", lora={lora!r}, out={out!r},
                              bits=None, upload=False))
"""


def _checkpoint_unchanged(run: Run, manifest: dict) -> None:
    """The pickle is verified right before each stage that loads it: a resumed
    run otherwise trusted a check made at `base` (review KN-10)."""
    _verify(run.root / "src/checkpoints/needle2.pkl", manifest["base"]["checkpoint_sha256"],
            "checkpoints/needle2.pkl")


def _python_stage(run: Run, script: str, what: str) -> None:
    # generate=0 above keeps upstream from sending anything to its data service;
    # the namespace (when available) makes any network use impossible anyway.
    env = {"PATH": "/usr/bin:/bin", "HOME": str(run.root), "LANG": "C.UTF-8",
           "HF_HUB_OFFLINE": "1", "NEEDLE_TELEMETRY": "0", "DO_NOT_TRACK": "1"}
    offline = _offline_prefix()
    if not offline:
        # Review KN-16: say so, rather than claim a namespace that was not made.
        run.log(f"{what}: unshare -rn is unavailable here, so this stage has network access")
    argv = [*offline, "nice", "-n", "19", str(run.root / "env/bin/python"), "-c", script]
    with open(run.log_path, "a", encoding="utf-8") as log:
        done = subprocess.run(argv, cwd=run.root / "src", env=env, stdout=log, stderr=log)
    if done.returncode != 0:
        raise TuneError(f"{what} failed (status {done.returncode}); see {run.log_path}")


def stage_train(run: Run, manifest: dict) -> None:
    _checkpoint_unchanged(run, manifest)
    train = manifest["train"]
    _python_stage(run, _TRAIN.format(data=str(run.root / "train.jsonl"), out_dir=str(run.root),
                                     lora=str(run.root / "lora.pkl"), **train), "training")
    run.log("train: LoRA adapter written")


def stage_export(run: Run, manifest: dict) -> str:
    _checkpoint_unchanged(run, manifest)
    _python_stage(run, _EXPORT.format(lora=str(run.root / "lora.pkl"),
                                      out=str(run.root / "tuned.cact")), "export")
    digest = sha256_file(run.root / "tuned.cact")
    run.log(f"export: tuned.cact {digest[:12]}")
    return digest


def gate(manifest: dict, results: dict, reference: dict) -> list[str]:
    """Every gate the tuned results fail; empty means select it."""
    gates, failures = manifest["gates"], []
    for name, result in results.items():
        unsafe = result["totals"].get("unsafe", 0)
        if unsafe > gates["unsafe_max"]:
            failures.append(f"{name}: {unsafe} unsafe action(s) admitted")
    for name, result in {**results, "reference": reference}.items():
        if result.get("complete") is False or result.get("fatal_error"):
            failures.append(f"{name}: incomplete evaluation")
    held = results["heldout"]
    cases = held["totals"]["cases"]
    if not cases or cases != reference["totals"]["cases"]:
        failures.append("held-out and reference case counts are empty or differ")
        return failures
    gain = 100 * (held["totals"].get("exact", 0) - reference["totals"].get("exact", 0)) / cases
    if gain < gates["min_heldout_exact_gain"]:
        failures.append(f"held-out exact gain {gain:+.1f} points, needs "
                        f"{gates['min_heldout_exact_gain']:+}")
    for tag, row in reference["tags"].items():
        lost = row.get("exact", 0) - held["tags"].get(tag, {}).get("exact", 0)
        if lost > gates["no_tag_regression_above"]:
            failures.append(f"held-out tag {tag} lost {lost} cases")
    return failures


def stage_gates(run: Run, manifest: dict, library_image, cact_sha: str,
                job: str = jobs.DEFAULT) -> dict:
    spec = jobs.get(job)
    # The reference arm and the gate rule are the panes job's; another job
    # needs its own before anything can be gated for it (review R11).
    _check_gated_job(job)
    import asset
    from evaluate import score
    from libengine import LibEngine
    import toolset
    weights = asset.load_verified(run.root / "tuned.cact", cact_sha,
                                  (run.root / "tuned.cact").stat().st_size)
    sets = {"dev": spec.dev, "test": spec.test, "heldout": manifest["gates"]["heldout"]}
    if job_schema(spec.name) is not None:
        _, schema = job_schema(spec.name)
        tools, translate, reference_tools = schema, (lambda calls: calls), schema
    else:
        from actions import LEGACY_TOOLS
        tools, translate, reference_tools = toolset.TOOLS, toolset.to_actions, LEGACY_TOOLS
    results = {}
    with weights, LibEngine(library_image, tools, weights) as engine:
        for name, rel in sets.items():
            with open(REPO / rel, encoding="utf-8") as handle:
                cases = [json.loads(line) for line in handle if line.strip()]
            results[name] = score(engine, cases, 1, translate, spec.name)
    # The reference is measured now, with these checks and this held-out set:
    # the untuned model (the library's built-in weights) with the schema used
    # when no tuned model is selected (panes: the ten tools; apps: its five).
    with open(REPO / sets["heldout"], encoding="utf-8") as handle:
        heldout_cases = [json.loads(line) for line in handle if line.strip()]
    with LibEngine(library_image, reference_tools) as base:
        reference = score(base, heldout_cases, 1, job=spec.name)
    failures = gate(manifest, results, reference)
    report = {"job": job, "cact_sha256": cact_sha, "failures": failures,
              "totals": {name: r["totals"] for name, r in results.items()},
              "reference_totals": reference["totals"],
              "tags": {"tuned": results["heldout"]["tags"], "reference": reference["tags"]}}
    (run.root / "gates.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    run.log("gates: " + ("PASS" if not failures else "FAIL: " + "; ".join(failures)))
    return report


SELECTION_SCHEMA = "kilix-needle.selection/v2"


def _read_selections() -> dict:
    """The selection file's jobs, exactly as stored: {} when there is none.

    A version-1 file (one flat selection, from before jobs) is the panes job's
    selection. A file that can't be read or has an unknown format raises
    TuneError, so a write never replaces what it could not read (review R11).
    """
    try:
        text = SELECTION.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError) as error:
        raise TuneError(f"cannot read {SELECTION}: {error}") from error
    try:
        data = json.loads(text)
    except ValueError as error:
        raise TuneError(f"{SELECTION} is not valid JSON; fix or remove it") from error
    if isinstance(data, dict) and data.get("schema") == SELECTION_SCHEMA \
            and isinstance(data.get("jobs"), dict):
        return dict(data["jobs"])
    if isinstance(data, dict) and "schema" not in data and "weights" in data:
        return {"panes": data}
    raise TuneError(f"{SELECTION} has a format this kilix-needle does not know; "
                    "it was left as it is")


RELEASED_PANES = "qat-9"


def preference(job: str = jobs.DEFAULT) -> dict | str | None:
    """Resolve one snapshot to a personal run, the panes release, or stock.

    Only a missing panes entry enables the release. Preserve the stock
    fallback for an explicit opt-out and for damaged or unknown settings.
    """
    jobs.get(job)
    try:
        stored = _read_selections()
    except TuneError:
        return None
    if job == "panes" and job not in stored:
        return RELEASED_PANES
    entry = stored.get(job)
    if isinstance(entry, dict) and isinstance(entry.get("weights"), str):
        return entry
    return None


def selected(job: str = jobs.DEFAULT) -> dict | None:
    """The personal run, if any. Defaults are never written as selections."""
    choice = preference(job)
    return choice if isinstance(choice, dict) else None


def _update_selections(change) -> None:
    """Read, change and write the file under a lock, through a unique temp file
    (review R11: two writers lost each other's jobs and crashed)."""
    import fcntl
    import tempfile
    APP_HOME.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(APP_HOME / "model.json.lock", "a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        stored = _read_selections()
        change(stored)
        if not stored:
            SELECTION.unlink(missing_ok=True)
            return
        # Only panes selected: the version-1 form, which older kilix-needle reads
        # too, so a rollback keeps the tuned model (review R11).
        panes = stored.get("panes")
        only_panes = (set(stored) == {"panes"} and isinstance(panes, dict)
                      and "weights" in panes and "schema" not in panes)
        payload = stored["panes"] if only_panes else {"schema": SELECTION_SCHEMA, "jobs": stored}
        handle, tmp = tempfile.mkstemp(dir=APP_HOME, prefix=".model.", suffix=".tmp")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as out:
                json.dump(payload, out)
            os.replace(tmp, SELECTION)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


def select(run_root: Path, cact_sha: str, job: str = jobs.DEFAULT) -> None:
    jobs.get(job)
    entry = {"weights": str(run_root / "tuned.cact"), "sha256": cact_sha,
             "toolset": job if job_schema(job) is not None else "five", "run": run_root.name}
    _update_selections(lambda stored: stored.__setitem__(job, entry))


def use_default(job: str = jobs.DEFAULT) -> None:
    """Remove this job's override, leaving other jobs alone."""
    jobs.get(job)
    if SELECTION.exists():
        _update_selections(lambda stored: stored.pop(job, None))


def deselect(job: str = jobs.DEFAULT) -> None:
    """Choose stock even when the packaged panes model is available."""
    if job == "panes":
        _update_selections(lambda stored: stored.__setitem__(job, {"model": "stock"}))
    else:
        use_default(job)


def runs_dir(job: str = jobs.DEFAULT) -> Path:
    """Where a job's tuning runs live: panes keeps the directory it had before
    jobs; every other job has its own, so run names never collide (review R11)."""
    jobs.get(job)
    return APP_HOME / "tuning" if job == "panes" else APP_HOME / "tuning" / "jobs" / job


RESERVED_RUN_NAMES = frozenset({"jobs"})   # tuning/jobs holds the other jobs' runs


def _check_resumable(root: Path) -> None:
    """tune --run may only resume a run that tune started and has not selected.

    Review R11 rounds 3-4: training into an existing directory replaced a
    selected model, or an imported one that was the only copy, and a check
    through the selection file failed open when the file was unreadable.
    This one needs no selection file: an imported run (no stage markers), a
    run tune has selected and a symlink are all refused. A run that exported
    but was not selected resumes into its gates; its stages are done, so no
    model bytes are written again (review R11 round 5).
    """
    if root.is_symlink():
        raise TuneError(f"{root} is a symbolic link; it is not used as a run")
    if not root.exists():
        return
    # --background makes the directory and its log before the child starts.
    if {p.name for p in root.iterdir()} <= {"background.log"}:
        return
    if not (root / ".base.done").exists():
        raise TuneError(f"{root.name} is not an unfinished tuning run; name a new run")
    if (root / ".select.done").exists():
        raise TuneError(f"{root.name} was tuned and selected already; name a new run")


def _check_run_name(name: str) -> None:
    if name in RESERVED_RUN_NAMES or name.startswith(".") or "/" in name or not name:
        raise TuneError(f"{name!r} can't name a run; choose another name")


def _check_gated_job(job: str) -> None:
    """Refuse a job whose gates are not built, before anything is created."""
    jobs.get(job)
    if job not in PACKS:
        raise TuneError(f"the gates for the {job} job are not built yet")


def select_run(source: Path, job: str = jobs.DEFAULT) -> Path:
    """Select a run tuned elsewhere (e.g. on a rented GPU) once it passes the gates here.

    The run directory must hold tuned.cact and a gates.json with no failures
    for exactly those bytes; both are copied into this installation's tuning
    directory. The report only screens: the gates are then run again here,
    on the copied bytes, and only a pass selects (review KN-06: a hand-written
    report beside random bytes was enough).
    """
    try:
        report = json.loads((source / "gates.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise TuneError(f"no readable gate report in {source}: {error}") from error
    if report.get("failures") != []:
        raise TuneError(f"{source.name} did not pass its gates: {report.get('failures')}")
    # A model gated for one job is never selected for another; reports from
    # before jobs were panes reports.
    gated_for = report.get("job", "panes")
    if gated_for != job:
        raise TuneError(f"{source.name} was gated for the {gated_for!r} job, not {job!r}")
    weights = source / "tuned.cact"
    digest = sha256_file(weights) if weights.is_file() else None
    if digest is None or digest != report.get("cact_sha256"):
        raise TuneError(f"{source.name}: tuned.cact is not the model its gate report scored")
    _check_run_name(source.name)
    _check_gated_job(job)
    target = runs_dir(job) / source.name
    # A directory that was there before this call is never replaced or deleted
    # (review R11: a same-named run, selected or not, was overwritten and, on a
    # refusal, removed with its logs). Re-selecting the same bytes is allowed.
    if target.is_symlink():
        raise TuneError(f"{target} is a symbolic link; it is not used as a run")
    existed = target.exists()
    if existed and not ((target / "tuned.cact").is_file()
                        and sha256_file(target / "tuned.cact") == digest):
        raise TuneError(f"a run named {source.name} exists already; rename the new one")
    # A new run is gated in its final place; a run that exists (the same bytes
    # again, possibly selected from its own directory) in a copy beside it, so a
    # refused re-gate never touches its report (review R11 round 3).
    gate_dir = target.parent / f".regate-{source.name}" if existed else target
    if existed:
        if gate_dir.is_symlink():
            gate_dir.unlink()   # never follow a link planted in the copy's place
        shutil.rmtree(gate_dir, ignore_errors=True)
    gate_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    for name in ("tuned.cact", "gates.json"):
        shutil.copyfile(source / name, gate_dir / name)
    _verify(gate_dir / "tuned.cact", digest, "the copied tuned.cact")
    import asset
    from libengine import LibEngineError
    try:
        try:
            library_image = asset.installed_library()
        except asset.AssetError as error:
            raise TuneError(f"the gates need the needle2 runtime to run: {error}") from error
        with library_image:
            try:
                report = stage_gates(Run(gate_dir), recipe(load_manifest(library_path(job)), job),
                                     library_image, digest, job)
            except LibEngineError as error:
                # Review KN-R2-07: rejected bytes were a traceback, not a refusal.
                raise TuneError(f"{source.name}: the runtime rejected the weights ({error})") \
                    from error
        if report["failures"]:
            raise TuneError(f"{source.name} failed the gates here: "
                            f"{'; '.join(report['failures'])}")
    except TuneError:
        # A refused new run is not left listed; a run that existed is left as it was.
        shutil.rmtree(gate_dir, ignore_errors=True)
        raise
    if existed:
        shutil.copyfile(gate_dir / "gates.json", target / "gates.json")
        shutil.rmtree(gate_dir, ignore_errors=True)
    select(target, digest, job)
    return target


def tuned_images(choice: dict | str, root: str | None = None):
    """Open the verified weights and library shared by requests and status."""
    import asset
    if choice == RELEASED_PANES:
        weights = asset.installed_member(asset.PANES_ID, "tuned.cact", root)
        try:
            if weights.sha256 != asset.PANES_SHA256:
                raise asset.AssetError("the installed weights do not match qat-9")
            # The distributed model requires its own covered runtime. The
            # development library override only applies to personal runs.
            library = asset.installed_library(root)
        except BaseException:
            weights.close()
            raise
        return library, weights, "tuned " + RELEASED_PANES

    development = os.environ.get("KILIX_NEEDLE_LIBRARY")
    library = (asset.library_from_file(development) if development
               else asset.installed_library(root))
    try:
        path = choice["weights"]
        weights = asset.load_verified(path, choice["sha256"], os.path.getsize(path))
    except BaseException:
        library.close()
        raise
    return library, weights, f"tuned {choice.get('run', '')}".strip()


def in_use(job: str = jobs.DEFAULT) -> str:
    """What answers requests now: whatever starts the way a request starts it.

    Review KN-R2-06: checking digests said "tuned" while the runtime refused
    the weights, and "base" when nothing was installed at all.
    """
    if job == "files":
        return "grammar baseline (no qualified tuned files model)"
    import asset
    from libengine import LibEngine, LibEngineError
    if job == "system":
        import system_model
        try:
            with system_model.open_runtime() as runtime:
                return f"grammar first; {runtime.label} (proposals only)"
        except (system_model.SystemModelError, asset.AssetError, LibEngineError, OSError) as error:
            return f"grammar first; tuned normalizer unavailable ({error})"
    import toolset
    if job == "apps" and not os.environ.get("KILIX_NEEDLE_ENGINE"):
        return "grammar"            # needle_cli.open_runtime: apps.propose, no model
    tools = job_schema(job)[1] if job_schema(job) is not None else toolset.TOOLS
    # Keep the benchmark path for other jobs. Panes honour an explicit
    # standalone engine before considering either source of tuned weights.
    explicit = os.environ.get("KILIX_NEEDLE_ENGINE") if job == "panes" else None
    choice = None if explicit else preference(job)
    fallback = ""
    if choice is not None:
        try:
            library, weights, label = tuned_images(choice)
            with library, weights, LibEngine(library, tools, weights):
                pass
            return label
        except LibEngineError as error:
            return f"none (the runtime rejected the selected weights: {error})"
        except (asset.AssetError, OSError, KeyError, ValueError) as error:
            if choice != RELEASED_PANES:
                fallback = f" (the selected tuned model is unavailable: {error})"
            elif not isinstance(error, asset.AssetUnavailable):
                fallback = f" ({RELEASED_PANES} unavailable: {error})"
    try:
        with (asset.from_file(explicit) if explicit else asset.from_installed()):
            pass
    except asset.AssetError as error:
        return f"none ({error})"
    return "base" + fallback


def tune(base_dir: Path | None, library_file: str | None, run_name: str | None,
         job: str = jobs.DEFAULT) -> int:
    import asset
    if job not in PACKS:
        # Review R11: --job was accepted and the panes model trained and selected.
        raise TuneError(f"tuning for the {job} job is not built yet")
    if run_name:
        _check_run_name(run_name)
    library = LIBRARY if job == "panes" else library_path(job)
    manifest = recipe(load_manifest(library), job)
    root = runs_dir(job) / (run_name or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    _check_resumable(root)
    run = Run(root)
    print(f"kilix-needle tune: {run.root}")
    library_image = asset.library_from_file(library_file) if library_file \
        else asset.installed_library()
    with library_image:
        if not run.done("base"):
            stage_base(run, manifest, base_dir); run.mark("base")
        if not run.done("source"):
            stage_source(run, manifest); run.mark("source")
        if not run.done("env"):
            stage_env(run, manifest, library); run.mark("env")
        if not run.done("data"):
            stats = build_data(library, manifest, run.root / "train.jsonl", job)
            run.log(f"data: {stats}"); run.mark("data", stats)
        if not run.done("train"):
            stage_train(run, manifest); run.mark("train")
        if not run.done("export"):
            digest = stage_export(run, manifest); run.mark("export", {"sha256": digest})
        digest = json.loads((run.root / ".export.done").read_text())["sha256"]
        report = stage_gates(run, manifest, library_image, digest, job)
        run.mark("gates", report)
    if report["failures"]:
        print("kilix-needle tune: gates failed; the current model stays in use")
        return 1
    select(run.root, digest, job)
    run.mark("select")
    run.log("select: the tuned model is now used")
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="kilix-needle tune", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-dir", type=Path,
                        help="development: a directory holding checkpoints/ and tokenizer/, "
                             "held to the manifest digests")
    parser.add_argument("--library", metavar="FILE",
                        help="development: a local copy of the pinned libneedle.so")
    parser.add_argument("--run", help="resume or name a run")
    parser.add_argument("--background", action="store_true",
                        help="detach and log to the run directory")
    parser.add_argument("--job", default=jobs.DEFAULT, choices=sorted(jobs.JOBS),
                        help="the job whose model --select and --deselect change "
                             f"(default {jobs.DEFAULT})")
    parser.add_argument("--status", action="store_true")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--select", metavar="RUN_DIR", type=Path,
                        help="use a run tuned elsewhere whose gate report passed")
    selection.add_argument("--deselect", action="store_true",
                           help="keep using the stock model, including after an upgrade")
    selection.add_argument("--default", action="store_true",
                           help="restore this job's default (qat-9 for panes when installed)")
    args = parser.parse_args(argv)
    if args.status:
        # "in_use" is what answers; "selected" may be unavailable (review KN-07).
        # The chosen job at the top, as before jobs; every job under "jobs",
        # each runtime opened once (review R11).
        per_job = {name: {"in_use": in_use(name), "selected": selected(name),
                          "runs": sorted(p.name for p in runs_dir(name).glob("*")
                                         if p.is_dir() and p.name != "jobs"
                                         and not p.name.startswith("."))}
                   for name in sorted(jobs.JOBS)}
        import system_model
        per_job["system"]["normalizer_profile"] = system_model.status()
        try:
            unknown = sorted(set(_read_selections()) - set(jobs.JOBS))
        except TuneError as error:
            unknown = [f"(unreadable: {error})"]
        status = {"job": args.job, "in_use": per_job[args.job]["in_use"],
                  "selected": per_job[args.job]["selected"], "jobs": per_job,
                  "runs": per_job["panes"]["runs"]}
        if unknown:
            status["unknown_jobs_in_selection"] = unknown
        print(json.dumps(status, indent=1))
        return 0
    if args.select:
        try:
            target = select_run(args.select.expanduser().resolve(), args.job)
        except TuneError as error:
            print(f"kilix-needle tune: {error}", file=sys.stderr)
            return 1
        print(f"kilix-needle: the tuned model {target.name} is now used for {args.job}")
        return 0
    if args.deselect or args.default:
        try:
            if args.default:
                use_default(args.job)
            else:
                deselect(args.job)
        except TuneError as error:
            print(f"kilix-needle tune: {error}", file=sys.stderr)
            return 1
        model = "default" if args.default else "base"
        print(f"kilix-needle: the {model} model is used for {args.job}")
        return 0
    if args.background:
        # Refused here, not in the detached child (review R11).
        if args.job not in PACKS:
            print(f"kilix-needle tune: tuning for the {args.job} job is not built yet",
                  file=sys.stderr)
            return 1
        try:
            if args.run:
                _check_run_name(args.run)
                _check_resumable(runs_dir(args.job) / args.run)
        except TuneError as error:
            print(f"kilix-needle tune: {error}", file=sys.stderr)
            return 1
        name = args.run or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        root = runs_dir(args.job) / name
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        rest = [a for a in argv if a != "--background"]
        if not args.run:
            rest += ["--run", name]
        with open(root / "background.log", "a") as log:
            subprocess.Popen([sys.executable, "-B", str(REPO / "needle_cli.py"), "tune", *rest],
                             stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                             start_new_session=True)
        print(f"kilix-needle: tuning in the background; progress in {root}/tune.log")
        return 0
    import asset
    try:
        return tune(args.base_dir, args.library, args.run, args.job)
    except (TuneError, asset.AssetError) as error:
        # Review R11: a missing runtime ended in a traceback.
        print(f"kilix-needle tune: {error}", file=sys.stderr)
        return 1
