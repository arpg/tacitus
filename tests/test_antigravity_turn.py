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
        assert kwargs == {"run_id": "run", "env": {"EA_ROOM_ID": "room"}}
        return {"output": "I checked the ledger."}

    def resume(prompt):
        raise AssertionError("An Antigravity reply has no Claude session to resume")

    monkeypatch.setattr(agy, "run_check", verify)
    runner = reply_check_pass.runner_for("antigravity", resume=resume, run_id="run",
                                         env={"EA_ROOM_ID": "room"})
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
    assert sandbox_proof.state(good, now=t - 60) == "probe"                     # a record from the future
    bad = {"ok": False, "at": t}
    assert sandbox_proof.state(bad, now=t + 60) == "fail"
    assert sandbox_proof.state(bad, now=t + sandbox_proof.RETRY_S + 1) == "probe"
    assert sandbox_proof.state(None) == "probe"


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
