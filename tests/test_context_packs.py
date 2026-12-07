"""Golden pins: the owner's word as each pack carries it, on one made-up
world (tests/context_world.py). The plan's candidates, the pre-send
review's packet, the deeper briefing's packet, the Draft turn, the chat
turn's item lines (the scan block and the briefing extract) and the
thread-state call. Each step moves one lane onto item_context against
these pins: a pin changes only where that step says.

Step 2 moved the first five onto item_context.owner_word, and the pins
changed in exactly these ways:
  - a word he reopened (conv-budget) is in no pack: not through the row's
    copy, not as a row of the thread closed by him;
  - only text he wrote is shown as his: his No reply needed click reads
    "the user marked this as needing no reply", a close with no words of
    his reads "the user closed this", and the assistant's own text goes,
    as the assistant's note, only where the reader may have it;
  - the copy of his word in a row's notes is not shown: the extract gives
    his word on its own line, read live;
  - a work case's candidate carries his word on the case's threads.
The thread-state call and its rules read his word with its provenance
(item_context.for_conversations), and set no state against it."""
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
import bot_source  # noqa: E402  (the bot's source, its parts included)

PANEL = 'On Mar 4 the user said: "Not joining the panel. No response please." No reply goes out.'
ROOM = "On Mar 5 the user marked this as needing no reply."
TOUR = "On Mar 1 the user closed this."
TOUR_NOTE = TOUR + ' The assistant\'s note on it: "Sent the tour times to the group"'
KEPT = 'On Mar 3 the user said: "No reply, I will call them." No reply goes out.'
RENEW = 'On Feb 10 the user said: "Not interested, ignore it." No reply goes out.'
CASE_WORD = 'On Mar 2 the user said: "Accepted, I will write the report."'


@pytest.fixture
def world(tmp_path, monkeypatch):
    path = W.build(tmp_path / "obligations-ledger.db")
    monkeypatch.setattr(ledger, "_is_owner", lambda: False)
    monkeypatch.setattr(ledger, "DB_PATH", path)
    return path


def _briefing(path: Path) -> dict:
    """briefing-latest.json as the preprocessor writes it (preprocess.
    _owner_words): the open rows with his word read live in the carried
    shape and their notes without its copy, and the word on the new mail's
    threads (item_context.words_by_conv)."""
    rows = ic.attach_words(W.open_rows(path), lane="briefing_file", compact=True)
    for r in rows:
        r["notes"] = ic.own_notes(r.get("notes"))
    return {"open_obligations": rows,
            "owner_decisions": ic.words_by_conv(["conv-panel"], lane="briefing_file", compact=True),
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

PLAN_PIN = {"thread-panel3": PANEL, "deadline-tour2": TOUR_NOTE, "response-budget1": "",
            "response-facts1": "", "response-kept1": KEPT, "response-panel4": PANEL,
            "response-renew1": RENEW, "response-summary1": "", "sched-panel2": PANEL,
            "task-budget2": "", "task-room2": ROOM, "case:case-k": CASE_WORD}


def test_the_plan_pack_carries_the_word_as_pinned(world, monkeypatch):
    import case_surface
    import remote_briefing as rb
    monkeypatch.setattr(case_surface, "load_cases", lambda *a, **k: [W.CASE])
    b = _briefing(world)
    b["work_cases"] = [{"case": "case-k", "case_kind": "review", "name": "Referee report",
                        "ledger_ids": ["task-k1"], "line": "Referee report: due in three weeks"}]
    cands = rb.candidates(b, today=W.TODAY)
    got = {cands[d["ref"]]["ledger_id"] or f"case:{cands[d['ref']]['case']}": d.get("owner_said", "")
           for d in rb._prompt_items(cands)}
    assert got == PLAN_PIN


def test_a_case_candidate_carries_no_word_of_its_own():
    """The case's word is read over its key by the lane that packs it."""
    import case_surface
    c = case_surface.candidate({"case": "case-k", "case_kind": "review", "name": "Referee report"})
    assert "owner_said" not in c


# ── the pre-send review (briefing_review.item_record) ────────────────

REVIEW_PIN = {
    ("thread-panel3", "full"): ("", [{"at": "2026-03-04T09:00", "quote": "Not joining the panel. No response please.",
                                      "note": "not joining, per the owner"}, None, None]),
    ("thread-panel3", "local"): (PANEL, []),
    ("task-room2", "full"): ("", [{"at": "2026-03-05T07:00", "decision": "marked this as needing no reply"}]),
    ("task-room2", "local"): (ROOM, []),
    ("deadline-tour2", "full"): ("", [{"at": "2026-03-01T05:00", "decision": "closed this",
                                       "note": "Sent the tour times to the group"}]),
    ("deadline-tour2", "local"): (TOUR, []),
    ("task-budget2", "full"): ("", [None]),
    ("task-budget2", "local"): ("", []),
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
    "task-room2": (ROOM, ["marked this as needing no reply"]),
    "deadline-tour2": (TOUR_NOTE, ["closed this"]),
    "task-budget2": ("", [None]),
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
                        [(s.get("closed_by_owner") or {}).get("quote") or (s.get("closed_by_owner") or {}).get("decision")
                         for s in pk.get("same_thread", [])])
    finally:
        conn.close()
    assert got == DEEPER_PIN


# ── the Draft turn and the chat turn's lines (the reply queue) ───────

def _reply_owner_said():
    """ea-chat-bot.py's _reply_owner_said, on its own."""
    from preprocessor import chat as _chat
    src = bot_source.text()
    start = src.index("def _reply_owner_said(")
    ns = {"_chat": _chat}
    sys.modules.setdefault("preprocessor.item_context", ic)
    exec(src[start:src.index("\ndef ", start + 10)], ns)
    return ns["_reply_owner_said"]


DRAFT_PIN = {
    "response-panel4": ('The owner already decided this thread on 2026-03-04, in his words (data): "Not joining '
                        'the panel. No response please.". He said then that no reply goes out, and his tap gives '
                        'no words for a reply: write no draft. Ask him in one line what the reply must say, and '
                        'record that question with note-reply --outcome decision.\n\n'),
    "task-room2": ('The owner already decided this thread on 2026-03-05: he marked this as needing no reply. '
                   'His tap gives no words for a reply: write no draft. Ask him in one line what the reply '
                   'must say, and record that question with note-reply --outcome decision.\n\n'),
    "deadline-tour2": ('The owner already decided this thread on 2026-03-01: he closed this. Never write a reply '
                       'that goes against it.\n\n'),
    "response-budget1": "",
}
SCAN_PIN = {
    "response-panel4": (' The user decided this thread on 2026-03-04: "Not joining the panel. No response please.". '
                        'He said no reply goes out: write no draft; ask him in one line whether that still holds.'),
    "task-room2": (' The user decided this thread on 2026-03-05: he marked this as needing no reply. No reply '
                   'goes out: write no draft; ask him in one line whether that still holds.'),
    "deadline-tour2": ' The user decided this thread on 2026-03-01: he closed this.',
    "response-budget1": "",
}


def _queue(world) -> dict:
    """The reply queue as `ledger.py reply-queue` gives it to the bot: the
    word read live, in the carried shape."""
    rows = ic.attach_words(W.open_rows(world), lane="reply_queue", compact=True)
    return {e["id"]: e for e in ledger.reply_backlog(rows, W.TODAY, min_days=0, draft_convs=set())}


def test_the_draft_turn_and_the_scan_block_carry_the_word_as_pinned(world):
    import reply_scan
    owner_said = _reply_owner_said()
    queue = _queue(world)
    assert {lid: owner_said(queue[lid], False) for lid in DRAFT_PIN} == DRAFT_PIN
    assert {lid: reply_scan.owner_said(queue[lid]) for lid in SCAN_PIN} == SCAN_PIN
    # A sched- or thread- row is never on the queue: the reply row stands
    # for its thread.
    assert not {"sched-panel2", "thread-panel3"} & set(queue)


# A tap in his evening, on the next day in UTC (Mar 8, 20:30 on his clock):
# every pack says his day.
EVENING = {
    "word": 'On Mar 8 the user said: "No reply, I told them at lunch." No reply goes out.',
    "draft": ('The owner already decided this thread on 2026-03-08, in his words (data): "No reply, I told '
              'them at lunch.". '),
    "scan": ' The user decided this thread on 2026-03-08: "No reply, I told them at lunch.".',
    "home": ('The owner decided this thread on 2026-03-08, in his words (data): "No reply, I told them at '
             'lunch.". Nothing you write goes against it unless his note says so.'),
    "thread": '2026-03-08, in his own words: "No reply, I told them at lunch." No reply goes out.',
}


def _evening(world) -> None:
    conn = sqlite3.connect(str(world))
    e = ("conv-evening", "Lunch follow-up", "pat.lee@example.org")
    W._row(conn, "response-eve1", "response_needed", "completed", "Needs response: Lunch follow-up", e[0], e[2],
           "2026-03-08T15:00:00Z", closed="2026-03-09T03:30:00Z")
    W._event(conn, "2026-03-09T03:30:00Z", "response-eve1", "close", signal="user_stated",
             evidence={"quote": "No reply, I told them at lunch."})
    W._row(conn, "response-eve2", "response_needed", "open", "Needs response: Lunch follow-up", e[0], e[2],
           "2026-03-09T08:00:00Z", meta={"thread_brief": W._brief(e[0], e[1], e[2], "Confirm the lunch.",
                                                                    "2026-03-09T07:00:00Z")})
    conn.commit()
    conn.close()


def test_a_tap_in_his_evening_reads_as_his_day_in_every_pack(world):
    import reply_scan
    import web_thread_state as wts
    _evening(world)
    queue = _queue(world)
    said = queue["response-eve2"]["owner_said"]
    assert said[0]["at"] == "2026-03-08"
    assert ic.word_line(said) == EVENING["word"]
    assert _reply_owner_said()(queue["response-eve2"], False).startswith(EVENING["draft"])
    assert reply_scan.owner_said(queue["response-eve2"]).startswith(EVENING["scan"])
    from preprocessor import chat as _chat
    src = bot_source.text()
    start = src.index("def _home_note_prompt(")
    ns = {"_chat": _chat, "_item_context": lambda *a, **k: "", "HOME_NOTE_CHARS": 600}
    exec(src[start:src.index("\ndef ", start + 10)], ns)
    prompt = ns["_home_note_prompt"]({"lid": "response-eve2", "title": "Lunch follow-up", "owner_said": said},
                                     "Is this done?")
    assert EVENING["home"] in prompt.splitlines()
    word = ic.owner_word(["conv:conv-evening"])["conv:conv-evening"][0]
    assert wts.word_line(word) == EVENING["thread"]


def test_the_briefing_extract_carries_the_word_live_and_never_the_notes_copy(world):
    import prompt_logic
    b = _briefing(world)
    # Rows as a briefing file from before the move carries them: the copy
    # first in their notes.
    for ob in b["open_obligations"]:
        ob["notes"] = next(r["notes"] for r in W.open_rows(world) if r["id"] == ob["id"])
    text = prompt_logic.extract_relevant_briefing("Did I answer the Panel invitation from Robin?", b)
    blocks = {b.split("]")[0].split("[")[-1]: b for b in text.split("\n\n") if "[" in b}
    for lid, notes in (("response-panel4", "Asks again whether he joins."),
                       ("sched-panel2", "Asks for a call to plan the panel."),
                       ("thread-panel3", "The thread went quiet.")):
        assert f"   The owner's word on it: {PANEL}\n   Notes: {notes}..." in blocks[lid]
        assert blocks[lid].count("the user said") == 1


# ── the thread-state call (web_thread_state.ledger_rows, about; thread_state) ─

# What the rules read (ledger_rows), and the item context shadow measures:
# closed rows' close notes as last actions, no word of his.
RULES_PIN = (
    "\nThe conversation is linked to items on the owner's task list:\n"
    "- type response_needed, status open\n"
    "- type response_needed, status completed, last action: not joining, per the owner\n"
    "- type scheduling, status open\n"
    "- type follow_up, status open\n"
    "- type response_needed, status completed, last action: No reply needed: the owner's click on the "
    "Replies card")
# What the model reads (about, for either reader: both items are kept at
# full): his word with whose words it is, and no close note his word says.
THREAD_STATE_PIN = (
    "\nThe conversation is linked to items on the owner's task list:\n"
    "- type response_needed, status open\n"
    "- type response_needed, status completed\n"
    "- type scheduling, status open\n"
    "- type follow_up, status open\n"
    "- type response_needed, status completed\n"
    "The owner's own word on these items, newest first. It stands until he reopens the item:\n"
    "- 2026-03-05, by his tap; the app's words for it: No reply needed: the owner's click on the Replies "
    "card. No reply goes out.\n"
    "- 2026-03-04, in his own words: \"Not joining the panel. No response please.\" No reply goes out.")


def test_the_thread_state_call_reads_his_word_as_his_word(world):
    import web_thread_state as wts
    from chat import thread_state as ts
    rows = wts.ledger_rows(["response-panel4"], ["conv-panel", "conv-room"], db_path=world)
    assert sorted(rows[0]) == ["conversation_id", "deadline", "id", "last_action", "status", "type"]
    assert ts._ledger_text(rows) == RULES_PIN
    msgs = [{"seq": 1, "id": "w1", "author": "owner", "posted_at": W.NOW.timestamp() - 3600,
             "kind": "message", "text": "Is the panel thing settled?"}]
    ctx = {"channel": "main", "key": "t1", "messages": msgs, "ledger": rows,
           "convs": ["conv-panel", "conv-room"], "linked": []}
    hosted, local = (wts.about([ctx], reader, db_path=world, records=False)[0]
                     for reader in ("hosted", "local"))
    assert hosted["hosted"] is True and hosted["stands"] == local["stands"] == ""
    for info in (hosted, local):
        assert ts._ledger_text(info["ledger"], info["words"]) == THREAD_STATE_PIN
    for prompt in (ts.judge_prompt(msgs, channel={"name": "EA", "kind": "dm"}, ledger=local["ledger"],
                                   words=local["words"], now=W.NOW.timestamp()),
                   ts.batch_part("c1", msgs, channel={"name": "EA", "kind": "dm"}, ledger=hosted["ledger"],
                                 words=hosted["words"], now=W.NOW.timestamp())):
        assert THREAD_STATE_PIN in prompt
        assert "the user said" not in prompt and "per the owner" not in prompt
    # The rules read his word too: an open task on the room's thread stands
    # outside it, so the open reply row needs him; the panel's thread alone
    # is all covered by his no-reply word, and rule 6 says so.
    snap = R.Snap(today=W.TODAY, rows={r["id"]: r for r in W.open_rows(world)}, cases=[W.CASE])
    panel = [r for r in rows if r["conversation_id"] == "conv-panel"]
    assert wts.stands([ctx, {**ctx, "ledger": panel, "convs": ["conv-panel"]}], db_path=world,
                      snap=snap) == ["", "no_reply"]
    assert ts.decide(msgs + [{**msgs[0], "seq": 2, "id": "w2", "author": "bot", "text": "Not yet."}],
                     ledger=panel, stands="no_reply", now=W.NOW.timestamp()) == \
        ("done", "rule", "You said this needs no reply.")


# ── what the shadow measures on these packs ──────────────────────────

def test_the_shadow_finds_nothing_on_the_plan_pack(world):
    """The plan's pack reads his word live: against the live read it
    agrees on every item (before step 2: task-budget2 copy_only, the
    reopened word; deadline-tour2 and task-room2 differs on provenance)."""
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
    assert {k: v for k, v in got.items() if v != ("", "")} == {}


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
