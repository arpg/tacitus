"""deploy/enable-mail-mediation.sh writes the mail_mediation flag as ea-bot.

On the first full run of the Mac root step the flag step printed a Python
PermissionError and the run still said "MAIL MEDIATION ENABLED": the flag
was never written. The step ran `sudo -u ea-bot python3 -` from the owner's
checkout, a directory ea-bot cannot read, and on macOS python3 then stops at
its first import. The flag is now written from `/`, and a failed write
stops the script.
"""
import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "deploy" / "enable-mail-mediation.sh"


def _set_flag_source() -> str:
    src = SCRIPT.read_text()
    start = src.index("set_flag(){")
    end = src.index("\n}\n", start) + 3
    return src[start:end]


def test_the_flag_is_written_from_the_root_directory(tmp_path):
    fake = tmp_path / "bin"
    fake.mkdir()
    log = tmp_path / "cwd.log"
    # sudo -u ea-bot CMD...: record where it was started, then run CMD.
    (fake / "sudo").write_text('#!/bin/sh\npwd > "$CWD_LOG"\nshift 2\nexec "$@"\n')
    (fake / "sudo").chmod(0o755)
    config = tmp_path / "ea-config.json"
    config.write_text(json.dumps({"profile": "assistant"}))
    config.chmod(0o640)
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    script = f'{_set_flag_source()}\ncd "{checkout}" && CONFIG="{config}" && set_flag true\n'
    env = dict(os.environ, PATH=f"{fake}:{os.environ['PATH']}", CWD_LOG=str(log))
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert log.read_text().strip() == "/"
    assert json.loads(config.read_text())["mail_mediation"] == {"enabled": True}
    assert json.loads(config.read_text())["profile"] == "assistant"
    assert config.stat().st_mode & 0o777 == 0o640, "the rewrite keeps the file's mode"


def test_a_flag_that_was_not_written_stops_the_enable_step():
    src = SCRIPT.read_text()
    body = src[src.index('ylw "[2/3] enable the flag"'):]
    first = body.splitlines()[1].strip()
    assert first.startswith("set_flag true || fail "), first
