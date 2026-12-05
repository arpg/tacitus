#!/usr/bin/env python3
"""Log rotation for the owner-private log directory (log_paths.owner_log_dir)
and its plugin logs (`plugins/<name>/`, run-plugin.sh). One step of a daily
tick: scripts/persistence-digest.py runs it after its digest.

Two kinds of file, each by its own rule:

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
                  `YYYY-MM-DD.log`). Once PACK_AFTER old it goes into its
                  month's archive (`<agent>-YYYYMM.tar.gz`, `YYYYMM.tar.gz` in a
                  plugin's directory); the file is removed only once the
                  archive that holds it is in place. The newest KEEP_MONTHS
                  archives of each agent are kept.

Records (`.jsonl`, which code reads from cursors), other sub-directories
and every other name are left as they are, and so is anything that is not
a regular file of this user with one link. A second run on the same day
changes nothing; a run cut short leaves every line in the log or in an
archive, at worst in both.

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

_RUN = re.compile(r"^(?P<agent>[a-z0-9][a-z0-9_-]*?)-(?:failed-attempt-)?"
                  r"(?P<month>\d{6})\d{2}-\d{6}\.(?:log|txt)$")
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


def pack(directory: Path, archive_name: str, files: list[Path], *, dry_run: bool = False) -> int:
    """Put `files` into directory/archive_name and remove each one that the
    archive then holds whole. Returns the number of files removed."""
    archive = directory / archive_name
    if dry_run:
        return len(files)
    try:
        have = _members(archive)
    except (OSError, tarfile.TarError, EOFError) as e:
        print(f"log_rotate: {archive.name} does not read ({type(e).__name__}); left as it is",
              file=sys.stderr)
        return 0
    todo = [f for f in files if f.name not in have]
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
                    out.add(f, arcname=f.name, recursive=False)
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
        if st is not None and have.get(f.name) == st.st_size:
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


# ── the step ─────────────────────────────────────────────────────────

def run(log_dir: Path | None = None, *, now: float | None = None, dry_run: bool = False) -> dict:
    """One pass over the log directory and its plugin logs. Never raises:
    a file that fails is named in `errors` and the rest go on."""
    if log_dir is None:
        from log_paths import owner_log_dir
        log_dir = owner_log_dir()
    now = time.time() if now is None else now
    out = {"rotated": [], "packed": 0, "archives_dropped": 0, "errors": []}
    if not _plain_dir(log_dir):
        out["errors"].append(f"{log_dir.name}: not a directory of this user")
        return out
    for p in sorted(log_dir.iterdir()):
        if _APPEND.match(p.name) and not _RUN.match(p.name):
            try:
                if rotate_append(p, max_bytes=MAX_BYTES, keep=KEEP, dry_run=dry_run):
                    out["rotated"].append(p.name)
            except OSError as e:
                out["errors"].append(f"{p.name}: {type(e).__name__}")
    dirs = [(log_dir, _RUN, True)]
    plugins = log_dir / "plugins"
    if _plain_dir(plugins):
        dirs += [(d, _DAY, False) for d in sorted(plugins.iterdir()) if _plain_dir(d)]
    for d, pattern, prefix in dirs:
        try:
            got = pack_runs(d, now=now, pattern=pattern, prefix=prefix, pack_after_s=PACK_AFTER_S,
                            keep_months=KEEP_MONTHS, dry_run=dry_run)
            out["packed"] += got["packed"]
            out["archives_dropped"] += got["archives_dropped"]
        except (OSError, tarfile.TarError) as e:
            out["errors"].append(f"{d.name}: {type(e).__name__}")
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
