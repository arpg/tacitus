"""May belong with (preprocessor/same_matter.py): a new mail row that may
be a new chain of an open row's matter carries an offer naming that row;
the owner answers Same matter (one item) or Not the same on Home; every
offer and answer is recorded for the next measurement. Also the merge and
unmerge verbs of the project store, and Home keeping a merged row off its
reply list. Made-up data only."""
from __future__ import annotations

import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

EA_DIR = Path(tempfile.mkdtemp(prefix="ea-test-same-matter-"))
os.environ["EA_DIR"] = str(EA_DIR)
for sub in ("config", "state", "logs"):
    (EA_DIR / sub).mkdir(parents=True, exist_ok=True)
(EA_DIR / "config" / "user-profile.json").write_text(json.dumps(
    {"name": "Kit Example", "email": "kit.example@example.edu", "role": "Professor"}))

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "preprocessor"))
sys.path.insert(0, str(ROOT / "tests"))
import home_fixtures as F  # noqa: E402
import home_items as I  # noqa: E402
import home_screen as H  # noqa: E402
import ledger as ledger_mod  # noqa: E402
import owner_trust  # noqa: E402
import project_store  # noqa: E402
import remote_llm as rl  # noqa: E402
import same_matter as sm  # noqa: E402
import web_thread_state as wts  # noqa: E402

OWN = {"kit.example@example.edu"}
NOW = datetime(2026, 3, 10, 15, 0, tzinfo=timezone.utc)
LEE = "lee.marlow@example.com"
DANA = "dana.quill@example.org"
HARBOR = "harbor-survey"


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
def db(monkeypatch, tmp_path):
    path = tmp_path / "ledger.db"
    monkeypatch.setattr(ledger_mod, "DB_PATH", path)
    monkeypatch.setattr(project_store, "DB_PATH", path)
    monkeypatch.setattr(project_store._ledger, "DB_PATH", path)
    monkeypatch.delenv("EA_RUN_ID", raising=False)
    ledger_mod._get_db().close()
    conn = project_store._get_db(path)
    conn.execute("INSERT INTO projects (id,name,domain,status,created_at,updated_at) VALUES (?,?,?,?,?,?)",
                 (HARBOR, "Harbor survey", "research", "active", _iso(NOW), _iso(NOW)))
    conn.commit()
    return conn


def _add(db, entry_id, *, made, frm=LEE, conv="", type_="response_needed", status="open",
         people=()):
    ledger_mod.add_entry(entry_id, type_, f"Needs response: item {entry_id}", from_email=frm,
                         from_name="Lee Marlow", conversation_id=conv or f"CONV-{entry_id}")
    meta = {}
    if people:
        meta["thread_brief"] = {"conversation_id": conv or f"CONV-{entry_id}", "messages": [
            {"from": p, "own": False, "received": _iso(made), "gist": "a made-up line"} for p in people]}
    db.execute("UPDATE ledger SET created_at=?, status=?, metadata=? WHERE id=?",
               (_iso(made), status, json.dumps(meta), entry_id))
    db.commit()


def _row(db, entry_id) -> dict:
    db.row_factory = __import__("sqlite3").Row
    return ledger_mod._row_to_dict(db.execute("SELECT * FROM ledger WHERE id=?", (entry_id,)).fetchone())


def _events(db, entry_id, kind):
    return [(r[0], json.loads(r[1] or "{}")) for r in db.execute(
        "SELECT actor, evidence FROM ledger_events WHERE entry_id=? AND kind=? ORDER BY seq",
        (entry_id, kind))]


# ── the rule ──────────────────────────────────────────────────────────

def _offer(db, x, **kw):
    rows = [_row(db, r[0]) for r in db.execute("SELECT id FROM ledger")]
    links = kw.pop("links", {})
    return sm.offer_for(_row(db, x), rows, links=links, own=OWN, **kw)


def test_a_new_chain_from_the_same_sender_names_the_open_row(db):
    _add(db, "response-older", made=NOW - timedelta(days=2))
    _add(db, "response-newer", made=NOW)
    assert _offer(db, "response-newer") == {"with": "response-older", "why": "sender"}
    # the older row offers nothing: the offer goes from the newer chain to the older row
    assert _offer(db, "response-older") is None


def test_what_takes_no_offer(db):
    _add(db, "response-older", made=NOW - timedelta(days=2))
    _add(db, "response-newer", made=NOW)
    # a row made more than DAYS before
    db.execute("UPDATE ledger SET created_at=? WHERE id='response-older'",
               (_iso(NOW - timedelta(days=sm.DAYS + 1)),))
    assert _offer(db, "response-newer") is None
    db.execute("UPDATE ledger SET created_at=? WHERE id='response-older'", (_iso(NOW - timedelta(days=2)),))
    # the same thread is one chain, not two
    db.execute("UPDATE ledger SET conversation_id='CONV-response-newer' WHERE id='response-older'")
    assert _offer(db, "response-newer") is None
    db.execute("UPDATE ledger SET conversation_id='CONV-older' WHERE id='response-older'")
    # a closed row
    db.execute("UPDATE ledger SET status='completed' WHERE id='response-older'")
    assert _offer(db, "response-newer") is None
    db.execute("UPDATE ledger SET status='open' WHERE id='response-older'")
    # a merged row, either side
    assert _offer(db, "response-newer", merged={"response-older"}) is None
    assert _offer(db, "response-newer", merged={"response-newer"}) is None
    # the owner's own address is no sender to match on
    db.execute("UPDATE ledger SET from_email=? WHERE id IN ('response-older','response-newer')",
               (next(iter(OWN)),))
    assert _offer(db, "response-newer") is None
    db.commit()


def test_a_row_the_assistant_wrote_takes_no_offer(db):
    _add(db, "response-older", made=NOW - timedelta(days=1))
    _add(db, "seminar-plan", made=NOW, type_="task")
    assert _offer(db, "seminar-plan") is None


def test_a_project_match_needs_a_person_both_rows_share(db):
    _add(db, "response-older", made=NOW - timedelta(days=1), frm=DANA)
    _add(db, "response-newer", made=NOW)
    links = {"response-older": {HARBOR}, "response-newer": {HARBOR}}
    assert _offer(db, "response-newer", links=links) is None       # same project, no shared person
    db.execute("UPDATE ledger SET metadata=? WHERE id='response-older'", (json.dumps({"thread_brief": {
        "conversation_id": "CONV-response-older",
        "messages": [{"from": DANA, "own": False}, {"from": LEE, "own": False}]}}),))
    assert _offer(db, "response-newer", links=links) == {"with": "response-older", "why": "project"}


def test_the_offer_names_one_row_both_ways_first_then_the_newest(db):
    _add(db, "response-a", made=NOW - timedelta(days=3))
    _add(db, "response-b", made=NOW - timedelta(days=1))
    _add(db, "response-new", made=NOW)
    assert _offer(db, "response-new")["with"] == "response-b"          # the newest by sender
    links = {"response-a": {HARBOR}, "response-new": {HARBOR}}
    assert _offer(db, "response-new", links=links) == {"with": "response-a", "why": "both"}


# ── the pass, the answer, the count ───────────────────────────────────

def test_the_pass_writes_one_offer_with_its_event_and_a_dry_run_writes_none(db, monkeypatch):
    monkeypatch.setattr(sm, "_own", lambda: OWN)
    _add(db, "response-older", made=NOW - timedelta(days=2))
    _add(db, "response-newer", made=NOW - timedelta(hours=1))
    got = sm.run(db, now=NOW, dry_run=True)
    assert got["offers"] == [{"id": "response-newer", "with": "response-older", "why": "sender"}]
    assert sm.record(_row(db, "response-newer")) is None
    got = sm.run(db, now=NOW)
    rec = sm.record(_row(db, "response-newer"))
    assert rec == {"with": "response-older", "why": "sender", "at": _iso(NOW)}
    ev = _events(db, "response-newer", "update")
    assert [(a, e.get("verb")) for a, e in ev][-1] == (sm.ACTOR, sm.VERB)
    # the offer is code's: no work on the row
    import item_change
    assert not item_change.is_work(sm.ACTOR, "update", ev[-1][1])
    # once offered, never again
    assert sm.run(db, now=NOW + timedelta(minutes=10))["offers"] == []


def test_same_matter_makes_one_item_and_records_whose_answer_it_was(db):
    _add(db, "response-older", made=NOW - timedelta(days=2))
    _add(db, "response-newer", made=NOW - timedelta(hours=1))
    sm.run(db, now=NOW, own=OWN)
    out = sm.answer(db, "response-newer", sm.SAME, actor="owner", surface="home", now=NOW)
    db.commit()
    assert out == {"ok": True, "id": "response-newer", "with": "response-older", "answer": "same", "by": "owner"}
    assert project_store.merged_into(db) == {"response-newer": "response-older"}
    m = db.execute("SELECT entity, auto FROM item_merges WHERE merged_id='response-newer'").fetchone()
    assert tuple(m) == ("owner", 0)
    assert _events(db, "response-newer", "merged") == [("owner", {
        "into": "response-older", "by": "owner"})]
    rec = sm.record(_row(db, "response-newer"))
    assert (rec["answer"], rec["by"]) == ("same", "owner")
    assert sm.live(_row(db, "response-newer"), {"response-older": _row(db, "response-older")}) is None
    rep = sm.report(db, days=7, now=NOW + timedelta(hours=1))
    assert (rep["offers"], rep["same"], rep["apart"], rep["by"]) == (1, 1, 0, {"same:owner": 1})


def test_not_the_same_keeps_them_apart_for_good(db):
    _add(db, "response-older", made=NOW - timedelta(days=2))
    _add(db, "response-newer", made=NOW - timedelta(hours=1))
    sm.run(db, now=NOW, own=OWN)
    assert sm.answer(db, "response-newer", sm.APART, actor="owner", now=NOW)["ok"]
    db.commit()
    assert project_store.merged_into(db) == {}
    assert sm.record(_row(db, "response-newer"))["answer"] == "apart"
    assert sm.run(db, now=NOW + timedelta(hours=1), own=OWN)["offers"] == []
    rep = sm.report(db, days=7, now=NOW + timedelta(hours=1))
    assert (rep["offers"], rep["apart"], rep["open"]) == (1, 1, 0)


def test_an_answer_needs_an_offer_and_an_open_row(db):
    _add(db, "response-older", made=NOW - timedelta(days=2))
    _add(db, "response-newer", made=NOW - timedelta(hours=1))
    assert not sm.answer(db, "response-newer", sm.SAME, actor="owner")["ok"]
    sm.run(db, now=NOW, own=OWN)
    db.execute("UPDATE ledger SET status='completed' WHERE id='response-older'")
    got = sm.answer(db, "response-newer", sm.SAME, actor="owner")
    assert not got["ok"] and "closed" in got["error"]
    assert project_store.merged_into(db) == {}


def test_an_unmerge_records_its_event_and_the_row_takes_no_offer_again(db):
    _add(db, "response-older", made=NOW - timedelta(days=2))
    _add(db, "response-newer", made=NOW - timedelta(hours=1))
    assert project_store.merge_items(db, "response-newer", "response-older", by="assistant",
                                     actor="cli:chat", quote="those two are one")["ok"]
    db.commit()
    again = project_store.merge_items(db, "response-newer", "response-older", by="assistant")
    assert not again["ok"] and "already" in again["error"]
    project_store.unmerge_item(db, "response-newer", actor="cli:chat")
    db.commit()
    assert [k for k, _ in _events(db, "response-newer", "unmerged")] == ["cli:chat"]
    assert db.execute("SELECT count(*) FROM merge_vetoes WHERE merged_id='response-newer'").fetchone()[0] == 1
    assert sm.run(db, now=NOW, own=OWN)["offers"] == []


def test_a_merge_never_loops_or_lands_on_a_closed_or_merged_row(db):
    for i, rid in enumerate(("response-a", "response-b", "response-c")):
        _add(db, rid, made=NOW - timedelta(days=3 - i))
    assert project_store.merge_items(db, "response-b", "response-a", by="owner")["ok"]
    assert not project_store.merge_items(db, "response-c", "response-b", by="owner")["ok"]
    assert not project_store.merge_items(db, "response-a", "response-a", by="owner")["ok"]
    db.execute("UPDATE ledger SET status='completed' WHERE id='response-a'")
    assert not project_store.merge_items(db, "response-c", "response-a", by="owner")["ok"]


# ── the switch and the callers ────────────────────────────────────────

@pytest.fixture
def priv(tmp_path, monkeypatch):
    d = tmp_path / "private"
    d.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(d))
    monkeypatch.setattr(rl, "_owner", lambda: True)
    monkeypatch.setattr(rl, "_breaker", lambda *a: None)
    return d


def test_on_by_default_off_by_its_setting_and_only_for_the_owner(priv, monkeypatch):
    assert sm.active()
    owner_trust.write_owner_file(priv / rl.CONFIG_FILE, json.dumps({"merge_offer": "off"}).encode(),
                                 mode=0o600)
    assert not sm.active()
    assert sm.after_run() is None
    owner_trust.write_owner_file(priv / rl.CONFIG_FILE, b"{}", mode=0o600)
    monkeypatch.setattr(rl, "_owner", lambda: False)
    assert not sm.active()


def test_a_failed_pass_never_fails_its_caller(priv, monkeypatch, capsys):
    def broken(**kw):
        raise RuntimeError("made-up failure")
    monkeypatch.setattr(sm, "run", broken)
    assert sm.after_run() is None
    assert "the pass failed" in capsys.readouterr().err


def test_the_offer_pass_follows_the_project_link_at_intake():
    src = (ROOT / "preprocessor" / "preprocess.py").read_text()
    main = src[src.index('if __name__ == "__main__":'):]
    assert main.index("same_matter.after_run()") > main.index("project_intake.after_run()")
    rec = (ROOT / "preprocessor" / "ledger_reconcile.py").read_text()
    body = rec[rec.index("def _intake_pass"):rec.index("def run(")]
    assert body.index("same_matter.after_run(") > body.index("project_intake.after_run(")


# ── Home ──────────────────────────────────────────────────────────────

def _offered(src, why="sender"):
    """response-r2 may belong with response-r1, made two days before it."""
    day = (datetime.now(F.ZONE) - timedelta(days=2)).date().isoformat()
    src.rows["response-r1"]["created_at"] = f"{day}T10:00:00Z"
    src.rows["response-r2"][sm.KEY] = {"with": "response-r1", "why": why, "at": "2026-03-10T15:00:00Z"}
    return src


def test_the_item_says_what_it_may_belong_with_and_offers_both_answers():
    src = _offered(F.sources())
    f = I.find(src, "reply:response-r2")
    I.shape(f, src)
    line = next(x for x in f.brief["standing"] if x.startswith("It may belong with"))
    assert '"Needs response: Seminar date"' in line and "the same sender wrote it" in line
    assert "—" not in line and "–" not in line
    it = I.item(src, "reply:response-r2")
    got = [c["id"] for c in it["choices"]]
    assert got.index("same_matter") < got.index("not_same") < got.index("not_mine")
    assert got[-1] == "start"   # Ask stays the last choice
    # nothing on the item with no offer, an answered offer, or a closed other row
    assert "same_matter" not in [c["id"] for c in I.item(F.sources(), "reply:response-r2")["choices"]]
    src.rows["response-r2"][sm.KEY]["answer"] = "apart"
    assert "same_matter" not in [c["id"] for c in I.item(src, "reply:response-r2")["choices"]]
    src = _offered(F.sources())
    src.rows["response-r1"]["status"] = "completed"
    assert "same_matter" not in [c["id"] for c in I.item(src, "reply:response-r2")["choices"]]


def test_a_kept_row_shows_no_offer():
    src = _offered(F.sources())
    src.rows["response-r1"]["keep_level"] = "local"
    it = I.item(src, "reply:response-r2")
    assert "same_matter" not in [c["id"] for c in it["choices"]]
    assert not any(x.startswith("It may belong") for x in it["brief"]["standing"])


class _Run:
    def __init__(self, monkeypatch):
        self.calls = []
        monkeypatch.setattr(wts, "RUN", self)

    def __call__(self, script, *args):
        self.calls.append((script, *args))
        return {"ok": True, "_exit": 0}


def _home(src):
    fe = type("FE", (), {"store": None, "home_changed": lambda self: None})()
    meta: dict = {}
    fe.store = type("S", (), {"home_get": lambda self, n: json.loads(json.dumps(meta.get(n) or {})),
                              "home_set": lambda self, n, v: meta.__setitem__(n, v)})()
    clock = [F.at(13, 10)]
    return H.Home(fe, clock=lambda: clock[0], sources=lambda tz: src, background=False), clock


@pytest.mark.parametrize("choice,said", [("same_matter", "same"), ("not_same", "apart")])
def test_each_answer_waits_for_its_undo_then_writes_the_owners_answer(monkeypatch, choice, said):
    run = _Run(monkeypatch)
    src = _offered(F.sources())
    h, clock = _home(src)
    out, _ = h.acts.act("reply:response-r2", choice)
    assert out["ok"] and out["undo"] and run.calls == []
    assert out["said"] == (I.SAME_SAID if choice == "same_matter" else I.NOT_SAME_SAID)
    clock[0] += I.UNDO_S + 1
    h.acts.commit_due()
    assert run.calls == [("project_store.py", "same-matter", "--ledger-id", "response-r2", said,
                          *I.OWNER_ON_HOME)]


def test_an_undone_answer_writes_nothing(monkeypatch):
    run = _Run(monkeypatch)
    h, clock = _home(_offered(F.sources()))
    out, _ = h.acts.act("reply:response-r2", "same_matter")
    assert h.acts.undo(out["undo"])["ok"]
    clock[0] += I.UNDO_S + 1
    h.acts.commit_due()
    assert run.calls == []


def test_a_merged_row_is_off_homes_reply_list():
    rows = [{"id": f"response-r{i}", "status": "open", "type": "response_needed", "conversation_id": f"c{i}",
             "source_message_id": f"m{i}", "date_identified": "2026-03-01T10:00:00Z", "from_email": LEE}
            for i in (1, 2)]
    today = datetime(2026, 3, 10).date()
    both = {e["id"] for e in ledger_mod.reply_backlog(rows, today, draft_convs=None, min_days=0)}
    assert both == {"response-r1", "response-r2"}
    rows[1]["merged_into"] = "response-r1"
    assert {e["id"] for e in ledger_mod.reply_backlog(rows, today, draft_convs=None, min_days=0)} == \
        {"response-r1"}


def test_homes_ledger_read_marks_a_row_merged_into_an_open_row(db, monkeypatch):
    _add(db, "response-older", made=NOW - timedelta(days=2))
    _add(db, "response-newer", made=NOW - timedelta(days=1))
    project_store.merge_items(db, "response-newer", "response-older", by="owner")
    db.commit()
    _, rows, _ = H._ledger_reads(F.ZONE, NOW.timestamp())
    assert rows["response-newer"]["merged_into"] == "response-older"
    assert "merged_into" not in rows["response-older"]


def test_the_project_store_verb_answers_the_offer(db, capsys):
    import argparse
    _add(db, "response-older", made=NOW - timedelta(days=2))
    _add(db, "response-newer", made=NOW - timedelta(hours=1))
    sm.run(db, now=NOW, own=OWN)
    args = argparse.Namespace(ledger_id="response-newer", said="same", actor="owner", surface="home")
    assert project_store.cmd_same_matter(args) == 0
    assert json.loads(capsys.readouterr().out)["answer"] == "same"
    assert project_store.merged_into(db) == {"response-newer": "response-older"}
    args = argparse.Namespace(ledger_id="response-older", said="apart", actor="owner", surface="home")
    assert project_store.cmd_same_matter(args) == 1                 # no offer on it
