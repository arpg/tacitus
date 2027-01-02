"""The Teams message card (docs/ea/teams-chat.md): a turn stages
pending-teams-chat.json, the card shows the people Microsoft names in that
chat and the whole text, and only the owner's press sends it.
"""
import json
import logging
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from preprocessor import chat as _chat
from preprocessor.chatbot import app
from preprocessor.chatbot.drafts import _replace_buttons_with_status
from preprocessor.chatbot.event_cards import (
    _drop_button_payload, _staged_button_payload, _staged_button_value,
)
from preprocessor.chatbot.plugin_cards import _claim_plugin_card
from preprocessor.chatbot.send import (
    _card_value, _reject_if_stale_confirmation, _verify_button_user,
)
from preprocessor.chatbot.send_cards import _deliver_confirmation

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py (chatbot.bind): the bot's own objects.
BOUND = ("FRONTEND", "SCRIPT_DIR")
FRONTEND = None
SCRIPT_DIR = None


def _teams_json(*args: str) -> dict:
    """One graph_actions.py verb as the owner, its JSON answer."""
    r = subprocess.run([sys.executable, str(SCRIPT_DIR / "preprocessor" / "graph_actions.py"), *args],
                       capture_output=True, text=True, timeout=60, cwd=str(SCRIPT_DIR))
    if not r.stdout.strip():
        raise RuntimeError((r.stderr or "no output").strip()[-200:])
    data = json.loads(r.stdout)
    return data if isinstance(data, dict) else {}


def _teams_send_chat(item: dict, *extra: str) -> dict:
    """send-chat for a staged item: --check before the card, or the send.
    The text goes in the owner's own temp file (mode 0600)."""
    with tempfile.NamedTemporaryFile("w", suffix=".txt", encoding="utf-8", delete=False) as f:
        f.write(item["body"])
    try:
        to = ["--chat-id", item["chat_id"]] if item.get("chat_id") else ["--email", item["email"]]
        return _teams_json("send-chat", *to, "--body-file", f.name, *extra)
    finally:
        Path(f.name).unlink(missing_ok=True)


def _post_teams_card(channel: str, thread_ts: str | None, act: dict) -> None:
    item = {k: str(act.get(k) or "").strip() for k in ("chat_id", "email", "body")}
    why = ""
    if not item["body"]:
        why = "the staged file has no message text"
    elif bool(item["chat_id"]) == bool(item["email"]):
        why = "the staged file must name one chat or one address"
    checked = {}
    if not why:
        try:
            checked = _teams_send_chat(item, "--check")
        except Exception as e:
            log.error(f"teams card: the check failed: {e}")
            checked = {"error": "the chat could not be read"}
        if checked.get("status") != "ok":
            why = str(checked.get("error") or "the chat could not be read")[:300]
    if why:
        FRONTEND.post(channel=channel, thread_ts=thread_ts,
                      text=f":warning: I posted no Send button for the Teams message: {why}.")
        return
    base = {"thread_ts": thread_ts or "", "ea_channel": channel}
    value = json.loads(_staged_button_value(base, {**item, "subject_id": checked["subject_id"]}))
    title = "Send Teams message"
    card = _chat.ConfirmationCard(
        kind="teams_chat", title=title,
        lines=["To: " + ", ".join(checked["people"]), "", *item["body"].splitlines()],
        actions=[_chat.CardAction("approve_teams_chat", ":speech_balloon: Send", value, "primary", "send"),
                 _chat.CardAction("cancel_teams_chat", "Cancel", value, "danger", "cancel")],
        block_id=f"confirm_teams_chat_{checked['subject_id'][-16:]}_{thread_ts}",
        fallback_text=title, thread_ts=thread_ts or "", ea_channel=channel)
    _deliver_confirmation(channel, thread_ts, card, "The Send button for this Teams message", "teams_chat")


def _run_teams_send(ev: "_chat.ActionEvent", item: dict) -> None:
    try:
        token = _teams_json("request-confirm", "--action", "chat", "--message-id", item["subject_id"],
                            "--description", "Teams message, Send pressed").get("token")
        if not token:
            raise RuntimeError("no approval token was made")
        res = _teams_send_chat(item, f"--confirm-token={token}")
        sent = res.get("status") == "sent"
        text = (":white_check_mark: Teams message sent." if sent
                else f":x: {res.get('error') or 'The Teams message was not sent.'}")
        if not sent:
            log.error(f"teams card: not sent: {res.get('error')}")
    except Exception as e:
        log.exception("teams card: the send failed")
        text = (f":warning: The send stopped ({type(e).__name__}), and I cannot tell if the message "
                "went out. Look in Teams before you send it again.")
    _replace_buttons_with_status(ev.card.channel, ev.card.id, text)


@app.action("approve_teams_chat")
def handle_approve_teams_chat(ev: "_chat.ActionEvent"):
    if not _verify_button_user(ev) or _reject_if_stale_confirmation(ev, "Teams message"):
        return
    if not _claim_plugin_card(ev):   # one press per card
        return
    item = _staged_button_payload(_card_value(ev))
    if not item or not item.get("body") or not item.get("subject_id"):
        _replace_buttons_with_status(ev.card.channel, ev.card.id,
                                     ":x: I no longer have this message, so nothing was sent. "
                                     "Ask me to prepare it again.")
        return
    _replace_buttons_with_status(ev.card.channel, ev.card.id, ":hourglass_flowing_sand: Sending...")
    threading.Thread(target=_run_teams_send, args=(ev, item), daemon=True).start()


@app.action("cancel_teams_chat")
def handle_cancel_teams_chat(ev: "_chat.ActionEvent"):
    if not _verify_button_user(ev) or not _claim_plugin_card(ev):
        return
    _drop_button_payload(_card_value(ev).get("payload_ref") or "")
    _replace_buttons_with_status(ev.card.channel, ev.card.id, ":no_entry_sign: Cancelled. Nothing was sent.")
