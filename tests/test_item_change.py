"""item_change: the one test of a change, the ledger events that count,
the record of showings and the verdict selection takes from them. Made-up
rows, times and ids only; the record lives in a scratch private dir."""
from __future__ import annotations

import json
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))

import item_change as ic  # noqa: E402

ZONE = ZoneInfo("America/Denver")
SHOWN = datetime(2026, 3, 9, 15, 0, tzinfo=timezone.utc)      # Monday 08:00 local
NEXT = SHOWN + timedelta(days=1)                               # Tuesday 08:00 local


def _row(**kw) -> dict:
    row = {"id": "task-a1", "type": "task", "status": "open", "description": "Order the lab chairs",
           "conversation_id": "conv-a1",
           "thread_brief": {"latest": "2026-03-08T16:00:00Z", "last_inbound": "2026-03-08T16:00:00Z",
                            "messages": [{"received": "2026-03-08T16:00:00Z", "own": False}]}}
    row.update(kw)
    return row


def _why(row, since=SHOWN, now=NEXT, events=None):
    return ic.changed(row, since, now=now, events={} if events is None else events, zone=ZONE)


# ── the one test ──────────────────────────────────────────────────────

def test_nothing_new_since_it_was_shown_is_no_change():
    assert _why(_row()) == ""


def test_never_shown_is_first_and_a_week_on_is_week():
    assert _why(_row(), since=None) == "first"
    assert _why(_row(), now=SHOWN + timedelta(days=7)) == "week"
    assert _why(_row(), now=SHOWN + timedelta(days=6, hours=23)) == ""
    assert ic.changed(_row(), SHOWN, now=SHOWN + timedelta(days=30), events={}, zone=ZONE, every=None) == ""


def test_a_work_event_after_the_showing_is_a_change_and_one_before_it_is_not():
    assert _why(_row(), events={"task-a1": ["2026-03-09T18:00:00Z"]}) == "ledger"
    assert _why(_row(), events={"task-a1": ["2026-03-09T09:00:00Z"]}) == ""
    assert _why(_row(), events={"task-a1": "2026-03-09T18:00:00Z"}) == "ledger"   # the latest alone
    assert _why(_row(), events={"other": ["2026-03-09T18:00:00Z"]}) == ""


def test_an_unread_ledger_counts_as_changed():
    assert ic.changed(_row(), SHOWN, now=NEXT, events=None, zone=ZONE) == "ledger"


def test_a_message_on_the_thread_after_the_showing_is_a_change_from_either_side():
    theirs = _row(thread_brief={"last_inbound": "2026-03-09T20:00:00Z"})
    mine = _row(thread_brief={"latest": "2026-03-09T20:00:00Z", "last_inbound": "2026-03-08T16:00:00Z"})
    kept = _row(thread_brief={}, kept_received="2026-03-09T20:00:00Z")
    assert _why(theirs) == _why(mine) == _why(kept) == "mail"
    # a message after `now` is not seen yet (a replay of an earlier day)
    assert _why(theirs, now=datetime(2026, 3, 9, 19, 0, tzinfo=timezone.utc)) == ""


def test_its_date_comes_on_the_day_before_and_on_the_day():
    assert _why(_row(deadline="2026-03-12")) == ""                     # Thursday: still two days off
    assert _why(_row(deadline="2026-03-11")) == "date"                 # Wednesday: tomorrow
    assert _why(_row(deadline="2026-03-10")) == "date"                 # today
    assert _why(_row(deadline="2026-03-09")) == ""                     # it was already due when shown
    assert _why(_row(snooze_until="2026-03-10")) == "date"             # a snooze ends today
    assert _why(_row(thread_brief={"deadline": "2026-03-10"})) == "date"


def test_the_reconcile_reads_its_own_thread_and_dates_through_the_same_test():
    row = _row(deadline="2026-03-11")
    assert ic.changed(row, SHOWN, now=NEXT, events={}, zone=ZONE, thread=None, dates=[], lead_days=0) == ""
    assert ic.changed(row, SHOWN, now=NEXT, events={}, zone=ZONE,
                      thread=datetime(2026, 3, 9, 22, tzinfo=timezone.utc), dates=[]) == "mail"
    assert ic.changed(row, SHOWN, now=NEXT, events={}, zone=ZONE, thread=None,
                      dates=[date(2026, 3, 10)], lead_days=0) == "date"


# ── the events that count ─────────────────────────────────────────────

@pytest.mark.parametrize("actor,kind,verb,counts", [
    ("cli:owner", "update", "update", True),        # the owner's own word
    ("cli:chat", "update", "set_last_action", True),
    ("unknown", "update", "update", True),          # a chat turn that named no actor
    ("detector:intake", "update", "update", True),
    ("intake", "renew", "renew", True),             # a new message on a closed thread
    ("user", "hold", "hold", True),
    ("ledger_sync", "propose", "", True),
    ("code:link-items", "update", "link-items", False),
    ("code:archive", "update", "archive", False),
    ("lane:reconcile", "update", "reconcile", False),
    ("unknown", "update", "note-reply", False),     # the briefing's own record of a reply
    ("unknown", "update", "noted", False),
    ("unknown", "update", "set_metadata", False),
])
def test_which_ledger_events_are_work_on_the_item(actor, kind, verb, counts):
    assert ic.is_work(actor, kind, json.dumps({"verb": verb})) is counts


def test_event_times_reads_the_work_events_oldest_first(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "l.db"))
    conn.execute("CREATE TABLE ledger_events (seq INTEGER PRIMARY KEY, ts TEXT, entry_id TEXT, kind TEXT, "
                 "tier TEXT, signal TEXT, actor TEXT, evidence TEXT, note TEXT)")
    for ts, rid, kind, actor, verb in [
            ("2026-03-09T10:00:00Z", "task-a1", "update", "cli:owner", "update"),
            ("2026-03-09T11:00:00Z", "task-a1", "update", "code:link-items", "link-items"),
            ("2026-03-08T10:00:00Z", "task-a1", "add", "detector:needs-reply", ""),
            ("2026-03-09T12:00:00Z", "task-b2", "update", "lane:reconcile", "reconcile")]:
        conn.execute("INSERT INTO ledger_events (ts, entry_id, kind, actor, evidence) VALUES (?,?,?,?,?)",
                     (ts, rid, kind, actor, json.dumps({"verb": verb})))
    got = ic.event_times(["task-a1", "task-b2"], conn=conn)
    assert got == {"task-a1": ["2026-03-08T10:00:00Z", "2026-03-09T10:00:00Z"]}
    assert ic.event_times(["task-a1"], conn=conn, since="2026-03-09") == {"task-a1": ["2026-03-09T10:00:00Z"]}
    # the reconcile's notion: every event but its own
    every = ic.event_times(["task-a1", "task-b2"], conn=conn, own_actors=("lane:reconcile",), work_only=False)
    assert len(every["task-a1"]) == 3 and "task-b2" not in every
    assert ic.event_times([], conn=conn) == {}


# ── the record and the verdict ────────────────────────────────────────

def test_the_verdict_new_changed_today_and_quiet():
    data = ic.apply({}, [("task-a1", "conv-a1", True)], now=SHOWN, by="home")
    ent = ic.entry(data, "task-a1", "conv-a1")
    assert ic.classify(None, _row(), now=NEXT, events={}, zone=ZONE) == "new"
    assert ic.classify(ent, _row(), now=NEXT, events={}, zone=ZONE) == "quiet"
    assert ic.classify(ent, _row(), now=SHOWN + timedelta(hours=4), events={}, zone=ZONE, same_day=True) == "today"
    # a post never repeats what an earlier post or Home showed, the same day too
    assert ic.classify(ent, _row(), now=SHOWN + timedelta(hours=4), events={}, zone=ZONE) == "quiet"
    assert ic.classify(ent, _row(deadline="2026-03-10"), now=NEXT, events={}, zone=ZONE) == "changed:date"
    assert ic.classify(ent, None, now=NEXT, events={}, zone=ZONE) == "changed:no row"
    assert ic.shows("changed:date") and ic.shows("today") and not ic.shows("quiet")
    assert ic.fresh("new") and ic.fresh("changed:mail") and not ic.fresh("today")


def test_an_item_shown_by_its_thread_alone_is_found_by_its_row_too():
    data = ic.apply({}, [("", "conv-a1", True)], now=SHOWN, by="briefing:morning-briefing")
    assert ic.entry(data, "task-a1", "conv-a1")["first"] == ic.stamp(SHOWN)
    assert ic.entry(data, "task-a1", "") is None


def test_a_fresh_showing_moves_first_and_a_repeat_the_same_day_keeps_it():
    data = ic.apply({}, [("task-a1", "", True)], now=SHOWN, by="home")
    data = ic.apply(data, [("task-a1", "", False)], now=SHOWN + timedelta(hours=3), by="home")
    ent = data["items"]["row:task-a1"]
    assert ent["first"] == ic.stamp(SHOWN) and ent["last"] == ic.stamp(SHOWN + timedelta(hours=3))
    data = ic.apply(data, [("task-a1", "", True)], now=NEXT, by="briefing:morning-briefing")
    assert data["items"]["row:task-a1"]["first"] == ic.stamp(NEXT)


def test_entries_not_shown_for_sixty_days_are_dropped():
    data = ic.apply({}, [("task-old", "", True)], now=SHOWN - timedelta(days=61), by="home")
    data = ic.apply(data, [("task-a1", "", True)], now=SHOWN, by="home")
    assert set(data["items"]) == {"row:task-a1"}


def test_note_writes_the_record_in_an_owner_process_alone(tmp_path, monkeypatch):
    import owner_trust
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: False)
    assert ic.note([("task-a1", "conv-a1", True)], now=SHOWN, by="home") is False
    assert not (priv / ic.STORE).exists()
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)
    assert ic.note([("task-a1", "conv-a1", True)], now=SHOWN, by="home") is True
    assert ic.note([], now=SHOWN, by="home") is False
    got = ic.load()
    assert got["items"]["row:task-a1"]["by"] == "home" and "conv:conv-a1" in got["items"]
    assert (priv / ic.STORE).stat().st_mode & 0o077 == 0
