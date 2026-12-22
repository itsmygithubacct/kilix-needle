"""Whole-request reads of the current Kilix window's tabs and panes."""
from __future__ import annotations

from dataclasses import dataclass
import re


@dataclass(frozen=True)
class Query:
    unit: str
    targets: tuple[int | str, ...] = ()  # IDs and literal titles are distinct
    details: bool = False


_HEAD = re.compile(r"(?:(?:please|can you|could you|would you|kindly)\s+)*", re.I)
_LIST = re.compile(
    r"(?:(?:list|show|get|enumerate)(?:\s+me)?\s+"
    r"(?:(?:all|the|my|open|existing|current|kilix)\s+)*|"
    r"(?:(?:all|the|my|existing|current|kilix)\s+)*)"
    r"(?P<unit>panes(?:\s+and\s+tabs)?|tabs(?:\s+and\s+panes)?)"
    r"(?:\s+please)?[\s.!?]*", re.I)
_VERB = re.compile(r"(?:list|show|get|enumerate|inspect|describe|find|locate)(?:\s+me)?\s+", re.I)
_JOIN = r"(?:\s*,\s*(?:and\s+)?|\s+and\s+)"
_FIELD = r"(?:ids?|titles?|commands?|programs?)"
_FIELDS = rf"(?:the\s+|their\s+|pane\s+)?{_FIELD}(?:(?:{_JOIN}|\s+){_FIELD}){{0,2}}"
_DETAILS = rf"(?:details|info(?:rmation)?|{_FIELDS})"
_PREFIX = re.compile(rf"(?:the\s+)?{_DETAILS}\s+(?:of|for|on|about)\s+", re.I)
_SUFFIX = re.compile(rf"\s+(?:(?:with|including|showing|by)\s+{_FIELDS}|{_DETAILS}|\({_FIELDS}\))$", re.I)
_PANES = re.compile(r"(?P<all>all\s+)?(?:the\s+)?(?:kilix\s+)?(?P<unit>panes?)\b", re.I)
_REPEAT = re.compile(r"pane\s+", re.I)
_ID = re.compile(r"(?:(?:id|number)\s+|#)?([1-9][0-9]{0,8})\b", re.I)
_BY_NAME = re.compile(r"(?:named|titled|called|labelled|labeled)\s+", re.I)
_TITLE = re.compile(
    r"""(?:"([^"\n]+)"|'([^'\n]+)'|`([^`\n]+)`|“([^”\n]+)”|‘([^’\n]+)’"""
    r"|(?P<bare>[\w@+-]+(?:\.[\w@+-]+)*))")
_SEPARATOR = re.compile(_JOIN, re.I)


def _targets(text: str) -> tuple[int | str, ...] | None:
    """Consume a nonempty list. Never change from ID to title mid-list."""
    names = _BY_NAME.match(text)
    pos = names.end() if names else 0
    values = []
    while True:
        match = (_TITLE if names else _ID).match(text, pos)
        if not match:
            return None
        value = next(group for group in match.groups() if group is not None)
        if not value.strip() or names and match["bare"] and value.casefold() in ("and", "or"):
            return None
        values.append(value if names else int(value))
        if match.end() == len(text):
            return tuple(values)
        join = _SEPARATOR.match(text, match.end())
        if not join:
            return None
        pos = join.end()
        if not names:
            repeated = _REPEAT.match(text, pos)
            if repeated:
                pos = repeated.end()


def parse(request: str) -> Query | None:
    text = _HEAD.sub("", request.strip(), count=1)
    listed = _LIST.fullmatch(text)
    if listed:
        return Query(" ".join(listed["unit"].lower().split()))
    verb = _VERB.match(text)
    if not verb:
        return None
    text = text[verb.end():].rstrip(".!?").rstrip()
    fields = _PREFIX.match(text)
    if fields:
        text = text[fields.end():]
    match = _PANES.match(text)
    if not match:
        return None
    plural = match["unit"].lower() == "panes"
    rest = text[match.end():]
    if rest and not rest[0].isspace():
        return None
    # A pane may be named "details". Prefer a complete literal target.
    selectors = _targets(rest.lstrip())
    if not fields and not selectors:
        suffix = _SUFFIX.search(rest)
        if suffix:
            rest = rest[:suffix.start()]
            selectors = _targets(rest.lstrip())
    if not rest:
        return Query("panes", details=True) if plural else None
    if not selectors or match["all"] or (not plural and len(selectors) != 1):
        return None
    return Query("panes", selectors, details=True)


def inspection(request: str) -> bool:
    """An unread inspection must not become a model-proposed mutation."""
    text = _HEAD.sub("", request.strip(), count=1)
    return bool(_VERB.match(text) and re.search(r"\bpanes?\b", text, re.I))


def _display(value: str) -> str:
    return "".join(ch if ch.isprintable() else " " for ch in value)


def items(query: Query, tree) -> list[dict]:
    """One snapshot. Resolve every selector before returning any results."""
    import kilix

    def pane_item(tab, pane):
        title = pane.get("title") or ""
        summary = f"pane {pane['id']} in tab {tab['id']}: {_display(title)}"
        item = {"kind": "list_panes", "args": {}, "outcome": "done", "pane_id": pane["id"],
                "tab_id": tab["id"], "title": title}
        if query.details:
            # Commands can contain secrets. Show the foreground program only.
            program = kilix._program(pane)
            item["command"] = program
            summary += f" (command: {_display(program) or 'unknown'})"
        item["summary"] = summary
        return item

    result = []
    if query.targets:
        for target in query.targets:
            found = [(tab, pane) for tab, pane in tree._all_panes()
                     if (pane["id"] == target if isinstance(target, int)
                         else (pane.get("title") or "").casefold() == target.casefold())]
            if len(found) != 1:
                raise kilix.KilixError(f"expected one pane for {target!r}, found {len(found)}")
            result.append(pane_item(*found[0]))
        return result
    for tab in tree.tabs:
        if "tabs" in query.unit:
            title = tab.get("title") or ""
            result.append({"kind": "list_tabs", "args": {}, "outcome": "done",
                           "tab_id": tab["id"], "title": title,
                           "summary": f"tab {tab['id']}: {_display(title)}"})
        if "panes" in query.unit:
            result.extend(pane_item(tab, pane) for pane in tab.get("windows", []))
    return result
