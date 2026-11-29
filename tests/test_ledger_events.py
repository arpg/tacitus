"""Every change to a ledger row leaves one event (preprocessor/ledger.py,
"the row's history"; closure.record_event).

Here, one family of write paths at a time on a scratch ledger: a new row
(`add`, add_entry, import-json), a field update (Later and Waiting on them
from Home, a reopen, a close by update, a no-op), the close family with
its archive flag, propose, confirm and reject, hold and unhold, a reply
noted, the library setters (a refresh stays quiet), the code's own writes
(resurrect, normalize, repair-ids), the bot's marks (carded, noted); each
with the right fields, actor and surface. An event that fails never fails
its row write, and an event lands in its row change's transaction. Every
reader of `ledger_events` keeps to the kinds it knows. Made-up data, a
pinned clock."""
from __future__ import annotations

import json
import sqlite3
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))

import closure  # noqa: E402
import ledger  # noqa: E402

NOW = "2026-11-20T17:00:00Z"
SINCE = "2026-11-17T09:00:00Z"


def _schema(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.executescript(ledger.SCHEMA)
    for m in ledger.MIGRATIONS:
        try:
            conn.execute(m)
        except sqlite3.OperationalError:
            pass
    return conn


@pytest.fixture
def led(tmp_path, monkeypatch):
    """A scratch ledger the owner's process opens, with an open reply row,
    an open task with a close proposal and a closed row; the clock pinned;
    no mail is archived (the archive answers yes)."""
    import resident_io as rio
    state = tmp_path / "state"
    state.mkdir()
    path = state / "obligations-ledger.db"
    conn = _schema(path)
    brief = {"messages": [{"id": "m-1", "received": SINCE, "from": "pat@example.org"}],
             "last_inbound": SINCE, "needs_reply": True, "subject": "Room for the seminar"}
    rows = [("response-e1", "response_needed", "open", "Needs response: Room for the seminar", "conv-e1",
             "m-1", None, {"thread_brief": brief}),
            ("task-e2", "task", "open", "Order the poster tubes", "conv-e2", "m-2", None,
             {"close_proposal": {"signal": "llm:reconcile", "signals": ["llm:reconcile"], "why": "looks ordered",
                                 "first_at": SINCE, "at": SINCE}}),
            ("task-e9", "task", "completed", "Done long ago", "", "", SINCE,
             {"closed_by": {"signal": "user_stated", "actor": "cli:owner", "tier": "decisive", "at": SINCE}})]
    for rid, typ, status, desc, conv, mid, closed, meta in rows:
        conn.execute("INSERT INTO ledger (id, type, status, description, conversation_id, source_message_id, "
                     "date_identified, closed_at, last_action, metadata, created_at, updated_at) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     (rid, typ, status, desc, conv, mid, SINCE, closed, "first seen", json.dumps(meta),
                      SINCE, SINCE))
    conn.commit()
    conn.close()
    monkeypatch.setattr(ledger, "DB_PATH", path)
    monkeypatch.setattr(ledger, "_install_tree", lambda: tmp_path / "no-tree")
    monkeypatch.setattr(rio, "_owner_check", lambda: False)
    monkeypatch.setattr(ledger, "_row_written", lambda rid, created: None)
    monkeypatch.setattr(ledger, "_now", lambda: NOW)
    monkeypatch.setattr(closure, "_now", lambda: NOW)
    monkeypatch.setattr(ledger, "local_today", lambda: date(2026, 11, 20))
    monkeypatch.setattr(ledger, "_archive_email", lambda mid: {"archived": True, "new_id": mid})
    monkeypatch.setattr(ledger, "_archive_conversation", lambda conv: {"archived": True})
    monkeypatch.delenv("EA_RUN_ID", raising=False)
    owner = {"is": True}
    monkeypatch.setattr(ledger, "_is_owner", lambda: owner["is"])
    return {"path": path, "owner": owner}


def cli(monkeypatch, capsys, *argv) -> tuple[int, dict]:
    monkeypatch.setattr(sys, "argv", ["ledger.py", *argv])
    rc = ledger.main()
    out = capsys.readouterr().out.strip().splitlines()
    return rc, json.loads(out[-1]) if out else {}


def events(rid: str = "", kind: str = "") -> list[dict]:
    conn = sqlite3.connect(str(ledger.DB_PATH))
    conn.row_factory = sqlite3.Row
    try:
        q, args = "SELECT * FROM ledger_events WHERE 1=1", []
        if rid:
            q, args = q + " AND entry_id = ?", args + [rid]
        if kind:
            q, args = q + " AND kind = ?", args + [kind]
        out = []
        for r in conn.execute(q + " ORDER BY seq", args):
            d = dict(r)
            d["ev"] = json.loads(d["evidence"]) if d["evidence"] else {}
            out.append(d)
        return out
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()


def row(rid: str) -> dict:
    return ledger.get_entry(rid)


# ── a new row ─────────────────────────────────────────────────────────

def test_add_records_the_new_rows_fields_and_its_text_as_lengths(led, monkeypatch, capsys):
    rc, out = cli(monkeypatch, capsys, "add", "--id", "task-n1", "--type", "task", "--description",
                  "Book the lab tour for the visiting class", "--deadline", "2026-12-01",
                  "--from-email", "dana@example.org", "--actor", "lane:chat", "--surface", "chat")
    assert rc == 0 and out["action"] == "added"
    (ev,) = events("task-n1")
    assert (ev["kind"], ev["actor"]) == ("add", "lane:chat")
    e = ev["ev"]
    assert e["changed"]["type"] == [None, "task"] and e["changed"]["status"] == [None, "open"]
    assert e["changed"]["deadline"] == [None, "2026-12-01"] and e["surface"] == "chat" and e["verb"] == "add"
    # text and the sender: the fact and a length, never the words twice
    assert e["text"]["description"]["len"] == [0, len("Book the lab tour for the visiting class")]
    assert "from_email" in e["text"] and "dana@example.org" not in ev["evidence"]
    assert "lab tour" not in ev["evidence"] and e["via"] == {"run": "cli", "owner": True}


def test_add_entry_and_import_record_an_add_with_the_callers_actor(led, tmp_path, monkeypatch, capsys):
    assert ledger.add_entry("response-n2", "response_needed", "Needs response: Parking pass",
                            conversation_id="conv-n2", actor="detector:needs-reply")
    (ev,) = events("response-n2")
    assert (ev["kind"], ev["actor"], ev["ev"]["verb"]) == ("add", "detector:needs-reply", "add_entry")
    assert ledger.add_entry("response-n3", "response_needed", "Needs response: Keys", conversation_id="c-3")
    assert events("response-n3")[0]["actor"] == "unknown"            # no guess when the caller names none
    legacy = tmp_path / "legacy.json"
    legacy.write_text(json.dumps([{"id": "task-old1", "type": "task", "description": "Old one"}]))
    rc, out = cli(monkeypatch, capsys, "import-json", str(legacy))
    assert rc == 0 and out["imported"] == 1
    (ev,) = events("task-old1")
    assert ev["kind"] == "add" and ev["ev"]["verb"] == "import-json"


# ── an update ─────────────────────────────────────────────────────────

def test_later_and_waiting_from_home_are_update_events_with_what_the_owner_did(led, monkeypatch, capsys):
    rc, _ = cli(monkeypatch, capsys, "update", "--id", "response-e1", "--status", "snoozed",
                "--snooze-until", "2026-12-01", "--last-action", "2026-11-20: snoozed until 2026-12-01 on Home",
                "--actor", "owner", "--surface", "home")
    assert rc == 0
    (ev,) = events("response-e1")
    assert (ev["kind"], ev["actor"]) == ("update", "owner")
    e = ev["ev"]
    assert e["what"] == "later" and e["surface"] == "home" and e["verb"] == "update"
    assert e["changed"]["status"] == ["open", "snoozed"] and e["changed"]["snooze_until"] == [None, "2026-12-01"]
    assert e["text"]["last_action"]["len"] == [len("first seen"), len("2026-11-20: snoozed until 2026-12-01 on Home")]
    assert "updated_at" not in e["changed"] and "snoozed until" not in ev["evidence"]
    cli(monkeypatch, capsys, "update", "--id", "task-e2", "--status", "waiting", "--follow-up-after",
        "2026-11-25", "--actor", "owner", "--surface", "home")
    (ev,) = events("task-e2")
    assert ev["ev"]["what"] == "waiting" and ev["ev"]["changed"]["type"] == ["task", "waiting"]
    assert ev["ev"]["changed"]["follow_up_after"] == [None, "2026-11-25"]


def test_an_update_that_changes_nothing_records_nothing_and_a_note_records_its_fact(led, monkeypatch, capsys):
    cli(monkeypatch, capsys, "update", "--id", "response-e1", "--last-action", "first seen")
    assert events("response-e1") == []
    cli(monkeypatch, capsys, "update", "--id", "response-e1", "--notes", "Ask about the projector too",
        "--priority", "high", "--set", "closes_on=reply")
    (ev,) = events("response-e1")
    assert ev["actor"] == "unknown" and "what" not in ev["ev"]
    assert ev["ev"]["changed"]["priority"] == [None, "high"] and ev["ev"]["changed"]["meta.closes_on"] == [None, "reply"]
    assert ev["ev"]["text"]["notes"]["len"] == [0, len("Ask about the projector too")]


def test_a_reopen_by_update_keeps_its_own_event_and_the_rest_goes_to_one_update(led, monkeypatch, capsys):
    cli(monkeypatch, capsys, "update", "--id", "task-e9", "--status", "open", "--last-action",
        "2026-11-20: reopened by the owner", "--actor", "web-chat", "--surface", "chat")
    reopen, upd = events("task-e9")
    assert reopen["kind"] == "reopen" and reopen["ev"]["surface"] == "chat"
    assert reopen["ev"]["caller"] == "web-chat"                      # the policy keeps its own actor
    assert upd["kind"] == "update" and upd["actor"] == "web-chat"
    assert "status" not in upd["ev"].get("changed", {}) and "meta.close_vetoes" not in upd["ev"].get("changed", {})
    assert "last_action" in upd["ev"]["text"]


def test_a_close_by_update_records_the_proposal_and_the_other_fields_once(led, monkeypatch, capsys):
    # A model lane's close by update is a proposal (closure.settle); an
    # owner process names its signal on `close` and is refused here.
    led["owner"]["is"] = False
    cli(monkeypatch, capsys, "update", "--id", "response-e1", "--status", "completed", "--last-action",
        "sent the room number", "--actor", "lane:chat", "--surface", "chat")
    kinds = [e["kind"] for e in events("response-e1")]
    assert kinds.count("propose") == 1 and kinds.count("update") >= 1
    prop = next(e for e in events("response-e1") if e["kind"] == "propose")
    assert prop["ev"]["surface"] == "chat" and prop["actor"] == "cli:cli"
    first = next(e for e in events("response-e1") if e["kind"] == "update")
    assert "status" not in first["ev"].get("changed", {})
    led["owner"]["is"] = True
    rc, out = cli(monkeypatch, capsys, "update", "--id", "response-e1", "--status", "completed")
    assert rc == 1 and "close --signal" in out["error"]


# ── close, propose, confirm, reject ───────────────────────────────────

def test_a_close_records_its_surface_and_the_archive_flag_it_sets(led, monkeypatch, capsys):
    rc, out = cli(monkeypatch, capsys, "close", "--id", "response-e1", "--user-said", "handled it",
                  "--actor", "owner", "--surface", "home")
    assert rc == 0 and out["action"] == "closed"
    close, archive = events("response-e1")
    assert close["kind"] == "close" and close["signal"] == "user_stated" and close["actor"] == "cli:owner"
    assert close["ev"]["quote"] == "handled it" and close["ev"]["surface"] == "home" and close["ev"]["caller"] == "owner"
    assert archive["kind"] == "update" and archive["actor"] == "code:archive"
    assert archive["ev"]["changed"] == {"email_archived": [0, 1]} and archive["ev"]["verb"] == "archive"


def test_propose_confirm_and_reject_keep_their_events_with_the_surface(led, monkeypatch, capsys):
    cli(monkeypatch, capsys, "propose", "--id", "response-e1", "--why", "a reply went out", "--surface", "chat")
    (prop,) = events("response-e1")
    assert prop["kind"] == "propose" and prop["ev"]["surface"] == "chat"
    cli(monkeypatch, capsys, "confirm", "--id", "task-e2", "--surface", "card", "--skip-archive")
    kinds = [(e["kind"], e["ev"].get("surface")) for e in events("task-e2")]
    assert ("confirm", "card") in kinds and ("close", "card") in kinds
    cli(monkeypatch, capsys, "reject", "--id", "response-e1", "--actor", "web-chat", "--surface", "home")
    rej = events("response-e1", "reject")[0]
    assert rej["actor"] == "web-chat" and rej["ev"]["surface"] == "home" and "caller" not in rej["ev"]


# ── hold and unhold ───────────────────────────────────────────────────

def test_hold_and_unhold_carry_where_the_owner_did_it(led, monkeypatch, capsys):
    cli(monkeypatch, capsys, "hold", "--id", "response-e1", "--actor", "web-chat", "--surface", "home")
    (hold,) = events("response-e1")
    assert (hold["kind"], hold["actor"], hold["ev"]["surface"]) == ("hold", "web-chat", "home")
    assert hold["ev"]["inbound"] == SINCE
    cli(monkeypatch, capsys, "unhold", "--id", "response-e1", "--why", "a note on Home", "--surface", "home")
    unhold = events("response-e1")[-1]
    assert (unhold["kind"], unhold["actor"], unhold["ev"]["surface"]) == ("unhold", "user", "home")


# ── a reply noted, the library setters ────────────────────────────────

def test_a_reply_noted_and_the_setters_record_and_a_refresh_stays_quiet(led, monkeypatch, capsys):
    rc, _ = cli(monkeypatch, capsys, "note-reply", "--id", "response-e1", "--outcome", "decision",
                "--note", "One room or two?", "--actor", "lane:briefing-backlog")
    assert rc == 0
    (ev,) = events("response-e1")
    assert (ev["kind"], ev["actor"], ev["ev"]["verb"]) == ("update", "lane:briefing-backlog", "note-reply")
    assert "meta.reply_queue" in ev["ev"]["text"] and "One room" not in ev["evidence"]
    assert ledger.set_metadata("response-e1", thread_brief={"subject": "Room", "last_inbound": NOW})
    assert ledger.set_metadata("response-e1", kept_received=NOW)
    assert len(events("response-e1")) == 1                              # a refresh is no work
    assert ledger.set_metadata("response-e1", sched_thread="conv-e1")
    assert events("response-e1")[-1]["ev"]["changed"] == {"meta.sched_thread": [None, "conv-e1"]}
    assert ledger.set_last_action("response-e1", "2026-11-20: the invite is staged", actor="code:sched")
    last = events("response-e1")[-1]
    assert last["actor"] == "code:sched" and last["ev"]["verb"] == "set_last_action"


def test_the_codes_own_writes_name_code_as_the_actor(led, monkeypatch, capsys):
    conn = sqlite3.connect(str(ledger.DB_PATH))
    conn.execute("UPDATE ledger SET status = 'snoozed', snooze_until = '2026-11-01' WHERE id = 'response-e1'")
    conn.execute("UPDATE ledger SET status = 'follow_up', follow_up_after = '2026-11-01' WHERE id = 'task-e2'")
    conn.execute("UPDATE ledger SET type = 'awaiting' WHERE id = 'task-e9'")
    conn.commit()
    conn.close()
    assert [r["id"] for r in ledger.resurrect_due_snoozed()] == ["response-e1"]
    (ev,) = events("response-e1")
    assert ev["actor"] == "code:resurrect" and ev["ev"]["changed"]["status"] == ["snoozed", "open"]
    assert [r["id"] for r in ledger.resurrect_due_follow_ups()] == ["task-e2"]
    assert events("task-e2")[-1]["actor"] == "code:resurrect"
    cli(monkeypatch, capsys, "normalize")                              # a dry run writes no event either
    assert events("task-e9") == []
    cli(monkeypatch, capsys, "normalize", "--apply")
    (norm,) = events("task-e9")
    assert norm["actor"] == "code:normalize" and norm["ev"]["changed"]["type"] == ["awaiting", "waiting"]


def test_a_dry_run_on_a_ledger_with_no_events_yet_rolls_back_whole(tmp_path, monkeypatch, capsys):
    path = tmp_path / "fresh.db"
    conn = _schema(path)
    conn.execute("INSERT INTO ledger (id, type, status, created_at, updated_at) "
                 "VALUES ('x1', 'awaiting', 'open', ?, ?)", (NOW, NOW))
    conn.commit()
    conn.close()
    monkeypatch.setattr(ledger, "_install_tree", lambda: tmp_path / "no-tree")
    monkeypatch.setattr(sys, "argv", ["ledger.py", "normalize", "--db", str(path)])
    ledger.main()
    capsys.readouterr()
    conn = sqlite3.connect(str(path))
    assert conn.execute("SELECT type FROM ledger").fetchone()[0] == "awaiting"
    assert conn.execute("SELECT name FROM sqlite_master WHERE name = 'ledger_events'").fetchone() is None
    conn.close()


def test_repair_ids_and_the_bots_marks_record_their_change(led, monkeypatch, capsys):
    conn = sqlite3.connect(str(ledger.DB_PATH))
    conn.execute("UPDATE ledger SET conversation_id = '' WHERE id = 'task-e2'")
    conn.commit()
    conn.close()
    monkeypatch.setattr(ledger, "_derive_conversation_id", lambda mid: "conv-fixed")
    monkeypatch.setattr(sys, "argv", ["ledger.py", "repair-ids"])
    ledger.main()
    capsys.readouterr()
    (ev,) = events("task-e2")
    assert ev["actor"] == "code:repair-ids" and ev["ev"]["changed"]["conversation_id"] == ["", "conv-fixed"]
    cli(monkeypatch, capsys, "proposals", "--mark-carded", "task-e2", "--actor", "code:close-card",
        "--surface", "card")
    carded = events("task-e2")[-1]
    assert carded["ev"]["verb"] == "carded" and carded["ev"]["surface"] == "card"
    assert "meta.close_proposal" in carded["ev"]["text"]


# ── a failed event never fails the write; one transaction ─────────────

def test_a_failing_event_never_fails_the_row_write(led, monkeypatch, capsys):
    def boom(*a, **k):
        raise RuntimeError("the events table is broken")
    whole = closure.ensure_schema
    monkeypatch.setattr(closure, "ensure_schema", boom)
    rc, out = cli(monkeypatch, capsys, "update", "--id", "response-e1", "--status", "snoozed",
                  "--snooze-until", "2026-12-01", "--actor", "owner")
    assert rc == 0 and out["entry"]["status"] == "snoozed" and row("response-e1")["snooze_until"] == "2026-12-01"
    rc, out = cli(monkeypatch, capsys, "hold", "--id", "task-e2")
    assert rc == 0 and out["ok"] and ledger.hold_of(row("task-e2"))
    assert events() == []                                              # no event, and the writes stand
    monkeypatch.setattr(closure, "ensure_schema", whole)
    monkeypatch.setattr(ledger, "row_changes", boom)
    assert ledger.set_last_action("task-e2", "still written")
    assert row("task-e2")["last_action"] == "still written"


def test_an_event_lands_in_its_row_changes_transaction(tmp_path):
    for fresh in (False, True):
        path = tmp_path / f"t{fresh}.db"
        conn = _schema(path)
        conn.execute("INSERT INTO ledger (id, type, status, created_at, updated_at) VALUES ('r1', 'task', 'open', ?, ?)",
                     (NOW, NOW))
        if not fresh:
            closure.ensure_schema(conn)
        conn.commit()
        conn.row_factory = sqlite3.Row
        before = ledger._read_row(conn, "r1")
        conn.execute("UPDATE ledger SET priority = 'high' WHERE id = 'r1'")
        assert ledger.record_change(conn, "r1", "update", before=before, after=ledger._read_row(conn, "r1"))
        assert conn.in_transaction                                     # nothing committed on the event's account
        conn.rollback()
        assert conn.execute("SELECT priority FROM ledger").fetchone()[0] is None
        has = conn.execute("SELECT name FROM sqlite_master WHERE name = 'ledger_events'").fetchone()
        assert (has is None) if fresh else conn.execute("SELECT COUNT(*) FROM ledger_events").fetchone()[0] == 0
        conn.close()


# ── every reader keeps to the kinds it knows ──────────────────────────

def _history_db(path: Path, *, extra: bool) -> Path:
    conn = _schema(path)
    for rid, status, conv, meta in (
            ("response-h1", "completed", "conv-h1", {"closed_by": {"signal": "user_stated", "tier": "decisive"}}),
            ("task-h2", "open", "conv-h2", {"close_proposal": {"signal": "llm:reconcile"}}),
            ("task-h3", "completed", "conv-h3", {"closed_by": {"signal": "user_archived", "tier": "decisive"}})):
        conn.execute("INSERT INTO ledger (id, type, status, description, conversation_id, metadata, "
                     "created_at, updated_at, closed_at) VALUES (?, 'task', ?, 'A made-up row', ?, ?, ?, ?, ?)",
                     (rid, status, conv, json.dumps(meta), "2026-10-01T09:00:00Z", NOW,
                      "2026-11-02T10:00:00Z" if status == "completed" else None))
    closure.ensure_schema(conn)
    known = [("2026-11-01T10:00:00Z", "task-h2", "propose", "proposal", "llm:reconcile", "lane", "", "looks done"),
             ("2026-11-02T10:00:00Z", "response-h1", "close", "decisive", "user_stated", "cli:owner",
              json.dumps({"quote": "done"}), "done, per the owner"),
             ("2026-11-02T10:00:00Z", "task-h3", "close", "decisive", "user_archived", "ledger_sync", "", "archived"),
             ("2026-11-03T10:00:00Z", "task-h3", "reopen", "", "user_archived", "user", "", "reopened"),
             ("2026-11-04T10:00:00Z", "task-h2", "reject", "proposal", "llm:reconcile", "user", "", "still open")]
    conn.executemany("INSERT INTO ledger_events (ts, entry_id, kind, tier, signal, actor, evidence, note) "
                     "VALUES (?,?,?,?,?,?,?,?)", known)
    if extra:
        unknown = [(f"2026-11-0{d}T11:00:00Z", rid, kind, "", sig, "owner",
                    json.dumps({"what": "later", "changed": {"status": ["open", "snoozed"]}, "of": "task-h2"}),
                    "task-h2 moved")
                   for d, rid, kind, sig in ((1, "task-h2", "update", "user_stated"), (2, "response-h1", "add", ""),
                                             (3, "task-h3", "frobnicate", "llm:reconcile"),
                                             (5, "response-h1", "update", ""), (5, "task-h3", "update", ""),
                                             (6, "task-h2", "update", "llm:reconcile"))]
        conn.executemany("INSERT INTO ledger_events (ts, entry_id, kind, tier, signal, actor, evidence, note) "
                         "VALUES (?,?,?,?,?,?,?,?)", unknown)
    conn.commit()
    conn.close()
    return path


def _reads(path: Path, ea: Path) -> dict:
    import briefing_review
    import closure_labels
    import closure_policy
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    now = datetime(2026, 11, 20, 17, 0, tzinfo=timezone.utc)
    try:
        led = briefing_review.read_ledger(["task-h2", "response-h1"], ["conv-h2"], conn=conn)
        out = {"report": closure.report(conn),
               "decisions": [vars(d) for d in closure_policy.decisions(conn, now=now, plugin_ids=set())],
               "renewals": closure_policy.renewal_backtest(conn, since="2026-10-01T00:00:00Z"),
               "history": {k: [(e["kind"], e["signal"]) for e in v] for k, v in led["events"].items()},
               "naming": {k: [e["kind"] for e in v] for k, v in led["naming"].items()},
               "repair": closure.repair_renewals(conn)}
    finally:
        conn.close()
    out["labels"] = sorted((r["key"], r["kind"], r["label"], r["ledger_ref"])
                           for r in closure_labels.ledger_records(path, None, ea))
    real = ledger.DB_PATH
    try:
        ledger.DB_PATH = path
        out["owner_said"] = ledger.owner_decisions(["conv-h1", "conv-h3"], path)
    finally:
        ledger.DB_PATH = real
    return out


def test_every_reader_of_the_events_ignores_kinds_it_does_not_know(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "_install_tree", lambda: tmp_path / "no-tree")
    ea = tmp_path / "ea"
    (ea / "logs").mkdir(parents=True)
    plain = _reads(_history_db(tmp_path / "plain.db", extra=False), ea)
    mixed = _reads(_history_db(tmp_path / "mixed.db", extra=True), ea)
    assert mixed == plain
    assert plain["history"]["task-h2"] == [("propose", "llm:reconcile"), ("reject", "llm:reconcile")]
    assert plain["report"]["signals"]["user_archived"]["reopened"] == 1
    import item_work
    for kind in ("add", "frobnicate", "carded"):
        assert item_work.act_of({"kind": kind, "signal": "user_stated", "actor": "owner"}) == ""


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
