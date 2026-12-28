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
import urllib.error
import urllib.request

NOT_HERE = "check does not apply"
BOT_HOST = "bot"        # the bot's service name in compose.yaml
TIMEOUT_S = 10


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


def container_bot() -> tuple[bool | None, str]:
    """The bot's container, by its web chat; one without it (Slack alone, a
    mode with no chat) has nothing to ask, and Docker starts it again."""
    import ea_config
    try:
        cfg, trusted = ea_config.get_chat_source()
    except Exception as e:
        return None, f"check skipped (the chat settings cannot be read: {type(e).__name__})"
    if not trusted or "web" not in (cfg.get("frontend"), cfg.get("shadow")) or not mode_has_chat():
        return None, f"no web chat to ask in the bot's container; {NOT_HERE}"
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
