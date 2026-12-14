"""The project link at intake (preprocessor/project_intake.py) and the
record of who made each project link (project_store.link_ledger)."""
from __future__ import annotations

import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

EA_DIR = Path(tempfile.mkdtemp(prefix="ea-test-project-intake-"))
os.environ["EA_DIR"] = str(EA_DIR)
for sub in ("config", "state", "logs"):
    (EA_DIR / sub).mkdir(parents=True, exist_ok=True)
(EA_DIR / "config" / "user-profile.json").write_text(json.dumps(
    {"name": "Kit Example", "email": "kit.example@example.edu", "role": "Professor"}))

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "preprocessor"))
import closure_scrubber  # noqa: E402
import home_insight  # noqa: E402
import ledger as ledger_mod  # noqa: E402
import ledger_reconcile as lr  # noqa: E402
import owner_trust  # noqa: E402
import project_dashboard  # noqa: E402
import project_intake as pi  # noqa: E402
import project_store  # noqa: E402
import remote_llm as rl  # noqa: E402

TS = "2026-01-01T00:00:00Z"
HARBOR, KESTREL, PARKING = "harbor-survey", "kestrel-grant", "parking-office"
NOW = datetime.now(timezone.utc)


@pytest.fixture
def db(monkeypatch, tmp_path):
    path = tmp_path / "ledger.db"
    monkeypatch.setattr(ledger_mod, "DB_PATH", path)
    monkeypatch.setattr(project_store, "DB_PATH", path)
    monkeypatch.setattr(project_store._ledger, "DB_PATH", path)
    monkeypatch.delenv("EA_RUN_ID", raising=False)
    monkeypatch.delenv(project_store.ROOM_PROJECT_ENV, raising=False)
    ledger_mod._get_db().close()
    conn = project_store._get_db(path)
    for pid, name, status in ((HARBOR, "Harbor survey", "active"), (KESTREL, "Kestrel grant", "active"),
                              (PARKING, "Parking office", "active")):
        conn.execute("INSERT INTO projects (id,name,domain,status,created_at,updated_at) "
                     "VALUES (?,?,?,?,?,?)", (pid, name, "research", status, TS, TS))
    for pid, text in (
            (HARBOR, "Sonar calibration on the bay transects moves to the spring tide window."),
            (HARBOR, "Tide gauge data from the bay transects is in; the sonar team wants a second pass."),
            (KESTREL, "Budget justification for the kestrel nest cameras is due with the renewal."),
            (PARKING, "Faculty lot permits renew in January; the permit office wants the plate.")):
        conn.execute("INSERT INTO project_events (project_id,ts,kind,text) VALUES (?,?,?,?)",
                     (pid, TS, "note", text))
    conn.execute("INSERT INTO people (email,name,created_at,updated_at) VALUES (?,?,?,?)",
                 ("dana.quill@example.org", "Dana Quill", TS, TS))
    conn.execute("INSERT INTO project_people (project_id,email) VALUES (?,?)",
                 (KESTREL, "dana.quill@example.org"))
    conn.commit()
    return conn


def _rec(mid, conv, subject, summary, ask=""):
    return {"id": mid, "key": mid, "conversation_id": conv, "received": "2026-12-01T10:00:00Z",
            "subject": subject, "status": "ok", "result": {"summary": summary, "ask": ask}}


INDEX_RECS = [
    _rec("m-sonar", "CONV-SONAR", "Bay transects: sonar calibration window",
         "The survey crew asks whether the sonar calibration can move to the spring tide.",
         ask="Confirm the calibration window"),
    _rec("m-lunch", "CONV-LUNCH", "Lunch on Friday", "A colleague asks about lunch on Friday."),
]
INDEX = {"by_id": {r["id"]: r for r in INDEX_RECS},
         "by_conv": {r["conversation_id"]: [r] for r in INDEX_RECS}}


def _add(entry_id, description, *, mid="", conv="", frm="lee.marlow@example.com", **kw):
    ledger_mod.add_entry(entry_id, kw.pop("type", "response_needed"), description, from_email=frm,
                         from_name="Lee Marlow", source_message_id=mid, conversation_id=conv, **kw)


def _close(db, entry_id):
    db.execute("UPDATE ledger SET status='completed', closed_at=? WHERE id=?", (TS, entry_id))
    db.commit()


def _links(db, entry_id):
    return sorted(r[0] for r in db.execute(
        "SELECT project_id FROM project_ledger WHERE ledger_id=?", (entry_id,)))


def _events(db, entry_id, kind="linked"):
    return [(r[0], json.loads(r[1] or "{}")) for r in db.execute(
        "SELECT actor, evidence FROM ledger_events WHERE entry_id=? AND kind=? ORDER BY seq",
        (entry_id, kind))]


def _votes(**calls):
    return {"messages": dict(calls), "conversations": {}}


def _no_model(monkeypatch):
    """Any model call fails the test: the rule is code alone."""
    def boom(*a, **k):
        raise AssertionError("the project link at intake called a model")
    monkeypatch.setattr(rl, "chat", boom)
    monkeypatch.setattr(lr, "_hosted_judge", boom)


# ── the words and the rule ────────────────────────────────────────────

def test_words_rank_the_project_whose_words_the_text_shares():
    docs = [(1.0, HARBOR, "sonar calibration bay transects tide"),
            (1.0, KESTREL, "kestrel nest cameras budget renewal"),
            (5.0, PARKING, "sonar sonar sonar")]
    w = pi.Words(docs)
    top = w.top("Can the sonar calibration move with the tide?")
    assert top[0] == HARBOR and top[1] >= pi.WORDS_CUT
    assert w.top("nothing in common here") is None
    # walking forward in time: a document counts only once its time passed
    early = pi.Words(docs, upto=2.0)
    assert {p for _, p in early.scores("sonar")} == {HARBOR}
    early.advance(6.0)
    assert {p for _, p in early.scores("sonar")} == {HARBOR, PARKING}


def test_the_rule_placement_first_then_agreement_else_none():
    active = {HARBOR, KESTREL}
    top = (HARBOR, 0.4)
    assert pi.decide(placed=KESTREL, call=HARBOR, top=top, eligible=active) == \
        {"project": KESTREL, "by": "placement"}
    assert pi.decide(placed="", call=HARBOR, top=top, eligible=active) == \
        {"project": HARBOR, "by": "agreement", "score": 0.4}
    # every way agreement fails leaves no project, the default
    assert pi.decide(placed="", call=None, top=top, eligible=active) == {}
    assert pi.decide(placed="", call="", top=top, eligible=active) == {}
    assert pi.decide(placed="", call=KESTREL, top=top, eligible=active) == {}
    assert pi.decide(placed="", call=HARBOR, top=(HARBOR, 0.09), eligible=active) == {}
    assert pi.decide(placed="", call=HARBOR, top=None, eligible=active) == {}
    assert pi.decide(placed="", call=PARKING, top=(PARKING, 0.9), eligible=active) == {}


# ── the pass ──────────────────────────────────────────────────────────

def test_a_row_made_and_closed_between_two_runs_is_placed(db, monkeypatch):
    """The tagger's call and the row's words name one active project: the
    next pass links the row though it is closed, as the rule's guess, with
    its event; the judge is never called."""
    _no_model(monkeypatch)
    _add("response-sonar", "Needs response: calibration window", mid="m-sonar", conv="CONV-SONAR")
    _close(db, "response-sonar")
    got = pi.run(db, now=NOW, votes=_votes(**{"m-sonar": HARBOR}), index=INDEX)
    assert got["linked"] == [{"id": "response-sonar", "project": HARBOR, "by": "agreement"}]
    assert _links(db, "response-sonar") == [HARBOR]
    (actor, ev), = _events(db, "response-sonar")
    assert actor == pi.ACTOR and ev["source"] == "intake" and ev["project"] == HARBOR
    assert ev["by"] == "agreement" and ev["score"] >= pi.WORDS_CUT
    assert project_store.guessed_links(db) == {("response-sonar", HARBOR)}
    # a second pass finds it linked and writes nothing more
    assert pi.run(db, now=NOW, votes=_votes(**{"m-sonar": HARBOR}), index=INDEX)["linked"] == []
    assert len(_events(db, "response-sonar")) == 1


def test_todays_placement_places_a_row_with_no_tagger_call(db):
    _add("task-kestrel", "Kestrel grant: send the camera budget", type="task")
    got = pi.run(db, now=NOW, votes={}, index=INDEX)
    assert got["linked"] == [{"id": "task-kestrel", "project": KESTREL, "by": "placement"}]


def test_what_the_rule_leaves_alone(db):
    """A loose row, a linked row, a row whose words name two projects, a
    call the words do not back, a row older than the window: no link."""
    _add("loose-row", "Kestrel grant: camera quote", type="task")
    project_store.mark_loose(db, "loose-row")
    db.commit()
    _add("linked-row", "Kestrel grant: nest survey", type="task")
    project_store.link_ledger(db, PARKING, "linked-row", actor="cli", source="owner")
    db.commit()
    _add("two-projects", "Kestrel grant and Harbor survey: one shared invoice", type="task")
    _add("lunch-row", "Needs response: lunch", mid="m-lunch", conv="CONV-LUNCH")
    _add("old-row", "Kestrel grant: old item", type="task")
    db.execute("UPDATE ledger SET created_at=? WHERE id='old-row'",
               ((NOW - pi.WINDOW - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),))
    db.commit()
    got = pi.run(db, now=NOW, votes=_votes(**{"m-lunch": HARBOR}), index=INDEX)
    assert got["linked"] == []
    assert _links(db, "linked-row") == [PARKING]
    for rid in ("loose-row", "two-projects", "lunch-row", "old-row"):
        assert _links(db, rid) == []


def test_a_dry_run_writes_nothing(db):
    _add("task-kestrel", "Kestrel grant: send the camera budget", type="task")
    assert len(pi.run(db, now=NOW, votes={}, index=INDEX, dry_run=True)["linked"]) == 1
    assert _links(db, "task-kestrel") == [] and _events(db, "task-kestrel") == []


def test_a_guess_never_feeds_the_words(db):
    """The words learn from the links today's paths make, never from the
    rule's own guesses."""
    _add("response-sonar", "Needs response: zebra quokka", mid="m-sonar", conv="CONV-SONAR")
    project_store.link_ledger(db, HARBOR, "response-sonar", actor=pi.ACTOR, source="intake")
    db.commit()
    texts = " ".join(t for _, p, t in pi.store_docs(db, INDEX) if p == HARBOR)
    assert "quokka" not in texts and "crew" not in texts
    project_store.link_ledger(db, HARBOR, "response-sonar", actor="cli", source="owner")
    texts = " ".join(t for _, p, t in pi.store_docs(db, INDEX) if p == HARBOR)
    assert "quokka" in texts and "crew" in texts


# ── the switch, the owner, the callers ────────────────────────────────

@pytest.fixture
def priv(tmp_path, monkeypatch):
    d = tmp_path / "private"
    d.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(d))
    monkeypatch.setattr(rl, "_owner", lambda: True)
    monkeypatch.setattr(rl, "_breaker", lambda *a: None)
    return d


def _config(d, **cfg):
    owner_trust.write_owner_file(d / rl.CONFIG_FILE, json.dumps(cfg).encode(), mode=0o600)


def test_on_by_default_off_by_its_setting_and_only_for_the_owner(priv, monkeypatch):
    assert pi.active()                                   # no file: on
    _config(priv, reconcile="nightly")
    assert pi.active()                                   # no key: on
    _config(priv, project_link="off")
    assert not pi.active()
    assert pi.after_run() is None
    _config(priv)
    monkeypatch.setattr(rl, "_owner", lambda: False)
    assert not pi.active()


def test_a_failed_pass_never_fails_its_caller(priv, monkeypatch, capsys):
    def broken(**kw):
        raise RuntimeError("made-up failure")
    monkeypatch.setattr(pi, "run", broken)
    assert pi.after_run() is None
    assert "the pass failed" in capsys.readouterr().err


def test_the_preprocessor_runs_the_pass_after_its_mode():
    src = (ROOT / "preprocessor" / "preprocess.py").read_text()
    main = src[src.index('if __name__ == "__main__":'):]
    assert main.index("project_intake.after_run()") > main.index("MODES[args.mode]")


def test_the_nightly_run_ends_with_the_pass(db, priv, monkeypatch):
    _no_model(monkeypatch)
    calls = []

    def intake(**kw):
        calls.append(kw)
        return {"rows": 1, "linked": [{"id": "response-sonar", "project": HARBOR}]}

    kw = dict(rows=[], ping=lambda: True, sync=lambda: {}, store_conn=db, index=INDEX, user=set(),
              events={}, own_sent={}, intake=intake, now=NOW)
    rec = lr.run(**kw)
    assert rec["linked"] == [{"id": "response-sonar", "project": HARBOR, "by": "intake"}]
    assert calls and calls[0]["conn"] is db and calls[0]["index"] is INDEX
    calls.clear()
    lr.run(dry_run=True, **kw)
    lr.run(only=HARBOR, **kw)
    assert calls == []


# ── a guess changes nothing but where the project shows ───────────────

def _guess(db, entry_id, project):
    project_store.link_ledger(db, project, entry_id, actor=pi.ACTOR, source="intake")
    db.commit()


def test_the_closure_signal_on_a_projects_people_ignores_a_guess(db):
    _add("response-dana", "Needs response: camera quote", frm="dana.quill@example.org")
    _guess(db, "response-dana", KESTREL)
    rows = ledger_mod.get_open_entries()
    assert closure_scrubber.build_project_index(rows, db_path=ledger_mod.DB_PATH) == {}
    project_store.link_ledger(db, KESTREL, "response-dana", actor="cli", source="owner")
    db.commit()
    got = closure_scrubber.build_project_index(rows, db_path=ledger_mod.DB_PATH)
    assert got["response-dana"][0] == KESTREL


def test_the_merge_scan_and_this_week_ignore_a_guess(db):
    _add("task-a", "Invoice KG-20261 for the cameras", type="task")
    _add("task-b", "Pay invoice KG-20261", type="task")
    project_store.link_ledger(db, KESTREL, "task-a", actor="cli", source="owner")
    db.commit()
    _guess(db, "task-b", HARBOR)
    assert sorted(project_store.firm_links(db)) == [(KESTREL, "task-a")]
    # the guess on task-b does not make the group span two projects
    (merge,) = project_store.auto_merge_scan(db)
    assert merge["primary_id"] == "task-a" and merge["merged_ids"] == ["task-b"]
    db.execute("UPDATE projects SET horizon='project'")
    db.commit()
    assert home_insight._project_rows(db) == {"task-a"}


def test_the_nightly_placement_makes_a_guess_firm_or_replaces_it(db):
    _add("task-kestrel", "Kestrel grant: send the camera budget", type="task")
    _add("task-other", "Kestrel grant: renew the nest permit", type="task")
    _add("task-quiet", "Call back about the shared invoice", type="task")
    _guess(db, "task-kestrel", KESTREL)
    _guess(db, "task-other", PARKING)
    _guess(db, "task-quiet", HARBOR)
    grp, linked = lr.groups(ledger_mod.get_open_entries(), db, votes={})
    assert sorted((x["id"], x["project"]) for x in linked) == [
        ("task-kestrel", KESTREL), ("task-other", KESTREL)]
    assert _links(db, "task-other") == [KESTREL]           # today's placement replaced the guess
    assert _events(db, "task-other")[-1][1]["replaced"] == [PARKING]
    assert project_store.guessed_links(db) == {("task-quiet", HARBOR)}
    by_group = {r["id"]: g["project"] for g in grp for r in g["rows"]}
    assert by_group["task-quiet"] == HARBOR                # a guess still: grouped, not firm
    (harbor,) = [g for g in grp if g["project"] == HARBOR]
    assert harbor["guessed"] == {"task-quiet"}             # no thread is filed on a guess
    assert _events(db, "task-kestrel")[-1][0] == lr.ACTOR


def test_the_owners_link_wins_and_the_rule_never_overwrites_it(db):
    _add("response-sonar", "Needs response: calibration window", mid="m-sonar", conv="CONV-SONAR")
    _guess(db, "response-sonar", HARBOR)
    # his move, with his words: the guess goes, his link is recorded as his
    out = project_store.move_ledger(db, "response-sonar", PARKING, quote="that is the parking one",
                                    actor="cli:chat")
    db.commit()
    assert out["ok"] and _links(db, "response-sonar") == [PARKING]
    actor, ev = _events(db, "response-sonar")[-1]
    assert (actor, ev["source"], ev["project"]) == ("cli:chat", "owner", PARKING)
    assert _events(db, "response-sonar", "placed")[-1][1]["source"] == "owner"
    assert project_store.guessed_links(db) == set()
    assert pi.run(db, now=NOW, votes=_votes(**{"m-sonar": HARBOR}), index=INDEX)["linked"] == []
    assert _links(db, "response-sonar") == [PARKING]


def test_an_explicit_link_replaces_a_guess_and_confirms_its_own(db):
    _add("row-a", "Needs response: one", type="task")
    _add("row-b", "Needs response: two", type="task")
    _guess(db, "row-a", HARBOR)
    _guess(db, "row-b", HARBOR)
    project_store.link_ledger(db, KESTREL, "row-a", actor="cli", source="assistant")
    assert _links(db, "row-a") == [KESTREL]
    assert project_store.link_ledger(db, HARBOR, "row-b", actor="dashboard", source="owner")
    assert _links(db, "row-b") == [HARBOR] and project_store.guessed_links(db) == set()


def test_a_room_turn_treats_a_guess_as_no_project(db):
    _add("row-room", "Needs response: the shared invoice", type="task")
    _guess(db, "row-room", HARBOR)
    got = project_store.room_link(db, "row-room", PARKING, "the shared invoice", created=False)
    assert got == {"linked": PARKING}
    assert _links(db, "row-room") == [PARKING]
    actor, ev = _events(db, "row-room")[-1]
    assert (actor, ev["source"]) == (f"room:{PARKING}", "assistant")


def test_placement_says_a_link_is_a_guess(db):
    _add("row-g", "Needs response: calibration window", type="task")
    _guess(db, "row-g", HARBOR)
    out = project_store.explain_placement(db, "row-g")
    assert "guess" in out["why"] and out["linked_by"][HARBOR]["source"] == "intake"
    project_store.move_ledger(db, "row-g", HARBOR, quote="yes, the harbor one")
    db.commit()
    out = project_store.explain_placement(db, "row-g")
    assert "guess" not in out["why"] and out["linked_by"][HARBOR]["source"] == "owner"


# ── the record of every link ──────────────────────────────────────────

def test_each_path_records_one_linked_event_with_its_actor(db, monkeypatch):
    for rid in ("p-cli", "p-room", "p-dash", "p-night", "p-move"):
        _add(rid, f"Row {rid}", type="task")
    project_store.link_ledger(db, HARBOR, "p-cli", actor="cli")
    project_store.room_link(db, "p-room", HARBOR, "", created=True)
    lr.link_row(db, HARBOR, "p-night")
    project_store.move_ledger(db, "p-move", HARBOR, quote="put it under harbor", actor="cli:chat")
    db.commit()
    assert project_dashboard.apply_op({"op": "link_ledger", "project": HARBOR,
                                       "ledger_id": "p-dash"})["ok"]
    ledger_mod.lodge({"id": "p-add", "type": "task", "status": "open", "description": "Row p-add"},
                     by="owner", project=HARBOR)
    monkeypatch.setenv("EA_RUN_ID", "chat-1")
    ledger_mod.lodge({"id": "p-turn", "type": "task", "status": "open", "description": "Row p-turn"},
                     by="lane:chat", project=HARBOR)
    db2 = project_store._get_db()
    want = {"p-cli": ("cli", "assistant"), "p-room": (f"room:{HARBOR}", "assistant"),
            "p-night": ("reconcile", "reconcile"), "p-move": ("cli:chat", "owner"),
            "p-dash": ("dashboard", "owner"), "p-add": ("owner", "owner"),
            "p-turn": ("lane:chat", "assistant")}
    for rid, (actor, source) in want.items():
        (got,) = _events(db2, rid)
        assert (got[0], got[1]["source"], got[1]["project"]) == (actor, source, HARBOR), rid
    # the same link again writes nothing
    assert not project_store.link_ledger(db2, HARBOR, "p-cli", actor="cli")
    assert len(_events(db2, "p-cli")) == 1


def test_the_owner_at_his_shell_and_the_assistant_in_a_turn(monkeypatch):
    monkeypatch.delenv("EA_RUN_ID", raising=False)
    monkeypatch.setattr(project_store._ledger, "_is_owner", lambda: True)
    assert project_store.link_source() == "owner"
    monkeypatch.setattr(project_store._ledger, "_is_owner", lambda: False)
    assert project_store.link_source() == "assistant"
    monkeypatch.setattr(project_store._ledger, "_is_owner", lambda: True)
    monkeypatch.setenv("EA_RUN_ID", "cron-intake-check-1")
    assert project_store.link_source() == "assistant"
    assert project_store.link_source("owner") == "owner"
