"""Two test files in one pytest process, for the files that hold the pairs:
tests/test_vocabulary_order.py says what the order must not change, and the
pairs of mail and of the on-premises model have a file each, so that no one
file takes long."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def passes(a: str, b: str, flip: bool) -> None:
    """`a` then `b`, or with `flip` `b` then `a`, and every test passes."""
    first, second = (b, a) if flip else (a, b)
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider",
                        first, second], cwd=REPO, capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-500:]
