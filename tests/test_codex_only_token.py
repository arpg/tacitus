"""scripts/install/ea-bot-token.sh on an install with Codex: it adds Claude,
and the work stays with the model the person picked. A fake host and the
real preprocessor/model_routing.py."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import host_tools  # noqa: E402
from apply_host_fakes import _on_a_terminal, picked  # noqa: E402
from codex_only_world import REPO, _claude, _now, _owner, _python  # noqa: E402
from test_enable_codex_macos import _exe  # noqa: E402


TOKEN = "sk-ant-" + "madeup" * 8
BOT_CLAUDE = """#!/bin/sh
case "$*" in
    setup-token) echo "a made-up token" ;;
    -p*) echo '{{"is_error": {bad}, "result": "x"}}' ;;
esac
"""


def _token(tmp_path, *, models=None, codex=True, claude=None, bad="false", download=True):
    """The login step's own tree and host: ea-bot has a Codex, signed in,
    and no Claude Code unless `claude` says whether it has a sign-in."""
    code, home, bot, fake = (tmp_path / n for n in ("code", "home", "ea-bot", "fake"))
    for f in ("deploy/models.sh", "scripts/install/ea-bot-token.sh"):
        (code / f).parent.mkdir(parents=True, exist_ok=True)
        (code / f).write_text((REPO / f).read_text())
    (code / "preprocessor").symlink_to(REPO / "preprocessor")
    (bot / ".ea" / "config").mkdir(parents=True)
    (bot / ".ea" / "config" / "ea-config.json").write_text("{}\n")
    home.mkdir()
    (home / ".ea").symlink_to(bot / ".ea")
    (home / ".ea-private").mkdir(mode=0o700)
    (home / ".local/share/ea-system/bin").mkdir(parents=True)
    _exe(home / ".local/share/ea-system/bin/python3", _python(tmp_path) + f'exec "{sys.executable}" "$@"\n')
    if models:
        picked(home, models)
    if codex:
        _exe(bot / ".local/bin/codex", "#!/bin/sh\n")
        (bot / ".codex").mkdir()
        (bot / ".codex" / "auth.json").write_text("MADE-UP\n")
    program = BOT_CLAUDE.format(bad=bad)
    if claude is not None:
        _claude(bot, signed_in=claude)
        _exe(bot / ".local/bin/claude", program)
    # What the installer's script leaves: ea-bot's own program.
    installer = tmp_path / "installer"
    installer.write_text(f"mkdir -p {bot}/.local/bin\ncat > {bot}/.local/bin/claude <<'X'\n{program}X\n"
                         f"chmod 755 {bot}/.local/bin/claude\n")
    _exe(fake / "getent", f'#!/bin/sh\n[ "$2" = ea-bot ] && echo "ea-bot:x:1:1::{bot}:/bin/bash"\n')
    _exe(fake / "dscl", f'#!/bin/sh\necho "NFSHomeDirectory: {bot}"\n')
    # No Claude of this computer's own answers for ea-bot.
    _exe(fake / "sudo", '#!/bin/sh\n[ "$1" != -n ] || shift\n[ "$1 $2" = "-u ea-bot" ] || exit 9\nshift 2\n'
                        '[ "$1 $2 $3" != "test -x /usr/local/bin/claude" ] || exit 1\n'
                        '[ "$1 $2 $3" != "test -x /usr/bin/claude" ] || exit 1\nexec "$@"\n')
    _exe(fake / "curl", f'#!/bin/sh\necho "curl $*" >> {tmp_path}/downloads\n'
                        + ('while [ "$1" != -o ]; do shift; done\n'
                           f'cat {installer} > "$2"\n' if download else 'exit 6\n'))
    env = {"HOME": str(home), "EA_BOT_HOME": str(bot), "EA_DIR": str(bot / ".ea"), "TERM": "dumb",
           "EA_PRIVATE_DIR": str(home / ".ea-private"), "PATH": host_tools.stub_path(fake)}
    return code / "scripts/install/ea-bot-token.sh", env, home, bot


def test_one_command_adds_claude_to_an_install_with_codex_alone(tmp_path):
    """ea-bot gets its Claude Code, the login is proved, Settings has two
    models to pick from, and the work stays where it is."""
    script, env, home, bot = _token(tmp_path, models="codex")
    _owner(tmp_path, env, "set-up", "--remove", "claude")
    assert _now(tmp_path, env) == (["codex"], "")
    rc, out = _on_a_terminal(script, env, TOKEN + "\n")
    assert rc == 0, out
    assert "has no Claude Code yet, so this installs it there first" in out
    assert (bot / ".local/bin/claude").is_file() and not (bot / ".claude-install.sh").exists()
    assert TOKEN in (bot / ".claude/settings.json").read_text() and TOKEN not in out.split("ok: one turn")[1]
    assert _now(tmp_path, env) == (["claude", "codex"], "codex")
    assert (home / ".local/share/ea-system/models").read_text() == "claude codex\n"
    assert "both set up. Codex does the work." in out
    assert 'Settings page now has the choice "Claude or Codex"' in out


@pytest.mark.parametrize("worker, chosen", [("claude", "claude"), ("codex", "codex")])
def test_with_both_picked_and_claude_signed_in_later_the_pick_does_the_work(tmp_path, worker, chosen):
    """The root step's own Claude sign-in was left out, so Codex worked alone
    for a time. The command that step names brings the picked one back."""
    script, env, home, _bot = _token(tmp_path, models="claude codex")
    (home / ".local/share/ea-system/harness").write_text(worker + "\n")
    _owner(tmp_path, env, "set-up", "--remove", "claude")
    assert _now(tmp_path, env) == (["codex"], "")
    rc, out = _on_a_terminal(script, env, TOKEN + "\n")
    assert rc == 0, out
    assert _now(tmp_path, env) == (["claude", "codex"], chosen)
    assert f"both set up. {chosen.capitalize()} does the work." in out


def test_a_choice_made_in_settings_stays_when_claude_is_added(tmp_path):
    script, env, home, _bot = _token(tmp_path, models="claude codex")
    (home / ".local/share/ea-system/harness").write_text("claude\n")
    _owner(tmp_path, env, "set-up", "--remove", "claude")
    _owner(tmp_path, env, "set-hosted", "codex")
    rc, out = _on_a_terminal(script, env, TOKEN + "\n")
    assert rc == 0 and _now(tmp_path, env) == (["claude", "codex"], "codex"), out


def test_a_login_that_does_not_work_records_nothing(tmp_path):
    script, env, home, _bot = _token(tmp_path, models="codex", bad="true")
    _owner(tmp_path, env, "set-up", "--remove", "claude")
    rc, out = _on_a_terminal(script, env, TOKEN + "\n")
    assert rc == 1 and "the token did not work" in out
    assert _now(tmp_path, env) == (["codex"], "")
    assert (home / ".local/share/ea-system/models").read_text() == "codex\n"


@pytest.mark.parametrize("works", [True, False])
def test_a_new_token_that_answers_ends_a_refused_sign_in(tmp_path, works):
    script, env, home, bot = _token(tmp_path, codex=False, claude=True, bad="false" if works else "true")
    bot.chmod(0o777)       # as another account's home: no scratch tree of the owner's
    record = home / ".ea-private" / "logs" / "claude-runs.json"
    record.parent.mkdir(mode=0o700)
    record.write_text('{"assistant": {"refused": "2026-06-01T09:00:00Z"}, "owner": {"refused": "2026-06-01T09:00:00Z"}}')
    record.chmod(0o600)
    rc, out = _on_a_terminal(script, env, TOKEN + "\n")
    assert (rc == 0) is works, out
    assert sorted(json.loads(record.read_text())) == (["owner"] if works else ["assistant", "owner"])


def test_a_download_that_fails_says_what_to_do_and_changes_nothing(tmp_path):
    script, env, _home, bot = _token(tmp_path, models="codex", download=False)
    rc, out = _on_a_terminal(script, env, TOKEN + "\n")
    assert rc == 2 and "Check your internet connection, then run this again." in out
    assert not (bot / ".claude").exists() and not (bot / ".claude-install.sh").exists()


@pytest.mark.parametrize("models", [None, "claude"])
def test_a_new_token_on_an_install_with_claude_alone_changes_no_record(tmp_path, models):
    script, env, home, _bot = _token(tmp_path, models=models, codex=False, claude=True)
    rc, out = _on_a_terminal(script, env, TOKEN + "\n")
    assert rc == 0, out
    assert not (tmp_path / "downloads").exists() and "Codex" not in out
    assert not list((home / ".ea-private").iterdir())
    assert (home / ".local/share/ea-system/models").exists() is bool(models)
    assert _now(tmp_path, env) == (["claude"], "")

if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
