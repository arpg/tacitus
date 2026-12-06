"""For a test file written about an academic install: give the EA tree the
academic role vocabulary (config/examples/academic/role-vocabulary.json)
before the preprocessor modules are imported, since they read it once on
import.

    import academic_vocabulary
    academic_vocabulary.use()          # the EA_DIR this file runs with
    import mail_tagger                 # now with the academic words
"""
from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
EXAMPLE = REPO / "config" / "examples" / "academic" / "role-vocabulary.json"


def use(ea_dir=None) -> Path:
    """Copy the academic example to <ea_dir>/config/role-vocabulary.json
    (ea_dir: else EA_DIR; with neither, a new temporary tree that becomes
    EA_DIR) and return its path."""
    if not ea_dir and not os.environ.get("EA_DIR"):
        os.environ["EA_DIR"] = tempfile.mkdtemp(prefix="ea-test-academic-")
    base = Path(ea_dir or os.environ["EA_DIR"])
    dest = base / "config" / "role-vocabulary.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(EXAMPLE, dest)
    return dest
