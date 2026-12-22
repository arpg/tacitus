#!/usr/bin/env python3
"""A sender's PDF read by poppler's pdftotext, separated from the owner
process, on a host where the sandboxed reader (pdf_child.py) cannot
confine itself.

pdf_child chooses the level an owner process reads at, once per process
and before a byte of mail leaves it: the sandbox where the platform gives
one; else this separated fallback where pdftotext is installed; else no
read at all. Here the owner starts one short program (PROGRAM, run as
`python3 -I -S -c`), which starts pdftotext and gives it the PDF on its
stdin. Before pdftotext starts:

- the environment is a fixed one with no owner variable (PATH, the
  locale, and HOME and TMPDIR set to a private temporary folder, mode
  0700, removed when the read ends), the folder is that private one and
  no descriptor is open but stdin, stdout and stderr;
- on Linux the program sets no_new_privs, then refuses every new socket
  with a seccomp filter (no network and no Unix socket to the mail gate),
  else, where unprivileged user namespaces work, moves into a network
  namespace of its own (no network; a Unix socket at a path stays
  reachable); macOS gives neither without root, and the line says so;
- limits bound memory (1 GB), CPU time (60 s), the size of a file it may
  write (none), open files (64), processes (it can start none) and core
  files (none); a wall clock bound ends the read in the program and, a
  little later, in the owner. On macOS, which refuses the memory limit,
  the owner watches the child's memory instead (pdf_child.memory_watch)
  and ends it past the bound.

The program runs as the assistant account when the caller says the
resident may hold these bytes (the keep gate would hand that account the
same file) and the sudo policy lets the owner run it as that account,
which cannot read the mail token; else as the owner. As the owner, a
parser exploit can still read what the owner can read, the token cache
included: that is what the sandbox removes and this level does not
(docs/security-model.md, "Mail attachments").

The program's first stderr line names what held (`PDF-SEPARATED <how>`,
written before pdftotext starts). The owner takes stdout as untrusted
text, decoded as UTF-8 with replacement, without control characters, at
most MAX_TEXT_BYTES; a read past that bound, past the time, or with a
non-zero exit is a failed read, never text.
"""
from __future__ import annotations

import json
import os
import re
import signal
import stat
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

TIMEOUT_S = 60
PROGRAM_TIMEOUT_S = 50
MAX_TEXT_BYTES = 4_000_000
MAX_ERR_BYTES = 16_384
LIMITS = {"as": 1 << 30, "cpu": 60, "fsize": 0, "nofile": 64, "core": 0, "nproc": 1}
ENV = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}
TOOL_DIRS = ("/usr/bin", "/bin", "/usr/local/bin", "/opt/homebrew/bin")
TOOL_NAME = "pdftotext"
SUDO = "/usr/bin/sudo"
HOW_MARK = "PDF-SEPARATED "
TIMED_OUT = 124
_HOW = re.compile(r"[a-z0-9+.-]{1,80}")
_CONTROLS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")

# The program the separated child runs, standard library only. argv[1] is
# a JSON spec from the owner: the tool, its arguments, the limits, the
# program's own time bound and the seccomp table (pdf_child._ARCH).
PROGRAM = r'''
import json, os, resource, shutil, signal, subprocess, sys, tempfile
A = json.loads(sys.argv[1])
os.closerange(3, 4096)
tmp = tempfile.mkdtemp(prefix="pdf-read-")
how = []
if sys.platform.startswith("linux"):
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    how.append("nnp" if libc.prctl(38, 1, 0, 0, 0) == 0 else "no-nnp")
    net = "net-open"
    spec = A["seccomp"].get(os.uname().machine)
    if spec:
        class F(ctypes.Structure):
            _fields_ = [("code", ctypes.c_uint16), ("jt", ctypes.c_uint8), ("jf", ctypes.c_uint8), ("k", ctypes.c_uint32)]
        class P(ctypes.Structure):
            _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.POINTER(F))]
        arch, calls = spec
        prog = [(0x20, 0, 0, 4), (0x15, 1, 0, arch), (0x06, 0, 0, 0x80000000), (0x20, 0, 0, 0)]
        if os.uname().machine == "x86_64":
            prog += [(0x35, 0, 1, 0x40000000), (0x06, 0, 0, 0x80000000)]
        for nr in calls:
            prog += [(0x15, 0, 1, nr), (0x06, 0, 0, 0x00050000 | 13)]
        prog.append((0x06, 0, 0, 0x7FFF0000))
        arr = (F * len(prog))(*[F(*f) for f in prog])
        fp = P(len(prog), ctypes.cast(arr, ctypes.POINTER(F)))
        if libc.prctl(22, 2, ctypes.byref(fp), 0, 0) == 0:
            net = "seccomp"
    if net == "net-open" and libc.unshare(0x10000000 | 0x40000000) == 0:
        net = "netns"
    how.append(net)
else:
    how.append("net-open")
signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
L = A["limits"]
def setlim(name):
    lim = getattr(resource, "RLIMIT_" + name.upper(), None)
    if lim is None:
        return False
    try:
        soft, hard = resource.getrlimit(lim)
        v = L[name] if hard == resource.RLIM_INFINITY else min(L[name], hard)
        resource.setrlimit(lim, (v, v))
        return True
    except (OSError, ValueError):
        return False
missed = [n for n in ("as", "cpu", "fsize", "nofile", "core") if not setlim(n)]
if getattr(resource, "RLIMIT_NPROC", None) is None:
    missed.append("nproc")
if missed:
    how.append("unbounded-" + ".".join(missed))
env = dict(A["env"], HOME=tmp, TMPDIR=tmp)
sys.stderr.write("PDF-SEPARATED " + "+".join(how) + "\n")
sys.stderr.flush()
p = None
def stop(*_):
    if p is not None:
        try:
            p.kill()
        except OSError:
            pass
    shutil.rmtree(tmp, ignore_errors=True)
    os._exit(143)
signal.signal(signal.SIGTERM, stop)
signal.signal(signal.SIGHUP, stop)
def last():
    if "nproc" not in missed:
        setlim("nproc")
rc = 127
try:
    p = subprocess.Popen([A["tool"]] + A["args"], cwd=tmp, env=env, close_fds=True, preexec_fn=last)
    try:
        rc = p.wait(timeout=A["timeout"])
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()
        rc = 124
except (OSError, subprocess.SubprocessError):
    rc = 127
finally:
    shutil.rmtree(tmp, ignore_errors=True)
sys.exit(rc if rc >= 0 else 128 - rc)
'''


# ── the tool and the account ─────────────────────────────────────────

def _safe(path: str) -> bool:
    """A file or folder only root or this user can change."""
    try:
        st = os.stat(path)
    except OSError:
        return False
    return st.st_uid in (0, os.geteuid()) and not st.st_mode & 0o022


def tool(dirs: tuple[str, ...] = TOOL_DIRS) -> str:
    """The real path of pdftotext in a system folder, a regular program
    that only root or this user can change (the file and its folder); ''
    when there is none."""
    for d in dirs:
        try:
            real = os.path.realpath(os.path.join(d, TOOL_NAME))
            st = os.stat(real)
        except OSError:
            continue
        if stat.S_ISREG(st.st_mode) and os.access(real, os.X_OK) and _safe(real) \
                and _safe(os.path.dirname(real)):
            return real
    return ""


def resident_python() -> str:
    """The interpreter the assistant account runs the program with: the
    system python3 (the owner's venv lives under the owner's home)."""
    for p in ("/usr/bin/python3", "/usr/local/bin/python3", "/opt/homebrew/bin/python3"):
        if os.path.exists(p):
            return p
    return "python3"


def _sudo() -> str:
    return SUDO if os.path.exists(SUDO) else "sudo"


def resident_user(tool_path: str) -> str:
    """The assistant account's name when the program may run as it: the
    account exists, is not this one, and the root-owned sudo policy lets
    this user run the program as it (list mode, which runs nothing as
    that account). '' when not."""
    import pwd
    try:
        import owner_trust
    except ModuleNotFoundError:
        from preprocessor import owner_trust
    user = owner_trust.resident_user()
    try:
        if pwd.getpwnam(user).pw_uid == os.geteuid():
            return ""
    except KeyError:
        return ""
    cmd = [_sudo(), "-n", "-l", "-u", user] + command(tool_path, 1, user=user)[4:]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=15, cwd="/", env=dict(ENV),
                           close_fds=True)
    except (OSError, subprocess.SubprocessError):
        return ""
    return user if r.returncode == 0 else ""


# ── the owner side ───────────────────────────────────────────────────

def _child():
    try:
        import pdf_child
    except ModuleNotFoundError:
        from preprocessor import pdf_child
    return pdf_child


def _seccomp_table() -> dict:
    pdf_child = _child()
    return {m: [tag, sorted(calls.values())] for m, (tag, calls) in pdf_child._ARCH.items()}


def _spec(tool_path: str, max_pages: int) -> str:
    return json.dumps({
        "tool": tool_path,
        "args": ["-q", "-nopgbrk", "-enc", "UTF-8", "-f", "1", "-l", str(max(1, int(max_pages))), "-", "-"],
        "limits": dict(LIMITS), "timeout": PROGRAM_TIMEOUT_S, "env": dict(ENV),
        "seccomp": _seccomp_table(),
    }, sort_keys=True)


def command(tool_path: str, max_pages: int, *, user: str = "") -> list[str]:
    """The child's command line: the program as this user, or through sudo
    as `user` with only ENV set (env -i)."""
    tail = ["-I", "-S", "-c", PROGRAM, _spec(tool_path, max_pages)]
    if user:
        return [_sudo(), "-n", "-u", user, "/usr/bin/env", "-i", *[f"{k}={v}" for k, v in ENV.items()],
                resident_python(), *tail]
    return [sys.executable or "/usr/bin/python3", *tail]


def _stop(p) -> None:
    """End the child's process group: TERM (sudo passes it on to the
    program, which ends pdftotext and removes its folder), then KILL."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(p.pid, sig)
        except OSError:
            try:
                p.send_signal(sig)
            except OSError:
                pass
        try:
            p.wait(timeout=2)
            return
        except subprocess.TimeoutExpired:
            continue


def _wait(p, timeout: float, watch, every: float) -> str:
    """Wait for the child up to `timeout`: '' when it ended, "timeout"
    when the time ran out. With `watch`, ask it every `every` seconds
    while the child runs; a non-empty answer ends the wait and is the
    problem."""
    if watch is None:
        try:
            p.wait(timeout=timeout)
            return ""
        except subprocess.TimeoutExpired:
            return "timeout"
    deadline = time.monotonic() + timeout
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            return "timeout"
        try:
            p.wait(timeout=min(every, left))
            return ""
        except subprocess.TimeoutExpired:
            pass
        why = watch(p.pid)
        if why:
            return str(why)


def run_capped(cmd: list[str], *, input: bytes, timeout: float, cap: int, env: dict,
               cwd: str = "/", close_fds: bool = True, start_new_session: bool = True,
               err_cap: int = MAX_ERR_BYTES, watch=None, watch_every: float = 0.1):
    """Run `cmd` with `input` on its stdin and pipes only. Its stdout is
    taken up to `cap` bytes: one byte more ends the child (`problem`
    "flood"), as does the end of `timeout` ("timeout"); stderr is kept up
    to `err_cap`. `watch`, when given, is asked with the child's pid every
    `watch_every` seconds while it runs; a non-empty answer ends the child
    and is the problem. Returns returncode, stdout, stderr and problem (''
    for a clean run, "start: <kind>" for a child that did not start)."""
    try:
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, cwd=cwd, env=env, close_fds=close_fds,
                             start_new_session=start_new_session)
    except (OSError, subprocess.SubprocessError) as e:
        return SimpleNamespace(returncode=None, stdout=b"", stderr=b"", problem=f"start: {type(e).__name__}")
    out, err = bytearray(), bytearray()
    flood = threading.Event()

    def feed():
        try:
            p.stdin.write(input)
        except (OSError, ValueError):
            pass
        finally:
            try:
                p.stdin.close()
            except (OSError, ValueError):
                pass

    def take(stream, buf, limit, is_out):
        try:
            while True:
                chunk = stream.read1(65536)
                if not chunk:
                    return
                if len(buf) <= limit:
                    buf.extend(chunk[:limit + 1 - len(buf)])
                if is_out and len(buf) > limit:
                    flood.set()
                    _stop(p)
                    return
        except (OSError, ValueError):
            return

    threads = [threading.Thread(target=feed, daemon=True),
               threading.Thread(target=take, args=(p.stdout, out, cap, True), daemon=True),
               threading.Thread(target=take, args=(p.stderr, err, err_cap, False), daemon=True)]
    for t in threads:
        t.start()
    problem = _wait(p, timeout, watch, watch_every)
    if problem:
        _stop(p)
    for t in threads:
        t.join(timeout=5)
    # A pipe a process outside the group still holds (sudo's child, which
    # its own time bound ends) stays with its reader: closing it under a
    # blocked read would wait for that read.
    if not any(t.is_alive() for t in threads[1:]):
        for s in (p.stdout, p.stderr):
            try:
                s.close()
            except (OSError, ValueError):
                pass
    if flood.is_set():
        problem = "flood"
    return SimpleNamespace(returncode=p.returncode, stdout=bytes(out[:cap + 1]), stderr=bytes(err[:err_cap]),
                           problem=problem)


def how_of(err: bytes) -> str:
    """What held, from the program's first stderr line; '' when that line
    is not the program's mark."""
    first = (err or b"").split(b"\n", 1)[0].decode("ascii", "replace")
    if not first.startswith(HOW_MARK):
        return ""
    how = first[len(HOW_MARK):]
    return how if _HOW.fullmatch(how) else ""


def clean(raw: bytes) -> str:
    """The tool's output as untrusted text: UTF-8 with replacement, page
    breaks as line breaks, no other control character but tab."""
    text = raw.decode("utf-8", "replace").replace("\f", "\n").replace("\r", "\n")
    return _CONTROLS.sub("", text)


def read(pdf_bytes: bytes, max_pages: int, *, tool_path: str, user: str = "",
         runner=None) -> tuple[str, str, str]:
    """(text, status, how) of a PDF read by `tool_path` in the separated
    child, as this user or through sudo as `user`. The status is
    pdf_utils's: "ok", "empty" or "failed: <why>"."""
    if not tool_path:
        return "", "failed: no pdftotext on this computer", ""
    child = _child()
    watch = ({"watch": child.memory_watch(), "watch_every": child.WATCH_EVERY_S}
             if child._watch_here() else {})
    r = (runner or run_capped)(command(tool_path, max_pages, user=user), input=bytes(pdf_bytes),
                               timeout=TIMEOUT_S, cap=MAX_TEXT_BYTES, env=dict(ENV), **watch)
    how = how_of(r.stderr)
    if watch:
        how = child.with_watch(how)
    if r.problem == "memory":
        return "", child.MEMORY_FAILED, how
    if r.problem == "timeout" or r.returncode == TIMED_OUT:
        return "", f"failed: the PDF reader ran past its time ({TIMEOUT_S} s)", how
    if r.problem == "flood" or len(r.stdout) > MAX_TEXT_BYTES:
        return "", f"failed: the PDF reader's text ran past {MAX_TEXT_BYTES} bytes", how
    if r.problem:
        return "", f"failed: the PDF reader did not start ({r.problem})", how
    if not how:
        return "", "failed: the separated PDF reader gave no valid answer", ""
    if r.returncode != 0:
        rc = r.returncode
        why = f"stopped by signal {rc - 128}" if isinstance(rc, int) and rc > 128 else f"exit {rc}"
        return "", f"failed: pdftotext could not read the PDF ({why})", how
    text = clean(r.stdout)
    return text, ("ok" if text.strip() else "empty"), how


def probe(user: str = "", runner=None) -> str:
    """What holds for the separated child here: the program run with
    /usr/bin/true for pdftotext and no PDF. '' when it gave no answer."""
    stand_in = next((p for p in ("/usr/bin/true", "/bin/true") if os.path.exists(p)), "")
    if not stand_in:
        return ""
    r = (runner or run_capped)(command(stand_in, 1, user=user), input=b"", timeout=TIMEOUT_S,
                               cap=1024, env=dict(ENV))
    if r.returncode != 0 or r.problem:
        return ""
    how = how_of(r.stderr)
    return _child().with_watch(how) if how and _child()._watch_here() else how
