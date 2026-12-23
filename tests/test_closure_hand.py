"""The owner's hand on a closure signal, the counter for a watched signal,
and the one list of closes made without a card (preprocessor/
closure_policy.py: set_hand, progress; closure.unasked_closes and
`ledger.py unasked`).

Pinned here:
  1. A quiet hand makes a signal's every key close quietly now (never a
     high-stakes row), only in the owner's own file; an ask hand keeps a
     signal asking whatever its record says; `auto` gives it back.
  2. The nightly run ends a quiet hand when two of the last five since it
     was set were kept open, and says why.
  3. The adoption of the resident's copy keeps an ask hand and drops a
     quiet one.
  4. progress() counts what a signal still needs before it earns quiet,
     and its rate; the watched signal's move is told in the EA channel.
  5. Every close made without a card is listed, with whether it stands.
Made-up data only.
"""
from __future__ import annotations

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
import ledger as ledger_mod  # noqa: E402

T0 = datetime(2026, 9, 1, 12, 0, tzinfo=timezone.utc)
SIG = "llm:reconcile-elsewhere"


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
    monkeypatch.setattr(ledger_mod, "DB_PATH", d / "state" / "obligations-ledger.db")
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


def _add(conn, rid, *, type_="response_needed", deadline=None):
    born = "2026-08-01T12:00:00Z"
    conn.execute(
        "INSERT INTO ledger (id, type, status, description, conversation_id, date_identified, "
        "last_action, metadata, created_at, updated_at, deadline) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (rid, type_, "open", f"desc {rid}", f"conv-{rid}", born, "", "{}", born, born, deadline))
    conn.commit()


def _ev(conn, eid, kind, ts, *, signal="", tier="", actor="t", evidence=None, note=""):
    closure.record_event(conn, eid, kind, tier=tier, signal=signal, actor=actor,
                         evidence=evidence, ts=_iso(ts), note=note)


def _decide(conn, sig, n, *, reject_at=(), start=T0, prefix="response-q"):
    for i in range(n):
        eid = f"{prefix}{i}"
        at = start + timedelta(hours=i)
        _ev(conn, eid, "propose", at, signal=sig, tier=closure.PROPOSAL)
        _ev(conn, eid, "reject" if i in reject_at else "confirm", at + timedelta(minutes=1),
            signal=sig, tier=closure.PROPOSAL,
            evidence={"signals": [sig]} if i in reject_at else None)
    conn.commit()


def _policy(ea: Path, data: dict) -> None:
    data = {"version": 1, "signals": {}, **data}
    (ea / "state" / cp.POLICY_FILE).write_text(json.dumps(data))
    owner = cp.owner_path()
    owner.write_text(json.dumps(data))
    owner.chmod(0o600)
    cp.forget()


# ── 1. the hand ───────────────────────────────────────────────────────

def test_a_quiet_hand_makes_every_key_of_the_signal_quiet(ea):
    _policy(ea, {})
    assert cp.state(SIG) == "" and cp.state(SIG + "+task") == ""
    assert cp.set_hand(SIG, cp.QUIET) == {"signal": SIG, "hand": cp.QUIET}
    for key in (SIG, SIG + "+task", SIG + "+work", SIG + "+renewed"):
        assert cp.state(key) == cp.QUIET, key
    assert cp.state("llm:reconcile-duplicate") == ""            # another signal is untouched
    data = cp.load()
    assert data["hand"][SIG]["to"] == cp.QUIET
    change = data["changes"][-1]
    assert (change["signal"], change["from"], change["to"], change["hand"]) == (SIG, "", cp.QUIET, True)


def test_a_quiet_hand_closes_quietly_but_never_a_high_stakes_row(ea):
    conn = _db(ea)
    _add(conn, "response-a")
    _add(conn, "response-b", deadline="2999-01-01")
    _policy(ea, {})
    cp.set_hand(SIG, cp.QUIET)
    res = closure.propose_or_promote(conn, "response-a", signal=SIG, actor="reconcile",
                                     note="answered in another thread")
    assert (res["action"], res["tier"]) == ("closed", closure.QUIET)
    assert closure.propose_or_promote(conn, "response-b", signal=SIG, actor="reconcile",
                                      note="n")["action"] == "proposed"


def test_only_the_owner_sets_a_hand_and_only_his_file_closes_anything(ea, monkeypatch):
    _policy(ea, {})
    monkeypatch.setattr(cp, "_is_owner", lambda: False)
    cp.forget()
    assert cp.set_hand(SIG, cp.QUIET)["refused"] == cp.NOT_OWNER
    # a quiet hand written into the resident's copy shows, but closes nothing
    (ea / "state" / cp.POLICY_FILE).write_text(json.dumps(
        {"version": 1, "signals": {}, "hand": {SIG: {"to": "quiet", "at": "2026-09-01T00:00:00Z"}}}))
    cp.forget()
    assert cp.recorded(SIG) == cp.QUIET and cp.state(SIG) == ""


def test_an_ask_hand_keeps_an_earned_state_asking_and_auto_gives_it_back(ea):
    _policy(ea, {"signals": {"llm:reconcile": {"state": cp.PROMOTED, "since": "2026-09-01T00:00:00Z"}}})
    assert cp.state("llm:reconcile") == cp.PROMOTED
    cp.set_hand("llm:reconcile", cp.HAND_ASK)
    assert cp.state("llm:reconcile") == ""
    cp.set_hand("llm:reconcile", "auto")
    assert cp.state("llm:reconcile") == cp.PROMOTED
    assert "llm:reconcile" not in cp.load()["hand"]


def test_a_hand_names_only_a_signal_the_record_can_move(ea):
    _policy(ea, {})
    assert "refused" in cp.set_hand("user_stated", cp.QUIET)          # the owner's own word
    assert "refused" in cp.set_hand(SIG, "always")


# ── 2. the nightly run ends a quiet hand that fails ───────────────────

def test_two_kept_open_of_five_since_the_hand_end_it(ea, monkeypatch):
    monkeypatch.setattr(cp, "_post", lambda lines: True)
    told = []
    monkeypatch.setattr(cp, "_tell", lambda lines: told.extend(lines) or True)
    conn = _db(ea)
    _policy(ea, {"hand": {SIG: {"to": cp.QUIET, "at": _iso(T0 - timedelta(days=1))}}})
    _decide(conn, SIG, 5, reject_at=(1, 3))
    out = cp.update(now=T0 + timedelta(days=4))
    assert any(c["signal"] == SIG and c.get("hand") and c["to"] == "" for c in out["changes"])
    assert SIG not in cp.load()["hand"] and cp.state(SIG) == ""
    assert told and "asks you again" in told[-1]


def test_one_kept_open_keeps_a_quiet_hand(ea, monkeypatch):
    monkeypatch.setattr(cp, "_post", lambda lines: True)
    monkeypatch.setattr(cp, "_tell", lambda lines: True)
    conn = _db(ea)
    _policy(ea, {"hand": {SIG: {"to": cp.QUIET, "at": _iso(T0 - timedelta(days=1))}}})
    _decide(conn, SIG, 5, reject_at=(2,))
    cp.update(now=T0 + timedelta(days=4))
    assert cp.state(SIG) == cp.QUIET


# ── 3. the adoption ───────────────────────────────────────────────────

def test_the_adoption_keeps_an_ask_hand_and_drops_a_quiet_one():
    raw = {"version": 1, "signals": {},
           "hand": {SIG: {"to": "quiet", "at": "2026-09-01T00:00:00Z"},
                    "llm:reconcile": {"to": "ask", "at": "2026-09-01T00:00:00Z"},
                    "user_stated": {"to": "ask"}}}
    got = cp.bounded(raw, [], T0)
    assert got["hand"] == {"llm:reconcile": {"to": "ask", "at": "2026-09-01T00:00:00Z"}}


# ── 4. the counter, and the line to the owner ─────────────────────────

def test_progress_counts_what_a_signal_still_needs(ea):
    conn = _db(ea)
    now = T0 + timedelta(days=3)
    empty = cp.progress(SIG, cp.decisions(conn, now=now), now=now, data={})
    assert empty["keys"] == [{"key": SIG, "label": SIG, "state": "", "decisions": 0, "confirmed": 0,
                              "kept_open": 0, "needs": 10, "per_week": 0.0, "weeks": None}]
    assert "no date" in cp.render_progress(empty)
    _decide(conn, SIG, 4, reject_at=(1,))
    got = cp.progress(SIG, cp.decisions(conn, now=now), now=now, data={})["keys"][0]
    assert (got["decisions"], got["confirmed"], got["kept_open"], got["needs"]) == (4, 3, 1, 6)
    assert got["per_week"] == 1.0 and got["weeks"] == 6
    _decide(conn, SIG, 10, start=T0 + timedelta(hours=10), prefix="response-z")
    done = cp.progress(SIG, cp.decisions(conn, now=now), now=now, data={})["keys"][0]
    assert done["needs"] == 0 and "passes now" in cp.render_progress(
        {"signal": SIG, "words": "", "hand": "", "keys": [done]})


def test_progress_reads_each_kind_of_row_on_its_own(ea):
    conn = _db(ea)
    _decide(conn, SIG, 3, prefix="task-AbCdEfGhIjK")
    now = T0 + timedelta(days=3)
    keys = {k["key"]: k for k in cp.progress(SIG, cp.decisions(conn, now=now), now=now, data={})["keys"]}
    assert set(keys) == {SIG, SIG + "+task"}
    assert keys[SIG + "+task"]["confirmed"] == 3 and keys[SIG]["decisions"] == 0


def test_a_watched_signal_that_earns_quiet_is_told_in_the_ea_channel(ea, monkeypatch):
    posts = []
    monkeypatch.setattr(cp, "_post", lambda lines: True)
    import chat_notify
    monkeypatch.setattr(chat_notify, "post", lambda key, text, **kw: posts.append((key, text, kw)) or True)
    conn = _db(ea)
    _policy(ea, {})
    _decide(conn, SIG, 10, reject_at=(4,))
    _decide(conn, "llm:reconcile-duplicate", 10, reject_at=(4,), prefix="response-d")
    out = cp.update(now=T0 + timedelta(days=4))
    assert cp.state(SIG) == cp.QUIET and cp.state("llm:reconcile-duplicate") == cp.QUIET
    assert out["told"] == 1
    (key, text, kw), = posts
    assert key == "ea-assistant" and not kw.get("diagnostic")
    assert text.startswith(cp.name(SIG)) and "Not done" in text
    assert "—" not in text
    cp.update(now=T0 + timedelta(days=5))
    assert len(posts) == 1                                       # told once


def test_show_lists_the_hands(ea):
    _policy(ea, {})
    cp.set_hand(SIG, cp.QUIET)
    text = cp.render_show(cp.load())
    assert "Set by hand:" in text and f"{SIG}: closes quietly" in text


# ── 5. the one list of closes made without a card ─────────────────────

def test_every_close_made_without_a_card_is_listed_with_whether_it_stands(ea):
    conn = _db(ea)
    for rid in ("response-a", "response-b", "response-c", "response-d"):
        _add(conn, rid)
    _ev(conn, "response-a", "close", T0, signal=SIG, tier=closure.QUIET, note="answered there")
    _ev(conn, "response-b", "close", T0 + timedelta(hours=1), signal="user_archived",
        tier=closure.PROMOTED)
    _ev(conn, "response-b", "reopen", T0 + timedelta(hours=2), signal="user_archived", actor="owner")
    _ev(conn, "response-c", "close", T0 + timedelta(hours=3), signal="user_archived",
        tier=closure.PROMOTED)
    _ev(conn, "response-c", "renew", T0 + timedelta(hours=4), actor=closure.RENEW_ACTOR)
    _ev(conn, "response-d", "close", T0 + timedelta(hours=5), signal="user_archived",
        tier=closure.DECISIVE)                                    # his own act: not listed
    conn.execute("UPDATE ledger SET status='completed' WHERE id='response-a'")
    conn.commit()
    got = closure.unasked_closes(conn, since=_iso(T0 - timedelta(days=1)))
    assert [(r["id"], r["tier"], r["now"]) for r in got] == [
        ("response-c", "promoted", "new mail"), ("response-b", "promoted", "reopened"),
        ("response-a", "quiet", "closed")]
    assert got[-1]["why"] == "answered there"
    assert closure.unasked_closes(conn, since=_iso(T0 + timedelta(minutes=30)))[-1]["id"] == "response-b"


def test_the_ledger_verb_lists_them_with_the_undo(ea, capsys):
    conn = _db(ea)
    _add(conn, "response-a")
    _ev(conn, "response-a", "close", datetime.now(timezone.utc) - timedelta(days=1), signal=SIG,
        tier=closure.QUIET)
    conn.execute("UPDATE ledger SET status='completed' WHERE id='response-a'")
    conn.commit()
    sys.argv = ["ledger.py", "unasked", "--days", "7"]
    ledger_mod.main()
    out = json.loads(capsys.readouterr().out)
    assert (out["count"], out["standing"], out["undone"]) == (1, 1, 0)
    assert out["entries"][0]["id"] == "response-a" and out["entries"][0]["kind"] == SIG
    assert "--status open" in out["undo"]


def test_the_owners_notice_of_a_watched_signal_uses_plain_words():
    from plain_words import JARGON
    assert cp.WATCHED
    for sig in cp.WATCHED:
        for c in ({"signal": sig, "from": "", "to": cp.QUIET, "why": "nine of ten were confirmed"},
                  {"signal": sig, "from": cp.QUIET, "to": "", "why": ""}):
            line = cp._tell_line(c)
            assert line.startswith(cp.name(sig))
            assert not JARGON.search(line), line
            assert "llm:" not in line and "_" not in line, line
