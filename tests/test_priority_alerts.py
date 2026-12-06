#!/usr/bin/env python3
"""preprocessor/priority_alerts.py: which mail breaks through as a priority
alert, why it says it fired, and the report that measured the triggers.

These pin: the install's mode (off, people and flags, all) and its
default; the triggers a message trips and what fires in each mode; the
plain words an alert gives; that "reminder" and "asap" fire no more; that
the check reads no mail with alerts off; and the report's counts by
trigger and outcome over a made-up ledger, sent-mail index and chat store,
with no subject, name or address in what it prints.
"""
from __future__ import annotations

import json
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO / "preprocessor"))

import ledger  # noqa: E402
import priority_alerts as pa  # noqa: E402

VIP = {"lee.example@example.edu"}


def _msg(subject="Lunch", preview="See you then.", frm="sam@example.org", importance="normal",
         flagged=False) -> dict:
    return {"id": "m1", "subject": subject, "bodyPreview": preview, "importance": importance,
            "from": {"emailAddress": {"address": frm, "name": "Sam"}},
            "flag": {"flagStatus": "flagged" if flagged else "notFlagged"}}


def test_the_default_mode_is_people_and_flags_and_a_bad_value_reads_as_it(tmp_path):
    cfg = tmp_path / "ea-config.json"
    cfg.write_text("{}")
    assert pa.mode(cfg) == "people" == pa.DEFAULT_MODE
    for val, want in (("off", "off"), ("all", "all"), ("loud", "people")):
        cfg.write_text(json.dumps({"priority_alerts": {"mode": val}}))
        assert pa.mode(cfg) == want
    cfg.write_text(json.dumps({"priority_alerts": "all"}))
    assert pa.mode(cfg) == "people"


def test_each_mode_fires_on_its_triggers():
    cases = {
        "list": (_msg(frm="Lee.Example@example.edu"), ["vip"]),
        "flag": (_msg(flagged=True), ["flag"]),
        "importance": (_msg(importance="high"), ["importance"]),
        "word": (_msg(subject="Deadline moved", preview="Action required by Friday."),
                 ["kw:deadline", "kw:action required"]),
        "none": (_msg(), []),
    }
    fired = {m: {k for k, (msg, _) in cases.items() if pa.fires(pa.triggers(msg, VIP), m)}
             for m in pa.MODES}
    for name, (msg, want) in cases.items():
        assert pa.triggers(msg, VIP) == want, name
    assert fired == {"off": set(), "people": {"list", "flag"},
                     "all": {"list", "flag", "importance", "word"}}


def test_reminder_and_asap_fire_no_more():
    msg = _msg(subject="Reminder: badge renewal", preview="Please renew ASAP.")
    assert pa.triggers(msg, VIP) == [] and not pa.fires([], "all")
    assert "reminder" not in pa.KEYWORDS and "asap" not in pa.KEYWORDS


def test_an_alert_says_why_in_plain_words():
    assert pa.reason(["vip"]) == "from someone on your list"
    assert pa.reason(["vip", "flag"]) == "from someone on your list, and you flagged it"
    assert pa.reason(["importance", "kw:deadline"]) == \
        'the sender marked it important, and it says "deadline"'
    assert pa.reason([]) == ""


def test_the_check_reads_no_mail_with_alerts_off(monkeypatch):
    from preprocessor import preprocess as pp

    def no_read(*a, **k):
        raise AssertionError("the check read mail with alerts off")
    monkeypatch.setattr(pp._priority_alerts, "mode", lambda *a, **k: "off")
    monkeypatch.setattr(pp.graph, "get_messages", no_read)
    monkeypatch.setattr(pp.graph, "get_sent", no_read)
    out = pp.run_priority_check()
    assert out["priority_emails"] == [] and out["alert_mode"] == "off"


def test_people_mode_leaves_the_words_and_importance_out():
    from preprocessor import preprocess as pp
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    inbox = [dict(_msg(subject="Urgent: form", importance="high"), id="u1", receivedDateTime=now,
                  conversationId="c1"),
             dict(_msg(frm="lee.example@example.edu"), id="v1", receivedDateTime=now, conversationId="c2"),
             dict(_msg(flagged=True), id="f1", receivedDateTime=now, conversationId="c3")]
    rows = pp.detect_priority_emails(inbox, VIP, sent=[], mode="people")
    assert [(r["message_id"], r["reason"]) for r in rows] == [
        ("v1", "from someone on your list"), ("f1", "you flagged it")]
    assert {r["message_id"] for r in pp.detect_priority_emails(inbox, VIP, sent=[], mode="all")} == \
        {"u1", "v1", "f1"}


# ── the report ────────────────────────────────────────────────────────

T0 = datetime(2026, 3, 2, 15, 0, tzinfo=timezone.utc)


def _iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
def data(tmp_path):
    """A ledger with five alerts, a sent-mail index and a chat store."""
    db = tmp_path / "ledger.db"
    conn = sqlite3.connect(db)
    conn.executescript(ledger.SCHEMA)
    for m in ledger.MIGRATIONS:
        try:
            conn.execute(m)
        except sqlite3.OperationalError:
            pass

    def row(rid, notes, conv, *, hours=0, meta=None, status="completed", closed_h=None, desc="Lunch"):
        made = T0 + timedelta(hours=hours)
        closed = _iso(made + timedelta(hours=closed_h)) if closed_h is not None else None
        conn.execute("INSERT INTO ledger (id, type, status, description, notes, conversation_id, metadata, "
                     "created_at, updated_at, closed_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (rid, "response_needed", status, f"Priority email: {desc}", notes, conv,
                      json.dumps(meta or {}), _iso(made), _iso(made), closed))
    # answered: a reply in the sent index an hour later
    row("priority-a", "Flags: VIP. See you then.", "conv-a", closed_h=30)
    # archived by the owner within the day
    row("priority-b", "Flags: urgent. Reminder: badge.", "conv-b", hours=1, closed_h=2,
        meta={"closed_by": {"actor": "ledger_sync", "signal": "user_archived", "at": _iso(T0 + timedelta(hours=3))}})
    # closed by the system: a sibling close
    row("priority-c", "Flags: urgent. Nothing to see.", "conv-c", hours=2, closed_h=1,
        meta={"closed_by": {"actor": "cli:owner", "signal": "detector_sibling", "at": _iso(T0 + timedelta(hours=3))}})
    # sat: still open; its triggers recorded by the new check
    row("priority-d", "Flags: VIP, flagged. Hello.", "conv-d", hours=3, status="open",
        meta={"priority_alert": {"triggers": ["vip", "flag"]}})
    # the owner wrote in its chat thread
    row("priority-e", "Flags: urgent. Please reply by tomorrow.", "conv-e", hours=4, status="open")
    # before the window: left out
    row("priority-old", "Flags: VIP. Old.", "conv-old", hours=-24 * 30)
    conn.commit()
    conn.close()

    sent = tmp_path / "sent-index.db"
    s = sqlite3.connect(sent)
    s.execute("CREATE TABLE mail (id TEXT PRIMARY KEY, conversation_id TEXT, sent_at TEXT)")
    s.execute("INSERT INTO mail VALUES ('s1', 'conv-a', ?)", (_iso(T0 + timedelta(hours=1)),))
    s.execute("INSERT INTO mail VALUES ('s2', 'conv-c', ?)", (_iso(T0 - timedelta(hours=5)),))
    s.commit()
    s.close()

    store = tmp_path / "webchat.sqlite"
    w = sqlite3.connect(store)
    w.execute("CREATE TABLE messages (channel TEXT, thread_key TEXT, author TEXT, posted_at REAL, history INT)")
    w.execute("INSERT INTO messages VALUES ('main', 't9', 'owner', ?, 0)",
              ((T0 + timedelta(hours=5)).timestamp(),))
    w.commit()
    w.close()
    threads = tmp_path / "item-threads.json"
    threads.write_text(json.dumps({"conv-e": {"channel": "main", "thread": "t9", "at": 0, "messages": []}}))
    return {"ledger_db": db, "sent_db": sent, "store": store, "threads_file": threads}


def test_the_report_counts_each_trigger_and_what_became_of_its_mail(data):
    rep = pa.report(since=T0 - timedelta(days=1), until=T0 + timedelta(days=2), **data)
    assert rep["alerts"] == 5
    assert rep["all"] == {"n": 5, "answered": 1, "chat": 1, "archived": 1, "closed_by_you": 0,
                          "closed_by_system": 1, "closed_unrecorded": 0, "sat": 1}
    t = rep["triggers"]
    assert t["vip"]["n"] == 2 and t["vip"]["answered"] == 1 and t["vip"]["sat"] == 1
    assert t["flag"] == {**t["flag"], "n": 1, "sat": 1}
    assert t["kw:reminder"]["archived"] == 1                 # a former word, read back from the row
    assert t["importance"]["closed_by_system"] == 1          # "urgent" with no word: the mark
    assert t["kw:by tomorrow"]["chat"] == 1
    assert rep["sent_through"] == _iso(T0 + timedelta(hours=1))[:10]


def test_the_rendered_report_has_counts_and_no_mail(data):
    text = pa.render(pa.report(since=T0 - timedelta(days=1), until=T0 + timedelta(days=2), **data))
    assert "| From someone on the list | 2 | 1 | 0 | 1 (50%) | 0 | 0 | 1 |" in text
    assert "| **Every alert** | 5 | 1 | 1 | 2 (40%) | 1 | 1 | 1 |" in text
    for word in ("Lunch", "badge", "Hello", "conv-", "priority-"):
        assert word not in text


def test_the_report_reads_without_writing(data, tmp_path):
    before = {p: p.stat().st_mtime_ns for p in tmp_path.iterdir()}
    pa.report(since=T0 - timedelta(days=1), until=T0 + timedelta(days=2), **data)
    assert {p: p.stat().st_mtime_ns for p in tmp_path.iterdir()} == before


def test_the_report_command_prints_the_table(data, monkeypatch, capsys):
    monkeypatch.setattr(pa, "_paths", lambda: data)
    assert pa.main(["report", "--since", "2026-03-01"]) == 0
    assert "| **Every alert** | 5 |" in capsys.readouterr().out
    monkeypatch.setattr(pa, "_paths", lambda: {**data, "ledger_db": data["ledger_db"].with_name("none.db")})
    assert pa.main(["report"]) == 1
