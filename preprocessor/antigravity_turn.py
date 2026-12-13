"""Run an EA chat turn through the official Antigravity CLI as the resident."""
from __future__ import annotations

import json
import logging
import subprocess
import time
import uuid
from pathlib import Path

from preprocessor import codex_harness, codex_turn, mail_mediation, resident_io


LIVE_CWD = codex_turn.REAL_EA_DIR / "state" / "antigravity-live"
log = logging.getLogger(__name__)


def settings(add_dirs: list[Path]) -> dict:
    """Allow sandboxed shell commands, using the chat lane's normal write roots."""
    ea = codex_turn.REAL_EA_DIR
    home = codex_turn.BOT_HOME
    read_roots = (ea, codex_turn.BOT_TREE, home / ".claude" / "projects")
    return {
        "toolPermission": "proceed-in-sandbox",
        "enableTerminalSandbox": True,
        "allowNonWorkspaceAccess": False,
        "useG1Credits": False,
        "permissions": {
            "allow": [f"read_file({p})" for p in read_roots]
                     + [f"write_file({p})" for p in add_dirs],
            "ask": [],
            "deny": [
                "unsandboxed(*)", "mcp(*)", "read_url(*)", "execute_url(*)", "download_url(*)",
                f"read_file({home}/.gemini)", f"read_file({home}/.codex)",
                f"read_file({ea}/auth)", f"read_file({ea}/.env.secrets)",
                f"write_file({ea}/config)", f"write_file({codex_turn.BOT_TREE})",
            ],
        },
    }


def parse_events(stdout: str, summarize=None) -> dict:
    """Capture the terminal result and completed shell calls."""
    result, calls = {}, []
    started_work = False
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("event") == "result" and isinstance(event.get("result"), dict):
            result = event["result"]
            continue
        step = event.get("step_update")
        if event.get("event") != "step_update" or not isinstance(step, dict):
            continue
        if step.get("step_type") != "tool" and not step.get("subagent_info"):
            continue
        started_work = True
        info = step.get("tool_info")
        if step.get("state") != "DONE" or not isinstance(info, dict) or info.get("name") != "run_command":
            continue
        args = info.get("parameters") or {}
        command = str(args.get("CommandLine") or "") if isinstance(args, dict) else ""
        output = str(info.get("output") or "")
        calls.append({
            "input": {"command": command}, "elapsed_s": step.get("duration_seconds") or 0,
            "output": output[-2000:], "exit_code": 1 if info.get("error") else None,
            "summary": summarize(command, output) if summarize and command else "",
        })
    return {"result": result, "tool_calls": calls, "started_work": started_work}


def _remove_workspace(cwd: Path) -> None:
    try:
        subprocess.run(codex_harness._bot_env() + ["/bin/rm", "-rf", "--", str(cwd)],
                       check=True, capture_output=True, timeout=15)
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("Antigravity could not remove its scratch workspace: %s", exc)


def run_turn(prompt: str, *, run_id: str, user_text: str = "", claude_cwd=None,
             timeout: int = codex_turn.TURN_TIMEOUT_S, summarize=None, env: dict | None = None,
             prepare=None, cleanup=None, runner=None, probe: bool = False, check: bool = False) -> dict:
    """Run one fresh conversation, then apply the normal staged chat changes."""
    prepare = prepare or resident_io.make_dir
    cleanup = cleanup or _remove_workspace
    runner = runner or subprocess.run

    add_dirs = [] if probe else codex_turn.live_write_paths()
    if check:
        mediated = codex_harness._mediated()
        net = ("Read pages through fetch_url.py or web_browser.py read." if mediated
               else "Use the information in the prompt for web sources.")
        prompt += codex_turn.CHECK_SUFFIX.format(tree=codex_turn.BOT_TREE,
                                                  ea=codex_turn.REAL_EA_DIR, net=net).replace(
            "You are Codex, not Claude", "You are Antigravity")
    elif not probe:
        mediated = codex_harness._mediated()
        context = codex_turn.context_block(claude_cwd)
        pages = codex_turn._prefetch_pages(user_text)
        sites = codex_turn._prefetch_sites()
        suffix = codex_harness.codex_suffix(
            codex_turn.REAL_EA_DIR, "chat", live=True, mediated=mediated,
            image_reader="an image-reading tool if one is available")
        prompt = "\n\n".join((context, prompt,
                              suffix.replace("You are Codex, not Claude", "You are Antigravity"),
                              "Use the bot's scripts for tools. "
                              "Site repository refresh before this turn: " + json.dumps(sites),
                              codex_turn.pages_note(pages, mediated)))
    cmd = codex_harness._bot_env({
        **(env or {}), "EA_DIR": str(codex_turn.REAL_EA_DIR), "EA_RUN_ID": run_id,
        "AGY_CLI_DISABLE_AUTO_UPDATE": "true", "EA_TURN_MODEL": "antigravity",
        mail_mediation.SANDBOX_ENV: "1",
    }) + [
        "agy", "--sandbox", "--mode=" + ("plan" if probe or check else "accept-edits"),
        "--disable-slash-commands", "--input-format", "stream-json", "--output-format", "stream-json",
        "--print-timeout", f"{timeout}s", "--settings", json.dumps(settings(add_dirs)),
    ]
    data = json.dumps({"event": "user", "message": {"content": prompt}}) + "\n"
    cwd = LIVE_CWD / uuid.uuid4().hex
    if not prepare(cwd, 0o750):
        return {"harness_error": "Antigravity workspace permission denied"}
    start = time.monotonic()
    try:
        run = runner(cmd, input=data, text=True, capture_output=True, timeout=timeout + 10, cwd=cwd)
    except subprocess.TimeoutExpired:
        return {"harness_error": "Antigravity timed out", "started_work": True}
    except OSError as e:
        return {"harness_error": f"Antigravity could not start: {e}"}
    finally:
        cleanup(cwd)

    parsed = parse_events(run.stdout, summarize=summarize)
    result = parsed["result"]
    output = str(result.get("response") or "").strip()
    error = ""
    if run.returncode or result.get("status") != "SUCCESS" or result.get("finished_reason") or not output:
        diagnostics = (run.stderr or "").strip().splitlines()
        detail = result.get("error") or result.get("finished_reason") or next(iter(diagnostics), "no completed reply")
        error = str(detail).strip().partition("\n")[0][:300] or "no completed reply"
        output = ""
    if not (probe or check):
        prefs = codex_turn._apply_staged(user_text, run_id=run_id)
        note = codex_turn._doc_review_note(prefs)
        if output and note:
            output += "\n\n" + note
    shaped = codex_turn._shape({
        "output": output, "harness_error": error, "exit_code": run.returncode,
        "tool_calls": parsed["tool_calls"], "num_turns": result.get("num_turns"),
        "duration_s": time.monotonic() - start, "usage": result.get("usage"),
    }, str(result.get("conversation_id") or ""), "check" if check else "live")
    auth_failure = "authentication" in error.lower() or "not logged in" in error.lower()
    return {**shaped, "started_work": parsed["started_work"] or (not result and not auth_failure)}


def run_check(prompt: str, *, run_id: str, env: dict | None = None) -> dict:
    from preprocessor.reply_check import SECOND_PASS_TIMEOUT_S

    return run_turn(prompt, run_id=run_id, env=env, timeout=SECOND_PASS_TIMEOUT_S, check=True)


# The probe's reply. Not an EA_ name: scripts/env_table.py reads every
# EA_ name in the code as a setting.
PROBE_REPLY = "AGY_PROBE_OK"


def main() -> int:
    record = run_turn(f"Reply with exactly {PROBE_REPLY}. Do not use any tools.",
                      run_id="antigravity-probe", timeout=25, probe=True)
    ok = (record.get("output") == PROBE_REPLY and not record.get("harness_error")
          and not record.get("started_work"))
    print(json.dumps({"ok": ok, "detail": record.get("harness_error") or ("ready" if ok else "unexpected reply")}))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
