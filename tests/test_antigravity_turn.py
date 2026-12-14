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
