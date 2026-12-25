"""Policy state leaves the resident's space (issue 380, part C).

Pinned here:
  1. The closure hill climb's file is the owner's (closure_policy.py): an
     owner process reads and writes <private_dir>/closure-policy.json and
     refreshes the resident's copy after each change; the first owner read
     adopts the resident's copy once, bounded to what the hill climb could
     have written from the owner's record; a later edit of the resident's
     copy changes nothing an owner process does; a resident process takes
     a demotion from its copy and never a promotion, and writes nothing.
  2. The policy switches (policy_switches.py): an owner process takes a
     switch as on only when the owner's copy allows it too; that copy is
     adopted once from the resident's files, by `adopt` and never by a
     read (the mail mediator's tools read it where they cannot write it);
     the resident's files can turn
     a switch off, never on; a copy that fails the checks turns every
     switch off; a resident process reads its own files; the owner's `set`
     and setup's answers write the owner's copy.

Every path is in a scratch tree, every clock is pinned.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))
sys.path.insert(1, str(ROOT / "scripts" / "install"))
sys.path.insert(2, str(ROOT))

import closure  # noqa: E402
import closure_policy as cp  # noqa: E402
import ea_config  # noqa: E402
import ledger as ledger_mod  # noqa: E402
import policy_switches as ps  # noqa: E402
import sentinel  # noqa: E402

T0 = datetime(2026, 9, 1, 12, 0, tzinfo=timezone.utc)
SIG = "llm:reconcile"


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
def tree(tmp_path, monkeypatch):
    """A scratch EA tree and private dir; no process is the owner's until
    a test says so."""
    ea = tmp_path / "ea"
    (ea / "state").mkdir(parents=True)
    (ea / "config").mkdir()
    priv = tmp_path / "priv"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_DIR", str(ea))
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setattr(ea_config, "CONFIG_FILE", ea / "config" / "ea-config.json")
    monkeypatch.setattr(cp, "_is_owner", lambda: False)
    monkeypatch.setattr(ps, "_is_owner", lambda: False)
    monkeypatch.setattr(cp, "_WARNED", set())
    monkeypatch.setattr(ps, "_WARNED", set())
    cp.forget()
    yield {"ea": ea, "priv": priv}
    cp.forget()


def _as_owner(monkeypatch, *mods) -> None:
    for m in mods or (cp, ps):
        monkeypatch.setattr(m, "_is_owner", lambda: True)
    cp.forget()


def _as_resident(monkeypatch) -> None:
    monkeypatch.setattr(cp, "_is_owner", lambda: False)
    monkeypatch.setattr(ps, "_is_owner", lambda: False)
    cp.forget()


# ── 1. the closure hill climb's file ──────────────────────────────────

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


def _add(conn, rid, *, type_="task"):
    born = "2026-08-01T12:00:00Z"
    conn.execute(
        "INSERT INTO ledger (id, type, status, description, conversation_id, date_identified, "
        "last_action, metadata, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (rid, type_, "open", f"desc {rid}", "", born, "", "{}", born, born))


def _confirms(conn, sig, n, *, start):
    """n proposals of `sig` on fresh rows, each confirmed a minute later."""
    for i in range(n):
        eid = f"response-{sig.replace(':', '-')}-{i}"
        at = start + timedelta(hours=i)
        closure.record_event(conn, eid, "propose", tier=closure.PROPOSAL, signal=sig,
                             actor="reconcile", ts=_iso(at))
        closure.record_event(conn, eid, "confirm", tier=closure.PROPOSAL, signal=sig,
                             actor="owner", ts=_iso(at + timedelta(minutes=1)))
    conn.commit()


def _mirror(ea: Path, data: dict) -> Path:
    p = ea / "state" / cp.POLICY_FILE
    p.write_text(json.dumps(data))
    cp.forget()
    return p


def _owner_file(tree) -> dict:
    p = tree["priv"] / cp.POLICY_FILE
    assert p.stat().st_mode & 0o777 == 0o600
    return json.loads(p.read_text())


def test_a_forged_promotion_is_not_adopted_and_a_later_edit_changes_nothing(tree, monkeypatch):
    """The resident's copy says a model signal closes at once, with no
    owner's record behind it: the adoption drops the promotion and says
    why, and the owner's file, once it exists, is all an owner process
    reads, whatever the copy says next."""
    conn = _db(tree["ea"])
    _add(conn, "response-t1")
    conn.commit()
    _mirror(tree["ea"], {"signals": {SIG: {"state": cp.PROMOTED, "since": _iso(T0 - timedelta(days=1)),
                                           "numbers": {"proposing": {"n": 99, "right": 99}}}}})
    _as_owner(monkeypatch, cp)
    data = cp.adopt(now=T0)
    rec = data["signals"][SIG]
    assert rec["state"] == "" and rec["why"] == "the owner's record does not hold this promotion"
    assert rec["numbers"]["proposing"]["n"] == 0  # the record's numbers, not the file's
    (change,) = data["changes"]
    assert (change["from"], change["to"], change["posted"]) == (cp.PROMOTED, "", False)
    assert _owner_file(tree)["signals"][SIG]["state"] == ""
    # The resident writes its copy again: an owner process reads its own file.
    _mirror(tree["ea"], {"signals": {SIG: {"state": cp.PROMOTED, "since": _iso(T0)}}})
    assert cp.state(SIG) == "" and cp.load()["signals"][SIG]["state"] == ""
    out = closure.propose_or_promote(conn, "response-t1", signal=SIG, actor="reconcile", note="looks done")
    assert out["action"] == "proposed"


def test_a_promotion_the_owners_record_earned_is_adopted(tree, monkeypatch):
    """Sixteen confirmed proposals before the promotion's time: the climb
    could have written it, so it stands, and an owner process closes at
    once on it. A resident process reading the same copy does not."""
    conn = _db(tree["ea"])
    _confirms(conn, SIG, 16, start=T0 - timedelta(days=5))
    _add(conn, "response-t1")
    conn.commit()
    since = _iso(T0 - timedelta(days=1))
    _mirror(tree["ea"], {"signals": {SIG: {"state": cp.PROMOTED, "since": since, "why": "earned"}}})
    _as_owner(monkeypatch, cp)
    data = cp.adopt(now=T0)
    assert data["signals"][SIG]["state"] == cp.PROMOTED and data["signals"][SIG]["since"] == since
    assert data["changes"] == [] and data["adopted_at"] == _iso(T0)
    cp.forget()
    assert cp.state(SIG) == cp.PROMOTED
    _as_resident(monkeypatch)
    assert cp.recorded(SIG) == cp.PROMOTED and cp.state(SIG) == ""


def test_the_adoption_keeps_only_what_the_climb_could_have_written(tree, monkeypatch):
    """A promotion made before the record earned it, a time after now, a
    freeze that would hold a promotion, forged history and long text: each
    is bounded."""
    conn = _db(tree["ea"])
    _confirms(conn, SIG, 16, start=T0 - timedelta(days=5))
    _confirms(conn, "llm:open-claims-audit", 16, start=T0 - timedelta(days=5))
    future = _iso(T0 + timedelta(days=30))
    _mirror(tree["ea"], {
        "frozen": True,
        "updated_at": future,
        "renewals_repaired": _iso(T0 - timedelta(days=9)),
        "signals": {
            # promoted before any of its proposals: not earned then
            SIG: {"state": cp.PROMOTED, "since": _iso(T0 - timedelta(days=10))},
            # promoted after its record, "since" in the future: now
            "llm:open-claims-audit": {"state": cp.PROMOTED, "since": future, "why": "x " * 400},
            "user_stated": {"state": cp.DEMOTED},  # never in the loop: dropped
        },
        "changes": [{"at": _iso(T0 - timedelta(days=2)), "signal": SIG, "from": "",
                     "to": cp.PROMOTED, "why": "old", "posted": False},
                    {"at": _iso(T0), "signal": "user_stated", "from": "", "to": cp.PROMOTED},
                    {"at": future, "signal": SIG, "from": "", "to": cp.DEMOTED},
                    "not a change"],
    })
    _as_owner(monkeypatch, cp)
    data = cp.adopt(now=T0)
    assert set(data["signals"]) == {SIG, "llm:open-claims-audit"}
    assert data["signals"][SIG]["state"] == ""
    audit = data["signals"]["llm:open-claims-audit"]
    # its record earned it by now, but the adoption made no promotion of its own
    assert audit["state"] == "" and audit["since"] == _iso(T0)
    assert data["frozen"] is True  # no promotion stands, so the freeze holds nothing open
    assert data["updated_at"] == "" and data["renewals_repaired"] == _iso(T0 - timedelta(days=9))
    told = [c for c in data["changes"] if c["posted"]]
    assert told == [{"at": _iso(T0 - timedelta(days=2)), "signal": SIG, "from": "",
                     "to": cp.PROMOTED, "why": "old", "posted": True}]
    assert {c["signal"] for c in data["changes"] if not c["posted"]} == {SIG, "llm:open-claims-audit"}
    # A promotion the record earned keeps its freeze off: a freeze would hold
    # it past every reopen.
    (tree["priv"] / cp.POLICY_FILE).unlink()
    _mirror(tree["ea"], {"frozen": True, "signals": {
        SIG: {"state": cp.PROMOTED, "since": _iso(T0 - timedelta(hours=1)), "why": "y " * 400}}})
    data = cp.adopt(now=T0)
    assert data["signals"][SIG]["state"] == cp.PROMOTED and data["frozen"] is False
    assert len(data["signals"][SIG]["why"]) <= 300


def test_the_adoption_moves_only_toward_proposing(tree, monkeypatch):
    """The record read as the nightly run reads it: a reopened promoted
    close takes the promotion back at adoption (to quiet: 16 of 17 right);
    a demoted signal stays demoted, though its record would let it close
    at once again."""
    conn = _db(tree["ea"])
    _confirms(conn, SIG, 16, start=T0 - timedelta(days=6))
    since = _iso(T0 - timedelta(days=4))
    at = T0 - timedelta(days=3)
    closure.record_event(conn, "response-p1", "close", tier=cp.PROMOTED, signal=SIG, actor="reconcile",
                         ts=_iso(at))
    closure.record_event(conn, "response-p1", "reopen", signal=SIG, actor="cli:owner",
                         ts=_iso(at + timedelta(hours=1)))
    for i in range(16):
        closure.record_event(conn, f"response-a{i}", "close", tier=closure.DECISIVE, signal="user_archived",
                             actor="ledger_sync", ts=_iso(T0 - timedelta(days=20, hours=-i)))
    conn.commit()
    _mirror(tree["ea"], {"signals": {SIG: {"state": cp.PROMOTED, "since": since},
                                     "user_archived": {"state": cp.DEMOTED,
                                                       "since": _iso(T0 - timedelta(days=30))}}})
    _as_owner(monkeypatch, cp)
    data = cp.adopt(now=T0)
    assert data["signals"][SIG]["state"] == cp.QUIET
    assert "reopened" in data["signals"][SIG]["why"]
    assert data["signals"]["user_archived"]["state"] == cp.DEMOTED


def test_a_resident_process_takes_a_demotion_from_its_copy_and_writes_nothing(tree):
    """The resident's copy can only make a resident process more careful:
    a demoted signal proposes there, a promoted one proposes too, and the
    hill climb's writes are the owner's."""
    conn = _db(tree["ea"])
    _add(conn, "response-a", type_="response_needed")
    _add(conn, "response-t1")
    conn.commit()
    p = _mirror(tree["ea"], {"signals": {"user_replied_outlook": {"state": cp.DEMOTED},
                                         "calendar_event_match": {"state": cp.PROMOTED}}})
    before = p.read_text()
    res = closure.settle(conn, "response-a", signal="user_replied_outlook", actor="ledger_sync",
                         note="replied")
    assert res["action"] == "proposed"
    res = closure.settle(conn, "response-t1", signal="calendar_event_match", actor="closure_scrubber",
                         note="on the calendar")
    assert res["action"] == "proposed"
    assert cp.freeze() == {"refused": cp.NOT_OWNER} and cp.reset() == {"refused": cp.NOT_OWNER}
    assert cp.update(now=T0) == {"skipped": cp.NOT_OWNER}
    assert cp.demote_now("calendar_event_match", cp.PROMOTED) is False
    assert p.read_text() == before and not (tree["priv"] / cp.POLICY_FILE).exists()
    assert cp.main(["freeze"]) == 1


def test_an_owner_write_refreshes_the_resident_copy(tree, monkeypatch):
    _db(tree["ea"]).close()
    _as_owner(monkeypatch, cp)
    assert cp.freeze() == {"frozen": True}
    owner = _owner_file(tree)
    assert owner["frozen"] is True
    assert json.loads((tree["ea"] / "state" / cp.POLICY_FILE).read_text()) == owner
    # a dry run with no owner's file yet writes nothing
    (tree["priv"] / cp.POLICY_FILE).unlink()
    assert cp.update(dry_run=True, now=T0)["decisions"] == 0
    assert not (tree["priv"] / cp.POLICY_FILE).exists()


def test_an_owner_file_that_fails_the_checks_promotes_nothing(tree, monkeypatch, capsys):
    _db(tree["ea"]).close()
    _mirror(tree["ea"], {"signals": {SIG: {"state": cp.PROMOTED}}})
    f = tree["priv"] / cp.POLICY_FILE
    f.write_text(json.dumps({"signals": {SIG: {"state": cp.PROMOTED, "since": _iso(T0)}}}))
    f.chmod(0o666)
    _as_owner(monkeypatch, cp)
    assert cp.load() == {} and cp.state(SIG) == ""
    assert "refused, so nothing is promoted" in capsys.readouterr().err
    f.chmod(0o600)
    f.write_text("{not json")
    cp.forget()
    assert cp.load() == {} and cp.state(SIG) == "" and f.read_text() == "{not json"


# ── 2. the policy switches ────────────────────────────────────────────

def _config(tree, **kw) -> None:
    (tree["ea"] / "config" / "ea-config.json").write_text(json.dumps(kw))


def _applied() -> dict:
    return {"drafting": ea_config.profile_features()["drafting"],
            "guestless_events": ea_config.guestless_events_enabled(),
            "closure_hill_climb": ea_config.closure_hill_climb_enabled(),
            "admissions_filter": ea_config.admissions_filter_enabled()}


def test_adopt_copies_every_switch_and_the_resident_can_only_turn_one_off(
        tree, monkeypatch):
    _config(tree, guestless_events={"enabled": False}, admissions_filter={"enabled": True})
    _as_owner(monkeypatch, ps)
    first = {"drafting": True, "guestless_events": False, "closure_hill_climb": True,
             "admissions_filter": True}
    # A read gives what adopt would write, and writes nothing.
    assert _applied() == first and not ps.path().exists()
    assert ps.adopt() == {"written": True, "why": "copied from the assistant's copy: " + ", ".join(ps.SWITCHES)}
    assert ps.adopt() == {"written": False, "why": "the copy names every switch"}
    assert _applied() == first
    doc = json.loads(ps.path().read_text())
    assert doc["switches"] == first and set(doc["adopted"]) == set(ps.SWITCHES)
    assert ps.path().stat().st_mode & 0o777 == 0o600
    # The resident turns everything on: nothing opens past the owner's copy.
    _config(tree, guestless_events={"enabled": True}, admissions_filter={"enabled": True},
            drafting=True)
    assert _applied() == first
    # The resident turns everything off: that holds.
    _config(tree, drafting=False, guestless_events={"enabled": False},
            closure={"hill_climb": False}, admissions_filter={"enabled": False})
    assert not any(_applied().values())
    assert json.loads(ps.path().read_text())["switches"] == first


def _no_write(monkeypatch) -> list:
    """policy.json as the mail mediator's tools have it: every write is
    refused. The list takes each try."""
    tried = []

    def refuse(path, fn, **kw):
        tried.append(str(path))
        raise OSError(30, "Read-only file system", str(path))
    monkeypatch.setattr(ps._owner_trust, "update_owner_file", refuse)
    return tried


def test_a_read_never_writes_where_the_file_is_read_only(tree, monkeypatch, capsys):
    """In a child of the mail mediator policy.json cannot be written. A
    read there tries no write, takes each switch the copy names from the
    copy and each one it lacks from the resident's copy, and warns of
    nothing."""
    _config(tree, guestless_events={"enabled": True}, admissions_filter={"enabled": True},
            closure={"hill_climb": False})
    _as_owner(monkeypatch, ps)
    tried = _no_write(monkeypatch)
    # No copy at all: the resident's values, the ones adopt would write.
    assert _applied() == {"drafting": True, "guestless_events": True, "closure_hill_climb": False,
                          "admissions_filter": True}
    assert ps.unadopted() == list(ps.SWITCHES)
    # A copy from before two of the switches existed.
    text = json.dumps({"version": 1, "switches": {"drafting": True, "guestless_events": False}})
    ps.path().write_text(text)
    ps.path().chmod(0o600)
    assert ps.unadopted() == ["closure_hill_climb", "admissions_filter"]
    # Beside a copy of the owner's, the resident's file decides nothing:
    # a switch the copy does not name is off, though the resident's file
    # says on, until adopt names it.
    assert ps.owner_copy() == {"drafting": True, "guestless_events": False,
                               "closure_hill_climb": False, "admissions_filter": False}
    assert _applied() == {"drafting": True, "guestless_events": False, "closure_hill_climb": False,
                          "admissions_filter": False}
    assert ps.allows("admissions_filter") is False and ps.allows("guestless_events") is False
    _config(tree, guestless_events={"enabled": True}, admissions_filter={"enabled": True},
            closure={"hill_climb": True})
    assert ps.allows("closure_hill_climb") is False and ps.allows("admissions_filter") is False
    assert ps.owner_paused() is False
    rep = ps.report()
    assert rep["unadopted"] == ["closure_hill_climb", "admissions_filter"] and not rep["refused"]
    assert "Not in your copy yet: closure_hill_climb, admissions_filter. They count as off" in ps.render(rep)
    assert rep["switches"]["admissions_filter"]["applied"] is False
    assert ps.main(["show"]) == 0
    assert tried == [] and ps.path().read_text() == text
    assert sorted(x.name for x in tree["priv"].iterdir()) == ["policy.json"]
    assert "reads as off" not in capsys.readouterr().err
    # adopt, where the file cannot be written, says so and raises nothing.
    out = ps.adopt()
    assert out["written"] is False and "Read-only file system" in out["why"] and len(tried) == 1
    assert ps.main(["adopt", "--quiet"]) == 0 and capsys.readouterr().out == ""


def test_adopt_fills_only_the_switches_the_copy_lacks(tree, monkeypatch, capsys):
    _config(tree, guestless_events={"enabled": True}, admissions_filter={"enabled": True})
    assert ps.adopt() == {"written": False, "why": "not the owner's process"}
    assert not ps.path().exists()
    _as_owner(monkeypatch, ps)
    ps.path().write_text(json.dumps({"version": 1, "switches": {"drafting": False, "guestless_events": False},
                                     "paused": True}))
    ps.path().chmod(0o600)
    assert ps.main(["adopt"]) == 0
    assert "your copy was written (copied from the assistant's copy: closure_hill_climb, admissions_filter)" \
        in capsys.readouterr().out
    doc = json.loads(ps.path().read_text())
    assert doc["switches"] == {"drafting": False, "guestless_events": False, "closure_hill_climb": True,
                               "admissions_filter": True}
    assert set(doc["adopted"]) == {"closure_hill_climb", "admissions_filter"} and doc["paused"] is True
    assert ps.unadopted() == [] and "Not in your copy yet" not in ps.render(ps.report())
    # From here the resident's file opens nothing more.
    _config(tree, drafting=True, guestless_events={"enabled": True}, admissions_filter={"enabled": True})
    assert _applied() == doc["switches"]
    # A copy that cannot be used is not written over.
    ps.path().write_text("[1, 2]")
    out = ps.adopt()
    assert out["written"] is False and ps.path().read_text() == "[1, 2]"


def test_every_scheduled_run_adopts_as_it_starts_and_a_paused_one_too():
    """The run adopts before each way it ends early: the resident's pause
    (ea_enabled in a file the assistant writes), the owner's pause and a
    lane's hour gate. So no value the assistant writes keeps a switch out
    of the owner's copy."""
    src = (ROOT / "run-agent.sh").read_text()
    call = 'policy_switches.py" adopt --quiet'
    assert src.count(call) == 1
    at = src.index(call)
    assert at < src.index("# Step 1: Run preprocessor")
    early = [m.start() for m in re.finditer(r"^\s*exit 0\b", src, re.M)]
    assert early and at < early[0], "a run that ends early must have adopted first"
    for gate in ('PAUSE="$(', 'AGENT="${1:?Usage'):
        assert at < src.index(gate), gate


def test_a_paused_run_still_adopts(tree, monkeypatch, tmp_path):
    """The head of run-agent.sh up to its pause checks, run for real with
    the resident's pause set: it ends as paused, and the adopt call ran
    first. A made-up python3 stands in and records each call."""
    src = (ROOT / "run-agent.sh").read_text()
    head = src[src.index("# The owner's own copy of the policy switches"):src.index("# The pause, the one in")]
    head += _gate_text("run-agent.sh")
    calls, fake = tmp_path / "calls", tmp_path / "python3"
    fake.write_text(f'#!/bin/bash\necho "$@" >> "{calls}"\ncase "$2" in '
                    'pause) echo "paused EA paused (ea_enabled=false in ea-config.json). Skipping."; exit 1 ;; esac\n')
    fake.chmod(0o755)
    script = (f'set -euo pipefail\nEA_DIR="{tree["ea"]}"\nSCRIPT_DIR="{ROOT}"\nPYTHON3="{fake}"\n'
              f'LOG_DIR="{tmp_path}"\n{head}\necho went-on\n')
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "EA paused (ea_enabled=false" in r.stdout and "went-on" not in r.stdout, r
    ran = calls.read_text().splitlines()
    assert ran[0] == f"{ROOT}/preprocessor/policy_switches.py adopt --quiet", ran


def test_a_resident_process_reads_its_own_files_and_a_named_file_is_read_as_written(
        tree, monkeypatch):
    _config(tree, guestless_events={"enabled": True}, admissions_filter={"enabled": True})
    assert _applied() == dict.fromkeys(ps.SWITCHES, True)
    assert not ps.path().exists()
    _as_owner(monkeypatch, ps)
    ps.path().write_text(json.dumps({"switches": dict.fromkeys(ps.SWITCHES, False)}))
    ps.path().chmod(0o600)
    assert not any(_applied().values())
    cfg = tree["ea"] / "config" / "ea-config.json"
    assert ea_config.guestless_events_enabled(cfg) and ea_config.closure_hill_climb_enabled(cfg)
    assert ea_config.admissions_filter_enabled(cfg)
    assert ea_config.profile_features(config_path=cfg)["drafting"]


def test_a_copy_that_fails_the_checks_turns_every_switch_off(tree, monkeypatch, capsys):
    _config(tree, admissions_filter={"enabled": True})
    _as_owner(monkeypatch, ps)
    ps.path().write_text(json.dumps({"switches": dict.fromkeys(ps.SWITCHES, True)}))
    ps.path().chmod(0o666)
    assert not any(_applied().values())
    assert "every policy switch reads as off" in capsys.readouterr().err
    ps.path().chmod(0o600)
    ps.path().write_text("[1, 2]")
    assert not any(_applied().values()) and ps.path().read_text() == "[1, 2]"
    # A value that is not true or false reads as off; the rest stand.
    ps.path().write_text(json.dumps({"switches": {**dict.fromkeys(ps.SWITCHES, True),
                                                  "drafting": "yes"}}))
    assert _applied() == {**dict.fromkeys(ps.SWITCHES, True), "drafting": False}


def test_the_owner_turns_a_switch_on_and_off(tree, monkeypatch, capsys):
    _config(tree, guestless_events={"enabled": False})
    assert ps.main(["set", "guestless_events", "on"]) == 1
    assert "Nothing changed" in capsys.readouterr().out and not ps.path().exists()
    _as_owner(monkeypatch, ps)
    assert ps.main(["set", "guestless_events", "on"]) == 0
    assert json.loads(capsys.readouterr().out) == {"owner": True, "resident_opened": True,
                                                   "switch": "guestless_events"}
    assert json.loads((tree["ea"] / "config" / "ea-config.json").read_text())[
        "guestless_events"] == {"enabled": True}
    assert ea_config.guestless_events_enabled()
    assert ps.set_switch("closure_hill_climb", True) == {
        "owner": True, "resident_opened": True, "switch": "closure_hill_climb"}
    assert ea_config.closure_hill_climb_enabled()
    # Off writes both copies: the assistant's own notes (the install
    # overlay reads its copy) then say what applies.
    assert ps.set_switch("guestless_events", False) == {"owner": False, "resident_closed": True,
                                                        "switch": "guestless_events"}
    assert not ea_config.guestless_events_enabled()
    assert json.loads((tree["ea"] / "config" / "ea-config.json").read_text())[
        "guestless_events"] == {"enabled": False}
    rep = ps.report()
    assert rep["switches"]["guestless_events"] == {"owner": False, "resident": False,
                                                   "applied": False}
    assert ps.main(["show"]) == 0
    assert "guestless_events: off (yours off, assistant's off in ea-config.json)" in \
        capsys.readouterr().out
    # the resident turning its copy back on opens nothing
    _config(tree, guestless_events={"enabled": True}, closure={"hill_climb": True})
    assert not ea_config.guestless_events_enabled()
    assert ps.report()["switches"]["guestless_events"] == {"owner": False, "resident": True,
                                                           "applied": False}
    # a resident file that does not parse is left as it is, and the owner is told
    (tree["ea"] / "config" / "ea-config.json").write_text("{broken")
    assert ps.set_switch("admissions_filter", True) == {
        "owner": True, "resident_opened": False, "switch": "admissions_filter"}
    assert (tree["ea"] / "config" / "ea-config.json").read_text() == "{broken"


def test_setup_records_an_answer_that_turns_a_switch_on(tree, monkeypatch):
    """Setup writes the resident's files as before; a switch its answer
    turns on is allowed in the owner's copy too, when setup runs as the
    owner. Anywhere else the first owner read copies the answer."""
    import user_init
    monkeypatch.setattr(user_init, "CONFIG_DIR", tree["ea"] / "config")
    _config(tree, profile="reviewer", profile_version=2, drafting=False)
    values = {"profile": "reviewer", "drafting": True, "reports": "weekdays"}
    user_init.write_profile(values, {})
    assert not ps.path().exists()
    _as_owner(monkeypatch, ps)
    ps.path().write_text(json.dumps({"switches": {**dict.fromkeys(ps.SWITCHES, True),
                                                  "drafting": False}}))
    ps.path().chmod(0o600)
    assert ea_config.profile_features()["drafting"] is False
    user_init.write_profile(values, {})
    assert json.loads(ps.path().read_text())["switches"]["drafting"] is True
    assert ea_config.profile_features()["drafting"] is True
    # an answer that turns a switch off writes only the resident's file
    user_init.write_profile({**values, "drafting": False}, {})
    assert json.loads(ps.path().read_text())["switches"]["drafting"] is True
    assert ea_config.profile_features()["drafting"] is False


# ── 3. the owner's pause ──────────────────────────────────────────────

def test_the_owners_pause_is_one_the_resident_cannot_lift(tree, monkeypatch, capsys):
    """`ea_enabled` is in the resident's file, so the resident could lift a
    pause set there. The owner's own pause sits in his copy: an owner
    process reads the assistant as paused whatever ea-config.json says,
    and only his `resume` lifts it."""
    _config(tree, ea_enabled=True)
    assert ps.main(["pause"]) == 1 and "Nothing changed" in capsys.readouterr().out
    assert ea_config.is_ea_enabled() and not ps.owner_paused()
    _as_owner(monkeypatch, ps)
    # an install that never paused reads as before, and nothing is written
    assert ea_config.is_ea_enabled() and not ps.path().exists()
    assert ps.main(["pause"]) == 0
    assert json.loads(capsys.readouterr().out) == {"paused": True}
    assert ps.owner_paused() and not ea_config.is_ea_enabled()
    # the resident's file says enabled, and writing it again changes nothing
    assert json.loads((tree["ea"] / "config" / "ea-config.json").read_text())["ea_enabled"] is True
    _config(tree, ea_enabled=True)
    assert not ea_config.is_ea_enabled()
    assert ps.main(["show"]) == 0 and "Paused by you" in capsys.readouterr().out
    # a resident process reads its own file, as before
    _as_resident(monkeypatch)
    assert ea_config.is_ea_enabled()
    # a named file is read as written
    _as_owner(monkeypatch, ps)
    assert ea_config.is_ea_enabled(tree["ea"] / "config" / "ea-config.json")
    # the pause leaves the switches as they were
    assert set(json.loads(ps.path().read_text())["switches"]) == set(ps.SWITCHES)
    # resume lifts his pause and the one in ea-config.json
    _config(tree, ea_enabled=False)
    assert ps.main(["resume"]) == 0
    assert json.loads(capsys.readouterr().out) == {"paused": False, "resident_opened": True}
    assert not ps.owner_paused() and ea_config.is_ea_enabled()
    assert "paused" not in json.loads(ps.path().read_text())


def test_a_pause_in_the_residents_file_still_pauses(tree, monkeypatch, capsys):
    _config(tree, ea_enabled=False)
    assert not ea_config.is_ea_enabled()
    _as_owner(monkeypatch, ps)
    assert not ea_config.is_ea_enabled() and not ps.owner_paused()
    assert ps.main(["show"]) == 0
    assert "Paused in the assistant's copy" in capsys.readouterr().out


def test_the_paused_line_in_chat_names_the_pause_that_holds(tree, monkeypatch):
    """A message that arrives while the assistant is paused gets one line.
    Under the owner's own pause it names his `resume` command and does not
    tell him to edit ea-config.json, which resumes nothing there; under the
    file's pause it names the setting, and `resume`, which lifts it too."""
    sys.path.insert(0, str(ROOT / "tests"))
    import bot_source
    from plain_words import JARGON
    bot_source.bind_private_state()
    from preprocessor.chatbot import turn_gate
    mine, files = turn_gate._paused_text(True), turn_gate._paused_text(False)
    assert "paused by you" in mine and "`python3 preprocessor/policy_switches.py resume`" in mine
    assert "ea-config.json" not in mine and "ea_enabled" not in mine
    assert "`ea_enabled: false` in ea-config.json" in files and "Set `ea_enabled: true` to resume" in files
    assert "`python3 preprocessor/policy_switches.py resume`" in files
    # the command's path starts at the checkout, so each line names the folder to run it in
    assert "resume` as yourself in Tacitus's folder" in mine and "resume` as yourself in Tacitus's folder." in files
    for text in (mine, files):
        assert text.startswith(":double_vertical_bar: ") and "Background maintenance continues." in text
        assert not JARGON.search(text) and "\u2014" not in text
    # the read that picks the line is the owner's pause, and one that fails picks the file's line
    gate = (ROOT / "preprocessor" / "chatbot" / "turn_gate.py").read_text()
    assert "text=_paused_text(_owner_paused())" in gate
    from preprocessor import policy_switches as live
    monkeypatch.setattr(live, "owner_paused", lambda: True)
    assert turn_gate._owner_paused() is True
    monkeypatch.setattr(live, "owner_paused", lambda: 1 / 0)
    assert turn_gate._owner_paused() is False
    # the command the line names is the one that lifts either pause
    _config(tree, ea_enabled=False)
    _as_owner(monkeypatch, ps)
    assert ps.main(["pause"]) == 0 and ps.owner_paused()
    assert ps.main(turn_gate.RESUME_COMMAND.split()[2:]) == 0
    assert not ps.owner_paused() and ea_config.is_ea_enabled()


def _gate_runs_a_turn(monkeypatch, tree) -> bool:
    """One chat message through the real gate, with the pause read from the
    real files of the scratch tree. True when the turn goes on to a model;
    else the message got one line."""
    sys.path.insert(0, str(ROOT / "tests"))
    import bot_source
    bot_source.bind_private_state()
    from preprocessor import ea_config as live_config
    from preprocessor.chatbot import turn_gate
    monkeypatch.setattr(live_config, "CONFIG_FILE", tree["ea"] / "config" / "ea-config.json")
    posts = []

    class Front:
        def react(self, *a, **kw):
            return True

        def post(self, **kw):
            posts.append(kw["text"])
    for name, value in {"FRONTEND": Front(), "_purge_stale_bodies": lambda: None,
                        "_thread_busy": lambda *a: False, "_handle_bot_command": lambda *a, **kw: False,
                        "_swap_reaction": lambda *a: None}.items():
        monkeypatch.setattr(turn_gate, name, value)

    class ToTheModel(BaseException):
        pass

    def goes_on(*a, **kw):
        raise ToTheModel
    monkeypatch.setattr(turn_gate, "_quick_answer", goes_on)
    try:
        turn_gate._turn_gate(channel="C", thread_ts="1.1", msg_ts="1.1", user_msg="What is on today?",
                             user_id="U", is_thread_reply=False, session_key="", draining=False)
    except ToTheModel:
        assert not posts
        return True
    assert len(posts) == 1
    return False


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a file of any mode")
def test_a_pause_that_cannot_be_read_starts_no_chat_turn(tree, monkeypatch):
    """The owner's pause and the one in ea-config.json, each through its
    real file: a file that is damaged or that fails the checks is no
    permission to run. A file that is not there is no pause."""
    _as_owner(monkeypatch, ps)
    config = tree["ea"] / "config" / "ea-config.json"
    assert _gate_runs_a_turn(monkeypatch, tree)  # neither file yet
    _config(tree, ea_enabled=True)
    assert _gate_runs_a_turn(monkeypatch, tree)
    assert ps.main(["pause"]) == 0
    policy, whole = ps.path(), ps.path().read_text()
    assert not _gate_runs_a_turn(monkeypatch, tree)
    for mode in (0o666, 0o000):
        policy.chmod(mode)
        assert not _gate_runs_a_turn(monkeypatch, tree), oct(mode)
    policy.chmod(0o600)
    for text in (whole[:40], "", "[]", whole.replace('"paused": true', '"paused": "yes"')):
        policy.write_text(text)
        assert not _gate_runs_a_turn(monkeypatch, tree), text
    # a process that cannot prove it is the owner's reads the pause too
    policy.write_text(whole)
    monkeypatch.setattr(ps, "_is_owner", lambda: False)
    monkeypatch.setattr(ps._owner_trust, "known_resident_side", lambda: False)
    assert not _gate_runs_a_turn(monkeypatch, tree)
    _as_owner(monkeypatch, ps)
    assert ps.main(["resume"]) == 0
    assert _gate_runs_a_turn(monkeypatch, tree)
    # the pause in ea-config.json
    _config(tree, ea_enabled=False)
    paused = config.read_text()
    assert not _gate_runs_a_turn(monkeypatch, tree)
    config.chmod(0o000)
    assert not _gate_runs_a_turn(monkeypatch, tree)
    config.chmod(0o644)
    for raw in (paused[:-3].encode(), b"", b"[]", b"\xff\xfe"):
        config.write_bytes(raw)
        assert not _gate_runs_a_turn(monkeypatch, tree), raw
    # a pause that can be read holds beside a file that cannot
    assert ps.main(["pause"]) == 0
    assert ea_config.is_ea_enabled() is False


def _doctor():
    import importlib.util
    spec = importlib.util.spec_from_file_location("ea_doctor_pause", ROOT / "scripts" / "ea-doctor.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _pause_rows(tree) -> dict:
    """The doctor's `chat pause` rows, after the reads that come before
    them in a run on the same files."""
    d = _doctor()
    d.configure(tree["ea"])
    d.check_config(tree["ea"])
    d.check_pause(tree["ea"])
    bad = {r["name"] for r in d.RESULTS if r["status"] == "FAIL" and "missing" not in r["detail"]}
    assert ("config: ea-config.json" in bad) == ("chat pause: ea-config.json" in bad), bad
    return {r["name"]: r for r in d.RESULTS if r["name"].startswith("chat pause")}


@pytest.fixture
def quick_reads(monkeypatch):
    """No wait between two reads of ea-config.json, in either copy of the
    module (the bot imports it as preprocessor.ea_config)."""
    from preprocessor import ea_config as live_config
    for mod in (ea_config, live_config):
        monkeypatch.setattr(mod, "PAUSE_READ_WAIT_S", 0)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a file of any mode")
def test_the_doctor_names_the_file_that_keeps_chat_from_answering(tree, monkeypatch, quick_reads, capsys):
    """Each state in which chat cannot tell whether it is paused is a FAIL
    with the file, the reason and a repair, and the repair works."""
    _as_owner(monkeypatch, ps)
    config, policy = tree["ea"] / "config" / "ea-config.json", ps.path()
    assert _pause_rows(tree)["chat pause"]["status"] == "PASS"  # neither file yet
    _config(tree, ea_enabled=True)
    assert ps.main(["pause"]) == 0
    assert _pause_rows(tree)["chat pause"]["status"] == "WARN"
    whole = policy.read_text()
    states = [(m, whole) for m in (0o666, 0o000)] + [
        (0o600, t) for t in (whole[:40], "[]", "\udcff\udcfe", whole.replace('"paused": true', '"paused": "yes"'),
                             whole.replace('"paused": true', '"paused": null'))]
    for mode, text in states:
        policy.chmod(0o600)
        policy.write_bytes(text.encode("utf-8", "surrogateescape"))
        policy.chmod(mode)
        assert not _gate_runs_a_turn(monkeypatch, tree)
        rows = _pause_rows(tree)
        row = rows.pop("chat pause: policy.json")
        assert not rows and row["status"] == "FAIL" and str(policy) in row["detail"], (row, text)
        if mode != 0o600:
            assert row["fix"] == f"chmod 600 {policy}"
            policy.chmod(0o600)
            assert ps.owner_paused_strict() is True  # the repair keeps the pause
        elif '"paused"' in text:
            assert "policy_switches.py resume" in row["fix"]
            assert ps.main(["resume"]) == 0 and _gate_runs_a_turn(monkeypatch, tree)
        else:
            capsys.readouterr()
            assert ps.main(["resume"]) == 1
            assert f"To repair it: mv {policy} {policy}.damaged" in capsys.readouterr().out
            assert row["fix"].startswith(f"mv {policy} {policy}.damaged && ") and "adopt" in row["fix"]
            os.replace(policy, f"{policy}.damaged")
            assert ps.main(["adopt"]) == 0 and _gate_runs_a_turn(monkeypatch, tree)
    assert "chmod 700" not in ps.pause_fix()
    tree["priv"].chmod(0o777)
    assert ps.pause_fix() == f"chmod 700 {tree['priv']}"
    tree["priv"].chmod(0o700)
    for raw, why in ((b'{"ea_en', "not valid JSON"), (b"", "not valid JSON"), (b"[]", "not a JSON object"),
                     (b"\xff\xfe", "not UTF-8 text")):
        config.write_bytes(raw)
        rows = _pause_rows(tree)
        row = rows.pop("chat pause: ea-config.json")
        assert not rows and row["status"] == "FAIL", row
        assert str(config) in row["detail"] and why in row["detail"], row
        assert "policy_switches.py resume" in row["fix"]
        assert ps.main(["resume"]) == 0 and _gate_runs_a_turn(monkeypatch, tree)


@pytest.mark.parametrize("shut", ["the file", "its folder"])
def test_a_config_that_only_cannot_be_read_is_never_set_aside(tree, monkeypatch, quick_reads, capsys, shut):
    """A permission on ea-config.json, or on its folder, hides a sound
    file: `resume` leaves it where it is with its settings and names the
    chmod, and that chmod is the whole repair."""
    _as_owner(monkeypatch, ps)
    folder = tree["ea"] / "config"
    config = folder / "ea-config.json"
    whole = json.dumps({"ea_enabled": True, "quiet_hours": {"start": "21:00"}})
    config.write_text(whole)
    at = config if shut == "the file" else folder
    at.chmod(0o000)
    try:
        assert not _gate_runs_a_turn(monkeypatch, tree)
        paused, [problem] = ea_config.pause_state(config)
        assert problem.fix == f"chmod u+rwX {at}" and not paused
        for _ in range(2):
            assert ps.main(["resume"]) == 1
            got = capsys.readouterr()
            assert "set_aside" not in got.out and problem.fix in got.err and str(config) in got.err
        subprocess.run(problem.fix.split(), check=True)
        assert [p.name for p in folder.iterdir() if p.name.startswith("ea-config.json")] == [config.name]
        assert config.read_text() == whole
        assert _pause_rows(tree)["chat pause"]["status"] == "PASS"
        assert ps.main(["resume"]) == 0 and config.read_text() == whole
        assert _gate_runs_a_turn(monkeypatch, tree)
    finally:
        at.chmod(0o755)


def test_the_chmod_runs_as_the_account_that_owns_the_file(tmp_path, monkeypatch):
    config = tmp_path / "ea-config.json"
    config.write_text("{}")
    monkeypatch.setattr(ea_config.os, "geteuid", lambda uid=os.getuid(): uid + 1)
    who = types.SimpleNamespace(pw_name="ea-bot")
    monkeypatch.setattr(ea_config.pwd, "getpwuid", lambda uid: who)
    monkeypatch.delenv("EA_RESIDENT_USER", raising=False)
    assert ea_config._access_fix(config) == f"sudo -u ea-bot chmod u+rwX,g+rX {config}"
    who.pw_name = "somebody"  # no command that runs as an account that is neither
    assert ea_config._access_fix(config) == f"give your account read access to {config}"


def test_a_resume_that_cannot_write_never_names_itself_as_the_repair(tree, monkeypatch, capsys):
    """policy.json reads fine and the write is refused: the repair is about
    the folder or the lock that refused it."""
    _as_owner(monkeypatch, ps)
    assert ps.main(["pause"]) == 0
    policy, lock = ps.path(), ps.path().with_name(f".{ps.path().name}.lock")
    capsys.readouterr()
    for at, shut, good in ((tree["priv"], 0o500, 0o700), (lock, 0o400, 0o600)):
        at.chmod(shut)
        try:
            assert ps.main(["resume"]) == 1
            out = capsys.readouterr().out
            assert out.splitlines()[-1] == f"To repair it: chmod {good:o} {at}", out
        finally:
            at.chmod(good)
    monkeypatch.setattr(ps._owner_trust, "update_owner_file",
                        lambda *a, **kw: (_ for _ in ()).throw(OSError(28, "No space left on device")))
    assert ps.main(["resume"]) == 1
    out = capsys.readouterr().out
    assert "No space left" in out and f"write in {policy.parent}" in out and "policy_switches.py" not in out


def test_resume_keeps_a_damaged_config_under_another_name(tree, monkeypatch, quick_reads, capsys):
    _as_owner(monkeypatch, ps)
    config = tree["ea"] / "config" / "ea-config.json"
    config.write_text('{"ea_enabled": false, "mail_g')
    assert ps.main(["resume"]) == 0
    got = capsys.readouterr()
    out = json.loads(got.out)
    assert out["resident_opened"] is True and "blocked" not in out
    aside = Path(out["set_aside"])
    assert aside.parent == config.parent and aside.name.startswith("ea-config.json.damaged-")
    assert aside.read_text() == '{"ea_enabled": false, "mail_g' and str(aside) in got.err
    assert json.loads(config.read_text()) == {"ea_enabled": True}
    # a link there is renamed, and what it leads to is not written
    victim = tree["priv"] / "victim"
    victim.write_text("not json")
    config.unlink()
    config.symlink_to(victim)
    assert ps.main(["resume"]) == 0
    aside = Path(json.loads(capsys.readouterr().out)["set_aside"])
    assert aside.is_symlink() and victim.read_text() == "not json"
    assert not config.is_symlink() and json.loads(config.read_text()) == {"ea_enabled": True}


def test_resume_reports_an_error_while_chat_stays_blocked(tree, monkeypatch, quick_reads, capsys):
    """The write in the assistant's folder fails: exit 1, with the file
    and the repair, for a damaged file and for a pause set there."""
    import resident_io
    _as_owner(monkeypatch, ps)
    config = tree["ea"] / "config" / "ea-config.json"
    monkeypatch.setattr(resident_io, "move", lambda *a: False)
    monkeypatch.setattr(resident_io, "update_text", lambda *a, **kw: False)
    config.write_text("{broken")
    assert ps.main(["resume"]) == 1
    err = capsys.readouterr().err
    assert str(config) in err and "still answers nothing" in err and "by hand" in err
    assert config.read_text() == "{broken"
    _config(tree, ea_enabled=False)
    assert ps.main(["resume"]) == 1
    err = capsys.readouterr().err
    assert str(config) in err and "Set it to true there" in err


def test_a_config_caught_in_the_middle_of_a_write_is_read_again(tree, monkeypatch):
    config = tree["ea"] / "config" / "ea-config.json"
    for enabled in (True, False):
        config.write_text('{"ea_en')
        monkeypatch.setattr(ea_config.time, "sleep",
                            lambda s, on=enabled: config.write_text(json.dumps({"ea_enabled": on})))
        assert ea_config.is_ea_enabled() is enabled


@pytest.mark.parametrize("state", [
    pytest.param("closed", marks=pytest.mark.skipif(os.geteuid() == 0, reason="root reads a file of any mode")),
    "damaged"])
@pytest.mark.parametrize("steps", [(), ("pause",), ("pause", "resume"), ("resume",)])
def test_no_switch_is_copied_from_a_config_that_cannot_be_used(tree, monkeypatch, quick_reads, capsys, state, steps):
    """The defaults are not the owner's settings: adopt, pause and resume
    copy no switch until ea-config.json can be read, and the first adopt
    after the repair copies what the file says."""
    _as_owner(monkeypatch, ps)
    config = tree["ea"] / "config" / "ea-config.json"
    _config(tree, ea_enabled=True, drafting=False, admissions_filter={"enabled": True})
    whole = config.read_text()

    def spoil():
        if config.exists():
            config.chmod(0o644)
        config.write_text(whole if state == "closed" else whole[:-9])
        config.chmod(0o000 if state == "closed" else 0o644)

    spoil()
    assert ps.main(["adopt"]) == 0
    said = capsys.readouterr().out
    assert "no switch is copied while" in said and str(config) in said
    assert not ps.path().exists()
    for step in steps:
        ps.main([step])
        doc = json.loads(ps.path().read_text()) if ps.path().exists() else {"switches": {}}
        assert doc["switches"] == {} and "adopted" not in doc
        assert (doc.get("paused") is True) is (step == "pause")
        if ps.path().exists():
            assert not any(ps.owner_copy().values()), "a switch the copy does not name is off"
        spoil()  # resume may have started a new file
    assert ps.adopt()["written"] is False
    # The repair, then the next scheduled run.
    config.chmod(0o644)
    config.write_text(whole)
    assert ps.adopt()["written"] is True
    doc = json.loads(ps.path().read_text())
    assert doc["switches"] == {"drafting": False, "guestless_events": True, "closure_hill_climb": True,
                               "admissions_filter": True}
    assert (doc.get("paused") is True) is (steps == ("pause",))
    assert ps.allows("admissions_filter") is True and ps.allows("drafting") is False


def test_setup_records_only_its_own_answer_beside_a_damaged_config(tree, monkeypatch, quick_reads):
    _as_owner(monkeypatch, ps)
    (tree["ea"] / "config" / "ea-config.json").write_text("{broken")
    assert ps.record_setup({"drafting": True}) is True
    assert json.loads(ps.path().read_text())["switches"] == {"drafting": True}


def test_show_tells_a_copy_that_names_no_switch_from_no_copy(tree, monkeypatch, quick_reads):
    _as_owner(monkeypatch, ps)
    config = tree["ea"] / "config" / "ea-config.json"
    config.write_text("{broken")
    said = ps.render(ps.report())
    assert "You have no copy yet, and no switch is copied while" in said
    ps.set_paused(True)
    said = ps.render(ps.report())
    assert "You have no copy yet" not in said
    assert "They count as off until the assistant's copy is repaired" in said


def test_show_names_a_config_that_cannot_be_used(tree, monkeypatch, quick_reads):
    """The defaults are not shown as what ea-config.json says."""
    _as_owner(monkeypatch, ps)
    config = tree["ea"] / "config" / "ea-config.json"
    config.write_text("{broken")
    for step in (None, "pause"):
        if step:
            ps.main([step])
        said = ps.render(ps.report())
        assert f"cannot be used, so its switches read as the defaults: {config} is not valid JSON" in said
        assert "policy_switches.py resume" in said and "the default is on)" in said
        assert "in ea-config.json)" not in said
    _config(tree, ea_enabled=True)
    said = ps.render(ps.report())
    assert "cannot be used" not in said and "assistant's on in ea-config.json" in said


def test_a_config_damaged_between_two_reads_is_not_copied_as_the_defaults(tree, monkeypatch, quick_reads):
    """The check and the values come from one read."""
    _as_owner(monkeypatch, ps)
    config = tree["ea"] / "config" / "ea-config.json"
    _config(tree, drafting=False, admissions_filter={"enabled": True})
    real = Path.read_text

    def read_text(self, *a, **kw):
        text = real(self, *a, **kw)
        if self == config:
            config.write_text("{broken")
        return text

    monkeypatch.setattr(Path, "read_text", read_text)
    assert ps.adopt()["written"] is True
    assert json.loads(real(ps.path()))["switches"] == {
        "drafting": False, "guestless_events": True, "closure_hill_climb": True, "admissions_filter": True}


def test_resume_says_which_switches_are_off_until_the_new_file_is_copied(
        tree, monkeypatch, quick_reads, capsys):
    _as_owner(monkeypatch, ps)
    config = tree["ea"] / "config" / "ea-config.json"
    _config(tree, admissions_filter={"enabled": True})
    whole = config.read_text()
    config.write_text(whole[:-4])
    ps.main(["pause"])
    capsys.readouterr()
    assert ps.main(["resume"]) == 0
    got = capsys.readouterr()
    assert json.loads(got.out)["off_until_copied"] == list(ps.SWITCHES)
    assert f"count as off until the next scheduled run copies them from the new file: {', '.join(ps.SWITCHES)}" in got.err
    assert not any(ps.owner_copy().values())
    # The run copies the new file's defaults. The file put back later opens
    # nothing past the owner's copy, and the command the message names does.
    assert ps.adopt()["written"] is True
    config.write_text(whole)
    assert ps.adopt()["written"] is False and ps.allows("admissions_filter") is False
    assert "`set <switch> on`" in got.err
    assert ps.main(["set", "admissions_filter", "on"]) == 0 and ea_config.admissions_filter_enabled() is True
    # With every switch in the owner's copy, resume names none.
    config.write_text("{broken")
    capsys.readouterr()
    assert ps.main(["resume"]) == 0
    got = capsys.readouterr()
    assert "off_until_copied" not in json.loads(got.out) and "count as off" not in got.err


def test_the_line_in_chat_and_the_log_name_the_file_at_fault(tree, monkeypatch, quick_reads):
    from plain_words import JARGON
    from preprocessor.chatbot import turn_gate
    _as_owner(monkeypatch, ps)
    logged, lines = [], []
    real = turn_gate._unreadable_text
    monkeypatch.setattr(turn_gate, "_unreadable_text", lambda *a: lines.append(real(*a)) or lines[-1])
    monkeypatch.setattr(turn_gate.log, "error", lambda msg, *a, **kw: logged.append(msg))
    config = tree["ea"] / "config" / "ea-config.json"
    config.write_text("{broken")
    assert not _gate_runs_a_turn(monkeypatch, tree)
    assert "`ea-config.json`" in lines[-1] and f"{config} is not valid JSON" in logged[-1]
    config.unlink()
    ps.path().write_text("[]")
    ps.path().chmod(0o600)
    assert not _gate_runs_a_turn(monkeypatch, tree)
    assert "`policy.json`" in lines[-1] and "must be a JSON object" in logged[-1]
    for text in (*lines, real()):
        assert not JARGON.search(text) and "\u2014" not in text


def _gate_text(name: str) -> str:
    """The pause gate of a launcher, from its read to the end of its case."""
    src = (ROOT / name).read_text()
    start = src.index('PAUSE="$(')
    return src[start:src.index("\nesac\n", start) + len("\nesac\n")]


def _start(name: str, tree, python=sys.executable):
    """A launcher's own pause gate, run for real on the tree with nothing
    after it but a line that says the run went on."""
    script = (f'set -euo pipefail\nEA_DIR="{tree["ea"]}"\nSCRIPT_DIR="{ROOT}"\nPYTHON3="{python}"\n'
              f'{_gate_text(name)}echo went-on\n')
    env = {**os.environ, "EA_DIR": str(tree["ea"]), "EA_PRIVATE_DIR": str(tree["priv"])}
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60, env=env)


@pytest.mark.parametrize("name", ["run-agent.sh", "run-plugin.sh"])
def test_a_launcher_starts_only_when_nothing_is_paused(name, tree):
    """The launcher runs as before on an install with no pause (no config
    file, one with the switch on, one that does not name it), skips a run
    under a pause that was set, and refuses with one line, and a failed
    exit, when the pause cannot be read."""
    config = tree["ea"] / "config" / "ea-config.json"
    assert not config.exists()
    for text in (None, '{"ea_enabled": true}', '{"profile": "assistant"}'):
        if text is not None:
            config.write_text(text)
        r = _start(name, tree)
        assert (r.returncode, r.stdout, r.stderr) == (0, "went-on\n", ""), (text, r)
    _config(tree, ea_enabled=False)
    r = _start(name, tree)
    assert r.returncode == 0 and "went-on" not in r.stdout, r
    assert r.stdout.rstrip().endswith("EA paused (ea_enabled=false in ea-config.json). Skipping."), r
    config.write_text('{"ea_en')
    r = _start(name, tree)
    assert r.returncode == 1 and "went-on" not in r.stdout and len(r.stdout.splitlines()) == 1, r
    assert f"REFUSED: the pause cannot be read, so this run does not start: {config} is not valid JSON" in r.stdout, r
    assert "ea-doctor.py" in r.stdout


@pytest.mark.parametrize("name", ["run-agent.sh", "run-plugin.sh"])
@pytest.mark.parametrize("answer, code, says", [
    ("echo running", 0, "went-on"),
    ("echo owner-paused EA paused by the owner. Skipping.; exit 1", 0, "] EA paused by the owner. Skipping."),
    ("echo unreadable REFUSED: a line; exit 1", 1, "] REFUSED: a line"),
    ("exit 1", 1, "gave no answer"), ("exit 0", 1, "gave no answer"),
    ("echo a traceback >&2; exit 1", 1, "gave no answer"), ("echo True", 1, "gave no answer"),
    ("echo running late", 1, "gave no answer"),
])
def test_a_launcher_goes_on_only_on_the_one_word(name, answer, code, says, tree, tmp_path):
    fake = tmp_path / "python3"
    fake.write_text(f"#!/bin/bash\n{answer}\n")
    fake.chmod(0o755)
    r = _start(name, tree, fake)
    assert r.returncode == code and says in r.stdout and len(r.stdout.splitlines()) == 1, r
    assert (says == "went-on") == ("went-on" in r.stdout)


def test_a_scheduled_run_reads_the_pause_as_chat_does(tree, monkeypatch, quick_reads, capsys):
    """The one answer both launchers, the remote digests and the sentinel
    take: every state in which chat starts no turn starts no run."""
    _as_owner(monkeypatch, ps)
    config, policy = tree["ea"] / "config" / "ea-config.json", ps.path()
    assert ea_config.scheduled_pause() == ("running", "")
    assert sentinel.check_pause_readable() == (True, "not paused")
    assert ps.main(["pause"]) == 0
    state, line = ea_config.scheduled_pause()
    assert state == "owner-paused" and "policy_switches.py resume" in line
    assert sentinel.check_pause_readable()[0]
    config.write_text("{broken")                                # the pause that can be read holds
    assert ea_config.scheduled_pause()[0] == "owner-paused"
    _config(tree, ea_enabled=False)
    assert ea_config.scheduled_pause()[0] == "paused"
    _config(tree, ea_enabled=True)
    for text, mode in (("[]", 0o600), ('{"paused": "yes"}', 0o600), ("{half", 0o600), ('{"paused": false}', 0o666)):
        policy.chmod(0o600)
        policy.write_text(text)
        policy.chmod(mode)
        assert not _gate_runs_a_turn(monkeypatch, tree)
        state, line = ea_config.scheduled_pause()
        assert state == "unreadable" and str(policy) in line and "\n" not in line and "\u2014" not in line
        ok, detail = sentinel.check_pause_readable()
        assert not ok and detail == line
        assert sentinel._ea_enabled(), "the sentinel keeps its watch, so the owner hears of it"
        row = _pause_rows(tree)["chat pause: policy.json"]
        assert row["status"] == "FAIL" and "no scheduled run starts" in row["detail"]
    policy.unlink()
    assert ea_config.scheduled_pause() == ("running", "")

    def boom(*a):
        raise RuntimeError("no answer")
    monkeypatch.setattr(ea_config, "pause_state", boom)
    assert ea_config.scheduled_pause()[0] == "unreadable"


def test_the_pause_row_names_what_stops_in_a_mode_with_no_chat(tree, monkeypatch, quick_reads):
    _as_owner(monkeypatch, ps)
    (tree["ea"] / "config" / "ea-config.json").write_text("{broken")
    d = _doctor()
    monkeypatch.setattr(d, "NEEDS_CHAT", False)
    d.check_pause(tree["ea"])
    [row] = [r for r in d.RESULTS if r["name"].startswith("pause")]
    assert row["name"] == "pause: ea-config.json" and row["status"] == "FAIL"
    assert row["detail"].startswith("no scheduled run starts: ")


@pytest.mark.parametrize("profile", [["x"], {"a": 1}, 3, None])
def test_a_profile_that_is_no_text_reads_as_the_default_mode(profile):
    """The switches' readers work out the profile, so a wrong one there
    must not stop them."""
    assert ea_config.resolve_profile({"profile": profile}) == (ea_config.DEFAULT_PROFILE, {}, False)
    assert ea_config.switch_values({"profile": profile, "admissions_filter": {"enabled": True}})["admissions_filter"] is True
