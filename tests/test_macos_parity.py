"""The protections that hold on Linux hold on a Mac too, or say plainly
that they do not (docs/dev/macos-parity.md).

Each case was first seen on the test Mac (macOS 26, ea-bot made by the one
root step): ssh's drop-in is read there (Include sshd_config.d/*, no .conf),
so the Linux script runs; the auth pin has no Mac form, and the audit said
PASS; the ledger's check that the database it opened is the one it checked
read /proc and was skipped; the Graph client secret went on a sudo command
line, which every local account sees there. Every case runs on Linux and on
the macOS wall: the system is an argument, or the code under test is the
host's own. Made-up values only.
"""
from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))

_spec = importlib.util.spec_from_file_location("boundary_audit_parity", ROOT / "scripts" / "boundary-audit.py")
audit = importlib.util.module_from_spec(_spec)
sys.modules["boundary_audit_parity"] = audit
_spec.loader.exec_module(audit)

WHO = audit.Who(2 ** 31 - 7, frozenset({2 ** 31 - 7}))


def _ctx(tmp: Path, ea: Path) -> "audit.Ctx":
    return audit.Ctx(ea_dir=ea, private=tmp / "priv", owner_home=tmp / "owner", owner_logs=tmp / "logs",
                     live_tree=tmp / "live", lanes_tree=None, eabot_home=str(tmp / "ea-bot"), resident=WHO,
                     repo=ROOT, fstab=tmp / "fstab", mountinfo=tmp / "mountinfo")


# ── the auth pin ─────────────────────────────────────────────────────

def test_on_macos_the_pin_line_says_it_is_not_available(tmp_path):
    """On the test Mac ea-bot renamed auth/ and put it back: no bind mount
    stops it there. The line was a PASS ("not Linux"), which hid that. It is
    a WARN that says what the rename costs (mail, never a planted token),
    and its fix names the Linux step, so apply-host.sh lists it as not
    available on a Mac."""
    ea = tmp_path / "ea"
    ea.mkdir()
    ctx = _ctx(tmp_path, ea)
    assert audit.check_auth_pinned(ctx, system="Darwin")[0]["status"] == "PASS"   # no auth yet
    (ea / "auth").mkdir()
    (r,) = audit.check_auth_pinned(ctx, ismount=lambda p: True, system="Darwin")
    assert r["status"] == "WARN" and r["detail"].startswith("macOS has no bind mount")
    assert "no token is planted" in r["detail"]
    assert r["fix"].startswith("none on macOS yet (deploy/pin-auth-dir.sh is the Linux step")
    (r,) = audit.check_auth_pinned(ctx, ismount=lambda p: True, system="Linux")
    assert r["status"] == "PASS"


# ── ssh ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("include", ["Include /etc/ssh/sshd_config.d/*.conf",   # Linux
                                     "Include /etc/ssh/sshd_config.d/*"])       # macOS
def test_the_audit_reads_either_include_line(monkeypatch, tmp_path, include):
    dropin = tmp_path / "01-ea-deny-resident.conf"
    dropin.write_text("DenyUsers ea-bot\n")
    main = tmp_path / "sshd_config"
    main.write_text(f"{include}\nPort 22\n")
    monkeypatch.setattr(audit, "SSH_DROPIN", dropin)
    monkeypatch.setattr(audit, "SSHD_CONFIG", main)
    assert audit.check_ssh(None)[0]["status"] == "PASS"
    main.write_text("Include /etc/ssh/sshd_config.d/*.cfg\nPort 22\n")
    assert audit.check_ssh(None)[0]["status"] == "FAIL"


SSH_SCRIPT = ROOT / "deploy" / "ssh-deny-resident.sh"


def _ssh_mac(tmp_path, *args):
    """deploy/ssh-deny-resident.sh as root on a fake Mac: uname says Darwin,
    id says 0 (and that ea-bot exists), sshd -t passes and sshd -T reports
    what the drop-in says; systemctl, if called, fails the run."""
    fake = tmp_path / "bin"
    fake.mkdir(exist_ok=True)
    dropins = tmp_path / "sshd_config.d"
    main = tmp_path / "sshd_config"
    main.write_text("Include /etc/ssh/sshd_config.d/*\nUsePAM yes\n")
    scripts = {
        "uname": "echo Darwin",
        "id": "echo 0",
        "sshd": (f'[ "$1" = -T ] && sed -n "s/^DenyUsers /denyusers /p" {dropins}/*.conf 2>/dev/null; '
                 "exit 0"),
        "systemctl": f'echo "systemctl $*" >> {tmp_path}/systemctl.log; exit 1',
    }
    for name, body in scripts.items():
        (fake / name).write_text(f"#!/bin/sh\n{body}\n")
        (fake / name).chmod(0o755)
    env = dict(os.environ, PATH=f"{fake}:{os.environ['PATH']}", EA_SSHD_CONFIG=str(main),
               EA_SSHD_DROPIN_DIR=str(dropins))
    return subprocess.run(["bash", str(SSH_SCRIPT), *args], capture_output=True, text=True, env=env)


def test_the_ssh_drop_in_is_written_on_a_mac_with_nothing_to_reload(tmp_path):
    """On the test Mac, with ea-bot given a real shell and the Remote Login
    group for the test, it logged in with a key it planted and forwarded a
    port to the web chat; with the drop-in, sshd refused it."""
    r = _ssh_mac(tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    dropin = tmp_path / "sshd_config.d" / "01-ea-deny-resident.conf"
    assert "DenyUsers ea-bot" in dropin.read_text()
    assert "launchd starts sshd for each connection" in r.stdout
    assert "sshd applies 'denyusers ea-bot' to ea-bot" in r.stdout
    assert not (tmp_path / "systemctl.log").exists()
    r = _ssh_mac(tmp_path, "--rollback")
    assert r.returncode == 0 and not dropin.exists(), r.stdout + r.stderr


def test_the_ssh_script_finds_the_account_without_getent():
    src = SSH_SCRIPT.read_text()
    assert "getent" not in src and 'id -u "$RESIDENT"' in src


# ── the ledger's open check ──────────────────────────────────────────

def test_the_open_database_is_found_among_this_processs_descriptors(tmp_path):
    """guarded_connect checks that the file SQLite opened is the one it
    checked, from this process's descriptors: /proc/self/fd on Linux, and on
    macOS /dev/fd with fcntl F_GETPATH. It read /proc only, so on a Mac it
    always found None and the check did not run."""
    import ledger
    db = tmp_path / "ledger.db"
    db.write_bytes(b"")
    real = os.path.realpath(db)
    with open(db, "rb") as f:
        st = os.fstat(f.fileno())
        held = ledger._held_inodes(real)
        assert held is not None and (st.st_dev, st.st_ino) in held
        # The file moved away is not held under the checked name.
        os.rename(db, tmp_path / "moved.db")
        db.write_bytes(b"")
        assert (st.st_dev, st.st_ino) not in ledger._held_inodes(real)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS names a descriptor's file with F_GETPATH")
def test_on_macos_the_names_compare_without_case(tmp_path):
    import ledger
    db = tmp_path / "Ledger.db"
    db.write_bytes(b"")
    with open(db, "rb") as f:
        st = os.fstat(f.fileno())
        held = ledger._held_inodes(os.path.realpath(tmp_path) + "/ledger.DB")
        assert (st.st_dev, st.st_ino) in held


# ── the Graph client secret off the command line ─────────────────────

def test_no_cron_lane_puts_the_graph_secret_on_a_command_line():
    """With mediation off, run-agent.sh passed GRAPH_CLIENT_SECRET=<value> to
    `sudo -u ea-bot env`, whose arguments every local account reads for the
    run's length (ps -axww on the test Mac showed every argument of the
    owner's processes to ea-bot; their environment it did not show). It
    passes the path of the resident's own copy, as the bot's turns do."""
    src = (ROOT / "run-agent.sh").read_text()
    assert not re.search(r'GRAPH_CLIENT_SECRET="\$GRAPH_CLIENT_SECRET"', src)
    assert src.count('GRAPH_CLIENT_SECRET_FILE="$GRAPH_SECRET_FILE"') == 3
    assert "tool_gateway.sync_graph_secret_copy" in src


def test_the_secret_file_is_written_from_the_environment_never_an_argument(tmp_path):
    """The run-agent.sh step that writes the copy, run as written: the
    secret reaches Python in its environment, and only the copy's path
    comes back."""
    src = (ROOT / "run-agent.sh").read_text()
    step = src[src.index('GRAPH_SECRET_FILE="$(EA_DIR'):]
    py = step[step.index("-c '") + 4:step.index("' \"$SCRIPT_DIR/preprocessor\"")]
    stub = tmp_path / "pre"
    stub.mkdir()
    (stub / "tool_gateway.py").write_text(
        "import os\n"
        "def sync_graph_secret_copy(ea_dir):\n"
        "    p = os.path.join(ea_dir, 'copy')\n"
        "    open(p, 'w').write(os.environ['GRAPH_CLIENT_SECRET'])\n"
        "    return p\n")
    env = dict(os.environ, EA_DIR=str(tmp_path), GRAPH_CLIENT_SECRET="made-up-secret")
    r = subprocess.run([sys.executable, "-c", py, str(stub)], capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == str(tmp_path / "copy")
    assert (tmp_path / "copy").read_text() == "made-up-secret"


def test_a_mediated_run_gives_the_graph_secret_to_the_owners_mail_steps_alone(tmp_path):
    """Regression (2027-01-02): with mediation on, run-agent.sh dropped the
    secret for the whole run, so on an app that signs in with one the
    preprocessor could not renew its token ("Graph token expired") and the
    morning briefing ran on the day before's data. The block as written: no
    child has the secret but one run through with_graph_secret."""
    src = (ROOT / "run-agent.sh").read_text()
    start = src.index('if EA_DIR="$EA_DIR" RA_DIR=')
    block = src[start:src.index("# Use project venv if available", start)]
    pre = tmp_path / "preprocessor"
    pre.mkdir()
    script = tmp_path / "run.sh"
    script.write_text("set -euo pipefail\nEA_DIR=x\n" + block + """
say() { python3 -c 'import os; print(os.environ.get("GRAPH_CLIENT_SECRET", "none"), os.environ.get("EA_DIR", ""))'; }
say
EA_DIR=y with_graph_secret python3 -c 'import os; print(os.environ.get("GRAPH_CLIENT_SECRET", "none"), os.environ["EA_DIR"])'
env | grep -c made-up-secret || true
say
""")
    for on, want in ((True, ["none", "made-up-secret y", "0", "none"]),
                     (False, ["made-up-secret", "made-up-secret y", "1", "made-up-secret"])):
        (pre / "mail_mediation.py").write_text(f"def mediation_active_for_resident(): return {on}\n")
        env = {k: v for k, v in os.environ.items() if k != "EA_DIR"}
        r = subprocess.run(["bash", str(script)], capture_output=True, text=True,
                           env=dict(env, GRAPH_CLIENT_SECRET="made-up-secret"))
        assert r.returncode == 0, r.stderr
        assert [ln.strip() for ln in r.stdout.splitlines()] == want
    used = re.findall(r'with_graph_secret "\$PYTHON3" "([^"]+)"( [a-z]+)?', src)
    assert used == [("$PREPROCESS", ""), ("$SCRIPT_DIR/preprocessor/open_claims_audit.py", " prepare"),
                    ("$SCRIPT_DIR/preprocessor/list_digest.py", " archive")]


# ── the cron lines' python3 (#865) ───────────────────────────────────

def _doctor():
    spec = importlib.util.spec_from_file_location("ea_doctor_parity", ROOT / "scripts" / "ea-doctor.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


BLOCK = "# >>> EA System setup.sh (begin)\n"


def test_the_doctor_reads_the_path_cron_gives_the_block():
    doctor = _doctor()
    assert doctor._cron_block_path("0 1 * * * mine\n" + BLOCK + "8 * * * 1-5 /opt/x/run-agent.sh m\n") \
        == "/usr/bin:/bin"
    text = "PATH=/early\n0 1 * * * mine\n" + BLOCK + "PATH=/made/up/bin:/usr/bin:/bin\n8 * * * * x\nPATH=/late\n"
    assert doctor._cron_block_path(text) == "/made/up/bin:/usr/bin:/bin"


def test_on_a_mac_the_doctor_fails_a_crontab_whose_python3_is_too_old(tmp_path):
    """On the test Mac cron's PATH found Apple's 3.9 and every python3 line
    failed; the doctor said nothing. It now resolves python3 on the PATH the
    block's first job gets and fails below 3.10, with the fix."""
    doctor = _doctor()
    old, new = tmp_path / "old", tmp_path / "new"
    for d in (old, new):
        d.mkdir()
        (d / "python3").write_text("#!/bin/sh\n")
        (d / "python3").chmod(0o755)
    versions = {str(old / "python3"): (3, 9), str(new / "python3"): (3, 12)}
    doctor.RESULTS.clear()
    doctor.check_cron_python(f"PATH={old}\n" + BLOCK + "8 * * * x\n", system="Darwin",
                             version_of=versions.get)
    (row,) = doctor.RESULTS
    assert row["status"] == "FAIL" and "(3.9)" in row["detail"] and "--install-cron" in row["fix"]
    doctor.RESULTS.clear()
    doctor.check_cron_python(f"PATH={old}\n" + BLOCK + f"PATH={new}\n8 * * * x\n", system="Darwin",
                             version_of=versions.get)
    assert [r["status"] for r in doctor.RESULTS] == ["PASS"]
    doctor.RESULTS.clear()
    doctor.check_cron_python(BLOCK + "8 * * * x\n", system="Linux", version_of=versions.get)
    assert doctor.RESULTS == []


def test_on_a_mac_the_doctor_warns_when_the_block_lacks_the_filled_python(tmp_path, monkeypatch):
    """The owner's jobs run, and the assistant, which cannot enter the first
    folder, takes the python3 of a later one."""
    import resident_python
    doctor = _doctor()
    record = tmp_path / "record"
    record.mkdir()
    (record / "python3").write_text("#!/bin/sh\n")
    (record / "python3").chmod(0o755)

    def row(lead, text, asked=""):
        monkeypatch.setattr(resident_python, "installed_dir", lambda: lead)
        monkeypatch.setattr(resident_python, "bin_dir", lambda: asked)
        doctor.RESULTS.clear()
        doctor.check_cron_python(text, system="Darwin", version_of=lambda p: (3, 12))
        (r,) = doctor.RESULTS
        return r
    old = BLOCK + f"PATH={record}:/usr/local/bin:/made/up/bin:/bin\n8 * * * x\n"
    warned = row("/made/up/bin", old)
    assert warned["status"] == "WARN" and "deploy/apply-host.sh" in warned["fix"]
    assert row("", old)["status"] == "PASS"
    # a service file from before it named the folder: the Python itself answers
    assert row("", old, asked="/made/up/bin")["status"] == "WARN"
    assert row("/made/up/bin", old.replace(":/usr/local/bin:", ":"))["status"] == "PASS"
    # a crontab with no block: this row does not judge the owner's own PATH line
    assert row("/made/up/bin", old.replace(BLOCK, ""))["status"] == "PASS"
