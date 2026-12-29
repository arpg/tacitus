"""The owner's privacy rules hold for every list a scheduled run reads: the
open rows of the ledger (mail_privacy.sync_levels writes the label a
resident process goes by) and the lists of the briefing file. Every name,
address and line here is invented."""
import contextlib
import io
import json
import sqlite3
import sys
import types
from datetime import datetime
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(1, str(REPO))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import case_surface  # noqa: E402
import item_context as ic  # noqa: E402
import keep_gate  # noqa: E402
import ledger  # noqa: E402
import mail_privacy as mp  # noqa: E402
import privacy_rules as pr  # noqa: E402
import project_store  # noqa: E402
from test_accounts_no_change import pp, world  # noqa: E402,F401
from test_keep_gate import KIM, LEE, store  # noqa: E402,F401


def _rule(level="local", match=f"person:{KIM}"):
    """The owner's rules, made as the lanes make them; None: no rule."""
    import preferences as prefs
    data = {"version": 1, "rules": [], "calibration": []}
    pr.seed(data)
    if level:
        prefs.add_rule(data, kind="instruction", scopes=["privacy"], text="Mail from Kim stays private.", quote="x",
                       source="chat", match=match, level=level, date_str="2026-11-01")
    pr.change(lambda d: d.update(rules=data["rules"]))
    pr.reset()


@pytest.fixture
def rows(store, tmp_path, monkeypatch):  # noqa: F811
    """A ledger with an open row from Kim, one from Lee and one from no mail."""
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "ledger.db")
    monkeypatch.setattr(ledger, "_derive_conversation_id", lambda mid: "")
    monkeypatch.setattr(mp, "_default_graph", lambda: pytest.fail("no mail is read"))
    for rid, sender in (("row-kim", KIM), ("row-lee", LEE), ("row-own", "")):
        ledger.add_entry(rid, "task", f"Plan of {rid}", from_email=sender, notes=f"Notes of {rid}",
                         deadline="2026-12-20")


def _lane(monkeypatch, fn, **kw):
    """What a ledger verb prints to a scheduled run (a resident process)."""
    out = io.StringIO()
    with monkeypatch.context() as m, contextlib.redirect_stdout(out):
        m.setenv("EA_RUN_ID", "cron-morning-20261130")
        m.setattr(ledger, "_is_owner", lambda: False)
        m.setattr(keep_gate, "_records", lambda: pytest.fail("a resident reads no records"))
        fn(types.SimpleNamespace(**kw))
    return json.loads(out.getvalue())


def _get(monkeypatch, rid):
    return _lane(monkeypatch, ledger.cmd_get, id=rid)


def _label(rid):
    return ledger.get_entry(rid).get(keep_gate.ROW_KEY)


def test_a_scheduled_runs_ledger_reads_hold_the_rules(rows, monkeypatch):
    _rule()
    before = {r: ledger.get_entry(r)["updated_at"] for r in ("row-kim", "row-lee")}
    assert mp.sync_levels() == {"rows": 3, "written": 1, "errors": 0}
    kim = _get(monkeypatch, "row-kim")
    assert kim["kept_level"] == "Kept on your machine" and "Plan of" not in json.dumps(kim) and "notes" not in kim
    assert KIM not in json.dumps(kim) and kim["deadline"] == "2026-12-20"
    assert _get(monkeypatch, "row-lee")["notes"] == "Notes of row-lee"
    assert _get(monkeypatch, "row-own")["description"] == "Plan of row-own"
    # Nothing to change, nothing written; a label is no activity on the item.
    assert mp.sync_levels()["written"] == 0
    assert {r: ledger.get_entry(r)["updated_at"] for r in before} == before
    # The label follows the rule, and goes with it.
    _rule("facts")
    mp.sync_levels()
    assert _get(monkeypatch, "row-kim")["kept_level"] == "Facts only" and _label("row-kim") == "facts"
    _rule(None)
    mp.sync_levels()
    assert _label("row-kim") is None and _get(monkeypatch, "row-kim")["notes"] == "Notes of row-kim"


def test_a_level_the_row_states_itself_is_not_the_rules_label(rows, monkeypatch):
    ledger.set_metadata("row-lee", kept_from_frontier="keep list")
    _rule(None)
    mp.sync_levels()
    assert _label("row-lee") is None and _get(monkeypatch, "row-lee")["kept_level"] == "Facts only"
    ledger.set_metadata("row-kim", rule_level="local")
    mp.sync_levels()
    assert _label("row-kim") is None and ledger.get_entry("row-lee")["kept_from_frontier"] == "keep list"


@pytest.mark.parametrize("mail", ["off", "enforce"])
def test_the_mail_tick_step_labels_with_the_mail_switch_on_or_off(rows, monkeypatch, mail):
    monkeypatch.setattr(mp.remote_llm, "enforcing", lambda *a: mail == "enforce")
    _rule()
    assert mp.sync_briefs(cap=0)["labels"]["written"] == 1 and _label("row-kim") == "local"


def test_a_failed_check_opens_no_row(rows, monkeypatch, capsys):
    _rule()
    mp.sync_levels()
    # The rules cannot be read: a label stays, and mail with none gets one.
    real = keep_gate._records
    monkeypatch.setattr(keep_gate, "_records", lambda: (lambda c, i, x: (c, i, {**x, "unread": True, "rules": []}))(*real()))
    mp.sync_levels()
    assert (_label("row-kim"), _label("row-lee"), _label("row-own")) == ("local", "facts", None)

    def broken():
        raise OSError("store locked")
    monkeypatch.setattr(keep_gate, "_records", broken)
    mp.sync_levels()
    assert (_label("row-kim"), _label("row-lee"), _label("row-own")) == ("local", "local", None)
    # The next good check gives each its level again.
    monkeypatch.setattr(keep_gate, "_records", real)
    mp.sync_levels()
    assert (_label("row-kim"), _label("row-lee")) == ("local", None)
    # A process that cannot read the rules writes no label.
    monkeypatch.setattr(pr.remote_llm, "_owner", lambda: False)
    monkeypatch.setattr(ledger, "set_metadata", lambda *a, **k: pytest.fail("no label is written"))
    assert "skipped" in mp.sync_levels()


def test_a_listed_row_that_cannot_be_read_is_kept(rows, monkeypatch):
    _rule()
    assert keep_gate.row_levels(["row-kim", "row-lee", "row-gone", ""]) == {
        "row-kim": "local", "row-lee": "full", "row-gone": "local"}
    monkeypatch.setattr(ledger, "records", lambda *a, **k: 1 / 0)
    assert keep_gate.row_levels(["row-lee"]) == {"row-lee": "local"}


def test_a_projects_pack_holds_the_rules(rows, monkeypatch):
    conn = project_store._get_db(ledger.DB_PATH)
    conn.execute("INSERT INTO projects (id, name, domain, status, created_at, updated_at) "
                 "VALUES ('p1', 'Rover', 'research', 'active', '2026-11-01', '2026-11-01')")
    for rid in ("row-kim", "row-lee"):
        conn.execute("INSERT INTO project_ledger (project_id, ledger_id) VALUES ('p1', ?)", (rid,))
    conn.commit()
    _rule()
    mp.sync_levels()
    monkeypatch.setattr(ledger, "_is_owner", lambda: True)
    assert "Plan of row-kim" in project_store.build_pack("p1", conn)["brief"]
    monkeypatch.setattr(ledger, "_is_owner", lambda: False)
    monkeypatch.setenv("EA_RUN_ID", "cron-morning-20261130")
    pack = project_store.build_pack("p1", conn)
    assert "Plan of row-kim" not in json.dumps(pack) and "Plan of row-lee" in pack["brief"]
    assert "- row-kim: A kept message" in pack["brief"]


@pytest.mark.parametrize("run", ["run_full_daily", "run_full_weekly"])
def test_every_list_of_a_briefing_holds_the_rules(world, monkeypatch, run):  # noqa: F811
    """The whole run, then the file a scheduled run reads."""
    keeps = lambda i: "local" if KIM in keep_gate._addresses(i) else "full"  # noqa: E731
    monkeypatch.setattr(keep_gate, "_records", lambda: keeps)
    today = datetime.now().date().isoformat()
    for who, sender in (("Kim", KIM), ("Lee", LEE)):
        for n, kw in (("due", {"deadline": today}), ("later", {"deadline": "2099-01-01"}), ("done", {}),
                      ("looks", {"metadata": {"close_proposal": {"why": f"{who} wrote back", "first_at": "x"}}})):
            ledger.add_entry(f"task-{who}-{n}", "task", f"{who}'s {n} plan", from_email=sender, **kw)
        con = sqlite3.connect(ledger.DB_PATH)
        con.execute("UPDATE ledger SET status = 'completed', closed_at = updated_at WHERE id = ?", (f"task-{who}-done",))
        con.commit()
        con.close()
    monkeypatch.setattr(ledger, "close_lapsed", lambda: [
        {"id": f"task-{w}-done", "action": "closed", "description": f"{w}'s vote", "deadline": today}
        for w in ("Kim", "Lee")])
    monkeypatch.setattr(project_store, "auto_merge_scan", lambda: [
        {"entity": "T-1", "primary_id": f"task-{w}-due", "primary_desc": f"{w}'s award", "merged_ids": ["x"]}
        for w in ("Kim", "Lee")])
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        whole = getattr(pp, run)()
    lane = ic.briefing_view(whole, records=keeps)
    names = ["open_obligations", "recently_closed", "close_proposals"]
    if run == "run_full_daily":
        names += ["today_top", "everything_else", "lapsed", "auto_merged"]
    for name in names:
        assert "Kim" in json.dumps(whole[name]), name
        said = [{k: v for k, v in e.items() if not k.endswith(("id", "ref"))} for e in lane[name]]
        assert "Kim" not in json.dumps(said) and "Lee" in json.dumps(said), name
        assert "A kept message" in json.dumps(said), name


def test_a_ranked_item_keeps_its_level_when_a_case_takes_its_place():
    top = [{"source": "obligation", "title": "Kim's plan", "ref": "r1", "score": 60, "keep_level": "local"}]
    case = {"case": "c1", "case_kind": "letter", "line": "A letter for Lee", "due_in": 0, "keep_level": "facts",
            "ledger_ids": [], "overdue": 0}
    b = case_surface.apply_briefing({"today_top": top, "everything_else": []}, {"cases": [case]}, cap=1)
    assert [t["keep_level"] for t in b["today_top"] + b["everything_else"]] == ["facts", "local"]


def test_drafts_and_receipts_hold_the_rules(monkeypatch):
    monkeypatch.setattr(keep_gate, "_records", lambda: (
        lambda i: "local" if KIM in keep_gate._addresses(i) or "Kim Doe" in keep_gate._name(i) else "full"))

    def mail(n, addr, name=""):
        one = {"emailAddress": {"address": addr, "name": name}}
        return {"id": f"m{n}", "conversationId": f"c{n}", "subject": f"Receipt {n}", "from": one, "toRecipients": [one],
                "hasAttachments": True, "bodyPreview": "receipt attached"}
    msgs = [mail(1, KIM), mail(2, LEE), mail(3, "k@example.org", "Kim Doe")]
    drafts = pp._staged_drafts(msgs)
    assert [d.get("kept_level") for d in drafts[:2]] == ["Kept on your machine", None]
    assert set(drafts[1]) == {"subject", "created", "conversation_id", "id"}
    found = [{"receipt_count": 3, "receipt_subjects": [m["subject"] for m in msgs],
              "receipt_message_ids": [m["id"] for m in msgs]}]
    got = pp._without_kept_subjects(found, msgs)[0]
    assert got["receipt_subjects"] == ["Receipt 2"] and got["receipt_count"] == 3
