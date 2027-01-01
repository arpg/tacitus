#!/usr/bin/env python3
"""The calendars the owner's last calendar read could not read, and
whether the EA-Managed calendar it read holds working hours.

The owner-side preprocess reads every Google calendar before it works out
free time (preprocess.compute_merged_availability). Each account whose
read failed is noted here (`note`) with its kind (google, outlook, macos), since
when it fails, the time of the last read and a fixed kind of reason; an
account of that kind that the next read reads well drops out. The bot's
lookup of meetings with an item's people (calendar_people) notes one
calendar at a time (`mark`) when it was not read on several reads in a
row, and drops an Outlook or Mac calendar it reads well. The calendars on a Mac
are one entry: they are read together or not at all. The status light reads
the record (status_light.src_calendars) and shows one condition for
every account in it. Each scheduling answer still says in its own reply
when its times are not authoritative.

The same read notes `no_working_hours` ({"since", "last"}) while the
EA-Managed calendar it read holds no working-hours (`wh`) event in the
days it reads ahead: the solver then offers no time at all
(scheduling_engine.compute_free_slots). A read that finds one, or an
install with no EA-Managed calendar, drops it; a read of that calendar
that failed leaves it as it was (the failure is the condition above).
The light shows it as its own condition: the calendar was read, so the
cause and the fix are not a sign-in's.

It notes `no_ea_calendar` ({"since", "last"}) in the same way while the
scheduling preferences name no EA-Managed calendar at all. The light
shows it only on a mode that needs the calendar (assistant,
collaborator): a reviewer install, where the calendar is optional, is
not at a warning for good.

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
KINDS = ("google", "outlook", "macos")
# The one entry of kind macos: every calendar on the Mac.
MAC_ACCOUNT = "Mac Calendar"
# sign-in: the saved sign-in is gone or refused; service: the calendar
# service did not answer (a server error, a limit, no answer in time);
# other: anything else.
REASONS = ("sign-in", "service", "other")
MAX_ACCOUNTS = 32
ACCOUNT_CHARS = 120

_SIGN_IN = re.compile(r"(?i)\bhttp 401\b|auth|token|sign.?in|invalid_grant|expired|revoked|credential")
_SERVICE = re.compile(r"(?i)\bhttp (?:429|5\d\d)\b|timed? ?out|timeout|connection|unavailable")
_PRINTABLE = re.compile(r"[^\x20-\x7e]")


def mac_not_read(briefing) -> str:
    """The plain sentence of a briefing whose read of the calendars on this
    Mac failed (its `calendar_fetch_errors` entry of kind macos), else "".
    That briefing holds no event, so a reader that shows or judges the day
    asks this before it takes no event for an empty day."""
    for e in (briefing or {}).get("calendar_fetch_errors") or []:
        if isinstance(e, dict) and e.get("kind") == "macos":
            return str(e.get("error") or "") or "Your calendar was not read."
    return ""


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


def _times(entry) -> dict | None:
    """{"since", "last"} when `entry` holds both as times, else None."""
    if not isinstance(entry, dict):
        return None
    since, last = entry.get("since"), entry.get("last")
    if not all(isinstance(t, (int, float)) and not isinstance(t, bool) and t > 0 for t in (since, last)):
        return None
    return {"since": float(since), "last": float(last)}


def _flag_times(doc, key: str, flag: bool | None, now: float) -> dict | None:
    """The {"since", "last"} of record entry `key` after a read that found
    `flag`: True starts or continues it, False drops it, None keeps it."""
    before = _times(doc.get(key)) if isinstance(doc, dict) else None
    if flag is True:
        return {"since": before["since"] if before else now, "last": now}
    return None if flag is False else before


def _noted(old: str, kind: str, errors, now: float, no_wh: bool | None = None,
           no_cal: bool | None = None) -> str | None:
    """The record after one read of every calendar of `kind`, or None when
    nothing fails and nothing did (no file to write). `no_wh` is what the
    read found on the EA-Managed calendar and `no_cal` whether none is set
    up (`note`)."""
    try:
        doc = json.loads(old) if old.strip() else {}
    except ValueError:
        doc = {}
    before = _accounts(doc)
    wh_before = _times(doc.get("no_working_hours")) if isinstance(doc, dict) else None
    wh_after = _flag_times(doc, "no_working_hours", no_wh, now)
    nc_before = _times(doc.get("no_ea_calendar")) if isinstance(doc, dict) else None
    nc_after = _flag_times(doc, "no_ea_calendar", no_cal, now)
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
    if not after and not before and not wh_after and not wh_before and not nc_after and not nc_before:
        return None
    keep = sorted(after, key=lambda a: -float(after[a].get("last") or 0))[:MAX_ACCOUNTS]
    out = {"version": 1, "accounts": {a: after[a] for a in sorted(keep)}}
    if wh_after:
        out["no_working_hours"] = wh_after
    if nc_after:
        out["no_ea_calendar"] = nc_after
    return json.dumps(out, sort_keys=True) + "\n"


def note(kind: str, errors, *, now: float | None = None, no_working_hours: bool | None = None,
         no_ea_calendar: bool | None = None) -> bool:
    """Note one read of every calendar of `kind`: each account in `errors`
    ({"account", "error"}, google_calendar_client's journal) cannot be
    read, and every other account of that kind can. `no_working_hours` is
    what the read found on the EA-Managed calendar: True, no `wh` event in
    the days it reads ahead; False, one, or no such calendar; None, nothing
    known (its read failed), so the record keeps what it said.
    `no_ea_calendar`: True, the scheduling preferences name no EA-Managed
    calendar; False, one is set up; None, not known. True when
    the record was written. Never raises: a record that cannot be written
    leaves one line on stderr, and the read goes on."""
    if kind not in KINDS:
        raise ValueError(f"not a calendar kind: {kind!r}")
    now = time.time() if now is None else now
    try:
        return owner_trust.update_owner_file(
            record_path(), lambda old: _noted(old, kind, errors, now, no_working_hours, no_ea_calendar))
    except Exception as e:
        print(f"calendar_reads: not noted: {type(e).__name__}: {e}", file=sys.stderr)
        return False


def _marked(old: str, kind: str, account: str, error, now: float) -> str | None:
    """The record with one calendar noted as not read (`error` not None,
    its first failure kept as since when) or dropped; None when nothing
    changes."""
    try:
        doc = json.loads(old) if old.strip() else {}
    except ValueError:
        doc = {}
    doc = doc if isinstance(doc, dict) else {}
    accounts = _accounts(doc)
    account = _PRINTABLE.sub("?", " ".join(str(account or "").split()))[:ACCOUNT_CHARS]
    if not account:
        return None
    prev = accounts.get(account) if (accounts.get(account) or {}).get("kind") == kind else None
    if error is None:
        if prev is None:
            return None
        accounts.pop(account)
    else:
        since = prev.get("since") if prev and isinstance(prev.get("since"), (int, float)) else now
        accounts[account] = {"kind": kind, "since": since, "last": now, "reason": reason(error)}
    keep = sorted(accounts, key=lambda a: -float(accounts[a].get("last") or 0))[:MAX_ACCOUNTS]
    out = {"version": 1, "accounts": {a: accounts[a] for a in sorted(keep)}}
    for key in ("no_working_hours", "no_ea_calendar"):
        kept = _times(doc.get(key))
        if kept:
            out[key] = kept
    return json.dumps(out, sort_keys=True) + "\n"


def mark(kind: str, account: str, error, *, now: float | None = None) -> bool:
    """Note one calendar of `kind` from a read of it alone (the bot's
    lookup, calendar_people): with `error` (its text, "" when none is
    known) it cannot be read; with None it was read, and its entry, if any,
    drops. Every other entry stays as it was. True when the record was
    written. Never raises, as `note`."""
    if kind not in KINDS:
        raise ValueError(f"not a calendar kind: {kind!r}")
    now = time.time() if now is None else now
    try:
        return owner_trust.update_owner_file(record_path(), lambda old: _marked(old, kind, account, error, now))
    except Exception as e:
        print(f"calendar_reads: not noted: {type(e).__name__}", file=sys.stderr)
        return False


def failing(doc) -> list[dict]:
    """Each account the record says cannot be read, as its checked fields
    only: [{"kind", "since", "last", "reason"}], oldest first. An entry of
    an unknown kind or reason, or with no time, is left out."""
    out = []
    for e in _accounts(doc).values():
        times = _times(e)
        if e.get("kind") not in KINDS or e.get("reason") not in REASONS or times is None:
            continue
        out.append({"kind": e["kind"], **times, "reason": e["reason"]})
    return sorted(out, key=lambda e: (e["since"], e["kind"]))


def no_working_hours(doc) -> dict | None:
    """{"since", "last"} while the record says the EA-Managed calendar
    holds no working hours, else None (an entry without both times too)."""
    return _times(doc.get("no_working_hours")) if isinstance(doc, dict) else None


def no_ea_calendar(doc) -> dict | None:
    """{"since", "last"} while the record says no EA-Managed calendar is
    set up, else None."""
    return _times(doc.get("no_ea_calendar")) if isinstance(doc, dict) else None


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
