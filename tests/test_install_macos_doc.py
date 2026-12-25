"""docs/install-macos.md, the Mac path step by step, takes its steps of
yours from scripts/install/owner_steps.py: the same titles in the same
order, each with its command, and the count it states is the source's."""
from __future__ import annotations

import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts" / "install"))
import owner_steps as O  # noqa: E402

DOC = (REPO / "docs" / "install-macos.md").read_text()
WORDS = {"five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9}


def test_the_steps_of_yours_are_the_sources_in_order_with_their_commands():
    steps = O.owner_steps("assistant", "macos")
    yours = re.findall(r"^\s*\d+\. \*\*(.+?)\*\* \(yours\)", DOC, re.M)
    assert yours == [s["title"] for s in steps]
    flat = " ".join(DOC.split())
    for s in steps:
        for cmd in s["commands"] + list(s.get("check") or []):
            assert cmd in flat, (s["title"], cmd)


def test_the_count_is_the_sources():
    m = re.search(r"(\w+) of these steps are yours", DOC)
    assert m and WORDS[m.group(1).lower()] == len(O.owner_steps("assistant", "macos"))
    assert "scripts/install/owner_steps.py list --mode assistant --platform macos" in " ".join(DOC.split())


def test_install_md_points_to_it():
    assert "(install-macos.md)" in (REPO / "docs" / "INSTALL.md").read_text()


def test_pip_runs_quiet_about_scripts_and_the_doc_says_where_packages_go():
    root = Path(__file__).resolve().parent.parent
    assert "--no-warn-script-location" in (root / "install.sh").read_text()
    assert "--no-warn-script-location" in (root / "scripts/install/setup.sh").read_text()
    setup = (root / "docs/SETUP.md").read_text()
    assert "the setup on a Mac makes no venv" in setup
    assert "venv is 3.14" not in setup
