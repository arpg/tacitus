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
calendar client), so a resident process gets them through the mediated
verbs `graph_actions.py events-with` and `check-tie`. One read of the
calendars serves every lookup for CACHE_S (every item of a pack).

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
import os
import re
import sys
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

HORIZON_DAYS = 90       # the setting calendar.days_ahead
PAST_DAYS = 90          # how far back the last meeting is looked for
PER_PERSON = 3          # the next meetings a lookup gives per person
CACHE_S = 300           # one read of the calendars serves every lookup this long
READ_TIMEOUT_S = 8.0    # a prompt waits this long for a read, then says it could not read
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
EA_HOLD_CATEGORY = "ea hold"
_PID = re.compile(r"p_[0-9a-f]{16}")
OUTLOOK_SELECT = ("id,subject,start,end,attendees,organizer,isAllDay,isCancelled,isOrganizer,"
                  "categories,showAs,type")
# Who the follow pass writes as, and the words its events carry.
FOLLOW_ACTOR = "code:calendar"
MOVED = "the meeting it is tied to moved"
GONE = "the meeting it was tied to is gone"

# The calendars this process reads: None reads the owner's own, live; a
# test puts an object with read(start, end) and get(calendar, event_id).
SOURCE = None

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


def _ea_dir() -> Path:
    return Path(os.environ.get("EA_DIR", Path.home() / ".ea"))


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


def owner_addresses() -> set[str]:
    """The owner's own addresses (user-profile.json): never someone he meets."""
    out = set()
    try:
        prof = json.loads((_ea_dir() / "config" / "user-profile.json").read_text())
    except (OSError, ValueError):
        return out
    for k in ("email", "secondary_email", "gmail", "personal_email"):
        v = prof.get(k)
        if isinstance(v, str) and "@" in v:
            out.add(v.strip().lower())
    for v in prof.get("aliases") or []:
        if isinstance(v, str) and "@" in v:
            out.add(v.strip().lower())
    return out


# ── the events, as one shape ─────────────────────────────────────────

def event(*, id: str, calendar: str, start, end, title: str = "", all_day: bool = False,
          others=(), cancelled: bool = False, hold: bool = False) -> dict:
    """One event in the shape every reader here uses: times in UTC
    (`start`/`end`, a date alone for an all-day event), `others` the
    addresses on it besides the owner (attendees and organizer, rooms left
    out), lowercased."""
    def stamp(v):
        if all_day:
            return str(v or "")[:10]
        d = _utc(v)
        return _iso(d) if d else ""
    return {"id": str(id or ""), "calendar": str(calendar or ""), "start": stamp(start), "end": stamp(end),
            "all_day": bool(all_day), "title": " ".join(str(title or "").split())[:TITLE_CHARS],
            "others": sorted({str(a).strip().lower() for a in others or () if a and "@" in str(a)}),
            "cancelled": bool(cancelled), "hold": bool(hold)}


def from_graph(e: dict, me: set[str]) -> dict:
    """A Graph calendarView event in the shape above."""
    def addr(x):
        return str(((x or {}).get("emailAddress") or {}).get("address") or "").strip().lower()
    others = {addr(a) for a in e.get("attendees") or [] if str(a.get("type") or "").lower() != "resource"}
    if e.get("isOrganizer") is not True:
        others.add(addr(e.get("organizer")))
    others = {a for a in others if a and a not in me}
    cats = {str(c).strip().lower() for c in e.get("categories") or []}
    all_day = bool(e.get("isAllDay"))
    return event(id=e.get("id", ""), calendar=OUTLOOK, start=(e.get("start") or {}).get("dateTime"),
                 end=(e.get("end") or {}).get("dateTime"), title=e.get("subject") or "", all_day=all_day,
                 others=others, cancelled=bool(e.get("isCancelled")), hold=EA_HOLD_CATEGORY in cats)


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
    return event(id=item.get("id", ""), calendar=account, start=s.get("dateTime") or s.get("date"),
                 end=t.get("dateTime") or t.get("date"), title=item.get("summary") or "", all_day=all_day,
                 others=others, cancelled=item.get("status") == "cancelled")


class LiveCalendars:
    """The owner's own calendars: Outlook, and each Google account's own
    calendar (scheduling-preferences.json). Owner process only."""

    def accounts(self) -> list[str]:
        try:
            return [a["email"] for a in _mod("google_calendar_client")._get_google_accounts() if a.get("email")]
        except Exception:
            return []

    def read(self, start: datetime, end: datetime) -> tuple[list[dict], list[str], list[str]]:
        """(events, calendars read, calendars that could not be read)."""
        me = owner_addresses()
        events, read, unread = [], [], []
        try:
            graph = _mod("graph_client")
            params = {"startDateTime": start.isoformat(), "endDateTime": end.isoformat(),
                      "$select": OUTLOOK_SELECT, "$orderby": "start/dateTime", "$top": 200}
            events += [from_graph(e, me) for e in graph.graph_get_all("/me/calendarView", params)]
            read.append(OUTLOOK)
        except Exception as e:
            print(f"calendar_people: Outlook not read: {type(e).__name__}", file=sys.stderr)
            unread.append(OUTLOOK)
        gcal = None
        for acct in self.accounts():
            try:
                gcal = gcal or _mod("google_calendar_client")
                svc = gcal._build_service(acct)
                if not svc:
                    raise RuntimeError("no sign-in")
                token = None
                while True:
                    got = svc.events().list(calendarId="primary", timeMin=start.isoformat(),
                                            timeMax=end.isoformat(), singleEvents=True, orderBy="startTime",
                                            maxResults=500, pageToken=token).execute()
                    events += [from_google(i, acct, me) for i in got.get("items", [])
                               if "[auto]" not in str(i.get("summary") or "")]
                    token = got.get("nextPageToken")
                    if not token:
                        break
                read.append(acct)
            except Exception as e:
                print(f"calendar_people: a Google calendar not read: {type(e).__name__}", file=sys.stderr)
                unread.append(acct)
        return events, read, unread

    def get(self, calendar: str, event_id: str) -> dict | None:
        """One event by id; None when the calendar says it is gone (404,
        410); raises when the read fails otherwise."""
        me = owner_addresses()
        if calendar == OUTLOOK:
            graph = _mod("graph_client")
            try:
                return from_graph(graph.graph_get(f"/me/events/{graph._id(event_id)}",
                                                  {"$select": OUTLOOK_SELECT}), me)
            except Exception as e:
                if getattr(getattr(e, "response", None), "status_code", None) in (404, 410):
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


# ── one read for every lookup ────────────────────────────────────────

@dataclass
class Window:
    start: datetime
    end: datetime
    events: list
    read: list
    unread: list
    at: float = 0.0

    def by_id(self, event_id: str) -> dict | None:
        return next((e for e in self.events if e["id"] == event_id), None)


_CACHE: dict = {}
_CACHE_LOCK = threading.Lock()


def clear_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def _covers(w: Window, start: datetime, end: datetime) -> bool:
    return w.start <= start + timedelta(hours=1) and w.end >= end - timedelta(hours=1)


def window(*, days: int | None = None, now: datetime | None = None, timeout: float | None = None,
           source=None) -> Window:
    """Every event from PAST_DAYS back to `days` ahead (the setting by
    default), read once per CACHE_S for every caller. With `timeout`, a
    read that takes longer gives a window with every calendar unread (the
    read goes on and fills the cache for the next caller)."""
    src = source if source is not None else _source()
    now = now or datetime.now(timezone.utc)
    days = horizon_days() if days is None else int(days)
    start, end = now - timedelta(days=PAST_DAYS), now + timedelta(days=days)
    key = id(src) if source is not None or SOURCE is not None else "live"
    mono = time.monotonic()
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
    if hit is not None and mono - hit.at < CACHE_S and _covers(hit, start, end):
        return hit

    def read() -> Window:
        evs, ok, bad = src.read(start, end)
        w = Window(start, end, list(evs), list(ok), list(bad), time.monotonic())
        if not bad:
            with _CACHE_LOCK:
                _CACHE[key] = w
        return w
    if timeout is None:
        return read()
    box: dict = {}

    def run():
        try:
            box["w"] = read()
        except Exception as e:
            box["e"] = e
    t = threading.Thread(target=run, daemon=True, name="calendar-people-read")
    t.start()
    t.join(timeout)
    if "w" in box:
        return box["w"]
    return Window(start, end, [], [], ["every calendar (no answer in time)"], 0.0)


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
            "people": out}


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
            "calendars_unread": got["unread"],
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
        if cal in w.unread or (w.unread and not w.read):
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
