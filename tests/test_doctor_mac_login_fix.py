"""The doctor's fix for a missing ea-bot Claude login names the login that
lasts on the machine it runs on.

On the first full run of the Mac root step the doctor's fix for `ea-bot:
Claude login` was the Linux one, a browser sign-in in ea-bot's Claude Code. ea-bot
has no keychain on a Mac, so that login does not last; the Mac login is the
year-long token scripts/install/ea-bot-token.sh makes.
"""
from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _doctor():
    spec = importlib.util.spec_from_file_location("ea_doctor_for_login_fix", ROOT / "scripts" / "ea-doctor.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _not_logged_in(*cmd):
    """ea-bot's answers on a new install: its claude runs, says it is not
    logged in, and its settings hold no token."""
    if cmd[:1] == ("test",):
        return subprocess.CompletedProcess(cmd, 0, "", "")
    if "auth" in cmd:
        return subprocess.CompletedProcess(cmd, 0, '{"loggedIn": false}', "")
    return subprocess.CompletedProcess(cmd, 0, "no\n", "")


def _says_nothing(*cmd):
    """The same install, with a claude that gives no answer."""
    if "auth" in cmd:
        return None
    return subprocess.CompletedProcess(cmd, int(cmd[:2] == ("test", "-e")), "no\n", "")


def _login_row(monkeypatch, platform, answers=_not_logged_in):
    doctor = _doctor()
    monkeypatch.setattr(doctor, "_as_ea_bot", answers)
    monkeypatch.setattr(sys, "platform", platform)
    doctor.RESULTS.clear()
    doctor.check_ea_bot_claude(Path("/Users/ea-bot"))
    return next(r for r in doctor.RESULTS if r["name"] == "ea-bot: Claude login")


def test_on_a_mac_the_fix_is_the_token_login(monkeypatch):
    row = _login_row(monkeypatch, "darwin")
    assert row["status"] == "FAIL"
    assert row["fix"].startswith(f"bash {ROOT}/scripts/install/ea-bot-token.sh in a terminal")
    assert "auth login" not in row["fix"] and "sudo" not in row["fix"]


def test_in_docker_the_fix_is_the_compose_command(monkeypatch):
    monkeypatch.setenv("EA_CONTAINER", "docker")
    for answers in (_not_logged_in, _says_nothing):
        row = _login_row(monkeypatch, "linux", answers)
        assert row["status"] == "FAIL" and row["fix"] == "docker compose run --rm agent claude auth login"


def test_on_linux_the_fix_stays_the_browser_login(monkeypatch):
    row = _login_row(monkeypatch, "linux")
    assert row["status"] == "FAIL"
    assert row["fix"].endswith("/Users/ea-bot/.local/bin/claude auth login") and "ea-bot-token.sh" not in row["fix"]
