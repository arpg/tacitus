"""A later request on a work case never takes over the case's own row
(preprocessor/cases.py, second_request, taken_over, repair-request-rows;
item_tree.py verify).

Before, a second request mail from the person a case is for was linked as
the case's row and closed at once as a repeat of the first: the case's row
became the closed one, and the first request row stayed open, its case's
in name only. Pinned here, with made-up people and places:
  1. That sequence now ends with the first request row open and still the
     case's row; the second folds into it (a repeat), on its thread or on
     another with the same subject.
  2. A request that names a place the case lacks is a new ask: the place
     is a new part, the second row folds into the case's row, and a case
     row that had closed opens again (a renewal).
  3. Where code cannot tell (another subject on another thread, a place it
     has with another date), the case's row stays, and the second row
     stays open with a proposal to put the two together; the owner's
     confirm folds it.
  4. verify finds a case already taken over; the owner's repair (dry run
     first) gives the case its first open request row back, and the
     backfilled rows follow.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "tests"))

import cases  # noqa: E402
import closure  # noqa: E402
import ledger  # noqa: E402
from test_letters import NOW, _add, conn  # noqa: E402,F401
from test_parts_no_change import world  # noqa: E402,F401

PERSON = "riley.chen@uni.example"


def rec(mid: str, conv: str, subject: str = "Recommendation letter request") -> dict:
    return {"id": mid, "conversation_id": conv, "received": NOW, "subject": subject, "from": PERSON,
            "from_name": "Riley Chen", "result": {}}


def found(*places) -> dict:
    return {"role": "request", "case_kind": "letter", "kind": "recommendation", "counterpart": "Riley Chen",
            "person_is_sender": True, "parts": [{"name": n, "due": d} for n, d in places]}


def ask(c, rid: str, conv: str, subject: str = "Recommendation letter request", places=()) -> dict:
    _add(c, rid, conv=conv, sender=PERSON, desc=f"Needs response: {subject}")
    return cases.ingest_record(c, rec(f"m-{rid}", conv, subject), ledger_id=rid, found=found(*places))


def case_of(c) -> dict:
    return dict(c.execute("SELECT * FROM cases").fetchone())


def status(c, rid: str) -> str:
    return c.execute("SELECT status FROM ledger WHERE id = ?", (rid,)).fetchone()[0]


def request_events(c) -> list[dict]:
    return [json.loads(r[0]) for r in c.execute("SELECT evidence FROM case_events WHERE kind = 'request' "
                                                "ORDER BY seq")]


# ── 1. a repeat ────────────────────────────────────────────────────────

@pytest.mark.parametrize("conv,subject", [("conv-r2", "Recommendation letter request"),
                                          ("conv-r1", "Following up")])
def test_a_second_request_keeps_the_first_as_the_cases_open_row(conn, conv, subject):
    ask(conn, "task-r1", "conv-r1")
    out = ask(conn, "task-r2", conv, subject)
    c = case_of(conn)
    assert c["case_ledger_id"] == "task-r1" and status(conn, "task-r1") == "open"
    assert out["request"] == "repeat" and status(conn, "task-r2") == "completed"
    (sig,) = [r[0] for r in conn.execute("SELECT signal FROM ledger_events WHERE entry_id = 'task-r2' "
                                         "AND kind = 'close'")]
    assert sig == "duplicate_of"
    assert request_events(conn) == [{"ledger_id": "task-r2", "as": "repeat", "case_row": "task-r1"}]
    assert cases.taken_over(conn) == []


# ── 2. a new ask ───────────────────────────────────────────────────────

def test_a_request_that_names_a_new_place_adds_the_part_and_renews_a_closed_case_row(conn):
    ask(conn, "task-r1", "conv-r1", places=[("Example University", "2026-12-01")])
    c = case_of(conn)
    closure.settle(conn, "task-r1", signal="user_stated", actor="owner", note="answered her",
                   evidence={"quote": "told her yes"})
    assert status(conn, "task-r1") == "completed"
    out = ask(conn, "task-r2", "conv-r2", "One more place", places=[("Sample Institute", "2026-12-15")])
    assert out["request"] == "new"
    assert case_of(conn)["case_ledger_id"] == "task-r1" and status(conn, "task-r1") == "open"
    assert [r[0] for r in conn.execute("SELECT kind FROM ledger_events WHERE entry_id = 'task-r1' "
                                       "AND kind = 'renew'")] == ["renew"]
    names = sorted(r[0] for r in conn.execute("SELECT name FROM case_parts WHERE case_id = ?", (c["id"],)))
    assert names == ["Example University", "Sample Institute"]
    assert status(conn, "task-r2") == "completed"
    assert request_events(conn)[-1]["as"] == "new"


# ── 3. code cannot tell ────────────────────────────────────────────────

@pytest.mark.parametrize("subject,places", [("Coffee next week?", ()),
                                            ("Recommendation letter request",
                                             [("Example University", "2026-12-20")])])
def test_an_unclear_request_stays_open_with_a_proposal_the_owners_confirm_folds(conn, subject, places):
    ask(conn, "task-r1", "conv-r1", places=[("Example University", "2026-12-01")])
    out = ask(conn, "task-r2", "conv-r2", subject, places=places)
    assert out["request"] == "unsure"
    assert case_of(conn)["case_ledger_id"] == "task-r1" and status(conn, "task-r1") == "open"
    row = ledger._row_to_dict(conn.execute("SELECT * FROM ledger WHERE id = 'task-r2'").fetchone())
    assert row["status"] == "open" and not cases.is_case_row(row)
    prop = row["close_proposal"]
    assert prop["signal"] == cases.REPEAT_SIGNAL and prop["evidence"]["of"] == "task-r1"
    assert "row" not in prop["why"] and "task-r1" not in prop["why"]
    res = closure.confirm(conn, "task-r2", actor="user")
    assert res["action"] == "closed" and "folded" in res
    assert status(conn, "task-r1") == "open" and case_of(conn)["case_ledger_id"] == "task-r1"


# ── 4. the damage already done: verify and the repair ─────────────────

def _plant(c) -> str:
    """The old takeover, as it was written: a second request linked as the
    case's row and closed as a repeat of the first."""
    lc = c.execute("SELECT id FROM cases WHERE kind = 'letter'").fetchone()[0]
    ledger.lodge({"id": "response-lr2", "type": "task", "description": "Needs response: Letter, again",
                  "conversation_id": "conv-lr2", "from_email": "pat.student@example.edu",
                  "metadata": {"letter": {"case": lc, "destination": "", "role": "case"}, "closes_on": "manual"}},
                 by="detector:test", conn=c, skip=ledger.INTAKE_SKIPS)
    closure.settle(c, "response-lr2", signal="duplicate_of", actor="intake", note="the same letter case",
                   evidence={"duplicate_of": "response-lr1"})
    c.execute("UPDATE cases SET case_ledger_id = 'response-lr2' WHERE id = ?", (lc,))
    c.commit()
    return lc


def test_verify_finds_a_taken_over_case_and_the_repair_gives_it_back(world):
    import item_tree
    lc = _plant(world)
    assert cases.taken_over(world) == [{"case": lc, "row": "response-lr2", "open": ["response-lr1"]}]
    item_tree.backfill(conn=world)
    v = item_tree.verify(conn=world)
    assert not v["ok"] and v["checks"].get("request_row_taken_over") == 1
    assert lc not in json.dumps(v)
    before = [tuple(r) for r in world.execute("SELECT * FROM cases ORDER BY id")]
    dry = cases.repair_request_rows(world, dry_run=True)
    assert dry["cases"] == 1 and [tuple(r) for r in world.execute("SELECT * FROM cases ORDER BY id")] == before
    got = cases.repair_request_rows(world, actor="owner")
    world.commit()
    assert got["cases"] == 1
    assert world.execute("SELECT case_ledger_id FROM cases WHERE id = ?", (lc,)).fetchone()[0] == "response-lr1"
    (ev,) = [json.loads(r[0]) for r in world.execute(
        "SELECT evidence FROM case_events WHERE case_id = ? AND kind = 'repair'", (lc,))]
    assert ev["case_row"] == ["response-lr2", "response-lr1"]
    types = dict(world.execute("SELECT id, type FROM ledger WHERE id IN ('response-lr1', 'response-lr2')"))
    assert types == {"response-lr1": "item", "response-lr2": "task"}      # the item followed
    assert item_tree.verify(conn=world)["ok"]
    assert cases.taken_over(world) == []


def test_the_repair_is_the_owners_and_its_dry_run_reads_only(world, monkeypatch, capsys):
    _plant(world)
    monkeypatch.setattr(ledger, "_is_owner", lambda: False)
    assert cases.main(["repair-request-rows", "--dry-run"]) != 0
    monkeypatch.setattr(ledger, "_is_owner", lambda: True)
    capsys.readouterr()
    assert cases.main(["repair-request-rows", "--dry-run"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["dry_run"] and out["cases"] == 1
    assert len(cases.taken_over(world)) == 1
    assert cases.main(["repair-request-rows"]) == 0
    assert cases.taken_over(world) == []


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
