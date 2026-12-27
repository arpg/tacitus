"""One heavy test run at a time per machine (tests/heavy_lock.py), and the
two runners' command lines (--help, an unknown argument, --changed)."""
import contextlib
import io
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))

import heavy_lock  # noqa: E402
import run_wall  # noqa: E402


@pytest.fixture(autouse=True)
def _own_lock(tmp_path, monkeypatch):
    # a wall running this file holds the real lock and says so in the environment
    monkeypatch.delenv(heavy_lock.HELD, raising=False)
    monkeypatch.setenv("HEAVY_LOCK_FILE", str(tmp_path / "heavy.lock"))
    monkeypatch.setenv("HEAVY_LOCK_SLOTS", "1")


def test_a_second_run_fails_at_once_with_no_wait_and_names_the_holder():
    with heavy_lock.hold("the wall"):
        env = {**os.environ}
        env.pop(heavy_lock.HELD, None)
        code = ("import sys; sys.path.insert(0, %r); import heavy_lock\n"
                "try:\n    heavy_lock.hold('stress', wait=False).__enter__()\nexcept heavy_lock.Busy as e:\n"
                "    print('busy', e)\n" % str(TESTS))
        out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=30)
        assert "busy" in out.stdout and "the wall" in out.stdout, out


def test_a_waiting_run_says_so_and_goes_on_when_the_holder_ends(tmp_path):
    env = {**os.environ, "HEAVY_LOCK_FILE": str(tmp_path / "heavy.lock"), "HEAVY_LOCK_SLOTS": "1"}
    env.pop(heavy_lock.HELD, None)
    lock = [sys.executable, str(TESTS / "heavy_lock.py"), "exec"]
    holder = subprocess.Popen(lock + ["--", sys.executable, "-c", "import time; time.sleep(3)"], env=env)
    try:
        time.sleep(1)
        t = time.monotonic()
        waiter = subprocess.run(lock + ["--", sys.executable, "-c", "print('done')"], env=env,
                                capture_output=True, text=True, timeout=60)
        assert waiter.returncode == 0 and "done" in waiter.stdout, waiter
        assert "waiting for a heavy-run slot" in waiter.stderr, waiter.stderr
        assert time.monotonic() - t >= 1
    finally:
        holder.kill()
        holder.wait()


def test_a_run_inside_a_held_lock_takes_nothing(monkeypatch):
    with heavy_lock.hold("outer"):
        assert os.environ.get(heavy_lock.HELD) == "1"
        with heavy_lock.hold("inner", wait=False):  # would raise Busy if it asked again
            pass
    assert heavy_lock.HELD not in os.environ


def test_a_killed_holder_frees_the_lock(tmp_path):
    env = {**os.environ, "HEAVY_LOCK_FILE": str(tmp_path / "heavy.lock"), "HEAVY_LOCK_SLOTS": "1"}
    env.pop(heavy_lock.HELD, None)
    lock = [sys.executable, str(TESTS / "heavy_lock.py"), "exec"]
    holder = subprocess.Popen(lock + ["--", sys.executable, "-c", "import time; time.sleep(60)"], env=env)
    time.sleep(1)
    holder.kill()
    holder.wait()
    with heavy_lock.hold("after", wait=False):
        pass


def _holders(n, **kw):
    stack = contextlib.ExitStack()
    for i in range(n):
        # each `hold` sets HELD for the process; clear it so the next one takes a slot
        stack.enter_context(heavy_lock.hold(f"run {i}", wait=False, **kw))
        os.environ.pop(heavy_lock.HELD, None)
    return stack


def test_n_runs_hold_slots_at_once_and_the_next_waits(monkeypatch):
    monkeypatch.setenv("HEAVY_LOCK_SLOTS", "3")
    with _holders(3):
        with pytest.raises(heavy_lock.Busy) as e:
            heavy_lock.hold("late", wait=False).__enter__()
        assert "run 0" in str(e.value) and "run 2" in str(e.value)
    with _holders(3):
        pass


def test_the_slot_count_comes_from_the_cores_within_one_to_four(monkeypatch):
    monkeypatch.delenv("HEAVY_LOCK_SLOTS")
    for cores, want in ((2, 1), (8, 1), (16, 2), (32, 4), (128, 4), (None, 1)):
        monkeypatch.setattr(os, "cpu_count", lambda c=cores: c)
        assert heavy_lock.slot_count() == want, cores
    monkeypatch.setenv("HEAVY_LOCK_SLOTS", "2")
    assert heavy_lock.slot_count() == 2


def test_a_waiting_run_names_the_holders_and_gives_up_after_max_wait(monkeypatch):
    monkeypatch.setattr(heavy_lock, "POLL_S", 0.05)
    out = io.StringIO()
    with _holders(1):
        with pytest.raises(heavy_lock.Busy) as e:
            heavy_lock.hold("late", max_wait=0.3, out=out).__enter__()
    assert "run 0" in str(e.value) and "after 0 s" in str(e.value)
    assert "waiting for a heavy-run slot: run 0" in out.getvalue()


def test_the_runners_exit_75_with_a_line_when_the_wait_runs_out(tmp_path):
    env = {**os.environ, "HEAVY_LOCK_FILE": str(tmp_path / "h"), "HEAVY_LOCK_SLOTS": "1"}
    env.pop(heavy_lock.HELD, None)
    holder = subprocess.Popen([sys.executable, str(TESTS / "heavy_lock.py"), "exec", "--", sys.executable,
                               "-c", "import time; time.sleep(30)"], env=env)
    try:
        time.sleep(1)
        for cmd in (["run_wall.py", "--browser", "--max-wait", "1"],
                    ["webui_stress.py", "--files", "tests/test_webui_home.py", "--max-wait", "1"]):
            r = subprocess.run([sys.executable, str(TESTS / cmd[0])] + cmd[1:], env=env, capture_output=True,
                               text=True, timeout=120)
            assert r.returncode == 75 and "not run:" in r.stderr, (cmd, r)
    finally:
        holder.kill()
        holder.wait()


def test_the_hook_has_a_reserved_slot_the_test_runs_cannot_take():
    with _holders(1):  # the pool of one is full
        with pytest.raises(heavy_lock.Busy):
            heavy_lock.hold("a test run", wait=False).__enter__()
        with heavy_lock.hold("the hook", wait=False, priority=True):  # takes the reserved slot at once
            os.environ.pop(heavy_lock.HELD, None)
            with pytest.raises(heavy_lock.Busy):  # a second hook wall waits
                heavy_lock.hold("hook 2", wait=False, priority=True).__enter__()
            with pytest.raises(heavy_lock.Busy):  # and a test run still cannot
                heavy_lock.hold("a test run", wait=False).__enter__()
    with _holders(0), heavy_lock.hold("the hook", wait=False, priority=True):
        assert heavy_lock.slot_paths(True)[0].name.endswith(".1")  # reserved slot is tried first


def test_the_non_browser_lane_takes_no_slot(monkeypatch):
    """The choice is a fixed one: reading every file for it is wall_select's own test's work."""
    import wall_select
    sel = wall_select.Selection(["tests/test_heavy_lock.py", "tests/test_webui_home.py"], 10, ["made-up choice"])
    monkeypatch.setattr(wall_select, "choose", lambda argv, root=None: (sel, None))
    seen, ran = [], []
    monkeypatch.setattr(heavy_lock, "hold", lambda *a, **k: seen.append(a[0]) or contextlib.nullcontext())
    monkeypatch.setattr(run_wall, "check_file", lambda p, env: ran.append(p.name) or (True, "ok", ""))
    assert run_wall.main(["--no-browser", "--changed"]) == 0
    assert (seen, ran) == ([], ["test_heavy_lock.py"])
    ran.clear()
    assert run_wall.main(["--browser", "--changed"]) == 0
    assert (seen, ran) == (["the browser lane"], ["test_webui_home.py"])


def test_the_wall_parses_its_command_line_and_rejects_an_unknown_argument():
    p = run_wall.parse_args(["--browser", "--shift", "-1d", "--changed", "--no-wait", "--max-wait=5"])
    assert p["browser"] and p["shift"] == "-1d" and p["changed"] == "origin/main" and p["no_wait"] and p["max_wait"] == 5
    assert run_wall.parse_args(["--changed", "main"])["changed"] == "main"
    assert run_wall.parse_args(["--changed=abc", "--shift=7d"])["shift"] == "7d"
    assert run_wall.parse_args(["--help"])["help"]
    for bad in (["--bogus"], ["--shift"], ["tests/test_x.py"]):
        with pytest.raises(ValueError):
            run_wall.parse_args(bad)


def test_help_and_a_bad_argument_start_no_run(capsys):
    assert run_wall.main(["--help"]) == 0
    assert "--changed" in capsys.readouterr().out
    assert run_wall.main(["--bogus"]) == 2
    out = subprocess.run([sys.executable, str(TESTS / "webui_stress.py"), "--help"], capture_output=True,
                         text=True, timeout=60)
    assert out.returncode == 0 and "--changed" in out.stdout and "--files" in out.stdout
    bad = subprocess.run([sys.executable, str(TESTS / "webui_stress.py"), "--bogus"], capture_output=True,
                         text=True, timeout=60)
    assert bad.returncode == 2 and "unrecognized" in bad.stderr


def test_the_stress_run_with_no_web_effect_stresses_nothing(monkeypatch, capsys):
    import wall_select
    import webui_stress
    sel = wall_select.Selection(["tests/test_ledger.py"], 10, ["left out: 9 of 10 files"])
    monkeypatch.setattr(wall_select, "choose", lambda argv, root=None: (sel, None))
    assert webui_stress.main(["--changed"]) == 0
    assert "nothing to stress" in capsys.readouterr().out
