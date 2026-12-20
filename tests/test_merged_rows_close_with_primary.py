"""A row merged into another (project_store item_merges) does not stand
alone again, open, when its primary closes: the close proposes the same for
each row that joined it. The owner decides the proposal like any other;
"Not done" keeps the row open and refuses that signal for it; an unmerge
ends the proposal. Made-up data only."""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

import pytest

EA_DIR = Path(tempfile.mkdtemp(prefix="ea-test-merged-close-"))
os.environ["EA_DIR"] = str(EA_DIR)
for sub in ("config", "state", "logs"):
    (EA_DIR / sub).mkdir(parents=True, exist_ok=True)
(EA_DIR / "config" / "user-profile.json").write_text(json.dumps(
    {"name": "Kit Example", "email": "kit.example@example.edu", "role": "Professor"}))

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "preprocessor"))
import closure  # noqa: E402
import ledger as ledger_mod  # noqa: E402
import project_store  # noqa: E402


@pytest.fixture
def db(monkeypatch, tmp_path):
    path = tmp_path / "ledger.db"
    monkeypatch.setattr(ledger_mod, "DB_PATH", path)
    monkeypatch.setattr(project_store, "DB_PATH", path)
    monkeypatch.setattr(project_store._ledger, "DB_PATH", path)
    monkeypatch.delenv("EA_RUN_ID", raising=False)
    ledger_mod._get_db().close()
    conn = project_store._get_db(path)
    for rid in ("response-older", "response-newer"):
        ledger_mod.add_entry(rid, "response_needed", f"Needs response: item {rid}",
                             from_email="lee.marlow@example.com", from_name="Lee Marlow",
                             conversation_id=f"CONV-{rid}")
    conn.commit()
    return conn


def _row(db, rid) -> dict:
    db.row_factory = sqlite3.Row
    return ledger_mod._row_to_dict(db.execute("SELECT * FROM ledger WHERE id=?", (rid,)).fetchone())


def _merge_and_close_primary(db):
    out = project_store.merge_items(db, "response-newer", "response-older", by="owner")
    assert out["ok"], out
    db.commit()
    res = closure.settle(db, "response-older", signal="user_stated", actor="owner",
                         note="answered by phone", evidence={"quote": "I answered Lee"})
    db.commit()
    assert res["action"] == "closed", res
    return res


def test_the_primarys_close_proposes_the_merged_rows_close(db):
    _merge_and_close_primary(db)
    assert _row(db, "response-older")["status"] == "completed"
    newer = _row(db, "response-newer")
    assert newer["status"] == "open"
    prop = newer["close_proposal"]
    assert prop["signal"] == closure.MERGED_WITH_PRIMARY
    assert "response-older" in prop["why"] and prop["evidence"] == {"with": "response-older"}


def test_the_owner_agrees_and_the_merged_row_closes(db):
    _merge_and_close_primary(db)
    res = closure.confirm(db, "response-newer", actor="owner")
    db.commit()
    assert res["action"] == "closed" and _row(db, "response-newer")["status"] == "completed"


def test_not_done_keeps_the_row_open_and_refuses_that_signal_for_it(db):
    _merge_and_close_primary(db)
    closure.reject(db, "response-newer", actor="owner")
    db.commit()
    row = _row(db, "response-newer")
    assert row["status"] == "open" and not row.get("close_proposal")
    again = closure.propose(db, "response-newer", signal=closure.MERGED_WITH_PRIMARY,
                            actor="owner", note="closed with response-older")
    assert again["action"] == "vetoed"


def test_an_unmerge_ends_the_proposal(db):
    _merge_and_close_primary(db)
    project_store.unmerge_item(db, "response-newer", actor="owner")
    db.commit()
    row = _row(db, "response-newer")
    assert row["status"] == "open" and not row.get("close_proposal")


def test_an_unmerged_or_already_closed_row_gets_no_proposal(db):
    out = project_store.merge_items(db, "response-newer", "response-older", by="owner")
    project_store.unmerge_item(db, "response-newer", actor="owner")
    db.commit()
    assert out["ok"]
    closure.settle(db, "response-older", signal="user_stated", actor="owner",
                   note="done", evidence={"quote": "done"})
    db.commit()
    assert not _row(db, "response-newer").get("close_proposal")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
