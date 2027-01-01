"""Every new ledger row comes in by one door, `ledger.lodge`
(preprocessor/ledger.py, "lodge: the one door a new row comes in by").

Pinned here, on a scratch ledger with a pinned clock and made-up data:
  1. Each creation path writes the same row it wrote before lodge took
     over: the CLI's `add` (with its end-on-add rule, the owner's earlier
     word, the plugin source rule and its refusals), `add_entry`, the four
     intake inserts in preprocess.py, a work case's new row (cases.py) and
     a kept-mail row (mail_privacy.py), each with the word on how it closes
     (`closes_on_derived`) where it declared none. Every column is
     compared, the metadata as the stored text.
  2. Each path records exactly one `add` event, with the actor, surface
     and verb its caller gives.
  3. A step a path leaves out is named in `skip` with a reason; an unknown
     step or a missing reason is refused. A caller's own connection keeps
     the row and its event in the caller's transaction.
  4. `add` reads the conversation id from the message when only the
     message id is given; intake and the case code never start a mail read
     for a row.
  5. `import-json` is gone.
  6. A work case opened, or given a row, in a project room's turn has its
     rows under the room's project, each linked once with one `project`
     event in the case's history, in the case's own transaction; outside
     a project room, or when the case is already under another project,
     nothing is placed; a failure to place never loses the case.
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

# preprocess.py makes its state dir at import: a sandbox first.
os.environ["EA_DIR"] = tempfile.mkdtemp(prefix="ea-test-lodge-")

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))

import cases  # noqa: E402
import closure  # noqa: E402
import ledger  # noqa: E402
import mail_privacy  # noqa: E402
import preprocess  # noqa: E402
import project_store  # noqa: E402

NOW = "2026-11-20T17:00:00Z"
CLOSED = "2026-11-18T15:00:00Z"
# A conversation the owner already decided in his own words, one per path
# that reads it (the 12-character tail keys intake's ids).
DECIDED = {n: f"ZZZZZZZZZZZZdecided-000{n}" for n in range(1, 6)}
SAID = 'On Nov 20 the user said: "Not joining. No response." No reply goes out.'


def _schema(path: Path) -> sqlite3.Connection:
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
    """A scratch ledger the owner's process opens, with one closed row per
    DECIDED conversation that the owner closed in his own words; the clock
    pinned; every row-written note and every mail read recorded."""
    import resident_io as rio
    state = tmp_path / "state"
    state.mkdir()
    path = state / "obligations-ledger.db"
    monkeypatch.setattr(ledger, "_now", lambda: NOW)
    monkeypatch.setattr(closure, "_now", lambda: NOW)
    monkeypatch.setattr(cases, "_now", lambda: NOW)
    conn = _schema(path)
    for n, conv in DECIDED.items():
        conn.execute("INSERT INTO ledger (id, type, status, description, conversation_id, "
                     "date_identified, last_action, notes, metadata, created_at, updated_at) "
                     "VALUES (?, 'task', 'open', 'Join the pilot', ?, ?, '', '', '{}', ?, ?)",
                     (f"old-{n}", conv, CLOSED, CLOSED, CLOSED))
        res = closure.settle(conn, f"old-{n}", signal="user_stated", actor="cli:chat",
                             note="He will not join.", evidence={"quote": "Not joining. No response."})
        assert res["action"] == "closed"
    conn.commit()
    conn.close()
    monkeypatch.setattr(ledger, "DB_PATH", path)
    monkeypatch.setattr(ledger, "_install_tree", lambda: tmp_path / "no-tree")
    monkeypatch.setattr(rio, "_owner_check", lambda: False)
    monkeypatch.setattr(ledger, "_is_owner", lambda: True)
    monkeypatch.setattr(ledger, "local_today", lambda: date(2026, 11, 20))
    monkeypatch.delenv("EA_RUN_ID", raising=False)
    monkeypatch.delenv("EA_PLUGIN_NAME", raising=False)
    monkeypatch.delenv("EA_ROOM_PROJECT", raising=False)
    written, reads = [], []
    monkeypatch.setattr(ledger, "_row_written", lambda rid, created: written.append((rid, created)))

    def derive(mid):
        reads.append(mid)
        return f"conv-of-{mid}"
    monkeypatch.setattr(ledger, "_derive_conversation_id", derive)
    monkeypatch.setattr(ledger, "_graph_cli", lambda *a: pytest.fail(f"a mail read: {a}"))
    return {"path": path, "written": written, "reads": reads}


def cli(monkeypatch, capsys, *argv) -> tuple[int, dict]:
    monkeypatch.setattr(sys, "argv", ["ledger.py", *argv])
    rc = ledger.main()
    out = capsys.readouterr().out.strip().splitlines()
    return rc, json.loads(out[-1]) if out else {}


def stored(rid: str, path: Path | None = None) -> dict:
    """The row as the table holds it: every column, metadata as text."""
    conn = sqlite3.connect(str(path or ledger.DB_PATH))
    conn.row_factory = sqlite3.Row
    try:
        r = conn.execute("SELECT * FROM ledger WHERE id = ?", (rid,)).fetchone()
        return dict(r) if r else {}
    finally:
        conn.close()


def adds(rid: str, path: Path | None = None) -> list[dict]:
    """The row's `add` events, oldest first, evidence parsed under "ev"."""
    conn = sqlite3.connect(str(path or ledger.DB_PATH))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute("SELECT * FROM ledger_events WHERE entry_id = ? AND kind = 'add' "
                            "ORDER BY seq", (rid,)).fetchall()
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()
    return [dict(dict(r), ev=json.loads(r["evidence"]) if r["evidence"] else {}) for r in rows]


def kinds(rid: str, path: Path | None = None) -> list[str]:
    conn = sqlite3.connect(str(path or ledger.DB_PATH))
    try:
        return [r[0] for r in conn.execute("SELECT kind FROM ledger_events WHERE entry_id = ? "
                                           "ORDER BY seq", (rid,))]
    finally:
        conn.close()


def row(**cols) -> dict:
    """A stored row: every column NULL (the table's defaults for status,
    email_archived and metadata) unless given."""
    base = {k: None for k in ("id", "type", "status", "description", "from_email", "from_name",
                              "source_message_id", "conversation_id", "date_identified", "deadline",
                              "follow_up_after", "snooze_until", "last_action", "notes", "priority",
                              "source", "metadata", "created_at", "updated_at", "closed_at",
                              "gmail_thread_id", "parent_id")}
    base.update(status="open", email_archived=0, metadata="{}", created_at=NOW, updated_at=NOW)
    base.update(cols)
    return base


# The word on how a row closes, derived where its writer declared none
# (ledger.DERIVED_CLOSES_ON), as lodge stores it on an otherwise empty row.
MANUAL = '{"closes_on_derived": "manual"}'
REPLY = '{"closes_on_derived": "reply"}'


def owner_said_meta(n: int, **meta) -> str:
    """The metadata text of a row the owner's word was carried to: sorted
    keys, as carry_owner_decisions writes it."""
    meta["owner_said"] = [{"row": f"old-{n}", "at": NOW[:10], "signal": "user_stated",
                           "said": "Not joining. No response.", "no_reply": True}]
    return json.dumps(meta, sort_keys=True, default=str)


# ── 1. the CLI's add ──────────────────────────────────────────────────

def test_add_writes_the_row_it_always_wrote(led, monkeypatch, capsys):
    rc, out = cli(monkeypatch, capsys, "add", "--id", "task-p1", "--type", "task",
                  "--description", "Book the lab tour", "--deadline", "2026-12-01",
                  "--from-email", "dana@example.org", "--from-name", "Dana Example",
                  "--source-message-id", "msg-p1", "--conversation-id", "conv-p1",
                  "--notes", "Room 2", "--priority", "high", "--last-action", "asked in chat",
                  "--follow-up-after", "2026-11-25", "--set", "color=blue", "snooze_until=2026-12-09",
                  "--closes-on", "manual", "--actor", "lane:chat", "--surface", "chat")
    assert rc == 0 and out["action"] == "added"
    assert stored("task-p1") == row(
        id="task-p1", type="task", description="Book the lab tour", from_email="dana@example.org",
        from_name="Dana Example", source_message_id="msg-p1", conversation_id="conv-p1",
        date_identified=NOW, deadline="2026-12-01", follow_up_after="2026-11-25",
        last_action="asked in chat", notes="Room 2", priority="high",
        metadata='{"color": "blue", "closes_on": "manual"}')
    assert led["written"] == [("task-p1", True)]
    (ev,) = adds("task-p1")
    assert (ev["actor"], ev["ev"]["verb"], ev["ev"]["surface"]) == ("lane:chat", "add", "chat")
    assert kinds("task-p1") == ["add"]


def test_add_keeps_its_end_on_add_rule(led, monkeypatch, capsys):
    # A chat row: the date its description names ends it.
    rc, out = cli(monkeypatch, capsys, "add", "--id", "chat-p2", "--type", "task",
                  "--description", "Review the run of show on Dec 3")
    assert rc == 0 and "Dec 3" in out["end"]
    assert stored("chat-p2") == row(
        id="chat-p2", type="task", description="Review the run of show on Dec 3",
        from_email="", from_name="", source_message_id="", conversation_id="",
        date_identified=NOW, last_action="", notes="",
        metadata='{"event_date": "2026-12-03", "event_date_from": "Dec 3", "closes_on_derived": "manual"}')
    # Work someone else does is stored as waiting.
    rc, out = cli(monkeypatch, capsys, "add", "--id", "chat-p3", "--type", "task",
                  "--description", "Reviewers to send comments on the draft", "--deadline", "2026-12-10")
    assert rc == 0 and out["type_changed"]["to"] == "waiting"
    assert stored("chat-p3")["type"] == "waiting" and stored("chat-p3")["metadata"] == MANUAL
    # No mail, no date: a warning, and the row as given.
    rc, out = cli(monkeypatch, capsys, "add", "--id", "chat-p4", "--type", "task",
                  "--description", "Think about the lab layout")
    assert rc == 0 and out["warning"].startswith("WARNING")
    assert stored("chat-p4")["metadata"] == MANUAL
    # A status that names a type.
    rc, out = cli(monkeypatch, capsys, "add", "--id", "task-p7", "--type", "task", "--status", "waiting",
                  "--description", "The quote from the vendor", "--conversation-id", "conv-p7")
    assert rc == 0 and (stored("task-p7")["type"], stored("task-p7")["status"]) == ("waiting", "open")
    # A closed row: no end, no note for Home.
    rc, out = cli(monkeypatch, capsys, "add", "--id", "chat-p8", "--type", "task", "--status", "completed",
                  "--description", "Done before it was logged")
    assert rc == 0 and "warning" not in out and stored("chat-p8")["status"] == "completed"
    assert [w for w in led["written"] if w[0] == "chat-p8"] == []


def test_add_carries_the_owners_earlier_word(led, monkeypatch, capsys):
    rc, _ = cli(monkeypatch, capsys, "add", "--id", "task-p5", "--type", "follow_up",
                "--description", "Follow up on the pilot", "--conversation-id", DECIDED[1],
                "--notes", "Pat asked again.", "--actor", "lane:chat")
    assert rc == 0
    assert stored("task-p5") == row(
        id="task-p5", type="follow_up", description="Follow up on the pilot", from_email="",
        from_name="", source_message_id="", conversation_id=DECIDED[1], date_identified=NOW,
        last_action="", notes=f"{SAID} Pat asked again.",
        metadata=owner_said_meta(1, closes_on_derived="reply"))
    assert kinds("task-p5") == ["add", "update"]


def test_add_tags_a_row_only_with_the_running_plugins_own_source(led, monkeypatch, capsys):
    rc, out = cli(monkeypatch, capsys, "add", "--id", "hp-1", "--type", "watch_item",
                  "--description", "Harbor permit", "--set", "source=plugin:harbor")
    assert rc == 1 and "is refused" in out["error"] and stored("hp-1") == {}
    monkeypatch.setenv("EA_PLUGIN_NAME", "harbor")
    rc, out = cli(monkeypatch, capsys, "add", "--id", "hp-1", "--type", "watch_item",
                  "--description", "Harbor permit", "--set", "source=plugin:harbor")
    assert rc == 0
    assert stored("hp-1") == row(id="hp-1", type="watch_item", description="Harbor permit",
                                 from_email="", from_name="", source_message_id="",
                                 conversation_id="", date_identified=NOW, last_action="", notes="",
                                 source="plugin:harbor", metadata=MANUAL)
    assert led["written"] == []                  # a plugin's row is no core row
    rc, out = cli(monkeypatch, capsys, "add", "--id", "hp-2", "--type", "task",
                  "--description", "Other plugin", "--set", "source=plugin:other")
    assert rc == 1 and "is refused" in out["error"] and stored("hp-2") == {}


def test_add_refuses_what_it_always_refused(led, monkeypatch, capsys):
    rc, out = cli(monkeypatch, capsys, "add", "--id", "old-1", "--type", "task", "--description", "x")
    assert rc == 1 and out == {"error": "Entry already exists: old-1", "hint": "Use 'update' to modify"}
    rc, out = cli(monkeypatch, capsys, "add", "--id", "task-r1", "--type", "task", "--description", "x",
                  "--set", "close_claim=yes")
    assert rc == 1 and out["error"].startswith("--set close_claim is refused")
    rc, out = cli(monkeypatch, capsys, "add", "--id", "task-r2", "--type", "chore", "--description", "x")
    assert rc == 1 and out["error"].startswith("unknown type 'chore'")
    rc, out = cli(monkeypatch, capsys, "add", "--id", "task-r3", "--type", "task", "--status", "later",
                  "--description", "x")
    assert rc == 1 and out["error"].startswith("unknown status 'later'")
    rc, out = cli(monkeypatch, capsys, "add", "--id", "task-r4", "--type", "task", "--description", "x",
                  "--project", "no-such-project")
    assert rc == 1 and out["error"].startswith("--project no-such-project: no project")
    assert all(stored(r) == {} for r in ("task-r1", "task-r2", "task-r3", "task-r4"))
    assert all(adds(r) == [] for r in ("task-r1", "task-r2", "task-r3", "task-r4"))


def test_add_reads_the_conversation_id_from_the_message(led, monkeypatch, capsys):
    """Rule 7a: given only the message id, `add` reads the thread's id, so
    evidence on the thread can close the row."""
    rc, _ = cli(monkeypatch, capsys, "add", "--id", "task-c1", "--type", "task",
                "--description", "Sign the form", "--source-message-id", "msg-c1", "--deadline", "2026-12-01")
    assert rc == 0 and led["reads"] == ["msg-c1"]
    assert stored("task-c1")["conversation_id"] == "conv-of-msg-c1"
    rc, _ = cli(monkeypatch, capsys, "add", "--id", "task-c2", "--type", "task", "--description", "Sign",
                "--source-message-id", "msg-c2", "--conversation-id", "conv-c2", "--deadline", "2026-12-01")
    rc, _ = cli(monkeypatch, capsys, "add", "--id", "task-c3", "--type", "task", "--description", "Sign",
                "--source-message-id", "gm-c3", "--gmail-thread-id", "gt-c3", "--deadline", "2026-12-01")
    assert led["reads"] == ["msg-c1"]           # a thread id given, or a Gmail thread: no read
    assert stored("task-c3")["conversation_id"] == ""


def test_import_json_is_gone(led, monkeypatch, capsys, tmp_path):
    legacy = tmp_path / "legacy.json"
    legacy.write_text(json.dumps([{"id": "task-old1", "type": "task", "description": "Old one"}]))
    monkeypatch.setattr(sys, "argv", ["ledger.py", "import-json", str(legacy)])
    with pytest.raises(SystemExit):
        ledger.main()
    assert stored("task-old1") == {} and not hasattr(ledger, "cmd_import_json")


# ── 2. add_entry ──────────────────────────────────────────────────────

def test_add_entry_writes_the_row_it_always_wrote(led):
    assert ledger.add_entry("priority-a1", "priority_alert", "Priority email: Parking",
                            from_email="pat@example.org", from_name="Pat Example",
                            source_message_id="msg-a1", notes="Flags: VIP.", priority="high",
                            actor="detector:priority")
    assert stored("priority-a1") == row(
        id="priority-a1", type="response_needed", description="Priority email: Parking",
        from_email="pat@example.org", from_name="Pat Example", source_message_id="msg-a1",
        conversation_id="conv-of-msg-a1", date_identified=NOW,
        last_action="Auto-added by response_needed check", notes="Flags: VIP.", priority="high",
        metadata=REPLY)
    assert led["reads"] == ["msg-a1"] and led["written"] == []
    (ev,) = adds("priority-a1")
    assert (ev["actor"], ev["ev"]["verb"]) == ("detector:priority", "add_entry")
    assert ledger.add_entry("priority-a1", "response_needed", "again") is False
    assert len(adds("priority-a1")) == 1
    with pytest.raises(ValueError):
        ledger.add_entry("priority-a2", "chore", "x")
    assert stored("priority-a2") == {}


def test_add_entry_carries_the_owners_word_and_keeps_its_metadata(led):
    assert ledger.add_entry("kept-a3", "deadline", "Manuscript decision", from_email="desk@example.org",
                            source_message_id="msg-a3", conversation_id=DECIDED[2], notes="Kept.",
                            deadline="2026-12-04", metadata={"kept_from_frontier": "listed", "z": 1})
    assert led["reads"] == []
    assert stored("kept-a3") == row(
        id="kept-a3", type="deadline", description="Manuscript decision", from_email="desk@example.org",
        from_name="", source_message_id="msg-a3", conversation_id=DECIDED[2], date_identified=NOW,
        deadline="2026-12-04", last_action="Auto-added by deadline check", notes=f"{SAID} Kept.",
        metadata=owner_said_meta(2, kept_from_frontier="listed", z=1, closes_on_derived="manual"))
    assert kinds("kept-a3") == ["add", "update"]
    # A task with no mail, as a library caller wrote it: no end-on-add.
    assert ledger.add_entry("chat-a4", "task", "Reviewers to send comments on Dec 3")
    assert stored("chat-a4")["type"] == "task" and stored("chat-a4")["metadata"] == MANUAL
    assert adds("chat-a4")[0]["actor"] == "unknown"


# ── 3. intake's inserts (preprocess.update_ledger_from_analysis) ──────

def test_intake_writes_the_rows_it_always_wrote(led):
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
        {"message_id": "msg-r4", "conversation_id": DECIDED[3], "subject": "Pilot, again",
         "from": "pat@example.org", "body_preview": "Yes or no?"},
        {"message_id": "msg-r5", "conversation_id": "", "subject": "No thread id",
         "from": "lee@example.org", "body_preview": "Hello"},
    ]
    sched = [{"message_id": "msg-s1", "conversation_id": DECIDED[4], "subject": "Coffee next week",
              "from": "kim@example.org", "body_preview": "Tuesday?"}]
    dropped = [{"message_id": "msg-t1", "conversation_id": DECIDED[5],
                "subject": "Reviewers to send the grant report", "from": "lee@example.org",
                "body_preview": "Any news?", "category": "grant_action"}]
    travel = [{"receipt_count": 3, "receipt_message_ids": ["m1", "m2", "m3"],
               "related_travel_events": [{"subject": "Trip", "start": "2026-11-01"}]}]
    preprocess.update_ledger_from_analysis([], dropped, travel, needs_response=needs,
                                           scheduling_requests=sched)
    assert stored("response-conv-r1-0001") == row(
        id="response-conv-r1-0001", type="response_needed", description="Needs response: Parking pass",
        from_email="pat@example.org", source_message_id="msg-r1",
        conversation_id="AAAAAAAAAAAAconv-r1-0001", date_identified=NOW, last_action="",
        notes="Can you sign?", metadata=REPLY)
    assert stored("deadline-conv-r2-0002") == row(
        id="deadline-conv-r2-0002", type="deadline", description="Due 2026-12-05: Seminar vote",
        from_email="office@example.org", source_message_id="msg-r2",
        conversation_id="AAAAAAAAAAAAconv-r2-0002", date_identified=NOW, deadline="2026-12-05",
        last_action="", notes="Vote by Dec 5.", metadata='{"closes_on": "lapse"}')
    # Intake keeps the type the mail record gives (no end-on-add).
    r3 = stored("task-conv-r3-0003")
    assert (r3["type"], r3["description"], r3["notes"]) == \
        ("task", "Task: Reviewers to send comments", "FYI Ask: Integrate them.")
    assert r3["metadata"] == MANUAL
    assert stored("response-decided-0003") == row(
        id="response-decided-0003", type="response_needed", description="Needs response: Pilot, again",
        from_email="pat@example.org", source_message_id="msg-r4", conversation_id=DECIDED[3],
        date_identified=NOW, last_action="", notes=f"{SAID} Yes or no?",
        metadata=owner_said_meta(3, closes_on_derived="reply"))
    assert stored("response-msg-r5") == row(
        id="response-msg-r5", type="response_needed", description="Needs response: No thread id",
        from_email="lee@example.org", source_message_id="msg-r5", conversation_id="",
        date_identified=NOW, last_action="", notes="Hello", metadata=REPLY)
    # The scheduling and dropped-thread rows never carried his word.
    assert stored("sched-decided-0004") == row(
        id="sched-decided-0004", type="scheduling", description="Scheduling request: Coffee next week",
        from_email="kim@example.org", source_message_id="msg-s1", conversation_id=DECIDED[4],
        date_identified=NOW, last_action="", notes="Tuesday?", metadata=REPLY)
    assert stored("thread-decided-0005") == row(
        id="thread-decided-0005", type="task", description="Dropped thread: Reviewers to send the grant report",
        from_email="lee@example.org", source_message_id="msg-t1", conversation_id=DECIDED[5],
        date_identified=NOW, last_action="", notes="Any news?", metadata=REPLY)
    assert stored("travel-3") == row(
        id="travel-3", type="reimbursement", description="Unreimbursed travel: 3 receipts found",
        date_identified=NOW, notes=json.dumps(travel[0]["related_travel_events"]),
        metadata=json.dumps({"receipt_message_ids": ["m1", "m2", "m3"], "closes_on_derived": "manual"}))
    made = ["response-conv-r1-0001", "deadline-conv-r2-0002", "task-conv-r3-0003",
            "response-decided-0003", "response-msg-r5", "sched-decided-0004", "thread-decided-0005",
            "travel-3"]
    assert led["reads"] == [] and led["written"] == []      # no mail read, no note for Home
    actors = {rid: [(e["actor"], e["ev"]["verb"]) for e in adds(rid)] for rid in made}
    assert actors == {
        "response-conv-r1-0001": [("detector:needs-reply", "intake")],
        "deadline-conv-r2-0002": [("detector:needs-reply", "intake")],
        "task-conv-r3-0003": [("detector:needs-reply", "intake")],
        "response-decided-0003": [("detector:needs-reply", "intake")],
        "response-msg-r5": [("detector:needs-reply", "intake")],
        "sched-decided-0004": [("detector:scheduling", "intake")],
        "thread-decided-0005": [("detector:dropped-thread", "intake")],
        "travel-3": [("detector:travel", "intake")]}
    # A second run adds nothing and records nothing.
    preprocess.update_ledger_from_analysis([], dropped, travel, needs_response=needs,
                                           scheduling_requests=sched)
    assert all(len(adds(rid)) == 1 for rid in made)


def test_a_reply_after_the_close_brings_the_thread_back_once(led):
    """A new message on a finished thread reopens its row, unless an
    unfinished row is on the thread already."""
    def item(n, conv):
        return {"message_id": n, "conversation_id": conv, "subject": "Seminar", "from": "pat@example.org",
                "received": "2099-01-01T00:00:00Z", "body_preview": "Did you book it?"}
    convs = ["AAAAAAAAAAAAconv-z1-0001", "AAAAAAAAAAAAconv-z2-0002"]
    rows = [f"response-{c[-12:]}" for c in convs]
    preprocess.update_ledger_from_analysis([], [], [], needs_response=[item(f"old-{c}", c) for c in convs])
    db = ledger._get_db()
    db.execute("UPDATE ledger SET status = 'completed', closed_at = '2026-11-01T00:00:00Z'")
    db.commit()
    db.close()
    ledger.add_entry("mine-z2", "task", "Book the seminar", conversation_id=convs[1])
    new = [item(f"new-{c}", c) for c in convs]
    kept = preprocess.suppress_closed_conversations(new, "needs_response")
    assert [i["message_id"] for i in kept] == [i["message_id"] for i in new]
    preprocess.update_ledger_from_analysis([], [], [], needs_response=kept)
    assert [stored(r)["status"] for r in rows] == ["open", "completed"]
    assert stored(rows[0])["source_message_id"] == f"new-{convs[0]}"


def test_the_daily_run_has_no_filter_by_closed_thread():
    import inspect
    assert "get_closed_conversation_ids" not in inspect.getsource(preprocess.run_full_daily)


def test_the_scheduling_and_priority_detectors_name_themselves(led, monkeypatch):
    monkeypatch.setattr(preprocess._ledger_mod, "get_all_source_message_ids", lambda: set())
    new = preprocess.register_new_scheduling_requests([
        {"message_id": "XXmsg-sch-0001", "subject": "Lab visit", "from": "kim@example.org",
         "from_name": "Kim Example", "body_preview": "Any time Tuesday?", "kind": "request"}])
    rid = new[0]["row_id"]
    assert rid == "sched-msg-sch-0001"
    r = stored(rid)
    assert (r["type"], r["conversation_id"], r["last_action"], r["notes"]) == \
        ("scheduling", "conv-of-XXmsg-sch-0001", "Auto-added by scheduling check", "Any time Tuesday?")
    assert [(e["actor"], e["ev"]["verb"]) for e in adds(rid)] == [("detector:scheduling", "add_entry")]


# ── 4. a work case's new row (cases._new_row) ─────────────────────────

def _case_conn(path: Path) -> sqlite3.Connection:
    conn = _schema(path)
    cases.ensure_schema(conn)
    return conn


def test_a_case_row_is_the_row_it_always_was(led, tmp_path):
    path = tmp_path / "cases.db"
    conn = _case_conn(path)
    cid = cases.ensure_case(conn, "letter", "Pat Example", "pat@example.org", actor="cli:chat")
    case_row = conn.execute("SELECT * FROM cases WHERE id = ?", (cid,)).fetchone()
    lid = cases._new_row(conn, case_row, "Graduate School of Example", "2026-12-15",
                         conversation_id=DECIDED[1], message_id="msg-c1", sender="lor@service.example",
                         actor="cli:chat")
    bare = cases._new_row(conn, case_row, "Example Institute", "", actor="cli:chat")
    conn.commit()
    conn.close()
    assert lid.startswith("letter-") and bare.startswith("letter-") and lid != bare
    head = cases._kind_of("letter").head("Pat Example")
    # No owner's word carried, no end-on-add, no mail read, no note for Home.
    assert stored(lid, path) == row(
        id=lid, type="task", description=f"{head}: Graduate School of Example",
        from_email="lor@service.example", source_message_id="msg-c1", conversation_id=DECIDED[1],
        date_identified=NOW, deadline="2026-12-15", last_action="", notes="", metadata=MANUAL)
    assert stored(bare, path) == row(
        id=bare, type="task", description=f"{head}: Example Institute", date_identified=NOW,
        last_action="", notes="", metadata=MANUAL)
    assert led["reads"] == [] and led["written"] == []
    assert [(e["actor"], e["ev"]["verb"]) for e in adds(lid, path)] == [("cli:chat", "case")]
    assert [(e["actor"], e["ev"]["verb"]) for e in adds(bare, path)] == [("cli:chat", "case")]


def test_a_case_row_stays_in_the_cases_transaction(led, tmp_path):
    path = tmp_path / "cases.db"
    conn = _case_conn(path)
    cid = cases.ensure_case(conn, "letter", "Pat Example", "pat@example.org")
    conn.commit()
    pid = cases.add_part(conn, cid, "Example Institute", "2026-12-15")
    lid = conn.execute("SELECT ledger_id FROM case_parts WHERE id = ?", (pid,)).fetchone()[0]
    assert stored(lid, path) == {}                 # nothing committed under the case's feet
    conn.rollback()
    conn.close()
    assert stored(lid, path) == {} and adds(lid, path) == []
    conn = _case_conn(path)
    pid = cases.add_part(conn, cid, "Example Institute", "2026-12-15", actor="cli:owner")
    conn.commit()
    lid = conn.execute("SELECT ledger_id FROM case_parts WHERE id = ?", (pid,)).fetchone()[0]
    conn.close()
    r = stored(lid, path)
    assert r["type"] == "task" and json.loads(r["metadata"])["closes_on"] == "submission"
    assert [e["actor"] for e in adds(lid, path)] == ["cli:owner"]


# ── 4b. a work case in a project room ─────────────────────────────────

ROOM = "tern-geo"
OTHER = "orca-bid"


def with_projects(path: Path | None = None) -> None:
    """The project store's tables, with the room's project and one more."""
    conn = sqlite3.connect(str(path or ledger.DB_PATH))
    try:
        project_store.ensure_schema(conn)
        for pid, name in ((ROOM, "Tern voyages: multi-sensor mapping"), (OTHER, "Orca survey bid")):
            conn.execute("INSERT INTO projects (id, name, domain, status, aliases, created_at, "
                         "updated_at) VALUES (?, ?, 'research', 'active', '', ?, ?)",
                         (pid, name, NOW, NOW))
        conn.commit()
    finally:
        conn.close()


def case_cli(monkeypatch, capsys, *argv) -> dict:
    rc = cases.main(list(argv))
    out = json.loads(capsys.readouterr().out)
    assert rc == 0, out
    return out


def links(path: Path | None = None) -> list[tuple]:
    """Every (ledger id, project) link and loose mark."""
    conn = sqlite3.connect(str(path or ledger.DB_PATH))
    try:
        got = [tuple(r) for r in conn.execute("SELECT ledger_id, project_id FROM project_ledger "
                                              "ORDER BY ledger_id, project_id")]
        return got + [(r[0], "none") for r in conn.execute("SELECT ledger_id FROM loose_ledger")]
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()


def case_rows(cid: str) -> list[str]:
    conn = sqlite3.connect(str(ledger.DB_PATH))
    try:
        return [r[0] for r in conn.execute("SELECT ledger_id FROM case_parts WHERE case_id = ?",
                                           (cid,))]
    finally:
        conn.close()


def placed_events(cid: str) -> list[tuple]:
    conn = sqlite3.connect(str(ledger.DB_PATH))
    try:
        return [(r[0], json.loads(r[1])) for r in conn.execute(
            "SELECT actor, evidence FROM case_events WHERE case_id = ? AND kind = 'project' "
            "ORDER BY seq", (cid,))]
    finally:
        conn.close()


def unplaced_row(rid: str, description: str) -> None:
    """A mail row the intake wrote, under no project."""
    ledger.lodge({"id": rid, "type": "response_needed", "description": description,
                  "source_message_id": f"msg-{rid}", "conversation_id": f"conv-{rid}"},
                 by="detector:mail", verb="test", skip=dict(ledger.INTAKE_SKIPS))


def test_a_case_opened_outside_a_project_room_goes_under_no_project(led, monkeypatch, capsys):
    with_projects()
    out = case_cli(monkeypatch, capsys, "open", "--kind", "letter", "--who", "Pat Example",
                   "--part", "Example Institute", "--due", "2026-12-15")
    (lid,) = case_rows(out["case"])
    assert stored(lid)["status"] == "open"
    assert links() == [] and placed_events(out["case"]) == []


def test_a_case_opened_in_a_project_room_has_its_rows_under_the_rooms_project(led, monkeypatch, capsys):
    with_projects()
    monkeypatch.setenv("EA_ROOM_PROJECT", ROOM)
    out = case_cli(monkeypatch, capsys, "open", "--kind", "letter", "--who", "Pat Example",
                   "--part", "Example Institute", "--due", "2026-12-15")
    cid = out["case"]
    (lid,) = case_rows(cid)
    assert links() == [(lid, ROOM)]
    assert placed_events(cid) == [("cli:owner", {"project": ROOM, "ledger_id": lid})]
    assert [(e["actor"], e["ev"]["verb"]) for e in adds(lid)] == [("cli:owner", "case")]
    # The same part again links nothing twice; a new part's row goes there too.
    case_cli(monkeypatch, capsys, "add-part", "--case", cid, "--name", "Example Institute")
    assert links() == [(lid, ROOM)] and len(placed_events(cid)) == 1
    case_cli(monkeypatch, capsys, "add-part", "--case", cid, "--name", "Second Example College")
    (lid2,) = set(case_rows(cid)) - {lid}
    assert links() == sorted([(lid, ROOM), (lid2, ROOM)])
    assert [ev["ledger_id"] for _a, ev in placed_events(cid)] == [lid, lid2]


def test_a_mail_row_the_room_opens_a_case_from_goes_under_the_room(led, monkeypatch, capsys):
    with_projects()
    unplaced_row("priority-form-1", "Direct deposit form to sign")
    monkeypatch.setenv("EA_ROOM_PROJECT", ROOM)
    out = case_cli(monkeypatch, capsys, "open", "--kind", "form", "--who", "Payroll office",
                   "--ledger-id", "priority-form-1")
    assert case_rows(out["case"]) == ["priority-form-1"]
    assert links() == [("priority-form-1", ROOM)]
    assert placed_events(out["case"]) == [("cli:owner", {"project": ROOM, "ledger_id": "priority-form-1"})]


def test_a_case_already_under_another_project_keeps_its_place(led, monkeypatch, capsys):
    with_projects()
    unplaced_row("priority-form-2", "Direct deposit form to sign")
    conn = sqlite3.connect(str(ledger.DB_PATH))
    project_store.link_ledger(conn, OTHER, "priority-form-2")
    conn.commit()
    conn.close()
    monkeypatch.setenv("EA_ROOM_PROJECT", ROOM)
    out = case_cli(monkeypatch, capsys, "open", "--kind", "form", "--who", "Payroll office",
                   "--ledger-id", "priority-form-2")
    cid = out["case"]
    case_cli(monkeypatch, capsys, "add-part", "--case", cid, "--name", "Tax withholding form")
    (new,) = set(case_rows(cid)) - {"priority-form-2"}
    assert stored(new)["status"] == "open"
    assert links() == [("priority-form-2", OTHER)] and placed_events(cid) == []


def test_a_failure_to_place_never_loses_the_case(led, monkeypatch, capsys):
    with_projects()
    monkeypatch.setenv("EA_ROOM_PROJECT", ROOM)

    def broken(*a, **k):
        raise sqlite3.OperationalError("the project store is locked")
    monkeypatch.setattr(project_store, "room_link", broken)
    out = case_cli(monkeypatch, capsys, "open", "--kind", "letter", "--who", "Pat Example",
                   "--part", "Example Institute", "--due", "2026-12-15")
    (lid,) = case_rows(out["case"])
    assert stored(lid)["deadline"] == "2026-12-15" and len(adds(lid)) == 1
    conn = cases.connect()
    try:
        assert cases.case(conn, out["case"])["decision"] == "accepted"
    finally:
        conn.close()
    assert links() == [] and placed_events(out["case"]) == []


def test_a_case_in_a_room_with_no_project_store_is_written_as_before(led, monkeypatch, capsys):
    monkeypatch.setenv("EA_ROOM_PROJECT", ROOM)
    out = case_cli(monkeypatch, capsys, "open", "--kind", "letter", "--who", "Pat Example",
                   "--part", "Example Institute")
    (lid,) = case_rows(out["case"])
    assert stored(lid)["status"] == "open"
    assert links() == [] and placed_events(out["case"]) == []


# ── 5. a kept-mail row (mail_privacy.sync_kept_rows) ──────────────────

def _kept_rec(conv: str, *, deadline: str = "2026-11-24") -> dict:
    return {"key": "k1", "id": "msg-k1", "conversation_id": conv, "received": "2026-11-19T12:00:00Z",
            "from": "notices@journal.example.org", "subject": "Manuscript JRNL-0001 decision",
            "status": "ok", "keep_from_anthropic": "never-send domain journal.example.org",
            "result": {"state": "todo", "needs_reply": True, "ask": "Submit it.", "deadline": deadline,
                       "deadline_text": "", "scheduling": "none", "summary": "The editor asks for it."}}


def test_a_kept_row_is_the_row_it_always_was(led):
    rec = _kept_rec(DECIDED[2])
    index = {"by_key": {"k1": rec}, "by_id": {"msg-k1": rec}, "by_conv": {DECIDED[2]: [rec]}}
    out = mail_privacy.sync_kept_rows(now=datetime(2026, 11, 20, 17, 0, tzinfo=timezone.utc),
                                      index=index, rows=[], user={"owner@example.edu"})
    assert out["created"] == ["kept-decided-0002"] and out["errors"] == []
    fields = mail_privacy.kept_row_fields(rec)
    assert stored("kept-decided-0002") == row(
        id="kept-decided-0002", type="deadline", description="Manuscript JRNL-0001 decision",
        from_email="notices@journal.example.org", from_name="", source_message_id="msg-k1",
        conversation_id=DECIDED[2], date_identified=NOW, deadline="2026-11-24",
        last_action="Auto-added by deadline check", notes=f"{SAID} {fields['notes']}",
        metadata=owner_said_meta(2, **fields["metadata"], closes_on_derived="manual"))
    assert led["reads"] == [] and led["written"] == []
    assert [(e["actor"], e["ev"]["verb"]) for e in adds("kept-decided-0002")] == \
        [("detector:kept-mail", "kept")]
    assert kinds("kept-decided-0002") == ["add", "update"]


# ── 6. lodge itself ───────────────────────────────────────────────────

def test_lodge_names_every_step_it_leaves_out(led):
    with pytest.raises(ValueError, match="no lodge step"):
        ledger.lodge({"id": "task-l1", "type": "task"}, by="code:test", skip={"typecheck": "no"})
    with pytest.raises(ValueError, match="reason"):
        ledger.lodge({"id": "task-l1", "type": "task"}, by="code:test", skip={"placement": " "})
    assert stored("task-l1") == {}
    out = ledger.lodge({"id": "task-l1", "type": "task", "description": "Order tubes",
                        "conversation_id": "conv-l1"}, by="code:test", surface="home", verb="test",
                       skip={"row_written": "a test"})
    assert out["added"] is True and out["entry"]["id"] == "task-l1"
    assert led["written"] == []
    (ev,) = adds("task-l1")
    assert (ev["actor"], ev["ev"]["surface"], ev["ev"]["verb"]) == ("code:test", "home", "test")
    assert ledger.lodge({"id": "task-l1", "type": "task"}, by="code:test") == \
        {"added": False, "exists": True, "id": "task-l1"}
    assert len(adds("task-l1")) == 1


def test_lodge_with_the_callers_connection_commits_nothing(led, monkeypatch):
    with_projects()
    monkeypatch.setenv("EA_ROOM_PROJECT", ROOM)
    conn = sqlite3.connect(str(ledger.DB_PATH))
    out = ledger.lodge({"id": "task-l2", "type": "task", "description": "In a transaction"},
                       by="code:test", conn=conn, skip={"row_written": "a test"})
    assert out["added"] is True and out["project"] == {"linked": ROOM, "by": "room"}
    assert stored("task-l2") == {} and adds("task-l2") == [] and links() == []
    conn.rollback()
    conn.close()
    assert stored("task-l2") == {} and adds("task-l2") == [] and links() == []
    conn = sqlite3.connect(str(ledger.DB_PATH))
    out = ledger.lodge({"id": "task-l3", "type": "task", "description": "Given a project"},
                       by="code:test", conn=conn, project=OTHER, skip={"row_written": "a test"})
    assert out["project"] == {"linked": OTHER, "by": "--project"} and links() == []
    conn.commit()
    conn.close()
    assert links() == [("task-l3", OTHER)] and len(adds("task-l3")) == 1


def test_a_placement_that_fails_in_the_callers_transaction_undoes_only_itself(led, monkeypatch):
    with_projects()
    monkeypatch.setenv("EA_ROOM_PROJECT", ROOM)

    def half_then_fail(conn, ledger_id, *a, **k):
        project_store.link_ledger(conn, ROOM, ledger_id)
        raise sqlite3.OperationalError("the project store is locked")
    monkeypatch.setattr(project_store, "room_link", half_then_fail)
    conn = sqlite3.connect(str(ledger.DB_PATH))
    out = ledger.lodge({"id": "task-l4", "type": "task", "description": "Kept"},
                       by="code:test", conn=conn, skip={"row_written": "a test"})
    assert out["added"] is True and out["project"]["skipped"].startswith("not placed")
    conn.commit()
    conn.close()
    assert stored("task-l4")["description"] == "Kept" and len(adds("task-l4")) == 1
    assert links() == []


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
