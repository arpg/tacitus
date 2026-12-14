"""Nothing collides around an item's thread of each kind (tests/test_webui_no_overlap_items.py)
with the keyboard up at the sizes of the grid that have one. Made-up data only.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import webui_layout as L  # noqa: E402
from test_webui_no_overlap_items import check_items  # noqa: E402
from webui_browser import app, browser, stub_factory  # noqa: E402,F401  (the fixtures)


@pytest.mark.parametrize("size", L.AREAS["keyboard"], ids=L.size_id)
def test_an_items_thread_of_each_kind_collides_with_nothing(app, size):
    check_items(app, size)
