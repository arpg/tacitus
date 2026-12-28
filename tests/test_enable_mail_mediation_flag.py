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


def _run(name: str, tmp_path, flag: str) -> tuple[int, list[str]]:
    """One step of the script with stand-ins for all it calls; what it did."""
    src = SCRIPT.read_text()
    start = src.index(f"\n{name}(){{") + 1
    body = src[start:src.index("\n}\n", start) + 3]
    log = tmp_path / "did"
    noop = " ".join(f"{n}(){{ :; }};" for n in (
        "need_root", "ylw", "grn", "echo", "install_unit", "systemctl", "sudo", "tc_enter", "install", "sleep",
        "status", "svc_logs", "audit_refresh", "rm", "send_refused"))
    script = f"""set -uo pipefail
        fail(){{ builtin echo "fail: $*" >> "$LOG"; exit 1; }}
        {noop}
        set_flag(){{ builtin echo "flag $1" >> "$LOG"; {flag}; }}
        lock_tokens(){{ builtin echo lock >> "$LOG"; }}
        svc_state(){{ builtin echo active; }}
        svc_stop(){{ builtin echo stop >> "$LOG"; }}
        have_tokens(){{ builtin echo verify >> "$LOG"; return 1; }}
        {body}
        {name}"""
    env = dict(os.environ, LOG=str(log), MEDIATOR_PY=str(SCRIPT), CONFIG="the config", REAL_USER="owner", DARWIN="0",
               REAL_GROUP="owner", AUTH="a", AUTH_PHYS="a", QUEUE="q", SRC="s", TOKEN_PROBE="t")
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env)
    return r.returncode, log.read_text().splitlines()


def test_the_enable_step_reads_the_config_before_its_first_change(tmp_path):
    code, did = _run("enable", tmp_path, "false")
    assert code == 1 and did[0] == "flag check" and did[1].startswith("fail: the config") and len(did) == 2


def test_a_flag_that_was_not_written_stops_the_enable_step(tmp_path):
    code, did = _run("enable", tmp_path, '[ "$1" = check ]')
    assert code == 1 and did[:3] == ["flag check", "lock", "flag true"]
    assert did[3].startswith("fail: could not turn") and len(did) == 4
    (tmp_path / "did").unlink()
    code, did = _run("enable", tmp_path, "true")
    assert code == 0 and did == ["flag check", "lock", "flag true", "verify"]


def test_the_rollback_goes_on_without_the_flag(tmp_path):
    """The owner's kill file turns mediation off, not the flag."""
    code, did = _run("rollback", tmp_path, "false")
    assert code == 0 and did == ["flag false", "lock", "stop"]
