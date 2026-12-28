"""An owner whose record of the hosted models the real
preprocessor/model_routing.py keeps, in a home that a test made: for
test_codex_only_work.py and test_codex_only_token.py."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_enable_codex_macos import _exe  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
ON_LINUX = pytest.mark.skipif(sys.platform == "darwin", reason="the step's Linux form")
ROUTING = REPO / "preprocessor/model_routing.py"
# The real programs, for an owner whose passwd home is the test's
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
    """The text of a python3 that runs model_routing.py and claude_login.py
    as that owner."""
    (tmp_path / "as-owner.py").write_text(AS_OWNER.format(pre=str(REPO / "preprocessor")))
    return (f'#!/bin/sh\ncase "$1" in *model_routing.py|*claude_login.py)\n'
            f'    exec "{sys.executable}" "{tmp_path}/as-owner.py" "$@" ;;\nesac\n')


def _owner(tmp_path: Path, env: dict, *args: str) -> subprocess.CompletedProcess:
    r = subprocess.run([sys.executable, str(tmp_path / "as-owner.py"), str(ROUTING), *args],
                       capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    return r


def _claude(bot: Path, *, signed_in: bool) -> None:
    _exe(bot / ".local" / "bin" / "claude", "#!/bin/sh\n")
    if signed_in:
        (bot / ".claude").mkdir(exist_ok=True)
        (bot / ".claude" / ".credentials.json").write_text('{"made": "up"}\n')


def _now(tmp_path: Path, env: dict) -> tuple[list[str], str]:
    """(the models set up, the one the person's switch names or '')."""
    show = json.loads(_owner(tmp_path, env, "show", "--json").stdout)
    return show["set_up"], show["hosted_default"] if show["hosted_default_set"] else ""
