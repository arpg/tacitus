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
import threading
import types
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

os.environ.setdefault("EA_DIR", tempfile.mkdtemp(prefix="ea-test-reach-"))
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "preprocessor"))
import calendar_people as cp  # noqa: E402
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
    ("Tuesday doesn't work for me, sorry.", OFFER),                  # a time that does not work
    ("I'm away Tuesday.", OFFER),
    ("Sounds good, thanks!", "Hi Morgan, would Tue Dec 1 at 2:15 pm MT work? Kit"),  # a yes to no time
    ("Tuesday works.", "Hi Morgan, would Tue Dec 1 at 9:00 am or Tue Dec 1 at 2:15 pm MT work? Kit"),
])
def test_a_day_that_does_not_name_one_offered_time_takes_nothing(reply, offer):
    assert st.classify_reply(reply, _offered(offer), today=AT.date(), tz=TZ, at=AT)[0] == "none"


@pytest.mark.parametrize("record", [None, ("confirmation", TUE)])
@pytest.mark.parametrize("reply, count", [("Tuesday or Wednesday works.", 2), ("Both work for me.", 3), ("Either works for me.", 3)])
def test_a_yes_to_more_than_one_offered_time_opens_a_thread_and_no_card(monkeypatch, reply, count, record):
    [found] = _detect(monkeypatch, reply, record=record)
    assert found["acceptance"]["event"] is None and found["handoff"] == f"They named {count} of the times you offered."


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
    assert io.taken("Sounds good, see you then.", one, AT, TZ)[1] is None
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
    assert len(found) == 1 and found[0]["kind"] == "confirmation" and found[0]["acceptance"]["event"] is None
    assert found[0]["handoff"] == "Their reply names no day or time, and you offered several."
    one = _sent("Hi Morgan, would Tue Dec 1 at 2:15 pm MT work? Kit")
    found = pp.detect_scheduling_requests([pick], [], gate=_Gate(fields={"m-pick": rec}), sent_full=[one])
    assert found[0]["acceptance"]["event"]["start"] == TUE, "one offered time: the record's time is that one"
    pick = _inbound("Thanks Kit! Noted, 2:15 PM my time then.")
    found = pp.detect_scheduling_requests([pick], [], gate=_Gate(fields={"m-pick": rec}), sent_full=[one])
    assert found[0]["handoff"] == "They named the time on another clock." and found[0]["acceptance"]["event"] is None


def _detect(monkeypatch, reply, *offers, record=None):
    from preprocessor import preprocess as pp
    monkeypatch.setattr(sa, "context", lambda *a, **k: CTX)
    monkeypatch.setattr(sa, "_now", lambda: AT)
    rec = record and {"state": "scheduling", "needs_reply": True, "scheduling": record[0], "offered_times": [record[1]]}
    sent = [_sent(o, at=f"2026-11-03T{i * 2:02}:30:00Z") for i, o in enumerate(offers or (OFFER,), 1)]
    return pp.detect_scheduling_requests([_inbound(reply)], [], gate=_Gate(fields={"m-pick": rec} if rec else {}), sent_full=sent)


@pytest.mark.parametrize("offers", [
    ("Would Tue Dec 1 at 2:15 PM (4:15 PM your time) or Wed Dec 2 at 10 AM (12 PM your time) work?",),
    ("Would Tue Dec 1 at 2:15 PM MT / 4:15 PM your time work?",), ("How is Tue Dec 1 at 2:15 PM (that's 4:15 PM your time)?",),
    (OFFER, "To be clear, Tue Dec 1 at 2:15 PM here is 4:15 PM your time.")])
def test_an_offer_on_two_clocks_still_makes_the_invite(monkeypatch, offers):
    found = _detect(monkeypatch, "Tue Dec 1 at 2:15 PM MT works for me.", *offers)
    assert [f["acceptance"]["event"]["start"] for f in found] == [TUE]


def test_a_yes_to_an_offer_on_their_clock_opens_a_thread(monkeypatch):
    offers = (OFFER, "I meant Tue Dec 1 at 2:15 PM your time.")
    for reply, record in (("Tue Dec 1 at 2:15 PM works.", None), ("Tuesday works for me.", None),
                          ("Thanks, that works!", ("confirmation", TUE)), ("Tue Dec 1 at 2:15 PM works.", ("proposes-times", TUE))):
        found = _detect(monkeypatch, reply, *offers, record=record)
        assert len(found) == 1 and found[0]["acceptance"]["event"] is None and found[0]["offered_times"] == []
        assert found[0]["handoff"].startswith("You named your times on their clock")
    assert _detect(monkeypatch, "Tuesday does not work.", *offers) == _detect(monkeypatch, "Here is the paper.", *offers) == []
    # an offer written after the answer does not change what the answer meant
    late = _detect(monkeypatch, "Thanks, that works!", *(["No times here."] * 8), offers[1], record=("confirmation", TUE))
    assert not any(f.get("handoff", "").startswith("You named") for f in late)


@pytest.mark.parametrize("offer", ["Would Tue Dec 1 at 2 PM your time work?", "Would Tue Dec 1 at 2 PM in Boston work?",
                                   "Would Tue Dec 1 at 2 PM or Wed Dec 2 at 10 AM your time work?"])
@pytest.mark.parametrize("reply, starts", [
    ("Could we do Wed Dec 2 at 3 PM instead?", ["2026-12-02T15:00:00-07:00"]),
    ("Tuesday doesn't work, sorry. Wed Dec 2 at 3 PM?", ["2026-12-02T15:00:00-07:00"]),
    ("Tue Dec 1 at 2 PM is hard, can we do 4 PM?", ["2026-12-01T16:00:00-07:00"]), ("Tue Dec 1 at 2 PM?", []), ("Tue Dec 1 at 2 PM is a maybe.", []),
    ("Tue Dec 1 at 2 PM does not work.", [])])
def test_an_answer_that_is_no_yes_to_an_offer_on_their_clock_opens_a_thread(monkeypatch, offer, reply, starts):
    for record in (None, ("proposes-times", TUE)):
        found = _detect(monkeypatch, reply, offer, record=record)
        assert [f["offered_times"] for f in found] == [starts]
        assert found[0]["kind"] == "proposes-times" and found[0]["acceptance"]["event"] is None
        assert found[0]["handoff"].startswith("You named your times on their clock")


@pytest.mark.parametrize("reply", [
    "Tuesday works great. Looking forward to your talk on Thursday at 3 PM.", "Tuesday works. Can you send me the slides by Friday at 5 PM?",
    "That works, thanks! Thursday at 3 PM works for the lab tour too.", "Tuesday after 2 PM works.",
    "That works, thanks! Looking forward to your seminar on Thursday at 3 PM.", "Tuesday at 2:15 works! Is the building open at 2 PM?"])
def test_another_time_in_the_message_leaves_a_right_record_alone(monkeypatch, reply):
    found = _detect(monkeypatch, reply, "Hi Morgan, would Tue Dec 1 at 2:15 pm MT work? Kit", record=("confirmation", TUE))
    assert found[0]["kind"] == "confirmation" and found[0]["acceptance"]["event"]["start"] == TUE


def test_a_limit_around_the_offered_time_opens_a_thread_with_no_record(monkeypatch):
    found = _detect(monkeypatch, "Tuesday after 2 PM works.", "Hi Morgan, would Tue Dec 1 at 2:15 pm MT work? Kit")
    assert found[0]["acceptance"]["event"] is None and found[0]["offered_times"] == [TUE]
    # a condition or one way to meet beside the limit is a doubt that no record settles
    for reply in ("Tuesday after 2 PM works if we can use Zoom.", "Tuesday after 2 PM works, only on Zoom.", "Tuesday after 2 works, only on Zoom."):
        found = _detect(monkeypatch, reply, "Hi Morgan, would Tue Dec 1 at 2:15 pm MT work? Kit", record=("confirmation", TUE))
        assert found[0]["acceptance"]["event"] is None, reply
    # nor one for a time outside the limit, or one that another sentence doubts
    for reply in ("Tuesday after 4 works.", "Tuesday after 2 works. Tuesday works if we can use Zoom.", "2:15 PM might work."):
        found = _detect(monkeypatch, reply, "Hi Morgan, would Tue Dec 1 at 2:15 pm MT work? Kit", record=("confirmation", TUE))
        assert found[0]["acceptance"]["event"] is None, reply
    # and a record of their own proposal is no yes to the offered time
    found = _detect(monkeypatch, "Tuesday after 2 PM works.", "Hi Morgan, would Tue Dec 1 at 2:15 pm MT work? Kit", record=("proposes-times", TUE))
    assert found[0]["kind"] == "proposes-times" and found[0]["acceptance"]["event"] is None


@pytest.mark.parametrize("reply, card", [
    ("4 PM works.", None), ("2:15 PM works, but 4 PM is better.", None), ("Let me know if I can stop by Tuesday at 4 PM.", None),
    ("Tuesday at 4 PM works. That works for me.", None), ("4 works better for me.", None),
    ("Tuesday works great. 2:15 PM is impossible.", None), ("Tuesday works great. 2:15 PM it is.", TUE), ("Tuesday works. I will call you at 2:15 PM.", TUE), ("Tuesday works. Can I swing by at 4 PM?", None), ("Tuesday works! I can come at 4 PM.", None),
    ("Tuesday works. Can I stop by at 4 PM?", None), ("Works for me (3:15 PM Central).", TUE), ("Let me know if I can stop by Thursday at 4 PM.", None),
    ("Tuesday at 2:15pm works.", TUE), ("Yes, 2:15pm works.", TUE), ("Tuesday works. How about 3?", None),
    # no yes to the one time: the record's yes stages nothing
    ("2:15 PM is impossible for me.", None), ("2:15 PM is impossible, sorry.", None), ("2:15 is a bit late for me.", None),
    ("How about 4?", None), ("I can make 4.", None), ("Neither works, sorry.", None), ("Wednesday works better for me.", None),
    ("Let's do Wednesday.", None), ("Tue Dec 1 until 2:30 PM works.", None), ("Tue Dec 1 before 2:30 PM works.", None),
    ("I can only do Tue Dec 1 after 2 PM.", None), ("Tue Dec 1 after 2 PM is out for me.", None),
    ("Can we do Wednesday instead?", None), ("I can do Wednesday.", None), ("Wednesday doesn't work for me, so keep our time.", TUE),
    ("That works! See you then. I'm away Wednesday.", TUE),
    ("Works for me, I'll send the draft on Monday.", TUE), ("Neither of us needs parking, see you then.", TUE),
    ("2:15 works, I have a call at 4 PM", TUE), ("Works for me. My number is 303 555 0100", TUE), ("That works, thanks!", TUE)])
def test_a_record_stages_no_card_beside_another_hour_in_the_answer(monkeypatch, reply, card):
    [found] = _detect(monkeypatch, reply, "Hi Morgan, would Tue Dec 1 at 2:15 pm MT work? Kit", record=("confirmation", TUE))
    assert (found["acceptance"]["event"] or {}).get("start") == card and bool(found.get("handoff")) is (card is None)


@pytest.mark.parametrize("offer", ["Tue Dec 1 at 2:15 pm", "Tue Dec 1, 2-4 pm"])
@pytest.mark.parametrize("reply", ["I can't do Tuesday after 1.", "I can't do Tuesday after 1 PM.", "I am not free until 3 on Tuesday.",
                                   "I am not free until 3 PM on Tuesday.", "Tuesday 2 or later does not work.", "Tuesday 2 PM or later does not work."])
def test_a_limit_they_refuse_is_no_yes_with_a_record_either(monkeypatch, offer, reply):
    assert _detect(monkeypatch, reply, f"Hi Morgan, would {offer} MT work? Kit", record=("confirmation", TUE)) == []


@pytest.mark.parametrize("reply", ["Tuesday after 1 works.", "Tuesday after 2 works.", "Tuesday before 4 works."])
def test_a_limit_inside_an_offered_window_opens_a_thread_and_no_card(monkeypatch, reply):
    for record in (None, ("confirmation", TUE)):
        found = _detect(monkeypatch, reply, "Hi Morgan, would Tue Dec 1, 2-4 pm MT work? Kit", record=record)
        assert found[0]["acceptance"]["event"] is None and found[0]["offered_times"] == ["2026-12-01T14:00:00-07:00"]


@pytest.mark.parametrize("offer, at, why", [
    ("would Tue Dec 1 at 2:15 pm MT work?", TUE, None),
    ("would Tue Dec 1 at 2:15 pm or Wed Dec 2 at 10:15 am MT work?", TUE, "They named a time you offered, but not with a plain yes."),
    ("would Tue Dec 1 at 2:15 pm MT work?", "2026-12-01T15:30:00-07:00",  # the record gives another time
     "They named a time you offered, but not with a plain yes.")])
def test_a_record_settles_a_limit_only_for_the_one_time_offered(monkeypatch, offer, at, why):
    found = _detect(monkeypatch, "Tuesday after 2 PM works.", f"Hi Morgan, {offer} Kit", record=("confirmation", at))
    assert found[0].get("handoff") == why and bool(found[0]["acceptance"]["event"]) is (why is None)


@pytest.mark.parametrize("record", [None, ("confirmation", TUE)])
@pytest.mark.parametrize("reply", ["Tuesday at 4 PM works, only on Zoom.", "Tuesday at 4 PM works. Only on Zoom.",
                                   "Tuesday at 4 PM works if we can use Zoom."])
def test_another_hour_for_one_way_to_meet_opens_a_thread(monkeypatch, reply, record):
    found = _detect(monkeypatch, reply, "Hi Morgan, would Tue Dec 1 at 2:15 pm MT work? Kit", record=record)
    assert found and not found[0]["acceptance"]["event"]


@pytest.mark.parametrize("reply", ["Tuesday after 2 PM works. Wednesday works too.", "Tuesday works. Wednesday after 10 AM works too.",
                                   "Tuesday works, only on Zoom. Wednesday works too."])
def test_a_yes_to_both_with_a_limit_on_one_gets_no_card(monkeypatch, reply):
    found = _detect(monkeypatch, reply, "Hi Morgan, would Tue Dec 1 at 2:15 pm or Wed Dec 2 at 10:15 am MT work? Kit")
    assert found and not found[0]["acceptance"]["event"]


@pytest.mark.parametrize("reply", ["Tuesday works, but could we do 3 PM?", "Tuesday after 3 PM works.", "Yes, 3 PM on Tuesday",
                                   "Tuesday at 3 works.", "Tuesday and Wednesday after 3 PM work"])
def test_a_yes_to_another_hour_keeps_the_times_of_the_record(monkeypatch, reply):
    three = "2026-12-01T15:00:00-07:00"
    found = _detect(monkeypatch, reply, record=("proposes-times", three))
    assert found[0]["kind"] == "proposes-times" and found[0]["offered_times"] == [three]
    if "but" not in reply:  # the text and a record of a yes to the offered hour differ: a thread, with neither
        found = _detect(monkeypatch, reply, record=("confirmation", TUE))
        assert found[0]["acceptance"]["event"] is None and found[0]["offered_times"] == []


# ── an invite that exists or waits ────────────────────────────────────

def _item(start=TUE, mid="m-pick", conv="conv-1", received="2026-11-03T17:00:00Z", to=THEM):
    ev = {"subject": "Seminar visit", "start": start, "end": "2026-12-01T14:45:00-07:00", "attendees": to,
          "online": True, "timezone": "America/Denver", "conversation_id": conv, "source": sa.SOURCE}
    return {"message_id": mid, "conversation_id": conv, "received": received, "from": THEM,
            "from_name": "Morgan Vasquez", "subject": "Re: Seminar visit", "kind": "confirmation",
            "acceptance": {"event": ev, "why": "", "notes": [], "when": "Tue Dec 1, 2:15-2:45 PM MT", "minutes": 30}}


def _calendar(events):
    """A read of the calendars that gives `events` (calendar_people.event)."""
    def read(start, end):
        read.reads += 1
        return list(events)
    read.reads = 0
    return read


def test_quiet_existing_drops_an_invite_that_waits_or_is_on_the_calendar(store):
    waiting = [{"action": "event_create", "start": TUE, "attendees": THEM}]
    assert sa.quiet_existing([_item()], staged=waiting, offers={}, read=_calendar([]), now=AT) == []
    log = sa._store_read()
    assert [(r["status"], r["why"]) for r in log] == [("exists", "An invite for that time waits for your Create already.")]
    again = _calendar([])
    assert sa.quiet_existing([_item()], staged=[], offers={}, read=again, now=AT) == [] and again.reads == 0, \
        "logged once: a later run drops it with no calendar read"
    # the meeting on the calendar, shown free, with the invitee on it
    free = _calendar([_event(showAs="free")])
    assert sa.quiet_existing([_item(mid="m-2", conv="conv-2")], staged=[], offers={}, read=free, now=AT) == []
    # an EA hold is the slot kept for the meeting, never the meeting
    hold = _calendar([_event(subject=f"Hold: offered to {THEM}", who=(), categories=["EA Hold"])])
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

WINDOW = "Tue Dec 1, 2026, 1:00-4:00 PM MT"
WINDOW_OFFER = f"Hi Morgan, a 30-minute call? I have {WINDOW} or Wed Dec 2, 2026, 9:00-11:00 AM MT. Kit"
TOOK = f"Hi Kit, {WINDOW} works for me."
NEXT_DAY = "2026-11-04T10:00:00Z"   # when the meeting was made: after the reply


def _window_item(reply=TOOK, mid="m-pick", conv="conv-1", to=(THEM,)):
    """One reply as the detector plans it (its preview is 255 characters)."""
    offer = st.offers_from_sent([_sent(WINDOW_OFFER, to=to)], tz=TZ)["conv-1"]
    text = st.new_text(reply[:255])
    kind, picks, _others = st.classify_reply(text, offer["times"], today=AT.date(), tz=TZ, at=AT)
    assert kind == "accepted"
    plan = sa.build_event(picks[0], offer=offer, conversation_id=conv, ctx=CTX, now=AT,
                          reply={"from": THEM, "from_name": "Morgan Vasquez", "subject": "Re: Seminar visit",
                                 "text": text})
    return dict(_item(mid=mid, conv=conv), acceptance=plan, received="2026-11-03T17:00:00Z", words=reply)


def _event(start="14:15", end="14:45", *, who=(THEM,), said="accepted", created=NEXT_DAY, **kw):
    """An Outlook event as the calendar gives it, read as calendar_people
    reads it. `who` is on it besides the owner."""
    def at(clock):
        t = datetime.fromisoformat(f"2026-12-01T{clock}:00-07:00").astimezone(timezone.utc)
        return {"dateTime": t.strftime("%Y-%m-%dT%H:%M:%S.0000000"), "timeZone": "UTC"}
    return cp.from_graph({
        "id": "e1", "subject": "Catch-up", "start": at(start), "end": at(end), "type": "singleInstance",
        "isOrganizer": True, "organizer": {"emailAddress": {"address": ME}}, "createdDateTime": created,
        "responseStatus": {"response": "organizer"},
        "attendees": [{"emailAddress": {"address": x}, "status": {"response": said}} for x in who], **kw}, {ME})


def _quiet(item, events=(), staged=(), offers=None):
    """quiet_existing over a calendar that, like the real one, returns only
    what overlaps the span it is asked for. (the items left, how many reads)"""
    reads = []

    def read(a, b):
        reads.append((a, b))
        return [e for e in events if datetime.fromisoformat(e["start"].replace("Z", "+00:00")) < b
                and datetime.fromisoformat(e["end"].replace("Z", "+00:00")) > a]
    left = sa.quiet_existing([item], staged=list(staged), offers=offers or {}, read=read, now=AT,
                             whole=lambda mid: st.new_text(item["words"]))
    return left, len(reads)


def test_a_window_whose_meeting_is_booked_opens_no_thread(store):
    item = _window_item()
    assert item["acceptance"]["event"] is None and "The start is open." in item["acceptance"]["why"]
    left, reads = _quiet(item, [_event()])
    assert left == [] and reads == 1
    log = sa._store_read()
    assert [r["status"] for r in log] == ["exists"] and log[0]["why"].startswith("It is on your calendar already")
    again, reads = _quiet(_window_item(), [])
    assert again == [] and reads == 0, "logged once: a later run reads no calendar"


@pytest.mark.parametrize("event", [
    _event(created=""),                              # a calendar that does not say when
    _event(end="14:40"),                             # a calendar's own short meeting
    _event(who=(THEM, OTHER)),                       # the offer went to both
])
def test_the_meeting_in_the_window_is_known_by_its_people_and_length(store, event):
    assert _quiet(_window_item(to=(THEM, OTHER)), [event])[0] == []


@pytest.mark.parametrize("reply", [
    "Tuesday works for me.",
    "Tuesday, any time from 1 to 4 works.",
    "Dear Dr. Calloway,\n\nThank you so much! Tuesday, December 1st from 1:00 to 4:00 pm works great for me. "
    "Looking forward to it.\n\nBest regards,\nMorgan Vasquez",
    f"Hi Kit,\n\n{WINDOW} works, thanks!\n\nMorgan\n\nGet Outlook for iOS",
    f"{WINDOW} works.\n\nOn Mon, Nov 2, 2026 at 8:00 PM Kit Calloway wrote:\n> Could you send the draft budget?",
])
def test_a_reply_that_is_only_the_yes_opens_no_thread(store, reply):
    assert _quiet(_window_item(reply), [_event()])[0] == []


NO_START = "They named no start time, so the invite is at the start of the window: Tue Dec 1, 1:00-4:00 PM MT."


def _staged(item):
    """The item after both steps, with nothing booked."""
    left, _reads = _quiet(item, [])
    return sa.stage(left, runner=_engine(), set_last_action=lambda *a: None, now=AT, staged=[], offers={},
                    read=_calendar([]))


def test_a_plain_yes_to_the_day_gets_the_card_and_a_note_that_no_start_was_named(store):
    out = _staged(_window_item("Tuesday works for me."))
    assert out[0]["staged_event"]["start"] == "2026-12-01T13:00:00-07:00"
    assert out[0]["staged_event"]["end"] == "2026-12-01T13:30:00-07:00"
    assert out[0]["stage_notes"] == [NO_START] and len(NO_START) <= 160, "the thread line shows 160 characters"


@pytest.mark.parametrize("reply", ["Tuesday works, preferably after 3", "Tuesday works, preferably after 3 pm",
                                   "Tuesday afternoon works",
                                   "Tuesday works. Should I bring the draft budget?"])
def test_a_day_with_more_than_the_yes_leaves_the_start_open(store, reply):
    item = _window_item(reply)
    assert item["acceptance"]["event"] is None
    out = _staged(item)
    assert "staged_event" not in out[0] and out[0]["window"] == "Tue Dec 1, 1:00-4:00 PM MT"
    assert out[0]["handoff"].endswith("The start is open.")


@pytest.mark.parametrize("reply, start", [("Tuesday at 1:00 PM works.", "13:00"), ("Tuesday at 2:30 PM works.", "14:30")])
def test_a_day_and_a_full_clock_in_a_window_weeks_ahead_name_the_start(store, reply, start):
    out = _staged(_window_item(reply))
    assert out[0]["staged_event"]["start"] == f"2026-12-01T{start}:00-07:00"
    assert NO_START not in (out[0].get("stage_notes") or [])


@pytest.mark.parametrize("reply", ["Tuesday after 2:30 PM works.", "Tuesday works after 2:30."])
def test_a_limit_inside_a_slot_as_long_as_the_meeting_stages_nothing(reply):
    times = _offered("I have Tue Dec 1, 2:00-3:00 PM MT or Wed Dec 2, 10:00-11:00 AM MT. Kit")
    kind, picks, _ = st.classify_reply(reply, times, today=date(2026, 11, 3), tz=TZ, at=AT)
    offer = {"from": ME, "to": [THEM], "text": "", "subject": "Seminar visit"}
    plan = sa.build_event(picks[0], offer=offer, reply={"from": THEM, "text": reply}, ctx=CTX, now=AT)
    assert kind == "accepted" and plan["event"] is None and plan["why"].startswith("They limited the start")


SIGNED = "Tuesday works.\n\nMorgan Vasquez\nProfessor of Geology\nUniversity of Example\n+1 303 555 0100"


@pytest.mark.parametrize("reply", [
    SIGNED,
    "Hi Kit, Thanks for the options. Tuesday works for me. Best, Morgan",
    "Good morning Kit,\n\nTuesday is great, thank you!\n\nBest regards,\nMorgan Vasquez\nhttps://example.org/m?p=1",
    "Tuesday would work.", "Tuesday would be great.", "Tuesday works best for me.",
    "Tuesday works well. Happy to meet then.", "Let's go with Tuesday, that works.",
    "Tuesday works, see you then", "Tuesday works for me. Looking forward to our call.",
    "The 1:00 PM window works.",                                             # a clock that names the window
])
def test_a_polite_or_signed_yes_to_the_day_keeps_the_card(store, reply):
    out = _staged(_window_item(reply))
    assert out[0]["staged_event"]["start"] == "2026-12-01T13:00:00-07:00" and out[0]["stage_notes"] == [NO_START]


@pytest.mark.parametrize("text,plain", [
    ("Tuesday looks good", True), ("Happy to meet on Tuesday.", True), ("Tuesday it is, see you then", True),
    ("Tuesday the 1st works, thanks. M", True), ("Tuesday works.\nThanks,\nMorgan", True),
    ("Tuesday works at the end of the window", False), ("Tuesday works once my class is over", False),
    ("Tuesday works, not too early", False), ("Tuesday works. Please add my student.", False),
    ("Tuesday works.\n\nBest,\nMorgan\n\nPS after 3 is best", False),
    ("Tuesday works.\n\nMorgan\n2:30 is best", False), ("Tuesday works. Morgan has class first.", False),
    ("Tuesday works.\n\nMorgan Vasquez\nI teach 1-2 that day.", False),
])
def test_a_yes_is_plain_when_no_word_of_it_says_more(text, plain):
    probe = _window_item()["acceptance"]["probe"]
    assert sa.plain_yes(text, probe, ["Morgan", "Vasquez"]) is plain


def test_a_signed_yes_with_the_meeting_booked_gets_the_thread_and_is_not_dropped(store):
    """What drops an answer stays the strict reading; the wider one offers
    no second invite beside a meeting in the window."""
    [left], _reads = _quiet(_window_item(SIGNED), [_event()])
    assert left["acceptance"]["event"] is None and left["acceptance"]["why"].endswith("The start is open.")
    assert sa._store_read() == []


@pytest.mark.parametrize("reply", ["Tuesday at 1:00 works", "Tue Dec 1, 1 PM works"])
def test_a_named_start_in_the_window_is_staged_there_with_no_note(store, reply):
    item = _window_item(reply)
    assert "probe" not in item["acceptance"]
    out = _staged(item)
    assert out[0]["stage_when"] == "Tue Dec 1, 1:00-1:30 PM MT" and out[0]["stage_notes"] == []


def test_a_day_only_yes_that_goes_on_past_the_preview_leaves_the_start_open(store):
    """The plan was made from the preview; the whole message says more."""
    item = dict(_window_item("Tuesday works for me."), words="Tuesday works for me.\n\nPreferably after 3.")
    out = _staged(item)
    assert "staged_event" not in out[0] and out[0]["handoff"].endswith("The start is open.")
    unread = _staged(dict(_window_item("Tuesday works for me.", mid="m-2", conv="conv-2"), words=""))
    assert unread[0]["stage_notes"] == [NO_START], "a message that cannot be read whole keeps the plan"


def test_a_day_only_yes_that_is_no_plain_yes_keeps_its_own_reason(store):
    item = _window_item("Tuesday works. I will send a Zoom link.")
    assert item["acceptance"]["why"] == "Their reply says they send the invite."


def test_a_kept_answer_with_an_open_start_opens_no_thread_and_its_row_says_why(store):
    item = dict(_window_item("Tuesday afternoon works"), kept=True, row_id="sched-m-pick")
    notes = []
    assert sa.stage([item], runner=_engine(), set_last_action=lambda *a: notes.append(a), now=AT, staged=[],
                    offers={}, read=_calendar([])) == []
    assert notes[0][0] == "sched-m-pick" and notes[0][1].endswith("The start is open.")


def _by_record(monkeypatch, reply, at="2026-12-01T13:00"):
    """The plan of a reply whose record names the time, one window offered."""
    from preprocessor import preprocess as pp
    monkeypatch.setattr(sa, "context", lambda *a, **k: CTX)
    monkeypatch.setattr(sa, "_now", lambda: AT)
    gate = _Gate(fields={"m-pick": {"state": "scheduling", "scheduling": "confirmation", "offered_times": [at]}})
    [found] = pp.detect_scheduling_requests([_inbound(reply)], [], gate=gate,
                                            sent_full=[_sent(f"Hi Morgan, a 30-minute call? I have {WINDOW}. Kit")])
    return found["acceptance"]


@pytest.mark.parametrize("reply", [
    "Tuesday at 1 PM works", "Tuesday at 1:00 PM works", "Yes, Tuesday at 1:00 PM please.",
    "Works for me. Tuesday at 1 PM.", "Tuesday at 1:00 PM.", "See you Tuesday at 1:00 PM.", "1 PM on Tuesday works",
    "Tuesday, 1:00 PM to 1:30 PM works",
])
def test_a_start_in_their_own_words_counts_when_the_record_gives_the_time(monkeypatch, reply):
    plan = _by_record(monkeypatch, reply)
    assert plan["when"] == "Tue Dec 1, 1:00-1:30 PM MT" and plan["event"] and plan["notes"] == []


@pytest.mark.parametrize("reply", [
    "Tuesday works, not at 1 PM though", f"{WINDOW} might work, I need to check with my team.",
    f"{WINDOW} should work, will confirm tomorrow.", "Tuesday at 1 PM works if we can use Zoom.",
    "1 PM works if we can use Zoom.", "Tue Dec 1 at 1 PM my time works.", "Does Tue Dec 1 at 1 PM work?"])
@pytest.mark.parametrize("record", [True, False])
def test_a_doubted_time_goes_to_a_thread_and_stages_nothing(monkeypatch, reply, record):
    """With one time offered, the record alone could name it: the doubt in
    their words wins, and with no record the answer still opens a thread."""
    from preprocessor import preprocess as pp
    monkeypatch.setattr(sa, "context", lambda *a, **k: CTX)
    monkeypatch.setattr(sa, "_now", lambda: AT)
    fields = {"state": "scheduling", "scheduling": "confirmation", "offered_times": ["2026-12-01T13:00"]}
    [found] = pp.detect_scheduling_requests([_inbound(reply)], [], gate=_Gate(fields={"m-pick": fields}) if record else None,
                                            sent_full=[_sent(f"Hi Morgan, a 30-minute call? I have {WINDOW}. Kit")])
    assert found["kind"] == "proposes-times" and found["acceptance"]["event"] is None
    assert found["handoff"] == found["acceptance"]["why"] == "They named a time you offered, but not with a plain yes."


@pytest.mark.parametrize("reply, kind", [(f"{WINDOW} probably works.", "unsure"),
                                         (f"{WINDOW} works. So does Wednesday.", "several")])
def test_a_maybe_or_a_second_day_is_no_yes_to_the_window(reply, kind):
    offer = st.offers_from_sent([_sent(WINDOW_OFFER)], tz=TZ)["conv-1"]
    assert st.classify_reply(reply, offer["times"], today=AT.date(), tz=TZ, at=AT)[0] == kind


@pytest.mark.parametrize("reply", ["1 PM does not work for me.", "Tuesday does not work.", "I'm away Tuesday."])
def test_a_record_does_not_turn_their_no_into_a_yes(monkeypatch, reply):
    """One time offered, and a record that calls the answer a confirmation:
    their own words say no to that day or clock."""
    from preprocessor import preprocess as pp
    monkeypatch.setattr(sa, "context", lambda *a, **k: CTX)
    monkeypatch.setattr(sa, "_now", lambda: AT)
    gate = _Gate(fields={"m-pick": {"state": "scheduling", "scheduling": "confirmation",
                                    "offered_times": ["2026-12-01T13:00"]}})
    assert not [r for r in pp.detect_scheduling_requests([_inbound(reply)], [], gate=gate, sent_full=[
        _sent("Hi Morgan, would Tue Dec 1 at 1 PM MT work? Kit")]) if (r.get("acceptance") or {}).get("event")]


def test_the_records_later_time_is_a_named_start(monkeypatch):
    plan = _by_record(monkeypatch, "Half past two is best.", at="2026-12-01T14:30")
    assert plan["when"] == "Tue Dec 1, 2:30-3:00 PM MT" and plan["notes"] == []


@pytest.mark.parametrize("reply", ["Tuesday after 1 PM works", "Tuesday from 1:00 PM works", "Tuesday, 1 PM or later"])
def test_a_clock_that_limits_the_start_names_none(monkeypatch, reply):
    plan = _by_record(monkeypatch, reply)
    assert plan["event"] is None and plan["why"].endswith("The start is open.")


@pytest.mark.parametrize("reply", [
    "I can't make 2:15 after all. {w} works otherwise.",
    "Something came up at 2:15. {w} still works, just later than that.",
    "{w} works, preferably after 3.",
    "{w} works, but I need an hour.",
    "{w} works. Please add my student to the invite.",
    "{w} works for me. Please send me the agenda and the draft budget first.",
    "{w} works. I will send a Zoom link.",
    "{w} works. Should I bring the draft budget?",
    "{w} works. " + "It was good to see the group at the workshop last week. " * 5 + "Can we meet in your office?",
])
def test_a_window_reply_that_says_more_than_yes_keeps_the_thread(store, reply):
    item = _window_item(reply.format(w=WINDOW))
    assert _quiet(item, [_event()]) == ([item], 0), "the calendar is not even asked"


@pytest.mark.parametrize("text", ["1:00-3:00 PM works.", "Any time from 2 to 4 works.", "Wednesday, 1:00-4:00 PM works.",
                                  "Tuesday, December 8, 1:00-4:00 PM works.", "Tuesday, 1:00-4:00 PM ET works.",
                                  "Tuesday at 1:00 works.", "Tuesday or Wednesday works.",
                                  "Thanks, Morgan", ""])
def test_a_yes_to_another_time_is_no_yes_to_the_window(text):
    assert not sa.only_yes(text, _window_item()["acceptance"]["probe"], ["Morgan"])


def test_a_reply_that_cannot_be_read_whole_keeps_the_thread(store):
    item = dict(_window_item(), words="")
    assert _quiet(item, [_event()]) == ([item], 0)


@pytest.mark.parametrize("events", [
    [_event(subject="Morgan and Sam: budget", who=(OTHER,))],                # their first name in a title
    [_event(subject="Seminar visit", who=())],                               # the thread's subject, no one on it
    [_event(start="12:30", end="13:05")],                                    # not inside the window
    [_event(type="occurrence")],                                             # a standing meeting they share
    [_event(type="exception")],                                              # one moved time of it
    [_event(created="2026-11-03T16:00:00Z")],                                # made after the offer, before the reply
    [_event(isCancelled=True)],
    [_event(said="declined")],                                               # they declined it
    [_event(responseStatus={"response": "declined"})],                       # he declined it
    [_event(who=(THEM, OTHER))],                                             # the offer went to one of the two
    [_event(subject="Workshop", start="13:00", end="16:00")],                # much longer than the meeting
    [_event(categories=["EA Hold"])],
    [],                                                                      # nothing there, or no calendar answers
])
def test_another_meeting_in_the_window_keeps_the_thread(store, events):
    item = _window_item()
    left, _reads = _quiet(item, events)
    assert left == [item] and sa._store_read() == []


def test_someone_the_offer_did_not_go_to_makes_it_another_meeting(store):
    item = _window_item(to=(THEM, OTHER))
    assert _quiet(item, [_event(who=(THEM, "lee.park7@example.org"))])[0] == [item]


# ── every calendar the owner has ─────────────────────────────────────

GOOGLE = "kit.calloway@example.net"


def _google(who=(THEM,), said="accepted", start="14:15", end="14:45", **kw):
    """One event as the Google Calendar API gives it."""
    return {"id": "g1", "summary": "Catch-up", "status": "confirmed", "created": NEXT_DAY,
            "start": {"dateTime": f"2026-12-01T{start}:00-07:00"}, "end": {"dateTime": f"2026-12-01T{end}:00-07:00"},
            "organizer": {"email": GOOGLE, "self": True},
            "attendees": [{"email": GOOGLE, "self": True, "responseStatus": "accepted"},
                          *({"email": x, "responseStatus": said} for x in who)], **kw}


def _calendars(monkeypatch, google=None, outlook=None, main="kit.main@example.net"):
    """The owner's own calendars, live but for the services behind them: a
    Google account whose events are `google` (an exception: it cannot be
    read; None: no account; an Event: no answer until it is set), and
    Outlook with `outlook`, of which only the fields asked for come back
    (None: the install has Google calendars alone, `main` the one named for
    his calendar). Returns the calls made."""
    calls = []

    def run(kw):
        calls.append(("google", kw["timeMin"], kw["timeMax"]))
        if isinstance(google, Exception):
            raise google
        if isinstance(google, threading.Event):
            google.wait(20)
            return {"items": []}
        return {"items": google}

    def graph_get_all(path, params, **kw):
        calls.append((path, params["startDateTime"], params["endDateTime"]))
        if isinstance(outlook, Exception):
            raise outlook
        return [{k: v for k, v in e.items() if k in params["$select"].split(",")} for e in outlook]
    svc = types.SimpleNamespace(events=lambda: types.SimpleNamespace(
        list=lambda **kw: types.SimpleNamespace(execute=lambda: run(kw))))
    mods = {"accounts": types.SimpleNamespace(configured=lambda kind, **kw: "google" if outlook is None else "graph",
                                              account=lambda kind, **kw: main, AccountsUnreadable=RuntimeError),
            "graph_client": types.SimpleNamespace(graph_get_all=graph_get_all),
            "institution": types.SimpleNamespace(owner_addresses=lambda: {ME}),
            "google_calendar_client": types.SimpleNamespace(
                _get_google_accounts=lambda: [] if google is None else [{"email": GOOGLE}],
                _build_service=lambda a: svc)}
    monkeypatch.setattr(cp, "_mod", lambda name: mods[name])
    monkeypatch.setattr(cp, "SOURCE", cp.LiveCalendars())
    return calls


def _left(item):
    return sa.quiet_existing([item], staged=[], offers={}, now=AT, whole=lambda mid: st.new_text(item.get("words", "")))


def test_a_meeting_booked_in_google_calendar_stages_nothing(store, monkeypatch):
    calls = _calendars(monkeypatch, [_google()])
    assert _left(_item()) == []
    assert calls == [("google", "2026-12-01T21:15:00+00:00", "2026-12-01T21:45:00+00:00")], "one read, of that time"


def test_a_meeting_booked_in_the_window_in_google_calendar_opens_no_thread(store, monkeypatch):
    calls = _calendars(monkeypatch, [_google()])
    assert _left(_window_item()) == [] and len(calls) == 1


@pytest.mark.parametrize("events", [
    [_google(status="cancelled")],
    [_google(said="declined")],
    [dict(_google(), attendees=[{"email": GOOGLE, "self": True, "responseStatus": "declined"}, {"email": THEM}])],
    [_google(who=(OTHER,))],
    [_google(who=(), summary="Seminar visit with Morgan")],                  # a title, on what may be a family's calendar
    [_google(start="14:15", end="14:45", summary="[auto] Seminar visit")],   # the EA's own copy
    [],
    RuntimeError("the sign-in ended"),
])
@pytest.mark.parametrize("make", [lambda: _item(), lambda: _window_item()], ids=["time", "window"])
def test_google_calendar_with_no_proof_keeps_the_item(store, monkeypatch, make, events):
    _calendars(monkeypatch, events)
    item = make()
    assert _left(item) == [item] and sa._store_read() == []


@pytest.mark.parametrize("event", [_google(recurringEventId="g0"), _google(created="2026-11-03T16:00:00Z")])
def test_a_standing_or_older_google_event_is_not_the_window_they_took(store, monkeypatch, event):
    _calendars(monkeypatch, [event])
    item = _window_item()
    assert _left(item) == [item]


def test_one_calendar_that_cannot_be_read_leaves_the_others(store, monkeypatch, caplog):
    _calendars(monkeypatch, [_google()], outlook=RuntimeError("no answer"))
    assert _left(_item()) == [], "found on the Google calendar"
    assert "the Outlook calendar was not read" in caplog.text and GOOGLE not in caplog.text


def test_a_title_counts_on_the_google_calendar_that_is_his_main_one(store, monkeypatch):
    named = _google(who=(), summary="Seminar visit with Morgan")
    _calendars(monkeypatch, [named], main=GOOGLE)
    item = _window_item()
    assert _left(item) == [item], "no proof for a window, on any calendar"
    assert _left(_item()) == []
    _calendars(monkeypatch, [named], outlook=[], main=GOOGLE)
    other = _item(mid="m-2", conv="conv-2")
    assert _left(other) == [other], "beside Outlook it is not the main one"


def _outlook(**kw):
    """One event over the time they took, as Microsoft gives it."""
    return {"id": "e1", "subject": "Catch-up", "start": {"dateTime": "2026-12-01T21:15:00"},
            "end": {"dateTime": "2026-12-01T21:45:00"}, "type": "singleInstance", "createdDateTime": NEXT_DAY,
            "responseStatus": {"response": "accepted"}, "organizer": {"emailAddress": {"address": THEM}},
            "attendees": [{"emailAddress": {"address": THEM}, "status": {"response": "accepted"}}], **kw}


def test_the_read_of_outlook_asks_for_what_the_check_looks_at(store, monkeypatch):
    """His own answer to the event, and when it was made."""
    _calendars(monkeypatch, outlook=[_outlook()])
    assert _left(_window_item()) == []
    _calendars(monkeypatch, outlook=[_outlook(responseStatus={"response": "declined"})])
    declined = _item(mid="m-2", conv="conv-2")
    assert _left(declined) == [declined]
    _calendars(monkeypatch, outlook=[_outlook(createdDateTime="2026-11-03T16:00:00Z")])
    older = _window_item(mid="m-3", conv="conv-3")
    assert _left(older) == [older]


def test_an_outlook_install_makes_one_call_to_microsoft(store, monkeypatch):
    many = [{"id": f"e{i}", "subject": "Other", "start": {"dateTime": "2026-12-01T21:15:00"},
             "end": {"dateTime": "2026-12-01T21:45:00"},
             "attendees": [{"emailAddress": {"address": OTHER}}]} for i in range(6)]
    calls = _calendars(monkeypatch, outlook=many)
    item = _item()
    assert _left(item) == [item]
    assert [c[0] for c in calls] == ["/me/calendarView"]


def test_a_calendar_with_no_answer_costs_its_time_and_no_other_calendar(monkeypatch, caplog):
    done = threading.Event()
    _calendars(monkeypatch, done, outlook=[_outlook()])
    began = datetime.now()
    try:
        assert [e["title"] for e in cp.between(AT, AT, timeout=1)] == ["Catch-up"]
    finally:
        done.set()
    assert (datetime.now() - began).total_seconds() < 10
    assert "a Google calendar was not read for one time (no answer in 1s)" in caplog.text
    assert "Outlook" not in caplog.text and GOOGLE not in caplog.text


def test_the_row_of_a_meeting_booked_meanwhile_has_no_words_of_the_calendar(store, monkeypatch):
    notes = []
    assert sa.stage([dict(_item(), row_id="r-1")], runner=lambda argv: pytest.fail("nothing to check"), now=AT,
                    staged=[], offers={}, read=_calendar([_event(subject="Offsite with Lee")]),
                    set_last_action=lambda rid, text: notes.append(text)) == []
    assert notes[0].endswith("no invite staged: It is on your calendar already.") and "Offsite" not in notes[0]


CARD = {"action": "event_create", "start": TUE, "end": "2026-12-01T14:45:00-07:00", "attendees": THEM}


@pytest.mark.parametrize("card,left", [
    (CARD, 0),
    (dict(CARD, conversation_id="conv-1"), 0),
    (dict(CARD, conversation_id="conv-7"), 1),                               # another thread's invite
    (dict(CARD, start="2026-12-01T16:00:00-07:00", end="2026-12-01T16:30:00-07:00"), 1),
    (dict(CARD, end="2026-12-01T16:00:00-07:00"), 1),
    (dict(CARD, attendees=OTHER), 1),
    (dict(CARD, attendees=f"{THEM},{OTHER}"), 1),
])
def test_a_card_in_the_window_counts_when_it_is_this_meeting(store, card, left):
    assert len(_quiet(_window_item(), staged=[card])[0]) == left


def test_a_live_offer_in_the_window_opens_no_thread(store):
    offers = {"d-1": {"state": "offered", "event": dict(CARD, conversation_id="conv-1")}}
    assert _quiet(_window_item(), offers=offers)[0] == []
    other = {"d-1": {"state": "offered", "event": dict(CARD, conversation_id="conv-7")}}
    item = _window_item(mid="m-2", conv="conv-2")
    assert _quiet(item, offers=other)[0] == [item]


def test_an_invite_staged_before_does_not_silence_a_later_wider_answer(store):
    sa._store_append({"key": "k0", "message_id": "m-0", "conversation_id": "conv-1", "status": "staged",
                      "event": dict(CARD, conversation_id="conv-1")})
    item = _window_item()
    assert _quiet(item)[0] == [item]


@pytest.mark.parametrize("tail,kept", [("", False), ("Could we meet in your office instead?", True)])
def test_a_long_reply_is_read_whole_before_its_thread_is_dropped(store, monkeypatch, tail, kept):
    """The question comes after the preview's end; the event is booked."""
    from preprocessor import preprocess as pp
    monkeypatch.setattr(sa, "context", lambda *a, **k: CTX)
    monkeypatch.setattr(sa, "_now", lambda: AT)
    reply = f"{TOOK}\n\n" + "Thank you so much. Looking forward to it.\n" * 7 + tail
    assert "office" not in reply[:255]
    monkeypatch.setattr(pp, "sched_channel_configured", lambda *a: True)
    monkeypatch.setattr(pp.graph, "get_message_full", lambda mid: {"body": {"contentType": "text", "content": reply}})
    monkeypatch.setattr(sa, "waiting_invites", lambda: [CARD])
    monkeypatch.setattr(sa, "_live_offers", lambda: {})
    monkeypatch.setattr(pp, "lane_scheduling", lambda reqs, *a, **k: reqs)
    monkeypatch.setattr(pp, "register_new_scheduling_requests", lambda reqs: reqs)
    queued = []
    monkeypatch.setattr(pp, "write_proactive_queue", lambda reqs: queued.extend(reqs) or len(reqs))
    found = pp.detect_scheduling_requests([_inbound(reply[:255])], [], gate=None, sent_full=[_sent(WINDOW_OFFER)])
    assert found[0]["acceptance"]["probe"]["window"]
    pp.queue_scheduling(found, gate=None)
    assert [r["message_id"] for r in queued] == (["m-pick"] if kept else [])


def test_the_window_they_took_goes_to_the_thread(store):
    out = sa.stage([_window_item()], runner=_engine(), set_last_action=lambda *a: None, now=AT,
                   staged=[], offers={}, read=_calendar([]))
    assert out[0]["window"] == "Tue Dec 1, 1:00-4:00 PM MT" and "acceptance" not in out[0]
    assert out[0]["handoff"].startswith("They took the Tue Dec 1, 1:00-4:00 PM MT window")


@pytest.mark.parametrize("offers", [("Hi Morgan, would Tue Dec 1 at 2:15 pm MT work? Kit",), (OFFER,)])
@pytest.mark.parametrize("reply", [
    "How about Thu Dec 3 after 1 PM?", "Could we do Thu Dec 3 after 1 PM instead?", "I'm free Thu Dec 3 after 1 PM.",
    "I'm only free Tue Dec 1 after 3 PM.", "Could we make it Tue Dec 1 after 3 PM?", "Neither works, but I'm free Thu Dec 3 from 1 PM.",
    "Would Thursday, December 3 before 11 AM be possible?", "I could do Thu Dec 3 by 9 AM.", "Let's do Thu Dec 3 starting at 1 PM.",
    "I can't do Thu Dec 3 before 1 PM.", "I can't do Tue Dec 1 after 2 PM.", "Could we do Tue Dec 1 before 2:30 PM?"])
def test_another_day_or_hour_with_a_limit_opens_a_thread(monkeypatch, offers, reply):
    """No record read it: the limit alone says that they answered."""
    [found] = _detect(monkeypatch, reply, *offers)
    assert found["handoff"] == "They named a time you did not offer." and found["acceptance"]["event"] is None


@pytest.mark.parametrize("reply, card", [("Tuesday at 2:15pm works.", TUE), ("Tuesday works. How about 3?", None)])
def test_an_answer_that_no_record_read_opens_its_card_or_a_thread(monkeypatch, reply, card):
    [found] = _detect(monkeypatch, reply, "Hi Morgan, would Tue Dec 1 at 2:15 pm MT work? Kit")
    assert (found["acceptance"]["event"] or {}).get("start") == card
    assert card or found["handoff"] == "They named a time you did not offer."


@pytest.mark.parametrize("reply", [
    "Could we do Tue Dec 1 after 2 PM?", "I can only do Tue Dec 1 after 2 PM.", "Tue Dec 1 at 2:15 PM might work. Thu Dec 3 after 1 PM is better."])
def test_a_limit_with_the_offered_time_inside_opens_a_thread(monkeypatch, reply):
    [found] = _detect(monkeypatch, reply, OFFER)
    assert found["handoff"] == "They named a time you offered, but not with a plain yes." and found["acceptance"]["event"] is None
