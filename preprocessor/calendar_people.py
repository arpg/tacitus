#!/usr/bin/env python3
"""Meetings with people: the next events, and the last one, with given
people across the owner's calendars, read by person (docs/ea/scheduling.md,
"Meetings with someone"; docs/ARCHITECTURE.md, "Item context").

A turn never picks a date range to look for a meeting: it asks for the
people, and this module reads every calendar once over the whole span
(PAST_DAYS back, the `calendar.days_ahead` setting ahead, HORIZON_DAYS by
default) and matches.

Owner-side and read-only on the calendars: the reads need the owner's
tokens (Outlook through graph_client, each Google account through the
calendar client) or the Mac's app (the accounts seam, where the calendar
backend is `macos`), so a resident process gets them through the mediated
verbs `graph_actions.py events-with` and `check-tie`.

How the calendars are read (window). The span is read in two parts: the
days back (PAST_DAYS back to the time of that read, only for the last
meeting) and the days ahead (from the end of the days back to the
horizon). A good read of a part (every calendar read) is kept: the days
ahead serve every lookup for CACHE_S (every item of a pack), the days
back for BACK_S, and an older read of the days back still serves while
the next one is read in the background. One read of a part runs at a
time; a caller that needs it waits on that read. A turn waits
READ_TIMEOUT_S for the days ahead. When they do not come in that time
(slow) or their read raises (failed), the turn gets the last good read
up to STALE_S old with its age (Window.age_s, Window.why), else a window
that says which of the two; a date never goes without its age. The slow
read goes on and fills the cache. The bot reads both parts at its start
and every WARM_S after (start_warm), so a turn after a restart or a
quiet spell finds them read.

A check on one time (between: whether a meeting is booked, for
invite_offer.on_calendar) reads that time alone, now, and keeps nothing:
the event it looks for may be a minute old.

What is logged (the logger `calendar_people`: the bot's log and its
journal): a read slower than a turn waits, with its seconds; a turn that
stopped waiting, and what it got; a calendar not read, by kind (Outlook,
Google, the Mac) and the error's type, never an address; a read that failed as a
whole; a calendar read again. A calendar not read on FAIL_REPEAT reads of
the days ahead in a row goes to the status light's calendar condition
(calendar_reads.mark): an Outlook or Mac calendar only where it is the
calendar backend, cleared by the next good read; a Google one, cleared
by the preprocess's next good read, as the light's other notes are.

Identity. An event is with a person for certain when one of its
attendees or its organizer is one of the person's identifiers: every
address of the whole person in the people store, merges followed both
ways, else the address as given. A name in an event's title is never
identity: an event with no attendee data (no one but the owner on it)
whose title holds every word of one of the person's full names is a
`possible` match, marked so, never a certain one. Cancelled events and the
EA's own holds are no meetings; an [auto] mirror on the EA-Managed
calendar is not read (only each account's own calendar is).

What a lookup says (status): `found` (a certain meeting ahead within the
horizon), `possible` (only possible ones), `none` (every calendar read
and nothing), `unread` (nothing found and a calendar could not be read:
never "none"), `no_people` (no one to look for).

A ledger row tied to a meeting (`before_event` in its metadata, set only
through ledger.patch's and ledger.lodge's named argument, from
`ledger.py add|update --before-event <event id> [--lead-days N]`): its
date is the meeting's day on the owner's clock less the lead
(ledger.tie_due), written in its `deadline`, so Home and the briefing read
it as any deadline. check_tie refuses a tie to an event that is not on a
calendar within the horizon, is over or cancelled, or does not involve the
row's people (a certain match, or one of the thread's offer holds); an
event he named in a turn he started is tied with `--owner-named`. follow
(the calendar reconciler's tick, every half hour) moves each tied row's
date when its meeting moves, one event each, and makes a row whose
meeting is gone need him (due that day, the hold dropped). A calendar it
could not read changes nothing.

    calendar_people.py follow [--apply] [--json]   tied rows follow their meetings (owner)
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from functools import partial
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

HORIZON_DAYS = 90       # the setting calendar.days_ahead
PAST_DAYS = 90          # how far back the last meeting is looked for
PER_PERSON = 3          # the next meetings a lookup gives per person
CACHE_S = 300           # a read of the days ahead serves every lookup this long
BACK_S = 6 * 3600       # a read of the days back serves this long; an older one serves while the next is read
STALE_S = 3 * 3600      # a slow or failed read: a turn gets the last good read up to this old, with its age
READ_TIMEOUT_S = 8.0    # a turn waits this long for the days ahead
BETWEEN_S = 60.0        # one read of a short span (between), all calendars together
READ_MAX_S = 300.0      # a read still going after this long no longer holds back the next one
WARM_S = 900            # the bot reads the calendars this often (start_warm)
FAIL_REPEAT = 2         # a calendar not read on this many reads in a row goes to the status light
LEAD_DAYS = 1           # a tied row is due this many days before its meeting
LEAD_MAX = 60
TITLE_CHARS = 120
# The roles whose people a meeting of an item is with (people.COUNTERPART_ROLES):
# not everyone copied.
ROLES = ("asker", "owed_to", "waiting_on", "about")
MATCHES = ("certain", "possible")
STATUSES = ("found", "possible", "none", "unread", "no_people")
TIE_WHY = ("with_people", "offer_hold", "owner_named")
OUTLOOK = "outlook"
# The calendars on this Mac, one calendar here: read together or not at all.
MAC = "macos"
# The main calendar while the record of which one it is cannot be read
# (accounts.AccountsUnreadable): not Outlook, nor any other by name.
MAIN = "main calendar"
# The one name a window gives in `unread` when no calendar answered (a slow
# or failed read with no good read to serve): never a calendar's own name.
EVERY = "every calendar"
WHY = ("slow", "failed")
EA_HOLD_CATEGORY = "ea hold"
_PID = re.compile(r"p_[0-9a-f]{16}")
OUTLOOK_SELECT = ("id,subject,start,end,attendees,organizer,isAllDay,isCancelled,isOrganizer,"
                  "categories,showAs,type,responseStatus,createdDateTime")
# Who the follow pass writes as, and the words its events carry.
FOLLOW_ACTOR = "code:calendar"
MOVED = "the meeting it is tied to moved"
GONE = "the meeting it was tied to is gone"

# The calendars this process reads: None reads the owner's own, live; a
# test puts an object with read(start, end) and get(calendar, event_id).
# read gives (events, calendars read, calendars not read) and may add a
# fourth item, {calendar not read: the exception}.
SOURCE = None

log = logging.getLogger("calendar_people")

# One module under either name, so a test's SOURCE is the one every
# importer reads.
sys.modules.setdefault("calendar_people", sys.modules[__name__])
sys.modules.setdefault("preprocessor.calendar_people", sys.modules[__name__])


def _mod(name: str):
    try:
        return __import__(name)
    except ModuleNotFoundError:
        import importlib
        return importlib.import_module(f"preprocessor.{name}")


def horizon_days() -> int:
    """Days ahead a lookup reads (preferences setting `calendar.days_ahead`)."""
    try:
        return int(_mod("preferences").setting("calendar.days_ahead", HORIZON_DAYS).value)
    except Exception:
        return HORIZON_DAYS


def _zone():
    return _mod("user_tz").zone()


def _utc(value) -> datetime | None:
    """An aware time from an ISO stamp; one with no offset is UTC (Graph
    answers in UTC with no offset)."""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        d = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            d = datetime.fromisoformat(text[:19])
        except ValueError:
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _iso(d: datetime) -> str:
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ── the events, as one shape ─────────────────────────────────────────

def event(*, id: str, calendar: str, start, end, title: str = "", all_day: bool = False,
          others=(), cancelled: bool = False, hold: bool = False, declined: bool = False,
          declined_by=(), series: bool = False, created="") -> dict:
    """One event in the shape every reader here uses: times in UTC
    (`start`/`end`, a date alone for an all-day event), `others` the
    addresses on it besides the owner (attendees and organizer, rooms left
    out), lowercased. `declined` is the owner's own no and `declined_by`
    the others who said no; `series` marks one meeting of a repeating one;
    `created` is when it was made, "" when the calendar does not say."""
    def mails(v) -> list[str]:
        return sorted({str(a).strip().lower() for a in v or () if a and "@" in str(a)})

    def stamp(v):
        if all_day:
            return str(v or "")[:10]
        d = _utc(v)
        return _iso(d) if d else ""
    made = _utc(created)
    return {"id": str(id or ""), "calendar": str(calendar or ""), "start": stamp(start), "end": stamp(end),
            "all_day": bool(all_day), "title": " ".join(str(title or "").split())[:TITLE_CHARS],
            "others": mails(others), "cancelled": bool(cancelled), "hold": bool(hold),
            "declined": bool(declined), "declined_by": mails(declined_by), "series": bool(series),
            "created": _iso(made) if made else ""}


def from_graph(e: dict, me: set[str], calendar: str = OUTLOOK) -> dict:
    """A Graph calendarView event in the shape above. The client for the
    calendars on a Mac gives the same shape (`calendar` MAC)."""
    def addr(x):
        return str(((x or {}).get("emailAddress") or {}).get("address") or "").strip().lower()
    others = {addr(a) for a in e.get("attendees") or [] if str(a.get("type") or "").lower() != "resource"}
    if e.get("isOrganizer") is not True:
        others.add(addr(e.get("organizer")))
    others = {a for a in others if a and a not in me}
    no = {addr(a) for a in e.get("attendees") or [] if (a.get("status") or {}).get("response") == "declined"}
    cats = {str(c).strip().lower() for c in e.get("categories") or []}
    all_day = bool(e.get("isAllDay"))
    return event(id=e.get("id", ""), calendar=calendar, start=(e.get("start") or {}).get("dateTime"),
                 end=(e.get("end") or {}).get("dateTime"), title=e.get("subject") or "", all_day=all_day,
                 others=others, cancelled=bool(e.get("isCancelled")), hold=EA_HOLD_CATEGORY in cats,
                 declined=(e.get("responseStatus") or {}).get("response") == "declined", declined_by=no & others,
                 series=e.get("type") in ("occurrence", "exception"), created=e.get("createdDateTime"))


def from_google(item: dict, account: str, me: set[str]) -> dict:
    """A Google Calendar API event in the shape above."""
    s, t = item.get("start") or {}, item.get("end") or {}
    all_day = "date" in s and "dateTime" not in s
    others = {str(a.get("email") or "").strip().lower() for a in item.get("attendees") or []
              if not a.get("self") and not a.get("resource")}
    org = item.get("organizer") or {}
    if not org.get("self"):
        others.add(str(org.get("email") or "").strip().lower())
    others = {a for a in others if a and a not in me and a != account.lower()}
    no = [a for a in item.get("attendees") or [] if a.get("responseStatus") == "declined"]
    return event(id=item.get("id", ""), calendar=account, start=s.get("dateTime") or s.get("date"),
                 end=t.get("dateTime") or t.get("date"), title=item.get("summary") or "", all_day=all_day,
                 others=others, cancelled=item.get("status") == "cancelled",
                 declined=any(a.get("self") for a in no),
                 declined_by=others & {str(a.get("email") or "").strip().lower() for a in no},
                 series=bool(item.get("recurringEventId")), created=item.get("created"))


def _raise(e: Exception):
    raise e


class LiveCalendars:
    """The owner's own calendars: Outlook or the calendars on his Mac, and
    each Google account's own calendar (scheduling-preferences.json). Owner
    process only."""

    def accounts(self) -> list[str]:
        try:
            return [a["email"] for a in _mod("google_calendar_client")._get_google_accounts() if a.get("email")]
        except Exception:
            return []

    def parts(self, start: datetime, end: datetime) -> list[tuple[str, Callable[[], list[dict]]]]:
        """Each calendar by name, with the read of its own events."""
        me = _mod("institution").owner_addresses()   # never someone he meets

        def mac():
            return [from_graph(e, me, MAC) for e in _mod("accounts").calendar().get_calendar_view(start, end)]

        def outlook():
            params = {"startDateTime": start.isoformat(), "endDateTime": end.isoformat(),
                      "$select": OUTLOOK_SELECT, "$orderby": "start/dateTime", "$top": 200}
            return [from_graph(e, me) for e in _mod("graph_client").graph_get_all("/me/calendarView", params)]

        def google(acct):
            svc = _mod("google_calendar_client")._build_service(acct)
            if not svc:
                raise RuntimeError("no sign-in")
            events, token = [], None
            while True:
                got = svc.events().list(calendarId="primary", timeMin=start.isoformat(),
                                        timeMax=end.isoformat(), singleEvents=True, orderBy="startTime",
                                        maxResults=500, pageToken=token).execute()
                events += [from_google(i, acct, me) for i in got.get("items", [])
                           if "[auto]" not in str(i.get("summary") or "")]
                token = got.get("nextPageToken")
                if not token:
                    return events
        out: list[tuple[str, Callable[[], list[dict]]]] = []
        try:
            backend = _backend()
            if backend != "google":
                out.append((MAC, mac) if backend == MAC else (OUTLOOK, outlook))
        except _mod("accounts").AccountsUnreadable as e:
            # The main calendar, whichever it is, is not read: never
            # Outlook's in place of another.
            out.append((MAIN, partial(_raise, e)))
        return out + [(acct, partial(google, acct)) for acct in self.accounts()]

    def read(self, start: datetime, end: datetime) -> tuple[list[dict], list[str], list[str], dict]:
        """(events, calendars read, calendars that could not be read, {each
        of those: its exception}). The caller logs the failures (window)."""
        events, read, unread, errors = [], [], [], {}
        for name, get in self.parts(start, end):
            try:
                events += get()
                read.append(name)
            except Exception as e:
                unread.append(name)
                errors[name] = e
        return events, read, unread, errors

    def get(self, calendar: str, event_id: str) -> dict | None:
        """One event by id; None when the calendar says it is gone (404,
        410); raises when the read fails otherwise."""
        me = _mod("institution").owner_addresses()   # never someone he meets
        if calendar == OUTLOOK:
            graph = _mod("graph_client")
            try:
                return from_graph(graph.graph_get(f"/me/events/{graph._id(event_id)}",
                                                  {"$select": OUTLOOK_SELECT}), me)
            except Exception as e:
                if getattr(getattr(e, "response", None), "status_code", None) in (404, 410):
                    return None
                raise
        if calendar == MAC:
            try:
                return from_graph(_mod("accounts").calendar().get_event(event_id), me, MAC)
            except Exception as e:
                if getattr(e, "code", "") == "not-found":
                    return None
                raise
        svc = _mod("google_calendar_client")._build_service(calendar)
        if not svc:
            raise RuntimeError("no sign-in")
        try:
            return from_google(svc.events().get(calendarId="primary", eventId=event_id).execute(), calendar, me)
        except Exception as e:
            if getattr(getattr(e, "resp", None), "status", None) in (404, 410):
                return None
            raise


def _source():
    return SOURCE if SOURCE is not None else LiveCalendars()


def between(start: datetime, end: datetime, timeout: float = BETWEEN_S) -> list[dict]:
    """The events from `start` to `end` on every calendar that answers,
    read now and not kept: for a check that must see an event made a minute
    ago (invite_offer.on_calendar). The calendars are read side by side, so
    one that fails or has no answer in `timeout` gives no events and takes
    none from the others; it is logged by kind. The caller takes an empty
    answer as "not found", never as "free"."""
    try:
        parts = _source().parts(start, end)
    except Exception as e:
        log.warning("calendar_people: the read of one time failed (%s)", type(e).__name__)
        return []
    got: dict[int, list[dict] | Exception] = {}

    def run(i: int, get) -> None:
        try:
            got[i] = get()
        except Exception as e:
            got[i] = e
    threads = [threading.Thread(target=run, args=(i, get), daemon=True, name="calendar-people-between")
               for i, (_name, get) in enumerate(parts)]
    for t in threads:
        t.start()
    until, events = time.monotonic() + timeout, []
    for i, (name, _get) in enumerate(parts):
        threads[i].join(max(0.0, until - time.monotonic()))
        answer = got.get(i)
        if isinstance(answer, list):
            events += answer
        else:
            log.warning("calendar_people: %s was not read for one time (%s)", _LABEL[_kind(name)],
                        f"no answer in {timeout:.0f}s" if answer is None else type(answer).__name__)
    return events


# ── the reads, kept for every lookup ─────────────────────────────────

@dataclass
class Window:
    start: datetime
    end: datetime
    events: list
    read: list
    unread: list
    at: float = 0.0       # time.monotonic() of the read of the days ahead it holds
    age_s: float = 0.0    # served stale: how old that read is (0: fresh)
    why: str = ""         # "slow" or "failed" (WHY): what the fresh read did when the turn stopped waiting

    def by_id(self, event_id: str) -> dict | None:
        return next((e for e in self.events if e["id"] == event_id), None)


@dataclass
class _Part:
    """One read of the days back or the days ahead. Kept only when every
    calendar answered (no `unread`)."""
    start: datetime
    end: datetime
    events: list
    read: list
    unread: list
    at: float
    began: float


class _Read:
    """One read of a part, running or done; a caller that needs the part
    waits on `done`."""

    def __init__(self, which: str, start: datetime, end: datetime, gen: int, inline: bool = False):
        self.which, self.start, self.end, self.gen, self.inline = which, start, end, gen, inline
        self.began = _mono()
        self.done = threading.Event()
        self.part: _Part | None = None
        self.error: Exception | None = None

    def running(self) -> bool:
        return not self.done.is_set() and _mono() - self.began < READ_MAX_S


_CACHE: dict = {}       # (key, "back" | "ahead") -> the last good _Part
_READS: dict = {}       # (key, "back" | "ahead") -> the last _Read started
_CACHE_LOCK = threading.Lock()
_GEN = [0]              # clear_cache's count: a read started before it keeps nothing
_FAILS: dict = {}       # calendar -> reads of the days ahead in a row that did not read it
_NOTED: set = set()     # calendars this process put on the status light
_CLEARED: set = set()   # calendars this process cleared from it at least once
_SLACK = timedelta(hours=1)
_LABEL = {"outlook": "the Outlook calendar", "google": "a Google calendar",
          MAC: "the calendars on the Mac", MAIN: "the main calendar"}


def _mono() -> float:
    return time.monotonic()


def clear_cache() -> None:
    with _CACHE_LOCK:
        _GEN[0] += 1
        _CACHE.clear()
        _READS.clear()
        _FAILS.clear()
        _NOTED.clear()
        _CLEARED.clear()


def _kind(calendar: str) -> str:
    """outlook, macos, google or MAIN: which calendar, never the account's
    address."""
    return calendar if calendar in (OUTLOOK, MAC, MAIN) else "google"


def _owner() -> bool:
    try:
        return bool(_mod("owner_trust").is_owner_process())
    except Exception:
        return False


def _backend() -> str:
    """This install's calendar backend, by the owner's choice
    (accounts.configured); "" when it cannot be told. "google" and "macos"
    have no Outlook calendar to read; every other answer reads it. Raises
    AccountsUnreadable when the owner's record of the choice is there and
    cannot be read: no calendar is then the main one."""
    accounts = _mod("accounts")
    try:
        return accounts.configured("calendar", owner=True)
    except accounts.AccountsUnreadable:
        raise
    except Exception:
        return ""


def is_main(calendar: str) -> bool:
    """Whether an event's `calendar` is the owner's main one: Outlook, the
    Mac's, or the account an install with only Google calendars names for
    his calendar. Any other Google calendar may be a family's."""
    if calendar in (OUTLOOK, MAC):
        return True
    accounts = _mod("accounts")
    try:
        return bool(calendar) and _backend() == "google" and (
            accounts.account("calendar", owner=True).lower() == calendar.lower())
    except accounts.AccountsUnreadable:
        return False


def _is_the_calendar(kind: str) -> bool:
    """Whether the main calendar, Outlook or the Mac's, is this install's: one
    that is not read goes to the light only there. Neither is, and MAIN goes
    nowhere, while the record of the choice cannot be read: the light has a
    condition for that (status_light.src_accounts)."""
    try:
        return (_backend() or "graph") == {OUTLOOK: "graph", MAC: "macos"}.get(kind)
    except _mod("accounts").AccountsUnreadable:
        return False


def _light_error(err) -> str:
    """What the light's record keeps of an error: a NativeError's code, since
    its text may hold a word that reads as another reason."""
    if err is None:
        return ""
    code = getattr(err, "code", None)
    return code if isinstance(code, str) and code else f"{type(err).__name__}: {err}"


def _light_name(calendar: str) -> str:
    """The calendar's name in the light's record: the Mac's calendars are
    one entry there, the same one the preprocess notes."""
    return _mod("calendar_reads").MAC_ACCOUNT if calendar == MAC else calendar


def _to_light(calendar: str, err) -> bool:
    """A calendar not read on FAIL_REPEAT reads of the days ahead in a row,
    in the owner's record the status light shows (calendar_reads.mark)."""
    kind = _kind(calendar)
    if not _owner() or (kind != "google" and not _is_the_calendar(kind)):
        return False
    try:
        _mod("calendar_reads").mark(kind, _light_name(calendar), _light_error(err))
    except Exception as e:
        log.warning("calendar_people: the status light's record was not written: %s", type(e).__name__)
        return False
    _NOTED.add(calendar)
    return True


def _off_light(calendar: str) -> None:
    """An Outlook or Mac calendar read well: off the light, when this process put it
    there or has not looked yet (a Google one the preprocess clears)."""
    if _kind(calendar) == "google" or not _owner():
        return
    if calendar not in _NOTED and calendar in _CLEARED:
        return
    try:
        _mod("calendar_reads").mark(_kind(calendar), _light_name(calendar), None)
    except Exception as e:
        log.warning("calendar_people: the status light's record was not written: %s", type(e).__name__)
        return
    _NOTED.discard(calendar)
    _CLEARED.add(calendar)


def _tally(which: str, part: _Part, errors: dict) -> None:
    """Log each calendar the read did not read (its kind and the error's
    type, never an address) and, for the days ahead, count it toward the
    status light; a calendar read again is logged and cleared."""
    for cal in part.unread:
        err = errors.get(cal)
        etype = type(err).__name__ if err is not None else "no answer"
        label = _LABEL[_kind(cal)]
        if which != "ahead":
            log.warning("calendar_people: %s was not read for the days back (%s)", label, etype)
            continue
        n = _FAILS[cal] = _FAILS.get(cal, 0) + 1
        if n == 1:
            log.warning("calendar_people: %s was not read (%s)", label, etype)
        if n >= FAIL_REPEAT and _to_light(cal, err) and n == FAIL_REPEAT:
            log.warning("calendar_people: %s was not read on %d reads in a row (%s): on the status light",
                        label, n, etype)
    if which != "ahead":
        return
    if MAIN not in part.unread:
        _FAILS.pop(MAIN, None)      # read again, it is under its own name
    for cal in part.read:
        n = _FAILS.pop(cal, 0)
        if n:
            log.warning("calendar_people: %s was read again after %d reads that did not read it",
                        _LABEL[_kind(cal)], n)
        _off_light(cal)


def _run(job: _Read, key, src) -> None:
    """Read one part from `src`: keep it when every calendar answered, log
    what did not, and log a read in the background slower than a turn
    waits."""
    try:
        got = src.read(job.start, job.end)
        errors = got[3] if len(got) > 3 and isinstance(got[3], dict) else {}
        part = _Part(job.start, job.end, list(got[0]), list(got[1]), list(got[2]), _mono(), job.began)
        if job.gen == _GEN[0]:
            _tally(job.which, part, errors)
        if not part.unread:
            with _CACHE_LOCK:
                old = _CACHE.get((key, job.which))
                if job.gen == _GEN[0] and (old is None or old.began <= part.began):
                    _CACHE[(key, job.which)] = part
        job.part = part
        took = part.at - job.began
        if took > READ_TIMEOUT_S and not job.inline:
            log.warning("calendar_people: the days %s took %.1fs to read (a turn waits %.0fs)",
                        job.which, took, READ_TIMEOUT_S)
    except Exception as e:
        job.error = e
        log.warning("calendar_people: the read of the days %s failed as a whole (%s)", job.which, type(e).__name__)
    finally:
        job.done.set()


def _begin(key, src, which: str, start: datetime, end: datetime, *, inline: bool) -> _Read:
    """The read of one part: the one running when it covers the span, else
    a new one (in the caller's thread with `inline`, else in the
    background)."""
    with _CACHE_LOCK:
        job = _READS.get((key, which))
        if not inline and job is not None and job.running() and job.start <= start + _SLACK \
                and job.end >= end - _SLACK:
            return job
        if job is not None and not job.done.is_set() and not job.running():
            log.warning("calendar_people: a read of the days %s has had no answer for %.0fs; reading again",
                        which, _mono() - job.began)
        job = _Read(which, start, end, _GEN[0], inline)
        _READS[(key, which)] = job
    if inline:
        _run(job, key, src)
    else:
        threading.Thread(target=_run, args=(job, key, src), daemon=True,
                         name=f"calendar-people-{which}").start()
    return job


def _union(start: datetime, end: datetime, back: _Part | None, ahead: _Part, *, age_s: float = 0.0,
           why: str = "") -> Window:
    """One window from the days back (None: not read) and the days ahead,
    each event once: the copy of the later read wins where the two overlap.
    The calendars read and not read are those of the days ahead, which every
    status is about; the days back only add the last meeting."""
    evs: dict = {}
    for p in sorted((x for x in (back, ahead) if x is not None), key=lambda x: x.at):
        for e in p.events:
            evs[(e.get("calendar"), e.get("id"))] = e
    return Window(min(start, ahead.start, *([back.start] if back else [])), max(end, ahead.end),
                  list(evs.values()), list(ahead.read), list(ahead.unread), ahead.at, age_s, why)


def _plan(key, now: datetime, days: int) -> dict:
    """What the cache holds for a window at `now`, and what must be read."""
    start, end = now - timedelta(days=PAST_DAYS), now + timedelta(days=days)
    mono = _mono()
    with _CACHE_LOCK:
        back, ahead = _CACHE.get((key, "back")), _CACHE.get((key, "ahead"))
        bjob = _READS.get((key, "back"))
    back = back if back is not None and back.start <= start + _SLACK else None
    # The days ahead start where the days back end, or a running read of
    # them, so the two never leave a gap; with neither, at now.
    split = min([now] + ([back.end] if back else []) +
                ([bjob.end] if bjob is not None and bjob.running() else []))
    ahead = ahead if ahead is not None and ahead.start <= split else None
    return {"start": start, "end": end, "split": split, "back": back, "ahead": ahead, "mono": mono,
            "need_back": back is None or mono - back.at >= BACK_S,
            "fresh": ahead is not None and ahead.end >= end - _SLACK and mono - ahead.at < CACHE_S}


def _ago(seconds: float) -> str:
    m = int(seconds // 60)
    return f"{m} minute{'' if m == 1 else 's'}" if m < 120 else f"{m // 60} hours"


def window(*, days: int | None = None, now: datetime | None = None, timeout: float | None = None,
           source=None) -> Window:
    """Every event from PAST_DAYS back to `days` ahead (the setting by
    default), from the parts kept for every caller (module docstring, "How
    the calendars are read"). With no `timeout` the caller reads what is
    not kept itself, and a read that fails as a whole raises. With
    `timeout` (a turn), the days ahead not read in that time, or a read of
    them that raised, give the last good read up to STALE_S old with its
    age (`age_s`), else a window whose only calendar not read is EVERY;
    `why` says slow or failed either way."""
    src = source if source is not None else _source()
    now = now or datetime.now(timezone.utc)
    days = horizon_days() if days is None else int(days)
    key = id(src) if source is not None or SOURCE is not None else "live"
    p = _plan(key, now, days)
    start, end = p["start"], p["end"]
    if timeout is None:
        ahead = p["ahead"] if p["fresh"] else None
        if ahead is None:
            job = _begin(key, src, "ahead", p["split"], end, inline=True)
            if job.error is not None:
                raise job.error
            ahead = job.part
        back = p["back"]
        if p["need_back"]:
            job = _begin(key, src, "back", start, now, inline=True)
            if job.error is not None:
                raise job.error
            back = job.part
        return _union(start, end, back, ahead)
    bjob = _begin(key, src, "back", start, now, inline=False) if p["need_back"] else None
    if p["fresh"]:
        return _union(start, end, p["back"], p["ahead"])
    deadline = p["mono"] + timeout
    ajob = _begin(key, src, "ahead", p["split"], end, inline=False)
    ajob.done.wait(max(0.0, deadline - _mono()))
    back = p["back"]
    if back is None and bjob is not None:
        # The days back are not kept at all (a cold start): what is left of
        # the wait goes to them; without them the last meeting is unknown.
        bjob.done.wait(max(0.0, deadline - _mono()))
        back = bjob.part if bjob.done.is_set() else None
    if ajob.done.is_set() and ajob.part is not None:
        return _union(start, end, back, ajob.part)
    why = "failed" if ajob.done.is_set() else "slow"
    waited = _mono() - p["mono"]
    with _CACHE_LOCK:
        last = _CACHE.get((key, "ahead"))
    if last is not None and last.start <= p["split"] and _mono() - last.at <= STALE_S:
        age = _mono() - last.at
        log.warning("calendar_people: a turn stopped waiting for the days ahead after %.1fs (%s); it has "
                    "the read from %s ago", waited, why, _ago(age))
        return _union(start, end, back, last, age_s=age, why=why)
    log.warning("calendar_people: a turn stopped waiting for the days ahead after %.1fs (%s); it has no "
                "read to give", waited, why)
    return Window(start, end, [], [], [EVERY], 0.0, why=why)


def refresh(*, days: int | None = None, now: datetime | None = None, source=None) -> list[str]:
    """Start a read, in the background, of each part that is not fresh (the
    days ahead older than CACHE_S, the days back older than BACK_S):
    start_warm's tick. The parts it started."""
    src = source if source is not None else _source()
    now = now or datetime.now(timezone.utc)
    days = horizon_days() if days is None else int(days)
    key = id(src) if source is not None or SOURCE is not None else "live"
    p = _plan(key, now, days)
    out = []
    if p["need_back"]:
        _begin(key, src, "back", p["start"], now, inline=False)
        out.append("back")
    if not p["fresh"]:
        _begin(key, src, "ahead", p["split"], p["end"], inline=False)
        out.append("ahead")
    return out


_WARM: dict = {}


def start_warm(*, every: float | None = None, source=None) -> bool:
    """Read the calendars now and every WARM_S after, in a daemon thread, so
    a turn after a restart or a quiet spell finds them read (the bot calls
    it at its start). The owner's own calendars only in an owner process;
    once per process. True when it started."""
    if source is None and (SOURCE is not None or not _owner()):
        return False
    with _CACHE_LOCK:
        if _WARM.get("thread") is not None and _WARM["thread"].is_alive():
            return False
        stop = threading.Event()

        def loop():
            while True:
                try:
                    refresh(source=source)
                except Exception as e:
                    log.warning("calendar_people: the warm-up read did not start (%s)", type(e).__name__)
                if stop.wait(every or WARM_S):
                    return
        t = threading.Thread(target=loop, daemon=True, name="calendar-people-warm")
        _WARM.update(thread=t, stop=stop)
    t.start()
    return True


def stop_warm() -> None:
    """Stop start_warm's thread (a test's)."""
    stop = _WARM.pop("stop", None)
    t = _WARM.pop("thread", None)
    if stop is not None:
        stop.set()
    if t is not None:
        t.join(5)


# ── who: a person's identifiers ──────────────────────────────────────

@dataclass(frozen=True)
class Who:
    ref: str
    person: str = ""
    addresses: frozenset = frozenset()
    names: tuple = ()
    role: str = ""
    shown: str = ""


def _name_words(name: str) -> frozenset:
    words = frozenset(re.findall(r"[a-z]{2,}", str(name or "").lower()))
    return words if len(words) >= 2 else frozenset()


def resolve(refs, *, roles: dict | None = None, shown: dict | None = None) -> list[Who]:
    """Each ref (a person id, an address, or a name) as a Who: a person
    id's every address and full name in the people store (merges
    followed), an address's person when the store holds it, else the
    address alone; a name gives only names, for possible matches. The
    store is read only in an owner process."""
    roles, shown = roles or {}, shown or {}
    out: list[Who] = []
    P, conn_cm = None, None
    try:
        P = _mod("people")
        if P.owner_process():
            conn_cm = P.reader()
    except Exception:
        P, conn_cm = None, None
    conn = None
    try:
        if conn_cm is not None:
            conn = conn_cm.__enter__()
        for ref in dict.fromkeys(str(r or "").strip() for r in refs or ()):
            if not ref:
                continue
            pid, addrs, names = "", set(), []
            if "@" in ref:
                addrs.add(ref.lower())
                if conn is not None:
                    pid = P.person_for("mail", ref, conn=conn) or ""
            elif _PID.fullmatch(ref):
                pid = ref
            else:
                names.append(ref)
            if pid and conn is not None:
                root = P._root(conn, pid) or pid
                pid = root
                addrs |= {i.split(":", 1)[1] for i in P.identifiers_of(root, conn=conn) if i.startswith("mail:")}
                names += P.names_of(root, conn=conn)
            names = tuple(n for n in dict.fromkeys(names) if _name_words(n))
            out.append(Who(ref=ref, person=pid, addresses=frozenset(addrs), names=names,
                           role=roles.get(ref, ""), shown=shown.get(ref) or (names[0] if names else "")))
    finally:
        if conn_cm is not None:
            conn_cm.__exit__(None, None, None)
    return out


def match(ev: dict, who: Who) -> str:
    """certain, possible or '' (module docstring, "Identity")."""
    others = set(ev.get("others") or ())
    if others & who.addresses:
        return "certain"
    if not others and who.names:
        title = frozenset(re.findall(r"[a-z]{2,}", str(ev.get("title") or "").lower()))
        if any(_name_words(n) <= title for n in who.names):
            return "possible"
    return ""


def _start(ev: dict) -> datetime | None:
    if ev.get("all_day"):
        try:
            return datetime.combine(date.fromisoformat(ev["start"][:10]), datetime.min.time(), _zone())
        except ValueError:
            return None
    return _utc(ev.get("start"))


def local(ev: dict) -> dict:
    """The event's start and end on the owner's clock (ISO with offset; a
    date alone for an all-day event)."""
    if ev.get("all_day"):
        return {"start_local": ev.get("start", ""), "end_local": ev.get("end", "")}
    z = _zone()
    s, e = _utc(ev.get("start")), _utc(ev.get("end"))
    return {"start_local": s.astimezone(z).isoformat() if s else "",
            "end_local": e.astimezone(z).isoformat() if e else ""}


def _meeting(ev: dict) -> bool:
    return not ev.get("cancelled") and not ev.get("hold")


def lookup(people: list[Who], w: Window, *, now: datetime, days: int, per_person: int = PER_PERSON) -> dict:
    """What the calendars hold with these people: per person the next
    meetings (up to `per_person`, certain ones first in time order, then
    possible ones) and the last one before now; the status (module
    docstring) over them all."""
    end = now + timedelta(days=days)
    out = []
    for who in people:
        ahead, last = [], None
        for ev in w.events:
            if not _meeting(ev):
                continue
            m = match(ev, who)
            if not m:
                continue
            st = _start(ev)
            if st is None:
                continue
            fin = _utc(ev.get("end")) if not ev.get("all_day") else st + timedelta(days=1)
            if (fin or st) > now and st <= end:
                ahead.append((st, m, ev))
            elif st <= now and m == "certain" and (last is None or st > last[0]):
                last = (st, ev)
        ahead.sort(key=lambda x: (x[0], x[2]["id"]))
        certain = [(s, m, e) for s, m, e in ahead if m == "certain"]
        possible = [(s, m, e) for s, m, e in ahead if m == "possible"]
        picked = (certain + possible)[:per_person]
        picked.sort(key=lambda x: (x[0], x[2]["id"]))
        out.append({"ref": who.ref, "person": who.person, "role": who.role, "shown": who.shown,
                    "next": [dict(e, match=m) for _s, m, e in picked],
                    "last": dict(last[1], match="certain") if last else None,
                    "status": "found" if certain else "possible" if possible else "none"})
    if not people:
        status = "no_people"
    elif any(p["status"] == "found" for p in out):
        status = "found"
    elif w.unread and not w.read:
        status = "unread"
    elif any(p["status"] == "possible" for p in out):
        status = "possible"
    else:
        status = "unread" if w.unread else "none"
    return {"status": status, "horizon_days": days, "read": list(w.read), "unread": list(w.unread),
            "why": w.why, "age_s": w.age_s, "people": out}


def _main_unread() -> str:
    """Why MAIN is not read, in the one plain sentence."""
    return str(_mod("accounts").AccountsUnreadable())


def events_with(refs, *, days: int | None = None, now: datetime | None = None, timeout: float | None = None,
                source=None) -> dict:
    """The lookup for the people `refs` name (person ids or addresses): the
    verb's answer, with each event's local times and who it is with, and
    never an address the caller did not give."""
    now = now or datetime.now(timezone.utc)
    days = horizon_days() if days is None else int(days)
    w = window(days=days, now=now, timeout=timeout, source=source)
    got = lookup(resolve(refs), w, now=now, days=days)

    def shown(ev):
        if not ev:
            return None
        return {"id": ev["id"], "calendar": ev["calendar"], "subject": ev["title"], "start": ev["start"],
                "end": ev["end"], **local(ev), "all_day": ev["all_day"], "match": ev["match"]}
    return {"status": got["status"], "days_ahead": days, "calendars_read": got["read"],
            "calendars_unread": got["unread"], **({"why": _main_unread()} if MAIN in got["unread"] else {}),
            "people": [{"person": p["ref"], "status": p["status"], "next": [shown(e) for e in p["next"]],
                        "last": shown(p["last"])} for p in got["people"]],
            "how_to_tie": "ledger.py add|update ... --before-event <event id> [--lead-days N]: the row's "
                          "date then follows the meeting."}


# ── a row tied to a meeting ──────────────────────────────────────────

def _owner_turn() -> bool:
    """Whether this run is a chat turn the owner started (item_context's
    proof from the bot's registry), in an owner process."""
    try:
        ic = _mod("item_context")
        run = os.environ.get("EA_RUN_ID", "").strip()
        return bool(run) and ic.run_turn(run) is not None
    except Exception:
        return False


def _offer_hold_ids(conversation_id: str) -> set[str]:
    if not conversation_id:
        return set()
    try:
        return set(_mod("offer_holds").hold_ids(conversation_id))
    except Exception:
        return set()


def check_tie(event_id: str, *, people=(), conversation_id: str = "", lead_days: int = LEAD_DAYS,
              owner_named: bool = False, now: datetime | None = None, days: int | None = None,
              source=None) -> dict:
    """Whether a row may be tied to `event_id`, and the tie: {"ok", "why",
    "tie"} or {"ok": False, "error"} in plain words. Owner process (the
    calendars and the people store)."""
    now = now or datetime.now(timezone.utc)
    days = horizon_days() if days is None else int(days)
    event_id = str(event_id or "").strip()
    try:
        lead = int(lead_days)
    except (TypeError, ValueError):
        return {"ok": False, "error": "--lead-days is a whole number of days"}
    if not event_id:
        return {"ok": False, "error": "name the meeting: --before-event <event id>"}
    if not 0 <= lead <= LEAD_MAX:
        return {"ok": False, "error": f"--lead-days is 0 to {LEAD_MAX}"}
    w = window(days=days, now=now, source=source)
    ev = w.by_id(event_id)
    if ev is None:
        if MAIN in w.unread:
            return {"ok": False, "error": f"{_main_unread()} Nothing is tied."}
        if w.unread:
            return {"ok": False, "error": f"the calendars could not be read now ({', '.join(w.unread)}): "
                                          "nothing is tied; try again later"}
        return {"ok": False, "error": f"no meeting with that id is on the calendars in the next {days} days: "
                                      "nothing is tied. Find it with graph_actions.py events-with, or ask him."}
    if ev["cancelled"]:
        return {"ok": False, "error": "that meeting is cancelled: nothing is tied"}
    st = _start(ev)
    if st is None or st <= now:
        return {"ok": False, "error": "that meeting is over: nothing is tied"}
    who = resolve(people)
    certain = any(match(ev, x) == "certain" for x in who)
    possible = any(match(ev, x) == "possible" for x in who)
    if certain:
        why = "with_people"
    elif event_id in _offer_hold_ids(conversation_id):
        why = "offer_hold"
    elif owner_named and _owner_turn():
        why = "owner_named"
    else:
        msg = ("only its title names them and it lists no one" if possible else
               "none of the item's people is on it")
        return {"ok": False, "error": f"that meeting is not one with the item's people ({msg}): nothing is "
                                      "tied. Ask him which meeting he means; tie it in a turn he started with "
                                      "--owner-named."}
    tie = {"id": ev["id"], "calendar": ev["calendar"], "start": ev["start"], "all_day": ev["all_day"],
           "lead_days": lead, "why": why, "checked_at": _iso(now)}
    return {"ok": True, "why": why, "tie": tie, **local(ev)}


def checked_tie(event_id: str, *, people=(), conversation_id: str = "", lead_days: int = LEAD_DAYS,
                owner_named: bool = False) -> dict:
    """check_tie in any process: in place in an owner process (or with a
    test's SOURCE), else through the mediated verb `graph_actions.py
    check-tie`, which runs it owner-side."""
    P = _mod("people")
    if SOURCE is not None or P.owner_process():
        return check_tie(event_id, people=people, conversation_id=conversation_id, lead_days=lead_days,
                         owner_named=owner_named)
    import subprocess
    cmd = [sys.executable, str(Path(__file__).resolve().parent / "graph_actions.py"), "check-tie",
           "--event-id", str(event_id), "--lead-days", str(lead_days)]
    for p in people or ():
        if p:
            cmd += ["--person", str(p)]
    if conversation_id:
        cmd += ["--conversation-id", conversation_id]
    if owner_named:
        cmd.append("--owner-named")
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        out = p.stdout or ""
        i = out.find("{")
        got = json.loads(out[i:]) if i >= 0 else {}
    except Exception as e:
        return {"ok": False, "error": f"the calendars could not be asked: {type(e).__name__}"}
    if not isinstance(got, dict) or "ok" not in got:
        return {"ok": False, "error": "the calendars gave no answer: nothing is tied"}
    return got


# ── tied rows follow their meetings ──────────────────────────────────

def _tied_rows(db_path: Path | None = None) -> list[dict]:
    led = _mod("ledger")
    conn = led.guarded_connect(db_path or led.DB_PATH)
    try:
        conn.row_factory = __import__("sqlite3").Row
        rows = conn.execute(f"SELECT id, status, deadline, metadata FROM ledger WHERE metadata LIKE "
                            f"'%\"{led.TIE_KEY}\"%' AND status IN ({','.join('?' * len(led.OPEN_STATUSES))})",
                            tuple(led.OPEN_STATUSES)).fetchall()
    finally:
        conn.close()
    out = []
    for r in rows:
        try:
            meta = json.loads(r["metadata"] or "{}")
        except ValueError:
            continue
        tie = meta.get(led.TIE_KEY) if isinstance(meta, dict) else None
        if isinstance(tie, dict) and tie.get("id") and not tie.get("gone"):
            out.append({"id": r["id"], "deadline": r["deadline"] or "", "tie": tie})
    return out


def follow(*, apply: bool = False, now: datetime | None = None, source=None,
           db_path: Path | None = None) -> dict:
    """Each open row tied to a meeting, against the calendars: the meeting
    moved (its date follows: one event), is gone (the row needs him), or
    stands. A calendar not read leaves its rows as they are. With `apply`
    the changes are written (ledger.patch's named argument)."""
    led = _mod("ledger")
    now = now or datetime.now(timezone.utc)
    rows = _tied_rows(db_path)
    report = {"tied": len(rows), "moved": [], "gone": [], "unread": [], "applied": bool(apply)}
    if not rows:
        return report
    src = source if source is not None else _source()
    far = max([now + timedelta(days=horizon_days())]
              + [(_utc(r["tie"].get("start")) or now) + timedelta(days=30) for r in rows])
    w = window(days=max(1, (far - now).days + 1), now=now, source=source)
    for r in rows:
        tie = r["tie"]
        cal = str(tie.get("calendar") or OUTLOOK)
        if cal in w.unread or (w.unread and not w.read) or (MAIN in w.unread and cal in (OUTLOOK, MAC)):
            report["unread"].append(r["id"])
            continue
        ev = w.by_id(tie["id"])
        if ev is None or ev.get("calendar") != cal:
            try:
                ev = src.get(cal, tie["id"])
            except Exception:
                report["unread"].append(r["id"])
                continue
        if ev is None or ev.get("cancelled"):
            new = dict(tie, gone=_iso(now))
            report["gone"].append(r["id"])
            what = GONE
        elif ev["start"] != tie.get("start") or bool(ev["all_day"]) != bool(tie.get("all_day")):
            new = dict(tie, start=ev["start"], all_day=ev["all_day"])
            report["moved"].append(r["id"])
            what = MOVED
        else:
            continue
        if apply:
            line = what[0].upper() + what[1:] + "."
            led.patch(r["id"], {"last_action": f"{line} Ask the owner what to do with it."} if what == GONE
                      else None, before_event=new, actor=FOLLOW_ACTOR, verb="follow", what=what, note=line,
                      touch=False, db_path=db_path)
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Meetings with people: tied rows follow their meetings.",
                                 allow_abbrev=False)
    sub = ap.add_subparsers(dest="verb", required=True)
    p = sub.add_parser("follow", help="tied rows follow their meetings (owner)", allow_abbrev=False)
    p.add_argument("--apply", action="store_true", help="write the changes (a dry run without it)")
    p.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if not _mod("people").owner_process():
        print("calendar_people.py reads the owner's calendars: run it as the owner.", file=sys.stderr)
        return 2
    rep = follow(apply=a.apply)
    print(json.dumps(rep, indent=2) if a.json else
          f"{rep['tied']} tied, {len(rep['moved'])} moved, {len(rep['gone'])} gone, "
          f"{len(rep['unread'])} not read{'' if a.apply else ' (dry run)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
