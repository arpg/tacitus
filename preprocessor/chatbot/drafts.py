"""The draft-confirmation registry and the ledger rows a send settles: per
draft, whether a Send card with live buttons is up and the fingerprint of
what it shows, claimed by one press; the drafts a run made, revised or
deleted given their send path again; the rows a sent or handled draft
closes or proposes, with the outcome's one line in its conversation; and
the check, after a turn, of the closes it made on the owner's word.

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import json
import logging
import re
import threading
import time
from datetime import datetime, timezone
from preprocessor import atomic_io as _atomic, chat as _chat
from preprocessor.chatbot.turn_prompt import _draft_events, _owner_staged
from preprocessor.chatbot.cards import _card_ref, _card_short
from preprocessor.chatbot.private_state import _private_state

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py once it has made the last of them, before any
# code of this module runs (chatbot.bind): the bot's own objects, never
# replaced after that.
BOUND = (
    "FRONTEND", "MAX_CONFIRM_AGE_HOURS", "OWNER_USER_ID", "SCRIPT_DIR", "_CARDS",
    "_GMAIL_ACCOUNT", "_build_send_confirmation", "_ledger_cli", "_one_list",
    "_post_dm_breadcrumb", "_post_new_draft", "_post_send_confirmation",
    "_refresh_send_confirmation", "_replaced_card_line", "_reply_draft_carded",
)
FRONTEND = None
MAX_CONFIRM_AGE_HOURS = None
OWNER_USER_ID = None
SCRIPT_DIR = None
_CARDS = None
_GMAIL_ACCOUNT = None
_build_send_confirmation = None
_ledger_cli = None
_one_list = None
_post_dm_breadcrumb = None
_post_new_draft = None
_post_send_confirmation = None
_refresh_send_confirmation = None
_replaced_card_line = None
_reply_draft_carded = None


# ---------------------------------------------------------------------------
# Draft-confirmation registry
# ---------------------------------------------------------------------------
# Interactive buttons are the primary approval method. This registry says,
# per draft id, whether a confirmation block with LIVE buttons exists, so a
# revised draft always has a send path: Cancel and the 48h stale guard both
# replace a block with a status line, and without this the revision would
# have no button at all.
#   live     — buttons are up; an update must NOT post a duplicate
#   sending  - a press claimed it and has no result yet
#   deleting - No reply needed claimed it: its draft is being deleted, and
#              no press sends it. `was` is the status a failed delete gives back
#   retired  — buttons were replaced but the draft is still pending
#              (Cancel, stale rejection, a failed send) -> repost on update
#   consumed — sent, scheduled or deleted -> never repost; that draft id
#              is finished
#
# `sent` is True on a `consumed` row whose mail is known to have gone out:
# the send said so, his own mail was found in the thread, or he said that he
# sent it. `sent_at` beside it is the mail's own time (UTC), when that was
# read. A row without `sent` (deleted, scheduled for later) never reads as
# sent (home_items.sent_of, replies._reply_state).
#
# `answered` is True on a `retired` row whose thread the owner answered
# himself in the mail program while the draft stayed in Drafts
# (draft_sweeps._retire_answered_in_mail), `answered_at` is that mail's time
# (epoch) and `answered_conv` its mail conversation: Home asks for no reply
# there until the other side writes again (home_items.sent_of).
# `answered_by_send` says that another draft of the thread went out from
# here, so the mail may be that one. A new card starts without them.
#
# Each row also holds `fingerprint`: the content fingerprint
# (draft_fingerprint.py) of the draft as the live card shows it, computed
# here, owner-side, from the bot's own read of the draft. A click sends only
# when a fresh read still has that fingerprint, and the send token carries
# it to the send verb, which checks it once more right before the send.
#
# The card refresh after a revision follows the draft-events journal, which
# the resident can write and can leave silent. The journal only keeps the
# card current; it is not the guard. The fingerprint check at click time is
# the guard: a draft changed with no journal record (or a forged one) still
# fails the check, and the owner gets a new card instead of a send.
_DRAFT_CONFIRMS = _private_state("draft-confirmations.json")
_draft_confirm_lock = threading.Lock()
_DRAFT_CONFIRM_RETENTION_S = 7 * 24 * 3600


def _load_draft_confirms() -> dict:
    try:
        data = json.loads(_DRAFT_CONFIRMS.read_text())
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_draft_confirms(data: dict) -> None:
    try:
        cutoff = time.time() - _DRAFT_CONFIRM_RETENTION_S
        data = {k: v for k, v in data.items()
                if float(v.get("posted_at") or 0) >= cutoff}
        _atomic.write_json(_DRAFT_CONFIRMS, data, mode=0o600)
    except Exception as e:
        log.warning(f"draft-confirmation registry write failed: {e}")


def _owner_draft_rows(draft_id: str) -> list[str]:
    """The rows the owner's record says a draft delivers: its `--ledger-id`
    on a draft verb an owner process ran (draft_events.owner_ledger_ids,
    written by the mediator's child or the bot, never by the resident), then
    the rows of the item its turn was about (draft_events.bound_ledger_ids,
    item_drafts). [] when there are none or the record cannot be read."""
    if not draft_id:
        return []
    try:
        from preprocessor import draft_events as _de
        named = list(_de.owner_ledger_ids(draft_id))
        return named + [lid for lid in _de.bound_ledger_ids(draft_id) if lid not in named]
    except Exception as e:
        log.warning(f"the owner's record of draft ...{draft_id[-12:]} is unreadable: {e}")
        return []


def _note_draft_confirmation(draft_id: str, confirm_channel: str,
                             confirm_ts: str | None, ea_channel: str,
                             thread_ts: str | None,
                             email_system: str = "outlook",
                             gmail_email: str = "",
                             fingerprint: str = "",
                             summary: dict | None = None,
                             drafted_body: str | None = None,
                             keep_drafted: bool = False,
                             edited_in_card: bool = False) -> None:
    """Record that a :lock: block with live buttons now exists for a draft.

    email_system/gmail_email are stored so a later read of the draft that
    has only its id (a refresh of the block, an edit) still routes to the
    right client. `fingerprint` is the content fingerprint of what the
    block shows; a row without one never sends (the click re-cards).
    `summary` is the recipients and subject the block shows
    (_card_summary), which a later turn in the thread is told
    (_side_drafts_note).

    `drafted_body` is the body the block shows. The row keeps it as the
    drafted body of the send record (send_record.hold, hashes only) when
    it is the assistant's text; `keep_drafted` (the owner's edit in the
    card, `edited_in_card`, or a change made outside the card) and a body
    with the fingerprint of his edit keep the drafted body the row had."""
    if not draft_id or not confirm_ts:
        return
    with _draft_confirm_lock:
        data = _load_draft_confirms()
        prior = data.get(draft_id) or {}
        data[draft_id] = {
            "status": "live", "channel": confirm_channel,
            "message_ts": confirm_ts, "ea_channel": ea_channel,
            "thread_ts": thread_ts, "posted_at": time.time(),
            "status_at": time.time(),
            "email_system": email_system or "outlook",
            "gmail_email": gmail_email or "",
            "fingerprint": fingerprint or "",
            "summary": dict(summary or {}),
            # The rows a send of this draft closes, as the owner's record
            # has them when the card goes up (_ledger_rows_for_draft).
            "rows": _owner_draft_rows(draft_id),
        }
        data[draft_id].update({k: prior[k] for k in ("unsure", "unsure_at") if prior.get(k)})
        _hold_drafted(data[draft_id], prior, drafted_body, fingerprint,
                      keep=keep_drafted or edited_in_card, edited_in_card=edited_in_card)
        _save_draft_confirms(data)
    try:
        _reply_draft_carded(draft_id, confirm_channel, confirm_ts)
    except Exception as e:
        log.warning(f"Replies rows of draft ...{draft_id[-12:]} not updated: {e}")


def _hold_drafted(row: dict, prior: dict, body, fingerprint: str, *, keep: bool,
                  edited_in_card: bool = False) -> None:
    """Set a registry row's drafted body for the send record: the hold of
    `body` (send_record.hold) when it is the assistant's text, else the
    hold `prior` had: `keep`, no body given, or a body with the fingerprint
    of the owner's own edit (a redraw of his text). The owner's edit in the
    card marks the row (`edited_in_card`) and names his text's fingerprint
    (`owner_fp`)."""
    held = prior.get("drafted")
    if body is not None and not keep and not (fingerprint and fingerprint == prior.get("owner_fp")):
        from preprocessor import send_record as _send_record
        held = _send_record.hold(body)
    owner_fp = fingerprint if edited_in_card else prior.get("owner_fp")
    for key, val in (("drafted", held), ("owner_fp", owner_fp),
                     ("edited_in_card", bool(edited_in_card or prior.get("edited_in_card")))):
        if val:
            row[key] = val
        else:
            row.pop(key, None)


def _set_draft_fingerprint(draft_id: str, message_ts: str, fingerprint: str,
                           summary: dict | None = None, *,
                           drafted_body: str | None = None,
                           edited_in_card: bool = False) -> None:
    """A live block was re-rendered in place: record the fingerprint of the
    content it shows now, and its recipients and subject. Only the row of
    that same block changes. `drafted_body` and `edited_in_card` are as
    for _note_draft_confirmation."""
    if not draft_id or not message_ts:
        return
    with _draft_confirm_lock:
        data = _load_draft_confirms()
        entry = data.get(draft_id)
        if not entry or entry.get("message_ts") != message_ts:
            return
        entry["fingerprint"] = fingerprint or ""
        entry["summary"] = dict(summary or {})
        entry["rows"] = _owner_draft_rows(draft_id)
        if drafted_body is not None or edited_in_card:
            _hold_drafted(entry, dict(entry), drafted_body, fingerprint or "",
                          keep=edited_in_card, edited_in_card=edited_in_card)
        _save_draft_confirms(data)


def _mark_draft_confirmation(draft_id: str, status: str, *,
                             unsure_at: float | None = None, sent: bool = False,
                             sent_at: str = "") -> None:
    """Set a registry row's status. `sent` says that the mail is known to
    have gone out, `sent_at` when, if read (the `sent` mark, above).
    `unsure_at` is when a send began that had no clear answer: `unsure` is then True, the router's check looks
    for a mail sent since that time (_reconcile_vanished_drafts), and a new
    Send card carries a warning. A later outcome (Cancel, a refused send)
    makes it "closed": the card keeps that outcome and the check stops, but
    a new card still warns. The mark goes when the draft is known to have
    gone out (_note_draft_sent)."""
    if not draft_id:
        return
    with _draft_confirm_lock:
        data = _load_draft_confirms()
        entry = data.get(draft_id)
        if not entry:
            entry = {"posted_at": time.time()}
            data[draft_id] = entry
        if unsure_at:
            entry.update(unsure=True, unsure_at=unsure_at)
        elif entry.get("unsure"):
            entry["unsure"] = "closed"
        for key, val in (("sent", sent), ("sent_at", sent and sent_at)):
            if val:
                entry[key] = val
            else:
                entry.pop(key, None)
        entry["status"] = status
        entry["status_at"] = time.time()
        _save_draft_confirms(data)


def _claim_draft_for_send(draft_id: str) -> dict | None:
    """Atomically move a draft's confirmation from live to sending, and
    return a copy of the entry; return None for every other caller.

    The Send button has no other mutual exclusion. A double-click, an
    interaction Slack delivered twice, or a re-click on a block that has
    not repainted yet would each spawn a send; the first deletes the draft
    (Gmail removes it on send) and the rest 404 over the "Sent" line. The
    claim is the guard: only the first click proceeds."""
    if not draft_id:
        return None
    with _draft_confirm_lock:
        data = _load_draft_confirms()
        entry = data.get(draft_id)
        if not entry or entry.get("status") != "live":
            return None
        if (time.time() - float(entry.get("posted_at") or 0)) > MAX_CONFIRM_AGE_HOURS * 3600:
            return None
        entry["status"] = "sending"
        entry["status_at"] = time.time()
        _save_draft_confirms(data)
        return dict(entry)


def _claim_draft_for_delete(draft_id: str) -> dict | None:
    """Atomically move a draft's row to `deleting` for No reply needed, and
    return a copy of it; None when a send has it, when it went out, or when
    another press is deleting it. While it is `deleting`, Send has nothing
    to claim. A delete that fails gives the status in `was` back
    (_move_draft_row). A draft with no row gets one, so a second press
    finds the first."""
    if not draft_id:
        return None
    with _draft_confirm_lock:
        data = _load_draft_confirms()
        entry = data.setdefault(draft_id, {"posted_at": time.time(), "status": "retired"})
        if entry.get("status") in ("sending", "deleting") or entry.get("sent") is True:
            return None
        entry.update(was=entry.get("status") or "retired", status="deleting", status_at=time.time())
        _save_draft_confirms(data)
        return dict(entry)


def _move_draft_row(draft_id: str, seen: dict, now: float, **changes) -> bool:
    """Atomically change a registry row that is still as `seen` read it:
    True for the one caller that changed it. A row that a press, a new card,
    a card drawn again or another pass moved since that read is left alone,
    so what the caller worked out from `seen` never lands on it."""
    if not draft_id:
        return False
    with _draft_confirm_lock:
        data = _load_draft_confirms()
        entry = data.get(draft_id)
        if not entry or any(entry.get(k) != seen.get(k) for k in ("status", "status_at", "fingerprint")):
            return False
        entry.update(changes, status_at=now)
        _save_draft_confirms(data)
        return True


def _note_draft_sent(draft_id: str, path: str, sent_text: str | None = None,
                     sent_at: str = "") -> None:
    """One line in the send record (send_record.note) for a draft that went
    out by `path` (button, mail_program, told): its card's post time, the
    send time, and how far `sent_text` (the words that went, None when
    unread) moved from the drafted body its registry row held. The hold
    leaves the row here. A failure costs a log line, never the send."""
    try:
        from preprocessor import send_record as _send_record
        with _draft_confirm_lock:
            data = _load_draft_confirms()
            entry = data.get(draft_id) or {}
            held = entry.pop("drafted", None)
            entry.pop("unsure_at", None)
            unsure = entry.pop("unsure", None)      # it did go out
            if held is not None or unsure:
                _save_draft_confirms(data)
        _send_record.note(draft_id, provider=entry.get("email_system") or "outlook", path=path,
                          posted_at=entry.get("posted_at"), sent_at=sent_at or None,
                          held=held, sent_text=sent_text,
                          edited_in_card=bool(entry.get("edited_in_card")))
    except Exception as e:
        log.warning(f"send record for ...{str(draft_id)[-12:]} not written: {e}")


# An error from Microsoft Graph or Gmail, as their clients word it, carries
# the request's address and the item's id ("404 Client Error: Not Found for
# url: https://graph.microsoft.com/..."). No check of an error's words reads
# them there: an id can hold "404" by chance.
_ERROR_URL_RE = re.compile(r"\b(?:https?|file)://\S+")
_ERROR_ID_RE = re.compile(r"[A-Za-z0-9_\-=+/.]{32,}")


def _send_error_is_missing(error) -> bool:
    """True when a mail error says that the draft is not there: it was sent,
    or it was deleted."""
    blob = json.dumps(error) if not isinstance(error, str) else error
    low = _ERROR_ID_RE.sub("", _ERROR_URL_RE.sub("", blob)).lower()
    return any(s in low for s in ("404", "not found", "notfound",
                                  "erroritemnotfound", "does not exist",
                                  "requested entity was not found"))


# What _handled_delete_draft says of a draft that was not there to delete.
DRAFT_NOT_THERE = "it is not there"

DRAFT_BEING_DELETED = "The draft is being deleted now. One moment."


def _handled_failed(channel: str, card_id: str, why: str) -> None:
    """A press that did nothing: the Send card keeps its buttons and says
    why. A front end that cannot draw a posted card again gets the line
    under the card."""
    try:
        if FRONTEND.fail_card(_card_ref(channel, card_id), why):
            return
    except Exception as e:
        log.warning(f"handled: the card was not drawn again: {e}")
    FRONTEND.post(channel=channel, thread_ts=card_id, text=f":warning: {why}")


def _wait_for_delete(draft_id: str, channel: str, card_id: str) -> bool:
    """True when No reply needed is deleting the draft now: a press on its
    card does nothing and says so. The card keeps its buttons, for a delete
    that fails."""
    if _draft_confirmation_state(draft_id) != "deleting":
        return False
    _handled_failed(channel, card_id, DRAFT_BEING_DELETED)
    return True


def _retire_deleted_drafts(deleted_ids, label: str) -> int:
    """A draft deleted after its block was posted (a rewrite that replaced
    it, a Cancel from the model's side) leaves a live Send button behind
    that can only 404. Replace each such block with a status line and mark
    the id finished. Returns the number of blocks retired."""
    retired = 0
    for draft_id in sorted(deleted_ids or []):
        entry = _load_draft_confirms().get(draft_id) or {}
        if entry.get("status") not in ("live", "sending") or not entry.get("message_ts"):
            continue
        log.info(f"Draft deleted after its block was posted ({label}): "
                 f"...{draft_id[-12:]} — retiring the block")
        try:
            _replace_buttons_with_status(
                entry.get("channel") or "", entry["message_ts"],
                ":wastebasket: This draft was deleted; if it was rewritten, the "
                "new draft has its own block.")
        except Exception as e:
            log.warning(f"retiring block for deleted ...{draft_id[-12:]} failed: {e}")
        _mark_draft_confirmation(draft_id, "consumed")
        retired += 1
    return retired


def _retire_confirmation_message(channel: str, message_ts: str) -> None:
    """Any confirmation posted as THIS Slack message no longer has buttons.

    Called from the one choke point that strips them, so Cancel, the stale
    guard and a failed send all land here without their own bookkeeping. A
    row a press has claimed stays `sending` until that press has its
    result: the card's "Sending..." is not one."""
    with _draft_confirm_lock:
        data = _load_draft_confirms()
        changed = False
        for entry in data.values():
            if (entry.get("message_ts") == message_ts
                    and entry.get("channel") == channel
                    and entry.get("status") == "live"):
                entry["status"] = "retired"
                entry["status_at"] = time.time()
                if entry.get("unsure"):
                    entry["unsure"] = "closed"
                changed = True
        if changed:
            _save_draft_confirms(data)


def _draft_confirmation_state(draft_id: str) -> str:
    """The row's status ("live", "retired", ...), or "" when the draft is unknown.

    A block older than the click window is dead however it is recorded —
    the buttons refuse the click (_reject_if_stale_confirmation)."""
    entry = _load_draft_confirms().get(draft_id or "")
    if not entry:
        return ""
    status = entry.get("status", "")
    if status == "live":
        age_h = (time.time() - float(entry.get("posted_at") or 0)) / 3600.0
        if age_h > MAX_CONFIRM_AGE_HOURS:
            return "retired"
    return status


def _journal_update_times(events) -> dict:
    """draft_id -> epoch seconds of its most recent `updated` record."""
    out: dict[str, float] = {}
    for ev in events or []:
        if ev.get("action") != "updated":
            continue
        did = ev.get("draft_id") or ""
        if not did:
            continue
        try:
            when = datetime.strptime(
                ev.get("ts", ""), "%Y-%m-%dT%H:%M:%SZ"
            ).replace(tzinfo=timezone.utc).timestamp()
        except (ValueError, TypeError):
            when = time.time()
        out[did] = max(out.get(did, 0.0), when)
    return out


def _surface_run_drafts(channel: str, thread_ts: str, journal_offset: int,
                        run_id: str, label: str, tool_calls=None) -> list[str]:
    """Give the drafts one run made, revised or deleted their send path,
    and return the ids of the ones it made or revised (a Replies row's turn
    reads its outcome from them, _reply_turn_ended),
    from the draft-events journal records that name the run. With the
    run's tool calls, a new Outlook draft written by the email-author
    subagent first goes through draft_ab.py, which puts the remote model's
    body in it before the card shows it: always when the remote model is
    the writer, on a draw during the A/B."""
    from preprocessor import draft_events as _draft_events
    # A per-thread run's own records always carry its run id (the mediator
    # forwards EA_RUN_ID), so it never takes an unlabelled one: those are
    # the resident's or a shell's, and the late-draft sweep places them.
    run_events = _draft_events.claim_since(journal_offset, run_id,
                                           accept_unlabelled=False)
    net = _draft_events.effective_drafts(run_events)
    _reconfirm_updated_drafts(channel, thread_ts, net["updated"], label, events=run_events)
    _retire_deleted_drafts(net["deleted"], label)
    if not net["created"]:
        log.info("No new drafts detected after Claude run.")
    surfaced = sorted(set(net["created"]) | set(net["updated"]))
    # A turn about one item (Home's note, tap or Draft, or a turn in the
    # item's conversation): its drafts deliver that item's rows, bound here
    # before the cards record them (item_drafts).
    from preprocessor import item_drafts as _item_drafts
    _item_drafts.bind_turn(channel, thread_ts, surfaced)
    for draft_id in sorted(net["created"]):
        system, acct = _draft_events.system_of(run_events, draft_id)
        log.info(f"Draft detected via journal ({system}): ...{draft_id[-20:]}")
        if tool_calls and system == "outlook":
            try:
                from preprocessor import draft_ab as _draft_ab
                arm = _draft_ab.assign(draft_id, tool_calls, run_id=run_id,
                                       thread_ts=thread_ts)
                if arm:
                    log.info(f"drafting {arm.get('mode')}: ...{draft_id[-12:]} writer {arm.get('arm')}, "
                             f"shown {arm.get('shown')}")
            except Exception as e:
                log.warning(f"draft A/B skipped: {e}")
        _post_new_draft(channel, thread_ts, draft_id, system, acct)
    return surfaced


def _reconfirm_updated_drafts(channel: str, thread_ts: str | None,
                              updated_ids, label: str,
                              events=None) -> None:
    """Give a revised draft a send path again.

    No duplicate while a block is live; a repost when the buttons are gone
    but the draft is still pending; nothing at all once the mail has
    actually gone out."""
    updated_at = _journal_update_times(events)
    for draft_id in sorted(updated_ids or []):
        state = _draft_confirmation_state(draft_id)
        entry = _load_draft_confirms().get(draft_id) or {}
        status_at = float(entry.get("status_at") or 0)
        when_updated = updated_at.get(draft_id)
        if (state == "retired" and status_at
                and when_updated is not None and when_updated <= status_at):
            # The revision predates the retirement, so there is nothing
            # new to offer.
            log.info(f"Draft update predates its cancelled confirmation "
                     f"({label}): ...{draft_id[-12:]} — not reposting")
            continue
        if state == "live" and _one_list() and _refresh_send_confirmation(draft_id):
            # One list: the revised draft replaces its card in place, the one
            # Send card of its item (Action requests holds only what needs
            # the lock, so it is not lost far up a list). A conversation the
            # card's own pointer is not in (an Edit asked in the item's
            # conversation) gets that pointer once.
            if (entry.get("ea_channel"), entry.get("thread_ts") or "") != (channel, thread_ts or "") \
                    and entry.get("channel") and entry.get("message_ts"):
                _post_dm_breadcrumb(channel, thread_ts, entry["channel"], entry["message_ts"],
                                    "The Send button for the revised draft")
            log.info(f"Draft revised ({label}): ...{draft_id[-12:]}: its :lock: block drawn again in place")
            continue
        if state == "live":
            # A revision gets a new card at the bottom of the DM, and the
            # thread a new pointer to it: an old card edited in place far up
            # the DM leaves the owner a bare "revised" with nothing to act on.
            if _repost_send_confirmation(draft_id, channel, thread_ts, events):
                log.info(f"Draft revised ({label}): ...{draft_id[-12:]} "
                         f"— old :lock: block retired, new one posted")
            else:
                refreshed = _refresh_send_confirmation(draft_id)
                log.info(f"Draft revised ({label}): ...{draft_id[-12:]} — repost "
                         f"failed, live :lock: block {'re-rendered' if refreshed else 'kept as it was'}")
            continue
        if state in ("consumed", "deleting"):
            log.info(f"Draft updated after it was {'sent' if state == 'consumed' else 'let go'} ({label}): "
                     f"...{draft_id[-12:]} — no confirmation reposted")
            continue
        log.info(f"Draft updated with no live confirmation ({label}): "
                 f"...{draft_id[-12:]} — reposting :lock: block")
        system, acct = _draft_events.system_of(events, draft_id)
        try:
            _post_send_confirmation(channel, thread_ts, draft_id, email_system=system,
                                    gmail_email=acct or (_GMAIL_ACCOUNT if system == "gmail" else ""))
        except Exception as e:
            log.error(f"Failed to repost send confirmation for "
                      f"...{draft_id[-12:]}: {e}")


def _repost_send_confirmation(draft_id: str, channel: str, thread_ts: str | None,
                              events) -> bool:
    """Retire a draft's live :lock: block and post a new one for the revised
    draft. The new card is checked first, so a draft that cannot be read
    keeps its old card. True when the new card is up."""
    entry = _load_draft_confirms().get(draft_id or "") or {}
    old_channel, old_ts = entry.get("channel") or "", entry.get("message_ts") or ""
    system, acct = _draft_events.system_of(events, draft_id)
    gmail_email = acct or (_GMAIL_ACCOUNT if system == "gmail" else "")
    card, err = _build_send_confirmation(channel, thread_ts, draft_id, system, gmail_email)
    if card is None:
        log.warning(f"revised draft ...{draft_id[-12:]} unreadable, old block kept: {err}")
        return False
    # The new card first, so the old one's line can say where it is; the
    # registry then names the new card, so retiring the old one by its
    # message leaves the new one live.
    try:
        where = _post_send_confirmation(channel, thread_ts, draft_id, email_system=system,
                                        gmail_email=gmail_email,
                                        what="The new Send card for the revised draft")
    except Exception as e:
        log.error(f"posting the new block for ...{draft_id[-12:]} failed: {e}")
        return False
    if not where:
        return False
    if old_channel and old_ts and (old_channel, old_ts) != where:
        try:
            _replace_buttons_with_status(old_channel, old_ts,
                                         _replaced_card_line(":pencil2: Revised.", where))
        except Exception as e:
            log.warning(f"retiring the old block for ...{draft_id[-12:]} failed: {e}")
    return True


def _replace_buttons_with_status(channel: str, message_ts: str, status_text: str):
    """Update a confirmation message: remove buttons, show status.

    The frontend replaces the card with one fresh status line rather than
    re-sending the original card: on Slack a long stored body round-tripped
    through chat_update can fail validation, because Slack expands URLs and
    mentions server side. The card registry row is retired with it.
    """
    ref = _card_ref(channel, message_ts)
    FRONTEND.replace_card_with_status(ref, status_text)
    try:
        _CARDS.retire(ref)
    except Exception as e:
        log.debug(f"card registry retire failed: {e}")
    # The buttons are gone whether or not the update landed cleanly.
    try:
        _retire_confirmation_message(channel, message_ts)
    except Exception as e:
        log.debug(f"confirmation retire failed: {e}")


# ledger.OPEN_STATUSES, spelled out: the close helpers below run without the
# preprocessor package in their tests.
_LEDGER_OPEN_STATUSES = ("open", "follow_up", "snoozed")


def _close_ledger_row(channel: str, thread_ts: str, entry: dict, note: str,
                      *, skip_archive: bool, signal: str = "",
                      sweep: bool = True, announced: list | None = None,
                      surface: str = "") -> None:
    """Close one row on `signal` (closure.py) and announce it in the thread
    (do-and-tell, like every other ledger closure the bot performs).
    `sweep` False closes the row alone, not the detector rows of its
    thread. With `announced`, the row's description is appended there for
    the caller's one status line instead of a post of its own. `surface`
    is where the owner pressed the button that closes it (a card), for the
    row's history; none for a close no press made."""
    import subprocess as sp
    cmd = ["python3", str(SCRIPT_DIR / "preprocessor" / "ledger.py"), "close",
           "--id", entry["id"], "--note", note]
    if signal:
        cmd += ["--signal", signal]
    if surface:
        cmd += ["--surface", surface]
    if skip_archive:
        cmd.append("--skip-archive")
    if not sweep:
        cmd.append("--no-sweep")
    # The close archives the row's mail through Graph unless told not to,
    # which takes longer than the close alone.
    r = sp.run(cmd, capture_output=True, text=True, timeout=10 if skip_archive else 60,
               cwd=str(SCRIPT_DIR))
    out = r.stdout or ""
    try:
        action = json.loads(out[out.find("{"):]).get("action", "") if "{" in out else ""
    except ValueError:
        action = ""
    if action != "closed":
        log.info(f"Ledger item {entry['id']} not closed on {signal or 'send'}: {action or out[:120]}")
        return
    log.info(f"Closed ledger item {entry['id']} ({note})")
    if announced is not None:
        announced.append(entry.get("description") or entry["id"])
        return
    FRONTEND.post(
        channel=channel, thread_ts=thread_ts,
        text=f":white_check_mark: Off your list: "
             f"{entry.get('description', entry['id'])}",
    )


def _with_closed(status: str, announced: list) -> str:
    """A card's status line with the rows its outcome closed: one message
    for the outcome, not one more per row in the thread."""
    return status + "".join(f"\n:white_check_mark: Off your list: {_card_short('Off your list', d)}"
                            for d in announced)


def _quietly():
    """The posts made inside it notify no device, where the bot sends the
    notifications itself (the web chat's pushes: ChatFrontend.quietly)."""
    import contextlib
    quiet = getattr(FRONTEND, "quietly", None)
    return quiet() if callable(quiet) else contextlib.nullcontext()


def _post_result(channel: str, thread_ts: str | None, confirm_channel: str | None,
                 confirm_ts: str | None, msg: str) -> None:
    """The outcome of a press on a :lock: card, beyond the card's own status
    line: one line in the conversation that asked for the card, so the
    owner sees there that it went, with no push (he pressed the button a
    moment ago). None where the card itself is (a conversation in the DM),
    and none for a card that came from no conversation (a briefing's or a
    cron run's). With no card, this line is the only report."""
    if not confirm_ts:
        FRONTEND.post(channel=channel, thread_ts=thread_ts, text=msg)
        return
    if not thread_ts or not channel or channel == confirm_channel:
        return
    with _quietly():
        FRONTEND.post(channel=channel, thread_ts=thread_ts, text=msg)


def _propose_ledger_row(entry: dict, why: str, signal: str, evidence_ts: str = "") -> None:
    """Record that a row looks done; it stays open and goes on the
    confirm card (closure.py). `evidence_ts` is when the evidence happened
    (the send), so a row the user kept open since then is not proposed
    again for it."""
    import subprocess as sp
    cmd = ["python3", str(SCRIPT_DIR / "preprocessor" / "ledger.py"), "propose",
           "--id", entry["id"], "--signal", signal, "--why", why]
    if evidence_ts:
        cmd += ["--evidence-ts", evidence_ts]
    r = sp.run(cmd, capture_output=True, text=True, timeout=10, cwd=str(SCRIPT_DIR))
    out = r.stdout or ""
    try:
        action = json.loads(out[out.find("{"):]).get("action", "") if "{" in out else ""
    except ValueError:
        action = ""
    log.info(f"Proposed closing ledger item {entry['id']} ({signal}): {action or out[:120]}")


# The claim check after a chat turn reads this many of the conversation's
# messages, and this much of each.
CLAIM_CHECK_MESSAGES = 500
CLAIM_CHECK_CHARS = 8000


def _owner_words(channel: str, thread_ts: str) -> list[str]:
    """The words the owner typed in a conversation, oldest first: never the
    bot's messages, never a line the bot posted for him (a desk ask, a
    status), never a tap's fixed text, a pasted return block or the words
    a Home step wrote for him (owner_staged.typed_of), so a model lane's
    claim of his words is checked against what he typed."""
    if not channel or not thread_ts or not OWNER_USER_ID:
        return []
    try:
        msgs = FRONTEND.thread_replies(channel, thread_ts, CLAIM_CHECK_MESSAGES, newest=True)
    except Exception as e:
        log.warning(f"claim check: the conversation could not be read: {e}")
        return []
    # A message he typed in the web chat reaches the primary (Slack) as the
    # bot's post; the web chat's own record of his input makes it his. That
    # post's text is the bot's (a wordless upload shows its file names), so
    # it counts only through the bot's note of what he typed, and gives no
    # words once the note is gone (owner_staged.typed_of, noted_only). With
    # the web chat alone each of his messages is a row of its own store,
    # whose text is what was sent (a tap's or a Home step's fixed text): the
    # same rule.
    from preprocessor import chat_read as _chat_read
    web_own = _chat_read._owner_check(FRONTEND)
    web_alone = getattr(FRONTEND, "name", "") == "web"
    mine, web_ids = [], set()
    for m in msgs:
        text = str(m.text or "")
        if m.user_id == OWNER_USER_ID and not m.is_bot and not m.is_self:
            if web_alone:
                web_ids.add(str(m.msg_id or ""))
        elif (m.is_bot or m.is_self) and web_own(getattr(m, "channel", "") or channel, m.msg_id or ""):
            from preprocessor.chat.shadow_frontend import strip_web_prefix
            text = strip_web_prefix(text)
            web_ids.add(str(m.msg_id or ""))
        else:
            continue
        if text.strip():
            mine.append((m.msg_id, text))
    return [w[:CLAIM_CHECK_CHARS] for w in _owner_staged.typed_of(mine, noted_only=web_ids)]


def _settle_turn_claims(run_id: str, channel: str, thread_ts: str) -> dict:
    """After a chat turn, Claude's or Codex's (both carry the run id): the
    closes and rejects the turn made on the owner's word (ledger.py close or
    reject --user-said, from the resident) are checked against his own
    messages in this conversation, and its closes by a standing rule
    (--user-rule) against his own record of the rules he set (ledger.py
    check-claims, as the owner).
    Words found: the row closes, or stays open, as the turn said, with no
    post of its own. Words not found: the row stays as it was, a close goes
    on his card, and one line here says so. A close the check marks
    `missed` (closure.check_claims) goes to the missed-closure log, one
    line each: the turn itself logs none. Returns the check's answer ({}
    when the turn made no claim)."""
    import subprocess as sp
    if not run_id:
        return {}
    if not (_ledger_cli("claims", "--run", run_id).get("entries")):
        return {}
    said = _owner_words(channel, thread_ts)
    r = sp.run(["python3", str(SCRIPT_DIR / "preprocessor" / "ledger.py"), "check-claims",
                "--run", run_id, "--said-file", "-", "--surface", "chat"],
               input=json.dumps({"said": said}), capture_output=True, text=True,
               timeout=180, cwd=str(SCRIPT_DIR))
    text = r.stdout or ""
    try:
        out = json.loads(text[text.find("{"):]) if "{" in text else {}
    except ValueError:
        out = {}
    if not out.get("ok"):
        log.warning(f"claim check of run {run_id} failed: "
                    f"{out.get('error') or (r.stderr or '')[-200:]}")
        return out
    inert = _chat.card_text.inert
    lines = [f":pushpin: Still on your list: {inert(k.get('description') or k.get('id') or '', 110)}. "
             + ("The rule I used is one I wrote, not one you set, so it's waiting for your OK."
                if k.get("rule") else
                "It looks like a repeat of another item, so it's waiting for your OK."
                if k.get("fold") else
                "I couldn't find where you said no to it, so it's waiting for your OK."
                if k.get("done") == "declined" else
                "I marked it as delivered, and it's waiting for your OK."
                if k.get("done") else
                "I couldn't find where you said it's done, so it's waiting for your OK.")
             for k in out.get("kept") or []]
    lines += [f":information_source: {inert(k.get('description') or k.get('id') or '', 110)} "
              f"still looks done to me: I couldn't find where you said it isn't. "
              f"Tap Not done on it to keep it."
              for k in out.get("unheard") or []]
    if lines:
        FRONTEND.post(channel=channel, thread_ts=thread_ts, text="\n".join(lines))
    log.info(f"claim check of run {run_id}: closed {[c.get('id') for c in out.get('closed') or []]}, "
             f"kept {[k.get('id') for k in out.get('kept') or []]}, "
             f"rejected {[k.get('id') for k in out.get('rejected') or []]}, "
             f"unheard {[k.get('id') for k in out.get('unheard') or []]}")
    for c in out.get("closed") or []:
        if not c.get("missed"):
            continue
        # Its autopsy reads his mail and calendar, which takes seconds; this
        # runs off the turn's own thread, after every post.
        try:
            r = sp.run(["python3", str(SCRIPT_DIR / "preprocessor" / "log_missed_closure.py"),
                        "--ledger-id", c["id"],
                        "--user-message", c.get("quote") or "marked delivered in chat",
                        "--source", "chat", "--quiet"],
                       capture_output=True, text=True, timeout=180, cwd=str(SCRIPT_DIR))
            if r.returncode:
                log.warning(f"the missed closure of {c['id']} was not logged: "
                            f"{(r.stderr or '')[-200:]}")
        except Exception as e:
            log.warning(f"the missed closure of {c['id']} was not logged: {e}")
    return out


def _check_turn_claims(run_id: str, channel: str, thread_ts: str) -> None:
    """_settle_turn_claims off the turn's own thread, once the turn ended."""
    def run() -> None:
        try:
            _settle_turn_claims(run_id, channel, thread_ts)
        except Exception as e:
            log.warning(f"claim check of run {run_id} failed: {e}")
    threading.Thread(target=run, daemon=True).start()


def _close_ledger_for_conversation(channel: str, thread_ts: str,
                                   conversation_id: str, note: str,
                                   *, skip_archive: bool,
                                   skip_ids: tuple = (), signal: str = "send_reply_row",
                                   left_out: list | None = None,
                                   announced: list | None = None,
                                   surface: str = "") -> bool:
    """Close the reply row for a conversation. True if one closed. The
    open rows it leaves on the thread go to `left_out`. `surface` goes to
    the row's history (_close_ledger_row).

    Looks the row up by the conversation_id COLUMN. `ledger.py search
    --query` matches only description/notes/from_name/from_email/last_action,
    so it can never find a row by conversation id.

    Only a row a reply finishes is a candidate (ledger.closes_on_reply): a
    detector row (the "needs a reply" row the send answers) first, and its
    close sweeps only detector siblings; then a response_needed, follow_up
    or draft_pending row. A task, deadline or meeting row logged from the
    thread stays open, as does a row waiting on someone else: a send in a
    thread can be about anything in it, and a draft that delivers such a
    row names it (`--ledger-id`, see _close_ledger_for_draft).
    """
    import subprocess as sp
    from preprocessor.ledger import closes_on_reply, is_detector_row
    if not conversation_id:
        return False
    ledger_py = str(SCRIPT_DIR / "preprocessor" / "ledger.py")
    search = sp.run(
        ["python3", ledger_py, "search",
         "--conversation-id", conversation_id,
         "--status", ",".join(_LEDGER_OPEN_STATUSES)],
        capture_output=True, text=True, timeout=10, cwd=str(SCRIPT_DIR),
    )
    results = json.loads(search.stdout) if search.stdout.strip() else {}
    entries = sorted((e for e in results.get("entries", [])
                      if e.get("conversation_id") == conversation_id
                      and e.get("id") not in skip_ids),
                     key=lambda e: not is_detector_row(e.get("id") or ""))
    reply = next((e for e in entries if closes_on_reply(e)), None)
    left = [e for e in entries if e is not reply]
    if left:
        log.info(f"Left open after a send in their thread: "
                 f"{', '.join(e['id'] for e in left)} "
                 f"(not a reply row, and the draft does not name it)")
        if left_out is not None:
            left_out.extend(left)
    if reply is None:
        return False
    if signal == "send_reply_row" and (reply.get("close_vetoes") or {}).get("+"):
        # A new message reopened this row, where a send only proposes: it
        # closes when it answers the one person who wrote since.
        signal = _new_ask_reply_signal(reply["id"]) or signal
    _close_ledger_row(channel, thread_ts, reply, note, skip_archive=skip_archive,
                      announced=announced,
                      signal=signal, surface=surface)
    return True


def _new_ask_reply_signal(entry_id: str) -> str:
    """`replied_to_new_ask` when the send just made in this row's thread
    answers the message that reopened the row (closure_scrubber.py
    new-ask-reply), else "". A failure costs a log line and the send
    proposes as before."""
    import subprocess as sp
    try:
        r = sp.run(["python3", str(SCRIPT_DIR / "preprocessor" / "closure_scrubber.py"),
                    "new-ask-reply", "--id", entry_id, "--sent-now"],
                   capture_output=True, text=True, timeout=30, cwd=str(SCRIPT_DIR))
        out = r.stdout or ""
        return str(json.loads(out[out.rfind("{"):]).get("signal") or "") if "{" in out else ""
    except Exception as e:
        log.warning(f"new-ask check of {entry_id} failed: {e}")
        return ""


def _file_admissions_after_send(conversation_id: str) -> int:
    """After a reply goes out, an applicant conversation's inbound mail
    moves to the admissions-inquiries folder (admissions_filter.py
    file-conversation, which checks the install's switch and that a
    prospective student opened the thread). Returns the count moved; a
    failure costs a log line."""
    import subprocess as sp
    if not conversation_id:
        return 0
    try:
        r = sp.run(["python3", str(SCRIPT_DIR / "preprocessor" / "admissions_filter.py"),
                    "file-conversation", "--conversation-id", conversation_id],
                   capture_output=True, text=True, timeout=90, cwd=str(SCRIPT_DIR))
        out = json.loads(r.stdout[r.stdout.find("{"):]) if "{" in (r.stdout or "") else {}
        moved = int(out.get("moved") or 0)
        if moved:
            log.info(f"Filed {moved} message(s) of an applicant conversation "
                     f"in admissions-inquiries")
        return moved
    except Exception as e:
        log.warning(f"admissions filing after send failed: {e}")
        return 0


def _ledger_rows_for_draft(draft_id: str) -> tuple[list[dict], list[dict]]:
    """(the open rows a send of the draft closes, the open rows only the
    resident's data names). The first come from the owner's record of the
    draft's rows, as the card's registry row kept it when the card went up
    (`rows`), else as it is now; the draft-events journal, the resident's
    file, may narrow that list and never adds to it. The second are the
    rows the journal alone names, the rows it narrowed away, and a row
    whose notes or last action quote the draft id: a send proposes them,
    and the owner confirms on the card. A row only the bot bound to the
    item's turn (draft_events.bind) is among the first, marked `_bound`."""
    import subprocess as sp
    if not draft_id:
        return [], []
    ledger_py = str(SCRIPT_DIR / "preprocessor" / "ledger.py")
    try:
        shown = (_load_draft_confirms().get(draft_id) or {}).get("rows")
    except Exception:
        shown = None
    try:
        from preprocessor import draft_events as _draft_events
        bound = _draft_events.bound_ledger_ids(draft_id)
        model = _draft_events.owner_ledger_ids(draft_id)
        owner = (_draft_events.parse_ledger_ids(shown) if isinstance(shown, list)
                 else model + [lid for lid in bound if lid not in model])
        journal = _draft_events.ledger_ids_of(draft_id)
    except Exception as e:
        log.warning(f"draft ledger links unreadable for ...{draft_id[-12:]}: {e}")
        owner, journal, bound, model = [], [], [], []
    # A row the bot bound to the item's turn is its own word: the journal
    # does not narrow it, and it closes only where a send may finish it.
    named_ids = [lid for lid in owner if not journal or lid in journal or lid in bound]
    bound_only = {lid for lid in bound if lid not in model}
    hinted_ids = [lid for lid in [*owner, *journal] if lid not in named_ids]

    def open_row(lid: str) -> dict | None:
        got = sp.run(["python3", ledger_py, "get", "--id", lid],
                     capture_output=True, text=True, timeout=10, cwd=str(SCRIPT_DIR))
        out = got.stdout or ""
        try:
            entry = json.loads(out[out.find("{"):]) if "{" in out else {}
        except ValueError:
            entry = {}
        if entry.get("id") != lid:
            log.info(f"Draft ...{draft_id[-12:]} names ledger row {lid}, which does not exist")
            return None
        return entry if entry.get("status") in _LEDGER_OPEN_STATUSES else None

    rows: list[dict] = []
    hinted: list[dict] = []
    for ids, into in ((named_ids, rows), (dict.fromkeys(hinted_ids), hinted)):
        for lid in ids:
            entry = open_row(lid)
            if entry is not None:
                if into is rows and lid in bound_only:
                    entry["_bound"] = True
                into.append(entry)
    seen = {r["id"] for r in rows + hinted}
    search = sp.run(["python3", ledger_py, "search", "--query", draft_id[-30:]],
                    capture_output=True, text=True, timeout=10, cwd=str(SCRIPT_DIR))
    results = json.loads(search.stdout) if search.stdout.strip() else {}
    for entry in results.get("entries", []):
        quoted = draft_id in (entry.get("notes") or "") or draft_id in (entry.get("last_action") or "")
        if quoted and entry.get("status") in _LEDGER_OPEN_STATUSES and entry.get("id") not in seen:
            hinted.append(entry)
            seen.add(entry.get("id"))
    if hinted:
        log.info(f"Draft ...{draft_id[-12:]}: {', '.join(e['id'] for e in hinted)} named only by "
                 f"the draft journal or a row's notes; a send proposes them")
    return rows, hinted


# How a draft left the card, and what each says about the rows: (note,
# skip_archive, signal for the rows the draft names, signal for the
# thread's reply row, signal proposing the rows a send leaves open). A
# send's close archives the closed rows' own mail, and the thread once
# nothing on it is open (ledger._archive_after_close), so the owner never
# archives by hand what a send settled; Handled archives its thread itself.
_DRAFT_OUTCOMES = {
    "send": ("Email sent via EA Send button", False, "linked_send", "send_reply_row",
             "reply_in_thread"),
    "outlook_send": ("Sent from Outlook", False, "linked_send", "send_reply_row",
                     "reply_in_thread"),
    "gmail_send": ("Sent from Gmail", False, "linked_send", "send_reply_row",
                   "reply_in_thread"),
    "sent_myself": ("User sent from Outlook directly", False, "user_sent_myself",
                    "user_sent_myself", "reply_in_thread"),
    "handled": ("User marked handled in chat", False, "user_handled", "user_handled",
                "handled_in_thread"),
}


# The proposal line for a row a send leaves open on its thread.
_LEFT_OPEN_WHY = {
    "send": "you sent a reply in its thread",
    "outlook_send": "you sent a reply in its thread from Outlook",
    "gmail_send": "you sent a reply in its thread from Gmail",
    "sent_myself": "you sent a reply in its thread from Outlook",
    "handled": "you marked a draft in its thread handled",
}
# The proposal line for a row only the resident's data says the draft
# delivers (_ledger_rows_for_draft): the send proposes it with the signal
# its close would carry, never closes it.
_HINTED_WHY = {
    "send": "you sent a draft written for it",
    "outlook_send": "you sent a draft written for it from Outlook",
    "gmail_send": "you sent a draft written for it from Gmail",
    "sent_myself": "you sent a draft written for it from Outlook",
    "handled": "you marked handled a draft written for it",
}


def _close_ledger_for_draft(channel: str, thread_ts: str,
                            conversation_id: str, draft_id: str, *,
                            how: str = "send", sent_at: str = "",
                            announced: list | None = None) -> None:
    """Settle the ledger rows a draft finishes, once it is sent (the Send
    button, "Done: I sent it", a send found in Outlook or Gmail) or marked
    handled.

    The rows the draft names, as the owner's record has them
    (_ledger_rows_for_draft), close whatever their type, except a row
    waiting on someone else, and a row only the bot bound to the item's
    turn that a send cannot finish (ledger.send_finishes), which stays
    open with no proposal; a named row on another thread closes alone,
    since the send did not answer that thread's other asks. Then the reply
    row on its conversation, if there is one (_close_ledger_for_conversation).
    Every other open row on the thread gets a proposal: the send may have
    finished it, and the user confirms on the card; so does a row only the
    resident's data names. `sent_at` is the send's UTC time (default now),
    the proposal's evidence clock. With `announced`, the closed rows are
    listed there for the outcome's status line (_with_closed) instead of
    each posting in the thread.
    """
    from preprocessor.ledger import is_waiting, send_finishes
    note, skip_archive, named_sig, reply_sig, left_sig = _DRAFT_OUTCOMES[how]
    # The owner's press on a card (Send, "Done: I sent it", "Done: handled")
    # says so in the row's history; a send the bot finds in the mail
    # program is no press.
    where = "card" if how in ("send", "sent_myself", "handled") else ""
    sent_at = sent_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        closed: list[str] = []
        moved: list[str] = []
        named, hinted = _ledger_rows_for_draft(draft_id)
        for entry in named:
            if entry.get("_bound") and not send_finishes(entry):
                # the item's own row, which this send moved on but cannot
                # finish (a submission, an event, a wait): it stays open, with
                # no proposal; Home says what was sent and what still waits
                log.info(f"Left open: {entry['id']} is the item the draft was written for, and a "
                         f"send does not finish it")
                moved.append(entry["id"])
                continue
            if is_waiting(entry):
                log.info(f"Left open: {entry['id']} waits on someone else; "
                         f"the draft that names it does not deliver it")
                continue
            same_thread = bool(conversation_id) and entry.get("conversation_id") == conversation_id
            _close_ledger_row(channel, thread_ts, entry, note, skip_archive=skip_archive,
                              signal=named_sig, sweep=same_thread, announced=announced,
                              surface=where)
            closed.append(entry["id"])
        left: list[dict] = []
        if _close_ledger_for_conversation(channel, thread_ts, conversation_id, note,
                                          skip_archive=skip_archive,
                                          skip_ids=tuple(closed + moved), signal=reply_sig,
                                          left_out=left, announced=announced, surface=where):
            closed.append(conversation_id)
        for entry in left:
            if not is_waiting(entry):
                _propose_ledger_row(entry, _LEFT_OPEN_WHY[how], left_sig, sent_at)
        proposed = {e.get("id") for e in left} | set(moved)
        for entry in hinted:
            if entry.get("id") not in proposed and not is_waiting(entry):
                _propose_ledger_row(entry, _HINTED_WHY[how], named_sig, sent_at)
        if not closed:
            # INFO, not debug: the live log level drops debug, and
            # "nothing matched" is the signal that closure is broken.
            log.info(f"No ledger entry found to close after send "
                     f"(conv={conversation_id!r}, draft=...{draft_id[-20:]})")
    except Exception as e:
        log.warning(f"Could not close ledger item after send: {e}")


def _close_ledger_for_event(channel: str, thread_ts: str, rows: dict, *,
                            announced: list | None = None) -> None:
    """Settle the ledger rows an invite was staged for, once its Create
    press made it (item_drafts.event_rows, kept in the card's owner-side
    payload). A row of the item its turn was about (`bound`, the bot's own
    word) goes to the closure policy with the signal linked_event, which
    closes a row whose declared deliverable is the event (closes_on event)
    and proposes any other for the owner to confirm (closure.tier). A row
    only the staged file names (`named`, the resident's word) is proposed,
    unless the Create card showed it on a "Closes:" line (`closes`, read by
    the owner at card time; item_drafts.closing_rows), which the press
    approved: then it goes to the policy like a bound row. A row no longer
    open is left alone. With `announced`, the
    closed rows are listed there for the card's one status line
    (_with_closed)."""
    import subprocess as sp
    from preprocessor.draft_events import parse_ledger_ids
    why = "you created an invite for it"
    created_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    ledger_py = str(SCRIPT_DIR / "preprocessor" / "ledger.py")
    try:
        bound = parse_ledger_ids((rows or {}).get("bound") or ())
        named = [lid for lid in parse_ledger_ids((rows or {}).get("named") or ()) if lid not in bound]
        # Only a named row the card showed closes; the card's list is part of
        # what the owner pressed, so a row added since is not in it.
        shown = set(parse_ledger_ids((rows or {}).get("closes") or ())) & set(named)
        for lid in bound + named:
            got = sp.run(["python3", ledger_py, "get", "--id", lid],
                         capture_output=True, text=True, timeout=10, cwd=str(SCRIPT_DIR))
            out = got.stdout or ""
            try:
                entry = json.loads(out[out.find("{"):]) if "{" in out else {}
            except ValueError:
                entry = {}
            if entry.get("id") != lid or entry.get("status") not in _LEDGER_OPEN_STATUSES:
                log.info(f"Invite created: ledger row {lid} is not open, left as it is")
                continue
            if lid in bound or lid in shown:
                _close_ledger_row(channel, thread_ts, entry, why, skip_archive=False,
                                  signal="linked_event", sweep=False, announced=announced)
            else:
                _propose_ledger_row(entry, why, "linked_event", created_at)
    except Exception as e:
        log.warning(f"Could not settle the ledger rows of a created invite: {e}")
