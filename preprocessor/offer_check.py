#!/usr/bin/env python3
"""The times a draft names, read from its words and checked against the
calendars as they are when the draft is made.

proposed_times() and duration_minutes() read a draft's own text (above
any quoted history, and only when it talks like a proposal). The bot's
Send card preflight warns with them; offered_slots() gives the start and
end of each time a sent message promised (offer_holds holds them), and
refusal() below gates the draft.

refusal() is the draft gate on times, run where the draft is made or
revised (graph_actions create-reply, create-draft and update-draft on
Outlook, mail_actions on Gmail), in the owner's process under mail
mediation, so no lane and no model can skip it. A reply never offers or
confirms a time that is not free: a draft that names a time overlapping
something on the user's calendars is not made, whoever it goes to.
scheduling_engine validate-draft, run with the draft's recipients, says
what overlaps; the meeting the recipients are already on is theirs and
never counts, nor does the thread's own hold (offer_holds, passed as
`ignore`). For someone outside the institution the answer also names the
rule that a p0 or p1 meeting, or one the owner set up, is never theirs
(scheduling_engine.RequestGuard). A time offered before on the same
thread is checked like any other: an earlier offer gives no claim to its
time once something else holds it. The lane gets the time, the meeting
and what to do instead.

The owner can allow it for one request in his own words; the lane passes
them as --owner-allows "<his words>", the draft is made, and the Send
card's preflight still names the overlap.

event_check() is the same reading for a staged invite's Create card: what
the time overlaps, for the card, and the refusal for an outside invitee
over a meeting he may not take.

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
# The title of a hold on a time an offer promised (offer_holds); the solver
# says such a slot is on hold for an open offer.
HOLD_PREFIX = "Hold: offered to "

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
# "between 10:00 and 11:30 am": a window offered, read like a range.
BETWEEN_RE = re.compile(
    r"\bbetween\s+(\d{1,2})(?::(\d{2}))?\s*([ap])?\.?(?:m\.?)?\s+and\s+"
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


def _clock(h: int, mnt: int, mer: str) -> int | None:
    if h > 12 or mnt > 59:
        return None
    return (h % 12 + (12 if mer == "p" else 0)) * 60 + mnt


def _slot(text: str, md, wd, now: datetime, tz) -> tuple | None:
    """(start, end or None) for the first time in `text`, on the date the
    month-day `md` or the weekday `wd` names; None when there is none."""
    rng = BETWEEN_RE.search(text) or RANGE_RE.search(text)
    tm = TIME_RE.search(text)
    if not rng and not tm:
        return None
    end_min = None
    if rng:
        h, mnt = int(rng.group(1)), int(rng.group(2) or 0)
        mer = (rng.group(3) or "").lower()
        end_h, end_mer = int(rng.group(4)), rng.group(6).lower()
        if not mer:
            mer = end_mer if (h <= end_h or h == 12) else ("a" if end_mer == "p" else "p")
        end_min = _clock(end_h, int(rng.group(5) or 0), end_mer)
    else:
        h, mnt, mer = int(tm.group(1)), int(tm.group(2) or 0), tm.group(3).lower()
    start_min = _clock(h, mnt, mer)
    if start_min is None:
        return None
    hour, mnt = divmod(start_min, 60)
    if md:
        month = MONTHS[md.group(1).lower()[:3]]
        day = int(md.group(2))
        try:
            dt = datetime(now.year, month, day, hour, mnt, tzinfo=tz)
        except ValueError:
            return None
        if (dt - now).days < -30:        # date already well past -> next year
            dt = dt.replace(year=now.year + 1)
    else:                                 # weekday-only -> next occurrence
        target = WEEKDAYS[wd.group(1).lower()]
        ahead = (target - now.weekday()) % 7
        dt = (now + timedelta(days=ahead)).replace(hour=hour, minute=mnt, second=0, microsecond=0)
        if dt < now - timedelta(hours=1):
            dt += timedelta(days=7)
    end = dt + timedelta(minutes=end_min - start_min) \
        if end_min is not None and end_min > start_min else None
    return dt, end


def _line_slots(line: str, now: datetime, tz) -> list[tuple]:
    """The dated times on one line. A line that names one date gives its
    first time. A line that names several ("Thursday Dec 3 9:00 to 9:30 or
    Friday Dec 4 between 10 and 11:30") gives one per date, each read from
    its own stretch of the line, unless a time comes before the first date
    ("2 pm Tuesday or ..."), which keeps the one-time reading."""
    mds = list(MONTHDAY_RE.finditer(line))
    anchors = mds or list(WEEKDAY_RE.finditer(line))
    if not anchors:
        return []
    head = line[:anchors[0].start()]
    if len(anchors) == 1 or TIME_RE.search(head) or RANGE_RE.search(head):
        md, wd = (mds[0] if mds else None), (None if mds else anchors[0])
        got = _slot(line, md, wd, now, tz)
        return [got] if got else []
    out = []
    for k, a in enumerate(anchors):
        stop = anchors[k + 1].start() if k + 1 < len(anchors) else len(line)
        got = _slot(line[a.start():stop], a if mds else None, None if mds else a, now, tz)
        if got:
            out.append(got)
    return out


def _read_slots(body: str, now: "datetime | None", skip=None, cue: bool = True) -> list[tuple]:
    """[(start, end or None)] for each dated time in the draft's own words:
    a range or a "between" window gives its end, a lone time none. With
    `cue`, only a draft that talks like a proposal names any."""
    try:
        tz = _zone()
    except Exception:
        tz = datetime.now().astimezone().tzinfo
    own = QUOTE_SPLIT_RE.split(body or "", maxsplit=1)[0]
    if cue and not PROPOSAL_CUE_RE.search(own):
        return []
    now = now.astimezone(tz) if now else _now(tz)
    out: list[tuple] = []
    seen: set[str] = set()
    for line in own.splitlines():
        if skip is not None and skip.search(line):
            continue
        for dt, end in _line_slots(line, now, tz):
            if dt < now - timedelta(hours=1):
                continue  # a time that has passed is a reference, not a proposal
            iso = dt.isoformat()
            if iso in seen:
                continue
            seen.add(iso)
            out.append((dt, end))
            if len(out) >= 6:
                return out
    return out


def _read_times(body: str, now: "datetime | None", skip=None) -> list[str]:
    return [dt.isoformat() for dt, _end in _read_slots(body, now, skip)]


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


def dated_slots(text: str, now: "datetime | None" = None) -> list[tuple]:
    """[(start, end or None)] for each dated time in the text's own words
    on a line that does not say its time does not work, whether or not the
    text talks like a proposal: the times a reply names when it takes one
    (invite_offer). A weekday alone is its next occurrence after `now`."""
    return _read_slots(text, now, skip=NOT_OFFERED_RE, cue=False)


def offered_slots(body: str, now: "datetime | None" = None) -> list[tuple[str, str]]:
    """[(start, end)] ISO for each time the draft offers or confirms: a
    range or window keeps its own end, a lone time lasts the length the
    draft states (duration_minutes)."""
    minutes = duration_minutes(body)
    return [(dt.isoformat(), (end or dt + timedelta(minutes=minutes)).isoformat())
            for dt, end in _read_slots(body, now, skip=NOT_OFFERED_RE)]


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
            dt = dt.astimezone(_zone()) if dt.tzinfo else dt.replace(tzinfo=_zone())
        except Exception:
            pass
        return dt.strftime("%a %b %-d, %-I:%M %p")
    except ValueError:
        return iso


def check(times: list[str], recipients, *, duration: int = 30, owner_allows: str = "",
          ignore=(), runner=None) -> dict | None:
    """validate-draft for these times and recipients, parsed; None when it
    could not answer."""
    argv = ["validate-draft", "--times", json.dumps(list(times)), "--duration", str(duration)]
    people = [str(a or "").strip().strip("<>").lower() for a in recipients or () if a]
    if people:
        argv += ["--recipients", ",".join(people)]
    if str(owner_allows or "").strip():
        argv += ["--owner-allows", str(owner_allows).strip()]
    for eid in ignore or ():
        if eid:
            argv += ["--ignore-event", str(eid)]
    rc, out, _err = (runner or run_engine)(argv)
    i = (out or "").find("{")
    try:
        parsed = json.loads(out[i:]) if i >= 0 else None
    except ValueError:
        parsed = None
    return parsed if isinstance(parsed, dict) and "issues" in parsed else None


def taken(parsed: dict | None, times=None) -> list[dict]:
    """What each time overlaps that is not the recipients' own meeting:
    [{"time", "meeting", "level", "why"}], where `why` is the outside rule
    when it applies, else ''."""
    out = []
    for issue in (parsed or {}).get("issues") or []:
        if not isinstance(issue, dict) or issue.get("type") != "conflict" or issue.get("theirs"):
            continue
        t = issue.get("proposed_time")
        if times is not None and t not in times:
            continue
        out.append({"time": t, "meeting": str(issue.get("conflict_with") or "a meeting")[:160],
                    "level": str(issue.get("level") or ""), "why": str(issue.get("protected") or ""),
                    "held": bool(issue.get("held_for_offer"))})
    return out


def _named(conflicts: list[dict]) -> str:
    def why(c):
        if c["why"]:
            return f" ({c['why']})"
        return " (on hold for an open offer)" if c.get("held") else ""
    return "; ".join(f"{_label(c['time'])} overlaps {c['meeting']}{why(c)}" for c in conflicts[:3])


OUTSIDE_RULE = ("A request from outside the institution never takes the time of a p0 or p1 "
                "meeting or of a meeting the owner set up.")


def refusal(body: str, recipients, *, owner_allows: str = "", now: "datetime | None" = None,
            runner=None, ignore=()) -> dict | None:
    """None when the draft may be made; else the answer for the lane:
    {"status": "refused", "reason", "times", "conflicts", "do_this_instead"}.
    `recipients` are the draft's To and Cc; `ignore` the ids of the
    thread's own holds."""
    if str(owner_allows or "").strip():
        return None
    import institution
    own = str(institution.profile().get("email") or "").strip().lower()
    people = [a for a in (str(x or "").strip().strip("<>").lower() for x in recipients or ())
              if a and a != own]
    if not people:
        return None
    times = offered_times(body, now)
    if not times:
        return None
    conflicts = taken(check(times, people, duration=duration_minutes(body), ignore=ignore,
                            runner=runner), times)
    if not conflicts:
        return None
    return {
        "status": "refused",
        "reason": ("No draft was made. It names a time that is not free on the calendar now: "
                   f"{_named(conflicts)}. A reply never offers or confirms a time that is taken, "
                   "even one offered before on this thread."
                   + (" " + OUTSIDE_RULE if any(c["why"] for c in conflicts) else "")),
        "times": sorted({c["time"] for c in conflicts}),
        "conflicts": conflicts,
        "do_this_instead": [
            "Offer other times: run scheduling_engine.py propose-meeting with these people as "
            "attendees and use its options, then make the draft again.",
            "Or tell the owner the time is taken and ask what to do.",
            "Only when the owner said in this conversation that this time is fine anyway, run the "
            "same command again with --owner-allows \"<his words>\".",
        ],
    }


def event_check(start: str, end: str, invitees, *, owner_allows: str = "", ignore=(),
                runner=None) -> dict:
    """A staged invite's time on the user's calendars: {"conflicts": [...]
    (taken() rows), "refused": the reason when an invitee from outside
    would take a meeting he may not, else ''}. Nothing when the check
    cannot run."""
    try:
        s, e = datetime.fromisoformat(str(start)), datetime.fromisoformat(str(end))
        minutes = max(1, int((e - s).total_seconds() // 60))
    except ValueError:
        return {"conflicts": [], "refused": ""}
    people = [str(a).strip() for a in invitees or () if str(a).strip()]
    conflicts = taken(check([str(start)], people, duration=minutes, owner_allows=owner_allows,
                            ignore=ignore, runner=runner))
    refused = ""
    if any(c["why"] for c in conflicts) and not str(owner_allows or "").strip():
        mine = [c for c in conflicts if c["why"]]
        refused = (f"I did not post the invite for {_label(str(start))}: it overlaps "
                   + "; ".join(f"{c['meeting']} ({c['why']})" for c in mine[:2])
                   + ", and someone outside the institution does not get that time unless you say so.")
    return {"conflicts": conflicts, "refused": refused}
