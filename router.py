"""Which kilix-needle job a request belongs to.

The router reads only the request text: no pane, file or process state goes
into it, and it never runs anything. Two stages live here:

- Stage 0, exact claims: each deterministic grammar is asked whether it reads
  the whole request (claims). Exactly one claim routes there, unless the
  classifier below is sure of a different job; then the two are unsure.
- Stage 1, the owned linear classifier: word 1-2-grams and within-word
  character 3-5-grams, log-TF x IDF, L2-normalised, scored by a multinomial
  logistic regression trained by router_train.py. The top job routes when its
  probability clears the frozen threshold.

Anything else is unsure. The caller (ask.py) then asks the candidate jobs'
plans (stage 2) or the person. A router failure is unsure, never a guess.

The artifact is router-model/router.json, checked in with its training-data
manifest (router-model/manifest.json) and reproduced by router_train.py.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import math
from pathlib import Path
import re
import unicodedata

# The jobs' grammars reach about 500 distinct patterns through re's module
# cache in a run of routes, and re keeps 512: each route evicted patterns the
# next one needed and compiled them again (route p95 6.1 ms against 4.4 ms with
# room for them). This only raises the ceiling.
re._MAXCACHE = max(getattr(re, "_MAXCACHE", 0), 2048)

LABELS = ("panes", "apps", "agents", "files", "system", "logs", "tmux", "pty", "desktop", "none")
# Jobs `ask` runs. The others are only named, with their explicit command and
# tools: tmux needs a socket, logs takes structured arguments, and the pty and
# desktop MCP tools are opt-in, so a routed request must not reach them.
RUNS = ("panes", "apps", "agents", "files", "system")
NAMED = {
    "logs": ("kilix-needle logs", "kilix_logs_read",
             "read or search one recorded pane session or agent session log"),
    "tmux": ("kilix-needle tmux --socket /abs/socket", "kilix_tmux_plan / kilix_tmux_act",
             "tmux sessions on an explicit private socket"),
    "pty": ("kilix-needle pty", "kilix_pty_read / kilix_pty_plan / kilix_pty_act (kilix-needle mcp --tools pty)",
            "persistent pane sessions by exact ID"),
    "desktop": ("kilix-needle desktop", "kilix_desktop_read / plan / act (kilix-needle mcp --tools desktop)",
                "X11 windows, pointer, keyboard and scrolling outside Kilix"),
}
MODEL_DIR = Path(__file__).resolve().parent / "router-model"
MAX_CHARS = 4000
_WORD = re.compile(r"[a-z0-9]+|[^\sa-z0-9]")
_LOG_SEARCH = re.compile(
    r"""search\s+the\s+(?:session\s+in|transcript\s+of)\s+pane\s+([0-9]{1,256})\s+for\s+(?:"([^"]+)"|'([^']+)')[?.]?""",
    re.IGNORECASE)


def log_search(text: str) -> tuple[str, str] | None:
    """The pane and literal query of the structured search handoff."""
    if isinstance(text, str) and len(text) <= MAX_CHARS:
        match = _LOG_SEARCH.fullmatch(text.strip())
        if match:
            from needle_logs.query import MAX_QUERY
            term = match[2] or match[3]
            if len(term) <= MAX_QUERY and term.isprintable() and re.search(r"[^\W_]", term):
                return match[1], term
    return None


def norm(text: str) -> str:
    return " ".join(str(text).lower().split())


def features(text: str) -> dict:
    """Counts of w:WORD, b:WORD WORD and c:3-5 letters of a space-padded word."""
    words = _WORD.findall(norm(text)[:MAX_CHARS])
    feats: dict = {}
    for i, word in enumerate(words):
        feats["w:" + word] = feats.get("w:" + word, 0) + 1
        if i:
            key = "b:" + words[i - 1] + " " + word
            feats[key] = feats.get(key, 0) + 1
    for word in words:
        padded = f" {word} "
        for n in (3, 4, 5):
            for j in range(max(1, len(padded) - n + 1)):
                key = "c:" + padded[j:j + n]
                feats[key] = feats.get(key, 0) + 1
    return feats


class RouterError(Exception):
    """The artifact is missing, altered or malformed."""


class Model:
    """The checked-in artifact: labels, IDF, per-feature weights, bias, threshold."""

    def __init__(self, data: dict):
        try:
            self.labels = tuple(data["labels"])
            self.idf = data["idf"]
            self.weights = data["weights"]
            self.bias = list(data["bias"])
            self.threshold = float(data["threshold"])
        except (KeyError, TypeError, ValueError) as error:
            raise RouterError(f"malformed router artifact: {error}") from None
        if self.labels != LABELS or len(self.bias) != len(LABELS) or not 0 < self.threshold < 1:
            raise RouterError("router artifact labels, bias or threshold do not match this code")

    @classmethod
    def load(cls, directory: Path | None = None) -> "Model":
        """Read the artifact and check it against the digest its manifest records."""
        directory = MODEL_DIR if directory is None else directory
        try:
            raw = (directory / "router.json").read_bytes()
            manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise RouterError(f"router artifact unavailable: {error}") from None
        if hashlib.sha256(raw).hexdigest() != manifest.get("artifact", {}).get("sha256"):
            raise RouterError("router.json does not match the digest in manifest.json")
        try:
            return cls(json.loads(raw))
        except ValueError as error:
            raise RouterError(f"malformed router artifact: {error}") from None

    def vector(self, text: str) -> dict:
        cols = {}
        for key, count in features(text).items():
            idf = self.idf.get(key)
            if idf is not None:
                cols[key] = (1.0 + math.log(count)) * idf
        length = math.sqrt(sum(v * v for v in cols.values())) or 1.0
        return {key: value / length for key, value in cols.items()}

    def scores(self, text: str) -> list:
        z = list(self.bias)
        for key, value in self.vector(text).items():
            row = self.weights.get(key)
            if row:
                for k, w in enumerate(row):
                    z[k] += value * w
        top = max(z)
        e = [math.exp(v - top) for v in z]
        total = sum(e)
        return [v / total for v in e]

    def rank(self, text: str) -> list:
        """[(label, probability)], most likely first; ties keep label order."""
        p = self.scores(text)
        return sorted(zip(self.labels, p), key=lambda pair: -pair[1])

    def explain(self, text: str, job: str, n: int = 8) -> list:
        """The features that pushed `job` up most, as [(feature, contribution)]."""
        k = self.labels.index(job)
        parts = [(key, value * self.weights[key][k]) for key, value in self.vector(text).items()
                 if key in self.weights]
        return sorted(parts, key=lambda pair: -pair[1])[:n]


_model: Model | None = None


def model() -> Model | None:
    global _model
    if _model is None:
        if not MODEL_DIR.exists() and (MODEL_DIR.parent / "router-grammar-only").is_file():
            return None
        _model = Model.load()
    return _model


def _claims_panes(text):
    from actions import inventory_unit
    import panes_exact
    return inventory_unit(text) is not None or panes_exact.admitted(text) is not None


def _claims_agents(text):
    import agents
    return bool(agents.exact_calls(text))


_apps_index: dict | None = None
_NAME_WORD = re.compile(r"\w+")


def _apps_named(plain: str) -> list:
    """The candidate calls, in order, one of whose objects the request names as
    whole words. A name can only be found where its first word is one of the
    request's words, so only those names are searched for."""
    import apps
    global _apps_index
    if _apps_index is None:
        index = {}
        for number, call in enumerate(apps.CANDIDATE_CALLS):
            for name in apps._object_names(call):
                first = _NAME_WORD.match(name)
                index.setdefault(first[0] if first else "", []).append(
                    (number, name, re.compile(rf"(?<![\w]){re.escape(name)}(?![\w])")))
        _apps_index = index
    words = set(_NAME_WORD.findall(plain)) | {""}
    numbers = {number for word in words for number, name, pattern in _apps_index.get(word, ())
               if name in plain and pattern.search(plain)}
    return [apps.CANDIDATE_CALLS[number] for number in sorted(numbers)]


# The last reading, kept for the contest that follows a claim: apps.py reads
# nothing but the request's text, so the same text always reads the same.
_apps_last: tuple = (None, None)     # (text, result)


def _apps_admitted(text):
    """apps.propose's reading and admitted actions, asking only the calls whose
    object the request names: (reading, [(order, call, action)]).

    propose tries all ~130 candidate calls, compiling patterns per request
    (8-50 ms); a call is admitted only for a request that names its object, so
    the others are skipped here. tests/test_router.py checks this against
    propose and interpret on the spent apps requests."""
    global _apps_last
    last_text, last = _apps_last         # one tuple: its text and reading agree
    if last_text == text:
        return last
    result = _apps_reading(text)
    _apps_last = (text, result)
    return result                        # not _apps_last[1], which another caller may replace


def _apps_reading(text):
    import apps
    if len(str(text)) > apps.MAX_REQUEST:
        return None, []
    named = _apps_named(apps._plain_words(text))
    if not named:
        return None, []
    reading = apps._read(text, widen=True)
    if reading.refusal:
        return reading, []
    admitted = []
    for call in named:
        if reading.way and call["name"] != "settings":
            continue
        action = apps._admit(call["name"], call["arguments"], reading)
        if isinstance(action, apps.Action):
            admitted.append((apps._order(reading, action, call), call, action))
    return reading, sorted(admitted, key=lambda entry: entry[0])


def _apps_calls(text):
    """The calls apps.propose would return, when it supports any."""
    return [call for _order, call, _action in _apps_admitted(text)[1]]


def catalog_calls(text):
    """One unambiguous catalog instruction, accounting for the entire input."""
    import apps
    calls = _apps_calls(text)
    actions = apps.interpret(text, calls)
    if (len(actions) == 1 and isinstance(actions[0], apps.Action)
            and apps.explicit(text, actions[0])):
        return calls
    return []


def _claims_apps(text):
    """The apps job's exact controls (audio, music, voice, text size) read it, or
    its launch and settings calls are all admitted and no clause they leave
    unread is another job's: "split right and open solitaire" is not an apps
    request, while "I'm bored, open solitaire" is. A controls status query
    about the system ("how much memory is free") is left to the system job."""
    import app_controls
    import apps
    control = app_controls.parse(text)
    if control is not None:
        return control.family != "system"
    reading, admitted = _apps_admitted(text)
    actions, seen = [], set()
    for _order, _call, action in admitted:
        key = (action.kind, tuple(sorted(action.args.items())))
        if key not in seen:
            seen.add(key)
            actions.append(action)
    if not actions:
        return False
    # interpret's checks between calls: one thing set two ways, or a launch of
    # a game the request makes unavailable, is refused.
    keys = [apps._key(action) for action in actions]
    disabled = {a.args["game"] for a in actions if a.kind == "game" and not a.args["available"]}
    if len(set(keys)) != len(keys) or any(a.kind == "launch" and a.args["app"] in disabled
                                          for a in actions):
        return False
    read = {action.at for action in actions}
    return not any(claim(part.text) for i, part in enumerate(reading.parts)
                   if i not in read for job, claim in CLAIMS.items() if job != "apps")


# Quoted text is one payload ("run 'make && make test' below"); an apostrophe
# inside a word ("I'm", "don't") opens no quote. So is everything after ": "
# when an agent is named before it, which the agents job keeps as the person's
# words ("start codex in ~/x: fix the tests and push").
_PAYLOAD = re.compile(r":\s.*", re.S)
_AGENT_NAMED: re.Pattern | None = None
# A backslash escapes a double quote or a backtick inside one, as a shell does:
# run "echo \"a; b\"" below is one payload. So it does in a $'...' string; in
# a plain single-quoted one it is a backslash.
_QUOTED = re.compile(r"\$'(?:\\.|[^'\\\n])*'|(?<!\w)'[^'\n]*'(?!\w)|\"(?:\\.|[^\"\\\n])*\""
                     r"|`(?:\\.|[^`\\\n])*`|“[^”\n]*”|(?<!\w)‘[^’\n]*’(?!\w)")
# A full stop needs a space after it ("v1.2", "notes.txt" are one word); a
# semicolon, full-width punctuation, a line break of any kind, a dash (not a
# hyphen) and a shell "&&" break where they stand.
_BREAK = re.compile(r"\s*(?:[.!?]+(?=\s|$)|[;;；。！？]+|[\n\r\v\f\x85\u2028\u2029]"
                    r"|[‒-―]|\s--?(?=\s)|&&)\s*|\s*[,，]\s*(?:(?:and\s+)?then\s+|and\s+)?"
                    r"|\s+(?:and\s+then|then|and)\s+", re.I)
# A list item's bullet or number, and its checkbox, at the start of a line
# after any indentation, are not its words.
_INDENT = r"[^\S\n\r\v\f\x85\u2028\u2029]"
_BOX = rf"\[[ xX✓✔]?\]{_INDENT}+"
_BULLET = re.compile(rf"(?:^|(?<=[\n\r\v\f\x85\u2028\u2029])){_INDENT}*"
                     rf"(?:(?:[-*+•‣◦▪▫●○■□►▸▹▶·∙⁃]|\(?\d{{1,3}}[.)]){_INDENT}+(?:{_BOX})?|{_BOX})")
_EDGES = " .,;!?;；。！？，"


def _agent_named(text: str) -> bool:
    import agents
    global _AGENT_NAMED
    if _AGENT_NAMED is None:
        _AGENT_NAMED = re.compile(rf"(?<![\w-])(?:{agents._AGENT_WORDS})(?![\w-])", re.I)
    return bool(_AGENT_NAMED.search(text))


def clauses(text: str) -> list:
    """The request's clauses: split at sentence ends, semicolons, newlines,
    dashes, commas, "and" and "then", never inside quotes. A list's words
    ("pdf and txt files") come apart too; that matters only when two jobs'
    grammars each read one of the pieces whole. The text is read as the
    grammars read it, NFKC-normalized: a full-width "ｔｈｅｎ" is "then" to them."""
    import apps
    text = str(text)
    if len(text) > apps.MAX_REQUEST:
        return []
    text = unicodedata.normalize("NFKC", text)
    masked = _QUOTED.sub(lambda match: "x" * len(match.group(0)), text)
    payload = _PAYLOAD.search(masked)
    if payload and _agent_named(text[:payload.start()]):
        masked = masked[:payload.start() + 1] + "x" * (len(masked) - payload.start() - 1)
    for start, end in [match.span() for match in _BULLET.finditer(masked)]:
        text = text[:start] + " " * (end - start) + text[end:]
        masked = masked[:start] + " " * (end - start) + masked[end:]
    parts, at = [], 0
    for match in _BREAK.finditer(masked):
        parts.append(text[at:match.start()])
        at = match.end()
    parts.append(text[at:])
    return [part.strip() for part in parts if part.strip(_EDGES)]


# A grammar's own refusal type means "not this job's request". Any other
# exception, a ValueError from a parser fault included, reaches route(), which
# fails closed.
def _claims_files(text):
    import files_job
    try:
        return bool(files_job.parse(text))
    except files_job.Refused:
        return False


def _claims_system(text):
    import system_job
    return bool(system_job.parse(text))


def _claims_pty(text):
    import pty_job
    try:
        return bool(pty_job.parse(text))
    except pty_job.Refused:
        return False


def _claims_tmux(text):
    import tmux_job
    try:
        return bool(tmux_job.parse(text))
    except tmux_job.Refused:
        return False


def _claims_desktop(text):
    import desktop_grammar
    import desktop_job
    try:
        return desktop_grammar.parse(text) is not None
    except desktop_job.DesktopError:        # not a desktop instruction
        return False


CLAIMS = {"panes": _claims_panes, "apps": _claims_apps, "agents": _claims_agents,
          "files": _claims_files, "system": _claims_system, "pty": _claims_pty,
          "tmux": _claims_tmux, "desktop": _claims_desktop}


def claims(text: str) -> list:
    """The jobs whose own grammar reads the whole request, in LABELS order.

    A grammar that fails raises: route() then fails closed, rather than letting
    another claim or the classifier decide without it."""
    return [job for job, claim in CLAIMS.items() if claim(text)]


@dataclass
class Route:
    """stage 0 = one grammar claims it; 1 = the classifier is sure; 2 = unsure:
    the candidates' plans decide (ask.py); "multi" = two jobs' work in one
    request; "error" = the router failed."""
    stage: object
    job: str | None
    p: float | None = None
    margin: float | None = None
    alternatives: list = field(default_factory=list)
    claims: list = field(default_factory=list)
    candidates: list = field(default_factory=list)
    note: str = ""

    def record(self) -> dict:
        out = {"stage": self.stage, "job": self.job}
        if self.p is not None:
            out["p"] = round(self.p, 3)
            out["margin"] = round(self.margin, 3)
        if self.alternatives:
            out["alternatives"] = [[job, round(p, 3)] for job, p in self.alternatives]
        if self.claims:
            out["claims"] = list(self.claims)
        if self.candidates:
            out["candidates"] = list(self.candidates)
        if self.note:
            out["note"] = self.note
        return out


CANDIDATE_FLOOR = 0.1       # a job below this probability is not a stage-2 candidate


def route(text: str, model_: Model | None = None) -> Route:
    """Stage 0 or 1 when sure; otherwise stage 2 with the candidate jobs.

    An exact structured log search only names a command and needs no model.
    If classification fails, the error stage cannot act."""
    if log_search(text) is not None:
        return Route(0, "logs", claims=["logs"])
    # Never route part of a subagent directive, or the words of an exact
    # message to another job (including words inside the message body).
    import agents
    try:
        if (agents.subagent_request(text) or agents.pane_directive(text) or agents.invalid_agent_payload(text)
                or agents.pane_message(text) is not None):
            return Route(0, "agents", claims=["agents"])
        return _route(text, model_ or model())
    except Exception as error:      # noqa: BLE001 - fail closed
        return Route("error", None, note=f"router failed: {type(error).__name__}: {error}"[:300])


def _clause_reader(part: str, model_: Model | None, threshold: float | None) -> str | None:
    """The job ask runs whose grammar reads this clause, as stage 0 would
    route it alone: the classifier's top job when its grammar reads the clause;
    otherwise, when the classifier is unsure, the one such job whose grammar
    does. (Asking the top job's grammar first keeps this to one grammar for most
    clauses.)"""
    top = None
    if model_ is not None:
        top, p = model_.rank(part)[0]
        if top in RUNS and CLAIMS[top](part):
            return top
        if p >= threshold:
            return None
    readers = [job for job in RUNS if job != top and CLAIMS[job](part)]
    return readers[0] if len(readers) == 1 else None


def _other_reader(part: str, model_: Model | None, threshold: float | None, job: str) -> str | None:
    """_clause_reader(part) when that is not `job`, else None, asking `job`'s
    own grammar only when the answer turns on it."""
    top = None
    if model_ is not None:
        top, p = model_.rank(part)[0]
        if top != job and top in RUNS and CLAIMS[top](part):
            return top
        if p >= threshold:
            return None
    # Unsure: the one job whose grammar reads it. `job` reading it too makes
    # two, or makes it `job`'s: either way no other job's.
    others = [other for other in RUNS if other not in (top, job) and CLAIMS[other](part)]
    return others[0] if len(others) == 1 and not CLAIMS[job](part) else None


def _route(text: str, model_: Model | None) -> Route:
    # "show pane N" can also mean tmux capture, which needs a separate
    # socket. In Ask the complete Kilix inventory query is read-only.
    import pane_inventory
    inventory = pane_inventory.parse(text)
    if inventory:
        return Route(0, "panes", claims=["panes"])
    import tmux_job
    if tmux_job.lists_hierarchy(text):
        return Route(0, "tmux", claims=["tmux"])
    found = claims(text)
    common = dict(claims=found)
    if set(found) == {"pty", "tmux"} and tmux_job.parse(text)["operation"] == "list":
        # Both controllers own a session list. A topic score cannot tell
        # which one's inventory the person meant.
        return Route(2, None, candidates=list(found), **common)
    ranking = []
    top, threshold, confident = None, None, False
    if model_ is not None:
        ranking = model_.rank(text)
        (top, p), (_, q) = ranking[:2]
        threshold = model_.threshold
        confident = p >= threshold
        common.update(p=p, margin=p - q, alternatives=ranking[1:3])
    parts, contested = None, set()
    # The apps grammar reads a button by name, so it can read another job's
    # clause as one: "hide the clock then split right" would hide the clock and
    # the split-right button. When a clause alone is another job's, as stage 0
    # would route it, the apps reading is no claim. (Only apps: the agents
    # grammar's placements, "start codex in /tmp and split right", are its own.)
    if found == ["apps"]:
        parts = clauses(text)
        # And as the apps grammar itself divided it ("followed by", ":").
        reading, _admitted = _apps_admitted(text)
        parts = list(dict.fromkeys(parts + [part.text for part in (reading.parts if reading else ())]))
        if len(parts) > 1:
            contested = {_other_reader(part, model_, threshold, "apps") for part in parts} - {None}
        if contested:
            found = []
    # Two jobs' work in one request (a non-goal): no grammar reads all of it,
    # and clauses are each read by a different job that ask runs. It goes back
    # as two requests, however sure the classifier is of one job: that job
    # would act on its own clause and drop the other.
    # (Sure of no job, or of one ask only names, nothing acts: no need to look.)
    if not found and (top in RUNS or not confident):
        parts = clauses(text) if parts is None else parts
        only = set()
        for part in parts if len(parts) > 1 else ():
            reader = _clause_reader(part, model_, threshold)
            if reader:
                only.add(reader)
                if len(only) > 1:
                    break
        if len(only) > 1:
            return Route("multi", None, candidates=[job for job in LABELS if job in only],
                         note="this asks two jobs; send it as two requests", **common)
    if contested:
        return Route(2, None, candidates=[job for job in LABELS if job in contested | {"apps"}],
                     note="another job reads a clause the apps grammar read", **common)
    # The classifier often ranks "create a blank pane" as no job. A full
    # opening instruction with no program, title or other argument is
    # sufficient when no other job claims it. Keep actual job conflicts.
    if found == ["panes"] and top == "none" and confident:
        import panes_exact
        parsed = panes_exact.admitted(text)
        if parsed and len(parsed[0]) == 1:
            call = parsed[0][0]
            if call["name"] in ("open_pane", "open_tab") and not call["arguments"]:
                return Route(0, "panes", **common)
    # One grammar's claim routes unless the classifier is sure of another job:
    # a grammar can read more than its job means ("send 'x' to the pane below"
    # is a well-formed tmux sentence), so that disagreement is settled by plans.
    if len(found) == 1 and (top == found[0] or not confident):
        return Route(0, found[0], **common)
    if len(found) == 1:
        return Route(2, None, candidates=[found[0], top], **common)
    if confident and (not found or top in found):
        return Route(1, top, **common)
    if found:
        candidates = found
    else:
        candidates = [job for job, prob in ranking[:3]
                      if job != "none" and (job == top or prob >= CANDIDATE_FLOOR)]
    return Route(2, None, candidates=candidates, **common)
