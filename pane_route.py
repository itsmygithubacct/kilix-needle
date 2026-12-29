"""Follow the pane this process runs in to a terminal that replaced its own.

An agent's connector outlives a Kilix restart with the agent. It then holds the
exited terminal's socket and, worse, its own old pane number, which the new
terminal may have given to another pane. kilix-tui-utils owns the refresh, and
replaces both together; see its frontend_route.py. Call refresh() before
reading a new list of panes or opening a tab, and never before a command that
names a pane from an earlier list. A request can name one too: every place that
takes a pane number from a request asks stated() first, or renumbered() after a
snapshot, and does not use the number while there is a reason.
"""
from __future__ import annotations

import functools
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

PACKAGED = Path("/usr/share/kilix-tui-utils/src/kilix_tui/frontend_route.py")
VENDORED = (Path(__file__).resolve().parent / "third_party" / "kilix-tui-utils"
            / "src" / "kilix_tui" / "frontend_route.py")


@functools.cache
def _toolkit():
    """The installed package's module, then the checkout's; None with neither."""
    path = next((p for p in (PACKAGED, VENDORED) if p.is_file()), None)
    if path is None:
        return None
    spec = importlib.util.spec_from_file_location("_kilix_needle_frontend_route", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def refresh() -> None:
    if (toolkit := _toolkit()) is not None:
        toolkit.refresh()


def listed() -> None:
    """The caller has just been given the numbers of all panes."""
    if (toolkit := _toolkit()) is not None:
        toolkit.numbers_shown()


def renumbered() -> str:
    """Why a pane number in a request may be an old one, or ""."""
    toolkit = _toolkit()
    return "" if toolkit is None else toolkit.number_refused()


def stated() -> str:
    """renumbered(), for a request that has not read the panes yet."""
    refresh()
    return renumbered()


def unseen() -> dict:
    """The environment for a pane list that the caller does not get to see."""
    return {**os.environ, "KILIX_PANES_UNSEEN": "1"}


def listing() -> dict:
    """The environment to list panes in when only the terminal is known, or {}.

    A shared Codex server runs this process for a pane that nobody can name.
    Kilix then gives the terminal that holds every open Codex pane and leaves
    the pane number out, so nothing in the list is "this pane". For a list the
    caller sees, never for a step that changes something.
    """
    toolkit = _toolkit()
    if toolkit is None or not toolkit.refused() or (helper := toolkit._helper()) is None:
        return {}
    try:
        done = subprocess.run([sys.executable, "-I", "-B", str(helper), "--listing"],
                              stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    values = dict(line.split("=", 1) for line in done.stdout.splitlines() if "=" in line)
    names = [name for name in toolkit.ROUTE if name != "KITTY_WINDOW_ID"]
    if done.returncode or set(values) != set(names) or not all(values.values()):
        return {}
    environment = {**os.environ, **values}
    for name in ("KITTY_WINDOW_ID", "KITTY_PTY_BROKER_SESSION", "KILIX_RC_PASSWORD"):
        environment.pop(name, None)
    return environment


def refused() -> str:
    """Why the terminal could not be followed, or ""."""
    toolkit = _toolkit()
    return toolkit.refused() if toolkit is not None else ""
