"""Log rotation (preprocessor/log_rotate.py): an append log past its size is
copied and truncated in place, so a writer that holds it open writes on;
per-run logs a week old go into their month's archive; a second run changes
nothing; records, links and other directories are left alone. Made-up files
in a scratch directory; the clock is the one the test gives."""
from __future__ import annotations

import gzip
import os
import sys
import tarfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "preprocessor"))
import log_rotate as R  # noqa: E402

NOW = 1_800_000_000.0
DAY = 86400


@pytest.fixture
def logs(tmp_path, monkeypatch):
    d = tmp_path / "logs"
    d.mkdir(mode=0o700)
    monkeypatch.setattr(R, "MAX_BYTES", 1000)
    monkeypatch.setattr(R, "KEEP", 3)
    return d


def _file(path: Path, text: str, age_days: float = 0.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    t = NOW - age_days * DAY
    os.utime(path, (t, t))
    return path


def test_an_append_log_is_copied_and_truncated_and_its_writer_writes_on(logs):
    log = _file(logs / "calendar-reconciler.log", "old line\n" * 200, age_days=0.5)
    ino, mtime = log.stat().st_ino, log.stat().st_mtime
    writer = open(log, "a")                         # a cron's `>>` or a service's handler
    res = R.run(logs, now=NOW)
    assert res["rotated"] == ["calendar-reconciler.log"] and res["errors"] == []
    assert gzip.decompress((logs / "calendar-reconciler.log.1.gz").read_bytes()) == b"old line\n" * 200
    assert log.stat().st_ino == ino and log.stat().st_size == 0 and log.stat().st_mtime == mtime
    writer.write("new line\n")
    writer.close()
    assert log.read_text() == "new line\n"          # at the new end, no hole before it
    assert R.run(logs, now=NOW)["rotated"] == []     # a second run changes nothing


def test_older_copies_move_up_and_the_count_is_bounded(logs):
    log = logs / "ledger-sync.log"
    for n in range(5):
        _file(log, f"run {n}\n" * 300)
        R.run(logs, now=NOW)
    copies = sorted(p.name for p in logs.iterdir() if p.name.startswith("ledger-sync.log."))
    assert copies == ["ledger-sync.log.1.gz", "ledger-sync.log.2.gz", "ledger-sync.log.3.gz"]
    assert gzip.decompress((logs / "ledger-sync.log.1.gz").read_bytes()).startswith(b"run 4")
    assert gzip.decompress((logs / "ledger-sync.log.3.gz").read_bytes()).startswith(b"run 2")


def test_per_run_logs_a_week_old_go_into_their_months_archive(logs):
    old = [_file(logs / "intake-check-20261102-101001.log", "intake one\n", age_days=30),
           _file(logs / "intake-check-20261103-101001.log", "intake two\n", age_days=29),
           _file(logs / "morning-briefing-failed-attempt-20261103-040001.txt", "attempt\n", age_days=29)]
    new = _file(logs / "intake-check-20261201-101001.log", "intake three\n", age_days=1)
    res = R.run(logs, now=NOW)
    assert res["packed"] == 3 and res["errors"] == []
    assert not any(p.exists() for p in old) and new.exists()
    with tarfile.open(logs / "intake-check-202611.tar.gz") as tf:
        assert sorted(tf.getnames()) == ["intake-check-20261102-101001.log",
                                         "intake-check-20261103-101001.log"]
        assert tf.extractfile("intake-check-20261102-101001.log").read() == b"intake one\n"
    with tarfile.open(logs / "morning-briefing-202611.tar.gz") as tf:
        assert tf.getnames() == ["morning-briefing-failed-attempt-20261103-040001.txt"]
    # A later file of the same month joins the archive; a second run changes nothing.
    _file(logs / "intake-check-20261104-101001.log", "intake four\n", age_days=28)
    assert R.run(logs, now=NOW)["packed"] == 1
    with tarfile.open(logs / "intake-check-202611.tar.gz") as tf:
        assert len(tf.getnames()) == 3
    before = (logs / "intake-check-202611.tar.gz").read_bytes()
    assert R.run(logs, now=NOW) == {"rotated": [], "packed": 0, "archives_dropped": 0, "errors": []}
    assert (logs / "intake-check-202611.tar.gz").read_bytes() == before


def test_a_run_cut_short_after_the_archive_loses_and_doubles_nothing(logs):
    f = _file(logs / "priority-check-20261105-083001.log", "urgent check\n", age_days=20)
    with tarfile.open(logs / "priority-check-202611.tar.gz", "w:gz") as tf:
        tf.add(f, arcname=f.name)                     # archived, not yet removed
    assert R.run(logs, now=NOW)["packed"] == 1 and not f.exists()
    with tarfile.open(logs / "priority-check-202611.tar.gz") as tf:
        assert tf.getnames() == ["priority-check-20261105-083001.log"]


def test_records_links_and_other_directories_are_left_alone(logs, tmp_path):
    rec = _file(logs / "web-tools.jsonl", "{}\n" * 2000, age_days=40)
    sub = _file(logs / "pre-move" / "intake-check-20260301-101001.log", "x\n", age_days=200)
    target = _file(tmp_path / "elsewhere.log", "y\n" * 2000)
    (logs / "linked.log").symlink_to(target)
    res = R.run(logs, now=NOW)
    assert res["rotated"] == [] and res["packed"] == 0
    assert rec.stat().st_size == 6000 and sub.exists() and target.stat().st_size == 4000


def test_a_plugins_day_logs_are_packed_by_month(logs):
    d = logs / "plugins" / "made-up-plugin"
    _file(d / "2026-10-01.log", "a\n", age_days=60)
    _file(d / "2026-10-02.log", "b\n", age_days=59)
    _file(d / "made-up-plugin-failed-20261002-120000.txt", "c\n", age_days=59)
    assert R.run(logs, now=NOW)["packed"] == 2
    with tarfile.open(d / "202610.tar.gz") as tf:
        assert sorted(tf.getnames()) == ["2026-10-01.log", "2026-10-02.log"]
    assert (d / "made-up-plugin-failed-20261002-120000.txt").exists()


def test_the_archives_kept_are_bounded(logs, monkeypatch):
    monkeypatch.setattr(R, "KEEP_MONTHS", 2)
    for month in ("09", "10", "11"):
        _file(logs / f"weekly-audit-2026{month}01-200001.log", "audit\n", age_days=40)
    res = R.run(logs, now=NOW)
    assert res["packed"] == 3 and res["archives_dropped"] == 1
    assert sorted(p.name for p in logs.glob("weekly-audit-*.tar.gz")) == [
        "weekly-audit-202610.tar.gz", "weekly-audit-202611.tar.gz"]
