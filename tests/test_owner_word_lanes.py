"""The owner's word on an item reaches every lane through one definition
(item_context.owner_word): a reopen ends it everywhere, a no-reply word has
no day limit, code's words for his click are never shown as his, and the
lanes that act on their own (the hand-off, the scheduling seed and
pipeline, the proactive scheduler's drafts) hold it. One made-up world
(tests/context_world.py), a pinned clock."""
from __future__ import annotations

import json
import re
import sqlite3
import sys
import types
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(1, str(REPO))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import context_world as W  # noqa: E402
import closure  # noqa: E402
import draft_gate  # noqa: E402
import item_context as ic  # noqa: E402
import ledger  # noqa: E402
import remote_briefing as rb  # noqa: E402

import bot_source  # noqa: E402  (the bot's source, its parts included)
BOT_SRC = bot_source.text()
NOW = W.NOW.isoformat()


@pytest.fixture
def world(tmp_path, monkeypatch):
    path = W.build(tmp_path / "obligations-ledger.db")
    monkeypatch.setattr(ledger, "_is_owner", lambda: False)
    monkeypatch.setattr(ledger, "DB_PATH", path)
    return path


def _reopen_by_hand(path: Path, rid: str, ts: str = "2026-03-09T09:00:00Z") -> None:
    """His Not done on a row (a reopen that is not a renewal on new mail)."""
    conn = sqlite3.connect(str(path))
    W._event(conn, ts, rid, "reopen", signal="user_stated", actor="cli:cli",
             evidence={"closed_by": {"signal": "user_stated"}})
    conn.execute("UPDATE ledger SET status = 'open', closed_at = NULL WHERE id = ?", (rid,))
    conn.commit()
    conn.close()


def _old_no_reply(path: Path) -> None:
    """conv-old: he closed a row with "No reply needed" on Jan 5, 64 days
    before the clock; a scheduling row came on the thread on Mar 8, with a
    reply drafted on it."""
    conn = sqlite3.connect(str(path))
    W._row(conn, "response-old1", "response_needed", "completed", "Needs response: Lab visit", "conv-old",
           "sam.ito@example.org", "2026-01-02T09:00:00Z", closed="2026-01-05T09:00:00Z",
           last_action="no reply, per the owner")
    W._event(conn, "2026-01-05T09:00:00Z", "response-old1", "close", signal="user_stated",
             evidence={"quote": "No reply needed, thanks."}, note="no reply, per the owner")
    W._row(conn, "sched-old2", "scheduling", "open", "Scheduling request: Lab visit", "conv-old",
           "sam.ito@example.org", "2026-03-08T09:00:00Z", notes="Asks for a time to visit.",
           meta={"thread_brief": W._brief("conv-old", "Lab visit", "sam.ito@example.org",
                                          "Pick a time to visit.", "2026-03-08T08:00:00Z")})
    conn.commit()
    conn.close()


# ── a reopen ends his word everywhere ────────────────────────────────

def test_a_reopened_no_reply_item_drafts_again(world):
    """He said no reply on conv-panel, then reopened the row by hand: no
    lane holds the word any more, though response-panel4 still carries the
    copy in its metadata and its notes."""
    panel4 = ledger.get_entry("response-panel4")
    assert panel4["owner_said"] and "the user said" in panel4["notes"]          # the copy is there
    before = draft_gate.cron_refusal(run_id="cron-morning-briefing-1", conversation_id="conv-panel",
                                     rows=[panel4], body="Thanks, happy to join.", keep_records=False)
    assert before.startswith("the owner said no reply on this thread on Mar 4")

    _reopen_by_hand(world, "response-panel1")
    assert ic.words_for(["conv-panel"], lane="test") == [[]]
    panel4 = ledger.get_entry("response-panel4")
    assert panel4["owner_said"]                                                 # the copy stays...
    assert draft_gate.cron_refusal(run_id="cron-morning-briefing-1", conversation_id="conv-panel",
                                   rows=[panel4], body="Thanks, happy to join.", keep_records=False) == ""
    # ...and no pack reads it: the plan drafts again, the queue holds no word.
    b = {"open_obligations": W.open_rows(world), "owner_decisions": {}, "recently_closed": []}
    cands = rb.candidates(b, today=W.TODAY)
    panel = [c for c in cands.values() if c.get("conversation_id") == "conv-panel"]
    assert panel and not any(c.get("owner_said") for c in panel)
    assert not any("the user said" in json.dumps(d) for d in rb._prompt_items(cands)
                   if cands[d["ref"]].get("conversation_id") == "conv-panel")
    rows = ic.attach_words(W.open_rows(world), lane="reply_queue", compact=True)
    queue = [e for e in ledger.reply_backlog(rows, W.TODAY, min_days=0, draft_convs=set())
             if e["conversation_id"] == "conv-panel"]
    assert queue and not any("owner_said" in e for e in queue)


# ── no day limit on a no-reply word ──────────────────────────────────

def test_a_no_reply_word_older_than_45_days_still_holds(world):
    import briefing_review as br
    _old_no_reply(world)
    (word,) = ic.words_for(["conv-old"], lane="test")
    assert [(d["at"], d["no_reply"], d["said"]) for d in word] == [("2026-01-05", True, "No reply needed, thanks.")]
    # the draft gate at create-reply
    assert draft_gate.cron_refusal(run_id="cron-morning-briefing-1", conversation_id="conv-old", rows=[],
                                   body="Tuesday works.", keep_records=False).startswith(
        "the owner said no reply on this thread on Jan 5")
    # the pre-send review's own hold, 64 days on
    item = {"ref": "R1", "section": "draft", "sections": ["draft"], "ledger_id": "sched-old2",
            "conversation_id": "conv-old", "line": "Lab visit"}
    ic.attach_words([item], lane="review")
    conn = sqlite3.connect(str(world))
    try:
        led = br.gather([item], conn=conn)
    finally:
        conn.close()
    verdict = br.hard_checks([item], led, today=W.TODAY)["R1"]
    assert verdict == {"action": "hold-draft", "by": "code",
                       "why": 'you closed this thread on Jan 5: "No reply needed, thanks."'}


def test_a_closed_word_that_new_mail_followed_holds_no_draft_but_no_reply_does(world):
    """His close in other words ends by its nature: mail that came after it
    can ask something new. "No reply" does not end."""
    import briefing_review as br
    rows = [{"id": "response-a", "status": "completed",
             "metadata": json.dumps({"thread_brief": {"last_inbound": "2026-03-06T08:00:00Z"}})}]
    done = {"row": "response-a", "ts": "2026-03-04T16:00:00Z", "at": "2026-03-04", "signal": "user_stated",
            "said": "Handled it by phone.", "no_reply": False, "provenance": "owner"}
    assert br.word_hold({"owner_said": [done]}, rows, {}) == ""
    assert br.word_hold({"owner_said": [dict(done, ts="2026-03-07T10:00:00Z", at="2026-03-07")]}, rows, {}) == \
        'you closed this thread on Mar 7: "Handled it by phone."'
    no = dict(done, said="", no_reply=True, signal="user_handled", provenance="code")
    assert br.word_hold({"owner_said": [no]}, rows, {}) == "on Mar 4 you marked this as needing no reply"


# ── only his words are his ───────────────────────────────────────────

CLICK = re.escape(W.REPLY_CARD_NOTE)
NOT_HIS = (re.compile(r'(?:said|words \(data\)): \\?"' + CLICK), re.compile(r'"quote": "' + CLICK),
           re.compile(r'(?:said|words \(data\)): \\?"Sent the tour times'),
           re.compile(r'"quote": "Sent the tour times'))


def _fn(name: str, ns: dict):
    start = BOT_SRC.index(f"\ndef {name}(")
    exec(BOT_SRC[start:BOT_SRC.index("\ndef ", start + 1)], ns)
    return ns[name]


def test_code_words_for_his_click_are_never_his_words_in_any_pack(world, monkeypatch):
    import briefing_review as br
    import home_deeper as hd
    import prompt_logic
    import reply_scan
    from preprocessor import chat as _chat
    sys.modules.setdefault("preprocessor.item_context", ic)
    texts = []
    b = {"open_obligations": ic.attach_words(W.open_rows(world), lane="briefing_file", compact=True),
         "owner_decisions": {}, "recently_closed": []}
    cands = rb.candidates(b, today=W.TODAY)
    for c in cands.values():
        c["keep_level"] = "full"
    texts.append(json.dumps(rb._prompt_items(cands)))
    texts += [json.dumps(rb._escalation(c, {"why": "w", "task": "t"}, W.NOW)) for c in cands.values()]
    items = {it["ledger_id"]: it for it in br.collect_items({"needs": [(r, "line") for r in cands]}, cands)}
    conn = sqlite3.connect(str(world))
    try:
        led = br.gather(list(items.values()), conn=conn)
        for lid in ("task-room2", "deadline-tour2"):
            for level in ("full", "summary", "facts", "local"):
                texts.append(json.dumps(br.item_record(items[lid], led, level=level, projects=[], draft=None,
                                                       evidence=[], shed={})))
            row = hd.read_row(f"reply:{lid}", conn=conn)
            pk = hd.build_packet(f"reply:{lid}", {"kind": "reply", "title": "t"}, row, level="full",
                                 now=W.NOW.timestamp(), zone=ZoneInfo("America/Denver"),
                                 ledger=br.read_ledger([lid], [row["conversation_id"]], conn=conn))
            texts.append(json.dumps(pk))
    finally:
        conn.close()
    rows = ic.attach_words(W.open_rows(world), lane="reply_queue", compact=True)
    queue = ledger.reply_backlog(rows, W.TODAY, min_days=0, draft_convs=set())
    owner_said = _fn("_reply_owner_said", {"_chat": _chat})
    texts += [owner_said(e, False) + reply_scan.owner_said(e) for e in queue]
    texts.append(prompt_logic.extract_relevant_briefing("Seminar room and the lab tour headcount",
                                                        {"open_obligations": W.open_rows(world)}))
    joined = "\n".join(texts)
    assert "marked this as needing no reply" in joined and "closed this" in joined
    for pat in NOT_HIS:
        assert not pat.search(joined), pat.pattern
    assert W.REPLY_CARD_NOTE not in joined


def test_a_tap_in_a_rows_history_reads_as_what_he_did():
    import briefing_review as br
    tap = {"ts": "2026-03-05T14:00:00", "kind": "close", "signal": "user_stated", "actor": "cli:web",
           "evidence": json.dumps({"quote": "marked done in the web chat"})}
    said = dict(tap, evidence=json.dumps({"quote": "Done, I called them."}))
    assert br._event_view(tap, br.CAP)["decision"] == "marked this done"
    assert "quote" not in br._event_view(tap, br.CAP)
    assert br._event_view(said, br.CAP)["quote"] == "Done, I called them."


def test_the_click_and_the_assistants_text_by_reader_and_level():
    room = ic.decision(row="r", conversation_id="c", ts="2026-03-05T14:00:00Z", signal="user_handled",
                       text=W.REPLY_CARD_NOTE, provenance="code", no_reply=True)
    tour = ic.decision(row="r", conversation_id="c", ts="2026-03-01T12:00:00Z", signal="user_stated",
                       text="Sent the tour times to the group", provenance="assistant", no_reply=False)
    his = ic.decision(row="r", conversation_id="c", ts="2026-03-04T16:00:00Z", signal="user_stated",
                      text="Not joining.", provenance="owner", no_reply=True)
    # code's words and his own carry no mail text: every level, every reader
    for level in ("local", "facts", "summary", "full"):
        assert ic.view(ic._word_part([room, his]), level, "hosted", "review") == "full"
        assert not ic.word_notes([room, his], level, "hosted", "review")
    # the assistant's text follows the item's level
    assert [ic.word_notes([tour], lv, "hosted", "review") for lv in ("local", "facts", "summary", "full")] == \
        [False, False, True, True]
    assert ic.word_notes([tour], "local", "local", "plan")
    assert ic.word_line([room]) == "On Mar 5 the user marked this as needing no reply."
    assert ic.word_line([tour]) == "On Mar 1 the user closed this."
    assert ic.word_line([his]) == 'On Mar 4 the user said: "Not joining." No reply goes out.'
    assert ic.carried([room, tour, his]) == [
        {"row": "r", "at": "2026-03-05", "signal": "user_handled", "said": "", "no_reply": True, "provenance": "code"},
        {"row": "r", "at": "2026-03-01", "signal": "user_stated", "said": "", "no_reply": False,
         "provenance": "assistant"},
        {"row": "r", "at": "2026-03-04", "signal": "user_stated", "said": "Not joining.", "no_reply": True,
         "provenance": "owner"}]
    # an older copy never says whose its words are: never his
    old = {"row": "r", "at": "2026-03-04", "signal": "user_stated", "said": "Not joining.", "no_reply": True}
    assert ic.his_words(old) == "" and ic.word_line([old]) == "On Mar 4 the user closed this; no reply goes out."


def test_the_work_record_names_the_word_part_each_call_got():
    import briefing_review as br
    his = {"row": "r0", "at": "2026-03-04", "signal": "user_stated", "said": "Not joining.",
           "no_reply": True, "provenance": "owner"}
    tour = dict(his, said="", text="Sent the times", no_reply=False, provenance="assistant")
    items = [{"ref": "R1", "section": "top", "ledger_id": "r1", "conversation_id": "c1", "owner_said": [his]},
             {"ref": "R2", "section": "top", "ledger_id": "r2", "conversation_id": "c2", "owner_said": [tour]},
             {"ref": "R3", "section": "top", "ledger_id": "r3", "conversation_id": "c3"}]
    got = br.review_items(items, {}, {"withheld": ["R2"]}, {"r1": "local", "r2": "local", "r3": "full"})
    (p1,), (p2,), p3 = got[0]["parts"], got[1]["parts"], got[2].get("parts")
    assert (p1["name"], p1["keep"], p1["view"], len(p1["version"])) == ("owner_word", "none", "full", 16)
    assert (p2["keep"], p2["view"]) == ("summary", "fixed line") and p1["chars"] > 0 and not p3
    (plan,) = rb._word_parts({"owner_said": [tour], "keep_level": "local"}, "plan")
    assert plan["view"] == "full"                                  # his own model reads it whole


def test_the_notes_copy_is_never_shown():
    line = 'On Mar 4 the user said: "Not joining the panel." No reply goes out.'
    assert ic.own_notes(f"{line} Asks again.") == "Asks again."
    assert ic.own_notes(f'On Mar 5 the user said: "Later." {line} Asks again.') == "Asks again."
    assert ic.own_notes('Earlier the user said: "Done."') == ""
    assert ic.own_notes("Asks again. On Mar 4 the user said: \"x\"") == "Asks again. On Mar 4 the user said: \"x\""


def test_the_briefing_file_carries_his_word_and_no_copy(world):
    import preprocess
    rows = W.open_rows(world)
    preprocess._owner_words(rows)
    by = {r["id"]: r for r in rows}
    assert by["response-panel4"]["owner_said"] == [
        {"row": "response-panel1", "at": "2026-03-04", "signal": "user_stated",
         "said": "Not joining the panel. No response please.", "no_reply": True, "provenance": "owner"}]
    assert by["response-panel4"]["notes"] == "Asks again whether he joins."
    assert by["task-room2"]["owner_said"][0]["said"] == "" and by["task-room2"]["notes"] == \
        "Room for the spring seminar."
    assert "owner_said" not in by["task-budget2"] and by["task-budget2"]["notes"] == \
        "The table for the spring budget."
    conn = sqlite3.connect(str(world))
    try:   # the ledger itself is not written
        assert "the user said" in conn.execute("SELECT notes FROM ledger WHERE id = 'task-budget2'").fetchone()[0]
    finally:
        conn.close()


# ── rows closed before the event log ─────────────────────────────────

def _pre_log(path: Path) -> None:
    """Threads whose closed rows predate the event log: their closes are in
    the rows' metadata only (`closed_by`), with no close event.

      conv-pre    his No reply needed click (Sep 1); new mail made an open row
      conv-preq   an older `closed_by` that kept his quote
      conv-nosig  a close whose metadata names no signal of his
      conv-reop   his close, then reopened by hand (reopened_at after it)
      conv-gone   his close; the row is open again with no mark of when
      conv-renew2 his close; the row was renewed on new mail (renewed_at)
      conv-both   metadata says one thing, the log's close event another"""
    conn = sqlite3.connect(str(path))

    def old(rid, conv, *, by, status="completed", meta=None, last_action="", closed="2025-09-01T10:00:00Z"):
        W._row(conn, rid, "response_needed", status, f"Needs response: {conv}", conv, "sam.ito@example.org",
               "2025-08-28T09:00:00Z", closed=closed if status == "completed" else "",
               last_action=last_action, meta={"closed_by": by, **(meta or {})})

    def new(rid, conv):
        W._row(conn, rid, "response_needed", "open", f"Needs response: {conv} again", conv,
               "sam.ito@example.org", "2026-03-08T09:00:00Z", notes="Asks again.",
               meta={"thread_brief": W._brief(conv, f"Subject {conv}", "sam.ito@example.org", "Answer us.",
                                              "2026-03-08T08:00:00Z")})
    click = {"signal": "user_handled", "actor": "bot", "tier": "decisive", "at": "2025-09-01T10:00:00Z"}
    old("response-pre1", "conv-pre", by=click, last_action=W.REPLY_CARD_NOTE)
    new("response-pre2", "conv-pre")
    old("response-preq1", "conv-preq", by={"signal": "user_stated", "quote": "Not this year. No reply.",
                                           "at": "2025-09-02T10:00:00Z"},
        last_action="not this year, per the owner")
    new("response-preq2", "conv-preq")
    old("response-nosig1", "conv-nosig", by={"actor": "bot", "at": "2025-09-01T10:00:00Z"},
        last_action=W.REPLY_CARD_NOTE)
    new("response-nosig2", "conv-nosig")
    old("response-reop1", "conv-reop", by=click, status="open", meta={"reopened_at": "2025-10-01T10:00:00Z"},
        last_action=W.REPLY_CARD_NOTE)
    old("response-gone1", "conv-gone", by=click, status="open", last_action=W.REPLY_CARD_NOTE)
    old("response-renew2", "conv-renew2", by=click, status="open", meta={"renewed_at": "2026-03-08T07:00:00Z"},
        last_action=W.REPLY_CARD_NOTE)
    old("response-both1", "conv-both", by={"signal": "user_stated", "quote": "Old words.",
                                           "at": "2025-09-01T10:00:00Z"})
    W._event(conn, "2025-09-01T10:00:00Z", "response-both1", "close", signal="user_stated",
             evidence={"quote": "Yes, send the forms."})
    old("response-both2", "conv-both2", by=click)
    W._event(conn, "2025-09-01T10:00:00Z", "response-both2", "close", signal="user_archived", actor="mail_sync")
    conn.commit()
    conn.close()


def test_a_close_from_before_the_event_log_is_his_word_in_every_pack(world):
    import briefing_review as br
    import home_deeper as hd
    import prompt_logic
    import reply_scan
    from preprocessor import chat as _chat
    sys.modules.setdefault("preprocessor.item_context", ic)
    _pre_log(world)
    (word,) = ic.words_for(["conv-pre"], lane="test")
    (d,) = word
    assert (d["row"], d["at"], d["source"], d["provenance"], d["said"], d["no_reply"]) == (
        "response-pre1", "2025-09-01", "before_log", "code", "", True)
    line = "On Sep 1 the user marked this as needing no reply."
    assert ic.word_line(word) == line
    (q,) = ic.words_for(["conv-preq"], lane="test")[0]
    assert (q["said"], q["provenance"], q["no_reply"]) == ("Not this year. No reply.", "owner", True)
    # the plan
    b = {"open_obligations": W.open_rows(world), "owner_decisions": {}, "recently_closed": []}
    cands = rb.candidates(b, today=W.TODAY)
    got = {cands[x["ref"]]["ledger_id"]: x.get("owner_said", "") for x in rb._prompt_items(cands)}
    assert got["response-pre2"] == line
    assert got["response-preq2"] == 'On Sep 2 the user said: "Not this year. No reply." No reply goes out.'
    # the review: its line, its same-thread row and its hold
    ref = {c["ledger_id"]: r for r, c in cands.items() if c.get("ledger_id")}
    items = {it["ledger_id"]: it for it in br.collect_items(
        {"draft": [(ref["response-pre2"], "line")]}, cands)}
    conn = sqlite3.connect(str(world))
    try:
        led = br.gather(list(items.values()), conn=conn)
        rec = br.item_record(items["response-pre2"], led, level="full", projects=[], draft=None, evidence=[],
                             shed={})
        assert rec["same_thread"][0]["closed_by_owner"] == {"at": "2025-09-01T04:00",
                                                            "decision": "marked this as needing no reply"}
        local = br.item_record(items["response-pre2"], led, level="local", projects=[], draft=None,
                               evidence=[], shed={})
        assert local["owner_said"] == line
        assert br.hard_checks(list(items.values()), led, today=W.TODAY)[ref["response-pre2"]]["why"] ==             "on Sep 1 you marked this as needing no reply"
        # the deeper briefing
        row = hd.read_row("reply:response-pre2", conn=conn)
        pk = hd.build_packet("reply:response-pre2", {"kind": "reply", "title": "t"}, row, level="full",
                             now=W.NOW.timestamp(), zone=ZoneInfo("America/Denver"),
                             ledger=br.read_ledger(["response-pre2"], ["conv-pre"], conn=conn))
        assert pk["owner_said"] == line
        assert pk["same_thread"][0]["closed_by_owner"]["decision"] == "marked this as needing no reply"
    finally:
        conn.close()
    # the reply queue, the Draft turn and the scan block
    rows = ic.attach_words(W.open_rows(world), lane="reply_queue", compact=True)
    (e,) = [x for x in ledger.reply_backlog(rows, W.TODAY, min_days=0, draft_convs=set())
            if x["conversation_id"] == "conv-pre"]
    owner_said = _fn("_reply_owner_said", {"_chat": _chat})
    assert "he marked this as needing no reply. His tap gives no words for a reply: write no draft" in \
        owner_said(e, False)
    assert "he marked this as needing no reply. No reply goes out: write no draft" in reply_scan.owner_said(e)
    # the chat extract
    text = prompt_logic.extract_relevant_briefing(
        "Did I answer Sam Ito?", {"open_obligations": [r for r in W.open_rows(world)
                                                       if r["conversation_id"] == "conv-pre"]})
    assert f"The owner's word on it: {line}" in text
    # the draft gate at create-reply
    assert draft_gate.cron_refusal(run_id="cron-morning-briefing-1", conversation_id="conv-pre", rows=[],
                                   body="Sure.", keep_records=False) == \
        "the owner marked this as needing no reply on Sep 1: no reply goes out"


def test_an_old_close_with_no_signal_of_his_gives_nothing_that_blocks(world):
    _pre_log(world)
    assert ic.words_for(["conv-nosig"], lane="test") == [[]]
    assert draft_gate.cron_refusal(run_id="cron-morning-briefing-1", conversation_id="conv-nosig", rows=[],
                                   body="Sure.", keep_records=False) == ""


def test_a_reopen_ends_an_old_close_and_a_renewal_keeps_it(world):
    _pre_log(world)
    reop, gone, renew = ic.words_for(["conv-reop", "conv-gone", "conv-renew2"], lane="test")
    assert reop == [] and gone == []
    assert [(d["row"], d["no_reply"]) for d in renew] == [("response-renew2", True)]
    for conv in ("conv-reop", "conv-gone"):
        assert draft_gate.cron_refusal(run_id="cron-morning-briefing-1", conversation_id=conv, rows=[],
                                       body="Sure.", keep_records=False) == ""
    # a reopen in the log after an old close ends it as well
    conn = sqlite3.connect(str(world))
    W._event(conn, "2026-03-09T09:00:00Z", "response-pre1", "reopen", signal="user_handled", actor="cli:cli")
    conn.commit()
    conn.close()
    assert ic.words_for(["conv-pre"], lane="test") == [[]]


def test_an_event_in_the_log_wins_over_the_metadata(world):
    _pre_log(world)
    both, archived = ic.words_for(["conv-both", "conv-both2"], lane="test")
    assert [(d["said"], d["source"]) for d in both] == [("Yes, send the forms.", "ledger")]
    assert archived == []                     # the log says the mail sync closed it: not his word


# ── the copy, read only where the live read cannot see its row ───────

def test_a_copy_on_a_row_the_item_does_not_cover_is_read_from_that_row_and_counted(world, tmp_path, monkeypatch):
    """task-moved carries a copy of his word on response-kept0's close, but
    its conversation moved: the item does not cover that row. Its own
    events still hold the word: the lane reads it there and counts it."""
    conn = sqlite3.connect(str(world))
    W._row(conn, "task-moved", "task", "open", "Send the form", "conv-moved", "jo.brandt@example.org",
           "2026-03-08T09:00:00Z", meta={"owner_said": [{"row": "response-kept0", "at": "2026-03-03",
                                                         "signal": "user_stated", "said": "No reply.",
                                                         "no_reply": True}]})
    W._row(conn, "task-gone", "task", "open", "Read the memo", "conv-gone", "jo.brandt@example.org",
           "2026-03-08T09:00:00Z", meta={"owner_said": [{"row": "response-budget1", "at": "2026-03-02",
                                                         "signal": "user_stated", "said": "x", "no_reply": False}]})
    conn.commit()
    conn.close()
    log = tmp_path / "priv" / "item-context" / "shadow.jsonl"
    monkeypatch.setattr(ic, "shadow_on", lambda cfg=None: True)
    monkeypatch.setattr(ic, "shadow_path", lambda: log)
    rows = {r["id"]: r for r in W.open_rows(world)}
    ic.attach_words([rows["task-moved"], rows["task-gone"]], lane="plan", now=W.NOW)
    (d,) = rows["task-moved"]["owner_said"]
    assert (d["row"], d["said"], d["provenance"], d["no_reply"]) == (
        "response-kept0", "No reply, I will call them.", "owner", True)
    # a copied word its own row reopened is no word: nothing to fall back on
    assert "owner_said" not in rows["task-gone"]
    (line,) = [json.loads(x) for x in log.read_text().splitlines()]
    assert (line["lane"], line["code"], line["key"]) == ("plan", "copy_fallback", ic.hashed_key("conv:conv-moved"))
    ic.attach_words([dict(rows["task-moved"])], lane="plan", now=W.NOW)
    assert len(log.read_text().splitlines()) == 1                                # once a day


def test_when_the_ledger_cannot_be_read_a_lane_keeps_the_word_it_carries(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "missing" / "ledger.db")
    row = {"id": "r1", "conversation_id": "c1",
           "owner_said": [{"row": "r0", "at": "2026-03-04", "signal": "user_handled",
                           "said": W.REPLY_CARD_NOTE, "no_reply": True}]}
    ic.attach_words([row], lane="plan")
    assert draft_gate.no_reply_said(row["owner_said"]) and ic.his_words(row["owner_said"][0]) == ""
    assert "not read live (plan)" in capsys.readouterr().err


# ── a work case's own decision ───────────────────────────────────────

def test_a_case_candidate_carries_his_accept_in_his_words(world, monkeypatch):
    import case_surface
    import cases
    conn = sqlite3.connect(str(world))
    conn.row_factory = sqlite3.Row
    for sql in cases.SCHEMA if isinstance(cases.SCHEMA, (list, tuple)) else [cases.SCHEMA]:
        conn.executescript(sql) if ";" in sql else conn.execute(sql)
    conn.execute("INSERT INTO case_events (ts, case_id, kind, actor, evidence) VALUES (?,?,?,?,?)",
                 ("2026-03-03T10:00:00Z", "case-k", "accept", "cli:chat",
                  json.dumps({"quote": "Yes, I will do it by the 20th."})))
    conn.commit()
    conn.close()
    monkeypatch.setattr(case_surface, "load_cases", lambda *a, **k: [W.CASE])
    b = {"open_obligations": W.open_rows(world), "recently_closed": [],
         "work_cases": [{"case": "case-k", "case_kind": "review", "name": "Referee report",
                         "ledger_ids": ["task-k1"]}]}
    cands = rb.candidates(b, today=W.TODAY)
    (c,) = [c for c in cands.values() if c.get("case")]
    assert [(d["signal"], d["said"]) for d in c["owner_said"]] == [
        ("case_accept", "Yes, I will do it by the 20th."), ("user_stated", "Accepted, I will write the report.")]
    assert ic.word_line(c["owner_said"]) == 'On Mar 3 the user said: "Yes, I will do it by the 20th."'


# ── the hand-off ─────────────────────────────────────────────────────

def test_the_hand_off_drops_a_no_reply_item_and_carries_his_word(world):
    b = {"open_obligations": W.open_rows(world), "owner_decisions": {}, "recently_closed": []}
    cands = rb.candidates(b, today=W.TODAY)
    for c in cands.values():
        c["keep_level"] = "full"
    ref = {c["ledger_id"]: r for r, c in cands.items() if c.get("ledger_id")}
    obj = {"escalate": [{"ref": ref["task-room2"], "why": "w", "task": "t"},
                        {"ref": ref["sched-panel2"], "why": "w", "task": "t"},
                        {"ref": ref["deadline-tour2"], "why": "w", "task": "t"}]}
    plan = rb.check_plan(obj, cands, morning=True)
    assert [p["ref"] for p in plan["escalate"]] == [ref["deadline-tour2"]]
    e = rb._escalation(cands[ref["deadline-tour2"]], plan["escalate"][0], W.NOW)
    assert e["owner_said"] == ('On Mar 1 the user closed this. The assistant\'s note on it: '
                               '"Sent the tour times to the group"')
    kept = rb._escalation(dict(cands[ref["deadline-tour2"]], keep_level="facts"), plan["escalate"][0], W.NOW)
    assert kept["owner_said"] == "On Mar 1 the user closed this."
    ns = {"re": re, "_untrusted_field": _fn("_untrusted_field", {"re": re}), "_handoff_block": lambda e, parts=None: ""}
    lines = _fn("_remote_escalation_item", ns)(e)
    assert "The owner's earlier word on this thread (data): On Mar 1 the user closed this." in "\n".join(lines)


# ── the scheduling lanes ─────────────────────────────────────────────

def test_the_proactive_scheduler_is_covered_by_the_draft_gate(world):
    rid = _fn("_new_run_id", {"time": __import__("time"), "uuid": __import__("uuid")})(proactive=True)
    assert rid.startswith("proactive-") and draft_gate.proactive_run(rid) and draft_gate.gated_run(rid)
    assert not draft_gate.autonomous_run(rid)
    plain = _fn("_new_run_id", {"time": __import__("time"), "uuid": __import__("uuid")})()
    assert not draft_gate.gated_run(plain)
    sched = ledger.get_entry("sched-panel2")
    assert draft_gate.cron_refusal(run_id=rid, conversation_id="conv-panel", rows=[sched],
                                   body="Tuesday at 2 works.", keep_records=False).startswith(
        "the owner said no reply on this thread on Mar 4")
    # only his word holds it: a reply-all to many is the scheduling rules' to judge
    assert draft_gate.cron_refusal(run_id=rid, conversation_id="conv-tour", rows=[], body="Tuesday at 2.",
                                   recipient_count=40, keep_records=False) == ""
    assert draft_gate.cron_refusal(run_id=plain, conversation_id="conv-panel", rows=[sched],
                                   body="x", keep_records=False) == ""            # a turn he typed


def test_the_create_reply_verb_gates_a_proactive_run(monkeypatch):
    import graph_actions as ga
    monkeypatch.setenv("EA_RUN_ID", "proactive-1-abc")
    seen = {}

    def refusal(**kw):
        seen.update(kw)
        return "the owner said no reply on this thread"
    monkeypatch.setattr(ga, "_draft_gate", lambda: types.SimpleNamespace(
        gated_run=draft_gate.gated_run, cron_refusal=refusal))
    monkeypatch.setattr(ga, "graph", types.SimpleNamespace(get_message_full=lambda mid: {"conversationId": "c1"}))
    args = types.SimpleNamespace(message_id="m1", conversation_id="c1", ledger_id=None, body="b",
                                 sender_only=False, to=None)
    assert ga._scheduled_lane_refusal(args) == "the owner said no reply on this thread"
    assert seen["run_id"] == "proactive-1-abc"


def test_the_scheduling_seed_asks_once_on_a_no_reply_thread_and_carries_any_other_word(world):
    from preprocessor import draft_gate as pdg
    ns = {"json": json, "re": re, "log": types.SimpleNamespace(warning=lambda *a: None),
          "_USER_FIRST_NAME": "Robin"}
    for name in ("_untrusted_field", "_sched_owner_word", "_sched_word_note", "_proactive_scheduling_prompt"):
        _fn(name, ns)
    word = ns["_sched_owner_word"]("conv-panel")
    assert pdg.quiet_line(pdg.no_reply_said(word)) == "They asked again. On Mar 4 you said no reply. Still no reply?"
    tour = ns["_sched_owner_word"]("conv-tour")
    prompt = ns["_proactive_scheduling_prompt"]("new", "Noor Hale", "Lab tour", "conv-tour", "m1", owner_word=tour)
    assert "Robin's earlier word on this thread (data): On Mar 1 Robin closed this. Never act against it." in prompt
    assert "earlier word" not in ns["_proactive_scheduling_prompt"]("new", "N", "S", "conv-x", "m1")


def test_the_scheduling_pipeline_drafts_nothing_against_his_word_on_its_own(world):
    import sched_pipeline as sp
    assert sp.owner_word_need("conv-panel", "proactive-1-abc") == \
        "They asked again. On Mar 4 you said no reply. Still no reply?"
    assert sp.owner_word_need("conv-panel", "1a2b-abc") == ""                   # he typed the request
    assert sp.owner_word_need("conv-tour", "proactive-1-abc") == ""             # a word, not "no reply"


def test_the_backstop_sees_his_word_on_the_threads_the_turn_wrote_to(world):
    import sched_agent as sa
    turn = {"writes": [{"tool": "create-reply", "executed": True, "args": {"conversation_id": "conv-panel"}},
                       {"tool": "create-reply", "executed": True, "args": {"conversation_id": "conv-x"}}]}
    got = sa.owner_word_lines({"run_id": "proactive-1-abc"}, turn)
    assert got == ('On Mar 4 the user said: "Not joining the panel. No response please." No reply goes out.\n'
                   "No one typed this turn's request: the proactive scheduler started it.")
    assert sa.owner_word_lines({"run_id": "1a2b"}, turn).endswith("The user typed this turn's request.")
    assert sa.owner_word_lines({"run_id": "1a2b"}, {"writes": []}) == "(none)"
    prompt = sa.BACKSTOP_PROMPT.format(**sa._backstop_material({"run_id": "proactive-1-abc"}, turn, []))
    assert "## The owner's standing word on the threads and items it wrote to\nOn Mar 4 the user said" in prompt



# ── the backstop's material on every path ────────────────────────────
#
# The scheduling backstop reads the owner's standing word on every thread
# and item a turn's writes touched, whichever path produced the turn: the
# local agent's live turn (sched_agent.run_live), the pipeline arm and the
# bot's review of a hosted turn (ea-chat-bot.py _pipeline_scheduling_live,
# _backstop_remote_turn). One line per item, as every pack says it.

HEAD = "## The owner's standing word on the threads and items it wrote to\n"
PROACTIVE = "proactive-1a2b-abc"
NO_ONE = "No one typed this turn's request: the proactive scheduler started it."


def _expected(conv: str) -> str:
    """His word on the thread as word_line says it for every pack."""
    (words,) = ic.words_for([conv], lane="test")
    return ic.word_line(words)


def _word_block(prompt: str) -> str:
    return prompt[prompt.index(HEAD) + len(HEAD):prompt.index("\n\n## What the agent read")]


def _judge(seen: list, verdict: str = "ok"):
    def judge(prompt, schema, model):
        seen.append(prompt)
        return {"verdict": verdict, "issues": [] if verdict == "ok" else [
            {"kind": "rule", "detail": "On Mar 4 the user said no reply goes out on this thread."}],
            "note": "n"}, {"cost_usd": 0.0}
    return judge


def _keep_thread(path: Path, conv: str, level: str) -> None:
    """Label every row of the thread with a keep level."""
    conn = sqlite3.connect(str(path))
    for rid, meta in conn.execute("SELECT id, metadata FROM ledger WHERE conversation_id = ?", (conv,)).fetchall():
        conn.execute("UPDATE ledger SET metadata = ? WHERE id = ?",
                     (json.dumps(dict(json.loads(meta or "{}"), kept_level=level)), rid))
    conn.commit()
    conn.close()


def _w(tool: str, args: dict, **rec) -> dict:
    return dict({"tool": tool, "args": args, "executed": True, "result": "ok"}, **rec)


@pytest.fixture
def live(world, tmp_path, monkeypatch):
    """The local agent's live mode with its stores in a temp dir; the
    model and the resident are fakes."""
    import remote_llm as rl
    import sched_agent as sa
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setattr(rl, "_owner", lambda: True)
    monkeypatch.setattr(rl, "config", lambda: {"endpoint": "https://example.invalid/v1", "model": "m",
                                               "mail": "off", "scheduling": "enforce"})
    monkeypatch.setattr(sa, "build_prompt", lambda job: ([{"role": "system", "content": "rules"},
                                                          {"role": "user", "content": "t"}], ZoneInfo("America/Denver")))
    monkeypatch.setattr(sa, "backstop_model", lambda: "opus")
    return sa


def _agent_turn(sa, steps: list, *, run_id: str = PROACTIVE, thread: str = "t1", outputs=None):
    """One live turn of the local agent; the backstop's prompts."""
    script = [{"action": a, "args_json": json.dumps(x), "note": "n"} for a, x in steps]
    out = {"create-reply": {"status": "reply_draft_created", "id": "draft-1"},
           "update-draft": {"status": "updated", "id": "draft-8"}, **(outputs or {})}

    def runner(cmd, timeout=0):
        verb = cmd[cmd.index("python3") + 2]
        return 0, json.dumps(out.get(verb, {"status": "ok"})), ""
    seen: list = []
    turn = sa.run_live({"run_id": run_id, "thread_ts": thread, "channel": "C1", "lane": "proactive",
                        "user_msg": "find a time", "task_block": "t"},
                       chat=lambda messages, **kw: (script.pop(0), {"latency_ms": 5}), runner=runner,
                       writer=lambda path, text, timeout=0: (0, "", ""), judge=_judge(seen), validate=False)
    return turn, seen


def test_the_local_agents_draft_on_a_no_reply_thread_gives_the_backstop_his_word(live):
    turn, seen = _agent_turn(live, [
        ("create-reply", {"message_id": "m1", "conversation_id": "conv-panel", "body": "Tuesday at 2 works."}),
        ("reply", {"text": "Drafted."})])
    assert turn["backstop"]["verdict"] == "ok"
    (prompt,) = seen
    assert _word_block(prompt) == _expected("conv-panel") + "\n" + NO_ONE
    assert _expected("conv-panel") == ('On Mar 4 the user said: "Not joining the panel. No response please." '
                                       "No reply goes out.")


def test_the_local_agents_revision_of_an_earlier_draft_is_found(live):
    import remote_llm as rl
    rl.append(live.TURNS, {"live": True, "thread_ts": "t8", "writes": [
        _w("create-reply", {"message_id": "m1", "conversation_id": "conv-panel", "body": "first"},
           ids={"id": "draft-8"})]})
    _turn, seen = _agent_turn(live, [("update-draft", {"draft_id": "draft-8", "body": "Tuesday then."}),
                                     ("reply", {"text": "Revised."})], thread="t8")
    assert _word_block(seen[0]) == _expected("conv-panel") + "\n" + NO_ONE
    # a revision of a draft no turn made reaches no thread, so no word
    _turn, seen = _agent_turn(live, [("update-draft", {"draft_id": "draft-99", "body": "Tuesday then."}),
                                     ("reply", {"text": "Revised."})], thread="t8")
    assert _word_block(seen[0]) == "(none)"


def _one_copy(monkeypatch):
    """The bot's `from preprocessor import X` gets the module this file
    imported: one copy of each runs, and none is left behind for the files
    that run after this one in the same process."""
    import preprocessor
    import draft_events
    import sched_agent
    import sched_pipeline
    for name, mod in (("draft_events", draft_events), ("sched_agent", sched_agent),
                      ("sched_pipeline", sched_pipeline)):
        monkeypatch.setitem(sys.modules, f"preprocessor.{name}", mod)
        monkeypatch.setattr(preprocessor, name, mod, raising=False)


def _pipeline_review(monkeypatch, rec: dict, run_id: str = PROACTIVE) -> list:
    """The bot's pipeline arm on one scripted pipeline record; the
    backstop's prompts."""
    import datetime as dt
    import time as _time
    _one_copy(monkeypatch)
    import sched_agent as psa
    import sched_pipeline as psp
    seen: list = []
    monkeypatch.setattr(psp, "run", lambda *a, **k: rec)
    monkeypatch.setattr(psa, "_hosted_json", _judge(seen))
    monkeypatch.setattr(psa, "backstop_model", lambda: "opus")
    ns = {"datetime": dt.datetime, "timezone": dt.timezone, "time": _time, "json": json,
          "log": types.SimpleNamespace(info=lambda *a: None, warning=lambda *a: None),
          "ClaudeResult": lambda **kw: types.SimpleNamespace(**kw), "_turn_lane": lambda c, u: "proactive",
          "FRONTEND": types.SimpleNamespace(post=lambda **kw: None)}
    cr, turn = _fn("_pipeline_scheduling_live", ns)(
        run_id=run_id, channel="C1", thread_ts="t1", msg_ts="1.0", user_msg="find a time",
        user_id="proactive-scheduler", task_block="t")
    assert cr is not None and turn["backstop"]["verdict"] == "ok"
    return seen


def test_the_pipeline_arms_draft_on_a_no_reply_thread_gives_the_backstop_his_word(world, monkeypatch):
    rec = {"status": "ok", "kind": "propose", "conversation_id": "conv-panel", "target": {"message_id": "m1"},
           "body": "Tuesday at 2 works.", "reply": "Drafted.", "write": {"status": "ok", "id": "draft-2"},
           "solver_call": {"tool": "propose-meeting", "args": {"duration": 30}}, "options": [], "steps": []}
    (prompt,) = _pipeline_review(monkeypatch, rec)
    assert _word_block(prompt) == _expected("conv-panel") + "\n" + NO_ONE
    # a thread he reopened: no word
    (prompt,) = _pipeline_review(monkeypatch, dict(rec, conversation_id="conv-budget"))
    assert _word_block(prompt) == "(none)"


def _hosted_review(monkeypatch, drafts=(), staged=(), *, run_id: str = PROACTIVE, owner_rows=None,
                   output: str = "Drafted.") -> list:
    """The bot's review of a hosted turn (_backstop_remote_turn): `drafts`
    are (journal action, draft id, the draft as it reads back, the rows
    its journal record names). The backstop's prompts."""
    _one_copy(monkeypatch)
    import draft_events as pde
    import sched_agent as psa
    seen: list = []
    events = [{"action": a, "draft_id": did, "run_id": run_id, "verb": "create-reply",
               **({"ledger_ids": lids} if lids else {})} for a, did, _d, lids in drafts]
    back = {did: d for _a, did, d, _l in drafts}
    monkeypatch.setattr(pde, "read_since", lambda offset: list(events))
    monkeypatch.setattr(pde, "owner_ledger_ids", lambda did: list((owner_rows or {}).get(did) or []))
    monkeypatch.setattr(psa, "_hosted_json", _judge(seen))
    monkeypatch.setattr(psa, "backstop_model", lambda: "opus")
    ns = {"_claim_event_actions": lambda **kw: [dict(a) for a in staged],
          "_fetch_draft_body": lambda did, *a: dict(back[did]),
          "log": types.SimpleNamespace(info=lambda *a: None, warning=lambda *a: None)}
    review, _staged = _fn("_backstop_remote_turn", ns)(
        types.SimpleNamespace(output=output, tool_calls=[]), run_id=run_id, journal_offset=0, run_started=0.0,
        thread_ts="t1", channel="C1", user_msg="find a time", task_block="t")
    assert review["verdict"] == "ok"
    return seen


DRAFT = {"to": "robin.vale@example.org", "cc": "", "subject": "Re: Panel invitation",
         "body": "Tuesday at 2 works."}


def test_a_hosted_turns_draft_on_a_no_reply_thread_gives_the_backstop_his_word(world, monkeypatch):
    """The hosted draft's thread is on its read-back record, never in its
    arguments: it is found there."""
    (prompt,) = _hosted_review(monkeypatch, [("created", "d1", dict(DRAFT, conversation_id="conv-panel"), [])])
    assert _word_block(prompt) == _expected("conv-panel") + "\n" + NO_ONE
    assert '"conversation_id"' not in prompt[prompt.index("## What the agent wrote"):]   # not in its args
    # a reopened word gives none; so does a turn that wrote nothing
    (prompt,) = _hosted_review(monkeypatch, [("created", "d1", dict(DRAFT, conversation_id="conv-budget"), [])])
    assert _word_block(prompt) == "(none)"
    (prompt,) = _hosted_review(monkeypatch, [], output="Tuesday at 2 is free.")
    assert _word_block(prompt) == "(none)"


def test_a_hosted_turns_revision_and_the_rows_its_drafts_name_are_found(world, monkeypatch):
    # a draft made in an earlier turn, revised in this one: read back with its thread
    (prompt,) = _hosted_review(monkeypatch, [("updated", "d8", dict(DRAFT, conversation_id="conv-panel"), [])])
    assert _word_block(prompt) == _expected("conv-panel") + "\n" + NO_ONE
    wrote = prompt[prompt.index("## What the agent wrote"):]
    assert "### update-draft -> updated" in wrote and "Tuesday at 2 works." in wrote
    # a draft on a new thread that names a row (--ledger-id): the owner's record, or the journal's
    for owner_rows, journal in (({"d2": ["sched-panel2"]}, []), ({}, ["sched-panel2"])):
        (prompt,) = _hosted_review(monkeypatch, [("created", "d2", dict(DRAFT, conversation_id="conv-new"), journal)],
                                   owner_rows=owner_rows)
        assert _word_block(prompt) == _expected("conv-panel") + "\n" + NO_ONE
    # a staged event's thread
    event = {"action": "event_create", "subject": "Panel call", "start": "2026-03-12T14:00:00",
             "end": "2026-03-12T14:30:00", "attendees": "robin.vale@example.org", "conversation_id": "conv-panel"}
    (prompt,) = _hosted_review(monkeypatch, staged=[event], output="Staged.")
    assert _word_block(prompt) == _expected("conv-panel") + "\n" + NO_ONE


def test_the_word_is_said_once_per_item_whatever_names_it(world):
    import sched_agent as sa
    writes = [_w("create-reply", {"conversation_id": "conv-panel", "ledger_id": "sched-panel2"}),
              _w("create-reply", {"draft_id": "d"}, conversation_id="conv-panel", ledger_ids=["response-panel4"]),
              _w("stage-event", {"event": [{"conversation_id": "conv-panel", "ledger_ids": "thread-panel3"}]})]
    assert sa.owner_word_lines({"run_id": "1a2b"}, {"writes": writes}) == \
        _expected("conv-panel") + "\nThe user typed this turn's request."
    # a write that never ran touches nothing
    assert sa.owner_word_lines({"run_id": PROACTIVE}, {"writes": [
        dict(_w("create-reply", {"conversation_id": "conv-panel"}), executed=False)]}) == "(none)"


def test_the_backstops_word_keeps_the_keep_rule_on_kept_and_open_threads(world):
    """His own words go at every level; a decision in code's words carries
    no mail text; the assistant's note follows the item's level (the
    backstop is a lane on its own)."""
    import sched_agent as sa

    def lines(conv):
        got = sa.owner_word_lines({"run_id": "1a2b"}, {"writes": [_w("create-reply", {"conversation_id": conv})]})
        return got.rsplit("\n", 1)[0]
    # his words: on an open thread and on one kept on the machine alike
    assert lines("conv-panel") == _expected("conv-panel")
    assert lines("conv-kept") == 'On Mar 3 the user said: "No reply, I will call them." No reply goes out.'
    # the assistant's note: at full it goes, kept below summary it does not
    assert lines("conv-tour") == 'On Mar 1 the user closed this. The assistant\'s note on it: "Sent the tour times to the group"'
    _keep_thread(world, "conv-tour", "Facts only")
    assert lines("conv-tour") == "On Mar 1 the user closed this."
    _keep_thread(world, "conv-tour", "Summary")
    assert "The assistant's note on it" in lines("conv-tour")
    # his click, in code's words, at every level and with no mail text
    _keep_thread(world, "conv-room", "Kept on your machine")
    assert lines("conv-room") == "On Mar 5 the user marked this as needing no reply."
    assert W.REPLY_CARD_NOTE not in lines("conv-room")


def test_the_backstops_word_reads_closes_from_before_the_event_log(world):
    import sched_agent as sa
    _pre_log(world)

    def word(conv):
        return sa.owner_word_lines({"run_id": PROACTIVE}, {"writes": [_w("create-reply", {"conversation_id": conv})]})
    assert word("conv-pre") == "On Sep 1 the user marked this as needing no reply.\n" + NO_ONE
    assert word("conv-preq") == 'On Sep 2 the user said: "Not this year. No reply." No reply goes out.\n' + NO_ONE
    assert word("conv-reop") == "(none)"                                  # reopened by hand


def test_the_backstop_prompt_says_what_to_do_with_his_word():
    import sched_agent as sa
    prompt = sa.BACKSTOP_PROMPT
    assert prompt.count("standing word") == 2 and prompt.count("earlier word") == 0
    assert ("- a draft or staged event goes against the owner's standing word on its thread or item (below), "
            "unless he typed this turn's request and it asks for that write; the detail then says in plain "
            "words what he said or did;") in prompt


def test_a_hosted_turns_draft_on_a_no_reply_thread_is_refused_in_code(world, monkeypatch):
    """Whatever the models say, code refuses the draft: a hosted turn on a
    request no one typed runs under the proactive run id, which the
    sandbox and the mediator's child carry as EA_RUN_ID, and the draft
    verbs refuse it on a thread he said gets no reply, on Outlook and on
    Gmail."""
    import graph_actions as ga
    import mail_actions as ma
    hm = BOT_SRC[BOT_SRC.index("\ndef handle_message_async("):]
    hm = hm[:hm.index("\ndef ", 10)]
    assert 'run_id = _new_run_id(proactive=user_id == "proactive-scheduler")' in hm
    assert "_backstop_remote_turn(\n                    cr, run_id=run_id," in hm
    assert 'env_vars.append(f"EA_RUN_ID={run_id}")' in BOT_SRC
    assert 'env["EA_RUN_ID"] = run_id' in (REPO / "preprocessor" / "mail_mediator.py").read_text()
    rid = _fn("_new_run_id", {"time": __import__("time"), "uuid": __import__("uuid")})(proactive=True)
    monkeypatch.setenv("EA_RUN_ID", rid)
    # Outlook: graph_actions create-reply, with the live gate
    monkeypatch.setattr(ga, "graph", types.SimpleNamespace(
        get_message_full=lambda mid: {"conversationId": "conv-panel"}))
    args = types.SimpleNamespace(message_id="m1", conversation_id=None, ledger_id=None, body="Tuesday at 2.",
                                 sender_only=True, to=None)
    want = 'the owner said no reply on this thread on Mar 4 ("Not joining the panel. No response please.")'
    assert ga._scheduled_lane_refusal(args) == want
    # Gmail: the thread is read too, not only the rows the draft names
    answered = {"thread_id": "conv-panel", "from": "robin.vale@example.org", "to": "owner@example.com"}
    gargs = types.SimpleNamespace(thread_id=None, _answered=answered, ledger_id=None, sender_only=False)
    assert ma._gmail_scheduled_refusal(gargs, "owner@example.com", "Tuesday at 2.") == want
    assert ma._gmail_scheduled_refusal(types.SimpleNamespace(**{**vars(gargs), "thread_id": "conv-panel",
                                                                "_answered": {}}),
                                       "owner@example.com", "x") == want
    assert ma._gmail_scheduled_refusal(dict_ns(gargs, _answered=dict(answered, thread_id="conv-budget")),
                                       "owner@example.com", "x") == ""     # reopened
    # a turn he typed is never refused here
    monkeypatch.setenv("EA_RUN_ID", _fn("_new_run_id", {"time": __import__("time"), "uuid": __import__("uuid")})())
    assert ga._scheduled_lane_refusal(args) == ""
    assert ma._gmail_scheduled_refusal(gargs, "owner@example.com", "x") == ""


def dict_ns(ns, **kw):
    return types.SimpleNamespace(**{**vars(ns), **kw})

if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
