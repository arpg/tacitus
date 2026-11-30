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
    assert why["conflicts"] == [{"time": THU_9, "meeting": "Lee / Kit", "why": "a p1 meeting"}]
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


# ── a slot still held for him ─────────────────────────────────────────

def test_a_slot_still_held_and_free_can_be_offered_and_confirmed_again(cal):
    cal["ea"].append(managed("HOLD: call with Pat", "hold-pat", _at(THU, 9), _at(THU, 9, 30)))
    again = propose([pat(THU_ONLY)], last=THU, ignore=["hold-pat"])
    assert starts(again)[0] == [THU_9] and again["ignore_refused"] == []
    v = validate([THU_9], recipients=OUTSIDE)
    [c] = conflicts(v)
    assert (c["level"], c["protected"]) == ("hold", "") and v["blocked_for_requester"] == []
    assert offer_check.refusal(CONFIRM, [OUTSIDE], now=NOW) is None
    # His yes stages the invite: the hold named after him is the slot kept
    # for this meeting, not the meeting already on the calendar.
    [out] = sa.stage([_acceptance_item()], runner=engine, now=NOW, record=False,
                     set_last_action=lambda *a: None)
    assert out["staged_event"]["start"] == THU_9 and "handoff" not in out
    assert out["stage_notes"] == ["That time now overlaps HOLD: call with Pat on your calendar."]


def test_an_outlook_hold_is_a_hold():
    hold = {"subject": "Hold", "categories": ["EA Hold"], "showAs": "tentative", "attendees": [],
            "isOrganizer": True}
    assert se.event_level(hold) == "hold"
    assert se.event_level(dict(hold, categories=[])) == "p0", "a personal block"


# ── the draft gate ────────────────────────────────────────────────────

def test_a_line_that_says_its_time_does_not_work_is_not_an_offer(cal):
    body = ("Hi Pat,\n\nThursday, January 14 at 9:00 am is taken now.\n"
            "How about Friday, January 15 at 10:00 am MT?\n\nKit")
    assert offer_check.offered_times(body) == ["2027-01-15T10:00:00-07:00"]
    assert offer_check.proposed_times(body) == [THU_9, "2027-01-15T10:00:00-07:00"], \
        "the Send card's preflight still reads both"
    lees_p1_meeting(cal)
    assert offer_check.refusal(body, [OUTSIDE]) is None


def test_a_draft_only_to_people_inside_is_not_checked(cal):
    lees_p1_meeting(cal)

    def boom(argv):
        raise AssertionError("no calendar read for a draft inside")
    assert offer_check.refusal(CONFIRM, [COLLEAGUE, OWNER], now=NOW, runner=boom) is None
    assert offer_check.refusal("Thanks, see you then.", [OUTSIDE], now=NOW, runner=boom) is None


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
        get_message_full=lambda mid: {
            "conversationId": "conv-pat", "from": {"emailAddress": {"address": sender}},
            "toRecipients": [{"emailAddress": {"address": OWNER}}], "ccRecipients": []},
        create_draft=lambda **k: made.append(k) or {"id": "draft-new"},
        AmbiguousReplyTarget=Exception))
    args = types.SimpleNamespace(message_id="m-poke", conversation_id="conv-pat", cc=None,
                                 sender_only=False, to=None, content_type="Text", body=body,
                                 force=False, ledger_id=[], owner_allows=owner_allows)
    buf = io.StringIO()
    with redirect_stdout(buf):
        ga.cmd_create_reply(args)
    return json.loads(buf.getvalue()), made, skipped


def test_create_reply_refuses_a_taken_time_to_someone_outside(cal, monkeypatch):
    lees_p1_meeting(cal)
    out, made, skipped = _create_reply(monkeypatch, CONFIRM)
    assert out["status"] == "refused" and made == [] and out["times"] == [THU_9]
    assert skipped == ["create-reply:time-taken"]
    # A free time goes through.
    out, made, _ = _create_reply(monkeypatch, CONFIRM.replace("Thursday, January 14", "Friday, January 15"))
    assert out["status"] == "reply_draft_created" and len(made) == 1
    # The owner's own words let the taken time through for this request.
    out, made, _ = _create_reply(monkeypatch, CONFIRM, owner_allows=ALLOWS)
    assert out["status"] == "reply_draft_created" and len(made) == 1
    # A reply to someone inside is not checked: today's rules.
    out, made, _ = _create_reply(monkeypatch, CONFIRM, sender=COLLEAGUE)
    assert out["status"] == "reply_draft_created" and len(made) == 1


def test_mail_actions_passes_the_owners_words_on_and_the_writer_too():
    import email_writer
    import mail_actions
    args = mail_actions.build_parser().parse_args(
        ["create-reply", "--provider", "outlook", "--message-id", "m-1", "--body-file", "/dev/null",
         "--owner-allows", ALLOWS])
    argv, err = mail_actions._provider_argv(args, None)
    assert err == "" and argv[-1] == f"--owner-allows={ALLOWS}"
    import graph_actions as ga
    assert ga.build_parser().parse_args(argv).owner_allows == ALLOWS
    w = email_writer.build_parser().parse_args(
        ["write", "--to", OUTSIDE, "--brief-file", "b", "--out", "o", "--message-id", "m-1",
         "--owner-allows", ALLOWS])
    route = email_writer.route_for(w, OUTSIDE)
    verb, opts = route.plan("")
    assert verb == "create-reply" and ("--owner-allows", ALLOWS) in opts
