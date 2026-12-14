"""The role vocabulary a test file sees does not depend on the files collected
before it: two files, one that names the academic words and one that names
none, give the same result in either order in one pytest process
(tests/conftest.py, VOCABULARY_READERS)."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]

PAIRS = [
    ("tests/test_mail_tagger.py", "tests/test_mail_privacy.py"),
    ("tests/test_profile_line.py", "tests/test_mail_tuning.py"),
]


@pytest.mark.parametrize("a,b", PAIRS)
@pytest.mark.parametrize("flip", [False, True])
def test_two_files_pass_in_either_order(a, b, flip):
    first, second = (b, a) if flip else (a, b)
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider",
                        first, second], cwd=REPO, capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-500:]


def test_every_import_time_reader_is_listed():
    import re
    import conftest
    pre = REPO / "preprocessor"
    reading = set()
    for f in pre.glob("*.py"):
        if re.search(r"^[A-Za-z_]\w* *= *_vocab\.(load|domains|topics)\(", f.read_text(), re.M):
            reading.add(f.stem)
    assert reading <= set(conftest.VOCABULARY_READERS), reading - set(conftest.VOCABULARY_READERS)
