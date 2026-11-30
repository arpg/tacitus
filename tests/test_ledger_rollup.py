"""An item follows its parts (issue #381, the parts design's section 1;
preprocessor/ledger.py, "Roll-up", and closure.settle's item branch).

Pinned here, on scratch ledgers with a pinned clock and made-up rows, for
an item that is no work case's:
  1. The last open part closing closes the item (parts_done, or
     parts_declined when every part was declined), once, after the
     part's own close, by code; a close another process made first is
     not made again.
  2. The owner's word on the whole item closes every open part first
     (each naming the item), then the item on his word; a confirm does
     the same.
  3. The item takes no evidence: a reply, an archive, a calendar match, a
     date passing or a model's reading is refused on it, as a close and
     as a proposal.
  4. A part reopened reopens its item (part_reopened), a part renewed or
     added open renews it, a part taken out leaving none closes it
     (item_emptied); a move rolls up both items.
  5. A work case's item is left to its case: roll-up never writes it.
  6. The roll-up signals are structural: never the owner's word (the
     close labels, the owner's-word reader, the work record), never a
     signal the hill climb moves, never a false close in the report.
  7. The command line: a model lane's close of an item with two or more
     open parts is refused, with the parts' titles, unless it names
     --all-parts, and each refusal is an event; Not done on an item its
     own close ended reopens those parts with it, and on an item whose
     parts closed one by one asks which part.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from datetime import date
from pathlib import Path

import pytest

os.environ["EA_DIR"] = tempfile.mkdtemp(prefix="ea-test-rollup-")   # never the live tree

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))

import cases  # noqa: E402
import closure  # noqa: E402
import ledger  # noqa: E402

NOW = "2026-11-20T17:00:00Z"
ITEM = "item-0000conv-a"
PARTS = ("reply-a1", "meet-a1")   # not detector rows: no sibling sweep between them


@pytest.fixture
def led(tmp_path, monkeypatch):
    import closure_policy
    import resident_io as rio
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setattr(ledger, "DB_PATH", state / "obligations-ledger.db")
    monkeypatch.setattr(ledger, "_install_tree", lambda: tmp_path / "no-tree")
    monkeypatch.setattr(rio, "_owner_check", lambda: False)
    monkeypatch.setattr(ledger, "_is_owner", lambda: True)
    monkeypatch.setattr(ledger, "_row_written", lambda rid, created: None)
    for mod in (ledger, closure, cases):
        monkeypatch.setattr(mod, "_now", lambda: NOW)
    monkeypatch.setattr(ledger, "local_today", lambda: date(2026, 11, 20))
    monkeypatch.setattr(ledger, "_graph_cli", lambda *a: pytest.fail(f"a mail read: {a}"))
    monkeypatch.setattr(ledger, "_archive_email", lambda mid: {"archived": True})
    monkeypatch.setattr(ledger, "_archive_conversation", lambda conv: {"archived": True})
    monkeypatch.setattr(closure_policy, "state", lambda signal: "")
    demoted: list = []
    monkeypatch.setattr(closure_policy, "demote_now", lambda *a, **k: demoted.append(a))
    for var in ("EA_RUN_ID", "EA_PLUGIN_NAME", "EA_ROOM_PROJECT"):
        monkeypatch.delenv(var, raising=False)
    c = ledger._get_db()
    closure.ensure_schema(c)
    c.commit()
    yield {"conn": c, "demoted": demoted}
    c.close()


SKIP = {"end_on_add": "a test row", "placement": "a test row", "row_written": "a test row"}


def make(c, item: str = ITEM, parts=PARTS, *, case: bool = False) -> None:
    meta = {"closes_on": "manual"}
    if case:
        meta["work_case"] = {"kind": "review", "case": "case-review-0001", "part": "", "role": "case"}
    ledger.lodge({"id": item, "type": "item", "description": "Sam Example: seminar", "conversation_id": "conv-a",
                  "metadata": meta}, by="code:test", item_type=True, conn=c, skip=SKIP)
    for pid in parts:
        t = "scheduling" if pid.startswith("meet") else "response_needed"
        ledger.lodge({"id": pid, "type": t, "description": f"Seminar {pid}", "conversation_id": "conv-a",
                      "source_message_id": f"m-{pid}", "date_identified": "2026-11-18T09:00:00Z"},
                     by="detector:test", conn=c, skip=SKIP, parent_id=item)
    c.commit()


def status(c, rid: str) -> str:
    return c.execute("SELECT status FROM ledger WHERE id = ?", (rid,)).fetchone()[0]


def events(c, rid: str = "", kind: str = "") -> list[dict]:
    sql, args = "SELECT seq, entry_id, kind, tier, signal, actor, evidence FROM ledger_events WHERE 1 = 1", []
    if rid:
        sql, args = sql + " AND entry_id = ?", args + [rid]
    if kind:
        sql, args = sql + " AND kind = ?", args + [kind]
    out = []
    for r in c.execute(sql + " ORDER BY seq", args):
        d = dict(zip(("seq", "entry_id", "kind", "tier", "signal", "actor", "evidence"), r))
        d["evidence"] = json.loads(d["evidence"] or "{}")
        out.append(d)
    return out


def close(c, rid: str, signal: str = "user_stated", **kw) -> dict:
    res = closure.settle(c, rid, signal=signal, actor=kw.pop("actor", "owner"), note="done",
                         evidence=kw.pop("evidence", {"quote": "done"}), **kw)
    c.commit()
    return res


# ── 1. the last part closes the item ──────────────────────────────────

def test_the_last_open_part_closing_closes_the_item_once_after_its_own_close(led):
    c = led["conn"]
    make(c)
    close(c, "reply-a1")
    assert status(c, ITEM) == "open"
    close(c, "meet-a1")
    assert status(c, ITEM) == "completed"
    shut = events(c, ITEM, "close")
    assert [(e["signal"], e["tier"], e["actor"]) for e in shut] == [
        (ledger.PARTS_DONE, closure.DECISIVE, ledger.ROLLUP_ACTOR)]
    part_close = events(c, "meet-a1", "close")[0]
    assert part_close["seq"] < shut[0]["seq"]
    meta = json.loads(c.execute("SELECT metadata FROM ledger WHERE id = ?", (ITEM,)).fetchone()[0])
    assert meta["closed_by"]["signal"] == ledger.PARTS_DONE


def test_every_part_declined_closes_the_item_as_declined(led):
    c = led["conn"]
    make(c)
    for pid in PARTS:
        close(c, pid, "user_declined")
    assert [e["signal"] for e in events(c, ITEM, "close")] == [ledger.PARTS_DECLINED]


def test_a_close_another_process_made_first_is_not_made_again(led):
    c = led["conn"]
    make(c)
    close(c, "reply-a1")
    other = ledger._get_db()
    try:
        close(other, ITEM)                    # the owner's word on the whole, elsewhere
    finally:
        other.close()
    before = len(events(c, ITEM, "close"))
    res = close(c, "meet-a1")               # the part was closed by that cascade
    assert res["action"] == "skipped"
    assert len(events(c, ITEM, "close")) == before == 1


def test_roll_up_skips_when_the_item_closed_meanwhile(led):
    c = led["conn"]
    make(c)
    close(c, "reply-a1")
    c.execute("BEGIN IMMEDIATE")
    ledger.write_close(c, ITEM, meta=lambda m: m, note="x", at=NOW, signal="user_stated",
                       tier="decisive", actor="owner")
    got = ledger.roll_up(c, ITEM, cause={"kind": "close", "part": "meet-a1"})
    c.commit()
    assert got["action"] == "none"
    assert len(events(c, ITEM, "close")) == 1


# ── 2. the owner's word on the whole ───────────────────────────────────

def test_his_word_on_the_whole_item_closes_every_open_part_first(led):
    c = led["conn"]
    make(c)
    res = close(c, ITEM, evidence={"quote": "all of it is done"})
    assert res["action"] == "closed" and res["ids"][0] == ITEM
    assert sorted(res["parts"]) == sorted(PARTS)
    assert all(status(c, r) == "completed" for r in (ITEM, *PARTS))
    for pid in PARTS:
        (e,) = events(c, pid, "close")
        assert e["signal"] == "user_stated" and e["evidence"]["with_item"] == ITEM
        assert e["evidence"]["quote"] == "all of it is done"
    (e,) = events(c, ITEM, "close")
    assert e["signal"] == "user_stated"
    assert max(x["seq"] for p in PARTS for x in events(c, p, "close")) < e["seq"]
    assert not [x for x in events(c, kind="close") if x["signal"] in ledger.ROLLUP_SIGNALS]


def test_a_confirmed_claim_on_the_item_closes_its_parts_too(led):
    c = led["conn"]
    make(c)
    got = closure.claim(c, ITEM, quote="that is all done", run="", lane="cron", actor="cli:cron",
                        note="done")
    c.commit()
    assert got["action"] == "proposed"
    res = closure.confirm(c, ITEM, actor="user")
    c.commit()
    assert res["action"] == "closed"
    assert all(status(c, r) == "completed" for r in (ITEM, *PARTS))
    assert [e["signal"] for e in events(c, ITEM, "close")] == ["user_confirmed"]


# ── 3. no evidence on an item ──────────────────────────────────────────

@pytest.mark.parametrize("signal", ["user_replied_outlook", "user_archived", "calendar_match", "lapsed",
                                    "llm:reconcile", "linked_send", "inbound_ack:submission-ack"])
def test_an_item_takes_no_evidence(led, signal):
    c = led["conn"]
    make(c)
    res = close(c, ITEM, signal, evidence={"evidence": "x"}, actor="code:test")
    assert res == {"action": "skipped", "why": ledger.ITEM_REFUSAL}
    assert closure.propose(c, ITEM, signal=signal, actor="code:test", note="x")["action"] == "skipped"
    assert closure.propose_or_promote(c, ITEM, signal=signal, actor="code:test", note="x")["action"] == \
        "skipped"
    c.commit()
    assert status(c, ITEM) == "open"
    meta = json.loads(c.execute("SELECT metadata FROM ledger WHERE id = ?", (ITEM,)).fetchone()[0])
    assert "close_proposal" not in meta
    assert closure.tier(signal, ledger._row_to_dict(ledger._sql_row(c, ITEM))) == closure.PROPOSAL


def test_a_roll_up_signal_closes_no_plain_row(led):
    c = led["conn"]
    make(c)
    assert close(c, "reply-a1", ledger.PARTS_DONE, actor="code:test")["action"] == "skipped"
    assert close(c, ITEM, ledger.PARTS_DONE, actor="code:test")["why"] == "a part is still open"


# ── 4. reopen, renew, add, move ────────────────────────────────────────

def test_a_reopened_part_reopens_its_item_without_a_verdict_on_the_signal(led):
    c = led["conn"]
    make(c)
    for pid in PARTS:
        close(c, pid)
    ledger.patch("meet-a1", {"status": "open"}, actor="owner", conn=c)
    c.commit()
    assert status(c, ITEM) == "open"
    (e,) = events(c, ITEM, "reopen")
    assert (e["signal"], e["actor"]) == (ledger.PART_REOPENED, ledger.ROLLUP_ACTOR)
    assert not [d for d in led["demoted"] if d and d[0] == ledger.PARTS_DONE]
    rep = closure.report(c)
    assert rep["signals"][ledger.PARTS_DONE] == {**rep["signals"][ledger.PARTS_DONE], "reopened": 0,
                                                  "renewed": 1}


def test_a_renewed_part_or_a_new_open_part_renews_a_closed_item(led):
    c = led["conn"]
    make(c)
    for pid in PARTS:
        close(c, pid)
    ledger.patch("reply-a1", {"status": "open"}, actor="intake", renew="2026-11-20T16:00:00Z", conn=c)
    c.commit()
    assert status(c, ITEM) == "open"
    assert [e["actor"] for e in events(c, ITEM, "renew")] == [ledger.ROLLUP_ACTOR]
    close(c, "reply-a1")
    assert status(c, ITEM) == "completed"
    ledger.lodge({"id": "task-a3", "type": "task", "description": "Send the slides", "conversation_id": "conv-a"},
                 by="code:test", conn=c, skip=SKIP, parent_id=ITEM)
    c.commit()
    assert status(c, ITEM) == "open"
    assert len(events(c, ITEM, "renew")) == 2


def test_a_part_taken_out_or_moved_rolls_up_both_items(led):
    c = led["conn"]
    make(c)
    make(c, "item-0000conv-b", ("task-b1",))
    close(c, "reply-a1")
    ledger.patch("meet-a1", parent_id="item-0000conv-b", actor="code:test", conn=c)
    c.commit()
    assert status(c, ITEM) == "completed"          # its one part left is done
    assert [e["signal"] for e in events(c, ITEM, "close")] == [ledger.PARTS_DONE]
    ledger.patch("task-b1", parent_id=ledger.DROP, actor="code:test", conn=c)
    ledger.patch("meet-a1", parent_id=ledger.DROP, actor="code:test", conn=c)
    c.commit()
    assert [e["signal"] for e in events(c, "item-0000conv-b", "close")] == [ledger.ITEM_EMPTIED]


# ── 5. a work case's item follows its case ─────────────────────────────

def test_roll_up_leaves_a_work_cases_item_to_its_case(led):
    c = led["conn"]
    make(c, case=True)
    for pid in PARTS:
        close(c, pid)
    assert status(c, ITEM) == "open"
    assert not events(c, ITEM, "close")
    res = close(c, ITEM)                       # the owner's word: today's close, no cascade
    assert res["ids"] == [ITEM]


# ── 6. structural, never his word ──────────────────────────────────────

def test_the_roll_up_signals_are_structural_and_never_his_word(led):
    import closure_labels
    import closure_policy
    import item_context
    import item_work
    for sig in ledger.ROLLUP_SIGNALS:
        assert sig in closure.STRUCTURAL_SIGNALS and sig not in closure.USER_SIGNALS
        assert not closure_policy.in_loop(sig)
        assert sig not in item_context.WORD_SIGNALS and sig not in ledger.OWNER_SIGNALS
        assert closure_labels.closed_how(sig) != "owner"
        assert item_work.act_of({"kind": "close", "signal": sig, "actor": ledger.ROLLUP_ACTOR}) == ""
    assert item_work.act_of({"kind": "reopen", "signal": ledger.PART_REOPENED,
                             "actor": ledger.ROLLUP_ACTOR}) == ""
    assert item_work.act_of({"kind": "reopen", "signal": "user_stated", "actor": "owner"}) == "not_done"
    c = led["conn"]
    make(c)
    for pid in PARTS:
        close(c, pid)
    ledger.patch("meet-a1", {"status": "open"}, actor="owner", conn=c)
    c.commit()
    labels = closure_labels.ledger_records(ledger.DB_PATH, None, ledger.DB_PATH.parent)
    done = [r for r in labels if r.get("kind") == "completed"]
    assert len(done) == 1                       # the part still closed; not the item
    # the part the owner reopened is one; the item its part reopened is none
    assert len([r for r in labels if r.get("kind") == "reopened"]) == 1
    word = item_context.owner_word([f"row:{ITEM}"], conn=c)
    assert all(d.signal not in ledger.ROLLUP_SIGNALS for ds in word.values() for d in ds)


# ── 7. the command line ────────────────────────────────────────────────

def _cli(monkeypatch, capsys, *argv) -> tuple[int, dict]:
    monkeypatch.setattr(sys, "argv", ["ledger.py", *argv])
    rc = ledger.main()
    out = capsys.readouterr().out.strip().splitlines()
    return rc, json.loads(out[-1]) if out else {}


def test_a_model_lane_closes_a_whole_item_only_with_all_parts(led, monkeypatch, capsys):
    c = led["conn"]
    make(c)
    monkeypatch.setattr(ledger, "_is_owner", lambda: False)
    monkeypatch.setenv("EA_RUN_ID", "chat-0001")
    rc, out = _cli(monkeypatch, capsys, "close", "--id", ITEM, "--user-said", "done")
    assert rc == 1 and out["action"] == "refused"
    assert [p["title"] for p in out["open_parts"]] == ["Seminar meet-a1", "Seminar reply-a1"]
    assert "Seminar meet-a1; Seminar reply-a1" in out["error"] and "--all-parts" in out["error"]
    (e,) = events(c, ITEM, "refuse")
    assert (e["signal"], e["actor"], e["evidence"]["open_parts"]) == ("all_parts", "cli:chat", 2)
    assert status(c, ITEM) == "open"
    rc, out = _cli(monkeypatch, capsys, "close", "--id", ITEM, "--user-said", "done", "--all-parts")
    assert rc == 0 and out["action"] == "claimed"
    close(c, "meet-a1")
    rc, out = _cli(monkeypatch, capsys, "close", "--id", ITEM, "--user-said", "done")
    assert out["action"] == "claimed"            # one open part: no flag needed
    monkeypatch.setattr(ledger, "_is_owner", lambda: True)
    rc, out = _cli(monkeypatch, capsys, "close", "--id", ITEM, "--user-said", "all done")
    assert rc == 0 and out["action"] == "closed"
    assert status(c, "reply-a1") == "completed"


def test_not_done_on_an_item_reopens_its_own_cascade_or_asks_which_part(led, monkeypatch, capsys):
    c = led["conn"]
    make(c)
    close(c, ITEM, evidence={"quote": "all done"})
    rc, out = _cli(monkeypatch, capsys, "update", "--id", ITEM, "--status", "open")
    assert rc == 0 and sorted(out["reopened_parts"]) == sorted(PARTS)
    assert all(status(c, r) == "open" for r in (ITEM, *PARTS))
    assert not events(c, ITEM, "renew")
    for pid in PARTS:
        close(c, pid)
    assert status(c, ITEM) == "completed"
    rc, out = _cli(monkeypatch, capsys, "update", "--id", ITEM, "--status", "open")
    assert rc == 1 and out["action"] == "which_part"
    assert {p["id"] for p in out["parts"]} == set(PARTS)
    assert all(status(c, r) == "completed" for r in (ITEM, *PARTS))


def test_the_metrics_count_roll_up_closes_and_refusals_by_lane(led, monkeypatch, capsys):
    import item_tree
    c = led["conn"]
    make(c)
    monkeypatch.setattr(ledger, "_is_owner", lambda: False)
    monkeypatch.setenv("EA_RUN_ID", "cron-morning-briefing-1")
    _cli(monkeypatch, capsys, "close", "--id", ITEM, "--user-said", "done")
    for pid in PARTS:
        close(c, pid)
    ledger.patch("meet-a1", {"status": "open"}, actor="owner", conn=c)
    c.commit()
    got = item_tree.metrics(30, conn=c, today=date(2026, 11, 20))
    assert got["rollup_closes"] == {ledger.PARTS_DONE: 1}
    assert got["rollup_reopens"] == {"reopen": 1}
    assert got["all_parts_refused"] == {"morning-briefing": 1}
    assert got["attached"] == {"detector:test": 2}
    assert "moved" not in got and "taken_out" not in got


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
