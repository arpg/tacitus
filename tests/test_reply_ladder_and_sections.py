"""The reply ladder and the briefing's sections, each held in one place.

The ladder (when a reply is drafted, named and ranked) is the ledger's;
Home, the bot's Replies card and the CLI read it from there. The sections
(their names on each surface and the orders each surface keeps) are one
map (briefing_sections.py); Home, the local post, its pre-send review and
the room posts read their labels and orders from it. The wordings still
differ by surface, as they did before the map; these pins hold each.

Made-up rows, a pinned day.
"""
from __future__ import annotations

import sys
from datetime import date, datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "botcore"))

import briefing_review as BR  # noqa: E402
import briefing_rooms as ROOMS  # noqa: E402
import home_screen as H  # noqa: E402
import ledger  # noqa: E402
import remote_briefing as RB  # noqa: E402

TODAY = date(2026, 11, 23)


# ── the ladder ────────────────────────────────────────────────────────

def test_the_ladder_drafts_on_day_one_names_on_day_three_and_ranks_on_day_five():
    assert [ledger.reply_rung(a) for a in (None, 0, 1, 2, 3, 4, 5, 9)] == \
        ["", "", "draft", "draft", "name", "name", "ask", "ask"]


def _owed(rid: str, day: str) -> dict:
    return {"id": rid, "type": "response_needed", "status": "open", "source_message_id": f"m-{rid}",
            "conversation_id": f"conv-{rid}", "date_identified": f"{day}T15:00:00+00:00",
            "description": f"Reply to {rid}"}


def test_the_backlog_starts_at_the_ladders_first_rung_unless_asked_for_today():
    rows = [_owed("today", "2026-11-23"), _owed("yesterday", "2026-11-22"), _owed("old", "2026-11-18")]
    got = ledger.reply_backlog(rows, TODAY, zone=timezone.utc)
    assert [(e["id"], e["age_days"], e["rung"]) for e in got] == [("old", 5, "ask"), ("yesterday", 1, "draft")]
    got = ledger.reply_backlog(rows, TODAY, zone=timezone.utc, min_days=0)
    assert [e["id"] for e in got] == ["old", "yesterday", "today"]
    assert ledger.REPLY_BACKLOG_CAP == 40


# ── the sections ──────────────────────────────────────────────────────

def test_home_names_the_posts_sections_in_its_own_words():
    assert H.VIEW_SECTIONS == {"top": ("To do", False), "due": ("Due", False), "flex": ("Can wait", False),
                               "needs": ("Answer needed", True), "since": ("New today", False),
                               "pending": ("Waiting on you", True)}


def test_the_review_names_and_ranks_the_sections_in_its_words():
    assert BR.SECTION_NAMES == {
        "top": "Get done today", "flex": "Flexes", "needs": "Answer needed",
        "draft": "Drafts ready (the owner gets a Send card)", "escalated": "Sent to Claude",
        "due": "the date banner at the top", "followup": "a Follow-up due line",
        "since": "Since this morning", "pending": "Answer needed",
        "critical": "Critical", "important": "Important", "also": "Also open here (a room post)",
        "letters": "Letters and other work he owes (one line per case: a letter, a review, a form, a report)",
    }
    assert BR.SECTION_RANK == ("top", "needs", "escalated", "critical", "since", "flex", "important",
                               "pending", "due", "letters", "followup")


def test_a_room_post_heads_each_section_in_its_order():
    assert list(ROOMS.SECTIONS.items()) == [
        ("top", ":dart: Do today"), ("needs", ":question: Answer needed"),
        ("draft", ":envelope: Draft ready (Send is in {place})"), ("escalated", ":arrow_up: Sent to Claude"),
        ("flex", ":leaves: Flex"), ("due", ":alarm_clock: Due"), ("since", ":new: Since this morning"),
        ("pending", ":hourglass: Answer needed"), ("letters", ":memo: Letter")]


def test_the_local_post_keeps_its_thread_order_and_its_home_sections():
    assert RB._SECTION_ORDER == ("top", "needs", "escalated", "flex", "due")
    assert RB.HOME_SECTIONS == {"morning-briefing": ("due", "top", "needs", "flex"),
                                "afternoon-catchup": ("since", "pending")}


def test_the_local_morning_post_heads_its_sections_as_before():
    now = datetime(2026, 11, 23, 15, 0, tzinfo=timezone.utc)
    cands = {"r1": {"title": "Send the poster", "ledger_id": "task-1", "conversation_id": "c1"},
             "r2": {"title": "Book the room", "ledger_id": "task-2", "conversation_id": "c2"}}
    plan = {"get_done_today": [{"ref": "r1"}], "flexes": [{"ref": "r2"}], "needs_you": [], "drafts": [],
            "escalate": []}
    post = RB.render_morning({}, cands, plan, now=now, drafts=[], escalated=[])
    assert ":dart: *Get done today* (in this order, fitted to your gaps)" in post
    assert ":leaves: *Flexes* (fine today, fine tomorrow)" in post
