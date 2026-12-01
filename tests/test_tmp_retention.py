"""Old test sandboxes leave /tmp; recent ones, other users' and other
programs' directories stay (tests/_tmp_retention.py)."""
import os
import time
from pathlib import Path

import _tmp_retention as tr


def test_prune_takes_only_old_sandboxes_of_known_prefixes(tmp_path, monkeypatch):
    monkeypatch.delenv("WALL_CLOCK_SHIFT", raising=False)   # its own sandboxes, on any clock
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_x.py").write_text('SANDBOX = tempfile.mkdtemp(prefix="ea-test-tripwire-")\n'
                                     'D = tempfile.mkdtemp(prefix="ab")\n')
    assert tr.prefixes(tests) == {"ea-test-tripwire-"}
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    now = time.time()
    old, new, other = tmp / "ea-test-tripwire-old", tmp / "ea-test-tripwire-new", tmp / "editor-old"
    for d in (old, new, other):
        (d / "case-1").mkdir(parents=True)
    (tmp / "ea-test-tripwire-file").write_text("not a dir")
    for d in (old, other, tmp / "ea-test-tripwire-file"):
        os.utime(d, (now - 30 * 3600, now - 30 * 3600))
    assert tr.prune(24, tmp=str(tmp), now=now, tests=tests) == 1
    assert not old.exists() and new.exists() and other.exists()
    assert (tmp / "ea-test-tripwire-file").exists()


def test_under_a_moved_clock_nothing_is_pruned(tmp_path, monkeypatch):
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_x.py").write_text('SANDBOX = tempfile.mkdtemp(prefix="ea-test-tripwire-")\n')
    tmp = tmp_path / "tmp"
    old = tmp / "ea-test-tripwire-old"
    old.mkdir(parents=True)
    then = time.time() - 30 * 3600
    os.utime(old, (then, then))
    monkeypatch.setenv("WALL_CLOCK_SHIFT", "7d")
    assert tr.prune(24, tmp=str(tmp), tests=tests) == 0 and old.exists()
    monkeypatch.delenv("WALL_CLOCK_SHIFT")
    assert tr.prune(24, tmp=str(tmp), tests=tests) == 1 and not old.exists()


def test_the_real_tests_name_the_tripwire_sandbox():
    assert "ea-test-tripwire-" in tr.prefixes()


def test_a_sandbox_in_use_survives_any_clock_and_a_dead_ones_goes(tmp_path, monkeypatch):
    """A sandbox whose maker lives stays, even under a clock 400 days on;
    one whose maker is gone, or that names a reused pid with another
    start, goes; an unmarked one goes by age alone, as before."""
    import json
    import subprocess
    import sys
    monkeypatch.delenv("WALL_CLOCK_SHIFT", raising=False)
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_x.py").write_text('SANDBOX = tempfile.mkdtemp(prefix="ea-test-tripwire-")\n')
    tmp = tmp_path / "tmp"
    live, dead, reused, bare, young = (tmp / f"ea-test-tripwire-{n}" for n in
                                       ("live", "dead", "reused", "bare", "young"))
    for d in (live, dead, reused, bare, young):
        d.mkdir(parents=True)
    tr.mark_in_use(live)
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    (dead / tr.LOCK).write_text(json.dumps({"pid": gone.pid, "start": "1"}))
    (reused / tr.LOCK).write_text(json.dumps({"pid": os.getpid(), "start": "not-its-start"}))
    later = time.time() + 400 * 86400
    then = time.time() - 30 * 3600
    for d in (live, dead, reused, bare):
        os.utime(d, (then, then))
    assert tr.in_use(live) and not tr.in_use(dead) and not tr.in_use(reused) and not tr.in_use(bare)
    assert tr.prune(24, tmp=str(tmp), now=later, tests=tests) == 4
    assert sorted(p.name for p in tmp.iterdir()) == ["ea-test-tripwire-live"]
    young.mkdir()
    assert tr.prune(24, tmp=str(tmp), tests=tests) == 0 and young.exists()
