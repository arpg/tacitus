"""One heavy test run at a time per machine (tests/heavy_lock.py), and the
two runners' command lines (--help, an unknown argument, --changed)."""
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
    env = {**os.environ, "HEAVY_LOCK_FILE": str(tmp_path / "heavy.lock")}
    env.pop(heavy_lock.HELD, None)
    lock = [sys.executable, str(TESTS / "heavy_lock.py"), "exec"]
    holder = subprocess.Popen(lock + ["--", sys.executable, "-c", "import time; time.sleep(3)"], env=env)
    try:
        time.sleep(1)
        t = time.monotonic()
        waiter = subprocess.run(lock + ["--", sys.executable, "-c", "print('done')"], env=env,
                                capture_output=True, text=True, timeout=60)
        assert waiter.returncode == 0 and "done" in waiter.stdout, waiter
        assert "waiting for the heavy-run lock" in waiter.stderr, waiter.stderr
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
    env = {**os.environ, "HEAVY_LOCK_FILE": str(tmp_path / "heavy.lock")}
    env.pop(heavy_lock.HELD, None)
    lock = [sys.executable, str(TESTS / "heavy_lock.py"), "exec"]
    holder = subprocess.Popen(lock + ["--", sys.executable, "-c", "import time; time.sleep(60)"], env=env)
    time.sleep(1)
    holder.kill()
    holder.wait()
    with heavy_lock.hold("after", wait=False):
        pass


def test_the_wall_parses_its_command_line_and_rejects_an_unknown_argument():
    p = run_wall.parse_args(["--browser", "--shift", "-1d", "--changed", "--no-wait"])
    assert p["browser"] and p["shift"] == "-1d" and p["changed"] == "origin/main" and p["no_wait"]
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
