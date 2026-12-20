"""Every hop to the assistant's account starts in /, not in the person's
checkout: on a Mac that account cannot read the checkout, and the shell
prints getcwd errors."""
import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _fake_sudo(tmp_path):
    fake = tmp_path / "bin"
    fake.mkdir()
    log = tmp_path / "cwd.log"
    (fake / "sudo").write_text('#!/bin/sh\npwd >> "$CWD_LOG"\nwhile [ "$1" = -n ] || [ "$1" = -u ]; do '
                               '[ "$1" = -u ] && shift; shift; done\nexec "$@"\n')
    (fake / "sudo").chmod(0o755)
    return fake, log


def _run(script, tmp_path, cwd):
    fake, log = _fake_sudo(tmp_path)
    env = dict(os.environ, PATH=f"{fake}:{os.environ['PATH']}", CWD_LOG=str(log))
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, cwd=cwd)
    assert r.returncode == 0, r.stdout + r.stderr
    return log.read_text().split()


def test_owner_io_as_bot_runs_from_root(tmp_path):
    src = (ROOT / "scripts" / "owner-io.sh").read_text()
    line = re.search(r"^as_bot\(\) .*$", src, re.M).group(0)
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    got = _run(f'EA_BOT_USER=ea-bot\n{line}\nas_bot true\nas_bot sh -c "exit 0" sh x\n', tmp_path, checkout)
    assert got == ["/", "/"]


def test_run_agent_sudo_hops_run_from_root(tmp_path):
    src = (ROOT / "run-agent.sh").read_text()
    fn = re.search(r"^sudo\(\) .*$", src, re.M).group(0)
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    got = _run(f"{fn}\nprintf x | sudo -u ea-bot env A=1 cat >/dev/null\n", tmp_path, checkout)
    assert got == ["/"]
    # the three hops are plain `sudo -u ea-bot`, so the function covers them
    assert len(re.findall(r"\| sudo -u ea-bot env", src)) == 3
    assert fn.index("sudo()") < src.index("sudo -u ea-bot env")
