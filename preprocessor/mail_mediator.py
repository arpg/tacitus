#!/usr/bin/env python3
"""ea-mail-mediator: the owner-side executor for the resident's SAFE mail ops.

Runs as the owner (systemd: ea-mail-mediator.service), holds the Graph/Google tokens,
and drains the request queue ea-bot writes to. For each request it RE-VALIDATES
(default-deny verb allowlist + path confinement, never trusting the client),
STAGES every file argument through an owner-private directory (so the child never
opens a path the resident can swap for a symlink mid-flight), then runs the
real client tool as the owner and writes the captured result back.

GATED verbs (send / calendar mutate) never reach here as SAFE, so they are
refused. This process is the only side that can send; the resident cannot.

One kind of request does not run as the owner. A Codex turn's sandbox has no
network, so its page fetch, its site, Overleaf and doc-review git steps and a
plugin's own script (mail_mediation.RESIDENT_NET, plugin_run.py) come here to
run as the resident again, outside that sandbox (_handle_resident). Such a
child holds the resident's access and nothing of the owner's: no token, no
staged file, an environment built here.

See docs/mail-mediation-spec.md.
"""
from __future__ import annotations

import glob
import json
import os
import pwd
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import draft_lock  # noqa: E402  (one owner-side lock per draft, shared with the send path)
import first_process  # noqa: E402  (reaps for the mediator when it would be process 1)
import mail_mediation as M  # noqa: E402
import resident_io  # noqa: E402  (queue reads and writes with the resident's access)

REPO = Path(__file__).resolve().parent.parent
TOOLS = {
    "graph_actions": REPO / "preprocessor" / "graph_actions.py",
    "gmail_client": REPO / "preprocessor" / "gmail_client.py",
    "mail_actions": REPO / "preprocessor" / "mail_actions.py",
    "google_calendar_client": REPO / "preprocessor" / "google_calendar_client.py",
    "drive_client": REPO / "preprocessor" / "drive_client.py",
    "scheduling_engine": REPO / "preprocessor" / "scheduling_engine.py",
    "deck_serve": REPO / "preprocessor" / "deck_serve.py",
    "email_writer": REPO / "preprocessor" / "email_writer.py",
    "plugin_cards": REPO / "preprocessor" / "plugin_cards.py",
    "web_browser": REPO / "preprocessor" / "web_browser.py",
    "poll_filler": REPO / "preprocessor" / "poll_filler.py",
    "style_profiles": REPO / "preprocessor" / "style_profiles.py",
    "turn_reads": REPO / "preprocessor" / "turn_reads.py",
}
# Tools that run as the resident (ea-bot) outside Codex's network sandbox,
# never as the owner, and the variable that tells each one it is that worker.
RESIDENT_BROWSER_TOOLS = {"web_browser": "EA_BROWSER_DIRECT", "poll_filler": "EA_POLL_DIRECT"}
# The tools a Codex turn forwards for the network its sandbox lacks
# (mail_mediation.RESIDENT_NET). They run as the resident too. Kept out of
# TOOLS, so no path of this file can start one as the owner.
RESIDENT_NET_TOOLS = {name: REPO / "preprocessor" / f"{name}.py" for name in M.RESIDENT_NET}
# Each resident-net call and plugin script runs on its own thread: such a
# child may call a mediated tool itself, which the queue loop must serve.
RESIDENT_NET_MAX = 4
_resident_slots = threading.BoundedSemaphore(RESIDENT_NET_MAX)
# How long a resident child gets to end after its time limit's SIGTERM.
RESIDENT_TERM_GRACE_S = 10
MAX_AVAILABLE_BYTES = 256 * 1024
# Tools whose calls take long (remote writing, browser rendering): each runs on
# its own thread, so the queue keeps serving every other verb meanwhile.
ASYNC_TOOLS = {"email_writer", *RESIDENT_BROWSER_TOOLS}
# Single verbs of an otherwise quick tool that wait on a model: an image
# read waits on the local model, up to mail_actions.DESCRIBE_BUDGET_S, and
# a question about mail up to mail_ask.ASK_BUDGET_S.
ASYNC_VERBS = {("mail_actions", "describe-attachment"), ("mail_actions", "ask")}
ASYNC_MAX = 4
_async_slots = threading.BoundedSemaphore(ASYNC_MAX)
_browser_slots = threading.BoundedSemaphore(2)
# A read of a message or a thread may wait for the local model to read kept
# mail (mail_privacy.waits_on_model). Such reads run here, READ_MAX at a time
# and the rest in arrival order, never in the queue loop, so every other verb
# is served meanwhile. Outlook answers four requests of one app at a time for
# one mailbox. Three leaves room for the loop's own call; it is no bound on
# the total, since ASYNC_VERBS and the owner's scheduled jobs read mail too,
# and graph_client waits and asks again when Outlook says there are too many.
# A caller waits for each answer before it sends its next request, so a read
# after a draft still sees the draft.
READ_MAX = 3
_reads = ThreadPoolExecutor(READ_MAX, thread_name_prefix="mail-read")
# The request files of the reads accepted and not yet answered. A file stays
# in the queue until its answer is written, so a mediator that starts again
# meanwhile answers the read; the loop passes over it by its name here.
_reading: set[str] = set()
from log_paths import owner_log  # the mediator runs only as the owner
AUDIT = owner_log("mail-mediator.log")
IDLE_S = 0.3
EXEC_TIMEOUT_S = 120
# How long a draft-changing verb waits for a send of that draft to finish.
DRAFT_LOCK_WAIT_S = 30.0

# Internal entrypoint token. `mail_mediator.py --confined-io <read|write>
# <ea_dir> <path>` performs ONE confined read or write and exits. The mediator
# invokes it through `sudo -u ea-bot` so the byte transfer runs with the
# resident's own access; see `_run_as_resident` below. A clean reply starts
# with CONFINED_OK and the byte count; anything else is a refusal.
CONFINED_IO = "--confined-io"
CONFINED_OK = b"CONFINED-IO-OK "

# --- file staging: no TOCTOU on a mediated path -----------------------------
# Path confinement is a pre-check, and the owner-side write happens seconds later
# in a child process. Both allowed roots (~/.ea/state, /tmp) are ea-bot-
# writable, so the resident could swap the checked path for a symlink inside
# that window and the child, running as the owner, would follow it.
#
# So the child never sees a path the resident chose. Every FILE_FLAGS value is
# re-pointed at an owner-private staging directory (0700, under the owner's home, which
# ea-bot cannot traverse): inputs are COPIED IN before the child starts,
# outputs are DELIVERED OUT after it exits. Delivery re-validates the
# destination at delivery TIME (not enqueue time) and then opens it with
# O_NOFOLLOW at every path component, so there is no window left to race.
#
# The copy-in READ of the resident-named source and the deliver-out WRITE to
# the resident-named destination run with the RESIDENT's own access, not the
# owner's, so no path a symlink-free walk can reach under an allowed root (a
# owner-owned file or directory that happens to sit in /tmp, say) is read into a
# draft or written by the owner. `_run_as_resident` drops to the resident (ea-bot)
# for exactly those two byte transfers; the confined O_NOFOLLOW open still runs
# inside that resident helper, so the resident's broader read set does not
# reopen the symlink hole. The invariant: an owner process reads a
# resident-named file, and writes a resident-named path, only with what the
# resident could itself read or write.
#
# The staging root is derived from the passwd entry, never from $HOME, so
# no environment setting can move it.
def _default_staging_root() -> Path:
    try:
        home = Path(pwd.getpwuid(os.geteuid()).pw_dir)
        if home.is_dir():
            return home / ".ea-mediator-staging"
    except Exception:
        pass
    return Path(tempfile.gettempdir()) / f".ea-mediator-staging-{os.geteuid()}"


STAGING_ROOT = _default_staging_root()
MAX_STAGE_BYTES = 32 * 1024 * 1024   # cap on a single copied-in file
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]")


class Refused(Exception):
    """The request cannot be executed safely; refuse it like a bad path."""


def _audit(tool, verb, outcome):
    try:
        AUDIT.parent.mkdir(parents=True, exist_ok=True)
        with open(AUDIT, "a") as f:
            f.write(f"{int(time.time())} {tool} {verb} {outcome}\n")
    except OSError:
        pass


def _safe_name(value: str) -> str:
    """A harmless basename for a staged copy of an ea-bot-supplied path.

    The basename is preserved as far as it safely can be: attach-file names the
    attachment after it when --name is absent, so mangling it would rename the
    file the recipient sees. Only separators, control characters and the two
    directory entries that can escape are rewritten; the staged copy lives in a
    fresh 0700 directory and is passed to the child as an argv element, never
    through a shell.
    """
    base = re.sub(r"[\x00-\x1f/]", "_", os.path.basename(value.rstrip("/")))[:120]
    return "file" if base in ("", ".", "..") else base


def _ensure_staging_root() -> Path:
    """Create (or validate) the owner-private staging root. 0700, owned by us."""
    root = STAGING_ROOT
    try:
        os.mkdir(root, 0o700)
    except FileExistsError:
        pass
    except OSError as e:
        raise Refused(f"staging root unavailable ({e})")
    st = os.lstat(root)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid():
        raise Refused("staging root is not a directory owned by the mediator")
    if st.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        os.chmod(root, 0o700)
    return Path(root)


def _split_confined(path_str: str) -> tuple[Path, list[str]]:
    """Split an ea-bot-supplied path into (trusted anchor, components).

    The anchor is an allowed root, matched LEXICALLY (normpath, no symlink
    resolution) so that nothing below it is trusted; the components are then
    walked with O_NOFOLLOW. Raises Refused when the path is not inside a root.
    """
    nd = os.path.normpath(os.path.abspath(path_str))
    for root in M._allowed_roots():
        anchors = {os.path.normpath(os.path.abspath(str(root)))}
        try:
            anchors.add(os.path.realpath(str(root)))
        except OSError:
            pass
        for anchor in anchors:
            if nd == anchor:
                raise Refused(f"path {path_str!r} is an allowed root itself")
            if nd.startswith(anchor.rstrip(os.sep) + os.sep):
                rest = nd[len(anchor.rstrip(os.sep)):].strip(os.sep).split(os.sep)
                if any(c in ("", ".", "..") for c in rest):
                    raise Refused(f"path {path_str!r} has unsafe components")
                return Path(anchor), rest
    raise Refused(f"path {path_str!r} is outside ea-bot dirs")


def _walk_dirs(anchor: Path, parts: list[str], create: bool) -> int:
    """Open the directory holding `parts[-1]`, refusing every symlink on the
    way. Returns a dir fd the caller must close."""
    dir_fd = os.open(str(anchor), os.O_RDONLY | os.O_DIRECTORY)
    try:
        for comp in parts[:-1]:
            try:
                nxt = os.open(comp, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                              dir_fd=dir_fd)
            except FileNotFoundError:
                if not create:
                    raise Refused(f"missing directory component {comp!r}")
                os.mkdir(comp, 0o755, dir_fd=dir_fd)
                nxt = os.open(comp, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                              dir_fd=dir_fd)
            except OSError as e:
                raise Refused(f"refusing symlinked path component {comp!r} ({e})")
            os.close(dir_fd)
            dir_fd = nxt
    except BaseException:
        os.close(dir_fd)
        raise
    return dir_fd


def _read_confined(path_str: str) -> bytes:
    """Read an ea-bot-supplied INPUT file without following any symlink."""
    anchor, parts = _split_confined(path_str)
    dir_fd = _walk_dirs(anchor, parts, create=False)
    try:
        try:
            fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW, dir_fd=dir_fd)
        except FileNotFoundError:
            raise Refused(f"input file {path_str!r} does not exist")
        except OSError as e:
            raise Refused(f"refusing to read {path_str!r} ({e})")
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise Refused(f"input {path_str!r} is not a regular file")
            if st.st_size > MAX_STAGE_BYTES:
                raise Refused(f"input {path_str!r} exceeds {MAX_STAGE_BYTES} bytes")
            with os.fdopen(os.dup(fd), "rb") as f:
                return f.read(MAX_STAGE_BYTES + 1)[:MAX_STAGE_BYTES]
        finally:
            os.close(fd)
    finally:
        os.close(dir_fd)


def _write_confined(path_str: str, data: bytes):
    """Write an OUTPUT file to an ea-bot-supplied destination, safely.

    Re-validates the destination NOW (delivery time, not enqueue time), then
    opens it with O_NOFOLLOW on every component: a symlink planted while the
    child was talking to Graph is refused rather than followed. An existing
    plain file is replaced (download-attachment has always overwritten); an
    existing symlink or hard link is refused.
    """
    place = M.path_place(path_str)
    if place == M.UNSEEN:
        raise Refused(f"destination {path_str!r} cannot be checked (a folder on the "
                      "way cannot be looked into)")
    if place != M.INSIDE:
        raise Refused(f"destination {path_str!r} is outside ea-bot dirs")
    anchor, parts = _split_confined(path_str)
    dir_fd = _walk_dirs(anchor, parts, create=True)
    try:
        name = parts[-1]
        try:
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o644, dir_fd=dir_fd)
        except FileExistsError:
            try:
                fd = os.open(name, os.O_WRONLY | os.O_NOFOLLOW, dir_fd=dir_fd)
            except OSError as e:   # ELOOP: it is a symlink -> refuse
                raise Refused(f"refusing to write through {path_str!r} ({e})")
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                os.close(fd)
                raise Refused(f"refusing to write {path_str!r} "
                              "(not a plain single-linked file)")
            os.ftruncate(fd, 0)
        except OSError as e:
            raise Refused(f"refusing to write {path_str!r} ({e})")
        try:
            os.fchmod(fd, 0o644)   # ea-bot reads it back; do not inherit umask
            os.write(fd, data)
        finally:
            os.close(fd)
    finally:
        os.close(dir_fd)


# --- byte transfer with the resident's own access ---------------------------
# `_run_as_resident` is the drop-to-ea-bot step, kept overridable so the unit
# tests exercise staging and delivery without sudo. main() installs the sudo
# implementation; a direct handle() call (the tests) leaves it None, and the
# confined read/write then runs in-process.
#
# Whether the drop is possible is decided ONCE per process by a preflight the
# resident cannot influence: a sudo LIST-mode check (`sudo -n -l -u ea-bot
# <helper>`) asks the root-owned policy whether the owner may run the exact
# helper as the resident, and runs nothing as the resident. Only a failed
# preflight falls back to the in-process O_NOFOLLOW-as-owner read/write (and
# audits RESIDENT-IO-FALLBACK). Once the preflight has passed, the child's own
# behaviour never selects the fallback: the child runs with the resident's
# identity, so any outcome other than a clean framed success (a non-zero exit,
# missing or malformed output, a marker or none) refuses that file.
#
# The child is started as `python3 -I`, so the resident's user site-packages
# and PYTHON* variables do not load; the owner passes the EA directory on the
# command line rather than through the environment. REFUSED_MARK only makes
# the child's message readable; it carries no authority.
_run_as_resident = None
REFUSED_MARK = "CONFINED-IO-REFUSED:"
PROBE_TIMEOUT_S = 15
_RESIDENT_OK: bool | None = None   # preflight result, cached per process


def _resident_python() -> str:
    """The interpreter for the resident child (resident_io picks it)."""
    return resident_io._resident_python()


def _helper_argv(mode: str, path_str: str) -> list[str]:
    return [_resident_python(), "-I", str(Path(__file__).resolve()),
            CONFINED_IO, mode, str(M.EA_DIR), path_str]


def _probe_resident() -> bool:
    """True when the sudo policy lets the owner run the helper as the resident.

    List mode checks the command against the root-owned sudoers and executes
    nothing as the resident, so the resident's environment, files and process
    table cannot change the answer.
    """
    try:
        pwd.getpwnam(M.RESIDENT_USER)
    except KeyError:
        return False
    cmd = ["sudo", "-n", "-l", "-u", M.RESIDENT_USER] + _helper_argv("read", "/")
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=PROBE_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return p.returncode == 0


def _resident_available() -> bool:
    """The preflight result, computed once per process."""
    global _RESIDENT_OK
    if _RESIDENT_OK is None:
        _RESIDENT_OK = _probe_resident()
    return _RESIDENT_OK


def _frame(count: int, payload: bytes = b"") -> bytes:
    return CONFINED_OK + str(count).encode() + b"\n" + payload


def _unframe(out: bytes):
    """(count, payload) from a clean child reply, or None when malformed."""
    if not out or not out.startswith(CONFINED_OK):
        return None
    head, sep, payload = out[len(CONFINED_OK):].partition(b"\n")
    if not sep or not head.isdigit():
        return None
    return int(head), payload


def _sudo_resident_io(mode: str, path_str: str, data: bytes) -> tuple[bytes, int, bytes]:
    """Run one confined read/write AS THE RESIDENT via sudo.

    Falls back to the in-process confined I/O only when the preflight says the
    drop is unavailable. After a passing preflight every child outcome except a
    clean framed success is a refusal for this file.
    """
    if not _resident_available():
        _audit("resident-io", mode, "RESIDENT-IO-FALLBACK")
        return _inprocess_resident_io(mode, path_str, data)
    cmd = ["sudo", "-n", "-u", M.RESIDENT_USER] + _helper_argv(mode, path_str)
    try:
        p = subprocess.run(cmd, input=data, capture_output=True,
                           timeout=EXEC_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired) as e:
        return b"", 4, f"resident {mode} did not complete ({type(e).__name__})".encode()
    reply = _unframe(p.stdout or b"") if p.returncode == 0 else None
    if reply is not None:
        count, payload = reply
        if mode == "read" and count == len(payload):
            return payload, 0, b""
        if mode == "write" and payload == b"" and count == len(data):
            return b"", 0, b""
    err = (p.stderr or b"")[-600:] or f"resident {mode} gave no valid reply".encode()
    return b"", p.returncode or 4, err


def _inprocess_resident_io(mode: str, path_str: str, data: bytes) -> tuple[bytes, int, bytes]:
    """The confined read/write in this process (the O_NOFOLLOW-as-owner path)."""
    try:
        if mode == "read":
            return _read_confined(path_str), 0, b""
        _write_confined(path_str, data)
        return b"", 0, b""
    except Refused as e:
        return b"", 4, (REFUSED_MARK + str(e)).encode()


def _resident_err(err: bytes, fallback: str) -> str:
    text = err.decode(errors="replace")
    if REFUSED_MARK in text:
        text = text.split(REFUSED_MARK, 1)[1]
    return text.strip() or fallback


def _read_via_resident(path_str: str) -> bytes:
    """Copy an INPUT file into staging, reading it with the resident's access."""
    runner = _run_as_resident or _inprocess_resident_io
    out, rc, err = runner("read", path_str, b"")
    if rc != 0:
        raise Refused(_resident_err(err, f"cannot read {path_str!r} as the resident"))
    return out


def _write_via_resident(path_str: str, data: bytes) -> None:
    """Deliver an OUTPUT file to its destination, writing with the resident's
    access."""
    runner = _run_as_resident or _inprocess_resident_io
    out, rc, err = runner("write", path_str, data)
    if rc != 0:
        raise Refused(_resident_err(err, f"cannot write {path_str!r} as the resident"))


def _confined_io(mode: str, path_str: str) -> int:
    """Entrypoint run as the resident: one confined read (framed bytes to
    stdout) or write (from stdin, framed byte count to stdout), then exit.
    Refusals go to stderr with a non-zero code."""
    try:
        if mode == "read":
            data = _read_confined(path_str)
            sys.stdout.buffer.write(_frame(len(data), data))
            sys.stdout.buffer.flush()
            return 0
        if mode == "write":
            data = sys.stdin.buffer.read()
            _write_confined(path_str, data)
            sys.stdout.buffer.write(_frame(len(data)))
            sys.stdout.buffer.flush()
            return 0
        sys.stderr.write(REFUSED_MARK + f"unknown confined-io mode {mode!r}")
        return 2
    except (Refused, OSError) as e:
        sys.stderr.write(REFUSED_MARK + str(e))
        return 4


def _stage_paths(rid: str, argv: list[str]):
    """Re-point every file flag at an owner-private staging path.

    Returns (new_argv, stage_dir_or_None, deliveries, rewrites): `deliveries`
    is the (staged_path, requested_destination) pairs to write out after the
    child exits, `rewrites` the same pairs for EVERY staged flag, so the
    child's output can be reported in the caller's own path names.
    Raises Refused if an input cannot be staged safely.
    """
    new_argv = list(argv)
    deliveries: list[tuple[Path, str]] = []
    rewrites: list[tuple[str, str]] = []
    stage_dir: Path | None = None
    try:
        for idx, flag, value, attached in M.file_arg_positions(argv):
            if not value:
                continue
            if stage_dir is None:
                root = _ensure_staging_root()
                safe_rid = _SAFE_NAME.sub("_", rid)[:64] or uuid.uuid4().hex
                stage_dir = root / safe_rid
                shutil.rmtree(stage_dir, ignore_errors=True)
                stage_dir.mkdir(mode=0o700)
            # One subdir per argument so two flags cannot collide on a basename,
            # and the basename itself survives (attach-file names the attachment
            # after it when --name is absent).
            slot = stage_dir / f"a{idx}"
            slot.mkdir(mode=0o700, exist_ok=True)
            staged = slot / _safe_name(value)
            if flag in M.OUTPUT_FLAGS:
                deliveries.append((staged, value))
            else:
                staged.write_bytes(_read_via_resident(value))
            rewrites.append((str(staged), value))
            new_argv[idx] = f"{flag}={staged}" if attached else str(staged)
    except BaseException:
        if stage_dir is not None:
            shutil.rmtree(stage_dir, ignore_errors=True)
        raise
    return new_argv, stage_dir, deliveries, rewrites


def _inline_available(argv: list[str]) -> list[str]:
    """argv with a staged `--available-file <path>` replaced by `--available
    <JSON array text>`: read here, as the owner, from the staging copy, and
    checked to be a short JSON array of strings or numbers."""
    out, i = [], 0
    while i < len(argv):
        tok = argv[i]
        name, eq, attached = tok.partition("=")
        if name == "--available-file":
            path = attached if eq else (argv[i + 1] if i + 1 < len(argv) else "")
            i += 1 if eq else 2
            with open(path, "rb") as f:
                raw = f.read(MAX_AVAILABLE_BYTES + 1)
            if len(raw) > MAX_AVAILABLE_BYTES:
                raise ValueError("--available-file is too large")
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, list) or not all(isinstance(x, (str, int)) and not isinstance(x, bool) for x in data):
                raise ValueError("--available-file must hold a JSON array of slot ids")
            out += ["--available", json.dumps(data)]
            continue
        out.append(tok)
        i += 1
    return out


def _deliver(deliveries) -> list[str]:
    """Write staged outputs to their requested destinations. Returns errors."""
    errors = []
    for staged, dest in deliveries:
        if not staged.exists():
            continue          # the child produced nothing; nothing to deliver
        try:
            _write_via_resident(dest, staged.read_bytes())
        except Refused as e:
            errors.append(str(e))
        except OSError as e:
            errors.append(f"could not deliver to {dest!r} ({e})")
    return errors


def _respond(rid: str, stdout: str, stderr: str, rc: int):
    """Write the reply into the queue with the resident's access (the queue
    is the resident's space), mode 0640 so the resident reads it."""
    resp = M.QUEUE / f"resp-{rid}.json"
    if not resident_io.replace_text(
            resp, json.dumps({"stdout": stdout, "stderr": stderr, "rc": rc}), mode=0o640):
        _audit("-", "-", f"RESP-WRITE-FAILED {rid[:40]}")


# The label of a run the mediator can prove nothing of. It begins as a
# scheduled run's does, so everything after it that goes by the label (the
# draft gate, the mail gate, the chat-reads answer, the draft sweep, the
# release log) applies a scheduled run's limits.
UNPROVEN_PREFIX = "cron-unproven-"
UNPROVEN_HINT = (" The assistant's bot did not start this run, so it has the limits of a scheduled "
                 "run: ask for this in the chat, or open a new shell with scripts/ea-bot-shell.sh.")
CHECK_REFUSAL = ("this run checks a reply, so it can read but change nothing. Leave this step out and "
                 "answer with the reply alone.")
SCHEDULED_NET_REFUSAL = ("a scheduled run reads web pages and booking links only. Leave this step out and "
                         "say in your report that the owner can ask for it in the chat.")


SCHEDULED_REFUSAL = ("a scheduled run does not take this step. Leave it out and say in your report that "
                     "the owner can ask for it in the chat.")


def _standing(run_id: str, owner_run) -> tuple[str, str]:
    """(the run id to go on with, its limits) for a request's run: "" for
    a run with its own rights, "scheduled", or "check" for a reply check,
    which reads only. The resident writes the request, so its label proves
    nothing by itself:

    - a scheduled label keeps a scheduled run's limits, whatever else the
      request carries;
    - a chat turn is one the bot's own registry names as running now;
    - a run the owner's side started with no turn carries a token the
      owner's file names (owner_runs.py);
    - any other run goes on under UNPROVEN_PREFIX;
    - a run the bot marked as the check of a reply (owner_runs.mark_checked)
      reads only, also when its request is handled after the check or the
      turn ended.

    A registry or a mark that gives no answer is logged with its reason,
    and the run keeps the reads a scheduled run has."""
    label, limits, why = _label_standing(run_id, owner_run)
    try:
        import owner_runs
        if owner_runs.is_checked(run_id):
            return label, "check"
    except Exception as e:
        why = why or f"{type(e).__name__}: {str(e)[:120]}"
        if not limits:
            label, limits = _unproven(run_id), "scheduled"
    if why:
        _audit("run", "standing", f"REGISTRY-UNREADABLE scheduled limits apply: {why}")
    return label, limits


def _unproven(run_id: str) -> str:
    return (UNPROVEN_PREFIX + (_SAFE_NAME.sub("-", run_id) or "no-label"))[:64]


def _label_standing(run_id: str, owner_run) -> tuple[str, str, str]:
    """(the run id to go on with, its limits, why the registry gave no
    answer or "") before the check's mark is read."""
    if run_id.startswith("cron-"):
        return run_id, "scheduled", ""
    try:
        import item_context
        state, _entry, why = item_context.run_standing(run_id)
    except Exception as e:
        state, why = "unreadable", f"{type(e).__name__}: {str(e)[:120]}"
    if state == "live" or _owner_run_kind(owner_run):
        return run_id, "", ""
    return _unproven(run_id), "scheduled", why if state != "none" else ""


def _owner_run_kind(token) -> str:
    try:
        import owner_runs
        return owner_runs.kind_of(token)
    except Exception:
        return ""


def _drafting_on() -> bool:
    """The owner's drafting switch, as an owner process reads it (his own
    copy counts, not the resident's file alone). An unreadable one is off,
    as in the launchers."""
    try:
        import ea_config
        return bool(ea_config.profile_features().get("drafting"))
    except Exception:
        return False


def _run_limit(tool, verb, limits) -> tuple[str, str]:
    """(the refusal, its audit mark) for a call the run's limits or the
    owner's drafting switch do not allow; ("", "") to go on."""
    if limits == "check" and not M.is_read(tool, verb):
        return CHECK_REFUSAL, "REFUSED-CHECK"
    if limits == "scheduled" and tool in M.RESIDENT_NET and tool not in M.SCHEDULED_RESIDENT_NET:
        return SCHEDULED_NET_REFUSAL, "REFUSED-SCHEDULED"
    if limits == "scheduled" and verb in M.SCHEDULED_REFUSED.get(tool, ()):
        return SCHEDULED_REFUSAL, "REFUSED-SCHEDULED"
    if M.is_drafting(tool, verb) and not _drafting_on():
        return M.DRAFTING_OFF, "REFUSED-DRAFTING"
    return "", ""


def _refusal(message: str, run_id: str) -> str:
    """A refusal as the JSON a tool prints, with what to do instead for a
    run the mediator could not prove."""
    if message != CHECK_REFUSAL and str(run_id or "").startswith(UNPROVEN_PREFIX):
        message = message.rstrip() + UNPROVEN_HINT
    return json.dumps({"status": "error", "message": message})


def handle(req_path: str):
    name = Path(req_path).name           # req-<rid>.json
    if name in _reading:
        return
    rid = name[len("req-"):-len(".json")]
    try:
        # The request is the resident's file: read it with the resident's
        # access, so a link at its name reaches nothing the resident could
        # not read itself.
        text = resident_io.read_text(req_path)
        if text is None:
            raise OSError("request unreadable")
        req = json.loads(text)
        if not isinstance(req, dict):
            raise ValueError("request is not a JSON object")
    except Exception:
        try:
            Path(req_path).unlink()
        except OSError:
            pass
        return
    tool = req.get("tool")
    verb = req.get("verb", "")
    argv = req.get("argv") or []

    # Re-validate server-side. This is the trust boundary, not the ea-bot shim.
    # is_allowed = SAFE verbs + the EA-Managed attendee-less auto-hold exception.
    # A plugin tool's verb is SAFE only when the owner's plugin lock says so.
    # The EA-Managed id comes from the owner-private calendars.json only.
    # A resident-net call (a RESIDENT_NET verb, a plugin script) is allowed
    # here and runs as the resident, never as the owner (_handle_resident).
    resident_net = isinstance(tool, str) and M.is_resident_net(tool, verb)
    known = tool in TOOLS or M.is_plugin_tool(tool) or resident_net
    if not known or not M.is_allowed(tool, verb, argv, owner=True):
        _respond(rid, "", json.dumps(
            {"status": "error", "message": f"mediator refused '{tool} {verb}'"}), 2)
        _audit(tool, verb, "REFUSED-VERB")
        _cleanup(req_path)
        return
    err = M.sanitize(tool, verb, argv)
    if err:
        _respond(rid, "", json.dumps(
            {"status": "error", "message": f"mediator refused: {err}"}), 2)
        _audit(tool, verb, "REFUSED-PATH")
        _cleanup(req_path)
        return

    run_id = str(req.get("run_id") or "")[:64]
    # The turn's model as its request names it: counted in the release log,
    # never a gate (the resident writes the request).
    model = "".join(c for c in str(req.get("model") or "")[:40] if c.isalnum() or c in "._:-")
    lane = M.child_graph_lane(req.get("lane"))
    # What the run may do is decided once, here, and the label it goes on
    # with is the one every later check reads.
    owner_run = req.get(M.OWNER_RUN_FIELD)
    run_id, limits = _standing(run_id, owner_run)
    if resident_net:
        _handle_resident(rid, tool, verb, argv, req.get("cwd"), run_id, model, req_path,
                         limits=limits, owner_run=owner_run)
        return
    # A Codex ghost run (the ghost arm in codex_harness.py) may read; every other verb is
    # recorded for the judge and answered as the real verb answers (a
    # synthetic draft id for a draft), never executed.
    recorded = _ghost_recorded(tool, verb, argv, run_id)
    if recorded is not None:
        _respond(rid, json.dumps(recorded), "", 0)
        _audit(tool, verb, "GHOST-RECORDED")
        _cleanup(req_path)
        return
    refusal, mark = _run_limit(tool, verb, limits)
    if refusal:
        _respond(rid, "", _refusal(refusal, run_id), 2)
        _audit(tool, verb, mark)
        _cleanup(req_path)
        return
    if _ghost_help(argv, run_id):
        # A ghost's `<verb> --help` runs as the verb's usage alone: the
        # parser prints it and exits before any verb runs.
        argv = [verb, "--help"]
    refusal = _gate_precheck(tool, verb, argv, run_id)
    if refusal:
        _respond(rid, "", _refusal(refusal, run_id), 2)
        _audit(tool, verb, "REFUSED-KEPT")
        _cleanup(req_path)
        return

    # The child never receives a path the resident controls. Inputs are copied
    # into an owner-private staging dir now; outputs are delivered from it after
    # the child exits, with the destination re-checked at that moment.
    stage_dir = None
    try:
        child_argv, stage_dir, deliveries, rewrites = _stage_paths(rid, argv)
    except (Refused, OSError) as e:
        _respond(rid, "", json.dumps(
            {"status": "error", "message": f"mediator refused: {e}"}), 2)
        _audit(tool, verb, "REFUSED-PATH")
        _cleanup(req_path)
        if stage_dir is not None:
            shutil.rmtree(stage_dir, ignore_errors=True)
        return

    if _waits_on_model(tool, verb, argv):
        _reading.add(name)
        gone_at = _caller_gone_at(req.get("ts"))

        def read():
            try:
                if time.time() > gone_at:
                    # Nobody waits for this answer: the place goes to the next.
                    _audit(tool, verb, "CALLER-GONE")
                    _cleanup(req_path)
                    if stage_dir is not None:
                        shutil.rmtree(stage_dir, ignore_errors=True)
                    return
                _execute(rid, tool, verb, argv, run_id, child_argv, stage_dir,
                         deliveries, rewrites, req_path, lane=lane, model=model)
            except Exception as e:
                # No answer was written: the caller gets one.
                _audit(tool, verb, f"READ-ERR {type(e).__name__}")
                _cleanup(req_path)
                _respond(rid, "", json.dumps(
                    {"status": "error", "message": "the read failed; try again"}), 3)
            finally:
                _reading.discard(name)
        _reads.submit(read)
        return

    pool = _browser_slots if tool in RESIDENT_BROWSER_TOOLS else _async_slots
    acquired = (tool in ASYNC_TOOLS or (tool, verb) in ASYNC_VERBS) and pool.acquire(blocking=False)
    if tool in RESIDENT_BROWSER_TOOLS and tool in ASYNC_TOOLS and not acquired:
        _respond(rid, "", json.dumps({"status": "error", "message": "browser workers are busy; no action started"}), 3)
        _cleanup(req_path)
        if stage_dir is not None:
            shutil.rmtree(stage_dir, ignore_errors=True)
        return
    if acquired:
        # The request file goes now, so the loop does not pick it up again.
        _cleanup(req_path)

        def run():
            try:
                _execute(rid, tool, verb, argv, run_id, child_argv, stage_dir,
                         deliveries, rewrites, req_path, lane=lane, model=model)
            finally:
                pool.release()
        threading.Thread(target=run, daemon=True).start()
        return
    _execute(rid, tool, verb, argv, run_id, child_argv, stage_dir, deliveries, rewrites,
             req_path, lane=lane, model=model)


def _execute(rid, tool, verb, argv, run_id, child_argv, stage_dir, deliveries, rewrites,
             req_path, lane="interactive", model=""):
    """Run one validated, staged request as the owner and answer it.
    `lane` is the Graph breaker lane the child's calls run in; `model` the
    turn's model as its request names it (the release log counts it)."""
    cwd, timeout = str(REPO), EXEC_TIMEOUT_S
    plugin_name = ""
    if M.is_plugin_tool(tool):
        # An owner-zone plugin's verb: its command from the owner's lock,
        # run from the owner-private plugin directory after the owner and
        # integrity checks (plugin_registry.owner_verb_command).
        try:
            import plugin_registry
            prefix, plugin_cwd, timeout = plugin_registry.owner_verb_command(
                tool[len(M.PLUGIN_TOOL_PREFIX):], verb)
        except Exception as e:
            _respond(rid, "", json.dumps(
                {"status": "error", "message": f"mediator refused '{tool} {verb}': {e}"}), 2)
            _audit(tool, verb, "REFUSED-PLUGIN")
            _cleanup(req_path)
            if stage_dir is not None:
                shutil.rmtree(stage_dir, ignore_errors=True)
            return
        cmd, cwd = list(prefix) + list(child_argv), str(plugin_cwd)
        plugin_name = tool[len(M.PLUGIN_TOOL_PREFIX):]
    else:
        cmd = [sys.executable, str(TOOLS[tool])] + list(child_argv)
    env = dict(os.environ)
    if plugin_name:
        import plugin_registry
        env = plugin_registry.owner_command_env(plugin_name, cwd, env)
    env.pop("EA_FORCE_MEDIATE", None)   # never recurse into the shim
    # A core tool's own parser confirms it resolved the verb checked here
    # (mail_mediation.check_child_parse).
    env.pop(M.MEDIATED_VERB_ENV, None)
    if not plugin_name:
        env[M.MEDIATED_VERB_ENV] = verb
    # The child reads the EA-Managed id from the owner-private file only,
    # whatever owner_trust makes of it (mail_mediation.owner_side).
    env[M.OWNER_SIDE_ENV] = "1"
    # The owner's own actions run in the interactive Graph lane; a cron
    # lane's request asked for background (mail_mediation.child_graph_lane).
    env[M.GRAPH_LANE_ENV] = M.child_graph_lane(lane)
    # Forward the dispatch identity so draft_events.record() can label the
    # journal line with its owning run. The value crosses the trust boundary
    # from ea-bot, so it is length-capped and charset-restricted before
    # entering the owner-side child's environment.
    if run_id and all(c.isalnum() or c in "._-" for c in run_id):
        env["EA_RUN_ID"] = run_id
    else:
        env.pop("EA_RUN_ID", None)
    if tool in RESIDENT_BROWSER_TOOLS:
        # The queue crosses Codex's network sandbox, NOT the Unix identity
        # boundary. No owner environment, cookies, tokens or filesystem access.
        if tool == "poll_filler":
            # The staged --available-file is owner-private, so the resident
            # cannot open it: the slot ids go inline instead.
            try:
                child_argv = _inline_available(child_argv)
            except (OSError, ValueError) as e:
                _respond(rid, "", json.dumps({"status": "error", "message": f"mediator refused: {e}"}), 2)
                _audit(tool, verb, "REFUSED-PATH")
                _cleanup(req_path)
                if stage_dir is not None:
                    shutil.rmtree(stage_dir, ignore_errors=True)
                return
        resident = pwd.getpwnam(M.RESIDENT_USER)
        home = resident.pw_dir
        cmd = ["sudo", "-n", "-u", M.RESIDENT_USER, "env", "-i",
               f"HOME={home}",
               f"PATH={_resident_path(home)}",
               f"EA_DIR={M.EA_DIR.resolve()}", f"{RESIDENT_BROWSER_TOOLS[tool]}=1",
               f"{M.MEDIATED_VERB_ENV}={verb}", "python3",
               str(TOOLS[tool]), *child_argv]
        env = {"PATH": "/usr/bin:/bin"}
    # A verb that changes a draft runs under that draft's lock, the lock a
    # send holds from its content check to the send (draft_lock.py).
    scope = None if plugin_name else M.draft_lock_scope(tool, verb, argv)
    decided: dict = {}   # what this read's mail gate decided, for its own log row
    try:
        if scope is None:
            p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                               timeout=timeout, env=env)
        else:
            with draft_lock.hold(scope[0], whole_mailbox=scope[1],
                                 wait_s=DRAFT_LOCK_WAIT_S):
                p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                                   timeout=timeout, env=env)
        out, err_txt, rc = p.stdout, p.stderr, p.returncode
        if rc == 0:
            out, refusal = _gate_filter(tool, verb, argv, run_id, out, decided)
            if refusal:
                err_txt, rc = _refusal(refusal, run_id), 2
                deliveries = []
                _audit(tool, verb, "REFUSED-KEPT")
        if rc == 0 or deliveries:
            refusal = _gate_files(tool, verb, argv, run_id, out, deliveries)
            if refusal:
                out, err_txt, rc = "", _refusal(refusal, run_id), 2
                deliveries = []
                _audit(tool, verb, "REFUSED-KEPT")
        # An error can name the files too, so this holds at every exit code.
        out = _names_as_count(tool, verb, argv, run_id, out)
        errors = _deliver(deliveries)
        # The child reported the staging path it read/wrote; the caller asked
        # for its own path, and that is what now holds the bytes.
        for staged, original in rewrites:
            out = out.replace(staged, original)
            err_txt = err_txt.replace(staged, original)
        if errors:
            err_txt += json.dumps(
                {"status": "error", "message": "mediator refused delivery: "
                                               + "; ".join(errors)})
            rc = rc or 2
            _audit(tool, verb, "REFUSED-DELIVERY")
        _respond(rid, out, err_txt, rc)
        if not errors:
            _audit(tool, verb, f"rc={rc}")
            if rc == 0:
                _note_release(tool, verb, argv, run_id, out, model, decided)
    except subprocess.TimeoutExpired:
        if tool == "web_browser" and verb == "submit":
            _respond(rid, json.dumps({"ok": False, "submitted": None,
                     "error": "Browser submission timed out. Status unknown; inspect before any retry."}), "", 3)
        else:
            _respond(rid, "", json.dumps(
                {"status": "error", "message": "mediator exec timeout"}), 3)
        _audit(tool, verb, "EXEC-TIMEOUT")
    except draft_lock.Busy:
        _respond(rid, "", json.dumps(
            {"status": "error", "message": "the draft is being sent; nothing was "
                                           "changed. Try again in a minute."}), 3)
        _audit(tool, verb, "DRAFT-LOCKED")
    finally:
        _cleanup(req_path)
        if stage_dir is not None:
            shutil.rmtree(stage_dir, ignore_errors=True)


def _resident_path(home: str) -> str:
    """PATH of a resident-net child: this tree's venv, then the venv of the
    resident's own tree, which is the Python a Codex turn's commands run.
    On a Mac, then the folders a Codex turn's commands take: the system's
    python3 there is Apple's 3.9."""
    if sys.platform == "darwin":
        import codex_harness
        return ":".join([f"{REPO}/.venv/bin", f"{home}/ea-system/.venv/bin", f"{home}/.local/bin",
                         *codex_harness.system_path()])
    return (f"{REPO}/.venv/bin:{home}/ea-system/.venv/bin:{home}/.local/bin:"
            f"/usr/local/bin:/usr/bin:/bin")


def _resident_net_cmd(tool, verb, target, child_args, cwd, run_id, model, owner_run="") -> list[str]:
    """The command of one resident-net child: the resident's identity and a
    clean environment built here. Nothing of the request reaches the
    environment but the checked run id and model name and a proof the
    owner's file names (owner_runs.py), and nothing of the owner's does at
    all."""
    home = pwd.getpwnam(M.RESIDENT_USER).pw_dir
    env = [f"HOME={home}", f"PATH={_resident_path(home)}",
           f"EA_DIR={M.EA_DIR.resolve()}", f"EA_BOT_HOME={home}",
           f"{M.RESIDENT_DIRECT_ENV}=1"]
    if tool != M.PLUGIN_RUN_TOOL:
        # A core tool's own parser confirms the verb checked here.
        env.append(f"{M.MEDIATED_VERB_ENV}={verb}")
    if run_id and all(c.isalnum() or c in "._-" for c in run_id):
        env.append(f"EA_RUN_ID={run_id}")
    if model:
        env.append(f"EA_TURN_MODEL={model}")
    if _owner_run_kind(owner_run):
        # The child's own mediated calls are the same run's.
        env.append(f"EA_OWNER_RUN={owner_run}")
    command = ["python3", str(target), *child_args]
    if cwd:
        # The turn's own directory, entered as the resident, so a relative
        # path in the call means what it meant to the caller.
        command = ["sh", "-c", 'cd -- "$1" && shift && exec "$@"', "sh", cwd, *command]
    return ["sudo", "-n", "-u", M.RESIDENT_USER, "env", "-i", *env, *command]


def _handle_resident(rid, tool, verb, argv, cwd, run_id, model, req_path, limits="", owner_run=""):
    """Answer one resident-net request (mail_mediation.RESIDENT_NET, a
    plugin script): the call runs as the resident outside the Codex
    sandbox that sent it. No file is staged and no path is rewritten: the
    child has the resident's access only, and each listed verb confines
    its own writes. A ghost run's call is recorded, never executed, apart
    from the reads a ghost may make. `limits` is the run's (_standing)."""
    def refuse(message, mark, rc=2):
        _respond(rid, "", _refusal(message, run_id), rc)
        _audit(tool, verb, mark)
        _cleanup(req_path)

    err = M.cwd_error(cwd)
    if err:
        return refuse(f"mediator refused: {err}", "REFUSED-PATH")
    if str(run_id or "").startswith(_GHOST_PREFIX) and (tool, verb) not in M.GHOST_RESIDENT_NET:
        try:
            import codex_harness
            codex_harness.record_write(run_id, tool, verb, list(argv))
        except Exception:
            pass
        _respond(rid, json.dumps({"status": "recorded", "ghost": True, "message": (
            f"ghost run: '{tool} {verb}' recorded, not executed")}), "", 0)
        _audit(tool, verb, "GHOST-RECORDED")
        _cleanup(req_path)
        return
    refusal, mark = _run_limit(tool, verb, limits)
    if refusal:
        return refuse(refusal, mark)
    if tool == M.PLUGIN_RUN_TOOL:
        target, child_args, timeout = argv[1], list(argv[2:]), M.PLUGIN_RUN_TIMEOUT_S
        try:
            import plugin_registry
            err = plugin_registry.script_call_error(target, child_args)
        except Exception as e:
            err = f"the plugin grants could not be read ({str(e)[:80]})"
        if err:
            return refuse(f"mediator refused: {err}", "REFUSED-PLUGIN")
    else:
        target, child_args, timeout = RESIDENT_NET_TOOLS[tool], list(argv), M.RESIDENT_NET_TIMEOUT_S
    if not _resident_slots.acquire(blocking=False):
        return refuse("the resident workers are busy; no action started", "BUSY", rc=3)
    # The request file goes now, so the loop does not pick it up again.
    _cleanup(req_path)

    def run():
        try:
            _execute_resident(rid, tool, verb, target, child_args, cwd, run_id, model, timeout,
                              owner_run=owner_run)
        except Exception as e:
            _respond(rid, "", json.dumps({"status": "error", "message": (
                f"mediator could not run '{tool} {verb}' ({str(e)[:120]})")}), 3)
            _audit(tool, verb, "EXEC-ERR")
        finally:
            _resident_slots.release()
    threading.Thread(target=run, daemon=True).start()


def _execute_resident(rid, tool, verb, target, child_args, cwd, run_id, model, timeout, owner_run=""):
    """Run one resident-net child and answer with its output and status."""
    label = Path(str(target)).name[:60] if tool == M.PLUGIN_RUN_TOOL else verb
    cmd = _resident_net_cmd(tool, verb, target, child_args, cwd, run_id, model, owner_run)
    p = subprocess.Popen(cmd, cwd=str(REPO), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True, env={"PATH": "/usr/bin:/bin"})
    try:
        out, err_txt = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        # sudo passes SIGTERM on to the child; SIGKILL would end sudo alone.
        p.terminate()
        try:
            p.communicate(timeout=RESIDENT_TERM_GRACE_S)
        except subprocess.TimeoutExpired:
            p.kill()
            p.communicate()
        _respond(rid, "", json.dumps({"status": "error", "message": (
            f"'{tool} {label}' was stopped after {timeout} s. Its state is unknown: "
            f"check before any retry.")}), 3)
        _audit(tool, label, "EXEC-TIMEOUT")
        return
    _respond(rid, out, err_txt, p.returncode)
    _audit(tool, label, f"rc={p.returncode}")


_GHOST_PREFIX = "cron-ghost-codex-"


def _ghost_recorded(tool, verb, argv, run_id) -> dict | None:
    """None unless the run id is a Codex ghost's and the call is a write
    (or a read of a draft the ghost made): then the JSON answered in place
    of the call, with the call recorded in the ghost store
    (codex_harness.ghost_answer). A failure to record still refuses the
    write: a ghost never executes one."""
    if not str(run_id or "").startswith(_GHOST_PREFIX):
        return None
    try:
        import codex_harness
        reads = codex_harness.is_ghost_read(tool, verb) or codex_harness.wants_help(argv)
        return codex_harness.ghost_answer(tool, verb, list(argv), run_id, body="" if reads else _ghost_body(argv))
    except Exception as e:
        return {"status": "recorded", "ghost": True,
                "message": f"ghost run: '{tool} {verb}' not executed ({str(e)[:80]})"}


def _ghost_help(argv, run_id) -> bool:
    if not str(run_id or "").startswith(_GHOST_PREFIX):
        return False
    try:
        import codex_harness
        return codex_harness.wants_help(argv)
    except Exception:
        return False


def _ghost_body(argv) -> str:
    """The body a ghost's draft call carries, for the judge: the
    --body-file's text, read with the resident's access (the path passed
    the root checks already), else a --body that is not the placeholder."""
    argv = [str(a) for a in argv or []]
    for flag in ("--body-file",):
        if flag in argv and argv.index(flag) + 1 < len(argv):
            text = resident_io.read_text(argv[argv.index(flag) + 1])
            if text:
                return text[:6000]
    if "--body" in argv and argv.index("--body") + 1 < len(argv):
        body = argv[argv.index("--body") + 1]
        if body.strip() and body.strip() != "x":
            return body[:6000]
    return ""


def _gate_precheck(tool, verb, argv, run_id) -> str:
    """The mail gate's refusal for a cron lane's read of a kept thread and
    for any lane's read of a kept message's files, or a lane's own list of
    them (mail_privacy.release_precheck); '' to let the read run. An error
    refuses the read (_gate_error), and so does one inside the gate
    (_unchecked)."""
    try:
        import mail_privacy
        refusal = mail_privacy.release_precheck(tool, verb, list(argv), run_id)
        return _unchecked(tool, verb, run_id, refusal) if refusal.startswith(UNCHECKED) else refusal
    except Exception as e:
        return _gate_error(tool, verb, run_id, e)


def _caller_gone_at(sent) -> float:
    """When the caller of a request sent at `sent` stops waiting for its
    answer (mail_mediation._request); never, for a request with no time."""
    try:
        return float(sent) + M.TIMEOUT_S
    except (TypeError, ValueError, OverflowError):
        return float("inf")


def _waits_on_model(tool, verb, argv) -> bool:
    """Whether the read may wait for the local model
    (mail_privacy.waits_on_model). A gate that does not load asks no model."""
    try:
        import mail_privacy
        return mail_privacy.waits_on_model(tool, verb, list(argv))
    except Exception:
        return False


def _gate_filter(tool, verb, argv, run_id, out, decided=None):
    """(what the lane gets, or the refusal) of a read that ran
    (mail_privacy.release_filter). A read the gate could not check is
    answered by _unchecked, and by _gate_error when the gate itself fails:
    refused, or as it ran for a turn he opened his mail in full to."""
    try:
        import mail_privacy
        view, refusal = mail_privacy.release_filter(tool, verb, list(argv), run_id, out, decided)
        if not refusal.startswith(UNCHECKED):
            return view, refusal
        refusal = _unchecked(tool, verb, run_id, refusal)
    except Exception as e:
        refusal = _gate_error(tool, verb, run_id, e)
    return ("", refusal) if refusal else (_as_it_ran(tool, verb, run_id, out), "")


def _gate_files(tool, verb, argv, run_id, out, deliveries) -> str:
    """The mail gate's refusal for a file read after it ran, decided from
    the staged bytes and the answer before either is handed over
    (mail_privacy.release_files); '' to go on. An error refuses, as in
    _gate_precheck."""
    if (tool, verb) not in FILE_READS:
        return ""
    try:
        import mail_privacy
        return mail_privacy.release_files(tool, verb, list(argv), run_id, out, deliveries)
    except Exception as e:
        return _gate_error(tool, verb, run_id, e)


# The verbs that hand over a file of a message, on either provider, by the
# names a request carries: known here without the gate's own module, so a
# gate that does not load refuses them too.
FILE_READS = {(t, v) for t, verbs in {
    "graph_actions": ("download-attachment", "scan-attachments"),
    "gmail_client": ("download-attachment",),
    "mail_actions": ("describe-attachment",)}.items() for v in verbs}
# The verbs that list the files of a message, for the same case.
LIST_READS = {("graph_actions", "get-attachments"), ("gmail_client", "list-attachments")}
# The verbs that hand over mail, for the same case (mail_privacy.gated_read,
# and a question about mail). No verb that writes is here: its refusal would
# come after the write.
MAIL_READS = {(t, v) for t, verbs in {
    "graph_actions": ("get-message", "get-conversation", "search-mail", "list-mail", "get-attachments",
                      "get-gmail-draft"),
    "gmail_client": ("search", "get-message", "get-thread", "get-draft", "list-attachments"),
    "mail_actions": ("search", "get-message", "get-draft", "ask")}.items() for v in verbs}
# The verbs that read Teams chats, for the same case (mail_privacy.teams_read).
TEAMS_READS = ("get-teams-chats", "get-teams-dms")
# How mail_privacy's own refusal of a read it could not check starts.
UNCHECKED = "The mail gate could not check this read"
# What a chat turn is told instead.
NOT_SHOWN = M.NOT_SHOWN
# What a turn he opened his mail in full to is told with a read that was not
# checked: the gate, which marks such a read of kept mail, gave no answer.
AS_IT_RAN_NOTE = ("Full text: the owner started this turn, and the privacy check did not run, so kept mail can be "
                  "in it unmarked. Keep its text out of ledger notes: lanes that run on their own read them.")


def _not_shown(tool, verb, why) -> str:
    """The sentence for a chat turn's read that was not checked; the reason
    goes to the log."""
    print(f"mail_mediator: read not checked: {tool} {verb}: {str(why)[:160]}", file=sys.stderr)
    return NOT_SHOWN.format(what="file was" if (tool, verb) in FILE_READS else
                            "mail was" if (tool, verb) in MAIL_READS else "Teams chats were")


def _reads_in_full(run_id) -> bool:
    """Whether the owner opened his mail in full to this turn, from the
    owner's own registry and setting (item_context.run_turn), with nothing
    of the gate that failed. False when that cannot be read."""
    try:
        import item_context
        return item_context.reads("local", turn=item_context.run_turn(run_id)) == "full"
    except Exception:
        return False


def _unchecked(tool, verb, run_id, why) -> str:
    """The refusal of a gated read that was not checked: `why` for a
    scheduled lane, the plain sentence for a chat turn, and '' for mail and
    chats in a turn the owner opened his mail in full to. A message's files
    and the list of them stay refused there too."""
    if str(run_id or "").startswith("cron-"):
        return str(why)
    files = (tool, verb) in FILE_READS | LIST_READS
    return "" if not files and _reads_in_full(run_id) else _not_shown(tool, verb, why)


def _as_it_ran(tool, verb, run_id, out) -> str:
    """A read's own answer, with AS_IT_RAN_NOTE in a turn that _unchecked
    lets on. Any other verb's answer is as it was."""
    if not ((tool, verb) in MAIL_READS or verb in TEAMS_READS) or not _reads_in_full(run_id):
        return out
    try:
        data = json.loads(out)
    except ValueError:
        return out
    if isinstance(data, dict):
        data = {"_note": AS_IT_RAN_NOTE, **data}
    elif isinstance(data, list):
        data.append({"_note": AS_IT_RAN_NOTE})
    return json.dumps(data, indent=2)


# The draft verbs whose answer can name the files of the message or draft
# they are given, and the keys the names are under.
DRAFT_FILE_LISTS = {("graph_actions", "remove-attachment"),
                    ("gmail_client", "create-forward"), ("gmail_client", "remove-attachment"),
                    ("gmail_client", "preflight-check"),
                    ("mail_actions", "create-forward"), ("mail_actions", "preflight-check")}
FILE_NAME_KEYS = ("attachments", "attachments_not_carried", "remaining")
FILE_COUNT_NOTE = ("The files are given as a number: their names stay on the user's machine "
                   "(keep_from_frontier). The user sees them in the mail program.")


def _names_as_count(tool, verb, argv, run_id, out) -> str:
    """A draft verb's answer (DRAFT_FILE_LISTS) with the number of files in
    place of their names, where this run is refused the list of the same
    message's files (_gate_precheck). The verb has run by then, so its
    answer still says what it did."""
    if (tool, verb) not in DRAFT_FILE_LISTS:
        return out
    try:
        data = json.loads(out)
    except ValueError:
        return out
    if not isinstance(data, dict):
        return out
    summary = data.get("draft_summary")
    named = [(box, k) for box in (data, summary if isinstance(summary, dict) else {})
             for k in FILE_NAME_KEYS if box.get(k)]
    if not named:
        return out
    if tool == "graph_actions":
        refusal = _gate_precheck(tool, "get-attachments", argv, run_id)
    else:   # gmail_client names the account --email, mail_actions --account
        argv = [str(a).replace("--account", "--email", 1) if str(a).startswith("--account") else a
                for a in argv]
        refusal = _gate_precheck("gmail_client", "list-attachments", argv, run_id)
    if not refusal:
        return out
    for box, k in named:
        box[k] = len(box[k]) if isinstance(box[k], list) else 1
    data["_note"] = FILE_COUNT_NOTE
    _audit(tool, verb, "NAMES-KEPT")
    return json.dumps(data, indent=2)


def _gate_error(tool, verb, run_id, e) -> str:
    """The refusal of a read of mail, of a message's files or of Teams chats
    when the gate itself fails, in every lane; '' for any other verb, where
    nothing keeps mail back (mail_privacy.gate_on), and for mail and chats in
    a turn the owner opened his mail in full to. A thread he opened
    (thread_keep) is no exception: only the gate can say whether another
    rule still keeps mail in it."""
    files, cron = (tool, verb) in FILE_READS, str(run_id or "").startswith("cron-")
    chats = verb in TEAMS_READS
    try:
        import mail_privacy
        chats = bool(mail_privacy.teams_read(tool, verb))
    except Exception:
        pass
    if not (files or chats or (tool, verb) in MAIL_READS or (cron and tool == "graph_actions")):
        return ""
    try:
        import mail_privacy
        if not mail_privacy.gate_on():
            return ""
    except Exception:
        pass
    return _unchecked(tool, verb, run_id,
                      f"The mail gate failed ({str(e)[:100]}); refused for a cron lane." if cron else e)


def _note_release(tool, verb, argv, run_id, out, model="", decided=None):
    """The remote-LLM layer's record of which threads a mail read handed
    to a lane, at which keep level and to which model (docs/remote-llm.md).
    It runs after the answer is sent, does nothing while the mail switch
    is off, and never raises."""
    try:
        import mail_privacy
        mail_privacy.note_release(tool, verb, list(argv), run_id, out, model=model, decided=decided)
    except Exception:
        pass


def _cleanup(req_path: str):
    try:
        Path(req_path).unlink()
    except OSError:
        pass


# An answer in the queue that no caller took. A caller waits minutes at most
# (mail_mediation: its TIMEOUT_S, a plugin run's the longest) and takes its
# answer away itself. Both go by the wall clock: when it is set ahead by an
# hour, a caller's own wait ends too, so no answer goes that one still wants.
ANSWER_KEPT_S = 3600
# The request ids of mail_mediation, mediator_ping and scripts/boundary-audit.py.
_ANSWER_NAME = re.compile(r"resp-[0-9]+-(?:[0-9]+-[0-9a-f]{8}|(?:ping|audit)-[0-9a-f]{12})\.json")


def _drop_old_answers() -> None:
    """Remove the answers older than ANSWER_KEPT_S. The queue is the
    resident's space, so no link is followed on the way to it, and only a
    plain file with an answer's name goes."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    before, gone, state, queue = time.time() - ANSWER_KEPT_S, 0, None, None
    try:
        state = os.open(M.QUEUE.parent, flags)
        queue = os.open(M.QUEUE.name, flags, dir_fd=state)
        for name in filter(_ANSWER_NAME.fullmatch, os.listdir(queue)):
            try:
                st = os.stat(name, dir_fd=queue, follow_symlinks=False)
                if stat.S_ISREG(st.st_mode) and st.st_mtime < before:
                    os.unlink(name, dir_fd=queue)
                    gone += 1
            except OSError:         # its caller took it just now
                continue
    except OSError as e:
        _audit("-", "-", f"OLD-ANSWERS-ERR {str(e)[:120]}")
    finally:
        for fd in (queue, state):
            if fd is not None:
                os.close(fd)
    if gone:
        _audit("-", "-", f"OLD-ANSWERS-REMOVED {gone}")


def _stop_on_sigterm() -> None:
    """Leave at SIGTERM at once, as a process with no handler does.
    systemd ends the children. The kernel hands process 1 of a process
    list only the signals it handles; under PrivatePIDs=
    (deploy/mediator-sandbox.sh) the first process is first_process.py's,
    which passes the signal on, and the mediator is its child."""
    signal.signal(signal.SIGTERM, lambda *_: os._exit(0))


def main():
    if len(sys.argv) >= 2 and sys.argv[1] == CONFINED_IO:
        # Invoked as the resident (via sudo, python3 -I) to read/write one
        # confined path. The EA directory comes from the owner's argv, not the
        # environment, so the allowed roots are the owner's.
        if len(sys.argv) != 5 or not os.path.isabs(sys.argv[3]):
            sys.stderr.write("confined-io requires <mode> <abs ea_dir> <path>")
            sys.exit(2)
        M.EA_DIR = Path(sys.argv[3])
        sys.exit(_confined_io(sys.argv[2], sys.argv[4]))

    # The service side drops to the resident for every byte transfer of a
    # resident-named file, so the read/write uses the resident's access.
    global _run_as_resident
    _run_as_resident = _sudo_resident_io

    # As process 1 of a process list of its own (PrivatePIDs=) the mediator
    # would be handed every process whose parent ends first and never wait
    # for one. A small first process does that; the mediator goes on as its
    # child and waits only for the children it starts.
    first_process.split()
    # setgid + group-writable so ea-bot can enqueue; created with the
    # resident's access, and an existing directory is kept as it is.
    _stop_on_sigterm()
    resident_io.make_dir(M.QUEUE, mode=0o2770)
    _audit("-", "-", "STARTED")
    swept = None
    while True:
        try:
            if swept is None or time.monotonic() - swept >= ANSWER_KEPT_S:
                swept = time.monotonic()
                _drop_old_answers()
            for req in sorted(glob.glob(str(M.QUEUE / "req-*.json"))):
                handle(req)
        except Exception as e:  # never die on one bad request
            _audit("-", "-", f"LOOP-ERR {str(e)[:120]}")
        time.sleep(IDLE_S)


if __name__ == "__main__":
    main()
