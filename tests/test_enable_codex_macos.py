"""deploy/enable-codex.sh on a Mac: the same step in a Mac's form.

A fake Mac: `uname` says Darwin, `dscl` names a home under tmp_path, `sudo`
only runs the rest of its line as the test's own user, and Homebrew, the
owner's Codex and the assistant's copy of the code are folders of the
test's. The step's own copy, settings and order run for real, on Linux and
on the macOS wall alike. No real Codex, account, login or model."""
from __future__ import annotations

import hashlib
import os
import shlex
import signal
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preprocessor"))
import host_tools  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "deploy" / "enable-codex.sh"
CODEX = """#!/bin/sh
# sandbox: {word}
echo "codex $* from=$0" >> "{log}"
case "$1 $2" in
    "--version ") echo "codex-cli 0.0.0-test" ;;
    "login status") {status} ;;
esac
"""
# The assistant's python3: it logs the script it was handed; the check
# passes for a Codex whose own text says that its sandbox holds, says that
# a command got out for one that says "open", and does as told for "exit N"
# (N is its exit code) and "interrupt" (Ctrl-C reaches the whole group).
PYTHON = """#!/bin/sh
echo "python3 $(basename "$1") $2" >> "{log}"
case "$1" in
    *codex_confined.py)
        f="$EA_CODEX_BIN"
        [ "$f" != "$HOME/.local/bin/codex" ] || f="$HOME/.local/codex-vendor/bin/codex"
        if grep -q "sandbox: holds" "$f"; then echo '{{"ok": true, "detail": "made up"}}'; exit 0; fi
        echo "check config=$(grep '^model =' "$CODEX_HOME/config.toml")" >> "{log}"
        if grep -q "sandbox: interrupt" "$f"; then kill -INT 0; sleep 5; exit 0; fi
        rc=$(sed -n 's/^# sandbox: exit //p' "$f")
        echo '{{"ok": false, "detail": "made up"}}'; exit "${{rc:-3}}" ;;
esac
"""
# Where the step looks for Homebrew; the tests' copy of it looks in tmp_path.
BREW = 'BREW_PREFIXES="/opt/homebrew /usr/local"'


def _exe(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(0o755)
    return path


def _program(root: Path, log: Path, status: str, ok: bool | str = True) -> Path:
    word = ok if isinstance(ok, str) else ("holds" if ok else "open")
    return _exe(root / "bin" / "codex", CODEX.format(log=log, status=status, word=word))


def _package(root: Path, log: Path, status: str, ok: bool = True) -> Path:
    """Codex's package as each installer lays it down."""
    _program(root, log, status, ok)
    _exe(root / "bin" / "codex-code-mode-host", "#!/bin/sh\n")
    (root / "codex-package.json").write_text("{}\n")
    _exe(root / "codex-path" / "rg", "#!/bin/sh\n")
    (root / "codex-resources").mkdir()
    (root / "codex-resources" / "notes").write_text("x\n")
    return root


def _install(kind: str, tmp_path: Path, log: Path, status: str, ok: bool) -> tuple[Path, Path]:
    """(the folder on the owner's PATH, the package behind it)."""
    if kind == "npm":
        pkg = tmp_path / "npm" / "lib" / "node_modules" / "@openai" / "codex"
        src = _package(pkg / "node_modules" / "@openai" / "codex-darwin-arm64" / "vendor"
                       / "aarch64-apple-darwin", log, status, ok)
        first = _exe(pkg / "bin" / "codex.js", "// launcher\n")
        on_path = tmp_path / "npm" / "bin"
        to = "../lib/node_modules/@openai/codex/bin/codex.js"
    elif kind == "homebrew":
        src = _package(tmp_path / "brew" / "Caskroom" / "codex" / "0.0.0", log, status, ok)
        first, on_path = src / "bin" / "codex", tmp_path / "brew" / "bin"
        to = "../Caskroom/codex/0.0.0/bin/codex"
    else:
        src = _package(tmp_path / "home" / ".codex" / "packages" / "standalone" / "releases"
                       / "0.0.0-aarch64-apple-darwin", log, status, ok)
        first, on_path = src / "bin" / "codex", tmp_path / "home" / ".local" / "bin"
        to = str(first)
    on_path.mkdir(parents=True, exist_ok=True)
    (on_path / "codex").symlink_to(to)
    assert (on_path / "codex").resolve() == first.resolve()
    return on_path, src


SIGNED_IN = 'echo "Logged in using a made-up account" >&2'     # Codex says this on standard error


def _mac(tmp_path, kind="npm", ok=True, python="3.12", signed_in=False, model='model = "m-test"\n'):
    log = tmp_path / "log"
    log.touch()
    bot, brew, fake = tmp_path / "ea-bot", tmp_path / "homebrew", tmp_path / "fake"
    bot.mkdir()
    for name in ("codex_cli.py", "codex_confined.py"):
        p = bot / "ea-system" / "preprocessor" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("")
    on_path, src = _install(kind, tmp_path, log, SIGNED_IN if signed_in else "exit 1", ok)
    _exe(fake / "uname", "#!/bin/sh\necho Darwin\n")
    _exe(fake / "dscl", f'#!/bin/sh\necho "NFSHomeDirectory: {bot}"\n')
    _exe(fake / "sudo", '#!/bin/sh\n[ "$1 $2" = "-u ea-bot" ] || { echo "sudo $*" >&2; exit 9; }\n'
                        'shift 2\n[ "$1" != -n ] || shift\nexec "$@"\n')
    if python:
        _exe(brew / "opt" / f"python@{python}" / "libexec" / "bin" / "python3",
             PYTHON.format(log=log))
    text = SCRIPT.read_text()
    assert text.count(BREW) == 1
    (tmp_path / "deploy").mkdir()
    (tmp_path / "deploy" / SCRIPT.name).write_text(text.replace(BREW, f'BREW_PREFIXES="{brew}"'))
    (tmp_path / "deploy" / "models.sh").write_text((REPO / "deploy" / "models.sh").read_text())
    (tmp_path / "home" / ".codex").mkdir(parents=True, exist_ok=True)
    (tmp_path / "home" / ".codex" / "config.toml").write_text(model)
    # Made up, and never to be read: the owner's own login.
    (tmp_path / "home" / ".codex" / "auth.json").write_text("MADE-UP-LOGIN\n")
    env = {"HOME": str(tmp_path / "home"), "STEP": str(tmp_path / "deploy" / SCRIPT.name),
           "PATH": host_tools.stub_path(fake, on_path, base="/usr/bin:/bin")}
    return bot, src, log, env


def _run(env, *args):
    """In a group of its own, with Ctrl-C at its default as in a terminal."""
    return subprocess.run(["/bin/bash", env["STEP"], *args], capture_output=True, text=True,
                          env=env, timeout=60, start_new_session=True,
                          preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))


@pytest.mark.parametrize("kind", ["npm", "homebrew", "direct"])
def test_the_owners_codex_is_found_behind_each_installer(tmp_path, kind):
    _bot, src, _log, env = _mac(tmp_path, kind)
    r = _run(env, "--print-source")
    assert r.returncode == 0, r.stderr
    assert Path(r.stdout.strip()) == src.resolve()


@pytest.mark.parametrize("kind", ["npm", "homebrew", "direct"])
def test_the_step_copies_checks_signs_in_and_probes_in_that_order(tmp_path, kind):
    bot, src, log, env = _mac(tmp_path, kind)
    r = _run(env)
    assert r.returncode == 0, r.stdout + r.stderr
    vendor = bot / ".local" / "codex-vendor"
    for f in ("bin/codex", "bin/codex-code-mode-host", "codex-package.json", "codex-path/rg",
              "codex-resources/notes"):
        assert (vendor / f).read_bytes() == (src / f).read_bytes(), f
    assert os.access(vendor / "bin" / "codex", os.X_OK) and os.access(vendor / "codex-path" / "rg", os.X_OK)
    said = log.read_text().splitlines()
    assert [ln.split(" from=")[0] for ln in said] == [
        "codex --version", "python3 codex_confined.py check", "codex login status",
        "codex login --device-auth", "python3 codex_cli.py probe", "python3 model_routing.py set-up",
        "python3 model_routing.py needs", "python3 model_routing.py show", "python3 model_routing.py needs",
        "python3 model_routing.py show"]
    conf = (bot / ".codex" / "config.toml").read_text()
    assert 'model = "m-test"' in conf and "network_access = false" in conf
    assert (bot / ".codex" / "config.toml").stat().st_mode & 0o077 == 0
    assert (bot / ".local" / "state" / "ea-lanes").is_dir(), "a turn's last message goes there"


def test_codex_starts_from_its_package_never_through_a_link(tmp_path):
    """A Mac program sees the path it was started by: through a link in
    .local/bin Codex looks for its other programs there and runs none."""
    bot, _src, log, env = _mac(tmp_path)
    assert _run(env).returncode == 0
    first = bot / ".local" / "bin" / "codex"
    assert first.is_file() and not first.is_symlink()
    assert f"codex login status from={bot}/.local/codex-vendor/bin/codex" in log.read_text()


def test_a_second_run_replaces_the_programs_and_keeps_the_sign_in(tmp_path):
    """A signed program written over in place is killed by macOS, so each
    file is a new one with the old one's name."""
    bot, _src, log, env = _mac(tmp_path, signed_in=True)
    assert _run(env).returncode == 0
    vendor = bot / ".local" / "codex-vendor"
    prog = vendor / "bin" / "codex"
    prog.write_text(prog.read_text() + "# an older one\n")
    (vendor / "codex-resources" / "of-an-older-codex").write_text("x")
    with prog.open() as held:   # the old file stays, so its number is not given out again
        old = os.fstat(held.fileno()).st_ino
        r = _run(env)
        assert r.returncode == 0, r.stdout + r.stderr
        assert prog.stat().st_ino != old
    assert "an older one" not in prog.read_text()
    assert not list(bot.rglob("*.new")) and not list(bot.rglob("*.old"))
    assert sorted(p.name for p in vendor.iterdir()) == ["bin", "codex-package.json", "codex-path", "codex-resources"]
    assert [p.name for p in (vendor / "codex-resources").iterdir()] == ["notes"]
    assert "already logged in" in r.stdout and "device-auth" not in log.read_text()


def test_a_mac_where_the_sandbox_is_not_shown_to_hold_gets_no_sign_in(tmp_path):
    bot, _src, log, env = _mac(tmp_path, ok=False)
    r = _run(env)
    assert r.returncode == 1
    assert '"detail": "made up"' in r.stdout
    assert "stopped before the sign-in" in r.stderr and "set-hosted claude" in r.stderr
    assert "login" not in log.read_text() and "probe" not in log.read_text()
    assert _codex_files(bot) == [], "the doctor asks about a Codex that is there"


def _state(bot: Path) -> dict:
    """ea-bot's Codex and settings: {path: content}."""
    return {str(p.relative_to(bot)): p.read_bytes() for p in bot.rglob("*")
            if p.is_file() and "ea-system" not in p.parts}


def _updated(tmp_path, old: bool | str, new: bool | str):
    """A Mac where the first run went well and a second one meets `new`,
    with settings of another model: (bot, log, env, what ea-bot has)."""
    bot, src, log, env = _mac(tmp_path, signed_in=True)
    assert _run(env).returncode == 0
    _program(bot / ".local" / "codex-vendor", log, SIGNED_IN, ok=old)
    _program(src, log, SIGNED_IN, ok=new)
    (tmp_path / "home" / ".codex" / "config.toml").write_text('model = "m-newer"\n')
    log.write_text("")
    return bot, log, env, _state(bot)


def _record(tmp_path) -> Path:
    """What hosted_text reads before the owner's own Codex sorts mail."""
    import hosted_text
    return tmp_path / "home" / ".ea-private" / hosted_text.CODEX_CHECKED


def _lines(own: Path) -> str:
    """The record of a pass of `own` as npm installs it: launcher, program."""
    program = next(own.resolve().parents[1].rglob("vendor/*/bin/codex"))
    return "".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p}\n" for p in (own.resolve(), program))


def _sorts_mail(tmp_path, monkeypatch, own: Path) -> bool:
    import hosted_text
    monkeypatch.setenv("EA_PRIVATE_DIR", str(_record(tmp_path).parent))
    monkeypatch.setenv("EA_BOT_HOME", str(tmp_path / "ea-bot"))
    with monkeypatch.context() as m:
        m.setattr(hosted_text.sys, "platform", "darwin")
        return hosted_text.owner_checked(str(own))


@pytest.mark.parametrize("kind", ["npm", "homebrew", "direct"])
def test_an_update_of_the_owners_codex_needs_the_step_again(tmp_path, monkeypatch, kind):
    _bot, src, log, env = _mac(tmp_path, kind, signed_in=True)
    own = {"npm": tmp_path / "npm", "homebrew": tmp_path / "brew",
           "direct": tmp_path / "home" / ".local"}[kind] / "bin" / "codex"
    r = _run(env)
    assert r.returncode == 0 and "second Codex" not in r.stderr, r.stderr
    assert _sorts_mail(tmp_path, monkeypatch, own)
    (src / "bin" / "codex").write_text((src / "bin" / "codex").read_text() + "# a newer one\n")
    assert not _sorts_mail(tmp_path, monkeypatch, own)
    assert _run(env).returncode == 0
    assert _sorts_mail(tmp_path, monkeypatch, own)


def test_the_step_names_the_codex_that_scheduled_work_starts(tmp_path, monkeypatch):
    _bot, _src, log, env = _mac(tmp_path, signed_in=True)
    first = tmp_path / "npm" / "bin" / "codex"
    second = _package(tmp_path / "homebrew", log, SIGNED_IN) / "bin" / "codex"
    r = _run(env)
    assert r.returncode == 0 and f"EA_CODEX_BIN={second} bash " in r.stderr
    assert _sorts_mail(tmp_path, monkeypatch, first) and not _sorts_mail(tmp_path, monkeypatch, second)
    r = _run({**env, "EA_CODEX_BIN": str(second)})
    assert r.returncode == 0 and "second Codex" not in r.stderr, r.stderr
    assert _sorts_mail(tmp_path, monkeypatch, second) and not _sorts_mail(tmp_path, monkeypatch, first)


@pytest.mark.parametrize("new", [False, "exit 1", "interrupt"])
def test_only_a_pass_leaves_a_record_of_the_owners_codex(tmp_path, new):
    _bot, src, log, env = _mac(tmp_path, signed_in=True)
    record, own = _record(tmp_path), tmp_path / "npm" / "bin" / "codex"
    assert _run(env).returncode == 0
    assert record.read_text() == _lines(own)
    assert record.stat().st_mode & 0o077 == 0 and record.parent.stat().st_mode & 0o077 == 0
    _program(src, log, SIGNED_IN, ok=new)
    r = _run(env)
    assert r.returncode != 0 and "sorts no mail" in r.stderr and not record.exists()
    _program(src, log, SIGNED_IN, ok=True)
    assert _run(env).returncode == 0
    assert record.read_text() == _lines(own)


def test_a_pass_of_another_codex_is_no_record_for_the_owners_own(tmp_path):
    bot, log, env, _before = _updated(tmp_path, True, False)
    other = _package(tmp_path / "other", log, SIGNED_IN)
    for own_was_refused in (False, True):
        if own_was_refused:
            assert _run(env).returncode == 1
        r = _run({**env, "EA_CODEX_SRC": str(other)})
        assert r.returncode == 0, r.stderr
        assert "is not the one your own account starts" in r.stderr and not _record(tmp_path).exists()
    # The same option with the owner's own package is a record.
    src = next((tmp_path / "npm").rglob("vendor/*/bin/codex")).parents[1]
    _program(src, log, SIGNED_IN, ok=True)
    assert _run({**env, "EA_CODEX_SRC": str(src)}).returncode == 0
    assert _record(tmp_path).is_file() and _codex_files(bot)


def test_a_record_that_cannot_be_removed_stops_the_step_before_the_check(tmp_path):
    _bot, log, env, _before = _updated(tmp_path, True, False)
    record = _record(tmp_path)
    record.unlink()
    (record / "x").mkdir(parents=True)     # `rm -f` refuses a folder, for any user
    r = _run(env)
    assert r.returncode == 1 and "the check was not run" in r.stderr and "set-hosted claude" in r.stderr
    assert "sorts no mail" not in r.stderr and "codex_confined.py" not in log.read_text()


def test_a_record_that_cannot_be_written_leaves_the_mail_to_claude(tmp_path):
    _bot, _src, _log, env = _mac(tmp_path, signed_in=True)
    (tmp_path / "private").symlink_to(tmp_path / "nowhere")     # no folder, and none can be made there
    r = _run({**env, "EA_PRIVATE_DIR": str(tmp_path / "private")})
    assert r.returncode == 0 and "cannot be written, so your own Codex sorts no mail" in r.stderr, r.stderr
    assert "4/4 probe" in r.stdout and not (tmp_path / "nowhere").exists()


@pytest.mark.parametrize("old,new", [(True, False), (True, "exit 1"), (True, "exit 130"), (True, "interrupt"),
                                     ("exit 1", "exit 1"), ("exit 130", False), ("interrupt", False)])
def test_a_refused_or_stopped_update_leaves_the_old_codex_and_its_settings(tmp_path, old, new):
    """Only an answer that a command got out removes a Codex: a check with
    no clear answer and Ctrl-C do not, and Ctrl-C ends the step."""
    bot, log, env, before = _updated(tmp_path, old, new)
    r = _run(env)
    assert _state(bot) == before, r.stderr
    assert _codex_files(bot) == [".local/bin/codex", ".local/codex-vendor"]
    assert "login" not in log.read_text() and "is removed" not in r.stderr
    stops = ("exit 130", "interrupt")
    if new in stops or old in stops:
        assert r.returncode in (130, -signal.SIGINT) and "stopped. The new Codex is not installed" in r.stderr
        assert log.read_text().count("codex_confined.py") == (1 if new in stops else 2)
    else:
        assert r.returncode == 1
        assert ("no clear answer" in r.stderr) == (old == "exit 1")


def test_each_check_runs_with_the_settings_its_codex_would_have(tmp_path):
    _bot, log, env, _before = _updated(tmp_path, False, False)
    _run({**env, "EA_CODEX_MODEL": "m-asked"})
    assert [ln for ln in log.read_text().splitlines() if ln.startswith("check ")] == [
        'check config=model = "m-asked"', 'check config=model = "m-test"']


def test_an_update_that_holds_keeps_the_model_and_the_effort_unless_told(tmp_path):
    bot, _log, env, _before = _updated(tmp_path, True, True)
    conf = bot / ".codex" / "config.toml"
    conf.write_text(conf.read_text().replace('"medium"', '"high"'))
    assert _run(env).returncode == 0
    assert 'model = "m-test"\nmodel_reasoning_effort = "high"' in conf.read_text()
    assert _run({**env, "EA_CODEX_MODEL": "m-asked"}).returncode == 0
    assert 'model = "m-asked"\nmodel_reasoning_effort = "high"' in conf.read_text()
    assert conf.stat().st_mode & 0o077 == 0


def test_a_step_that_fails_before_the_check_leaves_nothing_of_the_new_copy(tmp_path):
    bot, _log, env, before = _updated(tmp_path, True, True)
    new = next((tmp_path / "npm").rglob("vendor/*/bin/codex"))
    _exe(new, "#!/bin/sh\nexit 7\n")
    r = _run(env)
    assert r.returncode == 7 and "The new Codex is not installed" in r.stderr
    assert _state(bot) == before and _codex_files(bot) == [".local/bin/codex", ".local/codex-vendor"]


def test_a_codex_left_between_the_two_moves_goes_back_first(tmp_path):
    bot, _log, env, before = _updated(tmp_path, True, False)
    vendor = bot / ".local" / "codex-vendor"
    vendor.rename(vendor.with_name("codex-vendor.old"))
    r = _run(env)
    assert r.returncode == 1 and "It stays" in r.stderr
    assert _state(bot) == before


def test_a_stale_older_copy_never_comes_back(tmp_path):
    """The moves were done and only the last removal was not: with the Codex
    in use removed by the check, a later run finds no other one."""
    bot, _log, env, _before = _updated(tmp_path, False, False)
    _exe(bot / ".local" / "codex-vendor.old" / "bin" / "codex", "#!/bin/sh\n")
    assert _run(env).returncode == 1
    assert _codex_files(bot) == []


def test_the_text_after_a_removal_says_what_happens_and_how_to_give_the_work_to_claude(tmp_path):
    _bot, _log, env, _before = _updated(tmp_path, False, False)
    said = _run(env).stderr
    assert "Claude does the work until ea-bot has it" in said
    assert "Work that it started before this goes on until it ends" in said
    line = next(ln for ln in said.splitlines() if ln.endswith("set-hosted claude"))
    py, script, *rest = shlex.split(line.split("run: ")[1])
    assert py == str(tmp_path / "homebrew/opt/python@3.12/libexec/bin/python3")
    assert script == str(tmp_path / "preprocessor" / "model_routing.py") and rest == ["set-hosted", "claude"]
    assert "stays on Codex after that" in said and "set-hosted --clear-task <task>" in said


def _codex_files(bot: Path) -> list[str]:
    return sorted(str(p.relative_to(bot)) for d in (".local/bin", ".local") for p in (bot / d).glob("codex*"))


def test_an_update_that_does_not_hold_never_replaces_the_codex_that_does(tmp_path):
    bot, src, log, env = _mac(tmp_path, signed_in=True)
    assert _run(env).returncode == 0
    before = (bot / ".local" / "codex-vendor" / "bin" / "codex").read_bytes()
    _program(src, log, SIGNED_IN, ok=False)
    log.write_text("")
    r = _run(env)
    assert r.returncode == 1 and "stopped before the sign-in" in r.stderr and "It stays" in r.stderr
    assert (bot / ".local" / "codex-vendor" / "bin" / "codex").read_bytes() == before
    assert _codex_files(bot) == [".local/bin/codex", ".local/codex-vendor"]
    assert "login" not in log.read_text() and "probe" not in log.read_text()


def test_a_codex_already_there_that_does_not_hold_is_removed(tmp_path):
    """The sign-in stays, so nothing but the program keeps a turn from it."""
    bot, src, log, env = _mac(tmp_path, signed_in=True)
    assert _run(env).returncode == 0
    login = bot / ".codex" / "auth.json"
    login.write_text("made up")
    _program(src, log, SIGNED_IN, ok=False)
    _program(bot / ".local" / "codex-vendor", log, SIGNED_IN, ok=False)
    r = _run(env)
    assert r.returncode == 1 and "is removed" in r.stderr and "set-hosted claude" in r.stderr
    assert _codex_files(bot) == [] and login.exists()


def test_an_older_copy_of_the_code_is_named_as_the_cause(tmp_path):
    bot, _src, log, env = _mac(tmp_path)
    (bot / "ea-system" / "preprocessor" / "codex_confined.py").unlink()
    r = _run(env)
    assert r.returncode == 1 and "scripts/deploy.sh" in r.stderr
    assert "cannot do the work" not in r.stderr
    assert not (bot / ".local").exists() and log.read_text() == ""


def test_the_step_and_the_turns_look_for_homebrew_in_the_same_places():
    sys.path.insert(0, str(REPO / "preprocessor"))
    import codex_harness
    text = SCRIPT.read_text()
    assert f'BREW_PREFIXES="{" ".join(codex_harness.BREW_PREFIXES)}"' in text
    assert f"for v in {' '.join(codex_harness.BREW_PYTHONS)}; do" in text


def test_with_no_homebrew_python_the_step_changes_nothing(tmp_path):
    bot, _src, log, env = _mac(tmp_path, python="")
    r = _run(env)
    assert r.returncode == 1 and "brew install python@3.12" in r.stderr
    assert not (bot / ".local").exists() and log.read_text() == ""


@pytest.mark.parametrize("model", ["", 'approval_policy = "never"\n'])
def test_settings_that_name_no_model_get_the_default(tmp_path, model):
    bot, _src, _log, env = _mac(tmp_path, model=model)
    r = _run(env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert 'model = "gpt-5.6-sol"' in (bot / ".codex" / "config.toml").read_text()


def test_the_owners_login_goes_nowhere(tmp_path):
    bot, _src, _log, env = _mac(tmp_path, "direct")
    r = _run(env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "MADE-UP-LOGIN" not in r.stdout + r.stderr
    for f in (p for p in bot.rglob("*") if p.is_file()):
        assert b"MADE-UP-LOGIN" not in f.read_bytes(), f
    assert "auth.json" not in SCRIPT.read_text()


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
