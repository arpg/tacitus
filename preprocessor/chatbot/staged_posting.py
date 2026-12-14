"""Posting what a turn staged, the end of the claim protocol
(staged_claims.py): the thread a claimed action posts in, and the card or
the step for each kind of action (an event, a deferred send, a plugin's
card, a room, a publish, a browser step, a sign-in).

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import logging
from preprocessor.chatbot.staged_claims import (
    STAGED_ROUTING_KEYS, _remote_llm_note, _thread_channel,
)
from preprocessor.chatbot.send_cards import _post_schedule_send_confirmation
from preprocessor.chatbot.event_cards import (
    _announce_guestless, _create_guestless_event, _infer_online, _is_hold,
    _post_event_confirmation, _post_event_delete_confirmation, _post_event_update_confirmation,
    _repeat_fields,
)

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py once it has made the last of them, before any
# code of this module runs (chatbot.bind): the bot's own objects, never
# replaced after that.
BOUND = (
    "_google_signin_action", "_open_channel_action", "_owner_destination", "_post_browser_card",
    "_post_plugin_card", "_post_publish_card", "_rename_project_action",
)
_google_signin_action = None
_open_channel_action = None
_owner_destination = None
_post_browser_card = None
_post_plugin_card = None
_post_publish_card = None
_rename_project_action = None


def _staged_route(route: dict, channel: str, thread_ts: str | None) -> tuple:
    """(channel, thread_ts) a staged action posts in. A staged file is
    ea-bot space, so its routing keys are a request: a channel is taken only
    when it is one of the owner's own destinations (_owner_destination), and
    a thread only when it lies in the channel the post goes to (a key the
    web store holds in an owner destination moves the post there).
    Anything else is dropped with a warning, and the caller's channel and
    thread stand."""
    route = route if isinstance(route, dict) else {}
    r_ch = str(route.get("channel") or "")
    r_ts = str(route.get("thread_ts") or "")
    target = channel
    if r_ch and r_ch != channel:
        if not _owner_destination(r_ch):
            log.warning(f"staged action names channel {r_ch!r}, not one of the owner's; "
                        f"posting in {channel} instead")
            return channel, thread_ts
        target = r_ch
    if r_ts:
        head = _thread_channel(r_ts)
        if head is not None and head != target:
            if not r_ch and _owner_destination(head):
                target = head
            else:
                log.warning(f"staged action names thread {r_ts!r} outside {target}; "
                            f"dropped")
                r_ts = ""
    if r_ts:
        return target, r_ts
    return target, (thread_ts if target == channel else None)


def _post_staged_action(channel: str, thread_ts: str | None,
                        action: dict) -> None:
    """Post the :lock: block(s) for one claimed staged action.

    Shared by all three consumers so the mono lane, the resident lane and
    the sweeper cannot drift apart in what they render."""
    act = dict(action)
    act.pop("_mtime", None)
    channel, thread_ts = _staged_route(act.pop("_route", None) or {}, channel, thread_ts)
    kind = act.pop("action", "")
    for key in STAGED_ROUTING_KEYS:
        act.pop(key, None)
    if kind.startswith("event_"):
        _remote_llm_note("note_claude_staged", channel, thread_ts, {"action": kind, **act})
    if kind in ("event_create_multi", "event_create"):
        events = act.get("events", []) if kind == "event_create_multi" else [act]
        carded = [ev for ev in events if not _create_guestless_event(channel, thread_ts, ev)]
        if len(carded) < len(events):
            _announce_guestless(channel, thread_ts)
        kind = "event_create_multi" if carded else ""
        act = {"events": carded}
    if kind == "event_create_multi":
        for ev in act.get("events", []):
            _post_event_confirmation(
                channel, thread_ts,
                subject=ev.get("subject", ""),
                start=ev.get("start", ""),
                end=ev.get("end", ""),
                attendees=ev.get("attendees", ""),
                optional_attendees=ev.get("optional_attendees", ""),
                location=ev.get("location", ""),
                body=ev.get("body", ""),
                online=_infer_online(ev),
                repeat=_repeat_fields(ev),
                hold=_is_hold(ev),
                calendar=ev.get("calendar", ""),
                owner_allows=str(ev.get("owner_allows") or ""),
                conversation_id=str(ev.get("conversation_id") or ""),
                ledger_ids=ev.get("ledger_ids") or ())
    elif kind == "event_create":
        _post_event_confirmation(
            channel, thread_ts,
            subject=act.get("subject", ""),
            start=act.get("start", ""),
            end=act.get("end", ""),
            attendees=act.get("attendees", ""),
            optional_attendees=act.get("optional_attendees", ""),
            location=act.get("location", ""),
            body=act.get("body", ""),
            online=_infer_online(act),
            repeat=_repeat_fields(act),
            hold=_is_hold(act),
            calendar=act.get("calendar", ""),
            owner_allows=str(act.get("owner_allows") or ""),
            conversation_id=str(act.get("conversation_id") or ""),
            ledger_ids=act.get("ledger_ids") or ())
    elif kind == "event_update":
        _post_event_update_confirmation(
            channel, thread_ts,
            event_id=act.get("event_id", ""),
            subject=act.get("subject", ""),
            new_start=act.get("start", ""),
            new_end=act.get("end", ""),
            attendees=act.get("attendees", ""),
            optional_attendees=act.get("optional_attendees", ""),
            location=act.get("location", ""),
            original_start=act.get("original_start", ""),
            calendar=act.get("calendar", ""))
    elif kind == "event_delete":
        _post_event_delete_confirmation(
            channel, thread_ts,
            event_id=act.get("event_id", ""),
            subject=act.get("subject", ""),
            start=act.get("start", ""),
            end=act.get("end", ""),
            calendar=act.get("calendar", ""))
    elif kind == "schedule_send":
        _post_schedule_send_confirmation(
            channel, thread_ts,
            draft_id=act.get("draft_id", ""),
            send_after=act.get("send_after", ""),
            description=act.get("description", ""),
            ledger_id=act.get("ledger_id", ""))
    elif kind.startswith("plugin_card:"):
        for item in act.get("items", []):
            _post_plugin_card(channel, thread_ts, kind, item)
    elif kind == "open_channel":
        _open_channel_action(channel, thread_ts, act)
    elif kind == "rename_project":
        _rename_project_action(channel, thread_ts, act)
    elif kind == "publish":
        _post_publish_card(channel, thread_ts, act)
    elif kind == "browser":
        _post_browser_card(channel, thread_ts, act)
    elif kind == "google_signin":
        _google_signin_action(channel, thread_ts, act)


def _post_claimed_actions(channel: str, thread_ts: str | None,
                          actions: list[dict], label: str) -> None:
    """Post a batch, isolating failures so event 2 of 3 cannot swallow 3."""
    for action in actions:
        kind = action.get("action", "?")
        try:
            _post_staged_action(channel, thread_ts, action)
            log.info(f"Event action detected ({label}): {kind}")
        except Exception as e:
            log.error(f"{label}: failed to post {kind} confirmation: {e}")


# === end staged-action claim protocol =====================================
