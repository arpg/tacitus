"""The mail mediator's first process (preprocessor/first_process.py, #965).

With a process list of its own (PrivatePIDs=) the mediator's unit starts
its program as process 1, which is handed every process whose parent ends
first. first_process.split() keeps the mediator from being that process:
it forks, the child is the mediator, and the parent waits for whatever it
is handed, passes a stop on and leaves with the mediator's exit status.

A process list of one's own needs root, so here the kernel's "child
subreaper" setting stands in for it (Linux): an orphan below such a
process goes to it exactly as it goes to process 1 of a process list. The
real unit runs in CI's sandbox-live job (tests/test_mediator_guard_live.py).
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))
import first_process  # noqa: E402

linux_only = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the subreaper setting is Linux's")

# argv: the preprocessor folder, the result file, "split" or "stay".
# It makes itself the place orphans go, splits (or not), and then, as the
# service: starts programs that leave a child behind, runs children of its
# own whose exit status it reads, and waits for the ones left behind to end.
ORPHANS = r'''
import ctypes, json, os, subprocess, sys, time
sys.path.insert(0, sys.argv[1])
import first_process
first = os.getpid()
assert ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0) == 0   # PR_SET_CHILD_SUBREAPER
if sys.argv[3] == "split":
    first_process.split(force=True)

def stat(pid):
    try:
        with open("/proc/%d/stat" % pid) as f:
            rest = f.read().rsplit(")", 1)[1].split()
        return rest[0], int(rest[1])
    except OSError:
        return None

left, codes = [], []
for i in range(6):
    r = subprocess.run(["/bin/sh", "-c", "sleep 0.4 >/dev/null 2>&1 & echo $!"], capture_output=True, text=True)
    left.append(int(r.stdout))
    codes.append(r.returncode)
parents = {(stat(p) or ("", 0))[1] for p in left}
# Children of its own end while the ones left behind do.
for i in range(40):
    codes.append(subprocess.run(["/bin/sh", "-c", "exit %d" % (i % 5 + 3)]).returncode - (i % 5 + 3))
    time.sleep(0.02)
deadline = time.time() + 10
while time.time() < deadline and any(stat(p) and stat(p)[0] != "Z" for p in left):
    time.sleep(0.05)
time.sleep(0.5)
with open(sys.argv[2], "w") as f:
    json.dump({"first": first, "service": os.getpid(), "parents": sorted(parents), "codes": codes,
               "zombies": [p for p in left if (stat(p) or ("", 0))[0] == "Z"],
               "alive": [p for p in left if stat(p) and stat(p)[0] != "Z"]}, f)
os._exit(5)
'''

# argv: the preprocessor folder, a marker file, how the service ends.
STOP = r'''
import os, signal, sys, time
sys.path.insert(0, sys.argv[1])
import first_process
first_process.split(force=True)
if sys.argv[3] == "handles":
    signal.signal(signal.SIGTERM, lambda *_: os._exit(9))
open(sys.argv[2], "w").write(str(os.getpid()))
if sys.argv[3] == "killed":
    os.kill(os.getpid(), signal.SIGKILL)
time.sleep(60)
os._exit(3)
'''


def _run(tmp_path, mode: str) -> tuple[int, dict]:
    out = tmp_path / f"{mode}.json"
    r = subprocess.run([sys.executable, "-c", ORPHANS, str(ROOT / "preprocessor"), str(out), mode],
                       capture_output=True, text=True, timeout=120)
    assert out.exists(), (r.returncode, r.stderr)
    return r.returncode, json.loads(out.read_text())


@linux_only
def test_a_process_left_behind_is_cleared_and_the_services_own_children_keep_their_status(tmp_path):
    rc, got = _run(tmp_path, "split")
    assert got["service"] != got["first"], got
    # Each one left behind went to the first process, not to the service,
    assert got["parents"] == [got["first"]], got
    # none stays in the process table once it ends,
    assert got["zombies"] == [] and got["alive"] == [], got
    # every child the service started gave it its own exit status,
    assert got["codes"] == [0] * 46, got
    # and the first process leaves with the service's.
    assert rc == 5


@linux_only
def test_without_the_first_process_each_one_left_behind_stays_as_a_zombie(tmp_path):
    """The control: the same service as the place orphans go, with nobody
    waiting for them."""
    rc, got = _run(tmp_path, "stay")
    assert got["service"] == got["first"] and got["parents"] == [got["first"]], got
    assert len(got["zombies"]) == 6, got
    assert got["codes"] == [0] * 46 and rc == 5, got


def _start(tmp_path, how: str) -> tuple[subprocess.Popen, int]:
    mark = tmp_path / f"{how}.pid"
    p = subprocess.Popen([sys.executable, "-c", STOP, str(ROOT / "preprocessor"), str(mark), how])
    deadline = time.time() + 30
    while not (mark.exists() and mark.read_text().strip()):
        assert p.poll() is None and time.time() < deadline, p.returncode
        time.sleep(0.05)
    return p, int(mark.read_text())


def test_a_stop_reaches_the_service_and_its_exit_code_comes_back(tmp_path):
    p, service = _start(tmp_path, "handles")
    assert service != p.pid
    began = time.time()
    p.send_signal(signal.SIGTERM)
    assert p.wait(timeout=20) == 9
    assert time.time() - began < 10


# argv: the preprocessor folder, a result file. The fork is stood in for:
# it records what handles a stop at that moment, and a stop arrives while
# it is under way.
EARLY = r'''
import json, os, signal, sys, time
sys.path.insert(0, sys.argv[1])
import first_process
fork, seen = os.fork, {}
was = [signal.getsignal(s) for s in first_process.PASSED_ON]
def slow_fork():
    seen["at fork"] = [callable(signal.getsignal(s)) and signal.getsignal(s) is not w
                       for s, w in zip(first_process.PASSED_ON, was)]
    os.kill(os.getpid(), signal.SIGTERM)
    return fork()
os.fork = slow_fork
first_process.split(force=True)
seen["in the service"] = [signal.getsignal(s) is w for s, w in zip(first_process.PASSED_ON, was)]
with open(sys.argv[2], "w") as f:
    json.dump(seen, f)
time.sleep(60)
os._exit(3)
'''


def test_a_stop_while_the_fork_is_under_way_is_not_lost(tmp_path):
    """Process 1 gets only the signals it handles, so the handlers are in
    place before the fork: a stop that comes during it reaches the
    service once there is one, and the service has its own handlers back
    (here the defaults, so the stop ends it)."""
    out = tmp_path / "early.json"
    p = subprocess.Popen([sys.executable, "-c", EARLY, str(ROOT / "preprocessor"), str(out)])
    assert p.wait(timeout=20) == 128 + signal.SIGTERM
    if out.exists():   # written only when the stop reached the service after its first lines
        seen = json.loads(out.read_text())
        assert all(seen["at fork"]) and all(seen["in the service"]), seen


def test_the_handlers_are_in_place_before_the_fork_and_the_service_gets_its_own_back(tmp_path):
    out = tmp_path / "order.json"
    code = EARLY.replace("    os.kill(os.getpid(), signal.SIGTERM)\n", "").replace("time.sleep(60)", "os._exit(0)")
    p = subprocess.run([sys.executable, "-c", code, str(ROOT / "preprocessor"), str(out)], timeout=30)
    assert p.returncode == 0
    seen = json.loads(out.read_text())
    assert seen == {"at fork": [True] * 4, "in the service": [True] * 4}, seen


def test_a_service_with_no_handler_ends_at_the_stop(tmp_path):
    """The service is not process 1, so a signal it does not handle ends
    it as it ends any process; the first process says which signal."""
    p, _service = _start(tmp_path, "plain")
    p.send_signal(signal.SIGTERM)
    assert p.wait(timeout=20) == 128 + signal.SIGTERM


def test_a_service_that_a_signal_ended_gives_that_signal_as_the_exit_code(tmp_path):
    p, _service = _start(tmp_path, "killed")
    assert p.wait(timeout=20) == 128 + signal.SIGKILL


def test_any_process_but_process_1_goes_on_as_it_is():
    assert os.getpid() != 1 and not first_process.needed()
    before = os.getpid()
    first_process.split()
    assert os.getpid() == before
    assert first_process.exit_code(0) == 0 and first_process.exit_code(7 << 8) == 7
    assert first_process.exit_code(signal.SIGTERM) == 128 + signal.SIGTERM


def test_the_mediator_splits_before_it_serves():
    """mail_mediator.main() calls split() before it takes SIGTERM for
    itself and before it starts a thread or a child."""
    src = (ROOT / "preprocessor" / "mail_mediator.py").read_text()
    body = src[src.index("def main():"):]
    assert 0 < body.index("first_process.split()") < body.index("_stop_on_sigterm()") < body.index("while True:")
