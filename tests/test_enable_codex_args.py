"""deploy/enable-codex.sh changes the resident's install as soon as it
starts, so an argument must stop it before any step."""
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("script", ["enable-codex.sh", "enable-codex-ghost.sh"])
def test_help_prints_and_changes_nothing(script):
    p = subprocess.run(["bash", str(REPO / "deploy" / script), "--help"],
                       capture_output=True, text=True, timeout=20)
    assert p.returncode == 0
    assert "Run as the owner" in p.stdout
    assert "[codex]" not in p.stdout + p.stderr


@pytest.mark.parametrize("arg", ["--plan", "-n", "now"])
def test_any_other_argument_is_refused(arg):
    p = subprocess.run(["bash", str(REPO / "deploy" / "enable-codex.sh"), arg],
                       capture_output=True, text=True, timeout=20)
    assert p.returncode == 2
    assert "usage" in p.stderr
    assert "[codex]" not in p.stdout + p.stderr
