"""The scripts a Mac runs copy the committed tree with `git archive | tar`.
A Mac's tar can stop at the end mark, before git has written its last bytes;
git then ends with an error although every file arrived."""
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import update  # noqa: E402

SCRIPTS = ("deploy/enable-graph-gate.sh", "deploy/macos/install-services.sh", "deploy/macos/deploy.sh")
STUBS = """set -o pipefail
sudo() { shift 2; "$@"; }
git() { dd if=/dev/zero bs=1000 count=400 2>/dev/null; }
tar() { head -c 512 >/dev/null; return %d; }
new=/x; EXPORT=/x; REPO_ROOT=/x; REPO_DIR=/x; REPO_HEAD=x; GATE_REPO=/x; GATE_REF=x; GATE_PATHS=x; REAL_USER=x; OWNER=x
"""


def _copy_step(script: str) -> str:
    """The pipe itself, from `git` (or its sudo) to the end of the tar group."""
    text = (ROOT / script).read_text().replace("\\\n", " ")
    lines = [line for line in text.splitlines() if re.search(r"\barchive\b.*\|.*\btar -x", line)]
    assert len(lines) == 1, (script, lines)
    return re.search(r"((?:sudo -u \S+ )?git -C .*?\|.*?)\s*(?:\)|; then|\); then)*$", lines[0]).group(1)


@pytest.mark.parametrize("script", SCRIPTS)
@pytest.mark.parametrize("tar_exit", [0, 1])
def test_a_tar_that_stops_early_is_no_failure_and_a_tar_that_fails_is(script, tar_exit):
    r = subprocess.run(["bash", "-c", STUBS % tar_exit + _copy_step(script), "bash", "/x"],
                       capture_output=True, text=True, timeout=30)
    assert (r.returncode == 0) == (tar_exit == 0), (r.returncode, r.stderr)
    assert not r.stderr


@pytest.mark.parametrize("tar_exit", [0, 1])
def test_the_update_copies_the_tree_with_a_tar_that_stops_early(tmp_path, monkeypatch, tar_exit):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "big").write_bytes(os.urandom(400_000))
    for args in (["init", "-q"], ["add", "."],
                 ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "x"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True)
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "tar").write_text(f"#!/bin/sh\nhead -c 512 >/dev/null\nexit {tar_exit}\n")
    (tools / "tar").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}:{os.environ['PATH']}")
    dest = tmp_path / "out"
    if tar_exit:
        with pytest.raises(update.UpdateError):
            update.export_tree(repo, "HEAD", dest)
    else:
        assert update.export_tree(repo, "HEAD", dest) == dest
