"""The health check over days (sentinel_world.py): installs that are well, a
fault that lasts, and the grace after a start."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta

import pytest

from sentinel_world import (  # noqa: F401  (the fixtures run by name)
    KINDS, MONDAY, TUESDAY_14, _a_host_with_the_reports, install, install_plan, recovered, sentinel, world)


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
    assert said + w.run(datetime(2026, 6, 11)) + w.run(datetime(2026, 6, 13), every=1800) == []


@pytest.mark.parametrize("kind", KINDS)
def test_a_lasting_fault_is_one_alert_a_day_and_one_recovery(world, kind):
    w = world(kind)
    w.run(datetime(2026, 6, 9, 10, 0))
    w.inst.down = {"ea-mail-mediator"}
    said = w.run(datetime(2026, 6, 13, 9, 0))
    assert [at.day for at, _ in said] == [9, 10, 11, 12]
    w.inst.down = set()
    said = w.run(datetime(2026, 6, 17), every=1800)
    assert len(said) == 1 and said[0][1].endswith("is well again.* This is over: Mail helper stopped.")


def test_the_message_that_all_is_well_names_the_titles_and_no_key(world):
    import re
    import status_light
    w = world()
    w.inst.down = {"ea-chat-bot", "ea-mail-mediator"}
    alert = w.run(w.now().replace(tzinfo=None) + timedelta(minutes=30))
    title = status_light.SENTINEL_WORDS["service_active"][1]
    assert len(alert) == 1 and alert[0][1].startswith(f":rotating_light: *{title}*")
    assert "sudo systemctl restart ea-chat-bot" in alert[0][1]
    w.inst.down = set()
    [(_at, text)] = w.run(w.now().replace(tzinfo=None) + timedelta(hours=3))
    assert title in text and "Mail helper stopped" in text
    assert not re.search(r"service_active|mail_mediator|[0-9a-f]{10}", text)


@pytest.mark.parametrize("ends", ["an answer", "a sign-in from the chat"])
def test_a_refused_sign_in_lasts_until_something_shows_that_it_works(world, monkeypatch, ends):
    import claude_login as cl
    import hosted_signin
    refused = {"type": "result", "is_error": True, "result": "Failed to authenticate. API Error: 401 <made up>"}
    w = world()
    logs = sentinel.owner_trust.private_dir()
    monkeypatch.setattr(sentinel.owner_trust, "is_owner_process", lambda: True)
    monkeypatch.setattr(cl.codex_login, "_path", lambda record: logs / record)
    w.run(datetime(2026, 6, 8, 10, 0))
    cl.note_run(refused)
    said = w.run(datetime(2026, 6, 11, 9, 0))
    assert [at.day for at, _ in said] == [8, 9, 10] and recovered(said) == []
    assert "made up" not in "".join(text for _, text in said)
    if ends == "an answer":
        cl.note_run({"type": "result", "is_error": False, "result": "Done.", "usage": {"output_tokens": 3}})
    else:
        monkeypatch.setattr(cl, "status", lambda account: {"loggedIn": True})
        monkeypatch.setattr(cl, "settle", lambda account: ("ok", "none"))
        hosted_signin._settle(hosted_signin.PROVIDERS["claude"], cl.ASSISTANT, {})
    assert not cl.refused(cl.ASSISTANT)
    said = w.run(datetime(2026, 6, 13, 9, 0))
    assert len(said) == len(recovered(said)) == 1


def test_a_stopped_bot_on_slack_alone_in_docker_is_one_alert_a_day(world, monkeypatch):
    import sentinel_host
    w = world("docker", web=False)
    monkeypatch.setattr(sentinel_host, "time", w.clock)
    jobs, up = w.jobs, [True]
    w.jobs = lambda: (jobs(), up and sentinel_host.note_bot_alive())
    assert w.run(datetime(2026, 6, 8, 10, 0)) == []
    up.clear()
    said = w.run(datetime(2026, 6, 10, 9, 0))
    assert [at.day for at, _ in said] == [8, 9] and "docker compose restart bot" in said[0][1]
    up.append(True)
    assert len(recovered(w.run(datetime(2026, 6, 10, 13, 0)))) == 1


def test_a_container_that_slept_gets_its_time(world, monkeypatch):
    import sentinel_host
    w = world("docker", web=False)
    monkeypatch.setattr(sentinel_host, "time", w.clock)
    sentinel_host.note_bot_alive()
    w.run(datetime(2026, 6, 8, 0, 5))
    w.asleep(9 * 3600)
    said = w.run(w.now().replace(tzinfo=None) + timedelta(minutes=5))
    assert len(said) == 1 and "restart bot" not in said[0][1], "the missed briefing alone"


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
    assert len(recovered(w.run(datetime(2026, 6, 18), every=1800))) == 1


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
