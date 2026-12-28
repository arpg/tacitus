"""The Send and Schedule cards: a draft read again while it is not there
yet, the card built and posted where it goes (in its conversation, or the
owner's DM with a pointer) and drawn again in place after a rewrite, an
error said in plain words; what a turn posted, for the check of a reply
that names a button; and the Gmail drafts the journal did not record.

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import contextvars
import json
import logging
import re
import subprocess
import sys
import time
from datetime import datetime
from preprocessor.chatbot.claude_run import _plain_mail_id
from preprocessor.chatbot.turn_prompt import _draft_events
from preprocessor.chatbot.cards import (
    _card_ref, _card_summary, _mail_client_name, _post_card, _schedule_card, _send_card,
)
from preprocessor.chatbot.replies import _reply_scheduled, _reply_taps_only
from preprocessor.chatbot.send import _format_send_after
from preprocessor.chatbot.drafts import (
    _ERROR_ID_RE, _ERROR_URL_RE, _draft_confirmation_state, _load_draft_confirms,
    _note_draft_confirmation, _send_error_is_missing, _set_draft_fingerprint,
)
from preprocessor.chatbot.sched_preflight import _scheduling_preflight
from preprocessor.chatbot.draft_reads import _fetch_draft_body
from preprocessor.chatbot.dash_rewrite import _run_post_draft_hook

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py when it imports this module (chatbot.bind):
# the bot's own objects, made once at its start and never replaced.
BOUND = ("FRONTEND", "OWNER_USER_ID", "SCRIPT_DIR", "_GMAIL_ACCOUNT", "_PS")
FRONTEND = None
OWNER_USER_ID = None
SCRIPT_DIR = None
_GMAIL_ACCOUNT = None
_PS = None


# The owner reads a plain reason for an error (_plain_error); the log keeps
# the raw text.
_ERROR_LIMITED = ("429", "throttl", "too many requests", "rate limit")
_ERROR_SIGNED_OUT = ("401", "unauthori", "invalidauthenticationtoken", "sign in again",
                     "invalid_grant", "no gmail credentials")
_ERROR_NO_ANSWER = ("timeout", "timed out", " 500", " 502", " 503", " 504",
                    "unavailable", "connection", "mediator", "expecting value")


def _plain_error(error, client: str = "Outlook") -> str:
    """What failed, in a few plain words, from an error a mail or calendar
    call gave: never an address or an id. A kind it knows (not found,
    limited, signed out, no answer) is named; any other text is kept
    without its addresses and ids. A program that ran past its time is no
    answer; its command line is not read."""
    if isinstance(error, subprocess.TimeoutExpired):
        return f"{client} did not answer"
    if isinstance(error, BaseException):
        error = str(error)
    blob = json.dumps(error) if not isinstance(error, str) else error
    text = _ERROR_ID_RE.sub("", _ERROR_URL_RE.sub("", blob))
    low = f" {text.lower()}"
    if _send_error_is_missing(blob):
        return f"{client} did not find it"
    if any(s in low for s in _ERROR_LIMITED):
        return f"{client} is limiting requests for now"
    if any(s in low for s in _ERROR_SIGNED_OUT):
        return f"the {client} sign-in needs you"
    if any(s in low for s in _ERROR_NO_ANSWER):
        return f"{client} did not answer"
    text = " ".join(text.split()).strip(" :;,.")[:160]
    return text or f"{client} gave an error"


def _calendar_name(event_data: dict) -> str:
    """The calendar a staged event goes to, as a failure line names it."""
    return "Google Calendar" if (event_data or {}).get("calendar") else "Outlook"


def _event_failed_line(done: str, error, event_data: dict, began: bool) -> str:
    """What a card says when an event's create, move or delete failed; `done`
    is "created", "rescheduled", "changed" or "deleted". Once the calendar
    step ran (`began`), only an answer that gives a reason is proof that nothing
    changed: an exception (no answer, or one that cannot be read), an answer
    with no reason and a time-out in the reason are not."""
    client = _calendar_name(event_data)
    why = _plain_error(error, client)
    if began and (not error or isinstance(error, BaseException)
                  or why == f"{client} did not answer"):
        return (f":warning: I got no clear answer, so the event may have been {done}. "
                "Look in your calendar before you try again.")
    return f":x: Not {done}: {why}. Ask me to try again."


def _is_draft_read_error(error) -> bool:
    """True for preflight's own line that it could not read the draft
    (graph_actions preflight-check), which carries the raw Graph error."""
    return str(error or "").startswith("Could not fetch draft")


def _preflight_error_lines(errors, email_system: str = "outlook") -> list[str]:
    """Preflight's errors as the owner reads them: its checks on the draft
    as they are, and a read of the draft that failed as one plain reason."""
    client = _mail_client_name(email_system)
    out = []
    for e in errors or []:
        if not _is_draft_read_error(e):
            out.append(str(e))
        elif _send_error_is_missing(e):
            out.append(f"{client} did not find this draft. It may be sent or deleted already.")
        else:
            out.append(f"The draft could not be read: {_plain_error(e, client)}.")
    return out


# A draft read right after the draft was made can miss it: Outlook answered
# 404 for drafts made a moment before (36 posts of that error in one day).
# The card's read tries again after each of these waits, while the error
# says the draft is not there.
DRAFT_READ_RETRY_S = (1.0, 2.0, 4.0)


def _read_draft_again(draft_id: str, email_system: str, gmail_email: str,
                      draft: dict) -> dict:
    """The draft read again after a read that missed (`draft` holds its
    error), once after each wait of DRAFT_READ_RETRY_S while the error says
    the draft is not there; the last read."""
    for wait in DRAFT_READ_RETRY_S:
        if "error" not in draft or not _send_error_is_missing(draft["error"]):
            break
        time.sleep(wait)
        draft = _fetch_draft_body(draft_id, email_system=email_system,
                                  gmail_email=gmail_email)
    return draft


# A turn that stopped on an error of the bot's own: the error goes to the
# log, and the thread gets what failed and what to do.
TURN_FAILED_LINE = (":warning: Something went wrong on my side, so this turn stopped "
                    "before a reply. Ask me again.")


def _draft_read_failed_line(error, email_system: str = "outlook") -> str:
    """The one line a thread gets when a new draft could not be read for its
    Send card: what failed and what to do, never an address or an id."""
    client = _mail_client_name(email_system)
    if _send_error_is_missing(error):
        return (f":warning: {client} did not find the draft I just made, so it has no "
                "Send card. Look for it in your Drafts folder, or ask me to try again.")
    return (f":warning: The draft I just made has no Send card: {_plain_error(error, client)}. "
            "Ask me to try again in a minute.")


def _unsure_warning(draft_id: str) -> str:
    """The line on a new card for a draft whose last send had no clear
    answer (`unsure` on its registry row, or by the record of its scheduled
    send); '' for every other draft."""
    return ((":warning: The last try to send this got no clear answer, so it may have gone "
             "out. Look in Sent first.")
            if (_load_draft_confirms().get(draft_id) or {}).get("unsure")
            or _reply_scheduled(draft_id)[0] == "unsure" else "")


def _build_send_confirmation(channel: str, thread_ts: str, draft_id: str,
                             email_system: str = "outlook",
                             gmail_email: str = "") -> tuple:
    """(card, None) for a draft's :lock: Send card, or (None, err).

    Split out of _post_send_confirmation so the same card can be updated
    onto a block that is already up: a body the bot rewrote
    after posting must not leave the reviewed text and the sent text
    different.
    """
    draft = _fetch_draft_body(draft_id, email_system=email_system,
                              gmail_email=gmail_email)
    if "error" in draft:
        draft = _read_draft_again(draft_id, email_system, gmail_email, draft)
    if "error" in draft:
        return None, draft["error"]

    # Send-time scheduling preflight: validate any proposed meeting times
    # in the body against the LIVE calendar (catches model-fabricated
    # slots and solver options gone stale since propose-meeting).
    sched_warning = ""
    if email_system == "outlook":
        try:
            sched_warning = _scheduling_preflight(
                draft.get("body", ""), ",".join(x for x in (draft.get("to", ""), draft.get("cc", "")) if x))
            if sched_warning:
                log.info("scheduling preflight flagged proposed time(s) "
                         "on draft confirmation")
        except Exception as e:
            log.warning(f"scheduling preflight wrapper failed: {e}")

    # A link that goes through a redirect wrapper (the Gmail connector's
    # google.com/url?q=, a pasted calendar or SafeLinks link) reaches the
    # recipient as the wrapper.
    link_warning = draft.get("link_warning", "")
    if link_warning:
        log.info(f"redirect links on draft ...{draft_id[-12:]}: "
                 f"{len(draft.get('redirects') or [])}")
    warning = "\n".join(w for w in (_unsure_warning(draft_id), sched_warning, link_warning) if w)
    return _send_card(channel, thread_ts, draft_id, draft, warning,
                      email_system, gmail_email), None


def _post_send_confirmation(channel: str, thread_ts: str, draft_id: str,
                            email_system: str = "outlook",
                            gmail_email: str = "",
                            what: str = "The Send button for this draft",
                            keep_drafted: bool = False,
                            edited_in_card: bool = False):
    """Post the :lock: confirmation block where it goes (_card_home): as a
    DM to the owner, or in the conversation that asked for it on the web
    chat with Where you answer set to in the conversation. The button value
    includes the original channel, so a result posts back to the right
    thread where the card is not.

    email_system: "outlook" or "gmail"
    gmail_email: required for Gmail (e.g., "you@gmail.com")
    keep_drafted, edited_in_card: the card shows text that is not the
    assistant's (_note_draft_confirmation).
    """
    card, err = _build_send_confirmation(
        channel, thread_ts, draft_id, email_system, gmail_email)
    if card is None:
        log.warning(f"no Send card for draft ...{draft_id[-12:]}: {err}")
        # A rewrite that deleted the draft gave its new draft a card of its own.
        if _send_error_is_missing(err) and draft_id in _draft_events.known_draft_ids(("deleted",)):
            log.info(f"draft ...{draft_id[-12:]} was deleted after it was made; no line posted")
            return
        FRONTEND.post(channel=channel, thread_ts=thread_ts,
                      text=_draft_read_failed_line(err, email_system))
        return

    # The conversation that asked for it, or the owner's DM, top level
    # (_card_home).
    confirm_channel, card_thread = _card_home(channel, thread_ts, what)
    if not confirm_channel:
        return None
    confirm_ts = _post_card(confirm_channel, card, thread_ts=card_thread).id

    # Registry: this draft now HAS live buttons, and the content they send
    # is the content this card shows.
    _note_draft_confirmation(draft_id, confirm_channel, confirm_ts,
                             channel, thread_ts,
                             email_system=email_system, gmail_email=gmail_email,
                             fingerprint=getattr(card, "content_fingerprint", "") or "",
                             summary=_card_summary(card),
                             drafted_body=getattr(card, "body", None),
                             keep_drafted=keep_drafted, edited_in_card=edited_in_card)
    _note_run_post("send")
    if not card_thread:
        _post_dm_breadcrumb(channel, thread_ts, confirm_channel, confirm_ts, what)
    return confirm_channel, confirm_ts


def _refresh_send_confirmation(draft_id: str) -> bool:
    """Re-render a LIVE :lock: block so it shows the body and the files
    that will be sent.

    The em-dash rewrite, a revision or an attachment swap edits the draft
    AFTER the block may already be up.
    The reviewed text and the sent text must be the same text, so the block
    is updated in place: same message, same buttons, new body.
    Returns True if a block was refreshed.
    """
    entry = _load_draft_confirms().get(draft_id or "") or {}
    if entry.get("status") != "live" or not entry.get("message_ts"):
        return False
    channel = entry.get("channel") or ""
    if not channel:
        return False
    card, err = _build_send_confirmation(
        entry.get("ea_channel") or channel, entry.get("thread_ts"), draft_id,
        email_system=entry.get("email_system") or "outlook",
        gmail_email=entry.get("gmail_email") or "")
    if card is None:
        log.warning(f"could not refresh :lock: block for "
                    f"...{draft_id[-12:]}: {err}")
        return False
    try:
        FRONTEND.update_card(_card_ref(channel, entry["message_ts"]), card)
    except Exception as e:
        log.warning(f"update of the :lock: block failed for "
                    f"...{draft_id[-12:]}: {e}")
        return False
    # The block now shows the new content, so its buttons send that.
    _set_draft_fingerprint(draft_id, entry["message_ts"],
                           getattr(card, "content_fingerprint", "") or "",
                           _card_summary(card), drafted_body=getattr(card, "body", None))
    log.info(f"Refreshed the :lock: block for ...{draft_id[-12:]} after a "
             f"draft rewrite")
    return True


def _post_schedule_send_confirmation(channel: str, thread_ts: str | None,
                                     draft_id: str, send_after: str,
                                     description: str = "",
                                     ledger_id: str = ""):
    """Post the :lock: Schedule/Cancel block for one staged deferred send.

    Shows the same draft preview as an immediate send (recipients, subject,
    body) plus the time it would fire. Everything that can be checked before
    a human looks at it is checked here, because a refusal now is cheaper
    than a queue entry that silently never fires."""
    if not draft_id or not send_after:
        FRONTEND.post(
            channel=channel, thread_ts=thread_ts,
            text=":warning: A scheduled send was staged without a draft_id "
                 "or send_after, so I could not post a Schedule button.")
        return
    if not _plain_mail_id(draft_id):
        FRONTEND.post(
            channel=channel, thread_ts=thread_ts,
            text=":warning: A scheduled send was staged with a draft_id that is not "
                 "a plain draft id, so I did not post a Schedule button.")
        return
    try:
        when_dt = datetime.fromisoformat(send_after)
    except (TypeError, ValueError):
        FRONTEND.post(
            channel=channel, thread_ts=thread_ts,
            text=f":warning: Cannot schedule a send for {send_after!r}: that "
                 f"is not an ISO datetime (e.g. 2026-04-21T09:00).")
        return
    if when_dt <= datetime.now(when_dt.tzinfo):
        FRONTEND.post(
            channel=channel, thread_ts=thread_ts,
            text=f":warning: {send_after} is in the past, so I did not post a "
                 f"Schedule button. Give me a future time, or say send now.")
        return
    if re.fullmatch(r"r-?\d{6,}", draft_id):
        # The queue sends through graph_client.send_draft, which is Outlook
        # only. Say so instead of failing at fetch time with a Graph 404.
        FRONTEND.post(
            channel=channel, thread_ts=thread_ts,
            text=":warning: Deferred sends work for Outlook drafts only. "
                 "Send the Gmail draft now, or recreate it in Outlook.")
        return

    draft = _fetch_draft_body(draft_id)
    if "error" in draft:
        FRONTEND.post(
            channel=channel, thread_ts=thread_ts,
            text=f":warning: Could not fetch the draft to schedule: "
                 f"{draft['error']}")
        return

    # Same send-time scheduling preflight as an immediate send: a proposed
    # meeting time that is stale now will be staler when this fires.
    sched_warning = ""
    try:
        sched_warning = _scheduling_preflight(
            draft.get("body", ""), ",".join(x for x in (draft.get("to", ""), draft.get("cc", "")) if x))
    except Exception as e:
        log.warning(f"scheduling preflight wrapper failed: {e}")

    when = _format_send_after(send_after)
    confirm_channel, card_thread = _card_home(channel, thread_ts,
                                              "The Schedule button for this draft")
    if not confirm_channel:
        return

    warning = "\n".join(w for w in (_unsure_warning(draft_id), sched_warning,
                                    draft.get("link_warning", "")) if w)
    card = _schedule_card(channel, thread_ts, draft_id, draft, send_after, when,
                          description, ledger_id, warning)
    confirm_ts = _post_card(confirm_channel, card, thread_ts=card_thread).id

    _note_run_post("schedule")
    if not card_thread:
        _post_dm_breadcrumb(channel, thread_ts, confirm_channel, confirm_ts,
                            "The Schedule button for this draft")
    # The draft HAS live buttons now, so a revision in the same turn must not
    # also post an immediate Send block for it. The Schedule click queues
    # only the content this card shows.
    _note_draft_confirmation(draft_id, confirm_channel, confirm_ts,
                             channel, thread_ts,
                             fingerprint=draft.get("fingerprint", "") or "",
                             summary=_card_summary(card),
                             drafted_body=getattr(card, "body", None))


def _resolve_dm_channel() -> str | None:
    """Open a DM with the owner for confirmation delivery."""
    return FRONTEND.dm_channel(OWNER_USER_ID or "") or None


# What THIS run posted: every confirmation poster appends a kind. One list
# per dispatch thread (a ContextVar, so concurrent dispatches never share
# one), read once after detection to compare against the reply text.
_RUN_POSTS: "contextvars.ContextVar" = contextvars.ContextVar("ea_run_posts", default=None)


def _begin_run_tally() -> None:
    _RUN_POSTS.set([])


def _note_run_post(kind: str) -> None:
    lst = _RUN_POSTS.get(None)
    if isinstance(lst, list):
        lst.append(kind)


def _run_posts() -> list:
    return list(_RUN_POSTS.get(None) or [])


def _scrub_turn_reply(channel: str, text: str) -> str:
    """A turn's reply as it is posted: a clause that says where a card's
    button is goes, since the bot's own pointer says it once
    (style_guard.strip_card_pointers); in a DM that takes button presses
    only (the web chat's Action requests, where the reply shows on the
    request) no script or mail verb names and no full ids either
    (style_guard.plain_turn_text). A reply that would be left empty stays
    as it was. Never raises."""
    try:
        from preprocessor.style_guard import plain_turn_text, strip_card_pointers
        out, n = strip_card_pointers(text)
        if _reply_taps_only() and FRONTEND.is_dm(channel):
            out, k = plain_turn_text(out)
            n += k
        if n:
            log.info(f"turn reply: {n} pointer or tool phrase(s) taken out")
        return out if out.strip() else text
    except Exception as e:
        log.warning(f"turn reply scrub skipped: {e}")
        return text


def _warn_if_button_promised(channel: str, thread_ts: str | None,
                             reply_text: str, label: str) -> bool:
    """The reply names a button the run never posted: say so in the thread.

    Runs after every lane's detection. A silent miss (a draft the detectors
    did not see, or a block that went to another thread) becomes one
    visible line the user can act on. Returns True when it warned."""
    from preprocessor import button_promises as _bp
    if _run_posts() or not _bp.promised(reply_text):
        return False
    log.warning(f"{label}: reply names a button but this turn posted no "
                f"confirmation (thread {thread_ts})")
    try:
        FRONTEND.post(channel=channel, thread_ts=thread_ts or None,
                      text=_bp.WARNING)
    except Exception as e:
        log.warning(f"promise warning post failed: {e}")
    return True


# Where a card that lives in a conversation is, as the pointer from another
# conversation names it (thread_state.POINTER_PLACES reads the same words).
CARD_IN_CONVERSATION = "its conversation"


def _post_dm_breadcrumb(ea_channel: str, thread_ts: str | None, dm_channel: str,
                        dm_ts: str | None, what: str) -> None:
    """One line in the originating thread pointing at the block in the DM.

    A :lock: block delivered to the owner's DM (the review surface) leaves
    this line in the thread where the request was made, or a reply that
    says "click Send" points at nothing. Skipped when there is no thread
    (a channel-root or cron draft's card is in the DM already) and when
    the request was made in the DM itself. A card that lives in a
    conversation (_card_home) gets this line only in another conversation
    (a revision asked for elsewhere), naming CARD_IN_CONVERSATION."""
    if not thread_ts or not dm_channel or not ea_channel:
        return
    in_dm = not _cards_in_thread() or FRONTEND.is_dm(dm_channel)
    if in_dm and ea_channel == dm_channel:
        return
    link = ""
    if dm_ts:
        try:
            link = FRONTEND.permalink(dm_channel, dm_ts) or ""
        except Exception as e:
            log.debug(f"permalink lookup failed: {e}")
    # The place by the front end's name for it: "your DM" on Slack,
    # "Action requests" on the web chat (prompt strings, `card_place`).
    place = _PS['card_place'] if in_dm else CARD_IN_CONVERSATION
    text = f":lock: {what} is in {place}" + (f": <{link}|open it>" if link else ".")
    try:
        # unfurl OFF: a permalink to a message unfurls as a copy of that
        # message, buttons included and clickable. A click on the copy edits
        # the breadcrumb, not the block in the DM, and can consume the staged
        # payload, so the real buttons stay live and then fail. The pointer
        # is a plain link.
        FRONTEND.post(channel=ea_channel, thread_ts=thread_ts, text=text, unfurl=False)
    except Exception as e:
        log.warning(f"breadcrumb post failed: {e}")


def _owner_card_channel(channel: str, thread_ts: str | None, what: str) -> str | None:
    """The owner's DM, where a :lock: card goes unless the web chat keeps
    it in the conversation that asked for it (_card_home: every place there
    holds the owner and the bot alone). A card carries the full draft or
    event and its buttons, and a Slack thread it was asked from can hold
    other people. With no owner DM (no owner id set) it posts one line in
    the thread naming the setting, and returns None."""
    dm_channel = _resolve_dm_channel()
    if dm_channel:
        return dm_channel
    log.error(f"no DM with the owner: {what} was not posted (set the owner id)")
    try:
        FRONTEND.post(channel=channel, thread_ts=thread_ts or None,
                      text=f":warning: {what} was not posted: the bot has no DM with the "
                           f"owner. Set slack.owner_user_id in "
                           f"~/.ea-private/chat.json and restart the bot.")
    except Exception as e:
        log.warning(f"no-DM notice failed: {e}")
    return None


def _cards_in_thread() -> bool:
    """Where you answer: in the conversation (the web chat's setting,
    ChatFrontend.cards_in_thread). Slack and shadow mode never."""
    return bool(getattr(FRONTEND, "cards_in_thread", False))


def _card_home(channel: str, thread_ts: str | None, what: str) -> tuple:
    """(channel, thread) where a :lock: card goes. With cards in the
    conversation (_cards_in_thread) a card asked for in a conversation (a
    thread of the EA channel, the Scheduling channel or a project room,
    every one the owner's and the bot's alone on the web chat) goes in that
    conversation, under the reply, and no pointer is needed. A card from no
    conversation (a cron run, the reply queue's tick, a plugin's job), from
    the DM, or from a thread the store does not hold goes to the owner's
    DM, top level, as before: (dm, None). (None, None) with no DM
    (_owner_card_channel)."""
    if _cards_in_thread() and channel and thread_ts and not FRONTEND.is_dm(channel):
        try:
            info = FRONTEND.channel_info(channel)
            here = info.exists and not info.is_archived \
                and bool(FRONTEND.thread_replies(channel, thread_ts, 1))
        except Exception as e:
            log.warning(f"{what}: its conversation could not be read, so the card goes to the DM: {e}")
            here = False
        if here:
            return channel, thread_ts
    return _owner_card_channel(channel, thread_ts, what), None


def _deliver_confirmation(channel: str, thread_ts: str | None,
                          card: "_chat.ConfirmationCard", what: str, kind: str) -> tuple:
    """Post a :lock: card where it goes (_card_home): in the conversation
    that asked for it, or in the owner's DM with the pointer left in the
    thread. Tally it for the promise check. Returns (confirm_channel,
    confirm_ts), or (None, None) when there is no owner DM for a card that
    goes there (_owner_card_channel)."""
    card_channel, card_thread = _card_home(channel, thread_ts, what)
    if not card_channel:
        return None, None
    confirm_ts = _post_card(card_channel, card, thread_ts=card_thread).id
    _note_run_post(kind)
    if not card_thread:
        _post_dm_breadcrumb(channel, thread_ts, card_channel, confirm_ts, what)
    return card_channel, confirm_ts


def _post_new_draft(channel: str, thread_ts: str | None, draft_id: str,
                    system: str = "outlook", gmail_email: str = "") -> bool:
    """Hook, then the :lock: Send block, for one newly detected draft of
    either mail system. Returns True when the block was posted."""
    if system == "gmail" and not gmail_email:
        gmail_email = _GMAIL_ACCOUNT
    try:
        _run_post_draft_hook(draft_id, channel, thread_ts, email_system=system)
    except Exception as e:
        log.warning(f"post-draft hook failed: {e}")
    try:
        _post_send_confirmation(channel, thread_ts, draft_id,
                                email_system=system, gmail_email=gmail_email)
        return True
    except Exception as e:
        log.error(f"Failed to post send confirmation ({system}): {e}")
        return False


def _gmail_drafts_since(started: float) -> list:
    """Ids of the primary Gmail account's drafts newer than `started`. A read
    the bot runs as the owner (it holds the token); the last-resort detector for a
    draft the Gmail MCP created."""
    import subprocess as sp
    if not _GMAIL_ACCOUNT or not started:
        return []
    try:
        r = sp.run([sys.executable, str(SCRIPT_DIR / "preprocessor" / "gmail_client.py"),
                    "list-drafts", "--email", _GMAIL_ACCOUNT, "--max-results", "10",
                    "--since", str(max(0.0, started - 5))],
                   capture_output=True, text=True, timeout=60, cwd=str(SCRIPT_DIR))
        data = json.loads(r.stdout or "{}")
        return [d.get("draft_id") for d in data.get("drafts", []) if d.get("draft_id")]
    except Exception as e:
        log.warning(f"gmail list-drafts fallback failed: {e}")
        return []


def _post_unjournalled_gmail_drafts(channel: str, thread_ts: str | None, ids: list,
                                    *, called_gmail_tool: bool, run_started: float,
                                    label: str) -> int:
    """Send blocks for Gmail drafts the journal did not record.

    `ids` are the candidates read from tool results and reply text. When
    the run called a Gmail draft tool and none was read, the account's
    drafts newer than the run are the fallback. Any id the confirmation
    registry already knows (posted by the journal path this turn, or by an
    earlier turn) is skipped, so a draft gets exactly one block."""
    seen: list = []
    for gid in ids or []:
        if gid and gid not in seen:
            seen.append(gid)
    if called_gmail_tool and not seen:
        seen = _gmail_drafts_since(run_started)
        if seen:
            log.info(f"Gmail draft(s) found by list-drafts ({label}): {len(seen)}")
    posted = 0
    for gid in seen:
        if _draft_confirmation_state(gid):
            continue
        log.info(f"Gmail draft detected ({label}): ...{gid[-20:]}")
        if _post_new_draft(channel, thread_ts, gid, "gmail", _GMAIL_ACCOUNT):
            posted += 1
    return posted
