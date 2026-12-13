"""The briefing's sections, in one map: what each surface calls a section,
and the orders each surface keeps.

A section is an id: top, flex, needs, draft, escalated, due, followup,
since, pending, critical, important, also, letters. WORDS holds, per id
(in the order the review's prompt lists them), its name on each surface
that shows it:

    post     the local briefing's own headings (remote_briefing.py)
    room     a project room's post (briefing_rooms.py)
    review   how the pre-send review's prompt and notes name it
             (briefing_review.py)

The surfaces word some sections differently ("Get done today" in the post,
"Do today" in a room): the words are each surface's own
as they were, held here so one choice per section is one edit here. The
orders are each surface's own too: REVIEW_RANK (of two items on one row,
the earlier section's stays), POST_ORDER (a thread shows in the first
section that has it), ROOM_ORDER (a room post's order) and HOME (the
sections of the list each run keeps beside its record, by lane: the items
the hosted pass rewrites the briefings of, remote_briefing.home_view).
Today never lists them: it lists the ranking and the ledger
(home_screen.py).
"""
from __future__ import annotations

WORDS: dict[str, dict[str, str]] = {
    "top": {"post": "Get done today", "room": ":dart: Do today", "review": "Get done today"},
    "flex": {"post": "Flexes", "room": ":leaves: Flex", "review": "Flexes"},
    "needs": {"post": "Answer needed", "room": ":question: Answer needed", "review": "Answer needed"},
    "draft": {"post": "Drafts ready", "room": ":envelope: Draft ready (Send is in {place})",
              "review": "Drafts ready (the owner gets a Send card)"},
    "escalated": {"post": "Sent to Claude", "room": ":arrow_up: Sent to Claude", "review": "Sent to Claude"},
    "due": {"room": ":alarm_clock: Due", "review": "the date banner at the top"},
    "followup": {"review": "a Follow-up due line"},
    "since": {"post": "Since this morning", "room": ":new: Since this morning", "review": "Since this morning"},
    "pending": {"post": "Answer needed", "room": ":hourglass: Answer needed", "review": "Answer needed"},
    "critical": {"review": "Critical"},
    "important": {"review": "Important"},
    "also": {"review": "Also open here (a room post)"},
    "letters": {"room": ":memo: Letter",
                "review": "Letters and other work he owes (one line per case: a letter, a review, a form, "
                          "a report)"},
}
REVIEW_RANK = ("top", "needs", "escalated", "critical", "since", "flex", "important",
               "pending", "due", "letters", "followup")
POST_ORDER = ("top", "needs", "escalated", "flex", "due")
ROOM_ORDER = ("top", "needs", "draft", "escalated", "flex", "due", "since", "pending", "letters")
HOME = {"morning-briefing": ("due", "top", "needs", "flex"),
        "afternoon-catchup": ("since", "pending")}


def word(section: str, surface: str) -> str:
    """What `surface` calls `section`."""
    return WORDS[section][surface]


def words(surface: str) -> dict[str, str]:
    """{section: its name} on `surface`, for the sections it names."""
    return {sec: w[surface] for sec, w in WORDS.items() if surface in w}


def room_heads() -> dict[str, str]:
    """{section: a room post's heading}, in ROOM_ORDER."""
    return {sec: WORDS[sec]["room"] for sec in ROOM_ORDER}
