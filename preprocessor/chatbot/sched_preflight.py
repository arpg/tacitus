"""The scheduling check on a draft (offer_check.py): the times a draft
proposes, read against the live calendar before its Send card goes up,
and the invitees who are not free then.

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import json
import logging
import re
from datetime import datetime, timedelta
from preprocessor import chat as _chat, offer_check as _offer_check

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py when it imports this module (chatbot.bind):
# the bot's own objects, made once at its start and never replaced.
BOUND = ("SCRIPT_DIR", "_USER_EMAIL")
SCRIPT_DIR = None
_USER_EMAIL = None


def _extract_proposed_times(body: str, now: "datetime | None" = None) -> list[str]:
    """The times a draft proposes, as ISO datetimes in the user's zone
    (offer_check.proposed_times). Fail-open: a parse miss means no warning."""
    return _offer_check.proposed_times(body, now)


def _proposed_duration_minutes(body: str) -> int:
    """The meeting length a draft states with a range, else 30
    (offer_check.duration_minutes)."""
    return _offer_check.duration_minutes(body)


def _scheduling_preflight(body: str, recipients: str = "") -> str:
    """If a draft proposes meeting times, validate each against the live
    merged calendar (scheduling_engine validate-draft) and, for the
    draft's internal recipients, against their own calendars (check-attendees),
    for the meeting length the draft states. Returns a warning string for
    any conflict / preference / all-day issue or busy recipient, or ""
    when clean or not a scheduling draft. This is the send-time guard
    against (a) the model proposing times the solver never returned and
    (b) solver slots that went stale between propose-meeting and send.
    `recipients` is the draft's To and CC, comma-separated."""
    times = _extract_proposed_times(body)
    if not times:
        return ""
    duration = _proposed_duration_minutes(body)
    import subprocess as sp
    try:
        result = sp.run(
            ["python3", str(SCRIPT_DIR / "preprocessor" / "scheduling_engine.py"),
             "validate-draft", "--times", json.dumps(times), "--duration", str(duration)],
            capture_output=True, text=True, timeout=40, cwd=str(SCRIPT_DIR),
        )
        out = result.stdout
        data = json.loads(out[out.index("{"):])  # strip token/calendar preamble
    except Exception as e:
        log.warning(f"scheduling preflight failed: {e}")
        data = {}
    issues = data.get("issues") or []
    people = _attendee_check_lines(times, duration, recipients)
    if not issues and not people:
        return ""

    try:
        from preprocessor import user_tz as _user_tz
        tz = _user_tz.zone()
    except Exception:
        tz = None

    # The times, the event names and the details come from the draft and
    # the calendar, so each is an inert span on the card line.
    inert = _chat.card_text.inert

    def _label(iso: str) -> str:
        try:
            dt = datetime.fromisoformat(iso)
            if tz:
                dt = dt.astimezone(tz)
            return dt.strftime("%a %b %-d %-I:%M %p")
        except Exception:
            return inert(iso, 80)

    by_time: dict = {}
    for i in issues:
        t = i.get("proposed_time", "")
        reasons = by_time.setdefault(t, [])
        if i.get("type") == "conflict":
            reasons.insert(0, f"*conflicts with* {inert(i.get('conflict_with', 'an event'), 160)}")
        else:
            detail = str(i.get("detail") or i.get("type") or "").strip()
            if detail and not re.match(r"^\w{3} \w{3} \d", detail):
                detail = inert(detail, 200)
                if detail not in reasons:
                    reasons.append(detail)
    lines = [":warning: *Scheduling preflight* — proposed times to review "
             "before sending:"]
    for t, reasons in by_time.items():
        if reasons:
            lines.append(f"• {_label(t)}: " + "; ".join(reasons))
    for t, who in people:
        lines.append(f"• {_label(t)}: " + "; ".join(who))
    if len(lines) == 1:
        return ""
    lines.append("_Calendars may have changed since the solver ran. "
                 "Verify before Send._")
    return "\n".join(lines)


def _attendee_check_lines(times: list, duration: int, people: str) -> list:
    """[(time, [one note per person who is not free])] for each proposed
    start: scheduling_engine check-attendees over [start, start+duration]
    for the internal addresses in `people` (comma-separated, the domains
    in the profile's institution block), the user left out.
    Outside addresses cannot be read and are not listed. Fail-open: a
    check that errors adds nothing."""
    from preprocessor import institution as _institution
    addrs = []
    for a in re.split(r"[,;\s]+", people or ""):
        a = a.strip().strip("<>").lower()
        if (_institution.is_internal(a)
                and a != (_USER_EMAIL or "").lower() and a not in addrs):
            addrs.append(a)
    if not addrs or not times:
        return []
    import subprocess as sp
    from concurrent.futures import ThreadPoolExecutor

    def one(t: str):
        try:
            start = datetime.fromisoformat(t)
            end = start + timedelta(minutes=duration)
            r = sp.run(["python3", str(SCRIPT_DIR / "preprocessor" / "scheduling_engine.py"),
                        "check-attendees", "--attendees", ",".join(addrs),
                        "--start", start.isoformat(), "--end", end.isoformat()],
                       capture_output=True, text=True, timeout=60, cwd=str(SCRIPT_DIR))
            data = json.loads(r.stdout[r.stdout.index("{"):])
        except Exception as e:
            log.warning(f"attendee check failed for {t}: {e}")
            return t, []
        notes = []
        for who, a in (data.get("attendees") or {}).items():
            status = a.get("status")
            if status == "free":
                continue
            if status == "unknown":
                notes.append(f"{who} calendar not readable")
                continue
            runs = ", ".join(
                f"{run['state'].replace('_', ' ')} "
                f"{datetime.fromisoformat(run['start']).strftime('%-I:%M')}-"
                f"{datetime.fromisoformat(run['end']).strftime('%-I:%M %p')}"
                for run in a.get("not_free") or [])
            notes.append(f"*{who}* {runs or status}")
        return t, notes

    with ThreadPoolExecutor(max_workers=4) as pool:
        return [(t, notes) for t, notes in pool.map(one, times) if notes]
