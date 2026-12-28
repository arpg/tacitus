"""What the sentinel asks of the computer it runs on: the kind of install,
the bot and the mail mediator as that kind keeps them, and the schedule.

Three kinds: a Linux host (systemd), a Mac (LaunchDaemons) and the Docker
containers (compose.yaml sets EA_CONTAINER; the scheduled jobs, the bot
and the mediator run in containers of their own, so one asks another over
their network and never looks at its processes). An answer is (state,
detail), and the state is True (it runs), False (it does not) or None:
nobody answered, or the question does not apply here. None never alerts.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

NOT_HERE = "check does not apply"
BOT_HOST = "bot"        # the bot's service name in compose.yaml
TIMEOUT_S = 10
ALIVE_FILE = "bot-alive"        # in the owner's private folder, which the containers share
ALIVE_MAX_S = 15 * 60
AHEAD_S = 5 * 60        # a time further ahead of the clock than this is none


def kind() -> str:
    """docker, mac or linux."""
    if os.environ.get("EA_CONTAINER") == "docker":
        return "docker"
    return "mac" if sys.platform == "darwin" else "linux"


def _out(*argv: str) -> str | None:
    """A command's output; None when it did not run or did not succeed."""
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout or "" if r.returncode == 0 else None


# ── the Mac's LaunchDaemons ──────────────────────────────────────────

def _job(name: str) -> tuple[str, bool]:
    """(the LaunchDaemon's label, its file is installed)."""
    import launchd_labels
    label = launchd_labels.label(name)
    return label, launchd_labels.plist_path(label).exists()


def job_state(name: str) -> tuple[bool | None, str]:
    """Whether the LaunchDaemon `name` has a running process."""
    label, there = _job(name)
    if not there:
        return None, f"no {label} service on this computer; {NOT_HERE}"
    said = _out("launchctl", "print", f"system/{label}")
    if said is not None and re.search(r"^\s*pid = \d+", said, re.M):
        return True, f"{label} is running"
    return False, f"{label} is not {'loaded' if said is None else 'running'}"


def job_at_boot(name: str) -> tuple[bool | None, str]:
    """Whether launchd starts the LaunchDaemon `name` when the Mac starts."""
    label, there = _job(name)
    if not there:
        return None, f"no {label} service on this computer; {NOT_HERE}"
    said = _out("launchctl", "print-disabled", "system")
    if said is None:
        return None, "check skipped (launchctl gave no answer)"
    off = re.search(rf'"{re.escape(label)}" => (disabled|true)\b', said)
    return not off, f"{label} is {'disabled' if off else 'enabled'}"


# ── the Docker containers ────────────────────────────────────────────

def _web_answers(web: dict) -> bool:
    """The bot's web chat answers from its own container, as the bot's own
    health check asks it (deploy/docker/healthcheck.py): /api/me with no
    credential, which the server refuses with 401. No token is read."""
    port = int(web.get("port") or 8470)
    base = str("/chat" if web.get("base_path") is None else web["base_path"]).strip().strip("/")
    req = urllib.request.Request(f"http://{BOT_HOST}:{port}{'/' + base if base else ''}/api/me",
                                 headers={"Host": f"127.0.0.1:{port}", "Accept": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        opener.open(req, timeout=TIMEOUT_S).close()
    except urllib.error.HTTPError as e:
        try:
            return e.code == 401 and json.loads(e.read(4096) or b"{}").get("error") == "not the owner"
        except (OSError, ValueError, AttributeError):
            return False
    except (OSError, ValueError):
        pass
    return False


def note_bot_alive() -> None:
    """The bot's loop says each minute that it runs, whatever its chat is
    (chatbot/plugin_cards.py). Only the containers need it: elsewhere the
    service manager is asked. Never raises."""
    if kind() != "docker":
        return
    try:
        import owner_trust
        owner_trust.write_owner_file(owner_trust.private_dir() / ALIVE_FILE, str(int(time.time())))
    except Exception:  # noqa: BLE001 - the bot runs on; an old time is what alerts
        pass


def _bot_alive(awake_since: float) -> tuple[bool | None, str]:
    """The bot by the time it wrote last (note_bot_alive), read as a number
    and nothing else. A computer that slept or was off since then gives the
    bot its time from `awake_since` on, and so does a check that looks for
    the first time: a bot that never wrote is a stopped one after that."""
    import owner_trust
    try:
        at = int(owner_trust.read_owner_file(owner_trust.private_dir() / ALIVE_FILE))
    except FileNotFoundError:
        at = 0
    except (OSError, ValueError, owner_trust.OwnerTrustError) as e:
        return None, f"check skipped (the bot's time cannot be read: {type(e).__name__})"
    now = time.time()
    at, awake_since = (t if t <= now + AHEAD_S else 0 for t in (at, awake_since))
    if now - max(at, awake_since) <= ALIVE_MAX_S:
        return (True, "the bot's container runs") if at else (None, "the bot has written no time yet")
    return False, f"the bot's container has said nothing for over {ALIVE_MAX_S // 60} minutes"


def container_bot(awake_since: float = 0) -> tuple[bool | None, str]:
    """The bot's container: its web chat answers or, with no web chat to ask
    (Slack alone), the time that its loop writes is new."""
    if not mode_has_chat():
        return None, f"this mode has no chat; {NOT_HERE}"
    import ea_config
    try:
        cfg, trusted = ea_config.get_chat_source()
    except Exception as e:
        return None, f"check skipped (the chat settings cannot be read: {type(e).__name__})"
    if not trusted or "web" not in (cfg.get("frontend"), cfg.get("shadow")):
        return _bot_alive(awake_since)
    if _web_answers(cfg["web"]):
        return True, "the bot's container answers"
    return False, "the bot's container does not answer"


def container_mediator() -> tuple[bool | None, str]:
    """The mediator's container, by one harmless request (mediator_ping).
    A request that could not be asked is no answer."""
    import mediator_ping
    ok, line = mediator_ping.ping(TIMEOUT_S)
    if ok or line.startswith("the mediator did not answer"):
        return ok, line
    return None, f"mediator check skipped ({line})"


# ── every kind ───────────────────────────────────────────────────────

def mode_has_chat() -> bool:
    """The install's mode runs a chat bot; True when that cannot be read."""
    try:
        import ea_config
        return bool(ea_config.profile_features()["chat"])
    except Exception:
        return True


def schedule() -> str | None:
    """The text of the owner's schedule: the crontab, or the file that the
    scheduler container writes and runs. "" for an account with none, None
    when it cannot be read."""
    try:
        if kind() == "docker":
            import owner_trust
            return (owner_trust.private_dir() / "crontab").read_text(encoding="utf-8")
        r = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=TIMEOUT_S)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if r.returncode and "no crontab" not in (r.stderr or ""):
        return None
    return r.stdout or ""


def restart_step(name: str) -> str:
    """The command that starts the service `name` again here; the names are
    the host's (ea-chat-bot, ea-mail-mediator)."""
    if kind() == "docker":
        return "docker compose restart " + {"ea-chat-bot": BOT_HOST}.get(name, "mediator")
    if kind() == "mac":
        return f"sudo launchctl kickstart -k system/{_job(name)[0]}"
    return f"sudo systemctl restart {name}"
