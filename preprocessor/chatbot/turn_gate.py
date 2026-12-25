"""The turn's gate, its first phase: the hand-off's side session, the
message parked while the bot drains for a restart, the ack reaction,
`stop`, `usage`, the bot's own commands, the tier tag, the EA switch and
the quick answers, before any model turn.

Moved from ea-chat-bot.py (docs/dev/bot-split.md).
"""
import logging
import time
import turn_usage as _turn_usage
from claude_usage import format_usage_report, report_usage
from preprocessor import (
    brand as _brand, model_tiers as _tiers, quick_answers as _quick,
    signin_addresses as _addresses,
)
from preprocessor.chatbot.turns import (
    _OWNER_SENT, _TURN_WORDS, _active_lock, _active_threads, _register_dispatch,
)
from preprocessor.chatbot.claude_run import _cancel_thread_runs, _turn_cancel
from preprocessor.chatbot.turn_prompt import _purge_stale_bodies
from preprocessor.chatbot.quick import _quick_answer, _quick_record
from preprocessor.chatbot.room_sessions import _handle_bot_command
from preprocessor.chatbot.rooms import _handle_pair_link

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py when it imports this module (chatbot.bind):
# the bot's own objects, made once at its start and never replaced.
BOUND = ("FRONTEND", "_swap_reaction", "_thread_busy", "_usage_refresh_run")
FRONTEND = None
_swap_reaction = None
_thread_busy = None
_usage_refresh_run = None


# A path from the checkout, so each line says which folder to run it in.
RESUME_COMMAND = "python3 preprocessor/policy_switches.py resume"


def _paused_text(owner_paused: bool) -> str:
    """The line a message gets while the assistant is paused, for the pause
    that holds: the owner's own (policy_switches.py pause, which only his
    `resume` lifts) or the one in ea-config.json (which `resume` lifts too)."""
    name = _brand.assistant()
    if owner_paused:
        return (f":double_vertical_bar: {name} is paused by you. Background maintenance continues. "
                f"To resume, run `{RESUME_COMMAND}` as yourself in {name}'s folder on the "
                f"computer {name} runs on.")
    return (f":double_vertical_bar: {name} is paused (`ea_enabled: false` in ea-config.json). "
            f"Background maintenance continues. Set `ea_enabled: true` to resume, or run "
            f"`{RESUME_COMMAND}` as yourself in {name}'s folder.")


def _unreadable_text(file: str = "") -> str:
    """The line a message gets when the pause switch cannot be read: no
    turn runs, since the assistant may be paused. `file` is the name of
    the settings file at fault, when it is known."""
    name = _brand.assistant()
    which = f"its settings file `{file}`" if file else "one of its settings files"
    return (f":double_vertical_bar: {name} cannot read {which}, so it cannot tell whether it is paused. "
            f"It does not answer this message. Send it again in a minute. If this line comes back, run "
            f"`python3 scripts/ea-doctor.py` in {name}'s folder on the computer {name} runs on. "
            f"It says how to repair the file.")


def _owner_paused() -> bool:
    """Whether the owner's own pause holds. A read that fails says no: the
    line then names the file's pause, and `resume` lifts either."""
    try:
        from preprocessor import policy_switches as _policy
        return bool(_policy.owner_paused())
    except Exception:
        return False


def _turn_gate(*, channel, thread_ts, msg_ts, user_msg, user_id, is_thread_reply, session_key,
               draining):
    """1. The gate, before any model turn (handle_message_async): a pairing
    link the owner pasted, the hand-off's side session, the message parked while the
    bot drains for a restart, the ack reaction, `stop`, `usage`, the bot's
    own commands, the tier tag, the EA switch and the quick answers. None
    when one of them answered the message; else what the rest of the turn
    runs on. `draining` is the bot's _DRAINING as the message reached the
    turn: the SIGTERM handler sets it again, so the gate takes it from the
    bot."""
    # A pairing link of the web chat in a message the owner sent is the
    # bot's own to answer on every front end, before the message is parked,
    # kept or handed to a model. A turn the bot built (a hand-off, a
    # scheduling follow-up, a card's turn) quotes text from mail, and its
    # message is the bot's own post: a link or a sign-in address in it is
    # no paste of his, so the turn runs on the text with each one left out.
    if str(msg_ts or "") not in _OWNER_SENT:
        user_msg = _addresses.redact(user_msg)
    elif _handle_pair_link(channel, thread_ts, msg_ts, user_msg):
        return
    asked = _TURN_WORDS.get(str(msg_ts or "")) or {}
    if asked.get("handoff") and asked.get("mode") != "full" and not session_key:
        from preprocessor import session_registry as _hs
        session_key = _hs.side_key(thread_ts, f"handoff-{msg_ts}")
    skey = session_key or thread_ts
    # When the message reached this turn, and the message the turn runs: a
    # typed "try again" puts the failed message in its place (quick answers).
    t_started, turn_msg = time.monotonic(), user_msg
    if draining:
        # A restart is seconds away. Park the message for the next instance
        # instead of starting a run the restart would kill.
        _register_dispatch(f"deferred-{msg_ts}", channel, thread_ts, lane="deferred",
                           msg_ts=msg_ts, user_msg=user_msg, user_id=user_id,
                           is_thread_reply=is_thread_reply, session_key=session_key)
        try:
            FRONTEND.post(channel=channel, thread_ts=thread_ts,
                          text=":recycle: Restarting for an update; I will pick this up in a minute.")
        except Exception:
            pass
        return
    _purge_stale_bodies()

    ack = ("hourglass_flowing_sand" if not session_key and _thread_busy(channel, thread_ts)
           else "eyes")
    # Eyes: the session is reading this now. Hourglass: it is still on
    # the message before, and this one waits its turn. A side session does
    # not wait for its thread; a busy one swaps to the hourglass below.
    if not FRONTEND.react(channel, msg_ts, ack):
        log.warning(f"Failed to add reaction: {ack}")

    # A `stop` or `cancel` while this thread's turn runs ends that turn
    # instead of queueing behind it. With nothing running the message is
    # an ordinary one and Claude reads it.
    if _turn_cancel.is_cancel(user_msg):
        stopped = _cancel_thread_runs(channel, thread_ts)
        if stopped:
            names = "; ".join(f"\"{m}\"" for m in stopped)
            try:
                FRONTEND.post(channel=channel, thread_ts=thread_ts,
                              text=f":octagonal_sign: Stopped: {names}. A draft it made before the stop "
                                   "keeps its card; cancel it there.")
                _swap_reaction(channel, msg_ts, ack, "white_check_mark")
            except Exception as e:
                log.warning(f"cancel post failed: {e}")
            with _active_lock:
                _active_threads.discard(msg_ts)
            return

    # Handle "usage" / "quota" command without invoking Claude
    if user_msg.strip().lower() in ("usage", "quota", "limits"):
        try:
            # The saved reading, else a one-word refresh run, else the
            # usage endpoint (claude_usage.report_usage); under it, the
            # plan of each other harness some task runs on (Codex's).
            # Claude has a part only where it is set up.
            parts = [format_usage_report(report_usage(refresh=_usage_refresh_run))] \
                if _turn_usage.claude_in_use() else []
            response = "\n\n".join([*parts, *_turn_usage.more_reports()]) \
                or "No model that is set up on this computer reports its usage."
            FRONTEND.post(
                channel=channel, thread_ts=thread_ts, text=response,
            )
            _swap_reaction(channel, msg_ts, "eyes", "white_check_mark")
        except Exception as e:
            log.error(f"Usage command failed: {e}")
            _swap_reaction(channel, msg_ts, "eyes", "x")
        finally:
            with _active_lock:
                _active_threads.discard(msg_ts)
        return

    # Bot-answered commands (adopt session, conversations, name this
    # conversation, open a channel): no Claude call, and before the EA
    # switch so they work while the EA is paused.
    if _handle_bot_command(channel, thread_ts, msg_ts, user_msg):
        return
    # A tier tag on the message (`@fable ...`, `ask fable: ...`) names the
    # model for this one turn and comes off before anything reads the text.
    turn_tag, user_msg = _tiers.split_tag(user_msg)

    # Check master EA switch. While it is off no model turn runs, whatever else
    # fails here: the paused line is a courtesy, so a line that cannot be
    # built or posted still ends the turn. The read raises on a file it cannot
    # use, the owner's or ea-config.json: that switch cannot be told to be on,
    # and counts as off.
    paused, unreadable, at_fault = False, False, ""
    try:
        from preprocessor.ea_config import is_ea_enabled as _is_ea_enabled
        if not _is_ea_enabled():
            paused = True
    except Exception as e:
        log.error(f"the pause switch could not be read, so no turn runs: "
                  f"{type(e).__name__}: {' '.join(str(e).split())[:400]}")
        paused, unreadable, at_fault = True, True, getattr(e, "file", "")
    if paused:
        try:
            if unreadable:
                FRONTEND.post(channel=channel, thread_ts=thread_ts, text=_unreadable_text(at_fault))
            else:
                FRONTEND.post(
                    channel=channel, thread_ts=thread_ts,
                    text=_paused_text(_owner_paused()),
                )
        except Exception as e:
            log.warning(f"paused line not posted: {e}")
        try:
            _swap_reaction(channel, msg_ts, "eyes", "double_vertical_bar")
        except Exception as e:
            log.warning(f"paused reaction not set: {e}")
        with _active_lock:
            _active_threads.discard(msg_ts)
        return

    # Quick answers (preprocessor/quick_answers.py): "done", "cancel", "send
    # it" or "try again" as the whole message, in a conversation that gives
    # it one meaning, is answered in code with no model. Read on the
    # message as he typed it (turn_msg); a tier tag makes it no phrase.
    quick = None
    try:
        quick = _quick_answer(channel, thread_ts, msg_ts, turn_msg,
                              is_thread_reply=is_thread_reply, side=session_key)
    except Exception as e:
        log.warning(f"quick answer failed, the model turn runs: {e}")
    if quick is not None:
        _quick_record(quick, " ".join(_turn_cancel.own_words(turn_msg).split()), channel,
                      thread_ts, t_started)
    if quick is not None and quick.outcome in ("answered", "repeat"):
        if quick.note:
            from preprocessor import session_registry as _qs
            _quick.remember_note(_qs, thread_ts, quick.note)
        _swap_reaction(channel, msg_ts, ack, "white_check_mark")
        with _active_lock:
            _active_threads.discard(msg_ts)
        return
    if quick is not None and quick.outcome == "retry" and quick.user_msg:
        turn_msg = quick.user_msg
        turn_tag, user_msg = _tiers.split_tag(turn_msg)
    return asked, session_key, skey, ack, turn_tag, user_msg, turn_msg, quick
