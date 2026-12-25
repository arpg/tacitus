"""The wall's moved clock and pinned zone (tests/run_wall.py --shift,
WALL_TZ; tests/live_paths/_wall_clock.py).

A child Python with the hook on its path and WALL_CLOCK_SHIFT set reads
every wall clock that much later, file times included, and every type
check and round trip reads as without it; the wall puts the hook on a
file's path for the shift even with the live-path check off; every file
runs in the suite's zone whatever the shell's TZ says.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(TESTS / "live_paths"))
import _wall_clock  # noqa: E402
import conftest  # noqa: E402
import run_wall  # noqa: E402

DAY = 86400.0

CHILD = r"""
import copy, datetime, json, os, pickle, sqlite3, sys, tempfile, time
from datetime import date, datetime as DT, timezone
real = time.clock_gettime(time.CLOCK_REALTIME)
out = {"time": time.time() - real, "time_ns": time.time_ns() / 1e9 - real,
       "now": DT.now(timezone.utc).timestamp() - real,
       "naive_now": DT.now().timestamp() - real,
       "utcnow": DT.utcnow().replace(tzinfo=timezone.utc).timestamp() - real,
       "today": (date.today() - date.fromtimestamp(real)).days,
       "localtime": time.mktime(time.localtime()) - real,
       "strftime": time.strftime("%Y-%m-%d") == date.fromtimestamp(time.time()).isoformat()}
n = DT.now()
out["checks"] = [isinstance(n.date(), date), isinstance(DT(2020, 1, 1), DT), isinstance(n, date),
                 issubclass(DT, date), pickle.loads(pickle.dumps(n)) == n, copy.deepcopy(n) == n,
                 repr(DT(2020, 1, 2)) == "datetime.datetime(2020, 1, 2, 0, 0)"]
conn = sqlite3.connect(":memory:")
out["sqlite"] = conn.execute("SELECT ?", (n.isoformat(),)).fetchone()[0] == n.isoformat()
d = tempfile.mkdtemp()
f = os.path.join(d, "f")
open(f, "w").close()
out["fresh_age"] = [time.time() - os.stat(f).st_mtime, time.time() - os.path.getmtime(f),
                    time.time() - os.lstat(f).st_mtime,
                    [time.time() - e.stat().st_mtime for e in os.scandir(d)][0]]
os.utime(f, (time.time() - 3600, time.time() - 3600))
out["set_age"] = time.time() - os.stat(f).st_mtime
with os.scandir(d) as it:
    out["names"] = [e.name for e in it]
t0 = time.monotonic()
time.sleep(0.01)
out["monotonic"] = time.monotonic() - t0
print(json.dumps(out))
"""


def _child(shift: str) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("WALL_")}
    env.update(PYTHONPATH=str(TESTS / "live_paths"), WALL_CLOCK_SHIFT=shift)
    r = subprocess.run([sys.executable, "-c", CHILD], capture_output=True, text=True, env=env, timeout=120)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@pytest.mark.parametrize("shift,days", [("7d", 7), ("-1d", -1), ("400d", 400)])
def test_a_child_reads_every_wall_clock_shifted_and_every_check_as_before(shift, days):
    got = _child(shift)
    for key in ("time", "time_ns", "now", "naive_now", "utcnow", "localtime"):
        assert abs(got[key] - days * DAY) < 120, (key, got[key])
    assert got["today"] in (days, days + 1) and got["strftime"]
    assert all(got["checks"]) and got["sqlite"], got
    assert all(abs(a) < 120 for a in got["fresh_age"]), "a file written now is not a shift old"
    assert abs(got["set_age"] - 3600) < 120, "a time set on a file reads as it was set"
    assert got["names"] == ["f"] and 0 < got["monotonic"] < 60


def test_the_shift_reads_its_units():
    assert _wall_clock.parse("7d") == 7 * DAY and _wall_clock.parse("-1d") == -DAY
    assert _wall_clock.parse("36h") == 36 * 3600 and _wall_clock.parse("90m") == 5400
    assert _wall_clock.parse("600s") == 600 and _wall_clock.parse("600") == 600
    for bad in ("", "soon", "7w"):
        with pytest.raises(ValueError):
            _wall_clock.parse(bad)
    assert run_wall.shift_arg(["--no-browser", "--shift", "40d"]) == "40d"
    assert run_wall.shift_arg(["--shift=-1d"]) == "-1d" and run_wall.shift_arg(["--browser"]) == ""


def test_the_wall_puts_the_hook_on_a_files_path_for_the_shift(tmp_path):
    base = {k: v for k, v in run_wall._test_env().items() if not k.startswith("WALL_")}
    off = run_wall.file_env(str(tmp_path / "off"), dict(base, WALL_LIVE_CHECK="off"))
    assert "WALL_CLOCK_SHIFT" not in off
    shifted = run_wall.file_env(str(tmp_path / "on"), dict(base, WALL_LIVE_CHECK="off", WALL_CLOCK_SHIFT="7d"))
    assert shifted["PYTHONPATH"].split(os.pathsep)[0] == str(run_wall.LIVE_HOOK)
    assert shifted["WALL_CLOCK_SHIFT"] == "7d"
    env = dict(base)
    run_wall.shift_env(env, "1d")
    assert env["WALL_CLOCK_SHIFT"] == "1d"
    with pytest.raises(ValueError):
        run_wall.shift_env(dict(base), "soon")


def test_every_file_runs_in_the_suites_zone_whatever_the_shell_says(monkeypatch):
    assert run_wall.SUITE_ZONE == conftest.SUITE_TZ
    monkeypatch.delenv("WALL_TZ", raising=False)
    monkeypatch.setenv("TZ", "Etc/GMT-14")
    assert run_wall._test_env()["TZ"] == conftest.SUITE_TZ
    monkeypatch.setenv("WALL_TZ", "Etc/GMT+12")
    assert run_wall._test_env()["TZ"] == "Etc/GMT+12"


def test_every_file_keeps_its_compiled_modules_whatever_the_shell_says(monkeypatch):
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    assert "PYTHONDONTWRITEBYTECODE" not in run_wall._test_env()


def test_with_no_browser_lane_the_other_files_take_every_cpu(monkeypatch):
    monkeypatch.delenv("WALL_JOBS", raising=False)
    monkeypatch.setattr(run_wall, "browser_jobs", lambda: 2)
    monkeypatch.setattr(run_wall.os, "sched_getaffinity", lambda _pid: set(range(4)), raising=False)
    monkeypatch.setattr(run_wall.os, "cpu_count", lambda: 4)
    assert run_wall.wall_jobs() == 2 and run_wall.wall_jobs(browser_lane=False) == 4
