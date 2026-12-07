"""Quick answers: a few fixed phrases the bot answers in code, with no model.

Every message the owner types in the web chat starts a model turn, which
takes a minute. A few messages need none: "done" in a conversation about
one item, "cancel" under one Send card, "send it" when the card waits for
his tap, "try again" after a turn that failed. This step looks at the
message before the turn starts, and acts only when two things hold:

  - the whole message, trimmed, in lower case and with its trailing `.`
    and `!` taken off (normalize), is one of PHRASES. A phrase inside a
    longer message, a quoted phrase, a question ("done?") or a near spelling
    is no match: no pattern, no fuzzy match.
  - the conversation gives the phrase one thing to mean. Anything else
    (two items, no item, two cards, a card the store does not hold, a turn
    that did not fail) is no answer, and the model turn runs as before.

An earlier code path guessed: it matched words inside any sentence and
scored ledger rows against the names in the text, and it closed an
unrelated row once. It was deleted when each conversation got its own
model session. This step never reads the words for a target: the target
is the one item the conversation is linked to, or the one card it holds.

The actions (QuickAnswers.answer):

  done     the Done button's own planner and write-back
           (web_thread_state.writeback_plan and run_writeback) give
           exactly one row to close or confirm, and no card waits in the
           conversation but a "This looks done" card for that row. The row
           closes as the Done button closes it, with his words as the
           record and the missed-closure log after the answer. The answer
           is one line that names the item (a kept item in fixed words)
           with a Not done button (the close note's own reopen_closed).
  cancel   exactly one card waits in the conversation, it is a Send,
           Schedule, Create, Reschedule or Delete card for this
           conversation, and it was posted or changed after his previous
           message. Its own Cancel handler runs with the value stored with
           the card. The handler's line is the answer; a handler that posts
           none gets one line here.
  approve  exactly one card waits in the conversation. The answer is one
           line that says it waits for his tap, with a link to it. Nothing
           presses it: Send and Create stay a tap on the card, and no
           quick answer builds an event for any action but a Cancel.
  retry    the bot's own record says his previous message in this
           conversation ended in a failure the bot posted (Failures),
           within RETRY_HOURS. One line says so, and the bot runs that
           message again through the model path. The record is taken
           (Failures.take), so the Try again button on the failure line, which
           reads the same record, does not run it a second time.

Each answer returns a line for the conversation's model session
(remember_note, take_note), so its next turn knows what changed.

One answer at a time per conversation (Gate): a second message waits for
the first's answer, and the same words again within REPEAT_S of an answer
(a message sent twice, a double tap) get no second answer and no model
turn (outcome "repeat").

The owner turns the step off in the app's Settings ("Answer done, cancel
and try again at once", web_notify_settings.QuickSettings), which writes
the web block's `quick_answers` in the owner-private chat.json.
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

try:
    import brand as _brand
    import card_text as _ct
    import owner_trust as _ot
    from chat import thread_state as _ts
    from chat.types import ActionEvent, MessageRef
except ModuleNotFoundError:  # imported as preprocessor.quick_answers
    from preprocessor import brand as _brand
    from preprocessor import card_text as _ct
    from preprocessor import owner_trust as _ot
    from preprocessor.chat import thread_state as _ts
    from preprocessor.chat.types import ActionEvent, MessageRef

ACTIONS = ("done", "cancel", "approve", "retry")

# The whole message, as normalize() leaves it. Nothing else matches.
PHRASES: dict[str, tuple[str, ...]] = {
    "done": (
        "done", "all done", "it's done", "its done", "it is done", "that's done", "thats done",
        "that is done", "this is done", "this one is done", "handled", "it's handled",
        "that's handled", "this is handled", "taken care of", "took care of it",
        "i took care of it", "already done", "already handled", "i already did",
        "i already did it", "already did it", "i did it", "completed", "finished",
        "close it", "close this", "close it out", "mark it done", "mark as done", "mark done",
        "sent", "i sent it", "already sent", "i already sent it", "submitted",
        "i submitted it", "already submitted",
    ),
    "cancel": (
        "cancel", "cancel it", "cancel that", "cancel this", "never mind", "nevermind",
        "don't send", "dont send", "don't send it", "dont send it", "do not send",
        "do not send it",
    ),
    "approve": (
        "send", "send it", "send this", "send that", "send it now", "yes send", "yes send it",
        "yes, send", "yes, send it", "ok send it", "ok, send it", "go ahead and send",
        "go ahead and send it", "please send", "please send it", "send it please", "approve",
        "approved", "i approve", "create it", "create the event", "yes create it",
        "yes, create it", "schedule it", "book it",
    ),
    "retry": (
        "try again", "retry", "again", "try that again", "try it again", "please try again",
        "try again please",
    ),
}
_BY_PHRASE = {p: a for a, ps in PHRASES.items() for p in ps}
_APOSTROPHES = str.maketrans({"’": "'", "‘": "'", "ʼ": "'", "′": "'"})
# The cards a typed cancel may answer, and the Cancel action of each.
CANCEL_ACTIONS = ("cancel_send", "cancel_schedule_send", "cancel_event", "cancel_event_update",
                  "cancel_event_delete")
# A Cancel handler that posts no line of its own in the conversation gets
# this one.
CANCEL_SAID = {
    "cancel_event_update": ":no_entry_sign: Reschedule cancelled. The event stays as it is.",
    "cancel_event_delete": ":no_entry_sign: Deletion cancelled. The event stays on your calendar.",
}
# What the session's note says each Cancel did, in fixed words: a card's
# title can carry a subject from mail, which a kept item keeps from hosted
# models.
CANCEL_DID = {
    "cancel_send": "pressed Cancel on the draft's Send card; the draft stays in Drafts, unsent",
    "cancel_schedule_send": "pressed Cancel on the draft's Schedule card; nothing is queued",
    "cancel_event": "pressed Cancel on the event's Create card; no event was made",
    "cancel_event_update": "pressed Cancel on the Reschedule card; the event stays as it is",
    "cancel_event_delete": "pressed Cancel on the Delete card; the event stays on the calendar",
}
# The writes a typed done makes: the Done button's ops.
DONE_OPS = ("close", "confirm")
# The Not done on a quick close: the close note's own action
# (ea-chat-bot.py handle_reopen_closed), which reopens the row and holds it.
REOPEN_ACTION = "reopen_closed"
RETRY_HOURS = 24
# The same words in a conversation within this many seconds of an answer
# there are a repeat (Gate).
REPEAT_S = 2.0
ITEM_CHARS = 110
NOTE_KEY = "quick_answer_notes"
NOTE_MAX = 5


def normalize(text: Any) -> str:
    """The message as the phrase lists are written: one line, single
    spaces, lower case, straight apostrophes, no trailing `.` or `!`."""
    t = " ".join(str(text or "").translate(_APOSTROPHES).split()).lower()
    return t.rstrip(".! ")


def match(text: Any) -> str:
    """The action whose phrase list holds the whole message, else ''."""
    return _BY_PHRASE.get(normalize(text), "")


# ── what the conversation holds ──────────────────────────────────────

def _changed_at(m: dict) -> float:
    return max(float(m.get("posted_at") or 0), float(m.get("updated_at") or 0))


def live_cards(messages: list[dict], linked: list[dict], now: float) -> list[dict] | None:
    """The cards waiting on the owner in the conversation and in the cards
    it links to (Action requests), one each; None when a linked card is one
    the store does not hold, so no count can be sure."""
    if any(x.get("kind") == "missing" for x in linked or []):
        return None
    out, seen = [], set()
    for m in [*(messages or []), *(linked or [])]:
        key = (m.get("channel"), m.get("id"))
        if key in seen or not _ts.is_live_card(m, now):
            continue
        seen.add(key)
        out.append(m)
    return out


def before(messages: list[dict], msg_id: str) -> list[dict] | None:
    """The conversation's messages before `msg_id`, oldest first; None when
    `msg_id` is not among them (the read did not reach it)."""
    out = []
    for m in messages or []:
        if str(m.get("id")) == str(msg_id):
            return out
        out.append(m)
    return None


def previous_owner(earlier: list[dict]) -> dict | None:
    """The owner's last message among `earlier` (before())."""
    return next((m for m in reversed(earlier or []) if m.get("author") == "owner"), None)


def _actions(card_msg: dict) -> list[dict]:
    card = card_msg.get("card") if isinstance(card_msg.get("card"), dict) else {}
    return [a for a in card.get("actions") or [] if isinstance(a, dict)]


def cancel_of(card_msg: dict) -> dict | None:
    """The card's own Cancel action ({"id", "value"}), when it is a card a
    typed cancel answers (CANCEL_ACTIONS); else None."""
    return next((a for a in _actions(card_msg) if a.get("id") in CANCEL_ACTIONS), None)


def verb_of(card_msg: dict) -> str:
    """The word on the card's primary button ("Send", "Create"), else
    "the button"."""
    a = next((a for a in _actions(card_msg) if a.get("style") == "primary"), None)
    label = _ts.plain(str((a or {}).get("label") or ""), 40)
    return label or "the button"


def for_here(card_msg: dict, channel: str, key: str) -> bool:
    """The card sits in this conversation, or reports back to it (its
    `ea_channel` and `thread_ts`), so its handler answers here."""
    if (card_msg.get("channel"), card_msg.get("thread_key")) == (channel, key):
        return True
    return _ts.card_origin(card_msg.get("card")) == (channel, key)


def done_op(plan: dict) -> tuple[str, str] | None:
    """(op, ledger id) when the Done button's plan has exactly one write,
    a close or a confirm; else None."""
    ops = list(plan.get("ops") or [])
    if len(ops) != 1 or ops[0][0] not in DONE_OPS:
        return None
    return str(ops[0][0]), str(ops[0][1])


# ── the record of failed turns ───────────────────────────────────────

class Failures:
    """The turns that ended in a failure the bot posted, one per
    conversation: {"<channel>|<thread>": {"msg_id", "user_msg", "kind",
    "at"}}. Kept in an owner-private JSON file (mode 0600), so a restart
    keeps it. A retry runs its text as the owner's message, so it is read
    and written only through owner_trust's checks; a file that fails them
    counts as none. A newer failure in the conversation takes the place of
    an older one; KEEP rows at most, none older than RETRY_HOURS."""

    KEEP = 200

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def _load(self) -> dict:
        try:
            doc = json.loads(_ot.read_owner_file(self.path))
        except (OSError, ValueError, _ot.OwnerTrustError):
            return {}
        return doc if isinstance(doc, dict) else {}

    def note(self, channel: str, thread: str, msg_id: str, user_msg: str, *, kind: str,
             now: float | None = None) -> None:
        """Record that the turn of `msg_id` ended in a failure of `kind`."""
        if not (channel and thread and msg_id and user_msg):
            return
        now = time.time() if now is None else now
        with self._lock:
            rows = {k: v for k, v in self._load().items()
                    if isinstance(v, dict) and now - float(v.get("at") or 0) < RETRY_HOURS * 3600}
            rows[f"{channel}|{thread}"] = {"msg_id": str(msg_id), "user_msg": str(user_msg),
                                           "kind": str(kind), "at": now}
            while len(rows) > self.KEEP:
                rows.pop(min(rows, key=lambda k: float(rows[k].get("at") or 0)))
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            _ot.write_owner_file(self.path, json.dumps(rows, indent=1, sort_keys=True) + "\n",
                                 mode=0o600)

    def find(self, channel: str, thread: str, *, now: float | None = None) -> dict | None:
        """The conversation's failed turn from the last RETRY_HOURS, or None."""
        now = time.time() if now is None else now
        row = self._load().get(f"{channel}|{thread}")
        if not isinstance(row, dict) or now - float(row.get("at") or 0) >= RETRY_HOURS * 3600:
            return None
        return dict(row)

    def take(self, channel: str, thread: str, msg_id: str, *,
             now: float | None = None) -> dict | None:
        """The conversation's failed turn when it is the one of `msg_id`,
        from the last RETRY_HOURS, taken off the record so it runs again
        once (a typed "try again" or the Try again button, whichever comes
        first); else None, and the record is unchanged."""
        now = time.time() if now is None else now
        key = f"{channel}|{thread}"
        with self._lock:
            rows = self._load()
            row = rows.get(key)
            if not isinstance(row, dict) or str(row.get("msg_id")) != str(msg_id) \
                    or now - float(row.get("at") or 0) >= RETRY_HOURS * 3600:
                return None
            rows.pop(key)
            try:
                _ot.write_owner_file(self.path, json.dumps(rows, indent=1, sort_keys=True) + "\n",
                                     mode=0o600)
            except (OSError, _ot.OwnerTrustError):
                return None
            return dict(row)


# ── the line for the conversation's model session ────────────────────

def remember_note(sessions: Any, key: str, line: str) -> None:
    """Keep `line` on the conversation's session row (session_registry), for
    its next turn. A conversation with no session yet keeps nothing: its
    first turn reads the whole conversation."""
    if not (key and line):
        return
    try:
        if not sessions.has(key):
            return
        meta = (sessions.describe(key) or {}).get("meta") or {}
        lines = [str(x) for x in (meta.get(NOTE_KEY) or []) if x][-(NOTE_MAX - 1):] + [line]
        sessions.remember(key, **{NOTE_KEY: lines})
    except Exception:
        return


def note_text(lines: list[str]) -> str:
    """The prompt lines for the notes a session row holds; '' for none."""
    lines = [" ".join(str(x).split()) for x in lines or [] if str(x).strip()]
    if not lines:
        return ""
    return ("WHILE NO MODEL RAN: the bot answered these messages in this conversation itself, "
            "in code, between your last turn and this one:\n" + "\n".join(f"- {x}" for x in lines)
            + "\nTake them as done. Do not do them again.")


def take_note(sessions: Any, key: str, meta: dict) -> str:
    """The note for this turn, taken off the session row so only one turn
    adds it; '' when there is none."""
    text = note_text((meta or {}).get(NOTE_KEY) or [])
    if text:
        try:
            sessions.forget_meta(key, NOTE_KEY)
        except Exception:
            pass
    return text


# ── the step ─────────────────────────────────────────────────────────

@dataclass
class Hooks:
    """What the step reads and writes, the bot's own functions in the bot
    and stubs in the tests.

    store       the web chat's store: thread(channel, key, limit),
                linked_cards(channel, key)
    context     (channel, key) -> the conversation as the Done button's
                planner reads it (ThreadStates.contexts), or None
    plan        (ctx, now) -> web_thread_state.writeback_plan(ctx, "done")
    write_back  plan -> web_thread_state.run_writeback(plan)
    item_name   ledger id -> the item's name for the conversation (a kept
                item in fixed words)
    post        (channel, key, text) -> posts one line
    post_card   (channel, key, title, actions) -> posts a note card whose
                buttons only undo it; actions are (id, label, value)
    press       ActionEvent -> True when a handler ran (the bot's action
                registry). Only a Cancel of CANCEL_ACTIONS reaches it.
    link        (channel, message id) -> the card's link, or ''
    failures    the record of failed turns
    owner_id    the owner's user id, the id a press carries
    card_place  the front end's name for the place cards wait
    """
    store: Any
    context: Callable[[str, str], dict | None]
    plan: Callable[[dict, float], dict]
    write_back: Callable[[dict], list]
    item_name: Callable[[str], str]
    post: Callable[[str, str, str], Any]
    post_card: Callable[[str, str, str, list], Any]
    press: Callable[[ActionEvent], bool]
    link: Callable[[str, str], str]
    failures: Failures
    owner_id: str
    card_place: str = "your list on Home"


@dataclass
class Answer:
    """What the step did. `outcome`: "answered" (the reply is posted),
    "retry" (run `user_msg` through the model path) or "" (nothing done:
    the model path runs on the message as it is). `why` says which, in a
    few words, for the log and the record."""
    action: str
    outcome: str = ""
    why: str = ""
    ledger_id: str = ""
    user_msg: str = ""
    note: str = ""
    extra: dict = field(default_factory=dict)


class QuickAnswers:
    def __init__(self, hooks: Hooks) -> None:
        self.h = hooks

    def _thread(self, channel: str, key: str) -> tuple[list[dict], list[dict]]:
        return (list(self.h.store.thread(channel, key) or []),
                list(self.h.store.linked_cards(channel, key) or []))

    def answer(self, action: str, channel: str, key: str, msg_id: str, words: str, *,
               now: float | None = None) -> Answer:
        """Act on `action` in the conversation, or do nothing (outcome '')."""
        now = time.time() if now is None else now
        if action not in ACTIONS:
            return Answer(action, why="no such action")
        return getattr(self, f"_{action}")(channel, key, msg_id, words, now)

    def _done(self, channel: str, key: str, msg_id: str, words: str, now: float) -> Answer:
        ctx = self.h.context(channel, key)
        if not ctx:
            return Answer("done", why="the conversation could not be read")
        plan = self.h.plan(ctx, now)
        got = done_op(plan)
        if got is None:
            return Answer("done", why=f"the Done button would do {plan.get('action') or 'nothing'} "
                                      f"with {len(plan.get('ops') or [])} rows")
        op, lid = got
        cards = live_cards(ctx.get("messages") or [], ctx.get("linked") or [], now)
        if cards is None:
            return Answer("done", why="a linked card is not in the store")
        card = plan.get("card")
        waiting = [c for c in cards if not (card and (c.get("channel"), c.get("id")) == tuple(card))]
        if waiting:
            return Answer("done", why=f"{len(waiting)} card(s) wait in the conversation")
        name = self.h.item_name(lid)
        done = self.h.write_back({**plan, "surface": "chat", "said": words, "log_after": True})
        if not any(d.get("ok") for d in done or []):
            self.h.post(channel, key, ":warning: Nothing was closed: the item did not change. "
                                      "Tap Done at the top of this conversation, or try again in a minute.")
            return Answer("done", "answered", why="the close failed", ledger_id=lid,
                          extra={"op": op, "ok": False})
        self.h.post_card(channel, key, f":white_check_mark: Done: {_ct.inert(name, ITEM_CHARS)}. "
                                       "It is off your list.",
                         [(REOPEN_ACTION, ":leftwards_arrow_with_hook: Not done",
                           {"ledger_id": lid, "quick": 1})])
        note = (f'The owner wrote "{words}" and the bot closed ledger row {lid} ({name}) on his '
                f'word, as his Done button does. He can reopen it with Not done.')
        return Answer("done", "answered", why=op, ledger_id=lid, note=note, extra={"op": op, "ok": True})

    def _one_card(self, channel: str, key: str, now: float) -> tuple[dict | None, str, list]:
        messages, linked = self._thread(channel, key)
        cards = live_cards(messages, linked, now)
        if cards is None:
            return None, "a linked card is not in the store", messages
        if len(cards) != 1:
            return None, f"{len(cards)} cards wait in the conversation", messages
        return cards[0], "", messages

    def _cancel(self, channel: str, key: str, msg_id: str, words: str, now: float) -> Answer:
        card, why, messages = self._one_card(channel, key, now)
        if card is None:
            return Answer("cancel", why=why)
        act = cancel_of(card)
        if act is None:
            return Answer("cancel", why=f"a {(card.get('card') or {}).get('kind') or 'card'} card "
                                        "has no Cancel a typed word may press")
        if not for_here(card, channel, key):
            return Answer("cancel", why="the card reports to another conversation")
        earlier = before(messages, msg_id)
        if earlier is None:
            return Answer("cancel", why="the message is not in the conversation as read")
        mine = previous_owner(earlier)
        if mine is not None and _changed_at(card) <= float(mine.get("posted_at") or 0):
            return Answer("cancel", why="the owner wrote after the card")
        ev = ActionEvent(action_id=str(act["id"]), user_id=self.h.owner_id,
                         card=MessageRef(str(card.get("channel") or ""), str(card.get("id") or ""),
                                         str(card.get("thread_key") or ""), card.get("posted_at")),
                         value=act.get("value", ""), source="code", raw={"source": "quick"})
        if not self.h.press(ev):
            return Answer("cancel", why="no handler took the Cancel")
        said = CANCEL_SAID.get(ev.action_id)
        if said:
            self.h.post(channel, key, said)
        note = f'The owner wrote "{words}" and the bot {CANCEL_DID[ev.action_id]}.'
        return Answer("cancel", "answered", why=ev.action_id, note=note)

    def _approve(self, channel: str, key: str, msg_id: str, words: str, now: float) -> Answer:
        card, why, _messages = self._one_card(channel, key, now)
        if card is None:
            return Answer("approve", why=why)
        verb = verb_of(card)
        here = (card.get("channel"), card.get("thread_key")) == (channel, key)
        link = "" if here else self.h.link(str(card.get("channel") or ""), str(card.get("id") or ""))
        where = ("It is the card above." if here else
                 f"It is in {self.h.card_place}: <{link}|open it>." if link else
                 f"It is in {self.h.card_place}.")
        self.h.post(channel, key, f":lock: This waits for your tap on {verb}. {where} "
                                  f"{_brand.assistant()} sends and creates only on your tap.")
        return Answer("approve", "answered", why="pointed at the card")

    def _retry(self, channel: str, key: str, msg_id: str, words: str, now: float) -> Answer:
        rec = self.h.failures.find(channel, key, now=now)
        if rec is None:
            return Answer("retry", why="no failed turn in the conversation")
        messages, _linked = self._thread(channel, key)
        mine = previous_owner(before(messages, msg_id) or [])
        if mine is None or str(mine.get("id")) != str(rec.get("msg_id")):
            return Answer("retry", why="the previous message did not fail")
        if self.h.failures.take(channel, key, str(rec.get("msg_id")), now=now) is None:
            return Answer("retry", why="the failed message already ran again")
        self.h.post(channel, key, ":repeat: Trying your previous message again.")
        return Answer("retry", "retry", why=str(rec.get("kind") or ""),
                      user_msg=str(rec.get("user_msg") or ""))


# ── one answer at a time ─────────────────────────────────────────────

class Gate:
    """One quick answer at a time in each conversation, and one answer for
    the same words sent twice. once() holds the conversation's lock while
    the step runs, so a second message waits for the first's answer; the
    same words (normalize) within REPEAT_S of an answer that acted get
    Answer(outcome="repeat") and the step does not run again."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._locks: dict[tuple[str, str], threading.Lock] = {}
        self._last: dict[tuple[str, str], tuple[str, float]] = {}

    def _lock(self, key: tuple[str, str]) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(key, threading.Lock())

    def once(self, action: str, channel: str, key: str, words: str,
             step: Callable[[], Answer], *, clock: Callable[[], float] = time.time) -> Answer:
        """step()'s answer, or a repeat when the same words got an answer
        in this conversation within REPEAT_S."""
        conv, said = (str(channel), str(key)), normalize(words)
        with self._lock(conv):
            last = self._last.get(conv)
            if last and last[0] == said and clock() - last[1] < REPEAT_S:
                return Answer(action, "repeat", why="the same words were just answered")
            got = step()
            if got.outcome:
                with self._guard:
                    self._last[conv] = (said, clock())
                    for k in [k for k, (_w, at) in self._last.items() if clock() - at >= REPEAT_S]:
                        self._last.pop(k, None)
            return got
