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
  grow, no core; macOS refuses the address-space limit, so there the
  owner watches the child's memory and ends it past the same bound
  (memory_watch);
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
length it names, as UTF-8, at most MAX_TEXT_BYTES and from a child that
says it is fully confined; anything else is a failed read, never text. A
child that cannot confine itself fully reads nothing.

The level an owner process reads at is chosen once per process, before
a byte of mail leaves it (`choose`), by a probe child that confines
itself and reads no PDF:

  sandboxed   the probe is fully confined (Landlock and seccomp; macOS:
              sandbox-exec): the confined child above reads;
  separated   it is not, and pdftotext is installed: pdftotext reads in a
              separated, limited child (pdf_fallback.py), as the
              assistant account for a file the keep gate would hand that
              account, else as the owner;
  not-read    neither: no PDF text is read, and each read says so
              (pdf_utils.NOT_READ, "the PDF was not read on this
              computer").

Any error in the choice is not-read. A level below sandboxed is logged
once per process, and every level used is recorded in the owner-private
folder (RECORD) for the status light; `--check` and the doctor print the
level (docs/security-model.md, "Mail attachments").

    python3 -I -B pdf_child.py --child <max pages>     (the child; bytes on stdin)
    python3 pdf_child.py --check                       (the level this computer reads at)
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent

CHILD_FLAG = "--child"
FRAME = b"PDFTEXT-OK "
TIMEOUT_S = 60
PROBE_TIMEOUT_S = 30
MAX_TEXT_BYTES = 4_000_000
MAX_FRAME_BYTES = MAX_TEXT_BYTES + 2100
MAX_INPUT_BYTES = 64_000_000
MEMORY_BYTES = 1 << 30
MEMORY_FAILED = "failed: the PDF reader went past its memory bound"
WATCH_EVERY_S = 0.1
CPU_SECONDS = 60
OPEN_FILES = 64
ENV = {"PATH": "/usr/local/bin:/usr/bin:/bin:/opt/homebrew/bin", "LANG": "C.UTF-8",
       "LC_ALL": "C.UTF-8"}
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
_CONFINED = re.compile(r"[a-z0-9+.:-]{1,80}")

SANDBOXED, SEPARATED, NOT_READ = "sandboxed", "separated", "not-read"
LEVELS = (SANDBOXED, SEPARATED, NOT_READ)
RECORD = "pdf-reader.json"
RECORD_AGAIN_S = 3600
_CHOICE: dict | None = None
_CHOICE_AT = 0.0
CHOICE_TTL_S = 3600
_USED: set = set()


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


# macOS: inside the mail mediator's sandbox (deploy/macos/mediator-sandbox.sh)
# no process may apply a sandbox of its own, so sandbox-exec cannot start the
# child there. The root-owned wrapper install-services.sh writes starts it
# instead, under this same profile (written beside it): the owner runs it
# through sudo, the one program the mediator's sandbox starts outside itself,
# and it takes a page count or --confined and nothing else.
PDF_READ_WRAPPER = "/usr/local/libexec/ea-pdf-read"
# The folders of the live tree's releases (scripts/update.py), which the
# wrapper's profile reads beside the Python folders, so a release swap keeps
# the child's own code readable.
LIVE_DIRS = ("/opt/ea-system", "/opt/ea-system.releases")


def _wrapped() -> bool:
    """Whether this process starts the child through PDF_READ_WRAPPER: on
    macOS, inside a sandbox, with the wrapper installed."""
    return sys.platform == "darwin" and os.path.exists(PDF_READ_WRAPPER) and _sandboxed_darwin()


def command(max_pages: int, confined: bool = False) -> list[str]:
    """The child's command line (with `confined`, the level probe's)."""
    last = ["--confined"] if confined else [CHILD_FLAG, str(max(1, int(max_pages)))]
    if _wrapped():
        import pwd
        me = pwd.getpwuid(os.geteuid()).pw_name
        return ["/usr/bin/sudo", "-n", "-u", me, PDF_READ_WRAPPER, last[-1]]
    argv = [sys.executable or "/usr/bin/python3", "-I", "-B", str(Path(__file__).resolve())] + last
    if sys.platform == "darwin" and os.path.exists(SANDBOX_EXEC):
        return [SANDBOX_EXEC, "-p", _sbpl(_python_dirs())] + argv
    return argv


def full(confined: str) -> bool:
    """Whether a child's confinement word is the whole sandbox: Landlock
    and seccomp (Linux) or sandbox-exec (macOS), nothing refused. A limit
    the platform refused (`unbounded-as` on macOS) leaves the sandbox
    whole: the child still reads no owner file and opens no socket."""
    parts = str(confined or "").split("+")
    if any(p.startswith("no-") for p in parts):
        return False
    linux = any(re.fullmatch(r"landlock-\d{1,3}", p) for p in parts) and "seccomp" in parts
    return linux or "sandbox-exec" in parts


# ── the memory watch (macOS) ─────────────────────────────────────────
#
# macOS refuses the address-space limit: setrlimit(RLIMIT_AS), an alias of
# RLIMIT_RSS there, and setrlimit(RLIMIT_DATA) both fail. So on macOS the
# owner bounds the child's memory itself: every WATCH_EVERY_S while the
# child runs it adds up the memory of the child's process group (the child
# and any program it started, pdftotext included) and ends the group past
# MEMORY_BYTES, and the read fails (MEMORY_FAILED). A process's memory is
# the larger of its resident size and its physical footprint; the footprint
# counts the pages macOS compresses, which the resident size leaves out.
# libproc (proc_listpids, proc_pid_rusage, in libSystem) reads a process of
# the same user with no privilege; `ps -o rss=` for the child alone is the
# fallback. The bound is the watch's interval late at most. Linux keeps
# RLIMIT_AS, which the kernel holds.

_LIBSYSTEM = "/usr/lib/libSystem.B.dylib"
_PROC_PGRP_ONLY = 2
_RUSAGE_INFO_V0 = 0
_RUSAGE_FIELDS = ("user_time", "system_time", "pkg_idle_wkups", "interrupt_wkups", "pageins",
                  "wired_size", "resident_size", "phys_footprint", "proc_start_abstime",
                  "proc_exit_abstime")


def _libsystem():
    import ctypes
    return ctypes.CDLL(_LIBSYSTEM, use_errno=True)


def process_memory(pid: int) -> int | None:
    """One process's memory in bytes (the larger of its resident size and
    its physical footprint), or None where libproc cannot read it."""
    import ctypes

    class RusageInfoV0(ctypes.Structure):
        _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [(n, ctypes.c_uint64) for n in _RUSAGE_FIELDS]
    try:
        info = RusageInfoV0()
        if _libsystem().proc_pid_rusage(ctypes.c_int(int(pid)), ctypes.c_int(_RUSAGE_INFO_V0),
                                        ctypes.byref(info)) != 0:
            return None
    except (OSError, AttributeError, ValueError, TypeError):
        return None
    return max(int(info.resident_size), int(info.phys_footprint))


def group_pids(pgid: int) -> list[int]:
    """The processes of the process group `pgid` (libproc), else the
    leader alone."""
    import ctypes
    try:
        lib = _libsystem()
        need = lib.proc_listpids(ctypes.c_uint32(_PROC_PGRP_ONLY), ctypes.c_uint32(int(pgid)), None, 0)
        if need <= 0:
            return [int(pgid)]
        buf = (ctypes.c_int * (need // ctypes.sizeof(ctypes.c_int) + 32))()
        got = lib.proc_listpids(ctypes.c_uint32(_PROC_PGRP_ONLY), ctypes.c_uint32(int(pgid)), buf,
                                ctypes.sizeof(buf))
    except (OSError, AttributeError, ValueError, TypeError):
        return [int(pgid)]
    pids = [p for p in buf[:max(0, got) // ctypes.sizeof(ctypes.c_int)] if p > 0]
    return pids or [int(pgid)]


def _ps_memory(pid: int) -> int | None:
    try:
        r = subprocess.run(["/bin/ps", "-o", "rss=", "-p", str(int(pid))], capture_output=True,
                           text=True, timeout=5, env={"PATH": "/usr/bin:/bin"})
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    kib = r.stdout.strip()
    return int(kib) * 1024 if r.returncode == 0 and kib.isdigit() else None


def group_memory(pgid: int) -> int | None:
    """The memory in bytes of the process group `pgid`: the sum over the
    processes, each read by libproc, else by ps (another user's process);
    None when none is read."""
    seen = []
    for pid in group_pids(pgid):
        used = process_memory(pid)
        if used is None:
            # libproc reads no other user's process (the separated reader
            # as the assistant account); ps reads it.
            used = _ps_memory(pid)
        if used is not None:
            seen.append(used)
    return sum(seen) if seen else None


def memory_watch(bound: int | None = None, reader=None):
    """The watch read_sandboxed hands pdf_fallback.run_capped: "memory"
    once the group the child leads holds more than `bound` bytes
    (MEMORY_BYTES), else ''."""
    limit = MEMORY_BYTES if bound is None else int(bound)
    read = reader or group_memory

    def check(pid: int) -> str:
        used = read(pid)
        return "memory" if used is not None and used > limit else ""
    return check


def watches_memory() -> bool:
    """Whether the owner bounds the child's memory by watching it: on
    macOS, where the kernel refuses the limit, when this process can read
    its own memory that way."""
    return sys.platform == "darwin" and (process_memory(os.getpid()) is not None
                                         or _ps_memory(os.getpid()) is not None)


def _watch_here() -> bool:
    """Whether read_sandboxed watches the child's memory: on macOS, where
    the kernel holds no address-space limit."""
    return sys.platform == "darwin"


def with_watch(confined: str) -> str:
    """The child's confinement word as the owner reads with it: an
    address-space limit the platform refused (`unbounded-as`) is held by
    the owner's watch (`rss-watch`)."""
    out, held = [], False
    for part in str(confined or "").split("+"):
        if part.startswith("unbounded-"):
            names = part[len("unbounded-"):].split(".")
            held = held or "as" in names
            names = [n for n in names if n != "as"]
            if names:
                out.append("unbounded-" + ".".join(names))
        elif part:
            out.append(part)
    return "+".join(out + (["rss-watch"] if held else []))


class ProbeError(RuntimeError):
    pass


def _probe() -> str:
    """How a child confines itself here: a child started as the reader is,
    which confines itself, answers its confinement word and reads no PDF.
    ProbeError when it gives no clean answer."""
    try:
        r = subprocess.run(command(1, confined=True), capture_output=True, timeout=PROBE_TIMEOUT_S,
                           cwd="/", env=dict(ENV), close_fds=True, start_new_session=True)
    except subprocess.TimeoutExpired:
        raise ProbeError(f"the sandbox check ran past {PROBE_TIMEOUT_S} s") from None
    except OSError as e:
        raise ProbeError(f"the sandbox check did not start ({type(e).__name__})") from None
    word = (r.stdout or b"").decode("ascii", "replace").strip()
    if r.returncode != 0 or not _CONFINED.fullmatch(word):
        raise ProbeError(f"the sandbox check gave no valid answer ({_said(r.stderr) or f'exit {r.returncode}'})")
    return word


def _fallback():
    try:
        import pdf_fallback
    except ModuleNotFoundError:
        from preprocessor import pdf_fallback
    return pdf_fallback


def _pdf_utils():
    try:
        import pdf_utils
    except ModuleNotFoundError:
        from preprocessor import pdf_utils
    return pdf_utils


def _choose() -> dict:
    confined = _probe()
    if watches_memory():
        confined = with_watch(confined)
    if full(confined):
        return {"level": SANDBOXED, "confined": confined, "tool": "", "user": "", "why": ""}
    fb = _fallback()
    tool = fb.tool()
    if not tool:
        return {"level": NOT_READ, "confined": confined, "tool": "", "user": "",
                "why": "no sandbox here and no pdftotext"}
    return {"level": SEPARATED, "confined": confined, "tool": tool, "user": fb.resident_user(tool),
            "why": "no sandbox here"}


def choose(*, refresh: bool = False) -> dict:
    """The level this process reads at, chosen before a byte of mail leaves
    it, once per process and again after CHOICE_TTL_S (a long-running
    process sees a host that changed): {"level", "confined", "tool",
    "user", "why"}. `user` is the assistant account the separated child
    may run as ('' for none). Any error in the choice is NOT_READ: no PDF
    is read."""
    global _CHOICE, _CHOICE_AT
    if _CHOICE is not None and not refresh and time.monotonic() - _CHOICE_AT < CHOICE_TTL_S:
        return _CHOICE
    try:
        c = _choose()
        if c.get("level") not in LEVELS:
            raise ValueError("no such level")
    except Exception as e:
        why = str(e) if isinstance(e, ProbeError) else f"the level could not be chosen ({type(e).__name__})"
        c = {"level": NOT_READ, "confined": "", "tool": "", "user": "", "why": why}
    _CHOICE, _CHOICE_AT = c, time.monotonic()
    return c


def describe(c: dict, how: str = "") -> str:
    """The level in one line, as `--check` and the doctor print it."""
    level = c.get("level")
    if level == SANDBOXED:
        return f"sandboxed ({c.get('confined')})"
    if level == SEPARATED:
        who = (f"as the assistant account ({c['user']}) for a file it may hold, else as you"
               if c.get("user") else "as you")
        held = f"; {how}" if how else ""
        return (f"separated fallback: no sandbox here ({c.get('confined')}), so {c.get('tool')} reads in a "
                f"separate, limited process {who}{held}")
    return f"not read: {c.get('why') or 'no sandbox here and no pdftotext'}; the text of a PDF is skipped"


# ── what was used: one log line, the record ─────────────────────────

def _recorded_text(old: str, level: str, how: str, now: float) -> str | None:
    """The record after a read at `level`, or None to keep it: the same
    level and the same `how` keep it unless RECORD_AGAIN_S has passed."""
    try:
        doc = json.loads(old) if old.strip() else {}
    except ValueError:
        doc = {}
    prev = recorded(doc)
    if prev and prev["level"] == level and prev["how"] == how and now - prev["last"] < RECORD_AGAIN_S:
        return None
    since = prev["since"] if prev and prev["level"] == level else now
    return json.dumps({"version": 1, "level": level, "how": how, "since": since, "last": now},
                      sort_keys=True) + "\n"


def recorded(doc) -> dict | None:
    """The record's checked fields ({"level", "how", "since", "last"}),
    or None for a record that is not one."""
    if not isinstance(doc, dict) or doc.get("version") != 1 or doc.get("level") not in LEVELS:
        return None
    how, since, last = doc.get("how"), doc.get("since"), doc.get("last")
    if not (isinstance(how, str) and _CONFINED.fullmatch(how)):
        return None
    if not all(isinstance(t, (int, float)) and not isinstance(t, bool) and t > 0 for t in (since, last)):
        return None
    return {"level": doc["level"], "how": how, "since": float(since), "last": float(last)}


def record(level: str, how: str, *, now: float | None = None) -> bool:
    """Note the level a read used in the owner-private folder, for the
    status light. Never raises; True when the record was written."""
    try:
        try:
            import owner_trust
        except ModuleNotFoundError:
            from preprocessor import owner_trust
        path = owner_trust.private_dir() / RECORD
        if not path.parent.is_dir():
            return False
        now = time.time() if now is None else now
        return bool(owner_trust.update_owner_file(path, lambda old: _recorded_text(old, level, how, now)))
    except Exception:
        return False


def _used(c: dict, level: str, how: str) -> None:
    """One stderr line per process for a read below the sandbox, and the
    record, once per process for each level and way."""
    if (level, how) in _USED:
        return
    _USED.add((level, how))
    if level == SEPARATED:
        print(f"pdf_child: no sandbox on this computer ({c.get('confined')}); a PDF is read by "
              f"pdftotext in a separate, limited process ({how}); see docs/security-model.md, Mail attachments",
              file=sys.stderr)
    elif level == NOT_READ:
        print(f"pdf_child: the PDF was not read on this computer ({c.get('why')}); see docs/security-model.md, "
              "Mail attachments", file=sys.stderr)
    record(level, how)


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


def read_sandboxed(pdf_bytes: bytes, max_pages: int = 10, *, runner=None) -> tuple[str, str]:
    """(text, status) of a PDF read in the confined child. Any answer but a
    clean frame from a fully confined child is ("", "failed: ..."): no
    text from a child that did not answer as one. The child's stdout is
    taken up to MAX_FRAME_BYTES; one byte more ends it. On macOS the owner
    watches the child's memory (memory_watch) and ends it past
    MEMORY_BYTES."""
    watch = {"watch": memory_watch(), "watch_every": WATCH_EVERY_S} if _watch_here() else {}
    try:
        p = (runner or _fallback().run_capped)(
            command(max_pages), input=bytes(pdf_bytes), timeout=TIMEOUT_S, cap=MAX_FRAME_BYTES,
            env=dict(ENV), cwd="/", close_fds=True, start_new_session=True, **watch)
    except subprocess.TimeoutExpired:
        return "", f"failed: the PDF reader ran past {TIMEOUT_S} s"
    except (OSError, subprocess.SubprocessError) as e:
        return "", f"failed: the PDF reader did not start ({type(e).__name__})"
    problem = getattr(p, "problem", "") or ""
    if problem == "timeout":
        return "", f"failed: the PDF reader ran past {TIMEOUT_S} s"
    if problem == "memory":
        return "", MEMORY_FAILED
    if problem.startswith("start"):
        return "", f"failed: the PDF reader did not start ({problem[len('start: '):] or 'unknown'})"
    reply = _unframe(p.stdout or b"") if p.returncode == 0 and not problem else None
    if reply is None:
        why = "its answer ran past the bound" if problem == "flood" else (_said(p.stderr) or f"exit {p.returncode}")
        return "", f"failed: the PDF reader gave no valid answer ({why})"
    status, text, confined = reply
    if not full(confined):
        return "", f"failed: the PDF reader was not confined ({confined})"
    said = _said(p.stderr)
    if status != "ok" and said:
        print(f"  {said}", file=sys.stderr)
    return text, status


def extract(pdf_bytes: bytes, max_pages: int = 10, *, resident_ok: bool = False) -> tuple[str, str]:
    """(text, status) of a PDF, as pdf_utils.extract_text_from_pdf gives
    them, read at this process's level (`choose`). `resident_ok` says the
    keep gate would hand the assistant account this file: only then may
    the separated child run as that account. At not-read the status is
    pdf_utils.NOT_READ."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or len(pdf_bytes) > MAX_INPUT_BYTES:
        return "", "failed: the PDF is too large to read"
    c = choose()
    if c.get("level") == SANDBOXED:
        _used(c, SANDBOXED, c.get("confined") or "sandbox")
        return read_sandboxed(pdf_bytes, max_pages)
    if c.get("level") == SEPARATED and c.get("tool"):
        user = (c.get("user") or "") if resident_ok else ""
        text, status, how = _fallback().read(pdf_bytes, max_pages, tool_path=c["tool"], user=user)
        _used(c, SEPARATED, f"{'assistant' if user else 'owner'}:{how or 'unknown'}")
        return text, status
    _used(c, NOT_READ, "none")
    return "", _pdf_utils().NOT_READ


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
                                  "msgget": 186, "semget": 190}),
         # riscv64 uses the generic table, so aarch64's numbers.
         "riscv64": (0xC00000F3, {"socket": 198, "io_uring_setup": 425, "shmget": 194,
                                  "msgget": 186, "semget": 190}),
         # ppc64le: arch/powerpc/kernel/syscalls/syscall.tbl.
         "ppc64le": (0xC0000015, {"socket": 326, "io_uring_setup": 425, "shmget": 395,
                                  "msgget": 399, "semget": 393})}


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
    if not full(confined):
        # The owner chose this level from a probe that was confined; this
        # child is not, so it reads nothing.
        print(f"the PDF reader is not confined here ({confined}); it read nothing", file=sys.stderr)
        return 3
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
        c = choose(refresh=True)
        how = _fallback().probe() if c["level"] == SEPARATED else ""
        print(describe(c, how))
        return 0
    if argv == ["--confined"]:
        sys.path.insert(0, str(HERE))
        print(confine())
        return 0
    if argv == ["--profile"]:
        # The profile of PDF_READ_WRAPPER (macOS), for this interpreter and tree.
        print(_sbpl(_python_dirs() + [d for d in LIVE_DIRS if os.path.isdir(d)]), end="")
        return 0
    print("\n".join(ln.strip() for ln in __doc__.strip().splitlines()[-2:]), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
