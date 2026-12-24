"""deploy/ssh-deny-resident.sh refuses SSH logins for the resident.

The resident controls its own authorized_keys, so sshd must deny it. The
script writes one DenyUsers drop-in, validates with sshd -t before any
reload, removes the drop-in when validation fails, and reloads (never
restarts) so open sessions stay.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "deploy" / "ssh-deny-resident.sh"
SRC = SCRIPT.read_text()


def test_the_script_parses():
    assert subprocess.run(["bash", "-n", str(SCRIPT)]).returncode == 0


def test_the_dropin_denies_the_resident_and_loads_first():
    assert 'DROPIN="$DROPIN_DIR/01-ea-deny-resident.conf"' in SRC
    assert "DenyUsers $RESIDENT" in SRC
    assert 'RESIDENT="${EA_RESIDENT_USER:-ea-bot}"' in SRC


def test_sshd_validates_before_any_reload():
    stage = SRC[SRC.index("stage(){"):SRC.index("status(){")]
    assert stage.index("sshd -t") < stage.index("reload_sshd")
    assert 'rm -f "$DROPIN"' in stage[stage.index("sshd -t"):stage.index("reload_sshd")]


def test_reload_never_restart():
    assert "systemctl restart" not in SRC
    assert 'systemctl reload "$u"' in SRC


def test_it_refuses_a_config_that_ignores_the_dropins():
    assert "includes_dropins || fail" in SRC


def _privsep_dir(tmp_path, sshd: str) -> subprocess.CompletedProcess:
    """The script's privsep_dir alone, with a fake sshd: the script itself never runs."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "sshd").write_text("#!/bin/sh\n" + sshd)
    (bin_dir / "sshd").chmod(0o755)
    func = SRC[SRC.index("privsep_dir(){"):SRC.index("effective(){")]
    return subprocess.run(["bash", "-uc", 'fail(){ echo "FAIL: $*"; exit 1; }\n' + func + "privsep_dir"],
                          env={"PATH": f"{bin_dir}:{os.environ['PATH']}"}, capture_output=True, text=True)


def test_the_runtime_directory_sshd_names_is_made_before_the_check(tmp_path):
    # Ubuntu 24.04: a socket starts sshd, so the directory is missing until the first login.
    run_dir = tmp_path / "run" / "sshd"
    r = _privsep_dir(tmp_path, f'[ -d "{run_dir}" ] || {{ printf "Missing privilege separation directory: {run_dir}\\r\\n" >&2; exit 255; }}\n')
    assert r.returncode == 0 and [p.name for p in run_dir.parent.iterdir()] == ["sshd"], r.stdout + r.stderr
    assert run_dir.stat().st_mode & 0o777 == 0o755


def test_a_configuration_sshd_rejects_for_another_reason_makes_nothing(tmp_path):
    r = _privsep_dir(tmp_path, 'echo "sshd_config: line 3: Bad configuration option: x" >&2; exit 255\n')
    assert (r.returncode, r.stdout) == (0, "")
    assert [p.name for p in tmp_path.iterdir()] == ["bin"]


def test_every_verb_makes_the_directory_before_it_asks_sshd():
    for verb, asks in (("stage", "sshd -t"), ("status", "effective ||"), ("rollback", "sshd -t")):
        body = SRC.split(f"\n{verb}(){{\n", 1)[1].split("\n}\n", 1)[0]
        assert body.index("  privsep_dir\n") < body.index(asks), verb
