"""Meeting transcripts from a watched folder, the bot's side
(docs/transcripts.md, The bot's hook).

The owner's pass (transcript_watch.py) finds a new meeting transcript in a
folder the owner named, copies that one file into the assistant's uploads
and stages what the bot posts. This part is the bot's hook into it:

  - transcripts_tick(), from the bot's minute sweep: one pass
    (transcript_watch.bot_tick) in a worker, so a slow or stuck folder (a
    network drive, a cloud folder's placeholders) never holds the sweep;
    a pass still running skips the next minute. With no folder named the
    pass returns at once and nothing is posted. Each staged card goes in
    the main conversation; an automatic import opens a conversation with
    its line and files each transcript there. A post the chat does not
    take is staged again for the next minute (transcript_watch.restage_post),
    as its file is never offered again;
  - transcripts_press(ev, which), from the Import and Skip handlers below,
    after they checked the owner and claimed the card: transcript_watch.act
    with the card's conversation, in a worker; the buttons give way to the
    press's status line, and a failure is said in the card's thread.

An Import files each transcript exactly as a dropped file is filed:
transcript_offer.hand_to_intake calls the file-drop part's filedrop_file,
loaded and bound in this process, with the card's conversation for the
receipt. Where that path is missing the press hands the files back as
uploads, and they get a turn in the card's thread with the upload lines a
chat upload carries.

New code, not a move (docs/dev/bot-split.md), but for the @app.action
handlers of Import and Skip at its end, moved here unchanged from the bot.
The bot calls transcripts_tick from its sweep and binds what this part
reads of its own objects.
"""
import json
import logging
import threading

import transcript_watch as _tw
from preprocessor import chat as _chat
from preprocessor.chatbot import app
from preprocessor.chatbot.cards import _post_card
from preprocessor.chatbot.turns import _active_lock, _active_threads
from preprocessor.chatbot.send import _verify_button_user
from preprocessor.chatbot.drafts import _replace_buttons_with_status
from preprocessor.chatbot.plugin_cards import _claim_plugin_card

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py when it imports this module (chatbot.bind):
# the bot's own objects, made once at its start and never replaced.
BOUND = ("CHANNEL_ID", "FRONTEND", "handle_message_async")
CHANNEL_ID = None
FRONTEND = None
handle_message_async = None

# The dispatch's user for an upload turn, as other automated turns name theirs.
TRANSCRIPTS_USER = "transcript-folder"
TRANSCRIPTS_BUSY = ":hourglass_flowing_sand: Importing…"
# Held while a pass runs: one pass at a time, and a minute that finds one
# still running starts none.
_TRANSCRIPTS_PASS = threading.Lock()


def transcripts_tick() -> bool:
    """The bot's minute step for watched transcript folders: start one pass
    in a worker unless the last one still runs. True when one started.
    Never raises."""
    if not _TRANSCRIPTS_PASS.acquire(blocking=False):
        return False
    try:
        threading.Thread(target=_transcripts_pass, name="transcript-pass", daemon=True).start()
    except Exception as e:
        _TRANSCRIPTS_PASS.release()
        log.warning(f"transcripts: the pass did not start: {e}")
        return False
    return True


def _transcripts_pass() -> None:
    try:
        for post in _tw.bot_tick():
            try:
                transcripts_post(post)
            except Exception as e:
                again = _tw.restage_post(post)
                log.warning(f"transcripts: a {post.get('kind')!r} post for batch "
                            f"{post.get('batch')!r} failed ({'tried again next minute' if again else 'given up'}): {e}")
    except Exception as e:
        log.warning(f"transcripts: the pass failed: {e}")
    finally:
        _TRANSCRIPTS_PASS.release()


def transcripts_card(post: dict) -> "_chat.ConfirmationCard":
    """The card for one staged batch (transcript_offer.card): Import and
    Skip, each valued with the batch and its offer ids only."""
    return _chat.ConfirmationCard(
        kind=str(post.get("card_kind") or "transcript"), title=str(post.get("title") or ""),
        fields=[_chat.CardField(str(label), str(value)) for label, value in post.get("fields") or []],
        lines=[str(line) for line in post.get("lines") or []],
        actions=[_chat.CardAction(a["id"], a["label"], a["value"], a.get("style", ""), a.get("word", ""))
                 for a in post.get("actions") or []],
        block_id=f"transcript_{post.get('batch')}", fallback_text=str(post.get("fallback") or ""))


def transcripts_post(post: dict) -> None:
    """Post what one pass staged: a card in the main conversation, or an
    automatic import's line as a new conversation with each transcript
    filed under it."""
    kind = post.get("kind")
    if kind == "card":
        ref = _post_card(CHANNEL_ID, transcripts_card(post))
        log.info(f"transcripts: card for batch {post.get('batch')} posted as {ref.id}")
    elif kind == "file":
        seed = FRONTEND.post(channel=CHANNEL_ID, text=str(post.get("text") or ""))
        thread = seed.thread_key or seed.id
        # The line is up: from here a failure is said under it, never posted again.
        try:
            res = _tw.act(post.get("value"), "import", channel=CHANNEL_ID, thread_ts=thread, how="auto")
        except Exception as e:
            log.warning(f"transcripts: batch {post.get('batch')} did not import: {e}")
            res = {"ok": False, "status": "", "upload": [],
                   "message": "The import did not finish. Ask me about this transcript here."}
        log.info(f"transcripts: batch {post.get('batch')} imported on its own: {res.get('status')}")
        _transcripts_after(CHANNEL_ID, thread, res)
    else:
        log.warning(f"transcripts: a staged post of kind {kind!r} is not one the bot posts")


def _transcripts_value(raw) -> dict:
    """A card button's value ({"batch", "offers"}), from a dict or its JSON."""
    if not isinstance(raw, dict):
        try:
            raw = json.loads(raw or "{}")
        except (ValueError, TypeError):
            raw = {}
    return raw if isinstance(raw, dict) else {}


def transcripts_press(ev, which: str) -> None:
    """Import or Skip on a transcript card. The bot's handler checked the
    owner and claimed the card; the press runs in a worker, as the filing
    reads each file as the resident."""
    card = ev.card
    if which == "import":
        _replace_buttons_with_status(card.channel, card.id, TRANSCRIPTS_BUSY)
    threading.Thread(target=_transcripts_act, args=(card, _transcripts_value(ev.value), which),
                     daemon=True).start()


def _transcripts_act(card, value: dict, which: str) -> None:
    thread = card.thread_key or card.id
    try:
        res = _tw.act(value, which, channel=card.channel, thread_ts=thread)
    except Exception as e:
        log.warning(f"transcripts: {which} on card {card.id} failed: {e}")
        res = {"ok": False, "status": f":x: That did not work: {_chat.card_text.inert(str(e), 160)}",
               "message": "", "upload": []}
    _replace_buttons_with_status(card.channel, card.id, res.get("status") or "")
    _transcripts_after(card.channel, thread, res)


def _transcripts_after(channel: str, thread: str, res: dict) -> None:
    """What follows a press or an automatic import in its conversation: the
    line that says what did not file, and a turn for files handed back as
    uploads."""
    if res.get("message"):
        FRONTEND.post(channel=channel, thread_ts=thread, text=f":warning: {res['message']}")
    if res.get("upload"):
        transcripts_upload_turn(channel, thread, res["upload"])


def transcripts_upload_turn(channel: str, thread: str, files: list) -> None:
    """A turn in the conversation for transcripts handed back as uploads,
    opened by one line, as the bot's other automated turns are."""
    n = len(files)
    seed = FRONTEND.post(channel=channel, thread_ts=thread,
                         text=f":page_facing_up: Reading {'the transcript' if n == 1 else f'{n} transcripts'} "
                              "for decisions and to-dos.")
    ts = seed.id  # the dedupe key is the turn's message id, as for every turn
    with _active_lock:
        if ts in _active_threads:
            return
        _active_threads.add(ts)
    threading.Thread(target=handle_message_async,
                     args=(channel, thread, ts, _tw.upload_turn_text(files), TRANSCRIPTS_USER, True),
                     daemon=True).start()


@app.action("transcript_import")
def on_transcript_import(ev: "_chat.ActionEvent"):
    if not _verify_button_user(ev) or not _claim_plugin_card(ev):
        return
    try:
        transcripts_press(ev, "import")
    except Exception as e:
        log.warning(f"transcript_import failed: {e}")


@app.action("transcript_skip")
def on_transcript_skip(ev: "_chat.ActionEvent"):
    if not _verify_button_user(ev) or not _claim_plugin_card(ev):
        return
    try:
        transcripts_press(ev, "skip")
    except Exception as e:
        log.warning(f"transcript_skip failed: {e}")
