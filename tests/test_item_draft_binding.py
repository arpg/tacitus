"""A draft made for a Home item delivers that item, so its Send closes it
(preprocessor/item_drafts.py, docs/webchat.md, One list: "A draft an item's
turn makes names the item").

Pinned here:
  1. an item's one conversation keeps the rows the item stands for, and a
     thread finds its item again (item_threads.item_of);
  2. the bot binds the item's rows to the drafts of a turn about it, from
     the turn's frame or its thread, never from what the resident wrote;
  3. a send closes a bound row only where a send may finish it, leaves the
     rest open with no proposal, and the journal never narrows a bound row;
  4. while a Send is being sent, Home does not list its row's own item
     again under the same ref (the owner's report: an item he sent from
     stayed on Home).
Every id and name here is made up."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import types
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

os.environ.setdefault("EA_DIR", tempfile.mkdtemp(prefix="ea-test-item-binding-"))
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(1, str(REPO))
sys.path.insert(0, str(REPO / "tests"))

import bot_source  # noqa: E402

BOT_SRC = bot_source.text()


@pytest.fixture
def priv(tmp_path, monkeypatch):
    import draft_events
    import item_threads
    p = tmp_path / "private"
    p.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(p))
    monkeypatch.setattr(item_threads, "path", lambda: p / item_threads.FILE)
    monkeypatch.setattr(draft_events, "JOURNAL", tmp_path / "state" / "draft-events.jsonl")
    (tmp_path / "state").mkdir(exist_ok=True)
    owner = {"is": True}
    monkeypatch.setattr(draft_events, "_is_owner", lambda: owner["is"])
    monkeypatch.setattr(draft_events, "_plain_id", lambda v: bool(v))
    return {"dir": p, "owner": owner, "de": draft_events, "threads": item_threads}


# ── 1. the item's conversation knows its rows ─────────────────────────

def test_a_thread_finds_its_item_and_rows(priv):
    t = priv["threads"]
    t.record("conv-a1", "main", "t10", rows=["response-a1"])
    t.record("row:task-b1", "r3", "t11")
    t.record("conv-c1", "main", "t12", ["m1"])           # an alert's thread: no item rows
    assert t.item_of("main", "t10") == {"key": "conv-a1", "rows": ["response-a1"]}
    assert t.item_of("r3", "t11") == {"key": "row:task-b1", "rows": ["task-b1"]}
    assert t.item_of("main", "t12") == {"key": "conv-c1", "rows": []}
    assert t.item_of("main", "t99") is None and t.item_of("", "") is None
    # the same thread again adds rows and keeps its messages; another thread starts over
    t.record("conv-a1", "main", "t10", ["m2"], rows=["task-a2"])
    assert t.item_of("main", "t10")["rows"] == ["response-a1", "task-a2"]
    assert t.find("conv-a1")["messages"] == ["m2"]
    t.record("conv-a1", "main", "t13")
    assert t.item_of("main", "t13") == {"key": "conv-a1", "rows": []}


def test_home_keeps_the_items_row_with_its_conversation(priv):
    import home_items
    home_items.keep_conversation("conv-a1", "main", "t10", rows=["response-a1", ""])
    assert priv["threads"].item_of("main", "t10")["rows"] == ["response-a1"]


# ── 2. the bot binds the item's rows to the turn's drafts ─────────────

def test_the_owner_binds_rows_and_the_resident_cannot(priv):
    de = priv["de"]
    de.bind("AAMkDRAFT1=", ["task-b1"])
    de.record("updated", "AAMkDRAFT1=", "update-draft", ledger_ids=["response-a1"])
    assert de.bound_ledger_ids("AAMkDRAFT1=") == ["task-b1"]          # a later record keeps the bound rows
    assert de.owner_ledger_ids("AAMkDRAFT1=") == ["response-a1"]
    priv["owner"]["is"] = False
    de.bind("AAMkDRAFT1=", ["task-x9"])
    assert de.bound_ledger_ids("AAMkDRAFT1=") == ["task-b1"]
    assert de.bound_ledger_ids("") == [] and de.bound_ledger_ids("AAMkOTHER=") == []


def test_a_turn_home_started_for_one_item_binds_its_row(priv):
    import item_drafts
    import item_work
    with item_work.about(task="home_note", items=[item_work.item(rows=["task-b1"], conv="conv-b")]):
        assert item_drafts.turn_rows("main", "t50") == ["task-b1"]
        assert item_drafts.bind_turn("main", "t50", ["AAMkDRAFT2="]) == ["task-b1"]
    assert priv["de"].bound_ledger_ids("AAMkDRAFT2=") == ["task-b1"]


def test_a_turn_in_an_items_conversation_binds_its_row(priv):
    import item_drafts
    priv["threads"].record("conv-a1", "r2", "t20", rows=["response-a1"])
    assert item_drafts.turn_rows("r2", "t20") == ["response-a1"]
    assert item_drafts.turn_rows("r2", "t21") == []


def test_a_turn_about_several_items_or_none_binds_nothing(priv):
    import item_drafts
    import item_work
    two = [item_work.item(rows=["task-b1"], conv="conv-b"), item_work.item(rows=["task-c1"], conv="conv-c")]
    with item_work.about(task="home_note", items=two):
        assert item_drafts.turn_rows("main", "t60") == []
    with item_work.about(task="chat", items=two[:1]):         # an ordinary chat turn is about no item
        assert item_drafts.turn_rows("main", "t60") == []
    assert item_drafts.bind_turn("main", "t60", ["AAMkDRAFT3="]) == []
    assert priv["de"].bound_ledger_ids("AAMkDRAFT3=") == []


def test_the_bot_binds_before_the_cards_record_the_rows():
    body = BOT_SRC[BOT_SRC.index("def _surface_run_drafts"):BOT_SRC.index("def _reconfirm_updated_drafts")]
    assert body.index("_item_drafts.bind_turn(") < body.index("_post_new_draft(")
    rows = BOT_SRC[BOT_SRC.index("def _owner_draft_rows"):BOT_SRC.index("def _note_draft_confirmation")]
    assert "bound_ledger_ids" in rows


# ── 3. which bound rows a send closes ─────────────────────────────────

def test_send_finishes_by_the_rows_own_rule():
    import ledger as L
    row = lambda **k: {"id": k.pop("id", "task-b1"), "status": "open", "description": "x", **k}  # noqa: E731
    assert L.send_finishes(row(id="response-a1", type="response_needed"))
    assert L.send_finishes(row(type="task"))                          # closes by hand: a send that names it
    assert L.send_finishes(row(type="deadline"))
    assert not L.send_finishes(row(type="task", closes_on="submission"))
    assert not L.send_finishes(row(type="scheduling", closes_on="event"))
    assert not L.send_finishes(row(type="waiting"))
    assert not L.send_finishes(row(type="task", source="plugin:example"))


def _bot_block(start: str, end: str, ns: dict) -> dict:
    a = BOT_SRC.index(start)
    exec(compile(BOT_SRC[a:BOT_SRC.index(end, a)], "ea-chat-bot.py[block]", "exec"), ns)
    return ns


def _send_ns(confirms: dict):
    from chat.memory_frontend import MemoryFrontend
    ns = {"json": json, "datetime": datetime, "timezone": timezone, "SCRIPT_DIR": REPO,
          "FRONTEND": MemoryFrontend(), "_load_draft_confirms": lambda: confirms,
          "log": types.SimpleNamespace(info=lambda *a, **k: None, debug=lambda *a, **k: None,
                                       warning=lambda *a, **k: None, error=lambda *a, **k: None)}
    return _bot_block("_LEDGER_OPEN_STATUSES = (", "def _execute_send", ns)


def _ledger_stub(calls, rows: dict, conv_rows=()):
    def run(cmd, **kw):
        calls.append(list(cmd))
        r = types.SimpleNamespace(stdout="", stderr="", returncode=0)
        if "get" in cmd:
            r.stdout = json.dumps(rows.get(cmd[cmd.index("--id") + 1], {"error": "not found"}))
        elif "search" in cmd and "--conversation-id" in cmd:
            r.stdout = json.dumps({"entries": list(conv_rows)})
        elif "search" in cmd:
            r.stdout = json.dumps({"entries": []})
        else:
            r.stdout = json.dumps({"ok": True, "action": "proposed" if "propose" in cmd else "closed"})
        return r
    return run


def _ids(calls, verb):
    return [c[c.index("--id") + 1] for c in calls if verb in c]


ROWS = {
    "task-b1": {"id": "task-b1", "type": "task", "status": "open", "description": "Send the slides",
                "conversation_id": "conv-x"},
    "task-f1": {"id": "task-f1", "type": "task", "status": "open", "description": "The data access form",
                "conversation_id": "conv-x", "closes_on": "submission"},
    "response-x1": {"id": "response-x1", "type": "response_needed", "status": "open",
                    "description": "Needs response", "conversation_id": "conv-x"},
}


def test_the_item_a_turn_was_about_closes_with_the_send():
    """The owner's case in general: a note on a to-do drafted a reply that
    named no row; the send closed the thread's reply row and left the item
    he acted from open. Bound in code, the item closes too."""
    from preprocessor import draft_events as de
    calls = []
    ns = _send_ns({})
    with patch.object(de, "owner_ledger_ids", return_value=[]), \
            patch.object(de, "bound_ledger_ids", return_value=["task-b1"]), \
            patch.object(de, "ledger_ids_of", return_value=[]), \
            patch("subprocess.run", side_effect=_ledger_stub(calls, ROWS, conv_rows=[ROWS["response-x1"]])):
        ns["_close_ledger_for_draft"]("C1", "T1", "conv-x", "AAMkDRAFT1=")
    assert _ids(calls, "close") == ["task-b1", "response-x1"]
    assert _ids(calls, "propose") == []


def test_the_journal_never_narrows_a_bound_row():
    from preprocessor import draft_events as de
    calls = []
    ns = _send_ns({})
    with patch.object(de, "owner_ledger_ids", return_value=["response-x1"]), \
            patch.object(de, "bound_ledger_ids", return_value=["task-b1"]), \
            patch.object(de, "ledger_ids_of", return_value=["response-x1"]), \
            patch("subprocess.run", side_effect=_ledger_stub(calls, ROWS)):
        ns["_close_ledger_for_draft"]("C1", "T1", "", "AAMkDRAFT1=")
    assert _ids(calls, "close") == ["response-x1", "task-b1"]


def test_a_bound_row_a_send_cannot_finish_stays_open_with_no_proposal():
    """Sent, and the form is still due: the row stays, the thread's reply
    row closes, and nothing asks the owner to confirm the form is done."""
    from preprocessor import draft_events as de
    calls = []
    ns = _send_ns({})
    conv_rows = [ROWS["response-x1"], ROWS["task-f1"]]
    with patch.object(de, "owner_ledger_ids", return_value=[]), \
            patch.object(de, "bound_ledger_ids", return_value=["task-f1"]), \
            patch.object(de, "ledger_ids_of", return_value=[]), \
            patch("subprocess.run", side_effect=_ledger_stub(calls, ROWS, conv_rows=conv_rows)):
        ns["_close_ledger_for_draft"]("C1", "T1", "conv-x", "AAMkDRAFT1=")
    assert _ids(calls, "close") == ["response-x1"]
    assert _ids(calls, "propose") == []


def test_a_row_the_model_named_closes_as_before_though_bound_too():
    from preprocessor import draft_events as de
    calls = []
    ns = _send_ns({})
    with patch.object(de, "owner_ledger_ids", return_value=["task-f1"]), \
            patch.object(de, "bound_ledger_ids", return_value=["task-f1"]), \
            patch.object(de, "ledger_ids_of", return_value=[]), \
            patch("subprocess.run", side_effect=_ledger_stub(calls, ROWS)):
        ns["_close_ledger_for_draft"]("C1", "T1", "", "AAMkDRAFT1=")
    assert _ids(calls, "close") == ["task-f1"]


def test_a_row_bound_after_the_card_went_up_does_not_close_on_it():
    from preprocessor import draft_events as de
    calls = []
    ns = _send_ns({"AAMkDRAFT1=": {"rows": []}})
    with patch.object(de, "owner_ledger_ids", return_value=[]), \
            patch.object(de, "bound_ledger_ids", return_value=["task-b1"]), \
            patch.object(de, "ledger_ids_of", return_value=[]), \
            patch("subprocess.run", side_effect=_ledger_stub(calls, ROWS)):
        ns["_close_ledger_for_draft"]("C1", "T1", "", "AAMkDRAFT1=")
    assert _ids(calls, "close") == []


# ── 4. a Send at work holds its row's place on Home ───────────────────

def test_while_a_send_goes_out_its_rows_item_is_not_listed_again():
    import home_fixtures as F
    import home_screen as H
    src = F.sources()
    src.one_list = True
    send = F.request("w51", "send", "Send email", "Re: Data access form", "To Alex Kim")
    send["card"]["actions"][0]["value"] = '{"conversation_id": "conv-r2"}'
    src.requests = {"waiting": [send], "done": []}
    refs = {x["id"]: x["kind"] for x in H.left(src)}
    assert refs.get("reply:response-r2") == "request"               # the Send card stands in for the reply
    src.requests = {"waiting": [dict(send, kind="status", waiting=False, working=True)], "done": []}
    refs = {x["id"]: x["kind"] for x in H.left(src)}
    assert "reply:response-r2" not in refs                           # not the reply again, mid-send
    assert "reply:response-r1" in refs
    src.requests = {"waiting": [], "done": []}
    src.replies = [r for r in src.replies if r["id"] != "response-r2"]   # sent: the row closed
    assert "reply:response-r2" not in {x["id"] for x in H.left(src)}
