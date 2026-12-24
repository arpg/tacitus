"""deploy/enable-codex.sh on a Mac: the same step in a Mac's form.

A fake Mac: `uname` says Darwin, `dscl` names a home under tmp_path, `sudo`
only runs the rest of its line as the test's own user, and Homebrew, the
owner's Codex and the assistant's copy of the code are folders of the
test's. The step's own copy, settings and order run for real, on Linux and
on the macOS wall alike. No real Codex, account, login or model."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import host_tools  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "deploy" / "enable-codex.sh"
CODEX = """#!/bin/sh
echo "codex $* from=$0" >> "{log}"
case "$1 $2" in
    "--version ") echo "codex-cli 0.0.0-test" ;;
    "login status") {status} ;;
esac
"""
# The assistant's python3: it logs the script it was handed; the check's
# answer is the test's.
PYTHON = """#!/bin/sh
echo "python3 $(basename "$1") $2" >> "{log}"
case "$1" in
    *codex_confined.py) echo '{{"ok": {ok}, "detail": "made up"}}'; exit {rc} ;;
esac
"""


def _exe(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(0o755)
    return path


def _package(root: Path, log: Path, status: str) -> Path:
    """Codex's package as each installer lays it down."""
    _exe(root / "bin" / "codex", CODEX.format(log=log, status=status))
    _exe(root / "bin" / "codex-code-mode-host", "#!/bin/sh\n")
    (root / "codex-package.json").write_text("{}\n")
    _exe(root / "codex-path" / "rg", "#!/bin/sh\n")
    (root / "codex-resources").mkdir()
    (root / "codex-resources" / "notes").write_text("x\n")
    return root


def _install(kind: str, tmp_path: Path, log: Path, status: str) -> tuple[Path, Path]:
    """(the folder on the owner's PATH, the package behind it)."""
    if kind == "npm":
        pkg = tmp_path / "npm" / "lib" / "node_modules" / "@openai" / "codex"
        src = _package(pkg / "node_modules" / "@openai" / "codex-darwin-arm64" / "vendor"
                       / "aarch64-apple-darwin", log, status)
        first = _exe(pkg / "bin" / "codex.js", "// launcher\n")
        on_path = tmp_path / "npm" / "bin"
        to = "../lib/node_modules/@openai/codex/bin/codex.js"
    elif kind == "homebrew":
        src = _package(tmp_path / "brew" / "Caskroom" / "codex" / "0.0.0", log, status)
        first, on_path = src / "bin" / "codex", tmp_path / "brew" / "bin"
        to = "../Caskroom/codex/0.0.0/bin/codex"
    else:
        src = _package(tmp_path / "home" / ".codex" / "packages" / "standalone" / "releases"
                       / "0.0.0-aarch64-apple-darwin", log, status)
        first, on_path = src / "bin" / "codex", tmp_path / "home" / ".local" / "bin"
        to = str(first)
    on_path.mkdir(parents=True, exist_ok=True)
    (on_path / "codex").symlink_to(to)
    assert (on_path / "codex").resolve() == first.resolve()
    return on_path, src


def _mac(tmp_path, kind="npm", ok=True, python="3.12", signed_in=False, model='model = "m-test"\n'):
    log = tmp_path / "log"
    log.touch()
    bot, brew, fake = tmp_path / "ea-bot", tmp_path / "homebrew", tmp_path / "fake"
    bot.mkdir()
    for name in ("codex_cli.py", "codex_confined.py"):
        p = bot / "ea-system" / "preprocessor" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("")
    on_path, src = _install(kind, tmp_path, log, 'echo "Logged in"' if signed_in else "exit 1")
    _exe(fake / "uname", "#!/bin/sh\necho Darwin\n")
    _exe(fake / "dscl", f'#!/bin/sh\necho "NFSHomeDirectory: {bot}"\n')
    _exe(fake / "sudo", '#!/bin/sh\n[ "$1 $2" = "-u ea-bot" ] || { echo "sudo $*" >&2; exit 9; }\n'
                        'shift 2\nexec "$@"\n')
    if python:
        _exe(brew / "opt" / f"python@{python}" / "libexec" / "bin" / "python3",
             PYTHON.format(log=log, ok="true" if ok else "false", rc=0 if ok else 1))
    (tmp_path / "home" / ".codex").mkdir(parents=True, exist_ok=True)
    (tmp_path / "home" / ".codex" / "config.toml").write_text(model)
    # Made up, and never to be read: the owner's own login.
    (tmp_path / "home" / ".codex" / "auth.json").write_text("MADE-UP-LOGIN\n")
    env = {"HOME": str(tmp_path / "home"), "EA_BREW_PREFIXES": str(brew),
           "PATH": host_tools.stub_path(fake, on_path, base="/usr/bin:/bin")}
    return bot, src, log, env


def _run(env, *args):
    return subprocess.run(["/bin/bash", str(SCRIPT), *args], capture_output=True, text=True,
                          env=env, timeout=60)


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
        "codex login --device-auth", "python3 codex_cli.py probe"]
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
    assert f"codex --version from={bot}/.local/codex-vendor/bin/codex" in log.read_text()


def test_a_second_run_replaces_the_programs_and_keeps_the_sign_in(tmp_path):
    """A signed program written over in place is killed by macOS, so each
    file is a new one with the old one's name."""
    bot, _src, log, env = _mac(tmp_path, signed_in=True)
    assert _run(env).returncode == 0
    vendor = bot / ".local" / "codex-vendor"
    prog = vendor / "bin" / "codex"
    (vendor / "codex-resources" / "of-an-older-codex").write_text("x")
    with prog.open() as held:   # the old file stays, so its number is not given out again
        old = os.fstat(held.fileno()).st_ino
        r = _run(env)
        assert r.returncode == 0, r.stdout + r.stderr
        assert prog.stat().st_ino != old
    assert not list(bot.rglob("*.new"))
    assert sorted(p.name for p in vendor.iterdir()) == ["bin", "codex-package.json", "codex-path", "codex-resources"]
    assert [p.name for p in (vendor / "codex-resources").iterdir()] == ["notes"]
    assert "already logged in" in r.stdout and "device-auth" not in log.read_text()


def test_a_mac_where_the_sandbox_is_not_shown_to_hold_gets_no_sign_in(tmp_path):
    _bot, _src, log, env = _mac(tmp_path, ok=False)
    r = _run(env)
    assert r.returncode == 1
    assert '"detail": "made up"' in r.stdout
    assert "stopped before the sign-in" in r.stderr and "Claude can" in r.stderr
    assert "login" not in log.read_text() and "probe" not in log.read_text()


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
