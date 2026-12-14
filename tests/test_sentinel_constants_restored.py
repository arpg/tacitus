"""A test that assigns sentinel's path constants leaves them as it found
them for the next test (tests/conftest.py)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "preprocessor"))

import sentinel  # noqa: E402

_ORIGINAL = {"STATE_FILE": sentinel.STATE_FILE, "EA_DIR": sentinel.EA_DIR}


def test_a_plain_assignment_points_the_constants_into_a_temp_tree(tmp_path):
    sentinel.STATE_FILE = tmp_path / "state" / "sentinel-state.json"
    sentinel.EA_DIR = tmp_path
    sentinel.AN_EXTRA_CONSTANT = 1
    assert sentinel.STATE_FILE.parent.parent == tmp_path


def test_the_next_test_finds_the_constants_as_imported():
    assert sentinel.STATE_FILE == _ORIGINAL["STATE_FILE"]
    assert sentinel.EA_DIR == _ORIGINAL["EA_DIR"]
    assert not hasattr(sentinel, "AN_EXTRA_CONSTANT")
