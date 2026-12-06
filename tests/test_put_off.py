"""Put off means put off (docs/webchat.md, Home items): Later, Later:
waiting on them and Not done each keep an item away until new mail on its
thread, its date, or (Not done, which names no date) a week, whichever
comes first; a part of an item shares its item's date. Pinned on a scratch
ledger with a pinned clock and made-up rows."""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

os.environ.setdefault("EA_DIR", tempfile.mkdtemp(prefix="ea-test-put-off-"))

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))

import closure  # noqa: E402
import ledger  # noqa: E402

NOW = "2026-11-20T17:00:00Z"
TODAY = date(2026, 11, 20)
MAIL = "2026-11-19T09:00:00Z"
BRIEF = {"last_inbound": MAIL, "subject": "Chairs for the lab"}


class _Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        base = datetime(2026, 11, 20, 17, 0, tzinfo=timezone.utc)
        return base.astimezone(tz) if tz else base.astimezone().replace(tzinfo=None)


@pytest.fixture
def led(tmp_path, monkeypatch):
    import resident_io as rio
    state = tmp_path / "state"
    state.mkdir()
    path = state / "obligations-ledger.db"
    conn = sqlite3.connect(str(path))
    conn.executescript(ledger.SCHEMA)
    for m in ledger.MIGRATIONS:
        try:
            conn.execute(m)
        except sqlite3.OperationalError:
            pass
    closure.ensure_schema(conn)
    conn.close()
    monkeypatch.setattr(ledger, "DB_PATH", path)
    monkeypatch.setattr(ledger, "_install_tree", lambda: tmp_path / "no-tree")
    monkeypatch.setattr(rio, "_owner_check", lambda: False)
    monkeypatch.setattr(ledger, "_is_owner", lambda: True)
    monkeypatch.setattr(ledger, "_row_written", lambda rid, created: None)
    monkeypatch.setattr(ledger, "_now", lambda: NOW)
    monkeypatch.setattr(closure, "_now", lambda: NOW)
    monkeypatch.setattr(ledger, "datetime", _Clock)
    monkeypatch.setattr(ledger, "local_today", lambda: TODAY)
    for var in ("EA_RUN_ID", "EA_PLUGIN_NAME", "EA_ROOM_PROJECT"):
        monkeypatch.delenv(var, raising=False)
    return path


def put(rid: str, **cols) -> None:
    meta = {"thread_brief": dict(BRIEF), **cols.pop("metadata", {})}
    row = {"type": "response_needed", "status": "open", "description": f"desc {rid}",
           "date_identified": "2026-11-18T09:00:00Z", "last_action": "", "notes": "",
           "conversation_id": f"conv-{rid}", "metadata": json.dumps(meta),
           "created_at": "2026-11-18T09:00:00Z", "updated_at": "2026-11-18T09:00:00Z", **cols}
    c = sqlite3.connect(str(ledger.DB_PATH))
    c.execute(f"INSERT INTO ledger (id, {', '.join(row)}) VALUES (?{', ?' * len(row)})", (rid, *row.values()))
    c.commit()
    c.close()


def get(rid: str) -> dict:
    return ledger.get_entry(rid)


def new_mail(rid: str, at: str) -> None:
    ledger.patch(rid, meta={"thread_brief": {**BRIEF, "last_inbound": at}}, actor="code:mail-sync",
                 verb="mail-sync", touch=False)


# ── Later and Later: waiting on them ──────────────────────────────────

@pytest.mark.parametrize("fields", [{"status": "snoozed", "snooze_until": "2026-11-27"},
                                    {"follow_up_after": "2026-11-27"}])
def test_later_records_the_mail_it_was_put_off_on(led, fields):
    put("response-a1")
    ledger.patch("response-a1", fields, actor="owner", surface="home")
    row = get("response-a1")
    assert row[ledger.PARKED] == {"at": NOW, "inbound": MAIL}
    assert ledger.parked_until(row, TODAY) == "2026-11-27" and ledger.put_off(row, TODAY) == "later"


def test_later_ends_on_new_mail_before_its_day(led):
    put("response-a2")
    ledger.patch("response-a2", {"status": "snoozed", "snooze_until": "2026-11-27"}, actor="owner")
    new_mail("response-a2", "2026-11-20T15:00:00Z")
    row = get("response-a2")
    assert ledger.woken_by_mail(row) and ledger.parked_until(row, TODAY) == ""
    back = ledger.resurrect_due_snoozed()
    assert [r["id"] for r in back] == ["response-a2"]
    row = get("response-a2")
    assert row["status"] == "open" and row["last_action"].startswith("2026-11-20: new mail came, open again.")


def test_later_ends_on_its_day_and_not_before_without_mail(led):
    put("response-a3")
    ledger.patch("response-a3", {"status": "snoozed", "snooze_until": "2026-11-21"}, actor="owner")
    assert ledger.resurrect_due_snoozed() == []
    assert ledger.parked_until(get("response-a3"), TODAY + timedelta(days=1)) == ""
    assert ledger.parked_until(get("response-a3"), TODAY) == "2026-11-21"


def test_a_snooze_from_before_the_mark_keeps_its_old_rule(led):
    """A row snoozed before this change has no mark: only its day ends it."""
    put("response-a4", status="snoozed", snooze_until="2026-11-27")
    new_mail("response-a4", "2026-11-20T15:00:00Z")
    assert ledger.parked_until(get("response-a4"), TODAY) == "2026-11-27"
    assert ledger.resurrect_due_snoozed() == []


def test_later_on_home_says_new_mail_brings_it_back_where_the_row_has_a_thread():
    import home_items as I
    assert I.LATER_MAIL_SAID.format(when="on Monday") == "Later. It comes back on Monday, or sooner if new mail arrives."
    assert I.LATER_SAID.format(when="tomorrow") == "Later. It comes back tomorrow."


# ── Not done ──────────────────────────────────────────────────────────

def _held(day: date, **kw) -> dict:
    row = {"id": "task-h1", "type": "task", "status": "open", "conversation_id": "conv-h1",
           "thread_brief": dict(BRIEF),
           "hold": {"at": f"{day.isoformat()}T12:00:00Z", "day": day.isoformat(), "inbound": MAIL, "by": "user"}}
    row.update(kw)
    return row


def test_not_done_holds_for_a_week_at_most():
    row = _held(TODAY)
    for later in range(7):
        assert ledger.put_off(row, TODAY + timedelta(days=later)) == "not_done", later
    assert ledger.hold_released(row, TODAY + timedelta(days=7)) == "week"
    assert ledger.put_off(row, TODAY + timedelta(days=7)) == ""


def test_not_done_ends_sooner_on_new_mail_or_its_date():
    mail = _held(TODAY, thread_brief={**BRIEF, "last_inbound": "2026-11-21T09:00:00Z"})
    assert ledger.hold_released(mail, TODAY + timedelta(days=1)) == "mail"
    dated = _held(TODAY, deadline=(TODAY + timedelta(days=5)).isoformat())
    assert ledger.hold_released(dated, TODAY + timedelta(days=3)) == "due"


# ── a group shares one date ───────────────────────────────────────────

def test_a_part_stays_away_with_its_item_and_comes_back_with_it():
    item = {"id": "item-g1", "type": "item", "status": "snoozed", "snooze_until": "2026-11-25",
            "parked": {"at": NOW, "inbound": MAIL}, "thread_brief": dict(BRIEF)}
    part = {"id": "response-g2", "type": "response_needed", "status": "open", "parent_id": "item-g1"}
    rows = {r["id"]: r for r in (item, part)}
    assert ledger.put_off(part, TODAY) == ""
    assert ledger.group_put_off(part, rows, TODAY) == "later"
    assert ledger.group_put_off(part, rows, date(2026, 11, 25)) == ""      # the item's day
    held = {"id": "item-g1", "type": "item", "status": "open",
            "hold": {"at": NOW, "day": TODAY.isoformat(), "inbound": "", "by": "user"}}
    assert ledger.group_put_off(part, {"item-g1": held, "response-g2": part}, TODAY) == "not_done"
    assert ledger.group_put_off(part, {"response-g2": part}, TODAY) == ""   # its item unread


def test_the_reply_queue_leaves_out_a_part_of_an_item_put_off():
    item = {"id": "item-g1", "type": "item", "status": "open",
            "hold": {"at": NOW, "day": TODAY.isoformat(), "inbound": "", "by": "user"}}
    part = {"id": "response-g2", "type": "response_needed", "status": "open", "parent_id": "item-g1",
            "conversation_id": "conv-g2", "date_identified": "2026-11-15T09:00:00Z",
            "source_message_id": "m-g2", "from_email": "kim@example.org",
            "thread_brief": {"last_inbound": "2026-11-15T09:00:00Z", "subject": "Chairs"}}
    alone = dict(part, id="response-g3", parent_id=None, conversation_id="conv-g3")
    got = ledger.reply_backlog([item, part, alone], TODAY, min_days=0)
    assert [e["id"] for e in got] == ["response-g3"]
