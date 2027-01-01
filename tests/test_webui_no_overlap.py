"""Nothing on the web app's screen collides, as a class (tests/webui_layout.py,
RULES): at every size of the grid (a computer's windows, the phones'
screens, the keyboard up) and in every state a person reaches (Home,
Everything's list and Recent narrowed, a project's thread opened from
Everything, a project picked, its threads and one open, each popover, menu and dialog
open, a long title, a long project name, thirty projects, a long reply
scrolled halfway, a card that waits on its thread's row), no two
controls share pixels, no control is cut where it cannot scroll into view,
nothing scrolls through a header, each popover has an edge and keeps its
parts apart, and the top row's control is whole, with the row it names marked
in the Projects menu. Made-up data only.

The grid runs by area, a file each (webui_layout.AREAS), so no file nears
the wall's soft limit: this file holds a computer's windows at full height
and the dark scheme; tests/test_webui_no_overlap_short.py the short
windows, _phones.py the phones' screens and _keyboard.py the keyboard up.
The browser fixtures and the helpers more than one file uses are in
tests/webui_browser.py; the rules, the grid and the states in
tests/webui_layout.py.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import webui_layout as L  # noqa: E402
from webui_browser import app, browser, stub_factory  # noqa: E402,F401  (the fixtures)


def test_the_areas_hold_every_size_of_the_grid_once():
    """Each size of the grid is in one area, so one file checks it."""
    areas = [s for sizes in L.AREAS.values() for s in sizes]
    assert sorted(areas) == sorted(L.SIZES) and len(set(areas)) == len(areas)


@pytest.mark.parametrize("size", L.AREAS["windows"], ids=L.size_id)
def test_nothing_collides_in_any_state(app, size):
    """At this size, every state the app reaches keeps RULES: a list of
    every break, by state, when any."""
    found, errors = L.every_state(app, size)
    assert not found, f"{len(found)} breaks at {L.size_id(size)}:\n  " + "\n  ".join(found)
    assert not errors, errors


@pytest.mark.parametrize("scheme", ["dark"])
def test_nothing_collides_in_the_dark(app, scheme):
    """The owner's computer window in dark mode: the edges and the picked
    colour hold there too (their contrast is the dark scheme's)."""
    size = (1187, 857, 0)
    page, stub, errors = L.open_app(app, size, scheme=scheme)
    found = []
    for name, step in [(n, s) for n, s in L.states(page, stub, size)
                       if n in ("home", "conversation", "project tag", "the project explorer", "long reply halfway")]:
        L.reset(page)
        step()
        found += [f"[{name}] {v}" for v in L.violations(page)]
    assert not found, "\n  ".join(found)
    assert not errors, errors
