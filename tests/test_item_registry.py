"""The item registry in shadow (preprocessor/item_registry.py,
docs/ARCHITECTURE.md, One item).

An item is the ledger rows one key names: a work case, else a mail
thread, else a row (after its merge). Here: every line Home lists resolves
to exactly one key; two rows on one thread are one item with a lead row
and a part; a merged row joins its primary; a case owns its thread; the
states on a pinned day, held winning over confirm; Home's lists against
the items, a held row with a waiting Send card among them; the log (codes
and keys only, once a day, nowhere else written); the switch in the web
block's `home`, off by default; and a registry failure that never stops
Home's tick. Made-up data only."""
from __future__ import annotations

import builtins
import io
import json
import os
import sqlite3
import sys
import types
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "tests"))

import home_fixtures as F  # noqa: E402
import home_screen as H  # noqa: E402
import item_registry as R  # noqa: E402
import test_not_done_hold as T  # noqa: E402

# A pinned day for the states.
TODAY = date(2026, 11, 20)
NOW = datetime(2026, 11, 20, 20, 0, tzinfo=timezone.utc).timestamp()


def send_card(rid: str, conv: str, draft: str = "", what: str = "Re: Seminar date") -> dict:
    """A waiting Send card for a draft on `conv`, as Action requests lists it."""
    r = F.request(rid, "send", "Send email", what, "To Sam Rivera")
    value = {"conversation_id": conv, **({"draft_id": draft} if draft else {})}
    r["card"]["actions"][0]["value"] = json.dumps(value)
    return r


def snap_of(src, **kw) -> R.Snap:
    """The snapshot of `src` with nothing read from a live store."""
    return R.snapshot(src, **{"cases": [], "merges": {}, "drafts": {}, "threads": {}, **kw})


def no_extras(src) -> dict:
    return {"cases": getattr(src, "cases", None) or [], "merges": {}, "drafts": {}, "threads": {}}


def item(items, key) -> R.Item:
    return next(it for it in items if it.key == key)


# ── one key for every line Home lists ─────────────────────────────────

@pytest.mark.parametrize("state", ["normal", "overdue", "travel", "unchecked", "kept", "done", "held"])
def test_every_line_on_home_resolves_to_exactly_one_key(state):
    src = T.held_sources() if state == "held" else T.sources(state)
    lines = H.left(src) + H.on_hold(src) + H.done(src)
    assert lines
    snap = snap_of(src)
    items = R.build(snap)
    keys = [it.key for it in items]
    assert len(keys) == len(set(keys))
    unnamed = []
    for x in lines:
        key, named = R.entry_key(x, snap)
        assert isinstance(key, str) and key
        lid = x.get("_lid")
        holders = [it.key for it in items if lid and (lid in it.rows or lid in {str(r["id"]) for r in it.closed})]
        assert len(holders) <= 1, (x["id"], holders)
        if holders:
            assert holders == [key], x["id"]
        if not named:
            assert key == f"ref:{x['id']}"
            unnamed.append(x)
    # an answered request whose card names nothing is the one line that names no item
    assert {x["kind"] for x in unnamed} <= {"answered"}


def test_each_kind_of_thing_resolves_by_its_own_link():
    src = T.sources()
    src.rows["response-r1"]["close_proposal"] = {"why": "They said thanks", "first_at": "2026-11-19T10:00:00Z"}
    snap = snap_of(src, drafts={"AAMkD-1": ["response-r2"]},
                   threads={"conv-r1": ("main", "t5"), "row:task-s2": ("main", "t6")})
    assert R.resolve("row", "deadline-w1", snap) == "conv:conv-w1"
    assert R.resolve("row", "task-s2", snap) == "row:task-s2"
    assert R.resolve("conversation", "conv-r2", snap) == "conv:conv-r2"
    assert R.resolve("proposal", "response-r1", snap) == "conv:conv-r1"
    # a draft by the rows its records name, else by its card's thread
    assert R.resolve("draft", {"draft_id": "AAMkD-1", "conversation_id": "conv-zz"}, snap) == "conv:conv-r2"
    assert R.resolve("draft", {"draft_id": "AAMkD-9", "conversation_id": "conv-r1"}, snap) == "conv:conv-r1"
    assert R.resolve("card", send_card("w50", "conv-zz", "AAMkD-1"), snap) == "conv:conv-r2"
    assert R.resolve("card", {"kind": "replies", "actions": [{"value": json.dumps({"rows": ["task-s2"]})}]},
                     snap) == "row:task-s2"
    assert R.resolve("view", {"ledger_id": "", "conversation_id": "conv-w1"}, snap) == "conv:conv-w1"
    assert R.resolve("case", "rv-1", snap) == "case:rv-1"
    assert R.resolve("chat", ("main", "t5"), snap) == "conv:conv-r1"
    assert R.resolve("chat", ("main", "t6"), snap) == "row:task-s2"
    assert R.resolve("chat", {"channel": "main", "thread_key": "t7", "_ids": ["deadline-w1"], "_convs": []},
                     snap) == "conv:conv-w1"


def test_a_card_or_a_conversation_that_names_two_items_attaches_to_none():
    src = T.sources()
    snap = snap_of(src)
    both = {"kind": "replies", "actions": [{"value": json.dumps({"rows": ["task-s2", "deadline-w1"]})}]}
    assert R.resolve("card", both, snap) == ""
    talk = {"id": "c1", "channel": "main", "thread_key": "t9", "state": "needs_you", "title": "About two things",
            "_ids": ["task-s2", "deadline-w1"], "_convs": []}
    assert R.resolve("chat", talk, snap) == ""
    # on Home: two rows no other line names, so the conversation is a line of its own
    for rid in ("task-n1", "task-n2"):
        src.rows[rid] = {"id": rid, "type": "task", "status": "open", "description": "A badge to renew"}
        src.open_ids.add(rid)
    talk["_ids"] = ["task-n1", "task-n2"]
    src.one_list = True
    src.conversations = [talk]
    line = next(x for x in H.left(src) if x["kind"] == "conversation")
    snap = snap_of(src)
    assert R.entry_key(line, snap) == (f"ref:{line['id']}", False)
    found = R.compare(R.build(snap), [line], [], [], [], snap=snap)
    assert {"code": "unresolved", "key": f"ref:{line['id']}", "home": "left"} in found
    # one that names one row attaches to its item
    talk["_ids"] = ["task-n1"]
    snap = snap_of(src)
    assert R.entry_key(line, snap) == ("row:task-n1", True)
    assert item(R.build(snap), "row:task-n1").chats == [("main", "t9")]


# ── one item: its rows, its merges, its case ──────────────────────────

def test_two_rows_on_one_thread_are_one_item_with_a_lead_row_and_a_part():
    src = T.sources()
    src.rows["task-r2b"] = {"id": "task-r2b", "type": "task", "status": "open", "conversation_id": "conv-r2",
                            "description": "Return the signed data form", "deadline": "2099-01-01"}
    src.open_ids.add("task-r2b")
    snap = snap_of(src)
    items = R.build(snap)
    form = item(items, "conv:conv-r2")
    assert set(form.rows) == {"response-r2", "task-r2b"}
    assert form.lead in form.rows and form.parts == [r for r in form.rows if r != form.lead]
    assert len([it for it in items if "conv-r2" in it.convs]) == 1
    assert R.resolve("row", "task-r2b", snap) == R.resolve("row", "response-r2", snap) == "conv:conv-r2"
    # the row with a close proposal leads: the item looks done
    src.rows["task-r2b"]["close_proposal"] = {"why": "The form came back", "first_at": "2026-11-19T10:00:00Z"}
    form = item(R.build(snap_of(src)), "conv:conv-r2")
    assert form.lead == "task-r2b" and R.state(form) == "looks_done" and R.next_step(form) == "check_done"


def test_a_merged_row_resolves_to_its_primary():
    rows = {"task-m1": {"id": "task-m1", "type": "task", "status": "open", "conversation_id": "conv-m1",
                        "description": "Book the room for the review"},
            "task-p1": {"id": "task-p1", "type": "task", "status": "open", "conversation_id": "conv-p1",
                        "description": "Plan the review"}}
    assert R.key_for_row(rows["task-m1"], (), {"task-m1": "task-p1"}, rows) == "conv:conv-p1"
    assert R.key_for_row(rows["task-m1"], (), {}, rows) == "conv:conv-m1"
    snap = R.Snap(today=TODAY, rows=rows, merges={"task-m1": "task-p1"})
    items = R.build(snap)
    assert [it.key for it in items] == ["conv:conv-p1"] and set(items[0].rows) == {"task-m1", "task-p1"}
    assert R.resolve("conversation", "conv-m1", snap) == "conv:conv-p1"    # its own thread holds only it
    # the briefing's own merge counts too
    src = T.sources()
    src.briefing = {**src.briefing, "open_obligations": [{"id": "task-s2", "merged_into": "deadline-w1"}]}
    assert R.resolve("row", "task-s2", snap_of(src)) == "conv:conv-w1"


def test_a_case_owns_its_thread_and_its_rows():
    src = T.sources()
    case = {"id": "rv-1", "case_kind": "review", "kind": "review", "status": "open", "decision": "accepted",
            "case_ledger_id": "task-q1", "questions": [],
            "parts": [{"id": "rp1", "name": "Referee report", "state": "accepted", "ledger_id": "row-rp1",
                       "conversation_id": "conv-r2", "due": "2099-01-01"}]}
    snap = snap_of(src, cases=[case])
    assert R.resolve("row", "response-r2", snap) == "case:rv-1"          # its mail thread is the case's
    assert R.resolve("conversation", "conv-r2", snap) == "case:rv-1"
    assert R.resolve("row", "task-q1", snap) == "case:rv-1"              # the request's own row
    assert R.resolve("card", send_card("w51", "conv-r2"), snap) == "case:rv-1"
    review = item(R.build(snap), "case:rv-1")
    assert review.case is case and "response-r2" in review.rows and "conv-r2" in review.convs
    # a row whose own record names the case belongs to it too
    src.rows["task-x1"] = {"id": "task-x1", "type": "task", "status": "open", "conversation_id": "conv-x1",
                           "work_case": {"kind": "review", "case": "rv-1", "part": "rp1"}}
    src.open_ids.add("task-x1")
    assert R.resolve("row", "task-x1", snap_of(src, cases=[case])) == "case:rv-1"


# ── the states, on a pinned day ───────────────────────────────────────

def _row(rid="task-a1", conv="conv-a1", **kw) -> dict:
    row = {"id": rid, "type": "task", "status": "open", "description": "Order the poster tubes",
           "conversation_id": conv, "thread_brief": {"last_inbound": "2026-11-17T09:00:00Z"}}
    row.update(kw)
    return row

def test_two_rows_on_one_gmail_thread_are_one_item():
    a = {"id": "response-g1", "conversation_id": "", "gmail_thread_id": "thr-gmail-0001"}
    b = {"id": "response-g2", "conversation_id": None, "gmail_thread_id": "thr-gmail-0001"}
    rows = {a["id"]: a, b["id"]: b}
    assert R.key_for_row(a, rows=rows) == R.key_for_row(b, rows=rows) == "conv:thr-gmail-0001"
    assert R.thread_of({"conversation_id": "conv-x", "gmail_thread_id": "thr-y"}) == "conv-x"



HOLD = {"at": "2026-11-18T10:00:00Z", "day": "2026-11-18", "inbound": "2026-11-17T09:00:00Z", "by": "user"}


def _state(*rows, requests=None, turns=None, notes=None, closed=None) -> R.Item:
    snap = R.Snap(today=TODAY, now=NOW, rows={r["id"]: r for r in rows}, closed=list(closed or []),
                  requests={"waiting": list(requests or [])}, turns=dict(turns or {}), notes=list(notes or []))
    items = R.build(snap)
    assert len(items) == 1
    return items[0]


def test_each_state_and_its_next_step():
    it = _state(_row())
    assert (R.state(it), R.next_step(it)) == ("needs_you", "do")
    owed = _row(type="response_needed", source_message_id="m-1", thread_brief={})
    assert R.next_step(_state(owed)) == "reply"
    asks = _row(reply_queue={"outcome": "decision", "note": "Which date suits you?"})
    assert R.next_step(_state(asks)) == "answer"
    it = _state(_row(close_proposal={"why": "The tubes came", "first_at": "2026-11-19T10:00:00Z"}))
    assert (R.state(it), R.next_step(it)) == ("looks_done", "check_done")
    it = _state(_row(hold=dict(HOLD)))
    assert (R.state(it), R.next_step(it)) == ("held", "resume")
    it = _state(_row(status="snoozed", snooze_until="2026-11-24"))
    assert (R.state(it), R.next_step(it)) == ("later", "wait")
    it = _state(_row(follow_up_after="2026-11-25"))
    assert (R.state(it), R.next_step(it)) == ("waiting", "wait")
    it = _state(_row(), requests=[send_card("w60", "conv-a1")])
    assert (R.state(it), R.next_step(it)) == ("confirm", "confirm")
    it = _state(_row(), turns={"task-a1": {"state": "writing"}})
    assert (R.state(it), R.next_step(it)) == ("working", "none")
    it = _state(_row(), notes=[{"conv": "conv-a1", "state": "working"}])
    assert R.state(it) == "working"
    gone = {"id": "task-a1", "conversation_id": "conv-a1", "closed_at": "2026-11-20T15:00:00Z"}
    it = _state(closed=[gone])
    assert (R.state(it), R.next_step(it)) == ("done", "none")
    assert set(R.PLACE) == set(R.STATES)


def test_held_wins_over_confirm():
    """A held item with a draft is held: its draft waits with it."""
    it = _state(_row(hold=dict(HOLD)), requests=[send_card("w61", "conv-a1", "AAMkD-61")])
    assert it.cards and R.state(it) == "held" and R.next_step(it) == "resume"


def test_a_row_held_on_a_thread_holds_the_thread_and_new_mail_brings_it_back():
    other = _row("task-a2", description="Pay the poster invoice")
    it = _state(_row(hold=dict(HOLD)), other)
    assert R.state(it) == "held" and it.lead == "task-a1" and it.parts == ["task-a2"]
    back = _row(hold=dict(HOLD), thread_brief={"last_inbound": "2026-11-19T08:00:00Z"})
    assert R.state(_state(back)) == "needs_you"


# ── Home's lists against the items ────────────────────────────────────

def _held_with_card() -> H.Sources:
    """held_sources with a Send card waiting for the seminar reply the owner holds."""
    src = T.held_sources()
    src.requests["waiting"].append(send_card("w43", "conv-r1", "AAMkD-43"))
    return src


def test_a_held_row_with_a_waiting_send_card_logs_held_card_left(tmp_path):
    src = _held_with_card()
    p = H.build(src)
    assert "request:w43" in T.refs(p["left"]) and "reply:response-r1" in T.refs(p["held"])
    snap = snap_of(src, drafts={"AAMkD-43": ["response-r1"]})
    items = R.build(snap)
    assert R.state(item(items, "conv:conv-r1")) == "held"
    found = R.compare(items, src.listed["left"], src.listed["held"], src.listed["done"],
                      src.requests["waiting"], snap=snap, hidden=src.listed["hidden"])
    assert {"code": "held_card_left", "key": "conv:conv-r1", "home": "left", "state": "held"} in found
    assert {"code": "two_places", "key": "conv:conv-r1", "home": "held+left", "state": "held"} in found
    log = tmp_path / "item-registry" / "disagreements.jsonl"
    got = R.shadow(src, {}, path=log, extras=no_extras)
    assert ("held_card_left", "conv:conv-r1") in {(r["code"], r["key"]) for r in got}
    # where Home agrees with the items, nothing about them is said
    assert not [d for d in found if d["key"] in ("conv:conv-r2", "conv:conv-w1", "row:task-s2")]


def test_a_held_items_card_waiting_in_action_requests_is_held_card_left_too():
    src = _held_with_card()
    H.build(src)
    snap = snap_of(src)
    left = [x for x in src.listed["left"] if x["id"] != "request:w43"]    # say Home left the card out
    found = R.compare(R.build(snap), left, src.listed["held"], src.listed["done"], src.requests["waiting"],
                      snap=snap)
    assert {"code": "held_card_left", "key": "conv:conv-r1", "home": "requests", "state": "held"} in found


def test_the_other_codes():
    src = T.sources()
    H.build(src)
    snap = snap_of(src)
    items = R.build(snap)
    left, held, done = src.listed["left"], src.listed["held"], src.listed["done"]
    found = R.compare(items, left, held, done, src.requests["waiting"], snap=snap)
    codes = {(d["code"], d["key"]) for d in found}
    assert ("unresolved", "ref:answered:w40") in codes                # its card names nothing
    assert ("orphan_draft", "conv:conv-w41") in codes                 # a Send card with no row behind it
    # an item that needs the owner and shows nowhere
    src.rows["task-n1"] = {"id": "task-n1", "type": "task", "status": "open", "description": "Renew the badge"}
    src.open_ids.add("task-n1")
    H.build(src)
    snap = snap_of(src)
    found = R.compare(R.build(snap), src.listed["left"], src.listed["held"], src.listed["done"], [], snap=snap)
    assert {"code": "not_selected", "key": "row:task-n1", "home": "none", "state": "needs_you"} in found
    # Home lists a snoozed row: its state puts it nowhere
    src.rows["task-s2"].update(status="snoozed", snooze_until="2099-01-01")
    snap = snap_of(src)
    found = R.compare(R.build(snap), src.listed["left"], [], [], [], snap=snap)
    assert {"code": "state_differs", "key": "row:task-s2", "home": "left", "state": "later"} in found
    # an item whose ref moved since the last look
    refs = R.refs_of(R.placed(src.listed["left"], [], [], snap))
    moved = dict(refs, **{"conv:conv-r1": ["proposal:response-r1"]})
    found = R.compare(R.build(snap), src.listed["left"], [], [], [], snap=snap, prev_refs=moved)
    assert {"code": "ref_differs", "key": "conv:conv-r1", "was": "proposal", "now": "reply"} in found
    assert not [d for d in R.compare(R.build(snap), src.listed["left"], [], [], [], snap=snap, prev_refs=refs)
                if d["code"] == "ref_differs"]
    assert {d["code"] for d in found} <= set(R.CODES)


def test_a_line_a_choice_took_off_is_not_counted():
    src = T.sources()
    H.build(src)
    snap = snap_of(src)
    gone = next(x for x in src.listed["left"] if x["id"] == "item:task-s2")
    left = [x for x in src.listed["left"] if x is not gone]
    found = R.compare(R.build(snap), left, [], src.listed["done"], [], snap=snap)
    assert ("not_selected", "row:task-s2") in {(d["code"], d["key"]) for d in found}
    found = R.compare(R.build(snap), left, [], src.listed["done"], [], snap=snap, hidden=[gone])
    assert "row:task-s2" not in {d["key"] for d in found}


# ── the log ───────────────────────────────────────────────────────────

WORDS = ("Send the workshop review", "Workshop reviews", "Seminar date", "Sam Rivera", "Jo Rivera", "Alex Kim",
         "Data access form", "slides", "committee", "Lab budget", "Pat Example", "Parking permit", "Newsletter",
         "Room booking", "Re: Seminar", "jo.rivera@example.org", "Order the poster")


def test_the_log_holds_codes_and_keys_never_a_title_or_a_name(tmp_path):
    src = _held_with_card()
    src.rows["task-n1"] = {"id": "task-n1-sam-rivera-badge", "type": "task", "status": "open",
                           "description": "Renew the badge for Sam Rivera"}
    src.rows["task-n1-sam-rivera-badge"] = src.rows.pop("task-n1")
    src.open_ids.add("task-n1-sam-rivera-badge")
    H.build(src)
    log = tmp_path / "item-registry" / "disagreements.jsonl"
    got = R.shadow(src, {}, path=log, extras=no_extras)
    text = log.read_text()
    assert got and len(text.splitlines()) == len(got)
    for word in WORDS + ("sam-rivera", "badge", "task-n1", "response-r1", "task-s2"):
        assert word.lower() not in text.lower(), word
    for line in text.splitlines():
        rec = json.loads(line)
        assert set(rec) <= set(R.LINE_KEYS) and rec["code"] in R.CODES
        assert rec["day"] == datetime.fromtimestamp(src.now, F.ZONE).date().isoformat()
        assert rec["key"].split(":", 1)[0] in ("case", "conv", "row", "ref")
        if rec["key"].startswith(("row:", "ref:")):
            assert "#" in rec["key"]
        for k in ("home", "state", "was", "now"):
            assert all(part in R.STATES + ("left", "held", "done", "none", "requests", "reply", "item",
                                           "proposal", "request", "closed", "answered")
                       for part in rec.get(k, "none").split("+")), rec
    assert (log.stat().st_mode & 0o777) == 0o600 and (log.parent.stat().st_mode & 0o777) == 0o700


def test_each_disagreement_is_logged_once_a_day_even_after_a_restart(tmp_path):
    src = _held_with_card()
    H.build(src)
    log = tmp_path / "item-registry" / "disagreements.jsonl"
    first = R.shadow(src, {}, path=log, extras=no_extras)
    assert first
    state = {}
    assert R.shadow(src, state, path=log, extras=no_extras) == []        # a new process: read from the log
    assert R.shadow(src, state, now=src.now + 60, path=log, extras=no_extras) == []   # not before five minutes
    assert len(log.read_text().splitlines()) == len(first)
    src.now += 86400                                                      # the next day it is said again
    H.build(src)
    again = R.shadow(src, {}, path=log, extras=no_extras)
    assert {(r["code"], r["key"]) for r in again} >= {("held_card_left", "conv:conv-r1")}


def test_the_report_counts_by_code_over_the_last_days(tmp_path, capsys):
    log = tmp_path / "item-registry" / "disagreements.jsonl"
    log.parent.mkdir(mode=0o700)
    lines = [{"day": "2026-11-18", "code": "unresolved", "key": "ref:answered:#a"},
             {"day": "2026-11-19", "code": "unresolved", "key": "ref:answered:#a"},
             {"day": "2026-11-20", "code": "unresolved", "key": "ref:answered:#b"},
             {"day": "2026-11-20", "code": "held_card_left", "key": "conv:c1"},
             {"day": "2026-11-12", "code": "two_places", "key": "conv:c2"}]
    log.write_text("".join(json.dumps(x) + "\n" for x in lines) + "not json\n")
    log.chmod(0o600)
    rep = R.report(3, today=TODAY, path=log)
    assert rep["since"] == "2026-11-18" and rep["counts"] == {"held_card_left": 1, "unresolved": 3}
    assert rep["keys"] == {"unresolved": 2, "held_card_left": 1}
    assert list(rep["counts"]) == ["held_card_left", "unresolved"]       # in the order of CODES
    assert R.report(1, today=TODAY, path=log)["counts"] == {"held_card_left": 1, "unresolved": 1}
    assert R.report(7, today=TODAY, path=tmp_path / "item-registry" / "none.jsonl")["counts"] == {}
    R._print_report(rep)
    out = capsys.readouterr().out
    assert "held_card_left" in out and "2026-11-18 to 2026-11-20" in out


def test_the_shadow_writes_nothing_but_its_log(tmp_path, monkeypatch):
    """With the live reads on (a scratch tree), the only file opened for
    writing and the only directory made are the log's; a database is
    opened read-only."""
    src = _held_with_card()
    H.build(src)
    src.cases = None                         # the cases are read from the store too
    log = tmp_path / "private" / "item-registry" / "disagreements.jsonl"
    R.live_extras(src)                       # the modules it reads with, loaded before the watch
    writes: list = []
    real_os_open, real_open, real_mkdir, real_connect = os.open, builtins.open, os.mkdir, sqlite3.connect
    flags = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC

    def os_open(path, fl, *a, **kw):
        if fl & flags:
            writes.append(str(path))
        return real_os_open(path, fl, *a, **kw)

    def py_open(file, mode="r", *a, **kw):
        if not isinstance(file, int) and any(c in str(mode) for c in "wax+"):   # a descriptor was opened above
            writes.append(str(file))
        return real_open(file, mode, *a, **kw)

    def mkdir(path, *a, **kw):
        writes.append(str(path))
        return real_mkdir(path, *a, **kw)

    def connect(database, *a, **kw):
        if "mode=ro" not in str(database):
            writes.append(str(database))
        return real_connect(database, *a, **kw)
    monkeypatch.setattr(os, "open", os_open)
    monkeypatch.setattr(builtins, "open", py_open)
    monkeypatch.setattr(io, "open", py_open)
    monkeypatch.setattr(os, "mkdir", mkdir)
    monkeypatch.setattr(sqlite3, "connect", connect)
    got = R.shadow(src, {}, path=log)
    monkeypatch.undo()
    assert got and log.exists()
    assert writes and set(writes) <= {str(log), str(log.parent), str(log.parent.parent)}, writes
    # a process that is not the owner's has no log, and writes nothing
    assert R.log_path() is None
    assert R.shadow(src, {}, extras=no_extras) == []


# ── the switch and Home's tick ────────────────────────────────────────

class _FE(T._FE):
    def __init__(self, home=None):
        super().__init__()
        self.cfg = {"home": home} if home is not None else {}


def _home(src, home_block=None):
    fe = _FE(home_block)
    return H.Home(fe, clock=lambda: src.now, sources=lambda tz: src, background=False)


def test_the_switch_is_off_unless_the_web_block_says_shadow():
    assert "registry" not in H.home_settings({})
    assert "registry" not in H.home_settings({"home": {"registry": "off"}})
    assert "registry" not in H.home_settings({"home": {"registry": "on"}})
    assert H.home_settings({"home": {"registry": "shadow"}})["registry"] == "shadow"
    assert H.DEFAULT_REGISTRY == "off" and H.REGISTRY_MODES == ("off", "shadow")


def test_a_settings_save_keeps_the_switch_and_the_page_never_shows_it(monkeypatch):
    import web_notify_settings as wns
    block = {"web": {"home": {"tone": "dry", "registry": "shadow"}}}
    monkeypatch.setattr(wns, "_rewrite", lambda change, what: change(block))
    fe = _FE({"tone": "dry", "registry": "shadow"})
    fe.cards_default = lambda: "dm"  # an install from before Where you answer had its third choice
    fe.home = H.Home(fe, sources=lambda tz: T.sources(), background=False)
    page = H.HomeSettings(fe)
    assert page.get() == {"tone": "dry", "push": "plain", "briefing": "home", "answers": "home", "evening": "short"}
    assert page.save({"briefing": "post"}) == {"tone": "dry", "push": "plain", "briefing": "post", "answers": "home",
                                               "evening": "short", "saved": True}
    assert block["web"]["home"]["registry"] == "shadow" and fe.home.settings["registry"] == "shadow"


def test_with_the_switch_off_the_tick_never_asks_the_registry(tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(H, "_registry", lambda: asked.append(1) or R)
    monkeypatch.setattr(R, "log_path", lambda: tmp_path / "item-registry" / "disagreements.jsonl")
    src = _held_with_card()
    for block in (None, {"registry": "off"}, {"tone": "dry"}):
        home = _home(src, block)
        p = home.tick()
        assert p["left"] and home._registry_state == {} and home._registry_src is None
    assert asked == [] and not (tmp_path / "item-registry").exists()


def test_with_the_switch_on_the_tick_logs_and_changes_nothing_home_shows(tmp_path, monkeypatch):
    log = tmp_path / "item-registry" / "disagreements.jsonl"
    monkeypatch.setattr(R, "log_path", lambda: log)
    monkeypatch.setattr(R, "live_extras", no_extras)
    off = _home(_held_with_card()).tick()
    home = _home(_held_with_card(), {"registry": "shadow"})
    on = home.tick()
    assert on == off
    rec = [json.loads(x) for x in log.read_text().splitlines()]
    assert ("held_card_left", "conv:conv-r1") in {(r["code"], r["key"]) for r in rec}
    assert home._registry_state["refs"]["conv:conv-r1"] == ["reply:response-r1", "request:w43"]


def test_a_registry_failure_never_breaks_the_tick(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "log_path", lambda: tmp_path / "item-registry" / "disagreements.jsonl")
    off = _home(_held_with_card()).tick()

    def boom(*a, **kw):
        raise RuntimeError("the registry broke")
    for target in ("build", "compare", "snapshot", "live_extras"):
        monkeypatch.setattr(R, target, boom)
        home = _home(_held_with_card(), {"registry": "shadow"})
        assert home.tick() == off
        monkeypatch.undo()
        monkeypatch.setattr(R, "log_path", lambda: tmp_path / "item-registry" / "disagreements.jsonl")
    monkeypatch.setattr(H, "_registry", boom)
    assert _home(_held_with_card(), {"registry": "shadow"}).tick() == off
    monkeypatch.setattr(H, "_registry", lambda: types.SimpleNamespace(shadow=boom))
    assert _home(_held_with_card(), {"registry": "shadow"}).tick() == off
