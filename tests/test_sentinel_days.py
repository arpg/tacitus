"""The health check over days: `sentinel.py check` on a simulated clock.

Each test runs cmd_check as the schedule does, every ten minutes unless it
says otherwise, on a made-up install (test_sentinel._Install), and counts
the messages a person gets.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import types
from datetime import datetime, timedelta, timezone

import pytest

from test_sentinel import (  # noqa: F401  (the fixtures run by name)
    KINDS, _a_host_with_the_reports, _PostRecorder, install, install_plan, sentinel)

MONDAY = datetime(2026, 6, 8, 0, 1)
TUESDAY_14 = datetime(2026, 6, 9, 14, 1)
HOURS = {"morning-briefing": 4, "afternoon-catchup": 15}


class _Clock:
    """The `time` module as sentinel sees it, at a set time."""

    def __init__(self, start: datetime):
        self.t = self.awake = start.timestamp()

    def time(self):
        return self.t

    def clock_gettime(self, _clock):
        return self.awake

    def sleep(self, seconds):
        pass

    def __getattr__(self, name):
        return getattr(time, name)


class _World:
    """An install whose other jobs run as they should, less what a test
    stops: `stopped` jobs, `missed` report days, a mail helper that is
    down, a sign-in that ended."""

    def __init__(self, inst, monkeypatch, start, *, new=False):
        import quiet_hours
        self.inst, self.clock = inst, _Clock(start)
        self.stopped, self.missed, self.failed_runs, self.ran = set(), set(), False, set()
        self.posted, self.rec = {}, _PostRecorder()
        monkeypatch.setattr(sentinel, "time", self.clock)
        monkeypatch.setattr(sentinel, "_local_now", self.now)
        monkeypatch.setattr(sentinel, "_ea_enabled", lambda: True)
        monkeypatch.setattr(sentinel, "SENTINEL_LOG", sentinel.STATE_FILE.parent / "alerts.log")
        monkeypatch.setattr(sentinel, "CHECKS", [c for c in sentinel.CHECKS if c[0] != "deploy_integrity"])
        monkeypatch.setattr(quiet_hours, "_effective_hour", lambda agent, default, now=None: default)
        monkeypatch.setitem(sys.modules, "chat_alerts", self.rec)
        monkeypatch.setattr(sentinel, "_runs_tagger", lambda: True)
        long_ago = self.clock.t - 14 * 86400
        for f in (sentinel.STATE_FILE.parent / "running.json", sentinel.BOOTSTRAP_FILE):
            f.unlink(missing_ok=True)
        if not new:
            inst.log_in = dict.fromkeys(inst.log_in, True)
            sentinel.BOOTSTRAP_FILE.write_text(json.dumps({"marker_first_seen_ts": long_ago, "bot_seen_ts": long_ago}))
            (sentinel.STATE_FILE.parent / "running.json").write_text(json.dumps(
                {"last": self.clock.t - 600, "since": long_ago, "awake": self.clock.awake - 600, "gaps": [600]}))
            for agent, hour in HOURS.items():
                self.posted[agent] = self._mark(datetime(2026, 6, 5, hour, 8))
            self.posted["weekly-audit"] = self._mark(datetime(2026, 6, 7, 18, 0))
            self._save()

    def now(self):
        return datetime.fromtimestamp(self.clock.t).astimezone()

    @staticmethod
    def _mark(at):
        return {"date": at.date().isoformat(), "ts": at.astimezone(timezone.utc).isoformat()}

    def _save(self):
        sentinel.POST_SUCCESS_FILE.write_text(json.dumps(self.posted))

    def jobs(self):
        """What the other jobs did up to now."""
        now = self.now()
        for path, line in ((sentinel.LEDGER_SYNC_LOG, '{"checked": 0, "closed": 0}\n'),
                           (sentinel.TAGGER_LOG, f"{sentinel._iso(self.clock.t)} tagged=1 failed=0 skipped=0\n")):
            if path.name not in self.stopped:
                path.write_text(line)
                os.utime(path, (self.clock.t, self.clock.t))
        for agent, hour in HOURS.items():
            run = (agent, now.date())
            if now.hour != hour or now.minute < 8 or now.weekday() > 4 or run in self.ran:
                continue
            self.ran.add(run)
            if self.failed_runs:
                log = sentinel.LOG_DIR / f"{agent}-failed-attempt-{now:%Y%m%d-%H%M%S}.txt"
                log.write_text("no answer\n")
                os.utime(log, (self.clock.t, self.clock.t))
            elif run not in self.missed:
                self.posted[agent] = self._mark(now)
                self._save()
        if now.weekday() == 6 and now.hour == 18:
            self.posted["weekly-audit"] = self._mark(now)
            self._save()

    def run(self, until: datetime, every: int = 600):
        """The check every `every` seconds until then: [(when, text)] of what it posted."""
        said = []
        while self.clock.t < until.timestamp():
            self.jobs()
            self.rec.calls.clear()
            sentinel.cmd_check(as_json=False, force_alert=False)
            said += [(self.now(), c["text"]) for c in self.rec.calls]
            self.clock.t += every
            self.clock.awake += every
        return said

    def asleep(self, seconds):
        self.clock.t += seconds


@pytest.fixture
def world(install, monkeypatch):
    def make(kind="linux", start=MONDAY, new=False, **kw):
        return _World(install(kind, **kw), monkeypatch, start, new=new)
    return make


def _recovered(said):
    return [at for at, text in said if "recovered" in text]


@pytest.mark.parametrize("kind", KINDS)
def test_a_healthy_install_says_nothing_for_nine_days(world, kind):
    w = world(kind, models=("claude", "codex"))
    assert w.run(MONDAY + timedelta(days=9)) == []


@pytest.mark.parametrize("kind", KINDS)
def test_a_new_install_that_is_set_up_the_next_day_says_nothing(world, kind):
    """Installed on Tuesday at 14:00, signed in on Wednesday at 8:00: the
    4:00 briefing in between failed, and is no fault then or later."""
    w = world(kind, TUESDAY_14, new=True)
    w.failed_runs = True
    said = w.run(datetime(2026, 6, 10, 8, 0))
    w.failed_runs, w.inst.log_in = False, dict.fromkeys(w.inst.log_in, True)
    assert said + w.run(datetime(2026, 6, 13)) == []


@pytest.mark.parametrize("kind", KINDS)
def test_a_lasting_fault_is_one_alert_a_day_and_one_recovery(world, kind):
    w = world(kind)
    w.run(datetime(2026, 6, 9, 10, 0))
    w.inst.down = {"ea-mail-mediator"}
    said = w.run(datetime(2026, 6, 13, 9, 0))
    assert [at.day for at, _ in said] == [9, 10, 11, 12]
    w.inst.down = set()
    said = w.run(datetime(2026, 6, 17))
    assert len(said) == 1 and "recovered (was: mail_mediator)" in said[0][1]


def test_a_lost_sign_in_with_its_failed_runs_is_one_alert_a_day(world):
    """Each scheduled run leaves a file of its own while the sign-in is lost,
    and the reports do not come. The first day names each once; then the
    whole is one alert a day, and a file that ages out is no news."""
    w = world()
    w.run(datetime(2026, 6, 8, 22, 0))
    w.failed_runs, w.inst.log_in = True, {"claude": False}
    first = w.run(datetime(2026, 6, 9, 22, 0))
    assert len(first) == 3, "the sign-in, the briefing at 9:00, the afternoon update at 18:00"
    assert "failed-attempt" not in first[0][1] and "failed-attempt" in first[1][1]
    assert [at.day for at, _ in w.run(datetime(2026, 6, 13, 12, 0))] == [10, 11, 12]
    w.failed_runs, w.inst.log_in = False, {"claude": True}
    assert len(_recovered(w.run(datetime(2026, 6, 18)))) == 1


def test_a_missed_briefing_stays_missed_until_the_next_one_posts(world):
    w = world()
    w.missed = {("morning-briefing", MONDAY.date() + timedelta(days=2))}
    said = w.run(MONDAY + timedelta(days=5))
    assert len(said) == 2, said
    (alert, text), (recovery, _) = said
    assert (alert.day, alert.hour) == (10, 9) and "NEVER RAN" in text
    assert _recovered(said) == [recovery] and (recovery.day, recovery.hour) == (11, 4)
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
    said = w.run(MONDAY + timedelta(days=8))
    assert [at.strftime("%a") for at in _recovered(said)] == ["Mon"]
    assert [at.strftime("%a") for at, _ in said] == ["Fri", "Sat", "Sun", "Mon"]


def test_another_fault_alerts_at_once_and_one_that_goes_does_not(world):
    w = world()
    w.run(datetime(2026, 6, 9, 10, 0))
    w.inst.down = {"ea-mail-mediator"}
    assert len(w.run(datetime(2026, 6, 9, 11, 0))) == 1
    w.inst.down = {"ea-mail-mediator", "ea-chat-bot"}
    assert len(w.run(datetime(2026, 6, 9, 12, 0))) == 1
    w.inst.down = {"ea-mail-mediator"}
    assert w.run(datetime(2026, 6, 9, 15, 0)) == []
    w.inst.down = {"ea-mail-mediator", "ea-chat-bot"}
    assert len(w.run(datetime(2026, 6, 9, 16, 0))) == 1, "stopped again hours later: new"


def test_a_state_from_before_the_problem_keys_gives_no_second_alert(world):
    w = world()
    w.run(datetime(2026, 6, 9, 10, 0))
    w.inst.down = {"ea-mail-mediator"}
    w.run(datetime(2026, 6, 9, 11, 0))
    state = json.loads(sentinel.STATE_FILE.read_text())
    del state["known"]
    sentinel.STATE_FILE.write_text(json.dumps(state))
    assert w.run(datetime(2026, 6, 9, 12, 0)) == []


# ── the grace after a start, at the schedule's own interval ───────────

def _table_interval() -> int:
    """The seconds between two runs of the scheduled health check."""
    job, = (j for j in install_plan.JOBS if "sentinel.py check" in j.command)
    return 60 * int(re.fullmatch(r"\d+-\d+/(\d+)", job.schedule.split()[0])[1])


@pytest.mark.parametrize("every", [_table_interval(), 1800, 3600])
def test_a_stopped_job_alerts_at_each_interval_of_the_check(world, every):
    """The table's own line, and an owner's line that runs more seldom."""
    w = world()
    (sentinel.STATE_FILE.parent / "running.json").unlink()      # the schedule starts now
    w.stopped = {"ledger-sync.log"}
    said = w.run(MONDAY + timedelta(hours=5), every)
    assert len(said) == 1 and "ledger-sync.log missing" in said[0][1]


def test_the_table_runs_the_check_within_the_gap_that_counts_as_going_on():
    assert _table_interval() * 2 <= sentinel.RUN_GAP_S


@pytest.mark.parametrize("every", [600, 3600])
def test_a_computer_that_slept_gives_its_jobs_time(world, every):
    w = world("mac", MONDAY + timedelta(minutes=10))
    w.run(MONDAY + timedelta(hours=10), every)
    w.stopped = {"ledger-sync.log", "mail-tagger.log"}
    w.asleep(3 * 3600)
    assert w.run(MONDAY + timedelta(hours=13, minutes=10), every) == []


@pytest.mark.parametrize("kind", KINDS)
def test_the_owners_claude_turned_away_waits_for_the_first_day_then_is_one_alert_a_day(world, monkeypatch, kind):
    import claude_login
    monkeypatch.setattr(claude_login, "owner_used", lambda: True)
    monkeypatch.setattr(claude_login, "owner_refused", lambda: True)
    w = world(kind, new=True)
    w.inst.log_in = dict.fromkeys(w.inst.log_in, True)
    day_one = MONDAY + timedelta(hours=sentinel.FIRST_DAY_H)
    assert w.run(day_one) == []
    said = w.run(day_one + timedelta(hours=30))
    assert len(said) == 2 and all("your own Claude" in text for _, text in said)


# ── a container that never answered ───────────────────────────────────

def test_a_container_that_never_answers_alerts_after_the_first_day(world):
    w = world("docker", TUESDAY_14, new=True)
    w.inst.down = {"ea-chat-bot"}
    w.inst.log_in = dict.fromkeys(w.inst.log_in, True)
    assert w.run(TUESDAY_14 + timedelta(hours=sentinel.FIRST_DAY_H)) == []
    said = w.run(TUESDAY_14 + timedelta(hours=sentinel.FIRST_DAY_H + 4))
    assert len(said) == 1 and "NOT listening" in said[0][1]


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
