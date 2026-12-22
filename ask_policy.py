"""Human Ask consent and preview intent, independent of routing and models."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field


# Effect of a *resolved* operation. The same policy applies no matter how
# it was phrased. An unknown effect always needs a person.
READ, RUN, CONFIRM = "read", "run", "confirm"
EFFECTS = {
    "list_panes": READ, "list_tabs": READ, "file_query": READ,
    "system_query": READ, "control_status": READ, "wait": READ,
    "open_pane": RUN, "open_tab": RUN, "launch": RUN, "open_file": RUN,
    "settings": RUN,  # open the settings screen
    "go_to_pane": RUN, "go_to_tab": RUN, "arrange_panes": RUN,
    "resize_pane": RUN, "rename_pane": RUN, "rename_tab": RUN,
    "agent": RUN, "tell": RUN,
    "tmux_list": READ, "tmux_read": READ, "tmux_new": RUN, "tmux_rename": RUN,
    "tmux_send": CONFIRM, "tmux_type": CONFIRM, "tmux_key": CONFIRM, "tmux_close": CONFIRM,
    "close_pane": CONFIRM, "close_tab": CONFIRM, "kill": CONFIRM,
    "delete": CONFIRM, "remove": CONFIRM, "overwrite": CONFIRM,
    "install": CONFIRM, "service": CONFIRM, "power": CONFIRM,
    "run_in_pane": CONFIRM, "program": CONFIRM, "control_change": CONFIRM,
    "show": CONFIRM, "pane_stat": CONFIRM, "game": CONFIRM,
    "subagent": CONFIRM, "resume": CONFIRM, "agent_trust": CONFIRM,
}


def automatic(effect: str, *, exact: bool, unique: bool, count: int = 1) -> bool:
    """A single exact, unambiguous effect. A list is one read."""
    mode = os.environ.get("KILIX_ASK_CONFIRM", "auto").strip().casefold()
    return (mode == "auto" and exact and unique and count == 1
            and EFFECTS.get(effect, CONFIRM) in (READ, RUN))


def mark(record: dict, effect: str, *, exact: bool, unique: bool, count: int = 1) -> bool:
    """Share the decision with the interactive preview. Fail closed on any doubt."""
    run = automatic(effect, exact=exact, unique=unique, count=count)
    record["needs_confirmation"] = not run
    return run


@dataclass
class Review:
    """In-memory bindings for one interactive request, never persisted."""
    steps: list = field(default_factory=list)
    confirmed: bool = False

    def matches(self, dry_run, index, step):
        if dry_run:
            self.steps.append(step)
            return True
        return index < len(self.steps) and self.steps[index] == step


def approve_read(record, effect, queries, *, dry_run, confirm, assume_yes,
                 review, scope=None):
    """Call only after the entire query and its scope passed the grammar."""
    run = mark(record, effect, exact=True, unique=True, count=len(queries))
    if review and not review.matches(dry_run, 0, (effect, queries, scope)):
        record.update(status=1, note="The query or scope changed. Review it again.")
        return False
    if dry_run or run or assume_yes or (confirm and confirm(f"  Read for {record['request']!r}? [y/N] ")):
        return True
    record.update(status=1, note="No observations collected. This read needs confirmation.")
    return False


_PREFIX = re.compile(
    r"^\s*(?:(?:please|just|only|can you|could you|would you)[ ,]+)*"
    r"(?:(?:(?:show(?:\s+me)?|give\s+me)\s+(?:(?:only|just)\s+)?(?:(?:a|the)\s+)?)?"
    r"(?:plan|preview|dry[- ]run)(?:\s+only)?(?:\s+(?:of|for|to))?|--(?:plan|preview|dry-run))"
    r"(?:\s*[:,]\s*|\s+|$)", re.I)
_DIRECTIVE = r"(?:(?:just|only)\s+)?(?:a\s+)?(?:preview|plan|dry[- ]run)(?:\s+only)?"
_ASIDE = re.compile(
    rf"(?:(?:\s*[,;–—]\s*|\s+-\s+){_DIRECTIVE}|\s*\(\s*{_DIRECTIVE}\s*\))[\s.!]*$", re.I)
_SUFFIX = re.compile(
    r"(?:\s*[,;]\s*|\s+)(?:--(?:preview|dry-run|plan)|(?:as\s+a\s+)?dry[- ]run(?:\s+only)?"
    r"|(?:plan|preview)\s+only|as\s+a\s+(?:plan|preview))[\s.!]*$", re.I)


def _file_preview(request: str) -> bool:
    import files_job
    try:
        return any(a.kind == "preview_file" for a in files_job.parse(request))
    except ValueError:
        return False


def _payload_ending(request: str, body: str) -> bool:
    """Do the words after body belong to an agent's unquoted task or message?"""
    if body.rstrip()[-1:] in ("'", '"', "\u2019", "\u201d"):
        return False
    import agents
    import commands_contract
    calls = list(commands_contract.exact_calls(request) or []) + list(agents.grammar_proposal(request) or [])
    values = [value for call in calls for key, value in call["arguments"].items()
              if key in ("task", "text", "prompt")]
    if message := agents.pane_message(request):
        values.append(message.args["text"])
    ending = request.strip().rstrip(".!").rstrip()
    return any(isinstance(value, str) and value.strip()
               and ending.endswith(value.strip().rstrip(".!").rstrip())
               and len(value.strip()) > len(request.strip()) - len(body.rstrip()) for value in values)


def preview(request: str, *, agent: bool = False) -> tuple[str, bool]:
    """Strip a plan directive, preserving a scoped file preview and payloads.

    An agent chooses plan or act with its tool or flag. For an agent, words at
    the end of an unquoted task or message are sent, never taken as a directive.
    """
    if match := _PREFIX.match(request):
        # In 'preview "note" in here, plan only', the first word is
        # part of the file query. The trailing directive governs that read.
        if tail := _ASIDE.search(request) or _SUFFIX.search(request):
            query = request[:tail.start()].strip()
            if _file_preview(query):
                return query, True
        if _file_preview(request):
            return request, False
        body = request[match.end():].strip()
        if len(body) > 1 and body[0] in "'\"" and body.endswith(body[0]) and body.count(body[0]) == 2:
            body = body[1:-1].strip()
        return body, True
    if match := _ASIDE.search(request):
        if agent and _payload_ending(request, request[:match.start()]):
            return request, False
        return request[:match.start()].strip(), True
    if match := _SUFFIX.search(request):
        if agent and _payload_ending(request, request[:match.start()]):
            return request, False
        # An unpunctuated ending can be the literal payload itself. A
        # comma, semicolon or explicit flag makes the outer request a plan.
        if not match[0].lstrip().startswith((",", ";", "--")):
            import commands_contract
            for call in commands_contract.exact_calls(request) or []:
                if {"task", "text"} & call["arguments"].keys():
                    return request, False
        return request[:match.start()].strip(), True
    return request, False
