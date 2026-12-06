"""Home's lists leave out what carries no work (made-up data): a thread
imported from the old chat (rule 1b and its cleanup), a conversation
whose last word is not the assistant's question or card, or that is past
the wait, an id in a thread's text that is no ledger row, and a request
card the owner pressed counts as his act."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))

from chat import thread_state as ts  # noqa: E402

NOW = 1_800_000_000.0
DAY = 86400.0
ZK = "stream:7:topic:Budget%20plan"


def m(seq, author="bot", text="", *, kind="message", card=None, at=None, history=False, key="t1"):
    at = NOW - 3600 + seq if at is None else at
    return {"seq": seq, "channel": "c1", "id": f"w{seq}", "thread_key": key, "author": author,
            "kind": kind, "text": text, "card": card, "file": None, "reactions": [],
            "posted_at": at, "updated_at": at, "reply_count": 0, "history": history}


def card():
    return {"kind": "send", "title": "Confirm send", "actions": [{"id": "approve_send", "label": "Send",
                                                                  "value": {"token": "t"}}], "select": None}


# ── rule 1b: a thread imported from the old chat ──────────────────────

def test_imported_key():
    assert ts.imported_key(ZK)
    assert not ts.imported_key("t812")
    assert not ts.imported_key("w812")


def test_imported_thread_needs_nothing():
    msgs = [m(1, "owner", "Can you check the plan?", at=NOW - 40 * DAY, history=True, key=ZK),
            m(2, text="Which version do you want?", at=NOW - 40 * DAY, history=True, key=ZK)]
    got = ts.decide(msgs, now=NOW, thread_key=ZK)
    assert got == ("none", "rule", ts.IMPORTED_REASON)
    # the key comes from the messages when the caller gives none
    assert ts.decide(msgs, now=NOW) == ("none", "rule", ts.IMPORTED_REASON)


def test_imported_thread_with_old_live_messages_still_quiet():
    msgs = [m(1, "owner", "Plan?", at=NOW - 30 * DAY, history=True, key=ZK),
            m(2, "owner", "Any news?", at=NOW - 20 * DAY, key=ZK),
            m(3, text="Shall I send it?", at=NOW - 20 * DAY, key=ZK)]
    assert ts.decide(msgs, now=NOW)[0] == "none"


def test_imported_thread_comes_back_when_the_owner_writes():
    msgs = [m(1, "owner", "Plan?", at=NOW - 30 * DAY, history=True, key=ZK),
            m(2, "owner", "Back to this: send the plan.", at=NOW - 60, key=ZK)]
    got = ts.decide(msgs, now=NOW)
    assert got is not None and got[0] == "working"


def test_owner_override_outranks_rule_1b():
    msgs = [m(1, "owner", "Plan?", at=NOW - 30 * DAY, history=True, key=ZK)]
    prev = {"state": "needs_you", "by": "owner", "reason": "You tapped Not done.", "judged_seq": 1}
    assert ts.decide(msgs, now=NOW, prev=prev)[:2] == ("needs_you", "owner")


def test_live_thread_unaffected():
    msgs = [m(1, "owner", "Plan?", at=NOW - 30 * DAY), m(2, text="Which one?", at=NOW - 30 * DAY)]
    assert ts.decide(msgs, now=NOW) is None  # the model's, as before


# ── what waits on the owner: the assistant's question or card ─────────

def test_asks_owner_question():
    got = ts.asks_owner([m(1, "owner", "Find a time."), m(2, text="Tuesday or Wednesday?", at=NOW - 3600)], NOW)
    assert got == {"at": NOW - 3600, "age": 3600.0}


def test_asks_owner_card():
    assert ts.asks_owner([m(1, kind="card", card=card(), at=NOW - 60)], NOW)


def test_asks_owner_not_a_statement_or_his_own():
    assert ts.asks_owner([m(1, text="Done. The draft is in Outlook.")], NOW) is None
    assert ts.asks_owner([m(1, text="Which one?"), m(2, "owner", "The first.")], NOW) is None
    assert ts.asks_owner([], NOW) is None


def test_asks_owner_failed_turn():
    assert ts.asks_owner([m(1, "owner", "Send it."), m(2, text=":x: The send failed.")], NOW)


# ── the one-time cleanup of imported threads' states ──────────────────

def test_cleanup_is_a_dry_run_by_default(tmp_path, capsys):
    import time as _time
    import imported_threads as it
    from chat.web_frontend import WebStore
    path = tmp_path / "webchat.sqlite"
    s = WebStore(path)
    s.upsert_channel("main", "ea", "main")
    old = _time.time() - 40 * DAY
    for key, by in ((ZK, "model"), ("stream:7:topic:Owner%20set", "owner"), ("stream:7:topic:Done", "rule")):
        s.add_message("main", mid=None, thread_key=key, author="owner", kind="message", text="Plan?",
                      posted_at=old, history=True)
        seq = s.newest_seq("main", key)
        s.set_thread_state("main", key, "needs_you" if key != "stream:7:topic:Done" else "done", by,
                           "Earlier.", judged_seq=seq)
    live = s.add_message("main", mid=None, thread_key=None, author="owner", kind="message", text="Plan?",
                         posted_at=old)["thread_key"]
    s.set_thread_state("main", live, "needs_you", "model", "Earlier.", judged_seq=s.newest_seq("main", live))
    s.close()
    assert it.main(["--store", str(path)]) == 0
    out = capsys.readouterr().out
    assert "States to end: 1 (1 needs_you)" in out and "1 set by the owner" in out and "dry run" in out
    s = WebStore(path)
    assert s.thread_state("main", ZK)["state"] == "needs_you"
    s.close()
    assert it.main(["--store", str(path), "--apply"]) == 0
    s = WebStore(path)
    assert (s.thread_state("main", ZK)["state"], s.thread_state("main", ZK)["by"]) == ("none", "rule")
    assert s.thread_state("main", "stream:7:topic:Owner%20set")["state"] == "needs_you"
    assert s.thread_state("main", live)["state"] == "needs_you"  # not imported: left alone
    s.close()
