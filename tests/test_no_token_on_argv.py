#!/usr/bin/env python3
"""No hosted call puts a Claude token in an argument list. An argument
shows in the process list (`ps -axww` on a Mac, /proc/<pid>/cmdline on
Linux without hidepid) to every local account for as long as the run
lasts, and the sudo parent keeps it too. ea-bot's claude reads its login
from its own settings file, so the bot forwards none (#816): a copy of
CLAUDE_CODE_OAUTH_TOKEN in the bot's environment (a line in the owner's
bot.env or secrets.env, which the service loads whole) never reaches a
command line.

Each builder of a hosted call runs here with a made-up token in the
environment, and every argument list it builds is scanned for the value,
the variable's name and any token-shaped string. The values are made up;
no test reads a real token."""
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))
sys.path.insert(1, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

NAME = "CLAUDE_CODE_OAUTH_TOKEN"
# Built here, so no token-shaped literal sits in the source.
TOKEN = "sk-" + "ant-oat01-" + "Made_Up-" * 8 + "AA"
# The shape of an Anthropic key or OAuth token.
TOKEN_SHAPED = re.compile(r"sk-ant-[A-Za-z0-9]+-[A-Za-z0-9_-]{16,}")


class _Done:
    returncode = 0
    stdout = '{"result": "ok", "total_cost_usd": 0.0}'
    stderr = ""


@pytest.fixture()
def built(monkeypatch):
    """Every argument list a subprocess call gets, with the token in this
    process's environment as the service would give it."""
    monkeypatch.setenv(NAME, TOKEN)
    monkeypatch.setenv("EA_CLAUDE_PROBE", "off")
    calls: list[list[str]] = []

    def fake_run(cmd, *a, **kw):
        calls.append([str(c) for c in cmd])
        return _Done()

    monkeypatch.setattr(subprocess, "run", fake_run)
    return calls


def _bad(cmd: list[str]) -> list[str]:
    return [a for a in cmd if TOKEN in a or NAME in a or TOKEN_SHAPED.search(a)]


def _assert_clean(cmds: list[list[str]], what: str) -> None:
    assert cmds, f"{what}: no command was built"
    for cmd in cmds:
        assert not _bad(cmd), f"{what}: a token on the command line"


def test_the_scan_finds_a_token_on_a_command_line():
    """The check itself: the old form (a sudo env with the token) fails."""
    old = ["sudo", "-n", "-u", "ea-bot", "env", "HOME=/home/ea-bot", f"{NAME}={TOKEN}", "/x/claude", "-p"]
    assert _bad(old)
    assert _bad(["env", "X=" + "sk-" + "ant-api03-" + "q" * 30])
    assert not _bad(["sudo", "-n", "-u", "ea-bot", "env", "HOME=/home/ea-bot", "/x/claude", "-p"])


@pytest.mark.parametrize("tools", ["", "Read"])
def test_the_judge_and_sample_calls(built, monkeypatch, tools):
    import mail_privacy
    monkeypatch.setattr(mail_privacy, "_claude_bin", lambda: "/x/claude")
    mail_privacy._run_claude("prompt", "haiku", tools)
    _assert_clean(built, f"mail_privacy._run_claude tools={tools!r}")


def test_the_tuning_reference_call(built, monkeypatch):
    import item_work
    import mail_privacy
    import mail_tuning
    monkeypatch.setattr(mail_privacy, "_claude_bin", lambda: "/x/claude")
    monkeypatch.setattr(item_work, "hosted_call", lambda *a, **k: None)
    mail_tuning.run_claude("prompt", "haiku")
    _assert_clean(built, "mail_tuning.run_claude")


def test_the_hosted_text_calls_on_claude_and_on_codex(built, monkeypatch):
    import hosted_text
    import item_work
    import mail_privacy
    import mail_tagger
    monkeypatch.setattr(mail_privacy, "_claude_bin", lambda: "/x/claude")
    monkeypatch.setattr(mail_tagger, "_remote_mode", lambda: False)
    monkeypatch.setattr(hosted_text, "model_for", lambda task: "claude")
    monkeypatch.setattr(hosted_text, "is_base", lambda model: True)
    monkeypatch.setattr(item_work, "hosted_call", lambda *a, **k: None)
    mail_tagger.ask_model("prompt", "haiku")
    _assert_clean(built, "the tagger on Claude, as the owner")
    built.clear()
    hosted_text.run("briefing", "prompt", "haiku")
    _assert_clean(built, "hosted text on Claude, as the resident")
    built.clear()
    hosted_text.codex("prompt")
    _assert_clean(built, "hosted text on Codex, as the resident")


def test_a_chat_turn(built, monkeypatch):
    import bot_source
    bot_source.bind_private_state()
    from preprocessor.chatbot import claude_run
    for k, v in {"CLAUDE_BIN": "/x/claude", "EA_BOT_HOME": Path("/home/bot"),
                 "EA_DIR": Path("/home/bot/.ea"), "EA_BOT_SCRIPT_DIR": Path("/home/bot/ea-system"),
                 "EA_BOT_USER": "ea-bot", "SCRIPT_DIR": ROOT}.items():
        monkeypatch.setattr(claude_run, k, v)
    cmd = claude_run._sudo_claude_cmd(["-p", "--model", "haiku", "--strict-mcp-config"], run_id="r-1")
    _assert_clean([cmd], "a chat turn")


def test_an_antigravity_turn_and_the_clis_help_probe(built):
    import antigravity_turn
    import claude_cli
    _assert_clean([antigravity_turn._command(None, "r-1", "accept-edits", [], 60)], "an Antigravity turn")
    claude_cli._help_text("/x/claude", True)
    _assert_clean(built, "claude --help as ea-bot")


def test_no_owner_code_reads_the_token_to_pass_it_on():
    """Only claude_usage reads the name from its environment, for its own
    account's usage request (an HTTPS header in this process, never an
    argument)."""
    allowed = {"preprocessor/claude_usage.py"}
    read = re.compile(r"""(?:environ(?:\.get)?\s*[\[(]|getenv\s*\()\s*["']""" + NAME)
    files = [ROOT / "ea-chat-bot.py", *sorted((ROOT / "preprocessor").rglob("*.py")),
             *sorted((ROOT / "botcore").rglob("*.py")), *sorted((ROOT / "scripts").glob("*.py"))]
    bad = []
    for path in files:
        rel = str(path.relative_to(ROOT))
        if rel in allowed:
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if read.search(line):
                bad.append(f"{rel}:{n}")
    assert not bad, bad


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
