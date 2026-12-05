"""Every new row says how it closes (preprocessor/ledger.py,
DERIVED_CLOSES_ON).

Pinned here, on scratch ledgers with made-up rows:
  1. The word each kind of row gets: by type, a detector row, a waiting
     row, a plugin's row; the table names every type and agrees with the
     policy's own fallback (closes_on_reply).
  2. lodge stores the derived word where the writer declared none, and
     the add event records it; a declared word stands alone; a caller's
     own derived word is replaced.
  3. patch keeps it in step: a declared word replaces it, a new type
     re-derives it, taking the declared word off brings it back, a quiet
     write leaves it alone.
  4. No closing decision reads it: closes_on() is the declared word, and
     reply closes and lapses read the row as before.
  5. `backfill` is a dry run that prints what it would set and writes
     nothing; --apply writes it with one update event a row; --all takes
     closed rows too.
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))

import closure  # noqa: E402
import ledger  # noqa: E402

D = ledger.DERIVED_CLOSES_ON


@pytest.fixture
def db(tmp_path, monkeypatch):
    """A scratch ledger at DB_PATH, opened as the resident opens it."""
    path = tmp_path / "state" / "obligations-ledger.db"
    path.parent.mkdir()
    conn = sqlite3.connect(str(path))
    conn.executescript(ledger.SCHEMA)
    for m in ledger.MIGRATIONS:
        try:
            conn.execute(m)
        except sqlite3.OperationalError:
            pass
    closure.ensure_schema(conn)
    conn.commit()
    conn.close()
    monkeypatch.setattr(ledger, "DB_PATH", path)
    monkeypatch.setattr(ledger, "_is_owner", lambda: False)
    monkeypatch.setattr(ledger, "_row_written", lambda *a, **k: None)
    return path


def meta(path: Path, rid: str) -> dict:
    conn = sqlite3.connect(str(path))
    try:
        return json.loads(conn.execute("SELECT metadata FROM ledger WHERE id = ?", (rid,)).fetchone()[0])
    finally:
        conn.close()


def events(path: Path, rid: str) -> list[tuple[str, dict]]:
    conn = sqlite3.connect(str(path))
    try:
        return [(k, json.loads(e or "{}")) for k, e in conn.execute(
            "SELECT kind, evidence FROM ledger_events WHERE entry_id = ? ORDER BY seq", (rid,))]
    finally:
        conn.close()


def lodge(rid: str, type_: str, **more) -> dict:
    fields = {"id": rid, "type": type_, "description": "A made-up item", **more}
    return ledger.lodge(fields, by="code:test", skip={"conversation": "no mail in this test",
                                                      "people": "no people in this test"})


# ── 1. the word each kind of row gets ────────────────────────────────

@pytest.mark.parametrize("rid,type_,source,word", [
    ("chat-row", "response_needed", None, "reply"),
    ("chat-row", "follow_up", None, "reply"),
    ("chat-row", "draft_pending", None, "reply"),
    ("chat-row", "task", None, "manual"),
    ("chat-row", "deadline", None, "manual"),
    ("chat-row", "scheduling", None, "manual"),
    ("chat-row", "reimbursement", None, "manual"),
    ("chat-row", "dispute", None, "manual"),
    ("chat-row", "waiting", None, "manual"),
    ("chat-row", "item", None, "manual"),
    ("response-aaaaaaaaaaaa", "response_needed", None, "reply"),
    ("priority-aaaaaaaaaaaa", "response_needed", None, "reply"),
    ("sched-aaaaaaaaaaaa", "scheduling", None, "reply"),
    ("thread-aaaaaaaaaaaa", "task", None, "reply"),
    ("thread-aaaaaaaaaaaa", "waiting", None, "manual"),
    ("task-aaaaaaaaaaaa", "task", None, "manual"),
    ("deadline-aaaaaaaaaaaa", "deadline", None, "manual"),
    ("kept-aaaaaaaaaaaa", "deadline", None, "manual"),
    ("watch-1", "watch_item", "plugin:demo", "manual"),
    ("response-aaaaaaaaaaaa", "response_needed", "plugin:demo", "manual"),
])
def test_each_kind_of_row_gets_its_word(rid, type_, source, word):
    assert ledger.derive_closes_on({"id": rid, "type": type_, "source": source}) == word


def test_the_table_names_every_type_and_agrees_with_the_policy():
    assert set(ledger.DERIVED_BY_TYPE) == set(ledger.TYPES)
    assert set(ledger.DERIVED_BY_TYPE.values()) <= set(ledger.CLOSES_ON)
    for t in ledger.TYPES:
        for rid in ("chat-row", "response-aaaaaaaaaaaa", "task-aaaaaaaaaaaa", "sched-aaaaaaaaaaaa"):
            entry = {"id": rid, "type": t}
            assert ledger.closes_on_reply(entry) == (ledger.derive_closes_on(entry) == "reply"), (rid, t)


def test_how_it_closes_reads_the_declared_word_first():
    assert ledger.how_it_closes({"id": "x", "type": "task", "closes_on": "submission"}) == \
        ("submission", "declared")
    assert ledger.how_it_closes({"id": "x", "type": "task", D: "manual"}) == ("manual", "derived")
    assert ledger.how_it_closes({"id": "response-aaaaaaaaaaaa", "type": "response_needed"}) == \
        ("reply", "derived")


# ── 2. lodge ─────────────────────────────────────────────────────────

def test_lodge_stores_the_derived_word_and_its_event_records_it(db):
    assert lodge("chat-1", "task")["added"]
    assert meta(db, "chat-1") == {D: "manual"}
    ((kind, ev),) = events(db, "chat-1")
    assert kind == "add" and ev["changed"]["meta." + D] == [None, "manual"]
    assert lodge("response-bbbbbbbbbbbb", "response_needed")["entry"][D] == "reply"


def test_a_declared_word_stands_alone_and_a_callers_derived_word_is_replaced(db):
    lodge("chat-2", "task", metadata={"closes_on": "lapse", D: "reply"})
    assert meta(db, "chat-2") == {"closes_on": "lapse"}
    lodge("chat-3", "task", metadata={D: "reply"})
    assert meta(db, "chat-3") == {D: "manual"}


def test_the_derived_word_follows_the_type_end_on_add_gives(db, monkeypatch):
    # The end-on-add step stores the row as waiting: the word is the waiting row's.
    monkeypatch.setattr(ledger, "row_end_on_add", lambda rid, fields, m: {"type": "waiting"})
    out = ledger.lodge({"id": "chat-4", "type": "follow_up", "description": "A made-up item"},
                       by="code:test", skip={"people": "none here"})
    assert out["entry"]["type"] == "waiting" and meta(db, "chat-4") == {D: "manual"}


# ── 3. patch ─────────────────────────────────────────────────────────

def test_patch_keeps_the_derived_word_in_step(db):
    lodge("chat-5", "response_needed")
    assert meta(db, "chat-5")[D] == "reply"
    ledger.patch("chat-5", {"type": "task"}, actor="code:test")
    assert meta(db, "chat-5")[D] == "manual"
    ledger.patch("chat-5", meta={"closes_on": "submission"}, actor="code:test")
    assert meta(db, "chat-5") == {"closes_on": "submission"}
    ledger.patch("chat-5", meta={"closes_on": ledger.DROP}, actor="code:test")
    assert meta(db, "chat-5") == {D: "manual"}
    # a write that sets a wrong word gets the right one
    ledger.patch("chat-5", meta={D: "reply"}, actor="code:test")
    assert meta(db, "chat-5")[D] == "manual"


def test_a_quiet_write_changes_only_its_own_key(db):
    conn = sqlite3.connect(str(db))
    conn.execute("INSERT INTO ledger (id, type, status, metadata, created_at, updated_at) VALUES "
                 "('response-cccccccccccc', 'response_needed', 'open', '{}', 'x', 'x')")
    conn.commit()
    conn.close()
    ledger.patch("response-cccccccccccc", meta={"thread_brief": {"messages": []}}, actor="code:test",
                 quiet="thread_brief", touch=False)
    assert meta(db, "response-cccccccccccc") == {"thread_brief": {"messages": []}}
    # an ordinary write to a row from before the word existed adds none
    ledger.patch("response-cccccccccccc", {"notes": "x"}, actor="code:test")
    assert D not in meta(db, "response-cccccccccccc")


# ── 4. no closing decision reads it ──────────────────────────────────

def test_no_closing_decision_reads_the_derived_word():
    task = {"id": "chat-6", "type": "task", D: "reply"}
    assert ledger.closes_on(task) == "" and not ledger.closes_on_reply(task)
    reply = {"id": "response-dddddddddddd", "type": "response_needed", D: "manual"}
    assert ledger.closes_on_reply(reply)
    # A dated row intake made from mail that asks nothing still lapses.
    brief = {"messages": [{"from": "office@example.org"}], "needs_reply": False, "ask": ""}
    dated = {"id": "deadline-eeeeeeeeeeee", "type": "deadline", D: "manual", "thread_brief": brief}
    assert ledger.lapses(dated) == ledger.lapses({k: v for k, v in dated.items() if k != D})
    assert closure.tier("calendar_event_match", {"id": "chat-7", "type": "scheduling", D: "event"}) \
        == closure.PROPOSAL


# ── 5. backfill ──────────────────────────────────────────────────────

def _old_rows(path: Path) -> None:
    """Rows written before lodge derived a word."""
    conn = sqlite3.connect(str(path))
    for rid, type_, status, m in (
            ("response-ffffffffffff", "response_needed", "open", {}),
            ("chat-8", "task", "snoozed", {"color": "blue"}),
            ("chat-9", "task", "open", {"closes_on": "manual"}),
            ("chat-10", "deadline", "completed", {}),
            ("watch-2", "watch_item", "open", {})):
        src = "plugin:demo" if rid.startswith("watch") else None
        conn.execute("INSERT INTO ledger (id, type, status, source, metadata, created_at, updated_at) "
                     "VALUES (?, ?, ?, ?, ?, '2026-11-01T00:00:00Z', '2026-11-01T00:00:00Z')",
                     (rid, type_, status, src, json.dumps(m)))
    conn.commit()
    conn.close()


def _cli(monkeypatch, capsys, *args) -> dict:
    monkeypatch.setattr(sys, "argv", ["ledger.py", *args])
    assert ledger.main() == 0
    return json.loads(capsys.readouterr().out)


def test_backfill_is_a_dry_run_that_writes_nothing(db, monkeypatch, capsys):
    _old_rows(db)
    before = db.read_bytes()
    out = _cli(monkeypatch, capsys, "backfill")
    assert out["applied"] is False and out["rows"] == 3
    assert out["by_word"] == {"reply": 1, "manual": 2}
    assert out["set"] == [
        {"id": "chat-8", "type": "task", "status": "snoozed", D: "manual"},
        {"id": "response-ffffffffffff", "type": "response_needed", "status": "open", D: "reply"},
        {"id": "watch-2", "type": "watch_item", "status": "open", D: "manual"}]
    assert db.read_bytes() == before
    assert events(db, "chat-8") == []


def test_backfill_apply_writes_each_word_with_its_event(db, monkeypatch, capsys):
    _old_rows(db)
    out = _cli(monkeypatch, capsys, "backfill", "--apply")
    assert out["applied"] is True and out["rows"] == 3
    assert meta(db, "chat-8") == {"color": "blue", D: "manual"}
    assert meta(db, "chat-9") == {"closes_on": "manual"}
    assert meta(db, "chat-10") == {}
    ((kind, ev),) = events(db, "chat-8")
    assert kind == "update" and ev["verb"] == "backfill" and ev["changed"] == {"meta." + D: [None, "manual"]}
    conn = sqlite3.connect(str(db))
    assert conn.execute("SELECT updated_at FROM ledger WHERE id = 'chat-8'").fetchone()[0] == \
        "2026-11-01T00:00:00Z"
    conn.close()
    assert _cli(monkeypatch, capsys, "backfill")["rows"] == 0
    every = _cli(monkeypatch, capsys, "backfill", "--all")
    assert [r["id"] for r in every["set"]] == ["chat-10"] and every["applied"] is False
