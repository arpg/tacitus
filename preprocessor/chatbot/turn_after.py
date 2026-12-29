"""After the turn's run, its last phase: the reply check, the scan footer,
the owner's staged changes, the style guard, the footer and the records,
the post, the drafts and the staged cards, rooms, files, the button
promise and the shadow runs.

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import logging
import re
from preprocessor import brand as _brand, hosted_failure as _hosted_failure
from preprocessor import model_routing as _routing, model_tiers as _tiers
from preprocessor.chatbot.sched_trace import _format_scheduler_trace, _write_scheduler_dump
from preprocessor.chatbot.turns import _checked_runner, _room_env
from preprocessor.chatbot.claude_run import (
    _LIVE_RUNS, _TurnCancelled, _called_gmail_draft_tool, _run_claude_streaming,
)
from preprocessor.chatbot.turn_prompt import _detect_skills_logic, _owner_staged
from preprocessor.chatbot.staged_claims import (
    STAGED_ACTION_FILES, _claim_event_actions, _staged_exists,
)
from preprocessor.chatbot.arms import (
    _codex_ghost_turn, _ghost_note_turn, _remote_llm_shadow_scheduling, _reply_check_code,
    _reply_check_log, _run_draft_bodies, _turn_lane, _used_scheduling_tools,
)
from preprocessor.chatbot.replies import _note_answer
from preprocessor.chatbot.send_cards import (
    _post_unjournalled_gmail_drafts, _scrub_turn_reply, _warn_if_button_promised,
)
from preprocessor.chatbot.drafts import _surface_run_drafts
from preprocessor.chatbot.staged_posting import _post_claimed_actions
from preprocessor.chatbot.quick import _retry_button
from preprocessor.chatbot.rooms import _open_rooms_for_new_projects
from preprocessor.chatbot.model_signin import _offer_model_signin
from preprocessor.chatbot.resident_dispatch import _attach_reply_files
from preprocessor.chatbot.room_scope import _channel_scope

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py when it imports this module (chatbot.bind):
# the bot's own objects, made once at its start and never replaced.
BOUND = (
    "CHANNEL_ID", "EA_BOT_SCRIPT_DIR", "FRONTEND", "MODEL", "_record_invocation",
    "_reply_scan_owner", "_smart_chunk", "_swap_reaction",
)
CHANNEL_ID = None
EA_BOT_SCRIPT_DIR = None
FRONTEND = None
MODEL = None
_record_invocation = None
_reply_scan_owner = None
_smart_chunk = None
_swap_reaction = None


def _turn_after(st, *, channel, thread_ts, msg_ts, user_msg, user_id, is_thread_reply, asked,
                sched_lane, needed_modules, scheduling_only, reply_only, task_block, scan_rows,
                scan_hidden, briefing_ids, tier_pick, arm, arm_backstop, arm_fallback, bounced,
                remote_turn, pipeline_turn, pipeline_model, hosted_harness, hosted_turn_rec,
                live_cr, cr, response, elapsed, run_model, run_effort, run_kw, use_mcp, session_id,
                resuming, prompt, full_prompt, prompt_cwd, prompt_rec, _claude_args_for):
    """5. After the run (handle_message_async): the reply check, the scan
    footer, the owner's staged changes, the style guard, the footer and the
    records, the post, the drafts and the staged cards, rooms, files, the
    button promise and the shadow runs. It ends the turn as done, or as an
    error when a hosted harness answered with one."""
    from preprocessor import draft_events as _draft_events
    from preprocessor import session_registry as _sessions
    # Verify before you assert (project rooms; a claim that a thing
    # cannot be done, everywhere): a reply that states a
    # status the turn never read, or says something does not exist,
    # goes back once with the sentences to verify, on the harness that
    # answered (preprocessor/reply_check_pass.py: Claude resumes its
    # session, Codex gets a new thread). The first pass's staged cards
    # are held out of the pass's reach and posted at the claim below.
    try:
        from preprocessor import ea_config as _ea_config
        from preprocessor import reply_check as _rc
        from preprocessor import reply_check_pass as _rcp
        room_scope = (_channel_scope(channel) if channel != CHANNEL_ID else None) or {}
        # A project room gets every kind; any other chat turn the
        # inability kind alone ("I have no tool to ...").
        scope_kind = room_scope.get("kind", "") or "main"
        # A hosted harness answered only when its own turn ran
        # (hosted_turn_rec): a turn the local scheduling agent or the
        # pipeline answered is the local model's, whatever `arm` reads.
        check_harness = _rc.harness_of(
            claude=live_cr is None, hosted=hosted_harness if hosted_turn_rec is not None else "")
        if (cr.returncode == 0 and cr.output
                and _rc.applies(scope_kind, harness=check_harness,
                                enabled=_ea_config.is_room_reply_check_enabled())):
            def _resume_check(text: str):
                return _run_claude_streaming(
                    _claude_args_for(text, ["--resume", session_id]), timeout=_rc.SECOND_PASS_TIMEOUT_S,
                    label="mono-check", run_id=st.run_id, **run_kw, cwd=_sessions.session_cwd(session_id))
            done = _rcp.examine(
                harness=check_harness, reply=response, tool_calls=cr.tool_calls, room=room_scope.get("name", ""),
                thread_ts=thread_ts, model=run_model, effort=run_effort, turn_s=elapsed,
                session=session_id if live_cr is None else str((hosted_turn_rec or {}).get("thread_id") or ""),
                turn_cost_usd=cr.cost_usd, user_msg=user_msg, script_dir=EA_BOT_SCRIPT_DIR,
                turn_usage=None if live_cr is None else (hosted_turn_rec or {}).get("usage") or {},
                runner=_checked_runner(st.run_id, _rcp.runner_for(
                    check_harness, resume=_resume_check, run_id=st.run_id, env=_room_env(st.run_id),
                    on_process=lambda proc: _LIVE_RUNS.register(st.run_id, proc))),
                code_read=lambda c: _reply_check_code(c, response, cr.tool_calls),
                hold_staged=lambda: _claim_event_actions(newer_than=st.run_started, token=st.stage_tok),
                drafts=lambda: _rcp.run_drafts(st.journal_offset, st.run_id),
                kinds=_rc.kinds_for(scope_kind))
            st.check_held = done["held"]
            if done["bounced"]:
                bounced = True
                elapsed += done["second_s"]
                response = _rcp.merge(cr, done)
            if done["record"] is not None:
                _reply_check_log(done["record"])
    except Exception as e:
        log.warning(f"reply check skipped: {e}")
    finally:
        _LIVE_RUNS.unregister(st.run_id)
    was_cancelled = _LIVE_RUNS.finish(st.run_id)
    st.set_turn_control(False)
    if was_cancelled:
        raise _TurnCancelled()

    # A scan turn: each row of the REPLIES THAT WAIT block that the
    # reply neither named nor acted on gets a line under it, built here
    # (reply_scan.footer), so no reply owed goes unsaid.
    if scan_rows and cr.returncode == 0 and (cr.output or "").strip():
        try:
            from preprocessor import reply_scan as _rs
            missing = _rs.unanswered(scan_rows, response, cr.tool_calls,
                                     owner=_reply_scan_owner())
            scan_note = _rs.footer(missing, hidden=scan_hidden)
            if scan_note:
                response = response.rstrip() + "\n\n" + scan_note
            log.info(f"reply scan: the reply covers {len(scan_rows) - len(missing)} of "
                     f"{len(scan_rows)} row(s)"
                     + (f"; the footer names {[r['id'] for r in missing]}" if missing else ""))
        except Exception as e:
            log.warning(f"reply scan footer skipped: {e}")

    # A privacy rule or a tier change the turn staged: applied here, as
    # the owner, only on the owner's own words (owner_staged.py).
    try:
        staged_note = _owner_staged.after_turn(msg_ts, st.run_id)
        if staged_note:
            response = response.rstrip() + "\n\n" + staged_note
    except Exception as e:
        log.warning(f"owner-staged changes not applied: {e}")

    # Deterministic diction backstop (see style_guard.py)
    try:
        from preprocessor.style_guard import strip_em_dashes as _strip_em
        response, n_fixed = _strip_em(response)
        if n_fixed:
            log.info(f"style_guard: removed {n_fixed} em-dash(es) "
                     f"from response")
    except Exception:
        pass
    # What the reply said, for the check that a button it names was posted.
    said_before_scrub = response
    response = _scrub_turn_reply(channel, response)

    # Append usage footer. A reply the on-prem model wrote (the live
    # scheduling agent or the pipeline) is the local tier's, though
    # `arm` reads claude by then for the records.
    tier_name = "local" if live_cr is not None else _tiers.tier_of_model(run_model, arm)
    if live_cr is not None and hosted_turn_rec is not None:
        tier_name = _tiers.tier_of_model(run_model)
    footer_backstop = (pipeline_turn or {}).get("backstop") if live_cr is not None else arm_backstop
    # A turn the on-prem model was given and did not answer (its gateway or
    # its server is down) says so beside the model that did.
    tier_note = tier_pick.get("note", "") or (
        "no-answer" if remote_turn is not None and remote_turn.get("arm", "remote") == "remote"
        and arm_fallback in ("error", "timeout", "empty") else "")
    # The footer shows the plan of the harness the tier ran on (Codex's
    # for a Codex turn); the local model has none, so its time alone.
    usage_footer = _record_invocation(
        run_model, elapsed, cr.stderr, cost_usd=cr.cost_usd, usage=cr.usage,
        label=f"{_brand.assistant()} · " + _tiers.label(tier_name, backstop=footer_backstop, note=tier_note),
        provider=_routing.harness_of(tier_name))
    _note_answer(msg_ts, response)
    response = st.hosted_notice + response + usage_footer
    _tiers.note_turn(tier=tier_name, source=tier_pick.get("source", ""), lane=_turn_lane(channel, user_id),
                     model=run_model, channel=channel, thread_ts=thread_ts,
                     note=tier_note, elapsed_s=elapsed)

    # Log to dispatch instrumentation
    try:
        from preprocessor.dispatch_log import log_claude as _log_claude
        from preprocessor.prompt_logic import _extract_entities
        _log_claude(
            msg=user_msg,
            path="claude_single",
            tool_calls=[{"name": t[0], "elapsed": round(t[1], 1),
                         "args_summary": t[2] if len(t) > 2 else ""}
                        for t in cr.tool_calls],
            briefing_ids=briefing_ids,
            entities=sorted(_extract_entities(user_msg)),
            duration_ms=int(elapsed * 1000),
            cost_usd=cr.cost_usd,
            num_turns=cr.num_turns,
            produced_draft=bool(
                re.search(r"create-(?:draft|reply)", " ".join(t[2] for t in cr.tool_calls if len(t) > 2))
            ),
            produced_event=any(
                _staged_exists(f, st.stage_tok) for f in
                ("pending-event.json", "pending-event-update.json", "pending-event-delete.json")),
            produced_ledger_op=bool(
                re.search(r"ledger\.py\s+(?:add|update|close)", " ".join(t[2] for t in cr.tool_calls if len(t) > 2))
            ),
            # The harness that answered: the local model's own prompt
            # is not this one, so its turns report apart.
            prompt_size=(dict(prompt_rec, harness=_routing.harness_of(tier_name) or "local")
                         if prompt_rec else None),
        )
    except Exception as e:
        log.debug(f"Dispatch log (claude) failed: {e}")

    _ghost_note_turn(run_id=st.run_id, channel=channel, thread_ts=thread_ts, user_id=user_id,
                     user_msg=user_msg, response=response, cr=cr,
                     model=run_model)
    # The model A/B's record of this turn, for a topic that has an arm.
    # A remote turn Claude redid gets two rows: the arm's own (its
    # result, clock, tools, the backstop's verdict, the drafts
    # withdrawn) and Claude's redo, marked as such.
    if live_cr is None or pipeline_turn is not None:
        try:
            from preprocessor import model_arms as _arms
            if live_cr is not None and pipeline_turn is not None:
                # The pipeline answered: one row, its own.
                _arms.note_turn(
                    run_id=st.run_id, channel=channel, thread_ts=thread_ts,
                    lane=_turn_lane(channel, user_id), arm="pipeline", model=pipeline_model,
                    rc=0, elapsed_s=pipeline_turn["seconds"], num_turns=pipeline_turn["steps"],
                    cost_usd=None, tools=pipeline_turn["steps"],
                    drafts=_run_draft_bodies(st.journal_offset, st.run_id), events_staged=0,
                    fallback="", backstop=pipeline_turn.get("backstop"), bounced=False,
                    error="; ".join(pipeline_turn.get("problems") or []))
            elif _arms.arm_of(channel, thread_ts):
                lane_name = _turn_lane(channel, user_id)
                claude_elapsed = elapsed
                if remote_turn is not None:
                    rcr = remote_turn["cr"]
                    claude_elapsed = max(0.0, elapsed - float(remote_turn["elapsed_s"] or 0))
                    _arms.note_turn(
                        run_id=st.run_id, channel=channel, thread_ts=thread_ts,
                        lane=lane_name, arm=remote_turn.get("arm", "remote"), model=remote_turn["model"],
                        rc=rcr.returncode, elapsed_s=remote_turn["elapsed_s"],
                        num_turns=rcr.num_turns, cost_usd=None, tools=len(rcr.tool_calls),
                        drafts={}, events_staged=0, fallback=arm_fallback,
                        backstop=remote_turn["backstop"], withdrawn=remote_turn["withdrawn"],
                        error="timed out" if rcr.timed_out else "")
                _arms.note_turn(
                    run_id=st.run_id, channel=channel, thread_ts=thread_ts,
                    lane=lane_name, arm=arm, model=run_model,
                    rc=cr.returncode, elapsed_s=claude_elapsed, num_turns=cr.num_turns,
                    cost_usd=(cr.cost_usd if _routing.is_base(arm) else None),
                    tools=len(cr.tool_calls), drafts=_run_draft_bodies(st.journal_offset, st.run_id),
                    events_staged=sum(1 for _t, f in STAGED_ACTION_FILES
                                      if _staged_exists(f, st.stage_tok)),
                    fallback="" if remote_turn is not None else arm_fallback,
                    backstop=None if remote_turn is not None else arm_backstop,
                    bounced=bounced, redo=arm_fallback if remote_turn is not None else "")
        except Exception as e:
            log.warning(f"model arm note failed: {e}")

    # Opik trace (best-effort, never blocks)
    try:
        from preprocessor.opik_trace import trace_slack as _trace_slack
        _trace_slack(
            msg=user_msg, is_thread=is_thread_reply,
            skills=_detect_skills_logic(user_msg, is_thread_reply),
            modules=needed_modules,
            complexity="session-resume" if resuming else "session-new",
            use_mcp=use_mcp,
            dispatch_path="claude_single",
            output=response[:500] if response else "",
            duration_s=elapsed,
            model=MODEL,
        )
    except Exception:
        pass  # never block on tracing

    # Build the scheduler-trace footer if ≥1 scheduling/calendar tool
    # fired. Footer is appended to the LAST chunk; if that would push
    # the chunk past the message limit, post the trace as a separate message.
    scheduler_trace = _format_scheduler_trace(cr.tool_calls)

    # Post the response, splitting at paragraph boundaries past the message limit
    chunks = _smart_chunk(response, FRONTEND.limits.message_chars)
    if scheduler_trace:
        candidate = (chunks[-1].rstrip() + "\n\n" + scheduler_trace)
        if len(candidate) <= FRONTEND.limits.message_chars:
            chunks[-1] = candidate
        else:
            chunks.append(scheduler_trace)
    for i, chunk in enumerate(chunks):
        posted_ref = FRONTEND.post(
            channel=channel,
            thread_ts=thread_ts,
            text=chunk,
        )
        log.info(f"Posted chunk {i+1}/{len(chunks)} to Slack thread {thread_ts}")
    if st.failed_ref and chunks:
        # The turn wrote nothing: its line carries the Try again button.
        _retry_button(channel, thread_ts, msg_ts, posted_ref, chunks[-1])

    hosted_failed = live_cr is not None and bool((hosted_turn_rec or {}).get("harness_error"))
    claude_lost = live_cr is None and cr.login_lost
    _swap_reaction(channel, msg_ts, "eyes", "warning" if hosted_failed or claude_lost else "white_check_mark")
    if st.failed_ref and hosted_failed:
        # The turn wrote nothing because its AI is signed out: the card that
        # signs in again goes under it.
        if _offer_model_signin(channel, thread_ts, hosted_harness, str(hosted_turn_rec["harness_error"])):
            _retry_button(channel, thread_ts, msg_ts, posted_ref, _hosted_failure.with_card(chunks[-1]))
    elif st.failed_ref and claude_lost:
        if _offer_model_signin(channel, thread_ts, _routing.base().key, "Not logged in"):
            _retry_button(channel, thread_ts, msg_ts, posted_ref, _hosted_failure.with_card(chunks[-1]))

    # Per-exchange scheduler dump for postmortems (no-op when no
    # scheduling tool fired). Captures full args + stdout + stderr +
    # elapsed for every tool call so a wrong reply can be reproduced
    # without log archeology.
    try:
        _write_scheduler_dump(
            msg_ts=msg_ts,
            user_msg=user_msg,
            thread_ts=thread_ts,
            needed_modules=needed_modules,
            prompt_mode=(
                "scheduling-only-slim" if scheduling_only
                else "reply-only-slim" if reply_only
                else "mono"
            ),
            cr=cr,
            claude_text=response,
            scheduler_trace=scheduler_trace,
            draft_id=None,  # populated by draft detection below; the
                            # dump is best-effort and pre-detection.
            # Every scheduling round leaves one, the proactive ones too.
            always=sched_lane or user_id == "proactive-scheduler",
        )
    except Exception as e:
        log.warning(f"scheduler dump failed (non-fatal): {e}")

    # Draft detection via the draft-events journal: graph_actions.py
    # records every create/update/delete mutation to
    # ~/.ea/state/draft-events.jsonl, and we read the records appended
    # during THIS run. No stdout regex, so no false positive from a
    # message id quoted in prose, and a created-then-deleted draft (a
    # rewrite flow) nets out structurally.
    try:
        st.run_drafts = _surface_run_drafts(channel, thread_ts, st.journal_offset, st.run_id, "mono",
                                         tool_calls=cr.tool_calls) or []
    except Exception as e:
        log.warning(f"Draft detection failed: {e}")

    # Gmail drafts the journal cannot see: one made through the claude.ai
    # MCP passes through no CLI. Its id was read from the tool result as
    # the run streamed; the reply text is the second source; and when the
    # run called a Gmail draft tool and neither gave an id, the account's
    # drafts newer than the run are the last. Ids the registry already
    # holds (the journal path above, or an earlier turn) are skipped.
    try:
        _post_unjournalled_gmail_drafts(
            channel, thread_ts,
            list(cr.gmail_draft_ids) + _draft_events.gmail_ids_in(cr.output + cr.stderr),
            called_gmail_tool=_called_gmail_draft_tool(cr.tool_calls),
            run_started=st.run_started, label="mono")
    except Exception as e:
        log.warning(f"Gmail draft detection failed: {e}")

    # Event action detection: claim the pending event files THIS run
    # staged (see the staged-action claim protocol), after the ones the
    # reply check held through its second pass.
    try:
        held, st.check_held = st.check_held, []
        _post_claimed_actions(
            channel, thread_ts,
            held + _claim_event_actions(newer_than=st.run_started, token=st.stage_tok),
            "mono")
    except Exception as e:
        log.warning(f"Event action detection failed: {e}")

    # A project this turn created gets its room, and the thread its link.
    try:
        _open_rooms_for_new_projects(channel, thread_ts, st.run_started, "mono")
    except Exception as e:
        log.warning(f"new-project rooms failed: {e}")

    # A file the reply names by full path goes on the thread; a file
    # for the Claude app only from a hand-off ask's turn.
    try:
        _attach_reply_files(
            channel, thread_ts, response,
            [str((t[4] or {}).get("command", "")) for t in cr.tool_calls
             if len(t) > 4 and isinstance(t[4], dict)],
            "mono", handoff=asked if asked.get("handoff") else None, run_id=st.run_id)
    except Exception as e:
        log.warning(f"reply files failed: {e}")

    # The reply and the blocks come from different processes; if the
    # reply names a button this turn never posted, say so in the thread.
    try:
        _warn_if_button_promised(channel, thread_ts, said_before_scrub, "mono")
    except Exception as e:
        log.warning(f"promise check failed: {e}")

    # Experimental remote-LLM shadow (docs/remote-llm.md): the same
    # scheduling turn runs again off to the side on the remote model,
    # which records what it would have done and posts nothing. A
    # message the remote arm already took (and Claude redid) is not
    # run a third time: the arm's row is that measure.
    if live_cr is None and _routing.is_base(arm) and remote_turn is None and (
            scheduling_only or "scheduling" in needed_modules
            or _used_scheduling_tools(cr.tool_calls)):
        _remote_llm_shadow_scheduling(
            run_id=st.run_id, channel=channel, thread_ts=thread_ts, msg_ts=msg_ts,
            user_msg=user_msg, user_id=user_id, task_block=task_block,
            mixed=bool(needed_modules - {"scheduling", "drafting", "gmail"}),
            cr=cr, elapsed=elapsed, response=response)
    # The Codex ghost arm (docs/codex-harness.md): a turn Claude answered
    # is replayed on Codex off to the side while a window is open.
    if live_cr is None and _routing.is_base(arm) and remote_turn is None:
        _codex_ghost_turn(
            run_id=st.run_id, channel=channel, thread_ts=thread_ts, user_id=user_id,
            user_msg=user_msg, task_block=task_block, cr=cr, elapsed=elapsed,
            response=response, model=run_model, prompt=prompt, fresh_prompt=full_prompt,
            claude_cwd=str(prompt_cwd or EA_BOT_SCRIPT_DIR))

    st.turn_end = "error" if hosted_failed else "done"
