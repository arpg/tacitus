"""A meeting request from outside the institution never takes the time of a
p0 or p1 meeting, nor of a meeting the owner set up, unless the owner said
so for that request; and a time offered before is checked against the
calendars as they are now, wherever a time is decided or re-used.

The sequence these tests replay, on made-up people and a pinned clock: the
owner offered an outside person two times; no answer came and no hold was
kept; an internal p1 meeting with someone else took the first time; the
outside person wrote again and took that first time. The solver
(propose-meeting, validate-draft), the acceptance stage (sched_acceptance)
and the draft gate (offer_check, in graph_actions create-reply) each keep
the taken time from him. The owner's own words let one request through. A
request from inside keeps today's rules, and a slot still held for him can
be offered again.

    python3 -m pytest tests/test_sched_priority.py -q
"""
from __future__ import annotations

import io
import json
import os
import re
import sys
import tempfile
import types
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "preprocessor"))

TZ = ZoneInfo("America/Denver")
OWNER = "kit.calloway@example.edu"
OUTSIDE = "pat.visitor@example.org"
INSIDE = "lee.student@example.edu"
COLLEAGUE = "sam.colleague@example.edu"
THU, FRI = date(2027, 1, 14), date(2027, 1, 15)
OFFERED_ON = date(2027, 1, 4)
NOW = datetime(2027, 1, 11, 9, 30, tzinfo=TZ)      # the Monday he writes again
THU_9 = "2027-01-14T09:00:00-07:00"
ALLOWS = "Pat can have my Thursday 9:00 with Lee, I will move Lee"

_EA = Path(tempfile.mkdtemp(prefix="ea-test-sched-priority-"))
(_EA / "config").mkdir()
(_EA / "config" / "user-profile.json").write_text(
    json.dumps({"name": "Kit Calloway", "email": OWNER, "timezone": "America/Denver"}))
(_EA / "config" / "scheduling-preferences.json").write_text(json.dumps({"timezone": "America/Denver"}))
os.environ["EA_DIR"] = str(_EA)

import offer_check  # noqa: E402
import offer_holds  # noqa: E402
import sched_acceptance as sa  # noqa: E402
import sched_thread_state as st  # noqa: E402
import scheduling_engine as se  # noqa: E402


# ── a made-up calendar ────────────────────────────────────────────────

def _at(d: date, hh: int, mm: int = 0) -> datetime:
    return datetime(d.year, d.month, d.day, hh, mm, tzinfo=TZ)


def _utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def meeting(subject, eid, start, minutes=30, attendees=(), organizer=True):
    """An Outlook event as calendarView returns it."""
    return {"subject": subject, "id": eid, "seriesMasterId": None,
            "start": {"dateTime": _utc(start), "timeZone": "UTC"},
            "end": {"dateTime": _utc(start + timedelta(minutes=minutes)), "timeZone": "UTC"},
            "attendees": [{"emailAddress": {"address": a}} for a in attendees],
            "isOrganizer": organizer, "showAs": "busy", "categories": []}


def managed(subject, eid, start, end, **extra):
    """An event on the EA-Managed calendar, merged as get_all_events does."""
    return {"subject": subject, "id": eid, "start": {"dateTime": start.isoformat()},
            "end": {"dateTime": end.isoformat()}, "source_calendar": "ea-managed",
            "source_type": "google", "ea_managed_hold": True, **extra}


def mirror(level, ev):
    """The reconciler's [auto] mirror of an Outlook event, at `level`."""
    s = datetime.fromisoformat(ev["start"]["dateTime"] + "+00:00").astimezone(TZ)
    e = datetime.fromisoformat(ev["end"]["dateTime"] + "+00:00").astimezone(TZ)
    return managed(f"{level} [auto] {ev['subject']}", f"mirror-{ev['id']}", s, e,
                   mirror_of=f"outlook/{ev['id']}")


def engine(argv):
    """scheduling_engine in this process, on the patched calendar."""
    args = se.build_parser().parse_args(argv)
    buf = io.StringIO()
    with redirect_stdout(buf):
        args.func(args)
    return 0, buf.getvalue(), ""


def _json(out: str) -> dict:
    return json.loads(out[out.index("{"):])


@pytest.fixture
def cal(monkeypatch, tmp_path):
    """Thursday and Friday, working hours 9 to 5, nothing else yet."""
    monkeypatch.setenv("EA_DIR", str(_EA))
    monkeypatch.setenv("EA_PRIVATE_DIR", str(tmp_path / "private"))
    monkeypatch.setattr(se, "USER_TZ", TZ)
    monkeypatch.setattr(se, "_user_email", lambda: OWNER)
    monkeypatch.setattr(se, "_load_prefs", lambda: {"timezone": "America/Denver"})
    monkeypatch.setattr(se, "_INTERNAL_DOMAINS_CACHE", ("@example.edu",), raising=False)
    monkeypatch.setattr(se, "calendar_fetch_errors", lambda: [])
    state = {"outlook": [], "ea": [managed("wh Working Hours", f"wh-{d}", _at(d, 9), _at(d, 17))
                                   for d in (THU, FRI)]}
    monkeypatch.setattr(se, "_fetch_all_events",
                        lambda days_ahead=14: (list(state["outlook"]), list(state["ea"])))
    monkeypatch.setattr(se, "_fetch_ea_managed_events", lambda first, last: list(state["ea"]))
    monkeypatch.setattr(se, "_get_internal_busy_slots",
                        lambda emails, *a, **k: {e: {"busy": set(), "tentative": set()} for e in emails})
    monkeypatch.setattr(offer_check, "_now", lambda tz: NOW)
    monkeypatch.setattr(offer_check, "run_engine", engine)
    return state


def propose(attendees, *, first=THU, last=FRI, owner_allows="", ignore=(), num=6):
    argv = ["propose-meeting", "--duration", "30", "--earliest-date", first.isoformat(),
            "--latest-date", last.isoformat(), "--num-options", str(num),
            "--attendees", json.dumps(attendees)]
    for eid in ignore:
        argv += ["--ignore-event", eid]
    if owner_allows:
        argv += ["--owner-allows", owner_allows]
    return _json(engine(argv)[1])


def validate(times, recipients="", owner_allows=""):
    argv = ["validate-draft", "--times", json.dumps(times), "--duration", "30"]
    if recipients:
        argv += ["--recipients", recipients]
    if owner_allows:
        argv += ["--owner-allows", owner_allows]
    return _json(engine(argv)[1])


def conflicts(v):
    return [i for i in v["issues"] if i["type"] == "conflict"]


def starts(out):
    return [o["start"] for o in out["options"]], [o["start"] for o in out["conditional_options"]]


THU_ONLY = [{"day": THU.isoformat(), "start": "09:00", "end": "09:30"}]
HIS_WINDOWS = THU_ONLY + [{"day": FRI.isoformat(), "start": "10:00", "end": "11:30"}]


def pat(windows=HIS_WINDOWS):
    return {"email": OUTSIDE, "name": "Pat Visitor", "type": "external", "availability": windows}


def sam(windows=THU_ONLY):
    return {"email": COLLEAGUE, "name": "Sam Colleague", "type": "internal", "availability": windows}


def lees_p1_meeting(cal, organizer=True, level="p1"):
    """The owner's internal 1:1 with someone else at Thursday 9:00, and its mirror."""
    ev = meeting("Lee / Kit", "ev-lee", _at(THU, 9), attendees=[INSIDE], organizer=organizer)
    cal["outlook"].append(ev)
    cal["ea"].append(mirror(level, ev))
    return ev


CONFIRM = ("Hi Pat,\n\nThursday, January 14 at 9:00 to 9:30 am MT works. "
           "The calendar invite is on its way.\n\nKit")


# ── the sequence ──────────────────────────────────────────────────────

OFFER = ("Hi Pat,\n\nTwo times for a 30-minute call:\n"
         "Thursday, January 14, 2027, 9:00 to 9:30 am MT\n"
         "Friday, January 15, 2027, 10:00 to 10:30 am MT\n"
         "Which time works for you?\n\nKit")
POKE = "Hi Kit,\n\nThursday, January 14, 2027, 9:00 to 9:30 am MT works for me.\n\nPat"


def _acceptance_item():
    sent = {"id": "m-offer", "conversationId": "conv-pat", "sentDateTime": "2027-01-04T17:00:00Z",
            "subject": "Re: Field test plan", "from": {"emailAddress": {"address": OWNER}},
            "toRecipients": [{"emailAddress": {"address": OUTSIDE}}], "ccRecipients": [],
            "body": {"contentType": "text", "content": OFFER}}
    offer = st.offers_from_sent([sent], today=OFFERED_ON, tz=TZ)["conv-pat"]
    kind, picks, _ = st.classify_reply(POKE, offer["times"], today=NOW.date(), tz=TZ)
    assert kind == "accepted" and picks[0]["start"] == THU_9, (kind, picks)
    reply = {"from": OUTSIDE, "from_name": "Pat Visitor", "to": [OWNER], "cc": [],
             "subject": "Re: Field test plan", "text": st.new_text(POKE)}
    ctx = {"addrs": {OWNER}, "first": "Kit", "tz": "America/Denver", "default_minutes": 30}
    plan = sa.build_event(picks[0], offer=offer, reply=reply, ctx=ctx, conversation_id="conv-pat", now=NOW)
    assert plan["event"] and plan["event"]["attendees"] == OUTSIDE
    return {"message_id": "m-poke", "conversation_id": "conv-pat", "received": "2027-01-11T16:30:00Z",
            "from": OUTSIDE, "from_name": "Pat Visitor", "subject": "Re: Field test plan",
            "kind": "confirmation", "row_id": "sched-m-poke", "acceptance": plan}


def test_a_time_offered_then_taken_by_a_p1_meeting_is_never_offered_or_confirmed_again(cal):
    # The offer: both of his windows are free, Thursday 9:00 among the times.
    first, _ = starts(propose([pat()]))
    assert THU_9 in first
    # No answer and no hold. An internal p1 meeting with someone else, which
    # the owner set up, takes Thursday 9:00.
    lees_p1_meeting(cal)
    # Another p1 1:1 outside his windows is not his business.
    later = meeting("Sam / Kit", "ev-sam", _at(FRI, 14), attendees=[COLLEAGUE])
    cal["outlook"].append(later)
    cal["ea"].append(mirror("p1", later))
    # He writes again. The new round offers only free times, and not the
    # taken one even as "if we move Lee / Kit".
    again = propose([pat()])
    options, conditional = starts(again)
    assert options and all(s.startswith(FRI.isoformat()) for s in options), options
    assert THU_9 not in options + conditional
    assert again["requester"] == "outside" and again["outside_addresses"] == [OUTSIDE]
    assert [(m["subject"], m["reason"]) for m in again["not_offered"]] == [("Lee / Kit", "a p1 meeting")]
    assert "--owner-allows" in again["requester_note"]
    # validate-draft, told who the draft goes to, says the time is not his.
    v = validate([THU_9], recipients=OUTSIDE)
    assert v["valid"] is False and v["blocked_for_requester"] == [THU_9]
    [c] = conflicts(v)
    assert (c["level"], c["owner_placed"], c["protected"]) == ("p1", True, "a p1 meeting")
    # His yes to the old offer stages no invite over the meeting; the thread
    # gets the reason and asks for new times.
    notes = []
    [out] = sa.stage([_acceptance_item()], runner=engine, now=NOW, record=False,
                     set_last_action=lambda *a: notes.append(a))
    assert "staged_event" not in out and notes == []
    assert out["handoff"] == ("Thu Jan 14, 9:00-9:30 AM MT is no longer free: it now overlaps Lee / Kit "
                              "on your calendar (a p1 meeting), which someone outside the institution "
                              "does not get unless you say so."), out["handoff"]
    # A model that confirms the time anyway gets no draft.
    why = offer_check.refusal(CONFIRM, [OUTSIDE, OWNER], now=NOW)
    assert why["status"] == "refused" and why["times"] == [THU_9]
    assert why["conflicts"] == [{"time": THU_9, "meeting": "Lee / Kit", "level": "p1", "why": "a p1 meeting",
                                 "held": False}]
    assert "Thu Jan 14, 9:00 AM overlaps Lee / Kit" in why["reason"]
    assert any("propose-meeting" in step for step in why["do_this_instead"])


def test_a_p1_meeting_the_owner_did_not_set_up_is_still_p1(cal):
    lees_p1_meeting(cal, organizer=False)
    out = propose([pat(THU_ONLY)], last=THU)
    assert starts(out) == ([], [])
    [c] = conflicts(validate([THU_9], recipients=OUTSIDE))
    assert (c["owner_placed"], c["protected"]) == (False, "a p1 meeting")


# ── the rule by who asks ──────────────────────────────────────────────

def test_from_inside_the_p1_meeting_stays_offerable_as_today(cal):
    lees_p1_meeting(cal, organizer=False)
    inside = propose([sam()], last=THU)
    assert starts(inside) == ([], [THU_9]), "a request from inside may be offered it, as before"
    assert inside["conditional_options"][0]["conditional"]
    assert inside["requester"] == "inside" and inside["not_offered"] == []
    v = validate([THU_9], recipients=COLLEAGUE)
    assert v["blocked_for_requester"] == [] and conflicts(v)[0]["protected"] == ""


def test_a_p0_meeting_is_offered_to_no_one(cal):
    lees_p1_meeting(cal, organizer=False, level="p0")
    for who in (sam(), pat(THU_ONLY)):
        assert starts(propose([who], last=THU)) == ([], []), who["email"]
    assert validate([THU_9], recipients=OUTSIDE)["blocked_for_requester"] == [THU_9]


def test_a_meeting_with_no_mirror_yet_counts_at_the_level_it_will_get(cal):
    """A 1:1 made since the reconciler last ran has no mirror: inside, it is
    a p1 1:1 the relaxation pass may offer; outside, it stays his."""
    cal["outlook"].append(meeting("Lee / Kit", "ev-new", _at(THU, 9), attendees=[INSIDE], organizer=False))
    assert starts(propose([sam()], last=THU)) == ([], [THU_9])
    assert starts(propose([pat(THU_ONLY)], last=THU)) == ([], [])


def test_a_p2_meeting_the_owner_set_up_is_not_given_to_a_request_from_outside(cal):
    """p2 does not block, as before, except that a meeting the owner set up
    is never given away to someone outside."""
    lees_p1_meeting(cal, organizer=True, level="p2")
    assert starts(propose([sam()], last=THU))[0] == [THU_9], "inside: p2 is a penalty, not a block"
    assert starts(propose([pat(THU_ONLY)], last=THU)) == ([], [])
    v = validate([THU_9], recipients=OUTSIDE)
    assert v["blocked_for_requester"] == [THU_9]
    assert conflicts(v)[0]["protected"] == "a meeting the owner set up"
    assert conflicts(validate([THU_9], recipients=COLLEAGUE)) == []


def test_ignore_event_cannot_lift_a_meeting_the_request_may_not_take(cal):
    lees_p1_meeting(cal, organizer=False)
    out = propose([pat(THU_ONLY)], last=THU, ignore=["ev-lee"])
    assert starts(out) == ([], [])
    assert [(e["id"], e["reason"]) for e in out["ignore_refused"]] == [("ev-lee", "a p1 meeting")]
    assert out["ignored_events"] == []
    inside = propose([sam()], last=THU, ignore=["ev-lee"])
    assert starts(inside)[0] == [THU_9] and inside["ignore_refused"] == []
    v = validate([THU_9], recipients=OUTSIDE)
    assert v["blocked_for_requester"] == [THU_9]


def test_the_owner_can_allow_it_for_one_request_in_his_words(cal):
    lees_p1_meeting(cal)
    allowed = propose([pat(THU_ONLY)], last=THU, owner_allows=ALLOWS)
    assert starts(allowed) == ([], [THU_9]) and allowed["owner_exception"] == ALLOWS
    v = validate([THU_9], recipients=OUTSIDE, owner_allows=ALLOWS)
    assert v["blocked_for_requester"] == [] and v["valid"] is False, "still a conflict on the Send card"
    assert offer_check.refusal(CONFIRM, [OUTSIDE], owner_allows=ALLOWS, now=NOW) is None


def test_his_own_meeting_at_that_time_is_not_taken_from_him(cal):
    """A draft that names the time of the meeting he is already on (the one
    to confirm or move) is about that meeting, not someone else's."""
    cal["outlook"].append(meeting("Pat / Kit", "ev-pat", _at(THU, 9), attendees=[OUTSIDE]))
    [c] = conflicts(validate([THU_9], recipients=OUTSIDE))
    assert c["theirs"] is True and c["protected"] == ""
    assert offer_check.refusal(CONFIRM, [OUTSIDE], now=NOW) is None


# ── holds on the times an offer promised ─────────────────────────────

def outlook_hold(subject, eid, start, end):
    """An EA hold as Outlook keeps it: tentative, tagged, no attendees."""
    return {"subject": subject, "id": eid, "seriesMasterId": None,
            "start": {"dateTime": _utc(start), "timeZone": "UTC"},
            "end": {"dateTime": _utc(end), "timeZone": "UTC"},
            "attendees": [], "isOrganizer": True, "showAs": "tentative", "categories": ["EA Hold"]}


@pytest.fixture
def holds(cal, monkeypatch):
    """offer_holds on the made-up calendar: a hold it creates lands there,
    and clear-hold takes it off."""
    made, cleared = [], []

    def create(subject, start, end):
        eid = f"hold-{len(made) + 1}"
        cal["outlook"].append(outlook_hold(subject, eid, datetime.fromisoformat(start),
                                           datetime.fromisoformat(end)))
        made.append((subject, start, end))
        return eid

    def clear(event_id):
        before = len(cal["outlook"])
        cal["outlook"][:] = [e for e in cal["outlook"] if e["id"] != event_id]
        cleared.append(event_id)
        return "cleared" if len(cal["outlook"]) < before else "gone"
    monkeypatch.setattr(offer_holds, "create", create)
    monkeypatch.setattr(offer_holds, "clear", clear)
    monkeypatch.setattr(offer_holds, "_now", lambda: NOW_SENT)
    return types.SimpleNamespace(made=made, cleared=cleared)


NOW_SENT = datetime(2027, 1, 4, 11, 15, tzinfo=TZ)        # the offer goes out
FRI_10 = "2027-01-15T10:00:00-07:00"
ONE_LINE_OFFER = ("Hi Pat,\n\nThursday January 14 9:00 to 9:30 am MT or any 30-minute slot Friday "
                  "January 15 between 10:00 and 11:30 am MT? Let me know which works.\n\nKit")


def test_a_sent_offer_holds_its_times_so_an_internal_request_gets_another(cal, holds):
    """The incident with the hold placed: the internal invite is told the
    slot is held and gets another time; his yes then finds it free."""
    placed = offer_holds.place("conv-pat", ONE_LINE_OFFER, [OUTSIDE, OWNER], now=NOW_SENT)
    assert [(h["start"], h["end"]) for h in placed] == [
        (THU_9, "2027-01-14T09:30:00-07:00"), (FRI_10, "2027-01-15T11:30:00-07:00")]
    assert holds.made[0][0] == "Hold: offered to " + OUTSIDE
    assert offer_holds.hold_ids("conv-pat") == ["hold-1", "hold-2"]
    # The internal request for Thursday 9:00 is told it is held, not given it.
    inside = propose([sam()], last=THU)
    assert starts(inside) == ([], [])
    assert [(h["start"], h["note"]) for h in inside["on_hold"]] == [(THU_9, "on hold for an open offer")]
    # Asked openly, it gets another time.
    anywhere = propose([{"email": COLLEAGUE, "name": "Sam", "type": "internal"}], last=THU, num=3)
    assert anywhere["options"] and THU_9 not in starts(anywhere)[0]
    # A draft to the colleague naming the held time is refused; his own reply on the thread is not.
    to_sam = CONFIRM.replace("Hi Pat", "Hi Sam")
    why = offer_check.refusal(to_sam, [COLLEAGUE], now=NOW)
    assert why["status"] == "refused" and "(on hold for an open offer)" in why["reason"]
    assert offer_check.refusal(CONFIRM, [OUTSIDE], now=NOW, ignore=offer_holds.hold_ids("conv-pat")) is None
    # He takes Thursday: the invite stages over his own hold, with no note,
    # and the Friday hold goes; Thursday's stays until the invite exists.
    [out] = sa.stage([_acceptance_item()], runner=engine, now=NOW, record=False,
                     set_last_action=lambda *a: None)
    assert out["staged_event"]["start"] == THU_9 and out["stage_notes"] == []
    assert holds.cleared == ["hold-2"] and offer_holds.hold_ids("conv-pat") == ["hold-1"]
    # The invite is created: the hold under it goes.
    assert [h["event_id"] for h in offer_holds.release_overlapping("2027-01-14T09:00:00",
                                                                    "2027-01-14T09:30:00")] == ["hold-1"]
    assert offer_holds.hold_ids("conv-pat") == []


def test_no_hold_on_a_taken_time_or_their_own_meeting(cal, holds):
    lees_p1_meeting(cal)
    cal["outlook"].append(meeting("Pat / Kit", "ev-pat", _at(FRI, 10), minutes=90, attendees=[OUTSIDE]))
    assert offer_holds.place("conv-pat", ONE_LINE_OFFER, [OUTSIDE], now=NOW_SENT) == []
    assert holds.made == []


def test_no_hold_when_the_owner_said_not_to(cal, holds, monkeypatch):
    offer_holds.mark_no_hold("draft-1")
    assert offer_holds.place("conv-pat", ONE_LINE_OFFER, [OUTSIDE], draft_id="draft-1", now=NOW_SENT) == []
    monkeypatch.setattr(offer_holds, "hold_days", lambda: 0)
    assert offer_holds.place("conv-pat", ONE_LINE_OFFER, [OUTSIDE], draft_id="draft-2", now=NOW_SENT) == []
    assert holds.made == []
    # the draft verbs record the owner's word
    import graph_actions as ga
    args = ga.build_parser().parse_args(["create-reply", "--message-id", "m-1", "--body", "x", "--no-hold"])
    ga._note_no_hold(args, "draft-3")
    assert offer_holds.no_hold("draft-3")


def test_each_release_path_clears_its_holds(cal, holds, monkeypatch):
    def offer():
        return offer_holds.place("conv-pat", ONE_LINE_OFFER, [OUTSIDE], now=NOW_SENT)
    # stale: the offer days have passed since the send
    assert len(offer()) == 2
    assert offer_holds.sweep(NOW_SENT + timedelta(days=4)) == []
    assert len(offer_holds.sweep(NOW_SENT + timedelta(days=5))) == 2 and offer_holds.load()["holds"] == []
    # the time passed (with a longer setting, so only the passed one goes)
    monkeypatch.setattr(offer_holds, "hold_days", lambda: 30)
    assert len(offer()) == 2
    gone = offer_holds.sweep(datetime(2027, 1, 14, 9, 45, tzinfo=TZ))
    assert [h["start"] for h in gone] == [THU_9]
    assert [h["start"] for h in offer_holds.holds_for("conv-pat")] == [FRI_10]
    offer_holds.release("conv-pat", why="test reset")
    # a newer offer on the thread replaces the older one
    assert len(offer()) == 2
    newer = "Hi Pat,\n\nHow about Friday January 15 at 2:00 to 2:30 pm MT instead? Let me know if that works.\n\nKit"
    placed = offer_holds.place("conv-pat", newer, [OUTSIDE], now=NOW_SENT)
    assert [h["start"] for h in placed] == ["2027-01-15T14:00:00-07:00"]
    assert [h["start"] for h in offer_holds.holds_for("conv-pat")] == ["2027-01-15T14:00:00-07:00"]
    # the owner says to drop it: the lane's clear-hold forgets it
    import graph_actions as ga
    [hid] = offer_holds.hold_ids("conv-pat")
    monkeypatch.setattr(ga, "graph", types.SimpleNamespace(
        clear_hold=lambda eid: {"status": "hold_cleared", "event_id": eid}))
    with redirect_stdout(io.StringIO()):
        ga.cmd_clear_hold(types.SimpleNamespace(event_id=hid))
    assert offer_holds.hold_ids("conv-pat") == []
    # a hold deleted by hand is forgotten when it comes due
    assert len(offer()) == 2
    cal["outlook"][:] = [e for e in cal["outlook"] if not e["id"].startswith("hold-")]
    assert len(offer_holds.sweep(NOW_SENT + timedelta(days=30))) == 2
    assert offer_holds.load()["holds"] == []


def test_a_slot_still_held_and_free_can_be_offered_and_confirmed_again(cal, holds):
    offer_holds.place("conv-pat", ONE_LINE_OFFER, [OUTSIDE], now=NOW_SENT)
    [thu, _fri] = offer_holds.hold_ids("conv-pat")
    again = propose([pat(THU_ONLY)], last=THU, ignore=[thu])
    assert starts(again)[0] == [THU_9] and again["ignore_refused"] == []
    v = validate([THU_9], recipients=OUTSIDE)
    [c] = conflicts(v)
    assert (c["level"], c["protected"], c["held_for_offer"]) == ("hold", "", True)
    assert offer_check.refusal(CONFIRM, [OUTSIDE], now=NOW, ignore=[thu]) is None
    [out] = sa.stage([_acceptance_item()], runner=engine, now=NOW, record=False,
                     set_last_action=lambda *a: None)
    assert out["staged_event"]["start"] == THU_9 and out["stage_notes"] == []


def test_an_ea_managed_hold_named_after_him_is_not_his_meeting(cal):
    """The hold is the slot kept for a meeting, never the meeting: it does
    not end the acceptance as "already on your calendar"."""
    cal["ea"].append(managed("HOLD: call with Pat", "hold-pat", _at(THU, 9), _at(THU, 9, 30)))
    [out] = sa.stage([_acceptance_item()], runner=engine, now=NOW, record=False,
                     set_last_action=lambda *a: None)
    assert "staged_event" not in out
    assert out["handoff"] == ("Thu Jan 14, 9:00-9:30 AM MT is no longer free: it now overlaps "
                              "HOLD: call with Pat on your calendar.")


def test_an_outlook_hold_is_a_hold():
    hold = {"subject": "Hold", "categories": ["EA Hold"], "showAs": "tentative", "attendees": [],
            "isOrganizer": True}
    assert se.event_level(hold) == "hold"
    assert se.event_level(dict(hold, categories=[])) == "p0", "a personal block"


# ── someone inside: a taken time is never confirmed either ─────────────

def test_an_inside_persons_yes_to_a_time_since_taken_is_handed_off(cal):
    cal["outlook"].append(meeting("Group review", "ev-grp", _at(THU, 9),
                                  attendees=[INSIDE, "jo.member@example.edu"]))
    item = _acceptance_item()
    plan = item["acceptance"]
    plan["event"] = dict(plan["event"], attendees=COLLEAGUE)
    [out] = sa.stage([dict(item, **{"from": COLLEAGUE, "from_name": "Sam Colleague"})], runner=engine,
                     now=NOW, record=False, set_last_action=lambda *a: None)
    assert "staged_event" not in out
    assert out["handoff"] == ("Thu Jan 14, 9:00-9:30 AM MT is no longer free: it now overlaps "
                              "Group review on your calendar.")
    # and a model that confirms it anyway gets no draft
    why = offer_check.refusal(CONFIRM.replace("Hi Pat", "Hi Sam"), [COLLEAGUE], now=NOW)
    assert why["status"] == "refused" and "Group review" in why["reason"]
    assert offer_check.OUTSIDE_RULE not in why["reason"]
    assert offer_check.refusal(CONFIRM.replace("Hi Pat", "Hi Sam"), [COLLEAGUE], now=NOW,
                               owner_allows="Confirm Sam, I will skip the review") is None


# ── the draft gate ────────────────────────────────────────────────────

def test_a_line_that_says_its_time_does_not_work_is_not_an_offer(cal):
    body = ("Hi Pat,\n\nThursday, January 14 at 9:00 am is taken now.\n"
            "How about Friday, January 15 at 10:00 am MT?\n\nKit")
    assert offer_check.offered_times(body) == ["2027-01-15T10:00:00-07:00"]
    assert offer_check.proposed_times(body) == [THU_9, "2027-01-15T10:00:00-07:00"], \
        "the Send card's preflight still reads both"
    lees_p1_meeting(cal)
    assert offer_check.refusal(body, [OUTSIDE]) is None


def test_one_line_that_offers_two_days_gives_both_times():
    now = datetime(2027, 1, 4, 10, 0, tzinfo=TZ)
    assert offer_check.offered_slots(ONE_LINE_OFFER, now) == [
        (THU_9, "2027-01-14T09:30:00-07:00"), (FRI_10, "2027-01-15T11:30:00-07:00")]
    assert offer_check.proposed_times("How about 2 pm Tuesday or 10 am Wednesday?", now) == \
        ["2027-01-05T14:00:00-07:00"], "a time before the first date keeps the one-time reading"


def test_a_draft_with_no_time_or_no_one_is_not_checked(cal):
    def boom(argv):
        raise AssertionError("no calendar read")
    assert offer_check.refusal("Thanks, see you then.", [OUTSIDE], now=NOW, runner=boom) is None
    assert offer_check.refusal(CONFIRM, [OWNER], now=NOW, runner=boom) is None


def test_the_gate_fails_open_when_the_calendar_cannot_be_checked(cal):
    assert offer_check.refusal(CONFIRM, [OUTSIDE], now=NOW, runner=lambda argv: (1, "", "boom")) is None


def _create_reply(monkeypatch, body, *, sender=OUTSIDE, owner_allows=""):
    import graph_actions as ga
    made, skipped = [], []
    monkeypatch.setenv("EA_RUN_ID", "chat-1700000000.0001")
    monkeypatch.setattr(ga, "_user_addresses", lambda: {OWNER})
    monkeypatch.setattr(ga, "_draft_events", types.SimpleNamespace(
        record=lambda *a, **k: skipped.append(k.get("verb"))))
    monkeypatch.setattr(ga, "_draft_capture", types.SimpleNamespace(capture=lambda *a, **k: None))
    monkeypatch.setattr(ga, "_ea_authored_draft_ids", lambda conv: [])
    monkeypatch.setattr(ga, "graph", types.SimpleNamespace(
        conversation_latest_sender=lambda cid: sender,
        reply_anchor=lambda conv, mid, own, **k: {"id": ""},
        get_message_full=lambda mid: {
            "conversationId": "conv-pat", "from": {"emailAddress": {"address": sender}},
            "toRecipients": [{"emailAddress": {"address": OWNER}}], "ccRecipients": []},
        create_draft=lambda **k: made.append(k) or {"id": "draft-new"},
        AmbiguousReplyTarget=Exception))
    args = types.SimpleNamespace(message_id="m-poke", conversation_id="conv-pat", cc=None,
                                 sender_only=False, to=None, content_type="Text", body=body,
                                 force=False, ledger_id=[], owner_allows=owner_allows, no_hold=False)
    buf = io.StringIO()
    with redirect_stdout(buf):
        ga.cmd_create_reply(args)
    return json.loads(buf.getvalue()), made, skipped


def test_create_reply_refuses_a_taken_time_to_anyone(cal, monkeypatch):
    lees_p1_meeting(cal)
    out, made, skipped = _create_reply(monkeypatch, CONFIRM)
    assert out["status"] == "refused" and made == [] and out["times"] == [THU_9]
    assert skipped == ["create-reply:time-taken"] and offer_check.OUTSIDE_RULE in out["reason"]
    # A free time goes through.
    out, made, _ = _create_reply(monkeypatch, CONFIRM.replace("Thursday, January 14", "Friday, January 15"))
    assert out["status"] == "reply_draft_created" and len(made) == 1
    # The owner's own words let the taken time through for this request.
    out, made, _ = _create_reply(monkeypatch, CONFIRM, owner_allows=ALLOWS)
    assert out["status"] == "reply_draft_created" and len(made) == 1
    # Someone inside gets no taken time either, without the outside rule.
    out, made, _ = _create_reply(monkeypatch, CONFIRM, sender=COLLEAGUE)
    assert out["status"] == "refused" and made == [] and offer_check.OUTSIDE_RULE not in out["reason"]


def test_mail_actions_passes_the_owners_words_on_and_the_writer_too():
    import email_writer
    import mail_actions
    args = mail_actions.build_parser().parse_args(
        ["create-reply", "--provider", "outlook", "--message-id", "m-1", "--body-file", "/dev/null",
         "--owner-allows", ALLOWS, "--no-hold"])
    argv, err = mail_actions._provider_argv(args, None)
    assert err == "" and argv[-2:] == [f"--owner-allows={ALLOWS}", "--no-hold"]
    import graph_actions as ga
    parsed = ga.build_parser().parse_args(argv)
    assert parsed.owner_allows == ALLOWS and parsed.no_hold is True
    w = email_writer.build_parser().parse_args(
        ["write", "--to", OUTSIDE, "--brief-file", "b", "--out", "o", "--message-id", "m-1",
         "--owner-allows", ALLOWS, "--no-hold"])
    route = email_writer.route_for(w, OUTSIDE)
    verb, opts = route.plan("")
    assert verb == "create-reply" and ("--owner-allows", ALLOWS) in opts and ("--no-hold", None) in opts


# ── the Create card ───────────────────────────────────────────────────

def test_event_check_names_what_the_time_overlaps_and_refuses_an_outside_invitee(cal):
    lees_p1_meeting(cal)
    out = offer_check.event_check("2027-01-14T09:00:00", "2027-01-14T09:30:00", [OUTSIDE])
    assert [(c["meeting"], c["level"], c["why"]) for c in out["conflicts"]] == [("Lee / Kit", "p1", "a p1 meeting")]
    assert out["refused"] == ("I did not post the invite for Thu Jan 14, 9:00 AM: it overlaps Lee / Kit "
                              "(a p1 meeting), and someone outside the institution does not get that time "
                              "unless you say so.")
    inside = offer_check.event_check("2027-01-14T09:00:00", "2027-01-14T09:30:00", [COLLEAGUE])
    assert inside["refused"] == "" and [c["meeting"] for c in inside["conflicts"]] == ["Lee / Kit"]
    allowed = offer_check.event_check("2027-01-14T09:00:00", "2027-01-14T09:30:00", [OUTSIDE],
                                      owner_allows=ALLOWS)
    assert allowed["refused"] == "" and allowed["conflicts"], "his tap decides, and the card still says it"


import bot_source  # noqa: E402  (the bot's source, its parts included)
BOT_SRC = bot_source.text()


def _bot_fn(name: str) -> str:
    start = BOT_SRC.index(f"\ndef {name}(")
    ends = [i for i in (BOT_SRC.find("\ndef ", start + 1), BOT_SRC.find("\n_", start + 1),
                        BOT_SRC.find("\n@", start + 1)) if i > 0]
    return BOT_SRC[start:min(ends)]


def _card_ns(check):
    import re as _re
    posted, cards, turns = [], [], []
    ns = {"json": json, "re": _re, "datetime": datetime,
          "log": types.SimpleNamespace(info=lambda *a: None, warning=lambda *a: None),
          "_EMAIL_IN_TEXT": _re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"),
          "_USER_FIRST_NAME": "Kit", "_STAGED_REFUSALS": set(),
          "_untrusted_field": lambda v, n=200: str(v)[:n],
          "FRONTEND": types.SimpleNamespace(post=lambda **kw: posted.append(kw) or types.SimpleNamespace(id="p1")),
          "threading": types.SimpleNamespace(Thread=lambda target, args, daemon: types.SimpleNamespace(
              start=lambda: turns.append(args))),
          "handle_message_async": None,
          "_staged_google_target": lambda *a, **k: ("", True),
          "_event_time_local": lambda v: v, "_event_time_text": lambda v, *a: v,
          "_resolve_online_location": lambda loc, online: loc, "_repeat_summary": lambda r: "",
          "_staged_button_value": lambda base, payload: "v",
          "_event_card": lambda *a, **kw: cards.append(kw) or "card",
          "_event_attendee_warning": lambda *a: "",
          "_invite_body_as_sent": lambda body, online: body,
          "_deliver_confirmation": lambda *a: None,
          "_event_calendar_check": check}
    for name in ("_post_event_confirmation", "_refuse_staged_invite"):
        exec(compile(_bot_fn(name), name, "exec"), ns)
    return ns, posted, cards, turns


def test_the_create_card_says_the_time_is_taken_and_an_outside_invite_is_refused_back_to_the_lane():
    line = ":warning: *That time is taken:* Lee / Kit (p1) is on your calendar then."
    ns, posted, cards, turns = _card_ns(lambda *a, **k: {"line": line, "refused": ""})
    ns["_post_event_confirmation"]("sched", "t1", "Sync", "2027-01-14T09:00:00", "2027-01-14T09:30:00",
                                   COLLEAGUE)
    assert cards and cards[0]["warning"] == line and posted == [] and turns == []
    refused = ":no_entry_sign: I did not post the invite for 2027-01-14T09:00:00: that time is taken by Lee / Kit (p1)"
    seen = {}

    def check(*a, **k):
        seen.update(k)
        return {"line": line, "refused": refused}
    ns, posted, cards, turns = _card_ns(check)
    for _ in range(2):
        ns["_post_event_confirmation"]("sched", "t1", "Call", "2027-01-14T09:00:00", "2027-01-14T09:30:00",
                                       OUTSIDE, conversation_id="conv-pat")
    assert cards == [] and [p["text"] for p in posted] == [refused, refused]
    assert seen == {"owner_allows": "", "conversation_id": "conv-pat"}
    assert len(turns) == 1, "the lane is told once"
    channel, thread, _ts, prompt, user, resume = turns[0]
    assert (channel, thread, user, resume) == ("sched", "t1", "proactive-scheduler", True)
    assert "Do not stage that invite again" in prompt and "owner_allows" in prompt
    # the staged event's owner_allows and conversation reach the check
    act = _bot_fn("_post_staged_action")
    assert 'conversation_id=str(ev.get("conversation_id") or "")' in act


def test_every_guest_address_a_card_takes_reaches_the_check_of_the_time(monkeypatch):
    from preprocessor import event_guests, offer_check
    seen = []
    monkeypatch.setattr(offer_check, "event_check",
                        lambda start, end, invitees, **kw: seen.append(invitees) or {"conflicts": []})
    ns = {"_chat": __import__("chat"), "log": types.SimpleNamespace(warning=lambda m: pytest.fail(m)),
          "_EMAIL_IN_TEXT": re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")}
    exec(compile(_bot_fn("_event_calendar_check"), "check", "exec"), ns)
    plain = ["kit@example.com", "kit.o'lee+a@mail.example.co.uk", "kit-lee_2@example-one.org"]
    assert not event_guests.bad_entry(plain)
    ns["_event_calendar_check"]("s", "e", plain[:1], plain[1:])
    ns["_event_calendar_check"]("s", "e", ",".join(plain))
    ns["_event_calendar_check"]("s", "e", "Kit Lee <kit@example.com>")
    assert seen == [plain, plain, ["kit@example.com"]]


# ── every scheduling round leaves its dump ────────────────────────────

def test_a_proactive_round_with_no_solver_call_writes_its_dump(tmp_path):
    ns = {"json": json, "_owner_log_dir": lambda: tmp_path,
          "_identify_scheduler_call": lambda tc: None,
          "log": types.SimpleNamespace(info=lambda *a: None, warning=lambda *a: None)}
    exec(compile(_bot_fn("_write_scheduler_dump"), "dump", "exec"), ns)
    cr = types.SimpleNamespace(tool_calls=[("Bash", 0.1, "email_writer.py write", "{}"),
                                           ("Bash", 0.2, "mail_actions.py create-reply", "{}")],
                               cost_usd=None, num_turns=1, duration_ms=1)
    args = dict(msg_ts="w9001", user_msg="[Proactive scheduling task]", thread_ts="t9", needed_modules={"scheduling"},
                prompt_mode="scheduling-only-slim", cr=cr, claude_text="drafted", scheduler_trace=None)
    assert ns["_write_scheduler_dump"](**args) is None, "a turn elsewhere with no solver call writes none"
    path = ns["_write_scheduler_dump"](**args, always=True)
    dump = json.loads(Path(path).read_text())
    assert dump["msg_ts"] == "w9001" and [t["args_summary"] for t in dump["tool_calls"]] == [
        "email_writer.py write", "mail_actions.py create-reply"]
    assert "always=sched_lane or user_id == \"proactive-scheduler\"" in BOT_SRC


# ── the send is where the hold is placed ──────────────────────────────

def test_every_send_path_holds_the_times_it_offered():
    send = _bot_fn("_execute_send")
    ok = send[send.index('if send_data.get("status") == "sent":'):]
    assert "_hold_offered_times(" in ok and 'body=current.get("body", "")' in ok
    assert "_hold_offered_times(conversation_id, channel=channel" in _bot_fn("handle_sent_myself")
    assert "_hold_offered_times(conv," in _bot_fn("_reconcile_vanished_drafts")
    assert "_release_holds_under(event_data)" in _bot_fn("_execute_event_create")
    assert "_sweep_offer_holds()" in BOT_SRC


def test_the_sent_message_is_read_from_the_thread(cal):
    sent = datetime(2027, 1, 4, 18, 15, tzinfo=timezone.utc)
    msgs = [{"from": {"emailAddress": {"address": OUTSIDE}}, "sentDateTime": "2027-01-03T18:00:00Z",
             "body": {"content": "Can we meet?"}},
            {"from": {"emailAddress": {"address": OWNER}}, "sentDateTime": "2027-01-04T18:15:00Z",
             "toRecipients": [{"emailAddress": {"address": OUTSIDE}}], "ccRecipients": [],
             "body": {"content": ONE_LINE_OFFER + "\n\nFrom: Pat\nSent: Sunday\nCan we meet?"}}]
    got = offer_holds.sent_offer("conv-pat", sent.timestamp() - 30, messages=msgs)
    assert got["recipients"] == [OUTSIDE] and "between 10:00 and 11:30" in got["body"]
    assert offer_holds.sent_offer("conv-pat", sent.timestamp() + 3600, messages=msgs) == {}
