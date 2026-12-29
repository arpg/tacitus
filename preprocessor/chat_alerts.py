"""
Chat alerts for the EA preprocessor, over chat_notify.

Posts scheduling requests and priority alerts WITHOUT invoking Claude.
post_to_chat and scheduling_channel_key delegate to chat_notify, which
holds the quiet-hours gate and routes by the configured chat frontend
(Slack incoming webhooks, or the web chat when configured). Callers:
run-agent.sh, run-plugin.sh, quiet_hours, sentinel, calendar_reconciler
and the plugins. slack_notifier, the old name of this module, is a shim
that plugins written before the rename still import.

This module carries the zero-token preprocessor alerts only.
"""

from typing import Optional

try:
    import chat_notify
except ImportError:
    from preprocessor import chat_notify

# The webhook file chat_notify reads: the owner-only private dir copy first,
# the ~/.ea/config copy only as a fallback. One lookup for every reader.
_webhooks_path = chat_notify._webhooks_path
WEBHOOKS_FILE = _webhooks_path()


def _load_webhooks() -> dict:
    return chat_notify._load_webhooks()


# Multi-post split marker. When this string appears in the text passed
# to post_to_chat, the text is split on the marker and each part is
# posted as its own top-level message (earlier parts land higher in
# scrollback). Skills that already emit the literal value keep working,
# so it must not be renamed.
SPLIT_MARKER = "---===FF_BRIEFING_SPLIT===---"


def post_to_chat(channel_key: str, text: str, blocks: Optional[list] = None,
                  priority: str = "normal", _bypass_quiet: bool = False,
                  diagnostic: bool = False, light: str = "", home: str = "",
                  conversation_id: str = "", message_id: str = "", notice: str = "") -> bool:
    """Post a message through chat_notify.post (debug-mode and quiet-hours
    gates, split, route by frontend). `diagnostic=True` marks one of the
    bot's own reports, posted only in debug mode; `light` names the alert
    the web chat's status light can carry (chat_notify.LIGHT_KINDS); `home`
    names a report the web chat's Home carries (chat_notify.HOME_KINDS).
    `conversation_id` and `message_id` name the mail a post is about: on
    the web chat it joins that conversation's thread (item_threads).
    `notice` names a system notice (system_notices.KINDS), which stops
    counting as unread once settled. Returns True on success, deferral, a
    diagnostic left out, an alert the light carries or a report Home
    carries, False on a real send failure."""
    return bool(chat_notify.post(channel_key, text, blocks=blocks, priority=priority,
                                 _bypass_quiet=_bypass_quiet, diagnostic=diagnostic, light=light,
                                 home=home, conversation_id=conversation_id,
                                 message_id=message_id, notice=notice))


# The old name of post_to_chat: plugins and their skills still call it.
post_to_slack = post_to_chat  # old name


def scheduling_channel_key() -> str:
    """Route scheduling output to the dedicated scheduling channel when it
    is configured, else fall back to the main EA channel."""
    return chat_notify.scheduling_channel_key()


def health_channel_key() -> str:
    """Route health and boundary checks to the health channel when it is
    configured, else fall back to the main EA channel."""
    return chat_notify.health_channel_key()


def notify_scheduling_requests(scheduling_data: list, availability: list):
    """Post scheduling requests to the scheduling channel (or main EA channel)."""
    if not scheduling_data:
        return

    for req in scheduling_data:
        if req.get("staged_event"):
            continue  # an accepted time: its thread and Create card come from the bot
        if req.get("kept_note"):
            post_to_chat(scheduling_channel_key(), f"📅 *Scheduling request*\n{req.get('description') or ''}")
            continue
        slot_text = "\n".join(
            f"  • {s['day']}: {s['start'][11:16]} – {s['end'][11:16]}"
            for s in availability[:8]
        )

        text = (
            f"📅 *Scheduling request from {req['from_name'] or req['from']}*\n"
            f"Subject: {req['subject']}\n"
            f"Received: {req['received'][:10]}\n"
            f"Preview: _{req['body_preview'][:200]}_\n\n"
            f"*Free slots (all calendars merged):*\n"
            f"{slot_text}\n\n"
            f"Claude will propose specific times and draft a response shortly."
        )
        post_to_chat(scheduling_channel_key(), text)


def _alert_reason(email: dict) -> str:
    """Why the alert fired, in plain words: the detector's own `reason`, or
    one built from the flags of a row from before it gave one."""
    if email.get("reason"):
        return str(email["reason"])
    try:
        import priority_alerts
    except ImportError:
        from preprocessor import priority_alerts
    trigs = ["vip"] * bool(email.get("is_vip")) + ["flag"] * bool(email.get("is_flagged"))
    return priority_alerts.reason(trigs) or ("it looks urgent" if email.get("is_urgent") else "")


def notify_priority_emails(priority_data: list):
    """Post priority alerts to #ea-assistant, each saying why it fired. On
    the web chat an alert about a mail conversation that already has a
    thread there (an earlier alert, a briefing's hand-off) goes into that
    thread, and an alert about a message the thread already carries posts
    nothing (item_threads). Each is recorded as a system notice
    (system_notices): once its mail is answered, archived or closed it
    stops counting as unread."""
    if not priority_data:
        return

    for email in priority_data:
        why = _alert_reason(email)
        # Mail kept private comes as code's fixed line (item_context.entry_view).
        text = (
            f"*New priority email*{': ' + why if why else ''}.\n{email.get('description') or ''}"
        ) if email.get("kept_note") else (
            f"*New priority email*{': ' + why if why else ''}.\n"
            f"From: {email['from_name'] or email['from']}\n"
            f"Subject: {email['subject']}\n"
            f"Received: {email['received'][:16].replace('T', ' ')}\n"
            f"Preview: _{email['body_preview'][:200]}_\n\n"
            f"Reply *draft* for a draft reply."
        )
        # Tag as urgent so it sorts to the top of the morning digest (and can
        # break through quiet hours if the user sets allow_urgent).
        post_to_chat("ea-assistant", text, priority="urgent",
                      conversation_id=email.get("conversation_id") or "",
                      message_id=email.get("message_id") or "", notice="priority")
