"""The three installs: Claude alone, Codex alone, both.

What install.sh was told (deploy/models.sh reads it) decides which steps
ask for which sign-in, and the steps write down what is set up. The root
step, deploy/enable-codex.sh and scripts/install/ea-bot-token.sh run here on
the fake hosts of apply_host_fakes.py, apply_host_macos_fakes.py and
test_enable_codex_macos.py, the last two scripts with the real
preprocessor/model_routing.py. No real Codex, Claude, account, login,
download or model."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import apply_host_fakes as linux_host  # noqa: E402
import apply_host_macos_fakes as mac_host  # noqa: E402
import host_tools  # noqa: E402
from apply_host_fakes import _logged, _on_a_terminal, picked  # noqa: E402
from test_enable_codex_linux import _linux  # noqa: E402
from test_enable_codex_macos import PYTHON, SIGNED_IN, _codex_files, _exe, _mac, _program, _run  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
ON_LINUX = pytest.mark.skipif(sys.platform == "darwin", reason="the step's Linux form")
NOT_ROOT = pytest.mark.skipif(os.geteuid() == 0, reason="the owner is the test's user, never root")
SYSTEMS = [pytest.param(_linux, id="linux", marks=ON_LINUX), pytest.param(_mac, id="mac")]
REMOVE = "model_routing set-up --remove claude"


# ── deploy/models.sh ─────────────────────────────────────────────────

def _models(home: Path, code: str) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", "-c", f'. "{REPO}/deploy/models.sh"; {code}', "x", str(home)],
                          capture_output=True, text=True, env={"PATH": host_tools.stub_path(), "HOME": str(home)})


@pytest.mark.parametrize("text, claude, codex", [
    (None, True, False), ("", True, False), ("claude\n", True, False), ("codex\n", False, True),
    ("claude codex\n", True, True), ("something else\n", True, False)])
def test_every_step_reads_the_answer_the_same_way(tmp_path, text, claude, codex):
    """With no answer, as on an install made before the question, Claude is
    wanted, so each step does what it did."""
    f = tmp_path / ".local/share/ea-system/models"
    if text is not None:
        f.parent.mkdir(parents=True)
        f.write_text(text)
    assert (_models(tmp_path, 'models_want_claude "$1"').returncode == 0) is claude
    assert (_models(tmp_path, 'models_want_codex "$1"').returncode == 0) is codex


@pytest.mark.parametrize("had, add, now", [
    (None, "codex", "claude codex"), ("claude", "codex", "claude codex"), ("codex", "claude", "claude codex"),
    ("codex", "codex", "codex"), ("claude codex", "claude", "claude codex"), (None, "claude", "")])
def test_a_second_model_is_added_to_the_answer(tmp_path, had, add, now):
    (tmp_path / ".local/share/ea-system").mkdir(parents=True)
    if had:
        picked(tmp_path, had)
    assert _models(tmp_path, f'models_add "$1" {add}').returncode == 0
    assert _models(tmp_path, 'models_picked "$1"').stdout.strip() == now


# ── the one root step ────────────────────────────────────────────────

HOSTS = [pytest.param(linux_host, id="linux", marks=ON_LINUX), pytest.param(mac_host, id="mac", marks=NOT_ROOT)]


def _root_step(host, tmp_path, models, *, token=None):
    script, env, log, state, owner = host._host(tmp_path)
    if models:
        picked(owner, models)
    if token is not None:
        (script.parents[1] / "scripts/install/ea-bot-token.sh").write_text(token)
    rc, out = _on_a_terminal(script, env, f"{host.WEB_URL}\n8470\n{host.WEB_LOGIN}\nyes\n")
    return rc, out, log, (script, env, state, owner)


@pytest.mark.parametrize("host", HOSTS)
def test_with_codex_alone_the_root_step_asks_for_no_claude_login(tmp_path, host):
    rc, out, log, (script, env, _state, _owner) = _root_step(host, tmp_path, "codex")
    assert rc == 0, out
    said = _logged(log)
    assert not [ln for ln in said if ln.startswith("ea-bot-token")] and REMOVE in said
    assert "Claude" not in out, "nothing on the screen names a program the person did not pick"
    assert re.search(r"Next: sign \S+ in to Codex\. As yourself, without sudo, run", out)
    assert out.rstrip().endswith(f"bash {script.parent}/enable-codex.sh")
    # Once Codex is signed in, a later run says nothing of it.
    (tmp_path / "bot" / ".codex").mkdir()
    (tmp_path / "bot" / ".codex" / "auth.json").write_text("MADE-UP\n")
    r = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL)
    assert r.returncode == 0 and "all done" in r.stdout and "enable-codex" not in r.stdout, r.stdout + r.stderr


@ON_LINUX
def test_the_plan_with_codex_alone_names_no_claude_step(tmp_path):
    script, env, log, _state, owner = linux_host._host(tmp_path)
    picked(owner, "codex")
    r = subprocess.run(["bash", str(script), "--plan"], capture_output=True, text=True, env=env,
                       stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Claude" not in r.stdout and "ea-bot-token" not in r.stdout and _logged(log) == []


@pytest.mark.parametrize("host", HOSTS)
@pytest.mark.parametrize("models", [None, "claude", "claude codex"])
def test_with_claude_picked_the_root_step_signs_it_in(tmp_path, host, models):
    rc, out, log, _ = _root_step(host, tmp_path, models)
    assert rc == 0, out
    said = _logged(log)
    assert [ln for ln in said if ln.startswith("ea-bot-token")] and REMOVE not in said
    assert ("Next: sign" in out) is (models == "claude codex")


@pytest.mark.parametrize("host", HOSTS)
@pytest.mark.parametrize("models, recorded", [("claude codex", True), ("claude", False), (None, False)])
def test_a_claude_that_was_never_signed_in_is_recorded_only_beside_codex(tmp_path, host, models, recorded):
    """With Claude alone the record stays as it is, so that the doctor goes
    on saying that the sign-in is missing."""
    rc, out, log, _ = _root_step(host, tmp_path, models, token="exit 1\n")
    assert rc == 1, out
    assert (REMOVE in _logged(log)) is recorded
    assert ("Claude is not signed in, so" in out) is recorded
    if recorded:
        assert "To add Claude, run: bash " in out


# ── deploy/enable-codex.sh ───────────────────────────────────────────

ROUTING = REPO / "preprocessor/model_routing.py"
# The real model_routing.py, for an owner whose passwd home is the test's
# $HOME: the way to the EA tree is the one thing a test cannot set.
AS_OWNER = """import os, runpy, sys
from pathlib import Path
sys.path.insert(0, {pre!r})
import owner_trust
owner_trust.install_ea_dir = lambda: Path(os.environ["HOME"]) / ".ea"
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


def _python(tmp_path: Path) -> str:
    """The text of a python3 that runs model_routing.py as that owner."""
    (tmp_path / "as-owner.py").write_text(AS_OWNER.format(pre=str(REPO / "preprocessor")))
    return (f'#!/bin/sh\ncase "$1" in *model_routing.py) exec "{sys.executable}" "{tmp_path}/as-owner.py" "$@" ;; '
            f'esac\n')


def _owner(tmp_path: Path, env: dict, *args: str) -> subprocess.CompletedProcess:
    r = subprocess.run([sys.executable, str(tmp_path / "as-owner.py"), str(ROUTING), *args],
                       capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    return r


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


def _claude(bot: Path, *, signed_in: bool) -> None:
    _exe(bot / ".local" / "bin" / "claude", "#!/bin/sh\n")
    if signed_in:
        (bot / ".claude").mkdir(exist_ok=True)
        (bot / ".claude" / ".credentials.json").write_text('{"made": "up"}\n')


def _now(tmp_path: Path, env: dict) -> tuple[list[str], str]:
    """(the models set up, the one the person's switch names or '')."""
    show = json.loads(_owner(tmp_path, env, "show", "--json").stdout)
    return show["set_up"], show["hosted_default"] if show["hosted_default_set"] else ""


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


# ── scripts/install/ea-bot-token.sh ──────────────────────────────────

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
    raise SystemExit(pytest.main([__file__, "-v"]))
