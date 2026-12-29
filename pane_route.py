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


def refused() -> str:
    """Why the terminal could not be followed, or ""."""
    toolkit = _toolkit()
    return toolkit.refused() if toolkit is not None else ""
