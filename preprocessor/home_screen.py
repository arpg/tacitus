"""The web chat's Home: what Tacitus did today against what is left for the
owner, the next gap in the calendar, what changed since the owner last
checked in, and one line that greets them (docs/webchat.md, Home).

The app opens on Home. Every number and every list on it is built here,
in code, from the state the system already keeps; a model writes the one
greeting line only, and Home never waits for it.

The sources (read-only):

  briefing   the last briefing's data (briefing-latest.json, the
             resident's space, read with its access): the ranked
             `today_top`, today's and tomorrow's events, the first-week
             question, and when it ran
  requests   Action requests as the web front end lists them
             (WebFrontend.requests: the waiting cards, the answered ones)
  ledger     the open rows (the replies owed now, ledger.reply_backlog on
             the live rows, as `ledger.py reply-queue` reads them) and the
             rows closed since yesterday, read-only
  travel     travel mode (quiet_hours), the all-day blocks of today's
             calendar (vacation, out of office, a trip or a conference),
             and the time zone of the device that asks
  light      the status light's level
  store      the web chat's own store: the check-ins, the briefing text the
             briefing lane handed to Home, the greeting cache

The greeting: one thing worth saying now, never the counts of what is
left or done (the tally under it says them), and never a card's sentence
again (near_repeat, repeats: it may share a card's fact, in its own
words). Code picks the lead by a ranked rule (leads, choose: a red light,
something overdue, something due today, a trip or a vacation, the short
list after work, an insight into the owner's own work (home_insight, one
a day at most), the drafts Tacitus wrote since the last look, one thing
left, something due tomorrow, the calendar, what is first, and last what
Tacitus closed), and a lead the owner saw on an earlier visit today gives
way to the next. With none, the line says nothing. The owner's own model
writes the line when one is set up (remote_llm, a tool-less call on the
`chat-home` purpose, the bot's small jobs' breaker) from the lead's facts
alone (writer_facts: kinds, times and counts, never a title, a name or
mail), at the owner's push level (gentle, plain or push); a line with a
number the facts do not hold, a count of what is left, a card's sentence
again, or longer than a line, is dropped. Until it answers, and with no
model, the template's line shows. Facts only (the tone), a red light or
anything overdue gives the plain line.

The briefing post: on the web chat (the web block's `home.briefing`,
"both" by default) the morning briefing and the afternoon update post in
Ask Tacitus and Home keeps a copy for its "This morning's briefing"
(chat_notify.post(..., home=<agent>)); the post's own push says it is
there. With "home" Home alone has it, and one short push opens Home; with
"post", on Slack, or while Home's tick has not run in five minutes, they
only post.

An item opened in place: each item Home lists carries its `ref`, and
home_items.py builds the quick briefing and the choices for it and runs a
choice (GET /api/home/item, POST /api/home/act, POST /api/home/undo; Home's
item, act and undo). A Done, No reply needed, Waiting or Later takes the item
off Home at once and is written when its undo window ends (`hidden`, the
tick).

Open, not now: Not done on a "Looks done" item, or on a row Tacitus closed,
holds the row (ledger.py hold: still open, not now). A held row leaves the
list at once and is one line of `held`, folded at the bottom of Home, built
in code from the row (on_hold). It comes back to the list by itself when
ledger.is_held says the hold ended: new mail on its thread, a date that was
further off at the hold coming two days away, or the owner's own work on it
(a note, a draft, an answer, Ask, Later), which ends the hold for good
(ledger.py unhold, or the status the choice sets). The briefing asks the
same predicate, so the two agree.

A room for a new project: where the install opens rooms, a project made in
the last days with no room (room_offers.offers) is an item of kind `room`
on the list, "New project", its name and "Open a room for it?", with Open
a room and Not now (home_items). The owner's Not now is kept in Home's own
store for good (rooms_not_now).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

log = logging.getLogger("chat.web.home")

try:
    import brand as _brand
    import briefing_sections as _sections
    import home_insight as _insight
    import sky as _sky
    import urgency as _u
except ModuleNotFoundError:  # imported as preprocessor.home_screen
    from preprocessor import brand as _brand
    from preprocessor import briefing_sections as _sections
    from preprocessor import home_insight as _insight
    from preprocessor import sky as _sky
    from preprocessor import urgency as _u

# How the greeting sounds (Settings, Home): breezy and dry use the owner's
# own model where one is set up; facts is always the plain line.
TONES = ("breezy", "dry", "facts")
DEFAULT_TONE = "breezy"
# How hard the line pushes (Settings, Home, `home.push`): gentle, plain or
# push. It changes the words only, never the fact; plain reads as the facts
# tone (home_insight.lines, greeting_prompt).
LEVELS = _insight.LEVELS
DEFAULT_LEVEL = _insight.DEFAULT_LEVEL
# What happens to the briefing on the web chat: it posts in Ask Tacitus and
# Home keeps a copy ("both", the default: chat comes first), Home alone
# shows it ("home"), or it only posts ("post").
BRIEFING_PLACES = ("both", "home", "post")
DEFAULT_BRIEFING = "both"
# Where a card a conversation asked for goes (Settings, Home, Where you
# answer; the web block's `home.cards`): "thread", in that conversation
# under the reply with Home's item linking to it, or "dm", in Home's item
# itself with the bot's pointer in the conversation.
# WebFrontend.cards_in_thread reads the same rule.
CARD_PLACES = ("thread", "dm")
DEFAULT_CARDS = "thread"
# The item registry (item_registry.py): "off" runs nothing; "shadow" builds
# the items on Home's tick and logs where Home's lists disagree, showing
# nothing. Set in the web block's `home` by hand; Settings keeps it.
REGISTRY_MODES = ("off", "shadow")
DEFAULT_REGISTRY = "off"
# The commute (commute.py): "off" runs nothing but the once-a-day sweep of
# a text an earlier morning made; "shadow" picks the work once a morning
# and logs it hashed; "on" also keeps the day's batches, makes their texts
# ahead (a document's reading first) and draws the commute card. Set in the web
# block's `home` by hand, read again at each use (Home.commute_mode), so a
# change needs no restart; Settings keeps it.
COMMUTE_MODES = ("off", "shadow", "on")
DEFAULT_COMMUTE = "off"
# Home's store record of what the work record last kept of Home's lists
# (Home._record_shown).
SHOWN_STATE = "work-shown"
# Home's store record of last week's closing line and, beside it under
# "checks", the reply check's line (Home.week_line).
WEEK_STATE = "closure-week"
# Home's store record of the insights the owner saw ({"said": [[day, key,
# kind, at], ...]}, home_insight.fresh and noted), and how often the
# insights' history is read from the ledger at most.
INSIGHT_STATE = "insight-said"
HISTORY_EVERY_S = 300
# The agents whose report Home carries, and how Home names each.
REPORTS = {"morning-briefing": "This morning's briefing", "afternoon-catchup": "This afternoon's update"}
REPORT_PUSH = {"morning-briefing": "Your morning is ready.",
               "afternoon-catchup": "Your afternoon update is ready."}
REPORT_MAX = 40_000
# A payload newer than this is served again as it is.
FRESH_S = 20.0
# One list: an item's mail, read when it opens, is read again after this
# long; at most this many threads are kept.
MAIL_FRESH_S = 300.0
MAIL_KEPT = 40
# A check-in this long after the last one starts a new visit: "since you
# last checked in" counts from the visit before.
VISIT_GAP_S = 30 * 60
# The greeting: the longest line kept, the model's wait, and how often the
# model is asked at most.
GREETING_MAX = 120
GREETING_TIMEOUT_S = 25
GREETING_EVERY_S = 300
PURPOSE = "chat-home"
# Rough minutes per item, for "that is enough for ...": a tap, a reply, a
# task from the briefing's list, a room for a new project. The defaults of
# the `home.minutes.<kind>` settings (_mins), which the owner's record is
# to teach.
MINUTES = {"request": 2, "reply": 10, "item": 20, "question": 3, "proposal": 2, "room": 1}
# After work (docs/webchat.md, Home, After work): when the owner's work day
# ends and when the next begins ("HH:MM" on his home clock). None reads
# them from his working hours: the wh windows on the EA-Managed calendar
# the briefing carries (`work_hours`, the solver's own read), else
# Outlook's working hours (`working_hours`). The defaults of the
# `home.day_ends` and `home.day_starts` settings.
DAY_ENDS = None
DAY_STARTS = None
# The most minutes an item may take to stay on the short list after work:
# a tap or a short answer (MINUTES' request, proposal and question), not a
# reply. The default of the `home.evening_minutes` setting.
EVENING_MINUTES = 5
# What comes next for an item of each kind, in the item registry's words
# (item_registry.STEPS): a check that it is done, a short answer, a reply
# to write, a piece of work. A request's step is its card's (CARD_STEP):
# one draft, one event or one invite is a look and a tap; a card kind not
# named there takes reading (several drafts, a site to publish, a form).
KIND_STEP = {"proposal": "check_done", "which": "answer", "question": "answer", "conversation": "answer",
             "reply": "reply", "item": "do", "letter": "do", "case": "do", "room": "confirm"}
CARD_STEP = {"send": "confirm", "schedule": "confirm", "event": "confirm", "event_update": "confirm",
             "event_delete": "confirm", "invite": "confirm", "room": "confirm",
             "close": "check_done", "closed": "check_done", "replies": "reply"}
# The steps a small moment away from the desk holds: a tap, a look and a
# tap, a one-line answer.
EVENING_STEPS = frozenset({"confirm", "check_done", "answer"})
# How far ahead Home looks for the next work day.
WORKDAY_AHEAD = 21
# A gap this long is said as "nothing until", not as a count of minutes.
LONG_GAP_MIN = 180
# Meetings with less than this between them are one busy stretch: the
# next gap is the free time after it, never "0 minutes before your 12:00".
SHORT_GAP_MIN = 10
# The most items each list carries: the defaults of the `home.left_max`,
# `home.done_max` and `home.since_max` settings (_setting).
LEFT_MAX = 30
DONE_MAX = 40
SINCE_MAX = 6
# All-day blocks: words that make a day a vacation or a trip
# (scheduling_engine's hard all-day blocks, split by what they mean here).
VACATION_WORDS = ("vacation", "holiday", "pto", "out of office", "ooo", "time off", "day off", "leave")
TRAVEL_WORDS = ("travel", "trip", "flight", "conference", "retreat", "away", "offsite", "workshop")
# Closures that are the owner's own doing; anything else Tacitus did.
OWNER_SIGNALS = frozenset({
    "user_stated", "user_confirmed", "user_dashboard", "user_handled", "user_sent_myself",
    "user_feedback", "user_archived", "user_replied_outlook", "user_replied", "linked_send",
    "send_reply_row", "meeting_response_sent", "replied_and_archived", "replied_with_document",
    "replied_to_new_ask"})
# A request card kind that is a draft Tacitus made.
DRAFT_KINDS = frozenset({"send", "bulk", "schedule"})
_NUM_RE = re.compile(r"\d+")
_SHORTCODE_RE = re.compile(r":[a-z0-9_+-]+:")
_MARK_RE = re.compile(r"[*_`~]+")
# card_text.CUT_MARK at a text's end (card_text is botcore's; the pattern is its CUT_RE).
_CUT_RE = re.compile(r"\s*\[cut: \d+ more characters\]$")


# ── small helpers ────────────────────────────────────────────────────

def _plain(text: Any, limit: int = 120) -> str:
    """A record's text on one line, without emoji shortcodes or marks, cut on
    a word. A card's cut marker (a value cut upstream) ends it with an
    ellipsis instead: a person never reads the marker."""
    raw = str(text or "").rstrip()
    cut_up = _CUT_RE.search(raw)
    if cut_up:  # the cut upstream fell anywhere: the last word may be part of one
        raw = raw[:cut_up.start()].rstrip()
        raw = raw[:raw.rfind(" ")] if " " in raw else raw
    t = _MARK_RE.sub("", _SHORTCODE_RE.sub("", raw))
    t = " ".join(t.split()).strip(" -:")
    if cut_up and len(t) < limit:
        return t.rstrip(" ,;:-") + "…"
    if len(t) <= limit:
        return t
    cut = t[:limit - 1]
    if " " in cut:
        cut = cut[:cut.rfind(" ")]
    return cut.rstrip(" ,;:-") + "…"


def _n(count: int, one: str, many: str = "") -> str:
    """"1 reply", "3 replies"."""
    return f"{count} {one if count == 1 else (many or one + 's')}"


def _ts(value: Any) -> float | None:
    """A Unix time from a number or an ISO text ("Z", an offset, or none,
    which reads as UTC); None when there is none."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value) if value > 0 else None
    raw = str(value or "").strip()
    if not raw:
        return None
    m = re.match(r"(\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?)?)(?:\.\d+)?(Z|[+-]\d{2}:?\d{2})?$", raw)
    if not m:
        return None
    try:
        dt = datetime.fromisoformat(m.group(1).replace(" ", "T"))
    except ValueError:
        return None
    if m.group(2) and m.group(2) != "Z":
        off = m.group(2) if ":" in m.group(2) else m.group(2)[:3] + ":" + m.group(2)[3:]
        dt = datetime.fromisoformat(dt.isoformat() + off)
    elif dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _event_time(part: Any) -> float | None:
    """An event's start or end ({"dateTime", "timeZone"}, Graph's shape:
    UTC wall clock with no offset when the zone says UTC)."""
    if not isinstance(part, dict):
        return _ts(part)
    raw = str(part.get("dateTime") or "")
    zone = str(part.get("timeZone") or "UTC")
    if not raw:
        return None
    if re.search(r"(Z|[+-]\d{2}:?\d{2})$", raw) or zone.upper() == "UTC":
        return _ts(raw)
    try:
        dt = datetime.fromisoformat(raw[:19]).replace(tzinfo=ZoneInfo(zone))
    except (ValueError, KeyError, Exception):
        return _ts(raw)
    return dt.timestamp()


def clock(ts: float, zone: ZoneInfo) -> str:
    """"2:00", "9:30": the hour as people say it."""
    dt = datetime.fromtimestamp(ts, zone)
    return f"{(dt.hour % 12) or 12}:{dt.minute:02d}"


def _day_name(d: date, today: date) -> str:
    if d == today:
        return "today"
    if d == today + timedelta(days=1):
        return "tomorrow"
    if (d - today).days < 7:
        return d.strftime("%A")
    return f"{d.strftime('%B')} {d.day}"


# ── the sources a payload is built from ─────────────────────────────

@dataclass
class Sources:
    """Everything one Home is built from. `Home.sources()` reads the live
    ones; a test builds one by hand."""
    now: float
    zone: ZoneInfo
    device_zone: str = ""
    briefing: dict = field(default_factory=dict)
    requests: dict = field(default_factory=dict)
    replies: list = field(default_factory=list)
    open_ids: set | None = None
    # The open rows by id as the lanes read them (with `owner_said`, the
    # owner's word on the thread); None where they were not read.
    rows: dict | None = None
    closed: list = field(default_factory=list)
    travel: dict = field(default_factory=dict)
    # The sky's settings, the trip's place and the weather kept on
    # disk (sky.read); empty: no tile.
    sky: dict = field(default_factory=dict)
    # The commute card as commute.card draws it (Home.payload, with the
    # web block's `home.commute` "on"); empty: no card.
    commute: dict = field(default_factory=dict)
    light: str = ""
    # The red light's problem in the light's own words (its title, or how
    # many), and whether it leaves Home out of date (status_light.STALE_HOME).
    light_what: str = ""
    light_stale: bool = False
    reports: list = field(default_factory=list)
    checkin: dict = field(default_factory=dict)
    recent: list = field(default_factory=list)
    tone: str = DEFAULT_TONE
    # The push level (LEVELS): the words of an insight and the model's push.
    level: str = DEFAULT_LEVEL
    dm: str = "dm"
    # The refs of the items a choice on Home took off the list while its
    # undo window runs (home_items.Acts): left out of the payload.
    hidden: set = field(default_factory=set)
    # One list (WebFrontend.one_list): Home is the one place to act. A close
    # proposal is an item of its own, a request that stands for one row
    # takes that row's item's place (and its ref), and a conversation that
    # needs the owner (what Needs you listed) is an item too.
    one_list: bool = False
    # One list: the conversations whose state is needs_you (WebStore.needs),
    # each with the ledger ids and mail conversations it names (`_ids`,
    # `_convs`: thread_state.link_keys and the items' own conversations)
    # and its room's name (`_room`).
    conversations: list = field(default_factory=list)
    # The reply turns Home started, by ledger id (the bot's hook,
    # Hooks.turns): {"state": "writing"} while one runs, {"state":
    # "failed", "why"} when it wrote no reply.
    turns: dict = field(default_factory=dict)
    # One list: the owner's notes on items and the turn each started (the
    # bot's hook, Hooks.notes), newest first: {"ref", "key", "lid",
    # "conv", "case", "state" (working, answered, drafted, failed),
    # "asked", "said", "at", "route", "card"?}. note_of() finds an item's.
    notes: list = field(default_factory=list)
    # One list: the drafts sent in the last day and a half (the bot's hook,
    # Hooks.sent): {"rows" (the rows the draft named or its item's turn
    # bound), "at"}. A row a send moved on but left open says so (_after).
    sent: list = field(default_factory=list)
    # What build() listed, before the app's copy (_public): "left" (what is
    # left, travel's own included), "held" (what the owner holds), "done",
    # and "hidden" (the items a choice took off while its undo runs). The
    # item registry's shadow compares them (Home.tick, item_registry).
    # "shown" (Left for you as the app draws it) and "away" (what travel
    # holds) are what the work record keeps (Home._record_shown), with
    # "morning" (what the evening holds), "mode" and "shape".
    listed: dict = field(default_factory=dict)
    # After work (Settings, Home): the short list once the work day is
    # over (Home.settings' `evening`; off where a test builds Sources by
    # hand), and the evening this device asked to see whole (the `full`
    # it sent: the evening's key, workday()).
    evening: bool = False
    full: str = ""
    # A room for a new project (room_offers): the projects made in its
    # window as room_offers.recent reads them (only where the install opens
    # rooms), and the ones the owner said Not now to, from Home's store
    # ({project id: when}).
    projects: list = field(default_factory=list)
    room_not_now: dict = field(default_factory=dict)
    # The greeting's leads the owner saw on an earlier visit today (their
    # lead_key; Home._seen): the greeting says something else where it can.
    seen: list = field(default_factory=list)
    # Last week's closing line (closure_scorecard.week_line: {"week",
    # "line", "finished", ...}), read only on a visit that follows one from
    # before this week began (Home.week_line); empty: no line.
    week: dict = field(default_factory=dict)
    # Still open (item_change): the record of what Home and the briefing
    # showed ({"items": {key: {"first", ...}}}) and the times of the ledger
    # events that are work on each open row. None: not read (a test that
    # builds Sources by hand), and nothing is Still open.
    showings: dict | None = None
    events: dict | None = None
    # The insights (home_insight): the ledger's history as Home last read it
    # (None: not read, and no insight), Home's record of the insights the
    # owner saw, and each insight lead's fact key, by its lead_key, filled
    # by leads() for build() and Home._saw.
    history: Any = None
    insight_said: list = field(default_factory=list)
    insight_keys: dict = field(default_factory=dict)


def _today(src: Sources) -> date:
    """Today on the home clock: the day of the ledger's dates, the
    briefing's day and travel mode's rules."""
    return datetime.fromtimestamp(src.now, src.zone).date()


def _travel_zone(src: Sources) -> str:
    """Travel mode's zone while it is on (quiet_hours: enabled, with a zone,
    its `until` not past), else ""."""
    tm = src.travel or {}
    if not (tm.get("enabled") and tm.get("timezone")):
        return ""
    until = str(tm.get("until") or "")
    try:
        if until and date.fromisoformat(until) < _today(src):
            return ""
    except ValueError:
        pass
    return str(tm["timezone"])


def here(src: Sources) -> ZoneInfo:
    """The one clock of Home's words and of the owner's day: the zone he is
    in. The device's, which the app sends (_valid_zone); else travel mode's
    while it is on; else home. The part of the day, today and tomorrow, the
    work day (his working hours as local hours there), tonight and the
    moment a view goes out of date all read it; the ledger's dates, the
    briefing's day and travel mode's own list rules keep the home clock."""
    for name in (src.device_zone, _travel_zone(src)):
        if name and _valid_zone(name):
            return ZoneInfo(name)
    return src.zone


def _day(src: Sources) -> date:
    """Today where the owner is (here)."""
    return datetime.fromtimestamp(src.now, here(src)).date()


def _local_day(ts: float | None, zone: ZoneInfo) -> date | None:
    return datetime.fromtimestamp(ts, zone).date() if ts else None


def week_began(src: Sources) -> float:
    """When this week began on the home clock (Monday at midnight): the
    weeks of the closure scorecard."""
    d = _today(src)
    return datetime.combine(d - timedelta(days=d.weekday()), datetime.min.time(), src.zone).timestamp()


# ── the calendar ─────────────────────────────────────────────────────

def events(src: Sources) -> list[dict]:
    """Today's and tomorrow's events from the briefing, on the owner's
    clock: {"title", "start", "end", "all_day", "show", "day"} sorted by
    start. An event the owner declined or that is cancelled is left out.
    The briefing's own split into today and tomorrow is not trusted (it
    may be yesterday's): each event's own start says its day."""
    b = src.briefing or {}
    out, seen, zone = [], set(), here(src)
    for e in list(b.get("todays_events") or []) + list(b.get("tomorrows_events") or []):
        if not isinstance(e, dict) or e.get("isCancelled"):
            continue
        status = str(((e.get("responseStatus") or {}).get("response")) or "").lower()
        if status == "declined":
            continue
        all_day = bool(e.get("isAllDay"))
        if all_day:
            d0 = str((e.get("start") or {}).get("dateTime") or "")[:10]
            d1 = str((e.get("end") or {}).get("dateTime") or "")[:10]
            try:
                first = date.fromisoformat(d0)
                last = date.fromisoformat(d1) - timedelta(days=1) if d1 else first
            except ValueError:
                continue
            start = datetime.combine(first, datetime.min.time(), src.zone).timestamp()
            end = datetime.combine(max(first, last) + timedelta(days=1), datetime.min.time(),
                                   src.zone).timestamp()
        else:
            start, end = _event_time(e.get("start")), _event_time(e.get("end"))
            if start is None:
                continue
            end = end or start + 1800
        key = (str(e.get("id") or ""), start)
        if key in seen:
            continue
        seen.add(key)
        out.append({"title": _plain(e.get("subject"), 80) or "Busy", "start": start, "end": end,
                    "all_day": all_day, "show": str(e.get("showAs") or "").lower(),
                    "day": first.isoformat() if all_day else _local_day(start, zone).isoformat()})
    out.sort(key=lambda x: (x["start"], not x["all_day"]))
    return out


def _block_kind(ev: dict) -> str:
    """"vacation", "travel" or "" for an all-day event."""
    if not ev["all_day"]:
        return ""
    words = ev["title"].lower()
    if any(re.search(rf"\b{re.escape(w)}\b", words) for w in TRAVEL_WORDS):
        return "travel"
    if any(re.search(rf"\b{re.escape(w)}\b", words) for w in VACATION_WORDS):
        return "vacation"
    if ev["show"] in ("oof", "outofoffice"):
        return "vacation"
    return ""


def _offset(zone_name: str, now: float) -> float | None:
    try:
        return datetime.fromtimestamp(now, ZoneInfo(zone_name)).utcoffset().total_seconds()
    except Exception:
        return None


def mode(src: Sources, evs: list[dict]) -> dict:
    """Where the owner is today: {"kind": "normal" | "travel" | "vacation",
    "until": "YYYY-MM-DD" or "", "why": "calendar" | "travel mode" |
    "time zone"}. A vacation or out-of-office block on today's calendar
    makes a vacation; a trip or conference block, travel mode
    (quiet_hours), or a device whose clock is in another time zone than
    home makes travel."""
    today = _today(src)
    blocks = [(e, _block_kind(e)) for e in evs if e["all_day"]
              and _local_day(e["start"], src.zone) <= today < _local_day(e["end"] - 1, src.zone) + timedelta(days=1)]
    for want in ("vacation", "travel"):
        hit = [e for e, k in blocks if k == want]
        if hit:
            last = max(_local_day(e["end"] - 1, src.zone) for e in hit)
            return {"kind": want, "until": last.isoformat() if last > today else "", "why": "calendar"}
    if _travel_zone(src):
        until = str((src.travel or {}).get("until") or "")
        return {"kind": "travel", "until": until if until and until > today.isoformat() else "",
                "why": "travel mode"}
    if src.device_zone:
        here, home = _offset(src.device_zone, src.now), src.zone.utcoffset(datetime.fromtimestamp(src.now, src.zone))
        if here is not None and home is not None and here != home.total_seconds():
            return {"kind": "travel", "until": "", "why": "time zone"}
    return {"kind": "normal", "until": "", "why": ""}


# ── the owner's work day, and after it ───────────────────────────────

def _minutes(text: Any) -> int | None:
    """"08:00" or Outlook's "17:30:00.0000000" as minutes after midnight;
    None for anything else."""
    m = re.match(r"\s*(\d{1,2}):(\d{2})", str(text or ""))
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        return None
    return int(m.group(1)) * 60 + int(m.group(2))


def work_hours(src: Sources) -> tuple[str, Callable[[date], list]] | None:
    """Where Home reads the owner's working hours, and a day's windows by
    it, [(start, end)] in minutes on his home clock ([] for a day he does
    not work): "calendar", the wh windows on the EA-Managed calendar the
    briefing carries (`work_hours`, the solver's own read; a day past its
    span takes the windows of the same weekday inside it), else "outlook",
    Outlook's working hours (`working_hours`: its days of the week, its
    start and end); None with neither."""
    b = src.briefing or {}
    wh = b.get("work_hours")
    if isinstance(wh, dict) and isinstance(wh.get("days"), dict) and wh["days"]:
        days: dict = {}
        for k, wins in wh["days"].items():
            try:
                d = date.fromisoformat(str(k)[:10])
            except ValueError:
                continue
            got = [(_minutes(w[0]), _minutes(w[1])) for w in wins or [] if isinstance(w, (list, tuple)) and len(w) == 2]
            days[d] = [(a, z) for a, z in got if a is not None and z is not None and z > a]
        try:
            lo, hi = date.fromisoformat(str(wh.get("from"))[:10]), date.fromisoformat(str(wh.get("to"))[:10])
        except ValueError:
            lo, hi = (min(days), max(days)) if days else (_day(src), _day(src))
        weekly: dict = {}
        d = lo
        while d <= hi:
            weekly[d.weekday()] = days.get(d, [])
            d += timedelta(days=1)
        return "calendar", lambda d: days.get(d, []) if lo <= d <= hi else weekly.get(d.weekday(), [])
    ow = b.get("working_hours")
    if isinstance(ow, dict):
        names = {str(x).strip().lower() for x in ow.get("daysOfWeek") or []}
        a, z = _minutes(ow.get("startTime")), _minutes(ow.get("endTime"))
        if names and a is not None and z is not None and z > a:
            return "outlook", lambda d: [(a, z)] if d.strftime("%A").lower() in names else []
    return None


def _clock_setting(key: str, default) -> int | None:
    """A time-of-day setting ("17:30", or None) as minutes after midnight."""
    value = _setting(key, default)
    return _minutes(value) if value else None


def workday(src: Sources, evs: list[dict]) -> dict | None:
    """The owner's work day around now, on his home clock: {"in": now is
    inside today's work day, "ends": when today's ends (None on a day off),
    "next": when the next one begins after now (None when none begins in
    WORKDAY_AHEAD days), "how": where the hours came from}. A day's work
    day runs from the start of its first window (work_hours) to the end of
    its last; the `home.day_starts` and `home.day_ends` settings take their
    place where he set them. A day a vacation or holiday block on the
    calendar covers (mode's own blocks) is a day off. With no working hours
    to read, the two settings make every day a work day; with neither,
    None: Home does not know his day, and keeps its one shape."""
    got = work_hours(src)
    starts, ends = _clock_setting("home.day_starts", DAY_STARTS), _clock_setting("home.day_ends", DAY_ENDS)
    if got is None:
        if starts is None or ends is None:
            return None
        got = ("settings", lambda d: [(starts, ends)])
    how, windows = got
    off = [e for e in evs if e["all_day"] and _block_kind(e) == "vacation"]
    zone = here(src)

    def at(d: date, mins: int) -> float:
        return datetime.combine(d, datetime.min.time(), zone).timestamp() + mins * 60

    def bounds(d: date) -> tuple[float, float] | None:
        if any(_local_day(e["start"], src.zone) <= d <= _local_day(e["end"] - 1, src.zone) for e in off):
            return None
        wins = windows(d)
        if not wins:
            return None
        a = starts if starts is not None else min(w[0] for w in wins)
        z = ends if ends is not None else max(w[1] for w in wins)
        return (at(d, a), at(d, z)) if z > a else None

    today, now = _day(src), src.now
    mine = bounds(today)
    nxt = None
    for i in range(WORKDAY_AHEAD + 1):
        b = bounds(today + timedelta(days=i))
        if b and b[0] > now:
            nxt = b[0]
            break
    return {"in": bool(mine and mine[0] <= now < mine[1]), "ends": mine[1] if mine else None, "next": nxt,
            "how": how}


def _back(nxt: float | None, src: Sources) -> str:
    """When what the evening holds comes back, as the words after "waits":
    "until 8:00" when the work day begins later this morning, "for the
    morning" within a day, "for Monday morning" within a week, else "until
    December 14"."""
    if nxt is None:
        return "for later"
    zone = here(src)
    dt = datetime.fromtimestamp(nxt, zone)
    part = "morning" if dt.hour < 12 else "afternoon"
    days = (dt.date() - _day(src)).days
    if days == 0 and part_of_day(src) in ("morning", "afternoon"):
        return f"until {clock(nxt, zone)}"
    if nxt - src.now <= 86400 and days <= 1:
        return f"for the {part}"
    if days < 7:
        return f"for {dt.strftime('%A')} {part}"
    return f"until {dt.strftime('%B')} {dt.day}"


def evening(src: Sources, md: dict, wd: dict | None) -> dict:
    """After work: {"on": False}, or, once the owner's work day is over (an
    evening, a weekend, a day off, the hours before his day begins), on a
    normal day or a trip and with the setting on: {"on": True, "full": this
    device asked for the whole list this evening, "key": the evening's own
    name (when the next work day begins), "when": "tonight" or "now",
    "back": when the rest comes back, "next"}. A vacation holds what can
    wait already, and keeps its own shape."""
    if not src.evening or wd is None or wd["in"] or md["kind"] not in ("normal", "travel"):
        return {"on": False}
    key = datetime.fromtimestamp(wd["next"], here(src)).strftime("%Y-%m-%dT%H:%M") if wd["next"] else "later"
    return {"on": True, "full": bool(src.full) and src.full == key, "key": key,
            "when": "tonight" if part_of_day(src) in ("evening", "night") else "now",
            "back": _back(wd["next"], src), "next": wd["next"]}


def step(x: dict) -> str:
    """The item's next step (KIND_STEP; a request's by its card, CARD_STEP)."""
    if x.get("kind") == "request":
        return CARD_STEP.get(str(x.get("_card") or ""), "do")
    return KIND_STEP.get(str(x.get("kind") or ""), "do")


def for_now(x: dict, nxt: float | None, ceiling: int) -> bool:
    """Whether the short list after work keeps the item: it cannot wait
    (on fire, overdue, or due before the next work day begins), whatever
    its size; or it is small, its next step a tap, a look or a short answer
    (EVENING_STEPS) and its minutes within the ceiling. A reply to write
    from nothing, a task, a letter and several drafts wait."""
    if x.get("fire") or x.get("urgency") == "overdue":
        return True
    if x.get("due") is not None and nxt is not None and x["due"] < nxt:
        return True
    return step(x) in EVENING_STEPS and int(x.get("mins") or 0) <= ceiling


def tomorrow(src: Sources, evs: list[dict], wd: dict | None, first: dict | None) -> dict | None:
    """What the next work day starts with, from code: {"head" (its day),
    "line", "says"}: the first event on its calendar where Home has that day's
    events (today's and tomorrow's), else when the day begins; and the top
    item the evening holds."""
    nxt = (wd or {}).get("next")
    if nxt is None:
        return None
    zone = here(src)
    today, d = _day(src), _local_day(nxt, zone)
    if d == today:
        head = "This morning" if datetime.fromtimestamp(nxt, zone).hour < 12 else "Later today"
    else:
        name = _day_name(d, today)
        head = name[:1].upper() + name[1:]
    ev = next((e for e in evs if not e["all_day"] and e["show"] != "free" and e["day"] == d.isoformat()
               and e["start"] > src.now), None)
    # the briefing carries the events of its own day and the next
    ran = _local_day(_ts((src.briefing or {}).get("generated_at")), src.zone) or today
    if ev:
        line = f"First on the calendar: {ev['title']} at {clock(ev['start'], zone)}."
        says = [["tomorrow_at", clock(ev["start"], zone)]]
    elif d <= ran + timedelta(days=1):
        line = f"Nothing on the calendar. Your day starts at {clock(nxt, zone)}."
        says = [["day_starts", clock(nxt, zone)]]
    else:
        line = f"Your day starts at {clock(nxt, zone)}."
        says = [["day_starts", clock(nxt, zone)]]
    if first:
        line += f" First on your list: {str(first.get('title') or '').rstrip('.')}."
    # what the line states, typed (card_says); build keeps it out of the payload
    return {"head": head, "line": line, "says": says}


# ── mail kept from hosted models ──────────────────────────────────────
# Home's payload goes to the browser and through the relay, and a
# conversation started from it goes to a hosted model. An item kept below
# Summary (keep_gate) is shown there in code's fixed words alone
# (keep_gate.kept_line, as the post shows it): at `local` its date and an
# Outlook link where the post had one, at `facts` also its sender and
# subject as the headers give them. Nothing else of it is in the payload:
# no line, no name, no project, no words to ask with. Every item Home
# lists carries its `keep_level` (mark_keep, from the live sources); when
# the keep check cannot run, every item from mail reads `local`.

def _keep():
    try:
        import keep_gate
    except ModuleNotFoundError:  # imported as preprocessor.home_screen
        from preprocessor import keep_gate
    return keep_gate


def is_kept(level) -> bool:
    return level in ("local", "facts")


def kept_title(level: str, *, day: str = "", who: str = "", subject: str = "", draft: bool = False) -> str:
    """A kept item's whole line (keep_gate.kept_line); the date-only line
    when it cannot be made."""
    try:
        return _keep().kept_line(level, day=day, who=who, subject=subject, draft=draft)
    except Exception:
        return "A kept message needs you. Open it in Outlook."


def kept_name() -> str:
    """A kept item where a list names it in a few words (So far today)."""
    try:
        return _keep().KEPT_NAME
    except Exception:
        return "A kept message"


_LINK_MARK = re.compile(r"<(https?://[^|>\s]+)\|([^>]*)>")


def _unlink(text: str) -> tuple[str, str]:
    """A post line's "<url|words>" as its words, and the url."""
    m = _LINK_MARK.search(text or "")
    if not m:
        return text or "", ""
    return text[:m.start()] + m.group(2) + text[m.end():], m.group(1)


def _mail_day(value, zone: ZoneInfo) -> str:
    """"Nov 17" on the owner's clock for a mail time; '' with none."""
    ts = _ts(value)
    if ts is None:
        return ""
    d = datetime.fromtimestamp(ts, zone)
    return f"{d.strftime('%b')} {d.day}"


def _from_mail(item: dict) -> bool:
    brief = item.get("thread_brief") if isinstance(item.get("thread_brief"), dict) else {}
    return bool(item.get("conversation_id") or item.get("source_message_id") or item.get("message_id")
                or brief.get("conversation_id"))


def mark_keep(src: Sources, levels=None) -> None:
    """Write `keep_level` on every item Home may list from mail: the replies
    owed, the open rows, the rows closed, each request (by the rows and the
    thread its card names) and each item of the post's own list. One shared
    check (keep_gate.levels, or `levels`, a stand-in); when it cannot run,
    every item from mail reads `local`. A level already written (the post's)
    stays when it is stricter."""
    rows = src.rows or {}
    pairs: list[tuple[dict, dict]] = []
    for r in src.replies or []:
        if isinstance(r, dict):
            pairs.append((r, r))
    for row in rows.values():
        pairs.append((row, row))
    for row in src.closed or []:
        if isinstance(row, dict):
            pairs.append((row, row))
    for r in list((src.requests or {}).get("waiting") or []) + list((src.requests or {}).get("done") or []):
        if not isinstance(r, dict):
            continue
        ids, convs = _card_keys(r.get("card"))
        row = next((rows[i] for i in ids if i in rows), None)
        check = dict(row or {})
        if convs:
            check["conversation_id"] = convs[0]
        if check:
            pairs.append((r, check))
    for rep_ in src.reports or []:
        for it in ((rep_.get("view") or {}).get("items") or []) if isinstance(rep_.get("view"), dict) else []:
            check = dict(rows.get(it.get("ledger_id")) or {})
            if it.get("conversation_id"):
                check["conversation_id"] = it["conversation_id"]
            if check:
                pairs.append((it, check))
    if not pairs:
        return
    try:
        kg = _keep()
        found = (levels or kg.levels)([c for _t, c in pairs], key=lambda i: str(id(i)))
        for target, check in pairs:
            level = found.get(str(id(check)), "local")
            mine = target.get("keep_level") or (target.get("kept") if is_kept(target.get("kept")) else "")
            target["keep_level"] = kg.stricter(level, mine) if mine else level
    except Exception as e:
        log.warning("home: the keep check could not run; mail items read local: %s", e)
        for target, check in pairs:
            if _from_mail(check):
                target["keep_level"] = "local"


# ── what is left ─────────────────────────────────────────────────────

def _card_keys(card: Any) -> tuple[list[str], list[str]]:
    try:
        import web_requests as _wr
    except ModuleNotFoundError:  # imported as preprocessor.home_screen
        from preprocessor import web_requests as _wr
    try:
        return _wr._keys(card)
    except Exception:
        return [], []


def _request_href(r: dict, dm: str) -> str:
    from urllib.parse import quote
    return f"#/{quote(str(r.get('channel') or dm), safe='')}/{quote(str(r.get('thread_key') or ''), safe='')}" \
           f"/{quote(str(r.get('id') or ''), safe='')}"


def _request_conversation(r: dict, dm: str) -> str:
    """The app address of the conversation a request's card came from (its
    `origin`) or lives in (a card a conversation asked for, `elsewhere`),
    for Today's Actions; "" for a card that only waits in the DM."""
    from urllib.parse import quote
    if r.get("elsewhere"):
        return _request_href(r, dm)
    at = r.get("origin") if isinstance(r.get("origin"), dict) else {}
    ch, tk = str(at.get("channel") or ""), str(at.get("thread_key") or "")
    return f"#/{quote(ch, safe='')}/{quote(tk, safe='')}" if ch and tk else ""


def _setting(key: str, default):
    """A setting's value in force (preferences.setting), or `default` when
    the store cannot be read."""
    try:
        try:
            import preferences
        except ModuleNotFoundError:  # imported as preprocessor.home_screen
            from preprocessor import preferences
        return preferences.setting(key, default).value
    except Exception:
        return default


def _mins(kind: str) -> int:
    """Rough minutes an item of this kind takes: the `home.minutes.<kind>`
    setting, else MINUTES."""
    return _setting(f"home.minutes.{kind}", MINUTES[kind])


def _reply_min_days() -> int:
    """The Replies ladder's first rung (ledger.reply_ladder): a reply
    counts on Home once it has waited this many days, so mail that came
    today does not swell what is left."""
    return _ledger().reply_ladder()["draft"]


def _fire(urgency: str, due: float | None, now: float) -> bool:
    """Cannot wait a day: overdue, or due within urgency.FIRE."""
    return _u.fire(urgency, due, now)


# What the post's sections are on Home: the label and whether its line is a
# question for the owner (its line after the item's name is the question),
# from the one map (briefing_sections.py).
VIEW_SECTIONS = _sections.home_view()
def _no_reply(row: dict | None) -> bool:
    """The owner said no reply goes out on this thread (owner_said, the
    draft gate's record): it is not his to do, and code asks him once."""
    said = (row or {}).get("owner_said")
    if not said:
        return False
    try:
        import draft_gate
    except ModuleNotFoundError:  # imported as preprocessor.home_screen
        from preprocessor import draft_gate
    try:
        return bool(draft_gate.no_reply_said(said))
    except Exception:
        return False


def _off_list(row: dict | None, today: date) -> bool:
    """Others owe it and nothing is asked of him before their date
    (ledger.waiting_off_list): off the do-list, as the post has it."""
    if not row:
        return False
    try:
        import ledger
    except ModuleNotFoundError:
        from preprocessor import ledger
    try:
        return bool(ledger.waiting_off_list(row, today))
    except Exception:
        return False


def views(src: Sources) -> list[dict]:
    """Today's lists the briefing runs kept for Home (the post's own items
    after the pre-send review), newest first; [] when no run kept one today
    (the Claude lane, the review off, a run from before)."""
    today = _today(src)
    out = [r for r in src.reports or [] if isinstance(r.get("view"), dict)
           and _local_day(float(r.get("at") or 0), src.zone) == today]
    return [r["view"] for r in sorted(out, key=lambda r: -float(r.get("at") or 0))]


def _due_at(day: str, zone: ZoneInfo) -> float | None:
    try:
        return datetime.combine(date.fromisoformat(day[:10]), datetime.max.time().replace(microsecond=0),
                                zone).timestamp()
    except (TypeError, ValueError):
        return None


def _urgency(due: float | None, now: float) -> str:
    """Home's urgency for a due moment (urgency.level, the horizon every
    surface shares)."""
    return _u.level(due or None, now, "home")


# The kinds of item Still open applies to by the change rule: a row's
# reply, question or to-do, and a request (a card in Action requests) for
# a row once its card is older than the item's first showing. A proposal
# is its close question, a case keeps its own dates (quiet_cases), a
# conversation its own wait (_conversations).
QUIET_KINDS = frozenset({"reply", "question", "item", "request"})


def seen_as(src: Sources, x: dict) -> str:
    """item_change.classify for one Home item: `new`, `changed:<why>`,
    `today` or `quiet`; `new` for a kind Still open does not apply to, or
    where the record was not read. A conversation is `quiet` once the
    assistant's question in it is past the wait (_conversations). A
    request is new while its card is newer than the item's first showing
    (`changed:card`); after that its row's change decides, as for the
    row's own item. A request with no row is always shown."""
    if x.get("kind") == "conversation":
        return "quiet" if x.get("_quiet") else "new"
    if src.showings is None or x.get("kind") not in QUIET_KINDS:
        return "new"
    lid, conv = str(x.get("_lid") or ""), str(x.get("_conv") or "")
    row = (src.rows or {}).get(lid) if lid else None
    if row is None:
        return "new"
    ic = _change()
    ent = ic.entry(src.showings, lid, conv)
    if x.get("kind") == "request" and ent:
        first = ic.utc(ent.get("first"))
        if first is None or float(x.get("_at") or 0) >= first.timestamp():
            return "changed:card"
    return ic.classify(ent, row, now=src.now, events=src.events, zone=src.zone, same_day=True)


def left(src: Sources) -> list[dict]:
    """What waits for the owner (_left_all), less what is Still open
    (still_open): an item shown on an earlier day, with no act and no change
    since. Each item keeps its verdict as `_seen` (seen_as)."""
    return [x for x in _left_all(src) if x.get("_seen") != "quiet"]


def still_open(src: Sources) -> list[dict]:
    """Still open (docs/webchat.md, Home, Still open): the items Home and the
    briefing showed before, with no act and no change since
    (item_change.changed): folded at the bottom of Home, each with its
    usual choices, back on the list once it changes (new mail on its
    thread, a ledger event, its date) or once a week."""
    return [x for x in _left_all(src) if x.get("_seen") == "quiet"]


def _left_all(src: Sources) -> list[dict]:
    """What waits for the owner, most urgent first, as the post has it.

    - The Action requests that wait for a tap (a decision the draft gate
      or the review made is one, with its answer buttons there).
    - The briefing's items: the post's own sections after its pre-send
      review where the run kept them for Home (views): what the review
      dropped, held or the audit set aside is never here, a held reply is
      its question, never a draft, and a rewritten line shows as rewritten.
      With no view, the briefing's ranking with the rules the post applies
      upstream: no row others owe before their date, no row merged into
      another, no thread the owner said gets no reply.
    - The replies owed a day or more (the ladder's first rung), less those threads:
      a reply an earlier run turned into a decision is that question; one
      it found needs none, or the owner said gets none, is not here; a kept
      thread shows its subject and the post's fixed words only.
    - A row the owner holds (ledger.is_held: his Not done, "still open,
      not now") is in none of these, nor is a conversation about it: it is
      on_hold()'s, folded at the bottom of Home. Once its hold ends (new
      mail, a date coming two days away, his own work on it) it is back here
      at once, whether or not today's briefing listed it (_returned).
    - A new project with no room, where the install opens rooms
      (_rooms_left): Open a room or Not now.

    Each is {"id", "kind", "label", "title", "detail", "urgency", "due",
    "fire", "mins", "href"?}: a request opens its block in Action requests;
    anything else opens in place with its choices, its Ask among them
    (home_items). A row or thread is listed once."""
    now, today = src.now, _today(src)
    rows = src.rows or {}
    out: list[dict] = []
    named_ids: set = set()
    named_convs: set = set()
    held = held_rows(src)
    held_convs = {str(r.get("conversation_id")) for r in held.values() if r.get("conversation_id")}
    # a part of an item the owner put off (Later, Not done) stays away with it
    led = _ledger()
    parted = {lid for lid, r in rows.items() if isinstance(r, dict) and r.get("parent_id")
              and led.group_put_off(r, rows, today)}

    def holds(lid: str, conv: str) -> bool:
        return bool(lid and (lid in held or lid in parted)) or bool(conv and conv in held_convs)

    def taken(lid: str, conv: str) -> bool:
        return bool(lid and lid in named_ids) or bool(conv and conv in named_convs)

    def take(lid: str, conv: str) -> None:
        if lid:
            named_ids.add(lid)
        if conv:
            named_convs.add(conv)
    # With one list, a request that stands for one row takes that row's
    # item's place once the list is built (its ref too, so an item the
    # owner opened, a reply being written, turns into its Send card).
    stand_ins: list[dict] = []
    for r in (src.requests or {}).get("waiting") or []:
        if not isinstance(r, dict):
            continue
        if r.get("working"):
            # A press Tacitus works on (a Send going out) is not listed, and it
            # holds its row's place: the row's own item must not come back
            # under the same ref in the seconds before the send closes it.
            ids, convs = _card_keys(r.get("card"))
            named_ids.update(ids)
            named_convs.update(convs)
            continue
        if not r.get("waiting", True):
            continue
        ids, convs = _card_keys(r.get("card"))
        # a Send card names its mail thread alone; a row card its row
        one = src.one_list and (len(ids) == 1 or (not ids and len(convs) == 1))
        if not one:
            named_ids.update(ids)
            named_convs.update(convs)
        due = _ts(r.get("at")) if r.get("why") in ("due", "starts", "expires") else None
        urgency = str(r.get("urgency") or "calm")
        base = {"id": f"request:{r.get('id')}", "kind": "request",
                "label": _plain(r.get("action"), 40) or "Request", "urgency": urgency, "due": due,
                "fire": _fire(urgency, due, now), "mins": _mins("request"), "href": _request_href(r, src.dm),
                "conversation": _request_conversation(r, src.dm),
                "_rid": str(r.get("id") or ""), "_lid": ids[0] if len(ids) == 1 else "", "_conv": convs[0] if convs else "",
                "_there": bool(r.get("elsewhere")),
                "_at": max(float(r.get("posted_at") or 0), float(r.get("updated_at") or 0)),
                "_card": str((r.get("card") if isinstance(r.get("card"), dict) else {}).get("kind") or "")}
        if is_kept(r.get("keep_level")):
            card = r.get("card") if isinstance(r.get("card"), dict) else {}
            it = {**base, "title": kept_title(r["keep_level"], subject=_plain(r.get("what"), 100),
                                              draft=card.get("kind") in DRAFT_KINDS),
                  "detail": "", "kept": r["keep_level"]}
        else:
            what = _plain(r.get("what") or r.get("text"), 120)
            detail = " · ".join(x for x in (_plain(r.get("who"), 80), _plain(r.get("when"), 60)) if x)
            it = {**base, "title": what or "A request", "detail": detail,
                  "project": _plain(r.get("project"), 60)}
        (stand_ins if one else out).append(it)
    if src.one_list:
        _proposals(out, src, taken, take)
    kept_views = views(src)
    gone_ids, gone_convs = set(), set()
    for v in kept_views:
        for g in v.get("gone") or []:
            if g.get("kind") == "held":
                continue  # a held reply is under the post's Answer needed as its question
            if g.get("ledger_id"):
                gone_ids.add(g["ledger_id"])
            if g.get("conversation_id"):
                gone_convs.add(g["conversation_id"])
    for v in kept_views:
        for it in v.get("items") or []:
            lid, conv = str(it.get("ledger_id") or ""), str(it.get("conversation_id") or "")
            if taken(lid, conv) or lid in gone_ids or (conv and conv in gone_convs) or holds(lid, conv):
                continue
            take(lid, conv)
            label, asks = VIEW_SECTIONS.get(it.get("section"), ("To do", False))
            due = _due_at(str(it.get("due") or ""), src.zone)
            urgency = "calm" if it.get("section") == "flex" else _urgency(due, now)
            level = it.get("keep_level") or (it.get("kept") if is_kept(it.get("kept")) else "")
            if is_kept(level):
                # the post's own fixed line where it made one, else the date-only line
                words, link = _unlink(str(it.get("line") or "")) if it.get("kept") else ("", "")
                out.append({"id": f"item:{lid or conv}", "kind": "question" if asks else "item",
                            "label": label, "title": _plain(words, 300) or kept_title(level), "detail": "",
                            "urgency": urgency, "due": due, "fire": _fire(urgency, due, now),
                            "mins": _mins("question" if asks else "item"), "kept": level,
                            **({"link": link} if link else {}), "_lid": lid, "_conv": conv})
                continue
            head = _plain(it.get("head"), 120)
            line = str(it.get("line") or "")
            rest = line[len(it.get("head") or ""):].lstrip(" :,") if line.startswith(it.get("head") or "\0") \
                else line
            rest = _plain(rest, 200)
            title, detail = (rest or head, head) if asks else (head or rest, rest)
            out.append({"id": f"item:{lid or conv or hashlib.sha1(line.encode()).hexdigest()[:10]}",
                        "kind": "question" if asks else "item", "label": label, "title": title or "An item",
                        "detail": detail if detail != title else "", "urgency": urgency, "due": due,
                        "fire": _fire(urgency, due, now), "mins": _mins("question" if asks else "item"),
                        "_lid": lid, "_conv": conv})
    first, soon_at = _reply_min_days(), _u.waited_days("home_reply")
    for e in src.replies or []:
        if not isinstance(e, dict):
            continue
        lid, conv = str(e.get("id") or ""), str(e.get("conversation_id") or "")
        if taken(lid, conv) or lid in gone_ids or (conv and conv in gone_convs) or holds(lid, conv):
            continue
        age = int(e.get("age_days") or 0)
        queued = e.get("queued") if isinstance(e.get("queued"), dict) else {}
        if age < first or queued.get("outcome") == "left" or _no_reply(e) or _no_reply(rows.get(lid)):
            continue
        take(lid, conv)
        urgency = "soon" if age >= soon_at else "calm"
        waited = f"Waiting {_n(age, 'day')}"
        level = e.get("keep_level") or ("facts" if e.get("kept") else "")
        if is_kept(level):
            out.append({"id": f"reply:{lid}", "kind": "reply", "label": "Reply owed",
                        "title": kept_title(level, day=_mail_day(e.get("since"), src.zone),
                                            who=_plain(e.get("from_name") or e.get("from"), 60),
                                            subject=_plain(e.get("subject"), 100)),
                        "detail": waited, "urgency": urgency, "due": None, "fire": False,
                        "mins": _mins("reply"), "kept": level, "_lid": lid, "_conv": conv})
            continue
        title = _plain(e.get("subject") or e.get("description"), 120) or "A reply"
        who = _plain(e.get("from_name") or e.get("from"), 60)
        if queued.get("outcome") == "decision" and queued.get("note"):
            out.append({"id": f"reply:{lid}", "kind": "question", "label": "Answer needed",
                        "title": _plain(queued["note"], 200), "detail": " · ".join(
                            x for x in (title, f"From {who}" if who else "", waited) if x),
                        "urgency": urgency, "due": None, "fire": False, "mins": _mins("question"),
                        "_lid": lid, "_conv": conv})
            continue
        out.append({"id": f"reply:{lid}", "kind": "reply", "label": "Reply owed", "title": title,
                    "detail": " · ".join(x for x in (f"From {who}" if who else "", waited) if x),
                    "urgency": urgency, "due": None, "fire": False, "mins": _mins("reply"),
                    "_lid": lid, "_conv": conv})
    if not kept_views:
        merged = {o.get("id") for o in (src.briefing or {}).get("open_obligations") or []
                  if isinstance(o, dict) and o.get("merged_into")}
        for t in (src.briefing or {}).get("today_top") or []:
            if not isinstance(t, dict):
                continue
            ref = str(t.get("ref") or "")
            row = rows.get(ref)
            if ref and (taken(ref, "") or (src.open_ids is not None and ref not in src.open_ids)
                        or ref in merged or _off_list(row, today) or _no_reply(row)
                        or holds(ref, str((row or {}).get("conversation_id") or ""))):
                continue
            title = _plain(t.get("title"), 120)
            if not title:
                continue
            m = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", str(t.get("title") or "") + " " + str(t.get("reason") or ""))
            due = _due_at(m.group(1), src.zone) if m else None
            urgency = _urgency(due, now)
            title = re.sub(r"^Due \d{4}-\d{2}-\d{2}:\s*", "", title)
            take(ref, str((row or {}).get("conversation_id") or ""))
            if is_kept((row or {}).get("keep_level")):
                brief = row.get("thread_brief") if isinstance(row.get("thread_brief"), dict) else {}
                out.append({"id": f"item:{ref}", "kind": "item", "label": "To do",
                            "title": kept_title(row["keep_level"], day=_mail_day(row.get("date_identified"), src.zone),
                                                who=_plain(row.get("from_name") or row.get("from_email"), 60),
                                                subject=_plain(brief.get("subject"), 100)),
                            "detail": "", "urgency": urgency, "due": due, "fire": _fire(urgency, due, now),
                            "mins": _mins("item"), "kept": row["keep_level"], "_lid": ref,
                            "_conv": str(row.get("conversation_id") or "")})
                continue
            out.append({"id": f"item:{ref or hashlib.sha1(title.encode()).hexdigest()[:10]}", "kind": "item",
                        "label": "To do", "title": title, "detail": _plain(t.get("reason"), 120),
                        "urgency": urgency, "due": due, "fire": _fire(urgency, due, now),
                        "mins": _mins("item"), "_lid": ref,
                        "_conv": str((row or {}).get("conversation_id") or "")})
    _returned(out, src, taken, take, gone_ids, gone_convs)
    for it in stand_ins:
        out = _stand_in(out, it)
    out = _cases_left(out, src)
    if src.one_list:
        _writing(out, src)
        _conversations(out, src, set(held), held_convs)
        _noted(out, src)
        _after(out, src)
    _rooms_left(out, src)
    _filed(out)
    rank = {"overdue": 0, "soon": 1, "calm": 2}
    kinds = {"request": 0, "proposal": 1, "which": 1, "question": 1, "room": 1, "reply": 2, "item": 3,
             "letter": 3, "case": 3, "conversation": 4}
    out.sort(key=lambda x: (bool(x.get("_stale")), rank.get(x["urgency"], 2), kinds[x["kind"]],
                            x["due"] or float("inf")))
    for x in out:
        x["_seen"] = seen_as(src, x)
    return out[:_setting("home.left_max", LEFT_MAX)]


def _filed(out: list[dict]) -> None:
    """Each item with no `project` gets the name of the project its row or
    its mail thread is filed under (web_requests._projects, as a request's
    block gets it), so a project's colour on Home narrows to it. A store
    that cannot be read names none."""
    want = [x for x in out if not x.get("project") and (x.get("_lid") or x.get("_conv"))]
    if not want:
        return
    try:
        try:
            import web_requests as _wr
        except ModuleNotFoundError:
            from preprocessor import web_requests as _wr
        by_row, by_conv = _wr._projects(sorted({str(x.get("_lid")) for x in want if x.get("_lid")}),
                                        sorted({str(x.get("_conv")) for x in want if x.get("_conv")}), None)
    except Exception as e:
        log.debug("home: no projects for the items: %s", e)
        return
    for x in want:
        name = by_row.get(str(x.get("_lid") or "")) or by_conv.get(str(x.get("_conv") or ""))
        if name:
            x["project"] = _plain(name, 60)


# The longest project name a room's offer shows, cut on a word.
ROOM_NAME_MAX = 60


def _rooms_left(out: list[dict], src: Sources) -> None:
    """Each new project with no room that Home asks about
    (room_offers.offers: active, a project and not an area or a goal, made
    in the offer's window, not one the owner said Not now to) is an item of
    kind `room`: "New project", its name, "Open a room for it?", with Open
    a room and Not now (home_items). Only where Home read the projects,
    which it does only where the install opens rooms."""
    if not src.projects:
        return
    for p in _room_offers().offers(src.projects, src.room_not_now, src.now):
        out.append({"id": f"room:{p['id']}", "kind": "room", "label": "New project",
                    "title": _plain(p["name"], ROOM_NAME_MAX) or p["id"], "detail": "Open a room for it?",
                    "urgency": "calm", "due": None, "fire": False, "mins": _mins("room"), "_project": p["id"],
                    "_made": p["created"]})


def _proposals(out: list[dict], src: Sources, taken, take) -> None:
    """One list: each open row Tacitus proposes to close (its
    `close_proposal`, as `ledger.py proposals` lists them) is an item of
    kind `proposal`, "Looks done", answered with Done or Not done in place
    of the close card. It takes its row and thread from the other parts."""
    rows = src.rows or {}
    found = [(lid, row) for lid, row in rows.items()
             if isinstance(row, dict) and isinstance(row.get("close_proposal"), dict)
             and str(row.get("status") or "open") in ("open", "snoozed", "follow_up")
             and not row.get("source")]
    found.sort(key=lambda kv: str(kv[1]["close_proposal"].get("first_at") or kv[1]["close_proposal"].get("at") or ""))
    for lid, row in found:
        conv = str(row.get("conversation_id") or "")
        if taken(lid, conv):
            continue
        take(lid, conv)
        base = {"id": f"proposal:{lid}", "kind": "proposal", "label": "Looks done", "urgency": "calm",
                "due": None, "fire": False, "mins": _mins("proposal"), "_lid": lid, "_conv": conv}
        if is_kept(row.get("keep_level")):
            brief = row.get("thread_brief") if isinstance(row.get("thread_brief"), dict) else {}
            out.append({**base, "title": kept_title(row["keep_level"], day=_mail_day(row.get("date_identified"), src.zone),
                                                    who=_plain(row.get("from_name") or row.get("from_email"), 60),
                                                    subject=_plain(brief.get("subject"), 100)),
                        "detail": "", "kept": row["keep_level"]})
            continue
        out.append({**base, "title": _plain(row.get("description"), 120) or "An item",
                    "detail": _plain(row["close_proposal"].get("why"), 160)})


# ── what the owner holds: "Open, not now" ────────────────────────────

# The most lines "Open, not now" carries (the `home.held_max` setting's
# default).
HELD_MAX = 60


def _ledger():
    try:
        import ledger
    except ModuleNotFoundError:  # imported as preprocessor.home_screen
        from preprocessor import ledger
    return ledger


def held_rows(src: Sources) -> dict:
    """The open rows the owner holds now (ledger.is_held on his own date:
    his Not done, "still open, not now"), by id; never a plugin's row."""
    led, today = _ledger(), _today(src)
    return {lid: row for lid, row in (src.rows or {}).items()
            if lid and isinstance(row, dict) and not row.get("source") and led.is_held(row, today)}


def _row_item(src: Sources, lid: str, row: dict) -> dict:
    """A list item made from the row alone: what the replies or the
    briefing would call it (a reply owed, its question, a to-do), under
    their ref, so it keeps its place as it moves between "Open, not now"
    and the list. A kept row has keep_gate's fixed words."""
    led, now = _ledger(), src.now
    conv = str(row.get("conversation_id") or "")
    brief = row.get("thread_brief") if isinstance(row.get("thread_brief"), dict) else {}
    queued = row.get("reply_queue") if isinstance(row.get("reply_queue"), dict) else {}
    owes = led.reply_owed(row)
    asks = owes and queued.get("outcome") == "decision" and bool(queued.get("note")) \
        and queued.get("inbound") == led.reply_target(row)["since"]
    kind = "question" if asks else "reply" if owes else "item"
    day = led.row_date(row)
    due = _due_at(day, src.zone) if day else None
    urgency = _urgency(due, now)
    who = _plain(row.get("from_name") or row.get("from_email"), 60)
    base = {"id": f"{'reply' if owes else 'item'}:{lid}", "kind": kind,
            "label": {"question": "Answer needed", "reply": "Reply owed", "item": "To do"}[kind],
            "urgency": urgency, "due": due, "fire": _fire(urgency, due, now), "mins": _mins(kind),
            "_lid": lid, "_conv": conv}
    level = row.get("keep_level")
    if is_kept(level):
        return {**base, "title": kept_title(level, day=_mail_day(row.get("kept_received") or row.get("date_identified"),
                                                                  src.zone),
                                            who=who, subject=_plain(brief.get("subject"), 100)),
                "detail": "", "kept": level}
    if asks:
        title = _plain(queued["note"], 200)
        detail = " · ".join(x for x in (_plain(brief.get("subject"), 120), f"From {who}" if who else "") if x)
    elif owes:
        title, detail = _plain(brief.get("subject") or row.get("description"), 120), f"From {who}" if who else ""
    else:
        title, detail = _plain(row.get("description"), 120), ""
    return {**base, "title": title or "An item", "detail": detail if detail != title else ""}


def on_hold(src: Sources) -> list[dict]:
    """The rows the owner holds ("Open, not now", folded at the bottom of
    Home), the one he set aside last first, one line per thread, HELD_MAX
    at most. Each is made from its row alone (_row_item) in code: no model
    reads anything for the list. A tap unfolds one in place with its usual
    choices (home_items), and working on it ends the hold. `_held` is when
    he set it aside."""
    led = _ledger()
    rows = sorted(held_rows(src).items(), key=lambda kv: str(led.hold_of(kv[1]).get("at") or ""), reverse=True)
    out: list[dict] = []
    convs: set = set()
    for lid, row in rows:
        conv = str(row.get("conversation_id") or "")
        if conv and conv in convs:
            continue
        convs.add(conv)
        out.append({**_row_item(src, lid, row), "_held": str(led.hold_of(row).get("at") or "")})
    return out[:_setting("home.held_max", HELD_MAX)]


# Find or ask: how far back a closed row is found, the most of them read,
# and how long one reading of the rows serves the words the owner types.
FIND_CLOSED_DAYS = 60
FIND_CLOSED_MAX = 300
FIND_FRESH_S = 30.0


def _closed_for_find(now: float) -> list[dict]:
    """The owner's rows closed in the last FIND_CLOSED_DAYS, newest first, read-only."""
    led = _ledger()
    cutoff = datetime.fromtimestamp(now - FIND_CLOSED_DAYS * 86400, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    conn = led.guarded_connect(led.DB_PATH, read_only=True)
    try:
        import sqlite3
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute(
            "SELECT id, description, closed_at, conversation_id, metadata FROM ledger WHERE status IN "
            "('completed', 'closed') AND (source IS NULL OR source = '') AND closed_at >= ? AND NOT "
            + led.MADE_ITEM_SQL + " ORDER BY closed_at DESC LIMIT ?", (cutoff, FIND_CLOSED_MAX))]
    finally:
        conn.close()


def findables(src: Sources, closed: list[dict] | None = None) -> list[dict]:
    """What Find or ask may name (docs/webchat.md, Find or ask), made in
    code from the rows alone: each item Home lists or holds, each other
    open row, each row in `closed` (one per mail thread), and each person
    who waits on an open row. An item is {"kind": "item", "ref", "title",
    "detail", "state": "open" | "waiting" | "closed", "on_home", "rank",
    "at"?, "by"?}: `ref` and the words are Home's own for a row it lists
    (`on_home`: a tap opens it there), and a kept row has keep_gate's fixed
    words. A person is {"kind": "person", "title", "detail", "rank"}; a
    kept row names no person."""
    led, rows = _ledger(), src.rows or {}
    out: list[dict] = []
    seen: set = set()
    for it in _left_all(src) + on_hold(src):
        lid = str(it.get("_lid") or "")
        row = rows.get(lid)
        waits = isinstance(row, dict) and led.is_waiting(row)
        out.append({"kind": "item", "ref": str(it.get("id") or ""), "title": str(it.get("title") or "An item"),
                    "detail": str(it.get("detail") or it.get("label") or ""),
                    "state": "waiting" if waits else "open", "on_home": True, "rank": 1 if waits else 2})
        seen.add(lid)
    people: dict[str, int] = {}
    for lid, row in rows.items():
        if not lid or not isinstance(row, dict) or row.get("source"):
            continue
        who = _plain(row.get("from_name") or row.get("from_email"), 60)
        if who and not is_kept(row.get("keep_level")):
            people[who] = people.get(who, 0) + 1
        if lid in seen:
            continue
        it, waits = _row_item(src, lid, row), led.is_waiting(row)
        out.append({"kind": "item", "ref": it["id"], "title": it["title"], "detail": it["detail"] or it["label"],
                    "state": "waiting" if waits else "open", "on_home": False, "rank": 1 if waits else 2})
    today = {str(x.get("id") or "") for x in done(src)}
    convs: set = set()
    for row in closed or []:
        conv, ref = str(row.get("conversation_id") or ""), f"closed:{row.get('id')}"
        if conv and conv in convs:
            continue
        convs.add(conv)
        out.append({"kind": "item", "ref": ref, "detail": "", "state": "closed", "on_home": ref in today, "rank": 0,
                    "title": kept_name() if is_kept(row.get("keep_level"))
                    else _plain(row.get("description"), 120) or "An item",
                    "at": _ts(row.get("closed_at")) or 0, "by": _closed_by(row)})
    for who, n in people.items():
        out.append({"kind": "person", "title": who, "detail": f"{n} open to-do{'' if n == 1 else 's'}", "rank": n})
    return out


def _returned(out: list[dict], src: Sources, taken, take, gone_ids: set, gone_convs: set) -> None:
    """A row whose hold has ended (new mail on its thread, a date coming two
    days away, a week gone by, the owner's own work on it) is back on the list at once,
    made from its row (_row_item), whether or not today's briefing listed
    it; unless another part names it already, the post set it aside, or
    it is parked, waits on others, or the owner said no reply goes out. A
    hold that ended in a close, or in a new close proposal (its own
    "Looks done" item), is not one."""
    led, today = _ledger(), _today(src)
    for lid, row in (src.rows or {}).items():
        if not isinstance(row, dict) or row.get("source") or not led.hold_of(row) \
                or led.hold_released(row, today) not in ("worked", "mail", "due", "week"):
            continue
        conv = str(row.get("conversation_id") or "")
        if taken(lid, conv) or lid in gone_ids or (conv and conv in gone_convs) \
                or (src.open_ids is not None and lid not in src.open_ids):
            continue
        if str(row.get("status") or "open") != "open" or led.parked_until(row, today) \
                or _off_list(row, today) or _no_reply(row):
            continue
        take(lid, conv)
        out.append(_row_item(src, lid, row))


def _stand_in(out: list[dict], req: dict) -> list[dict]:
    """One list: a request that stands for one row (a Send card for its
    reply) takes the place and the ref of that row's item, and any other
    item of its row or thread goes; with no such item it is one of its own."""
    lid, conv = req.get("_lid") or "", req.get("_conv") or ""
    mine = [i for i, x in enumerate(out) if (lid and x.get("_lid") == lid) or (conv and x.get("_conv") == conv)]
    if not mine:
        return out + [req]
    first = mine[0]
    return [dict(req, id=x["id"]) if i == first else x for i, x in enumerate(out) if i == first or i not in mine]


def _writing(out: list[dict], src: Sources) -> None:
    """One list: a reply or question whose reply Tacitus is writing now
    (the bot's record of the turn Home started) says so on its line."""
    for x in out:
        t = (src.turns or {}).get(x.get("_lid") or "") if x.get("kind") in ("reply", "question") else None
        if isinstance(t, dict) and t.get("state") == "writing" and not x.get("kept"):
            x["detail"] = WRITING_LINE
            x["state"] = "working"


# The line of an item whose reply is being written (one list).
WRITING_LINE = "Drafting the reply."
# The line of an item whose note Tacitus works on, or answered (one list).
NOTE_WORKING = f"{_brand.assistant()} is working on your note."
NOTE_ANSWERED = f"{_brand.assistant()} answered your note."


def note_of(x: dict, notes) -> dict | None:
    """The newest of the owner's notes (Sources.notes) on the item `x` (a
    list item, with its `_lid`, `_conv`, `_case`): by its ref, its row, its
    mail thread or its case; None with none."""
    ref, lid, conv, case = (str(x.get(k) or "") for k in ("id", "_lid", "_conv", "_case"))
    for n in notes or []:
        if not isinstance(n, dict):
            continue
        if (n.get("ref") and n["ref"] == ref) or (lid and n.get("lid") == lid) or \
                (conv and n.get("conv") == conv) or (case and n.get("case") == case):
            return n
    return None


def _noted(out: list[dict], src: Sources) -> None:
    """One list: an item whose note Tacitus works on says so on its line,
    and one it answered says that, until the answer is a day old (the bot
    keeps it that long); a kept item too, in these fixed words. The line it
    had stays as `_detail`."""
    for x in out:
        n = note_of(x, src.notes)
        line = {"working": NOTE_WORKING, "answered": NOTE_ANSWERED}.get(str((n or {}).get("state") or ""))
        if line and x.get("kind") != "request":
            x["_detail"] = x.get("detail") or ""
            x["detail"] = line
            if n.get("state") == "working":
                x["state"] = "working"  # the row's Working mark (docs/webchat.md, The action list)


# How long a send's line stays on the row it moved on (the bot keeps the
# record of a sent draft a week; Home reads the last day and a half).
SENT_LINE_S = 36 * 3600


def _after(out: list[dict], src: Sources) -> None:
    """One list: a row a send moved on but did not close (a row that closes
    on a submission or an event, a form still due: ledger.send_finishes)
    says what was done and what still waits, in code's words, so an item
    the owner sent from never looks as if nothing happened: "Sent 11:34.
    Still open: due Friday." The newest send that named the row."""
    sent = {}
    for s_ in src.sent or []:
        at = float((s_ or {}).get("at") or 0)
        if not at or src.now - at > SENT_LINE_S:
            continue
        for lid in (s_ or {}).get("rows") or []:
            if lid and at > sent.get(lid, 0):
                sent[lid] = at
    if not sent:
        return
    zone, today = here(src), _today(src)
    for x in out:
        at = sent.get(str(x.get("_lid") or ""))
        if not at or x.get("kind") == "request" or x.get("kept"):
            continue
        when_ = datetime.fromtimestamp(at, zone)
        day = "" if when_.date() == datetime.fromtimestamp(src.now, zone).date() else f" {when_.strftime('%a')}"
        due = x.get("due")
        still = (f"due {_day_name(datetime.fromtimestamp(due, src.zone).date(), today)}" if due
                 else "it needs more than an email")
        x["after"] = f"Sent{day} {clock(at, zone)}. Still open: {still}."


def _conversations(out: list[dict], src: Sources, held_ids: set = frozenset(),
                   held_convs: set = frozenset()) -> None:
    """One list: each conversation that needs the owner (what Needs you
    listed: its state is needs_you, by a rule or the model) is an item of
    kind `conversation`, "Answer needed", unless it is already about an
    item on the list (a row or a mail thread it names, a case, an item's
    own conversation) or about a row the owner holds (`held_ids`,
    `held_convs`). Only one whose last message is the assistant's question
    or card to him waits on him (`_asks`, thread_state.asks_owner): one
    that ends otherwise is left out, and one whose question is older than
    the wait (thread_state.WAIT_S) is Still
    open (`_quiet`) until a new message lands. A stale one (quiet for a
    week) comes last."""
    ids = {x.get("_lid") for x in out if x.get("_lid")} | {x.get("_case") for x in out if x.get("_case")} \
        | set(held_ids)
    convs = {x.get("_conv") for x in out if x.get("_conv")} | set(held_convs)
    from urllib.parse import quote
    wait = _wait_s()
    for r in src.conversations or []:
        if not isinstance(r, dict) or r.get("state") != "needs_you" or not r.get("channel"):
            continue
        if set(r.get("_ids") or ()) & ids or set(r.get("_convs") or ()) & convs:
            continue
        asks = r.get("_asks", {"age": 0.0})
        if not isinstance(asks, dict):
            continue
        ch, tk = str(r["channel"]), str(r.get("thread_key") or r.get("id") or "")
        first = str(r.get("title") or r.get("text") or "").strip().splitlines()
        stale = bool(r.get("stale"))
        out.append({"id": f"thread:{ch}:{tk}", "kind": "conversation", "label": "Answer needed",
                    "title": _plain(first[0] if first else "", 120) or "A conversation",
                    "detail": _plain(r.get("state_reason") or r.get("reason"), 160),
                    "urgency": "calm", "due": None, "fire": False, "mins": _mins("question"),
                    "href": f"#/{quote(ch, safe='')}/{quote(tk, safe='')}", "_thread": [ch, tk],
                    "_stale": stale, "_quiet": float(asks.get("age") or 0) > wait,
                    **({"project": _plain(r["_room"], 60)} if r.get("_room") else {})})


def _cases_left(out: list[dict], src: Sources) -> list[dict]:
    """One item per work case in place of its rows, threads and cards
    (case_surface.home_left): kind `letter` for a letter, kind `case` for
    a review, a form, a report; `out` as it is without the store. A
    test's Sources may carry the cases (`cases`, or `letters`)."""
    try:
        import case_surface
    except ModuleNotFoundError:  # imported as preprocessor.home_screen
        from preprocessor import case_surface
    given = getattr(src, "cases", None)
    if given is None:
        given = getattr(src, "letters", None)
    return case_surface.home_left(out, src, cases=given)


def question(src: Sources) -> dict | None:
    """The first-week question the briefing carried today, or None."""
    q = (src.briefing or {}).get("onboarding_question")
    if not isinstance(q, dict) or not q.get("text"):
        return None
    ran = _local_day(_ts((src.briefing or {}).get("generated_at")), src.zone)
    if ran != _today(src):
        return None
    text = _plain(q.get("text"), 300)
    return {"id": str(q.get("id") or ""), "text": text, "why": _plain(q.get("why"), 300),
            "example": _plain(q.get("example"), 200), "left": int(q.get("remaining") or 0),
            "ask": f'My answer to today\'s question ("{_plain(q.get("text"), 120)}"): '}


# ── what is done ─────────────────────────────────────────────────────

def _close_record(row: dict) -> dict:
    meta = row.get("metadata")
    if isinstance(meta, str):
        try:
            meta = json.loads(meta or "{}")
        except ValueError:
            meta = {}
    cb = (meta or {}).get("closed_by") if isinstance(meta, dict) else None
    return cb if isinstance(cb, dict) else {}


# A close Tacitus made without a card (closure.AT_ONCE) stays listed with
# its Not done this long, so one made late in the day is seen the next.
UNASKED_S = 86400


def _unasked(row: dict) -> bool:
    return _close_record(row).get("tier") in ("promoted", "quiet")


def _closed_by(row: dict) -> str:
    cb = _close_record(row)
    sig, actor = str(cb.get("signal") or ""), str(cb.get("actor") or "")
    if sig in OWNER_SIGNALS or actor.startswith("user") or (sig == "" and "owner" in actor):
        return "you"
    return "tacitus"


def done(src: Sources, since: float | None = None) -> list[dict]:
    """What got done today (or after `since`), newest first: the ledger rows
    closed (one per mail conversation; `by` says whose doing it was) and the
    requests answered in Action requests. A draft that waits for the
    owner's Send is not done: it is left for him (a `request` item) until
    he sends it, and the send is his answer. A row Tacitus closed without
    asking (`unasked`) is listed for a day longer (`earlier`: not today's).
    Each is {"id", "kind", "by", "title", "at", "href"?, "unasked"?}."""
    start = since if since is not None else datetime.combine(_day(src), datetime.min.time(), here(src)).timestamp()
    out: list[dict] = []
    convs: set = set()
    for row in src.closed or []:
        at = _ts(row.get("closed_at"))
        unasked = _unasked(row)
        first = start - UNASKED_S if unasked and since is None else start
        if at is None or at < first or at > src.now + 60:
            continue
        conv = str(row.get("conversation_id") or "")
        if conv and conv in convs:
            continue
        if conv:
            convs.add(conv)
        out.append({"id": f"closed:{row.get('id')}", "kind": "closed", "by": _closed_by(row),
                    **({"unasked": True} if unasked else {}),
                    **({"earlier": True} if at < start else {}),
                    "title": kept_name() if is_kept(row.get("keep_level"))
                    else _plain(row.get("description"), 120) or "An item", "at": at,
                    **({"kept": row["keep_level"]} if is_kept(row.get("keep_level")) else {}),
                    "_lid": str(row.get("id") or ""), "_conv": conv})
    reqs = src.requests or {}
    for r in list(reqs.get("waiting") or []) + list(reqs.get("done") or []):
        if not isinstance(r, dict):
            continue
        card = r.get("card") if isinstance(r.get("card"), dict) else {}
        changed = _ts(r.get("updated_at"))
        href = _request_href(r, src.dm)
        if r.get("kind") == "status" and not r.get("waiting") and not r.get("working") and changed \
                and start <= changed <= src.now + 60:
            _ids, cv = _card_keys(card)
            if any(c in convs for c in cv):
                continue
            convs.update(cv)
            out.append({"id": f"answered:{r.get('id')}", "kind": "answered", "by": "you",
                        "title": kept_name() if is_kept(r.get("keep_level"))
                        else _plain(r.get("text"), 120) or "A request", "at": changed, "href": href,
                        "_rid": str(r.get("id") or ""), "_there": bool(r.get("elsewhere"))})
    out.sort(key=lambda x: -x["at"])
    return out[:_setting("home.done_max", DONE_MAX)]


# ── since the last check-in ──────────────────────────────────────────

def since(src: Sources, got: list[dict], gone: list[dict]) -> dict | None:
    """What changed since the visit before this one: {"at", "lines": [{"text",
    "href"?}], "says"}, None on a first visit or with nothing new. `says` is
    what the lines state, as typed facts ([kind, value]: new_requests,
    closed, finished, answers, report, week_finished, week_checks,
    week_unasked, week_sync): the greeting says none of it. The first visit
    of a week (the one before it came before Monday) leads with last week's
    closing line (src.week), then the reply check's line (src.week["checks"]),
    the line for last week's drafts nobody asked for and the archive check's
    comparison line (src.week["sync"]: its disagreements), once a week."""
    prev = _ts((src.checkin or {}).get("prev"))
    if not prev or src.now - prev < 60:
        return None
    lines: list[tuple[dict, list]] = []
    week = src.week or {}
    if week.get("line") and prev < week_began(src):
        lines.append(({"text": str(week["line"])}, ["week_finished", int(week.get("finished") or 0)]))
    checks = week.get("checks") if isinstance(week.get("checks"), dict) else {}
    if checks.get("line") and prev < week_began(src):
        lines.append(({"text": str(checks["line"])}, ["week_checks", int(checks.get("checks") or 0)]))
    if week.get("drafts_line") and prev < week_began(src):
        lines.append(({"text": str(week["drafts_line"])},
                      ["week_unasked", int((week.get("drafts") or {}).get("made") or 0)]))
    sync = week.get("sync") if isinstance(week.get("sync"), dict) else {}
    if sync.get("line") and prev < week_began(src):
        lines.append(({"text": str(sync["line"])}, ["week_sync", int(sync.get("disagreed") or 0)]))
    new_reqs = [x for x in got if x["kind"] == "request"]
    reqs = (src.requests or {}).get("waiting") or []
    fresh = [r for r in reqs if isinstance(r, dict) and (_ts(r.get("posted_at")) or 0) > prev
             and not r.get("working")]
    if fresh:
        first = next((x for x in new_reqs if x.get("_rid") == str(fresh[0].get("id") or "")), None)
        lines.append(({"text": f"{_n(len(fresh), 'new card')} to tap.",
                       **({"href": first["href"]} if first else {})}, ["new_requests", len(fresh)]))
    mine = [d for d in gone if d["kind"] == "closed" and d["by"] == "tacitus"]
    yours = [d for d in gone if d["by"] == "you"]
    if mine:
        lines.append(({"text": f"{_brand.assistant()} closed {_n(len(mine), 'item')}."}, ["closed", len(mine)]))
    if yours:
        lines.append(({"text": f"You finished {_n(len(yours), 'thing')}."}, ["finished", len(yours)]))
    answers = [t for t in src.recent or [] if isinstance(t, dict) and int(t.get("unread") or 0) > 0
               and (_ts(t.get("last_at")) or 0) > prev]
    if answers:
        from urllib.parse import quote
        t = answers[0]
        lines.append(({"text": f"{_n(len(answers), 'conversation')} {'has' if len(answers) == 1 else 'have'} "
                               f"a new answer.",
                       "href": f"#/{quote(str(t.get('channel')), safe='')}/"
                               f"{quote(str(t.get('thread_key') or t.get('id')), safe='')}"},
                      ["answers", len(answers)]))
    for rep in sorted(src.reports or [], key=lambda r: float(r.get("at") or 0)):
        if rep.get("at") and float(rep["at"]) > prev and rep.get("kind") in REPORTS:
            lines.append(({"text": _report_arrived(rep, here(src)), "href": f"#/home/{rep['kind']}"},
                          ["report", rep["kind"]]))
    if not lines:
        return None
    kept = lines[:_setting("home.since_max", SINCE_MAX)]
    return {"at": prev, "day": _since_day(_local_day(prev, here(src)), _day(src)),
            "lines": [line for line, _fact in kept], "says": [fact for _line, fact in kept]}


def _since_day(d: date | None, today: date) -> str:
    """The day of the last check-in as the heading says it before its time:
    "" today, "yesterday", "on Friday" this week, "on November 20"."""
    if d is None or d >= today:
        return ""
    if d == today - timedelta(days=1):
        return "yesterday"
    if (today - d).days < 7:
        return f"on {d.strftime('%A')}"
    return f"on {d.strftime('%B')} {d.day}"


def _report_arrived(rep: dict, zone: ZoneInfo) -> str:
    word = "briefing" if rep.get("kind") == "morning-briefing" else "afternoon update"
    return f"Your {word} came in at {clock(float(rep['at']), zone)}."


# ── the next gap ─────────────────────────────────────────────────────

def _fit(items: list[dict], minutes: int) -> tuple[int, str]:
    """How many of the list's first items fit in `minutes`, and the words for
    them ("the 2 replies", "the first 3 things on your list")."""
    used, n = 0, 0
    for x in items:
        if used + x["mins"] > minutes:
            break
        used += x["mins"]
        n += 1
    if n == 0:
        return 0, ""
    kinds = {x["kind"] for x in items[:n]}
    if n == len(items):
        if kinds == {"reply"}:
            return n, "the reply" if n == 1 else f"the {n} replies"
        if kinds == {"request"}:
            return n, "the tap" if n == 1 else f"the {n} taps"
        return n, "everything on your list" if n > 1 else "the one thing on your list"
    if n == 1:
        return 1, "the first thing on your list"
    if kinds == {"reply"}:
        return n, f"{n} of the replies"
    return n, f"the first {n} things on your list"


# The heading over the next gap's line: a gap to fill today, the rest of a
# day with nothing more on the calendar, or, late at night, the calendar.
GAP_HEAD = "Your next gap"
REST_HEAD = "The rest of today"
LATE_HEAD = "Your calendar"


def _stretch(src: Sources, evs: list[dict]) -> tuple[float, list[dict]]:
    """When the busy stretch around now ends (now when there is none), and
    the timed events that start once it has, by start. Meetings now and the
    ones that follow them with less than SHORT_GAP_MIN between are one
    stretch; a free or declined event is none."""
    now = src.now
    timed = sorted((e for e in evs if not e["all_day"] and e["show"] != "free" and e["end"] > now),
                   key=lambda e: e["start"])
    free_from = now
    for e in timed:  # sorted by start: each one that begins before the stretch ends extends it
        if e["start"] <= free_from + SHORT_GAP_MIN * 60 and e["end"] > free_from:
            free_from = e["end"]
    return free_from, [e for e in timed if e["start"] >= free_from]


def next_gap(src: Sources, evs: list[dict], todo: list[dict]) -> dict | None:
    """The first free time before the next timed event today: {"head",
    "line", "minutes", "event": {"title", "start", "end"}, "fits", "says"}.
    Meetings now and the ones that follow them with less than SHORT_GAP_MIN
    between are one busy stretch, and the gap is the one after it; with
    nothing left today, the first event tomorrow, under REST_HEAD. `says`
    is what the line states, as typed facts ([kind, value]: busy_until,
    next_at, day_open, tomorrow_at, starts, fits): the greeting says none
    of it (card_says)."""
    now, zone = src.now, here(src)
    today = _day(src)
    free_from, upcoming = _stretch(src, evs)
    busy = free_from > now + 60
    later_today = [e for e in upcoming if _local_day(e["start"], zone) == today]
    until = f"You are busy until {clock(free_from, zone)}."
    busy_says = [["busy_until", clock(free_from, zone)]] if busy else []
    if later_today:
        e = later_today[0]
        minutes = int((e["start"] - free_from) // 60)
        at = clock(e["start"], zone)
        if part_of_day(src) == "night" and not busy:
            return {"head": LATE_HEAD, "line": f"It is late. Your calendar starts at {at}.", "minutes": 0,
                    "event": {k: e[k] for k in ("title", "start", "end")}, "fits": 0, "says": [["starts", at]]}
        if minutes >= LONG_GAP_MIN:
            head = (f"{until} Then nothing until your {at}." if busy
                    else f"Nothing is on your calendar until your {at}.")
        elif busy:
            head = f"{until} Then you have {_n(minutes, 'minute')} before your {at}."
        else:
            head = f"You have {_n(minutes, 'minute')} before your {at}."
        n, words = _fit(todo, minutes)
        tail = f" That is enough for {words}." if n else (" Save the list for after it." if todo else "")
        return {"head": GAP_HEAD, "line": head + tail, "minutes": max(minutes, 0),
                "event": {k: e[k] for k in ("title", "start", "end")}, "fits": n,
                "says": busy_says + [["next_at", at]] + ([["fits", n]] if n else [])}
    if busy and _local_day(free_from - 1, zone) == today:
        return {"head": GAP_HEAD, "line": f"{until} After that your day is open.", "minutes": 0, "event": None,
                "fits": 0, "says": busy_says + [["day_open", True]]}
    tomorrow = [e for e in upcoming if _local_day(e["start"], zone) == today + timedelta(days=1)]
    if tomorrow:
        at = clock(tomorrow[0]["start"], zone)
        return {"head": REST_HEAD, "line": f"Nothing else is on your calendar today. Tomorrow starts at {at}.",
                "minutes": 0, "event": {k: tomorrow[0][k] for k in ("title", "start", "end")}, "fits": 0,
                "says": [["day_open", True], ["tomorrow_at", at]]}
    return {"head": REST_HEAD, "line": "Nothing else is on your calendar today.", "minutes": 0, "event": None,
            "fits": 0, "says": [["day_open", True]]}


# ── the greeting ─────────────────────────────────────────────────────

def _part(hour: int) -> str:
    if hour < 4 or hour >= 22:
        return "night"
    return "morning" if hour < 12 else "afternoon" if hour < 17 else "evening"


def part_of_day(src: Sources) -> str:
    return _part(datetime.fromtimestamp(src.now, here(src)).hour)


# What the greeting talks about: one lead, chosen in code. Each lead that
# holds now is a candidate (leads()), in this order, and the first leads:
#   problem       the status light is red
#   overdue       something on the list is overdue
#   due           something on the list is due today
#   away          a trip or a vacation: what cannot wait, or that nothing does
#   evening       after work: what the short list holds, in kind, and when
#                 the rest comes back
#   insight       a pattern in the owner's own work, counted in code from
#                 the ledger (home_insight: what closed today against what
#                 is important and open, an important item passed over, a
#                 streak, a faster week, small items against important
#                 ones); one a day at most, on a normal day only
#   news          the drafts Tacitus wrote since the visit before this one
#                 (and the items it closed with them)
#   left          on a normal day, one thing left
#   due_tomorrow  something due tomorrow
#   calendar      the calendar: in meetings until, the next meeting, a clear
#                 run, an open rest of the day
#   first         what is first on the list, in kind
#   news          what Tacitus closed since the last look, with no draft:
#                 a bare count, so only when nothing above holds
#   hello         nothing holds: the line says nothing (better than filler)
# Weather is the sky tile's to say, and nothing left is the clear card's:
# neither leads the line.
# The line may lead with a fact a card on the page also shows, in its own
# words, as a colleague would; it never repeats a card almost word for
# word (near_repeat, repeats): a lead says it another way, says the part
# the card does not (the calendar: the last meeting, when the meetings
# end), or gives way to the next lead. A lead the owner saw on an earlier
# visit today gives way to the next one that holds (Sources.seen,
# choose()), so a second look says something new; a red light and
# something overdue (STICKY) never give way. The line never counts what is
# left: Home's tally says that right under it. A count shows only where it
# is the news: one thing left, what Tacitus did, how many are overdue or
# due, an insight's own counts.
LEADS = ("problem", "overdue", "due", "away", "evening", "insight", "news", "left", "due_tomorrow", "calendar",
         "first")
STICKY = frozenset({"problem", "overdue"})
# The most leads Home keeps of what the owner saw today (Home._saw).
SEEN_MAX = 24

# An item in the greeting's words: its kind, from the typed fields it
# carries (its kind, a request's card, a ledger row's type, a work case's
# own label), never its title, its sender or its subject (kind_word).
CARD_WORDS = {"send": "a draft to send", "bulk": "a batch of drafts", "schedule": "a draft to send later",
              "event": "a meeting to set up", "event_update": "a meeting to move",
              "event_delete": "a meeting to cancel", "invite": "an invite to answer", "room": "a room to open",
              "close": "something that looks done", "closed": "something that looks done",
              "replies": "replies to start"}
KIND_WORDS = {"reply": "a reply", "question": "a question", "which": "a question", "conversation": "a conversation",
              "proposal": "something that looks done", "room": "a new project", "letter": "a letter",
              "request": "a request", "item": "a task", "case": "a piece of work"}
ROW_WORDS = {"deadline": "a task", "task": "a task", "response_needed": "a reply", "follow_up": "a follow-up",
             "scheduling": "a meeting to schedule", "reimbursement": "a reimbursement", "draft_pending": "a draft",
             "dispute": "a dispute", "waiting": "a task"}
CASE_WORDS = {"Letter": "a letter", "Review": "a review", "Form": "a form", "Report": "a report"}
# The word for each part of the day on a first look.
HI = {"morning": "Morning.", "afternoon": "Afternoon.", "evening": "Evening.", "night": "Late one."}


def kind_word(x: dict, rows: dict | None = None) -> str:
    """"a reply", "a draft to send", "a letter": what an item is, from its
    typed fields alone."""
    kind = str(x.get("kind") or "")
    if kind == "request":
        return CARD_WORDS.get(str(x.get("_card") or ""), "a request")
    if kind == "item":
        row = (rows or {}).get(str(x.get("_lid") or ""))
        return ROW_WORDS.get(str(row.get("type") or ""), "a task") if isinstance(row, dict) else "a task"
    if kind == "case":
        label = str(x.get("label") or "")
        return CASE_WORDS.get(label[:-len(" request")] if label.endswith(" request") else label, "a piece of work")
    return KIND_WORDS.get(kind, "something")


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def first_look(src: Sources) -> bool:
    """This visit is the owner's first today: no visit before it, or the one
    before was on an earlier day (where he is)."""
    prev = _ts((src.checkin or {}).get("prev"))
    return not prev or prev >= src.now or _local_day(prev, here(src)) < _day(src)


def _since_words(prev: float, src: Sources) -> str:
    """When the visit before this one was, as the news says it: "Since 9:40"
    in this part of the day, "Since this morning", "Since last night",
    "Overnight" in the morning after an evening look, "Since yesterday",
    "Since Friday", "Since November 20"."""
    zone, today = here(src), _day(src)
    d = _local_day(prev, zone)
    then = _part(datetime.fromtimestamp(prev, zone).hour)
    if d == today:
        if then == part_of_day(src):
            return f"Since {clock(prev, zone)}"
        return "Since last night" if then == "night" else f"Since this {then}"
    if d == today - timedelta(days=1):
        return "Overnight" if part_of_day(src) == "morning" and then in ("evening", "night") else "Since yesterday"
    if (today - d).days < 7:
        return f"Since {d.strftime('%A')}"
    return f"Since {d.strftime('%B')} {d.day}"


def calendar_leads(src: Sources, evs: list[dict]) -> list[dict]:
    """The calendar as the greeting may say it, each shape a lead
    {"lead": "calendar", ...}, in the order it would say them:
    "busy_until" (in meetings until then; "open" when nothing follows
    today), "next_at" (the next meeting today; "long" when nothing comes
    before it for LONG_GAP_MIN or more, "last" when it is today's last),
    "last_starts_at" (the next meeting is today's last, and starts then),
    "meetings_end_at" (when today's last meeting ends), "open" alone
    (nothing more today; "had" when there was something earlier), and late
    at night "starts" (when the calendar starts, "tomorrow" when that is
    tomorrow). Times only, never a title. The first shape that is not a
    near repeat of the next gap's line leads (build); the others never do."""
    zone, today = here(src), _day(src)
    free_from, upcoming = _stretch(src, evs)
    busy = free_from > src.now + 60
    later = [e for e in upcoming if _local_day(e["start"], zone) == today]
    out: list[dict] = []
    if part_of_day(src) == "night" and not busy:
        if later:
            out.append({"starts": clock(later[0]["start"], zone)})
        else:
            nxt = [e for e in upcoming if _local_day(e["start"], zone) == today + timedelta(days=1)]
            if nxt:
                out.append({"starts": clock(nxt[0]["start"], zone), "tomorrow": True})
    else:
        if busy and _local_day(free_from - 1, zone) == today:
            out.append({"busy_until": clock(free_from, zone), "open": not later})
        if later:
            at = clock(later[0]["start"], zone)
            out.append({"next_at": at, "long": (later[0]["start"] - free_from) // 60 >= LONG_GAP_MIN,
                        "last": len(later) == 1})
            out.append({"last_starts_at": at} if len(later) == 1 else
                       {"meetings_end_at": clock(max(e["end"] for e in later), zone)})
        elif not busy:
            had = any(not e["all_day"] and e["show"] != "free" and e["day"] == today.isoformat() for e in evs)
            out.append({"open": True, "had": had})
    return [{"lead": "calendar", **shape} for shape in out]


def calendar_lead(src: Sources, evs: list[dict]) -> dict | None:
    """The calendar's first shape (calendar_leads), or None."""
    got = calendar_leads(src, evs)
    return got[0] if got else None


def leads(src: Sources, *, shown: list[dict], morning: list[dict], md: dict, eve: dict, after: bool,
          evs: list[dict], gone: list[dict], listed: list[dict] | None = None) -> list[dict]:
    """Every lead that holds now, in LEADS order: {"lead", and its facts}.
    Kinds, times and the counts that are news only: never a title, a name
    or mail. `shown` is the list as Home draws it, `morning` what the
    evening holds for the morning, `gone` what got done since the visit
    before this one (done()), `listed` everything Home lists for the owner
    (the list, what the evening or a trip holds, Still open), the open set
    an insight counts."""
    rows, out = src.rows or {}, []
    today = _today(src)

    def word(x: dict) -> str:
        return kind_word(x, rows)

    def due_on(pool: list[dict], d: date) -> list[dict]:
        # a due date is the home clock's, as the ledger keeps it
        return [x for x in pool if x.get("urgency") != "overdue" and x.get("due") is not None
                and _local_day(x["due"], src.zone) == d]
    if (src.light or "ok") == "problem":
        out.append({"lead": "problem", **({"what": src.light_what} if src.light_what else {}),
                    **({"stale": True} if src.light_stale else {})})
    over = [x for x in shown if x.get("urgency") == "overdue"]
    if over:
        out.append({"lead": "overdue", "overdue": len(over), "what": word(over[0])})
    due = due_on(shown, today)
    if due:
        out.append({"lead": "due", "due": len(due), "what": word(due[0])})
    if md["kind"] in ("travel", "vacation"):
        out.append({"lead": "away", "mode": md["kind"], "what": word(shown[0]) if shown else "",
                    **({"when": eve["when"]} if after else {})})
    elif after:
        ceiling = _setting("home.evening_minutes", EVENING_MINUTES)
        ev = {"lead": "evening", "when": eve["when"],
              "quick": all(step(x) in EVENING_STEPS and int(x.get("mins") or 0) <= ceiling for x in shown)}
        if len(shown) <= 1:
            ev["left"] = len(shown)
        if len(shown) == 1:
            ev["what"] = word(shown[0])
        if morning:
            ev["back"] = eve["back"]
        out.append(ev)
    if md["kind"] == "normal":
        ins = insight_lead(src, listed if listed is not None else shown + morning)
        if ins:
            out.append(ins)
    prev = _ts((src.checkin or {}).get("prev"))
    news = None
    if prev and prev < src.now - 60:
        closed = sum(1 for d in gone if d.get("kind") == "closed" and d.get("by") == "tacitus")
        drafted = sum(1 for r in (src.requests or {}).get("waiting") or []
                      if isinstance(r, dict) and r.get("waiting", True) and not r.get("working")
                      and str((r.get("card") if isinstance(r.get("card"), dict) else {}).get("kind") or "")
                      in DRAFT_KINDS and (_ts(r.get("posted_at")) or 0) > prev)
        if closed or drafted:
            news = {"lead": "news", "since": _since_words(prev, src), "closed": closed, "drafted": drafted}
    if news and news["drafted"]:
        out.append(news)  # drafts wait for his Send: worth saying
    if md["kind"] == "normal" and not after and len(shown) == 1:
        out.append({"lead": "left", "left": 1, "what": word(shown[0])})
    soon = due_on(shown + morning, today + timedelta(days=1))
    if soon:
        out.append({"lead": "due_tomorrow", "due": len(soon), "what": word(soon[0])})
    if not after and md["kind"] != "vacation":
        out.extend(calendar_leads(src, evs))
    if shown:
        out.append({"lead": "first", "what": word(shown[0])})
    if news and not news["drafted"]:
        out.append(news)  # a bare count of what closed: only when nothing above holds
    return out


def insight_lead(src: Sources, listed: list[dict]) -> dict | None:
    """The insight the line may lead with now (home_insight), or None: the
    first that holds and that Home may show (one a day at most, never one
    kind two days running), counted from the ledger's history in `src`
    against what Home lists. Its fact key goes to `src.insight_keys`, never
    into the lead the model reads."""
    if src.history is None:
        return None
    ids = set()
    for x in listed or []:
        if x.get("_lid"):
            ids.add(str(x["_lid"]))
        if x.get("_case"):
            ids.add(f"case:{x['_case']}")
    try:
        cands = _insight.candidates(src.history, now=src.now, zone=here(src), open_ids=ids)
        got = _insight.fresh(cands, src.insight_said, today=_day(src),
                             visit_start=_ts((src.checkin or {}).get("last")) or src.now)
    except Exception as e:
        log.warning("home: no insight: %s", e)
        return None
    if not got:
        return None
    ld = {k: v for k, v in got[0].items() if k != "_key"}
    src.insight_keys[lead_key(ld)] = str(got[0].get("_key") or "")
    return ld


def lead_key(ld: dict) -> str:
    """A lead and its facts as one text: two looks with the same key said
    the same thing."""
    return json.dumps(ld, sort_keys=True, default=str)


def choose(cands: list[dict], seen) -> dict:
    """The lead: the first candidate the owner did not see on an earlier
    visit today (`seen`, lead keys), a STICKY one whatever he saw; the
    first of all when he saw them all."""
    seen = set(seen or ())
    for c in cands:
        if c["lead"] in STICKY or lead_key(c) not in seen:
            return c
    return cands[0] if cands else {"lead": "hello"}


def usable(cands: list[dict], f: dict, tone: str, day_key: str) -> list[dict]:
    """The candidates the template can say in the tone and plainly without
    nearly repeating a card (say, with `f["cards"]`), the calendar's first
    such shape alone; the no-fact line when none is left."""
    out: list[dict] = []
    for c in cands:
        if c["lead"] == "calendar" and any(x["lead"] == "calendar" for x in out):
            continue
        g = {**f, "lead": c}
        if say(g, tone, day_key) and say(g, "facts", day_key):
            out.append(c)
    return out or [{"lead": "hello"}]


def facts(src: Sources, todo: list[dict], got: list[dict], md: dict, gap: dict | None,
          shown: list[dict], eve: dict | None = None, lead: dict | None = None) -> dict:
    """What Home knows for the greeting: the counts (the tally's, the checks'
    and quiet()'s), the part of the day, the weekday, the mode, the light,
    a first look or not, and the lead (leads(), choose()). After work
    (`eve`, evening()) also its shape ("evening"), the words for now
    ("tonight" or "now") and when the rest comes back ("for the morning",
    "until 8:00"); with the work day known, `back` on any day. The model
    reads only writer_facts() of it: no name, no subject, no mail, and not
    the size of the list."""
    overdue = sum(1 for x in todo if x["urgency"] == "overdue")
    out = {"part_of_day": part_of_day(src), "weekday": datetime.fromtimestamp(src.now, here(src)).strftime("%A"),
           "done_today": sum(1 for d in got if not d.get("earlier")),
           "done_by_tacitus": sum(1 for d in got if d["by"] == "tacitus" and not d.get("earlier")),
           "left": len(shown), "overdue": overdue,
           "replies": sum(1 for x in shown if x["kind"] == "reply"),
           "taps": sum(1 for x in shown if x["kind"] == "request"),
           "todos": sum(1 for x in shown if x["kind"] == "item"),
           "questions": sum(1 for x in shown if x["kind"] == "question"),
           "mode": md["kind"], "held": len(todo) - len(shown),
           "light": src.light or "ok", "first_look": first_look(src),
           "level": src.level if src.level in LEVELS else DEFAULT_LEVEL}
    if eve and eve.get("on"):
        out.update(shape="evening", when=eve["when"], back=eve["back"])
    if gap and gap.get("minutes"):
        out["minutes_free"] = gap["minutes"]
        out["next_at"] = clock(gap["event"]["start"], here(src)) if gap.get("event") else ""
    if lead:
        out["lead"] = dict(lead)
    return out


def light_words(summary: dict) -> tuple[str, str, bool]:
    """(level, what, stale) from the status light's summary: its level,
    the one problem's title or how many need a look, and whether any
    condition leaves Home out of date (status_light.STALE_HOME)."""
    conds = [c for c in summary.get("conditions") or [] if isinstance(c, dict)]
    problems = [c for c in conds if c.get("level") == "problem"]
    what = (str(problems[0].get("title") or "") if len(problems) == 1
            else f"{len(problems)} things need a look" if problems else "")
    return str(summary.get("level") or ""), what, any(c.get("stale") for c in conds)


def quiet(f: dict) -> bool:
    """No jokes: the light is red, or something is overdue."""
    return f["light"] == "problem" or f["overdue"] > 0


def _pick(options: list[str], key: str) -> str:
    """One line of several, the same all day: the day picks it."""
    return options[int(hashlib.sha1(key.encode()).hexdigest(), 16) % len(options)]


def _lead_of(f: dict) -> dict:
    """The facts' lead; for facts from before leads (none in them), the one
    their counts give."""
    if isinstance(f.get("lead"), dict) and f["lead"].get("lead"):
        return f["lead"]
    if f.get("light") == "problem":
        return {"lead": "problem"}
    if f.get("overdue"):
        return {"lead": "overdue", "overdue": f["overdue"]}
    if int(f.get("left") or 0) <= 1:
        return {"lead": "left", "left": int(f.get("left") or 0)}
    return {"lead": "first"}


def writer_facts(f: dict) -> dict:
    """What the owner's model may write the line from: the lead and its facts
    (kinds, times, and a count only where the count is the news), the part
    of the day, the weekday, a first look or not, the mode and, after work,
    when the rest comes back. Never the size of the list, the day's done
    count or its parts: Home's tally says them right under the line."""
    out = dict(_lead_of(f))
    for k in ("part_of_day", "weekday", "first_look", "mode"):
        if k in f:
            out[k] = f[k]
    if f.get("shape") == "evening":
        out["shape"] = "evening"
        out.setdefault("when", f.get("when", ""))
    if f.get("back"):
        out.setdefault("back", f["back"])
    return out


# ── the greeting against the cards: a colleague's headline, never the card again

# The red light's row, as the app draws it (app.js, renderHome): the one
# card whose words are the app's, not the bot's.
ALERT_LINE = "Something needs a look before the rest."
# A sentence of the greeting nearly repeats a sentence of a card when their
# words match this much (difflib's ratio, 0 to 1, on their words, number
# words as digits): "Nothing is on your calendar until 2:00." over "Nothing
# is on your calendar until your 2:00." is 0.93, "The rest waits for the
# morning." over "These wait for the morning." 0.55. The owner's rule: the
# greeting never repeats a card almost word for word.
NEAR_REPEAT = 0.6
_WORD_RE = re.compile(r"\d{1,2}:\d{2}|[a-z0-9']+")
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")


def _words(sentence: str) -> list[str]:
    return [str(_NUMBER_WORDS[w]) if w in _NUMBER_WORDS else w for w in _WORD_RE.findall(sentence.lower())]


def near_repeat(line: str, card: str) -> bool:
    """Whether a sentence of `line` nearly repeats a sentence of `card`
    (NEAR_REPEAT), each of three words or more: a two-word heading ("For
    tonight") is a name, not a sentence to repeat."""
    import difflib
    theirs = [w for w in (_words(s) for s in _SENTENCE_RE.split(card or "")) if len(w) >= 3]
    for s in _SENTENCE_RE.split(line or ""):
        mine = _words(s)
        if len(mine) < 3:
            continue
        for other in theirs:
            if difflib.SequenceMatcher(None, mine, other, autojunk=False).ratio() >= NEAR_REPEAT:
                return True
    return False


def card_says(cards: dict, name: str, text: str, says) -> None:
    """Keep one card of the payload in `cards`: its text and the facts it
    states, typed ([kind, value])."""
    if text:
        cards[name] = {"text": str(text), "says": sorted(([k, v] for k, v in says), key=lambda c: json.dumps(c))}


def lead_says(ld: dict, f: dict | None = None) -> set[tuple]:
    """The facts a lead states, typed as the cards' are: a card that states
    one of them gets the wording check (repeats)."""
    kind, f = ld.get("lead"), f or {}
    out: set[tuple] = set()
    if kind == "problem":
        out.add(("problem", True))
    elif kind == "overdue":
        out.add(("overdue", ld.get("overdue")))
    elif kind in ("due", "due_tomorrow"):
        out.add((kind, ld.get("due")))
    elif kind == "away":
        out.add(("mode", ld.get("mode")))
        if ld.get("what"):
            out.add(("cannot_wait", True))
        if ld.get("when"):
            out.add(("when", ld["when"]))
    elif kind == "evening":
        out.add(("when", ld.get("when")))
        if "left" in ld:
            out.add(("left", ld["left"]))
        if ld.get("back"):
            out.add(("back", ld["back"]))
    elif kind == "news":
        out |= {(k, ld[k]) for k in ("closed", "drafted") if ld.get(k)}
    elif kind == "left":
        out.add(("left", ld.get("left")))
    elif kind == "calendar":
        if ld.get("starts"):
            out.add(("tomorrow_at" if ld.get("tomorrow") else "starts", ld["starts"]))
        out |= {(k, ld[k]) for k in ("busy_until", "next_at", "last_starts_at", "meetings_end_at") if ld.get(k)}
        if ld.get("open") and (ld.get("busy_until") or not ld.get("next_at")):
            out.add(("day_open", True))
    if kind in ("overdue", "due", "due_tomorrow") and _rest(f):
        out.add(("back", f.get("back")))
    return out


def repeats(line: str, ld: dict, cards: dict | None, f: dict | None = None, every: bool = False) -> str:
    """The card a line nearly repeats, or "": a template line is checked
    against the cards that state one of the lead's facts (lead_says, with
    `f` for the evening's tail); sharing a fact is allowed, sharing the
    sentence is not. A model's line (`every`) may say anything, so every
    card is checked."""
    said = lead_says(ld, f)
    for name, card in (cards or {}).items():
        if (every or said & {tuple(x) for x in card.get("says") or []}) and near_repeat(line, card.get("text", "")):
            return name
    return ""


def _lines(f: dict, tone: str, day_key: str) -> list[str]:
    """Every way the template may say the lead, the one it prefers first: the
    part of the day first on the first look of the day, and the evening's
    "The list can wait" with the whole list."""
    ld = _lead_of(f)
    voice = "facts" if tone == "facts" or quiet(f) else tone
    out = []
    for line in _LINES.get(ld["lead"], _line_first)(ld, f, voice, f"{day_key}:{ld['lead']}"):
        if not line:
            out.append(line)  # nothing to say: no greeting word either
            continue
        if f.get("part_of_day") in ("evening", "night") and f.get("shape") != "evening" and f.get("back") \
                and ld["lead"] in WAIT_LEADS and int(f.get("left") or 0) > 1:
            line += f" The list can wait {f['back']}."
        if voice != "facts" and f.get("first_look") and f.get("part_of_day") in HI:
            line = f"{HI[f['part_of_day']]} {line}"
        out.append(line)
    return out


def say(f: dict, tone: str, day_key: str) -> str:
    """The lead's line: the first way to say it that nearly repeats no card
    stating the same fact (repeats, `f["cards"]`); "" when each does."""
    ld = _lead_of(f)
    return next((line for line in _lines(f, tone, day_key) if not repeats(line, ld, f.get("cards"), f)), "")


def template(f: dict, tone: str, day_key: str) -> str:
    """The code-built greeting: the lead in plain words (the facts tone, and
    any time quiet() holds), else in the tone, said in a way no card on the
    page says it (say). Every number comes from `f`, and none is the size
    of the list."""
    return say(f, tone, day_key) or _lines(f, tone, day_key)[0]


# The leads after which, in the evening or at night with the whole list
# (no short list after work), the line says when the list comes back.
WAIT_LEADS = frozenset({"news", "due_tomorrow", "calendar", "first"})


def _working(f: dict) -> bool:
    """A time to nudge him toward the list: the morning or the afternoon,
    never after work, in the evening or at night."""
    return f.get("part_of_day") in ("morning", "afternoon") and f.get("shape") != "evening"


def _rest(f: dict) -> str:
    """After work, with something held for later: when it comes back."""
    if f.get("shape") == "evening" and f.get("held") and f.get("back"):
        return f" The rest waits {f['back']}."
    return ""


# Each lead's ways to say it, the one it prefers first; a later one says
# the same lead another way, for when the first nearly repeats a card.

def _line_problem(ld: dict, f: dict, voice: str, key: str) -> list[str]:
    """The red light's problem in its own words (`what`: a condition's
    title, or how many), and "This page may be out of date." only when it
    stales Home (`stale`: Tacitus or its intake not running). A lead from
    before the words (no `what`) keeps the old line."""
    what = str(ld.get("what") or "").strip().rstrip(".")
    if not what:
        return [f"{_brand.assistant()} needs a look. This page may be out of date.",
                f"Something is wrong on {_brand.assistant()}'s side. This page may be out of date."]
    stale = " This page may be out of date." if ld.get("stale") else ""
    return [f"{_cap(what)}.{stale}", f"On {_brand.assistant()}'s side: {what[:1].lower() + what[1:]}.{stale}"]


def _line_overdue(ld: dict, f: dict, voice: str, key: str) -> list[str]:
    n, what = int(ld.get("overdue") or 1), ld.get("what") or ""
    head = f"{_cap(what or 'something')} is overdue." if n == 1 else \
        f"{n} things are overdue{f', {what} first' if what else ''}."
    if f.get("shape") == "evening":
        return [head + _rest(f), head]
    return [head + (" Start there." if _working(f) else "")]


def _line_due(ld: dict, f: dict, voice: str, key: str) -> list[str]:
    n, what = int(ld.get("due") or 1), ld.get("what") or ""
    day = "tomorrow" if ld["lead"] == "due_tomorrow" else "today"
    head = f"{_cap(what or 'something')} is due {day}." if n == 1 else \
        f"{n} things are due {day}{f', {what} first' if what else ''}."
    if f.get("shape") == "evening":
        return [head + _rest(f), head]
    if voice != "breezy" or not _working(f):
        return [head]
    return [head + (" Start with it if you can." if day == "today" else " Today is a good day for it.")]


def _line_away(ld: dict, f: dict, voice: str, key: str) -> list[str]:
    what, when = ld.get("what") or "", ld.get("when") or ""
    if ld.get("mode") == "vacation":
        if what:
            return [f"{_cap(what)} cannot wait. {_brand.assistant()} holds the rest.", f"{_cap(what)} cannot wait."]
        if voice == "facts":
            return ["Nothing is on fire."]
        if voice == "dry":
            return ["Nothing is on fire. You are off."]
        return [_pick(["Nothing is on fire. Go enjoy your time off.", "Nothing is on fire. Close the app and go."],
                      key)]
    hi = "" if voice == "facts" else "Safe travels. "
    if when:
        return [hi + (f"{_cap(what)} is on the list for {when}." if what else f"Nothing needs you {when}.")]
    if what:
        return [f"{hi}{_cap(what)} cannot wait. {_brand.assistant()} holds the rest.", f"{hi}{_cap(what)} cannot wait."]
    return [hi + "Nothing here needs you on the road."]


def _line_evening(ld: dict, f: dict, voice: str, key: str) -> list[str]:
    when, back = ld.get("when") or "now", ld.get("back") or ""
    rest = f" The rest waits {back}." if back else ""
    if ld.get("left") == 0:
        if voice == "facts":
            return [f"Nothing needs you {when}.{rest}", f"All clear for {when}."]
        if voice == "dry":
            return [f"Nothing for {when}.{rest}", f"Nothing for {when}."]
        # the card under it says when the rest comes back
        bye = {"evening": " Enjoy your evening.", "night": " Get some rest."}.get(f.get("part_of_day"), "")
        first = _pick([f"Nothing needs you {when}.", f"All clear for {when}."], key)
        other = f"All clear for {when}." if first.startswith("Nothing") else f"Nothing needs you {when}."
        return [first + bye, other + bye]
    if ld.get("left") == 1:
        quick = "quick thing" if ld.get("quick") else "thing"
        head = f"{'Just one' if voice == 'breezy' else 'One'} {quick} for {when}: {ld.get('what') or 'something'}."
    elif ld.get("quick"):
        head = f"Only quick things are on the list for {when}."
    else:
        head = f"Only what cannot wait is on the list for {when}."
    return [head + rest, head]


def _line_news(ld: dict, f: dict, voice: str, key: str) -> list[str]:
    closed, drafted = int(ld.get("closed") or 0), int(ld.get("drafted") or 0)
    since = ld.get("since") or "Since you last looked"
    wrote = ("wrote a draft" if drafted == 1 else f"wrote {drafted} drafts") if drafted else ""
    send = (" It waits for your Send." if drafted == 1 else " They wait for your Send.") \
        if drafted and voice != "facts" and _working(f) else ""
    out = []
    for verb, noun in (("closed", ""), ("cleared", " from your list")):
        did = [f"{verb} an item{noun}" if closed == 1 else f"{verb} {closed} items{noun}"] if closed else []
        out.append(f"{since}, {_brand.assistant()} {' and '.join(did + ([wrote] if wrote else []))}.{send}")
    return list(dict.fromkeys(out))


def _line_left(ld: dict, f: dict, voice: str, key: str) -> list[str]:
    if ld.get("left"):
        what = f": {ld['what']}" if ld.get("what") else ""
        return [f"Just one thing left{what}." if voice == "breezy" else f"One thing left{what}."]
    # nothing left is the clear card's to say; facts from before leads still
    # say it plainly, never with a cheer
    return ["Nothing waits for you.", "All clear."]


def _line_calendar(ld: dict, f: dict, voice: str, key: str) -> list[str]:
    if ld.get("starts"):
        return [f"Your calendar starts at {ld['starts']}{' tomorrow' if ld.get('tomorrow') else ''}."]
    if ld.get("busy_until"):
        head = f"You are in meetings until {ld['busy_until']}."
        return [head + " Then your day is open.", head] if ld.get("open") else [head]
    if ld.get("next_at"):
        if ld.get("long"):
            return [f"Nothing is on your calendar until {ld['next_at']}." + (
                " That is a good stretch for the list." if voice == "breezy" and _working(f) else "")]
        return [f"Your next meeting is at {ld['next_at']}." + (" It is the last one today." if ld.get("last") else "")]
    if ld.get("last_starts_at"):
        return [f"Your {ld['last_starts_at']} is the last meeting today."]
    if ld.get("meetings_end_at"):
        return [f"Your last meeting today ends at {ld['meetings_end_at']}."]
    return ["Your calendar is clear for the rest of the day." if ld.get("had")
            else "Nothing is on your calendar today."]


def _line_insight(ld: dict, f: dict, voice: str, key: str) -> list[str]:
    # the push level's words (home_insight.lines); after work a push reads as plain
    return _insight.lines(ld, str(f.get("level") or DEFAULT_LEVEL), after=f.get("shape") == "evening")


def _line_first(ld: dict, f: dict, voice: str, key: str) -> list[str]:
    what = ld.get("what") or ""
    if not what:
        return ["Start at the top of your list."]
    if voice == "facts":
        return [f"First on your list: {what}."]
    return [_pick([f"First up is {what}.", f"{_cap(what)} is first on your list."], key)]


def _line_hello(ld: dict, f: dict, voice: str, key: str) -> list[str]:
    # no lead holds: the line says nothing, which is better than filler
    return [""]


_LINES = {"problem": _line_problem, "overdue": _line_overdue, "due": _line_due, "due_tomorrow": _line_due,
          "away": _line_away, "evening": _line_evening, "insight": _line_insight, "news": _line_news,
          "left": _line_left, "calendar": _line_calendar, "first": _line_first, "hello": _line_hello}
assert set(_LINES) == set(LEADS) | {"hello"}


_BAD_LINE = re.compile(r"[\u2014\u2013\n\r\"*#`<>\[\]{}]|https?:|@")


# How a line counts items: a number (a digit or a word, "a" for one) before
# a noun for items, maybe with a word or two between ("two quick replies").
# The noun says which part of the list it counts; "things", "items" and a
# bare "6 left" are the whole of it; "drafts" are the drafts Tacitus wrote.
# A vague count ("a few replies") cannot be checked.
_NUMBER_WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen twenty".split())}
_COUNT_WORDS = {**_NUMBER_WORDS, "no": 0, "a": 1, "an": 1, "single": 1, "both": 2}
_VAGUE = ("a few", "a couple of", "a couple", "a handful of", "a bunch of", "a pile of", "lots of",
          "plenty of", "several", "some", "many", "few")
_PART = {"reply": "replies", "replies": "replies", "answer": "replies", "answers": "replies",
         "email": "replies", "emails": "replies", "message": "replies", "messages": "replies",
         "tap": "taps", "taps": "taps", "request": "taps", "requests": "taps", "button": "taps",
         "buttons": "taps", "approval": "taps", "approvals": "taps",
         "task": "todos", "tasks": "todos", "to-do": "todos", "to-dos": "todos", "todo": "todos",
         "todos": "todos", "chore": "todos", "chores": "todos",
         "question": "questions", "questions": "questions", "decision": "questions",
         "decisions": "questions",
         "draft": "drafted", "drafts": "drafted",
         "thing": "left", "things": "left", "item": "left", "items": "left",
         # "the 2 important ones": counted where the clause names important or small items
         "ones": "ones",
         # a bare count of what is left: "6 left", "6 to go", "6 are yours"
         "left": "left", "to go": "left", "remain": "left", "remaining": "left", "waiting": "left",
         "yours": "left", "on your list": "left"}
_COUNT_RE = re.compile(
    r"\b(" + "|".join(sorted(map(re.escape, _VAGUE), key=len, reverse=True)) + r"|\d+|"
    + "|".join(sorted(_COUNT_WORDS, key=len, reverse=True)) + r")\s+(?:[a-z]+\s+){0,2}?("
    + "|".join(sorted(map(re.escape, _PART), key=len, reverse=True)) + r")\b", re.I)
# What a clause says its count is: done, drafted, overdue, due or held;
# else what is left. A verb before the count says done or drafted, the
# nearer one winning ("closed 3 items and wrote 2 drafts").
_DONE_RE = re.compile(r"\b(handled|done|did|finished|closed|cleared|sorted|answered|sent|took care|"
                      r"taken care|wrapped|knocked out|behind you)\b", re.I)
# A verb of doing right after the counted noun ("31 newer items closed",
# "2 replies were sent"), never further on ("3 things left to get done").
_DONE_AFTER_RE = re.compile(r"^\s+(?:were\s+|was\s+|got\s+|have\s+been\s+|had\s+been\s+)?"
                            r"(closed|done|finished|handled|cleared|sorted|answered|sent)\b", re.I)
_DRAFTED_RE = re.compile(r"\b(drafted|wrote|written|drafts?)\b", re.I)
_OVERDUE_RE = re.compile(r"\b(overdue|late|past due)\b", re.I)
_DUE_RE = re.compile(r"\bdue\b", re.I)
_HELD_RE = re.compile(r"\b(hold|holds|held|until you are back|when you are back|for later)\b", re.I)
# An insight's clause about important items, or about the small or newer
# ones beside them (home_insight): its count is that insight's.
_IMPORTANT_RE = re.compile(r"\b(important|matters?|big|bigger)\b", re.I)
_SMALL_RE = re.compile(r"\b(small|smaller|minor|newer)\b", re.I)
_CLAUSE_RE = re.compile(r"[.;:!?,]|\bbut\b|\bwhile\b", re.I)


def _last(rx: re.Pattern, text: str) -> int:
    """Where the last match of `rx` in `text` starts, -1 for none."""
    found = [m.start() for m in rx.finditer(text)]
    return found[-1] if found else -1


def counts_ok(line: str, f: dict) -> bool:
    """Whether every count of items in `line` is true to the facts, so a line
    never makes the list sound smaller or bigger than it is. The item the
    lead names (its `what`, "a reply") is a name, not a count. A count with
    a verb of doing before it, or right after its noun ("12 newer items
    closed"), is the day's done count, Tacitus's part, what it closed since
    the last visit or what an insight counts closed; after a verb of
    drafting, or of drafts, the drafts it wrote; in a clause about what is
    overdue, due or held, that count; in a clause about important items, an
    insight's count of them, and about small ones, its count of those. Of
    what is left, a part (replies, taps, to-dos) is that part's own count,
    and the line names the whole ("6 things") or parts that add up to it. A
    vague count is refused."""
    left = int(f.get("left") or 0)
    parts_true = {"replies": f.get("replies"), "taps": f.get("taps"), "todos": f.get("todos"),
                  "questions": f.get("questions")}
    done_true = {f.get(k) for k in ("done_today", "done_by_tacitus", "closed", "closed_since",
                                    "important_closed", "each_day")} - {None}
    important_true = {f.get(k) for k in ("important_left", "important_closed", "each_day")} - {None}
    small_true = {f.get(k) for k in ("closed", "closed_since")} - {None}
    what = str(f.get("what") or "")
    if what:
        line = re.sub(rf"\b{re.escape(what)}\b", "it", line, flags=re.I)
    whole, parts = [], []
    for clause in _CLAUSE_RE.split(line):
        overdue, due, held = _OVERDUE_RE.search(clause), _DUE_RE.search(clause), _HELD_RE.search(clause)
        big, small = _IMPORTANT_RE.search(clause), _SMALL_RE.search(clause)
        for m in _COUNT_RE.finditer(clause):
            word, part = m.group(1).lower(), _PART[m.group(2).lower()]
            if word in _VAGUE:
                return False
            n = int(word) if word.isdigit() else _COUNT_WORDS[word]
            before = clause[:m.start()]
            did, drafted = _last(_DONE_RE, before), _last(_DRAFTED_RE, before)
            if did < 0 and drafted < 0 and part != "drafted" and _DONE_AFTER_RE.match(clause[m.end():]):
                did = len(before)
            if part == "drafted" or drafted > did:
                if n != f.get("drafted"):
                    return False
            elif did >= 0:
                if n not in done_true:
                    return False
            elif overdue:
                if n != f.get("overdue"):
                    return False
            elif due:
                if n != f.get("due"):
                    return False
            elif held:
                if n != f.get("held"):
                    return False
            elif big:
                if n not in important_true:
                    return False
            elif small:
                if n not in small_true:
                    return False
            elif part in ("left", "ones"):
                whole.append(n)
            else:
                if n != parts_true.get(part):
                    return False
                parts.append(n)
    if whole:
        return all(n == left for n in whole)
    return not parts or sum(parts) == left


def checked_line(text: str, f: dict) -> str:
    """The model's line, or "" when it is not one line, too long, holds a
    number the facts do not (a time's digits count; so does a number in
    words), or counts the list in a way the facts do not (counts_ok). With
    a lead in `f` (Home's facts), the line is checked against what the
    model was given (writer_facts): a count of what is left, or of the
    day's done, is not in them."""
    if isinstance(f.get("lead"), dict):
        f = writer_facts(f)
    raw = str(text or "").strip().strip("\"'")
    line = " ".join(raw.split())
    if not line or "\n" in raw or len(line) > GREETING_MAX or _BAD_LINE.search(line):
        return ""
    allowed = set()
    for v in f.values():
        allowed.update(_NUM_RE.findall(str(v)))
    said = _NUM_RE.findall(line) + [str(_NUMBER_WORDS[w]) for w in re.findall(r"[a-z]+", line.lower())
                                     if w in _NUMBER_WORDS and w != "one"]
    if any(n not in allowed for n in said) or not counts_ok(line, f):
        return ""
    return line


def greeting_prompt(f: dict, tone: str, liked: list[str], disliked: list[str]) -> str:
    """The prompt for the owner's model: the lead in plain words (the facts
    tone's line at the plain push level) and writer_facts(), never the size
    of the list, and how hard to push (the level, f["level"])."""
    voice = {"breezy": "friendly and light, a little cheeky, like a good assistant you run into at "
                       "the water cooler",
             "dry": "deadpan and short, a dry wit"}[tone]
    level = f.get("level") if f.get("level") in LEVELS else DEFAULT_LEVEL
    if f.get("shape") == "evening" and level == "push":
        level = "plain"   # the work day is over: no push
    say = writer_facts(f) if isinstance(f.get("lead"), dict) else f
    lines = [
        "Write the one line that greets the owner on the Home screen of their assistant app.",
        f"Tone: {voice}.",
        _insight.LEVEL_WORDS[level],
        "Say one thing: the point below, the way a good assistant mentions it in passing.",
        f"The point, in plain words: {template({**f, 'level': DEFAULT_LEVEL}, 'facts', '')}",
        "Facts (the only things you may say; every number you write must be one of these):",
        json.dumps(say, sort_keys=True),
        "Right under your line the screen shows how many things are done and how many are left, and the "
        "list itself. Never say how many things are left or done today, and do not list them.",
        "Rules: one line, at most 90 characters, plain words, no names, no emoji, no quotes, "
        "no dash between clauses. Do not invent a number, a meeting or a task.",
    ]
    if _lead_of(f).get("lead") == "insight":
        lines.append("The point is a pattern in the owner's own work, counted from the record: important "
                     "items are the dated project work, the priority items, the letters and reviews, and "
                     "the mail from the people he named; small items are the rest. Say it as a short "
                     "observation with its numbers as given. Never blame him or anyone else.")
    if f.get("shape") == "evening":
        lines.append(f"The owner's work day is over: what is left is only what he can do in a minute or two "
                     f"{f.get('when', 'now')}, or what cannot wait. The rest waits {f.get('back', 'for the morning')}. "
                     "Do not push him to work.")
    if liked:
        lines.append("Lines the owner liked: " + " | ".join(liked[-4:]))
    if disliked:
        lines.append("Lines the owner did not like: " + " | ".join(disliked[-4:]))
    lines.append("Write only the line.")
    return "\n".join(lines)


# ── the whole payload ────────────────────────────────────────────────

def build(src: Sources) -> dict:
    """Home as the app draws it, from `src` alone. The greeting is the
    template's; Home.payload() puts the model's line in where it has one.
    `held` is one folded list (`fold` says its words): what the evening
    keeps for the morning, what travel or a vacation keeps for later, then
    the rows the owner holds (on_hold, "Open, not now"); the counts the
    mode line says are travel's alone.

    After work (evening(): an evening, a weekend, a day off, the hours
    before his day begins; the setting on) the list is the short one
    (for_now), smallest first, the rest held for the morning in the one
    fold; the greeting and the headings say so, and in place of the next
    gap the next work day's first event and the top held item. A device
    that asked for the whole list this evening (`full`, the evening's key)
    gets the day's shape, with the way back. After work Home is short:
    no question of the day (it comes back with the work day), and Since
    you last checked in and So far today fold to a line each (`shape`).

    The words and the owner's day run on one clock, where he is (here):
    on a trip in another zone his evening is the evening there."""
    evs = events(src)
    md = mode(src, evs)
    listed = _left_all(src)
    every = [x for x in listed if x.get("_seen") != "quiet"]
    todo = [x for x in every if x["id"] not in src.hidden]
    got = done(src)
    today, local = _today(src), _day(src)
    if md["kind"] == "normal":
        shown = todo
    elif md["kind"] == "travel" and md["until"]:
        back = datetime.combine(date.fromisoformat(md["until"]) + timedelta(days=1), datetime.min.time(),
                                src.zone).timestamp()
        shown = [x for x in todo if x["urgency"] == "overdue" or (x["due"] is not None and x["due"] < back)]
    else:
        shown = [x for x in todo if x["fire"]]
    away = [x for x in todo if x not in shown]
    mode_out = dict(md)
    if md["kind"] != "normal":
        mode_out.update(line=mode_line(md, len(shown), len(away), today), held=len(away))
    wd = workday(src, evs)
    eve = evening(src, md, wd)
    after = eve["on"] and not eve["full"]
    morning: list[dict] = []
    if after:
        ceiling = _setting("home.evening_minutes", EVENING_MINUTES)
        keep = [x for x in shown if for_now(x, eve["next"], ceiling)]
        morning = [x for x in shown if x not in keep]
        shown = sorted(keep, key=lambda x: int(x.get("mins") or 0))  # smallest first; the day's order within
    # what the owner holds (his Not done) folds in after what the evening and travel hold,
    # then what is still open with nothing new (still_open)
    holding = on_hold(src)
    mine = [x for x in holding if x["id"] not in src.hidden]
    quiet_all = [x for x in listed if x.get("_seen") == "quiet"]
    quiet_ = [x for x in quiet_all if x["id"] not in src.hidden]
    held = morning + away + mine + quiet_
    src.listed = {"left": todo, "held": mine, "done": got, "quiet": quiet_,
                  "hidden": [x for x in every + holding + quiet_all if x["id"] in src.hidden],
                  "shown": shown, "away": away, "morning": morning, "mode": md["kind"],
                  "shape": "evening" if after else "day"}
    gap = None if after else next_gap(src, evs, shown)
    # The gap is for fitting the list in: none with nothing left, or on vacation.
    nxt = gap if (gap and shown and md["kind"] != "vacation") else None
    # what got done since the visit before this one: Since you last checked in
    gone = done(src, _ts((src.checkin or {}).get("prev")) or src.now)
    since_ = since(src, todo, gone)
    sky = _sky.tile(src, md)
    when = eve["when"] if after else ""
    back = _back(wd["next"], src) if wd is not None else ""
    clear_ = clear(md, after, when, back, bool(shown), bool(morning))
    # After work, in place of the gap: what the next work day starts with.
    tmr = tomorrow(src, evs, wd, (morning + away)[0] if morning + away else None) if after else None
    tmr_says = tmr.pop("says", []) if tmr else []
    fold_ = fold(md, back, after, len(morning), len(away), len(mine), len(quiet_))
    words = (f"for {when}" if after else "left for you")
    # A close made without asking stays listed a day longer; today's count leaves it out.
    did = sum(1 for g in got if not g.get("earlier"))
    tally = {"done": did, "left": len(shown), "say": f"{'thing' if len(shown) == 1 else 'things'} {words}",
             "label": f"{did} done today, {len(shown)} {words}"}
    # What each card on the page says, and the facts it states, typed: the
    # greeting may share a card's fact, never its sentence (repeats).
    cards: dict = {}
    card_says(cards, "tally", tally["label"], {("left", len(shown)), ("done", did)}
              | ({("when", when)} if after else set()))
    if clear_:
        card_says(cards, "clear", f"{clear_['head']} {clear_['line']}",
                  {("left", 0)} | ({("when", when), ("back", back)} if after and morning else set()))
    if nxt:
        card_says(cards, "next", nxt["line"], {tuple(x) for x in nxt.get("says") or []})
    if since_:
        card_says(cards, "since", " ".join(x["text"] for x in since_["lines"]),
                  {tuple(x) for x in since_.get("says") or []})
    if md["kind"] != "normal":
        card_says(cards, "mode", mode_out["line"],
                  {("mode", md["kind"])} | ({("held", len(away))} if away else set())
                  | ({("cannot_wait", True)} if md["kind"] == "travel" or shown else set()))
    if (src.light or "ok") == "problem":
        card_says(cards, "alert", ALERT_LINE, {("problem", True)})
    if sky and sky.get("line"):
        card_says(cards, "sky", sky["line"], {("weather", str(sky["line"]))})
    if after:
        card_says(cards, "heading", f"For {when}", {("when", when)})
    if fold_ and fold_.get("line"):
        card_says(cards, "fold", fold_["line"], {("back", back)} if after and morning else set())
    if tmr:
        card_says(cards, "tomorrow", tmr["line"], {tuple(x) for x in tmr_says})
    tone = src.tone if src.tone in TONES else DEFAULT_TONE
    f = facts(src, todo, got, md, gap, shown, eve if after else None)
    if wd is not None and "back" not in f:
        f["back"] = back
    f["cards"] = cards
    day_key = f"{local.isoformat()}:{f['part_of_day']}"
    cands = leads(src, shown=shown, morning=morning, md=md, eve=eve, after=after, evs=evs, gone=gone,
                  listed=todo + quiet_)
    f["lead"] = dict(choose(usable(cands, f, tone, day_key), src.seen))
    if f["lead"]["lead"] == "insight":
        # which fact it is (home_insight.fresh, Home._saw): never in what the model reads
        f["insight"] = {"kind": f["lead"].get("kind"), "key": src.insight_keys.get(lead_key(f["lead"]), "")}
    greet = template(f, tone, day_key)
    plain = quiet(f) or tone == "facts" or not greet
    q = question(src)
    if (md["kind"] != "normal" or after) and q:
        q = None  # a question waits for a normal day, and for the work day
    reps = sorted((r for r in src.reports or [] if r.get("text") and r.get("kind") in REPORTS
                   and _local_day(float(r.get("at") or 0), src.zone) == today), key=lambda r: -float(r["at"]))
    if src.one_list:
        items = _items()
        for x in shown + held:
            x["_acts"] = items.row_acts(src, x)
    out = {
        "as_of": src.now,
        # when what this says stops being true: the next part of the day,
        # midnight, an event's start or end, the work day's end or start
        "stale_after": _stale_after(src, evs, wd),
        "date": local.isoformat(),
        "day": f"{local.strftime('%A')}, {local.strftime('%B')} {local.day}",
        # "evening" after work: the app folds Since you last checked in and
        # So far today to a line each
        "shape": "evening" if after else "day",
        # "plain" with no text: nothing holds, the line says nothing and asks no model
        "greeting": {"text": greet, "by": "code", "tone": tone, "plain": plain},
        "facts": f,
        "mode": mode_out,
        "tally": tally,
        "heads": {"left": f"For {when}" if after else "Left for you"},
        "left": [_public(x) for x in shown],
        "held": [_public(x) for x in held],
        "fold": fold_,
        "done": [_public(d) for d in got],
        "next": nxt,
        "tomorrow": tmr,
        # After work: the way to the whole list this evening and back
        # (the app keeps the key for this evening only).
        "evening": {"key": eve["key"], "full": eve["full"],
                    "button": "Show the short list" if eve["full"] else "Show the whole list"}
        if eve["on"] else None,
        "since": since_,
        "calendar": [{**{k: e[k] for k in ("title", "start", "end", "all_day")}, "past": e["end"] <= src.now}
                     for e in evs if e["day"] == local.isoformat()],
        "question": q,
        "reports": [{"kind": r["kind"], "title": REPORTS[r["kind"]], "text": r["text"], "at": r["at"]}
                    for r in reps],
        "clear": clear_,
        # The post's own line when its pre-send review did not run.
        "unchecked": next((v["review"]["note"] for v in views(src)
                           if (v.get("review") or {}).get("note")), ""),
        "light": src.light or "ok",
        # The sky where the owner is, ready to draw (sky.py), or None.
        "sky": sky,
        # The commute card, ready to draw (commute.card), or None.
        "commute": commute_card(src, md, wd),
    }
    return out


def commute_card(src: Sources, md: dict, wd: dict | None) -> dict | None:
    """The commute card as commute.card built it, where it shows: on a
    normal day (travel and a vacation hold the work), and never once
    today's work day has ended (the evening's shape). Before the work day
    begins it shows: that is the commute. None where it does not."""
    c = src.commute or {}
    if not c.get("show") or md["kind"] != "normal":
        return None
    if wd is not None and wd.get("ends") is not None and src.now >= wd["ends"]:
        return None
    return c


STILL_OPEN = "Still open"
STILL_OPEN_LINE = "Nothing new on these since you saw them. Each comes back when something changes, or in a week."


def fold(md: dict, back: str, after: bool, morning: int, away: int, mine: int,
         quiet: int = 0) -> dict | None:
    """The words of the one fold at the foot of Home: {"summary" (its
    count in it), "label" (the list's name), "line" (when it comes back,
    or "")}; None with nothing in it. After work it is what waits for the
    morning; on a trip, the rest; on a vacation, Peek anyway; else what the
    owner holds, "Open, not now", and what is still open with nothing new
    since he saw it (`quiet`, still_open), "Still open"."""
    n = morning + away + mine + quiet
    if not n:
        return None
    if quiet and not (morning or away) and md["kind"] == "normal":
        line = STILL_OPEN_LINE + (f" Above them, {_n(mine, 'thing')} you set aside." if mine else "")
        return {"summary": f"{STILL_OPEN} ({n})", "label": STILL_OPEN, "line": line}
    if md["kind"] == "vacation":
        return {"summary": "Peek anyway", "label": "Held for later", "line": ""}
    if after and morning and md["kind"] == "travel":
        return {"summary": f"Show the rest ({n})", "label": "Held for later",
                "line": f"These wait {back}, or for when you are back."}
    if md["kind"] == "travel":
        return {"summary": f"Show the rest ({n})", "label": "Held for later", "line": ""}
    if after and morning:
        line = f"These wait {back}." + (f" Below them, {_n(mine, 'thing')} you set aside." if mine else "")
        head = back[:1].upper() + back[1:]
        return {"summary": f"{head} ({n})", "label": head, "line": line}
    return {"summary": f"Open, not now ({n})", "label": "Open, not now", "line": ""}


def clear(md: dict, after: bool, when: str, back: str, shown: bool, morning: bool) -> dict | None:
    """The card when nothing is left to show on a normal day: {"head",
    "line"}; None on a trip or a vacation (the mode says it) or with
    something to show. After work with the rest held, it says when it
    comes back."""
    if shown or md["kind"] != "normal":
        return None
    if after and morning:
        return {"head": f"Nothing needs you {when}.", "line": f"The rest waits {back}."}
    return {"head": "You are clear for today.",
            "line": "Nothing waits for you. Close the app and go do something else."}


def _stale_after(src: Sources, evs: list[dict], wd: dict | None) -> float:
    """The first moment after now when what Home says goes out of date:
    the next part of the day (part_of_day's hours), midnight, a timed
    event's start or end, the work day's end or the next one's start."""
    now, zone = src.now, here(src)
    day = _day(src)
    marks = [datetime.combine(d, datetime.min.time().replace(hour=h), zone).timestamp()
             for d in (day, day + timedelta(days=1)) for h in (0, 4, 12, 17, 22)]
    marks += [t for e in evs if not e["all_day"] for t in (e["start"], e["end"])]
    if wd:
        marks += [t for t in (wd.get("ends"), wd.get("next")) if t]
    return min(t for t in marks if t > now)


def mode_line(md: dict, shown: int, held: int, today: date) -> str:
    until = ""
    if md.get("until"):
        try:
            until = _day_name(date.fromisoformat(md["until"]), today)
        except ValueError:
            until = ""
    back = f" until {until}" if until and until != "today" else ""
    keep = f" {_brand.assistant()} holds {_n(held, 'other thing')} for when you are back." if held else ""
    if md["kind"] == "vacation":
        if not shown:  # the tally says nothing is left
            return f"You are off{back}." + keep
        return f"You are off{back}. Only what cannot wait shows here." + keep
    where = "away" if md.get("why") != "time zone" else "in another time zone"
    return f"You are {where}{back}. Only what cannot wait shows here." + keep


def _public(x: dict) -> dict:
    """An item as the app gets it: its `ref` (the id GET /api/home/item
    takes), and nothing of the bot's own (`mins`, the `_` keys that name
    the row, the reply, the request behind it)."""
    out = {k: v for k, v in x.items() if k != "mins" and not k.startswith("_")}
    out["ref"] = x["id"]
    if x.get("_acts"):
        out["acts"] = x["_acts"]  # one list: the buttons on its folded row
    return out


def signature(p: dict) -> str:
    """What makes two payloads the same for the `home` event: everything but
    the time it was read and the minutes the next gap counts down (the app
    reads Home again every few minutes while it shows)."""
    key = {k: v for k, v in p.items() if k not in ("as_of", "next", "facts")}
    nxt = p.get("next") or {}
    key["next"] = [(nxt.get("event") or {}).get("start"), nxt.get("fits")]
    key["facts"] = {k: v for k, v in (p.get("facts") or {}).items() if k != "minutes_free"}
    return hashlib.sha256(json.dumps(key, sort_keys=True, default=str).encode()).hexdigest()[:16]


# ── the live side ────────────────────────────────────────────────────

def _ea_dir() -> Path:
    try:
        import owner_trust
    except ModuleNotFoundError:
        from preprocessor import owner_trust
    try:
        return owner_trust.ea_dir()
    except Exception:
        return Path(os.environ.get("EA_DIR", Path.home() / ".ea"))


class _Briefing:
    """briefing-latest.json, read again only when its time stamp changes."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.mtime: float | None = None
        self.data: dict = {}

    def read(self) -> dict:
        try:
            mtime = self.path.stat().st_mtime
        except OSError:
            return self.data
        if mtime == self.mtime:
            return self.data
        try:
            import briefing_copy
        except ModuleNotFoundError:
            from preprocessor import briefing_copy
        # the whole owner-private copy of this run's file (Home is the owner's)
        text = briefing_copy.read_text(self.path)
        try:
            data = json.loads(text) if text else {}
        except ValueError:
            data = {}
        self.data = data if isinstance(data, dict) else {}
        self.mtime = mtime
        return self.data


def card_place(block: dict | None, default: str = DEFAULT_CARDS) -> str:
    """Where a card a conversation asked for goes (CARD_PLACES): the block's
    `cards`; with none, `default`, the front end's (cards_default: "thread"
    for a new install, "dm" for one from before this choice, which keeps its
    cards gathered in the DM, On Home). A block that says `"one_list":
    false` (the old In Action requests, which stored "dm") keeps its cards
    gathered too, now On Home, with or without its `cards`."""
    block = block if isinstance(block, dict) else {}
    if block.get("cards") in CARD_PLACES:
        return block["cards"]
    if block.get("one_list") is False:
        return "dm"
    return default if default in CARD_PLACES else DEFAULT_CARDS


def cards_default(fe) -> str:
    """The front end's default for Where you answer (WebFrontend.cards_default),
    DEFAULT_CARDS for one without it or when it fails."""
    got = getattr(fe, "cards_default", None)
    try:
        return got() if callable(got) else DEFAULT_CARDS
    except Exception:
        return DEFAULT_CARDS


def home_settings(cfg: dict | None, cards: str = DEFAULT_CARDS) -> dict:
    """The web block's `home` settings with their defaults: {"tone", "push",
    "briefing", "one_list", "cards", "evening"}. `push` (LEVELS) is how hard
    the line at the top pushes, plain unless the block says otherwise. `one_list` is
    always true: the owner answers on Home (WebFrontend.one_list), and a
    block's `"one_list": false` (the old In Action requests, a list the app
    no longer has) keeps its cards gathered in the DM: On Home (card_place).
    `cards` (card_place, with `cards` the front end's default) is where a
    card a conversation asked for goes: "thread" puts it in that
    conversation (WebFrontend.cards_in_thread). `evening` (true unless the block says false)
    is the short list after work (build, evening()). `registry`
    (REGISTRY_MODES) is there only when the block sets it to other than
    "off"; the Settings page never shows it and a save keeps it."""
    block = (cfg or {}).get("home") if isinstance(cfg, dict) else None
    block = block if isinstance(block, dict) else {}
    tone = block.get("tone") if block.get("tone") in TONES else DEFAULT_TONE
    push = block.get("push") if block.get("push") in LEVELS else DEFAULT_LEVEL
    place = block.get("briefing") if block.get("briefing") in BRIEFING_PLACES else DEFAULT_BRIEFING
    out = {"tone": tone, "push": push, "briefing": place, "one_list": True,
           "cards": card_place(block, cards), "evening": block.get("evening") is not False}
    if block.get("registry") in REGISTRY_MODES and block["registry"] != DEFAULT_REGISTRY:
        out["registry"] = block["registry"]
    if block.get("commute") in COMMUTE_MODES and block["commute"] != DEFAULT_COMMUTE:
        out["commute"] = block["commute"]
    return out


# The Settings page's words for where the owner answers (a radio's value:
# one list and where a conversation's card goes) and for after work, and
# back. "requests" (In Action requests, from an older copy of the app: the
# cards gathered in one place) saves as On Home, as card_place reads a block
# that holds it.
ANSWER_PLACES = {"thread": (True, "thread"), "home": (True, "dm"), "requests": (True, "dm")}
EVENING_SHAPES = {"short": True, "whole": False}


def _page(settings: dict) -> dict:
    """The settings as the Settings page reads them: `answers` "thread" or
    "home" for the card's place, `evening` "short" or "whole"; never
    `registry` or `commute`."""
    out = {k: v for k, v in settings.items()
           if k not in ("one_list", "cards", "registry", "evening", "commute")}
    out["answers"] = "thread" if settings.get("cards", DEFAULT_CARDS) == "thread" else "home"
    out["evening"] = "short" if settings.get("evening", True) else "whole"
    return out


class Home:
    """Home as the web front end serves it (WebFrontend.home): the payload
    for a device, a check-in, the owner's vote on the greeting, and the
    tick, which tells the open apps when Home changed."""

    def __init__(self, fe, *, clock: Callable[[], float] = time.time,
                 sources: Callable[..., Sources] | None = None,
                 model: Callable[[str], str | None] | None = None,
                 calibrate: Callable[[str, str], None] | None = None,
                 background: bool = True) -> None:
        self.fe = fe
        self.clock = clock
        self._sources = sources
        self._model = model
        self._calibrate = calibrate
        self.background = background
        self._briefing = _Briefing(_ea_dir() / "state" / "briefing-latest.json")
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[float, dict]] = {}
        self._mails: dict[str, tuple[float, list]] = {}
        self._finds: dict[str, tuple[float, list]] = {}
        self._asked: dict[str, float] = {}
        self._asking: set = set()
        self.settings = home_settings(getattr(fe, "cfg", {}), cards_default(fe))
        # The item registry's shadow: the sources of the tick's build and
        # what the shadow keeps between ticks (_shadow).
        self._registry_src: Sources | None = None
        self._registry_state: dict = {}
        # The item tree's shadow, beside it (_tree_shadow): what it keeps
        # between passes, and its pass when it runs off the tick.
        self._tree_state: dict = {}
        self._tree_thread: threading.Thread | None = None
        # The work record of Home's lists: the sources of the tick's build,
        # and what the last look recorded (kept in Home's store, so a
        # restart records nothing again).
        self._listed_src: Sources | None = None
        self._shown_state: dict | None = None
        items = _items()
        # What only the bot runs for a choice on an item (the Replies card's
        # draft turn and No reply needed, an Outlook link): ea-chat-bot.py sets them.
        self.hooks = items.Hooks()
        self.acts = items.Acts(self)

    # sources

    def sources(self, device_zone: str = "") -> Sources:
        if self._sources is not None:
            return self._sources(device_zone)
        return self._live_sources(device_zone)

    def _live_sources(self, device_zone: str) -> Sources:
        try:
            import user_tz
        except ModuleNotFoundError:
            from preprocessor import user_tz
        zone = user_tz.zone()
        now = self.clock()
        fe, store = self.fe, self.fe.store
        src = Sources(now=now, zone=zone, device_zone=device_zone if _valid_zone(device_zone) else "",
                      tone=self.settings["tone"], level=self.settings.get("push", DEFAULT_LEVEL),
                      dm=fe.dm_channel(fe.owner_id),
                      one_list=bool(getattr(fe, "one_list", False)),
                      evening=bool(self.settings.get("evening", True)))
        src.briefing = self._briefing.read()
        if src.one_list and self.hooks.turns is not None:
            try:
                src.turns = dict(self.hooks.turns() or {})
            except Exception as e:
                log.warning("home: the reply turns could not be read: %s", e)
        if src.one_list and self.hooks.notes is not None:
            try:
                src.notes = [n for n in self.hooks.notes() or [] if isinstance(n, dict)]
            except Exception as e:
                log.warning("home: the notes on items could not be read: %s", e)
        if src.one_list and getattr(self.hooks, "sent", None) is not None:
            try:
                src.sent = [x for x in self.hooks.sent() or [] if isinstance(x, dict)]
            except Exception as e:
                log.warning("home: the sent drafts could not be read: %s", e)
        if src.one_list:
            try:
                src.conversations = _needs(fe)
            except Exception as e:
                log.warning("home: the conversations that need you could not be read: %s", e)
        try:
            src.requests = fe.requests()
        except Exception as e:
            log.warning("home: Action requests could not be read: %s", e)
        try:
            src.replies, src.rows, src.closed = _ledger_reads(zone, now)
            src.open_ids = set(src.rows)
        except Exception as e:
            log.warning("home: the ledger could not be read: %s", e)
        src.history = self.history(now)
        self.seen_items(src)
        try:
            src.travel = _travel()
        except Exception as e:
            log.debug("home: travel mode could not be read: %s", e)
        light = getattr(fe, "light", None)
        if light is not None:
            try:
                src.light, src.light_what, src.light_stale = light_words(light.summary())
            except Exception:
                src.light = ""
        src.reports = self.reports()
        src.checkin = self.checkins()
        self.week_line(src)
        mark_keep(src)
        try:
            hidden = fe.hidden_channels()
            src.recent = [t for t in store.recent(20).get("threads", []) if t.get("channel") not in hidden]
        except Exception:
            src.recent = []
        src.sky = _sky.read(src, self.changed)
        self.new_projects(src)
        return src

    def seen_items(self, src: Sources) -> None:
        """What Home and the briefing showed (item_change's record) and the
        work events on the open rows since a little over a week ago, into
        `src`, for Still open. A read that fails leaves both None: then
        nothing is Still open."""
        if src.rows is None:
            return
        try:
            ic = _change()
            since = datetime.fromtimestamp(src.now, timezone.utc) - ic.WEEK - timedelta(days=1)
            src.showings = ic.load()
            src.events = ic.event_times(list(src.rows), since=ic.stamp(since))
            if src.events is None:
                src.showings = None
        except Exception as e:
            log.warning("home: what Home showed before could not be read: %s", e)
            src.showings = src.events = None

    def note_shown(self, src: Sources) -> None:
        """A device read Home: the items Left for you showed are recorded as
        shown (item_change.note), each fresh when it is new or changed
        since its last showing. Never raises."""
        lines = (src.listed or {}).get("shown") or []
        got = [(str(x.get("_lid") or ""), str(x.get("_conv") or ""), _change().fresh(str(x.get("_seen") or "new")))
               for x in lines if isinstance(x, dict) and x.get("kind") in QUIET_KINDS]
        if got:
            try:
                _change().note(got, now=src.now, by="home")
            except Exception as e:
                log.warning("home: what Home showed was not recorded: %s", e)

    def new_projects(self, src: Sources) -> None:
        """The new projects Home may ask about a room for (room_offers.recent)
        and the owner's Not now on them, into `src`; read only where the
        install opens rooms (the front end's rooms_on, the bot's _rooms_on):
        in the assistant mode Home asks nothing."""
        rooms = getattr(self.fe, "rooms_on", None)
        if not (callable(rooms) and rooms()):
            return
        try:
            src.projects = _room_offers().recent(src.now)
            src.room_not_now = self.rooms_not_now()
        except Exception as e:
            log.warning("home: the new projects could not be read: %s", e)

    def history(self, now: float):
        """The insights' history (home_insight.load: the ledger read-only, the
        VIP list), read at most every HISTORY_EVERY_S; the last read while a
        new one fails, None when none ever came."""
        got = getattr(self, "_history", None)
        if got is not None and now - got[0] < HISTORY_EVERY_S:
            return got[1]
        h = _insight.load(now, owner_signals=OWNER_SIGNALS)
        if h is None:
            return got[1] if got is not None else None
        self._history = (now, h)
        return h

    def week_line(self, src: Sources) -> None:
        """Last week's closing line into `src` (src.week) on a visit that
        follows one from before this week began, where since() shows it:
        built in code from the ledger's history (closure_scorecard.week_line,
        no model) once a week and kept in Home's store (WEEK_STATE), with
        the reply check's line for the same week under "checks"
        (reply_check_report.week_line, from its log). A read that fails
        shows no line."""
        prev = _ts((src.checkin or {}).get("prev"))
        if not prev or prev >= week_began(src):
            return
        today = _today(src)
        sc = _scorecard()
        key = sc.week_of(today - timedelta(days=7))
        got = self._meta(WEEK_STATE)
        if got.get("week") != key:
            try:
                got = sc.week_line(today=today, zone=src.zone)
            except Exception as e:
                log.warning("home: last week's closing line could not be built: %s", e)
                return
            try:
                got["checks"] = _reply_checks().week_line(today=today, zone=src.zone)
            except Exception as e:
                log.warning("home: last week's reply check line could not be built: %s", e)
            self._meta_set(WEEK_STATE, got)
        src.week = dict(got)

    # the store's own records

    def _meta(self, name: str) -> dict:
        try:
            return self.fe.store.home_get(name)
        except Exception:
            return {}

    def _meta_set(self, name: str, value: dict) -> None:
        self.fe.store.home_set(name, value)

    def rooms_not_now(self) -> dict:
        """{project id: when} for each new project whose room the owner said
        Not now to on Home (room_offers): kept for good."""
        got = self._meta(_room_offers().STORE).get("not_now")
        return dict(got) if isinstance(got, dict) else {}

    def room_not_now(self, project: str) -> None:
        """The owner's Not now on a new project's room, once its undo window
        passed (home_items.Acts): Home asks about it no more."""
        store = _room_offers().STORE
        with self._lock:
            got = self._meta(store)
            said = dict(got.get("not_now") or {}) if isinstance(got.get("not_now"), dict) else {}
            said[str(project)] = self.clock()
            self._meta_set(store, {**got, "not_now": said})
        self.changed()

    def reports(self) -> list[dict]:
        """The briefing texts the briefing lane handed to Home, the newest
        of each kind (build() keeps today's)."""
        out = []
        for kind in REPORTS:
            r = self._meta(f"report:{kind}")
            if r.get("text"):
                out.append({"kind": kind, "text": str(r["text"]), "at": float(r.get("at") or 0)})
        return out

    def checkins(self) -> dict:
        return self._meta("checkin")

    def checkin(self) -> dict:
        """The owner opened Home: a visit that starts more than VISIT_GAP_S
        after the last check-in moves `prev` to the last one."""
        now = self.clock()
        with self._lock:
            got = self.checkins()
            last = float(got.get("last") or 0)
            if not last or now - last >= VISIT_GAP_S:
                got["prev"] = last or None
            got["last"] = now
            self._meta_set("checkin", got)
        return got

    # the payload

    def payload(self, device_zone: str = "", checkin: bool = False, full: str = "") -> dict:
        """Home for a device's time zone; `full`, the evening the device
        asked to see whole (its key, as the last payload's `evening` gave
        it), is the whole list for that evening only. The tick's own look
        (no zone, no `full`) is the one the shadows and the work record
        read."""
        if checkin:
            try:
                self.checkin()
            except Exception as e:
                log.warning("home: the check-in was not kept: %s", e)
        key = device_zone if _valid_zone(device_zone) else ""
        full = full if re.fullmatch(r"[0-9T:-]{1,20}|later", full or "") else ""
        ckey = f"{key}|{full}" if full else key
        hit = self._cache.get(ckey)
        now = self.clock()
        if hit and now - hit[0] < FRESH_S and not checkin:
            return hit[1]
        src = self.sources(key)
        src.hidden = self._hidden()
        src.evening = bool(src.evening and self.settings.get("evening", True))
        src.full = full
        src.commute = self.commute_card(src.now)
        src.seen = self._seen(src)
        said = self._meta(INSIGHT_STATE).get("said")
        src.insight_said = list(said) if isinstance(said, list) else []
        p = build(src)
        if not key and not full and self.settings.get("registry") == "shadow":
            self._registry_src = src
        if not key and not full:
            self._listed_src = src
        if key or checkin:  # a device reads it: the owner sees this lead and these items
            try:
                self._saw(p)
            except Exception as e:
                log.warning("home: the greeting's lead was not kept: %s", e)
            self.note_shown(src)
        self._greet(p)
        self._cache[ckey] = (now, p)
        return p

    def _seen(self, src: Sources) -> list[str]:
        """The greeting's leads the owner saw on an earlier visit today: the
        ones _saw kept before this visit began (the check-in's `last`)."""
        got = self._meta("seen")
        if got.get("day") != _day(src).isoformat():
            return []
        start = _ts((src.checkin or {}).get("last")) or src.now
        return [str(x[0]) for x in got.get("leads") or [] if isinstance(x, (list, tuple)) and len(x) == 2
                and isinstance(x[1], (int, float)) and x[1] < start]

    def _saw(self, p: dict) -> None:
        """Keep the lead of the greeting a device was shown, once each time
        it changes, for today (SEEN_MAX at most)."""
        ld = (p.get("facts") or {}).get("lead")
        if not isinstance(ld, dict):
            return
        k = lead_key(ld)
        ins = (p.get("facts") or {}).get("insight")
        with self._lock:
            if isinstance(ins, dict) and ins.get("key") and p.get("date"):
                # an insight shows once a day at most (home_insight.fresh)
                said = self._meta(INSIGHT_STATE).get("said")
                now_said = _insight.noted(said if isinstance(said, list) else [], day=date.fromisoformat(p["date"]),
                                          key=str(ins["key"]), kind=str(ins.get("kind") or ""), at=self.clock())
                if now_said is not None:
                    self._meta_set(INSIGHT_STATE, {"said": now_said})
            got = self._meta("seen")
            kept = [x for x in got.get("leads") or [] if isinstance(x, (list, tuple)) and len(x) == 2] \
                if got.get("day") == p.get("date") else []
            if kept and kept[-1][0] == k:
                return
            self._meta_set("seen", {"day": p.get("date"), "leads": (kept + [[k, self.clock()]])[-SEEN_MAX:]})

    def _greet(self, p: dict) -> None:
        """Put the model's line in where it has one for these facts; else ask
        for one on a thread of its own, and keep the template's line."""
        g = p["greeting"]
        if g["plain"]:
            return
        key = self._greeting_key(p)
        cached = self._meta("greeting")
        lead_, cards = _lead_of(p["facts"]), p["facts"].get("cards")
        if cached.get("key") == key and cached.get("text"):
            # a card that came since may say it now
            if not repeats(cached["text"], lead_, cards, p["facts"], every=True):
                g.update(text=cached["text"], by="model")
            return
        if self._model is None and not _local_ready():
            return
        now = self.clock()
        if key in self._asking or now - self._asked.get("last", 0) < GREETING_EVERY_S:
            return
        self._asked["last"] = now
        self._asking.add(key)
        facts_, tone = dict(p["facts"]), g["tone"]

        def ask() -> None:
            try:
                liked, disliked = _votes()
                text = (self._model or _local_model)(greeting_prompt(facts_, tone, liked, disliked))
                line = checked_line(text or "", facts_)
                if line and repeats(line, _lead_of(facts_), facts_.get("cards"), facts_, every=True):
                    line = ""  # a card on the page says it almost word for word
                if line:
                    self._meta_set("greeting", {"key": key, "text": line, "at": self.clock()})
                    self._cache.clear()
                    self.fe.home_changed()
                else:
                    log.info("home: the model's greeting was not used")
            except Exception as e:
                log.warning("home: no greeting from the model: %s", e)
            finally:
                self._asking.discard(key)
        if self.background:
            threading.Thread(target=ask, name="webchat-home-greeting", daemon=True).start()
        else:
            ask()

    @staticmethod
    def _greeting_key(p: dict) -> str:
        """What the model's line was written for: the day, the tone, the push
        level and what the model was given (writer_facts). The size of the
        list is not in it: a line outlives a count it never says."""
        return hashlib.sha1(json.dumps([p["date"], p["greeting"]["tone"], (p.get("facts") or {}).get("level"),
                                        writer_facts(p["facts"])],
                                       sort_keys=True, default=str).encode()).hexdigest()[:16]

    # the tick and the event

    def tick(self) -> dict:
        """One look with the owner's home clock, and a `home` event when Home
        changed (the front end marks the store after it: Home runs). A choice
        on an item whose undo window passed is written first (one a restart
        left behind too)."""
        try:
            self.acts.commit_due()
        except Exception as e:
            log.warning("home: a choice on an item was not written: %s", e)
        self._cache.pop("", None)
        p = self.payload()
        sig = signature(p)
        if sig != self._meta("sig").get("sig"):
            self._meta_set("sig", {"sig": sig})
            self.fe.home_changed()
        if self.background:
            _prewarm(self.fe, p.get("left"))
        self._shadow()
        self._record_shown()
        self._commute(p)
        return p

    def _commute(self, p: dict) -> None:
        """The commute's morning work with the web block's `home.commute`
        "shadow" or "on": once a morning in its window, after the morning
        briefing arrived, the pick (commute.tick); with "on" its texts made
        ahead and kept current (commute.ready: a document's reading by the
        owner's local model first), on a thread of its own when Home runs
        in the background, so drawing Home never waits on a model.
        Otherwise only, once a day, the texts an earlier morning made leave
        the web store (commute.sweep)."""
        mode = self.commute_mode()
        now = self.clock()
        today = datetime.fromtimestamp(now, _home_zone()).date()
        if mode not in ("shadow", "on"):
            if getattr(self, "_swept", None) != today:
                self._swept = today
                try:
                    _commute().sweep(now, self.fe.store)
                except Exception as e:
                    log.warning("home: the commute's old files were not swept: %s", e)
            return
        briefed = any(r.get("kind") == "morning-briefing"
                      and datetime.fromtimestamp(float(r.get("at") or 0), _home_zone()).date() == today
                      for r in self.reports())
        home_mode = str((p.get("facts") or {}).get("mode") or "normal")

        def run() -> None:
            try:
                cm = _commute()
                cm.tick(mode, now=self.clock(), home_mode=home_mode, briefed=briefed)
                if mode == "on":
                    cm.ready(self.clock(), store=self.fe.store, channel=self._dm(), home_mode=home_mode,
                             changed=self.changed)
                elif getattr(self, "_swept", None) != today:
                    self._swept = today
                    cm.sweep(self.clock(), self.fe.store)
            except Exception as e:
                log.warning("home: the commute's pick failed: %s", e)
        if not self.background:
            run()
            return
        t = getattr(self, "_commute_thread", None)
        if t is not None and t.is_alive():
            return
        self._commute_thread = threading.Thread(target=run, name="webchat-home-commute", daemon=True)
        self._commute_thread.start()

    def _dm(self) -> str:
        fe = self.fe
        return (fe.dm_channel(fe.owner_id) if hasattr(fe, "dm_channel") else "") or ""

    def commute(self, act: str, n: int) -> dict:
        """POST /api/home/commute: `prepare` today's batch `n` as its text
        for Copy for Claude at his tap, when none was ready
        (commute.prepare: the text goes into the web store, and one made
        meanwhile is the one he gets), `start` it, or `not_today`; Home is
        read again after it. Only with the web block's `home.commute`
        "on"."""
        if self.commute_mode() != "on":
            return {"ok": False, "said": "The commute is not turned on."}
        cm = _commute()
        if act == "prepare":
            out = cm.prepare(n, now=self.clock(), store=self.fe.store, channel=self._dm(), tap=True)
        else:
            out = cm.act(n, act, now=self.clock())
        self.changed()
        return out

    def commute_card(self, now: float | None = None) -> dict:
        """What the commute card draws (commute.card): GET /api/home/commute,
        and Home's own payload, where build places it; {"show": False,
        "lines": []} unless the web block's `home.commute` is "on"."""
        if self.commute_mode() != "on":
            return {"show": False, "lines": []}
        try:
            return _commute().card(self.clock() if now is None else now)
        except Exception as e:
            log.warning("home: the commute card was not read: %s", e)
            return {"show": False, "lines": []}

    def commute_mode(self) -> str:
        """The web block's `home.commute` as the owner-private chat.json
        says it now, read at each use (a Home tick is a minute), so a change
        by hand needs no restart; the value Home holds when the file cannot
        be read (any process but the owner's)."""
        web = _live_web_block()
        if web is not None:
            mode = home_settings(web).get("commute", DEFAULT_COMMUTE)
            if mode == DEFAULT_COMMUTE:
                self.settings.pop("commute", None)
            else:
                self.settings["commute"] = mode
        return self.settings.get("commute", DEFAULT_COMMUTE)

    def _record_shown(self) -> None:
        """Home's own lists in the work record (item_work.py), with the
        record on: a `shown` record when an item appears, changes section,
        moves three places or more, is still listed on a new day, or
        leaves (item_registry.shown_changes). A look where nothing changed
        writes nothing and builds no items; a failure in it never stops the
        tick. Only an owner process writes (item_work.enabled)."""
        src = self._listed_src
        if src is None:
            return
        try:
            work = _work()
            if not work.enabled():
                return
            if self._shown_state is None:
                self._shown_state = dict(self._meta(SHOWN_STATE) or {})
            was = self._shown_state.get("fp")
            got = _registry().shown_changes(src, self._shown_state, now=self.clock())
            if got:
                work.shown(_registry().SHOWN_SURFACE,
                           [(work.item(**parts), section, rank, extra) for parts, section, rank, extra in got])
                # a card the owner pressed in Action requests is his act on its item
                for parts, _section, _rank, extra in got:
                    if extra.get("pressed"):
                        work.act("card", "pressed", work.item(**parts), at=extra["pressed"])
            if got or self._shown_state.get("fp") != was:
                self._meta_set(SHOWN_STATE, self._shown_state)
        except Exception as e:
            log.warning("home: the work record of what Home lists failed: %s", e)

    def _shadow(self) -> None:
        """The item registry in shadow (item_registry.shadow): with the web
        block's `home.registry` "shadow", the items built from this tick's
        sources against the lists Home built, each disagreement logged in
        the owner-private directory, and the item tree beside it
        (_tree_shadow). It changes nothing Home shows, and a failure in it
        never stops the tick. "off" (the default) runs nothing."""
        if self.settings.get("registry") != "shadow" or self._registry_src is None:
            return
        try:
            _registry().shadow(self._registry_src, self._registry_state, now=self.clock())
        except Exception as e:
            log.warning("home: the item registry's shadow failed: %s", e)
        self._tree_shadow(self._registry_src)

    def _tree_shadow(self, src: Sources) -> None:
        """The item tree in shadow (item_tree.shadow), under the same
        setting and at the same cadence as the registry's: the items and
        parts today's cases and threads imply, where they differ from the
        registry, and what the placement rules would do with each row that
        stands alone, logged in the owner-private directory. It changes
        nothing Home shows. When Home runs in the background the pass runs
        on a thread of its own, one at a time, so it never slows the tick;
        a failure in it is logged and never stops the tick."""
        try:
            tree = _item_tree()
            now = self.clock()
            if not tree.due(self._tree_state, now):
                return
        except Exception as e:
            log.warning("home: the item tree's shadow failed: %s", e)
            return

        def run() -> None:
            try:
                tree.shadow(src, self._tree_state, now=now)
            except Exception as e:
                log.warning("home: the item tree's shadow failed: %s", e)
        if not self.background:
            run()
            return
        if self._tree_thread is not None and self._tree_thread.is_alive():
            return
        self._tree_thread = threading.Thread(target=run, name="webchat-home-item-tree", daemon=True)
        self._tree_thread.start()

    # the owner's vote on the greeting

    def vote(self, up: bool, text: str) -> dict:
        """The owner's thumbs up or down on the greeting: a calibration line
        in the preferences store under the scope `home`, with the tone and
        the push level it was written at, which the next greeting reads."""
        line = " ".join(str(text or "").split())[:GREETING_MAX * 2]
        tone, level = self.settings["tone"], self.settings.get("push", DEFAULT_LEVEL)
        note = (f'{"Liked" if up else "Did not like"} the Home greeting ({tone}, push {level}): "{line}"')
        (self._calibrate or _calibrate)("home", note)
        if not up:
            self._meta_set("greeting", {})
            self._cache.clear()
        return {"ok": True, "vote": "up" if up else "down"}

    # the sky's "Where am I?" (sky.py)

    def here(self, lat, lon, tz: str = "") -> dict:
        """POST /api/home/here: the place of the device that asks, for this
        trip (sky.set_trip), and Home read again. ValueError in plain words."""
        out = _sky.set_trip(lat, lon, tz, now=self.clock())
        self.changed()
        return out

    # Follow where I am (docs/webchat.md, The sky): a device the front end lets report
    # (the owner's own web chat, or a phone of his at "all") sends its time zone with each
    # read of Home and, when Home asks, its place rounded on the device.

    def follow_zone(self, device: str, tz: str) -> None:
        """A read of Home from a device that may report: its time zone kept
        (sky.note_zone); Home read again when the zone changed."""
        try:
            if _sky.note_zone(_sky.device_state(), device, tz, self.clock()):
                self.changed()
        except Exception as e:
            log.warning("home: a device's time zone was not kept: %s", e)

    def wants_place(self, device: str, tz: str) -> bool:
        """Whether Home asks this device for its place now (sky.wants_place)."""
        try:
            return _sky.wants_place(_sky.device_state(), device, tz, self.clock())
        except Exception as e:
            log.warning("home: whether to ask for a device's place is not known: %s", e)
            return False

    def follow_here(self, device: str, lat, lon, tz: str = "") -> dict:
        """POST /api/home/here from Home on its own: the device's rounded
        place (sky.note_place), and Home read again. ValueError in plain words."""
        out = _sky.note_place(device, lat, lon, tz, now=self.clock())
        self.changed()
        return out

    # an item opened in place (home_items)

    def _hidden(self) -> set:
        try:
            return set(self.acts.pending())
        except Exception as e:
            log.warning("home: the choices that wait for an undo could not be read: %s", e)
            return set()

    def changed(self) -> None:
        """A choice changed what Home lists: read it again, and tell the apps."""
        self._cache.clear()
        try:
            self.fe.home_changed()
        except Exception as e:
            log.warning("home: the apps were not told Home changed: %s", e)

    def item(self, ref: str, device_zone: str = "") -> dict | None:
        """GET /api/home/item: the item `ref` names, built at once (the quick
        briefing and the choices), or None when Home does not list it."""
        key = device_zone if _valid_zone(device_zone) else ""
        src = self.sources(key)
        return _items().item(src, ref, fe=self.fe, pending=self.acts.pending().get(ref), mail=self.mail)

    def findables(self, device_zone: str = "") -> list[dict]:
        """Find or ask's rows (findables), one reading kept FIND_FRESH_S."""
        key = device_zone if _valid_zone(device_zone) else ""
        now = self.clock()
        hit = self._finds.get(key)
        if hit and 0 <= now - hit[0] < FIND_FRESH_S:
            return hit[1]
        src = self.sources(key)
        try:
            old = Sources(now=src.now, zone=src.zone, closed=_closed_for_find(src.now))
            mark_keep(old)
        except Exception as e:
            log.warning("home: the closed rows could not be read for Find: %s", e)
            old = Sources(now=src.now, zone=src.zone)
        got = findables(src, old.closed)
        self._finds = {key: (now, got)}
        return got

    def mail(self, conversation_id: str) -> list[dict]:
        """One list: the messages of a mail thread as the bot's hook reads
        them (Hooks.mail), for the item the owner opened; a thread read in
        the last MAIL_FRESH_S is not read again. [] when there is no hook or
        the read fails."""
        if self.hooks.mail is None or not conversation_id:
            return []
        now = self.clock()
        hit = self._mails.get(conversation_id)
        if hit and now - hit[0] < MAIL_FRESH_S:
            return hit[1]
        try:
            got = [m for m in self.hooks.mail(conversation_id) or [] if isinstance(m, dict)]
        except Exception as e:
            log.warning("home: the mail of an item could not be read: %s", e)
            return []
        if len(self._mails) >= MAIL_KEPT:
            self._mails.clear()
        self._mails[conversation_id] = (now, got)
        return got

    def act(self, ref: str, choice: str, arg: str = "", version: str = "") -> tuple[dict, Callable | None]:
        """POST /api/home/act: (the answer, a call to run once it is sent)."""
        return self.acts.act(ref, choice, arg, version)

    def undo(self, token: str) -> dict:
        """POST /api/home/undo."""
        return self.acts.undo(token)

    def deeper(self, ref: str) -> dict | None:
        """POST /api/home/deeper: start the item's deeper briefing
        (home_deeper.start): {"ok", "state", "note"?}; None when Home does
        not list the item."""
        items = _items()
        src = self.sources("")
        f = items.find(src, ref)
        if f is None:
            return None
        return items.deeper_start(self.fe, f, items.shape(f, src, fe=self.fe))


def _room_offers():
    try:
        import room_offers
    except ModuleNotFoundError:  # imported as preprocessor.home_screen
        from preprocessor import room_offers
    return room_offers


def _items():
    """home_items, beside this module."""
    if __package__:
        from . import home_items
    else:  # preprocessor/ on sys.path
        import home_items
    return home_items


def _change():
    """item_change, beside this module (what counts as changed)."""
    if __package__:
        from . import item_change
    else:  # preprocessor/ on sys.path
        import item_change
    return item_change


def _scorecard():
    """closure_scorecard, beside this module (last week's closing line)."""
    if __package__:
        from . import closure_scorecard
    else:  # preprocessor/ on sys.path
        import closure_scorecard
    return closure_scorecard


def _reply_checks():
    """reply_check_report, beside this module (the reply check's weekly line)."""
    if __package__:
        from . import reply_check_report
    else:  # preprocessor/ on sys.path
        import reply_check_report
    return reply_check_report


def _work():
    """item_work, beside this module (the work record)."""
    if __package__:
        from . import item_work
    else:  # preprocessor/ on sys.path
        import item_work
    return item_work


def _commute():
    """commute, beside this module (imported only while it is on)."""
    if __package__:
        from . import commute
    else:
        import commute
    return commute


def _live_web_block() -> dict | None:
    """The web block of the owner-private chat.json as it is now
    (owner_trust.owner_chat_block); None in any other process or when it
    cannot be read."""
    try:
        try:
            import owner_trust
        except ModuleNotFoundError:
            from preprocessor import owner_trust
        block = owner_trust.owner_chat_block()
    except Exception:
        return None
    if not isinstance(block, dict):
        return None
    web = block.get("web")
    return web if isinstance(web, dict) else {}


def _home_zone():
    try:
        import user_tz
    except ModuleNotFoundError:
        from preprocessor import user_tz
    try:
        return user_tz.zone()
    except Exception:
        return timezone.utc


def _registry():
    """item_registry, beside this module (imported only while its shadow or
    the work record is on)."""
    if __package__:
        from . import item_registry
    else:  # preprocessor/ on sys.path
        import item_registry
    return item_registry


def _item_tree():
    """item_tree, beside this module (imported only while the registry's
    shadow is on)."""
    if __package__:
        from . import item_tree
    else:  # preprocessor/ on sys.path
        import item_tree
    return item_tree


def _prewarm(fe, left) -> None:
    """The deeper briefings of the first items of Left for you, ahead of a
    tap, where they cost no hosted plan (home_deeper.prewarm). Never
    raises."""
    try:
        try:
            import home_deeper
        except ModuleNotFoundError:  # imported as preprocessor.home_screen
            from preprocessor import home_deeper
        home_deeper.prewarm(fe, left)
    except Exception as e:
        log.debug("home: no prewarm: %s", e)


def _valid_zone(name: str) -> bool:
    if not name or len(name) > 64 or not re.fullmatch(r"[A-Za-z0-9_+\-/]+", name):
        return False
    try:
        ZoneInfo(name)
        return True
    except Exception:
        return False


def _needs(fe) -> list[dict]:
    """One list: the conversations whose state is needs_you, as Needs you
    listed them (WebStore.needs, named), each with what it names: the
    ledger ids and mail conversations of its cards and text
    (thread_state.link_keys), the keys of the items whose one conversation
    it is (item_threads), and its room's project by name (else the room's
    own name)."""
    store = fe.store
    rows = [r for r in store.needs() if r.get("state") == "needs_you"]
    named = getattr(fe, "named", None)
    if callable(named):
        rows = named(rows)
    try:
        import item_threads
    except ModuleNotFoundError:
        from preprocessor import item_threads
    try:
        own = item_threads.threads()
    except Exception:
        own = {}
    by_thread: dict = {}
    for key, where in own.items():
        by_thread.setdefault(tuple(where), []).append(key)
    try:
        from chat import thread_state as ts
    except ModuleNotFoundError:  # imported as preprocessor.home_screen
        from preprocessor.chat import thread_state as ts
    now = time.time()
    found: list[tuple[dict, list, list]] = []
    for r in rows:
        ch, tk = str(r.get("channel") or ""), str(r.get("thread_key") or "")
        try:
            msgs = store.thread(ch, tk, history=True)
            nudged = store.nudge_ids(ch, tk) if msgs and hasattr(store, "nudge_ids") else set()
            msgs = [m for m in msgs if m.get("id") not in nudged]
            ids, convs = ts.link_keys(msgs)
        except Exception:
            msgs, ids, convs = None, [], []
        # what waits on him: the assistant's question or card, its last
        # message (thread_state.asks_owner); unknown when unread
        r["_asks"] = ts.asks_owner(msgs, now) if msgs is not None else {"at": now, "age": 0.0}
        found.append((r, list(ids), list(convs)))
    real = _real_ids({i for _r, ids, _c in found for i in ids})
    projects = _room_projects(fe) if found else {}
    for r, ids, convs in found:
        ch, tk = str(r.get("channel") or ""), str(r.get("thread_key") or "")
        keys = by_thread.get((ch, tk), [])
        # an id in the text that is no row, case or merge is no item
        r["_ids"] = list(dict.fromkeys(real[i] for i in ids if i in real)) + \
            [k.split(":", 1)[1] for k in keys if k.startswith(("row:", "case:"))]
        r["_convs"] = convs + [k for k in keys if not k.startswith(("row:", "case:"))]
        chan = store.channel(ch) or {}
        if chan.get("kind") == "room":
            r["_room"] = (projects.get(ch) or {}).get("name") or str(chan.get("name") or "").removeprefix("ea-")
    return rows


def _room_projects(fe) -> dict:
    """{room id: {"id", "name"}}: each project room's project, as the top
    bar's colours name it (WebFrontend.projects_of_rooms); {} without it."""
    got = getattr(fe, "projects_of_rooms", None)
    try:
        out = got() if callable(got) else {}
    except Exception:
        return {}
    return out if isinstance(out, dict) else {}


def _wait_s() -> float:
    """How long a conversation waits on the owner on Home before it is
    Still open (thread_state.WAIT_S)."""
    try:
        from chat import thread_state as ts
    except ModuleNotFoundError:  # imported as preprocessor.home_screen
        from preprocessor.chat import thread_state as ts
    return float(ts.WAIT_S)


def _real_ids(ids) -> dict[str, str]:
    """{id: what it names now} for each of `ids` that is a ledger row (of
    any status), a work case or a merged row (where its merge leads,
    item_registry.primary). An id that is none of these is left out: a
    hyphenated word in a thread's text that the id pattern took
    (thread_state.link_keys), or a row deleted since. Every id as itself
    when the ledger cannot be read."""
    ids = sorted({str(i) for i in ids or () if i})
    if not ids:
        return {}
    led = _ledger()
    try:
        conn = led.guarded_connect(led.DB_PATH, read_only=True)
    except Exception as e:
        log.warning("home: the ids a conversation names could not be checked: %s", e)
        return {i: i for i in ids}
    known: set = set()
    merges: dict = {}
    try:
        q = ",".join("?" * len(ids))
        for table in ("ledger", "cases", "letter_cases_v1"):
            try:
                known |= {str(r[0]) for r in conn.execute(f"SELECT id FROM {table} WHERE id IN ({q})", ids)}
            except Exception:
                continue
        try:
            merges = {str(a): str(b) for a, b in conn.execute("SELECT merged_id, primary_id FROM item_merges")}
        except Exception:
            merges = {}
    finally:
        conn.close()
    out = {}
    for i in ids:
        if i in merges:
            out[i] = _registry().primary(i, merges)
        elif i in known:
            out[i] = i
    return out


def _ledger_reads(zone: ZoneInfo, now: float) -> tuple[list, dict, list]:
    """(the replies owed a day or more, the open rows by id with the owner's
    word on each thread, the rows closed since yesterday), read-only."""
    try:
        import ledger
    except ModuleNotFoundError:
        from preprocessor import ledger
    rows = ledger.with_owner_decisions(ledger.get_open_entries())
    replies = ledger.reply_backlog(rows, datetime.fromtimestamp(now, zone).date(), draft_convs=None, zone=zone,
                                   cap=ledger.REPLY_BACKLOG_CAP,
                                   min_days=ledger.reply_ladder()["draft"])
    by_id = {r.get("id"): r for r in rows if r.get("id")}
    cutoff = datetime.fromtimestamp(now - 2 * 86400, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    conn = ledger.guarded_connect(ledger.DB_PATH, read_only=True)
    try:
        import sqlite3
        conn.row_factory = sqlite3.Row
        closed = [dict(r) for r in conn.execute(
            "SELECT id, description, closed_at, conversation_id, metadata, last_action FROM ledger WHERE status IN "
            "('completed', 'closed') AND (source IS NULL OR source = '') AND closed_at >= ? AND NOT "
            + ledger.MADE_ITEM_SQL + " ORDER BY closed_at DESC LIMIT 200", (cutoff,))]
    finally:
        conn.close()
    return replies, by_id, closed


def _travel() -> dict:
    try:
        import quiet_hours
    except ModuleNotFoundError:
        from preprocessor import quiet_hours
    return dict(quiet_hours._get_travel())


def _local_ready() -> bool:
    try:
        import model_routing
        import remote_llm
    except ModuleNotFoundError:
        from preprocessor import model_routing, remote_llm
    try:
        return model_routing.local_ready(remote_llm.config())
    except Exception:
        return False


def _local_model(prompt: str) -> str | None:
    try:
        import remote_llm
    except ModuleNotFoundError:
        from preprocessor import remote_llm
    res = remote_llm.chat([{"role": "user", "content": prompt}], purpose=PURPOSE, max_tokens=60,
                          timeout=GREETING_TIMEOUT_S, temperature=0.7)
    return str(res.get("content") or "")


def _votes() -> tuple[list[str], list[str]]:
    """The greetings the owner liked and did not like, from the calibration
    lines under the scope `home`."""
    try:
        import preferences
    except ModuleNotFoundError:
        from preprocessor import preferences
    try:
        rows = preferences.select(["home"]).get("calibration") or []
    except Exception:
        return [], []
    liked, disliked = [], []
    for c in rows:
        note = str(c.get("note") or "")
        m = re.search(r'"(.+)"$', note)
        if not m:
            continue
        (disliked if note.startswith("Did not like") else liked).append(m.group(1))
    return liked, disliked


def _calibrate(scope: str, note: str) -> None:
    try:
        import preferences
    except ModuleNotFoundError:
        from preprocessor import preferences
    preferences.update(lambda d: preferences.add_calibration(d, scope=scope, note=note))


# ── Settings: Home ───────────────────────────────────────────────────

class HomeSettings:
    """The Home page of the web chat's Settings (/api/settings/home): the
    greeting's tone and push level, and where the briefing goes. A save writes the web
    block's `home` in the owner-private chat.json, as the Notifications page
    does (web_notify_settings._rewrite). The bot's web wiring makes it; it
    registers the watched transcript folders' page beside it
    (transcript_watch.WebSettings, /api/settings/transcripts) where the
    front end has none yet."""

    def __init__(self, fe) -> None:
        self.fe = fe
        pages = getattr(fe, "settings_pages", None)
        if isinstance(pages, dict) and "transcripts" not in pages:
            try:
                try:
                    import transcript_watch as tw
                except ModuleNotFoundError:
                    from preprocessor import transcript_watch as tw
                pages["transcripts"] = tw.WebSettings()
            except Exception as e:
                log.warning("home: the transcript folders' Settings page is not served: %s", e)

    def _home(self) -> Home | None:
        return getattr(self.fe, "home", None)

    def get(self) -> dict:
        h = self._home()
        return _page(h.settings if h else home_settings(getattr(self.fe, "cfg", {}), cards_default(self.fe)))

    def save(self, body: Any, who: dict | None = None) -> dict:
        if not isinstance(body, dict) or not body:
            raise ValueError("Choose a setting to change.")
        changes: dict = {}
        for k, v in body.items():
            if k == "tone":
                if v not in TONES:
                    raise ValueError("The greeting takes Breezy, Dry or Facts only.")
                changes[k] = v
            elif k == "push":
                if v not in LEVELS:
                    raise ValueError("The line pushes Gentle, Plain or Push only.")
                changes[k] = v
            elif k == "briefing":
                if v not in BRIEFING_PLACES:
                    raise ValueError(f"The briefing goes to Ask {_brand.assistant()} and Home, to Home or to Ask {_brand.assistant()}.")
                changes[k] = v
            elif k == "answers":
                if v not in ANSWER_PLACES:
                    raise ValueError("You answer in the conversation or on Home.")
                changes["one_list"], changes["cards"] = ANSWER_PLACES[v]
            elif k == "evening":
                if v not in EVENING_SHAPES:
                    raise ValueError("After work, Home shows the short list or the whole list.")
                changes["evening"] = EVENING_SHAPES[v]
            else:
                raise ValueError(f"Home has no setting named {str(k)[:40]!r}.")
        try:
            import web_notify_settings as wns
        except ModuleNotFoundError:
            from preprocessor import web_notify_settings as wns
        merged: dict = {}

        def change(block: dict) -> None:
            web = block.get("web") if isinstance(block.get("web"), dict) else {}
            merged.update(home_settings(web, cards_default(self.fe)))
            merged.update(changes)
            block["web"] = {**web, "home": dict(merged)}
        try:
            wns._rewrite(change, "Home settings")
        except wns.NotifyRefused as e:
            raise ValueError(str(e)) from None
        log.info("web chat: Home settings saved (%s): %s",
                 str((who or {}).get("credential") or "unknown")[:20], json.dumps(changes, sort_keys=True))
        h = self._home()
        if h is not None:
            h.settings = dict(merged)
            h._cache.clear()
            try:
                self.fe.home_changed()
            except Exception:
                pass
        if isinstance(getattr(self.fe, "cfg", None), dict):
            self.fe.cfg["home"] = dict(merged)
        return {**_page(merged), "saved": True}
