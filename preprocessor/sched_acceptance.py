#!/usr/bin/env python3
"""The invite for an accepted time, staged by code with no model.

The other side took a time the user offered. The acceptance is grounded
when the reply's own words name one of the times in the user's last offer
in the thread, by its clock or by a day only that time has ("Tuesday
works"; sched_thread_state), or when the remote record's "confirmation"
names the one time the user offered (preprocess.detect_scheduling_requests;
a record that chose one of several offered times opens a thread instead).
For a grounded acceptance, build_event writes the event in the shape the
Create card takes (pending-event.json; docs/ea/scheduling.md):

  subject     the thread's subject without its Re:/Fwd: prefixes, else
              "<user first> / <their first>"
  start, end  the accepted slot on the user's clock (the profile's zone).
              Its length: the end the reply names; else the offered
              slot's end, cut to the length the offer states when the
              slot is a longer window; else the length the offer states
              ("a 30-minute Zoom"); else the user's
              preferred_duration_minutes (scheduling-preferences.json)
  attendees   the one who accepted and the people the offer went to (at
              most MAX_ASKED), at the thread's addresses
              (skills/scheduling-rules.md, who is invited). Nobody only
              CC'd, never the user, never a no-reply address.
  online      true, unless the reply asks for a phone call or the offer or
              the reply says in person, and neither names a video platform
  timezone, conversation_id, ledger_id, source "sched-acceptance"

What is not one plain yes from one of the people asked is not staged, and
the reason opens the scheduling thread a model then works (`handoff`): the
offer went to more than MAX_ASKED people or not to the one who answered,
the reply hedges ("probably", "instead") or says they send the invite, it
named a window longer than the meeting, no length is known, the time has
passed. A reply that names several offered times or other times never
reaches here: the detector files it as times proposed, with its own
reason.

An invite that exists already needs nothing (existing): a Create card for
that time and one of its people waits (the owner asked in chat before the
next run), this thread's invite for that time was staged before, a sent
reply's card offers it (invite_offer), or the meeting is on the calendar
(its title, the other person's name in it, or an invitee on it; shown
busy, tentative or free; never an EA hold). quiet_existing drops such an
acceptance before the scheduling register, with no row and no thread.
An answer that takes a window longer than the meeting names no start, so
build_event gives the window to look in (`probe`). quiet_existing drops
that answer only when the whole message is a yes and nothing else
(only_yes) and the meeting is in the window: a card or an event inside
it, about as long as the offer says, with the one who answered on it and
nobody the offer did not go to (invite_offer.exists, _booked_in). A title
is no proof there. With any doubt the answer goes on.

stage() checks again, then the slot on the user's calendars as they are
now (scheduling_engine validate-draft, run as this process, with the
invitees as the request's people and the thread's own holds left out,
which are the slot kept for it: offer_holds). An event there that an
invitee is on, or that is this meeting by its title, is the meeting
already. Anything else there stops it, whoever accepted: the user offered
the time, but an offer gives no claim to it once something else holds it,
and a reply never confirms a time that is taken. The reason opens the
thread for new times; for an invitee from outside the institution over a
p0 or p1 meeting or one the user set up (scheduling_engine.RequestGuard)
it names that rule. A staged acceptance releases the thread's holds on
the other offered times. Each acceptance staged, handed off or found
existing is one line in the owner store (LOG), written under its lock, so
the intake and the hourly check, which start in the same minute, stage
it once: invite_eval scores the staged ones nightly, sched_backtest counts
them, and a later run does not stage the same acceptance again.

Nothing here reads or writes mail. The offer's text stays in the owner
process; the queue entry carries the event, the reason and short notes.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import owner_trust as _owner_trust  # noqa: E402

SOURCE = "sched-acceptance"
LOG = "sched-acceptances.jsonl"
# The bot's store of staged Create-card payloads (owner-private).
BUTTON_PAYLOADS = "button-payloads.json"
GRACE = timedelta(minutes=15)       # a slot that starts sooner than this has passed
MAX_MINUTES = 240
MAX_ASKED = 3
VALIDATE_TIMEOUT_S = 120
NOT_AN_ATTENDEE = re.compile(r"no-?reply|do-?not-?reply|notifications?@|mailer-daemon|postmaster@", re.I)

_MINUTES = re.compile(r"\b(\d{1,3})[- ]?(?:minutes?|mins?)\b", re.I)
_HOURS = re.compile(r"\b(an|one|1|1\.5|two|2)[- ]?hours?\b|\b(half)[- ]an?[- ]hour\b|\b(half)[- ]hour\b", re.I)
_VIDEO = re.compile(r"\b(?:zoom|teams|google meet|meet\.google|webex|video ?call|videoconference|virtual)\b", re.I)
_PHONE = re.compile(r"\b(?:phone|call me|call you|dial in|my cell)\b", re.I)
_IN_PERSON = re.compile(r"\b(?:in[- ]person|in my office|at my office|stop by|come by|swing by|"
                        r"(?:grab|over|for) (?:coffee|lunch))\b", re.I)
_SUBJECT_PREFIX = re.compile(r"^\s*(?:(?:re|fw|fwd|aw|sv)\s*:\s*|\[[^\]]{0,40}\]\s*)+", re.I)
# A reply that takes a time but not plainly: "probably works", "or Thursday
# instead?". The thread decides those.
_HEDGE = re.compile(r"\b(instead|rather|alternatively|probably|tentative(?:ly)?|pencil)\b", re.I)


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ── the user's side ───────────────────────────────────────────────────

def _read_resident(path: Path) -> str | None:
    """A config file in the resident's tree, read with the resident's
    access (the owner takes nothing from that tree on trust)."""
    try:
        import resident_io
        return resident_io.read_text(path)
    except Exception:
        return None


def _json(text: str | None) -> dict:
    try:
        d = json.loads(text) if text else {}
    except ValueError:
        return {}
    return d if isinstance(d, dict) else {}


def context(ea_dir: Path | None = None, reader=None) -> dict:
    """{"addrs", "first", "tz", "default_minutes"}: the user's addresses,
    first name, zone and default meeting length, from the profile and the
    scheduling preferences."""
    ea = Path(ea_dir or os.environ.get("EA_DIR") or _owner_trust.default_ea_dir())
    read = reader or _read_resident
    prof = _json(read(ea / "config" / "user-profile.json"))
    prefs = _json(read(ea / "config" / "scheduling-preferences.json"))
    try:
        import institution
    except ImportError:
        from preprocessor import institution
    # The user's own addresses, as every other lane counts them. A calendar
    # account is not one: the list holds shared and family calendars too,
    # and the person there is someone to invite.
    addrs = institution.owner_addresses(prof)
    try:
        import user_tz
        zone = user_tz.name(ea)
    except Exception:
        zone = "UTC"
    try:
        minutes = int((prefs.get("slot_selection") or {}).get("preferred_duration_minutes") or 0) or None
    except (TypeError, ValueError):
        minutes = None
    name = str(prof.get("name") or "").strip()
    return {"addrs": addrs, "first": name.split()[0] if name else "", "tz": zone, "default_minutes": minutes}


# ── reading the offer and the reply ───────────────────────────────────

def stated_minutes(text: str) -> int | None:
    """The meeting length an offer states ("a 30-minute Zoom", "an hour"),
    or None."""
    found = []
    for m in _MINUTES.finditer(text or ""):
        n = int(m.group(1))
        if 10 <= n <= MAX_MINUTES:
            found.append((m.start(), n))
    for m in _HOURS.finditer(text or ""):
        word = (m.group(1) or "").lower()
        n = 30 if (m.group(2) or m.group(3)) else {"an": 60, "one": 60, "1": 60, "1.5": 90, "two": 120, "2": 120}[word]
        found.append((m.start(), n))
    return min(found)[1] if found else None


def meeting_mode(offer_text: str, reply_text: str) -> tuple[bool, str]:
    """(online, note): an online meeting unless the reply asks for a phone
    call or either says in person, with no video platform named."""
    video = bool(_VIDEO.search(offer_text or "") or _VIDEO.search(reply_text or ""))
    if _PHONE.search(reply_text or "") and not _VIDEO.search(reply_text or ""):
        return False, "They asked for a phone call, so the invite has no video link."
    if not video and (_IN_PERSON.search(offer_text or "") or _IN_PERSON.search(reply_text or "")):
        return False, "The thread says in person, so the invite has no video link."
    return True, ""


def subject_line(subject: str, *, first: str = "", their_name: str = "") -> str:
    s = _SUBJECT_PREFIX.sub("", " ".join(str(subject or "").split())).strip()
    if s:
        return s[:120]
    theirs = (their_name or "").split()[0] if their_name else ""
    if first and theirs:
        return f"{first} / {theirs}"
    return "Meeting"


def invitees(*, sender: str, offer_to: list, user: set) -> list[str]:
    """Who the invite goes to (skills/scheduling-rules.md, who is invited):
    the one who accepted and the people the user's offer went to, at the
    addresses the thread shows. Nobody only CC'd, never the user, never a
    no-reply address."""
    skip = {a.lower() for a in user}
    out: list[str] = []
    for a in [sender] + list(offer_to or []):
        a = str(a or "").strip().lower()
        if a and "@" in a and a not in skip and not NOT_AN_ATTENDEE.search(a) and a not in out:
            out.append(a)
    return out


def _dt(s) -> datetime | None:
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return d


def _label(start: datetime, end: datetime, zone: str) -> str:
    try:
        import sched_render
        return sched_render.option_label(start, end, zone)
    except Exception:
        return start.strftime("%a %b %-d, %-I:%M %p")


def _not_plain(offer: dict, reply: dict, user: set) -> str:
    """Why the reply is not one plain yes from someone the offer asked, or ''."""
    text = reply.get("text") or ""
    asked = [a for a in (offer.get("to") or []) if a not in user]
    if asked and str(reply.get("from") or "").lower() not in asked:
        return "They were not among the people the offer went to."
    if len(asked) > MAX_ASKED:
        return f"The offer went to {len(asked)} people, and one has answered."
    hedge = _HEDGE.search(text)
    if hedge:
        return f'Their reply is not a plain yes ("{hedge.group(1).lower()}").'
    if _they_send(text):
        return "Their reply says they send the invite."
    return ""


# The parts of a message that only says yes (only_yes). "@" stands for the
# window they named.
_CLOCK = r"(\d{1,2})(?::(\d{2}))?\s*(?:[ap]\.?m\b\.?)?"
_RANGE = re.compile(_CLOCK + r"\s*(?:-|to|until|and)\s*" + _CLOCK + r"(?:\s*\b([A-Z]{2,4})\b)?", re.I)
_WEEKDAY = re.compile(r"\b(mon|tue|wed|thu|fri|sat|sun)(?:day|s|sday|nesday|rs|rsday|urday)?\b\.?", re.I)
_MONTH_DAY = re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b"
                        r"(?:,?\s*(20\d\d)\b)?", re.I)
_LINK = r"(?:any ?time|on|from|between|the)"
_WHEN = re.compile(rf"(?:\b{_LINK}\b[\s,]*)*@(?:[\s,]*(?:\b{_LINK}\b[\s,]*)*@)*", re.I)
_NAME = r"(?-i:[A-Z])[\w'-]+"
_GOOD = r"(?:good|great|perfect|fine|ok|okay)"
_YES_PART = re.compile(
    rf"(?:yes |yes that |that |this |it |any ?time |@ )?"
    rf"(?:works?(?: well| great| fine| perfectly)?|(?:is|sounds) {_GOOD})"
    rf"(?: (?:for|with|to) me)?|(?:i am|i'm) (?:free|available|open) @|i can (?:do|make) @|let's do @|yes @|@", re.I)
_POLITE_PART = re.compile(
    rf"(?:hi|hello|hey|dear|good (?:morning|afternoon|evening))(?: {_NAME}){{0,3}}"
    rf"|(?:many )?(?:thanks|thank you)(?: so much| very much| again)?(?: {_NAME})?"
    rf"|yes|sure|{_GOOD}|any ?time|see you then|(?:talk|speak) (?:to you )?(?:then|soon)"
    r"|(?:i )?look(?:ing)? forward(?: to (?:it|meeting|talking|speaking)(?: with)?(?: you)?)?"
    r"|(?:all )?best|best wishes|(?:best |kind |warm )?regards|cheers|sincerely|get outlook for (?:ios|android)", re.I)


def only_yes(text: str, probe: dict, names=()) -> bool:
    """The message takes the window (`probe`) and says nothing else: every
    part of it is a greeting, thanks, a yes, a closing or a name, and the
    day and the hours it names are the window's. One word more (a
    condition, a request, a second time, a job title) makes it False."""
    if _dt(probe.get("start")) is None or _dt(probe.get("end")) is None or "@" in str(text or ""):
        return False
    text = _marked(text, probe, 1)  # a second day or a second time stays, and fails
    known = {w.lower() for w in list(names or ()) + [str(probe.get("first") or "")] if w}
    yes = False
    for part in re.split(r"[\n.,;:!()]+|\s-+\s", text):
        part = " ".join(part.split())
        if not part or _POLITE_PART.fullmatch(part):
            continue
        if _YES_PART.fullmatch(part):
            yes = True
        elif not all(w.lower() in known or re.fullmatch(r"[A-Z]", w) for w in part.split()):
            return False
    return yes


def _marked(text: str, probe: dict, count: int = 0) -> str:
    """`text` with the window's own day, date and hours as "@", each taken
    out `count` times (0: wherever it stands). Another day or other hours
    stay as they are."""
    start, end = _dt(probe["start"]), _dt(probe["end"])
    zone = start.astimezone(ZoneInfo(probe.get("timezone") or "UTC")).strftime("%Z")
    zones = {"", zone, zone[:1] + "T", zone[:1] + "ST", zone[:1] + "DT"}

    def hours(m) -> str:
        said = [(int(m.group(i)) % 12, int(m.group(i + 1) or 0)) for i in (1, 3)]
        theirs = said == [(d.hour % 12, d.minute) for d in (start, end)] and (m.group(5) or "").upper() in zones
        return "@" if theirs else m.group(0)

    def weekday(m) -> str:
        return "@" if m.group(1).lower() == start.strftime("%a").lower() else m.group(0)

    def date(m) -> str:
        return "@" if (m.group(1).lower(), int(m.group(2)), m.group(3) or str(start.year)) == \
            (start.strftime("%b").lower(), start.day, str(start.year)) else m.group(0)

    for a, b in (("\u2019", "'"), ("\u2013", "-"), ("\u2014", " - "), ("\xa0", " ")):
        text = text.replace(a, b)
    # One blank and no empty line between words: a long run of them is slow to match.
    text = "\n".join(" ".join(line.split()) for line in text.split("\n") if line.strip())
    text = re.sub(r"\b(Dr|Prof|Mr|Ms|Mrs)\.", r"\1", text)
    text = _MONTH_DAY.sub(date, text, count=count)
    text = _WEEKDAY.sub(weekday, text, count=count)
    return _WHEN.sub("@ ", _RANGE.sub(hours, text, count=count))


# A message that says yes and no more, read by its words (plain_yes): each
# of them is one of these. One that is not (a name, a number, "after",
# "but", "afternoon", "bring") may set a limit or ask for something.
_PLAIN = frozenset("""
    a absolutely again all also always am and any anytime are at available awesome back be best both call can
    catch catching chat confirm confirmed confirming connect connecting day definitely discuss do each email
    everyone everything excellent fantastic fine for forward free getting glad go going good got great happy have
    hear hearing hello hey hi i i'd i'll i'm ideal in is it it's just let let's like look looking looks lovely make
    many me meet meeting message much my next note of offer offering ok okay on once one open options our perfect
    perfectly please quick really reply schedule see seeing sending slot so soon sound sounds speak
    speaking suit suits super sure take talk talking thank thanks that that's the then there these this time times
    to today together tomorrow totally us very we we'd we'll we're week weekend well will window with wonderful
    work working works would yeah yep yes you you're your
""".split())
_GREETING = re.compile(rf"\A\s*(?:hi|hello|hey|dear|good (?:morning|afternoon|evening))\b"
                       rf"(?: (?:there|all|both)| {_NAME}){{0,3}}", re.I)
_TITLED = re.compile(rf"\b(?:dr|prof|professor|mr|ms|mrs) {_NAME}", re.I)
_CLOSING = (r"(?:all (?:the |my )?)?best(?: wishes| regards)?|(?:best |kind |kindest |warm |warmest |with )?regards"
            r"|cheers|sincerely(?: yours)?|yours(?: sincerely| truly)?|take care|--+")
_THANKS = r"(?:many )?(?:thanks|thank you)(?: again| so much| very much)?"
_AT_START = r"(?:\A|\n|(?<=[.!,])\s)\s*"
_SIGNED = re.compile(rf"{_AT_START}(?:(?:{_CLOSING})\s*[,.!]*\s*(?:\n|\Z|(?={_NAME}))"
                     rf"|(?:{_THANKS})\s*[,.!]*\s*\n\s*(?={_NAME}(?: {_NAME}){{0,2}}\s*(?:\n|\Z)))"
                     r"|\bget outlook for (?:ios|android)", re.I)
# What a line under the signature says when it is no signature.
_ADDED = re.compile(r"\?|\bp\.?\s?s\b|\bprefer|\b(?:after|before|until|between)\s+(?:\d|noon)"
                    r"|\d:\d\d|\d\s?[ap]\.?m\b|(?-i:\bI\b)"
                    r"|\b(?:morning|afternoon|evening|earlier|later|instead)\b", re.I)
_URL = re.compile(r"\bhttps?://\S+|\bwww\.\S+", re.I)


def plain_yes(text: str, probe: dict, names=()) -> bool:
    """The message takes the window (`probe`) or its day and no word of it
    says more, so the invite can be offered at the window's start. Wider
    than only_yes, which is the proof that drops an answer: here a wrong
    yes costs a card that says no start was named. A greeting, a closing
    and the signature under it do not count."""
    start = _dt(probe["start"])
    text = _GREETING.sub(" ", _marked(text, probe))
    known = [w for w in names or () if len(w) > 1]
    cuts = [m for m in (_SIGNED.search(text), known and re.search(
        rf"(?:\n|(?<=[.!,])\s|\s-)\s*(?:{'|'.join(map(re.escape, known))})\b(?! +[a-z])", text)) if m]
    if cuts:
        cut = min(cuts, key=lambda m: m.start())
        if _ADDED.search(_URL.sub(" ", text[cut.end():])):
            return False
        text = text[:cut.start()]
    if "?" in text:
        return False
    text = _TITLED.sub(" ", text)
    text = re.sub(rf"\b0?{start.month}/0?{start.day}\b|\b{start.day}(?:st|nd|rd|th)\b", " ", text)
    text = re.sub(rf"(?<![\d:]){start.hour % 12 or 12}(?::{start.minute:02d})?\s*(?:[ap]\.?m\b\.?)?\s*"
                  r"(?=(?:window|slot|block)\b)", " ", text, flags=re.I)
    words = re.findall(r"[^\W_][\w'/:]*|@", text.lower())
    ours = {w.lower() for w in known + [str(probe.get("first") or "")]} | {"@", "block"}
    return bool(words) and all(w in _PLAIN or w in ours or re.fullmatch(r"[a-z]", w) for w in words)


# A clock that limits the start or names a window by it, and so names no
# start: "after 1 PM", "from 1", "the 1:00 PM window", "1 PM or later".
_ANY_TIME = r"(?:\d{1,2}(?::\d{2})?(?:\s*[ap]\.?\s?m\b\.?)?|noon\b)"
_LIMITED = re.compile(rf"\b(?:after|before|from|between|until|till|past|since|by|than|not|starting)\s+"
                      rf"(?:(?:at|about|around|the)\s+)*{_ANY_TIME}"
                      rf"|(?<![\d:]){_ANY_TIME}\s*(?:window|slot|block|onwards?|or)\b", re.I)


def names_start(text: str, probe: dict) -> bool:
    """The message names the window's first minute as the start ("Tuesday
    at 1 PM", "1:00-1:30"), not as a limit or as the window's name."""
    import invite_offer
    start = _dt(probe["start"])
    hour, minute = start.hour % 12, start.minute
    text = _marked(text, probe)
    for m in _RANGE.finditer(text):
        first, last = ((int(m.group(i)) % 12) * 60 + int(m.group(i + 1) or 0) for i in (1, 3))
        if first == hour * 60 + minute and (last - first) % 720 == probe["minutes"]:
            return True
    text = _LIMITED.sub(" ", _RANGE.sub(" ", text))
    other = "p" if start.hour < 12 else "a"
    bare = re.compile(rf"(?<![\d:]){hour or 12}:{minute:02d}\b(?!\s*{other}\.?\s?m)", re.I)
    return any(invite_offer._says_clock(c, start) or bare.search(c)
               for c in invite_offer._clauses(text) if not invite_offer._not_free(c))


def open_start(probe: dict) -> dict:
    """A plan's `event`, `window` and `why` when they took a window (its
    probe) and left the start open: the scheduling thread finds it."""
    label = _label(_dt(probe["start"]), _dt(probe["end"]), probe.get("timezone") or "UTC")
    return {"event": None, "window": label,
            "why": f"They took the {label} window, and the meeting is {probe['minutes']} minutes. The start is open."}


def build_event(slot: dict, *, offer: dict, reply: dict, ctx: dict, conversation_id: str = "",
                now: datetime | None = None) -> dict:
    """{"event": {...} | None, "why": "", "notes": [...], "when": "", "minutes": n}.
    With a window longer than the meeting taken and no start named
    (names_start), also `probe`: the window, for quiet_existing to look in.
    They named its hours, or said more than the yes to its day ("Tuesday
    afternoon works"): no event but `window`, its label for the thread,
    which finds the start. A plain yes to its day (plain_yes): the event at
    the window's first minute, with a note that says so.

    `slot` is the accepted slot (sched_thread_state: start, end, named_end,
    window). `offer` is the user's offer (offer_of: subject, to, cc,
    text); `reply` the acceptance (from, from_name, to, cc, subject,
    text). `ctx` is context()."""
    tz = ZoneInfo(ctx.get("tz") or "UTC")
    out: dict = {"event": None, "why": "", "notes": [], "when": "", "minutes": 0}
    start = _dt(slot.get("start"))
    if start is None:
        out["why"] = "The accepted time could not be read."
        return out
    start = (start if start.tzinfo else start.replace(tzinfo=tz)).astimezone(tz)
    window = slot.get("window") or {}
    named_end = _dt(slot.get("end")) if slot.get("named_end") else None
    offered_end = _dt(window.get("end")) if window.get("end") else None
    stated = stated_minutes(offer.get("text") or "")
    user = set(ctx.get("addrs") or set()) | ({offer["from"]} if offer.get("from") else set())
    sender = str(reply.get("from") or "").lower()

    def window_of(last: datetime) -> dict:
        """The probe of the window from `start`, which is longer than the meeting."""
        return {"window": True, "start": start.isoformat(), "end": last.isoformat(), "minutes": stated,
                "attendees": sender, "asked": invitees(sender=sender, offer_to=offer.get("to") or [], user=user),
                "conversation_id": conversation_id, "timezone": ctx.get("tz") or "UTC", "first": ctx.get("first") or ""}

    day_only = None  # the probe of a window they took by its day, with no start named
    if named_end is not None:
        named_end = named_end.astimezone(tz)
        length = int((named_end - start).total_seconds() // 60)
        if stated and length > stated:
            probe = window_of(named_end)
            out.update(open_start(probe))
            if not _not_plain(offer, reply, user):
                out["probe"] = probe
            return out
        end = named_end
    elif offered_end is not None:
        offered_end = offered_end.astimezone(tz)
        length = int((offered_end - start).total_seconds() // 60)
        end = start + timedelta(minutes=stated) if stated and length > stated else offered_end
        if window.get("limited") and end == offered_end:
            out["why"] = "They limited the start, and the time you offered is as long as the meeting."
            return out
        said, taken = reply.get("text") or "", window_of(offered_end)
        # A day alone gives the window's first minute too, in their words
        # as in a record of them: only their words tell the two apart.
        if end < offered_end and _dt(window.get("start")) == start and not names_start(said, taken):
            day_only = taken
            if not plain_yes(said, day_only, _names(reply)) and not _not_plain(offer, reply, user):
                out.update(open_start(day_only), probe=day_only)
                return out
    else:
        minutes = stated or ctx.get("default_minutes")
        if not minutes:
            out["why"] = "The offer gives no length for the meeting, and no default length is set."
            return out
        end = start + timedelta(minutes=int(minutes))
    minutes = int((end - start).total_seconds() // 60)
    if minutes <= 0 or minutes > MAX_MINUTES:
        out["why"] = f"The accepted slot is {minutes} minutes long."
        return out
    now = now or _now()
    when = _label(start, end, ctx.get("tz") or "UTC")
    out.update(when=when, minutes=minutes)
    if start < now + GRACE:
        out["why"] = f"The accepted time, {when}, has passed."
        return out
    out["why"] = _not_plain(offer, reply, user)
    if out["why"]:
        return out
    required = invitees(sender=sender, offer_to=offer.get("to") or [], user=user)
    if not required:
        out["why"] = "No one is left to invite."
        return out
    online, note = meeting_mode(offer.get("text") or "", reply.get("text") or "")
    if note:
        out["notes"].append(note)
    event = {"subject": subject_line(reply.get("subject") or offer.get("subject") or "",
                                     first=ctx.get("first") or "", their_name=reply.get("from_name") or ""),
             "start": start.isoformat(), "end": end.isoformat(),
             "attendees": ",".join(required), "online": online,
             "timezone": ctx.get("tz") or "UTC", "conversation_id": conversation_id, "source": SOURCE}
    out["event"] = event
    if day_only:
        out["probe"] = day_only
        out["notes"].append("They named no start time, so the invite is at the start of the window: "
                            f"{_label(start, offered_end, ctx.get('tz') or 'UTC')}.")
    return out


def _they_send(text: str) -> bool:
    """Their reply says they send the invite or the meeting link
    (invite_offer's reading of their message)."""
    try:
        import invite_offer
        return bool(invite_offer._THEY_SEND.search(text or ""))
    except Exception:
        return False


# ── the calendar check and the stage ──────────────────────────────────

def run_engine(argv: list[str]) -> tuple[int, str, str]:
    """scheduling_engine as this process (the owner reads its own
    calendars). Tests replace this."""
    try:
        p = subprocess.run([sys.executable, str(Path(__file__).resolve().parent / "scheduling_engine.py")] + argv,
                           capture_output=True, text=True, timeout=VALIDATE_TIMEOUT_S, stdin=subprocess.DEVNULL)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return -1, "", "timed out"
    except OSError as e:
        return -1, "", str(e)


def _parse_json(out: str):
    i = (out or "").find("{")
    if i < 0:
        return None
    try:
        return json.loads(out[i:])
    except ValueError:
        return None


def _invitees(event: dict) -> list[str]:
    return [a.strip() for f in ("attendees", "optional_attendees")
            for a in str(event.get(f) or "").split(",") if a.strip()]


def validate(event: dict, runner=None, ignore=()) -> dict:
    """{"conflicts": [subjects], "blocked": [subjects the invitees' request
    may not take, with why], "holds": [subjects of EA holds], "held":
    [subjects of holds for another open offer], "theirs": [subjects of
    events an invitee is on already], "fetch_errors": bool, "checked":
    bool} for the event's slot on the user's own calendars. `ignore` are
    the thread's own holds, which are the slot kept for it."""
    runner = runner or run_engine
    start, end = _dt(event.get("start")), _dt(event.get("end"))
    minutes = int((end - start).total_seconds() // 60) if start and end else 30
    argv = ["validate-draft", "--times", json.dumps([event.get("start")]), "--duration", str(minutes)]
    if _invitees(event):
        argv += ["--recipients", ",".join(_invitees(event))]
    for eid in ignore or ():
        argv += ["--ignore-event", eid]
    rc, out, _err = runner(argv)
    parsed = _parse_json(out)
    if not isinstance(parsed, dict) or "issues" not in parsed:
        return {"conflicts": [], "blocked": [], "holds": [], "held": [], "theirs": [], "fetch_errors": False,
                "checked": False}
    conflicts, blocked, holds, held, theirs = [], [], [], [], []
    for i in parsed.get("issues") or []:
        if isinstance(i, dict) and i.get("type") == "conflict":
            subj = str(i.get("conflict_with") or "an event")
            if subj not in conflicts:
                conflicts.append(subj)
            if i.get("protected") and subj not in [b for b, _w in blocked]:
                blocked.append((subj, str(i["protected"])))
            if i.get("level") == "hold" and subj not in holds:
                holds.append(subj)
            if i.get("held_for_offer") and subj not in held:
                held.append(subj)
            if i.get("theirs") and subj not in theirs:
                theirs.append(subj)
    return {"conflicts": conflicts, "blocked": blocked, "holds": holds, "held": held, "theirs": theirs,
            "fetch_errors": bool(parsed.get("calendar_fetch_errors")), "checked": True}


def _offer_holds():
    try:
        import offer_holds
    except ModuleNotFoundError:
        from preprocessor import offer_holds
    return offer_holds


def _thread_holds(holds, conversation_id: str) -> list[str]:
    try:
        return list(holds.hold_ids(conversation_id))
    except Exception as e:
        print(f"  offer holds not read: {e}", file=sys.stderr)
        return []


def same_meeting(conflict: str, event: dict, names: list[str]) -> bool:
    """An overlapping event that is this meeting already: the same title,
    or a title that names the other person."""
    c = (conflict or "").strip().lower()
    if not c:
        return False
    if c == str(event.get("subject") or "").strip().lower():
        return True
    return any(len(n) >= 3 and re.search(r"(?<![a-z])" + re.escape(n.lower()) + r"(?![a-z])", c) for n in names)


def _key(item: dict) -> str:
    return f"{item.get('conversation_id') or ''}|{str(item.get('received') or '')[:16]}"


def _store_read() -> list[dict]:
    try:
        import remote_llm
        return remote_llm.read(LOG)
    except Exception:
        return []


def _store_append(rec: dict) -> None:
    try:
        import remote_llm
        remote_llm.append(LOG, rec)
    except Exception as e:
        print(f"  acceptance log not written: {e}", file=sys.stderr)


def seen(item: dict, records: list[dict] | None = None) -> bool:
    """True when this acceptance was staged or handed off before (the same
    conversation and minute, or the same message)."""
    recs = _store_read() if records is None else records
    key, mid = _key(item), item.get("message_id") or ""
    return any(r.get("key") == key or (mid and r.get("message_id") == mid) for r in recs)


@contextlib.contextmanager
def _claim(record: bool):
    """The log as it stands, read under the log's lock while the block
    runs: the intake and the hourly scheduling check start in the same
    minute, and each stages an acceptance only when the other has not."""
    if not record:
        yield None
        return
    fd = None
    try:
        import remote_llm
        fd = os.open(remote_llm.store_dir() / (LOG + ".lock"),
                     os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
    except Exception as e:
        print(f"  acceptance lock not taken: {e}", file=sys.stderr)
    try:
        yield _store_read()
    finally:
        if fd is not None:
            os.close(fd)


def waiting_invites() -> list[dict]:
    """The events of the Create cards that wait for a tap: the bot's store
    of staged payloads in the owner-private directory. [] when unread."""
    try:
        import owner_trust
        data = json.loads(owner_trust.read_owner_file(owner_trust.private_dir() / BUTTON_PAYLOADS))
    except Exception:
        return []
    out = []
    for v in (data.values() if isinstance(data, dict) else []):
        p = v.get("payload") if isinstance(v, dict) else None
        if isinstance(p, dict) and p.get("start"):
            out.append(p)
    return out


def _live_offers() -> dict:
    try:
        import invite_offer
        return invite_offer.load()
    except Exception:
        return {}


def existing(event: dict, *, names=(), staged=None, log=None, offers=None, read=None) -> str:
    """Why this invite needs no card, or '': a Create card for that time
    and one of its people waits, this thread's invite for that time was
    staged before, a sent reply's card offers it, or the meeting is on the
    calendar, shown busy, tentative or free (never an EA hold, which gives
    way to the invite): invite_offer.exists. `staged` defaults to the
    waiting cards (waiting_invites), `offers` to the Send cards' offers,
    `read` to one read of every calendar of the owner's
    (calendar_people.between)."""
    try:
        import invite_offer
    except Exception:
        return ""
    there = invite_offer.exists(event, names=names, staged=waiting_invites() if staged is None else staged,
                                acceptances=log or [], offers=_live_offers() if offers is None else offers,
                                read=read)
    return (there[:1].upper() + there[1:]) if there else ""


def _names(it: dict) -> list[str]:
    return [w for w in str(it.get("from_name") or "").replace(",", " ").split() if w]


def quiet_existing(items: list[dict], *, staged=None, read=None, offers=None,
                   now: datetime | None = None, whole=None) -> list[dict]:
    """The items less the acceptances whose invite exists or waits already
    (existing()): code has nothing to stage, the meeting is set, and no
    thread opens for it. Each one is logged once with status "exists", so
    a later run drops it with no calendar read. It runs before the
    scheduling register, so such a reply gets no row of its own.

    A window they took is looked in when `whole`, which gives a message's
    whole own words by its id, shows nothing but the yes (only_yes); a
    preview may be cut before their question. No `whole`, no look. With
    more than a yes in it (plain_yes), or with the meeting in the window
    already, the invite planned at the window's start gives way to the
    thread that finds the start or the meeting (open_start)."""
    now = now or _now()
    out = []
    for it in items or []:
        acc = it.get("acceptance")
        event = acc.get("event") if isinstance(acc, dict) else None
        probe = acc.get("probe") if isinstance(acc, dict) and whole else None
        if not event and not probe:
            out.append(it)
            continue
        with _claim(True) as log:
            log = log or []
            key, mid = _key(it), it.get("message_id") or ""
            mine = [r for r in log if r.get("key") == key or (mid and r.get("message_id") == mid)]
            if mine:
                if not any(r.get("status") == "exists" for r in mine):
                    out.append(it)  # staged or handed off before: the register knows it
                continue
            there = ""
            if event:
                there = existing(event, names=_names(it), staged=staged, log=log, offers=offers, read=read)
            words = whole(mid) if probe and not there else ""
            if words and only_yes(words, probe, _names(it)):
                # An invite that was there when they wrote may be what they
                # answer, and a card staged before may have been dropped (no log).
                there = existing(dict(probe, since=it.get("received") or ""), staged=staged, offers=offers, read=read)
            elif words and event and (not plain_yes(words, probe, _names(it)) or existing(
                    dict(probe, since=it.get("received") or ""), staged=staged, offers=offers, read=read)):
                it = dict(it, acceptance=dict(acc, **open_start(probe)))
            if not there:
                out.append(it)
                continue
            _store_append({"ts": now.isoformat(), "key": key, "message_id": mid,
                           "conversation_id": it.get("conversation_id") or "",
                           "received": it.get("received") or "", "sender": it.get("from") or "",
                           "kept": bool(it.get("kept")), "source": SOURCE, "status": "exists", "why": there,
                           "start": (event or probe).get("start") or ""})
    return out


def stage(items: list[dict], *, runner=None, set_last_action=None, now: datetime | None = None,
          record: bool = True, holds=None, staged=None, read=None, offers=None) -> list[dict]:
    """Stage the invite for each item whose `acceptance` carries an event;
    give the others their `handoff` reason. Returns the items to queue: a
    kept item that ends without an event is dropped, since no model may
    read it, and so is one another run staged or handed off meanwhile.
    Each item leaves with `staged_event`, `stage_when` and `stage_notes`,
    or with `handoff`; its `acceptance` is removed. `staged`, `read` and
    `offers` are existing()'s; `runner` is validate()'s."""
    now = now or _now()
    if set_last_action is None:
        def set_last_action(row_id: str, text: str) -> None:
            try:
                import ledger
                ledger.set_last_action(row_id, text)
            except Exception as e:
                print(f"  ledger row {row_id} not updated: {e}", file=sys.stderr)
    out = []
    for it in items or []:
        acc = it.pop("acceptance", None)
        if not isinstance(acc, dict):
            out.append(it)
            continue
        with _claim(record) as log:
            if log is not None and seen(it, log):
                continue
            got = _stage_one(it, acc, log=log, runner=runner, set_last_action=set_last_action, now=now,
                             record=record, holds=holds, staged=staged, read=read, offers=offers)
        if got is not None:
            out.append(got)
    return out


def _stage_one(it: dict, acc: dict, *, log, runner, set_last_action, now: datetime, record: bool, holds,
               staged, read, offers) -> dict | None:
    base = {"ts": now.isoformat(), "key": _key(it), "message_id": it.get("message_id") or "",
            "conversation_id": it.get("conversation_id") or "", "received": it.get("received") or "",
            "sender": it.get("from") or "", "kept": bool(it.get("kept")), "source": SOURCE}
    event = acc.get("event")
    why = acc.get("why") or ""
    notes = list(acc.get("notes") or [])
    check: dict = {}
    conv = it.get("conversation_id") or ""
    if event:
        holds = holds or _offer_holds()
        names = _names(it)
        there = existing(event, names=names, staged=staged, log=log, offers=offers, read=read)
        if there:
            # It came to exist since quiet_existing looked: nothing to
            # stage and no thread; the row says why, less the event's title:
            # a model reads the row, and no calendar's words go to one.
            row_id = it.get("row_id") or ""
            if row_id:
                set_last_action(row_id, f"{now.date().isoformat()}: they took {acc.get('when') or 'a time'}; "
                                        f"no invite staged: {there.partition(' (')[0].rstrip('.')}.")
            if record:
                _store_append(dict(base, status="exists", why=there, start=event.get("start") or ""))
            return None
        check = validate(event, runner, ignore=_thread_holds(holds, conv))
        # An EA hold is the slot kept for a meeting, never the meeting; an
        # event an invitee is on is their meeting.
        same = [c for c in check.get("conflicts", [])
                if c not in check.get("holds", []) and (c in check.get("theirs", []) or same_meeting(c, event, names))]
        when = acc.get("when") or "The accepted time"
        if same:
            why = f"A meeting at that time is already on your calendar: {same[0]}."
            event = None
        elif check.get("blocked"):
            subj, level = check["blocked"][0]
            why = (f"{when} is no longer free: it now overlaps {subj} on your calendar ({level}), "
                   "which someone outside the institution does not get unless you say so.")
            event = None
        elif check["conflicts"]:
            # Whoever took it: a reply never confirms a time that is taken.
            subj = check["conflicts"][0]
            held = " (on hold for an open offer)" if subj in check.get("held", []) else ""
            why = f"{when} is no longer free: it now overlaps {subj} on your calendar{held}."
            event = None
        else:
            if check["fetch_errors"]:
                notes.append("A calendar could not be read, so conflicts are not fully checked.")
            elif not check["checked"]:
                notes.append("The calendar check did not run.")
    if event:
        import accounts
        cannot = accounts.calendar_write_refusal(owner=True)
        if cannot:
            free = "It is free. " if check.get("checked") and not check.get("fetch_errors") else (
                "I could not check that it is free. ")
            why = f"They took {acc.get('when') or 'a time'}. {free}{cannot}"
            event = None
            if it.get("kept") and it.get("row_id"):  # no thread opens for a kept item
                set_last_action(it["row_id"], f"{now.date().isoformat()}: {why}")
    if event:
        # The other side picked this time: the thread's holds on the
        # other times go; this one stays until its invite exists.
        try:
            holds.release(conv, keep_start=event["start"], keep_end=event["end"],
                          why="the other side picked a time")
        except Exception as e:
            print(f"  offer holds not released: {e}", file=sys.stderr)
        row_id = it.get("row_id") or ""
        event = dict(event, ledger_id=row_id)
        it.update(staged_event=event, stage_when=acc.get("when") or "", stage_notes=notes)
        if row_id:
            set_last_action(row_id, f"{now.date().isoformat()}: the invite for {acc.get('when') or event['start']}"
                                    " is staged from their acceptance and waits for your Create.")
        if record:
            _store_append(dict(base, status="staged", event=event, minutes=acc.get("minutes") or 0,
                               conflicts=check.get("conflicts") or [], notes=notes))
        return it
    if record:
        _store_append(dict(base, status="handoff", why=why))
    if it.get("kept"):
        if (acc.get("window") or acc.get("answer")) and it.get("row_id"):  # no thread opens for it: the row says what is open
            set_last_action(it["row_id"], f"{now.date().isoformat()}: {why}")
        return None
    it["handoff"] = why
    if acc.get("window"):
        it["window"] = acc["window"]
    return it


# ── a whole thread (the backtest's replay, the eval) ──────────────────

def from_thread(messages: list[dict], ctx: dict, *, conversation_id: str = "",
                now: datetime | None = None) -> dict:
    """The thread-state reading of one thread and, for an acceptance, the
    event code would stage: {"state", "accepted", "event", "why", "notes",
    "when", "inbound_at"}. `now` defaults to the reply's own time, so a
    replay judges the time as it stood then."""
    import sched_thread_state as st
    tz = ZoneInfo(ctx.get("tz") or "UTC")
    a = st.analyze(messages, ctx.get("addrs") or set(), tz=tz)
    out = {"state": a["state"], "accepted": a.get("accepted"), "event": None, "why": "", "notes": [],
           "when": "", "inbound_at": a.get("inbound_at") or ""}
    if a["state"] != "accepted":
        return out
    msgs = st.thread_order(messages)
    om, rm = msgs[a["offer_index"]], msgs[a["inbound_index"]]
    offer = st.offer_of(om, a["offered"])
    reply = {"from": st._addr(rm), "from_name": st._name(rm), "to": st.addrs(rm, "to"), "cc": st.addrs(rm, "cc"),
             "subject": str(rm.get("subject") or ""), "text": st._text(rm)}
    at = now or _dt(a.get("inbound_at")) or _now()
    plan = build_event(a["accepted"], offer=offer, reply=reply, ctx=ctx, conversation_id=conversation_id, now=at)
    out.update(event=plan["event"], why=plan["why"], notes=plan["notes"], when=plan["when"])
    return out
