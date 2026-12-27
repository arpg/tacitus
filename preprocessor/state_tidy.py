#!/usr/bin/env python3
"""The state tidy: old scratch files in the assistant's state and log
folders go into a monthly archive and are then removed, by a fixed list of
names (CLASSES). A name the list does not hold is never touched.

Each class names one folder below the EA tree, a pattern for a file name in
that folder (never deeper, except the scratch folder), how long a file
stays after its last change, and what happens then:

  pack  the file goes into `state/tidy-archive/<class>-<YYYYMM>.tar.gz` (the
        month of its last change; the member is `<YYYYMMDDTHHMMSS>-<name>`,
        its last change in UTC), and is removed only once that archive holds
        it whole. An archive goes when its month is KEEP_MONTHS old.
  drop  the file is removed; nothing in it outlives its run.

  class           folder            name                                   kept     then
  brief           state             a .txt with a part brief or brief<n>   30 days  pack
  body            state             a .txt with a part body or body<n>     30 days  pack
  reply           state             reply-*.txt                            30 days  pack
  poll-slots      state             poll-slots-*.json                      30 days  pack
  doc-review      state             doc-review-<n>.md                      30 days  pack
  mcp-reply       state/mcp         reply-<16 hex>.txt                     30 days  pack
  id-handles      state/id-handles  <run>.json                              7 days  drop
  near-miss-log   logs              closure-scrubber-suppressed.log         7 days  pack
  near-miss-seen  logs              closure-scrubber-suppressed-seen.json  31 days  drop
  scratch         state/scratch     any name, in any folder below it       30 days  pack

A part is the text between two of `-`, `_` and `.`; a name matches the first
class of its folder that it fits. Who writes and who reads each class, and
why its time is enough: docs/SETUP.md, "Old scratch files".

The scratch folder is the assistant's own for every file it makes for one
step under a name it picks (CLAUDE.md, "File locations"), so its class goes
by age alone. It is the one class that walks the folders below its own
(never through a link, SCRATCH_DEPTH levels at most): each file by its own
age, the member named with its path below the folder, and a folder there
that is empty and has not changed for the class's time is removed.

What the tidy leaves at the top of `state/`, it counts by kind (documents,
images, scripts: `left_in_state`, numbers only), so the owner sees what the
assistant wrote there under names no class can tell from a document. It
moves and removes none of them.

Only a regular file with one link, owned by the user that runs the sweep,
is taken. A link, a directory, a file with more links and a file of another
user are left as they are, except the two near-miss files, which no code
writes or reads once the closure check keeps them in the owner-private log
folder (closure_scrubber), whoever made them. No folder is reached through a
link. A file is removed only when it is still the file the sweep looked at.

Who does the work. The sweep (`sweep`) runs as the resident, the user that
owns both folders: an owner process removes and writes nothing there with
its own access (docs/security-model.md, "Owner trust rules"), and the sweep refuses
to run in one. The owner's daily tick (scripts/persistence-digest.py, after
the log rotation) calls run(): it reads the switch, starts the sweep as one
child (`sudo -n -u ea-bot /usr/bin/python3 -I <the resident's tree>/
preprocessor/state_tidy.py sweep ...`), takes the counts the child prints
as data, adds a line to its own record (`state-tidy.jsonl` in the
owner-private log folder) and tells the owner. A process that is not the
owner's (an install with one user, a test) sweeps in process.

The switch: `<private_dir>/state-tidy.json`, `{"mode": "report" | "apply" |
"off"}`, written by `state_tidy.py set <mode>`. No file means report: the
tick counts what would go and changes nothing, so an install sees what the
tidy would do before anything is removed. In apply the files go. The owner
is told at most once every TELL_DAYS days, when there is something to say:
an entry in the status light's history on the web chat (the `tidy` event),
a post in the EA channel elsewhere.

    state_tidy.py run [--dry-run]                    the daily step (owner)
    state_tidy.py sweep [--apply] [--ea-dir DIR] [--now TS]
                                                     the work (resident)
    state_tidy.py set report|apply|off               the switch
    state_tidy.py status                             the switch and the last runs
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import tarfile
import time
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

DAY = 86400
ARCHIVE_DIR = "tidy-archive"            # below state/
KEEP_MONTHS = 6
TELL_DAYS = 7
MAX_FILES = 5000                        # files one run takes, over every class
SWITCH_FILE = "state-tidy.json"         # in the owner-private dir
RUNS_FILE = "state-tidy.jsonl"          # in the owner-private log folder
MODES = ("report", "apply", "off")
DEFAULT_MODE = "report"
CHILD_TIMEOUT_S = 600
CHILD_ENV = {"PATH": "/usr/bin:/bin"}
OUT_MAX = 64 * 1024
RESIDENT_SCRIPT = ("ea-system", "preprocessor", "state_tidy.py")
SCRATCH_DEPTH = 6                       # folders below state/scratch the sweep enters
# The kinds of file the sweep counts at the top of state/ when no class
# holds them (left_in_state), by the name's last suffix.
LEFT_KINDS = {
    "documents": ("pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "odt", "ods", "odp", "rtf"),
    "images": ("png", "jpg", "jpeg", "gif", "webp", "svg", "heic"),
    "scripts": ("py", "sh", "out", "err"),
}
_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | _CLOEXEC


def _part(word: str) -> str:
    """A .txt name with `word` (or `word` and digits) as one of its parts."""
    return (r"^(?=[A-Za-z0-9])(?:[A-Za-z0-9._-]*[-_.])?" + word
            + r"\d*(?:[-_.][A-Za-z0-9._-]*)?\.txt$")


@dataclass(frozen=True)
class Cls:
    name: str
    folder: str          # below the EA tree
    pattern: str
    days: int
    how: str             # pack | drop
    label: str           # what the owner reads
    any_owner: bool = False
    deep: bool = False   # the folders below its folder too


CLASSES = (
    Cls("brief", "state", _part("brief"), 30, "pack", "Email briefs"),
    Cls("body", "state", _part("body"), 30, "pack", "Email body files"),
    Cls("reply", "state", r"^reply-[A-Za-z0-9._-]+\.txt$", 30, "pack", "Older reply body files"),
    Cls("poll-slots", "state", r"^poll-slots-[A-Za-z0-9._-]+\.json$", 30, "pack", "Poll answer lists"),
    Cls("doc-review", "state", r"^doc-review-\d+\.md$", 30, "pack", "Copies of documents under review"),
    Cls("mcp-reply", "state/mcp", r"^reply-[0-9a-f]{16}\.txt$", 30, "pack",
        "Reply bodies from your other tools"),
    Cls("id-handles", "state/id-handles", r"^[A-Za-z0-9][A-Za-z0-9._-]*\.json$", 7, "drop",
        "Short-name tables of past runs"),
    Cls("near-miss-log", "logs", r"^closure-scrubber-suppressed\.log$", 7, "pack",
        "The old log of near closes", any_owner=True),
    Cls("near-miss-seen", "logs", r"^closure-scrubber-suppressed-seen\.json$", 31, "drop",
        "The old index of near closes", any_owner=True),
    Cls("scratch", "state/scratch", r"(?s)^.+\Z", 30, "pack", "Scratch files", deep=True),
)
BY_NAME = {c.name: c for c in CLASSES}
_COMPILED = {c.name: re.compile(c.pattern) for c in CLASSES}
_ARCHIVE = re.compile(r"^(?P<cls>[a-z0-9-]+)-(?P<month>\d{6})\.tar\.gz$")
_ARCHIVE_TMP = re.compile(r"^\.[a-z0-9-]+-\d{6}\.tar\.gz\.[0-9a-f]{12}\.tmp$")


def classify(folder: str, name: str) -> Cls | None:
    """The class a name in `folder` belongs to: the first that fits, else None."""
    for c in CLASSES:
        if c.folder == folder and _COMPILED[c.name].match(name):
            return c
    return None


# ── the sweep (the resident) ─────────────────────────────────────────

def _rio():
    try:
        import resident_io
    except ModuleNotFoundError:  # imported as preprocessor.state_tidy
        from preprocessor import resident_io
    return resident_io


def _refuse_owner() -> None:
    """The sweep removes and writes in the resident's folders, which an
    owner process does only with the resident's access: run() starts it as
    the resident."""
    if _rio().is_owner():
        raise PermissionError("the sweep runs as the resident: an owner process starts it "
                              "with state_tidy.py run, which runs it through sudo -n -u ea-bot")


def _uid() -> int:
    return os.geteuid()


def _open_dir(name: str, parent: int | None = None) -> int | None:
    """A folder opened without following a link, when it is a directory of
    this user; None when it is missing. Any other folder raises."""
    try:
        fd = os.open(name, _DIR_FLAGS, dir_fd=parent)
    except FileNotFoundError:
        return None
    if os.fstat(fd).st_uid != _uid():
        os.close(fd)
        raise PermissionError(f"{name} is not a folder of this user")
    return fd


def _open_path(root: int, rel: str) -> int | None:
    fd: int | None = root
    opened: list[int] = []
    try:
        for part in rel.split("/"):
            fd = _open_dir(part, fd)
            if fd is None:
                return None
            opened.append(fd)
        return opened.pop()
    finally:
        for o in opened:
            os.close(o)


def _takes(st: os.stat_result, c: Cls) -> bool:
    return (stat.S_ISREG(st.st_mode) and st.st_nlink == 1
            and (c.any_owner or st.st_uid == _uid()))


def _same(dfd: int, name: str, st: os.stat_result, c: Cls) -> bool:
    """`name` is still the file the sweep looked at."""
    try:
        now = os.stat(name, dir_fd=dfd, follow_symlinks=False)
    except OSError:
        return False
    return (_takes(now, c) and (now.st_dev, now.st_ino, now.st_size, now.st_mtime_ns)
            == (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns))


def _member(name: str, st: os.stat_result) -> str:
    return time.strftime("%Y%m%dT%H%M%S", time.gmtime(st.st_mtime)) + "-" + name


def _archive_name(c: Cls, st: os.stat_result) -> str:
    return f"{c.name}-{time.strftime('%Y%m', time.gmtime(st.st_mtime))}.tar.gz"


def _members(arch: int, name: str) -> dict[str, int]:
    """{member: size} of an archive; {} when there is none. One that does
    not read raises, and no file joins it."""
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | _CLOEXEC, dir_fd=arch)
    except FileNotFoundError:
        return {}
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != _uid():
            raise OSError(f"{name} is not an archive of this user")
        with tarfile.open(fileobj=f, mode="r:gz") as tf:
            return {m.name: m.size for m in tf.getmembers() if m.isfile()}


def _write_archive(arch: int, name: str, have: dict, src: int, todo: list) -> None:
    """The archive again, with its members and each of `todo` ((name, stat,
    member)) that is still the file looked at; written beside it under a
    random name, then renamed over it."""
    tmp = f".{name}.{secrets.token_hex(6)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | _CLOEXEC, 0o640,
                 dir_fd=arch)
    try:
        with os.fdopen(fd, "wb") as raw:
            with tarfile.open(fileobj=raw, mode="w:gz") as out:
                if have:
                    ofd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | _CLOEXEC, dir_fd=arch)
                    with os.fdopen(ofd, "rb") as of, tarfile.open(fileobj=of, mode="r:gz") as old:
                        for m in old.getmembers():
                            if m.isfile():
                                out.addfile(m, old.extractfile(m))
                for fname, st, member in todo:
                    try:
                        sfd = os.open(fname, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | _CLOEXEC,
                                      dir_fd=src)
                    except OSError:
                        continue
                    with os.fdopen(sfd, "rb") as f:
                        now = os.fstat(f.fileno())
                        if (now.st_ino, now.st_size, now.st_mtime_ns) != (st.st_ino, st.st_size,
                                                                          st.st_mtime_ns):
                            continue
                        info = tarfile.TarInfo(member)
                        info.size, info.mtime, info.mode = st.st_size, int(st.st_mtime), 0o640
                        out.addfile(info, f)
            raw.flush()
            os.fsync(raw.fileno())
        os.replace(tmp, name, src_dir_fd=arch, dst_dir_fd=arch)
    except BaseException:
        try:
            os.unlink(tmp, dir_fd=arch)
        except OSError:
            pass
        raise


def _pack(src: int, arch: int, c: Cls, items: list, prefix: str = "") -> list[int]:
    """Each of `items` ((name, stat)) into its month's archive, then removed
    once that archive holds it whole. `prefix` is the path of `src` below
    the class's folder, which the member's name carries. The sizes of
    those removed."""
    groups: dict[str, list] = {}
    for fname, st in items:
        groups.setdefault(_archive_name(c, st), []).append((fname, st, _member(prefix + fname, st)))
    gone = []
    for aname, group in sorted(groups.items()):
        have = _members(arch, aname)
        todo = [g for g in group if g[2] not in have]
        if todo:
            _write_archive(arch, aname, have, src, todo)
            have = _members(arch, aname)
        for fname, st, member in group:
            if have.get(member) == st.st_size and _same(src, fname, st, c):
                os.unlink(fname, dir_fd=src)
                gone.append(st.st_size)
    return gone


def _drop(src: int, c: Cls, items: list) -> list[int]:
    gone = []
    for fname, st in items:
        if _same(src, fname, st, c):
            os.unlink(fname, dir_fd=src)
            gone.append(st.st_size)
    return gone


def _month_index(yyyymm: str) -> int:
    return int(yyyymm[:4]) * 12 + int(yyyymm[4:6]) - 1


def _prune(root: int, now: float, apply: bool) -> int:
    """Archives whose month is KEEP_MONTHS old, and a write cut short a day
    ago: removed in apply, counted in report. The count of archives."""
    state = _open_path(root, "state")
    if state is None:
        return 0
    try:
        arch = _open_dir(ARCHIVE_DIR, state)
    finally:
        os.close(state)
    if arch is None:
        return 0
    try:
        t = time.gmtime(now)
        cutoff = t.tm_year * 12 + t.tm_mon - 1 - KEEP_MONTHS
        dropped = 0
        for name in sorted(os.listdir(arch)):
            m = _ARCHIVE.match(name)
            tmp = _ARCHIVE_TMP.match(name)
            if not (m and m.group("cls") in BY_NAME) and not tmp:
                continue
            st = os.stat(name, dir_fd=arch, follow_symlinks=False)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != _uid():
                continue
            if m and _month_index(m.group("month")) <= cutoff:
                dropped += 1
                if apply:
                    os.unlink(name, dir_fd=arch)
            elif tmp and apply and now - st.st_mtime > DAY:
                os.unlink(name, dir_fd=arch)
        return dropped
    finally:
        os.close(arch)


def _archive_dir(root: int) -> int:
    state = _open_path(root, "state")
    if state is None:
        raise FileNotFoundError("state")
    try:
        try:
            os.mkdir(ARCHIVE_DIR, 0o750, dir_fd=state)
        except FileExistsError:
            pass
        fd = _open_dir(ARCHIVE_DIR, state)
        if fd is None:
            raise FileNotFoundError(ARCHIVE_DIR)
        return fd
    finally:
        os.close(state)


def _row(c: Cls) -> dict:
    """A class's counts; a deep class also counts the folders that went."""
    return {"files": 0, "bytes": 0, "left": 0, **({"folders": 0} if c.deep else {})}


def empty(mode: str) -> dict:
    return {"mode": mode,
            "classes": {c.name: _row(c) for c in CLASSES},
            "left_in_state": {k: {"files": 0, "bytes": 0} for k in LEFT_KINDS},
            "archives_dropped": 0, "errors": []}


def left_kind(name: str) -> str | None:
    """The kind (LEFT_KINDS) a name at the top of state/ that no class
    holds is counted as, by its last suffix; None for any other name."""
    ext = name.rsplit(".", 1)[-1].lower() if "." in name.lstrip(".") else ""
    return next((k for k, exts in LEFT_KINDS.items() if ext in exts), None)


class _Sweep:
    """One pass: the counts, the budget and the archive folder it shares
    between the folders it visits."""

    def __init__(self, root: int, *, apply: bool, now: float):
        self.root, self.apply, self.now = root, apply, now
        self.out = empty("apply" if apply else "report")
        self.budget = MAX_FILES
        self.arch: int | None = None

    def folder(self, dfd: int, folder: str, *, deep: Cls | None = None, prefix: str = "",
               depth: int = 0) -> None:
        """The names of one folder: each past its class's time packed or
        dropped (counted only, in report). `deep` is the class of a folder
        below a deep class's own, which holds every name; its folders are
        entered in turn."""
        picked: dict[str, list] = {}
        below: list[tuple[str, Cls]] = []
        for fname in sorted(os.listdir(dfd)):
            c = deep or classify(folder, fname)
            if c is None and folder != "state":
                continue
            try:
                st = os.stat(fname, dir_fd=dfd, follow_symlinks=False)
            except OSError:
                continue
            if c is None:
                kind = left_kind(fname) if folder == "state" and stat.S_ISREG(st.st_mode) else None
                if kind:
                    self.out["left_in_state"][kind]["files"] += 1
                    self.out["left_in_state"][kind]["bytes"] += st.st_size
                continue
            row = self.out["classes"][c.name]
            if c.deep and stat.S_ISDIR(st.st_mode) and depth < SCRATCH_DEPTH:
                below.append((fname, c))
                continue
            if not _takes(st, c) or self.now - st.st_mtime < c.days * DAY or self.budget <= 0:
                row["left"] += 1
                continue
            self.budget -= 1
            picked.setdefault(c.name, []).append((fname, st))
        for cname, items in picked.items():
            self._take(dfd, BY_NAME[cname], items, prefix)
        for name, c in below:
            self._below(dfd, name, c, folder, prefix, depth)

    def _take(self, dfd: int, c: Cls, items: list, prefix: str) -> None:
        row = self.out["classes"][c.name]
        if not self.apply:
            row["files"] += len(items)
            row["bytes"] += sum(st.st_size for _, st in items)
            return
        try:
            if c.how == "drop":
                gone = _drop(dfd, c, items)
            else:
                if self.arch is None:
                    self.arch = _archive_dir(self.root)
                gone = _pack(dfd, self.arch, c, items, prefix)
        except (OSError, tarfile.TarError, EOFError) as e:
            self.out["errors"].append(f"{c.name}: {type(e).__name__}")
            return
        row["files"] += len(gone)
        row["bytes"] += sum(gone)
        row["left"] += len(items) - len(gone)

    def _below(self, dfd: int, name: str, c: Cls, folder: str, prefix: str, depth: int) -> None:
        """A folder below a deep class's own: its names, then the folder
        itself when it is empty and has not changed for the class's time.
        An error names the class, never the folder (a name the assistant
        chose)."""
        row = self.out["classes"][c.name]
        try:
            sub = _open_dir(name, dfd)
        except OSError as e:
            self.out["errors"].append(f"{c.name}: a folder below {folder}: {type(e).__name__}")
            return
        if sub is None:
            return
        try:
            self.folder(sub, folder, deep=c, prefix=f"{prefix}{name}/", depth=depth + 1)
            is_empty = not os.listdir(sub)
            st = os.fstat(sub)
        except OSError as e:
            self.out["errors"].append(f"{c.name}: a folder below {folder}: {type(e).__name__}")
            return
        finally:
            os.close(sub)
        if not is_empty or self.now - st.st_mtime < c.days * DAY:
            return
        if not self.apply:
            row["folders"] += 1
            return
        try:
            now = os.stat(name, dir_fd=dfd, follow_symlinks=False)
            if (now.st_dev, now.st_ino) == (st.st_dev, st.st_ino):
                os.rmdir(name, dir_fd=dfd)
                row["folders"] += 1
        except OSError:
            pass


def sweep(ea_dir, *, apply: bool = False, now: float | None = None) -> dict:
    """One pass over the classes below `ea_dir`. In report it counts what
    would go and changes nothing; in apply it packs and removes. Never
    raises for a file or a class: what failed is named in `errors`.

    classes: {class: {files, bytes, left, folders}}: files and bytes are
    what went (in report: what would go); left counts the names of the
    class that stay (too new, not a plain file, another user's, over
    MAX_FILES); folders counts the empty folders below the scratch folder
    that went. left_in_state: {kind: {files, bytes}} of the names at the
    top of state/ that no class holds, by kind (LEFT_KINDS); never taken."""
    _refuse_owner()
    now = time.time() if now is None else now
    try:
        root = os.open(os.path.realpath(ea_dir), os.O_RDONLY | os.O_DIRECTORY | _CLOEXEC)
    except OSError as e:
        out = empty("apply" if apply else "report")
        out["errors"].append(f"the EA folder does not open: {type(e).__name__}")
        return out
    run = _Sweep(root, apply=apply, now=now)
    out = run.out
    try:
        for folder in dict.fromkeys(c.folder for c in CLASSES):
            try:
                dfd = _open_path(root, folder)
            except OSError as e:
                out["errors"].append(f"{folder}: {type(e).__name__}")
                continue
            if dfd is None:
                continue
            try:
                run.folder(dfd, folder)
            finally:
                os.close(dfd)
        try:
            out["archives_dropped"] = _prune(root, now, apply)
        except OSError as e:
            out["errors"].append(f"{ARCHIVE_DIR}: {type(e).__name__}")
    finally:
        if run.arch is not None:
            os.close(run.arch)
        os.close(root)
    return out


# ── the switch (the owner) ───────────────────────────────────────────

def _ot():
    try:
        import owner_trust
    except ModuleNotFoundError:
        from preprocessor import owner_trust
    return owner_trust


def mode() -> str:
    """The switch: report when no file says otherwise, and when the file
    does not pass the owner checks or does not read."""
    ot = _ot()
    try:
        raw = json.loads(ot.read_owner_file(ot.private_dir() / SWITCH_FILE))
    except FileNotFoundError:
        return DEFAULT_MODE
    except Exception as e:
        print(f"state_tidy: the switch does not read ({type(e).__name__}); report only", file=sys.stderr)
        return DEFAULT_MODE
    got = raw.get("mode") if isinstance(raw, dict) else None
    return got if got in MODES else DEFAULT_MODE


def set_mode(value: str) -> dict:
    if value not in MODES:
        raise ValueError(f"the tidy takes {' | '.join(MODES)}, not {value!r}")
    ot = _ot()
    before = mode()
    private = ot.private_dir()
    private.mkdir(mode=0o700, exist_ok=True)
    ot.write_owner_file(private / SWITCH_FILE, json.dumps({"mode": value}) + "\n", mode=0o600)
    return {"before": before, "after": value}


class WebSettings:
    """The web app's Settings row (`/api/settings/tidy`), served by the bot's
    process, which is the owner's: GET answers the switch and the last run's
    counts, POST `{"mode": "report" | "apply" | "off"}` writes the owner-private
    switch with set_mode, as the shell's `set` does. Only the owner's own web
    chat reaches it (the front end refuses a relayed save)."""

    def get(self) -> dict:
        last = (runs(1) or [None])[-1]
        n, b = totals(last) if last else (0, 0)
        return {"mode": mode(), "last": None if last is None else {
            "at": last.get("at"), "mode": last.get("mode"), "files": n, "bytes": b}}

    def save(self, body, who: dict | None = None) -> dict:
        if not isinstance(body, dict) or set(body) != {"mode"} or body["mode"] not in MODES:
            raise ValueError("The tidy takes Report, On or Off.")
        out = set_mode(body["mode"])
        print(f"state_tidy: Settings set {out['after']} ({str((who or {}).get('credential') or 'unknown')[:20]})",
              file=sys.stderr)
        return {**self.get(), "saved": True}


# ── the daily step (the owner) ───────────────────────────────────────

def _sudo() -> str:
    return "/usr/bin/sudo" if os.path.exists("/usr/bin/sudo") else "sudo"


def _python() -> str:
    try:
        import resident_io
    except ModuleNotFoundError:
        from preprocessor import resident_io
    return resident_io._resident_python()


def resident_argv(*, apply: bool, now: float) -> list[str]:
    """The child that sweeps: the resident's own copy of this file, as the
    resident, isolated (-I), on the EA tree the owner's processes use."""
    ot = _ot()
    script = ot.resident_home().joinpath(*RESIDENT_SCRIPT)
    argv = [_sudo(), "-n", "-u", ot.resident_user(), _python(), "-I", str(script), "sweep",
            "--ea-dir", os.path.realpath(ot.ea_dir()), "--now", str(int(now))]
    return argv + (["--apply"] if apply else [])


def run_resident(argv: list[str]) -> tuple[int, str, str]:
    """Run the child; (returncode, stdout, stderr). Tests replace RUN."""
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=CHILD_TIMEOUT_S,
                           cwd="/", env=dict(CHILD_ENV))
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return -1, "", f"timed out after {CHILD_TIMEOUT_S}s"
    except OSError as e:
        return -1, "", str(e)


RUN = run_resident


def _count(value) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 10 ** 13 else 0


def clean(text: str, want: str) -> dict | None:
    """The child's answer as data: its last line, the known classes and
    counts only, each a bounded number; None when it is not one."""
    lines = (text or "")[-OUT_MAX:].strip().splitlines()
    try:
        data = json.loads(lines[-1]) if lines else None
    except ValueError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("classes"), dict):
        return None
    out = empty(want)
    for c in CLASSES:
        row = data["classes"].get(c.name)
        if isinstance(row, dict):
            out["classes"][c.name] = {k: _count(row.get(k)) for k in _row(c)}
    left = data.get("left_in_state") if isinstance(data.get("left_in_state"), dict) else {}
    for kind in LEFT_KINDS:
        row = left.get(kind)
        if isinstance(row, dict):
            out["left_in_state"][kind] = {k: _count(row.get(k)) for k in ("files", "bytes")}
    out["archives_dropped"] = _count(data.get("archives_dropped"))
    errors = data.get("errors") if isinstance(data.get("errors"), list) else []
    out["errors"] = [" ".join(e.split())[:200] for e in errors[:20] if isinstance(e, str)]
    return out


def totals(rec: dict) -> tuple[int, int]:
    rows = (rec.get("classes") or {}).values()
    return sum(r.get("files", 0) for r in rows), sum(r.get("bytes", 0) for r in rows)


def _mb(n: int) -> str:
    return "under 0.1 MB" if 0 < n < 50_000 else f"{n / 1e6:,.1f} MB"


def report_line(rec: dict) -> str:
    """The line the tick writes in its log."""
    n, b = totals(rec)
    verb = "removed" if rec["mode"] == "apply" else "would remove"
    head = f"state tidy ({'apply' if rec['mode'] == 'apply' else 'report only'}): {verb} {n:,} files, {_mb(b)}"
    parts = [f"{name} {r['files']} ({_mb(r['bytes'])})" for name, r in rec["classes"].items() if r["files"]]
    folders = sum(r.get("folders", 0) for r in rec["classes"].values())
    tail = f"; empty folders {folders}" if folders else ""
    tail += f"; archives dropped {rec.get('archives_dropped', 0)}" if rec.get("archives_dropped") else ""
    left = left_text(rec)
    tail += f"; left in state, never taken: {left}" if left else ""
    err = f"; errors: {'; '.join(rec['errors'])}" if rec.get("errors") else ""
    on = "" if rec["mode"] == "apply" else "; turn it on in Settings, Home, or with: state_tidy.py set apply"
    return head + (": " + ", ".join(parts) if parts else "") + tail + err + on


def left_text(rec: dict) -> str:
    """The files the sweep left at the top of state/ by kind, in words
    ('3 documents (1.2 MB), 2 images (0.4 MB)'); '' when there are none."""
    rows = rec.get("left_in_state") or {}
    return ", ".join(f"{r['files']:,} {kind} ({_mb(r['bytes'])})" for kind in LEFT_KINDS
                     if (r := rows.get(kind) or {}).get("files"))


def _runs_path() -> Path:
    import log_paths
    return log_paths.owner_log(RUNS_FILE)


def runs(limit: int = 60) -> list[dict]:
    try:
        lines = _runs_path().read_text().splitlines()[-limit:]
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out


def _record(rec: dict) -> None:
    try:
        fd = os.open(_runs_path(), os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | _CLOEXEC,
                     0o600)
        with os.fdopen(fd, "a") as f:
            f.write(json.dumps(rec, sort_keys=True) + "\n")
    except OSError as e:
        print(f"state_tidy: the record was not written: {type(e).__name__}", file=sys.stderr)


def _since_told(past: list[dict]) -> list[dict]:
    out = []
    for rec in reversed(past):
        if rec.get("told"):
            break
        out.append(rec)
    return list(reversed(out))


def tell_due(past: list[dict], now: float) -> bool:
    for rec in reversed(past):
        if rec.get("told"):
            return now - float(rec.get("at") or 0) >= TELL_DAYS * DAY
    return True


def tell_text(rec: dict, past: list[dict]) -> str:
    """What the owner reads; '' when there is nothing to say. In report the
    latest count; in apply what went since the last time he was told."""
    if rec["mode"] == "apply":
        recs = [r for r in _since_told(past) if r.get("mode") == "apply"] + [rec]
        rows = {c.name: [sum(((r.get("classes") or {}).get(c.name) or {}).get(k, 0) for r in recs)
                         for k in ("files", "bytes")] for c in CLASSES}
    else:
        rows = {name: [r["files"], r["bytes"]] for name, r in rec["classes"].items()}
    n, b = sum(v[0] for v in rows.values()), sum(v[1] for v in rows.values())
    if not n:
        return ""
    if rec["mode"] == "apply":
        lines = [f"Tidy: I removed {n:,} old scratch files ({_mb(b)}) from my folders."]
    else:
        lines = [f"Tidy: {n:,} old scratch files ({_mb(b)}) in my folders can go. "
                 "I removed nothing: the tidy only reports for now."]
    lines += [f"- {BY_NAME[name].label}: {v[0]:,} ({_mb(v[1])})" for name, v in rows.items() if v[0]]
    lines.append(f"Each email and document file goes into a monthly archive first "
                 f"(state/{ARCHIVE_DIR}), and the archive stays {KEEP_MONTHS} months.")
    left = left_text(rec)
    if left:
        lines.append(f"The tidy never removes these files in my state folder: {left}. "
                     "I now put new documents in my docs folder and new scratch files in "
                     "state/scratch. Move or delete the old files yourself.")
    if rec["mode"] != "apply":
        lines.append("To turn it on, open Settings, Home, and set Tidy old scratch files to On.")
    return "\n".join(lines)


def tell(text: str) -> bool:
    try:
        import chat_alerts
        return bool(chat_alerts.post_to_chat("personal", text, light="tidy"))
    except Exception as e:
        print(f"state_tidy: the report did not post: {str(e)[:160]}", file=sys.stderr)
        return False


def run(*, dry_run: bool = False, now: float | None = None, post: bool = True) -> dict:
    """The daily step: the switch, the sweep (as the resident), the report
    line, the record and, when due, the owner told. `dry_run` counts only
    and keeps no record."""
    now = time.time() if now is None else now
    switch = mode()
    if switch == "off":
        print("state tidy: off")
        return {"mode": "off"}
    apply = switch == "apply" and not dry_run
    want = "apply" if apply else "report"
    if _rio().is_owner():
        rc, out, err = RUN(resident_argv(apply=apply, now=now))
        rec = clean(out, want)
        if rec is None:
            rec = empty(want)
            rec["errors"].append(f"the sweep did not answer (exit {rc}): {' '.join((err or '').split())[-200:]}")
    else:
        try:
            rec = clean(json.dumps(sweep(_ot().ea_dir(), apply=apply, now=now)), want) or empty(want)
        except Exception as e:
            rec = empty(want)
            rec["errors"].append(f"the sweep failed: {type(e).__name__}")
    rec["at"] = int(now)
    print(report_line(rec))
    if dry_run:
        return rec
    past = runs()
    text = tell_text(rec, past) if post and tell_due(past, now) else ""
    rec["told"] = bool(text) and tell(text)
    _record(rec)
    return rec


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="the daily step: the sweep as the resident, the report, the tell")
    r.add_argument("--dry-run", action="store_true", help="count what would go; change nothing")
    s = sub.add_parser("sweep", help="the work itself, as the resident; prints one JSON line")
    s.add_argument("--apply", action="store_true", help="pack and remove (else count only)")
    s.add_argument("--ea-dir", help="the EA tree (default: EA_DIR, else ~/.ea)")
    s.add_argument("--now", type=float, help="the time to count ages from (seconds)")
    st = sub.add_parser("set", help="the switch")
    st.add_argument("mode", choices=MODES)
    sub.add_parser("status", help="the switch and the last runs")
    a = ap.parse_args(argv)
    if a.cmd == "sweep":
        try:
            res = sweep(a.ea_dir or _ot().ea_dir(), apply=a.apply, now=a.now)
        except PermissionError as e:
            print(f"state_tidy: {e}", file=sys.stderr)
            return 2
        print(json.dumps(res, sort_keys=True))
        return 1 if res["errors"] else 0
    if a.cmd == "set":
        print(json.dumps(set_mode(a.mode)))
        return 0
    if a.cmd == "status":
        print(json.dumps({"mode": mode(), "last": runs(5)}, indent=2))
        return 0
    rec = run(dry_run=a.dry_run)
    return 1 if rec.get("errors") else 0


if __name__ == "__main__":
    sys.exit(main())
