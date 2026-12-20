"""Coverage plugin for `run_wall.py --record-map`: besides the lines each
process executes, it records the repo files that process opens (a doc, a
JSON file, a Python file read as text, not imported), one line per path in
$WALL_OPEN_LOG.<pid>, so the map can say which test files read a file that
is not Python. Coverage loads it in every measured process, the children a
test starts included (the rcfile names it in `plugins`)."""
import os
import sys

_LOG = os.environ.get("WALL_OPEN_LOG", "")
_ROOT = os.environ.get("WALL_OPEN_ROOT", "")
_SEEN: set = set()
_BUSY = [False]


def _on_event(event, args):
    if event != "open" or _BUSY[0] or not args:
        return
    path = args[0]
    if isinstance(path, bytes):
        path = os.fsdecode(path)
    if not isinstance(path, str) or not path.startswith(_ROOT) or path in _SEEN:
        return
    # an import opens its source "rb"; a Python file opened any other way is read as text
    if path.endswith(".pyc") or "/.git/" in path or "/__pycache__/" in path or (
            path.endswith(".py") and (len(args) < 2 or args[1] == "rb")):
        return
    _SEEN.add(path)
    _BUSY[0] = True
    try:
        with open(f"{_LOG}.{os.getpid()}", "a") as f:
            f.write(path + "\n")
    except OSError:
        pass
    finally:
        _BUSY[0] = False


def coverage_init(reg, options):
    if _LOG and _ROOT and not getattr(sys, "_wall_opens_hooked", False):
        sys._wall_opens_hooked = True
        sys.addaudithook(_on_event)
