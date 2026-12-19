"""One heavy test run at a time per machine.

The full wall, the browser lane and the stress run each take this lock, so
two sessions (or a session and the deploy hook) queue instead of loading
the machine until browser tests fail from the load. The lock is a file
lock (flock) in the temp directory, named for the user, so it goes when its
holder ends, even a killed one.

    with heavy_lock.hold("the wall"):            wait, say who waits
    with heavy_lock.hold("the wall", wait=False):  raise Busy at once
    python3 tests/heavy_lock.py exec [--no-wait] [--max-wait S] -- cmd ...

`exec` holds the lock while `cmd` runs; the command sees HEAVY_LOCK_HELD=1
and its own `hold` then takes nothing (the deploy hook uses this, so the
wall's time limit does not count the wait).
"""
from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

try:
    import fcntl
except ImportError:  # no flock (Windows): runs unlocked
    fcntl = None

HELD = "HEAVY_LOCK_HELD"
POLL_S = 2.0
NOTE_S = 60.0


class Busy(Exception):
    """Another heavy run holds the lock."""


def lock_path() -> Path:
    return Path(os.environ.get("HEAVY_LOCK_FILE") or Path(tempfile.gettempdir()) / f"tacitus-heavy-{os.getuid()}.lock")


def _holder(path: Path) -> str:
    try:
        return path.read_text().strip() or "another run"
    except OSError:
        return "another run"


@contextlib.contextmanager
def hold(what: str, wait: bool = True, max_wait: float | None = None, out=None):
    """Hold the lock for the block. Raises Busy when `wait` is off and the
    lock is taken, or when `max_wait` seconds pass."""
    out = out or sys.stderr
    if fcntl is None or os.environ.get(HELD):
        yield
        return
    path = lock_path()
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    start = last = time.monotonic()
    told = False
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if not wait:
                    raise Busy(f"{_holder(path)} holds the heavy-run lock ({path})")
                now = time.monotonic()
                if max_wait is not None and now - start >= max_wait:
                    raise Busy(f"{_holder(path)} still holds the heavy-run lock ({path}) after {max_wait:.0f} s")
                if not told or now - last >= NOTE_S:
                    print(f"  waiting for the heavy-run lock: {_holder(path)} is running "
                          f"({now - start:.0f} s so far)", file=out, flush=True)
                    told, last = True, now
                time.sleep(POLL_S)
        os.ftruncate(fd, 0)
        os.write(fd, f"{what} (pid {os.getpid()})".encode())
        os.environ[HELD] = "1"
        try:
            yield
        finally:
            os.environ.pop(HELD, None)
            with contextlib.suppress(OSError):
                os.ftruncate(fd, 0)
    finally:
        os.close(fd)


def main(argv: list) -> int:
    if not argv or argv[0] != "exec" or "--" not in argv:
        print(__doc__, file=sys.stderr)
        return 2
    opts, cmd = argv[1:argv.index("--")], argv[argv.index("--") + 1:]
    max_wait = None
    if "--max-wait" in opts:
        max_wait = float(opts[opts.index("--max-wait") + 1])
    if not cmd:
        return 2
    try:
        with hold(" ".join(Path(c).name for c in cmd[:3]), wait="--no-wait" not in opts, max_wait=max_wait):
            return subprocess.call(cmd)
    except Busy as e:
        print(f"  not run: {e}", file=sys.stderr)
        return 75


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
