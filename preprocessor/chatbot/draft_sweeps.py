"""The late and vanished draft sweeps: a draft the resident made after its
turn ended gets its Send card, a draft that left Drafts outside its card
(sent from Outlook or Gmail, or deleted) settles its card and rows, and a
card whose thread the owner answered himself there closes, with the
owner-side reads of drafts and sent mail they use.

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import collections
import json
import logging
import re
import time
from datetime import datetime, timezone
from preprocessor import mail_links as _mail_links
from preprocessor.chatbot.turns import _resident_dispatch_live
from preprocessor.chatbot.cards import _SENT_SEEN_SYSTEMS, _answered_line, _card_ref, _mail_client_name
from preprocessor.chatbot.send_cards import _post_new_draft
from preprocessor.chatbot.send import MAX_CONFIRM_AGE_HOURS, _SCHEDULE_UNSURE, _SEND_UNSURE, _card_says
from preprocessor.chatbot.drafts import (
    _close_ledger_for_draft, _file_admissions_after_send, _load_draft_confirms, _move_draft_row,
    _note_draft_sent, _post_result, _retire_deleted_drafts, _with_closed,
)

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py once it has made the last of them, before any
# code of this module runs (chatbot.bind): the bot's own objects, never
# replaced after that.
BOUND = (
    "CHANNEL_ID", "FRONTEND", "SCRIPT_DIR", "_CARDS", "_GMAIL_ACCOUNT", "_USER_EMAIL",
    "_hold_offered_times", "_offer_invite",
)
CHANNEL_ID = None
FRONTEND = None
SCRIPT_DIR = None
_CARDS = None
_GMAIL_ACCOUNT = None
_USER_EMAIL = None
_hold_offered_times = None
_offer_invite = None


# Drafts the resident creates AFTER its turn was declared done (a task
# notification woke it, a hook fired) have no run id and no dispatch left
# to claim them. The router attributes such a record to the resident
# dispatch that completed last before it, within this window, and posts
# the Send block in that thread once.
LATE_DRAFT_WINDOW_S = 900
_RECENT_RESIDENT_COMPLETIONS: "collections.deque" = collections.deque(maxlen=12)
_LATE_DRAFTS_SEEN: set = set()


ORPHAN_DRAFT_GRACE_S = 300
_SWEEP_JOURNAL_START: list = []  # journal offset the sweep has scanned up to
_SWEEP_LAST_PASS: list = []  # wall time of the sweep's last scan


def _note_resident_completion(channel: str, thread_ts: str,
                              kind: str = "completion") -> None:
    """An anchor for the late-draft sweep: a resident turn that finished
    (records after this point may belong to it) or a background report
    the router just routed (records shortly before it may belong to it)."""
    try:
        from preprocessor import draft_events as _draft_events
        _RECENT_RESIDENT_COMPLETIONS.append({
            "channel": channel, "thread_ts": thread_ts, "kind": kind,
            "completed": time.time(), "journal_offset": _draft_events.offset()})
    except Exception as e:
        log.debug(f"resident completion note failed: {e}")


def _anchor_owns(c: dict, ts: float) -> bool:
    if c.get("kind") == "delivery":
        return c["completed"] - LATE_DRAFT_WINDOW_S <= ts <= c["completed"] + 5
    return c["completed"] - 5 <= ts <= c["completed"] + LATE_DRAFT_WINDOW_S


# A Send card whose draft left Drafts outside the card (sent from the mail
# program, or deleted there) settles on the router tick, for the open cards
# only: those inside the click window every VANISHED_DRAFT_CHECK_S, an older
# row still recorded live every VANISHED_STALE_CHECK_S. One draft-states run
# reads every such draft of one account; a thread is read only for a draft
# that is gone. A send from the mail program settles its card about a
# minute after it leaves Drafts. A draft that is still there is checked
# every VANISHED_STALE_CHECK_S against one listing of the account's sent
# mail (_retire_answered_in_mail).
VANISHED_DRAFT_CHECK_S = 60
VANISHED_STALE_CHECK_S = 300
# A draft that is gone while its thread shows no mail of the owner's yet:
# Sent Items can trail the send, so it counts as deleted only once it has
# been gone this long, never on the first pass that misses it.
VANISHED_DELETE_GRACE_S = 180
# A press of Send or Schedule with no result after this long was cut off:
# longer than the time limits of its steps together.
PRESS_LOST_S = 180
# How long the sent mail of a send with no clear answer is looked for.
UNSURE_LOOK_S = 24 * 3600
# The mail systems whose drafts this check reads, the ones whose Send card
# carries no "Done: I sent it" (_sends_seen).
VANISHED_SYSTEMS = _SENT_SEEN_SYSTEMS
# The most text of a sent message the check reads back.
SENT_TEXT_CHARS = 50000
_LAST_VANISHED_CHECK = [0.0, 0.0]   # the last pass over open cards, over older rows
_DRAFT_GONE_SINCE: dict = {}        # draft id -> when a pass first found it gone


def _verb_json(script, argv: tuple, opens: str):
    import subprocess as sp
    r = sp.run(["python3", str(script), *argv],
               capture_output=True, text=True, timeout=60, cwd=str(SCRIPT_DIR))
    out = r.stdout or ""
    i = out.find(opens)
    try:
        return json.loads(out[i:]) if i >= 0 else {}
    except ValueError:
        return {}


def _graph_json(*argv, opens: str = "{"):
    """One graph_actions verb as the owner; {} when it printed no JSON. A verb
    that prints a list is read with `opens` "[" (a list then, or {})."""
    return _verb_json(SCRIPT_DIR / "preprocessor" / "graph_actions.py", argv, opens)


def _gmail_json(*argv, opens: str = "{"):
    """One gmail_client verb as the owner; {} when it printed no JSON. A verb
    that prints a list is read with `opens` "[" (a list then, or {})."""
    return _verb_json(SCRIPT_DIR / "preprocessor" / "gmail_client.py", argv, opens)


def _draft_states(drafts) -> tuple[dict, dict]:
    """({draft id: "draft" | "gone"}, {draft id: when it was last changed,
    as the mail service says it}) for [(draft id, mail system, Gmail
    account)]: one graph_actions draft-states run per account. A draft the
    read could not answer (an outage, a throttled mailbox, a Gmail draft
    with no account) is left out, so nothing settles on it."""
    groups: dict = {}
    for did, system, acct in drafts:
        if system == "gmail" and not acct:
            continue
        groups.setdefault((system, acct if system == "gmail" else ""), []).append(did)
    out: dict = {}
    changed: dict = {}
    for (system, acct), ids in groups.items():
        argv = ["draft-states"] + (["--email", acct] if system == "gmail" else [])
        for did in ids:
            argv += ["--message-id", did]
        got = _graph_json(*argv)
        for did, state in (got.get("states") or {}).items():
            if did in ids and state in ("draft", "gone"):
                out[did] = state
                changed[did] = str((got.get("changed") or {}).get(did) or "")
        if got.get("errors"):
            log.debug(f"draft check: {len(got['errors'])} of {len(ids)} {system} draft(s) "
                      f"not read; the next pass reads them")
    return out, changed


def _utc_text(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _owner_sent_message(conversation_id: str, since: float, system: str = "outlook",
                        acct: str = "") -> dict:
    """The user's own mail in a conversation, sent no more than a minute
    before `since`: {"sent_at": <UTC>, "text": <its own words, the quoted
    thread cut>, "recipients": <To and CC>}; {} when there is none or the
    read cannot say. Outlook reads the conversation; Gmail the thread, where
    a message the account sent carries the SENT label."""
    if not conversation_id:
        return {}
    if system == "gmail":
        if not acct:
            return {}
        from email.utils import parsedate_to_datetime
        got = _gmail_json("get-thread", "--email", acct, "--thread-id", conversation_id)
        for m in got.get("messages") or []:
            labels = m.get("label_ids") or []
            if "SENT" not in labels or "DRAFT" in labels:
                continue
            try:
                sent = parsedate_to_datetime(str(m.get("date") or "")).timestamp()
            except (TypeError, ValueError, IndexError):
                continue
            if sent >= since - 60:
                return {"sent_at": _utc_text(sent),
                        "text": _mail_links.new_text(str(m.get("body") or "")),
                        "recipients": ", ".join(x for x in (m.get("to"), m.get("cc")) if x)}
        return {}
    conv = _graph_json("get-conversation", "--conversation-id", conversation_id,
                       "--max-chars", str(SENT_TEXT_CHARS))
    user = (_USER_EMAIL or "").lower()
    for m in conv.get("messages") or []:
        frm = ((m.get("from") or {}).get("address") or "").lower()
        if m.get("is_draft") or frm != user:
            continue
        try:
            sent = datetime.strptime((m.get("sent") or "")[:19], "%Y-%m-%dT%H:%M:%S") \
                .replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            continue
        if sent >= since - 60:
            return {"sent_at": _utc_text(sent), "text": str(m.get("text") or ""),
                    "recipients": ", ".join(list(m.get("to") or []) + list(m.get("cc") or []))}
    return {}


def _owner_sent_in_thread(conversation_id: str, since: float) -> str:
    """The UTC send time of the user's own mail in an Outlook conversation,
    sent no more than a minute before `since`; '' when there is none or
    Graph cannot say."""
    return _owner_sent_message(conversation_id, since).get("sent_at", "")


def _vanished_draft_outcome(draft_id: str, conversation_id: str, posted_at: float, *,
                            system: str = "outlook", acct: str = "",
                            now: float | None = None) -> tuple[str, dict]:
    """For a draft a read found gone: ('sent', the owner's mail) when his
    own mail went out in its thread after the card was posted; ('deleted',
    {}) once it has been gone VANISHED_DELETE_GRACE_S with no such mail;
    else ('', {}), and a later pass asks again."""
    now = time.time() if now is None else now
    sent = _owner_sent_message(conversation_id, posted_at, system, acct)
    if sent.get("sent_at"):
        _DRAFT_GONE_SINCE.pop(draft_id, None)
        return "sent", sent
    first = _DRAFT_GONE_SINCE.setdefault(draft_id, now)
    if now - first < VANISHED_DELETE_GRACE_S:
        return "", {}
    _DRAFT_GONE_SINCE.pop(draft_id, None)
    return "deleted", {}


def _tell_lost_press(draft_id: str, entry: dict, now: float) -> None:
    """A press of Send or Schedule that never got a result (the bot stopped
    while it ran): its card and its conversation say that the result is not
    known. After a Send, the check then looks for the sent mail."""
    channel, ts = entry.get("channel") or "", entry["message_ts"]
    actions = (_CARDS.by_ref(channel, ts) or {}).get("actions") or {}
    text, marks = _SEND_UNSURE, {"unsure": True, "unsure_at": entry["status_at"]}
    if "approve_schedule_send" in actions:
        text, marks = _SCHEDULE_UNSURE, {}
    if not _move_draft_row(draft_id, entry, now, status="retired", **marks):
        return          # its result came in this moment
    log.warning(f"the press on the card of draft ...{draft_id[-12:]} was cut off with no result")
    _post_result(entry.get("ea_channel") or CHANNEL_ID, entry.get("thread_ts"), channel,
                 _card_says(channel, ts, text), text)


def _reconcile_vanished_drafts(force: bool = False, now: float | None = None) -> int:
    """Router tick: a live Send card whose draft left Drafts outside the
    card (sent from the mail program, or deleted there) would keep a button
    that can only fail. Each such card becomes a status line, its id is
    finished (an atomic claim, so a Send click in the same moment and this
    pass never both act), and a sent one gets what the Send button does
    afterwards: the rows its draft names close as on a send, the
    applicant thread is filed, the times it offered are held, and the
    send record gets its line (_note_draft_sent, the sent text against
    the drafted body). Outlook and Gmail (VANISHED_SYSTEMS). Returns the
    count settled.

    A press that was cut off gets its line first (_tell_lost_press). A
    closed card whose send had no clear answer (`unsure`) is read too, for
    UNSURE_LOOK_S: a mail sent since that press settles it the same way,
    and the conversation that was told "may have gone out" is told that it
    went. With none found the card keeps those words.

    A card in its click window whose draft is still in Drafts goes to
    _retire_answered_in_mail every VANISHED_STALE_CHECK_S."""
    now = time.time() if now is None else now
    fresh_due = force or now - _LAST_VANISHED_CHECK[0] >= VANISHED_DRAFT_CHECK_S
    stale_due = force or now - _LAST_VANISHED_CHECK[1] >= VANISHED_STALE_CHECK_S
    if not (fresh_due or stale_due):
        return 0
    if fresh_due:
        _LAST_VANISHED_CHECK[0] = now
    if stale_due:
        _LAST_VANISHED_CHECK[1] = now
    window = MAX_CONFIRM_AGE_HOURS * 3600
    live = []
    for draft_id, entry in _load_draft_confirms().items():
        system, status = entry.get("email_system") or "outlook", entry.get("status")
        age = now - float(entry.get("status_at") or 0)
        if status == "deleting" and age >= PRESS_LOST_S:
            # The bot stopped during No reply needed. The row is as it was
            # before the press; the next look sees whether the draft is gone.
            _move_draft_row(draft_id, entry, now, status=entry.get("was") or "retired")
            continue
        if not entry.get("message_ts"):
            continue
        if status == "sending" and age >= PRESS_LOST_S:
            _tell_lost_press(draft_id, entry, now)
            continue
        looked_for = status == "live" or (
            status == "retired" and entry.get("unsure") is True and age <= UNSURE_LOOK_S)
        if not looked_for or system not in VANISHED_SYSTEMS:
            continue
        fresh = now - float(entry.get("posted_at") or 0) <= window
        if fresh or stale_due:      # the five-minute look reads every live card
            acct = (entry.get("gmail_email") or _GMAIL_ACCOUNT or "") if system == "gmail" else ""
            live.append((draft_id, entry, system, acct))
    if not live:
        return 0
    states, changed = _draft_states([(d, system, acct) for d, _e, system, acct in live])
    retired = 0
    waiting = []
    for draft_id, entry, system, acct in live:
        if states.get(draft_id) != "gone":
            if states.get(draft_id) == "draft":
                _DRAFT_GONE_SINCE.pop(draft_id, None)
                waiting.append((draft_id, entry, system, acct))
            continue
        conv = _card_conversation(entry)
        unsure = bool(entry.get("unsure"))
        # After an unclear send, only a mail sent since that press is its mail.
        since = float((unsure and entry.get("unsure_at")) or entry.get("posted_at") or 0)
        try:
            outcome, sent = _vanished_draft_outcome(draft_id, conv, since,
                                                    system=system, acct=acct, now=now)
        except Exception as e:
            log.debug(f"vanished-draft check failed for ...{draft_id[-12:]}: {e}")
            continue
        if not outcome:
            continue
        # A send that is still not found is not finished; a deleted draft is,
        # with no `sent` mark.
        if not _move_draft_row(draft_id, entry, now, **(
                {"status": "consumed", "sent": True, "sent_at": sent["sent_at"]} if outcome == "sent"
                else {"status": "retired", "unsure": "closed"} if unsure
                else {"status": "consumed"})):
            continue        # a click took it since the read
        client = _mail_client_name(system)
        text = (":white_check_mark: Sent." if outcome == "sent" and unsure
                else f":incoming_envelope: Sent from {client}." if outcome == "sent"
                else _SEND_UNSURE if unsure
                else f":wastebasket: Deleted in {client}; not sent.")
        log.info(f"Draft ...{draft_id[-12:]} left Drafts outside its block ({outcome}); "
                 f"retiring the block")
        closed: list = []
        ea_channel = entry.get("ea_channel") or CHANNEL_ID
        if outcome == "sent":
            _note_draft_sent(draft_id, "button" if unsure else "mail_program",
                             sent.get("text"), sent.get("sent_at", ""))
            try:
                _close_ledger_for_draft(ea_channel, entry.get("thread_ts") or "", conv, draft_id,
                                        how="gmail_send" if system == "gmail" else "outlook_send",
                                        sent_at=sent.get("sent_at", ""), announced=closed)
            except Exception as e:
                log.warning(f"ledger close after a send from {client} failed: {e}")
            if system == "gmail":
                _hold_offered_times(conv, channel=ea_channel, thread_ts=entry.get("thread_ts") or "",
                                    body=sent.get("text", ""), recipients=sent.get("recipients", ""),
                                    draft_id=draft_id)
            else:
                _file_admissions_after_send(conv)
                _hold_offered_times(conv, channel=ea_channel, thread_ts=entry.get("thread_ts") or "",
                                    since=since, draft_id=draft_id)
        card_channel = entry.get("channel") or ""
        shown = _card_says(card_channel, entry["message_ts"], _with_closed(text, closed))
        if unsure and outcome != "sent":
            retired += 1
            continue        # the owner still has to look: the card stays where it is
        if unsure:
            _post_result(ea_channel, entry.get("thread_ts"), card_channel, shown,
                         _with_closed(text, closed))
        # Settled outside the card: the owner may never have opened it, and
        # an edit leaves it unread. File it where it is out of the Inbox.
        try:
            FRONTEND.file_card(_card_ref(card_channel, entry["message_ts"]))
        except Exception as e:
            log.warning(f"filing the settled card ...{draft_id[-12:]} failed: {e}")
        if outcome == "sent":
            # A reply that confirms a meeting time: its card offers the invite.
            summary = entry.get("summary") or {}
            _offer_invite(card_channel, entry["message_ts"], _with_closed(text, closed), draft_id,
                          conv, {"to": summary.get("To", ""), "subject": summary.get("Subject", ""),
                                 "text": sent.get("text", "")},
                          ea_channel=ea_channel, thread_ts=entry.get("thread_ts") or "",
                          email_system=system)
        retired += 1
    if stale_due:
        retired += _retire_answered_in_mail(
            [w for w in waiting if now - float(w[1].get("posted_at") or 0) <= window], changed, now)
    return retired


def _card_conversation(entry: dict) -> str:
    """The mail conversation a registry row's card answers in, or ''."""
    row = _CARDS.by_ref(entry.get("channel") or "", entry["message_ts"]) or {}
    value = next((a.get("value") or {} for a in (row.get("actions") or {}).values()
                  if isinstance(a, dict)), {})
    return value.get("conversation_id") or ""


# A sent mail that hands the thread to somebody is no answer in it.
_FORWARD_SUBJECT = re.compile(r"^\s*(?:fw|fwd|wg|tr|rv)\s*:", re.I)


def _sent_listing(system: str, acct: str, since: float, to: list) -> list[dict]:
    """The account's mail in Sent since `since`, headers only ({"conv",
    "at", "people"}): the newest 100 in Outlook, one read. Gmail reads each
    mail it lists, so it lists the newest 50 that went to one of `to`, one
    address of each card. [] when the read fails. A forward, an automatic
    reply, a meeting response and a message the mailbox does not show as
    sent by the user are left out."""
    from preprocessor import own_mail as _own_mail
    from preprocessor.mail_privacy import CALENDAR_RESPONSE_SUBJECT
    try:
        who = " ".join(f"to:{a} cc:{a}" for a in to)
        rows = _gmail_json("search", "--email", acct, "--query", f"in:sent after:{int(since)} {{{who}}}",
                           "--max-results", "50", opens="[") if system == "gmail" else \
            _graph_json("list-mail", "--folder", "sentitems", "--since", _utc_text(since),
                        "--top", "100", opens="[")
    except Exception as e:
        log.debug(f"sent mail not read ({system}): {e}")
        return []
    out = []
    for m in rows if isinstance(rows, list) else []:
        subject = str(m.get("subject") or "")
        if m.get(_own_mail.SENT_COPY) is not True or m.get("is_draft") or m.get("automatic") \
                or _own_mail.automatic(m) \
                or _FORWARD_SUBJECT.match(subject) or CALENDAR_RESPONSE_SUBJECT.match(subject):
            continue
        out.append({"conv": m.get("thread_id") or m.get("conversation_id") or "",
                    "at": _mail_epoch(m.get("date") or m.get("received")),
                    "people": _line_addresses(m.get("to")) | _line_addresses(m.get("cc"))})
    return out


def _mail_epoch(when) -> float:
    """An ISO (Outlook) or RFC 2822 (Gmail) time as seconds; 0 when it is
    not one."""
    from email.utils import parsedate_to_datetime
    for read in (lambda s: datetime.fromisoformat(s.replace("Z", "+00:00")), parsedate_to_datetime):
        try:
            at = read(str(when or ""))
            return (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).timestamp()
        except (TypeError, ValueError, IndexError):
            continue
    return 0.0


def _line_addresses(line) -> set:
    """The addresses in a To or CC line (or a list of them), lowercase. An
    entry with no address stays in as it is, so it matches nothing."""
    from email.utils import getaddresses
    lines = [str(x) for x in line] if isinstance(line, list) else [str(line or "")]
    return {a.strip().lower() for _name, a in getaddresses(lines) if a.strip()}


# An address a mail search takes as it is.
_PLAIN_ADDRESS = re.compile(r"[\w.+'-]+@[\w.-]+")


def _other_draft_sent(draft_id: str, conv: str, since: float) -> bool:
    """Whether another draft of this conversation went out from here after
    `since`, by its Send card or from the send queue: the mail that answers
    the thread may be that one."""
    from preprocessor import scheduled_sends as _sends
    for other, row in _load_draft_confirms().items():
        if other == draft_id or row.get("status") != "consumed" or not row.get("message_ts") \
                or _card_conversation(row) != conv:
            continue
        if row.get("sent") is True and float(row.get("status_at") or 0) > since:
            return True
        try:
            if _sends.where_it_stands(other)[0] == "sent":
                return True
        except Exception as e:
            log.debug(f"the send queue cannot be read for ...{other[-12:]}: {e}")
    return False


def _retire_answered_in_mail(waiting: list, changed: dict, now: float) -> int:
    """Close each live Send card whose thread the owner answered himself in
    the mail program while its draft stayed in Drafts: a Send would be a
    second answer. `waiting` is [(draft id, registry row, mail system,
    account)]; one listing of sent mail is read per account. The answer
    must be newer than the card and than the draft's last change (`changed`),
    and go to every person on the draft's To line. The draft is read once
    more before its card closes: one that he sent or changed during the pass
    is left to the next one. Returns the count closed.

    The draft stays where it is and is not recorded as sent. Its row goes to
    `retired`, so a later revision of the draft posts a new card. The rows
    it names are left to the check of the owner's own replies
    (closure_scrubber.py): the draft itself is no evidence here."""
    asked: dict = {}
    for draft_id, entry, system, acct in waiting:
        conv, at = _card_conversation(entry), _mail_epoch(changed.get(draft_id))
        people = _line_addresses((entry.get("summary") or {}).get("To"))
        people -= {(_USER_EMAIL or "").lower(), acct.lower()}
        if entry.get("status") != "live" or entry.get("unsure") or not (conv and at and people) \
                or not all(_PLAIN_ADDRESS.fullmatch(p) for p in people):
            continue
        since = max(float(entry.get("posted_at") or 0), at)
        asked.setdefault((system, acct), []).append((draft_id, entry, conv, people, since))
    closed = 0
    for (system, acct), cards in asked.items():
        sent = _sent_listing(system, acct, min(c[-1] for c in cards),
                             sorted({min(c[3]) for c in cards}))
        for draft_id, entry, conv, people, since in cards:
            his = max((m["at"] for m in sent if m["conv"] == conv and m["at"] > since
                       and people <= m["people"]), default=0)
            if not his:
                continue
            state, when = _draft_states([(draft_id, system, acct)])
            if state.get(draft_id) != "draft" or when.get(draft_id) != changed.get(draft_id):
                continue        # he sent or changed it during this pass
            marks = {"answered": True, "answered_at": his, "answered_conv": conv,
                     **({"answered_by_send": True} if _other_draft_sent(draft_id, conv, since) else {})}
            if not _move_draft_row(draft_id, entry, now, status="retired", **marks):
                continue        # a click or a new card took it since the read
            log.info(f"the thread of draft ...{draft_id[-12:]} has the owner's answer; closing its card")
            channel, ts = entry.get("channel") or "", entry["message_ts"]
            _card_says(channel, ts, f":incoming_envelope: {_answered_line({**entry, **marks})}")
            try:
                FRONTEND.file_card(_card_ref(channel, ts))
            except Exception as e:
                log.warning(f"filing the settled card ...{draft_id[-12:]} failed: {e}")
            closed += 1
    return closed


def _sweep_late_resident_drafts() -> int:
    """Router tick: post the Send block for an unlabelled draft no dispatch
    claimed. Owner: the anchor whose window holds the record's time, the
    most recent first. A record nobody owns after the grace period gets
    its block at the EA channel root, so a draft is never left without a
    button. Returns the count posted."""
    from preprocessor import draft_events as _draft_events
    from preprocessor import resident_bridge as _resident
    now = time.time()
    while _RECENT_RESIDENT_COMPLETIONS and \
            now - _RECENT_RESIDENT_COMPLETIONS[0]["completed"] > LATE_DRAFT_WINDOW_S:
        _RECENT_RESIDENT_COMPLETIONS.popleft()
    if _resident.inflight_busy() or _resident_dispatch_live():
        return 0  # a live resident turn claims its own records
    if not _SWEEP_JOURNAL_START:
        _SWEEP_JOURNAL_START.append(_draft_events.offset())
        _SWEEP_LAST_PASS.append(now)
        return 0  # never replay history into Slack
    start = min([c["journal_offset"] for c in _RECENT_RESIDENT_COMPLETIONS]
                + [_SWEEP_JOURNAL_START[0]])
    size = _draft_events.offset()
    floor = None
    if size < start:
        # The journal pruned itself to its newest half (draft_events._prune)
        # and every offset above points past its end; read_records would
        # start over at 0 and post a Send block for each settled draft that
        # survived. Read it by time instead: a record older than the last
        # pass less the orphan grace was settled in that pass.
        floor = _SWEEP_LAST_PASS[0] - ORPHAN_DRAFT_GRACE_S - 60
        start = 0
    _SWEEP_LAST_PASS[0] = now
    rebase = size
    # records claimed by a dispatch never reach here: the journal cursor is
    # advanced by claim_since, and the confirmation registry filters the rest
    confirmed = _load_draft_confirms()
    posted = 0
    for pos, ev in _draft_events.read_records(start):
        try:
            ts = datetime.strptime(ev.get("ts", ""), "%Y-%m-%dT%H:%M:%SZ") \
                .replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            ts = None
        if floor is not None:
            if ts is None or ts < floor:
                continue
            rebase = min(rebase, pos)
        run_id = (ev.get("run_id") or "").strip()
        cron = run_id.startswith("cron-")
        if ev.get("action") == "deleted" and not (run_id and not cron):
            _retire_deleted_drafts([ev.get("draft_id") or ""], "sweep")
            continue
        if ev.get("action") != "created" or (run_id and not cron):
            continue
        draft_id = ev.get("draft_id") or ""
        if not draft_id or draft_id in _LATE_DRAFTS_SEEN or draft_id in confirmed:
            continue
        if ts is None:
            continue
        owner = None
        if cron:
            # A cron agent's draft: no dispatch will claim it; the Send
            # block goes to the channel root now.
            owner = {"channel": CHANNEL_ID, "thread_ts": ""}
            log.info(f"Cron draft detected ({run_id}): ...{draft_id[-20:]}")
        for c in reversed(_RECENT_RESIDENT_COMPLETIONS) if not cron else []:
            if _anchor_owns(c, ts):
                owner = c
                break
        if owner is None:
            if now - ts < ORPHAN_DRAFT_GRACE_S:
                continue  # an anchor may still arrive
            owner = {"channel": CHANNEL_ID, "thread_ts": ""}
            log.warning(f"Draft ...{draft_id[-20:]} has no dispatch; posting its "
                        f"Send block at the channel root")
        elif not cron:
            log.info(f"Late draft detected after resident turn: ...{draft_id[-20:]} "
                     f"-> thread {owner['thread_ts']}")
        _LATE_DRAFTS_SEEN.add(draft_id)
        system, acct = _draft_events.system_of([ev], draft_id)
        if _post_new_draft(owner["channel"], owner["thread_ts"], draft_id, system, acct):
            posted += 1
    if floor is not None:
        # Offsets into the pruned layout: nothing before `rebase` needs
        # another look.
        _SWEEP_JOURNAL_START[0] = rebase
        for c in _RECENT_RESIDENT_COMPLETIONS:
            c["journal_offset"] = min(c["journal_offset"], rebase)
    _SWEEP_JOURNAL_START[0] = max(_SWEEP_JOURNAL_START[0],
                                  min(c["journal_offset"] for c in _RECENT_RESIDENT_COMPLETIONS)
                                  if _RECENT_RESIDENT_COMPLETIONS else _SWEEP_JOURNAL_START[0])
    return posted
