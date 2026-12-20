"""The one meaning of "active" for a conversation, written once.

Three words cover every count and mark that says a thread is live:

* waits on you: a card in it whose buttons still act, or a `needs_you`
  state that is not stale (a quiet week puts a state on the stale shelf).
* in motion: the assistant has a running turn in it (state `working`), or
  the other side moved last, within the last ACTIVE_S, and the thread is
  not settled.
* settled: state `done`, or the last thing that happened is the owner's
  own act (a message of his) or the status line of a card he answered
  (an acted or expired outcome; a busy one is a running turn, a failed
  one is not an answer).

Active now shows waits and in-motion threads, never settled ones. A
project's lifecycle status (active, dormant, closed) is another thing and
lives in the project store. The app mirrors this file in `activity()`
(webui/app.js); tests/test_activity.py runs one table through both.
"""
from __future__ import annotations

# How far back a movement counts as now.
ACTIVE_S = 86400
# The states that close a thread. `none` is no judgement, not a close.
SETTLED_STATES = frozenset({"done"})
# The outcomes of a card's status line (thread_state.outcome) that answer it.
ANSWERED = frozenset({"acted", "expired"})

WAITS, MOTION, SETTLED = "waits", "motion", "settled"


def waits_on_you(*, live_card: bool, state: str | None, stale: bool) -> bool:
    """A card that waits for a tap, or a needs_you state off the shelf."""
    return bool(live_card) or (state == "needs_you" and not stale)


def settled(*, state: str | None, last_author: str | None, last_kind: str | None,
            last_outcome: str | None) -> bool:
    """The thread is closed, or its last movement is the owner's own act or
    the status line of a card he answered."""
    return (state in SETTLED_STATES or last_author == "owner"
            or (last_kind == "status" and last_outcome in ANSWERED))


def kind(*, live_card: bool, state: str | None, stale: bool, replies: int,
         last_author: str | None, last_kind: str | None, last_outcome: str | None,
         moved_at: float, began_at: float, now: float) -> str | None:
    """WAITS, MOTION, SETTLED or None (nothing moves it). A thread that
    waits on the owner is WAITS whatever else is true. A thread with a
    running turn is MOTION. Otherwise a settled one is SETTLED, and one
    with a reply from the other side, moved within ACTIVE_S, is MOTION
    only when it began before that window: a thread begun since is at the
    foot of Everything's list already."""
    if waits_on_you(live_card=live_card, state=state, stale=stale):
        return WAITS
    if state == "working":
        return MOTION
    if settled(state=state, last_author=last_author, last_kind=last_kind, last_outcome=last_outcome):
        return SETTLED
    since = now - ACTIVE_S
    if replies > 0 and moved_at > since and began_at < since:
        return MOTION
    return None


def is_active(**row) -> bool:
    """Active now holds WAITS and MOTION threads."""
    return kind(**row) in (WAITS, MOTION)
