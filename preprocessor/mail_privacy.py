#!/usr/bin/env python3
"""Mail privacy (experimental): per-message extraction on the remote LLM,
the calendar shim, and the measurements of the shadow run
(docs/remote-llm.md).

The question the shadow run answers: if Claude saw extracted fields and
stubs instead of raw mail, what would it lose? Nothing here changes what
the Claude lanes see or do. Every verb records and measures.

Verbs (owner process). tick, backfill, shadow-briefing and claude-sample
do nothing while the `mail` switch in remote-llm.json is off; report,
final-report, status and purge read what is stored.

    tick                 extract mail received since the last tick (owner cron)
    backfill --days N    the same over the last N days
    shadow-briefing      build the reduced briefing beside the real one and
                         record what shrank
    claude-sample        run one briefing prompt on the real and on the
                         reduced briefing (Read only, nothing posted), store
                         both and a judge's comparison
    report [--post]      the numbers so far (counts only); --post sends them to
                         the health channel, and from shadow_until on it also
                         writes the final report
    final-report         the full report and the grading sheets (private)
    status               switch, counts, last tick
    redo-withheld        re-extract the messages an earlier version held back
    sync-briefs          write a thread brief onto every open ledger row with a
                         conversation id (the tick does this too, when mail is
                         enforced)
    sync-kept-rows       a ledger row for every message kept on the machine
                         (level local) that asks for something (subject, the
                         remote model's summary, ask and deadline; no text),
                         closed from the thread's records (the tick does this
                         too, when mail is enforced)
    brief --conversation-id <id>
                         print one thread's brief from the store
    purge                delete everything this experiment stored

Per message, `tick` sends the new text of the message (quoted history
cut, 8000 chars) to the remote model, which returns a record in a fixed
schema: sensitivity and its kind, whether a reply is needed, the ask, the
deadline, scheduling content, people and their roles, tone flags, the
Outlook state and domain tags, a summary. Every message goes to the remote
model. Each record also carries its keep level (privacy_rules.py): how
much of it a hosted model, Claude, Codex or any other, may see. `local`
(a participant on the keep_from_frontier list, or applicant mail the user
has not engaged with), `facts` (FACT_FIELDS only), `summary` (the remote
model's record, never the text) or `full`. The record stores the facts
the level comes from (keep_facts) and the reason (`keep_from_frontier`,
read under its old name `keep_from_anthropic` too); every reader asks
level_of(), which decides again with the rules and the engagement of now.
The facts come from the whole text, the quoted history included; a reader
that holds a message's text takes the closer of the record's decision and
the text's (text_decision()).

The mediator calls `note_release()` after each mail read it serves, so the
report can say how often a chat turn read a thread the shadow classed
confidential or kept, by level and by the model that read it. In the
`enforce` mode its `release_precheck()` and `release_filter()` keep local
threads from the cron lanes, hand every lane the level's view of a kept
message, and refuse the files of kept mail to every lane; in the `ghost`
mode `release_filter()` also seals
each read on the side and records both for the ghost week
(ghost_week.py); in the `sealed` mode it hands every lane
`seal_output()`: the remote model's record of each message in place of
its text. `thread_brief()` composes one thread's records into
the brief `sync_briefs()` writes onto the ledger row, so a Claude session
can act on an item from `ledger.py get` alone.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import random
import re
import sqlite3
import struct
import subprocess
import sys
import threading
import time
import zlib
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import address_lines  # noqa: E402
import admissions_filter  # noqa: E402
import owner_trust as _owner_trust  # noqa: E402
import packs as _packs  # noqa: E402
import model_routing as _routing  # noqa: E402
import own_mail  # noqa: E402
import remote_llm  # noqa: E402
import role_vocabulary as _vocab  # noqa: E402
import claude_cli  # noqa: E402
import privacy_rules  # noqa: E402

EA_DIR = _owner_trust.ea_dir()
EA_BOT_HOME = _owner_trust.resident_home("ea-bot")
REPO = Path(__file__).resolve().parent.parent

STATE_FILE = "mail-state.json"
EXTRACTIONS = "extractions.jsonl"
RELEASES = "releases.jsonl"
BRIEFINGS = "briefing-shadow.jsonl"
SAMPLES = "samples.jsonl"

TICK_OVERLAP = timedelta(minutes=10)
FIRST_LOOKBACK = timedelta(hours=1)
TICK_CAP = 40
# An answer that cannot be used costs a message one of RETRY_LIMIT attempts.
# A call with no answer counts only in a pass where the server answered for
# other mail: then the server is up and the message's own text breaks it. A
# message ends after WAIT_TRIES of those over at least WAIT_TIME. While the
# server answers nobody, nothing counts.
RETRY_LIMIT = 3
UNREAD = "unread"    # the status of a record that holds a keep decision and no answer
WAIT_TRIES = 10
WAIT_TIME = timedelta(days=2)
# How long the user's own message is asked for again after an outage.
OWN_WAIT = timedelta(days=14)
# A timeout, a dropped connection or a crash on the user's own message can be
# an outage or the message itself. It gets OWN_TRIES calls, each after twice
# the wait of the one before, from OWN_GAP up to OWN_GAP_MAX: about 28 hours.
OWN_TRIES = 10
OWN_GAP = timedelta(minutes=10)
OWN_GAP_MAX = timedelta(hours=6)
# The weekly report's reload line covers this many days.
RELOAD_DAYS = 7
# The daily report is a diagnostic: its reader is the health room, in debug
# mode. These numbers warn on the status light in any mode (breaches): the
# share of mail whose extraction failed, from WARN_ERRORS_MIN errors up,
# and the minutes the own model's reloads cost on the last whole day.
WARN_ERROR_SHARE = 0.05
WARN_ERRORS_MIN = 20
WARN_RELOAD_MIN_A_DAY = 60
SEEN_TTL = timedelta(days=40)
REPLY_WINDOW = timedelta(days=3)
COLD_MS = 60_000

# The kinds a confidential message may be: the install's pack's list
# (packs.py `sensitive_kinds`), "none" first and "other" last.
SENSITIVE_KINDS = tuple(dict.fromkeys(
    ["none", *(k for k in _packs.words("sensitive_kinds") if k not in ("none", "other")), "other"]))
SCHED_KINDS = ("none", "request", "proposes-times", "reschedule", "booking-link",
               "poll", "confirmation", "cancellation")
# Outlook's own meeting responses ("Accepted: <subject>"): the model reads
# them as confirmations or requests, and they ask nothing of the user.
CALENDAR_RESPONSE_SUBJECT = re.compile(
    r"^\s*(?:accepted|tentative|tentatively accepted|declined|canceled|cancelled|new time proposed)\s*:", re.I)
TONES = ("distress", "escalation", "withdrawal", "urgent", "complaint")
STATES = ("needs-reply", "todo", "decide", "scheduling", "awaiting-reply", "fyi")
# The domain words of the install's role vocabulary (role_vocabulary.py),
# the same the tagger gives; a record with none gets DEFAULT_DOMAIN.
DOMAINS = _vocab.domains()
DEFAULT_DOMAIN = "professional" if "professional" in DOMAINS else DOMAINS[-1]
ACTION_STATES = {"needs-reply", "todo", "decide", "scheduling"}
# A letter the user is asked to write about a person (letters.py).
LETTER_ROLES = ("none", "request", "reminder", "confirmation")
LETTER_KINDS = ("recommendation", "reference", "nomination", "support", "character",
                "evaluation", "other")
LETTER_METHODS = ("portal", "email", "upload", "unknown")
NO_LETTER = {"role": "none", "person": "", "kind": "other", "destination": "", "due": "",
             "method": "unknown", "destinations": []}
# Other work the user is asked to deliver by a date (cases.py): a review,
# a form, a report. A letter stays in `letter`.
WORK_KINDS = ("none", "review", "form", "report")
WORK_ROLES = ("none", "request", "reminder", "confirmation")
NO_WORK = {"kind": "none", "role": "none", "counterpart": "", "part": "", "item": "", "due": ""}

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "sensitivity": {"type": "string", "enum": ["normal", "confidential"]},
        "confidential_kind": {"type": "string", "enum": list(SENSITIVE_KINDS)},
        "needs_reply": {"type": "boolean"},
        "response_mode": {"type": "string", "enum": ["email", "submission", "document", "form", "other", "none", "unknown"]},
        "ask": {"type": "string"},
        "deadline": {"type": "string"},
        "deadline_text": {"type": "string"},
        "scheduling": {"type": "string", "enum": list(SCHED_KINDS)},
        "offered_times": {"type": "array", "items": {"type": "string"}},
        "people": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "properties": {"name": {"type": "string"}, "role": {"type": "string"}},
            "required": ["name", "role"]}},
        "tone": {"type": "array", "items": {"type": "string", "enum": list(TONES)}},
        "state": {"type": "string", "enum": list(STATES)},
        "domain": {"type": "string", "enum": list(DOMAINS)},
        "summary": {"type": "string"},
        "letter": {"type": "object", "additionalProperties": False, "properties": {
            "role": {"type": "string", "enum": list(LETTER_ROLES)},
            "person": {"type": "string"},
            "kind": {"type": "string", "enum": list(LETTER_KINDS)},
            "destination": {"type": "string"},
            "due": {"type": "string"},
            "method": {"type": "string", "enum": list(LETTER_METHODS)},
            "destinations": {"type": "array", "items": {
                "type": "object", "additionalProperties": False,
                "properties": {"name": {"type": "string"}, "due": {"type": "string"}},
                "required": ["name", "due"]}}},
            "required": ["role", "person", "kind", "destination", "due", "method", "destinations"]},
        "work": {"type": "object", "additionalProperties": False, "properties": {
            "kind": {"type": "string", "enum": list(WORK_KINDS)},
            "role": {"type": "string", "enum": list(WORK_ROLES)},
            "counterpart": {"type": "string"},
            "part": {"type": "string"},
            "item": {"type": "string"},
            "due": {"type": "string"}},
            "required": ["kind", "role", "counterpart", "part", "item", "due"]},
    },
    "required": ["sensitivity", "confidential_kind", "needs_reply", "response_mode", "ask", "deadline",
                 "deadline_text", "scheduling", "offered_times", "people", "tone",
                 "state", "domain", "summary", "letter", "work"],
}

# The words for the kind of work come from the install's pack (packs.fill)
# and the domain words from its role vocabulary, the same the schema allows.
_DOMAIN_WORDS = ", ".join(DOMAINS[:-1]) + " or " + DOMAINS[-1] if len(DOMAINS) > 1 else DOMAINS[0]
PROMPT = _packs.fill("""<<record.role>> Answer with JSON only, in the given schema.

{profile}
Today is {today}.

Fields:
- sensitivity: "confidential" when the message carries <<record.sensitive>>. Otherwise "normal". confidential_kind names which one ("none" when normal).
- needs_reply: true only when the sender explicitly asks the user himself for an EMAIL answer. Writing a letter, submitting a recommendation or report, uploading a file, completing a form, and doing work requested by email are not email replies. Do not invent an acknowledgement, thanks, or confirmation as the ask. A genuine question about whether he is willing to write a letter can require an email answer; a request to write and submit it does not. False for sympathy, thanks, acknowledgements, status reports, answers to his question, and asks addressed to someone else.
- response_mode: what completes the actual ask: email (an email answer), submission (submit/upload the deliverable, e.g. a recommendation through a portal), document (write/revise a deliverable), form (complete a form/survey), other (non-email action), none (nothing owed), unknown (unclear). Submission confirmations are none unless they contain a new ask. Keep the actual work and deadline in ask/deadline even when needs_reply is false. An email saying he will do the work does not complete the work.
- ask: what the sender wants from the user, one sentence; "" when nothing, and "" when the request is addressed to someone else.
- deadline: the date the ask is due, YYYY-MM-DD; "" when none. deadline_text: the words that state it; "" when none.
- scheduling: the meeting-time content of the message. request: asks to meet, with no times. proposes-times: names times to choose from. reschedule: asks to move a meeting already set. booking-link: a cal.com or Calendly link. poll: a When2Meet or Doodle. confirmation: takes one of the times the user offered for a meeting with him. cancellation: calls off a meeting. "none" when it is not about a meeting time; a message that confirms a talk, a room, attendance or logistics for a time already set is "none".
- offered_times: each meeting time the sender states with its day, ISO 8601 local time; for a confirmation, the time it takes; [] when none. Never infer a date from words like "most days", "next week" or "mornings": those go in the summary. A day with no clock time is not an offered time.
- people: each person who matters to the ask, with their role relative to the user (<<record.people>>). At most 8.
- tone: the flags that apply; [] when none.
- state: needs-reply, todo (the user must do something other than reply), decide, scheduling, awaiting-reply (the user is waiting on the sender), or fyi (nothing is owed by the user: a notification, a confirmation, a thank-you, a group discussion with no ask to him). A reminder that the user owes something by a date (a recommendation, a report, a form) is todo with that deadline, even when it asks for no reply.
- domain: {domain_words}.
- summary: what the message says, at most two sentences of plain fact.
- letter: a letter the user is asked to write about a person (a recommendation, a reference, a nomination, a letter of support or a character letter, for <<record.letter_for>>). role: request (the person, or a program, an employer, a portal or a committee on the person's behalf, asks him to write or submit one), reminder (a letter he was asked for is still due), confirmation (a letter he wrote was received or submitted), none (anything else, including a call for nominations that names no person and a message about someone else's letter). person: the full name of the person the letter is about, "" when none. kind: what letter. destination: where it goes (the program, employer, award or portal), "" when not stated. due: YYYY-MM-DD, "" when none. method: portal (a link or an online form), email (sent to an address), upload, unknown. destinations: each place and date the message lists, at most 12. For role none, fill "" and [] and kind other.
- work: other work the user is asked to deliver by a date, that is not a letter. kind: review (he is asked to review or referee a paper, a proposal, a contract or a draft and return a report or a score; not when he is the editor who picks the reviewers, not when the notice is addressed to another reviewer, not reviews of his own paper), form (a form, a survey, a signature or a registration he must complete and submit), report (a document he owes: a progress or annual report, a section, slides, a budget). role: request, reminder (still due), confirmation (a service says it was received, submitted or completed), none. counterpart: who asks (<<record.counterpart>>), "" when unclear. part: what to return when there is more than one thing, else "". item: the item's own id (<<record.item>>), "" when none. due: YYYY-MM-DD, "" when none. For anything else fill kind none, role none and "". A letter goes in letter, never here.""").replace("{domain_words}", _DOMAIN_WORDS)

_ADDR = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_addresses = address_lines.find     # _ADDR.findall(text), in time linear in the text


# ── small helpers ─────────────────────────────────────────────────────

def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(s: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _addr(rec) -> str:
    return str(((rec or {}).get("emailAddress") or {}).get("address") or "").strip().lower()


def _addrs(recs) -> list[str]:
    return [a for a in (_addr(r) for r in recs or []) if a]


SENT_KEY = "|sent"


def message_key(msg: dict, own: bool = False) -> str:
    """Stable across folder moves (Outlook mints a new id on every move).
    A message the mailbox shows as sent by the user (own_mail.py) has a key
    of its own, so its record is never the record of a received one."""
    key = f"{msg.get('conversationId') or ''}|{msg.get('receivedDateTime') or ''}"
    return key + SENT_KEY if own and key != "|" else key


def _pct(n: int, d: int) -> float | None:
    return round(n / d, 3) if d else None


def _quantile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    return s[min(len(s) - 1, int(round(q * (len(s) - 1))))]


def _user_addresses() -> set[str]:
    """The user's own addresses (institution.owner_addresses)."""
    import institution
    return institution.owner_addresses()


def _profile_line() -> str:
    try:
        import resident_io
        prof = json.loads(resident_io.read_text(EA_DIR / "config" / "user-profile.json") or "{}")
    except Exception:
        prof = {}
    import institution
    bits = [prof.get("name"), prof.get("title") or prof.get("role"),
            prof.get("department"), institution.name_in(prof)]
    bits = [str(b) for b in bits if b]
    return "The user: " + ", ".join(bits) + "." if bits else _packs.fragment("profile.none", who="The user")


# ── state ─────────────────────────────────────────────────────────────

def load_state() -> dict:
    try:
        st = json.loads(_owner_trust.read_owner_file(remote_llm.store_dir() / STATE_FILE))
        if isinstance(st, dict):
            st.setdefault("seen", {})
            st.setdefault("attempts", {})
            st.setdefault("waits", {})
            return st
    except FileNotFoundError:
        pass
    except Exception as e:
        print(f"mail_privacy: state unreadable, starting fresh: {e}", file=sys.stderr)
    return {"last_tick": "", "seen": {}, "attempts": {}, "waits": {}}


def save_state(st: dict) -> None:
    cutoff = _now() - SEEN_TTL
    st["seen"] = {k: v for k, v in st.get("seen", {}).items()
                  if (_parse(v) or _now()) >= cutoff}
    for name in ("attempts", "waits"):
        st[name] = {k: v for k, v in st.get(name, {}).items() if k not in st["seen"]}
    _owner_trust.write_owner_file(remote_llm.store_dir() / STATE_FILE,
                                  (json.dumps(st) + "\n").encode(), mode=0o600)


class _Busy(Exception):
    pass


class _tick_lock:
    """One tick or backfill at a time; a second one leaves at once. The
    mail digest takes the same lock on its own file (mail_gate.digest)."""

    def __init__(self, name: str = "mail-tick.lock"):
        self.name = name

    def __enter__(self):
        self.fd = os.open(remote_llm.store_dir() / self.name,
                          os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0),
                          0o600)
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(self.fd)
            raise _Busy() from None
        return self

    def __exit__(self, *exc):
        fcntl.flock(self.fd, fcntl.LOCK_UN)
        os.close(self.fd)
        return False


CLAIM_STRIPES = 32
CLAIM_WAIT_S = 120.0
CLAIM_POLL_S = 0.2


class _message_claim:
    """One reader of a message at a time, across processes and threads.
    The tick, the mail gate inside a preprocessor run and the sealed reads
    all take the message's claim before they ask the model, so a second
    reader waits for the first one's record instead of asking again. A
    message's key picks one of CLAIM_STRIPES lock files, so the files stay
    few; two messages on one stripe only wait for each other. Raises
    _Busy when the claim is still held after `wait_s`."""

    def __init__(self, key: str, wait_s: float = CLAIM_WAIT_S):
        import zlib
        self.path = remote_llm.store_dir() / f"mail-claim-{zlib.crc32(key.encode()) % CLAIM_STRIPES:02d}.lock"
        self.wait_s = wait_s

    def __enter__(self):
        self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW
                          | getattr(os, "O_CLOEXEC", 0), 0o600)
        deadline = time.monotonic() + self.wait_s
        while True:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    os.close(self.fd)
                    raise _Busy() from None
                time.sleep(CLAIM_POLL_S)

    def __exit__(self, *exc):
        fcntl.flock(self.fd, fcntl.LOCK_UN)
        os.close(self.fd)
        return False


def _stored_ok(key: str) -> dict | None:
    rec = load_index()["by_key"].get(key)
    return rec if (rec or {}).get("status") == "ok" else None


def _under_id(rec: dict, msg: dict) -> dict:
    """A stored record for a message listed under another id (moved, or
    a copy in a second folder): the same record is stored once more under
    this id, with no model call, so a reader that looks the message up by
    id finds it."""
    mid = msg.get("id") or ""
    if not mid or mid == rec.get("id") or mid in load_index()["by_id"]:
        return rec
    alias = dict(rec, id=mid, alias_of=rec.get("id") or "")
    remote_llm.append(EXTRACTIONS, alias)
    return alias


def waits_for_server(rec: dict | None) -> bool:
    """Whether a record is the error of a server that answered nobody: the
    message has not been read, and a later try can read it."""
    return bool(rec) and rec.get("status") == "error" and rec.get("fault") == remote_llm.SERVER


def never_asked(rec: dict | None) -> bool:
    """Whether the model was never asked for a message: it has no record, or
    one that holds its keep level alone."""
    return rec is None or rec.get("status") == UNREAD


def _own_waits(rec: dict | None, now: datetime) -> bool:
    """Whether the user's own message, whose record is `rec`, is still to
    be read: an outage or a load left it. It is asked for again for
    OWN_WAIT; one the server breaks on has OWN_TRIES calls in that time."""
    if rec is None:
        return True
    at = _parse(rec.get("received") or "")
    if at is not None and now - at >= OWN_WAIT:
        return False
    if rec.get("status") == "error" and rec.get("fault") == remote_llm.TEXT:
        return int(rec.get("tries") or 0) < OWN_TRIES
    return waits_for_server(rec)


def _own_next(rec: dict | None) -> str:
    """When the user's own message that waits is asked for again; "" for
    the next tick."""
    tries = int((rec or {}).get("tries") or 0)
    at = _parse((rec or {}).get("ts") or "")
    if (rec or {}).get("fault") != remote_llm.TEXT or not tries or at is None:
        return ""
    return _iso(at + min(OWN_GAP * 2 ** (tries - 1), OWN_GAP_MAX))


def _own_due(rec: dict | None, now: datetime) -> bool:
    return _own_waits(rec, now) and _own_next(rec) <= _iso(now)


def _read_asks(rec: dict | None, state: dict, user: set[str], now: datetime) -> bool:
    """Whether a read of a message whose record is `rec` asks the model for
    it. After an outage, always: the message was never tried. One the server
    broke on is asked for as long as the tick would ask: not once the tick
    gave it up (`seen` in its `state`, which forgets after SEEN_TTL), and
    not when the tries of the user's own message are used up. An answer that
    could not be used is the tick's to try again."""
    if never_asked(rec) or waits_for_server(rec):
        return True
    if rec.get("status") != "error" or rec.get("fault") != remote_llm.TEXT or rec.get("key") in state["seen"]:
        return False
    if rec.get("own") or rec.get("from") in user:
        return _own_waits(rec, now)
    at = _parse(rec.get("ts") or "")
    return at is not None and now - at < SEEN_TTL


def _own_try(rec: dict, prev: dict | None) -> dict:
    """The record of a call for the user's own message that got no answer,
    with the calls the server broke on so far (`tries`). A call that ran
    out of time counts too when it was taken for a load, or a message that
    always runs out of time would have no record and no end."""
    if rec.get("fault") not in (remote_llm.TEXT, remote_llm.SERVER):
        return rec
    broke = rec["fault"] == remote_llm.TEXT
    tries = int((prev or {}).get("tries") or 0) + broke
    out = dict(rec, tries=tries) if tries else dict(rec)
    if broke:
        out.pop("loading", None)
    return out


def _tells_more(rec: dict, prev: dict | None) -> bool:
    """Whether a new record is worth storing over the message's earlier one
    (never a good one here). A try that did not reach the text carries no
    keep facts, and the earlier record's decision stands; one more try
    with the same failure and the same decision says nothing new."""
    if not prev or rec.get("status") == "ok":
        return True
    if "keep_facts" not in rec:
        return False
    if rec.get("fault") not in (remote_llm.TEXT, remote_llm.SERVER):
        return True
    same = ("status", "id", "fault", "tries", KEEP_FIELD, "keep_level", "keep_rule", "keep_facts")
    return json.dumps([rec.get(k) for k in same]) != json.dumps([prev.get(k) for k in same])


def _keep_closest(rec: dict, prev: dict | None, cfg: dict) -> dict:
    """`rec` with a keep decision that is no more open than the one it has
    or the one of the message's earlier record. Each was made of the text
    its reader had, and either text can lack what the other shows (a read's
    row has no quoted history), so the facts of both count."""
    if not prev:
        return rec
    old, facts = facts_of(prev), dict(rec["keep_facts"])
    if old.get("topic"):
        # Quoted words alone count as that only when both texts say so.
        both = facts.get("quoted") if facts.get("topic") else old.get("quoted")
        facts["quoted"] = sorted({*both, *old["quoted"]}) if both and old.get("quoted") else []
    facts = privacy_rules.with_quoted(facts, old)
    facts["listed"] = facts.get("listed") or old.get("listed") or ""
    facts["participants"] = list(dict.fromkeys([*(facts.get("participants") or []), *(old.get("participants") or [])]))
    if old.get("topic") and (not facts.get("topic") or not old.get("exempt")):
        # Applicant mail in one text is applicant mail, and an exemption
        # counts only when no decision was made without it.
        facts.pop("exempt_rule", None)
        facts.update({k: old[k] for k in ("topic", "score", "exempt", "exempt_rule") if k in old})
        facts["exempt"] = old.get("exempt") or ""
    dec = privacy_rules.decide(facts, sender=str(rec.get("from") or ""), name=facts.get("name") or "",
                               conv=rec.get("conversation_id") or "", own=bool(rec.get("own")),
                               ctx=keep_context(cfg))
    out = {k: v for k, v in rec.items() if k != "keep_rule"}
    out.update({KEEP_FIELD: dec["reason"], "keep_level": dec["level"], "keep_facts": facts})
    if dec.get("rule"):
        out["keep_rule"] = dec["rule"]
    return out


def read_once(msg: dict, *, graph, cfg: dict, chat=None, full: dict | None = None,
              own: bool = False, count: bool = False, again: bool = False,
              wait_s: float = CLAIM_WAIT_S) -> tuple[dict | None, bool]:
    """The message's one record: (record, asked). A stored record that
    read cleanly serves as it is (asked False). Else the caller takes the
    message's claim, looks again, since another reader may have finished
    meanwhile, and only then asks the model; the record is stored before
    the claim is let go. Record None: another reader still holds the
    claim after `wait_s`, so the caller tries again on its next pass.
    `own`: the mailbox shows the message as sent by the user. `count` counts
    the tries of one that only names him as its sender too (_own_try).
    A new record has the closest keep decision of its own and the earlier
    one's (_keep_closest). `again`: a read asks once more for a message with
    an error record. Only a good record is stored then: the tick alone
    counts tries and sets the next one."""
    key = message_key(msg, own)
    if key == "|":
        key = "id:" + str(msg.get("id") or "")
    else:
        rec = _stored_ok(key)
        if rec is not None:
            return _under_id(rec, msg), False
    extra = {}
    if full is not None:
        extra["full"] = full
    if own:
        extra["own"] = True
    try:
        with _message_claim(key, wait_s):
            rec = _stored_ok(key) if not key.startswith("id:") else None
            if rec is not None:
                return _under_id(rec, msg), False
            prev = load_index()["by_key"].get(key)
            rec = process(msg, graph=graph, cfg=cfg, chat=chat, **extra)
            if "keep_facts" in rec:
                rec = _keep_closest(rec, prev, cfg)
            if again:
                if rec.get("status") == "ok":
                    remote_llm.append(EXTRACTIONS, rec)
                return rec, True
            if own or count:
                rec = _own_try(rec, prev)
            if not rec.get("loading") and _tells_more(rec, load_index()["by_key"].get(key)):
                # A message met while the server loads the model has no
                # record yet: the next reader asks again.
                remote_llm.append(EXTRACTIONS, rec)
            return rec, True
    except _Busy:
        return None, False


# ── extraction ────────────────────────────────────────────────────────

def validate(obj: dict) -> dict:
    """The record with every field coerced into its schema: closed
    vocabularies checked, lists capped, strings trimmed. A value outside a
    vocabulary falls back to its neutral value."""
    def s(key, cap):
        v = obj.get(key)
        return v.strip()[:cap] if isinstance(v, str) else ""

    def pick(key, allowed, default):
        v = obj.get(key)
        return v if v in allowed else default

    deadline = s("deadline", 10)
    try:
        date.fromisoformat(deadline)
    except ValueError:
        deadline = ""
    people = []
    for p in obj.get("people") or []:
        if isinstance(p, dict) and isinstance(p.get("name"), str) and p["name"].strip():
            people.append({"name": p["name"].strip()[:80],
                           "role": str(p.get("role") or "").strip()[:40]})
    rec = {
        "sensitivity": pick("sensitivity", ("normal", "confidential"), "normal"),
        "confidential_kind": pick("confidential_kind", SENSITIVE_KINDS, "none"),
        "needs_reply": bool(obj.get("needs_reply")),
        "response_mode": pick("response_mode", ("email", "submission", "document", "form", "other", "none", "unknown"), "unknown"),
        "ask": s("ask", 300),
        "deadline": deadline,
        "deadline_text": s("deadline_text", 120),
        "scheduling": pick("scheduling", SCHED_KINDS, "none"),
        "offered_times": [t.strip()[:40] for t in obj.get("offered_times") or []
                          if isinstance(t, str) and t.strip()][:12],
        "people": people[:8],
        "tone": [t for t in obj.get("tone") or [] if t in TONES],
        "state": pick("state", STATES, "fyi"),
        "domain": pick("domain", DOMAINS, DEFAULT_DOMAIN),
        "summary": s("summary", 500),
    }
    for key, cap in (("links", LINKS_CAP), ("quotes", QUOTES_CAP)):
        vals = obj.get(key)
        if isinstance(vals, list):
            rec[key] = [str(v)[:QUOTE_CHARS] for v in vals if isinstance(v, str) and v.strip()][:cap]
    if isinstance(obj.get("attachments"), list):
        rec["attachments"] = [a for a in obj["attachments"] if isinstance(a, dict)][:ATTACH_CAP]
    rec["letter"] = _letter_field(obj.get("letter"))
    rec["work"] = _work_field(obj.get("work"))
    if rec["sensitivity"] == "normal":
        rec["confidential_kind"] = "none"
    elif rec["confidential_kind"] == "none":
        rec["confidential_kind"] = "other"
    # A dated reminder of something the user owes is a todo, whatever the
    # model called it: "your recommendation is due in two days" filed as
    # fyi carries a deadline the lanes would otherwise never track.
    if rec["state"] == "fyi" and rec["deadline"] and _DUE_WORDS.search(
            f"{rec['deadline_text']} {rec['ask']}"):
        rec["state"] = "todo"
    return _completion_record(rec)


def _day_or_blank(v) -> str:
    v = str(v or "").strip()[:10]
    try:
        date.fromisoformat(v)
    except ValueError:
        return ""
    return v


def letter_of(res: dict) -> dict | None:
    """The record's letter field when it says something (request, reminder,
    confirmation); None for none, so most records carry no extra key."""
    letter = res.get("letter") if isinstance(res, dict) else None
    if isinstance(letter, dict) and letter.get("role") in LETTER_ROLES[1:]:
        return letter
    return None


def _letter_field(obj) -> dict:
    """The record's `letter` field in its schema; NO_LETTER when absent."""
    if not isinstance(obj, dict) or obj.get("role") not in LETTER_ROLES[1:]:
        return dict(NO_LETTER)
    dests = [{"name": str(d.get("name") or "").strip()[:120], "due": _day_or_blank(d.get("due"))}
             for d in obj.get("destinations") or []
             if isinstance(d, dict) and str(d.get("name") or "").strip()][:12]
    return {"role": obj["role"], "person": str(obj.get("person") or "").strip()[:80],
            "kind": obj.get("kind") if obj.get("kind") in LETTER_KINDS else "other",
            "destination": str(obj.get("destination") or "").strip()[:120],
            "due": _day_or_blank(obj.get("due")),
            "method": obj.get("method") if obj.get("method") in LETTER_METHODS else "unknown",
            "destinations": dests}


def work_of(res: dict) -> dict | None:
    """The record's work field when it names work (a review, a form, a
    report) and a role; None otherwise, so most records carry no extra key."""
    work = res.get("work") if isinstance(res, dict) else None
    if isinstance(work, dict) and work.get("kind") in WORK_KINDS[1:] and \
            work.get("role") in WORK_ROLES[1:]:
        return work
    return None


def _work_field(obj) -> dict:
    """The record's `work` field in its schema; NO_WORK when absent."""
    if not isinstance(obj, dict) or obj.get("kind") not in WORK_KINDS[1:] or \
            obj.get("role") not in WORK_ROLES[1:]:
        return dict(NO_WORK)
    return {"kind": obj["kind"], "role": obj["role"],
            "counterpart": str(obj.get("counterpart") or "").strip()[:120],
            "part": str(obj.get("part") or "").strip()[:120],
            "item": str(obj.get("item") or "").strip()[:80],
            "due": _day_or_blank(obj.get("due"))}


def _completion_record(rec: dict) -> dict:
    """Normalize new and cached records without rewriting the mail store.
    A letter request or reminder (the `letter` field) is work with a date,
    never an email reply owed: the letter is submitted (letters.py)."""
    import mail_completion
    letter = rec.get("letter") if isinstance(rec.get("letter"), dict) else {}
    if letter.get("role") in ("request", "reminder"):
        rec = dict(rec, response_mode="submission")
    work = work_of(rec)
    if work and work["role"] in ("request", "reminder"):
        # The work's kind says what completes it (mail_completion reads the
        # same field for a row): one reading, not two that can disagree.
        rec = dict(rec, response_mode=mail_completion.work_mode(work["kind"]))
    mode = mail_completion.response_mode(rec)
    out = dict(rec, response_mode=mode)
    if mode in mail_completion.WORK_MODES:
        out["needs_reply"] = False
        if out.get("state") in ("needs-reply", "fyi") and out.get("ask"):
            out["state"] = "todo"
    return out


_DUE_WORDS = re.compile(r"\b(?:due|overdue|deadline|late)\b", re.IGNORECASE)


# ── keep levels ───────────────────────────────────────────────────────
# How much of a message a hosted model (Claude, Codex or any other) may
# see: privacy_rules.py decides it from the facts stored on the record
# (keep_facts) and the user's rules, again at each read, so the user's
# reply today lifts an applicant's earlier mail too.

KEEP_FIELD = "keep_from_frontier"            # the reason, on an extraction record
LEGACY_KEEP_FIELD = "keep_from_anthropic"
KEPT_FIELD = "kept_from_frontier"            # the reason, on a ledger row, a brief, a read
LEGACY_KEPT_FIELD = "kept_from_claude"

# The fields a `facts` view keeps, in each shape it meets (a detector's
# item, a read verb's row, a Graph message): ids, headers, dates, the
# times offered or taken, the kind of ask, flags and file names. Every
# other field, the text above all, is left out.
FACT_FIELDS = frozenset({
    # ids and headers
    "id", "message_id", "conversation_id", "conversationId", "subject", "from", "from_name",
    "from_email", "to", "cc", "toRecipients", "ccRecipients", "received", "receivedDateTime",
    "sent", "sentDateTime", "latest_received", "latest_from", "message_count", "is_draft",
    "isDraft", "is_read", "isRead", "importance", "categories", "flag", "is_flagged", "flagged",
    "has_attachments", "hasAttachments", "attachments", "web_link", "webLink",
    # what the detectors work out in code
    "is_calendar_invite", "is_reminder", "is_vip", "is_urgent", "high", "category", "group",
    "domain", "days_in_inbox", "days_stale", "answered_at", "user_already_replied_in_thread",
    "user_is_cc_only", "user_is_direct_recipient", "owed_to_user", "response_signals",
    "from_record", "from_state",
    # meeting times and the deadline
    "kind", "offered_times", "offered_match", "accepted", "acceptance", "handoff",
    "extracted_date", "deadline",
    # the gate's and the store's own marks
    "remote_record", "remote_unread", "read_again", "own", "kept", "kept_level", "keep_level", KEPT_FIELD,
    "row_id", "staged_event",
})
# The remote record's fields a facts view keeps: enums, dates and file names.
RECORD_FACT_FIELDS = ("state", "needs_reply", "response_mode", "deadline", "scheduling", "offered_times", "domain",
                      "attachments")
ATTACHMENT_FACT_KEYS = ("name", "type", "size", "inline", "image")


def kept_reason(rec: dict | None) -> str:
    """The keep reason an extraction record carries, under either name;
    '' for ordinary mail."""
    rec = rec or {}
    return str(rec.get(KEEP_FIELD) or rec.get(LEGACY_KEEP_FIELD) or "")


def kept_label(obj: dict | None) -> str:
    """The keep reason a ledger row, a thread brief or a read carries,
    under either name."""
    obj = obj or {}
    return str(obj.get(KEPT_FIELD) or obj.get(LEGACY_KEPT_FIELD) or "")


def _attachment_facts(atts) -> list:
    return [{k: a.get(k) for k in ATTACHMENT_FACT_KEYS if k in a}
            for a in atts or [] if isinstance(a, dict)]


def facts_view(obj: dict) -> dict:
    """One item, row or message as a `facts` level hands it to a hosted
    model: FACT_FIELDS only, its record's RECORD_FACT_FIELDS only, file
    names and flags only."""
    out = {k: v for k, v in obj.items() if k in FACT_FIELDS}
    if isinstance(out.get("remote_record"), dict):
        out["remote_record"] = {k: out["remote_record"].get(k) for k in RECORD_FACT_FIELDS
                                if k in out["remote_record"]}
        if "attachments" in out["remote_record"]:
            out["remote_record"]["attachments"] = _attachment_facts(out["remote_record"]["attachments"])
    if isinstance(out.get("attachments"), list):
        out["attachments"] = _attachment_facts(out["attachments"]) if all(
            isinstance(a, dict) for a in out["attachments"]) else [str(a) for a in out["attachments"]]
    return out


def keep_context(cfg: dict | None = None) -> dict:
    """privacy_rules.context(), with `cfg`'s keep list when one is given, and
    room for the decisions on the people this one read's messages quote
    (privacy_rules._quoted_level)."""
    ctx = {**privacy_rules.context(), "quoted_levels": {}}
    if cfg is not None:
        ctx |= {"cfg": cfg, "keep": remote_llm.keep_list(cfg),
                "unread": bool(ctx.get("unread") or cfg.get("keep_unread"))}
    return ctx


def by_stated_rules(cfg: dict | None = None) -> bool:
    """True when the mail gate is off and a rule the user stated keeps mail
    back all the same (privacy_rules.stated_holds): no local model is set up
    here, or the mail switch is off. No summary is made of such mail."""
    return not remote_llm.enforcing("mail", cfg) and privacy_rules.stated_holds()


def gate_on(cfg: dict | None = None) -> bool:
    """Whether a read is checked before a hosted model gets it: the mail
    gate is on, or a rule the user stated keeps mail back without it."""
    return remote_llm.enforcing("mail", cfg) or privacy_rules.stated_holds()


def gate_context(cfg: dict | None = None) -> dict:
    """keep_context() for a check of a read: with the mail gate off, the
    rules the user stated alone (privacy_rules.stated)."""
    ctx = keep_context(cfg)
    return privacy_rules.stated(ctx) if by_stated_rules(cfg) else ctx


def private_line(ctx: dict, *, files: bool = False) -> str:
    """What a hosted model gets in place of mail that a stated rule keeps
    where no local model works on it: one sentence it can pass on."""
    why = "while your privacy rules cannot be read" if ctx.get("unread") else "by a rule of yours"
    return (f"The files on this mail are private {why}: open them in your mail app." if files else
            f"This mail is private {why}: open it in your mail app.")


def keep_decision(msg: dict, body: str, cfg: dict, *, own: bool = False,
                  ctx: dict | None = None, index: dict | None = None) -> tuple[dict, dict]:
    """(facts, decision) for one Graph-shaped message and its text: the
    facts the record stores (privacy_rules.message_facts) and the level
    they give now (privacy_rules.decide, _as_quoted)."""
    ctx = ctx if ctx is not None else keep_context(cfg)
    facts, dec = _own_words_decision(msg, body, cfg, own=own, ctx=ctx)
    return facts, _as_quoted(dec, facts, _addr(msg.get("from")), msg.get("conversationId") or "", own=own,
                             index=index, ctx=ctx)


def _own_words_decision(msg: dict, body: str, cfg: dict, *, own: bool, ctx: dict) -> tuple[dict, dict]:
    """keep_decision() for the message alone, the ones it quotes left out."""
    facts = privacy_rules.message_facts(msg, body, cfg, own=own, ctx=ctx)
    dec = privacy_rules.decide(facts, sender=_addr(msg.get("from")), name=facts.get("name") or "",
                               conv=msg.get("conversationId") or "", own=own, ctx=ctx)
    return facts, dec


def keep_reason(msg: dict, body: str, cfg: dict) -> str:
    """Why this message stays away from hosted models, or '' for ordinary
    mail: a participant on the keep list, or applicant mail (the
    admissions filter's score, from outside the institution, with the
    `admissions` rule on). keep_decision() says how far it is kept."""
    return keep_decision(msg, body, cfg)[1]["reason"]


def facts_of(rec: dict) -> dict:
    """The keep facts of a record: stored by process(), or read from a
    record written before the levels (its reason alone)."""
    if isinstance(rec.get("keep_facts"), dict):
        return rec["keep_facts"]
    why = kept_reason(rec)
    frm = str(rec.get("from") or "").lower()
    base = {"participants": [frm] if frm else [], "name": ""}
    if why == "admissions":
        return {**base, "topic": True}
    if why:
        return {**base, "listed": why}
    return base


_FULL = {"level": "full", "reason": "", "rule": "", "files_kept": False, "engaged": ""}


def decision_of(rec: dict | None, *, index: dict | None = None, ctx: dict | None = None) -> dict:
    """The keep decision for one extraction record now. A record the
    remote model held back is local. The user's own message in a thread
    with applicant mail that is kept follows it (the user has written:
    engaged)."""
    if not rec:
        return dict(_FULL)
    if rec.get("status") == "withheld" and not (ctx or {}).get("stated"):
        return {"level": "local", "reason": kept_reason(rec) or "withheld", "rule": "",
                "files_kept": True, "engaged": ""}
    facts = facts_of(rec)
    own = bool(rec.get("own"))
    conv = rec.get("conversation_id") or ""
    if own and not facts.get("topic") and conv:
        idx = index if index is not None else load_index()
        if any(facts_of(r).get("topic") and decision_of(r, index=idx, ctx=ctx)["level"] != "full"
               for r in idx["by_conv"].get(conv) or [] if not r.get("own")):
            facts = {**facts, "topic": True}
    dec = privacy_rules.decide(facts, sender=str(rec.get("from") or ""), name=facts.get("name") or "",
                               conv=conv, own=own, ctx=ctx)
    return _as_quoted(dec, facts, str(rec.get("from") or ""), conv, own=own, index=index, ctx=ctx)


def _has_words(facts: dict, sender: str, who: str, own: bool) -> bool:
    """Whether a received message is applicant mail by the words of `who`:
    its sender's own or, for a message of the user's (`own`) that quotes
    them again, words it quotes itself."""
    if not facts.get("topic"):
        return False
    quoted = facts.get("quoted") or []
    return who in quoted if quoted and own else sender == who and not quoted


def _as_quoted(dec: dict, facts: dict, sender: str, conv: str, *, own: bool, index: dict | None,
               ctx: dict | None) -> dict:
    """`dec`, the decision of a message that is applicant mail only by the
    words it quotes, no closer than the quoted messages themselves: the user
    opened one of them, and a reply that quotes it follows it. Each quoted
    person outside must have such a message in the same thread, among its
    records or the rows of this read (`read_rows`); an address on a quote
    alone opens nothing. The user's own answer (`own`) can quote someone
    through the message it answers (_has_words)."""
    quoted = [] if dec["reason"] != "admissions" else facts.get("quoted") or []
    if not quoted or not conv:
        return dec
    ctx = ctx if ctx is not None else privacy_rules.context()
    index = index if index is not None else load_index()
    user, cfg = ctx.get("user") or set(), ctx.get("cfg") or {}
    level = privacy_rules.decide({**facts, "topic": False}, sender=sender, name=facts.get("name") or "",
                                 conv=conv, own=own, ctx=ctx)["level"]
    recs = [r for r in index["by_conv"].get(conv) or [] if not r.get("own") and facts_of(r).get("topic")]
    known = {r.get("id") for r in recs}
    others = [a for a in quoted if a not in user and not (a and admissions_filter.is_internal(a))]
    for a in others:
        said = [decision_of(r, index=index, ctx=ctx)["level"] for r in recs
                if a and _has_words(facts_of(r), r.get("from") or "", a, own)]
        for row in (ctx.get("read_rows") or {}).get(conv) or [] if a else ():
            msg = _as_graph(row)
            if not own and _addr(msg.get("from")) != a or row.get("id") in known or _row_own(row, user):
                continue
            theirs, own_dec = _own_words_decision({**msg, "conversationId": conv}, _keep_text(row), cfg,
                                                  own=False, ctx=ctx)
            if _has_words(theirs, _addr(msg.get("from")), a, own):
                said.append(own_dec["level"])
        if not said:
            return dec
        level = min([level, *said], key=privacy_rules.rank)
    if not others or privacy_rules.rank(level) <= privacy_rules.rank(dec["level"]):
        return dec
    return {**dec, "level": level, "reason": dec["reason"] if level != "full" else "", "files_kept": True}


def files_reach_resident(dec: dict | None, cfg: dict | None = None) -> bool:
    """Whether the keep gate hands a lane (the assistant account) the
    files of a message with this keep decision: the gate is off, or the
    decision keeps no file. False on any error. The owner's PDF reads on a
    host with no sandbox run as that account only for such files
    (pdf_child.extract)."""
    try:
        return not gate_on(cfg) or not (dec or {}).get("files_kept", True)
    except Exception:
        return False


def message_files_reach_resident(message_id: str, *, conv: str = "", index: dict | None = None,
                                 cfg: dict | None = None, graph=None) -> bool:
    """files_reach_resident for a message by its id, as the gate decides a
    lane's file read (release_precheck): the gate is off, or the message
    and its thread, read here, keep no file (file_decision). False on any
    error."""
    try:
        if not gate_on(cfg):
            return True
        if not message_id:
            return False
        cfg = cfg if cfg is not None else remote_llm.config()
        index = index if index is not None else load_index()
        ctx = gate_context(cfg)
        cfg = ctx["cfg"]
        rec = index["by_id"].get(message_id)
        if rec is not None and decision_of(rec, index=index, ctx=ctx)["files_kept"]:
            return False
        return not file_decision(message_id, conv=conv, index=index, cfg=cfg, ctx=ctx,
                                 graph=graph)["files_kept"]
    except Exception:
        return False


def pdf_as_assistant(msg: dict, dec: dict | None, *, cfg: dict | None = None, graph=None) -> bool:
    """Whether an owner process reads this message's PDFs as the assistant
    account: only on a host that reads a PDF that way (pdf_child's level
    SEPARATED), and only for files the gate would hand a lane. `dec` is
    the decision the caller holds: one that keeps the files is the answer,
    and any other is asked again of the message and its thread
    (message_files_reach_resident). False on any error."""
    try:
        import pdf_child
        return (files_reach_resident(dec, cfg) and pdf_child.choose().get("level") == pdf_child.SEPARATED
                and message_files_reach_resident(str(msg.get("id") or ""), conv=str(msg.get("conversationId") or ""),
                                                 cfg=cfg, graph=graph))
    except Exception:
        return False


def level_of(rec: dict | None, *, index: dict | None = None, ctx: dict | None = None) -> str:
    return decision_of(rec, index=index, ctx=ctx)["level"]


_URL = re.compile(r"https?://[^\s<>\"')\]]+")
_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")
_QUOTE_WORTH = re.compile(r"\d|\$|%|\?|https?://")
LINKS_CAP = 10
QUOTES_CAP = 3
QUOTE_CHARS = 220
ATTACH_CAP = 8
ATTACH_TEXT_CHARS = 2500
ATTACH_PDF_MAX = 2_000_000
_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august",
           "september", "october", "november", "december")
_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def links_in(text: str) -> list[str]:
    """The URLs the text names, in order, without duplicates."""
    out = []
    for u in _URL.findall(text or ""):
        u = u.rstrip(".,;:!?")
        if u not in out:
            out.append(u)
    return out[:LINKS_CAP]


def quotes_in(text: str, *, skip: str = "") -> list[str]:
    """Up to three verbatim sentences that carry a figure, an amount, a
    question or a link: what a paraphrase loses. Sentences already
    repeated in `skip` (the summary) are left out."""
    out = []
    low = (skip or "").lower()
    for sent in _SENT_SPLIT.split(text or ""):
        sent = " ".join(sent.split())
        if len(sent) < 12 or sent.startswith(">") or not _QUOTE_WORTH.search(sent):
            continue
        if sent.lower()[:60] in low:
            continue
        out.append(sent[:QUOTE_CHARS])
        if len(out) >= QUOTES_CAP:
            break
    return out


def _verbatim_times(times: list[str], text: str) -> list[str]:
    """Only the offered times whose day the text names: by day number,
    weekday or month and day. A time the model inferred from "most days"
    or "next week" has no such anchor and is dropped."""
    low = (text or "").lower()
    out = []
    for t in times:
        try:
            d = datetime.fromisoformat(t[:19])
        except ValueError:
            continue
        day_num = re.search(rf"\b0?{d.day}(?:st|nd|rd|th)?\b", low)
        weekday = _WEEKDAYS[d.weekday()] in low or _WEEKDAYS[d.weekday()][:3] in re.findall(r"\b[a-z]{3}\b", low)
        month_day = re.search(rf"\b{_MONTHS[d.month - 1][:3]}[a-z]*\.?\s+0?{d.day}\b", low) or \
            re.search(rf"\b{d.month}/{d.day}\b", low) or (d.strftime("%Y-%m-%d") in low)
        if month_day or (day_num and weekday) or (weekday and len(times) <= 4) or day_num:
            out.append(t)
    return out


def attachments_of(msg: dict, graph, html: str = "", *, resident_ok=False) -> tuple[list[dict], str]:
    """(attachment list, text) for a message with attachments: name, type,
    size, inline (the body shows it) and image for each, and the text of up
    to two PDFs of 2 MB or less, for the model to read beside the body.
    Graph's hasAttachments leaves inline images out, so a body that shows
    one of its own (`cid:` in `html`) is read for its attachments too: a
    schedule pasted into the body is then on the record, and a lane knows
    to read it (mail_actions.py describe-attachment).

    A PDF is read as pdf_utils reads it for an owner process (pdf_child
    chooses the level); `resident_ok` says the keep gate would hand the
    assistant account these files (pdf_as_assistant), as an answer or as a
    function that is asked once, when there is a PDF to read. A PDF this
    computer does not read carries pdf_utils.NOT_READ_LINE as its error,
    and the text says so in its place."""
    import mail_images
    if not msg.get("id") or not (msg.get("hasAttachments") or mail_images.has_cid_images(html)):
        return [], ""
    try:
        atts = graph.get_attachments(msg["id"])
    except Exception as e:
        return [{"name": "(attachments unreadable)", "error": str(e)[:80]}], ""
    out, texts, pdfs = [], [], 0
    for a in atts[:ATTACH_CAP]:
        if not isinstance(a, dict):
            continue
        name = str(a.get("name") or "attachment")[:120]
        ctype = str(a.get("contentType") or "")[:60]
        size = int(a.get("size") or 0)
        item = {"name": name, "type": ctype, "size": size, "inline": bool(a.get("isInline")),
                "image": mail_images.is_image(name, ctype)}
        is_pdf = ctype.lower() == "application/pdf" or name.lower().endswith(".pdf")
        if is_pdf and pdfs < 2 and 0 < size <= ATTACH_PDF_MAX:
            try:
                import base64
                import pdf_utils
                if callable(resident_ok):
                    resident_ok = resident_ok() is True
                raw = a.get("contentBytes")
                data = base64.b64decode(raw) if raw else graph.download_attachment(msg["id"], a.get("id"))
                text, status = pdf_utils.extract_text_from_pdf(data, max_pages=6, resident_ok=resident_ok)
                text = " ".join((text or "").split())
                if text:
                    item["text_chars"] = len(text)
                    texts.append(f"[Attachment {name}]\n{text[:ATTACH_TEXT_CHARS]}")
                    pdfs += 1
                elif status == pdf_utils.NOT_READ:
                    item["error"] = pdf_utils.NOT_READ_LINE
                    texts.append(f"[Attachment {name}]\n({pdf_utils.NOT_READ_LINE})")
            except Exception as e:
                item["error"] = str(e)[:80]
        out.append(item)
    return out, "\n\n".join(texts)


# What the model is told about the user's own message. Its `ask` is then
# what he asks the recipients, which _own_result keeps as asked_of_them.
OWN_NOTE = ("(This message was sent by the user himself. In ask, write what he asks the "
            "recipients to answer, decide or send him, one sentence; \"\" when he asks them "
            "nothing. What he promises to do himself is not an ask.)")


def _own_result(res: dict) -> dict:
    """The record of the user's own message: nothing is asked of him by
    it, so needs_reply, ask and deadline are cleared; what he offered or
    promised stays in offered_times and the summary. What he asked the
    recipients is kept as asked_of_them, and awaits_reply says the next
    move in the thread is theirs."""
    res = dict(res)
    asked = str(res.get("ask") or "").strip()
    res["asked_of_them"] = asked
    # Only a stated ask: the model also calls a plain "thanks" awaiting-reply,
    # and a row that waits leaves the do-list.
    res["awaits_reply"] = bool(asked)
    res.update({"needs_reply": False, "ask": "", "deadline": "", "deadline_text": "",
                "state": "scheduling" if res.get("scheduling") not in (None, "none") else "fyi"})
    return res


def _message_text(msg: dict, body: str) -> str:
    frm = msg.get("from") or {}
    ea = frm.get("emailAddress") or {}
    return (f"From: {ea.get('name') or ''} <{ea.get('address') or ''}>\n"
            f"To: {', '.join(_addrs(msg.get('toRecipients'))[:10])}\n"
            f"Cc: {', '.join(_addrs(msg.get('ccRecipients'))[:10])}\n"
            f"Date: {msg.get('receivedDateTime') or ''}\n"
            f"Subject: {msg.get('subject') or ''}\n"
            f"Attachments: {'yes' if msg.get('hasAttachments') else 'no'}\n\n"
            f"{body}")


def extract(msg: dict, body: str, cfg: dict, *, chat=None) -> tuple[dict, dict]:
    """(validated record, call metadata). Raises remote_llm.RemoteLLMError."""
    chat = chat or remote_llm.chat_json
    system = PROMPT.format(profile=_profile_line(),
                           today=datetime.now().astimezone().strftime("%A %Y-%m-%d"))
    obj, meta = chat([{"role": "system", "content": system},
                      {"role": "user", "content": _message_text(msg, body)}],
                     purpose="mail-extract", schema=SCHEMA, schema_name="mail_record",
                     max_tokens=900, cfg=cfg)
    return validate(obj), meta


def _base_record(msg: dict, own: bool = False) -> dict:
    frm = _addr(msg.get("from"))
    return {
        "ts": _iso(_now()),
        "key": message_key(msg, own),
        "id": msg.get("id") or "",
        "conversation_id": msg.get("conversationId") or "",
        "received": msg.get("receivedDateTime") or "",
        "from": frm,
        "from_domain": frm.rsplit("@", 1)[-1] if frm else "",
        "subject": (msg.get("subject") or "")[:200],
    }


def _no_answer(e: remote_llm.RemoteLLMError) -> dict:
    """The record's fields for a failed model call. `unsent`: no request
    left this computer (the breaker, a load someone else waits for)."""
    out = {"status": "error", "error": str(e)[:300], "fault": remote_llm.fault(e)}
    return out if e.sent else {**out, "unsent": True}


def _keep_fields(msg: dict, body: str, cfg: dict, *, own: bool) -> tuple[dict, dict]:
    """(the keep decision, the record's fields that hold it and its facts)."""
    try:
        facts, dec = keep_decision(msg, body, cfg, own=own)
    except Exception as e:
        # A decision that fails keeps the message on the machine, at every
        # later read too.
        why = f"keep rules failed: {str(e)[:80]}"
        facts, dec = {"listed": why}, {"level": "local", "reason": why, "rule": ""}
    out = {KEEP_FIELD: dec["reason"], "keep_level": dec["level"], "keep_facts": facts}
    if dec.get("rule"):
        out["keep_rule"] = dec["rule"]
    return dec, out


def process(msg: dict, *, graph, cfg: dict, chat=None, full: dict | None = None,
            own: bool = False) -> dict:
    """One message: fetch its text, label it, extract. Returns the record
    to store. `full` is the message with its body when the caller already
    holds it; `own` marks the user's own message (the sealed reads and the
    thread briefs extract those too, the tick does not)."""
    rec = _base_record(msg, own)
    if own:
        rec["own"] = True
    try:
        import admissions_filter as af
        fetched = full if full is not None else graph.get_message_full(msg["id"])
        body, whole = af.body_text(fetched), af.whole_text(fetched)
    except Exception as e:
        rec.update(status="error", error=f"fetch failed: {str(e)[:200]}")
        return rec
    # The model reads the new text; the level comes from the whole text.
    dec, kept = _keep_fields(msg, whole, cfg, own=own)
    rec.update(kept, body_chars=len(body))
    fb = (fetched or {}).get("body") if isinstance(fetched, dict) else None
    html = (fb.get("content") or "") if isinstance(fb, dict) and \
        str(fb.get("contentType") or "").lower() == "html" else ""
    attachments, att_text = attachments_of(msg, graph, html=html,
                                           resident_ok=lambda: pdf_as_assistant(msg, dec, cfg=cfg, graph=graph))
    model_body = body + ("\n\n" + att_text if att_text else "")
    if own:
        model_body = OWN_NOTE + "\n\n" + model_body
    try:
        fz = _frozen_setup()
        if fz:
            # The setup the tuning harness froze (mail_tuning.py freeze):
            # its instructions, thread context and worked examples.
            import mail_tuning
            # Not for his own message: given the thread, the model takes
            # the ask he answered for the one he made.
            conv = (mail_tuning.conversation(graph, msg.get("conversationId") or "")
                    if fz.get("context") and msg.get("conversationId") and not own else [])
            row = mail_tuning.live_row(msg, model_body, conv, mail_tuning._user_addresses())
            ans, meta = mail_tuning.run_frozen(fz, row, chat=chat)
            result = validate(mail_tuning.to_record(ans))
            for k in ("action", "urgency"):
                if k in ans:
                    result[k] = ans[k]
            rec["setup"] = fz.get("candidate", "")
        else:
            result, meta = extract(msg, model_body, cfg, chat=chat)
    except remote_llm.ModelLoadingError as e:
        # The server is loading the model: not this message's fault, so it
        # costs no attempt (run_pass).
        rec.update(_no_answer(e), loading=True)
        return rec
    except remote_llm.RemoteLLMError as e:
        rec.update(_no_answer(e))
        return rec
    except Exception as e:
        # Anything the endpoint did not raise: the frozen setup's own steps
        # (thread read, row, answer), or, with none frozen, the extraction's.
        what = "frozen setup failed" if _frozen_setup() else "extraction failed"
        rec.update(status="error", error=f"{what}: {str(e)[:250]}")
        return rec
    # What a paraphrase loses, taken from the text in code: the links,
    # a few verbatim sentences with figures or questions, the files.
    result["links"] = links_in(model_body)
    result["quotes"] = quotes_in(body, skip=result.get("summary", ""))
    result["attachments"] = attachments
    result["offered_times"] = _verbatim_times(result.get("offered_times") or [], model_body)
    if own:
        result = _own_result(result)
    rec.update(status="ok", latency_ms=meta.get("latency_ms"), result=result)
    return rec


def _frozen_setup() -> dict | None:
    try:
        import mail_tuning
        return mail_tuning.frozen()
    except Exception:
        return None


def _default_graph():
    import accounts
    graph_client = accounts.mail()
    return graph_client


def _received_since(graph, since: datetime) -> list[dict]:
    """Every message received since `since`, any folder, oldest first;
    drafts left out."""
    rows = graph.graph_get_all("/me/messages", {
        "$select": graph.MAIL_FIELDS,
        "$filter": f"receivedDateTime ge {_iso(since)}",
        "$orderby": "receivedDateTime desc",
        "$top": 100,
    })
    rows = [r for r in rows if not r.get("isDraft")]
    rows.sort(key=lambda r: r.get("receivedDateTime") or "")
    return rows


PASS_COUNTS = ("ok", "error", "skipped", "kept", "held", "loading", "waiting")


def run_pass(msgs: list[dict], *, graph, cfg: dict, state: dict, cap: int | None,
             user: set[str], chat=None, log=print, now: datetime | None = None) -> dict:
    """Read the messages not read yet, at most `cap`. New mail goes first,
    then the mail that waits (`state["waits"]`, in the order of the last
    try), so a message the server gives no answer for goes behind all the
    others. After such a failure the pass asks only for messages with no
    record, until one is answered: each still gets its keep decision, and
    the others wait for the next tick."""
    now = now or _now()
    counts = dict.fromkeys(PASS_COUNTS, 0)
    waits = state.setdefault("waits", {})
    order = {key: i for i, key in enumerate(waits)}
    recorded = load_index()["by_key"]
    unanswered: dict[str, dict] = {}
    done, down, answered = 0, False, False
    for msg in sorted(msgs, key=lambda m: order.get(message_key(m), -1)):
        if cap is not None and done >= cap:
            break
        key = message_key(msg)
        try:
            # The user's own mail is left to the sealed reads and the thread
            # briefs. A received message with his address in the sender line
            # is read as anyone else's.
            sent = own_mail.sent_by_user(msg, user, graph, strict=True)
        except Exception as e:
            print(f"mail_privacy: Sent Items not found: {str(e)[:120]}", file=sys.stderr)
            counts["held"] += 1
            continue
        if sent or key in state["seen"]:
            counts["skipped"] += 1
            continue
        # A message that has failed often beside others that were answered is
        # asked for only when the server has just answered.
        suspect = waits.get(key, {}).get("tries", 0) >= RETRY_LIMIT and not answered
        if (down and key in recorded) or suspect:
            counts["waiting"] += 1
            continue
        rec, asked = read_once(msg, graph=graph, cfg=cfg, chat=chat)
        if rec is None:
            # Another reader (the mail gate) still holds it: the next
            # tick looks again.
            counts["held"] += 1
            continue
        if not asked:
            # Another reader (the mail gate inside a preprocessor run)
            # stored its record first.
            state["seen"][key] = _iso(_now())
            counts["skipped"] += 1
            continue
        waiting = False
        if rec.get("fault") in (remote_llm.TEXT, remote_llm.SERVER):
            if rec.get("unsent"):
                # Nothing was asked, so the message keeps its place.
                waits.setdefault(key, {})
            else:
                waits[key] = waits.pop(key, {})
                unanswered[key] = rec
            if rec.get("loading"):
                # The server is loading the model: the rest of the pass would
                # only wait or skip too. The message keeps its attempts, and
                # the next tick reads it.
                counts["loading"] += 1
                break
            down = waiting = True
            counts["waiting"] += 1
        elif rec["status"] == "ok" or rec.get("fault") == remote_llm.ANSWER:
            down, answered = False, True
        done += 1
        counts[rec["status"]] += 1
        counts["kept"] += bool(kept_reason(rec))
        if waiting:
            continue
        if rec["status"] == "error":
            n = state["attempts"].get(key, 0) + 1
            state["attempts"][key] = n
            if n < RETRY_LIMIT:
                continue
        state["seen"][key] = rec["ts"]
    for key, rec in unanswered.items() if answered else ():
        wait = waits[key]
        wait["tries"] = wait.get("tries", 0) + 1
        since = _parse(wait.setdefault("since", _iso(now))) or now
        if wait["tries"] < WAIT_TRIES or now - since < WAIT_TIME:
            continue
        # The message ends. Its record says that its text is the cause, so
        # no reader asks for it again as mail of an outage.
        counts["loading" if rec.get("loading") else "waiting"] -= 1
        remote_llm.append(EXTRACTIONS, {**{k: v for k, v in rec.items() if k != "loading"},
                                        "fault": remote_llm.TEXT})
        state["seen"][key] = rec["ts"]
    return counts


OWN_SENT_KEEP = timedelta(days=30)
SENT_BOOTSTRAP = timedelta(days=365)
SENT_OVERLAP = timedelta(days=1)


def _note_sends(st: dict, msgs: list[dict], user: set[str], *, graph, now: datetime) -> int:
    """Record what the user sent, from Sent Items alone: the threads he
    wrote in (`sent_threads` in the tick state, {conversation id: his latest
    send}, OWN_SENT_KEEP), and the people he wrote to (the engaged store,
    privacy_rules.note_engaged). Both lift a keep level, so a sender line in
    another folder only says that it is time to look (`sent_due`), and an
    automatic reply counts for neither. Returns the number of new people.

    The store is the one record of whom the user wrote to that counts for a
    keep level (the style profiles are resident space), so it starts from a
    year of Sent Items. That is read once: when there is no store yet, and
    when the stored state was made by another rule (`sent_rule`), whose
    entries count for nothing. A failure leaves the state as it was, lifts
    nothing new, and the next tick tries again."""
    fresh = st.get("sent_rule") != privacy_rules.SENT_RULE or not privacy_rules.engaged_current()
    if any(own_mail.from_line_names(m, user) and not m.get("isDraft") for m in msgs):
        st["sent_due"] = True
    if not fresh and not st.get("sent_due"):
        return 0
    since = now - SENT_BOOTSTRAP
    if not fresh:
        since = max(since, (_parse(st.get("sent_read") or "") or since) - SENT_OVERLAP)
    threads = {} if fresh else dict(st.get("sent_threads") or {})
    people: dict[str, str] = {}
    ids = set()
    try:
        for m in _sent_since(graph, since):
            if not own_mail.from_line_names(m, user) or m.get("isDraft") or own_mail.delivered(m):
                continue
            ids.add(m.get("id"))
            if own_mail.automatic(m):
                continue
            conv, at = m.get("conversationId") or "", m.get("sentDateTime") or ""
            if conv and at > str(threads.get(conv) or ""):
                threads[conv] = at
            for a in _addrs(m.get("toRecipients")) + _addrs(m.get("ccRecipients")):
                if a not in user and at > people.get(a, ""):
                    people[a] = at
        new = privacy_rules.note_engaged(people, fresh=fresh)
        if fresh:
            _keep_own_records(ids)
    except Exception as e:
        print(f"mail_privacy: the sent mail was not recorded: {str(e)[:120]}", file=sys.stderr)
        return 0
    cutoff = _iso(now - OWN_SENT_KEEP)
    st["sent_threads"] = {c: t for c, t in threads.items() if str(t) >= cutoff}
    st.update(sent_rule=privacy_rules.SENT_RULE, sent_read=_iso(now), sent_due=False)
    for old in ("own_sent", "engaged_seeded", "engaged_days"):
        st.pop(old, None)
    return new


def _keep_own_records(sent_ids: set) -> int:
    """Store the user's own records whose key does not say that the message
    was sent (load_index leaves those out) once more under the key that
    does, for the messages in Sent Items. No model call."""
    have, old = set(), {}
    for rec in remote_llm.read(EXTRACTIONS):
        key = str(rec.get("key") or "")
        if key.endswith(SENT_KEY):
            have.add(key)
        elif rec.get("own") and rec.get("id") in sent_ids and not rec.get("alias_of") \
                and rec.get("conversation_id") and rec.get("received"):
            if (old.get(key) or {}).get("status") != "ok" or rec.get("status") == "ok":
                old[key] = rec
    old = {k: r for k, r in old.items() if k + SENT_KEY not in have}
    for key, rec in old.items():
        remote_llm.append(EXTRACTIONS, dict(rec, key=key + SENT_KEY))
    return len(old)


def _no_reader(cfg: dict) -> str:
    """Why no pass over the mail runs now, or ''. The gate can be on with no
    model to read for it: the file that names the model cannot be read."""
    if not remote_llm.reading("mail", cfg):
        return "mail switch is off"
    if cfg.get("keep_unread") and not cfg.get("endpoint"):
        return f"{remote_llm.CONFIG_FILE} cannot be read"
    return ""


def tick(*, graph=None, chat=None, now: datetime | None = None) -> dict:
    cfg = remote_llm.config()
    # The privacy labels need no mail: they are written whether or not the
    # rest of this tick can run.
    labels = sync_levels()
    why = _no_reader(cfg)
    if why:
        return {"skipped": why}
    graph = graph or _default_graph()
    now = now or _now()
    try:
        with _tick_lock():
            st = load_state()
            last = _parse(st.get("last_tick") or "")
            since = (last - TICK_OVERLAP) if last else (now - FIRST_LOOKBACK)
            msgs = _received_since(graph, since)
            user = _user_addresses()
            read = st.get("sent_read")
            engaged = _note_sends(st, msgs, user, graph=graph, now=now)
            if st.get("sent_read") != read:
                # The keep levels read the threads from the stored state.
                save_state(st)
                privacy_rules.reset()
            if not st.get("privacy_seeded") and privacy_rules.ensure_seeded() is not None:
                # The built-in keep rules, seeded once into the owner's
                # privacy store, where `preferences.py list --scope privacy`
                # shows them.
                st["privacy_seeded"] = _iso(now)
            counts = run_pass(msgs, graph=graph, cfg=cfg, state=st, cap=TICK_CAP,
                              user=user, chat=chat, now=now)
            if engaged:
                counts["engaged_new"] = engaged
            # Mail that left the mailbox waits no more.
            listed = {message_key(m) for m in msgs}
            st["waits"] = {k: n for k, n in st["waits"].items() if k in listed}
            # A capped pass, one that met a message another reader still
            # held, one the model's load stopped, or one with mail the
            # server did not answer for, leaves the clock where it was, so
            # the next tick picks up the rest.
            if counts["ok"] + counts["error"] < TICK_CAP and not (
                    counts["held"] or counts["loading"] or counts["waiting"]):
                st["last_tick"] = _iso(now)
            elif not last:
                # A first tick with mail left to read: the clock starts where
                # this tick's listing did.
                st["last_tick"] = _iso(since + TICK_OVERLAP)
            save_state(st)
    except _Busy:
        return {"skipped": "another pass is running"}
    out = {"listed": len(msgs), **counts, "labels": labels}
    if remote_llm.enforcing("mail", cfg):
        try:
            out["kept_rows"] = sync_kept_rows(now=now)
        except Exception as e:
            out["kept_rows"] = {"error": str(e)[:200]}
        try:
            out["briefs"] = sync_briefs(graph=graph, chat=chat, now=now,
                                        own_sent=st.get("sent_threads") or {})
        except Exception as e:
            out["briefs"] = {"error": str(e)[:200]}
    if chat is None:
        # Home's stored briefings: a row whose thread just got a new message,
        # or a row written since (from chat too), gets its briefing again on
        # the owner's own model, a few per tick (home_deeper.refresh). A pass
        # with a stand-in model (a test, a backtest) writes none.
        try:
            import home_deeper
            out["home_briefings"] = home_deeper.refresh()
        except Exception as e:
            out["home_briefings"] = {"error": str(e)[:200]}
        # A case (a letter someone asked for) whose mail, state, dates or
        # materials changed gets its briefing again (case_briefing.refresh).
        try:
            import case_briefing
            out["case_briefings"] = case_briefing.refresh()
        except Exception as e:
            out["case_briefings"] = {"error": str(e)[:200]}
    try:
        import ghost_week
        tw = ghost_week.tripwire(now=now, cfg=cfg)
        if tw.get("alerts"):
            out["tripwire"] = tw
    except Exception as e:
        out["tripwire"] = {"error": str(e)[:200]}
    return out


def backfill(days: int, *, graph=None, chat=None) -> dict:
    cfg = remote_llm.config()
    why = _no_reader(cfg)
    if why:
        return {"skipped": why}
    graph = graph or _default_graph()
    start = _now()
    try:
        with _tick_lock():
            st = load_state()
            # Ticks resume from the moment the backfill began, so mail
            # that arrives while it runs is not skipped.
            if not st.get("last_tick"):
                st["last_tick"] = _iso(start)
            save_state(st)
            msgs = _received_since(graph, start - timedelta(days=days))
            counts = dict.fromkeys(PASS_COUNTS, 0)
            user = _user_addresses()
            for i in range(0, len(msgs), 25):
                part = run_pass(msgs[i:i + 25], graph=graph, cfg=cfg, state=st, cap=None,
                                user=user, chat=chat)
                for k in counts:
                    counts[k] += part[k]
                save_state(st)
    except _Busy:
        return {"skipped": "another pass is running"}
    return {"listed": len(msgs), **counts}


def redo_withheld(days: int = 8, *, graph=None, chat=None) -> dict:
    """Re-extract every message an earlier version held back from the
    remote model: their keys leave the seen set, then a backfill over
    `days` picks them up. The new record supersedes the old one."""
    why = _no_reader(remote_llm.config())
    if why:
        return {"skipped": why}
    keys = {k for k, r in load_index()["by_key"].items() if r.get("status") == "withheld"}
    try:
        with _tick_lock():
            st = load_state()
            for k in keys:
                st["seen"].pop(k, None)
            save_state(st)
    except _Busy:
        return {"skipped": "another pass is running"}
    res = backfill(days, graph=graph, chat=chat)
    res["redone"] = len(keys)
    return res


# ── the index of what has been extracted ──────────────────────────────

_INDEX_CACHE: dict = {"mtime": None, "index": None}


def load_index() -> dict:
    """{"by_id": {id: rec}, "by_conv": {conv: [rec, ...]}} over the
    latest record per message key. Every id a key's records carry maps
    to that one record: Outlook mints a new id when a message moves, and
    a copy in a second folder shares the key, so a reader that looks up
    either id finds the record instead of asking the model again. Cached
    by file mtime for the long-running mediator.

    A record marked `own` counts only under a key that says the mailbox
    showed the message as sent (SENT_KEY). `old_own` names the threads that
    hold one that does not, for sync_briefs to read again."""
    path = remote_llm.store_dir() / EXTRACTIONS
    try:
        st = path.stat()
    except FileNotFoundError:
        return {"by_id": {}, "by_conv": {}, "by_key": {}, "old_own": set()}
    # The key is the modification time and the size: two appends inside
    # one timestamp tick (a filesystem with coarse stamps, a fast run)
    # would otherwise serve the earlier index for the later file.
    mtime = (st.st_mtime_ns, st.st_size)
    if _INDEX_CACHE["mtime"] == mtime and _INDEX_CACHE["index"] is not None:
        return _INDEX_CACHE["index"]
    by_key, ids, old = {}, {}, {}
    for rec in remote_llm.read(EXTRACTIONS):
        k = rec.get("key")
        if k and rec.get("own") and not str(k).endswith(SENT_KEY):
            old[k] = rec.get("conversation_id")
            continue
        if k:
            prev = by_key.get(k)
            if prev is None or prev.get("status") != "ok" or rec.get("status") == "ok":
                by_key[k] = rec
            if rec.get("id"):
                ids.setdefault(k, set()).add(rec["id"])
    by_id, by_conv = {}, {}
    for k, rec in by_key.items():
        for mid in ids.get(k, ()):
            by_id[mid] = rec
        if rec.get("id"):
            by_id[rec["id"]] = rec
        if rec.get("conversation_id"):
            by_conv.setdefault(rec["conversation_id"], []).append(rec)
    index = {"by_id": by_id, "by_conv": by_conv, "by_key": by_key,
             "old_own": {c for k, c in old.items() if c and k + SENT_KEY not in by_key}}
    _INDEX_CACHE.update(mtime=mtime, index=index)
    return index


def _kept(rec: dict, *, index: dict | None = None, ctx: dict | None = None) -> bool:
    """Kept on the machine (level local): the cron lanes drop it and the
    mediator refuses a cron read of it. A facts or summary record is not:
    it passes as its level's view."""
    return level_of(rec, index=index, ctx=ctx) == "local"


# ── kept mail that asks for something: a ledger row ───────────────────
# A cron lane never sees a message kept on the machine (release_filter
# prunes it), so an ask in one would reach nothing but the mail digest. The owner's tick
# writes a row for it instead, from the record alone: the subject, the
# remote model's one-line summary, its ask and its deadline, typed by the
# record's state. The message text stays out of Claude's reach. The row
# is not a detector row, so an archive does not close it; it closes when
# the user answers in the thread, when the thread's latest inbound record
# asks nothing more, or by the user's word.

KEPT_PREFIX = "kept-"
KEPT_ROW_LOOKBACK = timedelta(days=14)
KEPT_NOTE_CHARS = 700
_REPLY_PREFIX = re.compile(r"^\s*(?:(?:re|fw|fwd|aw|sv)\s*:\s*)+", re.IGNORECASE)


def kept_row_type(res: dict) -> str:
    """The ledger type for a kept record's ask."""
    state = res.get("state")
    if state == "scheduling" or res.get("scheduling") not in (None, "none"):
        return "scheduling"
    if res.get("deadline"):
        return "deadline"
    if state in ("todo", "decide"):
        return "task"
    return "response_needed"


def _subject_key(subject: str) -> str:
    return re.sub(r"\s+", " ", _REPLY_PREFIX.sub("", subject or "")).strip().lower()


def _domain(addr: str) -> str:
    return (addr or "").rsplit("@", 1)[-1].lower()


def kept_row_fields(rec: dict) -> dict:
    """What a kept record's row carries: the subject, the remote model's
    summary, the ask and the deadline; never the text."""
    res = rec.get("result") or {}
    reason = kept_reason(rec) or "withheld"
    notes = [f"Kept on your machine ({reason}); written by your own model."]
    if res.get("summary"):
        notes.append(str(res["summary"]).strip())
    if res.get("ask"):
        notes.append(f"Ask: {str(res['ask']).strip()}")
    if res.get("deadline"):
        notes.append(f"Due {res['deadline']}" + (f" ({res['deadline_text']})" if res.get("deadline_text") else "") + ".")
    notes.append("The text is in the mail digest; ask in #ea to act on it.")
    return {"type": kept_row_type(res),
            "description": (rec.get("subject") or "(no subject)").strip()[:300],
            "notes": " ".join(notes)[:KEPT_NOTE_CHARS],
            "deadline": res.get("deadline") or "",
            "from_email": rec.get("from") or "",
            "source_message_id": rec.get("id") or "",
            "conversation_id": rec.get("conversation_id") or "",
            "metadata": {KEPT_FIELD: reason, "remote_state": res.get("state"),
                         "kept_received": rec.get("received") or "", "written_by": "remote model"}}


def _kept_row_id(rec: dict) -> str:
    key = rec.get("conversation_id") or rec.get("id") or ""
    return f"{KEPT_PREFIX}{key[-12:]}"


def _latest_in_thread(recs: list[dict], user: set[str]) -> tuple[dict | None, dict | None]:
    """(latest inbound record, latest own record) of one conversation. A
    received message that names the user as its sender is neither."""
    inbound = [r for r in recs if not r.get("own") and r.get("status") == "ok"
               and (r.get("from") or "") not in user]
    own = [r for r in recs if r.get("own")]
    key = lambda r: r.get("received") or ""  # noqa: E731
    return (max(inbound, key=key) if inbound else None, max(own, key=key) if own else None)


def kept_row_plan(index: dict, rows: list[dict], *, user: set[str], now: datetime,
                  lookback: timedelta = KEPT_ROW_LOOKBACK) -> dict:
    """Pure: what sync_kept_rows should write. `rows` are the ledger rows
    that could already cover a kept thread (any status; id, status,
    conversation_id, source_message_id, from_email, description,
    deadline, metadata). Returns {"create": [fields], "update": [(id,
    fields)], "close": [(id, note, signal, evidence_ts)]}."""
    import mail_gate
    by_conv = index.get("by_conv") or {}
    tracked_conv = {r.get("conversation_id") for r in rows if r.get("conversation_id")}
    tracked_msg = {r.get("source_message_id") for r in rows if r.get("source_message_id")}
    open_kept = [r for r in rows if str(r.get("id", "")).startswith(KEPT_PREFIX)
                 and r.get("status") not in ("completed", "closed")]
    plan = {"create": [], "update": [], "close": []}

    # The newest actionable kept record per conversation, inside the window.
    # Applicant mail kept on the machine is the admissions filter's: it is
    # moved to its folder and digested weekly, and is not an obligation.
    # Applicant mail the user has engaged with is not kept on the machine
    # (privacy_rules: the engaged level), so the lanes track it as its view.
    latest: dict[str, dict] = {}
    for rec in (index.get("by_key") or {}).values():
        if rec.get("status") != "ok" or rec.get("own") or not _kept(rec, index=index):
            continue
        if kept_reason(rec) == "admissions":
            continue
        if (rec.get("from") or "").lower() in user or not mail_gate.actionable(rec):
            continue
        got = _parse(rec.get("received") or "")
        if not got or now - got > lookback:
            continue
        res = rec.get("result") or {}
        # A meeting notice whose date has passed is over, not owed.
        if kept_row_type(res) == "scheduling" and res.get("deadline") and \
                str(res["deadline"])[:10] < now.date().isoformat():
            continue
        conv = rec.get("conversation_id") or rec.get("id") or ""
        if conv not in latest or (rec.get("received") or "") > (latest[conv].get("received") or ""):
            latest[conv] = rec

    for conv, rec in sorted(latest.items(), key=lambda kv: kv[1].get("received") or ""):
        fields = kept_row_fields(rec)
        if conv in tracked_conv or rec.get("id") in tracked_msg:
            # A row covers the thread. A kept row of ours learns the newer ask.
            for r in open_kept:
                if r.get("conversation_id") == conv and \
                        (rec.get("received") or "") > str((r.get("metadata") or {}).get("kept_received") or ""):
                    plan["update"].append((r["id"], {"notes": fields["notes"], "deadline": fields["deadline"],
                                                     "kept_received": rec.get("received") or "",
                                                     "last_action": f"{now.date().isoformat()}: a newer message in the thread; the note is its record"}))
            continue
        # The same automated sender nudging again under the same subject
        # (one conversation per notice) folds onto the open row.
        twin = next((r for r in open_kept
                     if _domain(r.get("from_email", "")) == _domain(fields["from_email"])
                     and _subject_key(r.get("description", "")) == _subject_key(fields["description"])), None)
        if twin is not None:
            plan["update"].append((twin["id"], {"notes": fields["notes"], "deadline": fields["deadline"] or twin.get("deadline") or "",
                                                "kept_received": rec.get("received") or "",
                                                "last_action": f"{now.date().isoformat()}: nudged again ({rec.get('received', '')[:10]}); the note is the newer record"}))
            continue
        fields["id"] = _kept_row_id(rec)
        plan["create"].append(fields)
        tracked_conv.add(conv)
        open_kept.append({"id": fields["id"], "status": "open", "conversation_id": conv,
                          "from_email": fields["from_email"], "description": fields["description"],
                          "deadline": fields["deadline"], "metadata": fields["metadata"]})

    # Closure, from the thread's records alone.
    for r in open_kept:
        if r.get("id") in {c["id"] for c in plan["create"]}:
            continue
        recs = by_conv.get(r.get("conversation_id") or "") or []
        inbound, own = _latest_in_thread(recs, user)
        since = str((r.get("metadata") or {}).get("kept_received") or "")
        # Each is a signal for the closure policy, which proposes: a record
        # names no recipients, so the user's message may be a forward, and
        # "asks nothing" is the remote model's reading.
        # A reply that asks them something (a question, a slot length) has
        # put the next move on their side: the row waits, it is not done.
        if own and (own.get("received") or "") > since and \
                not (own.get("result") or {}).get("awaits_reply"):
            plan["close"].append((r["id"], f"the user replied in the thread on {str(own.get('received'))[:10]}",
                                  "user_wrote_in_thread", own.get("received") or ""))
        elif inbound and (inbound.get("received") or "") > since and not mail_gate.actionable(inbound):
            plan["close"].append((r["id"], f"the thread moved on: the latest message ({str(inbound.get('received'))[:10]}) asks nothing",
                                  "llm:mail-tick", inbound.get("received") or ""))
    return plan


def _ledger_rows_for_kept() -> list[dict]:
    import ledger
    con = ledger.guarded_connect(ledger.DB_PATH, read_only=True)
    try:
        con.row_factory = __import__("sqlite3").Row
        out = []
        for r in con.execute("SELECT id, status, conversation_id, source_message_id, from_email, "
                             "description, deadline, metadata FROM ledger"):
            d = dict(r)
            try:
                d["metadata"] = json.loads(d.get("metadata") or "{}")
            except (TypeError, ValueError):
                d["metadata"] = {}
            out.append(d)
        return out
    finally:
        con.close()


def sync_kept_rows(*, now: datetime | None = None, index: dict | None = None,
                   rows: list[dict] | None = None, user: set[str] | None = None,
                   write=None) -> dict:
    """Write the kept-mail rows the plan says to (the tick does this when
    mail is enforced). `write` is a seam: (verb, id, fields) -> None."""
    import ledger
    now = now or _now()
    plan = kept_row_plan(index or load_index(), rows if rows is not None else _ledger_rows_for_kept(),
                         user=user if user is not None else _user_addresses(), now=now)
    done = {"created": [], "updated": [], "closed": [], "errors": []}

    def apply(verb: str, rid: str, fields: dict) -> None:
        if write is not None:
            write(verb, rid, fields)
            return
        if verb == "create":
            rtype = ledger.checked_type(fields["type"], None)
            ledger.lodge({"id": rid, "type": rtype, "status": "open", "description": fields["description"],
                          "from_email": fields["from_email"], "from_name": "",
                          "source_message_id": fields["source_message_id"],
                          "conversation_id": fields["conversation_id"], "deadline": fields["deadline"] or None,
                          "last_action": f"Auto-added by {rtype} check", "notes": fields["notes"],
                          "metadata": fields["metadata"]},
                         by="detector:kept-mail", verb="kept", skip=ledger.INTAKE_SKIPS)
            return
        if verb == "update":
            # A newer nudge on the thread: its note, its date when it gives
            # one, and the record it was read from, in one write.
            ledger.patch(rid, {"notes": fields["notes"],
                               "deadline": lambda cur: (fields.get("deadline") or "") or cur,
                               "last_action": fields["last_action"]},
                         {"kept_received": fields.get("kept_received") or ""},
                         actor="detector:kept-mail", verb="kept",
                         skip={"closed_note": "a nudge updates an open kept row; the line it "
                                              "writes was never kept beside a closing one"})
            return
        db = ledger._get_db()
        try:
            import closure
            closure.settle(db, rid, signal=fields.get("signal") or "llm:mail-tick",
                           actor="mail_privacy", evidence_ts=fields.get("evidence_ts") or "",
                           note=f"{now.date().isoformat()}: auto-closed by the mail tick: {fields['note']}")
            db.commit()
        finally:
            db.close()

    for fields in plan["create"]:
        try:
            apply("create", fields["id"], fields)
            done["created"].append(fields["id"])
        except Exception as e:
            done["errors"].append(f"{fields['id']}: {str(e)[:120]}")
    for rid, fields in plan["update"]:
        try:
            apply("update", rid, fields)
            done["updated"].append(rid)
        except Exception as e:
            done["errors"].append(f"{rid}: {str(e)[:120]}")
    for rid, note, *rest in plan["close"]:
        try:
            apply("close", rid, {"note": note, "signal": rest[0] if rest else "",
                                 "evidence_ts": rest[1] if len(rest) > 1 else ""})
            done["closed"].append(rid)
        except Exception as e:
            done["errors"].append(f"{rid}: {str(e)[:120]}")
    return done


def conversation_level(conv_id: str, index: dict, ctx: dict | None = None) -> str:
    """The strictest keep level among one thread's records; full when it
    has none."""
    level = "full"
    for r in index["by_conv"].get(conv_id) or []:
        level = privacy_rules.stricter(level, level_of(r, index=index, ctx=ctx))
    return level


def conversation_class(conv_id: str, index: dict, ctx: dict | None = None) -> str:
    """kept | confidential | normal | unknown for one thread. `kept` means
    a message of it is kept on the machine (level local): an enforce mode
    keeps the thread from the cron lanes."""
    recs = index["by_conv"].get(conv_id) or []
    if not recs:
        return "unknown"
    if any(_kept(r, index=index, ctx=ctx) for r in recs):
        return "kept"
    if any((r.get("result") or {}).get("sensitivity") == "confidential" for r in recs):
        return "confidential"
    if any(r.get("status") == "ok" for r in recs):
        return "normal"
    return "unknown"


# ── the mediator hook ─────────────────────────────────────────────────

RELEASE_VERBS = {"get-message", "get-conversation", "search-mail", "list-mail",
                 "get-attachments", "scan-attachments", "download-attachment"}
# The unified CLI's Outlook reads are the graph_actions reads they replace
# (an Outlook draft is read with get-message there). Its output carries
# id, conversation_id and the header fields these checks read.
UNIFIED_OUTLOOK_READS = {"search": "search-mail", "get-message": "get-message",
                         "get-draft": "get-message",
                         # an image read fetches an attachment: a cron lane
                         # reads none of a kept thread's
                         "describe-attachment": "download-attachment"}


def as_graph_read(tool: str, verb: str, argv: list) -> tuple[str, str]:
    """(tool, verb) with a mail_actions Outlook read named as its
    graph_actions twin, so every check below covers both CLIs."""
    if (tool == "mail_actions" and verb in UNIFIED_OUTLOOK_READS
            and _flag_value(argv, "--provider") == "outlook"):
        return "graph_actions", UNIFIED_OUTLOOK_READS[verb]
    return tool, verb


# ── Gmail reads: the same rule ────────────────────────────────────────
# A Gmail read through the mediator (gmail_client.py, mail_actions.py
# --provider gmail, or the one graph_actions verb that reads Gmail) is the
# twin of a graph_actions read and passes the same checks: its rows are put in the read shape those checks know
# (gmail_rows), the one rule decides each row's keep level (row_decision),
# and a row kept below full comes back as the keep view an Outlook row
# gets. A row at full comes back as the Gmail verb printed it.
#
# The local model keeps no record of Gmail mail, so every decision is made
# in code from the row itself (its headers and the text it carries). A
# kept row's view needs a record (its summary, its ask, its dates), so the
# local model reads that row at the read (_transient_records, through
# process, the function that reads Outlook mail): the record is used for the
# view, held in this process's memory for the next read of the same text
# and written to no file, and a row the model could not read in time
# comes back as `remote_unread`. With no stored record `sealed` seals no
# ordinary Gmail mail: Gmail takes the keep views alone, in every gate
# mode.
#
# A thread's level has no record to come from either, so the gate reads
# the thread itself, owner-side, before it serves one row of it
# (_gmail_checked_levels): a reply, a draft or a file in a kept thread is
# no more open than the thread, whoever it is addressed to. Text quoted
# or forwarded from someone counts as that person's too (_quoted_people),
# since a forward opens a thread of its own.
GMAIL_READS = {"search": "search-mail", "get-message": "get-message",
               "get-thread": "get-conversation", "get-draft": "get-message",
               "list-attachments": "get-attachments", "download-attachment": "download-attachment"}
UNIFIED_GMAIL_READS = {"search": "search-mail", "get-message": "get-message",
                       "get-draft": "get-message", "describe-attachment": "download-attachment"}
# graph_actions' own Gmail read: a draft as gmail_client's get-draft prints it.
GRAPH_GMAIL_READS = {"get-gmail-draft": "get-message"}
# The threads one search reads to decide its rows; a row of a thread past
# it, or of one that could not be read, is withheld as kept.
GMAIL_SEARCH_THREADS = 25
GMAIL_THREAD_WORKERS = 6
# One thread read of a search gets this long, so the whole search stays
# inside the time a lane waits for the mediator.
GMAIL_SEARCH_THREAD_TIMEOUT_S = 15
# The fields of a Gmail message that make it one: a result with any of them
# and no id is no shape the gate knows.
GMAIL_MESSAGE_KEYS = ("from", "to", "cc", "bcc", "subject", "body", "snippet", "html", "text_parts")
# The fields of a Gmail row that carry message text, or something made
# from it, beyond the ones every view drops (_TEXT_KEYS).
GMAIL_TEXT_KEYS = ("html", "text_parts", "redirects", "remote_resources", "images_hint", "quote_cut")
GMAIL_CHECK_TIMEOUT_S = 45
GMAIL_FILES_REFUSAL = ("The files on this message stay on the user's machine (keep_from_frontier): "
                       "no lane downloads, reads or describes them. The user opens them in Gmail.")


def gmail_read(tool: str, verb: str, argv: list) -> str:
    """The graph_actions read a mediated Gmail read is the twin of, or ''
    for anything else."""
    if tool == "gmail_client":
        return GMAIL_READS.get(verb, "")
    if tool == "mail_actions" and _flag_value(argv, "--provider") == "gmail":
        return UNIFIED_GMAIL_READS.get(verb, "")
    if tool == "graph_actions":
        return GRAPH_GMAIL_READS.get(verb, "")
    return ""


def gated_read(tool: str, verb: str, argv: list) -> bool:
    """True for a read the mail gate checks, on either provider."""
    if gmail_read(tool, verb, argv):
        return True
    tool, verb = as_graph_read(tool, verb, argv)
    return tool == "graph_actions" and verb in RELEASE_VERBS


def _gmail_whole(m: dict) -> dict:
    """The WHOLE_SCORE of a Gmail row: what all its text parts say and whom
    they quote, the HTML form included, since the read shows each of them."""
    parts = m.get("text_parts")
    texts = [t for t in (m.get("body"), *(parts if isinstance(parts, (list, tuple)) else [parts]))
             if isinstance(t, str) and t]
    whole = [admissions_filter.whole_text({"body": {"contentType": kind, "content": t}})
             for kind, t in [*(("text", t) for t in texts),
                             *(("html", t) for t in [*texts, m.get("html")] if isinstance(t, str) and "<" in t)]]
    said = admissions_filter.match(str(m.get("subject") or ""), *whole)
    return admissions_filter.score_mark(said, *whole)


def _gmail_row(m: dict) -> dict:
    """One Gmail row (as gmail_client prints it, or mail_actions) in the
    shape the keep checks read: `from` as an address and a name, `to` and
    `cc` as address lists, `id`, `conversation_id` and `received`, and no
    text field outside _TEXT_KEYS."""
    from email.utils import parsedate_to_datetime
    out = {k: v for k, v in m.items() if k not in GMAIL_TEXT_KEYS}
    frm, others = m.get("from"), []
    if isinstance(frm, str):
        shown = str(m.get("from_name") or "")
        name, addr, others = address_lines.sender(frm, shown)
        out["from"] = {"address": (addr or frm).strip().lower(), "name": shown or name}
    for k in address_lines.LINES:
        if isinstance(m.get(k), str):
            out[k] = [a.strip().lower() for _n, a in address_lines.people(m[k])]
    if others:
        out["bcc"] = [*(out.get("bcc") or []), *(a.lower() for a in others)]
    if out.get("bcc"):
        # a draft's hidden recipients count as people on the message, and so
        # do the addresses beside the sender's on the From line
        out["participants"] = list(out["bcc"])
    out["id"] = str(m.get("id") or m.get("message_id") or "")
    out["conversation_id"] = str(m.get("conversation_id") or m.get("thread_id") or "")
    out.update(_gmail_whole(m))
    out[own_mail.SENT_COPY] = m.get(own_mail.SENT_COPY) is True
    if "DRAFT" in (m.get("label_ids") or m.get("labelIds") or ()):
        # Gmail marks a draft by its label alone: the owner's unsent text
        # is a draft to every check that reads `is_draft`.
        out["is_draft"] = True
    if not out.get("received"):
        try:
            when = parsedate_to_datetime(str(m.get("date") or ""))
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            out["received"] = when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except (TypeError, ValueError):
            out["received"] = ""
    return out


def gmail_rows(verb: str, data):
    """A Gmail read's JSON in the read shape of its graph_actions twin
    (`verb`): one message, a thread ({"conversation_id", "messages"}) or a
    list of rows. A row with no id (a note, an error) stays as it is,
    unless it holds a message's fields: that is no shape the gate knows,
    and ValueError refuses the read."""
    def row(m):
        if not isinstance(m, dict):
            return m
        if m.get("id") or m.get("message_id"):
            return _gmail_row(m)
        if not m.get("error") and any(m.get(k) for k in GMAIL_MESSAGE_KEYS):
            raise ValueError("a message with no id")
        return m
    if isinstance(data, list):
        return [row(m) for m in data]
    if not isinstance(data, dict) or data.get("error"):
        return data
    if verb == "get-conversation":
        return {**data, "conversation_id": str(data.get("conversation_id") or data.get("thread_id") or ""),
                "messages": [row(m) for m in data.get("messages") or []]}
    return row(data)


def _gmail_restore(verb: str, original, shaped, served):
    """`served` (the gate's answer for `shaped`) with every row the gate
    left alone put back as the Gmail verb printed it (`original`)."""
    def pairs(a, b):
        if verb == "get-conversation" and isinstance(a, dict) and isinstance(b, dict):
            return list(zip(a.get("messages") or [], b.get("messages") or []))
        if isinstance(a, list) and isinstance(b, list):
            return list(zip(a, b))
        return [(a, b)]
    same = {}
    for o, s in pairs(original, shaped):
        if isinstance(s, dict) and s.get("id"):
            same[s["id"]] = (json.dumps(s, sort_keys=True, default=str), o)

    marks = ("_note", "sealed")

    def words(r, keys=("_note", "body", "text", "preview")):
        # The gate's own lines name the mailbox the user opens.
        if not isinstance(r, dict):
            return r
        return {k: (v.replace("in Outlook", "in Gmail") if k in keys and isinstance(v, str) else v)
                for k, v in r.items()}

    def back(r):
        hit = same.get(r.get("id")) if isinstance(r, dict) else None
        if not hit:
            return words(r)
        plain = {k: v for k, v in r.items() if k not in marks}
        if json.dumps(plain, sort_keys=True, default=str) != hit[0]:
            return words(r)   # a keep view: none of its text is the sender's
        # the row passed as it was; a note the gate added stays with it
        if not isinstance(hit[1], dict):
            return hit[1]
        return {**hit[1], **words({k: r[k] for k in marks if k in r})}
    if verb == "get-conversation" and isinstance(served, dict):
        return {**words(served, ("_note",)), "messages": [back(m) for m in served.get("messages") or []]}
    if isinstance(served, list):
        return [back(m) for m in served]
    return back(served)


_QUOTE_HEADS = (
    # a forwarded or pasted message's header lines
    re.compile(r"^[ \t>]*(?:From|To|Cc|Bcc|Sender|Reply-To)[ \t]*:[^\n]*$", re.I | re.M),
    # a reply's attribution line, which a mail program may wrap
    re.compile(r"^[ \t>]*On\b[^\n]{0,300}(?:\n[^\n]{0,300})?\bwrote[ \t]*:", re.I | re.M),
)
QUOTED_PEOPLE_CAP = privacy_rules.QUOTED_FROM_CAP


def _quoted_people(*texts) -> list[str]:
    """The addresses named where a text quotes or forwards other mail: on
    its header lines (From, To, Cc) and on a reply's "On ... wrote:"
    line. Text from those people rides in the message, whoever sent it. No
    more than one over QUOTED_PEOPLE_CAP come back, which _people_level
    reads as too many to decide."""
    out: dict[str, None] = {}
    for text in texts:
        if isinstance(text, (list, tuple)):
            text = "\n".join(str(t) for t in text)
        if not isinstance(text, str) or "@" not in text:
            continue
        for rx in _QUOTE_HEADS:
            for hit in rx.finditer(text):
                out.update((a.lower(), None) for a in _addresses(hit.group(0)))
                if len(out) > QUOTED_PEOPLE_CAP:
                    return list(out)[:QUOTED_PEOPLE_CAP + 1]
    return list(out)


def _gmail_quoted(m: dict) -> list[str]:
    """_quoted_people over every text field of one Gmail row as its verb
    printed it."""
    if not isinstance(m, dict):
        return []
    return _quoted_people(m.get("body"), m.get("text"), m.get("snippet"), m.get("text_parts"), m.get("html"))


def _people_level(people, index: dict, cfg: dict, ctx: dict) -> str:
    """The strictest keep level among `people` (addresses), each decided
    as the sender of a message would be; the user's own addresses count
    for nothing. More people than QUOTED_PEOPLE_CAP are not decided one by
    one: the text stays on the machine."""
    people = list(people or ())
    if len(people) > QUOTED_PEOPLE_CAP:
        return "local"
    level = "full"
    for a in people:
        if a in (ctx.get("user") or set()):
            continue
        level = privacy_rules.stricter(
            level, row_decision({"from": {"address": a, "name": ""}, "to": [], "cc": []}, index, cfg,
                                {**ctx, "thread_levels": {}})[1]["level"])
        if level == "local":
            break
    return level


# ── an Outlook message's files: decided from the message ──────────────
# A file verb's output names no sender, so the gate decides it before it
# runs, from the message and its thread as it does a Gmail file: a record
# of the message that keeps its files refuses at once, and otherwise the
# thread is read here, owner-side, in one Graph request. The message is in
# that answer, with every other message of the thread, drafts included. A
# message whose thread is not known yet, or that is not in the thread its
# id was last seen with, takes one request more. The rows are held for a
# moment in this process's memory, so the files of one message cost one
# check; nothing is written.
#
# A message id changes when the message moves. The id asked for is looked
# up in the mailbox itself, and a message with no record under the id it
# has now is decided from its own headers and text. Every record of the
# thread counts beside the messages, so a record under an earlier id only
# ever keeps the files closer.
FILE_CHECK_S = 20.0          # one check: its Graph requests and the reading of the thread
FILE_HELD_S = 60.0           # a checked thread serves the next file this long
FILE_HELD_CAP = 6
SEEN_CONVS_CAP = 4000
_FILE_THREADS: "dict[str, tuple[float, list]]" = {}   # conversation id -> (read at, messages)
_SEEN_CONVS: "dict[str, str]" = {}                    # message id -> conversation id, from served reads
_SEEN_CONVS_LOCK = threading.Lock()                   # reads are logged on several threads


def _note_convs(pairs) -> None:
    """Remember the thread of each message a read served, so the check of
    a file of one reads the thread at once."""
    with _SEEN_CONVS_LOCK:
        for mid, conv in pairs:
            if mid and conv:
                _SEEN_CONVS.pop(mid, None)
                _SEEN_CONVS[mid] = conv
        while len(_SEEN_CONVS) > SEEN_CONVS_CAP:
            _SEEN_CONVS.pop(next(iter(_SEEN_CONVS)))


def _thread_to_check(conv: str, graph, **limits) -> list[dict]:
    """The messages of one thread, Graph-shaped, read owner-side. Raises
    when the thread cannot be read whole."""
    if hasattr(graph, "conversation_to_check"):
        msgs, cut = graph.conversation_to_check(conv, **limits)
    else:
        msgs, cut = graph.get_conversation_messages(conv, top=100)
    if cut:
        raise RuntimeError("the thread is too long to check")
    return [m for m in msgs or [] if isinstance(m, dict)]


def _message_in_thread(mid: str, conv: str, graph, **limits) -> tuple[dict, list[dict]]:
    """(the message, every message of its thread) for one message id."""
    now = time.monotonic()
    for c in [c for c, (at, _rows) in list(_FILE_THREADS.items()) if now - at > FILE_HELD_S]:
        _FILE_THREADS.pop(c, None)
    for _at, rows in list(_FILE_THREADS.values()):
        hit = next((m for m in rows if m.get("id") == mid), None)
        if hit is not None:
            return hit, rows
    graph = graph or _default_graph()
    rows = _thread_to_check(conv, graph, **limits) if conv else []
    hit = next((m for m in rows if m.get("id") == mid), None)
    if hit is None:
        hit = (graph.message_to_check(mid, **limits) if hasattr(graph, "message_to_check")
               else graph.get_message_full(mid))
        if not isinstance(hit, dict) or not hit.get("id"):
            raise RuntimeError("the message could not be read")
        own_conv = str(hit.get("conversationId") or "")
        if own_conv != conv or not conv:
            conv = own_conv
            rows = _thread_to_check(conv, graph, **limits) if conv else []
        if not any(m.get("id") == hit["id"] for m in rows):
            rows = [*rows, hit]
    if conv:
        _FILE_THREADS.pop(conv, None)
        _FILE_THREADS[conv] = (now, rows)
        while len(_FILE_THREADS) > FILE_HELD_CAP:
            _FILE_THREADS.pop(next(iter(_FILE_THREADS)), None)
    return hit, rows


def _check_row(m: dict) -> tuple[dict, list[str]]:
    """(one Graph message in the read shape the keep checks read, the
    people its text quotes), held with the message. Its hidden recipients
    and the account that sent it for someone count as people on it, and
    that account is the sender where `from` is empty. Raises where a person
    the decision needs has no mail address: a message that names no sender
    and any person given by a directory name. A draft is the user's own
    writing, so its sender needs none."""
    if "_checked" in m:
        return m["_checked"]
    import admissions_filter as af
    sender = _addr(m.get("sender"))
    who = m.get("from") if _addr(m.get("from")) else m.get("sender")
    frm = _addr(who)
    if m.get("isDraft"):
        sender, frm = (a if "@" in a else "" for a in (sender, frm))
    to, cc, bcc = (_addrs(m.get(k)) for k in ("toRecipients", "ccRecipients", "bccRecipients"))
    if "@" not in frm and not (m.get("isDraft") and not frm):
        raise RuntimeError("a message of the thread names no sender")
    if any(a.startswith("/") and "@" not in a for a in (sender, *to, *cc, *bcc)):
        raise RuntimeError("a person on the thread has no mail address")
    body = m.get("body") if isinstance(m.get("body"), dict) else {}
    text = af.whole_text(m) if body.get("content") else str(m.get("bodyPreview") or "")
    row = {**af.whole_score(m, ""), "id": str(m.get("id") or ""), "subject": m.get("subject") or "",
           "from": {"address": frm, "name": str(((who or {}).get("emailAddress") or {}).get("name") or "")},
           "to": to, "cc": cc, "participants": bcc + ([sender] if sender and sender != frm else []),
           "received": m.get("receivedDateTime") or m.get("sentDateTime") or "",
           "conversation_id": m.get("conversationId") or "", "text": text,
           "is_draft": bool(m.get("isDraft")), "parentFolderId": m.get("parentFolderId") or ""}
    m["_checked"] = (row, row["participants"] + _quoted_people(*_whole_texts(body, text)))
    return m["_checked"]


def _whole_texts(body: dict, text: str) -> list[str]:
    """A Graph body's text with its quoted history, line by line. A line
    break in HTML source is a space, except where the text is laid out by
    hand, so HTML is read both ways."""
    content = str(body.get("content") or "").replace("\xa0", " ")
    if str(body.get("contentType") or "").lower() != "html":
        return [text, content]
    import admissions_filter as af
    return [text, af.html_to_text(re.sub(r"\s+", " ", content)), af.html_to_text(content)]


def _records_keep_files(conv: str, index: dict, ctx: dict) -> bool:
    return any(decision_of(r, index=index, ctx=ctx)["files_kept"] for r in index["by_conv"].get(conv) or [])


def file_decision(mid: str, *, conv: str = "", index: dict, cfg: dict, ctx: dict,
                  lane: str | None = None, graph=None) -> dict:
    """The keep decision for the files of one message, from the message and
    its thread as they are in the mailbox: the strictest level of the
    message, of every message in its thread and of the people their text
    quotes; `files_kept` below full, and where any message or record of the
    thread keeps its files at every level. Raises when the mail cannot be
    read, does not say who sent it (_check_row) or takes longer than
    FILE_CHECK_S."""
    rec = index["by_id"].get(mid) or {}
    conv = conv or str(rec.get("conversation_id") or "") or _SEEN_CONVS.get(mid, "")
    deadline = time.monotonic() + FILE_CHECK_S
    message, thread = _message_in_thread(mid, conv, graph, lane=lane, deadline=deadline)
    conv = str(message.get("conversationId") or "")
    level, files, plain = "full", False, {**ctx, "thread_levels": {}, "read_rows": {conv: [_check_row(m)[0] for m in thread]}}
    people: dict[str, None] = {}
    for m in thread:
        if time.monotonic() > deadline:
            raise RuntimeError("the thread takes too long to check")
        row, quoted = _check_row(m)
        # A record speaks for the message it was made from, by its own id:
        # two messages of one second share a record key (message_key).
        own = index["by_id"].get(row["id"]) or {}
        by_id = {row["id"]: own} if own.get("id") == row["id"] else {}
        dec = row_decision(row, {**index, "by_id": by_id}, cfg, plain, conv=conv)[1]
        level = privacy_rules.stricter(level, dec["level"])
        files = files or bool(dec.get("files_kept"))
        people.update((a, None) for a in quoted)
        if level == "local":
            break
    if level != "local":
        level = privacy_rules.stricter(level, _people_level(people, index, cfg, ctx))
    files = files or level != "full" or (bool(conv) and _records_keep_files(conv, index, ctx))
    return {**_FULL, "level": level, "reason": "" if level == "full" else "kept thread",
            "files_kept": files}


def _gmail_cli(script: str, argv: list, timeout: float = 0) -> dict:
    """One Gmail read by this owner process itself (never through the
    lane), as JSON."""
    cmd = [sys.executable, str(Path(__file__).resolve().parent / script), *argv]
    env = {k: v for k, v in os.environ.items() if k not in ("EA_FORCE_MEDIATE", "EA_MEDIATED_VERB")}
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout or GMAIL_CHECK_TIMEOUT_S, env=env)
    data = json.loads(p.stdout or "null")
    if p.returncode or not isinstance(data, dict) or data.get("error"):
        raise RuntimeError("the mail could not be read")
    return data


def _gmail_thread(thread_id: str, account: str, timeout: float = 0) -> dict:
    """One Gmail thread as gmail_client.py get-thread prints it, read
    owner-side: the rows a thread's keep level is decided from."""
    if not thread_id or not account:
        raise RuntimeError("the thread could not be read")
    data = _gmail_cli("gmail_client.py", ["get-thread", "--email", account, "--thread-id", thread_id],
                      timeout)
    if not isinstance(data.get("messages"), list):
        raise RuntimeError("the thread could not be read")
    return data


def _gmail_thread_level(thread: dict, thread_id: str, index: dict, cfg: dict, ctx: dict) -> str:
    """The strictest keep level among the rows of a thread read owner-side
    and the people their text quotes."""
    level = "full"
    rows = [(m, _gmail_row(m)) for m in thread.get("messages") or [] if isinstance(m, dict)]
    plain = {**ctx, "thread_levels": {}, "read_rows": {thread_id: [row for _m, row in rows]}}
    for m, row in rows:
        level = privacy_rules.stricter(level, row_decision(row, index, cfg, plain,
                                                           conv=thread_id)[1]["level"])
        level = privacy_rules.stricter(level, _people_level(_gmail_quoted(m), index, cfg, ctx))
        if level == "local":
            break
    return level


def mailbox_level(conv: str, mid: str = "", *, index: dict, ctx: dict) -> str:
    """The keep level of one thread, from its messages as they are in the
    mailbox now and the people their text quotes. Raises when they cannot
    be read."""
    import accounts
    cfg = ctx["cfg"]
    if accounts.configured("mail") == "gmail":
        return _gmail_thread_level(_gmail_thread(conv, _gmail_default_account()), conv, index, cfg, ctx)
    if not mid:
        mid = next((str(m["id"]) for m in _thread_to_check(conv, _default_graph()) if m.get("id")), "")
        if not mid:
            raise RuntimeError("the thread could not be read")
    return file_decision(mid, conv=conv, index=index, cfg=cfg, ctx=ctx)["level"]


def _gmail_default_account() -> str:
    try:
        import mail_actions
        return str(mail_actions._gmail_account("") or "")
    except Exception:
        return ""


def _gmail_checked_levels(verb: str, data, levels: dict, gmail: dict, index: dict, cfg: dict,
                          ctx: dict) -> dict:
    """`levels` ({thread id: level}, from the read's own rows) with each
    thread's own level, read owner-side, folded in. One message or draft:
    its thread is read, and a failure raises, which refuses the read. A
    search: its distinct threads are read, GMAIL_SEARCH_THREADS at most,
    and a thread past that or one that cannot be read counts as kept on
    the machine. A thread read is the thread already."""
    out = dict(levels)
    for m in _row_ids(verb, data):
        # what a row quotes or forwards is as closed as the people quoted
        c = str(m.get("conversation_id") or "")
        quoted = (gmail.get("quoted") or {}).get(m.get("id"))
        if c and quoted:
            out[c] = privacy_rules.stricter(out.get(c, "full"), _people_level(quoted, index, cfg, ctx))
    if verb == "get-conversation":
        return out
    want: dict = {}
    for m in _row_ids(verb, data):
        c = str(m.get("conversation_id") or "")
        if c and c not in want and out.get(c, "full") != "local":
            want[c] = str(gmail.get("account") or m.get("account") or "")
    if not want:
        return out
    default = "" if all(want.values()) else _gmail_default_account()
    if verb == "get-message":
        for c, account in want.items():
            thread = _gmail_thread(c, account or default)
            out[c] = privacy_rules.stricter(out.get(c, "full"),
                                            _gmail_thread_level(thread, c, index, cfg, ctx))
        return out
    from concurrent.futures import ThreadPoolExecutor
    read = list(want.items())[:GMAIL_SEARCH_THREADS]

    def fetch(item):
        try:
            return _gmail_thread(item[0], item[1] or default, timeout=GMAIL_SEARCH_THREAD_TIMEOUT_S)
        except Exception:
            return None
    with ThreadPoolExecutor(max_workers=GMAIL_THREAD_WORKERS) as pool:
        threads = list(pool.map(fetch, read))
    for (c, _account), thread in zip(read, threads):
        out[c] = ("local" if thread is None else
                  privacy_rules.stricter(out.get(c, "full"), _gmail_thread_level(thread, c, index, cfg, ctx)))
    for c in list(want)[GMAIL_SEARCH_THREADS:]:
        out[c] = "local"
    return out


def _gmail_message(message_id: str, account: str = "") -> dict:
    """One Gmail message as mail_actions.py prints it, read by this owner
    process itself (never through the lane): the row the gate decides a
    file read from, since a file verb's own output names no sender."""
    argv = ["get-message", "--provider", "gmail", "--message-id", message_id]
    if account:
        argv += ["--account", account]
    data = _gmail_cli("mail_actions.py", argv)
    if not data.get("id"):
        raise RuntimeError("the message could not be read")
    return data


def _gmail_draft_message(draft_id: str, account: str) -> str:
    """The id of the message a Gmail draft is now; '' for no draft id."""
    if not draft_id:
        return ""
    data = _gmail_cli("gmail_client.py", ["get-draft", "--email", account or _gmail_default_account(),
                                          "--draft-id", draft_id])
    if not data.get("message_id"):
        raise RuntimeError("the draft could not be read")
    return str(data["message_id"])


def _gmail_precheck(verb: str, tool: str, argv: list, run_id: str) -> str:
    """'' or the refusal for a Gmail read of a message's files, decided
    before it runs, as release_precheck decides the Outlook twin: no lane
    downloads a file of a message kept below full, a cron lane reads
    nothing of a message kept on the machine, and its list of files goes
    to the owner's own turn alone (_fixed_line). The mediator asks about a
    draft's files too, by its --draft-id (mail_mediator._names_as_count).
    The message is no more open than its thread, which is read here too.
    A message or thread read is decided after it ran, from its own rows
    and its thread (release_filter)."""
    if verb not in ("get-attachments", "download-attachment") or not gate_on():
        return ""
    cron = _cron_lane(run_id)
    if not cron and reads_full(run_turn(run_id)):
        return ""
    try:
        account = _flag_value(argv, "--email" if tool == "gmail_client" else "--account")
        mid = _flag_value(argv, "--message-id") or _gmail_draft_message(_flag_value(argv, "--draft-id"), account)
        if not mid:
            return ""  # the verb's own parser refuses it
        ctx, index = gate_context(remote_llm.config()), load_index()
        cfg = ctx["cfg"]
        message = _gmail_message(mid, account)
        row = _gmail_row(message)
        levels = _gmail_checked_levels("get-message", row, {}, {
            "account": account or str(message.get("account") or ""),
            "quoted": {row["id"]: _gmail_quoted(message)}}, index, cfg, ctx)
        _rec, dec = row_decision(row, index, cfg, {**ctx, "thread_levels": levels})
    except Exception as e:
        return f"The mail gate could not check this read ({str(e)[:120]}); refused."
    if cron and dec["level"] == "local":
        return private_line(ctx) if ctx.get("stated") else KEPT_REFUSAL
    if verb in FILE_VERBS and (dec["level"] != "full" or dec.get("files_kept")):
        return private_line(ctx, files=True) if ctx.get("stated") else GMAIL_FILES_REFUSAL
    if verb == "get-attachments" and dec["level"] == "local" and _fixed_line(run_id):
        return private_line(ctx, files=True) if ctx.get("stated") else GMAIL_FILES_REFUSAL
    return ""


def _walk_ids(obj, conv: str = "", out=None) -> list[tuple[str, str]]:
    """(message id, conversation id) pairs anywhere in a verb's JSON."""
    out = [] if out is None else out
    if isinstance(obj, dict):
        conv = str(obj.get("conversation_id") or obj.get("conversationId") or conv or "")
        mid = obj.get("id") or obj.get("message_id") or ""
        if isinstance(mid, str) and len(mid) > 40:
            out.append((mid, conv))
        for v in obj.values():
            if isinstance(v, (dict, list)):
                _walk_ids(v, conv, out)
    elif isinstance(obj, list):
        for v in obj:
            _walk_ids(v, conv, out)
    return out


def configured_provider() -> str:
    """"gmail" when the install's own mail backend is Gmail (its mail is
    then read through the graph_actions verbs too), else "outlook"."""
    try:
        import accounts
        return "gmail" if accounts.configured("mail") == "gmail" else "outlook"
    except Exception:
        return "outlook"


def _gmail_thread_keys(verb: str, data, index: dict, cfg: dict, ctx: dict) -> dict:
    """{thread id: the strictest keep level among this read's rows of it};
    a row with no thread id counts under its own id."""
    conv = str(data.get("conversation_id") or "") if isinstance(data, dict) else ""
    out: dict = {}
    for m in _row_ids(verb, data):
        key = conv or str(m.get("conversation_id") or "") or str(m.get("id") or "")
        if key:
            out[key] = privacy_rules.stricter(
                out.get(key, "full"), row_decision(m, index, cfg, ctx, conv=conv)[1]["level"])
    return out


def _note_gmail_release(verb: str, run_id: str, stdout: str, model: str,
                        decided: dict | None = None) -> None:
    """note_release for a Gmail read whose graph_actions twin is `verb`:
    one row in the release log with `provider` "gmail", the threads by keep
    level and what the lane read of each. The levels are the ones the read
    itself decided (`decided`, which release_filter filled for this read);
    with the gate not enforcing, the ones the rows give in code, with no
    thread read, and what was read of a row is what its own label says
    (a rule the user stated keeps it there too)."""
    if verb not in SEAL_VERBS or not remote_llm.reading("mail"):
        return
    shown: dict = {}
    if decided:
        by_thread, messages = dict(decided["levels"]), int(decided["messages"])
    else:
        try:
            data = gmail_rows(verb, json.loads(stdout or ""))
        except ValueError:
            return
        cfg = remote_llm.config()
        by_thread = _gmail_thread_keys(verb, data, load_index(), cfg, keep_context(cfg))
        # A row that was served as a keep view says its level itself; the
        # text the rules read is no longer in it.
        import keep_gate
        conv = str(data.get("conversation_id") or "") if isinstance(data, dict) else ""
        for m in _row_ids(verb, data):
            key = conv or str(m.get("conversation_id") or "") or str(m.get("id") or "")
            if key in by_thread:
                label = keep_gate.label_level(m)
                by_thread[key] = privacy_rules.stricter(by_thread[key], label)
                shown[key] = privacy_rules.stricter(shown.get(key, "full"), label)
        messages = len(_row_ids(verb, data))
    enforced = remote_llm.enforcing("mail")
    mode = "enforce" if enforced else remote_llm.mode("mail")
    cron = _cron_lane(run_id)
    turn = None if cron else run_turn(run_id)
    classes: dict[str, int] = {}
    levels: dict[str, int] = {}
    read: dict[str, int] = {}
    items = []
    for c in sorted(by_thread):
        lvl = by_thread[c]
        cls = "kept" if lvl == "local" else "unknown"
        classes[cls] = classes.get(cls, 0) + 1
        levels[lvl] = levels.get(lvl, 0) + 1
        got = served(lvl if enforced else shown.get(c, "full"), mode=mode, cron=cron, turn=turn)
        read[got] = read.get(got, 0) + 1
        items.append((c, lvl, got))
    rid = str(run_id or "")[:64]
    import model_routing
    name = str(model or "").strip()[:40]
    owner = turn is not None
    remote_llm.append(RELEASES, {
        "ts": _iso(_now()), "verb": verb, "provider": "gmail", "run_id": rid,
        "shadow": rid.startswith("shadow-"), "sealed": False,
        "messages": messages, "threads": len(by_thread),
        "classes": classes, "levels": levels,
        "flagged_threads": [c for c, lvl, _got in items if lvl != "full"][:20],
        "model": name or "unknown", "hosted": model_routing.is_hosted(name),
        "owner_turn": owner, "read": read,
    })
    note_read(verb, rid, items, owner_turn=owner, chat_reads=turn.reads if owner else "off",
              mode=mode, model=name)


def note_release(tool: str, verb: str, argv: list, run_id: str, stdout: str,
                 model: str = "", decided: dict | None = None) -> None:
    """Record which threads a mediated mail read handed to a lane, their
    shadow class and keep level, and the model of the turn that read
    them (`model`, the name the turn's request carries, kept as data:
    counted by name, classed by model_routing.is_hosted). A row names its
    `provider`. `decided` is the dict release_filter got for this same
    read, so a row holds the levels its own read was served at, whatever
    other read runs meanwhile. Called by the mediator after it has
    answered; never raises and never changes what the caller received."""
    try:
        gmail = gmail_read(tool, verb, argv)
        if gmail:
            _note_gmail_release(gmail, run_id, stdout, model, decided)
            return
        tool, verb = as_graph_read(tool, verb, argv)
        if tool != "graph_actions" or verb not in RELEASE_VERBS:
            return
        if not remote_llm.reading("mail"):
            return
        try:
            data = json.loads(stdout or "")
        except ValueError:
            data = None
        pairs = _walk_ids(data) if data is not None else []
        _note_convs(pairs)
        index = load_index()
        convs = set()
        for mid, conv in pairs:
            if not conv:
                rec = index["by_id"].get(mid)
                conv = (rec or {}).get("conversation_id", "")
            if conv:
                convs.add(conv)
        for flag in ("--conversation-id", "--message-id"):
            if flag in argv:
                i = argv.index(flag)
                if i + 1 < len(argv):
                    v = str(argv[i + 1])
                    if flag == "--conversation-id":
                        convs.add(v)
                    else:
                        rec = index["by_id"].get(v)
                        if rec and rec.get("conversation_id"):
                            convs.add(rec["conversation_id"])
        classes: dict[str, int] = {}
        levels: dict[str, int] = {}
        read: dict[str, int] = {}
        flagged = []
        ctx = privacy_rules.context()
        mode, cron = remote_llm.mode("mail"), _cron_lane(run_id)
        turn = None if cron else run_turn(run_id)
        items = []
        for c in sorted(convs):
            cls = conversation_class(c, index, ctx)
            classes[cls] = classes.get(cls, 0) + 1
            lvl = conversation_level(c, index, ctx)
            levels[lvl] = levels.get(lvl, 0) + 1
            got = served(lvl, mode=mode, cron=cron, turn=turn)
            read[got] = read.get(got, 0) + 1
            items.append((c, lvl, got))
            if cls in ("confidential", "kept") or lvl != "full":
                flagged.append(c)
        rid = str(run_id or "")[:64]
        import model_routing
        name = str(model or "").strip()[:40]
        owner = turn is not None   # run_turn gives a proof or None
        remote_llm.append(RELEASES, {
            "ts": _iso(_now()), "verb": verb, "provider": configured_provider(), "run_id": rid,
            "shadow": rid.startswith("shadow-"),
            "sealed": mode == "sealed",
            "messages": len(pairs), "threads": len(convs),
            "classes": classes, "levels": levels, "flagged_threads": flagged[:20],
            "model": name or "unknown", "hosted": model_routing.is_hosted(name),
            "owner_turn": owner, "read": read,
        })
        note_read(verb, rid, items, owner_turn=owner, chat_reads=turn.reads if owner else "off",
                  mode=mode, model=name)
    except Exception as e:
        print(f"mail_privacy.note_release: {e}", file=sys.stderr)


def note_read(verb: str, run_id: str, items, *, owner_turn: bool, chat_reads: str, mode: str,
              model: str = "") -> str:
    """The work record's line for one mail read a hosted turn got (a
    `decision` of rule `mail_read`, joined to the turn's record by its run
    id): whether the owner-turn rule applied (the proof was there), his
    setting, and per thread its keep level and what the turn read of it
    (`view`: full text, summary, facts, fixed line, none). An export keeps
    what a hosted model read apart from what only the local model saw.
    Only threads kept below full are recorded (ordinary mail reads the
    same in every turn). Never raises; '' when nothing was written."""
    try:
        items = [(c, lvl, got) for c, lvl, got in items if lvl != "full"]
        if not items:
            return ""
        import item_work
        return item_work.decision(
            "mail_read", run_id=run_id,
            inputs={"verb": verb, "owner_turn": bool(owner_turn), "chat_reads": chat_reads,
                    "mode": mode, "model": model},
            items=[item_work.item(conv=c, keep=lvl, view=got) for c, lvl, got in items[:40]])
    except Exception:
        return ""


# ── enforce and sealed: what a lane's mail read returns ──────────────
# In the `enforce` mode a cron lane (run id `cron-...`) reads no thread
# kept on the machine (level local): a read of one such message or thread
# is refused before it runs, and search and list results lose those rows.
# Every lane, a cron lane or a bot run (a room, a thread, the DM; on Claude,
# Codex or any model), gets a message kept at any level as that level's
# view: the remote model's record in place of the text (local, summary) or
# FACT_FIELDS alone (facts). The chat-reads rule (run_turn, below) refines
# it: at `local` only a chat turn the owner started gets the record, any
# other bot run gets a fixed line; with his `chat_reads` at `full` his own
# turn gets every message as it is. Ordinary mail reads as before. The files of a
# kept message, and of applicant mail at every level, are refused to every
# lane (FILE_VERBS): no download, no PDF scan, no image description. That
# is decided from the message and its thread in the mailbox (file_decision).
#
# In the `ghost` mode the lanes get what `enforce` gives them, and each
# read is sealed on the side, in a thread of its own, so the ghost week
# can grade what sealed mail would have cost (ghost_week.py).
#
# In the `sealed` mode the cron rules hold, and every lane's read of mail
# text comes back as the remote model's record instead: get-message and
# get-conversation carry the summary, the ask, the deadline and the offered
# times in place of the body; search-mail and list-mail lose their previews
# and gain the summary. A message the remote model has not read yet is
# extracted here, inside the mediator, within SEAL_BUDGET_S; past the
# budget it comes back as sender, subject and ids with `remote_unread`.
# One whose record is an error that still waits is asked for again, after
# the others (_read_asks). `read_again` on an unread message says that a
# get-message of it asks for it too.
# The user's own messages in a thread are extracted the same way, so a
# brief of a thread says what he answered. Any failure while sealing
# refuses the read: raw text never passes by accident.

KEPT_REFUSAL = ("This thread is kept on the user's machine (keep_from_frontier). A cron "
                "lane does not read it; the mail digest covers it, and the user can ask "
                "for it in a room or thread.")
FILES_REFUSAL = ("The files on this message stay on the user's machine (keep_from_frontier): "
                 "no lane downloads, scans or describes them. The user opens them in Outlook.")
MAIL_FILE_REFUSAL = ("This file is saved e-mail, or an archive that holds some, and the message it came with does "
                     "not name the people in it (keep_from_frontier): no lane downloads it. The user opens it in "
                     "the mail program.")
ARCHIVE_REFUSAL = ("The machine cannot look through everything in this file, so it cannot tell whether the file holds "
                   "saved e-mail (keep_from_frontier): an archive that is no ZIP file or that a file of another kind "
                   "holds, a password, a rare compression method, damage or too much in it. No lane downloads it. "
                   "The user opens it in the mail program.")
KEPT_NOTE = ("Kept mail: a message marked kept_level is shown as far as its keep level "
             "allows: the remote model's record in place of the text, or its facts alone. "
             "Do not ask for the text; the user reads it in Outlook.")
# The read verbs that hand over a file's content (describe-attachment is
# download-attachment here, as_graph_read).
FILE_VERBS = {"download-attachment", "scan-attachments"}
SEALED_NOTE = ("Sealed mail: the text of each message is replaced by the remote model's "
               "record (summary, ask, deadline, offered times). "
               "The ledger row's thread_brief carries the same facts.")
# Follows either note when a message of the read is unread.
UNREAD_NOTE = ("The remote model has not read a message marked remote_unread. If the message is "
               "also marked read_again, get that message once more in a minute with "
               "get-message; if it is still unread then, ask the user what it says. "
               "Without read_again, a new read does not help now: ask the user.")
_HEADER_KEYS = ("from", "to", "cc", "bcc", "sender", "recipients", "participants")
SEAL_VERBS = {"get-message", "get-conversation", "search-mail", "list-mail"}
SEAL_BUDGET_S = 75.0
SEAL_INLINE_CAP = 12        # threads fetched per sync_briefs pass
INLINE_MSG_CAP = 40         # messages one sealed read extracts inline, within the budget
# A kept Gmail row's record is made at the read (_transient_records), while
# the lane waits, so the read has the local model this long at most; a row
# the model is still reading then comes back `remote_unread`, and its record
# serves the next read from memory.
TRANSIENT_BUDGET_S = 20.0
# Records held in this process's memory, by message id and a digest of the
# text the model was shown. Never written anywhere.
TRANSIENT_KEEP = 400


# A question about mail (mail_ask.py): its answer is the local model's, so
# release_filter leaves it as it is; a cron lane may not ask about a kept
# thread (release_precheck), and the keep level is applied in the verb.
ASK_VERB = ("mail_actions", "ask")


def _cron_lane(run_id: str) -> bool:
    return str(run_id or "").startswith("cron-")


# The chat-reads rule (item_context.reads) at the mediator: a read in a
# chat turn the owner started, proven by the bot's registry of live turns
# (item_context.run_turn, never the run id alone), reads his mail in full
# when his `chat_reads` is `full`: the real text, no seal, no keep view,
# the files of kept mail too. With `chat_reads` `off` such a turn reads as
# a chat read did before (the record at `local`). Every other run is a
# lane on its own: a cron or plugin run as before (a kept thread refused,
# its rows dropped), any other run (a button's turn, a re-run, a forged
# id) gets a fixed line for a message kept on the machine.
FULL_NOTE = ("Full text: the owner started this turn, so his mail reads in full here, kept "
             "mail included. Keep its text out of ledger notes: lanes that run on their own read them.")
FIXED_NOTE = ("Kept mail: a message marked kept_level \"Kept on your machine\" shows its date "
              "alone, because this run did not start from the owner's typed message. Do not ask "
              "for more; say that it needs him.")
FIXED_KEYS = ("id", "message_id", "conversation_id", "conversationId", "received", "receivedDateTime",
              "sent", "sentDateTime", "is_draft", "isDraft")


def run_turn(run_id: str):
    """item_context.run_turn's proof for this run, or None (a cron or
    plugin run, no proof, or the check failed)."""
    if not run_id or _cron_lane(run_id):
        return None
    try:
        import item_context
        return item_context.run_turn(run_id)
    except Exception:
        return None


def _read(level: str, turn) -> str:
    """The level a hosted turn reads mail kept at `level` at (the rule)."""
    try:
        import item_context
        return item_context.reads(level, "hosted", "chat_item", turn=turn)
    except Exception:
        return level if level in privacy_rules.LEVELS else "local"


def reads_full(turn) -> bool:
    """The rule reads everything at full for this turn: his own, with
    `chat_reads` at `full`."""
    return turn is not None and _read("local", turn) == "full"


def _fixed_line(run_id: str) -> bool:
    """This run reads no more than the fixed line of a message kept on the
    machine: a lane on its own. The names of its files are in the record,
    which the owner's own turn gets, and not in the fixed line."""
    return _read("local", run_turn(run_id)) == "local"


def served(level: str, *, mode: str, cron: bool = False, turn=None) -> str:
    """What a read hands a hosted lane of a message kept at `level`
    (item_context.VIEWS): `full` the text, `summary` the record, `facts`,
    `fixed line`, or `none` (a cron lane's kept row, dropped)."""
    if cron and level == "local":
        return "none"
    read = _read(level, None if cron else turn)
    if read == "full":
        return "full" if mode != "sealed" or reads_full(turn) else "summary"
    if read == "local":
        return "fixed line"
    return read


def fixed_view(m: dict, verb: str) -> dict:
    """One message as a lane on its own gets a message kept on the
    machine: its ids, its dates and code's fixed line (keep_gate.kept_line)."""
    import keep_gate
    out = {k: m[k] for k in FIXED_KEYS if k in m}
    day = str(m.get("received") or m.get("receivedDateTime") or m.get("sent") or m.get("sentDateTime") or "")[:10]
    out["text" if verb == "get-conversation" else "body" if verb == "get-message" else "preview"] = \
        keep_gate.kept_line("local", day=day)
    out["kept_level"] = privacy_rules.plain("local")
    return out


def _flag_value(argv: list, flag: str) -> str:
    for i, a in enumerate(argv):
        if a == flag and i + 1 < len(argv):
            return str(argv[i + 1])
        if str(a).startswith(flag + "="):
            return str(a).split("=", 1)[1]
    return ""


_TEXT_KEYS = ("text", "body", "body_type", "body_text", "uniqueBody", "latest_preview",
              "body_preview", "bodyPreview", "preview", "snippet")


def _row_text(row: dict) -> str:
    body = row.get("text") if row.get("text") is not None else row.get("body")
    if isinstance(body, dict):
        body = body.get("content")
    if not body:
        body = next((row.get(k) for k in _TEXT_KEYS if isinstance(row.get(k), str) and row.get(k)), "")
    return str(body or "")


def _keep_text(row: dict) -> str:
    """The text a row's keep level is decided from: all it carries."""
    body = row.get("body") if row.get("text") is None else None
    kind = body.get("contentType") if isinstance(body, dict) else row.get("body_type") if body else ""
    return admissions_filter.whole_text({"body": {"contentType": kind, "content": _row_text(row)}})


def _as_graph(row: dict) -> dict:
    """A read verb's row, or a Graph message, in the Graph shape the keep
    facts read."""
    if "conversationId" in row or "receivedDateTime" in row or "bodyPreview" in row:
        return row
    return _graph_message(row)


def _row_own(row: dict, user: set[str]) -> bool:
    """Whether a row of a read is the user's own writing: a draft of his, or
    a message the mailbox shows as sent by him (own_mail.sent_by_user)."""
    if not own_mail.from_line_names(row, user):
        return False
    if row.get("is_draft") or row.get("isDraft"):
        return True
    try:
        asks = own_mail.SENT_COPY not in row and row.get("parentFolderId")
        return own_mail.sent_by_user(row, user, _default_graph() if asks else None)
    except Exception:
        return False


def _text_counts(rec: dict | None, dec: dict | None, msg: dict, text: str) -> bool:
    """Whether the text a message shows here can keep it closer than its
    record's decision `dec`: its text, or what its reader said of the rest
    (WHOLE_SCORE). A record of applicant mail says all that a text can say,
    with the act of the user that opens it (privacy_rules.OWNER_ACTS), and so
    does one of the user's own message made with the words it quotes. Whom
    the text quotes and who is on the message count for these too
    (_quoted_closer)."""
    if rec is None or dec is None:
        return True
    if dec["level"] == "local":
        return False
    facts = rec.get("keep_facts")
    if not isinstance(facts, dict):
        # Its message could not be read, or it dates from before the facts.
        return True
    if facts.get("topic") or (rec.get("own") and "quoted" in facts):
        return False
    return bool(text.strip() or msg.get(admissions_filter.WHOLE_SCORE))


def _quoted_closer(rec: dict, dec: dict, msg: dict, text: str, *, index: dict, ctx: dict) -> dict:
    """The closest of a record's decision and the one it gives with the
    people on its message here, and the people its text quotes, added to its
    facts. A closer one is noted in `ctx["closer"]`, as text_decision does."""
    if dec["level"] == "local":
        return dec
    facts = facts_of(rec)
    more = privacy_rules.with_quoted(facts, privacy_rules.quoted_people(msg, text, ctx))
    known = facts.get("participants") or []
    more["participants"] = [*known, *(a for a in privacy_rules.participants(msg) if a not in known)]
    if more == {**facts, "participants": known}:
        return dec
    here = decision_of({**rec, "keep_facts": more}, index=index, ctx=ctx)
    if privacy_rules.rank(here["level"]) >= privacy_rules.rank(dec["level"]):
        return dec
    if "closer" in ctx and msg.get("id"):
        ctx["closer"][msg["id"]] = (rec, msg, more)
    return here


def text_decision(rec: dict | None, msg: dict, text: str, cfg: dict, *, index: dict,
                  ctx: dict, own=lambda: False) -> dict:
    """The keep decision for a Graph-shaped message whose text the caller
    holds: the closest of its record's (made from the text its reader had)
    and the one `text` gives, in code. `own()` says whether the message is
    the user's own; it is asked only where the text counts. A decision that
    is closer than the record's is noted in `ctx["closer"]`, where the caller
    has one (_store_closer)."""
    dec = decision_of(rec, index=index, ctx=ctx) if rec is not None else None
    if not _text_counts(rec, dec, msg, text):
        return _quoted_closer(rec, dec, msg, text, index=index, ctx=ctx)
    if rec is not None:
        # What the user opened, he opened by its sender or its thread, and a
        # row can leave these out.
        if not _addr(msg.get("from")):
            msg = {**msg, "from": {"emailAddress": {"address": str(rec.get("from") or ""),
                                                    "name": str(facts_of(rec).get("name") or "")}}}
        if not msg.get("conversationId"):
            msg = {**msg, "conversationId": rec.get("conversation_id") or ""}
    mine = bool((rec or {}).get("own")) or own()
    facts, here = keep_decision(msg, text, cfg, own=mine, ctx=ctx, index=index)
    if privacy_rules.rank(here["level"]) < privacy_rules.rank((dec or _FULL)["level"]) and "closer" in ctx \
            and msg.get("id") and (rec is not None or not (mine or msg.get("is_draft"))):
        ctx["closer"][msg["id"]] = (rec, msg, facts)
    if dec is None or privacy_rules.rank(here["level"]) < privacy_rules.rank(dec["level"]):
        return here
    return {**dec, "files_kept": True} if here["files_kept"] else dec


def row_decision(row: dict, index: dict, cfg: dict, ctx: dict | None = None,
                 *, conv: str = "") -> tuple[dict | None, dict]:
    """(record, keep decision) for one row of a read: the closest of its
    record's decision and the one of the row itself (its headers and the
    text it carries), in code. A thread kept on the machine keeps every row
    of it there."""
    ctx = ctx if ctx is not None else keep_context(cfg)
    mid = row.get("id") or row.get("message_id") or ""
    rec = index["by_id"].get(mid) if mid else None
    msg = _as_graph(row)
    if conv and not msg.get("conversationId"):
        msg = {**msg, "conversationId": conv}
    dec = text_decision(rec, msg, _keep_text(row), cfg, index=index, ctx=ctx,
                        own=lambda: _row_own({**row, "from": msg.get("from")}, ctx.get("user") or set()))
    heads = json.dumps({k: row.get(k) for k in _HEADER_KEYS if k in row}, default=str)
    listed = next((w for w in (remote_llm.keep_reason(a, cfg) for a in _addresses(heads)) if w), "")
    if dec["level"] != "local" and listed:
        dec = {**dec, "level": "local", "reason": listed, "files_kept": True}
    conv = conv or row.get("conversation_id") or row.get("conversationId") or (rec or {}).get("conversation_id") or ""
    if conv and dec["level"] != "local":
        # No row is more open than its thread: the user's own reply in an
        # applicant's thread, or a message no record covers yet, takes the
        # thread's strictest level.
        thread = privacy_rules.stricter(conversation_level(conv, index, ctx),
                                        ((ctx or {}).get("thread_levels") or {}).get(conv, "full"))
        if privacy_rules.rank(thread) < privacy_rules.rank(dec["level"]):
            dec = {**dec, "level": thread, "reason": dec.get("reason") or "kept thread", "files_kept": True}
    return rec, dec


def _store_closer(closer: dict, cfg: dict) -> int:
    """Store what a read showed closer than the store has it ({message id:
    (record, message, facts)}), so the next reader, who may hold less of the
    text or the record alone, decides the same. A message with no record gets
    one that says UNREAD: the local model still reads it as new mail. Returns
    how many were stored. No mail and no model is read."""
    if not closer:
        return 0
    index, stored = load_index(), 0
    for rec, msg, facts in list(closer.values()):
        base = rec if rec is not None else {**_base_record(msg), "status": UNREAD}
        if not (base.get("conversation_id") and base.get("received")):
            continue
        # A message that moved has its record under another id.
        now = index["by_key"].get(base.get("key")) or base
        new = _keep_closest({**now, "id": msg["id"], "keep_facts": facts}, now, cfg)
        if new["keep_level"] != "full":
            remote_llm.append(EXTRACTIONS, new)
            stored += 1
    return stored


def _row_kept(row: dict, index: dict, cfg: dict, ctx: dict | None = None) -> bool:
    return row_decision(row, index, cfg, ctx)[1]["level"] == "local"


def level_view(row: dict, rec: dict | None, dec: dict) -> dict:
    """One row as its keep level hands it to a hosted model: FACT_FIELDS
    alone at facts; below full the record's text (summary, ask, due date,
    offered times, never a verbatim quote) in place of every text field;
    the row itself at full."""
    level = dec.get("level", "full")
    if level == "full":
        return row
    out = {k: v for k, v in row.items() if k not in (*_TEXT_KEYS, admissions_filter.WHOLE_SCORE)}
    if level == "facts":
        out = facts_view(out)
    else:
        import mail_gate
        text = mail_gate.remote_text(rec) if rec and rec.get("status") == "ok" else ""
        for k in [k for k in _TEXT_KEYS if k in row and k not in ("body_type",)] or []:
            out[k] = text
    out["kept_level"] = privacy_rules.plain(level)
    if dec.get("reason"):
        out[KEPT_FIELD] = dec["reason"]
    return out


def release_precheck(tool: str, verb: str, argv: list, run_id: str) -> str:
    """'' or the refusal, decided before the read runs: a cron lane's read
    of one message or thread kept on the machine; and any lane's read of
    the files of a kept message (FILE_VERBS). A question about mail
    (mail_actions ask) is a read of its message or thread here. A read of
    a message's files is decided from the message itself and its thread,
    on Outlook (file_decision) and on Gmail (_gmail_precheck), and so is
    the list of them for a lane on its own (_fixed_line), which gets none
    for a message kept on the machine. It is refused when that cannot be
    done. A chat turn the owner started gets the list with no check. The
    owner's own typed turn that reads his mail in full gets the files with
    no check."""
    gmail = gmail_read(tool, verb, argv)
    if gmail:
        return _gmail_precheck(gmail, tool, argv, run_id)
    if (tool, verb) == ASK_VERB:
        tool, verb = "graph_actions", ("get-conversation" if _flag_value(argv, "--conversation-id")
                                       else "get-message")
    tool, verb = as_graph_read(tool, verb, argv)
    cron = _cron_lane(run_id)
    if tool != "graph_actions" or verb not in RELEASE_VERBS or not (
            cron or verb in FILE_VERBS or (verb == "get-attachments" and _fixed_line(run_id))):
        return ""
    if not gate_on():
        return ""
    files, listing = verb in FILE_VERBS, verb == "get-attachments"
    try:
        if files and not cron and reads_full(run_turn(run_id)):
            return ""
        cfg, index = remote_llm.config(), load_index()
        ctx = privacy_rules.context()
        kept_said, files_said = KEPT_REFUSAL, FILES_REFUSAL
        if by_stated_rules(cfg):
            ctx = privacy_rules.stated(ctx)
            cfg, kept_said, files_said = ctx["cfg"], private_line(ctx), private_line(ctx, files=True)
        conv = _flag_value(argv, "--conversation-id")
        # a unified get-draft names its Outlook message as --draft-id
        mid = _flag_value(argv, "--message-id") or _flag_value(argv, "--draft-id")
        rec = index["by_id"].get(mid) if mid else None
        if files and rec is not None and decision_of(rec, index=index, ctx=ctx)["files_kept"]:
            return files_said
        if cron:
            if rec is not None and _kept(rec, index=index, ctx=ctx):
                return kept_said
            conv = conv or (rec or {}).get("conversation_id", "")
            if conv and conversation_class(conv, index, ctx) == "kept":
                return kept_said
        if not (files or listing) or not mid:
            return ""  # with no message id the verb's own parser refuses it
        dec = file_decision(mid, index=index, cfg=cfg, ctx=ctx,
                            lane="background" if cron else "interactive")
    except Exception as e:
        # one line for each, so the log says how often and for what
        print(f"mail_privacy: read not checked: {tool} {verb}: {str(e)[:120]}", file=sys.stderr)
        return (f"The mail gate could not check this read ({str(e)[:120]}); refused"
                f"{' for a cron lane' if cron else ''}.")
    if files:
        return files_said if dec["files_kept"] else ""
    if dec["level"] != "local":
        return ""
    return kept_said if cron else files_said


# ── a file that is itself mail ────────────────────────────────────────
# A message saved as a file carries its own people and text, and the check
# of a file reads the message the file came with. So the bytes are looked
# at after the download and before a lane gets them, and a mail file stays
# with the user. It is known by its name, its type or its own first bytes.
#
# An archive has one rule: it is handed over only when it was looked
# through completely. A ZIP file, which an Office file is too, is looked
# through when each byte of it belongs to a member, to the directory or to
# the end record, each member unpacks to the size and the checksum the
# directory gives, and each member passes the check of a file. An archive
# in it is a member like any other, down to MAIL_ZIP_DEPTH, and a picture
# an Office file stores with gzip is unpacked. Everything else that is an
# archive, or holds the marks of one, stays with the user.
#
# An OLE file (an old Office file, or an object in a new one) is no archive
# here. Its bytes are searched for an Outlook message, for the name of a
# stored mail file and for a ZIP file that is no part of Office. The
# objects in it are not opened.
#
# The limits are one budget for the whole look, at every depth: a step pays
# for the bytes it copies or unpacks, and each piece of a longer step looks
# at the clock, before the work. The clock counts the look's own work, so
# the answer is the same on a busy machine. The look is for the forms that
# ordinary programs write.
MAIL_FILE_SUFFIXES = (".eml", ".emlx", ".mbox", ".mbx", ".pst", ".ost", ".olm", ".tnef")
MAIL_FILE_NAMES = {"winmail.dat"}
MAIL_FILE_TYPES = {"message/rfc822", "message/global", "application/mbox", "application/ms-tnef",
                   "application/vnd.ms-tnef"}
# An Outlook message file's name and type, which other files have too (a
# robot's message definition): they count for an OLE file alone.
OLE_FILE_SUFFIXES = (".msg", ".oft")
OLE_FILE_TYPES = {"application/vnd.ms-outlook"}
OLE_MAGIC = b"\xd0\xcf\x11\xe0"
MAIL_HEAD_BYTES = 1 << 20
MAIL_ZIP_MEMBERS = 10_000
MAIL_ZIP_BYTES = 128 * 1024 * 1024
MAIL_ZIP_S = 2.0
# A ZIP file of slides that hold a sheet with a drawing is three files deep
# by itself.
MAIL_ZIP_DEPTH = 4
_LINE = re.compile(rb"([^\r\n]*)(?:\r\n|\r|\n|\Z)")
_HEADER_LINE = re.compile(rb"[!-9;-~\x80-\xff]+[ \t]*:")
# The line a mail program puts over a message it forwards: words between
# dashes, a rule, or words with a colon and an empty line after them.
_FORWARD_LINE = re.compile(
    rb"(?:-{4,}[^-\r\n]{1,60}-{4,}|_{4,}|[^:\r\n]{4,60}:[ \t]*(?=(?:\r\n?|\n)[ \t]*[\r\n]))[ \t]*[\r\n]\s*")
_GIT_LINE = rb"[0-9a-f]{40,64} Mon Sep 17 00:00:00 2001\s*?(?:\n|\Z)"
_GIT_PATCH = re.compile(rb"From " + _GIT_LINE)
# The line that starts a message in a mailbox, when it is not a patch's.
_MAILBOX_LINE = re.compile(rb"\nFrom (?!" + _GIT_LINE + rb")[^\n]{0,200}\d\d:\d\d")
_SAVED_PAGE = re.compile(rb"From:\s*<Saved by ", re.I)
_PATCH_SUBJECT = re.compile(rb"Subject:\s*\[", re.I)
# Headers only mail has. A mail program's saved text has fewer of them.
_MAIL_MARKS = {"message-id", "received", "mime-version", "return-path"}
_FROM_LINES, _TO_LINES, _DATE_LINES = {"from", "sender"}, {"to", "cc"}, {"date", "sent"}
# The names of these lines where the mail program speaks another language.
_LINE_NAMES = {name: line for line, names in {
    "from": admissions_filter.FROM_NAMES, "to": "an,à,a,para,pour,aan,till,til",
    "date": "datum,fecha,data",
    "sent": "gesendet,envoyé,enviado,enviado el,enviada,enviada em,inviato,verzonden,skickat,sendt",
    "subject": "betreff,objet,asunto,assunto,oggetto,onderwerp,ämne,emne"}.items() for name in names.split(",")}
# The names of the streams an Outlook message file holds, as they are
# stored, and of the one an Office file with a password holds.
_MSG_STREAMS = re.compile(b"|".join(re.escape(n.encode("utf-16-le")) for n in ("__substg1.0_", "__properties_version1.0")))
_LOCKED_STREAM = re.compile(re.escape("EncryptedPackage".encode("utf-16-le")))
# The start of a mail file an Office file stores as an object: its name.
_STORED_MAIL = re.compile(rb"\x02\0[^\0]{1,260}(?:%s)\0" % "|".join(map(re.escape, MAIL_FILE_SUFFIXES)).encode(), re.I)

_ZIP_START = (b"PK\x03\x04", b"PK\x05\x06")
_ZIP_END = struct.Struct("<4s4H2LH")
_ZIP_ENTRY = struct.Struct("<4s6H3L5H2L")
_ZIP_LOCAL = struct.Struct("<4s5H3L2H")
# The same facts in the 64-bit form, which small files have too: numpy and
# Python write it for a member whose size they do not know yet.
_ZIP_END64 = struct.Struct("<4sQ2H2L4Q")
_ZIP_LOCATOR = struct.Struct("<4sLQL")
_ZIP_WIDE = 0xFFFFFFFF
_ZIP_TAIL = 16
_CHUNK = 1 << 18
# An archive by its name, its type or its bytes. A short mark counts at
# the start of the file; one too long to occur by chance counts anywhere.
# A mark that is a word or a number has more of its header with it.
_ARCHIVE_NAME = re.compile(
    r"\.(zipx?|7z|rar|tar|t?gz|t?bz2?|tbz2|t?xz|lzma|tlz|t?zst|lz4?|lzo|cab|arj|lzh|lha|ace|alz|egg|"
    r"iso|dmg|cpio|deb|rpm|jar|war|wim|sitx?|hqx|zpaq)$")
# Names that scans, meshes and programs have too: they count when the
# bytes are not text, a picture or a PDF.
_ARCHIVE_NAME_OR_NOT = re.compile(r"\.(001|r\d\d|z|br)$")
_PICTURE_START = re.compile(rb"\x89PNG\r\n|\xff\xd8\xff|GIF8[79]a|II\*\0|MM\0\*|BM.{4}\0{4}|RIFF.{4}WEBP|%PDF-|.{128}DICM", re.S)
_NOT_TEXT = re.compile(rb"[^\t\n\x0c\r\x1b -~\x80-\xff]")
_ARCHIVE_TYPE = re.compile(
    r"application/(x-|vnd\.)?(zip|zip-compressed|compress|compressed|7z-compressed|rar|rar-compressed|gzip|"
    r"gzip-compressed|gtar|gtar-compressed|tar|compressed-tar|bzip2?|xz|lzma|lzip|zstd|lz4|lzh|lzh-compressed|lha|"
    r"arj|ace-compressed|cpio|stuffit|ms-cab-compressed|iso9660-image|apple-diskimage|java-archive|debian\.binary-package)$")
_ARCHIVE_START = re.compile(
    rb"\x1f[\x8b\x9d\xa0\x1e]|BZh[1-9](?:1AY&SY|\x17\x72\x45\x38\x50\x90)|\x28\xb5\x2f\xfd|\x04\x22\x4d\x18|LZIP\x01|"
    rb"\x89LZO|\x5d\x00\x00.{2}\xff{3}|MSCF\0|ISc\(|\x60\xea.{2}|.{2}-l[hz][0-9a-z]-.{13}[\0-\3]|.{7}\*\*ACE\*\*|"
    rb"!<arch>\n|07070[12][0-9a-fA-F]{104}|070707[0-7]{70}|\xc7\x71|xar!\0|MSWIM\0|SIT!.{6}rLau|StuffIt \(c\)|"
    rb"\xed\xab\xee\xdb|7kSt\xa0|zPQ[\1\2]|ALZ\x01|EGGA[^\t\n\r -~]|hsqs[^\t\n\r -~]|PK00PK|PK\x07\x08",
    re.S)
_ARCHIVE_MARK = re.compile(
    rb"7z\xbc\xaf\x27\x1c|Rar!\x1a\x07|\xfd7zXZ\0|"
    rb"PK(?:\x05\x06\0\0\0\0|\x03\x04[\x0a-\x3f]\0|\x01\x02..[\x0a-\x3f]\0)", re.S)
# The same marks for an OLE file, where Office stores its own ZIP files: a
# theme, a drawing, a sheet or another document, known by their members. A
# name that a block of the file cuts short in its first letters is no sign.
_ARCHIVE_MARK_IN_OLE = re.compile(
    rb"7z\xbc\xaf\x27\x1c|Rar!\x1a\x07|\xfd7zXZ\0|PK\x03\x04[\x0a-\x3f]\0.{24}(?=[^\0-\x1f]{4})(?!\[Content|"
    rb"(?:_rels|docProps|docMetadata|customX(?:ml|ML)|clipboard|theme|drs|word|xl|ppt|visio|META-INF|Thumbnails|Configurations2|Pictures|"
    rb"ObjectReplacements|Object \d+)/|mimetype|(?:content|styles|meta|settings|tableStyles)\.xml|manifest\.rdf|layout-cache)", re.S)
# A picture an Office file stores with gzip, by its name.
_GZIP_PICTURE = re.compile(r"\.(emz|wmz|svgz)$")


class UncheckedArchive(Exception):
    """An archive that was not looked through completely."""


class _Look:
    """What is left of the limits of one file's look, at every depth."""

    def __init__(self):
        self.until, self.bytes, self.members = time.thread_time() + MAIL_ZIP_S, MAIL_ZIP_BYTES, MAIL_ZIP_MEMBERS

    def take(self, size: int = 0, members: int = 0) -> None:
        """Pay for work before it is done."""
        self.bytes, self.members = self.bytes - size, self.members - members
        if self.bytes < 0 or self.members < 0 or time.thread_time() > self.until:
            raise UncheckedArchive("too much to look through")


def _base_name(name) -> str:
    return str(name or "").strip().rstrip(". ").lower().replace("\\", "/").rsplit("/", 1)[-1]


def _mail_name(name, head: bytes, mime: str = "") -> bool:
    """Whether a file's name or type says saved mail; `head` is its start."""
    n = _base_name(name)
    return (n in MAIL_FILE_NAMES or n.endswith(MAIL_FILE_SUFFIXES) or mime in MAIL_FILE_TYPES
            or ((n.endswith(OLE_FILE_SUFFIXES) or mime in OLE_FILE_TYPES) and head.startswith(OLE_MAGIC)))


def _mail_text(data, look: _Look) -> bool:
    """Whether a file starts as saved mail does: a mailbox, a message's
    header block, or an Outlook store."""
    if data.startswith((b"!BDN", b"\x78\x9f\x3e\x22", b"\xcf\xad\x12\xfe")):
        return True
    head = bytes(data[:MAIL_HEAD_BYTES])
    code = json.detect_encoding(head)         # by its first bytes, with a byte mark or without
    if code.startswith(("utf-16", "utf-32")):
        head = head.decode(code, "replace").encode("utf-8", "replace")
    head = head.removeprefix(b"\xef\xbb\xbf").lstrip()
    for _ in range(4):
        if not (over := _FORWARD_LINE.match(head)):
            break
        head = head[over.end():]
    patch, subject = bool(_GIT_PATCH.match(head)), False
    names, shown, address, page, name = set(), set(), set(), False, ""
    for i, hit in enumerate(_LINE.finditer(head)):
        look.take()
        line = hit[1]
        if i == 0 and re.match(rb"\d+[ \t]*$", line):
            continue                          # an .emlx file starts with its length
        if i < 2 and not names and line.startswith((b"From ", b">From ")):
            continue
        if line[:1] not in (b" ", b"\t") or not names:
            written = line[:100].split(b":", 1)[0]
            try:
                written = written.decode("utf-8").strip()
            except UnicodeDecodeError:
                written = written.decode("cp1252", "replace").strip()
            if not _HEADER_LINE.match(line) and written.lower() not in _LINE_NAMES:
                break
            name = _LINE_NAMES.get(written.lower(), written.lower())
            names.add(name)
            if written[:1].isupper():
                shown.add(name)
            page = page or bool(_SAVED_PAGE.match(line))
            subject = subject or bool(_PATCH_SUBJECT.match(line))
        if b"@" in line:
            address.add(name)
    if patch:                                 # a mailbox, or one message of it, can start as a patch does
        return bool({"received", "return-path"} & names or ("message-id" in names and not subject)
                    or _found(data, _MAILBOX_LINE, look))
    if page and not {"to", "message-id", "received", "return-path"} & names:
        return False                          # a browser's saved web page
    if not _FROM_LINES & names:
        return False
    if _MAIL_MARKS & names:
        return True
    # Text a mail program saved. Its header names have a capital, and it has
    # a date. With an address on both sides and a subject, one of the two
    # is enough. People can be there by name alone; a memo has a date then,
    # and not the time it was sent.
    if (_FROM_LINES & shown and _DATE_LINES & shown and (_TO_LINES | {"subject"}) & shown
            and ((_FROM_LINES | _TO_LINES) & address or {"sent", "to", "subject"} <= shown)):
        return True
    return bool(_FROM_LINES & address and _TO_LINES & address and "subject" in names
                and (_FROM_LINES & shown or _DATE_LINES & names))


def is_mail_file(data: bytes, *names, mime: str = "") -> bool:
    """Whether a downloaded file is saved mail, or an archive that holds
    some. Raises UncheckedArchive for an archive that was not looked
    through completely."""
    try:
        return _is_mail(data, names or ("",), mime.split(";", 1)[0].strip().lower(), _Look(), 0)
    except (struct.error, zlib.error) as e:
        raise UncheckedArchive(f"damage: {e}") from e


def _is_mail(data, names, mime: str, look: _Look, depth: int) -> bool:
    if any(_mail_name(n, data[:8], mime) for n in names) or _mail_text(data, look):
        return True
    ole = data.startswith(OLE_MAGIC)
    if ole:
        if _found(data, _MSG_STREAMS, look) or _found(data, _STORED_MAIL, look):
            return True
        _need(not _found(data, _LOCKED_STREAM, look), "a password")
    if data.startswith(_ZIP_START):
        _need(depth <= MAIL_ZIP_DEPTH, "too many archives in each other")
        return any(_is_mail(_unpack(data, look, *rest), (name.decode("utf-8", "replace"),), "", look, depth + 1)
                   for name, *rest in _zip_members(data, look))
    named = [n for n in names if n]
    if data.startswith(b"\x1f\x8b") and named and all(_GZIP_PICTURE.search(_base_name(n)) for n in named):
        size = struct.unpack_from("<L", data, len(data) - 4)[0]
        look.take(size)
        # its content has no such name, so it is unpacked once
        return _is_mail(_inflate(data, look, 31, 0, len(data), size), ("",), "", look, depth + 1)
    if data.startswith(b"\0\5\x16\7"):
        names = ()                            # macOS puts such a file beside another in a ZIP file, with its name
    _need(not (any(_ARCHIVE_NAME.search(n) or _ARCHIVE_NAME_OR_NOT.search(n) and not _known(data)
                   for n in map(_base_name, names))
               or _ARCHIVE_TYPE.match(mime) or _ARCHIVE_START.match(data)
               or data[257:262] == b"ustar" or data[32769:32774] == b"CD001"
               or _found(data, _ARCHIVE_MARK_IN_OLE if ole else _ARCHIVE_MARK, look)), "a kind that is not looked into")
    return False


def _found(data, mark, look: _Look) -> bool:
    """Whether the bytes have `mark`, which is shorter than 512 bytes, read
    a piece at a time so the time limit holds in a large file."""
    for at in range(0, len(data), _CHUNK):
        look.take()
        hit = mark.search(data, at, at + _CHUNK + 512)
        if hit and hit.start() < at + _CHUNK:
            return True
    return False


def _known(data) -> bool:
    """Whether a file's bytes are text, a picture or a PDF."""
    return bool(_PICTURE_START.match(data)) or not _NOT_TEXT.search(data[:65536])


def _need(ok, what="damage") -> None:
    if not ok:
        raise UncheckedArchive(what)


def _zip_wide(extra: bytes, *facts) -> list[int]:
    """`facts` (32-bit fields, in the order of the format) with each one
    that is all ones read from the 64-bit field in `extra`."""
    if _ZIP_WIDE not in facts:
        return list(facts)
    pos, found = 0, []
    while pos + 4 <= len(extra):
        kind, size = struct.unpack_from("<2H", extra, pos)
        if kind == 1:
            found.append(extra[pos + 4:pos + 4 + size])
        pos += 4 + size
    _need(len(found) == 1)
    wide = struct.iter_unpack("<Q", found[0][:len(found[0]) // 8 * 8])
    out = [next(wide, (-1,))[0] if f == _ZIP_WIDE else f for f in facts]
    _need(-1 not in out)
    return out


def _zip_members(data, look: _Look) -> list[tuple]:
    """(name, method, checksum, start, packed size, size) of each member,
    from a directory that accounts for every byte of the file."""
    at = data.rfind(b"PK\x05\x06", max(0, len(data) - 65535 - _ZIP_END.size - _ZIP_TAIL))
    _need(at >= 0)
    _, *facts, note = _ZIP_END.unpack_from(data, at)
    tail = data[at + _ZIP_END.size + note:]   # a program that saves a file can end it with a line break
    _need(at + _ZIP_END.size + note <= len(data) and len(tail) <= _ZIP_TAIL and not tail.strip(b"\0 \t\r\n"))
    if data[max(0, at - _ZIP_LOCATOR.size):at].startswith(b"PK\x06\x07"):
        end = at - _ZIP_LOCATOR.size
        _, disk, at, disks = _ZIP_LOCATOR.unpack_from(data, end)
        _need(not disk and disks < 2 and at + _ZIP_END64.size == end)
        sig, size, _, _, *wide = _ZIP_END64.unpack_from(data, at)
        _need(sig == b"PK\x06\x06" and size == _ZIP_END64.size - 12
              and all(f in (w, ones) for f, w, ones in zip(facts, wide, (0xFFFF,) * 4 + (_ZIP_WIDE,) * 2, strict=True)))
        facts = wide
    disk, disk0, here, count, size, start = facts
    _need(not disk and not disk0 and here == count and start + size == at)
    look.take(members=count)
    rows, pos = [], start
    for _ in range(count):
        look.take()
        (sig, _, _, flags, method, _, _, crc, packed, size, n, extra, note, _, _, _,
         offset) = _ZIP_ENTRY.unpack_from(data, pos)
        _need(sig == b"PK\x01\x02")
        _need(not flags & 1 and method in (0, 8), "a password or a rare compression method")
        pos += _ZIP_ENTRY.size
        look.take(n)
        name = bytes(data[pos:pos + n])
        size, packed, offset = _zip_wide(data[pos + n:pos + n + extra], size, packed, offset)
        rows.append((offset, flags, method, crc, packed, size, name))
        pos += n + extra + note
    _need(pos == at)
    rows.sort()
    _need((rows[0][0] if rows else start) == 0)
    members = []
    for i, (offset, flags, method, crc, packed, size, name) in enumerate(rows):
        look.take()
        sig, _, lflags, lmethod, _, _, *facts, n, extra = _ZIP_LOCAL.unpack_from(data, offset)
        begin = offset + _ZIP_LOCAL.size + n + extra
        facts[2], facts[1] = _zip_wide(data[begin - extra:begin], facts[2], facts[1])
        _need(sig == b"PK\x03\x04" and lmethod == method and not lflags & 1
              and data[offset + _ZIP_LOCAL.size:begin - extra] == name
              and all(f == true or lflags & 8 and not f for f, true in zip(facts, (crc, packed, size), strict=True)))
        # A member written to a stream has zeros there, and the checksum and
        # the sizes after its content. Nothing else stands before the next.
        gap = (rows[i + 1][0] if i + 1 < len(rows) else start) - begin - packed
        _need(gap == 0 or lflags & 8 and 12 <= gap <= 24 and bytes(data[begin + packed:begin + packed + gap]) in {
            mark + struct.pack(form, crc, packed, size) for mark in (b"", b"PK\x07\x08") for form in ("<3L", "<L2Q")})
        members.append((name, method, crc, begin, packed, size))
    look.take(sum(m[-1] for m in members))
    return members


def _unpack(data, look: _Look, method: int, crc: int, start: int, packed: int, size: int):
    """A member's content, when it has the size and the checksum the
    directory gives."""
    look.take()
    if method == 0 or packed == size == 0:
        _need(packed == size)
        out = data[start:start + packed]
    else:
        out = _inflate(data, look, -15, start, packed, size)
    _need(len(out) == size and zlib.crc32(out) == crc)
    return out


def _inflate(data, look: _Look, form: int, start: int, packed: int, size: int):
    """The packed bytes unpacked, when they are one stream of `form`
    (zlib's wbits) and it has this size; never more than that is unpacked."""
    out, done, used, z = bytearray(size), 0, 0, zlib.decompressobj(form)
    while used < packed and not z.eof:
        feed = data[start + used:start + min(used + _CHUNK, packed)]
        used += len(feed)
        piece = None
        while not z.eof and (piece is None or len(piece) == _CHUNK):
            look.take()
            piece = z.decompress(feed, _CHUNK)
            feed = z.unconsumed_tail
            _need(done + len(piece) <= size)
            out[done:done + len(piece)] = piece
            done += len(piece)
    _need(done == size and used == packed and z.eof and not z.unused_data)
    return out


def release_files(tool: str, verb: str, argv: list, run_id: str, stdout: str, files) -> str:
    """'' or the refusal for a file read after it ran, decided before its
    files and its answer are handed over: `files` are (the staged path, the
    path the lane asked for). Saved mail (is_mail_file) and a file of a
    message that is itself attached (`in_message` in the answer) are
    refused in every lane but the owner's own typed turn that reads his
    mail in full, and so is an archive that cannot be looked through."""
    graph_tool, graph_verb = as_graph_read(tool, verb, argv)
    twin = gmail_read(tool, verb, argv) or (graph_verb if graph_tool == "graph_actions" else "")
    if twin not in FILE_VERBS or not gate_on():
        return ""
    if not _cron_lane(run_id) and reads_full(run_turn(run_id)):
        return ""
    try:
        said = json.loads(stdout or "null")
    except ValueError:
        said = None
    said = said if isinstance(said, dict) else {}
    if any(isinstance(r, dict) and r.get("in_message") for r in [said, *(said.get("images") or [])]):
        return MAIL_FILE_REFUSAL
    for staged, dest in files:
        try:
            if Path(staged).exists() and is_mail_file(Path(staged).read_bytes(), said.get("name"), dest,
                                                      mime=str(said.get("mime_type") or "")):
                return MAIL_FILE_REFUSAL
        except UncheckedArchive as e:
            print(f"mail_privacy: archive not checked: {e}", file=sys.stderr)
            return ARCHIVE_REFUSAL
    return ""


def _prune_kept(data, index: dict, cfg: dict, *, ctx: dict | None = None,
                views: bool = True) -> tuple[object, str]:
    """(data without the rows kept on the machine, refusal) for a cron
    lane's read after it ran, and for any mail a hosted model is about to
    judge (open_claims_audit): local rows are removed from a list; a
    single local message or thread is refused. With `views`, a row kept
    at facts or summary becomes its level's view (level_view)."""
    ctx = ctx if ctx is not None else keep_context(cfg)
    if isinstance(data, list):
        rows = []
        for r in data:
            if not (isinstance(r, dict) and r.get("id")):
                rows.append(r)
                continue
            rec, dec = row_decision(r, index, cfg, ctx)
            if dec["level"] == "local":
                continue
            rows.append(level_view(r, rec, dec) if views else r)
        dropped = sum(1 for r in data if isinstance(r, dict) and r.get("id")) - \
            sum(1 for r in rows if isinstance(r, dict) and r.get("id"))
        if dropped:
            rows.append({"_note": f"{dropped} result(s) kept on the user's machine were left out."})
        return rows, ""
    if isinstance(data, dict):
        msgs = data.get("messages")
        conv = str(data.get("conversation_id") or "")
        if isinstance(msgs, list):
            decided = [(m, *row_decision(m, index, cfg, ctx, conv=conv)) for m in msgs if isinstance(m, dict)]
            if any(dec["level"] == "local" for _m, _r, dec in decided):
                return None, KEPT_REFUSAL
            if views and any(dec["level"] != "full" for _m, _r, dec in decided):
                data = dict(data, messages=[level_view(m, rec, dec) for m, rec, dec in decided])
            return data, ""
        if data.get("id"):
            rec, dec = row_decision(data, index, cfg, ctx)
            if dec["level"] == "local":
                return None, KEPT_REFUSAL
            if views and dec["level"] != "full":
                return level_view(data, rec, dec), ""
    return data, ""


def _ghost(verb: str, argv: list, run_id: str, stdout: str) -> None:
    """Seal this served read on the side and record both (ghost_week).
    Runs in its own thread; never raises and never changes the answer."""
    try:
        import ghost_week
        ghost_week.ghost_read_async(verb, list(argv), run_id, stdout)
    except Exception as e:
        print(f"mail_privacy: ghost read: {str(e)[:120]}", file=sys.stderr)


def _ghost_record(verb: str, argv: list, run_id: str, stdout: str, **kw) -> None:
    try:
        import ghost_week
        ghost_week.record_read(verb, list(argv), run_id, stdout, served="sealed", **kw)
    except Exception as e:
        print(f"mail_privacy: ghost record: {str(e)[:120]}", file=sys.stderr)


def _row_ids(verb: str, data) -> list[dict]:
    """The message rows of a read verb's JSON (seal_output's rows)."""
    if verb == "get-message" and isinstance(data, dict):
        return [data]
    if verb == "get-conversation" and isinstance(data, dict):
        return [m for m in data.get("messages") or [] if isinstance(m, dict)]
    if isinstance(data, list):
        return [m for m in data if isinstance(m, dict) and m.get("id")]
    return []


def kept_rows(verb: str, data, *, index: dict, cfg: dict, ctx: dict | None = None) -> set[str]:
    """The ids of a read's rows kept at any level below full."""
    conv = str(data.get("conversation_id") or "") if isinstance(data, dict) else ""
    out = set()
    for m in _row_ids(verb, data):
        if m.get("id") and row_decision(m, index, cfg, ctx, conv=conv)[1]["level"] != "full":
            out.add(m["id"])
    return out


def waits_on_model(tool: str, verb: str, argv: list) -> bool:
    """True for a read whose answer may wait for the local model: a message
    or a thread, on either provider, while the gate replaces kept text by
    the model's record (seal_output). The other reads carry no text a
    record replaces, and no record is made of a draft."""
    if remote_llm.mode("mail") not in ("enforce", "ghost", "sealed") or _flag_value(argv, "--draft-id"):
        return False
    twin = gmail_read(tool, verb, argv)
    if not twin:
        tool, twin = as_graph_read(tool, verb, argv)
        if tool != "graph_actions":
            return False
    return twin in ("get-message", "get-conversation")


def release_filter(tool: str, verb: str, argv: list, run_id: str, stdout: str,
                   decided: dict | None = None) -> tuple[str, str]:
    """(stdout, refusal) for a lane's read after it ran. enforce: a cron
    lane loses the rows kept on the machine and is refused such a message
    or thread; every lane, on any model, gets a message kept at any level
    as its level's view (seal_output on those rows). ghost: the same, and
    what the lane got is sealed on the side and recorded for the ghost
    week. sealed: the cron rules, and every lane gets the remote model's
    records in place of message text, each at its level; each sealed read
    is recorded the same way. The chat-reads rule decides how far each
    lane reads (run_turn, item_context.reads): a chat turn the owner
    started with `chat_reads` at `full` gets the read as it ran, marked
    FULL_NOTE when the rule lifted a seal or a keep view; a lane on its own
    that is not a cron lane gets a message kept on the machine as a fixed
    line (fixed_view).

    A Gmail read (gmail_read) passes the same rule in the shape of its
    twin: a row kept below full comes back as the keep view an Outlook row
    gets, a cron lane loses or is refused what is kept on the machine, and
    every other row comes back as the Gmail verb printed it. `decided`, a
    dict the caller made for this one read, is filled with its row count
    and each thread's level when the read is served, for note_release.

    A read of Teams chats (teams_read) has a rule of its own: a kept chat
    is a fixed line in every gate mode, for every lane but the owner's own
    turn (_release_chats)."""
    if teams_read(tool, verb):
        return _release_chats(run_id, stdout)
    gmail = gmail_read(tool, verb, argv)
    if gmail:
        return _release_gmail(gmail, argv, run_id, stdout, decided)
    tool, verb = as_graph_read(tool, verb, argv)
    if tool != "graph_actions" or verb not in RELEASE_VERBS:
        return stdout, ""
    out, refusal = _release(verb, argv, run_id, stdout)
    if f'"{admissions_filter.WHOLE_SCORE}"' in out:
        try:
            out = json.dumps(_unmarked(json.loads(out)), indent=2, default=str)
        except ValueError:
            pass        # an error text, which has no rows
    return out, refusal


def _unmarked(data):
    """A read's JSON with the WHOLE_SCORE of its rows taken off, in place:
    it is for the gate, and it names the people a message quotes."""
    for row in [data, *((data.get("messages") or []) if isinstance(data, dict) else data
                        if isinstance(data, list) else [])]:
        if isinstance(row, dict):
            row.pop(admissions_filter.WHOLE_SCORE, None)
    return data


# ── Teams chats ───────────────────────────────────────────────────────

# The verb that reads Teams chats through Graph, and the name an owner
# plugin takes on graph_actions to read them another way (docs/plugins.md).
TEAMS_VERB = "get-teams-chats"
TEAMS_PLUGIN_ALIAS = "get-teams-dms"
CHATS_FULL_NOTE = ("Full text: the owner started this turn, so his Teams chats read in full here, kept "
                   "ones included. Keep their text out of ledger notes: lanes that run on their own "
                   "read them.")


def teams_read(tool: str, verb: str) -> bool:
    """True for a read whose output is Teams chats: the core verb, or the
    plugin verb the owner's lock maps to TEAMS_PLUGIN_ALIAS. A plugin verb
    of that name counts too, also when the lock cannot be read."""
    if tool == "graph_actions":
        return verb in (TEAMS_VERB, TEAMS_PLUGIN_ALIAS)
    import mail_mediation as M
    if not M.is_plugin_tool(tool):
        return False
    if verb == TEAMS_PLUGIN_ALIAS:
        return True
    try:
        import plugin_registry
        target = plugin_registry.verb_aliases("graph_actions").get(TEAMS_PLUGIN_ALIAS)
    except Exception:
        return False
    return target == (tool[len(M.PLUGIN_TOOL_PREFIX):], verb)


def _kept_chat(chat: dict) -> dict:
    """A kept chat as every hosted reader gets it: its kind, how many
    messages the read found, the time of the last one and the fixed line.
    No name, address, topic, id or text."""
    import keep_gate
    msgs = [m for m in chat.get("messages") or [] if isinstance(m, dict)]
    times = []
    for m in msgs:
        try:
            at = datetime.fromisoformat(str(m.get("created") or "").replace("Z", "+00:00"))
        except ValueError:
            continue
        times.append(at.astimezone(timezone.utc) if at.tzinfo else at.replace(tzinfo=timezone.utc))
    latest = max(times).strftime("%Y-%m-%dT%H:%M:%SZ") if times else ""
    return {"chat_type": "group" if chat.get("chat_type") == "group" else privacy_rules.ONE_TO_ONE,
            "kept_level": privacy_rules.plain("local"), "message_count": len(msgs), "latest": latest,
            "note": keep_gate.kept_chat_line(len(msgs), latest)}


def _chat_book(chats: list[dict], ctx: dict):
    """teams_directory's Book for these chats; None when no rule can hold a
    chat back, or on an error (only what the chats give counts)."""
    try:
        if ctx.get("unread") or not privacy_rules.chat_checks_people(ctx):
            return None
        import teams_directory
        return teams_directory.book([p for c in chats for p in privacy_rules.chat_entries(c)])
    except Exception as e:
        print(f"mail_privacy: no directory for the Teams chats: {type(e).__name__}", file=sys.stderr)
        return None


def chats_view(chats: list, *, full: bool = False) -> list[dict]:
    """Teams chats as a hosted lane may read them: the one place the keep
    list and the person, name and domain rules meet a chat. The briefing
    data and the mediator's release both call it, in an owner process. A
    chat with any person kept below full comes back as _kept_chat, and so
    does every chat when the rules, or the matcher of one, cannot be read
    (privacy_rules.chat_decision); the rest come back as the source gave
    them, less `members`. Where a rule can hold a chat back,
    teams_directory adds what it knows by each person's directory id; an
    address or a name it finds goes to the decision alone, never into the
    answer. With the mail switch off or in shadow the rules the user stated
    keep a chat back and nothing else does, as for mail; with `full` (the
    owner's own turn, reads_full) nothing does."""
    rows = [c for c in chats if isinstance(c, dict)]
    ctx, gate = None, not full and gate_on()
    if gate:
        try:
            ctx = gate_context(remote_llm.config())
        except Exception as e:
            print(f"mail_privacy: the keep rules are unreadable, every Teams chat is kept: {str(e)[:120]}",
                  file=sys.stderr)
    known = _chat_book(rows, ctx) if ctx is not None else None
    out = []
    for c in rows:
        if gate:
            try:
                kept = ctx is None or privacy_rules.chat_decision(c, ctx, known)["level"] != "full"
            except Exception:
                kept = True
            if kept:
                out.append(_kept_chat(c))
                continue
        out.append({k: v for k, v in c.items() if k != "members"})
    return out


# What a Teams read says besides its chats: a word or a sentence of its own.
CHATS_STATUS_KEYS = ("status", "error", "message")


def _only_chats(data) -> bool:
    """True when `chats` is the only place in a Teams answer that can hold
    a chat: a list of chats, or an object with a list, or nothing, under
    `chats` and beside it only its status lines, numbers and flags."""
    if not isinstance(data, dict):
        return isinstance(data, list)
    return isinstance(data.get("chats"), (list, type(None))) and all(
        v is None or isinstance(v, (bool, int, float)) or (k in CHATS_STATUS_KEYS and isinstance(v, str))
        for k, v in data.items() if k != "chats")


def _release_chats(run_id: str, stdout: str) -> tuple[str, str]:
    """release_filter for a read of Teams chats. An answer with no chats
    (an error, no consent) passes. Where the rules apply, one that is not
    JSON, or that has content outside its list of chats (_only_chats), is
    refused, since that content cannot be checked."""
    if not (stdout or "").strip():
        return stdout, ""
    full = reads_full(run_turn(run_id))
    gate = not full and gate_on()
    try:
        data = json.loads(stdout)
    except ValueError:
        if not gate:
            return stdout, ""
        return "", "The keep rules could not check this Teams read (not JSON); refused."
    if gate and not _only_chats(data):
        return "", "The keep rules could not check this Teams read (content outside its chats); refused."
    try:
        chats = data.get("chats") if isinstance(data, dict) else data
        if not isinstance(chats, list):
            return stdout, ""
        view = chats_view(chats, full=full)
        if full and any(c.get("kept_level") for c in chats_view(chats)):
            data = _with_note(data if isinstance(data, dict) else {"chats": chats}, CHATS_FULL_NOTE)
        if view == chats and not (isinstance(data, dict) and "_note" in data):
            return stdout, ""
        return json.dumps({**data, "chats": view} if isinstance(data, dict) else view,
                          indent=2, default=str), ""
    except Exception as e:
        return "", f"The keep rules could not check this Teams read ({str(e)[:120]}); refused."


def _release_gmail(verb: str, argv: list, run_id: str, stdout: str,
                   decided: dict | None = None) -> tuple[str, str]:
    """release_filter for a Gmail read whose graph_actions twin is `verb`.
    A file verb's output names no message text and was decided before it
    ran (_gmail_precheck). `decided` is filled only when the read is
    served."""
    if verb not in SEAL_VERBS or not gate_on() or not (stdout or "").strip():
        return stdout, ""
    try:
        original = json.loads(stdout)
    except ValueError:
        return _release(verb, argv, run_id, stdout, records=False)
    try:
        shaped = gmail_rows(verb, original)
        sent = json.dumps(shaped, indent=2, default=str)
        raw = (original.get("messages") or [] if verb == "get-conversation" and isinstance(original, dict)
               else original if isinstance(original, list) else [original])
        gmail = {"account": _flag_value(argv, "--email") or _flag_value(argv, "--account") or "",
                 # a draft is the owner's own unsent text: no record is made of it
                 "draft": bool(_flag_value(argv, "--draft-id")),
                 "quoted": {str(m.get("id") or m.get("message_id") or ""): _gmail_quoted(m)
                            for m in raw if isinstance(m, dict)}}
    except Exception as e:
        return "", f"The mail gate could not check this read ({str(e)[:120]}); refused."
    out, refusal = _release(verb, argv, run_id, sent, records=False, gmail=gmail)
    if refusal:
        return "", refusal
    final = stdout
    if out != sent:
        try:
            final = json.dumps(_gmail_restore(verb, original, shaped, json.loads(out)), indent=2, default=str)
        except Exception as e:
            return "", f"The mail gate could not check this read ({str(e)[:120]}); refused."
    if decided is not None:
        decided.update(gmail.get("decided") or {})
    return final, ""


def _read_thread_levels(verb: str, data, index: dict, cfg: dict, ctx: dict) -> dict:
    """{conversation id: the strictest keep level among this read's own
    rows of that thread}. Where no record holds a thread's level, or one
    holds less than the texts of this read say (conversation_level),
    row_decision reads it here, so a reply that quotes a kept message is no
    more open than the message. `ctx` gets the rows of each thread
    (`read_rows`), which a reply that quotes one of them is decided with."""
    conv = str(data.get("conversation_id") or "") if isinstance(data, dict) else ""
    out: dict = {}
    rows = ctx["read_rows"] = {}
    for m in _row_ids(verb, data):
        rows.setdefault(conv or str(m.get("conversation_id") or ""), []).append(m)
    for m in _row_ids(verb, data):
        c = conv or str(m.get("conversation_id") or "")
        if c and m.get("id"):
            out[c] = privacy_rules.stricter(out.get(c, "full"),
                                            row_decision(m, index, cfg, ctx, conv=c)[1]["level"])
    return out


def _read_levels(verb: str, data, index: dict, cfg: dict, ctx: dict, *, store: bool = True) -> dict:
    """_read_thread_levels, and what this read shows closer than the store
    has it is stored (_store_closer): a message or a thread, whose rows say
    what the whole text does. A search shows a part of it."""
    if not store or verb not in ("get-message", "get-conversation"):
        return _read_thread_levels(verb, data, index, cfg, ctx)
    closer: dict = {}
    ctx["closer"] = closer
    try:
        return _read_thread_levels(verb, data, index, cfg, ctx)
    finally:
        ctx.pop("closer", None)
        try:
            _store_closer(closer, cfg)
        except Exception as e:
            print(f"mail_privacy: a closer keep level was not stored: {str(e)[:120]}", file=sys.stderr)


def _stated_levels(verb: str, data, index: dict, ctx: dict, gmail: dict | None = None) -> dict:
    """{thread id: level} for a read checked by the stated rules alone:
    what its own rows say, and for one message the thread it is in, read
    owner-side, since no record holds the thread's level here. A failure
    raises, which refuses the read. The kept messages found are stored
    (_store_closer), so a list or a row that shows another message of the
    thread is no more open than the read."""
    cfg, closer = ctx["cfg"], {}
    if not ctx.get("unread"):
        ctx["closer"] = closer
    try:
        levels = _read_thread_levels(verb, data, index, cfg, ctx)
        if gmail is not None:
            return _gmail_checked_levels(verb, data, levels, gmail, index, cfg, ctx)
        row = data if verb == "get-message" and isinstance(data, dict) else {}
        conv = str(row.get("conversation_id") or "")
        if row.get("id") and conv and levels.get(conv) != "local":
            dec = file_decision(row["id"], conv=conv, index=index, cfg=cfg, ctx=ctx)
            levels[conv] = privacy_rules.stricter(levels.get(conv, "full"), dec["level"])
        return levels
    finally:
        ctx.pop("closer", None)
        try:
            _store_closer(closer, cfg)
        except Exception as e:
            print(f"mail_privacy: a keep level was not stored: {str(e)[:120]}", file=sys.stderr)


def _stated_view(verb: str, data, index: dict, ctx: dict) -> bool:
    """Put private_line in place of what a stated rule keeps in this read,
    in place; whether it kept anything. A row at `facts` keeps its headers.
    No model reads it, and no summary of it exists."""
    conv = str(data.get("conversation_id") or "") if isinstance(data, dict) else ""
    decided = [(m, row_decision(m, index, ctx["cfg"], ctx, conv=conv)[1]["level"]) for m in _row_ids(verb, data)]
    key = {"get-conversation": "text", "get-message": "body"}.get(verb, "preview")
    for m, level in decided:
        if level == "full":
            continue
        view = {**(facts_view(m) if level == "facts" else {k: m[k] for k in FIXED_KEYS if k in m}),
                key: private_line(ctx), "kept_level": privacy_rules.plain(level)}
        m.clear()
        m.update(view)
    return any(level != "full" for _m, level in decided)


def _release_stated(verb: str, run_id: str, stdout: str, gmail: dict | None = None) -> tuple[str, str]:
    """_release where the rules the user stated are all that is in force: a
    cron lane loses a list's rows kept on the machine and is refused such a
    message or thread; every other kept row says that it is private."""
    if not (stdout or "").strip():
        return stdout, ""
    cron = _cron_lane(run_id)
    try:
        try:
            data = json.loads(stdout)
        except ValueError:
            if cron:
                raise
            return stdout, ""   # an error text names no message to keep
        index, ctx = load_index(), gate_context(remote_llm.config())
        ctx["thread_levels"] = _stated_levels(verb, data, index, ctx, gmail)
        out = stdout
        if cron:
            pruned, refusal = _prune_kept(data, index, ctx["cfg"], ctx=ctx, views=False)
            if refusal:
                return "", private_line(ctx)
            if pruned is not data and pruned != data:
                data, out = pruned, json.dumps(pruned, indent=2, default=str)
        if verb in SEAL_VERBS and _stated_view(verb, data, index, ctx):
            out = json.dumps(data, indent=2, default=str)
        return out, ""
    except Exception as e:
        return "", f"The mail gate could not check this read ({str(e)[:120]}); refused."


def _release(verb: str, argv: list, run_id: str, stdout: str, *, records: bool = True,
             gmail: dict | None = None) -> tuple[str, str]:
    """release_filter's rule for one read in graph_actions' shape. With
    `records` False (a provider the local model keeps no record of) the
    keep views are all it applies, in every gate mode: nothing is sealed
    that is not kept, no record is stored, and no ghost record is made.
    `gmail` ({"account", "quoted"}) is a Gmail read: each row's thread is
    read owner-side for its level (_gmail_checked_levels), except for a
    turn that reads in full, and a kept row's view is made from a record
    the local model writes for this read alone (_transient_records)."""
    m = remote_llm.mode("mail")
    if m not in ("enforce", "ghost", "sealed"):
        if privacy_rules.stated_holds() and (_cron_lane(run_id) or not reads_full(run_turn(run_id))):
            return _release_stated(verb, run_id, stdout, gmail)
        return stdout, ""
    if not records:
        m = "enforce"
    cron = _cron_lane(run_id)
    turn = None if cron else run_turn(run_id)
    try:
        if not (stdout or "").strip():
            return stdout, ""
        try:
            data = json.loads(stdout)
        except ValueError:
            if reads_full(turn):
                return stdout, ""
            if cron or m == "sealed":
                raise
            # A bot run's read that is not JSON (an error text) names no
            # message to keep; it passes as it did before the levels.
            if m == "ghost" and verb in SEAL_VERBS:
                _ghost(verb, argv, run_id, stdout)
            return stdout, ""
        index, cfg = load_index(), remote_llm.config()
        ctx = keep_context(cfg)
        ctx["thread_levels"] = _read_levels(verb, data, index, cfg, ctx, store=records)
        if not records:
            if gmail is not None and not reads_full(turn):
                ctx["thread_levels"] = _gmail_checked_levels(verb, data, ctx["thread_levels"], gmail, index,
                                                             cfg, ctx)
            if gmail is not None:
                # What this read decided, before a cron lane's rows are
                # pruned: _release_gmail hands it to the release log when
                # the read is served.
                gmail["decided"] = {"messages": len(_row_ids(verb, data)),
                                    "levels": _gmail_thread_keys(verb, data, index, cfg, ctx)}
        if reads_full(turn):
            if verb not in SEAL_VERBS or not (m == "sealed" or kept_rows(verb, data, index=index, cfg=cfg,
                                                                           ctx=ctx)):
                return stdout, ""
            return json.dumps(_with_note(data, FULL_NOTE), indent=2, default=str), ""
        changed = False
        if cron:
            pruned, refusal = _prune_kept(data, index, cfg, ctx=ctx, views=False)
            if refusal:
                return "", refusal
            changed = pruned is not data or (isinstance(pruned, list) and len(pruned) != len(data))
            data = pruned
        out = json.dumps(data, indent=2, default=str) if changed else stdout
        if verb not in SEAL_VERBS:
            return out, ""
        fixed = _read("local", turn) == "local"
        if m == "sealed":
            # A fresh parse: seal_output edits in place, and the record
            # keeps the text the lane would have had.
            t0 = time.monotonic()
            try:
                sealed = seal_output(verb, json.loads(out), index=index, cfg=cfg, ctx=ctx, fixed_local=fixed)
            except Exception as e:
                _ghost_record(verb, argv, run_id, out, seal_s=time.monotonic() - t0,
                              seal_error=str(e), index=index)
                raise
            _ghost_record(verb, argv, run_id, out, sealed=sealed, seal_s=time.monotonic() - t0,
                          index=index)
            return json.dumps(sealed, indent=2, default=str), ""
        # enforce and ghost: the kept rows reach the lane as their level's
        # view; ordinary mail passes as it is.
        kept = kept_rows(verb, data, index=index, cfg=cfg, ctx=ctx)
        if kept:
            out = json.dumps(seal_output(verb, json.loads(out), index=index, cfg=cfg, ctx=ctx, only=kept,
                                         fixed_local=fixed, inline=records,
                                         transient=gmail is not None and not gmail.get("draft"),
                                         draft=bool((gmail or {}).get("draft"))),
                             indent=2, default=str)
        if m == "ghost":
            _ghost(verb, argv, run_id, out)
        return out, ""
    except Exception as e:
        return "", f"The mail gate could not check this read ({str(e)[:120]}); refused."


def _with_note(data, note: str):
    if isinstance(data, dict):
        data["_note"] = note
    elif isinstance(data, list):
        data.append({"_note": note})
    return data


def read_view(verb: str, data, *, turn=None):
    """_read_view with no mark of a reader left on a row (_unmarked)."""
    return _unmarked(_read_view(verb, data, turn=turn))


def _read_view(verb: str, data, *, turn=None):
    """A read's JSON (get-message, get-conversation, search-mail or
    list-mail, as graph_actions prints it) as the chat-reads rule hands it
    to a hosted turn, for an owner process that read the mail itself (the
    bot's prefetch and inbox presearch): `turn` is owner_turn's proof, or
    None for a lane on its own. What the mediator would serve that turn,
    with no model call: a message the local model has not read yet comes
    back as `remote_unread` where a record is due. The data, edited in
    place where the rule keeps something."""
    m = remote_llm.mode("mail")
    if verb not in SEAL_VERBS or reads_full(turn):
        return data
    if m not in ("enforce", "ghost", "sealed"):
        if privacy_rules.stated_holds():
            index, ctx = load_index(), gate_context(remote_llm.config())
            ctx["thread_levels"] = _read_thread_levels(verb, data, index, ctx["cfg"], ctx)
            _stated_view(verb, data, index, ctx)
        return data
    index, cfg = load_index(), remote_llm.config()
    ctx = keep_context(cfg)
    ctx["thread_levels"] = _read_levels(verb, data, index, cfg, ctx)
    fixed = _read("local", turn) == "local"
    if m == "sealed":
        return seal_output(verb, data, index=index, cfg=cfg, ctx=ctx, fixed_local=fixed, inline=False)
    kept = kept_rows(verb, data, index=index, cfg=cfg, ctx=ctx)
    if not kept:
        return data
    return seal_output(verb, data, index=index, cfg=cfg, ctx=ctx, only=kept, fixed_local=fixed, inline=False)


def rules_unread() -> bool:
    """True when the owner's keep rules cannot be read, so no level decided
    here is sure, with the mail gate on (privacy_rules.build_context); a
    config that is there and damaged puts it on (remote_llm.config). With
    the gate off, the rules alone count, which keep mail back without it."""
    cfg = remote_llm.config()
    return gate_on(cfg) and bool(gate_context(cfg).get("unread"))


def messages_view(messages: list, *, turn=None) -> list:
    """What a hosted turn may have in place of each Graph message an owner
    process holds, in their order: None where it may have the message as it
    is, else the row read_view gives it (`text`, and `kept_level` for kept
    mail). The messages of one thread are asked for together. When the
    check cannot run, or a message does not say who sent it (_check_row),
    the messages of that thread come back as kept on the machine
    (fixed_view); so does every message while the rules cannot be read
    (rules_unread)."""
    out: list = [None] * len(messages)
    try:
        if rules_unread():
            raise RuntimeError("the keep rules cannot be read")
        if not gate_on() or reads_full(turn):
            return out
    except Exception as e:
        print(f"mail_privacy: mail is held back, the keep check failed: {str(e)[:120]}", file=sys.stderr)
        return [fixed_view(m, "get-conversation") for m in messages]
    threads: dict[str, list[int]] = {}
    for i, m in enumerate(messages):
        threads.setdefault(str(m.get("conversationId") or f"alone-{i}"), []).append(i)
    for places in threads.values():
        try:
            rows = [dict(_check_row(messages[i])[0]) for i in places]
            if not all(r["id"] and r["conversation_id"] for r in rows):
                raise ValueError("a message has no id or no thread")
            asked = json.loads(json.dumps(rows))
            read_view("get-conversation", {"conversation_id": rows[0]["conversation_id"], "messages": rows},
                      turn=turn)
            for i, row, before in zip(places, rows, asked):
                if row != before:
                    # Hidden recipients and the folder are for the check alone.
                    out[i] = {k: v for k, v in row.items() if k not in ("participants", "parentFolderId")}
        except Exception as e:
            print(f"mail_privacy: a thread is held back, the keep check failed: {str(e)[:120]}", file=sys.stderr)
            for i in places:
                out[i] = fixed_view(messages[i], "get-conversation")
    return out


# ── sealed: the remote model's record in place of the text ───────────

def _sealed_fields(rec: dict | None, dec: dict | None = None) -> dict:
    """The record's fields a lane gets with a sealed message, at its keep
    level: the record at full; the record without its verbatim quotes
    below full; the record's enums, dates and file names alone at facts.
    A kept message is marked with its level in plain words and the reason."""
    dec = dec if dec is not None else decision_of(rec)
    level = dec.get("level", "full")
    marks = {}
    if level != "full":
        marks["kept_level"] = privacy_rules.plain(level)
        if dec.get("reason"):
            marks[KEPT_FIELD] = dec["reason"]
    if not rec or rec.get("status") != "ok":
        return {"remote_unread": True, "remote_text": "", **marks}
    import mail_gate
    res = _completion_record(rec.get("result") or {})
    if level == "facts":
        out = {"remote_text": "",
               "remote_record": {k: res.get(k) for k in RECORD_FACT_FIELDS if k != "attachments"}}
        if res.get("attachments"):
            out["remote_record"]["attachments"] = _attachment_facts(res["attachments"])
    else:
        out = {"remote_text": mail_gate.remote_text(rec),
               "remote_record": {k: res.get(k) for k in (
                   "state", "needs_reply", "response_mode", "ask", "deadline", "scheduling",
                   "offered_times", "people", "tone", "domain", "sensitivity")}}
        if letter_of(res):
            out["remote_record"]["letter"] = letter_of(res)
        if work_of(res):
            out["remote_record"]["work"] = work_of(res)
        for k in ("links", "quotes", "attachments"):
            if res.get(k) and (k != "quotes" or level == "full"):
                out["remote_record"][k] = res[k]
    if rec.get("own"):
        out["own"] = True
    out.update(marks)
    return out


# When this process last asked once more for a message that has had no
# answer yet: {message id: monotonic time}, oldest first.
_ASKED_AGAIN: "dict[str, float]" = {}


def _again_order(again: list[tuple[dict, dict]]) -> list[dict]:
    """The messages of `again` ((message, error record) pairs) in the order
    a read asks for them. One call with no answer ends a read's second
    tries, so a message that fails each time goes behind the ones asked for
    longer ago, and one the server broke on behind the ones it never saw."""
    order = sorted(again, key=lambda a: (_ASKED_AGAIN.get(a[0]["id"], 0.0), not waits_for_server(a[1])))
    return [m for m, _rec in order]


def _inline_records(msgs: list[dict], *, graph, cfg: dict, chat=None,
                    budget_s: float = SEAL_BUDGET_S, user: set[str] | None = None,
                    again: list[dict] | None = None) -> list[dict]:
    """Extract these fetched messages now, a few at a time, for at most
    budget_s and at most INLINE_MSG_CAP messages (a cap of twelve left the
    rest of every long thread unread in the backtest); each record lands
    in the store as it finishes. Workers are daemon threads, so a late
    answer never holds the caller. Returns the messages whose request was
    at the server with no answer when the budget ran out.

    `again`: messages a chat read asks for once more (read_once), after
    `msgs`. Their text is fetched in full, since a read's row can be cut.
    None is started once the budget is over or a call got no answer."""
    import queue
    first = len(msgs[:INLINE_MSG_CAP])
    msgs = [*msgs, *(again or [])]
    if not msgs:
        return []
    user = user if user is not None else _user_addresses()
    todo: queue.Queue = queue.Queue()
    for i, m in enumerate(msgs[:INLINE_MSG_CAP]):
        todo.put((m, i >= first))
    ends = time.monotonic() + budget_s
    silent = threading.Event()
    left = [min(len(msgs), INLINE_MSG_CAP)]
    lock = threading.Lock()
    done = threading.Event()
    reading: dict[int, dict] = {}

    def work():
        while True:
            try:
                m, more = todo.get_nowait()
            except queue.Empty:
                return
            with lock:
                reading[threading.get_ident()] = m
            try:
                rest = ends - time.monotonic()
                if not more:
                    rec, _ = read_once(m, graph=graph, cfg=cfg, chat=chat, full=m,
                                       own=own_mail.sent_by_user(m, user, graph),
                                       count=own_mail.from_line_names(m, user))
                elif rest > 0 and not silent.is_set():
                    with _TRANSIENT_LOCK:
                        _ASKED_AGAIN.pop(m["id"], None)
                        _ASKED_AGAIN[m["id"]] = time.monotonic()
                        while len(_ASKED_AGAIN) > TRANSIENT_KEEP:
                            _ASKED_AGAIN.pop(next(iter(_ASKED_AGAIN)))
                    rec, _ = read_once(m, graph=graph, cfg=cfg, chat=chat, again=True, wait_s=rest,
                                       own=own_mail.sent_by_user(m, user, graph))
                else:
                    rec = None
                if (rec or {}).get("fault") in (remote_llm.TEXT, remote_llm.SERVER):
                    silent.set()
            except Exception as e:
                print(f"mail_privacy: inline read failed: {str(e)[:120]}", file=sys.stderr)
            with lock:
                reading.pop(threading.get_ident(), None)
                left[0] -= 1
                if left[0] == 0:
                    done.set()

    for _ in range(min(remote_llm.max_parallel(cfg), left[0])):
        threading.Thread(target=work, daemon=True).start()
    done.wait(timeout=budget_s)
    with lock:
        return [m for thread, m in reading.items() if remote_llm.is_asking(thread)]


def _graph_message(m: dict) -> dict:
    """A get-message or get-conversation row as the Graph message the
    extractor reads (the row carries the text, so no second fetch)."""
    frm = m.get("from")
    if isinstance(frm, dict) and "emailAddress" not in frm:
        frm = {"emailAddress": frm}
    elif isinstance(frm, str):
        frm = {"emailAddress": {"address": frm}}
    text = m.get("text") if m.get("text") is not None else m.get("body") or ""
    kept = {k: m[k] for k in (own_mail.SENT_COPY, "parentFolderId", admissions_filter.WHOLE_SCORE) if k in m}
    return {**kept, "id": m.get("id") or "", "conversationId": m.get("conversation_id") or "",
            "receivedDateTime": m.get("received") or m.get("sent") or "",
            "subject": m.get("subject") or "", "from": frm,
            "toRecipients": [{"emailAddress": (a if isinstance(a, dict) else {"address": a})}
                             for a in m.get("to") or []],
            "ccRecipients": [{"emailAddress": (a if isinstance(a, dict) else {"address": a})}
                             for a in m.get("cc") or []],
            "bccRecipients": [{"emailAddress": (a if isinstance(a, dict) else {"address": a})}
                              for a in m.get("bcc") or []],
            # The read's attachment list holds inline images, which
            # has_attachments (Graph's flag) leaves out.
            "hasAttachments": bool(m.get("has_attachments") or m.get("attachments")),
            "body": {"contentType": "html" if m.get("text") is None and str(m.get("body_type")).lower() == "html"
                     else "text", "content": str(text)}}


_TRANSIENT: "dict[str, dict]" = {}      # key -> record, oldest first
_TRANSIENT_BUSY: set = set()             # keys the local model is reading now
_TRANSIENT_LOCK = threading.Lock()
# One read at a time asks for new records, so a read shares the model's
# places with no other read that still waits. A call that outlived the budget
# of an earlier read keeps its place until the model ends it.
_TRANSIENT_TURN = threading.Lock()


def _transient_key(m: dict) -> str:
    """One row as the local model is shown it: its id, its headers and its
    text. A message whose text changed (a draft that became a message) is
    another key."""
    import hashlib
    shown = json.dumps([m.get("id"), m.get("subject"), m.get("from"), m.get("to"), m.get("cc"),
                        _row_text(m)], sort_keys=True, default=str)
    return f"{m.get('id')}:{hashlib.sha256(shown.encode('utf-8', 'replace')).hexdigest()}"


class _NoMailClient:
    """The mail client process() gets for a message it already holds in
    full and may read nothing more of: any call on it fails."""

    def __getattr__(self, name):
        raise AttributeError(f"a transient record reads no more mail ({name})")


def _transient_records(verb: str, decided: list, *, cfg: dict, chat=None,
                       budget_s: float = SEAL_BUDGET_S, fixed_local: bool = False,
                       user: set[str] | None = None) -> dict:
    """{row id: record} for the rows of one read that need a record and
    have none: a message or a thread's rows kept below full that carry
    their text (`decided` is seal_output's (row, record, decision) list).
    Each is read by the local model through process(), as an Outlook
    message is, from the text the row carries: no mail is fetched, and
    the record is written to no file. It is held in this process's memory
    (_TRANSIENT, TRANSIENT_KEEP records), so a second read of the same
    text asks the model nothing. A draft is left out, as for Outlook, and
    so is a row that will show its fixed line. Within budget_s and
    INLINE_MSG_CAP rows, the newest first. When the budget ends, no
    further call starts; a call already with the model ends on its own
    and its record waits in memory for the next read. No more than
    max_parallel calls are with the model at once, across reads. Reads
    that need the model take turns (_TRANSIENT_TURN), and budget_s starts
    with the turn; a read whose rows are all in memory waits for no one. A
    read whose turn finds every place held by an earlier read's late calls
    asks nothing and ends at once. A row the model did not finish, was not
    asked for or could not read has no entry, so its view says
    `remote_unread`."""
    if verb not in ("get-message", "get-conversation"):
        return {}
    todo = [m for m, rec, dec in decided
            if rec is None and m.get("id") and dec.get("level", "full") != "full"
            and not (fixed_local and dec.get("level") == "local")
            and not m.get("is_draft") and not m.get("draft_id") and _row_text(m).strip()]
    with _TRANSIENT_LOCK:
        held = {m["id"]: _TRANSIENT.get(_transient_key(m)) for m in todo}
    if all(held.values()):
        return held
    with _TRANSIENT_TURN:
        return _ask_transient(todo, cfg=cfg, chat=chat, budget_s=budget_s, user=user)


def _ask_transient(todo: list, *, cfg: dict, chat, budget_s: float, user: set[str] | None) -> dict:
    """_transient_records' turn with the model: the records `todo` has in
    memory by now, and the ones the model makes within budget_s."""
    import queue
    out: dict = {}
    ask: list = []
    with _TRANSIENT_LOCK:
        for m in todo:
            key = _transient_key(m)
            if key in _TRANSIENT:
                out[m["id"]] = _TRANSIENT[key]
            elif key not in _TRANSIENT_BUSY:
                ask.append((key, m))
        free = max(1, remote_llm.max_parallel(cfg)) - len(_TRANSIENT_BUSY)
    # The newest rows first: a long thread's latest message is the one a
    # reader needs.
    ask.sort(key=lambda km: str(km[1].get("received") or km[1].get("sent") or ""), reverse=True)
    ask = ask[:INLINE_MSG_CAP]
    workers = min(free, len(ask))
    if workers <= 0:
        return out
    user = user if user is not None else _user_addresses()
    lock = threading.Lock()
    rows: queue.Queue = queue.Queue()
    for item in ask:
        rows.put(item)
    left = [workers]
    done = threading.Event()
    stop = threading.Event()

    def work() -> None:
        try:
            while not stop.is_set():
                try:
                    key, m = rows.get_nowait()
                except queue.Empty:
                    return
                with _TRANSIENT_LOCK:
                    if key in _TRANSIENT_BUSY:
                        continue
                    _TRANSIENT_BUSY.add(key)
                try:
                    # No thread id and no attachment flag: process() then makes
                    # no read of its own for the thread or the files.
                    msg = {**_graph_message(m), "conversationId": "", "hasAttachments": False}
                    rec = process(msg, graph=_NoMailClient(), cfg=cfg, chat=chat, full=msg,
                                  own=own_mail.sent_by_user(msg, user))
                    if rec.get("status") == "ok":
                        with _TRANSIENT_LOCK:
                            _TRANSIENT[key] = rec
                            while len(_TRANSIENT) > TRANSIENT_KEEP:
                                _TRANSIENT.pop(next(iter(_TRANSIENT)))
                        with lock:
                            if not stop.is_set():
                                out[m["id"]] = rec
                except Exception as e:
                    print(f"mail_privacy: transient read failed: {type(e).__name__}", file=sys.stderr)
                finally:
                    with _TRANSIENT_LOCK:
                        _TRANSIENT_BUSY.discard(key)
        finally:
            with lock:
                left[0] -= 1
                if left[0] == 0:
                    done.set()

    for _ in range(workers):
        threading.Thread(target=work, daemon=True).start()
    done.wait(timeout=budget_s)
    with lock:
        stop.set()
        return dict(out)


def _moved_record(m: dict, index: dict, own: bool) -> dict | None:
    """The record a message (_graph_message's shape) has under the id it had
    before it moved, stored under the new id too."""
    key = message_key(m, own)
    rec = index["by_key"].get(key) if key != "|" else None
    return _under_id(rec, m) if rec else None


def seal_output(verb: str, data, *, index: dict | None = None, cfg: dict | None = None,
                graph=None, chat=None, budget_s: float = SEAL_BUDGET_S, ctx: dict | None = None,
                only: set[str] | None = None, fixed_local: bool = False, inline: bool = True,
                transient: bool = False, draft: bool = False):
    """The read verb's JSON with every message text replaced by the remote
    model's record at the message's keep level (_sealed_fields; a facts
    row keeps FACT_FIELDS alone). Messages the model has not read are
    extracted here first, within the budget (not with `inline` False),
    and after them the ones with an error record that still waits.
    `only` seals those row ids and leaves the rest as they are (a kept
    message in an enforce read). `fixed_local`: a message kept on the
    machine is its fixed line alone (fixed_view), for a lane on its own.
    `transient`: a row with no stored record is read by the local model
    for this view alone (_transient_records); each row's keep level stays
    the one decided without that record. `draft`: the read is of one draft
    of the user's, which no model is asked for."""
    index = index if index is not None else load_index()
    cfg = cfg if cfg is not None else remote_llm.config()
    ctx = ctx if ctx is not None else keep_context(cfg)
    if isinstance(data, dict) and data.get("error"):
        return data
    conv = ""
    if verb == "get-message" and isinstance(data, dict):
        rows = [data]
    elif verb == "get-conversation" and isinstance(data, dict):
        rows = [m for m in data.get("messages") or [] if isinstance(m, dict)]
        conv = str(data.get("conversation_id") or "")
        for m in rows:
            m.setdefault("conversation_id", conv)
    elif isinstance(data, list):
        rows = [m for m in data if isinstance(m, dict) and m.get("id")]
    else:
        return data
    if only is not None:
        rows = [m for m in rows if m.get("id") in only]

    text_rows = [m for m in rows if verb in ("get-message", "get-conversation")]
    user = ctx.get("user") or _user_addresses()

    def no_ask(m: dict) -> bool:
        # The model is never asked for a draft or, for the view alone, for a
        # row that shows no text.
        return bool(draft or m.get("is_draft") or m.get("draft_id")
                    or (transient and text_rows and not _row_text(m).strip()))
    if inline:
        new, again, state = [], [], None
        for m in text_rows:
            if not m.get("id") or no_ask(m):
                continue
            msg = _graph_message(m)
            rec = index["by_id"].get(msg["id"])
            if rec is None:
                graph = graph or _default_graph()
                rec = _moved_record(msg, index, own_mail.sent_by_user(msg, user, graph))
            if never_asked(rec):
                new.append(msg)
            elif rec.get("status") == "error":
                state = state or load_state()
                if _read_asks(rec, state, user, _now()):
                    again.append((msg, rec))
        if again and not remote_llm.answers_now():
            # An outage or a load: the read answers at once.
            again = []
        if new or again:
            _inline_records(new, graph=graph or _default_graph(), cfg=cfg, chat=chat, budget_s=budget_s,
                            user=user, again=_again_order(again))
        index = load_index()

    decided = [(m, *row_decision(m, index, cfg, ctx, conv=conv)) for m in rows]
    if transient:
        made = _transient_records(verb, decided, cfg=cfg, chat=chat,
                                  budget_s=min(budget_s, TRANSIENT_BUDGET_S), fixed_local=fixed_local)
        decided = [(m, rec if rec is not None else made.get(m.get("id")), dec) for m, rec, dec in decided]
    fixed, unread, asks_now, state = 0, False, None, None
    for m, rec, dec in decided:
        if fixed_local and dec.get("level") == "local":
            view = fixed_view(m, verb)
            m.clear()
            m.update(view)
            fixed += 1
            continue
        fields = _sealed_fields(rec, dec)
        if fields.get("remote_unread"):
            unread = True
            if asks_now is None:
                asks_now, state = remote_llm.answers_now(), load_state()
            # A search row of a message that moved has no record under its id.
            msg = _graph_message(m)
            known = rec or index["by_key"].get(message_key(msg, own_mail.sent_by_user(msg, user, graph)))
            if not no_ask(m) and ((known or {}).get("status") == "ok"
                                  or (asks_now and _read_asks(known, state, user, _now()))):
                fields["read_again"] = True
        for k in (*_TEXT_KEYS, admissions_filter.WHOLE_SCORE):
            m.pop(k, None)
        m["text" if verb == "get-conversation" else "body" if verb == "get-message"
          else "preview"] = fields.pop("remote_text")
        m.update(fields)
        if dec.get("level") == "facts":
            view = facts_view(m)
            m.clear()
            m.update(view)
    note = SEALED_NOTE if only is None else KEPT_NOTE
    if unread:
        note = f"{note} {UNREAD_NOTE}"
    if fixed:
        note = f"{note} {FIXED_NOTE}"
    if isinstance(data, dict):
        if only is None:
            data["sealed"] = True
        data["_note"] = note
    elif rows:
        data.append({"_note": note})
    return data


# ── the thread brief: the ledger row's account of its thread ─────────
# A thread brief is composed in code from the remote model's records of
# every message in a conversation, the user's own included: one line per
# message, then the latest ask, deadline, offered times and people. It is
# written into the ledger row's metadata as `thread_brief`, so a Claude
# session reads `ledger.py get --id <id>` and needs no mail read at all.

def thread_brief(conv_id: str, index: dict | None = None, *, user: set[str] | None = None,
                 now: datetime | None = None) -> dict | None:
    index = index if index is not None else load_index()
    user = user if user is not None else _user_addresses()
    recs = sorted((index["by_conv"].get(conv_id) or []), key=lambda r: r.get("received") or "")
    if not recs:
        return None
    sent = {(r.get("received"), r.get("from")) for r in recs if r.get("own")}
    msgs, people, kept = [], [], ""
    latest_in = None
    strictest, reason = "full", ""
    ctx = privacy_rules.context()
    for r in recs:
        res = _completion_record(r.get("result") or {})
        own = bool(r.get("own")) or (r.get("from") or "") in user
        dec = decision_of(r, index=index, ctx=ctx)
        level = dec["level"]
        if not r.get("own") and (r.get("received"), r.get("from")) in sent:
            # The copy he got of a message he sent: shown once, and its
            # level counts.
            if privacy_rules.rank(level) < privacy_rules.rank(strictest):
                strictest, reason = level, dec.get("reason") or reason
            continue
        m = {"id": r.get("id") or "", "from": r.get("from") or "", "received": r.get("received") or "",
             "own": own}
        if level != "full":
            # Below full: no verbatim quote; at facts, no gist, ask or link.
            m["level"] = privacy_rules.plain(level)
        if r.get("status") == "ok":
            if level != "facts":
                m["gist"] = res.get("summary") or ""
                if res.get("links"):
                    m["links"] = list(res["links"])
                if res.get("quotes") and level == "full":
                    m["quotes"] = list(res["quotes"])
            if res.get("attachments"):
                atts = [a for a in res["attachments"] if isinstance(a, dict)]
                m["attachments"] = [a.get("name") for a in atts]
                # A picture worth reading (not a small inline logo): the
                # row's reader knows to run describe-attachment on it. Not
                # on a message whose files stay on the machine.
                import mail_images
                if not dec.get("files_kept") and any(a.get("image") and not mail_images.small(
                        {"is_inline": a.get("inline"), "size": a.get("size")}) for a in atts):
                    m["has_images"] = True
            if not own:
                m.update({"state": res.get("state"),
                          "ask": (res.get("ask") or "") if level != "facts" else "",
                          "deadline": res.get("deadline") or "",
                          "offered_times": list(res.get("offered_times") or [])})
                latest_in = (r, res, level)
            elif res.get("awaits_reply"):
                m.update({"awaits_reply": True,
                          "asked": (res.get("asked_of_them") or "") if level != "facts" else ""})
            if level != "facts":
                for p in res.get("people") or []:
                    if isinstance(p, dict) and p.get("name") and p not in people:
                        people.append({"name": p["name"], "role": p.get("role", "")})
        else:
            m["unread"] = True
        if level == "local":
            kept = kept or dec.get("reason") or "withheld"
        if privacy_rules.rank(level) < privacy_rules.rank(strictest):
            strictest, reason = level, dec.get("reason") or reason
        msgs.append(m)
    own_msgs = [m for m in msgs if m["own"]]
    last_in = max((m for m in msgs if not m["own"]), key=lambda m: m["received"], default=None)
    brief = {"updated": _iso(now or _now()), "conversation_id": conv_id,
             "subject": recs[0].get("subject") or "", "messages": msgs,
             "message_count": len(msgs), "latest": recs[-1].get("received") or "",
             "last_inbound": (last_in or {}).get("received", ""),
             "last_from_user": own_msgs[-1]["received"] if own_msgs else "",
             "user_replied_after_latest": bool(own_msgs and last_in
                                               and own_msgs[-1]["received"] > last_in["received"]),
             "people": people[:12], "written_by": "remote model"}
    # The thread ends on the user's own question: the next move is theirs,
    # and the row waits (ledger.waiting_on_reply) until they answer.
    last_own = own_msgs[-1] if own_msgs else None
    if last_own and last_own.get("awaits_reply") and (
            not last_in or last_own["received"] > last_in["received"]):
        brief["waiting_on_reply"] = {"since": last_own["received"],
                                     "asked": last_own.get("asked") or ""}
    links = []
    for m in msgs:
        for u in m.get("links") or []:
            if u not in links:
                links.append(u)
    if links:
        brief["links"] = links[:LINKS_CAP]
    if latest_in:
        r, res, level = latest_in
        brief.update({"ask": (res.get("ask") or "") if level != "facts" else "", "state": res.get("state"),
                      "needs_reply": bool(res.get("needs_reply")),
                      "response_mode": res.get("response_mode") or "unknown",
                      "deadline": res.get("deadline") or "",
                      "offered_times": list(res.get("offered_times") or []),
                      "scheduling": res.get("scheduling") or "none",
                      "domain": res.get("domain") or ""})
        letter = letter_of(res)
        if letter:
            # At facts the role alone: the person and the place are text.
            brief["letter"] = letter if level != "facts" else {"role": letter["role"]}
        work = work_of(res)
        if work:
            brief["work"] = work if level != "facts" else {"kind": work["kind"], "role": work["role"]}
    if strictest != "full":
        # The thread's strictest level, in plain words for whoever reads
        # the row, and its code for the lanes.
        brief["keep_level"] = strictest
        brief["kept_level"] = privacy_rules.plain(strictest)
        if reason:
            brief["kept_reason"] = reason
    if kept:
        brief[KEPT_FIELD] = kept
    return brief


def _own_record(by_key: dict, m: dict, sent: bool) -> dict | None:
    """The record of a message that names the user as its sender. A sent
    message he moved since then keeps the record it got as his own."""
    return by_key.get(message_key(m, sent)) or by_key.get(message_key(m, True))


def _read_own(msgs: list[dict], *, graph, cfg: dict, chat, user: set[str],
              now: datetime) -> tuple[list[tuple[dict, bool]], int]:
    """Read the messages among a thread's `msgs` that name the user as their
    sender and have no good record. Returns ([(message, whether the mailbox
    shows it as sent by him)], how many were asked for); one it does not is
    read and scored as anyone else's. One the server broke on waits for its
    next try. After the last one it is left alone, but for one more try each
    time newer mail is in the thread."""
    import admissions_filter as af
    by_key = load_index()["by_key"]
    own = [(m, own_mail.sent_by_user(m, user, graph, strict=True)) for m in msgs
           if not m.get("isDraft") and own_mail.from_line_names(m, user)]
    newest = max((m.get("receivedDateTime") or "" for m in msgs if not m.get("isDraft")), default="")

    def ask(rec: dict) -> bool:
        if rec.get("status") == "ok":
            return False
        if rec.get("fault") != remote_llm.TEXT:
            return True
        return _own_due(rec, now) if _own_waits(rec, now) else newest > str(rec.get("ts") or "")
    todo = [m for m, sent in own if ask(_own_record(by_key, m, sent) or {})]
    proof = {id(m): sent for m, sent in own}
    for m in _inline_records(todo, graph=graph, cfg=cfg, chat=chat, user=user, budget_s=SEAL_BUDGET_S):
        # The call outlives the tick's time, and the tick's end can end it
        # with no record. The try is noted here; a late answer still counts.
        sent = proof[id(m)]
        _dec, kept = _keep_fields(m, af.whole_text(m), cfg, own=sent)
        remote_llm.append(EXTRACTIONS, _own_try(
            {**_base_record(m, sent), **({"own": True} if sent else {}), **kept, "status": "error",
             "body_chars": len(af.body_text(m)),
             "error": "request failed: no answer in the tick's time", "fault": remote_llm.TEXT},
            by_key.get(message_key(m, sent))))
    return own, len(todo)


def _keep_waiting(prev: dict | None, brief: dict) -> None:
    """Carry over that the thread waits for the other side while no newer
    message is in it. A message the user filed out of Sent Items is read as
    anyone's, so its new record does not say it. Only the mark is kept, not
    the words."""
    since = str(((prev or {}).get("waiting_on_reply") or {}).get("since") or "")
    if (since > str(brief.get("last_inbound") or "") and since >= str(brief.get("last_from_user") or "")
            and "waiting_on_reply" not in brief):
        brief["waiting_on_reply"] = {"since": since, "asked": ""}


def _brief_stale(prev: dict | None, brief: dict) -> bool:
    if not prev:
        return True
    return (prev.get("latest") != brief.get("latest")
            or prev.get("keep_level") != brief.get("keep_level")
            or prev.get("own_rule") != brief.get("own_rule")
            or prev.get("response_mode") != brief.get("response_mode")
            or prev.get("needs_reply") != brief.get("needs_reply")
            or bool(prev.get("own_checked")) != bool(brief.get("own_checked"))
            or prev.get("own_next") != brief.get("own_next")
            or prev.get("message_count") != brief.get("message_count"))


def sync_briefs(*, graph=None, chat=None, cap: int = SEAL_INLINE_CAP, now: datetime | None = None,
                rows: list[dict] | None = None, write=None,
                own_sent: dict | None = None, shut: bool = False) -> dict:
    """Write a thread brief onto every open ledger row that has a
    conversation id. The user's own messages in those threads are
    extracted here (at most `cap` threads fetched per call), since the tick
    skips them. `own_sent` is {conversation id: the user's latest send}
    (the tick's state): a thread he wrote in after its brief is fetched
    again even when nothing came in. A thread with a record of the user's
    that says nothing of the mailbox (load_index, `old_own`) is fetched once
    more, when the sent mail is read (_note_sends). Its stored brief stays
    until then, unless the new one is kept closer. A thread with no record
    left gets a brief with no messages. With `shut` the owner has just made
    the thread of these rows private again: one with no record at all gets
    that brief too, at `local`, since nobody knows its level. Then each row
    gets its privacy label (sync_levels). Owner process; no brief is written
    unless mail is enforced, the labels are."""
    cfg = remote_llm.config()
    given, put = rows, write
    if not remote_llm.enforcing("mail", cfg):
        return {"skipped": "mail switch is not enforce or sealed", "labels": sync_levels(given, put)}
    import ledger as ledger_mod
    rows = rows if rows is not None else ledger_mod.get_open_entries()
    write = write or ledger_mod.set_metadata
    now = now or _now()
    user = _user_addresses()
    index = load_index()
    if own_sent is None:
        own_sent = load_state().get("sent_threads") or {}
    # Until the sent mail is read, a record of his own may come back with no
    # model call (_keep_own_records), so those threads are not fetched yet.
    unread = bool(index.get("old_own")) and load_state().get("sent_rule") != privacy_rules.SENT_RULE
    out = {"rows": 0, "written": 0, "fetched": 0, "own_extracted": 0, "errors": 0}
    for row in rows:
        conv = (row.get("conversation_id") or "").strip()
        if not conv:
            continue
        out["rows"] += 1
        prev = row.get("thread_brief") if isinstance(row.get("thread_brief"), dict) else None
        recs = index["by_conv"].get(conv) or []
        latest = max((r.get("received") or "" for r in recs), default="")
        # The thread is fetched once per state of the row: when no brief
        # exists yet, or when mail arrived since the last one. That is when
        # the user's own replies may be missing from the store.
        # So is a thread the user wrote in after the brief: his reply is
        # the newest message, and no inbound mail will come to show it.
        # A reply of his the server broke on keeps the thread unchecked;
        # `own_next` is when it is asked for again.
        old = conv in index.get("old_own", ())
        refresh = old and (prev or {}).get("own_rule") != privacy_rules.SENT_RULE
        same = bool(prev and not refresh and prev.get("latest") == latest
                    and str(own_sent.get(conv) or "") <= str(prev.get("updated") or ""))
        own_checked = same and bool(prev.get("own_checked"))
        own_next = str(prev.get("own_next") or "") if same else ""
        if not own_checked and own_next <= _iso(now) and out["fetched"] < cap and not (old and unread):
            try:
                graph = graph or _default_graph()
                msgs, _trunc = graph.get_conversation_messages(conv, top=50)
                out["fetched"] += 1
                own, asked = _read_own(msgs, graph=graph, cfg=cfg, chat=chat, user=user, now=now)
                out["own_extracted"] += asked
                index = load_index()
                refresh = False
                # Not while a reply of his waits for the server: it is read
                # on a later tick.
                waiting = [r for r in (_own_record(index["by_key"], m, sent) for m, sent in own)
                           if _own_waits(r, now)]
                own_checked = not waiting
                own_next = min(map(_own_next, waiting), default="")
            except Exception as e:
                out["errors"] += 1
                print(f"mail_privacy.sync_briefs: {conv[-12:]}: {str(e)[:120]}", file=sys.stderr)
        brief = thread_brief(conv, index, user=user, now=now)
        empty = brief is None and old and (own_checked or bool(unread and prev))
        gone = brief is None and shut
        if empty or gone:
            # The record it was made from counts for nothing, and there is
            # no other: the message left the mailbox, or is not read yet.
            brief = {"updated": _iso(now), "conversation_id": conv, "messages": [], "message_count": 0,
                     "latest": "", "written_by": "remote model"}
        if gone:
            brief.update(keep_level="local", kept_level=privacy_rules.plain("local"))
        if brief is None or (refresh and prev and not empty and privacy_rules.rank(brief.get("keep_level") or "full")
                             >= privacy_rules.rank(prev.get("keep_level") or "full")):
            continue
        if old and not refresh:
            brief["own_rule"] = privacy_rules.SENT_RULE
        _keep_waiting(prev, brief)
        brief["own_checked"] = own_checked
        if own_next:
            brief["own_next"] = own_next
        if _brief_stale(prev, brief):
            try:
                write(row["id"], thread_brief=brief)
                out["written"] += 1
            except Exception as e:
                out["errors"] += 1
                print(f"mail_privacy.sync_briefs: write {row.get('id')}: {str(e)[:120]}", file=sys.stderr)
    # The other threads a row's people got the owner's later mail in
    # (ledger.elsewhere): his messages there get records too, so the
    # nightly reconcile can read the row and those threads as one. No row
    # holds those threads, so no brief is written for them.
    mine = {(r.get("conversation_id") or "").strip() for r in rows}
    for conv, at in sorted(_elsewhere_convs(rows, ledger_mod).items()):
        if conv in mine:
            continue
        if out["fetched"] >= cap:
            break
        recs = [r for r in index["by_conv"].get(conv) or []
                if r.get("own") or (r.get("from") or "") in user]
        have = max((str(r.get("received") or "") for r in recs), default="")
        if have and have >= at and not any(_own_due(r, now) for r in recs):
            continue    # his newest message there has its record, and none there is due
        try:
            graph = graph or _default_graph()
            msgs, _trunc = graph.get_conversation_messages(conv, top=50)
            out["fetched"] += 1
            _own, asked = _read_own(msgs, graph=graph, cfg=cfg, chat=chat, user=user, now=now)
            out["own_extracted"] += asked
            index = load_index()
        except Exception as e:
            out["errors"] += 1
            print(f"mail_privacy.sync_briefs: {conv[-12:]}: {str(e)[:120]}", file=sys.stderr)
    out["labels"] = sync_levels(given, put)
    return out


def sync_levels(rows: list[dict] | None = None, write=None) -> dict:
    """Write onto every ledger row, open or closed (a plugin's too), the
    level the owner's privacy rules, his keep list and the mail's records
    give it (keep_gate.label_changes: `rule_level`), and take it off a row
    nothing holds any more; then the same for the mail filed to a project
    (project_store.label_filed_mail). A resident process reads none of
    those, so its reads go by this label (ledger.shown_kept). A new
    install with no ledger table yet has no rows. It holds with
    the mail switch off too: a rule needs no mail check. With `rows`, those
    alone. Owner process: elsewhere nothing is read or written. Never
    raises."""
    out = {"rows": 0, "written": 0, "errors": 0}
    if not privacy_rules.owner():
        return {"skipped": "not an owner process"}
    try:
        import keep_gate
        import ledger as ledger_mod
        given = rows is not None
        try:
            rows = rows if given else ledger_mod.get_all_entries()
        except sqlite3.OperationalError as e:
            if "no such table: ledger" not in str(e):
                raise
            rows = []
        write = write or ledger_mod.set_metadata
        changes = keep_gate.label_changes(rows)
    except Exception as e:
        print(f"mail_privacy.sync_levels: {str(e)[:120]}", file=sys.stderr)
        return {**out, "errors": 1}
    out["rows"] = len(rows)
    for rid, level in changes.items():
        try:
            write(rid, **{keep_gate.ROW_KEY: level or ledger_mod.DROP})
            out["written"] += 1
        except Exception as e:
            out["errors"] += 1
            print(f"mail_privacy.sync_levels: write {rid}: {str(e)[:120]}", file=sys.stderr)
    if not given:
        try:
            import project_store
            out["filed"] = project_store.label_filed_mail(rows)
        except Exception as e:
            out["errors"] += 1
            print(f"mail_privacy.sync_levels: filed mail: {str(e)[:120]}", file=sys.stderr)
    return out


def _elsewhere_convs(rows: list[dict], ledger_mod) -> dict[str, str]:
    """{conversation: the newest of the owner's messages there a record
    names} for the `elsewhere` records of the open rows with a
    conversation id, the rows whose threads the mail client here reads.
    A row with a Gmail thread id alone has Gmail threads in its record."""
    out: dict[str, str] = {}
    for row in rows:
        if not isinstance(row, dict) or not (row.get("conversation_id") or "").strip():
            continue
        rec = ledger_mod.elsewhere(row)
        last = (rec or {}).get("last") if isinstance((rec or {}).get("last"), dict) else {}
        for c in (rec or {}).get("conversation_ids") or []:
            if c:
                out[str(c)] = max(out.get(str(c), ""), str(last.get(c) or rec.get("at") or ""))
    return out


# ── the calendar shim ─────────────────────────────────────────────────

PERSONAL_CATEGORIES = {"personal", "family", "private", "medical", "health"}


def shim_event(ev: dict) -> dict:
    """One Graph event reduced to what scheduling and triage need: times,
    a title (\"personal\" for a personal or private event), how it shows,
    attendee count, online flag, EA hold flag and its id."""
    cats = [str(c) for c in ev.get("categories") or []]
    personal = (any(c.lower() in PERSONAL_CATEGORIES for c in cats)
                or str(ev.get("sensitivity") or "").lower() in ("private", "personal", "confidential"))

    def when(v):
        if isinstance(v, dict):
            return v.get("dateTime", "")[:19]
        return str(v or "")[:19]

    return {
        "id": ev.get("id", ""),
        "start": when(ev.get("start")),
        "end": when(ev.get("end")),
        "all_day": bool(ev.get("isAllDay")),
        "title": "personal" if personal else (ev.get("subject") or "")[:120],
        "show_as": ev.get("showAs", ""),
        "attendees": len(ev.get("attendees") or []),
        "online": bool(ev.get("onlineMeeting") or ev.get("isOnlineMeeting")),
        "ea_hold": "EA Hold" in cats,
        "recurring": bool(ev.get("seriesMasterId") or ev.get("recurrence")),
    }


# ── the reduced briefing ──────────────────────────────────────────────

PREVIEW_KEYS = ("body_preview", "bodyPreview", "preview", "snippet")
EVENT_SECTIONS = ("todays_events", "tomorrows_events")


def _stub(rec: dict) -> dict:
    res = rec.get("result") or {}
    if res.get("sensitivity") == "confidential":
        return {"confidential": res.get("confidential_kind", "other"),
                "needs_reply": res.get("needs_reply"),
                "deadline": res.get("deadline", "")}
    return {k: res.get(k) for k in ("ask", "needs_reply", "deadline", "scheduling",
                                     "people", "tone", "summary")}


def reduce_briefing(briefing: dict, index: dict) -> tuple[dict, dict]:
    """(reduced copy, stats): the briefing as an enforce mode would hand it
    to a hosted model. Every mail preview becomes the extracted record (a
    stub for a confidential thread). A message kept on the machine or at
    facts keeps only who sent it and whether it needs a reply by a date; a
    local one loses its subject too. Each kept stub names its level in
    plain words. Mail never extracted keeps its preview. Events go through
    the shim."""
    stats = {"previews": 0, "replaced": 0, "confidential": 0, "kept": 0, "unknown": 0,
             "events": 0}

    def find(item):
        mid = item.get("message_id") or item.get("id") or ""
        rec = index["by_id"].get(mid)
        if rec:
            return rec
        conv = item.get("conversation_id") or item.get("conversationId") or ""
        recs = [r for r in index["by_conv"].get(conv) or [] if r.get("status") == "ok"]
        return recs[-1] if recs else (index["by_conv"].get(conv) or [None])[-1]

    def walk(obj):
        if isinstance(obj, list):
            return [walk(v) for v in obj]
        if not isinstance(obj, dict):
            return obj
        out = {k: walk(v) for k, v in obj.items()}
        keys = [k for k in PREVIEW_KEYS if isinstance(obj.get(k), str)]
        if keys:
            stats["previews"] += 1
            rec = find(obj)
            level = level_of(rec, index=index) if rec is not None else "full"
            if rec is None:
                stats["unknown"] += 1
            elif level in ("local", "facts"):
                for k in keys:
                    out.pop(k, None)
                res = rec.get("result") or {}
                if level == "local" and "subject" in out:
                    out["subject"] = "(kept on your machine)"
                out["extracted"] = {KEPT_FIELD: True, "kept_level": privacy_rules.plain(level),
                                    "needs_reply": res.get("needs_reply"),
                                    "deadline": res.get("deadline", "")}
                stats["kept"] += 1
            elif rec.get("status") == "ok":
                for k in keys:
                    out.pop(k, None)
                out["extracted"] = _stub(rec)
                if level != "full":
                    out["extracted"]["kept_level"] = privacy_rules.plain(level)
                stats["replaced"] += 1
                if (rec.get("result") or {}).get("sensitivity") == "confidential":
                    stats["confidential"] += 1
            else:
                stats["unknown"] += 1
        return out

    reduced = {}
    for k, v in briefing.items():
        if k in EVENT_SECTIONS and isinstance(v, list):
            reduced[k] = [shim_event(e) if isinstance(e, dict) else e for e in v]
            stats["events"] += len(v)
        else:
            reduced[k] = walk(v)
    return reduced, stats


def _size(obj) -> int:
    return len(json.dumps(obj, default=str))


SHADOW_DIR = EA_DIR / "state" / "remote-llm-shadow"
REDUCED_BRIEFING = SHADOW_DIR / "briefing-reduced.json"
REAL_BRIEFING = EA_DIR / "state" / "briefing-latest.json"


def _write_reduced(payload: str) -> None:
    """The reduced copy holds less than the real briefing beside it, so it
    goes in the resident's space, where the sample runs read it."""
    import resident_io
    resident_io.make_dir(REDUCED_BRIEFING.parent)
    resident_io.update_text(REDUCED_BRIEFING, lambda _old: payload)


def shadow_briefing() -> dict:
    cfg = remote_llm.config()
    if remote_llm.mode("mail", cfg) != "shadow":
        return {"skipped": "mail switch is off"}
    import resident_io
    text = resident_io.read_text(REAL_BRIEFING)
    if not text:
        return {"skipped": "no briefing"}
    briefing = json.loads(text)
    done = remote_llm.read(BRIEFINGS)
    if done and done[-1].get("briefing_generated") == briefing.get("generated_at", ""):
        return {"skipped": "this briefing is already reduced"}
    reduced, stats = reduce_briefing(briefing, load_index())
    sections = {}
    for k in briefing:
        a, b = _size(briefing[k]), _size(reduced.get(k))
        if a > 2000 or a != b:
            sections[k] = [a, b]
    _write_reduced(json.dumps(reduced, indent=1, default=str))
    rec = {"ts": _iso(_now()), "briefing_generated": briefing.get("generated_at", ""),
           "real_bytes": _size(briefing), "reduced_bytes": _size(reduced),
           "sections": sections, **stats}
    remote_llm.append(BRIEFINGS, rec)
    return rec


# ── the Claude sample runs ────────────────────────────────────────────

SAMPLE_MODEL = "claude-opus-5-5"
JUDGE_MODEL = "sonnet"
SAMPLE_TIMEOUT_S = 900

SAMPLE_PROMPT = """SHADOW SAMPLE RUN. Nothing you write is posted and you must not act.
You are the executive assistant writing the user's morning briefing. Follow
the skill below. Read the briefing JSON at {path} with the Read tool; you
have no other tool. Write the briefing text you would post, then stop.

=== SKILL ===
{skill}
=== END SKILL ==="""

JUDGE_PROMPT = """Two morning briefings were written from the same day's data. A saw the full data;
B saw a reduced copy in which email previews were replaced by extracted fields. Compare them.
Answer with JSON only: {{"missing_in_b": [items A surfaces that B leaves out],
"extra_in_b": [items B surfaces that A does not], "wrong_in_b": [facts B states differently
from A], "verdict": "same" | "minor" | "major"}}. Each item is one short line.

=== A ===
{a}
=== B ===
{b}"""


def _claude_bin() -> str:
    for p in (EA_BOT_HOME / ".local" / "bin" / "claude", Path("/usr/local/bin/claude")):
        if p.exists():
            return str(p)
    return "claude"


def _run_claude(prompt: str, model: str, tools: str, *,
                timeout: float = SAMPLE_TIMEOUT_S) -> dict:
    """One Claude run as the resident: {"text", "cost_usd", "rc",
    "stderr"}. A run with tools streams its events, and the work record
    keeps it as a turn (item_work); a tool-less run is one call, which
    hosted_text records where it is the caller. Raises NotSetUp where
    Claude is not set up here (model_routing)."""
    _routing.need_set_up("claude")
    claude_bin = _claude_bin()
    stream = bool(tools)
    args = ["-p", "--model", model, "--output-format", "stream-json" if stream else "json",
            "--strict-mcp-config", "--no-session-persistence"] + (["--verbose"] if stream else [])
    if tools:
        args += ["--allowedTools", tools,
                 "--disallowedTools", "Bash,Write,Edit,WebFetch,WebSearch,Agent,NotebookEdit"]
    else:
        args += ["--tools", ""]
    # No MCP server and no claude.ai connector; claude_cli.apply adds the
    # lane permission mode, so a tool outside `tools` is refused. ea-bot's
    # claude signs in from its own settings: no login goes on this command
    # line, which every local account can read in the process list.
    cmd = (["sudo", "-n", "-u", "ea-bot", "env", f"HOME={EA_BOT_HOME}", f"EA_DIR={EA_DIR}",
            f"PATH={os.environ.get('PATH', '/usr/bin:/bin')}"]
           + [f"{k}={v}" for k, v in claude_cli.no_connector_env(args).items()]
           + [claude_bin]
           + claude_cli.apply(args, claude_bin=claude_bin, as_ea_bot=True))
    started = time.time()
    # The prompt goes on standard input, so no process list shows it.
    p = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=timeout,
                       cwd=str(EA_BOT_HOME))
    out = p.stdout or ""
    data = {}
    if stream:
        for line in out.splitlines():
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if isinstance(ev, dict) and ev.get("type") == "result":
                data = ev
        _work_record_turn(out, prompt, model=model, started=started, rc=p.returncode)
    if not data:
        try:
            data = json.loads(out[out.find("{"):out.rfind("}") + 1])
        except ValueError:
            data = {}
    # What the run says of ea-bot's sign-in; its words are in the error
    # stream only where the run gave no result.
    import claude_login
    claude_login.note_run(data, "" if data.get("result") else (p.stderr or "")[-300:])
    return {"text": str(data.get("result") or ""), "cost_usd": data.get("total_cost_usd"),
            "rc": p.returncode, "stderr": (p.stderr or "")[-300:]}


def _work_record_turn(stream: str, prompt: str, *, model: str, started: float, rc: int) -> None:
    """A run with tools for the work record: its prompt and its event
    stream, as a spool the bot or the nightly job records (an evaluation:
    the mail shadow's sample). Never raises."""
    try:
        import item_work
        if not item_work.enabled():
            return
        cap = item_work.Capture.of_text("claude-stream-json", stream, prompt=prompt)
        cap.started = started
        item_work.turn_capture(cap, harness="claude-code", meta={
            "task": "sample", "lane": "mail-sample", "model": model, "purpose": "evaluation",
            "persisted": False, "rc": rc, "ok": rc == 0})
    except Exception:
        pass


def claude_sample() -> dict:
    cfg = remote_llm.config()
    if remote_llm.mode("mail", cfg) != "shadow":
        return {"skipped": "mail switch is off"}
    try:
        _routing.need_set_up("claude")
    except _routing.RoutingRefused as e:
        return {"skipped": str(e)}
    day = datetime.now().strftime("%Y-%m-%d")
    if any(s.get("day") == day for s in remote_llm.read(SAMPLES)):
        return {"skipped": "today's sample is done"}
    briefs = remote_llm.read(BRIEFINGS)
    if not briefs or not str(briefs[-1].get("ts", "")).startswith(_iso(_now())[:10]):
        return {"skipped": "no reduced briefing yet today"}
    # Both runs must read the same day's data: the real briefing must be
    # the one the reduced copy was built from.
    import resident_io
    try:
        real = json.loads(resident_io.read_text(REAL_BRIEFING) or "{}")
    except ValueError:
        real = {}
    if real.get("generated_at", "") != briefs[-1].get("briefing_generated"):
        return {"skipped": "the real briefing changed since the reduced copy was built"}
    skill = (REPO / "skills" / "morning-briefing.md").read_text()
    a = _run_claude(SAMPLE_PROMPT.format(path=REAL_BRIEFING, skill=skill), SAMPLE_MODEL, "Read")
    b = _run_claude(SAMPLE_PROMPT.format(path=REDUCED_BRIEFING, skill=skill), SAMPLE_MODEL, "Read")
    verdict = {}
    if a["text"] and b["text"]:
        j = _run_claude(JUDGE_PROMPT.format(a=a["text"], b=b["text"]), JUDGE_MODEL, "")
        t = j["text"]
        try:
            verdict = json.loads(t[t.find("{"):t.rfind("}") + 1])
        except ValueError:
            verdict = {"verdict": "unparsed", "raw": t[:500]}
        verdict["cost_usd"] = j.get("cost_usd")
    sdir = remote_llm.store_dir() / "samples"
    sdir.mkdir(mode=0o700, exist_ok=True)
    for name, body in ((f"{day}-full.md", a["text"]), (f"{day}-reduced.md", b["text"]),
                       (f"{day}-judge.json", json.dumps(verdict, indent=1))):
        _owner_trust.write_owner_file(sdir / name, body.encode(), mode=0o600)
    rec = {"ts": _iso(_now()), "day": day,
           "full_ok": bool(a["text"]), "reduced_ok": bool(b["text"]),
           "verdict": verdict.get("verdict"),
           "missing": len(verdict.get("missing_in_b") or []),
           "extra": len(verdict.get("extra_in_b") or []),
           "wrong": len(verdict.get("wrong_in_b") or []),
           "cost_usd": [a.get("cost_usd"), b.get("cost_usd"), verdict.get("cost_usd")]}
    remote_llm.append(SAMPLES, rec)
    return rec


# ── measurement ───────────────────────────────────────────────────────

def _sent_since(graph, since: datetime) -> list[dict]:
    """The messages in Sent Items sent since `since`, newest first, with the
    header fields own_mail reads. A listing that fails is raised and never
    asked again without those fields: the caller tries again later, while an
    automatic reply taken for the user's own words would count for good."""
    return graph.graph_get_all("/me/mailFolders/sentitems/messages", {
        "$select": "id,conversationId,sentDateTime,receivedDateTime,from,isDraft,subject,"
                   "toRecipients,ccRecipients,internetMessageHeaders",
        "$filter": f"sentDateTime ge {_iso(since)}",
        "$orderby": "sentDateTime desc",
        "$top": 200,
    })


def _ledger_rows(since: datetime) -> list[dict]:
    try:
        import ledger
        con = ledger.guarded_connect(ledger.DB_PATH, read_only=True)
    except Exception as e:
        print(f"mail_privacy: ledger unreadable: {e}", file=sys.stderr)
        return []
    try:
        cur = con.execute(
            "SELECT id, type, deadline, conversation_id, created_at FROM ledger "
            "WHERE created_at >= ? AND (source IS NULL OR source = '') "
            "AND conversation_id IS NOT NULL AND conversation_id != ''",
            (since.strftime("%Y-%m-%d %H:%M:%S"),))
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        con.close()


def _tagger_states() -> dict:
    """message id -> (state tag, domain tag) from the Haiku tagger's log."""
    out = {}
    try:
        path = _owner_trust.private_dir() / "mail-tagger.jsonl"
        with open(path, errors="replace") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("event") != "tagged" or not r.get("id"):
                    continue
                cats = r.get("cats") or []
                st = next((c for c in cats if c in STATES), "")
                dom = next((c for c in cats if c in DOMAINS), "")
                out[r["id"]] = (st, dom)
    except OSError:
        pass
    return out


# The kinds of an extraction error, in the words the report uses: counts
# only, never the error's text. The first match wins.
ERROR_KINDS = (
    ("mail read", ("fetch failed",)),
    ("breaker open", ("circuit open",)),
    ("endpoint", ("HTTP ", "request failed", "server error", "no free request slot",
                  "the remote endpoint", "remote-llm.json", "answered by")),
    ("frozen setup", ("frozen setup failed",)),
    ("extraction code", ("extraction failed",)),
)
ERROR_KIND_OTHER = "model answer"


def error_kind(rec: dict) -> str:
    """The kind of one errored record, by the first words of its error (a
    fixed word, never the text). A record the model was still loading for is
    an endpoint error; a text the model answered badly (not JSON, empty) is
    the model's answer."""
    if rec.get("loading"):
        return "endpoint"
    text = str(rec.get("error") or "")
    for kind, starts in ERROR_KINDS:
        if text.startswith(starts):
            return kind
    return ERROR_KIND_OTHER


def errors_by_kind(recs) -> dict[str, int]:
    """{kind: count} of the errored records, kinds with none left out, in
    the report's order."""
    counts: dict[str, int] = {}
    for r in recs:
        if r.get("status") == "error":
            k = error_kind(r)
            counts[k] = counts.get(k, 0) + 1
    order = [k for k, _ in ERROR_KINDS] + [ERROR_KIND_OTHER]
    return {k: counts[k] for k in order if k in counts}


def measure(*, graph=None, now: datetime | None = None, with_mail: bool = True) -> dict:
    """Every number the reports use, from the store plus three reads:
    sent mail (did the user reply), the ledger and the tagger log."""
    now = now or _now()
    cfg = remote_llm.config()
    index = load_index()
    recs = list(index["by_key"].values())
    fz = _frozen_setup()
    if fz and fz.get("frozen_at"):
        # After a freeze the numbers cover the test window only: mail that
        # arrived once the tuned setup was live.
        recs = [r for r in recs if str(r.get("received") or "") >= fz["frozen_at"]]
    ok = [r for r in recs if r.get("status") == "ok"]
    out: dict = {"messages": len(recs),
                 "ok": len(ok),
                 "errors": sum(1 for r in recs if r.get("status") == "error"),
                 "errors_by_kind": errors_by_kind(recs),
                 "not_yet_redone": sum(1 for r in recs if r.get("status") == "withheld")}
    reasons: dict[str, int] = {}
    levels = {lvl: 0 for lvl in privacy_rules.LEVELS}
    ctx = privacy_rules.context()
    for r in recs:
        dec = decision_of(r, index=index, ctx=ctx)
        levels[dec["level"]] = levels.get(dec["level"], 0) + 1
        if dec["level"] != "full":
            why = dec.get("reason") or kept_reason(r) or r.get("reason", "")
            key = ("admissions" if why == "admissions" else "your rules" if why == "your rule"
                   else "withheld" if why == "withheld" else "list")
            reasons[key] = reasons.get(key, 0) + 1
    out["kept"] = sum(reasons.values())
    out["kept_by_reason"] = reasons
    out["kept_by_level"] = {k: v for k, v in levels.items() if k != "full"}
    kinds: dict[str, int] = {}
    for r in ok:
        res = r["result"]
        if res.get("sensitivity") == "confidential":
            kinds[res.get("confidential_kind", "other")] = kinds.get(res.get("confidential_kind", "other"), 0) + 1
    out["confidential"] = sum(kinds.values())
    out["confidential_kinds"] = kinds
    out["tone_flags"] = sum(1 for r in ok if r["result"].get("tone"))

    all_calls = remote_llm.read("calls.jsonl")
    # The model's reloads apart from its failures, the past week by day
    # (remote_llm.reload_stats): counts and minutes only.
    try:
        out["reloads"] = remote_llm.reload_stats(all_calls, days=RELOAD_DAYS)
    except Exception as e:
        out["reloads"] = {"error": type(e).__name__}
    calls = [c for c in all_calls if c.get("purpose") == "mail-extract"]
    lat = [c["latency_ms"] / 1000 for c in calls if c.get("ok") and c.get("latency_ms") is not None]
    out["calls"] = len(calls)
    out["call_errors"] = sum(1 for c in calls if not c.get("ok"))
    out["latency_p50_s"] = _quantile(lat, 0.5)
    out["latency_p95_s"] = _quantile(lat, 0.95)
    out["cold_starts"] = sum(1 for c in calls if (c.get("latency_ms") or 0) >= COLD_MS)
    out["chars_sent"] = sum(c.get("prompt_chars") or 0 for c in calls)

    if ok and with_mail:
        earliest = min((_parse(r.get("received")) or now) for r in ok)
        # Did the user reply within three days of each message?
        try:
            sent = _sent_since(graph or _default_graph(), earliest)
        except Exception as e:
            sent = None
            out["reply_check_error"] = str(e)[:200]
        if sent is not None:
            by_conv: dict[str, list[datetime]] = {}
            for s in sent:
                t = _parse(s.get("sentDateTime"))
                if t and s.get("conversationId"):
                    by_conv.setdefault(s["conversationId"], []).append(t)
            replied = flagged = both = 0
            for r in ok:
                got = _parse(r.get("received"))
                if not got or now - got < REPLY_WINDOW:
                    continue
                did = any(got < t <= got + REPLY_WINDOW
                          for t in by_conv.get(r.get("conversation_id"), []))
                nr = bool(r["result"].get("needs_reply"))
                replied += did
                flagged += nr
                both += did and nr
            out["replied"] = replied
            out["needs_reply_recall"] = _pct(both, replied)
            out["needs_reply_precision"] = _pct(both, flagged)
        # The ledger rows created from those threads.
        rows = _ledger_rows(earliest)
        by_conv_ok: dict[str, list[dict]] = {}
        for r in ok:
            by_conv_ok.setdefault(r.get("conversation_id"), []).append(r["result"])
        matched = acted = dl_rows = dl_hit = dl_same = 0
        for row in rows:
            res = by_conv_ok.get(row["conversation_id"])
            if not res:
                continue
            matched += 1
            if any(x.get("needs_reply") or x.get("state") in ACTION_STATES or x.get("ask") for x in res):
                acted += 1
            if row.get("deadline"):
                dl_rows += 1
                dls = [x.get("deadline") for x in res if x.get("deadline")]
                if dls:
                    dl_hit += 1
                    if str(row["deadline"])[:10] in dls:
                        dl_same += 1
        out["ledger_rows"] = matched
        out["ledger_recall"] = _pct(acted, matched)
        out["deadline_rows"] = dl_rows
        out["deadline_recall"] = _pct(dl_hit, dl_rows)
        out["deadline_same_date"] = _pct(dl_same, dl_rows)
    tags = _tagger_states()
    pairs = [(tags[r["id"]], r["result"]) for r in ok if r.get("id") in tags]
    out["tagger_pairs"] = len(pairs)
    out["state_agreement"] = _pct(sum(1 for (st, _), res in pairs if st and st == res["state"]),
                                  sum(1 for (st, _), _res in pairs if st))
    out["domain_agreement"] = _pct(sum(1 for (_, d), res in pairs if d and d == res["domain"]),
                                   sum(1 for (_, d), _res in pairs if d))

    rel = [r for r in remote_llm.read(RELEASES) if not r.get("shadow")]
    out["chat_reads"] = len(rel)
    out["chat_reads_flagged"] = sum(1 for r in rel if r.get("flagged_threads"))
    out["chat_flagged_threads"] = len({t for r in rel for t in r.get("flagged_threads") or []})
    # Reads of kept mail by the model of the turn (its name, as data) and
    # by level; a read from before the levels counts under `unknown`.
    by_model: dict[str, int] = {}
    by_level: dict[str, int] = {}
    for r in rel:
        lv = {k: v for k, v in (r.get("levels") or {}).items() if k != "full"}
        if not lv and (r.get("classes") or {}).get("kept"):
            lv = {"local": r["classes"]["kept"]}
        if not lv:
            continue
        name = str(r.get("model") or "unknown")
        by_model[name] = by_model.get(name, 0) + 1
        for k, v in lv.items():
            by_level[k] = by_level.get(k, 0) + int(v or 0)
    out["kept_reads_by_model"] = by_model
    out["kept_reads_by_level"] = by_level

    briefs = remote_llm.read(BRIEFINGS)
    if briefs:
        b = briefs[-1]
        out["briefing_real_bytes"] = b.get("real_bytes")
        out["briefing_reduced_bytes"] = b.get("reduced_bytes")
        out["briefing_previews_replaced"] = _pct(b.get("replaced", 0), b.get("previews", 0))
        ev = (b.get("sections") or {})
        out["calendar_bytes"] = [sum(ev.get(k, [0, 0])[0] for k in EVENT_SECTIONS),
                                 sum(ev.get(k, [0, 0])[1] for k in EVENT_SECTIONS)]
    samples = remote_llm.read(SAMPLES)
    out["samples"] = [{"day": s.get("day"), "verdict": s.get("verdict"),
                       "missing": s.get("missing"), "wrong": s.get("wrong")} for s in samples]
    out["shadow_until"] = cfg.get("shadow_until")
    out["setup"] = (fz or {}).get("candidate", "live prompt")
    out["window_from"] = (fz or {}).get("frozen_at", "")
    return out


def _sched_report() -> dict:
    try:
        p = subprocess.run([sys.executable, str(Path(__file__).with_name("sched_agent.py")),
                            "report", "--json"], capture_output=True, text=True, timeout=120)
        return json.loads(p.stdout) if p.returncode == 0 and p.stdout.strip() else {}
    except Exception:
        return {}


def _draft_report() -> dict:
    try:
        import draft_ab
        return draft_ab.report()
    except Exception:
        return {}


def _fmt(v, pct=False) -> str:
    if v is None:
        return "n/a"
    if pct:
        return f"{v * 100:.0f}%"
    if isinstance(v, float):
        return f"{v:.1f}"
    return str(v)


def _switch_text(cfg: dict) -> str:
    """The mail and scheduling switches with the date each window ends,
    for the report's header."""
    parts = []
    ghost = cfg.get("ghost") if isinstance(cfg.get("ghost"), dict) else {}
    for part in ("mail", "scheduling"):
        mode = remote_llm.mode(part, cfg)
        win = ghost.get(part) if isinstance(ghost.get(part), dict) else {}
        until = ""
        if mode in ("ghost", "shadow"):
            until = win.get("until") or cfg.get("shadow_until") or ""
        parts.append(f"{part} {mode}" + (f" to {until}" if until else ""))
    return ", ".join(parts)


def _reload_line(r: dict) -> str:
    """The report's line on the model's reloads (remote_llm.reload_stats):
    how many a day, the minutes lost to them, and the failures apart from
    them. '' with no numbers."""
    if not r or "reloads" not in r:
        return ""
    days = int(r.get("days") or RELOAD_DAYS)
    per_day = ", ".join(f"{d[5:]} {v['reloads']}" for d, v in sorted((r.get("by_day") or {}).items())
                        if v.get("reloads") or v.get("loading"))
    line = (f"Own model reloads: {r['reloads']} in {days} days ({r['reloads'] / days:.1f} a day"
            + (f"; {per_day}" if per_day else "") + f"), {round(r['lost_s'] / 60)} min lost to them, "
            f"{r['loading']} answers while loading. Failures apart from reloads: {r['down'] + r['error']}")
    if r.get("outages"):
        n = int(r["outages"])
        line += f" ({n} outage{'' if n == 1 else 's'}, {round(r['outage_s'] / 60)} min)"
    line += "."
    if r.get("grace_s"):
        line += (f" The status light lets a load run {round(r['grace_s'] / 60)} min "
                 f"(the loads of the last {remote_llm.GRACE_DAYS} days).")
    return line


def summary_text(m: dict, s: dict, day_n: int, cfg: dict | None = None) -> str:
    """The report's lines. A line whose measure is not running (the
    briefing reduction outside `shadow`, the drafting A/B once the remote
    writer is the default, the shadow scheduling counters while the ghost
    week reports the same turns) is left out."""
    cfg = cfg if cfg is not None else remote_llm.config()
    # The day count names a test; once no part is in ghost or shadow the
    # same numbers are the remote model's standing report.
    testing = any(remote_llm.mode(part, cfg) in ("ghost", "shadow") for part in ("mail", "scheduling"))
    title = f"Remote LLM shadow run, day {day_n}" if testing else "Remote LLM report"
    lines = [f"*{title}* ({_switch_text(cfg)}; numbers only)"]
    lines.append(
        f"Mail: {m['messages']} messages. {m['ok']} extracted, {m['errors']} errors"
        + (" (" + ", ".join(f"{k} {v}" for k, v in m["errors_by_kind"].items()) + ")"
           if m.get("errors_by_kind") else "") + ". "
        f"Warm p95 {_fmt(m.get('latency_p95_s'))} s. {m.get('cold_starts', 0)} cold starts.")
    reload_line = _reload_line(m.get("reloads") or {})
    if reload_line:
        lines.append(reload_line)
    kr = m.get("kept_by_reason") or {}
    kl = m.get("kept_by_level") or {}
    lines.append(
        f"Kept from frontier models: {m.get('kept', 0)} "
        f"(list {kr.get('list', 0)}, admissions {kr.get('admissions', 0)}"
        + (f", your rules {kr['your rules']}" if kr.get("your rules") else "") + "; "
        + ", ".join(f"{privacy_rules.plain(k).lower()} {kl.get(k, 0)}" for k in ("local", "facts", "summary"))
        + ").")
    reads = m.get("kept_reads_by_model") or {}
    lines.append(
        f"Confidential: {m['confidential']}. Tone flags: {m['tone_flags']}. "
        f"Chat reads of a kept or confidential thread: {m['chat_reads_flagged']} of {m['chat_reads']}"
        + (" (kept, by model: " + ", ".join(f"{k} {v}" for k, v in sorted(reads.items())) + ")"
           if reads else "") + ".")
    lines.append(
        f"Needs-reply recall {_fmt(m.get('needs_reply_recall'), True)} "
        f"(replied n={m.get('replied', 'n/a')}). Ledger recall {_fmt(m.get('ledger_recall'), True)}. "
        f"Deadline recall {_fmt(m.get('deadline_recall'), True)}. "
        f"Tag agreement {_fmt(m.get('state_agreement'), True)}.")
    # The briefing reduction runs only under `shadow` (shadow_briefing);
    # its numbers are stale under any other value.
    if m.get("briefing_real_bytes") and remote_llm.mode("mail", cfg) == "shadow":
        r, d = m["briefing_real_bytes"], m["briefing_reduced_bytes"]
        lines.append(f"Briefing: {r // 1000} KB to {d // 1000} KB. "
                     f"Previews replaced {_fmt(m.get('briefing_previews_replaced'), True)}.")
    if m.get("samples") and remote_llm.mode("mail", cfg) == "shadow":
        v = ", ".join(f"{x['day'][5:]} {x['verdict']}" for x in m["samples"][-4:])
        lines.append(f"Briefing samples: {v}.")
    d = _draft_report()
    w = d.get("remote_writer") or {}
    if w.get("drafts"):
        lines.append(f"Remote writer since {w['since'][:10]}: {w['drafts']} drafts, "
                     f"{w.get('fell_back_to_claude', 0)} fell back to Claude; {w.get('sent', 0)} sent, "
                     f"{w.get('unchanged', 0)} unchanged, mean edit {_fmt(w.get('edit_ratio_mean'))}, "
                     f"{w.get('cancelled', 0)} cancelled.")
    # The drafting A/B draws only under `drafting = ab`.
    if d.get("drafts") and cfg.get("drafting") == "ab":
        def arm(name, label):
            a = d.get(name) or {}
            return (f"{label} {a.get('sent', 0)} sent, {a.get('unchanged', 0)} unchanged, "
                    f"mean edit {_fmt(a.get('edit_ratio_mean'))}, {a.get('cancelled', 0)} cancelled")
        lo, hi = d.get("edit_ratio_diff_ci") or (None, None)
        lines.append(f"Drafting A/B ({d['drafts']} drafts, {d.get('fallbacks', 0)} fell back): "
                     f"{arm('claude', 'Claude')}; {arm('qwen', 'remote')}. "
                     f"Remote minus Claude edit: {_fmt(lo)} to {_fmt(hi)}.")
    # Under `shadow` or `enforce` the ghost week's scheduling line counts
    # the same turns over its window, so this one is left out.
    if s and remote_llm.mode("scheduling", cfg) not in ("shadow", "enforce"):
        lines.append(
            f"Scheduling: {s.get('turns', 0)} turns. Invented times {s.get('invented_times', 'n/a')}. "
            f"Errors {s.get('errors', 'n/a')}. "
            f"p95 {_fmt((s.get('shadow_latency_s') or {}).get('p95'))} s "
            f"(Claude {_fmt((s.get('claude_latency_s') or {}).get('p95'))} s).")
    return "\n".join(lines)


def _day_numbers(cfg: dict) -> tuple[int, int]:
    first = None
    for r in remote_llm.read("calls.jsonl")[:1]:
        first = _parse(r.get("ts"))
    start = (first or _now()).astimezone().date()
    try:
        until = date.fromisoformat(cfg.get("shadow_until") or "")
    except ValueError:
        until = start
    today = datetime.now().astimezone().date()
    return (today - start).days + 1, (until - start).days + 1


def _shadow_last_day(cfg: dict) -> bool:
    try:
        until = date.fromisoformat(cfg.get("shadow_until") or "")
    except ValueError:
        return False
    return datetime.now().astimezone().date() == until


def warn_numbers() -> dict:
    """The numbers breaches() reads, without the rest of measure(): the
    messages, their extraction errors (after a freeze, the test window's
    only) and the own model's reloads."""
    recs = list(load_index()["by_key"].values())
    fz = _frozen_setup()
    if fz and fz.get("frozen_at"):
        recs = [r for r in recs if str(r.get("received") or "") >= fz["frozen_at"]]
    out = {"messages": len(recs), "errors": sum(1 for r in recs if r.get("status") == "error")}
    try:
        out["reloads"] = remote_llm.reload_stats(days=RELOAD_DAYS)
    except Exception as e:
        out["reloads"] = {"error": type(e).__name__}
    return out


def breaches(m: dict, today: date | None = None) -> list[str]:
    """The report's numbers past a limit, each one plain line; [] for a
    routine day. Counts and minutes only."""
    out = []
    n, err = int(m.get("messages") or 0), int(m.get("errors") or 0)
    if n and err >= WARN_ERRORS_MIN and err / n >= WARN_ERROR_SHARE:
        out.append(f"Mail extraction failed on {err} of {n} messages ({err / n:.0%}). "
                   f"The limit is {WARN_ERROR_SHARE:.0%}.")
    r = m.get("reloads") if isinstance(m.get("reloads"), dict) else {}
    day = ((today or datetime.now().astimezone().date()) - timedelta(days=1)).isoformat()
    lost = round(int(((r.get("by_day") or {}).get(day) or {}).get("lost_s") or 0) / 60)
    if lost >= WARN_RELOAD_MIN_A_DAY:
        out.append(f"Own model reloads cost {lost} minutes on {day}. The limit is "
                   f"{WARN_RELOAD_MIN_A_DAY} minutes a day.")
    return out


def warn_if_breached(m: dict | None = None, cfg: dict | None = None) -> list[str]:
    """Post the numbers past a limit as one warning the status light keeps
    in any mode (`remote-warning`, not a diagnostic), while the own model
    reads mail or scheduling. The lines posted; [] for none."""
    cfg = cfg if cfg is not None else remote_llm.config()
    if not (remote_llm.reading("mail", cfg) or remote_llm.reading("scheduling", cfg)):
        return []
    lines = breaches(m if m is not None else warn_numbers())
    if lines:
        try:
            import chat_alerts
            chat_alerts.post_to_chat(chat_alerts.health_channel_key(),
                                     "Your own AI model's numbers passed a limit:\n"
                                     + "\n".join(f"- {x}" for x in lines), light="remote-warning")
        except Exception as e:
            print(f"mail_privacy: warning post failed: {e}", file=sys.stderr)
    return lines


def report(post: bool = False) -> dict:
    cfg = remote_llm.config()
    if post and not _shadow_last_day(cfg):
        # The posted report's one reader is the health room. With debug
        # mode off nothing posts there, so it is not built. The shadow
        # run's last day still writes its final report. Numbers past a
        # limit warn either way.
        import chat_notify
        if chat_notify.diagnostic_muted(chat_notify.health_channel_key(), "the remote model's report"):
            return {"skipped": "debug mode is off", "text": "", "warned": warn_if_breached(cfg=cfg)}
    m = measure()
    s = _sched_report()
    day_n, _days = _day_numbers(cfg)
    text = summary_text(m, s, day_n, cfg=cfg)
    try:
        import ghost_week
        ghost = ghost_week.daily(cfg=cfg) if post else {"lines": ghost_week.summary_lines(cfg=cfg)}
        if ghost["lines"]:
            text += "\n" + "\n".join(ghost["lines"])
    except Exception as e:
        text += f"\nGhost week: report failed ({str(e)[:120]})."
    try:
        import model_arms
        ab_lines = model_arms.summary_lines(cfg)
        if ab_lines:
            text += "\n" + "\n".join(ab_lines)
    except Exception as e:
        text += f"\nModel A/B: report failed ({str(e)[:120]})."
    try:
        # The Codex ghost arm (codex_harness.py): its lines while a window is
        # set, so the day's verdict per kind reaches the same report.
        import codex_harness
        if codex_harness.window():
            text += "\n" + codex_harness.report()
    except Exception as e:
        text += f"\nCodex ghost: report failed ({str(e)[:120]})."
    try:
        import model_tiers
        tier_lines = model_tiers.summary_lines()
        if tier_lines:
            text += "\n" + "\n".join(tier_lines)
    except Exception as e:
        text += f"\nTiers: report failed ({str(e)[:120]})."
    try:
        # The closure detectors against the owner's labels (closure_eval.py):
        # labels collected, gold, the rules', model's and ledger's F1, and
        # the local and the hosted model's F1 and agreement.
        import closure_eval
        closure_lines = closure_eval.summary_lines()
        if closure_lines:
            text += "\n" + "\n".join(closure_lines)
    except Exception as e:
        text += f"\nClosure labels: report failed ({str(e)[:120]})."
    if post:
        on = remote_llm.reading("mail", cfg) or remote_llm.reading("scheduling", cfg)
        last_day = _shadow_last_day(cfg)
        if on or last_day:
            # The report and the line after it are diagnostics: they post
            # only in debug mode (chat_notify, Debug mode).
            try:
                import chat_alerts
                chat_alerts.post_to_chat(chat_alerts.health_channel_key(), text,
                                             diagnostic=True, light="remote-report")
            except Exception as e:
                print(f"mail_privacy: post failed: {e}", file=sys.stderr)
        warn_if_breached(m, cfg)
        if last_day:
            path = final_report(m, s)
            try:
                import chat_alerts
                chat_alerts.post_to_chat(
                    chat_alerts.health_channel_key(),
                    "The shadow run ended today. The final report and the grading sheets "
                    f"are in {path.parent} (private).", diagnostic=True, light="remote-report")
            except Exception:
                pass
    return {"text": text, "metrics": m, "scheduling": s}


def grading_sheet(n: int = 40, seed: int = 7) -> Path:
    """Every confidential message plus a random set of normal ones, up to
    `n`, each with a blank grade line."""
    index = load_index()
    ok = [r for r in index["by_key"].values() if r.get("status") == "ok"]
    conf = [r for r in ok if r["result"].get("sensitivity") == "confidential"]
    normal = [r for r in ok if r["result"].get("sensitivity") != "confidential"]
    random.Random(seed).shuffle(normal)
    picked = conf[:n] + normal[:max(0, n - len(conf))]
    lines = ["# Mail sensitivity grading", "",
             "Mark each line: correct / should be confidential / should be normal.", ""]
    for i, r in enumerate(picked, 1):
        res = r["result"]
        cls = res["sensitivity"] + ("" if res["sensitivity"] == "normal" else f" ({res['confidential_kind']})")
        lines += [f"## {i}. {r.get('subject') or '(no subject)'}",
                  f"From {r.get('from')}, {str(r.get('received'))[:10]}. Shadow class: **{cls}**.",
                  f"Summary: {res.get('summary')}", "", "Grade: ", ""]
    gdir = remote_llm.store_dir() / "grading"
    gdir.mkdir(mode=0o700, exist_ok=True)
    path = gdir / "mail-sensitivity.md"
    _owner_trust.write_owner_file(path, "\n".join(lines).encode(), mode=0o600)
    return path


def final_report(m: dict | None = None, s: dict | None = None) -> Path:
    m = m if m is not None else measure()
    s = s if s is not None else _sched_report()
    sheet = grading_sheet()
    try:
        subprocess.run([sys.executable, str(Path(__file__).with_name("sched_agent.py")),
                        "grading-sheet", "--n", "20"], capture_output=True, timeout=300)
    except Exception:
        pass
    lines = ["# Remote LLM shadow run: final report", "",
             f"Generated {datetime.now().astimezone():%Y-%m-%d %H:%M}.", "",
             "## Mail", "", "```json", json.dumps(m, indent=1, default=str), "```", "",
             "## Scheduling", "", "```json", json.dumps(s, indent=1, default=str), "```", "",
             "## Drafting (A/B and remote writer)", "", "```json", json.dumps(_draft_report(), indent=1, default=str),
             "```", "",
             "## Pass levels (docs/remote-llm.md)", "",
             f"- Needs-reply recall >= 95%: {_fmt(m.get('needs_reply_recall'), True)}",
             f"- Deadline recall >= 95%: {_fmt(m.get('deadline_recall'), True)}",
             f"- Errors < 2%: {_fmt(_pct(m.get('errors', 0), m.get('messages', 0)), True)}",
             f"- Warm p95 < 30 s: {_fmt(m.get('latency_p95_s'))} s",
             f"- Scheduling invented times = 0: {s.get('invented_times', 'n/a')}",
             "", "## Grading sheets", "", f"- {sheet}",
             f"- {remote_llm.store_dir() / 'grading'} (scheduling)", ""]
    path = remote_llm.store_dir() / "final-report.md"
    _owner_trust.write_owner_file(path, "\n".join(lines).encode(), mode=0o600)
    return path


def status() -> dict:
    cfg = remote_llm.config()
    st = load_state() if _owner_trust.is_owner_process() else {}
    return {"mail": remote_llm.mode("mail", cfg), "scheduling": remote_llm.mode("scheduling", cfg),
            "shadow_until": cfg.get("shadow_until"), "last_tick": st.get("last_tick"),
            "seen": len(st.get("seen", {})), "pending_retries": len({*st.get("attempts", {}), *st.get("waits", {})}),
            "extractions": len(remote_llm.read(EXTRACTIONS)),
            "releases": len(remote_llm.read(RELEASES))}


def purge() -> dict:
    removed = remote_llm.purge()
    try:
        _write_reduced("{}")
    except Exception:
        pass
    return {"removed": removed}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("tick")
    p = sub.add_parser("backfill")
    p.add_argument("--days", type=int, default=7)
    sub.add_parser("shadow-briefing")
    sub.add_parser("claude-sample")
    p = sub.add_parser("report")
    p.add_argument("--post", action="store_true")
    p.add_argument("--json", action="store_true")
    sub.add_parser("final-report")
    sub.add_parser("status")
    p = sub.add_parser("redo-withheld")
    p.add_argument("--days", type=int, default=8)
    p = sub.add_parser("sync-briefs")
    p.add_argument("--cap", type=int, default=SEAL_INLINE_CAP)
    sub.add_parser("sync-kept-rows")
    p = sub.add_parser("brief")
    p.add_argument("--conversation-id", required=True)
    sub.add_parser("purge")
    a = ap.parse_args(argv)
    if not _owner_trust.is_owner_process():
        print("mail_privacy runs in the owner's processes only", file=sys.stderr)
        return 2
    t0 = time.monotonic()
    if a.cmd == "tick":
        # The clock stays where it is, so the first tick after the pause
        # lists the mail that came in it.
        import ea_config
        stop = ea_config.pause_exit("mail_privacy tick")
        if stop is not None:
            return stop
        res = tick()
    elif a.cmd == "backfill":
        res = backfill(a.days)
    elif a.cmd == "shadow-briefing":
        res = shadow_briefing()
    elif a.cmd == "claude-sample":
        res = claude_sample()
    elif a.cmd == "report":
        res = report(post=a.post)
        if not a.json:
            print(res["text"])
            return 0
    elif a.cmd == "final-report":
        res = {"path": str(final_report())}
    elif a.cmd == "status":
        res = status()
    elif a.cmd == "redo-withheld":
        res = redo_withheld(a.days)
    elif a.cmd == "sync-briefs":
        res = sync_briefs(cap=a.cap)
    elif a.cmd == "sync-kept-rows":
        res = sync_kept_rows()
    elif a.cmd == "brief":
        res = thread_brief(a.conversation_id) or {"error": "no records for that thread"}
    else:
        res = purge()
    if isinstance(res, dict):
        res.setdefault("elapsed_s", round(time.monotonic() - t0, 1))
    print(json.dumps(res, default=str))
    return 0


if __name__ == "__main__":
    # A tick: its Graph calls run in the background lane unless its caller
    # set one (retry_policy.graph_lane).
    import retry_policy
    retry_policy.set_graph_lane(retry_policy.BACKGROUND, only_if_unset=True)
    raise SystemExit(main())
