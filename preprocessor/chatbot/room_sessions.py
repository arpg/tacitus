"""Usage tips, the bot's own commands and a room's session: the owner's
word in a tip's own thread (more, not now, never), the messages the bot
answers with no model (adopt a session, the conversations, naming one,
opening a room, the version), a room bound to the session it continues,
and a room's session started over when it grows too large, with its
journal line.

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import dataclasses
import logging
import re
import subprocess
import threading
import uuid
from preprocessor import model_tiers as _tiers
from preprocessor.chatbot.turns import _active_lock, _active_threads, _session_lock
from preprocessor.chatbot.cards import _post_card
from preprocessor.chatbot.rooms import (
    _handle_google_signin, _handle_outlook_signin, _handle_unmatched_signin,
    _leave_out_signin_address,
)
from preprocessor.chatbot.model_signin import _handle_model_signin
from preprocessor.chatbot.bot_commands import _colleague_command
from preprocessor.chatbot.room_scope import _CHANNEL_SCOPE_CACHE, _channel_scope

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py once it has made the last of them, before any
# code of this module runs (chatbot.bind): the bot's own objects, never
# replaced after that.
BOUND = (
    "CHANNEL_ID", "EA_BOT_SCRIPT_DIR", "EA_BOT_USER", "FRONTEND", "MODEL", "_swap_reaction",
    "_turn_lane",
)
CHANNEL_ID = None
EA_BOT_SCRIPT_DIR = None
EA_BOT_USER = None
FRONTEND = None
MODEL = None
_swap_reaction = None
_turn_lane = None


# ── Usage tips: the owner's word in a tip's own thread ───────────────
# A weekly usage tip (preprocessor/usage_tips.py, docs/ea/usage-tips.md)
# opens a thread of its own. `more`, `not now` and `never` (or `stop`) in
# that thread are answered here, with no model call: the thread is a tip's
# when its first message is the bot's tip, and the word answers the last
# tip the bot posted in it. Any other message there is a normal turn.

def _handle_usage_tip_reply(channel: str, thread_ts: str, msg_ts: str,
                            user_msg: str) -> bool:
    """True when the message was a tip word in a tip's thread (and is now
    answered); False to continue into the normal dispatch."""
    try:
        from preprocessor import usage_tips as _tips
    except Exception as e:
        log.warning(f"usage tips unavailable: {e}")
        return False
    word = _tips.reply_word(user_msg)
    if not word or not thread_ts or thread_ts == msg_ts:
        return False
    try:
        msgs = FRONTEND.thread_replies(channel, thread_ts, 50)
    except Exception as e:
        log.warning(f"usage tip: reading the thread failed: {e}")
        return False
    tip_id = _tips.tip_in_thread([(m.text or "", bool(m.is_self or m.is_bot)) for m in msgs])
    if not tip_id:
        return False
    try:
        res = _tips.handle_reply(tip_id, word, quote=user_msg)
        FRONTEND.post(channel=channel, thread_ts=thread_ts, text=res["text"])
        _swap_reaction(channel, msg_ts, "eyes", "white_check_mark")
        log.info(f"usage tip {tip_id}: {word}" + (f", next {res['next']}" if res.get("next") else ""))
    except Exception as e:
        log.error(f"usage tip reply failed: {e}")
        _swap_reaction(channel, msg_ts, "eyes", "x")
    finally:
        with _active_lock:
            _active_threads.discard(msg_ts)
    return True


def _handle_bot_command(channel: str, thread_ts: str, msg_ts: str,
                        user_msg: str) -> bool:
    """Answer the messages the bot handles itself, with no Claude call:
    `adopt session`, `conversations`, `name this conversation`, `open a
    channel`, `version`, and a usage tip's `more`, `not now` and `never`.
    True when the message was one of them (and is now answered); False to
    continue into the normal dispatch. Lives outside
    handle_message_async so that function stays within the window the
    style-guard wiring test inspects."""
    if _handle_usage_tip_reply(channel, thread_ts, msg_ts, user_msg):
        return True
    # The sign-ins from the chat, with no model call. Outlook's
    # (outlook_signin.py): the command posts its :lock: card, and a pasted
    # Outlook address finishes the sign-in the card's tap began; before
    # Google's, which answers any pasted address with a state. Google's
    # (google_signin.py): the connect command and the pasted address the
    # browser landed on. An AI service's (hosted_signin.py) is a command
    # and a card. Any other sign-in address gets the warning. Once
    # answered, a pasted address leaves its code out of the message itself
    # where the front end allows (signin_addresses.py).
    if (_handle_outlook_signin(channel, thread_ts, msg_ts, user_msg)
            or _handle_google_signin(channel, thread_ts, msg_ts, user_msg)
            or _handle_model_signin(channel, thread_ts, msg_ts, user_msg)
            or _handle_unmatched_signin(channel, thread_ts, msg_ts, user_msg)):
        from preprocessor import signin_addresses as _addresses
        if _addresses.has_address(user_msg):
            _leave_out_signin_address(channel, thread_ts, msg_ts, user_msg)
        return True
    # "adopt session <uuid> [as <model>]": continue a conversation held in
    # the ea-bot shell (scripts/ea-bot-shell.sh) in THIS thread. The shell
    # session lives in the same project directory as the ones the bot
    # resumes, so binding the thread to its id is the whole handoff. No
    # Claude call; the next message in the thread resumes it.
    # The tiers (model_tiers.py): `use fable|opus|local` (`escalate`,
    # `hand back`) pins the topic's tier on its session row and its arm
    # (`local` is the on-prem arm); `which model` names the tier and why.
    # Answered here, no model call.
    _cmd = _tiers.parse_command(user_msg)
    if _cmd:
        try:
            from preprocessor import model_arms as _arms
            from preprocessor import session_registry as _sess
            lane = _turn_lane(channel, "")
            floor_note = _tiers.chat_floor_note(lane) if _cmd.get("tier") == "local" else ""
            if floor_note:
                # The chat floor: no pin to the owner's own model on a chat
                # or scheduling lane; the topic stays where it was.
                text = f":label: {floor_note}"
            elif _cmd["cmd"] == "use":
                # A model that is not set up here gets no pin: the topic stays
                # where it was. `hand back` goes to the first one that is.
                tier = _tiers.hand_back_tier() if _tiers.is_hand_back(user_msg) else _cmd["tier"]
                refused = _tiers.pin_refusal(tier)
                sid = ""
                if refused:
                    text = f":label: {refused}"
                else:
                    _arms.pin(channel, thread_ts, _tiers.arm_of(tier), lane=lane, reason="user")
                    sid, _resuming, _meta = _sess.lookup(thread_ts)
                    _sess.remember(thread_ts, tier=tier)
                    text = ":label: " + _tiers.pinned_line(tier)
                try:
                    if sid and tier == "local" and _sess.session_file(sid).stat().st_size > 400_000:
                        text += (" This conversation is long, so the on-prem model reads its "
                                 "newest part; ask for a summary first if the older part matters.")
                except OSError:
                    pass
            else:
                sid, _resuming, meta = _sess.lookup(thread_ts)
                row = _arms.arm_of(channel, thread_ts) or {}
                pick = _tiers.resolve(lane=lane, thread_ts=thread_ts, session_meta=meta,
                                      arm=row.get("arm", ""))
                moved = " The model you named is not set up on this computer." if pick["note"] == "not-set-up" else ""
                text = (":label: " + _tiers.describe(pick["tier"], pick["source"]) + moved + " " +
                        _tiers.pin_help(lane)).rstrip()
            FRONTEND.post(channel=channel, thread_ts=thread_ts, text=text)
            _swap_reaction(channel, msg_ts, "eyes", "white_check_mark")
        except Exception as e:
            log.error(f"tier command failed: {e}")
            FRONTEND.post(channel=channel, thread_ts=thread_ts, text=f":x: {str(e)[:200]}")
            _swap_reaction(channel, msg_ts, "eyes", "x")
        return True

    _adopt = re.match(
        r"^\s*(?:adopt|continue|resume)\s+session\s+([0-9a-f-]{36})"
        r"(?:\s+(?:as|with|model)\s+(\S+))?\s*$",
        user_msg.strip(), re.I)
    if _adopt:
        from preprocessor import session_registry as _sessions_mod
        sid, model = _adopt.group(1).lower(), (_adopt.group(2) or "")
        try:
            # `as fable` / `as opus` name a tier; any other word is a model id
            model = _tiers.model_alias(model, default_model=MODEL) if model else ""
            entry = _sessions_mod.adopt(thread_ts, sid, source="chat",
                                        model=model)
            shown = f" with model `{model}`" if model else ""
            note = (f":link: This thread now continues session `{sid[:8]}…`"
                    f"{shown}. Your next message here resumes it with its "
                    f"whole memory. To take it back to the shell: "
                    f"`bash scripts/ea-bot-shell.sh --resume {sid}`. "
                    f"Drive it from one place at a time.")
            if entry.get("meta", {}).get("replaced"):
                note += (f" (Replaced this thread's earlier session "
                         f"`{entry['meta']['replaced'][:8]}…`.)")
            FRONTEND.post(channel=channel, thread_ts=thread_ts,
                          text=note)
            _swap_reaction(channel, msg_ts, "eyes", "white_check_mark")
        except (ValueError, FileNotFoundError) as e:
            FRONTEND.post(
                channel=channel, thread_ts=thread_ts,
                text=f":x: Could not adopt that session: {e}")
            _swap_reaction(channel, msg_ts, "eyes", "x")
        except Exception as e:
            log.error(f"adopt session failed: {e}")
            _swap_reaction(channel, msg_ts, "eyes", "x")
        finally:
            with _active_lock:
                _active_threads.discard(msg_ts)
        return True

    # The conversation index and the channel spawner: answered here, no
    # Claude call.
    _cmd = _colleague_command(channel, thread_ts, msg_ts, user_msg)
    if _cmd is not None:
        try:
            if _cmd.get("text"):
                if _cmd.get("card"):
                    _post_card(channel, dataclasses.replace(_cmd["card"],
                                                            fallback_text=_cmd["text"]),
                               thread_ts=thread_ts)
                else:
                    FRONTEND.post(channel=channel, thread_ts=thread_ts, text=_cmd["text"])
            _swap_reaction(channel, msg_ts, "eyes",
                           "question" if _cmd.get("picker")
                           else "white_check_mark" if _cmd.get("ok", True) else "x")
        except Exception as e:
            log.error(f"colleague command failed: {e}")
            _swap_reaction(channel, msg_ts, "eyes", "x")
        finally:
            with _active_lock:
                _active_threads.discard(msg_ts)
        return True
    return False


def _bind_room_session(channel: str, thread_ts: str) -> None:
    """A session room mirrors one conversation; a project room has its
    own specialist, minted on the room's first message and kept on the
    channel row. Every new thread in either kind of room is bound to that
    session before the registry lookup."""
    from preprocessor import session_registry as _sessions
    room = _channel_scope(channel) if channel != CHANNEL_ID else None
    if not room or _sessions.has(thread_ts):
        return
    room_sid = room.get("session_id") or ""
    if not room_sid and room.get("kind") == "project":
        try:
            from preprocessor import ea_channels as _ea_channels
            room_sid = str(uuid.uuid4())
            from preprocessor import ea_config as _ea_config
            _ea_channels.set_session(channel, room_sid,
                                     model=_ea_config.get_models()["room_specialist"],
                                     effort=_ea_config.get_efforts()["room_specialist"])
            _CHANNEL_SCOPE_CACHE.pop(channel, None)
            log.info(f"room #{room.get('name')} gets specialist session {room_sid[:8]}…")
        except Exception as e:
            log.warning(f"room session mint failed: {e}")
            room_sid = ""
    if room_sid:
        try:
            _sessions.adopt(thread_ts, room_sid, source=f"{room.get('kind')}-room",
                            model=room.get("model", ""), effort=room.get("effort", ""),
                            require_file=False)
            log.info(f"thread {thread_ts} bound to room session "
                     f"{room_sid[:8]}… (#{room.get('name')})")
        except Exception as e:
            log.warning(f"room bind failed: {e}")


ROOM_ROTATION_NOTE = (
    "This room's specialist session started over because its transcript "
    "outgrew fast-turn size. The project context above carries the room's "
    "durable memory: read the project pack and journal "
    "(`project_store.py pack --project <id>`) before you assume an earlier "
    "decision, and journal decisions as you go.")


def _session_bytes(session_id: str) -> int | None:
    """Size of a session's transcript, read as ea-bot (its home is not the
    owner's to stat). None when it cannot be read."""
    from preprocessor import session_registry as _sessions
    try:
        r = subprocess.run(["sudo", "-n", "-u", EA_BOT_USER, "stat", "-c", "%s",
                            str(_sessions.session_file(session_id))],
                           capture_output=True, text=True, timeout=10)
        return int(r.stdout.strip()) if r.returncode == 0 else None
    except Exception:
        return None


# One lock per room around the rotation check and the rotation: two new
# topics in the same room at once must not both rotate it, or the room
# row and its threads end up on two different sessions. The dispatch holds
# it around the rotation check, which takes it again, so it is reentrant.
_ROOM_ROTATE_LOCKS: dict[str, threading.RLock] = {}
_ROOM_ROTATE_LOCKS_GUARD = threading.Lock()


def _room_rotate_lock(channel: str) -> threading.RLock:
    with _ROOM_ROTATE_LOCKS_GUARD:
        return _ROOM_ROTATE_LOCKS.setdefault(channel, threading.RLock())


def _maybe_rotate_room_session(channel: str, thread_ts: str,
                               is_thread_reply: bool) -> str:
    """Start a project room's specialist on a fresh session when its
    transcript has passed `rooms.rotate_bytes`. A follow-up in a thread
    the session already served waits until twice that, as the resident's
    rotation does; a session mid-turn is never rotated. The room keeps
    its model and effort, and every thread bound to the old session moves
    to the new one. The check and the rotation hold the room's lock and
    read the room again inside it, so a topic that waited sees the
    session another topic just rotated to. Returns the new session id,
    or ''."""
    if channel == CHANNEL_ID:
        return ""
    room = _channel_scope(channel)
    if not room or room.get("kind") != "project" or not room.get("session_id"):
        return ""
    from preprocessor import ea_config as _ea_config
    from preprocessor import ea_channels as _ea_channels
    from preprocessor import session_registry as _sessions
    limit = _ea_config.get_room_rotate_bytes()
    if limit <= 0:
        return ""
    with _room_rotate_lock(channel):
        room = _channel_scope(channel)
        if not room or room.get("kind") != "project" or not room.get("session_id"):
            return ""
        old = room["session_id"]
        size = _session_bytes(old)
        if size is None or size < limit:
            return ""
        served_here = ((_sessions.describe(thread_ts) or {}).get("session_id") or "") == old
        if is_thread_reply and served_here and size < 2 * limit:
            log.info(f"room #{room.get('name')} rotation deferred: thread {thread_ts} "
                     f"is a follow-up in the live session ({size} bytes)")
            return ""
        # Hold the old session's lock through the repoint: a turn that
        # looked the session up and is about to take this lock cannot
        # slip in between a peek and the move.
        old_lock = _session_lock(old)
        if not old_lock.acquire(blocking=False):
            log.info(f"room #{room.get('name')} session {old[:8]}… is mid-turn; not rotating")
            return ""
        try:
            new = str(uuid.uuid4())
            if not _ea_channels.set_session(channel, new, model=room.get("model", ""),
                                            effort=room.get("effort", "")):
                return ""
            _CHANNEL_SCOPE_CACHE.pop(channel, None)
            moved = _sessions.repoint_session(old, new)
        finally:
            old_lock.release()
        log.info(f"room #{room.get('name')} session rotated {old[:8]}… -> {new[:8]}… "
                 f"({size} bytes, {moved} thread(s) moved)")
        _journal_room_rotation(room, old, new, size)
        return new


def _journal_room_rotation(room: dict, old: str, new: str, size: int) -> None:
    """The hand-over: one status line in the project's journal naming the
    sessions, so the new specialist (which reads the pack and journal
    first) and the owner can see where the room's memory moved. Written as
    the resident, which owns the project store. Never raises."""
    project = str(room.get("project") or "")
    if not project:
        return
    text = (f"Specialist session rotated {old[:8]} -> {new[:8]} at {size} bytes; "
            f"the new session starts from the project pack and this journal.")
    try:
        import subprocess as _sp
        _sp.run(["sudo", "-n", "-u", EA_BOT_USER, "python3",
                 str(EA_BOT_SCRIPT_DIR / "preprocessor" / "project_store.py"), "journal",
                 "--project", project, "--kind", "status", "--text", text],
                capture_output=True, text=True, timeout=20)
    except Exception as e:
        log.warning(f"room rotation journal line failed: {e}")
