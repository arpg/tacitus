"""Dead-man's switch for the EA system.

Runs as the owner every 10 minutes, from the schedule each install gets
(scripts/install/install_plan.py: the owner's crontab, or the scheduler
container's), independent of the chat bot process and the run-agent.sh
pipeline it monitors. No model tokens. Alerts ONLY when something is wrong
(plus one message that all is well when a problem clears).

The bot's internal watchdog can only protect a *running* process, and a
cron failure only lands in a log file. This sentinel is the outside
observer of both.

A check asks what its kind of computer has (sentinel_host.py: systemd,
launchd or the containers) and says "check does not apply" where there is
nothing to ask. A new install's first day gives no alert for a sign-in that
is not made yet (_SIGN_IN_CHECK) or a run that failed for want of it.

Checks:
  1.  the bot runs                          (systemctl, launchctl, or in Docker
                                              its web chat, else the time its
                                              loop writes)
  2.  the bot starts with the computer      (catches "disabled" BEFORE reboot)
  3.  no stale user-level bot unit running  (duplicate Socket Mode consumer)
  4.  the last morning briefing due posted  (agent-post-success.json marker)
  5.  the last afternoon catch-up due posted
  6.  weekly audit posted in last 8 days
  7.  cron heartbeat                        (ledger-sync.log mtime, 15-min job)
  8.  recent hard failures in agent logs    (FATAL / RETRY ALSO FAILED / ...)
  9.  deferred-posts queue not stuck        (flush cron broken)
  10. installed crontab matches crontab.master
  11. circuit breakers not stuck open       (external service down)
  12. resident tmux Claude pane alive        (when resident mode on)
  13. the sign-in of each hosted model set up here: ea-bot's Claude, ea-bot's
      Codex, and the owner's own Claude or Codex, whichever sorts the mail
  14. Outlook sign-in renews                 (the ledger sync's last run got a token)
  15. the mail mediator runs                 (when mail mediation is on)
  16. the pause can be read                 (else no chat message is answered
                                              and no scheduled run starts)
  17. the ledger's parts column and guards   (added or put back here as on
                                              every open; alerts when they
                                              cannot be)

Alerting:
  - The status light's plain words for each problem first (status_light.
    SENTINEL_WORDS), and the technical detail on one line under them
    (_alert_text). The message that all is well names the same titles.
  - One consolidated message to the 'ea-assistant' webhook, bypassing the
    quiet-hours deferral queue (the sentinel must not depend on the flush
    cron it monitors).
  - If the primary webhook fails: retry once, then fall back to the
    'personal' webhook with a prefix. A stopped bot, or an alert that no
    channel took, also goes to the owner's phone push where one is set up
    (push_notify.py). An alert that reached nobody is tried again on the
    next runs, then once an hour (_alert_due). Each try appends a JSONL
    record to ~/.ea-private/logs/sentinel.log. Never raises uncaught.
  - Two schedules that run it (the installer's line and one of the owner's
    own) share one state and one lock, so they give one alert.
  - Anti-spam: each problem has a key (_problem_keys: the check's name and
    a digest of what failed, without ages, run times or an outage's changing
    error), kept in sentinel-state.json (log_paths.sentinel_dir()). A key
    that is not known alerts at once; one that went away does not; while
    anything fails, one alert each REALERT_HOURS. A problem that goes away
    stays known for KNOWN_S; when none is known any more, one all-clear is
    posted and the state is reset. A missed report fails until it posts or
    the next one is due (_report_check).
  - A check that got no answer (_NoAnswer) keeps its last failure: only an
    answer ends one. While the assistant is paused no check runs, and a
    report due in a pause is not missed (_in_pause).
  - Every run also writes its results (results.json beside the state, mode
    0600): each check, when each failing one began, and the checks that
    recovered in the last two days. The web chat's status light reads it
    (preprocessor/status_light.py), and on the web chat the light carries
    the alert instead of a post, one history entry per failing check from
    its start to its recovery (chat_notify, `light`; in debug mode the
    health room logs the post too).

Usage:
    python3 preprocessor/sentinel.py check [--json] [--force-alert]
    python3 preprocessor/sentinel.py status
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import re
import os
import shutil
import subprocess
import sys
import time
from datetime import date, datetime, time as clock, timedelta, timezone
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

EA_DIR = Path(os.environ.get("EA_DIR", str(Path.home() / ".ea")))
# Anti-spam state lives OUTSIDE ~/.ea/state on purpose: that directory is
# group-writable by ea-bot (the LLM-driven user), and whoever can write
# this file can suppress sentinel alerts by forging the fingerprint +
# last_alert_ts. log_paths.sentinel_dir is in the owner's private space,
# which ea-bot cannot traverse. The two files are assigned below, after the
# import.
POST_SUCCESS_FILE = EA_DIR / "state" / "agent-post-success.json"
LAST_RUN_FILE = EA_DIR / "state" / "agent-last-run.json"
DEFERRED_FILE = EA_DIR / "state" / "deferred-posts.json"
from log_paths import owner_log, owner_log_dir, bot_log_path, sentinel_dir  # noqa: E402
import owner_trust  # noqa: E402
import sentinel_host  # noqa: E402
STATE_FILE = sentinel_dir() / "sentinel-state.json"
# Bootstrap anchor, apart from STATE_FILE because the anti-spam state is
# wiped on recovery and this must persist: when the sentinel first ran here,
# which every grace of a new install counts from, and when the bot's
# container first answered (check_service_active).
BOOTSTRAP_FILE = sentinel_dir() / "bootstrap.json"
# ledger-sync.log and sentinel.log are written only by owner processes (the
# cron redirect and sentinel itself), so they live in the owner-private log
# dir, out of ea-bot's reach. LOG_DIR still scans the shared dir, where
# run-agent.sh writes the per-run agent logs sentinel monitors (phase 2).
LEDGER_SYNC_LOG = owner_log("ledger-sync.log")
# The per-run agent logs and failed-attempt files sentinel scans are written
# by run-agent.sh (the owner) into the owner-private dir, so scan there.
LOG_DIR = owner_log_dir()
SENTINEL_LOG = owner_log("sentinel.log")
# The owner keeps the cron schedule as a file in the home directory
# (docs/SETUP.md "Cron schedule"); the sentinel runs as the owner.
CRONTAB_MASTER = Path(os.environ.get("EA_CRONTAB_MASTER") or str(Path.home() / "crontab.master"))

def _bot_unit() -> str:
    """The bot's system unit: ea-chat-bot.service, or ea-slack-bot.service
    on a host where deploy/rename-chat-bot.sh has not run yet."""
    for unit in ("ea-chat-bot.service", "ea-slack-bot.service"):
        try:
            r = subprocess.run(["systemctl", "cat", unit], capture_output=True, timeout=10)
            if r.returncode == 0:
                return unit
        except Exception:
            pass
    return "ea-chat-bot.service"


SERVICE = _bot_unit()
# One reminder a day while anything still fails. A new problem, also a
# different failure of a check that fails already, does not wait for it.
REALERT_HOURS = 24
HEARTBEAT_MAX_AGE_MIN = 45      # ledger_sync runs every 15 min
DEFERRED_MAX_AGE_H = 12
WEEKLY_MAX_AGE_DAYS = 8
# The start of a hit for a failed-attempt file in check_recent_failures' detail.
FAILED_ATTEMPT = "failed-attempt file:"
# A failed run stays in view for as long as an alert is not repeated, so one
# failed run is one alert.
RECENT_H = REALERT_HOURS - 1
FAILURE_PATTERNS = ("FATAL", "RETRY ALSO FAILED", "OUTPUT VALIDATION FAILED")
MONITORED_AGENTS = ("morning-briefing", "afternoon-catchup", "weekly-audit")
# A service that restarts (an update, a deploy) is down for a few seconds:
# it is looked at again before it counts as stopped.
LOOKS, LOOK_WAIT_S = 3, 20
# A computer that slept or was off ran no job meanwhile: a job's log is old
# until the job has had this long, with no break in the sentinel's own runs.
RUN_GAP_S = 25 * 60
BREAKS_KEPT, PAUSES_KEPT = 10, 30
# An install's first day gives no alert for a sign-in, nor for a run that
# failed for want of one (check_recent_failures): the person may still be at
# the setup.
FIRST_DAY_H = 26
_SIGN_IN_CHECK = re.compile(r"(_login|sign_in)$")
# An alert that no channel took is tried again on the next runs, then once
# an hour.
QUICK_TRIES, SLOW_TRY_S = 6, 3600
# A problem that goes away and is back within this time is the same one, and
# its recovery is told after it (_known_problems).
KNOWN_S = 90 * 60
# The bot's runner logs this phrase when a turn met a lost login or a
# refused stored token (ea-chat-bot.py, _LOGIN_LOST_MARKERS).
BOT_LOG = "slack-bot.log"  # the older name; log_paths.bot_log_path picks the one in use
LOGIN_LOST_MARKER = "Claude login is gone"
LOGIN_LOST_WINDOW_MIN = 60
LOGIN_REFUSED = "a chat turn met a lost ea-bot Claude login"
# In a lost sign-in's detail while it stops nothing: Claude, where it is set
# up, takes the work of a Codex that is signed out, and a Claude that no work
# is set to is missed by none. Neither is said when the other sign-in is lost
# too. The status light then shows a warning, not a problem.
CODEX_COVERED = "Claude does that work meanwhile"
CLAUDE_SPARE = "no work is set to Claude now"
# graph_client.authenticate's words when a background run finds no token it
# can renew; the ledger sync prints them in its one JSON line per run.
GRAPH_SIGN_IN_MARKER = "Graph token expired and no refresh token available"
GRAPH_NO_SIGN_IN_MARKER = "No Outlook sign-in yet"
GRAPH_SIGN_IN_FIX = ("sign in again from the chat (say connect Outlook, then tap Sign in on its card; "
                     "preprocessor/outlook_signin.py), or as the owner in a terminal: python3 "
                     "preprocessor/graph_client.py (docs/AUTHENTICATION.md), or refresh the token an "
                     "owner plugin's auth source supplies")
# The words GmailBackend._svc raises when no Gmail token can be had; the
# ledger sync prints them in its one JSON error line. The line carries the
# account's address, so only the words are matched and no detail repeats it.
GMAIL_SIGN_IN_MARKER = "no Gmail sign-in for"
GMAIL_SIGN_IN_FIX = ("sign in again from the chat (connect Gmail <account>), or as the owner in a "
                     "terminal: python3 preprocessor/gmail_client.py --setup --email <account> "
                     "(docs/AUTHENTICATION.md)")
TAGGER_LOG = owner_log("mail-tagger.log")
TAGGER_MAX_AGE_MIN = 15         # the tagger runs every 2 minutes
# A tagger run line starts with its ISO time; its detail lines are indented
# and can name subjects, so only the shape of the last unindented line is read.
_TAGGER_RUN_LINE = re.compile(r"^\d{4}-\d\d-\d\dT\S+ (tagged=|mail_tagger: )")
_TAGGER_COUNTS = re.compile(r"^(\S+) tagged=(\d+) failed=(\d+)\b")
TAGS_REFUSED_RUNS, TAGS_REFUSED_S = 5, 3600
MEDIATOR_UNIT = "ea-mail-mediator"
# The recoveries results.json keeps, for the status light's history.
CLEARED_KEEP_S = 2 * 24 * 3600
CLEARED_MAX = 30


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _systemctl(*args: str) -> str:
    """Run systemctl, return stripped stdout ('' on any error)."""
    try:
        out = subprocess.run(
            ["systemctl", *args], capture_output=True, text=True, timeout=10
        )
        return (out.stdout or "").strip()
    except Exception:
        return ""


def _load_json(path: Path) -> dict:
    """A JSON object from one of sentinel's own files in the owner's home."""
    try:
        data = json.loads(path.read_text())
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _write(path: Path, data: dict) -> bool:
    """Whether one of sentinel's own files was replaced whole, mode 0600. A
    full disk leaves the old one as it is; the failure is logged."""
    try:
        import atomic_io
        atomic_io.write_json(path, data, mode=0o600)
        return True
    except Exception as e:
        _log_local({"ts": _iso(time.time()), "event": "not_written", "file": path.name, "error": str(e)[:200]})
        return False


def _read_shared(path: Path) -> str | None:
    """A file in the resident's space (~/.ea/state), read with the
    resident's access, so a link at its name hands sentinel nothing the
    resident could not read itself; None when absent or unreadable."""
    try:
        import resident_io
    except ImportError:
        from preprocessor import resident_io
    return resident_io.read_text(path)


def _load_shared_json(path: Path) -> dict:
    """_load_json for a file in the resident's space."""
    try:
        data = json.loads(_read_shared(path) or "{}")
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _local_now() -> datetime:
    """Now in the user's active timezone (home or travel)."""
    try:
        import quiet_hours
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo(quiet_hours.active_timezone()))
    except Exception:
        return datetime.now().astimezone()


def _marker(agent: str) -> dict:
    return _load_shared_json(POST_SUCCESS_FILE).get(agent) or {}


def _marker_age_hours(agent: str) -> float | None:
    ts = _marker(agent).get("ts")
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return (time.time() - dt.timestamp()) / 3600.0
    except Exception:
        return None


def _ea_enabled() -> bool:
    try:
        import ea_config
        return ea_config.is_ea_enabled()
    except Exception:
        return True  # fail toward monitoring; check_pause_readable reports it


def _bootstrap(key: str, stamp: bool = True) -> float | None:
    """The time `key` of the bootstrap file holds; stamped now when it holds
    none, unless `stamp` is off (then None)."""
    boot = _load_json(BOOTSTRAP_FILE)
    if not _number(boot.get(key)):
        if not stamp:
            return None
        boot[key] = time.time()
        _write(BOOTSTRAP_FILE, boot)
    return boot[key]


def _marker_system_age_hours() -> float:
    """Hours since the sentinel first ran on this install.

    Grace is per-AGENT, not per-FILE: the first agent to write the marker
    file must not end the grace for the others, whose keys are legitimately
    missing until they next run. A missing key is excusable until one full
    cycle of that agent has elapsed since the first run."""
    return (time.time() - _bootstrap("marker_first_seen_ts")) / 3600.0


def _running_file() -> Path:
    return STATE_FILE.parent / "running.json"


def _awake_clock() -> float | None:
    """Seconds this computer was awake since it started, or None."""
    try:
        return time.clock_gettime(getattr(time, "CLOCK_UPTIME_RAW", time.CLOCK_MONOTONIC))
    except (AttributeError, OSError):
        return None


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _spans(value) -> list[list[float]]:
    """The well-formed [from, to] pairs of a list in running.json."""
    return [p for p in (value if isinstance(value, list) else [])
            if isinstance(p, list) and len(p) == 2 and all(_number(t) for t in p)]


def _note_run(paused: bool = False) -> None:
    """Record this run, since when the runs come with no long break, and the
    last breaks and pauses as [from, to]. The time to the last run is a break
    when it is over RUN_GAP_S, unless the computer was awake all through it
    and the schedule runs the check that seldom: its last runs were as far
    apart. A pause lasts to the first run after it, and is no break."""
    now, awake, was = time.time(), _awake_clock(), _load_json(_running_file())
    last, since = was.get("last"), was.get("since")
    gaps = [g for g in was["gaps"] if _number(g)] if isinstance(was.get("gaps"), list) else []
    breaks, pauses = _spans(was.get("breaks")), _spans(was.get("pauses"))
    in_pause = was.get("paused") is True and bool(pauses)
    going = False
    if in_pause:
        pauses[-1][1] = now
    elif _number(last) and _number(since):
        gap = now - last
        stayed_awake = (awake is not None and _number(was.get("awake"))
                        and abs(gap - (awake - was["awake"])) < 60)
        going = 0 <= gap <= RUN_GAP_S or (stayed_awake and 0 <= gap <= max(gaps, default=0) + 120)
        gaps = (gaps + [gap])[-3:]
        if not going:
            breaks = (breaks + [[last, now]])[-BREAKS_KEPT:]
    if paused and not in_pause:
        pauses = (pauses + [[last if going else now, now]])[-PAUSES_KEPT:]
    _write(_running_file(), {"last": now, "since": since if going else now, "awake": awake, "gaps": gaps,
                             "breaks": breaks, "pauses": pauses, "paused": paused})


def _just_started() -> str:
    """The words for a job whose log says nothing yet: this computer started,
    woke, left a pause or got its schedule less than HEARTBEAT_MAX_AGE_MIN
    ago. "" after that, or with no record of the runs."""
    since = _load_json(_running_file()).get("since")
    if _number(since) and 0 <= time.time() - since < HEARTBEAT_MAX_AGE_MIN * 60:
        return "the schedule started a short time ago here; the jobs get time to run"
    return ""


class _NoAnswer(str):
    """The detail of a check that could not tell. It gives no alert by
    itself and ends none: run_checks keeps the check's last failure."""


def _unknown(detail: str) -> tuple[bool, str]:
    return True, _NoAnswer(detail)


def _last_failure(check: str) -> str | None:
    """The detail `check` failed with on the last run; None when it was well."""
    rows = _load_json(results_file()).get("results")
    return next((str(r.get("detail")) for r in (rows if isinstance(rows, list) else [])
                 if isinstance(r, dict) and r.get("check") == check and r.get("ok") is False), None)


# One full cycle per agent: a daily agent whose key is still missing 26h
# after the sentinel's first run has genuinely failed to post; before that,
# the key's absence just means that its first run is still to come.
GRACE_HOURS = {"morning-briefing": 26, "afternoon-catchup": 26,
               "weekly-audit": 8 * 24}


def _expected(agent: str) -> bool:
    """Whether this computer's schedule runs `agent`. One that posted before
    is still expected while reports have a schedule (another scheduler may
    run it), and so is every agent when the schedule cannot be read."""
    text = sentinel_host.schedule()
    if text is None or any(f"run-agent.sh {agent}" in line for line in _cron_lines(text)):
        return True
    if not _marker(agent):
        return False
    try:
        import ea_config
        return ea_config.get_report_schedule() != "none"
    except Exception:
        return True


def _ea_bot_logged_in() -> bool | None:
    """Whether ea-bot's Claude Code has a login, by the CLI's own word
    (claude_login.status). None when it gives no answer. The token itself
    is never read."""
    try:
        import claude_login
        return claude_login.status(claude_login.ASSISTANT).get("loggedIn")
    except Exception:
        return None


def _claude_signed_in_at() -> float | None:
    """When a sign-in from the chat last gave ea-bot's Claude its login
    (the owner-private record of hosted_signin.py); None without one."""
    try:
        import hosted_signin
        return hosted_signin.signed_in_at(None, "claude", "assistant")
    except Exception:
        return None


def _login_lost_in_bot_log(window_min: int = LOGIN_LOST_WINDOW_MIN) -> bool:
    """Whether a chat turn met a lost login within the window, by the
    bot's own log line. `claude auth status` reports a stored token as a
    login whatever the server says of it, so a refused token is seen
    here, on the first turn that hits it, and nowhere else. A line from
    before a sign-in in the chat says nothing of the login since."""
    path = bot_log_path(LOG_DIR)
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 400_000))
            tail = f.read().decode("utf-8", "replace")
    except OSError:
        return False
    cutoff = max(time.time() - window_min * 60, _claude_signed_in_at() or 0)
    for line in tail.splitlines():
        if LOGIN_LOST_MARKER not in line:
            continue
        try:
            ts = time.mktime(time.strptime(line[:19], "%Y-%m-%d %H:%M:%S"))
        except ValueError:
            continue
        if ts >= cutoff:
            return True
    return False


# ---------------------------------------------------------------------------
# Checks — each returns (ok: bool, detail: str), or _unknown(detail)
# ---------------------------------------------------------------------------

def _unit_state(unit: str) -> tuple[bool | None, str]:
    """A systemd unit's state, as sentinel_host answers for the other kinds
    of install."""
    if _systemctl("show", "-p", "LoadState", "--value", unit) == "not-found":
        return None, f"no {unit} on this computer; {sentinel_host.NOT_HERE}"
    state = _systemctl("is-active", unit)
    if not state:
        return None, "check skipped (systemctl gave no answer)"
    return state == "active", f"{unit} is {state}"


def _settled(look) -> tuple[bool | None, str]:
    """`look`'s answer, asked again while it says stopped: a restart lasts
    some seconds and is no fault."""
    for n in range(LOOKS):
        if n:
            time.sleep(LOOK_WAIT_S)
        state, detail = look()
        if state is not False:
            break
    return state, detail


def _bot_state() -> tuple[bool | None, str]:
    kind = sentinel_host.kind()
    if kind == "docker":
        since = _load_json(_running_file()).get("since")        # when this computer started or woke (_note_run)
        state, detail = sentinel_host.container_bot(since if _number(since) else 0)
        if (state is False and _bootstrap("bot_seen_ts", stamp=False) is None
                and _marker_system_age_hours() < FIRST_DAY_H):
            return None, "the bot's container has not answered yet on this install"
        return state, detail
    state, detail = sentinel_host.job_state("ea-chat-bot") if kind == "mac" else _unit_state(SERVICE)
    if state is False and not sentinel_host.mode_has_chat():
        return None, f"this mode has no chat; {sentinel_host.NOT_HERE}"
    return state, detail


def _not_down(detail: str) -> tuple[bool, str]:
    """The verdict on a service that is not known to be stopped: one whose
    manager gave no answer ("check skipped") is not known to run either."""
    return _unknown(detail) if "check skipped" in detail else (True, detail)


def check_service_active() -> tuple[bool, str]:
    """The bot runs, by this computer's own word: systemd, launchd, or in
    Docker the bot's container on the containers' network."""
    state, detail = _settled(_bot_state)
    if state and sentinel_host.kind() == "docker":
        _bootstrap("bot_seen_ts")
    if state is not False:
        return _not_down(detail)
    return (False, f"{detail}; the bot is NOT listening; fix: {sentinel_host.restart_step('ea-chat-bot')}")


def check_service_enabled() -> tuple[bool, str]:
    kind = sentinel_host.kind()
    if kind == "docker":
        return (True, f"Docker starts the bot again itself; {sentinel_host.NOT_HERE}")
    if kind == "mac":
        ok, detail = sentinel_host.job_at_boot("ea-chat-bot")
        return (False, detail + "; it will NOT survive a reboot") if ok is False else _not_down(detail)
    if _systemctl("show", "-p", "LoadState", "--value", SERVICE) == "not-found":
        return (True, f"no {SERVICE} on this computer; {sentinel_host.NOT_HERE}")
    state = _systemctl("is-enabled", SERVICE)
    if not state:
        return _unknown("check skipped (systemctl gave no answer)")
    if state != "enabled" and not sentinel_host.mode_has_chat():
        return (True, f"this mode has no chat; {sentinel_host.NOT_HERE}")
    return (state == "enabled",
            f"{SERVICE} is {state}" + ("" if state == "enabled"
                                       else "; it will NOT survive a reboot"))


def check_no_user_unit() -> tuple[bool, str]:
    if sentinel_host.kind() != "linux":
        return (True, f"no systemd here; {sentinel_host.NOT_HERE}")
    state = next((s for s in (_systemctl("--user", "is-active", u) for u in ("ea-chat-bot", "ea-slack-bot"))
                  if s == "active"), "")
    if state == "active":
        return (False, "stale USER-level ea-chat-bot unit is running — "
                       "duplicate Socket Mode consumer (2026-06-09 bug)")
    return (True, "no duplicate user-level bot")


def _covers(field: str, weekday: int) -> bool:
    """Whether a cron line's day-of-week field takes `weekday` (Monday 0).
    One that cannot be read takes every day."""
    names = {n: i for i, n in enumerate(("sun", "mon", "tue", "wed", "thu", "fri", "sat"))}
    try:
        for part in field.lower().split(","):
            span, _, step = part.partition("/")
            first, _, last = ("0-6" if span == "*" else span).partition("-")
            lo = int(names.get(first, first))
            hi = int(names.get(last, last)) if last else 7 if step else lo
            if any(d % 7 == (weekday + 1) % 7 for d in range(lo, hi + 1, int(step or 1))):
                return True
    except ValueError:
        return True
    return False


def _report_days(agent: str) -> set[int]:
    """The weekdays (Monday 0) `agent`'s report is due on: Monday to Friday,
    the weekend too with a daily report schedule, and of those the days this
    computer's schedule line has."""
    days = set(range(5))
    try:
        import ea_config
        if ea_config.get_report_schedule() == "daily":
            days = set(range(7))
    except Exception:
        pass
    fields = [line.split() for line in _cron_lines(sentinel_host.schedule() or "")
              if f"run-agent.sh {agent}" in line and not line.startswith("@")]
    if fields:
        days = {d for d in days if any(_covers(f[4], d) for f in fields if len(f) > 5)}
    return days


def _run_hour(agent: str, day: date, now: datetime) -> float:
    """The time of the hour `agent` runs on `day`."""
    if agent == "morning-briefing":
        import quiet_hours
        at = datetime.combine(day, clock(), tzinfo=now.tzinfo)
        at = at.replace(hour=quiet_hours._effective_hour(agent, quiet_hours.DEFAULT_AGENT_HOURS[agent], at))
    else:
        at = datetime.combine(day, clock(AGENT_HOURS[agent]))       # by the computer's own clock
    return time.time() - (now.timestamp() - at.timestamp())


# The hours of the schedule's own lines (scripts/install/install_plan.py).
AGENT_HOURS = {"afternoon-catchup": 15, "weekly-audit": 20}


def _in(spans: str, agent: str, day: date, now: datetime) -> bool:
    """Whether one of running.json's `spans` holds a part of the hour
    `agent` runs on `day`."""
    try:
        start = _run_hour(agent, day, now)
        return any(a < start + 3600 and b > start for a, b in _spans(_load_json(_running_file()).get(spans)))
    except Exception:
        return False


def _was_off(agent: str, day: date, now: datetime) -> bool:
    """The computer was off or asleep then, or its containers were stopped."""
    return _in("breaks", agent, day, now)


def _in_pause(agent: str, day: date, now: datetime) -> bool:
    """The owner had paused the assistant then."""
    return _in("pauses", agent, day, now)


def _report_check(check: str, agent: str, words: str, hour: int, missed) -> tuple[bool, str]:
    """A daily report, judged from `hour` local on each day it is due. The
    verdict then stands until the report posts or the next one is due: a
    missed one does not get well at midnight. One due in a pause is not
    missed. `missed(day)` answers for a due day with no post."""
    now, days = _local_now(), _report_days(agent)
    due = now.date()
    waiting = (f"weekend: {words} not expected" if now.weekday() >= 5 and now.weekday() not in days
               else f"{words} not expected today" if now.weekday() not in days
               else f"before {hour:02d}:00 local ({now:%H:%M}): {words} not due yet" if now.hour < hour else "")
    if waiting:
        back = [due - timedelta(days=n) for n in range(1, 8)]
        due = next((d for d in back if d.weekday() in days), None)
        was = _last_failure(check)
        if (due is None or was is None or str(_marker(agent).get("date") or "") >= due.isoformat()
                or _in_pause(agent, due, now)):
            return (True, waiting)
        return (False, was)
    if str(_marker(agent).get("date") or "") == due.isoformat():
        return (True, f"{words} posted today")
    if _in_pause(agent, due, now):
        return (True, f"the assistant was paused when the {words} was due")
    # A new install's grace counts to the hour the report was due, so the one
    # that fell in its first day is excused all day long.
    if not _marker(agent) and (_marker_system_age_hours()
                               - (now - now.replace(hour=hour, minute=0)).total_seconds() / 3600
                               < GRACE_HOURS[agent]):
        return (True, f"no {words} yet (new install, first {GRACE_HOURS[agent]}h: grace)")
    return missed(due)


def check_briefing_posted() -> tuple[bool, str]:
    agent = "morning-briefing"
    if not _expected(agent):
        return (True, f"no briefing on this computer's schedule; {sentinel_host.NOT_HERE}")

    def missed(day: date) -> tuple[bool, str]:
        # Distinguish "ran but post failed" from "never ran" via the 4AM gate
        # marker that quiet_hours.due_local writes when the run starts.
        if _load_shared_json(LAST_RUN_FILE).get(agent) == day.isoformat():
            return (False, "the last morning briefing due RAN but the chat post never "
                           "succeeded (check run-agent logs)")
        if _was_off(agent, day, _local_now()):
            return (False, "the last morning briefing due did not run: this computer was off or "
                           "asleep, or its containers were stopped, at the hour it runs")
        return (False, "the last morning briefing due NEVER RAN (cron or 4AM-local gate problem)")

    return _report_check("briefing_posted", agent, "morning briefing", 9, missed)


def check_afternoon_posted() -> tuple[bool, str]:
    agent = "afternoon-catchup"
    if not _expected(agent):
        return (True, f"no afternoon update on this computer's schedule; {sentinel_host.NOT_HERE}")

    def missed(day: date) -> tuple[bool, str]:
        # A post still held in the quiet-hours deferral queue is the
        # deferred-queue check's concern, not a missed-catch-up alarm.
        try:
            if DEFERRED_FILE.exists() and json.loads(_read_shared(DEFERRED_FILE) or "[]"):
                return (True, "afternoon catch-up held in quiet-hours deferral "
                              "queue (see deferred-queue check)")
        except Exception:
            pass
        if _was_off(agent, day, _local_now()):
            return (False, "the last afternoon catch-up due did not run: this computer was off or "
                           "asleep, or its containers were stopped, at the hour it runs")
        return (False, "the last afternoon catch-up due did not post")

    # The catch-up runs at 15:00 by the computer's clock; travel and quiet
    # hours can push its post into the local evening, so it is late from 18:00.
    return _report_check("afternoon_posted", agent, "afternoon catch-up", 18, missed)


def check_weekly_audit() -> tuple[bool, str]:
    if not _expected("weekly-audit"):
        return (True, f"no weekly review on this computer's schedule; {sentinel_host.NOT_HERE}")
    # Each of the last Sundays whose run fell in a pause gives it a week more.
    now, paused = _local_now(), 0
    sunday = now.date() - timedelta(days=(now.weekday() + 1) % 7 or (7 if now.hour < 20 else 0))
    while paused < 5 and _in_pause("weekly-audit", sunday - timedelta(weeks=paused), now):
        paused += 1
    more = paused * 7 * 24
    age = _marker_age_hours("weekly-audit")
    if age is not None and age <= WEEKLY_MAX_AGE_DAYS * 24 + more:
        return (True, f"weekly audit posted {age / 24:.1f}d ago")
    if age is None and _marker_system_age_hours() < GRACE_HOURS["weekly-audit"] + more:
        return (True, "no weekly review yet (new install, first 8d: grace)")
    return (False, "weekly audit not posted in the last "
                   f"{WEEKLY_MAX_AGE_DAYS} days "
                   f"({'no marker' if age is None else f'{age / 24:.0f}d old'})")


def check_cron_heartbeat() -> tuple[bool, str]:
    if not LEDGER_SYNC_LOG.exists():
        if _just_started():
            return _unknown(_just_started())
        return (False, "ledger-sync.log missing — cron canary has never run")
    age_min = (time.time() - LEDGER_SYNC_LOG.stat().st_mtime) / 60.0
    if age_min <= HEARTBEAT_MAX_AGE_MIN:
        return (True, f"cron heartbeat ok (ledger-sync {age_min:.0f}m ago)")
    if _just_started():
        return _unknown(_just_started())
    return (False, f"cron heartbeat STALE — ledger-sync.log untouched for "
                   f"{age_min:.0f}m (15-min job; is cron running / crontab "
                   f"installed?)")


def check_recent_failures() -> tuple[bool, str]:
    # A new install's first day is no fault: a run in it can fail for want of
    # a sign-in. The files of that day never count, not even on the next one.
    cutoff = max(time.time() - RECENT_H * 3600,
                 _bootstrap("marker_first_seen_ts") + FIRST_DAY_H * 3600)
    hits: list[str] = []
    try:
        for f in LOG_DIR.iterdir():
            if f.stat().st_mtime < cutoff:
                continue
            name = f.name
            if name.endswith(".txt") and "-failed-attempt-" in name:
                hits.append(f"{FAILED_ATTEMPT} {name}")
                continue
            if not (name.endswith(".log")
                    and name.startswith(MONITORED_AGENTS)):
                continue
            try:
                tail = f.read_text(errors="replace")[-20000:]
            except Exception:
                continue
            for pat in FAILURE_PATTERNS:
                if pat in tail:
                    hits.append(f"{name}: contains '{pat}'")
                    break
    except Exception as e:
        return _unknown(f"log scan skipped ({e})")
    if hits:
        # Failed-attempt files first: the status light shows only these. Then
        # one hit of each kind before a second one, so the first five name all.
        kinds = [_failure_kind(h) for h in hits]
        order = sorted(range(len(hits)), key=lambda i: (not hits[i].startswith(FAILED_ATTEMPT),
                                                        kinds[:i].count(kinds[i])))
        return (False, "agent failures in the last day: " + "; ".join(hits[i] for i in order[:5]))
    return (True, "no hard failures in agent logs in the last day")


def _failure_kind(hit: str) -> str:
    """The agent and the kind of failure of one hit, without the run's time."""
    return re.sub(r"-?\d[\d-]*", "", hit)


def check_deferred_queue() -> tuple[bool, str]:
    if not DEFERRED_FILE.exists():
        return (True, "no deferred-posts queue")
    text = _read_shared(DEFERRED_FILE)
    if text is None:
        return (False, "deferred-posts.json could not be read with the resident's access")
    try:
        queue = json.loads(text)
    except Exception:
        return (False, "deferred-posts.json is corrupt (unparseable JSON)")
    if not queue:
        return (True, "deferred-posts queue empty")
    age_h = (time.time() - DEFERRED_FILE.stat().st_mtime) / 3600.0
    if age_h <= DEFERRED_MAX_AGE_H:
        return (True, f"deferred queue has {len(queue)} item(s), "
                      f"{age_h:.1f}h old — within limits")
    if _just_started():
        return _unknown(_just_started())
    return (False, f"deferred-posts queue STUCK: {len(queue)} item(s), "
                   f"untouched for {age_h:.0f}h — quiet-hours flush cron "
                   f"broken?")


# Cron lines a self-managing tool rewrites on its own schedule (e.g. the
# hf-trial tool tags every entry it owns with "# hft-managed"). Those change
# without a crontab.master update by design, so they are NOT config drift.
# Excluding them keeps the drift check meaningful for the crons that are
# supposed to stay tracked (EA jobs, manually-added watchers, etc.).
_CRON_SELF_MANAGED_MARKERS = ("# hft-managed",)


def _cron_lines(text: str) -> set[str]:
    """Active (non-comment, non-empty, non-env) cron lines, normalized.
    Self-managed lines (see _CRON_SELF_MANAGED_MARKERS) are skipped so a tool
    rewriting its own schedule does not register as crontab drift."""
    out = set()
    for line in text.splitlines():
        s = " ".join(line.split())
        if not s or s.startswith("#"):
            continue
        if any(m in s for m in _CRON_SELF_MANAGED_MARKERS):
            continue
        out.add(s)
    return out


# The owner's git checkout (EA_REPO_DIR), default: the tree this file is in.
REPO_DIR = Path(os.environ.get("EA_REPO_DIR") or str(Path(__file__).resolve().parents[1]))
DEPLOY_DIR = owner_trust.resident_home() / "ea-system"
BOT_INSTANCE_FILE = owner_trust.resident_home() / ".ea" / "state" / "bot-instance.json"
# The deploy hook's stamp while it waits for in-flight dispatches before
# the restart; the instance is behind the deployed tree on purpose then.
DEPLOY_PENDING_FILE = owner_trust.private_dir() / "deploy-pending.json"
DEPLOY_PENDING_MAX_S = 25 * 60   # the hook waits up to 20 minutes


def _deploy_pending(deployed_head: str) -> float | None:
    """Seconds the deploy hook has been waiting to restart the bot onto
    `deployed_head`, or None when no restart is pending (no stamp, a
    stamp for another commit, or one older than the hook's wait)."""
    try:
        d = json.loads(DEPLOY_PENDING_FILE.read_text())
        age = time.time() - float(d.get("since") or 0)
    except Exception:
        return None
    if str(d.get("commit") or "") != deployed_head or not 0 <= age <= DEPLOY_PENDING_MAX_S:
        return None
    return age


def _open_dir_nofollow(path: Path) -> int:
    """A descriptor for `path`, walked from / without following a link at
    any component; raises OSError otherwise."""
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for comp in str(path).strip("/").split("/"):
            nxt = os.open(comp, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                          dir_fd=fd)
            os.close(fd)
            fd = nxt
    except BaseException:
        os.close(fd)
        raise
    return fd


_UNSAFE_WHY = ""


def _owner_only(st: os.stat_result) -> bool:
    return st.st_uid == os.geteuid() and not (st.st_mode & 0o022)


def _git_in_deploy_tree(*args: str) -> subprocess.CompletedProcess | None:
    """git in the lanes' copy, with the deploy hook's check: the tree and
    its .git are real directories this user owns that no one else can
    write, reached without following a link; git runs in the checked
    directory itself (by descriptor) with every GIT_* variable cleared.
    None when the check fails, since the tree sits in the resident's home
    and git takes its configuration from it."""
    global _UNSAFE_WHY
    _UNSAFE_WHY = ""
    try:
        fd = _open_dir_nofollow(DEPLOY_DIR)
    except OSError as e:
        _UNSAFE_WHY = f"cannot open {DEPLOY_DIR} without following a link: {e}"
        return None
    try:
        import stat as _stat
        tree_st = os.fstat(fd)
        try:
            git_st = os.stat(".git", dir_fd=fd, follow_symlinks=False)
        except OSError as e:
            _UNSAFE_WHY = f".git: {e}"
            return None
        for name, st in ((".", tree_st), (".git", git_st)):
            if not _stat.S_ISDIR(st.st_mode):
                _UNSAFE_WHY = f"{name} is not a directory"
                return None
            if st.st_uid != os.geteuid():
                _UNSAFE_WHY = f"{name} is owned by uid {st.st_uid}, not {os.geteuid()}"
                return None
            if st.st_mode & 0o022:
                _UNSAFE_WHY = f"{name} is writable by others (mode {oct(_stat.S_IMODE(st.st_mode))})"
                return None
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        return subprocess.run(["git", "--git-dir=.git", "--work-tree=.", *args],
                              capture_output=True, text=True, timeout=10, env=env,
                              pass_fds=(fd,), preexec_fn=lambda: os.fchdir(fd))
    except OSError:
        return None
    finally:
        os.close(fd)


def check_deploy_integrity() -> tuple[bool, str]:
    """repo HEAD == deployed HEAD == the commit the RUNNING bot loaded.

    A running process can be many commits behind what everyone believes
    is live: a fix lands in the repo, and either the deploy or the restart
    never happens. Any of the three legs drifting is a page."""
    if sentinel_host.kind() == "docker":
        return (True, f"the code is the container's image; {sentinel_host.NOT_HERE}")
    if not os.path.lexists(DEPLOY_DIR) and _marker_system_age_hours() < FIRST_DAY_H:
        return (True, f"no {DEPLOY_DIR} yet (new install)")
    try:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        repo_head = subprocess.run(["git", "-C", str(REPO_DIR), "rev-parse", "--short", "HEAD"],
                                   capture_output=True, text=True, timeout=10,
                                   env=env).stdout.strip()
        r = _git_in_deploy_tree("rev-parse", "--short", "HEAD")
    except Exception as e:
        return _unknown(f"deploy-integrity check skipped (git error: {e})")
    if r is None:
        return (False, f"DEPLOY TREE UNSAFE ({_UNSAFE_WHY}): {DEPLOY_DIR} or its .git is not a real "
                       f"directory owned by {os.getenv('USER') or 'the owner'} and "
                       f"writable by no one else; the deploy hook refuses it too")
    deployed_head = r.stdout.strip()
    release = _updater_release()
    if release is not None:
        # The updater's release layout (docs/updates.md): the release it
        # installed is what ea-bot's copy must match, not the owner's
        # checkout, which no longer deploys.
        repo_head = (deployed_head if release and deployed_head
                     and (deployed_head.startswith(release) or release.startswith(deployed_head))
                     else release)
    if not repo_head or not deployed_head:
        return _unknown("deploy-integrity check skipped (unreadable HEADs)")
    if repo_head != deployed_head:
        return (False, f"DEPLOY DRIFT: repo HEAD {repo_head} != deployed "
                       f"{deployed_head} — a commit did not deploy "
                       f"(failed fetch? non-commit ref move?)")
    try:
        inst = json.loads(_read_shared(BOT_INSTANCE_FILE) or "")
    except Exception:
        return (True, f"repo==deployed at {repo_head}; no bot-instance stamp "
                      f"yet (pre-stamp bot or fresh install)")
    inst_commit = inst.get("commit") if isinstance(inst, dict) else None
    if not (isinstance(inst_commit, str) and _COMMIT.fullmatch(inst_commit)):
        return (True, f"repo==deployed at {repo_head}; the bot-instance stamp holds no commit id")
    if inst_commit != deployed_head:
        # The deploy hook restarts the bot only when code the process
        # holds in memory changed; skills, docs, CLAUDE.md, config
        # templates and tests are read per dispatch from the deployed
        # tree. A docs-only commit therefore leaves the instance one
        # commit behind by design, and that is not a page.
        if _runtime_unchanged_between(inst_commit, deployed_head):
            return (True, f"deploy integrity OK: instance {inst_commit} is behind "
                          f"deployed {deployed_head} by non-runtime files only "
                          f"(read per dispatch, no restart needed)")
        pending = _deploy_pending(deployed_head)
        if pending is not None:
            return (True, f"restart pending: the deploy hook has waited {int(pending)}s "
                          f"for in-flight dispatches before restarting onto "
                          f"{deployed_head} (instance still {inst_commit}; "
                          f"no action needed)")
        return (False, f"STALE BOT INSTANCE: running {inst_commit} but "
                       f"deployed is {deployed_head} — restart failed or "
                       f"orphan process survived. "
                       f"`{sentinel_host.restart_step('ea-chat-bot')}`")
    return (True, f"deploy integrity OK: repo==deployed==instance "
                  f"@ {repo_head}")


# A commit id as the bot's stamp gives it. The stamp is in the resident's
# space, so its shape is checked before git or an alert gets it.
_COMMIT = re.compile(r"[0-9a-f]{7,40}")


def _updater_release(live: Path | None = None) -> str | None:
    """The short commit of the release the updater installed, when the
    services' tree is its release layout (a link, docs/updates.md); None
    for a plain tree, which the deploy hook keeps at the checkout's HEAD."""
    live = live or Path(os.environ.get("EA_LIVE_DIR") or "/opt/ea-system")
    if not live.is_symlink():
        return None
    try:
        return (live / ".deployed-commit").read_text().strip()
    except OSError:
        return ""


# The files whose change means the running process is stale. The deploy
# hook (.githooks/post-commit) decides a restart with the same pattern;
# it is read from there so the two cannot drift, with this copy as the
# fallback when the hook is unreadable.
_RUNTIME_PATTERN_FALLBACK = (r"^(ea-chat-bot\.py|preprocessor/.*\.py|botcore/botcore/.*\.py|"
                             r"scripts/disallowed-tools[^/]*\.txt|requirements\.txt)$")


def _runtime_pattern() -> str:
    try:
        hook = (REPO_DIR / ".githooks" / "post-commit").read_text()
        m = re.search(r"grep -E '(\^\(.*?\)\$)'", hook)
        if m:
            return m.group(1)
    except Exception:
        pass
    return _RUNTIME_PATTERN_FALLBACK


def _runtime_unchanged_between(old: str, new: str) -> bool:
    """True when no runtime file differs between two commits of the
    deployed tree. Unknown commits (a rebase, a shallow clone) read as
    changed, so the page still fires when in doubt."""
    r = _git_in_deploy_tree("diff", "--name-only", "--end-of-options", old, new)
    if r is None or r.returncode != 0:
        return False
    pat = re.compile(_runtime_pattern())
    return not any(pat.match(line.strip()) for line in r.stdout.splitlines()
                   if line.strip())


def _cron_brief(line: str, width: int = 90) -> str:
    """A cron line fit for a chat alert: KEY=value tokens redacted (a line
    can carry a credential), the EA checkout path shortened, cut to width.
    Enough to tell which job moved, so the fix can go the right way."""
    brief = re.sub(r"(\b[A-Za-z_][A-Za-z0-9_]*=)\S+", r"\1…", line)
    brief = brief.replace(str(REPO_DIR) + "/", "…/")
    return brief if len(brief) <= width else brief[:width - 1] + "…"


def check_crontab_drift() -> tuple[bool, str]:
    if not CRONTAB_MASTER.exists():
        return (True, "crontab.master not found — drift check skipped")
    try:
        installed = subprocess.run(["crontab", "-l"], capture_output=True,
                                   text=True, timeout=10).stdout
    except Exception as e:
        return _unknown(f"crontab -l failed ({e}) — drift check skipped")
    a, b = _cron_lines(installed), _cron_lines(CRONTAB_MASTER.read_text())
    if a == b:
        return (True, "installed crontab matches crontab.master")
    only_installed, only_master = sorted(a - b), sorted(b - a)
    shown = "".join(f"\n  + installed: {_cron_brief(x)}" for x in only_installed[:3])
    shown += "".join(f"\n  - master: {_cron_brief(x)}" for x in only_master[:3])
    return (False, f"crontab DRIFT: {len(only_installed)} line(s) only installed, "
                   f"{len(only_master)} only in master:{shown}\n"
                   f"  If the installed lines are the intended ones, "
                   f"`crontab -l > {CRONTAB_MASTER}`; if master is, "
                   f"`crontab {CRONTAB_MASTER}`.")


def check_circuit_breakers() -> tuple[bool, str]:
    try:
        import retry_policy
        open_now = retry_policy.open_breakers()
    except Exception as e:
        return _unknown(f"breaker check skipped ({e})")
    graph_keys = set(getattr(retry_policy, "GRAPH_BREAKERS", {}).values())
    now = time.time()
    young = [b for b in open_now if b["service"] in graph_keys and b.get("since")
             and now - b["since"] < GRAPH_OPEN_GRACE_S]
    open_now = [b for b in open_now if b not in young]
    if not open_now:
        if young:
            return (True, f"{', '.join(b['service'] for b in young)} open less than "
                          f"{GRAPH_OPEN_GRACE_S // 60} min; no alert yet")
        return (True, "no open circuit breakers")
    # The breakers' file is in the resident's space: the detail holds a
    # service's plain name and one of a fixed set of error kinds, no other
    # text of the file.
    names = ", ".join(
        f"{_service_name(b['service'])} ({_error_kind(b.get('last_error'))})" for b in open_now)
    graph = frozenset(b["service"] for b in open_now if b["service"] in graph_keys)
    others = [_service_name(b["service"]) for b in open_now if b["service"] not in graph_keys]
    notes = []
    if graph:
        notes.append(_GRAPH_OPEN_TEXT.get(graph, _OTHER_OPEN_TEXT))
    if others:
        notes.append(_OTHER_OPEN_TEXT)
    if len(notes) > 1:
        notes = [f"mail: {notes[0]}", f"{', '.join(others)}: {notes[1]}"]
    return (False, f"circuit breaker OPEN: {names} — " + ". ".join(notes))


# A Graph breaker opens in Microsoft's short 502 and 504 bursts, which
# clear by themselves: it alerts once it has stayed open this long since
# the outage's first opening (the entry's `since`). An entry without one
# (written before the stamp) alerts at once, as other breakers do.
GRAPH_OPEN_GRACE_S = 30 * 60

# What an open breaker means for its callers. The two Graph lanes differ
# (retry_policy.GRAPH_BREAKERS): an open interactive breaker gives each of
# the owner's mail actions one attempt, and an open background breaker
# fails the cron jobs fast. Each lane counts only its own failures.
_OTHER_OPEN_TEXT = "external service down; calls are failing fast"
_GRAPH_OPEN_TEXT = {
    frozenset({"graph"}): "the owner's own mail actions still try once each",
    frozenset({"graph-background"}): "background mail jobs are failing fast",
    frozenset({"graph", "graph-background"}):
        "background mail jobs wait while the owner's own mail actions "
        "still try once each",
}


def _service_name(service) -> str:
    """A breaker's service as an alert shows it: a plain name, or a fixed word."""
    return service if re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", str(service)) else "unnamed-service"


def _error_kind(error) -> str:
    """The kind of a breaker's last error, one of a fixed set: 'HTTP 429',
    'timeout', 'connection' or 'other'. A server error's code is one kind,
    'HTTP 5xx': an outage answers 502, 503 and 504 in turn."""
    text = str(error or "")[:300]
    code = re.search(r"\bHTTP (?:Error )?([1-5]\d\d)\b", text, re.I | re.A)
    if code:
        return "HTTP 5xx" if code[1][0] == "5" else f"HTTP {code[1]}"
    if re.search(r"time[d]?[ -]?out", text, re.I):
        return "timeout"
    if re.search(r"connect|refused|unreachable|resolv|reset by", text, re.I):
        return "connection"
    return "other"


def check_resident_pane() -> tuple[bool, str]:
    """Resident tmux Claude pane: when resident_mode is on the pane should
    exist. The bot auto-heals via ensure() per dispatch, so a persistent
    DOWN here means ensure is failing (sudo grant, claude boot error) and
    dispatches are silently falling back."""
    try:
        import resident_bridge
        if not resident_bridge.enabled():
            return (True, "resident mode disabled")
        if not resident_bridge.session_id():
            return (True, f"no resident pane was started here; {sentinel_host.NOT_HERE}")
        if resident_bridge.pane_alive():
            return (True, "resident pane alive")
        return (False, "resident pane DOWN — dispatches falling back to "
                       "per-thread sessions; heal: "
                       "scripts/ea-resident-pane.sh ensure")
    except Exception as e:
        return _unknown(f"resident check skipped ({e})")


def _models_watched() -> list[str] | None:
    """The hosted models whose sign-in is asked for here
    (model_routing.watched); None when that cannot be read."""
    try:
        import model_routing
        return model_routing.watched()
    except Exception:
        return None


def _not_watched(model: str) -> tuple[bool, str] | None:
    """The answer of a sign-in check where `model` has no work; None where
    its sign-in is asked for."""
    up = _models_watched()
    if up is None:
        return _unknown("sign-in check skipped (the models set up here cannot be read)")
    return None if model in up else (True, f"{model.capitalize()} is not set up here; check does not apply")


def _is_here(model: str) -> bool:
    """This computer shows `model` as set up, by the record or by what is
    on it. A computer that shows none is a no, where model_routing.set_up
    names every model."""
    try:
        import model_routing
        return bool(model_routing.hosted_ready().get(model))
    except Exception:
        return False


def _claude_covers(account: str) -> bool:
    """Claude does the work of `account`'s Codex now: it is set up here, and
    the sign-in that it would use is not known to be lost. That is ea-bot's
    for its own work, and the owner's for the mail that the owner's account
    sorts."""
    import codex_login as cl
    if not _is_here("claude"):
        return False
    if account == cl.ASSISTANT:
        return _claude_login()[0]
    import claude_cli
    import claude_login
    return claude_cli.owner_signed_in() is not False and not claude_login.owner_refused()


def _codex_login(account: str) -> tuple[bool, str]:
    """`account`'s Codex sign-in (codex_login.state). An answer that did
    not come says nothing, and a spent limit or an outage is not a
    sign-out, so neither one alerts. The words are the same on each run:
    a change in them is a new alert (_fingerprint_detail)."""
    import codex_login as cl
    found = cl.state(account)
    if found == cl.SIGNED_IN:
        return (True, "Codex login present (codex login status)")
    if found == cl.UNKNOWN:
        return _unknown("Codex login check skipped (codex login status gave no answer)")
    covered = f" {CODEX_COVERED};" if _claude_covers(account) else ""
    return (False, f"{cl.words(account, found)};{covered} fix: {cl.sign_in_command(account)} "
                   "(it prints a link and a code to type there)")


def check_ea_bot_codex_login() -> tuple[bool, str]:
    """ea-bot's Codex sign-in, the one the chat turns and scheduled runs on
    Codex use, where Codex is set up here."""
    if out := _not_watched("codex"):
        return out
    import codex_login
    return _codex_login(codex_login.ASSISTANT)


def check_owner_codex_login() -> tuple[bool, str]:
    """The owner's own Codex sign-in, where that Codex sorts the mail."""
    if out := _not_watched("codex"):
        return out
    import codex_login
    if not codex_login.owner_used():
        return (True, "the owner's own Codex has no work here; check does not apply")
    return _codex_login(codex_login.OWNER)


def check_owner_claude_login() -> tuple[bool, str]:
    """The owner's own Claude sign-in, where that Claude sorts the mail. The
    mail tagger's last run says it (claude_login.owner_refused), so no run
    starts here, on any kind of install. The words are the same on each run."""
    if out := _not_watched("claude"):
        return out
    import claude_login as cl
    if not cl.owner_used():
        return (True, "the owner's own Claude has no work here; check does not apply")
    if not cl.owner_refused():
        return (True, "no run of the owner's own Claude was turned away for its sign-in")
    return (False, "your own Claude, which sorts your mail, is signed out (the last run was turned away for "
                   "its sign-in; after a new sign-in this ends once mail is sorted again); "
                   f"fix: {cl.sign_in_command(cl.OWNER)}")


def _claude_spare() -> bool:
    """No work waits for Claude: every task that a hosted model can be
    chosen for is set to another one, no scheduled plugin has its post
    written by Claude, and the Codex that does the work is signed in as far
    as anyone knows. False when that cannot be read."""
    try:
        import codex_login as cl
        import model_routing as mr
        import plugin_registry
        return (all(mr.harness_of(mr.hosted_model(t)) != "claude" for t in mr.TASKS if t not in mr.TURN_TASKS)
                and not plugin_registry.claude_writes()
                and _is_here("codex") and cl.state(cl.ASSISTANT) not in (cl.SIGNED_OUT, cl.REFUSED))
    except Exception:
        return False


def check_ea_bot_login() -> tuple[bool, str]:
    """ea-bot's Claude sign-in, where Claude is set up; where that cannot
    be read, it is looked at."""
    up = _models_watched()
    if up is not None and "claude" not in up:
        return (True, "Claude is not set up here; check does not apply")
    ok, detail = _claude_login()
    if ok or not up or not _claude_spare():
        return (ok, detail)
    return (False, f"{detail}; {CLAUDE_SPARE}")


def _claude_login() -> tuple[bool, str]:
    """ea-bot's Claude login, the one every chat turn and cron lane runs
    on. A headless run with no login is not an error to the CLI: it
    answers the prompt with "Not logged in · Please run /login" and exit
    0, so the lanes keep going and post that line. The sentinel asks the
    CLI itself, and never opens the file it keeps the login in."""
    import claude_login as cl
    step = cl.sign_in_command(cl.ASSISTANT)
    old = f"remove env.{cl.TOKEN_VAR} from ea-bot's .claude/settings.json and use the browser login: "
    if cl.TOKEN_SCRIPT.name in step:        # a Mac: the step makes the new token
        old = "make a new token: "
    elif not cl.in_docker():
        old = "renew it with scripts/install/ea-bot-token.sh, or " + old
    if _login_lost_in_bot_log():
        return (False, f"{LOGIN_REFUSED} within the last "
                       f"{LOGIN_LOST_WINDOW_MIN} min (the bot log) — a stored token the "
                       "server refuses still reads as logged in to `claude auth status`; "
                       "fix: " + old + step)
    logged_in = _ea_bot_logged_in()
    if logged_in is True:
        return (True, "ea-bot Claude login present (claude auth status)")
    if logged_in is False:
        return (False, "ea-bot's Claude login is GONE (claude auth status: not "
                       "logged in): every run on Claude answers "
                       "'Not logged in'; fix: " + step)
    return _unknown("ea-bot login check skipped (claude auth status gave no answer)")


def _tail(path: Path, window: int = 64_000) -> list[str]:
    """The last lines of a log that are not empty; [] when it cannot be read."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - window))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    return [ln for ln in lines if ln.strip()]


def _last_line(path: Path) -> str:
    """The last non-empty line of a log; "" when it cannot be read."""
    return next(reversed(_tail(path)), "")


def _asked_mailbox(line: str) -> bool:
    """Whether the ledger sync's line is of a run that the mailbox answered,
    not of one that was skipped or ended in an error."""
    return '"skipped"' not in line.split('"reads"')[0] and '"error"' not in line[:20] and line.startswith("{")


def check_mail_sign_in() -> tuple[bool, str]:
    """Outlook's sign-in, by the ledger sync's last run (every 15 minutes,
    on every install with Outlook): its one line says when no token could
    be had. A run that was skipped says nothing either way."""
    last = _last_line(LEDGER_SYNC_LOG)
    if GRAPH_SIGN_IN_MARKER in last:
        signed_in = _chat_signed_in_at()
        try:
            ran = LEDGER_SYNC_LOG.stat().st_mtime
        except OSError:
            ran = None
        if signed_in and ran and signed_in > ran:
            return (True, "Outlook signed in again from the chat at "
                          f"{datetime.fromtimestamp(signed_in, timezone.utc):%Y-%m-%d %H:%M} UTC, after "
                          "the ledger sync's last run; its next run checks the new sign-in")
        return (False, "Outlook sign-in is GONE: the ledger sync's last run could not get a mail "
                       "token (graph_client: no refresh token it can use); mail reads, drafts and "
                       "sends fail until it is renewed; fix: " + GRAPH_SIGN_IN_FIX)
    try:
        import accounts
        if accounts.configured("mail") != "graph":
            return (True, f"mail is not read through Outlook on this install; {sentinel_host.NOT_HERE}")
    except Exception as e:
        return _unknown(f"Outlook sign-in check skipped ({type(e).__name__})")
    if not last:
        return _unknown("Outlook sign-in not checked yet (the ledger sync has not run)")
    if GRAPH_NO_SIGN_IN_MARKER in last:
        return (True, "no Outlook sign-in on this install yet")
    if not _asked_mailbox(last):
        return _unknown("Outlook sign-in not checked by the ledger sync's last run")
    return (True, "Outlook sign-in renews (the ledger sync's last run)")


def _chat_signed_in_at() -> float | None:
    """When the last chat sign-in saved the Outlook account (the
    owner-private record outlook_signin.py writes); None without one."""
    try:
        import outlook_signin
        return outlook_signin.signed_in_at()
    except Exception:
        return None


def check_gmail_sign_in() -> tuple[bool, str]:
    """Gmail's sign-in, by the ledger sync's last run, as check_mail_sign_in
    reads Outlook's: where the mail backend is Gmail, its line says when no
    token could be had. One such run can be a computer with no network at
    that moment, so two in a row count. The detail never repeats the
    address."""
    try:
        import accounts
        backend = accounts.configured("mail")
    except Exception as e:
        return _unknown(f"Gmail sign-in check skipped ({type(e).__name__})")
    if backend != "gmail":
        return (True, "mail is not read through Gmail on this install; check does not apply")
    runs = [ln for ln in _tail(LEDGER_SYNC_LOG) if ln.startswith("{")][-2:]
    if runs and all(GMAIL_SIGN_IN_MARKER in ln for ln in runs):
        if not _gmail_token_kept():
            return (True, "no Gmail sign-in on this install yet")
        return (False, "Gmail sign-in is GONE: the ledger sync's last runs could not get a Gmail "
                       "token; mail reads, drafts and sends fail until it is renewed; fix: "
                       + GMAIL_SIGN_IN_FIX)
    if runs and GMAIL_SIGN_IN_MARKER in runs[-1]:
        return _unknown("the ledger sync's last run got no Gmail token; its next run tries again")
    if not runs or not _asked_mailbox(runs[-1]):
        return _unknown("Gmail sign-in not checked by the ledger sync's last run")
    return (True, "Gmail sign-in renews (the ledger sync's last run)")


def _gmail_token_kept() -> bool:
    """Whether a Gmail sign-in was made here: its account has a token file.
    True when that cannot be read."""
    try:
        import accounts
        import gmail_client
        return gmail_client._token_path(accounts.account("mail")).exists()
    except Exception:
        return True


def _runs_tagger() -> bool | None:
    """Whether the owner's schedule runs `mail_tagger.py tick`; None when
    it cannot be read."""
    text = sentinel_host.schedule()
    return None if text is None else any("mail_tagger.py tick" in line for line in _cron_lines(text))


def check_tagger_heartbeat() -> tuple[bool, str]:
    """The mail tagger (a cron job every 2 minutes): its owner log was
    written in the last 15 minutes and its last run line is a run's
    summary, not a failure, and its runs write tags (_tags_refused). Reads
    the times, the counts and the line's shape only; the log can name mail
    subjects, so no line of it is repeated."""
    runs = _runs_tagger()
    if runs is None:
        return _unknown("tagger check skipped (crontab unreadable)")
    if not runs:
        return (True, "no mail tagger on this install")
    try:
        age_min = (time.time() - TAGGER_LOG.stat().st_mtime) / 60.0
    except OSError:
        if _just_started():
            return _unknown(_just_started())
        return (False, "mail tagger log missing: the tagger has never run (is its crontab line "
                       "installed?)")
    if age_min > TAGGER_MAX_AGE_MIN:
        if _just_started():
            return _unknown(_just_started())
        return (False, f"mail tagger STALE: its log untouched for {age_min:.0f}m (2-minute job; "
                       "is cron running / the crontab line installed?)")
    lines = [ln for ln in _tail(TAGGER_LOG) if not ln[:1].isspace()]
    if lines and not _TAGGER_RUN_LINE.match(lines[-1]):
        return (False, "mail tagger's last run failed (its log does not end on a run summary)")
    if _tags_refused(lines):
        return (False, f"mail tagger writes no tag: each of its runs with mail failed for over "
                       f"{TAGS_REFUSED_S // 3600}h (the mailbox may refuse the change; its log has the reason)")
    return (True, f"mail tagger ran {age_min:.0f}m ago")


def _tags_refused(lines: list[str]) -> bool:
    """Whether every run since the last written tag that had mail failed: at
    least TAGS_REFUSED_RUNS of them, for TAGS_REFUSED_S and until now. A run
    with nothing to tag says nothing."""
    failed: list[float] = []
    for ln in lines:
        run = _TAGGER_COUNTS.match(ln)
        at = _parse_iso(run[1]) if run else None
        if at is None:
            continue
        if int(run[2]):
            failed = []
        elif int(run[3]):
            failed.append(at)
    now = time.time()
    return (len(failed) >= TAGS_REFUSED_RUNS and now - failed[0] >= TAGS_REFUSED_S
            and now - failed[-1] < TAGS_REFUSED_S)


def _mediator_state() -> tuple[bool | None, str]:
    kind = sentinel_host.kind()
    if kind == "mac":
        return sentinel_host.job_state(MEDIATOR_UNIT)
    return sentinel_host.container_mediator() if kind == "docker" else _unit_state(MEDIATOR_UNIT)


def check_mail_mediator() -> tuple[bool, str]:
    """The owner's mail mediator, where mail mediation is on and this
    computer runs one: the resident's mail reads and drafts wait for it."""
    if sentinel_host.kind() == "linux" and not shutil.which("systemctl"):
        return (True, "mediator check skipped (no systemctl)")
    try:
        import mail_mediation
        on = mail_mediation.mediation_active_for_resident()
    except Exception as e:
        return _unknown(f"mediator check skipped ({type(e).__name__})")
    if not on:
        return (True, "mail mediation is off")
    state, detail = _settled(_mediator_state)
    if state is not False:
        return _not_down(detail)
    return (False, f"{detail}: mail reads and drafts from chat turns and cron lanes fail; "
                   f"fix: {sentinel_host.restart_step(MEDIATOR_UNIT)}")


def check_pause_readable() -> tuple[bool, str]:
    """Whether the pause can be read. While it cannot, every scheduled run
    refuses to start and chat answers nothing (ea_config.scheduled_pause),
    so the owner hears of it here."""
    try:
        import ea_config
        state, line = ea_config.scheduled_pause()
    except Exception as e:
        state, line = "unreadable", f"the pause check failed: {type(e).__name__}: {e}"
    return (state != "unreadable", line or "not paused")


def check_ledger_parts() -> tuple[bool, str]:
    """The ledger's parts column, its index and its shape guards
    (ledger.parts_health): the same step every open of the ledger runs, so
    a failure to add them reaches the health channel once, and a guard a
    writer dropped is put back within one tick."""
    try:
        import ledger
    except Exception as e:
        return _unknown(f"parts check skipped ({type(e).__name__})")
    ok, detail = ledger.parts_health()
    return _unknown(detail) if ok and re.search("check skipped|was busy", detail) else (ok, detail)


CHECKS = [
    ("service_active", check_service_active),
    ("service_enabled", check_service_enabled),
    ("no_duplicate_bot", check_no_user_unit),
    ("briefing_posted", check_briefing_posted),
    ("afternoon_posted", check_afternoon_posted),
    ("weekly_audit", check_weekly_audit),
    ("cron_heartbeat", check_cron_heartbeat),
    ("recent_failures", check_recent_failures),
    ("deferred_queue", check_deferred_queue),
    ("crontab_drift", check_crontab_drift),
    ("deploy_integrity", check_deploy_integrity),
    ("circuit_breakers", check_circuit_breakers),
    ("resident_pane", check_resident_pane),
    ("ea_bot_login", check_ea_bot_login),
    ("ea_bot_codex_login", check_ea_bot_codex_login),
    ("owner_codex_login", check_owner_codex_login),
    ("owner_claude_login", check_owner_claude_login),
    ("mail_sign_in", check_mail_sign_in),
    ("gmail_sign_in", check_gmail_sign_in),
    ("tagger_heartbeat", check_tagger_heartbeat),
    ("mail_mediator", check_mail_mediator),
    ("pause_readable", check_pause_readable),
    ("ledger_parts", check_ledger_parts),
]


# ---------------------------------------------------------------------------
# Alerting
# ---------------------------------------------------------------------------

def _log_local(record: dict) -> None:
    try:
        SENTINEL_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(SENTINEL_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, default=str) + "\n")
    except Exception:
        pass


def _post_alert(text: str) -> bool:
    """Post to the health channel (the main EA channel when none is
    configured); retry once; fall back to 'personal'. An alert: it posts
    whether or not debug mode is on (chat_notify, Debug mode). On the web
    chat the status light shows it instead, from results.json (chat_notify,
    `light`; the health room logs it in debug mode), and the call counts
    as delivered.

    Returns True if any channel accepted the message."""
    try:
        import chat_alerts
    except Exception as e:
        _log_local({"ts": datetime.now(timezone.utc).isoformat(),
                    "event": "import_failure", "error": str(e), "text": text})
        return False
    try:
        key = chat_alerts.health_channel_key()
    except Exception:
        key = "ea-assistant"
    for attempt in (1, 2):
        try:
            if chat_alerts.post_to_chat(key, text,
                                            priority="urgent",
                                            _bypass_quiet=True, light="sentinel"):
                return True
        except Exception:
            pass
        if attempt == 1:
            time.sleep(3)
    try:
        if chat_alerts.post_to_chat(
                "personal",
                f"[The health channel did not take this.]\n{text}",
                priority="urgent", _bypass_quiet=True):
            return True
    except Exception:
        pass
    _log_local({"ts": datetime.now(timezone.utc).isoformat(),
                "event": "alert_delivery_failed", "text": text})
    return False


def _light_words(check: str, detail: str = "") -> tuple[str, str] | None:
    """The status light's title and sentence for a check (status_light.
    SENTINEL_WORDS); None for one it has no words for, or when the light
    cannot be read: an alert goes out without them."""
    try:
        import status_light
        if check in status_light.SENTINEL_WORDS:
            return status_light._sentinel_words(check, detail)[1:3]
    except Exception:  # noqa: BLE001
        pass
    return None


def _alert_text(failing: list[dict]) -> str:
    """The alert: each problem in the light's words, and what a technical
    person needs on one line under them. A phone shows only the beginning,
    so the first problem's title comes first."""
    import brand
    lines = []
    for r in failing:
        detail = " ".join(str(r["detail"]).split())
        words = _light_words(r["check"], detail)
        lines += [f":rotating_light: *{words[0]}*: {words[1]}", detail] if words else [f":rotating_light: {detail}"]
    lines.append(f"_From {brand.product()}'s health check. It says this once a day while it lasts, "
                 "and tells you when it is over._")
    return "\n".join(lines)


def _recovery_text(checks: set[str]) -> str:
    import brand
    titles = sorted({(_light_words(check) or ("A check failed",))[0] for check in checks})
    return f":white_check_mark: *{brand.product()} is well again.* This is over: {', '.join(titles)}."


def _push_alert(text: str, note: str = "found a problem with itself. Look at the computer that runs it.") -> bool:
    """The alert to the phone by the push the owner set up (push_notify), for
    when no chat took it or the chat's own bot is what stopped. Without the
    owner's leave to send text (include_text) it says `note` alone. True when it was sent."""
    try:
        import brand
        import push_notify
        return push_notify.push("health-check", text, note=f"{brand.product()} {note}") == "sent"
    except Exception as e:
        _log_local({"ts": datetime.now(timezone.utc).isoformat(), "event": "push_failed",
                    "error": type(e).__name__})
        return False


def _load_state() -> dict:
    return _load_json(STATE_FILE)


def _save_state(state: dict) -> bool:
    """Whether the state was written. When it was not, the caller keeps the
    alert from being repeated (_sign_told)."""
    saved = _write(STATE_FILE, state)
    if saved:
        _sign_told("", 0)
    return saved


def _lock_file() -> Path:
    return STATE_FILE.parent / "check.lock"


def _sign(fingerprint: str) -> int:
    return int(hashlib.sha256(fingerprint.encode()).hexdigest()[:7], 16)


def _sign_told(fingerprint: str, at: float) -> None:
    """Mark on the lock file's two times that an alert of these problems
    went out at `at`: a full disk still takes them, where it takes no state.
    A state that was written needs no mark."""
    try:
        os.utime(_lock_file(), (_sign(fingerprint) if fingerprint else 0, at))
    except OSError:
        pass


def _told_by_sign(fingerprint: str) -> float:
    """When an alert of these problems went out that no state records; 0
    without one."""
    try:
        st = _lock_file().stat()
    except OSError:
        return 0
    return st.st_mtime if st.st_mtime and int(st.st_atime) == _sign(fingerprint) else 0


def results_file() -> Path:
    """results.json beside the anti-spam state (the owner's private home)."""
    return STATE_FILE.parent / "results.json"


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


def _parse_iso(text) -> float | None:
    try:
        dt = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()


def write_results(results: list[dict], now: float | None = None) -> None:
    """results.json for this run: each check, when each failing one began
    (kept from the last run while it keeps failing), and the checks that
    recovered in the last CLEARED_KEEP_S seconds. Written by replacement,
    mode 0600; a failure to write is logged and never stops the run."""
    now = time.time() if now is None else now
    path = results_file()
    old = _load_json(path)
    was = old.get("since") if isinstance(old.get("since"), dict) else {}
    since = {r["check"]: (was.get(r["check"]) if _parse_iso(was.get(r["check"])) else _iso(now))
             for r in results if not r["ok"]}
    cleared = [c for c in (old.get("cleared") if isinstance(old.get("cleared"), list) else [])
               if isinstance(c, dict) and (_parse_iso(c.get("until")) or 0) >= now - CLEARED_KEEP_S]
    cleared += [{"check": name, "since": began, "until": _iso(now)}
                for name, began in sorted(was.items()) if name not in since and _parse_iso(began)]
    doc = {"version": 1, "checked": _iso(now), "results": results, "since": since,
           "cleared": cleared[-CLEARED_MAX:]}
    _write(path, doc)


# A service's name in the breaker check's detail: first, or after the
# closing of the one before it ("graph (HTTP 5xx), remote-llm-chat (...)").
_BREAKER_SERVICE = re.compile(r"(?:^|\), )([\w.-]+) \(")


# An age or a duration in a detail: "47m", "13h", "9d old".
_AGE = re.compile(r"\b\d{1,5}(?:\.\d+)?[smhd]\b")


def _problem_keys(check: str, detail: str) -> list[str]:
    """The problems a failing check has, one key each: what an alert is
    remembered by. An open breaker's service (one outage changes its kind of
    error from probe to probe) and an agent's kind of failure (each run has
    a file of its own) are one problem each. A stopped service is the same
    whatever word its manager has for it, a missed report whatever its
    cause, and any other failure without its ages, which grow on every
    run."""
    if check in ("service_active", "mail_mediator", "briefing_posted", "afternoon_posted"):
        parts = ["down"]
    elif check == "circuit_breakers" and detail.startswith("circuit breaker OPEN:"):
        head = detail.split(" \u2014 ", 1)[0][len("circuit breaker OPEN: "):]
        parts = [f"open: {name}" for name in _BREAKER_SERVICE.findall(head)] or [detail]
    elif check == "recent_failures":
        parts = [_failure_kind(hit) for hit in detail.split(": ", 1)[-1].split("; ")]
    else:
        parts = [_AGE.sub("#", detail)]
    # A refused sign-in shows only after a chat turn: it is known for a day.
    day = ":day" if check == "ea_bot_login" and detail.startswith(LOGIN_REFUSED) else ""
    return sorted({f"{check}:{hashlib.sha256(part.encode()).hexdigest()[:10]}{day}" for part in parts})


def _known_problems(state: dict, keys: list[str], now: float) -> dict[str, float]:
    """The problems told already, each with the last time it was there: those
    of the last run, however long ago that was, and those gone since. One
    gone for KNOWN_S is forgotten, so it is new when it comes back; a refused
    sign-in for a day, unless a new one was made after its last alert."""
    last_run = {key: now for key in str(state.get("fingerprint") or "").split(",") if key}
    if "known" not in state:
        # Written before the keys were kept: its fingerprint names the checks.
        told = {key.split(":")[0] for key in last_run}
        last_run |= {key: now for key in keys if key.split(":")[0] in told}
    gone = state.get("known")
    gone = {key: seen for key, seen in (gone if isinstance(gone, dict) else {}).items() if _number(seen)}
    long = (REALERT_HOURS * 3600 if any(key.endswith(":day") for key in gone)
            and (_claude_signed_in_at() or 0) <= _stamp(state, "last_alert_ts") else KNOWN_S)
    return {key: seen for key, seen in gone.items()
            if now - seen < (long if key.endswith(":day") else KNOWN_S)} | last_run


def _stamp(state: dict, key: str) -> float:
    return state[key] if _number(state.get(key)) else 0


def run_checks() -> list[dict]:
    results = []
    for name, fn in CHECKS:
        try:
            ok, detail = fn()
        except Exception as e:
            ok, detail = _unknown(f"check crashed ({type(e).__name__}: {e}) — skipped")
        if isinstance(detail, _NoAnswer) and (was := _last_failure(name)) is not None:
            ok, detail = False, was
        if not ok and _SIGN_IN_CHECK.search(name) and _marker_system_age_hours() < FIRST_DAY_H:
            ok, detail = True, f"new install, no alert in its first {FIRST_DAY_H}h: {detail}"
        results.append({"check": name, "ok": ok, "detail": detail})
    return results


def _only_run() -> object:
    """The lock one run holds to its end (keep the answer); None while
    another run has it, so two schedules never give one alert twice. With no
    place for the lock, the run goes on."""
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        lock = open(_lock_file(), "a")      # its times are kept (_sign_told)
    except OSError:
        return True
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        return None
    return lock


def _alert_due(state: dict, new: bool, now: float) -> bool:
    """A new problem, an alert that reached nobody (at once for a few runs,
    then once an hour), or REALERT_HOURS since the last one."""
    if new:
        return True
    tries = _stamp(state, "tries")
    if tries:
        return tries < QUICK_TRIES or now - _stamp(state, "last_try_ts") >= SLOW_TRY_S
    return now - _stamp(state, "last_alert_ts") >= REALERT_HOURS * 3600


def cmd_check(as_json: bool, force_alert: bool) -> int:
    paused = not _ea_enabled()
    lock = _only_run()
    if lock is None:
        print("another run of the sentinel is on; this one ends")
        return 0
    _note_run(paused)
    if paused:
        if as_json:
            print(json.dumps({"skipped": "ea_enabled is false"}))
        return 0
    _marker_system_age_hours()      # the first run starts a new install's grace
    results = run_checks()
    write_results(results)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    failing = [r for r in results if not r["ok"]]
    # A new problem alerts at once; one that went away beside others does not.
    # A run that fails while a sign-in is lost is the same fault, told already.
    keys = sorted(key for r in failing for key in _problem_keys(r["check"], r["detail"]))
    fingerprint = ",".join(keys)
    state = _load_state()
    now_ts = time.time()
    if keys and (told := _told_by_sign(fingerprint)) > _stamp(state, "last_alert_ts"):
        state = {**state, "fingerprint": fingerprint, "last_alert_ts": told, "tries": 0}
    prev_fp = str(state.get("fingerprint") or "")
    last_alert = _stamp(state, "last_alert_ts")
    known = _known_problems(state, keys, now_ts)
    no_sign_in = any(_SIGN_IN_CHECK.search(r["check"]) for r in failing)
    new = any(key not in known and not (no_sign_in and key.startswith("recent_failures:")) for key in keys)
    known.update({key: now_ts for key in keys})

    if as_json:
        print(json.dumps({"results": results, "fingerprint": fingerprint},
                         indent=2))

    if failing:
        if force_alert or _alert_due(state, new, now_ts):
            text = _alert_text(failing)
            delivered = _post_alert(text)
            if not delivered or any(r["check"] == "service_active" for r in failing):
                delivered = _push_alert(text) or delivered
            tries = 0 if delivered else 1 + (0 if new else _stamp(state, "tries"))
            saved = _save_state({"fingerprint": fingerprint, "known": known,
                                 "last_alert_ts": now_ts if delivered else last_alert,
                                 "tries": tries, "last_try_ts": now_ts,
                                 "failing_since": state.get("failing_since")
                                 or datetime.now(timezone.utc).isoformat()})
            if delivered and not saved:
                _sign_told(fingerprint, now_ts)
            _log_local({"ts": datetime.now(timezone.utc).isoformat(),
                        "event": "alert", "delivered": delivered,
                        "failing": [r["check"] for r in failing]})
        else:
            # keep state, just note the still-failing tick
            _save_state({**state, "fingerprint": fingerprint, "known": known})
        if not as_json:
            for r in failing:
                print(f"{stamp} PROBLEM {r['check']}: {r['detail']}")
        return 1

    # All clear. A problem that went away is known for a time yet; the
    # recovery is told once none is, and only when the state could be reset.
    was_fp = prev_fp or str(state.get("was") or "")
    if known:
        _save_state({**state, "fingerprint": "", "known": known, "was": was_fp})
    elif _save_state({}) and was_fp:
        if last_alert:      # an alert that reached nobody has no recovery to tell
            text = _recovery_text({key.split(":")[0] for key in was_fp.split(",")})
            if not _post_alert(text):
                _push_alert(text, "is well again.")
        _log_local({"ts": datetime.now(timezone.utc).isoformat(),
                    "event": "recovered", "was": was_fp})
    if not as_json:
        print(f"{stamp} all checks ok")
    return 0


def cmd_status() -> int:
    for r in run_checks():
        mark = "OK " if r["ok"] else "FAIL"
        print(f"  [{mark}] {r['check']}: {r['detail']}")
    state = _load_state()
    if state.get("fingerprint"):
        print(f"\n  active alert fingerprint: {state['fingerprint']}")
        print(f"  failing since: {state.get('failing_since', '?')}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="EA dead-man's switch")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_check = sub.add_parser("check", help="run checks, alert on problems")
    p_check.add_argument("--json", action="store_true")
    p_check.add_argument("--force-alert", action="store_true",
                         help="alert even if fingerprint unchanged/recent")
    sub.add_parser("status", help="print check results, never alert")
    args = ap.parse_args()
    if args.cmd == "check":
        return cmd_check(args.json, args.force_alert)
    return cmd_status()


if __name__ == "__main__":
    sys.exit(main())
