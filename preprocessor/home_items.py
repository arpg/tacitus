"""A Home item opened in place (docs/webchat.md, Home items): its quick
briefing, its choices, and what a choice does.

The owner taps an item on Today (its list, or a line of "Done
today") and it opens where it is, like a block in Action requests:

  GET  /api/home/item?ref=<ref>   item(src, ref): the item as the app
                                  draws it, built in code at once
  POST /api/home/act              Acts.act: one choice
  POST /api/home/undo             Acts.undo: take a Done, No reply
                                  needed, Waiting or Later back

The quick briefing is built here, in code alone, from the ledger row, its
thread's record (the brief the local model keeps, never the mail), the
owner's earlier word on the thread (`owner_said`), the reply queue's
record and the Action request; no model writes a word of it, and an item
kept from hosted models (keep_gate: `local`, `facts`) gets none at all:
its title is keep_gate's fixed line, and it opens in Outlook, closes or
waits, and can show its thread to the hosted models (keep_choice). "What
Tacitus would do next" is chosen by code from the row's type and state,
never from a guess at the facts.

The choices, by kind:

  reply      Draft, Draft with my words, Later, No reply needed, Ask
  item       Ask, Done, Later: waiting on them, Later
  question   the answers an earlier run offered (the Replies card's
             buttons), Other answer, Later, No reply needed, Ask
  request    Open it in Action requests (Send and Create stay there)
  closed     Not done (a row closed today)
  answered   Open it in Action requests
  kept       Open in Outlook where that is his mail (a kept request: Open
             it in Action requests), Show this thread to Tacitus
             (keep_choice); Keep it private again on any item of a thread
             the owner opened
  room       Open a room, Not now (a new project with no room, room_offers)

What each choice runs is the machinery that already does it:

  Draft, Draft with my words, an answer
      the reply card's Draft turn (the bot's _dispatch_reply_draft,
      through Hooks.draft): one turn for the row, its Send card in
      Action requests, the owner's line or answer quoted to the turn as
      his instruction for this reply alone. A line that says only that no
      reply is needed (ledger.no_reply_line) is No reply needed instead
  No reply needed
      the Replies card's No reply needed (Hooks.not_needed): the row and the
      thread's other reply rows close on the owner's click (signal
      `user_handled`), its draft is deleted, its mail archived. No
      missed-closure line: no signal could have seen that no reply was
      wanted
  Done
      the web chat's thread Done (web_thread_state.run_writeback): a row
      that carries a close proposal is confirmed; any other closes on the
      owner's word ("marked done in the web chat") and is logged with
      log_missed_closure.py, since a closure the owner had to state is a
      closure the pipeline missed
  Same matter, Not the same
      on a reply, a question or a to-do whose row may belong with another
      open row (same_matter.py: the same sender within a week, or the same
      project and a shared person): after the Undo window,
      `project_store.py same-matter` makes them one item (a merge the
      owner made) or keeps them apart for good. Its quick briefing says
      which row, and why
  Later      ledger.py update --status snoozed --snooze-until <day>, as
             the Replies card's Later: the row comes back on that day, or
             sooner when new mail comes on its thread (ledger.PARKED)
  Later: waiting on them
             ledger.py update --status waiting --follow-up-after <day>
  Ask
      a new conversation in Ask Tacitus (or the row's project room) that
      opens with Tacitus's message about the item: the deeper briefing
      when it is ready (the conversation of the briefing's own Ask step,
      which the card then leaves out), else the quick briefing. The owner
      writes next; nothing runs until he does. A work case has it too,
      after its own answers; a kept item has none.
  Open a room
      the room the chat's `open a channel for <project>` opens (the bot's
      _open_project_channel, through Hooks.room), at once: no mail, no
      post in any chat; the item leaves Home
  Show this thread to Tacitus
      on a kept item whose whole thread one click can open to the hosted
      models (Hooks.keep, thread_keep.py), with a line that says what
      happens before it does. The bot writes the owner's act for this one
      thread (Hooks.show). Where the keep list or a rule keeps the thread
      all the same, the item says which, and has no button. An item of a
      thread he opened has Keep it private again
  Not now
      waits for its Undo like Done, then Home's own store keeps it for good
      (Home.room_not_now) and Home asks about that project no more
  Not done
      the web chat's thread Not done on a closed row (run_writeback's reopen),
      or the close card's Not done on a "Looks done" item (Hooks.close):
      the row is open and held, "still open, not now" (ledger.py hold), for
      a week or until new mail or its date (ledger.is_held). It
      leaves the list for "Open, not now" at the bottom of Home (on_hold),
      where a tap unfolds it with its usual choices. A note, a draft, an
      answer or Ask on it ends the hold (ledger.py unhold); Later, Waiting,
      Done and No reply needed end it with what they write

Done, No reply needed, Waiting and Later say what they did at once and the
item leaves Home at once; the ledger write waits UNDO_S seconds, so Undo
in that time takes it back exactly (nothing was written yet, no mail was
moved, no draft deleted). After it Undo is refused in plain words. The
pending choice is kept in Home's own store, so a restart in between still
writes it (Home's tick). When the write comes, the item is read again:
one that changed meanwhile (a new message, a close from elsewhere) is
left as it is, and the owner sees it again.

A choice is checked against the item as it is now: the app sends the
item's `version` (a digest of what the briefing and the choices are built
from), and an act on an item that changed since the app read it, or with
a choice the item no longer offers, is refused in plain words with the
item as it is now. Home never sends mail, never creates an event and never
holds a confirmation token: Send and Create are buttons in Action
requests, and the owner presses them there.

The deeper briefing is home_deeper's (one hook, read lazily, and
"unavailable" while the module is not there): its block in the item, its
start, and its next steps (`deeper.steps`, after the code-built choices).
A step that names one of the choices above runs here as that tap.

With one list (docs/webchat.md, Home items, "The item unfolded") an item
is three parts under its row. The row keeps the choices that need no model
(`acts`: Done, Not done, Later, Later: waiting on them, No reply needed),
on Home's list too (row_acts). Unfolded: its mail (mail_part, read when it
opens, as the Send card reads its quoted thread), the quick and deeper
briefings, and one note box (`note`, note_block): the owner's words go to
the item's one conversation and start one turn there (Hooks.note), which
answers, drafts, or both; quick answers fill the box and never act. Draft,
Draft with my words, an answer and Ask are the note's, so no tap starts a
turn on its own, with two exceptions on a meeting thread: Reply with
times (the thread's record asks to meet) and Send an invite (its record
carries the one time they took) are fixed notes, in the opened item
alone (meeting_tap): a tap posts the words the owner typed again and
again into the item's conversation and starts the turn they start
(Hooks.tap). The times come from the solver; the Send and Create cards
stay the gate. A kept item has its mail, its row and a note; what goes
with its note is code's fixed words alone.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import secrets
import sqlite3
import sys
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable
from pathlib import Path
from urllib.parse import quote

try:
    import brand as _brand
except ModuleNotFoundError:  # imported as preprocessor.home_items
    from preprocessor import brand as _brand

_BOTCORE = str(Path(__file__).resolve().parents[1] / "botcore")
if _BOTCORE not in sys.path:
    sys.path.insert(0, _BOTCORE)
from botcore.chat.action_requests import GATED as _GATED  # noqa: E402

log = logging.getLogger("chat.web.home.items")

# How long Undo takes back a Done, No reply needed, Waiting or Later; the ledger
# write waits this long.
UNDO_S = 30
# The longest line the owner writes on Draft with my words or an
# answer (the cards' own bound, chat.cards.ACTION_TEXT_CHARS).
TEXT_MAX = 2000
# Bounds on the briefing's words.
FIELD_MAX = 200
STANDING_MAX = 4
SAID_MAX = 140
# A choice marked as being written this long ago was cut short (a crash, a
# restart): the next tick writes it again.
WRITE_STALE_S = 600
# Later: the furthest day a snooze may name.
LATER_MAX_DAYS = 366
# The closing note of No reply needed on Home; ledger.NO_REPLY_RE reads it as
# "no reply goes out", so a later row on the thread carries it.
NOT_NEEDED_NOTE = "No reply needed: the owner's tap on Home"
# What the briefing names a row by its type.
TYPE_WORDS = {"response_needed": "A reply owed", "follow_up": "A follow-up",
              "scheduling": "A meeting to set up", "task": "A task", "deadline": "A deadline",
              "waiting": "Something others owe you", "reimbursement": "A reimbursement",
              "dispute": "A dispute", "draft_pending": "A document to finish"}
# The thread record's fields the version reads: what the other side and
# the owner wrote, and when.
THREAD_KEYS = ("latest", "last_inbound", "last_from_user", "message_count", "needs_reply",
               "user_replied_after_latest", "waiting_on_reply", "ask", "deadline", "state",
               "scheduling", "subject")
ROW_KEYS = ("status", "type", "deadline", "snooze_until", "follow_up_after", "description",
            "last_action", "closes_on", "from_name", "from_email", "notes")
DEFERRED = ("done", "not_needed", "later", "waiting", "not_now", "not_mine", "commute", "uncommute",
            "same_matter", "not_same")
# The choices whose words the work record keeps with the choice (his note,
# his words for a draft, his answer).
WORDED = ("say", "answer", "note")
WORDS_MAX = 2000
# Who and where a choice on Home happened, for the row's history.
OWNER_ON_HOME = ("--actor", "owner", "--surface", "home")
# The web chat's store file (web_frontend.STORE_FILE), read by pending_rows.
STORE_FILE = "webchat.sqlite"

# The choices, as the app draws them.
DRAFT = {"id": "draft", "label": "Draft", "style": "primary"}
SAY = {"id": "say", "label": "Draft with my words", "input": "text"}
NOT_NEEDED = {"id": "not_needed", "label": "No reply needed"}
# Ask: the item's one conversation opener (a to-do's first choice; a
# reply's and a question's last, quiet).
ASK = {"id": "start", "label": "Ask"}
START = dict(ASK, style="primary")
DONE = {"id": "done", "label": "Done"}
WAITING = {"id": "waiting", "label": "Later: waiting on them"}
# A request's card shows in its item (`req`), and the app draws no Open
# then. These are for an app that cannot draw it: Open the card goes to the
# card where it is (the DM's thread that holds it); a card that lives in the
# conversation that asked for it (Where you answer: in the conversation)
# goes to that conversation.
OPEN = {"id": "open", "label": "Open the card", "style": "primary"}
OPEN_THERE = {"id": "open", "label": "Open it in its conversation", "style": "primary"}
# The card kinds whose press passes the bot's confirmation gate: botcore's
# action_requests.GATED itself, the one list.
GATED_CARDS = _GATED
OUTLOOK = {"id": "outlook", "label": "Open in Outlook", "style": "primary"}
REOPEN = {"id": "reopen", "label": "Not done"}
# A close proposal's answers on Home (one list): Done confirms it, after the
# Undo window; Not done keeps the row open, vetoes the evidence and holds
# the row ("Open, not now", ledger.is_held).
NOT_DONE = {"id": "not_done", "label": "Not done"}
# What Not done says, on a proposal and on a row Tacitus closed.
HOLD_SAID = f"Not done. {_brand.assistant()} holds it for a week, or until something changes."
# A held item's own lines in its quick briefing: when the owner set it
# aside, and what brings it back (ledger.hold_released): the next week,
# and sooner new mail where the row has a mail thread, its date where that
# can (hold_date_counts: a date already near or past when he held it never
# does).
HOLD_BACK = {(True, True): "It comes back in a week, or sooner if new mail arrives or it is due in two days.",
             (True, False): "It comes back in a week, or sooner if new mail arrives.",
             (False, True): "It comes back in a week, or sooner if it is due in two days.",
             (False, False): "It comes back in a week."}
# What Later says: the day it comes back, and sooner on new mail where the
# row has a thread (ledger.woken_by_mail).
LATER_SAID = "Later. It comes back {when}."
LATER_MAIL_SAID = "Later. It comes back {when}, or sooner if new mail arrives."
# One list: the note box's one filled button. The owner's words (a
# question, a direction, or both) go to the item's one conversation and
# start one turn (Hooks.note).
NOTE = {"id": "note", "label": f"Tell {_brand.assistant()}", "style": "primary"}
# A new project's room (kind `room`, room_offers): Open a room opens it at
# once (Hooks.room); Not now waits for its Undo, then Home asks no more.
OPEN_ROOM = {"id": "room", "label": "Open a room", "style": "primary"}
NOT_NOW = {"id": "not_now", "label": "Not now"}
# Not mine, on an opened item (item_feedback's not_mine): the row closes with
# no archive and the briefing learns from it, once the Undo window passes.
NOT_MINE = {"id": "not_mine", "label": "Not mine"}
NOT_MINE_KINDS = ("item", "reply", "question")
NOT_MINE_SAID = "Not yours. Closed, and the briefing learns from it."
# The commute's mark on an opened item (commute.mark): it leads the next
# commute's batch. Offered, never applied; Home's order does not change.
COMMUTE = {"id": "commute", "label": "For my commute"}
UNCOMMUTE = {"id": "uncommute", "label": "Not for my commute"}
COMMUTE_KINDS = ("reply", "question", "item", "letter", "case")
COMMUTE_SAID = "On your next commute."
# May belong with (same_matter.py): a new mail row that may be a new chain
# of an open row's matter shows that row in its opened item, with these two
# answers. Same matter makes them one item (it joins the other row, which
# Home shows for both); Not the same keeps them apart for good. Each waits
# for its Undo, then `project_store.py same-matter` writes it.
SAME_MATTER = {"id": "same_matter", "label": "Same matter"}
NOT_SAME = {"id": "not_same", "label": "Not the same"}
SAME_KINDS = ("reply", "question", "item")
SAME_SAID = "Same matter. It is one item with the other one now."
NOT_SAME_SAID = f"Kept apart. {_brand.assistant()} will not ask about these two again."
# Why the offer names the other row, in the item's line.
SAME_WHY = {"sender": "the same sender wrote it {when}, in another thread",
            "project": "it is in the same project, with the same person, from {when}",
            "both": "the same sender wrote it {when}, in the same project"}
UNCOMMUTE_SAID = "Off your next commute."
NOT_NOW_SAID = f"Not now. {_brand.assistant()} will not ask about this project again."
# One kept thread, opened to the hosted models by the owner (thread_keep.py):
# on the opened item alone, with the line the app asks before it acts.
SHOW = {"id": "show", "label": f"Show this thread to {_brand.assistant()}"}
SHOW_CONFIRM = ("{names} can then read this thread like your other mail, new messages in it too. "
                "Your other private threads stay private.{files} You can undo this here, or later in Settings, Models, on your own network.")
SHOW_FILES = " Files from applicants stay private too."
UNSHOW = {"id": "unshow", "label": "Keep it private again", "style": "plain"}
SHOW_KINDS = ("reply", "question", "item", "proposal", "conversation")  # Keep it private again: any kind
ROOM_FAILED = f"{_brand.assistant()} could not open the room. Try again in a minute."

# One list: the choices that act on an item with no model, on its folded
# row and in this order; the rest stay in the opened item.
ACT_IDS = ("done", "not_done", "later", "waiting", "not_needed", "room", "not_now")
# The kinds whose act choices go on the folded row.
ROW_KINDS = ("reply", "question", "item", "proposal", "conversation", "room")
# The kinds that take a note (one list; a kept item too, in code's words).
NOTE_KINDS = ("reply", "question", "item", "proposal", "conversation", "letter", "case")


def talking(src) -> bool:
    """An item has one conversation and a box for the owner's words
    (WebFrontend.item_talk): with one list, and in shadow mode."""
    return bool(getattr(src, "one_list", False) or getattr(src, "item_talk", False))


# The note's bounds: its words, its quick answers (chips) and theirs.
NOTE_MAX = 8000
CHIPS_MAX = 6
CHIP_MAX = 160
# A reply's quick answers; a question's are its own picks.
QUICK = ("Yes", "No")
NOTE_BUSY = f"{_brand.assistant()} is still working on your last note. Wait for its answer."
# One list: the two fixed notes of a meeting thread, in the opened item
# alone (meeting_tap): a tap sends its words to the item's one conversation
# as a note sends his (Hooks.tap), and the item shows that turn as a note's.
# Reply with times where the thread's record asks to meet; Send an invite
# where it carries the one time they took. At most one shows, on its own
# row of the opened item, so no row holds more than three buttons.
TIMES = {"id": "times", "label": "Reply with times", "style": "primary"}
INVITE = {"id": "invite", "label": "Send an invite", "style": "primary"}
TAPS = {"times": "Reply with times that work.", "invite": "Send an invite for the time they picked."}
# The thread record's kinds of a meeting the other side asks for: a
# request, times they offer, a move. "confirmation" with one dated time is
# the time agreed (agreed_time).
ASKS_TO_MEET = ("request", "proposes-times", "reschedule")
# What Tacitus would do next on a thread whose record carries the time they took.
INVITE_NEXT = "Stage the invite for the time they picked. Your calendar does not change until you tap Create."
NOTE_EMPTY = "Write your note first."
NOTE_STARTED = f"{_brand.assistant()} is working on it."
# The longest answer an item shows; the rest is in its conversation.
NOTE_SAID_MAX = 1500
# The item's mail: the longest text shown (the rest is in the mail itself).
MAIL_MAX = 3000

GONE = "This is not on your list any more."
CHANGED = "This changed since you opened it. Here it is as it is now."
NO_CHOICE = "That choice is not there any more."
TOO_LATE = f"It is too late to undo that. Ask {_brand.assistant()} to bring it back."


def _hs():
    """home_screen, beside this module (imported when Home first asks, so
    neither module imports the other as it loads)."""
    if __package__:
        from . import home_screen as mod
    else:
        import home_screen as mod
    return mod


def _wts():
    """web_thread_state: the web chat's thread Done and Not done write-back,
    and its CLI runner (RUN), which tests replace with a fake ledger."""
    if __package__:
        from . import web_thread_state as mod
    else:
        import web_thread_state as mod
    return mod


def _ledger():
    if __package__:
        from . import ledger as mod
    else:
        import ledger as mod
    return mod


def _plain(text: Any, limit: int = FIELD_MAX) -> str:
    return _hs()._plain(text, limit)


def _sentence(text: Any, limit: int = FIELD_MAX) -> str:
    """A record's words as one sentence: plain, capitalized, ending in a stop."""
    t = _plain(text, limit)
    if not t:
        return ""
    t = t[0].upper() + t[1:]
    return t if t[-1] in ".?!…" else t + "."


@dataclass
class Hooks:
    """What only the bot can run (ea-chat-bot.py sets them on Home.hooks):

    draft(row id, words, answer) -> {"ok", "said", "channel"?, "id"?}
        the Replies card's Draft it turn for the row; `words` the owner's
        line, `answer` one of the answers the row's question offers.
        `channel` and `id` name the line that opens the turn's thread.
    not_needed(row id, note) -> {"ok", "said"}
        the Replies card's No reply needed, with `note` as the closing note.
    outlook(conversation id) -> link or ""
        the Outlook link of the thread's newest message.
    letter(case id, answer, destination id, words) -> {"ok", "said", "channel"?, "id"?}
        a letter case's answer, as a press on its card in Action requests
        runs it (letter_surface.answer, its turn on a new line there).
    case(case id, answer, part id, words) -> {"ok", "said", "channel"?, "id"?}
        the same for a case of any other kind (a review, a form, a
        report: case_surface.answer).
    turns() -> {ledger id: {"state": "writing"} or {"state": "failed", "why"}}
        one list: the reply turns of the rows, read for Home's list.
    close(row id, keep) -> {"ok", "said"}
        one list: the close card's answer, Done (`keep` False) or Not done.
    reopen(row id) -> {"ok", "said"}
        one list: the auto-close note's Not done, on a row Tacitus closed.
    which(question id, pick) -> {"ok", "said"}
        one list: a pick on a "which one was it?" question (case_which).
    note(item, words) -> {"ok", "said"}
        one list: the owner's note on an item (note_info), posted as his
        own message in the item's one conversation, and the one turn that
        answers it, drafts to it, or both.
    tap(item, which) -> {"ok", "said"}
        one list: Reply with times (`which` "times") or Send an invite
        ("invite") on a meeting thread (meeting_tap): the fixed words of
        TAPS posted in the item's one conversation as a tap's (none of them
        his typed words), and the one turn they start, recorded as a note's
        with `tap`. `item` is note_info's, with `time` (agreed_time) for an
        invite.
    notes() -> [{"ref", "key", "lid", "conv", "case", "state", "asked",
                 "said", "at", "route", "card"?, "tap"?}]
        one list: the notes and their turns, newest first (Sources.notes).
    mail(conversation id) -> [{"id", "from", "sent", "subject", "text"}]
        one list: the thread's messages, read now as the Send card reads
        its draft (the bot's own graph_actions read, never the mediator's),
        oldest first, each one's own text without the quoted history.
    room(project id) -> {"ok", "said"}
        a new project's Open a room (room_offers): the room `open a channel
        for <project>` opens, by the project's own id, one at a time.
    keep(conversation id, row) -> {} or {"can", "open", "why", "names", "files"}
        what the item of a mail thread offers about its privacy
        (thread_keep.state): a click opens it, it is open, or why not.
    show(conversation id, on, row) -> {"ok", "said"}
        the owner's click on that offer (thread_keep.show): this thread
        opens to the hosted models, or (`on` False) is private again.
    sent() -> [{"rows", "at"}]
        one list: the drafts sent lately, each with the rows its card named
        (the draft's own and its item's, item_drafts) and when (sent_of, and
        scheduled_sends.sent_rows for one that went out at its time). A
        thread he answered himself while a draft waited is {"rows": [],
        "conv", "at"} (sent_of).
    """
    draft: Callable[[str, str, str], dict] | None = None
    not_needed: Callable[[str, str], dict] | None = None
    outlook: Callable[[str], str] | None = None
    letter: Callable[[str, str, str, str], dict] | None = None
    case: Callable[[str, str, str, str], dict] | None = None
    turns: Callable[[], dict] | None = None
    close: Callable[[str, bool], dict] | None = None
    reopen: Callable[[str], dict] | None = None
    which: Callable[[str, str], dict] | None = None
    note: Callable[[dict, str], dict] | None = None
    tap: Callable[[dict, str], dict] | None = None
    notes: Callable[[], list] | None = None
    mail: Callable[[str], list] | None = None
    room: Callable[[str], dict] | None = None
    keep: Callable[[str, dict | None], dict] | None = None
    show: Callable[[str, bool, dict | None], dict] | None = None
    sent: Callable[[], list] | None = None


def sent_of(confirms: dict, now: float | None = None, keep_s: float = 36 * 3600) -> list[dict]:
    """The sent drafts of the bot's record of its Send cards (draft id ->
    its entry): {"rows", "at"} for each one sent within `keep_s`, its rows
    as the card recorded them, `at` the mail's own time when the record has
    it (`sent_at`), else when the bot learned of the send. Only the `sent`
    mark says that a finished draft went out: one that was deleted, or is
    scheduled for later, is `consumed` with no mark.

    A draft whose thread he answered himself in the mail program
    (`answered`, chatbot/drafts.py) was not sent: it gives {"rows": [],
    "conv", "at"}, the conversation and the time of that mail."""
    now = time.time() if now is None else now
    out = []
    for entry in (confirms or {}).values():
        if isinstance(entry, dict) and entry.get("status") == "retired" and entry.get("answered") is True:
            conv, at = str(entry.get("answered_conv") or ""), float(entry.get("answered_at") or 0)
            if conv and at and now - at <= keep_s:
                out.append({"rows": [], "conv": conv, "at": at})
            continue
        if not isinstance(entry, dict) or entry.get("status") != "consumed" \
                or entry.get("sent") is not True:
            continue
        at = float(entry.get("status_at") or 0)
        try:
            at = datetime.fromisoformat(str(entry.get("sent_at") or "").replace("Z", "+00:00")).timestamp()
        except ValueError:
            pass
        rows = [str(r) for r in entry.get("rows") or [] if r]
        if rows and at and now - at <= keep_s:
            out.append({"rows": rows, "at": at})
    return out


# ── finding the item ────────────────────────────────────────────────

@dataclass
class Found:
    """One Home item and what the bot knows of it."""
    item: dict
    lid: str = ""
    conv: str = ""
    row: dict | None = None
    reply: dict | None = None
    request: dict | None = None
    closed: dict | None = None
    keep: str = ""
    # One list: the row's reply turn as the bot keeps it ({"state":
    # "writing"} or {"state": "failed", "why"}); {} with none.
    turn: dict | None = None
    # One list: the owner's newest note on the item and its turn.
    note: dict | None = None
    # The head beside the title, as Today's row draws it: the reason the
    # list gives (home_screen.reason) and its cause; the day it names when
    # the cause is a date (`due`, `overdue`). Empty for an item held or done.
    why: str = ""
    why_kind: str = ""
    why_day: date | None = None
    # The whole quick briefing (brief()), before the head's words leave it
    # (under_head): what a conversation about the item opens with.
    brief: dict | None = None


def find(src, ref: str) -> Found | None:
    """The item `ref` names on Home now (what is left, held or not, still
    open or not, what the owner holds, and what got done today), or None.
    An item of the list carries its head's reason (Found.why)."""
    hs = _hs()
    if not ref:
        return None
    every = hs._left_all(src)
    hit = next((x for x in every if x.get("id") == ref), None)
    listed = hit is not None
    if hit is None:
        hit = next((x for x in hs.on_hold(src) if x.get("id") == ref), None)
    if hit is None:
        hit = next((x for x in hs.done(src) if x.get("id") == ref), None)
    if hit is None:
        return None
    f = found(src, hit)
    if listed:
        try:
            f.why, f.why_kind = hs.reason(src, hit)
        except Exception as e:
            log.warning("home: the reason of %s could not be read: %s", ref, e)
        if f.why_kind in ("due", "overdue") and hit.get("due") is not None:
            f.why_day = datetime.fromtimestamp(float(hit["due"]), src.zone).date()
    return f


def found(src, hit: dict) -> Found:
    """What the bot knows of the list item `hit`."""
    hs = _hs()
    rows = src.rows or {}
    lid, conv, rid = str(hit.get("_lid") or ""), str(hit.get("_conv") or ""), str(hit.get("_rid") or "")
    kind = hit.get("kind")
    reqs = src.requests or {}
    request = next((r for r in list(reqs.get("waiting") or []) + list(reqs.get("done") or [])
                    if isinstance(r, dict) and rid and str(r.get("id") or "") == rid), None)
    # the reply-queue entry of the row (a reply, its question, or a to-do
    # whose row owes a reply)
    reply = next((r for r in src.replies or [] if isinstance(r, dict) and lid and r.get("id") == lid),
                 None) if kind not in ("request", "closed", "answered") else None
    closed = next((r for r in src.closed or [] if isinstance(r, dict) and str(r.get("id") or "") == lid),
                  None) if kind == "closed" else None
    turn = (getattr(src, "turns", None) or {}).get(lid) if kind in ("reply", "question") else None
    f = Found(item=hit, lid=lid, conv=conv, row=rows.get(lid) if lid else None,
              reply=reply, request=request, closed=closed,
              turn=turn if isinstance(turn, dict) else None)
    level = hit.get("kept") or ""
    for obj in (f.reply, f.row, f.request, f.closed):
        if isinstance(obj, dict) and hs.is_kept(obj.get("keep_level")):
            level = level or obj["keep_level"]
    f.keep = level if hs.is_kept(level) else ""
    if not f.conv:
        f.conv = str((f.row or {}).get("conversation_id") or (f.reply or {}).get("conversation_id") or "")
    if talking(src):
        f.note = hs.note_of(hit, getattr(src, "notes", None))
    return f


def _thread(f: Found) -> dict:
    brief = (f.row or {}).get("thread_brief")
    return brief if isinstance(brief, dict) else {}


def _queued(f: Found) -> dict:
    q = (f.reply or {}).get("queued")
    if isinstance(q, dict) and q:
        return q
    q = (f.row or {}).get("reply_queue")
    return q if isinstance(q, dict) else {}


def _decision(f: Found) -> bool:
    return _queued(f).get("outcome") == "decision"


def _picks(f: Found) -> list[str]:
    """The answers the row's question offers, as the Replies card shows them."""
    if not _decision(f):
        return []
    try:
        return _ledger().reply_choices(_queued(f).get("choices") or ())
    except Exception:
        return []


def _ic():
    try:
        from . import item_context as mod
    except ImportError:
        import item_context as mod
    return mod


def _owner_said(f: Found) -> dict:
    """The owner's newest word on the item (read live, item_context): his
    own words in `said`, or none when he decided by a click or a rule."""
    said = (f.reply or {}).get("owner_said") or (f.row or {}).get("owner_said") or []
    return next((d for d in said if isinstance(d, dict)), {})


def _said_line(said: dict) -> str:
    """His word as the quick briefing says it to him: his own words in
    quotes, else what he did ("On Nov 14 you marked this as needing no
    reply.")."""
    words = _ic().his_words(said)
    if words:
        return f'You said earlier: "{_plain(words, SAID_MAX)}"'
    return f"{_ic().when(said)} you {_ic().describe(said, you=True)}."


def _open_row(f: Found) -> bool:
    """A ledger verb may act on the item: it names a row that is open now
    (the replies owed come from open rows)."""
    if not f.lid:
        return False
    if f.row is not None:
        return str(f.row.get("status") or "open") in ("open", "follow_up", "snoozed")
    return f.reply is not None


# The row's own fields a briefing of it is written from.
ROW_VERSION_KEYS = ("type", "status", "deadline", "description", "last_action", "closes_on", "notes")
_WAITED = re.compile(r"\s*·?\s*Waiting \d+ days?")


def _digest(key: dict) -> str:
    return hashlib.sha256(json.dumps(key, sort_keys=True, default=str).encode()).hexdigest()[:16]


def row_version(row: dict | None) -> str:
    """A digest of what a briefing of the row is written from: its own fields,
    its thread's record (what each side wrote and when), the reply queue's
    record and a close proposal; never anything that moves with the clock.
    The deeper briefing is stored against it, at ingest from the row as the
    ledger reads it (ledger.get_entry), and is stale once it differs. A
    brief refreshed with the same facts keeps it."""
    row = row or {}
    thread = row.get("thread_brief") if isinstance(row.get("thread_brief"), dict) else {}
    queued = row.get("reply_queue") if isinstance(row.get("reply_queue"), dict) else {}
    prop = row.get("close_proposal")
    return _digest({"row": {k: row.get(k) for k in ROW_VERSION_KEYS},
                    "thread": {k: thread.get(k) for k in THREAD_KEYS}, "queued": queued,
                    "proposal": prop.get("why") if isinstance(prop, dict) else bool(prop)})


def version(f: Found) -> str:
    """The item's own digest: its row's (row_version), the list's words for
    it, the reply-queue entry, the owner's word on the thread, the
    request and the mail thread it stands for. An act on an item whose
    version moved since the app read it is refused. How long it has waited
    is left out: the clock alone never changes it."""
    reply, req = f.reply or {}, f.request or {}
    item = {k: f.item.get(k) for k in ("kind", "label", "title", "kept", "due", "href", "link", "by", "at")}
    item["detail"] = _WAITED.sub("", str(f.item.get("_detail", f.item.get("detail")) or ""))
    return _digest({
        "item": item, "row": row_version(f.row), "row_keys": {k: (f.row or {}).get(k) for k in ROW_KEYS},
        "queued": _queued(f), "said": _owner_said(f),
        "thread": {k: reply.get(k) for k in THREAD_KEYS} if not _thread(f) else {},
        "reply": {k: reply.get(k) for k in ("since", "ask", "subject", "from", "from_name")},
        "request": {k: req.get(k) for k in ("updated_at", "kind", "text", "what", "who", "when", "waiting",
                                            "keep_level")},
        "keep": f.keep, "conv": f.conv})


# ── the quick briefing ──────────────────────────────────────────────

def _today(src) -> date:
    return datetime.fromtimestamp(src.now, src.zone).date()


def _date_of(value: Any) -> date | None:
    raw = str(value or "").strip()[:10]
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def _day_words(d: date, today: date) -> str:
    """"today", "tomorrow", "yesterday", a weekday within a week either way,
    else "November 30"."""
    gap = (d - today).days
    if gap in (0, 1, -1):
        return ("today", "tomorrow", "yesterday")[gap]
    if abs(gap) < 7:
        return d.strftime("%A")
    return f"{d.strftime('%B')} {d.day}"


def _when(d: date, today: date) -> str:
    """"today", "tomorrow", "yesterday", "on Monday", "on November 30"."""
    word = _day_words(d, today)
    return word if word in ("today", "tomorrow", "yesterday") else f"on {word}"


def _due_words(d: date | None, today: date) -> str:
    if d is None:
        return ""
    if d < today:
        return f"Overdue since {_day_words(d, today)}."
    return f"Due {_day_words(d, today)}."


def _ago(ts: float | None, src) -> str:
    """"today", "yesterday", "3 days ago" on the owner's clock."""
    if ts is None:
        return ""
    days = (_today(src) - datetime.fromtimestamp(ts, src.zone).date()).days
    return "today" if days <= 0 else "yesterday" if days == 1 else f"{days} days ago"


def _since_words(ts: float | None, src) -> str:
    """"It came in today.", "It has waited since Friday."."""
    if ts is None:
        return ""
    d, today = datetime.fromtimestamp(ts, src.zone).date(), _today(src)
    if d >= today:
        return "It came in today."
    return f"It has waited since {_day_words(d, today)}."


def _who(f: Found) -> str:
    """Who wrote: the sender's name, else the address, else "". Never one of
    the thread brief's `people`, since the mail may only name them. A reply
    owed to another writer than the row's takes no name from the row."""
    reply, row = f.reply or {}, f.row or {}
    a, b = (str(x.get(k) or "").lower() for x, k in ((reply, "from"), (row, "from_email")))
    other = f.item.get("kind") in ("reply", "question") and a and b and a != b
    name = reply.get("from_name") or ("" if other else row.get("from_name"))
    return _plain(name or reply.get("from") or row.get("from_email"), 60)


def _subject(f: Found) -> str:
    return _plain((f.reply or {}).get("subject") or _thread(f).get("subject"), 100)


def _set_aside(d: date, today: date) -> str:
    """"today", "yesterday", "on Monday" (this past week), "on November 3"."""
    days = (today - d).days
    if days <= 0:
        return "today"
    if days == 1:
        return "yesterday"
    return f"on {d.strftime('%A')}" if days < 7 else f"on {d.strftime('%B')} {d.day}"


def _standing(f: Found, src) -> list[str]:
    """Where it stands: how long it has waited, the owner's last message and
    his earlier word, what Tacitus did, a close it proposed, a meeting asked."""
    hs = _hs()
    out: list[str] = []
    reply, row, thread, queued = f.reply or {}, f.row or {}, _thread(f), _queued(f)
    held = hs._ts(f.item.get("_held"))
    if held:
        d = datetime.fromtimestamp(held, src.zone).date()
        mail = bool(row.get("conversation_id") or row.get("kept_received") or _thread(f))
        out += [f"You set it aside {_set_aside(d, _today(src))}.",
                HOLD_BACK[(mail, _ledger().hold_date_counts(row))]]
    if f.item.get("kind") in ("reply", "question") and reply:
        age = int(reply.get("age_days") or 0)
        out.append("It came in today." if age <= 0 else
                   f"It has waited {hs._n(age, 'day')} for your reply.")
    other = belongs_with(f, src)
    if other:
        out.append(belongs_line(other, src))
    mine = hs._ts(thread.get("last_from_user"))
    if mine:
        out.append(f"You last wrote on it {_ago(mine, src)}.")
    wait = thread.get("waiting_on_reply") if isinstance(thread.get("waiting_on_reply"), dict) else {}
    if wait.get("since"):
        out.append("You asked them something and wait for their answer.")
    said = _owner_said(f)
    if said:
        out.append(_said_line(said))
    outcome = queued.get("outcome")
    note = _plain(queued.get("note"), SAID_MAX)
    if outcome == "drafted":
        out.append(f"{_brand.assistant()} made a draft for it.")
    elif outcome == "blocked" and note:
        out.append(f"{_brand.assistant()} could not write it: {note}")
    elif outcome == "left" and note:
        out.append(f"{_brand.assistant()} found no reply was needed: {note}")
    prop = row.get("close_proposal") if isinstance(row.get("close_proposal"), dict) else None
    if prop:
        why = _plain(prop.get("why"), SAID_MAX)
        out.append(f"{_brand.assistant()} thinks it is done: {why}" if why else f"{_brand.assistant()} thinks it is done.")
    sched = str(thread.get("scheduling") or reply.get("scheduling") or "none")
    agreed = agreed_time(thread, src)
    if agreed:
        at = datetime.fromisoformat(agreed.replace("Z", "+00:00"))
        at = (at if at.tzinfo else at.replace(tzinfo=src.zone)).astimezone(src.zone)
        noon = "AM" if at.hour < 12 else "PM"
        out.append(f"They picked {_day_words(at.date(), _today(src))} at {hs.clock(at.timestamp(), src.zone)} {noon}.")
    elif sched not in ("", "none"):
        times = thread.get("offered_times") or []
        out.append(f"They offered {hs._n(len(times), 'time')} to meet." if times and sched != "confirmation"
                   else "It is about a meeting.")
    last = _last_step(row.get("last_action"), src)
    if last and not outcome and len(out) < STANDING_MAX:
        out.append(last)
    return out[:STANDING_MAX]


_DATED = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:[T ][\d:.]+Z?)?\s*[:-]\s*")


# A last action that is a lane's bookkeeping, not a step the owner would
# name: a tool's tag at its end ("(reconcile)"), an id, a hash, a path, a
# shouted word, or a code closer's note.
_NOT_A_STEP = re.compile(
    r"\([a-z_ -]{3,20}\)\.?$|\b(?=[A-Za-z0-9_=+/-]*\d)[A-Za-z0-9_=+/-]{16,}|\b[0-9a-f]{7,40}\b|[~/]\w+/|"
    r"^(?:auto|co-closed|closed|reopened)\b|\bsnooze|\bskipped\b", re.I)
_SHOUTED = re.compile(r"\b[A-Z]{5,}\b")
_LANE_TAG = re.compile(r"\([a-z_ -]{3,20}\)\.?$")
_ISO_DAY = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_FIRST_SENTENCE = re.compile(r"^(.+?[.!?])(?:\s|$)")


def _last_step(text: Any, src) -> str:
    """The row's last action as one plain sentence: "Last step yesterday:
    asked the committee for its template." (its leading date in day words);
    '' for a lane's bookkeeping (_NOT_A_STEP), which the owner never named."""
    raw = " ".join(str(text or "").split())
    if not raw:
        return ""
    when = ""
    m = _DATED.match(raw)
    if m:
        d = _date_of(m.group(1))
        raw = raw[m.end():]
        if d is not None:
            when = f" {_when(d, _today(src))}"
    raw = _a_step(raw)
    return _sentence(f"Last step{when}: {raw}", SAID_MAX + 30) if raw else ""


def _a_step(raw: str) -> str:
    """The first sentence of a note the EA wrote, when it reads as plain
    words; '' for a lane's bookkeeping (_NOT_A_STEP and the rest)."""
    if not raw or _LANE_TAG.search(raw):
        return ""
    first = _FIRST_SENTENCE.match(raw)
    raw = first.group(1) if first else raw
    if not raw or len(raw) > SAID_MAX or _NOT_A_STEP.search(raw) or _SHOUTED.search(raw) \
            or _ISO_DAY.search(raw) or raw.count("(") != raw.count(")") or raw.count("'") % 2:
        return ""
    return _plain(second_person(raw, owner_names()), SAID_MAX)


# ── the owner in the third person ────────────────────────────────────
# The EA writes its notes about the owner by name ("Chris confirmed the
# date."); the card speaks to him: "You confirmed the date." Code rewrites
# the name (the profile's, at a word boundary) to "you", and a subject's
# verb to agree with it, for the common verbs; a note it cannot rewrite
# cleanly is not shown. The stored note is never changed.

_BE_HAVE_DO = {"is": "are", "was": "were", "has": "have", "does": "do", "isn't": "aren't",
               "wasn't": "weren't", "hasn't": "haven't", "doesn't": "don't"}
_PRESENT = {w + "s": w for w in (
    "ask", "want", "need", "say", "plan", "think", "prefer", "agree", "expect", "owe", "know", "write",
    "send", "approve", "like", "hope", "intend", "lead", "review", "keep", "get", "make", "take", "give",
    "see", "decline", "confirm", "request", "handle", "own", "attend", "join", "sign", "chair", "serve",
    "use", "mean", "plan", "read", "hold", "help", "share", "check", "call", "meet", "visit", "travel",
    "return", "accept", "remember", "recall", "insist", "suggest", "propose", "offer", "promise")}
_PRESENT.update({"goes": "go", "teaches": "teach", "wishes": "wish", "reaches": "reach",
                 "watches": "watch", "finishes": "finish", "replies": "reply", "tries": "try",
                 "applies": "apply", "carries": "carry"})
_PAST = frozenset("said made sent wrote took gave got went told met put read set left kept thought "
                  "found chose spoke saw came ran paid heard held built brought bought began forgot "
                  "knew sat stood won lost meant led drove flew rode understood".split())
_MODALS = frozenset("will would can could should may might must shall won't can't couldn't wouldn't "
                    "shouldn't didn't".split())
_ADVERBS = frozenset("also still then now already just later again first never often".split())
_THIRD = re.compile(r"\b(?:he|him|his|himself)\b", re.I)
_PROFILE_TTL_S = 300
_PROFILE: dict = {}


def owner_names() -> tuple[str, ...]:
    """The owner's full name and first name from user-profile.json (read
    with the resident's access, as the file is in the resident's space);
    () when it cannot be read."""
    import time as _time
    now = _time.monotonic()
    if _PROFILE and now - _PROFILE.get("at", 0) < _PROFILE_TTL_S:
        return _PROFILE["names"]
    names: tuple[str, ...] = ()
    try:
        if __package__:
            from . import resident_io
        else:
            import resident_io
        text = resident_io.read_text(_hs()._ea_dir() / "config" / "user-profile.json")
        prof = json.loads(text) if text else {}
        if __package__:
            from . import institution
        else:
            import institution
        email = institution.own_address(prof)
        name = " ".join(str(prof.get("name") or "").split())
        first = name.split(" ")[0] if name else ""
        if len(first) >= 2 and first.isalpha():
            names = tuple(dict.fromkeys(x for x in (name, first) if x))
    except Exception as e:
        log.debug("home: the owner's name could not be read: %s", e)
        email = ""
    _PROFILE.update(at=now, names=names, email=email)
    return names


def _verb(word: str) -> str | None:
    """`word` as it reads after "You" (its trailing stop kept), or None
    when it is not a verb this knows."""
    core = word.rstrip(",;:.")
    tail, low = word[len(core):], core.lower()
    if low in _BE_HAVE_DO:
        return _BE_HAVE_DO[low] + tail
    if low in _PRESENT:
        return _PRESENT[low] + tail
    if low in _PAST or low in _MODALS or (low.endswith("ed") and len(low) > 3):
        return word
    return None


_NEXT_WORDS = re.compile(r"(\s+)(\S+)(?:(\s+)(\S+))?")


def second_person(text: str, names: tuple[str, ...] = ()) -> str:
    """`text` with the owner's name as "you": "Chris confirmed" -> "You
    confirmed", "Chris asks" -> "You ask", "asks Chris to" -> "asks you
    to", "Chris's" -> "your". '' when a use cannot be rewritten cleanly: a
    subject whose verb is not one this knows, or "he", "him" or "his" left
    after he was the subject. `text` unchanged when it does not name him."""
    if not names or not text:
        return text
    pat = re.compile(r"\b(?:" + "|".join(re.escape(n) for n in names) + r")(?:'s|\u2019s|')?(?![\w'])")
    if not pat.search(text):
        return text
    out: list[str] = []
    pos, subject = 0, False
    for m in pat.finditer(text):
        if m.start() < pos:
            continue
        out.append(text[pos:m.start()])
        so_far = "".join(out)
        cap = not so_far.strip() or bool(re.search(r"[.!?]\s*$", so_far))
        at_start = cap or bool(re.search(r"[;:]\s*$", so_far))
        if m.group(0).endswith(("'s", "\u2019s", "'")):
            alone = not re.match(r"\s*[A-Za-z0-9]", text[m.end():])  # "not Chris's." -> "not yours."
            out.append(("Your" if cap else "your") + ("s" if alone else ""))
            pos = m.end()
            continue
        if not at_start:
            out.append("you")
            pos = m.end()
            continue
        nxt = _NEXT_WORDS.match(text, m.end())
        if not nxt:
            return ""
        first = nxt.group(2)
        if first.lower().rstrip(",;:") in _ADVERBS and nxt.group(4):
            verb = _verb(nxt.group(4))
            words = f"{nxt.group(1)}{first}{nxt.group(3)}{verb}" if verb else None
        else:
            verb = _verb(first)
            words = f"{nxt.group(1)}{verb}" if verb else None
            nxt_end = nxt.start(3) if nxt.group(3) else nxt.end()
        if words is None:
            return ""
        out.append(("You" if cap else "you") + words)
        pos = nxt.end() if first.lower().rstrip(",;:") in _ADVERBS and nxt.group(4) else nxt_end
        subject = True
    out.append(text[pos:])
    result = "".join(out)
    if subject and _THIRD.search(result):
        return ""
    return result


def _next(f: Found, src=None) -> str:
    """What Tacitus would do next, chosen by code from the row's type and
    state; '' when nothing fits."""
    kind = f.item.get("kind")
    row, thread, queued = f.row or {}, _thread(f), _queued(f)
    reply = f.reply or {}
    if kind == "request":
        # one line on what the card's button does, the card under it
        card = card_of(f) or {}
        if not card or (f.request or {}).get("kind") == "status":
            return ""  # a notice says what it is; an answered card's status line says what happened
        ck, word = str(card.get("kind") or ""), _button_word(card)
        if ck in ("send", "bulk", "schedule"):
            return f"Nothing goes out until you tap {word or 'Send'}."
        if ck in ("event", "event_update", "event_delete"):
            return f"Your calendar does not change until you tap {word}." if word else \
                "Your calendar does not change until you tap its button."
        return f"Nothing happens until you tap {word}." if word and ck in GATED_CARDS else ""
    if kind == "question":
        return f"Once you answer, {_brand.assistant()} writes the reply. You check it before it goes."
    work = _work(f)
    if kind == "reply":
        if work:
            return WORK_NEXT[work]
        if queued.get("outcome") == "drafted":
            return "Bring its draft back for your Send."
        sched = str(thread.get("scheduling") or reply.get("scheduling") or "none")
        if sched == "proposes-times" and thread.get("offered_times"):
            return "Draft a reply that takes one of the times they offered, if your calendar is free."
        if sched == "confirmation":
            # what they confirmed is a time (the invite is next) or something else
            return INVITE_NEXT if src is not None and agreed_time(thread, src) else \
                "Draft a short reply for you to check. Nothing goes out without your Send."
        if sched not in ("", "none"):
            return "Draft a reply with times from your calendar."
        return "Draft a short reply for you to check. Nothing goes out without your Send."
    if kind == "proposal":
        return "Close it once you say it is done."
    if kind == "item":
        if isinstance(row.get("close_proposal"), dict):
            return "Close it once you say it is done."
        if _ledger().is_waiting(row):
            return "Wait for their answer. It stays off your list until then."
        if src is not None and agreed_time(thread, src):
            return INVITE_NEXT
        if str(thread.get("scheduling") or "none") not in ("", "none", "confirmation"):
            return "Find times on your calendar once you start it."
        if work in ITEM_WORK_NEXT:
            return ITEM_WORK_NEXT[work]
        return ""  # nothing it does on its own: no line that says so
    return ""


# What Tacitus would do next for a request that needs work, not only an
# email (mail_completion.response_mode, #334's signal): on a reply, and on
# a to-do. "other" is a row whose type is work the owner delivers
# (ledger.types_with("deliverable"), not a reply type) with no clearer mode.
WORK_NEXT = {"submission": f"This needs a submission, not just a reply. Ask {_brand.assistant()} to start it.",
             "form": f"This needs a form filled in, not just a reply. Ask {_brand.assistant()} to start it.",
             "document": f"This needs a document written, not just a reply. Ask {_brand.assistant()} to start it.",
             "other": f"This needs work, not just a reply. Ask {_brand.assistant()} to start it."}
ITEM_WORK_NEXT = {"submission": "Work on the submission with you once you start it.",
                  "form": "Fill in the form with you once you start it.",
                  "document": "Write the document with you once you start it."}


def _work(f: Found) -> str:
    """The work the request asks for beyond an email: submission, form,
    document, other; '' for none."""
    row = dict(f.row or {})
    if not row and f.reply:
        row = {"ask": f.reply.get("ask"), "state": f.reply.get("state"), "type": f.reply.get("type")}
    if not row:
        return ""
    try:
        if __package__:
            from . import mail_completion
        else:
            import mail_completion
        mode = mail_completion.response_mode(row)
    except Exception:
        mode = "unknown"
    if mode in ("submission", "form", "document", "other"):
        return mode
    led = _ledger()
    rtype = led.canonical_type(row.get("type"))
    if rtype in led.types_with("deliverable") and rtype not in led.types_with("closes_on_reply"):
        return "other"
    return ""


def pending_rows() -> dict[str, str]:
    """{ledger id: choice} for the Done, No reply needed, Waiting and Later on
    Home that wait for their undo window, read from Home's store by another
    owner process (the briefing's pre-send review), so it treats them as
    done: the choice is the owner's, and it is written within seconds. {}
    when this process is not the owner's or the store cannot be read."""
    try:
        if __package__:
            from . import chat_notify as _cn, owner_trust
        else:
            import chat_notify as _cn
            import owner_trust
        if not owner_trust.is_owner_process():
            return {}
        # the web chat's store as the chat package finds it for the owner
        # (chat._web_store_path): the block's store_path, else the private dir's
        try:
            web = _cn._web_cfg()
        except Exception:  # no chat settings: the default place
            web = {}
        path = Path(str(web["store_path"])) if web.get("store_path") else \
            owner_trust.private_dir() / STORE_FILE
        if not path.exists():
            return {}
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
        try:
            got = conn.execute("SELECT value FROM meta WHERE key = ?", ("home:" + Acts.STORE,)).fetchone()
        finally:
            conn.close()
        acts = json.loads(got[0]) if got and got[0] else {}
    except Exception as e:
        log.debug("home: the choices that wait for an undo could not be read: %s", e)
        return {}
    return {str(v["lid"]): str(v["op"]) for v in (acts.values() if isinstance(acts, dict) else [])
            if isinstance(v, dict) and v.get("lid") and v.get("op") in DEFERRED}


# The item kinds that stand for a work case: a letter, or a case of any
# other kind (case_surface).
CASE_ITEMS = ("letter", "case")


def _case(f: Found):
    """(case_surface, the case a `letter` or `case` item stands for) or
    (module, None)."""
    if __package__:
        from . import case_surface as cs
    else:
        import case_surface as cs
    cid = str(f.item.get("_case") or "")
    if not cid:
        return cs, None
    kinds = ["letter"] if f.item.get("kind") == "letter" else cs.other_kinds()
    return cs, cs.find(cs.load_cases(kinds=kinds), cid)


def _which(f: Found, src) -> dict | None:
    """The open "which one was it?" question a `which` item stands for."""
    if __package__:
        from . import case_surface as cs
    else:
        import case_surface as cs
    qid = str(f.item.get("_question") or "")
    found = getattr(src, "questions", None)
    return next((q for q in (cs.part_questions() if found is None else found)
                 if str(q.get("id") or "") == qid), None) if qid else None


def brief(f: Found, src) -> dict:
    """The quick briefing: {"what", "asked", "due", "standing", "next"}, each
    "" (or []) where nothing is known. A kept item has none of it."""
    out = {"what": "", "asked": "", "due": "", "standing": [], "next": ""}
    if f.keep:
        return out
    if f.item.get("kind") == "which":
        out["what"] = "A delivery notice matches more than one of your open requests."
        out["standing"] = ["Nothing is marked done until you answer."]
        return out
    if f.item.get("kind") == "room":
        made = f.item.get("_made")
        day = _when(datetime.fromtimestamp(float(made), src.zone).date(), _today(src)) if made else ""
        out["what"] = _sentence(f"{f.item.get('title') or 'This'} is a new project. It has no room yet")
        out["standing"] = [x for x in (f"It was added {day}." if day else "",
                                       "A room keeps the talk about one project in one place.") if x]
        out["next"] = f"Open a room makes it now. If you tap Not now, {_brand.assistant()} does not ask again."
        return out
    if f.item.get("kind") == "conversation":
        out["what"] = "A conversation waits for your answer."
        out["standing"] = [x for x in (_sentence(f.item.get("detail")) if f.item.get("detail") else "",
                                       "It has been quiet for a week." if f.item.get("_stale") else "") if x]
        out["next"] = f"Tell {_brand.assistant()} sends your note to it. Done takes it off your list."
        return out
    if f.item.get("kind") in CASE_ITEMS:
        cs, case = _case(f)
        if not case:
            return out
        try:
            news = cs.news(case, src.rows or {}, now=datetime.fromtimestamp(float(src.now), timezone.utc))
        except Exception:
            news = []
        return cs.home_brief(case, _today(src), news=news)
    hs = _hs()
    kind = f.item.get("kind")
    today = _today(src)
    row, thread, reply = f.row or {}, _thread(f), f.reply or {}
    who, subject = _who(f), _subject(f)
    if kind == "request":
        # A card shows in the item (`req`, shape): its title, To, Subject and
        # body say what it is, the head says who, and the project is the
        # head's colour tag. The briefing adds only what the card does not:
        # when it is due, how long it has waited (never "today"), and one line
        # on what its button does. A request with no card (a notice) says
        # what it is.
        req = f.request or {}
        if not card_of(f):
            action, what = _plain(req.get("action"), 40), _plain(req.get("what") or req.get("text"), 120)
            who_ = _plain(req.get("who"), 80)
            out["what"] = _sentence(": ".join(x for x in (action, what) if x)
                                    + (f", {who_[0].lower() + who_[1:]}" if who_ else ""))
        if req.get("why") in ("due", "starts") and req.get("at"):
            d = datetime.fromtimestamp(float(req["at"]), src.zone).date()
            out["due"] = _due_words(d, today) if req["why"] == "due" else \
                f"It starts {_when(d, today)} at {hs.clock(float(req['at']), src.zone)}."
        posted = hs._ts(req.get("posted_at"))
        if posted and datetime.fromtimestamp(posted, src.zone).date() < today:
            out["standing"] = [_since_words(posted, src)]
        out["next"] = _next(f, src)
        return out
    if kind in ("closed", "answered"):
        at = f.item.get("at")
        clock = hs.clock(float(at), src.zone) if at else ""
        by = "You" if f.item.get("by") == "you" else _brand.assistant()
        out["what"] = {"closed": f"{by} closed it at {clock}.",
                       "answered": f"You answered it at {clock}."}[kind]
        note = _a_step(" ".join(str((f.closed or {}).get("last_action") or "").split()))
        if note and kind == "closed":
            out["standing"] = [_sentence(f"Why: {note}", SAID_MAX + 6)]
        return out
    title = _plain(f.item.get("title"), 120)
    if subject and subject.lower() == title.lower():
        subject = ""  # the title says it already
    if kind == "reply":
        out["what"] = _sentence(f"A reply you owe {who or 'them'}" + (f' about "{subject}"' if subject else ""))
    elif kind == "question":
        out["what"] = _sentence(f"{_brand.assistant()} needs your answer before it writes to {who or 'them'}"
                                + (f' about "{subject}"' if subject else ""))
    else:
        rtype = _ledger().canonical_type(row.get("type")) if row else ""
        head = TYPE_WORDS.get(rtype, "Something to do")
        out["what"] = _sentence(f"{head}, from {who}" if who and not _ledger().is_waiting(row) else head)
    ask = thread.get("ask") or reply.get("ask")
    if not ask and kind == "item" and not thread:
        ask = row.get("notes")
    out["asked"] = _sentence(ask) if ask else ""
    out["due"] = _due_words(_due_day(f, src), today)
    out["standing"] = _standing(f, src)
    out["next"] = _next(f, src)
    turn = f.turn or {}
    if turn.get("state") == "writing":
        out["next"] = _hs().WRITING_LINE
    elif turn.get("state") == "failed":
        why = _plain(turn.get("why"), SAID_MAX)
        out["standing"] = ([f"The reply was not drafted: {why}" if why else "The reply was not drafted."]
                           + out["standing"])[:STANDING_MAX]
    return out


def _due_day(f: Found, src) -> date | None:
    """The day the quick briefing's due line names: a row's own date (its
    deadline, its thread's, else the list's), a request's due time, a work
    case's next date (the list's date for it, case_surface.home_items);
    None for a card that starts (its line adds the hour) and for every
    other kind."""
    kind = f.item.get("kind")
    if kind == "request":
        req = f.request or {}
        if req.get("why") == "due" and req.get("at"):
            return datetime.fromtimestamp(float(req["at"]), src.zone).date()
        return None
    if kind in CASE_ITEMS:
        due = f.item.get("due")
        return datetime.fromtimestamp(float(due), src.zone).date() if due is not None else None
    if kind in ("closed", "answered", "which", "room", "conversation"):
        return None
    row, thread = f.row or {}, _thread(f)
    due = _date_of(row.get("deadline")) or _date_of(thread.get("deadline"))
    if due is None and f.item.get("due"):
        due = datetime.fromtimestamp(float(f.item["due"]), src.zone).date()
    return due


# How long a reply waited, as the quick briefing says it (_standing).
WAITED = re.compile(r"^It has waited \d+ days? for your reply\.$")


def _bare(text: Any) -> str:
    return " ".join(str(text or "").split()).rstrip(".").lower()


def under_head(b: dict, f: Found, src) -> dict:
    """The quick briefing as the app shows it under the item's head (its
    title, and the reason the list gives beside it: Found.why), less what
    the head says: `what` where the title says it, the due line where the
    reason names its day ("Due Friday", "Overdue 2 days"), and how long a
    reply waited where the reason says so ("Waiting 4 days"). A work
    case's progress ("3 of 9 letters submitted.") stays: the head has no
    count. The whole briefing stays on the Found (f.brief) for what a
    conversation about the item opens with."""
    out = {**b, "standing": list(b.get("standing") or [])}
    what, title = _bare(out.get("what")), _bare(f.item.get("title"))
    if what and title and what in title:
        out["what"] = ""
    if out.get("due") and f.why_day is not None and _due_day(f, src) == f.why_day:
        out["due"] = ""
    if f.why_kind == "waiting":
        out["standing"] = [x for x in out["standing"] if not WAITED.match(str(x))]
    return out


def _writing(f: Found) -> bool:
    return (f.turn or {}).get("state") == "writing"


# ── the choices ─────────────────────────────────────────────────────

def later_choice(today: date) -> dict:
    """Later with its days: tomorrow, Monday (when that is not tomorrow) and
    a day the owner picks (`arg` "date" asks the app for one)."""
    tomorrow = today + timedelta(days=1)
    monday = today + timedelta(days=(7 - today.weekday()) or 7)
    opts = [{"arg": "tomorrow", "label": "Tomorrow", "day": tomorrow.isoformat()}]
    if monday != tomorrow:
        opts.append({"arg": "monday", "label": "Monday", "day": monday.isoformat()})
    opts.append({"arg": "date", "label": "Pick a date", "min": tomorrow.isoformat(),
                 "max": (today + timedelta(days=LATER_MAX_DAYS)).isoformat()})
    return {"id": "later", "label": "Later", "input": "later", "options": opts}


def noting(f: Found, src) -> bool:
    """The item takes a note (the note box in place of Draft with my words
    and Ask, and with one list of Draft): a kind in NOTE_KINDS, or a Send
    card (its words change that draft), never while its reply is being
    written. A kept item takes one too: what goes with it is code's fixed words
    (note_info), and its turn reads the mail as the keep level lets it."""
    return talking(src) and (f.item.get("kind") in NOTE_KINDS or bool(draft_of(f))) and not _writing(f)


def draft_of(f: Found) -> dict:
    """The draft on the item's live Send card, from the card's own buttons:
    {"id", "provider", "account", "thread": (channel, thread) of the
    conversation that wrote it}; {} for any other item."""
    card = card_of(f) or {}
    if card.get("kind") != "send" or (f.request or {}).get("kind") != "card":
        return {}
    for a in card.get("actions") or []:
        v = a.get("value") if isinstance(a, dict) else None
        if isinstance(v, dict) and v.get("draft_id"):
            return {"id": str(v["draft_id"]), "provider": str(v.get("email_system") or "outlook"),
                    "account": str(v.get("gmail_email") or ""),
                    "thread": (str(v.get("ea_channel") or ""), str(v.get("thread_ts") or ""))}
    return {}


def agreed_time(thread: dict, src) -> str:
    """The one time the thread's record says the other side took (its
    latest message from them is a "confirmation" with one dated time,
    still ahead), as the record gives it; '' otherwise. A confirmation of
    something else (a talk slot, a room, attendance) names no time."""
    if str(thread.get("scheduling") or "") != "confirmation":
        return ""
    times = [str(t).strip() for t in thread.get("offered_times") or [] if str(t or "").strip()]
    if len(times) != 1 or "T" not in times[0]:
        return ""
    try:
        at = datetime.fromisoformat(times[0].replace("Z", "+00:00"))
    except ValueError:
        return ""
    if at.tzinfo is None:
        at = at.replace(tzinfo=src.zone)
    return times[0] if at.timestamp() > float(src.now) else ""


def _calendar_only_read() -> bool:
    if __package__:
        from . import accounts
    else:
        import accounts
    return bool(accounts.calendar_write_refusal(owner=True))


def _in_outlook() -> bool:
    """The user's mail opens in Outlook; another mailbox has no link to open."""
    try:
        import keep_gate
    except ModuleNotFoundError:
        from preprocessor import keep_gate
    return keep_gate.mail_app() == "Outlook"


def meeting_tap(f: Found, src) -> str:
    """One list: the fixed note the opened item offers for its meeting:
    "times" (Reply with times) where the thread's record asks to meet, the
    other side offers times or asks to move one; "invite" (Send an invite)
    where it carries the one time they took (agreed_time); '' otherwise.
    Only on an open reply, question with a reply behind it, or to-do with
    a mail thread that the owner has not answered since, never on a kept
    one, with no draft waiting for his Send, and not while a note's turn
    runs on it or after that tap's turn answered today. "invite" only where
    the main calendar takes events (accounts.calendar_write_refusal)."""
    kind = f.item.get("kind")
    if f.keep or not f.conv or kind not in ("reply", "question", "item") or not _open_row(f):
        return ""
    if kind == "question" and f.reply is None:
        return ""
    thread = _thread(f)
    if thread.get("user_replied_after_latest") or _queued(f).get("outcome") == "drafted" \
            or _ledger().is_waiting(f.row or {}):
        return ""
    sched = str(thread.get("scheduling") or (f.reply or {}).get("scheduling") or "none")
    which = "times" if sched in ASKS_TO_MEET else "invite" if agreed_time(thread, src) else ""
    if which == "invite" and _calendar_only_read():
        return ""
    note = f.note or {}
    if note.get("state") == "working" or (note.get("tap") == which and note.get("state") != "failed"):
        return ""
    return which


def acts_of(got: list[dict]) -> list[dict]:
    """The choices that act with no model (ACT_IDS), in their row order."""
    return sorted((c for c in got if c.get("id") in ACT_IDS), key=lambda c: ACT_IDS.index(c["id"]))


def row_acts(src, hit: dict) -> list[dict]:
    """One list: the buttons on a list item's folded row: Done, Not done,
    Later, Later: waiting on them, No reply needed, where it offers them;
    [] for a kind that keeps its choices inside (ROW_KINDS)."""
    if not getattr(src, "one_list", False) or hit.get("kind") not in ROW_KINDS:
        return []
    try:
        return acts_of(choices(found(src, hit), src))
    except Exception as e:
        log.warning("home: the row's choices of %s could not be read: %s", hit.get("id"), e)
        return []


def commute_key(f: Found) -> str:
    """The item's key as the item registry spells it (commute.mark takes it)."""
    if __package__:
        from . import item_registry as reg
    else:
        import item_registry as reg
    return reg.key_of(case=str(f.item.get("_case") or ""), conv=f.conv, row=f.lid)


def _commute_mod():
    if __package__:
        from . import commute as mod
    else:
        import commute as mod
    return mod


def commute_choice(f: Found, src) -> list[dict]:
    """The commute's choice on an opened item, with Home's `commute` switch
    on: For my commute, or once marked, Not for my commute. [] otherwise."""
    if not getattr(src, "commute_on", False) or f.item.get("kind") not in COMMUTE_KINDS:
        return []
    key = commute_key(f)
    if not key:
        return []
    try:
        marked = _commute_mod().is_marked(key)
    except Exception as e:
        log.debug("home: the commute mark could not be read: %s", e)
        return []
    return [dict(UNCOMMUTE if marked else COMMUTE)]


def choices(f: Found, src) -> list[dict]:
    """The code-built choices, in their order, then the commute's. An item
    that may belong with an open row (belongs_with) offers Same matter and
    Not the same before Not mine."""
    got = _choices(f, src)
    if got and f.lid and not f.keep and f.item.get("kind") in NOT_MINE_KINDS and _open_row(f):
        # Ask stays the last, quiet choice
        at = len(got) - 1 if got[-1].get("id") == ASK["id"] else len(got)
        both = [dict(SAME_MATTER), dict(NOT_SAME)] if belongs_with(f, src) else []
        got = got[:at] + both + [dict(NOT_MINE)] + got[at:]
    return got + commute_choice(f, src)


def keep_choice(f: Found, keep) -> tuple[list[dict], str]:
    """(the choice about the thread's privacy, the line that says why there
    is none) for the opened item: Show this thread on one that the hosted
    models may not read whole and a click can open (SHOW_KINDS), Keep it
    private again on any item of a thread the owner opened. `keep` is
    Hooks.keep; ([], "") without it."""
    if keep is None or not f.conv:
        return [], ""
    try:
        got = keep(f.conv, f.row or f.closed) or {}
    except Exception as e:
        log.warning("home: the thread's privacy could not be read: %s", e)
        return [], ""
    why = str(got.get("why") or "") if f.keep else ""
    if got.get("open"):
        return [dict(UNSHOW)], why
    if f.item.get("kind") not in SHOW_KINDS:
        return [], ""
    if got.get("can"):
        ask = SHOW_CONFIRM.format(names=got.get("names") or "A hosted model", files=SHOW_FILES if got.get("files") else "")
        return [dict(SHOW, confirm=ask)], ""
    return [], why


def _same_matter():
    if __package__:
        from . import same_matter as mod
    else:
        import same_matter as mod
    return mod


def belongs_with(f: Found, src) -> dict | None:
    """The open row this item may belong with ({"row", "why", "with"}), while
    its offer asks the owner (same_matter.live); None for a kept item, an
    item of another kind, or no offer."""
    if f.keep or not f.lid or f.item.get("kind") not in SAME_KINDS or not isinstance(f.row, dict):
        return None
    rows = src.rows or {}
    try:
        rec = _same_matter().live(f.row, rows)
    except Exception as e:
        log.warning("home: the offer of %s could not be read: %s", f.lid, e)
        return None
    other = rows.get(str(rec["with"])) if rec else None
    if not isinstance(other, dict) or _hs().is_kept(other.get("keep_level")):
        return None
    return {"row": other, "why": str(rec.get("why") or ""), "with": str(rec["with"])}


def belongs_line(other: dict, src) -> str:
    """The item's line for its offer: the other row's title and why."""
    row = other["row"]
    made = _date_of(row.get("created_at") or row.get("date_identified"))
    when = _when(made, _today(src)) if made else "earlier"
    why = SAME_WHY.get(other["why"], SAME_WHY["sender"]).format(when=when)
    title = _plain(row.get("description"), 100) or "another item"
    return _sentence(f'It may belong with "{title}": {why}', SAID_MAX + 120)


def _choices(f: Found, src) -> list[dict]:
    """The code-built choices, in their order; the deeper briefing's steps
    go after them. With a note (noting) no choice starts a turn: Draft,
    Draft with my words, an answer and Ask are the note's."""
    kind = f.item.get("kind")
    today = _today(src)
    note = noting(f, src)
    if kind == "request":
        return [_open_choice(f, src)]
    if kind == "answered":
        return [_open_choice(f, src)] if f.item.get("href") else []
    if kind == "closed":
        return [dict(REOPEN)] if f.lid and not f.keep else []
    if kind in CASE_ITEMS:
        # a work case's own answers (case_surface.home_choices): no mail
        # text in them, so a kept case has them too, in fixed words; Ask
        # last, but never on a kept case. Open it in Action requests only
        # where its card is (none with one list).
        cs, case = _case(f)
        got = cs.home_choices(case, today, f.keep or "full") if case else []
        got = [c for c in got if c.get("id") != OPEN["id"] or f.item.get("href")]
        return got + ([dict(ASK)] if got and not f.keep and not note else [])
    if kind == "conversation":
        # what Needs you listed (one list): done with it; the note goes to it
        return [dict(DONE)] if note else [dict(START), dict(DONE)]
    if kind == "which":
        if __package__:
            from . import case_surface as cs
        else:
            import case_surface as cs
        q = _which(f, src)
        return cs.which_choices(q) if q else []
    if kind == "room":
        return [dict(OPEN_ROOM), dict(NOT_NOW)] if f.item.get("_project") else []
    acts = _open_row(f)
    if kind == "proposal":
        # the close card's answers, here (one list): Done waits for its Undo
        return ([dict(DONE, style="primary"), dict(NOT_DONE)] if acts else []) + \
            ([] if f.keep or note else [dict(ASK)])
    if f.keep:  # keep_gate's line alone: open it in Outlook, or settle it here
        return ([dict(OUTLOOK)] if f.conv and _in_outlook() else []) + \
            ([dict(DONE), later_choice(today)] if acts else [])
    if kind in ("reply", "question") and _writing(f):
        # its reply is being written: its Send card comes next
        return [] if talking(src) else [dict(ASK)]
    if note:
        # one list: what acts with no model, and a meeting thread's one fixed
        # note (meeting_tap); the note box does the rest
        tap = meeting_tap(f, src)
        taps = [dict(TIMES if tap == "times" else INVITE)] if tap else []
        if kind == "item":
            waits = _ledger().is_waiting(f.row or {})
            return ([dict(DONE), later_choice(today)] + ([] if waits else [dict(WAITING)]) + taps) if acts else []
        # Done: he answered it himself, where Tacitus did not see
        # beside Slack Draft stays: one tap, with no words to type
        return ([] if getattr(src, "one_list", False) or kind != "reply" else [dict(DRAFT)]) + (
            ([dict(DONE), later_choice(today)] + ([dict(NOT_NEEDED)] if kind == "reply" or _decision(f) else [])
             + taps) if acts else [])
    if kind == "reply":
        return [dict(DRAFT), dict(SAY)] + ([dict(DONE), later_choice(today), dict(NOT_NEEDED)] if acts else []) \
            + [dict(ASK)]
    if kind == "question":  # always the reply queue's decision
        picks = _picks(f)
        out = [{"id": f"answer:{i + 1}", "label": text} for i, text in enumerate(picks)]
        out.append({"id": "answer", "label": "Other answer" if picks else "Answer", "input": "text",
                    **({} if picks else {"style": "primary"})})
        return out + ([dict(DONE), later_choice(today), dict(NOT_NEEDED)] if acts else []) + [dict(ASK)]
    out = [dict(START)]
    if acts:
        waits = _ledger().is_waiting(f.row or {})
        out += [dict(DONE)] + ([] if waits else [dict(WAITING)]) + [later_choice(today)]
    return out


def card_of(f: Found) -> dict | None:
    """The card a request item opens with in place (its block as Action
    requests gives it, `req` in shape), or None for a request with no card
    (a notice) and for any other kind; an answered one (Done today) its
    status line."""
    req = f.request if f.item.get("kind") in ("request", "answered") and isinstance(f.request, dict) else {}
    card = req.get("card")
    return card if req.get("kind") in ("card", "status") and isinstance(card, dict) else None


def _button_word(card: dict) -> str:
    """The word on a card's main button ("Send", "Create", "Reschedule"):
    its primary action's label without its emoji, else the first action's."""
    acts = [a for a in card.get("actions") or [] if isinstance(a, dict)]
    main = next((a for a in acts if a.get("style") == "primary"), acts[0] if acts else {})
    return _plain(main.get("label"), 30)


def _open_choice(f: Found, src) -> dict:
    """Open it: in Action requests, or in its conversation for a card that
    lives there (the request's `elsewhere`, kept on the item as `_there`)."""
    return dict(OPEN_THERE) if f.item.get("_there") else dict(OPEN)


def _goto(f: Found) -> str:
    if f.item.get("href"):
        return str(f.item["href"])
    return ""


def item(src, ref: str, *, fe=None, pending: dict | None = None,
         mail: Callable[[str], list] | None = None, keep: Callable | None = None) -> dict | None:
    """The item as GET /api/home/item answers it, or None when Home does not
    list it now. `pending`: a choice that waits for its undo window (the item
    is shown with what it said, and no choices). `mail` reads a thread's
    messages (Home.mail): with one list, the item carries its mail
    (mail_part), read here, when it opens, and nowhere else. `keep` is
    Hooks.keep (keep_choice)."""
    f = find(src, ref)
    if f is None:
        return None
    out = shape(f, src, fe=fe, pending=pending, keep=keep)
    if mail is not None and not pending and getattr(src, "one_list", False):
        got = mail_part(f, mail, src)
        if got:
            out["mail"] = got
    return out


def shape(f: Found, src, *, fe=None, pending: dict | None = None, keep: Callable | None = None) -> dict:
    """The item as the app draws it; `deeper` is the hook's block, read at
    once (it never waits on a model, and never starts one)."""
    v = version(f)
    x = f.item
    every = choices(f, src)
    # one list: the choices that act with no model go on the folded row
    acts = acts_of(every) if getattr(src, "one_list", False) and x.get("kind") in ROW_KINDS else []
    f.brief = brief(f, src)
    out = {"ref": x["id"], "kind": x.get("kind"), "label": x.get("label") or "",
           "kept": f.keep, "title": x.get("title") or "", "detail": "" if f.keep else (x.get("detail") or ""),
           "version": v, "row_version": row_version(f.row) if f.row is not None else "",
           "brief": under_head(f.brief, f, src), "choices": [c for c in every if c not in acts]}
    if f.why:
        # the head's reason, as Today's row says it beside the title
        out["why"], out["why_kind"] = f.why, f.why_kind
    if acts:
        out["acts"] = acts
    goto = _goto(f)
    if goto:
        out["goto"] = goto
    thread = item_thread(f, fe)
    if thread:
        out["thread"] = thread
    card = card_of(f)
    if card is not None:
        # The request's own block, as GET /api/requests gives it: the app draws
        # the card in the item with its renderer and its route, whatever list
        # of requests it holds. The card is the item: no deeper briefing to
        # read beside it (the mail is in its fold, the draft on the card).
        out["req"] = f.request
        out["deeper"] = {"state": "off"}
        out["choices"] += [c for c in keep_choice(f, keep)[0] if c["id"] == UNSHOW["id"]]
        if noting(f, src):  # his words change this draft, in the conversation that wrote it
            out["note"] = {"open": True, "chips": [], "last": _last(f, fe)}
        elif f.note:
            out["note"] = {"open": False, "chips": [], "last": _last(f, fe)}
        return out
    if pending:
        out["choices"] = []
        out.pop("acts", None)
        out["pending"] = {"said": pending.get("said") or "", "undo": pending.get("token") or "",
                          "until": pending.get("due")}
        out["deeper"] = {"state": "none"}
        return out
    mine, why = keep_choice(f, keep)
    out["choices"] += mine
    if why:
        out["brief"]["next"] = why
    note = noting(f, src)
    # The deeper briefing reads every choice; with a note, also Draft with
    # my words, so a step that would draft stays, to fill the note box.
    out["deeper"] = deeper_state(fe, f, dict(out, choices=every + (
        [dict(SAY)] if note and not f.keep and x.get("kind") not in CASE_ITEMS else [])))
    # One Ask per card: the item's own choice (or its note) opens the
    # conversation the deeper briefing's Ask would.
    steps = out["deeper"].get("steps")
    if isinstance(steps, list) and (note or any(c.get("id") == ASK["id"] for c in every)):
        out["deeper"]["steps"] = [st for st in steps if not (isinstance(st, dict) and st.get("id") == "continue")]
    if note:
        out["note"] = note_block(f, src, fe, out)
    elif f.note:
        out["note"] = {"open": False, "chips": [], "last": _last(f, fe)}
    return out


def item_thread(f: Found, fe) -> dict | None:
    """{"channel", "thread_key"} of the item's one conversation, where the
    app shows its turns beside it (docs/webchat.md, The item's thread): a
    conversation item's own thread, the one kept for the item
    (item_threads), else the one its last note went to; None while it has
    none."""
    x = f.item
    if x.get("kind") == "conversation":
        ch, tk = (list(x.get("_thread") or []) + ["", ""])[:2]
        return {"channel": str(ch), "thread_key": str(tk)} if ch and tk else None
    if fe is not None:
        got = conversation(fe, thread_key(f))
        if got:
            return {"channel": got[0], "thread_key": got[1]}
    route = str((f.note or {}).get("route") or "")
    parts = route.split("/")
    if len(parts) == 3 and parts[0] == "#" and parts[1] and parts[2]:
        from urllib.parse import unquote
        return {"channel": unquote(parts[1]), "thread_key": unquote(parts[2])}
    got = _draft_thread(f, fe)
    return {"channel": got[0], "thread_key": got[1]} if got else None


def _draft_thread(f: Found, fe) -> tuple[str, str] | None:
    """The conversation that wrote the item's draft, for an item with none
    of its own: where the owner can write in it (never the web chat's own
    DM, which takes taps only) and it holds no other mail's card."""
    ch, tk = draft_of(f).get("thread") or ("", "")
    if not (ch and tk) or fe is None:
        return None
    try:
        row = _store(fe).channel(ch)
        if not row or row.get("archived") or (row.get("kind") == "dm" and getattr(fe, "one_list", False)):
            return None
        rows = _store(fe).thread(ch, tk)
    except Exception as e:
        log.debug("home: the conversation of a draft was not read: %s", e)
        return None
    convs = {str(a["value"].get("conversation_id") or a["value"]["draft_id"])
             for m in rows for a in (m.get("card") or {}).get("actions") or []
             if isinstance(a, dict) and isinstance(a.get("value"), dict) and a["value"].get("draft_id")}
    return (ch, tk) if rows and len(convs) < 2 else None


def note_block(f: Found, src, fe, out: dict) -> dict:
    """One list: the note box of an item that takes one: `open`, its quick
    answers (`chips`: a reply's Yes and No, a question's own picks, and the
    words of each deeper step that would start a turn, which leaves the
    steps) and the last note's turn (`last`). A chip fills the box; it
    never acts."""
    kind = f.item.get("kind")
    chips: list[str] = []
    if kind == "question" and not f.keep:  # a kept item's picks are words from its mail
        chips += _picks(f)
    elif kind in ("reply", "question"):
        chips += list(QUICK)
    steps = out["deeper"].get("steps")
    if isinstance(steps, list):
        keep = []
        for st in steps:
            fill = st.get("fill") if isinstance(st, dict) else ""
            if fill:
                chips.append(str(fill))
            else:
                keep.append(st)
        out["deeper"]["steps"] = keep
    seen: list[str] = []
    for c in chips:
        c = " ".join(str(c or "").split())[:CHIP_MAX]
        if c and c not in seen:
            seen.append(c)
    got = {"open": True, "chips": seen[:CHIPS_MAX]}
    last = _last(f, fe)
    if last:
        got["last"] = last
    return got


def _last(f: Found, fe) -> dict:
    """The item's last note as the app shows it: {"state", "asked", "said",
    "goto" (its conversation), "card" (its Send card, once drafted)}; {}
    with none."""
    n = f.note or {}
    if not n.get("state"):
        return {}
    out = {"state": str(n["state"]), "asked": _plain(n.get("asked"), NOTE_MAX),
           "said": str(n.get("said") or "")[:NOTE_SAID_MAX]}
    if n.get("tap") in TAPS:
        out["tap"] = str(n["tap"])  # a fixed note: the app says "You tapped"
    if n.get("route"):
        out["goto"] = str(n["route"])
    card = n.get("card") if isinstance(n.get("card"), (list, tuple)) else []
    if len(card) == 2 and fe is not None:
        route = _route(fe, str(card[0]), str(card[1]))
        if route:
            out["card"] = route
    return out


def note_key(f: Found) -> str:
    """The key an item's notes are kept under: a conversation item's own
    thread (its ref), else its one conversation's key (thread_key)."""
    if f.item.get("kind") == "conversation":
        return str(f.item.get("id") or "")
    return thread_key(f)


def note_info(f: Found, it: dict) -> dict:
    """What the bot's note hook needs of the item: where its conversation
    is kept, what it is, and the first message of a new conversation (the
    quick briefing in code's words, never the mail). A kept item's is its
    fixed line alone (keep_gate.kept_line: at `local` the date, at `facts`
    also the sender and subject from the headers), its ids and its level:
    no briefing, and none of the owner's earlier words on the thread."""
    x, b = f.item, ({} if f.keep else (f.brief if f.brief is not None else it.get("brief")) or {})
    said = _owner_said(f) if not f.keep else {}
    draft, th = draft_of(f), it.get("thread") or {}
    where = list(x.get("_thread") or []) or ([th["channel"], th["thread_key"]] if draft and th else [])
    return {"ref": it["ref"], "kind": x.get("kind"), "lid": f.lid, "conv": f.conv,
            "case": str(x.get("_case") or ""), "key": note_key(f), "thread": where,
            "title": _plain(x.get("title"), 200), "kept": f.keep,
            "brief": {k: b.get(k) or "" for k in ("what", "asked", "due")},
            "reply": x.get("kind") in ("reply", "question") and f.reply is not None,
            **({"draft": {k: draft[k] for k in ("id", "provider", "account")}} if draft else {}),
            "owner_said": [said] if said else [],
            "opening": ask_text(f, b, tail="")}


# ── the item's mail (one list) ──────────────────────────────────────
# The message that started the item, read when it opens (Home.mail, the
# bot's Hooks.mail): the same read as a Send card's quoted thread (the bot's
# own graph_actions, live, never the mediator's sealed view), so the keep
# level changes it as little as it changes that card. It goes only to the
# item's answer to the app: never to Home's list, never into the deeper
# briefing's packet, a note's message or anything a model reads.

def owner_address() -> str:
    """The owner's address from user-profile.json, lower case; '' when it
    cannot be read."""
    owner_names()
    return str(_PROFILE.get("email") or "")


def _sender(m: dict) -> dict:
    got = m.get("from")
    return got if isinstance(got, dict) else {"address": str(got or "")}


def pick_mail(messages: list[dict], message_id: str = "", own: str = "") -> dict | None:
    """The message that started an item, from its thread oldest first: the
    row's source message where the thread holds it, else the newest from
    someone else, else the newest."""
    msgs = [m for m in messages or [] if isinstance(m, dict)]
    if message_id:
        hit = next((m for m in msgs if str(m.get("id") or "") == message_id), None)
        if hit is not None:
            return hit
    own = (own or "").lower()
    theirs = [m for m in msgs if own and str(_sender(m).get("address") or "").lower() != own]
    pool = theirs or msgs
    return pool[-1] if pool else None


def mail_part(f: Found, read: Callable[[str], list], src) -> dict | None:
    """The item's mail: {"label", "text", "cut"}, the text at most MAIL_MAX
    characters; None for an item with no mail thread (a row from chat, a
    case, a conversation) or a thread that cannot be read."""
    kind = f.item.get("kind")
    if not f.conv or kind in ("conversation", "which") or kind in CASE_ITEMS:
        return None
    try:
        m = pick_mail(read(f.conv) or [], str((f.row or {}).get("source_message_id") or ""), owner_address())
    except Exception as e:
        log.warning("home: the mail of %s could not be read: %s", f.item.get("id"), e)
        return None
    text = str((m or {}).get("text") or "").strip()
    if not text:
        return None
    cut = len(text) > MAIL_MAX
    if cut:
        text = text[:MAIL_MAX].rstrip()
    who = _sender(m)
    name = _plain(who.get("name") or who.get("address"), 80)
    day = _hs()._mail_day(m.get("sent"), src.zone)
    label = "The email" + (f" from {name}" if name else "") + (f", {day}" if day else "")
    return {"label": label, "text": text, "cut": cut}


# ── the deeper briefing's hook ──────────────────────────────────────
# preprocessor/home_deeper.py builds the deeper briefing; until it is
# there each item reads {"state": "unavailable"}. Three calls, each safe:
# a failure reads as "unavailable" or a plain refusal. Its next steps stay
# in `deeper.steps`, after the code-built choices; a step chosen is
# "step:<id>", and a step that names one of these choices runs it here, so
# the undo, the ledger verbs and the closure rule stay this module's.

DEEPER_FAILED = "Nothing was done. Try again in a minute."


def _deeper_mod():
    try:
        if __package__:
            from . import home_deeper as mod
        else:  # preprocessor/ on sys.path
            import home_deeper as mod
    except ImportError:
        return None
    return mod


# A work case's briefing (a letter, a review, a form, a report) is
# case_briefing's: what was asked, its parts, what came in and what is
# missing, what changed since the owner last looked, and its next steps,
# each the answer of a button on the case's card. Without the module, its
# quick briefing is all there is.
LETTER_DEEPER = {"state": "unavailable", "note": f"Everything {_brand.assistant()} knows about this letter is above."}
CASE_DEEPER = {"state": "unavailable", "note": f"Everything {_brand.assistant()} knows about it is above."}
CASE_FAILED = f"{_brand.assistant()} could not read this briefing. Try again in a minute."
# A press while the case store waits for its owner's migration step: the
# words a press on the case's card shows (ea-chat-bot's _press_case).
MIGRATION_SAID = f"Nothing was done. Ask me in Ask {_brand.assistant()}."


def _case_none(it: dict) -> dict:
    """A case item's block with no briefing module."""
    return dict(LETTER_DEEPER if it.get("kind") == "letter" else CASE_DEEPER)


def _case_mod():
    try:
        if __package__:
            from . import case_briefing as mod
        else:  # preprocessor/ on sys.path
            import case_briefing as mod
    except ImportError:
        return None
    return mod


def _case_call(fn: str, fe, f: Found, it: dict, *args, **kw) -> dict | None:
    """case_briefing's `fn` for a case item (kind `letter` or `case`) by
    its case id (the surface's case goes along for a store out of reach);
    None without the module. A failure here is a fault in code, never a
    state of the case: it is logged with its trace and comes back as
    {"failed": True}, which the card shows as a failure."""
    mod = _case_mod()
    if mod is None:
        return None
    try:
        _cs, case = _case(f)
        got = getattr(mod, fn)(fe, it["ref"], *args, item=deeper_item(f, it),
                               case=case, case_id=str(f.item.get("_case") or ""), **kw)
    except Exception:
        log.exception("home: the case briefing's %s failed on %s", fn, it.get("ref"))
        return {"failed": True}
    if not isinstance(got, dict):
        log.error("home: the case briefing's %s gave %r on %s", fn, type(got).__name__, it.get("ref"))
        return {"failed": True}
    return got


def deeper_item(f: Found, it: dict) -> dict:
    """The item as the deeper briefing reads it: the app's shape less its
    `deeper`, with the whole quick briefing (Found.brief) and the day the
    head's reason names (`why_day`, which its moment lines leave out)."""
    out = {k: v for k, v in it.items() if k != "deeper"}
    if f.brief is not None:
        out["brief"] = f.brief
    if f.why_day is not None:
        out["why_day"] = f.why_day.isoformat()
    return out


def deeper_state(fe, f: Found, it: dict) -> dict:
    """The item's `deeper` block (home_deeper.state), read at once. A new
    project's room has nothing to read: none, and no model starts."""
    if it.get("kind") == "room":
        return {"state": "unavailable"}
    if it.get("kind") in CASE_ITEMS:
        got = _case_call("state", fe, f, it)
        if got is None:
            return _case_none(it)
        return got if got.get("state") else {"state": "failed", "note": CASE_FAILED}
    mod = _deeper_mod()
    if mod is None:
        return {"state": "unavailable"}
    try:
        got = mod.state(fe, it["ref"], deeper_item(f, it), row=f.row)
    except Exception as e:
        log.warning("home: the deeper briefing's state failed: %s", e)
        return {"state": "unavailable"}
    return got if isinstance(got, dict) and got.get("state") else {"state": "unavailable"}


def deeper_start(fe, f: Found, it: dict) -> dict:
    """POST /api/home/deeper (home_deeper.start): {"ok", "state", "note"?}."""
    if it.get("kind") == "room":
        return {"ok": False, "state": "unavailable"}
    if it.get("kind") in CASE_ITEMS:
        got = _case_call("start", fe, f, it)
        if got is None:
            return {"ok": False, **_case_none(it)}
        return {"ok": False, "state": "failed", "note": CASE_FAILED} if got.get("failed") else got
    mod = _deeper_mod()
    if mod is None:
        return {"ok": False, "state": "unavailable"}
    try:
        got = mod.start(fe, it["ref"], deeper_item(f, it), row=f.row)
    except Exception as e:
        log.warning("home: the deeper briefing did not start: %s", e)
        return {"ok": False, "said": DEEPER_FAILED}
    return got if isinstance(got, dict) else {"ok": False, "said": DEEPER_FAILED}


def deeper_step(fe, f: Found, it: dict, step_id: str, arg: str) -> dict:
    """A deeper step chosen (home_deeper.step): {"choice", "arg"} for one of
    this module's choices, or a finished {"ok", "said", "goto"?}. A work
    case's step names the answer of a button on its card, `move`."""
    if it.get("kind") in CASE_ITEMS:
        got = _case_call("step", fe, f, it, step_id, arg=arg)
        if got is None:
            return {"ok": False, "said": NO_CHOICE}   # no briefing, so no step of one
        return {"ok": False, "said": DEEPER_FAILED} if got.get("failed") else got
    mod = _deeper_mod()
    if mod is None:
        return {"ok": False, "said": NO_CHOICE}
    try:
        got = mod.step(fe, it["ref"], step_id, deeper_item(f, it), row=f.row, arg=arg)
    except Exception as e:
        log.warning("home: the deeper step %s failed: %s", step_id[:40], e)
        return {"ok": False, "said": DEEPER_FAILED}
    return got if isinstance(got, dict) else {"ok": False, "said": DEEPER_FAILED}


# ── what a choice does ──────────────────────────────────────────────

def later_day(arg: str, today: date) -> date | None:
    """The day Later names: tomorrow, Monday or YYYY-MM-DD (after today,
    within LATER_MAX_DAYS); None for anything else."""
    a = str(arg or "").strip().lower()
    if a == "tomorrow":
        return today + timedelta(days=1)
    if a == "monday":
        return today + timedelta(days=(7 - today.weekday()) or 7)
    d = _date_of(a) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", a) else None
    if d is None or d <= today or (d - today).days > LATER_MAX_DAYS:
        return None
    return d


def own_words(text: Any) -> str:
    """The owner's note as he wrote it: his paragraphs stay."""
    lines = (" ".join(x.split()) for x in str(text or "").splitlines())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()[:NOTE_MAX].rstrip()


def one_line(text: Any, limit: int = TEXT_MAX) -> str:
    return " ".join(str(text or "").split())[:limit].strip()


def _route(fe, channel: str, mid: str) -> str:
    """The app's route to a message the bot posted: its block in Action
    requests, or the thread it opens; Action requests itself when this
    store does not hold it (a shadow)."""
    try:
        row = fe.store.message(channel, mid) if channel and mid else None
    except Exception:
        row = None
    if row:
        q = lambda s: quote(str(s), safe="")  # noqa: E731
        return f"#/{q(row.get('channel') or channel)}/{q(row.get('thread_key') or mid)}/{q(mid)}"
    try:
        return f"#/{quote(str(fe.dm_channel(fe.owner_id)), safe='')}"
    except Exception:
        return ""


def _room(fe, f: Found) -> str:
    """The project room of the item's row, where it has one and rooms are on;
    else Ask Tacitus."""
    return place(fe, f.lid, f.conv)


def place(fe, lid: str = "", conv: str = "") -> str:
    """The channel an item's conversation opens in: the project room of its
    row or mail thread, where it has one and rooms are on; else Ask Tacitus."""
    main = getattr(fe, "main_channel", "main")
    if not lid and not conv:
        return main
    try:
        if callable(getattr(fe, "rooms_on", None)) and not fe.rooms_on():
            return main
        pid = _project_of(lid, conv)
        if not pid:
            return main
        if __package__:
            from . import ea_channels
        else:
            import ea_channels
        for cid in ea_channels.for_project(pid):
            ch = _store(fe).channel(cid)
            if ch and not ch.get("archived"):
                return cid
    except Exception as e:
        log.debug("home: no project room for an item: %s", e)
    return main


# ── an item's one conversation (one list) ───────────────────────────
# With one list, an item has one conversation: Ask opens it, a reply turn
# Home starts runs in it, and Edit on its draft's Send card asks there. It
# is kept in item_threads (owner-private, beside the alerts' and hand-offs'
# threads) under the mail conversation id, else `row:<id>` or `case:<id>`.

def _threads():
    if __package__:
        from . import item_threads as mod
    else:
        import item_threads as mod
    return mod


def _work_record():
    """item_work, beside this module (the work record)."""
    if __package__:
        from . import item_work
    else:
        import item_work
    return item_work


def _undo_mark(token: str) -> str:
    """A choice's undo token as the work record names it: a hash, never
    the token."""
    return hashlib.sha256(str(token).encode()).hexdigest()[:16] if token else ""


def _work_item(f: Found) -> dict:
    """The item a choice is about, as the work record names it: its rows
    (a case's too), its thread, its case and its keep level."""
    case = str(f.item.get("_case") or "")
    rows = [f.lid] + [str(r) for r in f.item.get("case_rows") or f.item.get("letter_rows") or []]
    return _work_record().item(rows=list(dict.fromkeys(r for r in rows if r)), conv=f.conv, case=case,
                               keep=f.keep)


def thread_key(f: Found) -> str:
    """The key an item's conversation is kept under."""
    if f.item.get("_case"):
        return f"case:{f.item['_case']}"
    return f.conv or (f"row:{f.lid}" if f.lid else "")


def _store(fe):
    """The web chat's store: beside Slack, the shadow's."""
    return (getattr(fe, "shadow", None) or fe).store


def conversation(fe, key: str) -> tuple[str, str] | None:
    """(channel, thread) of the item's conversation, where one is kept and
    its channel is there and not archived; else None."""
    if not key:
        return None
    try:
        got = _threads().find(key)
        if not got:
            return None
        ch = _store(fe).channel(got["channel"])
        return (got["channel"], got["thread"]) if ch and not ch.get("archived") else None
    except Exception as e:
        log.debug("home: no conversation kept for an item: %s", e)
        return None


def keep_conversation(key: str, channel: str, thread: str, rows=()) -> None:
    """Name `thread` as the item's one conversation, with the ledger rows the
    item stands for (`rows`): a draft a turn there makes delivers them
    (item_drafts)."""
    if not (key and channel and thread):
        return
    try:
        _threads().record(key, channel, thread, rows=[r for r in rows if r])
    except Exception as e:
        log.warning("home: the item's conversation was not kept: %s", e)


def _conversation_route(channel: str, thread: str) -> str:
    return f"#/{quote(str(channel), safe='')}/{quote(str(thread), safe='')}"


def _project_of(lid: str, conv: str) -> str:
    led = _ledger()
    conn = led.guarded_connect(led.DB_PATH, read_only=True)
    try:
        for sql, val in (("SELECT project_id FROM project_ledger WHERE ledger_id = ?", lid),
                         ("SELECT project_id FROM project_messages WHERE conversation_id = ?", conv)):
            if not val:
                continue
            try:
                got = conn.execute(sql, (val,)).fetchone()
            except sqlite3.Error:
                got = None
            if got and got[0]:
                return str(got[0])
    finally:
        conn.close()
    return ""


def ask_text(f: Found, b: dict, tail: str = "Write here what to do next.") -> str:
    """Tacitus's first message in the conversation Ask opens with no deeper
    briefing: the item's name (it titles the thread), the quick briefing,
    and the ledger item or the case it names; the owner writes next (a
    note's conversation: his note, `tail` "")."""
    title = _plain(f.item.get("title"), 200)
    lines = [f"*{title or 'An item from Home'}*"]
    lines += [x for x in (b.get("what"), b.get("asked"), b.get("due")) if x]
    case = str(f.item.get("_case") or "")
    named = f" (item {f.lid})" if f.lid else f" (case {case})" if case else ""
    lines += ["", f"From Home{named}." + (f" {tail}" if tail else "")]
    return "\n".join(lines)


class Acts:
    """The choices made on Home's items: the immediate ones (a draft, a
    conversation, a link) and the ones that wait UNDO_S seconds for an
    Undo (Done, No reply needed, Waiting, Later), kept in Home's store as
    `acts` until written. With the work record on, each choice and each
    Undo is recorded there too (_record)."""

    STORE = "acts"

    def __init__(self, home) -> None:
        self.home = home
        self._lock = threading.Lock()

    # the store

    def _all(self) -> dict:
        got = self.home._meta(self.STORE)
        return {k: v for k, v in got.items() if isinstance(v, dict)}

    def _save(self, acts: dict) -> None:
        self.home._meta_set(self.STORE, acts)

    def pending(self) -> dict:
        """{ref: record} of the choices that wait for their undo window."""
        return {v.get("ref"): {**v, "token": k} for k, v in self._all().items() if v.get("ref")}

    # a choice

    def act(self, ref: str, choice: str, arg: str = "", seen: str = "") -> tuple[dict, Callable | None]:
        """One choice on one item: (the answer, a call to run once it is
        sent or None). `seen` is the item's version as the app read it."""
        home = self.home
        ref, choice = str(ref or ""), str(choice or "")
        if ref in self.pending():
            return {"ok": False, "said": "You already chose for this one. Undo it first to choose again."}, None
        src = home.sources()
        f = find(src, ref)
        if f is None:
            return {"ok": False, "said": GONE}, None
        now_item = shape(f, src, fe=home.fe, keep=getattr(getattr(home, "hooks", None), "keep", None))
        if seen != now_item["version"] and (seen or choice == SHOW["id"]):  # Show: only what he saw opens
            return {"ok": False, "said": CHANGED, "item": now_item}, None
        move, stepped = False, choice.startswith("step:")
        if stepped:
            steps = {str(x.get("id") or "") for x in now_item["deeper"].get("steps") or [] if isinstance(x, dict)}
            if not choice[5:] or choice[5:] not in steps:
                return {"ok": False, "said": NO_CHOICE, "item": now_item}, None
            got = deeper_step(home.fe, f, now_item, choice[5:], one_line(arg))
            if not got.get("choice"):
                return {k: v for k, v in got.items() if k in ("ok", "said", "goto", "item")}, None
            # the step names one of the code-built choices: it runs as that tap
            choice, arg = str(got["choice"]), str(got.get("arg") or "")
            if choice == "draft" and arg:
                choice = "say"
            # a work case's step names the answer of a button on its card
            # (case_briefing checked it against the case's moves): it runs as
            # that press, Home's choices or not
            move = bool(got.get("move")) and f.item.get("kind") in CASE_ITEMS and \
                choice.startswith(f"{f.item.get('kind')}:")
        offered = {c["id"] for c in list(now_item["choices"]) + list(now_item.get("acts") or [])}
        if (now_item.get("note") or {}).get("open"):
            offered.add(NOTE["id"])
        if stepped:  # a step's words can be a model's: only the button's own words open a thread
            offered -= {SHOW["id"], UNSHOW["id"]}
        if choice not in offered and not (choice == "say" and "draft" in offered) and not move:
            return {"ok": False, "said": NO_CHOICE, "item": now_item}, None
        if choice in ("say", "answer", NOTE["id"]) and not stepped and "not_needed" in offered \
                and _ledger().no_reply_line(arg):
            # his line says only that no reply is needed: No reply needed, never a draft
            choice, arg = "not_needed", ""
        if choice in DEFERRED:
            out = self._defer(f, src, now_item, choice, arg)
            self._record(f, choice, arg, out, stepped)
            return out, None
        out, after = self._now(f, src, now_item, choice, arg)
        self._record(f, choice, arg, out, stepped)
        return out, after

    def _record(self, f: Found, choice: str, arg: str, out: dict, stepped: bool) -> None:
        """The owner's choice in the work record (item_work.act), with the
        record on: what he chose on which item, when; a choice that waits
        for its undo carries the undo's mark (a hash of its token), so an
        Undo takes it back in the outcomes join. A choice refused records
        nothing. Never raises."""
        if not out.get("ok"):
            return
        try:
            work = _work_record()
            if not work.enabled():
                return
            fields = {"home_ref": str(f.item.get("id") or ""), "item_kind": str(f.item.get("kind") or ""),
                      "step": stepped, "project": str(f.item.get("_project") or "")}
            if choice in DEFERRED:
                fields.update(deferred=True, undo=_undo_mark(out.get("undo") or ""))
            if arg and (choice in WORDED or choice.startswith(("answer:", "which:", "letter:", "case:"))):
                fields["words"] = str(arg)[:WORDS_MAX]
            work.act("home", choice, _work_item(f), **fields)
        except Exception as e:
            log.warning("home: the choice on %s was not recorded: %s", f.lid or f.item.get("id"), e)

    def _now(self, f: Found, src, it: dict, choice: str, arg: str) -> tuple[dict, Callable | None]:
        home, fe = self.home, self.home.fe
        hooks = getattr(home, "hooks", None) or Hooks()
        if choice == "open":
            return {"ok": True, "said": "Opening its card.", "goto": it.get("goto") or ""}, None
        if choice == "outlook":
            link = ""
            if f.conv and hooks.outlook is not None:
                try:
                    link = str(hooks.outlook(f.conv) or "")
                except Exception as e:
                    log.warning("home: the Outlook link was not found: %s", e)
                    link = ""
            if not re.match(r"^https://[^\s<>|]+$", link):
                return {"ok": False, "said": f"{_brand.assistant()} could not find its link. Look for it in Outlook."}, None
            return {"ok": True, "said": "Opening it in Outlook.", "goto": link}, None
        if choice == "reopen":
            if hooks.reopen is not None and getattr(fe, "one_list", False) and f.item.get("by") != "you":
                # a row Tacitus closed: the auto-close note's Not done (one list)
                got = hooks.reopen(f.lid) or {}
                ok = bool(got.get("ok"))
            else:
                done = _wts().run_writeback({"ops": [("reopen", f.lid)]})
                ok = any(d.get("ok") for d in done)
            home.changed()
            # `held`: the item left the list for "Open, not now"; the app shows the line alone, as a Done's
            return ({"ok": True, "said": HOLD_SAID, "held": True} if ok
                    else {"ok": False, "said": "Nothing was done. Try again in a minute."}), None
        if choice.startswith("which:"):
            if hooks.which is None:
                return {"ok": False, "said": f"{_brand.assistant()} cannot do that from here."}, None
            got = hooks.which(str(f.item.get("_question") or ""), choice.split(":", 1)[1]) or {}
            home.changed()
            return {"ok": bool(got.get("ok")), "said": _plain(got.get("said"), 200) or "Nothing was done."}, None
        if choice == "not_done":
            if hooks.close is None:
                return {"ok": False, "said": f"{_brand.assistant()} cannot do that from here."}, None
            got = hooks.close(f.lid, True) or {}
            home.changed()
            log.info("home: not done on %s: %s", f.lid, "kept open" if got.get("ok") else "refused")
            out = {"ok": bool(got.get("ok")), "said": _plain(got.get("said"), 200) or
                   (HOLD_SAID if got.get("ok") else "Nothing was done. Try again in a minute.")}
            return ({**out, "held": True} if out["ok"] else out), None
        if choice == NOTE["id"]:
            return self._note(f, it, arg), None
        if choice in TAPS:
            return self._tap(f, src, it, choice), None
        if choice == OPEN_ROOM["id"]:
            pid = str(f.item.get("_project") or "")
            if hooks.room is None or not pid:
                return {"ok": False, "said": f"{_brand.assistant()} cannot do that from here."}, None
            got = hooks.room(pid) or {}
            home.changed()
            log.info("home: open a room for %s: %s", pid, "opened" if got.get("ok") else "refused")
            out = {"ok": bool(got.get("ok")), "said": _plain(got.get("said"), 200) or ROOM_FAILED}
            # `gone`: the item left Home; the app shows the line alone, as a Done's
            return ({**out, "gone": True} if out["ok"] else out), None
        if choice in (SHOW["id"], UNSHOW["id"]):
            if hooks.show is None:
                return {"ok": False, "said": f"{_brand.assistant()} cannot do that from here."}, None
            got = hooks.show(f.conv, choice == SHOW["id"], f.row or f.closed) or {}
            home.changed()
            log.info("home: %s on %s: %s", choice, f.lid or f.item.get("id"), "done" if got.get("ok") else "refused")
            out = {"ok": bool(got.get("ok")), "said": _plain(got.get("said"), 200) or "Nothing was done."}
            after = home.item(str(f.item.get("id") or ""))
            return ({**out, "item": after} if after else out), None  # the item at its new level
        words = one_line(arg)
        if choice.startswith(("letter:", "case:")):
            cs, case = _case(f)
            kind = str(f.item.get("kind") or "")
            answer, dest = cs.home_choice(choice, (kind,))
            if case is None or not answer:
                return {"ok": False, "said": GONE}, None
            if choice.split(":")[1:2] == ["date_pick"] and not words:
                return {"ok": False, "said": "Pick a date first."}, None
            hook = hooks.letter if kind == "letter" else hooks.case
            if hook is None:
                return {"ok": False, "said": f"{_brand.assistant()} cannot do that from here."}, None
            try:
                got = hook(str(case.get("id")), answer, dest, words) or {}
            except Exception as e:
                # by its name: the store is imported as `cases` and as
                # `preprocessor.cases`, two classes of one name
                if type(e).__name__ != "MigrationPending":
                    raise
                # the store waits for its owner's one step (cases.py migrate
                # --apply): as a press on the card says, nothing was done
                log.warning("home: %s on %s waits for the store's migration: %s", choice, case.get("id"), e)
                return {"ok": False, "said": MIGRATION_SAID}, None
            out = {"ok": bool(got.get("ok")), "said": _plain(got.get("said"), 200) or "Nothing was done."}
            route = _route(fe, str(got.get("channel") or ""), str(got.get("id") or "")) \
                if got.get("channel") else ""
            if route:
                out["goto"] = route
            home.changed()
            return out, None
        if choice in ("draft", "say") or (choice.startswith("answer") and _decision(f)):
            answer = ""
            if choice == "say" and not words:
                return {"ok": False, "said": "Write what the reply must say first."}, None
            if choice == "answer" and not words:
                return {"ok": False, "said": "Write your answer first."}, None
            if choice.startswith("answer:"):
                answer = next((c["label"] for c in it["choices"] if c["id"] == choice), "")
                words = ""
            if choice == "draft":
                words = ""
            if hooks.draft is None:
                return {"ok": False, "said": f"{_brand.assistant()} cannot start a draft from here."}, None
            got = hooks.draft(f.lid, words, answer) or {}
            out = {"ok": bool(got.get("ok")), "said": _plain(got.get("said"), 200) or
                   ("Drafting the reply. Its Send card comes here when it is ready." if got.get("ok")
                    else "The draft did not start. Try again in a minute.")}
            # one list: the item itself says what comes next (`home`), no link
            route = _route(fe, str(got.get("channel") or ""), str(got.get("id") or "")) \
                if (got.get("ok") or got.get("channel")) and not got.get("home") else ""
            if route:
                out["goto"] = route
            if out["ok"]:
                self._worked(f, "draft" if choice in ("draft", "say") else "answer")
                home.changed()  # one list: its line says the reply is being written
            log.info("home: %s on %s: %s", choice, f.lid, "started" if out["ok"] else "refused")
            return out, None
        if choice == "start":
            out = self._ask(f, it)
            if out.get("ok"):
                self._worked(f, "ask")
                home.changed()
            return out, None
        return {"ok": False, "said": NO_CHOICE}, None

    def _worked(self, f: Found, what: str) -> None:
        """The owner works on a row he held (a note, a draft, an answer,
        Ask): its hold ends for good (ledger.py unhold), so the row is on
        the list again. Later, Waiting, Done and No reply needed end it
        with the status they write. Nothing is run for a row with no hold."""
        rec = _ledger().hold_of(f.row or {}) if f.lid else {}
        if not rec or rec.get("ended"):
            return
        try:
            res = _wts().RUN("ledger.py", "unhold", "--id", f.lid, "--why", f"the owner's {what} on Home",
                             "--surface", "home")
            log.info("home: the hold on %s ended: %s", f.lid, "ok" if res.get("ok") else res.get("error"))
        except Exception as e:
            log.warning("home: the hold on %s did not end: %s", f.lid, e)

    def _note(self, f: Found, it: dict, arg: str) -> dict:
        """One list: the owner's note goes to the item's one conversation and
        starts one turn there (Hooks.note); the item shows that turn's
        answer. An empty note, or one while the last is still worked on,
        starts nothing."""
        words = own_words(arg)
        if not words:
            return {"ok": False, "said": NOTE_EMPTY}
        if ((it.get("note") or {}).get("last") or {}).get("state") == "working":
            return {"ok": False, "said": NOTE_BUSY}
        hooks = getattr(self.home, "hooks", None) or Hooks()
        if hooks.note is None:
            return {"ok": False, "said": f"{_brand.assistant()} cannot do that from here."}
        got = hooks.note(note_info(f, it), words) or {}
        ok = bool(got.get("ok"))
        if ok:
            self._worked(f, "note")
        self.home.changed()
        log.info("home: a note on %s: %s", f.lid or f.item.get("id"), "started" if ok else "refused")
        return {"ok": ok, "said": _plain(got.get("said"), 200) or
                (NOTE_STARTED if ok else "Nothing was done. Try again in a minute.")}

    def _tap(self, f: Found, src, it: dict, which: str) -> dict:
        """One list: Reply with times or Send an invite, a meeting thread's
        fixed note (meeting_tap): its words go to the item's one
        conversation and start the turn they start (Hooks.tap), and the item
        shows that turn as a note's. Nothing starts while a note's turn
        runs on the item."""
        if ((it.get("note") or {}).get("last") or {}).get("state") == "working":
            return {"ok": False, "said": NOTE_BUSY}
        hooks = getattr(self.home, "hooks", None) or Hooks()
        if hooks.tap is None:
            return {"ok": False, "said": f"{_brand.assistant()} cannot do that from here."}
        info = note_info(f, it)
        if which == "invite":
            info["time"] = agreed_time(_thread(f), src)
        got = hooks.tap(info, which) or {}
        ok = bool(got.get("ok"))
        if ok:
            self._worked(f, which)
        self.home.changed()
        log.info("home: %s on %s: %s", which, f.lid or f.item.get("id"), "started" if ok else "refused")
        return {"ok": ok, "said": _plain(got.get("said"), 200) or
                (NOTE_STARTED if ok else "Nothing was done. Try again in a minute.")}

    def _ask(self, f: Found, it: dict) -> dict:
        """Ask: the item's conversation opens with Tacitus's first message
        and waits for the owner's words. A ready deeper briefing seeds it
        (home_deeper's own Ask); else the quick briefing does. With one list
        the item has one conversation: Ask opens the one it has (where its
        reply was written), and keeps the one it opens."""
        fe = self.home.fe
        if f.item.get("kind") == "conversation":
            return {"ok": True, "said": "Opened its conversation. Write what you need.",
                    "goto": str(f.item.get("href") or "")}
        one = bool(getattr(fe, "one_list", False))
        key = thread_key(f) if one else ""
        had = conversation(fe, key) if key else None
        if had:
            log.info("home: Ask opened the conversation of %s", f.lid or f.item.get("id"))
            return {"ok": True, "said": "Opened its conversation. Write what you need.",
                    "goto": _conversation_route(*had)}
        d = it.get("deeper") or {}
        if d.get("state") == "ready" and not d.get("stale") and not f.keep:
            got = deeper_step(fe, f, it, "continue", "")
            if got.get("ok"):
                parts = str(got.get("goto") or "").split("/")
                if key and len(parts) == 3 and parts[0] == "#":
                    from urllib.parse import unquote
                    keep_conversation(key, unquote(parts[1]), unquote(parts[2]), rows=[f.lid])
                return {k: v for k, v in got.items() if k in ("ok", "said", "goto")}
        channel = _room(fe, f)
        try:
            ref = fe.post(channel, ask_text(f, f.brief if f.brief is not None else it["brief"]))
        except Exception as e:
            log.warning("home: Ask did not open a conversation: %s", e)
            return {"ok": False, "said": "Nothing was done. Try again in a minute."}
        thread = getattr(ref, "thread_key", None) or getattr(ref, "id", "")
        channel = getattr(ref, "channel", "") or channel
        keep_conversation(key, channel, thread, rows=[f.lid])
        log.info("home: Ask opened a conversation for %s", f.lid or f.item.get("id"))
        return {"ok": True, "said": "Opened a conversation about it. Write what you need.",
                "goto": _conversation_route(channel, thread)}

    def _defer(self, f: Found, src, it: dict, choice: str, arg: str) -> dict:
        today = _today(src)
        rec = {"ref": it["ref"], "op": choice, "lid": f.lid, "version": it["version"],
               "at": self.home.clock(), "due": self.home.clock() + UNDO_S, "kind": it.get("kind") or ""}
        if f.item.get("_thread"):
            rec["thread"] = list(f.item["_thread"])
        mail = bool(f.conv or (f.row or {}).get("kept_received"))
        if choice == "later":
            day = later_day(arg, today)
            if day is None:
                return {"ok": False, "said": "Pick a day: tomorrow, Monday or a date within a year."}
            rec["day"] = day.isoformat()
            rec["said"] = (LATER_MAIL_SAID if mail else LATER_SAID).format(when=_when(day, today))
        elif choice == "waiting":
            # a day a deeper step named, else the ledger's own wait
            day = later_day(arg, today) if arg else today + timedelta(days=_ledger().WAITING_DAYS)
            if day is None:
                return {"ok": False, "said": "Pick a day within a year."}
            rec["day"] = day.isoformat()
            rec["said"] = (LATER_MAIL_SAID if mail else LATER_SAID).format(when=_when(day, today))
        elif choice == "not_needed":
            rec["said"] = "No reply needed. It is off your list."
        elif choice == "not_now":
            rec["said"] = NOT_NOW_SAID
        elif choice == "not_mine":
            rec["said"] = NOT_MINE_SAID
        elif choice in ("commute", "uncommute"):
            rec["said"] = COMMUTE_SAID if choice == "commute" else UNCOMMUTE_SAID
        elif choice in ("same_matter", "not_same"):
            rec["said"] = SAME_SAID if choice == "same_matter" else NOT_SAME_SAID
        else:
            rec["proposal"] = isinstance((f.row or {}).get("close_proposal"), dict)
            rec["said"] = "Done. It is off your list."
        token = secrets.token_urlsafe(12)
        with self._lock:
            acts = self._all()
            acts[token] = rec
            self._save(acts)
        self.home.changed()
        if getattr(self.home, "background", False):
            t = threading.Timer(UNDO_S + 0.5, self.commit_due)
            t.daemon = True
            t.start()
        log.info("home: %s on %s waits %ds for an undo", choice, f.lid or it["ref"], UNDO_S)
        return {"ok": True, "said": rec["said"], "undo": token, "undo_until": rec["due"]}

    # undo and the write

    def undo(self, token: str) -> dict:
        with self._lock:
            acts = self._all()
            rec = acts.get(str(token or ""))
            if rec is None or rec.get("writing") or self.home.clock() >= float(rec.get("due") or 0):
                return {"ok": False, "said": TOO_LATE}
            acts.pop(token)
            self._save(acts)
        self.home.changed()
        log.info("home: %s on %s undone", rec.get("op"), rec.get("lid"))
        try:
            work = _work_record()
            if work.enabled():
                work.act("home", "undo", work.item(rows=[rec.get("lid") or ""]), undo=_undo_mark(token),
                         undid=str(rec.get("op") or ""), home_ref=str(rec.get("ref") or ""))
        except Exception as e:
            log.warning("home: the undo on %s was not recorded: %s", rec.get("lid"), e)
        return {"ok": True, "said": "Undone. It is back on your list."}

    def commit_due(self, now: float | None = None) -> list[dict]:
        """Write each choice whose undo window has passed; one result each.
        A choice is marked as being written while it is, and leaves the store
        after: one a crash cut short is written again by the next tick, and
        the item read again first finds a row already closed and leaves it."""
        now = self.home.clock() if now is None else now
        with self._lock:
            acts = self._all()
            due = {k: v for k, v in acts.items() if float(v.get("due") or 0) <= now
                   and now - float(v.get("writing") or 0) > WRITE_STALE_S}
            if not due:
                return []
            for k in due:
                acts[k]["writing"] = now
            self._save(acts)
        out = []
        for token, rec in sorted(due.items(), key=lambda kv: float(kv[1].get("at") or 0)):
            out.append(self._commit(rec))
            with self._lock:
                acts = self._all()
                acts.pop(token, None)
                self._save(acts)
        self.home.changed()
        return out

    def _commit_commute(self, op: str, f: Found | None, ref: str, rec: dict) -> dict:
        """The commute's mark, written once the Undo window has passed. An
        item that left Home before the write is left alone."""
        if f is None or version(f) != rec.get("version"):
            log.info("home: %s on %s not written: it left Home or changed", op, ref)
            return {"op": op, "id": ref, "ok": False, "why": "gone"}
        key = commute_key(f)
        try:
            cm = _commute_mod()
            if op == "commute":
                cm.mark(key, by="owner")
            else:
                cm.unmark(key)
            ok = True
        except Exception as e:
            log.warning("home: %s on %s failed: %s", op, ref, e)
            ok = False
        log.info("home: %s on %s written: %s", op, ref, "ok" if ok else "refused")
        return {"op": op, "id": ref, "ok": ok}

    def _commit(self, rec: dict) -> dict:
        op, lid, ref = rec.get("op"), str(rec.get("lid") or ""), str(rec.get("ref") or "")
        try:
            src = self.home.sources()
            f = find(src, ref)
        except Exception as e:
            log.warning("home: %s on %s not written: the item could not be read: %s", op, lid, e)
            return {"op": op, "id": lid, "ok": False, "why": "unread"}
        if op in ("commute", "uncommute"):
            return self._commit_commute(op, f, ref, rec)
        talk = rec.get("kind") == "conversation"
        room = rec.get("kind") == "room"
        if f is None or (not (talk or room) and (not _open_row(f) or f.lid != lid)):
            log.info("home: %s on %s not written: it left Home before the write", op, lid or ref)
            return {"op": op, "id": lid, "ok": False, "why": "gone"}
        if version(f) != rec.get("version"):
            log.info("home: %s on %s not written: it changed before the write", op, lid or ref)
            return {"op": op, "id": lid, "ok": False, "why": "changed"}
        if room:
            # a new project's Not now: Home's own record, kept for good
            pid = str(f.item.get("_project") or "")
            ok = op == "not_now" and bool(pid) and callable(getattr(self.home, "room_not_now", None))
            if ok:
                self.home.room_not_now(pid)
            log.info("home: not now on the room for %s written: %s", pid, "ok" if ok else "refused")
            return {"op": op, "id": ref, "ok": ok}
        if talk:
            # the thread header's Done, as the header runs it (one list)
            ch, tk = (rec.get("thread") or ["", ""])[:2]
            try:
                self.home.fe.web_set_state(ch, tk, "done")
                ok = op == "done"
            except Exception as e:
                log.warning("home: done on a conversation failed: %s", e)
                ok = False
            log.info("home: done on a conversation written: %s", "ok" if ok else "refused")
            return {"op": op, "id": ref, "ok": ok}
        today = _today(src).isoformat()
        wts = _wts()
        try:
            hooks = getattr(self.home, "hooks", None) or Hooks()
            if op == "done" and rec.get("kind") == "proposal" and hooks.close is not None:
                # the close card's Done, as its press runs it (one list)
                ok = bool((hooks.close(lid, False) or {}).get("ok"))
            elif op == "done":
                proposal = isinstance((f.row or {}).get("close_proposal"), dict)
                done = wts.run_writeback({"ops": [("confirm" if proposal else "close", lid)],
                                          "surface": "home"})
                ok = any(d.get("ok") for d in done)
            elif op == "not_needed":
                if hooks.not_needed is None:
                    log.warning("home: no reply needed on %s not written: no bot to run it", lid)
                    return {"op": op, "id": lid, "ok": False, "why": "no hook"}
                got = hooks.not_needed(lid, NOT_NEEDED_NOTE) or {}
                ok = bool(got.get("ok"))
            elif op == "not_mine":
                res = wts.RUN("item_feedback.py", "--id", lid, "--kind", "not_mine", "--source", "home")
                ok = bool(res.get("ok")) and bool(res.get("close"))
            elif op in ("same_matter", "not_same"):
                res = wts.RUN("project_store.py", "same-matter", "--ledger-id", lid,
                              "same" if op == "same_matter" else "apart", *OWNER_ON_HOME)
                ok = bool(res.get("ok"))
            elif op == "later":
                res = wts.RUN("ledger.py", "update", "--id", lid, "--status", "snoozed", "--snooze-until",
                              rec["day"], "--last-action", f"{today}: snoozed until {rec['day']} on Home",
                              *OWNER_ON_HOME)
                ok = (res.get("entry") or {}).get("status") == "snoozed"
            elif op == "waiting":
                res = wts.RUN("ledger.py", "update", "--id", lid, "--status", "waiting", "--follow-up-after",
                              rec["day"], "--last-action",
                              f"{today}: waiting on someone else, per the owner on Home", *OWNER_ON_HOME)
                ok = _ledger().is_waiting(res.get("entry") or {})
            else:
                return {"op": op, "id": lid, "ok": False, "why": "unknown"}
        except Exception as e:
            log.warning("home: %s on %s failed: %s", op, lid, e)
            return {"op": op, "id": lid, "ok": False, "why": "error"}
        log.info("home: %s on %s written: %s", op, lid, "ok" if ok else "refused")
        return {"op": op, "id": lid, "ok": ok}
