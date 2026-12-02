"""Made-up days for Home (preprocessor/home_screen.py, docs/webchat.md, Home):
the sources one afternoon could give, and the payload the bot builds from
them, so the browser tests and the bot's own tests draw what the bot
sends. Every name, subject and time here is invented.

`sources(state)` gives the Sources of one state; `payload(state)` builds it.
The states: normal, model (the same day with a line the owner's model
wrote), done, red (the status light is red), overdue, travel, vacation,
unchecked (the remote run kept its post's list for Home, and its pre-send
review did not run), kept (mail kept from hosted models at each level:
keep_gate's fixed words, with an Outlook link where the post had one),
evening (the same day at 6:30 PM, after the working hours the briefing
carries, with the short list on: Home, After work).
The clock is today at 1:10 PM in ZONE, so the app's own times match.
`on(day)` pins the day the fixtures call today; `work_hours(src)` gives the
briefing the owner's working hours, Monday to Friday, 8:00 to 17:30."""
from __future__ import annotations

import sys
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "botcore"))

import home_screen as H  # noqa: E402

ZONE_NAME = "America/Denver"
ZONE = ZoneInfo(ZONE_NAME)
STATES = ("normal", "model", "done", "red", "overdue", "travel", "vacation", "unchecked", "kept", "evening")
_DAY: list = []


def fixture_day() -> date:
    """The day the fixtures call today: the one `on()` pins, else today."""
    return _DAY[-1] if _DAY else datetime.now(ZONE).date()


class on:
    """`with on(day):` the fixtures' today is `day`."""

    def __init__(self, day: date) -> None:
        self.day = day

    def __enter__(self):
        _DAY.append(self.day)
        return self

    def __exit__(self, *exc) -> None:
        _DAY.pop()


def at(hour: int, minute: int = 0, days: int = 0) -> float:
    d = fixture_day() + timedelta(days=days)
    return datetime.combine(d, dtime(hour, minute), ZONE).timestamp()


def work_hours(src: H.Sources, start: str = "08:00", end: str = "17:30", off: tuple = ()) -> H.Sources:
    """The working hours the briefing carries from the wh windows on the
    EA-Managed calendar: Monday to Friday, `start` to `end`, for a week
    before today to two weeks after; a date in `off` has none."""
    days, d0 = {}, fixture_day() - timedelta(days=7)
    for i in range(22):
        d = d0 + timedelta(days=i)
        if d.weekday() < 5 and d not in off:
            days[d.isoformat()] = [[start, end]]
    src.briefing = {**src.briefing, "work_hours": {
        "from": d0.isoformat(), "to": (d0 + timedelta(days=21)).isoformat(), "days": days}}
    return src


def utc(ts: float) -> str:
    """Graph's event time: UTC wall clock with no offset."""
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.0000000")


def event(subject: str, start: float, end: float, show: str = "busy") -> dict:
    return {"id": f"ev-{subject[:6]}-{int(start)}", "subject": subject, "isAllDay": False, "showAs": show,
            "start": {"dateTime": utc(start), "timeZone": "UTC"}, "end": {"dateTime": utc(end), "timeZone": "UTC"}}


def all_day(subject: str, first: date, days: int, show: str = "oof") -> dict:
    return {"id": f"ev-{subject[:6]}", "subject": subject, "isAllDay": True, "showAs": show,
            "start": {"dateTime": f"{first.isoformat()}T00:00:00.0000000", "timeZone": "UTC"},
            "end": {"dateTime": f"{(first + timedelta(days=days)).isoformat()}T00:00:00.0000000", "timeZone": "UTC"}}


def request(mid: str, kind: str, action: str, what: str, who: str, *, urgency: str = "calm", why: str = "",
            when_: str = "", posted: float | None = None, due: float | None = None, project: str = "",
            dm: str = "dm") -> dict:
    """A waiting Action request as WebFrontend.requests() lists it."""
    return {"id": mid, "channel": dm, "thread_key": f"t{mid}", "kind": "card", "author": "bot",
            "waiting": True, "working": False, "action": action, "what": what, "who": who, "when": when_,
            "urgency": urgency, "why": why, "at": due or 0, "project": project,
            "posted_at": posted or at(8, 30), "updated_at": posted or at(8, 30),
            "card": {"kind": kind, "title": f"{action}?", "fields": [], "actions": [
                {"id": "send", "label": "Send", "value": '{"conversation_id": "conv-%s"}' % mid}]}}


def answered(mid: str, text: str, when_: float, dm: str = "dm") -> dict:
    return {"id": mid, "channel": dm, "thread_key": f"t{mid}", "kind": "status", "author": "bot",
            "waiting": False, "working": False, "text": text, "posted_at": when_ - 600, "updated_at": when_,
            "card": {"kind": "send", "actions": []}}


def closed(rid: str, desc: str, when_: float, signal: str, conv: str = "") -> dict:
    return {"id": rid, "description": desc, "conversation_id": conv,
            "closed_at": datetime.fromtimestamp(when_, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "metadata": {"closed_by": {"signal": signal, "actor": "user" if signal.startswith("user") else "cli:intake"}}}


# The report as the store keeps it: Markdown, as a post shows it.
REPORT = (":sunny: **Morning Briefing, today**\n\n:dart: **Get done today** (in this order, fitted to your gaps)\n"
          "1. Answer Sam about the seminar date, before your 2:00.\n"
          "2. Send the workshop review, in the 3:00 to 4:30 gap.\n\n"
          ":leaves: **Flexes**\n- The slides for the committee can wait until Friday.\n\n"
          ":clipboard: 9:00 Group meeting · 2:00 Seminar\n\n"
          ":white_check_mark: **Quietly handled**: 2 rows closed, 1 draft staged.")


def _day(ts: float) -> str:
    d = datetime.fromtimestamp(ts, ZONE)
    return f"{d:%b} {d.day}"


def _rows(today: date, now: float) -> dict:
    """The open rows behind the items, as the lanes read them (metadata
    merged): what each item's quick briefing is built from."""
    tomorrow = (today + timedelta(days=1)).isoformat()
    sent = datetime.fromtimestamp(now - 5 * 86400, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "deadline-w1": {"id": "deadline-w1", "type": "deadline", "status": "open",
                        "description": "Send the workshop review", "deadline": tomorrow,
                        "from_name": "Jo Rivera", "from_email": "jo.rivera@example.org",
                        "conversation_id": "conv-w1", "last_action": "",
                        "thread_brief": {"ask": "Send your review of the four workshop papers",
                                         "deadline": tomorrow, "subject": "Workshop reviews",
                                         "needs_reply": False, "message_count": 2}},
        "task-s2": {"id": "task-s2", "type": "task", "status": "open",
                    "description": "Send the slides to the committee", "conversation_id": "",
                    "notes": "You said you would send them this week.",
                    "last_action": f"{today.isoformat()}: asked the committee for its slide template"},
        "task-q1": {"id": "task-q1", "type": "task", "status": "open", "description": "Committee seat",
                    "from_name": "Sam Rivera", "conversation_id": "conv-q1"},
        "response-r1": {"id": "response-r1", "type": "response_needed", "status": "open",
                        "description": "Needs response: Seminar date", "from_name": "Sam Rivera",
                        "conversation_id": "conv-r1",
                        "thread_brief": {"ask": "Pick a date in March for the seminar", "scheduling": "request",
                                         "subject": "Seminar date", "needs_reply": True, "message_count": 1}},
        "response-r2": {"id": "response-r2", "type": "response_needed", "status": "open",
                        "description": "Needs response: Data access form", "from_name": "Alex Kim",
                        "conversation_id": "conv-r2",
                        "thread_brief": {"ask": "Sign the data access form and send it back",
                                         "subject": "Data access form", "needs_reply": True,
                                         "last_from_user": sent, "message_count": 3}},
    }


def sources(state: str = "normal", dm: str = "dm", main: str = "main") -> H.Sources:
    """One state's sources; `dm` and `main` are the channel ids of Action
    requests and Ask Tacitus (the stub's own, in the browser tests)."""
    today = fixture_day()
    now = at(13, 10)
    top = [{"source": "obligation", "title": f"Due {(today + timedelta(days=1)).isoformat()}: Send the workshop review",
            "ref": "deadline-w1", "reason": "Due tomorrow", "score": 80},
           {"source": "obligation", "title": "Send the slides to the committee", "ref": "task-s2",
            "reason": "You said you would send them this week", "score": 40}]
    evs = [event("Group meeting", at(9), at(10)), event("Seminar", at(14), at(15)),
           event("Planning call", at(9, 30, 1), at(10, 0, 1))]
    briefing = {"generated_at": datetime.fromtimestamp(at(4, 2), timezone.utc).isoformat(), "today_top": top,
                "todays_events": evs[:2], "tomorrows_events": evs[2:],
                "onboarding_question": {"id": "urgent", "text": "What counts as urgent for you?",
                                        "why": "So Tacitus knows when to interrupt you.",
                                        "example": "A dean, a deadline this week, anything from my lab.",
                                        "remaining": 9}}
    reqs = {"waiting": [request("w41", "send", "Send email", "Re: Lab budget", "To Pat Example", urgency="soon",
                                why="due", due=at(17, 0, 1), project="Lab", dm=dm),
                        request("w42", "event", "Create meeting", "Planning call", "Attendees Jo Rivera",
                                when_="Thu 9:30 AM", posted=at(11, 5), dm=dm)],
            "done": [answered("w40", "Sent to Lee Example.", at(10, 40), dm)]}
    replies = [{"id": "response-r1", "subject": "Seminar date", "from_name": "Sam Rivera", "age_days": 2,
                "conversation_id": "conv-r1", "type": "response_needed",
                "ask": "Pick a date in March for the seminar", "scheduling": "request"},
               {"id": "response-r2", "subject": "Data access form", "from_name": "Alex Kim", "age_days": 4,
                "conversation_id": "conv-r2", "type": "response_needed",
                "ask": "Sign the data access form and send it back", "scheduling": "none"}]
    rows = _rows(today, now)
    gone = [closed("row-c1", "Parking permit renewal", at(7, 15), "lapsed"),
            closed("row-c2", "Reply to the visit request", at(10, 40), "linked_send", "conv-w40"),
            closed("row-c3", "Newsletter sign-up", at(12, 2), "detector_sibling"),
            closed("row-c4", "Room booking for Friday", at(12, 30), "user_confirmed")]
    gone[0]["last_action"] = "The permit date passed, so it lapsed."
    src = H.Sources(now=now, zone=ZONE, briefing=briefing, requests=reqs, replies=replies, rows=rows,
                    open_ids={"deadline-w1", "task-s2", "response-r1", "response-r2"}, closed=gone,
                    light="ok", reports=[{"kind": "morning-briefing", "text": REPORT, "at": at(4, 5)}],
                    checkin={"prev": at(8, 12), "last": now},
                    recent=[{"channel": main, "thread_key": "t7", "unread": 1, "last_at": at(12, 50)}], dm=dm)
    if state == "done":
        src.requests = {"waiting": [], "done": reqs["done"]}
        src.replies = []
        src.briefing = {**briefing, "today_top": [], "onboarding_question": None}
    elif state == "red":
        src.light = "problem"
    elif state == "overdue":
        src.briefing = {**briefing, "today_top": [{**top[0], "title": f"Due {(today - timedelta(days=1)).isoformat()}: "
                                                   "Send the workshop review"}, top[1]]}
    elif state == "travel":
        src.travel = {"enabled": True, "timezone": "Europe/Lisbon", "until": (today + timedelta(days=2)).isoformat()}
        src.device_zone = "Europe/Lisbon"
    elif state == "unchecked":
        src.reports = [{**src.reports[0], "view": {
            "agent": "morning-briefing",
            "review": {"status": "failed", "reason": "timeout",
                       "note": "Not checked before sending: Codex did not answer in time. Tacitus's own checks ran."},
            "items": [{"section": "top", "ledger_id": "deadline-w1", "conversation_id": "",
                       "head": "*Send the workshop review*", "kept": False,
                       "line": "*Send the workshop review*: due tomorrow, in the 3:00 to 4:30 gap",
                       "due": (today + timedelta(days=1)).isoformat()},
                      {"section": "needs", "ledger_id": "task-q1", "conversation_id": "conv-q1",
                       "head": "*Committee seat* (Sam Rivera)", "kept": False, "due": "",
                       "line": "*Committee seat* (Sam Rivera): Join the committee this term? Yes or no."}],
            "gone": [{"ledger_id": "task-s2", "conversation_id": "", "kind": "not-owners"}]}}]
    elif state == "kept":
        since = datetime.fromtimestamp(at(9, 0, -2), timezone.utc).isoformat()
        src.replies = [dict(replies[0], keep_level="local", since=since),
                       dict(replies[1], keep_level="facts", since=since)]
        src.requests = {"waiting": [dict(reqs["waiting"][0], keep_level="local"), reqs["waiting"][1]],
                        "done": reqs["done"]}
        src.reports = [{**src.reports[0], "view": {
            "agent": "morning-briefing", "review": {"status": "ok", "reason": "", "note": ""}, "gone": [],
            "items": [{"section": "needs", "ledger_id": "row-k1", "conversation_id": "conv-k1", "head": "",
                       "kept": "local", "due": "",
                       "line": f"A kept message from {_day(at(9, 0, -2))} needs you. "
                               "<https://outlook.example.com/mail/k1|Open it in Outlook>."}]}}]
    elif state == "vacation":
        src.briefing = {**briefing, "todays_events": [all_day("Vacation", today - timedelta(days=1), 5)] + evs[:2],
                        "onboarding_question": None}
    elif state == "evening":
        src.now = at(18, 30)
        src.checkin = {"prev": at(8, 12), "last": src.now}
        src.evening = True
        work_hours(src)
    return src


def payload(state: str = "normal", dm: str = "dm", main: str = "main") -> dict:
    p = H.build(sources(state, dm, main))
    if state == "model":  # a line the owner's model could write: it passes the bot's own check
        text = "Afternoon. Two things are due tomorrow, a draft to send first. Easy does it."
        assert H.checked_line(text, p["facts"]) == text
        p["greeting"].update(text=text, by="model")
    return p
