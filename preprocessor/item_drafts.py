"""The item a chat turn is about, bound to the drafts the turn makes and
the invites it stages.

A turn Home starts for one item (a note on it, a tap such as Reply with
times, Draft on a reply: the work record's frame, item_work.about with the
task `home_note` or `reply_draft`), or any turn in an item's one
conversation (item_threads.item_of), is about that item. A draft such a
turn makes or revises delivers the item's rows, so the bot binds them in
code when it gives the draft its Send card (draft_events.bind): the send
then closes the item the owner acted from as well as the reply row on the
draft's thread, whatever the model passed as `--ledger-id`.

A bound row closes on the send only where a send may finish it
(ledger.send_finishes): a row a reply finishes, or one that closes by hand.
A row that closes on a submission or an event, work beyond an email or a
row waiting on someone else stays open; the send moved it on, and Home says
what was sent and what still waits.

An invite works the same way (event_rows): one staged in a turn about an
item is for the item's rows, kept owner-side with its Create card's
payload, and the press that creates it settles them through the closure
policy (closure.LINKED_EVENT): a row declared to close on its event
closes, any other is proposed for the owner to confirm. The rows the
staged event names itself (`ledger_ids` in pending-event.json, the
resident's file) are only ever proposed.

The frame is the bot's own, set in its process; the record of an item's
conversation is owner-private (item_threads). Nothing here takes what the
resident or the model wrote as the bot's word.
"""
from __future__ import annotations

import logging

log = logging.getLogger("ea-chat-bot")

# The frames of a turn Home started for one item.
ITEM_TASKS = ("home_note", "reply_draft")


def _modules():
    try:
        from . import draft_events, item_threads, item_work
    except ImportError:  # run from preprocessor/
        import draft_events
        import item_threads
        import item_work
    return draft_events, item_threads, item_work


def turn_rows(channel: str, thread: str) -> list[str]:
    """The ledger rows of the one item this turn is about, in order: the
    frame's item when Home started the turn for it, else the item whose one
    conversation the turn runs in. [] for a turn about no item, or about
    more than one."""
    _de, threads, work = _modules()
    frame = work.current()
    if frame.get("task") in ITEM_TASKS:
        items = [i for i in frame.get("items") or [] if isinstance(i, dict) and i.get("key")]
        if len({i["key"] for i in items}) == 1:
            rows = [str(r) for i in items for r in i.get("rows") or [] if r]
            if rows:
                return list(dict.fromkeys(rows))
    try:
        got = threads.item_of(channel, thread)
    except Exception as e:
        log.debug(f"item drafts: the item's conversation could not be read: {e}")
        got = None
    return list(dict.fromkeys(got["rows"])) if got and got.get("rows") else []


def bind_turn(channel: str, thread: str, draft_ids) -> list[str]:
    """Bind the rows of the item the turn is about to each draft it made or
    revised, before their Send cards go up. The rows bound; never raises."""
    ids = [d for d in draft_ids or () if d]
    if not ids:
        return []
    try:
        rows = turn_rows(channel, thread)
        if not rows:
            return []
        de, _t, _w = _modules()
        for d in ids:
            de.bind(d, rows)
        log.info(f"item drafts: {', '.join(rows)} bound to {len(ids)} draft(s) of the item's turn")
        return rows
    except Exception as e:
        log.warning(f"item drafts: the item's rows were not bound: {e}")
        return []


def event_rows(channel: str, thread: str, named=()) -> dict:
    """The rows an invite staged in this conversation is for, kept with its
    Create card's payload and settled when the press creates it:
    {"bound": the rows of the item the turn is about (turn_rows, the bot's
    own word), "named": the rows the staged event names (`ledger_ids`, the
    resident's word) that are not bound}. {} when there are none; never
    raises."""
    try:
        de, _t, _w = _modules()
        bound = turn_rows(channel, thread)
        given = named if isinstance(named, (list, tuple, str)) else ()
        named = [r for r in de.parse_ledger_ids(given) if r not in bound]
    except Exception as e:
        log.warning(f"item drafts: the rows of a staged invite were not read: {e}")
        return {}
    return {"bound": bound, "named": named} if bound or named else {}
