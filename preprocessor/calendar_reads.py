#!/usr/bin/env python3
"""The calendars the owner's last calendar read could not read.

The owner-side preprocess reads every Google calendar before it works out
free time (preprocess.compute_merged_availability). Each account whose
read failed is noted here (`note`) with its kind (google, outlook), since
when it fails, the time of the last read and a fixed kind of reason; an
account of that kind that the next read reads well drops out. The status
light reads the record (status_light.src_calendars) and shows one
condition for every account in it. Each scheduling answer still says in
its own reply when its times are not authoritative.

The record is an owner file in the owner-private directory
(`calendar-reads.json`), read and written through owner_trust: a file the
resident could have written fails the owner checks and is never read.
The account names come from the scheduling preferences (the resident's
space), so the light shows only the checked fields (a kind, a count,
times, a reason from REASONS), never a name.

    calendar_reads.py show
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import owner_trust  # noqa: E402

FILE_NAME = "calendar-reads.json"
KINDS = ("google", "outlook")
# sign-in: the saved sign-in is gone or refused; service: the calendar
# service did not answer (a server error, a limit, no answer in time);
# other: anything else.
REASONS = ("sign-in", "service", "other")
MAX_ACCOUNTS = 32
ACCOUNT_CHARS = 120

_SIGN_IN = re.compile(r"(?i)\bhttp 401\b|auth|token|sign.?in|invalid_grant|expired|revoked|credential")
_SERVICE = re.compile(r"(?i)\bhttp (?:429|5\d\d)\b|timed? ?out|timeout|connection|unavailable")
_PRINTABLE = re.compile(r"[^\x20-\x7e]")


def record_path() -> Path:
    return owner_trust.private_dir() / FILE_NAME


def reason(error) -> str:
    """The fixed kind of a read's error text (REASONS)."""
    text = str(error or "")
    if _SIGN_IN.search(text):
        return "sign-in"
    if _SERVICE.search(text):
        return "service"
    return "other"


def _accounts(doc) -> dict:
    accounts = doc.get("accounts") if isinstance(doc, dict) else None
    return {a: e for a, e in accounts.items() if isinstance(e, dict)} if isinstance(accounts, dict) else {}


def _noted(old: str, kind: str, errors, now: float) -> str | None:
    """The record after one read of every calendar of `kind`, or None when
    nothing fails and nothing did (no file to write)."""
    try:
        before = _accounts(json.loads(old)) if old.strip() else {}
    except ValueError:
        before = {}
    after = {a: e for a, e in before.items() if e.get("kind") != kind}
    for err in errors or []:
        if not isinstance(err, dict):
            continue
        account = _PRINTABLE.sub("?", " ".join(str(err.get("account") or "").split()))[:ACCOUNT_CHARS]
        if not account:
            continue
        prev = before.get(account) if (before.get(account) or {}).get("kind") == kind else {}
        since = prev.get("since") if isinstance(prev.get("since"), (int, float)) else now
        after[account] = {"kind": kind, "since": since, "last": now, "reason": reason(err.get("error"))}
    if not after and not before:
        return None
    keep = sorted(after, key=lambda a: -float(after[a].get("last") or 0))[:MAX_ACCOUNTS]
    return json.dumps({"version": 1, "accounts": {a: after[a] for a in sorted(keep)}}, sort_keys=True) + "\n"


def note(kind: str, errors, *, now: float | None = None) -> bool:
    """Note one read of every calendar of `kind`: each account in `errors`
    ({"account", "error"}, google_calendar_client's journal) cannot be
    read, and every other account of that kind can. True when the record
    was written. Never raises: a record that cannot be written leaves one
    line on stderr, and the read goes on."""
    if kind not in KINDS:
        raise ValueError(f"not a calendar kind: {kind!r}")
    now = time.time() if now is None else now
    try:
        return owner_trust.update_owner_file(record_path(), lambda old: _noted(old, kind, errors, now))
    except Exception as e:
        print(f"calendar_reads: not noted: {type(e).__name__}: {e}", file=sys.stderr)
        return False


def failing(doc) -> list[dict]:
    """Each account the record says cannot be read, as its checked fields
    only: [{"kind", "since", "last", "reason"}], oldest first. An entry of
    an unknown kind or reason, or with no time, is left out."""
    out = []
    for e in _accounts(doc).values():
        since, last = e.get("since"), e.get("last")
        if e.get("kind") not in KINDS or e.get("reason") not in REASONS:
            continue
        if not all(isinstance(t, (int, float)) and not isinstance(t, bool) and t > 0 for t in (since, last)):
            continue
        out.append({"kind": e["kind"], "since": float(since), "last": float(last), "reason": e["reason"]})
    return sorted(out, key=lambda e: (e["since"], e["kind"]))


def load() -> dict:
    """The record; {} when it is missing or fails the owner checks."""
    try:
        return json.loads(owner_trust.read_owner_file(record_path()).decode("utf-8"))
    except FileNotFoundError:
        return {}
    except Exception as e:
        print(f"calendar_reads: record unreadable: {type(e).__name__}", file=sys.stderr)
        return {}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("show", help="print the record")
    ap.parse_args(argv)
    print(json.dumps(load(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
