"""For a test file written about an academic install: give the EA tree the
academic role vocabulary (packs/academic/role-vocabulary.json) and the
academic pack as its choice (pack-choice.json) before the preprocessor
modules are imported, since they read both once on import.

    import academic_vocabulary
    academic_vocabulary.use()          # the EA_DIR this file runs with
    import mail_tagger                 # now with the academic words
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
EXAMPLE = REPO / "packs" / "academic" / "role-vocabulary.json"


def use(ea_dir=None) -> Path:
    """Copy the academic role vocabulary to <ea_dir>/config/role-vocabulary.json
    and record the academic pack in <ea_dir>/config/pack-choice.json (ea_dir:
    else EA_DIR; with neither, a new temporary tree that becomes EA_DIR) and
    return the vocabulary's path."""
    if not ea_dir and not os.environ.get("EA_DIR"):
        os.environ["EA_DIR"] = tempfile.mkdtemp(prefix="ea-test-academic-")
    base = Path(ea_dir or os.environ["EA_DIR"])
    dest = base / "config" / "role-vocabulary.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(EXAMPLE, dest)
    (base / "config" / "pack-choice.json").write_text(json.dumps({"pack": "academic"}) + "\n")
    return dest
