"""deploy/apply-host.sh on an install whose steps are done: the Graph gate's
script, and the audit after a step (deploy/audit-refresh.sh)."""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import host_tools  # noqa: E402
from apply_host_fakes import (ROOT, TYPED, _host, _logged, _on_a_terminal, _sh)  # noqa: E402


# ── the Graph gate's script, which installs from a git commit ────────────

GATE_LINES = [("", "bash deploy/enable-graph-gate.sh"),
              (" --update", "bash /opt/ea-system/deploy/enable-graph-gate.sh --update")]


def _gate_host(tmp_path, fix, commit):
    """The fake host with its install steps done, a gate script that logs,
    and an audit whose one finding names that script. `commit` puts the
    code tree's gate code in a git commit; without it the tree has no git
    data, as /opt/ea-system has none."""
    script, env, log, state, owner = _host(tmp_path)
    rc, out = _on_a_terminal(script, env, TYPED)
    assert rc == 0, out
    log.write_text("")
    code = tmp_path / "code"
    _sh(code / "deploy" / "enable-graph-gate.sh", f'echo "gate $*" >> {log}\ntouch {state}/gate-done\n')
    (code / "preprocessor" / "graph_gate.py").write_text("")
    if commit:
        git = ["git", "-C", str(code), "-c", "user.name=Robin Vale", "-c", "user.email=robin@example.test",
               "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"]
        for args in (["init", "-q"], ["add", "preprocessor/graph_gate.py"], ["commit", "-qm", "gate"]):
            subprocess.run(git + args, check=True, capture_output=True)
    audit = state / "audit.json"
    audit.write_text(json.dumps({"results": [
        {"status": "WARN", "name": "graph gate: its list is the committed one", "detail": "the lists differ",
         "fix": f"sudo {fix}"}]}))
    fake = tmp_path / "bin" / "sudo"
    fake.write_text(fake.read_text().replace(
        "echo '{\"results\": []}'",
        f"if [ -e {state}/gate-done ]; then echo '{{\"results\": []}}'; else cat {audit}; fi"))
    # git looks for a repository in the folders above; none of the machine's counts here
    env = dict(env, GIT_CEILING_DIRECTORIES=str(tmp_path))

    def run(*args):
        return subprocess.run(["bash", str(script), *args], capture_output=True, text=True, env=env,
                              stdin=subprocess.DEVNULL)
    run.env, run.owner = env, owner
    return run, log


@pytest.mark.parametrize("option,fix", GATE_LINES)
def test_a_tree_with_no_git_data_leaves_the_gate_to_your_checkout(tmp_path, option, fix):
    run, log = _gate_host(tmp_path, fix, commit=False)
    command = f"fix: sudo bash <your git checkout>/deploy/enable-graph-gate.sh{option}\n"
    for args, rc in ((("--plan",), 0), ((), 1)):
        r = run(*args)
        assert r.returncode == rc, r.stdout + r.stderr
        by_hand = r.stdout.split("Not fixed by this command (do these by hand)", 1)[1]
        assert "graph gate: its list is the committed one" in by_hand and command in by_hand
        assert "Steps to run" not in r.stdout and "failed: enable-graph-gate" not in r.stdout
        assert not [ln for ln in _logged(log) if ln.startswith("gate")], "the script is not started"


@pytest.mark.parametrize("option,fix", GATE_LINES)
def test_a_git_checkout_still_runs_the_gate_script(tmp_path, option, fix):
    run, log = _gate_host(tmp_path, fix, commit=True)
    r = run("--plan")
    assert "enable-graph-gate: " in r.stdout.split("Steps to run", 1)[1]
    assert "<your git checkout>" not in r.stdout and not _logged(log)
    r = run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert [ln for ln in _logged(log) if ln.startswith("gate")] and "enable-graph-gate: done" in r.stdout


def _history(run) -> str:
    """The updater's history of the releases, with one commit of the gate."""
    cache = run.owner / ".ea-private" / "update" / "tacitus.git"
    (cache / "preprocessor").mkdir(parents=True)
    (cache / "preprocessor" / "graph_gate.py").write_text("")
    for args in (["init", "-q"], ["add", "."], ["-c", "user.name=Robin Vale", "-c",
                 "user.email=robin@example.test", "-c", "commit.gpgsign=false", "commit", "-qm", "gate"]):
        subprocess.run(["git", "-C", str(cache), *args], check=True, capture_output=True, env=run.env)
    return subprocess.run(["git", "-C", str(cache), "rev-parse", "--short=7", "HEAD"], check=True,
                          capture_output=True, text=True, env=run.env).stdout


def _release(run) -> Path:
    """The live tree is the updater's link; its file that names the commit."""
    live = Path(run.env["EA_LIVE_DIR"])
    live.rename(live.with_name("release"))
    live.symlink_to("release")
    return live / ".deployed-commit"


@pytest.mark.parametrize("option,fix", GATE_LINES)
def test_the_updaters_history_lets_a_tree_with_no_git_data_run_the_gate_script(tmp_path, option, fix):
    """The history must hold the live commit. The script updates the gate; it
    runs its repair only when a line asks for that."""
    run, log = _gate_host(tmp_path, fix, commit=False)
    named = _release(run)
    assert "Steps to run" not in run("--plan").stdout, "no history here yet"
    commit = _history(run)
    for other in ("0123456\n", "", "HEAD\n"):
        named.write_text(other)
        assert "Steps to run" not in run("--plan").stdout, repr(other)
    named.write_text(commit)
    r = run("--plan")
    assert "enable-graph-gate: " in r.stdout.split("Steps to run", 1)[1], r.stdout + r.stderr
    r = run()
    assert r.returncode == 0 and "enable-graph-gate: done" in r.stdout, r.stdout + r.stderr
    assert [ln for ln in _logged(log) if ln.startswith("gate")] == [f"gate{option or ' '}"]


def test_a_signed_out_gate_is_updated_and_not_repaired(tmp_path):
    run, log = _gate_host(tmp_path, GATE_LINES[1][1], commit=False)
    named = _release(run)
    named.write_text(_history(run))
    audit = tmp_path / "state" / "audit.json"
    doc = json.loads(audit.read_text())
    doc["results"].append({"status": "FAIL", "name": "graph gate: it enforces and it answers",
                           "detail": "the gate has no Microsoft sign-in",
                           "fix": "sudo bash deploy/enable-graph-gate.sh --sign-in"})
    audit.write_text(json.dumps(doc))
    r = run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert [ln for ln in _logged(log) if ln.startswith("gate")] == ["gate --update"]


def test_a_plain_live_tree_beside_an_updaters_history_keeps_the_line_by_hand(tmp_path):
    run, log = _gate_host(tmp_path, GATE_LINES[1][1], commit=False)
    (Path(run.env["EA_LIVE_DIR"]) / ".deployed-commit").write_text(_history(run))
    r = run("--plan")
    assert "Steps to run" not in r.stdout and "<your git checkout>" in r.stdout


def test_the_gate_script_refuses_such_a_tree_first_and_names_the_same_command(tmp_path):
    """preflight, run alone: no package is installed before the check."""
    src = (ROOT / "deploy" / "enable-graph-gate.sh").read_text()
    body = re.search(r"^preflight\(\)\{\n.*?^\}", src, re.M | re.S).group(0)
    assert re.search(r'^ASKED="\$\*"$', src, re.M)
    fake = tmp_path / "bin"
    fake.mkdir()
    for name in ("systemctl", "apt-get", "python"):
        _sh(fake / name, f'echo "{name} $*" >> {tmp_path}/log\nexit 1\n')
    _sh(fake / "uname", "echo Linux\n")
    _sh(fake / "sudo", "exit 128\n")
    for option in ("", "--update"):
        r = subprocess.run(["bash", "-c", 'die(){ echo "$*"; exit 1; }; say(){ :; }\n' + 'gate_source(){ :; }\n' + body + "\npreflight"],
                           capture_output=True, text=True,
                           env={"PATH": host_tools.stub_path(fake), "SRC": "/opt/ea-system",
                                "GATE_REPO": "/opt/ea-system", "GATE_REF": "HEAD", "REAL_USER": "owner",
                                "PY": str(fake / "python"), "ASKED": option})
        assert r.returncode == 1 and "Nothing was changed." in r.stdout, r.stdout + r.stderr
        assert r.stdout.strip().endswith(
            f"sudo bash <your git checkout>/deploy/enable-graph-gate.sh {option}".strip())
    assert not (tmp_path / "log").exists()


def test_the_owner_steps_page_says_what_the_root_step_does_with_the_gate():
    """docs/security-owner-steps.md: the gate's install command names your
    git checkout on an install you deploy yourself, and no sentence says
    that step 1 fails on the gate."""
    raw = (ROOT / "docs" / "security-owner-steps.md").read_text()
    assert not re.search(r"^(<{7}|={7}$|>{7})", raw, re.M), "a merge conflict is left in the page"
    page = " ".join(raw.split())
    assert page.count("sudo bash <your git checkout>/deploy/enable-graph-gate.sh --update") >= 2
    assert page.count("sudo bash /opt/ea-system/deploy/enable-graph-gate.sh --update") == 2
    assert "It runs step 4 too on an install that updates itself." in page
    for old in ("failed: enable-graph-gate", "cannot do step 4", "it stops with no change when step 1"):
        assert old not in page, old
    assert "it prints that step's command for you to run from your git checkout" in page
    assert "step 1 prints the command for you to run from your git checkout" in page
    assert "step 1 run from there prints this command for you" in page


# ── the audit after a step (deploy/audit-refresh.sh) ─────────────────────
# The status light follows the state file a run of the audit without --dry-run
# writes. A root step that changes what the audit checks ends by running it
# once, as the owner; apply-host.sh runs it once for all its steps.

REFRESH = ROOT / "deploy" / "audit-refresh.sh"


def _calls(state) -> list[str]:
    path = state / "audit-calls"
    return path.read_text().splitlines() if path.exists() else []


def test_apply_host_runs_the_audit_once_as_the_owner_after_its_last_step(tmp_path):
    script, env, log, state, owner = _host(tmp_path)
    rc, out = _on_a_terminal(script, env, TYPED)
    assert rc == 0, out
    calls = _calls(state)
    wet = [c for c in calls if "--dry-run" not in c]
    assert len(wet) == 1 and calls[-1] == wet[0], calls
    assert wet[0].startswith("-u owner -H sh -c ") and wet[0].endswith("/scripts/boundary-audit.py"), wet
    assert set((state / "harden-audit-env").read_text().split()) == {"later"}, \
        "a step run by apply-host leaves the audit to it"


def test_plan_runs_no_audit_that_writes_the_state_file(tmp_path):
    script, env, log, state, owner = _host(tmp_path)
    r = subprocess.run(["bash", str(script), "--plan"], capture_output=True, text=True, env=env,
                       stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stdout + r.stderr
    calls = _calls(state)
    assert calls and all("--dry-run" in c for c in calls), calls


def _refresh(tmp_path, args: str, sudo_status: int = 0, env_extra=None, saved: int = 0):
    """audit_refresh with a sudo of the test's own that logs its arguments.
    `saved` is the status of the state-file check (0: the audit saved its state)."""
    import os
    fake = tmp_path / "fakebin"
    _sh(fake / "sudo", f'echo "$*" >> {tmp_path}/sudo-calls\n'
                       f'case "$*" in *getmtime*) exit {saved} ;; esac\nexit {sudo_status}\n')
    env = dict(os.environ, PATH=host_tools.stub_path(fake), **(env_extra or {}))
    r = subprocess.run(["bash", "-c", f'. "{REFRESH}"; audit_refresh {args}; echo "returned $?"'],
                       capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL)
    seen = tmp_path / "sudo-calls"
    return r, (seen.read_text().splitlines() if seen.exists() else [])


def _code(tmp_path) -> Path:
    code = tmp_path / "code"
    (code / "scripts").mkdir(parents=True)
    (code / "scripts" / "boundary-audit.py").write_text("")
    return code


def test_the_audit_refresh_runs_the_real_audit_as_the_owner(tmp_path):
    code = _code(tmp_path)
    r, calls = _refresh(tmp_path, f"nobody {code}")
    assert r.returncode == 0 and "returned 0" in r.stdout, r.stdout + r.stderr
    assert len(calls) == 2 and calls[0].startswith("-u nobody -H sh -c ")
    assert calls[0].endswith(f"{code}/scripts/boundary-audit.py") and "--dry-run" not in calls[0]
    assert "getmtime" in calls[1] and "ea-boundary-audit/state.json" in calls[1]
    assert "[audit] done" in r.stdout


def test_an_audit_that_cannot_run_is_one_line_and_the_step_keeps_its_status(tmp_path):
    code = _code(tmp_path)
    r, _calls_made = _refresh(tmp_path, f"nobody {code}", sudo_status=127)
    assert "returned 0" in r.stdout and "the audit did not run (status 127)" in r.stderr, r.stdout + r.stderr
    # The audit's own exit 1 is a check that fails: a result, not a failed run.
    r, _calls_made = _refresh(tmp_path / "two", f"nobody {code}", sudo_status=1)
    assert "[audit] done" in r.stdout and "did not run" not in r.stderr


def test_an_audit_that_crashes_or_saves_no_state_is_not_reported_as_done(tmp_path):
    # A traceback exits 1, like a check that fails; the state file tells them apart.
    code = _code(tmp_path)
    r, _calls_made = _refresh(tmp_path, f"nobody {code}", sudo_status=1, saved=1)
    assert "returned 0" in r.stdout and "[audit] done" not in r.stdout, r.stdout + r.stderr
    assert "the audit did not save its result, so the light still shows the old one" in r.stderr
    assert "did not run" not in r.stderr and "status 3" not in r.stderr


def test_an_audit_that_ran_in_full_but_saved_nothing_is_not_said_to_have_not_run(tmp_path):
    # Its chat post failed: it exits 0 and keeps the old state, so the next run tries again.
    r, _calls_made = _refresh(tmp_path, f"nobody {_code(tmp_path)}", saved=1)
    assert "returned 0" in r.stdout and "[audit] done" not in r.stdout, r.stdout + r.stderr
    assert "did not save its result" in r.stderr and "did not run" not in r.stderr


@pytest.mark.parametrize("bounded", [True, False])
def test_the_audit_run_is_bounded_where_the_timeout_command_exists(tmp_path, bounded):
    """The sudo here runs the owner's shell for real, and a `timeout` or the
    bare python answers for the audit. PATH holds only the test's own tools."""
    code, bin_ = _code(tmp_path), tmp_path / "only"
    bin_.mkdir()
    for tool in ("bash", "sh", "date"):
        (bin_ / tool).symlink_to(shutil.which(tool))
    _sh(bin_ / "sudo", 'case "$*" in *getmtime*) exit 0 ;; esac\nshift 3\nexec "$@"\n')
    if bounded:
        _sh(bin_ / "timeout", f'echo "$*" > {tmp_path}/timeout-args\nexit 124\n')
    r = subprocess.run([shutil.which("bash"), "-c", f'set -euo pipefail; . "{REFRESH}"; audit_refresh nobody {code}; echo "returned $?"'],
                       capture_output=True, text=True, env={"PATH": str(bin_)}, stdin=subprocess.DEVNULL)
    assert "returned 0" in r.stdout and "it can take a few minutes" in r.stdout.splitlines()[0], r.stdout + r.stderr
    if bounded:
        args = (tmp_path / "timeout-args").read_text().split()
        assert args[:4] == ["--foreground", "-k", "10", "300"] and args[-1] == f"{code}/scripts/boundary-audit.py"
        assert "the audit did not finish" in r.stderr and "[audit] done" not in r.stdout
    else:
        assert "[audit] done" in r.stdout and not r.stderr, r.stdout + r.stderr


def test_the_audit_refresh_skips_what_it_must_not_run(tmp_path):
    code = _code(tmp_path)
    for n, who in enumerate(("root", "''", "'a;b'")):
        r, calls = _refresh(tmp_path / f"who{n}", f"{who} {code}")
        assert calls == [] and "returned 0" in r.stdout, (who, r.stdout, r.stderr)
    r, calls = _refresh(tmp_path / "later", f"nobody {code}", env_extra={"EA_AUDIT_REFRESH": "later"})
    assert calls == [] and r.stdout.strip() == "returned 0"
    r, calls = _refresh(tmp_path / "missing", f"nobody {tmp_path / 'nowhere'}")
    assert calls == [] and "is missing" in r.stderr


# The arms of each step's dispatch that change what the audit checks (a rollback
# does too: it opens what the step closed) and the ones that must not run it.
DISPATCH = {
    "enable-graph-gate.sh": ('"")', "--enforce)", "--observe)", "--update)", "--rollback)"),
    "enable-resident-netpolicy.sh": ('""|--enable)', "--rollback)"),
    "pin-auth-dir.sh": ('""|--enable)', "--rollback)"),
    "macos/resident-netpolicy.sh": ('""|--enable)', "--rollback)"),
}


def test_each_step_runs_the_audit_on_its_success_paths_and_not_on_status_or_print():
    for name, arms in DISPATCH.items():
        text = (ROOT / "deploy" / name).read_text()
        case = text[text.rindex('AUDIT_AFTER=""\ncase'):]
        lines = case.splitlines()
        for arm in arms:
            line = next(ln for ln in lines if ln.strip().startswith(arm))
            at = lines.index(line)
            assert "AUDIT_AFTER=1" in "\n".join(lines[at:at + 2]), (name, arm)
        for arm in ("--status)", "--print)"):
            for line in lines:
                if line.strip().startswith(arm):
                    assert "AUDIT_AFTER" not in line, (name, arm)
        assert re.search(r'\[ "\$rc" (!= 0 \] \|\||= 0 \] &&)', case), name  # only after a step that ended well
    # One call per success path: harden ends two ways, mediation has enable and rollback.
    for name, calls in (("harden-permissions.sh", 2), ("enable-mail-mediation.sh", 2),
                        ("macos/install-services.sh", 1)):
        text = (ROOT / "deploy" / name).read_text()
        assert "audit-refresh.sh" in text, name
        assert len(re.findall(r'^\s+audit_refresh "\$', text, re.M)) == calls, name
    for name in ("ssh-deny-resident.sh", "deny-resident-cron.sh"):
        text = (ROOT / "deploy" / name).read_text()
        assert text.count("AUDIT_AFTER=1") >= 1 and 'audit_after_step "$CODE"' in text, name
        assert not re.search(r"--status\)[^\n]*AUDIT_AFTER", text), name
    gate = (ROOT / "deploy" / "enable-graph-gate.sh").read_text()
    assert "--sign-in)   AUDIT_AFTER=1; sign_in" in gate
    hide = (ROOT / "deploy" / "stage-proc-hidepid.sh").read_text()
    assert "--stage)    after=1; stage" in hide and "--rollback) after=1; rollback" in hide
    assert "--status)   status ;;" in hide
    # A helper root runs does not come from a checkout the resident could write.
    for name in ("enable-resident-netpolicy.sh", "macos/resident-netpolicy.sh"):
        assert "( trusted_repo )" in (ROOT / "deploy" / name).read_text(), name
    for name in ("pin-auth-dir.sh", "stage-proc-hidepid.sh", "ssh-deny-resident.sh", "deny-resident-cron.sh"):
        assert "audit_after_step(){" in (ROOT / "deploy" / name).read_text(), name
