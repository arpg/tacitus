"""The close policy's own writes (closure.py: a proposal, a reject's
vetoes, a claim of the user's word and its check, the renewal repair) and
a close that comes too late, on a scratch ledger with a pinned clock and
made-up data.

  1. Each leaves the rows and the events it left before its metadata write
     went through the ledger's door (ledger.write_policy_meta): every
     column of every row and every field of every event, in order, against
     tests/fixtures/close_policy_writes.json, which the unchanged code
     wrote.
  2. A metadata key another writer set between the policy's read and its
     write survives (two connections).
  3. A close of a row another process closed after settle read it writes
     nothing and records no second close event; the caller is told the row
     was already closed, and by which signal.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

os.environ["EA_DIR"] = tempfile.mkdtemp(prefix="ea-test-policy-writes-")

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))

import cases  # noqa: E402
import closure  # noqa: E402
import ledger  # noqa: E402

NOW = "2026-11-20T17:00:00Z"
SINCE = "2026-11-17T09:00:00Z"
CLOSED = "2026-11-18T15:00:00Z"
GOLDEN = REPO / "tests" / "fixtures" / "close_policy_writes.json"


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
    monkeypatch.setattr(ledger, "local_today", lambda: date(2026, 11, 20))
    monkeypatch.setattr(closure_policy, "demote_now", lambda signal, how, entry_id="": None)
    monkeypatch.setattr(closure_policy, "state", lambda signal: "")
    for var in ("EA_RUN_ID", "EA_PLUGIN_NAME", "EA_ROOM_PROJECT"):
        monkeypatch.delenv(var, raising=False)
    return {"path": path}


def put(conn, rid: str, **cols) -> None:
    row = {"type": "task", "status": "open", "description": f"desc {rid}", "date_identified": SINCE,
           "last_action": "first seen", "notes": "", "metadata": {}, "created_at": SINCE,
           "updated_at": SINCE, **cols}
    row["metadata"] = json.dumps(row["metadata"])
    conn.execute(f"INSERT INTO ledger (id, {', '.join(row)}) VALUES (?{', ?' * len(row)})",
                 (rid, *row.values()))


def dump(conn) -> dict:
    cur = conn.cursor()
    cur.row_factory = sqlite3.Row
    rows = {}
    for r in cur.execute("SELECT * FROM ledger ORDER BY id"):
        d = {k: r[k] for k in r.keys() if k != "parent_id"}
        d["metadata"] = json.loads(d["metadata"] or "{}")
        rows[d["id"]] = d
    events = [[e["entry_id"], e["kind"], e["tier"], e["signal"], e["actor"],
               json.loads(e["evidence"]) if e["evidence"] else e["evidence"], e["note"], e["ts"]]
              for e in cur.execute("SELECT * FROM ledger_events ORDER BY seq")]
    return {"rows": rows, "events": events}


def scenario(conn) -> dict:
    """Every write the close policy makes to a row's metadata, in turn."""
    proposal = {"signal": "llm:reconcile", "signals": ["llm:reconcile"], "why": "looks done",
                "actor": "lane:reconcile", "evidence": None, "evidence_ts": "", "first_at": SINCE,
                "at": SINCE, "carded": SINCE}
    put(conn, "response-p1", type="response_needed", conversation_id="conv-p1", metadata={"keep": 1})
    for rid in ("task-p2", "task-p3", "task-p5", "task-p6", "task-p8"):
        put(conn, rid, conversation_id=f"conv-{rid}")
    put(conn, "task-p7", conversation_id="conv-task-p6")
    put(conn, "task-p4", conversation_id="conv-p4", metadata={"close_proposal": proposal})
    put(conn, "task-r1", status="open", conversation_id="conv-r1",
        metadata={"close_vetoes": {"*": "2026-11-10T08:00:00Z", "user_archived": "2026-11-10T08:00:00Z"}})
    conn.execute("INSERT INTO ledger_events (ts, entry_id, kind, tier, signal, actor, evidence, note) "
                 "VALUES ('2026-11-10T08:00:00Z', 'task-r1', 'reopen', '', 'user_archived', 'intake', '', '')")
    conn.commit()
    out = {}
    out["propose"] = closure.propose(conn, "response-p1", signal="llm:mail-tick", actor="lane:mail",
                                     note="the thread looks answered", evidence={"msg": "m-1"},
                                     evidence_ts=SINCE)
    out["propose_again"] = closure.propose(conn, "response-p1", signal="llm:mail-tick", actor="lane:mail",
                                           note="still answered")
    out["propose_second"] = closure.propose_or_promote(conn, "response-p1", signal="llm:reconcile",
                                                       actor="lane:reconcile", note="the reconcile agrees")
    out["reject"] = closure.reject(conn, "response-p1", actor="owner", quote="still waiting on it")
    out["claim"] = closure.claim(conn, "task-p2", quote="I sent it", run="r-1", lane="chat",
                                 actor="cli:chat", note="sent")
    out["claim_rule"] = closure.claim(conn, "task-p3", quote="", run="r-1", lane="chat", actor="cli:chat",
                                      note="covered by a rule", rule="rule-7", rule_text="no newsletters")
    out["claim_reject"] = closure.claim_reject(conn, "task-p4", quote="not done yet", run="r-1",
                                               actor="cli:chat")
    out["claim_unheard"] = closure.claim(conn, "task-p5", quote="never said this", run="r-1", lane="chat",
                                         actor="cli:chat", note="done")
    out["claim_repeat"] = closure.claim(conn, "task-p6", quote="the same thing", run="r-1", lane="chat",
                                        actor="cli:chat", note="a repeat", duplicate_of="task-p7")
    out["claim_closed_meanwhile"] = closure.claim(conn, "task-p8", quote="I sent it", run="r-1",
                                                  lane="chat", actor="cli:chat", note="sent")
    out["claim_no_run"] = closure.claim(conn, "response-p1", quote="done", run="", lane="cron",
                                        actor="cli:cron", note="done")
    closure.settle(conn, "task-p8", signal="user_handled", actor="owner", note="handled")
    conn.commit()
    out["claims"] = closure.claims(conn, "r-1")
    out["check"] = closure.check_claims(conn, "r-1", ["I sent it", "not done yet", "the same thing"],
                                        rule_check=lambda rid: None)
    out["repair"] = closure.repair_renewals(conn)
    conn.commit()
    return {"results": json.loads(json.dumps(out, default=str)), **dump(conn)}


def test_the_policy_writes_leave_what_they_left(led):
    conn = ledger.guarded_connect(led["path"])
    conn.row_factory = sqlite3.Row
    got = scenario(conn)
    conn.close()
    if os.environ.get("WRITE_GOLDEN"):
        GOLDEN.write_text(json.dumps(got, indent=1, sort_keys=True) + "\n")
    want = json.loads(GOLDEN.read_text())
    assert got["results"] == want["results"]
    assert got["rows"] == want["rows"]
    assert got["events"] == want["events"]



# ── 2. another writer's key survives ───────────────────────────────────

def test_a_key_another_writer_set_after_the_policys_read_survives(led):
    a = ledger.guarded_connect(led["path"])
    a.row_factory = sqlite3.Row
    put(a, "response-k1", type="response_needed", conversation_id="conv-k1",
        metadata={"close_proposal": {"signal": "llm:x", "signals": ["llm:x"], "why": "x", "first_at": SINCE}})
    a.commit()
    stale = a.execute("SELECT * FROM ledger WHERE id = 'response-k1'").fetchone()
    # A second connection (the mail sync) writes its key and commits.
    ledger.set_metadata("response-k1", thread_brief={"last_from_user": False})
    ledger.patch("response-k1", meta={"ea_move_cleared": NOW}, actor="code:ledger_sync", touch=False)
    # The policy, from what it read before, writes its own keys.
    closure.propose(a, "response-k1", signal="llm:mail-tick", actor="lane:mail", note="answered", _row=stale)
    a.commit()
    meta = json.loads(a.execute("SELECT metadata FROM ledger WHERE id = 'response-k1'").fetchone()[0])
    assert meta["thread_brief"] == {"last_from_user": False} and meta["ea_move_cleared"] == NOW
    assert meta["close_proposal"]["signals"] == ["llm:x", "llm:mail-tick"]
    # A reject from a stale read keeps them too, and only the policy writes its own keys.
    stale = a.execute("SELECT * FROM ledger WHERE id = 'response-k1'").fetchone()
    ledger.set_metadata("response-k1", kept_received=NOW)
    meta = closure._meta(stale)
    meta.pop("close_proposal")
    closure._write_meta(a, "response-k1", meta, stale)
    a.commit()
    meta = json.loads(a.execute("SELECT metadata FROM ledger WHERE id = 'response-k1'").fetchone()[0])
    assert "close_proposal" not in meta and meta["kept_received"] == NOW
    for write in (lambda: ledger.patch("response-k1", meta={"close_claim": {}}, actor="code:x"),
                  lambda: ledger.lodge({"id": "task-k2", "type": "task", "metadata": {"reject_claim": {}}},
                                       by="code:x")):
        with pytest.raises(ValueError, match="only `close --user-said`"):
            write()
    a.close()


# ── 3. a close that comes too late ─────────────────────────────────────

def _close_on_b(rid: str, signal: str = "user_archived"):
    b = ledger.guarded_connect(ledger.DB_PATH)
    b.row_factory = sqlite3.Row
    closure.settle(b, rid, signal=signal, actor="ledger_sync", note="archived")
    b.commit()
    b.close()


def _closes() -> list[tuple]:
    conn = sqlite3.connect(str(ledger.DB_PATH))
    try:
        return [tuple(r) for r in conn.execute(
            "SELECT entry_id, kind, signal FROM ledger_events WHERE kind IN ('close', 'confirm') ORDER BY seq")]
    finally:
        conn.close()


def test_a_close_after_another_process_closed_the_row_writes_nothing(led, monkeypatch):
    hook = []
    monkeypatch.setattr(ledger, "status_changed", lambda db, rid, old, new: hook.append((rid, old, new)))
    a = ledger.guarded_connect(led["path"])
    a.row_factory = sqlite3.Row
    put(a, "response-d1", type="response_needed", conversation_id="conv-d1")
    put(a, "response-d2", type="response_needed", conversation_id="conv-d2",
        metadata={"close_proposal": {"signal": "llm:x", "signals": ["llm:x"], "why": "looks done"}})
    a.commit()
    real = closure.hill_move
    fired = []

    def race(signal, entry, actor, base):
        # settle has read the row; another process closes it now.
        if entry.get("id") == "response-d1" and not fired:
            fired.append(1)
            _close_on_b("response-d1")
        return real(signal, entry, actor, base)
    monkeypatch.setattr(closure, "hill_move", race)
    before = json.loads(a.execute("SELECT metadata FROM ledger WHERE id = 'response-d1'").fetchone()[0])
    res = closure.settle(a, "response-d1", signal="user_stated", actor="cli:chat", note="done, he said")
    a.commit()
    assert fired and before == {}
    assert res == {"action": "skipped", "why": "already completed", "closed_by": "user_archived"}
    assert _closes() == [("response-d1", "close", "user_archived")]
    assert hook == [("response-d1", "open", "completed")]
    row = a.execute("SELECT * FROM ledger WHERE id = 'response-d1'").fetchone()
    assert (row["last_action"], json.loads(row["metadata"])["closed_by"]["signal"]) == ("archived", "user_archived")

    # A confirm that comes too late records no confirm and no close.
    real_meta = closure._meta

    def race_meta(row):
        if row["id"] == "response-d2" and len(fired) == 1:
            fired.append(2)
            _close_on_b("response-d2")
        return real_meta(row)
    monkeypatch.setattr(closure, "_meta", race_meta)
    res = closure.confirm(a, "response-d2", actor="user")
    a.commit()
    assert res == {"action": "skipped", "why": "already completed", "closed_by": "user_archived"}
    assert _closes() == [("response-d1", "close", "user_archived"), ("response-d2", "close", "user_archived")]

    # The same at the write itself, and for a sibling the sweep would close.
    put(a, "response-d3", type="response_needed", conversation_id="conv-d3")
    put(a, "thread-d4", type="response_needed", conversation_id="conv-d3")
    a.commit()
    stale = a.execute("SELECT * FROM ledger WHERE id = 'response-d3'").fetchone()
    _close_on_b("thread-d4")
    assert closure._close_row(a, stale, signal="user_stated", actor="owner", note="done", evidence=None,
                              evidence_ts="", tier_="decisive") == ["response-d3"]
    a.commit()
    put(a, "response-d5", type="response_needed", conversation_id="conv-d5")
    a.commit()
    stale = a.execute("SELECT * FROM ledger WHERE id = 'response-d5'").fetchone()
    _close_on_b("response-d5")
    assert closure._close_row(a, stale, signal="user_stated", actor="owner", note="done", evidence=None,
                              evidence_ts="", tier_="decisive") == []
    a.commit()
    assert [c for c in _closes() if c[0] in ("response-d3", "thread-d4", "response-d5")] == [
        ("thread-d4", "close", "user_archived"), ("response-d3", "close", "user_stated"),
        ("response-d5", "close", "user_archived")]
    assert not a.in_transaction, "a close that writes nothing gives the lock back"
    a.close()

if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
