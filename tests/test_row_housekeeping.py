"""Housekeeping (preprocessor/row_housekeeping.py): which old rows are
read and why, what the model is shown, the actions it may give, the one
write a rewrite makes with the earlier notes kept and put back, the close
that is only a proposal, the questions' cap, the tell, and the switch.
Made-up rows, a pinned clock, every store in a temp dir."""
from __future__ import annotations

import json
import os
import sys
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

EA_DIR = Path(tempfile.mkdtemp(prefix="ea-test-housekeeping-"))
os.environ["EA_DIR"] = str(EA_DIR)
for sub in ("config", "state", "logs"):
    (EA_DIR / sub).mkdir(parents=True, exist_ok=True)
(EA_DIR / "config" / "user-profile.json").write_text(json.dumps(
    {"name": "Kit Example", "email": "kit.example@example.edu", "role": "Professor"}))

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "preprocessor"))
import closure_policy  # noqa: E402
import ledger as ledger_mod  # noqa: E402
import ledger_reconcile as lr  # noqa: E402
import owner_trust  # noqa: E402
import project_store  # noqa: E402
import remote_llm as rl  # noqa: E402
import row_housekeeping as hk  # noqa: E402

NOW = datetime(2026, 12, 7, 8, 30, tzinfo=timezone.utc)
TODAY = date(2026, 12, 7)


def _row(rid="t-bids", notes="The pier visit is scheduled for 2026-10-23. One bid is in at 29,595.", *,
         updated="2026-10-22T15:00:00Z", **kw):
    return {"id": rid, "type": "task", "status": "open", "description": "Get the pier bids", "notes": notes,
            "last_action": "", "date_identified": "2026-10-01T00:00:00Z", "updated_at": updated, **kw}


@pytest.fixture
def priv(tmp_path, monkeypatch):
    d = tmp_path / "private"
    d.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(d))
    monkeypatch.setattr(rl, "_owner", lambda: True)
    owner_trust.write_owner_file(d / rl.CONFIG_FILE, json.dumps({"housekeeping": "nightly"}).encode(), mode=0o600)
    return d


@pytest.fixture
def db(monkeypatch, tmp_path):
    path = tmp_path / "ledger.db"
    monkeypatch.setattr(ledger_mod, "DB_PATH", path)
    monkeypatch.setattr(project_store, "DB_PATH", path)
    monkeypatch.setattr(project_store._ledger, "DB_PATH", path)
    ledger_mod._get_db().close()
    conn = project_store._get_db(path)
    conn.execute("INSERT INTO projects (id,name,domain,status,aliases,created_at,updated_at) "
                 "VALUES ('garage','Garage repair','home','active','',?,?)",
                 ("2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"))
    for ts, kind, text in (("2026-10-10T09:00:00Z", "note", "The drawings came."),
                           ("2026-10-24T09:00:00Z", "note", "The visit took place; the second bid is 31,000.")):
        conn.execute("INSERT INTO project_events (project_id, ts, kind, text) VALUES ('garage', ?, ?, ?)",
                     (ts, kind, text))
    conn.commit()
    return conn


# ── which rows ───────────────────────────────────────────────────────

def test_the_days_a_text_names_with_a_year_or_the_nearest_one():
    w = date(2026, 10, 22)
    assert hk.named_days("visit 2026-10-23, call Oct 29, review December 7, 2026 and Dec7", w) == [
        date(2026, 10, 23), date(2026, 10, 29), date(2026, 12, 7), date(2026, 12, 7)]
    assert hk.named_days("due Jan 11", date(2026, 12, 1)) == [date(2027, 1, 11)]      # the nearest January
    assert hk.named_days("May 2027 budget, 3:00 to 3:30, v2026-13-40, Marc 5", w) == []


def test_a_row_is_read_for_a_passed_day_its_own_date_or_its_age():
    assert hk.stale(_row(), TODAY) == "date_passed"
    assert hk.passed_days(_row(), TODAY) == [date(2026, 10, 23)]
    # a day named that was already past when the notes were written says nothing
    assert hk.stale(_row(notes="The drawings came on 2026-10-20."), TODAY) == ""
    assert hk.stale(_row(notes="Waiting on bids.", deadline="2026-11-15"), TODAY) == "overdue"
    assert hk.stale(_row(notes="Waiting on bids.", updated="2026-09-01T00:00:00Z"), TODAY) == "old"
    # near misses: worked on lately, not open, an item, a part, a kept row, no words to tidy
    for near in (_row(updated="2026-11-30T00:00:00Z"), _row(status="snoozed"), _row(type="item"),
                 _row(parent_id="i1"), _row(rid="kept-abc"), _row(notes="")):
        assert hk.stale(near, TODAY) == "", near
    # read lately: it waits, unless it was worked on since
    assert hk.stale(_row(), TODAY, read_at=date(2026, 11, 30)) == ""
    assert hk.stale(_row(), TODAY, read_at=date(2026, 11, 1)) == "date_passed"
    assert hk.stale(_row(updated="2026-11-20T00:00:00Z", notes="Call on 2026-11-25."), TODAY,
                    read_at=date(2026, 11, 19)) == "date_passed"


def test_the_pick_takes_passed_days_first_then_the_longest_untouched_up_to_its_cap():
    rows = [_row("old", notes="Waiting.", updated="2026-08-01T00:00:00Z"),
            _row("due", notes="Waiting.", deadline="2026-11-15"), _row("b"),
            _row("a", updated="2026-10-01T00:00:00Z", notes="Visit on Oct 5."), _row("fresh", updated="2026-12-01T00:00:00Z")]
    assert [(r["id"], w) for r, w in hk.pick(rows, TODAY, {})] == [
        ("a", "date_passed"), ("b", "date_passed"), ("due", "overdue"), ("old", "old")]
    assert [r["id"] for r, _w in hk.pick(rows, TODAY, {"rows": {"a": "2026-12-01T00:00:00Z"}}, cap=2)] == ["b", "due"]


# ── what the model reads, and what it may answer ─────────────────────

def test_the_prompt_holds_the_rows_and_the_journal_since_and_no_id(db):
    project_store.link_ledger = getattr(project_store, "link_ledger", None)
    db.execute("INSERT INTO project_ledger (project_id, ledger_id) VALUES ('garage', 't-bids')")
    db.commit()
    picked = [(_row(), "date_passed"), (_row("t-loose", notes="Call on 2026-11-01."), "date_passed")]
    gs = hk.groups(picked, db)
    g = next(x for x in gs if x["project"] == "garage")
    assert [e["text"] for e in g["journal"]] == ["The visit took place; the second bid is 31,000."]   # since the row
    assert next(x for x in gs if not x["project"])["journal"] == []
    items = hk.items_for(g, TODAY)
    assert items[0]["ref"] == "R1" and items[0]["days_passed"] == ["2026-10-23"] and "id" not in items[0]
    prompt = hk.prompt_for(g, items, now=NOW)
    assert "t-bids" not in prompt and "the project Garage repair" in prompt and "Monday 2026-12-07" in prompt
    assert "The visit took place" in prompt and "never guess one" in prompt


def test_an_answer_is_read_strictly():
    items = [{"ref": "R1"}, {"ref": "R2"}]
    text = "Here: " + json.dumps({"rows": [
        {"ref": "R1", "action": "Rewrite", "notes": " New notes. ", "why": "the  visit passed", "question": ""},
        {"ref": "R1", "action": "close", "why": "twice"}, {"ref": "R9", "action": "keep"},
        {"ref": "R2", "action": "delete"}]})
    assert hk.parse(text, items) == [{"ref": "R1", "action": "rewrite", "notes": "New notes.",
                                      "why": "the visit passed", "question": ""}]
    assert hk.parse("no json", items) == []


def test_a_rewrite_is_refused_when_empty_too_long_the_same_or_a_gutting():
    old = 'On Oct 3 the user said: "Three bids, no more." ' + "The pier visit is scheduled. " * 12
    assert hk.owner_copies(old) == 'On Oct 3 the user said: "Three bids, no more." '
    assert hk.refused(old, "  ") == "no words" and hk.refused(old, "x" * (hk.NOTES_MAX + 1)) == "too long"
    assert hk.refused(old, "The pier visit is scheduled. " * 12) == "no change"
    assert hk.refused(old, "Visit done.") == "drops most of the notes"
    assert hk.refused("Visit on Oct 23.", "The Oct 23 visit has passed.") == ""
    assert hk.refused(old, "The pier visit took place on Oct 23. " * 4) == ""


# ── the writes ───────────────────────────────────────────────────────

def test_a_rewrite_changes_the_notes_alone_keeps_the_old_ones_and_undo_puts_them_back(db, priv):
    old = 'On Oct 3 the user said: "Three bids, no more." The pier visit is scheduled for 2026-10-23.'
    ledger_mod.add_entry("t-bids", "task", "Get the pier bids", notes=old)
    before = ledger_mod.get_entry("t-bids")
    assert hk._rewrite(before, "The pier visit took place on 2026-10-23. A second bid came at 31,000.",
                       "the journal shows the visit", NOW)
    row = ledger_mod.get_entry("t-bids")
    assert row["notes"] == ('On Oct 3 the user said: "Three bids, no more." The pier visit took place on '
                            "2026-10-23. A second bid came at 31,000.")
    assert row["housekeeping"] == {"at": "2026-12-07T08:30:00Z", "was": old, "why": "the journal shows the visit"}
    for k in ("status", "deadline", "type", "description", "updated_at", "last_action"):
        assert row.get(k) == before.get(k), k                                # not work on the row
    assert hk.undo("t-bids") == {"ok": True, "said": "The earlier notes are back."}
    row = ledger_mod.get_entry("t-bids")
    assert row["notes"] == old and "housekeeping" not in row
    assert hk.undo("t-bids")["ok"] is False and hk.undo("no-such-row")["ok"] is False


def test_a_night_rewrites_proposes_asks_and_tells_within_its_caps(db, priv, monkeypatch):
    ids = ["t-a", "t-b", "t-c", "t-d", "t-e", "t-f"]
    for rid in ids:
        ledger_mod.add_entry(rid, "task", f"Get the pier bids {rid}", notes="The pier visit is scheduled for 2026-10-23.")
    db.execute("UPDATE ledger SET updated_at = '2026-10-22T15:00:00Z', created_at = '2026-10-01T00:00:00Z'")
    db.commit()
    seen = []

    def judge(prompt):
        seen.append(prompt)
        return json.dumps({"rows": [
            {"ref": "R1", "action": "rewrite", "notes": "The pier visit took place on 2026-10-23.", "why": "the visit passed"},
            {"ref": "R2", "action": "close", "why": "the journal shows the repair done"},
            {"ref": "R3", "action": "ask", "why": "nothing shows it", "question": "Did the visit happen?"},
            {"ref": "R4", "action": "ask", "why": "nothing shows it", "question": "Is the second bid in?"},
            {"ref": "R5", "action": "ask", "why": "nothing shows it", "question": "Still needed?"},
            {"ref": "R6", "action": "ask", "why": "nothing shows it", "question": "One too many?"}]}), 0.02
    proposed = []
    monkeypatch.setattr(hk, "_propose", lambda rid, why: proposed.append((rid, why)) or {"action": "proposed"})
    rec = hk.run(now=NOW, judge=judge, store_conn=db, kept=lambda rows: set())
    assert len(seen) == 1 and rec["read"] == ids and rec["cost_usd"] == 0.02
    assert [x["id"] for x in rec["rewritten"]] == ["t-a"] and proposed == [("t-b", "the journal shows the repair done")]
    assert ledger_mod.get_entry("t-a")["notes"] == "The pier visit took place on 2026-10-23."
    assert ledger_mod.get_entry("t-b")["status"] == "open"                    # a proposal, never a close
    assert [x["id"] for x in rec["asked"]] == ["t-c", "t-d", "t-e"] and rec["waiting"] == 1   # three questions a night
    st = hk.load_state()["rows"]
    assert set(st) == {"t-a", "t-b", "t-c", "t-d", "t-e"}                    # the fourth question's row is read again
    assert [r["id"] for r, _w in hk.pick(ledger_mod.get_open_entries(), TODAY, hk.load_state())] == ["t-f"]
    text = hk.tell_text(rec)
    assert text.splitlines()[0] == "Housekeeping: I read 6 old items last night."
    assert "- Get the pier bids t-a: the visit passed" in text and "- Get the pier bids t-c: Did the visit happen?" in text
    assert "One too many?" not in text and "These look done." in text
    kept = hk.stored(rec)
    assert kept["rewritten"] == ["t-a"] and "pier" not in json.dumps(kept)   # the store: ids and counts only
    # a dry run writes nothing; a kept row is never sent; a failed check sends none
    dry = hk.run(now=NOW, judge=judge, store_conn=db, kept=lambda rows: set(), dry_run=True, state={"rows": {}})
    assert [x["id"] for x in dry["proposed"]] == ["t-b"] and hk.load_state()["rows"] == st
    assert dry["refused"] == [{"id": "t-a", "title": "Get the pier bids t-a", "why": "no change", "question": ""}]
    hidden = hk.run(now=NOW, judge=judge, store_conn=db, kept=lambda rows: {r["id"] for r in rows}, state={"rows": {}})
    assert hidden["read"] == [] and len(seen) == 2

    def broken(rows):
        raise RuntimeError("no index")
    assert hk.run(now=NOW, judge=judge, store_conn=db, kept=broken, state={"rows": {}})["read"] == []
    assert hk.tell_text({"read": ["x"], "kept": [{"id": "x"}]}) == ""


def test_the_switch_is_off_by_default_and_its_signal_only_proposes(priv, monkeypatch):
    assert hk.active() and "housekeeping" in rl.SWITCHES and rl._off()["housekeeping"] == "off"
    assert hk.SIGNAL in closure_policy.LLM_LOOP
    owner_trust.write_owner_file(priv / rl.CONFIG_FILE, json.dumps({"reconcile": "nightly"}).encode(), mode=0o600)
    assert not hk.active() and hk.night() is None
    ran = []
    monkeypatch.setattr(hk, "night", lambda: ran.append(1) or {"read": []})
    monkeypatch.setattr(lr, "active", lambda: False)
    assert lr.main(["run"]) == 0 and ran == [1]            # the reconcile's cron line runs it, the reconcile off
    assert lr.main(["run", "--dry-run"]) == lr.EXIT_OFF and ran == [1]


def test_on_the_web_chat_what_changed_goes_to_the_light_and_only_the_questions_post(monkeypatch):
    """Where the status light carries the housekeeping, what was rewritten
    and what looks done is a history entry (a `housekeeping` report) and
    only the questions, which want his words, post; elsewhere the one
    message posts whole."""
    import chat_notify
    rec = {"read": ["t-a", "t-b", "t-c"], "rewritten": [{"id": "t-a", "title": "A made-up row", "why": "the day passed"}],
           "proposed": [], "asked": [{"id": "t-c", "title": "Another made-up row", "question": "Did it happen?"}]}
    sent = []
    monkeypatch.setattr(hk, "_post", lambda text, light=False: sent.append((light, text)))
    monkeypatch.setattr(chat_notify, "light_carries", lambda kind: kind == "housekeeping")
    hk.tell(rec)
    assert [light for light, _t in sent] == [True, False]
    assert "A made-up row: the day passed" in sent[0][1] and "Did it happen?" not in sent[0][1]
    assert "Did it happen?" in sent[1][1] and "the day passed" not in sent[1][1]
    sent.clear()
    hk.tell({**rec, "asked": []})
    assert [light for light, _t in sent] == [True]  # nothing to ask: no post
    sent.clear()
    monkeypatch.setattr(chat_notify, "light_carries", lambda kind: False)  # Slack
    hk.tell(rec)
    assert sent == [(False, hk.tell_text(rec))]


@pytest.mark.parametrize("state, code", [("paused", 0), ("unreadable", 1)])
def test_a_pause_holds_the_housekeeping_started_on_its_own(priv, monkeypatch, capsys, state, code):
    import ea_config
    ran = []
    monkeypatch.setattr(hk, "run", lambda **kw: ran.append(kw["dry_run"]) or {"read": []})
    monkeypatch.setattr(ea_config, "scheduled_pause", lambda: (state, "the line."))
    assert hk.main(["run"]) == code
    assert ran == [] and capsys.readouterr().out == "row_housekeeping: the line.\n"
    hk.main(["run", "--dry-run"])
    assert ran == [True], "a dry run by hand reads"
