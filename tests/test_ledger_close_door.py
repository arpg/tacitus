"""A close reaches the ledger's one door (preprocessor/ledger.py,
`write_close` beside `patch`), and `ledger.status_changed` is called
exactly once for every status change in the system.

closure.settle keeps the decision; the row change of a close, a sibling
sweep and a duplicate fold is the ledger's. Every reader of closes (the
hill climb, closure_labels, owner_decisions, item_context.owner_word, the
work record's outcomes join, closure.report) reads the close events and the
row's `closed_by`. Pinned here, on a scratch ledger with a pinned clock and
made-up data, before the write moved and unchanged after it:
  1. each close path leaves the rows and the events it left before, every
     column and every event field (ts, kind, tier, signal, actor, evidence,
     note), one event per close and none beside it;
  2. the proposal stamps the bot sets (proposals --mark-carded, promoted
     --noted) leave the row and the one update event they left;
  3. every path that changes a status calls the hook once per change, and
     the paths that change none call it never.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

# preprocess.py makes its state dir at import: a sandbox first.
os.environ["EA_DIR"] = tempfile.mkdtemp(prefix="ea-test-close-door-")

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))

import cases  # noqa: E402
import closure  # noqa: E402
import ledger  # noqa: E402
import preprocess  # noqa: E402

NOW = "2026-11-20T17:00:00Z"
SINCE = "2026-11-17T09:00:00Z"
NEWER = "2026-11-19T08:00:00Z"
LATER = "2026-11-21T00:00:00Z"
CLOSED = "2026-11-18T15:00:00Z"
HOLD_REC = {"at": SINCE, "day": "2026-11-17", "inbound": "", "by": "owner"}


class _Clock(datetime):
    """datetime with now() pinned to NOW (a module's datetime.now())."""

    @classmethod
    def now(cls, tz=None):
        base = datetime(2026, 11, 20, 17, 0, tzinfo=timezone.utc)
        return base.astimezone(tz) if tz else base.astimezone().replace(tzinfo=None)


def _schema(path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.executescript(ledger.SCHEMA)
    for m in ledger.MIGRATIONS:
        try:
            conn.execute(m)
        except sqlite3.OperationalError:
            pass
    closure.ensure_schema(conn)
    return conn


@pytest.fixture
def led(tmp_path, monkeypatch):
    """A scratch ledger the owner's process opens; the clock pinned; no
    mail is read or archived; no policy file moves."""
    import closure_policy
    import resident_io as rio
    state = tmp_path / "state"
    state.mkdir()
    path = state / "obligations-ledger.db"
    _schema(path).close()
    monkeypatch.setattr(ledger, "DB_PATH", path)
    monkeypatch.setattr(ledger, "_install_tree", lambda: tmp_path / "no-tree")
    monkeypatch.setattr(rio, "_owner_check", lambda: False)
    monkeypatch.setattr(ledger, "_is_owner", lambda: True)
    monkeypatch.setattr(ledger, "_row_written", lambda rid, created: None)
    for mod in (ledger, closure, cases):
        monkeypatch.setattr(mod, "_now", lambda: NOW)
    monkeypatch.setattr(ledger, "datetime", _Clock)
    monkeypatch.setattr(preprocess, "datetime", _Clock)
    monkeypatch.setattr(ledger, "local_today", lambda: date(2026, 11, 20))
    monkeypatch.setattr(ledger, "_archive_email", lambda mid: {"archived": True, "new_id": mid})
    monkeypatch.setattr(ledger, "_archive_conversation", lambda conv: {"archived": True})
    monkeypatch.setattr(ledger, "_derive_conversation_id", lambda mid: f"conv-of-{mid}")
    monkeypatch.setattr(closure_policy, "demote_now", lambda signal, how, entry_id="": None)
    monkeypatch.setattr(closure_policy, "state", lambda signal: "")
    for var in ("EA_RUN_ID", "EA_PLUGIN_NAME", "EA_ROOM_PROJECT"):
        monkeypatch.delenv(var, raising=False)
    return {"path": path}


def put(rid: str, conn=None, **cols) -> None:
    row = {"type": "task", "status": "open", "description": f"desc {rid}", "date_identified": SINCE,
           "last_action": "first seen", "notes": "", "metadata": {}, "created_at": SINCE,
           "updated_at": SINCE, **cols}
    row["metadata"] = json.dumps(row["metadata"])
    c = conn or sqlite3.connect(str(ledger.DB_PATH))
    c.execute(f"INSERT INTO ledger (id, {', '.join(row)}) VALUES (?{', ?' * len(row)})",
              (rid, *row.values()))
    if conn is None:
        c.commit()
        c.close()


def rows(conn=None) -> dict:
    """Every row, every column, the metadata parsed."""
    c = conn or sqlite3.connect(str(ledger.DB_PATH))
    c.row_factory = sqlite3.Row
    try:
        out = {}
        for r in c.execute("SELECT * FROM ledger ORDER BY id"):
            d = dict(r)
            d["metadata"] = json.loads(d["metadata"] or "{}")
            out[d["id"]] = d
        return out
    finally:
        if conn is None:
            c.close()


def events(conn=None) -> list[tuple]:
    """Every event in order: (entry_id, kind, tier, signal, actor, evidence, note, ts)."""
    c = conn or sqlite3.connect(str(ledger.DB_PATH))
    try:
        return [(e[0], e[1], e[2], e[3], e[4], json.loads(e[5]) if e[5] else e[5], e[6], e[7])
                for e in c.execute("SELECT entry_id, kind, tier, signal, actor, evidence, note, ts "
                                   "FROM ledger_events ORDER BY seq")]
    except sqlite3.OperationalError:
        return []
    finally:
        if conn is None:
            c.close()


def changed(before: dict, after: dict) -> dict:
    """{id: {column: (old, new)}} for every column a path changed."""
    out = {}
    for rid in sorted(set(before) | set(after)):
        b, a = before.get(rid) or {}, after.get(rid) or {}
        diff = {k: (b.get(k), a.get(k)) for k in sorted(set(b) | set(a)) if b.get(k) != a.get(k)}
        if diff:
            out[rid] = diff
    return out


def owner() -> sqlite3.Connection:
    conn = ledger.guarded_connect(ledger.DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def cli(monkeypatch, capsys, *argv) -> tuple[int, dict]:
    monkeypatch.setattr(sys, "argv", ["ledger.py", *argv])
    rc = ledger.main()
    out = capsys.readouterr().out.strip().splitlines()
    return rc, json.loads(out[-1]) if out else {}


def _closed_by(signal, actor, tier="decisive", **more) -> dict:
    return {"signal": signal, "actor": actor, "tier": tier, "at": NOW, **more}


# ── 1. the close paths: rows and events as before ──────────────────────

PROPOSAL = {"signal": "llm:mail-tick", "signals": ["llm:mail-tick"], "why": "looks done",
            "actor": "lane:mail", "evidence": None, "evidence_ts": "", "first_at": SINCE,
            "at": SINCE, "carded": ""}
CLAIM = {"quote": "done", "run": "r-1", "lane": "chat", "note": "done", "at": SINCE}


def test_a_close_on_the_owners_word_sweeps_the_earlier_detector_rows(led):
    put("response-a1", type="response_needed", conversation_id="conv-a",
        metadata={"close_proposal": PROPOSAL, "close_claim": CLAIM, "reject_claim": CLAIM,
                  "hold": HOLD_REC, "keep": 1})
    put("response-a2", type="response_needed", conversation_id="conv-a",
        metadata={"close_proposal": PROPOSAL, "close_claim": CLAIM})
    put("thread-a3", type="response_needed", conversation_id="conv-a", date_identified=LATER)
    put("task-a4", conversation_id="conv-a")
    put("sched-a5", type="scheduling", conversation_id="conv-a",
        metadata={"work_case": {"kind": "review", "case": "case-x", "part": "p1", "role": "part"}})
    put("response-a6", type="response_needed", conversation_id="conv-a", source="plugin:tools")
    put("response-a7", type="response_needed", conversation_id="conv-other")
    before = rows()
    conn = owner()
    res = closure.settle(conn, "response-a1", signal="user_stated", actor="cli:chat",
                         note="Done, per the user.", evidence={"quote": "all done"})
    conn.commit()
    conn.close()
    assert res == {"action": "closed", "tier": "decisive", "signal": "user_stated",
                   "ids": ["response-a1", "response-a2"]}
    assert changed(before, rows()) == {
        "response-a1": {
            "closed_at": (None, NOW), "last_action": ("first seen", "Done, per the user."),
            "metadata": (before["response-a1"]["metadata"],
                         {"hold": HOLD_REC, "keep": 1,
                          "closed_by": _closed_by("user_stated", "cli:chat")}),
            "status": ("open", "completed"), "updated_at": (SINCE, NOW)},
        "response-a2": {
            "closed_at": (None, NOW),
            "last_action": ("first seen", "co-closed with response-a1: Done, per the user."),
            "metadata": (before["response-a2"]["metadata"],
                         {"close_claim": CLAIM,
                          "closed_by": _closed_by("detector_sibling", "cli:chat",
                                                  **{"with": "response-a1"})}),
            "status": ("open", "completed"), "updated_at": (SINCE, NOW)},
    }
    assert events() == [
        ("response-a1", "close", "decisive", "user_stated", "cli:chat", {"quote": "all done"},
         "Done, per the user.", NOW),
        ("response-a2", "close", "decisive", "detector_sibling", "cli:chat",
         {"with": "response-a1"}, "co-closed with response-a1: Done, per the user.", NOW),
    ]
    conn = owner()
    rep = closure.report(conn)
    conn.close()
    assert rep["signals"] == {
        "user_stated": {"closed": 1, "reopened": 0, "renewed": 0, "promoted": 0, "proposed": 0,
                        "confirmed": 0, "rejected": 0},
        "detector_sibling": {"closed": 1, "reopened": 0, "renewed": 0, "promoted": 0,
                             "proposed": 0, "confirmed": 0, "rejected": 0}}


def test_a_close_the_hill_climb_promoted_keeps_its_why(led, monkeypatch):
    import closure_policy
    monkeypatch.setattr(closure_policy, "state", lambda signal: "promoted")
    put("sched-b1", type="scheduling", conversation_id="conv-b")
    put("sched-b2", type="scheduling", conversation_id="conv-b")
    before = rows()
    conn = owner()
    res = closure.propose_or_promote(conn, "sched-b1", signal="llm:reconcile", actor="lane:reconcile",
                                     note="the meeting is on the calendar",
                                     evidence={"event": "ev-1"}, evidence_ts=SINCE)
    conn.commit()
    conn.close()
    assert res == {"action": "closed", "tier": "promoted", "signal": "llm:reconcile", "ids": ["sched-b1"]}
    assert changed(before, rows()) == {"sched-b1": {
        "closed_at": (None, NOW), "last_action": ("first seen", "the meeting is on the calendar"),
        "metadata": ({}, {"closed_by": _closed_by("llm:reconcile", "lane:reconcile", tier="promoted",
                                                  why="the meeting is on the calendar")}),
        "status": ("open", "completed"), "updated_at": (SINCE, NOW)}}
    assert events() == [("sched-b1", "close", "promoted", "llm:reconcile", "lane:reconcile",
                         {"event": "ev-1"}, "the meeting is on the calendar", NOW)]


def test_a_confirmed_repeat_closes_sweeps_and_folds_its_date(led):
    prop = {"signal": "llm:reconcile-duplicate", "signals": ["llm:reconcile-duplicate"],
            "why": "duplicate of task-c9: the same form", "actor": "lane:reconcile",
            "evidence": {"of": "task-c9"}, "evidence_ts": "", "first_at": SINCE, "at": SINCE,
            "carded": SINCE}
    put("response-c1", type="response_needed", conversation_id="conv-c", deadline="2026-12-04",
        date_identified=NEWER, metadata={"close_proposal": prop})
    put("response-c2", type="response_needed", conversation_id="conv-c")
    put("task-c9", conversation_id="conv-c9", deadline="2026-12-01",
        description="Due 2026-12-01: Send the form")
    before = rows()
    conn = owner()
    res = closure.confirm(conn, "response-c1", actor="user")
    conn.commit()
    conn.close()
    assert res == {"action": "closed", "tier": "decisive", "signal": "user_confirmed",
                   "ids": ["response-c1", "response-c2"], "folded": {"deadline": "2026-12-04"}}
    note = "Confirmed done in chat: duplicate of task-c9: the same form"
    line = "2026-11-20: its date is 2026-12-04, from a newer message about the same item"
    assert changed(before, rows()) == {
        "response-c1": {
            "closed_at": (None, NOW), "last_action": ("first seen", note),
            "metadata": ({"close_proposal": prop}, {"closed_by": _closed_by("user_confirmed", "user")}),
            "status": ("open", "completed"), "updated_at": (SINCE, NOW)},
        "response-c2": {
            "closed_at": (None, NOW), "last_action": ("first seen", f"co-closed with response-c1: {note}"),
            "metadata": ({}, {"closed_by": _closed_by("detector_sibling", "user",
                                                      **{"with": "response-c1"})}),
            "status": ("open", "completed"), "updated_at": (SINCE, NOW)},
        "task-c9": {
            "deadline": ("2026-12-01", "2026-12-04"),
            "description": ("Due 2026-12-01: Send the form", "Due 2026-12-04: Send the form"),
            "last_action": ("first seen", f"{line}. first seen"), "updated_at": (SINCE, NOW)},
    }
    assert events() == [
        ("response-c1", "confirm", "decisive", "llm:reconcile-duplicate", "user", {"of": "task-c9"},
         "duplicate of task-c9: the same form", NOW),
        ("response-c1", "close", "decisive", "user_confirmed", "user", {"proposal": prop}, note, NOW),
        ("response-c2", "close", "decisive", "detector_sibling", "user", {"with": "response-c1"},
         f"co-closed with response-c1: {note}", NOW),
        ("task-c9", "fold", "", "duplicate_of", "user",
         {"from": "response-c1", "deadline": ["2026-12-01", "2026-12-04"]}, line, NOW),
    ]


def test_a_repeat_on_the_owners_word_closes_its_primary_and_the_primarys_siblings(led):
    put("response-d1", type="response_needed", conversation_id="conv-d1", deadline="2026-12-10",
        date_identified=NEWER)
    put("task-d9", conversation_id="conv-d9")
    put("response-d8", type="response_needed", conversation_id="conv-d9")
    before = rows()
    conn = owner()
    res = closure.settle(conn, "response-d1", signal="duplicate_of", actor="cli:owner",
                         note="Repeats task-d9",
                         evidence={"duplicate_of": "task-d9", "quote": "same thing, done"})
    conn.commit()
    conn.close()
    assert res == {"action": "closed", "tier": "decisive", "signal": "duplicate_of",
                   "ids": ["response-d1"],
                   "folded": {"deadline": "2026-12-10", "closed": ["task-d9", "response-d8"]}}
    line = "2026-11-20: its date is 2026-12-10, from a newer message about the same item"
    word = "done, per the user (closed with its repeat response-d1)"
    assert changed(before, rows()) == {
        "response-d1": {
            "closed_at": (None, NOW), "last_action": ("first seen", "Repeats task-d9"),
            "metadata": ({}, {"closed_by": _closed_by("duplicate_of", "cli:owner")}),
            "status": ("open", "completed"), "updated_at": (SINCE, NOW)},
        "response-d8": {
            "closed_at": (None, NOW), "last_action": ("first seen", f"co-closed with task-d9: {word}"),
            "metadata": ({}, {"closed_by": _closed_by("detector_sibling", "cli:owner",
                                                      **{"with": "task-d9"})}),
            "status": ("open", "completed"), "updated_at": (SINCE, NOW)},
        "task-d9": {
            "closed_at": (None, NOW), "deadline": (None, "2026-12-10"),
            "last_action": ("first seen", word),
            "metadata": ({}, {"closed_by": _closed_by("user_stated", "cli:owner")}),
            "status": ("open", "completed"), "updated_at": (SINCE, NOW)},
    }
    assert events() == [
        ("response-d1", "close", "decisive", "duplicate_of", "cli:owner",
         {"duplicate_of": "task-d9", "quote": "same thing, done"}, "Repeats task-d9", NOW),
        ("task-d9", "fold", "", "duplicate_of", "cli:owner",
         {"from": "response-d1", "deadline": ["", "2026-12-10"]}, line, NOW),
        ("task-d9", "close", "decisive", "user_stated", "cli:owner",
         {"quote": "same thing, done", "with": "response-d1"}, word, NOW),
        ("response-d8", "close", "decisive", "detector_sibling", "cli:owner", {"with": "task-d9"},
         f"co-closed with task-d9: {word}", NOW),
    ]


def test_a_plugin_close_sweeps_its_own_rows_only_and_carries_the_commands_tags(led):
    put("pl-e1", type="tool_check", conversation_id="conv-e", source="plugin:tools")
    put("pl-e2", type="tool_check", conversation_id="conv-e", source="plugin:tools")
    put("pl-e3", type="tool_check", conversation_id="conv-e", source="plugin:other")
    put("response-e4", type="response_needed", conversation_id="conv-e")
    before = rows()
    conn = owner()
    with closure.tagged(surface="home", caller="owner"):
        res = closure.settle(conn, "pl-e1", signal="plugin_closed", actor="cli:tools",
                             note="the plugin closed it", sweep=True)
    conn.commit()
    conn.close()
    assert res["ids"] == ["pl-e1", "pl-e2"]
    assert sorted(changed(before, rows())) == ["pl-e1", "pl-e2"]
    assert events() == [
        ("pl-e1", "close", "decisive", "plugin_closed", "cli:tools",
         {"surface": "home", "caller": "owner"}, "the plugin closed it", NOW),
        ("pl-e2", "close", "decisive", "detector_sibling", "cli:tools",
         {"with": "pl-e1", "surface": "home", "caller": "owner"},
         "co-closed with pl-e1: the plugin closed it", NOW),
    ]


def test_a_close_on_a_connection_in_autocommit_mode_is_written_at_once(led):
    put("response-g1", type="response_needed", conversation_id="conv-g")
    conn = owner()
    conn.isolation_level = None
    res = closure.settle(conn, "response-g1", signal="user_stated", actor="cli:chat", note="done")
    assert res["action"] == "closed" and not conn.in_transaction
    other = rows()["response-g1"]
    assert other["status"] == "completed" and [e[1] for e in events()] == ["close"]
    conn.close()


def test_the_cli_close_and_a_rolled_back_close_leave_what_they_left(led, monkeypatch, capsys):
    put("response-h1", type="response_needed", conversation_id="conv-h", source_message_id="m-h1")
    rc, out = cli(monkeypatch, capsys, "close", "--id", "response-h1", "--signal", "user_handled",
                  "--note", "handled", "--actor", "owner", "--surface", "home")
    assert rc == 0 and out["action"] == "closed"
    after = rows()["response-h1"]
    assert (after["status"], after["closed_at"], after["email_archived"]) == ("completed", NOW, 1)
    kinds = [(e[0], e[1], e[3]) for e in events()]
    assert kinds == [("response-h1", "close", "user_handled"), ("response-h1", "update", "")]
    put("response-h2", type="response_needed", conversation_id="conv-h2")
    conn = owner()
    closure.settle(conn, "response-h2", signal="user_stated", actor="owner", note="done")
    conn.rollback()
    conn.close()
    assert rows()["response-h2"]["status"] == "open"
    assert [e[0] for e in events()] == ["response-h1", "response-h1"]


# ── 2. the bot's proposal stamps ───────────────────────────────────────

def test_the_carded_and_noted_stamps_leave_the_row_and_one_update(led, monkeypatch, capsys):
    put("response-m1", type="response_needed", metadata={"close_proposal": PROPOSAL})
    put("response-m2", type="response_needed")
    put("response-m3", type="response_needed", status="completed", closed_at=CLOSED,
        conversation_id="conv-m3", source_message_id="m-m3",
        metadata={"closed_by": {"signal": "llm:x", "actor": "lane:x", "tier": "promoted", "at": CLOSED,
                                "why": "it looked done"}})
    before = rows()
    rc, out = cli(monkeypatch, capsys, "proposals", "--mark-carded", "response-m1", "response-m2",
                  "response-m1", "--actor", "bot", "--surface", "card")
    assert rc == 0
    rc, out = cli(monkeypatch, capsys, "promoted", "--noted", "response-m3", "--actor", "bot")
    assert rc == 0 and out["noted"][0]["id"] == "response-m3"
    after = rows()
    assert changed(before, after) == {
        "response-m1": {"metadata": ({"close_proposal": PROPOSAL},
                                     {"close_proposal": {**PROPOSAL, "carded": NOW}})},
        "response-m3": {"email_archived": (0, 1),
                        "metadata": (before["response-m3"]["metadata"],
                                     {"closed_by": {**before["response-m3"]["metadata"]["closed_by"],
                                                    "noted": NOW}})},
    }
    evs = events()
    assert [(e[0], e[1], e[4]) for e in evs] == [("response-m1", "update", "bot"),
                                                ("response-m3", "update", "bot"),
                                                ("response-m3", "update", "code:archive")]
    assert {k: evs[0][5][k] for k in ("verb", "surface")} == {"verb": "carded", "surface": "card"}
    assert set(evs[0][5]["text"]) == {"meta.close_proposal"}
    assert evs[1][5]["verb"] == "noted" and set(evs[1][5]["text"]) == {"meta.closed_by"}


# ── 3. the status hook: once per status change, on every path ──────────

@pytest.fixture
def hook(led, monkeypatch):
    calls: list[tuple] = []
    monkeypatch.setattr(ledger, "status_changed", lambda db, rid, old, new: calls.append((rid, old, new)))
    return calls


def _status() -> dict:
    return {rid: r["status"] for rid, r in rows().items()}


def _counted(hook, run) -> list[tuple]:
    """Run one path; the hook's calls must be exactly the status changes it
    made, one each (a new row is no change). Returns them."""
    before = _status()
    hook.clear()
    run()
    after = _status()
    moves = sorted((rid, before[rid], after[rid]) for rid in after
                   if rid in before and before[rid] != after[rid])
    assert sorted(hook) == moves, (hook, moves)
    return sorted(hook)


def _settle(rid, signal, **kw):
    def run():
        conn = owner()
        closure.settle(conn, rid, signal=signal, actor=kw.pop("actor", "cli:owner"),
                       note=kw.pop("note", "done"), **kw)
        conn.commit()
        conn.close()
    return run


def test_every_close_path_calls_the_hook_once_per_row_it_closes(led, hook, monkeypatch, capsys):
    put("response-s1", type="response_needed", conversation_id="conv-s")
    put("response-s2", type="response_needed", conversation_id="conv-s")
    assert _counted(hook, _settle("response-s1", "user_stated")) == [
        ("response-s1", "open", "completed"), ("response-s2", "open", "completed")]

    put("response-s3", type="response_needed", conversation_id="conv-s3",
        metadata={"close_proposal": PROPOSAL})

    def confirm():
        conn = owner()
        closure.confirm(conn, "response-s3")
        conn.commit()
        conn.close()
    assert _counted(hook, confirm) == [("response-s3", "open", "completed")]

    put("task-s4", conversation_id="conv-s4")
    put("task-s5", conversation_id="conv-s5")
    put("response-s6", type="response_needed", conversation_id="conv-s5")
    assert _counted(hook, _settle("task-s4", "duplicate_of",
                                  evidence={"duplicate_of": "task-s5", "quote": "same, done"})) == [
        ("response-s6", "open", "completed"), ("task-s4", "open", "completed"),
        ("task-s5", "open", "completed")]

    put("response-s7", type="response_needed")
    assert _counted(hook, lambda: cli(monkeypatch, capsys, "close", "--id", "response-s7",
                                      "--user-said", "done with it")) == [
        ("response-s7", "open", "completed")]

    put("deadline-s8", type="deadline", deadline="2026-11-01", metadata={"closes_on": "lapse"})
    assert _counted(hook, lambda: ledger.close_lapsed(today=date(2026, 11, 20))) == [
        ("deadline-s8", "open", "completed")]

    put("response-s9", type="response_needed")
    assert _counted(hook, _settle("response-s9", "llm:reconcile", actor="lane:reconcile")) == []


def test_the_paths_that_change_no_status_never_call_the_hook(led, hook, monkeypatch, capsys):
    put("response-n1", type="response_needed", metadata={"close_proposal": PROPOSAL})
    put("response-n2", type="response_needed")

    def reject():
        conn = owner()
        closure.reject(conn, "response-n1")
        conn.commit()
        conn.close()
    assert _counted(hook, reject) == []

    def propose():
        conn = owner()
        closure.propose(conn, "response-n2", signal="llm:reconcile", actor="lane:reconcile", note="x")
        conn.commit()
        conn.close()
    assert _counted(hook, propose) == []
    assert _counted(hook, lambda: cli(monkeypatch, capsys, "hold", "--id", "response-n2",
                                      "--actor", "owner")) == []
    assert _counted(hook, lambda: cli(monkeypatch, capsys, "unhold", "--id", "response-n2")) == []
    assert _counted(hook, lambda: cli(monkeypatch, capsys, "proposals", "--mark-carded",
                                      "response-n2")) == []
    assert _counted(hook, lambda: cli(monkeypatch, capsys, "update", "--id", "response-n2",
                                      "--status", "waiting")) == []
    assert rows()["response-n2"]["type"] == "waiting"
    assert _counted(hook, lambda: cli(monkeypatch, capsys, "add", "--id", "task-n3", "--type", "task",
                                      "--description", "Send the form")) == []


def test_every_reopen_snooze_and_sweep_calls_the_hook_once(led, hook, monkeypatch, capsys):
    put("response-r1", type="response_needed", status="completed", closed_at=CLOSED,
        metadata={"closed_by": {"signal": "user_replied_outlook", "tier": "decisive", "at": CLOSED}})
    assert _counted(hook, lambda: cli(monkeypatch, capsys, "update", "--id", "response-r1",
                                      "--status", "open")) == [("response-r1", "completed", "open")]

    put("response-r2", type="response_needed", status="completed", closed_at=CLOSED,
        conversation_id="conv-r2", source_message_id="m-old",
        metadata={"closed_by": {"signal": "user_replied_outlook", "tier": "decisive", "at": CLOSED}})
    item = {"message_id": "m-new", "received": "2026-11-19T10:00:00Z"}
    kind = {"description": "Needs response: the room", "notes": "Can you confirm the room?"}
    assert _counted(hook, lambda: preprocess._reopen_mail_row_if_newer("response-r2", item, kind)) == [
        ("response-r2", "completed", "open")]

    put("task-r3")
    assert _counted(hook, lambda: cli(monkeypatch, capsys, "update", "--id", "task-r3", "--status",
                                      "snoozed", "--snooze-until", "2026-12-01")) == [
        ("task-r3", "open", "snoozed")]
    assert _counted(hook, lambda: cli(monkeypatch, capsys, "update", "--id", "task-r3", "--status",
                                      "waiting")) == [("task-r3", "snoozed", "open")]

    put("task-r4", status="snoozed", snooze_until="2020-01-02")
    put("task-r5", status="follow_up", follow_up_after="2020-01-02")
    assert _counted(hook, ledger.resurrect_due_snoozed) == [("task-r4", "snoozed", "open")]
    assert _counted(hook, ledger.resurrect_due_follow_ups) == [("task-r5", "follow_up", "open")]

    put("task-r6", status="closed", closed_at=CLOSED)
    put("task-r7", type="needs_response")

    def normalize():
        conn = owner()
        ledger.normalize_rows(conn)
        conn.commit()
        conn.close()
    assert _counted(hook, normalize) == [("task-r6", "closed", "completed")]


def test_a_work_case_closes_its_part_and_its_request_row_once_each(led, hook):
    conn = cases.connect(ledger.DB_PATH)
    put("task-k1", conn=conn, conversation_id="conv-k1")
    put("task-k2", conn=conn, conversation_id="conv-k2")
    cid = cases.ensure_case(conn, "review", "A journal", title="Paper 7")
    cases.link_row(conn, "task-k1", cid, role="case")
    pid = cases.add_part(conn, cid, "the review", ledger_id="task-k2")
    conn.commit()
    conn.close()

    def deliver():
        c = cases.connect(ledger.DB_PATH)
        cases.record_delivered(c, pid, "sent through the portal", actor="owner")
        c.commit()
        c.close()
    assert _counted(hook, deliver) == [("task-k1", "open", "completed"),
                                       ("task-k2", "open", "completed")]


def test_no_module_writes_a_status_outside_the_ledgers_door():
    """The only `UPDATE ledger` statements are the ledger module's own
    (patch and write_close) and the close policy's metadata-only write
    (closure._write_meta: proposals, rejects, claims). A status written
    anywhere else would never reach status_changed."""
    found = []
    roots = [REPO / "preprocessor", REPO / "ea_plugins", REPO / "scripts", REPO / "botcore"]
    files = [p for r in roots if r.exists() for p in sorted(r.rglob("*.py"))] + [REPO / "ea-chat-bot.py"]
    for path in files:
        text = path.read_text(errors="replace")
        for m in re.finditer(r"(?is)\bupdate\s+ledger\s+set\b(.{0,200}?)\bwhere\b", text):
            found.append((path.relative_to(REPO).as_posix(), " ".join(m.group(1).split())))
    assert sorted(found) == [
        ("preprocessor/closure.py", "metadata = ?"),
        ("preprocessor/ledger.py", "{', '.join(f'{c} = ?' for c in sets)}")]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
