"""The wall's guard against a test running a host tool for real, in every
Python process a test file starts (loaded by sitecustomize.py beside
this file when tests/run_wall.py sets WALL_TOOL_GUARD).

A test that stubs crontab, systemctl, pip or sudo by putting its stub
directory first on a child's PATH, with the host's directories after it,
reaches the host's tool the moment the stub is missing: a sandbox swept
from under a running file sent a test's setup run to the owner's real
crontab. The wall puts tests/live_paths/guard first on every file's PATH
(refusal scripts named for those tools), and this hook refuses, before
the child starts:

  - a child that is one of those tools and resolves to the host's copy
    (not to a stub in a test's temporary directory, not to the guard),
    save the resident child's `sudo -n -u <resident>`;
  - `python3 -m pip install` (or uninstall, download), with any
    interpreter flags before `-m`, unless it is a test's sandboxed pip
    (`sandboxed_pip`): a --target or --dest folder in the test's
    temporary directory, and an index that is a file:// folder there or
    none, so it writes nothing of the host's and reaches no network;
  - any other child a test starts with a PATH that reaches a directory
    holding one of those host tools before a guard: the stub-first PATH
    that fell through, or the host's directories alone, from which a
    script or a program it runs finds the host's tool. (A PATH the code
    under test sets for its own child is the code's business: it runs the
    same in production, and its direct runs of a tool are still caught.)

The guard is the wall's (WALL_TOOL_GUARD: an entry for each of those
tools the host has, answering reads as a clean host would) or the static
one in guard/ beside this file, which refuses every form
(tests/host_tools.py puts it on the PATHs tests build).

A repository script that sets PATH afresh for the commands it runs as the
resident (run-plugin.sh, deploy/enable-mail-mediation.sh and their kind)
puts the host's directories back, past any guard. A test may run one
only with a sudo stub of its own first on the child's PATH
(tests/host_tools.no_resident_path), so the fresh PATH reaches no
process; any other run of it is refused. `bash -n` (a syntax check)
runs nothing and passes.

Each refusal raises PermissionError in the test and is logged where the
wall reads the file's live-path records (WALL_LIVE_LOG), so the file
fails, named, whatever the test made of the error. A hook that fails on
its own error lets the event pass."""
import os
import sys

TOOLS = ("crontab", "systemctl", "loginctl", "launchctl", "pip", "pip3", "sudo", "docker",
         "timedatectl", "apt", "apt-get", "brew", "useradd", "usermod", "visudo")
PIP_WRITES = ("install", "uninstall", "download")


class Refused(PermissionError):
    pass


_RESETS: dict = {}


def resets_path(script: str) -> bool:
    """True when a shell script assigns PATH a value without $PATH in it:
    a fresh PATH, the host's directories and no guard."""
    import re
    if script in _RESETS:
        return _RESETS[script]
    found = False
    try:
        with open(script, errors="replace") as f:
            for line in f:
                code = line.split("#", 1)[0] if not line.lstrip().startswith("#") else ""
                for m in re.finditer(r'(?:^|[\s;(&|])(?:export\s+)?PATH=("[^"]*"|\'[^\']*\'|\S*)', code):
                    if "$PATH" not in m.group(1) and "${PATH" not in m.group(1):
                        found = True
    except OSError:
        pass
    _RESETS[script] = found
    return found


STATIC_GUARD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "guard")

# Interpreter options that take a value as the next word.
_PY_VALUE_FLAGS = ("-X", "-W", "-Q")


def pip_args(argv: list) -> list | None:
    """The words after `-m pip` of a Python command line, past any
    interpreter flags (python3 -E -I -m pip ...); None when it runs no pip."""
    i = 1
    while i < len(argv):
        a = argv[i]
        if a == "-m":
            return argv[i + 2:] if argv[i + 1:i + 2] == ["pip"] else None
        if a in _PY_VALUE_FLAGS:
            i += 2
            continue
        if a.startswith("-m") and len(a) > 2:
            return argv[i + 1:] if a[2:] == "pip" else None
        if not a.startswith("-") or a in ("-c", "-"):
            return None
        i += 1
    return None


def sandboxed_pip(args: list, inside) -> bool:
    """A pip download or install that writes only into a test's temporary
    directory and reads packages only from it: --target (install) or
    --dest (download) there, no --user, --prefix, --root or extra index,
    and every index or find-links a file:// folder there (or --no-index)."""
    if not args or args[0] not in ("install", "download"):
        return False
    opts, i, dest = {}, 1, ""
    while i < len(args):
        a = args[i]
        if "=" in a and a.startswith("--"):
            k, v = a.split("=", 1)
            opts.setdefault(k, []).append(v)
        elif a in ("--target", "-t", "--dest", "-d", "--index-url", "-i", "--find-links", "-f",
                   "--extra-index-url", "--prefix", "--root", "-r", "--requirement"):
            opts.setdefault(a, []).append(args[i + 1] if i + 1 < len(args) else "")
            i += 1
        else:
            opts.setdefault(a, []).append("")
        i += 1
    if any(k in opts for k in ("--user", "--prefix", "--root", "--extra-index-url", "--editable", "-e")):
        return False
    key = ("--target", "-t") if args[0] == "install" else ("--dest", "-d")
    dests = [v for k in key for v in opts.get(k, [])]
    if not dests or not all(inside(v) for v in dests):
        return False
    sources = [v for k in ("--index-url", "-i", "--find-links", "-f") for v in opts.get(k, [])]
    if not sources and "--no-index" not in opts:
        return False
    return all(v.startswith("file://") and inside(v[len("file://"):]) for v in sources)


def install() -> None:
    guard = os.path.realpath(os.environ.get("WALL_TOOL_GUARD", ""))
    if not guard or not os.path.isdir(guard):
        return
    guards = (guard, os.path.realpath(STATIC_GUARD))
    log_dir = os.environ.get("WALL_LIVE_LOG", "")
    # The test's own ground: the wall's file directory, else the process's
    # temporary directory (a pytest run outside the wall). A tool there is
    # a stub, never the host's.
    sandbox = os.path.realpath(os.path.dirname(log_dir) if log_dir else
                               (os.environ.get("TMPDIR") or "/tmp")) + os.sep
    repo = (os.environ.get("WALL_LIVE_REPO") or "").rstrip(os.sep) + os.sep
    resident = os.environ.get("EA_RESIDENT_USER") or "ea-bot"
    isfile, access, join, realpath = os.path.isfile, os.access, os.path.join, os.path.realpath

    def ours(path: str) -> bool:
        """A stub of the test's own (in the file's temporary directory) or
        the guard itself."""
        p = realpath(path)
        return any(p.startswith(g + os.sep) for g in guards) or bool(sandbox and p.startswith(sandbox))

    def host_tool(d: str, name: str) -> str:
        p = join(d, name)
        if d and isfile(p) and access(p, os.X_OK) and not ours(p):
            return p
        return ""

    def resolve(prog: str, path: str) -> str:
        if os.sep in prog:
            return prog if isfile(prog) else ""
        for d in path.split(os.pathsep):
            p = join(d or ".", prog)
            if isfile(p) and access(p, os.X_OK):
                return p
        return ""

    def resident_sudo(argv: list) -> bool:
        user, want = "", False
        for a in argv[1:]:
            if want:
                user, want = a, False
            elif a == "-u":
                want = True
            elif a not in ("-n", "-l"):
                break
        return user == resident

    def from_a_test() -> bool:
        """True when the child is a test's own: test frames start it and
        no code under test is on the way (a PATH the code sets for its own
        child is the code's, even when a test's spy passes it on)."""
        f, test = sys._getframe(3), False
        tests = ("tests" + os.sep, "botcore" + os.sep + "tests" + os.sep)
        while f is not None:
            name = f.f_code.co_filename
            if repo != os.sep and name.startswith(repo) and os.sep + "live_paths" + os.sep not in name:
                if not name[len(repo):].startswith(tests):
                    return False
                test = True
            f = f.f_back
        return test

    def refuse(what: str) -> None:
        import json
        frames, f = [], sys._getframe(2)
        while f is not None and len(frames) < 10:
            name = f.f_code.co_filename
            if repo != os.sep and name.startswith(repo):
                frames.append(f"{name[len(repo):]}:{f.f_code.co_name}:{f.f_lineno}")
            f = f.f_back
        if log_dir:
            try:
                os.makedirs(log_dir, exist_ok=True)
                with open(join(log_dir, f"{os.getpid()}-tool.jsonl"), "a") as out:
                    out.write(json.dumps({"event": "tool", "path": what[:160], "pid": os.getpid(),
                                          "argv": [os.fsdecode(a) for a in sys.argv[:2]],
                                          "stack": frames}) + "\n")
            except OSError:
                pass
        raise Refused(f"tests: the wall refuses {what[:160]!r}: a test runs a stub of a host tool, "
                      "with tests/live_paths/guard before the host's directories on PATH")

    def check(program, argv, env) -> None:
        if isinstance(argv, (str, bytes)):
            argv = ["sh", "-c", os.fsdecode(argv)]
        argv = [os.fsdecode(a) for a in (argv or [])]
        prog = os.fsdecode(program) if program else (argv[0] if argv else "")
        if not prog:
            return
        src = env if env is not None else os.environ
        path = os.fsdecode(src.get("PATH") or src.get(b"PATH") or os.defpath)
        name = os.path.basename(prog)
        said = " ".join(argv)[:160] or prog
        if name in TOOLS:
            real = resolve(prog, path)
            if real and not ours(real) and not (name == "sudo" and resident_sudo(argv)):
                refuse(said)
        pip = pip_args(argv) if name.startswith("python") else None
        if pip is not None and any(a in PIP_WRITES for a in pip) \
                and not sandboxed_pip(pip, lambda p: bool(sandbox) and realpath(p).startswith(sandbox)):
            refuse(said)
        script = ""
        if prog.endswith(".sh"):
            script = resolve(prog, path)
        elif name in ("bash", "sh", "dash", "zsh") and "-n" not in argv[1:] and "-c" not in argv[1:]:
            first = next((a for a in argv[1:] if not a.startswith("-")), "")
            script = first if first.endswith(".sh") or os.sep in first else ""
        if script and repo != os.sep and realpath(script).startswith(realpath(repo) + os.sep) \
                and resets_path(realpath(script)) and from_a_test():
            stub = resolve("sudo", path)
            if not stub or not ours(stub) or any(stub.startswith(g + os.sep) for g in guards):
                refuse(f"{said} (it sets PATH afresh for the resident's commands, and the child's "
                       "sudo is not a stub of the test's own: run it with host_tools.no_resident_path)")
        if not (name == "sudo" and resident_sudo(argv)) and from_a_test():
            dirs = path.split(os.pathsep)
            at_guard = next((i for i, d in enumerate(dirs) if d and realpath(d) in guards), None)
            for i, d in enumerate(dirs):
                if at_guard is not None and i >= at_guard:
                    break
                hit = next((t for t in TOOLS if host_tool(d, t)), "")
                if hit:
                    refuse(f"{said} (its PATH reaches the host's {hit} in {d} before the guard)")

    def hook(event, args):
        try:
            if event == "subprocess.Popen":
                program, argv, env = args[0], args[1], args[3]
            elif event == "os.posix_spawn":
                program, argv, env = args[0], args[1], args[2]
            elif event == "os.exec":
                program, argv, env = args[0], args[1], args[2]
            else:
                return
            check(program, argv, env)
        except Refused:
            raise
        except Exception:
            pass

    sys.addaudithook(hook)
