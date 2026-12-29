"""Carry out admitted agents-job actions through Kilix's own tools.

- An explicit subagent launches with tb-agent --new in a fresh tmux session.
  This bypasses provider permissions and accepts supported trust prompts.
- A pane launch is `kilix agent-control new-tab|split`, anchored to the caller's
  own pane (its broker identity checked), with the directory resolved here.
  It records the client's trust for exactly that directory
  (`--trust-folder`), and adds an approval skip only when Kilix's
  coding-yolo setting is on (`--coding-yolo`; the request never decides).
- A wait is `kilix panes wait PANE --for idle|waiting`. Prompted and resumed
  launches first observe `working`. A message sent while working must cross
  idle then working before a following wait, because panes/v1 has no turn id.
- A message is `kilix agent-control send PANE --expect-broker B --submit`,
  after an optional wait for idle. It is held only while the session is
  `waiting` on an approval or a menu, where a submitted line could answer
  it. Steering while working is allowed only for readers that distinguish
  `waiting` from events seen in real transcripts (Claude, Grok); others (Codex
  until its approval events are seen with approvals on, qwen-omp, Kimi) take
  messages only idle.

Directories resolve to exactly one existing directory: an explicit path, the
caller's directory ("here"), a name or alias in ~/.config/kilix-needle/dirs.json,
or a repository name found under ~/gpu_terminal (never ~/research, never a
generic name). Scanned names shorter than three characters and names that are
not unique across every scanned depth refuse. Sessions resolve to exactly one
live agent pane in that directory. Ambiguity refuses; nothing is created.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import time
import uuid

import agents
import kilix
import pane_route

HERE = ("here", "this repo", "this directory", "the current folder", "this folder",
        "the current directory", "this project")
# Only the source tree is scanned for a bare name: ~/research holds review
# seats, reference clones and test checkouts whose names are generic ("base",
# "checkout"), so it is reached by path or dirs.json (review R14 round 4, 54).
ROOTS = ("gpu_terminal",)
# Names too generic to pick a checkout by, whatever the scan finds.
_GENERIC_NAMES = frozenset(("base", "checkout", "repo", "repository", "src", "source", "main",
                            "master", "test", "tests", "work", "code", "project", "app", "lib",
                            "tmp", "temp", "old", "new", "copy", "clone", "review", "seat",
                            "reference", "refs", "agents", "docs"))
PROVIDER_AGENT = {"claude": "claude", "codex": "codex", "grok": "grok", "omp": "qwen-omp",
                  "kimi": "kimi"}
_SCAN_SKIP = frozenset(("node_modules", "venv", "virtualenv", "env", "scratch",
                        "scratch-workers", "worktree", "worktrees"))
_DIR_SCAN_CACHE: dict[Path, tuple[float, tuple[tuple[str, Path, int], ...]]] = {}
_DIR_SCAN_TTL = 60.0
# Codex's approval events are read (008c8d6) but not yet seen live with
# approvals on, and codex has other modals the reader doesn't cover; until a
# live check, codex takes messages only when idle (R14 round 4, 55).
_WORKING_STEER_AGENTS = frozenset(("claude", "grok"))


class AgentsError(RuntimeError):
    def __init__(self, message: str):
        if "cannot verify caller broker ownership" in message:
            message += (". Run the caller directly in a Kilix pane outside tmux, "
                        "then check 'kilix agent-control list' there. The target's "
                        "pane number or broker cannot establish caller ownership.")
        super().__init__(message)


def _run(argv: list[str], timeout: float = 30) -> str:
    try:
        done = subprocess.run([kilix.KILIX, *argv], capture_output=True, text=True,
                              timeout=timeout, check=False,
                              env=pane_route.unseen() if argv[:2] == ["panes", "list"] else None)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise AgentsError(f"kilix {argv[0]} failed: {error}") from error
    if done.returncode != 0:
        raise AgentsError(done.stderr.strip() or f"kilix {argv[0]} exited {done.returncode}")
    return done.stdout


def _skip_scan_dir(name: str) -> bool:
    low = name.casefold()
    return (name.startswith(".") or low in _SCAN_SKIP or low.startswith(("scratch-", "worktree-"))
            or low.endswith(("-scratch", "-worktree", "-worktrees")))


def _git_directories(home: Path) -> tuple[tuple[str, Path, int], ...]:
    """Briefly cached, bounded index of checkout roots below the source roots."""
    key = home.resolve()
    now = time.monotonic()
    cached = _DIR_SCAN_CACHE.get(key)
    if cached is not None and now - cached[0] < _DIR_SCAN_TTL:
        return cached[1]
    found = []
    for root in ROOTS:
        base = key / root
        if not base.is_dir() or base.is_symlink():
            continue
        pending = [(base, 0)]
        while pending:
            candidate, depth = pending.pop()
            # A directory-valued .git marks a top-level checkout. Do not walk
            # into it: nested .git files are submodules/worktrees, not another
            # checkout for name resolution.
            if (candidate / ".git").is_dir():
                found.append((candidate.name, candidate.resolve(), depth))
                continue
            if depth >= 3:
                continue
            try:
                children = candidate.iterdir()
                directories = [child for child in children
                               if child.is_dir() and not child.is_symlink()
                               and not _skip_scan_dir(child.name)]
            except OSError:
                continue
            pending.extend((child, depth + 1) for child in directories)
    answer = tuple(found)
    _DIR_SCAN_CACHE[key] = (now, answer)
    return answer


def _directory_map(home: Path, names: tuple[str, ...]) -> Path | None:
    """Resolve one exact configured name or alias."""
    map_file = home / ".config" / "kilix-needle" / "dirs.json"
    if not map_file.exists():
        return None
    try:
        mapped = json.loads(map_file.read_text())
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise AgentsError(f"cannot read directory map {map_file}: {error}") from error
    if not isinstance(mapped, dict):
        raise AgentsError(f"directory map {map_file} must be a JSON object")
    for name in names:
        if name not in mapped:
            continue
        value = mapped[name]
        if not isinstance(value, str) or not Path(value).is_absolute():
            raise AgentsError(f"directory map entry {name!r} must be an absolute path")
        path = Path(value).resolve()
        if not path.is_dir():
            raise AgentsError(f"directory map entry {name!r} is not an existing directory")
        return path
    return None


def resolve_dir(said: str, *, cwd: str | None = None, home: Path | None = None) -> Path:
    """Exactly one existing directory for the words the request used."""
    home = home or Path.home()
    raw = said.strip()
    if raw.startswith(("~/", "/")):
        path = ((home / raw[2:]) if raw.startswith("~/") else Path(raw)).resolve()
        if not path.is_dir():
            raise AgentsError(f"{said} is not an existing directory")
        return path
    folded = agents._fold(said)
    if folded in HERE:
        if not cwd:
            raise AgentsError("the calling pane's directory is unknown; 'here' cannot be resolved")
        path = Path(cwd).resolve()
        if not path.is_dir():
            raise AgentsError(f"the calling pane's directory is not available: {cwd}")
        return path
    name = raw
    if name.casefold().startswith("the "):
        name = name[4:]
    for suffix in agents._DIR_SUFFIX:          # the words the checks take after a name
        if name.casefold().endswith(" " + suffix):
            name = name[:-len(suffix) - 1]
            break

    configured = _directory_map(home, tuple(dict.fromkeys((raw, name))))
    if configured is not None:
        return configured

    found = [] if len(name) < 3 or name.casefold() in _GENERIC_NAMES else sorted({path for repo_name, path, _depth
                                             in _git_directories(home)
                                             if repo_name == name})
    if len(found) != 1:
        candidates = "none" if not found else ", ".join(map(str, found))
        raise AgentsError(
            f"{said}: {'no' if not found else len(found)} matching directories; "
            f"candidates: {candidates}; add the intended name or alias to "
            "~/.config/kilix-needle/dirs.json")
    return found[0]


def _listing(argv: list[str]) -> dict:
    try:
        listing = json.loads(_run(argv))
    except (TypeError, ValueError, json.JSONDecodeError) as error:
        raise AgentsError(f"kilix {argv[0]} returned invalid JSON: {error}") from error
    if not isinstance(listing, dict) or not isinstance(listing.get("panes", []), list):
        raise AgentsError(f"kilix {argv[0]} returned an invalid listing")
    return listing


def caller_info() -> tuple[int, str, str | None]:
    """This process's own pane, broker identity and pane cwd."""
    listing = _listing(["agent-control", "list"])
    pane = listing.get("caller_pane")
    matches = [item for item in listing.get("panes", [])
               if isinstance(item, dict) and item.get("pane_id") == pane]
    # JSON true and 1.0 compare equal to 1 in Python. Neither names a pane.
    if type(pane) is not int or pane < 1 or len(matches) != 1 or type(matches[0]["pane_id"]) is not int:
        raise AgentsError("the caller's own pane is unknown; run from a Kilix pane")
    item, = matches
    cwd = item.get("cwd") if isinstance(item.get("cwd"), str) else None
    return pane, _broker_id(item), cwd


def caller() -> tuple[int, str]:
    pane, broker, _cwd = caller_info()
    return pane, broker


def calling_cwd() -> str | None:
    return caller_info()[2]


PROC_ROOT = "/proc"      # where a tmux client's environment is read from (tests point it at a fake tree)

# tmux's global options: those that take an argument, and those that do not.
_TMUX_WITH_ARGUMENT = frozenset("cfLST")
_TMUX_FLAGS = frozenset("2CDlNuvV")


def _tmux_options(argv) -> dict[str, str] | None:
    """The global options of a tmux client's argv, or None when the argv cannot be read exactly.

    Options may be combined (`-uv`), their argument may be attached (`-S/run/sock`) or the next word,
    and the first word that is not an option starts the command (`attach`). A later -S/-L wins.
    """
    options: dict[str, str] = {}
    index = 1
    while index < len(argv):
        word = str(argv[index])
        if word == "--":
            break
        if not word.startswith("-") or word == "-":
            break
        position = 1
        while position < len(word):
            letter = word[position]
            if letter in _TMUX_WITH_ARGUMENT:
                value = word[position + 1:]
                if not value:
                    index += 1
                    if index >= len(argv):
                        return None
                    value = str(argv[index])
                options[letter] = value
                break
            if letter not in _TMUX_FLAGS:
                return None
            position += 1
        index += 1
    return options


def _process_environment(pid, *, proc_root: str = "/proc") -> dict[str, str | None] | None:
    """The environment a process started with, from /proc/<pid>/environ; None when unreadable.

    A value that is not valid UTF-8 is `None`: a path is never rebuilt from a lossy decoding.
    """
    if not isinstance(pid, int) or pid <= 0:
        return None
    raw = _read_bounded(Path(proc_root) / str(pid) / "environ", _MAX_ENVIRON_BYTES)
    if raw is None:
        return None
    found: dict[str, str | None] = {}
    for entry in raw.split(b"\0"):
        name, separator, value = entry.partition(b"=")
        if not (separator and name):
            continue
        try:
            found[name.decode()] = value.decode()
        except UnicodeDecodeError:
            try:
                found[name.decode()] = None
            except UnicodeDecodeError:
                pass
    return found


_MAX_CMDLINE_BYTES = 1 << 20
_MAX_ENVIRON_BYTES = 4 << 20


def _read_bounded(path, limit: int) -> bytes | None:
    """The whole file when it is at most `limit` bytes; None when unreadable or longer (never a prefix)."""
    try:
        with open(path, "rb") as handle:
            data = handle.read(limit + 1)
    except OSError:
        return None
    return None if len(data) > limit else data


def _read_client(pid: int, *, proc_root: str) -> tuple[tuple[str, ...], str] | str:
    """(live command line, working directory) of the process, or the reason it cannot be read."""
    raw = _read_bounded(Path(proc_root) / str(pid) / "cmdline", _MAX_CMDLINE_BYTES)
    if raw is None:
        return "the client process cannot be read, or its command line is too long to read whole"
    parts = raw.split(b"\0")
    if parts and parts[-1] == b"":
        parts.pop()
    try:
        argv = tuple(part.decode() for part in parts)
    except UnicodeDecodeError:
        return "the client's command line is not valid text"
    try:
        cwd = os.readlink(Path(proc_root) / str(pid) / "cwd")
    except OSError:
        return "the client's directory cannot be read"
    return argv, cwd


_TMUX_VARIABLE = re.compile(r"(?P<path>[^,]+),(?P<pid>\d+),(?P<session>\d+)\Z")


def tmux_socket(item: dict, *, proc_root: str = "/proc") -> tuple[str | None, str]:
    """(socket path, "") of one tmux client in the listing, or (None, why it is not established).

    The listing is a snapshot, so the client is read first (command line and working directory must
    equal the listing, and the listing must name its pid), its environment is read to derive the socket,
    and the command line and directory are read AGAIN: a client that changed meanwhile names no socket.
    """
    pid = item.get("pid")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None, "the listing names no valid client process, so nothing can be checked"
    argv = item.get("argv") if isinstance(item.get("argv"), list) else []
    first = _read_client(pid, proc_root=proc_root)
    if isinstance(first, str):
        return None, first
    if list(first[0]) != [str(value) for value in argv]:
        return None, "the client's command line is not the one listed"
    cwd = item.get("cwd")
    if isinstance(cwd, str) and cwd and first[1] != cwd:
        return None, "the client's directory is not the one listed"
    result = _socket_of(dict(item, cwd=first[1]), argv, proc_root=proc_root)
    if result[0] is None:
        return result
    if _read_client(pid, proc_root=proc_root) != first:
        return None, "the client changed while it was being read"
    return result


def _socket_of(item: dict, argv: list, *, proc_root: str) -> tuple[str | None, str]:
    """The socket the (already checked) client's argv, directory and environment establish.

    Only what the client's own argv, working directory and environment prove is returned: -S (a
    relative one joined to the client's directory, and left as written so the filesystem resolves any
    `..` through symlinks), else -L's name, else the socket in the client's $TMUX, else "default", below
    the client's $TMUX_TMPDIR (or /tmp) in tmux-<uid>. Needle's own environment says nothing about the
    client. An empty or relative-by-environment path, a lossy decoding, or a $TMUX that is not exactly
    `PATH,PID,SESSION` is refused rather than guessed (tmux cuts $TMUX at its first comma).
    """
    options = _tmux_options(argv)
    if options is None:
        return None, "its command line has an option that cannot be read exactly"
    if "L" in options and not options["L"]:
        return None, "its -L name is empty"
    if "S" in options:
        path = options["S"]
        if not path:
            return None, "its -S path is empty"
        if os.path.isabs(path):
            return path, ""
        cwd = item.get("cwd")
        if not isinstance(cwd, str) or not os.path.isabs(cwd):
            return None, "its -S path is relative and the client's directory is unknown"
        return os.path.join(cwd, path), ""
    environment = _process_environment(item.get("pid"), proc_root=proc_root)
    if environment is None:
        return None, "the client's environment cannot be read, and its TMUX_TMPDIR decides the socket"
    for name in ("TMUX", "TMUX_TMPDIR"):
        if name in environment and environment[name] is None:
            return None, f"the client's {name} is not valid text"
    if "L" not in options and environment.get("TMUX"):
        match = _TMUX_VARIABLE.match(environment["TMUX"])
        if match is None:
            return None, "the client's TMUX is not of the form PATH,PID,SESSION"
        if not os.path.isabs(match["path"]):
            return None, "the socket in the client's TMUX is relative"
        return match["path"], ""
    base = environment.get("TMUX_TMPDIR") or "/tmp"
    if not os.path.isabs(base):
        return None, "the client's TMUX_TMPDIR is relative"
    name = options["L"] if "L" in options else "default"
    if "/" in name:
        return None, "its -L name contains a slash"
    try:
        uid = os.stat(Path(proc_root) / str(item["pid"])).st_uid
    except OSError:
        return None, "the client's owner cannot be read"
    return os.path.join(base, f"tmux-{uid}", name), ""


def _tmux_panes(panes, caller_pane, directory: Path) -> list[dict]:
    """Panes with no coding session whose foreground is a tmux client.

    A coding agent running inside tmux is invisible to Kilix (its foreground program is tmux), so the
    state of such a session cannot be read, and nothing is sent into tmux from here. Each entry says
    the pane, whether the client runs in the requested directory, and its socket (or why it has none).
    """
    found = []
    for pane in panes:
        if not isinstance(pane, dict) or pane.get("pane_id") == caller_pane or pane.get("coding_session") is not None:
            continue
        process = pane.get("process") if isinstance(pane.get("process"), dict) else {}
        for item in process.get("foreground") or []:
            argv = item.get("argv") if isinstance(item, dict) and isinstance(item.get("argv"), list) else []
            if argv and os.path.basename(str(argv[0])) == "tmux":
                where = item.get("cwd") or pane.get("cwd") or ""
                try:
                    here = bool(where) and Path(where).resolve() == directory
                except (OSError, RuntimeError):
                    here = False
                socket, why = tmux_socket(item, proc_root=PROC_ROOT)
                found.append({"pane": pane.get("pane_id"), "here": here, "socket": socket, "why": why})
                break
    return found


def _tmux_hint(agent: str, directory: Path, hosted: list[dict]) -> str:
    """Why nothing is sent, which panes run tmux, and an exact way to reach each one's server."""
    near = [item for item in hosted if item["here"]]
    shown = (near or hosted)[:5]
    scope = ("A pane here runs tmux" if near else
             "No pane running tmux is in that directory; tmux clients elsewhere may host it")
    lines = []
    seen = set()
    for item in shown:
        if item["socket"] is None:
            lines.append(f"pane {item['pane']}: its tmux socket is not established ({item['why']}), so none is "
                         "named; to find it, run `tmux display-message -p '#{socket_path}'` inside that pane")
        elif item["socket"] not in seen:
            seen.add(item["socket"])
            quoted = shlex.quote(item["socket"])
            lines.append(f"pane {item['pane']}: kilix-needle tmux --socket {quoted} 'list sessions' "
                         f"(or tmux -S {quoted} attach)")
        else:
            lines.append(f"pane {item['pane']}: the same server as above")
    return (f"no {agent} session in {directory} that Kilix can read. {scope}: an agent inside tmux can be "
            "running there, but Kilix cannot read its state and no message is sent into tmux. "
            "A socket is named only when the client's own command line, directory and environment "
            "establish it; the directory an agent works in inside tmux is not visible here. " + "; ".join(lines))


def _unreadable(agent: str) -> str:
    return (f"Kilix cannot read the state of this {agent} session (its activity is 'agent': no exact, "
            "current evidence names idle, working or waiting), so nothing is sent to it and waiting "
            "for it would never end" + (
                "; Codex exposes no exact current-session identity" if agent == "codex" else ""))


def find_session(agent: str, directory: Path, *, caller_pane: int | None = None) -> dict:
    """Exactly one live pane of that agent in that directory."""
    if caller_pane is None:
        caller_pane = caller_info()[0]
    snapshot = _listing(["panes", "list", "--json"])
    matches = []
    for pane in snapshot.get("panes", []):
        if not isinstance(pane, dict) or pane.get("pane_id") == caller_pane:
            continue
        coding = pane.get("coding_session")
        if not isinstance(coding, dict) or coding.get("state", "live") != "live":
            continue
        provider = PROVIDER_AGENT.get(str(coding.get("provider") or ""))
        cwd = coding.get("cwd") or pane.get("cwd") or ""
        if (provider == agent and isinstance(cwd, str) and Path(cwd).is_absolute()
                and Path(cwd).resolve() == directory):
            matches.append(pane)
    lookup = "Check the provider, directory and pane number with 'kilix panes list --json'."
    if not matches:
        hosted = _tmux_panes(snapshot.get("panes", []), caller_pane, directory)
        if hosted:
            raise AgentsError(_tmux_hint(agent, directory, hosted) + " " + lookup)
        raise AgentsError(f"no live {agent} sessions in {directory} apart from the caller. {lookup}")
    numbers = [item.get("pane_id") for item in matches]
    if (any(type(n) is not int or not 1 <= n <= 999999999 for n in numbers)
            or len(set(numbers)) != len(numbers)):
        raise AgentsError(f"Kilix listed missing or duplicate pane numbers. {lookup}")
    if len(matches) > 1:
        from commands_contract import PANE_AGENTS
        target = f"{agent} in " if agent in PANE_AGENTS else ""
        choices = ", ".join(f"pane {n}" for n in sorted(numbers))
        raise AgentsError(f"{len(matches)} live {agent} sessions in {directory} ({choices}). "
                          f"Choose one by number, for example 'tell {target}pane {min(numbers)}: "
                          "report progress'.")
    return matches[0]


def _foreground(pane: dict) -> str:
    """The pane's foreground program names, for a refusal's reason."""
    process = pane.get("process") if isinstance(pane.get("process"), dict) else {}
    names = [os.path.basename(str(item["argv"][0])) for item in process.get("foreground") or []
             if isinstance(item, dict) and isinstance(item.get("argv"), list) and item["argv"]]
    return ", ".join(dict.fromkeys(names)) or str(process.get("name") or "nothing Kilix can name")


def find_pane(pane: str, *, agent: str | None = None, broker: str | None = None, label: str | None = None,
              caller_pane: int | None = None, snapshot: list | None = None) -> dict:
    """The coding-agent pane a request names by number, verified; never a guess.

    The pane must exist and not be the caller's own; when the request names a
    broker, the pane must have exactly that broker; it must hold a live
    coding-agent session that Kilix reads (`coding_session` with a provider
    the agents job messages), of the agent the request names when it names
    one, with the exact requested label if given, reporting an absolute
    working directory and a readable state. A
    shell, an editor, a tmux client or anything else is refused here, before
    anything is typed. The caller still checks the state it may send in and
    binds the broker it observed, as for a session found by directory.
    After a Kilix restart the number alone may be an old one, and is refused
    until the panes were listed again; a named broker shows which pane is meant.
    """
    if not isinstance(pane, str) or not re.fullmatch(r"[1-9][0-9]{0,8}", pane):
        raise AgentsError(f"{pane!r} is not a Kilix pane number")
    if broker is None and (reason := pane_route.stated()):
        raise AgentsError(reason)
    number = int(pane)
    if caller_pane is None:
        caller_pane = caller_info()[0]
    if number == caller_pane:
        raise AgentsError(f"pane {number} is the pane this request comes from; nothing is typed into it")
    if snapshot is None:
        snapshot = _listing(["panes", "list", "--json"]).get("panes", [])
    found = [item for item in snapshot if isinstance(item, dict) and item.get("pane_id") == number]
    if not found:
        raise AgentsError(f"pane {number} is gone. Check 'kilix panes list --json' for the current target")
    if len(found) != 1:
        raise AgentsError(f"Kilix lists pane {number} more than once; nothing is sent")
    item = found[0]
    if type(item["pane_id"]) is not int:
        raise AgentsError(f"Kilix returned an invalid identity for pane {number}")
    observed = _broker_id(item)
    if broker is not None and observed != broker:
        raise AgentsError(f"pane {number} has broker {observed}, not {broker}: it was replaced or the "
                          "broker id is wrong, so nothing is sent")
    coding = item.get("coding_session")
    if not isinstance(coding, dict) or coding.get("state", "live") != "live":
        program = _foreground(item)
        extra = ("; an agent inside tmux cannot be read, and nothing is sent into tmux"
                 if "tmux" in program.split(", ") else "")
        raise AgentsError(f"pane {number} holds no live coding-agent session that Kilix reads (it runs "
                          f"{program}){extra}; nothing is typed into it")
    provider = PROVIDER_AGENT.get(str(coding.get("provider") or ""))
    if provider is None:
        raise AgentsError(f"pane {number} runs a coding agent this job does not message "
                          f"({coding.get('provider')!r}); nothing is sent")
    if agent is not None and provider != agent:
        raise AgentsError(f"pane {number} holds a {provider} session, not {agent}; nothing is sent")
    if label is not None:
        # A pane title may be stale. It cannot override a session title.
        title = coding.get("title")
        if title is None or title == "":
            title = item.get("title")
        lookup = "Check the current session with 'kilix panes list --json'."
        if not isinstance(title, str) or not title.strip():
            raise AgentsError(f"cannot verify label {label!r} in pane {number} because the live session "
                              f"has no readable title. {lookup}")
        if title != label:
            raise AgentsError(f"label {label!r} does not match the live session title in pane {number}. {lookup}")
    cwd = coding.get("cwd") or item.get("cwd")
    if not isinstance(cwd, str) or not Path(cwd).is_absolute():
        raise AgentsError(f"the session in pane {number} reports no working directory; nothing is sent")
    if item.get("activity") == "agent":
        raise AgentsError(_unreadable(provider))
    return item


def _broker_id(pane: dict) -> str:
    broker = pane.get("broker")
    if isinstance(broker, dict):
        broker = broker.get("session_id")
    if not isinstance(broker, str) or not broker or not broker.isprintable() or " " in broker:
        raise AgentsError(f"pane {pane.get('pane_id')} has no broker identity")
    return broker


def _check_delivery(agent: str, activity: str) -> None:
    if activity == "agent":
        raise AgentsError(_unreadable(agent))
    if activity not in ("idle", "working"):
        raise AgentsError("the session is not idle or working; the message is held")
    # Only readers which distinguish approval/menu waits may steer a working turn.
    if agent not in _WORKING_STEER_AGENTS and activity != "idle":
        raise AgentsError(f"a {agent} session takes a message only when idle; "
                          "ask to wait until it is done first")


@dataclass
class Step:
    action: agents.Action
    summary: str
    argv: list = field(default_factory=list)


def launch_argv(action: agents.Action, directory: Path, pane: int, broker: str) -> list[str]:
    args = action.args
    place = args.get("place", "tab")
    title = f"{args['agent']} · {directory.name}"
    argv = ["agent-control", "new-tab" if place == "tab" else "split", str(pane),
            "--expect-broker", broker, "--agent", args["agent"], "--cwd", str(directory),
            "--title", title, "--trust-folder", "--coding-yolo"]
    if place != "tab":
        argv += ["--direction", place]
    for key in ("model", "resume"):
        if args.get(key):
            argv += [f"--{key}", args[key]]
    if args.get("prompt"):
        argv += [f"--prompt={args['prompt']}"]
    return argv


def _launch_subagent(entry: dict, *, cwd: str | None, dry_run: bool, check) -> None:
    """Launch a single fresh session. Never paste a brief into an existing pane."""
    args = entry["args"]
    directory = resolve_dir(args["dir"], cwd=cwd)
    provider = args["agent"]
    session = args.get("session")
    check(("subagent", provider, session, str(directory)))
    if not session:
        suffix = "<auto>" if dry_run else uuid.uuid4().hex[:12]
        session = f"{provider}-{suffix}"
    argv = ["tb-agent", session, provider, "--new", "-C", str(directory), "--timeout", "120"]
    entry.update(session=session, directory=str(directory))
    prompt = args.get("prompt")
    if prompt is not None:
        argv += ["--prompt", "-"]
    extra = []
    if args.get("model"):
        extra += ["--model", args["model"]]
    effort = args.get("effort")
    if effort:
        if provider == "codex":
            extra += ["-c", "model_reasoning_effort=" + json.dumps(effort)]
        else:
            extra += ["--effort" if provider == "claude" else "--reasoning-effort", effort]
    if extra:
        argv += ["--", *extra]
    if dry_run:
        entry.update(outcome="would", argv=argv)
        return
    # stdout on failure can include terminal text. Only report checked fields.
    try:
        result = subprocess.run(argv, input=prompt or "", capture_output=True,
                                encoding="utf-8", timeout=165)
    except FileNotFoundError as error:
        raise AgentsError("tb-agent is missing. Install plebian-os-tools.") from error
    except (OSError, subprocess.TimeoutExpired, UnicodeError) as error:
        raise AgentsError(f"tb-agent did not confirm launch. Check session {session}.") from error
    failures = {3: "login_required", 4: "needs_attention", 5: "timeout", 6: "conflict"}
    if result.returncode:
        state = failures.get(result.returncode, "error")
        entry["state"] = state
        raise AgentsError(f"tb-agent reported {state} for session {session}")
    try:
        data = json.loads(result.stdout)
    except ValueError:
        data = None
    expected = "prompt_sent" if prompt else "ready"
    if not (isinstance(data, dict) and data.get("ok") is True and data.get("state") == expected
            and data.get("created") is True and data.get("launched") is True
            and data.get("agent") == provider and data.get("session") == session
            and data.get("cwd") == str(directory) and data.get("permissions_bypassed") is True
            and data.get("prompt_sent") is bool(prompt)
            and data.get("ready") is (not prompt) and data.get("idle") is (not prompt)
            and type(data.get("pid")) is int and data["pid"] > 0
            and isinstance(data.get("pane"), str)
            and re.fullmatch(re.escape(session) + r":[0-9]+\.[0-9]+", data["pane"])):
        raise AgentsError(f"unverified tb-agent result. Check session {session} before retrying.")
    entry.update(outcome="done", state=expected, tmux_pane=data["pane"], pid=data["pid"],
                 permissions_bypassed=True)


def summary(entry: dict) -> str:
    args = entry.get("args", {})
    if entry["kind"] == "subagent":
        session = entry.get("session", args.get("session", "automatic"))
        directory = entry.get("directory", args.get("dir"))
        words = f"start {args['agent']} with tb-agent in new tmux session {session} in {directory}"
        for key in ("model", "effort", "prompt"):
            if key in args:
                words += f", {key} {args[key]}"
        return words + " (bypasses approval prompts and accepts workspace trust)"
    if entry["kind"] == "agent":
        words = f"start {args.get('agent')} in {args.get('dir')}"
        if args.get("resume"):
            words = f"resume {args.get('agent')} session {args['resume']} in {args.get('dir')}"
        if args.get("place", "tab") != "tab":
            words += f", split {args['place']}"
        if args.get("prompt"):
            words += f", with the task \"{args['prompt']}\""
        return words
    if entry["kind"] == "wait":
        return f"wait until {args.get('session')} is {args.get('for')}"
    if "pane" in args:
        from commands_contract import pane_words
        return f'tell {pane_words(args)}: "{args["text"]}"'
    return (f"{'when it is idle, ' if args.get('wait') else ''}tell {args.get('session')}: "
            f"\"{args.get('text')}\"")


def perform(actions: list, *, cwd: str | None = None, dry_run: bool = False,
            review=None) -> list[dict]:
    """Run admitted actions in order. Bind a human CLI review at resolution."""
    results = []
    launched: dict[str, dict] = {}
    last = None
    caller_cache = None
    # A pane may need a turn edge before a later wait can be trusted. New
    # prompted/resumed panes must first become working. A message queued while
    # already working must cross idle and then working, since panes/v1 exposes
    # no monotonic turn counter.
    transitions: dict[object, str] = {}

    def get_caller():
        nonlocal caller_cache
        if caller_cache is None:
            caller_cache = caller_info()
        return caller_cache

    def observe_transition(pane_id, timeout: float) -> None:
        transition = transitions.pop(pane_id, None)
        if transition == "idle-working":
            _run(["panes", "wait", str(pane_id), "--for", "idle", "--json",
                  "--timeout", str(timeout)], timeout=timeout + 30)
        if transition in ("working", "idle-working"):
            _run(["panes", "wait", str(pane_id), "--for", "working", "--json",
                  "--timeout", "30"], timeout=60)

    def check(identity):
        if review is not None and not review.matches(dry_run, len(results) - 1, identity):
            raise AgentsError("the reviewed session or launch target changed. Review the request again")

    for action in actions:
        entry = {"kind": action.kind, "args": dict(action.args)}
        results.append(entry)
        try:
            if action.kind == "subagent":
                _launch_subagent(entry, cwd=cwd, dry_run=dry_run, check=check)
                continue
            if action.kind == "agent":
                prompt = action.args.get("prompt")
                if prompt is not None and (not isinstance(prompt, str)
                                           or len(prompt.encode("utf-8")) > 1024):
                    raise AgentsError(agents.payload_limit("launch prompt"))
                directory = resolve_dir(action.args["dir"], cwd=cwd)
                pane, broker, _caller_cwd = get_caller()
                argv = launch_argv(action, directory, pane, broker)
                check(tuple(argv))
                if dry_run:
                    entry.update(outcome="would", argv=argv)
                    last = {"pane_id": f"<new pane {len(launched) + 1}>",
                            "agent": action.args["agent"], "broker": "<new-pane-broker>"}
                    launched[f"{action.args['agent']}@{action.args['dir']}"] = last
                    continue
                result = _listing_result(argv, timeout=60)
                pane_result = result.get("pane")
                if not isinstance(pane_result, dict) or pane_result.get("pane_id") is None:
                    raise AgentsError("kilix agent-control returned no launched pane")
                last = {"pane_id": pane_result["pane_id"], "agent": action.args["agent"]}
                launched[f"{action.args['agent']}@{action.args['dir']}"] = last
                if action.args.get("resume") or prompt:
                    transitions[last["pane_id"]] = "working"
                entry.update(outcome="done", pane=last["pane_id"],
                             folder_trust=result.get("folder_trust"))
                continue
            target = None if "pane" in action.args else action.args["session"]
            if "pane" in action.args:
                target_info = find_pane(action.args["pane"], agent=action.args.get("agent"),
                                        broker=action.args.get("broker"), label=action.args.get("label"),
                                        caller_pane=get_caller()[0])
                pane_id = target_info["pane_id"]
                coding = target_info["coding_session"]
                target_agent = PROVIDER_AGENT[coding["provider"]]
                _check_delivery(target_agent, target_info.get("activity"))
            elif target == "it":
                if last is None:
                    raise AgentsError("'it' names no session launched by this request")
                target_info = last
                pane_id = last["pane_id"]
                target_agent = last["agent"]
            else:
                agent, _, said = target.partition("@")
                caller_pane = get_caller()[0]
                target_info = find_session(agent, resolve_dir(said, cwd=cwd),
                                           caller_pane=caller_pane)
                pane_id = target_info["pane_id"]
                target_agent = agent
            if target_info.get("activity") == "agent":
                raise AgentsError(_unreadable(target_agent))
            if review is not None:
                if target == "it":
                    check((action.kind, target))  # follows the launch in this batch
                else:
                    coding = target_info["coding_session"]
                    check((action.kind, get_caller()[:2], pane_id, _broker_id(target_info),
                           target_agent, coding.get("session_id"), coding.get("cwd") or target_info.get("cwd")))
            if action.kind == "wait":
                wait_timeout = action.args.get("timeout") or 3600
                argv = ["panes", "wait", str(pane_id), "--for", action.args["for"], "--json",
                        "--timeout", str(wait_timeout)]
                if dry_run:
                    entry.update(outcome="would", argv=argv)
                    continue
                observe_transition(pane_id, wait_timeout)
                _run(argv, timeout=wait_timeout + 30)
                entry.update(outcome="done", pane=pane_id)
                continue
            # tell
            waited = bool(action.args.get("wait"))
            wait_timeout = action.args.get("timeout") or 3600
            if waited and not dry_run:
                observe_transition(pane_id, wait_timeout)
                _run(["panes", "wait", str(pane_id), "--for", "idle", "--json", "--timeout",
                      str(wait_timeout)], timeout=wait_timeout + 30)
            if dry_run and isinstance(pane_id, str) and pane_id.startswith("<new pane"):
                pane = target_info
                activity = "idle" if waited else "working"
            elif dry_run and waited:
                pane = target_info
                activity = "idle"
            elif target != "it":
                # A second listing must prove this is still the same live
                # session, including the broker even if it wasn't named.
                pane = target_info if dry_run else find_pane(
                    str(pane_id), agent=target_agent, broker=_broker_id(target_info),
                    label=action.args.get("label"), caller_pane=get_caller()[0])
                coding = target_info["coding_session"]
                current = pane["coding_session"]
                if (current.get("session_id") != coding.get("session_id")
                        or (current.get("cwd") or pane["cwd"]) != (coding.get("cwd") or target_info["cwd"])):
                    raise AgentsError("the target session or directory changed; the message is held")
                activity = pane.get("activity")
            else:
                snapshot = _listing(["panes", "list", "--json"])
                pane = next((p for p in snapshot.get("panes", [])
                             if isinstance(p, dict) and p.get("pane_id") == pane_id), None)
                if pane is None:
                    raise AgentsError(f"pane {pane_id} is gone")
                activity = pane.get("activity")
                coding = pane.get("coding_session")
                if not isinstance(coding, dict):
                    raise AgentsError("the target is not a live coding-agent pane")
                observed_agent = PROVIDER_AGENT.get(str(coding.get("provider") or ""), "")
                if observed_agent and observed_agent != target_agent:
                    raise AgentsError("the target coding agent changed; the message is held")
            _check_delivery(target_agent, activity)
            broker = _broker_id(pane)
            argv = ["agent-control", "send", str(pane_id), "--expect-broker", broker,
                    "--text", action.args["text"], "--submit"]
            if dry_run:
                entry.update(outcome="would", argv=argv)
                continue
            _run(argv)
            if activity == "idle":
                try:
                    _run(["panes", "wait", str(pane_id), "--for", "working", "--json",
                          "--timeout", "30"], timeout=60)
                except AgentsError as error:
                    # The text is already in that session. Never report it as
                    # a failure that a caller would answer by sending again.
                    entry.update(outcome="uncertain", delivery="submitted", pane=pane_id,
                                 reason="delivery not confirmed: the message was submitted, but pane "
                                        f"{pane_id} was not seen starting on it ({error}). "
                                        "Do not send it again. Check that pane first")
                    break
                delivery = "delivered"
            else:
                transitions[pane_id] = "idle-working"
                delivery = "queued"
            entry.update(outcome="done", delivery=delivery, pane=pane_id)
        except (AgentsError, KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
            reason = str(error)
            sent = [e for e in results[:-1] if e["kind"] == "tell" and e.get("outcome") == "done"]
            if sent:
                # A failed wait after a message doesn't undo it: say so, so
                # nobody sends it again (review R14 round 5, KN-R14-64).
                reason += "; the earlier message was sent" if len(sent) == 1 else \
                    f"; the {len(sent)} earlier messages were sent"
            entry.update(outcome="failed", reason=reason)
            break
    return results


def _listing_result(argv: list[str], *, timeout: float) -> dict:
    try:
        result = json.loads(_run(argv, timeout=timeout))
    except (TypeError, ValueError, json.JSONDecodeError) as error:
        raise AgentsError(f"kilix {argv[0]} returned invalid JSON: {error}") from error
    if not isinstance(result, dict):
        raise AgentsError(f"kilix {argv[0]} returned an invalid result")
    return result
