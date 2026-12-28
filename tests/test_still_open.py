"""Still open and one item, one place (docs/webchat.md, Today, Still open;
docs/ea/briefing-data.md): an item shown before with no act and no change
since goes to the tail of Today's one list, saying so, and is counted, not
named, in the briefing; an item a live card in Action requests carries is
the card's alone. Made-up days, rows and cards only."""
from __future__ import annotations

import json
import sys
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "tests"))

import home_fixtures as F  # noqa: E402
import home_items as I  # noqa: E402
import home_screen as H  # noqa: E402
import item_change as ic  # noqa: E402

DAY = date(2026, 3, 10)                       # a Tuesday


def _yesterday_morning() -> datetime:
    return datetime.combine(DAY - timedelta(days=1), dtime(8, 0), F.ZONE)


def _src(shown=("response-r1", "task-s2", "deadline-w1"), events=None):
    src = F.sources("normal")
    src.showings = ic.apply({}, [(lid, (src.rows.get(lid) or {}).get("conversation_id") or "", True)
                                 for lid in shown], now=_yesterday_morning(), by="home")
    src.events = {} if events is None else events
    return src


# ── Home ──────────────────────────────────────────────────────────────

def test_an_item_shown_yesterday_with_nothing_new_is_still_open_not_left():
    with F.on(DAY):
        src = _src()
        left = [x["id"] for x in H.left(src)]
        quiet = [x["id"] for x in H.still_open(src)]
    assert "reply:response-r1" in quiet and "item:task-s2" in quiet
    assert "reply:response-r1" not in left and "item:task-s2" not in left
    assert "reply:response-r2" in left                       # never shown: new
    assert "item:deadline-w1" in left                        # due tomorrow: its date came
    assert any(x.startswith("request:") for x in left)       # a card is never Still open


def test_new_mail_or_a_work_event_brings_it_back_to_the_list():
    with F.on(DAY):
        src = _src(events={"task-s2": [datetime.combine(DAY, dtime(9, 0), F.ZONE).isoformat()]})
        src.rows["response-r1"]["thread_brief"] = {**src.rows["response-r1"].get("thread_brief", {}),
                                                   "last_inbound": datetime.combine(DAY, dtime(7, 0), F.ZONE)
                                                   .isoformat()}
        left = {x["id"]: x["_seen"] for x in H.left(src)}
    assert left["reply:response-r1"] == "changed:mail" and left["item:task-s2"] == "changed:ledger"


def test_an_item_first_shown_today_stays_on_the_list_all_day():
    with F.on(DAY):
        src = F.sources("normal")
        src.showings = ic.apply({}, [("response-r1", "conv-r1", True)],
                                now=datetime.combine(DAY, dtime(8, 0), F.ZONE), by="home")
        src.events = {}
        got = {x["id"]: x["_seen"] for x in H.left(src)}
    assert got["reply:response-r1"] == "today"


def test_with_no_record_read_nothing_is_still_open():
    with F.on(DAY):
        src = F.sources("normal")
        assert src.showings is None and H.still_open(src) == []
        src = _src()
        src.events = None   # the ledger's events could not be read: every row counts as changed
        assert H.still_open(src) == []


def test_still_open_is_the_tail_of_the_one_list_and_opens_its_thread():
    """Nothing new since he saw it: the item stays on Today, after the rest,
    in the ranking's order, saying why; never a fold of its own."""
    with F.on(DAY):
        src = _src()
        p = H.build(src)
        refs = [x["ref"] for x in p["left"]]
        f = I.find(src, "reply:response-r1")
    tail = [x["ref"] for x in p["left"] if x["why_kind"] == "quiet"]
    assert tail == ["reply:response-r1", "item:task-s2"] and refs[-2:] == tail
    assert {x["why"] for x in p["left"] if x["why_kind"] == "quiet"} == {"No change since you saw it"}
    assert p["held"] == [] and "fold" not in p
    assert f is not None and f.lid == "response-r1"


def test_what_home_records_as_shown_is_fresh_only_when_new_or_changed():
    with F.on(DAY):
        src = _src()
        H.build(src)
        lines = src.listed["shown"]
    got = {x["_lid"]: ic.fresh(x["_seen"]) for x in lines if x.get("kind") in H.QUIET_KINDS}
    assert got["response-r2"] is True and got["deadline-w1"] is True
    assert got["response-r1"] is False                       # Still open is shown at the tail, not fresh


def test_home_lists_an_item_its_card_carries_once_as_the_card():
    """A Send card in Action requests that names a reply row: Home lists the
    card in the reply's place, never the reply beside it."""
    with F.on(DAY):
        src = F.sources("normal")
        card = F.request("w43", "send", "Send email", "Re: Seminar date", "To Sam Rivera", dm="dm")
        card["card"] = {"kind": "send", "actions": [{"value": json.dumps({"ledger_id": "response-r1",
                                                                          "conversation_id": "conv-r1"})}]}
        src.requests = {"waiting": [card], "done": []}
        ids = [x["id"] for x in H.left(src)]
        kinds = {x["id"]: x["kind"] for x in H.left(src)}
    assert kinds["reply:response-r1"] == "request" and "request:w43" not in ids


# ── the briefing ──────────────────────────────────────────────────────

NOW = datetime(2026, 3, 10, 15, 0, tzinfo=timezone.utc)


def _cands():
    return {"R1": {"kind": "reply", "ledger_id": "response-b1", "conversation_id": "conv-b1", "title": "Room"},
            "L1": {"kind": "ledger", "ledger_id": "task-b2", "conversation_id": "", "title": "Poster"},
            "L2": {"kind": "ledger", "ledger_id": "task-b3", "conversation_id": "conv-b3", "title": "Badge"},
            "L3": {"kind": "ledger", "ledger_id": "task-b4", "conversation_id": "", "title": "Keys"}}


def _b():
    rows = [{"id": "response-b1", "status": "open", "conversation_id": "conv-b1"},
            {"id": "task-b2", "status": "open"},
            {"id": "task-b3", "status": "open", "conversation_id": "conv-b3"},
            {"id": "task-b4", "status": "open", "deadline": "2026-03-11"}]
    return {"open_obligations": rows}


def test_the_post_leaves_out_what_is_still_open_and_what_a_card_carries():
    import remote_briefing as rb
    before = NOW - timedelta(days=1)
    seen = {"showings": ic.apply({}, [("task-b2", "", True), ("task-b4", "", True), ("response-b1", "", True)],
                                 now=before, by="briefing:morning-briefing"),
            "events": {"response-b1": [(NOW - timedelta(hours=2)).isoformat()]},
            "card_ids": set(), "card_convs": {"conv-b3"}}
    cands = _cands()
    quiet, carded = rb.select_new(cands, _b(), now=NOW, seen=seen)
    assert quiet == ["L1"] and carded == ["L2"]
    assert set(cands) == {"R1", "L3"}      # R1 changed (a work event), L3's date is tomorrow


def test_the_afternoon_post_never_repeats_the_morning_post():
    import remote_briefing as rb
    morning = NOW - timedelta(hours=6)
    seen = {"showings": ic.apply({}, [("task-b2", "", True)], now=morning, by="briefing:morning-briefing"),
            "events": {}}
    cands = _cands()
    quiet, _carded = rb.select_new(cands, _b(), now=NOW, seen=seen)
    assert "L1" in quiet


def test_with_nothing_read_the_post_keeps_every_item():
    import remote_briefing as rb
    cands = _cands()
    assert rb.select_new(cands, _b(), now=NOW, seen={}) == ([], [])
    assert len(cands) == 4


def test_the_post_counts_what_is_still_open_in_one_line():
    import remote_briefing as rb
    b = {"open_obligations": [], "delta_summary": {}}
    plan = {"get_done_today": []}
    post = rb.render_morning(b, {}, plan, now=NOW, drafts=[], escalated=[], still_open=3)
    assert rb.STILL_OPEN_LINE.format(n="3 items") in post
    after = rb.render_afternoon(b, {}, {"since_morning": []}, now=NOW, still_open=1)
    assert rb.STILL_OPEN_LINE.format(n="1 item") in after
    assert "*Still open*" not in rb.render_morning(b, {}, plan, now=NOW, drafts=[], escalated=[])


def test_what_the_post_showed_is_recorded_its_lines_and_its_drafts():
    import remote_briefing as rb
    view = {"items": [{"ledger_id": "task-b2", "conversation_id": ""}, {"ledger_id": "", "conversation_id": ""}]}
    drafts = [{"ref": "R1", "ok": True}, {"ref": "L2", "ok": False, "decision": "Yes or no?"}]
    assert rb.shown_items(view, drafts, _cands()) == [("task-b2", "", True), ("response-b1", "conv-b1", True)]


def test_live_card_keys_reads_the_live_cards_of_the_last_week(tmp_path):
    import web_requests
    now = 1_800_000_000.0
    rows = {"dm|1": {"kind": "send", "status": "live", "created": now - 3600,
                     "actions": {"send": {"value": json.dumps({"ledger_id": "response-c1",
                                                               "conversation_id": "conv-c1"})}}},
            "dm|2": {"kind": "close", "status": "retired", "created": now - 3600,
                     "actions": {"done": {"value": json.dumps({"ledger_id": "task-c2"})}}},
            "dm|3": {"kind": "replies", "status": "live", "created": now - 8 * 86400,
                     "actions": {"a": {"value": json.dumps({"ledger_ids": ["task-c3"]})}}}}
    path = tmp_path / "chat-cards.json"
    path.write_text(json.dumps(rows))
    path.chmod(0o600)
    tmp_path.chmod(0o700)
    assert web_requests.live_card_keys(path, now=now) == ({"response-c1"}, {"conv-c1"})
    assert web_requests.live_card_keys(tmp_path / "none.json", now=now) == (set(), set())
