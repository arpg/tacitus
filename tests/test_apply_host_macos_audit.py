"""deploy/apply-host.sh on a Mac that is set up: the audit after the steps,
the step it asks for, and the plan that says each step is done.

The fake Mac is in tests/apply_host_macos_fakes.py.
"""
import json
import os
import re
import subprocess

import pytest

from apply_host_fakes import _logged, _sh
from apply_host_macos_fakes import _installed_mac, TITLES
from test_apply_host import mac_audit

pytestmark = pytest.mark.skipif(os.geteuid() == 0, reason="the owner is the test's user, never root")


def _every_mac(tmp_path):
    """The audit's lines every Mac shows once its scripts ran: those whose
    fix has no macOS form (/proc, the auth pin)."""
    return [r for r in mac_audit(tmp_path) if not r["name"].startswith(("resident cron", "ssh", "netpolicy"))]


def test_a_healthy_mac_full_run_exits_0(tmp_path):
    """#511: on a Mac with every step done, the audit's lines are the ones
    every Mac shows (/proc, the auth pin). The /proc
    line had no fix and landed by hand, so a run without --plan ended 1;
    now each one is not available on macOS and the run exits 0."""
    script, env, log, state, owner = _installed_mac(tmp_path)
    (state / "audit.json").write_text(json.dumps({"results": _every_mac(tmp_path)}))
    r = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env,
                       stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "The install's root steps: all done." in r.stdout
    assert "Not available on macOS yet" in r.stdout and "Not fixed by this command" not in r.stdout
    assert "proc: macOS has no setting" in r.stdout
    assert len(_logged(log)) == 8, "nothing ran"
    # A line this command cannot fix and the person can still ends 1.
    by_hand = {"status": "WARN", "name": "private: out of the resident's reach",
               "detail": "the owner's home is searchable by the resident", "fix": "chmod o-x ~"}
    (state / "audit.json").write_text(json.dumps({"results": _every_mac(tmp_path) + [by_hand]}))
    r = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env,
                       stdin=subprocess.DEVNULL)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "      found: the owner's home is searchable by the resident" in r.stdout


def test_a_new_mac_runs_its_cron_netpolicy_and_ssh_scripts_then_audits_again(tmp_path):
    """On a Mac, ea-bot's cron and at lines (deploy/deny-resident-cron.sh),
    its network policy (deploy/enable-resident-netpolicy.sh, pf rules there)
    and ssh's DenyUsers drop-in (deploy/ssh-deny-resident.sh) have a Mac
    form: on the test Mac ea-bot installed a crontab before it, reached the
    web chat's loopback port, and logged in with a key it planted once its
    shell and group allowed. All three run here; the stubs clear their own
    line from the audit, so the second audit shows only what every Mac
    shows, and the run exits 0."""
    script, env, log, state, owner = _installed_mac(tmp_path)
    code = script.parent.parent
    drop = ("import json, sys; p = sys.argv[1]; d = json.load(open(p)); "
            "d['results'] = [r for r in d['results'] if not r['name'].startswith(sys.argv[2])]; "
            "json.dump(d, open(p, 'w'))")
    for name, line in (("deny-resident-cron", "resident cron"), ("enable-resident-netpolicy", "netpolicy"),
                       ("ssh-deny-resident", "ssh")):
        _sh(code / "deploy" / f"{name}.sh",
            f'echo "{name} $*" >> {log}\npython3 -c "{drop}" {state}/audit.json "{line}"\n')
    (state / "audit.json").write_text(json.dumps({"results": mac_audit(tmp_path)}))
    r = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env,
                       stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stdout + r.stderr
    ran = _logged(log)[8:]
    assert ran == ["deny-resident-cron ", "enable-resident-netpolicy ", "ssh-deny-resident "], ran
    steps = r.stdout.split("Steps to run", 1)[1].split("Not available", 1)[0]
    assert "deny-resident-cron" in steps and "ssh-deny-resident" in steps
    assert "enable-resident-netpolicy" in steps
    again = r.stdout.split("Checking again", 1)[1]
    assert "resident cron" not in again and "ssh:" not in again and "netpolicy:" not in again
    assert "proc:" in again


def test_plan_on_a_done_mac_lists_each_step_as_done(tmp_path):
    """#511: with every step done --plan named none of them ("all done");
    it now lists each step it checked."""
    script, env, log, state, owner = _installed_mac(tmp_path)
    (state / "audit.json").write_text(json.dumps({"results": mac_audit(tmp_path)}))
    r = subprocess.run(["bash", str(script), "--plan"], capture_output=True, text=True, env=env,
                       stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "all done" not in r.stdout
    section = r.stdout.split("The install's root steps on macOS", 1)[1].split("Checking this machine", 1)[0]
    assert re.findall(r"^  done   (.+)$", section, re.M) == TITLES, section
    assert "to do" not in section and "  Every step is done." in section
    assert "(--plan: nothing changed)" in r.stdout and len(_logged(log)) == 8


@pytest.mark.parametrize("commit", [True, False])
def test_a_mac_with_the_graph_gate_repairs_it_from_a_git_checkout(tmp_path, commit):
    """The Graph gate has a Mac form, so its line is a step here as on
    Linux. Its code comes from a git commit: from a tree with none the line
    is one to do by hand, with the command for the checkout."""
    script, env, log, state, owner = _installed_mac(tmp_path)
    code = script.parent.parent
    drop = ("import json, sys; p = sys.argv[1]; d = json.load(open(p)); "
            "d['results'] = [r for r in d['results'] if not r['name'].startswith('graph gate')]; "
            "json.dump(d, open(p, 'w'))")
    _sh(code / "deploy" / "enable-graph-gate.sh",
        f'echo "gate $*" >> {log}\npython3 -c "{drop}" {state}/audit.json\n')
    (code / "preprocessor" / "graph_gate.py").write_text("")
    if commit:
        git = ["git", "-C", str(code), "-c", "user.name=Robin Vale", "-c", "user.email=robin@example.test",
               "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"]
        for args in (["init", "-q"], ["add", "preprocessor/graph_gate.py"], ["commit", "-qm", "gate"]):
            subprocess.run(git + args, check=True, capture_output=True)
    line = {"status": "WARN", "name": "graph gate: its code is root's alone", "detail": "another can write it",
            "fix": "sudo bash deploy/enable-graph-gate.sh"}
    (state / "audit.json").write_text(json.dumps({"results": _every_mac(tmp_path) + [line]}))
    r = subprocess.run(["bash", str(script)], capture_output=True, text=True,
                       env=dict(env, GIT_CEILING_DIRECTORIES=str(tmp_path)), stdin=subprocess.DEVNULL)
    unavailable = r.stdout.split("Not available on macOS yet", 1)[1].split("\n  Every Mac", 1)[0]
    assert "another can write it" not in unavailable
    if commit:
        assert r.returncode == 0, r.stdout + r.stderr
        assert "enable-graph-gate: done" in r.stdout and _logged(log)[8:] == ["gate "]
    else:
        assert r.returncode == 1 and len(_logged(log)) == 8
        assert "fix: sudo bash <your git checkout>/deploy/enable-graph-gate.sh\n" in r.stdout
