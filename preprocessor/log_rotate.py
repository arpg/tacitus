#!/usr/bin/env python3
"""Log rotation: the one bound for every log in the owner-private log
directory (log_paths.owner_log_dir), its plugin logs (`plugins/<name>/`,
run-plugin.sh) and its dump folders, and the size check of the records in
both log folders, the shared `~/.ea/logs` included. One step of a daily
tick: scripts/persistence-digest.py runs it after its digest, as the owner.

Each kind of file has its own rule (docs/SETUP.md, "Logs", lists every log
with its writer and reader):

  an append log   a name crons and services append to (`<name>.log`, at the
                  top of the directory). Past MAX_BYTES it is copied into
                  `<name>.log.1.gz` (the older copies move up to
                  `.KEEP.gz`, and the oldest is dropped), and then truncated
                  in place. It is never renamed, so a process that holds it
                  open for append writes on at its new end (copy-truncate);
                  a line written between the copy and the truncate is the
                  one loss, as with logrotate's copytruncate. Its
                  modification time is kept, for the checks that read it
                  (the sentinel's cron heartbeat).
  a per-run log   a file one run writes and closes (`<agent>-YYYYMMDD-HHMMSS.log`,
                  `<agent>-failed-attempt-YYYYMMDD-HHMMSS.txt`, a plugin's
                  `YYYY-MM-DD.log` and `<plugin>-failed-YYYYMMDD-HHMMSS.txt`).
                  Once PACK_AFTER old it goes into its month's archive
                  (`<agent>-YYYYMM.tar.gz`, `YYYYMM.tar.gz` in a plugin's
                  directory); the file is removed only once the archive that
                  holds it is in place. The newest KEEP_MONTHS archives of
                  each agent are kept.
  a dump folder   a folder of day folders (`scheduler/<YYYY-MM-DD>/`, the
                  bot's scheduling dumps, DUMP_DIRS), one file per exchange.
                  A day folder DUMP_PACK_AFTER old goes into its month's
                  `<YYYYMM>.tar.gz` beside it (members `<YYYY-MM-DD>/<name>`)
                  and is removed once the archive holds each file whole;
                  KEEP_MONTHS archives are kept.
  a record        a log that a measurement, a backtest or an audit reads
                  whole (RECORDS, and every `.jsonl`). It is never rotated,
                  packed or removed: a reader that reads it from its start
                  or from a byte cursor would lose its history or report a
                  shrink. Its bound is a report: each record past
                  RECORD_NOTE_BYTES is named in the step's output and in
                  the doctor's `logs` row (records_over). The Graph
                  gate's `gate.log` (GATE) is one, measured by size only.

The shared `~/.ea/logs` belongs to the resident, and every file a writer
puts there is a record (SHARED) or one of the state tidy's near-miss
classes (preprocessor/state_tidy.py), so nothing here writes in it: the
owner process only reads the size of each record there.

Other sub-directories and every other name are left as they are, and so is
anything that is not a regular file of this user with one link. A second
run on the same day changes nothing; a run cut short leaves every line in
the log or in an archive, at worst in both.

    log_rotate.py run [--dry-run]
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import secrets
import stat
import sys
import tarfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

MAX_BYTES = 10 * 1024 * 1024
KEEP = 4
PACK_AFTER_S = 7 * 86400
KEEP_MONTHS = 12
DUMP_PACK_AFTER_S = 30 * 86400
RECORD_NOTE_BYTES = 50 * 1024 * 1024

# The records in the shared ~/.ea/logs, each with its reader. Every log a
# writer puts in that folder is here or is a state tidy class
# (tests/test_log_rotate.py holds the list to the code).
SHARED = {
    "missed-closures.log": "closure_metrics, closure_labels, closure_scorecard, build_closure_corpus",
    "closure-scrubber.log": "closure_metrics, build_closure_corpus",
    "open-claims-audit.jsonl": "the pre-send audit's record of each run (docs/ea/inbox-completion.md)",
    "item-feedback.jsonl": "closure_labels",
    "fetch-url.log": "outbound_review, from a byte cursor that reports a shrink",
}
# The Graph gate's audit log, in the gate's own folder (the gate service, the
# `ea-keys` user, writes it; the owner's group reads the folder). One line per
# write verdict, read whole by the boundary audit and `enable-graph-gate.sh
# --status`, so it is a record: never rotated, its size reported. Only its
# size is read here (lstat).
GATE_DIR = Path("/var/log/ea-gate")
GATE = {
    "gate.log": "the boundary audit's refusal count and `enable-graph-gate.sh --status`, read whole",
}
# The records in the owner-private log folder that are not `.jsonl`, each
# with its reader. Every `.jsonl` there is a record too.
RECORDS = {
    "mail-mediator.log": "the mail mediator's audit; the status light reads its tail",
    "claude-cost.log": "the cost per run, summed by month (log_claude_cost)",
}
# Folders of day folders in the owner-private log folder.
DUMP_DIRS = ("scheduler",)
# Files in the owner-private log folder that their writer keeps small.
BOUNDED_BY_WRITER = {
    "closure-scrubber-suppressed-seen.json": "the near-miss index; closure_scrubber keeps 30 days of keys",
    "codex-runs.json": "the last Codex run of each account; codex_login writes it over",
    "claude-runs.json": "the last refused Claude run of the owner's account; claude_login writes it over",
    "antigravity-runs.json": "the last Antigravity run; antigravity_login writes it over",
}

_RUN = re.compile(r"^(?P<agent>[a-z0-9][a-z0-9_-]*?)-(?:failed-attempt-|failed-)?"
                  r"(?P<month>\d{6})\d{2}-\d{6}\.(?:log|txt)$")
_DAYDIR = re.compile(r"^(?P<month>\d{4}-\d{2})-\d{2}$")
_DAY = re.compile(r"^(?P<month>\d{4}-\d{2})-\d{2}\.log$")
_APPEND = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\.log$")
_ARCHIVE = re.compile(r"^(?:(?P<agent>[a-z0-9][a-z0-9_-]*?)-)?(?P<month>\d{6})\.tar\.gz$")


def _plain_file(path: Path) -> os.stat_result | None:
    """The file's stat when it is a regular file of this user with one
    link (never followed), else None."""
    try:
        st = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != os.geteuid():
        return None
    return st


def _plain_dir(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid()


def _tmp(path: Path) -> Path:
    return path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")


def _fsync(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


# ── append logs: copy, then truncate ─────────────────────────────────

def rotate_append(path: Path, *, max_bytes: int = MAX_BYTES, keep: int = KEEP,
                  dry_run: bool = False) -> bool:
    """Copy-truncate one append log past max_bytes. True when it rotated."""
    st = _plain_file(path)
    if st is None or st.st_size <= max_bytes:
        return False
    if dry_run:
        return True
    gen = [path.with_name(f"{path.name}.{i}.gz") for i in range(1, keep + 1)]
    tmp = _tmp(gen[0])
    fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return False
        with gzip.open(tmp, "wb") as out:
            os.lseek(fd, 0, os.SEEK_SET)
            while True:
                chunk = os.read(fd, 1 << 20)
                if not chunk:
                    break
                out.write(chunk)
        os.chmod(tmp, 0o600)
        _fsync(tmp)
        for i in range(keep - 1, 0, -1):
            if gen[i - 1].exists():
                os.replace(gen[i - 1], gen[i])
        os.replace(tmp, gen[0])
        os.ftruncate(fd, 0)
    finally:
        os.close(fd)
        if tmp.exists():
            tmp.unlink()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns), follow_symlinks=False)
    return True


# ── per-run logs: into the month's archive ───────────────────────────

def _members(archive: Path) -> dict[str, int]:
    """{member name: size} of an archive; {} when there is none. An archive
    that does not read is left as it is and no file joins it."""
    if _plain_file(archive) is None:
        return {}
    with tarfile.open(archive, "r:gz") as tf:
        return {m.name: m.size for m in tf.getmembers() if m.isfile()}


def _name(f: Path) -> str:
    return f.name


def pack(directory: Path, archive_name: str, files: list[Path], *, dry_run: bool = False,
         arcname=_name) -> int:
    """Put `files` into directory/archive_name, each under `arcname(file)`,
    and remove each one that the archive then holds whole. Returns the
    number of files removed."""
    archive = directory / archive_name
    if dry_run:
        return len(files)
    try:
        have = _members(archive)
    except (OSError, tarfile.TarError, EOFError) as e:
        print(f"log_rotate: {archive.name} does not read ({type(e).__name__}); left as it is",
              file=sys.stderr)
        return 0
    todo = [f for f in files if arcname(f) not in have]
    if todo:
        tmp = _tmp(archive)
        try:
            with tarfile.open(tmp, "w:gz") as out:
                if have:
                    with tarfile.open(archive, "r:gz") as old:
                        for m in old.getmembers():
                            if m.isfile():
                                out.addfile(m, old.extractfile(m))
                for f in todo:
                    out.add(f, arcname=arcname(f), recursive=False)
            os.chmod(tmp, 0o600)
            _fsync(tmp)
            os.replace(tmp, archive)
        finally:
            if tmp.exists():
                tmp.unlink()
        have = _members(archive)
    removed = 0
    for f in files:
        st = _plain_file(f)
        if st is not None and have.get(arcname(f)) == st.st_size:
            f.unlink()
            removed += 1
    return removed


def _prune_archives(directory: Path, keep_months: int, *, dry_run: bool) -> int:
    by_agent: dict[str, list[str]] = {}
    for p in directory.iterdir():
        m = _ARCHIVE.match(p.name)
        if m and _plain_file(p) is not None:
            by_agent.setdefault(m.group("agent") or "", []).append(p.name)
    gone = 0
    for names in by_agent.values():
        for name in sorted(names, key=lambda n: _ARCHIVE.match(n).group("month"))[:-keep_months]:
            if not dry_run:
                (directory / name).unlink()
            gone += 1
    return gone


def pack_runs(directory: Path, *, now: float, pattern=_RUN, prefix: bool = True,
              pack_after_s: float = PACK_AFTER_S, keep_months: int = KEEP_MONTHS,
              dry_run: bool = False) -> dict:
    """Each per-run file of `directory` older than pack_after_s into its
    month's archive; then the archives past keep_months per agent go."""
    groups: dict[str, list[Path]] = {}
    for p in directory.iterdir():
        m = pattern.match(p.name)
        st = _plain_file(p) if m else None
        if st is None or now - st.st_mtime < pack_after_s:
            continue
        month = m.group("month").replace("-", "")
        name = f"{m.group('agent')}-{month}.tar.gz" if prefix else f"{month}.tar.gz"
        groups.setdefault(name, []).append(p)
    packed = sum(pack(directory, name, sorted(files), dry_run=dry_run)
                 for name, files in sorted(groups.items()))
    return {"packed": packed, "archives_dropped": _prune_archives(directory, keep_months,
                                                                  dry_run=dry_run)}


# ── dump folders: a day folder into its month's archive ──────────────

def _day_arcname(f: Path) -> str:
    return f"{f.parent.name}/{f.name}"


def pack_day_folders(directory: Path, *, now: float, pack_after_s: float = DUMP_PACK_AFTER_S,
                     keep_months: int = KEEP_MONTHS, dry_run: bool = False) -> dict:
    """Each day folder of `directory` (`<YYYY-MM-DD>/`) that has not changed
    for pack_after_s into its month's `<YYYYMM>.tar.gz`, each file as
    `<YYYY-MM-DD>/<name>`; the folder goes once it is empty. Then the
    archives past keep_months go."""
    groups: dict[str, list[Path]] = {}
    days: list[Path] = []
    for d in sorted(directory.iterdir()):
        m = _DAYDIR.match(d.name)
        if not m or not _plain_dir(d) or now - d.lstat().st_mtime < pack_after_s:
            continue
        days.append(d)
        files = [f for f in sorted(d.iterdir()) if _plain_file(f) is not None]
        groups.setdefault(m.group("month").replace("-", "") + ".tar.gz", []).extend(files)
    packed = sum(pack(directory, name, files, dry_run=dry_run, arcname=_day_arcname)
                 for name, files in sorted(groups.items()))
    for d in days:
        if not dry_run:
            try:
                d.rmdir()
            except OSError:
                pass                    # a file the archive does not hold, or another name
    return {"packed": packed, "archives_dropped": _prune_archives(directory, keep_months,
                                                                  dry_run=dry_run)}


# ── records: never rotated; their size is reported ───────────────────

def is_record(name: str) -> bool:
    """A name in the owner-private log folder that is a record."""
    return name in RECORDS or name.endswith(".jsonl")


def records_over(folders: dict[str, Path], limit: int | None = None) -> list[dict]:
    """Each record past `limit` bytes (RECORD_NOTE_BYTES):
    {"folder": label, "name", "bytes"}. `folders` maps a label to a log
    folder; the one labelled `shared` is the resident's, where only the
    SHARED names count, and the one labelled `gate` is the Graph gate's, where
    only the GATE names count; in both only the size is read (lstat, never
    the file)."""
    limit = RECORD_NOTE_BYTES if limit is None else limit
    out = []
    for label, d in folders.items():
        try:
            names = (sorted(SHARED) if label == "shared" else sorted(GATE) if label == "gate"
                     else sorted(p.name for p in d.iterdir()))
        except OSError:
            continue
        for name in names:
            if label not in ("shared", "gate") and not is_record(name):
                continue
            try:
                st = os.lstat(d / name)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode) and st.st_size > limit:
                out.append({"folder": label, "name": name, "bytes": st.st_size})
    return out


def _shared_dir() -> Path:
    from owner_trust import ea_dir
    return ea_dir() / "logs"


# ── the step ─────────────────────────────────────────────────────────

def run(log_dir: Path | None = None, *, now: float | None = None, dry_run: bool = False,
        shared_dir: Path | None = None, gate_dir: Path | None = None) -> dict:
    """One pass over the log directory, its plugin logs and its dump
    folders, then the size of the records there and in `shared_dir` (the
    shared ~/.ea/logs and `gate_dir`, the Graph gate's folder; both by default
    only when `log_dir` is the default too).
    Never raises: a file that fails is named in `errors` and the rest go on."""
    if log_dir is None:
        from log_paths import owner_log_dir
        log_dir = owner_log_dir()
        if shared_dir is None:
            try:
                shared_dir = _shared_dir()
            except Exception:
                shared_dir = None
        if gate_dir is None:
            gate_dir = GATE_DIR
    now = time.time() if now is None else now
    out = {"rotated": [], "packed": 0, "archives_dropped": 0, "records_over": [], "errors": []}
    if not _plain_dir(log_dir):
        out["errors"].append(f"{log_dir.name}: not a directory of this user")
        return out
    for p in sorted(log_dir.iterdir()):
        if _APPEND.match(p.name) and not _RUN.match(p.name) and not is_record(p.name):
            try:
                if rotate_append(p, max_bytes=MAX_BYTES, keep=KEEP, dry_run=dry_run):
                    out["rotated"].append(p.name)
            except OSError as e:
                out["errors"].append(f"{p.name}: {type(e).__name__}")
    dirs = [(log_dir, _RUN, True)]
    plugins = log_dir / "plugins"
    if _plain_dir(plugins):
        for d in sorted(plugins.iterdir()):
            if _plain_dir(d):
                dirs += [(d, _DAY, False), (d, _RUN, True)]
    for d, pattern, prefix in dirs:
        try:
            got = pack_runs(d, now=now, pattern=pattern, prefix=prefix, pack_after_s=PACK_AFTER_S,
                            keep_months=KEEP_MONTHS, dry_run=dry_run)
            out["packed"] += got["packed"]
            out["archives_dropped"] += got["archives_dropped"]
        except (OSError, tarfile.TarError) as e:
            out["errors"].append(f"{d.name}: {type(e).__name__}")
    for name in DUMP_DIRS:
        d = log_dir / name
        if not _plain_dir(d):
            continue
        try:
            got = pack_day_folders(d, now=now, pack_after_s=DUMP_PACK_AFTER_S,
                                   keep_months=KEEP_MONTHS, dry_run=dry_run)
            out["packed"] += got["packed"]
            out["archives_dropped"] += got["archives_dropped"]
        except (OSError, tarfile.TarError) as e:
            out["errors"].append(f"{name}: {type(e).__name__}")
    folders = {"owner": log_dir, **({"shared": shared_dir} if shared_dir is not None else {}),
               **({"gate": gate_dir} if gate_dir is not None else {})}
    out["records_over"] = records_over(folders)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="rotate and pack the owner's logs")
    r.add_argument("--dry-run", action="store_true", help="say what would change; change nothing")
    a = ap.parse_args(argv)
    res = run(dry_run=a.dry_run)
    print(json.dumps(res, sort_keys=True))
    return 1 if res["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
