"""Where the owner's own processes write their logs.

The EA's log directory (`~/.ea/logs`, ea-bot-owned and group-writable) is
shared: ea-bot writes its own logs there, and the owner's cron jobs and
services write theirs. An owner process appending to a path in that shared
directory can be redirected by an ea-bot symlink planted at the log name, so
a log that only the owner writes belongs somewhere ea-bot cannot reach.

`owner_log_dir()` is that place: `logs` in the owner-private dir
(owner_trust.private_dir(): EA_PRIVATE_DIR, else `~/.ea-private` in the
owner's passwd home; mode 700, ea-bot cannot traverse it). It is only for
logs written solely by owner processes (the bot's crons, the mediator,
sentinel). A log any ea-bot process writes must stay in the shared
`~/.ea/logs`, or the ea-bot writer would be unable to reach it.

The directory comes from the one place every owner module takes the
private dir from, so it resolves per user, carries to a fresh install
without a hard-coded account, and follows EA_PRIVATE_DIR as the rest of
the private state does.
"""
from __future__ import annotations

import os
from pathlib import Path

try:
    import owner_trust
except ImportError:  # imported as preprocessor.log_paths
    from preprocessor import owner_trust


def owner_log_dir() -> Path:
    """The owner-private log directory, created if missing (0700)."""
    private = owner_trust.private_dir()
    d = private / "logs"
    try:
        private.mkdir(mode=0o700, exist_ok=True)
        d.mkdir(mode=0o700, exist_ok=True)
    except OSError:
        pass
    return d


def owner_log(name: str) -> Path:
    """Path to a named owner log in the owner-private directory."""
    return owner_log_dir() / name


def sentinel_dir() -> Path:
    """Where the sentinel keeps its own state and results.json, which the
    status light reads: in the owner's home, outside every space ea-bot can
    write. In Docker the home belongs to one container and is not kept, so
    it is the owner-private volume, which the bot's container shares. A
    process that names its private directory (EA_PRIVATE_DIR, as every test
    does) keeps it there too, and never touches the install's own."""
    if os.environ.get("EA_CONTAINER") == "docker" or os.environ.get("EA_PRIVATE_DIR"):
        return owner_trust.private_dir() / "sentinel"
    return Path.home() / ".local" / "state" / "ea-sentinel"


# The bot's own log. An install that already has `slack-bot.log` keeps
# appending to it; a new install on any other chat writes `chat-bot.log`.
OLD_BOT_LOG = "slack-bot.log"
BOT_LOG = "chat-bot.log"


def bot_log_name(log_dir: Path, frontend: str | None = None) -> str:
    """The name of the bot's log in `log_dir`. With both files there, the
    one written last. With neither: `chat-bot.log` for the web chat, and
    `slack-bot.log` for any other front end the bot names (Slack, or the
    shadow composite). A reader passes no frontend and gets
    `chat-bot.log`."""
    old, new = Path(log_dir) / OLD_BOT_LOG, Path(log_dir) / BOT_LOG
    try:
        old_there, new_there = old.exists(), new.exists()
        if old_there and new_there:
            return OLD_BOT_LOG if old.stat().st_mtime >= new.stat().st_mtime else BOT_LOG
        if old_there:
            return OLD_BOT_LOG
        if new_there:
            return BOT_LOG
    except OSError:
        pass
    return OLD_BOT_LOG if frontend is not None and frontend != "web" else BOT_LOG


def bot_log_path(log_dir: Path | None = None, frontend: str | None = None) -> Path:
    """The bot's log file, in the owner-private log directory unless
    `log_dir` says another (nothing is created here)."""
    d = Path(log_dir) if log_dir is not None else owner_trust.private_dir() / "logs"
    return d / bot_log_name(d, frontend)
