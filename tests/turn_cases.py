"""The cases tests/turn_harness.py drives the message turn through. Each
case names the message (`args`), what the fakes return where it is not
their default (`script`), the constants it changes (`consts`) and the
files it reads (`files`). Every value is made up.

Other keys: `turn_control` ("frontend": the front end shows a stop
button; "other": another web front end does), `heartbeat` (how many
beats before the run returns), `progress_started` (the run's start on the
fake clock, for the cancel hint), `harness_result` (what the Codex or
Antigravity harness returns), `check_resume` (the reply check's runner
resumes the session), `message_chars` (the front end's message limit),
`update_ok` and `react_ok` (the front end's answers), `built` (the bot
built the turn: its message is no message the owner sent), `up` (the
hosted models set up on the computer; all of them where it is absent)."""
import subprocess
import types

from turn_harness import CANCELLED, TOOL_CALLS, Call, Raise, Result, RoutingRefused, Seq

from preprocessor.ea_config import PauseUnreadable

THREAD = "1700000000.000100"
REPLY_TS = "1700000123.000200"
ROOM = {"kind": "project", "project": "proj-alpha", "name": "proj-alpha", "session_id": "sess-room-1",
        "effort": "high"}
OK = Result(output="Done: the reply.", cost_usd=0.25, num_turns=3, tool_calls=TOOL_CALLS)
SCHED_TOOLS = [("Bash", 2.0, "scheduling_engine.py propose-meeting", None,
                {"command": "scheduling_engine.py propose-meeting"})]


def quick(outcome, note="", user_msg=""):
    return types.SimpleNamespace(outcome=outcome, note=note, user_msg=user_msg)


def thread_reply(**more):
    """A reply in a thread whose session resumes."""
    args = {"msg_ts": REPLY_TS, "is_thread_reply": True}
    args.update(more)
    return args


RESUME = {"session_registry.lookup": ("sess-old-0001", True, {"model": "model-pinned", "effort": "medium"})}


def _bounce(**k):
    k["hold_staged"]()
    k["drafts"]()
    k["code_read"]("check")
    return {"held": [{"file": "pending-event.json", "token": "tok-1"}], "bounced": True, "second_s": 12.0,
            "record": {"kind": "status", "caught": True}}


def _drain_and_cut(h, *a, **k):
    h.drain()
    return h.made(Result(output="", returncode=143))


CASES = {
    # ── the gate ──
    "plain_main": dict(
        about="A new message in the main channel: a fresh session, the main prompt, Claude's reply posted."),
    "draining": dict(
        about="A restart is near: the message is parked for the next instance.",
        consts={"_DRAINING": True}),
    "draining_post_fails": dict(
        about="Parked while draining, and the restart line cannot be posted.",
        consts={"_DRAINING": True}, script={"FRONTEND.post": Raise(RuntimeError("chat is down"))}),
    "react_fails": dict(
        about="The eyes reaction cannot be added; the turn runs on.",
        react_ok=False),
    "stop_running": dict(
        about="`stop` while the thread's turn runs: that turn ends, no model turn.",
        args=thread_reply(user_msg="stop"),
        script={"_cancel_thread_runs": ["Draft the reply to the committee"]}),
    "stop_post_fails": dict(
        about="`stop` ends a turn, and the line saying so cannot be posted.",
        args=thread_reply(user_msg="cancel"),
        script={"_cancel_thread_runs": ["Draft the reply"], "FRONTEND.post": Raise(RuntimeError("chat is down"))}),
    "stop_nothing_running": dict(
        about="`stop` with nothing running is an ordinary message.",
        args=thread_reply(user_msg="stop"), script=dict(RESUME)),
    "usage": dict(
        about="`usage`: the plan's report in code, no model turn.",
        args={"user_msg": "usage"}),
    "usage_codex_only": dict(
        about="`usage` where Claude is not set up: the other model's part alone, and Claude is not asked.",
        args={"user_msg": "usage"}, up=("codex",)),
    "usage_fails": dict(
        about="`quota` when the usage read fails: the x reaction.",
        args={"user_msg": "Quota"}, script={"report_usage": Raise(OSError("no reading"))}),
    "bot_command": dict(
        about="One of the bot's own commands answers it, no model turn.",
        args={"user_msg": "conversations"}, script={"_handle_bot_command": True}),
    "pair_link": dict(
        about="A pasted pairing link is the bot's own to answer: nothing parks it and no model reads it.",
        args={"user_msg": "open https://chat.example.test/#tp=" + "Mm" * 16}, consts={"_DRAINING": True}),
    "pair_link_stays": dict(
        about="The front end does not let the bot change his message: the answer asks him to delete it.",
        args={"user_msg": "open https://chat.example.test/#tp=" + "Mm" * 16}, update_ok=False),
    "built_turn_with_links": dict(
        about="A turn the bot built quotes a mail subject that reads as a pairing link and a sign-in "
              "address: no paste of his, so the turn runs on the text with each left out.",
        built=True,
        args={"user_id": "remote-escalation", "is_thread_reply": True,
              "user_msg": "Item: Re: notes #tp=" + "Nn" * 10 + " (from A Sender)\n"
                          "Why it came to you: see localhost:8400/?code=made-up&state=x"}),
    "ea_paused": dict(
        about="The EA switch is off: the paused line.",
        script={"ea_config.is_ea_enabled": False}),
    "ea_paused_by_owner": dict(
        about="The owner's own pause holds: the line names his resume command, not ea-config.json.",
        script={"ea_config.is_ea_enabled": False, "_owner_paused": True}),
    "ea_paused_post_fails": dict(
        about="The EA switch is off and the paused line cannot be posted: still no model turn.",
        script={"ea_config.is_ea_enabled": False, "FRONTEND.post": Raise(RuntimeError("chat is down"))}),
    "ea_paused_line_fails": dict(
        about="The EA switch is off and the paused line cannot be built: still no model turn.",
        script={"ea_config.is_ea_enabled": False, "_brand.assistant": Raise(OSError("no brand file"))}),
    "ea_switch_unreadable": dict(
        about="The EA switch cannot be read: no model turn, and a line that says so.",
        script={"ea_config.is_ea_enabled": Raise(ValueError("bad config"))}),
    "ea_switch_file_damaged": dict(
        about="ea-config.json is damaged: no model turn, and the line names the file.",
        script={"ea_config.is_ea_enabled": Raise(
            PauseUnreadable("/x/ea-config.json is not valid JSON", "ea-config.json"))}),
    "quick_answered": dict(
        about="A quick answer takes the message, with a note for the session.",
        args=thread_reply(user_msg="done"),
        script={"_quick_answer": quick("answered", note="Closed row-7 on the owner's word.")}),
    "quick_repeat": dict(
        about="A quick answer repeats its earlier answer, with no note.",
        args=thread_reply(user_msg="send it"), script={"_quick_answer": quick("repeat")}),
    "quick_fails": dict(
        about="The quick answer raises: the model turn runs.",
        script={"_quick_answer": Raise(KeyError("phrase"))}),
    "quick_passes": dict(
        about="The quick answer reads the phrase as no answer: recorded, the model turn runs.",
        args={"user_msg": "done"}, script={"_quick_answer": quick("none")}),
    "quick_retry": dict(
        about="`try again`: the failed message runs in its place, its tier tag read again.",
        args=thread_reply(user_msg="try again"),
        script={"_quick_answer": quick("retry", user_msg="@fable no, draft the reply again"), **RESUME}),
    "handoff_side": dict(
        about="A hand-off ask with reads off runs in a side session of its own, and its file is attached.",
        script={"_TURN_WORDS.get": {"handoff": True, "mode": "summary", "file": "brief.md"},
                "_TURN_ITEMS.pop": {"items": ["row-3"]}}),
    "handoff_full": dict(
        about="A hand-off ask with full reads runs in the thread's own session.",
        script={"_TURN_WORDS.get": {"handoff": True, "mode": "full"}}),

    # ── the session and the lane ──
    "thread_resume": dict(
        about="A reply in a thread: the correction record, the thread history, the resumed continuation.",
        args=thread_reply(user_msg="No, that is wrong: the Tuesday one"), script=dict(RESUME)),
    "thread_no_history": dict(
        about="A thread reply whose history reads empty: the plain task block.",
        args=thread_reply(user_msg="And the other one?"), script={"fetch_thread_history": ""}),
    "context_export": dict(
        about="A context export in a thread runs its own flow.",
        args=thread_reply(user_msg="export the context"),
        script={"_detect_skill": "Follow context-export.md to export."}),
    "resident_dispatch": dict(
        about="Shared sessions with the resident pane up: the resident takes the message.",
        script={"ea_config.get_chat_sessions": "shared", "resident_bridge.enabled": True,
                "_try_resident_dispatch": True}),
    "resident_down": dict(
        about="Shared sessions, the resident pane down: the per-thread path runs.",
        script={"ea_config.get_chat_sessions": "shared", "resident_bridge.enabled": True}),
    "resident_unreadable": dict(
        about="The session setting and the resident switch cannot be read: per-topic, the thread runs.",
        script={"ea_config.get_chat_sessions": Raise(ValueError("x")),
                "resident_bridge.enabled": Raise(OSError("socket"))}),
    "room_rotation_fails": dict(
        about="The room's rotation check raises: logged, the turn runs.",
        script={"_maybe_rotate_room_session": Raise(RuntimeError("rotation"))}),
    "queued_busy": dict(
        about="A second message while the thread's turn runs: the hourglass, the wait, then eyes.",
        args=thread_reply(user_msg="Also add the agenda"),
        script={"_thread_busy": True, "<lock 1>.acquire": Seq(False, True),
                "session_registry.lookup": Seq(("sess-old-0001", True, {}), ("sess-old-0002", True, {}))}),
    "queued_lock_only": dict(
        about="The session is mid-turn though the thread looked free: eyes swap to the hourglass and back.",
        script={"<lock 1>.acquire": Seq(False, True)}),
    "queued_not_started": dict(
        about="The turn before still runs after the wait: the message is not started.",
        args=thread_reply(user_msg="Also add the agenda"),
        script={"_thread_busy": True, "<lock 1>.acquire": Seq(False, False)}),
    "withdrawn": dict(
        about="The message was deleted while it waited: not started.",
        script={"_WITHDRAWN.has": True}),
    "stop_and_quick_notes": dict(
        about="A stopped turn's note and a quick answer's note reach a fresh prompt.",
        script={"_turn_cancel.take_stop_note": "STOPPED NOTE", "_quick.take_note": "QUICK NOTE"}),
    "stop_and_quick_notes_resume": dict(
        about="The same notes reach a resumed session's continuation.",
        args=thread_reply(user_msg="Go on"),
        script={"_turn_cancel.take_stop_note": "STOPPED NOTE", "_quick.take_note": "QUICK NOTE", **RESUME}),
    "room_first_message": dict(
        about="A room's first message: registered session, no transcript yet, the room's effort.",
        args={"channel": "C-ROOM"},
        script={"_channel_scope": ROOM, "session_registry.lookup": ("sess-room-1", True, {}),
                "session_registry.session_exists": False, "_turn_lane": "room"}),
    "room_other_session": dict(
        about="A room thread whose session is not the room's: no room effort.",
        args={"channel": "C-ROOM"},
        script={"_channel_scope": dict(ROOM, session_id="sess-other"), "_turn_lane": "room"}),
    "adopted_session": dict(
        about="An adopted session carries its model and effort from its first turn.",
        script={"session_registry.lookup": ("sess-adopt-1", False, {"adopted_from": "shell", "model": "model-x",
                                                                    "effort": "max"})}),
    "no_stage_token": dict(
        about="The session has no staging token: the prompt names none.",
        script={"session_registry.stage_token": ""}),
    "no_stage_token_resume": dict(
        about="A resumed session with no staging token: the continuation names none.",
        args=thread_reply(user_msg="Go on"), script={"session_registry.stage_token": "", **RESUME}),
    "rotated_room_session": dict(
        about="A fresh session that replaced a rotated one gets the rotation note.",
        script={"session_registry.lookup": ("sess-new-0009", False, {"rotated_from": "sess-old-0008"})}),
    "session_title_fails": dict(
        about="The new thread's title cannot be kept: logged, the turn runs.",
        script={"session_registry.remember": Raise(OSError("registry locked"))}),

    # ── the prompt ──
    "dm": dict(
        about="The owner's direct message: its own lane, the per-thread path.",
        args={"channel": "D-OWNER", "user_msg": "Quick one: when is the review due?"},
        script={"_turn_lane": "dm"}),
    "upload": dict(
        about="A message with an uploaded file: the path in the message, the main prompt.",
        args={"user_msg": "Here is the receipt.\n[file: /ea/uploads/receipt-1.pdf]"},
        modules={"receipts"}, script={"_detect_skill": Call(lambda *a, **k: (k["named"].append(("skill:receipts.md", "RECEIPTS")),
                                                       "RECEIPTS")[1])}),
    "reply_only": dict(
        about="A plain email reply: the slim reply prompt, the writing style from the briefing.",
        args={"user_msg": "Reply to the committee chair: yes"},
        modules={"drafting"}, script={"_detect_skills_logic": ["reply"],
                "_resident_text": Call(lambda p: '{"writing_style": {"tone": "plain"}}'
                                       if p.name == "briefing-latest.json" else "PROFILE JSON")},
        files={"/repo/skills/reply.md": "REPLY SKILL"}),
    "reply_only_bare": dict(
        about="The slim reply prompt with no briefing style and no reply skill file.",
        args={"user_msg": "Reply to the committee chair: yes"},
        script={"_detect_skills_logic": ["reply"],
                "_resident_text": Call(lambda p: '{"items": []}' if p.name == "briefing-latest.json"
                                       else "PROFILE JSON")}),
    "reply_only_no_briefing": dict(
        about="The slim reply prompt when the briefing cannot be read.",
        args={"user_msg": "Reply to the committee chair: yes"}, script={"_detect_skills_logic": ["reply"]}),
    "reply_only_bad_briefing": dict(
        about="The slim reply prompt when the briefing does not parse.",
        args={"user_msg": "Reply to the committee chair: yes"},
        script={"_detect_skills_logic": ["reply"],
                "_resident_text": Call(lambda p: "{not json" if p.name == "briefing-latest.json"
                                       else "PROFILE JSON")}),
    "scan": dict(
        about="An inbox scan: the replies that wait in the prompt, and a footer for the rows the reply missed.",
        args={"user_msg": "Anything else waiting on me?"},
        modules={"scan"}, script={"reply_scan.unanswered": [{"id": "row-2"}],
                "reply_scan.footer": "Also waiting: row-2."}),
    "scan_resume": dict(
        about="A scan in a resumed thread: the block in the continuation, every row covered.",
        args=thread_reply(user_msg="anything else?"),
        modules={"scan"}, script={**RESUME}),
    "scan_fails": dict(
        about="The scan block and its footer both raise: logged, the turn runs.",
        modules={"scan"}, script={"_reply_scan_for": Seq(("REPLIES THAT WAIT", [{"id": "row-1"}], 0)),
                "reply_scan.unanswered": Raise(ValueError("rows"))}),
    "scan_block_fails": dict(
        about="The scan block cannot be built: logged, no block.",
        modules={"scan"}, script={"_reply_scan_for": Raise(OSError("ledger"))}),
    "side_sessions": dict(
        about="The thread has side sessions: their drafts and, on a resume, their history.",
        args=thread_reply(user_msg="Use the second draft"),
        script={"session_registry.sides": ["side-1"], **RESUME}),
    "sched_channel_claude": dict(
        about="The scheduling channel, a new thread: the scheduling prompt, its model pin, Claude answers.",
        args={"channel": "C-SCHED", "user_msg": "Find an hour with the review panel next week"},
        script={"_turn_lane": "sched", "_run_claude_streaming": Result(
            output="Proposed three times.", num_turns=4, tool_calls=SCHED_TOOLS)}),
    "sched_channel_live": dict(
        about="The scheduling channel with the on-prem agent live: it answers the turn.",
        args={"channel": "C-SCHED", "user_msg": "Find an hour with the review panel next week"},
        script={"_turn_lane": "sched",
                "_remote_scheduling_live": Result(output="Three times offered.", num_turns=2)}),
    "sched_pin_fails": dict(
        about="The scheduling channel's model pin and the user rules raise: logged, the turn runs.",
        args={"channel": "C-SCHED", "user_msg": "Move the panel"},
        script={"_turn_lane": "sched", "session_registry.remember": Raise(OSError("locked")),
                "preferences.render": Raise(ValueError("rules"))}),
    "sched_resume": dict(
        about="A scheduling thread's later message: no pin, the continuation.",
        args={"channel": "C-SCHED", **thread_reply(user_msg="The second time works")},
        script={"_turn_lane": "sched", **RESUME}),
    "sched_top_level": dict(
        about="A pure scheduling ask in the main channel: the scheduling prompt, the shadow run after.",
        args={"user_msg": "When can I meet the visitor?"},
        modules={"scheduling"}),
    "proactive_scheduler": dict(
        about="The proactive scheduler's turn: the live agent's chance, a proactive run id.",
        args={"user_id": "proactive-scheduler", "user_msg": "Schedule the follow-up"},
        modules={"scheduling"}, script={"_remote_scheduling_live": Result(output="Offered times.", num_turns=1)}),
    "mixed_scheduling_shadow": dict(
        about="A drafting ask that also schedules: Claude answers, the remote shadow runs mixed.",
        modules={"scheduling", "drafting", "ledger"}),

    # ── the arms and the tiers ──
    "tier_fable": dict(
        about="`@fable`: a hosted tier on Claude, its model and effort.",
        args={"user_msg": "@fable think this through"}),
    "tier_local": dict(
        about="`@local`: the turn moves to the on-prem arm.",
        args={"user_msg": "@local summarise the thread"}),
    "tier_local_floor": dict(
        about="`@local` that the chat floor refuses: the note, then the hosted model.",
        args={"user_msg": "@local summarise the thread"},
        script={"_tiers.resolve": {"tier": "opus", "source": "floor", "explicit": False, "note": "",
                                   "floor": "opus"}}),
    "tier_note": dict(
        about="A pinned tier with a note: the log line and the footer carry it.",
        script={"_tiers.resolve": {"tier": "fable", "source": "pin", "explicit": True, "note": "budget left 3",
                                   "floor": "opus"}}),
    "tier_fails": dict(
        about="The tier pick raises: the turn stays on its model.",
        script={"_tiers.resolve": Raise(ValueError("tiers"))}),
    "arm_lookup_fails": dict(
        about="The model A/B lookup raises: Claude takes the turn.",
        script={"model_arms.arm_for": Raise(OSError("arms"))}),
    "codex": dict(
        about="`@codex`: the Codex harness answers the turn.",
        args={"user_msg": "@codex draft the reply"},
        harness_result=(Result(output="Codex drafted it.", num_turns=5), {"thread_id": "cx-1",
                                                                         "usage": {"input": 10}}),
        script={"reply_check.applies": True}),
    "codex_cancelled": dict(
        about="The Codex turn is stopped while it runs.",
        args={"user_msg": "@codex draft the reply"}, turn_control="frontend",
        harness_result=(Result(output="partial"), {"thread_id": "cx-2"}),
        script={"_LIVE_RUNS.cancelled": True}),
    "codex_answer_with_error": dict(
        about="Codex answers with a harness error noted: the warning reaction, the turn ends in error.",
        args={"user_msg": "@codex draft the reply"},
        harness_result=(Result(output="What I have so far."), {"thread_id": "cx-3", "harness_error": "turn limit"})),
    "antigravity_fallback": dict(
        about="The Antigravity harness fails: the notice, then Claude takes the turn.",
        args={"user_msg": "@gemini look at the draft"},
        harness_result=(None, {"harness_error": "quota reached"})),
    "remote_arm": dict(
        about="The on-prem arm drawn for the topic: the bare harness, its timeout, the scorecard row.",
        script={"model_arms.arm_for": "remote", "model_arms.arm_of": "remote"}),
    "remote_compact_sched": dict(
        about="The on-prem arm on a pure scheduling ask: the compact scheduling prompt.",
        args={"user_msg": "When can I meet the visitor?"},
        modules={"scheduling"}, script={"model_arms.arm_for": "remote",
                "_used_scheduling_tools": True}),
    "remote_rerun_error": dict(
        about="The on-prem arm's run fails: Claude redoes the turn in a fresh session; two scorecard rows.",
        script={"model_arms.arm_for": "remote", "model_arms.arm_of": "remote",
                "_run_claude_streaming": Seq(Result(output="", returncode=1, stderr="gateway"), OK),
                "session_registry.lookup": Seq(("sess-new-0001", False, {}), ("sess-new-0002", False, {}))}),
    "remote_rerun_markup": dict(
        about="The on-prem arm answers with raw tool markup: Claude redoes it (scheduling lane knobs).",
        args={"channel": "C-SCHED", "user_msg": "Find a time"},
        script={"model_arms.arm_for": "remote", "_turn_lane": "sched", "_raw_tool_markup": Seq(True, False),
                "_run_claude_streaming": Seq(Result(output="<tool_call>"), OK)}),
    "remote_rerun_timeout": dict(
        about="The on-prem arm times out: Claude redoes it.",
        script={"model_arms.arm_for": "remote",
                "_run_claude_streaming": Seq(Result(output="", timed_out=True, returncode=-1), OK)}),
    "remote_rerun_empty": dict(
        about="The on-prem arm answers nothing: Claude redoes it.",
        script={"model_arms.arm_for": "remote", "_run_claude_streaming": Seq(Result(output="  "), OK)}),
    "remote_backstop_withhold": dict(
        about="The backstop withholds the on-prem scheduling turn: drafts withdrawn, the line, Claude redoes it.",
        modules={"scheduling", "drafting"}, script={"model_arms.arm_for": "remote",
                "_backstop_remote_turn": ({"verdict": "withhold", "issues": [{"detail": "wrong day"},
                                                                             {"detail": " "}]}, [])}),
    "remote_backstop_note": dict(
        about="A withhold with a note and no issues.",
        script={"model_arms.arm_for": "remote", "_used_scheduling_tools": True,
                "_backstop_remote_turn": ({"verdict": "withhold", "note": "times clash"}, [])}),
    "remote_backstop_staged": dict(
        about="The backstop passes the on-prem turn: its staged events get their buttons now.",
        script={"model_arms.arm_for": "remote", "_used_scheduling_tools": True,
                "_backstop_remote_turn": ({"verdict": "ok"}, [{"file": "pending-event.json"}])}),
    "remote_backstop_fails": dict(
        about="The backstop review raises: the turn is withheld (fail closed).",
        script={"model_arms.arm_for": "remote", "_used_scheduling_tools": True,
                "_backstop_remote_turn": Raise(RuntimeError("review down"))}),
    "pipeline_answers": dict(
        about="The pipeline arm answers a scheduling turn: its one scorecard row.",
        args={"channel": "C-SCHED", "user_msg": "Find a time"},
        script={"_turn_lane": "sched", "model_arms.arm_for": "pipeline",
                "_pipeline_scheduling_live": (Result(output="Times offered.", num_turns=3),
                                              {"steps": 3, "seconds": 2.0, "backstop": {"verdict": "ok"},
                                               "problems": ["slow"]})}),
    "pipeline_falls_back": dict(
        about="The pipeline arm withholds: Claude takes the turn, the arm's row kept.",
        args={"channel": "C-SCHED", "user_msg": "Find a time"},
        script={"_turn_lane": "sched", "model_arms.arm_for": "pipeline", "model_arms.arm_of": "pipeline"}),
    "pipeline_not_scheduling": dict(
        about="The pipeline arm drawn for an ask that is not scheduling: Claude's turn.",
        script={"model_arms.arm_for": "pipeline", "model_arms.arm_of": "pipeline"}),
    "arm_note_fails": dict(
        about="The scorecard row raises: logged.",
        script={"model_arms.arm_of": "claude", "model_arms.note_turn": Raise(OSError("scorecard"))}),
    "mcp_session": dict(
        about="A resumed session that started with MCP keeps it.",
        args=thread_reply(user_msg="Check the shared calendar"),
        script={"session_registry.lookup": ("sess-old-0001", True, {"use_mcp": True})}),
    "mcp_new": dict(
        about="A fresh turn that needs MCP: the connectors stay on.",
        script={"_needs_mcp": True}, consts={"_DISALLOWED_TOOLS": ""}),

    # ── the run ──
    "room_turn": dict(
        about="A project room: the room's limit and project, the reply check sends the reply back once.",
        args={"channel": "C-ROOM", **thread_reply(user_msg="Where does the budget stand?")},
        script={"_channel_scope": ROOM, "_turn_lane": "room",
                "session_registry.lookup": ("sess-room-1", True, {}),
                "reply_check.applies": True, "reply_check_pass.examine": Call(_bounce)},
        check_resume=True),
    "session_room": dict(
        about="A session room (not a project): the room's limit, no project.",
        args={"channel": "C-TMP"},
        script={"_channel_scope": {"kind": "session", "name": "tmp-1"}, "_turn_lane": "room"}),
    "reply_check_record": dict(
        about="The reply check examines and lets the reply stand, with its log record.",
        script={"reply_check.applies": True, "reply_check_pass.examine": Call(
            lambda **k: {"held": [], "bounced": False, "second_s": 0.0, "record": {"kind": "none"}})}),
    "reply_check_fails": dict(
        about="The reply check raises: logged, the reply stands.",
        script={"reply_check.applies": True, "reply_check_pass.examine": Raise(RuntimeError("check"))}),
    "held_cards_after_error": dict(
        about="The reply check held cards, then the turn fails before its claim: the end posts them.",
        script={"reply_check.applies": True, "reply_check_pass.examine": Call(_bounce),
                "_scrub_turn_reply": Raise(RuntimeError("scrub"))}),
    "cancel_mid_run": dict(
        about="The user stops the Claude run: no reply, what it staged gets its cards.",
        turn_control="frontend",
        script={"_run_claude_streaming": Result(output="", cancelled=True),
                "_surface_run_drafts": ["draft-1"], "_claim_event_actions": [{"file": "pending-event.json"}]}),
    "cancel_after_run": dict(
        about="Stopped as the run ends (the live-run registry says so).",
        turn_control="other",
        script={"_LIVE_RUNS.cancelled": True, "_surface_run_drafts": Raise(OSError("journal")),
                "_claim_event_actions": Raise(OSError("claims"))}),
    "cancel_resumed": dict(
        about="A resumed run the user stops.",
        args=thread_reply(user_msg="Keep going"),
        script={"_run_claude_streaming": Result(output="", cancelled=True), **RESUME}),
    "cancel_at_finish": dict(
        about="Stopped between the reply check and the post: the cancel mark fails, the stop button fails.",
        turn_control="other", mark_raises=Raise(RuntimeError("web")),
        script={"_LIVE_RUNS.finish": True}),
    "turn_control_fails": dict(
        about="The web stop button cannot be shown: logged, the turn runs.",
        turn_control="other", turn_control_raises=Raise(RuntimeError("web"))),
    "cancel_before_run": dict(
        about="A stop that lands before the run began: nothing to surface.",
        args=thread_reply(user_msg="Look again"), script={"fetch_thread_history": Raise(CANCELLED)}),
    "timeout": dict(
        about="The run reaches the turn's limit: its drafts and events surface, the continue line.",
        script={"_run_claude_streaming": Result(output="", timed_out=True, returncode=-1),
                "_surface_run_drafts": ["draft-2"]}),
    "stall_resumed": dict(
        about="A resumed run goes quiet: the stall line (a timeout is no failed resume).",
        args=thread_reply(user_msg="Keep going"),
        script={"_run_claude_streaming": Result(output="", timed_out=True, stalled=True, returncode=-1),
                "_surface_run_drafts": Raise(OSError("journal")), "_claim_event_actions": Raise(OSError("claims")),
                **RESUME}),
    "timeout_before_run": dict(
        about="A timeout raised before the run: no run to surface.",
        args=thread_reply(user_msg="Look again"),
        script={"fetch_thread_history": Raise(subprocess.TimeoutExpired(["history"], 30))}),
    "timeout_hosted_notice": dict(
        about="Antigravity fails, then Claude times out: the notice heads the timeout line.",
        args={"user_msg": "@gemini look at the draft"},
        harness_result=(None, {"harness_error": "quota reached"}),
        script={"_run_claude_streaming": Result(output="", timed_out=True, returncode=-1)}),
    "arm_error": dict(
        about="The Claude run raises: the failed line with Try again.",
        script={"_run_claude_streaming": Raise(RuntimeError("the arm broke"))}),
    "did_not_start": dict(
        about="The Claude run did not start (rc -1): the failed line.",
        script={"_run_claude_streaming": Result(output="sudo: unknown user", returncode=-1)}),
    "resume_failed": dict(
        about="A resume fails: the session is replaced and the full prompt runs.",
        args=thread_reply(user_msg="Continue the draft"),
        script={"_run_claude_streaming": Seq(Result(output="", returncode=1, stderr="no such session"), OK),
                "session_registry.lookup": Seq(("sess-old-0001", True, {}), ("sess-new-0002", False, {}))}),
    "resume_failed_empty": dict(
        about="A resume answers nothing with rc 0: the same fallback.",
        args=thread_reply(user_msg="Continue the draft"),
        script={"_run_claude_streaming": Seq(Result(output=""), OK),
                "session_registry.lookup": Seq(("sess-old-0001", True, {}), ("sess-new-0002", False, {}))}),
    "restart_cut": dict(
        about="A restart's SIGTERM cuts the run: left in the inflight file, the hourglass, no reply.",
        script={"_run_claude_streaming": Call(_drain_and_cut, harness=True)}),
    "empty_output": dict(
        about="Claude exits with nothing: the warning line with Try again.",
        script={"_run_claude_streaming": Result(output="", num_turns=2, stderr="tail")}),
    "rate_limited": dict(
        about="The plan's limit is hit: the limit line is the reply, the footer reads the run.",
        script={"_run_claude_streaming": Result(output="You have hit your limit. It resets at 4pm.",
                                                returncode=1, stderr="rate_limit_error")}),
    "bookkeeping_fails": dict(
        about="The session registry cannot be updated after the run: logged.",
        script={"session_registry.mark_used": Raise(OSError("locked"))}),
    "heartbeat_web": dict(
        about="A long turn: the heartbeat posts, then edits in place, with the Cancel hint (web stop button).",
        turn_control="frontend", heartbeat=[1, 2], progress_started=0.0,
        script={"progress.summary": Seq("", "Reading the calendar")}),
    "heartbeat_other": dict(
        about="Heartbeats whose edit fails and whose post fails: the say-cancel hint.",
        turn_control="other", heartbeat=[1, 2, 3], progress_started=0.0, update_ok=False,
        script={"FRONTEND.post": Seq("ref-hb", Raise(RuntimeError("chat")), "ref-hb2", "ref-reply")}),
    "heartbeat_short": dict(
        about="A heartbeat before the cancel hint is due.",
        heartbeat=[1]),

    # ── after the run ──
    "draft_staged": dict(
        about="The turn made a draft: its card from the journal, the row's outcome names it.",
        script={"_surface_run_drafts": ["draft-1"],
                "_run_claude_streaming": Result(output="Drafted the reply.", num_turns=4, tool_calls=[
                    ("Bash", 2.0, "mail_actions.py create-reply --provider outlook", None,
                     {"command": "mail_actions.py create-reply"})])}),
    "event_staged": dict(
        about="The turn staged an event: the claim posts its card, the records count it.",
        script={"_claim_event_actions": [{"file": "pending-event.json", "token": "tok-1"}],
                "_staged_exists": True, "model_arms.arm_of": "claude",
                "_run_claude_streaming": Result(output="Staged the invite.", num_turns=3, tool_calls=[
                    ("Bash", 1.0, "ledger.py update --id 4", None, {"command": "ledger.py update"})])}),
    "owner_staged_and_dashes": dict(
        about="An owner-staged change's note, and the style guard's fix logged.",
        script={"_owner_staged.after_turn": "Privacy rule applied.",
                "style_guard.strip_em_dashes": Call(lambda t: ("Fixed: " + t, 2))}),
    "scheduler_trace": dict(
        about="A scheduling tool fired: the trace joins the last chunk.",
        script={"_format_scheduler_trace": "TRACE: propose-meeting 2.0s"}),
    "scheduler_trace_apart": dict(
        about="Chunks at a small limit, and a trace too long to join: its own message.",
        message_chars=40,
        script={"_format_scheduler_trace": "TRACE: propose-meeting 2.0s, three slots, all clear",
                "_run_claude_streaming": Result(output="One. " * 12, num_turns=1)}),
    "after_run_failures": dict(
        about="Every best-effort step after the post raises: each is logged, the turn ends done.",
        script={"_owner_staged.after_turn": Raise(OSError("owner")), "style_guard.strip_em_dashes": Raise(ValueError("x")),
                "dispatch_log.log_claude": Raise(OSError("log")), "opik_trace.trace_slack": Raise(ImportError("opik")),
                "_write_scheduler_dump": Raise(OSError("dump")), "_surface_run_drafts": Raise(OSError("journal")),
                "_post_unjournalled_gmail_drafts": Raise(OSError("gmail")),
                "_claim_event_actions": Raise(OSError("claims")),
                "_open_rooms_for_new_projects": Raise(OSError("rooms")),
                "_attach_reply_files": Raise(OSError("files")), "_warn_if_button_promised": Raise(OSError("promise"))}),
    "finally_failures": dict(
        about="Every step at the turn's end raises: each is logged.",
        script={"reply_check.applies": True, "reply_check_pass.examine": Call(_bounce),
                "_scrub_turn_reply": Raise(RuntimeError("scrub")),
                "_post_claimed_actions": Raise(OSError("cards")),
                "_reply_turn_ended": Raise(OSError("replies")), "_handoff_turn_ended": Raise(OSError("handoff")),
                "_note_turn_ended": Raise(OSError("notes")), "commute_order.turn_ended": Raise(OSError("commute"))}),
}

# Cases for the turn's conditional expressions and `and`/`or` operands
# (python3 tests/turn_harness.py --coverage --expressions).
CASES.update({
    "batched_handoff": dict(
        about="A batched hand-off with its own time limit, already in a side session.",
        args={"timeout_s": 3600, "session_key": "1700000000.000100~batch"},
        script={"_TURN_WORDS.get": {"handoff": True, "mode": "summary"}}),
    "quick_retry_empty": dict(
        about="`try again` with no failed message to run: the typed words run.",
        args=thread_reply(user_msg="try again"), script={"_quick_answer": quick("retry")}),
    "quick_none_correction": dict(
        about="A correction in a thread after a quick answer that passed: the quick answer is marked wrong.",
        args=thread_reply(user_msg="Actually, not that one"), script={"_quick_answer": quick("none")}),
    "context_export_top_level": dict(
        about="A context export at the top level falls through to the normal turn.",
        args={"user_msg": "export the context"}, script={"_detect_skill": "Follow context-export.md to export."}),
    "no_sched_channel": dict(
        about="No scheduling channel is set: no lane is the scheduling lane.",
        consts={"SCHED_CHANNEL_ID": ""}),
    "resident_per_topic": dict(
        about="The resident pane is up but sessions are per topic: the thread path.",
        script={"resident_bridge.enabled": True}),
    "resident_sched_lane": dict(
        about="Shared sessions, resident up, the scheduling channel: the thread path.",
        args={"channel": "C-SCHED", "user_msg": "Find a time"},
        script={"ea_config.get_chat_sessions": "shared", "resident_bridge.enabled": True, "_turn_lane": "sched"}),
    "resident_side_session": dict(
        about="Shared sessions, resident up, a side session: the thread path.",
        args={"session_key": "1700000000.000100~side"},
        script={"ea_config.get_chat_sessions": "shared", "resident_bridge.enabled": True}),
    "resident_handoff": dict(
        about="Shared sessions, resident up, a full hand-off ask: the thread path, its file.",
        script={"ea_config.get_chat_sessions": "shared", "resident_bridge.enabled": True,
                "_TURN_WORDS.get": {"handoff": True, "mode": "full"}}),
    "room_no_effort": dict(
        about="A room with no effort or project kept: none used.",
        args={"channel": "C-ROOM"},
        script={"_channel_scope": {"kind": "project", "session_id": "sess-new-0001", "effort": ""},
                "_turn_lane": "room"}),
    "sched_no_knobs": dict(
        about="The scheduling channel with no scheduler model or effort set: the bot's model.",
        args={"channel": "C-SCHED", "user_msg": "Find a time"},
        script={"_turn_lane": "sched", "ea_config.get_models": {}, "ea_config.get_efforts": {}}),
    "reply_skill_mixed": dict(
        about="The reply skill with another module: the main prompt, not the slim one.",
        modules={"drafting", "ledger"}, script={"_detect_skills_logic": ["reply"]}),
    "no_profile": dict(
        about="The user profile cannot be read: the prompt says so.",
        script={"_resident_text": None}),
    "sched_lane_scan": dict(
        about="The scheduling channel has no scan, whatever the message asks.",
        args={"channel": "C-SCHED", "user_msg": "anything else?"}, modules={"scan"},
        script={"_turn_lane": "sched"}),
    "local_on_remote_arm": dict(
        about="`@local` in a topic the on-prem arm already has.",
        args={"user_msg": "@local summarise the thread"}, script={"model_arms.arm_for": "remote"}),
    "codex_no_effort_base": dict(
        about="A hosted tier with no effort of its own on the base harness keeps the turn's effort.",
        script={"_tiers.resolve": {"tier": "opus", "source": "pin", "explicit": True, "note": ""},
                "session_registry.lookup": ("sess-adopt-1", False, {"adopted_from": "shell", "effort": "high"})}),
    "remote_same_instructions": dict(
        about="The on-prem arm where the bare and the plain instructions read the same: no swap.",
        script={"model_arms.arm_for": "remote", "_build_claude_md": "CORE"}),
    "resume_no_skill": dict(
        about="A resumed turn with no skill text: the continuation names none.",
        args=thread_reply(user_msg="Go on"), script={"_detect_skill": "", **RESUME}),
    "side_sessions_no_history": dict(
        about="Side sessions on a resume whose thread history reads empty.",
        args=thread_reply(user_msg="Use the second draft"),
        script={"session_registry.sides": ["side-1"], "fetch_thread_history": "", **RESUME}),
    "side_session_resume": dict(
        about="A side session's own resumed turn: no side notes of its own.",
        args=thread_reply(user_msg="Use the second draft", session_key="1700000000.000100~side"),
        script={"session_registry.sides": ["side-1"], **RESUME}),
    "web_control_not_open": dict(
        about="The web stop button could not be shown: the heartbeat says to type cancel.",
        turn_control="frontend", heartbeat=[1], progress_started=0.0,
        script={"FRONTEND.set_turn_control": Raise(RuntimeError("web"))}),
    "codex_lane_prompt": dict(
        about="Codex on a pure scheduling ask: the lane directory is its directory.",
        args={"user_msg": "@codex find a time"}, modules={"scheduling"},
        harness_result=(Result(output="Codex found times."), {"thread_id": "cx-4"})),
    "codex_no_answer": dict(
        about="The Codex harness returns nothing at all: no answer, its provider unknown.",
        args={"user_msg": "@codex draft the reply"}, harness_result=(None, None),
        script={"_routing.for_model": None}),
    "resume_cancelled_registry": dict(
        about="A resumed run the live-run registry marks stopped.",
        args=thread_reply(user_msg="Keep going"), script={"_LIVE_RUNS.cancelled": True, **RESUME}),
    "resume_failed_with_output": dict(
        about="A resume that fails with output: the fallback, the output named in the log.",
        args=thread_reply(user_msg="Continue the draft"),
        script={"_run_claude_streaming": Seq(Result(output="partial", returncode=2), OK),
                "session_registry.lookup": Seq(("sess-old-0001", True, {}), ("sess-new-0002", False, {}))}),
    "sched_rerun_no_knobs": dict(
        about="The on-prem arm fails in the scheduling channel with no scheduler knobs: the bot's model.",
        args={"channel": "C-SCHED", "user_msg": "Find a time"},
        script={"model_arms.arm_for": "remote", "_turn_lane": "sched", "ea_config.get_models": {},
                "ea_config.get_efforts": {},
                "_run_claude_streaming": Seq(Result(output=None, returncode=1), OK)}),
    "remote_backstop_none": dict(
        about="The backstop gives no verdict and stages nothing.",
        script={"model_arms.arm_for": "remote", "_used_scheduling_tools": True,
                "_backstop_remote_turn": (None, [])}),
    "remote_backstop_empty_reasons": dict(
        about="A withhold whose issue has no words and whose note is empty.",
        script={"model_arms.arm_for": "remote", "_used_scheduling_tools": True,
                "_backstop_remote_turn": ({"verdict": "withhold", "issues": [{"detail": None}]}, [])}),
    "remote_backstop_no_note": dict(
        about="A withhold with neither issues nor a note.",
        script={"model_arms.arm_for": "remote", "_used_scheduling_tools": True,
                "_backstop_remote_turn": ({"verdict": "withhold", "note": None}, [])}),
    "did_not_start_silent": dict(
        about="The run did not start and said nothing.",
        script={"_run_claude_streaming": Result(output="", returncode=-1)}),
    "drain_other_exit": dict(
        about="Draining, and the run ended with nothing for another reason: the no-output line.",
        script={"_run_claude_streaming": Call(
            lambda h, *a, **k: (h.drain(), h.made(Result(output="", returncode=1, stderr=None)))[1], harness=True)}),
    "live_agent_checked": dict(
        about="The on-prem agent answers in the scheduling channel and the reply check applies.",
        args={"channel": "C-SCHED", "user_msg": "Find a time"},
        script={"_turn_lane": "sched", "_remote_scheduling_live": Result(output="Times offered."),
                "reply_check.applies": True}),
    "scan_failed_run": dict(
        about="A scan turn whose run failed: no footer.",
        modules={"scan"},
        script={"_run_claude_streaming": Result(output="Error: overloaded", returncode=1)}),
    "scan_blank_output": dict(
        about="A scan turn that answered only spaces: no footer.",
        modules={"scan"}, script={"_run_claude_streaming": Result(output="   ")}),
    "short_tool_rows": dict(
        about="Tool rows without a summary, and one whose input is empty.",
        script={"_run_claude_streaming": Result(output="Read it.", tool_calls=[
            ("Read", 0.5), ("Bash", 1.0, "ls", None, {})])}),
    "no_size_record": dict(
        about="The prompt's size record fails: the dispatch log carries none.",
        script={"_prompt_size_record": None}),
    "pipeline_quiet": dict(
        about="The pipeline answers with no problems; the fallback row with no time.",
        args={"channel": "C-SCHED", "user_msg": "Find a time"},
        script={"_turn_lane": "sched", "model_arms.arm_for": "pipeline",
                "_pipeline_scheduling_live": (Result(output="Times offered."),
                                              {"steps": 1, "seconds": 1.0, "backstop": None})}),
    "pipeline_no_time": dict(
        about="The pipeline falls back after no time at all.",
        args={"channel": "C-SCHED", "user_msg": "Find a time"},
        script={"_turn_lane": "sched", "model_arms.arm_for": "pipeline", "model_arms.arm_of": "pipeline",
                "_pipeline_scheduling_live": (None, {"fallback": "error", "steps": 0, "seconds": 0.0})}),
    "remote_timeout_row": dict(
        about="The on-prem arm times out in a topic with an arm: its row says so.",
        script={"model_arms.arm_for": "remote", "model_arms.arm_of": "remote",
                "_run_claude_streaming": Seq(Result(output="", timed_out=True, returncode=-1), OK)}),
    "no_chunks": dict(
        about="A failed turn whose line splits into nothing: no post, no Try again.",
        script={"_run_claude_streaming": Result(output=""), "_smart_chunk": []}),
    "scheduling_tools_shadow": dict(
        about="Claude's turn used a scheduling tool without the module: the remote shadow runs.",
        script={"_used_scheduling_tools": True}),
    "timeout_without_limit": dict(
        about="A timeout raised with no limit of its own: the turn's limit is named.",
        args=thread_reply(user_msg="Look again"),
        script={"fetch_thread_history": Raise(subprocess.TimeoutExpired(["history"], None))}),
    "no_thread_ts": dict(
        about="A message with no thread id: the claims read the message's own id.",
        args={"thread_ts": ""}),
    "no_msg_ts": dict(
        about="A message with no id of its own: no owner words are found for it.",
        args={"msg_ts": ""}),
    "remote_none_output": dict(
        about="The on-prem arm's run reports no output at all: Claude redoes it.",
        script={"model_arms.arm_for": "remote", "_run_claude_streaming": Seq(Result(output=None), OK)}),
    "scan_none_output": dict(
        about="A scan turn whose run reports no output at all: the warning line, no footer.",
        modules={"scan"}, script={"_run_claude_streaming": Result(output=None)}),
    "rerun_cancelled": dict(
        about="Claude's redo of a failed on-prem turn is stopped.",
        script={"model_arms.arm_for": "remote",
                "_run_claude_streaming": Seq(Result(output="", returncode=1), Result(output="", cancelled=True))}),
    "merged_reply_empty": dict(
        about="The reply check's second pass leaves no words and the footer is empty: nothing traced.",
        script={"reply_check.applies": True, "reply_check_pass.examine": Call(_bounce),
                "reply_check_pass.merge": "", "_record_invocation": ""}),
    "no_journal_timeout": dict(
        about="The draft journal has no offset, then the run times out: nothing to surface.",
        script={"draft_events.offset": None, "_run_claude_streaming": Result(output="", timed_out=True,
                                                                              returncode=-1)}),
    "no_journal_cancel": dict(
        about="The draft journal has no offset, then the run is stopped: nothing to surface.",
        script={"draft_events.offset": None, "_run_claude_streaming": Result(output="", cancelled=True)}),
})

# The models set up on this computer (`up`): with one, no second model is
# tried and the turn says why it ended.
CASES.update({
    "only_codex": dict(
        about="Codex alone is set up and nothing picked a tier: the turn runs on Codex, no Claude run.",
        up=("codex",), harness_result=(Result(output="Codex answered."), {"thread_id": "cx-5"}),
        script={"_run_claude_streaming": Raise(AssertionError("Claude was called"))}),
    "only_codex_signed_out": dict(
        about="Codex alone is set up and its sign-in is refused: the turn ends and says so, no Claude run.",
        up=("codex",), harness_result=(None, {"harness_error": "401 Unauthorized"}),
        script={"_run_claude_streaming": Raise(AssertionError("Claude was called"))}),
    "only_codex_no_answer": dict(
        about="Codex alone is set up and it returns nothing: the turn ends with Try again.",
        up=("codex",), harness_result=(None, None),
        script={"_run_claude_streaming": Raise(AssertionError("Claude was called"))}),
    "only_codex_after_remote": dict(
        about="The on-prem arm fails where Codex alone is set up: Codex takes the message.",
        up=("codex",), harness_result=(Result(output="Codex redid it."), {"thread_id": "cx-6"}),
        script={"model_arms.arm_for": "remote",
                "_run_claude_streaming": Result(output="", returncode=1)}),
    "only_codex_after_remote_fails": dict(
        about="The on-prem arm fails, then Codex, the one model set up, reaches its limit: the turn ends.",
        up=("codex",), harness_result=(None, {"harness_error": "usage limit reached"}),
        script={"model_arms.arm_for": "remote",
                "_run_claude_streaming": Result(output="", returncode=1)}),
    "no_model_set_up": dict(
        about="No model is set up: no run starts, and the line says so.",
        up=(), script={"_run_claude_streaming": Raise(AssertionError("Claude was called"))}),
    "tier_record_unread": dict(
        about="The record of the models set up cannot be read: no run starts, and the line says so.",
        script={"_tiers.resolve": Raise(RoutingRefused("The list cannot be read.")),
                "_run_claude_streaming": Raise(AssertionError("Claude was called"))}),
    "claude_signed_out": dict(
        about="Claude's login is gone: the line names the words, and the card goes under it",
        up=("claude",), script={"_run_claude_streaming": Result(
            output="Say `connect Claude` in the chat to sign in again, then ask again.", returncode=1, login_lost=True),
                "_offer_model_signin": True}),
    "claude_limit": dict(
        about="Claude Code answers with its own limit line: the reply names Claude, the reset and what to do.",
        up=("claude",), script={"_run_claude_streaming": Result(
            output="You've hit your session limit \u00b7 resets 11am", returncode=1)}),
})
