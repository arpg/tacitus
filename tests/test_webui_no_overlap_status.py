"""Nothing collides in the status sheet (docs/webchat.md, Status light,
History), by the layout rules of tests/webui_layout.py: at every size of
the grid, the sheet open on its conditions (Got it, an action, Details),
and its two weeks of history scrolled to the middle with a report's
Details open, no two controls share pixels, nothing is cut where it cannot
scroll into view, the sticky header stays opaque over what scrolls under
it, and the sheet lies inside the screen with an edge. In the dark too.
Made-up data only (webui_layout.status_summary).
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import webui_layout as L  # noqa: E402
from webui_browser import app, browser, stub_factory  # noqa: E402,F401  (the fixtures)


def _states(page, stub):
    def sheet():
        L.go(page, "#/home")
        L.status_sheet(page, stub)

    def deep():
        L.go(page, "#/home")
        L.status_sheet(page, stub, deep=True)
    return [("the status sheet", sheet), ("the history, a report's details open", deep)]


@pytest.mark.parametrize("size", L.SIZES, ids=L.size_id)
def test_nothing_collides_in_the_status_sheet_and_its_history(app, size):
    page, stub, errors = L.open_app(app, size, debug=True)
    found = []
    for name, step in _states(page, stub):
        L.reset(page)
        if size[2]:  # a keyboard size: the sheet has no field, so its short screen with no keyboard
            page.set_viewport_size({"width": size[0], "height": size[1]})
        step()
        found += [f"[{name}] {v}" for v in L.violations(page)]
    assert not found, f"{len(found)} breaks at {L.size_id(size)}:\n  " + "\n  ".join(found)
    assert not errors, errors


def test_nothing_collides_in_the_status_sheet_in_the_dark(app):
    page, stub, errors = L.open_app(app, (1187, 857, 0), scheme="dark", debug=True)
    found = []
    for name, step in _states(page, stub):
        L.reset(page)
        step()
        found += [f"[{name}] {v}" for v in L.violations(page)]
    assert not found, "\n  ".join(found)
    assert not errors, errors
