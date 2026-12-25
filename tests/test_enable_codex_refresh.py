"""deploy/enable-codex.sh --refresh and --go-back: the updater's two forms,
which keep ea-bot's Codex as new as the owner's. On the fake hosts of
tests/test_enable_codex_macos.py, in both systems' forms. No real Codex,
account, login or model."""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preprocessor"))
import codex_cli  # noqa: E402
from test_enable_codex_linux import _linux  # noqa: E402
from test_enable_codex_macos import SIGNED_IN, _exe, _mac, _program, _run, _state  # noqa: E402

SYSTEMS = [pytest.param(_linux, id="linux", marks=pytest.mark.skipif(
    sys.platform == "darwin", reason="the step's Linux form")), pytest.param(_mac, id="mac")]


def _version(root: Path, log: Path, version: str, status: str = SIGNED_IN, ok=True) -> Path:
    p = _program(root, log, status, ok)
    p.write_text(p.read_text().replace("0.0.0-test", version))
    return p


def _set_up(host, tmp_path, now="0.50.0", new="0.51.0", **kw):
    """ea-bot has `now`, put in by the step; the owner has `new` since."""
    bot, src, log, env = host(tmp_path, signed_in=True)
    _version(src, log, now)
    assert _run(env).returncode == 0
    conf = bot / ".codex" / "config.toml"
    conf.write_text(conf.read_text().replace('"m-test"', '"m-mine"').replace('"medium"', '"high"'))
    _version(src, log, new, **kw)
    log.write_text("")
    return bot, src, log, env


def _says(r: subprocess.CompletedProcess) -> str:
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout.splitlines()[-1]


def _starts(bot: Path) -> str:
    """The version that `codex` on ea-bot's PATH starts."""
    launcher, program = bot / ".local" / "bin" / "codex", bot / ".local" / "codex-vendor" / "bin" / "codex"
    assert launcher.resolve() == program.resolve() if launcher.is_symlink() else str(program) in launcher.read_text()
    return re.search(r"codex-cli ([^\"]+)", program.read_text()).group(1)


@pytest.mark.parametrize("host", SYSTEMS)
def test_a_newer_codex_is_proved_and_put_in_and_the_old_one_is_kept(tmp_path, host):
    bot, _src, log, env = _set_up(host, tmp_path)
    settings = (bot / ".codex" / "config.toml").read_bytes()
    assert _says(_run(env, "--refresh")) == "refresh: updated 0.50.0 0.51.0"
    assert _starts(bot) == "0.51.0"
    assert "0.50.0" in (bot / ".local" / "codex-vendor.old" / "bin" / "codex").read_text()
    assert (bot / ".codex" / "config.toml").read_bytes() == settings, "the model and the effort stay"
    assert "device-auth" not in log.read_text() and "probe" not in log.read_text()
    assert _says(_run(env, "--refresh")) == "refresh: current 0.51.0"
    assert _says(_run(env, "--go-back")) == "refresh: back 0.50.0" and _starts(bot) == "0.50.0"
    before = _state(bot)
    assert _says(_run(env, "--go-back")) == "refresh: none", "there is one copy to go back to"
    assert _says(_run(env, "--refresh", "0.51.0")) == "refresh: held 0.51.0"
    assert _state(bot) == before


@pytest.mark.parametrize("host", SYSTEMS)
@pytest.mark.parametrize("now, new", [("0.50.0", "0.50.0"), ("0.50.0", "0.49.9"), ("0.50.10", "0.50.9"),
                                      ("0.50.0", "0.50.0-alpha.2")])
def test_a_codex_that_is_not_newer_changes_nothing(tmp_path, host, now, new):
    bot, _src, _log, env = _set_up(host, tmp_path, now, new)
    before = _state(bot)
    assert _says(_run(env, "--refresh")) == f"refresh: current {now}" and _state(bot) == before


@pytest.mark.parametrize("host", SYSTEMS)
@pytest.mark.parametrize("bad, why", [
    ({"status": "exit 1"}, "it does not read the sign-in"),
    ({"ok": "exit 3"}, "a command got out of its sandbox"),
])
def test_a_codex_that_fails_its_proof_is_not_put_in(tmp_path, host, bad, why):
    bot, _src, _log, env = _set_up(host, tmp_path, **bad)
    checks = bot / "ea-system" / "preprocessor" / "codex_confined.py"
    checks.write_text("import os, sys\nsys.exit(3 if 'exit 3' in open(os.environ['EA_CODEX_BIN']).read() else 0)\n")
    before = _state(bot)
    assert _says(_run(env, "--refresh")) == f"refresh: refused 0.51.0 {why}"
    assert _state(bot) == before and _starts(bot) == "0.50.0"


@pytest.mark.skipif(sys.platform == "darwin", reason="the step's Linux form")
def test_a_check_that_the_codex_in_use_fails_too_says_nothing_about_the_new_one(tmp_path):
    bot, _src, _log, env = _set_up(_linux, tmp_path)
    prep = bot / "ea-system" / "preprocessor"
    prep.joinpath("codex_cli.py").write_text(
        "import os, sys\nsys.exit('0.51' in open(os.environ['EA_CODEX_BIN']).read())\n")
    assert _says(_run(env, "--refresh")) == "refresh: refused 0.51.0 it does not know the options of a turn"
    prep.joinpath("codex_cli.py").write_text("raise SystemExit(1)\n")
    prep.joinpath("codex_confined.py").write_text("raise SystemExit(1)\n")
    assert _says(_run(env, "--refresh")) == "refresh: updated 0.50.0 0.51.0"


def test_a_mac_takes_no_codex_whose_sandbox_gives_no_clear_answer(tmp_path):
    bot, _src, _log, env = _set_up(_mac, tmp_path, ok="exit 1")
    assert _says(_run(env, "--refresh")) == "refresh: refused 0.51.0 it is not shown that its sandbox holds a command"
    assert _starts(bot) == "0.50.0"


@pytest.mark.parametrize("host", SYSTEMS)
def test_a_copy_that_stopped_starting_goes_back_and_a_cut_swap_is_put_right(tmp_path, host):
    bot, _src, _log, env = _set_up(host, tmp_path)
    assert _says(_run(env, "--refresh")) == "refresh: updated 0.50.0 0.51.0"
    vendor = bot / ".local" / "codex-vendor"
    _exe(vendor / "bin" / "codex", "#!/bin/sh\nexit 1\n")
    assert _says(_run(env, "--refresh")) == "refresh: back 0.50.0" and _starts(bot) == "0.50.0"
    vendor.rename(vendor.with_name("codex-vendor.old"))
    assert _says(_run(env, "--refresh", "0.51.0")) == "refresh: held 0.51.0" and _starts(bot) == "0.50.0"


@pytest.mark.parametrize("host", SYSTEMS)
def test_without_a_codex_or_a_right_to_act_as_ea_bot_nothing_is_done(tmp_path, host):
    bot, _src, _log, env = host(tmp_path)
    assert _says(_run(env, "--refresh")) == "refresh: none" and "codex-vendor" not in str(sorted(_state(bot)))
    _exe(tmp_path / "fake" / "sudo", '#!/bin/sh\ncase " $* " in *" -n "*) exit 1 ;; esac\nsleep 60\n')
    r = _run(env, "--refresh")
    assert r.returncode == 1 and "without a password" in r.stderr


@pytest.mark.parametrize("rc, ok", [(0, True), (2, False)])
def test_a_codex_is_asked_whether_it_knows_a_turns_options_and_no_model_runs(tmp_path, rc, ok):
    log = tmp_path / "log"
    codex = _exe(tmp_path / "codex", f'#!/bin/sh\necho "$*" >> "{log}"\nexit {rc}\n')
    assert codex_cli.accepts(str(codex))[0] is ok
    lines = log.read_text().splitlines()
    assert len(lines) == (2 if ok else 1) and all(ln.startswith("exec ") and ln.endswith(" --help") for ln in lines)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
