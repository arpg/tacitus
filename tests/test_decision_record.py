"""The owner's own record of decisions (preprocessor/decision_record.py).

The ledger is a database the assistant account can write: a row's
`closed_by`, its `close_vetoes` and the events beside it are fields that
account could write itself. A decision that is the owner's is also written
to `<private_dir>/owner-decisions.jsonl`, which only his processes write,
and the code that honours such a decision asks that record. Pinned here:

  1. Each surface's decision writes its line: a close on his words (a
     lane's claim the check found), a confirm, a reject, Not done on a
     close (a reopen), a new message on a closed row, the Same matter tap.
  2. A forged row field or event does not count in an owner process: a
     close marked as his with no line is not his (Home says so and lists
     it with Not done; Closed without asking lists it; the hill climb
     credits nothing; it is no word of his on the thread); a refusal taken
     off the row still stands; a merge of a pair he kept apart is undone.
  3. Migration: what was closed or kept open before the record began reads
     from the row, and the hill climb's credit from before it is
     capped at what stood then.
  4. Any process that is not the owner's writes nothing and reads the rows
     alone.
  5. The file: owner-only, appended, ids and signal names only.

Made-up rows, a scratch ledger, a pinned clock.
"""
from __future__ import annotations

import json
import os
import sqlite3
import stat
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

# preprocess.py makes its state dir at import: a sandbox first.
os.environ["EA_DIR"] = tempfile.mkdtemp(prefix="ea-test-decision-record-")

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))

import cases  # noqa: E402
import closure  # noqa: E402
import closure_policy as cp  # noqa: E402
import decision_record as dr  # noqa: E402
import home_screen as H  # noqa: E402
import item_context  # noqa: E402
import ledger  # noqa: E402
import project_store  # noqa: E402
import same_matter as sm  # noqa: E402

BEGAN = "2026-11-19T00:00:00Z"      # the record began, and decides from here
BEFORE = "2026-11-18T15:00:00Z"
SINCE = "2026-11-17T09:00:00Z"
NOW = "2026-11-20T17:00:00Z"
LATER = "2026-11-20T18:00:00Z"


def _schema(path) -> None:
    conn = sqlite3.connect(str(path))
    conn.executescript(ledger.SCHEMA)
    for m in ledger.MIGRATIONS:
        try:
            conn.execute(m)
        except sqlite3.OperationalError:
            pass
    closure.ensure_schema(conn)
    conn.commit()
    conn.close()


@pytest.fixture
def led(tmp_path, monkeypatch):
    """A scratch ledger and a private dir; this process is the owner's
    (`as_resident` turns that off); the record began at BEGAN."""
    import resident_io as rio
    state = tmp_path / "state"
    state.mkdir()
    path = state / "obligations-ledger.db"
    _schema(path)
    priv = tmp_path / "priv"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setattr(ledger, "DB_PATH", path)
    monkeypatch.setattr(project_store, "DB_PATH", path)
    monkeypatch.setattr(ledger, "_install_tree", lambda: tmp_path / "no-tree")
    monkeypatch.setattr(rio, "_owner_check", lambda: False)
    monkeypatch.setattr(ledger, "_is_owner", lambda: True)
    monkeypatch.setattr(ledger, "_row_written", lambda rid, created: None)
    clock = {"now": NOW}
    for mod in (ledger, closure, cases):
        monkeypatch.setattr(mod, "_now", lambda: clock["now"])
    monkeypatch.setattr(dr, "_now", lambda: clock["now"])
    monkeypatch.setattr(ledger, "local_today", lambda: date(2026, 11, 20))
    monkeypatch.setattr(ledger, "_archive_email", lambda mid: {"archived": True, "new_id": mid})
    monkeypatch.setattr(ledger, "_archive_conversation", lambda conv: {"archived": True})
    monkeypatch.setattr(cp, "demote_now", lambda signal, how, entry_id="": None)
    monkeypatch.setattr(cp, "state", lambda signal: "")
    for var in ("EA_RUN_ID", "EA_PLUGIN_NAME", "EA_ROOM_PROJECT"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(dr, "_is_owner", lambda: True)
    monkeypatch.setattr(dr, "_WARNED", set())
    dr.reset_cache()
    record = priv / dr.FILE
    record.write_text(json.dumps({"k": "start", "v": 1, "at": BEGAN, "from": BEGAN}) + "\n")
    record.chmod(0o600)
    yield {"path": path, "priv": priv, "record": record, "clock": clock, "mp": monkeypatch}
    dr.reset_cache()


def as_resident(led) -> None:
    led["mp"].setattr(dr, "_is_owner", lambda: False)
    dr.reset_cache()


def as_owner(led) -> None:
    led["mp"].setattr(dr, "_is_owner", lambda: True)
    dr.reset_cache()


def put(rid: str, **cols) -> None:
    row = {"type": "task", "status": "open", "description": f"desc {rid}", "date_identified": SINCE,
           "last_action": "first seen", "notes": "", "metadata": {}, "created_at": SINCE,
           "updated_at": SINCE, **cols}
    row["metadata"] = json.dumps(row["metadata"])
    c = sqlite3.connect(str(ledger.DB_PATH))
    c.execute(f"INSERT INTO ledger (id, {', '.join(row)}) VALUES (?{', ?' * len(row)})",
              (rid, *row.values()))
    c.commit()
    c.close()


def began_with(led, closed: list[str]) -> None:
    """The record as it begins on an install: the start line and the rows
    that are closed then."""
    led["record"].write_text(
        json.dumps({"k": "start", "v": 1, "at": BEGAN, "from": BEGAN}) + "\n"
        + json.dumps({"k": "closed", "at": BEGAN, "ids": closed}) + "\n")
    dr.reset_cache()


def close_as(rid: str, *, signal: str, tier: str, actor: str = "code:sync", evidence=None,
             note: str = "closed") -> None:
    """A close through the door, as an owner process makes one."""
    conn = owner()
    try:
        got = conn.execute("SELECT * FROM ledger WHERE id = ?", (rid,)).fetchone()
        assert closure._close_row(conn, got, signal=signal, actor=actor, note=note,
                                  evidence=evidence, evidence_ts="", tier_=tier) == [rid]
        conn.commit()
    finally:
        conn.close()


def owner() -> sqlite3.Connection:
    conn = ledger.guarded_connect(ledger.DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def row(rid: str) -> dict:
    conn = owner()
    try:
        return ledger._row_to_dict(conn.execute("SELECT * FROM ledger WHERE id = ?", (rid,)).fetchone())
    finally:
        conn.close()


def raw(rid: str) -> dict:
    conn = owner()
    try:
        return dict(conn.execute("SELECT * FROM ledger WHERE id = ?", (rid,)).fetchone())
    finally:
        conn.close()


def lines(led) -> list[dict]:
    return [json.loads(x) for x in led["record"].read_text().splitlines()][1:]


def forge(sql: str, *args) -> None:
    """A write straight into the database, as the assistant account can make."""
    c = sqlite3.connect(str(ledger.DB_PATH))
    c.execute(sql, args)
    c.commit()
    c.close()
    dr.reset_cache()


def forge_close(rid: str, *, signal="user_stated", actor="user", at=NOW, tier="decisive") -> None:
    meta = json.dumps({"closed_by": {"signal": signal, "actor": actor, "tier": tier, "at": at}})
    forge("UPDATE ledger SET status = 'completed', closed_at = ?, metadata = ? WHERE id = ?",
          at, meta, rid)
    forge("INSERT INTO ledger_events (ts, entry_id, kind, tier, signal, actor, evidence, note) "
          "VALUES (?, ?, 'close', ?, ?, ?, ?, 'closed')",
          at, rid, tier, signal, actor, json.dumps({"quote": "no reply needed"}))


def settle(rid: str, **kw) -> dict:
    conn = owner()
    try:
        res = closure.settle(conn, rid, **{"signal": "user_stated", "actor": "user",
                                           "note": "Done, per the user.", **kw})
        conn.commit()
        return res
    finally:
        conn.close()


# ── 1. each surface's decision writes its line ─────────────────────────

def test_a_close_by_an_owner_process_is_in_the_record_and_stands(led):
    put("task-a")
    assert settle("task-a")["action"] == "closed"
    assert lines(led) == [{"k": "close", "row": "task-a", "at": NOW, "signal": "user_stated",
                           "tier": "decisive", "actor": "user",
                           "said": dr.word_hash("", "Done, per the user.")}]
    assert dr.close_stands("task-a", NOW) is True
    assert closure.owner_close_stands(row("task-a")) is True
    assert H._closed_by(raw("task-a")) == "you" and not H._unasked(raw("task-a"))


def test_a_lanes_claim_the_check_found_closes_with_a_line(led):
    """close --user-said from a chat lane: the bot's check, an owner
    process, finds the words and closes; that close is the one recorded."""
    put("task-b")
    conn = owner()
    as_resident(led)     # the lane's own process records nothing
    closure.claim(conn, "task-b", quote="that one is finished now", run="r-1", lane="chat",
                  actor="cli:chat", note="done")
    conn.commit()
    assert lines(led) == []
    as_owner(led)
    out = closure.check_claims(conn, "r-1", ["ok, that one is finished now, thanks"])
    conn.commit()
    conn.close()
    assert [c["id"] for c in out["closed"]] == ["task-b"]
    assert [(x["k"], x["row"], x["signal"]) for x in lines(led)] == [("close", "task-b", "user_stated")]


def test_a_confirm_a_reject_a_reopen_and_a_renewal_each_write_their_line(led):
    prop = {"signal": "llm:mail-tick", "signals": ["llm:mail-tick", "user_archived"],
            "why": "looks done", "at": SINCE}
    put("task-c", metadata={"close_proposal": prop})
    put("task-d", metadata={"close_proposal": prop})
    conn = owner()
    assert closure.confirm(conn, "task-c")["action"] == "closed"
    assert closure.reject(conn, "task-d")["action"] == "kept_open"
    conn.commit()
    conn.close()
    assert [(x["k"], x["row"]) for x in lines(led)] == [("close", "task-c"), ("keep", "task-d")]
    assert lines(led)[1]["signals"] == ["llm:mail-tick", "user_archived"]
    # Not done on the close (Home, the card, the Closed without asking page):
    led["clock"]["now"] = LATER
    ledger.patch("task-c", {"status": "open"}, actor="owner:home", surface="home")
    assert [(x["k"], x["row"], x["at"]) for x in lines(led)][-1] == ("reopen", "task-c", LATER)
    assert dr.close_stands("task-c", NOW) is False
    # a new message on a closed row: the close no longer stands
    put("task-e")
    led["clock"]["now"] = NOW
    settle("task-e")
    led["clock"]["now"] = LATER
    ledger.patch("task-e", {"status": "open"}, renew=LATER, actor="intake")
    assert [(x["k"], x["row"]) for x in lines(led)][-1] == ("renew", "task-e")
    assert dr.close_stands("task-e", NOW) is False


def test_the_same_matter_tap_is_in_the_record(led):
    put("response-old", type="response_needed", conversation_id="c-old")
    put("response-new", type="response_needed", conversation_id="c-new",
        metadata={sm.KEY: {"with": "response-old", "why": sm.SENDER, "at": SINCE}})
    conn = project_store._get_db(led["path"])
    assert sm.answer(conn, "response-new", sm.APART, actor="owner", surface="home")["ok"]
    conn.commit()
    assert [(x["k"], x["row"], x["with"]) for x in lines(led)] == [("apart", "response-new", "response-old")]
    assert dr.apart("response-new", "response-old") and dr.kept_apart() == {("response-new", "response-old")}
    conn.close()


# ── 2. a forged field does not count ───────────────────────────────────

def test_a_close_marked_as_the_owners_with_no_line_is_not_his(led):
    """Bypass: a row written as closed on the owner's word read as his
    close everywhere: off his list, no Not done, his word on the thread."""
    put("response-f", type="response_needed", conversation_id="c-f")
    forge_close("response-f")
    assert dr.close_stands("response-f", NOW) is False
    assert closure.owner_close_stands(row("response-f")) is False
    # Home: not "you", and listed with Not done as a close made without asking
    assert H._closed_by(raw("response-f")) == "tacitus"
    assert H._unasked(raw("response-f")) is True
    # Closed without asking lists it
    conn = owner()
    found = closure.unasked_closes(conn)
    assert [(r["id"], r.get("unrecorded"), r["now"]) for r in found] == [("response-f", True, "closed")]
    # the hill climb credits nothing for it, and it is no word of his
    assert cp.decisions(conn, now=datetime(2026, 11, 30, tzinfo=timezone.utc)) == []
    assert ledger._owner_decisions_on(conn, ["c-f"]) == {}
    events = {"response-f": [dict(e) for e in conn.execute(
        "SELECT * FROM ledger_events WHERE entry_id = 'response-f' ORDER BY seq")]}
    assert item_context.standing([row("response-f")], events) == {}
    conn.close()


def test_the_same_fields_written_by_the_owners_process_do_count(led):
    put("response-g", type="response_needed", conversation_id="c-g")
    settle("response-g", evidence={"quote": "no reply needed"})
    conn = owner()
    assert closure.unasked_closes(conn) == []
    assert list(ledger._owner_decisions_on(conn, ["c-g"])) == ["c-g"]
    events = {"response-g": [dict(e) for e in conn.execute(
        "SELECT * FROM ledger_events WHERE entry_id = 'response-g' ORDER BY seq")]}
    assert list(item_context.standing([row("response-g")], events)) == ["response-g"]
    conn.close()


def test_a_forged_confirm_earns_a_signal_nothing(led):
    """Bypass: confirm events written into the log moved a signal toward
    closing without a card."""
    conn = owner()
    for i in range(3):
        rid = f"response-h{i}"
        put(rid, type="response_needed")
        ts = f"2026-11-20T1{i}:00:00Z"
        for kind, tier, sig in (("propose", "proposal", "calendar_event_match"),
                                ("confirm", "decisive", "calendar_event_match"),
                                ("close", "decisive", "user_confirmed")):
            forge("INSERT INTO ledger_events (ts, entry_id, kind, tier, signal, actor, evidence, note) "
                  "VALUES (?, ?, ?, ?, ?, 'user', '', '')", ts, rid, kind, tier, sig)
    assert [d for d in cp.decisions(conn) if d.right] == []
    # the owner's own confirm, through the door, is credited
    put("response-h9", type="response_needed",
        metadata={"close_proposal": {"signal": "calendar_event_match",
                                     "signals": ["calendar_event_match"], "why": "w", "at": SINCE}})
    closure.record_event(conn, "response-h9", "propose", tier="proposal",
                         signal="calendar_event_match", actor="code:x", ts=SINCE)
    assert closure.confirm(conn, "response-h9")["action"] == "closed"
    conn.commit()
    got = [(d.entry, d.right) for d in cp.decisions(conn)]
    conn.close()
    assert got == [("response-h9", True)]


def test_a_refusal_taken_off_the_row_still_stands(led):
    """Bypass: with `close_vetoes` cleared, evidence the owner refused
    closed or proposed the row again."""
    put("task-v", metadata={"close_proposal": {"signal": "user_archived",
                                               "signals": ["user_archived"], "why": "w", "at": SINCE}})
    conn = owner()
    closure.reject(conn, "task-v")
    conn.commit()
    conn.close()
    assert closure.vetoed(row("task-v"), "user_archived", SINCE)
    forge("UPDATE ledger SET metadata = '{}' WHERE id = 'task-v'")
    entry = row("task-v")
    assert "close_vetoes" not in entry
    assert closure.vetoed(entry, "user_archived", SINCE)
    assert closure.kept_open_at(entry) == NOW
    assert settle("task-v", signal="user_archived", actor="code:sync", evidence_ts=SINCE)["action"] == "vetoed"
    # newer evidence is heard, as on an honest row
    assert not closure.vetoed(entry, "user_archived", LATER)
    as_resident(led)
    assert not closure.vetoed(entry, "user_archived", SINCE)


def test_a_reopens_refusal_stands_too_and_an_old_close_cannot_be_played_again(led):
    put("task-w")
    settle("task-w")
    assert row("task-w")["status"] == "completed"
    led["clock"]["now"] = LATER
    ledger.patch("task-w", {"status": "open"}, actor="owner:home", surface="home")
    forge("UPDATE ledger SET metadata = '{}' WHERE id = 'task-w'")
    assert closure.vetoed(row("task-w"), "user_archived", SINCE)
    # the old close, written back onto the row by hand, does not stand
    forge_close("task-w", signal="user_archived", actor="code:sync", at=NOW)
    assert dr.close_stands("task-w", NOW) is False
    assert H._closed_by(raw("task-w")) == "tacitus"


def test_a_merge_of_a_pair_the_owner_kept_apart_is_undone(led):
    """Bypass: after Not the same, a merge written for the pair took the
    row off Home's list behind the other."""
    put("response-old", type="response_needed", conversation_id="c-old")
    put("response-new", type="response_needed", conversation_id="c-new",
        metadata={sm.KEY: {"with": "response-old", "why": sm.SENDER, "at": SINCE}})
    conn = project_store._get_db(led["path"])
    sm.answer(conn, "response-new", sm.APART, actor="owner", surface="home")
    conn.commit()
    forge("INSERT INTO item_merges (merged_id, primary_id, entity, merged_at, auto) "
          "VALUES ('response-new', 'response-old', 'owner', ?, 0)", NOW)
    assert sm.keep_apart(conn) == ["response-new"]
    assert conn.execute("SELECT COUNT(*) FROM item_merges").fetchone()[0] == 0
    assert sm.keep_apart(conn) == []
    # his later Same matter on the pair lets a merge stand
    dr.note("same", "response-new", **{"with": "response-old"})
    dr.reset_cache()
    forge("INSERT INTO item_merges (merged_id, primary_id, entity, merged_at, auto) "
          "VALUES ('response-new', 'response-old', 'owner', ?, 0)", NOW)
    assert sm.keep_apart(conn) == []
    conn.close()


# ── 3. migration ───────────────────────────────────────────────────────

def test_what_was_decided_before_the_record_began_keeps_its_state(led):
    put("task-old")
    forge_close("task-old", at=BEFORE)
    began_with(led, ["task-old"])
    assert dr.close_stands("task-old", BEFORE) is None
    assert closure.owner_close_stands(row("task-old")) is None
    assert H._closed_by(raw("task-old")) == "you" and not H._unasked(raw("task-old"))
    conn = owner()
    assert closure.unasked_closes(conn) == []
    conn.close()
    put("task-kept", metadata={"close_vetoes": {"*": BEFORE, "user_archived": BEFORE}})
    assert closure.vetoed(row("task-kept"), "user_archived", SINCE)


def test_credit_from_before_the_record_is_capped_at_what_stood_then(led):
    def confirmed(rid, ts):
        put(rid, type="response_needed", status="completed")
        for kind, tier, sig in (("propose", "proposal", "calendar_event_match"),
                                ("confirm", "decisive", "calendar_event_match"),
                                ("close", "decisive", "user_confirmed")):
            forge("INSERT INTO ledger_events (ts, entry_id, kind, tier, signal, actor, evidence, note) "
                  "VALUES (?, ?, ?, ?, ?, 'user', '', '')", ts, rid, kind, tier, sig)
    confirmed("response-p1", "2026-11-10T10:00:00Z")
    confirmed("response-p2", "2026-11-11T10:00:00Z")
    conn = owner()
    assert [d.entry for d in cp.decisions(conn) if d.right] == ["response-p1", "response-p2"]
    assert dr.frozen_credit() == {"calendar_event_match": 2}
    # confirms written afterwards with old dates earn nothing more
    for i in range(5):
        confirmed(f"response-q{i}", f"2026-11-12T1{i}:00:00Z")
    assert len([d for d in cp.decisions(conn) if d.right]) == 2
    assert json.loads(led["record"].read_text().splitlines()[-1])["k"] == "frozen"
    conn.close()


def test_the_record_begins_by_itself_and_waits_out_its_first_hour(led, monkeypatch):
    led["record"].unlink()
    dr.reset_cache()
    assert dr.since() > dr._STATE.start
    first = json.loads(led["record"].read_text().splitlines()[0])
    assert first["k"] == "start"
    began, decides = dr._parse(first["at"]), dr._parse(first["from"])
    assert decides - began == dr.GRACE
    assert stat.S_IMODE(led["record"].stat().st_mode) == 0o600
    # a close inside that hour is read from the row
    assert dr.close_stands("task-x", first["at"]) is None


def test_restart_begins_again_from_now(led):
    put("task-r")
    settle("task-r")
    assert dr.close_stands("task-r", NOW) is True
    out = dr.restart()
    assert out["ok"] and out["rows"] == 0
    assert dr.close_stands("task-r", NOW) is None


# ── 4. a process that is not the owner's ───────────────────────────────

def test_a_process_that_is_not_the_owners_writes_nothing_and_reads_the_row(led):
    as_resident(led)
    put("task-n")
    settle("task-n")
    assert lines(led) == []
    assert dr.note("close", "task-n", at=NOW) is False
    assert dr.close_stands("task-n", NOW) is None and dr.since() == "" and dr.vetoes("task-n") == {}
    assert H._closed_by(raw("task-n")) == "you"
    conn = owner()
    assert closure.unasked_closes(conn) == []
    conn.close()


# ── 5. the file ────────────────────────────────────────────────────────

def test_the_file_is_owner_only_appended_and_holds_no_text(led):
    put("task-t", description="A made-up title that must stay out")
    settle("task-t", note="A made-up note", evidence={"quote": "made-up words of his"})
    text = led["record"].read_text()
    assert stat.S_IMODE(led["record"].stat().st_mode) == 0o600
    assert "made-up" not in text and "title" not in text
    for line in lines(led):
        assert set(line) <= {"k", "row", "at", "signal", "signals", "tier", "actor", "with",
                             "said", "credit", "key"}
        assert len(line.get("said", "")) in (0, 24)


def test_a_record_that_fails_the_owner_checks_is_not_used(led, capsys):
    put("task-s")
    settle("task-s")
    led["record"].chmod(0o666)
    dr.reset_cache()
    assert dr.close_stands("task-s", NOW) is None
    assert "cannot be used" in capsys.readouterr().err
    # nothing is written through a link either
    led["record"].unlink()
    target = led["priv"].parent / "elsewhere.jsonl"
    target.write_text("")
    led["record"].symlink_to(target)
    dr.reset_cache()
    assert dr.note("close", "task-s", at=NOW) is False
    assert target.read_text() == ""


def test_a_question_reads_only_the_lines_added_since(led, monkeypatch):
    put("task-c1")
    settle("task-c1")
    assert dr.close_stands("task-c1", NOW) is True
    seen = []
    real = dr._take
    monkeypatch.setattr(dr, "_take", lambda state, line: (seen.append(line["k"]), real(state, line))[1])
    assert dr.close_stands("task-c1", NOW) is True and seen == []
    put("task-c2")
    settle("task-c2")
    assert dr.close_stands("task-c2", NOW) is True and seen == ["close"]


# ── 6. the record's own line decides, not the row's ────────────────────

def test_a_close_the_assistant_made_quietly_cannot_be_given_the_owners_name(led):
    """Bypass: any recorded close vouched for whatever the row said later:
    a quiet close with `closed_by` rewritten to the owner's word read as
    his, with no Not done and nothing on the Closed without asking page."""
    put("task-q")
    close_as("task-q", signal="llm:housekeeping", tier="quiet", actor="code:housekeeping")
    meta = json.dumps({"closed_by": {"signal": "user_stated", "actor": "user",
                                     "tier": "decisive", "at": NOW}})
    forge("UPDATE ledger SET metadata = ? WHERE id = 'task-q'", meta)
    forge("UPDATE ledger_events SET signal = 'user_stated', actor = 'user', tier = 'decisive' "
          "WHERE entry_id = 'task-q' AND kind = 'close'")
    assert H._closed_by(raw("task-q")) == "tacitus"
    assert H._unasked(raw("task-q")) is True
    conn = owner()
    found = closure.unasked_closes(conn)
    conn.close()
    assert [(r["id"], r["signal"], r["tier"]) for r in found] == [("task-q", "llm:housekeeping", "quiet")]


def test_words_written_into_a_recorded_close_are_not_the_owners(led):
    """Bypass: a real close whose event was rewritten to the owner's word
    with a made-up quote was carried to the thread as his word."""
    put("response-s", type="response_needed", conversation_id="c-s")
    close_as("response-s", signal="user_archived", tier="decisive")
    forge("UPDATE ledger_events SET signal = 'user_stated', actor = 'user', evidence = ? "
          "WHERE entry_id = 'response-s' AND kind = 'close'",
          json.dumps({"quote": "no reply needed, ever"}))
    conn = owner()
    assert ledger._owner_decisions_on(conn, ["c-s"]) == {}
    # his own word, with other words written over it afterwards
    put("response-t", type="response_needed", conversation_id="c-t")
    settle("response-t", evidence={"quote": "I answered by phone"})
    assert [d["said"] for d in ledger._owner_decisions_on(conn, ["c-t"])["c-t"]] == ["I answered by phone"]
    forge("UPDATE ledger_events SET evidence = ? WHERE entry_id = 'response-t' AND kind = 'close'",
          json.dumps({"quote": "no reply needed, ever"}))
    assert ledger._owner_decisions_on(conn, ["c-t"]) == {}
    events = {"response-t": [dict(e) for e in conn.execute(
        "SELECT * FROM ledger_events WHERE entry_id = 'response-t' ORDER BY seq")]}
    assert item_context.standing([row("response-t")], events) == {}
    conn.close()


def test_one_real_close_earns_no_credit_for_confirms_written_beside_it(led):
    """Bypass: any recorded close of a row let confirm events written at
    the same time earn a signal credit, any number of times."""
    put("response-k", type="response_needed")
    settle("response-k")
    for _ in range(4):
        for kind, tier, sig in (("propose", "proposal", "calendar_event_match"),
                                ("confirm", "decisive", "calendar_event_match")):
            forge("INSERT INTO ledger_events (ts, entry_id, kind, tier, signal, actor, evidence, note) "
                  "VALUES (?, 'response-k', ?, ?, ?, 'user', '', '')", NOW, kind, tier, sig)
    conn = owner()
    assert [d for d in cp.decisions(conn) if d.right] == []
    # a real confirm credits the signals of its own proposal, once each
    put("response-m", type="response_needed",
        metadata={"close_proposal": {"signal": "calendar_event_match",
                                     "signals": ["calendar_event_match"], "why": "w", "at": SINCE}})
    closure.record_event(conn, "response-m", "propose", tier="proposal",
                         signal="calendar_event_match", actor="code:x", ts=SINCE)
    assert closure.confirm(conn, "response-m")["action"] == "closed"
    conn.commit()
    assert lines(led)[-1]["credit"] == ["calendar_event_match"]
    for sig in ("calendar_event_match", "user_archived"):
        forge("INSERT INTO ledger_events (ts, entry_id, kind, tier, signal, actor, evidence, note) "
              "VALUES (?, 'response-m', 'propose', 'proposal', ?, 'code:x', '', '')", NOW, sig)
        forge("INSERT INTO ledger_events (ts, entry_id, kind, tier, signal, actor, evidence, note) "
              "VALUES (?, 'response-m', 'confirm', 'decisive', ?, 'user', '', '')", NOW, sig)
    got = [(d.entry, cp.base_signal(d.signal)) for d in cp.decisions(conn) if d.right]
    conn.close()
    assert got == [("response-m", "calendar_event_match")]


def test_a_refusal_counts_against_its_signal_when_its_event_is_gone(led):
    """Bypass: with the reopen or the reject event deleted, a signal the
    owner refused read as right and moved toward closing without a card."""
    put("response-u", type="response_needed")
    close_as("response-u", signal="user_archived", tier="decisive")
    led["clock"]["now"] = LATER
    ledger.patch("response-u", {"status": "open"}, actor="owner:home", surface="home")
    put("response-v", type="response_needed",
        metadata={"close_proposal": {"signal": "calendar_event_match",
                                     "signals": ["calendar_event_match"], "why": "w", "at": SINCE}})
    conn = owner()
    closure.record_event(conn, "response-v", "propose", tier="proposal",
                         signal="calendar_event_match", actor="code:x", ts=SINCE)
    closure.reject(conn, "response-v")
    conn.commit()
    far = datetime(2026, 11, 30, tzinfo=timezone.utc)

    def verdicts():
        return sorted((d.entry, cp.base_signal(d.signal), d.right) for d in cp.decisions(conn, now=far))
    honest = verdicts()
    assert honest == [("response-u", "user_archived", False),
                      ("response-v", "calendar_event_match", False)]
    forge("DELETE FROM ledger_events WHERE kind IN ('reopen', 'reject')")
    assert verdicts() == honest
    conn.close()


def test_a_close_dated_before_the_record_on_a_row_open_when_it_began_is_not_his(led):
    """Bypass: a close written with a time from before the record read as
    an old close of the owner's, on any row, at any time."""
    put("task-old")
    forge_close("task-old", at=BEFORE)
    put("task-open")
    began_with(led, ["task-old"])
    assert H._closed_by(raw("task-old")) == "you"
    forge_close("task-open", at=BEFORE)
    assert dr.close_stands("task-open", BEFORE) is False
    assert H._closed_by(raw("task-open")) == "tacitus" and H._unasked(raw("task-open")) is True
    conn = owner()
    assert [(r["id"], r.get("unrecorded")) for r in closure.unasked_closes(conn)] == [("task-open", True)]
    conn.close()
    # a row that was closed then, opened since by the owner: the old close
    # written back does not stand either
    led["clock"]["now"] = LATER
    ledger.patch("task-old", {"status": "open"}, actor="owner:home", surface="home")
    forge_close("task-old", at=BEFORE)
    assert dr.close_stands("task-old", BEFORE) is False


def test_the_record_begins_with_the_rows_that_are_closed_then(led):
    put("task-done", status="completed", closed_at=BEFORE)
    put("task-todo")
    led["record"].unlink()
    dr.reset_cache()
    assert dr.since()
    first = [json.loads(x) for x in led["record"].read_text().splitlines()]
    assert [x["k"] for x in first] == ["start", "closed"] and first[1]["ids"] == ["task-done"]
    assert dr.restart()["closed_then"] == 1


def test_a_row_the_assistant_opened_again_is_written_down_by_the_owners_next_step(led):
    """Bypass: a reopen the assistant made in chat left no line, so the
    owner's close written back onto the row at its old time stood."""
    put("task-y")
    settle("task-y")
    led["clock"]["now"] = LATER
    as_resident(led)
    ledger.patch("task-y", {"status": "open"}, actor="cli:chat")
    assert [x["k"] for x in lines(led)] == ["close"]
    as_owner(led)
    conn = owner()
    assert closure.note_seen_open(conn) == ["task-y"]
    assert closure.note_seen_open(conn) == []
    conn.close()
    assert [(x["k"], x.get("seen")) for x in lines(led)] == [("close", None), ("reopen", "1")]
    assert dr.vetoes("task-y") == {"*": LATER}     # his word closed it: no signal to refuse
    forge_close("task-y", at=NOW)
    assert dr.close_stands("task-y", NOW) is False
    assert H._closed_by(raw("task-y")) == "tacitus" and H._unasked(raw("task-y")) is True


def test_a_close_still_being_written_is_not_read_as_opened(led):
    put("task-z")
    dr.note("close", "task-z", at=NOW, signal="user_stated", tier="decisive", actor="user")
    conn = owner()
    assert closure.note_seen_open(conn) == []      # the row's own write has not landed
    led["clock"]["now"] = LATER
    assert closure.note_seen_open(conn) == ["task-z"]   # it never did: the line is ended
    conn.close()
    assert lines(led)[-1]["k"] == "renew" and dr.vetoes("task-z") == {}   # and nothing is refused


def test_a_merge_written_the_other_way_round_is_undone_too(led):
    put("response-old", type="response_needed", conversation_id="c-old")
    put("response-new", type="response_needed", conversation_id="c-new",
        metadata={sm.KEY: {"with": "response-old", "why": sm.SENDER, "at": SINCE}})
    conn = project_store._get_db(led["path"])
    sm.answer(conn, "response-new", sm.APART, actor="owner", surface="home")
    conn.commit()
    forge("INSERT INTO item_merges (merged_id, primary_id, entity, merged_at, auto) "
          "VALUES ('response-old', 'response-new', 'owner', ?, 0)", NOW)
    assert sm.keep_apart(conn) == ["response-old"]
    assert conn.execute("SELECT COUNT(*) FROM item_merges").fetchone()[0] == 0
    conn.close()


def test_not_done_refuses_the_signal_the_record_holds_not_the_rows(led):
    """Bypass: `closed_by` rewritten before the owner's Not done steered
    the refusal, and the move back to asking, to another signal."""
    moved = []
    led["mp"].setattr(cp, "demote_now", lambda signal, how, entry_id="": moved.append((signal, how)))
    put("task-n1")
    close_as("task-n1", signal="llm:housekeeping", tier="quiet", actor="code:housekeeping")
    meta = json.dumps({"closed_by": {"signal": "calendar_event_match", "actor": "code:x",
                                     "tier": "proposal", "at": NOW}})
    forge("UPDATE ledger SET metadata = ? WHERE id = 'task-n1'", meta)
    led["clock"]["now"] = LATER
    ledger.patch("task-n1", {"status": "open"}, actor="owner:home", surface="home")
    assert lines(led)[-1]["k"] == "reopen" and lines(led)[-1]["signal"] == "llm:housekeeping"
    assert [(cp.base_signal(s), how) for s, how in moved] == [("llm:housekeeping", "quiet")]
    assert "llm:housekeeping" in row("task-n1")["close_vetoes"]


def test_check_says_when_the_record_cannot_be_used(led):
    assert dr.check()["ok"] is True
    led["record"].write_text(json.dumps({"k": "close", "row": "task-a", "at": NOW}) + "\n")
    assert dr.check() == {"ok": False, "active": True, "why": "the file has no start line"}
    began_with(led, [])
    led["record"].chmod(0o666)
    assert dr.check()["ok"] is False
    led["record"].unlink()
    assert dr.check()["ok"] is True and not led["record"].exists()


def test_the_doctor_reports_a_record_that_cannot_be_used(led):
    import importlib.util
    spec = importlib.util.spec_from_file_location("ea_doctor_decisions", REPO / "scripts" / "ea-doctor.py")
    doctor = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(doctor)
    doctor.RESULTS.clear()
    doctor.check_decision_record()
    assert [(r["status"], r["name"]) for r in doctor.RESULTS] == [("PASS", "your record of decisions")]
    doctor.RESULTS.clear()
    led["record"].chmod(0o666)
    doctor.check_decision_record()
    assert [(r["status"], r["name"]) for r in doctor.RESULTS] == [("WARN", "your record of decisions")]
    doctor.RESULTS.clear()
    as_resident(led)
    doctor.check_decision_record()
    assert doctor.RESULTS == []
