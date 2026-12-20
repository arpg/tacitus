"""Log rotation (preprocessor/log_rotate.py): an append log past its size is
copied and truncated in place, so a writer that holds it open writes on;
per-run logs a week old go into their month's archive; a second run changes
nothing; records, links and other directories are left alone. Made-up files
in a scratch directory; the clock is the one the test gives."""
from __future__ import annotations

import gzip
import os
import re
import sys
import tarfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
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
    assert R.run(logs, now=NOW) == {"rotated": [], "packed": 0, "archives_dropped": 0,
                                    "records_over": [], "errors": []}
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


def test_a_plugins_day_logs_and_failed_dumps_are_packed_by_month(logs):
    d = logs / "plugins" / "made-up-plugin"
    _file(d / "2026-10-01.log", "a\n", age_days=60)
    _file(d / "2026-10-02.log", "b\n", age_days=59)
    _file(d / "made-up-plugin-failed-20261002-120000.txt", "c\n", age_days=59)
    young = _file(d / "made-up-plugin-failed-20261229-120000.txt", "d\n", age_days=2)
    assert R.run(logs, now=NOW)["packed"] == 3
    with tarfile.open(d / "202610.tar.gz") as tf:
        assert sorted(tf.getnames()) == ["2026-10-01.log", "2026-10-02.log"]
    with tarfile.open(d / "made-up-plugin-202610.tar.gz") as tf:
        assert tf.getnames() == ["made-up-plugin-failed-20261002-120000.txt"]
    assert young.exists()


def test_the_archives_kept_are_bounded(logs, monkeypatch):
    monkeypatch.setattr(R, "KEEP_MONTHS", 2)
    for month in ("09", "10", "11"):
        _file(logs / f"weekly-audit-2026{month}01-200001.log", "audit\n", age_days=40)
    res = R.run(logs, now=NOW)
    assert res["packed"] == 3 and res["archives_dropped"] == 1
    assert sorted(p.name for p in logs.glob("weekly-audit-*.tar.gz")) == [
        "weekly-audit-202610.tar.gz", "weekly-audit-202611.tar.gz"]


# ── the scheduling dumps ─────────────────────────────────────────────

def _day(d: Path, age_days: float) -> None:
    t = NOW - age_days * DAY
    os.utime(d, (t, t))


def test_a_dump_day_folder_a_month_old_goes_into_its_months_archive(logs):
    sched = logs / "scheduler"
    old = [_file(sched / "2026-11-02" / "1762070000-000100.json", "{\"a\": 1}", 70),
           _file(sched / "2026-11-02" / "1762070000-000200.json", "{\"b\": 2}", 70),
           _file(sched / "2026-11-20" / "1763600000-000100.json", "{\"c\": 3}", 40)]
    young = _file(sched / "2026-12-30" / "1767100000-000100.json", "{}", 10)
    for name, age in (("2026-11-02", 70), ("2026-11-20", 40), ("2026-12-30", 10)):
        _day(sched / name, age)
    stray = _file(sched / "notes.txt", "kept", 90)
    res = R.run(logs, now=NOW)
    assert res["packed"] == 3 and res["errors"] == []
    assert not (sched / "2026-11-02").exists() and not (sched / "2026-11-20").exists()
    assert young.exists() and stray.exists() and not any(p.exists() for p in old)
    with tarfile.open(sched / "202611.tar.gz") as tf:
        assert sorted(tf.getnames()) == ["2026-11-02/1762070000-000100.json",
                                         "2026-11-02/1762070000-000200.json",
                                         "2026-11-20/1763600000-000100.json"]
        assert tf.extractfile("2026-11-20/1763600000-000100.json").read() == b'{"c": 3}'
    assert R.run(logs, now=NOW)["packed"] == 0


def test_a_dry_run_counts_the_dumps_and_changes_nothing(logs):
    f = _file(logs / "scheduler" / "2026-10-01" / "1759300000-000100.json", "{}", 90)
    _day(f.parent, 90)
    assert R.run(logs, now=NOW, dry_run=True)["packed"] == 1
    assert f.exists() and not list((logs / "scheduler").glob("*.tar.gz"))


# ── records ──────────────────────────────────────────────────────────

def test_a_record_is_never_rotated_and_is_named_past_its_size(logs, monkeypatch):
    monkeypatch.setattr(R, "RECORD_NOTE_BYTES", 5000)
    records = [_file(logs / name, "x" * 6000, 1) for name in
               ("mail-mediator.log", "claude-cost.log", "outbound-owner.jsonl", "reply-check.jsonl")]
    small = _file(logs / "web-tools.jsonl", "{}\n", 1)
    append = _file(logs / "sentinel.log", "y" * 6000, 1)
    res = R.run(logs, now=NOW)
    assert res["rotated"] == ["sentinel.log"] and append.stat().st_size == 0
    assert all(p.stat().st_size == 6000 for p in records) and small.exists()
    assert not list(logs.glob("mail-mediator.log.*")) and not list(logs.glob("*.jsonl.*"))
    assert sorted(r["name"] for r in res["records_over"]) == [
        "claude-cost.log", "mail-mediator.log", "outbound-owner.jsonl", "reply-check.jsonl"]
    assert {r["folder"] for r in res["records_over"]} == {"owner"}


def test_the_shared_folder_is_only_measured_and_only_its_records(logs, tmp_path, monkeypatch):
    monkeypatch.setattr(R, "RECORD_NOTE_BYTES", 5000)
    shared = tmp_path / "ea" / "logs"
    big = _file(shared / "missed-closures.log", "m" * 6000, 1)
    _file(shared / "fetch-url.log", "f" * 100, 1)
    other = _file(shared / "made-up.log", "o" * 9000, 1)
    target = _file(tmp_path / "elsewhere.jsonl", "e" * 9000)
    (shared / "item-feedback.jsonl").symlink_to(target)
    before = {p: (p.lstat().st_size, p.lstat().st_mtime_ns) for p in shared.iterdir()}
    res = R.run(logs, now=NOW, shared_dir=shared)
    assert res["records_over"] == [{"folder": "shared", "name": "missed-closures.log", "bytes": 6000}]
    assert {p: (p.lstat().st_size, p.lstat().st_mtime_ns) for p in shared.iterdir()} == before
    assert big.exists() and other.exists() and not list(shared.glob("*.gz"))


def test_the_doctor_warns_on_a_record_past_its_size(logs, tmp_path, monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location("ea_doctor_logs", REPO / "scripts" / "ea-doctor.py")
    doctor = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(doctor)
    private = tmp_path / "private"
    _file(private / "logs" / "reply-check.jsonl", "r" * 10, 1)
    ea = tmp_path / "ea"
    _file(ea / "logs" / "fetch-url.log", "f" * 10, 1)
    monkeypatch.setattr(doctor, "_private_dir", lambda: private)
    doctor.RESULTS.clear()
    doctor.check_logs(ea)
    assert [(r["name"], r["status"]) for r in doctor.RESULTS] == [("logs: records", "PASS")]
    monkeypatch.setattr(R, "RECORD_NOTE_BYTES", 5)
    doctor.RESULTS.clear()
    doctor.check_logs(ea)
    (row,) = doctor.RESULTS
    assert row["status"] == "WARN" and "~/.ea/logs/fetch-url.log" in row["detail"]
    assert "~/.ea-private/logs/reply-check.jsonl" in row["detail"] and "readers" in row["fix"]


def test_the_gate_log_is_a_record_measured_by_size_alone(logs, tmp_path, monkeypatch):
    monkeypatch.setattr(R, "RECORD_NOTE_BYTES", 5000)
    gate = tmp_path / "gate"
    big = _file(gate / "gate.log", "g" * 6000, 1)
    _file(gate / "other.log", "o" * 9000, 1)
    before = (big.lstat().st_size, big.lstat().st_mtime_ns)
    res = R.run(logs, now=NOW, gate_dir=gate)
    assert res["records_over"] == [{"folder": "gate", "name": "gate.log", "bytes": 6000}]
    assert (big.lstat().st_size, big.lstat().st_mtime_ns) == before and not list(gate.glob("*.gz"))
    assert R.records_over({"gate": tmp_path / "no-such-folder"}) == []
    import importlib.util
    spec = importlib.util.spec_from_file_location("ea_doctor_gate", REPO / "scripts" / "ea-doctor.py")
    doctor = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(doctor)
    monkeypatch.setattr(R, "GATE_DIR", gate)
    monkeypatch.setattr(doctor, "_private_dir", lambda: tmp_path / "private")
    doctor.RESULTS.clear()
    doctor.check_logs(tmp_path / "ea")
    (row,) = doctor.RESULTS
    assert row["status"] == "WARN" and f"{gate}/gate.log" in row["detail"] and "other.log" not in row["detail"]


# ── every log a writer names has a kind ──────────────────────────────

CODE = [p for p in REPO.rglob("*.py")
        if not any(part in ("tests", "node_modules") or part.startswith(".") for part in p.relative_to(REPO).parts)]


def _constants(text: str) -> dict[str, str]:
    return dict(re.findall(r'^\s*([A-Z][A-Z0-9_]*)\s*=\s*["\']([^"\']+)["\']', text, re.M))


def _shared_writers() -> dict[str, str]:
    """{log name: file} for each name the code joins to a `logs` folder of
    the EA tree (`... / "logs" / "<name>"` or a module constant)."""
    out = {}
    for p in CODE:
        text = p.read_text(errors="replace")
        consts = _constants(text)
        for ref in re.findall(r'["\']logs["\']\s*/\s*(["\'][^"\']+["\']|[A-Z][A-Z0-9_]*)', text):
            name = ref.strip("\"'") if ref[0] in "\"'" else consts.get(ref)
            if name:
                out[name] = str(p.relative_to(REPO))
    return out


def _owner_writers() -> dict[str, str]:
    """{log name: file} for each name the code passes to owner_log(), and
    the cron sinks of the install's job table."""
    out = {}
    for p in CODE:
        text = p.read_text(errors="replace")
        consts = _constants(text)
        for ref in re.findall(r'owner_log\(\s*(["\'][^"\']+["\']|[A-Z][A-Z0-9_]*)\s*\)', text):
            name = ref.strip("\"'") if ref[0] in "\"'" else consts.get(ref)
            if name:
                out[name] = str(p.relative_to(REPO))
    sys.path.insert(0, str(REPO / "scripts" / "install"))
    import install_plan
    for job in (*install_plan.REPORTS, *install_plan.JOBS):
        out[job.log] = "scripts/install/install_plan.py"
    return out


def test_every_log_a_writer_puts_in_the_shared_folder_is_a_record_or_a_tidy_class():
    import state_tidy
    tidy = {n for n in ("closure-scrubber-suppressed.log", "closure-scrubber-suppressed-seen.json")
            if (c := state_tidy.classify("logs", n)) is not None}
    found = _shared_writers()
    assert {"missed-closures.log", "fetch-url.log", "item-feedback.jsonl"} <= set(found)
    unknown = {n: f for n, f in found.items() if n not in R.SHARED and n not in tidy}
    assert not unknown, ("a log in the shared folder that log_rotate.SHARED does not name; nothing "
                         "rotates that folder, so add it as a record or give it a bound", unknown)


def test_every_owner_log_a_writer_names_has_a_kind():
    found = _owner_writers()
    assert {"mail-mediator.log", "reply-check.jsonl", "morning.log"} <= set(found)
    # the bot's log is named by log_paths.bot_log_path: both names rotate as append logs
    import log_paths
    assert all(R._APPEND.match(n) for n in (log_paths.OLD_BOT_LOG, log_paths.BOT_LOG))
    odd = {n: f for n, f in found.items()
           if not (n.endswith(".log") or R.is_record(n) or n in R.DUMP_DIRS or n in R.BOUNDED_BY_WRITER)}
    assert not odd, ("a log whose name gives it no kind in log_rotate", odd)
    assert all(R.is_record(n) for n in R.RECORDS) and not R.is_record("sentinel.log")
