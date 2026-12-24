"""The catch-up: messages that arrived while no listener was running are
walked, and only the owner's are dispatched; and the check that refuses to
start in a public channel.

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import logging
import sys
import threading
import time
from preprocessor.chatbot.turns import _active_lock, _active_threads, _note_owner_sent

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py when it imports this module (chatbot.bind):
# the bot's own objects, made once at its start and never replaced.
BOUND = (
    "BOT_USER_ID_CELL", "CHANNEL_ID", "CHANNEL_NAME", "FRONTEND", "OWNER_USER_ID",
    "_turn_control_web", "handle_message_async",
)
BOT_USER_ID_CELL = None
CHANNEL_ID = None
CHANNEL_NAME = None
FRONTEND = None
OWNER_USER_ID = None
_turn_control_web = None
handle_message_async = None


# ---------------------------------------------------------------------------
# Catch-up: messages that arrived while no listener was running
# ---------------------------------------------------------------------------
def _catchup_spawn(ts, thread_ts, msg, user, is_reply):
    with _active_lock:
        if ts in _active_threads:
            return
        _active_threads.add(ts)
    _note_owner_sent(ts)  # the walk hands in only the owner's messages
    log.info(f"restart catch-up: dispatching {ts}")
    threading.Thread(
        target=handle_message_async,
        args=(CHANNEL_ID, thread_ts, ts, msg, user, is_reply),
        daemon=True).start()


def _is_owner_message(m) -> bool:
    """A message the owner typed: its user id is the owner's, and it is not
    the bot's own. Checked by id; the bot flag and the sender's address
    prove nothing."""
    uid = str(getattr(m, "user_id", "") or "")
    return (bool(OWNER_USER_ID) and uid == str(OWNER_USER_ID)
            and uid != str(BOT_USER_ID_CELL[0] or "") and not getattr(m, "is_self", False))


def _catchup_walk(hist: list, cancelled: set[str] | None = None) -> None:
    """Dispatch the owner's messages in `hist` (the main channel's recent
    history, oldest first) whose thread has no bot reply. Walks newest
    first. The bot's own posts are never dispatched: they are replies, and
    a reply is text an email could have steered. _active_threads dedupe
    still applies, so this cannot double-run anything the live handler
    already picked up."""
    def was_cancelled(msg_id: str) -> bool:
        return (msg_id in (cancelled or ()) or
                bool(_turn_control_web and _turn_control_web.turn_was_cancelled(CHANNEL_ID, msg_id)))

    if hist:
        newest = hist[-1]
        log.info(f"restart catch-up: scanning {len(hist)} recent messages; newest "
                 f"{newest.msg_id} self={newest.is_self} bot={newest.is_bot} "
                 f"replies={newest.reply_count}")
    else:
        log.info("restart catch-up: no recent messages to scan")
    for m in reversed(hist):
        text = m.text
        ts = m.msg_id
        is_user = _is_owner_message(m)

        if m.reply_count > 0:
            # A thread exists. Two recoverable shapes: every reply
            # is an error (the ask died), or the LAST word is the
            # user's (their follow-up died mid-dispatch).
            reps = FRONTEND.thread_replies(CHANNEL_ID, ts, 20)[1:]
            real = [r for r in reps if not r.text.startswith("Error:")]
            if real and (_is_owner_message(real[-1])
                         and not was_cancelled(real[-1].msg_id)
                         and time.time() - real[-1].posted_at > 90):
                _catchup_spawn(real[-1].msg_id, ts,
                               real[-1].text,
                               real[-1].user_id, True)
                continue
            else:
                continue
        elif not is_user:
            continue

        if not was_cancelled(ts):
            _catchup_spawn(ts, ts, text, m.user_id, False)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def _validate_channel_privacy():
    """Refuse to start if the EA channel is public (multi-user security risk).
    The web chat's rooms are all private, so it has nothing to check."""
    if getattr(FRONTEND, "name", "") == "web":
        return
    try:
        info = FRONTEND.channel_info(CHANNEL_ID)
        if not info.exists:
            log.warning("Could not validate channel privacy: channel_not_found -- proceeding anyway")
            return
        # is_private is False only for a public channel
        if not info.is_private:
            log.critical(
                f"EA channel #{CHANNEL_NAME} ({CHANNEL_ID}) is PUBLIC. "
                "The EA bot must run in a PRIVATE channel to protect sensitive data. "
                "Convert it to private or create a new private channel."
            )
            sys.exit(1)
        if not info.is_member:
            log.critical(
                f"Bot is not a member of #{CHANNEL_NAME} ({CHANNEL_ID}). "
                "Invite the bot to the channel first."
            )
            sys.exit(1)
        log.info(f"Channel validated: #{CHANNEL_NAME} (private, bot is member)")
    except Exception as e:
        log.warning(f"Could not validate channel privacy: {e} -- proceeding anyway")
