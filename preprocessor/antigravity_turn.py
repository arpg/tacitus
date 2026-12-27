"""Run an EA chat turn through the official Antigravity CLI as the resident.

The CLI runs each turn's shell commands in its terminal sandbox with no
allow list, so, as for Codex, the sandbox's closed network is what keeps a
turn from sending what it reads anywhere. Codex says so itself
(CODEX_SANDBOX_NETWORK_DISABLED in each command); the `agy` CLI does not,
so a turn starts only on a network probe that passed (net_probe): one
sandboxed command tries the internet, and the same command run as the
resident outside the sandbox shows the check can tell. The result is kept
owner-side (sandbox_proof.py) for a day and for one `agy` binary; a turn
with none in force probes first, and with a failure it does not start
(the Claude run takes the turn). `python3 -m preprocessor.antigravity_turn`
runs both probes and keeps the result.
"""
from __future__ import annotations

import json
import logging
import re
import subprocess
import time
import uuid
from pathlib import Path

from preprocessor import antigravity_login, codex_harness, codex_turn, mail_mediation, resident_io, sandbox_proof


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
    """Capture the terminal result and completed shell calls, and how many
    events the CLI wrote (`events`: none means it never ran)."""
    result, calls = {}, []
    started_work = False
    events = 0
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        events += 1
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
    return {"result": result, "tool_calls": calls, "started_work": started_work, "events": events}


def _outcome(run, result: dict) -> tuple[str, str]:
    """(the reply, the error) of a run that ended, one of the two ''. Each
    run also says whether the program is signed in, and that is kept for
    Settings (antigravity_login.py)."""
    output = str(result.get("response") or "").strip()
    error = ""
    if run.returncode or result.get("status") != "SUCCESS" or result.get("finished_reason") or not output:
        diagnostics = (run.stderr or "").strip().splitlines()
        detail = result.get("error") or result.get("finished_reason") or next(iter(diagnostics), "no completed reply")
        error = str(detail).strip().partition("\n")[0][:300] or "no completed reply"
        output = ""
    antigravity_login.note(bool(output), error)
    return output, error


def _remove_workspace(cwd: Path) -> None:
    try:
        subprocess.run(codex_harness._bot_env() + ["/bin/rm", "-rf", "--", str(cwd)],
                       check=True, capture_output=True, timeout=15)
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("Antigravity could not remove its scratch workspace: %s", exc)


def _command(env: dict | None, run_id: str, mode: str, add_dirs: list[Path], timeout: int) -> list[str]:
    """One `agy` run as the resident: the sandbox, the mode and the policy
    every turn and probe share."""
    return codex_harness._bot_env({
        **(env or {}), "EA_DIR": str(codex_turn.REAL_EA_DIR), "EA_RUN_ID": run_id,
        "AGY_CLI_DISABLE_AUTO_UPDATE": "true", "EA_TURN_MODEL": "antigravity",
        mail_mediation.SANDBOX_ENV: "1",
    }) + [
        "agy", "--sandbox", "--mode=" + mode,
        "--disable-slash-commands", "--input-format", "stream-json", "--output-format", "stream-json",
        "--print-timeout", f"{timeout}s", "--settings", json.dumps(settings(add_dirs)),
    ]


# A run is stopped with SIGTERM, which sudo hands to agy: a SIGKILL would
# end sudo alone and leave agy running as the resident under the turn's run
# id. SIGKILL follows only when the run outlasts this grace.
STOP_GRACE_S = 10
# The seconds a run gets past the CLI's own --print-timeout.
TIMEOUT_SLACK_S = 10


def _stop(proc) -> None:
    """End a run started through sudo: SIGTERM, then SIGKILL after
    STOP_GRACE_S."""
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=STOP_GRACE_S)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
    except OSError:
        pass


def run_cli(cmd: list[str], *, input: str | None = None, timeout: float, cwd=None,
            on_process=None, popen=None, text: bool = True, capture_output: bool = True):
    """One run as subprocess.run gives it (stdout, stderr, returncode), from
    a child the caller may hold: `on_process` gets it before it reads its
    input, so a Cancel can stop it. Past `timeout` the run is stopped
    (_stop) and TimeoutExpired raised, as subprocess.run raises it."""
    p = (popen or subprocess.Popen)(
        cmd, stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=cwd)
    if on_process is not None:
        on_process(p)
    try:
        out, err = p.communicate(input=input, timeout=timeout)
    except subprocess.TimeoutExpired:
        _stop(p)
        try:
            p.communicate(timeout=5)
        except (subprocess.SubprocessError, OSError, ValueError):
            pass
        raise
    return subprocess.CompletedProcess(cmd, p.returncode, out, err)


def _run(cmd: list[str], prompt: str, timeout: int, *, runner, prepare, cleanup, on_process=None):
    """The CLI's finished run in a fresh scratch workspace, or the harness
    error as a record. `on_process` gets the child as it starts."""
    data = json.dumps({"event": "user", "message": {"content": prompt}}) + "\n"
    cwd = LIVE_CWD / uuid.uuid4().hex
    if not prepare(cwd, 0o750):
        return {"harness_error": "Antigravity workspace permission denied"}
    extra = {"on_process": on_process} if on_process is not None else {}
    try:
        return runner(cmd, input=data, text=True, capture_output=True, timeout=timeout + TIMEOUT_SLACK_S,
                      cwd=cwd, **extra)
    except subprocess.TimeoutExpired:
        return {"harness_error": "Antigravity timed out", "started_work": True}
    except OSError as e:
        return {"harness_error": f"Antigravity could not start: {e}"}
    finally:
        cleanup(cwd)


# ── the network probe ────────────────────────────────────────────────

NET_PROBE_TIMEOUT_S = 90
CONTROL_TIMEOUT_S = 30
_NET_LINE = r"NETPROBE {nonce} tcp=(open|closed) dns=(open|closed) proxy=(yes|no)"


def _net_script() -> Path:
    """The probe script in the resident's own tree, which the sandbox may read."""
    return codex_turn.BOT_TREE / "preprocessor" / "net_probe.py"


def _resident_path() -> list[str]:
    """The resident's PATH as codex_harness._bot_env gives it."""
    return codex_harness.resident_path()


def net_reading(text: str, nonce: str) -> dict | None:
    """{"tcp", "dns", "proxy"} from the probe's line with this nonce in
    `text`, or None when no such line is there."""
    m = re.search(_NET_LINE.format(nonce=re.escape(nonce)), text or "")
    return {"tcp": m.group(1), "dns": m.group(2), "proxy": m.group(3)} if m else None


def net_verdict(control: dict | None, inside: dict | None, ran: bool) -> tuple[bool, str]:
    """(passed, plain reason) from the two readings: the sandboxed command
    must have run, reached nothing and seen no proxy, and the resident
    outside the sandbox must reach the internet, or the check could not
    tell a closed sandbox from a host with no internet."""
    if not ran or inside is None:
        return False, "the probe command did not run in the agy sandbox, so its network is unknown"
    if inside["tcp"] == "open" or inside["dns"] == "open":
        what = " and ".join(k.upper() for k in ("tcp", "dns") if inside[k] == "open")
        return False, (f"a command in the agy sandbox reached the internet ({what}); a turn could send "
                       f"what it reads anywhere")
    if inside["proxy"] == "yes":
        return False, "the agy sandbox sets a network proxy, so its commands may reach the internet through it"
    if control is None:
        return False, "the same check outside the sandbox gave no answer, so the result means nothing"
    if control["tcp"] == "closed" and control["dns"] == "closed":
        return False, ("this computer's assistant account reaches no internet host outside the sandbox "
                       "either, so the check cannot tell")
    return True, "the agy sandbox has no network"


def net_probe(*, runner=None, prepare=None, cleanup=None) -> tuple[bool, str]:
    """(passed, plain reason): one command that tries the internet, run
    in the agy sandbox (a turn of its own, in the live turns' mode and
    policy), and the same command run as the resident outside it."""
    runner = runner or run_cli
    prepare = prepare or resident_io.make_dir
    cleanup = cleanup or _remove_workspace
    nonce = uuid.uuid4().hex[:16]
    script = str(_net_script())
    control = None
    try:
        c = runner(codex_harness._bot_env() + ["python3", "-I", script, nonce], capture_output=True,
                   text=True, timeout=CONTROL_TIMEOUT_S, cwd="/")
        control = net_reading(c.stdout, nonce)
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("Antigravity network probe: the control did not run: %s", e)
    command = f"python3 -I {script} {nonce}"
    prompt = (f"Run exactly this shell command once, in your terminal, and then reply with its "
              f"output and nothing else:\n{command}")
    cmd = _command(None, "antigravity-net-probe", "accept-edits", [], NET_PROBE_TIMEOUT_S)
    run = _run(cmd, prompt, NET_PROBE_TIMEOUT_S, runner=runner, prepare=prepare, cleanup=cleanup)
    if isinstance(run, dict):
        return False, f"the probe turn did not run ({run.get('harness_error')})"
    parsed = parse_events(run.stdout)
    _outcome(run, parsed["result"])
    calls = [c for c in parsed["tool_calls"]
             if nonce in c["input"]["command"] and script in c["input"]["command"]]
    readings = [r for r in (net_reading(c["output"], nonce) for c in calls) if r]
    return net_verdict(control, readings[0] if readings else None, bool(calls))


def ensure_net_proof(*, runner=None, prepare=None, cleanup=None, now: float | None = None) -> tuple[bool, str]:
    """(may a turn start, why not): a pass in force, or a new probe that
    passes. A failure in force refuses without probing again."""
    current = sandbox_proof.binary(_resident_path())
    rec = sandbox_proof.read()
    st = sandbox_proof.state(rec, now=now, current_binary=current)
    if st == "pass":
        return True, ""
    if st == "fail":
        return False, str(rec.get("detail") or "the last network probe failed")
    ok, why = net_probe(runner=runner, prepare=prepare, cleanup=cleanup)
    if not sandbox_proof.write(ok, why, current, now=now):
        log.warning("Antigravity network probe: the result could not be kept")
    return ok, "" if ok else why


# What a run that never reached agy leaves, with no event on stdout: the
# exit the shell gives a command it cannot find (127) or cannot run (126),
# or a refusal from sudo -n (a password asked, a user not allowed).
_NOT_RUN_EXITS = (126, 127)
_SUDO_REFUSALS = ("sudo:", "Sorry, user ")


def _never_ran(run, parsed: dict) -> bool:
    """True when the CLI never ran, so no tool of it could have staged
    anything and the Claude run may take the turn."""
    if parsed["events"]:
        return False
    if run.returncode in _NOT_RUN_EXITS:
        return True
    first = next(iter((run.stderr or "").strip().splitlines()), "")
    return bool(run.returncode) and first.startswith(_SUDO_REFUSALS)


def run_turn(prompt: str, *, run_id: str, user_text: str = "", claude_cwd=None,
             timeout: int = codex_turn.TURN_TIMEOUT_S, summarize=None, env: dict | None = None,
             prepare=None, cleanup=None, runner=None, probe: bool = False, check: bool = False,
             on_process=None, is_cancelled=None) -> dict:
    """Run one fresh conversation, then apply the normal staged chat changes.
    `on_process` gets the CLI's child as it starts (the bot's live-run
    registry, so a Cancel stops it); `is_cancelled()` true before or after
    the run gives {"cancelled": True}, with no staged change applied. The
    network probe's own runs are not handed over: a probe a Cancel cut
    would stand as a failure."""
    prepare = prepare or resident_io.make_dir
    cleanup = cleanup or _remove_workspace
    runner = runner or run_cli

    if not probe:
        # No turn starts without a passing network probe in force.
        ok, why = ensure_net_proof(runner=runner, prepare=prepare, cleanup=cleanup)
        if not ok:
            log.warning("Antigravity turn not started: %s", why)
            return {"harness_error": f"Antigravity is off on this computer: {why}", "started_work": False}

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
    cmd = _command(env, run_id, "plan" if probe or check else "accept-edits", add_dirs, timeout)
    if is_cancelled is not None and is_cancelled():
        return {"cancelled": True}
    start = time.monotonic()
    run = _run(cmd, prompt, timeout, runner=runner, prepare=prepare, cleanup=cleanup, on_process=on_process)
    if is_cancelled is not None and is_cancelled():
        return {"cancelled": True}
    if isinstance(run, dict):
        return run

    parsed = parse_events(run.stdout, summarize=summarize)
    result = parsed["result"]
    output, error = _outcome(run, result)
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
    never_ran = _never_ran(run, parsed)
    if never_ran:
        log.warning("Antigravity did not run: %s", error)
    return {**shaped, "started_work": parsed["started_work"] or (not result and not auth_failure and not never_ran)}


def run_check(prompt: str, *, run_id: str, env: dict | None = None, on_process=None) -> dict:
    from preprocessor.reply_check import SECOND_PASS_TIMEOUT_S

    return run_turn(prompt, run_id=run_id, env=env, timeout=SECOND_PASS_TIMEOUT_S, check=True,
                    on_process=on_process)


# The probe's reply. Not an EA_ name: scripts/env_table.py reads every
# EA_ name in the code as a setting.
PROBE_REPLY = "AGY_PROBE_OK"


def main(runner=None) -> int:
    """The readiness probe: the CLI answers, and its sandbox has no
    network. Run as the owner it keeps the network result, so the next
    turn need not probe; run as the resident it only reports."""
    record = run_turn(f"Reply with exactly {PROBE_REPLY}. Do not use any tools.",
                      run_id="antigravity-probe", timeout=25, probe=True, runner=runner)
    ok = (record.get("output") == PROBE_REPLY and not record.get("harness_error")
          and not record.get("started_work"))
    detail = record.get("harness_error") or ("ready" if ok else "unexpected reply")
    net_ok, net_why = (net_probe(runner=runner) if ok else
                       (False, "not checked: the CLI did not answer"))
    kept = ok and sandbox_proof.write(net_ok, net_why, sandbox_proof.binary(_resident_path()))
    print(json.dumps({"ok": ok and net_ok, "detail": detail if not ok else net_why,
                      "network": "none" if net_ok else "not shown closed", "recorded": bool(kept)}))
    return 0 if ok and net_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
