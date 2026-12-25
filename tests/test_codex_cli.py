#!/usr/bin/env python3
"""preprocessor/codex_cli.py: the one builder for a non-interactive Codex
run, its event parser, its probe, and the eval provider's harness switch.
A fake `codex` on PATH stands in for the real one."""
from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "tests" / "evals"))

import codex_cli as X  # noqa: E402

EVENTS = "\n".join([
    json.dumps({"type": "thread.started", "thread_id": "t1"}),
    json.dumps({"type": "item.completed", "item": {"id": "i0", "type": "error",
                "message": "Ignoring unknown `features` requirement from requirements layers: x"}}),
    json.dumps({"type": "turn.started"}),
    json.dumps({"type": "item.completed", "item": {"id": "i1", "type": "agent_message",
                "text": "Running it."}}),
    json.dumps({"type": "item.completed", "item": {"id": "i2", "type": "command_execution",
                "command": "/bin/bash -c 'python3 x/ledger.py list'", "aggregated_output": "[]\n",
                "exit_code": 0, "status": "completed"}}),
    json.dumps({"type": "item.completed", "item": {"id": "i3", "type": "file_change",
                "changes": [{"path": "/tmp/x/out.txt", "kind": "add"}], "status": "completed"}}),
    json.dumps({"type": "item.completed", "item": {"id": "i4", "type": "agent_message",
                "text": ":sunny: *Morning Briefing*"}}),
    json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 2}}),
]) + "\n"


@pytest.fixture(autouse=True)
def own_codex_home(tmp_path, monkeypatch):
    """The account's Codex folder, empty; no run here reads the real one."""
    home = tmp_path / "codex-home"
    home.mkdir()
    (home / "config.toml").write_text("")
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setattr(X, "_unknown_features", {})
    return home


def _fake_codex(tmp_path: Path, body: str) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    f = bin_dir / "codex"
    f.write_text("#!/bin/sh\n" + body)
    f.chmod(f.stat().st_mode | stat.S_IEXEC)
    return f


def test_build_puts_the_prompt_on_stdin_and_names_the_sandbox(tmp_path):
    cmd = X.build(cwd=tmp_path, model="m1", sandbox="workspace-write", add_dirs=[tmp_path / "s"],
                  last_message_file=tmp_path / "last")
    assert cmd[1:3] == ["exec", "--skip-git-repo-check"]
    assert cmd[-1] == "-" and "--json" in cmd and "--ephemeral" in cmd
    assert cmd[cmd.index("--sandbox") + 1] == "workspace-write"
    assert cmd[cmd.index("-C") + 1] == str(tmp_path)
    assert cmd[cmd.index("-m") + 1] == "m1"
    assert cmd[cmd.index("--add-dir") + 1] == str(tmp_path / "s")
    assert cmd[cmd.index("-o") + 1] == str(tmp_path / "last")
    with pytest.raises(ValueError):
        X.build(cwd=tmp_path, sandbox="danger-full-access")


def _config(cmd: list[str]) -> list[str]:
    return [cmd[i + 1] for i, a in enumerate(cmd) if a == "-c"]


def test_on_a_mac_a_command_gets_no_login_shell(tmp_path, monkeypatch):
    """A login shell on macOS puts /usr/bin, and its Python 3.9, before the
    PATH the run was given."""
    monkeypatch.setattr(X.sys, "platform", "darwin")
    assert "allow_login_shell=false" in _config(X.build(cwd=tmp_path))
    monkeypatch.setattr(X.sys, "platform", "linux")
    assert not any("login_shell" in c for c in _config(X.build(cwd=tmp_path)))


def test_a_run_given_a_temp_dir_writes_no_shared_one(tmp_path):
    """The sandbox makes empty guard folders (`.git` among them) in each
    folder a run may write and can leave them behind; in /tmp an empty
    `.git` makes every user's run below it a project's. A run given its
    own temp dir writes neither /tmp nor $TMPDIR, writes that dir, and its
    commands get it as TMPDIR, TMP and TEMP."""
    own = tmp_path / "own tmp"
    cmd = X.build(cwd=tmp_path, sandbox="workspace-write", add_dirs=[tmp_path / "s"], tmp_dir=own)
    roots = [cmd[i + 1] for i, a in enumerate(cmd) if a == "--add-dir"]
    assert roots == [str(tmp_path / "s"), str(own)]
    conf = _config(cmd)
    assert "sandbox_workspace_write.exclude_slash_tmp=true" in conf
    assert "sandbox_workspace_write.exclude_tmpdir_env_var=true" in conf
    for var in ("TMPDIR", "TMP", "TEMP"):
        assert f"shell_environment_policy.set.{var}={json.dumps(str(own))}" in conf
    assert cmd.index("--sandbox") < cmd.index("-c") and cmd[-1] == "-"
    again = X.build(cwd=tmp_path, sandbox="workspace-write", add_dirs=[own], tmp_dir=own)
    assert [a for a in again if a == "--add-dir"] == ["--add-dir"], "named once"
    resumed = X.build(cwd=tmp_path, sandbox="workspace-write", add_dirs=[tmp_path / "s"], tmp_dir=own,
                      resume="t1")
    conf = _config(resumed)
    assert any(c.startswith("sandbox_workspace_write.writable_roots=[") and json.dumps(str(own)) in c for c in conf)
    assert "sandbox_workspace_write.exclude_slash_tmp=true" in conf
    for plain in (X.build(cwd=tmp_path, sandbox="workspace-write", add_dirs=[tmp_path / "s"]),
                  X.build(cwd=tmp_path, sandbox="read-only", tmp_dir=own)):
        assert not [c for c in _config(plain) if "exclude_" in c or "TMP" in c.split("=")[0]], \
            "no temp dir named, the defaults stand"
        assert str(own) not in plain, "a read-only run writes nowhere"


def test_run_passes_the_temp_dir_to_the_command(tmp_path, monkeypatch):
    args = tmp_path / "args"
    script = ('for a in "$@"; do if [ "$prev" = "-o" ]; then out="$a"; fi; prev="$a"; '
              f'printf "%s\\n" "$a" >> "{args}"; done\n'
              'cat > /dev/null\nprintf "ok" > "$out"\n')
    monkeypatch.setattr(X, "CODEX_BIN", str(_fake_codex(tmp_path, script)))
    res = X.run("hello", cwd=tmp_path, sandbox="workspace-write", tmp_dir=tmp_path / "t", timeout=30)
    assert res["output"] == "ok", res
    seen = args.read_text().splitlines()
    assert seen[seen.index("--add-dir") + 1] == str(tmp_path / "t")
    assert "sandbox_workspace_write.exclude_slash_tmp=true" in seen


def test_parse_events_reads_messages_commands_files_and_drops_the_config_notice():
    p = X.parse_events(EVENTS)
    assert p["messages"] == ["Running it.", ":sunny: *Morning Briefing*"]
    assert p["tool_calls"][0]["tool"] == "Bash"
    assert "ledger.py list" in p["tool_calls"][0]["input"]["command"]
    assert p["files"] == ["/tmp/x/out.txt"]
    assert p["turns"] == 1 and p["usage"]["output_tokens"] == 2
    assert p["errors"] == []
    assert X.parse_events("not json\n")["messages"] == []


def test_run_returns_the_last_message_and_the_tool_calls(tmp_path, monkeypatch):
    script = ('for a in "$@"; do if [ "$prev" = "-o" ]; then out="$a"; fi; prev="$a"; done\n'
              'cat > /dev/null\n'
              f"printf '%s' '{EVENTS.replace(chr(39), chr(39)+chr(34)+chr(39)+chr(34)+chr(39))}'\n"
              'printf ":sunny: *Morning Briefing*" > "$out"\n')
    fake = _fake_codex(tmp_path, script)
    monkeypatch.setattr(X, "CODEX_BIN", str(fake))
    res = X.run("hello", cwd=tmp_path, sandbox="read-only", timeout=30)
    assert res["harness_error"] == "", res
    assert res["output"] == ":sunny: *Morning Briefing*"
    assert res["tool_calls"] and res["num_turns"] == 1 and res["exit_code"] == 0


def _command_event(kind: str, output: str = "") -> str:
    item = {"id": "item_7", "type": "command_execution", "command": "python3 x/scheduling_engine.py propose-meeting",
            "aggregated_output": output, "exit_code": None if kind == "item.started" else 0}
    return json.dumps({"type": kind, "item": item})


def test_clock_command_measures_a_command_from_its_start_to_its_end():
    started, elapsed = {}, {}
    X.clock_command(json.loads(_command_event("item.started")), started, elapsed, 100.0)
    X.clock_command({"type": "item.completed", "item": {"id": "m", "type": "agent_message"}}, started, elapsed, 101.0)
    X.clock_command(json.loads(_command_event("item.completed")), started, elapsed, 166.5)
    assert elapsed == {"item_7": 66.5} and started == {}
    X.clock_command({"type": "item.completed", "item": {"id": "x", "type": "command_execution"}},
                    started, elapsed, 200.0)
    X.clock_command("not an event", started, elapsed, 201.0)
    assert elapsed == {"item_7": 66.5}, "an end with no start is not timed"


def test_parse_events_keeps_the_time_and_a_summary_of_the_whole_output():
    """The output is cut to its end, which drops a solver answer's JSON;
    the caller's summary reads the whole of it first."""
    whole = "{" + "x" * 5000 + "}"
    seen = []

    def summarize(command, output):
        seen.append((command, output))
        return "8 options"
    p = X.parse_events(_command_event("item.completed", whole), elapsed={"item_7": 66.456}, summarize=summarize)
    call = p["tool_calls"][0]
    assert call["elapsed_s"] == 66.46 and call["summary"] == "8 options"
    assert seen == [("python3 x/scheduling_engine.py propose-meeting", whole)]
    assert len(call["output"]) == 2000
    plain = X.parse_events(_command_event("item.completed", "ok"))["tool_calls"][0]
    assert "elapsed_s" not in plain and "summary" not in plain
    for bad in (lambda c, o: None, lambda c, o: 1 / 0):
        assert "summary" not in X.parse_events(_command_event("item.completed", "ok"),
                                               summarize=bad)["tool_calls"][0]


def test_a_streamed_run_times_each_command_and_a_whole_read_does_not(tmp_path, monkeypatch):
    script = ('for a in "$@"; do if [ "$prev" = "-o" ]; then out="$a"; fi; prev="$a"; done\n'
              'cat > /dev/null\n'
              f"printf '%s\\n' '{_command_event('item.started')}'\n"
              'sleep 1\n'
              f"printf '%s\\n' '{_command_event('item.completed', 'done')}'\n"
              'printf "answer" > "$out"\n')
    monkeypatch.setattr(X, "CODEX_BIN", str(_fake_codex(tmp_path, script)))
    res = X.run("hello", cwd=tmp_path, sandbox="read-only", timeout=30, on_event=lambda ev: None)
    assert res["harness_error"] == "", res
    assert 0.9 <= res["tool_calls"][0]["elapsed_s"] < 10, res["tool_calls"]
    whole = X.run("hello", cwd=tmp_path, sandbox="read-only", timeout=30)
    assert whole["tool_calls"] and "elapsed_s" not in whole["tool_calls"][0]


def test_an_advisory_error_item_does_not_fail_a_run_that_answered(tmp_path, monkeypatch):
    events = "\n".join([
        json.dumps({"type": "item.completed", "item": {"id": "e", "type": "error",
                    "message": "Model metadata for `x` not found. Defaulting to fallback metadata"}}),
        json.dumps({"type": "item.completed", "item": {"id": "m", "type": "agent_message",
                    "text": "answer"}}),
        json.dumps({"type": "turn.completed", "usage": {}}),
    ])
    script = ('for a in "$@"; do if [ "$prev" = "-o" ]; then out="$a"; fi; prev="$a"; done\n'
              'cat > /dev/null\n'
              f"printf '%s' '{events}'\n"
              'printf "answer" > "$out"\n')
    fake = _fake_codex(tmp_path, script)
    monkeypatch.setattr(X, "CODEX_BIN", str(fake))
    res = X.run("hello", cwd=tmp_path)
    assert res["harness_error"] == "" and res["output"] == "answer"
    assert res["warnings"] and "Model metadata" in res["warnings"][0]
    # The same advisory with no answer is a harness error.
    fake = _fake_codex(tmp_path, 'cat > /dev/null\n' + f"printf '%s' '{events.splitlines()[0]}'\n")
    res = X.run("hello", cwd=tmp_path)
    assert res["harness_error"].startswith("codex error")


def test_a_turn_cut_short_is_no_answer_though_it_left_a_progress_note(tmp_path, monkeypatch):
    note = json.dumps({"type": "item.completed", "item": {"id": "m", "type": "agent_message",
                       "text": "I will make the draft next."}})
    failed = json.dumps({"type": "turn.failed", "error": {"message": "usage limit reached"}})
    out = 'for a in "$@"; do if [ "$prev" = "-o" ]; then out="$a"; fi; prev="$a"; done\ncat > /dev/null\n'
    # The turn says it failed.
    fake = _fake_codex(tmp_path, out + f"printf '%s\\n' '{note}' '{failed}'\n"
                       'printf "I will make the draft next." > "$out"\nexit 1\n')
    monkeypatch.setattr(X, "CODEX_BIN", str(fake))
    res = X.run("hello", cwd=tmp_path)
    assert res["harness_error"] == "codex turn failed: usage limit reached" and res["output"] == ""
    # The run ends non-zero before any turn completes, and says nothing more.
    _fake_codex(tmp_path, out + f"printf '%s\\n' '{note}'\nexit 1\n")
    res = X.run("hello", cwd=tmp_path)
    assert res["harness_error"] == "codex turn failed: exit 1" and res["output"] == ""


def test_run_reports_a_missing_binary_and_a_silent_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(X, "CODEX_BIN", str(tmp_path / "nope"))
    res = X.run("hello", cwd=tmp_path)
    assert res["exit_code"] == 127 and "not found" in res["harness_error"]
    fake = _fake_codex(tmp_path, "cat > /dev/null\nexit 3\n")
    monkeypatch.setattr(X, "CODEX_BIN", str(fake))
    res = X.run("hello", cwd=tmp_path)
    assert res["harness_error"].startswith("codex exit 3") and res["output"] == ""


def test_probe_wants_the_word_ok(tmp_path, monkeypatch):
    cwd_seen = tmp_path / "cwd-seen"
    ok_script = ('for a in "$@"; do if [ "$prev" = "-o" ]; then out="$a"; fi; '
                 f'if [ "$prev" = "-C" ]; then printf "%s" "$a" > "{cwd_seen}"; fi; prev="$a"; done\n'
                 'cat > /dev/null\nprintf "OK" > "$out"\n')
    fake = _fake_codex(tmp_path, ok_script)
    monkeypatch.setattr(X, "CODEX_BIN", str(fake))
    root = tmp_path / "probe-root"
    root.mkdir(mode=0o700)
    monkeypatch.setattr(X, "probe_root", lambda: root)
    ok, _detail = X.probe(timeout=30)
    assert ok
    assert Path(cwd_seen.read_text()).parent == root, "the probe starts in a folder under probe_root"
    assert list(root.iterdir()) == [], "and removes it after"
    _fake_codex(tmp_path, ok_script.replace('printf "OK"', 'printf "nah"'))
    ok, detail = X.probe(timeout=30)
    assert not ok and "unexpected answer" in detail
    assert X.main(["probe"]) == 1
    (tmp_path / "bin" / "codex").write_text("not a program")
    ok, detail = X.probe(timeout=30)
    assert not ok and "could not start" in detail


def test_the_probe_starts_where_no_other_user_can_plant_a_project(tmp_path, monkeypatch):
    """Codex takes the folder of a `.git` above its working directory for the
    project root and loads the skills in the `.agents` beside it. The probe
    starts in a 0700 folder in this user's passwd home (not $HOME), and is
    refused when another user can write a folder above it."""
    import pwd
    # Another user can write a folder above: refused, and the probe never
    # starts codex.
    shared = tmp_path / "shared"
    (shared / "home").mkdir(parents=True)
    os.chmod(shared / "home", 0o755)
    os.chmod(shared, 0o1777)
    assert X._others_can_write_above(shared / "home" / X.PROBE_DIR_NAME) == f"{shared} is writable by another user"
    with pytest.raises(RuntimeError, match="writable by another user"):
        X.probe_root(home=shared / "home")
    monkeypatch.setattr(X, "binary", lambda: "/usr/bin/codex")
    monkeypatch.setattr(X, "run", lambda *a, **k: pytest.fail("codex started"))
    real_root = X.probe_root
    monkeypatch.setattr(X, "probe_root", lambda: real_root(home=shared / "home"))
    ok, detail = X.probe(timeout=5)
    assert not ok and detail.startswith("probe refused:") and str(shared) in detail
    monkeypatch.setattr(X, "probe_root", real_root)
    # The folders above are the test's to judge from here on (the system
    # temp dir above tmp_path is the host's).
    monkeypatch.setattr(X, "_others_can_write_above", lambda d: "")

    class _Pw:
        pw_dir = str(tmp_path / "pw-home")
    (tmp_path / "pw-home").mkdir(mode=0o755)
    monkeypatch.setenv("HOME", str(tmp_path / "elsewhere"))
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: _Pw())
    root = X.probe_root()
    assert root == tmp_path / "pw-home" / X.PROBE_DIR_NAME and root.stat().st_mode & 0o777 == 0o700
    os.chmod(root, 0o755)
    assert X.probe_root().stat().st_mode & 0o777 == 0o700, "a looser folder is made private again"
    linked = tmp_path / "linked-home"
    (tmp_path / "elsewhere-dir").mkdir()
    linked.mkdir()
    os.symlink(tmp_path / "elsewhere-dir", linked / X.PROBE_DIR_NAME)
    with pytest.raises(RuntimeError, match="not a plain folder"):
        X.probe_root(home=linked)


def test_a_thread_is_started_persistent_and_resumed_with_its_sandbox_restated(tmp_path):
    first = X.build(cwd=tmp_path, sandbox="workspace-write", add_dirs=[tmp_path / "q"], ephemeral=False)
    assert "--ephemeral" not in first and first[1] == "exec" and "resume" not in first
    again = X.build(cwd=tmp_path, sandbox="workspace-write", add_dirs=[tmp_path / "q"], ephemeral=False,
                    resume="01a1-thread", model="m")
    assert again[1:4] == ["exec", "resume", "01a1-thread"] and "--json" in again
    assert "-C" not in again and "--add-dir" not in again and "--sandbox" not in again, "resume takes none of these"
    assert 'sandbox_mode="workspace-write"' in again
    assert f'sandbox_workspace_write.writable_roots=["{tmp_path / "q"}"]' in _config(again)
    assert again[-1] == "-" and again[again.index("-m") + 1] == "m"
    assert X.parse_events(EVENTS)["thread_id"] == "t1"


def test_run_hands_back_the_thread_id_and_passes_resume_through(tmp_path, monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        seen["cwd"] = kw.get("cwd")
        Path(cmd[cmd.index("-o") + 1]).write_text("ok")

        class R:
            returncode = 0
            stdout = EVENTS
            stderr = ""
        return R()
    monkeypatch.setattr(X.subprocess, "run", fake_run)
    monkeypatch.setattr(X, "binary", lambda: "/usr/bin/codex")
    res = X.run("hi", cwd=tmp_path, ephemeral=False, resume="t1")
    assert res["thread_id"] == "t1" and seen["cmd"][1:4] == ["exec", "resume", "t1"]
    assert seen["cwd"] == str(tmp_path), "the resumed thread's root is the process cwd"


def test_the_provider_switches_harness_and_refuses_an_unknown_one(tmp_path, monkeypatch, walks_stop_at_tmp_path):
    import provider
    monkeypatch.setenv("EA_EVAL_SCRATCH", str(tmp_path / "scratch"))
    monkeypatch.setattr(provider, "_ancestors_owner_only", lambda d: "")
    fixture = tmp_path / "f.json"
    fixture.write_text(json.dumps({"_meta": {"id": "x"}, "briefing": {}, "ledger_entries": []}))
    r = provider.call_api("p", {"config": {"mode": "full", "harness": "gemini"}},
                          {"vars": {"fixture_path": str(fixture)}})
    assert "unknown harness" in r["metadata"]["harness_error"]
    seen = {}
    monkeypatch.setattr(provider, "_invoke_codex",
                        lambda *a, **k: seen.update(called=True) or
                        {"output": "x", "tool_calls": [], "exit_code": 0, "duration_s": 0.1,
                         "harness_error": ""})
    monkeypatch.setattr(provider, "_setup_test_env",
                        lambda fixture, tmpdir: {"tmpdir": str(tmpdir), "briefing": str(tmpdir / "b"),
                                                 "ledger_db": str(tmpdir / "l.db"),
                                                 "state_dir": str(tmpdir)})
    monkeypatch.setattr(provider, "_read_ledger_state", lambda p: [])
    r = provider.call_api("p", {"config": {"mode": "full", "harness": "codex"}},
                          {"vars": {"fixture_path": str(fixture)}})
    assert seen.get("called") and r["metadata"]["harness"] == "codex"


def test_the_codex_prompt_carries_the_core_and_the_shared_framing(tmp_path, monkeypatch):
    import provider
    captured = {}

    def fake_run(prompt, **kw):
        captured["prompt"] = prompt
        captured["kw"] = kw
        return {"output": "ok", "tool_calls": [], "exit_code": 0, "duration_s": 0.1,
                "harness_error": "", "num_turns": 1, "usage": {}, "files": [], "stderr": ""}

    monkeypatch.setattr(X, "run", fake_run)
    # A host where this user cannot read the resident's space (a dev box,
    # CI); elsewhere the provider refuses the codex harness.
    monkeypatch.setattr(provider, "resident_space_readable", lambda: False)
    env_paths = {"tmpdir": str(tmp_path), "briefing": str(tmp_path / "b.json"),
                 "ledger_db": str(tmp_path / "l.db"), "state_dir": str(tmp_path),
                 "config_dir": str(tmp_path / "config")}
    res = provider._invoke_codex(env_paths, "morning-briefing", "", 60)
    assert res["output"] == "ok"
    p = captured["prompt"]
    assert p.startswith("# Operating instructions (CLAUDE.md)")
    assert "Execute the following skill instructions" in p and "Begin now." in p
    assert "You are Codex" in p
    assert captured["kw"]["sandbox"] == "workspace-write"
    assert captured["kw"]["cwd"] == str(tmp_path)
    assert captured["kw"]["env"]["EA_DIR"] == str(tmp_path)
    assert captured["kw"]["tmp_dir"] == tmp_path / "tmp" and (tmp_path / "tmp").is_dir(), \
        "the run's temp dir is its own, never /tmp"


def test_run_streams_each_event_when_asked_and_reads_the_same_result(tmp_path, monkeypatch):
    """With on_event the run is read line by line, every JSONL event handed
    over as it arrives, and the result is what the whole-read run gives."""
    script = ('for a in "$@"; do if [ "$prev" = "-o" ]; then out="$a"; fi; prev="$a"; done\n'
              'cat > /dev/null\n'
              f"printf '%s' '{EVENTS.replace(chr(39), chr(39)+chr(34)+chr(39)+chr(34)+chr(39))}'\n"
              'printf ":sunny: *Morning Briefing*" > "$out"\n')
    fake = _fake_codex(tmp_path, script)
    monkeypatch.setattr(X, "CODEX_BIN", str(fake))
    seen = []
    res = X.run("hello", cwd=tmp_path, sandbox="read-only", timeout=30, on_event=seen.append)
    assert res["harness_error"] == "", res
    assert res["output"] == ":sunny: *Morning Briefing*" and res["tool_calls"] and res["exit_code"] == 0
    assert any(e.get("type") == "item.completed" for e in seen), "the events arrived as they were printed"
    assert [e.get("type") for e in seen] == [json.loads(l)["type"] for l in EVENTS.splitlines() if l.strip()]


def test_the_caller_can_terminate_a_live_codex_process(tmp_path):
    fake = _fake_codex(tmp_path, "read -r prompt\n")
    seen = []

    def stop(proc):
        seen.append(proc.pid)
        proc.terminate()
        proc.wait(timeout=5)

    result = X.run("hello", cwd=tmp_path, codex_bin=str(fake), on_process=stop, timeout=10)
    assert len(seen) == 1
    assert result["exit_code"] == -15 and not result["output"]


def test_build_turns_on_live_web_search_only_when_asked(tmp_path):
    base = X.build(cwd=tmp_path)
    on = X.build(cwd=tmp_path, search=True)
    assert [c for c in _config(base) if "web_search" in c] == ['web_search="disabled"']
    assert [c for c in _config(on) if "web_search" in c] == ['web_search="live"']


def _limits(cmd, *, roots, cwd, search="disabled"):
    """Every limit a command line must state, whatever the run is."""
    conf = _config(cmd)
    assert "sandbox_workspace_write.network_access=false" in conf
    stated = [c for c in conf if "writable_roots" in c]
    assert stated == ([] if roots is None else [f"sandbox_workspace_write.writable_roots={json.dumps(roots)}"])
    assert 'approval_policy="never"' in conf and "--ignore-rules" in cmd and "notify=[]" in conf
    assert f'web_search="{search}"' in conf
    assert [c for c in conf if c.startswith("projects=")] == [
        f'projects={{{json.dumps(str(cwd))}={{trust_level="untrusted"}}}}']
    assert [cmd[i + 1] for i, a in enumerate(cmd) if a == "--disable"][:4] == ["apps", "plugins", "hooks", "memories"]


@pytest.mark.parametrize("resume", ["", "t1"])
def test_every_command_line_states_its_limits_a_resumed_one_too(tmp_path, resume):
    cwd = tmp_path.resolve()
    _limits(X.build(cwd=cwd, resume=resume), roots=None, cwd=cwd)
    _limits(X.build(cwd=cwd, sandbox="workspace-write", resume=resume), roots=[], cwd=cwd)
    _limits(X.build(cwd=cwd, sandbox="workspace-write", add_dirs=[cwd / "s"], tmp_dir=cwd / "t", search=True,
                    resume=resume, disable=("shell_tool",)),
            roots=[str(cwd / "s"), str(cwd / "t")], cwd=cwd, search="live")


def test_a_working_folder_behind_a_link_is_named_both_ways(tmp_path):
    real, link = tmp_path.resolve() / "real", tmp_path.resolve() / 'a "link"'
    real.mkdir()
    link.symlink_to(real)
    projects = [c for c in _config(X.build(cwd=link)) if c.startswith("projects=")]
    assert projects == [f'projects={{{json.dumps(str(link))}={{trust_level="untrusted"}}, '
                        f'{json.dumps(str(real))}={{trust_level="untrusted"}}}}']


ARGS_SCRIPT = ('for a in "$@"; do if [ "$prev" = "-o" ]; then out="$a"; fi; prev="$a"; '
               'printf "%s\\n" "$a" >> "{args}"; done\ncat > /dev/null\nprintf "ok" > "$out"\n')


def _run_args(tmp_path, monkeypatch, **kw) -> list[str]:
    args = tmp_path / "args"
    args.unlink(missing_ok=True)
    monkeypatch.setattr(X, "CODEX_BIN", str(_fake_codex(tmp_path, ARGS_SCRIPT.format(args=args))))
    res = X.run("hello", cwd=tmp_path, timeout=30, **kw)
    assert res["output"] == "ok", res
    return args.read_text().splitlines()


def test_a_run_starts_none_of_the_accounts_mcp_servers_and_keeps_its_model(tmp_path, monkeypatch, own_codex_home):
    pytest.importorskip("tomllib")
    (own_codex_home / "config.toml").write_text(
        'model = "m"\n[mcp_servers.demo]\ncommand = "x"\n[mcp_servers."a b"]\nurl = "https://example.org"\n')
    seen = _run_args(tmp_path, monkeypatch)
    assert 'mcp_servers={"a b"={enabled=false}, "demo"={enabled=false}}' in seen
    assert "--ignore-user-config" not in seen, "the model and the provider come from it"


def test_a_run_leaves_out_a_config_it_cannot_read(tmp_path, monkeypatch, own_codex_home):
    conf = own_codex_home / "config.toml"
    assert "--ignore-user-config" not in _run_args(tmp_path, monkeypatch)
    conf.write_bytes(b"model = \xff\n")
    assert "--ignore-user-config" in _run_args(tmp_path, monkeypatch)
    conf.unlink()
    assert "--ignore-user-config" in _run_args(tmp_path, monkeypatch, resume="t1")
    monkeypatch.setitem(sys.modules, "tomllib", None)    # Python 3.10 has none
    conf.write_text('model = "m"\n')
    assert "--ignore-user-config" not in _run_args(tmp_path, monkeypatch)
    conf.write_text('[mcp_servers.demo]\ncommand = "x"\n')
    assert "--ignore-user-config" in _run_args(tmp_path, monkeypatch)


def test_the_config_read_is_the_one_the_run_uses(tmp_path, monkeypatch):
    import resident_io
    monkeypatch.setenv("EA_BOT_HOME", str(tmp_path / "bot"))
    bot = X.config_path(["sudo", "-u", "bot", "env"])
    assert bot == tmp_path / "bot" / ".codex" / "config.toml"
    assert X.config_path() == tmp_path / "codex-home" / "config.toml"
    assert X.config_path(env={"HOME": "/h"}) == Path("/h/.codex/config.toml")
    read = []
    monkeypatch.setattr(resident_io, "read_bytes", lambda p: read.append(p) or b"")
    assert X.config_servers(bot, resident=True) == [] and read == [bot], "with the resident's own access"
    assert X.config_servers(X.config_path()) == [] and read == [bot]


def test_a_codex_without_a_feature_runs_without_that_name(tmp_path, monkeypatch, capsys):
    """An older or newer Codex stops at a feature name it does not have,
    before the turn. The run goes on without it, and the next run leaves
    it out at once."""
    count = tmp_path / "count"
    script = (f'printf x >> "{count}"\n'
              'for a in "$@"; do\n'
              '  if [ "$prev" = "--disable" ]; then case "$a" in hooks|computer_use)\n'
              '    echo "Error: Unknown feature flag: $a" >&2; exit 1;; esac; fi\n'
              '  if [ "$prev" = "-o" ]; then out="$a"; fi; prev="$a"; done\n'
              'cat > /dev/null\nprintf "ok" > "$out"\n')
    monkeypatch.setattr(X, "CODEX_BIN", str(_fake_codex(tmp_path, script)))
    assert X.run("hello", cwd=tmp_path, disable=("computer_use",), timeout=30)["output"] == "ok"
    assert count.read_text() == "xxx" and "no feature 'hooks'" in capsys.readouterr().err
    seen = []
    assert X.run("hello", cwd=tmp_path, disable=("computer_use",), timeout=30, on_event=seen.append)["output"] == "ok"
    assert count.read_text() == "xxxx", "known from the run before"


def test_a_codex_that_stops_at_another_name_is_not_started_again(tmp_path, monkeypatch):
    count = tmp_path / "count"
    script = f'printf x >> "{count}"\necho "Error: Unknown feature flag: other" >&2\nexit 1\n'
    monkeypatch.setattr(X, "CODEX_BIN", str(_fake_codex(tmp_path, script)))
    res = X.run("hello", cwd=tmp_path, timeout=30)
    assert "Unknown feature flag: other" in res["harness_error"] and count.read_text() == "x"


def test_a_hosted_web_search_is_kept_in_the_trace_as_a_read():
    events = "\n".join([
        json.dumps({"type": "item.completed", "item": {"id": "i1", "type": "web_search",
                                                        "query": "example energy contact"}}),
        json.dumps({"type": "item.completed", "item": {"id": "i2", "type": "command_execution",
                                                        "command": "python3 x/ledger.py get --id a",
                                                        "aggregated_output": "row", "exit_code": 0}}),
        json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 2}}),
    ])
    p = X.parse_events(events)
    assert [c["tool"] for c in p["tool_calls"]] == ["web_search", "Bash"]
    assert p["tool_calls"][0]["input"] == {"query": "example energy contact"}
    assert p["tool_calls"][0]["output"] == "" and p["tool_calls"][0]["exit_code"] is None


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
