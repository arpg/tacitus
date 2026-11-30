"""The schema for parts, with nothing using it yet (issue #381, the parts
design's step A2; preprocessor/ledger.py, "Parts: one level under an
item").

Pinned here, on scratch ledgers with a pinned clock and made-up data:
  A. With no item and no part in the ledger, nothing any reader sees
     changes: the type sets the rules read, every row as the readers get
     it (get, list, Home's reads, the reply queue, the close policy's tier
     per signal), and intake's rows and events, on a ledger the migration
     reached and on one it did not.
  B. The schema: the same column, index and guards on a fresh ledger and
     on one migrated from before the column; the migration idempotent and
     leaving every row with no item; every broken shape refused by the
     triggers on both, even for a direct write on an owner's guarded
     connection; a dropped or replaced guard put back at the next open; a
     failed migration leaving the ledger as it was and usable, reported
     once by the sentinel; the write lock held briefly on a ledger of the
     live size.
  C. Code's paths: lodge and patch take a part's item only by their own
     arguments, check it first with a plain error, and record it whole in
     the event; only code makes an item; the command line refuses both;
     the read helpers; the item tree's plan line.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

# preprocess.py makes its state dir at import: a sandbox first.
os.environ["EA_DIR"] = tempfile.mkdtemp(prefix="ea-test-parts-")

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))

import cases  # noqa: E402
import closure  # noqa: E402
import ledger  # noqa: E402
import preprocess  # noqa: E402

NOW = "2026-11-20T17:00:00Z"
NOW_TS = datetime(2026, 11, 20, 17, 0, tzinfo=timezone.utc).timestamp()
SINCE = "2026-11-17T09:00:00Z"
CLOSED = "2026-11-19T15:00:00Z"
ZONE = ZoneInfo("America/Denver")
PARTS = tuple(getattr(ledger, "PARTS_MIGRATIONS", ()))


def _old_schema(path) -> sqlite3.Connection:
    """A ledger as it stood before the parts column: the table and every
    earlier migration."""
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.executescript(ledger.SCHEMA)
    for m in ledger.MIGRATIONS:
        if m in PARTS:
            continue
        try:
            conn.execute(m)
        except sqlite3.OperationalError:
            pass
    closure.ensure_schema(conn)
    conn.commit()
    return conn


def _migrate(conn) -> None:
    """The migration every open of the ledger runs (a no-op before it
    existed)."""
    run = getattr(ledger, "migrate", None)
    if run is not None:
        run(conn)
    conn.commit()


@pytest.fixture
def led(tmp_path, monkeypatch):
    import closure_policy
    import resident_io as rio
    state = tmp_path / "state"
    state.mkdir()
    path = state / "obligations-ledger.db"
    _old_schema(path).close()
    monkeypatch.setattr(ledger, "DB_PATH", path)
    monkeypatch.setattr(ledger, "_install_tree", lambda: tmp_path / "no-tree")
    monkeypatch.setattr(rio, "_owner_check", lambda: False)
    monkeypatch.setattr(ledger, "_is_owner", lambda: True)
    monkeypatch.setattr(ledger, "_row_written", lambda rid, created: None)
    for mod in (ledger, closure, cases):
        monkeypatch.setattr(mod, "_now", lambda: NOW)
    monkeypatch.setattr(ledger, "local_today", lambda: date(2026, 11, 20))
    monkeypatch.setattr(ledger, "_derive_conversation_id", lambda mid: f"conv-of-{mid}")
    monkeypatch.setattr(ledger, "_graph_cli", lambda *a: pytest.fail(f"a mail read: {a}"))
    monkeypatch.setattr(ledger, "_archive_email", lambda mid: {"archived": True, "new_id": mid})
    monkeypatch.setattr(ledger, "_archive_conversation", lambda conv: {"archived": True})
    monkeypatch.setattr(closure_policy, "state", lambda signal: "")
    monkeypatch.setattr(ledger, "reply_ladder", lambda: dict(ledger.REPLY_LADDER))
    for var in ("EA_RUN_ID", "EA_PLUGIN_NAME", "EA_ROOM_PROJECT"):
        monkeypatch.delenv(var, raising=False)
    return {"path": path, "tmp": tmp_path}


def put(conn, rid: str, **cols) -> None:
    row = {"type": "task", "status": "open", "description": f"desc {rid}", "date_identified": SINCE,
           "last_action": "first seen", "notes": "", "metadata": {}, "created_at": SINCE,
           "updated_at": SINCE, **cols}
    row["metadata"] = json.dumps(row["metadata"])
    conn.execute(f"INSERT INTO ledger (id, {', '.join(row)}) VALUES (?{', ?' * len(row)})",
                 (rid, *row.values()))


def world(conn) -> None:
    """One ledger's worth of shapes: replies owed, a meeting, dated work, a
    wait, a snooze, a follow-up, a work case's rows, a plugin's row, a
    close the owner made in his words, and a close from yesterday."""
    put(conn, "response-w1", type="response_needed", conversation_id="conv-w1", from_email="a@example.org",
        source_message_id="m-w1", date_identified="2026-11-12T09:00:00Z")
    put(conn, "thread-w1", type="response_needed", conversation_id="conv-w1", date_identified="2026-11-13T09:00:00Z")
    put(conn, "sched-w2", type="scheduling", conversation_id="conv-w2", from_email="b@example.org")
    put(conn, "task-w3", deadline="2026-11-25", conversation_id="conv-w3",
        metadata={"closes_on": "submission", "hold": {"at": SINCE, "day": "2026-11-17", "inbound": "",
                                                     "by": "owner"}})
    put(conn, "task-w4", type="waiting", from_email="c@example.org")
    put(conn, "task-w5", status="snoozed", snooze_until="2026-12-01")
    put(conn, "task-w6", status="follow_up", follow_up_after="2026-11-24")
    put(conn, "task-w7", conversation_id="conv-w7",
        metadata={"work_case": {"kind": "review", "case": "case-w", "part": "", "role": "case"},
                  "closes_on": "manual"})
    put(conn, "task-w8", type="deadline", conversation_id="conv-w8", deadline="2026-11-30",
        metadata={"work_case": {"kind": "review", "case": "case-w", "part": "p1", "role": "part"},
                  "closes_on": "submission"})
    put(conn, "pl-w9", type="tool_check", source="plugin:tools", conversation_id="conv-w9")
    put(conn, "response-w10", type="response_needed", conversation_id="conv-w10", status="completed",
        closed_at=CLOSED, last_action="done, per the user",
        metadata={"closed_by": {"signal": "user_stated", "actor": "cli:chat", "tier": "decisive",
                                "at": CLOSED}})
    conn.execute("INSERT INTO ledger_events (ts, entry_id, kind, tier, signal, actor, evidence, note) "
                 "VALUES (?, 'response-w10', 'close', 'decisive', 'user_stated', 'cli:chat', ?, ?)",
                 (CLOSED, json.dumps({"quote": "Not going. No reply."}), "done, per the user"))
    put(conn, "response-w11", type="response_needed", conversation_id="conv-w10", from_email="a@example.org")
    put(conn, "response-w12", type="response_needed", status="completed", closed_at="2026-10-01T09:00:00Z")
    conn.commit()


SIGNALS = ("user_stated", "duplicate_of", "user_replied_outlook", "user_archived", "linked_send",
           "calendar_match", "inbound_ack:submission-ack", "lapsed", "llm:reconcile", "plugin_closed")


def readings() -> dict:
    """What the readers get from the ledger as it stands, read-only."""
    import home_screen
    conn = ledger.guarded_connect(ledger.DB_PATH, read_only=True)
    conn.row_factory = sqlite3.Row
    try:
        every = [ledger._row_to_dict(r) for r in conn.execute("SELECT * FROM ledger ORDER BY id")]
    finally:
        conn.close()
    open_rows = ledger.get_open_entries()
    every_open = ledger.get_open_entries(include_plugins=True)
    replies, by_id, closed = home_screen._ledger_reads(ZONE, NOW_TS)
    for r in every:
        r.pop("days_stale", None)
    for r in open_rows + every_open + list(by_id.values()):
        r.pop("days_stale", None)
    return {
        "rows": every, "open": open_rows, "open_all": every_open,
        "home": {"replies": replies, "by_id": by_id, "closed": closed},
        "queue": ledger.reply_backlog(ledger.with_owner_decisions(open_rows), today=date(2026, 11, 20),
                                      zone=ZONE),
        "tiers": {r["id"]: {s: closure.tier(s, r) for s in SIGNALS} for r in every},
        "reply_owed": {r["id"]: ledger.reply_owed(r) for r in every},
        "lapses": {r["id"]: ledger.lapses(r) for r in every},
        "core": {r["id"]: ledger.is_core_row(r) for r in every},
        "case": {r["id"]: cases.is_case_row(r) for r in every},
    }


def columns(path) -> dict:
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    try:
        return {r["id"]: dict(r) for r in conn.execute("SELECT * FROM ledger ORDER BY id")}
    finally:
        conn.close()


# ── A. no item, no part: nothing changes ───────────────────────────────

def test_the_type_sets_every_reader_keys_on_are_unchanged():
    assert ledger.REPLY_TYPES == {"response_needed", "follow_up", "draft_pending"}
    assert ledger.REPLY_SHAPED_TYPES == {"response_needed", "follow_up", "scheduling"}
    assert ledger.DELIVERABLE_TYPES == {"task", "deadline", "reimbursement", "draft_pending"}
    assert ledger.CALENDAR_MATCH_TYPES == {"scheduling"}
    assert ledger.WAITING_TYPES == {"waiting"}
    assert ledger.ON_USER_TYPES == {"response_needed", "scheduling", "task", "deadline"}
    for trait in ledger.TRAITS:
        assert "item" not in ledger.types_with(trait)


def test_with_no_part_and_no_item_every_reader_sees_what_it_saw(led):
    conn = sqlite3.connect(str(led["path"]))
    world(conn)
    conn.close()
    before_cols = columns(led["path"])
    before = readings()
    conn = sqlite3.connect(str(led["path"]))
    _migrate(conn)
    conn.close()
    after_cols = columns(led["path"])
    assert readings() == before
    # Every column of every row as it was; the new one is NULL on each.
    assert {rid: {k: v for k, v in r.items() if k != "parent_id"} for rid, r in after_cols.items()} == \
        before_cols
    assert all(r.get("parent_id") is None for r in after_cols.values())


SHADOW = {"status": "completed", "type": "waiting", "deadline": "2026-01-01", "conversation_id": "conv-other",
          "description": "not the description", "source": "plugin:x", "from_email": "x@example.org",
          "keep": 2}


def test_a_metadata_key_named_like_a_column_never_shows_over_it(led, monkeypatch):
    """An old row whose metadata holds keys named like columns reads as
    its columns everywhere the readers above read it; such a key is never
    written again, and normalize still repairs the row."""
    conn = sqlite3.connect(str(led["path"]))
    world(conn)
    put(conn, "response-w13", type="response_needed", conversation_id="conv-w13", from_email="d@example.org",
        source_message_id="m-w13", date_identified="2026-11-12T09:00:00Z", metadata=SHADOW)
    conn.commit()
    conn.close()
    got = readings()
    want = {"id": "response-w13", "type": "response_needed", "status": "open", "conversation_id": "conv-w13",
            "description": "desc response-w13", "from_email": "d@example.org", "keep": 2}
    for seen in ([r for r in got["rows"] if r["id"] == "response-w13"],
                 [r for r in got["open"] if r["id"] == "response-w13"],
                 [r for r in got["open_all"] if r["id"] == "response-w13"],
                 [got["home"]["by_id"]["response-w13"]]):
        assert len(seen) == 1
        assert {k: seen[0].get(k) for k in want} == want
        assert "deadline" not in seen[0] and "source" not in seen[0]
    assert "response-w13" in [r.get("id") for r in got["home"]["replies"]]
    assert "response-w13" in [r.get("id") for r in got["queue"]]
    assert got["tiers"]["response-w13"]["user_replied_outlook"] == "decisive"
    assert got["reply_owed"]["response-w13"] and got["core"]["response-w13"]
    # Never written again: lodge, patch (a key or a function) and the setters.
    with pytest.raises(ValueError, match="'status' is the name of a column"):
        ledger.lodge({"id": "task-w14", "type": "task", "metadata": {"status": "completed"}}, by="code:x")
    for kw in ({"meta": {"deadline": "2026-12-01"}}, {"meta": lambda m: {**m, "type": "task"}}):
        with pytest.raises(ValueError, match="is the name of a column"):
            ledger.patch("task-w3", actor="code:x", **kw)
    with pytest.raises(ValueError, match="is the name of a column"):
        ledger.set_metadata("task-w3", notes="x")
    assert ledger.get_entry("task-w14") is None
    # Taking one out is the repair, and allowed.
    ledger.patch("response-w13", meta={"from_email": ledger.DROP}, actor="code:x", touch=False)
    # normalize moves a key into its empty column and keeps a differing one in the notes.
    conn = ledger.guarded_connect(ledger.DB_PATH)
    ledger.normalize_rows(conn)
    conn.commit()
    conn.close()
    fixed = columns(led["path"])["response-w13"]
    assert (fixed["status"], fixed["type"], fixed["deadline"], fixed["conversation_id"], fixed["source"]) == \
        ("open", "response_needed", "2026-01-01", "conv-w13", None)
    assert json.loads(fixed["metadata"]) == {"keep": 2}
    assert "written to metadata as conversation_id: conv-other" in fixed["notes"]


def _intake() -> None:
    needs = [
        {"message_id": "msg-r1", "conversation_id": "AAAAAAAAAAAAconv-r1-0001", "subject": "Parking pass",
         "from": "pat@example.org", "body_preview": "Can you sign?"},
        {"message_id": "msg-r2", "conversation_id": "AAAAAAAAAAAAconv-r2-0002", "subject": "Seminar vote",
         "from": "office@example.org", "body_preview": "Vote by Dec 5.",
         "remote_record": {"state": "fyi", "needs_reply": False, "ask": "", "deadline": "2026-12-05",
                           "scheduling": "none"}},
        {"message_id": "msg-r3", "conversation_id": "AAAAAAAAAAAAconv-r3-0003",
         "subject": "Reviewers to send comments", "from": "editor@example.org", "body_preview": "FYI",
         "remote_record": {"state": "todo", "needs_reply": False, "ask": "Integrate them.",
                           "deadline": "", "scheduling": "none"}},
    ]
    sched = [{"message_id": "msg-s1", "conversation_id": "AAAAAAAAAAAAconv-s1-0004", "subject": "Coffee",
              "from": "kim@example.org", "body_preview": "Tuesday?"}]
    dropped = [{"message_id": "msg-t1", "conversation_id": "AAAAAAAAAAAAconv-t1-0005",
                "subject": "Any news on the report", "from": "lee@example.org",
                "body_preview": "Any news?", "category": "grant_action"}]
    preprocess.update_ledger_from_analysis([], dropped, [], needs_response=needs, scheduling_requests=sched)


def _events(path) -> list[tuple]:
    conn = sqlite3.connect(str(path))
    try:
        return [tuple(r) for r in conn.execute(
            "SELECT ts, entry_id, kind, tier, signal, actor, evidence, note FROM ledger_events ORDER BY seq")]
    finally:
        conn.close()


def _bare(rows: dict) -> dict:
    return {rid: {k: v for k, v in r.items() if k != "parent_id"} for rid, r in rows.items()}


def test_intake_writes_the_same_rows_and_events_on_a_migrated_ledger(led, monkeypatch):
    """Intake on a ledger from before the column (its own open adds it) and
    on one migrated beforehand: the same rows and events, none under an
    item. tests/test_ledger_lodge.py pins those rows column by column."""
    old = led["path"]
    _intake()
    old_rows, old_events = columns(old), _events(old)
    new = led["tmp"] / "migrated.db"
    conn = _old_schema(new)
    _migrate(conn)
    conn.close()
    monkeypatch.setattr(ledger, "DB_PATH", new)
    _intake()
    new_rows = columns(new)
    assert _bare(new_rows) == _bare(old_rows) and len(old_rows) == 5
    assert all(r.get("parent_id") is None for r in [*new_rows.values(), *old_rows.values()])
    assert _events(new) == old_events


# ── B. the schema and its guards ───────────────────────────────────────

def _fresh(path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.executescript(ledger.SCHEMA)
    assert ledger.migrate(conn)["ok"]
    closure.ensure_schema(conn)
    conn.commit()
    return conn


def _migrated(path) -> sqlite3.Connection:
    conn = _old_schema(path)
    put(conn, "task-old", conversation_id="conv-old")
    conn.commit()
    assert ledger.migrate(conn)["ok"]
    return conn


def _schema_of(conn) -> dict:
    return {"columns": [r[1] for r in conn.execute("PRAGMA table_info(ledger)")],
            "parts": sorted((r[0], r[1], r[2]) for r in conn.execute(
                "SELECT type, name, sql FROM sqlite_master WHERE name IN (%s)"
                % ",".join("?" * len(ledger.PART_SCHEMA)), tuple(ledger.PART_SCHEMA)))}


def test_a_fresh_ledger_and_a_migrated_one_hold_the_same_parts_schema(led, tmp_path, monkeypatch):
    fresh, migrated = _fresh(tmp_path / "fresh.db"), _migrated(tmp_path / "old.db")
    assert _schema_of(fresh) == _schema_of(migrated)
    assert _schema_of(fresh)["columns"][-2:] == ["gmail_thread_id", "parent_id"]
    assert len(_schema_of(fresh)["parts"]) == 4
    for c in (fresh, migrated):
        assert ledger.parts_state(c)["complete"]
        c.close()
    # The ledger's own first open makes a fresh database whole.
    monkeypatch.setattr(ledger, "_is_owner", lambda: False)
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "state2" / "obligations-ledger.db")
    conn = ledger._get_db()
    assert ledger.parts_state(conn)["complete"]
    conn.close()


def test_the_migration_is_idempotent_and_leaves_every_row_with_no_item(led, tmp_path):
    conn = _old_schema(tmp_path / "old.db")
    world(conn)
    before = columns(tmp_path / "old.db")
    first = ledger.migrate(conn)
    assert first["ok"] and first["added"] == ["parent_id", *ledger.PART_SCHEMA]
    again = ledger.migrate(conn)
    assert again == {"ok": True, "added": [], "error": ""}
    # A caller that runs the list one statement at a time (a test, the
    # closure harness) gets the same, and changes nothing here.
    for m in ledger.MIGRATIONS:
        try:
            conn.execute(m)
        except sqlite3.OperationalError:
            pass
    conn.commit()
    after = columns(tmp_path / "old.db")
    assert _bare(after) == before and all(r["parent_id"] is None for r in after.values())
    st = ledger.parts_state(conn, count=True)
    assert (st["complete"], st["parts"], st["items"], st["broken"]) == (True, 0, 0, 0)
    loop = _old_schema(tmp_path / "loop.db")
    for m in ledger.MIGRATIONS:
        try:
            loop.execute(m)
        except sqlite3.OperationalError:
            pass
    assert _schema_of(loop) == _schema_of(conn)
    conn.close()
    loop.close()


def _refused(conn, sql, args, words):
    with pytest.raises(sqlite3.IntegrityError, match=words):
        conn.execute(sql, args)


def _shape_world(conn):
    put(conn, "item-a", type="item")
    put(conn, "item-b", type="item")
    put(conn, "item-p", type="item", source="plugin:tools")
    put(conn, "task-a1", parent_id="item-a")
    put(conn, "task-x")
    conn.commit()


@pytest.mark.parametrize("build", [_fresh, _migrated])
def test_the_guards_refuse_every_broken_shape_even_a_direct_write(led, tmp_path, build):
    path = tmp_path / "shape.db"
    build(path).close()
    conn = ledger.guarded_connect(path)     # the owner's own connection: defensive, untrusted schema
    _shape_world(conn)
    ins = "INSERT INTO ledger (id, type, status, source, parent_id, created_at, updated_at) " \
          "VALUES (?, ?, 'open', ?, ?, 'x', 'x')"
    _refused(conn, ins, ("task-n1", "task", None, "item-none"), "no such item")
    _refused(conn, ins, ("task-n2", "task", None, "task-x"), "only an item holds parts")
    _refused(conn, ins, ("task-n3", "task", None, "task-n3"), "never its own item")
    _refused(conn, ins, ("task-n4", "task", None, "task-a1"), "only an item holds parts")
    _refused(conn, ins, ("item-n5", "item", None, "item-a"), "an item is never a part")
    _refused(conn, ins, ("task-n6", "task", "plugin:tools", "item-a"), "share a source")
    _refused(conn, ins, ("task-n7", "task", None, "item-p"), "share a source")
    _refused(conn, "INSERT OR REPLACE INTO ledger (id, type, status, created_at, updated_at) "
                   "VALUES ('item-a', 'task', 'open', 'x', 'x')", (), "stays a top-level item")
    upd = "UPDATE ledger SET {} WHERE id = ?"
    _refused(conn, upd.format("parent_id = 'task-a1'"), ("task-x",), "only an item holds parts")
    _refused(conn, upd.format("parent_id = 'item-b'"), ("item-a",), "cannot become a part|never a part")
    _refused(conn, upd.format("parent_id = 'item-a'"), ("item-b",), "an item is never a part")
    _refused(conn, upd.format("type = 'task'"), ("item-a",), "keeps its type")
    _refused(conn, upd.format("id = 'item-z'"), ("item-a",), "keeps its type, id")
    _refused(conn, upd.format("source = 'plugin:tools'"), ("item-a",), "share a source|keeps its type")
    _refused(conn, upd.format("source = 'plugin:tools'"), ("task-a1",), "share a source")
    _refused(conn, upd.format("type = 'item'"), ("task-a1",), "an item is never a part")
    _refused(conn, "DELETE FROM ledger WHERE id = ?", ("item-a",), "never deleted")
    # A two-row cycle cannot start: the item holds a part.
    _refused(conn, upd.format("parent_id = 'task-a1'"), ("item-a",), "only an item|cannot become")
    # What the shape allows.
    conn.execute(ins, ("task-ok", "task", "", "item-a"))           # a blank source is a core row's
    conn.execute(upd.format("parent_id = 'item-b'"), ("task-a1",))   # a part moves
    conn.execute(upd.format("parent_id = NULL"), ("task-ok",))       # a part is taken out
    conn.execute(upd.format("type = 'task'"), ("item-a",))           # an empty item is retyped
    conn.execute("DELETE FROM ledger WHERE id = ?", ("task-a1",))    # a part is deleted
    conn.execute("DELETE FROM ledger WHERE id = ?", ("item-b",))     # then its empty item
    conn.execute("UPDATE ledger SET status = 'completed', last_action = 'x' WHERE id = 'item-p'")
    conn.commit()
    assert ledger.parts_state(conn, count=True)["broken"] == 0
    conn.close()


def test_a_dropped_or_replaced_guard_is_put_back_on_the_next_open(led, tmp_path):
    path = tmp_path / "tamper.db"
    conn = _migrated(path)
    _shape_world(conn)
    conn.execute("DROP TRIGGER ledger_part_insert")
    conn.execute("DROP TRIGGER ledger_part_update")
    conn.execute("CREATE TRIGGER ledger_part_update BEFORE UPDATE ON ledger BEGIN SELECT 1; END")
    conn.execute("DROP INDEX idx_ledger_parent")
    conn.execute("CREATE INDEX idx_ledger_parent ON ledger(type)")
    # Unguarded, a direct write breaks the shape; the count says so.
    conn.execute("INSERT INTO ledger (id, type, status, parent_id, created_at, updated_at) "
                 "VALUES ('task-bad', 'task', 'open', 'task-x', 'x', 'x')")
    conn.commit()
    st = ledger.parts_state(conn, count=True)
    assert st["schema"] == {"idx_ledger_parent": "changed", "ledger_part_insert": "missing",
                            "ledger_part_update": "changed", "ledger_part_delete": "ok"}
    assert (st["complete"], st["broken"]) == (False, 1)
    conn.close()
    conn = cases.connect(path)      # any open of the ledger
    got = ledger.parts_state(conn, count=True)
    assert got["complete"] and got["broken"] == 1
    _refused(conn, "INSERT INTO ledger (id, type, status, parent_id, created_at, updated_at) "
                   "VALUES ('task-bad2', 'task', 'open', 'task-x', 'x', 'x')", (), "only an item")
    plan = conn.execute("EXPLAIN QUERY PLAN SELECT * FROM ledger WHERE parent_id = ?", ("x",)).fetchall()
    assert any("idx_ledger_parent" in str(tuple(r)) for r in plan)
    conn.close()


def test_a_failed_migration_leaves_the_ledger_as_it_was_and_usable(led, monkeypatch, capsys):
    """A name the index needs is taken: the step fails whole, the ledger is
    the one it was (no column), every ledger call still works and prints
    nothing about it, and the sentinel's check fails with one line."""
    conn = sqlite3.connect(str(led["path"]))
    conn.execute("CREATE TABLE idx_ledger_parent (x)")
    put(conn, "response-f1", type="response_needed", conversation_id="conv-f1")
    conn.commit()
    conn.close()
    before = columns(led["path"])
    conn = ledger._get_db()
    st = ledger.parts_state(conn)
    assert (st["column"], st["complete"]) == (False, False)
    conn.close()
    assert columns(led["path"]) == before
    assert capsys.readouterr().err == ""
    # The ledger works without it.
    rc, out = _cli(monkeypatch, capsys, "add", "--id", "task-f2", "--type", "task", "--description", "Send it")
    assert rc == 0 and out["ok"]
    ledger.patch("task-f2", {"notes": "a note"}, actor="code:test")
    rc, out = _cli(monkeypatch, capsys, "close", "--id", "response-f1", "--user-said", "done")
    assert rc == 0 and out["action"] == "closed"
    assert [r["id"] for r in ledger.get_open_entries()] == ["task-f2"]
    assert ledger.parts_of("task-f2") == [] and ledger.parent_of({"id": "task-f2"}) is None
    with pytest.raises(ValueError, match="no parts column yet"):
        ledger.patch("task-f2", parent_id="item-x", actor="code:test")
    ok, line = ledger.parts_health()
    assert ok is False and "could not be added" in line and "works without them" in line


def test_the_sentinel_reports_a_failed_migration_once(led, tmp_path, monkeypatch):
    import sentinel

    class Recorder:
        def __init__(self):
            self.calls = []

        def post_to_slack(self, channel_key, text, blocks=None, priority="normal",
                          _bypass_quiet=False, light=""):
            self.calls.append(text)
            return True
    conn = sqlite3.connect(str(led["path"]))
    conn.execute("CREATE TABLE idx_ledger_parent (x)")
    conn.commit()
    conn.close()
    priv = tmp_path / "sentinel"
    priv.mkdir()
    for name, value in (("EA_DIR", tmp_path), ("STATE_FILE", priv / "sentinel-state.json"),
                        ("BOOTSTRAP_FILE", priv / "bootstrap.json"), ("SENTINEL_LOG", priv / "sentinel.log"),
                        ("CHECKS", [("ledger_parts", sentinel.check_ledger_parts)]),
                        ("_ea_enabled", lambda: True)):
        monkeypatch.setattr(sentinel, name, value)
    rec = Recorder()
    monkeypatch.setitem(sys.modules, "slack_notifier", rec)
    assert ("ledger_parts", sentinel.check_ledger_parts) in sentinel.CHECKS
    assert sentinel.cmd_check(as_json=False, force_alert=False) == 1
    assert sentinel.cmd_check(as_json=False, force_alert=False) == 1
    assert len(rec.calls) == 1 and "parts column" in rec.calls[0]
    # Fixed: the check puts the schema in place and passes.
    conn = sqlite3.connect(str(led["path"]))
    conn.execute("DROP TABLE idx_ledger_parent")
    conn.commit()
    conn.close()
    ok, line = sentinel.check_ledger_parts()
    assert ok and "put back now: parent_id" in line
    assert sentinel.check_ledger_parts() == (True, "the parts column and its guards are in place")


def test_a_busy_ledger_is_tried_again_and_never_alerts(led, monkeypatch):
    """Another writer holds the lock past the timeout: nothing is added,
    the open goes on, and the sentinel's check passes with its line."""
    guarded = ledger.guarded_connect
    monkeypatch.setattr(ledger, "guarded_connect", lambda path, **kw: guarded(path, timeout=0.05))
    holder = sqlite3.connect(str(led["path"]))
    holder.execute("BEGIN IMMEDIATE")
    try:
        conn = ledger.guarded_connect(led["path"])
        got = ledger.migrate_parts(conn)
        conn.close()
        health = ledger.parts_health()
    finally:
        holder.rollback()
        holder.close()
    assert got["ok"] is False and "locked" in got["error"]
    assert health == (True, "the ledger was busy; the parts schema is checked again next time")
    conn = sqlite3.connect(str(led["path"]))
    assert ledger.parts_state(conn)["column"] is False
    conn.close()
    assert ledger.parts_health()[0] is True


def test_the_write_lock_is_held_briefly_on_a_ledger_of_the_live_size(led, tmp_path):
    import time
    conn = _old_schema(tmp_path / "big.db")
    meta = json.dumps({"thread_brief": {"summary": "x" * 900, "people": ["a", "b"]}, "closes_on": "reply"})
    conn.executemany("INSERT INTO ledger (id, type, status, description, notes, metadata, conversation_id, "
                     "created_at, updated_at) VALUES (?, 'task', 'completed', ?, ?, ?, ?, ?, ?)",
                     [(f"task-{i:05d}", "d" * 120, "n" * 400, meta, f"conv-{i % 2400}", SINCE, SINCE)
                      for i in range(3600)])
    conn.commit()
    started = time.perf_counter()
    got = ledger.migrate_parts(conn)
    held = time.perf_counter() - started
    assert got["ok"] and ledger.parts_state(conn)["complete"]
    assert held < 5.0, held
    conn.close()


# ── C. code's paths ────────────────────────────────────────────────────

def _cli(monkeypatch, capsys, *argv) -> tuple[int, dict]:
    monkeypatch.setattr(sys, "argv", ["ledger.py", *argv])
    rc = ledger.main()
    out = capsys.readouterr().out.strip().splitlines()
    return rc, json.loads(out[-1]) if out else {}


def _events_of(rid) -> list[dict]:
    conn = sqlite3.connect(str(ledger.DB_PATH))
    try:
        return [{"kind": k, "ev": json.loads(e) if e else {}} for k, e in conn.execute(
            "SELECT kind, evidence FROM ledger_events WHERE entry_id = ? ORDER BY seq", (rid,))]
    finally:
        conn.close()


@pytest.fixture
def shaped(led):
    conn = ledger._get_db()     # the ledger's own open migrates it
    _shape_world(conn)
    conn.close()
    return led


def test_lodge_takes_a_parts_item_only_by_its_own_argument(shaped):
    out = ledger.lodge({"id": "task-l1", "type": "task", "description": "the meeting"},
                       by="code:items", verb="item", parent_id="item-a")
    assert out["added"] and out["entry"]["parent_id"] == "item-a"
    assert _events_of("task-l1")[0]["ev"]["changed"]["parent_id"] == [None, "item-a"]
    for kw, words in (({"parent_id": "task-x"}, "not an item"), ({"parent_id": "item-none"}, "no row"),
                      ({"parent_id": "task-a1"}, "not an item"),
                      ({"parent_id": "item-p"}, "share a source")):
        with pytest.raises(ValueError, match=words):
            ledger.lodge({"id": "task-l2", "type": "task"}, by="code:items", **kw)
    with pytest.raises(ValueError, match="parent_id is refused"):
        ledger.lodge({"id": "task-l2", "type": "task", "metadata": {"parent_id": "item-a"}}, by="code:x")
    with pytest.raises(ValueError, match="parent_id is refused"):
        ledger.lodge({"id": "task-l2", "type": "task", "parent_id": "item-a"}, by="code:x")
    with pytest.raises(ValueError, match="only code makes an item"):
        ledger.lodge({"id": "item-l3", "type": "item"}, by="code:x")
    with pytest.raises(ValueError, match="an item is never a part"):
        ledger.lodge({"id": "item-l3", "type": "item"}, by="code:x", item_type=True, parent_id="item-a")
    assert ledger.get_entry("task-l2") is None and ledger.get_entry("item-l3") is None
    assert _events_of("task-l2") == [] and _events_of("item-l3") == []
    made = ledger.lodge({"id": "item-l4", "type": "item", "description": "Reviewers are waiting on you"},
                        by="code:items", verb="item", item_type=True)
    assert made["entry"]["type"] == "item", "an item keeps its type through end-on-add"


def test_patch_takes_a_parts_item_only_by_its_own_argument_and_records_it_whole(shaped):
    long_item = "item-" + "z" * 120
    ledger.lodge({"id": long_item, "type": "item"}, by="code:items", item_type=True)
    ledger.patch("task-x", parent_id=long_item, actor="code:items", what="attached")
    assert ledger.get_entry("task-x")["parent_id"] == long_item
    ledger.patch("task-x", parent_id="item-b", actor="owner", what="moved")
    ledger.patch("task-x", parent_id=ledger.DROP, actor="owner")
    assert "parent_id" not in ledger.get_entry("task-x")
    moves = [e["ev"]["changed"]["parent_id"] for e in _events_of("task-x") if e["kind"] == "update"]
    assert moves == [[None, long_item], [long_item, "item-b"], ["item-b", None]]
    before = columns(ledger.DB_PATH)
    for kw, words in (({"parent_id": "task-a1"}, "not an item"), ({"parent_id": "task-x"}, "own item"),
                      ({"parent_id": ""}, "name the item"),
                      ({"fields": {"parent_id": "item-a"}}, "parent_id is refused"),
                      ({"meta": {"parent_id": "item-a"}}, "parent_id is refused"),
                      ({"meta": lambda m: {**m, "parent_id": "item-a"}}, "parent_id is refused"),
                      ({"fields": {"type": "item"}}, "only code makes a row an item"),
                      ({"rid": "item-a", "fields": {"type": "task"}}, "only code makes a row an item"),
                      ({"rid": "item-a", "fields": {"type": "task"}, "item_type": True}, "keeps its type"),
                      ({"rid": "task-a1", "fields": {"type": "item"}, "item_type": True},
                       "never a part"),
                      ({"rid": "item-b", "parent_id": "item-a"}, "never a part"),
                      ({"parent_id": "item-a", "kind": "hold"}, "moves in an update write"),
                      ({"parent_id": "item-a", "meta": {"thread_brief": {}}, "quiet": "thread_brief",
                        "touch": False}, "moves in an update write")):
        rid = kw.pop("rid", "task-x")
        fields, meta = kw.pop("fields", None), kw.pop("meta", None)
        with pytest.raises(ValueError, match=words):
            ledger.patch(rid, fields, meta, actor="code:test", **kw)
    assert columns(ledger.DB_PATH) == before
    ledger.patch("item-b", {"type": "task"}, actor="code:items", item_type=True)
    assert ledger.get_entry("item-b")["type"] == "task"


def test_the_command_line_never_writes_structure(shaped, monkeypatch, capsys):
    before = columns(ledger.DB_PATH)
    for argv, words in (
            (("add", "--id", "item-c1", "--type", "item", "--description", "x"), "only code makes an item"),
            (("add", "--id", "task-c2", "--type", "task", "--set", "parent_id=item-a"), "--set parent_id"),
            (("update", "--id", "task-x", "--set", "parent_id=item-a"), "--set parent_id"),
            (("update", "--id", "task-x", "--set", "type=item"), "only code makes a row an item"),
            (("update", "--id", "item-b", "--set", "type=task"), "only code makes a row an item"),
            (("update", "--id", "item-b", "--status", "waiting"), "only code makes a row an item")):
        rc, out = _cli(monkeypatch, capsys, *argv)
        assert rc == 1 and words in out["error"], (argv, out)
    assert columns(ledger.DB_PATH) == before
    rc, out = _cli(monkeypatch, capsys, "types")
    assert "item" not in out["types"] and set(out["code_types"]) == {"item"}
    rc, out = _cli(monkeypatch, capsys, "add", "--id", "task-c3", "--type", "nonsense")
    assert rc == 1 and "item (" not in out["error"]


def test_a_stray_metadata_parent_id_never_shows_over_the_column(shaped):
    conn = sqlite3.connect(str(ledger.DB_PATH))
    conn.execute("UPDATE ledger SET metadata = ? WHERE id = 'task-x'",
                 (json.dumps({"parent_id": "item-a", "parent-id": "item-b"}),))
    conn.execute("UPDATE ledger SET metadata = ? WHERE id = 'task-a1'", (json.dumps({"parent_id": "item-b"}),))
    conn.commit()
    conn.close()
    assert "parent_id" not in ledger.get_entry("task-x")
    assert ledger.get_entry("task-a1")["parent_id"] == "item-a"
    assert ledger.parent_of(ledger.get_entry("task-x")) is None
    conn = ledger.guarded_connect(ledger.DB_PATH)
    ledger.normalize_rows(conn)
    conn.commit()
    conn.close()
    after = columns(ledger.DB_PATH)
    assert after["task-x"]["parent_id"] is None and after["task-a1"]["parent_id"] == "item-a"
    assert json.loads(after["task-x"]["metadata"]) == {}, "normalize drops it: never moves it in"


def test_the_read_helpers_are_cheap_and_read_the_column(shaped):
    assert ledger.is_item({"type": "item"}) and ledger.is_item(ledger.get_entry("item-a"))
    assert not ledger.is_item({"type": "task"}) and not ledger.is_item(None)
    assert [r["id"] for r in ledger.parts_of("item-a")] == ["task-a1"]
    assert ledger.parts_of("item-b") == [] and ledger.parts_of("") == []
    assert ledger.parent_of(ledger.get_entry("task-a1"))["id"] == "item-a"
    assert ledger.parent_of(ledger.get_entry("task-x")) is None
    conn = ledger.guarded_connect(ledger.DB_PATH, read_only=True)
    try:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM ledger WHERE id = 'task-a1'").fetchone()
        assert ledger.parent_of(row, conn=conn)["id"] == "item-a"
        plan = " ".join(str(tuple(r)) for r in conn.execute(
            "EXPLAIN QUERY PLAN SELECT * FROM ledger WHERE parent_id = ? ORDER BY id", ("item-a",)))
        assert "idx_ledger_parent" in plan
    finally:
        conn.close()
    old = _old_schema(Path(ledger.DB_PATH).with_name("old.db"))
    put(old, "task-o")
    old.commit()
    assert ledger.parts_of("task-o", conn=old) == [] and ledger.parent_of({"parent_id": None}) is None
    old.close()


def test_the_item_tree_plan_says_whether_the_column_is_there(led, monkeypatch):
    import item_tree
    conn = ledger.guarded_connect(ledger.DB_PATH, read_only=True)
    try:
        got = item_tree.plan(conn=conn, cases=[], today=date(2026, 11, 20))
    finally:
        conn.close()
    assert got["parts_column"]["column"] is False
    assert item_tree.parts_line(got["parts_column"]) == \
        "Parts column: not added yet (the next open of the database adds it)"
    ledger._get_db().close()
    conn = ledger.guarded_connect(ledger.DB_PATH, read_only=True)
    try:
        got = item_tree.plan(conn=conn, cases=[], today=date(2026, 11, 20))
    finally:
        conn.close()
    assert got["parts_column"] == {"column": True, "parts": 0, "items": 0, "broken": 0, "guards": 4, "of": 4}
    assert item_tree.parts_line(got["parts_column"]) == \
        "Parts column: added, 4 of 4 shape guards in place; rows under an item: 0; items: 0"

if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
