#!/usr/bin/env python3
"""A waiting row comes back to the do-list when someone answers on its
thread (ledger_sync.wake_waiting). Made-up people and mail."""
import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "preprocessor"))

import closure_scrubber  # noqa: E402
import gmail_client  # noqa: E402
import institution  # noqa: E402
import ledger  # noqa: E402
import ledger_sync  # noqa: E402
import retry_policy  # noqa: E402

ME, ROBIN = "me@example.edu", "robin@example.edu"


def mail(who, at, subject="Re: Monthly report", draft=False):
    return {"from": {"emailAddress": {"address": who, "name": who.split("@")[0].title()}},
            "receivedDateTime": at, "subject": subject, "isDraft": draft}


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("EA_DIR", str(tmp_path / "ea"))
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "ledger.db")
    monkeypatch.setattr(institution, "owner_addresses", lambda *a: {ME})
    threads = {}

    class Mail:
        def get_conversation_fields(self, cid, fields, top=25):
            if isinstance(threads.get(cid), Exception):
                raise threads[cid]
            return threads.get(cid, [])
    monkeypatch.setattr(ledger_sync, "_graph", Mail)

    def add(rid, description="Monthly report: review the draft", updated="2026-03-02T10:00:00Z", **cols):
        meta = cols.pop("meta", {})
        cols = {"id": rid, "type": "waiting", "status": "open", "description": description,
                "conversation_id": "C1", "last_action": "Robin owes the draft",
                "date_identified": updated, "created_at": updated, "updated_at": updated,
                "metadata": json.dumps(meta), **cols}
        db = ledger._get_db()
        db.execute(f"INSERT INTO ledger ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                   list(cols.values()))
        db.commit()
        db.close()
    return threads, add


def test_an_answer_brings_the_row_back(world):
    threads, add = world
    add("task-report")
    threads["C1"] = [mail(ROBIN, "2026-03-01T09:00:00Z"), mail(ME, "2026-03-03T09:00:00Z"),
                     mail(ROBIN, "2026-03-03T16:02:18Z")]
    assert ledger_sync.wake_waiting() == ["task-report"]
    row = ledger.get_entry("task-report")
    assert row["type"] == "response_needed" and not ledger.waits_on_others(row)
    assert "Robin wrote on the thread" in row["last_action"] and "Robin owes the draft" in row["last_action"]
    assert "waiting_since" not in row
    assert ledger_sync.wake_waiting() == []


@pytest.mark.parametrize("message", [
    mail(ROBIN, "2026-03-01T09:00:00Z"),                                  # before the wait
    mail(ME, "2026-03-03T09:00:00Z"),                                     # the user's own
    mail(ROBIN, "2026-03-03T09:00:00Z", subject="Automatic reply: away"),
    mail(ROBIN, "2026-03-03T09:00:00Z", draft=True),
])
def test_what_is_no_answer_leaves_the_row_waiting(world, message):
    threads, add = world
    add("task-report")
    threads["C1"] = [message]
    assert ledger_sync.wake_waiting() == []
    assert ledger.get_entry("task-report")["type"] == "waiting"


def test_an_edit_of_the_row_does_not_hide_an_answer(world):
    threads, add = world
    add("task-report")
    assert ledger_sync.wake_waiting() == []
    ledger.set_last_action("task-report", "asked again")   # stamps updated_at now
    threads["C1"] = [mail(ROBIN, "2026-03-03T09:00:00Z")]
    assert ledger_sync.wake_waiting() == ["task-report"]


def test_one_unread_thread_stops_no_other(world, capsys):
    threads, add = world
    add("broken", conversation_id="C2")
    add("words", description="Waiting on Robin for the draft", conversation_id="C3")
    threads["C3"] = [mail(ROBIN, "2026-03-03T09:00:00Z")]
    threads["C2"] = OSError("no network")
    assert ledger_sync.wake_waiting() == ["words"]
    # Its words say others do the work; it is on the do-list all the same.
    assert not ledger.waits_on_others(ledger.get_entry("words"))
    assert "broken" in capsys.readouterr().err


def test_a_gmail_thread_wakes_its_row(world, monkeypatch):
    _, add = world
    add("gmail-row", conversation_id=None, gmail_thread_id="T1")
    monkeypatch.setattr(closure_scrubber, "_load_user_gmail_accounts", lambda: ["me@example.com"])
    monkeypatch.setattr(gmail_client, "get_thread", lambda account, tid: {"messages": [
        {"date": "Tue, 03 Mar 2026 09:00:00 +0000", "from": f"Robin <{ROBIN}>", "subject": "Re: x",
         "label_ids": ["INBOX"]}]})
    assert ledger_sync.wake_waiting() == ["gmail-row"]


def test_the_check_wakes_rows_with_auto_close_off(world, monkeypatch, tmp_path, capsys):
    threads, add = world
    add("task-report")
    threads["C1"] = [mail(ROBIN, "2026-03-03T09:00:00Z")]
    monkeypatch.setattr(ledger_sync, "_load_env", lambda: None)
    monkeypatch.setattr(ledger_sync, "_close_on", lambda: frozenset())
    monkeypatch.setattr(retry_policy, "TICK_BACKOFF_FILE", tmp_path / "backoff.json")
    ledger_sync.cmd_check(None)
    assert json.loads(capsys.readouterr().out)["woke"] == ["task-report"]
