"""The owner's privacy rules hold for every list a scheduled run reads: the
rows of the ledger and the mail filed to a project (mail_privacy.sync_levels
writes the label a resident process goes by) and the lists of the briefing
file. Every name,
address and line here is invented."""
import contextlib
import io
import json
import runpy
import sqlite3
import sys
import threading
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


def _main(monkeypatch, *argv):
    """The same for a whole ledger command line."""
    with monkeypatch.context() as m:
        m.setattr(sys, "argv", ["ledger.py", *argv])
        return _lane(m, lambda ns: ledger.main())


def _get(monkeypatch, rid):
    return _lane(monkeypatch, ledger.cmd_get, id=rid)


def _close(rid):
    """The row, closed with no trace of its own."""
    con = sqlite3.connect(ledger.DB_PATH)
    con.execute("UPDATE ledger SET status = 'completed', closed_at = updated_at WHERE id = ?", (rid,))
    con.commit()
    con.close()


def _events():
    con = sqlite3.connect(ledger.DB_PATH)
    try:
        return con.execute("SELECT COUNT(*) FROM ledger_events").fetchone()[0]
    finally:
        con.close()


def _label(rid):
    return ledger.get_entry(rid).get(keep_gate.ROW_KEY)


def test_a_scheduled_runs_ledger_reads_hold_the_rules(rows, monkeypatch):
    _rule()
    before = {r: ledger.get_entry(r)["updated_at"] for r in ("row-kim", "row-lee")}
    assert mp.sync_levels() == {"rows": 3, "written": 1, "errors": 0, "filed": 0}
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


def _change(capsys, *argv, tool="preferences"):
    """One command that changes a rule, run in the owner's process, and its answer."""
    import onboarding
    import preferences as prefs
    capsys.readouterr()
    assert {"preferences": prefs.main, "onboarding": onboarding.main}[tool](list(argv)) == 0
    return json.loads(capsys.readouterr().out.splitlines()[0])


def _add_kim(capsys):
    return _change(capsys, "add", "--kind", "instruction", "--scope", "privacy", "--text",
                   "Mail from Kim stays private.", "--match", f"person:{KIM}", "--level", "local",
                   "--quote", "keep Kim private")["added"]["id"]


def test_a_changed_rule_labels_the_rows_with_no_tick(rows, monkeypatch, capsys):
    _rule(None)
    rid = _add_kim(capsys)
    assert _label("row-kim") == "local" and _label("row-lee") is None
    assert _change(capsys, "retire", "--id", rid)["retired"]["id"] == rid
    assert _label("row-kim") is None and _get(monkeypatch, "row-kim")["notes"] == "Notes of row-kim"


def test_a_privacy_answer_labels_the_rows_with_no_tick(rows, store, tmp_path, monkeypatch, capsys):  # noqa: F811
    import onboarding
    import owner_trust
    # The question is the academic pack's, whichever copy this process reads.
    owner_trust.write_owner_file(store / "pack-choice.json", '{"pack": "academic"}', mode=0o600)
    (tmp_path / "ea" / "config" / "pack-choice.json").write_text('{"pack": "academic"}')
    monkeypatch.setattr(onboarding, "EA_DIR", tmp_path / "ea")
    seen = []
    monkeypatch.setattr(mp, "sync_levels", lambda: seen.append([r["id"] for r in pr.read_store()["rules"]]))
    rid = _change(capsys, "answer", "--id", "applicant-mail", "--text", "2", tool="onboarding")["recorded"]["id"]
    assert len(seen) == 1 and rid in seen[0]


@pytest.mark.parametrize("why", ["fails", "waits"])
def test_a_rule_is_saved_when_the_label_step_does_not_end_well(rows, monkeypatch, capsys, why):
    """The answer is the same, and it does not wait for a busy ledger."""
    let_go, ended = threading.Event(), []
    monkeypatch.setattr(pr, "RELABEL_S", 0.05 if why == "waits" else 30)
    monkeypatch.setattr(mp, "sync_levels", lambda: ended.append(let_go.wait(5) if why == "waits" else 1 / 0))
    try:
        rid = _add_kim(capsys)
        assert rid in [r["id"] for r in pr.read_store()["rules"] if r["status"] == "active"]
        assert not ended
        pr.relabel()
        assert ("privacy_rules.relabel: division by zero" in capsys.readouterr().err) == (why == "fails")
    finally:
        let_go.set()


def test_a_new_install_with_no_ledger_yet_has_no_error(store, tmp_path, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "ledger.db")
    assert mp.sync_levels() == {"rows": 0, "written": 0, "errors": 0, "filed": 0}
    assert capsys.readouterr().err == ""
    # Any other fault of the store is still one.
    monkeypatch.setattr(ledger, "get_all_entries", lambda: (_ for _ in ()).throw(
        sqlite3.OperationalError("database is locked")))
    assert mp.sync_levels()["errors"] == 1 and "locked" in capsys.readouterr().err


def test_a_closed_row_and_a_plugins_row_hold_the_rules(rows, monkeypatch):
    ledger.add_entry("row-plugin", "task", "Plan of row-plugin", from_email=KIM)
    con = sqlite3.connect(ledger.DB_PATH)
    con.execute("UPDATE ledger SET source = 'plugin:made-up' WHERE id = 'row-plugin'")
    con.commit()
    con.close()
    for rid in ("row-kim", "row-lee"):
        _close(rid)
    before, events = ledger.get_entry("row-kim"), _events()
    _rule()
    mp.sync_levels()
    # A label is no work on a closed row either: no event, no new date.
    assert ledger.get_entry("row-kim") == {**before, keep_gate.ROW_KEY: "local"} and _events() == events
    assert _label("row-plugin") == "local" and _label("row-lee") is None
    said = json.dumps([_get(monkeypatch, "row-kim"), _get(monkeypatch, "row-plugin"),
                       _lane(monkeypatch, ledger.cmd_dump, status="completed")])
    assert "Plan of row-kim" not in said and "Plan of row-plugin" not in said and "Plan of row-lee" in said
    # A label goes from a closed row with the rule.
    _rule(None)
    mp.sync_levels()
    assert _label("row-kim") is None and _get(monkeypatch, "row-kim")["notes"] == "Notes of row-kim"


def test_a_write_and_the_next_dates_show_no_more_than_a_read(rows, monkeypatch):
    con = sqlite3.connect(ledger.DB_PATH)
    con.execute("UPDATE ledger SET deadline = '2099-01-01'")
    con.commit()
    con.close()
    _rule()
    mp.sync_levels()
    said = _main(monkeypatch, "update", "--id", "row-kim", "--last-action", "read it")
    assert said["ok"] and said["entry"]["id"] == "row-kim" and "Plan of" not in json.dumps(said)
    assert "Plan of row-lee" in json.dumps(_main(monkeypatch, "update", "--id", "row-lee", "--last-action", "x"))
    dates = json.dumps(_main(monkeypatch, "stats")["upcoming_deadlines"])
    assert "Plan of row-kim" not in dates and "Plan of row-lee" in dates and "row-kim" in dates
    # A close that is put to the user answers with the row too.
    said = _main(monkeypatch, "propose", "--id", "row-kim", "--why", "a file went out")
    assert "Plan of" not in json.dumps(said)
    for words in ((), ("--user-said", "it is done")):
        said = _main(monkeypatch, "close", "--id", "row-kim", "--note", "done", *words)
        assert said["entry"]["id"] == "row-kim" and "Plan of" not in json.dumps(said)


def test_a_refused_close_names_no_kept_part(rows, monkeypatch):
    con = sqlite3.connect(ledger.DB_PATH)
    con.execute("UPDATE ledger SET type = 'item' WHERE id = 'row-own'")
    con.executemany("UPDATE ledger SET parent_id = 'row-own' WHERE id = ?", [("row-kim",), ("row-lee",)])
    con.commit()
    con.close()
    _rule()
    mp.sync_levels()
    said = json.dumps(_main(monkeypatch, "close", "--id", "row-own", "--note", "done", "--user-said", "all done"))
    assert "open parts" in said and "Plan of row-lee" in said and "Plan of row-kim" not in said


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


def test_a_failed_check_of_one_row_leaves_its_label(rows, monkeypatch):
    """A row that names no address and no message, so its label is all that
    keeps it."""
    ledger.add_entry("row-name", "task", "Plan of row-name", from_name="Kim Doe")
    monkeypatch.setattr(keep_gate, "_records", lambda: lambda i: "local" if keep_gate._name(i) == "Kim Doe" else "full")
    mp.sync_levels()
    assert _label("row-name") == "local"
    monkeypatch.setattr(keep_gate, "_records", lambda: lambda i: 1 / 0)
    mp.sync_levels()
    assert (_label("row-name"), _label("row-kim"), _label("row-own")) == ("local", "local", None)


@pytest.mark.parametrize("why", ["no reader", "another pass", "mailbox down"])
def test_a_tick_that_reads_no_mail_labels_the_rows(rows, monkeypatch, why):
    _rule()
    monkeypatch.setattr(mp, "_no_reader", lambda cfg: "mail switch is off" if why == "no reader" else "")
    monkeypatch.setattr(mp, "_default_graph", lambda: None)

    def down(*a, **k):
        raise mp._Busy() if why == "another pass" else OSError("mailbox down")
    monkeypatch.setattr(mp, "_received_since", down)
    if why == "mailbox down":
        with pytest.raises(OSError):
            mp.tick()
    else:
        assert set(mp.tick()) == {"skipped"}
    assert _label("row-kim") == "local" and _label("row-lee") is None


def test_a_preprocess_run_labels_the_rows_before_a_lane_reads(rows, monkeypatch, tmp_path):
    """The program itself, in the mode that reads least."""
    import accounts
    import admissions_filter
    import briefing_copy
    import project_intake
    import retry_policy
    import same_matter
    _rule()
    at_write = []
    monkeypatch.setattr(briefing_copy, "write", lambda *a: at_write.append(_get(monkeypatch, "row-kim")))
    monkeypatch.setattr(accounts, "share_tick_reads", lambda *a: False)
    monkeypatch.setattr(admissions_filter, "enabled", lambda: False)
    monkeypatch.setattr(retry_policy, "set_graph_lane", lambda *a, **k: None)
    for mod in (project_intake, same_matter):
        monkeypatch.setattr(mod, "after_run", lambda: None)
    monkeypatch.setattr(sys, "argv", ["preprocess.py", "--mode", "admissions-digest",
                                      "--output", str(tmp_path / "out.json")])
    runpy.run_path(str(REPO / "preprocessor" / "preprocess.py"), run_name="__main__")
    assert at_write[0]["kept_level"] == "Kept on your machine" and "Plan of" not in json.dumps(at_write)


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


def test_a_projects_filed_mail_holds_the_rules(rows, monkeypatch):
    ledger.add_entry("row-thread", "task", "Kim's ask", from_email=KIM, conversation_id="c-9")
    conn = project_store._get_db(ledger.DB_PATH)
    conn.execute("INSERT INTO projects (id, name, domain, status, created_at, updated_at) "
                 "VALUES ('p1', 'Rover', 'research', 'active', '2026-11-01', '2026-11-01')")
    # A message from each, a thread filed whole (no sender) that Kim asked
    # on, and the user's own answer to Kim there.
    for n, (mid, conv, sender) in enumerate((("m-1", "", KIM), ("m-2", "", LEE), ("", "c-9", ""),
                                             ("m-4", "c-9", "owner@example.edu"))):
        conn.execute("INSERT INTO project_messages (project_id, message_id, conversation_id, subject, from_email, "
                     "received, direction, gist, filed_at) VALUES ('p1', ?, ?, ?, ?, ?, 'in', ?, '2026-11-01')",
                     (mid, conv, f"Subject {n}", sender, f"2026-11-0{n + 1}", f"Gist {n}"))
    conn.commit()

    def pack():
        with monkeypatch.context() as m:
            m.setattr(ledger, "_is_owner", lambda: False)
            m.setenv("EA_RUN_ID", "cron-morning-20261130")
            return project_store.build_pack("p1", conn)
    _rule(None)
    assert mp.sync_levels()["filed"] == 0
    open_pack = pack()
    assert set(open_pack["messages"][0]) == {"subject", "from_email", "received", "direction", "gist"}
    assert all(f"Subject {n} — Gist {n}" in open_pack["brief"] for n in range(4))
    _rule()
    assert mp.sync_levels()["filed"] == 3
    kept = pack()
    said = json.dumps(kept["messages"]) + kept["brief"]
    assert not any(w in said for w in ("Subject 0", "Gist 0", "Subject 2", "Gist 2", "Subject 3", "Gist 3", KIM))
    assert "Subject 1 — Gist 1" in kept["brief"] and "- 2026-11-01 <- : A kept message" in kept["brief"]
    with monkeypatch.context() as m:
        m.setattr(ledger, "_is_owner", lambda: True)
        assert "Subject 0" in project_store.build_pack("p1", conn)["brief"]
    _rule("facts")
    mp.sync_levels()
    kept = pack()
    assert "Subject 0" in kept["brief"] and KIM in kept["brief"] and "Gist 0" not in json.dumps(kept)
    _rule(None)
    mp.sync_levels()
    assert pack() == open_pack


def _new_mail(monkeypatch, today):
    """Mail of each kind the queue ranks, from each sender, with an answered
    one."""
    def item(kind, who, sender, **kw):
        return {"subject": f"{who}'s {kind}", "from": sender, "from_name": f"{who} Doe", "message_id": f"m-{kind}-{who}",
                "conversation_id": f"c-{kind}-{who}", "received": f"{today}T01:00:00Z", **kw}

    def of(*kinds, **kw):
        return lambda *a, **k: [item(kind, w, s, **kw) for kind in kinds for w, s in (("Kim", KIM), ("Lee", LEE))]
    monkeypatch.setattr(pp, "detect_needs_response", of("ask", "answered"))
    monkeypatch.setattr(pp, "detect_dropped_threads", of("dropped", category="follow_up", body_preview=""))
    monkeypatch.setattr(pp, "detect_deadlines", of("deadline", deadline_date=today))
    monkeypatch.setattr(pp, "detect_pending_rsvps", of("rsvp"))
    monkeypatch.setattr(pp, "_mark_receipts", lambda travel, inbox, real=pp._mark_receipts: real(travel, [
        {"id": f"m-receipt-{n}", "from": {"emailAddress": {"address": a}}} for n, a in ((1, KIM), (2, LEE))]))
    monkeypatch.setattr(pp, "detect_unreimbursed_travel", lambda *a: [
        {"receipt_count": 2, "receipt_subjects": ["Kim's receipt", "Lee's receipt"],
         "receipt_message_ids": ["m-receipt-1", "m-receipt-2"], "related_travel_events": []}])
    monkeypatch.setattr(pp, "enrich_with_attachment_hints", lambda *a, **k: None)
    monkeypatch.setattr(pp, "build_sent_reply_index", lambda sent: {
        "conv": {f"c-answered-{w}": f"{today}T02:00:00Z" for w in ("Kim", "Lee")}, "pair": {}, "recip": {}})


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
        _close(f"task-{who}-done")
    monkeypatch.setattr(ledger, "close_lapsed", lambda: [
        {"id": f"task-{w}-done", "action": "closed", "description": f"{w}'s vote", "deadline": today}
        for w in ("Kim", "Lee")])
    monkeypatch.setattr(project_store, "auto_merge_scan", lambda: [
        {"entity": "T-1", "primary_id": f"task-{w}-due", "primary_desc": f"{w}'s award", "merged_ids": ["x"]}
        for w in ("Kim", "Lee")])
    import graph_actions
    monkeypatch.setattr(graph_actions, "wake_snoozed_emails", lambda: {"back": [
        {"description": f"{w}'s snoozed mail", "message_id": f"mz-{w}", "conversation_id": f"cz-{w}", "ledger_id": "",
         "from_email": a} for w, a in (("Kim", KIM), ("Lee", LEE))]
        + [{"description": "Kim's snoozed item", "message_id": "mz-3", "ledger_id": "task-Kim-later"}]})
    _new_mail(monkeypatch, today)
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        whole = getattr(pp, run)()
    lane = ic.briefing_view(whole, records=keeps)
    assert lane["travel_reimbursement"][0]["receipt_subjects"] == ["Lee's receipt"]
    names = ["open_obligations", "recently_closed", "close_proposals"]
    if run == "run_full_daily":
        names += ["today_top", "everything_else", "lapsed", "auto_merged", "handled_by_reply", "woken_snoozed"]
        ranked = {(i["source"], i.get("keep_level")) for i in whole["today_top"] + whole["everything_else"]}
        assert {(s, lv) for s in ("needs_response", "dropped_thread", "deadline", "rsvp")
                for lv in ("local", None)} <= ranked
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
    whole = {"travel_reimbursement": pp._mark_receipts(found, msgs)}
    lane = ic.briefing_view(whole)["travel_reimbursement"][0]
    assert lane["receipt_subjects"] == ["Receipt 2"] and lane["receipt_count"] == 3 and "receipt_levels" not in lane
    # The owner's whole copy names each one.
    assert whole["travel_reimbursement"][0]["receipt_subjects"] == ["Receipt 1", "Receipt 2", "Receipt 3"]


def test_an_answered_item_and_a_returned_message_keep_the_level_of_their_mail(rows, monkeypatch):
    """The level their conversation or their ledger row gives them, which
    the lists' own fields do not show."""
    monkeypatch.setattr(keep_gate, "_records", lambda: (
        lambda i: "local" if "c-kept" in keep_gate._ids(i) or KIM in keep_gate._addresses(i) else "full"))
    asked = [{"subject": c, "from": LEE, "conversation_id": c, "received": "2026-11-01"} for c in ("c-kept", "c-open")]
    pp._mark_keep(asked)
    left, done = pp.split_replied_items(asked, {"conv": {c: "2026-11-02" for c in ("c-kept", "c-open")}, "pair": {}},
                                        "needs_response")
    assert not left and [e.get("keep_level") for e in done] == ["local", None]
    back = pp._woken([{"description": "a", "conversation_id": "c-kept"}, {"description": "b", "ledger_id": "row-kim"},
                      {"description": "c", "ledger_id": "row-lee", "message_id": "m-1", "snooze_until": "x"}])
    assert [e.get("keep_level") for e in back] == ["local", "local", None]
    assert back[2] == {"description": "c", "ledger_id": "row-lee", "message_id": "m-1"}


def test_the_owner_models_tail_names_no_kept_item():
    import remote_briefing as rb
    assert rb._tail_words({"description": "Kim's plan", "rule_level": "local"}) == "A kept message"
    assert rb._tail_words({"description": "Lee's plan"}) == rb._tail_words("Lee's plan") == "Lee's plan"
