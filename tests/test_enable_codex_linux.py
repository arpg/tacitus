"""deploy/enable-codex.sh on Linux, on the fake host of
tests/test_enable_codex_macos.py with `uname` and `getent` in Linux's form.
`sudo` only runs the rest of its line as the test's own user. No real
Codex, account, login or model."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_enable_codex_macos import SIGNED_IN, _exe, _mac, _program, _run, _state  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform == "darwin", reason="the step's Linux form")
PACKAGE = ("bin/codex", "bin/codex-code-mode-host", "codex-package.json", "codex-path/rg",
           "codex-resources/notes")


def _linux(tmp_path, **kw):
    bot, src, log, env = _mac(tmp_path, **kw)
    _exe(tmp_path / "fake" / "uname", "#!/bin/sh\necho Linux\n")
    _exe(tmp_path / "fake" / "getent", f'#!/bin/sh\necho "ea-bot:x:1:1::{bot}:/bin/bash"\n')
    return bot, src, log, env


def _whole(bot: Path, src: Path) -> None:
    """The package as it was, `codex` on the PATH started from its bin/, and
    nothing else beside it."""
    vendor = bot / ".local" / "codex-vendor"
    for f in PACKAGE:
        assert (vendor / f).read_bytes() == (src / f).read_bytes(), f
    assert os.access(vendor / "codex-path" / "rg", os.X_OK)
    assert sorted(p.name for p in vendor.iterdir()) == ["bin", "codex-package.json", "codex-path", "codex-resources"]
    assert (bot / ".local" / "bin" / "codex").resolve() == (vendor / "bin" / "codex").resolve()
    assert [p.name for p in (bot / ".local").glob("codex*")] == ["codex-vendor"]


def test_the_step_copies_the_package_signs_in_and_probes(tmp_path):
    bot, src, log, env = _linux(tmp_path)
    r = _run(env)
    assert r.returncode == 0, r.stdout + r.stderr
    _whole(bot, src)
    assert [ln.split(" from=")[0] for ln in log.read_text().splitlines()] == [
        "codex --version", "codex login status", "codex login --device-auth"]
    assert "4/4 probe" in r.stdout
    assert 'model = "m-test"' in (bot / ".codex" / "config.toml").read_text()


def test_an_owner_with_no_codex_settings_of_their_own_gets_through(tmp_path):
    """A first `codex login` writes the sign-in and no config.toml."""
    bot, _src, _log, env = _linux(tmp_path)
    (tmp_path / "home" / ".codex" / "config.toml").unlink()
    r = _run(env)
    assert r.returncode == 0 and "4/4 probe" in r.stdout, r.stdout + r.stderr
    assert 'model = "gpt-5.6-sol"' in (bot / ".codex" / "config.toml").read_text()


def test_the_step_lets_the_computer_answer_for_codex_and_no_trouble_with_that_fails_it(tmp_path):
    """At the end: an old record that says no Codex is here is dropped
    (preprocessor/model_routing.py set-up --look)."""
    _bot, _src, log, env = _linux(tmp_path, signed_in=True)
    r = _run(env)   # no such program in this tree: the step is done all the same
    assert r.returncode == 0 and "The list of models was not updated" in r.stderr
    said = tmp_path / "preprocessor" / "model_routing.py"
    said.parent.mkdir()
    said.write_text(f"import sys\nopen({str(log)!r}, 'a').write('routing ' + ' '.join(sys.argv[1:]) + '\\n')\n")
    r = _run(env)
    assert r.returncode == 0 and "The list of models" not in r.stderr
    assert [ln for ln in log.read_text().splitlines() if ln.startswith("routing")] == [
        "routing set-up --look codex", "routing needs claude", "routing show --json"]


def test_the_folder_of_a_turns_last_message_is_there_and_a_second_run_changes_nothing(tmp_path):
    """`codex exec -o` starts no turn when the folder of its file is missing."""
    bot, _src, _log, env = _linux(tmp_path, signed_in=True)
    assert _run(env).returncode == 0
    lanes = bot / ".local" / "state" / "ea-lanes"
    assert lanes.is_dir()
    (lanes / "reply").mkdir()
    before = _state(bot)
    r = _run(env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert _state(bot) == before and (lanes / "reply").is_dir()


def test_a_flat_copy_moves_over_to_the_package(tmp_path):
    bot, src, _log, env = _linux(tmp_path, signed_in=True)
    vendor = bot / ".local" / "codex-vendor"
    _exe(vendor / "codex", "#!/bin/sh\nexit 1\n")
    _exe(vendor / "codex-code-mode-host", "#!/bin/sh\n")
    _exe(vendor / "codex-path" / "rg", "#!/bin/sh\n# an older one\n")
    (bot / ".local" / "bin").mkdir()
    (bot / ".local" / "bin" / "codex").symlink_to(vendor / "codex")
    r = _run(env)
    assert r.returncode == 0, r.stdout + r.stderr
    _whole(bot, src)


def test_a_new_codex_that_does_not_start_leaves_the_old_one(tmp_path):
    bot, src, log, env = _linux(tmp_path, signed_in=True)
    assert _run(env).returncode == 0
    before = _state(bot)
    _exe(src / "bin" / "codex", "#!/bin/sh\nexit 7\n")
    r = _run(env)
    assert r.returncode == 7 and "The new Codex is not installed" in r.stderr
    assert _state(bot) == before
    _program(src, log, SIGNED_IN)
    assert _run(env).returncode == 0
    _whole(bot, src)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
