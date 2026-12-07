#!/usr/bin/env python3
"""Watched transcript folders: the owner's job that finds new meeting
transcripts and offers them (docs/transcripts.md).

The owner names one or more folders where meeting transcripts land: the
folder a browser downloads Zoom's transcript to, a recorder app's
transcript folder, a synced cloud folder. A pass (tick()) runs as the
owner, from the bot's minute step (bot_tick(), the bot's hook) or from a
cron line, and:

  1. reads the owner's folder list (`<private_dir>/transcripts.json`, which
     the resident cannot reach) and checks each folder again
     (folder_refusal): never `/`, the home folder or a folder above it, a
     hidden folder, a system folder, the resident's space or the owner's
     private folder;
  2. lists each folder and its subfolders MAX_DEPTH deep, without
     following a link, and keeps the files whose name may be a transcript's
     (transcript_formats.name_refusal);
  3. takes a file only when it is stable: unchanged for STABLE_S seconds
     by both its modification and its change time, so a file still being
     written or just renamed into place waits for the next pass;
  4. takes each file once: the seen index (`<private_dir>/
     transcript-watch.json`) holds each path with its size, modification
     time and SHA-256, and each content hash. A path seen with the same
     size and time is not read again; content seen under any path is not
     offered again. A folder's first pass records the files older than
     BACKFILL_S as there before, and offers none of them;
  5. reads the file (no link followed, at most transcript_formats.MAX_BYTES)
     and keeps it only when it is a meeting transcript by its content
     (transcript_formats.detect);
  6. copies that one file, with the resident's own access (resident_io),
     into `<EA_DIR>/uploads/transcripts/<offer id>/`, with its turns in one
     shape beside it (`turns.json`), and adds the offer to the offers index
     the assistant reads (transcript_offer.py). Nothing else of the folder
     reaches the resident;
  7. matches the calendar event at the transcript's time (the owner's
     calendar read, accounts.calendar()), so the line can name the meeting;
  8. offers the day's new transcripts as one batch: a card with Import and
     Skip that the bot posts in the main conversation (staged in
     `<private_dir>/transcript-posts.json`, claimed by bot_tick()), or,
     with no bot step seen in BOT_FRESH_S (an install that runs the pass
     from cron alone), the same offer as a plain post that the owner
     answers in words. With automatic import on (`auto_import`), the bot
     files each one at once under a line that is its receipt; with no bot
     step the line says where the copy is.

A press runs act() in the bot's process: Import files each transcript of
the batch as a dropped file is filed (transcript_offer.hand_to_intake: the
bot's file-drop part reads it as the resident, matches its project,
records it, posts the receipt and gives it its turn), or, with no such
part, hands it back to the bot as an upload for a turn in the
conversation; Skip empties the assistant's copy and records the skip. The
seen index keeps every file, so neither is ever offered again.

The folders change only by the owner: his shell (the CLI below), the
Settings page (WebSettings: add_folder, remove_folder, set_auto in the
bot's process), or his own words in chat. A resident process that runs add-folder,
remove-folder or auto stages the change (owner_staged.py); the bot applies
it after the turn when its --quote is the owner's own words in his message
and names the folder (its path or its last part).

CLI:

    transcript_watch.py add-folder --path <folder> [--quote "<owner's words>"]
    transcript_watch.py remove-folder --path <folder> [--quote "<owner's words>"]
    transcript_watch.py auto --enabled on|off [--quote "<owner's words>"]
    transcript_watch.py status [--json]
    transcript_watch.py tick [--dry-run]

On macOS a folder under Documents, Downloads or Desktop, or in iCloud
Drive, needs the owner's privacy permission for the program that reads it
(System Settings, Privacy & Security, Full Disk Access or Files and
Folders): the bot's Python for the bot's step, /usr/sbin/cron for a cron
line. A pass that is refused says so once, with the program's path.
"""
from __future__ import annotations

import argparse
import contextlib
import errno
import hashlib
import json
import os
import re
import stat
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import owner_trust as _owner_trust  # noqa: E402
import resident_io as _rio  # noqa: E402
import transcript_formats as _tf  # noqa: E402
import transcript_offer as _to  # noqa: E402

CONFIG_NAME = "transcripts.json"
STATE_NAME = "transcript-watch.json"
POSTS_NAME = "transcript-posts.json"
BEAT_NAME = "transcript-bot.json"
TICK_LOCK = ".transcript-watch.tick.lock"
VIEW_REL = ("state", "transcript-folders.json")

STABLE_S = 60
BACKFILL_S = 24 * 3600
MAX_DEPTH = 2
MAX_DIR_ENTRIES = 20000
MAX_DIRS = 400
MAX_CANDIDATES = 4000
MAX_READS = 40
BOT_FRESH_S = 300
FILES_KEEP_S = 60 * 86400
OFFERS_KEEP_S = 120 * 86400
MAX_FOLDERS = 10
MAX_PRESS_OFFERS = 20
# The calendar is read for this much around a transcript's time.
CAL_BEFORE_S = 6 * 3600
CAL_AFTER_S = 3600
# A meeting matched from the file's saved time ended at most this long
# before the file was saved (a transcript downloaded later in the day).
SAVED_WINDOW_S = 6 * 3600
SYSTEM_ROOTS = ("/bin", "/boot", "/dev", "/etc", "/lib", "/lib32", "/lib64", "/opt", "/proc",
                "/root", "/run", "/sbin", "/srv", "/sys", "/usr", "/var", "/System",
                "/Library", "/private", "/Applications", "/cores")
# Folders under a macOS home that hold the owner's secrets or other mail.
MAC_PRIVATE = ("Library/Keychains", "Library/Mail", "Library/Messages", "Library/Cookies",
               "Library/Safari", "Library/Accounts", "Library/Containers/com.apple.mail")
AUTO_WORDS = ("auto", "automatic", "automatically", "import")
SOURCES = ("owner", "chat", "settings")

_GMT_RE = re.compile(r"GMT(\d{8})-(\d{6})")
_LOCAL_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})[ _T](\d{2})[.:\-](\d{2})(?:[.:\-](\d{2}))?")
_EPOCH_RE = re.compile(r"(?<!\d)(1[5-9]\d{8})(?!\d)")


class Refused(ValueError):
    """A folder or a setting the owner's process will not take."""


def _owner() -> bool:
    return bool(_owner_trust.is_owner_process())


def _private() -> Path:
    return _owner_trust.private_dir()


def _now() -> float:
    return time.time()


def _iso(ts: float | datetime | None, tz=timezone.utc) -> str | None:
    if ts is None:
        return None
    d = ts if isinstance(ts, datetime) else datetime.fromtimestamp(ts, timezone.utc)
    return d.astimezone(tz).replace(microsecond=0).isoformat()


def _zone():
    try:
        import user_tz
        return user_tz.zone()
    except Exception:
        return timezone.utc


# ── the owner's files ─────────────────────────────────────────────────

def _read_json(name: str, default):
    try:
        raw = _owner_trust.read_owner_file(_private() / name)
    except FileNotFoundError:
        return default
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return default
    return doc if isinstance(doc, type(default)) else default


def _update_json(name: str, fn, default) -> None:
    """fn(doc) changes the owner's file in place, under its lock."""
    def change(old: str):
        try:
            doc = json.loads(old) if old.strip() else default
        except ValueError:
            doc = default
        if not isinstance(doc, type(default)):
            doc = default
        fn(doc)
        return json.dumps(doc, ensure_ascii=False, indent=1) + "\n"
    _owner_trust.check_owner_dir(_private())
    _owner_trust.update_owner_file(_private() / name, change)


def _default_config() -> dict:
    return {"folders": [], "auto_import": False}


def load_config() -> dict:
    """The owner's folder list and settings (owner process). A resident
    process gets the empty default: the list is not its to read."""
    if not _owner():
        return _default_config()
    cfg = _read_json(CONFIG_NAME, _default_config())
    folders = [f for f in cfg.get("folders") or [] if isinstance(f, dict) and f.get("path")]
    return {"folders": folders[:MAX_FOLDERS], "auto_import": cfg.get("auto_import") is True}


# ── which folders may be watched ──────────────────────────────────────

def resolve_folder(raw: str) -> Path:
    """The folder a path names, `~` read as the owner's own home (the passwd
    home, not $HOME), links in it resolved."""
    s = str(raw or "").strip()
    if not s or "\x00" in s or "\n" in s:
        raise Refused("Give the folder's full path.")
    if s == "~" or s.startswith("~/"):
        s = str(_owner_trust.owner_home()) + s[1:]
    p = Path(s)
    if not p.is_absolute():
        raise Refused("Give the folder's full path, such as ~/Documents/Zoom.")
    return Path(os.path.realpath(p))


def _inside(path: Path, root: Path) -> bool:
    try:
        return path == root or path.is_relative_to(root)
    except (OSError, ValueError):
        return False


def folder_refusal(path: Path) -> str:
    """Why the owner's process will not watch this resolved folder, in
    plain words, or ''."""
    home = Path(os.path.realpath(_owner_trust.owner_home()))
    if str(path) == "/" or _inside(home, path):
        return "That folder is too wide. Name the folder the transcripts go into."
    if any(part.startswith(".") for part in path.parts[1:]):
        return "That is a hidden folder. Name a folder you can see in Finder or Files."
    # A root is matched as named and as it resolves: on macOS /etc and /var
    # are links into /private, and the path here is already resolved.
    roots = {Path(r) for r in SYSTEM_ROOTS} | {Path(os.path.realpath(r)) for r in SYSTEM_ROOTS}
    if any(_inside(path, r) for r in roots) and not _inside(path, home):
        if not str(path).startswith(("/Volumes/", "/mnt/", "/media/")):
            return "That is a system folder. Name a folder in your home or on a drive."
    roots = [Path(os.path.realpath(r)) for r in _owner_trust.resident_roots()]
    if any(_inside(path, r) for r in roots):
        return "That folder is in the assistant's own space. Name a folder of yours."
    if _inside(path, Path(os.path.realpath(_private()))):
        return "That is your private folder. Name another folder."
    if any(_inside(path, home / m) for m in MAC_PRIVATE):
        return "That folder holds private app data. Name another folder."
    try:
        st = os.stat(path)
    except PermissionError:
        return _permission_words(path)
    except OSError:
        return "That folder does not exist."
    if not stat.S_ISDIR(st.st_mode):
        return "That is a file, not a folder."
    if not os.access(path, os.R_OK | os.X_OK):
        return _permission_words(path)
    return ""


def _permission_words(path: Path) -> str:
    if sys.platform == "darwin":
        return (f"macOS does not let Tacitus read {path}. Open System Settings, Privacy & "
                f"Security, Full Disk Access, and allow {sys.executable} (for a cron line, "
                f"/usr/sbin/cron).")
    return f"Tacitus cannot read {path}: permission denied."


# ── changing the folder list (the owner) ──────────────────────────────

def _stamp() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def add_folder(raw: str, *, how: str = "owner", quote: str = "") -> dict:
    """Add a folder to the owner's list (owner process). Raises Refused."""
    if not _owner():
        raise Refused("Only your own process changes the folder list.")
    path = resolve_folder(raw)
    why = folder_refusal(path)
    if why:
        raise Refused(why)
    out: dict = {}

    def fn(cfg: dict) -> None:
        folders = [f for f in cfg.get("folders") or [] if isinstance(f, dict) and f.get("path")]
        if any(f["path"] == str(path) for f in folders):
            out["already"] = True
        else:
            if len(folders) >= MAX_FOLDERS:
                raise Refused(f"At most {MAX_FOLDERS} folders. Remove one first.")
            folders.append({"path": str(path), "added": _stamp(), "how": how,
                            **({"quote": quote[:300]} if quote else {})})
        cfg["folders"] = folders
        cfg.setdefault("auto_import", False)
    _update_json(CONFIG_NAME, fn, _default_config())
    _forget_folder(str(path))
    write_view()
    return {"path": str(path), "already": bool(out.get("already"))}


def remove_folder(raw: str, *, how: str = "owner", quote: str = "") -> dict:
    if not _owner():
        raise Refused("Only your own process changes the folder list.")
    s = str(raw or "").strip()
    try:
        path = str(resolve_folder(s))
    except Refused:
        path = s
    out = {"removed": False}

    def fn(cfg: dict) -> None:
        folders = [f for f in cfg.get("folders") or [] if isinstance(f, dict) and f.get("path")]
        keep = [f for f in folders if f["path"] not in (path, s)]
        out["removed"] = len(keep) != len(folders)
        cfg["folders"] = keep
    _update_json(CONFIG_NAME, fn, _default_config())
    if not out["removed"]:
        raise Refused(f"{s} is not on the list of watched folders.")
    _forget_folder(path)
    write_view()
    return {"path": path, "removed": True}


def set_auto(on: bool, *, how: str = "owner", quote: str = "") -> dict:
    if not _owner():
        raise Refused("Only your own process changes this setting.")

    def fn(cfg: dict) -> None:
        cfg["auto_import"] = bool(on)
        cfg.setdefault("folders", [])
    _update_json(CONFIG_NAME, fn, _default_config())
    write_view()
    return {"auto_import": bool(on)}


def _forget_folder(path: str) -> None:
    """Drop a folder's pass record, so its next first pass sets the
    baseline again (the seen files and hashes stay)."""
    with contextlib.suppress(Exception):
        _update_json(STATE_NAME, lambda st: (st.setdefault("folders", {}).pop(path, None)),
                     _default_state())


# ── the seen index ────────────────────────────────────────────────────

def _default_state() -> dict:
    return {"files": {}, "hashes": {}, "offers": {}, "folders": {}}


def load_state() -> dict:
    st = _read_json(STATE_NAME, _default_state())
    for k, v in _default_state().items():
        if not isinstance(st.get(k), dict):
            st[k] = v
    return st


@dataclass
class Candidate:
    path: Path
    name: str
    folder: Path
    size: int
    mtime: float
    ctime: float
    mtime_ns: int
    parts: tuple = ()


def scan(folder: Path) -> tuple[list[Candidate], str]:
    """The files in `folder` and its subfolders (MAX_DEPTH deep) whose
    name may be a transcript's, and '' or why the folder could not be read.
    No link is followed and no hidden entry is entered. Each directory is
    read whole (MAX_DIR_ENTRIES at most) and its newest entries go first,
    so in a recorder's folder of many recordings the new ones are always
    within the pass's bounds (MAX_DIRS folders, MAX_CANDIDATES files)."""
    out: list[Candidate] = []
    stack = [(folder, 0)]
    dirs = 0
    while stack and dirs < MAX_DIRS and len(out) < MAX_CANDIDATES:
        d, depth = stack.pop(0)
        dirs += 1
        try:
            with os.scandir(d) as it:
                entries = []
                for e in it:
                    if len(entries) >= MAX_DIR_ENTRIES:
                        break
                    if not e.name.startswith("."):
                        entries.append(e)
        except PermissionError:
            if d == folder:
                return [], _permission_words(folder)
            continue
        except OSError as e:
            if d == folder:
                return [], f"Tacitus cannot read {folder}: {e.strerror or e}."
            continue
        rows = []
        for e in entries:
            try:
                if e.is_symlink():
                    continue
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            rows.append((st.st_mtime, e, st))
        rows.sort(key=lambda r: r[0], reverse=True)
        subdirs = []
        for _t, e, st in rows:
            if stat.S_ISDIR(st.st_mode):
                if depth < MAX_DEPTH:
                    subdirs.append((Path(e.path), depth + 1))
                continue
            if not stat.S_ISREG(st.st_mode) or _tf.name_refusal(e.name, st.st_size):
                continue
            if len(out) >= MAX_CANDIDATES:
                break
            out.append(Candidate(Path(e.path), e.name, folder, st.st_size, st.st_mtime,
                                 st.st_ctime, st.st_mtime_ns, Path(e.path).relative_to(folder).parts))
        stack.extend(subdirs)
    return out, ""


def stable(c: Candidate, now: float) -> bool:
    """Unchanged for STABLE_S seconds by its modification and change time
    (a rename into place moves the change time)."""
    return now - max(c.mtime, c.ctime) >= STABLE_S


def read_file(folder: Path, parts: tuple) -> bytes | None:
    """The bytes of a regular file at `parts` below the watched folder, at
    most MAX_BYTES; None for anything else. Each name below the folder is
    opened relative to the one above it without following a link, so a
    folder swapped for a link between the listing and the read leads
    nowhere."""
    cloexec = getattr(os, "O_CLOEXEC", 0)
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | cloexec
    if not parts:
        return None
    try:
        dfd = os.open(folder, dir_flags)
    except OSError:
        return None
    try:
        for part in parts[:-1]:
            nfd = os.open(part, dir_flags | os.O_NOFOLLOW, dir_fd=dfd)
            os.close(dfd)
            dfd = nfd
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0) | cloexec,
                     dir_fd=dfd)
    except OSError:
        return None
    finally:
        os.close(dfd)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > _tf.MAX_BYTES:
            return None
        chunks, total = [], 0
        while True:
            b = os.read(fd, 1 << 16)
            if not b:
                break
            total += len(b)
            if total > _tf.MAX_BYTES:
                return None
            chunks.append(b)
        return b"".join(chunks)
    except OSError:
        return None
    finally:
        os.close(fd)


# ── when the meeting was ──────────────────────────────────────────────

def time_span(c: Candidate, tr: _tf.Transcript, tz) -> tuple[datetime | None, datetime | None, str]:
    """(start, end, how it is known): from a time in the file's name or in
    its folder's name (Zoom's `GMT20261204-210012`, `2026-12-04 14.00.12`, a
    recorder's epoch seconds), else from the transcript's own clock times
    on the file's day, else the file's saved time as its end."""
    dur = tr.duration_s
    if tr.clock_start is not None and tr.clock_end is not None:
        dur = max(dur or 0, tr.clock_end - tr.clock_start) or dur
    parts = [c.name]
    rel = c.path.parent
    for _ in range(2):
        if rel == c.folder or not _inside(rel, c.folder):
            break
        parts.append(rel.name)
        rel = rel.parent
    for part in parts:
        start = _time_in_name(part, tz)
        if start is not None:
            return start, start + timedelta(seconds=dur or 0) if dur else None, "name"
    saved = datetime.fromtimestamp(c.mtime, timezone.utc).astimezone(tz)
    if tr.clock_start is not None:
        day = saved.replace(hour=0, minute=0, second=0, microsecond=0)
        start = day + timedelta(seconds=tr.clock_start)
        if start > saved + timedelta(minutes=5):
            start -= timedelta(days=1)
        span = ((tr.clock_end if tr.clock_end is not None else tr.clock_start) - tr.clock_start) % 86400
        return start, start + timedelta(seconds=span), "clock"
    start = saved - timedelta(seconds=dur) if dur else None
    return start, saved, "saved"


def _time_in_name(part: str, tz) -> datetime | None:
    m = _GMT_RE.search(part)
    if m:
        try:
            return datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S").replace(
                tzinfo=timezone.utc).astimezone(tz)
        except ValueError:
            pass
    m = _LOCAL_RE.search(part)
    if m:
        y, mo, d, h, mi, s = m.groups()
        try:
            return datetime(int(y), int(mo), int(d), int(h), int(mi), int(s or 0), tzinfo=tz)
        except ValueError:
            pass
    m = _EPOCH_RE.search(part)
    if m:
        ts = int(m.group(1))
        if ts <= _now() + 86400:
            return datetime.fromtimestamp(ts, timezone.utc).astimezone(tz)
    return None


# ── the calendar ──────────────────────────────────────────────────────

def _calendar_events(lo: datetime, hi: datetime) -> list:
    """The owner's events between lo and hi (accounts.calendar()); [] when
    the calendar cannot be read."""
    try:
        import accounts
        return list(accounts.calendar().get_calendar_view(start=lo, end=hi) or [])
    except Exception as e:
        print(f"transcript_watch: calendar not read: {str(e)[:160]}", file=sys.stderr)
        return []


def _event_time(v, tz) -> datetime | None:
    if not isinstance(v, dict) or not v.get("dateTime"):
        return None
    s = str(v["dateTime"])
    s = re.sub(r"(\.\d{6})\d+", r"\1", s).replace("Z", "+00:00")
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        return None
    if d.tzinfo is None:
        try:
            from zoneinfo import ZoneInfo
            d = d.replace(tzinfo=ZoneInfo(str(v.get("timeZone") or "UTC")))
        except Exception:
            d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(tz)


def match_meeting(events: list, start: datetime | None, end: datetime | None, how: str,
                  duration_s: float | None, tz) -> dict | None:
    """The calendar event the transcript records: the one it overlaps most
    when its time is known, else the latest one that ended in the hours
    before the file was saved and lasted about as long. None for no match."""
    best, score = None, None
    for ev in events or []:
        if not isinstance(ev, dict) or ev.get("isAllDay") or ev.get("isCancelled"):
            continue
        es, ee = _event_time(ev.get("start"), tz), _event_time(ev.get("end"), tz)
        if es is None or ee is None or ee <= es:
            continue
        if how in ("name", "clock") and start is not None:
            e = end or start
            overlap = (min(e, ee) - max(start, es)).total_seconds()
            if end is None or end == start:
                ok = es - timedelta(minutes=10) <= start <= ee
                overlap = 1.0 if ok else -1.0
            shorter = min(((end or start) - start).total_seconds() or 1, (ee - es).total_seconds())
            if overlap <= 0 or overlap < 0.3 * shorter:
                continue
            s = overlap
        elif end is not None:
            if not (es < end and end - timedelta(seconds=SAVED_WINDOW_S) <= ee
                    <= end + timedelta(minutes=15)):
                continue
            if duration_s and duration_s >= 300:
                ratio = (ee - es).total_seconds() / duration_s
                if not 0.5 <= ratio <= 2.0:
                    continue
            s = ee.timestamp()
        else:
            continue
        if score is None or s > score:
            best, score = (ev, es, ee), s
    if best is None:
        return None
    ev, es, ee = best
    return {"subject": str(ev.get("subject") or "")[:200], "start": _iso(es, tz), "end": _iso(ee, tz)}


# ── one pass ──────────────────────────────────────────────────────────

def _safe_name(name: str) -> str:
    """The copy's name: the file's own, in plain characters, never the
    turns file's."""
    keep = re.sub(r"[^A-Za-z0-9._ -]+", "_", name).strip(" .")[:120] or "transcript.txt"
    return f"transcript-{keep}" if keep == _to.TURNS_NAME else keep


def build_offer(c: Candidate, tr: _tf.Transcript, sha: str, now: float, tz) -> dict:
    start, end, how = time_span(c, tr, tz)
    dur = tr.duration_s
    if tr.clock_start is not None and tr.clock_end is not None:
        dur = max(dur or 0, tr.clock_end - tr.clock_start) or dur
    oid = _to.new_id("r")
    folder = _to.inbox_dir() / oid
    name = _safe_name(c.name)
    day_at = end or start or datetime.fromtimestamp(c.mtime, timezone.utc).astimezone(tz)
    return {
        "id": oid, "name": name, "source_path": str(c.path), "folder": str(c.folder),
        "copy": str(folder / name), "turns_file": str(folder / _to.TURNS_NAME),
        "drop_copy": str(folder / drop_name(name, start if how != "saved" else None)),
        "form": tr.form, "sha256": sha, "start": _iso(start, tz), "end": _iso(end, tz),
        "time_from": how, "minutes": int(round(dur / 60)) if dur and dur >= 60 else None,
        "duration_s": round(dur, 1) if dur else None,
        "speakers": tr.speakers[:12], "speaker_count": len(tr.speakers),
        "meeting": None, "day": day_at.date().isoformat(), "status": "offered",
        "at": _iso(now), "how": "",
    }


CUE_EXTENSIONS = (".vtt", ".srt")


def drop_name(name: str, start: datetime | None) -> str:
    """The name of the file the dropped-file filing reads: the copy itself
    for a .vtt or .srt (its reader takes cues as a transcript), else a
    WebVTT rendering of the same turns, named in Zoom's form after the
    meeting's start when it is known (its meeting hint reads that name)."""
    if Path(name).suffix.lower() in CUE_EXTENSIONS:
        return name
    stem = Path(name).stem[:100] or "transcript"
    if start is not None:
        stem = f"GMT{start.astimezone(timezone.utc):%Y%m%d-%H%M%S}_{stem}"
    out = f"{stem}.vtt"
    return out if out not in (name, _to.TURNS_NAME) else f"rendered-{out}"


def copy_to_inbox(offer: dict, data: bytes, tr: _tf.Transcript) -> bool:
    """The one file, its turns, and for a form that is not cues its WebVTT
    rendering, into the offer's own folder in the uploads, with the
    resident's access."""
    folder = Path(offer["copy"]).parent
    if not _rio.make_dir(folder):
        return False
    turns = json.dumps(tr.as_json(), ensure_ascii=False, indent=1) + "\n"
    ok = (_rio.replace_bytes(Path(offer["copy"]), data, 0o664)
          and _rio.replace_text(Path(offer["turns_file"]), turns, 0o664))
    drop = offer.get("drop_copy")
    if ok and drop and drop != offer["copy"]:
        ok = _rio.replace_text(Path(drop), _tf.as_webvtt(tr), 0o664)
    return ok


@contextlib.contextmanager
def _tick_lock():
    """One pass at a time: yields False when another pass holds the lock."""
    import fcntl
    priv = _private()
    _owner_trust.check_owner_dir(priv)
    fd = os.open(str(priv / TICK_LOCK), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW
                 | getattr(os, "O_CLOEXEC", 0), 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            if e.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
                yield False
                return
            raise
        yield True
    finally:
        os.close(fd)


def bot_alive(now: float | None = None) -> bool:
    """True when the bot's minute step ran in the last BOT_FRESH_S seconds,
    so a card staged now is posted."""
    beat = _read_json(BEAT_NAME, {})
    try:
        return (now or _now()) - float(beat.get("at") or 0) <= BOT_FRESH_S
    except (TypeError, ValueError):
        return False


def tick(*, now: float | None = None, calendar=None, poster=None, dry_run: bool = False) -> dict:
    """One pass over the owner's folders (owner process). Returns a
    summary: folders, files seen, offers made, and each folder's problem."""
    if not _owner():
        return {"error": "the pass runs as the owner"}
    cfg = load_config()
    if not cfg["folders"]:
        return {"folders": 0, "offers": 0}
    now = _now() if now is None else now
    with _tick_lock() as held:
        if not held:
            return {"skipped": "another pass is running"}
        return _tick(cfg, now=now, calendar=calendar or _calendar_events,
                     poster=poster, dry_run=dry_run)


def _tick(cfg: dict, *, now: float, calendar, poster, dry_run: bool) -> dict:
    tz = _zone()
    state = load_state()
    files, hashes = dict(state["files"]), dict(state["hashes"])
    folders_state: dict = {}
    offers: list[dict] = []
    summary = {"folders": len(cfg["folders"]), "seen": 0, "waiting": 0, "offers": 0, "problems": {}}
    reads = 0
    for f in cfg["folders"]:
        raw = str(f["path"])
        fstate = dict(state["folders"].get(raw) or {})
        path = Path(raw)
        why = folder_refusal(path)
        cands: list[Candidate] = []
        if not why:
            cands, why = scan(path)
        if why:
            summary["problems"][raw] = why
            fstate["said"] = fstate.get("error") == why and fstate.get("said", False)
            fstate["error"] = why
            folders_state[raw] = fstate
            continue
        baselined = bool(fstate.get("baselined"))
        for c in cands:
            summary["seen"] += 1
            key = str(c.path)
            rec = files.get(key)
            if rec and rec.get("size") == c.size and rec.get("mtime_ns") == c.mtime_ns:
                continue
            if not stable(c, now):
                summary["waiting"] += 1
                continue
            base = {"size": c.size, "mtime_ns": c.mtime_ns, "at": _iso(now)}
            if not baselined and c.mtime < now - BACKFILL_S:
                files[key] = {**base, "outcome": "before"}
                continue
            if reads >= MAX_READS:
                summary["waiting"] += 1
                continue
            reads += 1
            data = read_file(c.folder, c.parts)
            if data is None:
                continue
            sha = hashlib.sha256(data).hexdigest()
            if sha in hashes:
                files[key] = {**base, "sha256": sha, "outcome": "duplicate"}
                continue
            tr, why_not = _tf.detect(c.name, data)
            if tr is None:
                files[key] = {**base, "sha256": sha, "outcome": "not-transcript", "why": why_not}
                hashes[sha] = {"outcome": "not-transcript", "at": _iso(now)}
                continue
            offer = build_offer(c, tr, sha, now, tz)
            if not dry_run and not copy_to_inbox(offer, data, tr):
                summary["problems"][raw] = "The copy into the assistant's uploads failed; it is tried again."
                continue
            files[key] = {**base, "sha256": sha, "outcome": "offered", "offer": offer["id"]}
            hashes[sha] = {"outcome": "offered", "offer": offer["id"], "at": _iso(now)}
            offers.append(offer)
        fstate.update(baselined=True, last_scan=_iso(now), error="", said=False)
        folders_state[raw] = fstate
    _match_all(offers, calendar, tz)
    summary["offers"] = len(offers)
    if dry_run:
        summary["would_offer"] = [_to.public(o) for o in offers]
        return summary
    groups = _batches(offers)
    # The pass is recorded before anything is posted, so a pass cut off
    # after a post never offers the same file twice.
    _save_pass(files, hashes, offers, folders_state, now)
    if offers:
        _to.update_index(lambda idx: idx.update({o["id"]: _to.public(o) for o in offers}))
    posts = _deliver(groups, cfg, now=now, poster=poster, tz=tz) if offers else []
    if offers:
        _record_offers(offers)
    _say_problems(folders_state, poster)
    write_view(cfg, folders_state)
    summary["posts"] = posts
    return summary


def _batches(offers: list[dict]) -> list[list[dict]]:
    """The pass's offers by day, each day one batch with its own id."""
    days: dict[str, list[dict]] = {}
    for o in offers:
        days.setdefault(o["day"], []).append(o)
    groups = [group for _day, group in sorted(days.items())]
    for group in groups:
        batch = _to.new_id("b")
        for o in group:
            o["batch"] = batch
    return groups


def _record_offers(offers: list[dict]) -> None:
    """How each offer went out, and an automatic import's outcome, into the
    seen index and the offers index."""
    keys = ("status", "how", "decided_at", "receipt")

    def fn(st: dict) -> None:
        for o in offers:
            if o["id"] in st.setdefault("offers", {}):
                st["offers"][o["id"]].update({k: o[k] for k in keys if k in o})
    _update_json(STATE_NAME, fn, _default_state())
    _to.update_index(lambda idx: [idx[o["id"]].update({k: o[k] for k in keys if k in o})
                                  for o in offers if o["id"] in idx])


def _match_all(offers: list[dict], calendar, tz) -> None:
    times = [_to._dt(o.get(k), tz) for o in offers for k in ("start", "end")]
    times = [t for t in times if t is not None]
    if not offers or not times:
        return
    lo = min(times) - timedelta(seconds=CAL_BEFORE_S)
    hi = max(times) + timedelta(seconds=CAL_AFTER_S)
    try:
        events = calendar(lo, hi) or []
    except Exception as e:
        print(f"transcript_watch: calendar not read: {str(e)[:160]}", file=sys.stderr)
        events = []
    for o in offers:
        m = match_meeting(events, _to._dt(o.get("start"), tz), _to._dt(o.get("end"), tz),
                          o.get("time_from") or "saved", o.get("duration_s"), tz)
        if m:
            o["meeting"] = m
            if o.get("time_from") == "saved":
                o.update(start=m["start"], end=m["end"], time_from="event")


def _save_pass(files: dict, hashes: dict, offers: list[dict], folders_state: dict, now: float) -> None:
    """Merge this pass into the seen index under its lock, so a press that
    changed an offer meanwhile keeps its change."""
    def fn(st: dict) -> None:
        for k, v in _default_state().items():
            if not isinstance(st.get(k), dict):
                st[k] = v
        st["files"].update(files)
        st["hashes"].update(hashes)
        for o in offers:
            st["offers"][o["id"]] = o
        st["folders"].update(folders_state)
        st["last_tick"] = _iso(now)
        _prune(st, now)
    _update_json(STATE_NAME, fn, _default_state())


def _prune(st: dict, now: float) -> None:
    cut = _iso(now - FILES_KEEP_S)
    for key in [k for k, v in st["files"].items()
                if str(v.get("at") or "") < cut and not os.path.lexists(k)]:
        st["files"].pop(key, None)
    cut = _iso(now - OFFERS_KEEP_S)
    for key in [k for k, v in st["offers"].items() if str(v.get("at") or "") < cut]:
        st["offers"].pop(key, None)


def _post(poster, text: str):
    if poster is not None:
        return poster(text)
    try:
        import chat_notify
        return chat_notify.post("ea-assistant", text)
    except Exception as e:
        print(f"transcript_watch: post failed: {str(e)[:160]}", file=sys.stderr)
        return False


def _stage_post(post: dict) -> None:
    def fn(doc: dict) -> None:
        doc.setdefault("posts", []).append(post)
        doc["posts"] = doc["posts"][-50:]
    _update_json(POSTS_NAME, fn, {"posts": []})


def _deliver(groups: list[list[dict]], cfg: dict, *, now: float, poster, tz) -> list[str]:
    """Offer each day's new transcripts as one batch: a staged card for the
    bot, a plain post, or, with automatic import, the import's receipt."""
    alive = bot_alive(now)
    out = []
    for group in groups:
        batch = group[0]["batch"]
        if cfg.get("auto_import") and alive:
            # The bot runs its step, and its process holds the dropped-file
            # filing (this pass may be the bot's or a cron line's): the bot
            # posts the line, then files each one with its receipt under it.
            _stage_post({"kind": "file", "batch": batch,
                         "value": {"batch": batch, "offers": [o["id"] for o in group]},
                         "text": auto_receipt(group, {"messages": [], "upload": []}, now, tz),
                         "staged_at": _iso(now)})
            for o in group:
                o["how"] = "auto"
            out.append("file")
            continue
        if cfg.get("auto_import"):
            # No bot step: an install that runs the pass from cron alone.
            _post(poster, auto_receipt(group, import_offers(group, how="auto", now=now), now, tz))
            out.append("auto")
            continue
        if alive:
            _stage_post({**_to.card(batch, group, datetime.fromtimestamp(now, timezone.utc), tz),
                         "kind": "card", "staged_at": _iso(now)})
            for o in group:
                o["how"] = "card"
            out.append("card")
        else:
            _post(poster, _to.text_post(group, datetime.fromtimestamp(now, timezone.utc), tz))
            for o in group:
                o["how"] = "text"
            out.append("text")
    return out


def auto_receipt(group: list[dict], res: dict, now: float, tz) -> str:
    when = datetime.fromtimestamp(now, timezone.utc)
    lines = [f"{_to.ICON} Imported on its own: {_to.offer_sentence(o, when, tz)}" for o in group]
    if res["messages"]:
        lines += res["messages"]
    for u in res["upload"]:
        lines.append(f"The file is saved at {u['path']}. Ask me about it here.")
    return "\n".join(lines)


def _say_problems(folders_state: dict, poster) -> None:
    """Say each folder's new problem once, in the main conversation."""
    said = []
    for path, fs in folders_state.items():
        if fs.get("error") and not fs.get("said"):
            _post(poster, f":warning: Meeting transcripts: {fs['error']}")
            fs["said"] = True
            said.append(path)
    if said:
        with contextlib.suppress(Exception):
            _update_json(STATE_NAME, lambda st: [st.setdefault("folders", {}).setdefault(p, {})
                                                 .update(said=True) for p in said],
                         _default_state())


# ── importing and skipping (a press, or automatic import) ─────────────

def import_offers(offers: list[dict], *, how: str, now: float | None = None,
                  place: tuple | None = None) -> dict:
    """File each offer as a dropped file is filed, its receipt in `place`
    ((channel, thread)). Returns {"imported", "failed", "messages",
    "upload"}: `upload` names the files the bot hands to a turn as uploads
    where there is no dropped-file path (no place, or not the bot)."""
    out: dict = {"imported": [], "failed": [], "messages": [], "upload": []}
    stamp = _iso(now or _now())
    for o in offers:
        res = _to.hand_to_intake(o, place)
        if res is None:
            out["imported"].append(o["id"])
            out["upload"].append({"offer": o["id"], "path": o["copy"], "name": o["name"],
                                  "turns_file": o["turns_file"]})
            o.update(status="imported", decided_at=stamp, how=how)
        elif res["ok"]:
            out["imported"].append(o["id"])
            if res["message"]:
                out["messages"].append(res["message"])
            o.update(status="imported", decided_at=stamp, how=how, receipt=res["message"])
        else:
            out["failed"].append(o["id"])
            out["messages"].append(res["message"] or "The filing step did not file it.")
            o.update(status="failed", decided_at=stamp, how=how, receipt=res["message"])
    return out


def upload_turn_text(uploads: list[dict]) -> str:
    """The message the bot hands to a turn for transcripts imported with no
    filing step installed: the owner's import, with each file as the upload
    line a chat upload carries."""
    lines = ["Import this meeting transcript from my watched folder. File its decisions and "
             "the tasks people took on under the right project, then give me a short receipt."
             if len(uploads) == 1 else
             "Import these meeting transcripts from my watched folder. File their decisions "
             "and the tasks people took on under the right projects, then give me a short receipt."]
    for u in uploads:
        lines.append(f"[The user attached a file to THIS message: READ it before responding "
                     f"(the Read tool handles PDFs and images): {u['name']} (text/plain), saved at "
                     f"{u['path']}; its turns as JSON at {u['turns_file']}]")
    return "\n\n".join(lines)


def act(value, which: str, *, now: float | None = None, channel: str = "", thread_ts: str = "",
        how: str = "card") -> dict:
    """An Import or Skip press on a transcript card, in the bot's process
    (`channel` and `thread_ts` name the card's conversation, where the
    filing's receipts go), or an automatic import the bot's step staged
    (`how` "auto", the conversation its line opened). `value` is the
    action's value ({"batch", "offers"}). Returns {"ok", "status" (the
    card's status line), "message" (a line for the thread, or ''),
    "upload" (files for an upload turn, or [])}. A second press finds
    nothing left to do."""
    if which not in ("import", "skip"):
        return {"ok": False, "status": ":x: Unknown action.", "message": "", "upload": []}
    if not isinstance(value, dict):
        return {"ok": False, "status": ":x: This card carries no transcript.", "message": "", "upload": []}
    batch = str(value.get("batch") or "")
    ids = [str(i) for i in (value.get("offers") or []) if _to.valid_id(i)][:MAX_PRESS_OFFERS]
    if not _to.valid_id(batch) or not ids:
        return {"ok": False, "status": ":x: This card carries no transcript.", "message": "", "upload": []}
    now = _now() if now is None else now
    taken: list[dict] = []
    gone: list[str] = []

    def claim(st: dict) -> None:
        offers = st.setdefault("offers", {})
        for i in ids:
            o = offers.get(i)
            if not isinstance(o, dict) or o.get("batch") != batch:
                gone.append(i)
                continue
            if o.get("status") != "offered":
                gone.append(i)
                continue
            o["status"] = "importing" if which == "import" else "skipped"
            o["decided_at"] = _iso(now)
            o["how"] = how
            taken.append(dict(o))
    _update_json(STATE_NAME, claim, _default_state())
    if not taken:
        return {"ok": True, "status": ":information_source: Already done; nothing changed.",
                "message": "", "upload": []}
    if which == "skip":
        for o in taken:
            _to.erase_copy(o)
        _to.set_status([o["id"] for o in taken], "skipped", how=how)
        n = len(taken)
        return {"ok": True, "status": f":white_check_mark: Skipped{'' if n == 1 else f' {n} transcripts'}.",
                "message": "", "upload": []}
    res = import_offers(taken, how=how, now=now, place=(channel, thread_ts) if channel else None)

    def record(st: dict) -> None:
        offers = st.setdefault("offers", {})
        for o in taken:
            if o["id"] in offers:
                offers[o["id"]].update({k: o.get(k) for k in ("status", "decided_at", "how", "receipt")
                                        if k in o})
    _update_json(STATE_NAME, record, _default_state())
    for o in taken:
        _to.set_status([o["id"]], o["status"], how=how, receipt=str(o.get("receipt") or ""))
    n_ok, n = len(res["imported"]), len(taken)
    if n_ok == n:
        status = ":white_check_mark: Imported." if n == 1 else f":white_check_mark: Imported {n} transcripts."
    else:
        status = f":warning: Imported {n_ok} of {n}."
    return {"ok": n_ok == n, "status": status, "message": "\n".join(res["messages"]),
            "upload": res["upload"]}


# ── the bot's minute step ─────────────────────────────────────────────

def beat(now: float | None = None) -> None:
    """Note that the bot's step ran, so a pass stages cards for it."""
    _owner_trust.check_owner_dir(_private())
    _owner_trust.write_owner_file(_private() / BEAT_NAME,
                                  json.dumps({"at": now or _now()}) + "\n")


def claim_posts() -> list[dict]:
    """The staged posts (cards and automatic imports), taken once."""
    taken: list[dict] = []

    def fn(doc: dict) -> None:
        taken.extend(p for p in doc.get("posts") or [] if isinstance(p, dict))
        doc["posts"] = []
    try:
        _update_json(POSTS_NAME, fn, {"posts": []})
    except FileNotFoundError:
        return []
    return taken


POST_TRIES = 3


def restage_post(post: dict) -> bool:
    """Put back a claimed post the bot could not post (the chat did not
    answer), for its next minute: its file is in the seen index and is
    never offered again, so a post lost here is an offer lost. POST_TRIES
    in all. True when it was put back."""
    tries = int(post.get("tries") or 0) + 1
    if tries >= POST_TRIES:
        return False
    _stage_post({**post, "tries": tries})
    return True


def bot_tick(*, now: float | None = None, calendar=None) -> list[dict]:
    """The bot's step each minute (owner process; preprocessor/chatbot/
    transcripts.py): note the bot is up, run one pass when folders are
    named, and return what this pass or a cron line's staged: cards
    ({"kind": "card", "card_kind", "batch", "title", "fields", "lines",
    "actions", "fallback"}) and automatic imports to file ({"kind": "file",
    "batch", "text", "value"}: post the text as a new conversation, then
    act(value, "import", channel=, thread_ts=, how="auto") files each one
    with its receipt there). Never raises."""
    if not _owner():
        return []
    try:
        if not load_config()["folders"] and not _has_posts():
            return []
        beat(now)
        tick(now=now, calendar=calendar)
        return claim_posts()
    except Exception as e:
        print(f"transcript_watch: the bot's step failed: {str(e)[:200]}", file=sys.stderr)
        return []


def _has_posts() -> bool:
    return bool(_read_json(POSTS_NAME, {"posts": []}).get("posts"))


# ── what the owner and the assistant read ─────────────────────────────

def status() -> dict:
    """The folders, each one's state, and the setting (owner process; a
    Settings page reads this)."""
    cfg = load_config()
    st = load_state()
    counts: dict = {}
    for o in st["offers"].values():
        counts[o.get("status") or "?"] = counts.get(o.get("status") or "?", 0) + 1
    folders = []
    for f in cfg["folders"]:
        fs = st["folders"].get(f["path"]) or {}
        folders.append({"path": f["path"], "added": f.get("added"), "how": f.get("how"),
                        "problem": fs.get("error") or "", "last_scan": fs.get("last_scan")})
    return {"folders": folders, "auto_import": cfg["auto_import"], "offers": counts,
            "last_tick": st.get("last_tick"), "bot_step": bot_alive()}


class WebSettings:
    """The web app's Settings row (docs/transcripts.md, Settings), served
    by the bot's process as `/api/settings/transcripts`: GET the folders
    named so far, each with its problem in plain words, and the automatic
    import choice; POST one change, `{"add": <path>}`, `{"remove": <path>}`
    or `{"auto": true | false}`, which the owner's own web chat alone may
    send (the front end refuses a relayed one). The change runs here, in
    the owner's process, as his shell's would (add_folder, remove_folder,
    set_auto, `how` "settings"); a resident process is refused by them, so
    a chat turn still only stages. A refusal is a ValueError with its one
    plain sentence, which the page shows."""

    def get(self) -> dict:
        st = status()
        return {"folders": [{"path": f["path"], "problem": f["problem"]} for f in st["folders"]],
                "auto_import": st["auto_import"], "max": MAX_FOLDERS}

    def save(self, body, who: dict | None = None) -> dict:
        if not isinstance(body, dict) or len(body) != 1:
            raise ValueError("Make one change at a time.")
        (key, value), = body.items()
        if key in ("add", "remove") and isinstance(value, str) and value.strip():
            (add_folder if key == "add" else remove_folder)(value, how="settings")
        elif key == "auto" and isinstance(value, bool):
            set_auto(value, how="settings")
        else:
            raise ValueError("Name a folder to add or remove, or pick how new transcripts come.")
        print(f"transcript_watch: Settings changed {key} "
              f"({str((who or {}).get('credential') or 'unknown')[:20]})", file=sys.stderr)
        return {**self.get(), "saved": True}


def view_path() -> Path:
    return _to.ea_dir().joinpath(*VIEW_REL)


def write_view(cfg: dict | None = None, folders_state: dict | None = None,
               path: Path | None = None) -> None:
    """The resident's copy of the folder list and the setting
    (`state/transcript-folders.json`), rewritten only when it changed, with
    the resident's access."""
    if not _owner():
        return
    path = path or view_path()
    cfg = cfg or load_config()
    fstate = folders_state if folders_state is not None else load_state()["folders"]
    doc = {"folders": [{"path": f["path"], "problem": (fstate.get(f["path"]) or {}).get("error") or ""}
                       for f in cfg["folders"]],
           "auto_import": bool(cfg.get("auto_import"))}
    text = json.dumps(doc, ensure_ascii=False, indent=1) + "\n"
    if _rio.read_text(path) != text:
        _rio.replace_text(path, text)


def read_view() -> dict:
    text = _rio.read_text(view_path())
    try:
        doc = json.loads(text) if text else {}
    except ValueError:
        doc = {}
    return doc if isinstance(doc, dict) else {}


# ── CLI ───────────────────────────────────────────────────────────────

def _staged(argv: list[str]) -> int:
    """A resident process asks the owner's process for the change: staged,
    and applied after the turn on the owner's own words."""
    try:
        import owner_staged
        rec = owner_staged.stage("transcripts", argv)
    except (ValueError, OSError) as e:
        print(json.dumps({"error": str(e)}))
        return 2
    print(json.dumps({"status": "staged", "run_id": rec["run_id"],
                      "note": "the owner's process applies it after this turn when --quote holds "
                              "the owner's words from this message and names the folder"}))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="transcript_watch.py", allow_abbrev=False,
                                description="Watched folders for meeting transcripts.")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("add-folder", "remove-folder"):
        s = sub.add_parser(name, allow_abbrev=False)
        s.add_argument("--path", required=True)
        s.add_argument("--quote", default="")
        s.add_argument("--source", default="", choices=("", *SOURCES))
    s = sub.add_parser("auto", allow_abbrev=False)
    s.add_argument("--enabled", required=True, choices=("on", "off"))
    s.add_argument("--quote", default="")
    s.add_argument("--source", default="", choices=("", *SOURCES))
    s = sub.add_parser("status", allow_abbrev=False)
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("tick", allow_abbrev=False)
    s.add_argument("--dry-run", action="store_true")
    return p


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    args = build_parser().parse_args(argv)
    owner = _owner()
    if args.cmd in ("add-folder", "remove-folder", "auto"):
        if not owner:
            if not args.quote.strip():
                print(json.dumps({"error": "--quote with the owner's own words is required"}))
                return 2
            if args.cmd != "auto" and not str(args.path).strip().startswith(("/", "~")):
                print(json.dumps({"error": "give the folder's full path (/... or ~/...)"}))
                return 2
            return _staged(argv)
        how = args.source or ("chat" if args.quote else "owner")
        try:
            if args.cmd == "add-folder":
                res = {"added": add_folder(args.path, how=how, quote=args.quote)}
            elif args.cmd == "remove-folder":
                res = {"removed": remove_folder(args.path, how=how, quote=args.quote)}
            else:
                res = {"changed": set_auto(args.enabled == "on", how=how, quote=args.quote)}
        except Refused as e:
            print(json.dumps({"error": str(e)}))
            return 2
        print(json.dumps(res, ensure_ascii=False))
        return 0
    if args.cmd == "status":
        print(json.dumps(status() if owner else {**read_view(), "note": "the resident's copy"},
                         ensure_ascii=False, indent=1))
        return 0
    if not owner:
        print(json.dumps({"error": "the pass runs as the owner"}))
        return 2
    res = tick(dry_run=args.dry_run)
    if res.get("folders") or res.get("error") or res.get("skipped"):
        print(json.dumps(res, ensure_ascii=False))
    return 0 if not res.get("error") else 2


if __name__ == "__main__":
    sys.exit(main())
