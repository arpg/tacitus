"""scripts/dev/vm_install_check.py --ci and the local runner.

The guard is tested only where it refuses, from this machine's real
environment. Its accept path is proven by the CI jobs install-check-linux
and install-check-macos, which run the lane for real.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

import test_vm_install_check as base  # noqa: E402

vic = base.vic


def test_ci_is_refused_on_this_machine(tmp_path, capsys):
    made = []
    rc = vic.main(["--ci", "--out", str(tmp_path)], runner_factory=lambda h: made.append(h))
    err = capsys.readouterr().err
    if rc == 0 or not made:
        assert rc == 2 and not made
        assert "--ci runs only on a GitHub-hosted runner" in err
        assert not list(tmp_path.glob("*.json"))
    else:  # pragma: no cover  (only a real hosted runner gets here)
        pytest.skip("this is a GitHub-hosted runner")


def test_the_local_runner_runs_plain_commands(tmp_path):
    r = vic.LocalRunner()
    out = r.run(f"cd {tmp_path} && echo hello && exit 3", 30)
    assert (out.rc, out.out.strip()) == (3, "hello")
    assert r.run("sleep 5", 1).timed_out
    put = r.put(b"data", f"{tmp_path}/sub/file.txt", mode="600")
    assert put.rc == 0 and (tmp_path / "sub" / "file.txt").read_bytes() == b"data"
    assert oct((tmp_path / "sub" / "file.txt").stat().st_mode & 0o777) == "0o600"


def test_the_workflow_runs_the_install_check_only_on_a_full_run():
    wf = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    summed = wf.split("needs: [lint-and-validate", 1)[1].split("]", 1)[0]
    for leg, runner in (("linux", "ubuntu-latest"), ("macos", "macos-latest")):
        block = wf.split(f"  install-check-{leg}:\n", 1)[1].split("\n\n  ci:", 1)[0].split("\n\n  install-check-macos:", 1)[0]
        assert "vm_install_check.py --ci" in block and f"runs-on: {runner}" in block
        assert "'full-ci'" in block and "github.event_name == 'push'" in block, leg
        assert f"install-check-{leg}" in summed
