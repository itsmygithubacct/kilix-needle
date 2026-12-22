"""Read a plain request with the command grammar or route it to a job.

    kilix-needle ask [--plan] [--json] [--explain] [--job JOB] [--agent] [--yes] REQUEST
    kilix-needle ask --interactive [--hold] [--] REQUEST

One exact read, installed app, PDF, blank pane or tab, focus, layout, resize,
rename, ordinary agent start or explicit message to one verified session can
run immediately. Close, shell input, program starts, settings changes, possible
installs and batches require consent. Use KILIX_ASK_CONFIRM=always to review
every human request. A plan or preview never authorizes an action.

The router reads the request text only. When unsure, it shows the one
admitted plan or asks for a clearer request. An unsure human route never acts.

A clarification writes each accepted phrasing as `JOB: PHRASE`. A request that
opens with a runnable job's label names its job, as --job does: the words after
the label go to that job unchanged, without routing.

Jobs that need arguments a sentence cannot carry (tmux: a socket; logs: a file or
session) and the opt-in pty and desktop tools are named, never run, so routing
grants no access their own entry points do not.

--interactive (the `kilix ask` launcher verb, Run dialog and voice) shows
the result or asks for consent on a checked plan. Exit codes are
0 when done or nothing to do, 3 when no job takes the request and nothing was
offered (the route is none, or unsure with no job's plan admitting it), 1 when
refused, declined, or otherwise not run, 2 on a usage error. --yes without
--plan, --json, --agent or --job uses the same 3.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import sys

import ask_policy
import history
import router

# One accepted phrasing per job, for clarifications and refusals.
PHRASES = {
    "panes": "split right and run htop",
    "apps": "open the pdf viewer",
    "agents": "start codex in /abs/dir",
    "files": "find pdf files in Downloads",
    "system": "show memory",
    "logs": 'search the session in pane 12 for "error"',
    "tmux": "list sessions (with --socket /abs/socket)",
    "pty": "list sessions",
    "desktop": 'focus window "Notes"',
}
_CLI = {"panes": "kilix-needle", "apps": "kilix-needle apps", "agents": "kilix-needle agents",
        "files": "kilix-needle files", "system": "kilix-needle system"}
_MCP = {"panes": "kilix_plan / kilix_act", "apps": "kilix_apps_plan / kilix_apps_act",
        "agents": "kilix_agents_plan / kilix_agents_act", "files": "kilix_files_plan / kilix_files_read",
        "system": "kilix_system_plan / kilix_system_read"}


_LABEL = re.compile(r"[ \t]*([A-Za-z]+)[ \t]*:[ \t]*(?=\S)")


def labelled(request: str) -> tuple[str | None, str]:
    """(job, rest) when the request opens with a runnable job's label, as the
    clarification hint writes it; otherwise (None, request)."""
    match = _LABEL.match(request)
    if match and match[1].casefold() in router.RUNS:
        return match[1].casefold(), request[match.end():]
    return None, request


def admits(job: str, record: dict) -> bool:
    """Whether a job's plan (dry run) would do something for the request."""
    if not isinstance(record, dict):
        return False
    if job == "files":
        return record.get("status") == 0 and bool(record.get("plan"))
    return any(isinstance(item, dict) and item.get("outcome") in ("would", "done", "skipped")
               for item in record.get("items") or [])


class Jobs:
    """Runs one job's plan or act, given each caller's engines and consent.

    engine(job) returns the job's (lazy) engine; system(job) the system
    classifier; confirm asks a person; agents_cwd is the caller's directory for
    the agents job's 'here'; files_cwd is the files job's 'here'."""

    def __init__(self, engine, classify_system, *, confirm, agent: bool,
                 agents_cwd=None, files_cwd=None, under_overlay: bool = False,
                 commands=None, suggest=None):
        self.engine, self.classify_system = engine, classify_system
        self.confirm, self.agent = confirm, agent
        self.agents_cwd, self.files_cwd, self.under_overlay = agents_cwd, files_cwd, under_overlay
        self.commands, self.suggest = commands, suggest
        self.review = None

    def run(self, job: str, request: str, *, dry_run: bool, assume_yes: bool = False) -> dict:
        import needle_cli
        if self.commands is not None and self.commands.recognizes(request):
            decision = self.commands.decide(request)
            if decision.admission.job not in (None, job):
                return {'request': request, 'status': 1, 'items': [],
                        'note': 'the complete command does not belong to the selected job'}
            return self.commands.run(request, dry_run=dry_run, assume_yes=assume_yes,
                                     confirm=self.confirm, human=not self.agent)
        # Advance consent cannot stand in for an elevated launch review.
        options = needle_cli.Options(dry_run=dry_run,
                                     assume_yes=assume_yes and not dry_run and job != "agents",
                                     agent=self.agent, under_overlay=self.under_overlay,
                                     human=not self.agent, review=self.review)
        if job == "system":
            import system_dispatch
            source = {"label": None}

            def classify(text):
                token = needle_cli._planning.set(dry_run)
                try:
                    engine = self.classify_system()
                    source["label"] = getattr(engine, "label", "model proposal")
                    engine.reset()
                    return engine.complete(text)
                finally:
                    needle_cli._planning.reset(token)

            return system_dispatch.dispatch(request, classify, options,
                                            model_label=lambda: source["label"], confirm=self.confirm)
        if job == "files":
            import files_cli
            return files_cli.run(request, dry_run=dry_run, cwd=self.files_cwd, agent=self.agent,
                                 require_caller_cwd=True, confirm=self.confirm,
                                 assume_yes=options.assume_yes, review=self.review)
        if job == "agents":
            record = needle_cli.run_agents_request(self.engine("agents"), request, options,
                                                   self.confirm, cwd=self.agents_cwd)
        elif job == "apps":
            record = needle_cli.run_apps_request(self.engine("apps"), request, options, self.confirm)
        else:
            record = None
        if record is not None:
            # A job can fail after acting. Never replace its receipt with
            # another proposal for the compact command tools.
            if (self.commands is not None and self.commands.backend != 'grammar' and not admits(job, record)
                    and not record.get("items")):
                # Without a complete reading no command model can admit
                # an agent action. Preserve the job's specific refusal.
                if job == "agents" and not self.commands.model_only:
                    return record
                return self.commands.run(request, dry_run=dry_run, assume_yes=assume_yes,
                                         confirm=self.confirm, human=not self.agent)
            return record
        if job == "panes":
            return needle_cli.run_request(self.engine("panes"), request, options, self.confirm)
        raise ValueError(f"ask does not run the {job} job")


# Inside WSL the desktop is Windows': a desktop request is the windows job's.
_WINDOWS = ("kilix-needle windows", "kilix_windows_read / plan / act (kilix-needle mcp --tools windows)",
            "Windows applications and their windows, from WSL")
_WINDOWS_PHRASE = 'open notepad then type "hello"'


def _named(job: str, request: str) -> dict:
    cli, tools, what = router.NAMED[job]
    phrase = PHRASES[job]
    if job == "desktop":
        import desktop_windows
        if desktop_windows.in_wsl():
            job, phrase = "windows", _WINDOWS_PHRASE
            cli, tools, what = _WINDOWS
    if job == "logs":
        search = router.log_search(request)
        if search:
            pane, term = search
            option = [f"--query={term}"] if term.startswith("-") else ["--query", term]
            command = shlex.join(["kilix-needle", "logs", "search", "--session", pane, *option])
            hint = f"{command}  (MCP: {tools})"
        else:
            hint = f"{cli} --help  (MCP: {tools}); select a session, or a file and provider"
    else:
        hint = f"{cli} {shlex.quote(request)}  (MCP: {tools}); accepted form: {phrase}"
    return {"request": request, "status": 1, "items": [],
            "note": f"this reads as a request for the {job} job ({what}); ask names it but does not run it",
            "hint": hint}


def _none(request: str) -> dict:
    return {"request": request, "status": 1, "items": [],
            "note": "no kilix-needle job does this",
            "hint": "jobs: " + "  |  ".join(f"{job}: {PHRASES[job]}" for job in router.RUNS)}


def _clarify(request: str, candidates: list, note: str = "") -> dict:
    if set(candidates) == {"pty", "tmux"}:
        return {"request": request, "status": 1, "items": [],
                "note": note or "Choose the session controller. Nothing was run.",
                "hint": "  |  ".join(f"{router.NAMED[job][0]} 'list sessions'"
                                     for job in ("pty", "tmux"))}
    shown = [job for job in candidates if job in PHRASES] or list(router.RUNS)
    return {"request": request, "status": 1, "items": [],
            "note": note or "not sure which job this is for; nothing was run",
            "hint": "say it as one of: " + "  |  ".join(f"{job}: {PHRASES[job]}" for job in shown)
                    + "  (two jobs' work goes as two requests)"}


_COMMAND_MODELS = ("lfm2", "lfm3", "needle3")


def suggester(commands=None):
    """How Ask suggests a wording for a request that planned nothing, or None
    when that is off. `commands` is the command session, whose model's own
    proposal for the request is one source of a wording."""
    import commands_selection
    try:
        value, source = commands_selection.suggest_choice()
    except (OSError, ValueError):
        return None
    if value == "off":
        return None

    def suggest(request, record=None):
        import commands_suggest
        record = record or {}
        made = record.get("interpretation") if record.get("interpretation") in _COMMAND_MODELS else None
        backend = made or (commands.backend if commands is not None and commands.backend in _COMMAND_MODELS else None)

        def propose():
            if made:
                return record.get("calls")      # the model was already asked; admission refused its proposal
            decision = commands.decide(request)
            return decision.calls if decision.source in _COMMAND_MODELS else None

        choose = None
        if value != "model":
            try:
                decider = commands_suggest.Decider(value)
            except commands_suggest.SuggestError:
                return None
            choose = decider.choose
            if source == "default":
                # Nobody chose this model: ask it only where the server lists it, and look
                # that up only once a question is about to be asked.
                listed = []

                def choose(state, question, options):
                    if not listed:
                        listed.append(commands_suggest.available(value))
                    if not listed[0]:
                        raise commands_suggest.SuggestError(f"the decision model {value} is not on the local Ollama server")
                    return decider.choose(state, question, options)
        found = commands_suggest.suggest(request, choose, propose=propose if backend else None)
        if not found:
            return None
        return {**found, "model": backend if found["source"] == "proposal" else value}
    return suggest


def _suggest(jobs, request: str, record: dict) -> None:
    """A request that planned and ran nothing may get a wording the command
    grammar reads. It is offered, never run: sending it is a new request."""
    suggest = getattr(jobs, "suggest", None)
    if suggest is None or not record.get("status") or record.get("items") or record.get("plan"):
        return
    named, text = labelled(request)
    if named is not None:
        return
    try:
        found = suggest(text, record)
    except Exception:       # noqa: BLE001 - a suggestion never breaks a request
        return
    if found:
        record["suggestion"] = found
        record["hint"] = "  |  ".join(part for part in (f"did you mean: {found['request']}", record.get("hint"))
                                      if part)


def ask(request: str, jobs: Jobs, *, act: bool, assume_yes: bool = False,
        job: str | None = None, route: router.Route | None = None,
        default: str | None = None) -> dict:
    """`_ask`, and for a request that no job was chosen for and that planned
    nothing, the suggester's wording when one is configured."""
    preview = False
    if isinstance(request, str):
        named, body = labelled(request)
        inner, preview = ask_policy.preview(body, agent=getattr(jobs, "agent", False))
        if preview:
            if not inner:
                return {"request": request, "status": 1, "items": [], "preview": True,
                        "note": "Give the request to preview.", "route": router.Route(0, "none").record()}
            request = f"{named}: {inner}" if named else inner
            act = assume_yes = False
    record = _ask(request, jobs, act=act, assume_yes=assume_yes, job=job, route=route, default=default)
    if preview:
        record["preview"] = True
    if not preview and job is None and route is None:
        _suggest(jobs, request, record)
    return record


def _ask(request: str, jobs: Jobs, *, act: bool, assume_yes: bool = False,
         job: str | None = None, route: router.Route | None = None,
         default: str | None = None) -> dict:
    """One routed request, as the chosen job's record plus a `route` block.

    `job` skips routing; `route` reuses one already made (an interactive act
    after its plan), so the act runs on exactly the job the plan showed.

    `default` is the job an entry point always meant before routing (the
    no-verb CLI: panes). At stage 2, when that job's plan is the only one that
    admits the request, it runs as it did before routing, with its own checks
    and consent. A clarification or a router error never acts."""
    if not isinstance(request, str) or not request.strip():
        raise ValueError("ask needs a request")
    given = request
    named, request = labelled(request)
    if named is not None:
        chosen = route.job if route is not None else job
        if chosen is None:
            job = named
        elif chosen != named:
            raise ValueError(f"the request names the {named} job, not {chosen}")
    commands = getattr(jobs, 'commands', None)
    if commands is not None and (
            route is None and job is None and commands.recognizes(request)
            or route is not None and route.stage == 0 and route.job == 'commands'):
        record = commands.run(request, dry_run=not act, assume_yes=assume_yes,
                              confirm=jobs.confirm, human=not jobs.agent)
        record['route'] = router.Route(0, 'commands').record()
        with history.routed(record['route']):
            _record_unsure(request, record, act)
        return record
    if route is not None:
        # A route made by the caller: an interactive act after its plan.
        if route.stage not in (0, 1, "forced") or not (
                route.job in router.RUNS or route.job == "none" or route.job in router.NAMED):
            raise ValueError("ask runs only a sure route to a job")
    elif job is not None:
        if job not in router.RUNS:
            raise ValueError(f"--job takes one of {', '.join(router.RUNS)}")
        route = router.Route("forced", job,
                             note=f"the request names the {job} job" if named else "")
    else:
        try:
            route = router.route(request)
        except Exception as error:      # noqa: BLE001 - a router failure fails closed
            route = router.Route("error", None, note=f"router failed: {type(error).__name__}")
    if route.stage in (0, 1, "forced"):
        if route.job == "none":
            record = _none(request)
        elif route.job in router.NAMED:
            record = _named(route.job, request)
        else:
            # A labelled or --job request that the command session answers is
            # recorded as the unlabelled one is (the job's own engines record
            # the rest), with the label kept as given.
            recorded = commands is not None and commands.recognizes(request)
            with history.routed(route.record()):
                record = jobs.run(route.job, request, dry_run=not act, assume_yes=assume_yes)
                if recorded:
                    _record_unsure(given, record, act, checked=request)
        record["route"] = route.record()
        return record
    if route.stage == "multi":
        record = _clarify(request, route.candidates,
                          f"this asks for {' and '.join(route.candidates)} work at once; "
                          "nothing was run. Send each part as its own request")
        record["route"] = route.record()
        with history.routed(route.record()):
            _record_unsure(request, record, act)
        return record
    # Stage 2: the candidates' plans decide; a plan runs nothing and is not recorded.
    plans, failures = {}, {}
    for candidate in route.candidates:
        if candidate in router.RUNS:
            try:
                with history.quiet():
                    plans[candidate] = jobs.run(candidate, request, dry_run=True)
            except Exception as error:      # noqa: BLE001 - a failing plan admits nothing
                plans[candidate], failures[candidate] = None, error
    admitted = [c for c in route.candidates
                if (c in plans and admits(c, plans[c])) or (c in router.NAMED and c in route.claims)]
    if not admitted and default in failures:
        # The entry point's own job could not plan (its model is missing, say):
        # its error, with its recovery hint, is the answer it always gave.
        raise failures[default]
    if len(admitted) == 1 and admitted[0] in plans:
        chosen = admitted[0]
        route.job = chosen
        if act and route.stage == 2 and chosen == default:
            route.note = f"unsure; only the {chosen} job's plan admits it, and this entry point is that job"
            with history.routed(route.record()):
                record = jobs.run(chosen, request, dry_run=False, assume_yes=assume_yes)
            record["route"] = route.record()
            return record
        record = dict(plans[chosen])
        if act:
            record["status"] = 1
            record["note"] = (f"unsure route: only the {chosen} job's plan admits this, so it was "
                              "planned, not run")
            record["hint"] = f"to run it, send it to that job: {_CLI[chosen]} {shlex.quote(request)} " \
                             f"(MCP: {_MCP[chosen]})"
    elif len(admitted) == 1:
        route.job = admitted[0]
        record = _named(admitted[0], request)
    else:
        route.stage = "clarify"
        record = _clarify(request, route.candidates,
                          route.note and "the router is unavailable; nothing was run")
    record["route"] = route.record()
    if route.stage == "clarify" and not (admitted or failures or route.note):
        record["route"]["unmatched"] = True
    with history.routed(record["route"]):
        _record_unsure(request, record, act)
    return record


def _record_unsure(request: str, record: dict, act: bool, checked: str | None = None) -> None:
    """A stage-2, clarified or command-session request is recorded once, under
    the job `ask`. `checked` is the text the job saw, when a label was removed."""
    try:
        options = type("Options", (), {"agent": True, "dry_run": not act, "assume_yes": False})()
        engine = type("Engine", (), {"label": "router"})()
        history.record("ask", request, checked, engine, None, options, record, 0.0)
    except Exception:       # noqa: BLE001
        pass


def describe(route: dict) -> str:
    """One line for a person: where the request went and why."""
    stage, job = route.get("stage"), route.get("job")
    p = f" (p={route['p']:.2f})" if route.get("p") is not None else ""
    if stage == 0:
        head = f"route: {job}, read exactly by its grammar{p}"
    elif stage == 1:
        head = f"route: {job}{p}"
    elif stage == "forced":
        head = f"route: {job} ({route.get('note') or 'chosen with --job'})"
    elif stage == 2 and job:
        head = f"route: unsure; only the {job} job's plan admits it{p}"
    elif stage == "multi":
        head = f"route: two jobs' work ({', '.join(route.get('candidates') or [])})"
    else:
        head = "route: unsure" + (f"; candidates {', '.join(route.get('candidates') or [])}"
                                  if route.get("candidates") else "")
    alternatives = route.get("alternatives")
    if alternatives and stage != "forced":
        head += "; next: " + ", ".join(f"{j} {q:.2f}" for j, q in alternatives)
    return head


def render(record: dict) -> str:
    import needle_cli
    route = record.get("route") or {}
    job = route.get("job")
    if 'operation_id' in record and 'interpretation' in record:
        import commands_ask
        body = commands_ask.render(record)
    elif job == "system" and "query_source" in record:
        import system_collect
        body = system_collect.render(record)
    elif job == "files" and "plan" in record:
        import files_cli
        body = files_cli.render(record)
    else:
        body = needle_cli.render(record)
    lines = [describe(route), body]
    if record.get("hint"):
        lines.append(f"  hint: {record['hint']}")
    return "\n".join(line for line in lines if line)


def explain(request: str) -> str:
    model = router.model()
    claims = ["logs"] if router.log_search(request) is not None else router.claims(request)
    lines = [f"claims: {', '.join(claims) or 'none'}"]
    if model is None:
        return "\n".join(lines + ["This package routes by exact grammar."])
    for job, p in model.rank(request)[:4]:
        top = ", ".join(f"{k!r} {v:+.2f}" for k, v in model.explain(request, job, 5))
        lines.append(f"{job:8} {p:.3f}  {top}")
    lines.append(f"threshold {model.threshold:.2f}")
    return "\n".join(lines)


def cli_jobs(args, *, interactive: bool, engines: dict | None = None) -> tuple:
    """Jobs for the CLI: lazy engines per job, the person's terminal for consent.
    `engines` supplies engines the caller already holds (and closes)."""
    import contextlib
    import needle_cli
    stack = contextlib.ExitStack()
    engines = dict(engines or {})
    backend = getattr(args, 'commands_backend', None)
    commands = None
    if backend:
        import commands_ask
        import commands_models
        providers = stack.enter_context(commands_models.Providers(
            backend, candidate=args.commands_candidate, bundle=args.commands_bundle,
            root=getattr(args, 'root', None), manifest=getattr(args, 'commands_manifest', None)))
        commands = commands_ask.Session(
            backend, provider=providers.get, cwd=os.getcwd(),
            model_only=args.commands_model_only, operation_id=args.operation_id)
    elif not args.agent:
        # Bare human CLI. Prefer the same checked launch, PDF and messaging
        # protocol as Ask. Other requests retain the caller's job engines.
        import commands_ask
        commands = commands_ask.Session(cwd=os.getcwd())

    def engine(job):
        if backend:
            if job == 'apps':
                return commands_ask.Catalog('catalog grammar')
            if job == 'system' and backend != 'grammar':
                return commands_ask.NoProposal(f'system grammar ({backend} selected for commands)')
            return commands_ask.NoProposal()
        if job not in engines:
            engines[job] = stack.enter_context(needle_cli.LazyRuntime(
                lambda: needle_cli.open_runtime(args, may_install=not args.agent and not interactive,
                                                job=job)))
        return engines[job]

    def classify_system():
        return engine("system")

    confirm = needle_cli._never if args.agent else needle_cli._terminal_confirm
    cwd = os.getcwd()
    jobs = Jobs(engine, classify_system, confirm=confirm, agent=args.agent,
                agents_cwd=cwd, files_cwd=cwd,
                under_overlay=getattr(args, "under_overlay", False), commands=commands,
                suggest=None if args.agent else suggester(commands))
    return jobs, stack


# Exit status when no job takes the request and nothing was offered: the route
# was "none", or unsure with no job's plan admitting it. Callers such as
# `kilix ask` use it to try their own fallbacks; any other failure stays 1.
NO_JOB = 3
# Items a plan completes on its own: the pane and tab inventory reads them.
READS = ("list_tabs", "list_panes")


def no_job(route: dict) -> bool:
    """Only a sure "none" or a completed candidate search with zero admissions."""
    stage, job = route.get("stage"), route.get("job")
    return (stage in (0, 1, "forced") and job == "none") or (stage == "clarify" and route.get("unmatched") is True)


def _yes(question: str) -> bool:
    if not sys.stdin.isatty():
        return False
    sys.stdout.write(question)
    sys.stdout.flush()
    return sys.stdin.readline(16).strip().casefold() in ("y", "yes")


def interactive(request: str, jobs: Jobs) -> int:
    """Show a question only when the resolved human plan requires consent."""
    jobs.review = ask_policy.Review()
    try:
        return _interactive(request, jobs)
    finally:
        jobs.review = None


def _interactive(request: str, jobs: Jobs) -> int:
    plan = ask(request, jobs, act=False)
    if plan.get("preview"):
        print(render(plan))
        return int(bool(plan.get("status")))
    route = plan["route"]
    runnable = set(router.RUNS) | ({'commands'} if getattr(jobs, 'commands', None) else set())
    # "forced" here is a request that names its job; --job cannot reach it.
    if route.get("stage") not in (0, 1, "forced") or route.get("job") not in runnable \
            or plan.get("status") != 0 or not admits(route["job"], plan):
        print(render(plan))
        return NO_JOB if no_job(route) else 1
    items = [item for item in plan.get("items") or [] if isinstance(item, dict)]
    if plan.get("status") == 0 and items and all(
            item.get("outcome") == "done" and item.get("kind") in READS for item in items):
        print(render(plan))
        return 0  # the plan already read the panes or tabs; nothing is left to confirm
    confirmed = False
    if plan.get("needs_confirmation") is not False:
        print(render(plan))
        confirmed = _yes("Do it? [y/N] ")
        if not confirmed:
            print("not run")
            return 1
        jobs.review.confirmed = True
    # Never turn an automatic decision into an advance yes. The execution
    # path checks the effect and target again.
    done = ask(request, jobs, act=True, assume_yes=confirmed,
               route=router.Route(route["stage"], route["job"], route.get("p"), route.get("margin"),
                                  [tuple(a) for a in route.get("alternatives") or []],
                                  list(route.get("claims") or [])))
    print(render(done))
    return 0 if done.get("status") == 0 else 1


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="kilix-needle ask", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("request", nargs="*", help="what to do, in plain words")
    parser.add_argument("--plan", "--preview", "--dry-run", dest="plan", action="store_true",
                        help="route and plan; run nothing")
    parser.add_argument("--json", action="store_true", help="print the record as JSON")
    parser.add_argument("--explain", action="store_true",
                        help="print the router's ranking and the features behind it")
    parser.add_argument("--job", choices=router.RUNS, help="skip routing and use this job")
    parser.add_argument("--yes", action="store_true",
                        help="run closing, typing and program starts without asking; "
                             "never overrides a refusal or an unsure route")
    parser.add_argument("--agent", action="store_true", help="called by an agent: never prompts")
    parser.add_argument("--interactive", action="store_true",
                        help="show the result or review a plan that needs consent")
    parser.add_argument("--hold", action="store_true",
                        help="with --interactive: wait for Enter before exiting")
    parser.add_argument("--under-overlay", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--engine", metavar="FILE", help=argparse.SUPPRESS)
    parser.add_argument("--root", help=argparse.SUPPRESS)
    import commands_selection
    parser.add_argument('--commands-backend', choices=commands_selection.BACKENDS,
                        help='command interpreter (saved preference; otherwise lfm2 when it is '
                             'installed, else grammar); grammar skips model loading')
    parser.add_argument('--commands-candidate', help='override the installed Needle3 model with a verified local candidate manifest')
    parser.add_argument('--commands-bundle', help='local LFM2 bundle matching the selected release pins')
    parser.add_argument('--commands-manifest', help='explicit LFM2 artifact manifest for a local bundle')
    parser.add_argument('--commands-model-only', action='store_true',
                        help='measure model proposals without the command grammar fast path')
    parser.add_argument('--operation-id', help='reuse an incomplete command operation without replaying actions')
    args = parser.parse_args(argv)
    try:
        args.commands_backend, chosen_by = commands_selection.choice(args.commands_backend, args.root)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    request = " ".join(args.request).strip()
    if not request:
        parser.error("give a request")
    if not args.commands_backend and (args.commands_candidate or args.commands_bundle or args.commands_manifest
                                     or args.commands_model_only or args.operation_id is not None):
        parser.error('command options require --commands-backend')
    if args.commands_backend and args.commands_backend not in ('grammar', 'needle3', 'lfm2', 'lfm3'):
        parser.error('KILIX_ASK_COMMANDS_BACKEND must be grammar, needle3, lfm2 or lfm3')
    if args.commands_model_only and args.commands_backend == 'grammar':
        parser.error('--commands-model-only needs Needle3 or LFM2')
    if args.commands_candidate and args.commands_backend != 'needle3':
        parser.error('--commands-candidate requires --commands-backend needle3')
    if args.commands_bundle and args.commands_backend not in ('lfm2', 'lfm3'):
        parser.error('--commands-bundle requires --commands-backend lfm2 or lfm3')
    if args.commands_manifest and (args.commands_backend not in ('lfm2', 'lfm3') or not args.commands_bundle):
        parser.error('--commands-manifest requires --commands-backend lfm2 or lfm3 and --commands-bundle')
    if args.operation_id is not None:
        import compact_runner
        try:
            compact_runner.check_operation_id(args.operation_id)
        except compact_runner.WorkflowError as error:
            parser.error(str(error))
    if args.explain:
        try:
            print(explain(request))
        except router.RouterError as error:
            print(f"kilix-needle ask: {error}", file=sys.stderr)
            return 1
        return 0
    if args.interactive and (args.agent or args.json or args.yes or args.job):
        parser.error("--interactive cannot be combined with --agent, --json, --yes or --job")
    try:
        jobs, stack = cli_jobs(args, interactive=args.interactive)
        with stack:
            if args.interactive and not args.plan:
                status = interactive(request, jobs)
            else:
                record = ask(request, jobs, act=not args.plan, assume_yes=args.yes, job=args.job)
                print(json.dumps(record, ensure_ascii=False) if args.json else render(record))
                status = 0 if record.get("status") == 0 else 1
                if status and args.yes and not (args.plan or args.json or args.agent or args.job or record.get("preview")) \
                        and no_job(record.get("route") or {}):
                    status = NO_JOB
    except KeyboardInterrupt:
        print("\nkilix-needle ask: interrupted", file=sys.stderr)
        status = 1
    except Exception as error:      # noqa: BLE001 - engines and assets fail with a message
        print(f"kilix-needle ask: {error}", file=sys.stderr)
        status = 2 if not args.interactive else 1
    if status == NO_JOB and chosen_by == 'not-installed' and not (args.agent or args.json):
        # Nothing was chosen and the release model is absent, so only the grammar
        # read this. Say so once; a saved or explicit grammar choice says nothing.
        print("kilix-needle ask: this release's LFM2 command model is not installed, so only "
              "the grammar read this request. `kilix ask` at a terminal asks whether to "
              "install it; `kilix-needle workflows setup --model lfm2` installs it.",
              file=sys.stderr)
    if args.interactive and args.hold and sys.stdin.isatty():
        try:
            input("Press Enter to close.")
        except EOFError:
            pass
    return status
