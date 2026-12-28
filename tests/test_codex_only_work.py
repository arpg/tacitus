"""Which hosted model does the work once deploy/enable-codex.sh ran: Codex
alone, or both and the person's pick, on the fake hosts of
test_enable_codex_linux.py and test_enable_codex_macos.py with the real
preprocessor/model_routing.py."""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from apply_host_fakes import picked  # noqa: E402
from codex_only_world import ON_LINUX, REPO, _claude, _now, _owner, _python  # noqa: E402
from test_enable_codex_linux import _linux  # noqa: E402
from test_enable_codex_macos import PYTHON, SIGNED_IN, _codex_files, _exe, _mac, _program, _run  # noqa: E402

SYSTEMS = [pytest.param(_linux, id="linux", marks=ON_LINUX), pytest.param(_mac, id="mac")]


def _real_routing(tmp_path: Path, bot: Path, log: Path, env: dict) -> dict:
    """The step's tree with the real preprocessor/, on this interpreter."""
    (tmp_path / "preprocessor").symlink_to(REPO / "preprocessor")
    _exe(tmp_path / "fake" / "python3", _python(tmp_path) + f'exec "{sys.executable}" "$@"\n')
    _exe(tmp_path / "homebrew/opt/python@3.12/libexec/bin/python3",
         _python(tmp_path) + PYTHON.format(log=log).split("\n", 1)[1])
    home = tmp_path / "home"
    (bot / ".ea" / "config").mkdir(parents=True)
    (bot / ".ea" / "config" / "ea-config.json").write_text("{}\n")
    (home / ".ea").symlink_to(bot / ".ea")
    (home / ".ea-private").mkdir(mode=0o700)
    (home / ".local/share/ea-system").mkdir(parents=True, exist_ok=True)
    return {**env, "EA_BOT_HOME": str(bot), "EA_DIR": str(bot / ".ea"), "EA_PRIVATE_DIR": str(home / ".ea-private")}


def _case(host, tmp_path, *, models=None, worker=None, claude=None, **kw):
    """`claude` None: ea-bot has no Claude Code; else whether it is signed
    in to it."""
    bot, src, log, env = host(tmp_path, **kw)
    env = _real_routing(tmp_path, bot, log, env)
    home = tmp_path / "home"
    if models:
        picked(home, models)
    if worker:
        (home / ".local/share/ea-system/harness").write_text(worker + "\n")
    if claude is not None:
        _claude(bot, signed_in=claude)
    # The step finds a sign-in where the real program keeps it.
    (bot / ".codex").mkdir()
    (bot / ".codex" / "auth.json").write_text("MADE-UP\n")
    return bot, src, home, env


@pytest.mark.parametrize("host", SYSTEMS)
@pytest.mark.parametrize("claude", [None, False])
def test_codex_alone_ends_with_codex_doing_the_work(tmp_path, host, claude):
    """The Claude program without a sign-in counts for nothing."""
    _bot, _src, home, env = _case(host, tmp_path, models="codex", worker="codex", claude=claude)
    r = _run(env)
    assert r.returncode == 0 and "not updated" not in r.stderr, r.stdout + r.stderr
    assert _now(tmp_path, env) == (["codex"], "codex")
    assert (home / ".local/share/ea-system/models").read_text() == "codex\n"
    assert "Claude" not in r.stdout + r.stderr and "You are done with this step" in r.stdout


@pytest.mark.parametrize("host", SYSTEMS)
def test_a_claude_sign_in_that_is_there_is_never_recorded_as_gone(tmp_path, host):
    _bot, _src, _home, env = _case(host, tmp_path, models="codex", worker="codex", claude=True)
    r = _run(env)
    assert r.returncode == 0, r.stderr
    assert _now(tmp_path, env) == (["claude", "codex"], "codex")


@pytest.mark.parametrize("host", SYSTEMS)
@pytest.mark.parametrize("worker, chosen", [("codex", "codex"), ("claude", "")])
def test_with_both_the_persons_pick_does_the_work(tmp_path, host, worker, chosen):
    """No pick saved is Claude, as on every install with Claude first."""
    _bot, _src, _home, env = _case(host, tmp_path, models="claude codex", worker=worker, claude=True)
    r = _run(env)
    assert r.returncode == 0, r.stderr
    assert _now(tmp_path, env) == (["claude", "codex"], chosen)
    assert f"both set up. {worker.capitalize()} does the work." in r.stdout
    assert 'Settings page has the choice "Claude or Codex"' in r.stdout


@pytest.mark.parametrize("host", SYSTEMS)
def test_with_both_and_claude_never_signed_in_the_step_says_how_to_add_it(tmp_path, host):
    _bot, _src, _home, env = _case(host, tmp_path, models="claude codex", worker="claude", claude=False)
    _owner(tmp_path, env, "set-up", "--remove", "claude")      # as the root step does
    r = _run(env)
    assert r.returncode == 0, r.stderr
    assert _now(tmp_path, env)[0] == ["codex"]
    assert re.search(r"To add Claude too, run: bash \S+/scripts/install/ea-bot-token\.sh", r.stdout)


@pytest.mark.parametrize("host", SYSTEMS)
@pytest.mark.parametrize("before", [None, "codex", "claude"])
def test_codex_added_to_an_install_with_claude_moves_no_work(tmp_path, host, before):
    """An install made before the question can hold the name of the program
    that ran setup. It is no pick, on the first run of the step or a later one."""
    _bot, _src, home, env = _case(host, tmp_path, worker=before, claude=True)
    for _ in range(2):
        r = _run(env)
        assert r.returncode == 0, r.stderr
        assert _now(tmp_path, env) == (["claude", "codex"], "")
        assert (home / ".local/share/ea-system/models").read_text() == "claude codex\n"
        assert 'both set up. Claude does the work. The web app' in r.stdout


@pytest.mark.parametrize("host", SYSTEMS)
def test_a_choice_of_codex_made_before_the_question_is_the_one_written_down(tmp_path, host):
    _bot, _src, home, env = _case(host, tmp_path, claude=True)
    assert _run(env).returncode == 0
    _owner(tmp_path, env, "set-hosted", "codex")
    (home / ".local/share/ea-system/models").unlink()
    (home / ".local/share/ea-system/harness").write_text("claude\n")
    r = _run(env)
    assert r.returncode == 0, r.stderr
    assert _now(tmp_path, env) == (["claude", "codex"], "codex")
    assert (home / ".local/share/ea-system/harness").read_text() == "codex\n"
    assert "both set up. Codex does the work." in r.stdout


@pytest.mark.parametrize("host", SYSTEMS)
def test_with_no_answer_and_no_claude_the_work_stays_with_codex(tmp_path, host):
    _bot, _src, home, env = _case(host, tmp_path, worker="claude")
    r = _run(env)
    assert r.returncode == 0, r.stderr
    assert _now(tmp_path, env) == (["codex"], "codex")
    assert (home / ".local/share/ea-system/harness").read_text() == "codex\n"


@pytest.mark.parametrize("host", SYSTEMS)
def test_the_step_never_changes_a_choice_that_is_made(tmp_path, host):
    _bot, _src, _home, env = _case(host, tmp_path, models="claude codex", worker="codex", claude=True)
    _owner(tmp_path, env, "set-hosted", "claude")
    assert _run(env).returncode == 0
    assert _now(tmp_path, env) == (["claude", "codex"], "claude")


def test_on_a_mac_a_refused_codex_promises_no_claude_that_is_not_there(tmp_path):
    bot, src, home, env = _case(_mac, tmp_path, models="codex", worker="codex", signed_in=True)
    assert _run(env).returncode == 0
    log = tmp_path / "log"
    _program(bot / ".local" / "codex-vendor", log, SIGNED_IN, ok=False)
    _program(src, log, SIGNED_IN, ok=False)
    r = _run(env)
    said = " ".join(r.stderr.split())
    assert r.returncode == 1 and _codex_files(bot) == []
    assert "Claude does" not in said and "set-hosted claude" not in said and "safe choice" not in said
    assert "the briefing, other scheduled work and chats stop until it has one" in said
    assert "Claude is not set up on this computer. To add it, run: bash " in said
    assert "update macOS and Codex, then run this again" in said

if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
