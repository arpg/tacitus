"""The health check over days (sentinel_world.py): a problem that comes and
goes, a check that gets no answer, and files of another shape."""
from __future__ import annotations

import json
import types
from datetime import datetime, timedelta

import pytest

from sentinel_world import (  # noqa: F401  (the fixtures run by name)
    HOURS, MONDAY, TUESDAY_14, _a_host_with_the_reports, install, recovered, sentinel, world)


# ── a problem that comes and goes ─────────────────────────────────────

@pytest.mark.parametrize("bad,good", [(10, 10), (20, 40), (30, 10), (60, 60)])
def test_a_lone_fault_that_comes_and_goes_is_one_alert_a_day(world, bad, good):
    w = world()
    w.run(datetime(2026, 6, 8, 10, 0))
    down = lambda: setattr(w.inst, "down", {"ea-mail-mediator"})  # noqa: E731
    up = lambda: setattr(w.inst, "down", set())  # noqa: E731
    assert w.turns(3 * 24 * 60 // (bad + good), (bad, down), (good, up)) == (3, 0)
    assert w.turns(1, (240, up)) == (0, 1), "one recovery when it stays away"
    assert w.turns(1, (60, down)) == (1, 0), "told as well, so it is new"


def test_a_refused_sign_in_is_the_same_problem_all_day(world, monkeypatch):
    """The refusal shows for an hour after a chat turn, and the sign-in
    looks well between two turns."""
    import claude_login  # noqa: F401
    refused, signed_in = set(), {"at": None}
    monkeypatch.setattr(sentinel, "_login_lost_in_bot_log", lambda *a: bool(refused))
    monkeypatch.setattr(sentinel, "_claude_signed_in_at", lambda: signed_in["at"])
    w = world()
    w.run(datetime(2026, 6, 8, 9, 0))
    turn, quiet = (60, lambda: refused.add(1)), (240, refused.clear)
    assert w.turns(4, turn, quiet) == (1, 0)
    assert w.turns(1, (24 * 60, refused.clear)) == (0, 1)
    assert w.turns(1, turn) == (1, 0)
    signed_in["at"] = w.clock.t
    assert w.turns(1, (180, refused.clear)) == (0, 1), "a new sign-in ends the wait"


def test_a_job_that_is_dead_for_good_stays_dead_while_the_computer_naps(world):
    w = world("mac")
    w.run(MONDAY + timedelta(hours=8))
    w.stopped = {"ledger-sync.log", "mail-tagger.log"}
    said = w.run(MONDAY + timedelta(hours=10))
    for _ in range(14 * 5):
        w.asleep(30 * 60)
        said += w.run(w.now().replace(tzinfo=None) + timedelta(minutes=258))
    assert recovered(said) == []
    assert len(said) in (15, 16), "the job and its fellow on the first day, then one a day"
    w.stopped = set()
    assert w.turns(1, (300, lambda: None)) == (0, 1)


# ── a check that gets no answer ───────────────────────────────────────

def _no_claude(w, mp, on):
    w.inst.log_in = {"claude": None if on else False, "codex": True}


def _no_codex(w, mp, on):
    w.inst.log_in = {"claude": True, "codex": None if on else False}


def _no_systemctl(w, mp, on):
    w.inst.down = {"ea-chat-bot"}
    mp.setattr(sentinel.subprocess, "run", (lambda *a, **kw: types.SimpleNamespace(
        stdout="", stderr="", returncode=1)) if on else w.inst.run)


def _no_network(w, mp, on):
    w.sync = json.dumps({"error": "Could not get inbox folder: " + (
        "Temporary failure in name resolution" if on else sentinel.GRAPH_SIGN_IN_MARKER)}) + "\n"


def _no_models(w, mp, on):
    _no_codex(w, mp, False)
    mp.setattr(sentinel, "_models_watched", lambda: None if on else ["claude", "codex"])


def _crashes(w, mp, on):
    w.breakers = {"graph": 1}
    import retry_policy
    mp.setattr(retry_policy, "open_breakers", (lambda: 1 / 0) if on else lambda: [{"service": "graph"}])


@pytest.mark.parametrize("fault", [_no_claude, _no_codex, _no_systemctl, _no_network, _no_models, _crashes])
def test_a_check_with_no_answer_ends_no_fault(world, monkeypatch, fault):
    w = world(models=("claude", "codex"))
    w.run(datetime(2026, 6, 8, 10, 0))
    lasts, silent = (lambda: fault(w, monkeypatch, False)), (lambda: fault(w, monkeypatch, True))
    assert w.turns(1, (60, lasts), (240, silent), (60, lasts)) == (1, 0)
    assert w.turns(12, (110, lasts), (10, silent)) == (1, 0), "the next day's one"
    since = json.loads(sentinel.results_file().read_text())["since"]
    assert all(at.startswith("2026-06-08") for at in since.values()) and since


@pytest.mark.parametrize("fault", [_no_claude, _no_codex, _no_network])
def test_a_check_with_no_answer_is_no_fault_by_itself(world, monkeypatch, fault):
    w = world(models=("claude", "codex"))
    fault(w, monkeypatch, True)
    assert w.run(datetime(2026, 6, 9, 10, 0)) == []


def test_a_gmail_sign_in_that_is_gone_stays_gone_through_one_other_error(world, monkeypatch):
    import accounts
    w = world()
    monkeypatch.setattr(accounts, "configured", lambda kind, **kw: "gmail")
    monkeypatch.setattr(sentinel, "_gmail_token_kept", lambda: True)
    gone = '{"error": "Could not get inbox folder: no Gmail sign-in for pat@example.test"}\n'
    other = '{"error": "Could not get inbox folder: timed out"}\n'
    for n, (lines, ok) in enumerate(((gone + gone, False), (gone + other, False), (other + gone, False),
                                     ('{"skipped": true, "reason": "x"}\n', False), ("", False),
                                     ('{"checked": 0, "closed": 0}\n', True), (other + gone, True))):
        w.jobs()
        sentinel.LEDGER_SYNC_LOG.write_text(lines)
        results = sentinel.run_checks()
        sentinel.write_results(results)
        assert next(r["ok"] for r in results if r["check"] == "gmail_sign_in") is ok, n


# ── one failed run, the state's file and its shape ────────────────────

def test_one_failed_run_is_one_alert(world):
    w = world()
    w.failed = {("morning-briefing", MONDAY.date() + timedelta(days=1))}
    said = w.run(MONDAY + timedelta(days=3)) + w.run(MONDAY + timedelta(days=8), every=1800)
    assert len(said) == 2 and len(recovered(said)) == 1, said
    w.failed = {(agent, MONDAY.date() + timedelta(days=d)) for agent in HOURS for d in range(8, 12)}
    said = w.run(MONDAY + timedelta(days=15))
    # The briefing's and the afternoon's are two problems on their first day.
    assert [at.day for at, _ in said] == [16, 16, 17, 18, 19, 20], said


@pytest.mark.parametrize("text", ["[]", "null", "7", '"x"', "{", ""])
@pytest.mark.parametrize("name", ["sentinel-state.json", "running.json", "bootstrap.json", "results.json"])
def test_a_file_of_another_shape_stops_no_run(world, name, text):
    w = world()
    w.inst.down = {"ea-mail-mediator"}
    (sentinel.STATE_FILE.parent / name).write_text(text)
    said = w.run(MONDAY + timedelta(hours=1))
    assert len(said) == 1 and "mediator" in said[0][1]
    assert isinstance(json.loads((sentinel.STATE_FILE.parent / name).read_text()), dict)


@pytest.mark.parametrize("name,doc", [
    ("running.json", {"gaps": 7, "breaks": 7, "pauses": 7, "paused": True}),
    ("running.json", {"gaps": ["x"], "breaks": [7, [1], ["a", "b"]], "pauses": [None], "last": "x", "since": []}),
    ("sentinel-state.json", {"fingerprint": 7, "known": 7, "last_alert_ts": "x", "tries": [], "last_try_ts": None}),
    ("sentinel-state.json", {"known": {"thing:1": "x"}, "tries": 1, "last_try_ts": "x"}),
    ("results.json", {"results": 7, "since": 7, "cleared": 7}),
    ("results.json", {"results": [7, {"check": "mail_mediator", "ok": False}], "since": {"x": 7}, "cleared": [7]}),
    ("bootstrap.json", {"marker_first_seen_ts": "x", "bot_seen_ts": True})])
def test_values_of_another_shape_stop_no_run(world, name, doc):
    w = world()
    w.inst.down = {"ea-mail-mediator"}
    (sentinel.STATE_FILE.parent / name).write_text(json.dumps(doc))
    said = w.run(MONDAY + timedelta(hours=1))
    assert len(said) == 1 and "mediator" in said[0][1]


def test_a_full_disk_repeats_no_alert(world, monkeypatch):
    import atomic_io
    write, full = atomic_io.write_json, [True]

    def on_disk(path, *a, **kw):
        if full[0]:
            raise OSError(28, "No space left on device")
        write(path, *a, **kw)
    w = world()
    w.run(datetime(2026, 6, 9, 10, 0))
    monkeypatch.setattr(atomic_io, "write_json", on_disk)
    w.inst.down = {"ea-mail-mediator"}
    said = w.run(datetime(2026, 6, 11, 9, 0))
    assert [at.day for at, _ in said] == [9, 10]
    w.inst.down = {"ea-mail-mediator", "ea-chat-bot"}
    assert len(w.run(datetime(2026, 6, 11, 9, 30))) == 1, "another problem is told"
    assert "No space left" in sentinel.SENTINEL_LOG.read_text()
    full[0] = False
    assert w.run(datetime(2026, 6, 11, 12, 0)) == []
    w.inst.down = set()
    assert len(recovered(w.run(datetime(2026, 6, 11, 16, 0)))) == 1
    w.inst.down = {"ea-mail-mediator", "ea-chat-bot"}
    assert len(w.run(datetime(2026, 6, 11, 17, 0))) == 1, "new after the recovery"


def test_a_recovery_that_cannot_be_kept_is_not_told_each_run(world, monkeypatch):
    w = world()
    w.inst.down = {"ea-mail-mediator"}
    w.run(datetime(2026, 6, 8, 3, 0))
    monkeypatch.setattr(sentinel, "_save_state", lambda state: False)
    w.inst.down = set()
    assert w.run(datetime(2026, 6, 8, 9, 0)) == []


# ── a container that never answered ───────────────────────────────────

def test_a_container_that_never_answers_alerts_after_the_first_day(world):
    w = world("docker", TUESDAY_14, new=True)
    w.inst.down = {"ea-chat-bot"}
    w.inst.log_in = dict.fromkeys(w.inst.log_in, True)
    assert w.run(TUESDAY_14 + timedelta(hours=sentinel.FIRST_DAY_H)) == []
    said = w.run(TUESDAY_14 + timedelta(hours=sentinel.FIRST_DAY_H + 4))
    assert len(said) == 1 and "NOT listening" in said[0][1]
