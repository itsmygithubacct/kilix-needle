"""How agents word system questions, rewritten to the grammar's own sentences.

In the first system benchmark (gpt-6-luna, 2026-09-29) agents almost never used
the grammar's sentences: of 147 system calls, 22 collected. They wrap one query
in framing ("on this machine", "right now", "using a read-only system query",
"exact", a trailing "Return the name and version.") and use a few shapes per
family: "is the jq package installed, and which version is it?", "which Debian
package provides the file /usr/bin/python3?", "is the cron service running?",
"which process is using the most memory right now?", "how much free space is
left on the root filesystem?", "find errors logged by program X in the last ten
minutes".

`canonical` strips the framing and rewrites one of those shapes to the sentence
the grammar reads; the grammar then parses it as always, so what is collected
is still exactly what the grammar reads. A shape not listed here is left to
the grammar and the planning-only normalizer. `sentence` goes the other way:
the grammar sentence for a query, offered as the accepted form when only the
normalizer understood a request.
"""
from __future__ import annotations

import re

from system_job import PACKAGE, PATH, UNIT, COMMAND, _VAGUE as _VAGUE_WORDS

_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
          "nine": 9, "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30, "forty-five": 45,
          "sixty": 60}
_NUM = r"(?:[1-9][0-9]{0,2}|" + "|".join(sorted(_WORDS, key=len, reverse=True)) + ")"

# Read courtesy prefixes and local-time framing only at phrase boundaries.
def _strip(text: str) -> str:
    text = " ".join(text.split())
    text = re.sub(r"^(?:(?:please|can you|could you|now) |read[- ]only: )+", "", text, flags=re.I)
    text = re.sub(r" (?:on this (?:machine|system|computer|laptop|host|box)|right now|currently)"
                  r"(?=$|[?,.!]| and )", "", text, flags=re.I)
    if re.search(r"[\w\s)'\"]\?$", text):
        text = text[:-1]        # never after a dot or dash: "php8.?" is a pattern
    text = re.sub(r"(?:,? please|,? thanks| here)$", "", text.strip(), flags=re.I)
    return text.strip()


def _n(word: str) -> int:
    return _WORDS[word.lower()] if word.lower() in _WORDS else int(word)


_P = PACKAGE
_VERSION_TAIL = (r"(?:\s*,?\s*(?:and\s+)?(?:(?:what|which)\s+version(?:\s+(?:is\s+it|it\s+is|is\s+installed))?"
                 r"|(?:report|find|show|get|including|with)\s+(?:its\s+)?(?:installed\s+)?version"
                 r"|its\s+(?:installed\s+)?version))?")
_FAMILIES = [
    (rf"(?P<u>{UNIT}\.service)\s+status", lambda m: f"show {_unit(m['u'])} service status"),
    # packages: status (the answer carries the installed version)
    (rf"(?:is|check\s+(?:whether|if)|determine\s+(?:whether|if)|see\s+(?:whether|if))\s+"
     rf"(?:the\s+(?=package\s|\S+\s+package\b))?"
     rf"(?:package\s+)?(?P<t>{_P})(?:\s+package)?\s+(?:is\s+)?installed{_VERSION_TAIL}",
     lambda m: f"is {m['t']} installed"),
    (rf"(?:what|which)\s+version\s+of\s+(?:the\s+)?(?:package\s+)?(?P<t>{_P})(?:\s+package)?\s+is\s+installed",
     lambda m: f"is {m['t']} installed"),
    # "status of X" alone may be a service: the word "package" must say which.
    (rf"(?:(?:check|get|show|read|what\s+is)\s+)?(?:the\s+)?(?:installed\s+)?package\s+status"
     rf"(?:\s+and\s+version)?\s+(?:of|for)\s+(?:the\s+)?(?:package\s+)?(?P<t>{_P})(?:\s+package)?",
     lambda m: f"is {m['t']} installed"),
    (rf"(?:(?:check|get|show|read|what\s+is)\s+)?(?:the\s+)?(?:installed\s+)?status"
     rf"(?:\s+and\s+version)?\s+(?:of|for)\s+(?:the\s+)?(?:package\s+(?P<t>{_P})|(?P<t2>{_P})\s+package)",
     lambda m: f"is {m['t'] or m['t2']} installed"),
    (rf"(?:check\s+)?package\s+(?:status\s+)?(?P<t>{_P})(?:\s+status)?",
     lambda m: f"is {m['t']} installed"),
    (rf"(?:show|read|get|check)\s+(?:the\s+)?installed\s+(?:package\s+)?(?:details|information|info|"
     rf"inventory|record|entry)\s+(?:for|of)\s+(?:the\s+)?(?:package\s+)?(?P<t>{_P}){_VERSION_TAIL}",
     lambda m: f"is {m['t']} installed"),
    (rf"check\s+(?:the\s+)?installed\s+(?:version\s+of\s+(?:the\s+)?(?:package\s+)?|package\s+)(?P<t>{_P})"
     rf"(?:\s+package)?",
     lambda m: f"is {m['t']} installed"),
    (rf"(?:list|show|find)\s+(?:the\s+)?installed\s+packages?\s+(?:named|called)\s+(?P<t>{_P})",
     lambda m: f"is {m['t']} installed"),
    (rf"(?:check|about)\s+(?:the\s+)?package\s+(?P<t>{_P})\s*:\s*is\s+it\s+installed{_VERSION_TAIL}",
     lambda m: f"is {m['t']} installed"),
    (rf"(?:check|about)\s+(?:the\s+)?command\s+(?P<c>{COMMAND})\s*:\s*(?:(?:report|say|tell\s+me)\s+)?"
     rf"(?:whether|if)\s+it\s+is\s+(?:installed|available){_VERSION_TAIL}",
     lambda m: f"which package owns the {m['c']} command"),
    (rf"(?:check|about)\s+(?:the\s+)?command\s+(?P<c>{COMMAND})",
     lambda m: f"which package owns the {m['c']} command"),
    # a command, not a package: "is the jq command installed" is answered by the package
    # that provides it (for its version, "is PKG installed" names the package)
    (rf"(?:is|check\s+(?:whether|if)|determine\s+(?:whether|if))\s+(?:the\s+)?(?P<c>{COMMAND})\s+command\s+"
     rf"(?:is\s+)?(?:installed|available){_VERSION_TAIL}",
     lambda m: f"which package owns the {m['c']} command"),
    (rf"check\s+(?:the\s+)?installed\s+version\s+of\s+(?:the\s+)?(?P<c>{COMMAND})\s+command",
     lambda m: f"which package owns the {m['c']} command"),
    # packages: which package owns a file or command
    (rf"(?:find\s+)?(?:what|which)\s+(?:debian\s+|installed\s+)?package\s+(?:provides|owns|contains|installed)\s+"
     rf"(?:the\s+(?:file\s+|command\s+)?(?P<p>{PATH})|(?:the\s+)?(?P<p2>{COMMAND})\s+command"
     rf"|(?P<p3>{PATH}))",
     lambda m: f"which package owns {m['p'] or m['p2'] or m['p3']}"),
    (rf"(?:show\s+)?(?:the\s+)?(?:installed\s+)?package\s+(?:owner(?:\s+lookup)?|owning|that\s+owns)\s+"
     rf"(?:(?:for|of)\s+)?(?:the\s+)?(?:file\s+)?(?P<p>{PATH})",
     lambda m: f"which package owns {m['p']}"),
    (rf"(?:the\s+)?packages?\s+owner\s+(?:of\s+)?(?:the\s+)?(?:file\s+)?(?P<p>{PATH})",
     lambda m: f"which package owns {m['p']}"),
    # services: one named service's status
    (rf"is\s+(?:the\s+)?(?:(?:systemd|system)\s+)?(?:service\s+)?(?P<u>{UNIT})(?:\s+service)?\s+"
     rf"(?:running|active|up|enabled|started)",
     lambda m: f"show {_unit(m['u'])} service status"),
    (rf"(?:(?:check|read|show|get|query)\s+)?(?:the\s+)?status\s+(?:of|for)\s+(?:the\s+)?"
     rf"(?:(?:systemd|system)\s+)?(?:(?:service|unit)\s+)?(?:named\s+)?(?P<u>{UNIT})(?:\s+(?:service|unit))?",
     lambda m: f"show {_unit(m['u'])} service status"),
    (rf"(?:check|determine|see)\s+(?:whether|if)\s+(?:the\s+)?(?:(?:systemd|system)\s+)?(?:service\s+)?"
     rf"(?:named\s+)?(?P<u>{UNIT})(?:\s+service)?\s+is\s+(?:active|running)(?:\s+or\s+(?:active|running))?",
     lambda m: f"show {_unit(m['u'])} service status"),
    (rf"(?:show|list)\s+(?:the\s+)?(?:system\s+)?services?\s+(?P<u>{UNIT}\.service)",
     lambda m: f"show {_unit(m['u'])} service status"),
    # processes: ranked by memory or CPU
    (r"(?:which|what|identify\s+the|find\s+the)\s+processes\s+(?:are\s+)?(?:using|consuming)\s+"
     r"the\s+most\s+(?P<m>memory|ram|cpu)",
     lambda m: f"show processes by {_metric(m['m'])}"),
    (r"(?:show|list|get)\s+(?:the\s+)?(?:current\s+|running\s+)?processes\s+(?:sorted|ranked|ordered)\s+by\s+"
     r"(?P<m>memory|ram|cpu)(?:\s+usage)?(?:\s*,?\s*(?:highest|most)\s+first)?",
     lambda m: f"show processes by {_metric(m['m'])}"),
    (r"(?:top\s+)?processes\s+(?:by\s+)?(?P<m>memory|ram|cpu)\s+usage",
     lambda m: f"show processes by {_metric(m['m'])}"),
    # a count: "show the top 1 process by memory", "top 5 processes by memory usage"
    (rf"(?:(?:show|list|get|find)\s+)?(?:the\s+)?top\s+(?P<n>{_NUM})\s+process(?:es)?\s+"
     rf"(?:by|using\s+the\s+most|sorted\s+by|ranked\s+by)\s+(?P<m>memory|ram|cpu)(?:\s+usage)?",
     lambda m: f"show top {_n(m['n'])} processes by {_metric(m['m'])}" if 1 <= _n(m['n']) <= 50 else None),
    # disk: capacity of the root filesystem or a path
    (r"how\s+much\s+(?:free\s+)?(?:disk\s+)?space\s+is\s+(?:available|left|free)\s+on\s+(?:the\s+)?root"
     r"(?:\s+(?:filesystem|file\s+system|partition|disk|mount))?",
     lambda m: "show disk space on /"),
    (rf"how\s+much\s+(?:free\s+)?(?:disk\s+)?space\s+is\s+(?:available|left|free)\s+on\s+(?P<p>{PATH})",
     lambda m: f"show disk space on {m['p']}"),
    (rf"(?:(?:show|get|read|query|check|list)\s+)?(?:the\s+)?(?P<d>(?:(?:disk|filesystem|free|available|used|"
     rf"capacity|space|usage)(?:\s+|/))*(?:disk|space|usage|capacity|resources))"
     rf"\s+(?:for|on|of|at)\s+(?:the\s+)?"
     rf"(?:(?:root\s+)?(?:filesystem|mount|file\s+system)(?:\s+(?:path|point))?\s+(?:mounted\s+at\s+)?)?(?P<p>{PATH})",
     lambda m: f"show disk space on {m['p']}" if re.search(r"disk|space|capacity|filesystem", m['d'], re.I)
     else None),
    (r"(?:show|get|read|check)\s+(?:the\s+)?disk\s+(?:space|usage|resources|capacity)",
     lambda m: "show disk space on /"),
    (rf"(?:report whether|do I have) (?P<t>{PACKAGE})(?: is)? installed" + _VERSION_TAIL,
     lambda m: f"is {m['t']} installed"),
    (rf"package version check: (?P<t>{PACKAGE})", lambda m: f"is {m['t']} installed"),
    (rf"(?:apt-cache policy|dpkg-query -W -f='\$\{{Version\}}'|(?-i:dpkg -s)) (?P<t>{PACKAGE})(?: \| grep Version)?",
     lambda m: f"is {m['t']} installed"),
    (r"(?:(?:show|list) (?:the )?top (?P<m>cpu|memory|ram) processes|"
     r"(?:show )?process ranking by (?P<m2>cpu|memory|ram))",
     lambda m: f"show processes by {_metric(m['m'] or m['m2'])}"),
    (rf"top (?P<n>{_NUM}) (?P<m>cpu|memory|ram) hogs",
     lambda m: f"show the top {_n(m['n'])} processes by {_metric(m['m'])}"),
    (rf"journalctl -u (?P<u>{UNIT}) -n (?P<n>[0-9]{{1,3}})",
     lambda m: f"journal from the {_unit(m['u'])} service last {int(m['n'])}"),
    (rf"(?:pull|show|read) the logs since (?P<d>today|yesterday)",
     lambda m: f"journal since {m['d'].lower()}"),
    (rf"show last (?P<n>{_NUM}) logs", lambda m: f"journal last {_n(m['n'])}"),
    (r"newest error from this boot", lambda m: "errors from this boot last 1"),
    (rf"show (?P<n>{_NUM}) warnings from (?P<u>{UNIT})",
     lambda m: f"warnings from the {_unit(m['u'])} service last {_n(m['n'])}"),
    (rf"(?:what error code did (?P<u>{UNIT}) log|i need the errors that (?P<u2>{UNIT}) wrote to the journal)"
     rf" in the last (?P<n>{_NUM}) minutes",
     lambda m: f"errors from the {_unit(m['u'] or m['u2'])} service since {_n(m['n'])} minutes ago"),
    (rf"fetch the error entries logged under the identifier (?P<i>{UNIT}) over the past quarter hour",
     lambda m: f"errors from the program {m['i']} since 15 minutes ago"),
    (rf"list recent journal errors \(last (?P<n>{_NUM}) min\) from the (?P<i>{UNIT}) program, newest first",
     lambda m: f"errors from the program {m['i']} since {_n(m['n'])} minutes ago"),
    (rf"read error-level \(priority err\) journal entries for SYSLOG_IDENTIFIER=(?P<i>{UNIT}) in the past "
     rf"(?P<n>{_NUM}) minutes", lambda m: f"errors from the program {m['i']} since {_n(m['n'])} minutes ago"),
]
_UNIT_SUFFIX = re.compile(r"\.service$", re.I)


def _unit(unit: str) -> str:
    return _UNIT_SUFFIX.sub("", unit)


def _metric(metric: str) -> str:
    return "memory" if metric.lower() in ("memory", "ram") else "cpu"


# journal: errors or warnings, optionally from one program tag or service, in a time window.
# Agents also echo the tool's own argument names ("priority err", "scope user",
# "limit 50", "current boot"); each part is read wherever it comes, and any word
# not accounted for leaves the request to the grammar and the normalizer.
_JOURNAL_HEAD = re.compile(
    r"(?:(?:find|show|list|search|query|get|read|check)\s+(?:for\s+)?)?(?:the\s+|my\s+(?=user\s))?"
    r"(?:(?P<scope>user|system)\s+)?"
    r"(?:(?:most\s+)?recent\s+|latest\s+|last\s+)?(?:(?:journal|log|journalctl|syslog)\s+)?"
    r"(?P<kind>error\s+(?:log\s+)?(?:entries|messages|logs?)\b|errors?\s+(?:entries|logs?)\b|errors?\b|warnings?\b"
    r"|(?:log\s+)?entries\b|logs?\b|journal\b)"
    r"(?:\s+(?:logged|entries|messages))?", re.I)
_V = rf"(?P<v>{UNIT})"
_JOURNAL_PARTS = [
    ("time", re.compile(rf",? (?:in|from|over) the (?:last|past) (?P<v>{_NUM}) (?P<u>min)(?!\w)", re.I)),
    ("prio", re.compile(r" at (?P<v>error|warning) priority", re.I)),
    ("ident", re.compile(rf" (?:for|by) (?:service/program tag|service or program tag|the job or service tagged|"
                         rf"job/service tag|the recently failed item tagged) {_V}", re.I)),
    ("unit", re.compile(rf",?\s+(?:(?:from|for|of)\s+(?:the\s+)?)?(?:service|unit)\s+{_V}", re.I)),
    ("unit", re.compile(rf",?\s+(?:from|for|of)\s+(?:the\s+)?{_V}\s+service", re.I)),
    ("unit", re.compile(rf",?\s+(?:from|for|of)\s+(?:the\s+)?(?P<v>{UNIT}\.service)(?=[\s,.]|$)", re.I)),
    ("ident", re.compile(rf",?\s+(?:(?:logged\s+)?(?:by|from|for)\s+(?:the\s+)?)?(?:program(?:\s+(?:tag|tagged|identifier))?|(?:process|application|app)\s+(?:tag|tagged|identifier))"
                         rf"\s+{_V}", re.I)),
    ("ident", re.compile(rf",?\s+(?:(?:by|from|for|with)\s+(?:the\s+)?)?(?:tag|tagged|identifier|syslog\s+identifier)"
                         rf"\s+{_V}", re.I)),
    ("ident", re.compile(rf",?\s+(?:filter(?:ed)?\s+by\s+(?:program\s+)?tag)\s+{_V}", re.I)),
    ("time", re.compile(rf",?\s+(?:(?:in|within|from|during|over|for)\s+the\s+(?:last|past)|since)\s+"
                        rf"(?P<v>{_NUM})\s+(?P<u>minutes?|hours?|days?)(?:\s+ago)?", re.I)),
    ("time", re.compile(r",?\s+(?:(?:in|within|from|during|over)\s+the\s+(?:last|past)\s+)(?P<u>minute|hour|day)",
                        re.I)),
    ("stamp", re.compile(r",?\s+(?:since|after|from)\s+(?P<v>[0-9]{4}-[0-9]{2}-[0-9]{2}"
                         r"(?:[ T][0-9]{2}:[0-9]{2}(?::[0-9]{2})?)?(?:\s*(?:UTC|Z))?)", re.I)),
    ("boot", re.compile(r",?\s+(?:(?:from|in|during|for|of)\s+)?(?:the\s+)?(?P<v>any|all|every|current|this|previous|last)"
                        r"\s+boots?(?: only)?", re.I)),
    ("prio", re.compile(r",?\s+(?:with\s+)?(?:severity|priority)\s+(?P<v>errors?|err|warnings?|all)", re.I)),
    ("limit", re.compile(r",?\s+(?:limit|last)\s+(?P<v>[0-9]{1,3})(?:\s+entries)?", re.I)),
    ("scope", re.compile(r",?\s+scope\s+(?P<v>user|system)", re.I)),
    ("where", re.compile(r"\s+(?:in|from)\s+the\s+(?:system\s+)?(?:journal|logs?)", re.I)),
    ("bare", re.compile(rf"\s+(?:for|from)\s+{_V}(?=[\s,]|$)", re.I)),
]


def _one_newest(text: str) -> bool:
    """"the latest nginx error", "the last log": one entry, a count the request does not give as a number."""
    return bool(re.search(
        r"\b(?:newest|latest|last|most\s+recent)\s+(?:[\w.@-]+\s+)?(?:(?:journal|log|user|system)\s+)?"
        r"(?:error|warning|entry|message|line|record|log)\b(?!s|\s+(?:messages|entries|lines|records|logs)\b)",
        text, re.I))


def _journal(text: str) -> str | None:
    """"find errors logged by program X in the last ten minutes" -> the grammar's sentence."""
    svc = re.fullmatch(rf"(?:read|show|get|list)\s+(?:the\s+)?journal\s+(?:logs?|entries)\s+(?:for|from)\s+(?:the\s+)?"
                       rf"(?:service|unit)\s+(?P<u>{UNIT}),?\s+(?P<k>errors|warnings)(?P<rest>.*)", text, re.I)
    if svc:
        text = f"{svc['k']} from the service {svc['u']}{svc['rest']}"
    lead = re.match(r"(?:search|query|check)\s+(?:the\s+)?(?:system\s+)?(?:journal|logs?)\s+for\s+", text, re.I)
    if lead:
        text = text[lead.end():]
    if _one_newest(text):
        return None             # one newest entry: the part reader keeps its count
    head = _JOURNAL_HEAD.match(text)
    if not head:
        return None
    kind = head["kind"].lower()
    found: dict = {}
    rest = text[head.end():]
    if kind == "entries" and not rest:
        return None             # "show entries" of what? a journal word or a filter
    while rest:
        for name, pattern in _JOURNAL_PARTS:
            m = pattern.match(rest)
            if m and name not in found:
                found[name] = m
                rest = rest[m.end():]
                break
        else:
            return None
    prio = found.get("prio")
    level = prio["v"].lower() if prio else None
    if level and ((kind.startswith("error") and level not in ("err", "error", "errors"))
                  or (kind.startswith("warning") and level not in ("warning", "warnings"))):
        return None
    if "scope" in found and head["scope"] and head["scope"].lower() != found["scope"]["v"].lower():
        return None
    if level in ("warning", "warnings") or (not level and kind.startswith("warning")):
        words = "warnings"
    elif level in ("err", "error", "errors") or (not level and kind.startswith("error")):
        words = "errors"
    else:
        words = "journal"
    scope = (found["scope"]["v"] if "scope" in found else head["scope"] or "").lower()
    out = ("user " if scope == "user" else "") + words
    if "bare" in found:
        if "unit" in found:
            return None
        found["unit"] = found.pop("bare")
    if "unit" in found and not _name(found["unit"]["v"], request=text):
        return None
    if "ident" in found and "unit" in found:
        return None
    if "ident" in found:
        out += f" from the program {found['ident']['v']}"
    if "unit" in found:
        out += f" from the {_unit(found['unit']['v'])} service"
    if "boot" in found:
        b = found["boot"]["v"].lower()
        out += {"any": " from all boots", "all": " from all boots", "every": " from all boots",
                "current": " from this boot", "this": " from this boot",
                "previous": " from the previous boot", "last": " from the previous boot"}[b]
    if "stamp" in found and "time" in found:
        return None
    if "stamp" in found:
        v = re.sub(r"(?<=[0-9])T(?=[0-9])", " ", found["stamp"]["v"])
        v = re.sub(r"\s*(?:utc|z)$", " UTC", v, flags=re.I)
        out += f" since {v}"
    if "time" in found:
        t = found["time"]
        count = _n(t["v"]) if t.groupdict().get("v") else 1
        unit = t["u"].lower().rstrip("s")
        if unit == "min":
            unit = "minute"
        out += f" since {count} {unit}{'s' if count != 1 else ''} ago"
    if "limit" in found:
        out += f" last {int(found['limit']['v'])}"
    return out




# Kinds a compound's parts may be: parts of one kind often share their words
# ("errors and warnings for nginx"), so only parts of different kinds are split.
def _kind(sentence: str) -> str | None:
    import system_job
    found = system_job._parse(sentence)
    kinds = {a.kind for a in found} if found and not any(isinstance(a, system_job.Refusal) for a in found) else set()
    return kinds.pop() if len(kinds) == 1 else None


def _compound(text: str) -> str | None:
    """"Show process ranking by cpu and recent errors for tag X": a request of two
    or three reads of different kinds, each read alone, joined by "and"."""
    parts = re.split(r"\s*;\s*|,?\s+and\s+(?:also\s+|then\s+)?|,\s+(?:then|also)\s+", text, flags=re.I)
    if not 2 <= len(parts) <= 3 or _continues(parts):
        return None
    sentences, kinds = [], []
    for part in parts:
        if len(re.findall(r"[\w/.-]+", part)) < 2:
            return None         # "... by cpu and memory": a bare word continues the part before it
        sentence = part if _kind(part) else _one_read(part)
        kind = sentence and _kind(sentence)
        if not kind:
            return None
        sentences.append(sentence)
        kinds.append(kind)
    if len(set(kinds)) != len(kinds):
        return None
    return " and ".join(sentences)


def _one_read(text: str) -> str | None:
    sentence = _one_read_any(text)
    return sentence if sentence is None or _named_exactly(sentence, text) else None


def _named_exactly(sentence: str, request: str) -> bool:
    """Every service a reading names passes the name rule; no target is a pronoun or a kind of thing."""
    import system_job
    for found in system_job._parse(sentence) or []:
        unit = found.args.get("unit")
        if unit is not None and not _name(_unit(unit), request=request):
            return False
        for key in ("target", "identifier"):
            value = found.args.get(key)
            if value is not None and value.lower() in _NOT_NAMES | {"package", "packages", "installed"}:
                return False
    return True


def _continues(parts: list) -> bool:
    """"processes by cpu and memory": a second measure continues the ranking before it."""
    import system_job
    return system_job.continues(parts)


def _one_read_any(text: str) -> str | None:
    import system_job
    for pattern, build in _FAMILIES:
        m = re.fullmatch(pattern, text, re.I)
        if m and (built := build(m)) is not None:
            return built
    return (_journal(text) or _journal_read(text) or _package_read(text) or _process_read(text)
            or (text if system_job._parse(text) else None))


# ---- complete phrase readers ------------------------------------------------------
# A reader walks the request from left to right. At each position one listed
# phrase must match, or the request is left to the normalizer. A phrase that
# carries a value fills its slot once; a second, different value holds the
# request. Nothing is dropped: every word is read by a phrase.
#
# A service name is read only where a phrase gives it a place ("for X", "X logs",
# "-u X", "what did X log"). With the word service/unit beside it, any exact name
# is read. Without it, a name must look like one (a digit, ".", "_", "@", "-" or
# an inner capital: apache2, systemd-resolved, NetworkManager) or be one of the
# common Debian services below, so English words ("just", "zero", "kernel",
# "recent") are never taken as names.

_SERVICES = frozenset("""
ollama dbus-broker networkmanager-wait-online networkmanager-dispatcher switcheroo-control power-profiles-daemon
packagekit flatpak-system-helper kerneloops whoopsie apport apt-daily apt-daily-upgrade man-db logrotate fstrim
plocate-updatedb netfilter-persistent virtlogd lxc k3s opensearch prometheus-node-exporter node_exporter
node-exporter loki promtail zabbix-agent zabbix-agent2 zabbix-server munin-node netdata opendkim spamassassin
clamav-daemon clamav-freshclam pdns openntpd emby-server qbittorrent-nox home-assistant forgejo nextcloud
x11vnc mdmonitor zfs-zed lvm2-monitor multipathd iscsid nut-server nut-monitor apcupsd saned ofono minidlna
mpd icecast2 shairport-sync slurmd slurmctld munge puppet chef-client salt-minion consul nomad vault etcd
keepalived corosync pacemaker hostapd dhcpcd isc-dhcp-server kea-dhcp4-server radvd frr bird strongswan
stunnel4 sslh nfs-mountd rsyncd borgmatic bacula-fd anydesk teamviewerd wg-quick sssd nscd nslcd
accounts-daemon acpid alertmanager anacron apache apache2 apparmor atd auditd autofs avahi-daemon bind9
bluetooth caddy chrony chronyd cockpit colord containerd cron crond cups cups-browsed dbus deluged dnsmasq
docker dovecot exim4 fail2ban firewalld fwupd gdm gdm3 geoclue gitea gitlab-runner gogs grafana
grafana-server gunicorn haproxy httpd icinga2 influxdb iptables irqbalance iwd jellyfin jenkins kibana
kubelet libvirtd lightdm lighttpd lxd mariadb memcached modemmanager mongod mongodb mosquitto mysql mysqld
nagios named networkmanager nfs-server nftables nginx nmbd ntp ntpd ntpsec openvpn php-fpm
pipewire pipewire-pulse plexmediaserver podman polkit postfix postgresql prometheus proftpd pulseaudio
rabbitmq-server redis redis-server rpcbind rsync rsyslog rtkit-daemon samba sddm sendmail smartd smbd
snapd sshd ssh squid supervisor supervisord syncthing syslog-ng tailscaled telegraf thermald tlp tor
traefik udisks2 ufw unattended-upgrades unbound upower uwsgi varnish vsftpd winbind wireplumber
wpa_supplicant xrdp zed
plex tailscale minio frigate homeassistant radarr sonarr lidarr prowlarr elasticsearch logstash
""".split())
_NOT_NAMES = frozenset("""
the this that these those it its them they me my our your their his her a an any all some every each both
no none zero few several many more most other another same such service services unit units daemon program
process user system kernel boot boots journal journals log logs error errors warning warnings entries entry
messages message lines line records record today yesterday now here there then just only last previous
current recent latest newest since machine host server computer box everything anything something nothing
user-level system-wide error-level warning-level high-priority low-priority read-only built-in start-up
""".split()) | frozenset(_WORDS)


# Unit shapes that only name units: systemd's own, template instances, PHP pools.
_TEMPLATES = r"(?:getty|serial-getty|container-getty|user|user-runtime-dir|postgresql|openvpn|openvpn-server|" \
             r"openvpn-client|wg-quick|ssh|sshd|syncthing|autossh|mariadb|mysql|redis|redis-server|systemd-[a-z0-9-]+)"
_UNIT_SHAPE = re.compile(rf"systemd-[a-z0-9-]+|{_TEMPLATES}@[A-Za-z0-9_:-]+|php[0-9.]*-fpm", re.I)


def _name(word: str, explicit: bool = False, request: str = "") -> str | None:
    """The service a phrase names, or None.

    A name is a common service, a unit shape, or written with its .service suffix.
    Being next to the word "service", having a digit or a hyphen, or a capital
    letter does not make a word a name ("the failed service", "wlan0", "WiFi")."""
    if (not isinstance(word, str) or not re.fullmatch(UNIT, word) or re.search(r"[.:@_-]$", word)):
        return None
    base = _unit(word)
    if (base.lower() in _NOT_NAMES or base.lower() in _VAGUE_WORDS
            or re.fullmatch(r"[0-9]+(?:st|nd|rd|th|fa|x|s)?", base, re.I)):
        return None
    if base.lower() in _SERVICES or _UNIT_SHAPE.fullmatch(base):
        return word
    n = re.escape(base)
    if base != word or re.search(rf"(?<![\w.@:-]){n}\.service(?![\w.@:-])", request, re.I):
        return word             # written as a unit: "backup.service"
    said = (rf"(?:\b(?:service|unit|daemon)\s+{n}|{n}\s+(?:service|unit|daemon)\b|(?:-u|--unit)[= ]?\s*['\"]?{n}"
            rf"|\bdid\s+{n}\s+log\b|{n}\s+(?:has\s+)?(?:logged|wrote)\b)(?![\w.@:-])")
    if re.search(r"[0-9_@-]|[a-z][A-Z]", base) and re.search(said, request, re.I):
        return word             # an identifier-shaped name the request calls a service: "the nightly-sync service"
    return None


_SEP = r"(?:\s*,\s*|\s+|^)"
_END = r"(?=[\s,]|$)"
_TU = r"(?P<u>minutes?|mins?|m|hours?|hrs?|h|days?|d)"
_DATE = r"(?P<d>[0-9]{4}-[0-9]{2}-[0-9]{2}(?:[ T][0-9]{2}:[0-9]{2}(?::[0-9]{2})?)?(?:\s*(?:UTC|Z))?)"


def _phrases(*items):
    return [(re.compile(_SEP + body + _END, re.I), get) for body, get in items]


def _scan(text: str, phrases) -> dict | None:
    """Every word read by a phrase, each slot filled once, or None."""
    found: dict = {}
    pos = 0
    while pos < len(text):
        for pattern, get in phrases:
            m = pattern.match(text, pos)
            if not m or m.end() == pos:
                continue
            values = get(m)
            if values is None:
                continue
            for slot, value in values.items():
                if found.get(slot, value) != value:
                    return None
                found[slot] = value
            pos = m.end()
            break
        else:
            return None
    return found


def _since(m) -> dict:
    count = _n(m["n"]) if m.groupdict().get("n") else 1
    unit = {"m": "minute", "min": "minute", "mins": "minute", "h": "hour", "hr": "hour", "hrs": "hour",
            "d": "day"}.get(m["u"].lower(), m["u"].lower().rstrip("s"))
    return {"since": f"{count} {unit}{'s' if count != 1 else ''} ago"}


def _stamp(m) -> dict:
    v = re.sub(r"(?<=[0-9])T(?=[0-9])", " ", m["d"])
    return {"since": re.sub(r"\s*(?:utc|z)$", " UTC", v, flags=re.I)}


def _named(group: str, explicit: bool):
    def get(m):
        name = _name(m[group], request=m.string)
        return {"unit": name} if name else None
    return get


_LEVEL = {"err": "err", "error": "err", "errors": "err", "3": "err",
          "warning": "warning", "warnings": "warning", "warn": "warning", "4": "warning"}
_HEAD = r"(?:journal|logs?|errors?|warnings?|entries|messages|records|lines)"
_JOURNAL_READ = _phrases(
    # time windows
    (rf"(?:(?:in|within|from|during|over|for|across)\s+)?(?:the\s+)?(?:last|past)\s+(?P<n>{_NUM})\s?{_TU}", _since),
    (rf"(?:(?:in|within|from|during|over|for)\s+)?the\s+(?:last|past)\s+(?P<u>minute|hour|day)", _since),
    (rf"(?:(?:since|from|starting)\s+)?(?P<n>{_NUM})\s?{_TU}\s+(?:ago|back)", _since),
    (rf"--since[= ]['\"]?(?P<n>{_NUM})\s?{_TU}\s+ago['\"]?", _since),
    (r"(?:(?:since|from|for|of|during|--since[= ])\s*)?(?P<d>today|yesterday)(?:'s)?",
     lambda m: {"since": m["d"].lower()}),
    (rf"(?:since|after|from|--since[= ])\s*['\"]?{_DATE}['\"]?", _stamp),
    # boots
    (r"(?:(?:from|in|during|for|of|on|across|over)\s+)?(?:the\s+)?(?:this|current)\s+boot(?:'s)?(?:\s+only)?",
     lambda m: {"boot": "current"}),
    (r"(?:(?:from|in|during|for|of|on)\s+)?(?:the\s+)?(?:previous|last|prior)\s+boot(?:'s)?",
     lambda m: {"boot": "previous"}),
    (r"(?:(?:from|in|during|for|of|on|across|over)\s+)?(?:all|every)\s+boots?", lambda m: {"boot": "any"}),
    (r"(?:-b|--boot)(?:[= ](?P<b>-1|0))?", lambda m: {"boot": "previous" if m["b"] == "-1" else "current"}),
    # counts
    (rf"(?:the\s+)?(?:last|latest|newest|most\s+recent)\s+(?P<n>{_NUM})", lambda m: {"limit": _n(m["n"])}),
    (rf"(?:the\s+)?(?P<n>{_NUM})\s+(?:most\s+recent|latest|newest)", lambda m: {"limit": _n(m["n"])}),
    (r"(?:tail\s+)?(?:-n|--lines|limit(?:ed)?(?:\s+to)?)[= ]?\s*(?P<n>[0-9]{1,3})", lambda m: {"limit": int(m["n"])}),
    (rf"(?:just|only)\s+(?:the\s+)?(?:last\s+|latest\s+|newest\s+)?(?P<n>{_NUM})", lambda m: {"limit": _n(m["n"])}),
    (rf"(?:tail\s+)?(?:the\s+)?(?P<n>{_NUM})(?=\s+(?:(?:user|system|journal|log|error|warning)\s+)?{_HEAD}{_END})",
     lambda m: {"limit": _n(m["n"])}),
    # priority
    (r"(?:(?:just|only)\s+(?:the\s+)?)?(?P<p>errors?|err|warnings?|warn)(?:\s+only)?",
     lambda m: {"prio": _LEVEL[m["p"].lower()], "head": True}),
    (r"(?:(?:with|at)\s+)?(?:priority|severity|level)\s*[=:]?\s*(?P<p>err|errors?|3|warnings?|warn|4)",
     lambda m: {"prio": _LEVEL[m["p"].lower()]}),
    (r"(?:(?:at|to|with)\s+)?(?P<p>err|error|warning)[- ](?:level|priority|severity)(?:\s+(?:entries|messages|logs?))?",
     lambda m: {"prio": _LEVEL[m["p"].lower()], "head": True}),
    (r"(?:-p|--priority)[= ]?\s*(?P<p>err|error|3|warning|warn|4)", lambda m: {"prio": _LEVEL[m["p"].lower()]}),
    (r"(?:for|of|with)\s+(?:(?:just|only)\s+)?(?P<p>errors|warnings)(?:\s+only)?",
     lambda m: {"prio": _LEVEL[m["p"].lower()], "head": True}),
    # scope
    (r"(?:(?:my\s+)?user(?:[- ](?:level|session))?|--user|scope\s+user)", lambda m: {"scope": "user"}),
    (r"(?:--system|system|scope\s+system)", lambda m: {"scope": "system"}),
    # one service
    (rf"(?:-u|--unit)[= ]?\s*['\"]?(?P<v>{UNIT})['\"]?", _named("v", True)),
    (rf"(?:for|from|of|by|on)\s+(?:the\s+)?(?:service|unit|daemon)\s+(?P<v>{UNIT})", _named("v", True)),
    (rf"(?:for|from|of|by|on)\s+(?:the\s+)?(?P<v>{UNIT})\s+(?:service|unit|daemon)", _named("v", True)),
    (rf"(?:for|from|of|by)\s+(?:the\s+)?(?P<v>{UNIT})", _named("v", False)),
    (rf"what\s+(?:did|has|have)\s+(?:the\s+)?(?P<v>{UNIT})(?:\s+(?P<kw>service|daemon))?\s+(?:log|logged)",
     lambda m: (lambda u: u and {**u, "head": True})(_named("v", False)(m))),
    (rf"what\s+(?:the\s+)?(?P<v>{UNIT})(?:\s+(?P<kw>service|daemon))?\s+(?:has\s+)?logged",
     lambda m: (lambda u: u and {**u, "head": True})(_named("v", False)(m))),
    (rf"(?:the\s+)?(?P<v>{UNIT})(?:'s)?(?:\s+(?P<kw>service|unit|daemon))?"
     rf"(?=\s+(?:(?:user|system)\s+)?(?:journal|logs?|errors?|warnings?|log\s+\w+|journal\s+\w+){_END})",
     _named("v", False)),
    # the journal itself, and words that ask without adding a filter
    (r"(?:journalctl|journal|syslog|logs?|logged)", lambda m: {"head": True}),
    (r"(?:entries|messages|records|lines)", lambda m: {"count_noun": True}),
    (r"(?:please|pls|kindly|thanks|thank\s+you|me|for\s+me|i\s+(?:want|need)(?:\s+to\s+see)?|"
     r"i'd\s+like(?:\s+to\s+see)?|let\s+me\s+see|show|list|get|give|read|pull(?:\s+up)?|fetch|grab|display|"
     r"print|dump|view|see|check|look\s+(?:at|in|into)|tail|open|bring\s+up|"
     r"what's\s+in|what\s+is\s+in|what\s+happened(?:\s+in)?|what's\s+been|what\s+has\s+been|filter(?:ed)?(?:\s+down)?\s+to|are\s+there|were\s+there|is\s+there|anything|"
     r"any|the|all|recent|recently|latest|newest|most\s+recent)", lambda m: {}),
    (r"(?:in|from|of)\s+the\s+(?:system\s+)?(?:journal|logs?)", lambda m: {"head": True}),
)


def _sentence_for(kind: str, args: dict) -> str | None:
    """The grammar sentence for one query, checked by reading it back."""
    import system_job
    try:
        want = [[kind, system_job.normalize(kind, args)]]
    except (ValueError, TypeError):
        return None
    text = _one(kind, args)
    back = system_job._parse(text) if text else None
    return text if back and [[a.kind, a.args] for a in back] == want else None


def _journal_read(text: str) -> str | None:
    """"nginx logs from the last 2 hours", "journal for gdm, previous boot, errors"."""
    if _one_newest(text):
        return None             # one newest entry: a count the request does not give as a number
    if re.search(r"\berror[\s_.-]log\b(?!s)", text, re.I):
        return None             # "the nginx error log" may be a file
    found = _scan(text, _JOURNAL_READ)
    if not found or not (found.get("head") or found.get("count_noun") and (
            {"boot", "since", "unit", "prio"} & set(found))):
        return None             # "the last 20 lines" of what? a journal word, or a journal filter
    args = {k: v for k, v in (("unit", found.get("unit")), ("boot", found.get("boot")),
                              ("since", found.get("since")), ("priority", found.get("prio")),
                              ("scope", found.get("scope")), ("limit", found.get("limit"))) if v is not None}
    if "since" in args and "boot" not in args:
        args["boot"] = "any"    # a time can reach back before this boot
    return _sentence_for("journal", args)


_PK = rf"(?P<t>{PACKAGE})"
_THE = r"(?:the\s+(?=package\s|\S+\s+package\b))?"     # "the jq package", never "the compiler"
_TAIL = r"(?:\s+(?:here|on\s+(?:here|the\s+box|this\s+box|my\s+machine)))?(?:\s+or\s+(?:not|missing|nah))?"
_PACKAGE_READ = [
    rf"is\s+{_THE}(?:package\s+)?{_PK}(?:\s+package)?\s+(?:already\s+)?(?:installed|present|there){_TAIL}",
    rf"{_THE}(?:package\s+)?{_PK}(?:\s+package)?\s+(?:installed|present){_TAIL}",
    rf"(?:do\s+(?:i|we)\s+have|have\s+(?:i|we)\s+got)\s+{_THE}(?=package\s|\S+\s+(?:package|installed)$)"
    rf"(?:package\s+)?{_PK}(?:\s+package)?(?:\s+installed)?",
    rf"has\s+{_THE}(?:package\s+)?{_PK}(?:\s+package)?\s+been\s+installed{_TAIL}",
    rf"does\s+dpkg\s+(?:list|show)\s+{_PK}\s+as\s+installed",
    rf"how\s+(?:do|can)\s+i\s+(?:know|check|tell)\s+(?:if|whether)\s+{_THE}(?:package\s+)?{_PK}"
    rf"(?:\s+package)?\s+is\s+installed",
    rf"(?:tell\s+me|check|see|find\s+out|let\s+me\s+know|say|confirm)\s+(?:whether|if)\s+{_THE}"
    rf"(?:package\s+)?{_PK}(?:\s+package)?\s+is\s+installed",
    rf"is\s+{_THE}(?:package\s+)?{_PK}(?:\s+package)?\s+installed",
    rf"installed\s*\?\s*{_PK}",
    rf"(?:do|have)\s+(?:i|we)\s+(?:got\s+)?{_PK}\s+installed",
    rf"(?:look|search|check)\s+(?:in\s+|through\s+)?(?:the\s+)?installed\s+packages\s+for\s+{_THE}{_PK}",
    rf"(?:(?:show|get|check|read)\s+)?{_THE}package\s+status\s+(?:of|for)\s+{_THE}{_PK}",
    rf"(?:what|which)\s+version\s+of\s+{_THE}{_PK}\s+(?:is\s+installed|do\s+i\s+have(?:\s+installed)?)",
]


_OWNED = rf"`?(?P<o>{PATH}|{COMMAND})`?"
_PKG = r"(?:debian\s+|installed\s+)?(?:package|deb|pkg)"
_OWNER_READ = [
    rf"(?-i:dpkg\s+(?:-S|--search))\s+(?P<o>{PATH})",
    rf"(?:which|what)\s+{_PKG}\s+(?:ships|provides|owns|supplies|contains|installed|gives\s+me|put|is\s+responsible\s+for)"
    rf"\s+(?:the\s+)?(?:file\s+|command\s+)?{_OWNED}(?:\s+command)?(?:\s+there)?",
    rf"who\s+(?:ships|packages)\s+(?:the\s+)?(?:file\s+|command\s+)?{_OWNED}(?:\s+command)?",
    rf"(?:which|what)\s+{_PKG}\s+does\s+(?:the\s+)?{_OWNED}(?:\s+command)?\s+(?:belong\s+to|come\s+from)",
    rf"(?:the\s+)?{_OWNED}(?:\s+command)?\s+belongs\s+to\s+(?:which|what)\s+{_PKG}",
    rf"where\s+(?:does|did)\s+(?:the\s+)?{_OWNED}(?:\s+command)?\s+come\s+from,?\s+(?:package-wise|what\s+package)",
    rf"(?:find|name|show)\s+(?:me\s+)?the\s+{_PKG}\s+(?:owning|that\s+owns|that\s+provides|providing)\s+(?:the\s+)?"
    rf"(?:file\s+|command\s+)?{_OWNED}(?:\s+command)?",
    rf"(?:the\s+)?{_PKG}\s+behind\s+(?:the\s+)?{_OWNED}(?:\s+command)?",
]
_NOT_OWNED = frozenset("it this that the a an file command program executable path binary tool one".split())


_OWNER_READ = [re.compile(p, re.I) for p in _OWNER_READ]
_PACKAGE_READ = [re.compile(p, re.I) for p in _PACKAGE_READ]


def _package_read(text: str) -> str | None:
    """"tell me whether ca-certificates is installed", "installed? libvulkan1", "who ships the htop command"."""
    import system_job
    if system_job.ambiguous_owner(text):
        return None
    for pattern in _OWNER_READ:
        m = pattern.fullmatch(text)
        if m and m["o"].lower() not in _NOT_OWNED and not re.search(r"[.-]$", m["o"]):
            return _sentence_for("packages", {"operation": "owner", "target": m["o"]})
    for pattern in _PACKAGE_READ:
        m = pattern.fullmatch(text)
        if m and re.fullmatch(PACKAGE, m["t"]) and m["t"] not in _NOT_NAMES | {"package", "packages", "installed"} \
                and not re.search(r"[.-]$", m["t"]):
            return _sentence_for("packages", {"operation": "status", "target": m["t"]})
    return None


_METRIC = r"(?P<m>memory|ram|mem|rss|cpu|processor|resident\s+(?:memory|set)(?:\s+size)?)"
# Plural nouns only: "the top process" may or may not be a count of 1.
_PROC_NOUN = r"(?:processes|procs|tasks|programs|hogs|consumers|eaters|ps)"
_PROCESS_READ = _phrases(
    (rf"top\s+(?P<n>{_NUM})\s+by\s+{_METRIC}(?:\s+(?:usage|use|consumption))?",
     lambda m: {"limit": _n(m["n"]), "metric": _metric2(m["m"]), "noun": True}),
    (rf"(?:just\s+)?(?:the\s+)?(?:top|first)\s+(?P<n>{_NUM})(?:\s+(?:only|is\s+fine))?", lambda m: {"limit": _n(m["n"])}),
    (rf"(?:give\s+me\s+)?(?P<n>{_NUM})\s+of\s+them", lambda m: {"limit": _n(m["n"])}),
    (rf"(?:limit(?:ed)?(?:\s+to)?|cap\s+(?:the\s+list|it)\s+at)\s+(?P<n>{_NUM})", lambda m: {"limit": _n(m["n"])}),
    (rf"(?:and\s+)?(?:give\s+me|show\s+me|show|list)\s+(?:the\s+)?(?:top|first)\s+(?P<n>{_NUM})",
     lambda m: {"limit": _n(m["n"])}),
    (rf"(?:the\s+)?(?P<n>{_NUM})(?=\s+(?:(?:heaviest|biggest|largest|hungriest|greediest|top)\s+)?"
     rf"(?:(?:memory|ram|mem|cpu)[- ]?(?:hungry|heavy|intensive)?\s+)?{_PROC_NOUN}{_END})",
     lambda m: {"limit": _n(m["n"])}),
    (rf"(?:(?:sorted|ranked|ordered|sort|rank|order)\s+)?by\s+(?:(?:their|the)\s+)?{_METRIC}"
     rf"(?:\s+(?:usage|use|consumption|utili[sz]ation|load))?", lambda m: {"metric": _metric2(m["m"])}),
    (rf"with\s+the\s+(?:highest|most|largest|biggest)\s+{_METRIC}(?:\s+(?:usage|use|consumption))?",
     lambda m: {"metric": _metric2(m["m"])}),
    (rf"(?:(?:that|which)\s+)?(?:are\s+|is\s+)?(?:using|consuming|eating|hogging|taking|use|consume|eat|hog|take)\s+"
     rf"(?:the\s+)?most\s+{_METRIC}", lambda m: {"metric": _metric2(m["m"])}),
    (rf"(?:what's|whats|what\s+is|who's|who\s+is)\s+(?:using|eating|hogging|burning|pegging|hammering)\s+"
     rf"(?:(?:the\s+)?most|all\s+(?:my|the)|my|the)\s+{_METRIC}", lambda m: {"metric": _metric2(m["m"]), "noun": True}),
    (rf"(?:are\s+)?(?:burning|pegging|hammering)\s+(?:the\s+)?{_METRIC}", lambda m: {"metric": _metric2(m["m"])}),
    (rf"{_METRIC}\s+users", lambda m: {"metric": _metric2(m["m"]), "noun": True}),
    (rf"{_METRIC}(?:[- ]?(?:hungry|heavy|intensive))?(?=\s+{_PROC_NOUN}{_END})",
     lambda m: {"metric": _metric2(m["m"])}),
    (_PROC_NOUN, lambda m: {"noun": True}),
    (r"(?:please|me|the|show|list|get|find|give|display|rank|sort|order|which|what|what\s+are|tell\s+me|"
     r"running|current|heaviest|biggest|largest|hungriest|greediest|top|highest\s+first|descending)",
     lambda m: {}),
)


def _metric2(word: str) -> str:
    return "cpu" if word.lower() in ("cpu", "processor") else "memory"


def _process_read(text: str) -> str | None:
    """"show me the 20 heaviest processes by cpu", "top two memory consumers"."""
    found = _scan(text, _PROCESS_READ)
    if not found or not found.get("noun") or "metric" not in found:
        return None
    args = {"sort": found["metric"]}
    if "limit" in found:
        args["limit"] = found["limit"]
    return _sentence_for("processes", args)


# Output instructions are meaningful only for the query that supplies the field.
_ANSWER = re.compile(r"(?:[.?!]\s+|,? and )(?P<tail>answer with the name|return its name|report it in gb|"
                     r"say if it is active|report the (?:error )?code)\.?$", re.I)


def canonical(request: str) -> str | None:
    """Return a grammar sentence only when every part of the request is read."""
    if (not isinstance(request, str) or len(request) > 2048
            or any(ord(c) < 32 or ord(c) == 127 for c in request)):
        return None
    text = _strip(request)
    tail = _ANSWER.search(text)
    if tail:
        text = text[:tail.start()]
    # A period following a name/path can be literal. Try the original first.
    for phrase in (text, text[:-1] if re.search(r"[A-Za-z0-9]\.$", text) else ""):
        if not phrase:
            continue
        sentence = _one_read(phrase) or _compound(phrase)
        if sentence and tail:
            required = {"answer with the name": "packages", "return its name": "processes",
                        "report it in gb": "resources", "say if it is active": "services",
                        "report the code": "journal", "report the error code": "journal"}
            if _kind(sentence) != required[tail["tail"].lower()]:
                return None
        if sentence:
            return sentence
    return None


# ---- the other way: the grammar sentence for a query ----------------------------

def _one(kind: str, args: dict) -> str | None:
    if kind == "resources":
        k = args.get("kind")
        if k == "memory":
            return "show memory"
        if k == "cpu":
            return "show cpu load"
        if k == "all":
            return "show system resources"
        if k == "disk":
            return f"show disk space on {args.get('path', '/')}"
    if kind == "processes":
        return f"show top {args.get('limit', 10)} processes by {args.get('sort')}"
    if kind == "services":
        scope = "user " if args.get("scope") == "user" else ""
        if "unit" in args:
            return f"show {scope}{_unit(args['unit'])} service status"
        return f"show {scope}{args.get('state', 'all')} services"
    if kind == "packages":
        if args.get("operation") == "status":
            return f"is {args.get('target')} installed"
        return f"which package owns {args.get('target')}"
    if kind == "journal":
        words = {"err": "errors", "warning": "warnings"}.get(args.get("priority"), "journal")
        out = ("user " if args.get("scope") == "user" else "") + words
        if "unit" in args:
            out += f" from the {_unit(args['unit'])} service"
        if "identifier" in args:
            out += f" from the program {args['identifier']}"
        boot = args.get("boot")
        if "since" in args and boot == "current":
            out += " from this boot"
        elif boot == "previous":
            out += " from the previous boot"
        elif "since" not in args and boot == "any":
            out += " from all boots"
        if "since" in args:
            out += f" since {args['since']}"
        if args.get("limit", 50) != 50:
            out += f" last {args['limit']}"
        return out
    return None


def sentence(actions: list) -> str | None:
    """The grammar sentence that reads exactly these queries, or None.

    Checked by parsing it back: a sentence is offered only when the grammar
    reads it as these same queries."""
    import system_job
    parts = []
    for kind, args in actions:
        part = _one(kind, args)
        if part is None:
            return None
        parts.append(part)
    text = " and ".join(parts)
    back = system_job.parse(text)
    if back is None or [[a.kind, a.args] for a in back] != [[k, system_job.normalize(k, a)] for k, a in actions]:
        return None
    return text


FORMS = ("show memory | show cpu load | show disk space on / | show top 5 processes by memory "
         "| show ssh service status | show failed services | errors since 1 hour ago "
         "| errors from the ssh service since 1 hour ago | errors from the program TAG since 10 minutes ago "
         "| is jq installed | which package owns /usr/bin/python3")
