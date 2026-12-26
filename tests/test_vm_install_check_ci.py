"""scripts/dev/vm_install_check.py --ci and the local runner.

The guard itself is tested as a pure function in
test_vm_install_check_ci_guard.py. `main --ci` is never called here: on a
hosted runner it would run a real install. The CI jobs install-check-linux
and install-check-macos prove it end to end.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

import test_vm_install_check as base  # noqa: E402

vic = base.vic
_fixed_local_names = base._fixed_local_names    # an autouse fixture holds in its own module only


def test_the_local_runner_runs_plain_commands(tmp_path):
    r = vic.LocalRunner()
    # The commands go through sudo as the same user; a machine with no
    # passwordless sudo tests the command line only.
    assert r.argv("true")[:5] == ["sudo", "-n", "-u", vic.getpass.getuser(), "-H"]
    r.argv = lambda cmd: ["bash", "-c", cmd]
    out = r.run(f"cd {tmp_path} && echo hello && exit 3", 30)
    assert (out.rc, out.out.strip()) == (3, "hello")
    assert r.run("sleep 5", 1).timed_out
    put = r.put(b"data", f"{tmp_path}/sub/file.txt", mode="600")
    assert put.rc == 0 and (tmp_path / "sub" / "file.txt").read_bytes() == b"data"
    assert oct((tmp_path / "sub" / "file.txt").stat().st_mode & 0o777) == "0o600"


def test_the_workflow_runs_the_install_check_only_on_a_full_run():
    workflow = ROOT / ".github" / "workflows" / "ci.yml"
    if not workflow.exists():  # an installed tree and the container's copy carry no workflows
        pytest.skip("this copy of the repository has no CI workflow file")
    wf = workflow.read_text()
    summed = wf.split("needs: [changes, lint-and-validate", 1)[1].split("]", 1)[0]
    for leg, runner in (("linux", "${{ matrix.os }}"), ("macos", "macos-latest")):
        block = wf.split(f"  install-check-{leg}:\n", 1)[1].split("\n\n  ci:", 1)[0].split("\n\n  install-check-macos:", 1)[0]
        assert "vm_install_check.py --ci" in block and f"runs-on: {runner}" in block
        assert "'full-ci'" in block and "github.event_name == 'push'" in block, leg
        assert f"install-check-{leg}" in summed


def test_the_linux_install_check_runs_on_two_ubuntu_releases():
    workflow = ROOT / ".github" / "workflows" / "ci.yml"
    if not workflow.exists():  # an installed tree and the container's copy carry no workflows
        pytest.skip("this copy of the repository has no CI workflow file")
    block = workflow.read_text().split("\n  install-check-linux:\n", 1)[1].split("\n\n  install-check-macos:", 1)[0]
    assert "        os: [ubuntu-latest, ubuntu-24.04]\n" in block and "fail-fast: false" in block
    # Two uploads under one artifact name fail the second leg.
    assert "          name: install-check-${{ matrix.os }}\n" in block
    doc = (ROOT / "docs" / "dev" / "vm-install-check.md").read_text()
    for runner in ("ubuntu-latest", "ubuntu-24.04"):
        assert f"install-check-linux ({runner})" in doc
    assert "ubuntu-24.04" in vic.TARGETS


def test_the_workflow_runs_the_codex_case_on_linux_and_on_a_mac():
    workflow = ROOT / ".github" / "workflows" / "ci.yml"
    if not workflow.exists():  # an installed tree and the container's copy carry no workflows
        pytest.skip("this copy of the repository has no CI workflow file")
    wf = workflow.read_text()
    block = wf.split("\n  install-check-codex:\n", 1)[1].split("\n\n  install-check-linux:", 1)[0]
    assert "vm_install_check.py --ci --models codex" in block and "'full-ci'" in block
    assert "        os: [ubuntu-latest, macos-latest]\n" in block
    assert "          name: install-check-codex-${{ matrix.os }}\n" in block
    assert "install-check-codex" in wf.split("needs: [changes, lint-and-validate", 1)[1].split("]", 1)[0]


def test_a_machine_with_no_tailscale_stops_the_root_step_at_a_person(tmp_path):
    out = "    steps to run = bot-login, web-serve\nfailed: bot-login web-serve\n"
    _, rep, _ = base._run(tmp_path, overrides=[("root-step.exp", lambda: vic.Result(1, out))])
    results = {s["id"]: s["result"] for s in rep["steps"]}
    assert results["root"] == "person" and results["doctor"] == "pass"


def test_ubuntu_latest_is_a_target():
    assert "ubuntu-26.04" in vic.TARGETS
