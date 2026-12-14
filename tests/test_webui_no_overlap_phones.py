"""Nothing collides in any state on the phones' screens (webui_layout.PHONES,
the owner's foldable among them): the layout rules of
tests/webui_layout.py, as tests/test_webui_no_overlap.py checks them at
the other sizes of the grid (webui_layout.AREAS). Made-up data only.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import webui_layout as L  # noqa: E402
from webui_browser import app, browser, stub_factory  # noqa: E402,F401  (the fixtures)


@pytest.mark.parametrize("size", L.AREAS["phones"], ids=L.size_id)
def test_nothing_collides_in_any_state(app, size):
    found, errors = L.every_state(app, size)
    assert not found, f"{len(found)} breaks at {L.size_id(size)}:\n  " + "\n  ".join(found)
    assert not errors, errors
