"""The mail tagger's file and the mail records' file pass in either order in
one pytest process (tests/test_vocabulary_order.py says why)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import file_order  # noqa: E402

PAIRS = [
    ("tests/test_mail_tagger.py", "tests/test_mail_privacy.py"),
]


@pytest.mark.parametrize("a,b", PAIRS)
@pytest.mark.parametrize("flip", [False, True])
def test_two_files_pass_in_either_order(a, b, flip):
    file_order.passes(a, b, flip)
