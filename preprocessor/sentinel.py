"""Dead-man's switch for the EA system.

Runs as the owner from cron every 10 minutes, independent of the
chat bot process and the run-agent.sh pipeline it monitors. Zero Claude
tokens. Posts to Slack ONLY when something is wrong (plus one "recovered"
message when a problem clears).

The bot's internal watchdog can only protect a *running* process, and a
cron failure only lands in a log file. This sentinel is the outside
observer of both.

Checks:
  1.  ea-chat-bot.service is active        (systemctl is-active)
  2.  ea-chat-bot.service is enabled       (catches "disabled" BEFORE reboot)
  3.  no stale user-level bot unit running  (duplicate Socket Mode consumer)
  4.  morning briefing posted today         (agent-post-success.json marker)
  5.  afternoon catch-up posted today       (marker ts age, weekdays)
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
  18. the privacy rules can be read          (else mail is held back, and on
                                              Slack no status light says why)

Alerting:
  - One consolidated message to the 'ea-assistant' webhook, bypassing the
    quiet-hours deferral queue (the sentinel must not depend on the flush
    cron it monitors).
  - If the primary webhook fails: retry once, then fall back to the
    'personal' webhook with a prefix. If both fail, append a JSONL record
    to ~/.ea-private/logs/sentinel.log and exit non-zero. Never raises uncaught.
  - Anti-spam: the fingerprint (sorted failing check names, each with a
    digest of its failure detail) is stored in
    ~/.ea/state/sentinel-state.json. An unchanged fingerprint re-alerts at
    most every REALERT_HOURS; a changed fingerprint — a new check failing,
    OR a different failure of an already-failing check — alerts
    immediately; full recovery posts a single all-clear and resets state.
    An open breaker's digest is of the services that are open alone
    (_fingerprint_detail): the kind of its last error changes from probe
    to probe in one outage (no answer, a refusal, a 5xx), and each change
    re-alerted the same outage.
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
import hashlib
import json
import re
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

EA_DIR = Path(os.environ.get("EA_DIR", str(Path.home() / ".ea")))
# Anti-spam state lives OUTSIDE ~/.ea/state on purpose: that directory is
# group-writable by ea-bot (the LLM-driven user), and whoever can write
# this file can suppress sentinel alerts by forging the fingerprint +
# last_alert_ts. ~/.local/state is inside the owner's private home, which
# ea-bot cannot traverse.
STATE_FILE = (Path.home() / ".local" / "state" / "ea-sentinel"
              / "sentinel-state.json")
# Bootstrap anchor — separate from STATE_FILE because the anti-spam state
# is wiped on recovery, and this must persist: it records when the
# post-success marker file was FIRST seen, so per-agent grace windows
# (below) survive across alert/recover cycles.
BOOTSTRAP_FILE = (Path.home() / ".local" / "state" / "ea-sentinel"
                  / "bootstrap.json")
POST_SUCCESS_FILE = EA_DIR / "state" / "agent-post-success.json"
LAST_RUN_FILE = EA_DIR / "state" / "agent-last-run.json"
DEFERRED_FILE = EA_DIR / "state" / "deferred-posts.json"
from log_paths import owner_log, owner_log_dir, bot_log_path  # noqa: E402
import owner_trust  # noqa: E402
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
# One reminder a day for an unchanged condition. The fingerprint carries a
# detail digest, so a NEW failure of an already-failing check still alerts
# at once and does not wait for this window.
REALERT_HOURS = 24
HEARTBEAT_MAX_AGE_MIN = 45      # ledger_sync runs every 15 min
DEFERRED_MAX_AGE_H = 12
WEEKLY_MAX_AGE_DAYS = 8
# The start of a hit for a failed-attempt file in check_recent_failures' detail.
FAILED_ATTEMPT = "failed-attempt file:"
FAILURE_PATTERNS = ("FATAL", "RETRY ALSO FAILED", "OUTPUT VALIDATION FAILED")
MONITORED_AGENTS = ("morning-briefing", "afternoon-catchup", "weekly-audit")
EA_BOT_HOME = "/home/ea-bot"
# The bot's runner logs this phrase when a turn met a lost login or a
# refused stored token (ea-chat-bot.py, _LOGIN_LOST_MARKERS).
BOT_LOG = "slack-bot.log"  # the older name; log_paths.bot_log_path picks the one in use
LOGIN_LOST_MARKER = "Claude login is gone"
LOGIN_LOST_WINDOW_MIN = 60
# In a lost sign-in's detail while it stops nothing: Claude, where it is set
# up, takes the work of a Codex that is signed out, and a Claude that no work
# is set to is missed by none. Neither is said when the other sign-in is lost
# too. The status light then shows a warning, not a problem.
CODEX_COVERED = "Claude does that work meanwhile"
CLAUDE_SPARE = "no work is set to Claude now"
# graph_client.authenticate's words when a background run finds no token it
# can renew; the ledger sync prints them in its one JSON line per run.
GRAPH_SIGN_IN_MARKER = "Graph token expired and no refresh token available"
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
        return json.loads(path.read_text())
    except Exception:
        return {}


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
        return (datetime.now(timezone.utc) - dt).total_seconds() / 3600.0
    except Exception:
        return None


def _ea_enabled() -> bool:
    try:
        import ea_config
        return ea_config.is_ea_enabled()
    except Exception:
        return True  # fail toward monitoring; check_pause_readable reports it


def _marker_system_age_hours() -> float | None:
    """Hours since the sentinel FIRST saw the post-success marker file.

    None while the file doesn't exist. Grace is per-AGENT, not per-FILE:
    the first agent to write the marker file must not end the grace for
    the others, whose keys are legitimately missing until they next run.
    A missing key is excusable until one full cycle of that agent has
    elapsed since the marker system appeared."""
    if not POST_SUCCESS_FILE.exists():
        return None
    boot = _load_json(BOOTSTRAP_FILE)
    first_seen = boot.get("marker_first_seen_ts")
    if not first_seen:
        first_seen = time.time()
        try:
            BOOTSTRAP_FILE.parent.mkdir(parents=True, exist_ok=True)
            BOOTSTRAP_FILE.write_text(json.dumps(
                {"marker_first_seen_ts": first_seen}))
        except Exception:
            pass
    return (time.time() - first_seen) / 3600.0


# One full cycle per agent: a daily agent whose key is still missing
# 26h after the marker system appeared has genuinely failed to post;
# before that, the key's absence just means "posted before deployment".
GRACE_HOURS = {"morning-briefing": 26, "afternoon-catchup": 26,
               "weekly-audit": 8 * 24}


def _missing_key_in_grace(agent: str) -> bool:
    age = _marker_system_age_hours()
    return age is not None and age < GRACE_HOURS[agent]


def _ea_bot_claude() -> str | None:
    """The Claude binary ea-bot runs, in the bot's order: its own install,
    then the system-wide ones. Tested as ea-bot, since the owner cannot
    always look into ea-bot's home."""
    for c in (EA_BOT_HOME + "/.local/bin/claude", "/usr/local/bin/claude", "/usr/bin/claude"):
        try:
            r = subprocess.run(["sudo", "-n", "-u", "ea-bot", "test", "-x", c],
                               capture_output=True, timeout=10, cwd="/")
        except Exception:
            return None
        if r.returncode == 0:
            return c
    return None


def _ea_bot_logged_in() -> bool | None:
    """Whether ea-bot's Claude Code has a login, by the CLI's own word
    (`claude auth status`, run as ea-bot). None when the probe cannot run:
    no sudo grant, no binary, or output that is not the CLI's JSON. The
    token itself is never read."""
    claude = _ea_bot_claude()
    if claude is None:
        return None
    try:
        out = subprocess.run(
            ["sudo", "-n", "-u", "ea-bot", "env", f"HOME={EA_BOT_HOME}", claude, "auth", "status"],
            capture_output=True, text=True, timeout=30, cwd="/")
        data = json.loads(out.stdout.strip() or "{}")
    except Exception:
        return None
    state = data.get("loggedIn") if isinstance(data, dict) else None
    return state if isinstance(state, bool) else None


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
# Checks — each returns (ok: bool, detail: str)
# ---------------------------------------------------------------------------

def check_service_active() -> tuple[bool, str]:
    state = _systemctl("is-active", SERVICE) or "unknown"
    return (state == "active",
            f"{SERVICE} is {state}" + ("" if state == "active"
                                       else " — bot is NOT listening"))


def check_service_enabled() -> tuple[bool, str]:
    state = _systemctl("is-enabled", SERVICE) or "unknown"
    return (state == "enabled",
            f"{SERVICE} is {state}" + ("" if state == "enabled"
                                       else " — will NOT survive a reboot"))


def check_no_user_unit() -> tuple[bool, str]:
    state = next((s for s in (_systemctl("--user", "is-active", u) for u in ("ea-chat-bot", "ea-slack-bot"))
                  if s == "active"), "")
    if state == "active":
        return (False, "stale USER-level ea-chat-bot unit is running — "
                       "duplicate Socket Mode consumer (2026-06-09 bug)")
    return (True, "no duplicate user-level bot")


def check_briefing_posted() -> tuple[bool, str]:
    if not POST_SUCCESS_FILE.exists():
        # Marker system not deployed / first run — stay quiet until
        # run-agent.sh has written its first post-success entry.
        return (True, "no post-success marker file yet (new install)")
    now = _local_now()
    if now.weekday() >= 5:
        return (True, "weekend — briefing not expected")
    if now.hour < 9:
        return (True, f"before 09:00 local ({now:%H:%M}) — not due yet")
    today = now.date().isoformat()
    if _marker("morning-briefing").get("date") == today:
        return (True, "morning briefing posted today")
    if not _marker("morning-briefing") and _missing_key_in_grace(
            "morning-briefing"):
        return (True, "no morning-briefing marker yet — marker system "
                      "deployed < 26h ago (bootstrap grace)")
    # Distinguish "ran but post failed" from "never ran" via the 4AM gate
    # marker that quiet_hours.due_local writes when the run starts.
    if _load_shared_json(LAST_RUN_FILE).get("morning-briefing") == today:
        return (False, "morning briefing RAN today but the chat post never "
                       "succeeded (check run-agent logs)")
    return (False, "morning briefing NEVER RAN today (cron or 4AM-local "
                   "gate problem)")


def check_afternoon_posted() -> tuple[bool, str]:
    if not POST_SUCCESS_FILE.exists():
        return (True, "no post-success marker file yet (new install)")
    # Mirror check_briefing_posted: use the ACTIVE timezone and compare by
    # DATE ("did it post today?"), not a fixed marker-age window. A window
    # false-alarms whenever local != server time (travel) or the sentinel
    # runs long after a post that did succeed.
    now = _local_now()
    if now.weekday() >= 5:
        return (True, "weekend — catch-up not expected")
    # The catch-up cron fires 15:00 server (Mountain); its Slack post can be
    # pushed into the local evening by travel/quiet-hours, so stay quiet
    # until late local evening before treating it as missed.
    if now.hour < 18:
        return (True, f"before 18:00 local ({now:%H:%M}) — not due yet")
    today = now.date().isoformat()
    if _marker("afternoon-catchup").get("date") == today:
        return (True, "afternoon catch-up posted today")
    if not _marker("afternoon-catchup") and _missing_key_in_grace(
            "afternoon-catchup"):
        return (True, "no afternoon-catchup marker yet — marker system "
                      "deployed < 26h ago (bootstrap grace)")
    # A post still held in the quiet-hours deferral queue is the
    # deferred-queue check's concern, not a missed-catch-up alarm.
    try:
        if DEFERRED_FILE.exists() and json.loads(_read_shared(DEFERRED_FILE) or "[]"):
            return (True, "afternoon catch-up held in quiet-hours deferral "
                          "queue (see deferred-queue check)")
    except Exception:
        pass
    return (False, "afternoon catch-up did not post today "
                   "(no marker for today's local date)")


def check_weekly_audit() -> tuple[bool, str]:
    age = _marker_age_hours("weekly-audit")
    if age is not None and age <= WEEKLY_MAX_AGE_DAYS * 24:
        return (True, f"weekly audit posted {age / 24:.1f}d ago")
    if age is None and not POST_SUCCESS_FILE.exists():
        # Marker file doesn't exist at all yet (fresh deploy of the marker
        # system) — don't alarm until one full week has passed with it.
        return (True, "no post-success marker file yet (new install)")
    if age is None and _missing_key_in_grace("weekly-audit"):
        return (True, "no weekly-audit marker yet — marker system deployed "
                      "< 8d ago (bootstrap grace; next audit will record)")
    return (False, "weekly audit not posted in the last "
                   f"{WEEKLY_MAX_AGE_DAYS} days "
                   f"({'no marker' if age is None else f'{age / 24:.0f}d old'})")


def check_cron_heartbeat() -> tuple[bool, str]:
    if not LEDGER_SYNC_LOG.exists():
        return (False, "ledger-sync.log missing — cron canary has never run")
    age_min = (time.time() - LEDGER_SYNC_LOG.stat().st_mtime) / 60.0
    if age_min <= HEARTBEAT_MAX_AGE_MIN:
        return (True, f"cron heartbeat ok (ledger-sync {age_min:.0f}m ago)")
    return (False, f"cron heartbeat STALE — ledger-sync.log untouched for "
                   f"{age_min:.0f}m (15-min job; is cron running / crontab "
                   f"installed?)")


def check_recent_failures() -> tuple[bool, str]:
    cutoff = time.time() - 24 * 3600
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
        return (True, f"log scan skipped ({e})")
    if hits:
        hits.sort(key=lambda h: not h.startswith(FAILED_ATTEMPT))  # the status light shows only these; keep them in the first five
        return (False, "agent failures in last 24h: " + "; ".join(hits[:5]))
    return (True, "no hard failures in agent logs (24h)")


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
DEPLOY_DIR = Path("/home/ea-bot/ea-system")
BOT_INSTANCE_FILE = Path("/home/ea-bot/.ea/state/bot-instance.json")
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
    try:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        repo_head = subprocess.run(["git", "-C", str(REPO_DIR), "rev-parse", "--short", "HEAD"],
                                   capture_output=True, text=True, timeout=10,
                                   env=env).stdout.strip()
        r = _git_in_deploy_tree("rev-parse", "--short", "HEAD")
    except Exception as e:
        return (True, f"deploy-integrity check skipped (git error: {e})")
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
        return (True, "deploy-integrity check skipped (unreadable HEADs)")
    if repo_head != deployed_head:
        return (False, f"DEPLOY DRIFT: repo HEAD {repo_head} != deployed "
                       f"{deployed_head} — a commit did not deploy "
                       f"(failed fetch? non-commit ref move?)")
    try:
        inst = json.loads(_read_shared(BOT_INSTANCE_FILE) or "")
    except Exception:
        return (True, f"repo==deployed at {repo_head}; no bot-instance stamp "
                      f"yet (pre-stamp bot or fresh install)")
    inst_commit = inst.get("commit", "")
    if inst_commit and inst_commit != deployed_head:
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
                       f"`sudo systemctl restart ea-chat-bot`")
    return (True, f"deploy integrity OK: repo==deployed==instance "
                  f"@ {repo_head}")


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
    r = _git_in_deploy_tree("diff", "--name-only", old, new)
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
        return (True, f"crontab -l failed ({e}) — drift check skipped")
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
        return (True, f"breaker check skipped ({e})")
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
    # The detail is fingerprinted, so it names the services and the kind
    # of error only. A failure count or a full error text would change
    # with every probe and re-alert on each one.
    names = ", ".join(
        f"{b['service']} ({_error_kind(b.get('last_error'))})" for b in open_now)
    graph = frozenset(b["service"] for b in open_now if b["service"] in graph_keys)
    others = [b["service"] for b in open_now if b["service"] not in graph_keys]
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


def _error_kind(error) -> str:
    """'HTTP 5xx' from 'HTTP 502: <html>...'; the first words otherwise.
    A server error's code is one kind: an outage answers 502, 503 and 504
    in turn, and a new code each probe would re-alert the same outage."""
    text = re.sub(r"\s+", " ", str(error or "?")).strip()
    head = text.split(":", 1)[0].strip()
    return re.sub(r"^HTTP 5\d\d\b", "HTTP 5xx", (head or text)[:40]) or "?"


def check_resident_pane() -> tuple[bool, str]:
    """Resident tmux Claude pane: when resident_mode is on the pane should
    exist. The bot auto-heals via ensure() per dispatch, so a persistent
    DOWN here means ensure is failing (sudo grant, claude boot error) and
    dispatches are silently falling back."""
    try:
        import resident_bridge
        if not resident_bridge.enabled():
            return (True, "resident mode disabled")
        if resident_bridge.pane_alive():
            return (True, "resident pane alive")
        return (False, "resident pane DOWN — dispatches falling back to "
                       "per-thread sessions; heal: "
                       "scripts/ea-resident-pane.sh ensure")
    except Exception as e:
        return (True, f"resident check skipped ({e})")


def _models_watched() -> list[str] | None:
    """The hosted models whose sign-in is asked for here
    (model_routing.watched); None when that cannot be read."""
    try:
        import model_routing
        return model_routing.watched()
    except Exception:
        return None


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
        return (True, "Codex login check skipped (codex login status gave no answer)")
    covered = f" {CODEX_COVERED};" if _claude_covers(account) else ""
    return (False, f"{cl.words(account, found)};{covered} fix: {cl.sign_in_command(account)} "
                   "(it prints a link and a code to type there)")


def check_ea_bot_codex_login() -> tuple[bool, str]:
    """ea-bot's Codex sign-in, the one the chat turns and scheduled runs on
    Codex use, where Codex is set up here."""
    if "codex" not in (_models_watched() or []):
        return (True, "Codex is not set up here; check does not apply")
    import codex_login
    return _codex_login(codex_login.ASSISTANT)


def check_owner_codex_login() -> tuple[bool, str]:
    """The owner's own Codex sign-in, where that Codex sorts the mail."""
    if "codex" not in (_models_watched() or []):
        return (True, "Codex is not set up here; check does not apply")
    import codex_login
    if not codex_login.owner_used():
        return (True, "the owner's own Codex has no work here; check does not apply")
    return _codex_login(codex_login.OWNER)


def check_owner_claude_login() -> tuple[bool, str]:
    """The owner's own Claude sign-in, where that Claude sorts the mail. The
    mail tagger's last run says it (claude_login.owner_refused), so no run
    starts here, on any kind of install. The words are the same on each run."""
    if "claude" not in (_models_watched() or []):
        return (True, "Claude is not set up here; check does not apply")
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
        return (False, "a chat turn met a lost ea-bot Claude login within the last "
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
    return (True, "ea-bot login check skipped (claude auth status gave no answer)")


def _last_line(path: Path, window: int = 64_000) -> str:
    """The last non-empty line of a log; "" when it cannot be read."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - window))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return ""
    return next((ln for ln in reversed(lines) if ln.strip()), "")


def check_mail_sign_in() -> tuple[bool, str]:
    """Outlook's sign-in, by the ledger sync's last run (every 15 minutes,
    on every install with Outlook): its one line says when no token could
    be had. A run with nothing to check makes no mail call and says
    nothing either way."""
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
    reads Outlook's: where the mail backend is Gmail, its last line says
    when no token could be had. The detail never repeats the address."""
    try:
        import accounts
        backend = accounts.configured("mail")
    except Exception as e:
        return (True, f"Gmail sign-in check skipped ({type(e).__name__})")
    if backend != "gmail":
        return (True, "mail is not read through Gmail on this install; check does not apply")
    if GMAIL_SIGN_IN_MARKER in _last_line(LEDGER_SYNC_LOG):
        return (False, "Gmail sign-in is GONE: the ledger sync's last run could not get a Gmail "
                       "token; mail reads, drafts and sends fail until it is renewed; fix: "
                       + GMAIL_SIGN_IN_FIX)
    return (True, "Gmail sign-in renews (the ledger sync's last run)")


def _runs_tagger() -> bool | None:
    """Whether the owner's crontab runs `mail_tagger.py tick`; None when
    the crontab cannot be read."""
    try:
        out = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return None
    return any("mail_tagger.py tick" in line for line in _cron_lines(out or ""))


def check_tagger_heartbeat() -> tuple[bool, str]:
    """The mail tagger (a cron job every 2 minutes): its owner log was
    written in the last 15 minutes and its last run line is a run's
    summary, not a failure. Reads the time and the line's shape only; the
    log can name mail subjects, so no line of it is repeated."""
    runs = _runs_tagger()
    if runs is None:
        return (True, "tagger check skipped (crontab unreadable)")
    if not runs:
        return (True, "no mail tagger on this install")
    try:
        age_min = (time.time() - TAGGER_LOG.stat().st_mtime) / 60.0
    except OSError:
        return (False, "mail tagger log missing: the tagger has never run (is its crontab line "
                       "installed?)")
    if age_min > TAGGER_MAX_AGE_MIN:
        return (False, f"mail tagger STALE: its log untouched for {age_min:.0f}m (2-minute job; "
                       "is cron running / the crontab line installed?)")
    try:
        with open(TAGGER_LOG, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 64_000))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return (True, f"mail tagger ran {age_min:.0f}m ago")
    last = next((ln for ln in reversed(lines) if ln.strip() and not ln[:1].isspace()), "")
    if not _TAGGER_RUN_LINE.match(last):
        return (False, "mail tagger's last run failed (its log does not end on a run summary)")
    return (True, f"mail tagger ran {age_min:.0f}m ago")


def check_mail_mediator() -> tuple[bool, str]:
    """The owner's mail mediator, where mail mediation is on and the host
    has its systemd unit: the resident's mail reads and drafts wait for it."""
    if not shutil.which("systemctl"):
        return (True, "mediator check skipped (no systemctl)")
    try:
        import mail_mediation
        on = mail_mediation.mediation_active_for_resident()
    except Exception as e:
        return (True, f"mediator check skipped ({type(e).__name__})")
    if not on:
        return (True, "mail mediation is off")
    try:
        unit = subprocess.run(["systemctl", "cat", MEDIATOR_UNIT], capture_output=True, timeout=10)
    except Exception:
        return (True, "mediator check skipped (systemctl did not answer)")
    if unit.returncode != 0:
        return (True, f"no {MEDIATOR_UNIT} unit on this host")
    state = _systemctl("is-active", MEDIATOR_UNIT) or "unknown"
    if state == "active":
        return (True, f"{MEDIATOR_UNIT} is active")
    return (False, f"{MEDIATOR_UNIT} is {state}: mail reads and drafts from chat turns and "
                   f"cron lanes fail; fix: sudo systemctl restart {MEDIATOR_UNIT}")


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


def check_privacy_readable() -> tuple[bool, str]:
    """Whether the owner's privacy rules, keep list and mail gate settings
    can be read, while mail is held back when they cannot
    (privacy_rules.notice): the status light's line and the repair, with no
    text of a rule."""
    try:
        import privacy_rules
        line, todo = privacy_rules.notice()
    except Exception as e:
        return (True, f"privacy rules check skipped ({type(e).__name__})")
    return (not line, f"{line} Repair: {todo}" if line else "the privacy rules can be read")


def check_ledger_parts() -> tuple[bool, str]:
    """The ledger's parts column, its index and its shape guards
    (ledger.parts_health): the same step every open of the ledger runs, so
    a failure to add them reaches the health channel once, and a guard a
    writer dropped is put back within one tick."""
    try:
        import ledger
    except Exception as e:
        return (True, f"parts check skipped ({type(e).__name__})")
    return ledger.parts_health()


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
    ("privacy_readable", check_privacy_readable),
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
                f"[EA SENTINEL — fallback channel]\n{text}",
                priority="urgent", _bypass_quiet=True):
            return True
    except Exception:
        pass
    _log_local({"ts": datetime.now(timezone.utc).isoformat(),
                "event": "alert_delivery_failed", "text": text})
    return False


def _load_state() -> dict:
    return _load_json(STATE_FILE)


def _save_state(state: dict) -> None:
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(json.dumps(state, indent=2))
    except Exception:
        pass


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
    try:
        import atomic_io
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_io.write_json(path, doc, mode=0o600)
    except Exception as e:
        _log_local({"ts": _iso(now), "event": "results_not_written", "error": str(e)[:200]})


# A service's name in the breaker check's detail: first, or after the
# closing of the one before it ("graph (HTTP 5xx), remote-llm-chat (...)").
_BREAKER_SERVICE = re.compile(r"(?:^|\), )([\w.-]+) \(")


def _fingerprint_detail(check: str, detail: str) -> str:
    """The part of a failure's detail its fingerprint keeps: an open
    breaker's services alone (one outage changes its kind of error from
    probe to probe), the whole detail for any other check."""
    if check == "circuit_breakers" and detail.startswith("circuit breaker OPEN:"):
        head = detail.split(" \u2014 ", 1)[0][len("circuit breaker OPEN: "):]
        return "open: " + ",".join(sorted(set(_BREAKER_SERVICE.findall(head))))
    return detail


def run_checks() -> list[dict]:
    results = []
    for name, fn in CHECKS:
        try:
            ok, detail = fn()
        except Exception as e:
            ok, detail = True, f"check crashed ({type(e).__name__}: {e}) — skipped"
        results.append({"check": name, "ok": ok, "detail": detail})
    return results


def cmd_check(as_json: bool, force_alert: bool) -> int:
    if not _ea_enabled():
        if as_json:
            print(json.dumps({"skipped": "ea_enabled is false"}))
        return 0

    results = run_checks()
    write_results(results)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    failing = [r for r in results if not r["ok"]]
    # Check names PLUS a digest of the details: a different failure of an
    # already-failing check must alert immediately; only the byte-identical
    # condition is held to the REALERT_HOURS reminder cadence.
    fingerprint = ",".join(sorted(
        f"{r['check']}:{hashlib.sha256(_fingerprint_detail(r['check'], r['detail']).encode()).hexdigest()[:10]}"
        for r in failing))
    state = _load_state()
    prev_fp = state.get("fingerprint", "")
    last_alert = state.get("last_alert_ts", 0)
    now_ts = time.time()

    if as_json:
        print(json.dumps({"results": results, "fingerprint": fingerprint},
                         indent=2))

    if failing:
        should_alert = (
            force_alert
            or fingerprint != prev_fp
            or (now_ts - last_alert) >= REALERT_HOURS * 3600
        )
        if should_alert:
            lines = [f":rotating_light: *EA SENTINEL* — "
                     f"{len(failing)} problem(s) detected"]
            lines += [f"• {r['detail']}" for r in failing]
            lines.append(f"_re-alerts every {REALERT_HOURS}h while unchanged; "
                         f"recovery posts automatically_")
            delivered = _post_alert("\n".join(lines))
            _save_state({"fingerprint": fingerprint,
                         "last_alert_ts": now_ts if delivered else last_alert,
                         "failing_since": state.get("failing_since")
                         or datetime.now(timezone.utc).isoformat()})
            _log_local({"ts": datetime.now(timezone.utc).isoformat(),
                        "event": "alert", "delivered": delivered,
                        "failing": [r["check"] for r in failing]})
        else:
            # keep state, just note the still-failing tick
            _save_state({**state, "fingerprint": fingerprint})
        if not as_json:
            for r in failing:
                print(f"{stamp} PROBLEM {r['check']}: {r['detail']}")
        return 1

    # All clear — post recovery exactly once if we were failing.
    if prev_fp:
        _post_alert(":white_check_mark: *EA SENTINEL* — all checks "
                    f"recovered (was: {prev_fp})")
        _log_local({"ts": datetime.now(timezone.utc).isoformat(),
                    "event": "recovered", "was": prev_fp})
    _save_state({})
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
