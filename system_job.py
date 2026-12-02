"""Read-only OS queries: five tools, with independently checked arguments.

The grammar consumes the whole request. Model calls must match its complete
reading before any collector runs. Observations are data, never new requests.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

from actions import Refusal


def _enum(*values):
    return {"type": "string", "enum": list(values)}


TOOLS = [
    {"name": "resources", "description": "Read memory, CPU load or filesystem capacity",
     "parameters": {"type": "object", "properties": {
         "kind": _enum("memory", "cpu", "disk", "all"),
         "path": {"type": "string", "description": "absolute filesystem path; default /"}},
         "required": ["kind"], "additionalProperties": False}},
    {"name": "processes", "description": "Read processes ranked by resident memory or sampled CPU",
     "parameters": {"type": "object", "properties": {
         "sort": _enum("memory", "cpu"),
         "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10}},
         "required": ["sort"], "additionalProperties": False}},
    {"name": "services", "description": "Read failed/all loaded services or one exact service's status",
     "parameters": {"type": "object", "properties": {
         "state": _enum("failed", "all"), "unit": {"type": "string"},
         "scope": _enum("system", "user")}, "required": [], "additionalProperties": False}},
    {"name": "journal", "description": "Read recent journal records, with service, boot, time and priority filters",
     "parameters": {"type": "object", "properties": {
         "unit": {"type": "string"},
         "identifier": {"type": "string", "description": "syslog identifier (a program's log tag)"},
         "boot": _enum("current", "previous", "any"),
         "since": {"type": "string", "description": "today, yesterday, N minutes/hours/days ago, or YYYY-MM-DD"},
         "priority": _enum("all", "err", "warning"), "scope": _enum("system", "user"),
         "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 50}},
         "required": [], "additionalProperties": False}},
    {"name": "packages", "description": "Read installed package status or ownership of a command/absolute file path",
     "parameters": {"type": "object", "properties": {
         "operation": _enum("status", "owner"), "target": {"type": "string"}},
         "required": ["operation", "target"], "additionalProperties": False}},
]
DEFAULTS = {
    "resources": {"path": "/"}, "processes": {"limit": 10},
    "services": {"state": "all", "scope": "system"},
    "journal": {"boot": "current", "priority": "all", "scope": "system", "limit": 50},
    "packages": {},
}
UNIT = r"[A-Za-z0-9_][A-Za-z0-9_.@:-]{0,127}"
PACKAGE = r"[a-z0-9][a-z0-9+.-]*(?::[a-z0-9-]+)?"
PATH = r"/(?:[A-Za-z0-9_+.@%=-]+/)*[A-Za-z0-9_+.@%=-]*"
COMMAND = r"[A-Za-z0-9_][A-Za-z0-9_.+-]{0,127}"
# Words that point at or describe a target without naming it.
_VAGUE = frozenset("""
the this that these those it its them they one all any some every each other another my your our their his her mine
anything something everything nothing package packages failed broken new main web user system internet network
binary tool library update updates upgrade driver plugin app application theme software debian linux os
version versions integrity manager history output printer printing audio sound email e-mail wifi wi-fi
vpn database db website webserver firewall gpu webcam camera mouse keyboard screensaver display battery fan
usb kernel boot clock culprit offending server api computer wrong dev stuff security files right correct extra optional
client desktop language documentation debug dummy meta transitional source held leftover obsolete relevant appropriate
proper usual necessary essential whole entire things running crashed dead default first last same stuck old previous current above problematic
misbehaving flaky unknown custom logging dns print journald next recent latest newest recently manually newly apps
drivers fonts kernels games compiler firmware hotfix antivirus module microphone disk ram swap headphones monitor
bios anyone what browser shell editor config service services lists cache dependencies sources syntax prompt
long-running well-known add-on self-hosted third-party in-house top-level follow-up x-window built-in
""".split())
# Not listed, because they are real packages or commands: screen, time, login, script, mail, file, patch,
# daemon, init, systemd.
SINCE = (r"(?:today|yesterday|[1-9][0-9]{0,2} (?:minutes?|hours?|days?) ago"
         r"|[0-9]{4}-[0-9]{2}-[0-9]{2}(?: [0-9]{2}:[0-9]{2}(?::[0-9]{2})?)?(?: [uU][tT][cC])?)")


@dataclass(frozen=True)
class Action:
    kind: str
    args: dict


def _state_word(name):
    """"the failing service", "is the missing package installed": a state, not a name."""
    base = re.sub(r"\.service$", "", name.lower())
    return bool(re.fullmatch(r"[a-z]{3,}(?:ing|ed)", base)) and base not in {"haveged", "named"}


def normalize(kind, args):
    """Strict schema validation, shared by interpretation and collector entry."""
    spec = next((t["parameters"] for t in TOOLS if t["name"] == kind), None)
    if spec is None or not isinstance(args, dict) or set(args) - set(spec["properties"]):
        raise ValueError("unknown system tool or argument")
    if any(key not in args for key in spec["required"]):
        raise ValueError("missing required system argument")
    result = {**DEFAULTS[kind], **args}
    for key, value in result.items():
        prop = spec["properties"][key]
        if prop["type"] == "integer":
            if type(value) is not int or not prop["minimum"] <= value <= prop["maximum"]:
                raise ValueError("system query limit is out of range")
        elif not isinstance(value, str) or not value or len(value) > 512:
            raise ValueError("system argument must be a bounded string")
        if "enum" in prop and value not in prop["enum"]:
            raise ValueError("unsupported system argument")
    for key in ("unit", "identifier", "target", "path"):
        if ".." in str(result.get(key, "")):
            raise ValueError("name one exact target, not a range")
    if re.fullmatch(r"[0-9]+(?:st|nd|rd|th)?(?:\.service)?", str(result.get("unit", "x")), re.I):
        raise ValueError("name one exact service")     # "the 3rd service"
    if "unit" in result and re.search(r"\.(?:timer|socket|mount|automount|slice|target|path|scope|device|swap)$",
                                      result["unit"], re.I):
        raise ValueError("only services are read")
    if "unit" in result:
        if (not re.fullmatch(UNIT, result["unit"]) or result["unit"].endswith(".")
                or result["unit"].lower() in _VAGUE):
            raise ValueError("name one exact service")
        if not result["unit"].endswith(".service"):
            result["unit"] += ".service"
    if "identifier" in result:
        if (not re.fullmatch(UNIT, result["identifier"]) or result["identifier"].endswith(".")
                or result["identifier"].lower() in _VAGUE):
            raise ValueError("name one exact program tag")
        if "unit" in result:
            raise ValueError("choose a service or a program tag, not both")
    if "path" in result and (not re.fullmatch(PATH, result["path"]) or re.search(r"[^/]\.$", result["path"])):
        raise ValueError("use an absolute filesystem path without wildcards or spaces")
    if kind == "resources" and result["kind"] not in ("disk", "all") and result["path"] != "/":
        raise ValueError("only disk queries take a path")
    if kind == "services" and "unit" in result and result["state"] != "all":
        raise ValueError("choose a service status or a failed-service list")
    if "since" in result:
        if not re.fullmatch(SINCE, result["since"]):
            raise ValueError("unsupported journal time")
        stamp = re.fullmatch(r"([0-9]{4}-[0-9]{2}-[0-9]{2})(?: ([0-9]{2}:[0-9]{2}(?::[0-9]{2})?))?(?: utc)?",
                             result["since"], re.I)
        if stamp:
            # A real date and time only ("2026-13-40" and "25:61" are refused).
            from datetime import date, time
            date.fromisoformat(stamp[1])
            if stamp[2]:
                time.fromisoformat(stamp[2])
            result["since"] = result["since"][:10] + result["since"][10:].replace("utc", "UTC")
    if kind == "packages":
        pattern = PACKAGE if result["operation"] == "status" else f"(?:{PATH}|{COMMAND})"
        if (not re.fullmatch(pattern, result["target"]) or result["target"].lower() in _VAGUE
                or result["target"].endswith((".", "-"))):
            raise ValueError("name one exact package, command or absolute file path")
    return result


def action(tool, **args):
    return Action(tool, normalize(tool, args))


def ambiguous_owner(request):
    """A definite generic object needs a name, not a guessed command target.

    `owns file` and `owns the file command` still name the real file utility.
    `owns the file`, `provides the compiler` do not say which one the caller means.
    """
    return isinstance(request, str) and bool(re.search(
        r"\b(?:which|what) package (?:provides|owns) (?:the|this|that|my) [^/\s]+\s*[?!.]*$", request.strip(), re.I))


def _clause(text):
    if ambiguous_owner(text):
        return None

    def match(pattern):
        return re.fullmatch(pattern, text, re.I)

    if match(r"(?:show |check )?(?:system resources|resource usage)"):
        return [action("resources", kind="all")]
    if match(r"why is my machine slow"):     # the registered dev row; other diagnosis wording holds
        return [action("resources", kind="all"), action("processes", sort="cpu")]
    if match(r"(?:show |check )?(?:memory|ram|swap)(?: usage| status)?|how much (?:memory|ram) is (?:free|available)"):
        return [action("resources", kind="memory")]
    if match(r"(?:show |check )?(?:cpu load|load averages?|system load)"):    # load averages are cpu
        return [action("resources", kind="cpu")]
    m = match(rf"(?:show |check )?(?:disk space|disk usage|free space)(?: (?:on|for) (?P<path>{PATH}|the root disk))?")
    if not m:
        m = match(rf"how much (?:disk )?space is (?:left|free)(?: on (?P<path>{PATH}|the root disk))?")
    if m:
        return [action("resources", kind="disk", path=m["path"] if m["path"] and m["path"] != "the root disk" else "/")]
    m = match(r"(?:what(?:'s| is) (?:using|consuming) (?:all )?(?:my |the )?(?:most )?(?P<metric>memory|ram|cpu)|"
              r"(?:show |list )?(?:the )?(?:top (?P<limit>[0-9]+) )?processes (?:by|using the most) (?P<sort>memory|ram|cpu))")
    if m:
        sort = (m["metric"] or m["sort"]).lower()
        return [action("processes", sort="memory" if sort == "ram" else sort, limit=int(m["limit"] or 10))]
    m = match(r"(?:show |list )?(?:(?P<scope>user|system) )?(?P<state>failed|all) services")
    if m:
        return [action("services", state=m["state"].lower(), scope=(m["scope"] or "system").lower())]
    m = match(rf"(?:show |check )?(?:the )?(?:(?P<scope>user|system) )?(?:status of (?:the )?)?(?P<unit>{UNIT}) service(?: status)?")
    if m:
        return [action("services", unit=m["unit"], scope=(m["scope"] or "system").lower())]
    if match(r"what failed during (?:this|the current) boot"):
        return [action("services", state="failed"), action("journal", priority="err")]
    m = match(rf"(?:show |read |list )?(?:the )?(?:(?P<scope>user|system) )?"
              rf"(?P<kind>journal|logs|errors|warnings)(?: from (?:the )?(?P<unit>{UNIT}) service"
              rf"| from (?:the )?program (?P<ident>{UNIT}))?"
              rf"(?: (?:from|during) (?P<boot>this|the current|the previous|all) boots?)?"
              rf"(?: since (?P<since>{SINCE}))?(?: (?:limit|last) (?P<limit>[0-9]+)(?: entries)?)?")
    if m:
        args = {"priority": {"errors": "err", "warnings": "warning"}.get(m["kind"].lower(), "all"),
                "scope": (m["scope"] or "system").lower(), "limit": int(m["limit"] or 50)}
        if m["unit"]:
            args["unit"] = m["unit"]
        if m["ident"]:
            args["identifier"] = m["ident"]
        args["boot"] = {"this": "current", "the current": "current", "the previous": "previous", "all": "any"}.get(
            (m["boot"] or "").lower(), "any" if m["since"] else "current")
        if m["since"]:
            args["since"] = m["since"].lower()
        return [action("journal", **args)]
    m = match(rf"(?:which|what) package (?:provides|owns) (?:the )?(?P<target>{PATH}|{COMMAND})(?: command)?")
    if m:
        return [action("packages", operation="owner", target=m["target"])]
    m = match(rf"is (?P<target>{PACKAGE}) installed|(?:show |check )?(?:package )?(?P<package>{PACKAGE}) package status")
    if m:
        return [action("packages", operation="status", target=m["target"] or m["package"])]
    return None


def continues(parts):
    """A later part that only makes sense with the part before it.

    "processes by cpu and memory" (a second measure), "the ssh service and the logs" (the logs
    of what?), "errors from nginx and the docker service" (a second name for the same read)."""
    for a, b in zip(parts, parts[1:]):
        if (re.search(r"\b(?:by|most) (?:the )?(?:cpu|memory|ram|mem|rss)(?: usage| use)?$", a, re.I)
                and re.match(r"(?:cpu|memory|ram|mem|rss|swap|load)\b", b, re.I)):
            return True
        if re.fullmatch(r"(?:(?:show|check|read|get|pull) )?(?:me )?(?:the|its|their) (?:logs?|journal|errors|warnings)",
                        b.strip(), re.I):
            return True
        if re.fullmatch(rf"(?:the )?{UNIT} (?:service|unit)", b.strip(), re.I):
            return True
    return False


def parse(request):
    """The queries the request states, or None. An agent's wording of one query is
    read through its grammar sentence (system_agent.canonical)."""
    found = _parse(request)
    if found is None and isinstance(request, str) and len(request) <= 2048 \
            and not any(ord(c) < 32 or ord(c) == 127 for c in request):
        import system_agent
        sentence = system_agent.canonical(request)
        if sentence is not None:
            found = _parse(sentence)
    if found and any(_state_word(a.args.get(key, "")) for a in found for key in ("unit", "target")):
        return None     # a request's "failing service" is a state, never a name (a model's call may name one)
    if found and isinstance(request, str) and _described(request, found):
        return None
    return found


def _described(request, found):
    """"check the frontend service": a plain word after "the" describes a service; it names one
    only when it is a known service or shaped like a unit name (systemd-resolved, php8.2-fpm, x@y)."""
    import system_agent
    units = {re.sub(r"\.service$", "", a.args["unit"]).lower() for a in found if "unit" in a.args}
    for m in re.finditer(r"\bthe\s+((?-i:[a-z]+))\s+(?:service|unit|daemon)\b", request, re.I):
        word = m[1].lower()
        if word in units and word not in system_agent._SERVICES:
            return True
    return False


def _parse(request):
    if not isinstance(request, str) or not request or len(request) > 2048:
        return None
    # No control characters, multi-line text or executable syntax. Values keep case.
    if any(ord(c) < 32 or ord(c) == 127 for c in request):
        return None
    text = " ".join(request.strip().split()).replace("’", "'")
    text = re.sub(r"^(?:please |can you |could you )", "", text, flags=re.I)
    text = re.sub(r"(?:,? please|,? thanks)$", "", text, flags=re.I)
    text = re.sub(r"(?<=[\w\s)'\"/])[?!]+$", "", text)     # never after a dot: "python3.?" is a pattern
    text = re.sub(r"(?<=[A-Za-z0-9/])\.$", "", text)          # a sentence's full stop, once
    try:
        single = _clause(text)
        if single:
            return single
        parts = re.split(r",? and (?:then )?", text, flags=re.I)
        if 2 <= len(parts) <= 3 and not continues(parts):
            groups = [_clause(part) for part in parts]
            if (all(groups) and sum(len(group) for group in groups) <= 3
                    and sum(a.kind == "journal" for group in groups for a in group) <= 1):
                # two journal reads in one sentence share their filters ("errors and warnings from nginx")
                actions = [a for group in groups for a in group]
                if any(a.kind == "journal" and "unit" not in a.args and "identifier" not in a.args for a in actions) \
                        and any("unit" in a.args or "target" in a.args for a in actions):
                    return None     # "nginx status and logs": the logs of what? the request does not say
                disks = [a for group in groups for a in group if a.kind == "resources" and a.args["kind"] == "disk"]
                if len(disks) > 1 and any(not re.search(r"\bon\b|\bfor\b|/", part) for part in parts
                                          if any(a.kind == "resources" and a.args["kind"] == "disk" for a in _clause(part))):
                    return None     # "disk space and free space on /home": one path for both
                found = []
                for item in (item for group in groups for item in group):
                    if item not in found:       # "memory and swap" is one memory read
                        found.append(item)
                return found
    except (ValueError, OverflowError):
        pass
    return None


def interpret(request, calls):
    wanted = parse(request)
    if wanted is None:
        return [Refusal("system", "unsupported or incomplete read-only query; name a resource, process metric, service, journal filter or package")]
    if not isinstance(calls, list) or len(calls) != len(wanted):
        return [Refusal("system", "model did not return every requested query exactly once")]
    observed = []
    try:
        for call in calls:
            if not isinstance(call, dict):
                raise ValueError("malformed system call")
            observed.append(Action(call.get("name"), normalize(call.get("name"), call.get("arguments"))))
    except (ValueError, TypeError) as error:
        return [Refusal("system", str(error))]
    if observed != wanted:
        return [Refusal("system", "model query, target or filters differ from the complete request")]
    return wanted


class Baseline:
    """Explicit engine-free grammar baseline; never presented as model inference."""
    label = "system grammar baseline"

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def reset(self):
        pass

    def complete(self, request):
        return {"function_calls": [{"name": a.kind, "arguments": a.args} for a in parse(request) or []]}
