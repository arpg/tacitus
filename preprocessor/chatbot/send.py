"""Send execution (docs/security-model.md): a press on Send reads the draft again
and sends only what its card showed (the fingerprint), through the
preflight, a one-time token and the send verb, and a draft that changed
gets a new card instead; a press on Schedule signs its queue entry the same
way; a press on Create runs the create-event pipeline. With them, who may
press a button, the owner's passkey for a send (the Graph gate), the guard
on a stale card, and the Send and Schedule cards' handlers.

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import dataclasses
import json
import logging
import threading
import time
from datetime import datetime
from preprocessor import chat as _chat
from preprocessor.chatbot import app
from preprocessor.chatbot.cards import (
    _card_summary, _draft_sendable, _long_body_refusal, _mail_client_name, _schedule_card,
    _send_card,
)
from preprocessor.chatbot.drafts import (
    _claim_draft_for_send, _close_ledger_for_draft, _close_ledger_for_event,
    _draft_confirmation_state,
    _file_admissions_after_send, _load_draft_confirms, _mark_draft_confirmation,
    _note_draft_confirmation, _note_draft_sent, _post_result, _replace_buttons_with_status,
    _send_error_is_missing, _wait_for_delete, _with_closed,
)

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py once it has made the last of them, before any
# code of this module runs (chatbot.bind): the bot's own objects, never
# replaced after that.
BOUND = (
    "FRONTEND", "OWNER_USER_ID", "REPEAT_KEYS", "SCRIPT_DIR", "_CARDS",
    "_build_send_confirmation", "_cards_in_thread", "_draft_account",
    "_draft_still_unsent", "_event_failed_line", "_fetch_draft_body",
    "_hold_offered_times", "_offer_invite",
    "_owner_sent_in_thread", "_plain_error", "_post_schedule_send_confirmation",
    "_post_send_confirmation", "_preflight_error_lines", "_release_holds_under",
    "_remote_llm_note",
)
FRONTEND = None
OWNER_USER_ID = None
REPEAT_KEYS = None
SCRIPT_DIR = None
_CARDS = None
_build_send_confirmation = None
_cards_in_thread = None
_draft_account = None
_draft_still_unsent = None
_event_failed_line = None
_fetch_draft_body = None
_hold_offered_times = None
_offer_invite = None
_owner_sent_in_thread = None
_plain_error = None
_post_schedule_send_confirmation = None
_post_send_confirmation = None
_preflight_error_lines = None
_release_holds_under = None
_remote_llm_note = None


_CHANGED_DRAFT_NOTE = (":pencil2: This draft changed after the card was posted, so "
                       "nothing was sent. A new card shows what it says now.")
# The same, on a card in its conversation that is drawn again in place.
_CHANGED_IN_PLACE_NOTE = ("This draft changed after the card was posted, so nothing was sent. "
                          "The card shows what it says now.")


def _recard_in_place(channel: str, thread_ts: str, card_channel: str, card_ts: str,
                     draft_id: str, *, email_system: str = "outlook",
                     gmail_email: str = "") -> bool:
    """A Send card in its conversation (_card_home) whose draft changed: the
    same card is drawn again with what the draft says now and the reason
    nothing was sent, and the registry row names its new fingerprint, so a
    press sends only what the card shows, as a new card would. True when
    it was drawn; False leaves the caller to retire it and post a new one
    (a card in the DM, or a draft that cannot be read)."""
    if not (_cards_in_thread() and card_channel and card_ts) or FRONTEND.is_dm(card_channel):
        return False
    card, err = _build_send_confirmation(channel, thread_ts, draft_id, email_system, gmail_email)
    if card is None:
        log.warning(f"changed draft ...{draft_id[-12:]} unreadable, its card is retired: {err}")
        return False
    card = dataclasses.replace(card, failed=_CHANGED_IN_PLACE_NOTE)
    old = _CARDS.by_ref(card_channel, card_ts) or {}
    ref = _chat.MessageRef(card_channel, card_ts, str(old.get("card_thread") or card_ts),
                           old.get("posted_at"))
    try:
        if not FRONTEND.update_card(ref, card):
            return False
    except Exception as e:
        log.warning(f"the card of changed draft ...{draft_id[-12:]} was not drawn again: {e}")
        return False
    if not FRONTEND.supports("registers_cards"):
        try:
            _CARDS.add(ref, card, code=None)
        except Exception as e:
            log.warning(f"card registry write failed: {e}")
    _note_draft_confirmation(draft_id, card_channel, card_ts, channel, thread_ts,
                             email_system=email_system, gmail_email=gmail_email,
                             fingerprint=getattr(card, "content_fingerprint", "") or "",
                             summary=_card_summary(card), drafted_body=getattr(card, "body", None),
                             keep_drafted=True)
    log.info(f"changed draft ...{draft_id[-12:]}: its card drawn again in place")
    return True


def _recard_changed_draft(channel: str, thread_ts: str, confirm_channel: str,
                          confirm_msg_ts: str | None, draft_id: str, *,
                          email_system: str = "outlook", gmail_email: str = "",
                          schedule: dict | None = None) -> bool:
    """The draft no longer has the content the clicked card showed: retire
    that card and post a new one with the current content. Nothing is sent.
    `schedule` (send_after, description, ledger_id) re-cards a deferred
    send. Returns False, the click's result."""
    log.warning(f"draft ...{draft_id[-12:]} changed after its card was posted; "
                f"nothing sent, new card posted")
    if schedule is None and confirm_msg_ts and _recard_in_place(
            channel, thread_ts, confirm_channel, confirm_msg_ts, draft_id,
            email_system=email_system, gmail_email=gmail_email):
        return False
    if confirm_msg_ts:
        try:
            _replace_buttons_with_status(confirm_channel, confirm_msg_ts, _CHANGED_DRAFT_NOTE)
        except Exception as e:
            log.warning(f"retiring the changed draft's card failed: {e}")
    try:
        if schedule is not None:
            _post_schedule_send_confirmation(
                channel, thread_ts, draft_id, schedule.get("send_after", ""),
                schedule.get("description", ""), schedule.get("ledger_id", ""))
        else:
            # Changed outside the card: the send record keeps the
            # assistant's last text as the drafted body.
            _post_send_confirmation(channel, thread_ts, draft_id, email_system=email_system,
                                    gmail_email=gmail_email,
                                    what="The new Send card for the changed draft",
                                    keep_drafted=True)
    except Exception as e:
        log.error(f"posting the new card for ...{draft_id[-12:]} failed: {e}")
    return False


_SEND_UNSURE = (":warning: I got no clear answer, so this mail may have gone out. "
                "Look in Sent before you send it again.")
_SCHEDULE_UNSURE = (":warning: I got no clear answer, so I do not know if this mail is scheduled. "
                    "Ask me which mails are scheduled before you try again.")


def _card_says(card_channel: str, card_ts: str | None, text: str) -> str | None:
    """Put an outcome on its card. Returns `card_ts`, or None when the card
    does not show it (there is none, or the update failed): _post_result
    then says it in the conversation, whatever that is."""
    if not card_ts:
        return None
    try:
        _replace_buttons_with_status(card_channel, card_ts, text)
        return card_ts
    except Exception as e:
        log.warning(f"the card does not show its outcome: {e}")
        return None


def _press_refused(channel: str, thread_ts: str, card_channel: str, card_ts: str | None,
                   draft_id: str, msg: str) -> bool:
    """A press of Send or Schedule that did nothing, for sure: `msg` says
    why and the draft can be pressed again. Returns False, its result."""
    _mark_draft_confirmation(draft_id, "live")  # not stuck at 'sending'; the card retires it
    if not _card_says(card_channel, card_ts, msg):
        FRONTEND.post(channel=channel, thread_ts=thread_ts, text=msg)
    return False


def _press_unclear(channel: str, thread_ts: str, card_channel: str, card_ts: str | None,
                   draft_id: str, msg: str, *, unsure_at: float | None = None) -> bool:
    """A press of Send or Schedule whose last step began and gave no clear
    answer: the card and the conversation say so (`msg`), no row closes and
    nothing runs again by itself. Returns False, its result."""
    _mark_draft_confirmation(draft_id, "retired", unsure_at=unsure_at)
    _post_result(channel, thread_ts, card_channel, _card_says(card_channel, card_ts, msg), msg)
    return False


def _execute_send(channel: str, thread_ts: str, confirm_msg_ts: str | None,
                  draft_id: str, *, conversation_id: str = "",
                  dm_channel: str | None = None,
                  email_system: str = "outlook",
                  gmail_email: str = "",
                  fingerprint: str = ""):
    """Execute preflight -> token -> send pipeline. Called by button action handler.

    channel: EA channel for posting result messages back to the thread.
    dm_channel: DM channel where the confirmation block lives (for updating buttons).
                If None, falls back to channel (legacy in-thread confirmations).
    email_system: "outlook" or "gmail"
    gmail_email: required for Gmail sends
    fingerprint: the content fingerprint the clicked card showed, from the
                 owner-private registry. The draft is read again first; a
                 draft whose content changed is not sent and gets a new card.
                 The token carries the fingerprint and the send verb checks
                 it again right before the send.
    """
    import subprocess as sp
    # Channel for updating the confirmation message (DM or EA channel)
    confirm_channel = dm_channel or channel
    log.info(f"Executing send for {email_system} draft ...{draft_id[-20:]}")
    began = 0.0            # when the send step ran: from here an error does not say that nothing went out
    sent = False           # the mail left: no later error changes that

    def _changed() -> bool:
        return _recard_changed_draft(channel, thread_ts, confirm_channel, confirm_msg_ts,
                                     draft_id, email_system=email_system,
                                     gmail_email=gmail_email)

    def _unclear(at: float) -> bool:
        """No answer says whether the send that began at `at` went. The
        router's check looks for the sent mail (_reconcile_vanished_drafts)."""
        return _press_unclear(channel, thread_ts, confirm_channel, confirm_msg_ts, draft_id,
                              _SEND_UNSURE, unsure_at=at)

    def _refused(msg: str) -> bool:
        return _press_refused(channel, thread_ts, confirm_channel, confirm_msg_ts, draft_id, msg)

    def _gone_since(error) -> float:
        """0 unless the error says that the draft is not there: it was sent
        or deleted, and nothing says which. Then the time from which its mail
        can be in Sent: an earlier press with no clear answer, else the time
        its card went up (the owner can send it from the mail program)."""
        if not _send_error_is_missing(str(error)):
            return 0.0
        row = _load_draft_confirms().get(draft_id) or {}
        return float((row.get("unsure") and row.get("unsure_at"))
                     or row.get("posted_at") or began or time.time())
    try:
        current = _fetch_draft_body(draft_id, email_system=email_system,
                                    gmail_email=gmail_email)
        if "error" in current:
            gone = _gone_since(current["error"])
            if gone:
                log.warning(f"Send of draft ...{draft_id[-12:]}: it is not there any more")
                return _unclear(gone)
            raise RuntimeError(f"could not read the draft: {current['error']}")
        if not fingerprint or current.get("fingerprint") != fingerprint:
            _mark_draft_confirmation(draft_id, "retired")
            return _changed()
        if not _draft_sendable(_send_card(channel, thread_ts, draft_id, current, "",
                                          email_system, gmail_email)):
            # The approval covers only what the owner saw, and no card can
            # show all of this body.
            _mark_draft_confirmation(draft_id, "retired")
            note = _long_body_refusal(current, email_system)
            if confirm_msg_ts:
                _replace_buttons_with_status(confirm_channel, confirm_msg_ts, note)
            else:
                FRONTEND.post(channel=channel, thread_ts=thread_ts, text=note)
            return False

        if email_system == "gmail":
            # Gmail path: token -> send (no Outlook preflight). The send names
            # the draft's mailbox; an empty one would fall back to the
            # profile's first account.
            if not gmail_email:
                raise RuntimeError("the draft's Gmail account is not recorded; nothing sent")
            token_result = sp.run(
                ["python3", str(SCRIPT_DIR / "preprocessor" / "graph_actions.py"),
                 "request-confirm", "--action", "send",
                 "--message-id", draft_id, "--description", "User approved Gmail send",
                 f"--fingerprint={fingerprint}"],
                capture_output=True, text=True, timeout=10, cwd=str(SCRIPT_DIR),
            )
            if not token_result.stdout.strip():
                stderr_hint = token_result.stderr.strip()[-200:] if token_result.stderr else "no output"
                raise RuntimeError(f"request-confirm returned empty output ({stderr_hint})")
            token_data = json.loads(token_result.stdout)
            token = token_data["token"]

            began = time.time()
            send_result = sp.run(
                ["python3", str(SCRIPT_DIR / "preprocessor" / "mail_actions.py"),
                 "send-draft", "--provider", "gmail", "--account", gmail_email,
                 "--draft-id", draft_id, f"--confirm-token={token}"],
                capture_output=True, text=True, timeout=30, cwd=str(SCRIPT_DIR),
            )
        else:
            # Outlook path: preflight, token, send
            preflight = sp.run(
                ["python3", str(SCRIPT_DIR / "preprocessor" / "graph_actions.py"),
                 "preflight-check", "--message-id", draft_id],
                capture_output=True, text=True, timeout=30, cwd=str(SCRIPT_DIR),
            )
            try:
                check = json.loads(preflight.stdout)
            except Exception:
                check = {"ok": False, "errors": ["Preflight check failed to parse"]}

            if not check.get("ok"):
                errors = check.get("errors", ["Unknown error"])
                return _refused(":x: Preflight blocked send:\n" + "\n".join(
                    f"  - {e}" for e in _preflight_error_lines(errors)))

            # The drafting A/B reads the body about to go (None, and no
            # Graph call, for a draft outside the experiment).
            ab_body = None
            try:
                from preprocessor import draft_ab as _draft_ab
                ab_body = _draft_ab.snapshot(draft_id)
            except Exception:
                pass

            # Issue confirmation token
            token_result = sp.run(
                ["python3", str(SCRIPT_DIR / "preprocessor" / "graph_actions.py"),
                 "request-confirm", "--action", "send",
                 "--message-id", draft_id, "--description", "User approved in chat",
                 f"--fingerprint={fingerprint}"],
                capture_output=True, text=True, timeout=10, cwd=str(SCRIPT_DIR),
            )
            if not token_result.stdout.strip():
                stderr_hint = token_result.stderr.strip()[-200:] if token_result.stderr else "no output"
                raise RuntimeError(f"request-confirm returned empty output ({stderr_hint})")
            token_data = json.loads(token_result.stdout)
            token = token_data["token"]

            # Send with token
            began = time.time()
            send_result = sp.run(
                ["python3", str(SCRIPT_DIR / "preprocessor" / "mail_actions.py"),
                 "send-draft", "--provider", "outlook", "--draft-id", draft_id,
                 f"--confirm-token={token}"],
                capture_output=True, text=True, timeout=30, cwd=str(SCRIPT_DIR),
            )
        if not send_result.stdout.strip():
            stderr_hint = send_result.stderr.strip()[-200:] if send_result.stderr else "no output"
            raise RuntimeError(f"send-draft returned empty output ({stderr_hint})")
        send_data = json.loads(send_result.stdout)
        log.info(f"Send result: {send_data.get('status', 'unknown')}")

        if send_data.get("status") == "changed":
            # The draft changed between the click-time read and the send.
            _mark_draft_confirmation(draft_id, "retired")
            return _changed()

        if send_data.get("status") == "sent":
            # Terminal: the mail left. A later `updated` record for this id
            # must NOT resurrect a Send button.
            sent = True
            _mark_draft_confirmation(draft_id, "consumed", sent=True)
            try:
                _note_draft_sent(draft_id, "button", current.get("body", ""))
            except Exception as e:
                log.warning(f"send record after a send failed: {e}")
            if email_system != "gmail":
                try:
                    from preprocessor import draft_ab as _draft_ab
                    _draft_ab.note_send(draft_id, ab_body)
                except Exception:
                    pass
            try:
                from preprocessor import model_arms as _arms
                _arms.note_draft(draft_id, "sent",
                                 sent_body=ab_body if email_system != "gmail" else None)
            except Exception:
                pass
            msg = ":white_check_mark: Sent."
            warnings = send_data.get("warnings", [])
            if warnings:
                msg += "\n" + "\n".join(f":warning: {w}" for w in warnings)
            log.info(f"Email sent successfully for thread {thread_ts}")
            # Close the rows the send finishes first, so the card and the
            # thread each carry one line that names them.
            closed: list = []
            try:
                _close_ledger_for_draft(channel, thread_ts, conversation_id,
                                        draft_id, announced=closed)
            except Exception as e:
                log.warning(f"ledger close after a send failed: {e}")
            msg = _with_closed(msg, closed)
            # The card says it went; the conversation the draft came from
            # says it once more, never with a push, and a draft from the DM
            # or from no conversation says it on the card alone.
            confirm_msg_ts = _card_says(confirm_channel, confirm_msg_ts, msg)
            try:
                _post_result(channel, thread_ts, confirm_channel, confirm_msg_ts, msg)
            except Exception as e:
                log.warning(f"the line after a send failed: {e}")
            if email_system != "gmail":
                _file_admissions_after_send(conversation_id)
            # The times it offered are promised now: hold them.
            _hold_offered_times(conversation_id or current.get("conversation_id", ""),
                                channel=channel, thread_ts=thread_ts,
                                body=current.get("body", ""),
                                recipients=",".join(x for x in (current.get("to", ""),
                                                                current.get("cc", "")) if x),
                                draft_id=draft_id)
            # A reply that confirms a meeting time: its card offers the invite.
            _offer_invite(confirm_channel, confirm_msg_ts, msg, draft_id,
                          conversation_id or current.get("conversation_id", ""),
                          {"to": current.get("to", ""), "subject": current.get("subject", ""),
                           "text": current.get("body", "")},
                          ea_channel=channel, thread_ts=thread_ts, email_system=email_system)
            return True
        else:
            error_msg = send_data.get("errors", send_data.get("error", "Unknown error"))
            gone = _gone_since(error_msg)
            if send_data.get("status") == "unsure" or gone:
                log.error(f"Send with no clear answer: {error_msg}")
                return _unclear(gone or began)
            log.error(f"Send failed: {error_msg}")
            return _refused(f":x: Not sent: {_plain_error(error_msg, _mail_client_name(email_system))}. "
                            "Ask me to try again.")

    except Exception as e:
        log.exception("Send execution failed")
        if sent:
            return True
        if began:
            return _unclear(_gone_since(e) or began)
        return _refused(f":x: Not sent: {_plain_error(e, _mail_client_name(email_system))}. "
                        "Ask me to try again.")


# ---------------------------------------------------------------------------
# Deferred sends
# ---------------------------------------------------------------------------
# `graph_actions.py schedule-send` requires a one-time `send` confirm token,
# so a deferred send passes the SAME gate as an immediate one:
#
#   1. the LLM only STAGES a request (pending-schedule-send.json). It cannot
#      call request-confirm (denied in scripts/disallowed-tools.txt and in
#      mail_mediation.GATED) and it cannot call schedule-send.
#   2. one consumer claims the staged file through the atomic-rename protocol
#      and posts a :lock: block with Schedule / Cancel.
#   3. only the owner's click reaches _execute_schedule_send, which runs the
#      same preflight, then mints the one-time token via request-confirm and
#      passes it to schedule-send.
#   4. schedule-send consumes that token and signs the QUEUE entry with the
#      owner-only HMAC key (scheduled_sends.make_send_token). That signature,
#      not the queue file, is what the owner cron verifies hours or days later.
#
# So the deferred path needs one human click for one draft at one time, and
# an entry ea-bot edits, re-times or copies fails verification at send time.


def _format_send_after(send_after: str) -> str:
    """Human form of an ISO send time, or the raw string if unparseable."""
    try:
        return datetime.fromisoformat(send_after).strftime(
            "%a %b %-d, %-I:%M %p")
    except (TypeError, ValueError):
        return send_after


def _execute_schedule_send(channel: str, thread_ts: str,
                           confirm_msg_ts: str | None, draft_id: str,
                           send_after: str, description: str,
                           ledger_id: str = "",
                           dm_channel: str | None = None) -> bool:
    """Execute preflight -> token -> schedule-send. Called by the button only.

    Mirrors _execute_send. The difference is the last hop: instead of
    send-draft, the consumed token authorises schedule-send, which signs the
    queue entry with the owner-only key so the deferred send can still be
    proved approved when it fires.
    """
    import subprocess as sp
    confirm_channel = dm_channel or channel
    log.info(f"Scheduling send for draft ...{draft_id[-20:]} "
             f"after {send_after}")

    began = False          # the schedule step ran: an error does not say that nothing is queued
    scheduled = False      # the mail is queued: no later error changes that

    def _fail(msg: str) -> bool:
        return _press_refused(channel, thread_ts, confirm_channel, confirm_msg_ts, draft_id, msg)

    def _changed() -> bool:
        _mark_draft_confirmation(draft_id, "retired")
        return _recard_changed_draft(channel, thread_ts, confirm_channel,
                                     confirm_msg_ts, draft_id, schedule=schedule)

    schedule = {"send_after": send_after, "description": description,
                "ledger_id": ledger_id}
    try:
        # The fingerprint of what the Schedule card showed, from the
        # owner-private registry; the draft must still say that. A row
        # written for another card of this draft says nothing about this one.
        row = _load_draft_confirms().get(draft_id) or {}
        fingerprint = row.get("fingerprint") or ""
        if confirm_msg_ts and str(row.get("message_ts") or "") != str(confirm_msg_ts):
            fingerprint = ""
        # The rows this card held when it went up: the send closes no row
        # the draft came to name after that (schedule-send signs the list).
        # A card with no list on record held none.
        card_rows = row.get("rows") if fingerprint and isinstance(row.get("rows"), list) else []
        current = _fetch_draft_body(draft_id)
        if "error" in current:
            return _fail(f":x: Could not read the draft to schedule: {current['error']}")
        if not fingerprint or current.get("fingerprint") != fingerprint:
            return _changed()
        if not _draft_sendable(_schedule_card(channel, thread_ts, draft_id, current,
                                              send_after, send_after, description,
                                              ledger_id)):
            return _fail(_long_body_refusal(current))

        # The mail goes out unattended, so the preflight matters MORE here
        # than on an immediate send: nobody is watching when it fires.
        preflight = sp.run(
            ["python3", str(SCRIPT_DIR / "preprocessor" / "graph_actions.py"),
             "preflight-check", "--message-id", draft_id],
            capture_output=True, text=True, timeout=30, cwd=str(SCRIPT_DIR),
        )
        try:
            check = json.loads(preflight.stdout)
        except Exception:
            check = {"ok": False, "errors": ["Preflight check failed to parse"]}
        if not check.get("ok"):
            errors = check.get("errors", ["Unknown error"])
            return _fail(":x: Preflight blocked the scheduled send:\n"
                         + "\n".join(f"  - {e}" for e in _preflight_error_lines(errors)))

        # One-time approval token — minted here, at click time, exactly as
        # _execute_send does. This is the step the LLM has no route to.
        token_result = sp.run(
            ["python3", str(SCRIPT_DIR / "preprocessor" / "graph_actions.py"),
             "request-confirm", "--action", "send",
             "--message-id", draft_id,
             "--description", "User approved scheduled send in chat",
             f"--fingerprint={fingerprint}"],
            capture_output=True, text=True, timeout=10, cwd=str(SCRIPT_DIR),
        )
        if not token_result.stdout.strip():
            stderr_hint = (token_result.stderr.strip()[-200:]
                           if token_result.stderr else "no output")
            raise RuntimeError(
                f"request-confirm returned empty output ({stderr_hint})")
        token = json.loads(token_result.stdout)["token"]

        cmd = [
            "python3", str(SCRIPT_DIR / "preprocessor" / "graph_actions.py"),
            "schedule-send", "--draft-id", draft_id,
            "--send-after", send_after,
            "--description", description or "Scheduled send",
            f"--confirm-token={token}",
        ]
        cmd.append(f"--card-rows={json.dumps(card_rows)}")
        if ledger_id:
            cmd.extend(["--ledger-id", ledger_id])
        began = True
        result = sp.run(cmd, capture_output=True, text=True, timeout=30,
                        cwd=str(SCRIPT_DIR))
        if not result.stdout.strip():
            stderr_hint = (result.stderr.strip()[-200:]
                           if result.stderr else "no output")
            raise RuntimeError(
                f"schedule-send returned empty output ({stderr_hint})")
        data = json.loads(result.stdout)
        if not isinstance(data, dict) or not (data.get("status") or data.get("error")):
            raise RuntimeError("schedule-send gave an answer with no status")
        began = False      # a clear answer: only `scheduled` says that the mail is queued

        if data.get("status") == "changed":
            return _changed()

        if data.get("status") in ("scheduled", "already"):
            # `already`: an earlier press queued this same mail, at its own time.
            already = data["status"] == "already"
            when = _format_send_after(data.get("send_after") if already else send_after)
            # Terminal for the :lock: machinery: this draft now has a
            # committed send path. A later `updated` record must NOT post a
            # second, immediate Send button for the same mail. It has not gone
            # out, so it gets no `sent` mark.
            scheduled = True
            _mark_draft_confirmation(draft_id, "consumed")
            msg = (f":alarm_clock: This mail is already scheduled. It sends {when}. To pick "
                   f"another time, say *cancel scheduled send* first." if already else
                   f":alarm_clock: Scheduled. This draft sends {when}. "
                   f"The morning briefing previews it that day; say "
                   f"*cancel scheduled send* to stop it.")
            log.info(f"Scheduled send {data['status']} for {when}: {description}")
            confirm_msg_ts = _card_says(confirm_channel, confirm_msg_ts, msg)
            _post_result(channel, thread_ts, confirm_channel, confirm_msg_ts, msg)
            return True

        error_msg = data.get("error", data.get("status", "Unknown error"))
        log.error(f"Scheduled send refused: {error_msg}")
        return _fail(f":x: Not scheduled: {_plain_error(error_msg)}. Ask me to try again.")

    except Exception as e:
        log.exception("Scheduled send execution failed")
        if scheduled:
            return True
        if began:
            return _press_unclear(channel, thread_ts, confirm_channel, confirm_msg_ts, draft_id,
                                  _SCHEDULE_UNSURE)
        return _fail(f":x: Not scheduled: {_plain_error(e)}. Ask me to try again.")


def _csv(value) -> str:
    """A staged field that may arrive as a list or a string, as one
    comma-separated string for the command line."""
    if isinstance(value, (list, tuple)):
        return ",".join(str(v).strip() for v in value if str(v).strip())
    return "" if value is None else str(value)


def _event_says(channel: str, thread_ts: str | None, card_channel: str, card_ts: str | None,
                msg: str, *, told: bool = True) -> None:
    """The outcome of a Create, Reschedule or Delete press, on its card and,
    with `told`, in the conversation that asked for it (_post_result). A
    card that cannot show it leaves it to the conversation. Never raises:
    a line that is not shown does not change what the calendar did."""
    shown = _card_says(card_channel, card_ts, msg)
    if not told and (shown or not card_ts):
        return
    try:
        _post_result(channel, thread_ts, card_channel, shown, msg)
    except Exception as e:
        log.warning(f"the conversation does not show an event's outcome: {e}")


def _event_failed(channel: str, thread_ts: str | None, card_channel: str, card_ts: str | None,
                  done: str, error, event_data: dict, began: bool) -> bool | None:
    """An event press that did not work, or that may have (`began`,
    _event_failed_line). The conversation is told too when it may have.
    Returns its result: False, or None when the event may be there."""
    msg = _event_failed_line(done, error, event_data, began)
    unclear = msg.startswith(":warning:")
    _event_says(channel, thread_ts, card_channel, card_ts, msg, told=not card_ts or unclear)
    return None if unclear else False


def _execute_event_create(channel: str, thread_ts: str, confirm_msg_ts: str | None,
                          event_data: dict, *, dm_channel: str | None = None,
                          announce: bool = True):
    """Execute token -> create-event pipeline. Called by button action
    handler, and for a guestless event by _create_guestless_event, which
    passes announce=False and posts one line for the batch itself.

    The rows the invite is for (`item_rows`, kept owner-side in the Create
    card's payload by _post_event_confirmation) are settled once it is
    created (_close_ledger_for_event), and the card's line names the ones
    that closed."""
    import subprocess as sp
    confirm_channel = dm_channel or channel
    rows = event_data.get("item_rows") or {}
    event_data = {k: v for k, v in event_data.items() if k != "item_rows"}
    began = False          # the create step ran
    try:
        subject = str(event_data.get("subject", ""))
        # A Google account in the payload means one of the user's Google
        # calendars; its token is bound to the account, the title and the
        # guests (event_guests.confirm_key). Otherwise it is Outlook.
        google = str(event_data.get("calendar") or "")
        if google:
            from preprocessor import event_guests as _guests
            required = _csv(event_data.get("attendees"))
            optional = _csv(event_data.get("optional_attendees"))
            action = "create_google_event"
            confirm_id = _guests.confirm_key(google, subject, required, optional)
        else:
            action, confirm_id = "create_event", subject
        token_result = sp.run(
            ["python3", str(SCRIPT_DIR / "preprocessor" / "graph_actions.py"),
             "request-confirm", "--action", action,
             "--message-id", confirm_id, "--description", "User approved in chat"],
            capture_output=True, text=True, timeout=10, cwd=str(SCRIPT_DIR),
        )
        token_data = json.loads(token_result.stdout)
        token = token_data["token"]

        if google:
            cmd = [
                "python3", str(SCRIPT_DIR / "preprocessor" / "google_calendar_client.py"),
                "create-event", "--email", google, "--summary", subject,
                "--start", str(event_data.get("start", "")),
                "--end", str(event_data.get("end", "")),
                f"--confirm-token={token}",
            ]
            if required:
                cmd.extend(["--attendees", required])
            if optional:
                cmd.extend(["--optional-attendees", optional])
            if event_data.get("body"):
                cmd.extend(["--description", str(event_data["body"])])
            if event_data.get("location"):
                cmd.extend(["--location", str(event_data["location"])])
        else:
            cmd = [
                "python3", str(SCRIPT_DIR / "preprocessor" / "graph_actions.py"),
                "create-event", "--subject", subject,
                "--start", str(event_data.get("start", "")),
                "--end", str(event_data.get("end", "")),
                "--attendees", _csv(event_data.get("attendees", "")),
                f"--confirm-token={token}",
            ]
            if event_data.get("optional_attendees"):
                cmd.extend(["--optional-attendees", _csv(event_data["optional_attendees"])])
            if event_data.get("body"):
                cmd.extend(["--body", str(event_data["body"])])
            if event_data.get("location"):
                cmd.extend(["--location", str(event_data["location"])])
            if event_data.get("online"):
                cmd.append("--online")
            if event_data.get("hold"):
                cmd.append("--hold")
        # Recurring series (optional): pass the --repeat* flags straight
        # through. No repeat keys means a single event, as before.
        for key in REPEAT_KEYS:
            if event_data.get(key):
                cmd.extend([f"--{key.replace('_', '-')}", str(event_data[key])])

        began = True
        result = sp.run(cmd, capture_output=True, text=True, timeout=30, cwd=str(SCRIPT_DIR))
        if not result.stdout.strip():
            stderr_hint = result.stderr.strip()[-200:] if result.stderr else "no output"
            raise RuntimeError(f"create-event returned empty output ({stderr_hint})")
        data = json.loads(result.stdout)

        if data.get("status") in ("event_created", "created"):
            _remote_llm_note("note_event_outcome", "create", thread_ts, event_data, True)
            _release_holds_under(event_data)
            where = f" on {google}" if google else ""
            msg = f":white_check_mark: Calendar event created{where}: {subject}"
            if rows:
                closed: list = []
                try:
                    _close_ledger_for_event(channel, thread_ts, rows, announced=closed)
                    msg = _with_closed(msg, closed)
                except Exception as e:
                    log.warning(f"the rows of a created event were not settled: {e}")
            _event_says(channel, thread_ts, confirm_channel, confirm_msg_ts, msg, told=announce)
            # NO staging-file cleanup here. The file that fed THIS button
            # was claimed and removed when the button was posted; anything
            # at that path now is a DIFFERENT, unconsumed staging write.
            # Deletion belongs to the claimer, and only of the exact file it
            # renamed.
            return True
        else:
            return _event_failed(channel, thread_ts, confirm_channel, confirm_msg_ts,
                                 "created", data.get("error", ""), event_data, began)

    except Exception as e:
        log.exception("Event creation failed")
        return _event_failed(channel, thread_ts, confirm_channel, confirm_msg_ts,
                             "created", e, event_data, began)


def _verify_button_user(ev: "_chat.ActionEvent") -> bool:
    """Verify the button clicker is the channel owner.

    With no owner id configured, every click is refused: nobody can be
    shown to be the owner, and taking the first clicker as the owner would
    hand the buttons to whoever clicks first."""
    user_id = ev.user_id
    if not OWNER_USER_ID:
        log.error(f"Refused a button click by {user_id}: no owner id is set. Set "
                  f"slack.owner_user_id in ~/.ea-private/chat.json.")
        _post_ownerless_refusal(ev)
        return False
    if user_id and user_id == str(getattr(FRONTEND, "bot_user_id", "") or ""):
        log.error(f"Refused a card action by the bot's own user id {user_id}")
        return False
    return bool(user_id) and user_id == OWNER_USER_ID


# A click refused for want of an owner id gets a visible reply where the
# card is, at most once a minute per conversation, so a burst of clicks
# does not flood it.
_OWNERLESS_NOTICE_S = 60.0
_ownerless_notice_at: dict = {}
_OWNERLESS_NOTICE = (":no_entry: That click was refused, and nothing was done. No owner "
                     "id is set, so the bot cannot tell that the click is yours. Set "
                     "slack.owner_user_id in ~/.ea-private/chat.json, then restart "
                     "the bot.")


def _post_ownerless_refusal(ev: "_chat.ActionEvent") -> None:
    """Post the refusal notice in the conversation that holds the clicked
    card (the DM, or the EA channel when no DM could be opened)."""
    card = getattr(ev, "card", None)
    channel = str(getattr(card, "channel", "") or "")
    if not channel:
        return
    now = time.monotonic()
    if now - _ownerless_notice_at.get(channel, -_OWNERLESS_NOTICE_S) < _OWNERLESS_NOTICE_S:
        return
    _ownerless_notice_at[channel] = now
    try:
        FRONTEND.post(channel=channel, text=_OWNERLESS_NOTICE)
    except Exception as e:
        log.warning(f"could not post the owner-id refusal notice: {e}")



def _clicked_card(ev: "_chat.ActionEvent") -> "_chat.MessageRef":
    """The card an action belongs to. The frontend already resolved a click
    on a permalink unfurl to the card it shows."""
    return ev.card


def _card_value(ev) -> dict:
    """The clicked button's value as a dict; {} when it is not one."""
    return ev.value if isinstance(ev.value, dict) else {}


# ---------------------------------------------------------------------------
# The owner's passkey for a send (the Graph gate, docs/security-model.md)
# ---------------------------------------------------------------------------
def _gate_proof(ev, answer):
    """The web chat's hook for a tap (WebFrontend.proof): the request the
    owner's device must sign for this Send or Schedule, or the device's
    answer handed to the gate (gate_passkey_page.tap). The drafts and their
    fingerprints come from the bot's own records of its cards. The bot
    posts no "send all" card, so no tap stands for a batch.

    A name this function reads must exist in this file: an undefined one
    fails every Send tap (tests/test_bot_wiring.py checks it)."""
    from preprocessor import gate_passkey_page as _page
    return _page.tap(ev.action_id, ev.value, ev.card.id, answer,
                     confirms=_load_draft_confirms, batches=dict)


# Confirmation buttons are self-contained (the payload carries draft/event
# ids; the token is minted at click time), so they keep working across bot
# restarts. The flip side: a button posted days ago stays live forever and
# a misclick could send a long-stale draft or mutate a long-settled event.
# Bound the window: a confirmation older than this is refused at click
# time and replaced with a "stale" notice. The post time comes from the card
# registry, else from the frontend (a Slack ts is the post time), so it
# survives restarts; with neither, the click is allowed.
MAX_CONFIRM_AGE_HOURS = 48


def _reject_if_stale_confirmation(ev: "_chat.ActionEvent", action_label: str) -> bool:
    """Return True (and replace the buttons) if the clicked confirmation
    message is older than MAX_CONFIRM_AGE_HOURS."""
    card = _clicked_card(ev)
    posted_at = None
    try:
        posted_at = _CARDS.posted_at(card)
    except Exception:
        posted_at = None
    if not posted_at:
        try:
            posted_at = FRONTEND.message_posted_at(card)
        except Exception:
            posted_at = None
    if not posted_at:
        return False
    age_h = (time.time() - posted_at) / 3600.0
    if age_h <= MAX_CONFIRM_AGE_HOURS:
        return False
    try:
        _replace_buttons_with_status(
            card.channel, card.id,
            f":warning: This {action_label} confirmation is stale "
            f"(posted {age_h / 24:.1f}d ago; limit "
            f"{MAX_CONFIRM_AGE_HOURS}h). Ask me again and I'll recreate "
            f"it with current data.")
    except Exception as e:
        log.warning(f"stale-confirmation button replace failed: {e}")
    log.info(f"Refused stale {action_label} confirmation "
             f"({age_h:.1f}h old)")
    return True


@app.action("approve_send")
def handle_approve_send(ev: "_chat.ActionEvent"):
    """Handle Send button click on email confirmation."""
    if not _verify_button_user(ev):
        log.warning(f"Unauthorized send attempt by {ev.user_id}")
        return
    if _reject_if_stale_confirmation(ev, "send"):
        return

    value = _card_value(ev)
    try:
        thread_ts = value["thread_ts"]
        draft_id = value["draft_id"]
        conversation_id = value.get("conversation_id", "")
        ea_channel = value.get("ea_channel")
        email_system = value.get("email_system", "outlook")
        gmail_email = value.get("gmail_email", "")
    except KeyError as e:
        log.error(f"Invalid button value: {e}")
        return

    dm_channel, message_ts = ev.card.channel, ev.card.id  # the block, not an unfurl of it
    # Use ea_channel for result messages; fall back to DM channel for old buttons
    result_channel = ea_channel or dm_channel

    # Claim first: a second click (or a Slack-redelivered interaction) finds
    # the draft already sending or sent and is refused, so nothing sends twice.
    claimed = _claim_draft_for_send(draft_id)
    if claimed is None:
        if _wait_for_delete(draft_id, dm_channel, message_ts):
            return
        state, row = _draft_confirmation_state(draft_id), _load_draft_confirms().get(draft_id) or {}
        note = {"consumed": ":white_check_mark: Already sent." if row.get("sent") is True else None,
                "sending": ":hourglass_flowing_sand: Already sending; one moment.",
                "retired": ":no_entry_sign: Not sent: this card was cancelled or replaced. Ask me "
                           "for a new Send card if you still want to send it."}.get(
            state) or ":information_source: This draft has its answer. Nothing was done."
        if state == "retired" and row.get("unsure") is True:
            note = _SEND_UNSURE
        try:
            _replace_buttons_with_status(dm_channel, message_ts, note)
        except Exception:
            pass
        return

    # What the clicked card showed. A row written for another card of this
    # draft says nothing about this one, so the send re-cards instead.
    fingerprint = claimed.get("fingerprint") or ""
    if str(claimed.get("message_ts") or "") != str(message_ts or ""):
        fingerprint = ""

    _replace_buttons_with_status(dm_channel, message_ts, ":hourglass_flowing_sand: Sending...")

    def _do_send():
        # No _active_threads bookkeeping here: a button click never ADDED a
        # key, and discarding the thread root would evict a live dispatch's
        # in-flight guard.
        _execute_send(result_channel, thread_ts, message_ts, draft_id,
                      conversation_id=conversation_id,
                      dm_channel=dm_channel,
                      email_system=email_system,
                      gmail_email=gmail_email,
                      fingerprint=fingerprint)

    threading.Thread(target=_do_send, daemon=True).start()


@app.action("cancel_send")
def handle_cancel_send(ev: "_chat.ActionEvent"):
    """Handle Cancel button click -- delete the draft."""
    if not _verify_button_user(ev):
        return

    value = _card_value(ev)
    try:
        thread_ts = value["thread_ts"]
        draft_id = value["draft_id"]
        ea_channel = value.get("ea_channel")
    except KeyError:
        return

    dm_channel, message_ts = ev.card.channel, ev.card.id
    result_channel = ea_channel or dm_channel

    if _wait_for_delete(draft_id, dm_channel, message_ts):
        return
    # The draft stays in its mail program for editing.
    client = _mail_client_name(value.get("email_system") or "outlook")
    _replace_buttons_with_status(dm_channel, message_ts, f":no_entry_sign: Send cancelled. Draft kept in {client}.")
    try:
        from preprocessor import draft_ab as _draft_ab
        _draft_ab.note_cancel(draft_id)
    except Exception:
        pass
    try:
        from preprocessor import model_arms as _arms
        _arms.note_draft(draft_id, "cancelled")
    except Exception:
        pass
    FRONTEND.post(
        channel=result_channel,
        thread_ts=thread_ts,
        text="What should I do instead? I can revise the draft, delete it, or leave it for you to edit manually.",
    )


@app.action("approve_schedule_send")
def handle_approve_schedule_send(ev: "_chat.ActionEvent"):
    """Handle the Schedule button on a deferred-send confirmation.

    This click is the ONLY thing that mints a `send` token for
    graph_actions.py schedule-send. Same three gates as approve_send:
    owner-only, not stale, and the token is minted off-thread at click
    time rather than carried in the button payload."""
    if not _verify_button_user(ev):
        log.warning(f"Unauthorized schedule-send attempt by {ev.user_id}")
        return
    if _reject_if_stale_confirmation(ev, "scheduled-send"):
        return

    value = _card_value(ev)
    try:
        thread_ts = value["thread_ts"]
        draft_id = value["draft_id"]
        send_after = value["send_after"]
        description = value.get("description", "")
        ledger_id = value.get("ledger_id", "")
        ea_channel = value.get("ea_channel")
    except KeyError as e:
        log.error(f"Invalid schedule-send button value: {e}")
        return

    dm_channel, message_ts = ev.card.channel, ev.card.id
    result_channel = ea_channel or dm_channel

    # Claim first, as approve_send does: a second click (or a redelivered
    # interaction) finds the draft already scheduling and mints nothing.
    if _claim_draft_for_send(draft_id) is None:
        if _wait_for_delete(draft_id, dm_channel, message_ts):
            return
        state = _draft_confirmation_state(draft_id)
        note = {"consumed": ":white_check_mark: Already scheduled or sent.",
                "sending": ":hourglass_flowing_sand: Already scheduling; one moment.",
                "retired": ":no_entry_sign: This press scheduled nothing: this card is closed. "
                           "Use the newest one."}.get(
            state, ":information_source: This draft has its answer. Nothing was done.")
        try:
            _replace_buttons_with_status(dm_channel, message_ts, note)
        except Exception:
            pass
        return

    _replace_buttons_with_status(
        dm_channel, message_ts, ":hourglass_flowing_sand: Scheduling...")

    def _do_schedule():
        # See _do_send: a button click never ADDED an _active_threads key.
        _execute_schedule_send(result_channel, thread_ts, message_ts,
                               draft_id, send_after, description,
                               ledger_id=ledger_id, dm_channel=dm_channel)

    threading.Thread(target=_do_schedule, daemon=True).start()


@app.action("cancel_schedule_send")
def handle_cancel_schedule_send(ev: "_chat.ActionEvent"):
    """Discard a staged deferred send. The draft stays in Outlook and
    nothing is queued, so no token is ever minted."""
    if not _verify_button_user(ev):
        return

    value = _card_value(ev)
    try:
        thread_ts = value["thread_ts"]
        ea_channel = value.get("ea_channel")
    except KeyError:
        return

    dm_channel, message_ts = ev.card.channel, ev.card.id
    result_channel = ea_channel or dm_channel

    _replace_buttons_with_status(
        dm_channel, message_ts,
        ":no_entry_sign: Scheduled send cancelled. Nothing is queued and the "
        "draft is still in Outlook.")
    FRONTEND.post(
        channel=result_channel,
        thread_ts=thread_ts,
        text="What should I do instead? I can send it now, pick a different "
             "time, or revise the draft.",
    )


# The line under a Send card when Done: I sent it finds the draft unsent,
# by whether the thread was read for a reply of the owner's (Outlook only).
SENT_MYSELF_STILL_A_DRAFT = (
    ":warning: Nothing was closed: this draft is still in your Drafts. Press Send to send "
    "it, or No reply needed if none goes out. If you just sent it, try again in a minute.",
    ":warning: Nothing was closed: this draft is still in your Drafts, and its thread has no "
    "reply from you since the card. Press Send to send it, or No reply needed if none goes "
    "out. If you just sent it, try again in a minute.",
)


@app.action("sent_myself")
def handle_sent_myself(ev: "_chat.ActionEvent"):
    """Done: I sent it -- user sent from Outlook, close the obligation."""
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
    # A read that shows the draft still in Drafts: a press after a refused
    # Send (the card had changed) would close the rows and archive the
    # thread while the reply never went out. The owner's word stands when
    # his own mail went out in the thread since the card was posted (he
    # answered from Outlook, not with this draft), and when the draft is
    # gone or cannot be read. Otherwise nothing closes, the card keeps its
    # buttons, and a line under it says why.
    system, acct = _draft_account(value)
    sent_at, still_draft = "", _draft_still_unsent(draft_id, system, acct)
    if still_draft:
        posted_at = float((_load_draft_confirms().get(draft_id) or {}).get("posted_at") or 0)
        if system == "outlook" and posted_at:
            sent_at = _owner_sent_in_thread(conversation_id, posted_at)
        if not sent_at:
            FRONTEND.post(channel=dm_channel, thread_ts=message_ts,
                          text=SENT_MYSELF_STILL_A_DRAFT[system == "outlook"])
            log.info(f"Done: I sent it refused: draft ...{draft_id[-12:]} is still a draft")
            return

    # Terminal: the user says the mail went out by hand, so a later
    # `updated` record must not repost a Send button.
    _mark_draft_confirmation(draft_id, "consumed", sent=True, sent_at=sent_at)
    if not still_draft:
        try:
            _note_draft_sent(draft_id, "told", None, sent_at)
        except Exception as e:
            log.warning(f"send record after Done: I sent it failed: {e}")
    # Close the rows the draft finishes, exactly as the Send button does;
    # the card names them, so nothing more lands in the thread.
    closed: list = []
    _close_ledger_for_draft(channel, thread_ts, conversation_id, draft_id,
                            how="sent_myself", sent_at=sent_at, announced=closed)
    _replace_buttons_with_status(
        dm_channel, message_ts,
        _with_closed(":incoming_envelope: Done. You sent it yourself."
                     + (" This draft is still in your Drafts." if still_draft else ""), closed),
    )
    if conversation_id:
        import subprocess as sp
        # Archive the inbox-side of this conversation. "Sent myself" = the
        # thread is off the user's radar until it re-raises.
        try:
            arch = sp.run(
                ["python3", str(SCRIPT_DIR / "preprocessor" / "graph_actions.py"),
                 "archive-conversation", "--conversation-id", conversation_id],
                capture_output=True, text=True, timeout=20, cwd=str(SCRIPT_DIR),
            )
            arch_result = json.loads(arch.stdout) if arch.stdout.strip() else {}
            count = arch_result.get("archived_count", 0)
            if count:
                log.info(f"Archived {count} inbox message(s) for conversation {conversation_id}")
        except Exception as e:
            log.warning(f"Could not archive conversation {conversation_id}: {e}")
        _file_admissions_after_send(conversation_id)
        if system == "outlook":
            posted_at = float((_load_draft_confirms().get(draft_id) or {}).get("posted_at") or 0)
            _hold_offered_times(conversation_id, channel=channel, thread_ts=thread_ts,
                                since=posted_at, draft_id=draft_id)


# ---------------------------------------------------------------------------
# A Send-all card from before that card was removed
# ---------------------------------------------------------------------------
# Such a card in a store still shows its two buttons. A press on either
# sends nothing: its buttons give way to one line, and each draft keeps
# its own card.
RETIRED_BULK_LINE = ":information_source: Nothing was sent. Each draft has its own card."


@app.action("approve_bulk_send")
@app.action("dismiss_bulk_send")
def handle_retired_bulk_card(ev: "_chat.ActionEvent"):
    if not _verify_button_user(ev):
        return
    _replace_buttons_with_status(ev.card.channel, ev.card.id, RETIRED_BULK_LINE)
