"""Closing obligation rows: one policy, one write path, one history.

Two goals pull against each other: no row may close by mistake, and every
row that is done should close. The policy splits the evidence in two.

  decisive   evidence tied to this row that means its work happened: the
             user said so or clicked; a draft or scheduled send that names
             the row went out; an invite created for a row whose declared
             deliverable is its event (closes_on event); the user's own
             reply to the person a reply row owes; the user's archive of a
             detector row's mail; on
             any row intake made from one mail, the user's message in its
             thread followed by his archive of it, or his reply with a
             file; a duplicate folded into a row that stays open. It closes.
  proposal   everything else that suggests the row is done: a calendar
             match, an acknowledgement, a reply in a thread that carries
             other work, a model's reading of the thread. It never changes
             the row's status. The row carries the proposal, the briefing
             and a chat card list it, and one click closes it, or keeps it
             open.

"Still open" on a card, or a reopen, is the user's judgment of the whole
row at that moment. No evidence from before it may close or propose the
row again, under any signal name: one send reaches the bot as a reply in
its thread, the scrubber as the user's Outlook reply and the mail tick as
a message in the thread. After it only the user's word, a duplicate or a
send that names the row closes the row; other evidence proposes.

A new message on a closed row's thread opens the row again (intake,
note_renew()). That is a new ask, not the user's judgment: the close
stood, and no signal is refused for it. Evidence from before the new
message is refused; evidence after it proposes, since a reply or an
archive ends an active thread's work less often than a first ask's. One
reply closes: his answer to the one person who wrote since the close
(replied_to_new_ask), a two-sided exchange. When more than one person has
written since, a reply (replied_several_asked) can leave one of them
without an answer, and it proposes until the user's own answers say
otherwise. A message that asks nothing new (a thank-you, an acknowledgement) opens
nothing (ledger.record_courtesy_only).

The hill climb (closure_policy.py) moves whole signals between the two
tiers by the user's record with them, one record per signal and kind of
row (policy_key: a detector row, intake's other mail rows, a row the EA
wrote): a `promoted` signal's proposals
close at once (do-and-tell: the bot archives the mail and posts one line
with a Reopen button), a `demoted` signal's closes become proposals. Only
an owner process's evidence is promoted, never a row the user kept open
or one that waits on someone else.

Between proposing and promoted is `quiet`: a signal right about nine
times in ten closes at once too, without a card, on rows where a wrong
close costs little (never high_stakes()). The close is listed with Not
done like a promoted one, and one reopen does not move the signal: the
owner accepts that rate for the cards it saves.

Every transition (close, reopen, renew, propose, confirm, reject)
appends a row to `ledger_events` with its signal, actor and evidence, so
`report()` counts, per signal, the closes later reopened (false closes),
the closes a new message renewed, the proposals confirmed and rejected,
and the closes the user had to state. Every other change to a row is an
event too (`add`, `update`: ledger.py's write paths, with the fields that
changed); a reader keeps to the kinds it knows (HISTORY_KINDS are the
transitions). An event is written in the same transaction as its row
change, and a failed event never fails the change.

A model lane's close on the user's word is a claim, never his word
itself (claim(), check_claims()): it waits, open, until the bot finds
the words in the user's own messages of the chat turn's conversation.

The policy lives here and nowhere else: a closer names its signal and
`settle()` decides what that signal may do to this row.
"""
from __future__ import annotations

import contextlib
import contextvars
import json
import os
import re
import sqlite3
import sys
import unicodedata
from datetime import datetime, timedelta, timezone

try:
    import ledger as _ledger
except ModuleNotFoundError:  # imported as preprocessor.<mod>
    from preprocessor import ledger as _ledger
try:
    import mail_completion
except ModuleNotFoundError:
    from preprocessor import mail_completion
try:
    import cases
except ModuleNotFoundError:
    from preprocessor import cases

DECISIVE = "decisive"
PROPOSAL = "proposal"
# The tiers a hill-climb move gives (closure_policy.py): a proposal that
# closed at once, and decisive evidence that proposed instead.
PROMOTED = "promoted"
DEMOTED = "demoted"
# A proposal that closed at once on a record short of a promotion, on a
# row where a wrong close costs little (high_stakes).
QUIET = "quiet"
# The tiers of a close made at once on the owner's record with a signal.
AT_ONCE = (PROMOTED, QUIET)

# The user acted on this row: a statement in chat, a click on a card or the
# dashboard, a standing rule they wrote that says such mail is no work.
USER_SIGNALS = frozenset({
    "user_stated", "user_confirmed", "user_dashboard", "user_handled",
    "user_sent_myself", "user_feedback", "user_rule", "user_declined",
})
# The EA's own action named this row and the user approved it: a sent draft
# (`--ledger-id`), a created event, a scheduled send that went out.
LINKED_SIGNALS = frozenset({"linked_send", "linked_event", "linked_scheduled_send"})
# An invite the Create button made for the row (the bot's binding of the
# item its turn was about, item_drafts.event_rows). It finishes only a row
# declared to close on its event; on any other row the meeting may be one
# step of the work, so it proposes.
LINKED_EVENT = "linked_event"
# The user's own message to the person a row owes a reply. Decisive only
# on a reply row (ledger.closes_on_reply); on any other row a reply in its
# thread can be about something else, so it proposes.
REPLY_SIGNALS = frozenset({
    "user_replied_outlook", "user_replied_gmail", "send_reply_row", "replied_to_new_ask",
    "replied_several_asked",
})
# The reply that answers the one person who wrote after a row's close
# (closure_scrubber.answers_new_ask). On a row a new message reopened it
# is the answer to the new ask, where any other reply only proposes.
NEW_ASK_REPLY = "replied_to_new_ask"
# The reply in a thread where more than one person has written since the
# close: it can leave one of them without an answer. A signal of its own,
# so a record of replies in two-sided threads never closes such a row.
SEVERAL_ASKED_REPLY = "replied_several_asked"
# The user moved the row's own mail out of the inbox. Decisive only on a
# detector row, the one row whose whole content is that mail.
ARCHIVE_SIGNALS = frozenset({"user_archived"})
# The user finished with a row's mail in a way that names its work: wrote
# in its thread and then moved the mail out of the inbox, or answered with
# a file. Decisive on any row intake made from that mail (tier()).
MAIL_DONE_SIGNALS = frozenset({"replied_and_archived", "replied_with_document"})
# Every signal that reads the user's own message in the row's thread. On a
# row a reply never finishes by itself, one of these the user refused is
# not asked again when he writes in the thread once more (vetoed()).
THREAD_REPLY_SIGNALS = REPLY_SIGNALS | frozenset({
    "reply_in_thread", "user_wrote_in_thread", "handled_in_thread"})
# Bookkeeping that loses no obligation: a duplicate folded into a row that
# stays open, a detector sibling answered by the same evidence, and an
# item that follows its parts (ledger.roll_up: every part done, every part
# declined, no part left). Never the owner's word, never learned from.
STRUCTURAL_SIGNALS = frozenset({"duplicate_of", "detector_sibling"}) | _ledger.ROLLUP_SIGNALS
# A rule the owner turned on in the install's settings, applied by code
# that runs as the owner: the admissions filter moved an applicant's mail
# to its folder, and such mail is no work. Only an owner process names it.
RULE_SIGNALS = frozenset({"admissions_filter"})
# A plugin's own row closed with no other signal named: the plugin's
# lifecycle, never the owner's word (ledger._close_signal).
PLUGIN_CLOSE = "plugin_closed"

# How long a rejected model proposal stays quiet for that row. A model has
# no evidence clock, so a rejection cannot be compared with the evidence.
LLM_VETO_DAYS = 14

# The close_vetoes key for "the user kept this whole row open at this
# time", set by reject() and note_reopen() beside the per-signal keys.
KEPT_OPEN = "*"
# The close_vetoes key for "a new message reopened this row at this time"
# (note_renew): evidence no newer than it answered the earlier ask, and
# newer evidence proposes (tier()). It refuses no signal for good.
NEW_ASK = "+"
# The actor of intake's reopen on a new message. Its `reopen` events from
# before note_renew existed read as renewals.
RENEW_ACTOR = "intake"

EVENTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS ledger_events (
    seq       INTEGER PRIMARY KEY AUTOINCREMENT,
    ts        TEXT NOT NULL,
    entry_id  TEXT NOT NULL,
    kind      TEXT NOT NULL,
    tier      TEXT,
    signal    TEXT,
    actor     TEXT,
    evidence  TEXT,
    note      TEXT
);
CREATE INDEX IF NOT EXISTS idx_ledger_events_entry ON ledger_events(entry_id);
CREATE INDEX IF NOT EXISTS idx_ledger_events_ts ON ledger_events(ts);
"""

# The transitions: what a reader of a row's history (the review's packet,
# the deeper briefing, the hill climb) knows. `placed` is project_store's.
HISTORY_KINDS = ("close", "reopen", "renew", "propose", "confirm", "reject", "fold", "hold",
                 "unhold", "placed")
# Every other change to a row (ledger.py's write paths): `add` a new row,
# `update` its fields, with what changed in the evidence (ledger.row_changes).
CHANGE_KINDS = ("add", "update")

# What the command that writes an event knows of it beyond its actor: the
# surface (home, card, chat) and the actor its caller named (`caller`) when
# the policy keeps its own in the actor column. ledger.py sets them for one
# command (tagged); record_event adds them to the event's evidence.
_TAGS: contextvars.ContextVar = contextvars.ContextVar("closure_event_tags", default=None)


@contextlib.contextmanager
def tagged(**tags):
    """The events written inside carry these tags (empty ones are left out)."""
    token = _TAGS.set({k: str(v)[:80] for k, v in tags.items() if v})
    try:
        yield
    finally:
        _TAGS.reset(token)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(ts) -> datetime | None:
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


# Evidence that finishes a row declared to close on it (ledger.CLOSES_ON):
# an acknowledgement of the submission in the row's own thread, the user's
# own answer to the invite the row asks about.
SUBMISSION_SIGNALS = frozenset({"inbound_ack:submission-ack"})
EVENT_SIGNALS = frozenset({"meeting_response_sent"})
# Evidence that reaches a row through its mail: the owner's own message in
# its thread, his archive of its mail, a service's acknowledgement on the
# thread, his answer to an invite there. A row whose thread or source mail
# a model lane set (ledger._thread_set_by_lane) does not own that mail, so
# such evidence proposes on it and never closes (thread_is_lanes).
THREAD_EVIDENCE = (THREAD_REPLY_SIGNALS | ARCHIVE_SIGNALS | MAIL_DONE_SIGNALS
                   | SUBMISSION_SIGNALS | EVENT_SIGNALS)
# The row's date passed and ended it (ledger.lapses, ledger.close_lapsed):
# decisive on a row the EA declared to lapse, or on a row intake made from
# mail that asked nothing, when the user never wrote in its thread; a
# thread he wrote in may hold work the records missed, so it proposes.
LAPSE_SIGNALS = frozenset({"lapsed"})


def on_macs_mail(signal: str) -> bool:
    """An acknowledgement received on a Mac's own mail. It asks the user on
    every row and closes none: tier() never calls it decisive and
    hill_move() never promotes it. Mail shows no check of who sent a message,
    so nothing there proves that a service wrote it."""
    return str(signal or "").startswith("inbound_ack") and mail_is_the_macs()


def mail_is_the_macs() -> bool:
    """Whether the mail is the one Mail shows on this Mac: a thread there is
    named by the messages themselves. A choice that cannot be read counts as
    the Mac's."""
    try:
        import accounts
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import accounts
    try:
        return accounts.configured("mail") == "macos"
    except accounts.AccountsUnreadable:
        return True


def is_plugin_row(entry: dict) -> bool:
    """A plugin's row: the one predicate's other side (ledger.is_core_row)."""
    return not _ledger.is_core_row(entry)


def tier(signal: str, entry: dict, *, plain: bool = False) -> str:
    """What `signal` may do to `entry`: DECISIVE closes, PROPOSAL proposes.
    `plain`: as if no new message had reopened the row."""
    if on_macs_mail(signal):
        return PROPOSAL
    if is_plugin_row(entry):
        # A plugin owns its rows' lifecycle (docs/plugin-architecture.md);
        # its close is recorded, not second-guessed.
        return DECISIVE
    if cases.is_case_row(entry):
        # A work case (a letter, a review, a form, a report) closes on its
        # delivery, the owner's word or click, a decline, or as a repeat;
        # settle() refuses every other signal before it gets here
        # (cases.signal_allowed).
        return DECISIVE if cases.signal_allowed(signal, entry) else PROPOSAL
    if _ledger.is_item(entry):
        # An item takes no evidence: the owner's word on the whole of it,
        # and its parts' roll-up, close it (settle's item branch).
        return DECISIVE if signal in USER_SIGNALS or signal in _ledger.ROLLUP_SIGNALS else PROPOSAL
    if signal in USER_SIGNALS or signal in STRUCTURAL_SIGNALS or signal in RULE_SIGNALS:
        return DECISIVE
    if _ledger.is_waiting(entry):
        # Someone else owes this row's deliverable: nothing the user sends
        # finishes it, linked or not.
        return PROPOSAL
    if signal == LINKED_EVENT:
        return DECISIVE if _ledger.closes_on(entry) == "event" else PROPOSAL
    if signal in LINKED_SIGNALS:
        return PROPOSAL if mail_completion.non_email_work(entry) else DECISIVE
    if signal == NEW_ASK_REPLY and not kept_open_at(entry):
        return DECISIVE if _ledger.closes_on_reply(entry) else PROPOSAL
    if kept_open_at(entry) or (renewed_at(entry) and not plain):
        # The user judged this row open after evidence of this kind looked
        # like an answer, or a new message reopened it (an active thread,
        # where a reply or an archive ends the work less often): their word
        # or a send that names the row decides, other evidence proposes,
        # and the hill climb may promote a signal the user confirms here.
        return PROPOSAL
    if signal in MAIL_DONE_SIGNALS:
        return DECISIVE if _mail_done_closes(entry) else PROPOSAL
    if signal in REPLY_SIGNALS:
        return DECISIVE if _ledger.closes_on_reply(entry) else PROPOSAL
    if signal in ARCHIVE_SIGNALS:
        return DECISIVE if (_ledger.is_detector_row(entry.get("id") or "")
                            and not mail_completion.non_email_work(entry)) else PROPOSAL
    how = _ledger.closes_on(entry)
    if signal in LAPSE_SIGNALS:
        if not _ledger.lapses(entry):
            return PROPOSAL
        brief = entry.get("thread_brief")
        wrote = isinstance(brief, dict) and bool(brief.get("last_from_user"))
        intake = str(entry.get("id") or "").startswith("deadline-")
        return PROPOSAL if intake and wrote else DECISIVE
    if how == "submission" and signal in SUBMISSION_SIGNALS:
        return DECISIVE
    if how == "event" and signal in EVENT_SIGNALS:
        return DECISIVE
    return PROPOSAL


def high_stakes(entry: dict, today: str = "") -> bool:
    """A wrong close of this row would cost the owner more than a card
    does, so a quiet signal still asks: a date he owes that has not
    passed, money or a dispute, work delivered somewhere else than by
    mail (a submission, a form, a document), a row declared to close on a
    submission, or mail from a sender he marked as a priority."""
    if str(entry.get("type") or "") in _ledger.HIGH_STAKES_TYPES:
        return True
    if str(entry.get("id") or "").startswith("priority-"):
        return True
    if _ledger.closes_on(entry) == "submission" or mail_completion.non_email_work(entry):
        return True
    due = _ledger.row_date(entry)
    return bool(due) and due >= (today or _user_today())


def _user_today() -> str:
    """Today's date on the owner's clock (UTC when the zone is unknown)."""
    try:
        import user_tz
        return datetime.now(timezone.utc).astimezone(user_tz.zone()).date().isoformat()
    except Exception:
        return _now()[:10]


def _mail_done_closes(entry: dict) -> bool:
    """A reply followed by an archive, or a reply with a file, finishes
    this row: intake made it from that mail, and its work is not a
    submission or a form somewhere else, which no email delivers."""
    if _ledger.row_origin(entry.get("id") or "") == _ledger.ORIGIN_WORK:
        return False
    return mail_completion.response_mode(entry) not in ("submission", "form")


RENEWED_SUFFIX = "+renewed"
# Signals that are about a reopened row by nature: the new mail asks the
# owner nothing (the nightly judge on gists, the local model on the full
# text), or the thread has been quiet a week.
RENEWAL_SIGNALS = frozenset({"llm:reconcile-no-ask", "llm:whose-move", "quiet_week"})


def policy_key(signal: str, entry_id: str, *, renewed: bool = False) -> str:
    """The hill climb's name for `signal` on this row (closure_policy.py):
    the signal on a detector row, `<signal>+task` on intake's other mail
    rows and `<signal>+work` on a row the EA or the owner wrote. The
    owner's record with a signal on one kind of row says little about the
    others: a reply in a thread answers the mail that asked for it far
    more often than it finishes work linked to that thread. A row a new
    message reopened (`renewed`) is one more kind, `<key>+renewed`: its
    thread is active, and the same evidence ends its work less often."""
    origin = _ledger.row_origin(entry_id)
    key = signal if origin == _ledger.ORIGIN_DETECTOR else f"{signal}+{origin}"
    return key + RENEWED_SUFFIX if renewed else key


def is_renewed(entry: dict) -> bool:
    """A new message reopened this row and the user has not judged it
    since: the rows of the `+renewed` policy keys."""
    return bool(renewed_at(entry)) and not kept_open_at(entry)


def move_says(entry: dict) -> str:
    """The local model's reading of whose move it is on this row's thread
    (whose_move.read, the row's `move`): "asks", "no_ask" or "unsure", or
    "" when the row has none or a message came after the one it read."""
    move = entry.get("move")
    if not isinstance(move, dict):
        return ""
    brief = entry.get("thread_brief")
    latest = str(brief.get("latest") or "") if isinstance(brief, dict) else ""
    if latest and str(move.get("asof") or "") < latest:
        return ""
    return str(move.get("verdict") or "")


def hill_key(signal: str, entry: dict) -> str:
    """The policy key of `signal` on this row as it is now."""
    return policy_key(signal, entry.get("id") or "", renewed=is_renewed(entry))


def ensure_schema(conn: sqlite3.Connection) -> None:
    """The events table, created when it is missing, inside the caller's
    transaction: an event lands in the same one as its row change."""
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'ledger_events'"
                    ).fetchone() is None:
        # One statement at a time: executescript commits first, and a dry
        # run (ledger.py normalize) must still be able to roll back.
        for stmt in EVENTS_SCHEMA.split(";"):
            if stmt.strip():
                conn.execute(stmt)


def _tagged(evidence, actor: str):
    """`evidence` with the command's tags added (never over a key it has,
    and `caller` only where it differs from the actor column); a copy."""
    tags = _TAGS.get()
    if not tags or not (evidence is None or evidence == "" or isinstance(evidence, dict)):
        return evidence
    out = dict(evidence or {})
    for k, v in tags.items():
        if k == "caller" and v == actor:
            continue
        out.setdefault(k, v)
    return out or evidence


def record_event(conn: sqlite3.Connection, entry_id: str, kind: str, *,
                 tier: str = "", signal: str = "", actor: str = "",
                 evidence=None, note: str = "", ts: str = "") -> bool:
    """Append one event in the caller's transaction. Never raises: a failed
    event is noted on stderr and the row change stands (False)."""
    try:
        ensure_schema(conn)
        evidence = _tagged(evidence, actor)
        conn.execute(
            "INSERT INTO ledger_events (ts, entry_id, kind, tier, signal, actor, evidence, note) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (ts or _now(), entry_id, kind, tier, signal, actor,
             json.dumps(evidence, sort_keys=True, default=str) if evidence not in (None, "") else "",
             (note or "")[:2000]))
        return True
    except Exception as e:
        print(f"NOTE: the {kind} event of {entry_id} was not recorded: {type(e).__name__}: "
              f"{str(e)[:160]}", file=sys.stderr)
        return False


def _meta(row) -> dict:
    try:
        meta = json.loads(row["metadata"] or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        meta = {}
    return meta if isinstance(meta, dict) else {}


def _write_meta(conn, entry_id: str, meta: dict, row) -> None:
    """The close policy's own state (a proposal, a claim, a reject's
    vetoes): `meta` was worked out from `row`'s metadata, and only the keys
    it set, changed or removed are written, onto the metadata as read under
    the write lock (ledger.write_policy_meta), so a key another writer set
    since that read stays. No event (each caller records its own) and no
    updated_at, as before."""
    base = _meta(row)
    put = {k: v for k, v in meta.items() if k not in base or base[k] != v}
    gone = [k for k in base if k not in meta]

    def change(current: dict) -> dict:
        current.update(put)
        for k in gone:
            current.pop(k, None)
        return current
    _ledger.write_policy_meta(conn, entry_id, change)


def _record():
    """decision_record.py: the owner's own record of closes, keeps and
    reopens, which an owner process asks beside the row."""
    try:
        import decision_record
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import decision_record
    return decision_record


def _note(kind: str, row_id: str, **fields) -> None:
    """One line in the owner's record (an owner process only). Never raises."""
    try:
        _record().note(kind, row_id, **fields)
    except Exception as e:
        print(f"NOTE: the owner's record of the {kind} of {row_id} was not written: "
              f"{type(e).__name__}: {str(e)[:160]}", file=sys.stderr)


def vetoes_of(entry: dict) -> dict:
    """The row's refusals ({signal: when}). The row's own `close_vetoes`
    is a field the assistant account can write, so an owner process adds
    the refusals its own record holds for the row (decision_record.vetoes):
    one taken off the row still stands. Any other process reads the row
    alone."""
    own = entry.get("close_vetoes")
    vetoes = dict(own) if isinstance(own, dict) else {}
    rid = entry.get("id")
    if rid:
        try:
            held = _record().vetoes(str(rid))
        except Exception:
            held = {}
        for name, at in held.items():
            if at > str(vetoes.get(name) or ""):
                vetoes[name] = at
    return vetoes


def kept_open_at(entry: dict) -> str:
    """When the user last kept this row open ("Still open", a reopen), or ""."""
    return str(vetoes_of(entry).get(KEPT_OPEN) or "")


def renewed_at(entry: dict) -> str:
    """The clock of the last new message that reopened this row, or ""."""
    vetoes = entry.get("close_vetoes")
    return str(vetoes.get(NEW_ASK) or "") if isinstance(vetoes, dict) else ""


def vetoed(entry: dict, signal: str, evidence_ts: str = "", now: datetime | None = None) -> bool:
    """True when the user has refused this evidence for this row: "Still
    open" on a proposal or a reopen after a close, with the evidence no
    newer than that refusal. The refusal covers the signal it named and,
    through KEPT_OPEN, every other signal whose evidence is as old. Newer
    evidence (a later reply, a later archive) is new information and is
    heard. A model signal has no evidence clock; a refusal silences it for
    LLM_VETO_DAYS. A new ask (NEW_ASK) refuses evidence with a clock no
    newer than the new message; evidence with no clock is heard. On a row
    a reply does not finish by itself (ledger.closes_on_reply), a refused
    reply signal refuses every later one: only his word, a send that names
    the row or evidence of another kind is heard."""
    vetoes = vetoes_of(entry)
    if not vetoes:
        return False
    family = signal.split(":", 1)[0]
    # the module's one clock, the one that stamped the refusal
    now = now or _parse(_now())
    ev = _parse(evidence_ts)
    at = vetoes.get(signal) or (vetoes.get(family) if family == "llm" else None)
    if at and _refuses(at, family, ev, now, same_signal=True):
        return True
    renewed = _parse(vetoes.get(NEW_ASK))
    if renewed is not None and ev is not None and ev <= renewed:
        return True
    kept = vetoes.get(KEPT_OPEN)
    if kept and signal in THREAD_REPLY_SIGNALS and not _ledger.closes_on_reply(entry) \
            and any(s in vetoes for s in THREAD_REPLY_SIGNALS):
        # A reply in the thread was a guess about this row, and the user
        # said the guess was wrong. The next message he writes there is the
        # same guess again, so it is not put to him twice.
        return True
    return bool(kept) and _refuses(kept, family, ev, now, same_signal=False)


def _refuses(at, family: str, ev: datetime | None, now: datetime, *, same_signal: bool) -> bool:
    at_dt = _parse(at)
    if at_dt is None:
        return True
    if family == "llm":
        return now - at_dt < timedelta(days=LLM_VETO_DAYS)
    if ev is None:
        # No evidence clock to compare: the refused signal stays refused,
        # and another signal is heard (it proposes, see tier()).
        return same_signal
    return ev <= at_dt


def _veto(meta: dict, signal: str, at: str) -> None:
    vetoes = meta.get("close_vetoes") if isinstance(meta.get("close_vetoes"), dict) else {}
    vetoes[signal] = at
    if signal.startswith("llm:"):
        vetoes["llm"] = at
    meta["close_vetoes"] = vetoes


# A close under one of these says the owner himself acted: his word or
# click, his own send, reply or archive. Only an owner process makes one.
OWNER_ACT_SIGNALS = (USER_SIGNALS | LINKED_SIGNALS | REPLY_SIGNALS | ARCHIVE_SIGNALS
                     | MAIL_DONE_SIGNALS)

# Signals whose evidence answers the row's whole thread up to that moment,
# so the detector rows of earlier mail on it close too: the user's word, a
# reply in the thread itself. A decline, a duplicate, an archive of one
# mail, a linked send from another thread or a scheduled send answer only
# their row.
SWEEP_SIGNALS = (USER_SIGNALS - {"user_declined"}) | REPLY_SIGNALS | {"user_confirmed"}


def _close_row(conn, row, *, signal: str, actor: str, note: str, evidence,
               evidence_ts: str, tier_: str, sweep: bool | None = None,
               why: str = "", lead: dict | None = None, key: str = "") -> list[str]:
    """Write the close and its event (ledger.write_close, the ledger's door
    for a close; `lead` an event that goes just before it); sweep the
    detector siblings the same evidence answers. Returns the ids closed
    (the row first), or [] when another process closed the row since it was
    read: nothing is written then (already_closed says how it was). A
    promoted close keeps `why`, the line the bot's note gives the user;
    `key` is the policy key the close was made under, for a reopen."""
    now = _now()

    def closing(meta: dict) -> dict:
        meta["closed_by"] = {"signal": signal, "actor": actor, "tier": tier_, "at": now}
        if tier_ in AT_ONCE:
            meta["closed_by"]["why"] = (why or note or "")[:300]
        if key:
            meta["closed_by"]["key"] = key
        meta.pop("close_proposal", None)
        meta.pop(CLAIM_KEY, None)
        meta.pop(REJECT_CLAIM_KEY, None)
        return meta
    done = _ledger.write_close(conn, row["id"], meta=closing, note=note, at=now, signal=signal,
                               tier=tier_, actor=actor, evidence=evidence, lead=lead)
    if not done["changed"]:
        return []
    closed = [row["id"]]
    propose_merged_rows(conn, row["id"], actor=actor)
    if sweep if sweep is not None else signal in SWEEP_SIGNALS:
        closed += _sweep_siblings(conn, row, note=note, actor=actor,
                                  evidence_ts=evidence_ts or now, now=now,
                                  quiet=tier_ == QUIET)
    return closed


# A row merged into another (project_store's item_merges) is a view behind
# its primary while the primary is open. When the primary closes, each open
# row merged into it is proposed for a close with it: a card the owner
# decides like any other, and "Not done" vetoes this signal for that row.
MERGED_WITH_PRIMARY = "closed_with_primary"


def propose_merged_rows(conn, primary_id: str, *, actor: str) -> list[str]:
    """Propose a close for every open row merged into `primary_id`, which
    has just closed. The row stays open until the owner agrees. Returns the
    ids proposed; never raises (the primary's close stands whatever this
    finds)."""
    try:
        ids = [r[0] for r in conn.execute(
            "SELECT m.merged_id FROM item_merges m JOIN ledger l ON l.id = m.merged_id "
            "WHERE m.primary_id = ? AND l.status IN ('open', 'snoozed', 'follow_up')",
            (primary_id,)).fetchall()]
    except sqlite3.Error:
        return []
    out = []
    for mid in ids:
        try:
            res = propose(conn, mid, signal=MERGED_WITH_PRIMARY, actor=actor,
                          note=f"closed with {primary_id}, the row it joined",
                          evidence={"with": primary_id})
        except Exception:
            continue
        if res.get("action") == "proposed":
            out.append(mid)
    return out


def withdraw_merged_proposal(conn, ledger_id: str) -> bool:
    """An unmerge ends the proposal the primary's close made for the row:
    the row has no primary to close with. A proposal that carries other
    signals keeps them. True when one was dropped."""
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM ledger WHERE id = ?", (ledger_id,)).fetchone()
    if row is None:
        return False
    meta = _meta(row)
    prop = meta.get("close_proposal")
    if not isinstance(prop, dict) or MERGED_WITH_PRIMARY not in (prop.get("signals") or []):
        return False
    rest = [x for x in prop.get("signals") or [] if x != MERGED_WITH_PRIMARY]
    if rest:
        prop["signals"] = rest
        if prop.get("signal") == MERGED_WITH_PRIMARY:
            prop["signal"] = rest[-1]
    else:
        meta.pop("close_proposal")
    _write_meta(conn, row["id"], meta, row)
    return True


def _sweep_siblings(conn, row, *, note: str, actor: str, evidence_ts: str,
                    now: str, quiet: bool = False) -> list[str]:
    """Close the open detector rows on the same conversation, within the
    closer's own source, whose mail came no later than the evidence: a reply
    or a statement answers the asks that came before it, and a mail that
    arrived after it is a new ask. A quiet close (`quiet`) leaves a
    high-stakes sibling open: that row gets its own card. A sibling is on
    the thread by the thread's own mail only when no model lane put it, or
    the closing row, there (ledger._thread_set_by_lane): one a lane put
    there gets a proposal and stays open."""
    conv = (row["conversation_id"] or "").strip()
    if not conv:
        return []
    moved = _lane_threaded(conn, row["id"])
    keys = row.keys()
    source = row["source"] if "source" in keys else None
    if _ledger.is_core_row(row if "source" in keys else None):
        source = None
    pred, args = ("AND source = ?", (source,)) if source else ("AND " + _ledger.CORE_ROW_SQL, ())
    sibs = conn.execute(
        f"SELECT * FROM ledger WHERE conversation_id = ? AND id != ? "
        f"AND status IN ('open', 'snoozed', 'follow_up') {pred}",
        (conv, row["id"], *args)).fetchall()
    cutoff = _parse(evidence_ts)
    out = []
    for sib in sibs:
        if not source and not _ledger.is_detector_row(sib["id"]):
            continue
        if cases.is_case_row(_ledger._row_to_dict(sib)):
            continue  # a reply or a word about the thread never delivers a case's work
        if quiet and high_stakes(_ledger._row_to_dict(sib)):
            continue
        born = _parse(sib["date_identified"] or sib["created_at"])
        if cutoff is not None and born is not None and born > cutoff + timedelta(minutes=2):
            continue
        if moved or _lane_threaded(conn, sib["id"]):
            try:
                propose(conn, sib["id"], signal=SIBLING_SIGNAL, actor=actor,
                        note=f"closed with {row['id']}, a row on the same thread",
                        evidence={"with": row["id"]}, evidence_ts=evidence_ts)
            except Exception:
                pass
            continue
        def closing(meta: dict) -> dict:
            meta["closed_by"] = {"signal": "detector_sibling", "actor": actor,
                                 "tier": DECISIVE, "at": now, "with": row["id"]}
            meta.pop("close_proposal", None)
            return meta
        sib_note = f"co-closed with {row['id']}: {note}"
        # email_archived stays as it is: the close's archive step
        # (ledger._archive_after_close) moves the sibling's own mail and
        # sets it then.
        done = _ledger.write_close(conn, sib["id"], meta=closing, note=sib_note, at=now,
                                   signal="detector_sibling", tier=DECISIVE, actor=actor,
                                   evidence={"with": row["id"]})
        if done["changed"]:
            out.append(sib["id"])
    return out


# The proposal a swept sibling gets in place of its close when a model
# lane put it, or the closing row, on the thread they share.
SIBLING_SIGNAL = "detector_sibling"


def _lane_threaded(conn, entry_id: str) -> bool:
    """ledger._thread_set_by_lane; a history that cannot be read counts as
    a lane's move."""
    try:
        return bool(_ledger._thread_set_by_lane(conn, entry_id))
    except Exception:
        return True


def already_closed(conn, entry_id: str) -> dict:
    """settle's answer for a row that is not open (closed before it read
    the row, or by another process between its read and its write): the
    status, and the signal that closed it."""
    cur = conn.cursor()
    cur.row_factory = sqlite3.Row
    row = cur.execute("SELECT * FROM ledger WHERE id = ?", (entry_id,)).fetchone()
    if row is None:
        return {"action": "skipped", "why": "no such row"}
    by = _meta(row).get("closed_by")
    return {"action": "skipped", "why": f"already {row['status']}",
            "closed_by": str(by.get("signal") or "") if isinstance(by, dict) else ""}


def thread_is_lanes(conn, entry: dict, signal: str) -> bool:
    """True when `signal` reaches the row through its mail (THREAD_EVIDENCE)
    and a write that was not the owner's gave the row that mail (its
    thread on either provider, or its source message): a lane could move
    any row onto mail the owner is about to answer or archive, so that
    evidence is a proposal on it, never a close. A history that cannot be
    read counts as a lane's move."""
    if signal not in THREAD_EVIDENCE or is_plugin_row(entry):
        return False
    return _lane_threaded(conn, entry.get("id") or "")


def settle(conn: sqlite3.Connection, entry_id: str, *, signal: str, actor: str,
           note: str, evidence=None, evidence_ts: str = "",
           sweep: bool | None = None, why: str = "") -> dict:
    """Apply the policy to one piece of evidence that `entry_id` is done.

    `note` is the closing note; `why` is the proposal's line for the user
    (default: the note). Returns {"action": "closed", "ids": [...]} on
    decisive evidence, {"action": "proposed"} otherwise, or {"action":
    "vetoed" | "skipped", "why": ...}. The caller commits."""
    ensure_schema(conn)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM ledger WHERE id = ?", (entry_id,)).fetchone()
    if row is None:
        return {"action": "skipped", "why": "no such row"}
    if row["status"] not in _ledger.OPEN_STATUSES:
        return already_closed(conn, entry_id)
    entry = _ledger._row_to_dict(row)
    if not cases.signal_allowed(signal, entry, note=note):
        return {"action": "skipped", "why": cases.refusal(entry)}
    if _ledger.is_item(entry) and not cases.is_case_row(entry):
        return _settle_item(conn, row, signal=signal, actor=actor, note=note, evidence=evidence,
                            evidence_ts=evidence_ts, why=why)
    if signal in _ledger.ROLLUP_SIGNALS:
        return {"action": "skipped", "why": "only an item closes when its parts do"}
    if (signal not in USER_SIGNALS and not is_plugin_row(entry)
            and vetoed(entry, signal, evidence_ts)):
        return {"action": "vetoed", "why": f"the user kept this row open against {signal}"}
    t = tier(signal, entry)
    move = hill_move(signal, entry, actor, t)
    if (t == DECISIVE or move in AT_ONCE) and thread_is_lanes(conn, entry, signal):
        return propose(conn, entry_id, signal=signal, actor=actor, note=why or note,
                       evidence=evidence, evidence_ts=evidence_ts, _row=row)
    if move == DEMOTED:
        return propose(conn, entry_id, signal=signal, actor=actor, note=why or note,
                       evidence=evidence, evidence_ts=evidence_ts, _row=row, _tier=DEMOTED)
    if t == DECISIVE or move in AT_ONCE:
        t = move or t
        ids = _close_row(conn, row, signal=signal, actor=actor, note=note, evidence=evidence,
                         evidence_ts=evidence_ts, tier_=t, sweep=sweep, why=why,
                         key=hill_key(signal, entry)
                         if move in AT_ONCE or is_renewed(entry) else "")
        if not ids:
            return already_closed(conn, entry_id)
        out = {"action": "closed", "tier": t, "signal": signal, "ids": ids}
        if signal == "duplicate_of" and isinstance(evidence, dict) and evidence.get("duplicate_of"):
            out["folded"] = fold_duplicate(conn, row, str(evidence["duplicate_of"]), actor=actor,
                                           quote=str(evidence.get("quote") or ""))
        return out
    return propose(conn, entry_id, signal=signal, actor=actor, note=why or note,
                   evidence=evidence, evidence_ts=evidence_ts, _row=row)


def _open_parts(conn, item_id: str) -> list:
    return [r for r in _ledger._part_rows(conn, item_id) if r["status"] in _ledger.OPEN_STATUSES]


def _settle_item(conn, row, *, signal: str, actor: str, note: str, evidence, evidence_ts: str,
                 why: str) -> dict:
    """settle for an item (type `item`) that is no work case's: it takes
    no evidence. Its parts' roll-up closes it (ledger.ROLLUP_SIGNALS, once
    no part is open). The owner's word on the whole item (a user signal)
    closes every open part first, each through settle with the same signal
    and evidence that names the item (`with_item`), then the item; roll-up
    stands aside for it meanwhile. Anything else is refused."""
    item_id = row["id"]
    if signal in _ledger.ROLLUP_SIGNALS:
        if _open_parts(conn, item_id):
            return {"action": "skipped", "why": "a part is still open"}
        ids = _close_row(conn, row, signal=signal, actor=actor, note=note, evidence=evidence,
                         evidence_ts=evidence_ts, tier_=DECISIVE, sweep=False)
        if not ids:
            return already_closed(conn, item_id)
        return {"action": "closed", "tier": DECISIVE, "signal": signal, "ids": ids}
    if signal not in USER_SIGNALS:
        return {"action": "skipped", "why": _ledger.ITEM_REFUSAL}
    closed: list[str] = []
    with _ledger.holding_roll_up(item_id):
        for part in _open_parts(conn, item_id):
            ev = dict(evidence) if isinstance(evidence, dict) else (
                {"evidence": evidence} if evidence not in (None, "") else {})
            ev["with_item"] = item_id
            res = settle(conn, part["id"], signal=signal, actor=actor, note=note, evidence=ev,
                         evidence_ts=evidence_ts, why=why)
            if res.get("action") == "closed":
                closed += [i for i in res.get("ids") or [] if i not in closed]
        left = [r["id"] for r in _open_parts(conn, item_id)]
        if left:
            return {"action": "skipped", "why": f"a part stayed open: {', '.join(left[:5])}",
                    "ids": closed}
        conn.row_factory = sqlite3.Row
        fresh = conn.execute("SELECT * FROM ledger WHERE id = ?", (item_id,)).fetchone()
        ids = _close_row(conn, fresh, signal=signal, actor=actor, note=note, evidence=evidence,
                         evidence_ts=evidence_ts, tier_=DECISIVE, sweep=False)
    if not ids:
        return already_closed(conn, item_id)
    return {"action": "closed", "tier": DECISIVE, "signal": signal, "ids": ids + closed,
            "parts": closed}


# A model's proposal that a row repeats another (ledger_reconcile, or a
# model lane's `close --duplicate-of` that cannot close at once, signal
# `llm:<lane>-duplicate`); its evidence names the other row (`of`), and
# older ones say it in the why.
# cases.REPEAT_SIGNAL: a later request on a case code could not place.
DUPLICATE_PROPOSALS = frozenset({"llm:reconcile-duplicate", "case_repeat"})
_DUPLICATE_WHY = re.compile(r"^duplicate of (\S+?):")
_DUE_LABEL = re.compile(r"^Due \d{4}-\d{2}-\d{2}:")


def is_duplicate_proposal(signal: str) -> bool:
    s = str(signal or "")
    return s in DUPLICATE_PROPOSALS or (s.startswith("llm:") and s.endswith("-duplicate"))


def fold_duplicate(conn: sqlite3.Connection, dup_row, primary_id: str, *, actor: str,
                   quote: str = "") -> dict:
    """A row closed as a repeat of `primary_id` hands that row what only it
    knew, so the item's facts outlive the close:
      - its date, when its mail is newer than the primary's (the newer mail
        moved the date: the end of a window, a corrected due day);
      - the user's word that the item is done, when the close carried it
        (`close --duplicate-of <id> --user-said "..."`): the primary
        closes on that word too.
    A confirm of a model's duplicate proposal says only that the two rows
    are one item: it carries the date, never a close. Returns what changed
    on the primary; the caller commits."""
    prim = conn.execute("SELECT * FROM ledger WHERE id = ?", (primary_id,)).fetchone()
    if prim is None or prim["status"] not in _ledger.OPEN_STATUSES:
        return {}
    out: dict = {}
    new_due = str(dup_row["deadline"] or "")[:10]
    old_due = str(prim["deadline"] or "")[:10]

    def born(r) -> str:
        return str(r["date_identified"] or r["created_at"] or "")
    if new_due and new_due != old_due and (not old_due or born(dup_row) > born(prim)):
        line = f"{_now()[:10]}: its date is {new_due}, from a newer message about the same item"

        def relabel(desc):
            desc = str(desc or "")
            return f"Due {new_due}:" + desc[len("Due 0000-00-00:"):] if _DUE_LABEL.match(desc) else desc
        # One write through the ledger's door, with the `fold` event as its
        # one event (ledger.patch).
        _ledger.patch(primary_id, {"deadline": new_due, "description": relabel,
                                   "last_action": lambda old: f"{line}. {old or ''}".strip()[:2000]},
                      actor=actor, kind="fold", signal="duplicate_of", note=line, verb="fold",
                      evidence={"from": dup_row["id"], "deadline": [old_due, new_due]}, conn=conn)
        out["deadline"] = new_due
    if quote:
        res = settle(conn, primary_id, signal="user_stated", actor=actor,
                     note=f"done, per the user (closed with its repeat {dup_row['id']})",
                     evidence={"quote": quote, "with": dup_row["id"]})
        out["closed"] = res.get("ids") or []
    return out


# Why closure evidence did nothing to a letter row (cases.refusal says it
# for every kind of work case).
LETTER_REFUSAL = ("a letter closes only on its submission, a decline or the owner's word; "
                  "a reply in its thread does not finish it")


def resident_actor(actor: str) -> bool:
    """True for a close or proposal a resident CLI asked for (`cli:<lane>`;
    the owner's own shell is `cli:owner`): the hill climb never promotes
    it."""
    a = str(actor or "")
    return a.startswith("cli:") and a != "cli:owner"


def hill_move(signal: str, entry: dict, actor: str, base: str) -> str:
    """The hill climb's move for this signal on this row (closure_policy.py):
    PROMOTED or QUIET when a proposal closes at once, DEMOTED when decisive
    evidence proposes instead, else "". The policy holds one state per
    signal and kind of row (policy_key). A plugin row, a resident's
    request, a row the user kept open and a row that waits on someone else
    are never promoted, but for the user's archive of a waiting detector
    row's own mail. A quiet signal closes no high-stakes row, and on a row
    a new message reopened only evidence that would close the row without
    that message."""
    if is_plugin_row(entry) or cases.is_case_row(entry) or on_macs_mail(signal):
        return ""
    if (mail_completion.non_email_work(entry)
            and signal in REPLY_SIGNALS | ARCHIVE_SIGNALS | LINKED_SIGNALS):
        return ""  # an email or archive cannot prove delivery of the work
    try:
        import closure_policy as _policy
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import closure_policy as _policy
    try:
        state = _policy.state(hill_key(signal, entry))
    except Exception:
        return ""
    if base == DECISIVE and state == DEMOTED:
        return DEMOTED
    # A waiting row never closes on the user's own send. His archive of a
    # detector row's mail is his judgment of that mail, whoever owes what.
    waits = _ledger.is_waiting(entry) and not (
        signal in ARCHIVE_SIGNALS and _ledger.is_detector_row(entry.get("id") or ""))
    if (base == PROPOSAL and state in AT_ONCE and not resident_actor(actor)
            and not waits and not kept_open_at(entry)):
        if state == QUIET and (high_stakes(entry) or (
                is_renewed(entry) and signal not in RENEWAL_SIGNALS
                and tier(signal, entry, plain=True) != DECISIVE)):
            return ""
        return state
    return ""


def propose_or_promote(conn: sqlite3.Connection, entry_id: str, *, signal: str, actor: str,
                       note: str, evidence=None, evidence_ts: str = "") -> dict:
    """A proposer's entry point (the reconcile, the open-claims audit, the
    bot's reply-in-thread): the proposal, or the close at once when the hill
    climb promoted the signal for this row. Never a close on any other
    ground: decisive evidence goes through settle()."""
    ensure_schema(conn)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM ledger WHERE id = ?", (entry_id,)).fetchone()
    if row is not None and row["status"] in _ledger.OPEN_STATUSES:
        entry = _ledger._row_to_dict(row)
        if not cases.signal_allowed(signal, entry, note=note):
            return {"action": "skipped", "why": cases.refusal(entry)}
        if _ledger.is_item(entry) and not cases.is_case_row(entry):
            return {"action": "skipped", "why": _ledger.ITEM_REFUSAL}
        move = "" if (vetoed(entry, signal, evidence_ts)
                      or thread_is_lanes(conn, entry, signal)) else hill_move(
            signal, entry, actor, PROPOSAL)
        if move in AT_ONCE:
            ids = _close_row(conn, row, signal=signal, actor=actor, note=note, evidence=evidence,
                             evidence_ts=evidence_ts, tier_=move, why=note,
                             key=hill_key(signal, entry))
            if not ids:
                return already_closed(conn, entry_id)
            return {"action": "closed", "tier": move, "signal": signal, "ids": ids}
    return propose(conn, entry_id, signal=signal, actor=actor, note=note, evidence=evidence,
                   evidence_ts=evidence_ts, _row=row)


def propose(conn: sqlite3.Connection, entry_id: str, *, signal: str, actor: str,
            note: str, evidence=None, evidence_ts: str = "", _row=None,
            _tier: str = PROPOSAL) -> dict:
    """Mark an open row as looking done. Its status does not change.
    Evidence the user already refused for this row (vetoed()) proposes
    nothing. The event's tier is DEMOTED for decisive evidence the hill
    climb holds back. A proposal a run makes on a row that carried none
    keeps that run's id in `first_run` (_stood_before)."""
    ensure_schema(conn)
    conn.row_factory = sqlite3.Row
    row = _row or conn.execute("SELECT * FROM ledger WHERE id = ?", (entry_id,)).fetchone()
    if row is None or row["status"] not in _ledger.OPEN_STATUSES:
        return {"action": "skipped", "why": "not an open row"}
    entry = _ledger._row_to_dict(row)
    claimed = _claimed(evidence) and str(signal).startswith("llm:")
    folds = _case_fold(evidence) and is_duplicate_proposal(signal)
    if not claimed and not folds and not cases.signal_allowed(signal, entry, note=note):
        # A work case takes no model's reading of evidence. A model lane's
        # claim of the owner's words or his rule is his word, proposed
        # until it is found: without the proposal a claim that is not
        # found would leave him nothing to tap. A repeat inside one case
        # that a lane may not fold itself (CASE_FOLD) is his to confirm.
        return {"action": "skipped", "why": cases.refusal(entry)}
    if _ledger.is_item(entry) and not cases.is_case_row(entry) and not _claimed(evidence):
        # An item takes no evidence; a model lane's claim of the owner's
        # words on the whole item is his word, proposed until it is found.
        return {"action": "skipped", "why": _ledger.ITEM_REFUSAL}
    if not is_plugin_row(entry) and vetoed(entry, signal, evidence_ts):
        return {"action": "vetoed", "why": f"the user kept this row open against {signal}"}
    meta = _meta(row)
    current = meta.get("close_proposal") if isinstance(meta.get("close_proposal"), dict) else {}
    signals = list(current.get("signals") or [])
    if signal not in signals:
        signals.append(signal)
    meta["close_proposal"] = {
        "signals": signals, "signal": signal, "actor": actor,
        "why": (note or "")[:400], "evidence": evidence, "evidence_ts": evidence_ts or "",
        "first_at": current.get("first_at") or _now(), "at": _now(),
        "carded": current.get("carded", ""),
    }
    first_run = (current.get("first_run") if current else
                 (evidence.get("claim") if isinstance(evidence, dict) else "")
                 or (os.environ.get("EA_RUN_ID") or "").strip())
    if first_run:
        meta["close_proposal"]["first_run"] = str(first_run)
    _write_meta(conn, row["id"], meta, row)
    if signal not in (current.get("signals") or []):
        record_event(conn, row["id"], "propose", tier=_tier, signal=signal,
                     actor=actor, evidence=evidence, note=note)
    return {"action": "proposed", "tier": PROPOSAL, "signal": signal, "ids": [row["id"]]}


def _claimed(evidence) -> bool:
    """The evidence of a claim (claim()): the owner's words or his rule."""
    return isinstance(evidence, dict) and "claim" in evidence and bool(
        evidence.get("quote") or evidence.get("rule"))


# A fold of one row into another of the same work case, asked by a model
# lane (ledger.py close --duplicate-of) or made by a case verb a lane ran
# (cases.py): the mark on its claim and its proposal's evidence. The lane
# can put a row into a case itself, so the shared case is no evidence of
# its own; check_claims folds only on the owner's record of who joined the
# rows (case_links.py), and a confirm folds any.
CASE_FOLD = "case"
FOLD_WHY = "looks like a repeat of another item of the same work"
FOLD_KEPT_NOTE = ("not folded: the owner's record does not hold both rows in this case, "
                  "so the repeat waits for his OK")


def _case_fold(evidence) -> bool:
    """The evidence of a fold inside one work case (CASE_FOLD): it names
    the row it repeats."""
    return isinstance(evidence, dict) and evidence.get("fold") == CASE_FOLD and bool(
        evidence.get("of"))


def confirm(conn: sqlite3.Connection, entry_id: str, *, actor: str = "user") -> dict:
    """The user agreed the row is done: close it on their word (on an item
    that is no work case's, every open part first: _settle_item)."""
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM ledger WHERE id = ?", (entry_id,)).fetchone()
    if row is None or row["status"] not in _ledger.OPEN_STATUSES:
        return {"action": "skipped", "why": "not an open row"}
    prop = _meta(row).get("close_proposal") or {}
    why = prop.get("why") or "looked done"
    entry = _ledger._row_to_dict(row)
    if _ledger.is_item(entry) and not cases.is_case_row(entry):
        record_event(conn, entry_id, "confirm", tier=DECISIVE, signal=prop.get("signal") or "",
                     actor=actor, evidence=prop.get("evidence"), note=why)
        return _settle_item(conn, row, signal="user_confirmed", actor=actor,
                            note=f"Confirmed done in chat: {why}"[:600],
                            evidence={"proposal": prop}, evidence_ts="", why=why)
    # The confirm event goes with the close, just before it: no confirm is
    # counted for a row another process closed in the meantime.
    ids = _close_row(conn, row, signal="user_confirmed", actor=actor,
                     note=f"Confirmed done in chat: {why}"[:600], evidence={"proposal": prop},
                     evidence_ts="", tier_=DECISIVE,
                     lead={"kind": "confirm", "tier": DECISIVE, "signal": prop.get("signal") or "",
                           "actor": actor, "evidence": prop.get("evidence"), "note": why})
    if not ids:
        return already_closed(conn, entry_id)
    out = {"action": "closed", "tier": DECISIVE, "signal": "user_confirmed", "ids": ids}
    if any(is_duplicate_proposal(s) for s in {prop.get("signal")} | set(prop.get("signals") or [])):
        ev = prop.get("evidence") if isinstance(prop.get("evidence"), dict) else {}
        m = _DUPLICATE_WHY.match(str(prop.get("why") or ""))
        primary = str(ev.get("of") or (m.group(1) if m else ""))
        if primary and primary != row["id"]:
            out["folded"] = fold_duplicate(conn, row, primary, actor=actor)
    return out


def reject(conn: sqlite3.Connection, entry_id: str, *, actor: str = "user",
           quote: str = "") -> dict:
    """The user says the row is still open: drop the proposal, and refuse
    its signals, and any other evidence no newer than now, for this row. A
    claim on the row waiting for its check goes too: his word now is newer.
    `quote` is his words, when a model lane's reject claimed them and the
    check found them (check_claims)."""
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM ledger WHERE id = ?", (entry_id,)).fetchone()
    if row is None:
        return {"action": "skipped", "why": "no such row"}
    meta = _meta(row)
    prop = meta.pop("close_proposal", None) or {}
    meta.pop(CLAIM_KEY, None)
    meta.pop(REJECT_CLAIM_KEY, None)
    now = _now()
    refused = list(prop.get("signals") or ([prop["signal"]] if prop.get("signal") else []))
    for sig in refused:
        _veto(meta, sig, now)
    _veto(meta, KEPT_OPEN, now)
    _write_meta(conn, row["id"], meta, row)
    _note("keep", row["id"], at=now, signals=[s for s in refused if isinstance(s, str)], actor=actor)
    evidence = {"signals": prop.get("signals")}
    if quote:
        evidence["quote"] = quote
    record_event(conn, row["id"], "reject", tier=PROPOSAL, signal=prop.get("signal") or "",
                 actor=actor, evidence=evidence, note=prop.get("why") or "")
    return {"action": "kept_open", "ids": [row["id"]], "vetoed": prop.get("signals") or []}


# ── a model lane's claim of the user's word ─────────────────────────────
# A model lane runs as the resident, and its account of what the user said
# is a claim until it is checked against what he did say. `close
# --user-said` from such a lane (ledger.py) records:
#   - a proposal (signal llm:<lane>, or llm:<lane>-duplicate when the
#     claim also names a repeat), the row's state if no check ever comes:
#     a cron lane, a plugin run or a shell has no message of his to check;
#   - in a chat turn (a run id the bot gave it), the claim itself, under
#     CLAIM_KEY: the words, the run, the closing note.
# When the turn ends, the bot (an owner process) reads the user's own
# messages in that conversation from the chat and runs check_claims: words
# found close the row on them (user_stated, the same close as before, its
# mail archived by the caller); words not found leave the proposal for his
# tap, its line saying so, with an event. A reject on his words (`reject
# --user-said`) is checked the same way (REJECT_CLAIM_KEY). A close by a
# standing rule (`close --user-rule`, the claim's `rule`) is checked
# against the owner's own record of the rules he set instead
# (owner_rules.py, read only by an owner process): his rule closes the row
# (user_rule), any other leaves the proposal. The bot settles a chat
# turn's, and run-agent.sh, as the owner, a scheduled run's, so a rule
# claim carries a scheduled run's id too.
CLAIM_KEY = "close_claim"
REJECT_CLAIM_KEY = "reject_claim"
CLAIM_QUOTE_CHARS = 500
# The proposal's line for the user (a card, Home): the words a claim gave,
# and, after a check that did not find them, that they were not his.
CLAIM_WHY = 'said to be done: "{quote}"'
UNFOUND_WHY = 'not found in your messages: "{quote}"'
RULE_WHY = 'a standing rule covers it: "{text}"'
UNOWNED_WHY = 'a rule Tacitus wrote, not you, covers it: "{text}"'
_QUOTE_MARKS = str.maketrans({"‘": "'", "’": "'", "‛": "'", "′": "'",
                              "“": '"', "”": '"', "‟": '"', "″": '"'})
_ELLIPSIS = re.compile(r"\.\.\.+|…")


def _words(text: str) -> str:
    """`text` as its words: Unicode-folded, case-folded, curly quotes made
    straight, every run of other marks one space."""
    t = unicodedata.normalize("NFKC", str(text or "")).casefold().translate(_QUOTE_MARKS)
    return " ".join(re.findall(r"[^\W_]+", t))


def said_in(quote: str, texts) -> bool:
    """True when the words of `quote` are in one of `texts` (the user's own
    messages), whole words, in order. preferences._said's test (case and
    spacing set aside) with punctuation and curly quotes set aside too; an
    ellipsis in the quote may stand for words left out between its parts.
    A quote with no words is never found."""
    parts = [p for p in (_words(x) for x in _ELLIPSIS.split(str(quote or ""))) if p]
    if not parts:
        return False
    for text in texts or ():
        hay, pos = f" {_words(text)} ", 0
        for part in parts:
            i = hay.find(f" {part} ", pos)
            if i < 0:
                break
            pos = i + len(part) + 1
        else:
            return True
    return False


# A claim's quote this short says little by itself: "done" or "yes" stands
# somewhere in most conversations. It counts only in the newest of his
# messages (the one the turn answers). An ellipsis does not make a quote
# longer: the length is that of its longest unbroken part.
CLAIM_MIN_WORDS = 3


def _longest_part(quote: str) -> int:
    """The words, as he typed them ("it's done" is two), of the longest
    part of `quote` between its ellipses."""
    return max((sum(1 for t in part.split() if _words(t))
                for part in _ELLIPSIS.split(str(quote or ""))), default=0)


def claim_heard(quote: str, said, row=None) -> bool:
    """Whether a claim's `quote` counts as the user's word on `row`: his
    words (said_in), and for a quote with no unbroken part of
    CLAIM_MIN_WORDS words also that it stands in the newest of his
    messages. `said` is his messages, oldest first. Nothing of the row
    decides: a lane or a sender can write its words."""
    said = [t for t in (said or ()) if isinstance(t, str)]
    if not said_in(quote, said):
        return False
    if _longest_part(quote) >= CLAIM_MIN_WORDS:
        return True
    return said_in(quote, said[-1:])


def _cut(text: str, n: int = 160) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[:n - 1].rstrip() + "…"


def claim(conn: sqlite3.Connection, entry_id: str, *, quote: str, run: str, lane: str,
          actor: str, note: str, duplicate_of: str = "", skip_archive: bool = False,
          sweep: bool | None = None, rule: str = "", rule_text: str = "",
          fold: str = "", not_mine: bool = False) -> dict:
    """A model lane's close of `entry_id` on the user's words `quote`, or
    by the standing rule `rule` (its words `rule_text`): the proposal, and
    with `run` (its run's id) the claim that check_claims settles when the
    run ends. `duplicate_of` is a row the claim says this one repeats (it
    closes as that repeat, his words folded in, once found). `fold`
    (CASE_FOLD) marks a repeat inside one work case: it closes as that
    repeat, words or none, when the owner's record holds both rows in the
    case. `not_mine`: his words say the row was never his work, so its
    close is no missed closure (check_claims). Returns
    {"action": "claimed"} (a claim waits for its check) or the proposal's
    result. The caller commits."""
    ensure_schema(conn)
    conn.row_factory = sqlite3.Row
    before = conn.execute("SELECT * FROM ledger WHERE id = ?", (entry_id,)).fetchone()
    if before is None or before["status"] not in _ledger.OPEN_STATUSES:
        return {"action": "skipped", "why": "not an open row"}
    quote = " ".join(str(quote or "").split())[:CLAIM_QUOTE_CHARS]
    rule = " ".join(str(rule or "").split())[:200]
    evidence = {"rule": rule, "claim": run or ""} if rule else {"quote": quote, "claim": run or ""}
    if duplicate_of:
        evidence["of"] = duplicate_of
    fold = fold if fold == CASE_FOLD and duplicate_of and not rule else ""
    if fold:
        evidence["fold"] = fold
    signal = f"llm:{lane or 'cli'}" + ("-duplicate" if duplicate_of else "")
    why = RULE_WHY.format(text=_cut(rule_text or rule)) if rule else CLAIM_WHY.format(quote=_cut(quote))
    if fold and not quote:
        why = FOLD_WHY
    res = propose(conn, entry_id, signal=signal, actor=actor, note=why, evidence=evidence)
    if not run:
        return res
    row = conn.execute("SELECT * FROM ledger WHERE id = ?", (entry_id,)).fetchone()
    meta = _meta(row)
    meta[CLAIM_KEY] = {"quote": quote, "run": run, "lane": lane, "actor": actor, "at": _now(),
                       "note": str(note or "closed")[:600], "duplicate_of": duplicate_of or "",
                       "skip_archive": bool(skip_archive), "sweep": sweep}
    if rule:
        meta[CLAIM_KEY].update(rule=rule, rule_text=_cut(rule_text or rule, 300))
    if fold:
        meta[CLAIM_KEY]["fold"] = fold
    if not_mine:
        meta[CLAIM_KEY]["not_mine"] = True
    _write_meta(conn, entry_id, meta, row)
    _ledger.record_change(conn, entry_id, "update", before=before,
                          after=conn.execute("SELECT * FROM ledger WHERE id = ?",
                                             (entry_id,)).fetchone(),
                          actor=actor, verb="claim", skip=("meta.close_proposal",),
                          note=("closes when the run ends, once the owner's record says the rule is his"
                                if rule else
                                "closes when the run ends, once the owner's record holds both rows "
                                "in the case" if fold else
                                "closes when the turn ends, once the user's words are found"))
    return {"action": "claimed", "ids": [entry_id], "signal": signal,
            "proposal": res.get("action")}


# A model lane's mark, by a case verb, that a part of a work case is
# delivered or declined (cases.set_state, decline): the mark on its claim
# and its proposal's evidence. The lane can put any row into a case
# itself, so its mark closes the row only on something of the owner's:
# for a delivery, his record that the row is that case's (case_links.py,
# check_claims' done_check); for a decline, his own words.
CASE_DONE = "case"
DONE_KEPT_NOTE = ("not closed: the owner's record does not hold this row in the case, so the "
                  "delivery waits for his OK")
DECLINE_KEPT_NOTE = "not closed: the owner's words for the decline were not found"


def claim_done(conn: sqlite3.Connection, entry_id: str, *, signal: str, case_id: str,
               run: str, lane: str, actor: str, note: str, evidence=None, quote: str = "",
               declined: bool = False) -> dict:
    """A model lane's close of a case's row by the kind's own `signal` (a
    part delivered or declined, the case done): the proposal, and with
    `run` the claim check_claims settles when the run ends. `quote` is the
    owner's words a decline gives. Returns {"action": "claimed"} or the
    proposal's result. The caller commits."""
    ensure_schema(conn)
    conn.row_factory = sqlite3.Row
    before = conn.execute("SELECT * FROM ledger WHERE id = ?", (entry_id,)).fetchone()
    if before is None or before["status"] not in _ledger.OPEN_STATUSES:
        return {"action": "skipped", "why": "not an open row"}
    quote = " ".join(str(quote or "").split())[:CLAIM_QUOTE_CHARS]
    ev = dict(evidence) if isinstance(evidence, dict) else {}
    ev.update({"case": case_id, "done": CASE_DONE, "claim": run or ""})
    if quote:
        ev["quote"] = quote
    res = propose(conn, entry_id, signal=signal, actor=actor, note=note, evidence=ev)
    if not run or res.get("action") != "proposed":
        return res
    row = conn.execute("SELECT * FROM ledger WHERE id = ?", (entry_id,)).fetchone()
    meta = _meta(row)
    meta[CLAIM_KEY] = {"quote": quote, "run": run, "lane": lane, "actor": actor, "at": _now(),
                       "note": str(note or "closed")[:600], "duplicate_of": "",
                       "skip_archive": False, "sweep": False,
                       "done": {"case": case_id, "signal": signal, "declined": bool(declined),
                                "evidence": ev}}
    _write_meta(conn, entry_id, meta, row)
    _ledger.record_change(conn, entry_id, "update", before=before,
                          after=conn.execute("SELECT * FROM ledger WHERE id = ?",
                                             (entry_id,)).fetchone(),
                          actor=actor, verb="claim", skip=("meta.close_proposal",),
                          note=("closes when the run ends, once the user's words are found"
                                if declined else
                                "closes when the run ends, once the owner's record holds the row "
                                "in the case"))
    return {"action": "claimed", "ids": [entry_id], "signal": signal,
            "proposal": res.get("action")}


def _stood_before(row, run: str) -> bool:
    """Whether the row carried a close proposal before the run `run`: one
    whose first proposal another process made (propose's `first_run`)."""
    prop = _meta(row).get("close_proposal")
    return isinstance(prop, dict) and str(prop.get("first_run") or "") != run


def _done_stands(conn, row, done: dict, heard: bool, done_check) -> bool:
    """Whether a lane's delivered or declined mark counts. The signal is
    one of the row's own case kind (never a word of the owner's a lane
    wrote into the claim). A decline needs his words (`heard`); a delivery
    needs done_check(conn, row, case id): his record holds the row in that
    case (ledger.owner_linked)."""
    entry = _ledger._row_to_dict(row)
    signal = str(done.get("signal") or "")
    if not cases.is_case_row(entry) or not cases.is_done_signal(signal, entry):
        return False
    if done.get("declined") or cases.is_decline_signal(signal, entry):
        return bool(heard)
    if done_check is None:
        return False
    try:
        return bool(done_check(conn, row, str(done.get("case") or "")))
    except Exception:
        return False


def _check_done_claim(conn, row, c: dict, run: str, heard: bool, done_check, actor: str,
                      checker: str, out: dict) -> None:
    """check_claims for a lane's delivered or declined mark on a case's
    row: it closes by the kind's signal when _done_stands, and otherwise
    keeps its proposal with an event that says why."""
    rid, done = row["id"], c["done"]
    quote = str(c.get("quote") or "")
    ev = done.get("evidence") if isinstance(done.get("evidence"), dict) else {}
    declined = bool(done.get("declined"))
    kept = {"id": rid, "quote": quote, "description": row["description"] or "",
            "done": "declined" if declined else CASE_DONE}
    if _done_stands(conn, row, done, heard, done_check):
        res = settle(conn, rid, signal=str(done.get("signal") or ""), actor=actor,
                     note=str(c.get("note") or "closed"),
                     evidence={**ev, "claim": run, "found": True}, sweep=False)
        if res.get("action") == "closed":
            out["closed"].append({"id": rid, "ids": res.get("ids") or [rid], "folded": {},
                                  "skip_archive": False, "quote": quote if heard else "",
                                  "missed": not (declined or cases.is_decline_signal(
                                      str(done.get("signal") or ""), _ledger._row_to_dict(row))
                                      or _stood_before(row, run))})
            return
        out["kept"].append({**kept, "why": res.get("why") or res.get("action") or ""})
        return
    why = DECLINE_KEPT_NOTE if declined else DONE_KEPT_NOTE
    now = conn.execute("SELECT * FROM ledger WHERE id = ?", (rid,)).fetchone()
    meta = _meta(now)
    prop = meta.get("close_proposal")
    if isinstance(prop, dict) and isinstance(prop.get("evidence"), dict) \
            and prop["evidence"].get("claim") == run:
        prop["evidence"] = {**prop["evidence"], "found": False}
        _write_meta(conn, rid, meta, now)
    _ledger.record_change(conn, rid, "update", before=row,
                          after=conn.execute("SELECT * FROM ledger WHERE id = ?",
                                             (rid,)).fetchone(),
                          actor=checker, verb="claim-check", note=why,
                          extra={"claim": run, "found": False})
    out["kept"].append(kept)


def claim_reject(conn: sqlite3.Connection, entry_id: str, *, quote: str, run: str,
                 actor: str) -> dict:
    """A model lane's reject of `entry_id` on the user's words: the claim
    check_claims settles when the chat turn `run` ends. The row and its
    proposal stay as they are until then. The caller commits."""
    ensure_schema(conn)
    conn.row_factory = sqlite3.Row
    before = conn.execute("SELECT * FROM ledger WHERE id = ?", (entry_id,)).fetchone()
    if before is None:
        return {"action": "skipped", "why": "no such row"}
    meta = _meta(before)
    meta[REJECT_CLAIM_KEY] = {"quote": " ".join(str(quote or "").split())[:CLAIM_QUOTE_CHARS],
                              "run": run, "actor": actor, "at": _now()}
    _write_meta(conn, entry_id, meta, before)
    _ledger.record_change(conn, entry_id, "update", before=before,
                          after=conn.execute("SELECT * FROM ledger WHERE id = ?",
                                             (entry_id,)).fetchone(),
                          actor=actor, verb="reject-claim",
                          note="kept open when the turn ends, once the user's words are found")
    return {"action": "claimed", "ids": [entry_id]}


def claims(conn: sqlite3.Connection, run: str = "") -> list[dict]:
    """The claims waiting for their check ({"id", "kind": close|reject,
    "quote", "run", "description", "status"}), those of the turn `run`
    when given."""
    ensure_schema(conn)
    conn.row_factory = sqlite3.Row
    out = []
    for row in conn.execute("SELECT * FROM ledger WHERE metadata LIKE '%\\_claim%' ESCAPE '\\'"
                            ).fetchall():
        meta = _meta(row)
        for kind, key in (("close", CLAIM_KEY), ("reject", REJECT_CLAIM_KEY)):
            c = meta.get(key)
            if not isinstance(c, dict) or not c.get("run") or (run and str(c["run"]) != run):
                continue
            out.append({"id": row["id"], "kind": kind, "quote": str(c.get("quote") or ""),
                        "run": str(c["run"]), "description": row["description"] or "",
                        "status": row["status"], **({"rule": str(c["rule"])} if c.get("rule") else {}),
                        **({"done": CASE_DONE} if isinstance(c.get("done"), dict) else {})})
    return out


def _fold_stands(conn, row, c: dict, link_check) -> bool:
    """Whether a claim's fold inside one work case counts: the row it
    repeats is open and link_check(conn, row, other) says the owner's
    record holds both in the case they share (ledger.owner_joined). With
    no check, or one that fails, it does not."""
    if c.get("fold") != CASE_FOLD or link_check is None:
        return False
    other = conn.execute("SELECT * FROM ledger WHERE id = ?",
                         (str(c.get("duplicate_of") or ""),)).fetchone()
    if other is None or other["status"] not in _ledger.OPEN_STATUSES:
        return False
    try:
        return bool(link_check(conn, row, other))
    except Exception:
        return False


def check_claims(conn: sqlite3.Connection, run: str, said, *,
                 checker: str = "code:claim-check", rule_check=None, link_check=None,
                 done_check=None) -> dict:
    """Settle the claims the run `run` made, against `said`: the user's
    own messages in that conversation, as the bot read them from the chat
    (none for a scheduled run). Only an owner process calls it (ledger.py
    check-claims).

    A close claim whose words are found (claim_heard: his words, and a
    short quote only in his newest message)
    closes its row on them (settle,
    user_stated; duplicate_of with them when the claim named a repeat), as
    the lane's own close did before claims; one whose words are not found
    leaves the row open with its proposal, the line saying so, and an
    update event with why. A close claim by a rule closes its row
    (user_rule) when rule_check(rule id) gives the owner's rule
    (ledger.active_rule: his own record holds it), and otherwise leaves the
    proposal the same way. A close claim of a repeat inside one work case
    (CASE_FOLD) closes as that repeat, his words found or not, when
    link_check says the owner's record holds both rows in the case
    (_fold_stands); with neither it leaves the proposal. A lane's mark
    that a part of a work case is delivered (CASE_DONE) closes its row by
    the kind's signal when done_check says the owner's record holds the
    row in that case, and its decline when his words are found
    (_done_stands); else the proposal stays. A reject claim
    found rejects the proposal; not
    found, it is dropped with its event. Returns {"closed": [{"id", "ids",
    "folded", "skip_archive", "quote", "missed"}], "kept": [{"id", "quote",
    "description"}], "rejected": [...], "unheard": [...]} (unheard: reject
    claims not found). `missed` is a missed closure, which the bot logs
    (log_missed_closure.py): work he had to say was done, or a delivery
    marked in the chat, with no proposal on the row before the run. A
    close by a rule, of a repeat, of a decline or of a row that was never
    his work (`not_mine`) is none. A row whose own words were found, but
    which the close of another claim swept with its thread, is in "closed"
    too, by itself. The caller commits and archives the closed rows' mail."""
    out: dict = {"closed": [], "kept": [], "rejected": [], "unheard": []}
    if not run:
        return out
    asked = claims(conn, run)
    # Read before the first close: a swept row keeps no proposal.
    stood = {f["id"]: _stood_before(conn.execute("SELECT * FROM ledger WHERE id = ?",
                                                 (f["id"],)).fetchone(), run) for f in asked}
    for found in asked:
        rid, kind = found["id"], found["kind"]
        row = conn.execute("SELECT * FROM ledger WHERE id = ?", (rid,)).fetchone()
        meta = _meta(row)
        key = CLAIM_KEY if kind == "close" else REJECT_CLAIM_KEY
        c = meta.pop(key, None)
        if not isinstance(c, dict):
            continue
        quote = str(c.get("quote") or "")
        heard = claim_heard(quote, said, row)
        actor = str(c.get("actor") or checker)
        if kind == "close" and row["status"] not in _ledger.OPEN_STATUSES:
            _write_meta(conn, rid, meta, row)   # closed another way meanwhile
            if heard and not (c.get("rule") or c.get("done") or c.get("duplicate_of")) \
                    and any(rid in x["ids"] for x in out["closed"]):
                # Swept by a claim above, whose archive step moved its mail.
                out["closed"].append({"id": rid, "ids": [rid], "folded": {}, "skip_archive": True,
                                      "quote": quote,
                                      "missed": not c.get("not_mine") and not stood[rid]})
            continue
        if kind == "close" and c.get("rule"):
            _write_meta(conn, rid, meta, row)
            _check_rule_claim(conn, row, c, run, rule_check, actor, checker, out)
            continue
        if kind == "close" and isinstance(c.get("done"), dict):
            _write_meta(conn, rid, meta, row)
            _check_done_claim(conn, row, c, run, heard, done_check, actor, checker, out)
            continue
        if kind == "reject":
            _write_meta(conn, rid, meta, row)
            if heard:
                reject(conn, rid, actor=actor, quote=quote)
                out["rejected"].append({"id": rid, "description": row["description"] or ""})
            else:
                _ledger.record_change(conn, rid, "update", before=row,
                                      after=conn.execute("SELECT * FROM ledger WHERE id = ?",
                                                         (rid,)).fetchone(),
                                      actor=checker, verb="claim-check",
                                      note="not kept open: the user's words were not found",
                                      extra={"claim": run, "found": False})
                out["unheard"].append({"id": rid, "quote": quote,
                                       "description": row["description"] or ""})
            continue
        folds = kind == "close" and _fold_stands(conn, row, c, link_check)
        if heard or folds:
            _write_meta(conn, rid, meta, row)
            ev = ({"quote": quote, "claim": run, "found": True} if heard
                  else {"claim": run, "found": True, "fold": CASE_FOLD})
            dup = str(c.get("duplicate_of") or "")
            target = conn.execute("SELECT status FROM ledger WHERE id = ?", (dup,)).fetchone() \
                if dup else None
            if target is not None:
                res = settle(conn, rid, signal="duplicate_of", actor=actor,
                             note=str(c.get("note") or "closed"),
                             evidence={**ev, "duplicate_of": dup}, sweep=c.get("sweep"))
            else:
                res = settle(conn, rid, signal="user_stated", actor=actor,
                             note=str(c.get("note") or "closed"), evidence=ev,
                             sweep=c.get("sweep"))
            if res.get("action") == "closed":
                out["closed"].append({"id": rid, "ids": res.get("ids") or [rid],
                                      "folded": res.get("folded") or {},
                                      "skip_archive": bool(c.get("skip_archive")),
                                      "quote": quote if heard else "",
                                      "missed": target is None and not c.get("not_mine")
                                      and not stood[rid]})
                continue
            out["kept"].append({"id": rid, "quote": quote, "description": row["description"] or "",
                                "why": res.get("why") or res.get("action") or ""})
            continue
        prop = meta.get("close_proposal")
        fold_only = c.get("fold") == CASE_FOLD and not quote
        why = FOLD_KEPT_NOTE if fold_only else UNFOUND_WHY.format(quote=_cut(quote))
        if isinstance(prop, dict) and isinstance(prop.get("evidence"), dict) \
                and prop["evidence"].get("claim") == run:
            if not fold_only:
                prop["why"] = why       # a repeat's own line stays for his card
            prop["evidence"] = {**prop["evidence"], "found": False}
        _write_meta(conn, rid, meta, row)
        _ledger.record_change(conn, rid, "update", before=row,
                              after=conn.execute("SELECT * FROM ledger WHERE id = ?",
                                                 (rid,)).fetchone(),
                              actor=checker, verb="claim-check", note=why,
                              extra={"claim": run, "found": False})
        out["kept"].append({"id": rid, "quote": quote, "description": row["description"] or "",
                            **({"fold": CASE_FOLD} if fold_only else {})})
    return out


def _check_rule_claim(conn, row, c: dict, run: str, rule_check, actor: str, checker: str,
                      out: dict) -> None:
    """check_claims for a close by a rule: the owner's rule closes the row,
    any other leaves the proposal with a line that says whose rule it is."""
    rid, rule_id = row["id"], str(c.get("rule") or "")
    try:
        rule = rule_check(rule_id) if rule_check else None
    except Exception:
        rule = None
    if rule:
        res = settle(conn, rid, signal="user_rule", actor=actor, note=str(c.get("note") or "closed"),
                     evidence={"rule": rule_id, "quote": _ledger.rule_quote(rule), "claim": run,
                               "found": True},
                     sweep=c.get("sweep"))
        if res.get("action") == "closed":
            out["closed"].append({"id": rid, "ids": res.get("ids") or [rid], "folded": res.get("folded") or {},
                                  "skip_archive": bool(c.get("skip_archive")), "rule": rule_id,
                                  "quote": "", "missed": False})
            return
        out["kept"].append({"id": rid, "rule": rule_id, "description": row["description"] or "",
                            "why": res.get("why") or res.get("action") or ""})
        return
    fresh = conn.execute("SELECT * FROM ledger WHERE id = ?", (rid,)).fetchone()
    meta = _meta(fresh)
    why = UNOWNED_WHY.format(text=_cut(c.get("rule_text") or rule_id))
    prop = meta.get("close_proposal")
    if isinstance(prop, dict) and isinstance(prop.get("evidence"), dict) \
            and prop["evidence"].get("claim") == run:
        prop["why"] = why
        prop["evidence"] = {**prop["evidence"], "found": False}
    _write_meta(conn, rid, meta, fresh)
    _ledger.record_change(conn, rid, "update", before=fresh,
                          after=conn.execute("SELECT * FROM ledger WHERE id = ?", (rid,)).fetchone(),
                          actor=checker, verb="claim-check", note=why,
                          extra={"claim": run, "found": False, "rule": rule_id})
    out["kept"].append({"id": rid, "rule": rule_id, "quote": "", "description": row["description"] or ""})


_LEGACY_NOTES = (
    ("email archived from inbox", "user_archived"),
    ("user archived conversation email", "user_archived"),
    ("Email sent via EA Send button", "send_reply_row"),
    ("User sent from Outlook directly", "user_sent_myself"),
    ("auto-closed by briefing", "llm:morning-briefing"),
)


def infer_signal(note: str) -> str:
    """The signal a close written before closed_by existed came from, read
    off its note, or ""."""
    note = note or ""
    marker = "closure_scrubber: "
    if marker in note:
        return note.split(marker, 1)[1].split(" ", 1)[0].split("(", 1)[0].strip(":, ")
    for text, signal in _LEGACY_NOTES:
        if text in note:
            return signal
    return ""


def note_reopen(conn: sqlite3.Connection, row, *, actor: str = "", meta: dict | None = None,
                note: str = "", demote: bool = True, signal: str = "") -> dict:
    """A closed row is open again: the evidence that closed it was wrong.
    Records the event (its note: `note`, else the closing line) and vetoes
    the closing signal, and any other evidence no newer than now, for this
    row. A close at once (decisive or promoted) that the user reopens moves
    its signal back to proposing at once (closure_policy.demote_now), unless
    `demote` is False (a migration's reopen, no verdict on the signal); the
    nightly run keeps the numbers. `signal` names the reopen's own signal
    in its event (roll-up's part_reopened) in place of the closing one.
    Returns the metadata to write (the caller owns the row update:
    ledger.patch)."""
    meta = dict(meta if meta is not None else _meta(row))
    closed_by = meta.get("closed_by") if isinstance(meta.get("closed_by"), dict) else {}
    own_signal = signal
    signal = closed_by.get("signal") or infer_signal(row["last_action"] or "")
    how, key = closed_by.get("tier") or "", closed_by.get("key") or ""
    # The row's `closed_by` is a field the assistant account can write. An
    # owner process reads which signal closed the row, at which tier and
    # under which key from its own record's line for that close: that is
    # the signal refused and moved back to proposing.
    held = recorded_close(row["id"], str(closed_by.get("at") or _col(row, "closed_at") or ""))
    if held:
        signal = str(held.get("signal") or "")
        how, key = str(held.get("tier") or ""), str(held.get("key") or "")
    now = _now()
    if signal and signal not in USER_SIGNALS:
        _veto(meta, signal, now)
    _veto(meta, KEPT_OPEN, now)
    meta["reopened_at"] = now
    _note("reopen", row["id"], at=now, actor=actor,
          signal=signal if signal and signal not in USER_SIGNALS else "")
    record_event(conn, row["id"], "reopen", signal=own_signal or signal, actor=actor,
                 evidence={"closed_by": closed_by}, note=(note or row["last_action"] or "")[:400],
                 ts=now)
    if demote and signal and how in (DECISIVE, *AT_ONCE) \
            and not is_plugin_row(_ledger._row_to_dict(row)):
        try:
            import closure_policy as _policy
        except ModuleNotFoundError:  # imported as preprocessor.<mod>
            from preprocessor import closure_policy as _policy
        try:
            _policy.demote_now(key or policy_key(signal, row["id"]), how,
                               entry_id=row["id"])
        except Exception:
            pass
    return meta


def note_renew(conn: sqlite3.Connection, row, *, received: str = "", actor: str = RENEW_ACTOR,
               meta: dict | None = None) -> dict:
    """A closed row opens again on a new message in its thread (intake): a
    new ask, so the close stood. Records a `renew` event (no false close)
    and refuses evidence no newer than the new message (NEW_ASK). It sets
    no veto on the closing signal and no KEPT_OPEN: the user's archive of
    the new mail, or a reply after it, proposes the close (tier()) instead
    of being refused for good. Returns the metadata to write (the caller
    owns the row update)."""
    meta = dict(meta if meta is not None else _meta(row))
    closed_by = meta.get("closed_by") if isinstance(meta.get("closed_by"), dict) else {}
    signal = closed_by.get("signal") or infer_signal(row["last_action"] or "")
    now = _now()
    at = received if _parse(received) is not None else now
    vetoes = meta.get("close_vetoes") if isinstance(meta.get("close_vetoes"), dict) else {}
    # The new message is the clock: a reply or a statement newer than it
    # answers the new ask.
    vetoes[NEW_ASK] = (_parse(at) - timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    meta["close_vetoes"] = vetoes
    meta["renewed_at"] = now
    _note("renew", row["id"], at=now)
    record_event(conn, row["id"], "renew", signal=signal, actor=actor,
                 evidence={"closed_by": closed_by, "received": received},
                 note=(row["last_action"] or "")[:400], ts=now)
    return meta


def is_renewal(kind: str, actor: str) -> bool:
    """A `renew` event, or intake's `reopen` from before note_renew."""
    return kind == "renew" or (kind == "reopen" and str(actor or "") == RENEW_ACTOR)


def pending_proposals(conn: sqlite3.Connection, *, include_plugins: bool = False) -> list[dict]:
    """Open rows that carry a close proposal, oldest proposal first."""
    conn.row_factory = sqlite3.Row
    src = "" if include_plugins else " AND " + _ledger.CORE_ROW_SQL
    rows = conn.execute(
        "SELECT * FROM ledger WHERE status IN ('open', 'snoozed', 'follow_up') "
        "AND metadata LIKE '%close_proposal%'" + src).fetchall()
    out = []
    for r in rows:
        d = _ledger._row_to_dict(r)
        if isinstance(d.get("close_proposal"), dict):
            out.append(d)
    out.sort(key=lambda d: d["close_proposal"].get("first_at") or "")
    return out


def mark_carded(conn: sqlite3.Connection, entry_ids, at: str = "", *, actor: str = "",
                surface: str = "") -> None:
    """Note that these proposals are on a card, so the next card skips them
    (ledger.patch: one `update` event per row it stamps)."""
    conn.row_factory = sqlite3.Row
    stamp = at or _now()

    def carded(prop):
        if isinstance(prop, dict):
            return {**prop, "carded": stamp}
        return _ledger.DROP if prop is None else prop
    for eid in dict.fromkeys(entry_ids):
        _ledger.patch(eid, meta={"close_proposal": carded}, actor=actor, surface=surface,
                      verb="carded", touch=False, conn=conn)


def report(conn: sqlite3.Connection, since: str = "") -> dict:
    """Per signal since `since`: decisive closes, those later reopened
    (false closes) or renewed by a new message (not false), the closes the
    hill climb promoted, proposals, confirmed, rejected and still pending;
    and the closes the user had to state (missed by every signal)."""
    ensure_schema(conn)
    conn.row_factory = sqlite3.Row
    evs = conn.execute(
        "SELECT * FROM ledger_events WHERE ts >= ? ORDER BY seq", (since or "",)).fetchall()
    by: dict[str, dict] = {}
    last_close: dict[str, str] = {}

    def slot(sig: str) -> dict:
        return by.setdefault(sig or "?", {"closed": 0, "reopened": 0, "renewed": 0,
                                          "promoted": 0, "proposed": 0,
                                          "confirmed": 0, "rejected": 0})
    for e in evs:
        k, sig, eid = e["kind"], e["signal"] or "", e["entry_id"]
        if k == "close" and sig != "user_confirmed":
            slot(sig)["closed"] += 1
            if e["tier"] in AT_ONCE:
                slot(sig)["promoted"] += 1
            last_close[eid] = sig
        elif k in ("reopen", "renew") and eid in last_close:
            # An item its part reopened (roll-up) is no false close.
            key = "renewed" if (is_renewal(k, e["actor"])
                                or e["signal"] == _ledger.PART_REOPENED) else "reopened"
            slot(last_close.pop(eid))[key] += 1
        elif k == "propose":
            slot(sig)["proposed"] += 1
        elif k == "confirm":
            slot(sig)["confirmed"] += 1
        elif k == "reject":
            slot(sig)["rejected"] += 1
    pending = len(pending_proposals(conn))
    stated = by.get("user_stated", {}).get("closed", 0)
    decisive_closes = sum(v["closed"] for s, v in by.items() if s not in USER_SIGNALS)
    false_closes = sum(v["reopened"] for v in by.values())
    return {"since": since, "signals": by, "pending_proposals": pending,
            "user_stated_closes": stated, "evidence_closes": decisive_closes,
            "false_closes": false_closes,
            "renewed_closes": sum(v["renewed"] for v in by.values())}


def repair_renewals(conn: sqlite3.Connection) -> list[str]:
    """Rows intake reopened on a new message before note_renew existed carry
    the vetoes of a user's reopen: KEPT_OPEN, and a veto on the closing
    signal, which refuses an archive of the new mail for good, so the user
    had to close the row in words. On a row with no judgment of the user's
    (no reject, no other reopen), turn those into NEW_ASK, as note_renew
    writes now. Returns the ids changed; the caller commits. Running it
    twice changes nothing."""
    ensure_schema(conn)
    conn.row_factory = sqlite3.Row
    evs: dict[str, list] = {}
    for e in conn.execute("SELECT entry_id, kind, ts, signal, actor FROM ledger_events "
                          "WHERE kind IN ('reopen', 'reject', 'renew') ORDER BY seq"):
        evs.setdefault(e["entry_id"], []).append(e)
    changed = []
    # Closed rows too: a later renewal carries their vetoes forward.
    for row in conn.execute("SELECT * FROM ledger WHERE metadata LIKE '%close_vetoes%'").fetchall():
        history = evs.get(row["id"]) or []
        intake = [e for e in history if e["kind"] == "reopen" and e["actor"] == RENEW_ACTOR]
        if not intake or any(e["kind"] == "reject" or (e["kind"] == "reopen"
                                                       and e["actor"] != RENEW_ACTOR)
                             for e in history):
            continue
        meta = _meta(row)
        vetoes = meta.get("close_vetoes") if isinstance(meta.get("close_vetoes"), dict) else {}
        stamps = {str(e["ts"]) for e in intake}
        sigs = {(str(e["signal"] or ""), str(e["ts"])) for e in intake}
        drop = [k for k, v in vetoes.items()
                if (k == KEPT_OPEN and str(v) in stamps)
                or any(str(v) == t and (k == s or (k == "llm" and s.startswith("llm:")))
                       for s, t in sigs)]
        if not drop:
            continue
        for k in drop:
            vetoes.pop(k, None)
        vetoes[NEW_ASK] = max([str(vetoes.get(NEW_ASK) or "")] + sorted(stamps))
        meta["close_vetoes"] = vetoes
        _write_meta(conn, row["id"], meta, row)
        changed.append(row["id"])
    return changed


def promoted_closes(conn: sqlite3.Connection) -> list[dict]:
    """Rows the hill climb closed at once that the bot has not told the
    user about yet (closed_by.noted unset), oldest first."""
    conn.row_factory = sqlite3.Row
    out = []
    for r in conn.execute("SELECT * FROM ledger WHERE status = 'completed' "
                          "AND (metadata LIKE '%\"promoted\"%' "
                          "OR metadata LIKE '%\"quiet\"%')").fetchall():
        d = _ledger._row_to_dict(r)
        cb = d.get("closed_by") if isinstance(d.get("closed_by"), dict) else {}
        if cb.get("tier") in AT_ONCE and not cb.get("noted"):
            out.append(d)
    out.sort(key=lambda d: d.get("closed_at") or "")
    return out


def recorded_near(entry_id: str, ts: str):
    """The owner's record's line for a close of the row near `ts`, False
    when it decides and holds none, None where it does not decide."""
    try:
        return _record().close_near(str(entry_id or ""), str(ts or ""))
    except Exception:
        return None


def _col(row, name: str):
    try:
        return row[name]
    except (KeyError, IndexError, TypeError):
        return None


def says_owner(signal: str, actor: str) -> bool:
    """Whether a close says it rests on the owner's own act: his word or
    click, his send, his reply, his archive, or an actor that is him."""
    a = str(actor or "")
    return signal in OWNER_ACT_SIGNALS or a.startswith(("user", "owner")) or a == "cli:owner"


def unrecorded(entry_id: str, at: str, signal: str, actor: str) -> bool:
    """True for a close that says it rests on the owner's own act
    (says_owner), when the owner's record decides for its time and holds
    no close of the row under that signal: the row or its event was written
    another way. False in any process that is not the owner's, for a close
    from before the record, and for any other close."""
    if not says_owner(signal, actor):
        return False
    try:
        return _record().has_close(entry_id, at, signals={str(signal or "")}) is False
    except Exception:
        return False


def recorded_close(entry_id: str, at: str):
    """The owner's record's line for the close of the row at `at`
    (decision_record.close_line): a dict with the close's own `signal`,
    `tier`, `actor` and `key`; False when the record decides and holds no
    such close; None where it does not decide (any process but the
    owner's, a row that was closed when the record began)."""
    try:
        return _record().close_line(str(entry_id or ""), str(at or ""))
    except Exception:
        return None


def owner_close(entry: dict):
    """recorded_close for a closed row, by the close's own time."""
    by = entry.get("closed_by") if isinstance(entry.get("closed_by"), dict) else {}
    return recorded_close(entry.get("id"), str(by.get("at") or entry.get("closed_at") or ""))


def owner_close_stands(entry: dict) -> bool | None:
    """Whether the close on a closed row is one the owner's record holds
    (owner_close). None where the record does not decide."""
    line = owner_close(entry)
    return None if line is None else bool(line)


def said_hash(evidence, note: str) -> str:
    """The hash the record keeps of the words a close rests on: the
    evidence's quote (or rule) and the close's note, as its event holds
    them."""
    ev = evidence if isinstance(evidence, dict) else {}
    return _record().word_hash(ev.get("quote") or ev.get("rule") or "", str(note or "")[:2000])


def word_held(entry_id: str, ts: str, signal: str, evidence, note: str) -> bool | None:
    """Whether a close event that reads as the owner's word is one his
    record holds: a close of the row near `ts`, under the same signal, on
    the same words (said_hash). False when the record decides and holds no
    such close, or holds it on other words: the event's signal, quote and
    note are fields the assistant account can write. None where the record
    does not decide."""
    try:
        rec = _record()
        if rec.decides(ts) is not True:
            return None
        want = said_hash(evidence, note)
        when = rec._parse(ts)
        for line in rec.lines(str(entry_id)):
            at = rec._parse(line.get("at"))
            if line.get("k") == "close" and str(line.get("signal") or "") == str(signal or "") \
                    and at is not None and when is not None \
                    and when - rec.NEAR_BEFORE <= at <= when + rec.NEAR_AFTER \
                    and line.get("said") == want:
                return True
        return False
    except Exception:
        return None


# A close line this young may belong to a transaction that has not
# committed yet: note_seen_open leaves its row alone.
SEEN_OPEN_AFTER_S = 120


def note_seen_open(conn: sqlite3.Connection) -> list[str]:
    """Write into the owner's record each row it holds a standing close
    for that is open in the ledger: a process that is not the owner's
    opened it (the assistant on his word in chat, which writes no line), or
    the close was rolled back. From then on that close does not stand, so
    the same close written back onto the row is not the owner's. The line
    is a `reopen` (a refusal of the closing signal, as his Not done is)
    when the row says it was opened again after that close, else a `renew`
    (the close is ended and nothing is refused). An owner
    process only (the step after a chat turn or a scheduled run:
    ledger.py check-claims); returns the rows it wrote a line for."""
    rec = _record()
    if not rec.active():
        return []
    now = _now()
    edge = (_parse(now) - timedelta(seconds=SEEN_OPEN_AFTER_S)).strftime("%Y-%m-%dT%H:%M:%SZ")
    standing = {}
    for rid in rec.rows():
        line = rec.standing_close(rid)
        if line and str(line.get("at") or "") <= edge:
            standing[rid] = line
    out = []
    ids = sorted(standing)
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        marks = ",".join("?" * len(chunk))
        found = conn.execute(f"SELECT id, status, metadata FROM ledger WHERE id IN ({marks})",
                             chunk).fetchall()
        for rid, status, raw in found:
            if status not in _ledger.OPEN_STATUSES:
                continue
            line = standing[rid]
            try:
                meta = json.loads(raw or "{}")
            except ValueError:
                meta = {}
            meta = meta if isinstance(meta, dict) else {}
            renewed, reopened = str(meta.get("renewed_at") or ""), str(meta.get("reopened_at") or "")
            if reopened >= str(line.get("at")) and reopened >= renewed:
                sig = str(line.get("signal") or "")
                _note("reopen", rid, at=now, seen="1",
                      signal=sig if sig not in USER_SIGNALS else "")
            else:
                # new mail opened it, or the close never landed: the close
                # is ended and no signal is refused
                _note("renew", rid, at=now, seen="1")
            out.append(rid)
    return out


def unasked_closes(conn: sqlite3.Connection, *, since: str = "") -> list[dict]:
    """Every close made without a card (a close event of tier PROMOTED or
    QUIET) since `since`, newest first, read from the events: {"id",
    "signal", "tier", "at", "why", "now"}. In an owner process the list
    also holds each close that says it rests on the owner's own act and
    that his own record does not hold (`unrecorded`). `now` is "closed" while the
    close stands, "reopened" once the owner (or the assistant on his word)
    opened the row again, "new mail" when a new message on its thread did
    (a new ask: the close stood), "open" when the row is open for another
    reason. The one list of what Tacitus closed without asking; Not done
    on any of them is ledger.py update --status open (the close note's
    own reopen)."""
    conn.row_factory = sqlite3.Row
    try:
        evs = conn.execute("SELECT seq, ts, entry_id, kind, tier, signal, actor, note "
                           "FROM ledger_events WHERE ts >= ? ORDER BY seq", (since or "",)).fetchall()
    except sqlite3.OperationalError:
        return []
    closes: dict[str, dict] = {}
    for e in evs:
        eid, kind = e["entry_id"], e["kind"]
        if kind == "close":
            # The close's tier and signal as the owner's record holds them
            # (an owner process, a close the record decides for): the
            # event's own are fields the assistant account can write.
            held = recorded_near(eid, str(e["ts"]))
            tier_ = str(held.get("tier") or "") if held else e["tier"]
            if tier_ in AT_ONCE:
                closes[f"{eid}@{e['seq']}"] = {
                    "id": eid, "signal": str(held.get("signal") or "") if held else str(e["signal"] or ""),
                    "tier": tier_, "at": e["ts"],
                    "why": " ".join(str(e["note"] or "").split())[:200], "now": "closed"}
            elif unrecorded(eid, str(e["ts"]), str(e["signal"] or ""), str(e["actor"] or "")):
                closes[f"{eid}@{e['seq']}"] = {
                    "id": eid, "signal": str(e["signal"] or ""), "tier": e["tier"], "at": e["ts"],
                    "why": " ".join(str(e["note"] or "").split())[:200], "now": "closed",
                    "unrecorded": True}
            elif held is None and says_owner(str(e["signal"] or ""), str(e["actor"] or "")) \
                    and recorded_close(eid, str(e["ts"])) is False:
                # A close dated before the record on a row that was not
                # closed when it began: listed while the row is closed.
                closes[f"{eid}@{e['seq']}"] = {
                    "id": eid, "signal": str(e["signal"] or ""), "tier": e["tier"], "at": e["ts"],
                    "why": " ".join(str(e["note"] or "").split())[:200], "now": "closed",
                    "unrecorded": True, "dated_before": True}
        elif kind in ("reopen", "renew"):
            for rec in closes.values():
                if rec["id"] == eid and rec["now"] == "closed":
                    rec["now"] = "new mail" if is_renewal(kind, e["actor"]) else "reopened"
    status, closed_at = {}, {}
    ids = sorted({r["id"] for r in closes.values()})
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        for r in conn.execute("SELECT id, status, closed_at FROM ledger WHERE id IN "
                              f"({','.join('?' * len(chunk))})", chunk):
            status[r["id"]] = r["status"]
            closed_at[r["id"]] = str(r["closed_at"] or "")
    out = []
    for rec in closes.values():
        if rec["now"] == "closed" and status.get(rec["id"]) not in (None, "completed", "closed"):
            rec["now"] = "open"
        if rec.pop("dated_before", False) and (rec["now"] != "closed"
                                                or closed_at.get(rec["id"]) != str(rec["at"])):
            continue    # history from before the record, not the row's close now
        out.append(rec)
    out.sort(key=lambda r: (r["at"], r["id"]), reverse=True)
    return out


def mark_noted(conn: sqlite3.Connection, entry_id: str, at: str = "", *, actor: str = "",
               surface: str = "") -> bool:
    """Note that the user was told of this promoted close (ledger.patch:
    one `update` event)."""
    conn.row_factory = sqlite3.Row
    stamp = at or _now()
    told = []

    def noted(cb):
        if not isinstance(cb, dict) or cb.get("tier") not in AT_ONCE:
            return _ledger.DROP if cb is None else cb
        told.append(True)
        return {**cb, "noted": stamp}
    _ledger.patch(entry_id, meta={"closed_by": noted}, actor=actor, surface=surface, verb="noted",
                  touch=False, conn=conn)
    return bool(told)
