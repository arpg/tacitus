"""The turn's run, its fourth phase: the run id and its dispatch, the live
scheduling agent, the pipeline and hosted arms, the heartbeat, the
Claude run with the remote arm's backstop and its redo on Claude, and
the session's bookkeeping, to the reply.

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import logging
import subprocess
import threading
import time
from preprocessor import (
    claude_cli as _claude_cli, cli_limit as _cli_limit, hosted_failure as _hosted_failure,
    model_routing as _routing, model_tiers as _tiers,
)
from preprocessor.chatbot.turns import (
    ROOM_TIMEOUT_SECONDS, STALL_SECONDS, _new_run_id, _register_dispatch,
)
from preprocessor.chatbot.claude_run import (
    ClaudeResult, _LIVE_RUNS, _TurnCancelled, _raw_tool_markup, _run_claude_streaming,
    _turn_progress,
)
from preprocessor.chatbot.turn_prompt import _build_allowed_tools, _needs_mcp, _prompt_size_record
from preprocessor.chatbot.arms import (
    _HARNESS_TURNS, _backstop_remote_turn, _ended_turn, _hosted_fallback_notice, _model_flags,
    _pipeline_scheduling_live, _redo_name, _remote_scheduling_live, _restore_remote_revisions,
    _settle_withheld_revisions, _settled_lines, _turn_lane, _used_scheduling_tools,
    _withdraw_remote_turn,
)
from preprocessor.chatbot.replies import _TURN_ITEMS
from preprocessor.chatbot.send_cards import _begin_run_tally
from preprocessor.chatbot.staged_posting import _post_claimed_actions
from preprocessor.chatbot.quick import _quick_failed
from preprocessor.chatbot.room_scope import _channel_scope

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py when it imports this module (chatbot.bind):
# the bot's own objects, made once at its start and never replaced.
BOUND = (
    "BACKSTOP_RESULT_CHARS", "CANCEL_HINT_S", "CHANNEL_ID", "EA_BOT_SCRIPT_DIR", "FRONTEND",
    "MODEL", "REMOTE_ARM_ARGS", "REMOTE_ARM_TIMEOUT_S", "_DISALLOWED_TOOLS", "_swap_reaction",
    "_turn_control_web",
)
BACKSTOP_RESULT_CHARS = None
CANCEL_HINT_S = None
CHANNEL_ID = None
EA_BOT_SCRIPT_DIR = None
FRONTEND = None
MODEL = None
REMOTE_ARM_ARGS = None
REMOTE_ARM_TIMEOUT_S = None
_DISALLOWED_TOOLS = None
_swap_reaction = None
_turn_control_web = None


def _turn_run(st, *, channel, thread_ts, msg_ts, user_msg, turn_msg, user_id, is_thread_reply,
              session_key, skey, sched_lane, task_block, needed_modules, scheduling_only, arm,
              arm_env, arm_fallback, arm_backstop, remote_turn, pipeline_turn, pipeline_model,
              hosted_turn_rec, run_model, run_effort, session_id, resuming, session_meta, prompt,
              full_prompt, fresh_parts, fresh_kind, prompt_cwd, claude_prompt, prompt_rec, draining):
    """4. The run (handle_message_async): the draft journal's offset, the
    run id and its dispatch, the live scheduling agent, the pipeline and
    hosted arms, the heartbeat, the Claude run with the remote arm's
    backstop, and the session's bookkeeping, to the reply or the line for an
    empty one. None when a restart cut the run short: it stays registered for
    the next instance. `draining` reads the bot's _DRAINING as the model
    returns, since the SIGTERM handler sets it while the run goes."""
    from preprocessor import session_registry as _sessions
    # Draft-events journal: snapshot the offset so we can read exactly
    # the mutations this run performs (replaces stdout regex scanning).
    from preprocessor import draft_events as _draft_events
    st.journal_offset = _draft_events.offset()
    # Run identity: stamped into the Claude subprocess env, so every
    # draft record it produces names THIS dispatch and a concurrent
    # thread cannot claim it. Also registered so the out-of-band
    # sweepers know a turn is live in this thread.
    st.run_id = _new_run_id(proactive=user_id == "proactive-scheduler")
    st.run_started = time.time()
    # A project or session room's turn gets the longer limit; a
    # project room's turn files the rows it adds under its project
    # (_room_env).
    turn_room = _channel_scope(channel) if channel != CHANNEL_ID else None
    if turn_room:
        st.run_timeout = ROOM_TIMEOUT_SECONDS
    room_project = ""
    if turn_room and turn_room.get("kind", "project") == "project":
        room_project = turn_room.get("project") or ""
    _begin_run_tally()
    _register_dispatch(st.run_id, channel, thread_ts, msg_ts=msg_ts, user_msg=user_msg,
                       user_id=user_id, is_thread_reply=is_thread_reply,
                       session_key=session_key, room_project=room_project)

    t0 = time.monotonic()
    # The scheduling channel and the proactive scheduler on the remote
    # agent (scheduling switch at enforce): the agent answers the turn
    # itself, with its writes under this run id, so the draft journal
    # and the event claims below surface its Send and Create buttons
    # exactly as they would Claude's. None means Claude takes the turn.
    live_cr = None
    if scheduling_only and (sched_lane or user_id == "proactive-scheduler"):
        live_cr = _remote_scheduling_live(
            run_id=st.run_id, channel=channel, thread_ts=thread_ts, msg_ts=msg_ts,
            user_msg=user_msg, user_id=user_id, task_block=task_block)
    # The pipeline arm (model_arms, arm "pipeline"): a scheduling turn
    # in the scheduling channel runs on sched_pipeline behind the
    # Claude backstop; anything else, a hand-off or a withhold is
    # Claude's turn, with the arm's own row kept for the scorecard.
    if live_cr is None and arm == "pipeline":
        # The arm's own lanes (model_arms) decided the draw, so a pure
        # scheduling ask in any drawn lane runs on the pipeline.
        # A turn that is not a scheduling ask is Claude's with no
        # pipeline row: the pipeline did not run, so the scorecard
        # has nothing of it to measure.
        if scheduling_only:
            live_cr, pipeline_turn = _pipeline_scheduling_live(
                run_id=st.run_id, channel=channel, thread_ts=thread_ts, msg_ts=msg_ts,
                user_msg=user_msg, user_id=user_id, task_block=task_block)
            if live_cr is None:
                arm_fallback = pipeline_turn["fallback"]
                remote_turn = {"cr": ClaudeResult(output="", returncode=0, num_turns=pipeline_turn["steps"]),
                               "elapsed_s": pipeline_turn["seconds"], "model": pipeline_model,
                               "backstop": pipeline_turn.get("backstop"), "withdrawn": pipeline_turn.get("withdrawn", 0),
                               "arm": "pipeline"}
                log.warning(f"model arm: pipeline turn {arm_fallback}; Claude takes the turn on {run_model}")
        else:
            log.info(f"model arm: pipeline drawn, not a scheduling ask; Claude takes the turn on {run_model}")
        arm, arm_env = "claude", None
    if live_cr is None:
        _LIVE_RUNS.begin(st.run_id)
        st.set_turn_control(True)
    # Heartbeat: every 3 minutes, what the turn is doing so far (the
    # tool calls as phrases), in one message edited in place; "Still
    # working" only before the first tool call. It covers the Codex
    # arm below and the Claude run. A long turn is not cut while it
    # works: past CANCEL_HINT_S the line says how to stop it.
    progress = _turn_progress.Progress()
    st.heartbeat_stop = threading.Event()
    def _heartbeat():
        ref = None
        while not st.heartbeat_stop.wait(180):
            text = progress.summary() or (
                f":hourglass_flowing_sand: Still working... ({progress.minutes()}m)")
            if time.monotonic() - progress.started >= CANCEL_HINT_S:
                text += (" Tap Cancel under your request to stop."
                         if st.turn_control_open and _turn_control_web is FRONTEND
                         else " Say `cancel` to stop.")
            try:
                if ref is not None and FRONTEND.update(ref, text):
                    continue
                ref = FRONTEND.post(channel=channel, thread_ts=thread_ts, text=text)
            except Exception:
                ref = None
    hb_thread = threading.Thread(target=_heartbeat, daemon=True)
    hb_thread.start()

    # A hosted arm on a harness of its own (_HARNESS_TURNS; the Codex
    # arm, model_arms arm "codex": `use codex`, `@codex`, the switch):
    # the prompt this turn built runs on Codex as the resident
    # (codex_turn.run_turn, live), on a Codex thread kept per chat
    # thread. Codex's answer takes the turn, and the drafts and staged
    # events it made are surfaced by run id as after a Claude turn. A
    # harness error or an empty answer hands the turn to Claude where
    # Claude is set up too; elsewhere the turn ends and says why.
    if live_cr is None:
        drawn, arm = arm, _routing.run_arm(arm)
        if arm != drawn:
            # The drawn arm's model is not set up on this computer.
            log.info(f"model arm: {drawn} is not set up here; {arm} takes the turn")
            run_model, run_effort = _tiers.model_for(arm, default_model=MODEL)
    hosted_harness = _routing.harness_of(arm)
    harness_turn = _HARNESS_TURNS.get(hosted_harness)

    def _harness_run(turn, text: str) -> "ClaudeResult | None":
        """One turn on a harness of its own. Codex gets what a Claude run in
        this turn's directory loads by itself (codex_turn.context_block):
        the deployed tree, or the lane directory of the scheduling and slim
        reply prompts."""
        nonlocal hosted_turn_rec
        got, hosted_turn_rec = turn(
            prompt=text, fresh_prompt=full_prompt, run_id=st.run_id, thread_ts=thread_ts,
            lane=_turn_lane(channel, user_id), progress=progress,
            claude_cwd=str(prompt_cwd or EA_BOT_SCRIPT_DIR), user_text=user_msg)
        if _LIVE_RUNS.cancelled(st.run_id):
            raise _TurnCancelled()
        return got

    def _no_other_model(failed: str) -> "ClaudeResult":
        """The end of a turn whose model gave no answer and which no other
        model takes over: its line, with Try again."""
        nonlocal hosted_turn_rec
        hosted_turn_rec = {"harness_error": "no answer", **(hosted_turn_rec or {})}
        _quick_failed(channel, thread_ts, msg_ts, turn_msg, "error", side=session_key)
        st.failed_ref = True
        return _ended_turn(failed, hosted_turn_rec)

    if live_cr is None and harness_turn is not None:
        live_cr = _harness_run(harness_turn, prompt)
        if live_cr is None and not _routing.fallback(arm):
            live_cr = _no_other_model(arm)
        if live_cr is None:
            harness_error = str((hosted_turn_rec or {}).get("harness_error") or "no answer")
            arm_fallback = (f"{arm}:" + harness_error)[:160]
            provider = _routing.for_model(arm)
            st.hosted_notice = _hosted_fallback_notice(harness_error, provider.name if provider else arm) + "\n\n"
            log.warning(f"model arm: {arm_fallback}; Claude takes the turn on {MODEL}")
            run_model, run_effort = MODEL, ""
        arm, arm_env = "claude", None
    use_mcp = _needs_mcp(user_msg, needed_modules, is_thread_reply)
    if resuming and session_meta.get("use_mcp"):
        # A session that started with MCP tools keeps them: mid-
        # conversation tool vanishing makes the model flail.
        use_mcp = True
    # A remote arm has no claude.ai login, so no connectors; a turn the
    # live scheduling agent answered is Claude's for the records.
    if live_cr is not None:
        arm, arm_env = "claude", None
    if arm == "remote":
        use_mcp = False
    allowed_tools = _build_allowed_tools(use_mcp)
    log.info(f"MCP servers: {'enabled' if use_mcp else 'SKIPPED'}")

    def _claude_args_for(p: str, session_flags: list[str]) -> list[str]:
        # An adopted session may carry the model and effort it was
        # held in (a Fable shell conversation stays Fable in Slack, a
        # room runs its specialist at the pinned effort); otherwise the
        # bot's own model at the CLI's default effort.
        args = [
            "-p", p,
            *_model_flags(run_model, run_effort),
            "--output-format", "json",
            "--allowedTools", allowed_tools,
        ] + session_flags + arm_args
        if _DISALLOWED_TOOLS:
            args += ["--disallowedTools", _DISALLOWED_TOOLS]
        if not use_mcp:
            # No MCP server and no claude.ai connector. The flag takes
            # no value; _sudo_claude_cmd adds the connector switch.
            # With MCP on, every connector of the shared account loads,
            # and the lane's dontAsk mode (claude_cli.apply) leaves only
            # the read tools _MCP_TOOLS names reachable.
            args += ["--strict-mcp-config"]
        if "--bare" not in args:
            # The Claude Code plugins that enabled agent plugins declare
            # (docs/plugins.md, claude_plugin); the remote arm's bare
            # harness takes none.
            args = _claude_cli.plugin_dir_flags() + args
        return args

    # What the work record keeps of the turn beside its stream (a
    # Replies row's or a Home note's item comes from item_work.about).
    turn_record = {"lane": "chat", "room": _turn_lane(channel, user_id), "side": bool(session_key),
                   "channel": channel, "thread": thread_ts, "prompt_size": prompt_rec}
    turn_record.update(_TURN_ITEMS.pop(str(msg_ts), None) or {})   # a hand-off's, a desk ask's items
    run_kw = {"extra_env": arm_env, "record": turn_record,
              "result_chars": BACKSTOP_RESULT_CHARS if arm == "remote" else 300}
    # The arm's harness is bare: the three tools its prompt names and
    # nothing else, no CLAUDE.md or memory discovery, no hooks (the
    # lanes define none). Measured on the first live turn: the same
    # prompt arrived inside 117k characters of tool schemas and
    # operating instructions written for Claude; bare, it is 4k.
    arm_args = list(REMOTE_ARM_ARGS) if arm == "remote" else []
    full_timeout = st.run_timeout
    if arm == "remote":
        st.run_timeout = min(st.run_timeout, REMOTE_ARM_TIMEOUT_S)
    if live_cr is not None:
        cr = live_cr
    elif resuming:
        cr = _run_claude_streaming(
            _claude_args_for(prompt, ["--resume", session_id]),
            timeout=st.run_timeout, label="mono", run_id=st.run_id, **run_kw,
            cwd=_sessions.session_cwd(session_id), progress=progress)
        if cr.cancelled or _LIVE_RUNS.cancelled(st.run_id):
            raise _TurnCancelled()
        # A timeout (rc -1) is not a failed resume: the session holds the
        # turn so far, and the thread's next message resumes it there.
        if cr.returncode != -1 and (cr.returncode != 0 or not cr.output):
            # Resume failed (session file gone / corrupt). Invalidate,
            # mint a fresh session, and re-run with the FULL prompt —
            # which still includes the fetched thread history, so no
            # context is lost beyond the model's internal memory.
            log.warning(
                f"Session resume failed (rc={cr.returncode}, "
                f"output={'empty' if not cr.output else 'present'}, "
                f"stderr tail: {(cr.stderr or '')[-300:]!r}) — "
                f"falling back to fresh session")
            _sessions.invalidate(skey)
            session_id, resuming, session_meta = _sessions.lookup(skey)
            prompt = full_prompt
            prompt_rec = _prompt_size_record(prompt, fresh_parts, kind=fresh_kind, fresh=True,
                                             run_dir=prompt_cwd, arm=arm, room=_turn_lane(channel, user_id),
                                             thread=is_thread_reply)
            cr = _run_claude_streaming(
                _claude_args_for(prompt, ["--session-id", session_id]),
                timeout=st.run_timeout, label="mono", run_id=st.run_id, **run_kw,
                cwd=prompt_cwd, progress=progress)
    else:
        cr = _run_claude_streaming(
            _claude_args_for(prompt, ["--session-id", session_id]),
            timeout=st.run_timeout, label="mono", run_id=st.run_id, **run_kw,
            cwd=prompt_cwd, progress=progress)
    st.heartbeat_stop.set()
    elapsed = time.monotonic() - t0

    def _rerun_on_claude(reason: str, withdrawn: int = 0) -> "ClaudeResult":
        """The remote arm's turn did not stand (it failed, or the
            backstop withheld it): Claude takes the same message in a
            fresh session with the full prompt, as after a failed resume.
            Where Claude is not set up, the hosted model that is takes it
            on its own harness, or the turn ends and says why.
            The run id stays, so the drafts Claude makes get their cards.
            The arm's own result, clock and model are kept for its row of
            the scorecard; `withdrawn` is the count of its drafts deleted."""
        nonlocal arm, arm_env, arm_fallback, run_model, run_effort, remote_turn
        nonlocal session_id, resuming, session_meta, elapsed, run_kw, arm_args
        nonlocal live_cr, hosted_harness
        arm_fallback = reason
        remote_turn = {"cr": cr, "elapsed_s": elapsed, "model": run_model,
                       "backstop": arm_backstop, "withdrawn": int(withdrawn)}
        arm, arm_env, arm_args = _routing.run_arm("claude"), None, []
        redo_harness = _routing.harness_of(arm)
        redo_turn = _HARNESS_TURNS.get(redo_harness)
        if redo_turn is not None:
            log.warning(f"model arm: remote turn {reason}; {arm} takes the turn")
            hosted_harness, st.run_timeout = redo_harness, full_timeout
            run_model, run_effort = _tiers.model_for(arm, default_model=MODEL)
            live_cr = _harness_run(redo_turn, claude_prompt) or _no_other_model(arm)
            arm, elapsed = "claude", time.monotonic() - t0
            return live_cr
        run_kw = {"extra_env": None, "result_chars": 300, "record": turn_record}
        st.run_timeout = full_timeout
        from preprocessor import ea_config as _ea_config
        run_model = (_ea_config.get_models().get("scheduler") or MODEL) if sched_lane else MODEL
        run_effort = (_ea_config.get_efforts().get("scheduler") or "") if sched_lane else ""
        log.warning(f"model arm: remote turn {reason}; Claude takes the turn on {run_model}")
        _sessions.invalidate(skey)
        session_id, resuming, session_meta = _sessions.lookup(skey)
        r = _run_claude_streaming(
            _claude_args_for(claude_prompt, ["--session-id", session_id]),
            timeout=st.run_timeout, label="mono", run_id=st.run_id, cwd=prompt_cwd, progress=progress,
            record=turn_record)
        elapsed = time.monotonic() - t0
        return r

    if cr.cancelled:
        raise _TurnCancelled()
    if live_cr is None and arm == "remote" and (
            cr.timed_out or cr.returncode != 0 or not (cr.output or "").strip()
            or _raw_tool_markup(cr.output)):
        cr = _rerun_on_claude("timeout" if cr.timed_out else "error" if cr.returncode != 0
                              else "empty" if not (cr.output or "").strip() else "markup")
    elif live_cr is None and arm == "remote" and (
            scheduling_only or "scheduling" in needed_modules
            or _used_scheduling_tools(cr.tool_calls)):
        # Every scheduling write the on-prem arm makes goes through the
        # Claude backstop before a button is posted: a withheld turn's
        # drafts are deleted, its staged events dropped, and Claude
        # takes the turn. A review that fails withholds too.
        try:
            arm_backstop, staged = _backstop_remote_turn(
                cr, run_id=st.run_id, journal_offset=st.journal_offset, run_started=st.run_started,
                thread_ts=thread_ts, channel=channel, user_msg=user_msg, task_block=task_block,
                stage_token=st.stage_tok)
        except Exception as e:
            log.warning(f"remote backstop failed, withholding the turn: {e}")
            arm_backstop, staged = {"verdict": "withhold", "note": "the review failed; fail closed",
                                    "issues": [{"kind": "other", "detail": f"review failed: {e}"[:200]}]}, []
        if arm_backstop is not None and arm_backstop.get("verdict") != "ok":
            gone = _withdraw_remote_turn(st.run_id, st.journal_offset)
            back, retired = _settle_withheld_revisions(
                _restore_remote_revisions(st.run_id, st.journal_offset), "remote backstop")
            reasons = ([str(i.get("detail") or "").strip() for i in arm_backstop.get("issues") or []]
                       or [str(arm_backstop.get("note") or "").strip()])
            reasons = [r for r in reasons if r]
            log.warning(f"remote backstop withheld the turn ({'; '.join(reasons)}); drafts withdrawn {gone}, "
                        f"put back {back}, cards retired {retired}")
            # Each reason whole, on its own line: the user reads these.
            FRONTEND.post(channel=channel, thread_ts=thread_ts,
                          text=f":shield: The on-prem draft was withheld. Redoing it on {_redo_name()}."
                               + "".join(f"\n• {r}" for r in reasons) + _settled_lines(back, retired))
            cr = _rerun_on_claude("backstop", withdrawn=len(gone))
        elif staged:
            # The staged events the review passed get their buttons
            # now; the claim below finds nothing more.
            _post_claimed_actions(channel, thread_ts, staged, "mono")

    if cr.cancelled or _LIVE_RUNS.cancelled(st.run_id):
        raise _TurnCancelled()
    if cr.timed_out:
        raise subprocess.TimeoutExpired(["claude"], STALL_SECONDS if cr.stalled else st.run_timeout)
    if cr.returncode == -1:
        raise RuntimeError(cr.output or "claude did not start")

    # Session bookkeeping: the thread's next reply resumes this
    # conversation; remember MCP availability for flag consistency.
    # A turn the remote agent answered has no Claude session to keep.
    if live_cr is None:
        try:
            _sessions.mark_used(skey)
            _sessions.remember(skey, use_mcp=use_mcp)
            _sessions.prune()  # registry hygiene: drop entries idle > 14d
        except Exception as e:
            log.warning(f"session registry update failed: {e}")

    response = cr.output
    if live_cr is None and cr.returncode and _cli_limit.classify(stderr=response or cr.stderr):
        # Claude Code's own limit line in place of an answer: no other
        # model takes the turn, and the line says when to ask again.
        response = _hosted_failure.ended(response or cr.stderr, _routing.base().name,
                                         started_work=bool(cr.tool_calls))
        _quick_failed(channel, thread_ts, msg_ts, turn_msg, "error", side=session_key)
        st.failed_ref = True
    elif live_cr is None and cr.login_lost:
        # Claude is signed out: the line says so, and Try again goes under it.
        _quick_failed(channel, thread_ts, msg_ts, turn_msg, "error", side=session_key)
        st.failed_ref = True
    if not response and draining() and cr.returncode in (143, -15):
        # A restart's SIGTERM reached the subprocess (systemd signals
        # the whole cgroup, so the drain cannot shield it). The run
        # stays in the inflight file and the next instance re-dispatches
        # the same message; its session holds the work done so far.
        # No warning in the thread: the request is not lost.
        log.warning(f"restart cut this run short (rc={cr.returncode}, elapsed={elapsed:.0f}s); "
                    f"left in the inflight file for the next instance")
        st.keep_inflight = True
        _swap_reaction(channel, msg_ts, "eyes", "hourglass_flowing_sand")
        return
    if not response:
        # Anomalous: Claude exited with nothing. Don't claim "Done" —
        # the request was NOT handled. Surface that clearly so the
        # user re-prompts rather than assuming the action landed.
        log.warning(
            f"Claude returned empty output (rc={cr.returncode}, "
            f"elapsed={elapsed:.2f}s, turns={cr.num_turns}); "
            f"stderr (last 500 chars): {(cr.stderr or '')[-500:]!r}"
        )
        response = (
            ":warning: Claude returned no output — request not handled. "
            "Please re-send your message, ideally as a new top-level "
            "message rather than a thread reply if you were replying in "
            "a thread. (See the bot's log for stderr.)"
        )
        _quick_failed(channel, thread_ts, msg_ts, turn_msg, "no_output",
                      side=session_key)
        st.failed_ref = True
    return (cr, response, elapsed, live_cr, use_mcp, run_kw, hosted_harness, _claude_args_for, arm,
            arm_backstop, arm_fallback, remote_turn, pipeline_turn, hosted_turn_rec, run_model,
            run_effort, session_id, resuming, prompt, prompt_rec)
