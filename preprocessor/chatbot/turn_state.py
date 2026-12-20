"""The turn's state (TurnState): what a message turn's phases share with
its exception handlers and its `finally` in handle_message_async, which
stays in the bot, and the web chat's stop button for the turn.

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import logging
from preprocessor.chatbot.turns import TIMEOUT_SECONDS

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py when it imports this module (chatbot.bind):
# the bot's own objects, made once at its start and never replaced.
BOUND = ("_turn_control_web",)
_turn_control_web = None


class TurnState:
    """What a message turn's phases share with the turn's exception handlers
    and its `finally` (handle_message_async; docs/dev/bot-split.md, Part 5).
    The turn sets each value here where it reaches it, so a handler reads
    what the turn had done when it stopped."""

    def __init__(self, channel: str, msg_ts: str, timeout_s: "int | None"):
        self.channel, self.msg_ts = channel, msg_ts
        self.run_id = ""          # set when the mono lane registers a model dispatch
        self.turn_control_open = False
        self.heartbeat_stop = None
        self.stage_tok = ""       # the session's staging token, once the session is known
        self.keep_inflight = False  # a run a restart cut short stays registered for the next instance
        self.run_started = 0.0
        self.run_timeout = timeout_s or TIMEOUT_SECONDS
        self.journal_offset = None  # the draft journal's offset when the run began
        # How the turn ended, once it has ("done", "stopped", "timeout",
        # "error"; "" for a turn parked for the next instance or handed on),
        # and the drafts it made or revised: a Replies row's card reads its
        # outcome from them (_reply_turn_ended).
        self.turn_end, self.run_drafts = "", []
        # The staged cards the reply check claimed before its second pass; the
        # turn's claim posts them, or the end of the turn if it never got there.
        self.check_held: list = []
        # A turn that wrote nothing: its line gets the Try again button once posted.
        self.failed_ref = False
        self.hosted_notice = ""
        self.held_session_lock = None

    def set_turn_control(self, active: bool) -> None:
        """The web chat's stop button under the owner's message, shown while
        the run can be stopped."""
        if _turn_control_web is None or active == self.turn_control_open:
            return
        try:
            _turn_control_web.set_turn_control(self.channel, self.msg_ts, self.run_id, active)
            self.turn_control_open = active
        except Exception:
            log.warning("could not update the stop button for turn %s", self.run_id, exc_info=True)
