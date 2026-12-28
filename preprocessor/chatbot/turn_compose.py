"""The turn's prompt, its third phase: the modules a message needs, the
scheduling and slim reply lanes, the inbox scan, the model A/B draw and
the tier, the indexes, the continuation of a resumed session and the
prompt's size record. What a prompt is made of, and the four templates
(scheduling, slim reply, main and continuation), are in turn_prompt.py.

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import json
import logging
from datetime import datetime
from preprocessor import model_routing as _routing, model_tiers as _tiers
from preprocessor.chatbot.turn_prompt import (
    OWNER_TEXT_RULE, SIDE_HISTORY_NOTE, STAGE_TOKEN_NOTE, _STYLE_RULES, _body_file_path,
    _build_claude_md, _build_scheduling_context, _conversation_index_for, _detect_needed_modules,
    _detect_skills_logic, _instructions_block, _lane_cwd, _load_briefing_extract,
    _prompt_size_record, _read_file_safe, _tools_block, continuation_prompt, main_prompt,
    reply_prompt, scheduling_prompt,
)
from preprocessor.chatbot.arms import _turn_lane
from preprocessor.chatbot.room_sessions import ROOM_ROTATION_NOTE

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py when it imports this module (chatbot.bind):
# the bot's own objects, made once at its start and never replaced.
BOUND = (
    "EA_BOT_SCRIPT_DIR", "EA_DIR", "FRONTEND", "MODEL", "REMOTE_ARM_ARGS", "SCRIPT_DIR", "_PS",
    "_reply_scan_for", "_resident_text", "_side_drafts_note",
)
EA_BOT_SCRIPT_DIR = None
EA_DIR = None
FRONTEND = None
MODEL = None
REMOTE_ARM_ARGS = None
SCRIPT_DIR = None
_PS = None
_reply_scan_for = None
_resident_text = None
_side_drafts_note = None


def _turn_prompt(st, *, channel, thread_ts, msg_ts, user_msg, user_id, is_thread_reply,
                 session_key, turn_tag, sched_lane, thread_context, history, task_block,
                 task_named, skill_named, skill_instructions, session_id, resuming, session_meta,
                 stopped_note, quick_note, run_model, run_effort):
    """3. The prompt (handle_message_async): the modules the message needs,
    the scheduling and slim reply lanes, the tools text, the inbox scan, the
    model A/B draw and the tier, the four templates (scheduling, slim reply,
    main, and the continuation of a resumed session), the indexes, and the
    prompt's size record. It returns the prompt to send, the fresh prompt
    kept for a failed resume, and the arm that takes the turn with what the
    records keep of it."""
    from preprocessor import session_registry as _sessions
    # Single-step path: inline static files directly in the prompt so Claude
    # doesn't burn output tokens on tool calls to read them.
    # Conditionally load workflow modules based on message content.
    # The thread so far counts for one module only: a drafting request
    # in a thread about meeting someone also needs the scheduling guide,
    # because the reply must carry times.
    needed_modules = _detect_needed_modules(user_msg, thread_context)
    if sched_lane:
        needed_modules.add("scheduling")
    log.info(f"Conditional modules for message: {needed_modules or '{none}'}")

    # The scheduling prompt: the whole lane in the scheduling channel,
    # and a pure top-level scheduling ask anywhere else.
    scheduling_only = sched_lane or (needed_modules == {"scheduling"} and not is_thread_reply)

    # Reply-only fast path: minimal prompt (~8-12K vs ~35-50K)
    # when the task is a simple email reply with no other modules.
    _detected_skills = _detect_skills_logic(user_msg, is_thread_reply)
    reply_only = (
        _detected_skills == ["reply"]
        and not needed_modules - {"drafting", "gmail"}
        and not is_thread_reply
    )

    user_profile = (_resident_text(EA_DIR / "config" / "user-profile.json")
                    or "(not found: user-profile.json)")
    mono_body_file = _body_file_path(msg_ts)
    tools_block = _tools_block(body_file=mono_body_file, needed_modules=needed_modules)

    # An inbox scan or "anything else?" (the `scan` module): the replies
    # that wait, read live and built in code (_reply_scan_for), go into
    # the fresh prompt and the continuation alike; the rows come back
    # after the turn for the footer. The scheduling channel has no scan.
    scan_block, scan_rows, scan_hidden = "", [], 0
    if "scan" in needed_modules and not sched_lane:
        try:
            scan_block, scan_rows, scan_hidden = _reply_scan_for(channel)
            log.info(f"reply scan: {len(scan_rows)} row(s) in the prompt, {scan_hidden} more "
                     f"counted, {len(scan_block.encode())} bytes")
        except Exception as e:
            log.warning(f"reply scan block skipped: {e}")

    # The model A/B (model_arms.py): the topic's arm is drawn here,
    # before the prompt is built, because the remote arm gets the
    # scheduling lane's compact prompt (remote_sched_prompt) in place
    # of the full one. A remote arm runs this same harness on the
    # on-prem model through the tool gateway (its environment, the
    # slim system prompt, the configured model) and without the
    # claude.ai connectors. The live scheduling branch below, when
    # the scheduling switch is at enforce, takes the turn regardless.
    arm, arm_env, arm_fallback, arm_backstop, bounced = "claude", None, "", None, False
    # The remote arm's own turn, kept when Claude redoes the message,
    # so the scorecard gets one row per arm.
    remote_turn = None
    # The pipeline arm's record when it took (or tried) the turn.
    pipeline_turn, pipeline_model = None, ""
    hosted_turn_rec = None
    try:
        from preprocessor import model_arms as _arms
        arm = _arms.arm_for(channel, thread_ts, _turn_lane(channel, user_id))
        if arm == "remote":
            from preprocessor import tool_gateway as _gw
            arm_env = _gw.lane_env(variant_name="slim")
            run_model, run_effort = _arms.remote_model() + "+slim", ""
            log.info(f"model arm: remote ({run_model}) for thread {thread_ts}")
        elif arm == "pipeline":
            pipeline_model = "pipeline/" + _arms.remote_model()
            log.info(f"model arm: pipeline ({pipeline_model}) for thread {thread_ts}")
    except Exception as e:
        log.warning(f"model arm lookup failed, no arm is drawn: {e}")
        arm, arm_env = "claude", None

    # The tier (model_tiers.py): a tag on the message, a pin on the
    # topic, the topic's name or the lane's default picks the model
    # over the draw; the stakes rule and the Fable budget sit over
    # that pick. With none of them the turn stays where the knobs
    # above put it, and the pick only names the tier for the footer.
    tier_pick = {"tier": _tiers.tier_of_model(run_model, arm), "source": "default",
                 "explicit": False, "note": ""}
    try:
        tier_pick = _tiers.resolve(lane=_turn_lane(channel, user_id), user_msg=user_msg,
                                   tag=turn_tag, thread_ts=thread_ts, session_meta=session_meta,
                                   arm=arm)
        if tier_pick["explicit"] and tier_pick["tier"] == "local" and arm != "remote":
            from preprocessor import model_arms as _arms
            from preprocessor import tool_gateway as _gw
            arm, arm_env = "remote", _gw.lane_env(variant_name="slim")
            run_model, run_effort = _arms.remote_model() + "+slim", ""
        elif tier_pick["explicit"] and _routing.is_hosted(tier_pick["tier"]):
            # A hosted tier: Claude's (opus, fable) runs here; another
            # hosted model's runs on its own harness below (_HARNESS_TURNS:
            # Codex, codex_turn.py), and Claude, where it is set up,
            # takes the turn on a harness error. The effort flag is
            # Claude Code's alone.
            arm, arm_env = _tiers.arm_of(tier_pick["tier"]), None
            run_model, tier_effort = _tiers.model_for(tier_pick["tier"], default_model=MODEL)
            run_effort = tier_effort or (run_effort if _routing.is_base(arm) else "")
        if tier_pick["explicit"]:
            log.info(f"tier: {tier_pick['tier']} ({tier_pick['source']}"
                     f"{', ' + tier_pick['note'] if tier_pick['note'] else ''}"
                     f"{', floor ' + tier_pick['floor'] if tier_pick.get('floor') else ''}) -> {run_model}")
        if tier_pick.get("floor") and turn_tag == "local":
            # An `@local` tag the chat floor refuses: the note, then the
            # turn on the hosted model.
            FRONTEND.post(channel=channel, thread_ts=thread_ts,
                          text=":label: " + _tiers.chat_floor_note(_turn_lane(channel, user_id)))
    except _routing.RoutingRefused:
        raise   # which models are set up cannot be read: no turn starts
    except Exception as e:
        log.warning(f"tier pick failed, the turn stays on {run_model}: {e}")

    # (remote-arm block, Claude-redo block) when the main prompt embeds
    # what a --bare run cannot discover; None for every other prompt.
    redo_instructions = None
    if scheduling_only:
        log.info("Using the scheduling prompt (prompts/CLAUDE-scheduling.md)")
        briefing_ids = []
        sched_named: list = []
        scheduling_context = _build_scheduling_context(needed_modules, named=sched_named,
                                                       on_claude=_routing.is_base(arm))
        staged_guide = _read_file_safe(SCRIPT_DIR / "docs" / "ea" / "scheduling.md")
        try:
            from preprocessor import preferences as _prefs
            user_rules = _prefs.render(["scheduling"])
        except Exception:
            user_rules = ""
        sched_core = _read_file_safe(SCRIPT_DIR / "prompts/CLAUDE-scheduling.md")
        prompt, size_parts = scheduling_prompt(
            sched_core=sched_core, user_profile=user_profile, scheduling_context=scheduling_context,
            staged_guide=staged_guide, user_rules=user_rules, tools_block=tools_block,
            task_block=task_block, sched_named=sched_named, task_named=task_named)
        prompt_kind = "scheduling"
    elif reply_only:
        log.info("Using SLIM reply prompt (skipping full CLAUDE.md)")
        briefing_extract, briefing_ids = _load_briefing_extract(user_msg, msg_ts)

        # Load full writing style from briefing for per-contact matching
        writing_style_block = ""
        try:
            briefing_text = _resident_text(EA_DIR / "state" / "briefing-latest.json")
            if briefing_text is not None:
                briefing = json.loads(briefing_text)
                ws = briefing.get("writing_style", {})
                if ws:
                    writing_style_block = f"=== WRITING STYLE ===\n{json.dumps(ws, indent=2)}\n=== END WRITING STYLE ==="
        except Exception:
            pass

        reply_skill_path = SCRIPT_DIR / "skills" / "reply.md"
        reply_skill = reply_skill_path.read_text() if reply_skill_path.exists() else ""

        prompt, size_parts = reply_prompt(
            _PS=_PS, user_profile=user_profile, writing_style_block=writing_style_block,
            briefing_extract=briefing_extract, reply_skill=reply_skill, tools_block=tools_block,
            EA_BOT_SCRIPT_DIR=EA_BOT_SCRIPT_DIR, user_msg=user_msg)
        prompt_kind = "reply"
    else:
        # The run in the deployed tree loads CLAUDE.md and
        # CLAUDE.local.md itself, so this prompt carries the topic
        # guides only; a --bare remote-arm run discovers nothing and
        # gets the core and the overlay here. The Claude redo of a
        # remote turn runs without --bare and gets the short block.
        md_named: list = []
        instructions = _instructions_block(_build_claude_md(
            needed_modules, list(REMOTE_ARM_ARGS) if arm == "remote" else [], named=md_named))
        if arm == "remote":
            redo_instructions = (instructions, _instructions_block(_build_claude_md(needed_modules)))
        sched_named = []
        scheduling_context = _build_scheduling_context(needed_modules, named=sched_named,
                                                       on_claude=_routing.is_base(arm))
        briefing_extract, briefing_ids = _load_briefing_extract(user_msg, msg_ts)

        # This prompt always runs with CLAUDE.md (loaded from the tree,
        # embedded above for a --bare run, or in Codex's context block),
        # so it does not restate CLAUDE.md's rules on revising a draft
        # (rule 5a) or closing a ledger row (rules 7 and 8).
        prompt, size_parts = main_prompt(
            _PS=_PS, instructions=instructions, user_profile=user_profile,
            briefing_extract=briefing_extract, skill_instructions=skill_instructions,
            task_block=task_block, tools_block=tools_block, scheduling_context=scheduling_context,
            EA_BOT_SCRIPT_DIR=EA_BOT_SCRIPT_DIR, EA_DIR=EA_DIR, thread_ts=thread_ts,
            md_named=md_named, skill_named=skill_named, task_named=task_named,
            sched_named=sched_named)
        prompt_kind = "main"

    # The fully-assembled prompt above is the FRESH-session prompt.
    # For a resumed session, swap in a slim continuation: the session
    # already carries the operating instructions, briefing extract,
    # tool history, and any drafts it created — re-sending the
    # frankenstein prompt would both waste tokens and shadow the
    # conversational memory that makes resumes worthwhile. The full
    # prompt is kept in hand as the fallback if the resume fails.

    # What the other conversations on this host are doing, for both
    # the fresh prompt and the slim continuation below.
    conv_block = "" if sched_lane else _conversation_index_for(user_msg, session_id, is_new=not resuming)
    if conv_block:
        prompt = prompt + "\n\n" + conv_block
        size_parts.append(("indexes", conv_block))
    # Side sessions post in this thread too (session_registry.side_key),
    # and this conversation did not make their drafts: their ids, so a
    # change the owner asks for here revises the right one.
    side_drafts = (_side_drafts_note(thread_ts)
                   if not session_key and _sessions.sides(thread_ts) else "")
    if side_drafts:
        prompt = prompt + "\n\n" + side_drafts
        size_parts.append(("side_drafts", side_drafts))
    if st.stage_tok:
        prompt = prompt + "\n\n" + STAGE_TOKEN_NOTE.format(token=st.stage_tok)
    if not resuming and session_meta.get("rotated_from"):
        prompt = prompt + "\n\n" + ROOM_ROTATION_NOTE
    if scan_block:
        prompt = prompt + "\n\n" + scan_block
        size_parts.append(("reply_scan", scan_block))
    full_prompt = prompt
    fresh_parts, fresh_kind = list(size_parts), prompt_kind
    # The scheduling prompt and the slim reply prompt carry all their
    # instructions, so they run outside the deployed tree, where Claude
    # Code adds no CLAUDE.md or CLAUDE.local.md (session_registry.LANES).
    # A fresh run takes the directory of this turn's prompt; a resume
    # takes the one its session began in (session_registry.session_cwd).
    prompt_lane = "scheduling" if scheduling_only else "reply" if reply_only else ""
    prompt_cwd = _lane_cwd(prompt_lane) if prompt_lane else None
    # The Claude redo of a remote turn runs without --bare in the
    # directory of this turn's prompt (a lane directory for the
    # scheduling and reply prompts, the deployed tree otherwise), so
    # discovered_memory decides what its copy of the main prompt
    # leaves out; the arm's copy carries the core itself.
    claude_prompt = full_prompt
    if redo_instructions and redo_instructions[0] != redo_instructions[1]:
        claude_prompt = full_prompt.replace(redo_instructions[0], redo_instructions[1], 1)
    # The on-prem arm reads the compact scheduling prompt in place of
    # the lane's; `full_prompt` above stays the lane prompt, so the
    # Claude redo after a withheld or failed arm turn runs with the
    # scheduling skill, not the arm's digest of it.
    if scheduling_only and arm == "remote":
        log.info("Using the compact scheduling prompt (prompts/CLAUDE-scheduling-remote.md)")
        from preprocessor import remote_sched_prompt as _rsp
        prompt = _rsp.compose(user_profile, user_rules, task_block,
                              today=datetime.now().astimezone().strftime("%A, %B %d, %Y"))
        prompt_kind = "scheduling-compact"
        size_parts = [("operating_file", _rsp.instructions_text()), *task_named]
    if resuming:
        prompt, size_parts = continuation_prompt(
            _PS=_PS, stopped_note=stopped_note, quick_note=quick_note, user_msg=user_msg,
            skill_instructions=skill_instructions, skill_named=skill_named, EA_DIR=EA_DIR,
            thread_ts=thread_ts)
        # Side sessions post in this thread too, and this conversation
        # has not seen their turns: a question one of them asked is
        # what the owner may be answering here.
        if history and not session_key and _sessions.sides(thread_ts):
            prompt = prompt + "\n\n" + SIDE_HISTORY_NOTE + history
            size_parts.append(("thread_history", history))
        if side_drafts:
            prompt = prompt + "\n\n" + side_drafts
            size_parts.append(("side_drafts", side_drafts))
        if st.stage_tok:
            prompt = prompt + "\n\n" + STAGE_TOKEN_NOTE.format(token=st.stage_tok)
        if conv_block:
            prompt = prompt + "\n\n" + conv_block
            size_parts.append(("indexes", conv_block))
        if scan_block:
            prompt = prompt + "\n\n" + scan_block
            size_parts.append(("reply_scan", scan_block))
    # The size of what this turn sends, by part (prompt_size.py): the
    # prompt, and on a fresh run the memory files the harness loads
    # from the run's directory (none under --bare or in a lane
    # directory). Names and bytes only; a failure costs the record.
    prompt_rec = _prompt_size_record(prompt, size_parts, kind=prompt_kind, fresh=not resuming,
                                     run_dir=prompt_cwd, arm=arm, room=_turn_lane(channel, user_id),
                                     thread=is_thread_reply)
    return (needed_modules, scheduling_only, reply_only, scan_rows, scan_hidden, arm, arm_env,
            arm_fallback, arm_backstop, bounced, remote_turn, pipeline_turn, pipeline_model,
            hosted_turn_rec, run_model, run_effort, tier_pick, briefing_ids, prompt, full_prompt,
            fresh_parts, fresh_kind, prompt_cwd, claude_prompt, prompt_rec)
