#!/usr/bin/env python3
"""The times a draft names, read from its words and checked against the
calendars as they are when the draft is made.

proposed_times() and duration_minutes() read a draft's own text (above
any quoted history, and only when it talks like a proposal). The bot's
Send card preflight warns with them; refusal() below gates the draft.

refusal() is the draft gate on times, run where the draft is made or
revised (graph_actions create-reply, create-draft and update-draft on
Outlook, mail_actions on Gmail), in the owner's process under mail
mediation, so no lane and no model can skip it. A draft that goes to
anyone outside the institution (institution.is_internal, read from the
draft's own addresses) and names a time that overlaps a meeting such a
request may not take is not made. scheduling_engine validate-draft, run
with the draft's recipients, says which times those are
(`blocked_for_requester`: a p0 or p1 meeting, or one the owner set up;
scheduling_engine.RequestGuard). The lane gets the time, the meeting and
what to do instead. A time offered before on the same thread is checked
like any other: an earlier offer gives no claim to its time.

The owner can allow it for one request in his own words; the lane passes
them as --owner-allows "<his words>", the draft is made, and the Send
card's preflight still names the overlap. A draft only to people inside
the institution keeps today's rules: nothing here refuses it.

A time on a line that says it does not work ("Thursday Dec 3 at 9 is
taken", "I can't do Monday at 2") is not an offer and is not checked.
Fail-open: a body with no dated time, an engine that fails or a calendar
that cannot be read refuses nothing; the Send card's preflight still runs.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

ENGINE = Path(__file__).resolve().parent / "scheduling_engine.py"
ENGINE_TIMEOUT_S = 60

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep",
     "oct", "nov", "dec"], start=1)}
WEEKDAYS = {d: i for i, d in enumerate(
    ["monday", "tuesday", "wednesday", "thursday", "friday",
     "saturday", "sunday"])}
TIME_RE = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*([ap])\.?m\.?\b", re.I)
# "12 to 2 pm", "1:00-1:30 PM", "from 11 until 1 pm": a range, whose START
# is the proposed time; the start borrows the end's am/pm when it has none.
# A dash, an en dash or an em dash (written as escapes) joins the two ends.
RANGE_RE = re.compile(
    r"\b(\d{1,2})(?::(\d{2}))?\s*([ap])?\.?(?:m\.?)?\s*(?:-|\u2013|\u2014|to|until|till)\s*"
    r"(\d{1,2})(?::(\d{2}))?\s*([ap])\.?m\.?\b", re.I)
MONTHDAY_RE = re.compile(
    r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})\b",
    re.I)
WEEKDAY_RE = re.compile(
    r"\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", re.I)
# Only the draft's own words: everything after the first quoted-history
# divider is mail the thread already carries (Outlook rule, header block,
# plain "From:" line, Gmail's "On ... wrote:").
QUOTE_SPLIT_RE = re.compile(
    r"_{10,}"
    r"|(?:^|\n)[ \t]*(?s:From:.{0,200}?\n[ \t]*(?:Sent|Date|To):)"
    r"|(?:^|\n)[ \t]*From: .+?(?:\n|$)"
    r"|(?:^|\n)[ \t]*On .{10,80} wrote:",
    re.IGNORECASE)
# A draft proposes times when it talks like one. A draft that merely
# names when something happens is an announcement, not a proposal.
PROPOSAL_CUE_RE = re.compile(
    r"\b(works? for (you|me|us)|would work|could work|how about|how does|how do|"
    r"could (do|meet|talk|chat)|can (do|meet|talk|chat)|available|availability|"
    r"free (at|on|that|then)|propose|proposing|options?|alternatives?|"
    r"let me know which|which works|pick (one|a time)|does .{1,30} work|"
    r"meet (at|on)|call (at|on)|hold (the |that )?time|slots?|works?|"
    r"(could|can|would) you (do|make|meet|join|manage))\b", re.I)
# A line that says its time does not work is not an offer of that time.
NOT_OFFERED_RE = re.compile(
    r"\b(can'?t|cannot|can not|won'?t|wouldn'?t|doesn'?t|does not|isn'?t|is not|no longer|"
    r"not (?:free|available|able|work)|unavailable|unable|busy|booked|taken|conflicts?|"
    r"already have|instead of|unfortunately)\b|\bcan['’]t\b", re.I)


def _zone():
    try:
        import user_tz as _user_tz
    except ModuleNotFoundError:
        from preprocessor import user_tz as _user_tz
    return _user_tz.zone()


def _now(tz) -> datetime:
    """The clock a draft's times are read against (tests pin it)."""
    return datetime.now(tz)


def _read_times(body: str, now: "datetime | None", skip=None) -> list[str]:
    try:
        tz = _zone()
    except Exception:
        tz = datetime.now().astimezone().tzinfo
    own = QUOTE_SPLIT_RE.split(body or "", maxsplit=1)[0]
    if not PROPOSAL_CUE_RE.search(own):
        return []
    now = now.astimezone(tz) if now else _now(tz)
    out: list[str] = []
    seen: set[str] = set()
    for line in own.splitlines():
        if skip is not None and skip.search(line):
            continue
        rng = RANGE_RE.search(line)
        tm = TIME_RE.search(line)
        if not rng and not tm:
            continue
        md = MONTHDAY_RE.search(line)
        wd = WEEKDAY_RE.search(line)
        if not md and not wd:
            continue  # no date anchor -> not a dated proposal
        if rng:
            h, mnt = int(rng.group(1)), int(rng.group(2) or 0)
            mer = (rng.group(3) or "").lower()
            end_h, end_mer = int(rng.group(4)), rng.group(6).lower()
            if not mer:
                mer = end_mer if (h <= end_h or h == 12) else ("a" if end_mer == "p" else "p")
        else:
            h, mnt, mer = int(tm.group(1)), int(tm.group(2) or 0), tm.group(3).lower()
        if h > 12 or mnt > 59:
            continue
        hour = h % 12 + (12 if mer == "p" else 0)
        if md:
            month = MONTHS[md.group(1).lower()[:3]]
            day = int(md.group(2))
            year = now.year
            try:
                dt = datetime(year, month, day, hour, mnt, tzinfo=tz)
            except ValueError:
                continue
            if (dt - now).days < -30:        # date already well past -> next year
                dt = dt.replace(year=year + 1)
        else:                                 # weekday-only -> next occurrence
            target = WEEKDAYS[wd.group(1).lower()]
            ahead = (target - now.weekday()) % 7
            dt = (now + timedelta(days=ahead)).replace(
                hour=hour, minute=mnt, second=0, microsecond=0)
            if dt < now - timedelta(hours=1):
                dt += timedelta(days=7)
        if dt < now - timedelta(hours=1):
            continue  # a time that has passed is a reference, not a proposal
        iso = dt.isoformat()
        if iso in seen:
            continue
        seen.add(iso)
        out.append(iso)
        if len(out) >= 6:
            break
    return out


def proposed_times(body: str, now: "datetime | None" = None) -> list[str]:
    """Pull proposed meeting times out of a draft body as ISO datetimes
    in the user's zone (user_tz). Reads only the draft's own text above any quoted
    history, and only when that text proposes times. A clock time counts
    when its line also carries a weekday or month+day anchor, so "I can't
    make 10 AM tomorrow" is skipped while "Thursday Jun 25: 9:15 AM" is
    captured. A range yields its start. A weekday alone means its next
    occurrence: today's only while the time is less than an hour gone,
    else next week's. Times already in the past are not proposals. `now`
    pins the clock (tests). Fail-open: a parse miss means no warning,
    never a block."""
    return _read_times(body, now)


def offered_times(body: str, now: "datetime | None" = None) -> list[str]:
    """proposed_times without the lines that say their time does not work:
    the times the draft offers or confirms, which the gate checks."""
    return _read_times(body, now, skip=NOT_OFFERED_RE)


def duration_minutes(body: str) -> int:
    """The meeting length a draft states with a range ("9-10 AM",
    "1:00-1:30 PM"): the first range in its own text, else 30."""
    own = QUOTE_SPLIT_RE.split(body or "", maxsplit=1)[0]
    for m in RANGE_RE.finditer(own):
        h, mnt = int(m.group(1)), int(m.group(2) or 0)
        end_h, end_m, end_mer = int(m.group(4)), int(m.group(5) or 0), m.group(6).lower()
        mer = (m.group(3) or "").lower()
        if not mer:
            mer = end_mer if (h <= end_h or h == 12) else ("a" if end_mer == "p" else "p")
        if h > 12 or end_h > 12:
            continue
        start = (h % 12 + (12 if mer == "p" else 0)) * 60 + mnt
        end = (end_h % 12 + (12 if end_mer == "p" else 0)) * 60 + end_m
        if 0 < end - start <= 8 * 60:
            return end - start
    return 30


# ── the gate ─────────────────────────────────────────────────────────

def outside(recipients) -> list[str]:
    """The recipients not on an institution domain, the user's own
    address left out. None when the profile names no institution domain:
    an address cannot be told to be outside then."""
    import institution
    if not institution.domains():
        return []
    own = str(institution.profile().get("email") or "").strip().lower()
    out = []
    for a in recipients or ():
        a = str(a or "").strip().strip("<>").lower()
        if a and a != own and not institution.is_internal(a) and a not in out:
            out.append(a)
    return out


def run_engine(argv: list[str]) -> tuple[int, str, str]:
    """scheduling_engine in a child of this process (the owner side reads
    its own calendars). Tests replace this."""
    try:
        p = subprocess.run([sys.executable, str(ENGINE)] + argv, capture_output=True, text=True,
                           timeout=ENGINE_TIMEOUT_S, stdin=subprocess.DEVNULL)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return -1, "", "timed out"
    except OSError as e:
        return -1, "", str(e)


def _label(iso: str) -> str:
    try:
        dt = datetime.fromisoformat(iso)
        try:
            dt = dt.astimezone(_zone())
        except Exception:
            pass
        return dt.strftime("%a %b %-d, %-I:%M %p")
    except ValueError:
        return iso


def refusal(body: str, recipients, *, owner_allows: str = "", now: "datetime | None" = None,
            runner=None) -> dict | None:
    """None when the draft may be made; else the answer for the lane:
    {"status": "refused", "reason", "times", "conflicts", "do_this_instead"}.
    `recipients` are the draft's To and Cc."""
    if str(owner_allows or "").strip():
        return None
    people = [str(a or "").strip().strip("<>").lower() for a in recipients or () if a]
    if not outside(people):
        return None
    times = offered_times(body, now)
    if not times:
        return None
    runner = runner or run_engine
    rc, out, _err = runner(["validate-draft", "--times", json.dumps(times),
                            "--duration", str(duration_minutes(body)),
                            "--recipients", ",".join(people)])
    i = (out or "").find("{")
    try:
        parsed = json.loads(out[i:]) if i >= 0 else None
    except ValueError:
        parsed = None
    if not isinstance(parsed, dict):
        return None
    blocked = [t for t in parsed.get("blocked_for_requester") or [] if t in times]
    if not blocked:
        return None
    conflicts = []
    for issue in parsed.get("issues") or []:
        if (isinstance(issue, dict) and issue.get("type") == "conflict" and issue.get("protected")
                and issue.get("proposed_time") in blocked):
            conflicts.append({"time": issue["proposed_time"],
                              "meeting": str(issue.get("conflict_with") or "a meeting")[:160],
                              "why": issue["protected"]})
    named = "; ".join(f"{_label(c['time'])} overlaps {c['meeting']} ({c['why']})" for c in conflicts[:3]) \
        or ", ".join(_label(t) for t in blocked)
    return {
        "status": "refused",
        "reason": ("No draft was made. It names a time that is taken on the calendar now: "
                   f"{named}. A request from outside the institution never takes the time of a "
                   "p0 or p1 meeting or of a meeting the owner set up, even a time offered before "
                   "on this thread."),
        "times": blocked,
        "conflicts": conflicts,
        "do_this_instead": [
            "Offer other times: run scheduling_engine.py propose-meeting with this person as an "
            "attendee and use its options, then make the draft again.",
            "Or tell the owner the time is taken and ask what to do.",
            "Only when the owner said in this conversation that this person may have that time, "
            "run the same command again with --owner-allows \"<his words>\".",
        ],
    }
