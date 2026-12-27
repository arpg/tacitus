"""The health check over days: `sentinel.py check` on a simulated clock.

Each test runs cmd_check as the schedule does, every ten minutes unless it
says otherwise, on a made-up install (test_sentinel._Install), and counts
the messages a person gets.
"""
from __future__ import annotations

import hashlib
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
        import retry_policy
        self.inst, self.clock = inst, _Clock(start)
        self.stopped, self.missed, self.failed_runs, self.ran = set(), set(), False, set()
        self.failed = set()     # runs whose first try failed and the second did not
        self.posted, self.rec, self.breakers = {}, _PostRecorder(), {}
        self.paused, self.sync = False, '{"checked": 0, "closed": 0}\n'
        monkeypatch.setattr(sentinel, "time", self.clock)
        monkeypatch.setattr(sentinel, "_local_now", self.now)
        monkeypatch.setattr(sentinel, "_ea_enabled", lambda: not self.paused)
        monkeypatch.setattr(retry_policy, "open_breakers", lambda: [{"service": s} for s in self.breakers])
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
        for path, line in ((sentinel.LEDGER_SYNC_LOG, self.sync),
                           (sentinel.TAGGER_LOG, f"{sentinel._iso(self.clock.t)} tagged=1 failed=0 skipped=0\n")):
            if path.name not in self.stopped:
                path.write_text(line)
                os.utime(path, (self.clock.t, self.clock.t))
        for agent, hour in HOURS.items():
            run = (agent, now.date())
            if now.hour != hour or now.minute < 8 or now.weekday() > 4 or run in self.ran or self.paused:
                continue
            self.ran.add(run)
            if self.failed_runs or run in self.failed:
                log = sentinel.LOG_DIR / f"{agent}-failed-attempt-{now:%Y%m%d-%H%M%S}.txt"
                log.write_text("no answer\n")
                os.utime(log, (self.clock.t, self.clock.t))
            if not self.failed_runs and run not in self.missed:
                self.posted[agent] = self._mark(now)
                self._save()
        if now.weekday() == 6 and now.hour == 18 and not self.paused:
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

    def turns(self, cycles, *spells, every=600):
        """`cycles` times each (minutes, what to do first): the alerts and the
        recoveries of it all."""
        said = []
        for _ in range(cycles):
            for minutes, first in spells:
                first()
                said += self.run(self.now().replace(tzinfo=None) + timedelta(minutes=minutes), every)
        return len(said) - len(_recovered(said)), len(_recovered(said))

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
    assert _recovered(said) == [recovery] and (recovery.day, recovery.hour) == (11, 5)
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


def test_a_state_from_before_the_problem_keys_gives_no_second_alert(world, monkeypatch):
    w = world()
    w.run(datetime(2026, 6, 9, 10, 0))
    w.inst.down = {"ea-mail-mediator"}
    w.run(datetime(2026, 6, 9, 11, 0))
    for service in ("graph", "slack"):
        monkeypatch.setitem(w.breakers, service, 1)
    w.run(datetime(2026, 6, 9, 11, 10))
    # What the version before the keys wrote: a digest of the whole detail.
    old = [f"{r['check']}:{hashlib.sha256(r['detail'].encode()).hexdigest()[:10]}"
           for r in json.loads(sentinel.results_file().read_text())["results"] if not r["ok"]]
    assert len(old) == 2
    sentinel.STATE_FILE.write_text(json.dumps({
        "fingerprint": ",".join(sorted(old)), "last_alert_ts": w.clock.t - 600,
        "failing_since": "2026-06-09T10:01:00+00:00"}))
    assert w.run(datetime(2026, 6, 9, 12, 0)) == []
    w.inst.down.add("ea-chat-bot")
    assert len(w.run(datetime(2026, 6, 9, 13, 0))) == 1, "a check it does not name is new"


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
    assert _recovered(said) == []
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
    assert _pause(w, start, end) + w.run(end + timedelta(days=9)) == []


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


# ── one failed run, the state's file and its shape ────────────────────

def test_one_failed_run_is_one_alert(world):
    w = world()
    w.failed = {("morning-briefing", MONDAY.date() + timedelta(days=1))}
    said = w.run(MONDAY + timedelta(days=8))
    assert len(said) == 2 and len(_recovered(said)) == 1, said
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
    assert len(_recovered(w.run(datetime(2026, 6, 11, 16, 0)))) == 1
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
