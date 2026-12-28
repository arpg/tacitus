"""Running Claude as the resident: the isolated command line (sudo -u
ea-bot, the lane's environment), the streamed run with its tool log,
retries and work record, the result, and stopping a thread's runs; and
the mediator's checks the command line and the staged ids use. The
isolation check itself stays in ea-chat-bot.py, which binds the user,
home and binary it settles at its start (docs/security-model.md, Layer 1).

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import json
import logging
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
import rate_limits as _rate_limits
from preprocessor import (
    brand as _brand, claude_cli as _claude_cli, claude_login as _claude_login, draft_events as _draft_events,
)
from preprocessor.chatbot.cards import _model_signin_app
from preprocessor.chatbot.sched_trace import _identify_scheduler_call, _summarize_scheduler_result
from preprocessor.chatbot.turns import (
    STALL_SECONDS, _active_dispatches, _dispatch_lock, _persist_inflight_locked,
    _prune_dispatches_locked, _renew_dispatch, _room_env,
)

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py when it imports this module (chatbot.bind):
# the bot's own objects, made once at its start and never replaced.
BOUND = ("CLAUDE_BIN", "EA_BOT_HOME", "EA_BOT_SCRIPT_DIR", "EA_BOT_USER", "EA_DIR", "SCRIPT_DIR")
CLAUDE_BIN = None
EA_BOT_HOME = None
EA_BOT_SCRIPT_DIR = None
EA_BOT_USER = None
EA_DIR = None
SCRIPT_DIR = None


# A headless run with no login is not an error to the CLI: it answers the
# prompt with this line and exit 0, in no turn. A stored token the server
# refuses (CLAUDE_CODE_OAUTH_TOKEN in ea-bot's settings) is answered with
# the 401 line instead, is_error true, one turn.
_NOT_LOGGED_IN = "Not logged in"
_LOGIN_LOST_MARKERS = (_NOT_LOGGED_IN, "Failed to authenticate",
                       "OAuth access token is invalid", "API Error: 401")


def _login_lost_message() -> str:
    """What a turn posts in place of the CLI's 'Not logged in' line: the
    words that ask for the sign-in card, and the step at the computer for
    this kind of install (claude_login.sign_in_command; docs/SETUP.md 'Common
    failures'). With the card under it, hosted_failure.with_card changes its
    second sentence. Slack alone and a Mac have no card, so there the step
    comes first; the step on a Mac makes the new token."""
    from preprocessor import claude_login as _login
    step = _login.sign_in_command(_login.ASSISTANT, CLAUDE_BIN)
    makes_token = _login.TOKEN_SCRIPT.name in step
    token = "" if makes_token else (
        " If you gave it a long-lived token, replace or remove that token too (docs/docker.md, Claude login)."
        if _login.in_docker() else
        " A token kept by scripts/install/ea-bot-token.sh is renewed by running that script again.")
    ended = f"{_brand.assistant()} is offline: its Claude sign-in ended or is refused. "
    if makes_token or not _model_signin_app():
        return f"{ended}Sign in again in a terminal on the computer that runs it: `{step}`. Then ask again.{token}"
    return (f"{ended}Say `connect Claude` in the chat to sign in again, then ask again. "
            f"Or restore the login in a terminal on the computer that runs it: `{step}`.{token}")


def _plain_mail_id(value) -> bool:
    """True when `value` is a plain mail or event id (the mediator's test,
    mail_mediation.is_plain_id). Every id the bot takes from resident state
    (a staged file, the draft journal) passes it before the bot acts on it."""
    try:
        from preprocessor.mail_mediation import is_plain_id
    except Exception:
        return False
    return is_plain_id(value)


def _mediation_enabled() -> bool:
    """True when mail mediation is on -- then the owner-side mediator (not the
    ea-bot subprocess) holds the Graph tokens and client secret. Delegates to
    mediation_active_for_resident(), which fails CLOSED and ignores the
    ea-bot-owned config's off-switch: a resident-written enabled:false must
    never re-expose the secret. Fail-secure on any error.
    """
    try:
        from preprocessor.mail_mediation import mediation_active_for_resident
        return mediation_active_for_resident()
    except Exception:
        return True


def _note_rate_limits(event: dict, label: str) -> None:
    """Save the plan's usage windows a Claude run reported
    (rate_limits.py), so the reply footer and the `usage` command need no
    API call. Never raises."""
    try:
        _rate_limits.note_stream_event(event, source=f"chat:{label}")
    except Exception as e:
        log.debug(f"rate-limit reading not saved: {e}")


def _cancel_thread_runs(channel: str, thread_ts: str = "", *, msg_ts: str = "",
                        run_id: str = "") -> list[str]:
    """Stop a specific turn from the web button, or the thread's live turns."""
    with _dispatch_lock:
        _prune_dispatches_locked()
        mine = [(rid, d) for rid, d in _active_dispatches.items()
                if d.get("channel") == channel
                and (rid == run_id and d.get("msg_ts") == msg_ts if run_id
                     else d.get("thread_ts") == thread_ts)
                and d.get("lane") not in ("resident", "deferred")]
    stopped = []
    for rid, d in mine:
        # The stopped request stays in the session's transcript, unanswered;
        # the thread's next turn withdraws it (turn_cancel.take_stop_note).
        def remember_stop():
            from preprocessor import session_registry as _ss
            keys = _turn_cancel.stopped_session_keys(d)
            for key in _turn_cancel.record_stop(_ss, keys, str(d.get("user_msg") or "")):
                log.warning(f"could not record the stopped request on session {key}")
            with _dispatch_lock:
                d["cancelled"] = True
                _persist_inflight_locked()

        if _LIVE_RUNS.stop(rid, _stop_claude, before_stop=remember_stop,
                           require_active=bool(run_id)):
            words = " ".join(_turn_cancel.own_words(str(d.get("user_msg") or "")).split())
            stopped.append(words[:60] + ("…" if len(words) > 60 else ""))
            log.info("turn %s stopped by the user in thread %s", rid, d.get("thread_ts"))
    return stopped


def _sudo_claude_cmd(claude_args: list[str], run_id: str = "",
                     extra_env: dict | None = None) -> list[str]:
    """Build an isolated claude invocation: sudo -u ea-bot env ... claude.

    Isolation is mandatory; there is no non-isolated branch. See the
    isolation block above and docs/security-model.md for why.

    run_id is exported as EA_RUN_ID so every draft mutation this subprocess
    makes is attributable to THIS dispatch. graph_actions inherits it
    through the Bash tool and draft_events stamps it on the journal
    record.

    extra_env is the tool gateway's environment for a turn on the on-prem
    arm (model_arms.py): the gateway's loopback URL and bearer token, the
    model names and the harness's side-traffic switches. Never a
    credential of the owner's.

    claude_args go through claude_cli.apply, which puts the flags that keep
    the run on the user's subscription login in front (none today; the
    CLI's bare-mode opt-out once it has one) and the lane permission mode
    (dontAsk) behind, so a tool outside --allowedTools is refused rather
    than left to the auto-mode classifier of ea-bot's settings. Arm turns
    carry --bare and get the mode only. A command with
    --strict-mcp-config also gets the environment switch that keeps the
    claude.ai connectors out (claude_cli.no_connector_env).

    TWOCAPTCHA_API_KEY is not passed: no granted verb reads it, and the
    resident's own copy sits in ~/.ea/.env (docs/ea/reimbursement.md).

    PATH puts ea-bot's own venv first, as run-agent.sh and ea-bot-shell.sh
    do, when that venv holds requirements.txt
    (claude_cli.resident_path_dirs). The service's PATH leads with the
    owner's venv, which ea-bot cannot enter (a private home), so without
    this a bare `python3` in a tool call was whatever system interpreter
    came next, with none of requirements.txt: on macOS every Google,
    requests and bs4 import failed. A venv that lacks a requirement does
    not lead: the lane keeps the service's PATH and the packages its
    python3 has.
    """
    lead = _claude_cli.resident_path_dirs(
        Path(EA_BOT_SCRIPT_DIR) / ".venv", Path(EA_BOT_HOME) / ".local" / "bin",
        SCRIPT_DIR / "requirements.txt")
    env_vars = [
        f"HOME={EA_BOT_HOME}",
        f"EA_DIR={EA_DIR}",
        "PATH=" + ":".join(lead + [os.environ.get("PATH", "/usr/bin:/usr/local/bin")]),
        f"PYTHONPATH={os.environ.get('PYTHONPATH', '')}",
    ]
    if run_id:
        env_vars.append(f"EA_RUN_ID={run_id}")
        env_vars += [f"{k}={v}" for k, v in _room_env(run_id).items()]
    passthrough = ["GRAPH_CLIENT_ID", "GRAPH_AUTHORITY", "GRAPH_AUTH_METHOD",
                   "GRAPH_REDIRECT_URI", "GRAPH_SCOPES",
                   "EA_SLACK_CHANNEL_ID"]
    # The Graph client secret is a long-lived credential. Under mail mediation
    # the owner-side mediator holds it (via its systemd EnvironmentFile) and the ea-bot
    # subprocess must never receive it. Pass it through only in the legacy
    # (unmediated) posture where ea-bot authenticates to Graph directly.
    # An argument list shows to every local account, so the secret goes as
    # a file the resident reads, never as a value.
    for var in passthrough:
        val = os.environ.get(var)
        if val:
            env_vars.append(f"{var}={val}")
    if not _mediation_enabled():
        from preprocessor import tool_gateway as _gateway
        secret_file = _gateway.sync_graph_secret_copy(EA_DIR)
        if secret_file:
            env_vars.append(f"GRAPH_CLIENT_SECRET_FILE={secret_file}")
    for k, v in (extra_env or {}).items():
        env_vars.append(f"{k}={v}")
    # A gateway lane signs in through the resident's copy of the token.
    claude_args = list(claude_args) + _claude_cli.key_helper_args(extra_env or {})
    if "EA_TURN_MODEL" not in (extra_env or {}):
        # The turn's model, for the mail release log's counts by model
        # (data only; the on-prem arm's gateway env names it `local`).
        named = next((str(claude_args[i + 1]) for i, a in enumerate(claude_args[:-1])
                      if a == "--model"), "")
        named = "".join(c for c in named if c.isalnum() or c in "._-")[:30]
        env_vars.append(f"EA_TURN_MODEL=claude:{named}" if named else "EA_TURN_MODEL=claude")
    for k, v in _claude_cli.no_connector_env(claude_args).items():
        env_vars.append(f"{k}={v}")
    return (["sudo", "-u", EA_BOT_USER, "env"] + env_vars + [CLAUDE_BIN]
            + _claude_cli.apply(claude_args, claude_bin=CLAUDE_BIN, as_ea_bot=True))


@dataclass
class ClaudeResult:
    """Structured result from a Claude subprocess invocation."""
    output: str
    cost_usd: float = 0.0
    usage: dict = field(default_factory=dict)
    num_turns: int = 0
    duration_ms: int = 0
    tool_calls: list = field(default_factory=list)   # [(tool_name, elapsed_s, args_dict)]
    returncode: int = 0
    stderr: str = ""
    # Gmail draft ids read from the Gmail draft tools' results as the run
    # streamed. The claude.ai MCP journals nothing, and the final reply
    # rarely quotes the id, so this is where an MCP draft is found.
    gmail_draft_ids: list = field(default_factory=list)
    # True only when the run hit its time limit; a run that failed to start
    # also has returncode -1. `stalled`: the stream went quiet for
    # STALL_SECONDS, rather than the whole turn reaching its ceiling.
    timed_out: bool = False
    stalled: bool = False
    # True when the user stopped the run (a `stop` in its thread).
    cancelled: bool = False
    # True when the CLI said that its login is gone, before any model wrote
    # a word: a reply that only quotes such a line is not one.
    login_lost: bool = False


def _stop_claude(proc: subprocess.Popen, grace_s: float = 10.0) -> None:
    """End a model run started through sudo. SIGTERM first, which sudo
    relays to the model CLI; a SIGKILL ends only sudo and leaves it running as
    an orphan that keeps writing to its session, a second driver once the
    thread resumes it. SIGKILL follows if the run outlasts the grace."""
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=grace_s)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
    except OSError:
        pass


def _feed_stdin(proc: subprocess.Popen, text: str) -> None:
    """Write the prompt to claude's stdin and close it. This runs in its own
    thread, so a child that exits before reading cannot block the reader
    on a full pipe."""
    try:
        proc.stdin.write(text)
        proc.stdin.close()
    except (OSError, ValueError):
        pass


from preprocessor import turn_cancel as _turn_cancel
from preprocessor import turn_progress as _turn_progress
from preprocessor import turn_watch as _turn_watch

# The model processes running now, by run id, so a `stop` in a thread
# can end that thread's turn (_cancel_thread_runs).
_LIVE_RUNS = _turn_cancel.LiveRuns(started=_renew_dispatch)
# Messages the user deleted. One that waits behind a running turn is
# withdrawn and never starts.
_WITHDRAWN = _turn_cancel.Withdrawn()


class _TurnCancelled(Exception):
    """The user stopped this turn while it ran; no reply is posted."""


_GMAIL_DRAFT_TOOLS = ("mcp__claude_ai_Gmail__create_draft",
                      "mcp__claude_ai_Gmail__update_draft")
# A tool_use of one of those in a transcript slice (the resident lane has
# the JSONL, not a parsed stream). The dispatch text can NAME the tools;
# only a tool_use record has them as "name".
_GMAIL_TOOL_USE_RE = re.compile(
    r'"name":\s*"mcp__claude_ai_Gmail__(?:create|update)_draft"')


def _is_gmail_draft_tool(tool_name: str, tool_input) -> bool:
    """A tool call whose result may carry a Gmail draft id: the Gmail MCP
    draft tools, or a Bash line writing a Gmail draft with gmail_client.py
    or mail_actions.py --provider gmail."""
    if tool_name in _GMAIL_DRAFT_TOOLS:
        return True
    if tool_name == "Bash" and isinstance(tool_input, dict):
        cmd = str(tool_input.get("command", ""))
        gmail = "gmail_client.py" in cmd or (
            "mail_actions.py" in cmd and ("--provider gmail" in cmd or "--provider=gmail" in cmd))
        return gmail and any(v in cmd for v in ("create-draft", "create-reply", "update-draft",
                                                "create-forward"))
    return False


def _raw_tool_markup(text) -> bool:
    """The on-prem model's call or result markup left in a reply: a turn
    that ended on a call the gateway could not parse. Such a reply is
    not an answer; the turn is redone on Claude."""
    return bool(re.search(r"</?tool_call>|</?tool_response>|<function=[\w.-]+>", text or ""))


def _called_gmail_draft_tool(tool_calls) -> bool:
    return any((tc[0] if tc else "") in _GMAIL_DRAFT_TOOLS for tc in (tool_calls or []))


# The email-author subagent's result is the body it wrote. The tool log
# keeps it whole: draft_ab pairs a new draft with the call that wrote it
# by that text, and a cut snippet would pair nothing.
AUTHOR_RESULT_CHARS = 4000

def _run_claude_streaming(
    claude_args: list[str],
    timeout: int = 600,
    label: str = "claude",
    _max_retries: int = 2,
    run_id: str = "",
    extra_env: dict | None = None,
    result_chars: int = 300,
    cwd: "Path | None" = None,
    progress: "_turn_progress.Progress | None" = None,
    stall: "float | None" = STALL_SECONDS,
    record: "dict | None" = None,
) -> ClaudeResult:
    """Run Claude subprocess with stream-json, logging tool calls in real-time.
    `progress` gets each tool call as it starts and ends, for the heartbeat.
    `timeout` is the run's ceiling; `stall` seconds without a stream line
    (None: no such limit) stops it earlier, as a hang.

    `cwd` is the run's working directory: the deployed tree by default,
    where Claude Code loads CLAUDE.md and CLAUDE.local.md; a lane directory
    (_lane_cwd) for a lane whose prompt is all its instructions.

    Replaces subprocess.run+capture_output for Claude invocations. Streams
    events from --output-format stream-json --verbose and logs each tool call
    at INFO level as it happens, giving full visibility into what Claude is doing.

    Retries automatically on transient API errors (500, 529 overloaded).

    With the work record on, the stream is kept as it passes and handed to
    it when the run ends (_turn_record_begin, _turn_record_end); `record`
    is what the dispatcher knows of the turn (its lane, room, thread).
    """
    # Swap or inject output format for streaming
    args = list(claude_args)
    for i, a in enumerate(args):
        if a == "--output-format":
            args[i + 1] = "stream-json"
            break
    else:
        args += ["--output-format", "stream-json"]
    if "--verbose" not in args:
        args.append("--verbose")
    # The prompt goes in on stdin, not as the -p argument: Linux caps one
    # argument at 128 KiB (MAX_ARG_STRLEN), and a fresh session's full
    # prompt with its thread history can pass that (E2BIG).
    prompt_text = None
    if "-p" in args and args.index("-p") + 1 < len(args):
        prompt_text = args.pop(args.index("-p") + 1)

    cmd = _sudo_claude_cmd(args, run_id=run_id, extra_env=extra_env)
    capture = _turn_record_begin(args, prompt_text, label=label, run_id=run_id,
                                 extra_env=extra_env, cwd=cwd, record=record)

    # Transient API errors worth retrying
    _RETRYABLE = ("500", "api_error", "Internal server error",
                  "529", "overloaded", "ECONNRESET", "ETIMEDOUT")

    # sudo's own environment. Claude's PATH is the `env PATH=` that
    # _sudo_claude_cmd sets, which overrides anything put here.
    _env = os.environ.copy()

    for attempt in range(1, _max_retries + 1):
        t0 = time.monotonic()
        tool_calls = []          # (tool_name, elapsed_s)
        pending_tools = {}       # tool_use_id -> (tool_name, start_time)
        gmail_draft_ids = []     # ids read from Gmail draft tool results
        result_event = None
        stderr_lines = []
        watchdog = None
        proc = None

        try:
            if _LIVE_RUNS.cancelled(run_id):
                return ClaudeResult(output="", cancelled=True)
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                stdin=subprocess.PIPE if prompt_text is not None else subprocess.DEVNULL,
                text=True, cwd=str(cwd or EA_BOT_SCRIPT_DIR), env=_env,
            )
            _LIVE_RUNS.register(run_id, proc)
            if prompt_text is not None and not _LIVE_RUNS.cancelled(run_id):
                threading.Thread(target=_feed_stdin, args=(proc, prompt_text),
                                 daemon=True).start()
            # The clocks hold while claude prints nothing (a long tool
            # call): the watchdog stops the run, and the read loop ends.
            watchdog = _turn_watch.Watchdog(proc, timeout, stall, _stop_claude)
            expired = watchdog.expired
            watchdog.start()

            for line in proc.stdout:
                if expired.is_set():
                    break
                watchdog.alive()

                line = line.strip()
                if not line:
                    continue
                if capture is not None:
                    try:
                        capture.add(line)
                    except Exception:
                        capture = None
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue

                etype = event.get("type", "")

                # --- Tool call detection ---
                if etype == "assistant":
                    msg = event.get("message", {})
                    for block in msg.get("content", []):
                        if block.get("type") == "tool_use":
                            tool_name = block.get("name", "?")
                            tool_id = block.get("id", "")
                            inp = block.get("input", {})
                            if isinstance(inp, dict):
                                # Truncated summary for log lines (60 chars
                                # per value) and the FULL dict for downstream
                                # consumers: the cut severs the subcommand
                                # name off a long Bash command line, so
                                # _format_scheduler_trace and
                                # _write_scheduler_dump read the full dict.
                                inp_summary = " ".join(
                                    f"{k}={str(v)[:60]}" for k, v in inp.items()
                                )[:150]
                                inp_full = inp
                            else:
                                inp_summary = str(inp)[:150]
                                inp_full = inp
                            log.info(f"  [{label}] tool_use: {tool_name} ({inp_summary})")
                            if tool_name in ("WebFetch", "WebSearch"):
                                # The owner-side copy the outbound review reads.
                                from preprocessor import web_tool_log as _web_tool_log
                                _web_tool_log.note(tool_name, inp_full, lane=label,
                                                   run_id=run_id)
                            if progress is not None:
                                progress.begin(tool_name, inp if isinstance(inp, dict) else {})
                            pending_tools[tool_id] = (
                                tool_name, time.monotonic(), inp_summary, inp_full,
                            )

                elif etype == "user":
                    msg = event.get("message", {})
                    for block in msg.get("content", []):
                        if block.get("type") == "tool_result":
                            tool_id = block.get("tool_use_id", "")
                            if tool_id in pending_tools:
                                tname, tstart, targs, tfull = pending_tools.pop(tool_id)
                                telapsed = time.monotonic() - tstart
                                is_err = block.get("is_error", False)
                                status = "ERR" if is_err else "ok"
                                content = block.get("content", "")
                                if isinstance(content, list):
                                    full_text = " ".join(
                                        c.get("text", "") for c in content
                                        if isinstance(c, dict))
                                    content = " ".join(
                                        c.get("text", "")[:80] for c in content
                                        if isinstance(c, dict)
                                    )
                                else:
                                    full_text = str(content)
                                if not is_err and _is_gmail_draft_tool(tname, tfull):
                                    for gid in _draft_events.gmail_ids_in(full_text):
                                        if gid not in gmail_draft_ids:
                                            gmail_draft_ids.append(gid)
                                # A turn the backstop will review keeps
                                # more of each result (result_chars).
                                keep = result_chars
                                if tname in ("Agent", "Task") and isinstance(tfull, dict) \
                                        and tfull.get("subagent_type") == "email-author":
                                    keep = max(keep, AUTHOR_RESULT_CHARS)
                                result_snippet = str(content)[:keep]
                                # (name, elapsed, args_summary,
                                # result_snippet, args_full_dict), plus the
                                # trace footer's summary of a scheduler
                                # call, read from the whole result: the
                                # snippet cuts a solver answer off before
                                # its second option.
                                row = (tname, telapsed, targs, result_snippet, tfull)
                                ident = _identify_scheduler_call(row)
                                if ident:
                                    row += (_summarize_scheduler_result(ident[0], full_text),)
                                tool_calls.append(row)
                                if progress is not None:
                                    progress.end(tname, tfull if isinstance(tfull, dict) else {}, telapsed)
                                snippet = result_snippet[:120].replace("\n", " ")
                                log.info(f"  [{label}] tool_result: {tname} {status} "
                                         f"({telapsed:.1f}s) {snippet}")

                elif etype == "rate_limit_event" and not extra_env:
                    # The plan's windows, for the reply footer and `usage`.
                    # A turn on the on-prem arm talks to the tool gateway,
                    # not to the Claude account, so its events are skipped.
                    _note_rate_limits(event, label)

                elif etype == "result":
                    result_event = event

            watchdog.cancel()
            if expired.is_set():
                _stop_claude(proc)
                raise subprocess.TimeoutExpired(cmd, watchdog.limit)
            proc.wait(timeout=10)
            _LIVE_RUNS.unregister(run_id)
            if _LIVE_RUNS.cancelled(run_id):
                log.info(f"[{label}] stopped by the user after {time.monotonic() - t0:.1f}s "
                         f"(tool_calls: {[t[0] for t in tool_calls]})")
                return _turn_record_end(capture, ClaudeResult(
                    output="", tool_calls=tool_calls, returncode=-3, stderr="",
                    gmail_draft_ids=gmail_draft_ids, cancelled=True))
            stderr_text = proc.stderr.read() if proc.stderr else ""
            stderr_lines = stderr_text.strip().splitlines()

        except subprocess.TimeoutExpired:
            if watchdog:
                watchdog.cancel()
            if proc is not None:
                _stop_claude(proc)
            _LIVE_RUNS.unregister(run_id)
            if _LIVE_RUNS.cancelled(run_id):
                return _turn_record_end(capture, ClaudeResult(
                    output="", tool_calls=tool_calls, returncode=-3, stderr="",
                    gmail_draft_ids=gmail_draft_ids, cancelled=True))
            elapsed = time.monotonic() - t0
            stalled = bool(watchdog is not None and watchdog.stalled)
            log.error(f"[{label}] {'stalled' if stalled else 'timed out'} after {elapsed:.1f}s "
                      f"(tool_calls: {[t[0] for t in tool_calls]})")
            return _turn_record_end(capture, ClaudeResult(
                output=(f"No output for {int(stall or 0)}s" if stalled
                        else f"Timed out after {timeout}s"),
                tool_calls=tool_calls,
                returncode=-1,
                stderr="",
                timed_out=True,
                stalled=stalled,
            ))
        except Exception as e:
            if watchdog:
                watchdog.cancel()
            if proc is not None:
                _stop_claude(proc)
            _LIVE_RUNS.unregister(run_id)
            if _LIVE_RUNS.cancelled(run_id):
                return _turn_record_end(capture, ClaudeResult(
                    output="", tool_calls=tool_calls, returncode=-3, stderr="",
                    gmail_draft_ids=gmail_draft_ids, cancelled=True))
            elapsed = time.monotonic() - t0
            log.error(f"[{label}] error after {elapsed:.1f}s: {e}")
            return _turn_record_end(capture, ClaudeResult(output=f"Error: {e}", returncode=-1, stderr=""))

        elapsed = time.monotonic() - t0

        # Parse the final result event
        if result_event:
            output_text = result_event.get("result", "").strip()
            cost = result_event.get("total_cost_usd", 0.0)
            usage = result_event.get("usage", {})
            n_turns = result_event.get("num_turns", 0)
            duration_ms = result_event.get("duration_ms", 0)
        else:
            output_text = ""
            cost = 0.0
            usage = {}
            n_turns = 0
            duration_ms = 0

        # The lane would post the CLI's 'Not logged in' line as the reply;
        # the user reads the fix instead, and the log says what happened.
        _hit = next((m for m in _LOGIN_LOST_MARKERS
                     if m in output_text or any(m in s for s in stderr_lines)), None)
        if _hit:
            log.error(f"[{label}] ea-bot's Claude login is gone: the CLI answered "
                      f"'{_hit}' (sentinel check ea_bot_login)")
            output_text = _login_lost_message()
        if not extra_env:       # the on-prem arm asks no Claude account
            _claude_login.note_run(result_event, _hit or "")

        # Summary log
        inp_tok = usage.get("input_tokens", 0)
        out_tok = usage.get("output_tokens", 0)
        cache_read = usage.get("cache_read_input_tokens", 0)
        tool_summary = ", ".join(f"{t[0]}({t[1]:.0f}s)" for t in tool_calls) or "none"
        log.info(f"[{label}] done in {elapsed:.1f}s | turns={n_turns} | "
                 f"tokens={inp_tok}+{cache_read}cache->{out_tok} | "
                 f"cost=${cost:.4f} | tools: {tool_summary}")

        # Anomalous-exit visibility: zero turns and zero output means the
        # subprocess started and died within milliseconds, so escalate
        # stderr/returncode to WARNING rather than losing them.
        anomalous = (n_turns == 0 and not output_text and elapsed < 1.0)
        if anomalous or proc.returncode != 0:
            log.warning(f"[{label}] anomalous exit: returncode={proc.returncode}, "
                        f"elapsed={elapsed:.3f}s, turns={n_turns}, "
                        f"output_len={len(output_text)}")
            if stderr_lines:
                for line in stderr_lines[-10:]:
                    log.warning(f"  [{label}] STDERR: {line.rstrip()}")
            else:
                log.warning(f"  [{label}] STDERR: (empty)")
        elif stderr_lines:
            for line in stderr_lines[-5:]:
                log.debug(f"  [{label}] STDERR: {line.rstrip()}")

        # Check for transient API errors — retry if found
        all_output = output_text + "\n".join(stderr_lines)
        if proc.returncode != 0 and any(s in all_output for s in _RETRYABLE):
            if attempt < _max_retries:
                wait = 5 * attempt
                log.warning(f"[{label}] transient API error (attempt {attempt}/{_max_retries}), "
                            f"retrying in {wait}s...")
                time.sleep(wait)
                continue
            log.error(f"[{label}] transient API error persisted after {_max_retries} attempts")

        return _turn_record_end(capture, ClaudeResult(
            output=output_text,
            cost_usd=cost,
            usage=usage,
            num_turns=n_turns,
            duration_ms=duration_ms,
            tool_calls=tool_calls,
            returncode=proc.returncode,
            stderr="\n".join(stderr_lines),
            gmail_draft_ids=gmail_draft_ids,
            login_lost=bool(_hit) and not usage.get("output_tokens"),
        ))

    # Should never reach here, but satisfy the return type
    return _turn_record_end(capture, ClaudeResult(output="Max retries exceeded", returncode=-1,
                                                  stderr=""))


def _turn_record_begin(args, prompt, *, label, run_id, extra_env, cwd, record):
    """The work record's capture of one Claude run's stream, or None: the
    record is off, or the run is the one-word usage refresh. What the
    command line says of the run (item_work.claude_meta: model, effort,
    session, on the gateway or not) and what the dispatcher knows
    (`record`) ride on it; never an environment value. Never raises."""
    if label == "usage":
        return None
    try:
        from preprocessor import item_work as _iw
        if not _iw.enabled():
            return None
        meta = {**_iw.claude_meta(args, extra_env), "label": label, "run_id": run_id,
                "reads": _iw.reads_of(run_id),
                "tree_run": cwd is None or str(cwd) == str(EA_BOT_SCRIPT_DIR),
                **({"cwd": str(cwd)} if cwd is not None else {}), **(record or {})}
        return _iw.Capture("claude-stream-json", prompt=prompt or "", meta=meta)
    except Exception:
        return None


def _turn_record_end(capture, result):
    """Hand the finished run to the work record (item_work.turn_capture,
    an in-memory hand-off to its recorder thread) and give back `result`
    as it came. Never raises, never waits on the store."""
    if capture is not None:
        try:
            from preprocessor import item_work as _iw
            _iw.turn_capture(capture, harness="claude-code", meta={
                "rc": result.returncode, "ok": result.returncode == 0 and not result.timed_out,
                "timed_out": bool(result.timed_out), "cancelled": bool(result.cancelled),
                "error": (result.output if result.returncode not in (0,) else "")[:200]})
        except Exception:
            pass
    return result
