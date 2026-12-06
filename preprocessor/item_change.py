#!/usr/bin/env python3
"""When an item the owner already saw counts as new again (docs/webchat.md,
Home, Still open; docs/ea/briefing-data.md, `still_open`).

An item shown once, with no act and no change since, is not shown again
as new: Home moves it to the folded "Still open" list and the briefing
counts it in one line instead of naming it. It comes back when something
changed, and changed() is the one test of that. The nightly reconcile asks
the same question before it reads a row again (ledger_reconcile.row_changed
calls changed() with its own thread reading and its own dates), so the two
agree on what a change is.

A change since `since` (the first showing since the last change), as of
`now`:

  week    a week passed since `since`: an item still open is named again
          once a week, so nothing open is out of sight for good
  ledger  a ledger event on the row that is work on it (event_times): an
          add, a close, a proposal, a reopen or renewal, a hold or its end,
          an update from the owner, a chat turn, a lane or a detector.
          Bookkeeping is no change: an actor `code:<name>` (people links,
          archive marks, backfills, normalizing), the reconcile's own
          notes, and the briefing's own record of what it did about a
          reply (`note-reply`, `noted`)
  mail    a message on the row's thread after `since`, from either side
          (the thread brief the mail tick keeps on the row: its newest
          message, its last message from the other side, the kept mail's
          own time)
  date    one of the row's dates came: its deadline (or the date its words
          name), the day before it (DATE_LEAD_DAYS), or the day a snooze or
          a follow-up ends, fell after the day of `since` and on or before
          today

A row the ledger cannot be read for counts as changed, so a failed read
never hides work.

The record of showings (Showings): which items Home and the briefing
showed, and when each was first shown since its last change, owner-private
(<private_dir>/item-showings.json, written under its lock by both owner
processes: the bot's Home and the briefing lane). Keys are `row:<id>` and
`conv:<id>`; an entry is {"first", "last", "by"}. classify() reads it:

  new      never shown: show it
  changed  shown, and something changed since (the reason after a colon):
           show it, as new
  today    first shown today and Home lists it again (Home is a list that
           stands all day; the briefing is a post, and a post never
           repeats what an earlier post or Home showed)
  quiet    shown before, nothing changed: Still open

note() records what a surface showed: `first` moves to now for an item
shown as new (new or changed), and stays for one shown again on the same
day.

    item_change.py show --row <id> [--conv <id>]   one item's entry and change
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

# An item still open is named again after this long, changed or not.
WEEK = timedelta(days=7)
# A date counts this many days before it comes, and on its day.
DATE_LEAD_DAYS = 1
# Ledger writes that are bookkeeping, not work on the item: by the verb the
# event records, and by the actor's prefix.
NOT_WORK_VERBS = frozenset({"link-items", "fill", "archive", "mail-sync", "reconcile", "note-reply",
                            "noted", "backfill", "normalize", "case-tree", "case-link", "heal-id",
                            "kept", "set_metadata", "resurrect"})
NOT_WORK_PREFIXES = ("code:",)
# The reconcile's own writes (ledger_reconcile.OWN_ACTORS).
RECONCILE_ACTORS = ("lane:reconcile", "reconcile")
# The record of showings, and how long an entry is kept after its last.
STORE = "item-showings.json"
KEEP = timedelta(days=60)
CHUNK = 400


# ── times ─────────────────────────────────────────────────────────────

def utc(value) -> datetime | None:
    """An aware UTC time from an ISO string, a datetime or epoch seconds
    (a naive one is UTC); None when it is none of them."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value), timezone.utc)
    else:
        try:
            dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def stamp(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _zone(zone=None):
    if zone is not None:
        return zone
    try:
        import user_tz
        return user_tz.zone()
    except Exception:
        return None


def local_day(dt: datetime, zone=None) -> date:
    z = _zone(zone)
    return dt.astimezone(z).date() if z is not None else dt.astimezone().date()


def _between(times, since: datetime, now: datetime) -> bool:
    """Any of `times` (one, or a list) after `since` and not after `now`."""
    if times is None:
        return False
    if isinstance(times, (str, datetime, int, float)):
        times = [times]
    return any(t is not None and since < t <= now for t in (utc(x) for x in times))


# ── what an item carries ──────────────────────────────────────────────

def thread_times(row: dict) -> list[datetime]:
    """When messages came on the row's thread, as its thread brief records
    them (each message, the newest, the last from the other side), and the
    kept mail's own time; [] for a row with no mail behind it."""
    brief = row.get("thread_brief") if isinstance(row.get("thread_brief"), dict) else {}
    raw = [m.get("received") for m in brief.get("messages") or [] if isinstance(m, dict)]
    raw += [brief.get("latest"), brief.get("last_inbound"), row.get("kept_received")]
    return [t for t in (utc(x) for x in raw if x) if t is not None]


def row_dates(row: dict) -> list[date]:
    """The dates that bring an item back: its own (the deadline, else the
    date its words name), the date its thread names, and the day a snooze
    or a follow-up ends."""
    out = []
    for key in ("deadline", "event_date", "snooze_until", "follow_up_after"):
        raw = str(row.get(key) or "").strip()[:10]
        try:
            out.append(date.fromisoformat(raw))
        except ValueError:
            continue
    brief = row.get("thread_brief") if isinstance(row.get("thread_brief"), dict) else {}
    try:
        out.append(date.fromisoformat(str(brief.get("deadline") or "")[:10]))
    except ValueError:
        pass
    return out


def date_came(days, since: datetime, now: datetime, *, zone=None, lead_days: int = DATE_LEAD_DAYS) -> bool:
    """One of `days` (or the day `lead_days` before it) fell after the
    local day of `since` and on or before the local day of `now`."""
    a, b = local_day(since, zone), local_day(now, zone)
    for d in days or ():
        for k in range(lead_days, -1, -1):
            if a < d - timedelta(days=k) <= b:
                return True
    return False


# ── the one test ──────────────────────────────────────────────────────

_ROW_THREAD = object()


def changed(row: dict, since, *, now, events: dict | None, zone=None, thread=_ROW_THREAD,
            dates=None, lead_days: int = DATE_LEAD_DAYS, every: timedelta | None = WEEK) -> str:
    """Why the item `row` counts as changed since `since` (see the module
    text), or '' when nothing changed: `week`, `ledger`, `mail` or `date`;
    `first` when it was never shown. `events` maps a row id to the times
    of its ledger events that are work on it (event_times; the latest
    alone does); None, a failed read, counts as `ledger`. `thread` is the
    time (or times) of the thread's messages where the caller reads them
    its own way (the reconcile's record index), else the row's thread
    brief is read. `dates` are the dates to watch (row_dates by default);
    `every` None never says `week`."""
    since, now = utc(since), utc(now)
    if since is None:
        return "first"
    if now is None:
        now = datetime.now(timezone.utc)
    if every is not None and now - since >= every:
        return "week"
    rid = str(row.get("id") or "")
    if events is None or (rid and _between(events.get(rid), since, now)):
        return "ledger"
    times = thread_times(row) if thread is _ROW_THREAD else thread
    if _between(times, since, now):
        return "mail"
    if date_came(row_dates(row) if dates is None else dates, since, now, zone=zone, lead_days=lead_days):
        return "date"
    return ""


def is_work(actor, kind, evidence) -> bool:
    """A ledger event is work on its row (see the module text)."""
    a = str(actor or "")
    if a.startswith(NOT_WORK_PREFIXES) or a in RECONCILE_ACTORS:
        return False
    if str(kind or "") != "update":
        return True
    try:
        ev = evidence if isinstance(evidence, dict) else json.loads(evidence or "{}")
    except (TypeError, ValueError):
        ev = {}
    return str((ev if isinstance(ev, dict) else {}).get("verb") or "") not in NOT_WORK_VERBS


def event_times(ids, *, conn=None, own_actors=(), work_only: bool = True,
                since: str = "") -> dict[str, list[str]] | None:
    """{row id: the times of its ledger events, oldest first}: the events
    that are work on it (is_work) with `work_only`, else every event but
    those of `own_actors` (the reconcile's notion: anything it did not
    write). `since` keeps the ones at or after it. None when the ledger
    cannot be read: every row then counts as changed."""
    ids = sorted({str(i) for i in ids or () if i})
    if not ids:
        return {}
    import ledger as _ledger
    own = conn is None
    try:
        db = conn or _ledger.guarded_connect(_ledger.DB_PATH, read_only=True)
    except Exception:
        return None
    out: dict[str, list[str]] = {}
    try:
        skip = tuple(own_actors or ())
        for i in range(0, len(ids), CHUNK):
            part = ids[i:i + CHUNK]
            q = ",".join("?" * len(part))
            sql = (f"SELECT entry_id, ts, kind, actor, evidence FROM ledger_events WHERE entry_id IN ({q})"
                   + (" AND ts >= ?" if since else "") + " ORDER BY ts")
            for rid, ts, kind, actor, evidence in db.execute(sql, (*part, *([since] if since else []))):
                if skip and str(actor or "") in skip:
                    continue
                if work_only and not is_work(actor, kind, evidence):
                    continue
                out.setdefault(str(rid), []).append(str(ts))
    except sqlite3.Error:
        return None
    finally:
        if own:
            db.close()
    return out


# ── the record of showings ────────────────────────────────────────────

def keys_of(lid: str = "", conv: str = "") -> list[str]:
    return [k for k in ((f"row:{lid}" if lid else ""), (f"conv:{conv}" if conv else "")) if k]


def entry(data: dict, lid: str = "", conv: str = "") -> dict | None:
    """The record's entry for an item by its row or its thread: the one
    first shown latest (a showing under either key is a showing of it)."""
    items = (data or {}).get("items") or {}
    got = [items[k] for k in keys_of(lid, conv) if isinstance(items.get(k), dict)]
    got = [g for g in got if utc(g.get("first"))]
    return max(got, key=lambda g: utc(g["first"])) if got else None


def classify(ent: dict | None, row: dict | None, *, now, events: dict | None, zone=None,
             same_day: bool = False) -> str:
    """`new`, `changed:<why>`, `today` or `quiet` for one item (see the
    module text). An item with no row behind it is shown: nothing can say
    it did not change."""
    if not ent:
        return "new"
    if row is None:
        return "changed:no row"
    now = utc(now) or datetime.now(timezone.utc)
    first = utc(ent.get("first"))
    if first is None:
        return "new"
    why = changed(row, first, now=now, events=events, zone=zone)
    if why:
        return f"changed:{why}"
    if same_day and local_day(first, zone) == local_day(now, zone):
        return "today"
    return "quiet"


def shows(verdict: str) -> bool:
    return verdict != "quiet"


def fresh(verdict: str) -> bool:
    """The showing is a first showing since the last change."""
    return verdict == "new" or verdict.startswith("changed")


def path() -> Path:
    import owner_trust
    return owner_trust.private_dir() / STORE


def load(p: Path | None = None) -> dict:
    """The record ({"items": {key: entry}}); empty when it is missing,
    unreadable or not the owner's."""
    import owner_trust
    try:
        data = json.loads(owner_trust.read_owner_file(p or path()))
    except Exception:
        return {"items": {}}
    if not isinstance(data, dict) or not isinstance(data.get("items"), dict):
        return {"items": {}}
    return data


def apply(data: dict, shown, *, now, by: str) -> dict:
    """`data` with the showings added: `shown` is [(row id, conversation
    id, fresh)]. A fresh showing moves `first` to now; every showing moves
    `last`. Entries whose last showing is KEEP ago are dropped. Pure."""
    now = utc(now) or datetime.now(timezone.utc)
    items = dict((data or {}).get("items") or {})
    at = stamp(now)
    for lid, conv, new in shown or ():
        for k in keys_of(str(lid or ""), str(conv or "")):
            old = items.get(k) if isinstance(items.get(k), dict) else {}
            first = at if new or not utc(old.get("first")) else old["first"]
            items[k] = {"first": first, "last": at, "by": by}
    cutoff = now - KEEP
    items = {k: v for k, v in items.items() if (utc(v.get("last")) or now) >= cutoff}
    return {"items": items}


def note(shown, *, now=None, by: str, p: Path | None = None) -> bool:
    """Record what a surface showed (apply), under the record's lock; an
    owner process alone. False when nothing was written. Never raises."""
    shown = [s for s in shown or () if s and (s[0] or s[1])]
    if not shown:
        return False
    try:
        import owner_trust
        if not owner_trust.is_owner_process():
            return False

        def put(old: str) -> str:
            try:
                data = json.loads(old) if old else {}
            except ValueError:
                data = {}
            data = data if isinstance(data, dict) else {}
            return json.dumps(apply(data, shown, now=now, by=by), sort_keys=True) + "\n"

        return owner_trust.update_owner_file(p or path(), put)
    except Exception as e:
        print(f"item_change: the showings were not recorded: {type(e).__name__}", file=sys.stderr)
        return False


# ── the CLI ───────────────────────────────────────────────────────────

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("show", help="one item's entry in the record of showings and its change")
    s.add_argument("--row", default="")
    s.add_argument("--conv", default="")
    a = ap.parse_args(argv)
    import ledger as _ledger
    data = load()
    ent = entry(data, a.row, a.conv)
    row = _ledger.get_entry(a.row) if a.row else None
    ev = event_times([a.row]) if a.row else {}
    now = datetime.now(timezone.utc)
    print(json.dumps({"entry": ent, "verdict": classify(ent, row, now=now, events=ev, same_day=True)},
                     indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
