"""The services with a Linux form only stop on a Mac with one plain line,
before they change anything. The tool gateway has a Mac form of its own
(tests/test_tool_gateway_macos.py); its Linux opening is held here.

Each script's opening, up to its first function that does work, runs in a
made-up host: a PATH of stubs with no systemctl and no getent, a uname that
says Darwin and an empty home. The rest of the script is never in the file
that runs, so no option can reach it here. The opening is before the script
reads its options, so what it refuses holds for each of them."""

import shutil
import subprocess
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parent.parent / "deploy"

# script -> the first line after its opening
OPENING = {
    "enable-tool-gateway.sh": "\nstatus(){\n",
    "enable-dashboard.sh": "\npick_python(){\n",
    "enable-deck-builder.sh": "\nlib_src(){\n",
}


def _files(folder):
    return {p: p.is_file() and p.read_bytes() for p in folder.rglob("*")}


def _open(tmp_path, script, option, *, system):
    text = (DEPLOY / script).read_text()
    head, found, rest = text.partition(OPENING[script])
    assert found and "${1:-}" in rest, script
    run = tmp_path / "deploy" / script
    run.parent.mkdir()
    run.write_text(head + "\necho went on\n")
    home, stubs = tmp_path / "home", tmp_path / "bin"
    home.mkdir()
    stubs.mkdir()
    for tool in ("dirname", "cut"):
        (stubs / tool).symlink_to(shutil.which(tool))
    fakes = {"uname": f"echo {system}", "id": '[ "$1" = -u ] && echo 501 || echo owner'}
    if system == "Linux":
        fakes.update(systemctl="exit 0", getent="exit 0")
    for name, body in fakes.items():
        (stubs / name).write_text(f"#!/bin/sh\n{body}\n")
        (stubs / name).chmod(0o755)
    before = _files(tmp_path)
    r = subprocess.run([shutil.which("bash"), str(run), *option], capture_output=True, text=True,
                       env={"HOME": str(home), "PATH": str(stubs), "USER": "owner"}, timeout=30)
    return r, _files(tmp_path) == before


@pytest.mark.parametrize("option", [[], ["--status"], ["--rollback"]], ids=["enable", "status", "rollback"])
@pytest.mark.parametrize("script", ["enable-dashboard.sh", "enable-deck-builder.sh"])
def test_a_mac_gets_one_line_and_no_change(tmp_path, script, option):
    r, unchanged = _open(tmp_path, script, option, system="Darwin")
    lines = (r.stdout + r.stderr).splitlines()
    assert r.returncode == 1 and len(lines) == 1, lines
    assert "FAIL: " in lines[0] and ("macOS" in lines[0] or "Linux only" in lines[0])
    assert unchanged


@pytest.mark.parametrize("script", OPENING)
def test_linux_goes_on(tmp_path, script):
    r, _ = _open(tmp_path, script, [], system="Linux")
    assert (r.returncode, r.stdout, r.stderr) == (0, "went on\n", "")
