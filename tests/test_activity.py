"""The one meaning of active (botcore.chat.activity): waits on you, in
motion, settled. One table of cases runs through the bot's rule here and
through the app's mirror (tests/test_webui_everything.py), so the two
cannot drift. Made-up data only."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "botcore"))

from botcore.chat import activity  # noqa: E402

NOW, DAY = 1_800_000_000.0, 86400
BASE = dict(live_card=False, state="none", stale=False, replies=1, last_author="bot", last_kind="message",
            last_outcome=None, moved_at=NOW - 3600, began_at=NOW - 2 * DAY)
# (name, changes to BASE, expected)
CASES = [
    ("a live card waits", dict(live_card=True, state="done"), "waits"),
    ("needs_you off the shelf waits", dict(state="needs_you"), "waits"),
    ("needs_you on the shelf does not wait, the other side moved", dict(state="needs_you", stale=True), "motion"),
    ("a running turn", dict(state="working", last_author="owner", replies=0), "motion"),
    ("done is settled", dict(state="done"), "settled"),
    ("his own message last is settled", dict(last_author="owner"), "settled"),
    ("an answered card's line last is settled", dict(last_kind="status", last_outcome="acted"), "settled"),
    ("an expired card's line last is settled", dict(last_kind="status", last_outcome="expired"), "settled"),
    ("a failed card's line is the other side's move", dict(last_kind="status", last_outcome="failed"), "motion"),
    ("the assistant answered last in an open thread", dict(), "motion"),
    ("a waiting state, the assistant last", dict(state="waiting"), "motion"),
    ("no reply is no movement", dict(replies=0), None),
    ("a move older than a day is none", dict(moved_at=NOW - 2 * DAY + 60), None),
    ("a thread begun today is at the list's foot", dict(began_at=NOW - 3600), None),
]


def test_the_table_of_cases():
    for name, change, want in CASES:
        got = activity.kind(**{**BASE, **change}, now=NOW)
        assert got == want, (name, got)


def test_active_is_waits_or_motion_and_never_settled():
    for name, change, want in CASES:
        assert activity.is_active(**{**BASE, **change}, now=NOW) == (want in ("waits", "motion")), name
