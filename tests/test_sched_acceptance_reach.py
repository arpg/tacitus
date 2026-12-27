"""The acceptance step reaches the replies it missed, and stays quiet where
an invite exists already.

The misses, from the weeks the owner typed "send an invite" after the
other side took one of his offered times: a reply that names the day of
the time it takes and no clock ("Tuesday works"); a reply an Outlook rule
filed outside the Inbox; an offer to two people, one of whom took the
time; his own Create card waiting when the next run came (the step posted
a second one); an event over the slot that is the meeting itself, shown
free or with the invitee on it; the record alone choosing one of several
offered times (the wrong one); two runs in the same minute each staging
the same reply; a thread and a draft for a window longer than the meeting
when the owner had sent the invite for a time in it. Every address and text is made up."""
from __future__ import annotations

import json
import os
import sys
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

os.environ.setdefault("EA_DIR", tempfile.mkdtemp(prefix="ea-test-reach-"))
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "preprocessor"))
import invite_offer as io  # noqa: E402
import sched_acceptance as sa  # noqa: E402
import sched_thread_state as st  # noqa: E402

TZ = ZoneInfo("America/Denver")
SENT_AT = "2026-11-03T03:00:00Z"
AT = datetime(2026, 11, 3, 17, 0, tzinfo=timezone.utc)
ME = "kit.calloway@example.edu"
THEM = "morgan.vasquez41@example.org"
OTHER = "sam.okafor12@example.org"
CTX = {"addrs": {ME}, "first": "Kit", "tz": "America/Denver", "default_minutes": 30}
OFFER = "Hi Morgan, would Mon Nov 30 at 9:00 am, Tue Dec 1 at 2:15 pm or Wed Dec 2 at 10:15 am MT work? Kit"
TUE = "2026-12-01T14:15:00-07:00"


def _sent(text=OFFER, to=(THEM,), conv="conv-1", at=SENT_AT):
    return {"id": "m-offer", "conversationId": conv, "sentDateTime": at, "subject": "Re: Seminar visit",
            "from": {"emailAddress": {"address": ME}},
            "toRecipients": [{"emailAddress": {"address": a}} for a in to], "ccRecipients": [],
            "body": {"contentType": "text", "content": text}}


def _offered(text=OFFER):
    return st.offers_from_sent([_sent(text)], tz=TZ)["conv-1"]["times"]


def _inbound(text, mid="m-pick", conv="conv-1", at="2026-11-03T17:00:00Z", frm=THEM):
    return {"id": mid, "conversationId": conv, "subject": "Re: Seminar visit", "receivedDateTime": at,
            "bodyPreview": text, "from": {"emailAddress": {"address": frm, "name": "Morgan Vasquez"}},
            "toRecipients": [{"emailAddress": {"address": ME}}]}


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("EA_PRIVATE_DIR", str(tmp_path / "private"))
    monkeypatch.setattr(io, "graph_read", lambda argv: {"events": []})
    return tmp_path


# ── a pick by its day ─────────────────────────────────────────────────

@pytest.mark.parametrize("reply", ["Tuesday works for me.", "Tue Dec 1 is great, thanks!",
                                   "Thanks Kit. Tuesday works. See you then!"])
def test_a_reply_that_names_the_day_of_one_offered_time_takes_it(reply):
    kind, picks, others = st.classify_reply(reply, _offered(), today=AT.date(), tz=TZ, at=AT)
    assert kind == "accepted" and others == []
    assert picks[0]["start"] == TUE and picks[0]["window"]["start"] == TUE


@pytest.mark.parametrize("reply,offer", [
    ("Does Tuesday work?", OFFER),                                   # a question says no yes
    ("Tuesday or Wednesday works.", OFFER),                          # two of them: the owner picks
    ("Tuesday doesn't work for me, sorry.", OFFER),                  # a time that does not work
    ("I'm away Tuesday.", OFFER),
    ("Sounds good, thanks!", "Hi Morgan, would Tue Dec 1 at 2:15 pm MT work? Kit"),  # a yes to no time
    ("Tuesday works.", "Hi Morgan, would Tue Dec 1 at 9:00 am or Tue Dec 1 at 2:15 pm MT work? Kit"),
])
def test_a_day_that_does_not_name_one_offered_time_takes_nothing(reply, offer):
    assert st.classify_reply(reply, _offered(offer), today=AT.date(), tz=TZ, at=AT)[0] == "none"


def test_the_thread_state_reads_a_pick_by_its_day():
    msgs = [{"from": {"address": ME}, "sent": SENT_AT, "to": [THEM], "text": OFFER},
            {"from": {"address": THEM}, "sent": "2026-11-03T17:00:00Z", "to": [ME], "text": "Tuesday works for me."}]
    a = st.analyze(msgs, {ME}, tz=TZ)
    assert a["state"] == "accepted" and a["accepted"]["start"] == TUE
    r = sa.from_thread(msgs, CTX, conversation_id="conv-1")
    assert r["event"]["start"] == TUE and r["event"]["end"] == "2026-12-01T14:45:00-07:00"
    assert r["event"]["attendees"] == THEM


def test_taken_never_takes_a_bare_yes_but_the_send_card_still_does():
    one = st.offers_from_sent([_sent("Would Tue Dec 1 at 2:15 pm MT work? Kit")], tz=TZ)["conv-1"]["times"]
    assert io.taken("Sounds good, see you then.", one, AT, TZ) is None
    assert io._took("Sounds good, see you then.", one, AT, TZ)[0] == "took", "the confirming reply's reading is unchanged"


def test_detect_finds_a_pick_by_its_day_and_plans_its_invite(monkeypatch):
    from preprocessor import preprocess as pp
    monkeypatch.setattr(sa, "context", lambda *a, **k: CTX)
    monkeypatch.setattr(sa, "_now", lambda: AT)
    found = pp.detect_scheduling_requests([_inbound("Hi Kit, Tuesday works for me. Morgan")], [], gate=None,
                                          sent_full=[_sent()])
    assert len(found) == 1 and found[0]["kind"] == "confirmation" and found[0]["offered_match"]
    plan = found[0]["acceptance"]
    assert plan["why"] == "" and plan["event"]["start"] == TUE and plan["event"]["attendees"] == THEM


# ── a reply filed outside the Inbox ───────────────────────────────────

class _Gate:
    """The gate's index (the record store) and its records."""
    on = True

    def __init__(self, recs=(), fields=None, now=AT):
        self.now = now
        self.user = {ME}
        self.index = {"by_id": {r["id"]: r for r in recs}, "by_conv": {}}
        for r in recs:
            self.index["by_conv"].setdefault(r["conversation_id"], []).append(r)
        self.fields = fields or {}

    def record_fields(self, item):
        return self.fields.get(item.get("message_id"))


def test_a_reply_a_rule_filed_outside_the_inbox_counts(monkeypatch, store):
    from preprocessor import preprocess as pp
    monkeypatch.setattr(sa, "context", lambda *a, **k: CTX)
    monkeypatch.setattr(sa, "_now", lambda: AT)
    filed = _inbound("Tue Dec 1 at 2:15 pm works for me.", mid="m-filed")
    reads = []
    monkeypatch.setattr(pp, "_fetch_reply",
                        lambda mid, conv, received: reads.append(mid) or (filed if mid == "m-filed" else {}))
    ok = {"status": "ok", "result": {"scheduling": "confirmation"}}
    recs = [dict(ok, id="m-filed", conversation_id="conv-1", received=filed["receivedDateTime"], **{"from": THEM}),
            dict(ok, id="m-early", conversation_id="conv-1", received="2026-11-02T10:00:00Z", **{"from": THEM}),
            dict(ok, id="m-mine", conversation_id="conv-1", received="2026-11-03T16:00:00Z", own=True, **{"from": ME}),
            dict(ok, id="m-else", conversation_id="conv-9", received="2026-11-03T16:00:00Z", **{"from": OTHER}),
            {"id": "m-note", "conversation_id": "conv-1", "received": "2026-11-03T16:30:00Z", "from": THEM,
             "status": "ok", "result": {"scheduling": "none"}}]
    found = pp.detect_scheduling_requests([], [], gate=_Gate(recs), sent_full=[_sent()])
    assert reads == ["m-filed"], \
        "only a reply after the offer, in its conversation, from them, that its record calls an acceptance, is read"
    assert [f["message_id"] for f in found] == ["m-filed"]
    assert found[0]["acceptance"]["event"]["start"] == TUE
    reads.clear()
    assert pp.detect_scheduling_requests([], [], gate=_Gate(recs), sent_full=[]) == [] and reads == [], \
        "no offer of times, nothing is read"
    in_inbox = pp.detect_scheduling_requests([filed], [], gate=_Gate(recs), sent_full=[_sent()])
    assert len(in_inbox) == 1 and reads == [], "a reply the Inbox fetch has is not read again"
    sa._store_append({"message_id": "m-filed", "key": "conv-1|2026-11-03T17:00", "status": "staged"})
    assert pp.detect_scheduling_requests([], [], gate=_Gate(recs), sent_full=[_sent()]) == [] and reads == [], \
        "a reply the acceptance log has handled is not read again"


# ── the record alone choosing one of several ──────────────────────────

def test_a_record_that_chose_one_of_several_offered_times_opens_a_thread(monkeypatch):
    from preprocessor import preprocess as pp
    monkeypatch.setattr(sa, "context", lambda *a, **k: CTX)
    monkeypatch.setattr(sa, "_now", lambda: AT)
    pick = _inbound("Thanks Kit, that works for me.")
    rec = {"state": "scheduling", "needs_reply": True, "scheduling": "confirmation", "offered_times": [TUE]}
    found = pp.detect_scheduling_requests([pick], [], gate=_Gate(fields={"m-pick": rec}), sent_full=[_sent()])
    assert len(found) == 1 and found[0]["kind"] == "confirmation" and "acceptance" not in found[0]
    assert found[0]["handoff"] == "Their reply names no day or time, and you offered several."
    one = _sent("Hi Morgan, would Tue Dec 1 at 2:15 pm MT work? Kit")
    found = pp.detect_scheduling_requests([pick], [], gate=_Gate(fields={"m-pick": rec}), sent_full=[one])
    assert found[0]["acceptance"]["event"]["start"] == TUE, "one offered time: the record's time is that one"


# ── an invite that exists or waits ────────────────────────────────────

def _item(start=TUE, mid="m-pick", conv="conv-1", received="2026-11-03T17:00:00Z", to=THEM):
    ev = {"subject": "Seminar visit", "start": start, "end": "2026-12-01T14:45:00-07:00", "attendees": to,
          "online": True, "timezone": "America/Denver", "conversation_id": conv, "source": sa.SOURCE}
    return {"message_id": mid, "conversation_id": conv, "received": received, "from": THEM,
            "from_name": "Morgan Vasquez", "subject": "Re: Seminar visit", "kind": "confirmation",
            "acceptance": {"event": ev, "why": "", "notes": [], "when": "Tue Dec 1, 2:15-2:45 PM MT", "minutes": 30}}


def _calendar(events, attendees=None):
    reads = []

    def read(argv):
        reads.append(argv[0])
        if argv[0] == "calendar-view":
            return {"events": events}
        return {"attendees": [{"emailAddress": {"address": a}} for a in (attendees or [])],
                "organizer": {"emailAddress": {"address": ME}}}
    read.reads = reads
    return read


def test_quiet_existing_drops_an_invite_that_waits_or_is_on_the_calendar(store):
    waiting = [{"action": "event_create", "start": TUE, "attendees": THEM}]
    assert sa.quiet_existing([_item()], staged=waiting, offers={}, read=_calendar([]), now=AT) == []
    log = sa._store_read()
    assert [(r["status"], r["why"]) for r in log] == [("exists", "An invite for that time waits for your Create already.")]
    again = _calendar([])
    assert sa.quiet_existing([_item()], staged=[], offers={}, read=again, now=AT) == [] and again.reads == [], \
        "logged once: a later run drops it with no calendar read"
    # the meeting on the calendar, shown free, with the invitee on it
    free = _calendar([{"id": "e1", "subject": "Visit", "show_as": "free", "attendees": 2, "others": 1}],
                     attendees=[THEM])
    assert sa.quiet_existing([_item(mid="m-2", conv="conv-2")], staged=[], offers={}, read=free, now=AT) == []
    # an EA hold is the slot kept for the meeting, never the meeting
    hold = _calendar([{"id": "h1", "subject": f"Hold: offered to {THEM}", "ea_hold": True, "show_as": "tentative"}])
    left = sa.quiet_existing([_item(mid="m-3", conv="conv-3")], staged=[], offers={}, read=hold, now=AT)
    assert [x["message_id"] for x in left] == ["m-3"]
    plain = {"message_id": "m-9", "kind": "new"}
    assert sa.quiet_existing([plain], staged=[], offers={}, read=_calendar([]), now=AT) == [plain]


def _engine(issues=()):
    def runner(argv):
        return 0, json.dumps({"issues": list(issues), "calendar_fetch_errors": []}), ""
    return runner


def test_stage_takes_an_event_an_invitee_is_on_as_the_meeting(store):
    theirs = [{"type": "conflict", "conflict_with": "Weekly sync", "theirs": True}]
    out = sa.stage([_item()], runner=_engine(theirs), set_last_action=lambda *a: None, now=AT,
                   staged=[], offers={}, read=_calendar([]))
    assert out[0]["handoff"] == "A meeting at that time is already on your calendar: Weekly sync."


def test_stage_drops_an_invite_that_came_to_exist_and_notes_the_row(store):
    notes = []
    item = dict(_item(), row_id="sched-m-pick")
    out = sa.stage([item], runner=_engine(), set_last_action=lambda rid, t: notes.append((rid, t)), now=AT,
                   staged=[{"start": TUE, "attendees": THEM}], offers={}, read=_calendar([]))
    assert out == [] and notes == [("sched-m-pick", "2026-11-03: they took Tue Dec 1, 2:15-2:45 PM MT; no invite "
                                                    "staged: An invite for that time waits for your Create already.")]
    assert [r["status"] for r in sa._store_read()] == ["exists"]


def test_two_runs_stage_one_reply_once(store):
    """The intake and the hourly check start in the same minute: the second
    finds the first one's record under the lock and stages nothing."""
    kw = dict(runner=_engine(), set_last_action=lambda *a: None, now=AT, staged=[], offers={}, read=_calendar([]))
    first = sa.stage([_item()], **kw)
    second = sa.stage([_item()], **kw)
    assert first[0]["staged_event"]["start"] == TUE and second == []
    assert [r["status"] for r in sa._store_read()] == ["staged"]
    # another reply in the thread for the same time is the same invite
    assert sa.stage([_item(mid="m-later", received="2026-11-04T09:00:00Z")], **kw) == []


def test_waiting_invites_reads_the_bots_payload_store(store):
    d = store / "private"
    d.mkdir(mode=0o700)
    p = d / sa.BUTTON_PAYLOADS
    p.write_text(json.dumps({"k1": {"created_at": 1, "payload": {"action": "event_create", "start": TUE,
                                                                  "attendees": THEM}},
                             "k2": {"created_at": 1, "payload": {"action": "send_draft", "draft_id": "d"}}}))
    os.chmod(p, 0o600)
    assert sa.waiting_invites() == [{"action": "event_create", "start": TUE, "attendees": THEM}]
    p.unlink()
    assert sa.waiting_invites() == []


def test_queue_scheduling_leaves_an_existing_invite_out_before_the_register(monkeypatch, store):
    from preprocessor import preprocess as pp
    registered = []
    monkeypatch.setattr(pp, "lane_scheduling", lambda found, gate: found)
    monkeypatch.setattr(pp, "sched_channel_configured", lambda *a: True)
    monkeypatch.setattr(pp, "register_new_scheduling_requests", lambda items: registered.extend(items) or [])
    monkeypatch.setattr(pp, "write_proactive_queue", lambda reqs: len(reqs))
    monkeypatch.setattr(sa, "waiting_invites", lambda: [{"start": TUE, "attendees": THEM}])
    monkeypatch.setattr(sa, "_live_offers", lambda: {})
    plain = {"message_id": "m-new", "conversation_id": "conv-5", "kind": "new", "subject": "Coffee"}
    pp.queue_scheduling([_item(), plain], gate=None)
    assert [r["message_id"] for r in registered] == ["m-new"], "no row and no thread for an invite that waits"


# ── a window longer than the meeting ──────────────────────────────────

WINDOW_OFFER = "Hi Morgan, a 30-minute call? I have Tue Dec 1, 2026, 1:00-4:00 PM MT or Wed Dec 2, 2026, 9:00-11:00 AM MT. Kit"
TOOK = "Hi Kit, Tue Dec 1, 2026, 1:00-4:00 PM MT works for me."


def _window_item(reply=TOOK, mid="m-pick", to=(THEM,)):
    offer = st.offers_from_sent([_sent(WINDOW_OFFER, to=to)], tz=TZ)["conv-1"]
    kind, picks, _others = st.classify_reply(reply, offer["times"], today=AT.date(), tz=TZ, at=AT)
    assert kind == "accepted"
    plan = sa.build_event(picks[0], offer=offer, conversation_id="conv-1", ctx=CTX, now=AT,
                          reply={"from": THEM, "from_name": "Morgan Vasquez", "subject": "Re: Seminar visit",
                                 "text": reply})
    assert plan["event"] is None and "The start is open." in plan["why"]
    return dict(_item(mid=mid), acceptance=plan)


def _event(start="14:15", end="14:45", **kw):
    return {"id": "e1", "subject": "Catch-up", "attendees": 2, "others": 1, "event_type": "singleInstance",
            "start_local": f"2026-12-01T{start}:00-07:00", "end_local": f"2026-12-01T{end}:00-07:00", **kw}


def _quiet(item, events=(), attendees=(THEM,), staged=(), offers=None, created="2026-11-03T16:55:00Z"):
    base = _calendar(list(events), attendees=list(attendees))

    def read(argv):
        got = base(argv)
        return dict(got, createdDateTime=created) if argv[0] == "get-event" and created else got
    left = sa.quiet_existing([item], staged=list(staged), offers=offers or {}, read=read, now=AT)
    return left, base.reads


def test_a_window_whose_meeting_is_booked_opens_no_thread(store):
    left, reads = _quiet(_window_item(), [_event()])
    assert left == [] and reads == ["calendar-view", "get-event"]
    log = sa._store_read()
    assert [r["status"] for r in log] == ["exists"] and log[0]["why"].startswith("It is on your calendar already")
    again, reads = _quiet(_window_item(), [])
    assert again == [] and reads == [], "logged once: a later run reads no calendar"
    # a calendar that does not say when an event was made
    assert _quiet(_window_item(mid="m-2") | {"conversation_id": "conv-2"}, [_event()], created="")[0] == []


def test_a_card_that_waits_for_a_time_in_the_window_opens_no_thread(store):
    card = {"action": "event_create", "start": TUE, "attendees": THEM}
    assert _quiet(_window_item(), staged=[card])[0] == []
    assert _quiet(_window_item(mid="m-2") | {"conversation_id": "conv-2"},
                  staged=[dict(card, start="2026-12-01T16:00:00-07:00"), dict(card, attendees=OTHER)])[0], \
        "a card after the window, or for someone else, is another meeting's"


@pytest.mark.parametrize("events,kw", [
    ([_event(subject="Morgan and Sam: budget")], {"attendees": (OTHER,)}),   # their first name in a title
    ([_event(subject="Seminar visit", others=0, attendees=0)], {}),          # the thread's subject, no one on it
    ([_event(start="12:30", end="13:30")], {}),                              # not inside the window
    ([_event(start_local="", end_local="")], {}),                            # its time cannot be told
    ([_event(event_type="occurrence")], {}),                                 # a standing meeting they share
    ([_event()], {"created": "2026-11-01T10:00:00Z"}),                       # made before the offer
    ([_event(ea_hold=True)], {}),
    ([], {}),
])
def test_another_meeting_in_the_window_keeps_the_thread(store, events, kw):
    item = _window_item()
    left, _reads = _quiet(item, events, **kw)
    assert left == [item] and sa._store_read() == []


def test_a_calendar_that_cannot_be_read_keeps_the_thread(store):
    item = _window_item()
    assert sa.quiet_existing([item], staged=[], offers={}, read=lambda argv: {"error": "no answer"}, now=AT) == [item]


@pytest.mark.parametrize("reply", [
    "Tue Dec 1, 2026, 1:00-4:00 PM MT probably works.",
    "Tue Dec 1, 2026, 1:00-4:00 PM MT works. I will send a Zoom link.",
    "Tue Dec 1, 2026, 1:00-4:00 PM MT works. Should I bring the draft budget?",
])
def test_a_window_reply_that_is_not_a_plain_yes_keeps_the_thread(store, reply):
    item = _window_item(reply)
    assert _quiet(item, [_event()]) == ([item], []), "the calendar is not even asked"


def test_the_window_they_took_goes_to_the_thread(store):
    out = sa.stage([_window_item()], runner=_engine(), set_last_action=lambda *a: None, now=AT,
                   staged=[], offers={}, read=_calendar([]))
    assert out[0]["window"] == "Tue Dec 1, 1:00-4:00 PM MT" and "acceptance" not in out[0]
    assert out[0]["handoff"].startswith("They took the Tue Dec 1, 1:00-4:00 PM MT window")
