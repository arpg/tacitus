"""commute.py: the kinds of work a spoken conversation can finish, found
from structure (each with a near miss), the batches and their fill, the
rest rule, the learned weights, the record, the shadow log, the morning
tick behind its switch, and the commute file at full and at each keep
level, with a letter's materials as text and the size bound. Made-up
data, a pinned clock, every store in a temp dir."""
from __future__ import annotations

import dataclasses
import json
import sqlite3
import sys
import zipfile
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import cases  # noqa: E402
import context_world as W  # noqa: E402
import commute as C  # noqa: E402
import commute_order as CO  # noqa: E402
import doc_text  # noqa: E402
import item_context as ic  # noqa: E402
import item_registry as R  # noqa: E402
import item_work  # noqa: E402
import ledger  # noqa: E402
import owner_trust  # noqa: E402
import preferences as P  # noqa: E402
import project_store  # noqa: E402
import remote_llm  # noqa: E402
import resident_io  # noqa: E402

ZONE = ZoneInfo("America/Denver")
# Tuesday Dec 1 2026, 7:30 in the morning.
NOW = datetime(2026, 12, 1, 7, 30, tzinfo=ZONE).timestamp()
TODAY = date(2026, 12, 1)


@pytest.fixture
def env(tmp_path, monkeypatch):
    """An owner process with every store in tmp_path: the private dir, the
    preferences, the ledger path, the EA tree for materials."""
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(private))
    monkeypatch.setattr(C, "_owner", lambda: True)
    monkeypatch.setattr(resident_io, "_owner_check", lambda: False)
    monkeypatch.setattr(C, "_zone", lambda: ZONE)
    monkeypatch.setattr(C, "owner_name", lambda: "Robin Vale")
    prefs = tmp_path / "config" / "preferences.json"
    prefs.parent.mkdir()
    monkeypatch.setattr(P, "PREFS_FILE", prefs)
    monkeypatch.setattr(P, "STAGED_FILE", tmp_path / "staged.jsonl")
    monkeypatch.setattr(P, "_is_owner", lambda: False)
    P._SETTINGS_CACHE.clear()
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "no-ledger.db")
    monkeypatch.setattr(remote_llm, "config", lambda: {})
    monkeypatch.setattr(item_work, "enabled", lambda: False)
    ea = tmp_path / "ea"
    (ea / "letters").mkdir(parents=True)
    monkeypatch.setattr(doc_text, "EA_DIR", ea)
    C._TICKED.clear()
    C._CHECKED.clear()
    CO._PENDING.clear()
    CO._LOADED.clear()
    CO.set_hooks()
    yield tmp_path
    P._SETTINGS_CACHE.clear()


def _snap(things=(), projects=None, **kw) -> C.Snap:
    return C.Snap(today=TODAY, now=NOW, things=list(things), projects=dict(projects or {}), **kw)


def _letter(key="case:c1", *, state="accepted", due="2026-12-15", missing=(), questions=(), name="Dana Reyes",
            decision="accepted", **kw) -> C.Thing:
    dests = [{"id": "d1", "name": "Graduate program", "state": state, "due": due, "method": "portal"}]
    case = {"id": key[5:], "case_kind": "letter", "decision": decision, "counterpart_name": name,
            "counterpart_email": "dana@example.edu", "destinations": dests, "questions": [],
            "notes": "Took two of the owner's courses and spent a year in the lab."}
    letter = {"destinations": dests, "missing": {"materials": list(missing)}, "questions": list(questions),
              "materials": {"cv": ["cv.txt"]}}
    return C.Thing(key=key, title=name, due=due, case=case, letter=letter, **kw)


def _kind(t: C.Thing, **kw) -> str:
    return C.kind_of(t, TODAY, {**C.settings(), **kw})


# ── each kind, with its near miss ───────────────────────────────────

def test_a_letter_he_said_yes_to_with_no_draft_is_his_points(env):
    assert _kind(_letter()) == "letter_points"
    assert _kind(_letter(due="2026-11-20")) == "letter_points"            # overdue counts
    assert _kind(_letter(state="drafted")) == ""                          # a draft exists
    assert _kind(_letter(missing=["cv"])) == ""                           # only the person can send it
    assert _kind(_letter(due="2027-02-01")) == ""                         # past the planning window
    assert _kind(_letter(due="")) == ""                                   # no date yet


def test_a_letter_with_open_form_questions_is_its_questions(env):
    q = [{"dest": "d1", "id": "q1", "question": "Rank among students you have taught",
          "options": ["top 1%", "top 5%"], "rating": True}]
    assert _kind(_letter(state="drafted", questions=q)) == "letter_questions"
    assert _kind(_letter(state="drafted", questions=())) == ""            # nothing open
    asked = _letter(state="asked", questions=q, decision="")
    assert _kind(asked) == "answers"                                      # still asked: his yes first


def test_answers_are_a_new_case_an_open_question_or_offered_choices(env):
    new = _letter(state="asked", decision="")
    assert _kind(new) == "answers"
    assert _kind(_letter(state="drafted")) == ""                          # answered, nothing open
    other = C.Thing(key="case:f1", title="Travel form", case={"id": "f1", "case_kind": "form", "decision": "accepted",
                    "parts": [{"state": "accepted"}],
                    "questions": [{"id": "qq", "kind": "decision", "text": "Which budget line?",
                                   "choices": ["A", "B"], "answer": ""}]})
    assert _kind(other) == "answers"
    which = C.Thing(key="case:f2", case={"id": "f2", "case_kind": "form", "decision": "accepted",
                    "parts": [{"state": "accepted"}],
                    "questions": [{"id": "q2", "kind": "part", "text": "Which one?", "answer": ""}]})
    assert _kind(which) == ""                                             # needs him to read a notice
    row = C.Thing(key="conv:x", title="Seminar date", reply=True, offered=("Tuesday", "Thursday"))
    assert _kind(row) == "answers"
    assert _kind(C.Thing(key="conv:y", reply=True)) == ""                 # Tacitus drafts it alone


def test_a_reply_tacitus_cannot_write_alone_is_its_line(env):
    t = C.Thing(key="conv:r", title="Budget question", reply=True, unknown=("Whether the budget is final.",))
    assert _kind(t) == "reply_lines"
    assert _kind(C.Thing(key="conv:r2", reply=True, asked="Do we accept the new date?")) == "reply_lines"
    assert _kind(C.Thing(key="conv:r3", reply=True)) == ""
    assert _kind(C.Thing(key="conv:r4", reply=False, unknown=("x",))) == ""


def test_a_dated_task_inside_the_window_with_no_work_is_a_plan(env):
    t = C.Thing(key="row:t1", title="Field trial report", type="task", due="2026-12-14",
                last_action_at="2026-11-20")
    assert _kind(t) == "plan"
    assert _kind(C.Thing(key="row:t2", type="task", due="2026-12-03")) == ""     # too soon to plan
    assert _kind(C.Thing(key="row:t3", type="task", due="2026-12-14", last_action_at="2026-11-29")) == ""
    assert _kind(C.Thing(key="row:t4", type="task", due="2026-12-14", has_draft=True)) == ""
    assert _kind(C.Thing(key="row:t5", type="response_needed", due="2026-12-14")) == ""


def test_a_project_with_open_items_and_no_next_action_is_a_plan(env):
    t = C.Project(id="p-trial", name="the field trial", horizon="project", open_items=2,
                  last_decision="2026-11-25")
    got = C.candidates(_snap(projects={"p-trial": t}))
    assert [(c["key"], c["kind"]) for c in got] == [("project:p-trial", "plan")]
    stale = C.Project(id="p2", name="the course", horizon="project", open_items=3, next_actions="Book rooms",
                      last_decision="2026-10-01")
    assert [c["key"] for c in C.candidates(_snap(projects={"p2": stale}))] == ["project:p2"]
    assert C.candidates(_snap(projects={"p3": C.Project(id="p3", horizon="project", open_items=1)})) == []
    fresh = C.Project(id="p4", horizon="project", open_items=3, next_actions="Book rooms",
                      last_decision="2026-11-28")
    assert C.candidates(_snap(projects={"p4": fresh})) == []
    area = C.Project(id="p5", horizon="area", open_items=4)
    assert C.candidates(_snap(projects={"p5": area})) == []


def test_an_item_he_keeps_moving_or_leaves_on_home_is_put_off(env):
    assert _kind(C.Thing(key="row:b", title="Budget form", later=2)) == "put_off"
    assert _kind(C.Thing(key="row:b", later=1)) == ""
    assert _kind(C.Thing(key="row:c", shown=3)) == "put_off"
    assert _kind(C.Thing(key="row:c", shown=2)) == ""


def test_his_mark_puts_an_item_on_with_no_other_kind(env):
    got = C.candidates(_snap([C.Thing(key="row:m", title="Lab move", marked=True)]))
    assert [(c["key"], c["kind"], c["marked"]) for c in got] == [("row:m", "put_off", True)]


def test_the_hard_filters_come_first(env):
    good = C.Thing(key="row:b", title="Budget form", later=3)
    assert len(C.candidates(_snap([good]))) == 1
    for bad in (C.Thing(key="row:b", later=3, state="confirm"), C.Thing(key="row:b", later=3, state="done"),
                C.Thing(key="row:b", later=3, step="confirm"), C.Thing(key="row:b", later=3, no_reply=True),
                C.Thing(key="case:r", later=3, case={"case_kind": "review"})):
        assert C.candidates(_snap([bad])) == [], bad
    kept = C.Thing(key="conv:k", later=3, level="local")
    assert C.candidates(_snap([kept])) == []                              # handoff_reads off
    assert len(C.candidates(_snap([kept], full=True))) == 1               # handoff_reads full
    assert C.candidates(_snap([good], mode="travel")) == []
    assert C.candidates(_snap([good], mode="vacation")) == []


# ── the batches ──────────────────────────────────────────────────────

def test_a_batch_is_one_kind_filled_to_about_fifteen_minutes(env):
    letters = [_letter(key=f"case:c{i}", name=f"Person {i}", due=f"2026-12-{10 + i}") for i in range(4)]
    answers = [C.Thing(key=f"conv:a{i}", title=f"Question {i}", reply=True, offered=("Yes", "No"))
               for i in range(9)]
    got = C.pick(C.candidates(_snap(letters + answers)), NOW, cfg={**C.settings(), "batches": 4})
    shape = sorted((b["kind"], len(b["items"]), b["minutes"]) for b in got)
    assert shape == [("answers", 2, 4), ("answers", 7, 14), ("letter_points", 1, 5), ("letter_points", 3, 15)]
    first = next(b for b in got if b["kind"] == "letter_points" and len(b["items"]) == 3)
    assert first["line"] == ("Your points for 3 letters: Person 0, Person 1 and Person 2. About 15 minutes.")
    # three batches by default: a kind once before any kind twice
    three = C.pick(C.candidates(_snap(letters + answers)), NOW)
    assert [b["kind"] for b in three].count("answers") <= 2 and len(three) == 3
    assert {b["kind"] for b in three[:2]} == {"answers", "letter_points"}


def test_a_plan_batch_takes_the_answers_on_its_project(env):
    plan = C.Thing(key="row:t1", title="the field trial", type="task", due="2026-12-14", project="p1")
    same = [C.Thing(key=f"conv:q{i}", title=f"Q{i}", reply=True, offered=("A", "B"), project="p1") for i in range(4)]
    other = C.Thing(key="conv:o", title="Other", reply=True, offered=("A", "B"), project="p2")
    got = C.pick(C.candidates(_snap([plan, *same, other])), NOW)
    b = next(b for b in got if b["kind"] == "plan")
    assert [c["key"] for c in b["items"]] == ["row:t1", "conv:q0", "conv:q1"] and b["minutes"] == 14
    assert b["line"] == "A plan for the field trial, due Mon Dec 14 and 2 answers. About 14 minutes."
    # the plan's answers are not offered again beside it; one plan per project
    assert all(not {"conv:q0", "conv:q1"} & {c["key"] for c in b2["items"]} for b2 in got if b2 is not b)
    assert b["project"] == "p1" and all(b2["project"] == "" for b2 in got if b2 is not b)


def test_the_score_is_work_times_urgency_times_his_record(env):
    overdue = C.Thing(key="row:x", title="Overdue form", later=2, due="2026-11-20")
    later = C.Thing(key="conv:y", title="Seminar", reply=True, offered=("A", "B"), due="2027-03-01")
    got = C.pick(C.candidates(_snap([overdue, later])), NOW)
    scores = {b["kind"]: b["score"] for b in got}
    assert scores == {"put_off": 2.0, "answers": 0.5}
    weighted = C.pick(C.candidates(_snap([overdue, later])), NOW,
                      cfg={**C.settings(), "weights": {**C.WEIGHTS, "answers": 4.0}})
    assert [b["kind"] for b in weighted] == ["answers", "put_off"]
    marked = C.Thing(key="conv:y", title="Seminar", reply=True, offered=("A", "B"), due="2027-03-01", marked=True)
    assert C.pick(C.candidates(_snap([overdue, marked])), NOW)[1]["score"] == 0.75


def test_a_kind_not_offered_lately_takes_the_last_place(env):
    things = ([_letter(key=f"case:c{i}", name=f"P{i}") for i in range(6)]
              + [C.Thing(key=f"conv:a{i}", title=f"Q{i}", reply=True, offered=("A",)) for i in range(16)]
              + [C.Thing(key=f"conv:r{i}", title=f"R{i}", reply=True, unknown=("x",)) for i in range(3)]
              + [C.Thing(key="row:z", title="Old thing", later=2, due="2027-04-01")])
    rec = {"days": {"2026-11-28": {"batches": ["k1", "k2", "k3"]}},
           "commutes": {"k1": {"kind": "letter_points"}, "k2": {"kind": "answers"}, "k3": {"kind": "reply_lines"}}}
    plain = C.pick(C.candidates(_snap(things)), NOW)
    assert [b["kind"] for b in plain] == ["letter_points", "answers", "reply_lines"]
    got = C.pick(C.candidates(_snap(things)), NOW, record=rec)
    assert [b["kind"] for b in got] == ["letter_points", "answers", "put_off"] and got[-1]["explore"] is True
    seen = {"days": {**rec["days"], "2026-11-29": {"batches": ["k4"]}},
            "commutes": {**rec["commutes"], "k4": {"kind": "put_off"}}}
    assert [b["kind"] for b in C.pick(C.candidates(_snap(things)), NOW, record=seen)] == [
        "letter_points", "answers", "reply_lines"]


# ── the rest rule ────────────────────────────────────────────────────

def test_an_item_passed_over_three_times_rests_two_weeks(env):
    t = C.Thing(key="row:b", title="Budget form", later=3)
    rec = {"skips": {"row:b": ["2026-11-20", "2026-11-24", "2026-11-26"]}}
    assert C.candidates(_snap([t], record=rec)) == []
    assert len(C.candidates(_snap([t], record={"skips": {"row:b": ["2026-11-24", "2026-11-26"]}}))) == 1
    old = {"skips": {"row:b": ["2026-11-01", "2026-11-05", "2026-11-16"]}}
    assert len(C.candidates(_snap([t], record=old))) == 1                  # 15 days after the last


def test_a_day_he_started_one_passes_over_the_others_once(env):
    rec = {"days": {"2026-11-30": {"batches": ["a", "b"]}, "2026-11-27": {"batches": ["c"]}},
           "commutes": {"a": {"state": "started", "items": [{"key": "row:1"}]},
                        "b": {"state": "offered", "items": [{"key": "row:2"}, {"key": "row:3"}]},
                        "c": {"state": "offered", "items": [{"key": "row:4"}]}}}
    C._settle_skips(rec, TODAY)
    assert rec["skips"] == {"row:2": ["2026-11-30"], "row:3": ["2026-11-30"]}
    C._settle_skips(rec, TODAY)
    assert rec["skips"] == {"row:2": ["2026-11-30"], "row:3": ["2026-11-30"]}   # once


# ── learning ─────────────────────────────────────────────────────────

def _days(picks: dict) -> dict:
    rec: dict = {"days": {}, "commutes": {}}
    for n in range(1, 9):
        day = f"2026-11-{n + 10:02d}"
        ids = []
        for kind, state in picks.items():
            cid = f"{day}-{kind}"
            rec["commutes"][cid] = {"kind": kind, "state": state(n) if callable(state) else state}
            ids.append(cid)
        rec["days"][day] = {"batches": ids}
    return rec


def test_the_weight_per_kind_learns_from_picks_and_orders_back(env):
    rec = _days({"letter_points": "done", "answers": "offered", "reply_lines": lambda n: "started"})
    w = C.learned_weights(rec, TODAY)
    assert w["letter_points"] > w["reply_lines"] > w["answers"]
    assert all(0.25 <= v <= 4 for v in w.values())
    nothing = _days({"letter_points": "offered", "answers": "offered"})
    assert C.learned_weights(nothing, TODAY) == {}                        # a day he did nothing teaches nothing


def test_the_learner_never_moves_a_weight_he_set(env):
    P.update(lambda d: P.set_setting(d, "commute.weight.answers", 2.5, provenance="owner", quote="favour answers"))
    rec = _days({"letter_points": "done", "answers": "offered"})
    got = C.learn(rec, TODAY)
    assert "answers" not in got and "letter_points" in got
    assert P.setting("commute.weight.letter_points", 1.0).provenance == "learned"
    assert P.setting("commute.weight.answers", 1.0).value == 2.5


# ── the record, the tick and the shadow ──────────────────────────────

def _things():
    return [_letter(key="case:c1", name="Dana Reyes"), _letter(key="case:c2", name="Lee Park", due="2026-12-18"),
            C.Thing(key="conv:q1", title="Seminar date", reply=True, offered=("Tue", "Thu"), project="p1"),
            C.Thing(key="row:b", title="Budget form", later=2)]


def test_the_shadow_logs_kinds_scores_and_hashed_keys_and_no_titles(env):
    got = C.tick("shadow", now=NOW, build=lambda **kw: _snap(_things()))
    assert got == {"day": "2026-12-01", "mode": "shadow", "batches": 3}
    text = (env / "private" / "commute" / "shadow.jsonl").read_text()
    for word in ("Dana", "Reyes", "Lee Park", "Seminar", "Budget", "case:c1", "conv:q1", "row:b"):
        assert word not in text
    lines = [json.loads(x) for x in text.splitlines()]
    assert {x["kind"] for x in lines} == {"letter_points", "answers", "put_off"}
    assert all(i["key"].startswith("#") or i["key"].startswith("row:#") or len(i["key"]) <= 20
               for x in lines for i in x["items"])
    # once a morning, and never a record of batches in shadow
    assert C.tick("shadow", now=NOW + 600, build=lambda **kw: _snap(_things())) is None
    assert C.today_commutes(NOW) == []


def test_the_tick_runs_only_on_his_days_in_the_window_after_the_briefing(env):
    build = lambda **kw: _snap(_things())  # noqa: E731
    assert C.tick("off", now=NOW, build=build) is None
    assert C.tick("on", now=NOW, build=build, briefed=False) is None
    sat = datetime(2026, 12, 5, 7, 30, tzinfo=ZONE).timestamp()
    assert C.tick("on", now=sat, build=build) is None
    noon = datetime(2026, 12, 1, 11, 30, tzinfo=ZONE).timestamp()
    assert C.tick("on", now=noon, build=build) is None
    early = datetime(2026, 12, 1, 4, 30, tzinfo=ZONE).timestamp()
    assert C.tick("on", now=early, build=build) is None
    assert C.tick("on", now=NOW, build=build)["batches"] == 3
    cs = C.today_commutes(NOW)
    assert [c["state"] for c in cs] == ["offered"] * 3
    assert all(len(c["code"]) == C.CODE_LEN and c["id"].startswith("commute-2026-12-01-") for c in cs)
    assert cs[0]["items"][0]["label"] == "L1"
    P.update(lambda d: P.set_setting(d, "commute.days", "sat", provenance="owner", quote="saturdays"))
    C._TICKED.clear()
    assert C.tick("on", now=sat, build=build)["batches"] == 3


def test_the_card_payload_the_start_and_not_today(env):
    C.tick("on", now=NOW, build=lambda **kw: _snap(_things()))
    card = C.card(NOW)
    assert card["show"] and card["title"] == "For your commute" and len(card["lines"]) == 3
    assert card["lines"][0]["line"].startswith("Your points for 2 letters: Dana Reyes and Lee Park.")
    got = C.act(1, "start", now=NOW)
    assert got["ok"] and got["said"].startswith("On your commute: Your points for 2 letters")
    assert C.card(NOW)["started"].startswith("On your commute:")
    assert C.act(2, "not_today", now=NOW)["ok"]
    assert C.card(NOW)["show"] is False
    assert C.act(9, "start", now=NOW)["ok"] is False


# ── the file ─────────────────────────────────────────────────────────

def _world(env):
    path = W.build(env / "obligations-ledger.db")
    snap = R.Snap(today=W.TODAY, rows={r["id"]: r for r in W.open_rows(path)}, cases=[W.CASE])
    return path, snap


def _contexts(path, snap):
    def read(keys):
        conn = sqlite3.connect(str(path))
        try:
            return {k: ic.for_item(k, purpose="commute", reader="hosted", snap=snap, conn=conn, records=False)
                    for k in keys}
        finally:
            conn.close()
    return read


def _stored(items, kind="reply_lines", cid="commute-2026-12-01-1", code="K7QM2X", project=""):
    return {"id": cid, "code": code, "day": "2026-12-01", "kind": kind, "minutes": 4, "project": project,
            "line": "What to say in 2 replies. About 4 minutes.", "items": items, "state": "offered"}


def test_the_file_holds_a_kept_item_as_its_fixed_line_with_handoff_reads_off(env):
    path, rsnap = _world(env)
    things = [C.Thing(key="conv:conv-panel", title="Panel invitation", reply=True, level="full",
                      unknown=("Whether he joins in April.",)),
              C.Thing(key="conv:conv-kept", title="A kept message", reply=True, level="local",
                      unknown=("The applicant's deadline.",))]
    c = _stored([{"label": "L1", "key": "conv:conv-panel", "kind": "reply_lines", "level": "full"},
                 {"label": "L2", "key": "conv:conv-kept", "kind": "reply_lines", "level": "local"}])
    text, m = C.brief(c, _snap(things), contexts=_contexts(path, rsnap), people={})
    assert "Join the review panel in April." in text                     # the full item's ask
    assert "Whether he joins in April." in text
    assert "Asks about the deadline" not in text and "The applicant's deadline." not in text
    assert "A kept message from 2026-03-08 needs you." in text
    assert "Tacitus left this item's text out. It stays on Robin's machine." in text
    assert [(i["label"], i["level"], i["view"], i["left_out"]) for i in m["items"]] == [
        ("L1", "full", "full", False), ("L2", "local", "fixed line", True)]
    assert C.left_out_line(m) == "One message stays on your machine. Claude will not see it."
    # no ids, no addresses on the page; the labels and the order's shape are
    for bad in ("response-panel", "conv-panel", "conv-kept", "@example.org"):
        assert bad not in text
    assert "ITEM L1" in text and "ITEM L2" in text and "commute: commute-2026-12-01-1  code: K7QM2X" in text
    assert "TACITUS RETURN" in text and text.rstrip().endswith("```")
    assert "\u2014" not in text


def test_the_file_reads_everything_at_full_with_handoff_reads_full(env, monkeypatch):
    monkeypatch.setattr(remote_llm, "config", lambda: {"handoff_reads": "full"})
    assert C.handoff_reads() == "off"                                     # not the owner's process
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)
    assert C.handoff_reads() == "full"
    path, rsnap = _world(env)
    things = [C.Thing(key="conv:conv-kept", title="Applicant deadline", reply=True, level="local",
                      unknown=("The applicant's deadline.",))]
    c = _stored([{"label": "L1", "key": "conv:conv-kept", "kind": "reply_lines", "level": "local"}])
    text, m = C.brief(c, _snap(things, full=True), contexts=_contexts(path, rsnap), people={})
    assert "Say when the deadline is." in text and "The applicant's deadline." in text
    assert m["items"][0]["view"] == "full" and not m["items"][0]["left_out"] and m["full"] is True
    # another process reads it off: the one rule, never a caller's word
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: False)
    assert C.handoff_reads() == "off"


def _docx(path: Path, text: str) -> None:
    body = ('<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="http://schemas.openxmlformats.org/'
            f'wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>')
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/'
                   'package/2006/content-types"/>')
        z.writestr("word/document.xml", body)


def test_a_letters_materials_go_in_as_text_at_full_and_never_below(env, monkeypatch):
    folder = env / "ea" / "letters" / "dana-reyes" / "materials"
    folder.mkdir(parents=True)
    (folder / "cv.txt").write_text("Dana Reyes\nB.S. in Physics, 2025\nLab assistant, two years\n")
    _docx(folder / "statement.docx", "I want to build robots that work in the field.")
    t = _letter(questions=[{"dest": "d1", "id": "q1", "question": "Rank among students you have taught",
                            "options": ["top 1%", "top 5%", "top 10%"], "rating": True}])
    t.case["materials"] = [{"kind": "cv", "ref": str(folder / "cv.txt")},
                           {"kind": "statement", "ref": str(folder / "statement.docx")}]
    c = _stored([{"label": "L1", "key": "case:c1", "kind": "letter_points", "level": "full"}],
                kind="letter_points")
    full, m = C.brief(c, _snap([t], full=True), contexts=lambda keys: {},
                      people={"dana@example.edu": "a student in the owner's lab"})
    assert "B.S. in Physics, 2025" in full and "build robots that work in the field" in full
    assert [x["kind"] for x in m["items"][0]["materials"]] == ["cv", "statement"]
    assert "How Robin knows Dana Reyes, and for how long." in full
    assert '"Rank among students you have taught" (top 1%, top 5%, top 10%)' in full
    assert "Took two of the owner's courses" in full and "a student in the owner's lab" in full
    assert "Place: Graduate program, due Tue Dec 15, by portal, accepted" in full
    assert "First, Dana Reyes. How do you know them, and for how long?" in full
    # with handoff_reads off the materials stay out, whatever the level
    off, m2 = C.brief(c, _snap([t]), contexts=lambda keys: {}, people={})
    assert "B.S. in Physics" not in off and m2["items"][0]["materials"] == []
    assert "Materials on file: cv (1)" in off
    # at a kept level the names and the places stay out too
    t.level = "facts"
    kept, m3 = C.brief(dict(c, items=[dict(c["items"][0], level="facts")]), _snap([t]),
                       contexts=lambda keys: {}, people={})
    assert m3["items"][0]["view"] == "facts" and "Graduate program" not in kept and "Took two" not in kept


def test_the_file_stays_within_its_size_shedding_in_order(env):
    folder = env / "ea" / "letters" / "m"
    folder.mkdir(parents=True)
    things, items = [], []
    for i in range(5):
        (folder / f"cv{i}.txt").write_text(("Publication line for the record. " * 200) + f"END{i}")
        t = _letter(key=f"case:c{i}", name=f"Person {i}")
        t.case["materials"] = [{"kind": "cv", "ref": str(folder / f"cv{i}.txt")}]
        t.case["notes"] = "Long notes. " * 60
        things.append(t)
        items.append({"label": f"L{i + 1}", "key": f"case:c{i}", "kind": "letter_points", "level": "full"})
    limits = {"mail": 4000, "message": 1000, "attachment": 3000}
    text, m = C.brief(_stored(items, kind="letter_points"), _snap(things, full=True), contexts=lambda keys: {},
                      people={}, limits=limits)
    assert len(text) <= C.BRIEF_CHARS + limits["mail"] and m["chars"] == len(text)
    assert "halved" in m["shed"] and m["dropped"] == []
    assert "ITEM L5" in text and "commute: commute-2026-12-01-1" in text
    assert all(x["chars"] <= C.EXTRA_MIN * 4 for i in m["items"] for x in i["materials"])
    # with handoff_reads off the same letters hold no materials and fit the file's own size
    off, m2 = C.brief(_stored(items, kind="letter_points"), _snap(things), contexts=lambda keys: {}, people={})
    assert len(off) <= C.BRIEF_CHARS and not any(i["materials"] for i in m2["items"])


# ── the mail as text, at full only ───────────────────────────────────

MAIL = {
    "conv-panel": [
        {"from": "Robin Vale", "sent": "2026-03-06T08:00:00Z",
         "text": "Would you join the review panel in April? We meet on the 14th.",
         "attachments": [{"name": "panel-charge.docx", "text": "The panel reviews six proposals in one day."}]},
        {"from": "Lee Park", "sent": "2026-03-07T09:30:00Z",
         "text": "Adding: travel is covered, and the room has a screen.", "attachments": []},
    ],
    "conv-kept": [
        {"from": "An Applicant", "sent": "2026-03-08T09:00:00Z",
         "text": "My application deadline moved to March 20.", "attachments": []},
    ],
}


def _reader(calls):
    def read(conv, provider):
        calls.append((conv, provider))
        return [dict(m) for m in MAIL.get(conv, [])]
    return read


def _mail_contexts(path, snap, calls, limits=None):
    def read(keys):
        conn = sqlite3.connect(str(path))
        try:
            return {k: ic.for_item(k, purpose="commute", reader="hosted", snap=snap, conn=conn, records=False,
                                   mail={"read": _reader(calls), "limits": limits}) for k in keys}
        finally:
            conn.close()
    return read


def test_the_mail_text_part_is_built_only_where_its_view_is_full(env, monkeypatch):
    path, rsnap = _world(env)
    calls: list = []
    off = _mail_contexts(path, rsnap, calls)(["conv:conv-panel", "conv:conv-kept"])
    assert calls == []                                                # nothing read: no reader gets it
    assert all("mail_text" not in c.parts and "mail_text" not in c.packed for c in off.values())
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)
    monkeypatch.setattr(remote_llm, "config", lambda: {"handoff_reads": "full"})
    full = _mail_contexts(path, rsnap, calls)(["conv:conv-panel", "conv:conv-kept"])
    assert sorted(calls) == [("conv-kept", "outlook"), ("conv-panel", "outlook")]
    panel = full["conv:conv-panel"]
    assert panel.views["mail_text"] == "full" and panel.parts["mail_text"].provenance == "mail"
    msgs = panel.packed["mail_text"]["threads"][0]["messages"]
    assert [m["from"] for m in msgs] == ["Robin Vale", "Lee Park"]   # oldest first
    assert full["conv:conv-kept"].views["mail_text"] == "full"
    # another purpose never builds it, whatever the setting
    conn = sqlite3.connect(str(path))
    try:
        calls.clear()
        review = ic.for_item("conv:conv-panel", purpose="review", reader="hosted", snap=rsnap, conn=conn,
                             records=False, mail={"read": _reader(calls)})
    finally:
        conn.close()
    assert calls == [] and "mail_text" not in review.parts


def test_the_mail_text_part_keeps_its_bounds_and_drops_the_oldest_first():
    msgs = [{"from": "A", "sent": f"2026-03-0{i}T09:00:00Z", "text": f"message {i} " + "x" * 300,
             "attachments": [{"name": "a.pdf", "text": "y" * 500}]} for i in range(1, 6)]
    part = ic.mail_part(["c1", "c2"], read=lambda conv, prov: msgs if conv == "c1" else [],
                        limits={"message": 100, "attachment": 50, "total": 450})
    ms = part.data["threads"][0]["messages"]
    assert all(len(m["text"]) <= 100 and len(m["attachments"][0]["text"]) <= 50 for m in ms)
    assert [m["text"][:9] for m in ms] == ["message 3", "message 4", "message 5"]
    assert "a thread of the item could not be read" in part.gaps
    assert "older messages left out for length" in part.gaps


def test_the_file_holds_each_items_mail_as_text_at_full(env, monkeypatch):
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)
    monkeypatch.setattr(remote_llm, "config", lambda: {"handoff_reads": "full"})
    path, rsnap = _world(env)
    calls: list = []
    things = [C.Thing(key="conv:conv-panel", title="Panel invitation", reply=True, level="full"),
              C.Thing(key="conv:conv-kept", title="Applicant deadline", reply=True, level="local")]
    c = _stored([{"label": "L1", "key": "conv:conv-panel", "kind": "reply_lines", "level": "full"},
                 {"label": "L2", "key": "conv:conv-kept", "kind": "reply_lines", "level": "local"}])
    text, m = C.brief(c, _snap(things, full=True), contexts=_mail_contexts(path, rsnap, calls), people={})
    assert text.index("Would you join the review panel in April?") < text.index("travel is covered")
    assert "- Fri Mar 6, Robin Vale:" in text and "- Sat Mar 7, Lee Park:" in text
    assert "Attached file panel-charge.docx, as text:" in text
    assert "The panel reviews six proposals in one day." in text
    assert "My application deadline moved to March 20." in text      # kept mail too, by his setting
    assert "@" not in text.split("## For Claude")[1].split("## Work order format")[0]
    assert [i["mail"]["messages"] for i in m["items"]] == [2, 1]
    # off: no mail is read and none is in the file; the record's ask and gists stand
    monkeypatch.setattr(remote_llm, "config", lambda: {"handoff_reads": "off"})
    calls.clear()
    things[1].level = "local"
    off, m2 = C.brief(c, _snap(things), contexts=_mail_contexts(path, rsnap, calls), people={})
    assert calls == [] and "Would you join" not in off and "My application deadline" not in off
    assert "Join the review panel in April." in off and [i["mail"]["messages"] for i in m2["items"]] == [0, 0]


def test_the_mail_text_sheds_files_then_older_messages_to_fit(env, monkeypatch):
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)
    monkeypatch.setattr(remote_llm, "config", lambda: {"handoff_reads": "full"})
    path, rsnap = _world(env)
    long = [{"from": "Robin Vale", "sent": f"2026-03-0{i}T08:00:00Z", "text": f"Point {i}. " + "z" * 2500,
             "attachments": [{"name": "notes.pdf", "text": "w" * 2500}]} for i in range(1, 7)]
    monkeypatch.setitem(MAIL, "conv-panel", long)
    things = [C.Thing(key="conv:conv-panel", title="Panel invitation", reply=True, level="full")]
    c = _stored([{"label": "L1", "key": "conv:conv-panel", "kind": "reply_lines", "level": "full"}])
    limits = {"mail": 1200, "message": 3000, "attachment": 3000}
    text, m = C.brief(c, _snap(things, full=True), contexts=_mail_contexts(path, rsnap, [], limits), people={},
                      limits=limits)
    assert len(text) <= C.BRIEF_CHARS + limits["mail"]
    assert m["shed"][:2] == ["halved", "files"] and "older messages" in m["shed"]
    assert "Point 6." in text and "Point 1." not in text               # the newest stay


def test_the_owners_read_of_a_thread_takes_its_documents_as_text_and_keeps_no_copy(env, monkeypatch):
    calls = []

    def graph(*argv):
        calls.append(argv[0])
        if argv[0] == "get-conversation":
            return {"messages": [
                {"id": "m1", "from": {"name": "Pat Lee", "address": "pat@example.edu"},
                 "sent": "2026-03-02T10:00:00Z", "text": "Here is my CV.", "is_draft": False,
                 "attachments": [{"id": "a1", "name": "cv.docx", "size": 2000, "is_inline": False},
                                 {"id": "a2", "name": "photo.png", "size": 2000, "is_image": True},
                                 {"id": "a3", "name": "logo.pdf", "size": 900, "is_inline": True}]},
                {"id": "m2", "from": {"name": "Robin Vale"}, "sent": "2026-03-03T10:00:00Z",
                 "text": "A draft.", "is_draft": True}]}
        out = Path(argv[argv.index("--output") + 1])
        assert out.parent == env / "private" / "commute" / "tmp"
        _docx(out, "Pat Lee: B.S. in Geology, two field seasons.")
        return {"saved": str(out)}
    monkeypatch.setattr(C, "GRAPH", graph)
    got = C.read_thread("conv-cv")
    assert got == [{"from": "Pat Lee", "sent": "2026-03-02T10:00:00Z", "text": "Here is my CV.",
                    "attachments": [{"name": "cv.docx",
                                     "text": "Pat Lee: B.S. in Geology, two field seasons."}]}]
    assert calls == ["get-conversation", "download-attachment"]
    assert list((env / "private" / "commute" / "tmp").iterdir()) == []


def test_prepare_puts_the_file_in_the_web_store_and_keeps_its_manifest(env):
    C.tick("on", now=NOW, build=lambda **kw: _snap(_things()))
    added = []

    class Store:
        def add_file(self, fid, channel, name, data, mimetype):
            added.append((fid, channel, name, data, mimetype))
            return {"id": "f12", "name": name, "size": len(data)}
    got = C.prepare(1, now=NOW, store=Store(), channel="D-owner", snap=_snap(_things()),
                    contexts=lambda keys: {}, people={})
    assert got["ok"] and got["file"]["id"] == "f12" and got["file"]["mimetype"] == "text/markdown"
    assert added[0][0].startswith("owner-commute-") and len(added[0][0]) > 30   # random, owner-only
    assert got["file"]["name"] == "commute-letter-points-2026-12-01.claude.md"
    fid, channel, name, data, mimetype = added[0]
    assert channel == "D-owner"
    assert data.decode().startswith("> From Tacitus: no mail kept on this machine is in this file.\n\n"
                                    "# Commute: Your points for 2 letters")
    c = C.today_commutes(NOW)[0]
    assert c["state"] == "prepared" and c["brief"]["chars"] == len(data) and c["file"]["id"] == "f12"
    assert C.prepare(7, now=NOW, store=Store())["ok"] is False
    # nothing in the resident's space: the only copy is the web store's
    assert not list((env / "ea").rglob("*.claude.md"))


def test_a_mark_names_an_item_and_puts_it_first(env):
    with pytest.raises(C.CommuteError):
        C.mark("anything at all")
    C.mark("row:b", now=NOW)
    assert "row:b" in C.load_record()["marks"]


# ── the settings' kinds ──────────────────────────────────────────────

def test_the_commute_settings_take_mornings_weekdays_and_weights(env):
    assert P.check_value("commute.from", "7:05") == "07:05"
    assert P.check_value("commute.days", "Monday, wed") == ["mon", "wed"]
    assert P.check_value("commute.weight.plan", 4) == 4.0
    for key, bad in (("commute.until", "13:00"), ("commute.until", "25:00"), ("commute.days", "someday"),
                     ("commute.weight.plan", 9), ("commute.weight.plan", True)):
        with pytest.raises(ValueError):
            P.check_value(key, bad)


# ── the files made ahead, kept current, and swept ───────────────────

class Store:
    """The web store as the commute uses it: files in, files out."""

    def __init__(self):
        self.files: dict = {}
        self.added = 0

    def add_file(self, fid, channel, name, data, mimetype):
        self.files[fid] = (channel, name, data, mimetype)
        self.added += 1
        return {"id": fid, "name": name, "size": len(data)}

    def remove_file(self, fid):
        return self.files.pop(fid, None) is not None


def _at(hour, minute=0, day=1):
    return datetime(2026, 12, day, hour, minute, tzinfo=ZONE).timestamp()


def _ready(store, now=NOW, things=None, **kw):
    snap = _snap(_things() if things is None else things)
    return C.ready(now, store=store, channel="D-owner", build=lambda **k: snap, contexts=lambda keys: {}, people={},
                   **kw)


def _nth(kind):
    return next(i for i, c in enumerate(C.today_commutes(NOW), 1) if c["kind"] == kind)


def test_the_morning_files_are_made_ahead_and_the_card_carries_them(env):
    C.tick("on", now=NOW, build=lambda **kw: _snap(_things()))
    store, told = Store(), []
    assert [line["file"] for line in C.card(NOW)["lines"]] == [None] * 3          # picked, not made yet
    got = _ready(store, changed=lambda: told.append(1))
    assert got == {"built": [1, 2, 3], "gone": [], "removed": []} and len(told) == 3
    card = C.card(NOW)
    assert [line["button"] for line in card["lines"]] == ["Send to Claude"] * 3
    files = [line["file"] for line in card["lines"]]
    assert set(store.files) == {f["id"] for f in files}
    assert all(f["id"].startswith("owner-commute-") and f["name"].endswith(".claude.md")
               and f["mimetype"] == "text/markdown" for f in files)
    assert all(store.files[f["id"]][0] == "D-owner" for f in files)
    assert [c["state"] for c in C.today_commutes(NOW)] == ["prepared"] * 3
    # the work unchanged: a check later makes nothing again
    assert _ready(store, now=NOW + 600)["built"] == [] and store.added == 3


def test_with_ready_before_the_pick_and_its_files_come_before_the_card(env):
    early = _at(4, 45)
    build = lambda **kw: _snap(_things())  # noqa: E731
    assert C.tick("on", now=early, build=build) is None                   # 0 minutes ahead: at the window
    assert _ready(Store(), now=early)["built"] == []
    P.update(lambda d: P.set_setting(d, "commute.ready_before", 30, provenance="owner", quote="half an hour before"))
    C._TICKED.clear()
    assert C.tick("on", now=early, build=build)["batches"] == 3
    assert _ready(Store(), now=early)["built"] == [1, 2, 3]
    assert C.card(early)["show"] is False                                 # the files are ready, the card not yet
    assert C.card(_at(5, 0))["show"] is True


def test_an_items_version_moves_with_its_state_its_answer_and_new_mail(env):
    t = C.Thing(key="conv:q1", title="Seminar date", reply=True, offered=("Tue", "Thu"))
    row = {"id": "r1", "status": "open", "updated_at": "2026-12-01T06:00:00+00:00",
           "thread_brief": {"messages": [{"received": "2026-11-30T15:00:00+00:00"}]}}
    v = C.version(t, [row])
    assert v == C.version(dataclasses.replace(t), [dict(row)])
    newer = dict(row, thread_brief={"messages": [{"received": "2026-12-01T14:10:00+00:00"}]})
    assert C.version(t, [newer]) != v                                     # new mail on its thread
    assert C.version(t, [dict(row, status="completed")]) != v             # closed
    assert C.version(dataclasses.replace(t, state="held"), [row]) != v    # held
    assert C.version(dataclasses.replace(t, has_draft=True, step="confirm"), [row]) != v   # answered


def test_a_ready_file_is_made_again_when_its_work_changes_and_the_stale_one_leaves(env):
    C.tick("on", now=NOW, build=lambda **kw: _snap(_things()))
    store = Store()
    _ready(store)
    first = [c["file"]["id"] for c in C.today_commutes(NOW)]
    things = _things()
    things[3] = dataclasses.replace(things[3], state="held")              # he held the budget form
    assert _ready(store, now=NOW + 60, things=things)["built"] == []      # inside the check's two minutes
    told = []
    got = _ready(store, now=NOW + 180, things=things, changed=lambda: told.append(C.card(NOW)))
    n = _nth("put_off")
    assert got["built"] == [n] and got["gone"] == []
    # the stale file left the card before the new one was made
    assert told[0]["lines"][n - 1]["file"] is None and told[-1]["lines"][n - 1]["file"] is not None
    after = [c["file"]["id"] for c in C.today_commutes(NOW)]
    assert [a == b for a, b in zip(first, after)] == [i != n for i in (1, 2, 3)]
    assert first[n - 1] not in store.files and after[n - 1] in store.files and len(store.files) == 3


def test_work_done_elsewhere_leaves_its_choice_and_the_others_keep_their_numbers(env):
    C.tick("on", now=NOW, build=lambda **kw: _snap(_things()))
    store = Store()
    _ready(store)
    assert C.today_commutes(NOW)[0]["line"].startswith("Your points for 2 letters")
    things = _things()
    things[1] = _letter(key="case:c2", name="Lee Park", due="2026-12-18", state="drafted")   # drafted elsewhere
    things[2] = dataclasses.replace(things[2], step="confirm")             # answered: its draft waits for Send
    answers = _nth("answers")
    got = _ready(store, now=NOW + 180, things=things)
    assert got["gone"] == [answers] and got["built"] == [1]
    cs = C.today_commutes(NOW)
    assert cs[0]["line"] == "Your points for 1 letter: Dana Reyes. About 5 minutes." and cs[0]["minutes"] == 5
    assert [i["label"] for i in cs[0]["items"]] == ["L1"] and cs[answers - 1]["state"] == "gone"
    assert [line["n"] for line in C.card(NOW)["lines"]] == [i for i in (1, 2, 3) if i != answers]
    text = store.files[cs[0]["file"]["id"]][2].decode()
    assert len(store.files) == 2 and "Dana Reyes" in text and "Lee Park" not in text
    assert C.prepare(answers, now=NOW, store=store, tap=True)["said"] == "That work is done already."
    assert C.act(answers, "start", now=NOW)["said"] == "That work is done already."


def test_a_plan_whose_plan_no_longer_needs_him_leaves_with_its_answers(env):
    plan = C.Thing(key="row:t1", title="Field trial report", type="task", due="2026-12-14",
                   last_action_at="2026-11-20", project="p1")
    ask = C.Thing(key="conv:q1", title="Seminar date", reply=True, offered=("Tue", "Thu"), project="p1")
    C.tick("on", now=NOW, build=lambda **kw: _snap([plan, ask]))
    (c,) = C.today_commutes(NOW)
    assert c["kind"] == "plan" and [i["key"] for i in c["items"]] == ["row:t1", "conv:q1"]
    store = Store()
    _ready(store, things=[plan, ask])
    worked = dataclasses.replace(plan, last_action_at="2026-12-01")      # he worked on it this morning
    got = _ready(store, now=NOW + 180, things=[worked, ask])
    assert got["gone"] == [1] and store.files == {} and C.card(NOW)["show"] is False


def test_a_tap_with_no_file_ready_makes_it_and_the_card_says_ready(env):
    C.tick("on", now=NOW, build=lambda **kw: _snap(_things()))
    store = Store()
    tap = dict(now=NOW, store=store, channel="D-owner", snap=_snap(_things()), contexts=lambda keys: {}, people={},
               tap=True)
    got = C.prepare(2, **tap)
    assert got["ok"] and got["file"]["id"] in store.files
    card = C.card(NOW)
    assert card["wait"] == "Getting it ready. This takes a few seconds."
    assert [line["button"] for line in card["lines"]] == ["Send to Claude", "Ready: open in Claude", "Send to Claude"]
    assert [bool(line["file"]) for line in card["lines"]] == [False, True, False]
    # a second tap on unchanged work gets the same file, made once
    assert C.prepare(2, **tap)["file"]["id"] == got["file"]["id"] and store.added == 1
    # the tick keeps the current file and makes the others
    _ready(store)
    assert store.added == 3 and C.card(NOW)["lines"][1]["file"]["id"] == got["file"]["id"]


def test_after_he_sends_one_the_card_says_where_the_work_order_goes_and_leaves_with_the_window(env):
    C.tick("on", now=NOW, build=lambda **kw: _snap(_things()))
    store = Store()
    _ready(store)
    line = C.today_commutes(NOW)[0]["line"]
    assert C.act(1, "start", now=NOW + 60)["ok"]
    card = C.card(NOW + 120)
    assert card["show"] and card["lines"] == [] and card["not_today"] == "" and card["under"] == ""
    assert card["said"] == [f"On your commute: {line}",
                            "When you arrive, copy Claude's work order and paste it into Ask Tacitus."]
    assert _ready(store, now=NOW + 600)["built"] == []                     # nothing is made after a start

    def state(s):
        def fn(r):
            r["commutes"][C.today_commutes(NOW)[0]["id"]]["state"] = s
        C.update_record(fn)
    state("back")
    assert C.card(NOW + 900)["said"] == ["Tacitus has your work order. It is working on it."]
    state("done")
    assert C.card(NOW + 900)["said"] == ["Tacitus did the work from your commute."]
    for late in (_at(11, 0), _at(13, 0), _at(21, 0)):                       # never into the afternoon or the evening
        assert C.card(late)["show"] is False


def test_files_he_never_sent_leave_the_web_store_once_the_window_closes(env):
    C.tick("on", now=NOW, build=lambda **kw: _snap(_things()))
    store = Store()
    _ready(store)
    sent = C.today_commutes(NOW)[0]["file"]["id"]
    C.act(1, "start", now=NOW + 60)
    assert C.sweep(_at(10, 59), store) == [] and len(store.files) == 3
    gone = C.sweep(_at(11, 0), store)
    assert len(gone) == 2 and set(store.files) == {sent}
    assert [bool(c.get("file")) for c in C.today_commutes(NOW)] == [True, False, False]
    assert C.sweep(_at(11, 1), store) == [] and C.sweep(_at(6, 0, day=2), store) == []   # the sent one stays


def test_an_earlier_mornings_unsent_files_leave_the_next_day(env):
    C.tick("on", now=NOW, build=lambda **kw: _snap(_things()))
    store = Store()
    _ready(store)
    assert len(store.files) == 3
    assert len(C.sweep(_at(0, 5, day=2), store)) == 3 and store.files == {}
    # and ready sweeps first, on its own tick
    C._TICKED.clear()
    C.tick("on", now=_at(7, 30, day=2), build=lambda **kw: _snap(_things()))
    _ready(store, now=_at(7, 30, day=2))
    assert len(store.files) == 3
    assert len(_ready(store, now=_at(0, 1, day=3))["removed"]) == 3 and store.files == {}


def test_not_today_stops_the_files(env):
    C.tick("on", now=NOW, build=lambda **kw: _snap(_things()))
    C.act(0, "not_today", now=NOW)
    assert _ready(Store())["built"] == [] and C.card(NOW)["show"] is False


def test_the_ready_settings_take_minutes_ahead_and_a_check_interval(env):
    assert P.check_value("commute.ready_before", 0) == 0 and P.check_value("commute.ready_before", "30") == 30
    assert P.check_value("commute.check_minutes", 5) == 5
    for key, bad in (("commute.ready_before", 241), ("commute.ready_before", -1), ("commute.check_minutes", 0)):
        with pytest.raises(ValueError):
            P.check_value(key, bad)
    assert C.settings()["ready_before"] == 0 and C.settings()["check"] == 2


# ── his marks: one commute each ──────────────────────────────────────

def test_a_mark_is_cleared_once_its_item_went_out_in_a_file_he_sent(env):
    C.mark("row:b", now=NOW)
    C.mark("conv:q1", now=NOW)
    C.tick("on", now=NOW, build=lambda **kw: _snap(_things(), record=kw["record"]))
    marked = {i["key"]: n for n, c in enumerate(C.today_commutes(NOW), 1) for i in c["items"]}
    assert set(C.load_record()["marks"]) == {"row:b", "conv:q1"}          # both still work: both kept
    assert C.act(marked["row:b"], "start", now=NOW + 60)["ok"]
    assert set(C.load_record()["marks"]) == {"conv:q1"}                   # sent: cleared; not sent: kept
    started = C.today_commutes(NOW)[marked["row:b"] - 1]["started_at"]
    assert C.act(marked["row:b"], "start", now=NOW + 120)["ok"]           # the share's own answer after it
    assert C.today_commutes(NOW)[marked["row:b"] - 1]["started_at"] == started


def test_a_mark_is_cleared_when_its_item_closed(env):
    C.mark("row:b", now=NOW)
    closed = [t for t in _things() if t.key != "row:b"]                    # the next morning it is gone
    C.tick("on", now=NOW, build=lambda **kw: _snap(closed, record=kw["record"]))
    assert "row:b" not in (C.load_record().get("marks") or {})


def test_a_mark_is_cleared_when_its_item_is_no_longer_commute_work(env):
    C.mark("row:b", now=NOW)
    C.mark("conv:q1", now=NOW)
    things = _things()
    things[2] = dataclasses.replace(things[2], step="confirm")             # its draft waits for Send: a tap
    things[3] = dataclasses.replace(things[3], no_reply=True)              # his word: no reply
    C.tick("on", now=NOW, build=lambda **kw: _snap(things, record=kw["record"]))
    assert (C.load_record().get("marks") or {}) == {}


def test_a_trip_clears_no_mark(env):
    C.mark("row:b", now=NOW)
    C.tick("on", now=NOW, build=lambda **kw: _snap([], record=kw["record"], mode="travel"))
    assert "row:b" in C.load_record()["marks"]


# ── the cheap check ──────────────────────────────────────────────────

STAMPED = "2026-11-30T15:00:00Z"


def _stores(env, monkeypatch):
    """A made-up ledger with one reply row, one letter case with an open
    question, and one project, as the stores keep them."""
    monkeypatch.setattr(ledger, "DB_PATH", env / "stamp-ledger.db")
    c = cases.connect()
    project_store.ensure_schema(c)
    for rid in ("r1", "r2"):
        c.execute("INSERT INTO ledger (id, type, status, conversation_id, created_at, updated_at, metadata) "
                  "VALUES (?, 'response_needed', 'open', ?, ?, ?, '{}')", (rid, f"conv-{rid}", STAMPED, STAMPED))
    c.execute("INSERT INTO cases (id, kind, opened, updated_at) VALUES ('k1', 'letter', ?, ?)", (STAMPED, STAMPED))
    c.execute("INSERT INTO case_questions (id, kind, case_id, text, asked_at) "
              "VALUES ('q1', 'decision', 'k1', 'Top five percent?', ?)", (STAMPED,))
    c.execute("INSERT INTO projects (id, name, domain, kind, status, created_at, updated_at) "
              "VALUES ('p1', 'Field trial', 'work', 'project', 'active', ?, ?)", (STAMPED, STAMPED))
    c.commit()
    return c


def test_the_stamp_moves_with_a_row_a_case_or_a_project_and_with_nothing_else(env, monkeypatch):
    c = _stores(env, monkeypatch)
    want = {"x": {"rows": ["r1"], "cases": ["k1"], "projects": ["p1"]}, "none": {"rows": []}}
    first = C.stamps(want)
    assert first["x"] and first["none"] == "" and C.stamps(want) == first
    c.execute("UPDATE ledger SET metadata = ? WHERE id = 'r2'", ('{"thread_brief": {"last_inbound": "x"}}',))
    c.commit()
    assert C.stamps(want) == first                                       # another row: no change
    seen = [first["x"]]
    for change in ("UPDATE ledger SET metadata = '{\"thread_brief\": {\"last_inbound\": \"2026-12-01\"}}' "
                   "WHERE id = 'r1'",                                     # new mail on its thread
                   "UPDATE ledger SET status = 'completed' WHERE id = 'r1'",   # closed
                   "UPDATE case_questions SET answer = 'yes', answered_at = '2026-12-01' WHERE id = 'q1'",
                   "UPDATE projects SET next_actions = 'Book the boat' WHERE id = 'p1'"):
        c.execute(change)
        c.commit()
        now = C.stamps(want)["x"]
        assert now not in seen, change
        seen.append(now)
    c.close()


def test_the_check_reads_only_the_stamps_until_a_row_changes(env, monkeypatch):
    c = _stores(env, monkeypatch)
    things = [C.Thing(key="conv:conv-r1", title="Panel invitation", reply=True, rows=("r1",),
                      unknown=("Whether he joins in April.",))]
    built = []

    def build(**kw):
        built.append(kw["now"])
        return _snap(things, record=kw["record"])
    C.tick("on", now=NOW, build=build)
    store = Store()
    kw = dict(store=store, build=build, contexts=lambda keys: {}, people={})
    assert C.ready(NOW, **kw)["built"] == [1]                             # made: its stamp is not read yet
    C.ready(NOW + 180, **kw)                                              # the first check reads all, keeps the stamp
    reads = len(built)
    assert C.ready(NOW + 360, **kw)["built"] == [] and len(built) == reads    # nothing changed: the stamp alone
    c.execute("UPDATE ledger SET metadata = '{\"thread_brief\": {\"last_inbound\": \"2026-12-01\"}}' "
              "WHERE id = 'r1'")
    c.commit()
    things[0] = dataclasses.replace(things[0], unknown=("Whether he joins in April.", "Who chairs it."))
    assert C.ready(NOW + 540, **kw)["built"] == [1] and len(built) == reads + 1
    c.close()


def test_the_live_snapshot_reads_the_clock_it_is_given(env, tmp_path, monkeypatch):
    """A snapshot taken for another moment (a test's, a replay's) reads
    that moment throughout: the registry's day and clock and the window
    of the showings he left, never the real clock beside them."""
    db = tmp_path / "ledger.db"
    with sqlite3.connect(db) as conn:
        conn.executescript(ledger.SCHEMA)
    monkeypatch.setattr(ledger, "DB_PATH", db)
    seen: dict = {}
    real = ic.live_snap

    def snap(**kw):
        seen["snap"] = real(**kw)
        return seen["snap"]
    monkeypatch.setattr(ic, "live_snap", snap)
    monkeypatch.setattr(C, "_shown_counts", lambda start, end: seen.update(end=end) or {})
    then = NOW - 40 * 86400
    C.live_snap(now=then, record={})
    assert seen["snap"].now == then and seen["snap"].today == datetime.fromtimestamp(then, ZONE).date()
    assert seen["end"].timestamp() == then
