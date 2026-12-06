"""deploy/enable-codex.sh changes the resident's install as soon as it
starts, so an argument must stop it before any step."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import host_tools  # noqa: E402

REPO = Path(__file__).resolve().parents[1]


def _run(tmp_path, script, arg):
    (tmp_path / "empty").mkdir(exist_ok=True)
    env = dict(os.environ, PATH=host_tools.no_resident_path(tmp_path, tmp_path / "empty",
                                                            base_path="/usr/bin:/bin"))
    return subprocess.run(["/bin/bash", str(REPO / "deploy" / script), arg],
                          capture_output=True, text=True, env=env, timeout=20)


@pytest.mark.parametrize("script", ["enable-codex.sh", "enable-codex-ghost.sh"])
def test_help_prints_and_changes_nothing(tmp_path, script):
    p = _run(tmp_path, script, "--help")
    assert p.returncode == 0
    assert "Run as the owner" in p.stdout
    assert "[codex]" not in p.stdout + p.stderr


@pytest.mark.parametrize("arg", ["--plan", "-n", "now"])
def test_any_other_argument_is_refused(tmp_path, arg):
    p = _run(tmp_path, "enable-codex.sh", arg)
    assert p.returncode == 2
    assert "usage" in p.stderr
    assert "[codex]" not in p.stdout + p.stderr
