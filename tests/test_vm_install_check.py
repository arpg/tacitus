"""scripts/dev/vm_install_check.py: the clean-install harness, with a fake runner.

The harness takes its runner as a parameter, so the whole sequence runs here
against a scripted machine: a Linux target it has never run on (the proof
that the steps are general and the differences are data), the same step ids
on every system, the results a step may end in, and the safety refusals.
"""
from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("vm_install_check", ROOT / "scripts" / "dev" / "vm_install_check.py")
vic = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = vic   # dataclasses look their module up
spec.loader.exec_module(vic)

HOST = "tester@203.0.113.7"   # TEST-NET-3: never this machine


@pytest.fixture(autouse=True)
def _fixed_local_names(monkeypatch):
    """This machine's names, fixed: a Mac resolves its own .local name over
    mDNS, which took seconds per call and ran the file past the wall's limit."""
    monkeypatch.setattr(vic, "_local_names", lambda: {"localhost", "127.0.0.1", "::1", "devbox"})

LINUX_FACTS = """os=Linux
arch=x86_64
hostname=fake-ubuntu
name=Ubuntu
id=ubuntu
version=24.04
cpu=Fake CPU
memory_bytes=8589934592
machine_id=0000fake0000
free_kb=40000000
system_python=Python 3.12.3
git=git version 2.43.0
bash=5.2.21(1)-release
user=tester
"""
MAC_FACTS = LINUX_FACTS.replace("os=Linux", "os=Darwin").replace("name=Ubuntu", "name=macOS") \
    .replace("id=ubuntu\n", "").replace("version=24.04", "version=26.6.2")

FIRST_ROOT = ("Every value this run uses, on one screen\n    steps to run = service-account, overlay, bot-login, "
              "web-serve, harden, cron\n  ea-bot's Claude login: failed (see above)\nfailed: bot-login\n")
AGAIN_ROOT = "    steps to run = bot-login\nfailed: bot-login\n"


class FakeRunner:
    """A scripted machine: the first pattern a command contains decides its
    answer. Every command and every file sent is recorded."""

    def __init__(self, host, facts=LINUX_FACTS, overrides=None):
        self.host = host
        self.calls, self.sent = [], {}
        self.root_runs = 0
        self.snapshot = "same\n"
        self.answers = [
            ("os=$(uname -s)", lambda: vic.Result(0, facts)),
            ('echo "found: $p"', lambda: vic.Result(0, "")),
            ("git clone", lambda: vic.Result(0, "abc1234 A made-up commit\n")),
            ("install.sh --check", lambda: vic.Result(0, "Everything setup needs is here.\n")),
            ("install.sh --no-launch", lambda: vic.Result(0, "Ready.\n")),
            ("setup.sh --profile", lambda: vic.Result(0, "Profile recorded\n")),
            ("user_init.py", lambda: vic.Result(0, "".join(f"=== phase {p}\n" for p in vic.SETUP_PHASES))),
            ("ea-doctor.py", lambda: vic.Result(0, "[ FAIL ] EA-Managed calendar  (no calendar_id)\n"
                                                "66 ok, 17 warn, 3 FAIL  (/home/tester/.ea)\n")),
            ("apply-host.sh --plan", lambda: vic.Result(0, "  to do  the service account: creates ea-bot\n")),
            ("root-step.exp", self._root),
            ("readlink /opt/ea-system", lambda: vic.Result(0, self.snapshot)),
            ("curl -s", lambda: vic.Result(0, "HTTP 200\n")),
            ("run-agent.sh morning-briefing", lambda: vic.Result(1, "RuntimeError: Graph token expired and no "
                                                                     "refresh token available.\n")),
        ]
        self.answers = list(overrides or []) + self.answers

    def _root(self):
        self.root_runs += 1
        return vic.Result(1, FIRST_ROOT if self.root_runs == 1 else AGAIN_ROOT)

    def run(self, cmd, timeout, stdin=None):
        self.calls.append(cmd)
        for pat, fn in self.answers:
            if pat in cmd:
                return fn()
        return vic.Result(0, "")

    def put(self, data, remote_path, mode="600"):
        self.sent[remote_path] = data
        return vic.Result(0, "")


def _run(tmp_path, facts=LINUX_FACTS, args=(), overrides=None):
    made = []

    def factory(host):
        made.append(FakeRunner(host, facts, overrides))
        return made[0]

    rc = vic.main(["--host", HOST, "--out", str(tmp_path), *args], runner_factory=factory)
    rep = json.loads(next(tmp_path.glob("*.json")).read_text())
    return rc, rep, made[0]


def test_a_linux_target_runs_every_step_and_ends_at_the_declared_person_steps(tmp_path):
    rc, rep, runner = _run(tmp_path)
    assert rep["target"] == "ubuntu-24.04"
    results = {s["id"]: s["result"] for s in rep["steps"]}
    assert rc == 0, rep["verdict"]
    assert results["root"] == "person" and results["root-again"] == "person"
    assert results["first-run-briefing"] == "person"
    assert results["wall"] == "skip"
    assert all(r in ("pass", "person", "skip") for r in results.values()), results
    # The Linux forms come from FAMILIES, not from a branch in a step.
    joined = "\n".join(runner.calls)
    assert "systemctl is-active --quiet ea-chat-bot" in joined and "launchctl" not in joined
    assert "stat -c" in joined and "stat -f" not in joined


def test_every_system_has_the_same_rows(tmp_path):
    _, linux, _ = _run(tmp_path / "linux")
    _, mac, mac_runner = _run(tmp_path / "mac", facts=MAC_FACTS)
    assert mac["target"] == "macos-26"
    assert [s["id"] for s in linux["steps"]] == [s["id"] for s in mac["steps"]] == vic.STEP_IDS
    assert "launchctl print system/org.ea-system.ea-chat-bot" in "\n".join(mac_runner.calls)


def test_the_reports_carry_the_facts_and_one_row_per_step(tmp_path):
    rc, rep, _ = _run(tmp_path)
    md = next(tmp_path.glob("*.md")).read_text()
    assert md.startswith("# Install check: ubuntu-24.04, assistant mode")
    assert "Memory 8 GB" in md and "Python 3.12.3" in md
    for sid in vic.STEP_IDS:
        assert f"| `{sid}` |" in md, sid
    assert "machine_id" not in rep["facts"] and "hostname" not in rep["facts"]
    assert rep["verdict"].startswith("PASS:")


def test_a_root_step_that_fails_anywhere_but_a_person_step_fails(tmp_path):
    bad = [("root-step.exp", lambda: vic.Result(1, "steps to run = cron\nfailed: cron\n"))]
    rc, rep, _ = _run(tmp_path, overrides=bad)
    row = next(s for s in rep["steps"] if s["id"] == "root")
    assert row["result"] == "fail" and "cron" in row["note"] and rc == 1
    assert "failed: cron" in row["tail"]


def test_the_audit_that_did_not_run_fails_the_root_step(tmp_path):
    bad = [("root-step.exp", lambda: vic.Result(1, "the audit did not run: try ...\n"))]
    _, rep, _ = _run(tmp_path, overrides=bad)
    assert next(s for s in rep["steps"] if s["id"] == "root")["result"] == "fail"


def test_a_second_root_run_that_changes_something_fails(tmp_path):
    def factory(host):
        r = FakeRunner(host)
        snaps = iter(["a\n", "b\n"])
        r.answers.insert(0, ("readlink /opt/ea-system", lambda: vic.Result(0, next(snaps, "b\n"))))
        return r
    rc = vic.main(["--host", HOST, "--out", str(tmp_path)], runner_factory=factory)
    rep = json.loads(next(tmp_path.glob("*.json")).read_text())
    again = next(s for s in rep["steps"] if s["id"] == "root-again")
    assert again["result"] == "fail" and "changed" in again["note"] and rc == 1


def test_a_second_root_run_that_runs_a_done_step_again_fails(tmp_path):
    runs = iter([FIRST_ROOT, "    steps to run = bot-login, cron\nfailed: bot-login\n"])
    bad = [("root-step.exp", lambda: vic.Result(1, next(runs)))]
    _, rep, _ = _run(tmp_path, overrides=bad)
    again = next(s for s in rep["steps"] if s["id"] == "root-again")
    assert again["result"] == "fail" and "cron" in again["note"]


def test_a_briefing_that_stops_before_any_account_fails(tmp_path):
    bad = [("run-agent.sh morning-briefing",
            lambda: vic.Result(1, "ValueError: seen-messages.json: expected a JSON list\n"))]
    _, rep, _ = _run(tmp_path, overrides=bad)
    row = next(s for s in rep["steps"] if s["id"] == "first-run-briefing")
    assert row["result"] == "fail" and "expected a JSON list" in row["tail"]


def test_a_failed_step_skips_the_steps_that_need_it(tmp_path):
    bad = [("install.sh --no-launch", lambda: vic.Result(1, "pip could not install\n"))]
    rc, rep, _ = _run(tmp_path, overrides=bad)
    results = {s["id"]: s["result"] for s in rep["steps"]}
    assert results["install"] == "fail" and results["setup-mode"] == "skip" and results["root"] == "skip"
    assert rc == 1


def test_a_stop_a_step_does_not_declare_is_a_failure(tmp_path, monkeypatch):
    monkeypatch.setitem(vic.RUNNERS, "install-check",
                        lambda run, step: ("person", "asks a question", vic.Result(1, ""), "x"))
    _, rep, _ = _run(tmp_path)
    row = next(s for s in rep["steps"] if s["id"] == "install-check")
    assert row["result"] == "fail" and "does not declare" in row["note"]


def test_a_machine_with_a_tacitus_install_is_refused_without_disposable(tmp_path):
    found = [('echo "found: $p"', lambda: vic.Result(0, "found: /home/tester/.ea\nfound: the ea-bot account\n"))]
    rc, rep, runner = _run(tmp_path, overrides=found)
    safety = next(s for s in rep["steps"] if s["id"] == "safety")
    assert safety["result"] == "fail" and "/home/tester/.ea" in safety["note"] and "--disposable" in safety["note"]
    assert not any("git clone" in c for c in runner.calls), "nothing runs after the refusal"
    rc, rep, _ = _run(tmp_path / "again", overrides=found, args=("--disposable",))
    assert next(s for s in rep["steps"] if s["id"] == "safety")["result"] == "pass"


@pytest.mark.parametrize("host", ["me@localhost", "me@127.0.0.1", "127.0.0.2", "me@[::1]"])
def test_localhost_is_refused_before_connecting(host, tmp_path):
    made = []
    rc = vic.main(["--host", host, "--out", str(tmp_path)], runner_factory=lambda h: made.append(h))
    assert rc == 2 and not made


def test_this_machine_is_refused_by_name_and_by_machine_id():
    assert vic.refuse_local("me@devbox", {"devbox"}) == "devbox is this machine"
    assert vic.refuse_same_machine({"machine_id": "abc"}, "abc", "")
    assert vic.refuse_same_machine({"hostname": "DevBox"}, "", "devbox")
    assert not vic.refuse_same_machine({"machine_id": "x", "hostname": "vm"}, "abc", "devbox")


def test_reset_needs_disposable(tmp_path):
    made = []
    rc = vic.main(["--host", HOST, "--reset", "--out", str(tmp_path)], runner_factory=lambda h: made.append(h))
    assert rc == 2 and not made


def test_reset_runs_the_family_list_and_checks_nothing_is_left(tmp_path):
    rc, rep, runner = _run(tmp_path, args=("--reset", "--disposable"))
    assert rc == 0 and rep["steps"][-1]["id"] == "reset-check"
    joined = "\n".join(runner.calls)
    assert "userdel -r ea-bot" in joined and "dscl" not in joined


def test_the_reset_removes_claude_codes_socket_folders_before_the_account_goes():
    for name, delete in (("macos", "dscl . -delete /Users/ea-bot"), ("linux", "userdel -r ea-bot")):
        lines = vic.FAMILIES[name]["reset"]
        sock = next(i for i, c in enumerate(lines) if "/tmp/cc-socks-$u" in c and "id -u ea-bot" in c)
        assert "rm -rf /tmp/cc-socks;" in lines[sock]
        assert sock < next(i for i, c in enumerate(lines) if delete in c), name


def test_the_presence_check_reports_a_socket_folder_whose_owner_has_no_account():
    assert "/tmp/cc-socks-*" in vic.PRESENCE and "its owner has no account" in vic.PRESENCE


def test_only_made_up_answers_are_sent(tmp_path):
    data = vic.check_answers(vic.DEFAULT_ANSWERS)
    assert data["work-email"].endswith("@example.org")
    real = tmp_path / "a.json"
    real.write_text(json.dumps({"work-email": "someone@university.edu"}))
    with pytest.raises(SystemExit):
        vic.check_answers(real)
    _, _, runner = _run(tmp_path / "run")
    sent = {k: v for k, v in runner.sent.items() if k.endswith("answers.json")}
    assert list(sent) == ["~/vmcheck/answers.json"]
    assert json.loads(sent["~/vmcheck/answers.json"]) == data


def test_every_target_is_data_with_a_family_and_four_field_prereqs():
    for name, t in vic.TARGETS.items():
        assert t["family"] in vic.FAMILIES, name
        for p in t["prereqs"]:
            assert len(p) == 4 and (p[2] or p[3]), (name, p)
    for fam in vic.FAMILIES.values():
        assert {"reset", "reset_keeps", "services", "service_state", "stat", "owned_files"} <= set(fam)


def test_the_linux_targets_are_the_ones_the_ci_wall_runs_on():
    workflow = ROOT / ".github" / "workflows" / "ci.yml"
    if not workflow.exists():  # an installed tree and the container's copy carry no workflows
        pytest.skip("this copy of the repository has no CI workflow file")
    ci = workflow.read_text()
    legs = set(re.findall(r'"(ubuntu-[0-9.]+|ubuntu-latest)"', ci))
    assert "ubuntu-22.04" in legs and "ubuntu-22.04" in vic.TARGETS
    assert "ubuntu-latest" in legs and "ubuntu-24.04" in vic.TARGETS


def test_the_doc_lists_every_step_id():
    doc = (ROOT / "docs" / "dev" / "vm-install-check.md").read_text()
    for sid in vic.STEP_IDS:
        assert f"`{sid}`" in doc, sid


def test_colored_root_output_is_read_without_its_escapes():
    todo, failed = vic._root_units("    steps to run = bot-login\r\n\x1b[31mfailed: bot-login\x1b[0m\r\n")
    assert todo == {"bot-login"} and failed == {"bot-login"}


def test_the_root_step_names_the_units_that_ran_for_real():
    out = ("Step 1 of 3: the service account\n  the service account: done\n"
           "Step 2 of 3: ea-bot's Claude login\n  ea-bot's Claude login: failed (see above)\n"
           "Step 3 of 3: the cron lines\n  stage-x: done\n  the cron lines: done\n")
    assert vic._root_ran(out) == ["the service account", "the cron lines"]


def test_the_root_steps_note_names_the_python_of_the_tool_calls():
    said = "[services] the assistant's tool calls run /made/up/bin/python3\r\n[services] more\n"
    assert vic._tool_python(said) == "; the assistant's tool calls run /made/up/bin/python3"
    assert vic._tool_python("[services] found no Python outside your home\n") == "; found no Python"
    assert vic._tool_python("nothing about it") == ""


def test_a_tail_drops_spinner_frames_and_sign_in_links():
    tail = vic._tail("✻\n✽\nhttps://claude.ai/oauth/authorize?abc123\nfailed: bot-login\n")
    assert tail == "<sign-in link>\nfailed: bot-login"


def test_the_wall_runs_as_ci_runs_it_and_names_the_files_that_failed(tmp_path):
    out = ("  ✅ test_a.py   3 passed  (1 s)\n  ❌ test_b.py   exit 1: 1 failed  (2 s)\n"
           "  wall: 1/2 files clean in 9 s\n")
    bad = [("run_wall.py", lambda: vic.Result(1, out))]
    _, rep, runner = _run(tmp_path, args=("--wall",), overrides=bad)
    row = next(s for s in rep["steps"] if s["id"] == "wall")
    assert row["result"] == "fail" and row["note"] == "1/2 files clean in 9 s; failed: test_b.py"
    assert "test_b.py" in row["tail"] and "test_a.py" not in row["tail"]
    cmd = next(c for c in runner.calls if "run_wall.py" in c)
    assert "pytest pyyaml" in cmd and "EA_DIR=~/vmcheck/wallhome/ea" in cmd and "HOME=~/vmcheck/wallhome" in cmd


def test_a_failed_early_step_keeps_its_own_lines_in_the_report(tmp_path):
    early = "".join(f"  overlay line {i}\n" for i in range(40))
    out = ("steps to run = service-account, overlay, cron\n"
           "Step 1 of 3: the service account\n  the service account: done\n"
           "Step 2 of 3: the overlay\n" + early +
           "  render refused: no such tree\n  the overlay: failed (see above); the steps after it still run\n"
           "Step 3 of 3: the cron lines\n  the cron lines: done\n"
           + "".join(f"  audit line {i}\n" for i in range(60)) + "failed: overlay\n")
    bad = [("root-step.exp", lambda: vic.Result(1, out))]
    _, rep, _ = _run(tmp_path, overrides=bad)
    row = next(s for s in rep["steps"] if s["id"] == "root")
    assert row["result"] == "fail"
    assert "Step 2 of 3: the overlay" in row["tail"]
    assert "overlay line 0" in row["tail"] and "render refused: no such tree" in row["tail"]
    assert "the service account: done" not in row["tail"]
    assert "overlay line 20" not in row["tail"]           # the middle is left out, and says so
    assert "lines left out" in row["tail"]
    assert row["tail"].rstrip().endswith("failed: overlay") and "audit line 59" in row["tail"]


def test_a_failed_second_root_run_keeps_its_own_lines_in_the_report(tmp_path):
    early = "".join(f"  overlay line {i}\n" for i in range(40))
    bad_out = ("Step 1 of 2: the overlay\n" + early +
               "  render refused: no such tree\n  the overlay: failed (see above)\n"
               "Step 2 of 2: the cron lines\n  the cron lines: done\n"
               + "".join(f"  audit line {i}\n" for i in range(60)) + "failed: overlay\n")
    good_out = "Step 1 of 2: the overlay\n  the overlay: done\nStep 2 of 2: the cron lines\n  the cron lines: done\n"
    answers = iter([vic.Result(0, good_out), vic.Result(1, bad_out)])
    bad = [("root-step.exp", lambda: next(answers))]
    _, rep, _ = _run(tmp_path, overrides=bad)
    first = next(s for s in rep["steps"] if s["id"] == "root")
    row = next(s for s in rep["steps"] if s["id"] == "root-again")
    assert first["result"] == "pass", first
    assert row["result"] == "fail"
    assert "overlay line 0" in row["tail"] and "render refused: no such tree" in row["tail"]
    assert "lines left out" in row["tail"]


def test_many_failed_units_keep_the_first_one_whole_and_mask_sign_in_links():
    out = "".join(f"Step {i} of 8: unit {i}\n" + "".join(f"  unit {i} line {j}\n" for j in range(30))
                  + f"  unit {i}: failed\n" for i in range(1, 9))
    out += "Step 9 of 9: web serve\n  open https://example.test/oauth/abc123 to sign in\n  web serve: failed\n"
    text = vic._head(vic.failed_sections(out))
    assert "Step 1 of 8: unit 1" in text and "unit 1 line 0" in text and "unit 1: failed" in text
    assert "https://example.test/oauth" not in text and "<sign-in link>" in text


def test_a_failed_script_the_audit_names_keeps_its_own_lines():
    out = ("Step 1 of 1: the cron lines\n  the cron lines: done\n"
           "\x1b[1mRunning ssh-deny-resident: stops a login\x1b[0m\n  why it stopped\n"
           "\x1b[31m  ssh-deny-resident: failed (see above)\x1b[0m\n"
           "Running stage-proc-hidepid: hides processes\n  other lines\n  stage-proc-hidepid: done\n"
           "Checking again\n  WARN: x\nfailed: ssh-deny-resident\n")
    text = vic.failed_sections(out)
    assert text.splitlines() == ["Running ssh-deny-resident: stops a login", "  why it stopped",
                                 "  ssh-deny-resident: failed (see above)"]


def test_a_step_that_did_not_fail_adds_no_section():
    out = "Step 1 of 1: the cron lines\n  the cron lines: done\n"
    assert vic.failed_sections(out) == ""
