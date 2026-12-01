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
  - `python3 -m pip install` (or uninstall, download);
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


STATIC_GUARD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "guard")


def install() -> None:
    guard = os.path.realpath(os.environ.get("WALL_TOOL_GUARD", ""))
    if not guard or not os.path.isdir(guard):
        return
    guards = (guard, os.path.realpath(STATIC_GUARD))
    log_dir = os.environ.get("WALL_LIVE_LOG", "")
    sandbox = os.path.realpath(os.path.dirname(log_dir)) + os.sep if log_dir else ""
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
        if name.startswith("python") and len(argv) > 3 and argv[1:3] == ["-m", "pip"] \
                and any(a in PIP_WRITES for a in argv[3:]):
            refuse(said)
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
