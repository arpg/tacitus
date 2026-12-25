"""Old test sandboxes leave /tmp.

Test files make their sandboxes with tempfile.mkdtemp(prefix=...) when they
are imported, and nothing removes them, so a sandbox stays after its run
for a look at what a failed test wrote. The tripwire test's holds about
4,700 files, and /tmp is a tmpfs with a fixed number of inodes: a few
hundred runs filled it, and the deploy's export then failed for want of a
temporary directory. Every pytest session (conftest.py) and every wall run
(run_wall.py) removes this user's sandboxes older than KEEP_HOURS. The
prefixes are read from the test files themselves, so a new test's sandbox
is covered without a list to keep.

A sandbox in use is never removed, whatever the clock says: the wall and
conftest mark each one they make (mark_in_use: a lock file naming the
process and its start time, so a reused pid does not count), and the
sweep passes over a marked sandbox while that process lives. A sweep
under a moved clock (run_wall.py --shift) removed a running wall's
sandboxes, stubs and all, once; under one it now removes nothing.

A test may leave a folder read-only (a sealed month, a made-up owner's
home), and shutil.rmtree cannot take the entries out of one, so remove()
opens this user's folders in a sandbox first. pytest's own removal of an
old tmp_path root has the same gap: it renames the root to
pytest-of-<user>/garbage-<id> and gives up on it, each time, at a
read-only folder that holds only folders. The sweep takes those too.
"""
from __future__ import annotations

import os
import re
import shutil
import stat
import tempfile
import time
from pathlib import Path

KEEP_HOURS = 24
TESTS = Path(__file__).resolve().parent
_PREFIX_RE = re.compile(r"""mkdtemp\(\s*prefix=["']([A-Za-z0-9_.-]+)["']""")
# The lock a sandbox's maker leaves in it: {"pid", "start"}.
LOCK = ".sandbox-in-use"


def _start_of(pid: int) -> str:
    """A process's start time, as the system tells it ("" when it cannot):
    the clock ticks since boot on Linux, ps's start on macOS."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as f:
            # the command name may hold spaces and parentheses: fields follow the last ")"
            return f.read().rsplit(b")", 1)[1].split()[19].decode()
    except (OSError, IndexError):
        pass
    try:
        import subprocess
        r = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True,
                           timeout=10)
        return r.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


_OWN: list = []


def mark_in_use(path: str | os.PathLike) -> None:
    """Mark a sandbox this process made as in use for as long as it lives.
    Never raises."""
    import json
    try:
        if not _OWN:
            _OWN.append(_start_of(os.getpid()))
        with open(os.path.join(path, LOCK), "w") as f:
            json.dump({"pid": os.getpid(), "start": _OWN[0]}, f)
    except OSError:
        pass


def in_use(path: str | os.PathLike) -> bool:
    """True when the sandbox's maker still runs: its lock names a live
    process with the start time it had. A lock that cannot be read as one
    keeps the sandbox too; no lock is not in use."""
    import json
    try:
        with open(os.path.join(path, LOCK)) as f:
            lock = json.load(f)
        pid, start = int(lock["pid"]), str(lock.get("start") or "")
    except FileNotFoundError:
        return False
    except (OSError, ValueError, KeyError, TypeError):
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    now = _start_of(pid)
    return not (start and now and now != start)


def prefixes(tests: Path = TESTS) -> set[str]:
    """Every mkdtemp prefix a test file names. A prefix shorter than four
    characters is too loose to match on and is left out."""
    found: set[str] = set()
    for path in tests.rglob("*.py"):
        try:
            found.update(m for m in _PREFIX_RE.findall(path.read_text(errors="replace"))
                         if len(m) >= 4)
        except OSError:
            continue
    return found


def remove(path: str | os.PathLike) -> bool:
    """Remove a sandbox, its read-only folders included: each folder of
    this user's in it gets u+rwx first. A link is removed as a link, never
    followed, so nothing outside the sandbox changes. Never raises; True
    when the sandbox is gone."""
    uid, todo = os.getuid(), [os.fspath(path)]
    while todo:
        d = todo.pop()
        try:
            st = os.lstat(d)
            if not stat.S_ISDIR(st.st_mode) or st.st_uid != uid:
                continue
            if st.st_mode & stat.S_IRWXU != stat.S_IRWXU:
                os.chmod(d, stat.S_IMODE(st.st_mode) | stat.S_IRWXU)
            with os.scandir(d) as entries:
                todo.extend(e.path for e in entries if e.is_dir(follow_symlinks=False))
        except OSError:
            continue
    shutil.rmtree(path, ignore_errors=True)
    return not os.path.lexists(path)


def _pytest_garbage(tmp: str) -> list[os.DirEntry]:
    """What pytest's removal of its old roots left in `tmp`, this user's
    alone (pytest-of-<user>/garbage-<id>)."""
    found: list[os.DirEntry] = []
    for root in os.scandir(tmp):
        try:
            if (root.name.startswith("pytest-of-") and root.is_dir(follow_symlinks=False)
                    and root.stat(follow_symlinks=False).st_uid == os.getuid()):
                found += [e for e in os.scandir(root.path) if e.name.startswith("garbage-")]
        except OSError:
            continue
    return found


def prune(keep_hours: float = KEEP_HOURS, *, tmp: str | None = None,
          now: float | None = None, tests: Path = TESTS) -> int:
    """Remove this user's test sandboxes in `tmp` older than `keep_hours`
    that no live process marked in use, and pytest's garbage folders of
    the same age. Returns how many are gone. Never
    raises: a test run must not fail on it. Under a moved clock
    (run_wall.py --shift) it removes nothing."""
    if (os.environ.get("WALL_CLOCK_SHIFT") or "").strip():
        return 0
    tmp = tmp or tempfile.gettempdir()
    cutoff = (now if now is not None else time.time()) - keep_hours * 3600
    names = tuple(prefixes(tests))
    if not names:
        return 0
    uid, gone = os.getuid(), 0
    try:
        entries = [e for e in os.scandir(tmp) if e.name.startswith(names)] + _pytest_garbage(tmp)
    except OSError:
        return 0
    for e in entries:
        try:
            if not e.is_dir(follow_symlinks=False):
                continue
            st = e.stat(follow_symlinks=False)
            if st.st_uid != uid or st.st_mtime > cutoff or in_use(e.path):
                continue
            gone += remove(e.path)
        except OSError:
            continue
    return gone
