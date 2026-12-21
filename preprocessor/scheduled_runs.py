#!/usr/bin/env python3
"""The record of each scheduled job's latest runs: how many failed in a
row, since when, and the last line of the latest failure's error.

run-agent.sh records every run of a mode on its way out (`record`); a job
outside it records itself the same way, with its own name. The status
light reads the record (status_light.src_scheduled): a job whose last
FAIL_RUNS runs all failed (one run for a weekly job, JOB_FAIL_RUNS) shows
as one condition in plain words, and one run that ends cleanly clears it.
Nothing is posted to chat.

The record is an owner file in the owner-private directory
(`scheduled-runs.json`); the error line comes from the run's own log in
the owner-private log directory, masked (log_redact.redact) and cut.

A self-test keeps two more fields (tests/evals/nightly.py): `cases`, the
ids of the cases that failed at least once on its last run (a flaked case
too, so the next run can tell a case that fails night after night), and
`case`, the plain name of the case a failed run names.

    scheduled_runs.py record --job <name> --rc <exit status> [--log FILE] [--error TEXT]
    scheduled_runs.py show
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import owner_trust  # noqa: E402

FILE_NAME = "scheduled-runs.json"
LOCK_NAME = "scheduled-runs.lock"
FAIL_RUNS = 3
# A job that runs once a week shows after one failed run: three in a row
# would take three weeks. The nightly self-test records a failed run only
# for a failure it has confirmed (a case failed its rerun, or failed on two
# runs in a row: tests/evals/nightly.py), so one shows.
JOB_FAIL_RUNS = {"release-tests": 1, "install-check": 1, "nightly-eval": 1}
ERROR_CHARS = 300
CASE_CHARS = 120
CASES_MAX = 40
_CASE_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
TAIL_BYTES = 64 * 1024
MAX_JOBS = 64

_JOB_RE = re.compile(r"^[a-z0-9_-]{1,40}$")
# A Python exception's last line ("TypeError: ..."), the line a traceback ends on.
_EXC_LINE = re.compile(r"^[A-Za-z_][\w.]*(?:Error|Exception|Interrupt|Exit|Timeout)\b(?::.*)?$")
_STAMP = re.compile(r"^\[\d\d:\d\d:\d\d\]\s*")
# run-agent.sh's own lines say that a run failed, not why.
_WRAPPER = re.compile(r"^(?:FATAL: Preprocessor failed|WARNING: Preprocessor failed|"
                      r"Running preprocessor|Done\b)")
_FAILED_WORDS = re.compile(r"(?i)\b(?:error|failed|fatal|traceback)\b")


def record_path() -> Path:
    return owner_trust.private_dir() / FILE_NAME


def load() -> dict:
    """{job: {"fails", "since", "last_run", "last_ok", "rc", "error"}}; {}
    when the record is missing or unreadable."""
    try:
        data = json.loads(owner_trust.read_owner_file(record_path()).decode("utf-8"))
    except FileNotFoundError:
        return {}
    except Exception as e:
        print(f"scheduled_runs: record unreadable: {type(e).__name__}", file=sys.stderr)
        return {}
    return data if isinstance(data, dict) else {}


def error_line(text: str) -> str:
    """The line that says why a run failed: the last exception line of a
    traceback, else the last line that names an error, else the last
    line. run-agent.sh's own wrapper lines are skipped."""
    lines = []
    for raw in text.splitlines():
        line = _STAMP.sub("", raw).strip()
        if line and not _WRAPPER.match(line):
            lines.append(line)
    for pick in (lambda s: _EXC_LINE.match(s), lambda s: _FAILED_WORDS.search(s), lambda s: True):
        for line in reversed(lines):
            if pick(line):
                return line
    return ""


def _log_tail(path: str) -> str:
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - TAIL_BYTES))
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def _masked(text: str) -> str:
    try:
        import log_redact
        text = log_redact.redact(text)
    except Exception:
        pass
    return " ".join(str(text).split())[:ERROR_CHARS]


def record(job: str, rc: int, *, log: str = "", error: str = "", now: float | None = None,
           cases: list[str] | None = None, case: str = "") -> dict:
    """Add one run's outcome to the record and return the job's entry. A
    clean run (rc 0) sets the count of failures in a row back to 0.
    `cases` (ids) replaces the entry's list when given; `case` (a plain
    name) is kept for a failed run and dropped by a clean one."""
    if not _JOB_RE.match(job or ""):
        raise ValueError(f"not a job name: {job!r}")
    now = time.time() if now is None else now
    private = owner_trust.private_dir()
    fd = os.open(private / LOCK_NAME, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW
                 | getattr(os, "O_CLOEXEC", 0), 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        data = load()
        entry = data.get(job) if isinstance(data.get(job), dict) else {}
        entry["last_run"] = now
        entry["rc"] = int(rc)
        if rc == 0:
            entry.update(fails=0, since=None, last_ok=now)
            entry.pop("case", None)
        else:
            entry["fails"] = int(entry.get("fails") or 0) + 1
            if not entry.get("since") or entry["fails"] == 1:
                entry["since"] = now
            entry["error"] = _masked(error or error_line(_log_tail(log)))
            if case:
                entry["case"] = _masked(case)[:CASE_CHARS]
            else:
                entry.pop("case", None)
        if cases is not None:
            entry["cases"] = sorted({str(c) for c in cases if _CASE_ID_RE.match(str(c))})[:CASES_MAX]
        data[job] = entry
        if len(data) > MAX_JOBS:
            keep = sorted(data, key=lambda k: -float((data[k] or {}).get("last_run") or 0))[:MAX_JOBS]
            data = {k: data[k] for k in keep}
        owner_trust.write_owner_file(record_path(), (json.dumps(data, sort_keys=True) + "\n").encode(),
                                     mode=0o600)
        return entry
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def fail_runs(job: str) -> int:
    """How many failed runs in a row show a job on the light."""
    return JOB_FAIL_RUNS.get(job, FAIL_RUNS)


def failing(data: dict | None = None, *, runs: int | None = None) -> dict:
    """{job: entry} for each job whose last `runs` runs all failed; with
    `runs` not given, each job's own count (fail_runs)."""
    data = load() if data is None else data
    return {job: e for job, e in data.items()
            if isinstance(e, dict) and _JOB_RE.match(str(job))
            and int(e.get("fails") or 0) >= (fail_runs(str(job)) if runs is None else runs)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record", help="add one run's outcome")
    r.add_argument("--job", required=True)
    r.add_argument("--rc", type=int, required=True)
    r.add_argument("--log", default="", help="the run's log; its error line is kept")
    r.add_argument("--error", default="", help="the error line itself, in place of a log")
    sub.add_parser("show", help="print the record")
    a = ap.parse_args(argv)
    if a.cmd == "record":
        try:
            record(a.job, a.rc, log=a.log, error=a.error)
        except (ValueError, OSError, owner_trust.OwnerTrustError) as e:
            print(f"scheduled_runs: not recorded: {e}", file=sys.stderr)
            return 1
        return 0
    print(json.dumps(load(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
