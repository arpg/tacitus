"""The owner's backfill of work cases onto rows, its way back, its check
and dual-write (issue #381, the parts design's steps A3 and A4;
preprocessor/case_tree.py, item_tree.py backfill, unbackfill, verify,
metrics, and the one call in each case write path of cases.py).

Pinned here, on the made-up world of test_parts_no_change.py:
  1. The dry run writes nothing and prints counts and hashed ids only.
  2. The run: a request row becomes its case's item keeping its id,
     thread, events, hold and project link; a case with no request row
     gets an item whose id is the case's (closed for a closed case, with
     its date and no close counted); each part's row goes under its item
     with the case part's id. Each attach is an event with the old and the
     new item. Idempotent; resumable after a failure in one case; the plan
     and the database agree; verify passes; the shared threads stay as
     they are.
  3. The way back puts every row back as it was (every column, the
     metadata as a whole), removes the made items, turns dual-write off,
     and is idempotent.
  4. Dual-write: from the backfill on, a new case, a row taken in, a new
     part, a delivery, a decline and a merge keep the tree in step; the
     case store and roll-up never both close an item; a failure in the
     mirror never fails the case's own write; with the switch off nothing
     is mirrored.
  5. The command line is the owner's, and a run names --cases-only.
"""
from __future__ import annotations

import json
import sqlite3
import sys
from datetime import date
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "tests"))

import case_tree  # noqa: E402
import cases  # noqa: E402
import item_tree  # noqa: E402
import ledger  # noqa: E402
from test_parts_no_change import world  # noqa: E402,F401


def table(c) -> dict:
    c.row_factory = sqlite3.Row
    out = {}
    for r in c.execute("SELECT * FROM ledger ORDER BY id"):
        d = dict(r)
        d["metadata"] = json.loads(d["metadata"] or "{}")
        out[d["id"]] = d
    return out


def ev_count(c) -> int:
    return c.execute("SELECT COUNT(*) FROM ledger_events").fetchone()[0]


def case_ids(c) -> dict:
    """{kind or 'declined' or 'letter': case row} of the world."""
    out = {}
    for r in c.execute("SELECT * FROM cases ORDER BY id"):
        key = "declined" if r["status"] == "declined" else r["kind"]
        out[key] = dict(r)
    return out


# ── 1. the dry run ─────────────────────────────────────────────────────

def test_the_dry_run_writes_nothing_and_names_no_one(world):
    before, n = table(world), ev_count(world)
    got = item_tree.backfill(dry_run=True, conn=world)
    assert table(world) == before and ev_count(world) == n
    assert not case_tree.tree_on(world)
    assert got["ops"] == {"attach": 6, "make": 2, "promote": 2} and got["dry_run"]
    text = json.dumps(got)
    for rid in before:
        assert rid not in text
    assert all(k.startswith("row:#") for ks in got["keys"].values() for k in ks)
    assert got["threads_left"] == 1


# ── 2. the run ─────────────────────────────────────────────────────────

def test_the_run_mirrors_every_case_and_keeps_every_row_it_touches(world):
    before = table(world)
    cs = case_ids(world)
    got = item_tree.backfill(conn=world)
    after = table(world)
    assert not got["problems"] and case_tree.tree_on(world)
    # request rows: the same row, now the item
    for lid, case in (("response-lr1", cs["letter"]), ("task-rv1", cs["review"])):
        a, b = before[lid], after[lid]
        assert b["type"] == ledger.ITEM and b["parent_id"] is None
        assert b["metadata"]["work"] == {"kind": case["kind"], "case_id": case["id"],
                                         "made": "request_row", "type": "task"}
        assert {k: v for k, v in b["metadata"].items() if k != "work"} == a["metadata"]
        assert {k: v for k, v in b.items() if k not in ("type", "metadata")} == \
            {k: v for k, v in a.items() if k not in ("type", "metadata")}
    assert after["task-rv1"]["metadata"]["hold"]["by"] == "owner"
    linked = {r[0] for r in world.execute("SELECT ledger_id FROM project_ledger")}
    assert {"response-lr1", "task-rv1", "deadline-lp1"} <= linked
    # made items: the case's own id
    form, gone = cs["form"], cs["declined"]
    assert after[form["id"]]["type"] == ledger.ITEM and after[form["id"]]["status"] == "open"
    assert after[form["id"]]["metadata"]["work"]["made"] == "case_id"
    assert after[form["id"]]["metadata"]["work_case"]["role"] == "case"
    assert after[gone["id"]]["status"] == "completed" and after[gone["id"]]["closed_at"] == gone["closed_at"]
    assert not world.execute("SELECT 1 FROM ledger_events WHERE entry_id = ? AND kind = 'close'",
                             (gone["id"],)).fetchone()
    assert form["case_ledger_id"] == "" and case_ids(world)["form"]["case_ledger_id"] == ""
    # parts: under their item, with the case part's id
    parts = {r["ledger_id"]: dict(r) for r in world.execute("SELECT * FROM case_parts")}
    for lid, p in parts.items():
        case = next(c for c in cs.values() if c["id"] == p["case_id"])
        item = case["case_ledger_id"] or case["id"]
        assert after[lid]["parent_id"] == item
        assert after[lid]["metadata"]["part"] == {"id": p["id"], "kind": case["kind"], "step": p["state"],
                                                  "method": p["method"]}
        assert after[lid]["updated_at"] == before[lid]["updated_at"]
        (ev,) = [json.loads(e[0]) for e in world.execute(
            "SELECT evidence FROM ledger_events WHERE entry_id = ? AND kind = 'update' ORDER BY seq DESC LIMIT 1",
            (lid,))]
        assert ev["changed"]["parent_id"] == [None, item] and ev["what"] == "attached"
    # the shared thread stays as it is
    assert after["response-s1"] == before["response-s1"] and after["sched-s1"] == before["sched-s1"]
    # the plan, the database and verify agree; a second run does nothing
    census = item_tree.plan(conn=world)
    st = ledger.parts_state(world, count=True)
    assert st["parts"] == census["parts"]["case"] == 6
    assert st["items"] == census["items"]["request_row"] + census["items"]["case_id"] == 4
    assert census["items"]["thread"] == 1 and census["open_rows"] == 11
    v = item_tree.verify(conn=world)
    assert v["ok"], v
    assert item_tree.backfill(conn=world)["ops"] == {}


def test_the_shadow_finds_no_new_difference_after_the_backfill(world):
    import item_context
    import item_registry

    def codes():
        snap = item_context.live_snap(today=date(2026, 11, 20))
        tree = item_tree.derive(snap)
        return sorted((f["code"], f["key"]) for f in item_tree.compare(tree, item_registry.build(snap), snap))
    before = codes()
    assert ("case_no_row", f"case:{case_ids(world)['form']['id']}") in before
    item_tree.backfill(conn=world)
    assert codes() == before


def test_a_failure_in_one_case_leaves_it_whole_and_a_second_run_finishes(world, monkeypatch):
    real = case_tree.apply
    cs = case_ids(world)
    bad = cs["review"]["id"]

    def flaky(conn, w, ops, **kw):
        if w.case_id == bad:
            raise sqlite3.OperationalError("database is locked")
        return real(conn, w, ops, **kw)
    monkeypatch.setattr(case_tree, "apply", flaky)
    got = item_tree.backfill(conn=world)
    assert [p["key"] for p in got["problems"]] == [item_tree.hashed(f"case:{bad}")]
    assert table(world)["task-rv1"]["type"] == "task"
    assert not item_tree.verify(conn=world)["ok"]
    monkeypatch.setattr(case_tree, "apply", real)
    assert item_tree.backfill(conn=world)["ops"] == {"attach": 1, "promote": 1}
    assert item_tree.verify(conn=world)["ok"]


def test_verify_finds_a_part_out_of_its_item(world):
    item_tree.backfill(conn=world)
    ledger.patch("deadline-lp1", meta={"part": ledger.DROP}, parent_id=ledger.DROP, actor="code:test",
                 touch=False, conn=world)
    world.commit()
    v = item_tree.verify(conn=world)
    assert not v["ok"] and v["checks"] == {"census_parts": 1, "part_not_attached": 1, "part_without_item": 1}
    assert "deadline-lp1" not in json.dumps(v)


# ── 3. the way back ────────────────────────────────────────────────────

def test_the_way_back_puts_every_row_back_as_it_was(world):
    before = table(world)
    item_tree.backfill(conn=world)
    got = item_tree.unbackfill(conn=world)
    assert got == {"items": 4, "parts": 6, "demoted": 2, "unmade": 2, "problems": []}
    assert table(world) == before
    assert not case_tree.tree_on(world)
    assert item_tree.unbackfill(conn=world)["items"] == 0
    assert item_tree.backfill(conn=world)["ops"] == {"attach": 6, "make": 2, "promote": 2}


# ── 4. dual-write ──────────────────────────────────────────────────────

def test_dual_write_keeps_the_tree_in_step_with_every_case_write(world):
    item_tree.backfill(conn=world)
    cs = case_ids(world)
    letter, form = cs["letter"]["id"], cs["form"]["id"]
    # a new part on the letter, its delivery, a reminder's own row folded in
    new = cases.add_part(world, letter, "Fourth Academy", "2027-01-05", conversation_id="conv-lp4",
                         actor="intake")
    world.commit()
    lid = world.execute("SELECT ledger_id FROM case_parts WHERE id = ?", (new,)).fetchone()[0]
    assert table(world)[lid]["parent_id"] == "response-lr1"
    cases.record_draft(world, letter, "/letters/pat.pdf", actor="owner")
    world.commit()
    assert table(world)[lid]["metadata"]["part"]["step"] == "drafted"
    assert item_tree.verify(conn=world)["ok"]
    # the form's one part delivered: the case closes, and so does its made item, once
    (fp,) = [r[0] for r in world.execute("SELECT id FROM case_parts WHERE case_id = ?", (form,))]
    out = cases.record_delivered(world, fp, "the signing service's notice", actor="intake")
    world.commit()
    assert out["case_closed"]
    t = table(world)
    assert t[form]["status"] == "completed"
    closes = [(r[0], r[1]) for r in world.execute(
        "SELECT signal, actor FROM ledger_events WHERE entry_id = ? AND kind = 'close'", (form,))]
    assert closes == [("form_done", "code:cases")]
    assert not world.execute("SELECT 1 FROM ledger_events WHERE signal IN (?, ?, ?)",
                             tuple(ledger.ROLLUP_SIGNALS)).fetchone()
    # a new case with its request row, then a decline
    ledger.lodge({"id": "response-nr1", "type": "response_needed", "description": "Letter, please",
                  "conversation_id": "conv-nr1", "from_email": "lee.student@example.edu"},
                 by="detector:test", conn=world, skip=ledger.INTAKE_SKIPS)
    nc = cases.ensure_case(world, "letter", "Lee Student", "lee.student@example.edu", actor="intake")
    cases.link_row(world, "response-nr1", nc, role="case", actor="intake")
    cases.add_part(world, nc, "Example Polytechnic", "2026-12-12", conversation_id="conv-nr2", actor="intake")
    world.commit()
    assert table(world)["response-nr1"]["type"] == ledger.ITEM
    assert item_tree.verify(conn=world)["ok"]
    cases.decline(world, nc, actor="owner", quote="not this year")
    world.commit()
    t = table(world)
    assert t["response-nr1"]["status"] == "completed"
    assert [r[0] for r in world.execute("SELECT signal FROM ledger_events WHERE entry_id = 'response-nr1' "
                                        "AND kind = 'close'")] == ["letter_declined"]
    assert item_tree.verify(conn=world)["ok"]


def test_a_merge_moves_the_parts_and_retires_the_item_that_gave_way(world):
    item_tree.backfill(conn=world)
    a = cases.ensure_case(world, "review", "", "editor2@journal.example.org", title="Manuscript 77",
                          item="MS-77", actor="intake")
    cases.add_part(world, a, "Report", "2026-12-02", conversation_id="conv-m77", actor="intake")
    world.commit()
    assert table(world)[a]["type"] == ledger.ITEM               # made for a case with no request row
    into = case_ids(world)["review"]["id"]
    cases.merge(world, a, into, actor="owner")
    world.commit()
    t = table(world)
    assert a not in t                                        # the made item gave way
    moved = [r for r in t.values() if r.get("parent_id") == "task-rv1"]
    assert len(moved) == 2
    assert item_tree.verify(conn=world)["ok"]


def test_the_mirror_never_fails_the_cases_own_write_and_waits_for_the_switch(world, monkeypatch, capsys):
    cs = case_ids(world)
    n = ev_count(world)
    cases.add_part(world, cs["letter"]["id"], "Quiet College", "", actor="intake")
    world.commit()
    assert not world.execute("SELECT 1 FROM ledger WHERE parent_id IS NOT NULL").fetchone()
    assert ev_count(world) > n
    item_tree.backfill(conn=world)

    def broken(conn, cid):
        raise RuntimeError("no such column")
    monkeypatch.setattr(case_tree, "want", broken)
    pid = cases.add_part(world, cs["letter"]["id"], "Loud College", "", actor="intake")
    world.commit()
    assert world.execute("SELECT 1 FROM case_parts WHERE id = ?", (pid,)).fetchone()
    assert "was not mirrored" in capsys.readouterr().err
    monkeypatch.undo()


def test_roll_up_and_the_case_store_never_both_close_a_case_item(world):
    item_tree.backfill(conn=world)
    rv = case_ids(world)["review"]
    (lid,) = [r[0] for r in world.execute("SELECT ledger_id FROM case_parts WHERE case_id = ?", (rv["id"],))]
    import closure
    closure.settle(world, lid, signal="user_stated", actor="owner", note="sent the report",
                   evidence={"quote": "sent it"})
    world.commit()
    t = table(world)
    assert t[lid]["status"] == "completed" and t["task-rv1"]["status"] == "open"   # as before: the store decides
    assert case_ids(world)["review"]["status"] == "open"
    assert item_tree.verify(conn=world)["ok"]


# ── 5. the command line ────────────────────────────────────────────────

def _cli(monkeypatch, capsys, *argv) -> tuple[int, str, str]:
    rc = item_tree.main(list(argv))
    got = capsys.readouterr()
    return rc, got.out, got.err


def test_the_command_line_is_the_owners_and_a_run_names_cases_only(world, monkeypatch, capsys):
    world.commit()
    monkeypatch.setattr(item_tree._ot, "is_owner_process", lambda: False)
    rc, _out, err = _cli(monkeypatch, capsys, "backfill", "--dry-run")
    assert rc == 2 and "as the owner" in err
    monkeypatch.setattr(item_tree._ot, "is_owner_process", lambda: True)
    rc, out, err = _cli(monkeypatch, capsys, "backfill")
    assert rc == 2 and "--cases-only" in err
    rc, out, _err = _cli(monkeypatch, capsys, "backfill", "--dry-run", "--json")
    assert rc == 0 and json.loads(out[:out.rindex("}") + 1])["ops"]["make"] == 2
    rc, out, _err = _cli(monkeypatch, capsys, "backfill", "--cases-only")
    assert rc == 0 and "dual-write is on" in out and "shared threads left for a later step: 1" in out
    rc, out, _err = _cli(monkeypatch, capsys, "verify")
    assert rc == 0 and "all checks pass" in out
    rc, out, _err = _cli(monkeypatch, capsys, "metrics", "--days", "3650", "--json")
    got = json.loads(out[:out.rindex("}") + 1])
    assert got["attached"] == {"code:backfill": 6} and got["items"] == {"made": 2, "promoted": 2}
    rc, out, _err = _cli(monkeypatch, capsys, "unbackfill")
    assert rc == 0 and "dual-write is off" in out


# ── 6. verify reads what it checks ─────────────────────────────────────

def _stored_cases(c) -> int:
    return c.execute("SELECT COUNT(*) FROM cases").fetchone()[0]


def test_verify_reads_the_cases_on_the_connection_the_command_line_opens(world, monkeypatch, capsys):
    """The command line opens the ledger with plain tuple rows; the stores
    index rows by name, and verify once read no case at all and passed."""
    item_tree.backfill(conn=world)
    world.commit()
    raw = ledger.guarded_connect(ledger.DB_PATH, read_only=True)      # as verify, plan and metrics open it
    try:
        assert raw.row_factory is None
        with pytest.raises(TypeError):
            cases.cases(raw, open_only=False)                        # the read that failed unseen
        import case_surface
        errs: list = []
        got = case_surface.load_cases(raw, open_only=False, errors=errs)
        assert errs == [] and len(got) == _stored_cases(world) and raw.row_factory is None
    finally:
        raw.close()
    capsys.readouterr()
    v = item_tree.verify()
    err = capsys.readouterr().err
    assert v["ok"] and v["unread"] == [], v
    assert v["census"]["cases_read"] == _stored_cases(world) == 4
    assert "could not be read" not in err
    # the census, the dry run and the metrics read the same store the same way
    assert item_tree.plan()["unread"] == [] and item_tree.plan()["cases"] == item_tree.plan(conn=world)["cases"]
    assert item_tree.backfill(dry_run=True)["ops"] == item_tree.backfill(dry_run=True, conn=world)["ops"] == {}
    assert item_tree.metrics(3650)["attached"] == {"code:backfill": 6}
    assert "could not be read" not in capsys.readouterr().err
    monkeypatch.setattr(item_tree._ot, "is_owner_process", lambda: True)
    rc, out, _err = _cli(monkeypatch, capsys, "verify")
    assert rc == 0 and out.startswith("Verify: all checks pass") and "cases_read 4" in out


def test_verify_fails_when_the_cases_cannot_be_read(world, monkeypatch, capsys):
    item_tree.backfill(conn=world)
    world.commit()

    def locked(*a, **k):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(cases, "cases", locked)
    v = item_tree.verify()
    assert not v["ok"] and v["checks"] == {"census_items": 1}     # the census read no case either
    assert "the letter cases could not be read: database is locked" in v["unread"]
    assert "the work cases could not be read: database is locked" in v["unread"]
    assert item_tree.plan()["unread"]
    monkeypatch.setattr(item_tree._ot, "is_owner_process", lambda: True)
    rc, out, _err = _cli(monkeypatch, capsys, "verify")
    assert rc == 1
    assert out.splitlines()[:2] == ["Verify: failed, it could not read everything it checks",
                                    "  the letter cases could not be read: database is locked"]
    rc, out, _err = _cli(monkeypatch, capsys, "plan")
    assert rc == 1 and "Not counted: the work cases could not be read" in out


def test_verify_fails_when_a_step_cannot_read_its_table(world, monkeypatch):
    item_tree.backfill(conn=world)
    world.commit()

    def gone(*a, **k):
        raise sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(item_tree._led, "get_recently_closed", gone)
    v = item_tree.verify(conn=world)
    assert not v["ok"] and v["unread"] == ["the closed rows could not be read: disk I/O error"]
    monkeypatch.undo()
    real = item_tree._case_ids
    monkeypatch.setattr(item_tree, "_case_ids", lambda c: gone() if c is world else real(c))
    v = item_tree.verify(conn=world)
    assert not v["ok"] and "the work cases' rows could not be read: disk I/O error" in v["unread"]


def _unguarded(c) -> None:
    """The shape's guards dropped, as on a store written before them or by
    hand, so a fault can be planted."""
    for name in ledger.PART_TRIGGERS:
        c.execute(f"DROP TRIGGER IF EXISTS {name}")


def _plant(c, sql: str, *args) -> dict:
    item_tree.backfill(conn=c)
    c.commit()
    assert item_tree.verify(conn=c)["ok"]
    _unguarded(c)
    c.execute(sql, args)
    c.commit()
    return item_tree.structure(c)


def test_the_shape_finds_a_part_under_no_item(world):
    bad = _plant(world, "UPDATE ledger SET parent_id = NULL WHERE id = 'deadline-lp1'")
    assert dict(bad) == {"part_without_item": {"deadline-lp1"}}


def test_the_shape_finds_a_cases_parts_under_two_items(world):
    letter = case_ids(world)["letter"]["id"]
    bad = _plant(world, "UPDATE ledger SET parent_id = 'task-rv1' WHERE id = 'deadline-lp1'")
    assert dict(bad) == {"parts_under_two_items": {letter}}
    assert "parts_under_two_items" in item_tree.verify(conn=world)["checks"]


def test_the_shape_finds_a_parts_item_that_is_no_item(world):
    bad = _plant(world, "UPDATE ledger SET type = 'task' WHERE id = 'response-lr1'")
    under = {r[0] for r in world.execute("SELECT id FROM ledger WHERE parent_id = 'response-lr1'")}
    assert len(under) == 3
    assert dict(bad) == {"part_item_not_an_item": under, "parent_not_item": under}


def test_the_shape_finds_an_item_under_an_item(world):
    bad = _plant(world, "UPDATE ledger SET parent_id = 'task-rv1' WHERE id = 'response-lr1'")
    under = {r[0] for r in world.execute("SELECT id FROM ledger WHERE parent_id = 'response-lr1'")}
    assert dict(bad) == {"part_item_under_an_item": under}


def test_the_shape_finds_a_row_under_a_missing_or_plain_row(world):
    bad = _plant(world, "UPDATE ledger SET parent_id = 'response-gone' WHERE id = 'response-s1'")
    assert dict(bad) == {"parent_not_item": {"response-s1"}}
    world.execute("UPDATE ledger SET parent_id = 'sched-s1' WHERE id = 'response-s1'")
    world.commit()
    assert dict(item_tree.structure(world)) == {"parent_not_item": {"response-s1"}}
    assert item_tree.verify(conn=world)["checks"]["parent_not_item"] == 1


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
