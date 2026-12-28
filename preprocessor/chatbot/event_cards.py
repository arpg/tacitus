"""The Create, Reschedule and Delete cards of a staged calendar event: the
online meeting's link and the recurrence, the button payloads kept
owner-side, the guestless events created with no card, the Google
calendar a staged event names, and what a Create card checks on the
user's calendars and the invitees'.

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import json
import logging
import threading
import time
import uuid
from datetime import datetime
from preprocessor import atomic_io as _atomic, chat as _chat
from preprocessor.chatbot.cards import _event_card, _event_delete_card, _event_update_card
from preprocessor.chatbot.private_state import _private_state
from preprocessor.chatbot.send_cards import _deliver_confirmation
from preprocessor.chatbot.send import _csv, _execute_event_create
from preprocessor.chatbot.sched_preflight import _attendee_check_lines

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py once it has made the last of them, before any
# code of this module runs (chatbot.bind): the bot's own objects, never
# replaced after that.
BOUND = (
    "EA_DIR", "FRONTEND", "_EMAIL_IN_TEXT", "_USER_FIRST_NAME", "_event_span_text",
    "_event_time_local", "_event_time_text", "_read_calendar_event", "_resident_text",
    "_untrusted_field", "handle_message_async",
)
EA_DIR = None
FRONTEND = None
_EMAIL_IN_TEXT = None
_USER_FIRST_NAME = None
_event_span_text = None
_event_time_local = None
_event_time_text = None
_read_calendar_event = None
_resident_text = None
_untrusted_field = None
handle_message_async = None


# Location strings that mean "put the Zoom link here", not a physical place.
# graph_client.create_event replaces the same words with the link, so the
# location a Create card shows is the one the event gets.
_ONLINE_PLACEHOLDERS = {"", "zoom", "online", "virtual", "video", "tbd",
                        "teams", "meet", "webex", "zoom meeting", "teams meeting",
                        "online meeting", "video call"}

# What a staged event may write in `calendar` for the user's Outlook
# calendar, which is also the default when the key is absent.
_OUTLOOK_CALENDAR_NAMES = {"", "outlook", "work", "office365", "o365", "microsoft"}


def _zoom_link() -> str:
    """The user's own video-meeting link: institution.video() (the
    profile's legacy zoom_link is its fallback), or ''."""
    try:
        from preprocessor import institution as _institution
        return _institution.video_link()
    except Exception:
        return ""


def _infer_online(ev: dict) -> bool:
    """Whether a calendar invite should attach the user's Zoom link.

    An explicit `online` value (True/False) always wins, so the resident can
    still mark a meeting in-person. Otherwise: a location that names a video
    platform (e.g. the literal "Zoom") is online; a physical room is in-person;
    with no location, default to True when there is an attendee outside the
    institution's domains. Such meetings run on the user's video platform, so
    the link must be attached (create-event --online) instead of relying on
    the resident. On a Google calendar only `online: true` attaches it: a
    guest at a family dinner is outside the institution too.
    """
    explicit = ev.get("online")
    if str(ev.get("calendar") or "").strip().lower() not in _OUTLOOK_CALENDAR_NAMES:
        return explicit is True
    if isinstance(explicit, bool):
        return explicit
    location = (ev.get("location") or "").strip().lower()
    if location:
        if location in _ONLINE_PLACEHOLDERS or any(
                k in location for k in ("zoom", "virtual", "http", "webex", "meet.google")):
            return True
        return False  # a real physical location -> in-person
    def text(v):
        return ",".join(str(x) for x in v) if isinstance(v, (list, tuple)) else str(v or "")
    attendees = ",".join(x for x in (text(ev.get("attendees")), text(ev.get("optional_attendees"))) if x)
    addrs = [a.strip().lower() for a in attendees.split(",") if a.strip()]
    from preprocessor import institution as _institution
    return any(a and not _institution.is_internal(a) for a in addrs)


def _resolve_online_location(location: str, online: bool) -> str:
    """For an online meeting, turn an empty/placeholder location ("Zoom",
    "Online", ...) into the actual Zoom URL so the confirmation preview and the
    created event show the real join link, not the word "Zoom"."""
    if not online:
        return location
    if (location or "").strip().lower() in _ONLINE_PLACEHOLDERS:
        return _zoom_link() or location
    return location


# Recurrence flags a pending-event entry may carry through to create-event.
# Absent from an entry, the event is a single occurrence exactly as before.
REPEAT_KEYS = ("repeat", "repeat_days", "repeat_interval",
               "repeat_until", "repeat_count")


def _repeat_fields(ev: dict) -> dict:
    """The recurrence values present in a pending-event dict (empty if none)."""
    return {k: ev[k] for k in REPEAT_KEYS if ev.get(k)}


def _is_hold(ev: dict) -> bool:
    """A pending event staged as an EA hold: `"hold": true` and no
    attendees. A hold with attendees is a real invite and is created as
    one, so the flag is dropped rather than making an invite tentative."""
    if not ev.get("hold"):
        return False

    def text(v):
        return ",".join(str(x) for x in v) if isinstance(v, (list, tuple)) else str(v or "")
    return not (text(ev.get("attendees")).strip() or text(ev.get("optional_attendees")).strip())


def _repeat_summary(repeat: dict) -> str:
    """One line for the confirmation block: 'weekly on TU,TH until 2026-12-03'."""
    parts = [str(repeat.get("repeat", ""))]
    interval = repeat.get("repeat_interval")
    if interval and str(interval) != "1":
        parts.append(f"every {interval}")
    if repeat.get("repeat_days"):
        parts.append(f"on {repeat['repeat_days']}")
    if repeat.get("repeat_until"):
        parts.append(f"until {repeat['repeat_until']}")
    elif repeat.get("repeat_count"):
        parts.append(f"x{repeat['repeat_count']}")
    return " ".join(p for p in parts if p)


# ── Staged button payloads ─────────────────────────────
# A Slack button `value` is capped at 2000 characters and the whole
# chat_postMessage is REJECTED above it, which an event `body` (the agenda,
# per CLAUDE.md's pending-event.json schema) easily exceeds. So the payload
# lives server-side and the button carries only its key: one JSON file,
# atomic replace, entries dropped when consumed and swept when stale.
_BUTTON_PAYLOADS = _private_state("button-payloads.json")
_button_payload_lock = threading.Lock()
# Comfortably past MAX_CONFIRM_AGE_HOURS: a button older than that refuses
# the click anyway, so nothing needs its payload after this.
_BUTTON_PAYLOAD_RETENTION_S = 7 * 24 * 3600
_SLACK_BUTTON_VALUE_MAX = 2000


# An Outlook event with no attendees mails no one, so it is created when the
# EA stages it, with no Create card, and the thread gets one line naming what
# was created. A Google calendar event still takes the card (a family
# calendar shows it to others), and so does one past the hourly cap, which
# bounds what a run that went wrong can put on the calendar. The same
# subject and times staged again within a week are not created twice.
_GUESTLESS_PER_HOUR = 30
_GUESTLESS_KEEP_S = 7 * 24 * 3600
_guestless_lock = threading.Lock()
_guestless_created: dict = {}   # thread -> events created since the last announce


def _is_guestless(ev: dict) -> bool:
    def text(v):
        return ",".join(str(x) for x in v) if isinstance(v, (list, tuple)) else str(v or "")
    return not (ev.get("calendar") or text(ev.get("attendees")).strip()
                or text(ev.get("optional_attendees")).strip())


def _guestless_claim(key: str) -> str:
    """'new' when the event may be created now (and records it), 'dup' when
    the same event was created this week, 'cap' past the hourly cap."""
    path = _private_state("guestless-events.json")
    now = time.time()
    with _guestless_lock:
        try:
            seen = json.loads(path.read_text())
            seen = seen if isinstance(seen, dict) else {}
        except Exception:
            seen = {}
        seen = {k: float(t) for k, t in seen.items()
                if isinstance(t, (int, float)) and now - t < _GUESTLESS_KEEP_S}
        if key in seen:
            return "dup"
        if sum(1 for t in seen.values() if now - t < 3600) >= _GUESTLESS_PER_HOUR:
            return "cap"
        seen[key] = now
        _atomic.write_json(path, seen, mode=0o600)
        return "new"


def _guestless_release(key: str) -> None:
    """Forget a claim whose create failed, so a restage can try again."""
    path = _private_state("guestless-events.json")
    with _guestless_lock:
        try:
            seen = json.loads(path.read_text())
            if isinstance(seen, dict) and seen.pop(key, None) is not None:
                _atomic.write_json(path, seen, mode=0o600)
        except Exception:
            pass


def _guestless_enabled() -> bool:
    """ea-config.json "guestless_events": {"enabled": false} turns this off,
    and so does the owner's copy of the switch (policy_switches.py); then
    every staged event gets its Create card."""
    from preprocessor import ea_config as _ea_config
    return _ea_config.guestless_events_enabled()


def _create_guestless_event(channel: str, thread_ts: str | None, ev: dict) -> bool:
    """Create a staged guestless Outlook event at once. False sends it to a
    Create card: it has guests, is on a Google calendar, is past the cap, the
    create failed, the install turned the option off, or the main calendar
    is only read (the card step says so). A create with no clear answer gets
    no card: the event may be there."""
    if not _guestless_enabled() or not _is_guestless(ev) or _calendar_write_refusal():
        return False
    start, end = _event_time_local(ev.get("start", "")), _event_time_local(ev.get("end", ""))
    subject = str(ev.get("subject", ""))
    key = f"{subject}|{start}|{end}"
    state = _guestless_claim(key)
    if state == "dup":
        log.info(f"guestless event already created this week, skipped: {subject}")
        return True
    if state == "cap":
        log.warning(f"guestless cap ({_GUESTLESS_PER_HOUR}/h) reached; '{subject}' gets a card")
        return False
    online = _infer_online(ev)
    event_data = {"subject": subject, "start": start, "end": end, "attendees": "",
                  "location": _resolve_online_location(ev.get("location", ""), online),
                  "body": ev.get("body", ""), "online": online, "hold": _is_hold(ev),
                  **_repeat_fields(ev)}
    made = _execute_event_create(channel, thread_ts, None, event_data, announce=False)
    if made:
        with _guestless_lock:
            _guestless_created.setdefault(str(thread_ts or channel), []).append(
                (subject, _event_time_text(start)))
        return True
    _guestless_release(key)
    # None: the event may be there, and the conversation says to look.
    return made is None


def _announce_guestless(channel: str, thread_ts: str | None) -> None:
    """One post in the thread for the guestless events just created."""
    with _guestless_lock:
        made = _guestless_created.pop(str(thread_ts or channel), [])
    if not made:
        return
    lines = "\n".join(f"- {when}: {subject}" for subject, when in made)
    noun = "1 event" if len(made) == 1 else f"{len(made)} events"
    FRONTEND.post(channel=channel, thread_ts=thread_ts,
                  text=f":white_check_mark: Added to your calendar with no button, "
                       f"since no one is invited ({noun}):\n{lines}")


def _load_button_payloads() -> dict:
    try:
        data = json.loads(_BUTTON_PAYLOADS.read_text())
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_button_payloads(data: dict) -> None:
    cutoff = time.time() - _BUTTON_PAYLOAD_RETENTION_S
    data = {k: v for k, v in data.items()
            if float((v or {}).get("created_at") or 0) >= cutoff}
    _atomic.write_json(_BUTTON_PAYLOADS, data, mode=0o600)


def _stash_button_payload(payload: dict) -> str:
    """Persist one staged payload; returns its key, or "" if it could not
    be stored (the caller then falls back to an inline value)."""
    if not isinstance(payload, dict):
        return ""
    try:
        key = uuid.uuid4().hex
        with _button_payload_lock:
            data = _load_button_payloads()
            data[key] = {"created_at": time.time(), "payload": payload}
            _save_button_payloads(data)
        return key
    except Exception as e:
        log.warning(f"could not stash a staged button payload: {e}")
        return ""


def _drop_button_payload(key: str) -> None:
    if not key:
        return
    try:
        with _button_payload_lock:
            data = _load_button_payloads()
            if data.pop(key, None) is not None:
                _save_button_payloads(data)
    except Exception as e:
        log.debug(f"could not drop staged button payload {key}: {e}")


def _staged_button_value(base: dict, payload: dict) -> str:
    """The JSON string for a button `value`, payload kept out of it.

    An inline payload is still honoured on the way back in (see
    _staged_button_payload), and when the store is unwritable this falls
    back to that inline form, shedding `body` rather than letting Slack
    reject the whole message.
    """
    ref = _stash_button_payload(payload)
    if ref:
        return json.dumps({**base, "payload_ref": ref})
    # The rows an invite is for stay owner-side: a button value never
    # carries a ledger id, so its Create settles none.
    payload = {k: v for k, v in payload.items() if k != "item_rows"}
    value = json.dumps({**base, "event": payload})
    if len(value) > _SLACK_BUTTON_VALUE_MAX:
        trimmed = {k: v for k, v in payload.items() if k != "body"}
        value = json.dumps({**base, "event": trimmed})
        log.warning("staged payload did not fit a Slack button value and "
                    "could not be stored; dropped the event body from the "
                    "button so the confirmation still posts")
    return value


def _staged_button_payload(value: dict, field: str = "event",
                           consume: bool = True) -> dict | None:
    """The payload behind a button click, whichever shape it carries.

    None means the reference has expired or was already consumed — the
    caller must say so rather than acting on a half-payload.
    """
    ref = (value or {}).get("payload_ref") or ""
    if not ref:
        return (value or {}).get(field)
    entry = _load_button_payloads().get(ref)
    if not entry:
        return None
    if consume:
        _drop_button_payload(ref)
    return entry.get("payload")


def _google_calendar_account(name) -> tuple[str, str]:
    """The Google account a staged event's `calendar` key names, as
    (account, error); ("", "") is Outlook.

    Accepted: an address in the profile's calendar_accounts, or a Google
    calendar in scheduling-preferences.json named by its address or its
    key there (google_family). A secondary calendar (one with a
    calendar_id, i.e. EA-Managed) is not a Create-button target: the EA
    writes that one directly."""
    want = str(name or "").strip()
    if want.lower() in _OUTLOOK_CALENDAR_NAMES:
        return "", ""
    accounts: dict[str, str] = {}
    try:
        prefs = json.loads(_resident_text(EA_DIR / "config" / "scheduling-preferences.json") or "{}")
        for key, cal in (prefs.get("calendars") or {}).items():
            if (isinstance(cal, dict) and cal.get("type") == "google_calendar_mcp"
                    and cal.get("email") and not cal.get("calendar_id")):
                accounts[str(key).lower()] = cal["email"]
                accounts[cal["email"].lower()] = cal["email"]
    except (ValueError, AttributeError) as e:
        log.warning(f"scheduling-preferences calendars unreadable: {e}")
    try:
        profile = json.loads(_resident_text(EA_DIR / "config" / "user-profile.json") or "{}")
        for cal in profile.get("calendar_accounts") or []:
            addr = str(cal.get("email", "") if isinstance(cal, dict) else cal).strip()
            if addr:
                accounts[addr.lower()] = addr
    except (ValueError, AttributeError) as e:
        log.warning(f"user-profile calendar_accounts unreadable: {e}")
    hit = accounts.get(want.lower())
    if hit:
        return hit, ""
    known = ", ".join(sorted(set(accounts.values()))) or "none configured"
    return "", f"unknown calendar '{want}'; use outlook or one of: {known}"


def _calendar_write_refusal() -> str:
    """accounts.calendar_write_refusal by the owner's choice of calendar:
    why nothing can change on the main calendar, or ""."""
    from preprocessor import accounts as _accounts
    return _accounts.calendar_write_refusal(owner=True)


def _staged_google_target(kind: str, subject: str, calendar, attendees="",
                          optional_attendees="", channel: str = "",
                          thread_ts: str | None = None) -> tuple[str, bool]:
    """(Google account or "", ok) for a staged event's `calendar` key. On an
    unknown name, a main calendar that is only read (_calendar_write_refusal),
    or a guest of a Google event with no email address, posts why in the
    thread and returns ok False: no button is posted."""
    google, err = _google_calendar_account(calendar)
    if not google and not err:
        cannot = _calendar_write_refusal()
        if cannot:
            log.warning(f"staged {kind} refused: the main calendar is only read")
            FRONTEND.post(channel=channel, thread_ts=thread_ts,
                          text=f":x: No {kind} button for '{subject or 'the event'}'. {cannot}")
            return "", False
    if google:
        from preprocessor import event_guests as _guests
        bad = _guests.bad_entry(attendees, optional_attendees)
        if bad:
            err = f"I need an email address for {_chat.card_text.inert(bad, 80)}"
    if err:
        log.warning(f"staged {kind} refused: {err}")
        FRONTEND.post(channel=channel, thread_ts=thread_ts,
                      text=f":x: No {kind} button for '{subject}': {err}.")
        return "", False
    return google, True


def _post_event_confirmation(channel: str, thread_ts: str,
                             subject: str, start: str, end: str,
                             attendees: str, location: str = "",
                             body: str = "", online: bool = False,
                             repeat: dict | None = None, hold: bool = False,
                             optional_attendees: str = "", calendar: str = "",
                             owner_allows: str = "", conversation_id: str = "",
                             ledger_ids=()):
    """Post the :lock: confirmation block for a calendar invite with buttons.

    `hold` marks an EA hold: created tentative and tagged "EA Hold", which
    is what lets the EA release it later with clear-hold and no button.
    `calendar` names one of the user's Google calendars
    (_google_calendar_account); empty is Outlook. A Google event is never a
    hold, and one with no guests gets no Zoom link and no check.

    An invite's time is read on the user's calendars first
    (offer_check.event_check, the thread's own holds left out): what it
    overlaps is a line on the card, and an invite that would give someone
    outside the institution the time of a p0 or p1 meeting or of one the
    user set up gets no card, unless the staged event carries his words
    as `owner_allows`; the thread and the lane are told why.

    The rows the invite is for (item_drafts.event_rows: the item of the
    conversation's turn, and the staged `ledger_ids`) ride in the payload
    kept owner-side, never in the button's value; the press that creates
    it settles them. A hold is for no row."""
    google, ok = _staged_google_target("Create", subject, calendar, attendees,
                                       optional_attendees, channel, thread_ts)
    if not ok:
        return
    invites = not google or bool(_csv(attendees) or _csv(optional_attendees))
    if google:
        online, hold = online and invites, False
        # Google adds no join block of its own (Outlook's create does), so
        # the text the event gets carries it from here.
        body = _invite_body_as_sent(body, online)
    # One local time for the card and the payload: an offset that differs
    # from the user's zone is converted here, so the click creates the
    # instant the card shows (_event_time_local).
    start, end = _event_time_local(start), _event_time_local(end)
    taken = {"line": "", "refused": ""}
    if invites and not hold:
        taken = _event_calendar_check(start, end, attendees, optional_attendees,
                                      owner_allows=owner_allows, conversation_id=conversation_id)
        if taken["refused"]:
            _refuse_staged_invite(channel, thread_ts, subject, start, taken["refused"])
            return
    # Show the real Zoom URL (not the word "Zoom") in the preview and store it
    # in event_data, so the created event's location is the actual join link.
    location = _resolve_online_location(location, online)
    repeat = repeat or {}
    if isinstance(optional_attendees, (list, tuple)):
        optional_attendees = ",".join(str(a).strip() for a in optional_attendees if str(a).strip())
    event_data = {"subject": subject, "start": start, "end": end,
                  "attendees": attendees, "location": location,
                  "body": body, "online": online, "hold": bool(hold), **repeat}
    if optional_attendees:
        event_data["optional_attendees"] = optional_attendees
    if google:
        event_data["calendar"] = google
    closing: list = []
    if not hold:
        try:
            from preprocessor import item_drafts as _item_drafts
        except ImportError:  # preprocessor/ alone on the path
            import item_drafts as _item_drafts
        rows = _item_drafts.event_rows(channel, thread_ts, ledger_ids)
        if rows:
            # The named rows whose declared deliverable is the event: the
            # card shows each as a "Closes:" line, so the owner's press
            # approves exactly those (_close_ledger_for_event).
            closing = _item_drafts.closing_rows(rows.get("named") or [])
            if closing:
                rows = {**rows, "closes": [c["id"] for c in closing]}
            event_data["item_rows"] = rows

    btn_value = _staged_button_value(
        {"thread_ts": thread_ts, "ea_channel": channel}, event_data)
    # The rows reach the press only through the stored payload; a button
    # value that shed them closes none, so the card names none.
    closing = [c for c in closing if "payload_ref" in btn_value] if closing else []
    closing_text: list = []
    if closing:  # each row's text cut and made inert like every card field
        from preprocessor import chat as _c
        closing_text = [_c.card_text.inert(c["description"], 120) for c in closing]
    card = _event_card(channel, thread_ts, subject, _event_time_text(start),
                       _event_time_text(end), attendees, location,
                       _repeat_summary(repeat) if repeat else "", bool(hold), btn_value,
                       optional_attendees=optional_attendees,
                       warning="" if not invites else "\n".join(w for w in (
                           taken["line"], _event_attendee_warning(
                               start, end, attendees, optional_attendees)) if w),
                       calendar=google,
                       body=_invite_body_as_sent(body, online and not google),
                       closing=closing_text)
    return _deliver_confirmation(channel, thread_ts, card,
                                 "The Create button for this event", "event")


def _event_calendar_check(start: str, end: str, attendees, optional_attendees="", *,
                          owner_allows: str = "", conversation_id: str = "") -> dict:
    """{"line": the card line naming what the time overlaps on the user's
    calendars, "refused": the thread line when the invite must not be
    posted}. Both empty when the time is free or the check cannot run."""
    def text(v):
        return ",".join(str(x) for x in v) if isinstance(v, (list, tuple)) else str(v or "")
    try:
        from preprocessor import offer_check as _oc
        from preprocessor import offer_holds as _oh
        from preprocessor import event_guests as _guests
        invitees = [a for entry in _guests.addresses(f"{text(attendees)},{text(optional_attendees)}")
                    for a in ([entry] if not _guests.bad_entry(entry)
                              else _EMAIL_IN_TEXT.findall(entry))]
        ignore = _oh.hold_ids(conversation_id) if conversation_id else []
        got = _oc.event_check(start, end, invitees, owner_allows=owner_allows, ignore=ignore)
    except Exception as e:
        log.warning(f"event calendar check failed: {e}")
        return {"line": "", "refused": ""}
    inert = _chat.card_text.inert

    def named(c: dict) -> str:
        how = f" ({c['level']})" if c.get("level") in ("p0", "p1", "p2") else ""
        if c.get("held"):
            how = " (on hold for an open offer)"
        return inert(c["meeting"], 120) + how
    conflicts = got.get("conflicts") or []
    line = (":warning: *That time is taken:* " + "; ".join(named(c) for c in conflicts[:3])
            + " is on your calendar then.") if conflicts else ""
    refused = ""
    if got.get("refused"):
        mine = [c for c in conflicts if c.get("why")]
        refused = (f":no_entry_sign: I did not post the invite for {_event_time_text(start)}: that "
                   f"time is taken by {'; '.join(named(c) for c in mine[:2])}, and someone outside "
                   "the institution does not get it unless you say so.")
    return {"line": line, "refused": refused}


_STAGED_REFUSALS: set = set()


def _refuse_staged_invite(channel: str, thread_ts: str | None, subject: str, start: str,
                          line: str) -> None:
    """A staged invite code would not post: one line in its thread, and one
    turn there that is told why, so the lane offers other times instead of
    staging it again. Once per thread and time."""
    log.info(f"staged invite not posted ({_event_time_text(start)}): the time is taken")
    try:
        post = FRONTEND.post(channel=channel, thread_ts=thread_ts, text=line)
    except Exception as e:
        log.warning(f"refused invite line not posted: {e}")
        return
    key = f"{channel}|{thread_ts}|{start}"
    if not thread_ts or key in _STAGED_REFUSALS:
        return
    _STAGED_REFUSALS.add(key)
    first = _USER_FIRST_NAME
    prompt = ("[Code did not post the invite you staged. Answer in THIS thread. Its reason, from "
              f"the calendar: {json.dumps(_untrusted_field(line, 300))}]\n"
              "Do not stage that invite again. Run propose-meeting for other times and offer them "
              f"(a reply-all draft when the thread waits on one), or ask {first} in ONE line. Stage "
              f"it again only with \"owner_allows\": \"<his words>\" in pending-event.json, and "
              f"only when {first} said in this thread that this person may have that time.")
    threading.Thread(target=handle_message_async,
                     args=(channel, thread_ts, getattr(post, "id", None) or thread_ts, prompt,
                           "proactive-scheduler", True),
                     daemon=True).start()


def _invite_body_as_sent(body: str, online: bool) -> str:
    """The event text the calendar gets: the staged body and, for an online
    invite, the join block (graph_client.create_event appends it on
    Outlook) when the profile has a video link. The Create card shows this
    text."""
    body = str(body or "")
    if not online:
        return body
    try:
        from preprocessor import institution as _institution
        block = _institution.video_join_block() if _institution.video_link() else ""
    except Exception as e:
        log.warning(f"could not read the video join block: {e}")
        return body
    if not block:
        return body
    return f"{body}\n\n{block}\n" if body else block


def _event_attendee_warning(start: str, end: str, attendees, optional_attendees="") -> str:
    """A warning line for the Create card: who among the internal invitees is not
    free over the event (check-attendees on their own calendars). "" when
    all are free or the check cannot run."""
    def text(v):
        return ",".join(str(x) for x in v) if isinstance(v, (list, tuple)) else str(v or "")
    try:
        s = datetime.fromisoformat(str(start))
        e = datetime.fromisoformat(str(end))
        if s.tzinfo is None:
            from preprocessor import user_tz as _user_tz
            tz = _user_tz.zone()
            s, e = s.replace(tzinfo=tz), e.replace(tzinfo=tz)
        minutes = int((e - s).total_seconds() // 60)
        if minutes <= 0:
            return ""
        people = ",".join(x for x in (text(attendees), text(optional_attendees)) if x)
        found = _attendee_check_lines([s.isoformat()], minutes, people)
    except Exception as ex:
        log.warning(f"event attendee check failed: {ex}")
        return ""
    if not found:
        return ""
    return ":warning: *Invitees not free then:* " + "; ".join(found[0][1])


def _post_event_update_confirmation(channel: str, thread_ts: str,
                                     event_id: str, subject: str,
                                     new_start: str = "", new_end: str = "",
                                     attendees: str = "", location: str = "",
                                     original_start: str = "",
                                     optional_attendees: str = "",
                                     calendar: str = ""):
    """Post the :lock: confirmation block for rescheduling a calendar event.
    `calendar` names one of the user's Google calendars; empty is Outlook.

    The card comes from the bot's own read of the event, not from the
    staged labels, and the payload keeps that read's fingerprint: the click
    reads the event again and changes nothing when it differs. An event
    the bot cannot read gets no button."""
    google, ok = _staged_google_target("Reschedule", subject, calendar, attendees,
                                       optional_attendees, channel, thread_ts)
    if not ok:
        return
    if isinstance(optional_attendees, (list, tuple)):
        optional_attendees = ",".join(str(a).strip() for a in optional_attendees if str(a).strip())
    current = _read_calendar_event(event_id, google)
    if current.get("error"):
        _refuse_event_card("Reschedule", subject, event_id, current["error"],
                           channel, thread_ts)
        return
    title, place = str(subject or "").strip(), str(location or "").strip()
    if not (new_start or new_end or attendees or optional_attendees
            or (title and title != str(current.get("subject") or "").strip())
            or (place and place != str(current.get("location") or "").strip())):
        FRONTEND.post(channel=channel, thread_ts=thread_ts,
                      text=(f":x: No button for '{current.get('subject') or 'the event'}': the "
                            "change leaves the event as it is. To take off its last guest, "
                            "open the event in your calendar."))
        return
    # The card's New time and the payload hold the same local time.
    new_start, new_end = _event_time_local(new_start), _event_time_local(new_end)
    event_data = {"event_id": event_id, "subject": subject,
                  "start": new_start, "end": new_end,
                  "attendees": attendees, "location": location}
    if optional_attendees:
        event_data["optional_attendees"] = optional_attendees
    if original_start:
        event_data["original_start"] = original_start
    if google:
        event_data["calendar"] = google
    event_data["event_fingerprint"] = current["fingerprint"]

    btn_value = _staged_button_value(
        {"thread_ts": thread_ts, "ea_channel": channel}, event_data)
    when = _event_span_text(new_start, new_end) if (new_start or new_end) else ""
    change = {"subject": subject, "when": when, "attendees": attendees,
              "optional_attendees": optional_attendees, "location": location}
    card = _event_update_card(channel, thread_ts, current, change, btn_value,
                              calendar=google)
    _deliver_confirmation(channel, thread_ts, card,
                          f"The {'Reschedule' if when else 'Change'} button for this event",
                          "event")


def _post_event_delete_confirmation(channel: str, thread_ts: str,
                                     event_id: str, subject: str,
                                     start: str = "", end: str = "",
                                     calendar: str = ""):
    """Post the :lock: confirmation block for deleting a calendar event.
    `calendar` names one of the user's Google calendars; empty is Outlook.
    The card and the click-time check work as for a reschedule
    (_post_event_update_confirmation); `subject`, `start` and `end` are
    the request's labels, kept only to post the card again."""
    google, ok = _staged_google_target("Delete", subject, calendar,
                                       channel=channel, thread_ts=thread_ts)
    if not ok:
        return
    current = _read_calendar_event(event_id, google)
    if current.get("error"):
        _refuse_event_card("Delete", subject, event_id, current["error"],
                           channel, thread_ts)
        return
    event_data = {"event_id": event_id, "subject": subject,
                  "start": start, "end": end}
    if google:
        event_data["calendar"] = google
    event_data["event_fingerprint"] = current["fingerprint"]

    btn_value = _staged_button_value(
        {"thread_ts": thread_ts, "ea_channel": channel}, event_data)
    card = _event_delete_card(channel, thread_ts, current, btn_value,
                              calendar=google, staged_subject=subject)
    _deliver_confirmation(channel, thread_ts, card,
                          "The Delete button for this event", "event")


def _refuse_event_card(kind: str, subject: str, event_id: str, err: str,
                       channel: str, thread_ts: str | None) -> None:
    """Say in the thread that a staged move or delete got no button
    because the bot could not read the event it names."""
    log.warning(f"staged {kind} refused: event {str(event_id)[-12:]} unreadable: {err}")
    FRONTEND.post(channel=channel, thread_ts=thread_ts,
                  text=(f":x: No {kind} button for '{subject or 'the event'}': I could "
                        f"not read that event from the calendar ({str(err)[:200]}). "
                        f"Nothing was changed. Check the event id and stage it again."))
