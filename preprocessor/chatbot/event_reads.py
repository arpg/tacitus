"""Owner-side event reads: the bot's own read of an event a Reschedule or
Delete card shows, as the owner, and the check at the click that the
event still reads the same.

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import json
import logging
import re
from datetime import datetime
from preprocessor.chatbot.claude_run import _plain_mail_id
from preprocessor.chatbot.event_cards import (
    _post_event_delete_confirmation, _post_event_update_confirmation,
)

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py when it imports this module (chatbot.bind):
# the bot's own objects, made once at its start and never replaced.
BOUND = ("SCRIPT_DIR",)
SCRIPT_DIR = None


# ── Owner-side event reads ─────────────────────────────────────────────
# A Reschedule or Delete card shows the event as the bot's own read has
# it, and the click acts only on an event that still reads the same. The
# read runs as the owner (graph_actions.py get-event, or
# google_calendar_client.py get-event, which ea-bot cannot call), and the
# fingerprint covers every field the card shows or the change reaches.


def _event_time_text(value, tz_name: str = "") -> str:
    """An event time in the user's zone, `Tue Oct 20 2026, 9:00 AM MDT`.
    A time with no offset is in `tz_name` (Graph answers in UTC), or in the
    user's zone when there is none, as a staged time is. A date alone is an
    all-day date. Anything else comes back as written."""
    s = str(value or "").strip()
    if not s:
        return ""
    m = re.match(r"^(\d{4}-\d{2}-\d{2})(?:([T ]\d{2}:\d{2}(?::\d{2})?)(\.\d+)?(.*))?$", s)
    if not m:
        return s
    try:
        if not m.group(2):
            return datetime.fromisoformat(m.group(1)).strftime("%a %b %-d %Y (all day)")
        offset = (m.group(4) or "").strip()
        dt = datetime.fromisoformat(m.group(1) + "T" + m.group(2).strip().lstrip("T")
                                    + ("+00:00" if offset.upper() == "Z" else offset))
        from zoneinfo import ZoneInfo
        from preprocessor import user_tz as _user_tz
        user = _user_tz.zone()
        if dt.tzinfo is None:
            try:
                zone = ZoneInfo(tz_name) if tz_name else user
            except Exception:
                return dt.strftime("%a %b %-d %Y, %-I:%M %p") + f" ({tz_name})"
            dt = dt.replace(tzinfo=zone)
        return dt.astimezone(user).strftime("%a %b %-d %Y, %-I:%M %p %Z")
    except (ValueError, OverflowError):
        return s


def _event_time_local(value) -> str:
    """A staged event time as the payload keeps it: a time with an offset
    (or Z) converted to the user's zone and written with no offset, since
    the gated verbs send it with the user's zone beside it; the card shows
    that same local time. A time with no offset, a date, or anything else
    stays as written."""
    s = str(value or "").strip()
    if not re.match(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", s):
        return s
    try:
        dt = datetime.fromisoformat(s[:-1] + "+00:00" if s[-1:] in ("Z", "z") else s)
    except ValueError:
        return s
    if dt.tzinfo is None:
        return s
    from preprocessor import user_tz as _user_tz
    return dt.astimezone(_user_tz.zone()).replace(tzinfo=None).isoformat()


def _event_span_text(start, end, tz_start: str = "", tz_end: str = "") -> str:
    """`<start> to <end>` as _event_time_text writes them; a side that is
    not given reads `unchanged`."""
    a = _event_time_text(start, tz_start) or "start unchanged"
    b = _event_time_text(end, tz_end) or "end unchanged"
    return f"{a} to {b}"


def _normalize_outlook_event(raw: dict) -> dict:
    """The card's view of a Graph event resource."""
    org = (raw.get("organizer") or {}).get("emailAddress") or {}
    people = []
    for a in raw.get("attendees") or []:
        ea = a.get("emailAddress") or {}
        people.append({"name": str(ea.get("name") or ""), "address": str(ea.get("address") or ""),
                       "type": str(a.get("type") or "required")})
    start, end = raw.get("start") or {}, raw.get("end") or {}
    body = (raw.get("body") or {}).get("content") or ""
    kind = str(raw.get("type") or "")
    return {
        "subject": str(raw.get("subject") or ""),
        "start_raw": str(start.get("dateTime") or ""), "tz_start": str(start.get("timeZone") or ""),
        "end_raw": str(end.get("dateTime") or ""), "tz_end": str(end.get("timeZone") or ""),
        "all_day": bool(raw.get("isAllDay")),
        "organizer_name": str(org.get("name") or ""),
        "organizer_address": str(org.get("address") or ""),
        "is_organizer": bool(raw.get("isOrganizer")),
        "attendees": people,
        "location": str((raw.get("location") or {}).get("displayName") or ""),
        "series": ("series" if kind == "seriesMaster"
                   else "occurrence" if kind in ("occurrence", "exception") else ""),
        "series_id": str(raw.get("seriesMasterId") or ""),
        "recurrence": raw.get("recurrence") or None,
        "cancelled": bool(raw.get("isCancelled")),
        "body": str(body),
    }


def _normalize_google_event(raw: dict) -> dict:
    """The card's view of a Google Calendar event resource."""
    org = raw.get("organizer") or {}
    people = []
    for a in raw.get("attendees") or []:
        kind = "resource" if a.get("resource") else "optional" if a.get("optional") else "required"
        person = {"name": str(a.get("displayName") or ""),
                  "address": str(a.get("email") or ""), "type": kind}
        if a.get("self") or a.get("organizer"):
            person["kept"] = True  # no guest: a change never removes it (event_guests.is_kept)
        people.append(person)
    start, end = raw.get("start") or {}, raw.get("end") or {}
    return {
        "subject": str(raw.get("summary") or ""),
        "start_raw": str(start.get("dateTime") or start.get("date") or ""),
        "tz_start": str(start.get("timeZone") or ""),
        "end_raw": str(end.get("dateTime") or end.get("date") or ""),
        "tz_end": str(end.get("timeZone") or ""),
        "all_day": bool(start.get("date") and not start.get("dateTime")),
        "organizer_name": str(org.get("displayName") or ""),
        "organizer_address": str(org.get("email") or ""),
        "is_organizer": bool(org.get("self")),
        "attendees": people,
        "location": str(raw.get("location") or ""),
        "series": ("series" if raw.get("recurrence")
                   else "occurrence" if raw.get("recurringEventId") else ""),
        "series_id": str(raw.get("recurringEventId") or ""),
        "recurrence": raw.get("recurrence") or None,
        "cancelled": str(raw.get("status") or "") == "cancelled",
        "body": str(raw.get("description") or ""),
    }


def _event_read_fingerprint(ev: dict) -> str:
    """SHA-256 over a canonical form of a normalized read: the title, both
    times with their zones, the organizer, whether the owner organizes it,
    every attendee (address, type, name), the location, the series, the
    cancelled state and a hash of the event text. An attendee's response
    is left out, so an accept does not void a card."""
    import hashlib
    canon = {k: ev.get(k) for k in ("subject", "start_raw", "tz_start", "end_raw", "tz_end",
                                     "all_day", "organizer_name", "organizer_address",
                                     "is_organizer", "location", "series", "series_id",
                                     "recurrence", "cancelled")}
    canon["attendees"] = sorted([str(p.get("address") or "").lower(), str(p.get("type") or ""),
                                 str(p.get("name") or "")] for p in ev.get("attendees") or [])
    canon["body_sha256"] = hashlib.sha256(str(ev.get("body") or "").encode()).hexdigest()
    blob = json.dumps(canon, sort_keys=True, ensure_ascii=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


def _read_calendar_event(event_id: str, google: str = "") -> dict:
    """The bot's own read of one event, normalized, with `when`
    (_event_span_text), `organizer` (`Name (address)`) and `fingerprint`;
    {"error": ...} when it cannot be read. `google` is the Google account
    the event is on, "" for Outlook. The event id goes to the read as the
    staged file gave it; the read and the later write name the same id. The
    staged file is resident state, so an id that is not a plain mail id
    (mail_mediation.is_plain_id: no slash, no space, no escape) is refused
    and nothing is read."""
    import subprocess as sp
    raw = event_id if isinstance(event_id, str) else str(event_id or "")
    if not raw.strip():
        return {"error": "the staged file names no event_id"}
    if not _plain_mail_id(raw):
        return {"error": "the staged event_id is not a plain event id"}
    event_id = raw
    if google:
        cmd = ["python3", str(SCRIPT_DIR / "preprocessor" / "google_calendar_client.py"),
               "get-event", "--email", google, "--event-id", event_id]
    else:
        cmd = ["python3", str(SCRIPT_DIR / "preprocessor" / "graph_actions.py"),
               "get-event", "--event-id", event_id]
    try:
        result = sp.run(cmd, capture_output=True, text=True, timeout=30, cwd=str(SCRIPT_DIR))
        raw = json.loads(result.stdout or "{}")
    except Exception as e:
        return {"error": f"the read failed: {type(e).__name__}"}
    if not isinstance(raw, dict):
        return {"error": "the read returned no event"}
    if raw.get("error"):
        return {"error": str(raw["error"])[:300]}
    if not raw.get("id"):
        return {"error": "the read returned no event"}
    if google and raw.get("attendeesOmitted"):
        # A card made from it would hide people who get the mail.
        return {"error": "Google did not give its full guest list"}
    ev = _normalize_google_event(raw) if google else _normalize_outlook_event(raw)
    ev["when"] = _event_span_text(ev["start_raw"], ev["end_raw"], ev["tz_start"], ev["tz_end"])
    name, addr = ev["organizer_name"], ev["organizer_address"]
    ev["organizer"] = (f"{name} ({addr})" if name and addr and name.lower() != addr.lower()
                       else addr or name)
    ev["fingerprint"] = _event_read_fingerprint(ev)
    ev["version"] = str(raw.get("etag") or "") if google else ""
    return ev


def _event_unchanged_since_card(event_data: dict, google: str) -> tuple:
    """(ok, reason) for a Reschedule or Delete click: ok when the event
    reads the same as when its card was posted (the payload's
    `event_fingerprint`). A payload with no fingerprint is never ok. An ok
    leaves the version it read in `event_version`, so a Google write can
    hold to it."""
    want = str(event_data.get("event_fingerprint") or "")
    if not want:
        return False, "this card does not carry the event it was made from"
    current = _read_calendar_event(event_data.get("event_id", ""), google)
    if current.get("error"):
        return False, f"I could not read the event again ({current['error'][:200]})"
    if current["fingerprint"] != want:
        return False, "the event is not the same as when this card was posted"
    event_data["event_version"] = current.get("version", "")
    return True, ""


def _recard_event_change(kind: str, channel: str, thread_ts: str, event_data: dict) -> None:
    """Post a fresh card for the staged change a refused click carried,
    made from a new read of the event."""
    try:
        if kind == "update":
            _post_event_update_confirmation(
                channel, thread_ts, event_id=event_data.get("event_id", ""),
                subject=event_data.get("subject", ""),
                new_start=event_data.get("start", ""), new_end=event_data.get("end", ""),
                attendees=event_data.get("attendees", ""),
                location=event_data.get("location", ""),
                original_start=event_data.get("original_start", ""),
                optional_attendees=event_data.get("optional_attendees", ""),
                calendar=event_data.get("calendar", ""))
        else:
            _post_event_delete_confirmation(
                channel, thread_ts, event_id=event_data.get("event_id", ""),
                subject=event_data.get("subject", ""),
                start=event_data.get("start", ""), end=event_data.get("end", ""),
                calendar=event_data.get("calendar", ""))
    except Exception as e:
        log.warning(f"could not post a new {kind} card: {e}")

# ── End owner-side event reads ─────────────────────────────────────────
