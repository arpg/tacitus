#!/usr/bin/env python3
"""The closure hill climb: whole signals move between closing and proposing
by the owner's record with them.

closure.py decides what one piece of evidence may do to one row: decisive
evidence closes, the rest proposes, and the owner settles a proposal with
one click. This module learns from those clicks which signals may move:

  promoted  a signal that proposes, whose proposals the owner confirmed:
            at least PROMOTE_MIN decisions, precision at or above
            PROMOTE_PRECISION over the last WINDOW, and none kept open in
            the last PROMOTE_CLEAN. Its proposals close at once instead
            (closure tier `promoted`), do-and-tell: the bot archives the
            mail and posts one line in the DM with a Not done button.
  quiet     a signal short of a promotion that is right about nine times
            in ten: at least QUIET_MIN decisions, precision at or above
            QUIET_PRECISION over the last WINDOW, at most one kept open in
            the last QUIET_CLEAN. Its proposals close at once on rows
            where a wrong close costs little (closure.high_stakes rows
            still get a card), listed with Not done like a promoted
            close. One reopen does not move it: it proposes again when
            its closes and proposals since it began fall under
            QUIET_FAIL_PRECISION or QUIET_FAIL_WRONG of the last
            QUIET_FAIL_LAST were wrong. A signal in SEEDED, and the
            `+renewed` key of one in SEEDED_RENEWED, starts quiet on its
            backtest, before the owner has a record with it (recorded()).
  demoted   a signal that closes at once whose closes the owner reopened:
            precision under DEMOTE_PRECISION over the last WINDOW, or a
            reopen in the last DEMOTE_REOPEN. A promoted signal goes back
            to proposing; a decisive one proposes until its proposals earn
            it back by the promotion test. A reopen moves the signal at
            once (demote_now); the nightly run keeps the numbers.

A decision (decisions()) is one verdict of the owner's on one signal,
read from `ledger_events`:

  confirm   a proposal the owner confirmed (the card, the web chat's Mark
            done, or the owner's word while the proposal stood); every
            signal on the proposal is credited.
  reject    a proposal the owner kept open (Not done on the card or the thread).
  close     a close at once: right once it stood SETTLE_DAYS, wrong when
            the owner reopened it. A new message on the row's thread after
            the close (a renewal, closure.note_renew) is a new ask, and the
            close stood.

A signal has one record per kind of row (closure.policy_key): its own
name on detector rows, `<signal>+task` on intake's other mail rows and
`<signal>+work` on rows the EA or the owner wrote. A reply in a thread
answers the mail that asked for it far more often than it finishes work
linked to that thread, so a wrong close on one kind never moves the other.

Each decision belongs to the population of rows it was made on. Rows where
the signal proposes by closure.tier hold its `proposal` decisions and, once
it is promoted, its `promoted` closes; rows where it closes hold its
`decisive` closes and, once it is demoted, its `demoted` proposals. A move
reads one population: promotion its proposals and promoted closes, the way
back from a demotion its decisive closes and demoted proposals, a demotion
the closes made at once since the state began.

Never in the loop (NEVER): the owner's word or click, a standing rule, a
duplicate, a detector sibling, a send that names the row (--ledger-id) and
the Send button's close of a reply row. A model signal is in the loop only
when an owner process makes it (LLM_LOOP). closure.hill_move never
promotes a resident's request, a row the owner kept open or a row that
waits on someone else.

The policy file holds each signal's state, the numbers that justified it
and the last changes. It steers owner processes (a promoted signal's
proposals close at once), so it is the owner's: <private_dir>/closure-policy.json
(0600), read and written only by owner processes (owner_trust). After each
change an owner process copies it to <EA_DIR>/state/closure-policy.json,
the resident's copy, which the resident reads for what it shows. The
resident can write its copy, so a resident process takes a demotion from it
(a signal proposes instead of closing) and never a promotion, and no owner
process reads it again once the owner's file exists.

The owner's file starts from the resident's copy: the first owner read
with no owner's file adopts it once (adopt()), bounded to what the hill
climb could have written from the owner's record in ledger_events. A
promotion stands only when the proposals known when it was made earn it by
the promotion test; the adoption makes no new promotion and keeps any move
the record makes toward proposing; a time after now is no time; `frozen`
stands only when no signal is promoted; the history is kept as already
told. A forged promotion is dropped, and the nightly run says so.

The nightly `closure_labels.py collect --report` runs update() after the
closure eval, and each change posts one plain line to the health channel.
closure.settle reads state(): no file, the switch off (`closure.hill_climb`
in ea-config.json, and in an owner process the owner's copy of it,
policy_switches.py) or an install without chat buttons (no Not done) reads
as no promotion; `freeze` keeps every state as it is. update, freeze, reset
and the at-once demotion of a reopen (demote_now) write in an owner process
only; a reopen a resident process records moves its signal at the next
nightly run, which reads it from the events.

    closure_policy.py show [--json]
    closure_policy.py update [--dry-run] [--no-post]
    closure_policy.py freeze [--off]
    closure_policy.py reset
    closure_policy.py backtest [--days 30] [--json]
    closure_policy.py hand <signal> quiet|ask|auto
    closure_policy.py progress [--signal <signal>]... [--json]

The owner's hand (set_hand) sets one signal by hand: `quiet` closes its
proposals without a card now, as if its record had earned it (high-stakes
rows still get a card, and the quiet fail rule still ends it), `ask` keeps
it proposing, `auto` gives it back to its record. `progress` says what a
signal still needs before it closes quietly, and how long that takes at
its recent rate; the watched signals (WATCHED) show it under `show`, and
their moves to closing without a card, or back, are told in the EA
channel.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sqlite3
import sys
import time
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    import closure as _closure
    import ledger as _ledger
    import owner_trust as _owner_trust
    import resident_io as _rio
except ModuleNotFoundError:  # imported as preprocessor.<mod>
    from preprocessor import closure as _closure
    from preprocessor import ledger as _ledger
    from preprocessor import owner_trust as _owner_trust
    from preprocessor import resident_io as _rio

POLICY_FILE = "closure-policy.json"
VERSION = 1

PROMOTE_MIN = 15
PROMOTE_PRECISION = 0.92
PROMOTE_CLEAN = 10
DEMOTE_PRECISION = 0.85
DEMOTE_REOPEN = 5
WINDOW = 30
# An at-once close the owner left alone this long stood.
SETTLE_DAYS = 2
# How far back the nightly run reads the events.
LOOKBACK_DAYS = 120
# How long a process keeps the file it read.
CACHE_S = 300
CHANGES_KEEP = 50
BACKTEST_DAYS = 30

# The quiet bar: the owner takes about one wrong close in ten, listed with
# Not done, for the cards it saves.
QUIET_MIN = 10
QUIET_PRECISION = 0.85
QUIET_CLEAN = 10
QUIET_FAIL_PRECISION = 0.80
QUIET_FAIL_LAST = 5
QUIET_FAIL_WRONG = 2

PROMOTED = _closure.PROMOTED
DEMOTED = _closure.DEMOTED
QUIET = _closure.QUIET
AT_ONCE = _closure.AT_ONCE
STATES = (PROMOTED, QUIET, DEMOTED)
# Signals that start quiet: each was right on at least 85 in 100 of the
# reopened rows of a backtest over the owner's own mail, so it asks
# nothing until its record here says otherwise.
SEEDED = _closure.RENEWAL_SIGNALS
# Evidence that closes a row at once, which only proposes on a row a new
# message reopened (closure.tier). Since the event log began the owner
# confirmed 43 of 48 such proposals for his reply and his archive, so
# their `+renewed` keys start quiet too. A reply where more than one
# person has written may leave one of them waiting: it asks until the
# owner's own answers earn it a move.
SEEDED_RENEWED = frozenset(_closure.REPLY_SIGNALS | _closure.ARCHIVE_SIGNALS
                           | _closure.MAIL_DONE_SIGNALS) - {_closure.SEVERAL_ASKED_REPLY}
# The owner's own acts and the bookkeeping that loses no obligation: they
# close, always, and the loop never reads them.
NEVER = frozenset(_closure.USER_SIGNALS | _closure.LINKED_SIGNALS
                  | _closure.STRUCTURAL_SIGNALS | {"user_confirmed", "send_reply_row"})
# Model signals an owner process makes. A resident lane's model (llm:chat,
# llm:<cron lane>) proposes, always.
LLM_LOOP = frozenset({"llm:whose-move", "llm:reconcile", "llm:reconcile-lapsed", "llm:reconcile-duplicate",
                      "llm:reconcile-no-ask", "llm:reconcile-elsewhere", "llm:housekeeping",
                      "llm:open-claims-audit", "llm:mail-tick"})
_SIGNAL_RE = re.compile(r"[a-z][a-z0-9_:+.-]{0,60}")
# The populations: rows where the signal proposes by closure.tier, and rows
# where it closes.
PROPOSING = ("proposal", PROMOTED, QUIET)
CLOSING = ("decisive", DEMOTED)

# The owner's hand on one signal (set_hand, `closure_policy.py hand`): QUIET
# closes its proposals without a card from now on, where a quiet close may
# happen (closure.hill_move: never a high-stakes row), before its record
# earns it; HAND_ASK keeps it proposing whatever its record says. A hand
# names a base signal and holds for each of its keys. A hand-set quiet
# signal still meets the quiet fail rule on the decisions made since the
# hand was set (_fails_quiet): when too many were kept open, the hand ends
# and the signal asks again, and the change says why. With no hand the
# record decides, as before.
HAND_ASK = "ask"
HANDS = (QUIET, HAND_ASK)
# The signals the owner waits on: `show` and `progress` say what each
# still needs before it closes quietly (progress()), and a move of one to
# closing without a card, or back to asking, is also told in the EA
# channel, not only in debug mode (_tell), in the words NAMES gives it.
WATCHED = ("llm:reconcile-elsewhere",)

# The most of an unnamed signal's own name a plain line repeats.
NAME_CHARS = 40
# Each kind of evidence in a person's words. A signal with no name here
# has the shape of a signal's name or reads "Other evidence" alone; with
# the shape it reads as the start of its own name, the marks taken out
# (name()). The ledger's events give the page its signals, and the
# assistant's account can write those, so no text of theirs reaches the
# page whole.
NAMES = {
    "llm:reconcile-elsewhere": "You answered it in another conversation",
    "llm:reconcile-no-ask": "The new mail asks nothing of you",
    "llm:whose-move": "The next step is someone else's",
    "quiet_week": "Nothing new came for a week",
    "llm:reconcile": "The nightly check of your list found it finished",
    "llm:reconcile-lapsed": "The nightly check found its date had passed",
    "llm:reconcile-duplicate": "It repeats another item",
    "llm:housekeeping": "An old item nothing has touched",
    "llm:open-claims-audit": "A check of what you said you would do found it finished",
    "llm:mail-tick": "New mail shows it is finished",
    "user_replied_outlook": "You replied from Outlook",
    "user_replied_gmail": "You replied from Gmail",
    "replied_to_new_ask": "You answered the new message",
    "replied_several_asked": "You replied, but more than one person had written",
    "user_archived": "You moved its mail out of your inbox",
    "replied_and_archived": "You replied and moved its mail out of your inbox",
    "replied_with_document": "You replied with a file",
    "reply_in_thread": "You wrote in its conversation",
    "user_wrote_in_thread": "You wrote to the people in its conversation",
    "handled_in_thread": "Your message in its conversation covers it",
    "inbound_ack:submission-ack": "A confirmation of your submission arrived",
    "meeting_response_sent": "You answered the invitation",
    "lapsed": "Its date passed",
    "calendar_event_match": "A matching meeting is on your calendar",
    "confirmation_email": "A confirmation arrived",
}
# The weeks progress() reads for a signal's rate of decisions.
RATE_WEEKS = 4


def _now_dt() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(ts) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# A signal's name on the rows that are not detector rows
# (closure.policy_key): one record, and one state, per kind of row.
RENEWED_SUFFIX = _closure.RENEWED_SUFFIX
ORIGIN_SUFFIXES = tuple(f"+{o}" for o in (_ledger.ORIGIN_MAIL_WORK, _ledger.ORIGIN_WORK))


def base_signal(key: str) -> str:
    """The signal a policy key names: the key less its kind of row."""
    s = str(key or "")
    if s.endswith(RENEWED_SUFFIX):
        s = s[:-len(RENEWED_SUFFIX)]
    for suffix in ORIGIN_SUFFIXES:
        if s.endswith(suffix):
            return s[:-len(suffix)]
    return s


def in_loop(signal: str) -> bool:
    """Whether the hill climb may move this signal (or policy key)."""
    s = base_signal(signal)
    if not s or s in NEVER or not _SIGNAL_RE.fullmatch(s):
        return False
    return s in LLM_LOOP if s.startswith("llm:") else True


# ── the decisions ─────────────────────────────────────────────────────

@dataclass(frozen=True)
class Decision:
    """One verdict of the owner's on one signal. `at` orders the
    decisions (the verdict for a proposal, the close for a close); `known`
    is when the verdict could be read (a close stands SETTLE_DAYS after it
    was made); `acted` is when the signal acted on the row (the first
    proposal, or the close): the backtest's clock."""
    signal: str
    track: str
    right: bool
    at: str
    known: str
    acted: str
    entry: str


def _evidence(raw) -> dict:
    try:
        ev = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return ev if isinstance(ev, dict) else {}


class _Book:
    """What the owner's own record lets the events earn. The events are
    the assistant account's to write, and a credit moves a signal toward
    closing without a card, so for a close or a confirm the record decides
    for, the events earn only what one line of the record holds: each
    close line is spent once, the close's signal and tier are the line's,
    and a proposal is credited only for the signals the line names
    (`credit`: the proposal as the owner process read it at the close)."""

    def __init__(self):
        self.used: list[dict] = []

    def line(self, entry_id: str, ts: str):
        """The record's unspent close line for the row near `ts` (now
        spent); False when the record decides and has none left; None
        where it does not decide: the event stands as it is."""
        try:
            line = _closure._record().close_near(entry_id, ts, skip=self.used)
        except Exception:
            return None
        if line:
            self.used.append(line)
        return line

    @staticmethod
    def allows(line, key: str) -> bool:
        return line is None or base_signal(key) in (line.get("credit") or ())


def _near(a: str, b: str, seconds: int = 5) -> bool:
    x, y = _parse(a), _parse(b)
    return x is not None and y is not None and abs((x - y).total_seconds()) <= seconds


def _refusals(out: list[Decision], since: str, plugin_ids: set) -> list[Decision]:
    """`out` with the wrong verdicts the owner's own record holds: a keep
    line is a wrong proposal for its signals, and a close line followed by
    a reopen line (not a renewal) is a wrong close. The reject and reopen
    events say the same, but an event taken out of the log would turn a
    signal the owner refused back toward closing without a card. A
    verdict the events already gave is not counted twice; a close the
    events left as right is made wrong."""
    rec = _closure._record()
    try:
        start, ids = rec.since(), rec.rows()
    except Exception:
        return out
    if not start:
        return out
    floor = max(start, since or "")
    at_once = (_closure.DECISIVE, *AT_ONCE)
    for rid in ids:
        if rid in plugin_ids:
            continue
        close = None
        for line in rec.lines(rid):
            kind, at = line.get("k"), str(line.get("at") or "")
            if kind == "close":
                close = line
            elif kind == "renew":
                close = None
            elif kind == "keep" and at >= floor:
                for s in line.get("signals") or []:
                    if not isinstance(s, str) or not in_loop(s):
                        continue
                    if any(d.entry == rid and not d.right and base_signal(d.signal) == s
                           and _near(d.at, at) for d in out):
                        continue
                    out.append(Decision(_closure.policy_key(s, rid), "proposal", False, at, at, at, rid))
            elif kind == "reopen":
                was, close = close, None
                if was is None or at < floor or _closure.is_renewal("reopen", line.get("actor")):
                    continue
                sig, tier = str(was.get("signal") or ""), str(was.get("tier") or "")
                if not in_loop(sig) or tier not in at_once:
                    continue
                shut = str(was.get("at") or "")
                same = [d for d in out if d.entry == rid and d.acted == shut
                        and base_signal(d.signal) == sig and d.track != "proposal"]
                if any(not d.right for d in same):
                    continue
                track = tier if tier in AT_ONCE else "decisive"
                key = str(was.get("key") or "") or _closure.policy_key(sig, rid)
                for d in same:
                    out.remove(d)
                    key, track = d.signal, d.track
                out.append(Decision(key, track, False, at, at, shut, rid))
    out.sort(key=lambda d: (d.at, d.entry))
    return out


def _credit_key(signal: str) -> str:
    return signal[:-len(RENEWED_SUFFIX)] if signal.endswith(RENEWED_SUFFIX) else signal


def _capped(conn, out: list[Decision], plugin_ids: set) -> list[Decision]:
    """`out` less the credit from before the owner's record began that the
    signal had not earned when it began. The record cannot check an older
    event, so the first owner read counts each signal's right decisions
    from before it and writes the counts down once
    (decision_record.freeze); from then on no signal is credited with more
    old decisions than that, whatever the events say."""
    rec = _closure._record()
    try:
        start = rec.since()
    except Exception:
        start = ""
    if not start:
        return out
    cap = rec.frozen_credit()
    if cap is None:
        began = _parse(start) or _now_dt()
        every = decisions(conn, since=_iso(began - timedelta(days=LOOKBACK_DAYS + SETTLE_DAYS)),
                          now=_now_dt() + timedelta(days=SETTLE_DAYS + 1), plugin_ids=plugin_ids,
                          _cap=False)
        cap = {}
        for d in every:
            if d.right and d.at < start:
                cap[_credit_key(d.signal)] = cap.get(_credit_key(d.signal), 0) + 1
        rec.freeze(cap)
    used: dict[str, int] = {}
    kept = []
    for d in out:
        if d.right and d.at < start:
            key = _credit_key(d.signal)
            used[key] = used.get(key, 0) + 1
            if used[key] > int(cap.get(key, 0)):
                continue
        kept.append(d)
    return kept


def decisions(conn: sqlite3.Connection, *, since: str = "", now: datetime | None = None,
              plugin_ids: set | None = None, _cap: bool = True) -> list[Decision]:
    """Every decision the events since `since` hold, oldest first. A close
    made less than SETTLE_DAYS before `now` with no reopen has no verdict
    yet and is left out. Rows of a plugin are left out. In an owner
    process a confirm or a close from after the owner's own record began
    is credited only for what one line of that record holds (_Book), the
    refusals the record holds count whatever the events say (_refusals),
    and credit from before it is capped at what stood then (_capped)."""
    now = now or _now_dt()
    conn.row_factory = sqlite3.Row
    if plugin_ids is None:
        plugin_ids = {r[0] for r in conn.execute(
            "SELECT id FROM ledger WHERE source LIKE 'plugin:%'")}
    try:
        evs = conn.execute("SELECT seq, ts, entry_id, kind, tier, signal, actor, evidence "
                           "FROM ledger_events WHERE ts >= ? ORDER BY seq",
                           (since or "",)).fetchall()
    except sqlite3.OperationalError:
        return []
    proposals: dict[str, dict[str, tuple[str, str]]] = {}
    closes: dict[str, tuple[str, str, str]] = {}
    # Rows a new message reopened that the owner has not judged since:
    # their decisions belong to the `+renewed` keys (closure.is_renewed).
    # A row he kept open stays out of them, as closure.is_renewed has it.
    renewed: set[str] = set()
    kept: set[str] = set()
    out: list[Decision] = []
    book = _Book()
    for e in evs:
        eid, kind, raw, ts = e["entry_id"], e["kind"], str(e["signal"] or ""), str(e["ts"])
        if eid in plugin_ids:
            continue
        # Each decision is filed under the signal's key for this row's
        # kind; the owner's own signals keep their names (never in the loop).
        again = eid in renewed and eid not in kept
        sig = _closure.policy_key(raw, eid, renewed=again) if in_loop(raw) else raw
        if kind == "propose":
            if in_loop(sig):
                track = DEMOTED if e["tier"] == DEMOTED else "proposal"
                proposals.setdefault(eid, {}).setdefault(sig, (track, ts))
        elif kind in ("confirm", "reject"):
            right = kind == "confirm"
            held = proposals.pop(eid, {})
            line = book.line(eid, ts) if right else None
            if line is False:
                continue
            named = _evidence(e["evidence"]).get("signals") if not right else None
            also = {_closure.policy_key(x, eid, renewed=again) for x in (named or [raw])
                    if isinstance(x, str) and in_loop(x)}
            if not right:
                renewed.discard(eid)
                kept.add(eid)
            for s in set(held) | also:
                if in_loop(s) and book.allows(line, s):
                    track, first = held.get(s, ("proposal", ts))
                    out.append(Decision(s, track, right, ts, ts, first, eid))
        elif kind == "close":
            renewed.discard(eid)
            held = proposals.pop(eid, {})
            line = book.line(eid, ts)
            if line is False:
                continue
            tier = e["tier"]
            if line:
                # which signal closed the row, and how, as the record has it
                raw, tier = str(line.get("signal") or ""), str(line.get("tier") or "")
                sig = _closure.policy_key(raw, eid, renewed=again) if in_loop(raw) else raw
            if sig in _closure.USER_SIGNALS:
                # The owner closed the row in words while it looked done:
                # the proposal was right.
                for s, (track, first) in held.items():
                    if book.allows(line, s):
                        out.append(Decision(s, track, True, ts, ts, first, eid))
            elif in_loop(sig) and tier in (_closure.DECISIVE, *AT_ONCE):
                closes[eid] = (sig, tier if tier in AT_ONCE else "decisive", ts)
        elif kind in ("reopen", "renew"):
            if _closure.is_renewal(kind, e["actor"]):
                renewed.add(eid)
            else:
                renewed.discard(eid)
                kept.add(eid)
            pending = closes.pop(eid, None)
            if pending is None:
                continue
            s, track, at = pending
            if _closure.is_renewal(kind, e["actor"]):
                out.append(Decision(s, track, True, at, ts, at, eid))
            else:
                out.append(Decision(s, track, False, ts, ts, at, eid))
    cutoff = now - timedelta(days=SETTLE_DAYS)
    for eid, (s, track, at) in closes.items():
        dt = _parse(at)
        if dt is not None and dt <= cutoff:
            out.append(Decision(s, track, True, at, _iso(dt + timedelta(days=SETTLE_DAYS)), at, eid))
    out.sort(key=lambda d: (d.at, d.entry))
    out = _refusals(out, since or "", plugin_ids)
    return _capped(conn, out, plugin_ids) if _cap else out


# ── the moves ─────────────────────────────────────────────────────────

def _numbers(ds: list[Decision]) -> dict:
    last = ds[-WINDOW:]
    n = len(last)
    right = sum(1 for d in last if d.right)
    return {"n": n, "right": right, "precision": round(right / n, 3) if n else None,
            "wrong_last": sum(1 for d in last[-PROMOTE_CLEAN:] if not d.right)}


def _earns(ds: list[Decision]) -> bool:
    last = ds[-WINDOW:]
    if len(last) < PROMOTE_MIN:
        return False
    p = sum(1 for d in last if d.right) / len(last)
    return p >= PROMOTE_PRECISION and all(d.right for d in last[-PROMOTE_CLEAN:])


def _fails(ds: list[Decision]) -> bool:
    last = ds[-WINDOW:]
    if not last:
        return False
    p = sum(1 for d in last if d.right) / len(last)
    return p < DEMOTE_PRECISION or any(not d.right for d in last[-DEMOTE_REOPEN:])


def _earns_quiet(ds: list[Decision]) -> bool:
    last = ds[-WINDOW:]
    if len(last) < QUIET_MIN:
        return False
    p = sum(1 for d in last if d.right) / len(last)
    return p >= QUIET_PRECISION and sum(1 for d in last[-QUIET_CLEAN:] if not d.right) <= 1


def _fails_quiet(ds: list[Decision]) -> bool:
    last = ds[-WINDOW:]
    if sum(1 for d in last[-QUIET_FAIL_LAST:] if not d.right) >= QUIET_FAIL_WRONG:
        return True
    return (len(last) >= QUIET_FAIL_LAST
            and sum(1 for d in last if d.right) / len(last) < QUIET_FAIL_PRECISION)


def seeded(signal: str) -> bool:
    """Whether this signal (or policy key) starts quiet."""
    base = base_signal(signal)
    if not in_loop(base):
        return False
    return base in SEEDED or (str(signal).endswith(RENEWED_SUFFIX) and base in SEEDED_RENEWED)


def _say(n: dict, what: str) -> str:
    if not n.get("n"):
        return f"no {what} yet"
    return f"{n['right']} of {n['n']} {what} right"


def judge(ds: list[Decision], prev: dict | None, now: str, *, seed: bool = False) -> dict:
    """The signal's next state from its decisions (oldest first) and its
    previous record ({"state", "since"}). Returns {"state", "since",
    "why", "numbers"}; the state is "" when the signal does what
    closure.tier says. `seed`: a signal with no record yet starts quiet."""
    prev = prev or {}
    state = prev.get("state") if prev.get("state") in STATES else ""
    since = str(prev.get("since") or "")
    pop = {k: [d for d in ds if d.track in k] for k in (PROPOSING, CLOSING)}
    after = [d for d in ds if d.at > since] if since else list(ds)
    numbers = {"proposing": _numbers(pop[PROPOSING]), "closing": _numbers(pop[CLOSING]),
               "at_once": _numbers([d for d in after if d.track in ("decisive", *AT_ONCE)])}
    keep = {"state": state, "since": since, "numbers": numbers,
            "why": str(prev.get("why") or "")}

    def move(to: str, why: str) -> dict:
        return {"state": to, "since": now, "numbers": numbers, "why": why}
    if state == DEMOTED:
        if _earns(pop[CLOSING]):
            return move("", _say(numbers["closing"], "decisions") + "; it closes at once again")
        return keep
    decisive_after = [d for d in after if d.track == "decisive"]
    if _fails(decisive_after):
        return move(DEMOTED, _say(_numbers(decisive_after), "closes")
                    + "; a close was reopened, so it proposes now")
    if state == PROMOTED:
        promoted_after = [d for d in after if d.track == PROMOTED]
        if _fails(promoted_after):
            if _earns_quiet(pop[PROPOSING]):
                return move(QUIET, _say(numbers["proposing"], "decisions")
                            + "; a close was reopened, so it closes quietly and asks on "
                              "high-stakes rows")
            return move("", _say(_numbers(promoted_after), "closes")
                        + "; a close was reopened, so it proposes again")
        return keep
    asked = [d for d in pop[PROPOSING] if d.track != QUIET]
    if any(d.track == "proposal" for d in asked) and _earns(asked):
        return move(PROMOTED, _say(_numbers(asked), "proposals")
                    + f"; none kept open in the last {PROMOTE_CLEAN}")
    if state == QUIET:
        quiet_after = [d for d in after if d.track in PROPOSING]
        if _fails_quiet(quiet_after):
            return move("", _say(_numbers(quiet_after), "decisions")
                        + "; too many were kept open, so it proposes again")
        return keep
    if _earns_quiet(pop[PROPOSING]):
        return move(QUIET, _say(numbers["proposing"], "decisions")
                    + f"; at most one kept open in the last {QUIET_CLEAN}")
    if seed and not since:
        if _fails_quiet(pop[PROPOSING]):
            return move("", _say(numbers["proposing"], "decisions")
                        + "; its first closes were kept open, so it does not start quiet")
        return move(QUIET, "it starts quiet: its backtest was right at least 85 times in 100")
    return keep


def step(policy: dict, ds: list[Decision], now: str) -> tuple[dict, list[dict]]:
    """The policy after one nightly run over the decisions known at `now`:
    (the new signals block, the changes). A frozen policy keeps every
    state and records the numbers only."""
    by: dict[str, list[Decision]] = defaultdict(list)
    for d in ds:
        by[d.signal].append(d)
    old = policy.get("signals") if isinstance(policy.get("signals"), dict) else {}
    frozen = bool(policy.get("frozen"))
    out: dict[str, dict] = {}
    changes: list[dict] = []
    for sig in sorted(set(by) | {s for s in old if in_loop(s)}):
        prev = old.get(sig) if isinstance(old.get(sig), dict) else {}
        rec = judge(by.get(sig, []), prev, now,
                    seed=seeded(sig) and not policy.get("unseeded"))
        if frozen and rec["state"] != (prev.get("state") or ""):
            rec = {**rec, "state": prev.get("state") or "", "since": prev.get("since") or "",
                   "why": prev.get("why") or ""}
        if rec["state"] != (prev.get("state") or ""):
            changes.append({"at": now, "signal": sig, "from": prev.get("state") or "",
                            "to": rec["state"], "why": rec["why"]})
        out[sig] = rec
    return out, changes


# ── the file ──────────────────────────────────────────────────────────

def _default_is_owner() -> bool:
    return _owner_trust.is_owner_process()


# A seam for tests: whether this process is the install's owner.
_is_owner = _default_is_owner


def _owner() -> bool:
    try:
        return bool(_is_owner())
    except Exception:
        return False


_WARNED: set[str] = set()


def _warn(msg: str) -> None:
    if msg not in _WARNED:
        _WARNED.add(msg)
        print(f"closure_policy: {msg}", file=sys.stderr)


def _state_dir() -> Path:
    return Path(os.environ.get("EA_DIR", str(Path.home() / ".ea"))) / "state"


def mirror_path() -> Path:
    """The resident's copy, which the owner writes after each change."""
    return _state_dir() / POLICY_FILE


def owner_path() -> Path:
    """The owner's file, the one owner processes trust."""
    return _owner_trust.private_dir() / POLICY_FILE


def policy_path() -> Path:
    """The file this process reads: the owner's in an owner process, the
    resident's copy in any other."""
    return owner_path() if _owner() else mirror_path()


def ledger_path() -> Path:
    """The ledger this process's EA_DIR names (ledger.DB_PATH at call time)."""
    return _state_dir() / _ledger.DB_PATH.name


_CACHE: dict = {"at": -1e18, "path": "", "data": {}, "on": True, "buttons": True,
                "owner": False}


def _clean(data) -> dict:
    """The policy as the readers take it: a dict whose signals block holds
    only loop signals with a known state, and whose hand block holds only
    base loop signals with a known hand."""
    if not isinstance(data, dict):
        return {}
    sigs = data.get("signals") if isinstance(data.get("signals"), dict) else {}
    data = dict(data)
    data["signals"] = {s: r for s, r in sigs.items()
                       if in_loop(s) and isinstance(r, dict) and r.get("state", "") in ("",) + STATES}
    hand = data.get("hand") if isinstance(data.get("hand"), dict) else {}
    data["hand"] = {s: {"to": r["to"], "at": str(r.get("at") or "")} for s, r in hand.items()
                    if in_loop(s) and base_signal(s) == s and isinstance(r, dict) and r.get("to") in HANDS}
    if not isinstance(data.get("changes"), list):
        data["changes"] = []
    return data


def hand_of(data: dict, signal: str) -> str:
    """The owner's hand on this signal (or policy key) in `data`: QUIET,
    HAND_ASK or ""."""
    rec = ((data or {}).get("hand") or {}).get(base_signal(signal))
    return str(rec.get("to") or "") if isinstance(rec, dict) else ""


def _read_mirror(path: Path | None = None) -> dict:
    try:
        text = _rio.read_text(path or mirror_path())
        return _clean(json.loads(text)) if text else {}
    except (ValueError, TypeError):
        return {}


def load(path: Path | None = None) -> dict:
    """The policy this process goes by, or {} when there is none. An owner
    process reads the owner's file (adopting the resident's copy once when
    there is none, adopt()); a file that fails the owner checks or does not
    parse reads as {}, so nothing is promoted. Any other process reads the
    resident's copy with the resident's access; `path` names another file
    read that way."""
    if path is not None:
        return _read_mirror(path)
    if not _owner():
        return _read_mirror()
    try:
        raw = _owner_trust.read_owner_file(owner_path())
    except FileNotFoundError:
        return adopt()
    except (_owner_trust.OwnerTrustError, OSError) as e:
        _warn(f"{owner_path()} refused, so nothing is promoted: {e}")
        return {}
    try:
        return _clean(json.loads(raw.decode("utf-8", errors="replace")))
    except ValueError as e:
        _warn(f"{owner_path()} is not valid JSON, so nothing is promoted: {e}")
        return {}


# ── adopting the resident's copy ──────────────────────────────────────

# How far toward proposing each state is: an adoption keeps a move the
# record makes only in this direction.
_RANK = {PROMOTED: 0, QUIET: 1, "": 2, DEMOTED: 3}


def _stamp(value, now: datetime) -> str:
    """An ISO time no later than `now`, or "" for anything else."""
    dt = _parse(value) if isinstance(value, str) else None
    return _iso(dt) if dt is not None and dt <= now else ""


def _text(value, limit: int = 300) -> str:
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def bounded(raw, ds: list[Decision], now: datetime) -> dict:
    """The resident's copy as an owner process may adopt it: only what the
    hill climb could have written from the owner's record `ds` (decisions(),
    oldest first). Per signal (loop signals with a known state only):

      - a promotion stands when the proposals known by its `since` earn it
        by the promotion test (judge()); else the signal is back to what
        closure.tier says, and a change says why;
      - judge() then reads the record as the nightly run would, and the
        adoption takes its move only toward proposing: it never promotes,
        and never lets a demoted signal close at once again;
      - a time after `now`, or no time, is `now`; the numbers are the
        record's, not the file's; `why` is plain text, trimmed.

    `frozen` stands only when no signal is promoted (a freeze would keep a
    promotion past every reopen). A hand keeps only HAND_ASK (toward
    proposing): a quiet hand is the owner's to set in his own file. The
    history keeps the well-formed changes, marked as already told;
    `updated_at` and `renewals_repaired` keep a time no later than `now`."""
    stamp = _iso(now)
    data = _clean(raw)
    by: dict[str, list[Decision]] = defaultdict(list)
    for d in ds:
        if d.known <= stamp:
            by[d.signal].append(d)
    signals: dict[str, dict] = {}
    changes: list[dict] = []
    for sig, rec in sorted(data.get("signals", {}).items()):
        claimed = rec.get("state") or ""
        since = _stamp(rec.get("since"), now)
        why = _text(rec.get("why"))
        sds = by.get(sig, [])
        st = claimed
        if st == PROMOTED:
            pre = [d for d in sds if d.track in PROPOSING and since and d.known <= since]
            if not (any(d.track == "proposal" for d in pre) and _earns(pre)):
                st, since, why = "", stamp, "the owner's record does not hold this promotion"
        elif st == QUIET and not seeded(sig):
            pre = [d for d in sds if d.track in PROPOSING and since and d.known <= since]
            if not _earns_quiet(pre):
                st, since, why = "", stamp, "the owner's record does not hold this quiet state"
        since = since or stamp
        judged = judge(sds, {"state": st, "since": since, "why": why}, stamp)
        out = judged if _RANK[judged["state"]] > _RANK[st] else \
            {**judged, "state": st, "since": since, "why": why}
        if out["state"] != claimed:
            changes.append({"at": stamp, "signal": sig, "from": claimed, "to": out["state"],
                            "why": out["why"], "posted": False})
        signals[sig] = out
    told = []
    for c in data.get("changes") or []:
        if not isinstance(c, dict):
            continue
        sig, fr, to = c.get("signal"), c.get("from") or "", c.get("to") or ""
        at = _stamp(c.get("at"), now)
        if isinstance(sig, str) and in_loop(sig) and fr in _RANK and to in _RANK and at:
            told.append({"at": at, "signal": sig, "from": fr, "to": to,
                         "why": _text(c.get("why")), "posted": True})
    return {"version": VERSION,
            "frozen": bool(data.get("frozen"))
            and not any(r["state"] in AT_ONCE for r in signals.values()),
            "signals": signals, "changes": (told + changes)[-CHANGES_KEEP:],
            "updated_at": _stamp(data.get("updated_at"), now),
            "renewals_repaired": _stamp(data.get("renewals_repaired"), now),
            "hand": {s: {"to": h["to"], "at": _stamp(h.get("at"), now) or stamp}
                     for s, h in (data.get("hand") or {}).items() if h.get("to") == HAND_ASK},
            "thresholds": thresholds(), "adopted_at": stamp}


def adopt(*, write: bool = True, now: datetime | None = None) -> dict:
    """The owner's file made from the resident's copy, once: an owner
    process with no owner's file. The copy is bounded (bounded()) by the
    owner's record in the ledger; a ledger that does not read leaves no
    promotion standing. With `write`, the result becomes the owner's file
    unless another owner process made one first, and that file is the
    answer then. {} when the resident has no copy (the nightly run writes
    the first file). The resident's copy itself is left as it is."""
    text = _rio.read_text(mirror_path())
    try:
        raw = json.loads(text) if text else None
    except ValueError:
        raw = None
    if not isinstance(raw, dict):
        return {}
    now = now or _now_dt()
    try:
        conn = _ledger.guarded_connect(ledger_path(), read_only=True)
        try:
            ds = decisions(conn, since=_iso(now - timedelta(days=LOOKBACK_DAYS)), now=now)
        finally:
            conn.close()
    except Exception as e:
        _warn(f"the ledger did not read, so the adopted copy keeps no promotion: {e}")
        ds = []
    data = bounded(raw, ds, now)
    if not write:
        return data
    try:
        _owner_trust.update_owner_file(owner_path(),
                                       lambda old: None if old.strip() else _render(data))
        return _clean(json.loads(_owner_trust.read_owner_file(owner_path())))
    except (_owner_trust.OwnerTrustError, OSError, ValueError) as e:
        _warn(f"{owner_path()} was not written, so nothing is promoted: {e}")
        return {}


def _cached() -> dict:
    """The file, the switch and the buttons, read once per CACHE_S."""
    p = str(policy_path())
    now = time.monotonic()
    if _CACHE["path"] != p or now - _CACHE["at"] > CACHE_S:
        _CACHE.update(at=now, path=p, on=enabled(), buttons=_buttons(), owner=_owner(),
                      data=load())
    return _CACHE


def forget() -> None:
    """Drop the cached file (tests; a write in this process)."""
    _CACHE.update(at=-1e18, path="", data={})


def enabled() -> bool:
    """The switch: `closure.hill_climb` in ea-config.json (and, in an owner
    process, the owner's copy of it, policy_switches.py); only a literal
    false turns it off."""
    try:
        try:
            import ea_config
        except ModuleNotFoundError:  # imported as preprocessor.<mod>
            from preprocessor import ea_config
        return ea_config.closure_hill_climb_enabled()
    except Exception:
        return True


def _buttons() -> bool:
    """Whether the install has chat buttons, so a promoted close's note
    carries its Not done."""
    try:
        try:
            import ea_config
        except ModuleNotFoundError:  # imported as preprocessor.<mod>
            from preprocessor import ea_config
        return bool(ea_config.profile_features().get("buttons", True))
    except Exception:
        return True


def recorded(signal: str, data: dict | None = None, fresh: tuple[bool, bool] | None = None) -> str:
    """PROMOTED, DEMOTED or "" as the file this process reads records it
    for this signal, with the switch, the owner's hand and the buttons
    applied: what the closure report shows. A quiet hand makes a signal
    that asks quiet (a promoted or demoted one keeps its state); an ask
    hand makes one that closes at once ask. `data` is a policy the caller
    read itself (load()); with it the cached file is not consulted. `fresh`
    is the switch and the buttons as the caller read them (enabled(),
    _buttons()); with it the cache is not consulted for them either."""
    if not in_loop(signal):
        return ""
    if fresh is not None:
        got = {"on": fresh[0], "buttons": fresh[1], "data": data or {}}
    else:
        got = _cached()
    if not got["on"]:
        return ""
    policy = got["data"] if data is None else data
    rec = (policy.get("signals") or {}).get(signal)
    if not isinstance(rec, dict):
        # No record yet: a seeded signal starts quiet once the hill climb
        # has a file (the nightly run records it with its first decision),
        # unless the policy is frozen or was reset.
        rec = ({"state": QUIET} if policy and seeded(signal)
               and not policy.get("frozen") and not policy.get("unseeded") else {})
    st = rec.get("state") or ""
    hand = hand_of(policy, signal)
    if hand == HAND_ASK and st in AT_ONCE:
        st = ""
    elif hand == QUIET and st == "":
        st = QUIET
    if st in AT_ONCE and not got["buttons"]:
        return ""
    return st if st in STATES else ""


def state(signal: str) -> str:
    """PROMOTED, DEMOTED or "" for this signal now (closure.hill_move). A
    promotion holds only in an owner process: any other reads the
    resident's copy, which the resident can write."""
    st = recorded(signal)
    if st in AT_ONCE and not _CACHE["owner"]:
        return ""
    return st


def _render(data: dict) -> str:
    return json.dumps(data, indent=1, sort_keys=True) + "\n"


# Why a write in a process that is not the owner's does nothing.
NOT_OWNER = "only the part of Tacitus that runs as you changes the closure policy"


def _write(fn) -> bool:
    """Read-modify-write the owner's file under its lock (an owner process
    only; False in any other); fn(old policy) returns the new one. The
    resident's copy then gets the new text, with the resident's access."""
    if not _owner():
        return False
    load()  # the resident's copy is adopted first when there is no owner's file
    text: list[str] = []

    def apply(old: str) -> str:
        try:
            cur = _clean(json.loads(old)) if old.strip() else {}
        except ValueError:
            cur = {}
        text.append(_render(fn(cur)))
        return text[-1]
    try:
        ok = _owner_trust.update_owner_file(owner_path(), apply)
    except (_owner_trust.OwnerTrustError, OSError) as e:
        _warn(f"{owner_path()} was not written: {e}")
        ok = False
    if ok and text and not _rio.replace_text(mirror_path(), text[-1], 0o664):
        _warn(f"the resident's copy {mirror_path()} was not refreshed")
    forget()
    return ok


def _base(data: dict) -> dict:
    out = {"version": VERSION, "frozen": bool(data.get("frozen")),
           "signals": data.get("signals") or {}, "changes": data.get("changes") or [],
           "updated_at": data.get("updated_at") or "",
           "renewals_repaired": data.get("renewals_repaired") or "",
           "hand": dict(data.get("hand") or {}),
           "thresholds": thresholds()}
    for key in ("adopted_at", "unseeded"):
        if data.get(key):
            out[key] = data[key]
    return out


def thresholds() -> dict:
    return {"promote_min": PROMOTE_MIN, "promote_precision": PROMOTE_PRECISION,
            "promote_clean": PROMOTE_CLEAN, "demote_precision": DEMOTE_PRECISION,
            "demote_reopen": DEMOTE_REOPEN, "window": WINDOW, "settle_days": SETTLE_DAYS,
            "quiet_min": QUIET_MIN, "quiet_precision": QUIET_PRECISION,
            "quiet_fail_precision": QUIET_FAIL_PRECISION}


def demote_now(signal: str, how: str, *, entry_id: str = "") -> bool:
    """The owner reopened a close made at once: the signal proposes from
    now (a promoted one again, a decisive one until it earns its way
    back). The nightly run posts the change. False when nothing moved.
    With no policy file yet the hill climb has not started, and the nightly
    run reads the reopen from the events."""
    if not in_loop(signal) or not enabled() or how not in (_closure.DECISIVE, *AT_ONCE):
        return False
    if not load():
        return False
    now = _iso(_now_dt())
    moved: list[bool] = []

    def fn(cur: dict) -> dict:
        data = _base(cur)
        if data["frozen"]:
            return data
        rec = dict(data["signals"].get(signal) or {})
        old = rec.get("state") or ""
        if old == QUIET:
            return data  # one reopen is in the rate the owner accepted; the nightly run counts
        new = "" if old == PROMOTED else (DEMOTED if old == "" and how == _closure.DECISIVE
                                          else old)
        if new == old:
            return data
        why = "the owner reopened a close it made, so it proposes " + (
            "again" if old == PROMOTED else "now")
        rec.update(state=new, since=now, why=why)
        data["signals"][signal] = rec
        data["changes"] = (data["changes"] + [{"at": now, "signal": signal, "from": old,
                                               "to": new, "why": why, "posted": False}]
                           )[-CHANGES_KEEP:]
        moved.append(True)
        return data
    _write(fn)
    return bool(moved)


_ORIGIN_WORDS = {"+" + _ledger.ORIGIN_MAIL_WORK: "on mail that asks for work",
                 "+" + _ledger.ORIGIN_WORK: "on rows Tacitus tracks"}


def name(signal: str) -> str:
    """A signal (or policy key) in the owner's words."""
    base = base_signal(signal)
    known = NAMES.get(base)
    if known:
        return known
    if not _SIGNAL_RE.fullmatch(base):
        return "Other evidence"
    words = " ".join(base.replace("llm:", "").replace(":", " ").replace("_", " ").replace("-", " ").split())
    words = words[:NAME_CHARS].strip()
    return f"Other evidence ({words})" if words else "Other evidence"


def label(key: str) -> str:
    """A policy key in words: the signal, and the kind of row when it is
    not a detector row."""
    s = str(key or "")
    again = s.endswith(RENEWED_SUFFIX)
    if again:
        s = s[:-len(RENEWED_SUFFIX)]
    kinds = [words for suffix, words in _ORIGIN_WORDS.items() if s.endswith(suffix)]
    for suffix in _ORIGIN_WORDS:
        if s.endswith(suffix):
            s = s[:-len(suffix)]
    if again:
        kinds.append("after a new message reopened the row")
    return f"{s} ({', '.join(kinds)})" if kinds else s


def _health_line(ch: dict) -> str:
    sig, to = label(ch.get("signal")), ch.get("to") or ""
    if to == PROMOTED:
        head = f"Closure policy: {sig} now closes at once. You get a note with a Not done button."
    elif to == QUIET:
        head = (f"Closure policy: {sig} now closes without a card, but for high-stakes rows. "
                "Each close is listed with Not done.")
    elif to == DEMOTED:
        head = f"Closure policy: {sig} now proposes. You confirm each one on a card."
    elif ch.get("from") in AT_ONCE:
        head = f"Closure policy: {sig} proposes again. You confirm each one on a card."
    else:
        head = f"Closure policy: {sig} closes at once again."
    why = str(ch.get("why") or "").rstrip(".")
    return f"{head} Why: {why}." if why else head


def _post(lines: list[str]) -> bool:
    """The night's signal changes: a diagnostic, posted only in debug mode
    (chat_notify, Debug mode); a change counts as posted either way."""
    return _send(lines, told=False)


def _send(lines: list[str], *, told: bool) -> bool:
    """One post: the health channel's diagnostic, or with `told` a watched
    signal's move for the owner himself, in his EA channel whatever the
    debug mode (_tell)."""
    try:
        try:
            import chat_notify
        except ModuleNotFoundError:  # imported as preprocessor.<mod>
            from preprocessor import chat_notify
        key = "ea-assistant" if told else chat_notify.health_channel_key()
        return bool(chat_notify.post(key, "\n".join(lines), diagnostic=not told,
                                     light="" if told else "closure-signals"))
    except Exception as e:
        print(f"closure_policy: the {'owner' if told else 'health'} post failed: {e}", file=sys.stderr)
        return False


def update(*, db_path: Path | None = None, now: datetime | None = None, post: bool = True,
           dry_run: bool = False) -> dict:
    """The nightly run: read the decisions, move the signals, write the
    file, post each change not posted yet (a reopen's demote_now too) to
    the health channel. Rows that intake renewed before note_renew get
    their vetoes repaired once (closure.repair_renewals). Only an owner
    process runs it (a dry run anywhere)."""
    if not dry_run and not _owner():
        return {"skipped": NOT_OWNER}
    if not enabled():
        return {"skipped": "closure.hill_climb is off"}
    now = now or _now_dt()
    stamp = _iso(now)
    path = Path(db_path or ledger_path())
    if not path.exists():
        return {"skipped": "no ledger"}
    conn = _ledger.guarded_connect(path, read_only=True)
    try:
        ds = decisions(conn, since=_iso(now - timedelta(days=LOOKBACK_DAYS)), now=now)
    finally:
        conn.close()
    known = [d for d in ds if d.known <= stamp]
    result: dict = {"decisions": len(known)}

    def fn(cur: dict) -> dict:
        data = _base(cur)
        signals, changes = step(data, known, stamp)
        data["hand"], ended = _hand_step(data["hand"], known, stamp)
        changes = changes + ended
        data["signals"] = signals
        data["changes"] = (data["changes"] + [{**c, "posted": False} for c in changes]
                           )[-CHANGES_KEEP:]
        data["updated_at"] = stamp
        result["changes"] = changes
        result["signals"] = {s: r["state"] for s, r in signals.items() if r["state"]}
        return data
    if dry_run:
        fn(adopt(write=False, now=now) if _owner() and not owner_path().exists() else load())
        return result
    if not load().get("renewals_repaired"):
        conn = _ledger.guarded_connect(path)
        try:
            fixed = _closure.repair_renewals(conn)
            conn.commit()
        finally:
            conn.close()
        result["renewals_repaired"] = len(fixed)
    _write(lambda cur: {**fn(cur), "renewals_repaired": cur.get("renewals_repaired") or stamp})
    if result.get("changes") is None:
        result["changes"] = []
    pending = [c for c in load().get("changes") or [] if not c.get("posted")]
    if pending and post:
        if _post([_health_line(c) for c in pending]):
            keys = {(c.get("at"), c.get("signal"), c.get("to")) for c in pending}

            def mark(cur: dict) -> dict:
                data = _base(cur)
                for c in data["changes"]:
                    if (c.get("at"), c.get("signal"), c.get("to")) in keys:
                        c["posted"] = True
                return data
            _write(mark)
            result["posted"] = len(pending)
    tell = [c for c in load().get("changes") or [] if _told_change(c) and not c.get("told")]
    if tell and post and _tell([_tell_line(c) for c in tell]):
        keys = {(c.get("at"), c.get("signal"), c.get("to")) for c in tell}

        def told(cur: dict) -> dict:
            data = _base(cur)
            for c in data["changes"]:
                if (c.get("at"), c.get("signal"), c.get("to")) in keys:
                    c["told"] = True
            return data
        _write(told)
        result["told"] = len(tell)
    return result


# ── the owner's hand and the watched signals ──────────────────────────

def _hand_step(hand: dict, known: list[Decision], stamp: str) -> tuple[dict, list[dict]]:
    """The hand block after the nightly run, and the changes: a quiet hand
    whose signal's decisions since the hand was set fail the quiet test
    (_fails_quiet) ends, and the signal asks again."""
    hand = dict(hand or {})
    changes = []
    for base, h in sorted(hand.items()):
        if not isinstance(h, dict) or h.get("to") != QUIET:
            continue
        after = [d for d in known if base_signal(d.signal) == base and d.track in PROPOSING
                 and d.at > str(h.get("at") or "")]
        if _fails_quiet(after):
            hand.pop(base)
            changes.append({"at": stamp, "signal": base, "from": QUIET, "to": "", "hand": True,
                            "why": _say(_numbers(after), "decisions since you set it to close quietly")
                            + "; too many were kept open, so it asks again"})
    return hand, changes


def set_hand(signal: str, to: str, *, now: datetime | None = None) -> dict:
    """The owner's hand on a signal: QUIET ("quiet"), HAND_ASK ("ask"), or
    "auto" to give it back to its record. It holds for every key of the
    signal. An owner process only; the change is listed with the night's
    changes, and a watched signal's is told in the EA channel."""
    base = base_signal(signal)
    if not in_loop(base):
        return {"refused": f"{signal or 'that'} is not a signal the owner's record can move"}
    if to not in HANDS + ("auto",):
        return {"refused": f"the hand is quiet, ask or auto, not {to!r}"}
    stamp = _iso(now or _now_dt())
    out: dict = {"signal": base, "hand": "" if to == "auto" else to}

    def fn(cur: dict) -> dict:
        data = _base(cur)
        old = hand_of(data, base)
        recorded_state = ((data["signals"].get(base) or {}).get("state") or "")
        if to == "auto":
            data["hand"].pop(base, None)
        else:
            data["hand"][base] = {"to": to, "at": stamp}
        before = QUIET if old == QUIET else "" if old == HAND_ASK else recorded_state
        after = QUIET if to == QUIET else "" if to == HAND_ASK else recorded_state
        if before != after:
            why = {QUIET: "you set it to close quietly", HAND_ASK: "you set it to ask you",
                   "auto": "you gave it back to its record"}[to]
            data["changes"] = (data["changes"] + [{"at": stamp, "signal": base, "from": before,
                                                   "to": after, "why": why, "hand": True,
                                                   "posted": False}])[-CHANGES_KEEP:]
        return data
    if not _write(fn):
        return {"refused": NOT_OWNER if not _owner() else "the policy file was not written"}
    return out


def _told_change(c: dict) -> bool:
    """A change the owner hears of in the EA channel: a watched signal
    that begins to close without a card, or stops."""
    return (isinstance(c, dict) and base_signal(c.get("signal")) in WATCHED
            and (c.get("to") in AT_ONCE or c.get("from") in AT_ONCE)
            and (c.get("to") or "") != (c.get("from") or ""))


def _tell_line(c: dict) -> str:
    try:
        try:
            import brand as _brand
        except ModuleNotFoundError:  # imported as preprocessor.<mod>
            from preprocessor import brand as _brand
        who = _brand.assistant()
    except Exception:
        who = "Tacitus"
    words = name(c.get("signal"))
    if c.get("to") in AT_ONCE:
        head = (f"{words}: {who} now closes these without a card, but never one with a date ahead, "
                "money or a priority sender. Each close is listed with Not done.")
    else:
        head = f"{words}: {who} asks you again before it closes these."
    why = str(c.get("why") or "").rstrip(".")
    return f"{head} Why: {why}." if why else head


def _tell(lines: list[str]) -> bool:
    """The owner's own channel, not a diagnostic: a watched signal's move."""
    return _send(lines, told=True)


_PAD = Decision("", "proposal", True, "", "", "", "")


def needed(ds: list[Decision]) -> int | None:
    """How many more confirmed decisions, with none kept open, this key's
    proposing decisions `ds` (oldest first) need before the quiet test
    passes (_earns_quiet); 0 when it passes now."""
    for k in range(0, WINDOW + 1):
        if _earns_quiet(list(ds) + [_PAD] * k):
            return k
    return None


def progress(signal: str, ds: list[Decision], *, now: datetime | None = None,
             data: dict | None = None) -> dict:
    """What a signal still needs before it closes quietly, per key it has a
    record on (its base key always): {"signal", "words", "hand", "keys":
    [{"key", "label", "state", "decisions", "confirmed", "kept_open",
    "needs", "per_week", "weeks"}]}. `ds` are the decisions (decisions());
    `needs` counts confirmed decisions with none kept open; `per_week` is
    the key's decisions a week over the last RATE_WEEKS weeks and `weeks`
    the weeks `needs` takes at that rate (None with no decision in them)."""
    now = now or _now_dt()
    data = load() if data is None else data
    base = base_signal(signal)
    since = _iso(now - timedelta(weeks=RATE_WEEKS))
    keys = sorted({d.signal for d in ds if base_signal(d.signal) == base} | {base})
    out = {"signal": base, "words": name(base) if base in WATCHED else "", "hand": hand_of(data, base), "keys": []}
    for k in keys:
        mine = [d for d in ds if d.signal == k and d.track in PROPOSING]
        last = mine[-WINDOW:]
        right = sum(1 for d in last if d.right)
        need = needed(mine)
        per_week = round(sum(1 for d in mine if d.at >= since) / RATE_WEEKS, 1)
        rec = (data.get("signals") or {}).get(k) or {}
        weeks = 0 if need == 0 else (math.ceil(need / per_week) if per_week and need else None)
        out["keys"].append({"key": k, "label": label(k), "state": rec.get("state") or "",
                            "decisions": len(last), "confirmed": right, "kept_open": len(last) - right,
                            "needs": need, "per_week": per_week, "weeks": weeks})
    return out


def read_progress(signal: str, *, db_path: Path | None = None, now: datetime | None = None) -> dict:
    """progress() over the ledger's decisions in the last LOOKBACK_DAYS."""
    now = now or _now_dt()
    path = Path(db_path or ledger_path())
    if not path.exists():
        return progress(signal, [], now=now)
    conn = _ledger.guarded_connect(path, read_only=True)
    try:
        ds = decisions(conn, since=_iso(now - timedelta(days=LOOKBACK_DAYS)), now=now)
    finally:
        conn.close()
    return progress(signal, [d for d in ds if d.known <= _iso(now)], now=now)


def render_progress(p: dict) -> str:
    """progress() in plain lines, one per key."""
    words = p.get("words") or p["signal"]
    hand = {QUIET: " You set it to close quietly.", HAND_ASK: " You set it to ask you."}.get(
        p.get("hand") or "", "")
    lines = [f"{words} ({p['signal']}): it closes without a card after {QUIET_MIN} decisions "
             f"with at most one kept open in the last {QUIET_CLEAN}.{hand}"]
    for k in p["keys"]:
        if k["state"] in AT_ONCE:
            lines.append(f"  {k['label']}: {k['state']} now ({k['confirmed']} of {k['decisions']} "
                         "confirmed).")
            continue
        have = (f"{k['confirmed']} of {k['decisions']} confirmed" if k["decisions"]
                else "no decisions yet")
        if k["needs"] == 0:
            lines.append(f"  {k['label']}: {have}; it passes now, and the next nightly run moves it.")
            continue
        need = ("more than this window holds" if k["needs"] is None
                else f"{k['needs']} more confirmed, none kept open")
        when = (f"about {k['weeks']} week{'s' if k['weeks'] != 1 else ''} at "
                f"{k['per_week']} a week" if k["weeks"]
                else f"no decision in the last {RATE_WEEKS} weeks, so no date")
        lines.append(f"  {k['label']}: {have}; needs {need}; {when}.")
    return "\n".join(lines)


def freeze(on: bool = True) -> dict:
    """Keep every state as it is (on), or let the nightly run move them.
    An owner process only."""
    if not _write(lambda cur: {**_base(cur), "frozen": bool(on)}):
        return {"refused": NOT_OWNER if not _owner() else "the policy file was not written"}
    return {"frozen": bool(on)}


def reset() -> dict:
    """Every signal back to what closure.tier says; the history stays. No
    signal starts quiet after it (`unseeded`): each earns quiet from its
    decisions."""
    def fn(cur: dict) -> dict:
        data = _base(cur)
        now = _iso(_now_dt())
        for sig, rec in data["signals"].items():
            if rec.get("state"):
                data["changes"].append({"at": now, "signal": sig, "from": rec["state"], "to": "",
                                        "why": "the policy was reset", "posted": False})
        data["changes"] = data["changes"][-CHANGES_KEEP:]
        data["signals"] = {}
        data["unseeded"] = now
        return data
    if not _write(fn):
        return {"refused": NOT_OWNER if not _owner() else "the policy file was not written"}
    return {"reset": True}


# ── the backtest ──────────────────────────────────────────────────────

def _nights(start: datetime, end: datetime) -> list[datetime]:
    first = start.replace(hour=8, minute=45, second=0, microsecond=0)
    if first < start:
        first += timedelta(days=1)
    out = []
    while first <= end:
        out.append(first)
        first += timedelta(days=1)
    return out


def replay(ds: list[Decision], *, start: datetime, end: datetime,
           stakes: frozenset | set = frozenset()) -> dict:
    """The decisions since `start` replayed with the loop on: a nightly
    step (08:45 UTC, the 01:45 run) over the decisions known by then, a
    reopen's move at once, and each decision taken in the state its signal
    held when it acted on the row. Per signal: clicks saved (a promoted
    proposal the owner would have confirmed), wrong closes made (a
    promoted proposal the owner kept open), clicks added (a demoted close
    that stood) and wrong closes avoided (a demoted close the owner
    reopened). A quiet signal closes at once too, but for the rows in
    `stakes` (ids of high-stakes rows), and its wrong close moves nothing
    at once."""
    s0 = _iso(start)
    history = [d for d in ds if d.acted < s0]
    window = sorted((d for d in ds if s0 <= d.acted <= _iso(end)), key=lambda d: d.acted)
    seen: list[Decision] = list(history)
    states, changes = step({}, [d for d in seen if d.known < s0], s0)
    nights = _nights(start, end)
    moves: list[tuple[str, str, str]] = []  # (when, signal, state) from a reopen
    per: dict[str, dict] = defaultdict(lambda: {"decisions": 0, "clicks_saved": 0,
                                                "wrong_closes": 0, "clicks_added": 0,
                                                "wrong_closes_avoided": 0, "states": []})

    def set_state(sig: str, to: str, when: str, why: str) -> None:
        prev = states.get(sig) or {}
        if (prev.get("state") or "") == to:
            return
        states[sig] = {**prev, "state": to, "since": when, "why": why}
        changes.append({"at": when, "signal": sig, "from": prev.get("state") or "", "to": to,
                        "why": why})
    for d in window:
        while nights and _iso(nights[0]) <= d.acted:
            t = _iso(nights.pop(0))
            for when, sig, to in sorted(m for m in moves if m[0] <= t):
                set_state(sig, to, when, "a close was reopened")
            moves = [m for m in moves if m[0] > t]
            new, ch = step({"signals": states}, [x for x in seen if x.known <= t], t)
            states = new
            changes += ch
        for when, sig, to in sorted(m for m in moves if m[0] <= d.acted):
            set_state(sig, to, when, "a close was reopened")
        moves = [m for m in moves if m[0] > d.acted]
        st = (states.get(d.signal) or {}).get("state") or ""
        row = per[d.signal]
        row["decisions"] += 1
        nd = d
        # A quiet `+renewed` key closes only evidence that is decisive
        # without the renewal, which a decision does not record: the
        # renewals line counts those.
        if d.track == "proposal" and (st == PROMOTED or (
                st == QUIET and d.entry not in stakes
                and not d.signal.endswith(RENEWED_SUFFIX))):
            nd = replace(d, track=st)
            if d.right:
                row["clicks_saved"] += 1
            else:
                row["wrong_closes"] += 1
                if st == PROMOTED:
                    moves.append((d.at, d.signal, ""))
        elif d.track == "decisive" and st == DEMOTED:
            nd = replace(d, track=DEMOTED)
            if d.right:
                row["clicks_added"] += 1
            else:
                row["wrong_closes_avoided"] += 1
        elif d.track == "decisive" and not d.right:
            moves.append((d.at, d.signal, DEMOTED))
        seen.append(nd)
    for c in changes:
        per[c["signal"]]["states"].append(f"{c['at'][:10]} {c['from'] or 'base'} -> "
                                          f"{c['to'] or 'base'}")
    totals = {k: sum(r[k] for r in per.values()) for k in
              ("decisions", "clicks_saved", "wrong_closes", "clicks_added",
               "wrong_closes_avoided")}
    return {"signals": {s: dict(r) for s, r in sorted(per.items())}, "totals": totals,
            "changes": changes,
            "final": {s: r.get("state") for s, r in states.items() if r.get("state")}}


def renewal_backtest(conn: sqlite3.Connection, *, since: str) -> dict:
    """What closing renewed rows at once would do: the proposals since
    `since` on a row a new message reopened (and the user never kept
    open), whose signal closes the same row at once without the renewal.
    A confirm would be a click saved, a "Not done" a wrong close. The
    numbers are why a renewed row proposes (closure.tier); the hill climb
    can still promote a signal the user confirms there."""
    conn.row_factory = sqlite3.Row
    rows = {r["id"]: _ledger._row_to_dict(r) for r in conn.execute("SELECT * FROM ledger")}
    history: dict[str, list] = defaultdict(list)
    out = {"proposals": 0, "clicks_saved": 0, "wrong_closes": 0, "undecided": 0,
           "signals": defaultdict(int)}
    pending: dict[str, str] = {}
    for e in conn.execute("SELECT * FROM ledger_events ORDER BY seq"):
        eid, kind = e["entry_id"], e["kind"]
        if kind == "propose" and str(e["ts"]) >= since and eid not in pending:
            past = history[eid]
            intake = any(_closure.is_renewal(x["kind"], x["actor"]) for x in past)
            owner = any(x["kind"] == "reject" or (x["kind"] == "reopen"
                                                  and not _closure.is_renewal(x["kind"], x["actor"]))
                        for x in past)
            entry = dict(rows.get(eid) or {"id": eid})
            entry.pop("close_vetoes", None)
            if intake and not owner and not _closure.is_plugin_row(entry) \
                    and _closure.tier(str(e["signal"] or ""), entry) == _closure.DECISIVE:
                pending[eid] = str(e["signal"] or "")
                out["proposals"] += 1
                out["signals"][pending[eid]] += 1
        elif kind in ("confirm", "reject") and eid in pending:
            pending.pop(eid)
            out["clicks_saved" if kind == "confirm" else "wrong_closes"] += 1
        elif kind == "close" and eid in pending:
            pending.pop(eid)
            out["clicks_saved" if str(e["signal"] or "") in _closure.USER_SIGNALS
                else "undecided"] += 1
        history[eid].append(e)
    out["undecided"] += len(pending)
    out["signals"] = dict(out["signals"])
    return out


def backtest(*, days: int = BACKTEST_DAYS, db_path: Path | None = None,
             now: datetime | None = None) -> dict:
    now = now or _now_dt()
    start = now - timedelta(days=days)
    conn = _ledger.guarded_connect(db_path or ledger_path(), read_only=True)
    try:
        ds = decisions(conn, since=_iso(start - timedelta(days=LOOKBACK_DAYS)), now=now)
        renew = renewal_backtest(conn, since=_iso(start))
        conn.row_factory = sqlite3.Row
        stakes = {r["id"] for r in conn.execute("SELECT * FROM ledger")
                  if _closure.high_stakes(_ledger._row_to_dict(r), today=_iso(start)[:10])}
    finally:
        conn.close()
    out = replay(ds, start=start, end=now, stakes=stakes)
    out.update(days=days, thresholds=thresholds(), renewals=renew)
    return out


# ── the CLI ───────────────────────────────────────────────────────────

def _table(rows: list[tuple]) -> str:
    widths = [max(len(str(r[i])) for r in rows) for i in range(len(rows[0]))]
    return "\n".join("  ".join(str(c).ljust(w) if i == 0 else str(c).rjust(w)
                               for i, (c, w) in enumerate(zip(r, widths))).rstrip()
                     for r in rows)


def render_backtest(rep: dict) -> str:
    head = ("signal", "decisions", "saved", "wrong", "added", "avoided", "moves")
    rows = [head] + [(s, r["decisions"], r["clicks_saved"], r["wrong_closes"], r["clicks_added"],
                      r["wrong_closes_avoided"], "; ".join(r["states"]) or "-")
                     for s, r in rep["signals"].items()]
    t = rep["totals"]
    rows.append(("total", t["decisions"], t["clicks_saved"], t["wrong_closes"],
                 t["clicks_added"], t["wrong_closes_avoided"], ""))
    rn = rep.get("renewals") or {}
    th = rep["thresholds"]
    return "\n".join([
        f"Closure hill climb, last {rep['days']} days (promote: {th['promote_min']}+ decisions, "
        f"precision >= {th['promote_precision']}, none kept open in the last "
        f"{th['promote_clean']}; demote: precision < {th['demote_precision']} or a reopen in "
        f"the last {th['demote_reopen']}; quiet: {th['quiet_min']}+ decisions, precision >= "
        f"{th['quiet_precision']}, no high-stakes row).",
        "saved = clicks the owner would not have made; wrong = closes he would have reopened;",
        "added = clicks a demotion asks for; avoided = wrong closes a demotion holds back.", "",
        _table(rows), "",
        f"Renewed rows (a new message reopened a closed row): {rn.get('proposals', 0)} "
        f"proposals would close at once without the renewal; that would save "
        f"{rn.get('clicks_saved', 0)} clicks and make {rn.get('wrong_closes', 0)} wrong closes "
        f"({rn.get('undecided', 0)} undecided), so they stay proposals."])


def render_show(data: dict) -> str:
    copy = "" if _owner() else (" This is the assistant's copy; only your own copy closes "
                                "anything at once.")
    if not data:
        return ("No closure policy yet: every signal does what closure.py says. "
                "The nightly run writes it." + copy)
    lines = [f"Closure policy, updated {data.get('updated_at') or 'never'}"
             f"{' (frozen)' if data.get('frozen') else ''}"
             f"{'' if enabled() else ' (off: closure.hill_climb is false)'}."]
    rows = [("signal", "state", "since", "proposing", "closing", "why")]
    for sig, rec in sorted((data.get("signals") or {}).items()):
        n = rec.get("numbers") or {}

        def cell(k: str) -> str:
            x = n.get(k) or {}
            return f"{x.get('right', 0)}/{x.get('n', 0)}" if x.get("n") else "-"
        rows.append((sig, rec.get("state") or "base", (rec.get("since") or "-")[:10],
                     cell("proposing"), cell("closing"), rec.get("why") or ""))
    if len(rows) > 1:
        lines += ["", _table(rows)]
    hand = data.get("hand") or {}
    if hand:
        lines += ["", "Set by hand:"] + [
            f"  {sig}: {'closes quietly' if h.get('to') == QUIET else 'asks you'} "
            f"(since {str(h.get('at') or '')[:10]})" for sig, h in sorted(hand.items())]
    ch = [c for c in data.get("changes") or []][-10:]
    if ch:
        lines += ["", "Last changes:"] + [f"  {c.get('at', '')[:16]} {c.get('signal')}: "
                                          f"{c.get('from') or 'base'} -> {c.get('to') or 'base'}"
                                          for c in ch]
    if copy:
        lines += ["", copy.strip()]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], allow_abbrev=False)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("show", help="each signal's state and the numbers behind it",
                       allow_abbrev=False)
    s.add_argument("--json", action="store_true")
    u = sub.add_parser("update", help="the nightly run: move the signals, post the changes",
                       allow_abbrev=False)
    u.add_argument("--dry-run", action="store_true", help="compute and print; write nothing")
    u.add_argument("--no-post", action="store_true", help="post nothing to the health channel")
    f = sub.add_parser("freeze", help="keep every state as it is", allow_abbrev=False)
    f.add_argument("--off", action="store_true", help="let the nightly run move them again")
    sub.add_parser("reset", help="every signal back to what closure.py says",
                   allow_abbrev=False)
    b = sub.add_parser("backtest", help="replay the recorded decisions with the loop on",
                       allow_abbrev=False)
    b.add_argument("--days", type=int, default=BACKTEST_DAYS)
    b.add_argument("--json", action="store_true")
    h = sub.add_parser("hand", help="the owner's hand on one signal: quiet, ask, or auto "
                                    "(its record decides)", allow_abbrev=False)
    h.add_argument("signal")
    h.add_argument("to", choices=(*HANDS, "auto"))
    p = sub.add_parser("progress", help="what a signal still needs before it closes quietly",
                       allow_abbrev=False)
    p.add_argument("--signal", action="append",
                   help="a signal (repeatable); the watched signals when none is named")
    p.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "show":
        data = load()
        if a.json:
            print(json.dumps(data, indent=1, sort_keys=True))
        else:
            print(render_show(data))
            for sig in WATCHED:
                print("\n" + render_progress(read_progress(sig)))
    elif a.cmd == "hand":
        out = set_hand(a.signal, a.to)
        print(json.dumps(out, sort_keys=True))
        if out.get("refused"):
            return 1
    elif a.cmd == "progress":
        got = [read_progress(sig) for sig in (a.signal or list(WATCHED))]
        print(json.dumps(got, indent=1, sort_keys=True) if a.json
              else "\n\n".join(render_progress(x) for x in got))
    elif a.cmd in ("update", "freeze", "reset"):
        out = (update(post=not a.no_post, dry_run=a.dry_run) if a.cmd == "update"
               else freeze(not a.off) if a.cmd == "freeze" else reset())
        print(json.dumps(out, sort_keys=True))
        if out.get("refused") or out.get("skipped") == NOT_OWNER:
            return 1
    else:
        rep = backtest(days=a.days)
        print(json.dumps(rep, indent=1, sort_keys=True) if a.json else render_backtest(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
