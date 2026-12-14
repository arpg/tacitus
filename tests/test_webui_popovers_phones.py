"""Every popover, menu and dialog lets go the way a person expects on the
phones' screens (webui_layout.PHONES, the owner's foldable among them), as
tests/test_webui_popovers.py checks it on a computer's windows: Escape
closes it, a tap on a plain point outside it closes it, and the focus goes
back to the control that opened it. Made-up data only.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import webui_layout as L  # noqa: E402
from test_webui_popovers import every_popover_lets_go  # noqa: E402
from webui_browser import app, browser, stub_factory  # noqa: E402,F401  (the fixtures)


@pytest.mark.parametrize("size", [(w, h, 0) for w, h in L.PHONES], ids=L.size_id)
def test_every_popover_closes_on_a_tap_outside_and_on_escape(app, size):
    every_popover_lets_go(app, size)
