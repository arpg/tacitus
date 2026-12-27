"""What a test file sees does not depend on the files collected before it:
each has its own copies of the repository's modules, its own EA tree and its
own owner-private dir (tests/conftest.py, pytest_collectstart and
_file_ea_dir), so two files give the same result in either order in one
pytest process, whatever words, paths or stand-ins one of them leaves. The
run's own modules in tests/ (conftest's _SHARED) are the one exception: they
hold the state of the whole run, so what a file sets on one stays, and only
a stand-in under such a name goes."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]

PAIRS = [
    ("tests/test_mail_tagger.py", "tests/test_mail_privacy.py"),
    ("tests/test_profile_line.py", "tests/test_mail_tuning.py"),
    ("tests/test_draft_gate.py", "tests/test_remote_briefing.py"),
    ("tests/test_snooze_wake.py", "tests/test_teams_graph.py"),
    ("tests/test_remote_llm.py", "tests/test_remote_llm_reload.py"),
    ("tests/test_ledger_patch.py", "tests/test_closure_scorecard.py"),
]


@pytest.mark.parametrize("a,b", PAIRS)
@pytest.mark.parametrize("flip", [False, True])
def test_two_files_pass_in_either_order(a, b, flip):
    first, second = (b, a) if flip else (a, b)
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider",
                        first, second], cwd=REPO, capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-500:]


FIRST = """import os, sys, types
os.environ["EA_MADE_UP"] = "first"
import closure, draft_events, retry_policy
from preprocessor import closure as packaged
closure.LEFT = packaged.LEFT = draft_events.LEFT = "by the first file"
def test_first():
    assert os.environ["EA_MADE_UP"] == "first"
    assert closure.LEFT
    for name in ("EA_DIR", "EA_PRIVATE_DIR"):
        with open(os.path.join(os.environ[name], "left.json"), "w") as f:
            f.write("{}")
    draft_events.JOURNAL.parent.mkdir(parents=True, exist_ok=True)
    draft_events.JOURNAL.write_text("{}")
    sys.modules["retry_policy"] = types.SimpleNamespace()
    sys.modules["preprocessor.retry_policy"] = types.SimpleNamespace()
    for name in ("owner_trust", "preprocessor.calendar_people", "calendar_people", "_tmp_retention"):
        sys.modules[name] = types.SimpleNamespace()
"""
SECOND = """import os
import closure, retry_policy
from preprocessor import closure as of_package
def test_second():
    import retry_policy as now
    assert not hasattr(closure, "LEFT") and not hasattr(of_package, "LEFT")
    assert "EA_MADE_UP" not in os.environ
    for name in ("EA_DIR", "EA_PRIVATE_DIR"):
        assert os.path.isdir(os.environ[name]) and not os.path.exists(os.path.join(os.environ[name], "left.json"))
    assert now is retry_policy and hasattr(now, "CircuitBreaker")
    from preprocessor import retry_policy as packaged
    assert hasattr(packaged, "CircuitBreaker")
def test_the_modules_conftest_guards():
    # conftest loads these for each file, before the file does
    import _tmp_retention, calendar_people, draft_events, owner_trust
    from preprocessor import calendar_people as packaged
    assert not hasattr(draft_events, "LEFT") and hasattr(owner_trust, "private_dir")
    assert not draft_events.JOURNAL.exists()
    assert packaged is calendar_people and hasattr(_tmp_retention, "prune")
    assert calendar_people.SOURCE.read(0, 1) == ([], ["test-calendar"], [])  # no test reads a real calendar
"""


def test_a_file_never_meets_what_another_left_on_a_module(tmp_path):
    """Two made-up files: what the first sets on a module and in the
    environment as it is imported, the stand-ins it leaves in sys.modules
    and the files its test writes in the EA tree and the owner-private dir
    are gone in the second."""
    (tmp_path / "test_a_first.py").write_text(FIRST)
    (tmp_path / "test_b_second.py").write_text(SECOND)
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "conftest",
                        f"--rootdir={tmp_path}", str(tmp_path)], cwd=tmp_path, capture_output=True, text=True,
                       timeout=600, env={**os.environ, "PYTHONPATH": f"{REPO / 'tests'}:{REPO / 'preprocessor'}"})
    assert r.returncode == 0 and "3 passed" in r.stdout, r.stdout[-2000:] + r.stderr[-500:]


@pytest.mark.parametrize("name", ["test_sky_follow.py", "test_case_request_rows.py"])
def test_a_fixture_of_a_sibling_file_patches_the_module_under_test(name):
    """These borrow a fixture from another test file. Run as a script, as the
    wall runs them, they have imported it before conftest loads; the fixture
    and the test still share one copy of each module."""
    r = subprocess.run([sys.executable, f"tests/{name}"], cwd=REPO, capture_output=True, text=True, timeout=600)
    assert r.returncode == 0 and " passed" in r.stdout, r.stdout[-2000:] + r.stderr[-500:]
