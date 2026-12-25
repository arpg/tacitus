#!/usr/bin/env python3
"""Item feedback (preprocessor/item_feedback.py) and its dashboard route.

Each disposition against a scratch ledger: what the ledger row becomes,
what reaches the missed-closure log and the preferences store, and what
the feedback log records. The dashboard's apply_op must route
{"op": "disposition"} here, and the page must offer the four choices
without a new HTML sink.

Usage:
    python3 tests/test_item_feedback.py
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

EA_DIR = Path(tempfile.mkdtemp(prefix="ea-test-feedback-"))
os.environ["EA_DIR"] = str(EA_DIR)
for sub in ("config", "state", "logs"):
    (EA_DIR / sub).mkdir(parents=True, exist_ok=True)
(EA_DIR / "config" / "preferences.json").write_text(json.dumps(
    {"version": 1, "rules": [], "calibration": []}))

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))

import item_feedback as fb  # noqa: E402
import ledger as ledger_mod  # noqa: E402

DB = EA_DIR / "state" / "obligations-ledger.db"


def _fresh():
    fb.FEEDBACK_LOG.unlink(missing_ok=True)
    for suffix in ("", "-wal", "-shm", "-journal"):
        Path(str(DB) + suffix).unlink(missing_ok=True)
    conn = sqlite3.connect(str(DB))
    conn.executescript(ledger_mod.SCHEMA)
    for m in getattr(ledger_mod, "MIGRATIONS", []):
        try:
            conn.execute(m)
        except sqlite3.OperationalError:
            pass
    now = "2026-09-01T00:00:00Z"
    rows = [
        ("row-done", "task", "Send Gus the search plan", "", ""),
        ("row-mine", "response_needed", "Needs response: FW: campus AI lunch", "", ""),
        ("row-snooze", "follow_up", "Chase Eli after his trip", "", ""),
        ("row-open", "deadline", "Field workshop participant list to Dana", "", ""),
    ]
    for lid, typ, desc, mid, conv in rows:
        conn.execute("INSERT INTO ledger (id, type, status, description, source_message_id, "
                     "conversation_id, date_identified, created_at, updated_at) "
                     "VALUES (?,?,?,?,?,?,?,?,?)", (lid, typ, "open", desc, mid, conv, now, now, now))
    conn.commit()
    conn.close()
    ledger_mod.DB_PATH = DB
    for p in (EA_DIR / "logs").glob("*"):
        p.unlink()


def _row(lid):
    return ledger_mod.get_entry(lid, db_path=DB)


@contextlib.contextmanager
def _as_owner():
    """The dashboard runs item feedback as the owner. A subprocess here is
    the resident, so the ledger verbs run in this process with the owner
    seam on, and the archive step answers yes."""
    import resident_io as rio

    def run(*args):
        buf = io.StringIO()
        with patch.object(sys, "argv", ["ledger.py", *args]), contextlib.redirect_stdout(buf):
            rc = ledger_mod.main()
        lines = buf.getvalue().strip().splitlines()
        out = json.loads(lines[-1]) if lines else {}
        ok = not rc and not out.get("error")
        return ok, out, "" if ok else (out.get("error") or "failed")
    with patch.object(fb, "_ledger", run), \
            patch.object(ledger_mod, "_is_owner", lambda: True), \
            patch.object(ledger_mod, "_install_tree", lambda: EA_DIR / "no-tree"), \
            patch.object(rio, "_owner_check", lambda: False), \
            patch.object(ledger_mod, "_row_written", lambda rid, created: None), \
            patch.object(ledger_mod, "_archive_email", lambda mid: {"archived": True}), \
            patch.object(ledger_mod, "_archive_conversation", lambda conv: {"archived": True}):
        yield


def _feedback_log():
    # the folder the product writes to: a script run through pytest.main
    # imports the file twice, so the module's own path is the one that counts
    p = fb.FEEDBACK_LOG
    return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []


def test_done_closes_and_logs_a_missed_closure():
    _fresh()
    import log_missed_closure as lmc
    lmc.LOG_PATH = EA_DIR / "logs" / "missed-closures.log"
    with _as_owner():
        r = fb.apply_disposition("row-done", "done", "sent it Friday", fetch_for_log=False)
    assert r["ok"] and r["missed_closure_logged"] and r["close"] == "closed", r
    row = _row("row-done")
    assert row["status"] == "completed"
    assert "done, per user (dashboard): sent it Friday" in row["last_action"]
    rec = json.loads(lmc.LOG_PATH.read_text().splitlines()[-1])
    assert rec["ledger_id"] == "row-done" and rec["source"] == "dashboard"
    assert rec["user_message"] == "sent it Friday"
    log = _feedback_log()
    assert log[-1]["kind"] == "done" and log[-1]["ledger_id"] == "row-done"


def test_not_mine_closes_without_archiving_and_calibrates():
    _fresh()
    with _as_owner():
        r = fb.apply_disposition("row-mine", "not_mine", "FYI only, I was cc'd")
    assert r["ok"] and r["calibration_recorded"], r
    row = _row("row-mine")
    assert row["status"] == "completed" and "not my obligation" in row["last_action"]
    assert row["email_archived"] in (0, None, False)
    prefs = json.loads((EA_DIR / "config" / "preferences.json").read_text())
    cal = prefs["calibration"][-1]
    assert cal["scope"] == "briefing" and "campus AI lunch" in cal["note"] and "cc'd" in cal["note"]
    assert _feedback_log()[-1]["kind"] == "not_mine"


def test_done_from_a_model_lane_waits_for_the_users_words():
    """The CLI form for a chat lane runs as the resident: its note is a
    claim of the user's words, so with no turn to check it (this process)
    the row stays open on a proposal; the missed closure is still logged."""
    _fresh()
    import log_missed_closure as lmc
    lmc.LOG_PATH = EA_DIR / "logs" / "missed-closures.log"
    os.environ.pop("EA_RUN_ID", None)
    r = fb.apply_disposition("row-done", "done", "sent it Friday", source="chat",
                             fetch_for_log=False)
    assert r["ok"] and r["close"] == "proposed", r
    row = _row("row-done")
    assert row["status"] == "open" and row["close_proposal"]["evidence"]["quote"] == "sent it Friday"
    assert json.loads(lmc.LOG_PATH.read_text().splitlines()[-1])["ledger_id"] == "row-done"


def test_a_chat_turns_disposition_leaves_the_missed_closure_to_the_claim_check():
    """In a chat turn the close is a claim the bot settles when the turn
    ends, and that step writes the one line: `done` writes none here, and
    `not_mine` marks its claim so that none is written."""
    _fresh()
    import closure
    import log_missed_closure as lmc
    lmc.LOG_PATH = EA_DIR / "logs" / "missed-closures.log"
    before = lmc.LOG_PATH.read_text() if lmc.LOG_PATH.exists() else ""
    run = "18c0ffee000-abcdef123456"
    with patch.dict(os.environ, {"EA_RUN_ID": run}):
        done = fb.apply_disposition("row-done", "done", "sent it Friday", source="chat",
                                    fetch_for_log=False)
        mine = fb.apply_disposition("row-mine", "not_mine", "that lunch is not mine", source="chat")
    assert (done["close"], done["missed_closure_logged"]) == ("claimed", False)
    assert mine["close"] == "claimed"
    assert (lmc.LOG_PATH.read_text() if lmc.LOG_PATH.exists() else "") == before
    conn = sqlite3.connect(str(DB))
    try:
        res = closure.check_claims(conn, run, ["sent it Friday, and that lunch is not mine"])
        conn.commit()
    finally:
        conn.close()
    assert {c["id"]: c["missed"] for c in res["closed"]} == {"row-done": True, "row-mine": False}


def test_not_mine_said_in_chat_closes_the_row_and_leaves_its_mail():
    """The guide's command in a chat turn, then the bot's check of the
    user's words: the row closes, its mail stays in the inbox, no missed
    closure is logged, and the briefing gets one calibration line."""
    _fresh()
    prefs = EA_DIR / "config" / "preferences.json"
    prefs.write_text(json.dumps({"version": 1, "rules": [], "calibration": []}))
    conn = sqlite3.connect(str(DB))
    conn.execute("UPDATE ledger SET source_message_id = 'm-1', conversation_id = 'conv-1' "
                 "WHERE id = 'row-mine'")
    conn.commit()
    conn.close()
    run = "18c0ffee000-abcdef123456"
    r = subprocess.run(
        [sys.executable, str(REPO / "preprocessor" / "item_feedback.py"), "--id", "row-mine",
         "--kind", "not_mine", "--note", "that lunch is not mine", "--source", "chat"],
        env={**os.environ, "EA_DIR": str(EA_DIR), "EA_RUN_ID": run},
        capture_output=True, text=True, timeout=120)
    out = json.loads(r.stdout.strip().splitlines()[-1])
    assert out["ok"] and out["close"] == "claimed" and out["calibration_recorded"], (out, r.stderr)
    assert _row("row-mine")["status"] == "open"
    said = EA_DIR / "state" / "said.json"
    said.write_text(json.dumps({"said": ["No, that lunch is not mine."]}))
    with _as_owner():
        archived = []
        with patch.object(ledger_mod, "_archive_email", archived.append), \
                patch.object(ledger_mod, "_archive_conversation", archived.append):
            ok, res, err = fb._ledger("check-claims", "--run", run, "--said-file", str(said))
    assert ok, err
    assert [(c["id"], c["missed"]) for c in res["closed"]] == [("row-mine", False)]
    row = _row("row-mine")
    assert row["status"] == "completed" and row["email_archived"] in (0, None, False)
    assert archived == []
    assert not (EA_DIR / "logs" / "missed-closures.log").exists()
    [line] = json.loads(prefs.read_text())["calibration"]
    assert line["scope"] == "briefing" and "campus AI lunch" in line["note"]


def test_snooze_parks_the_row_until_a_future_date():
    _fresh()
    until = (date.today() + timedelta(days=5)).isoformat()
    r = fb.apply_disposition("row-snooze", "snooze", "after his trip", until, snooze_mail=False)
    assert r["ok"] and r["until"] == until, r
    row = _row("row-snooze")
    assert row["status"] == "snoozed" and row["snooze_until"] == until
    assert "snoozed until" in row["last_action"] and "after his trip" in row["last_action"]
    assert "mail_snoozed" not in r  # no source email on the row
    # dates that are not dates, or not in the future, are refused
    assert not fb.apply_disposition("row-open", "snooze", "", "soon")["ok"]
    assert not fb.apply_disposition("row-open", "snooze", "", date.today().isoformat())["ok"]
    assert _row("row-open")["status"] == "open"


def test_still_open_stamps_the_row_for_the_audit():
    _fresh()
    r = fb.apply_disposition("row-open", "still_open", "waiting on Dana")
    assert r["ok"] and r["confirmed_open_at"], r
    row = _row("row-open")
    assert row["status"] == "open"
    assert row["confirmed_open_at"] == r["confirmed_open_at"]  # metadata, merged by _row_to_dict
    assert "confirmed still open" in row["last_action"]
    # and the pre-send audit leaves it alone
    import open_claims_audit as oca
    assert oca.extract_claims("Field workshop participant list to Dana", [row], []) == []


def test_bad_inputs_are_refused_cleanly():
    _fresh()
    assert fb.apply_disposition("", "done")["error"] == "ledger_id required"
    assert "kind must be" in fb.apply_disposition("row-open", "delete")["error"]
    assert "no ledger item" in fb.apply_disposition("nope", "done")["error"]
    assert _feedback_log() == []


def test_dashboard_routes_the_disposition_op():
    _fresh()
    import project_dashboard as pd
    import project_store as ps
    ps.DB_PATH = DB
    r = pd.apply_op({"op": "disposition", "ledger_id": "row-open", "kind": "still_open",
                     "note": "yes"})
    assert r["ok"] and r["kind"] == "still_open", r
    assert _row("row-open")["confirmed_open_at"]
    assert not pd.apply_op({"op": "disposition", "ledger_id": "row-open", "kind": "x"})["ok"]


def test_page_offers_the_four_dispositions_without_a_new_html_sink():
    html = (REPO / "preprocessor" / "dashboard.html").read_text()
    js = html[html.index("<script"):html.index("</script>")]
    assert 'op:"disposition"' in js
    for kind in ("done", "not_mine", "snooze", "still_open"):
        assert f'"{kind}"' in js, kind
    # the controls are built with el()/textContent: the drawer template
    # stays the page's only innerHTML sink (test_dashboard_xss pins it)
    assert js.count("innerHTML") == 1
    assert "function feedbackEl" in js


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-q"]))
