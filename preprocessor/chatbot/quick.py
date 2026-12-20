"""Quick answers (quick_answers.py): a "done", "cancel", "send it" or "try
again" that is the whole message, in a conversation that gives it one
meaning, answered in code with no model, with the record of each answer
and the note the session reads later; and the Try again button on a
failed turn's line.

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import logging
import threading
import time
import uuid
from preprocessor import chat as _chat, quick_answers as _quick
from preprocessor.chatbot import app
from preprocessor.chatbot.turns import _TURN_WORDS, _active_lock, _active_threads
from preprocessor.chatbot.claude_run import _turn_cancel
from preprocessor.chatbot.cards import _post_card
from preprocessor.chatbot.send import _verify_button_user
from preprocessor.chatbot.drafts import _replace_buttons_with_status

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py once it has made the last of them, before any
# code of this module runs (chatbot.bind): the bot's own objects, never
# replaced after that.
BOUND = ("FRONTEND", "OWNER_USER_ID", "_CARDS", "_PS", "_thread_busy", "handle_message_async")
FRONTEND = None
OWNER_USER_ID = None
_CARDS = None
_PS = None
_thread_busy = None
handle_message_async = None


# ---------------------------------------------------------------------------
# Quick answers (preprocessor/quick_answers.py)
# ---------------------------------------------------------------------------
# A message that is one of a few fixed phrases, in a conversation that gives
# it one meaning, is answered in code before any model turn starts: "done"
# closes the conversation's one open item as its Done button does, "cancel"
# presses its one card's Cancel, "send it" points at the card that waits for
# the owner's tap and presses nothing, "try again" runs the message whose
# turn failed once more. Anything else runs the model turn as before.

def _quick_failures() -> "_quick.Failures":
    """The turns that ended in a failure the bot posted, one per
    conversation, for a typed "try again" (quick_answers.Failures). The file
    holds the text a retry runs as the owner's message, so it lives in the
    owner-private dir alone: no copy is ever taken from the resident's space
    (_private_state would take one)."""
    return _quick.Failures(_chat.private_dir() / "failed-turns.json")


# One quick answer at a time in each conversation, and one for the same
# words sent twice (quick_answers.Gate).
_QUICK_GATE = _quick.Gate()


def _quick_on() -> bool:
    """The quick answers run: the web chat alone, and the web block's
    `quick_answers` not off (ea_config.quick_answers_on)."""
    try:
        from preprocessor import ea_config as _ea_config
        return _ea_config.quick_answers_on(_ea_config.get_chat())
    except Exception:
        return False


def _quick_item_name(lid: str) -> str:
    """An item's name in a conversation that hosted turns read: its ledger
    description, or keep_gate's fixed words for an item kept from hosted
    models."""
    try:
        from preprocessor import keep_gate as _kg
        from preprocessor import web_thread_state as _wts
        rows = _wts._entries([lid])
        if not rows:
            return "the item"
        level = _kg.levels(rows[:1]).get(str(rows[0].get("id") or ""), "local")
        if _kg.kept(level):
            return _kg.KEPT_NAME
        return " ".join(str(rows[0].get("description") or "the item").split())[:_quick.ITEM_CHARS]
    except Exception as e:
        log.warning(f"quick answer: the item {lid} has no name: {e}")
        return "the item"


def _quick_hooks() -> "_quick.Hooks":
    """The quick answers' reads and writes, as the bot's own functions."""
    from preprocessor import web_thread_state as _wts
    states = getattr(FRONTEND, "thread_states", None)

    def context(channel: str, key: str):
        got = states.contexts([(channel, key)]) if states is not None else []
        return got[0] if got else None

    def post_card(channel: str, key: str, title: str, actions: list):
        card = _chat.ConfirmationCard(
            kind="closed", title=title,
            actions=[_chat.CardAction(aid, label, value, "", "reopen") for aid, label, value in actions],
            block_id=f"quick_{uuid.uuid4().hex[:12]}", fallback_text=title,
            no_default=True, undo=True)
        return _post_card(channel, card, thread_ts=key)

    def press(ev) -> bool:
        # Only a Cancel: a quick answer never presses Send, Create or any
        # other button, whatever reaches here.
        if ev.action_id not in _quick.CANCEL_ACTIONS:
            return False
        return bool(app.dispatch_action(ev))

    def link(channel: str, msg_id: str) -> str:
        try:
            return FRONTEND.permalink(channel, msg_id) or ""
        except Exception:
            return ""

    return _quick.Hooks(
        store=FRONTEND.store, context=context,
        plan=lambda ctx, now: _wts.writeback_plan(ctx, "done", now=now),
        write_back=_wts.run_writeback, item_name=_quick_item_name,
        post=lambda channel, key, text: FRONTEND.post(channel=channel, thread_ts=key, text=text,
                                                      unfurl=False),
        post_card=post_card, press=press, link=link, failures=_quick_failures(),
        owner_id=str(OWNER_USER_ID or ""), card_place=_PS["card_place"])


def _quick_answer(channel: str, thread_ts: str, msg_ts: str, user_msg: str, *,
                  is_thread_reply: bool, side: str = ""):
    """The quick answer to the owner's message, or None when the step does
    not look at it: the step is off, the message is no reply in a
    conversation, not words he typed (a tap's text, a pasted block, a file
    with it, a hand-off ask), not one of the phrases, or a turn runs in the
    conversation, or it runs in a side session (`side`). An answer with no
    outcome did nothing either; the model turn runs on the message as it is.
    A "repeat" is the same words just answered here: nothing more is done."""
    if not is_thread_reply or side or not _quick_on():
        return None
    asked = _TURN_WORDS.get(str(msg_ts or "")) or {}
    words = " ".join(str(asked.get("words") or "").split())
    if asked.get("kind") != "typed" or asked.get("handoff") or not words:
        return None
    if " ".join(_turn_cancel.own_words(user_msg).split()) != words:
        return None
    action = _quick.match(words)
    if not action or _thread_busy(channel, thread_ts):
        return None
    store = getattr(FRONTEND, "store", None)
    if store is None or store.thread_of(channel, thread_ts) != thread_ts:
        return None
    got = _QUICK_GATE.once(action, channel, thread_ts, words, lambda: _quick.QuickAnswers(
        _quick_hooks()).answer(action, channel, thread_ts, msg_ts, words))
    log.info(f"quick answer {action} in {thread_ts}: {got.outcome or 'passed'} ({got.why})")
    return got


def _quick_record(got, words: str, channel: str, thread_ts: str, started: float) -> None:
    """The quick answer in the dispatch log, where each turn's time is
    recorded: its action, what it did and the time to the answer."""
    try:
        from preprocessor import dispatch_log as _dl
        ok = (got.extra or {}).get("ok", True)
        outcome = ("passed" if not got.outcome else got.outcome if got.outcome in ("retry", "repeat")
                   else "answered" if ok else "failed")
        _dl.log_quick(words, got.action, outcome, duration_ms=int((time.monotonic() - started) * 1000),
                      ledger_id=got.ledger_id, channel=channel, thread=thread_ts)
    except Exception as e:
        log.debug(f"Dispatch log (quick) failed: {e}")


def _quick_corrected(channel: str, thread_ts: str) -> None:
    """The owner corrected the conversation's last quick answer: its row in
    the dispatch log says so."""
    try:
        from preprocessor import dispatch_log as _dl
        if _dl.mark_quick_corrected(channel, thread_ts):
            log.info(f"quick answer in {thread_ts} was followed by a correction")
    except Exception as e:
        log.debug(f"Dispatch log (quick correction) failed: {e}")


def _quick_failed(channel: str, thread_ts: str, msg_ts: str, user_msg: str, kind: str, *,
                  side: str = "") -> None:
    """Record that this turn ended in a failure the bot posted, so his
    "try again" runs the message once more (quick_answers.Failures). A side
    session's (`side`) or a hand-off's turn is left out: those start
    elsewhere."""
    asked = _TURN_WORDS.get(str(msg_ts or "")) or {}
    if side or asked.get("handoff") or not _retry_on():
        return
    try:
        _quick_failures().note(channel, thread_ts, msg_ts, user_msg, kind=kind)
    except Exception as e:
        log.warning(f"the failed turn {msg_ts} was not recorded for a retry: {e}")


def _retry_on() -> bool:
    """Failed turns are recorded for a retry (a typed "try again" or the
    Retry button): the web chat runs alone (ea_config.web_alone), whether
    or not the quick answers are on."""
    try:
        from preprocessor import ea_config as _ea_config
        return _ea_config.web_alone(_ea_config.get_chat())
    except Exception:
        return False


# The Retry button on a failure line (_retry_button, handle_retry_turn).
RETRY_ACTION = "retry_turn"
RETRY_SAID = ":repeat: Trying your message again."


def _failed_line(channel: str, thread_ts: str, msg_ts: str, user_msg: str, kind: str,
                 text: str, *, side: str = "") -> None:
    """Post the line that says this turn failed, record the failure for a
    retry (_quick_failed), and put the Try again button on the line."""
    ref = FRONTEND.post(channel=channel, thread_ts=thread_ts, text=text)
    _quick_failed(channel, thread_ts, msg_ts, user_msg, kind, side=side)
    _retry_button(channel, thread_ts, msg_ts, ref, text)


def _retry_button(channel: str, thread_ts: str, msg_ts: str, ref, text: str) -> bool:
    """Draw the failure line `ref` again as a note with a Try again button,
    when the record holds this message's failure (a turn the owner can run
    again: the web chat alone, no side session, no hand-off) and the line
    is not in Action requests. The note waits on nobody (`undo`): it is no
    request, and the line's own push stands. True when it was drawn."""
    try:
        rec = _quick_failures().find(channel, thread_ts)
        if (not ref or not rec or str(rec.get("msg_id")) != str(msg_ts)
                or FRONTEND.is_dm(channel)):
            return False
        card = _chat.ConfirmationCard(
            kind="retry", title=text, fallback_text=text,
            actions=[_chat.CardAction(RETRY_ACTION, ":repeat: Try again", {"msg_id": str(msg_ts)},
                                      "primary", "retry")],
            block_id=f"retry_{uuid.uuid4().hex[:12]}", no_default=True, undo=True)
        if not FRONTEND.update_card(ref, card):
            return False
        if not FRONTEND.supports("registers_cards"):
            _CARDS.add(ref, card, code=None)
        return True
    except Exception as e:
        log.warning(f"the failure line in {thread_ts} has no Try again button: {e}")
        return False


@app.action(RETRY_ACTION)
def handle_retry_turn(ev: "_chat.ActionEvent"):
    """Try again on a failure line: the owner's message whose turn failed runs
    again through the normal path, once. The record is taken
    (Failures.take), so a second tap, or a typed "try again" after the tap,
    runs nothing; the button gives way to a line that says so."""
    if not _verify_button_user(ev):
        return
    v = ev.value if isinstance(ev.value, dict) else {}
    # `ts`: the failed message's own id, the key the dedupe guard takes.
    channel, thread_ts, ts = ev.card.channel, ev.card.thread_key, str(v.get("msg_id") or "")
    row = (getattr(FRONTEND, "store", None) and FRONTEND.store.message(channel, ev.card.id)) or {}
    said = str(row.get("text") or "").strip()
    rec = _quick_failures().take(channel, thread_ts, ts) if ts else None
    with _active_lock:
        running = rec is not None and ts in _active_threads
        if rec is not None and not running:
            _active_threads.add(ts)
    line = RETRY_SAID if rec is not None and not running else \
        ":information_source: That message already ran again."
    _replace_buttons_with_status(channel, ev.card.id, f"{said}\n{line}" if said else line)
    if rec is None or running:
        return
    try:
        FRONTEND.unreact(channel, ts, "x")
    except Exception:
        pass
    log.info(f"retry tapped in {thread_ts}: message {ts} runs again ({rec.get('kind')})")
    # A reply in the conversation, which holds the failure line now, as a
    # typed "try again" runs it.
    threading.Thread(target=handle_message_async,
                     args=(channel, thread_ts, ts, str(rec.get("user_msg") or ""),
                           ev.user_id, True), daemon=True).start()
