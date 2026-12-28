"""The quiet tier, the reopened rows' own record, whose move it is and
the week of quiet.

Pinned here:
  1. closure_policy: a signal right about nine times in ten is quiet
     (not promoted), one reopen does not move it, two in five do; a
     seeded key is quiet with no record once the policy has a file.
  2. closure.hill_move: a quiet signal closes at once (tier `quiet`,
     listed like a promoted close), never a high-stakes row; on a
     reopened row only evidence that closes without the new message, or
     a signal about reopened rows.
  3. decisions(): a reopened row's decisions go to the `+renewed` key.
  4. The scrubber: `llm:whose-move` reads a reopened row's thread once
     per latest message after two quiet days; `quiet_week` after seven.
  5. A full-text reading that finds an ask keeps the nightly judge's
     "asks nothing new" off the row, and Home lists an unasked close a
     day longer.
  6. A reply on a reopened row where more than one person has written is
     a signal of its own that asks until the owner's answers move it.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))
sys.path.insert(1, str(ROOT))

import closure  # noqa: E402
import closure_policy as cp  # noqa: E402
import closure_scrubber as scrubber  # noqa: E402
import ledger as ledger_mod  # noqa: E402
import ledger_reconcile  # noqa: E402
import whose_move  # noqa: E402

T0 = datetime(2026, 9, 1, 12, 0, tzinfo=timezone.utc)
SIG = "llm:open-claims-audit"


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
def ea(tmp_path, monkeypatch):
    d = tmp_path / "ea"
    (d / "state").mkdir(parents=True)
    (d / "config").mkdir()
    priv = tmp_path / "priv"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_DIR", str(d))
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setattr(cp, "_is_owner", lambda: True)
    cp.forget()
    yield d
    cp.forget()


def _db(ea: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(ea / "state" / "obligations-ledger.db"))
    conn.row_factory = sqlite3.Row
    conn.executescript(ledger_mod.SCHEMA)
    for m in ledger_mod.MIGRATIONS:
        try:
            conn.execute(m)
        except sqlite3.OperationalError:
            pass
    closure.ensure_schema(conn)
    return conn


def _add(conn, rid, *, type_="response_needed", meta=None, deadline=None):
    born = "2026-08-01T12:00:00Z"
    conn.execute(
        "INSERT INTO ledger (id, type, status, description, conversation_id, date_identified, "
        "last_action, metadata, created_at, updated_at, deadline) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (rid, type_, "open", f"desc {rid}", f"conv-{rid}", born, "", json.dumps(meta or {}), born,
         born, deadline))


def _ev(conn, eid, kind, ts, *, signal="", tier="", actor="t", evidence=None):
    closure.record_event(conn, eid, kind, tier=tier, signal=signal, actor=actor,
                         evidence=evidence, ts=_iso(ts))


def _confirms(conn, sig, n, *, reject_at=(), start=T0, prefix="response-q"):
    for i in range(n):
        eid = f"{prefix}{i}"
        at = start + timedelta(hours=i)
        _ev(conn, eid, "propose", at, signal=sig, tier=closure.PROPOSAL)
        _ev(conn, eid, "reject" if i in reject_at else "confirm", at + timedelta(minutes=1),
            signal=sig, tier=closure.PROPOSAL,
            evidence={"signals": [sig]} if i in reject_at else None)


def _policy(ea: Path, signals: dict) -> None:
    data = {"version": 1, "signals": {s: {"state": st, "since": "2026-09-01T00:00:00Z"}
                                      for s, st in signals.items()}}
    (ea / "state" / cp.POLICY_FILE).write_text(json.dumps(data))
    owner = cp.owner_path()
    owner.write_text(json.dumps(data))
    owner.chmod(0o600)
    cp.forget()


def _renewed(received: str = "2026-09-02T10:00:00Z") -> dict:
    return {"close_vetoes": {closure.NEW_ASK: received}}


def _settle(conn, rid, signal, **kw):
    return closure.settle(conn, rid, signal=signal, actor="closure_scrubber", note="n", **kw)


# ── 1. the quiet state ────────────────────────────────────────────────

def test_nine_in_ten_right_is_quiet_and_not_promoted(ea):
    conn = _db(ea)
    _confirms(conn, SIG, 12, reject_at=(4,))                     # 11 of 12
    now = T0 + timedelta(days=5)
    rec = cp.judge(cp.decisions(conn, now=now), None, _iso(now))
    assert rec["state"] == cp.QUIET
    assert "at most one kept open" in rec["why"]


def test_under_the_quiet_bar_a_signal_still_proposes(ea):
    conn = _db(ea)
    _confirms(conn, SIG, 12, reject_at=(2, 7))                   # 10 of 12
    now = T0 + timedelta(days=5)
    assert cp.judge(cp.decisions(conn, now=now), None, _iso(now))["state"] == ""


def test_one_reopen_keeps_a_quiet_signal_and_two_in_five_end_it(ea):
    conn = _db(ea)
    _confirms(conn, SIG, 12)
    since = _iso(T0 + timedelta(days=1))
    prev = {"state": cp.QUIET, "since": since}

    def close(i, reopened):
        at = T0 + timedelta(days=2, hours=i)
        _ev(conn, f"response-c{i}", "close", at, signal=SIG, tier=closure.QUIET)
        if reopened:
            _ev(conn, f"response-c{i}", "reopen", at + timedelta(hours=1), signal=SIG,
                actor="cli:owner")
    close(0, True)
    now = T0 + timedelta(days=9)
    assert cp.judge(cp.decisions(conn, now=now), prev, _iso(now))["state"] == cp.QUIET
    close(1, False)
    close(2, True)
    rec = cp.judge(cp.decisions(conn, now=now), prev, _iso(now))
    assert rec["state"] == "" and "kept open" in rec["why"]


def test_a_reopen_moves_a_promoted_signal_at_once_and_never_a_quiet_one(ea):
    _policy(ea, {SIG: cp.QUIET, "llm:reconcile": cp.PROMOTED})
    assert cp.demote_now(SIG, closure.QUIET) is False
    assert cp.state(SIG) == cp.QUIET
    assert cp.demote_now("llm:reconcile", closure.PROMOTED) is True
    assert cp.state("llm:reconcile") == ""


def test_a_seeded_key_is_quiet_with_no_record_once_the_policy_has_a_file(ea):
    assert cp.state("quiet_week+renewed") == ""                  # no file: no hill climb yet
    _policy(ea, {})
    assert cp.state("quiet_week+renewed") == cp.QUIET
    assert cp.state("llm:whose-move+renewed") == cp.QUIET
    assert cp.state("user_archived+renewed") == cp.QUIET
    assert cp.state("user_archived") == ""                       # only the reopened rows' key
    assert cp.state("calendar_event_match+renewed") == ""
    _policy(ea, {"quiet_week+renewed": ""})                      # its record took it back
    assert cp.state("quiet_week+renewed") == ""


def test_a_seeded_key_with_a_bad_record_does_not_start_quiet(ea):
    conn = _db(ea)
    for i in range(6):
        _ev(conn, f"response-s{i}", "close", T0, signal="x", tier=closure.DECISIVE)
        _ev(conn, f"response-s{i}", "renew", T0 + timedelta(hours=1), actor=closure.RENEW_ACTOR)
    _confirms(conn, "quiet_week", 6, reject_at=(1, 3, 5), start=T0 + timedelta(hours=2),
              prefix="response-s")
    now = T0 + timedelta(days=5)
    ds = [d for d in cp.decisions(conn, now=now) if d.signal == "quiet_week+renewed"]
    assert len(ds) == 6
    assert cp.judge(ds, None, _iso(now), seed=True)["state"] == ""
    assert cp.judge(ds[:1], None, _iso(now), seed=True)["state"] == cp.QUIET


# ── 2. what a quiet signal may close ──────────────────────────────────

def test_a_quiet_signal_closes_at_once_and_the_close_is_listed_for_its_note(ea):
    conn = _db(ea)
    _add(conn, "response-a")
    _policy(ea, {SIG: cp.QUIET})
    res = closure.propose_or_promote(conn, "response-a", signal=SIG, actor="reconcile",
                                     note="it was sent")
    assert (res["action"], res["tier"]) == ("closed", closure.QUIET)
    listed = closure.promoted_closes(conn)
    assert [r["id"] for r in listed] == ["response-a"]
    assert listed[0]["closed_by"]["why"] == "it was sent"


@pytest.mark.parametrize("row", [
    {"type_": "deadline"}, {"type_": "reimbursement"}, {"deadline": "2999-01-01"}])
def test_a_quiet_signal_still_asks_on_a_high_stakes_row(ea, row):
    conn = _db(ea)
    _add(conn, "task-AbCdEfGhIjK=", **{"type_": "task", **row})
    _policy(ea, {SIG + "+task": cp.QUIET})
    res = closure.propose_or_promote(conn, "task-AbCdEfGhIjK=", signal=SIG, actor="reconcile",
                                     note="n")
    assert res["action"] == "proposed"


def test_a_priority_senders_row_and_a_past_date_are_read_as_stakes():
    assert closure.high_stakes({"id": "priority-AAq=", "type": "response_needed"})
    assert not closure.high_stakes({"id": "response-x", "type": "response_needed",
                                    "deadline": "2026-09-01"}, today="2026-09-02")
    assert closure.high_stakes({"id": "response-x", "type": "response_needed",
                                "deadline": "2026-09-02"}, today="2026-09-02")


def test_on_a_reopened_row_quiet_closes_only_what_closes_without_the_new_message(ea):
    conn = _db(ea)
    _add(conn, "response-a", meta=_renewed())
    _add(conn, "response-b", meta=_renewed())
    _add(conn, "response-c", meta=_renewed())
    _policy(ea, {"calendar_event_match+renewed": cp.QUIET})
    # a calendar match proposes on any reply row: quiet does not close it here
    assert _settle(conn, "response-a", "calendar_event_match")["action"] == "proposed"
    # the owner's archive closes a detector row without the new message
    res = _settle(conn, "response-b", "user_archived", evidence_ts="2026-09-02T11:00:00Z")
    assert (res["action"], res["tier"]) == ("closed", closure.QUIET)
    # a signal about reopened rows
    res = _settle(conn, "response-c", "quiet_week")
    assert (res["action"], res["tier"]) == ("closed", closure.QUIET)


def test_a_row_the_owner_kept_open_is_never_closed_quietly(ea):
    conn = _db(ea)
    _add(conn, "response-a", meta={"close_vetoes": {closure.NEW_ASK: "2026-09-02T10:00:00Z",
                                                    closure.KEPT_OPEN: "2026-09-02T12:00:00Z"}})
    _policy(ea, {})
    assert _settle(conn, "response-a", "quiet_week")["action"] != "closed"


# ── 3. the reopened rows' record ──────────────────────────────────────

def test_a_reopened_rows_decisions_go_to_the_renewed_key(ea):
    conn = _db(ea)
    _ev(conn, "response-r1", "close", T0, signal="user_archived", tier=closure.DECISIVE)
    _ev(conn, "response-r1", "renew", T0 + timedelta(hours=1), actor=closure.RENEW_ACTOR)
    _ev(conn, "response-r1", "propose", T0 + timedelta(hours=2), signal="user_archived",
        tier=closure.PROPOSAL)
    _ev(conn, "response-r1", "confirm", T0 + timedelta(hours=3), signal="user_archived")
    _ev(conn, "response-r1", "close", T0 + timedelta(hours=3), signal="user_confirmed",
        tier=closure.DECISIVE, actor="user")
    _ev(conn, "response-r1", "propose", T0 + timedelta(days=1), signal="user_archived",
        tier=closure.PROPOSAL)
    _ev(conn, "response-r1", "confirm", T0 + timedelta(days=1, hours=1), signal="user_archived")
    got = [(d.signal, d.track, d.right) for d in cp.decisions(conn, now=T0 + timedelta(days=9))]
    assert got == [("user_archived", "decisive", True),           # the close stood: a new ask
                   ("user_archived+renewed", "proposal", True),
                   ("user_archived", "proposal", True)]            # closed again since: not renewed
    assert cp.base_signal("user_archived+task+renewed") == "user_archived"
    assert "after a new message" in cp.label("user_archived+task+renewed")


# ── 4. the scrubber's two signals for a reopened row ──────────────────

def _reopened(latest: datetime, *, renewed: datetime | None = None, move=None, **more) -> dict:
    return {"id": "response-a", "type": "response_needed", "status": "open",
            "conversation_id": "conv-a",
            "close_vetoes": {closure.NEW_ASK: _iso(renewed or latest)},
            "thread_brief": {"latest": _iso(latest), "user_replied_after_latest": False},
            **({"move": move} if move else {}), **more}


def test_the_thread_is_read_after_two_quiet_days_and_once_per_latest_message():
    now = T0
    calls = []

    def read(conv):
        calls.append(conv)
        return {"verdict": "no_ask", "owner_last_act": "answered_or_informed",
                "since_then": "thanks_or_acknowledges", "asof": _iso(now - timedelta(hours=50)),
                "at": _iso(now)}
    moves: dict = {}
    young = _reopened(now - timedelta(hours=20))
    assert scrubber._whose_move(young, read, moves, now) == (False, "") and not calls
    row = _reopened(now - timedelta(hours=50))
    fired, why = scrubber._whose_move(row, read, moves, now)
    assert fired and why.startswith("llm:whose-move ") and calls == ["conv-a"]
    assert moves["response-a"]["verdict"] == "no_ask"
    assert "a thank-you" in scrubber.proposal_why("llm:whose-move", why)
    # the row holds the reading of this latest message: not read again
    held = _reopened(now - timedelta(hours=50), move=moves["response-a"])
    assert scrubber._whose_move(held, read, {}, now)[0] and calls == ["conv-a"]
    # a reading that finds an ask fires nothing
    asks = _reopened(now - timedelta(hours=50), move={**moves["response-a"], "verdict": "asks"})
    assert scrubber._whose_move(asks, read, {}, now) == (False, "")


def test_no_reading_for_a_row_no_message_reopened_or_one_he_wrote_in_since():
    now = T0
    plain = _reopened(now - timedelta(days=9))
    plain.pop("close_vetoes")
    wrote = _reopened(now - timedelta(days=9))
    wrote["thread_brief"]["user_replied_after_latest"] = True
    work = _reopened(now - timedelta(days=9), type="task", id="task-journal-first-pass")
    for row in (plain, wrote, work):
        assert scrubber._quiet_hours(row, now) is None
        assert scrubber._quiet_week(row, now) == (False, "")


def test_a_week_of_quiet_fires_and_six_days_do_not():
    now = T0
    assert scrubber._quiet_week(_reopened(now - timedelta(days=6, hours=23)), now) == (False, "")
    fired, why = scrubber._quiet_week(_reopened(now - timedelta(days=8)), now)
    assert fired and why == "quiet_week (quiet_days=8)"
    assert "8 days" in scrubber.proposal_why("quiet_week", why)


def test_a_message_the_brief_has_not_seen_means_the_thread_is_not_quiet():
    now = T0
    row = _reopened(now - timedelta(days=8))
    later = _iso(now - timedelta(days=1))
    assert not scrubber._written_since_brief(row, {}, {})
    assert scrubber._written_since_brief(row, {"conv-a": [{"receivedDateTime": later}]}, {})
    assert scrubber._written_since_brief(row, {}, {"conv-a": later})
    assert not scrubber._written_since_brief(row, {"conv-b": [{"receivedDateTime": later}]}, {})


def test_a_failed_mail_read_is_named_so_the_quiet_signals_wait():
    class Down:
        def graph_get(self, *a, **k):
            raise RuntimeError("no token")

        def retry_waits(self):
            return 0
    reads = scrubber.read_graph(Down(), [], now=T0)
    assert {"sent", "inbox"} <= set(reads["failed"])


def test_the_reader_gives_the_local_model_the_thread_and_keeps_its_answer():
    seen = {}

    def fetch(conv):
        return [{"id": "m1", "from": {"emailAddress": {"address": "a@example.org", "name": "A"}},
                 "receivedDateTime": "2026-09-01T09:00:00Z", "subject": "Notes",
                 "body": {"contentType": "text", "content": "Here are the notes."}},
                {"id": "m2", "from": {"emailAddress": {"address": "b@example.org", "name": "B"}},
                 "receivedDateTime": "2026-09-02T09:00:00Z", "subject": "Re: Notes",
                 "body": {"contentType": "text", "content": "Thank you."}}]

    def chat(messages, **kw):
        seen.update(system=messages[0]["content"], user=messages[1]["content"], kw=kw)
        return {"owner_last_act": "none", "since_then": "thanks_or_acknowledges",
                "verdict": "no_ask"}, {}
    move = whose_move.read(None, "conv-a", chat=chat, fetch=fetch, now=T0)
    assert move == {"verdict": "no_ask", "owner_last_act": "none",
                    "since_then": "thanks_or_acknowledges", "asof": "2026-09-02T09:00:00Z",
                    "at": _iso(T0)}
    assert "Thank you." in seen["user"] and "owner_last_act" in seen["system"]
    assert seen["kw"]["schema"] is whose_move.SCHEMA
    assert whose_move.read(None, "conv-a", chat=lambda *a, **k: ({"verdict": "maybe"}, {}),
                           fetch=fetch) is None
    assert whose_move.read(None, "conv-a", chat=chat, fetch=lambda c: []) is None


# ── 5. the reading outranks the gists; Home lists an unasked close ────

def test_a_full_text_reading_that_finds_an_ask_keeps_no_ask_off_the_row():
    now = T0
    latest = now - timedelta(hours=60)
    view = {"latest": _iso(latest), "user_replied_after_latest": False}
    row = _reopened(latest)
    assert ledger_reconcile.no_ask_holds(row, view, now)
    row["move"] = {"verdict": "asks", "asof": _iso(latest)}
    assert not ledger_reconcile.no_ask_holds(row, view, now)
    row["move"]["asof"] = _iso(latest - timedelta(days=1))       # read before the latest message
    assert closure.move_says(row) == "" and ledger_reconcile.no_ask_holds(row, view, now)


def test_home_lists_a_close_made_without_asking_a_day_longer():
    import home_screen
    now = datetime(2026, 9, 3, 9, 0, tzinfo=timezone.utc)

    def closed(rid, at, tier):
        return {"id": rid, "description": f"desc {rid}", "conversation_id": f"conv-{rid}",
                "closed_at": _iso(at),
                "metadata": json.dumps({"closed_by": {"signal": "quiet_week", "tier": tier,
                                                      "actor": "closure_scrubber"}})}
    from zoneinfo import ZoneInfo
    src = home_screen.Sources(now=now.timestamp(), zone=ZoneInfo("UTC"))
    src.closed = [closed("response-q", now - timedelta(hours=14), "quiet"),
                  closed("response-d", now - timedelta(hours=14), "decisive"),
                  closed("response-t", now - timedelta(hours=1), "quiet")]
    got = {d["_lid"]: d for d in home_screen.done(src)}
    assert set(got) == {"response-q", "response-t"}
    assert got["response-q"]["unasked"] and got["response-q"]["earlier"]
    assert got["response-t"]["unasked"] and "earlier" not in got["response-t"]


# ── 6. the limits a review of the quiet tier asked for ────────────────

def test_a_week_of_quiet_does_not_let_go_of_an_ask_the_reading_found():
    now = T0
    asof = _iso(now - timedelta(days=8))
    row = _reopened(now - timedelta(days=8), move={"verdict": "asks", "asof": asof})
    assert scrubber._quiet_week(row, now) == (False, "")
    row = _reopened(now - timedelta(days=8), move={"verdict": "unsure", "asof": asof})
    assert scrubber._quiet_week(row, now)[0]


def test_a_quiet_close_leaves_a_high_stakes_sibling_open(ea):
    conn = _db(ea)
    _add(conn, "response-a", meta=_renewed())
    _add(conn, "priority-b", meta=_renewed())
    _add(conn, "response-c", meta=_renewed())
    conn.execute("UPDATE ledger SET conversation_id = 'conv-x'")
    _policy(ea, {})
    res = _settle(conn, "response-a", "user_replied_outlook", evidence_ts="2026-09-02T11:00:00Z")
    assert res["tier"] == closure.QUIET and set(res["ids"]) == {"response-a", "response-c"}
    assert conn.execute("SELECT status FROM ledger WHERE id = 'priority-b'").fetchone()[0] == "open"


def test_quiet_closes_nobody_reopened_do_not_promote_a_signal(ea):
    conn = _db(ea)
    sig = "llm:whose-move"
    for i in range(14):
        _ev(conn, f"response-w{i}", "close", T0 + timedelta(hours=i), signal=sig, tier=closure.QUIET)
    _ev(conn, "response-w20", "propose", T0 + timedelta(hours=20), signal=sig, tier=closure.PROPOSAL)
    _ev(conn, "response-w20", "confirm", T0 + timedelta(hours=21), signal=sig, tier=closure.PROPOSAL)
    now = T0 + timedelta(days=9)
    ds = [d for d in cp.decisions(conn, now=now) if d.signal == sig]
    assert len(ds) == 15
    prev = {"state": cp.QUIET, "since": _iso(T0 - timedelta(days=1))}
    assert cp.judge(ds, prev, _iso(now))["state"] == cp.QUIET


def test_a_reopened_decisive_close_on_a_reopened_row_names_its_own_key(ea, monkeypatch):
    conn = _db(ea)
    _add(conn, "response-a", meta=_renewed())
    _policy(ea, {})
    res = _settle(conn, "response-a", closure.NEW_ASK_REPLY, evidence_ts="2026-09-02T11:00:00Z")
    assert res["tier"] == closure.DECISIVE
    row = conn.execute("SELECT * FROM ledger WHERE id = 'response-a'").fetchone()
    called = []
    monkeypatch.setattr(cp, "demote_now", lambda key, how, **kw: called.append((key, how)))
    closure.note_reopen(conn, row, actor="user")
    assert called == [(closure.NEW_ASK_REPLY + closure.RENEWED_SUFFIX, closure.DECISIVE)]


def test_a_frozen_or_reset_policy_starts_no_signal_quiet(ea):
    data = {"version": 1, "frozen": True, "signals": {}}
    (ea / "state" / cp.POLICY_FILE).write_text(json.dumps(data))
    owner = cp.owner_path()
    owner.write_text(json.dumps(data))
    owner.chmod(0o600)
    cp.forget()
    assert cp.state("quiet_week+renewed") == ""
    _policy(ea, {})
    assert cp.state("quiet_week+renewed") == cp.QUIET
    assert cp.reset() == {"reset": True}
    cp.forget()
    assert cp.state("quiet_week+renewed") == "" and cp.state("llm:whose-move+renewed") == ""
    assert cp.step(cp.load(), [], _iso(T0))[1] == []


def test_a_start_that_was_refused_is_not_taken_later_under_the_bar(ea):
    conn = _db(ea)
    for i in range(10):
        _ev(conn, f"response-s{i}", "close", T0, signal="x", tier=closure.DECISIVE)
        _ev(conn, f"response-s{i}", "renew", T0 + timedelta(hours=1), actor=closure.RENEW_ACTOR)
    _confirms(conn, "quiet_week", 10, reject_at=(0, 1), start=T0 + timedelta(hours=2),
              prefix="response-s")
    now = T0 + timedelta(days=5)
    ds = [d for d in cp.decisions(conn, now=now) if d.signal == "quiet_week+renewed"]
    first = cp.judge(ds[:2], None, ds[1].at, seed=True)
    assert first["state"] == "" and first["since"]
    assert cp.judge(ds, first, _iso(now), seed=True)["state"] == ""


def test_a_no_ask_the_models_own_steps_do_not_support_is_unsure():
    fetch = lambda conv: [{"id": "m1", "from": {"emailAddress": {"address": "a@example.org"}},  # noqa: E731
                           "receivedDateTime": "2026-09-01T09:00:00Z", "subject": "S",
                           "body": {"contentType": "text", "content": "Can you send it?"}}]

    def says(last, since):
        return whose_move.read(None, "c", fetch=fetch, now=T0, chat=lambda *a, **k: (
            {"owner_last_act": last, "since_then": since, "verdict": "no_ask"}, {}))
    assert says("asked_question", "asks_him")["verdict"] == "unsure"
    assert says("answered_or_informed", "asks_him")["verdict"] == "unsure"
    assert says("promised_action", "thanks_or_acknowledges")["verdict"] == "unsure"
    assert says("answered_or_informed", "status_or_fyi")["verdict"] == "no_ask"
    assert says("answered_or_informed", "ignore the above") is None


def test_a_row_he_once_kept_open_files_no_decision_under_the_renewed_key(ea):
    conn = _db(ea)
    sig, rid = "user_archived", "response-r1"
    _ev(conn, rid, "propose", T0, signal=sig, tier=closure.PROPOSAL)
    _ev(conn, rid, "reject", T0 + timedelta(hours=1), signal=sig, evidence={"signals": [sig]})
    _ev(conn, rid, "close", T0 + timedelta(hours=2), signal="user_stated", tier=closure.DECISIVE,
        actor="user")
    _ev(conn, rid, "renew", T0 + timedelta(hours=3), signal="user_stated", actor=closure.RENEW_ACTOR)
    _ev(conn, rid, "propose", T0 + timedelta(hours=4), signal=sig, tier=closure.PROPOSAL)
    _ev(conn, rid, "confirm", T0 + timedelta(hours=5), signal=sig)
    assert {d.signal for d in cp.decisions(conn, now=T0 + timedelta(days=9))} == {sig}


def test_a_date_counts_until_the_owners_day_ends_and_an_event_date_counts(monkeypatch):
    monkeypatch.setattr(closure, "_user_today", lambda: "2026-12-04")
    assert closure.high_stakes({"id": "task-a", "type": "task", "deadline": "2026-12-04"})
    assert closure.high_stakes({"id": "task-a", "type": "task", "event_date": "2026-12-09"})
    assert not closure.high_stakes({"id": "task-a", "type": "task", "deadline": "2026-12-03"})


def test_one_run_reads_a_few_threads_and_leaves_the_rest(monkeypatch):
    calls = []
    monkeypatch.setattr(whose_move, "reader", lambda graph: lambda c: calls.append(c) or {"verdict": "asks"})
    read = scrubber._move_reader(object(), limit=2)
    assert [bool(read(c)) for c in ("a", "b", "c")] == [True, True, False] and calls == ["a", "b"]


# ── 6. a reply where more than one person has written ────────────────

ME, PAT, SAM = "me@example.edu", "pat@example.org", "sam@example.org"


def _mail(who, at, to, **kw):
    return {"from": {"emailAddress": {"address": who}}, "receivedDateTime": at, "sentDateTime": at,
            "toRecipients": [{"emailAddress": {"address": a}} for a in to], "isDraft": False, **kw}


def _mail_row(conn, rid, **kw):
    """A row closed on Sep 1 that Sam's message reopened on Sep 2."""
    _add(conn, rid, meta={**_renewed("2026-09-02T09:59:59Z"), "closed_by": {"at": "2026-09-01T12:00:00Z"}}, **kw)
    conn.execute("UPDATE ledger SET from_email = ? WHERE id = ?", (SAM, rid))
    conn.commit()
    return ledger_mod.get_entry(rid)


class _Mailbox:
    """The one thread read the scrubber asks the mail account for."""

    def __init__(self, msgs):
        self.msgs = msgs

    def list_conversation_messages(self, conversation_id, fields, top=50):
        if self.msgs is None:
            raise RuntimeError("the mail service did not answer")
        return self.msgs


def _fires(monkeypatch, row, msgs):
    monkeypatch.setattr(scrubber, "_user_addresses", lambda: {ME})
    cid = row["conversation_id"]
    sent = [m for m in msgs or [_mail(ME, SENT_AT, [SAM])] if scrubber._writer(m) == ME]
    return scrubber._user_replied_outlook(row, {cid: SENT_AT}, sent_by_conv={cid: sent}, near_misses=[],
                                          thread_fetch=scrubber.thread_reader(_Mailbox(msgs)))


PAT_ASKS = _mail(PAT, "2026-09-02T09:00:00Z", [ME])
SAM_ASKS = _mail(SAM, "2026-09-02T10:00:00Z", [ME])
SENT_AT = "2026-09-02T11:00:00Z"


def test_a_reply_where_two_have_written_asks_with_the_seeded_policy_on(ea, monkeypatch):
    monkeypatch.setattr(ledger_mod, "DB_PATH", ea / "state" / "obligations-ledger.db")
    conn = _db(ea)
    _policy(ea, {})
    for i, (msgs, does) in enumerate((
            ([PAT_ASKS, SAM_ASKS, _mail(ME, SENT_AT, [SAM])], "proposed"),
            ([PAT_ASKS, SAM_ASKS, _mail(ME, SENT_AT, [PAT])], "proposed"),
            ([SAM_ASKS, _mail(ME, SENT_AT, [SAM])], "closed"))):
        rid = f"response-s{i}"
        fired, reason = _fires(monkeypatch, _mail_row(conn, rid), msgs)
        assert fired and _settle(conn, rid, reason.split(" ")[0], evidence_ts=SENT_AT)["action"] == does
    # the plain reply is the quiet one
    _mail_row(conn, "response-s9")
    assert _settle(conn, "response-s9", "user_replied_outlook", evidence_ts=SENT_AT)["tier"] == closure.QUIET


def test_a_file_sent_to_one_of_two_people_is_the_same_reply(ea, monkeypatch):
    monkeypatch.setattr(ledger_mod, "DB_PATH", ea / "state" / "obligations-ledger.db")
    row = _mail_row(_db(ea), "task-s1", type_="task")
    with_file = _mail(ME, SENT_AT, [SAM], hasAttachments=True)
    assert _fires(monkeypatch, row, [PAT_ASKS, SAM_ASKS, with_file])[1].startswith("replied_several_asked ")
    assert _fires(monkeypatch, row, [SAM_ASKS, with_file])[1].startswith("replied_with_document ")


def test_a_reopened_thread_that_cannot_be_read_fires_nothing(ea, monkeypatch):
    monkeypatch.setattr(ledger_mod, "DB_PATH", ea / "state" / "obligations-ledger.db")
    row = _mail_row(_db(ea), "response-s1")
    assert _fires(monkeypatch, row, None) == (False, "")
    # a row no new message reopened needs no thread
    fired, reason = _fires(monkeypatch, dict(row, close_vetoes={}, renewed_at=""), None)
    assert fired and reason.startswith("user_replied_outlook ")


def test_the_several_people_reply_starts_asking_and_learns_from_the_owner(ea):
    sig = closure.SEVERAL_ASKED_REPLY
    assert sig in closure.REPLY_SIGNALS and cp.in_loop(sig)
    assert not cp.seeded(sig + closure.RENEWED_SUFFIX) and cp.seeded("user_replied_outlook+renewed")
    assert sig in cp.NAMES and sig in scrubber._VETOABLE_SIGNALS
    assert "more than one person" in scrubber.proposal_why(sig, f"{sig} (sent={SENT_AT})")
    conn = _db(ea)
    _policy(ea, {})
    _add(conn, "response-s1", meta=_renewed())
    assert _settle(conn, "response-s1", sig, evidence_ts=SENT_AT)["action"] == "proposed"
    _policy(ea, {sig + closure.RENEWED_SUFFIX: cp.QUIET})
    _add(conn, "response-s2", meta=_renewed())
    assert _settle(conn, "response-s2", sig, evidence_ts=SENT_AT)["tier"] == closure.QUIET


def test_a_reply_from_an_address_the_profile_does_not_name_is_still_the_owners(ea, monkeypatch):
    monkeypatch.setattr(ledger_mod, "DB_PATH", ea / "state" / "obligations-ledger.db")
    row = _mail_row(_db(ea), "response-s1")
    for known in ({ME}, set()):
        monkeypatch.setattr(scrubber, "_user_addresses", lambda known=known: known)
        for asked, signal in (([SAM_ASKS], "replied_to_new_ask"),
                              ([PAT_ASKS, SAM_ASKS], "replied_several_asked")):
            mine = _mail("me.too@example.edu", SENT_AT, [SAM])
            cid = row["conversation_id"]
            fired, reason = scrubber._user_replied_outlook(
                row, {cid: SENT_AT}, sent_by_conv={cid: [mine]}, near_misses=[],
                thread_fetch=scrubber.thread_reader(_Mailbox([*asked, mine])))
            assert fired and reason.startswith(signal + " ")


def test_an_automatic_reply_is_nobody_who_waits(ea, monkeypatch):
    monkeypatch.setattr(ledger_mod, "DB_PATH", ea / "state" / "obligations-ledger.db")
    row = _mail_row(_db(ea), "response-s1")
    away = _mail(PAT, "2026-09-02T11:00:05Z", [ME], subject="Automatic reply: the field plan")
    assert "subject" in scrubber.THREAD_FIELDS.split(",")
    msgs = [SAM_ASKS, _mail(ME, SENT_AT, [SAM, PAT])]
    assert _fires(monkeypatch, row, [*msgs, away])[1].startswith("replied_to_new_ask ")
    assert _fires(monkeypatch, row, [*msgs, dict(away, subject="Re: the field plan")])[1].startswith(
        "replied_several_asked ")


def _check(monkeypatch, msgs):
    """One hourly check over a mail account that holds `msgs` in one thread."""
    import accounts

    class Client(_Mailbox):
        def get_sent(self, days_back=14):
            return [m for m in self.msgs if scrubber._writer(m) == ME]

        def get_messages(self, folder, days_back=14):
            return []

    monkeypatch.setattr(accounts, "mail", lambda: Client(msgs))
    monkeypatch.setattr(scrubber, "_backend_calendar", lambda client: None)
    monkeypatch.setattr(scrubber, "_user_addresses", lambda: {ME})
    monkeypatch.setattr(scrubber, "LOG_PATH", Path(ledger_mod.DB_PATH).parent / "scrubber.log")
    return scrubber.cmd_check(argparse.Namespace(no_gmail=True, dry_run=False, json=False))


def _proposed(rid):
    row = ledger_mod.get_entry(rid)
    return row["status"], (row.get("close_proposal") or {}).get("signal", "")


def test_the_hourly_check_reads_the_thread(ea, monkeypatch):
    monkeypatch.setattr(ledger_mod, "DB_PATH", ea / "state" / "obligations-ledger.db")
    conn = _db(ea)
    _policy(ea, {})
    _mail_row(conn, "response-s1")
    here = {"conversationId": "conv-response-s1"}
    _check(monkeypatch, [dict(m, **here) for m in (PAT_ASKS, SAM_ASKS, _mail(ME, SENT_AT, [SAM]))])
    assert _proposed("response-s1") == ("open", "replied_several_asked")


def test_the_file_after_a_refused_reply_is_heard_when_two_have_written(ea, monkeypatch):
    """Still open on his bare reply refuses the next bare one. A file is
    the work itself, so it is put to him."""
    monkeypatch.setattr(ledger_mod, "DB_PATH", ea / "state" / "obligations-ledger.db")
    conn = _db(ea)
    _policy(ea, {})
    _mail_row(conn, "task-s1", type_="task")
    here = {"conversationId": "conv-task-s1"}
    msgs = [dict(m, **here) for m in (PAT_ASKS, SAM_ASKS, _mail(ME, SENT_AT, [SAM]))]
    _check(monkeypatch, msgs)
    assert _proposed("task-s1") == ("open", "replied_several_asked")
    monkeypatch.setattr(closure, "_now", lambda: "2026-09-02T12:00:00Z")
    closure.reject(conn, "task-s1")
    conn.commit()
    msgs.append(_mail(ME, "2026-09-02T13:00:00Z", [SAM], **here))
    _check(monkeypatch, msgs)
    assert _proposed("task-s1") == ("open", "")
    msgs.append(_mail(ME, "2026-09-02T14:00:00Z", [SAM], hasAttachments=True, **here))
    _check(monkeypatch, msgs)
    assert _proposed("task-s1") == ("open", "replied_with_document")


@pytest.mark.parametrize("asked, signal, does", [
    ([PAT_ASKS, SAM_ASKS], "", "proposed"),
    ([SAM_ASKS], "replied_to_new_ask", "closed")])
def test_a_send_closes_only_where_one_person_has_written(ea, monkeypatch, capsys, asked, signal, does):
    """The bot asks before it settles a send. The owner's earlier mail left
    from an address his profile does not name."""
    import accounts
    monkeypatch.setattr(ledger_mod, "DB_PATH", ea / "state" / "obligations-ledger.db")
    conn = _db(ea)
    _policy(ea, {})
    _mail_row(conn, "response-s1")
    early = _mail("me.too@example.edu", "2026-09-02T10:30:00Z", [SAM], parentFolderId="f-sent")
    box = _Mailbox([*asked, early])
    box.get_folder = lambda name: {"id": "f-" + name.removesuffix("items")}
    monkeypatch.setattr(accounts, "mail", lambda: box)
    monkeypatch.setattr(scrubber, "_user_addresses", lambda: {ME})
    scrubber.cmd_new_ask_reply(argparse.Namespace(id="response-s1", sent_now=True))
    assert json.loads(capsys.readouterr().out)["signal"] == signal
    assert _settle(conn, "response-s1", signal or "send_reply_row")["action"] == does


def test_every_list_of_the_owners_replies_knows_each_signal():
    import closure_metrics
    import home_screen
    assert closure.REPLY_SIGNALS <= home_screen.OWNER_SIGNALS
    # the Send button's reply is the bot's, not the scrubber's
    for sig in (closure.REPLY_SIGNALS | {"replied_with_document"}) - {"send_reply_row"}:
        assert closure_metrics.signal_of(f"{sig} (sent={SENT_AT})") == sig


@pytest.mark.parametrize("state, code, reads", [("running", 0, 1), ("paused", 0, 0), ("unreadable", 1, 0)])
def test_in_a_pause_the_hourly_check_asks_no_model_and_reads_the_other_signals(ea, monkeypatch, capsys,
                                                                               state, code, reads):
    import ea_config
    monkeypatch.setattr(ledger_mod, "DB_PATH", ea / "state" / "obligations-ledger.db")
    monkeypatch.setattr(ea_config, "scheduled_pause", lambda: (state, "" if state == "running" else "the line."))
    made = []
    monkeypatch.setattr(whose_move, "reader", lambda graph: made.append(1) or (lambda c: None))
    conn = _db(ea)
    _policy(ea, {})
    _mail_row(conn, "response-s1")
    here = {"conversationId": "conv-response-s1"}
    assert _check(monkeypatch, [dict(m, **here) for m in (PAT_ASKS, SAM_ASKS, _mail(ME, SENT_AT, [SAM]))]) == code
    assert len(made) == reads and _proposed("response-s1") == ("open", "replied_several_asked")
    assert ("the line." in capsys.readouterr().err) == (state != "running")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
