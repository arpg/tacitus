"""Owner-only logs resolve to the owner-private dir, out of ea-bot's reach."""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))
import log_paths  # noqa: E402
import bot_source  # noqa: E402  (the bot's source, its parts included)


def test_owner_log_dir_is_under_the_private_dir(tmp_path, monkeypatch):
    # owner_trust.private_dir(): the setting, else .ea-private in the passwd home
    # (tests/test_live_path_resolution.py pins the live layout)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(tmp_path / ".ea-private"))
    d = log_paths.owner_log_dir()
    assert d == tmp_path / ".ea-private" / "logs" and d.is_dir()
    # created 0700 so ea-bot cannot traverse it
    assert (d.stat().st_mode & 0o077) == 0
    assert log_paths.owner_log("x.log") == d / "x.log"


def test_the_sentinels_state_is_the_owners_and_in_docker_on_a_kept_volume(tmp_path, monkeypatch):
    monkeypatch.delenv("EA_CONTAINER", raising=False)
    monkeypatch.delenv("EA_PRIVATE_DIR")
    assert log_paths.sentinel_dir() == Path.home() / ".local" / "state" / "ea-sentinel"
    # a process that names its private dir, as a test run does, never gets the install's
    monkeypatch.setenv("EA_PRIVATE_DIR", str(tmp_path / ".ea-private"))
    assert log_paths.sentinel_dir() == tmp_path / ".ea-private" / "sentinel"
    monkeypatch.setenv("EA_CONTAINER", "docker")
    assert log_paths.sentinel_dir() == tmp_path / ".ea-private" / "sentinel"


def test_a_test_run_never_uses_the_installs_own_sentinel_files():
    import sentinel
    for f in (sentinel.STATE_FILE, sentinel.BOOTSTRAP_FILE):
        assert Path(os.environ["EA_PRIVATE_DIR"]) in f.parents


def test_owner_writers_use_the_private_dir():
    # the three owner-only writers must resolve their logs through owner_log,
    # not the shared EA_DIR/logs an ea-bot symlink could redirect
    for mod, name in (("sentinel.py", "ledger-sync.log"),
                      ("sentinel.py", "sentinel.log"),
                      ("mail_mediator.py", "mail-mediator.log")):
        src = (ROOT / "preprocessor" / mod).read_text()
        assert f'owner_log("{name}")' in src, (mod, name)
    # phase 2: sentinel scans the owner dir (run-agent writes the per-run
    # agent logs there now), and the wrappers + cost logger write there too
    sen = (ROOT / "preprocessor" / "sentinel.py").read_text()
    assert "LOG_DIR = owner_log_dir()" in sen
    ra = (ROOT / "run-agent.sh").read_text()
    assert 'LOG_DIR="$HOME/.ea-private/logs"' in ra
    rp = (ROOT / "run-plugin.sh").read_text()
    assert 'LOG_DIR="$HOME/.ea-private/logs/plugins/$PLUGIN_NAME"' in rp
    cost = (ROOT / "preprocessor" / "log_claude_cost.py").read_text()
    assert 'owner_log("claude-cost.log")' in cost
    # the ea-bot child's log stays in the shared dir (ea-bot must reach it)
    mc = (ROOT / "preprocessor" / "log_missed_closure.py").read_text()
    assert "owner_log" not in mc

    # the bot's own logs (chat-bot.log, reply-check.jsonl, scheduler dumps)
    bot = bot_source.text()
    assert "LOG_DIR = _owner_log_dir()" in bot
    assert '_REPLY_CHECK_LOG = _owner_log("reply-check.jsonl")' in bot
    assert 'dump_dir = _owner_log_dir() / "scheduler"' in bot
    rr = (ROOT / "preprocessor" / "reply_check_report.py").read_text()
    assert "_bot_log_path()" in rr and '_owner_log("reply-check.jsonl")' in rr


def test_the_missed_closure_log_is_under_the_tests_own_tree(tmp_path):
    import log_missed_closure as lmc
    assert tmp_path in lmc.LOG_PATH.parents


def test_the_bot_log_name_follows_the_install(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    # a new web-chat install writes chat-bot.log; a reader asks with no front end
    assert log_paths.bot_log_name(logs, "web") == "chat-bot.log"
    assert log_paths.bot_log_name(logs) == "chat-bot.log"
    # Slack (or the shadow composite, which has no name of its own) keeps the old name
    assert log_paths.bot_log_name(logs, "slack") == "slack-bot.log"
    assert log_paths.bot_log_name(logs, "") == "slack-bot.log"
    # an install that has the old file keeps it, whatever the front end
    (logs / "slack-bot.log").write_text("x")
    assert log_paths.bot_log_name(logs, "web") == "slack-bot.log"
    assert log_paths.bot_log_name(logs) == "slack-bot.log"
    # both there: the one written last
    new = logs / "chat-bot.log"
    new.write_text("y")
    import os
    os.utime(logs / "slack-bot.log", (1, 1))
    assert log_paths.bot_log_path(logs) == new
    assert not (tmp_path / "other").exists() and log_paths.bot_log_path(tmp_path / "other").name == "chat-bot.log"
    assert not (tmp_path / "other").exists()  # a read creates nothing


def test_a_web_chat_start_logs_no_privacy_warning(caplog):
    import logging
    import types
    ns = {"FRONTEND": types.SimpleNamespace(name="web"), "CHANNEL_ID": "main",
          "CHANNEL_NAME": "ea", "log": logging.getLogger("ea-chat-bot"), "sys": sys}
    src = bot_source.text()
    start = src.index("def _validate_channel_privacy(")
    end = src.index("\ndef ", start + 10)
    exec(compile(src[start:end], "catchup.py[_validate_channel_privacy]", "exec"), ns)
    with caplog.at_level(logging.DEBUG, logger="ea-chat-bot"):
        ns["_validate_channel_privacy"]()
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []
    assert caplog.records == []  # and it did not ask the front end for the channel


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-q"]))
