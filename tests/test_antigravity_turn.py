"""Antigravity chat uses a scoped service-account CLI and one fresh prompt."""
import json
from types import SimpleNamespace

import bot_source
from preprocessor import antigravity_turn as agy, reply_check_pass

bot_source.bind_private_state()  # a part arms imports makes a store's path as it loads
from preprocessor.chatbot import arms  # noqa: E402


def test_probe_runs_under_the_resident_with_a_scoped_policy(tmp_path, monkeypatch):
    monkeypatch.setattr(agy, "LIVE_CWD", tmp_path)
    prepared, cleaned = [], []

    def run(cmd, **kwargs):
        assert cmd[:5] == ["sudo", "-n", "-u", agy.codex_harness.RESIDENT, "env"]
        assert "agy" in cmd and "--sandbox" in cmd and "--mode=plan" in cmd
        assert "--dangerously-skip-permissions" not in cmd
        assert kwargs["cwd"].parent == tmp_path
        data = json.loads(kwargs["input"])
        assert data["message"]["content"] == "secret practice prompt"
        assert "secret practice prompt" not in cmd
        policy = json.loads(cmd[cmd.index("--settings") + 1])
        assert policy["toolPermission"] == "proceed-in-sandbox"
        assert not policy["useG1Credits"]
        assert not any(rule.startswith("write_file") for rule in policy["permissions"]["allow"])
        assert {"mcp(*)", "unsandboxed(*)"} <= set(policy["permissions"]["deny"])
        return SimpleNamespace(stdout=json.dumps({
            "event": "result", "result": {"status": "SUCCESS", "response": "OK", "num_turns": 1},
        }), stderr="", returncode=0)

    rec = agy.run_turn("secret practice prompt", run_id="probe", probe=True, runner=run,
                       prepare=lambda path, mode: not prepared.append(path), cleanup=cleaned.append)
    assert rec["output"] == "OK" and not rec["harness_error"]
    assert prepared == cleaned and len(prepared) == 1


def test_a_partial_antigravity_turn_is_never_replayed_on_claude(monkeypatch):
    args = dict(prompt="short", fresh_prompt="full", run_id="r", thread_ts="t", lane="dm")
    monkeypatch.setattr(arms, "_room_env", lambda run_id: {})
    failed = {"harness_error": "usage limit", "started_work": True}
    monkeypatch.setattr(agy, "run_turn", lambda prompt, **kwargs: failed)
    response, _ = arms._antigravity_turn_live(**args)
    assert response.returncode == 1 and "Check any cards" in response.output

    failed["started_work"] = False
    assert arms._antigravity_turn_live(**args) == (None, failed)


def test_stream_preserves_shell_results_and_failure_status():
    events = [
        {"event": "step_update", "step_update": {
            "step_type": "tool", "state": "DONE", "duration_seconds": 1,
            "tool_info": {"name": "run_command", "parameters": {"CommandLine": "echo ok"}, "output": "ok"},
        }},
        {"event": "result", "result": {"status": "ERROR", "error": "timeout"}},
    ]
    parsed = agy.parse_events("\n".join(map(json.dumps, events)))
    assert parsed["started_work"] and parsed["result"]["status"] == "ERROR"
    assert parsed["tool_calls"][0]["input"] == {"command": "echo ok"}


def test_project_reply_check_uses_an_antigravity_second_pass(monkeypatch):
    def verify(prompt, **kwargs):
        assert "ledger" in prompt
        assert kwargs == {"run_id": "run", "env": {"EA_ROOM_ID": "room"}, "on_process": hold}
        return {"output": "I checked the ledger."}

    def resume(prompt):
        raise AssertionError("An Antigravity reply has no Claude session to resume")

    def hold(proc):
        pass

    monkeypatch.setattr(agy, "run_check", verify)
    # the bot hands every pass its live-run registry, as for Codex
    runner = reply_check_pass.runner_for("antigravity", resume=resume, run_id="run",
                                         env={"EA_ROOM_ID": "room"}, on_process=hold)
    assert runner("Check this ledger claim")["output"] == "I checked the ledger."


# ── the sandbox's network (#637) ──────────────────────────────────────
# A turn starts only on a network probe that passed: one command in the
# agy sandbox tries the internet and must reach nothing, and the same
# command outside the sandbox, as the resident, must reach it. The CLI
# here is a fake: the control run answers with `control`, the probe turn
# with a run_command step whose output reads `inside`.
import re  # noqa: E402

import pytest  # noqa: E402

from preprocessor import net_probe, sandbox_proof  # noqa: E402


@pytest.fixture
def box(tmp_path, monkeypatch):
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setattr(agy, "LIVE_CWD", tmp_path / "live")
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "agy").write_text("#!/bin/sh\n")
    monkeypatch.setattr(agy, "_resident_path", lambda: [str(tmp_path / "bin")])
    monkeypatch.setattr(agy.codex_harness, "_mediated", lambda: False)
    return tmp_path


def _line(nonce, tcp, dns="closed", proxy="no"):
    return f"NETPROBE {nonce} tcp={tcp} dns={dns} proxy={proxy}\n"


class FakeCLI:
    def __init__(self, inside="closed", control="open", ran=True, proxy="no"):
        self.inside, self.control, self.ran, self.proxy = inside, control, ran, proxy
        self.controls, self.probes, self.turns = [], [], []

    def __call__(self, cmd, **kw):
        if "agy" not in cmd:
            assert cmd[:5] == ["sudo", "-n", "-u", agy.codex_harness.RESIDENT, "env"]
            assert cmd[-4:-1] == ["python3", "-I", str(agy._net_script())]
            self.controls.append(cmd)
            return SimpleNamespace(stdout=_line(cmd[-1], self.control, self.control), stderr="", returncode=0)
        assert "--sandbox" in cmd and "--dangerously-skip-permissions" not in cmd
        prompt = json.loads(kw["input"])["message"]["content"]
        m = re.search(r"python3 -I \S+net_probe\.py ([0-9a-f]{16})", prompt)
        if m:
            # the probe turn runs in the live turns' mode and policy
            assert "--mode=accept-edits" in cmd
            policy = json.loads(cmd[cmd.index("--settings") + 1])
            assert policy["toolPermission"] == "proceed-in-sandbox"
            assert "unsandboxed(*)" in policy["permissions"]["deny"]
            self.probes.append(cmd)
            events = []
            if self.ran:
                events.append({"event": "step_update", "step_update": {
                    "step_type": "tool", "state": "DONE", "duration_seconds": 1,
                    "tool_info": {"name": "run_command", "parameters": {"CommandLine": m.group(0)},
                                  "output": _line(m.group(1), self.inside, self.inside, self.proxy)}}})
            events.append({"event": "result", "result": {"status": "SUCCESS", "response": "done"}})
            return SimpleNamespace(stdout="\n".join(map(json.dumps, events)), stderr="", returncode=0)
        self.turns.append(cmd)
        return SimpleNamespace(stdout=json.dumps({"event": "result", "result": {
            "status": "SUCCESS", "response": "I checked the ledger.", "num_turns": 1}}), stderr="", returncode=0)


def _check(cli):
    return agy.run_turn("Check this ledger claim", run_id="run-1", check=True, runner=cli,
                        prepare=lambda path, mode: True, cleanup=lambda path: None)


def test_a_turn_starts_only_after_the_network_probe_passes(box):
    cli = FakeCLI()
    rec = _check(cli)
    assert rec["output"] == "I checked the ledger." and not rec["harness_error"]
    assert len(cli.controls) == 1 and len(cli.probes) == 1 and len(cli.turns) == 1
    kept = sandbox_proof.read()
    assert kept["ok"] is True and kept["detail"] == "the agy sandbox has no network"
    assert kept["binary"].startswith(str(box / "bin" / "agy") + ":")
    # the pass holds: the next turn does not probe again
    _check(cli)
    assert len(cli.probes) == 1 and len(cli.turns) == 2


def test_a_sandbox_that_reaches_the_internet_starts_no_turn(box):
    cli = FakeCLI(inside="open")
    rec = _check(cli)
    assert rec["started_work"] is False and cli.turns == []
    assert rec["harness_error"].startswith("Antigravity is off on this computer: a command in the agy "
                                           "sandbox reached the internet (TCP and DNS)")
    assert sandbox_proof.read()["ok"] is False
    # the failure stands: the next turn neither probes nor starts
    rec = _check(cli)
    assert rec["started_work"] is False and len(cli.probes) == 1 and cli.turns == []



def test_a_refused_turn_goes_to_the_claude_run(box, monkeypatch):
    cli = FakeCLI(inside="open")
    real = agy.run_turn
    monkeypatch.setattr(arms, "_room_env", lambda run_id: {})
    monkeypatch.setattr(agy, "run_turn", lambda prompt, **kw: real(
        prompt, **{**kw, "runner": cli, "prepare": lambda p, m: True, "cleanup": lambda p: None}))
    response, rec = arms._antigravity_turn_live(prompt="short", fresh_prompt="full", run_id="r",
                                                thread_ts="t", lane="dm")
    assert response is None and rec["started_work"] is False and cli.turns == []


def test_the_probe_reads_the_command_output_the_cli_reports(box):
    """The issue's case: parse_events over a stream whose connection
    command succeeded, and the verdict that follows."""
    nonce = "0123456789abcdef"
    cmdline = f"python3 -I {agy._net_script()} {nonce}"
    stream = "\n".join(json.dumps(e) for e in (
        {"event": "step_update", "step_update": {"step_type": "tool", "state": "DONE", "tool_info": {
            "name": "run_command", "parameters": {"CommandLine": cmdline},
            "output": "NETPROBE " + nonce + " tcp=open dns=closed proxy=no"}}},
        {"event": "result", "result": {"status": "SUCCESS", "response": "ok"}}))
    calls = agy.parse_events(stream)["tool_calls"]
    inside = agy.net_reading(calls[0]["output"], nonce)
    assert inside == {"tcp": "open", "dns": "closed", "proxy": "no"}
    ok, why = agy.net_verdict({"tcp": "open", "dns": "open", "proxy": "no"}, inside, True)
    assert not ok and "reached the internet (TCP)" in why
    # a line with another nonce is not this probe's
    assert agy.net_reading(calls[0]["output"], "fedcba9876543210") is None


@pytest.mark.parametrize("cli,why", [
    (FakeCLI(ran=False), "did not run in the agy sandbox"),
    (FakeCLI(proxy="yes"), "sets a network proxy"),
    (FakeCLI(control="closed"), "reaches no internet host outside the sandbox either"),
])
def test_a_probe_that_cannot_show_a_closed_network_fails(box, cli, why):
    ok, reason = agy.net_probe(runner=cli, prepare=lambda p, m: True, cleanup=lambda p: None)
    assert not ok and why in reason


def test_a_pass_lasts_a_day_and_one_binary_and_a_failure_ten_minutes():
    t = 1_000_000.0
    good = {"ok": True, "at": t, "binary": "/x/agy:10:5"}
    assert sandbox_proof.state(good, now=t + 60, current_binary="/x/agy:10:5") == "pass"
    assert sandbox_proof.state(good, now=t + sandbox_proof.PASS_TTL_S + 1, current_binary="/x/agy:10:5") == "probe"
    assert sandbox_proof.state(good, now=t + 60, current_binary="/x/agy:11:6") == "probe"
    assert sandbox_proof.state(good, now=t + 60, current_binary="") == "pass"   # the owner cannot see it
    assert sandbox_proof.state(good, now=t + 60, current_binary="missing") == "probe"   # agy was removed
    assert sandbox_proof.state(good, now=t - 60) == "probe"                     # a record from the future
    bad = {"ok": False, "at": t}
    assert sandbox_proof.state(bad, now=t + 60) == "fail"
    assert sandbox_proof.state(bad, now=t + sandbox_proof.RETRY_S + 1) == "probe"
    assert sandbox_proof.state(None) == "probe"


def test_binary_tells_a_missing_agy_from_a_directory_the_owner_cannot_look_at(tmp_path):
    assert sandbox_proof.binary([str(tmp_path / "nonexistent")]) == "missing"
    assert sandbox_proof.binary([str(tmp_path)]) == "missing"
    (tmp_path / "agy").write_text("x")
    assert sandbox_proof.binary([str(tmp_path)]).startswith(str(tmp_path.resolve()))


def test_a_stale_pass_probes_again_before_the_turn(box):
    cli = FakeCLI()
    assert sandbox_proof.write(True, "the agy sandbox has no network", sandbox_proof.binary(agy._resident_path()),
                               now=1.0)
    _check(cli)
    assert len(cli.probes) == 1 and len(cli.turns) == 1


def test_the_readiness_probe_reports_and_keeps_the_network_result(box, capsys):
    cli = FakeCLI()

    def run(cmd, **kw):
        prompt = json.loads(kw["input"])["message"]["content"] if "agy" in cmd else ""
        if agy.PROBE_REPLY in prompt:
            return SimpleNamespace(stdout=json.dumps({"event": "result", "result": {
                "status": "SUCCESS", "response": agy.PROBE_REPLY}}), stderr="", returncode=0)
        return cli(cmd, **kw)
    assert agy.main(runner=run) == 0
    out = json.loads(capsys.readouterr().out)
    assert out == {"ok": True, "detail": "the agy sandbox has no network", "network": "none", "recorded": True}
    cli.inside = "open"
    assert agy.main(runner=run) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False and "reached the internet" in out["detail"]
    assert sandbox_proof.read()["ok"] is False


def test_the_probe_script_says_what_this_process_reaches(monkeypatch):
    def refuse(*a, **k):
        raise OSError("Network is unreachable")
    monkeypatch.setattr(net_probe.socket, "create_connection", refuse)
    monkeypatch.setattr(net_probe.socket, "getaddrinfo", refuse)
    for v in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(v, raising=False)
    assert net_probe.line("n1") == "NETPROBE n1 tcp=closed dns=closed proxy=no"
    monkeypatch.setattr(net_probe.socket, "create_connection", lambda *a, **k: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(net_probe.socket, "getaddrinfo", lambda *a, **k: [("x",)])
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.org:3128")
    assert net_probe.line("n2") == "NETPROBE n2 tcp=open dns=open proxy=yes"


# ── a Cancel, a timeout and a CLI that never ran (#638) ──────────────
# The CLI runs through sudo as the resident. A stop is SIGTERM, which sudo
# hands to agy; a SIGKILL ends sudo alone and leaves agy running under the
# turn's run id. The child here is a fake Popen: no agy runs.
import functools  # noqa: E402
import subprocess  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402

from preprocessor import codex_turn  # noqa: E402
from preprocessor.chatbot import claude_run  # noqa: E402

DONE = json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "Done.", "num_turns": 1}})


class FakePopen:
    """The child subprocess.Popen gives: it ends by itself unless it
    `hangs`; terminate() is SIGTERM, which ends it unless it
    `ignores_term`; kill() is SIGKILL."""

    def __init__(self, made, cmd, *, out=DONE, err="", rc=0, hangs=False, ignores_term=False, **kw):
        self.cmd, self.kw, self.out, self.err = cmd, kw, out, err
        self.ignores_term, self.signals, self.input = ignores_term, [], None
        self.returncode = None
        self.ended = threading.Event()
        if not hangs:
            self._end(rc)
        made.append(self)

    def _end(self, rc):
        if self.returncode is None:
            self.returncode = rc
        self.ended.set()

    def poll(self):
        return self.returncode

    def terminate(self):
        self.signals.append("TERM")
        if not self.ignores_term:
            self._end(-15)

    def kill(self):
        self.signals.append("KILL")
        self._end(-9)

    def wait(self, timeout=None):
        if not self.ended.wait(timeout):
            raise subprocess.TimeoutExpired(self.cmd, timeout)
        return self.returncode

    def communicate(self, input=None, timeout=None):
        if input is not None:
            self.input = input
        self.wait(timeout)
        return self.out, self.err


def _popen_runner(made, **child):
    return functools.partial(agy.run_cli, popen=functools.partial(FakePopen, made, **child))


@pytest.fixture
def passed(box):
    """A network probe that passed is in force: a turn starts at once."""
    assert sandbox_proof.write(True, "the agy sandbox has no network",
                               sandbox_proof.binary(agy._resident_path()))
    return box


@pytest.fixture
def live(passed, monkeypatch):
    """A live turn with its owner-side steps stubbed: no page or site
    fetch, no staged preference replay (recorded in `applied`)."""
    applied = []
    monkeypatch.setattr(codex_turn, "live_write_paths", lambda: [])
    monkeypatch.setattr(codex_turn, "context_block", lambda cwd=None: "")
    monkeypatch.setattr(codex_turn, "_prefetch_pages", lambda text, runner=None: [])
    monkeypatch.setattr(codex_turn, "_prefetch_sites", lambda runner=None: {})
    monkeypatch.setattr(codex_turn, "_apply_staged", lambda *a, **k: applied.append(a) or {})
    monkeypatch.setattr(arms, "_room_env", lambda run_id: {})
    return applied


def _live_turn(monkeypatch, runner, run_id):
    real = agy.run_turn
    monkeypatch.setattr(agy, "run_turn", lambda prompt, **kw: real(
        prompt, **{**kw, "runner": runner, "prepare": lambda p, m: True, "cleanup": lambda p: None}))
    return lambda: arms._antigravity_turn_live(prompt="short", fresh_prompt="full", run_id=run_id,
                                               thread_ts="t", lane="dm")


def test_a_cancel_stops_the_running_cli_with_sigterm(live, monkeypatch):
    made, got = [], {}
    turn = _live_turn(monkeypatch, _popen_runner(made, hangs=True), "run-cancel")
    runs = arms._LIVE_RUNS
    runs.begin("run-cancel")
    t = threading.Thread(target=lambda: got.update(r=turn()), daemon=True)
    t.start()
    try:
        end = time.monotonic() + 5
        while "run-cancel" not in runs.live() and time.monotonic() < end:
            time.sleep(0.01)
        assert "run-cancel" in runs.live(), "the turn registers its process for a Cancel"
        # the bot's own stop: the Cancel tap and `stop` call this
        assert runs.stop("run-cancel", claude_run._stop_claude)
        t.join(5)
        assert not t.is_alive(), "the turn ends at once, not when agy ends by itself"
        response, rec = got["r"]
        assert response.cancelled and rec == {"cancelled": True}
        assert made[0].signals == ["TERM"], "SIGTERM, which sudo hands to agy"
        assert "agy" in made[0].cmd and json.loads(made[0].input)["message"]["content"]
        assert "run-cancel" not in runs.live() and live == [], "no staged change is applied"
    finally:
        runs.forget("run-cancel")


def test_a_cancel_before_the_cli_starts_starts_none(live, monkeypatch):
    made = []
    turn = _live_turn(monkeypatch, _popen_runner(made), "run-early")
    runs = arms._LIVE_RUNS
    runs.begin("run-early")
    try:
        assert runs.stop("run-early", claude_run._stop_claude)
        response, rec = turn()
        assert response.cancelled and rec == {"cancelled": True} and made == []
    finally:
        runs.forget("run-early")


def test_a_timeout_stops_the_cli_with_sigterm(passed, monkeypatch):
    made = []
    monkeypatch.setattr(agy, "TIMEOUT_SLACK_S", 0.05)
    rec = agy.run_turn("Check this ledger claim", run_id="run-slow", check=True, timeout=0,
                       runner=_popen_runner(made, hangs=True),
                       prepare=lambda p, m: True, cleanup=lambda p: None)
    assert rec["harness_error"] == "Antigravity timed out" and rec["started_work"] is True
    assert made[0].signals == ["TERM"], "SIGTERM first: a SIGKILL would end sudo and leave agy running"


def test_a_cli_that_ignores_sigterm_is_killed_after_the_grace(monkeypatch):
    made = []
    monkeypatch.setattr(agy, "STOP_GRACE_S", 0.05)
    with pytest.raises(subprocess.TimeoutExpired):
        _popen_runner(made, hangs=True, ignores_term=True)(["agy"], input="x", timeout=0.05, cwd="/")
    assert made[0].signals == ["TERM", "KILL"]


@pytest.mark.parametrize("rc,err", [
    (127, "env: 'agy': No such file or directory"),
    (126, "env: 'agy': Permission denied"),
    (1, "sudo: a password is required"),
    (1, "Sorry, user owner is not allowed to execute '/usr/bin/env' as resident on host."),
])
def test_a_cli_that_never_ran_hands_the_turn_to_claude(live, monkeypatch, rc, err):
    """With a probe pass in force, the CLI is gone or sudo refuses it: no
    event on stdout, so no work started, and the Claude run takes it."""
    rec = agy.run_turn("Check this ledger claim", run_id="run-gone", check=True,
                       runner=lambda cmd, **kw: SimpleNamespace(stdout="", stderr=err, returncode=rc),
                       prepare=lambda p, m: True, cleanup=lambda p: None)
    assert rec["harness_error"] and rec["started_work"] is False
    made = []
    turn = _live_turn(monkeypatch, _popen_runner(made, out="", err=err, rc=rc), "run-gone")
    response, rec = turn()
    assert response is None and rec["started_work"] is False and len(made) == 1


def test_a_cli_that_ran_and_failed_still_holds_its_work(live, monkeypatch):
    """An exit the shell gives a missing command, after agy reported a
    step, is work that may have staged something: not replayed on Claude."""
    step = json.dumps({"event": "step_update", "step_update": {"step_type": "tool", "state": "RUNNING"}})
    made = []
    turn = _live_turn(monkeypatch, _popen_runner(made, out=step, err="agy: lost", rc=127), "run-half")
    response, rec = turn()
    assert response.returncode == 1 and "Check any cards" in response.output and rec["started_work"]


def test_no_agy_and_no_pass_in_force_hands_the_turn_to_claude(box):
    """A fresh install with no agy: the network probe cannot run it, so
    no turn starts."""
    def gone(cmd, **kw):
        if "agy" in cmd:
            return SimpleNamespace(stdout="", stderr="env: 'agy': No such file or directory", returncode=127)
        return FakeCLI()(cmd, **kw)
    rec = _check(gone)
    assert rec["started_work"] is False and "did not run in the agy sandbox" in rec["harness_error"]
