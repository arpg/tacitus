"""The turn's session and lane, its second phase: the correction record,
the thread's context, the skills, the context export, the resident pane,
the session lookup under the room's rotation lock and the session lock,
the stopped and quick notes, the staging token, the model and the effort.

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import logging
import re
from preprocessor import quick_answers as _quick
from preprocessor.chatbot.turns import SESSION_WAIT_MAX_S, _session_lock
from preprocessor.chatbot.claude_run import _WITHDRAWN, _turn_cancel
from preprocessor.chatbot.turn_prompt import _detect_skill
from preprocessor.chatbot.quick import _failed_line, _quick_corrected
from preprocessor.chatbot.room_sessions import (
    _bind_room_session, _maybe_rotate_room_session, _room_rotate_lock,
)
from preprocessor.chatbot.resident_dispatch import _try_resident_dispatch
from preprocessor.chatbot.context_export import _handle_context_export
from preprocessor.chatbot.room_scope import _channel_scope

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py when it imports this module (chatbot.bind):
# the bot's own objects, made once at its start and never replaced.
BOUND = (
    "CHANNEL_ID", "EA_CHANNEL_LABEL", "MODEL", "SCHED_CHANNEL_ID", "_swap_reaction",
    "fetch_thread_history",
)
CHANNEL_ID = None
EA_CHANNEL_LABEL = None
MODEL = None
SCHED_CHANNEL_ID = None
_swap_reaction = None
fetch_thread_history = None


def _turn_session(st, *, channel, thread_ts, msg_ts, user_msg, turn_msg, is_thread_reply,
                  session_key, skey, asked, quick, ack):
    """2. The session and the lane (handle_message_async): the correction
    record, the thread's context, the skills, the context export's own flow,
    the resident pane, the session lookup under the room's rotation lock and
    the session lock, the stopped and quick notes, the staging token, the
    model and the effort. None when the turn ends here (a context export,
    the resident took the message, the session stayed busy, the message was
    deleted); else the session the turn runs in and its task. The session
    lock, once held, and the staging token go on the TurnState."""
    # Detect user corrections to handler responses (dispatch instrumentation)
    if is_thread_reply:
        _CORRECTION_RE = re.compile(
            r"\b(?:no\b|wrong|undo|not that|actually|that's not|"
            r"that wasn't|incorrect|oops)\b", re.IGNORECASE)
        if _CORRECTION_RE.search(user_msg):
            log.info(f"Correction signal detected in thread reply: {user_msg[:60]!r}")
            # A quick answer just before it in the conversation was wrong
            # (not when the text is a failed message run once more).
            if quick is None or quick.outcome != "retry":
                _quick_corrected(channel, thread_ts)

    # Build thread context for follow-up messages
    thread_context = history = ""
    if is_thread_reply:
        history = fetch_thread_history(channel, thread_ts)
        if history:
            thread_context = f"""
This is a FOLLOW-UP message in an ongoing thread. Here is the full
conversation so far (your prior responses are marked [EA], the user's
messages are marked [User]):

--- THREAD HISTORY ---
{history}
--- END THREAD HISTORY ---

The user's latest message (act on THIS):
> {user_msg}

IMPORTANT: You have full context of the conversation above. Do NOT
ask the user to repeat information. Do NOT contradict your earlier
responses unless the user corrected you. If the user says "no" or
corrects you, carefully re-read the thread to understand what they
actually want.
"""

    # Build the prompt
    if thread_context:
        task_block = thread_context
    else:
        task_block = f"""The user posted this NEW message in {EA_CHANNEL_LABEL}:

> {user_msg}"""
    # The prompt's named parts, in the order it carries them, for its
    # size record (prompt_size.measure; names and bytes only). Text no
    # part claims is the wrapper.
    task_named = ([("thread_history", history)] if thread_context else []) + [("message", user_msg)]

    # Load relevant skill instructions based on message content
    skill_named: list = []
    skill_instructions = _detect_skill(user_msg, is_thread_reply, named=skill_named)

    # Context export: special three-phase flow (only in threads)
    # Top-level topic dumps fall through to normal Claude path with
    # context-export.md loaded as skill instructions
    if "context-export.md" in skill_instructions and is_thread_reply:
        _handle_context_export(channel, thread_ts, msg_ts)
        return

    # Resident-pane dispatch: when enabled, messages go to the
    # long-lived INTERACTIVE Claude session in tmux (ea-resident), one
    # continuous conversation billed on the subscription. Falls back to
    # the per-thread session path below when the pane is down.
    # The scheduling channel is its own lane: one session per thread,
    # its own operating file, no resident, no room binding and no
    # conversation index. A new thread starts from nothing.
    sched_lane = bool(SCHED_CHANNEL_ID) and channel == SCHED_CHANNEL_ID
    # One topic, one session (ea-config.json chat_sessions, default
    # "per-topic"): the main channel and the DM take the same
    # per-thread path as the rooms, so a topic's context is never
    # shared with another topic and never rotated away mid-thread. A
    # follow-up in a topic the resident served before starts a session
    # seeded with the topic's full history (thread_context above).
    try:
        from preprocessor import ea_config as _ea_cfg_sessions
        per_topic = _ea_cfg_sessions.get_chat_sessions() == "per-topic"
    except Exception:
        per_topic = True
    try:
        from preprocessor import resident_bridge as _resident_cfg
        # A side session (session_key) is a thread's own construct: the
        # one resident session has none, so such a turn runs here; so
        # does a hand-off ask, whose file this path attaches.
        if (_resident_cfg.enabled() and not sched_lane and not per_topic and not session_key
                and not asked.get("handoff")):
            if _try_resident_dispatch(channel, thread_ts, msg_ts,
                                      user_msg, is_thread_reply,
                                      skill_instructions):
                return
            log.info("Resident bridge unavailable — falling back to "
                     "per-thread session path")
    except Exception as e:
        log.warning(f"Resident dispatch error ({e}) — falling back")

    # Session-per-thread: one persistent Claude conversation per Slack
    # thread. The model carries its own memory of drafts, ids and
    # decisions, and plans its own multi-step work sequentially inside
    # the session. Nothing splits one intent into parallel blind steps,
    # and no regex fast-path intercepts a nuanced request.
    from preprocessor import session_registry as _sessions
    # A #tmp- channel mirrors ONE session: every new thread in it is
    # bound to that session before lookup, so the whole room is one
    # conversation.
    # The rotation check, the binding, the lookup and the first try at
    # the session lock happen under the room's lock, so a rotation
    # cannot move the room between this thread's lookup and its lock.
    # The wait for a busy session happens outside it.
    # A side session is never bound to the room's: that would put it
    # back in line behind the thread.
    with _room_rotate_lock(channel):
        if not sched_lane and not session_key:
            try:
                _maybe_rotate_room_session(channel, thread_ts, is_thread_reply)
            except Exception as e:
                log.warning(f"room rotation check failed: {e}")
            _bind_room_session(channel, thread_ts)
        session_id, resuming, session_meta = _sessions.lookup(skey)
        session_lock = _session_lock(session_id)
        got_session_lock = session_lock.acquire(blocking=False)
    if not got_session_lock:
        if ack != "hourglass_flowing_sand":
            _swap_reaction(channel, msg_ts, "eyes", "hourglass_flowing_sand")
            ack = "hourglass_flowing_sand"
        log.info(f"session {session_id[:8]}… is mid-turn; message {msg_ts} waits")
        if not session_lock.acquire(timeout=SESSION_WAIT_MAX_S):
            _swap_reaction(channel, msg_ts, "hourglass_flowing_sand", "x")
            _failed_line(channel, thread_ts, msg_ts, turn_msg, "not_started",
                         ":x: The previous message in this thread is still running after "
                         "20 minutes, so I did not start this one. Send it again in a bit.",
                         side=session_key)
            return
        # the turn before may have minted or replaced the session
        session_id, resuming, session_meta = _sessions.lookup(skey)
    st.held_session_lock = session_lock
    if _WITHDRAWN.has(msg_ts):
        log.info(f"message {msg_ts} was deleted while it waited; not starting it")
        return
    if ack == "hourglass_flowing_sand":
        _swap_reaction(channel, msg_ts, "hourglass_flowing_sand", "eyes")
        ack = "eyes"
    # A turn the user stopped left its request in this session's
    # transcript with no answer: this turn's prompt withdraws it, in the
    # task block (a fresh prompt) and in the continuation below.
    stopped_note = _turn_cancel.take_stop_note(_sessions, skey, session_meta)
    if stopped_note:
        log.info(f"thread {thread_ts}: the turn withdraws the request the user stopped")
        task_block = task_block + "\n\n" + stopped_note
    # What the bot answered in code since this session's last turn
    # (quick answers): an item it closed, a card it cancelled. The
    # session never saw those messages.
    quick_note = _quick.take_note(_sessions, skey, session_meta)
    if quick_note:
        task_block = task_block + "\n\n" + quick_note
    # One token for the whole turn: the prompt names it and the claims
    # below take it, even if a failed resume mints a new session.
    st.stage_tok = _sessions.stage_token(session_id)
    if resuming and not _sessions.session_exists(session_id):
        # a room's first message: the session is registered but has
        # no transcript yet, so it starts with the full prompt
        resuming = False
    log.info(f"Session: {'RESUME' if resuming else 'NEW'} "
             f"{session_id[:8]}… for thread {thread_ts}")
    # An adopted session (a room's specialist, a shell conversation)
    # carries its model and effort from its first turn, before any
    # transcript exists; a thread's own fresh session runs on the
    # bot's default.
    pinned = resuming or bool(session_meta.get("adopted_from"))
    run_model = (session_meta.get("model") if pinned else "") or MODEL
    run_effort = (session_meta.get("effort") if pinned else "") or ""
    if not run_effort and channel != CHANNEL_ID:
        # a room thread bound before effort was kept on the thread row
        room = _channel_scope(channel)
        if room and room.get("session_id") == session_id:
            run_effort = room.get("effort", "") or ""
    if sched_lane and not resuming:
        # The scheduling channel has its own model and effort knobs;
        # the thread keeps them for its whole life.
        from preprocessor import ea_config as _ea_config
        run_model = _ea_config.get_models().get("scheduler") or MODEL
        run_effort = _ea_config.get_efforts().get("scheduler") or ""
        try:
            _sessions.remember(skey, model=run_model, effort=run_effort)
        except Exception as e:
            log.warning(f"scheduler model pin failed: {e}")
    if not resuming:
        # The conversation index: a new thread is titled by its first
        # message and remembers which channel it lives in.
        try:
            _sessions.remember(skey, channel=channel,
                               title=_sessions.title_from_message(user_msg))
        except Exception as e:
            log.warning(f"session title failed: {e}")
    return (sched_lane, history, thread_context, task_block, task_named, skill_named,
            skill_instructions, session_id, resuming, session_meta, stopped_note, quick_note,
            run_model, run_effort)
