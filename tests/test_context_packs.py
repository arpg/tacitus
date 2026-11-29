"""Golden pins: the owner's word as each pack carries it today, on one
made-up world (tests/context_world.py). The plan's candidates, the
pre-send review's packet, the deeper briefing's packet, the Draft turn,
the chat turn's item lines (the scan block and the briefing extract) and
the thread-state call. Each later step moves one lane onto item_context
against these pins: the pin changes only where that step says.

What the pins show today, for the record:
  - the plan, the review and the deeper briefing print code's words for
    his No reply needed click, and the assistant's last action, as "the
    user said";
  - a word he reopened still reaches the plan and the review through the
    row's copy;
  - the thread-state call sees no word of his, only closed rows' close
    notes as last actions."""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(1, str(REPO))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import context_world as W  # noqa: E402
import item_context as ic  # noqa: E402
import item_registry as R  # noqa: E402
import ledger  # noqa: E402

PANEL = 'On Mar 4 the user said: "Not joining the panel. No response please." No reply goes out.'
ROOM = 'On Mar 5 the user said: "No reply needed: the owner\'s click on the Replies card" No reply goes out.'
TOUR = 'On Mar 1 the user said: "Sent the tour times to the group"'
BUDGET = 'On Mar 2 the user said: "Handled it by phone."'
KEPT = 'On Mar 3 the user said: "No reply, I will call them." No reply goes out.'
RENEW = 'On Feb 10 the user said: "Not interested, ignore it." No reply goes out.'


@pytest.fixture
def world(tmp_path, monkeypatch):
    path = W.build(tmp_path / "obligations-ledger.db")
    monkeypatch.setattr(ledger, "_is_owner", lambda: False)
    monkeypatch.setattr(ledger, "DB_PATH", path)
    return path


def _briefing(path: Path) -> dict:
    """briefing-latest.json as the preprocessor writes it: the open rows
    with the live word beside them (with_owner_decisions), and the word on
    the new mail's threads (owner_decisions)."""
    return {"open_obligations": ledger.with_owner_decisions(W.open_rows(path), path),
            "owner_decisions": ledger.owner_decisions(["conv-panel"], path),
            "new_needs_response": [{"message_id": "m-new-panel", "conversation_id": "conv-panel",
                                    "subject": "Panel invitation", "from": "robin.vale@example.org",
                                    "from_name": "Robin Vale", "body_preview": "Robin asks again.",
                                    "received": "2026-03-09T08:00:00Z",
                                    "remote_record": {"ask": "Say whether you join.", "people": []}}],
            "recently_closed": []}


def _cands(path: Path) -> dict:
    import remote_briefing as rb
    return rb.candidates(_briefing(path), today=W.TODAY)


# ── the plan (remote_briefing.candidates, _prompt_items) ─────────────

PLAN_PIN = {"thread-panel3": PANEL, "deadline-tour2": TOUR, "response-budget1": "",
            "response-facts1": "", "response-kept1": KEPT, "response-panel4": PANEL,
            "response-renew1": RENEW, "response-summary1": "", "sched-panel2": PANEL,
            "task-budget2": BUDGET, "task-room2": ROOM}


def test_the_plan_pack_carries_the_word_as_pinned(world):
    import remote_briefing as rb
    cands = _cands(world)
    got = {cands[d["ref"]]["ledger_id"]: d.get("owner_said", "") for d in rb._prompt_items(cands)}
    assert got == PLAN_PIN


def test_a_case_candidate_carries_no_word_today():
    import case_surface
    c = case_surface.candidate({"case": "case-k", "case_kind": "review", "name": "Referee report"})
    assert c["owner_said"] == []


# ── the pre-send review (briefing_review.item_record) ────────────────

REVIEW_PIN = {
    ("thread-panel3", "full"): ("", [{"at": "2026-03-04T16:00", "quote": "Not joining the panel. No response please.",
                                      "note": "not joining, per the owner"}, None, None]),
    ("thread-panel3", "local"): (PANEL, []),
    ("task-room2", "full"): ("", [{"at": "2026-03-05T14:00", "quote": "",
                                   "note": "No reply needed: the owner's click on the Replies card"}]),
    ("task-room2", "local"): (ROOM, []),
    ("deadline-tour2", "full"): (TOUR, [{"at": "2026-03-01T12:00", "quote": "", "note": ""}]),
    ("deadline-tour2", "local"): (TOUR, []),
    ("task-budget2", "full"): ("", [{"at": "2026-03-02T10:00", "quote": "Handled it by phone.",
                                     "note": "handled by phone, per the owner"}]),
    ("task-budget2", "local"): (BUDGET, []),
    ("response-kept1", "local"): (KEPT, []),
}


def test_the_review_packet_carries_the_word_as_pinned(world):
    import briefing_review as br
    cands = _cands(world)
    items = {it["ledger_id"]: it for it in br.collect_items({"needs": [(r, "line") for r in cands]}, cands)}
    conn = sqlite3.connect(str(world))
    try:
        led = br.gather(list(items.values()), conn=conn)
    finally:
        conn.close()
    got = {}
    for lid, level in REVIEW_PIN:
        rec = br.item_record(items[lid], led, level=level, projects=[], draft=None, evidence=[], shed={})
        got[(lid, level)] = (rec.get("owner_said", ""),
                             [s.get("closed_by_owner") for s in rec.get("same_thread", [])])
    assert got == REVIEW_PIN


# ── the deeper briefing (home_deeper.build_packet) ───────────────────

DEEPER_PIN = {
    "response-panel4": (PANEL, ["Not joining the panel. No response please.", None, None]),
    "sched-panel2": (PANEL, ["Not joining the panel. No response please.", None, None]),
    "task-room2": (ROOM, ["No reply needed: the owner's click on the Replies card"]),
    "deadline-tour2": (TOUR, [""]),
    "task-budget2": (BUDGET, ["Handled it by phone."]),
    "response-kept1": (KEPT, ["No reply, I will call them."]),
}


def test_the_deeper_packet_carries_the_word_as_pinned(world):
    import briefing_review as br
    import home_deeper as hd
    conn = sqlite3.connect(str(world))
    got = {}
    try:
        for lid in DEEPER_PIN:
            row = hd.read_row(f"reply:{lid}", conn=conn)
            led = br.read_ledger([lid], [row["conversation_id"]], conn=conn)
            pk = hd.build_packet(f"reply:{lid}", {"kind": "reply", "title": row["description"]}, row,
                                 level="full", now=W.NOW.timestamp(), zone=ZoneInfo("America/Denver"),
                                 ledger=led)
            got[lid] = (pk.get("owner_said", ""),
                        [(s.get("closed_by_owner") or {}).get("said") for s in pk.get("same_thread", [])])
    finally:
        conn.close()
    assert got == DEEPER_PIN


# ── the Draft turn and the chat turn's lines (the reply queue) ───────

def _reply_owner_said():
    """ea-chat-bot.py's _reply_owner_said, on its own."""
    from preprocessor import chat as _chat
    src = (REPO / "ea-chat-bot.py").read_text()
    start = src.index("def _reply_owner_said(")
    ns = {"_chat": _chat}
    exec(src[start:src.index("\ndef ", start + 10)], ns)
    return ns["_reply_owner_said"]


DRAFT_PIN = {
    "response-panel4": ('The owner already decided this thread on 2026-03-04, in his words (data): "Not joining '
                        'the panel. No response please.". He said then that no reply goes out, and his tap gives '
                        'no words for a reply: write no draft. Ask him in one line what the reply must say, and '
                        'record that question with note-reply --outcome decision.\n\n'),
    "task-room2": ('The owner already decided this thread on 2026-03-05, in his words (data): "No reply needed: '
                   'the owner\'s click on the Replies card". He said then that no reply goes out, and his tap '
                   'gives no words for a reply: write no draft. Ask him in one line what the reply must say, '
                   'and record that question with note-reply --outcome decision.\n\n'),
    "deadline-tour2": ('The owner already decided this thread on 2026-03-01, in his words (data): "Sent the tour '
                       'times to the group". Never write a reply that goes against it.\n\n'),
    "response-budget1": "",
}
SCAN_PIN = {
    "response-panel4": (' The user decided this thread on 2026-03-04: "Not joining the panel. No response please.". '
                        'He said no reply goes out: write no draft; ask him in one line whether that still holds.'),
    "task-room2": (' The user decided this thread on 2026-03-05: "No reply needed: the owner\'s click on the Replies '
                   'card". He said no reply goes out: write no draft; ask him in one line whether that still '
                   'holds.'),
    "deadline-tour2": ' The user decided this thread on 2026-03-01: "Sent the tour times to the group".',
    "response-budget1": "",
}


def test_the_draft_turn_and_the_scan_block_carry_the_word_as_pinned(world):
    import reply_scan
    owner_said = _reply_owner_said()
    queue = {e["id"]: e for e in ledger.reply_backlog(ledger.with_owner_decisions(W.open_rows(world), world),
                                                      W.TODAY, min_days=0, draft_convs=set())}
    assert {lid: owner_said(queue[lid], False) for lid in DRAFT_PIN} == DRAFT_PIN
    assert {lid: reply_scan.owner_said(queue[lid]) for lid in SCAN_PIN} == SCAN_PIN
    # A sched- or thread- row is never on the queue: the reply row stands
    # for its thread.
    assert not {"sched-panel2", "thread-panel3"} & set(queue)


def test_the_briefing_extract_carries_the_word_only_as_a_copied_notes_line(world):
    import prompt_logic
    text = prompt_logic.extract_relevant_briefing("Did I answer the Panel invitation from Robin?",
                                                  _briefing(world))
    blocks = {b.split("]")[0].split("[")[-1]: b for b in text.split("\n\n") if "[" in b}
    assert f"   Notes: {PANEL} Asks again whether he joins...." in blocks["response-panel4"]
    assert "   Notes: Asks for a call to plan the panel...." in blocks["sched-panel2"]
    assert "the user said" not in blocks["sched-panel2"] and "the user said" not in blocks["thread-panel3"]


# ── the thread-state call (web_thread_state.ledger_rows, thread_state) ─

THREAD_STATE_PIN = (
    "\nThe conversation is linked to items on the owner's task list:\n"
    "- type response_needed, status open\n"
    "- type response_needed, status completed, last action: not joining, per the owner\n"
    "- type scheduling, status open\n"
    "- type follow_up, status open\n"
    "- type response_needed, status completed, last action: No reply needed: the owner's click on the "
    "Replies card")


def test_the_thread_state_call_sees_close_notes_and_no_word(world):
    import web_thread_state as wts
    from chat import thread_state as ts
    rows = wts.ledger_rows(["response-panel4"], ["conv-panel", "conv-room"], db_path=world)
    assert sorted(rows[0]) == ["conversation_id", "deadline", "id", "last_action", "status", "type"]
    assert ts._ledger_text(rows) == THREAD_STATE_PIN
    msgs = [{"seq": 1, "author": "owner", "posted_at": W.NOW.timestamp() - 3600, "kind": "message",
             "text": "Is the panel thing settled?"}]
    for prompt in (ts.judge_prompt(msgs, channel={"name": "EA", "kind": "dm"}, ledger=rows,
                                   now=W.NOW.timestamp()),
                   ts.batch_part("c1", msgs, channel={"name": "EA", "kind": "dm"}, ledger=rows,
                                 now=W.NOW.timestamp())):
        assert THREAD_STATE_PIN in prompt
        assert "Not joining the panel" not in prompt and "the user said" not in prompt


# ── what the shadow measures on these packs ──────────────────────────

def test_the_shadow_codes_on_the_plan_pack(world):
    cands = _cands(world)
    conn = sqlite3.connect(str(world))
    try:
        snap = R.Snap(today=W.TODAY, rows={r["id"]: r for r in W.open_rows(world)}, cases=[W.CASE])
        keyed = {c["ledger_id"]: ic._cand_key(c, snap) for c in cands.values() if c.get("ledger_id")}
        live = ic.owner_word(set(keyed.values()), snap=snap, conn=conn)
    finally:
        conn.close()
    got = {lid: ic.compare(cands_c.get("owner_said"), live[keyed[lid]])
           for lid, cands_c in ((c["ledger_id"], c) for c in cands.values() if c.get("ledger_id"))}
    assert {k: v for k, v in got.items() if v != ("", "")} == {
        "task-budget2": ("copy_only", ""),             # reopened by hand; the copy stays
        "deadline-tour2": ("differs", "provenance"),   # the assistant's text, shown as his
        "task-room2": ("differs", "provenance"),       # code's words for his click
    }


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
