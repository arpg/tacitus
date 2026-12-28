"""The Create, Reschedule and Delete presses (docs/security-model.md): each reads
its payload from the owner-side store, refuses a stale card, checks at
the press that the event still reads as its card showed, mints a one-time
token and runs the calendar verb; Cancel drops the payload.

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import json
import logging
import threading
from preprocessor.chatbot import app
from preprocessor.chatbot.send import (
    _card_value, _csv, _execute_event_create, _reject_if_stale_confirmation, _verify_button_user,
)
from preprocessor.chatbot.drafts import _replace_buttons_with_status

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py once it has made the last of them, before any
# code of this module runs (chatbot.bind): the bot's own objects, never
# replaced after that.
BOUND = (
    "FRONTEND", "SCRIPT_DIR", "_drop_button_payload", "_event_failed_line",
    "_event_unchanged_since_card", "_recard_event_change", "_remote_llm_note",
    "_staged_button_payload",
)
FRONTEND = None
SCRIPT_DIR = None
_drop_button_payload = None
_event_failed_line = None
_event_unchanged_since_card = None
_recard_event_change = None
_remote_llm_note = None
_staged_button_payload = None


@app.action("approve_event")
def handle_approve_event(ev: "_chat.ActionEvent"):
    """Handle Create button click on calendar invite confirmation."""
    if not _verify_button_user(ev):
        return
    if _reject_if_stale_confirmation(ev, "event-create"):
        return

    value = _card_value(ev)
    try:
        thread_ts = value["thread_ts"]
        event_data = _staged_button_payload(value)
        ea_channel = value.get("ea_channel")
    except KeyError as e:
        log.error(f"Invalid button value: {e}")
        return

    dm_channel, message_ts = ev.card.channel, ev.card.id
    result_channel = ea_channel or dm_channel

    if not event_data:
        _replace_buttons_with_status(
            dm_channel, message_ts,
            ":x: I no longer have the details for that event, so I did not "
            "create it. Ask me to stage it again.")
        return

    _replace_buttons_with_status(dm_channel, message_ts, ":hourglass_flowing_sand: Creating event...")

    def _do_create():
        # See _do_send: the click owns no _active_threads key.
        _execute_event_create(result_channel, thread_ts, message_ts, event_data,
                              dm_channel=dm_channel)

    threading.Thread(target=_do_create, daemon=True).start()


@app.action("cancel_event")
def handle_cancel_event(ev: "_chat.ActionEvent"):
    """Handle Cancel button click on calendar invite."""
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
    _drop_button_payload(value.get("payload_ref") or "")
    _replace_buttons_with_status(dm_channel, message_ts, ":no_entry_sign: Event cancelled.")
    FRONTEND.post(
        channel=result_channel,
        thread_ts=thread_ts,
        text="What should I do instead?",
    )


# A reschedule that leaves the original occurrence behind is NOT swept
# from here. A compensating delete goes through the same gate as every
# other one: stage pending-event-delete.json for one event id, matched on
# seriesMasterId plus the exact original start, and let the user press
# Delete. Never a subject match, never graph_delete from this file.


def _execute_event_update(channel: str, thread_ts: str, confirm_msg_ts: str | None,
                           event_data: dict, *, dm_channel: str | None = None):
    """Execute token -> update-event pipeline. Called by button action handler.
    A Google account in `calendar` sends it to google_calendar_client with a
    token bound to the account, the event id and the guests the change
    names; otherwise it is Outlook."""
    import subprocess as sp
    confirm_channel = dm_channel or channel
    began = False          # the calendar step ran
    done = "rescheduled" if event_data.get("start") or event_data.get("end") else "changed"

    def not_the_same(why: str) -> bool:
        msg = (f":warning: Nothing was changed: {why}. A new card shows the event "
               f"as it is now.")
        if confirm_msg_ts:
            _replace_buttons_with_status(confirm_channel, confirm_msg_ts, msg)
        else:
            FRONTEND.post(channel=channel, thread_ts=thread_ts, text=msg)
        _recard_event_change("update", channel, thread_ts, event_data)
        return False

    try:
        event_id = event_data.get("event_id", "")
        google = str(event_data.get("calendar") or "")
        # The click acts only on the event its card showed: read it again
        # owner-side, and on any difference change nothing and post a new
        # card from the new read. Google holds the write to that read.
        same, why = _event_unchanged_since_card(event_data, google)
        if not same:
            return not_the_same(why)
        required = _csv(event_data.get("attendees") or "")
        optional = _csv(event_data.get("optional_attendees") or "")
        if google:
            from preprocessor import event_guests as _guests
            action = "update_google_event"
            confirm_id = _guests.confirm_key(google, event_id, required, optional)
        else:
            action, confirm_id = "update_event", event_id
        token_result = sp.run(
            ["python3", str(SCRIPT_DIR / "preprocessor" / "graph_actions.py"),
             "request-confirm", "--action", action,
             "--message-id", confirm_id, "--description", "User approved reschedule in chat"],
            capture_output=True, text=True, timeout=10, cwd=str(SCRIPT_DIR),
        )
        if not token_result.stdout.strip():
            stderr_hint = token_result.stderr.strip()[-200:] if token_result.stderr else "no output"
            raise RuntimeError(f"request-confirm returned empty output ({stderr_hint})")
        token_data = json.loads(token_result.stdout)
        token = token_data["token"]

        if google:
            cmd = [
                "python3", str(SCRIPT_DIR / "preprocessor" / "google_calendar_client.py"),
                "update-event", "--email", google, "--event-id", event_id,
                f"--confirm-token={token}",
            ]
            if event_data.get("subject"):
                cmd.extend(["--summary", event_data["subject"]])
            if event_data.get("event_version"):
                cmd.append(f"--if-version={event_data['event_version']}")
        else:
            cmd = [
                "python3", str(SCRIPT_DIR / "preprocessor" / "graph_actions.py"),
                "update-event", "--event-id", event_id,
                f"--confirm-token={token}",
            ]
            if event_data.get("subject"):
                cmd.extend(["--subject", event_data["subject"]])
        if required:
            cmd.extend(["--attendees", required])
        if optional:
            cmd.extend(["--optional-attendees", optional])
        if event_data.get("start"):
            cmd.extend(["--start", event_data["start"]])
        if event_data.get("end"):
            cmd.extend(["--end", event_data["end"]])
        if event_data.get("location"):
            cmd.extend(["--location", event_data["location"]])

        began = True
        result = sp.run(cmd, capture_output=True, text=True, timeout=30, cwd=str(SCRIPT_DIR))
        if not result.stdout.strip():
            stderr_hint = result.stderr.strip()[-200:] if result.stderr else "no output"
            raise RuntimeError(f"update-event returned empty output ({stderr_hint})")
        data = json.loads(result.stdout)

        if data.get("status") == "changed":
            return not_the_same("the event is not the same as when this card was posted")
        if data.get("status") in ("event_updated", "updated"):
            _remote_llm_note("note_event_outcome", "update", thread_ts, event_data, True)
            msg = (f":white_check_mark: Event {done} on {google}." if google
                   else f":white_check_mark: Event {done}.")
            if confirm_msg_ts:
                _replace_buttons_with_status(confirm_channel, confirm_msg_ts, msg)
            else:
                FRONTEND.post(channel=channel, thread_ts=thread_ts, text=msg)
            return True
        else:
            msg = _event_failed_line(done, data.get("error", ""), event_data, began)
            if confirm_msg_ts:
                _replace_buttons_with_status(confirm_channel, confirm_msg_ts, msg)
            else:
                FRONTEND.post(channel=channel, thread_ts=thread_ts, text=msg)
            return False

    except Exception as e:
        log.exception("Event reschedule failed")
        msg = _event_failed_line(done, e, event_data, began)
        if confirm_msg_ts:
            _replace_buttons_with_status(confirm_channel, confirm_msg_ts, msg)
        else:
            FRONTEND.post(channel=channel, thread_ts=thread_ts, text=msg)
        return False


def _execute_event_delete(channel: str, thread_ts: str, confirm_msg_ts: str | None,
                           event_data: dict, *, dm_channel: str | None = None):
    """Execute token -> delete-event pipeline. Called by button action handler.
    A Google account in `calendar` sends it to google_calendar_client with a
    token bound to the account and the event id; otherwise it is Outlook."""
    import subprocess as sp
    confirm_channel = dm_channel or channel
    began = False          # the calendar step ran
    try:
        event_id = event_data.get("event_id", "")
        google = str(event_data.get("calendar") or "")
        # The click acts only on the event its card showed: read it again
        # owner-side, and on any difference change nothing and post a new
        # card from the new read.
        same, why = _event_unchanged_since_card(event_data, google)
        if not same:
            msg = (f":warning: Nothing was changed: {why}. A new card shows the event "
                   f"as it is now.")
            if confirm_msg_ts:
                _replace_buttons_with_status(confirm_channel, confirm_msg_ts, msg)
            else:
                FRONTEND.post(channel=channel, thread_ts=thread_ts, text=msg)
            _recard_event_change("delete", channel, thread_ts, event_data)
            return False
        if google:
            action, confirm_id = "delete_google_event", f"{google}:{event_id}"
        else:
            action, confirm_id = "delete_event", event_id
        token_result = sp.run(
            ["python3", str(SCRIPT_DIR / "preprocessor" / "graph_actions.py"),
             "request-confirm", "--action", action,
             "--message-id", confirm_id, "--description", "User approved deletion in chat"],
            capture_output=True, text=True, timeout=10, cwd=str(SCRIPT_DIR),
        )
        if not token_result.stdout.strip():
            stderr_hint = token_result.stderr.strip()[-200:] if token_result.stderr else "no output"
            raise RuntimeError(f"request-confirm returned empty output ({stderr_hint})")
        token_data = json.loads(token_result.stdout)
        token = token_data["token"]

        if google:
            cmd = ["python3", str(SCRIPT_DIR / "preprocessor" / "google_calendar_client.py"),
                   "delete-event", "--email", google, "--event-id", event_id,
                   f"--confirm-token={token}"]
        else:
            cmd = ["python3", str(SCRIPT_DIR / "preprocessor" / "graph_actions.py"),
                   "delete-event", "--event-id", event_id, f"--confirm-token={token}"]
        began = True
        result = sp.run(cmd, capture_output=True, text=True, timeout=30, cwd=str(SCRIPT_DIR))
        if not result.stdout.strip():
            stderr_hint = result.stderr.strip()[-200:] if result.stderr else "no output"
            raise RuntimeError(f"delete-event returned empty output ({stderr_hint})")
        data = json.loads(result.stdout)

        if data.get("status") == "deleted":
            _remote_llm_note("note_event_outcome", "delete", thread_ts, event_data, True)
            msg = (f":white_check_mark: Event deleted from {google}." if google
                   else ":white_check_mark: Event deleted.")
            if confirm_msg_ts:
                _replace_buttons_with_status(confirm_channel, confirm_msg_ts, msg)
            else:
                FRONTEND.post(channel=channel, thread_ts=thread_ts, text=msg)
            return True
        else:
            msg = _event_failed_line("deleted", data.get("error", ""), event_data, began)
            if confirm_msg_ts:
                _replace_buttons_with_status(confirm_channel, confirm_msg_ts, msg)
            else:
                FRONTEND.post(channel=channel, thread_ts=thread_ts, text=msg)
            return False

    except Exception as e:
        log.exception("Event deletion failed")
        msg = _event_failed_line("deleted", e, event_data, began)
        if confirm_msg_ts:
            _replace_buttons_with_status(confirm_channel, confirm_msg_ts, msg)
        else:
            FRONTEND.post(channel=channel, thread_ts=thread_ts, text=msg)
        return False


@app.action("approve_event_update")
def handle_approve_event_update(ev: "_chat.ActionEvent"):
    """Handle Reschedule button click on event update confirmation."""
    if not _verify_button_user(ev):
        return
    if _reject_if_stale_confirmation(ev, "reschedule"):
        return

    value = _card_value(ev)
    try:
        thread_ts = value["thread_ts"]
        event_data = _staged_button_payload(value)
        ea_channel = value.get("ea_channel")
    except KeyError as e:
        log.error(f"Invalid button value: {e}")
        return

    dm_channel, message_ts = ev.card.channel, ev.card.id
    result_channel = ea_channel or dm_channel

    if not event_data:
        _replace_buttons_with_status(
            dm_channel, message_ts,
            ":x: I no longer have the details for that reschedule, so I "
            "changed nothing. Ask me to stage it again.")
        return

    _replace_buttons_with_status(dm_channel, message_ts, ":hourglass_flowing_sand: Changing the event...")

    def _do_update():
        # See _do_send: the click owns no _active_threads key.
        _execute_event_update(result_channel, thread_ts, message_ts, event_data,
                              dm_channel=dm_channel)

    threading.Thread(target=_do_update, daemon=True).start()


@app.action("cancel_event_update")
def handle_cancel_event_update(ev: "_chat.ActionEvent"):
    """Handle Cancel button click on event reschedule."""
    if not _verify_button_user(ev):
        return

    value = _card_value(ev)
    try:
        thread_ts = value["thread_ts"]
    except KeyError:
        return

    dm_channel, message_ts = ev.card.channel, ev.card.id
    _drop_button_payload(value.get("payload_ref") or "")
    _replace_buttons_with_status(dm_channel, message_ts, ":no_entry_sign: Cancelled. The event stays as it is.")


@app.action("approve_event_delete")
def handle_approve_event_delete(ev: "_chat.ActionEvent"):
    """Handle Delete button click on event deletion confirmation."""
    if not _verify_button_user(ev):
        return
    if _reject_if_stale_confirmation(ev, "event-delete"):
        return

    value = _card_value(ev)
    try:
        thread_ts = value["thread_ts"]
        event_data = _staged_button_payload(value)
        ea_channel = value.get("ea_channel")
    except KeyError as e:
        log.error(f"Invalid button value: {e}")
        return

    dm_channel, message_ts = ev.card.channel, ev.card.id
    result_channel = ea_channel or dm_channel

    if not event_data:
        _replace_buttons_with_status(
            dm_channel, message_ts,
            ":x: I no longer have the details for that event, so I deleted "
            "nothing. Ask me to stage it again.")
        return

    _replace_buttons_with_status(dm_channel, message_ts, ":hourglass_flowing_sand: Deleting event...")

    def _do_delete():
        # See _do_send: the click owns no _active_threads key.
        _execute_event_delete(result_channel, thread_ts, message_ts, event_data,
                              dm_channel=dm_channel)

    threading.Thread(target=_do_delete, daemon=True).start()


@app.action("cancel_event_delete")
def handle_cancel_event_delete(ev: "_chat.ActionEvent"):
    """Handle Cancel button click on event deletion."""
    if not _verify_button_user(ev):
        return

    value = _card_value(ev)
    try:
        thread_ts = value["thread_ts"]
    except KeyError:
        return

    dm_channel, message_ts = ev.card.channel, ev.card.id
    _drop_button_payload(value.get("payload_ref") or "")
    _replace_buttons_with_status(dm_channel, message_ts, ":no_entry_sign: Deletion cancelled.")
