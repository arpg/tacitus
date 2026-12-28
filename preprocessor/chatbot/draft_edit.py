"""The draft edit and quoted-thread handlers: the quoted thread shown and
hidden on a Send card, the owner's edit of a draft in the card and its
modal, and Handled, which deletes the draft and settles its rows.

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import json
import logging
import os
import threading
import time
from pathlib import Path
from preprocessor.chatbot import app
from preprocessor.chatbot.cards import _card_ref, _card_summary, _mail_client_name
from preprocessor.chatbot.replies import (
    _draft_home, _item_conversation, _keep_item_conversation, _replaced_card_line,
    _reply_draft_account, _reply_scheduled,
)
from preprocessor.chatbot.send import _card_value, _verify_button_user
from preprocessor.chatbot.close_cards import _one_list
from preprocessor.chatbot.drafts import (
    DRAFT_BEING_DELETED, DRAFT_NOT_THERE, _claim_draft_for_delete, _close_ledger_for_draft,
    _draft_confirmation_state, _handled_failed, _load_draft_confirms, _mark_draft_confirmation,
    _move_draft_row, _replace_buttons_with_status, _send_error_is_missing,
    _set_draft_fingerprint, _wait_for_delete, _with_closed,
)

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py once it has made the last of them, before any
# code of this module runs (chatbot.bind): the bot's own objects, never
# replaced after that.
BOUND = (
    "CHANNEL_ID", "FRONTEND", "SCRIPT_DIR", "_GMAIL_ACCOUNT", "_build_send_confirmation",
    "_cards_in_thread", "_delivery_channel", "_fetch_draft_body", "_plain_error",
    "_post_send_confirmation", "_private_tmp", "_view_from_owner",
)
CHANNEL_ID = None
FRONTEND = None
SCRIPT_DIR = None
_GMAIL_ACCOUNT = None
_build_send_confirmation = None
_cards_in_thread = None
_delivery_channel = None
_fetch_draft_body = None
_plain_error = None
_post_send_confirmation = None
_private_tmp = None
_view_from_owner = None


def _toggle_quoted(ev: "_chat.ActionEvent", show: bool):
    """Open or fold a draft card's quoted thread in place (the Slack card
    shows only its length). A fresh read, so it is the draft's text now;
    when the card cannot be updated the thread is posted under it."""
    if not _verify_button_user(ev):
        return
    value = _card_value(ev)
    if not value.get("draft_id"):
        return
    draft = _fetch_draft_body(value["draft_id"], value.get("email_system", "outlook"),
                              value.get("gmail_email", ""))
    if "error" in draft:
        FRONTEND.post(channel=ev.card.channel, thread_ts=ev.card.id,
                      text=f":warning: Could not load the draft: {draft['error']}")
        return
    from preprocessor.chat import slack_frontend as _sf
    quoted = draft.get("quoted") or ""
    message = (ev.raw or {}).get("message") or {}
    blocks = _sf.toggle_quoted_blocks(message.get("blocks") or [], quoted, show)
    if blocks is not None and (quoted or not show):
        try:
            FRONTEND.client.chat_update(channel=ev.card.channel, ts=ev.card.id,
                                        text=message.get("text") or "Confirm send",
                                        blocks=blocks)
            return
        except Exception as e:
            log.warning(f"quoted thread toggle failed, posting it instead: {e}")
    if show:
        FRONTEND.post(channel=ev.card.channel, thread_ts=ev.card.id, unfurl=False,
                      text=_sf.quoted_thread_text(quoted) if quoted
                      else "This draft has no quoted thread now.")


@app.action("show_quoted")
def handle_show_quoted(ev: "_chat.ActionEvent"):
    _toggle_quoted(ev, True)


@app.action("hide_quoted")
def handle_hide_quoted(ev: "_chat.ActionEvent"):
    _toggle_quoted(ev, False)


@app.action("edit_draft")
def handle_edit_draft(ev: "_chat.ActionEvent"):
    """Open the draft body in a modal; Save writes it back with update-draft
    and refreshes the Send block, so the reviewed text is the sent text."""
    if not _verify_button_user(ev):
        return
    if not FRONTEND.supports("modals"):
        # Ask in the conversation that asked for the draft, so the reply
        # lands where its context is. The card sits at the top of the
        # owner's DM in a thread of its own; that conversation is the one
        # its value names (the web chat's store names its channel). The
        # owner tapped Edit on the card, so the card also answers: a line
        # under it points at that conversation, or the tap looks like it
        # did nothing.
        value = _card_value(ev)
        key = str(value.get("thread_ts") or "")
        subject = ""
        if value.get("draft_id"):
            try:
                subject = str(_fetch_draft_body(value["draft_id"], *_draft_account(value))
                              .get("subject") or "").strip()
            except Exception as e:
                log.debug(f"edit tap: draft subject unread: {e}")
        about = f" to *{subject}*" if subject else ""
        one = _one_list()
        # One list: the revised draft replaces this card in place
        # (_reconfirm_updated_drafts), so nothing new is promised.
        question = (f":pencil2: What should I change in the draft{about}? Tell me here and I "
                    + ("will revise it on its Send card." if one else
                       "will revise it and post a new Send card.")
                    + " You can also edit it in your mail client.")
        asked = None
        # A DM that takes button presses only (the web chat's Action
        # requests) has no place to type the change: a draft whose
        # conversation is there, or that has none, is asked about in a new
        # conversation in the EA channel; with one list, in its item's one
        # conversation (the one Ask on its Home item opens), kept for it.
        taps_only = getattr(FRONTEND, "dm_takes_text", True) is False
        if key:
            channel = _delivery_channel(key)
            if not (taps_only and FRONTEND.is_dm(channel)):
                try:
                    asked = FRONTEND.post(channel=channel, thread_ts=key, text=question)
                except Exception as e:
                    log.warning(f"edit tap: the conversation of the draft refused the question: {e}")
        conv = str(value.get("conversation_id") or "")
        if asked is None and taps_only and one and conv:
            # a new one in Ask Tacitus, never a room: the question names the
            # draft's subject, and a kept thread's never goes to a room
            channel, thread = _item_conversation(conv, room=False)
            try:
                asked = FRONTEND.post(channel=channel, thread_ts=thread or None, text=question)
                if not thread:
                    _keep_item_conversation(conv, channel, getattr(asked, "id", ""))
            except Exception as e:
                log.warning(f"edit tap: the item's conversation refused the question: {e}")
                asked = None
        if asked is None and taps_only:
            channel = CHANNEL_ID
            try:
                asked = FRONTEND.post(channel=channel, thread_ts=None, text=question)
            except Exception as e:
                log.warning(f"edit tap: the EA channel refused the question: {e}")
        if asked is None:
            # A draft from no conversation (a cron run), or one whose
            # conversation is gone, is asked about under its card, where the
            # card's own text gives the next turn its context.
            FRONTEND.post(channel=ev.card.channel, thread_ts=ev.card.id, text=question)
            return
        if _cards_in_thread() and ev.card.channel == channel and not FRONTEND.is_dm(channel):
            # The card lives in that conversation (_card_home): the question
            # is under it already, and a pointer would point at itself.
            return
        link = ""
        try:
            link = FRONTEND.permalink(channel, asked.id)
        except Exception as e:
            log.debug(f"edit pointer permalink failed: {e}")
        where = f"<{link}|in the conversation>" if link else "in the conversation"
        FRONTEND.post(channel=ev.card.channel, thread_ts=ev.card.id,
                      text=f":pencil2: Tell me the change {where}. "
                           + ("The revised draft shows on this card." if one else
                              "This card stays live until the revised draft gets its new card."),
                      unfurl=False)
        return
    value = _card_value(ev)
    if "draft_id" not in value:
        return
    dm_channel, message_ts = ev.card.channel, ev.card.id
    draft = _fetch_draft_body(value["draft_id"], *_draft_account(value))
    if "error" in draft:
        FRONTEND.post(channel=dm_channel, thread_ts=message_ts,
                      text=f":warning: Could not load the draft: {draft['error']}")
        return
    from preprocessor import house_style as _house_style
    # Without the owner's signature, which Save adds back; with none set,
    # the text as it is.
    body_text = _house_style.editable_text(draft.get("body", "") or "")
    if len(body_text) > 2900:
        FRONTEND.post(channel=dm_channel, thread_ts=message_ts,
                      text="This draft is too long to edit here. Reply in the conversation with the change.")
        return
    meta = dict(value, dm_channel=dm_channel, message_ts=message_ts)
    view = {
        "type": "modal", "callback_id": "edit_draft_modal",
        "private_metadata": json.dumps(meta),
        "title": {"type": "plain_text", "text": "Edit draft"},
        "submit": {"type": "plain_text", "text": "Save"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "blocks": [
            {"type": "context", "elements": [{"type": "mrkdwn",
             "text": f"*To:* {draft.get('to', '')}  *Subject:* {draft.get('subject', '')}"}]},
            {"type": "input", "block_id": "body_block",
             "label": {"type": "plain_text", "text": "Body"},
             "element": {"type": "plain_text_input", "action_id": "body",
                         "multiline": True, "initial_value": body_text}},
        ],
    }
    try:
        FRONTEND.open_modal(ev.trigger_id, view)
    except Exception as e:
        log.warning(f"edit modal failed: {e}")


@app.view("edit_draft_modal")
def handle_edit_draft_submit(ev: "_chat.ViewEvent"):
    if not _view_from_owner(ev, "an edit to a draft"):
        return
    try:
        meta = json.loads(ev.private_metadata or "{}")
        new_body = ev.values["body_block"]["body"]["value"] or ""
    except (KeyError, TypeError, json.JSONDecodeError) as e:
        log.warning(f"edit modal submit unreadable: {e}")
        return
    threading.Thread(target=_apply_draft_edit, args=(meta, new_body), daemon=True).start()


def _draft_account(value: dict) -> tuple[str, str]:
    """(email_system, gmail account) of a Send card's value."""
    return _reply_draft_account(value.get("draft_id") or "", value)


def _apply_draft_edit(meta: dict, new_body: str) -> None:
    import subprocess as sp
    import tempfile
    draft_id = meta.get("draft_id", "")
    dm_channel = meta.get("dm_channel", "")
    message_ts = meta.get("message_ts", "")
    ea_channel = meta.get("ea_channel") or CHANNEL_ID
    thread_ts = meta.get("thread_ts") or ""
    body_file = None
    try:
        # Only the owner's own update-draft reads it: the private dir.
        fd, tmp_name = tempfile.mkstemp(dir=str(_private_tmp()),
                                        prefix="reply-body-edit-", suffix=".txt")
        body_file = Path(tmp_name)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(new_body.strip() + "\n")
        system, acct = _draft_account(meta)
        if system == "gmail":
            cmd = ["python3", str(SCRIPT_DIR / "preprocessor" / "mail_actions.py"),
                   "update-draft", "--provider", "gmail", "--account", acct,
                   "--draft-id", draft_id, "--body-file", str(body_file)]
        else:
            cmd = ["python3", str(SCRIPT_DIR / "preprocessor" / "graph_actions.py"),
                   "update-draft", "--message-id", draft_id, "--body", "x",
                   "--body-file", str(body_file)]
        # The text is the owner's own: update-draft keeps the assistant's
        # draft as the before text and records his edit owner-side
        # (draft_capture.OWNER_EDIT_ENV), never in the resident's space.
        from preprocessor import draft_capture as _dc
        r = sp.run(cmd, capture_output=True, text=True, timeout=40, cwd=str(SCRIPT_DIR),
                   env={**os.environ, _dc.OWNER_EDIT_ENV: "1"})
        data = json.loads(r.stdout or "{}")
        if data.get("error") or r.returncode != 0:
            raise RuntimeError(data.get("error") or (r.stderr or "")[-200:])
        # The draft's live card shows the new text, not the card the window
        # was opened from: a revision in chat may have retired that one and
        # posted another since, and redrawing it would bring its buttons
        # back. The registry names the live card; one past the click window
        # counts as retired (_draft_confirmation_state), since its buttons
        # refuse. A finished draft (sent, or marked sent) gets no card, nor
        # one a send has claimed: that send re-cards a draft that changed.
        state = _draft_confirmation_state(draft_id)
        live = _load_draft_confirms().get(draft_id) or {}
        note = ":pencil2: Draft revised in chat; the Send block shows the new text."
        if state == "live" and live.get("channel") and live.get("message_ts"):
            # Drawn for the conversation the live card answers to, which a
            # revision asked for elsewhere may have moved.
            card, err = _build_send_confirmation(live.get("ea_channel") or ea_channel,
                                                 live.get("thread_ts", thread_ts), draft_id,
                                                 system, acct)
            if card is None:
                log.warning(f"Send card of ...{draft_id[-12:]} not redrawn after the edit: {err}")
                note = (":warning: The edit is saved, but its Send card was not redrawn: "
                        f"{_plain_error(err, _mail_client_name(system))}. Ask me to try again.")
            else:
                FRONTEND.update_card(_card_ref(live["channel"], live["message_ts"]), card)
                _set_draft_fingerprint(draft_id, live["message_ts"],
                                       getattr(card, "content_fingerprint", "") or "",
                                       _card_summary(card), edited_in_card=True)
        elif state in ("consumed", "sending", "deleting"):
            note = (":pencil2: The edit is saved in your Drafts. This draft was already sent "
                    "or marked sent, so it gets no new Send card." if state == "consumed" else
                    f":pencil2: No reply needed was pressed. {DRAFT_BEING_DELETED}" if state == "deleting" else
                    ":pencil2: The edit is saved. A send of this draft had already started; "
                    "its card says how it went.")
        else:
            where = _post_send_confirmation(ea_channel, thread_ts, draft_id,
                                            email_system=system, gmail_email=acct,
                                            edited_in_card=True)
            if not where:
                note = ""   # the post said why there is no card
            elif live.get("status") == "live" and live.get("channel") and live.get("message_ts") \
                    and (live["channel"], live["message_ts"]) != tuple(where):
                # A card past its window still shows its buttons: point it
                # at the new one.
                try:
                    _replace_buttons_with_status(live["channel"], live["message_ts"],
                                                 _replaced_card_line(":pencil2: Revised.", where))
                except Exception as e:
                    log.warning(f"retiring the old card for ...{draft_id[-12:]} failed: {e}")
        if note:
            FRONTEND.post(channel=ea_channel, thread_ts=thread_ts or None, text=note)
        log.info(f"Draft edited in chat: ...{draft_id[-12:]} (its card was {state or 'unknown'})")
    except Exception as e:
        log.error(f"draft edit failed: {e}")
        try:
            FRONTEND.post(channel=dm_channel or ea_channel, thread_ts=message_ts or None,
                          text=f":x: Could not save the edit: {str(e)[:200]}")
        except Exception:
            pass
    finally:
        try:
            if body_file is not None:
                body_file.unlink()
        except OSError:
            pass


# The Handled button's delete-draft waits up to draft_lock.WAIT_S for the
# draft's lock and then reads and deletes the draft, so its own timeout is
# well above that wait: a call that times out while the lock is busy would
# leave the draft and report nothing.
HANDLED_DELETE_TIMEOUT_S = 120


def _only_gmail(account: str) -> bool:
    """True when `account` is the one Gmail account this install knows."""
    from preprocessor import institution as _institution
    return {a.lower() for a in _institution.own_gmail_accounts()} == {account.lower()}


def _run_delete_draft(draft_id: str, email_system: str = "outlook",
                      gmail_email: str = "") -> tuple[int, str]:
    """(rc, why) for No reply needed: delete the draft in the mail program
    it is in. (0, "") only when that program says that it deleted it, and
    (0, DRAFT_NOT_THERE) when there was no draft to delete. Any other
    answer is a failure, whose `why` is the line for the owner: 3 when a
    send holds the draft's lock, else 1. An answer that is not clear is
    never told as a delete, and "not there" is no answer from an account
    that is a guess (`gmail_email` is "" and there are more accounts)."""
    import subprocess as sp
    client = _mail_client_name(email_system)
    unknown = (1, "Nothing was done: I do not know which Gmail account this draft is in. "
                  "Delete it in Gmail.")
    guess = email_system == "gmail" and not gmail_email
    if email_system == "gmail":
        gmail_email = gmail_email or _GMAIL_ACCOUNT or ""
        if not gmail_email:
            return unknown
        verb = ["mail_actions.py", "delete-draft", "--provider", "gmail",
                "--account", gmail_email, "--draft-id", draft_id]
    else:
        verb = ["graph_actions.py", "delete-draft", "--message-id", draft_id]
    unclear = (1, f"{client} did not answer, so the draft may still be there. Nothing else was "
                  f"done. Try again in a minute, or delete it in {client}.")
    try:
        p = sp.run(["python3", str(SCRIPT_DIR / "preprocessor" / verb[0]), *verb[1:]],
                   capture_output=True, text=True, timeout=HANDLED_DELETE_TIMEOUT_S,
                   cwd=str(SCRIPT_DIR))
    except Exception as e:
        log.warning(f"delete-draft did not finish: {type(e).__name__}")
        return unclear
    if p.returncode == 3:
        return 3, "Nothing was done: the draft is being sent now."
    try:
        said = json.loads(p.stdout)
    except ValueError:
        said = {}
    if not isinstance(said, dict):
        said = {}
    if p.returncode == 0 and said.get("status") == "deleted":
        return 0, ""
    # Outlook's verb refuses with exit 0; Gmail's gives an error with exit 1.
    error = str(said.get("error") or "")
    if _send_error_is_missing(error):
        return unknown if guess and not _only_gmail(gmail_email) else (0, DRAFT_NOT_THERE)
    if error.startswith("not a draft"):
        return 1, ("Nothing was done: it is not a draft any more, so it may have been sent. "
                   f"Look in {client}.")
    why = _plain_error(error, client) if error else ""
    if not error or why == f"{client} did not answer":
        return unclear
    return 1, (f"Nothing was done: the draft was not deleted ({why}). "
               f"Try again in a minute, or delete it in {client}.")


def _handled_delete_draft(draft_id: str, email_system: str = "outlook",
                          gmail_email: str = "") -> tuple[int, str]:
    """_run_delete_draft for a draft that no send has: the row is `deleting`
    while it runs, so a press of Send finds nothing to claim, and a delete
    that fails gives the row back as it was. After a delete the row is still
    `deleting`: the caller settles it. A reply that was sent or waits in the
    send queue is not touched."""
    if not draft_id:
        return 1, "Nothing was done: this card names no draft."
    gone_out = "Nothing was done: this reply was already scheduled or sent."
    if _draft_confirmation_state(draft_id) == "consumed" and _reply_scheduled(draft_id)[0]:
        return 1, gone_out
    claimed = _claim_draft_for_delete(draft_id)
    if claimed is None:
        return {"sending": (3, "Nothing was done: the draft is being sent now."),
                "deleting": (3, DRAFT_BEING_DELETED)}.get(
            _draft_confirmation_state(draft_id), (1, gone_out))
    rc, why = _run_delete_draft(draft_id, email_system, gmail_email)
    if rc != 0:
        _move_draft_row(draft_id, claimed, time.time(), status=claimed["was"])
        return rc, why
    if why:
        # Not there: a mail that went out in the meantime is no "No reply needed".
        now = _load_draft_confirms().get(draft_id) or {}
        if now.get("status") == "sending" or now.get("sent") is True:
            return 1, gone_out
    return rc, why


@app.action("draft_handled")
def handle_draft_handled(ev: "_chat.ActionEvent"):
    """No reply needed on a Send card (draft_handled): no reply is going
    out. Delete the draft in its own mail program, archive the source
    thread and close the ledger row, then say so. With no delete, nothing
    closes and the card stays."""
    if not _verify_button_user(ev):
        return
    value = _card_value(ev)
    try:
        thread_ts = value["thread_ts"]
        conversation_id = value.get("conversation_id", "")
        ea_channel = value.get("ea_channel")
        draft_id = value.get("draft_id", "")
    except KeyError:
        return
    dm_channel, message_ts = ev.card.channel, ev.card.id
    channel = ea_channel or dm_channel
    if _wait_for_delete(draft_id, dm_channel, message_ts):
        return

    def _settle():
        import subprocess as sp
        # The card stays as it is until the mail program has answered: a
        # delete that fails changes nothing. The hourglass on it says that
        # the press is being worked on.
        system, account = _draft_home(draft_id, value)
        FRONTEND.react(dm_channel, message_ts, "hourglass_flowing_sand")
        try:
            rc, why = _handled_delete_draft(draft_id, system, account)
        finally:
            FRONTEND.unreact(dm_channel, message_ts, "hourglass_flowing_sand")
        if rc != 0:
            log.warning(f"handled: delete-draft failed: {why}")
            _handled_failed(dm_channel, message_ts, why)
            return
        _mark_draft_confirmation(draft_id, "retired")
        closed: list = []
        _close_ledger_for_draft(channel, thread_ts, conversation_id, draft_id,
                                how="handled", announced=closed)
        _replace_buttons_with_status(
            dm_channel, message_ts,
            _with_closed(":white_check_mark: No reply needed." if why else
                         ":white_check_mark: No reply needed. The draft is deleted.", closed))
        if not conversation_id:
            return
        try:
            sp.run(["python3", str(SCRIPT_DIR / "preprocessor" / "graph_actions.py"),
                    "archive-conversation", "--conversation-id", conversation_id],
                   capture_output=True, text=True, timeout=20, cwd=str(SCRIPT_DIR))
        except Exception as e:
            log.warning(f"handled: archive failed: {e}")

    threading.Thread(target=_settle, daemon=True).start()
