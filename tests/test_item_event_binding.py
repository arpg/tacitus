"""An invite made for a Home item settles the item's rows on Create
(preprocessor/item_drafts.py event_rows, closure.LINKED_EVENT; issue 605).

Pinned here:
  1. the closure policy: a created invite closes a row whose declared
     deliverable is its event, and proposes any other row (a wait too);
  2. the rows an invite is for: the item of the conversation's turn (the
     bot's word), and the staged `ledger_ids` (the resident's word), never
     a hold's;
  3. they ride in the Create card's owner-side payload, never in a
     button's value, and reach the press;
  4. the press settles them once the event is created: a bound row goes
     to the policy, a row only the staged file names is only proposed, a
     closed row is left alone, and an invite for no row changes no row.
Every id, name and address here is made up."""
from __future__ import annotations

import json
import sys
import tempfile
import types
from pathlib import Path
from unittest.mock import patch

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(1, str(REPO))
sys.path.insert(0, str(REPO / "tests"))

import bot_source  # noqa: E402
import closure  # noqa: E402
import test_closure_policy as CP  # noqa: E402  (its temporary ledger)
import test_staged_button_payloads as SP  # noqa: E402  (the Create card's poster and press)

BOT_SRC = bot_source.text()


# ── 1. the closure policy ─────────────────────────────────────────────

def test_an_invite_closes_only_a_row_whose_deliverable_is_its_event():
    meeting = {"id": "sched-k1", "type": "scheduling", "closes_on": "event"}
    assert closure.tier("linked_event", meeting) == closure.DECISIVE
    # declared, whatever the kind of work the thread reads as
    task = {"id": "task-k2", "type": "task", "closes_on": "event",
            "thread_brief": {"response_mode": "other"}}
    assert closure.tier("linked_event", task) == closure.DECISIVE
    for other in ({"id": "sched-k3", "type": "scheduling"},
                  {"id": "response-k4", "type": "response_needed"},
                  {"id": "task-k5", "type": "task"},
                  {"id": "task-k6", "type": "task", "closes_on": "manual"},
                  {"id": "task-k7", "type": "task", "closes_on": "reply"},
                  {"id": "wait-k8", "type": "waiting", "closes_on": "event"}):
        assert closure.tier("linked_event", other) == closure.PROPOSAL, other["id"]
    # a sent draft that names a row closes it as before
    assert closure.tier("linked_send", {"id": "task-k5", "type": "task"}) == closure.DECISIVE


def test_settle_closes_the_meeting_row_and_proposes_the_scheduling_one(tmp_path):
    conn = CP._db(tmp_path)
    CP._add(conn, "sched-m1", type_="scheduling", meta={"closes_on": "event"})
    CP._add(conn, "sched-m2", type_="scheduling")
    one = closure.settle(conn, "sched-m1", signal="linked_event", actor="t",
                         note="you created an invite for it", sweep=False)
    two = closure.settle(conn, "sched-m2", signal="linked_event", actor="t",
                         note="you created an invite for it", sweep=False)
    conn.commit()
    assert one["action"] == "closed" and CP._row(conn, "sched-m1")["status"] == "completed"
    assert two["action"] == "proposed"
    row = CP._row(conn, "sched-m2")
    assert row["status"] == "open"
    assert row["close_proposal"]["signal"] == "linked_event"
    assert row["close_proposal"]["why"] == "you created an invite for it"


# ── 2. the rows an invite is for ──────────────────────────────────────

@pytest.fixture
def threads(tmp_path, monkeypatch):
    import item_threads
    p = tmp_path / "private"
    p.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(p))
    monkeypatch.setattr(item_threads, "path", lambda: p / item_threads.FILE)
    return item_threads


def test_an_items_conversation_binds_its_rows_and_the_staged_file_names_more(threads):
    import item_drafts
    threads.record("conv-q1", "main", "t40", rows=["sched-q1"])
    assert item_drafts.event_rows("main", "t40") == {"bound": ["sched-q1"], "named": []}
    got = item_drafts.event_rows("main", "t40", ["sched-q1", "task-q2", "not an id!", "task-q2"])
    assert got == {"bound": ["sched-q1"], "named": ["task-q2"]}
    # a conversation about no item: only what the staged file names
    assert item_drafts.event_rows("main", "t41", "task-q2") == {"bound": [], "named": ["task-q2"]}
    assert item_drafts.event_rows("main", "t41") == {}
    # a staged value of another shape names nothing and keeps the item's rows
    assert item_drafts.event_rows("main", "t40", {"task-q2": 1}) == {"bound": ["sched-q1"], "named": []}
    assert item_drafts.event_rows("main", "t40", 7) == {"bound": ["sched-q1"], "named": []}


def test_a_turn_about_two_items_binds_none(threads):
    import item_drafts
    import item_work
    two = [item_work.item(rows=["task-q3"], conv="conv-q3"), item_work.item(rows=["task-q4"], conv="conv-q4")]
    with item_work.about(task="home_note", items=two):
        assert item_drafts.event_rows("main", "t42") == {}


# ── 3. the rows ride in the owner-side payload ────────────────────────

def _post(ns, **kw):
    args = dict(subject="Planning call", start="S", end="E", attendees="ana.ortiz@example.org")
    args.update(kw)
    ns["_post_event_confirmation"]("main", "t40", **args)


def test_the_rows_are_kept_owner_side_never_in_a_button_value(threads):
    threads.record("conv-q1", "main", "t40", rows=["sched-q1"])
    with tempfile.TemporaryDirectory() as td:
        ns, posted, _ = SP._ns(Path(td))
        _post(ns, ledger_ids=["task-q2"])
        values = SP._buttons(posted)
        for v in values.values():
            assert "sched-q1" not in v and "task-q2" not in v and "item_rows" not in v
        stored = ns["_staged_button_payload"](json.loads(values["approve_event"]), consume=False)
        assert stored["item_rows"] == {"bound": ["sched-q1"], "named": ["task-q2"]}


def test_a_hold_and_an_invite_for_no_row_carry_none(threads):
    threads.record("conv-q1", "main", "t40", rows=["sched-q1"])
    with tempfile.TemporaryDirectory() as td:
        ns, posted, _ = SP._ns(Path(td))
        _post(ns, attendees="", hold=True, ledger_ids=["task-q2"])
        stored = ns["_staged_button_payload"](
            json.loads(SP._buttons(posted)["approve_event"]), consume=False)
        assert "item_rows" not in stored
        ns["_post_event_confirmation"]("main", "t99", subject="Planning call", start="S",
                                       end="E", attendees="ana.ortiz@example.org")
        stored = ns["_staged_button_payload"](
            json.loads(SP._buttons(posted)["approve_event"]), consume=False)
        assert "item_rows" not in stored


def test_an_unwritable_store_drops_the_rows_not_the_card():
    with tempfile.TemporaryDirectory() as td:
        ns, _, _ = SP._ns(Path(td))
        ns["_stash_button_payload"] = lambda payload: ""
        value = json.loads(ns["_staged_button_value"](
            {"thread_ts": "t40"}, {"subject": "Planning call",
                                   "item_rows": {"bound": ["sched-q1"], "named": []}}))
        assert value["event"] == {"subject": "Planning call"}


def test_the_press_hands_the_rows_to_the_create(threads):
    threads.record("conv-q1", "main", "t40", rows=["sched-q1"])
    with tempfile.TemporaryDirectory() as td:
        ns, posted, _, created = SP._handler_ns(Path(td))
        _post(ns)
        ns["handle_approve_event"](SP._click(SP._buttons(posted)["approve_event"]))
        assert created[0][0][3]["item_rows"] == {"bound": ["sched-q1"], "named": []}


def test_the_staged_file_passes_its_ledger_ids_for_one_event_or_many():
    body = bot_source.defs("_post_staged_action", "_post_staged_action")
    assert body.count('ledger_ids=ev.get("ledger_ids") or ()') == 1
    assert body.count('ledger_ids=act.get("ledger_ids") or ()') == 1


# ── 4. the press settles them once the event exists ───────────────────

def _create_ns(settled: list):
    from chat.memory_frontend import MemoryFrontend
    import chat as _chat
    ns = {"json": json, "SCRIPT_DIR": REPO, "_chat": _chat,
          "REPEAT_KEYS": ("repeat", "repeat_days", "repeat_interval", "repeat_until", "repeat_count"),
          "log": types.SimpleNamespace(exception=lambda *a, **k: None, info=lambda *a, **k: None),
          "FRONTEND": MemoryFrontend(), "notes": []}
    ns.update(_remote_llm_note=lambda *a: ns["notes"].append(a), _release_holds_under=lambda *a: None,
              _replace_buttons_with_status=lambda ch, ts, text: ns.setdefault("status", []).append(text),
              _event_failed_line=lambda done, e, *a: f"Not {done}: {e}")
    for name in ("_csv", "_quietly", "_post_result", "_card_short", "_with_closed", "_card_says",
                 "_event_says", "_event_failed", "_execute_event_create"):
        exec(compile(bot_source.defs(name, name), "ea-chat-bot.py[block]", "exec"), ns)

    def settle(channel, thread_ts, rows, *, announced=None):
        settled.append(rows)
        announced.append("Set up the planning call")
    ns["_close_ledger_for_event"] = settle
    return ns


def _fake_create(cmd, **kw):
    out = {"token": "TOK"} if "request-confirm" in cmd else {"status": "created"}
    return types.SimpleNamespace(stdout=json.dumps(out), stderr="", returncode=0)


def test_a_created_invite_settles_its_rows_and_its_card_names_the_closed():
    settled: list = []
    ns = _create_ns(settled)
    rows = {"bound": ["sched-q1"], "named": []}
    with patch("subprocess.run", _fake_create):
        assert ns["_execute_event_create"]("main", "t40", "m1", {
            "subject": "Planning call", "start": "S", "end": "E", "attendees": "ana.ortiz@example.org",
            "item_rows": rows}, dm_channel="dm")
    assert settled == [rows]
    assert "Off your list: Set up the planning call" in ns["status"][-1]
    # the rows never reach a model lane's note of the outcome
    assert all("item_rows" not in a[3] for a in ns["notes"])


def test_an_invite_for_no_row_settles_nothing():
    settled: list = []
    ns = _create_ns(settled)
    with patch("subprocess.run", _fake_create):
        assert ns["_execute_event_create"]("main", "t40", "m1", {
            "subject": "Planning call", "start": "S", "end": "E", "attendees": "ana.ortiz@example.org"},
            dm_channel="dm")
    assert settled == [] and "Off your list" not in ns["status"][-1]


def test_a_failed_create_settles_nothing():
    settled: list = []
    ns = _create_ns(settled)

    def fail(cmd, **kw):
        out = {"token": "TOK"} if "request-confirm" in cmd else {"status": "error", "error": "busy"}
        return types.SimpleNamespace(stdout=json.dumps(out), stderr="", returncode=0)
    with patch("subprocess.run", fail):
        assert not ns["_execute_event_create"]("main", "t40", "m1", {
            "subject": "Planning call", "item_rows": {"bound": ["sched-q1"], "named": []}},
            dm_channel="dm")
    assert settled == []


ROWS = {
    "sched-q1": {"id": "sched-q1", "type": "scheduling", "status": "open",
                 "description": "Set up the planning call", "closes_on": "event"},
    "task-q2": {"id": "task-q2", "type": "task", "status": "open", "description": "Plan the review"},
    "task-q9": {"id": "task-q9", "type": "task", "status": "completed", "description": "Done before"},
}


def _settle_ns():
    from chat.memory_frontend import MemoryFrontend
    from datetime import datetime, timezone
    ns = {"json": json, "datetime": datetime, "timezone": timezone, "SCRIPT_DIR": REPO,
          "FRONTEND": MemoryFrontend(),
          "log": types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None,
                                       debug=lambda *a, **k: None)}
    for first, last in (("_LEDGER_OPEN_STATUSES", "_close_ledger_row"),
                        ("_propose_ledger_row", "_propose_ledger_row"),
                        ("_close_ledger_for_event", "_close_ledger_for_event")):
        exec(compile(bot_source.defs(first, last), "ea-chat-bot.py[block]", "exec"), ns)
    return ns


def _ledger(calls):
    def run(cmd, **kw):
        calls.append(list(cmd))
        r = types.SimpleNamespace(stdout="", stderr="", returncode=0)
        if "get" in cmd:
            r.stdout = json.dumps(ROWS.get(cmd[cmd.index("--id") + 1], {"error": "not found"}))
        else:
            r.stdout = json.dumps({"ok": True, "action": "proposed" if "propose" in cmd else "closed"})
        return r
    return run


def _verb(calls, verb):
    return [(c[c.index("--id") + 1], c[c.index("--signal") + 1]) for c in calls if verb in c]


def test_a_bound_row_goes_to_the_policy_and_a_named_one_is_only_proposed():
    calls: list = []
    ns = _settle_ns()
    announced: list = []
    with patch("subprocess.run", _ledger(calls)):
        ns["_close_ledger_for_event"]("main", "t40", {"bound": ["sched-q1"], "named": ["task-q2", "sched-q1"]},
                                      announced=announced)
    assert _verb(calls, "close") == [("sched-q1", "linked_event")]
    close = next(c for c in calls if "close" in c)
    assert "--no-sweep" in close
    assert _verb(calls, "propose") == [("task-q2", "linked_event")]
    assert announced == ["Set up the planning call"]


def test_a_named_row_the_card_did_not_show_is_only_proposed():
    calls: list = []
    ns = _settle_ns()
    with patch("subprocess.run", _ledger(calls)):
        ns["_close_ledger_for_event"]("main", "t40", {"bound": [], "named": ["sched-q1"]}, announced=[])
    assert _verb(calls, "close") == [] and _verb(calls, "propose") == [("sched-q1", "linked_event")]


def test_a_named_row_the_card_showed_closes_on_the_press_and_the_rest_are_proposed():
    calls: list = []
    ns = _settle_ns()
    announced: list = []
    rows = {"bound": [], "named": ["sched-q1", "task-q2"], "closes": ["sched-q1"]}
    with patch("subprocess.run", _ledger(calls)):
        ns["_close_ledger_for_event"]("main", "t40", rows, announced=announced)
    assert _verb(calls, "close") == [("sched-q1", "linked_event")]
    assert _verb(calls, "propose") == [("task-q2", "linked_event")]
    assert announced == ["Set up the planning call"]


def test_the_press_never_closes_a_row_the_card_did_not_name_as_named():
    """`closes` only counts for a row of `named`: a row added to it alone rides on nothing."""
    calls: list = []
    ns = _settle_ns()
    with patch("subprocess.run", _ledger(calls)):
        ns["_close_ledger_for_event"]("main", "t40", {"bound": [], "named": ["task-q2"],
                                                      "closes": ["sched-q1"]}, announced=[])
    assert _verb(calls, "close") == [] and _verb(calls, "propose") == [("task-q2", "linked_event")]


def test_a_closed_or_missing_row_is_left_alone():
    calls: list = []
    ns = _settle_ns()
    with patch("subprocess.run", _ledger(calls)):
        ns["_close_ledger_for_event"]("main", "t40", {"bound": ["task-q9", "gone-q0"], "named": []},
                                      announced=[])
    assert _verb(calls, "close") == [] and _verb(calls, "propose") == []


# ── 5. the card names the rows it will close ──────────────────────────

def _closing_card(monkeypatch, named, rows=ROWS):
    from preprocessor import item_drafts
    monkeypatch.setattr(item_drafts, "_read_row", lambda lid: dict(rows.get(lid, {})))
    with tempfile.TemporaryDirectory() as td:
        ns, posted, _ = SP._ns(Path(td))
        _post(ns, ledger_ids=named)
        card = posted.cards[-1]["card"]
        values = SP._buttons(posted)
        stored = ns["_staged_button_payload"](json.loads(values["approve_event"]), consume=False)
        return card, values, stored


def test_a_named_row_with_the_event_as_its_deliverable_is_on_the_card_and_in_the_payload(threads, monkeypatch):
    card, values, stored = _closing_card(monkeypatch, ["sched-q1", "task-q2", "task-q9", "gone-q0"])
    import chat as _chat
    lines = [ln for ln in card.lines if ln.startswith("*Closes:*")]
    assert [_chat.card_text.strip_inert(ln) for ln in lines] == ["*Closes:* Set up the planning call"]
    assert stored["item_rows"]["closes"] == ["sched-q1"]
    assert stored["item_rows"]["named"] == ["sched-q1", "task-q2", "task-q9", "gone-q0"]
    for v in values.values():
        assert "sched-q1" not in v and "task-q2" not in v and "closes" not in v


def test_a_row_text_on_the_card_is_inert_and_cut(threads, monkeypatch):
    rows = {"sched-q1": {**ROWS["sched-q1"], "description": "<!channel> " + "x" * 400}}
    card, _v, _s = _closing_card(monkeypatch, ["sched-q1"], rows)
    [line] = [ln for ln in card.lines if ln.startswith("*Closes:*")]
    import chat as _chat
    assert line != _chat.card_text.strip_inert(line), "the row text is wrapped as inert"
    assert "cut" in line and len(line) < 220


def test_no_named_row_to_close_adds_no_line_and_no_closes(threads, monkeypatch):
    card, _v, stored = _closing_card(monkeypatch, ["task-q2"])
    assert not any(ln.startswith("*Closes:*") for ln in card.lines)
    assert "closes" not in stored["item_rows"] and stored["item_rows"]["named"] == ["task-q2"]


def test_a_store_that_cannot_hold_the_rows_names_none_on_the_card(threads, monkeypatch):
    from preprocessor import item_drafts
    monkeypatch.setattr(item_drafts, "_read_row", lambda lid: dict(ROWS.get(lid, {})))
    with tempfile.TemporaryDirectory() as td:
        ns, posted, _ = SP._ns(Path(td))
        ns["_stash_button_payload"] = lambda payload: ""
        _post(ns, ledger_ids=["sched-q1"])
        assert not any(ln.startswith("*Closes:*") for ln in posted.cards[-1]["card"].lines)


def test_the_policy_decides_which_named_rows_the_card_shows(monkeypatch):
    from preprocessor import item_drafts
    rows = {"w-1": {"id": "w-1", "type": "waiting", "status": "open", "closes_on": "event",
                    "description": "Waiting on them"},
            "sched-q1": ROWS["sched-q1"]}
    monkeypatch.setattr(item_drafts, "_read_row", lambda lid: dict(rows.get(lid, {})))
    assert [r["id"] for r in item_drafts.closing_rows(["w-1", "sched-q1"])] == ["sched-q1"]
    many = {f"task-m{i}": {"id": f"task-m{i}", "type": "task", "status": "open",
                           "closes_on": "event", "description": "d"} for i in range(6)}
    monkeypatch.setattr(item_drafts, "_read_row", lambda lid: dict(many[lid]))
    assert len(item_drafts.closing_rows(list(many))) == item_drafts.CLOSING_SHOWN
    monkeypatch.setattr(item_drafts, "_read_row", lambda lid: 1 / 0)
    assert item_drafts.closing_rows(["sched-q1"]) == []


def test_the_create_press_reads_its_rows_where_the_card_kept_them():
    create = bot_source.defs("_execute_event_create", "_execute_event_create")
    assert create.index('rows = event_data.get("item_rows")') < create.index("request-confirm")
    assert create.index("_close_ledger_for_event(") > create.index('"event_created", "created"')
    post = bot_source.defs("_post_event_confirmation", "_post_event_confirmation")
    assert "_item_drafts.event_rows(channel, thread_ts, ledger_ids)" in post
    assert post.index("if not hold:") < post.index("_item_drafts.event_rows(")
