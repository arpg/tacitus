"""Old test sandboxes leave /tmp; recent ones, other users' and other
programs' directories stay (tests/_tmp_retention.py)."""
import os
import time
from pathlib import Path

import pytest

import _tmp_retention as tr

needs_modes = pytest.mark.skipif(os.geteuid() == 0, reason="root removes a read-only folder anyway")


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


def _tests_with_a_sandbox(tmp_path) -> Path:
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_x.py").write_text('SANDBOX = tempfile.mkdtemp(prefix="ea-test-tripwire-")\n')
    return tests


def _read_only_trees(root: Path) -> None:
    """A sealed folder with a file in it, and one that holds only folders."""
    (root / "sealed").mkdir(parents=True)
    (root / "sealed" / "rows.jsonl").write_text("{}\n")
    (root / "home" / "config" / "empty").mkdir(parents=True)
    for d, mode in (("sealed", 0o500), ("home/config/empty", 0o000), ("home/config", 0o500), ("home", 0o555)):
        (root / d).chmod(mode)


def _aged(d: Path, now: float) -> None:
    os.utime(d, (now - 30 * 3600, now - 30 * 3600))


@needs_modes
def test_a_sandbox_with_read_only_folders_goes_and_a_link_out_of_it_changes_nothing(tmp_path, monkeypatch):
    monkeypatch.delenv("WALL_CLOCK_SHIFT", raising=False)
    tests, tmp, now = _tests_with_a_sandbox(tmp_path), tmp_path / "tmp", time.time()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "kept.txt").write_text("kept")
    outside.chmod(0o500)
    old = tmp / "ea-test-tripwire-old"
    _read_only_trees(old)
    (old / "link").symlink_to(outside)
    (old / "sealed").chmod(0o700)
    (old / "sealed" / "link").symlink_to(outside)
    (old / "sealed").chmod(0o500)
    _aged(old, now)
    try:
        assert tr.prune(24, tmp=str(tmp), now=now, tests=tests) == 1
        assert not old.exists()
        assert outside.stat().st_mode & 0o777 == 0o500 and (outside / "kept.txt").read_text() == "kept"
    finally:
        outside.chmod(0o700)


@needs_modes
def test_a_folder_opened_for_its_removal_is_closed_to_others(tmp_path, monkeypatch):
    shut = tmp_path / "shut"
    shut.mkdir()
    shut.chmod(0o577)
    monkeypatch.setattr(tr.shutil, "rmtree", lambda p, **kw: None)
    assert not tr.remove(shut)
    assert shut.stat().st_mode & 0o777 == 0o700


def test_the_sweep_counts_only_what_is_gone(tmp_path, monkeypatch):
    monkeypatch.delenv("WALL_CLOCK_SHIFT", raising=False)
    tests, tmp, now = _tests_with_a_sandbox(tmp_path), tmp_path / "tmp", time.time()
    for name in ("one", "two"):
        (tmp / f"ea-test-tripwire-{name}").mkdir(parents=True)
        _aged(tmp / f"ea-test-tripwire-{name}", now)
    real = tr.shutil.rmtree
    monkeypatch.setattr(tr.shutil, "rmtree",
                        lambda p, **kw: None if str(p).endswith("one") else real(p, **kw))
    assert tr.prune(24, tmp=str(tmp), now=now, tests=tests) == 1
    assert [d.name for d in tmp.iterdir()] == ["ea-test-tripwire-one"]


@needs_modes
def test_what_pytest_could_not_remove_goes_too(tmp_path, monkeypatch):
    """pytest renames an old tmp_path root to garbage-<id> and leaves it for
    good at a read-only folder that holds only folders."""
    monkeypatch.delenv("WALL_CLOCK_SHIFT", raising=False)
    tests, tmp, now = _tests_with_a_sandbox(tmp_path), tmp_path / "tmp", time.time()
    root, elsewhere = tmp / "pytest-of-made-up", tmp_path / "elsewhere"
    for d in ("garbage-old", "garbage-young", "pytest-7"):
        _read_only_trees(root / d)
    _read_only_trees(elsewhere / "garbage-old")
    (tmp / "pytest-of-link").symlink_to(elsewhere)
    (tmp / "garbage-old").mkdir()
    for d in (root / "garbage-old", root / "pytest-7", elsewhere / "garbage-old", tmp / "garbage-old"):
        _aged(d, now)
    try:
        assert tr.prune(24, tmp=str(tmp), now=now, tests=tests) == 1
        assert sorted(d.name for d in root.iterdir()) == ["garbage-young", "pytest-7"]
        assert (elsewhere / "garbage-old" / "home").stat().st_mode & 0o777 == 0o555
        assert (tmp / "garbage-old").exists()
    finally:
        for d in (root / "garbage-young", root / "pytest-7", elsewhere / "garbage-old"):
            tr.remove(d)
