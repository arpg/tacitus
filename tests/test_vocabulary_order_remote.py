"""The files about the on-premises model pass in either order in one pytest
process (tests/test_vocabulary_order.py says why)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import file_order  # noqa: E402

PAIRS = [
    ("tests/test_draft_gate.py", "tests/test_remote_briefing.py"),
    ("tests/test_remote_llm.py", "tests/test_remote_llm_reload.py"),
]


@pytest.mark.parametrize("a,b", PAIRS)
@pytest.mark.parametrize("flip", [False, True])
def test_two_files_pass_in_either_order(a, b, flip):
    file_order.passes(a, b, flip)
