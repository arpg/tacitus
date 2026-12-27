"""The health check over days (sentinel_world.py): a report that did not come,
a pause the owner chose, and what the logs say."""
from __future__ import annotations

import json
import os
import types
from datetime import datetime, timedelta

import pytest

from sentinel_world import (  # noqa: F401  (the fixtures run by name)
    MONDAY, TUESDAY_14, _a_host_with_the_reports, install, recovered, sentinel, world)


def test_a_missed_briefing_stays_missed_until_the_next_one_posts(world):
    w = world()
    w.missed = {("morning-briefing", MONDAY.date() + timedelta(days=2))}
    said = w.run(MONDAY + timedelta(days=5))
    assert len(said) == 2, said
    (alert, text), (recovery, _) = said
    assert (alert.day, alert.hour) == (10, 9) and "NEVER RAN" in text
    assert recovered(said) == [recovery] and (recovery.day, recovery.hour) == (11, 5)
    cleared = json.loads(sentinel.results_file().read_text())["cleared"]
    assert cleared == [] or cleared[-1]["check"] == "briefing_posted"


def test_a_briefing_missed_while_the_computer_was_off_says_so(world):
    w = world()
    w.run(datetime(2026, 6, 9, 1, 0))
    w.asleep(9 * 3600)
    said = w.run(datetime(2026, 6, 9, 12, 0))
    assert len(said) == 1 and "off or asleep" in said[0][1] and "cron" not in said[0][1]


def test_a_missed_friday_report_is_not_well_at_the_weekend(world):
    w = world()
    w.missed = {("afternoon-catchup", MONDAY.date() + timedelta(days=4))}
    said = w.run(MONDAY + timedelta(days=3)) + w.run(MONDAY + timedelta(days=8), every=1800)
    assert [at.strftime("%a") for at in recovered(said)] == ["Mon"]
    assert [at.strftime("%a") for at, _ in said] == ["Fri", "Sat", "Sun", "Mon"]


# ── a pause the owner chose ───────────────────────────────────────────

def _pause(w, start, end):
    said = w.run(start)
    w.paused = True
    said += w.run(end)
    w.paused = False
    return said


@pytest.mark.parametrize("start,end", [
    (datetime(2026, 6, 9, 3, 0), datetime(2026, 6, 9, 12, 0)),          # over the briefing's hour
    (datetime(2026, 6, 9, 14, 0), datetime(2026, 6, 9, 20, 0)),         # over the afternoon's
    (datetime(2026, 6, 9, 9, 30), datetime(2026, 6, 12, 8, 0)),         # Tuesday to Friday
    (datetime(2026, 6, 13, 12, 0), datetime(2026, 6, 15, 10, 0)),       # over the weekly review's
    (datetime(2026, 6, 9, 9, 30), datetime(2026, 6, 24, 20, 0))])       # two weekly reviews
def test_a_report_due_in_a_pause_is_not_missed(world, start, end):
    w = world()
    said = _pause(w, start, end) + w.run(end + timedelta(days=1))
    assert said + w.run(end + timedelta(days=9), every=1800) == []


def test_a_computer_that_sleeps_in_a_pause_is_still_paused(world):
    w = world("mac")
    w.run(datetime(2026, 6, 8, 23, 0))
    w.paused = True
    w.run(datetime(2026, 6, 9, 1, 0))
    w.asleep(6 * 3600)
    w.paused = False
    assert w.run(datetime(2026, 6, 10, 12, 0)) == []


def test_a_report_missed_outside_the_pause_is_missed_all_the_same(world):
    w = world()
    w.missed = {("morning-briefing", MONDAY.date() + timedelta(days=1))}
    said = _pause(w, datetime(2026, 6, 9, 5, 30), datetime(2026, 6, 9, 8, 0)) + w.run(datetime(2026, 6, 9, 20, 0))
    assert len(said) == 1 and "NEVER RAN" in said[0][1]
    w.missed = {("morning-briefing", MONDAY.date() + timedelta(days=9))}
    said = w.run(datetime(2026, 6, 17, 12, 0))
    assert ["NEVER RAN" in text for _, text in said] == [False, True]


def test_a_fault_from_before_a_pause_is_not_told_as_well(world):
    w = world()
    w.run(datetime(2026, 6, 9, 9, 30))
    w.stopped = {"ledger-sync.log"}
    said = _pause(w, datetime(2026, 6, 9, 11, 0), datetime(2026, 6, 9, 20, 0)) + w.run(datetime(2026, 6, 10, 9, 0))
    assert len(said) == 1 and "STALE" in said[0][1]


# ── the days a report is due ──────────────────────────────────────────

@pytest.mark.parametrize("reports,days,due", [
    ("daily", "*", True), ("daily", "1-5", False), ("weekdays", "*", False), ("weekdays", "1-5", False),
    ("daily", "mon-sat", True), ("daily", "0,6", True), ("daily", "*/2", True), ("daily", "odd", True)])
def test_a_daily_report_is_due_at_the_weekend_too(world, monkeypatch, reports, days, due):
    import ea_config
    import sentinel_host
    monkeypatch.setattr(ea_config, "get_report_schedule", lambda *a: reports)
    monkeypatch.setattr(sentinel_host, "schedule", lambda: f"8 * * * {days} /x/run-agent.sh morning-briefing >> l\n")
    w = world(start=datetime(2026, 6, 13, 10, 0))      # Saturday
    ok, detail = sentinel.check_briefing_posted()
    assert ok is not due, detail
    assert due or "weekend" in detail
    assert w.now().weekday() == 5


def test_the_day_field_of_a_schedule_line():
    sunday, monday, friday = 6, 0, 4
    for field, on, off in (("1-5", (monday, friday), (sunday,)), ("7", (sunday,), (monday,)),
                           ("5-7", (friday, sunday), (monday,)), ("mon,fri", (monday, friday), (sunday,))):
        assert all(sentinel._covers(field, d) for d in on) and not any(sentinel._covers(field, d) for d in off)


# ── what the logs and the shared files say ────────────────────────────

def test_a_new_installs_first_day_of_failed_runs_never_counts(world):
    w = world(start=TUESDAY_14, new=True)
    sentinel._marker_system_age_hours()
    log = sentinel.LOG_DIR / "morning-briefing-failed-attempt-20260610-040801.txt"
    log.write_text("x")
    at = TUESDAY_14.timestamp() + 14 * 3600
    os.utime(log, (at, at))
    w.clock.t += sentinel.FIRST_DAY_H * 3600 + 600
    assert sentinel.check_recent_failures()[0]
    os.utime(log, (w.clock.t - 60, w.clock.t - 60))
    assert not sentinel.check_recent_failures()[0]


def _tagger_log(w, *runs):
    """Runs of the tagger, oldest first: (minutes ago, tagged, failed)."""
    sentinel.TAGGER_LOG.write_text("".join(
        f"{sentinel._iso(w.clock.t - m * 60)} tagged={t} failed={f} skipped=0 flipped=0\n  made-up subject\n"
        for m, t, f in runs))
    os.utime(sentinel.TAGGER_LOG, (w.clock.t, w.clock.t))
    return sentinel.check_tagger_heartbeat()


def test_a_tagger_whose_every_run_fails_alerts(world):
    w = world()
    lost = [(m, 0, 2) for m in (90, 70, 50, 30, 10)]
    ok, detail = _tagger_log(w, (120, 3, 0), *lost, (2, 0, 0))
    assert not ok and "writes no tag" in detail and "subject" not in detail
    assert _tagger_log(w, *lost, (1, 1, 2))[0], "a tag was written since"
    assert _tagger_log(w, *lost[1:])[0], "too few to say"
    assert _tagger_log(w, *[(m, 0, 2) for m in (10, 8, 6, 4, 2)])[0], "a short outage"
    assert _tagger_log(w, *[(m + 90, t, f) for m, t, f in lost])[0], "no mail since"


def test_a_ledger_sync_that_was_skipped_says_nothing_of_a_sign_in(world, monkeypatch):
    import accounts
    w = world()
    w.jobs()
    sentinel.LEDGER_SYNC_LOG.write_text('{"skipped": true, "reason": "x"}\n')
    assert "not checked" in sentinel.check_mail_sign_in()[1]
    monkeypatch.setattr(accounts, "configured", lambda kind, **kw: "gmail")
    assert "not checked" in sentinel.check_gmail_sign_in()[1]
    assert w.inst.failing() == {}


def test_a_gmail_sign_in_is_gone_after_two_runs_and_only_when_there_was_one(world, monkeypatch):
    import accounts
    world()
    monkeypatch.setattr(accounts, "configured", lambda kind, **kw: "gmail")
    kept = types.SimpleNamespace(yes=True)
    monkeypatch.setattr(sentinel, "_gmail_token_kept", lambda: kept.yes)
    bad = '{"error": "Could not get inbox folder: no Gmail sign-in for pat@example.test; run: x"}\n'
    sentinel.LEDGER_SYNC_LOG.write_text('{"checked": 0, "closed": 0}\n' + bad)
    assert sentinel.check_gmail_sign_in()[0], "a computer with no network for a moment"
    sentinel.LEDGER_SYNC_LOG.write_text(bad + bad)
    ok, detail = sentinel.check_gmail_sign_in()
    assert not ok and "GONE" in detail and "example.test" not in detail
    kept.yes = False
    assert sentinel.check_gmail_sign_in() == (True, "no Gmail sign-in on this install yet")


@pytest.mark.parametrize("stamp", [
    {"commit": "not a commit"}, {"commit": "abc"}, {"commit": "a" * 41}, {"commit": "ABCDEF0"},
    {"commit": "abcdef0\n"}, {"commit": 1234567}, {"commit": ["abcdef0"]}, {"commit": "unknown"}, ["abcdef0"], {}])
def test_the_running_commits_shape_is_checked(monkeypatch, tmp_path, stamp):
    """Only a commit id goes to git or into an alert."""
    head = "abcdef0"
    asked = []

    def git(argv, **kw):
        asked.append(argv)
        return types.SimpleNamespace(stdout=head + "\n", stderr="", returncode=0)
    monkeypatch.setattr(sentinel.subprocess, "run", git)
    monkeypatch.setattr(sentinel, "_updater_release", lambda live=None: None)
    monkeypatch.setattr(sentinel, "BOT_INSTANCE_FILE", tmp_path / "bot-instance.json")
    monkeypatch.setattr(sentinel, "_git_in_deploy_tree",
                        lambda *a: git(list(a)))
    monkeypatch.setattr(sentinel, "DEPLOY_DIR", sentinel.REPO_DIR)
    sentinel.BOT_INSTANCE_FILE.write_text(json.dumps(stamp))
    ok, detail = sentinel.check_deploy_integrity()
    assert ok and "holds no commit id" in detail, detail
    assert not [a for a in asked if "diff" in a]
    value = stamp.get("commit") if isinstance(stamp, dict) else None
    assert not isinstance(value, str) or value.strip() in head or value not in detail


def test_git_gets_the_two_commits_as_revisions(monkeypatch):
    asked = []
    monkeypatch.setattr(sentinel, "_git_in_deploy_tree", lambda *a: asked.append(a) or types.SimpleNamespace(
        stdout="", stderr="", returncode=0))
    sentinel._runtime_unchanged_between("abcdef0", "abcdef1")
    diff, = (a for a in asked if "diff" in a)
    assert diff[-3:] == ("--end-of-options", "abcdef0", "abcdef1")


def test_an_open_breaker_is_named_in_plain_words_only(monkeypatch):
    import retry_policy
    rows = [{"service": "mail & more", "last_error": "HTTP 429: some page text"},
            {"service": "x" * 41, "last_error": "words of any kind"},
            {"service": "remote-llm", "last_error": "Connection refused by 192.0.2.1"}]
    monkeypatch.setattr(retry_policy, "open_breakers", lambda: rows)
    ok, detail = sentinel.check_circuit_breakers()
    assert not ok and detail.startswith(
        "circuit breaker OPEN: unnamed-service (HTTP 429), unnamed-service (other), remote-llm (connection) ")
    for text in ("more", "xxxx", "page", "words of", "192.0.2.1"):
        assert text not in detail
