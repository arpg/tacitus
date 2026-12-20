#!/usr/bin/env python3
"""The deploy hook restarts the bot only when code the running process
holds in memory changed. Everything else (skills, docs, CLAUDE.md, config
templates, agent definitions) is read per dispatch from the deployed tree."""

import os
import re
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOOK = ROOT / ".githooks" / "post-commit"
sys.path.insert(0, str(ROOT / "tests"))
import host_tools  # noqa: E402


def _pattern() -> str:
    m = re.search(r"grep -E '(\^\(.*?\)\$)'", HOOK.read_text())
    assert m, "runtime pattern not found in the hook"
    return m.group(1)


def _restarts(files: list[str]) -> bool:
    r = subprocess.run(["grep", "-E", _pattern()], input="\n".join(files) + "\n",
                       capture_output=True, text=True)
    return bool(r.stdout.strip())


def test_docs_skills_and_config_do_not_restart():
    assert not _restarts(["docs/ARCHITECTURE.md", "CLAUDE.md", "skills/morning-briefing.md",
                          "config/ea-config.json", ".claude/agents/email-author.md",
                          "tests/test_bot_wiring.py", "docs/SETUP.md"])


def test_runtime_code_restarts():
    assert _restarts(["docs/ARCHITECTURE.md", "ea-chat-bot.py"])
    assert _restarts(["preprocessor/draft_events.py"])
    assert _restarts(["scripts/disallowed-tools.txt"])
    assert _restarts(["scripts/disallowed-tools.no-drafting.txt"])
    assert _restarts(["requirements.txt"])
    # The chat layer the bot holds in memory lives in the botcore package.
    assert _restarts(["botcore/botcore/chat/web_frontend.py"])
    assert not _restarts(["botcore/README.md", "botcore/tests/test_standalone.py"])


def test_the_macos_deploy_and_the_sentinel_restart_on_the_same_files():
    pat = _pattern()
    mac = (ROOT / "deploy" / "macos" / "deploy.sh").read_text()
    assert f"grep -qE '{pat}'" in mac
    sys.path.insert(0, str(ROOT / "preprocessor"))
    import sentinel
    assert sentinel._RUNTIME_PATTERN_FALLBACK == pat


def test_hook_diffs_from_the_commit_the_copy_ran_not_the_last_commit_only():
    # A pull fast-forwards several commits and fires post-merge once; the
    # restart decision must see every commit since the deployed copy's
    # previous head, else runtime code in all but the last is missed.
    hook = HOOK.read_text()
    assert "HEAD~1 HEAD" not in hook
    assert hook.count('"${OLD_HEAD:-HEAD~1}" HEAD') == 2
    assert hook.index('OLD_HEAD="$(deploy_git rev-parse HEAD') < hook.index('deploy_git fetch "$REPO_ROOT" HEAD')
    assert hook.index('deploy_git fetch "$REPO_ROOT" HEAD') < hook.index("RUNTIME_CHANGED=")


def test_the_running_commit_matches_whatever_length_its_short_id_has():
    hook = HOOK.read_text()
    fn = re.search(r"same_commit\(\) \{.*?\n        \}", hook, re.S)
    assert fn and 'same_commit "$DEPLOYED_FULL" "$INSTANCE_COMMIT"' in hook
    full = "0123456789abcdef0123456789abcdef01234567"
    def same(stamp):
        return subprocess.run(["bash", "-c", fn.group(0) + '\nsame_commit "$1" "$2"', "x", full, stamp]).returncode == 0
    assert same(full[:7]) and same(full[:8]) and same(full[:12]) and same(full)
    assert not same("") and not same(full[:6]) and not same("0123456f") and not same("zzzzzzz")


def test_hook_waits_for_an_idle_bot_before_restarting():
    hook = HOOK.read_text()
    i = hook.index("RUNTIME_CHANGED=")
    j = hook.index('systemctl restart "$BOT_UNIT.service"')
    assert i < hook.index("bot-inflight.json") < j
    assert subprocess.run(["bash", "-n", str(HOOK)]).returncode == 0


# The tool gateway, an owner USER unit, restarts when preprocessor code
# changed, then must answer its status verb. systemctl, python3 and sleep
# are stubs; each stub logs its call.
GW_SYSTEMCTL = """#!/bin/sh
echo "systemctl $* rt=$XDG_RUNTIME_DIR" >> "$GW_LOG"
case "$GW_LOAD" in
  nobus) echo "Failed to connect to bus: No medium found" >&2; exit 1 ;;
esac
case "$*" in
  *"show -p LoadState"*) echo "$GW_LOAD" ;;
  *"show -p Environment"*) echo "$GW_ENV" ;;
  *is-active*) echo "$GW_ACTIVE"; [ "$GW_ACTIVE" = active ] ;;
  *restart*) [ "$GW_RESTART" = ok ] || { echo "Failed to restart ea-tool-gateway.service: Unit failed." >&2; exit 1; } ;;
esac
"""
GW_PYTHON = """#!/bin/sh
echo "python3 $*" >> "$GW_LOG"
port=3070
while [ $# -gt 0 ]; do [ "$1" = --port ] && port="$2"; shift; done
if [ "$GW_UP" = 1 ]; then echo "{\\"ok\\": true, \\"port\\": $port, \\"up\\": true}"
else echo "{\\"up\\": false, \\"port\\": $port, \\"error\\": \\"refused\\"}"; fi
"""


def _gateway(changed: str, *, load="loaded", active="active", restart="ok", up="1",
             env="HOME=/home/someone EA_DIR=/home/resident/.ea", unit_file=False,
             live_tree=True) -> tuple[str, list[str], Path]:
    """Run the hook's restart_tool_gateway on `changed` with stubbed tools:
    (its output before the next hook line, the tool calls, the base dir)."""
    base = Path(tempfile.mkdtemp(prefix="deploy-gateway-")).resolve()
    live, repo, home = base / "live", base / "repo", base / "home"
    for d in (live, repo / "preprocessor", home):
        d.mkdir(parents=True)
    if live_tree:
        (live / "preprocessor").mkdir()
    if unit_file:
        (home / ".config" / "systemd" / "user").mkdir(parents=True)
        (home / ".config" / "systemd" / "user" / "ea-tool-gateway.service").write_text("[Service]\n")
    log = base / "calls.log"
    log.write_text("")
    fn = re.search(r"^restart_tool_gateway\(\) \{\n.*?^\}\n", HOOK.read_text(), re.M | re.S)
    assert fn, "restart_tool_gateway not found in the hook"
    script = (f"LIVE_DIR={live}\nREPO_ROOT={repo}\n" + fn.group(0)
              + 'restart_tool_gateway "$CHANGED"\necho "[deploy] Done."\n')
    path = host_tools.toolbox(base, {"systemctl": GW_SYSTEMCTL, "python3": GW_PYTHON,
                                     "sleep": "#!/bin/sh\nexit 0\n"},
                              ("grep", "tr", "tail", "cut", "id"))
    run_env = {"PATH": path, "HOME": str(home), "CHANGED": changed, "GW_LOG": str(log),
               "GW_LOAD": load, "GW_ACTIVE": active, "GW_RESTART": restart, "GW_UP": up,
               "GW_ENV": env}
    r = subprocess.run([host_tools.host_tool("bash"), "-c", script], capture_output=True,
                       text=True, env=run_env, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.rstrip().endswith("[deploy] Done."), r.stdout + r.stderr
    out = r.stdout.rstrip()[:-len("[deploy] Done.")].strip()
    return out, log.read_text().splitlines(), base


def test_no_tool_gateway_unit_says_nothing():
    out, calls, _ = _gateway("preprocessor/remote_llm.py", load="not-found")
    assert out == "" and not any("restart" in c for c in calls), (out, calls)
    # No user bus and no unit file: also silent.
    out, calls, _ = _gateway("preprocessor/remote_llm.py", load="nobus")
    assert out == "" and not any("restart" in c for c in calls), (out, calls)


def test_changed_preprocessor_code_restarts_the_gateway_and_checks_it_answers():
    out, calls, base = _gateway("docs/SETUP.md\npreprocessor/remote_llm.py")
    assert out == "[deploy] Tool gateway restarted; it answers (port: 3070).", out
    assert f"systemctl --user restart ea-tool-gateway.service rt=/run/user/{os.getuid()}" in calls, calls
    probe = [c for c in calls if c.startswith("python3")]
    assert probe == [f"python3 -I {base}/live/preprocessor/tool_gateway.py status"], probe
    # The unit's own port, and a subpackage file; no live tree: the repo's.
    out, calls, base = _gateway("preprocessor/chatbot/turn_prompt.py",
                                env="HOME=/h EA_TOOL_GATEWAY_PORT=3171", live_tree=False)
    assert out == "[deploy] Tool gateway restarted; it answers (port: 3171).", out
    assert f"python3 -I {base}/repo/preprocessor/tool_gateway.py status --port 3171" in calls, calls


def test_no_relevant_change_leaves_the_gateway_alone():
    for changed in ("", "ea-chat-bot.py\nbotcore/botcore/chat/web_frontend.py",
                    "requirements.txt\ndocs/ea/drafting-voice.md\npreprocessor/README.md"):
        out, calls, _ = _gateway(changed)
        assert out == "" and calls == [], (changed, out, calls)
    # Installed but stopped by the owner: a deploy does not start it.
    out, calls, _ = _gateway("preprocessor/tool_gateway.py", active="inactive")
    assert out == "" and not any("restart" in c for c in calls), (out, calls)


def test_a_failed_restart_is_a_plain_warning_and_the_deploy_goes_on():
    out, calls, _ = _gateway("preprocessor/tool_gateway.py", restart="fail")
    assert out == ("[deploy] warning: the tool gateway did not restart (Failed to restart "
                   "ea-tool-gateway.service: Unit failed.); it runs old code until: "
                   "systemctl --user restart ea-tool-gateway.service"), out
    assert not any(c.startswith("python3") for c in calls), calls
    # Restarted but never answers: a warning after ten tries.
    out, calls, _ = _gateway("preprocessor/tool_gateway.py", up="0")
    assert out.startswith("[deploy] warning: the tool gateway restarted but does not answer"), out
    assert sum(c.startswith("python3") for c in calls) == 10, calls
    # No user bus where the unit is installed: say how to restart it.
    out, calls, _ = _gateway("preprocessor/tool_gateway.py", load="nobus", unit_file=True)
    assert out == ("[deploy] warning: the tool gateway may run old code: no user bus here "
                   "(Failed to connect to bus: No medium found). Run: systemctl --user restart "
                   "ea-tool-gateway.service"), out


def _mediator_restarts(files: list[str]) -> bool:
    """Whether the hook's mediator test fires for these changed files."""
    m = re.search(r"deploy_git diff --name-only 'HEAD@\{1\}' HEAD[^\n]*\\\n\s*\| grep -qE '([^']+)'",
                  HOOK.read_text())
    assert m, "the mediator restart test was not found in the hook"
    r = subprocess.run(["grep", "-qE", m.group(1)], input="\n".join(files) + "\n", text=True)
    return r.returncode == 0


def test_any_preprocessor_module_restarts_the_mediator():
    for f in ("preprocessor/owner_trust.py", "preprocessor/draft_lock.py",
              "preprocessor/mail_mediator.py", "preprocessor/chatbot/turn_prompt.py"):
        assert _mediator_restarts(["docs/SETUP.md", f]), f
    for files in (["docs/ea/scheduling.md"], ["skills/x.md", "CLAUDE.md"],
                  ["preprocessor/README.md"], ["ea-chat-bot.py", "tests/test_x.py"], []):
        assert not _mediator_restarts(files), files


def test_the_deploy_restarts_the_gateway_from_the_runtime_change_list():
    hook = HOOK.read_text()
    call = hook.index('restart_tool_gateway "$RUNTIME_CHANGED"')
    assert hook.index("RUNTIME_CHANGED=$(") < call < hook.index('echo "[deploy] Done."')
    assert hook.index("restart_tool_gateway() {") < call


# The wall's failure summary: whatever way a run ends, the lines under the
# banner name each failed file with its tests, or say that the run was cut off
# or died, and name the one log that holds the whole output.
def _wall_summary(output: str, rc: int, limit: int = 900) -> tuple[str, Path]:
    base = Path(tempfile.mkdtemp(prefix="deploy-wall-")).resolve()
    log = base / "wall.log"
    log.write_bytes(output.encode())
    fn = re.search(r"^wall_failure_summary\(\) \{\n.*?^\}\n", HOOK.read_text(), re.M | re.S)
    assert fn, "wall_failure_summary not found in the hook"
    script = fn.group(0) + f'wall_failure_summary "{log}" {rc} {limit}\n'
    path = host_tools.toolbox(base, {}, ("grep", "head", "tail"))
    r = subprocess.run([host_tools.host_tool("bash"), "-c", script], capture_output=True,
                       text=True, env={"PATH": path}, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout, log


ONE_FAILED = """  browser files, 4 at a time, beside 500 other files
  ✅ test_alpha.py                          12 passed  (3 s)
  ❌ test_beta.py                           2 failed, 9 passed  (8 s)
      ❌ tests/test_beta.py::test_one
      ❌ tests/test_beta.py::test_two
      output: /tmp/tacitus-wall-1000/test_beta.4242.log

  wall: 522/523 files clean in 140 s
"""


def test_a_failed_file_is_named_with_its_tests_and_the_log():
    out, log = _wall_summary(ONE_FAILED, 1)
    assert "[tests]     ❌ test_beta.py" in out and "test_beta.py::test_one" in out, out
    assert "test_beta.py::test_two" in out and "wall: 522/523 files clean" in out, out
    assert "test_alpha.py" not in out and "no failed file is named" not in out, out
    assert out.rstrip().endswith(f"full output: {log}"), out


def test_a_file_that_timed_out_is_named():
    text = ("  ❌ test_slow.py                           TIMEOUT after 240s  (240 s)\n"
            "      output: /tmp/tacitus-wall-1000/test_slow.7.log\n\n"
            "  wall: 522/523 files clean in 260 s\n")
    out, _ = _wall_summary(text, 1)
    assert "test_slow.py" in out and "TIMEOUT after 240s" in out, out


def test_a_wall_cut_off_by_the_timeout_says_so_and_still_names_the_failed_files():
    text = "  ✅ test_alpha.py   3 passed  (1 s)\n  ❌ test_beta.py   1 failed  (2 s)\n      ❌ tests/test_beta.py::test_x\n"
    out, _ = _wall_summary(text, 124)
    assert "cut off after 900 s" in out and "test_beta.py::test_x" in out, out
    assert "no failed file is named" not in out, out
    # Cut off before any file failed: the tail shows how far it got.
    out, _ = _wall_summary("  ✅ test_alpha.py   3 passed  (1 s)\n", 124)
    assert "cut off after 900 s" in out and "no failed file is named" in out, out
    assert "test_alpha.py" in out, out


def test_a_runner_that_died_says_so_and_shows_the_end_of_its_output():
    text = "Traceback (most recent call last):\n  File \"run_wall.py\", line 9\nOSError: out of file handles\n"
    out, log = _wall_summary(text, 1)
    assert "stopped (exit 1) before it printed a summary" in out, out
    assert "OSError: out of file handles" in out and f"full output: {log}" in out, out


def test_a_failure_with_a_summary_and_no_file_shows_the_tail():
    out, _ = _wall_summary("  wall: 510/523 files clean in 99 s\n", 1)
    assert "wall: 510/523 files clean" in out and "no failed file is named" in out, out


def test_output_with_stray_bytes_still_names_the_failed_file():
    out, _ = _wall_summary("\x00\x01 noise\n  ❌ test_beta.py   1 failed  (2 s)\n  wall: 1/2 files clean in 3 s\n", 1)
    assert "test_beta.py" in out and "Binary file" not in out, out


def test_the_hook_keeps_the_wall_output_in_one_log_and_reports_its_exit_code():
    hook = HOOK.read_text()
    run = hook.index("run_wall.py\" >\"$WALL_LOG\" 2>&1")
    assert "WALL_RC=$?" in hook[run:run + 60]
    assert 'wall_failure_summary "$WALL_LOG" "$WALL_RC" 900' in hook
    assert hook.index("wall_failure_summary() {") < run
    assert "WALL_OUT" not in hook


def test_the_hooks_wall_takes_the_heavy_run_lock_and_says_when_it_could_not():
    hook = HOOK.read_text()
    run = hook.index('tests/heavy_lock.py" exec --priority --max-wait 1800 -- timeout 900 python3 "$REPO_ROOT/tests/run_wall.py"')
    assert hook.index("WALL_RC=$?") > run
    assert 'elif [ "$WALL_RC" -eq 75 ]' in hook
    # the lock exits 75 when it waited out its limit, and runs the wall under it otherwise
    lock = ["python3", str(ROOT / "tests" / "heavy_lock.py"), "exec"]
    with tempfile.TemporaryDirectory() as d:
        env = {**os.environ, "HEAVY_LOCK_FILE": os.path.join(d, "l"), "HEAVY_LOCK_SLOTS": "1"}
        env.pop("HEAVY_LOCK_HELD", None)  # a wall running this file holds the real lock
        ok = subprocess.run(lock + ["--max-wait", "1", "--", sys.executable, "-c", "print('ran')"],
                            env=env, capture_output=True, text=True)
        assert ok.returncode == 0 and "ran" in ok.stdout, ok
        holder = subprocess.Popen(lock + ["--", sys.executable, "-c", "import time; time.sleep(8)"], env=env)
        try:
            import time
            time.sleep(1.5)
            late = subprocess.run(lock + ["--max-wait", "1", "--", sys.executable, "-c", "print('ran')"],
                                  env=env, capture_output=True, text=True)
            assert late.returncode == 75 and "ran" not in late.stdout, late
            # the hook's own call (--priority) takes the reserved slot while the pool is full
            first = subprocess.run(lock + ["--priority", "--no-wait", "--", sys.executable, "-c", "print('ran')"],
                                   env=env, capture_output=True, text=True)
            assert first.returncode == 0 and "ran" in first.stdout, first
        finally:
            holder.kill()
            holder.wait()


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    passed = failed = 0
    for t in tests:
        try:
            t()
            print(f"  ✅ {t.__name__}")
            passed += 1
        except Exception as e:
            print(f"  ❌ {t.__name__}: {e}")
            traceback.print_exc()
            failed += 1
    print(f"\n  {passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
