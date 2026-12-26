#!/usr/bin/env python3
"""The closure rules for rows intake makes from one mail, and the hill
climb's record per kind of row.

  1. A row's origin is read from its id: a detector row, intake's other
     mail rows (task-, deadline-, kept- and twelve characters of the
     conversation id), or a row the EA or the owner wrote.
  2. A reply followed by an archive, or a reply with a file, closes a row
     intake made from that mail; on a row the EA wrote it proposes, and a
     submission or a form is never delivered by an email.
  3. The hill climb keeps one record per signal and origin, so a wrong
     close on a tracked row never moves the signal on mail rows.
  4. A new message reopens a closed row only when it asks something; after
     a reopen, a reply or an archive proposes until the record promotes it.
  5. The archive of a waiting detector row's own mail may be promoted.
  6. On a row a new message reopened, his answer to the one person who
     wrote since closes it; with two people writing it proposes.
  7. The nightly reconcile may say a reopened row asks nothing new, and
     puts that to him only after two quiet days.
"""
import json
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))
sys.path.insert(1, str(ROOT))

import closure  # noqa: E402
import closure_policy as cp  # noqa: E402
import closure_scrubber  # noqa: E402
import ledger as ledger_mod  # noqa: E402

T0 = datetime(2026, 9, 1, 12, 0, tzinfo=timezone.utc)
MAIL_TASK = "task-AbCdEfGhIjK="
MAIL_DATE = "deadline-AbCdEfGhIjK="
TRACKED = "task-journal-first-pass"


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
def ea(tmp_path, monkeypatch):
    d = tmp_path / "ea"
    (d / "state").mkdir(parents=True)
    (d / "config").mkdir()
    priv = tmp_path / "priv"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_DIR", str(d))
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setattr(cp, "_is_owner", lambda: True)
    cp.forget()
    yield d
    cp.forget()


def _db(ea: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(ea / "state" / "obligations-ledger.db"))
    conn.row_factory = sqlite3.Row
    conn.executescript(ledger_mod.SCHEMA)
    for m in ledger_mod.MIGRATIONS:
        try:
            conn.execute(m)
        except sqlite3.OperationalError:
            pass
    closure.ensure_schema(conn)
    return conn


def _add(conn, rid, *, type_="task", meta=None):
    born = "2026-08-01T12:00:00Z"
    conn.execute(
        "INSERT INTO ledger (id, type, status, description, conversation_id, date_identified, "
        "last_action, metadata, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (rid, type_, "open", f"desc {rid}", "c1", born, "", json.dumps(meta or {}), born, born))


def _policy(ea: Path, signals: dict) -> None:
    data = {"version": 1, "signals": {s: {"state": st, "since": "2026-09-01T00:00:00Z"}
                                      for s, st in signals.items()}}
    (ea / "state" / cp.POLICY_FILE).write_text(json.dumps(data))
    owner = cp.owner_path()
    owner.write_text(json.dumps(data))
    owner.chmod(0o600)
    cp.forget()


def _settle(conn, rid, signal, **kw):
    return closure.settle(conn, rid, signal=signal, actor="ledger_sync", note="n", **kw)["action"]


# ── 1. origin ─────────────────────────────────────────────────────────

def test_a_rows_origin_is_read_from_its_id():
    o = ledger_mod.row_origin
    assert {o("response-x"), o("priority-AAq="), o("sched-1"), o("thread-1")} == {"detector"}
    assert {o(MAIL_TASK), o(MAIL_DATE), o("kept-q6N-vjhsktA=")} == {"task"}
    assert {o(TRACKED), o("task-short"), o("synteric-coi"), o("")} == {"work"}
    assert closure.policy_key("user_archived", "response-x") == "user_archived"
    assert closure.policy_key("user_archived", MAIL_TASK) == "user_archived+task"
    assert closure.policy_key("user_replied_outlook", TRACKED) == "user_replied_outlook+work"
    assert cp.base_signal("user_replied_outlook+work") == "user_replied_outlook"
    assert cp.in_loop("user_archived+task") and not cp.in_loop("user_stated+work")
    assert cp.label("user_archived+task") == "user_archived (on mail that asks for work)"


# ── 2. the reply with the archive, the reply with a file ──────────────

@pytest.mark.parametrize("signal", sorted(closure.MAIL_DONE_SIGNALS))
def test_a_finished_mail_closes_the_row_intake_made_from_it(ea, signal):
    conn = _db(ea)
    _add(conn, MAIL_TASK)
    _add(conn, MAIL_DATE, type_="deadline")
    _add(conn, TRACKED)
    _add(conn, "task-ZbCdEfGhIjK=", meta={"closes_on": "submission"})
    _add(conn, "task-YbCdEfGhIjK=", type_="waiting")
    _add(conn, "task-XbCdEfGhIjK=", meta={"close_vetoes": {closure.KEPT_OPEN: _iso(T0)}})
    assert _settle(conn, MAIL_TASK, signal) == "closed"
    assert _settle(conn, MAIL_DATE, signal) == "closed"
    # work linked to the thread, work delivered somewhere else, someone
    # else's turn, a row he kept open: a question, never a close
    for rid in (TRACKED, "task-ZbCdEfGhIjK=", "task-YbCdEfGhIjK="):
        assert _settle(conn, rid, signal) == "proposed", rid
    assert _settle(conn, "task-XbCdEfGhIjK=", signal,
                   evidence_ts=_iso(T0 + timedelta(hours=1))) == "proposed"


def test_an_archive_or_a_reply_alone_is_a_question_on_a_row_for_mail_that_owes_work(ea):
    conn = _db(ea)
    _add(conn, MAIL_TASK)
    _add(conn, MAIL_DATE, type_="deadline")
    assert _settle(conn, MAIL_TASK, "user_archived") == "proposed"
    assert _settle(conn, MAIL_DATE, "user_replied_outlook") == "proposed"


def _sent(ts, to, files):
    return {"sentDateTime": ts, "conversationId": "c1", "hasAttachments": files,
            "toRecipients": [{"emailAddress": {"address": to}}]}


def test_the_scrubber_names_a_reply_that_carries_a_file():
    def fire(rid, msgs):
        entry = {"id": rid, "type": "task", "conversation_id": "c1",
                 "from_email": "pat@example.org", "date_identified": "2026-09-01T00:00:00Z"}
        times = {"c1": max(m["sentDateTime"] for m in msgs)}
        return closure_scrubber._user_replied_outlook(entry, times, sent_by_conv={"c1": msgs})[1]
    with_file = [_sent("2026-09-02T10:00:00Z", "pat@example.org", True)]
    assert fire(MAIL_TASK, with_file).startswith("replied_with_document (sent=2026-09-02T10:00:00Z")
    assert fire(TRACKED, with_file).startswith("replied_with_document ")
    # a detector row closes on any reply; a bare reply and a file sent
    # before the row began stay the plain signal
    assert fire("response-x", with_file).startswith("user_replied_outlook ")
    assert fire(MAIL_TASK, [_sent("2026-09-02T10:00:00Z", "pat@example.org", False)]
                ).startswith("user_replied_outlook ")
    assert fire(MAIL_TASK, [_sent("2026-08-30T10:00:00Z", "pat@example.org", True),
                            _sent("2026-09-02T10:00:00Z", "pat@example.org", False)]
                ).startswith("user_replied_outlook ")
    assert "hasAttachments" in closure_scrubber.SENT_FIELDS
    assert "file" in closure_scrubber.proposal_why("replied_with_document",
                                                   "replied_with_document (sent=2026-09-02T10:00:00Z)")


# ── 3. one record per signal and origin ───────────────────────────────

def test_decisions_are_filed_by_the_kind_of_row(ea):
    conn = _db(ea)
    for eid in ("response-a", MAIL_TASK, TRACKED):
        closure.record_event(conn, eid, "propose", tier="proposal", signal="user_replied_outlook",
                             actor="t", ts=_iso(T0))
        closure.record_event(conn, eid, "reject" if eid == TRACKED else "confirm",
                             tier="proposal", signal="user_replied_outlook", actor="t",
                             evidence={"signals": ["user_replied_outlook"]}, ts=_iso(T0 + timedelta(hours=1)))
    got = {(d.signal, d.right) for d in cp.decisions(conn, now=T0 + timedelta(days=9))}
    assert got == {("user_replied_outlook", True), ("user_replied_outlook+task", True),
                   ("user_replied_outlook+work", False)}


def test_a_promotion_on_detector_rows_closes_nothing_else_at_once(ea):
    conn = _db(ea)
    _add(conn, MAIL_TASK)
    _add(conn, "task-ZbCdEfGhIjK=")
    _policy(ea, {"user_archived": cp.PROMOTED})
    assert _settle(conn, MAIL_TASK, "user_archived") == "proposed"
    _policy(ea, {"user_archived+task": cp.PROMOTED})
    assert _settle(conn, "task-ZbCdEfGhIjK=", "user_archived") == "closed"


def test_a_reopen_on_a_tracked_row_leaves_the_mail_rows_record_alone(ea):
    conn = _db(ea)
    _add(conn, TRACKED)
    _policy(ea, {"calendar_event_match": cp.PROMOTED, "calendar_event_match+work": cp.PROMOTED})
    assert _settle(conn, TRACKED, "calendar_event_match") == "closed"
    row = conn.execute("SELECT * FROM ledger WHERE id = ?", (TRACKED,)).fetchone()
    closure.note_reopen(conn, row, actor="cli:cli")
    cp.forget()
    assert cp.state("calendar_event_match+work") == ""
    assert cp.state("calendar_event_match") == cp.PROMOTED


# ── 4. a new message on a closed row ──────────────────────────────────

@pytest.mark.parametrize("rec, courtesy", [
    ({"needs_reply": True, "state": "needs-reply", "ask": "Acknowledge receipt of the CV."}, True),
    ({"needs_reply": True, "state": "needs-reply", "deadline": "2026-12-18",
      "ask": "Send a brief acknowledgment to Pat confirming the interview is set."}, True),
    ({"needs_reply": True, "ask": "Send a brief note acknowledging Sam's interest."}, True),
    ({"needs_reply": False, "state": "fyi", "ask": ""}, True),
    ({"needs_reply": True, "ask": "Acknowledge the update and confirm the plan for the break."}, False),
    ({"needs_reply": True, "ask": "Acknowledge the feedback and decide whether to adopt it."}, False),
    ({"needs_reply": True, "ask": "Reply to Pat to acknowledge the draft and answer his question."},
     False),
    ({"needs_reply": True, "ask": "Confirm whether the lunch includes short talks."}, False),
    ({"needs_reply": False, "state": "todo", "ask": "Acknowledge the form."}, False),
    ({"needs_reply": False, "ask": "Thank Pat.", "response_mode": "submission"}, False),
    ({"needs_reply": True, "ask": ""}, False),
    ({}, False), (None, False),
])
def test_a_courtesy_asks_nothing_new(rec, courtesy):
    assert ledger_mod.record_courtesy_only(rec) is courtesy


def test_a_reply_after_the_new_message_has_its_own_record_and_starts_quiet(ea):
    """A reopened row is its own kind of row (`+renewed`): the record of
    the same signal on rows no message reopened does not move it. With no
    record of its own it starts quiet once the hill climb has a file, for
    evidence that closes the row without the new message."""
    conn = _db(ea)
    _add(conn, "response-a", type_="response_needed")
    closure.settle(conn, "response-a", signal="user_replied_outlook", actor="s", note="n",
                   evidence_ts="2026-09-02T08:00:00Z")
    row = conn.execute("SELECT * FROM ledger WHERE id = 'response-a'").fetchone()
    meta = closure.note_renew(conn, row, received="2026-09-02T10:00:00Z")
    conn.execute("UPDATE ledger SET status = 'open', metadata = ? WHERE id = 'response-a'",
                 (json.dumps(meta),))
    assert _settle(conn, "response-a", "user_replied_outlook",
                   evidence_ts="2026-09-02T09:00:00Z") == "vetoed"
    assert _settle(conn, "response-a", "user_replied_outlook",
                   evidence_ts="2026-09-02T11:00:00Z") == "proposed"
    _policy(ea, {"user_replied_outlook": cp.PROMOTED, "user_replied_outlook+renewed": ""})
    assert _settle(conn, "response-a", "user_replied_outlook",
                   evidence_ts="2026-09-02T11:00:00Z") == "proposed"
    _policy(ea, {"user_replied_outlook": ""})
    res = closure.settle(conn, "response-a", signal="user_replied_outlook", actor="ledger_sync",
                         note="n", evidence_ts="2026-09-02T11:00:00Z")
    assert (res["action"], res["tier"]) == ("closed", closure.QUIET)
    row = conn.execute("SELECT metadata FROM ledger WHERE id = 'response-a'").fetchone()
    assert json.loads(row[0])["closed_by"]["key"] == "user_replied_outlook+renewed"


# ── 5. a waiting detector row ─────────────────────────────────────────

def test_the_archive_of_a_waiting_detector_rows_mail_may_be_promoted(ea):
    conn = _db(ea)
    _add(conn, "response-w1", type_="waiting")
    _add(conn, "response-w2", type_="waiting")
    assert _settle(conn, "response-w1", "user_archived") == "proposed"
    _policy(ea, {"user_archived": cp.PROMOTED, "user_replied_outlook": cp.PROMOTED})
    assert _settle(conn, "response-w2", "user_replied_outlook") == "proposed"
    assert _settle(conn, "response-w2", "user_archived") == "closed"


# ── 6. the answer to the new message ──────────────────────────────────

MINE = {"me@example.edu"}
RENEWED = {"id": "response-a", "close_vetoes": {closure.NEW_ASK: "2026-09-02T09:59:59Z"}}


def _mail(frm, at, to=()):
    return {"from": {"emailAddress": {"address": frm}}, "receivedDateTime": at,
            "sentDateTime": at, "toRecipients": [{"emailAddress": {"address": a}} for a in to]}


def test_his_answer_to_the_one_person_who_wrote_since_the_close():
    ask = _mail("pat@example.org", "2026-09-02T10:00:00Z", ["me@example.edu"])
    old = _mail("me@example.edu", "2026-09-01T08:00:00Z", ["pat@example.org"])
    answer = _mail("me@example.edu", "2026-09-02T11:00:00Z", ["pat@example.org"])
    f = closure_scrubber.answers_new_ask
    assert f(RENEWED, [old, ask, answer], MINE) == "2026-09-02T11:00:00Z"
    # more from the same person after his answer changes nothing
    more = _mail("pat@example.org", "2026-09-02T11:05:00Z", ["me@example.edu"])
    assert f(RENEWED, [old, ask, answer, more], MINE) == "2026-09-02T11:00:00Z"
    # no answer yet; an answer to someone else; a second person writing
    assert f(RENEWED, [old, ask], MINE) == ""
    assert f(RENEWED, [ask, _mail("me@example.edu", "2026-09-02T11:00:00Z", ["sam@example.org"])],
             MINE) == ""
    other = _mail("sam@example.org", "2026-09-02T10:30:00Z", ["me@example.edu"])
    assert f(RENEWED, [ask, other, answer], MINE) == ""
    # a second person who wrote between the close and the reopening message,
    # and one who wrote before the close
    between = _mail("sam@example.org", "2026-09-02T09:00:00Z", ["me@example.edu"])
    closed = dict(RENEWED, closed_by={"at": "2026-09-01T12:00:00Z"})
    assert f(closed, [old, ask, answer], MINE) == "2026-09-02T11:00:00Z"
    assert f(closed, [old, between, ask, answer], MINE) == ""
    assert f(closed, [old, between, ask], MINE, sent_now=True) == ""
    assert f(dict(RENEWED, closed_by={"at": "2026-09-02T09:30:00Z"}), [old, between, ask, answer],
             MINE) == "2026-09-02T11:00:00Z"
    # a close time that cannot be read, or is later than the message
    for at in ("", None, "soon", "2026-09-03T00:00:00Z"):
        assert f(dict(RENEWED, closed_by={"at": at}), [old, ask, answer], MINE) == "2026-09-02T11:00:00Z"
    # a row no new message reopened, and a thread Graph could not give
    assert f({"id": "response-b"}, [ask, answer], MINE) == ""
    assert f(RENEWED, None, MINE) == ""
    # the Send button: the reply left a moment ago and is not listed yet
    assert f(RENEWED, [ask], MINE, sent_now=True) and not f(RENEWED, [ask, other], MINE, sent_now=True)


def test_the_scrubber_names_that_answer_only_with_the_thread():
    entry = dict(RENEWED, type="response_needed", conversation_id="c1",
                 from_email="pat@example.org", date_identified="2026-09-01T00:00:00Z")
    thread = [_mail("pat@example.org", "2026-09-02T10:00:00Z", ["me@example.edu"]),
              _mail("me@example.edu", "2026-09-02T11:00:00Z", ["pat@example.org"])]
    times = {"c1": "2026-09-02T11:00:00Z"}
    import unittest.mock as mock
    with mock.patch.object(closure_scrubber, "_user_addresses", lambda: MINE):
        got = closure_scrubber._user_replied_outlook(entry, times, sent_by_conv={"c1": []},
                                                     thread_fetch=lambda cid: thread)
        assert got == (True, "replied_to_new_ask (sent=2026-09-02T11:00:00Z)")
        plain = closure_scrubber._user_replied_outlook(entry, times, sent_by_conv={"c1": []})
        assert plain[1].startswith("user_replied_outlook ")


def test_that_answer_closes_a_reopened_reply_row_and_no_other(ea):
    conn = _db(ea)
    renewed = {"close_vetoes": {closure.NEW_ASK: "2026-09-02T09:59:59Z"}}
    _add(conn, "response-a", type_="response_needed", meta=renewed)
    _add(conn, "response-b", type_="response_needed", meta=renewed)
    _add(conn, "response-c", type_="response_needed",
         meta={"close_vetoes": {closure.NEW_ASK: "2026-09-02T09:59:59Z",
                                closure.KEPT_OPEN: "2026-09-02T10:30:00Z"}})
    _add(conn, MAIL_TASK, meta=renewed)
    conn.execute("UPDATE ledger SET conversation_id = 'conv-' || id")  # no sweep between them
    at = "2026-09-02T11:00:00Z"
    assert _settle(conn, "response-a", "user_replied_outlook", evidence_ts=at) == "proposed"
    assert _settle(conn, "response-b", closure.NEW_ASK_REPLY, evidence_ts=at) == "closed"
    assert _settle(conn, "response-c", closure.NEW_ASK_REPLY, evidence_ts=at) == "proposed"
    assert _settle(conn, MAIL_TASK, closure.NEW_ASK_REPLY, evidence_ts=at) == "proposed"
    assert closure.NEW_ASK_REPLY in closure.REPLY_SIGNALS and cp.in_loop(closure.NEW_ASK_REPLY)


# ── 7. the nightly reading of a reopened row ──────────────────────────

def test_no_ask_is_put_to_him_only_on_a_quiet_reopened_reply_row():
    import ledger_reconcile as rec
    now = datetime(2026, 9, 5, 8, 0, tzinfo=timezone.utc)
    row = {"id": "response-a", "type": "response_needed",
           "close_vetoes": {closure.NEW_ASK: "2026-09-02T09:59:59Z"}}
    quiet = {"latest": "2026-09-02T10:00:00Z", "user_replied_after_latest": False}
    assert rec.no_ask_holds(row, quiet, now)
    assert not rec.no_ask_holds(row, dict(quiet, latest="2026-09-04T10:00:00Z"), now)   # too soon
    assert not rec.no_ask_holds(row, dict(quiet, user_replied_after_latest=True), now)  # he wrote
    assert not rec.no_ask_holds({"id": "response-b", "type": "response_needed"}, quiet, now)
    assert not rec.no_ask_holds(dict(row, type="waiting"), quiet, now)
    assert not rec.no_ask_holds(row, None, now)
    assert rec.PROPOSING["no_ask"] == rec.NO_ASK_SIGNAL and cp.in_loop(rec.NO_ASK_SIGNAL)
    assert "reopened_by_new_message" in rec.SYSTEM


def test_a_no_ask_verdict_too_soon_leaves_the_row_open():
    import ledger_reconcile as rec
    now = datetime(2026, 9, 5, 8, 0, tzinfo=timezone.utc)
    rows = [{"id": "response-a", "type": "response_needed",
             "close_vetoes": {closure.NEW_ASK: "2026-09-02T09:59:59Z"}},
            {"id": "response-b", "type": "response_needed",
             "close_vetoes": {closure.NEW_ASK: "2026-09-04T09:59:59Z"}}]
    items = [{"ref": "R1", "thread": {"latest": "2026-09-02T10:00:00Z"}},
             {"ref": "R2", "thread": {"latest": "2026-09-04T10:00:00Z"}}]
    verdicts = [{"ref": r, "verdict": "no_ask", "of": "", "thread": "", "note": "",
                 "why": "Sep 2, pat: thanks only"} for r in ("R1", "R2")]
    asked, kept = [], {}
    out = rec.apply({"rows": rows, "label": "loose"}, items, {}, verdicts, now=now, dry_run=False,
                    propose=lambda rid, **kw: asked.append((rid, kw["signal"])) or {"action": "proposed"},
                    set_meta=lambda rid, **kw: kept.update({rid: kw["reconcile"]}),
                    append_action=lambda *a: None, set_conv=lambda *a: None)
    assert asked == [("response-a", rec.NO_ASK_SIGNAL)]
    assert [p["id"] for p in out["proposed"]] == ["response-a"]
    assert kept["response-b"]["verdict"] == "open"
