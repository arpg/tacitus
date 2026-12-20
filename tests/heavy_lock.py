"""A small pool of heavy-run slots per machine.

Only what flakes under load takes a slot: the browser lane (alone or inside
the wall) and the stress run. The rest of a wall run takes nothing. The
slots are lock files (flock) in the temp directory, named for the user, so
a slot goes when its holder ends, even a killed one. The pool is about one
slot per 8 cores, at least 1 and at most 4; HEAVY_LOCK_SLOTS overrides it.
A run takes the first free slot and waits when all are held.

The deploy hook's wall has priority: besides the pool it may take one
reserved slot only it uses, so it never queues behind test runs.

    with heavy_lock.hold("the browser lane"):            wait, say who waits
    with heavy_lock.hold("the stress run", wait=False):  raise Busy at once
    python3 tests/heavy_lock.py exec [--priority] [--no-wait] [--max-wait S] -- cmd ...

`exec` holds a slot while `cmd` runs; the command sees HEAVY_LOCK_HELD=1
and its own `hold` then takes nothing (the deploy hook uses this, so the
wall's time limit does not count the wait). A waiting run prints who holds
the slots and how long it has waited once a minute; past `max_wait`
seconds it raises Busy (the runners exit 75).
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


def slot_count() -> int:
    """HEAVY_LOCK_SLOTS, else one slot per 8 cores, from 1 to 4."""
    try:
        return max(1, int(os.environ["HEAVY_LOCK_SLOTS"]))
    except (KeyError, ValueError):
        return max(1, min((os.cpu_count() or 8) // 8, 4))


def slot_paths(priority: bool = False) -> list:
    """The slot files a run may take: the pool, and for the deploy hook the
    reserved one after it."""
    base = lock_path()
    paths = [base.with_name(f"{base.name}.{i}") for i in range(slot_count() + (1 if priority else 0))]
    return paths[-1:] + paths[:-1] if priority else paths


def _holder(path: Path) -> str:
    try:
        return path.read_text().strip() or "another run"
    except OSError:
        return "another run"


def holders(priority: bool = True) -> str:
    """Who holds the slots, for a waiting run's note."""
    names = []
    for p in slot_paths(priority):
        try:
            fd = os.open(p, os.O_RDWR)
        except OSError:
            continue
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                names.append(_holder(p))
        finally:
            os.close(fd)
    return ", ".join(names) or "another run"


def _take(paths: list):
    """Lock the first free file in `paths`: (fd, path), or None."""
    for p in paths:
        fd = os.open(p, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd, p
        except OSError:
            os.close(fd)
    return None


@contextlib.contextmanager
def hold(what: str, wait: bool = True, max_wait: float | None = None, out=None, priority: bool = False):
    """Hold a slot for the block. Raises Busy when `wait` is off and every
    slot is taken, or when `max_wait` seconds pass. `priority` (the deploy
    hook) may also take the reserved slot."""
    out = out or sys.stderr
    if fcntl is None or os.environ.get(HELD):
        yield
        return
    paths = slot_paths(priority)
    start = last = time.monotonic()
    told = False
    got = None
    while got is None:
        got = _take(paths)
        if got:
            break
        who = holders(priority)
        if not wait:
            raise Busy(f"{who} hold(s) every heavy-run slot ({len(paths)})")
        now = time.monotonic()
        if max_wait is not None and now - start >= max_wait:
            raise Busy(f"{who} still hold(s) every heavy-run slot ({len(paths)}) after {max_wait:.0f} s")
        if not told or now - last >= NOTE_S:
            print(f"  waiting for a heavy-run slot: {who} hold(s) all {len(paths)} "
                  f"({now - start:.0f} s so far)", file=out, flush=True)
            told, last = True, now
        time.sleep(POLL_S)
    fd, _path = got
    try:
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
    priority = "--priority" in opts
    if "--max-wait" in opts:
        max_wait = float(opts[opts.index("--max-wait") + 1])
    if not cmd:
        return 2
    try:
        with hold(" ".join(Path(c).name for c in cmd[:3]), wait="--no-wait" not in opts, max_wait=max_wait,
                  priority=priority):
            return subprocess.call(cmd)
    except Busy as e:
        print(f"  not run: {e}", file=sys.stderr)
        return 75


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
