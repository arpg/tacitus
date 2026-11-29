"""Every change to an existing ledger row goes through one function,
`ledger.patch` (preprocessor/ledger.py, "patch: the one door a change
comes in by").

Pinned here, on a scratch ledger with a pinned clock and made-up data:
  1. Each writer leaves the row it left before patch took over: the CLI's
     `update` (fields, keys, a snooze, a follow-up date, a reopen, a
     closed row, a delivered document, a resident's close, its refusals),
     the library setters, hold and unhold, the archive flag, the two
     resurrections, the owner's earlier word, normalize, repair-ids,
     intake's reopen and its draft-claim note, the work cases' writes,
     the mail sync's, the nightly reconcile's and the kept-mail update.
     Every column is compared, the metadata as parsed JSON.
  2. The differences meant: an event where none was recorded, a metadata
     merge that loses no other writer's key, and a letter row the
     migration reopens is reopened the way every reopen is
     (closure.note_reopen).
  3. patch itself: its checks and refusals, its named skips and quiet
     reasons, one event per write with the old and new conversation id,
     the caller's transaction, the status hook, no subprocess.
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
os.environ.setdefault("EA_DIR", tempfile.mkdtemp(prefix="ea-test-patch-"))

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))

import cases  # noqa: E402
import closure  # noqa: E402
import ledger  # noqa: E402
import ledger_reconcile  # noqa: E402
import ledger_sync  # noqa: E402
import letters  # noqa: E402
import mail_privacy  # noqa: E402
import preprocess  # noqa: E402

NOW = "2026-11-20T17:00:00Z"
SINCE = "2026-11-17T09:00:00Z"
CLOSED = "2026-11-18T15:00:00Z"
HOLD_REC = {"at": SINCE, "day": "2026-11-17", "inbound": "", "by": "owner"}
LONG_CONV = "AAQkAGI2" + "x" * 120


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
    demoted = []
    monkeypatch.setattr(closure_policy, "demote_now",
                        lambda signal, how, entry_id="": demoted.append((signal, how, entry_id)))
    for var in ("EA_RUN_ID", "EA_PLUGIN_NAME", "EA_ROOM_PROJECT"):
        monkeypatch.delenv(var, raising=False)
    return {"path": path, "demoted": demoted}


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


def snap(rid: str, conn=None) -> dict:
    c = conn or sqlite3.connect(str(ledger.DB_PATH))
    c.row_factory = sqlite3.Row
    try:
        r = dict(c.execute("SELECT * FROM ledger WHERE id = ?", (rid,)).fetchone())
    finally:
        if conn is None:
            c.close()
    r["metadata"] = json.loads(r["metadata"] or "{}")
    return r


def expect(before: dict, **changes) -> dict:
    """The row as it should stand: every column as before but those named."""
    return {**before, **changes}


def events(rid: str = "", kind: str = "", conn=None) -> list[dict]:
    c = conn or sqlite3.connect(str(ledger.DB_PATH))
    c.row_factory = sqlite3.Row
    try:
        q, args = "SELECT * FROM ledger_events WHERE 1=1", []
        if rid:
            q, args = q + " AND entry_id = ?", args + [rid]
        if kind:
            q, args = q + " AND kind = ?", args + [kind]
        out = []
        for r in c.execute(q + " ORDER BY seq", args):
            d = dict(r)
            d["ev"] = json.loads(d["evidence"]) if d["evidence"] else {}
            out.append(d)
        return out
    except sqlite3.OperationalError:
        return []
    finally:
        if conn is None:
            c.close()


def cli(monkeypatch, capsys, *argv) -> tuple[int, dict]:
    monkeypatch.setattr(sys, "argv", ["ledger.py", *argv])
    rc = ledger.main()
    out = capsys.readouterr().out.strip().splitlines()
    return rc, json.loads(out[-1]) if out else {}


def mem() -> sqlite3.Connection:
    """An in-memory ledger with the case tables (a work case's connection)."""
    c = _schema(":memory:")
    cases.ensure_schema(c)
    return c


# ── 1. the CLI's update ────────────────────────────────────────────────

def test_update_writes_its_fields_and_keys(led, monkeypatch, capsys):
    put("task-u1", conversation_id="conv-u1", metadata={"kept": 1})
    before = snap("task-u1")
    rc, out = cli(monkeypatch, capsys, "update", "--id", "task-u1", "--description", "Order the tubes",
                  "--notes", "two tubes", "--deadline", "2026-12-01", "--priority", "high",
                  "--conversation-id", "conv-u1b", "--set", "color=blue", "due-date=2026-12-02",
                  "--closes-on", "manual")
    assert rc == 0 and out["ok"]
    assert snap("task-u1") == expect(before, description="Order the tubes", notes="two tubes",
                                     deadline="2026-12-02", priority="high", conversation_id="conv-u1b",
                                     updated_at=NOW,
                                     metadata={"kept": 1, "color": "blue", "closes_on": "manual"})


def test_update_a_snooze_or_a_follow_up_date_ends_the_owners_hold(led, monkeypatch, capsys):
    put("task-u2", metadata={"hold": HOLD_REC, "other": "x"})
    put("task-u3", metadata={"hold": HOLD_REC})
    before2, before3 = snap("task-u2"), snap("task-u3")
    cli(monkeypatch, capsys, "update", "--id", "task-u2", "--status", "snoozed", "--snooze-until", "2026-12-05")
    cli(monkeypatch, capsys, "update", "--id", "task-u3", "--follow-up-after", "2026-12-06")
    assert snap("task-u2") == expect(before2, status="snoozed", snooze_until="2026-12-05", updated_at=NOW,
                                     metadata={"other": "x"})
    assert snap("task-u3") == expect(before3, follow_up_after="2026-12-06", updated_at=NOW, metadata={})


def test_update_a_note_keeps_the_owners_hold(led, monkeypatch, capsys):
    put("task-u4", metadata={"hold": HOLD_REC})
    before = snap("task-u4")
    cli(monkeypatch, capsys, "update", "--id", "task-u4", "--notes", "asked again")
    assert snap("task-u4") == expect(before, notes="asked again", updated_at=NOW)


def test_update_reopens_an_archive_closed_row_the_way_every_reopen_does(led, monkeypatch, capsys):
    put("response-u5", type="response_needed", status="completed", closed_at=CLOSED,
        conversation_id="conv-u5", source_message_id="m-u5",
        last_action="2026-11-18: Auto-closed: email archived from inbox by user. Previous: x",
        metadata={"closed_by": {"signal": "user_archived", "tier": "decisive", "at": CLOSED}})
    before = snap("response-u5")
    cli(monkeypatch, capsys, "update", "--id", "response-u5", "--status", "open")
    assert snap("response-u5") == expect(
        before, status="open", updated_at=NOW,
        metadata={**before["metadata"], "close_vetoes": {"user_archived": NOW, "*": NOW},
                  "reopened_at": NOW, "archive_not_evidence": "2026-11-20: reopened after an archive closed it"})
    assert led["demoted"] == [("user_archived", "decisive", "response-u5")]


def test_update_on_a_closed_row_keeps_the_closing_line(led, monkeypatch, capsys):
    put("task-u6", status="completed", closed_at=CLOSED, last_action="2026-11-18: sent the form")
    before = snap("task-u6")
    rc, out = cli(monkeypatch, capsys, "update", "--id", "task-u6", "--last-action", "2026-11-20: filed it")
    assert rc == 0 and "does not reopen it" in out["warning"]
    assert snap("task-u6") == expect(before, last_action="2026-11-20: filed it", updated_at=NOW,
                                     metadata={"closed_note": "2026-11-18: sent the form"})
    cli(monkeypatch, capsys, "update", "--id", "task-u6", "--status", "completed")
    assert snap("task-u6")["closed_at"] == NOW, "completed again on a closed row stamps closed_at"


def test_update_a_status_that_names_a_type_and_a_set_type(led, monkeypatch, capsys):
    put("task-u7")
    put("task-u8")
    b7, b8 = snap("task-u7"), snap("task-u8")
    cli(monkeypatch, capsys, "update", "--id", "task-u7", "--status", "waiting")
    cli(monkeypatch, capsys, "update", "--id", "task-u8", "--set", "type=deadline",
        "date_identified=2026-11-17")
    assert snap("task-u7") == expect(b7, status="open", type="waiting", updated_at=NOW)
    assert snap("task-u8") == expect(b8, type="deadline", date_identified="2026-11-17T00:00:00Z",
                                     updated_at=NOW)


def test_update_a_delivered_document_on_a_chat_row(led, monkeypatch, capsys):
    put("doc-u9", type="draft_pending")
    before = snap("doc-u9")
    line = "2026-11-20: wrote ~/.ea/docs/plan/plan.md"
    rc, out = cli(monkeypatch, capsys, "update", "--id", "doc-u9", "--last-action", line)
    assert rc == 0 and out["close"] == "proposed"
    after = snap("doc-u9")
    assert after["metadata"]["delivered"] == {"at": NOW, "path": "~/.ea/docs/plan/plan.md"}
    assert after["metadata"]["close_proposal"]["signals"] == ["delivered"]
    assert {k: v for k, v in after.items() if k != "metadata"} == \
        {k: v for k, v in expect(before, last_action=line, updated_at=NOW).items() if k != "metadata"}


def test_update_a_residents_close_is_a_proposal_and_ends_the_hold(led, monkeypatch, capsys):
    monkeypatch.setattr(ledger, "_is_owner", lambda: False)
    monkeypatch.setenv("EA_RUN_ID", "cron-morning")
    put("task-u10", metadata={"hold": HOLD_REC})
    before = snap("task-u10")
    rc, out = cli(monkeypatch, capsys, "update", "--id", "task-u10", "--status", "completed",
                  "--last-action", "2026-11-20: looks done")
    assert rc == 0 and out["close"] == "proposed"
    after = snap("task-u10")
    assert "hold" not in after["metadata"] and after["metadata"]["close_proposal"]
    assert {k: v for k, v in after.items() if k != "metadata"} == \
        {k: v for k, v in expect(before, last_action="2026-11-20: looks done", updated_at=NOW).items()
         if k != "metadata"}


@pytest.mark.parametrize("argv", [
    ("--set", "source=plugin:x"), ("--set", "close_claim=yes"), ("--status", "maybe"),
    ("--set", "type=chore"), ("--closes-on", "never"),
])
def test_update_refusals_write_nothing(led, monkeypatch, capsys, argv):
    put("task-u11")
    before = snap("task-u11")
    monkeypatch.setattr(sys, "argv", ["ledger.py", "update", "--id", "task-u11", *argv])
    try:
        rc = ledger.main()
    except SystemExit as e:   # argparse refuses an unknown --closes-on
        rc = e.code
    capsys.readouterr()
    assert rc != 0 and snap("task-u11") == before
    assert not events("task-u11")


def test_an_owner_process_never_closes_by_update(led, monkeypatch, capsys):
    put("task-u12")
    before = snap("task-u12")
    rc, out = cli(monkeypatch, capsys, "update", "--id", "task-u12", "--status", "completed")
    assert rc == 1 and "close --signal" in out["error"] and snap("task-u12") == before


# ── the library setters, hold, the archive flag ────────────────────────

def test_set_metadata_merges_and_never_touches_updated_at(led):
    put("task-s1", metadata={"a": 1})
    before = snap("task-s1")
    assert ledger.set_metadata("task-s1", b=2) is True
    assert ledger.set_metadata("task-s1", thread_brief={"latest": SINCE}) is True
    assert ledger.set_metadata("task-none", b=2) is False
    assert snap("task-s1") == expect(before, metadata={"a": 1, "b": 2, "thread_brief": {"latest": SINCE}})


def test_set_last_action_and_note_reply(led):
    put("response-s2", type="response_needed", conversation_id="conv-s2")
    before = snap("response-s2")
    assert ledger.set_last_action("response-s2", "2026-11-20: the invite is staged") is True
    assert ledger.set_last_action("task-none", "x") is False
    rec = ledger.note_reply("response-s2", "drafted", draft_id="d-1", inbound=SINCE, at=NOW)
    assert rec == {"inbound": SINCE, "at": NOW, "outcome": "drafted", "draft_id": "d-1"}
    assert snap("response-s2") == expect(before, last_action="2026-11-20: the invite is staged",
                                         updated_at=NOW, metadata={"reply_queue": rec})


def test_hold_and_unhold(led, monkeypatch, capsys):
    put("response-s3", type="response_needed")
    before = snap("response-s3")
    rc, out = cli(monkeypatch, capsys, "hold", "--id", "response-s3", "--actor", "owner")
    assert rc == 0
    rec = {"at": NOW, "day": "2026-11-20", "inbound": "", "by": "owner"}
    assert snap("response-s3") == expect(before, metadata={"hold": rec})
    rc, out = cli(monkeypatch, capsys, "unhold", "--id", "response-s3", "--actor", "owner")
    assert rc == 0 and out["ended"] is True
    assert snap("response-s3") == expect(before, metadata={"hold": {**rec, "ended": NOW}})
    rc, out = cli(monkeypatch, capsys, "unhold", "--id", "response-s3")
    assert out["ended"] is False


def test_the_archive_flag_a_close_sets(led, monkeypatch, capsys):
    put("response-s4", type="response_needed", source_message_id="m-s4", conversation_id="conv-s4")
    rc, out = cli(monkeypatch, capsys, "close", "--id", "response-s4", "--user-said", "done with it")
    assert rc == 0 and snap("response-s4")["email_archived"] == 1


# ── the code's own sweeps ──────────────────────────────────────────────

def test_resurrect_due_snoozed_and_follow_ups_keep_a_hold(led):
    put("task-r1", status="snoozed", snooze_until="2020-01-02", metadata={"hold": HOLD_REC})
    put("task-r2", status="follow_up", follow_up_after="2020-01-02", metadata={"hold": HOLD_REC})
    put("task-r3", status="snoozed", snooze_until="2099-01-02")
    b1, b2, b3 = snap("task-r1"), snap("task-r2"), snap("task-r3")
    today = _Clock.now().astimezone().date().isoformat()
    assert [r["id"] for r in ledger.resurrect_due_snoozed()] == ["task-r1"]
    assert [r["id"] for r in ledger.resurrect_due_follow_ups()] == ["task-r2"]
    assert snap("task-r1") == expect(b1, status="open", updated_at=NOW,
                                     last_action=f"{today}: snooze ended, open again. first seen")
    assert snap("task-r2") == expect(b2, status="open", updated_at=NOW,
                                     last_action="Auto-resurrected: follow_up_after date reached")
    assert snap("task-r3") == b3


def _decided(conv: str) -> None:
    put("old-1", conversation_id=conv, description="Join the pilot")
    conn = _schema(ledger.DB_PATH)
    res = closure.settle(conn, "old-1", signal="user_stated", actor="cli:chat", note="He will not join.",
                         evidence={"quote": "Not joining. No response."})
    assert res["action"] == "closed"
    conn.commit()
    conn.close()


def test_carry_owner_decisions(led):
    _decided("conv-c1")
    put("response-c2", type="response_needed", conversation_id="conv-c1", notes=None)
    before = snap("response-c2")
    found = ledger.carry_owner_decisions("response-c2")
    assert found
    after = snap("response-c2")
    assert after == expect(before, notes=ledger.owner_said_line(found), metadata={"owner_said": found})


def test_normalize_rows(led):
    put("task-n1", status="waiting", source="", date_identified="2026-11-17",
        metadata={"due_by": "2026-12-03", "from": "pat@example.org", "x": 1, "hold": HOLD_REC})
    put("task-n2", status="closed", closed_at=CLOSED, metadata={"snooze_until": "2026-12-09"},
        snooze_until="2026-12-01")
    b1, b2 = snap("task-n1"), snap("task-n2")
    conn = ledger.guarded_connect(ledger.DB_PATH)
    report = ledger.normalize_rows(conn)
    conn.commit()
    conn.close()
    assert report["changed"] == 2
    assert snap("task-n1") == expect(b1, status="open", type="waiting", source=None,
                                     date_identified="2026-11-17T00:00:00Z", deadline="2026-12-03",
                                     from_email="pat@example.org", metadata={"x": 1, "hold": HOLD_REC})
    assert snap("task-n2") == expect(b2, status="completed", snooze_until="2026-12-09", metadata={})


def test_repair_ids(led, monkeypatch, capsys):
    put("task-i1", source_message_id="m-i1")
    put("task-i2")
    before = snap("task-i1")
    monkeypatch.setattr(sys, "argv", ["ledger.py", "repair-ids"])
    ledger.main()
    capsys.readouterr()
    assert snap("task-i1") == expect(before, conversation_id="conv-of-m-i1", updated_at=NOW)


# ── intake (preprocess.py) ─────────────────────────────────────────────

def test_intake_reopens_a_closed_row_on_a_newer_message(led):
    put("response-p1", type="response_needed", status="completed", closed_at=CLOSED,
        conversation_id="conv-p1", source_message_id="m-old", email_archived=1,
        last_action="2026-11-18: closure_scrubber: user_replied_outlook",
        metadata={"closed_by": {"signal": "user_replied_outlook", "tier": "decisive", "at": CLOSED},
                  "hold": HOLD_REC})
    before = snap("response-p1")
    item = {"message_id": "m-new", "received": "2026-11-19T10:00:00Z"}
    kind = {"description": "Needs response: the room", "notes": "Can you confirm the room?"}
    assert preprocess._reopen_mail_row_if_newer("response-p1", item, kind) is True
    assert snap("response-p1") == expect(
        before, status="open", source_message_id="m-new", description="Needs response: the room",
        notes="Can you confirm the room?", last_action="2026-11-20: reopened, a new message after the close",
        closed_at=None, email_archived=0, updated_at=NOW,
        metadata={**before["metadata"], "close_vetoes": {"+": "2026-11-19T09:59:59Z"}, "renewed_at": NOW})
    assert [e["kind"] for e in events("response-p1")][-1:] != ["reopen"]
    assert led["demoted"] == []


def test_intake_notes_a_staged_draft_claim_that_no_longer_holds(led):
    put("response-p2", type="response_needed", conversation_id="conv-p2",
        last_action="Draft staged in Outlook drafts awaiting send")
    before = snap("response-p2")
    obs = [dict(snap("response-p2"), metadata=None)]
    assert preprocess.reconcile_draft_claims(obs, []) == 1
    assert snap("response-p2") == expect(
        before, updated_at=NOW,
        last_action="Draft staged in Outlook drafts awaiting send [auto-reconciled-drafts 2026-11-20] "
                    "the staged draft(s) referenced above are no longer in Drafts - sent or deleted; "
                    "treat those notes as history, not pending work.")


# ── work cases (cases.py) and the letter migration ─────────────────────

def test_a_case_links_its_rows_dates_them_notes_them_and_merges(led):
    c = mem()
    put("response-k1", conn=c, type="response_needed", conversation_id="conv-k1", metadata={"close_proposal": {"x": 1}})
    put("task-k2", conn=c, conversation_id="conv-k2")
    b1, b2 = snap("response-k1", c), snap("task-k2", c)
    cid = cases.ensure_case(c, "review", "A journal", title="Paper 7")
    assert cases.link_row(c, "response-k1", cid, role="case") is True
    assert snap("response-k1", c) == expect(
        b1, type="task", updated_at=NOW,
        metadata={"work_case": {"kind": "review", "case": cid, "part": "", "role": "case"},
                  "closes_on": "manual", "response_mode": "other"})
    pid = cases.add_part(c, cid, "the review", due="2026-12-04", ledger_id="task-k2")
    part_meta = {"work_case": {"kind": "review", "case": cid, "part": pid, "role": "part"},
                 "closes_on": "submission", "response_mode": cases._kind_of("review").response_mode}
    assert snap("task-k2", c) == expect(b2, deadline="2026-12-04", updated_at=NOW, metadata=part_meta)
    cases.set_due(c, pid, "2026-12-08")
    assert snap("task-k2", c) == expect(b2, deadline="2026-12-08", updated_at=NOW, metadata=part_meta)
    cases._ledger_note(c, "task-k2", "2026-11-20: asked for the form")
    assert snap("task-k2", c) == expect(b2, deadline="2026-12-08", updated_at=NOW, metadata=part_meta,
                                        last_action="2026-11-20: asked for the form. first seen")
    cid2 = cases.ensure_case(c, "review", "Another journal", title="Paper 8")
    put("task-k3", conn=c, conversation_id="conv-k3")
    cases.link_row(c, "task-k3", cid2, role="part")
    cases.merge(c, cid2, cid)
    assert snap("task-k3", c)["metadata"]["work_case"]["case"] == cid
    c.close()


def test_add_part_moves_a_list_rows_date_onto_the_mail_row(led):
    c = mem()
    cid = cases.ensure_case(c, "review", "A journal", title="Paper 9")
    pid = cases.add_part(c, cid, "the review", due="2026-12-04")
    lid = c.execute("SELECT ledger_id FROM case_parts WHERE id = ?", (pid,)).fetchone()[0]
    c.execute("UPDATE ledger SET deadline = '2026-12-04', source_message_id = NULL WHERE id = ?", (lid,))
    put("response-k4", conn=c, type="response_needed", conversation_id="conv-k4", source_message_id="m-k4")
    before = snap("response-k4", c)
    cases.add_part(c, cid, "the review", ledger_id="response-k4")
    after = snap("response-k4", c)
    assert after["deadline"] == "2026-12-04" and after["type"] == "task"
    assert {k: after[k] for k in ("status", "description", "conversation_id", "last_action")} == \
        {k: before[k] for k in ("status", "description", "conversation_id", "last_action")}
    c.close()


def _letter_plan(rid: str) -> dict:
    return {"cases": [{"person": "Pat Example", "email": "", "kind": "recommendation", "accepted": False,
                       "rows": [{"id": rid, "status": "completed", "role": "destination",
                                 "verdict": "closed by a reply or a tap: reopen", "listed": [],
                                 "closed_by": "user_replied_outlook", "destination": "Example Institute",
                                 "due": "", "method": "unknown", "link": "", "accepted": False,
                                 "description": "Letter for Pat Example"}],
                       "open_destinations": 1}]}


def test_the_letter_migration_reopens_a_row_a_reply_closed(led):
    c = mem()
    letters.ensure_schema(c) if hasattr(letters, "ensure_schema") else None
    put("task-l1", conn=c, status="completed", closed_at=CLOSED, conversation_id="conv-l1",
        last_action="2026-11-18: closure_scrubber: user_replied_outlook",
        metadata={"closed_by": {"signal": "user_replied_outlook", "tier": "decisive", "at": CLOSED}})
    counts = letters.apply_migration(c, _letter_plan("task-l1"), reopen=True)
    assert counts["reopened"] == 1
    after = snap("task-l1", c)
    assert after["status"] == "open" and after["closed_at"] is None
    reopen = [e for e in events("task-l1", conn=c) if e["kind"] == "reopen"]
    assert len(reopen) == 1 and reopen[0]["signal"] == "user_replied_outlook"
    c.close()


# ── the mail sync (ledger_sync.py), the reconcile, kept mail ───────────

def test_the_mail_sync_heals_an_id_and_merges_its_marks(led):
    put("response-m1", type="response_needed", source_message_id="m-old", metadata={"a": 1})
    before = snap("response-m1")
    ledger_sync._heal_source_message_id("response-m1", "m-live")
    ledger_sync._set_metadata("response-m1", json.dumps({"a": 1}), inbox_seen=True)
    ledger_sync._set_metadata("response-m1", json.dumps({"a": 1, "inbox_seen": True}), inbox_seen=True)
    assert snap("response-m1") == expect(before, source_message_id="m-live",
                                         metadata={"a": 1, "inbox_seen": True})


def test_the_mail_sync_sets_the_archive_flag_on_its_close(led, monkeypatch, capsys):
    put("response-m2", type="response_needed", source_message_id="m-arch", conversation_id="conv-m2",
        created_at="2026-01-01T00:00:00Z", metadata={"inbox_seen": True})
    monkeypatch.setattr(ledger_sync, "_load_env", lambda: None)
    monkeypatch.setattr(ledger_sync, "_inbox_as_completion_enabled", lambda: True)
    monkeypatch.setattr(ledger_sync, "_backoff", lambda: type("B", (), {"take": lambda s: 0})())
    monkeypatch.setattr(ledger_sync, "_get_inbox_folder_id", lambda: "INBOX")
    monkeypatch.setattr(ledger_sync, "_message_inbox_state",
                        lambda mid, inbox, conv: (ledger_sync.ARCHIVED, mid, ""))
    monkeypatch.setattr(ledger_sync, "_moved_by_ea", lambda *a, **k: False)
    ledger_sync.cmd_check(None)
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert out["closed"] == 1
    after = snap("response-m2")
    assert after["status"] == "completed" and after["email_archived"] == 1


def test_the_reconcile_appends_its_note_and_threads_an_idless_row(led):
    put("task-q1", last_action="first seen")
    put("task-q2", conversation_id="conv-kept")
    put("task-q3")
    b1, b2, b3 = snap("task-q1"), snap("task-q2"), snap("task-q3")
    ledger_reconcile._append_last_action("task-q1", "Reconcile: still open.")
    ledger_reconcile._set_conversation("task-q2", "conv-new")
    ledger_reconcile._set_conversation("task-q3", "conv-q3")
    assert snap("task-q1") == expect(b1, last_action="first seen Reconcile: still open.", updated_at=NOW)
    assert snap("task-q2") == b2
    assert snap("task-q3") == expect(b3, conversation_id="conv-q3")


def test_the_kept_mail_update(led, monkeypatch):
    put("kept-v1", type="response_needed", conversation_id="conv-v1", deadline="2026-12-01",
        metadata={"kept_received": SINCE})
    put("kept-v2", type="response_needed", conversation_id="conv-v2", deadline="2026-12-01")
    b1, b2 = snap("kept-v1"), snap("kept-v2")
    plan = {"create": [], "close": [], "update": [
        ("kept-v1", {"notes": "the newer record", "deadline": "", "kept_received": NOW,
                     "last_action": "2026-11-20: nudged again (2026-11-20); the note is the newer record"}),
        ("kept-v2", {"notes": "a date now", "deadline": "2026-12-12", "kept_received": NOW,
                     "last_action": "2026-11-20: nudged again"})]}
    monkeypatch.setattr(mail_privacy, "kept_row_plan", lambda *a, **k: plan)
    done = mail_privacy.sync_kept_rows(now=_Clock.now(timezone.utc), index={"by_conv": {}}, rows=[], user=set())
    assert done["updated"] == ["kept-v1", "kept-v2"] and not done["errors"]
    assert snap("kept-v1") == expect(b1, notes="the newer record", updated_at=NOW,
                                     last_action="2026-11-20: nudged again (2026-11-20); the note is the newer record",
                                     metadata={"kept_received": NOW})
    assert snap("kept-v2") == expect(b2, notes="a date now", deadline="2026-12-12", updated_at=NOW,
                                     last_action="2026-11-20: nudged again", metadata={"kept_received": NOW})


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
