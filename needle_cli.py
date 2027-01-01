"""kilix-needle: plain requests to Kilix, one job per kind of request.

    kilix-needle is docker running                  # no job named: routed (ask)
    kilix-needle ask --plan "open the pdf viewer"   # routed, with the route shown
    kilix-needle panes close the pane titled build  # panes and tabs
    kilix-needle agents "start codex in /abs/dir"   # coding-agent sessions
    kilix-needle apps "open the pdf viewer"         # apps, games, settings
    kilix-needle system "is jq installed"           # read-only machine state
    kilix-needle files 'find files named "x" in here'
    kilix-needle logs search --session NAME --query TEXT
    kilix-needle tmux --socket /abs/socket 'list sessions'
    kilix-needle pty 'list sessions'                # persistent pane sessions
    kilix-needle desktop --list                    # X11 desktop action experiment
    kilix-needle windows --list                    # Windows applications (WSL or --host)
    kilix-needle action --yes --request-json -     # structured, no model

With no job named, a request is routed (ask.py): the job whose own grammar
reads it exactly, or the one the local router is sure of, runs it unchanged;
when unsure, nothing runs and the record names the candidate jobs.

Agents: act directly with `--agent --json --yes`. A refused request runs
nothing, so a `--dry-run` first only adds a call; a refused record carries
`hint`, the accepted form or the job to use, so one retry is enough. Exact
pane commands need no model: "close pane 70", "run 'make' in the pane titled
build", "split right and run htop", "go to tab 2".

An exact human request to open a blank pane or tab, focus, arrange, rename or
resize runs after target checks. Closing, typing into a pane and starting a
program require confirmation. Set KILIX_ASK_CONFIRM=always to review every
human request. Use --preview or --plan to inspect without acting. Advance
consent with --yes never overrides a refusal.
"""
from __future__ import annotations

import argparse
from contextvars import ContextVar
from dataclasses import dataclass
import json
import re
import os
import sys
import time
from typing import Callable

from actions import LEGACY_TOOLS, Action, Refusal, interpret, plain
import app_controls
import ask_policy
import pane_inventory
import pane_route
import asset
import history
import jobs
from engine import Engine, EngineError, check_prompt, reply_calls
import kilix
from libengine import LibEngine, LibEngineError
import toolset
import tuning

# A lazy model can be opened on the first unmatched line of a prompt loop.
# A plan must not initiate first-use installation, including on that line.
_planning = ContextVar("planning", default=False)


class Runtime:
    """The engine in use, what its calls are translated through, and its images."""

    def __init__(self, engine, images, translate=lambda calls: calls, label="base"):
        self.engine, self.images, self.translate, self.label = engine, images, translate, label

    def __enter__(self) -> "Runtime":
        try:
            self.engine.start()
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def close(self) -> None:
        self.engine.close()
        for image in self.images:
            image.close()

    def reset(self) -> None:
        self.engine.reset()

    def complete(self, text: str) -> dict:
        return self.engine.complete(text)


class LazyRuntime:
    """A runtime opened on first use and closed once, whatever happens."""

    def __init__(self, factory):
        self.factory, self.runtime = factory, None

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        if self.runtime is not None:
            self.runtime.close()

    def __getattr__(self, name):
        if self.runtime is None:
            runtime = self.factory()
            try:
                runtime.__enter__()
            except BaseException:
                runtime.close()
                raise
            self.runtime = runtime
        return getattr(self.runtime, name)


def open_runtime(args, *, may_install: bool = False, job: str = jobs.DEFAULT) -> Runtime:
    """Use an explicit engine, a personal tune, or the job default."""
    if job == "desktop":
        import desktop_cli
        return desktop_cli.open_runtime(getattr(args, "desktop_model", None), getattr(args, "root", None))
    if job == "windows":
        import windows_cli
        return windows_cli.open_runtime(getattr(args, "root", None))
    if job == "system":
        import system_model
        return system_model.open_runtime(args)
    explicit = getattr(args, "engine", None) or os.environ.get("KILIX_NEEDLE_ENGINE")
    if job == "admin":
        # The admin verb is not a routed or tuned job (jobs.JOBS): the base
        # model over its four tools, and it only proposes (admin_cli._proposal).
        import admin_job
        image = asset.from_file(explicit) if explicit else _image(args, may_install=may_install)
        return Runtime(Engine(image, admin_job.TOOLS), [image])
    if job == "apps" and not explicit:
        # The apps checks propose as well as admit (apps.propose): measured,
        # no model reaches what they read, and none is loaded. An explicit
        # engine still runs a model, for benchmarks.
        import apps
        return Runtime(apps.Proposer(), [], label="grammar")
    if job == "files":
        import files_job
        if not explicit:
            return Runtime(files_job.Baseline(), [], label="files grammar baseline")
        tuned_tools, tuned_translate, base_tools = files_job.TOOLS, (lambda calls: calls), files_job.TOOLS
    elif job == "apps":
        import apps
        tuned_tools, tuned_translate, base_tools = apps.TOOLS, (lambda calls: calls), apps.TOOLS
    elif job == "agents":
        import agents
        tuned_tools, tuned_translate, base_tools = (agents.TOOLS, (lambda calls: calls),
                                                    agents.TOOLS)
    else:
        tuned_tools, tuned_translate, base_tools = toolset.TOOLS, toolset.to_actions, LEGACY_TOOLS
    choice = None if explicit else tuning.preference(job)
    if choice is not None:
        try:
            library, weights, label = tuning.tuned_images(choice, getattr(args, "root", None))
        except (asset.AssetError, OSError, KeyError, ValueError) as error:
            packaged = choice == tuning.RELEASED_PANES
            if not (packaged and isinstance(error, asset.AssetUnavailable)):
                model = tuning.RELEASED_PANES if packaged else "the selected tuned model"
                print(f"kilix-needle: {model} is unavailable ({error}); "
                      "using the base model", file=sys.stderr)
        else:
            return Runtime(LibEngine(library, tuned_tools, weights), [library, weights],
                           tuned_translate, label=label)
    image = _image(args, may_install=may_install)
    return Runtime(Engine(image, base_tools), [image])


@dataclass(frozen=True)
class Options:
    dry_run: bool = False
    assume_yes: bool = False
    # An agent harness is calling: it may never close its own pane or tab, and
    # nothing is ever read from stdin (for MCP, stdin is the protocol stream).
    agent: bool = False
    under_overlay: bool = False
    # Only the human CLI opts into the convenience policy. Tool calls keep
    # their existing plan/act and explicit-authorization contract.
    human: bool = False
    review: ask_policy.Review | None = None


def _terminal_confirm(question: str) -> bool:
    if not sys.stdin.isatty():
        return False
    sys.stdout.write(question)
    sys.stdout.flush()
    answer = sys.stdin.readline(16)
    return answer.strip().casefold() in ("y", "yes")


def _never(_question: str) -> bool:
    return False


_INVENTORY_HINT = "accepted forms: list panes  |  show pane ID details  |  show pane named NAME"


def run_request(engine: Engine, request: str, options: Options,
                confirm: Callable[[str], bool] = _terminal_confirm) -> dict:
    """One request, as a record: {"request", "status", "note", "items": [...]}.

    status 0 = done or nothing to do, 1 = something was refused, skipped or failed.
    Each item has "outcome": refused | unresolved | would | skipped | done | failed.
    """
    def exact(request):
        # Inventory never goes through the model's action proposals.
        query = pane_inventory.parse(request)
        if query is not None:
            # An explicit human preview describes the read before fetching
            # any rows. MCP inventory plans still return the snapshot.
            if options.human and not options.agent:
                effects = ["list_" + unit for unit in query.unit.split(" and ")]
                automatic = all(ask_policy.automatic(effect, exact=True, unique=True) for effect in effects)
                what = "pane details" if query.details else query.unit
                if query.targets:
                    what += " for " + ", ".join(repr(t) for t in query.targets)
                item = {"kind": effects[0], "args": {}, "outcome": "would",
                        "summary": f"read the requested {what}"}
                if options.dry_run:
                    return {"request": request, "status": 0, "items": [item], "needs_confirmation": not automatic}
                if not (automatic or options.assume_yes or confirm(f"  {item['summary']}? [y/N] ")):
                    item.update(outcome="skipped", reason="declined")
                    return {"request": request, "status": 1, "items": [item]}
            try:
                tree = kilix.snapshot(under_overlay=options.under_overlay, listing=not query.targets)
                if any(isinstance(t, int) for t in query.targets) and (
                        reason := pane_route.renumbered()):
                    raise kilix.KilixError(reason)
                items = pane_inventory.items(query, tree)
            except kilix.KilixError as error:
                return {"request": request, "status": 1, "items": [], "note": str(error)}
            if ("panes" in query.unit and not query.targets and tree.os_windows == 1
                    and not pane_route.refused()):
                pane_route.listed()
            return {"request": request, "status": 0, "note": "", "items": items}
        # "help" sent as a request answers with the jobs, not a refused open_tab.
        if re.fullmatch(r"\s*(?:(?:show|print|get)\s+(?:me\s+)?(?:the\s+)?)?(?:help|usage|--help|-h)"
                        r"(?:\s+(?:please|text|page))?[\s.!?]*", request, re.I):
            return {"request": request, "status": 0, "items": [],
                    "note": "kilix-needle --help lists the jobs; this command is the panes job",
                    "hint": "accepted forms: close the pane titled NAME | run 'CMD' in pane N | "
                            "split right and run htop | go to tab 2 | kilix-needle agents \"start codex in "
                            "/abs/dir\" | kilix-needle system \"is jq installed\" | kilix-needle apps "
                            "\"open the pdf viewer\" | kilix-needle files 'find files named \"x\" in here'"}
        # A canonical pane command needs no model (panes_exact); its calls go
        # through the same checks, resolution and confirmation.
        import panes_exact
        if panes_exact.missing_command(request):
            reason = "the typing request is missing the command text"
            return {"request": request, "status": 1, "note": reason,
                    "items": [{"kind": "run_in_pane", "args": {}, "outcome": "refused", "reason": reason}],
                    "hint": 'include the command; e.g. kilix-needle --agent \'run "make test" in pane 70\'; '
                            'single-quote the whole request so the shell preserves its command text'}
        try:
            found = panes_exact.admitted(request, report_loss=True)
        except panes_exact.LiteralMismatch as error:
            return {"request": request, "status": 1, "items": [], "note": str(error)}
        if not found:
            # An agents request sent to the panes job (the bare CLI): run it as the
            # agents job when that job's grammar reads it completely (gpt-6-luna
            # rerun: CLI launches 1/9, the panes model ran out of its token budget).
            import agents
            launch = agents.exact_calls(request)
            if launch:
                record = run_agents_calls(request, launch, options, confirm=confirm, exact=True)
                record["job"] = "agents"
                return record
            if pane_inventory.inspection(request):
                return {"request": request, "status": 1, "items": [],
                        "note": "no complete pane inspection matched", "hint": _INVENTORY_HINT}
            return None
        calls, canonical = found
        # Checked and confirmed as the canonical sentence it was read as; the
        # history keeps the words the person or agent sent.
        record = run_calls(canonical, calls, options, confirm, exact=True,
                           title_only=panes_exact.title_selector(request))
        record["request"] = request
        if canonical.casefold() != " ".join(request.split()).strip(" .!").casefold():
            record["read_as"] = canonical       # only when it differs: no echo
        return record

    return _recorded("panes", engine, request, options, lambda request, calls: run_calls(
        request, getattr(engine, "translate", lambda c: c)(calls), options, confirm), exact=exact)


# One accepted phrasing per refused kind, so an agent can restate the request
# once instead of guessing (route benchmark 2026-09-29: runs rephrased 8-20
# times, up to 3.1M tokens).
_EXAMPLES = {
    "panes": {
        "run_in_pane": "run 'make test' in the build pane  |  run 'make test' in pane 70",
        "open_pane": "split right and run htop",
        "open_tab": "open a new tab running htop",
        "close_pane": "close the logs pane  |  close pane 70",
        "close_tab": "close tab 2",
        "go_to_pane": "go to the logs pane  |  go to pane 70",
        "go_to_tab": "go to tab 2",
        "rename_tab": "rename this tab to api",
        "rename_pane": "rename this pane to api",
        "arrange_panes": "arrange the panes in a grid",
        "resize_pane": "make this pane wider by 10",
        "maximize_pane": "maximize this pane",
        "swap_panes": "swap this pane with the one on the right",
        "move_tab": "move this tab to position 1",
    },
    "agents": "start codex in /abs/dir  |  wait for codex in /abs/dir to finish  |  "
              "tell codex in /abs/dir: run the tests  |  tell codex in pane 7: run the tests",
    "apps": "open the pdf viewer  |  play super kilix  |  hide the clock  |  set the font size to 14",
    "system": "show memory  |  show failed services  |  is curl installed?",
    "files": "find pdf files in Downloads  |  find text \"TODO\" in projects",
}
_MCP = {"agents": "kilix_agents_act", "system": "kilix_system_read", "files": "kilix_files_read"}
_CLI = {"panes": "kilix-needle", "agents": "kilix-needle agents", "apps": "kilix-needle apps",
        "system": "kilix-needle system", "files": "kilix-needle files"}


_JOB_FLAGS = ("--agent", "--json", "--yes", "--dry-run", "--plan", "--preview", "--baseline")


def _named_job(job: str, request: str) -> tuple[str, list, str] | None:
    """(job, flags, request) when the request opens with a job's name: "agents
    ...", or a whole "kilix-needle [flags] system [flags] ..." command line. A
    bare job word counts only under the default job; under a named job only a
    command line does ("agents in tab 2 ..." is an agents request)."""
    words = request.split()
    cli = words[:1] == ["kilix-needle"]
    words = words[1:] if cli else words
    flags = []
    while words and words[0] in _JOB_FLAGS:
        flags.append(words.pop(0))
    if not words or words[0] not in ("agents", "apps", "system") or len(words) < 2:
        return None
    target = words.pop(0)
    if not cli and job != jobs.DEFAULT:
        return None
    while words and words[0] in _JOB_FLAGS:
        flags.append(words.pop(0))
    if "--baseline" in flags and target not in ("system", "agents"):
        return None
    return (target, flags, " ".join(words)) if words else None


_COMMAND_LINE = re.compile(r"^\s*kilix-needle\s+(?:--[\w-]+\s+)*(?P<job>agents|apps|system|files)\s+"
                           r"(?:--[\w-]+\s+)*(?P<q>[\"']?)(?P<request>.+?)(?P=q)\s*$")


def _unwrapped(request: str) -> tuple[str | None, str]:
    """A whole "kilix-needle system --json "is jq installed"" line sent as a
    request: the job it names and the request inside it."""
    m = _COMMAND_LINE.match(request)
    return (m["job"], m["request"]) if m else (None, request)


def _other_job(job: str, request: str) -> str | None:
    """A job whose own grammar reads the request, when it is not this one."""
    named, request = _unwrapped(request)
    if named and named != job:
        return named
    try:
        if job != "agents":
            import agents
            if agents.parse(request, None) or agents.pane_message(request) is not None:
                return "agents"
        if job != "system":
            import system_job
            if system_job.parse(request):
                return "system"
        if job != "files":
            import files_job
            try:
                files_job.parse(request)
                return "files"
            except ValueError:
                pass
    except Exception:       # noqa: BLE001 - a hint never breaks a request
        return None
    return None


def _hint(job: str, request: str, result: dict) -> str | None:
    items = result.get("items") or []
    # A panes request that read as nothing returns status 0 and still needs a hint.
    if (not result.get("status") and (job != "panes" or items)) \
            or any(i.get("outcome") in ("done", "would") for i in items):
        return None
    if any(i.get("code") == "shell_input_unverified" for i in items):
        return None  # The refusal already explains how to enter the command.
    other = _other_job(job, request)
    if other:
        inner = _unwrapped(request)[1]
        sentence = None
        if other == "system":
            # the system job's own accepted sentence, when it reads the request back
            try:
                import system_agent
                import system_job
                sentence = system_agent.canonical(inner) or (inner if system_job._parse(inner) else None)
            except Exception:       # noqa: BLE001 - a hint never breaks a request
                sentence = None
        said = json.dumps(sentence or inner) if (sentence or inner != request) else "REQUEST"
        return (f"this reads as a request for the {other} job: {_CLI[other]} {said} "
                f"(MCP: {_MCP.get(other, _CLI[other])})")
    examples = _EXAMPLES.get(job)
    if isinstance(examples, dict):
        kinds = [i.get("kind") for i in items if i.get("kind") in examples]
        if kinds:
            return "accepted form: " + examples[kinds[0]]
        if job == "panes" and not items:
            if pane_inventory.inspection(request):
                return _INVENTORY_HINT
            return _INVENTORY_HINT + "  |  go to pane ID"
        return None
    return f"accepted forms: {examples}" if examples else None


class _Control:
    # History reads the label. Looking it up on a lazy engine would load a
    # model even when local input validation already refused the request.
    label = "control"


def _recorded(job: str, engine, request: str, options: Options, run, exact=None,
              check=check_prompt) -> dict:
    """Check the prompt, ask the engine, run its calls, and record the request
    in the local history (history.py) whatever happens."""
    started = time.monotonic()
    planning = _planning.set(options.dry_run)
    given, checked, calls, result, private = request, None, None, None, None
    try:
        try:
            request = checked = check(request)
        except ValueError as error:
            engine = _Control
            result = {"request": request, "status": 1, "note": str(error), "items": []}
            return result
        if exact is not None and (result := exact(request)) is not None:
            engine = _Control
            return result
        engine.reset()
        calls, unusable = reply_calls(engine.complete(request))
        if unusable:
            # nothing from an error-marked or malformed reply runs (review KN-R18-04)
            result = {"request": request, "status": 1, "items": [],
                      "note": f"the engine's reply could not be used: {unusable}"}
            hint = _hint(job, request, result)
            if hint:
                result["hint"] = hint
            # the caller sees the engine's words; the history keeps none of them
            # (review KN-R18-201)
            private = dict(result, note="the engine's reply could not be used")
            return result
        result = run(request, calls)
        hint = _hint(job, request, result) if isinstance(result, dict) else None
        if hint:
            result["hint"] = hint
        return result
    finally:
        try:        # never replaces the result or the exception on its way out
            history.record(job, given, checked, engine, calls, options,
                           private or result or {"status": None,
                                                 "note": "the request did not finish"},
                           time.monotonic() - started)
        except Exception:       # noqa: BLE001
            pass
        finally:
            _planning.reset(planning)


def run_calls(request: str, calls: list, options: Options,
              confirm: Callable[[str], bool] = _terminal_confirm, *, exact: bool = False,
              title_only: bool = False) -> dict:
    """Shared execution path for Needle 2 and external kilix-ml inference.

    Calls are untrusted model proposals. They always pass interpretation,
    resolution, confirmation and the agent's own-pane protection here.
    """
    record = {"request": request, "status": 0, "note": "", "items": []}
    items = record["items"]
    try:
        from domain_bridge import check_request, validate
        request = check_request(request)
        validate(request, calls)
    except ValueError as error:
        record.update(status=1, note=str(error))
        return record
    if options.agent:
        confirm = _never
    results = interpret(request, calls)
    if not results:
        record["note"] = "There is no pane or tab action in that request."
        return record

    refused = [item for item in results if isinstance(item, Refusal)]
    for item in refused:
        items.append({"kind": item.kind, "outcome": "refused", "reason": item.reason})
    actions = [item for item in results if isinstance(item, Action)]
    hold = bool(refused)
    unplain = plain(request, actions)
    if refused:
        record["status"] = 1
    if hold and actions:
        record["note"] = "part of the request was refused, so nothing runs without a yes"

    # One snapshot per request: every action is resolved against the desktop
    # the person was looking at, and performed by id. Review KN-R4-01: with a
    # snapshot per action, "close tab 2 and close tab 3" closed tab 2 and then
    # the tab that had been tab 4, because Kilix renumbers at once.
    try:
        tree = kilix.snapshot(under_overlay=options.under_overlay) if actions else None
    except kilix.KilixError as error:
        tree, snapshot_error = None, str(error)
    human = options.human and not options.agent
    if human and tree is not None and len(actions) > 1:
        # A later unresolved target must not leave an earlier action running.
        for action in actions:
            try:
                kilix.resolve(action, tree, title_only=title_only)
            except kilix.KilixError as error:
                entry = {"kind": action.kind, "args": dict(action.args),
                         "outcome": "unresolved", "reason": str(error)}
                if isinstance(error, kilix.ShellInputUnverified):
                    _shell_input_refusal(entry, error)
                items.append(entry)
                record.update(status=1, note="the complete plan could not be resolved")
                return record
    # Once any action is refused, unresolved or fails, nothing later runs on a
    # yes given in advance (review KN-R4-04: an unresolved go-to was skipped
    # and the close after it ran).
    broken = False
    for index, action in enumerate(actions):
        entry = {"kind": action.kind, "args": dict(action.args)}
        items.append(entry)
        if tree is None:
            entry.update(outcome="unresolved", reason=snapshot_error)
            record["status"] = 1
            broken = True
            continue
        # Without a known caller the own-pane guard below cannot work, and
        # "current" would mean the user's focused pane (review KN-03: an agent
        # with no KITTY_WINDOW_ID closed the user's vim pane in another tab).
        # Relative panes too (review KN-R2-04: "run rm -rf build in the right
        # pane" typed into the user's pane): every reference resolves against
        # a pane that is not the agent's, so nothing risky runs at all.
        if options.agent and tree.caller is None and (
                action.risky or "current" in action.args.values()):
            entry.update(outcome="refused",
                         reason="cannot tell which pane is the agent's own, so nothing "
                                "risky and no 'this pane' from an agent here")
            record["status"] = 1
            broken = True
            continue
        try:
            step = kilix.resolve(action, tree, title_only=title_only)
        except kilix.KilixError as error:
            entry.update(outcome="unresolved", reason=str(error))
            if isinstance(error, kilix.ShellInputUnverified):
                _shell_input_refusal(entry, error)
            record["status"] = 1
            broken = True
            continue
        entry["summary"] = step.summary
        automatic = False
        if human:
            effect = "program" if action.args.get("program") else action.kind
            unique = not (step.fuzzy or step.elsewhere) and tree.context_unique
            automatic = ask_policy.mark(record, effect, exact=exact and not hold,
                                        unique=unique, count=len(actions))
            if options.review and not options.review.matches(
                    options.dry_run, index, (actions, kilix.review_key(step, tree), unique)):
                entry.update(outcome="refused", reason="the planned pane or tab changed, review it again")
                record["status"] = 1
                return record
        if options.agent and tree.caller is not None and tree.caller.get("id") in step.closes:
            entry.update(outcome="refused",
                         reason="an agent may not close its own pane or the tab it is in")
            record["status"] = 1
            broken = True
            continue
        if options.dry_run:
            entry["outcome"] = "would"
            continue
        # --yes answers for a risky action; a partly refused request still needs a
        # person, because what survived may be the wrong half of a misreading.
        needs_yes = not automatic if human else hold or action.risky
        # A yes given in advance (--yes, MCP confirm_risky) covers only a plain
        # instruction; anything else waits for a person who sees the target
        # (review R2: word lists of what to refuse were always one word short).
        # Never on a yes given in advance: a target found only by a whole word
        # of a title, or a close of the requester's own pane or tab (review
        # KN-R5-01; an agent is refused that outright, above).
        own = tree.caller is not None and tree.caller.get("id") in step.closes
        waived = (options.assume_yes and not hold and not broken and unplain is None
                  and not step.fuzzy and not step.elsewhere and not own)
        if human:
            waived = (waived and exact and unique) or bool(
                options.review and options.review.confirmed and not hold and not broken)
        if needs_yes and not waived \
                and not confirm(f"  {step.summary}? [y/N] "):
            entry["outcome"] = "skipped"
            entry["reason"] = ("declined" if confirm is _terminal_confirm and sys.stdin.isatty()
                               else "needs a person's yes: an earlier action in the request "
                                    "did not go as asked" if broken and options.assume_yes
                               else "needs a person's yes: the target was found only by a word "
                                    "of its title" if step.fuzzy and options.assume_yes
                               else "needs a person's yes: another tab has a pane by that "
                                    "name too" if step.elsewhere and options.assume_yes
                               else "needs a person's yes: it closes the pane or tab this "
                                    "request was made from" if own and options.assume_yes
                               else "needs a yes and there is no one to ask" if unplain is None
                               or not options.assume_yes
                               else f"needs a person's yes: the request is not a plain "
                                    f"instruction ({unplain})")
            if (options.agent and not options.assume_yes and not hold and not broken
                    and unplain is None and not step.fuzzy and not step.elsewhere and not own):
                entry["hint"] = ("For an action the user explicitly authorized, retry with --yes "
                                 "(MCP: confirm_risky=true). Otherwise ask the user first.")
            record["status"] = 1
            continue
        try:
            receipt = kilix.perform(step)
            if receipt is not None:
                entry["receipt"] = receipt
        except kilix.ShellInputUnverified as error:
            # Refused at submission: the prompt or pane changed after planning,
            # or the shell found input. Nothing reached the editor.
            entry.update(reason=str(error))
            _shell_input_refusal(entry, error)
            record["status"] = 1
            return record
        except kilix.ShellInputUnconfirmed as error:
            entry.update(outcome="failed", reason=str(error), code="shell_input_unconfirmed")
            record["status"] = 1
            return record
        except kilix.KilixError as error:
            entry.update(outcome="failed", reason=str(error))
            record["status"] = 1
            return record
        if human and (undo := kilix.undo_hint(step, tree)):
            entry["undo"] = undo
        # A later numbered tab still means the tab it was when the request was
        # made: its step was resolved above to an id, never to a position.
        entry["outcome"] = "done"
    return record


def _shell_input_refusal(entry: dict, error: "kilix.ShellInputUnverified") -> None:
    entry.update(outcome="refused", code="shell_input_unverified")
    if error.cause:
        entry["cause"] = error.cause


def run_agents_request(engine, request: str, options: Options,
                       confirm: Callable[[str], bool] = _terminal_confirm, *,
                       cwd: str | None = None, baseline: bool = False) -> dict:
    """One agents-job request, as the same record as run_request."""
    import agents

    def refused(request, reason=None):
        record = {"request": request, "status": 1, "items": [], "note": reason or agents.why_not(request)}
        record["hint"] = _hint("agents", request, record)
        return record

    def exact(request):
        message = agents.pane_message(request)
        if message is not None:
            return _perform_agents(request, [message], options, cwd, confirm=confirm, exact=True)
        if agents.pane_directive(request):
            return refused(request)  # never reinterpret a broken address as a directory
        # interpret re-parses the same text and refuses *every* proposal if
        # there is no reading. A parsed request whose own calls fail matching
        # (e.g. a resume title ending in "session") can still use a model.
        calls = agents.grammar_proposal(request)
        if calls is None:
            return refused(request)
        results = agents.interpret(request, calls)
        unmatched = any(isinstance(r, Refusal) for r in results)
        if unmatched or len(results) > 1:
            # Only a single exact action gets the extended input range.
            # Keep the previous bounds for both batches and engine proposals.
            try:
                check_prompt(request)
            except ValueError:
                if not unmatched:
                    return refused(request, "this request combines multiple agent actions. "
                                   "Send each action in a separate request")
            else:
                if unmatched and not baseline and not agents.subagent_request(request):
                    return None
        return _perform_agents(request, results, options, cwd, confirm=confirm, exact=True)

    return _recorded("agents", engine, request, options,
                     lambda request, calls: run_agents_calls(request, calls, options, cwd=cwd,
                                                            confirm=confirm),
                     exact=exact, check=agents.check_request)


def _review_agents(record, actions, options, cwd, confirm, exact, targets):
    """Review the legacy CLI plan. A legacy launch also grants workspace trust."""
    import agents_kilix
    import commands_contract
    checked = agents_kilix.perform(actions, cwd=cwd, dry_run=True, review=targets)
    plan = [dict(entry) for entry in checked]
    for item in plan:
        item["summary"] = agents_kilix.summary(item)
        if item["kind"] == "agent":
            item["summary"] += " (accepts folder trust and bypasses approval prompts)"
    record["items"] = plan
    if len(plan) != len(actions) or any(item["outcome"] != "would" for item in plan):
        record["status"] = 1
        return False
    for action in actions:
        if action.kind not in ("agent", "tell") or "pane" in action.args:
            continue  # a numbered message already passed the shared grammar
        value = action.args.get("prompt") or action.args.get("text")
        launch = record["request"] if action.kind == "agent" else None
        if value and not commands_contract.complete_agent_payload(value, launch_request=launch):
            record.update(status=1, items=[], note="Unclear task or message boundary. Quote the whole "
                                                   "text after a task or message marker, or give separate instructions.")
            return False
    action = actions[0]
    effect = action.kind
    if effect == "agent":
        effect = "resume" if action.args.get("resume") else "agent_trust"
    # Only a preflight that resolved a single existing session can waive
    # consent. The message path also checks its broker before submitting.
    argv = plan[0].get("argv") or []
    unique = (len(argv) >= 3 and str(argv[2]).isdecimal()
              and (effect == "wait" and argv[:2] == ["panes", "wait"]
                   or effect == "tell" and argv[:2] == ["agent-control", "send"]
                   and "--expect-broker" in argv))
    automatic = ask_policy.mark(record, effect, exact=exact, unique=unique, count=len(actions))
    review = options.review
    if review and not review.matches(options.dry_run, 0, (plan, exact, targets)):
        record.update(status=1, items=[], note="The session plan changed. Review it again.")
        return False
    if options.dry_run:
        return False
    if not automatic and not (review and review.confirmed):
        if not confirm(render(record) + "\nRun this plan? [y/N] "):
            for item in plan:
                item.update(outcome="skipped", reason="needs a person's yes")
            record["status"] = 1
            return False
        # A terminal prompt can stay open while a session or directory changes.
        current_targets = ask_policy.Review()
        current = agents_kilix.perform(actions, cwd=cwd, dry_run=True, review=current_targets)
        if current != checked or current_targets != targets:
            record.update(status=1, items=[], note="The session plan changed. Review it again.")
            return False
    record["items"] = []
    return True


def run_agents_calls(request: str, calls: list, options: Options, *,
                     cwd: str | None = None, confirm=_terminal_confirm, exact=False) -> dict:
    """Interpret and perform agents-job calls.

    Humans review elevated launches and batches. Agent callers retain their
    existing contract. Anything refused stops the entire request.
    """
    import agents
    return _perform_agents(request, agents.interpret(request, calls), options, cwd,
                           confirm=confirm, exact=exact)


def _perform_agents(request, results, options, cwd, *, confirm, exact):
    import agents_kilix
    record = {"request": request, "status": 0, "note": "", "items": []}
    if not results:
        record["note"] = "There is no coding-session action in that request."
        return record
    refused = [r for r in results if isinstance(r, Refusal)]
    if refused:
        record["status"] = 1
        record["note"] = "part of the request was refused, so nothing runs"
        record["items"] = [{"kind": r.kind, "outcome": "refused", "reason": r.reason}
                           for r in refused]
        return record
    human = options.human and not options.agent
    targets = ask_policy.Review() if human else None
    if human and not _review_agents(record, results, options, cwd, confirm, exact, targets):
        return record
    for entry in agents_kilix.perform(results, cwd=cwd, dry_run=options.dry_run, review=targets):
        entry["summary"] = agents_kilix.summary(entry)
        if human and entry["outcome"] == "done" and entry.get("pane"):
            entry["summary"] += f" (pane {entry['pane']})"
            if entry["kind"] == "agent":
                entry["undo"] = f"Close the new pane {entry['pane']} when it is safe."
        record["items"].append(entry)
        if entry["outcome"] in ("failed", "uncertain"):
            record["status"] = 1
    return record


def run_apps_request(engine, request: str, options: Options,
                     confirm: Callable[[str], bool] = _terminal_confirm) -> dict:
    """One apps-job request, as the same record as run_request."""
    def control(request):
        # Exact, model-independent controls (audio, music, voice, text size,
        # status): one whole request, one typed action (app_controls.py).
        found = app_controls.parse(request)
        if found is not None:
            return app_controls.run(found, request, options, confirm)
        if options.human and not options.agent:
            import router
            if calls := router.catalog_calls(request):
                return run_apps_calls(request, calls, options, confirm, exact=True)
        return None
    return _recorded("apps", engine, request, options, lambda request, calls: run_apps_calls(
        request, getattr(engine, "translate", lambda c: c)(calls), options, confirm),
        exact=control)


def run_apps_calls(request: str, calls: list, options: Options,
                   confirm: Callable[[str], bool] = _terminal_confirm, *, exact=False) -> dict:
    """Interpret, confirm and perform apps-job calls.

    The human CLI can open one exact installed app or settings screen. A
    settings change always needs a yes. A yes given in advance (--yes,
    MCP confirm_risky) gives it only for an action the request states plainly,
    and for a launch only of something already installed: a launch that may
    install always waits for a person. Opening the settings screen changes
    nothing and needs no yes. Once anything in the request is refused or
    fails, nothing later runs without a person's yes.
    """
    import apps
    import apps_kilix
    record = {"request": request, "status": 0, "note": "", "items": []}
    items = record["items"]
    if options.agent:
        confirm = _never
    results = apps.interpret(request, calls)
    if not results:
        record["note"] = "There is no app or settings action in that request."
        return record
    refused = [r for r in results if isinstance(r, Refusal)]
    for item in refused:
        items.append({"kind": item.kind, "outcome": "refused", "reason": item.reason})
    actions = [r for r in results if isinstance(r, apps.Action)]
    hold = bool(refused)
    unplain = apps.plain(request, actions)
    if refused:
        record["status"] = 1
    if hold and actions:
        record["note"] = "part of the request was refused, so nothing runs without a yes"
    elif unplain:
        # A proposal keeps only what the checks admit, so part of the request
        # may go unaccounted for: a plan says so too (review KN-R16-204).
        record["note"] = f"a person's confirmation is required: {unplain}"
    broken = False
    human = options.human and not options.agent
    for index, action in enumerate(actions):
        entry = {"kind": action.kind, "args": dict(action.args)}
        items.append(entry)
        step = apps_kilix.resolve(action)
        entry["summary"] = step.summary
        if human:
            automatic = ask_policy.mark(record, action.kind if step.ready else "install",
                                        exact=exact, unique=step.ready, count=len(results))
            if options.review and not options.review.matches(
                    options.dry_run, index, (results, step, exact)):
                entry.update(outcome="refused", reason="the app or install plan changed, review it again")
                record["status"] = 1
                return record
        if options.dry_run:
            entry["outcome"] = "would"
            continue
        needs_yes = hold or broken or action.kind in apps.SIDE_EFFECT_KINDS
        waived = (options.assume_yes and not hold and not broken and unplain is None
                  and step.ready)
        if human:
            needs_yes = not automatic
            waived = (waived and exact) or bool(
                options.review and options.review.confirmed and not hold and not broken)
        # A request that isn't plain is shown whole, so the person sees what
        # else it says ("hide the clock later") and not only the action.
        question = (f"  {step.summary}? [y/N] " if unplain is None
                    else f"  {request!r} asks to {step.summary}? [y/N] ")
        if needs_yes and not waived and not confirm(question):
            entry["outcome"] = "skipped"
            entry["reason"] = ("declined" if confirm is _terminal_confirm and sys.stdin.isatty()
                               else "needs a person's yes: it may install first" if not step.ready
                               else "needs a person's yes: an earlier action in the request "
                                    "did not go as asked" if (hold or broken) and options.assume_yes
                               else f"needs a person's yes: the request is not a plain "
                                    f"instruction ({unplain})" if unplain and options.assume_yes
                               else "needs a yes and there is no one to ask")
            record["status"] = 1
            continue
        try:
            # Installing only on a person's own yes: a yes given in advance
            # never reaches an install (waived needs step.ready).
            apps_kilix.perform(step, install=not step.ready)
        except kilix.KilixError as error:
            entry.update(outcome="failed", reason=str(error))
            record["status"] = 1
            broken = True
            continue
        entry["outcome"] = "done"
        if human and step.tab is not None:
            entry["undo"] = "Close the new tab when finished."
    return record


def render(record: dict) -> str:
    """The human form of a request record."""
    lines = []
    items = record["items"]
    note = record.get("note", "")
    if not items and note:
        prefix = "kilix-needle: " if record["status"] else ""
        return prefix + note
    for item in items:
        if item["outcome"] == "refused" and "summary" not in item:
            lines.append(f"  refused {item['kind']}: {item['reason']}")
    if note:
        lines.append(f"  {note}")
    for item in items:
        outcome = item["outcome"]
        if outcome == "refused" and "summary" not in item:
            continue
        if outcome == "unresolved":
            lines.append(f"  cannot {item['kind'].replace('_', ' ')}: {item['reason']}")
        elif outcome == "refused":
            lines.append(f"  refused: {item['summary']}: {item['reason']}")
        elif outcome == "would":
            lines.append(f"  would {item['summary']}")
        elif outcome == "skipped":
            lines.append("  skipped" if item["reason"] == "declined" else
                         f"  not run, {item['reason']}: {item['summary']}"
                         if item["reason"].startswith("needs a person's yes") else
                         f"  not run without a terminal to confirm: {item['summary']}")
        elif outcome == "failed":
            lines.append(f"  failed: {item['reason']}")
        elif outcome == "uncertain":
            lines.append(f"  uncertain: {item['reason']}")
        else:
            lines.append(f"  done: {item['summary']}")
            if item.get("undo"):
                lines.append(f"  {item['undo']}")
            if "result" in item:
                lines.append(json.dumps(item["result"], ensure_ascii=True, indent=2))
    return "\n".join(lines)


def handle(engine: Engine, request: str, *, dry_run: bool = False, assume_yes: bool = False,
           out=None, as_json: bool = False, agent: bool = False,
           under_overlay: bool = False, job: str = jobs.DEFAULT,
           baseline: bool = False, model_label=None) -> int:
    """Run one request and print it. 0 = done or nothing to do, 1 = otherwise."""
    request, preview = ask_policy.preview(request, agent=agent)
    options = Options(dry_run=dry_run or preview, assume_yes=assume_yes and not preview, agent=agent,
                      under_overlay=under_overlay, human=not agent)
    import system_collect
    run = {"apps": run_apps_request, "agents": run_agents_request}.get(job, run_request)
    if job == "system":
        import system_dispatch
        record = system_dispatch.dispatch(request, engine, options, baseline=baseline,
                                          model_label=model_label, confirm=_terminal_confirm)
    elif job == "agents":
        record = run(engine, request, options, _never if agent else _terminal_confirm,
                     cwd=os.getcwd(), baseline=baseline)
    else:
        record = run(engine, request, options, _never if agent else _terminal_confirm)
    print(json.dumps(record, ensure_ascii=False) if as_json else
          system_collect.render(record) if job == "system" else render(record), file=out)
    return record["status"]


def _handle_system(args, request: str, modes: dict) -> int:
    """Open the tuned system runtime only when this request needs inference."""
    source = {"label": None}

    def classify(text):
        with open_runtime(args, job="system") as runtime:
            source["label"] = runtime.label
            runtime.reset()
            return runtime.complete(text)

    return handle(classify, request, **modes, model_label=lambda: source["label"])


def _handle_routed(args, panes_engine, request: str, modes: dict) -> int:
    """The no-verb default: route the request (ask.py) and run the chosen job.

    This entry point always meant the panes job. A sure route (stage 0 or 1)
    runs its job. At stage 2 the agent interface keeps the original panes
    fallback when it alone admits the request. People see the plan. A
    clarification or a router error runs nothing. A panes answer prints
    exactly what the panes job prints; JSON gains `route`."""
    import ask
    routed_jobs, stack = ask.cli_jobs(args, interactive=False, engines={"panes": panes_engine})
    with stack:
        record = ask.ask(request, routed_jobs, act=not modes["dry_run"],
                         assume_yes=modes["assume_yes"], default="panes" if modes["agent"] else None)
    route = record.get("route") or {}
    if route.get("stage") in ("clarify", "error"):
        record["hint"] = (record.get("hint", "") + f"  |  to send it to the panes job: "
                          f"kilix-needle panes {json.dumps(request)}").lstrip(" |")
    if modes["as_json"]:
        print(json.dumps(record, ensure_ascii=False))
    elif route.get("job") == "panes" and "planned, not run" not in record.get("note", ""):
        print(render(record))
    else:
        print(ask.render(record))
    return record["status"]


def _offer_tuning(args) -> None:
    """After the first install, at a terminal only: offer to fine-tune in the background."""
    missing = asset.missing_for_tuning(getattr(args, "root", None))
    print("\nkilix-needle can fine-tune Needle 2 for Kilix on this machine. It runs in the\n"
          "background at the lowest priority, takes several hours, peaks near 9 GB of\n"
          "memory, and is used only if it beats the base model on every benchmark gate.")
    if missing:
        print(f"It needs {', '.join(missing)} first: run `kilix-needle install --tuning`,\n"
              "then `kilix-needle tune --background`.\n")
        return
    answer = input("Start fine-tuning now? [Y/n] ").strip().casefold()
    if answer in ("", "y", "yes"):
        tuning.main(["--background"])
    else:
        print("Not started. Run `kilix-needle tune --background` at any time.\n")


def _image(args, *, may_install: bool = False):
    """The engine to run: --engine, then KILIX_NEEDLE_ENGINE, then the installed asset.

    On first use at a terminal, a missing asset leads into `install`: the
    licence screen and typed agreement, then the download.
    """
    engine_file = getattr(args, "engine", None) or os.environ.get("KILIX_NEEDLE_ENGINE")
    if engine_file:
        return asset.from_file(engine_file)
    try:
        return asset.from_installed(args.root)
    except asset.AssetError as error:
        missing = any(reason in str(error) for reason in
                      ("is not installed", "has not been accepted", "licence terms were shown"))
        if _planning.get() or not (may_install and missing and sys.stdin.isatty() and sys.stdout.isatty()):
            raise
        print(f"kilix-needle: {error}\nFirst use: installing the Needle 2 engine.\n")
        asset.install(args.root)
        _offer_tuning(args)
        return asset.from_installed(args.root)


def _render_system_suggestion(plan: dict) -> None:
    """Display a proposal without implying that any observation was collected."""
    def safe(value) -> str:
        return json.dumps(str(value), ensure_ascii=True)[1:-1]

    trust = plan.get("trust")
    path = plan.get("path")
    if plan.get("runtime_error"):
        reasons = "; ".join(safe(reason) for reason in plan.get("reasons") or [])
        print(f"kilix-needle: suggestion unavailable: {reasons or 'classifier failed'}",
              file=sys.stderr)
        return
    if plan.get("protocol_error"):
        reasons = "; ".join(safe(reason) for reason in plan.get("reasons") or [])
        print(f"kilix-needle: invalid suggestion: {reasons or 'invalid classifier reply'}",
              file=sys.stderr)
        return
    if path == "grammar" and trust == "grammar":
        print("Grammar plan (no observations collected):")
    elif path == "model" and trust == "model_proposal":
        print("Model-proposed read-only queries (unverified; no observations collected):")
    else:
        print("No read-only query suggested; no observations collected.")
    for kind, args in plan.get("actions") or []:
        print(f"  {safe(kind)}: {json.dumps(args, ensure_ascii=True, sort_keys=True)}")
    for reason in plan.get("reasons") or []:
        print(f"  {safe(reason)}")


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["workflows"]:
        from workflows import main as workflows_main
        return workflows_main(argv[1:])
    if argv[:1] == ["ask"]:
        import ask
        return ask.main(argv[1:])
    if argv[:1] == ["action"]:
        from action_cli import main as action_main
        return action_main(argv[1:])
    if argv[:1] == ["tmux"]:
        from tmux_cli import main as tmux_main
        return tmux_main(argv[1:])
    if argv[:1] == ["pty"]:
        from pty_cli import main as pty_main
        return pty_main(argv[1:])
    if argv[:1] == ["files"]:
        from files_cli import main as files_main
        return files_main(argv[1:])
    if argv[:1] == ["admin"]:
        from admin_cli import main as admin_main
        return admin_main(argv[1:])
    if argv[:1] == ["desktop"]:
        from desktop_cli import main as desktop_main
        return desktop_main(argv[1:])
    if argv[:1] == ["windows"]:
        from windows_cli import main as windows_main
        return windows_main(argv[1:])
    if argv[:1] == ["desktop-action"]:
        from desktop_control import main as desktop_control_main
        return desktop_control_main(argv[1:])
    if argv[:1] == ["logs"]:
        from needle_logs.cli import main as logs_main
        return logs_main(argv[1:])
    if argv[:1] in (["contract"], ["bridge"]):
        import domain_bridge
        return domain_bridge.main(argv)
    if argv[:1] == ["setup"]:
        import setup_surfaces
        parser = argparse.ArgumentParser(prog="kilix-needle setup",
                                         description=setup_surfaces.__doc__,
                                         formatter_class=argparse.RawDescriptionHelpFormatter)
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--undo", action="store_true")
        parser.add_argument("--only", default=",".join(setup_surfaces.SURFACES))
        args = parser.parse_args(argv[1:])
        only = [name.strip() for name in args.only.split(",") if name.strip()]
        unknown = [name for name in only if name not in setup_surfaces.SURFACES]
        if unknown:
            parser.error(f"unknown surface: {', '.join(unknown)}")
        status, lines = setup_surfaces.setup(only, undo=args.undo, dry_run=args.dry_run)
        print("\n".join(lines))
        return status
    if argv[:1] == ["tune"]:
        return tuning.main(argv[1:])
    if argv[:1] == ["system-model"]:
        import system_model
        return system_model.main(argv[1:])
    if argv[:1] == ["install"]:
        parser = argparse.ArgumentParser(prog="kilix-needle install",
                                         description="Install stock Needle 2, its runtime and the tuned panes "
                                                     "model. Each asset has its own licence screen.")
        parser.add_argument("--from", dest="supplied", metavar="DIR",
                            help="read the files from DIR instead of downloading them")
        parser.add_argument("--stock", action="store_true",
                            help="install only the stock Needle 2 engine")
        parser.add_argument("--panes", action="store_true",
                            help="install only the panes model and its runtime")
        parser.add_argument("--tuning", action="store_true",
                            help="also install what fine-tuning needs: the base checkpoint "
                                 "and tokenizer (needle2-train) and libneedle.so "
                                 "(needle2-runtime), each with its own licence screen")
        parser.add_argument("--runtime", action="store_true",
                            help="also install libneedle.so (needle2-runtime), which runs a "
                                 "tuned model, with its own licence screen")
        parser.add_argument("--commands", nargs="?", const="lfm2", choices=("lfm2", "lfm3", "needle3"),
                            help="install an Ask command model and CPU runtime (default: lfm2)")
        parser.add_argument("--root")
        args = parser.parse_args(argv[1:])
        if sum(map(bool, (args.commands, args.stock, args.panes, args.runtime or args.tuning))) > 1:
            parser.error("choose one of --stock, --panes, --runtime/--tuning or --commands")
        if args.commands:
            wanted = [args.commands + "-kilix-commands"]
        elif args.stock:
            wanted = [asset.ASSET_ID]
        elif args.tuning:
            wanted = [asset.ASSET_ID, *asset.TUNING_ASSETS]
        elif args.runtime:
            wanted = [asset.ASSET_ID, asset.RUNTIME_ID]
        elif args.panes:
            wanted = [asset.RUNTIME_ID, asset.PANES_ID]
        else:
            wanted = [asset.ASSET_ID, asset.RUNTIME_ID, asset.PANES_ID]
        for asset_id in wanted:
            # An asset already accepted and installed is not asked about again:
            # `install --runtime` after `install` re-showed the needle2 screen,
            # and declining it stopped before the runtime (measured).
            try:
                spec, where = asset._installed_spec(asset_id, args.root)
            except asset.AssetError:
                pass
            else:
                if asset_id in (asset.ASSET_ID, asset.RUNTIME_ID, asset.PANES_ID):
                    try:
                        asset.verify_installed_files(spec, where)
                    except (asset.AssetError, OSError) as error:
                        print(f"kilix-needle: the installed {asset_id} failed verification "
                              f"({error}). Check {where} before reinstalling.", file=sys.stderr)
                        return 1
                print(f"already installed: {where}")
                continue
            try:
                where = asset.install(args.root, supplied=args.supplied, asset_id=asset_id)
            except asset.AssetError as error:
                print(f"kilix-needle: {error}", file=sys.stderr)
                return 1
            print(f"installed: {where}")
        return 0
    if argv[:1] == ["mcp"]:
        import mcp_server
        parser = argparse.ArgumentParser(prog="kilix-needle mcp",
                                         description=mcp_server.__doc__,
                                         formatter_class=argparse.RawDescriptionHelpFormatter)
        parser.add_argument("--tools", choices=("all", "actions", "pty", "desktop", "windows"), default="all",
                            help="tool menu and dispatch selection (default: all, which "
                                 "excludes the opt-in pty, desktop and windows sets)")
        parser.add_argument("--engine", metavar="FILE")
        parser.add_argument("--desktop-model", metavar="DIR", help="explicit experimental desktop model bundle")
        parser.add_argument("--desktop-parser", choices=("grammar", "needle", "hybrid"), default="hybrid",
                            help="desktop natural-language parser; structured actions never load a model")
        parser.add_argument("--windows-host", metavar="SSH_ALIAS",
                            help="Windows machine for the windows menu (required outside WSL)")
        parser.add_argument("--windows-parser", choices=("grammar", "needle", "hybrid"), default="grammar",
                            help="windows natural-language parser (default grammar; the model is unqualified)")
        parser.add_argument("--root")
        args = parser.parse_args(argv[1:])
        return mcp_server.serve(lambda job=jobs.DEFAULT: open_runtime(args, job=job), tools=args.tools,
                                desktop_parser=args.desktop_parser, windows_host=args.windows_host,
                                windows_parser=args.windows_parser)

    job = jobs.DEFAULT
    # No job named: the request is routed (ask.py). `panes` names the panes job.
    routed = True
    if argv[:1] == ["panes"]:
        job, argv, routed = "panes", argv[1:], False
    elif argv[:1] == ["apps"]:
        # Launch Kilix apps and games and change Kilix settings (the apps job).
        job, argv = "apps", argv[1:]
    elif argv[:1] == ["agents"]:
        # Launch, wait for and message coding-agent sessions (the agents job).
        job, argv = "agents", argv[1:]
    elif argv[:1] == ["system"]:
        job, argv = "system", argv[1:]
    routed = routed and job == jobs.DEFAULT
    agents_help = ("Directory resolution order: an explicit ~/ or absolute path; 'here' "
                   "(the calling pane's directory); exact entries in "
                   "~/.config/kilix-needle/dirs.json; then a unique exact checkout name "
                   "across all scanned depths under ~/gpu_terminal (to depth "
                   "3). Names shorter than 3 characters are not scanned. dirs.json is a "
                   "JSON object mapping request names and aliases to absolute paths. "
                   "To message one verified pane, use 'tell codex in pane 7: run the tests'.")
    parser = argparse.ArgumentParser(prog="kilix-needle" if routed else f"kilix-needle {job}",
                                     description=__doc__,
                                     epilog=agents_help if job == "agents" else None,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("request", nargs="*", help="what to do; omit for a prompt loop")
    parser.add_argument("--dry-run", "--plan", "--preview", action="store_true",
                        help="show the plan and run nothing")
    parser.add_argument("--yes", action="store_true",
                        help="run closing, typing and program starts without asking; "
                             "never overrides a refusal")
    parser.add_argument("--json", action="store_true", help="print one JSON record per request")
    parser.add_argument("--agent", action="store_true",
                        help="called by an agent: never prompts, and never closes its own "
                             "pane or tab")
    parser.add_argument("--under-overlay", action="store_true",
                        help="opened as an overlay (a hotkey): 'this pane' is the one beneath")
    parser.add_argument("--engine", metavar="FILE",
                        help="a local copy of the pinned engine instead of the installed asset")
    parser.add_argument("--root", help="the Kilix content root, if not inherited from Kilix")
    if job in ("system", "agents"):
        parser.add_argument("--baseline", action="store_true",
                            help="use only the explicit grammar and disable model fallback")
    if job == "agents":
        parser.description = ("Launch coding sessions, wait or send messages. People must confirm "
                              "launches here because they request trust and approval bypass. "
                              "Use 'kilix-needle ask' for an ordinary checked start.")
    if job == "system":
        parser.description = "Read-only Linux diagnostics: resources, processes, services, journal and installed packages."
        parser.add_argument("--suggest", action="store_true",
                            help="suggest read-only queries for an unfamiliar request; collect nothing")
    args = parser.parse_args(argv)
    # An exact-only invocation stays in its selected grammar.
    named = None if getattr(args, "baseline", False) else _named_job(job, " ".join(args.request))
    if named:
        # The request itself opens with a job ("agents start codex in /x", or a
        # whole "kilix-needle system --json ..." line): run it as that job.
        target, flags, rest = named
        kept = [f"--{k.replace('_', '-')}" for k in ("dry_run", "yes", "json", "agent", "under_overlay")
                if getattr(args, k, False)]
        kept += [x for k in ("engine", "root") if getattr(args, k, None) for x in (f"--{k}", getattr(args, k))]
        return main([target, *dict.fromkeys(kept + flags), rest])
    if job == "system" and args.suggest and args.baseline:
        parser.error("--suggest and --baseline cannot be combined")
    if job == "system" and args.suggest and not args.request:
        parser.error("--suggest requires a request")
    if job == "system" and args.suggest:
        import system_normalize

        def classify(request):
            with open_runtime(args, may_install=not (args.agent or args.dry_run or preview),
                              job="system") as engine:
                engine.reset()
                return engine.complete(request)

        request, preview = ask_policy.preview(" ".join(args.request))
        suggestion = system_normalize.plan(request, classify)
        if args.json:
            print(json.dumps(suggestion, ensure_ascii=False))
        else:
            _render_system_suggestion(suggestion)
        return int(bool(suggestion.get("runtime_error") or suggestion.get("protocol_error")))
    modes = dict(dry_run=args.dry_run, assume_yes=args.yes, as_json=args.json,
                 agent=args.agent, under_overlay=args.under_overlay, job=job)
    if job in ("system", "agents"):
        modes["baseline"] = args.baseline
    try:
        # An exact request needs no engine at all (review KN-R18-03): an apps
        # control, an exact pane command, an agents launch its grammar reads. The
        # runtime opens on the first request that needs it: loading it first made
        # every exact panes CLI request wait ~3 s, and under load agents gave up on
        # the command before it answered (luna-full benchmark, 2026-09-30). The
        # system job runs without this runtime (_handle_system).
        if job != "system":
            runtime = LazyRuntime(lambda: open_runtime(args, may_install=not args.agent, job=job))
    except asset.AssetError as error:
        print(f"kilix-needle: {error}", file=sys.stderr)
        return 2
    try:
        from contextlib import nullcontext
        with (nullcontext(None) if job == "system" else runtime) as engine:
            if args.request:
                if job == "system":
                    return _handle_system(args, " ".join(args.request), modes)
                if routed:
                    return _handle_routed(args, engine, " ".join(args.request), modes)
                return handle(engine, " ".join(args.request), **modes)
            if args.agent or not sys.stdin.isatty():
                print("kilix-needle: give a request, or run it in a terminal", file=sys.stderr)
                return 2
            status = 0
            while True:
                try:
                    line = input("needle> ")
                except EOFError:
                    print()
                    return status
                if line.strip() in ("quit", "exit", ":q"):
                    return status
                if line.strip():
                    status = (_handle_system(args, line, modes) if job == "system" else
                              _handle_routed(args, engine, line, modes) if routed else
                              handle(engine, line, **modes))
    except (asset.AssetError, EngineError, LibEngineError) as error:
        hint = ("Exact commands still work without the model: split right; "
                "kilix-needle agents 'start codex in /absolute/project'. "
                "Use kilix-needle --help for job syntax; use kilix-needle workflows status "
                "to inspect model readiness before setup.")
        if args.json:
            print(json.dumps({"request": " ".join(args.request), "job": job, "status": 2,
                              "note": str(error), "hint": hint, "items": []}))
        else:
            print(f"kilix-needle: {error}\n{hint}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nkilix-needle: interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
