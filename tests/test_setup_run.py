"""What scripts/install/setup.sh does beside the crontab: the sign-in
it names, the deploy hooks, the notice's date, and the packages it installs
for the chat.

Each test runs the real setup.sh on the scratch checkout of
tests/setup_crontab_fakes.py.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from setup_crontab_fakes import _checkout, _live_tree, _run_setup, ROOT


def test_no_terminal_and_no_token_exits_0_after_printing_the_sign_in_command(tmp_path):
    """Claude Code's Bash tool gives scripts/install/setup.sh no terminal. With no Graph
    token the run must not try the sign-in (it would stop at a prompt
    nobody answers): it prints the one command the user runs and goes on."""
    live = _live_tree(tmp_path)
    repo = _checkout(tmp_path)
    # a sign-in attempt would fail the run, as the real one does with no token
    (repo / "preprocessor" / "graph_client.py").write_text(
        "raise RuntimeError('Graph token expired and no refresh token available')\n")
    home = tmp_path / "home"
    (home / ".ea").mkdir(parents=True)
    (home / ".ea" / ".env").write_text("GRAPH_AUTH_METHOD=device_code\nGRAPH_CLIENT_ID=abc\n")
    _, _, r = _run_setup(tmp_path, live, answer="n", profile="reviewer")
    assert "Non-interactive run (standard input is not a terminal)" in r.stdout
    assert "No Graph sign-in yet. Sign in yourself" in r.stdout
    assert f"python3 {repo}/preprocessor/graph_client.py" in r.stdout
    assert "RuntimeError" not in r.stdout + r.stderr
    assert "Install these cron entries?" not in r.stdout
    assert not (tmp_path / "crontab").exists(), "no terminal and no --install-cron: nothing installed"
    assert (home / ".ea-private" / "crontab-template.txt").is_file()


def test_a_git_checkout_gets_the_deploy_hooks(tmp_path):
    """git pull deploys only through the post-merge hook, so scripts/install/setup.sh points
    core.hooksPath at .githooks when the checkout names no hooks directory,
    says so, and leaves a value that is already set alone."""
    live = _live_tree(tmp_path)
    repo = _checkout(tmp_path)
    (repo / ".githooks").mkdir()
    git = ["git", "-C", str(repo)]
    subprocess.run(git + ["init", "-q"], check=True)
    _, _, r = _run_setup(tmp_path, live, answer="n", profile="reviewer")
    got = subprocess.run(git + ["config", "--get", "core.hooksPath"], capture_output=True, text=True)
    assert got.stdout.strip() == ".githooks"
    assert "core.hooksPath set to .githooks" in r.stdout
    subprocess.run(git + ["config", "core.hooksPath", "/elsewhere"], check=True)
    _, _, r = _run_setup(tmp_path, live, answer="n", profile="reviewer")
    got = subprocess.run(git + ["config", "--get", "core.hooksPath"], capture_output=True, text=True)
    assert got.stdout.strip() == "/elsewhere" and "already /elsewhere" in r.stdout
    guide = (ROOT / "docs/INSTALL.md").read_text()
    upgrade = guide[guide.index("## Upgrade"):guide.index("## Uninstall")]
    assert "git pull" in upgrade and "post-merge" in upgrade and "ea-doctor.py" in upgrade
    uninstall = guide[guide.index("## Uninstall"):guide.index("## If something fails")]
    for step in ("install-services.sh --remove", "/etc/sudoers.d/ea-bot", "userdel", "/opt/ea-system"):
        assert step in uninstall, step


def test_acknowledged_records_the_notice_date_once(tmp_path):
    """--acknowledged writes the date the user read the responsibility
    notice beside the profile; a later run without the flag keeps it,
    and a later run with it does not move the date."""
    live = _live_tree(tmp_path)
    repo, home, r = _run_setup(tmp_path, live, answer="n")
    cfg = home / ".ea" / "config" / "ea-config.json"
    assert "acknowledged" not in json.loads(cfg.read_text())
    _, _, r = _run_setup(tmp_path, live, answer="n", extra_args=["--acknowledged"])
    assert "responsibility notice acknowledged" in r.stdout
    doc = json.loads(cfg.read_text())
    when = doc["acknowledged"]["responsibility"]
    assert doc["profile"] == "assistant" and len(when) == 10 and when[4] == "-"
    doc["acknowledged"]["responsibility"] = "2026-01-02"
    cfg.write_text(json.dumps(doc))
    _, _, r = _run_setup(tmp_path, live, answer="n", profile="reviewer", extra_args=["--acknowledged"])
    doc = json.loads(cfg.read_text())
    assert doc["profile"] == "reviewer" and doc["acknowledged"]["responsibility"] == "2026-01-02"
    _, _, r = _run_setup(tmp_path, live, answer="n", profile="reviewer")
    assert "Profile already recorded" in r.stdout
    assert json.loads(cfg.read_text())["acknowledged"]["responsibility"] == "2026-01-02"


SLACK_REQS = "slack-bolt>=1.30.0\nslack-sdk>=3.48.0\n"


def _pip_installs(log: Path) -> list[str]:
    return [ln for ln in log.read_text().splitlines() if ln.startswith("-m pip install")] \
        if log.exists() else []


@pytest.mark.parametrize("profile, config, chat_json, slack", [
    # a new install: no ea-config.json yet, so the template's web chat
    ("assistant", None, None, False),
    # the owner's install: the web chat, with or without the seed step's file
    ("collaborator", {"chat": {"frontend": "web"}}, None, False),
    ("collaborator", {"chat": {"frontend": "slack"}}, {"frontend": "web", "web": {}}, False),
    # a Slack install, by its config before the seed and by the owner's file after it
    ("assistant", {"chat": {"frontend": "slack"}}, None, True),
    ("collaborator", {"chat": {"frontend": "web"}}, {"frontend": "slack"}, True),
    # an older Slack install whose file has no chat block
    ("assistant", {"profile": "assistant", "profile_version": 2}, None, True),
    # no chat at all
    ("reviewer", {"chat": {"frontend": "slack"}}, {"frontend": "slack"}, False),
])
def test_setup_installs_slacks_packages_only_where_the_chat_runs_on_slack(
        tmp_path, profile, config, chat_json, slack):
    """Every run installs requirements.txt; a chat mode whose chat runs on
    Slack also gets requirements-slack.txt. The run after a switch to Slack
    (setup's re-run in docs/INSTALL.md "Upgrade", and the root step's cron
    step) adds the Slack packages; no run removes a package, so the web
    chat install that has them keeps them."""
    repo = _checkout(tmp_path)
    (repo / "requirements.txt").write_text("requests>=2\n")
    (repo / "requirements-slack.txt").write_text(SLACK_REQS)
    (repo / "config" / "ea-config.json").write_text(json.dumps({"chat": {"frontend": "web"}}))
    home = tmp_path / "home"
    if config is not None:
        (home / ".ea" / "config").mkdir(parents=True)
        (home / ".ea" / "config" / "ea-config.json").write_text(json.dumps(config))
    if chat_json is not None:
        priv = home / ".ea-private"
        priv.mkdir(parents=True, mode=0o700)
        (priv / "chat.json").write_text(json.dumps(chat_json))
        (priv / "chat.json").chmod(0o600)
    log = tmp_path / "pip.log"
    _, _, r = _run_setup(tmp_path, _live_tree(tmp_path), answer="n", profile=profile, pip_log=log)
    [call] = _pip_installs(log)
    args = call.split()
    assert args[args.index("-r") + 1] == f"{repo}/requirements.txt", call
    assert ("requirements-slack.txt" in call) is slack, call
    assert ("Slack's packages too" in r.stdout) is slack
    assert "uninstall" not in log.read_text()


@pytest.mark.parametrize("models, offered", [(None, True), ("claude", True), ("claude codex", True), ("codex", False)])
def test_the_next_steps_name_claudes_connectors_only_with_claude(tmp_path, models, offered):
    """With Codex alone the person has no Claude account to connect."""
    live = _live_tree(tmp_path)
    rec = tmp_path / "home" / ".local/share/ea-system/models"
    rec.parent.mkdir(parents=True, exist_ok=True)
    if models:
        rec.write_text(models + "\n")
    _, _, r = _run_setup(tmp_path, live, answer="n", profile="reviewer")
    said = r.stdout[r.stdout.index("Next steps, each"):]
    assert ("claude.ai connectors" in said) is offered and "  7. Test with:" in said
    if not offered:
        assert "Claude" not in said
