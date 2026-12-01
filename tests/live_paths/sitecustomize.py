"""The wall's live-path check, loaded into every Python process a test
file starts.

tests/run_wall.py puts this directory first on PYTHONPATH and names the
owner's live trees in WALL_LIVE_ROOTS (the real `~/.ea`, the real
owner-private dir, the resident's home) and a log folder in
WALL_LIVE_LOG. An audit hook then records each open, listing, write or
process start under one of those roots, with the repository frames that
led to it, as one JSON line in a file per process. The wall reads the
folder after the file and fails the file on any record outside its one
listed exception (run_wall.LIVE_EXCEPTION). Paths under WALL_LIVE_ALLOW
(the repository and the interpreter's own code) are code, not data, and
are not recorded.

Without both variables it does nothing. A hook never raises: an error in
it would fail the operation it saw. Last, it runs the sitecustomize this
one hides (a distribution ships one), so a process behaves as without it.
A process started with -I or -E, or with an environment of its own, does
not load it; a resident child under sudo drops the variables.

With WALL_CLOCK_SHIFT set (run_wall.py --shift), it first moves the
process's wall clock by that much (_wall_clock.py beside this file). With
WALL_TOOL_GUARD set (every wall run), it refuses a child that would run a
host tool a test must stub (_tool_guard.py)."""
import os
import sys

_EVENTS = {
    # event: positions of its path arguments
    "open": (0,), "os.listdir": (0,), "os.scandir": (0,), "os.walk": (0,), "os.fwalk": (0,),
    "glob.glob": (0,), "glob.glob/2": (0, 2), "pathlib.Path.glob": (0,), "pathlib.Path.rglob": (0,),
    "os.mkdir": (0,), "os.remove": (0,), "os.rmdir": (0,), "os.rename": (0, 1), "os.link": (0, 1),
    "os.symlink": (1,), "os.truncate": (0,), "os.chmod": (0,), "os.chown": (0,), "os.utime": (0,),
    "os.chdir": (0,), "os.mkfifo": (0,), "os.mknod": (0,),
    "shutil.copyfile": (0, 1), "shutil.copymode": (0, 1), "shutil.copystat": (0, 1),
    "shutil.copytree": (0, 1), "shutil.rmtree": (0,), "shutil.move": (0, 1),
    "shutil.unpack_archive": (0, 1), "sqlite3.connect": (0,),
    "tempfile.mkstemp": (0,), "tempfile.mkdtemp": (0,),
    "subprocess.Popen": (0, 1, 2), "os.exec": (0, 1), "os.posix_spawn": (0, 1), "os.spawn": (1, 2),
}
_STACK = 10


def _texts(value):
    """The path-like texts in one argument: a path, or the absolute paths
    in a command line (KEY=/path counts)."""
    if value is None or isinstance(value, int):
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            yield from _texts(item)
        return
    try:
        text = os.fsdecode(value)
    except (TypeError, ValueError):
        return
    if "=" in text and not text.startswith(os.sep):
        text = text.split("=", 1)[1]
    if text:
        yield text


def _install() -> None:
    roots = tuple(r.rstrip(os.sep) + os.sep for r in
                  os.environ.get("WALL_LIVE_ROOTS", "").split(os.pathsep) if r.strip(os.sep))
    log_dir = os.environ.get("WALL_LIVE_LOG", "")
    if not roots or not log_dir:
        return
    allow = tuple(a.rstrip(os.sep) + os.sep for a in
                  os.environ.get("WALL_LIVE_ALLOW", "").split(os.pathsep) if a.strip(os.sep))
    repo = (os.environ.get("WALL_LIVE_REPO") or "").rstrip(os.sep) + os.sep
    state = {"fd": None}
    join, getcwd, write = os.path.join, os.getcwd, os.write

    def live(text: str) -> str:
        if not text.startswith(os.sep):
            if os.sep not in text and not text.startswith("."):
                return ""  # a bare name (a command, ":memory:"): not a path under a root
            try:
                text = join(getcwd(), text)
            except OSError:
                return ""
        path = os.path.normpath(text)
        probe = path + os.sep
        if probe.startswith(roots) and not probe.startswith(allow):
            return path
        return ""

    def record(event: str, path: str, args) -> None:
        import json
        frames, f = [], sys._getframe(2)
        while f is not None and len(frames) < _STACK:
            name = f.f_code.co_filename
            if repo != os.sep and name.startswith(repo):
                frames.append(f"{name[len(repo):]}:{f.f_code.co_name}:{f.f_lineno}")
            f = f.f_back
        rec = {"event": event, "path": path, "pid": os.getpid(),
               "argv": [os.fsdecode(a) for a in sys.argv[:2]], "stack": frames}
        if event == "open":
            # how it was opened: a mode ("r", "wb") or, for os.open, the flags
            rec["mode"] = args[1] if len(args) > 1 and isinstance(args[1], str) else None
            rec["flags"] = args[2] if len(args) > 2 and isinstance(args[2], int) else None
        line = json.dumps(rec)
        if state["fd"] is None:
            os.makedirs(log_dir, exist_ok=True)
            state["fd"] = os.open(join(log_dir, f"{os.getpid()}.jsonl"),
                                  os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_CLOEXEC", 0), 0o600)
        write(state["fd"], (line + "\n").encode())

    def hook(event, args):
        where = _EVENTS.get(event)
        if where is None:
            return
        try:
            for i in where:
                if i < len(args):
                    for text in _texts(args[i]):
                        path = live(text)
                        if path:
                            record(event, path, args)
        except Exception:
            pass

    sys.addaudithook(hook)


def _chain() -> None:
    """Run the sitecustomize later on the path, as Python would have, with
    the import machinery every interpreter has loaded at startup (no
    import of importlib.util: every process pays for this file)."""
    try:
        from _frozen_importlib import module_from_spec
        from _frozen_importlib_external import PathFinder
    except ImportError:
        from importlib.machinery import PathFinder
        from importlib.util import module_from_spec
    here = os.path.dirname(os.path.abspath(__file__))
    path = [p for p in sys.path if os.path.abspath(p or ".") != here]
    spec = PathFinder.find_spec("sitecustomize", path)
    if spec is None or spec.loader is None:
        return
    module = module_from_spec(spec)
    spec.loader.exec_module(module)


if os.environ.get("WALL_CLOCK_SHIFT", "").strip():
    import _wall_clock
    _wall_clock.install_from_env()
if os.environ.get("WALL_TOOL_GUARD", "").strip():
    import _tool_guard
    _tool_guard.install()
_install()
try:
    _chain()
except Exception:
    pass
