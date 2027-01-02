"""The web chat's Today (the Home pane; docs/webchat.md, Today): one ranked
list of everything that waits on the owner, and nothing that decides for
him. The order is the product: each row says the plain reason it sits where
it does (reason()), and the one line over the list is a count (heading()).

Every word and every list is built here, in code, from the state the system
already keeps; no model writes anything on Today. Nothing is held back by
the time of day, a trip or the calendar; only what he put off himself (his
Later, his Not done) stays off the list until its hold ends. The measured
facts of his week (last week's closing lines, the patterns in what waits
and what closes) are on Settings, This week (Home.week, WeekPage).

The sources (read-only):

  briefing   the last briefing's data (briefing-latest.json, the
             resident's space, read with its access): the ranked
             `today_top` and today's events
  requests   Action requests as the web front end lists them
             (WebFrontend.requests: the waiting cards, the answered ones)
  ledger     the open rows (the replies owed now, ledger.reply_backlog on
             the live rows, as `ledger.py reply-queue` reads them) and the
             rows closed since yesterday, read-only
  travel     travel mode (quiet_hours) and the all-day blocks of today's
             calendar, for the forecast line alone
  store      the web chat's own store: the briefing text the briefing lane
             handed to Home, what a choice on an item waits on

The briefing post: on the web chat (the web block's `home.briefing`,
"both" by default) the morning briefing and the afternoon update post in
Ask Tacitus and Home keeps a copy (chat_notify.post(..., home=<agent>));
the post's own push says it is there, and Today shows nothing of it. With
"home" Home alone has it, Today shows it folded under the list, and one
short push opens Today; with "post", on Slack, or while Home's tick has not
run in five minutes, they only post. Today never takes its items from the
post: the post's list after its pre-send review stays the post's, and
Today lists the ranking and the ledger, so the same ledger gives the same
list on any day. The review reaches Today through the ledger alone: a
"done" verdict is a close proposal ("Looks done?"), a held reply is its
question in the reply queue.

An item opened in place: each item Home lists carries its `ref`, and
home_items.py builds the quick briefing and the choices for it and runs a
choice (GET /api/home/item, POST /api/home/act, POST /api/home/undo; Home's
item, act and undo). A Done, No reply needed, Waiting or Later takes the item
off Home at once and is written when its undo window ends (`hidden`, the
tick).

His own Later: Later, or Not done on a "Looks done" item or on a row
Tacitus closed, holds the row (ledger.py hold: still open, not now). A held
row leaves the list at once and is one line of `held`, folded under it, built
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
    import accounts as _accounts
    import brand as _brand
    import calendar_reads as _reads
    import home_insight as _insight
    import sky as _sky
    import urgency as _u
except ModuleNotFoundError:  # imported as preprocessor.home_screen
    from preprocessor import accounts as _accounts
    from preprocessor import brand as _brand
    from preprocessor import calendar_reads as _reads
    from preprocessor import home_insight as _insight
    from preprocessor import sky as _sky
    from preprocessor import urgency as _u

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
# change needs no restart; Settings keeps it. While Claude is not set up on
# this computer it is "off" whatever the block says: a commute's text is for
# the Claude app.
COMMUTE_MODES = ("off", "shadow", "on")
DEFAULT_COMMUTE = "off"
# Home's store record of what the work record last kept of Home's lists
# (Home._record_shown).
SHOWN_STATE = "work-shown"
# Home's store record of last week's closing line and, beside it under
# "checks", the reply check's line (Home.week_line).
WEEK_STATE = "closure-week"
# The agents whose report Home carries, and how Home names each.
REPORTS = {"morning-briefing": "This morning's briefing", "afternoon-catchup": "This afternoon's update"}
REPORT_MAX = 40_000
# A payload newer than this is served again as it is.
FRESH_S = 20.0
# One list: an item's mail, read when it opens, is read again after this
# long; at most this many threads are kept.
MAIL_FRESH_S = 300.0
MAIL_KEPT = 40
# The most items each list carries: the defaults of the `home.left_max` and
# `home.done_max` settings (_setting). The one list shows all it carries,
# folded after a screen by the app; the cap only bounds a runaway.
LEFT_MAX = 100
DONE_MAX = 40
# All-day blocks: words that make a day a vacation or a trip
# (scheduling_engine's hard all-day blocks, split by what they mean here).
VACATION_WORDS = ("vacation", "holiday", "pto", "out of office", "ooo", "time off", "day off", "leave")
TRAVEL_WORDS = ("travel", "trip", "flight", "conference", "retreat", "away", "offsite", "workshop")
# Closures that are the owner's own doing; anything else Tacitus did.
OWNER_SIGNALS = frozenset({
    "user_stated", "user_confirmed", "user_dashboard", "user_handled", "user_sent_myself",
    "user_feedback", "user_archived", "user_replied_outlook", "user_replied_gmail",
    "user_replied", "linked_send",
    "send_reply_row", "meeting_response_sent", "replied_and_archived", "replied_with_document",
    "replied_to_new_ask", "replied_several_asked"})
# A request card kind that is a draft Tacitus made.
DRAFT_KINDS = frozenset({"send", "bulk", "schedule"})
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
    # The weather's settings, the trip's place and the weather kept on
    # disk (sky.read); empty: no forecast line.
    sky: dict = field(default_factory=dict)
    # The commute card as commute.card draws it (Home.payload, with the
    # web block's `home.commute` "on"); empty: no card.
    commute: dict = field(default_factory=dict)
    reports: list = field(default_factory=list)
    # Where the briefing goes (the web block's `home.briefing`): Today shows
    # its text only where it goes to Home alone ("home").
    briefing_place: str = DEFAULT_BRIEFING
    # The VIP list (config/vip_senders.txt), lower-case addresses: a reply
    # from one says so in its reason (reason()).
    vips: frozenset = frozenset()
    dm: str = "dm"
    # The refs of the items a choice on Home took off the list while its
    # undo window runs (home_items.Acts): left out of the payload.
    hidden: set = field(default_factory=set)
    # One list (WebFrontend.one_list): Home is the one place to act. A close
    # proposal is an item of its own, a request that stands for one row
    # takes that row's item's place (and its ref), and a conversation that
    # needs the owner (what Needs you listed) is an item too.
    one_list: bool = False
    # The web block's `home.commute` is "on": an opened item offers "For my
    # commute" (home_items.choices).
    commute_on: bool = False
    # One list: the conversations whose state is needs_you (WebStore.needs),
    # each with the ledger ids and mail conversations it names (`_ids`,
    # `_convs`: thread_state.link_keys and the items' own conversations)
    # and its room's name (`_room`).
    conversations: list = field(default_factory=list)
    # The conversations that are not done (_unfinished), one list or not.
    chats: list = field(default_factory=list)
    # The reply turns Home started, by ledger id (the bot's hook,
    # Hooks.turns): {"state": "writing"} while one runs, {"state":
    # "failed", "why"} when it wrote no reply.
    turns: dict = field(default_factory=dict)
    # One list: the owner's notes on items and the turn each started (the
    # bot's hook, Hooks.notes), newest first: {"ref", "key", "lid",
    # "conv", "case", "state" (working, answered, drafted, failed),
    # "asked", "said", "at", "route", "card"?}. note_of() finds an item's.
    notes: list = field(default_factory=list)
    # The drafts sent in the last day and a half (the bot's hook,
    # Hooks.sent): {"rows" (the rows the draft named or its item's turn
    # bound), "at"}. A row a send moved on but left open says so (_after).
    # And each thread he answered himself in the mail program while a draft
    # waited: {"rows": [], "conv", "at"} (_answers).
    sent: list = field(default_factory=list)
    # What build() listed, before the app's copy (_public): "left" (the one
    # list, what is still open with no change at its tail), "held" (what the
    # owner put off), "done", and "hidden" (the items a choice took off while
    # its undo runs). The item registry's shadow compares them (Home.tick,
    # item_registry); "shown" (the list as the app draws it) is what the
    # work record keeps (Home._record_shown), with "mode" and "shape" (now
    # always "day"; "away" and "morning" stay empty).
    listed: dict = field(default_factory=dict)
    # A room for a new project (room_offers): the projects made in its
    # window as room_offers.recent reads them (only where the install opens
    # rooms), and the ones the owner said Not now to, from Home's store
    # ({project id: when}).
    projects: list = field(default_factory=list)
    room_not_now: dict = field(default_factory=dict)
    # Still open (item_change): the record of what Home and the briefing
    # showed ({"items": {key: {"first", ...}}}) and the times of the ledger
    # events that are work on each open row. None: not read (a test that
    # builds Sources by hand), and nothing is Still open.
    showings: dict | None = None
    events: dict | None = None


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


# ── mail kept from hosted models ──────────────────────────────────────
# Home's payload goes to the browser and through the relay, and a
# conversation started from it goes to a hosted model. An item kept below
# Summary (keep_gate) is shown there in code's fixed words alone
# (keep_gate.kept_line, as the post shows it): at `local` its date, at
# `facts` also its sender and subject as the headers give them. Nothing
# else of it is in the payload: no line, no name, no project, no words to
# ask with. Every item Home lists carries its `keep_level` (mark_keep, from
# the live sources); when the keep check cannot run, every item from mail
# reads `local`.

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
        return "A kept message needs you. Open it in your mail app."


def kept_name() -> str:
    """A kept item where a list names it in a few words (Done today)."""
    try:
        return _keep().KEPT_NAME
    except Exception:
        return "A kept message"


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
    owed, the open rows, the rows closed and each request (by the rows and
    the thread its card names). One shared check (keep_gate.levels, or
    `levels`, a stand-in); when it cannot run, every item from mail reads
    `local`. A level already written stays when it is stricter."""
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


def _reply_min_days() -> int:
    """The Replies ladder's first rung (ledger.reply_ladder): a reply
    counts on Home once it has waited this many days, so mail that came
    today does not swell what is left."""
    return _ledger().reply_ladder()["draft"]


def _fire(urgency: str, due: float | None, now: float) -> bool:
    """Cannot wait a day: overdue, or due within urgency.FIRE."""
    return _u.fire(urgency, due, now)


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
    """What waits for the owner, most urgent first.

    - The Action requests that wait for a tap (a decision the draft gate
      or the review made is one, with its answer buttons there).
    - The replies owed a day or more (the ladder's first rung): a reply an
      earlier run turned into a decision is that question (a reply the
      pre-send review held is one); one it found needs none, or the owner
      said gets none, is not here; a kept thread shows keep_gate's fixed
      words only.
    - The briefing's ranking (`today_top`), less the rows listed already,
      with the rules the post applies upstream: no row others owe before their
      date, no row merged into another, no thread the owner said gets no
      reply. The post's own list after its pre-send review is never read
      here: Today is the same list for the same ledger on any day.
    - A row the owner holds (ledger.is_held: his Not done, "still open,
      not now") is in none of these, nor is a conversation about it: it is
      on_hold()'s, folded at the bottom of Home. Once its hold ends (new
      mail, a date coming two days away, his own work on it) it is back here
      at once, whether or not today's briefing listed it (_returned).
    - A new project with no room, where the install opens rooms
      (_rooms_left): Open a room or Not now.

    Each is {"id", "kind", "label", "title", "detail", "urgency", "due",
    "fire", "href"?}: a request opens its block in Action requests;
    anything else opens in place with its choices, its Ask among them
    (home_items). A row or thread is listed once.

    The order is the ranking, and the one list keeps it: a conversation
    quiet for a week last, then by urgency (overdue, soon, calm), then by
    kind (a tap, a question, a reply, a task, a conversation), then by
    date; within that, the order each source gave (the briefing's own
    ranking, the reply ladder's oldest first). reason() says the first of
    these that holds for an item."""
    now, today = src.now, _today(src)
    rows = src.rows or {}
    out: list[dict] = []
    named_ids: set = set()
    named_convs: set = set()
    held = held_rows(src)
    held_convs = {str(r.get("conversation_id")) for r in held.values() if r.get("conversation_id")}
    # a row the owner put off (Later: a snooze or a follow-up date ahead;
    # Not done) stays away until its date, and every part of its item with
    # it. The briefing's ranking left such rows out when it was made; a
    # Later tapped since is read here, from the live ledger.
    led = _ledger()
    parted = {lid for lid, r in rows.items() if isinstance(r, dict)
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
    # With one list (a draft's card: always), a request that stands for one row takes that row's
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
        drafted = (r.get("card") if isinstance(r.get("card"), dict) else {}).get("kind") in DRAFT_KINDS
        one = (src.one_list or drafted) and (len(ids) == 1 or (not ids and len(convs) == 1))
        if not one:
            named_ids.update(ids)
            named_convs.update(convs)
        due = _ts(r.get("at")) if r.get("why") in ("due", "starts", "expires") else None
        urgency = str(r.get("urgency") or "calm")
        base = {"id": f"request:{r.get('id')}", "kind": "request",
                "label": _plain(r.get("action"), 40) or "Request", "urgency": urgency, "due": due,
                "fire": _fire(urgency, due, now), "href": _request_href(r, src.dm),
                "conversation": _request_conversation(r, src.dm),
                "_rid": str(r.get("id") or ""), "_lid": ids[0] if len(ids) == 1 else "", "_conv": convs[0] if convs else "",
                "_there": bool(r.get("elsewhere")), "_why": str(r.get("why") or ""),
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
        _proposals(out, src, taken, take, put_off=parted)
    first, soon_at = _reply_min_days(), _u.waited_days("home_reply")
    for e in src.replies or []:
        if not isinstance(e, dict):
            continue
        lid, conv = str(e.get("id") or ""), str(e.get("conversation_id") or "")
        if taken(lid, conv) or holds(lid, conv) or _answers(src, conv, e.get("since")):
            continue
        age = int(e.get("age_days") or 0)
        queued = e.get("queued") if isinstance(e.get("queued"), dict) else {}
        if age < first or queued.get("outcome") == "left" or _no_reply(e) or _no_reply(rows.get(lid)):
            continue
        take(lid, conv)
        there = e.get("elsewhere") if isinstance(e.get("elsewhere"), dict) else None
        # He wrote to them since in another thread (ledger.elsewhere): it
        # may be answered there, so it is not called owed and its age does
        # not raise it.
        urgency = "soon" if age >= soon_at and not there else "calm"
        owed = "Reply owed?" if there else "Reply owed"
        waited = f"Waiting {_n(age, 'day')}"
        if there:
            note = _ledger().elsewhere_note(there, src.zone)
            waited = note[:1].upper() + note[1:]
        # how long it waited and whether its sender is on the VIP list: its reason (reason())
        mark = {"_age": age, "_vip": str(e.get("from") or "").strip().lower() in src.vips,
                **({"_elsewhere": True} if there else {})}
        level = e.get("keep_level") or ("facts" if e.get("kept") else "")
        if is_kept(level):
            out.append({"id": f"reply:{lid}", "kind": "reply", "label": owed,
                        "title": kept_title(level, day=_mail_day(e.get("since"), src.zone),
                                            who=_plain(e.get("from_name") or e.get("from"), 60),
                                            subject=_plain(e.get("subject"), 100)),
                        "detail": waited, "urgency": urgency, "due": None, "fire": False,
                        "kept": level, "_lid": lid, "_conv": conv, **mark})
            continue
        title = _plain(e.get("subject") or e.get("description"), 120) or "A reply"
        who = _plain(e.get("from_name") or e.get("from"), 60)
        if queued.get("outcome") == "decision" and queued.get("note"):
            out.append({"id": f"reply:{lid}", "kind": "question", "label": "Answer needed",
                        "title": _plain(queued["note"], 200), "detail": " · ".join(
                            x for x in (title, f"From {who}" if who else "", waited) if x),
                        "urgency": urgency, "due": None, "fire": False,
                        "_lid": lid, "_conv": conv, **mark})
            continue
        out.append({"id": f"reply:{lid}", "kind": "reply", "label": owed, "title": title,
                    "detail": " · ".join(x for x in (f"From {who}" if who else "", waited) if x),
                    "urgency": urgency, "due": None, "fire": False,
                    "_lid": lid, "_conv": conv, **mark})
    merged = {o.get("id") for o in (src.briefing or {}).get("open_obligations") or []
              if isinstance(o, dict) and o.get("merged_into")}
    merged |= {lid for lid, r in rows.items() if isinstance(r, dict) and r.get("merged_into")}
    for t in (src.briefing or {}).get("today_top") or []:
        if not isinstance(t, dict):
            continue
        ref = str(t.get("ref") or "")
        row = rows.get(ref)
        if ref and (taken(ref, "") or (src.open_ids is not None and ref not in src.open_ids)
                    or ref in merged or _off_list(row, today) or _no_reply(row)
                    or holds(ref, str((row or {}).get("conversation_id") or ""))
                    or _answered_row(src, row)):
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
                        "kept": row["keep_level"], "_lid": ref,
                        "_conv": str(row.get("conversation_id") or "")})
            continue
        out.append({"id": f"item:{ref or hashlib.sha1(title.encode()).hexdigest()[:10]}", "kind": "item",
                    "label": "To do", "title": title, "detail": _plain(t.get("reason"), 120),
                    "urgency": urgency, "due": due, "fire": _fire(urgency, due, now),
                    "_lid": ref,
                    "_conv": str((row or {}).get("conversation_id") or "")})
    _returned(out, src, taken, take)
    for it in stand_ins:
        out = _stand_in(out, it)
    out = _cases_left(out, src)
    if src.one_list:
        _writing(out, src)
        _conversations(out, src, set(held) | parted, held_convs)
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


def _answers(src: Sources, conv: str, since) -> bool:
    """Whether he answered this mail conversation himself in the mail
    program (Sources.sent, `conv`) after the other side's last message there
    (`since`): the reply is not owed, before the ledger has read his mail.
    A newer message from them, or one with no time, counts as unanswered."""
    came = _ts(since)
    return bool(conv and came) and any(
        str(s.get("conv") or "") == conv and float(s.get("at") or 0) >= came
        and src.now - float(s["at"]) <= SENT_LINE_S for s in src.sent or [])


def _answered_row(src: Sources, row: dict | None) -> bool:
    """_answers for a ledger row that a reply finishes
    (ledger.closes_on_reply); any other row of the thread stays."""
    led = _ledger()
    return bool(row and led.closes_on_reply(row)
                and _answers(src, str(row.get("conversation_id") or ""), led.reply_target(row)["since"]))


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
                    "urgency": "calm", "due": None, "fire": False, "_project": p["id"],
                    "_made": p["created"]})


def _proposals(out: list[dict], src: Sources, taken, take, put_off: set = frozenset()) -> None:
    """One list: each open row Tacitus proposes to close (its
    `close_proposal`, as `ledger.py proposals` lists them) is an item of
    kind `proposal`, "Looks done", answered with Done or Not done in place
    of the close card. It takes its row and thread from the other parts.
    A row the owner put off (`put_off`: his Later or Not done) waits for
    its date like any other."""
    rows = src.rows or {}
    found = [(lid, row) for lid, row in rows.items()
             if isinstance(row, dict) and isinstance(row.get("close_proposal"), dict)
             and str(row.get("status") or "open") in ("open", "snoozed", "follow_up")
             and not row.get("source") and lid not in put_off]
    found.sort(key=lambda kv: str(kv[1]["close_proposal"].get("first_at") or kv[1]["close_proposal"].get("at") or ""))
    for lid, row in found:
        conv = str(row.get("conversation_id") or "")
        if taken(lid, conv):
            continue
        take(lid, conv)
        base = {"id": f"proposal:{lid}", "kind": "proposal", "label": "Looks done", "urgency": "calm",
                "due": None, "fire": False, "_lid": lid, "_conv": conv}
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
            "urgency": urgency, "due": due, "fire": _fire(urgency, due, now),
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


def _returned(out: list[dict], src: Sources, taken, take) -> None:
    """A row whose hold has ended (new mail on its thread, a date coming two
    days away, a week gone by, the owner's own work on it) is back on the list at once,
    made from its row (_row_item), whether or not today's briefing listed
    it; unless another part names it already, or it is parked, waits on
    others, or the owner said no reply goes out. A
    hold that ended in a close, or in a new close proposal (its own
    "Looks done" item), is not one."""
    led, today = _ledger(), _today(src)
    for lid, row in (src.rows or {}).items():
        if not isinstance(row, dict) or row.get("source") or not led.hold_of(row) \
                or led.hold_released(row, today) not in ("worked", "mail", "due", "week"):
            continue
        conv = str(row.get("conversation_id") or "")
        if taken(lid, conv) or (src.open_ids is not None and lid not in src.open_ids):
            continue
        if str(row.get("status") or "open") != "open" or led.parked_until(row, today) \
                or _off_list(row, today) or _no_reply(row) or _answered_row(src, row):
            continue
        take(lid, conv)
        out.append(_row_item(src, lid, row))


def _stand_in(out: list[dict], req: dict) -> list[dict]:
    """A request that stands for one row (a Send card for its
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
                    "urgency": "calm", "due": None, "fire": False,
                    "href": f"#/{quote(ch, safe='')}/{quote(tk, safe='')}", "_thread": [ch, tk],
                    "_stale": stale, "_quiet": float(asks.get("age") or 0) > wait,
                    **({"project": _plain(r["_room"], 60)} if r.get("_room") else {})})


def chats(src: Sources, listed: list[dict]) -> list[dict]:
    """Conversations not done, under the list: the ones that wait on him
    first, then the ones that wait on someone else, then the ones quiet
    for a week, the newest first in each. One that is itself a row of
    `listed` is left out; one that is only about a listed item stays,
    since the item does not say that the talk is open. They count for
    nothing in the heading: that number is the list's."""
    from urllib.parse import quote
    on_list = {str(x.get("href") or "") for x in listed}
    out = []
    for r in src.chats or []:
        ch, tk = str(r["channel"]), str(r["thread_key"])
        href = f"#/{quote(ch, safe='')}/{quote(tk, safe='')}"
        if href in on_list:
            continue
        first = str(r.get("title") or r.get("text") or "").strip().splitlines()
        last = r.get("state_at") if r.get("state_by") == "owner" else r.get("last_at")
        out.append({"title": _plain(first[0] if first else "", 120) or "A conversation",
                    "detail": _plain(r.get("state_reason"), 160), "state": r["state"],
                    "stale": bool(r.get("stale")), "at": last, "href": href, "channel": ch, "thread_key": tk,
                    **({"project": _plain(r["_room"], 60)} if r.get("_room") else {})})
    return sorted(out, key=lambda c: (c["stale"], c["state"] != "needs_you", -float(c["at"] or 0)))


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


def _owner_act(cb: dict) -> bool:
    sig, actor = str(cb.get("signal") or ""), str(cb.get("actor") or "")
    return sig in OWNER_SIGNALS or actor.startswith("user") or (sig == "" and "owner" in actor)


def _says_owner(row: dict) -> bool:
    return _owner_act(_close_record(row))


def _recorded(row: dict):
    """The owner's own record's line for this row's close
    (closure.owner_close): the close's signal, tier and actor as an owner
    process wrote them. False when the record decides and holds no such
    close; None where it does not decide (a row closed when the record
    began, a process that is not the owner's)."""
    try:
        import closure
    except ModuleNotFoundError:  # imported as preprocessor.home_screen
        from preprocessor import closure
    return closure.owner_close({"id": row.get("id"), "closed_at": row.get("closed_at"),
                                "closed_by": _close_record(row)})


def _close_facts(row: dict) -> tuple[dict, bool]:
    """(who closed the row and how, whether the row claims a close of the
    owner's that his record does not hold). The row's `closed_by` is a
    field the assistant account can write, so where the record holds the
    close its line is read in place of the row's."""
    held = _recorded(row)
    if held:
        return held, False
    return _close_record(row), held is False and _says_owner(row)


def _not_his(row: dict) -> bool:
    """True for a close the row says was the owner's that his own record
    does not hold."""
    return _close_facts(row)[1]


def _unasked(row: dict) -> bool:
    cb, not_his = _close_facts(row)
    return cb.get("tier") in ("promoted", "quiet") or not_his


def _closed_by(row: dict) -> str:
    cb, not_his = _close_facts(row)
    return "you" if _owner_act(cb) and not not_his else "tacitus"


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


# ── the one list ─────────────────────────────────────────────────────

# An item from the briefing's ranking says it came from there.
SECTION_WHY = {"To do": "On today's briefing"}


def reason(src: Sources, x: dict) -> tuple[str, str]:
    """(the plain reason an item sits where it does on the one list, its
    cause): the first cause of the ranking (_left_all's order) that holds,
    in one short phrase. The causes, in that order: `quiet` (no change
    since he saw it: the tail of the list), `stale` (a conversation quiet
    for a week), `overdue` ("Overdue 2 days"), `due` ("Due today", "Due
    Friday"; a card's own date "Starts today", "Expires tomorrow"), `tap`
    (a card waits for his tap), `check` (Looks done?), `answer` (a question
    for him), `room` (a new project), `elsewhere` (a reply he may have
    given in another thread: he wrote to them there since), `waiting` (a
    reply, by the days it waited; "From someone on your list" first when
    its sender is on the VIP list), `listed` (the briefing's ranking, else
    the item's label)."""
    kind, due, urgency = x.get("kind"), x.get("due"), x.get("urgency")
    if x.get("_seen") == "quiet":
        return "No change since you saw it", "quiet"
    if x.get("_stale"):
        return "Quiet for a week", "stale"
    today = _today(src)
    day = datetime.fromtimestamp(due, src.zone).date() if due is not None else None
    if urgency == "overdue":
        late = (today - day).days if day is not None else 0
        return (f"Overdue {_n(late, 'day')}" if late >= 1 else "Overdue"), "overdue"
    word = {"starts": "Starts", "expires": "Expires"}.get(str(x.get("_why") or ""), "Due")
    if day is not None and urgency == "soon":
        return f"{word} {_day_name(day, today)}", "due"
    if kind == "request":
        return "A card waits for your tap", "tap"
    if kind == "proposal":
        return "Looks done? Yes or no", "check"
    if kind in ("question", "which"):
        return "Waits on your answer", "answer"
    if kind == "conversation":
        return "Waits on your answer in chat", "answer"
    if kind == "room":
        return "A new project with no room", "room"
    if kind == "reply" and x.get("_elsewhere"):
        return "You wrote to them since, in another thread", "elsewhere"
    if kind == "reply":
        age = int(x.get("_age") or 0)
        waited = f"waiting {_n(age, 'day')}" if age else "waiting for your reply"
        if x.get("_vip"):
            return f"From someone on your list, {waited}", "waiting"
        return waited[:1].upper() + waited[1:], "waiting"
    if day is not None:
        return f"{word} {_day_name(day, today)}", "due"
    label = str(x.get("label") or "")
    return SECTION_WHY.get(label, label or "On your list"), "listed"


def heading(src: Sources, items: list[dict]) -> str:
    """The one count line over the list, in code: "7 things. 2 due today,
    1 overdue." (what is due later is in the list, not here); "Nothing
    waits for you." with none."""
    if not items:
        return "Nothing waits for you."
    today = _today(src)
    late = sum(1 for x in items if x.get("urgency") == "overdue")
    due = sum(1 for x in items if x.get("urgency") != "overdue" and x.get("due") is not None
              and datetime.fromtimestamp(x["due"], src.zone).date() == today)
    parts = [p for p in (f"{due} due today" if due else "", f"{late} overdue" if late else "") if p]
    return f"{_n(len(items), 'thing')}." + (f" {', '.join(parts)}." if parts else "")


def build(src: Sources) -> dict:
    """Today as the app draws it, from `src` alone (docs/webchat.md,
    Today): one ranked list and nothing that decides for the owner.

    `left` is everything that waits on him, in the ranking's order
    (_left_all), each with `why`, the plain reason it sits where it does
    (reason()); what is still open with no change since he saw it
    (still_open) is the tail of the same list, in the same order, never a
    fold of its own. `held` is what he put off himself (his Later and
    Not done: on_hold), which stays off the list until its hold ends.
    Nothing is held back by the time of day, a trip or the calendar.
    `chats` is the conversations that are not done (chats()).
    `heading` is the one count line over the list (heading()); `done`,
    `calendar`, the commute card and, where the briefing goes to Home
    alone, its text are the parts under the list, each folded to a line
    by the app. `calendar_not_read` is the sentence the app shows in place
    of an empty calendar when the calendars on this Mac were not read, or
    the record of which calendar is yours cannot be."""
    evs = events(src)
    md = mode(src, evs)
    listed = _left_all(src)
    fresh = [x for x in listed if x.get("_seen") != "quiet"]
    quiet_ = [x for x in listed if x.get("_seen") == "quiet"]
    items = [x for x in fresh + quiet_ if x["id"] not in src.hidden]
    holding = on_hold(src)
    mine = [x for x in holding if x["id"] not in src.hidden]
    got = done(src)
    local = _day(src)
    for x in items:
        x["why"], x["why_kind"] = reason(src, x)
    src.listed = {"left": items, "held": mine, "done": got, "quiet": [],
                  "hidden": [x for x in listed + holding if x["id"] in src.hidden],
                  "shown": items, "away": [], "morning": [], "mode": md["kind"], "shape": "day"}
    if src.one_list:
        acts = _items()
        for x in items + mine:
            x["_acts"] = acts.row_acts(src, x)
    reps = sorted((r for r in src.reports or [] if r.get("text") and r.get("kind") in REPORTS
                   and _local_day(float(r.get("at") or 0), src.zone) == _today(src)),
                  key=lambda r: -float(r["at"])) if src.briefing_place == "home" else []
    c = src.commute or {}
    return {
        "as_of": src.now,
        # when what it says stops being true: midnight (today's dates), an event's start or end
        "stale_after": _stale_after(src, evs),
        "date": local.isoformat(),
        "heading": heading(src, items),
        "left": [_public(x) for x in items],
        "held": [_public(x) for x in mine],
        "chats": chats(src, items + mine),
        "done": [_public(d) for d in got],
        "calendar": [{**{k: e[k] for k in ("title", "start", "end", "all_day")}, "past": e["end"] <= src.now}
                     for e in evs if e["day"] == local.isoformat()],
        "calendar_not_read": _plain(_reads.mac_not_read(src.briefing) or _accounts.unreadable_line(owner=True), 400),
        # the briefing's text only where it went to Home alone: else it is in chat
        "reports": [{"kind": r["kind"], "title": REPORTS[r["kind"]], "text": r["text"], "at": r["at"]}
                    for r in reps],
        # The forecast line at the top of Today (sky.tile), or None with weather off. Not under
        # `sky`: a copy of the app from before the line draws a picture from that key.
        "forecast": _sky.tile(src, md),
        # The commute card where it is on and shows (commute.card: its own
        # morning window), on a normal day (no commute on a trip or a
        # vacation), drawn folded to its line.
        "commute": c if c.get("show") and md["kind"] == "normal" else None,
    }


def _stale_after(src: Sources, evs: list[dict]) -> float:
    """The first moment after now when what Today says goes out of date:
    midnight (due today, overdue), a timed event's start or end (the
    calendar's past events)."""
    now, zone = src.now, here(src)
    marks = [datetime.combine(_day(src) + timedelta(days=1), datetime.min.time(), zone).timestamp(),
             datetime.combine(_today(src) + timedelta(days=1), datetime.min.time(), src.zone).timestamp()]
    marks += [t for e in evs if not e["all_day"] for t in (e["start"], e["end"])]
    return min(t for t in marks if t > now)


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
    the time it was read."""
    key = {k: v for k, v in p.items() if k != "as_of"}
    return hashlib.sha256(json.dumps(key, sort_keys=True, default=str).encode()).hexdigest()[:16]


# ── the live side ────────────────────────────────────────────────────

def _ea_dir() -> Path:
    try:
        import owner_trust
    except ModuleNotFoundError:
        from preprocessor import owner_trust
    return owner_trust.ea_dir()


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
    """The web block's `home` settings with their defaults: {"briefing",
    "one_list", "cards"}. `one_list` is always true: the owner answers on
    Home (WebFrontend.one_list), and a block's `"one_list": false` (the old
    In Action requests, a list the app no longer has) keeps its cards
    gathered in the DM: On Home (card_place). `cards` (card_place, with
    `cards` the front end's default) is where a card a conversation asked
    for goes: "thread" puts it in that conversation
    (WebFrontend.cards_in_thread). `registry` (REGISTRY_MODES) and
    `commute` (COMMUTE_MODES) are there only when the block sets them to
    other than "off"; the Settings page never shows them and a save keeps
    them. The retired keys of an older block (RETIRED: the greeting's tone
    and push level, the short list after work) are read by nothing and
    kept in the file as they are."""
    block = (cfg or {}).get("home") if isinstance(cfg, dict) else None
    block = block if isinstance(block, dict) else {}
    place = block.get("briefing") if block.get("briefing") in BRIEFING_PLACES else DEFAULT_BRIEFING
    out = {"briefing": place, "one_list": True, "cards": card_place(block, cards)}
    if block.get("registry") in REGISTRY_MODES and block["registry"] != DEFAULT_REGISTRY:
        out["registry"] = block["registry"]
    if block.get("commute") in COMMUTE_MODES and block["commute"] != DEFAULT_COMMUTE:
        out["commute"] = block["commute"]
    return out


# The settings an older Home had, which nothing reads now: the greeting's
# tone and push level, and the short list after work. A block that holds
# them keeps them, a save from an older copy of the app that sends one is
# taken as no change, and the Settings page shows none of them.
RETIRED = ("tone", "push", "evening")

# The Settings page's words for where the owner answers (a radio's value:
# one list and where a conversation's card goes), and back. "requests" (In
# Action requests, from an older copy of the app: the cards gathered in one
# place) saves as On Home, as card_place reads a block that holds it.
ANSWER_PLACES = {"thread": (True, "thread"), "home": (True, "dm"), "requests": (True, "dm")}


def _page(settings: dict) -> dict:
    """The settings as the Settings page reads them: `briefing`, and
    `answers` "thread" or "home" for the card's place; never `registry` or
    `commute`."""
    out = {k: v for k, v in settings.items()
           if k not in ("one_list", "cards", "registry", "commute", *RETIRED)}
    out["answers"] = "thread" if settings.get("cards", DEFAULT_CARDS) == "thread" else "home"
    return out


class Home:
    """Home as the web front end serves it (WebFrontend.home): Today's
    payload for a device, an item and the choices on it, and the tick,
    which tells the open apps when Today changed."""

    def __init__(self, fe, *, clock: Callable[[], float] = time.time,
                 sources: Callable[..., Sources] | None = None,
                 background: bool = True) -> None:
        self.fe = fe
        self.clock = clock
        self._sources = sources
        self.background = background
        self._briefing = _Briefing(_ea_dir() / "state" / "briefing-latest.json")
        self._lock = threading.Lock()
        self._ledger_stamp: list | None = None
        self._cache: dict[str, tuple[float, dict]] = {}
        self._mails: dict[str, tuple[float, list]] = {}
        self._finds: dict[str, tuple[float, list]] = {}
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
        fe = self.fe
        src = Sources(now=now, zone=zone, device_zone=device_zone if _valid_zone(device_zone) else "",
                      dm=fe.dm_channel(fe.owner_id),
                      one_list=bool(getattr(fe, "one_list", False)),
                      commute_on=self.commute_mode() == "on",
                      briefing_place=self.settings.get("briefing", DEFAULT_BRIEFING))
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
        if getattr(self.hooks, "sent", None) is not None:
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
            src.chats = _unfinished(fe)
        except Exception as e:
            log.warning("home: the conversations not done could not be read: %s", e)
        try:
            src.requests = fe.requests()
        except Exception as e:
            log.warning("home: Action requests could not be read: %s", e)
        try:
            src.replies, src.rows, src.closed = _ledger_reads(zone, now)
            src.open_ids = set(src.rows)
        except Exception as e:
            # A new install's ledger file has no tables until the first write.
            if "no such table" in str(e) and type(e).__name__ == "OperationalError":
                log.debug("home: the ledger has no tables yet")
            else:
                log.warning("home: the ledger could not be read: %s", e)
        self.seen_items(src)
        try:
            src.travel = _travel()
        except Exception as e:
            log.debug("home: travel mode could not be read: %s", e)
        src.vips = frozenset(_insight.vip_senders())
        src.reports = self.reports()
        mark_keep(src)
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
        """A device read Today: the items on its list are recorded as shown
        (item_change.note), each fresh when it is new or changed since its
        last showing. Never raises."""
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

    # This week (Settings, This week): the measured facts, read when he opens it

    def week(self) -> dict:
        """The This week page (WeekPage, /api/settings/week): last week's
        closing lines, built in code from the ledger's history once a week
        and kept in Home's store (WEEK_STATE: closure_scorecard.week_line,
        with the reply check's line under "checks"), and the patterns in
        the owner's own work (home_insight.week_lines), each naming its
        item by the words Today shows for it, else not shown. {"lines":
        [...], "patterns": [...]}; a part that cannot be read is left out."""
        try:
            import user_tz
        except ModuleNotFoundError:
            from preprocessor import user_tz
        zone, now = user_tz.zone(), self.clock()
        today = datetime.fromtimestamp(now, zone).date()
        lines: list[str] = []
        try:
            sc = _scorecard()
            got = self._meta(WEEK_STATE)
            if got.get("week") != sc.week_of(today - timedelta(days=7)):
                got = sc.week_line(today=today, zone=zone)
                try:
                    got["checks"] = _reply_checks().week_line(today=today, zone=zone)
                except Exception as e:
                    log.warning("home: last week's reply check line could not be built: %s", e)
                self._meta_set(WEEK_STATE, got)
            checks = got.get("checks") if isinstance(got.get("checks"), dict) else {}
            sync = got.get("sync") if isinstance(got.get("sync"), dict) else {}
            lines = [str(x) for x in (got.get("line"), checks.get("line"), got.get("drafts_line"), sync.get("line"))
                     if x]
        except Exception as e:
            log.warning("home: last week's closing line could not be built: %s", e)
        patterns: list[str] = []
        try:
            src = self.sources("")
            listed = _left_all(src)
            names = {str(x.get("_lid") or x.get("_case") or ""): str(x.get("title") or "") for x in listed}
            names.update({f"case:{x['_case']}": str(x.get("title") or "") for x in listed if x.get("_case")})
            open_ids = [k for k in names if k]
            h = _insight.load(now, owner_signals=OWNER_SIGNALS)
            patterns = _insight.week_lines(_insight.candidates(h, now=now, zone=zone, open_ids=open_ids), names)
        except Exception as e:
            log.warning("home: the patterns of this week could not be read: %s", e)
        return {"lines": lines, "patterns": patterns}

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
        of each kind (build() shows today's text only where the briefing
        goes to Home alone): its kind, text and time. A `view` an older run
        stored beside the text is not read; Today never lists the post's
        own list."""
        out = []
        for kind in REPORTS:
            r = self._meta(f"report:{kind}")
            if r.get("text"):
                out.append({"kind": kind, "text": str(r["text"]), "at": float(r.get("at") or 0)})
        return out

    # the payload

    def payload(self, device_zone: str = "", checkin: bool = False, full: str = "") -> dict:
        """Today for a device's time zone. The tick's own look (no zone) is
        the one the shadows and the work record read; a device's read
        records the items it was shown (note_shown). `checkin` and `full`
        (an older copy of the app's visit and its whole list after work)
        change nothing."""
        key = device_zone if _valid_zone(device_zone) else ""
        hit = self._cache.get(key)
        now = self.clock()
        if hit and now - hit[0] < FRESH_S:
            return hit[1]
        src = self.sources(key)
        src.hidden = self._hidden()
        src.commute = self.commute_card(src.now)
        p = build(src)
        if not key and self.settings.get("registry") == "shadow":
            self._registry_src = src
        if not key:
            self._listed_src = src
        else:  # a device reads it: the owner sees these items
            self.note_shown(src)
        self._cache[key] = (now, p)
        return p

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
            self._cache.clear()  # the apps read again now: never a device's copy from before the change
            self.fe.home_changed()
        if self.background:
            _prewarm(self.fe, p.get("left"))
        self._shadow()
        self._record_shown()
        self._commute(p)
        return p

    def moved(self) -> bool:
        """The ledger was written since the last call: Home's tick runs now,
        not at its minute. Its file's stamp and its write-ahead log's; an
        empty log is a reader's, not a write."""
        led, stamp = _ledger(), []
        for end in ("", "-wal"):
            try:
                st = os.stat(f"{led.DB_PATH}{end}")
            except OSError:
                continue
            if st.st_size:
                stamp.append((end, st.st_mtime_ns, st.st_size))
        was, self._ledger_stamp = self._ledger_stamp, stamp
        return was is not None and was != stamp

    def _commute(self, p: dict) -> None:
        """The commute's morning work with the web block's `home.commute`
        "shadow" or "on": once a morning in its window, after the morning
        briefing arrived, the pick (commute.tick); with "on" its texts made
        ahead and kept current (commute.ready: a document's reading by the
        owner's local model first), on a thread of its own when Home runs
        in the background, so drawing Home never waits on a model.
        Otherwise only, once a day, the texts an earlier morning made leave
        the web store (commute.sweep), and, where the block says "on" and
        Claude is what is missing, a work order already taken in goes on
        (commute.orders)."""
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
            if self.settings.get("commute") == "on":
                try:
                    _commute().orders()
                except Exception as e:
                    log.warning("home: a commute's work order did not go on: %s", e)
            return
        briefed = any(r.get("kind") == "morning-briefing"
                      and datetime.fromtimestamp(float(r.get("at") or 0), _home_zone()).date() == today
                      for r in self.reports())
        home_mode = str((getattr(self._listed_src, "listed", None) or {}).get("mode") or "normal")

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
        "on" and Claude set up."""
        if self.commute_mode() != "on":
            on = self.settings.get("commute") == "on"  # in the block: Claude is what is missing
            return {"ok": False, "said": _commute().NEEDS_CLAUDE if on else "The commute is not turned on."}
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
        be read (any process but the owner's). "off" while Claude is not set
        up here (the front end's claude_on, as a conversation's Claude button
        asks): no pick, no text made and no card, until it is."""
        web = _live_web_block()
        if web is not None:
            mode = home_settings(web).get("commute", DEFAULT_COMMUTE)
            if mode == DEFAULT_COMMUTE:
                self.settings.pop("commute", None)
            else:
                self.settings["commute"] = mode
        mode = self.settings.get("commute", DEFAULT_COMMUTE)
        claude_on = getattr(self.fe, "claude_on", None)
        return mode if mode == DEFAULT_COMMUTE or claude_on is None or claude_on() else DEFAULT_COMMUTE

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

    # the forecast line's "Where am I?" (sky.py)

    def here(self, lat, lon, tz: str = "") -> dict:
        """POST /api/home/here: the place of the device that asks, for this
        trip (sky.set_trip), and Home read again. ValueError in plain words."""
        out = _sky.set_trip(lat, lon, tz, now=self.clock())
        self.changed()
        return out

    # Follow where I am (docs/webchat.md, Weather): a device the front end lets report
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
        return _items().item(src, ref, fe=self.fe, pending=self.acts.pending().get(ref), mail=self.mail,
                             keep=getattr(self.hooks, "keep", None))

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
    """The deeper briefings of the first items of Today's list, ahead of a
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


def _unfinished(fe) -> list[dict]:
    """The conversations that are not done: each whose state is needs_you
    or waiting (WebStore.needs), a stale one too, less those he put aside
    (Open, not now has their items) and those that wait on a tap (their
    card is on the list). `_room` is its room's project."""
    rows = [r for r in fe.store.needs() if not r.get("aside")]
    named = getattr(fe, "named", None)
    if callable(named):
        rows = named(rows)
    projects = _room_projects(fe) if rows else {}
    for r in rows:
        r["_room"] = (projects.get(r["channel"]) or {}).get("name") or ""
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
    cutoff = datetime.fromtimestamp(now - 2 * 86400, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    conn = ledger.guarded_connect(ledger.DB_PATH, read_only=True)
    try:
        import sqlite3
        # A row merged into another open row is one item with it
        # (project_store.merged_into): Home shows the row it joined, as the
        # briefing's ranking does, and lists no reply for it alone.
        try:
            merged = {str(a): str(b) for a, b in conn.execute(
                "SELECT m.merged_id, m.primary_id FROM item_merges m JOIN ledger p ON p.id = m.primary_id "
                "WHERE p.status NOT IN ('completed', 'closed')")}
        except sqlite3.Error:
            merged = {}
        for r in rows:
            if r.get("id") in merged:
                r["merged_into"] = merged[r["id"]]
        conn.row_factory = sqlite3.Row
        closed = [dict(r) for r in conn.execute(
            "SELECT id, description, closed_at, conversation_id, metadata, last_action FROM ledger WHERE status IN "
            "('completed', 'closed') AND (source IS NULL OR source = '') AND closed_at >= ? AND NOT "
            + ledger.MADE_ITEM_SQL + " ORDER BY closed_at DESC LIMIT 200", (cutoff,))]
    finally:
        conn.close()
    replies = ledger.reply_backlog(rows, datetime.fromtimestamp(now, zone).date(), draft_convs=None, zone=zone,
                                   cap=ledger.REPLY_BACKLOG_CAP,
                                   min_days=ledger.reply_ladder()["draft"])
    by_id = {r.get("id"): r for r in rows if r.get("id")}
    return replies, by_id, closed


def _travel() -> dict:
    try:
        import quiet_hours
    except ModuleNotFoundError:
        from preprocessor import quiet_hours
    return dict(quiet_hours._get_travel())


# ── Settings: Home ───────────────────────────────────────────────────

class HomeSettings:
    """The Home page of the web chat's Settings (/api/settings/home): where
    the briefing goes and where the owner answers. A save writes the web
    block's `home` in the owner-private chat.json, as the Notifications page
    does (web_notify_settings._rewrite), and keeps every other key the block
    holds (RETIRED among them). The bot's web wiring makes it; it registers
    the This week page (WeekPage, /api/settings/week) and the watched
    transcript folders' page (transcript_watch.WebSettings,
    /api/settings/transcripts) and the scratch-file tidy's switch (state_tidy.WebSettings,
    /api/settings/tidy) and the Closed without asking page
    (closed_unasked_page.WebSettings, /api/settings/closed) and the threads
    the owner opened (opened_threads.WebSettings, /api/settings/opened)
    beside it where the front end has none yet."""

    def __init__(self, fe) -> None:
        self.fe = fe
        pages = getattr(fe, "settings_pages", None)
        if isinstance(pages, dict) and "week" not in pages:
            pages["week"] = WeekPage(fe)
        if isinstance(pages, dict) and "transcripts" not in pages:
            try:
                try:
                    import transcript_watch as tw
                except ModuleNotFoundError:
                    from preprocessor import transcript_watch as tw
                pages["transcripts"] = tw.WebSettings()
            except Exception as e:
                log.warning("home: the transcript folders' Settings page is not served: %s", e)
        if isinstance(pages, dict) and "tidy" not in pages:
            try:
                try:
                    import state_tidy
                except ModuleNotFoundError:
                    from preprocessor import state_tidy
                pages["tidy"] = state_tidy.WebSettings()
            except Exception as e:
                log.warning("home: the tidy's Settings page is not served: %s", e)
        if isinstance(pages, dict) and "closed" not in pages:
            try:
                try:
                    import closed_unasked_page
                except ModuleNotFoundError:
                    from preprocessor import closed_unasked_page
                pages["closed"] = closed_unasked_page.WebSettings(fe)
            except Exception as e:
                log.warning("home: the Closed without asking page is not served: %s", e)
        if isinstance(pages, dict) and "opened" not in pages:
            try:
                try:
                    import opened_threads
                except ModuleNotFoundError:
                    from preprocessor import opened_threads
                pages["opened"] = opened_threads.WebSettings(fe)
            except Exception as e:
                log.warning("home: the list of opened threads is not served: %s", e)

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
            if k == "briefing":
                if v not in BRIEFING_PLACES:
                    raise ValueError(f"The briefing goes to Ask {_brand.assistant()} and Home, to Home or to Ask {_brand.assistant()}.")
                changes[k] = v
            elif k == "answers":
                if v not in ANSWER_PLACES:
                    raise ValueError("You answer in the conversation or on Home.")
                changes["one_list"], changes["cards"] = ANSWER_PLACES[v]
            elif k in RETIRED:
                continue  # an older copy of the app: nothing reads it now
            else:
                raise ValueError(f"Home has no setting named {str(k)[:40]!r}.")
        try:
            import web_notify_settings as wns
        except ModuleNotFoundError:
            from preprocessor import web_notify_settings as wns
        merged: dict = {}

        def change(block: dict) -> None:
            web = block.get("web") if isinstance(block.get("web"), dict) else {}
            kept = web.get("home") if isinstance(web.get("home"), dict) else {}
            merged.update(home_settings(web, cards_default(self.fe)))
            merged.update(changes)
            block["web"] = {**web, "home": {**kept, **merged}}
        if changes:
            try:
                wns._rewrite(change, "Home settings")
            except wns.NotifyRefused as e:
                raise ValueError(str(e)) from None
            log.info("web chat: Home settings saved (%s): %s",
                     str((who or {}).get("credential") or "unknown")[:20], json.dumps(changes, sort_keys=True))
        else:
            h = self._home()
            merged.update(h.settings if h else home_settings(getattr(self.fe, "cfg", {}), cards_default(self.fe)))
        h = self._home()
        if h is not None:
            h.settings = dict(merged)
            h._cache.clear()
            try:
                self.fe.home_changed()
            except Exception:
                pass
        if isinstance(getattr(self.fe, "cfg", None), dict):
            home = self.fe.cfg.get("home") if isinstance(self.fe.cfg.get("home"), dict) else {}
            self.fe.cfg["home"] = {**home, **merged}
        return {**_page(merged), "saved": True}


class WeekPage:
    """This week, a Settings page that only reads (/api/settings/week): the
    measured facts of the owner's own work that Today no longer says (last
    week's closing lines, the patterns in what waits and what closes), in
    one quiet place he opens on purpose (Home.week)."""

    def __init__(self, fe) -> None:
        self.fe = fe

    def get(self) -> dict:
        h = getattr(self.fe, "home", None)
        return h.week() if h is not None else {"lines": [], "patterns": []}

    def save(self, body: Any, who: dict | None = None) -> dict:
        raise ValueError("This week only shows what happened; there is nothing to change.")
