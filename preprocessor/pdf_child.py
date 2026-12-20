#!/usr/bin/env python3
"""A sender's PDF, read in a confined child of an owner process.

The mail extraction (mail_privacy.attachments_of, which `mail_actions.py
ask` and a sealed read's inline extraction run too) and the preprocessor's
attachment hints read the text of a sender's PDF in owner processes, where
the mail tokens and the route to the mail gate are. They read kept mail,
whose files never go to the resident, so the read cannot move to the
resident as `read-attachment` and `scan-attachments` did. It moves to a
child instead: the owner process hands the bytes to it on its stdin and
takes back only text, checked as data (`extract`). pdf_utils sends every
read of an owner process here.

The child, before it reads a byte:

- has an empty environment, `/` as its directory and no descriptor but
  its three pipes, so no token, key or path an owner variable names;
- bounds itself: address space, CPU time, open files, no file it may
  grow, no core;
- on Linux, confines itself with what the kernel offers any user, with
  no install step: no_new_privs; a Landlock domain in which it may read
  only the system's programs and libraries, the Python install, the
  reader's packages and this folder, and write nothing (so never the
  owner's home, the owner-private folder, the EA tree or a token file),
  with no TCP and, where the kernel has them, no signal or abstract
  socket outside it; and a seccomp filter that refuses every new socket
  (no network, no Unix socket to the mail gate) and io_uring;
- on macOS, runs under sandbox-exec with a profile that denies by
  default, reads the same places and denies the network.

It answers one line, `PDFTEXT-OK <json>`, then the text: the status
pdf_utils gives, the text's length in bytes and how it was confined. The
owner takes the text only from a clean exit with that frame, at the
length it names, as UTF-8 and at most MAX_TEXT_BYTES; anything else is a
failed read, never text. Where the platform offers no confinement (a
kernel without Landlock, an unknown architecture for the filter, a Mac
without sandbox-exec) the child still runs bounded with an empty
environment and says so; the owner process logs that once
(docs/SECURITY.md, "Mail attachments").

    python3 -I -B pdf_child.py --child <max pages>     (the child; bytes on stdin)
    python3 pdf_child.py --check                       (how a child here is confined)
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

CHILD_FLAG = "--child"
FRAME = b"PDFTEXT-OK "
TIMEOUT_S = 60
MAX_TEXT_BYTES = 4_000_000
MAX_INPUT_BYTES = 64_000_000
MEMORY_BYTES = 1 << 30
CPU_SECONDS = 60
OPEN_FILES = 64
ENV = {"PATH": "/usr/local/bin:/usr/bin:/bin:/opt/homebrew/bin", "LANG": "C.UTF-8",
       "LC_ALL": "C.UTF-8"}
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
_CONFINED = re.compile(r"[a-z0-9+.:-]{1,80}")
_NOTED: set[str] = set()


# ── the owner side ───────────────────────────────────────────────────

def _home() -> str:
    import pwd
    try:
        return os.path.realpath(pwd.getpwuid(os.geteuid()).pw_dir)
    except (KeyError, OSError):
        return "/"


def _python_dirs(with_path: bool = False) -> list[str]:
    """The folders the child's Python reads from: the install, the venv,
    their package folders and this folder (and, in the child, every entry
    of its own isolated sys.path). Never `/` or a folder that holds the
    home folder: the owner's home, the private folder and the EA tree stay
    out."""
    import sysconfig
    dirs = {sys.prefix, sys.base_prefix, sys.exec_prefix, sys.base_exec_prefix, str(HERE)}
    for key in ("stdlib", "platstdlib", "purelib", "platlib"):
        try:
            dirs.add(sysconfig.get_path(key) or "")
        except KeyError:
            pass
    if with_path:
        dirs.update(sys.path)
    home = _home()
    out = []
    for d in sorted(p for p in dirs if p and os.path.isabs(p)):
        try:
            real = os.path.realpath(d)
        except (OSError, ValueError):
            continue
        if real == "/" or home == real or home.startswith(real.rstrip("/") + "/"):
            continue
        if os.path.exists(real) and real not in out:
            out.append(real)
    return out


# Homebrew's prefixes (Apple silicon, Intel). Each holds programs and
# libraries, which the child reads, and, in var/ and etc/, the data and the
# settings of the services Homebrew runs for the owner (a database, an
# agent's token), which it never reads: on Linux /etc is read only for the
# files _read_paths names. Its fonts and poppler settings stay readable, as
# /etc/fonts and /etc/poppler are on Linux.
BREW_PREFIXES = ("/opt/homebrew", "/usr/local")
BREW_PRIVATE = ("var", "etc")
BREW_ETC_READ = ("fonts", "poppler")


def _sbpl(paths: list[str], brew_prefixes: tuple[str, ...] = BREW_PREFIXES) -> str:
    """The macOS sandbox profile: deny by default, read the system and the
    Python folders, run programs from them, no network. Of a Homebrew
    prefix, var/ and etc/ stay out (but etc/fonts and etc/poppler). A later
    rule wins over an earlier one, so the denials follow the grants."""
    def q(p: str) -> str:
        return '"' + p.replace("\\", "\\\\").replace('"', '\\"') + '"'
    system = ["/usr", "/bin", "/System", "/Library/Frameworks", *brew_prefixes,
              "/private/etc", "/private/var/db/dyld", "/private/var/db/timezone"]
    subpaths = " ".join(f"(subpath {q(p)})" for p in system + paths)
    private = " ".join(f"(subpath {q(f'{b}/{d}')})" for b in brew_prefixes for d in BREW_PRIVATE)
    etc_read = " ".join(f"(subpath {q(f'{b}/etc/{d}')})" for b in brew_prefixes for d in BREW_ETC_READ)
    return ("(version 1)\n(deny default)\n"
            "(allow process-fork)\n"
            f"(allow process-exec {subpaths})\n"
            f"(allow file-read* {subpaths} (literal \"/dev/null\") (literal \"/dev/urandom\") "
            "(literal \"/dev/random\") (literal \"/\"))\n"
            f"(deny process-exec file-read* {private})\n"
            f"(allow file-read* {etc_read})\n"
            "(allow file-read-metadata)\n"
            "(allow file-write-data (literal \"/dev/null\"))\n"
            "(allow sysctl-read)\n"
            "(allow signal (target self))\n"
            "(deny network*)\n")


def command(max_pages: int) -> list[str]:
    """The child's command line."""
    argv = [sys.executable or "/usr/bin/python3", "-I", "-B", str(Path(__file__).resolve()), CHILD_FLAG,
            str(max(1, int(max_pages)))]
    if sys.platform == "darwin" and os.path.exists(SANDBOX_EXEC):
        return [SANDBOX_EXEC, "-p", _sbpl(_python_dirs())] + argv
    return argv


def _note(confined: str) -> None:
    """One stderr line per process when a child ran with less than the
    full confinement (a limit the platform refused is not named here)."""
    if confined.startswith(("landlock-", "sandbox-exec")) and "no-" not in confined:
        return
    if confined in _NOTED:
        return
    _NOTED.add(confined)
    print(f"pdf_child: the PDF reader ran bounded but not fully confined here ({confined}); "
          "see docs/SECURITY.md, Mail attachments", file=sys.stderr)


def _unframe(out: bytes):
    """(status, text, confined) from a clean child answer, else None."""
    if not out.startswith(FRAME):
        return None
    head, sep, body = out[len(FRAME):].partition(b"\n")
    if not sep or len(head) > 2000:
        return None
    try:
        meta = json.loads(head.decode("ascii"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(meta, dict) or set(meta) != {"status", "bytes", "confined"}:
        return None
    status, size, confined = meta["status"], meta["bytes"], meta["confined"]
    if not (isinstance(status, str) and isinstance(size, int) and isinstance(confined, str)):
        return None
    if not (status in ("ok", "empty", "no_extractor")
            or (status.startswith("failed: ") and len(status) <= 400 and status.isprintable())):
        return None
    if not _CONFINED.fullmatch(confined) or size != len(body) or size > MAX_TEXT_BYTES:
        return None
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if (status == "ok") != bool(text.strip()):
        return None
    return status, text, confined


def _said(err: bytes) -> str:
    """The child's last stderr line, as plain printable text."""
    lines = [ln for ln in (err or b"")[-600:].decode("utf-8", "replace").splitlines() if ln.strip()]
    return re.sub(r"[^\x20-\x7e]", "?", lines[-1])[:200] if lines else ""


def extract(pdf_bytes: bytes, max_pages: int = 10, *, runner=None) -> tuple[str, str]:
    """(text, status) of a PDF, as pdf_utils.extract_text_from_pdf gives
    them, read in the confined child. Any answer but a clean frame is
    ("", "failed: ..."): no text from a child that did not answer as one."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or len(pdf_bytes) > MAX_INPUT_BYTES:
        return "", "failed: the PDF is too large to read"
    try:
        p = (runner or subprocess.run)(
            command(max_pages), input=bytes(pdf_bytes), capture_output=True,
            timeout=TIMEOUT_S, cwd="/", env=dict(ENV), close_fds=True, start_new_session=True)
    except subprocess.TimeoutExpired:
        return "", f"failed: the PDF reader ran past {TIMEOUT_S} s"
    except (OSError, subprocess.SubprocessError) as e:
        return "", f"failed: the PDF reader did not start ({type(e).__name__})"
    reply = _unframe(p.stdout or b"") if p.returncode == 0 else None
    if reply is None:
        why = _said(p.stderr) or f"exit {p.returncode}"
        return "", f"failed: the PDF reader gave no valid answer ({why})"
    status, text, confined = reply
    _note(confined)
    said = _said(p.stderr)
    if status != "ok" and said:
        print(f"  {said}", file=sys.stderr)
    return text, status


# ── the child ────────────────────────────────────────────────────────

def _bound() -> list[str]:
    """Resource limits; what could not be set is named."""
    import resource
    import signal
    missed = []
    # A write past the file size limit fails with EFBIG instead of killing.
    try:
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    except (AttributeError, OSError, ValueError):
        pass
    for name, value in (("RLIMIT_AS", MEMORY_BYTES), ("RLIMIT_CPU", CPU_SECONDS),
                        ("RLIMIT_NOFILE", OPEN_FILES), ("RLIMIT_FSIZE", 0), ("RLIMIT_CORE", 0)):
        lim = getattr(resource, name, None)
        if lim is None:
            missed.append(name)
            continue
        try:
            soft, hard = resource.getrlimit(lim)
            new = value if hard == resource.RLIM_INFINITY else min(value, hard)
            resource.setrlimit(lim, (new, new))
        except (OSError, ValueError):
            # macOS refuses some address-space limits; the rest still hold.
            missed.append(name)
    return missed


# Landlock (linux/landlock.h). The system calls share one number on every
# architecture.
_LL_CREATE, _LL_ADD, _LL_RESTRICT = 444, 445, 446
_LL_VERSION = 1
_LL_PATH_BENEATH = 1
_FS_EXECUTE, _FS_READ_FILE, _FS_READ_DIR = 1 << 0, 1 << 2, 1 << 3
_NET_BIND_TCP, _NET_CONNECT_TCP = 1 << 0, 1 << 1
_SCOPE_ABSTRACT_UNIX, _SCOPE_SIGNAL = 1 << 0, 1 << 1
_PR_SET_NO_NEW_PRIVS = 38
_PR_SET_SECCOMP, _SECCOMP_MODE_FILTER = 22, 2


def _fs_rights(abi: int) -> int:
    """Every file system right this kernel's Landlock knows: each one is
    denied unless a rule grants it."""
    rights = (1 << 13) - 1
    if abi >= 2:
        rights |= 1 << 13      # REFER
    if abi >= 3:
        rights |= 1 << 14      # TRUNCATE
    if abi >= 5:
        rights |= 1 << 15      # IOCTL_DEV
    return rights


def _read_paths() -> list[tuple[str, bool]]:
    """(path, may run programs there) the child may read."""
    out = [(p, True) for p in ("/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32")]
    out += [(p, False) for p in ("/etc/ld.so.cache", "/etc/ld.so.conf", "/etc/ld.so.conf.d",
                                 "/etc/fonts", "/etc/localtime", "/etc/poppler",
                                 "/dev/null", "/dev/urandom")]
    out += [(p, True) for p in _python_dirs(with_path=True)]
    return out


def _landlock() -> str:
    """Confine this process with Landlock; the domain's name, or why not."""
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    abi = libc.syscall(_LL_CREATE, None, ctypes.c_size_t(0), ctypes.c_uint32(_LL_VERSION))
    if abi < 1:
        return "no-landlock"

    class Ruleset(ctypes.Structure):
        _fields_ = [("fs", ctypes.c_uint64), ("net", ctypes.c_uint64), ("scoped", ctypes.c_uint64)]

    class PathBeneath(ctypes.Structure):
        _pack_ = 1
        _fields_ = [("allowed", ctypes.c_uint64), ("fd", ctypes.c_int32)]

    fs = _fs_rights(abi)
    attr = Ruleset(fs, 0, 0)
    size = 8
    if abi >= 4:
        attr.net, size = _NET_BIND_TCP | _NET_CONNECT_TCP, 16
    if abi >= 6:
        attr.scoped, size = _SCOPE_ABSTRACT_UNIX | _SCOPE_SIGNAL, 24
    rfd = libc.syscall(_LL_CREATE, ctypes.byref(attr), ctypes.c_size_t(size), ctypes.c_uint32(0))
    if rfd < 0:
        return "no-landlock"
    try:
        o_path = getattr(os, "O_PATH", 0o10000000)
        for path, run in _read_paths():
            try:
                fd = os.open(path, o_path | os.O_CLOEXEC)
            except OSError:
                continue
            try:
                is_dir = os.path.isdir(path)
                allowed = _FS_READ_FILE | (_FS_READ_DIR if is_dir else 0) | (_FS_EXECUTE if run else 0)
                rule = PathBeneath(allowed & fs, fd)
                libc.syscall(_LL_ADD, ctypes.c_int(rfd), ctypes.c_int(_LL_PATH_BENEATH),
                             ctypes.byref(rule), ctypes.c_uint32(0))
            finally:
                os.close(fd)
        if libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
            return "no-landlock"
        if libc.syscall(_LL_RESTRICT, ctypes.c_int(rfd), ctypes.c_uint32(0)) != 0:
            return "no-landlock"
    finally:
        os.close(rfd)
    return f"landlock-{abi}"


# seccomp: the architecture's audit tag, then the system calls refused.
_ARCH = {"x86_64": (0xC000003E, {"socket": 41, "io_uring_setup": 425, "shmget": 29,
                                 "msgget": 68, "semget": 64}),
         "aarch64": (0xC00000B7, {"socket": 198, "io_uring_setup": 425, "shmget": 194,
                                  "msgget": 186, "semget": 190})}


def _seccomp() -> str:
    """Refuse every new socket, io_uring and System V IPC in this process
    and its children; the filter's name, or why not."""
    import ctypes
    machine = os.uname().machine
    if machine not in _ARCH:
        return "no-seccomp"
    arch, calls = _ARCH[machine]

    class Filter(ctypes.Structure):
        _fields_ = [("code", ctypes.c_uint16), ("jt", ctypes.c_uint8), ("jf", ctypes.c_uint8),
                    ("k", ctypes.c_uint32)]

    class Prog(ctypes.Structure):
        _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.POINTER(Filter))]

    ld, jeq, jge, ret = 0x20, 0x15, 0x35, 0x06
    kill, allow, refuse = 0x80000000, 0x7FFF0000, 0x00050000 | 13   # ERRNO(EACCES)
    prog = [(ld, 0, 0, 4), (jeq, 1, 0, arch), (ret, 0, 0, kill), (ld, 0, 0, 0)]
    if machine == "x86_64":
        prog += [(jge, 0, 1, 0x40000000), (ret, 0, 0, kill)]      # the x32 calls
    for nr in calls.values():
        prog += [(jeq, 0, 1, nr), (ret, 0, 0, refuse)]
    prog.append((ret, 0, 0, allow))
    arr = (Filter * len(prog))(*[Filter(*f) for f in prog])
    fprog = Prog(len(prog), ctypes.cast(arr, ctypes.POINTER(Filter)))
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        return "no-seccomp"
    if libc.prctl(_PR_SET_SECCOMP, _SECCOMP_MODE_FILTER, ctypes.byref(fprog), 0, 0) != 0:
        return "no-seccomp"
    return "seccomp"


def confine() -> str:
    """Bound and confine this process; how, as one word."""
    missed = _bound()
    if sys.platform.startswith("linux"):
        try:
            parts = [_landlock()]
        except Exception:
            parts = ["no-landlock"]
        try:
            parts.append(_seccomp())
        except Exception:
            parts.append("no-seccomp")
    elif sys.platform == "darwin":
        # sandbox-exec confined this process before Python started.
        parts = ["sandbox-exec" if _sandboxed_darwin() else "no-sandbox-exec"]
    else:
        parts = ["no-sandbox"]
    if missed:
        parts.append("unbounded-" + ".".join(m.lower().replace("rlimit_", "") for m in missed))
    return "+".join(parts)


def _sandboxed_darwin() -> bool:
    """True when this process runs under a sandbox profile (macOS)."""
    import ctypes
    try:
        libsys = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        return bool(libsys.sandbox_check(os.getpid(), None, 0))
    except (OSError, AttributeError):
        return False


def child(max_pages: int) -> int:
    """Read the PDF on stdin and answer with its text, once confined."""
    import pdf_utils
    pdf_utils.load_readers()
    confined = confine()
    data = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
    if len(data) > MAX_INPUT_BYTES:
        print("the PDF is too large to read", file=sys.stderr)
        return 2
    text, status = pdf_utils.extract_here(data, max_pages)
    raw = (text or "").encode("utf-8", "replace")
    if len(raw) > MAX_TEXT_BYTES:
        raw = raw[:MAX_TEXT_BYTES].decode("utf-8", "ignore").encode("utf-8")
    if status == pdf_utils.OK and not raw.strip():
        status = pdf_utils.EMPTY
    status = "".join(c if c.isprintable() else "?" for c in str(status))[:400]
    head = json.dumps({"status": status, "bytes": len(raw), "confined": confined})
    sys.stdout.buffer.write(FRAME + head.encode("ascii") + b"\n" + raw)
    sys.stdout.buffer.flush()
    return 0


def main(argv: list[str]) -> int:
    if len(argv) == 2 and argv[0] == CHILD_FLAG and argv[1].isdigit():
        sys.path.insert(0, str(HERE))
        return child(int(argv[1]))
    if argv == ["--check"]:
        probe = subprocess.run(command(1)[:-2] + ["--confined"], capture_output=True, text=True,
                               timeout=TIMEOUT_S, cwd="/", env=dict(ENV))
        print(probe.stdout.strip() or probe.stderr.strip())
        return probe.returncode
    if argv == ["--confined"]:
        sys.path.insert(0, str(HERE))
        print(confine())
        return 0
    print("\n".join(ln.strip() for ln in __doc__.strip().splitlines()[-2:]), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
