"""Canonical pane commands, read without a model.

An agent's exact command ("Close the pane titled bench-target in this tab.",
"run 'make' in pane 70", "go to tab 2") needs no inference: the model once
proposed close_tab for the first, twice (token-cost finding 13, route benchmark
2026-09-29), and in the gpt-6-luna benchmark every failed pane task was a
wording like these that reached the model. These forms are turned into calls
directly. The calls still pass every check (actions.interpret), resolution
against the live tree and the same confirmation as a model's; if the checks
refuse any of them, this route steps aside and the model reads the request as
before.
"""
from __future__ import annotations

import re

from actions import (DIRECTIONS, LAYOUTS, TARGET_COURTESIES, _SHELL_ARGUMENT,
                     Action, interpret, normalize)

_HEAD = re.compile(r"^(?:(?:please|pls|kindly|ok|okay|just|can you|could you|would you)[\s,]+)+", re.I)
_TAIL = re.compile(r"(?:[\s,]+(?:please|pls|thanks|thank you|now))*[\s.!]*$", re.I)
_WORD = r"[\w.+@:-]+"
# A pane's name, bare or in quotes/backticks: "the pane titled "bench-target"".
_NAME = rf"(?:\"(?P<{{g}}q>[^\"\n]+)\"|'(?P<{{g}}s>[^'\n]+)'|`(?P<{{g}}b>[^`\n]+)`|(?P<{{g}}w>{_WORD}))"
_HERE = r"(?:\s+in\s+(?P<{scope}>this|the\s+current)\s+tab)?(?:,?\s+not\s+the\s+tab(?:\s+itself)?)?"


def _pane(prefix: str = "") -> str:
    """A pane: "the pane titled X", "the X pane", "pane 70" / "pane:70", "pane X"."""
    titled = _NAME.format(g=f"{prefix}t")
    bare = _NAME.format(g=f"{prefix}n")
    return (rf"(?:(?:the\s+)?pane\s+(?:titled|named|called|labell?ed)\s+{titled}"
            rf"|(?:the\s+)?pane[:\s]\s*(?P<{prefix}id>[0-9]{{1,6}})"
            rf"|(?:the\s+)?pane\s+(?!(?:id|titled|named|called|labell?ed)\b){bare}"
            rf"|(?:the\s+)?(?P<{prefix}name>{_WORD})\s+pane){_HERE.format(scope=prefix + 'scope')}")


_NAVIGATION_ALIAS = re.compile(
    rf"(?:jump\s+to|take\s+me\s+to|switch\s+over\s+to)\s+(?P<target>{_pane()})", re.I)


def _navigation_alias(text: str):
    match = _NAVIGATION_ALIAS.fullmatch(text)
    if not match or "\n" in text or "\r" in text:
        return None
    return _navigation_target(match)


def _navigation_target(match):
    """One pane target, preserving title/ID/relative distinctions and scope."""
    if "\n" in match[0] or "\r" in match[0]:
        return None
    found = match.groupdict()
    pane = _first(found, "tq", "ts", "tb", "tw", "id", "nq", "ns", "nb", "nw", "name")
    titled = any(found.get(key) is not None for key in ("tq", "ts", "tb", "tw", "nq", "ns", "nb"))
    if not titled and pane.casefold() in ("top", "bottom"):
        return None  # extrema do not mean the adjacent pane above/below
    if found.get("nw") and re.fullmatch(r"[+-]?\d+(?:\.\d+)?", pane):
        return None  # the ID alternative already consumed supported numeric IDs
    # Keep unquoted spatial references as spoken: "pane left" is not the title
    # "left". Explicit/quoted titles use the existing canonical title form.
    canonical = (f"go to {_pane_words(found, pane)}{_navigation_scope_words(found)}" if titled
                 else f"go to {match['target']}")
    return _checked_navigation(found, pane, canonical)


def _navigation_scope_words(found: dict) -> str:
    return " in this tab" if found.get("scope") else ""


def _checked_navigation(found: dict, pane: str, canonical: str):
    """Preserve literal titles and let interpretation carry explicit scope."""
    calls = [{"name": "go_to_pane", "arguments": {"pane": pane}}]
    checked = interpret(canonical, calls)
    if len(checked) != 1 or not isinstance(checked[0], Action):
        return None
    titled = any(found.get(key) is not None for key in ("tq", "ts", "tb", "tw", "nq", "ns", "nb"))
    if titled and checked[0].args.get("pane") != "name:" + " ".join(pane.casefold().split()):
        return None  # unsupported titles must not resolve to a different name
    return calls, canonical


_QUOTED = r"(?:'(?P<sq>[^'\n]+)'|\"(?P<dq>[^\"\n]+)\"|`(?P<bq>[^`\n]+)`)"
# An unquoted command: a program, then only plain shell arguments ("touch /x/y").
_UNQUOTED = r"(?P<uq>[A-Za-z_][\w.+-]*(?:\s+\S+)*?)"
_TYPE = (r"(?:type\s+and\s+press\s+enter\s+on:|"
         r"(?:type|run|enter|execute)(?:\s+and\s+(?:run|press\s+enter))?"
         r"(?:\s+(?:the\s+command|exactly))?:?)")
_ENTER = (r"(?:\s+at\s+(?:the|its)\s+(?:shell\s+)?prompt)?"
          r"(?:,?\s+(?:and\s+)?(?:then\s+)?(?:press|hit)\s+(?:enter|return))?")
_SIDE = r"(?P<side>right|left|below|above|down|up)"
_SHELLS = {"shell", "a shell", "the shell", "a new shell", "a terminal", "terminal"}
_FORMS = (
    ("close_pane", re.compile(rf"(?:close|kill)\s+{_pane()}", re.I)),
    ("go_to_pane", re.compile(rf"(?:go\s+to|focus|switch\s+to)\s+(?P<target>{_pane()})", re.I)),
    ("run_in_pane", re.compile(rf"{_TYPE}\s+(?:{_QUOTED}|{_UNQUOTED})\s+(?:in|into)\s+{_pane()}{_ENTER}",
                               re.I)),
    ("run_in_pane", re.compile(rf"in\s+{_pane()},?\s+{_TYPE}\s+(?:{_QUOTED}|{_UNQUOTED}){_ENTER}", re.I)),
    ("run_in_pane", re.compile(rf"(?:type\s+and\s+press\s+enter|type\s+and\s+run):?\s+(?:{_QUOTED}|{_UNQUOTED})"
                               rf"\s+(?:in|into)\s+{_pane()}", re.I)),
    ("open_pane", re.compile(
        rf"(?:split(?:\s+(?:the\s+)?(?:pane|window))?|open\s+(?:a\s+)?(?:new\s+)?(?:shell\s+)?pane)"
        rf"(?:\s+directly)?\s+(?:to\s+the\s+|on\s+the\s+)?{_SIDE}"
        rf"(?:\s+of\s+(?:this|the\s+current|my|the)\s+pane(?:\s+you\s+are\s+running\s+in)?)?"
        rf"(?:(?:,?\s+and\s+(?:run|start)|[.;]\s+it\s+should\s+run|,?\s+running|\s+with)\s+"
        rf"(?P<prog>'[^'\n]+'|`[^`\n]+`|[\w.+-]+(?:\s+[\w.+-]+)?)(?:\s+in\s+(?:it|the\s+new\s+pane))?)?", re.I)),
    ("close_tab", re.compile(r"close\s+tab\s+(?P<tab>[0-9]{1,2})", re.I)),
)
_SIDES = {"down": "below", "up": "above"}

# Relative navigation names an order, not a title or a spatial neighbour.
# Match the whole request so a time, condition or second action stays with
# the model. Resolution still counts from the caller and checks ambiguity.
_NAVIGATE = r"(?:(?:(?:go|switch|move|jump)\s+to|focus)\s+)?"
_RELATIVE_FORMS = (
    ("previous", re.compile(_NAVIGATE + r"(?:the\s+)?(?P<unit>tab|pane)\s+before\s+this\s+one", re.I)),
    ("next", re.compile(_NAVIGATE + r"(?:the\s+)?(?P<unit>tab|pane)\s+after\s+this\s+one", re.I)),
    ("next", re.compile(_NAVIGATE + r"(?:whichever|the)\s+(?P<unit>tab|pane)\s+comes\s+next", re.I)),
    ("previous", re.compile(_NAVIGATE + r"(?:the\s+)?previous\s+(?P<unit>tab|pane)", re.I)),
    ("next", re.compile(_NAVIGATE + r"(?:the\s+)?next\s+(?P<unit>tab|pane)", re.I)),
)


def _relative_navigation(text: str):
    for target, form in _RELATIVE_FORMS:
        found = form.fullmatch(text)
        if found:
            unit = found["unit"].lower()
            return [{"name": f"go_to_{unit}", "arguments": {unit: target}}], f"go to the {target} {unit}"
    return None


def _first(found: dict, *keys):
    return next((found[k] for k in keys if found.get(k)), None)


def _quote(text: str) -> str:
    for q in ("'", "`", '"'):
        if q not in text:
            return f"{q}{text}{q}"
    return text


def title_selector(request: str) -> bool:
    """An explicit title cannot resolve to a program or a title substring."""
    # Hide literal contents. A command mentioning "pane named" is still data.
    frame = _RUN_QUOTED.sub("\0", normalize(request))
    return bool(re.search(r"\b(?:pane|tab)\s+(?:(?:titled|named|called|labell?ed)\s+|\0)", frame, re.I))


def _pane_words(found: dict, pane: str) -> str:
    """How the canonical sentence names the pane the request named."""
    if found.get("id"):
        return f"pane {pane}"
    if found.get("name"):
        return f"the {pane} pane"
    if found.get("nw") and pane.casefold() in TARGET_COURTESIES:
        return f"pane {pane}"
    return f"the pane titled {_quote(pane) if ' ' in pane else pane}"


# "Find the pane titled X in this tab and close it": finding is how an agent
# says which pane; the action is the verb that follows, on "it".
_FIND_THEN = re.compile(rf"(?:find|locate|look\s+up|identify|get)\s+(?P<pane>{_pane('f')})"
                        r"(?:\s*,)?\s+(?:and\s+)?(?:then\s+)?(?P<verb>close|kill|focus|go\s+to|switch\s+to)\s+it",
                        re.I)


_EMPTY_COMMAND = r"(?:\s+(?:''|\"\"|``))?"
_MISSING_COMMAND = (
    re.compile(rf"(?:in|into)\s+{_pane()},?\s+{_TYPE}{_EMPTY_COMMAND}{_ENTER}", re.I),
    re.compile(rf"{_TYPE}{_EMPTY_COMMAND}\s+(?:in|into)\s+{_pane()}{_ENTER}", re.I),
)


def missing_command(request: str) -> bool:
    """A complete typing form with its command absent, not a command of 'in' or 'and'."""
    text = _TAIL.sub("", _HEAD.sub("", normalize(request).strip()))
    for _ in range(3):
        text = _RUN_NEUTRAL.sub("", text).strip()
    return any(form.fullmatch(text) for form in _MISSING_COMMAND)


# Whole sentences for the actions that need no program or shell input. A
# title is either one token after a naming word or one delimited literal.
_HERE_UNIT = r"(?:(?:this|(?:the\s+)?(?:current|active|focused))\s+)?"
_TITLE = _NAME.format(g="title")
_NEW = re.compile(
    r"(?:(?:open|create|add|make|start|spawn)\s+(?:(?:a|one|another)\s+)?(?:new\s+)?|new\s+)"
    r"(?:(?:empty|blank|plain|fresh)\s+)?(?:(?:shell|terminal)\s+)?(?P<unit>pane|tab)"
    rf"(?:\s+(?:named|called|titled|labelled|labeled)\s+{_TITLE})?", re.I)
_RENAME = re.compile(
    rf"(?:rename|retitle|relabel)\s+(?P<target>{_HERE_UNIT}(?:pane|tab)|"
    r"(?:the\s+)?(?:pane\s+(?:id\s+)?[0-9]{1,6}|tab\s+(?:[0-9]{1,2}|id\s+[0-9]{1,6}|"
    r"containing\s+pane\s+[0-9]{1,6})))"
    rf"\s+(?:to|as)\s+{_TITLE}", re.I)
_LAYOUT = "|".join(LAYOUTS)
_ARRANGE = re.compile(
    rf"(?:(?:arrange|lay\s+out)\s+(?:the\s+)?panes\s+(?:in|as|into)|"
    rf"make\s+it|(?:set|change|switch)\s+(?:the\s+)?(?:pane\s+)?layout\s+to)"
    rf"\s+(?:(?:a|the)\s+)?({_LAYOUT})(?:\s+layout)?|"
    rf"(?:use|switch\s+to)\s+(?:the\s+)?({_LAYOUT})\s+layout|"
    r"(stack)\s+(?:the\s+)?panes", re.I)
_RESIZE = re.compile(
    rf"(?:make|resize)\s+(?:{_HERE_UNIT}pane|(?:the\s+)?pane\s+(?:id\s+)?(?P<id>[0-9]{{1,6}})"
    rf"(?:,\s*(?:titled|named)\s+{_TITLE},)?)\s+"
    rf"(?P<direction>{'|'.join(DIRECTIONS)})"
    r"(?:\s+by\s+(?P<amount>[0-9]{1,2})(?:\s+(?:cells?|columns?|rows?|lines?))?)?", re.I)
_FOCUS = r"(?:focus|go\s+to|switch\s+(?:over\s+)?to|jump\s+to|take\s+me\s+to)\s+(?:the\s+)?"
_TAB_FOCUS = re.compile(_FOCUS + r"tab\s+([0-9]{1,2})", re.I)
_PANE_ID = re.compile(_FOCUS + r"pane\s+(?:id\s+|#)([0-9]{1,6})", re.I)
_TAB_TITLE = re.compile(_FOCUS + rf"tab\s+(?:named|called|titled)\s+{_TITLE}", re.I)


def _title(match):
    return _first(match.groupdict(), "titleq", "titles", "titleb", "titlew")


def _simple(text):
    if match := _NEW.fullmatch(text):
        unit = match["unit"].lower()
        title = _title(match)
        args = {"name": title} if title else {}
        return [{"name": "open_" + unit, "arguments": args}], text
    if match := _RENAME.fullmatch(text):
        title = _title(match)
        target = match["target"]
        unit = re.search(r"\b(pane|tab)\b", target, re.I)[1].lower()
        args = {"name": title}
        if unit == "pane" and (ident := re.search(r"[0-9]+$", target)):
            args["pane"] = ident[0]
            text = text[:match.start("target")] + f"pane {ident[0]}" + text[match.end("target"):]
        return [{"name": "rename_" + unit, "arguments": args}], text
    if match := _RESIZE.fullmatch(text):
        args = {"direction": match["direction"].lower()}
        if match["id"]:
            args["pane"] = match["id"]
        if match["amount"]:
            args["amount"] = int(match["amount"])
        return [{"name": "resize_pane", "arguments": args}], text
    if match := _ARRANGE.fullmatch(text):
        layout = next(x for x in match.groups() if x).lower()
        return [{"name": "arrange_panes", "arguments": {"layout": layout}}], text
    if match := _PANE_ID.fullmatch(text):
        return [{"name": "go_to_pane", "arguments": {"pane": match[1]}}], f"go to pane {match[1]}"
    if match := _TAB_FOCUS.fullmatch(text):
        return [{"name": "go_to_tab", "arguments": {"tab": match[1]}}], f"go to tab {match[1]}"
    if match := _TAB_TITLE.fullmatch(text):
        title = _title(match)
        calls = [{"name": "go_to_tab", "arguments": {"tab": title}}]
        canonical = f"go to the tab named {_quote(title) if ' ' in title else title}"
        checked = interpret(canonical, calls)
        if checked == [Action("go_to_tab", {"tab": "name:" + title.casefold()})]:
            return calls, canonical
    return None


def read(request: str) -> tuple[list, str] | None:
    """The one call an exact pane command states, and the canonical sentence it
    was read as, or None. The fullmatch allows only fixed filler around the
    values, so the canonical sentence says exactly what the request says."""
    if missing_command(request):
        return None
    text = _HEAD.sub("", normalize(request).strip())
    stripped = _TAIL.sub("", text)
    # Try the full ending before stripping a title like "thanks" or "now".
    if "\n" not in text and "\r" not in text:
        simple = _simple(text.rstrip(" .!")) or _simple(stripped)
        if simple is not None:
            return simple
    # In "pane named thanks", the final word is the supplied title.
    if re.search(r"\bpane\s+(?:titled|named|called|labell?ed)$", stripped, re.I):
        text = text.rstrip(" .!")
    else:
        text = stripped
    found = _FIND_THEN.fullmatch(text)
    if found:
        text = f"{found['verb']} {found['pane']}"
    for kind, form in _FORMS:
        m = form.fullmatch(text)
        if not m:
            continue
        found = m.groupdict()
        if kind == "go_to_pane":
            return _navigation_target(m)
        if kind == "close_tab":
            return [{"name": kind, "arguments": {"tab": found["tab"]}}], f"close tab {found['tab']}"
        if kind == "open_pane":
            args = {"side": _SIDES.get(found["side"].lower(), found["side"].lower())}
            program = (found.get("prog") or "").strip("'`").strip()
            if program and program.lower() not in _SHELLS:
                args["program"] = program
            shown = program if re.fullmatch(r"[\w.+-]+", program) else _quote(program)
            canonical = f"split {args['side']}" + (f" and run {shown}" if "program" in args else "")
            return [{"name": kind, "arguments": args}], canonical
        pane = _first(found, "tq", "ts", "tb", "tw", "id", "nq", "ns", "nb", "nw", "name")
        args = {"pane": pane}
        if kind == "run_in_pane":
            group = next(key for key in ("sq", "dq", "bq", "uq") if found.get(key))
            if len(_PRESS.findall(text[:m.start(group)] + " " + text[m.end(group):])) > 1:
                return None
            command = _first(found, "sq", "dq", "bq")
            if command is None:
                command = found.get("uq") or ""
                words = command.split()
                # Unquoted, only a program and plain shell arguments: English after
                # a program may be a condition or a delay that would be typed too.
                if not words or not all(_SHELL_ARGUMENT.fullmatch(w) for w in words[1:]):
                    return _run_slots(text)     # it reads the command's end by its parts
            args["command"] = command
            canonical = f"run {_quote(command)} in {_pane_words(found, pane)}{_navigation_scope_words(found)}"
            return [{"name": kind, "arguments": args}], canonical
        canonical = f"close {_pane_words(found, pane)}{_navigation_scope_words(found)}"
        return [{"name": kind, "arguments": args}], canonical
    return _navigation_alias(text) or _relative_navigation(text) or _open_slots(text) or _run_slots(text)


# Relative splits with a longer description of the anchor. Match phrases
# in order: an unordered list of allowed words also accepted two openings.
_CALLER = (r"(?:(?:this|my|(?:the\s+)?current)\s+(?:pane|window|one)|"
           r"the\s+(?:pane|window)\s+(?:that\s+)?(?:i\s+am|i'm|you\s+are|you're|we\s+are)"
           r"\s+(?:running|working|sitting)\s+in)")
_OPEN_SPLIT = re.compile(
    rf"(?:split(?:\s+(?:{_CALLER}|(?:the\s+)?(?:pane|window)))?|"
    r"(?:open(?:\s+up)?|create|add|make|start|spawn)\s+(?:(?:a|one|another)\s+)?"
    r"(?:(?:new|fresh|empty|plain|blank|interactive|default)\s+)?"
    r"(?:(?:shell|terminal)\s+)?(?:pane|split))"
    r"\s+(?:(?:directly|immediately|just)\s+)?(?:(?:to|on|at)\s+(?:the\s+)?)?"
    r"(?P<side>right|left|below|above|down|up|under|beneath)(?:[- ]hand)?(?:\s+side)?"
    rf"(?:\s+(?:of\s+)?{_CALLER})?", re.I)
_OPEN_SHELL_SENTENCE = re.compile(
    r"[.;,]?\s*(?:and\s+)?(?:it\s+should\s+(?:run|start|open|have)|(?:then\s+)?(?:run|start|open)|running|with)\s+"
    r"(?:a\s+|an\s+)?(?:new\s+|plain\s+|interactive\s+)?(?:shell|terminal)"
    r"(?:\s+(?:there|(?:in|inside)\s+(?:it|the\s+new\s+pane|that\s+pane|the\s+pane)))?\s*[.!]?\s*$", re.I)
_OPEN_STOP = re.compile(r"[.;,]?\s*(?:and\s+)?then\s+stop\s*[.!]?\s*$", re.I)


def _open_slots(text: str):
    # "... to the right of the pane I am running in. It should run a shell. Then stop."
    text = _OPEN_STOP.sub("", text).strip()
    text = _OPEN_SHELL_SENTENCE.sub("", text).strip()
    match = _OPEN_SPLIT.fullmatch(text)
    if not match:
        return None
    side = match["side"].lower()
    side = "below" if side in ("under", "beneath") else _SIDES.get(side, side)
    return [{"name": "open_pane", "arguments": {"side": side}}], f"split {side}"


# Typing a command into a titled pane, however an agent words it ("In the pane
# titled X in this tab, type exactly: CMD then press Enter. Then stop.", "Type
# `CMD` and press Enter in the pane titled `X`"): exactly one titled or
# numbered pane, one command (the only quoted text, or a program and plain
# shell arguments after the typing verb), and only typing, Enter and filler
# words around them. Anything else leaves the request to the model.
_RUN_PANE = re.compile(r"(?:the\s+)?pane\s+(?:(?:titled|named|called|labell?ed)\s+"
                       r"(?:\"(?P<q>[^\"\n]+)\"|'(?P<s>[^'\n]+)'|`(?P<b>[^`\n]+)`|(?P<w>[\w.+@-]+(?::[\w.+@-]+)*))"
                       r"|(?P<id>[0-9]{1,6})\b"
                       r"|\"(?P<nq>[^\"\n]+)\"|'(?P<ns>[^'\n]+)'|`(?P<nb>[^`\n]+)`"
                       # "in pane bench-target": a bare name, never a word of the sentence
                       r"|(?P<n>(?!(?:titled|named|called|labell?ed|the|this|that|and|or|i|you|it|to|in|into|on|"
                       r"with|which|where|below|above|left|right|here|there|now|please|then|of|at|is)\b)"
                       r"[\w.+@-]+(?::[\w.+@-]+)*))", re.I)
_RUN_QUOTED = re.compile(r"`([^`\n]+)`|'([^'\n]+)'|\"([^\"\n]+)\"")
_RUN_VERB = re.compile(r"\b(?:type|run|enter|execute)(?:\s+and\s+(?:run|execute|press\s+enter))?"
                       r"(?:\s+(?:the\s+|this\s+)?command)?(?:\s+exactly)?\s*:?\s+", re.I)
_RUN_END = re.compile(r"\s+\(?(?:and\s+(?:then\s+)?(?:press|hit)|then\s+(?:press|hit)|in(?:to)?\s+(?:the\s+)?"
                      r"(?:shell\s+prompt|@PANE@)|@PANE@)(?=\W|$)|[.;]\s|[.;]?\s*$", re.I)
_RUN_NEUTRAL = re.compile(r"[.;,]?\s*(?:then\s+stop|do\s+not\s+do\s+anything\s+else|nothing\s+else|"
                          r"that'?s\s+all)\s*[.!]?\s*$", re.I)
# Match the order of the remaining words after extracting the command
# and pane. A vocabulary check alone can lose a second instruction.
_IN_PANE = r"(?:in|into) (?:(?:the |its )?(?:shell )?prompt of )?@PANE@"
_AT_PROMPT = r"(?: at (?:a|the|its) (?:shell )?prompt)?"
_SUBMIT = r"(?:,? (?:and )?(?:then )?(?:press|hit) (?:enter|return)(?: key)?)?"
_INPUT = (r"(?:type|run|enter|execute)(?: and (?:run|execute|press enter(?: on)?))?"
          r"(?: (?:(?:the|this) )?(?:(?:exact|following) )?command)?(?: exactly)?:?")
_INSTRUCTION = rf"{_INPUT} @CMD@{_AT_PROMPT}{_SUBMIT}"
_RUN_FRAME = re.compile(
    rf"{_IN_PANE}{_AT_PROMPT} ?,? (?:please )?{_INSTRUCTION}|"
    rf"{_INSTRUCTION} (?:{_IN_PANE}|\({_IN_PANE} ?\)){_AT_PROMPT}{_SUBMIT}|"
    rf"{_INPUT} {_IN_PANE}{_SUBMIT} @CMD@|"
    rf"(?:find|locate) @PANE@{_AT_PROMPT} ?[.,;] (?:then )?{_INSTRUCTION}(?: in that pane)?", re.I)
_PRESS = re.compile(r"\b(?:press|hit)\s+(?:enter|return)\b", re.I)


def _run_slots(text: str):
    if "@PANE@" in text or "@CMD@" in text:
        return None
    for _ in range(3):
        text = _RUN_NEUTRAL.sub("", text).strip()
    panes = list(_RUN_PANE.finditer(text))
    if len(panes) != 1:
        return None
    found = panes[0].groupdict()
    pane = _first(found, "q", "s", "b", "w", "id", "nq", "ns", "nb", "n")
    rest = text[:panes[0].start()] + " @PANE@ " + text[panes[0].end():]
    quoted = list(_RUN_QUOTED.finditer(rest))
    if len(quoted) > 1:
        return None
    colon = re.search(r":\s+(?=[A-Za-z_/])", rest) if not quoted else None
    if colon and "@PANE@" in rest[:colon.start()] and re.search(
            r"\b(?:type|run|enter|execute)\b", rest[:colon.start()], re.I):
        # "Type this command in the pane titled X and press Enter: CMD"; the
        # command ends where any other does ("then press Enter", the end)
        end = _RUN_END.search(rest, colon.end())
        command = rest[colon.end():end.start()].strip()
        words = command.split()
        if not words or not re.fullmatch(r"[A-Za-z_/][\w./+-]*", words[0]) \
                or not all(_SHELL_ARGUMENT.fullmatch(w) for w in words[1:]):
            return None
        rest = rest[:colon.start()] + " @CMD@ " + rest[end.start():]
    elif quoted:
        command = next(g for g in quoted[0].groups() if g)
        rest = rest[:quoted[0].start()] + " @CMD@ " + rest[quoted[0].end():]
    else:
        verb = _RUN_VERB.search(rest)
        if not verb:
            return None
        end = _RUN_END.search(rest, verb.end())
        command = rest[verb.end():end.start()].strip() if end else ""
        words = command.split()
        if not words or "@PANE@" in command or not re.fullmatch(r"[A-Za-z_/][\w./+-]*", words[0]) \
                or not all(_SHELL_ARGUMENT.fullmatch(w) for w in words[1:]):
            return None
        rest = rest[:verb.end()] + " @CMD@ " + rest[end.start():]
    # Keep a current-tab restriction, only before the instruction or
    # attached to its target. A number in the command itself stays literal.
    rest = " ".join(rest.split()).rstrip(" .;")
    rest, scoped = re.subn(r"(?:^|(?<=@PANE@) )in (?:this|the current) tab\b",
                           "", rest, flags=re.I)
    rest = rest.lstrip(" ,") if scoped else rest
    if scoped > 1 or len(_PRESS.findall(rest)) > 1 or not _RUN_FRAME.fullmatch(rest):
        return None
    words_found = {"id": found.get("id"), "nw": found.get("n")}
    args = {"pane": pane, "command": command}
    canonical = f"run {_quote(command)} in {_pane_words(words_found, pane)}"
    return [{"name": "run_in_pane", "arguments": args}], canonical + (" in this tab" if scoped else "")


def calls(request: str) -> list | None:
    got = read(request)
    return got[0] if got else None


class LiteralMismatch(ValueError):
    """A parsed command cannot be represented without changing an argument."""


_QUOTES = str.maketrans({"“": '"', "”": '"', "‘": "'", "’": "'"})


def _preserved(request: str, args: dict, action: Action) -> bool:
    # Normalization is important for recognizing negation. It is not a
    # licence to rewrite a destination or copy text from elsewhere in the
    # request. Smart quotation marks may delimit a literal.
    if normalize(request) != request.translate(_QUOTES):
        return False
    for field in ("command", "program", "name"):
        if field in args and (args[field] not in request or action.args.get(field) != args[field]):
            return False
    if args.get("name", "").startswith("-"):
        return False
    if title_selector(request):
        for field in ("pane", "tab"):
            if field in args and action.args.get(field) != "name:" + args[field].casefold():
                return False
    return True


def admitted(request: str, *, report_loss=False) -> tuple[list, str] | None:
    """Return a complete reading. Callers with a model fallback must stop on loss."""
    got = read(request)
    if not got:
        return None
    found, canonical = got
    results = interpret(canonical, found)
    if not results or not all(isinstance(r, Action) for r in results):
        return None
    if not _preserved(request, found[0]["arguments"], results[0]):
        if report_loss:
            raise LiteralMismatch("cannot preserve the exact pane command or target")
        return None
    return found, canonical
