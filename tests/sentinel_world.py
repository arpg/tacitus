"""A made-up install on a simulated clock, for the tests of `sentinel.py check`
over days: test_sentinel_days.py, test_sentinel_faults.py and
test_sentinel_reports.py. Each test runs cmd_check as the schedule does,
every ten minutes unless it says otherwise, on a test_sentinel._Install, and
counts the messages a person gets.
"""
from __future__ import annotations

import functools
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import pytest

from test_sentinel import _PostRecorder, install, install_plan, sentinel, KINDS, _a_host_with_the_reports  # noqa: F401

# Read before a test says that the computer is of another kind: the first
# import of zoneinfo asks Python for the real one's settings.
import quiet_hours
import retry_policy

MONDAY = datetime(2026, 6, 8, 0, 1)
TUESDAY_14 = datetime(2026, 6, 9, 14, 1)
HOURS = {"morning-briefing": 4, "afternoon-catchup": 15}


class Clock:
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


class World:
    """An install whose other jobs run as they should, less what a test
    stops: `stopped` jobs, `missed` report days, a mail helper that is
    down, a sign-in that ended."""

    def __init__(self, inst, monkeypatch, start, *, new=False):
        self.inst, self.clock = inst, Clock(start)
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
        # The same schedule text is read five times in each of a thousand runs.
        monkeypatch.setattr(sentinel, "_cron_lines", functools.lru_cache(sentinel._cron_lines))
        long_ago = self.clock.t - 14 * 86400
        for f in (sentinel.STATE_FILE.parent / "running.json", sentinel.BOOTSTRAP_FILE):
            f.unlink(missing_ok=True)
        if not new:
            inst.log_in = dict.fromkeys(inst.log_in, True)
            sentinel.BOOTSTRAP_FILE.write_text(json.dumps(dict.fromkeys(
                ("marker_first_seen_ts", "bot_seen_ts", "bot_looked_ts"), long_ago)))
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
        return len(said) - len(recovered(said)), len(recovered(said))

    def asleep(self, seconds):
        self.clock.t += seconds


@pytest.fixture
def world(install, monkeypatch):
    def make(kind="linux", start=MONDAY, new=False, **kw):
        return World(install(kind, **kw), monkeypatch, start, new=new)
    return make


def recovered(said):
    return [at for at, text in said if text.startswith(":white_check_mark:")]
