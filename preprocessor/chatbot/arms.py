"""The reply check for project rooms, and the turns the arms beside Claude
Code run: the Codex harness and its ghost window, the remote model's
scheduling turns and pipeline, what a withheld turn puts back, and
Claude's backstop of a remote turn.

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import json
import logging
import os
import subprocess
import threading
import time
from datetime import datetime, timezone
from log_paths import owner_log as _owner_log
from preprocessor import hosted_failure as _hosted_failure, model_routing as _routing
from preprocessor.chatbot.sched_trace import _scheduler_trace_summary
from preprocessor.chatbot.turns import _room_env
from preprocessor.chatbot.claude_run import ClaudeResult, _LIVE_RUNS
from preprocessor.chatbot.staged_claims import _claim_event_actions, _remote_llm_note
from preprocessor.chatbot.send_cards import _refresh_send_confirmation
from preprocessor.chatbot.drafts import (
    _draft_confirmation_state, _load_draft_confirms, _replace_buttons_with_status,
)
from preprocessor.chatbot.draft_reads import _fetch_draft_body
from preprocessor.chatbot.room_scope import _channel_scope

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py when it imports this module (chatbot.bind):
# the bot's own objects, made once at its start and never replaced.
BOUND = ("CHANNEL_ID", "FRONTEND", "SCHED_CHANNEL_ID", "SCRIPT_DIR", "_USER_EMAIL")
CHANNEL_ID = None
FRONTEND = None
SCHED_CHANNEL_ID = None
SCRIPT_DIR = None
_USER_EMAIL = None


_REPLY_CHECK_LOG = _owner_log("reply-check.jsonl")


def _read_thread_for_check(conversation_id: str) -> list[dict] | None:
    """The thread's messages, oldest first, for the reply check's code
    read (graph_actions.py get-conversation, as the inbox pre-search runs
    it). None when the read fails."""
    try:
        r = subprocess.run(
            ["python3", str(SCRIPT_DIR / "preprocessor" / "graph_actions.py"),
             "get-conversation", "--conversation-id", conversation_id,
             "--top", "25", "--max-chars", "200"],
            capture_output=True, text=True, timeout=20, cwd=str(SCRIPT_DIR))
        data = json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else {}
    except Exception:
        return None
    if not isinstance(data, dict) or data.get("error"):
        return None
    return data.get("messages") or []


def _reply_check_code(check: dict, reply: str, tool_calls) -> dict:
    """The reply check's first try: settle each flagged status claim with
    one read in code (preprocessor/reply_verify.py). `settled` is True only
    when every flagged claim held; otherwise the second pass runs."""
    try:
        from preprocessor import reply_verify as _rv
        tool_text = "\n".join(
            str((tc[4] or {}).get("command", "")) if len(tc) > 4 and isinstance(tc[4], dict)
            else str(tc[2] if len(tc) > 2 else "") for tc in tool_calls or [])
        return _rv.settle(check, reply, tool_text, known=_rv.ledger_known,
                          get_entry=_rv.ledger_row, read_thread=_read_thread_for_check,
                          user_email=_USER_EMAIL)
    except Exception as e:
        log.warning(f"reply check code read failed: {e}")
        return {"settled": False, "results": [], "reads": {"ledger": 0, "mail": 0, "web": 0},
                "why": f"error: {e}"}


def _reply_check_log(record: dict) -> None:
    """One JSONL line per turn the check examined (reply_check.record): a
    bounce carries its reasons, patterns and second pass, a turn that held
    its time and cost only. reply_check_report.py reads them."""
    try:
        _REPLY_CHECK_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(_REPLY_CHECK_LOG, "a") as f:
            f.write(json.dumps(record, default=str) + "\n")
    except Exception as e:
        log.warning(f"reply-check log failed: {e}")


def _model_flags(model: str, effort: str = "") -> list[str]:
    """--model and, when the lane or room pins one, --effort. Effort rides
    beside the model because the CLI's default effort differs by model: a
    model change on its own would change effort silently."""
    flags = ["--model", model]
    if effort:
        flags += ["--effort", effort]
    return flags


_SCHED_TOOL_MARKERS = ("scheduling_engine", "booking_link", "poll_filler",
                       "pending-event")


def _used_scheduling_tools(tool_calls) -> bool:
    """True when the turn ran a scheduling tool or staged an event: the
    scheduling shadow's trigger, beside the keyword detector, which misses
    a follow-up that names no scheduling word."""
    for t in tool_calls or []:
        args = t[4] if len(t) > 4 and isinstance(t[4], dict) else {}
        text = " ".join(str(x) for x in (args.get("command"), args.get("file_path"),
                                         t[2] if len(t) > 2 else "") if x)
        if any(m in text for m in _SCHED_TOOL_MARKERS):
            return True
    return False


def _remote_llm_shadow_scheduling(*, run_id, channel, thread_ts, msg_ts, user_msg,
                                  user_id, task_block, mixed, cr, elapsed, response) -> None:
    """Hand one finished scheduling turn to the remote-LLM shadow agent,
    which re-runs it in its own process, records what it would have done
    and posts nothing. Returns at once; with the switch off the agent's
    enqueue is a no-op."""
    if user_id == "proactive-scheduler":
        lane = "proactive"
    elif SCHED_CHANNEL_ID and channel == SCHED_CHANNEL_ID:
        lane = "sched-channel"
    elif FRONTEND.is_dm(channel):
        lane = "dm"
    elif channel == CHANNEL_ID:
        lane = "main"
    else:
        lane = "room"
    calls = []
    for t in cr.tool_calls:
        summary = t[2] if len(t) > 2 else ""
        if len(t) > 4 and isinstance(t[4], dict) and t[4].get("command"):
            summary = t[4]["command"]
        calls.append([str(t[0]), round(float(t[1] or 0), 1), str(summary)[:600]])
    job = {
        "run_id": run_id, "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "channel": channel, "thread_ts": thread_ts, "msg_ts": msg_ts, "lane": lane,
        "mixed": bool(mixed), "user_msg": user_msg, "task_block": task_block,
        "claude": {"reply": response, "tool_calls": calls,
                   "elapsed_s": round(float(elapsed or 0), 1), "returncode": cr.returncode},
    }
    threading.Thread(target=_remote_llm_note, args=("enqueue_shadow", job),
                     daemon=True).start()


def _codex_turn_live(*, prompt, fresh_prompt, run_id, thread_ts, lane,
                     progress=None, claude_cwd=None, user_text="") -> "tuple[ClaudeResult | None, dict]":
    """The Codex arm's turn (codex_turn.run_turn, live): the prompt this
    turn built, on Codex as the resident, on the chat thread's own Codex
    thread. Returns (the result to post, the harness record), or (None,
    record) when it gave no answer (_harness_result)."""
    watch = _hosted_failure.Watch(progress.codex_event if progress is not None else None)
    try:
        from preprocessor import codex_turn as _ct
        rec = _ct.run_turn(prompt, thread_key=thread_ts, run_id=run_id, live=True,
                           fresh_prompt=fresh_prompt, lane=lane, claude_cwd=claude_cwd,
                           user_text=user_text, summarize=_scheduler_trace_summary,
                           on_event=watch,
                           on_process=lambda proc: _LIVE_RUNS.register(run_id, proc),
                           is_cancelled=lambda: _LIVE_RUNS.cancelled(run_id),
                           env=_room_env(run_id))
    except Exception as e:
        log.warning(f"codex arm: raised: {e}")
        rec = {"harness_error": str(e)[:200] or "it raised"}
    finally:
        _LIVE_RUNS.unregister(run_id)
    # A run that is cut off returns no calls: the watch saw them.
    rec["tool_calls"] = rec.get("tool_calls") or watch.calls
    rec["started_work"] = bool(watch.started_work or rec.get("files"))
    return _harness_result("codex", rec)


def _antigravity_turn_live(*, prompt, fresh_prompt, run_id, thread_ts, lane,
                           progress=None, claude_cwd=None, user_text="") -> "tuple[ClaudeResult | None, dict]":
    try:
        from preprocessor import antigravity_turn
        rec = antigravity_turn.run_turn(
            fresh_prompt or prompt, run_id=run_id, claude_cwd=claude_cwd, user_text=user_text,
            summarize=_scheduler_trace_summary, env=_room_env(run_id),
            on_process=lambda proc: _LIVE_RUNS.register(run_id, proc),
            is_cancelled=lambda: _LIVE_RUNS.cancelled(run_id))
    except Exception as e:
        log.exception("Antigravity turn failed")
        rec = {"harness_error": str(e)[:200], "started_work": True}
    finally:
        _LIVE_RUNS.unregister(run_id)
    return _harness_result("antigravity", rec, rec.get("usage"))


def _harness_result(arm: str, rec: dict, usage: dict | None = None) -> "tuple[ClaudeResult | None, dict]":
    """The turn a harness's record amounts to: its answer, or None when it
    gave none and had started no work, so another model may take the turn.
    A turn that had started work (hosted_failure.Watch, or the harness's
    own word) ends here with a plain line and its calls, so the cards of
    what it staged appear and no request runs twice."""
    if rec.get("cancelled"):
        return ClaudeResult(output="", cancelled=True), rec
    error = str(rec.get("harness_error") or "")
    if not error and not str(rec.get("output") or "").strip():
        error = rec["harness_error"] = "no answer"
    if error:
        log.warning(f"{arm} arm: no answer: {error}")
        if not rec.get("started_work"):
            return None, rec
        return _ended_turn(arm, rec), rec
    log.info(f"{arm} arm: answered in {rec['duration_ms'] / 1000:.1f}s, {len(rec['tool_calls'])} commands, "
             f"thread {str(rec.get('thread_id') or '')[:8]}")
    return ClaudeResult(output=rec["output"], tool_calls=rec["tool_calls"], returncode=0,
                        num_turns=rec["num_turns"], duration_ms=rec["duration_ms"],
                        usage=usage or {}), rec


def _provider(arm: str) -> str:
    m = _routing.for_model(arm)
    return m.name if m else arm


def _ended_turn(arm: str, rec: dict) -> "ClaudeResult":
    """The end of a turn no other model takes over: the arm's model, why it
    gave no answer and what to do, in plain words."""
    return ClaudeResult(output=_hosted_failure.ended(str(rec.get("harness_error") or ""), _provider(arm),
                                                     started_work=bool(rec.get("started_work"))),
                        returncode=1, tool_calls=rec.get("tool_calls") or [])


def _redo_name() -> str:
    """The name of the hosted model that takes a turn the owner's own model
    or an agent handed off (model_routing.run_arm)."""
    try:
        return _provider(_routing.run_arm(_routing.base().arm))
    except _routing.RoutingRefused:
        return _routing.base().name


def _hosted_fallback_notice(error: str, provider: str = "Codex") -> str:
    """The line above the answer of the model that took the turn over."""
    return _hosted_failure.fell_back(error, provider, _routing.base().name)


# The turn runner of each hosted harness besides Claude Code's own, by
# harness (model_routing.harness_of): a hosted arm whose harness is here
# runs its turn there before the Claude run, which takes the turn when it
# gives no answer and Claude is set up (model_routing.fallback).
_HARNESS_TURNS = {"codex": _codex_turn_live, "antigravity": _antigravity_turn_live}


def _codex_ghost_turn(*, run_id, channel, thread_ts, user_id, user_msg, task_block, cr,
                      elapsed, response, model, prompt="", fresh_prompt="", claude_cwd="") -> None:
    """Hand one finished Claude turn to the Codex ghost arm
    (codex_harness.enqueue): the same prompt runs on Codex as the resident
    through the production turn path with posting off (codex_turn,
    live=False), is recorded and judged against Claude's reply. Returns
    at once; with no window open the enqueue is a one-line skip. Never
    raises."""
    try:
        from preprocessor import codex_harness as _cg
        if not _cg.active("chat"):
            return
        tools = []
        for t in cr.tool_calls:
            summary = t[2] if len(t) > 2 else ""
            if len(t) > 4 and isinstance(t[4], dict) and t[4].get("command"):
                summary = t[4]["command"]
            tools.append(f"{t[0]}: {str(summary)[:200]}")
        job = {"kind": "chat", "lane": _turn_lane(channel, user_id), "source_run_id": run_id,
               "channel": channel, "thread_ts": thread_ts, "user_msg": user_msg,
               "task_block": task_block, "model": "", "prompt": prompt, "fresh_prompt": fresh_prompt,
               "claude_cwd": claude_cwd,
               "claude": {"output": response, "tools": tools, "elapsed_s": round(float(elapsed or 0), 1),
                          "model": model}}
        threading.Thread(target=_cg.enqueue, args=(job,), daemon=True).start()
    except Exception as e:
        log.debug(f"codex ghost enqueue skipped: {e}")


def _turn_lane(channel: str, user_id: str) -> str:
    if user_id == "proactive-scheduler":
        return "proactive"
    if SCHED_CHANNEL_ID and channel == SCHED_CHANNEL_ID:
        return "sched-channel"
    if FRONTEND.is_dm(channel):
        return "dm"
    return "main" if channel == CHANNEL_ID else "room"


def _ghost_note_turn(*, run_id, channel, thread_ts, user_id, user_msg, response, cr,
                     model) -> None:
    """The ghost week's record of one finished turn (ghost_week.note_turn):
    joins the turn's mail reads to its reply and drafts. A no-op unless a
    ghost or cutover value is set; never raises."""
    try:
        tools = []
        for t in cr.tool_calls:
            summary = t[2] if len(t) > 2 else ""
            if len(t) > 4 and isinstance(t[4], dict) and t[4].get("command"):
                summary = t[4]["command"]
            tools.append(f"{t[0]}: {str(summary)[:280]}")
        room = ""
        if channel != CHANNEL_ID:
            try:
                room = (_channel_scope(channel) or {}).get("name", "")
            except Exception:
                room = ""
        rec = {"run_id": run_id, "channel": channel, "thread_ts": thread_ts,
               "room": room, "lane": _turn_lane(channel, user_id), "model": model,
               "user_msg": user_msg, "reply": response, "tools": tools}
        from preprocessor import ghost_week as _ghost_week
        threading.Thread(target=_ghost_week.note_turn, args=(rec,), daemon=True).start()
    except Exception:
        pass


def _remote_scheduling_live(*, run_id, channel, thread_ts, msg_ts, user_msg, user_id,
                            task_block) -> "ClaudeResult | None":
    """Answer one scheduling turn on the remote agent (sched_agent.run_live)
    when the scheduling switch reads enforce. Returns a ClaudeResult the
    handler posts as the turn's reply, or None when Claude should take the
    turn: the switch is off, the agent failed before it wrote anything, or
    it raised. A turn that wrote something and then stopped comes back
    with the agent's short code-written reply, never None, so the request
    is not run twice."""
    try:
        from preprocessor import sched_agent as _sa
        if not _sa.live_on():
            return None
    except Exception as e:
        log.warning(f"remote scheduling: switch check failed: {e}")
        return None
    lane = "proactive" if user_id == "proactive-scheduler" else "sched-channel"
    job = {"run_id": run_id, "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "channel": channel, "thread_ts": thread_ts, "msg_ts": msg_ts, "lane": lane,
           "mixed": False, "user_msg": user_msg, "task_block": task_block}
    t0 = time.monotonic()
    try:
        turn = _sa.run_live(job)
    except Exception as e:
        log.warning(f"remote scheduling: agent raised, Claude takes the turn: {e}")
        return None
    if _routing.for_model(turn.get("fallback")) or not turn.get("reply"):
        review = turn.get("backstop") or {}
        why = ("the backstop withheld its writes: "
               + "; ".join(str(i.get("detail") or "")[:80] for i in review.get("issues") or [])
               if review.get("verdict") == "withhold" else "no writes")
        log.info(f"remote scheduling: {turn.get('status')}, {why}; Claude takes the turn")
        back, retired = _settle_withheld_revisions(turn.get("withdrawn") or [], "remote scheduling")
        if back or retired:
            try:
                FRONTEND.post(channel=channel, thread_ts=thread_ts,
                              text=f":shield: A change to a draft was withheld. Redoing it on {_redo_name()}."
                                   + _settled_lines(back, retired))
            except Exception:
                pass
        return None
    calls = []
    for st in turn.get("steps") or []:
        cmd = str(st.get("cmd") or "")
        if cmd:
            calls.append(("Bash", float(st.get("latency_ms") or 0) / 1000.0, cmd, "",
                          {"command": cmd}))
    log.info(f"remote scheduling: {turn.get('status')} in {turn.get('latency_s')}s, "
             f"{len(calls)} tool steps, {len(turn.get('writes') or [])} writes"
             + (f", {turn['fallback']}" if turn.get("fallback") else ""))
    return ClaudeResult(output=str(turn["reply"]), tool_calls=calls, returncode=0,
                        num_turns=len(turn.get("steps") or []),
                        duration_ms=int((time.monotonic() - t0) * 1000))


def _pipeline_scheduling_live(*, run_id, channel, thread_ts, msg_ts, user_msg, user_id,
                              task_block) -> "tuple[ClaudeResult | None, dict]":
    """Answer one scheduling turn on the pipeline (sched_pipeline.run,
    live): code finds the thread and runs the solver, the on-prem model
    answers two schemas, code renders the reply and creates the draft
    under this run id. Claude's backstop reviews the draft before any
    card; a withheld draft is deleted and Claude takes the turn. Returns
    (ClaudeResult to post, the arm's record) or (None, record) when
    Claude should take the turn: a hand-off (the request is not a
    proposal the pipeline handles), no options, a failed write, or a
    withhold."""
    from preprocessor import sched_agent as _sa
    from preprocessor import sched_pipeline as _sp
    job = {"run_id": run_id, "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "channel": channel, "thread_ts": thread_ts, "msg_ts": msg_ts,
           "lane": _turn_lane(channel, user_id), "mixed": False, "user_msg": user_msg,
           "task_block": task_block}
    turn = {"status": "", "seconds": 0.0, "steps": 0, "fallback": "", "backstop": None, "withdrawn": 0}
    t0 = time.monotonic()
    try:
        rec = _sp.run(user_msg, run_id=run_id, live=True, job=job)
    except Exception as e:
        turn.update(status="error", fallback="error", seconds=round(time.monotonic() - t0, 1))
        log.warning(f"pipeline arm: raised, Claude takes the turn: {e}")
        return None, turn
    turn.update(status=str(rec.get("status") or ""), seconds=float(rec.get("seconds") or 0),
                steps=len(rec.get("steps") or []), problems=list(rec.get("problems") or []))
    write = rec.get("write") if isinstance(rec.get("write"), dict) else {}
    if rec.get("kind") == "invite":
        # The invite shape stages an event for the Create button; the card
        # is the gate, as it is for an event Claude stages, so no backstop
        # review sits between. A meeting already on the calendar is said
        # and stages nothing. A hand-off or a failed stage is Claude's turn.
        if rec.get("status") == "ok" and (write.get("status") == "staged" or rec.get("existing")):
            if rec.get("existing"):
                log.info(f"pipeline arm: already on the calendar, nothing staged, in {turn['seconds']}s: "
                         f"{rec.get('event_line')}")
            else:
                log.info(f"pipeline arm: staged {('a hold' if (rec.get('event') or {}).get('hold') else 'an invite')} "
                         f"in {turn['seconds']}s: {rec.get('event_line')}")
            calls = [("Bash", float(st.get("latency_ms") or 0) / 1000.0, str(st.get("step") or ""), "",
                      {"command": str(st.get("step") or "")}) for st in rec.get("steps") or []]
            return ClaudeResult(output=str(rec.get("reply") or ""), tool_calls=calls, returncode=0,
                                num_turns=len(calls), duration_ms=int(turn["seconds"] * 1000)), turn
        turn["fallback"] = f"handoff:{rec.get('status')}" + (f":{rec.get('error')}" if rec.get("error") else "")
        log.info(f"pipeline arm: {turn['fallback']}; Claude takes the turn")
        return None, turn
    if rec.get("status") != "ok" or not write or write.get("status") == "error" or not write.get("id"):
        turn["fallback"] = (f"handoff:{rec.get('status')}" if rec.get("status") != "ok"
                            else f"write-failed:{str(write.get('message') or write.get('status') or '')[:60]}")
        log.info(f"pipeline arm: {turn['fallback']}; Claude takes the turn")
        return None, turn
    target = rec.get("target") or {}
    writes = [{"tool": "create-reply", "executed": True, "result": str(write.get("status") or "created"),
               "ids": {"id": str(write["id"])},
               "args": {"message_id": target.get("message_id"), "conversation_id": rec.get("conversation_id"),
                        "body": rec.get("body")}}]
    call = rec.get("solver_call") or {}
    results = [{"tool": f"{call.get('tool')} {json.dumps(call.get('args') or {})[:200]}",
                "args": call.get("args") or {}, "rc": 0, "parsed": {"options": rec.get("options") or []}}]
    try:
        review = _sa.backstop_review(job, {"reply": rec.get("reply"), "writes": writes}, results)
    except Exception as e:
        review = {"verdict": "withhold", "note": "the review failed; fail closed",
                  "issues": [{"kind": "other", "detail": f"review failed: {e}"[:200]}]}
    turn["backstop"] = review
    if review.get("verdict") != "ok":
        gone = _sa.withdraw_writes({"writes": writes}, job)
        turn["withdrawn"] = sum(1 for g in gone if g.get("ok") and str(g.get("how", "")).startswith("delete-draft"))
        back, retired = _settle_withheld_revisions(gone, "pipeline arm")
        turn["fallback"] = "backstop"
        reasons = [str(i.get("detail") or "").strip() for i in review.get("issues") or []] or [str(review.get("note") or "")]
        reasons = [r for r in reasons if r]
        log.warning(f"pipeline arm: backstop withheld the draft ({'; '.join(reasons)}); withdrawn {gone}")
        try:
            FRONTEND.post(channel=channel, thread_ts=thread_ts,
                          text=f":shield: The pipeline's draft was withheld. Redoing it on {_redo_name()}."
                               + "".join(f"\n• {r}" for r in reasons) + _settled_lines(back, retired))
        except Exception:
            pass
        return None, turn
    calls = [("Bash", float(st.get("latency_ms") or 0) / 1000.0, str(st.get("step") or ""), "",
              {"command": str(st.get("step") or "")}) for st in rec.get("steps") or []]
    log.info(f"pipeline arm: ok in {turn['seconds']}s, {len(calls)} steps, picked {rec.get('picked')}, "
             f"problems {rec.get('problems') or 'none'}; backstop ok")
    return ClaudeResult(output=str(rec.get("reply") or ""), tool_calls=calls, returncode=0,
                        num_turns=len(calls), duration_ms=int(turn["seconds"] * 1000)), turn


def _run_draft_bodies(journal_offset: int | None, run_id: str) -> dict:
    """The drafts one run created so far, {draft id: body}, read from the
    journal without claiming it (the surfacing below claims). The body is
    the model A/B's edit measure at send time."""
    from preprocessor import draft_events as _draft_events
    events = _draft_events.read_since(journal_offset or 0)
    net = _draft_events.effective_drafts(events, run_id, accept_unlabeled=False)
    out = {}
    for draft_id in sorted(net["created"]):
        system, acct = _draft_events.system_of(events, draft_id)
        try:
            d = (_fetch_draft_body(draft_id, "gmail", acct) if system == "gmail"
                 else _fetch_draft_body(draft_id))
        except Exception as e:
            log.debug(f"draft body for the arm note failed: {e}")
            d = {}
        out[draft_id] = str(d.get("body") or "") if isinstance(d, dict) else ""
    return out


def _withdraw_remote_turn(run_id: str, journal_offset: int | None) -> list[str]:
    """Delete the drafts one run created, under the run's id, so the
    journal nets them out and no card is posted: an Outlook draft through
    graph_actions delete-draft, a Gmail one through mail_actions
    delete-draft --provider gmail (the draft's lock held owner-side, the
    deletion journalled as on Outlook). Returns the ids deleted."""
    from preprocessor import draft_events as _draft_events
    events = _draft_events.read_since(journal_offset or 0)
    net = _draft_events.effective_drafts(events, run_id, accept_unlabeled=False)
    gone = []
    for draft_id in sorted(net["created"]):
        system, acct = _draft_events.system_of(events, draft_id)
        if system == "gmail":
            cmd = ["python3", str(SCRIPT_DIR / "preprocessor" / "mail_actions.py"), "delete-draft",
                   "--provider", "gmail"] + (["--account", acct] if acct else []) + ["--draft-id", draft_id]
        else:
            cmd = ["python3", str(SCRIPT_DIR / "preprocessor" / "graph_actions.py"),
                   "delete-draft", "--message-id", draft_id]
        try:
            p = subprocess.run(
                cmd, capture_output=True, text=True, timeout=30, cwd=str(SCRIPT_DIR),
                env={**os.environ, "EA_RUN_ID": run_id})
            if p.returncode == 0:
                gone.append(draft_id)
            else:
                log.warning(f"remote backstop: delete-draft failed rc={p.returncode}: {(p.stderr or '')[-200:]}")
        except Exception as e:
            log.warning(f"remote backstop: delete-draft raised: {e}")
    return gone


# What a withheld turn's notice adds about the drafts it had revised.
WITHHELD_PUT_BACK = "The earlier draft was put back."
WITHHELD_CARD_RETIRED = ("I held back a change to this draft and could not put its earlier text back, "
                         "so this Send button is gone. Open the draft in your mail to check it, or ask "
                         "me to write it again.")
WITHHELD_RETIRED_NOTE = ("A draft it had changed could not be put back as it was, so its Send button "
                         "is gone. Open that draft in your mail to check it, or ask me to write it again.")


def _settle_withheld_revisions(recs, label: str) -> tuple[int, int]:
    """After the backstop withheld a turn: the drafts it had revised, as
    the undo answered for each (sched_agent.withdraw_writes records with
    `draft_id` and `restore`). A draft whose earlier text was put back has
    its live Send card drawn again from that text in place
    (_refresh_send_confirmation: the buttons now send what it shows, same
    message, same 48-hour window). A draft whose earlier text was not kept
    loses its Send button, with a line that says why and what to do, so
    the withheld text is never sent from it. A draft the owner edited
    after the revision keeps his text and his card. Returns (put back,
    cards retired)."""
    back = retired = 0
    for rec in recs or ():
        did, status = str((rec or {}).get("draft_id") or ""), str((rec or {}).get("restore") or "")
        if not did or not status:
            continue
        if status == "restored":
            back += 1
            if _draft_confirmation_state(did) == "live" and not _refresh_send_confirmation(did):
                log.warning(f"{label}: ...{did[-12:]} put back, its card not drawn again")
            continue
        if status == "owner_edited":
            continue
        entry = _load_draft_confirms().get(did) or {}
        if _draft_confirmation_state(did) == "live" and entry.get("message_ts"):
            try:
                _replace_buttons_with_status(entry.get("channel") or "", entry["message_ts"],
                                             f":warning: {WITHHELD_CARD_RETIRED}")
                retired += 1
            except Exception as e:
                log.warning(f"{label}: retiring the card of ...{did[-12:]} failed: {e}")
        log.warning(f"{label}: ...{did[-12:]} not put back ({status}): "
                    f"{str(rec.get('error') or '')[:120]}")
    return back, retired


def _settled_lines(back: int, retired: int) -> str:
    return (f"\n{WITHHELD_PUT_BACK}" if back else "") + (f"\n{WITHHELD_RETIRED_NOTE}" if retired else "")


def _restore_remote_revisions(run_id: str, journal_offset: int | None) -> list[dict]:
    """Put back the text of each draft a withheld remote-arm turn revised
    (sched_agent.restore_draft, under the run's id), as withdraw records
    for _settle_withheld_revisions."""
    from preprocessor import draft_events as _draft_events
    from preprocessor import sched_agent as _sa
    events = _draft_events.read_since(journal_offset or 0)
    revised = sorted(_draft_events.effective_drafts(events, run_id, accept_unlabeled=False)["updated"])
    recs = []
    for did in revised:
        system, acct = _draft_events.system_of(events, did)
        got = _sa.restore_draft(did, run_id, system=system, email=acct)
        status = str((got or {}).get("status") or "error")
        recs.append({"tool": "update-draft", "draft_id": did, "restore": status, "ok": status == "restored",
                     "error": "" if status == "restored" else
                     str((got or {}).get("reason") or (got or {}).get("message") or status)[:200]})
    return recs


def _backstop_remote_turn(cr: "ClaudeResult", *, run_id: str, journal_offset: int | None,
                          run_started: float, thread_ts: str, channel: str, user_msg: str,
                          task_block: str, stage_token: str = "") -> tuple[dict | None, list[dict]]:
    """Claude's review of a remote-arm scheduling turn's writes before any
    button is posted (sched_agent.backstop_review, the same reviewer the
    scheduling agent's live turns get): the drafts it made and the drafts
    it revised, each read back by id, and the events it staged. Returns
    (review, staged actions claimed): None when the turn wrote nothing, so
    there is nothing to review. The staged files are claimed here, the
    turn's tokened ones with them (`stage_token`), so the caller posts
    them on `ok` and drops them on `withhold`."""
    from preprocessor import draft_events as _draft_events
    from preprocessor import sched_agent as _sa
    events = _draft_events.read_since(journal_offset or 0)
    net = _draft_events.effective_drafts(events, run_id, accept_unlabeled=False)
    created, revised = sorted(net["created"]), sorted(net["updated"])
    staged = _claim_event_actions(newer_than=run_started, token=stage_token)
    if not created and not revised and not staged and not (cr.output or "").strip():
        return None, []
    # A turn with no write is reviewed on its reply alone: times it names
    # must come from the solver output, and the question asked must be
    # answered. Claude is the check on every on-prem scheduling turn.
    writes = []
    for tool, draft_id in [("create-reply", i) for i in created] + [("update-draft", i) for i in revised]:
        system, acct = _draft_events.system_of(events, draft_id)
        d = (_fetch_draft_body(draft_id, "gmail", acct) if system == "gmail"
             else _fetch_draft_body(draft_id))
        d = d if isinstance(d, dict) else {}
        args = {"draft_id": draft_id, "system": system}
        if d.get("error"):
            args["error"] = str(d["error"])[:200]
        else:
            args.update({k: d.get(k) for k in ("to", "cc", "subject", "body")})
        # The draft's thread, for the review's keep check (a draft on a
        # kept thread reaches the hosted review without its text), and the
        # thread and the rows it names (--ledger-id: the owner's record of
        # them, then this run's journal records), for his word on them.
        lids = _draft_events.owner_ledger_ids(draft_id) + [
            lid for ev in _draft_events.filter_events(events, run_id, accept_unlabeled=False)
            if (ev.get("draft_id") or "") == draft_id for lid in ev.get("ledger_ids") or ()]
        writes.append({"tool": tool, "args": args, "executed": True,
                       "result": "created" if tool == "create-reply" else "updated",
                       "ids": {"id": draft_id}, "conversation_id": str(d.get("conversation_id") or ""),
                       "ledger_ids": _draft_events.parse_ledger_ids(lids)})
    for a in staged:
        writes.append({"tool": f"stage-{a.get('action', 'event')}",
                       "args": {k: v for k, v in a.items() if not str(k).startswith("_")},
                       "executed": True, "result": "staged"})
    results = [{"tool": f"{t[0]} {str(t[2])[:200]}",
                "args": (t[4] if len(t) > 4 and isinstance(t[4], dict) else {}),
                "rc": 0, "parsed": (t[3] if len(t) > 3 else "")}
               for t in cr.tool_calls]
    job = {"run_id": run_id, "thread_ts": thread_ts, "channel": channel, "user_msg": user_msg,
           "task_block": str(task_block or "")[:20000], "history": ""}
    turn = {"reply": cr.output, "writes": writes}
    review = _sa.backstop_review(job, turn, results)
    log.info(f"remote backstop: {review.get('verdict')} on {len(created)} drafts, {len(revised)} revised, "
             f"{len(staged)} staged ({review.get('note', '')[:120]})")
    return review, staged
