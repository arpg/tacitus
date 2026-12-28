"""Confirmation cards: one pure function per card kind, from the
builder's inputs to a ConfirmationCard, and _post_card, which posts one
and records it in the card registry.

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import dataclasses
import json
import logging
from preprocessor import brand as _brand, chat as _chat

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py when it imports this module (chatbot.bind):
# the bot's own objects, made once at its start and never replaced.
BOUND = ("FRONTEND", "_CARDS")
FRONTEND = None
_CARDS = None


# ── Confirmation cards ─────────────────────────────────────────────────
# One pure function per card kind: the builder's already-computed inputs
# in, a ConfirmationCard out. The frontend renders it (Block Kit on Slack,
# goldens in tests/fixtures/slack_cards). _post_card posts one and records
# it in the card registry.

_CARD_EMDASH = "\u2014"
_CARD_ARROW = "\u2192"
_CARD_ELLIPSIS = "\u2026"
_CARD_LQUOTE, _CARD_RQUOTE = "\u201c", "\u201d"
_CARD_BULLET = "\u2022"


def _model_signin_app() -> bool:
    """The web app is here, alone or beside Slack: the one place where a
    card takes a pasted code."""
    return any(isinstance(getattr(fe, "settings_pages", None), dict)
               for fe in (FRONTEND, getattr(FRONTEND, "shadow", None)))


def _draft_fallback(title: str, head: list, draft: dict) -> str:
    """The notification text of a draft card: title, head lines, the
    recipients, the subject and the first 500 characters of the body, each
    value inert (card_text.inert), so it renders as written."""
    inert = _chat.card_text.inert
    lines = [title] + head + [f"*To:* {inert(draft['to'], 0)}"]
    if draft.get("from"):
        lines.append(f"*From:* {inert(draft['from'], 0)}")
    if draft.get("cc"):
        lines.append(f"*CC:* {inert(draft['cc'], 0)}")
    if draft.get("bcc"):
        lines.append(f"*BCC:* {inert(draft['bcc'], 0)}")
    lines.append(f"*Subject:* {inert(draft['subject'])}")
    if draft.get("attachments"):
        lines.append(f"*Attached:* {inert(', '.join(draft['attachments']))}")
    lines += [""] + ([inert(ln, 0) if ln.strip() else ""
                      for ln in draft["body"][:500].splitlines()] or [""])
    return "\n".join(lines)


def _card_fits(card: "_chat.ConfirmationCard") -> bool:
    """True when one card on this frontend shows the card's whole body and
    quoted thread (ChatFrontend.card_fits). The fingerprint covers the
    whole body, so a Send approval is offered only when the card shows all
    of it."""
    fits = getattr(FRONTEND, "card_fits", None)
    if fits is None:
        return len(card.body or "") + len(card.quoted or "") <= 2800
    return bool(fits(card))


def _answered_line(entry: dict) -> str:
    """What a card and Draft say of a draft whose thread has his answer
    already (`answered` on its registry row, drafts.py)."""
    if entry.get("answered_by_send"):
        return "A reply already went out in this thread. The draft is still in your Drafts."
    return (f"You answered this in {_mail_client_name(entry.get('email_system') or 'outlook')}. "
            "The draft is still in your Drafts.")


def _mail_client_name(email_system: str) -> str:
    return "Gmail" if email_system == "gmail" else "Outlook"


def _long_body_reason(draft: dict) -> str:
    n = len(draft.get("body") or "") + len(draft.get("quoted") or "")
    return f"the body is {n} characters, more than one card here can show"


def _long_body_line(draft: dict, email_system: str = "outlook",
                    button: str = "Send") -> str:
    """The card line for a draft whose body the card cannot show in full."""
    return (f":no_entry: *Not shown in full:* {_long_body_reason(draft)}. This card "
            f"has no {button} button. Open the draft in {_mail_client_name(email_system)} "
            f"to read all of it, and send it from there.")


def _long_body_refusal(draft: dict, email_system: str = "outlook") -> str:
    """The status line for a send click on a draft the card cannot show in
    full (a card posted before the draft grew)."""
    return (f":no_entry: Nothing was sent: {_long_body_reason(draft)}. Open the draft "
            f"in {_mail_client_name(email_system)} to read all of it, and send it "
            f"from there.")


def _no_text_line(draft: dict) -> str:
    """The card line for a draft with no text that carries files
    (create-draft --no-body), or "". The card shows no body then, so this
    line stands where the body would be. Each file name is an inert span."""
    names = [str(n) for n in draft.get("attachments") or [] if n]
    if not names or (draft.get("body") or "").strip() or (draft.get("quoted") or "").strip():
        return ""
    shown = ", ".join(_chat.card_text.inert(n, 300) for n in names)
    return f"*No message text.* {len(names)} file{'s' if len(names) != 1 else ''} attached: {shown}."


def _draft_card_lines(draft: dict, sched_warning: str) -> list:
    """The warning lines of a Send or Schedule card: the scheduling and
    redirect warnings, the remote resources the HTML loads, and for a
    message with no text the files it carries."""
    return [w for w in (sched_warning, draft.get("resource_warning", ""), _no_text_line(draft))
            if w]


def _withhold_approval(card: "_chat.ConfirmationCard", draft: dict, email_system: str,
                       button: str, actions: list,
                       fallback_head: list) -> "_chat.ConfirmationCard":
    """`card` when it fits in one card and shows every field in full, else
    the same card with `actions` (no approval) and a line that says why.
    That card has no default action (`no_default`): a thumbs up or a bare
    code, meant as Send, selects nothing rather than the first action left.
    `fallback_head` goes before the lines in the notification text."""
    cut = _cut_fields(card)
    if cut:
        lines = list(card.lines) + [
            f":no_entry: *Not shown in full:* the {', '.join(cut)} line is longer than "
            f"a card shows. This card has no {button} button. Open the draft in "
            f"{_mail_client_name(email_system)} to read all of it, and send it from there."]
        return dataclasses.replace(card, lines=lines, actions=actions, no_default=True,
                                   fallback_text=_draft_fallback(card.title,
                                                                 fallback_head + lines, draft))
    if _card_fits(card):
        return card
    lines = list(card.lines) + [_long_body_line(draft, email_system, button)]
    return dataclasses.replace(card, lines=lines, actions=actions, no_default=True,
                               fallback_text=_draft_fallback(card.title, fallback_head + lines,
                                                             draft))


def _cut_fields(card: "_chat.ConfirmationCard") -> list:
    """The labels of the fields a card shows cut (card_text.field_limit)."""
    ct = _chat.card_text
    return [f.label for f in card.fields
            if ct.was_cut(ct.one_line(ct.strip_inert(f.value), ct.field_limit(f.label)))]


def _draft_sendable(card: "_chat.ConfirmationCard") -> bool:
    """True when the card offers the approval (Send or Schedule)."""
    return any(a.id in ("approve_send", "approve_schedule_send") for a in card.actions)


# The mail systems whose drafts the router's check reads
# (_reconcile_vanished_drafts): a send from the mail program settles such a
# card by itself, so it carries no "Done: I sent it". A Gmail card needs its
# account for that read; a card the check cannot read keeps the button.
_SENT_SEEN_SYSTEMS = ("outlook", "gmail")


def _sends_seen(email_system: str, gmail_email: str = "") -> bool:
    """True when the router's check sees this card's draft leave Drafts."""
    return email_system in _SENT_SEEN_SYSTEMS and (email_system != "gmail" or bool(gmail_email))


def _send_card(channel: str, thread_ts: str, draft_id: str, draft: dict,
               sched_warning: str = "", email_system: str = "outlook",
               gmail_email: str = "") -> "_chat.ConfirmationCard":
    """The :lock: Send card. `draft` is _fetch_draft_body's result and
    `sched_warning` the warning lines (scheduling preflight, redirect
    links). The buttons share one value,
    which carries the original channel so results go back to the thread.
    "Done: I sent it" is only on a card whose send from the mail program
    the router's check cannot see (_sends_seen).
    The card carries the whole body: the authored part, then the quoted
    thread, which the frontend shows collapsed. A draft that does not fit
    in one card gets no Send button and no default action: a thumbs up or a
    bare code selects nothing, and Edit has its own pencil chip."""
    value = {"thread_ts": thread_ts, "draft_id": draft_id,
             "conversation_id": draft.get("conversation_id", ""),
             "ea_channel": channel, "email_system": email_system,
             "gmail_email": gmail_email}
    fields = [_chat.CardField("To", draft["to"])]
    if email_system == "gmail":
        # The fingerprint covers From; the account it goes out from is the
        # draft's From header, or the account itself when the draft names none.
        fields.append(_chat.CardField("From", draft.get("from") or gmail_email))
    if draft.get("cc"):
        fields.append(_chat.CardField("CC", draft["cc"]))
    if draft.get("bcc"):
        fields.append(_chat.CardField("BCC", draft["bcc"]))
    if draft.get("reply_to"):
        fields.append(_chat.CardField("Reply-To", draft["reply_to"]))
    fields.append(_chat.CardField("Subject", draft["subject"]))
    if draft.get("attachments"):
        fields.append(_chat.CardField("Attached", ", ".join(draft["attachments"])))
    title = ":lock: *Confirm send*"
    lines = _draft_card_lines(draft, sched_warning)
    send = _chat.CardAction("approve_send", ":outbox_tray: Send", value, "primary", "send")
    cancel = _chat.CardAction("cancel_send", "Cancel", value, "danger", "cancel")
    edit = _chat.CardAction("edit_draft", ":pencil2: Edit", value, "", "edit")
    rest = [_chat.CardAction("draft_handled", ":white_check_mark: No reply needed", value, "",
                             "handled")]
    if not _sends_seen(email_system, gmail_email):
        rest.append(_chat.CardAction("sent_myself", ":incoming_envelope: Done: I sent it", value,
                                     "", "sent"))
    card = _chat.ConfirmationCard(
        kind="send", title=title, fields=fields,
        lines=lines,
        body=draft["body"] or "",
        quoted=draft.get("quoted", "") or "",
        actions=[send, cancel, edit] + rest,
        block_id=f"confirm_send_{thread_ts}",
        fallback_text=_draft_fallback(title, lines, draft),
        thread_ts=thread_ts, ea_channel=channel,
        content_fingerprint=draft.get("fingerprint", "") or "")
    return _withhold_approval(card, draft, email_system, "Send", [edit, cancel] + rest, [])


def _schedule_card(channel: str, thread_ts: str, draft_id: str, draft: dict,
                   send_after: str, when: str, description: str = "",
                   ledger_id: str = "", sched_warning: str = "") -> "_chat.ConfirmationCard":
    """The :lock: Schedule card for one deferred send. `when` is
    _format_send_after(send_after). Slack caps a button value at 2000
    characters; the description is free text from the LLM, so it is the
    one field cut."""
    value = {"thread_ts": thread_ts, "draft_id": draft_id, "send_after": send_after,
             "description": (description or "Scheduled send")[:300],
             "ledger_id": ledger_id or "", "ea_channel": channel}
    fields = [_chat.CardField("Sends", when), _chat.CardField("To", draft["to"])]
    if draft.get("cc"):
        fields.append(_chat.CardField("CC", draft["cc"]))
    if draft.get("bcc"):
        fields.append(_chat.CardField("BCC", draft["bcc"]))
    if draft.get("reply_to"):
        fields.append(_chat.CardField("Reply-To", draft["reply_to"]))
    fields.append(_chat.CardField("Subject", draft["subject"]))
    title = ":lock: *Confirm scheduled send*"
    lines = _draft_card_lines(draft, sched_warning)
    head = [f"*Sends:* {when}"] + lines
    cancel = _chat.CardAction("cancel_schedule_send", "Cancel", value, "danger", "cancel")
    card = _chat.ConfirmationCard(
        kind="schedule", title=title, fields=fields,
        lines=lines,
        body=draft["body"] or "",
        quoted=draft.get("quoted", "") or "",
        actions=[_chat.CardAction("approve_schedule_send", ":alarm_clock: Schedule",
                                  value, "primary", "schedule"), cancel],
        block_id=f"confirm_schedule_send_{thread_ts}",
        fallback_text=_draft_fallback(title, head, draft),
        thread_ts=thread_ts, ea_channel=channel,
        content_fingerprint=draft.get("fingerprint", "") or "")
    return _withhold_approval(card, draft, "outlook", "Schedule", [cancel],
                              [f"*Sends:* {when}"])


def _card_summary(card: "_chat.ConfirmationCard") -> dict:
    """The recipient and subject fields of a draft card, by label."""
    labels = ("To", "From", "CC", "BCC", "Reply-To", "Subject")
    return {f.label: f.value for f in getattr(card, "fields", None) or [] if f.label in labels}


def _event_values(channel: str, thread_ts: str, approve_value: str) -> tuple:
    """(approve, cancel) button values from _staged_button_value's string.
    Cancel carries the same payload key, so it can release the payload."""
    approve = json.loads(approve_value)
    cancel = {"thread_ts": thread_ts, "ea_channel": channel,
              "payload_ref": approve.get("payload_ref", "")}
    return approve, cancel


# An event card carries everything its click sends to other people: the
# invite text, every attendee, and for a move or a delete the event as the
# owner's own read of the calendar has it. A card that cannot show all of
# that in one message offers no approval. The ceilings are Slack's
# per-message limits less a margin; a frontend whose message is smaller
# says so through card_fits as well.
_EVENT_LINE_CHARS = 2800     # one card line (a Slack section holds 3000)
_EVENT_FIELD_CHARS = 1900    # one card field (a Slack field holds 2000)
_EVENT_MAX_FIELDS = 10       # a Slack fields section holds 10, the headline aside
_EVENT_MAX_LINES = 36        # a Slack message holds 50 blocks


def _show_link_targets(text) -> str:
    """`text` with every link target in plain sight: Slack's `<url|label>`
    and Markdown's `[label](url)` become `label (url)`, and `<url>` the bare
    url. A frontend shows the markup as a label that hides where it points,
    while the calendar stores the text as written."""
    import re
    s = str(text or "")
    s = re.sub(r"<([^<>|\s]+)\|([^<>]*)>",
               lambda m: f"{m.group(2).strip()} ({m.group(1)})" if m.group(2).strip()
               else m.group(1), s)
    s = re.sub(r"\[([^\[\]]*)\]\(([^()\s]+)\)",
               lambda m: f"{m.group(1).strip()} ({m.group(2)})" if m.group(1).strip()
               else m.group(2), s)
    return re.sub(r"<((?:https?|mailto|tel):[^<>|\s]*)>", r"\1", s)


def _card_csv_list(value) -> list:
    """A staged address field (a list or a comma-separated string) as the
    stripped, non-empty addresses, in order."""
    items = value if isinstance(value, (list, tuple)) else str(value or "").split(",")
    return [str(a).strip() for a in items if str(a).strip()]


def _person_text(p) -> str:
    """One attendee as the card shows it: `Name (address)`, or the address.
    A dict is an owner-side read ({name, address, type}); an optional
    attendee or a room says so."""
    if not isinstance(p, dict):
        return str(p).strip()
    addr = str(p.get("address") or "").strip()
    name = _show_link_targets(str(p.get("name") or "").strip())
    text = (f"{name} ({addr})" if name and addr and name.lower() != addr.lower()
            else (addr or name or "(no address)"))
    kind = p.get("type")
    return text + (" (optional)" if kind == "optional" else " (room)" if kind == "resource"
                   else "")


def _people_text(people) -> str:
    """Every person, comma-separated, none left out."""
    return ", ".join(_person_text(p) for p in people)


def _event_text_lines(label: str, text: str) -> list:
    """`label`, then `text` quoted, in lines of at most _EVENT_LINE_CHARS,
    cut at line ends where a line allows. Every character of the text is
    in the lines; link targets are shown."""
    quoted = [f"> {ln}" if ln.strip() else ">"
              for ln in _show_link_targets(text).splitlines()] or [">"]
    out, cur = [label], ""
    for ln in quoted:
        while len(ln) > _EVENT_LINE_CHARS:
            if cur:
                out.append(cur)
                cur = ""
            out.append(ln[:_EVENT_LINE_CHARS])
            ln = "> " + ln[_EVENT_LINE_CHARS:]
        if cur and len(cur) + 1 + len(ln) > _EVENT_LINE_CHARS:
            out.append(cur)
            cur = ""
        cur = f"{cur}\n{ln}" if cur else ln
    if cur:
        out.append(cur)
    return out


def _people_lines(label: str, people) -> list:
    """`label` and every person, on one line or on as many as the list
    needs, each at most _EVENT_LINE_CHARS. A name or an address comes from
    the calendar or the model, so each person is an inert span: a newline
    or markup in a name cannot start a line that reads as a field."""
    inert = _chat.card_text.inert
    out, cur = [], label
    for i, p in enumerate(people):
        piece = inert(_person_text(p), 0) + ("," if i < len(people) - 1 else "")
        if len(cur) + 1 + len(piece) > _EVENT_LINE_CHARS and cur:
            out.append(cur)
            cur = piece
        else:
            cur = f"{cur} {piece}" if cur else piece
    out.append(cur)
    return out


def _event_card_fits(card: "_chat.ConfirmationCard") -> bool:
    """True when one message on this frontend shows the whole event card:
    every field and every line, nothing cut. A field value longer than the
    frontends show (card_text.field_limit, the limit they cut at) is cut on
    the card, so such a card does not fit."""
    if len(card.fields) > _EVENT_MAX_FIELDS + 1 or len(card.lines) > _EVENT_MAX_LINES:
        return False
    if _cut_fields(card):
        return False
    if any(len(f"*{f.label}:* {f.value}") > _EVENT_FIELD_CHARS for f in card.fields):
        return False
    if any(len(ln) > _EVENT_LINE_CHARS for ln in card.lines):
        return False
    fits = getattr(FRONTEND, "card_fits", None)
    return fits is None or bool(fits(card))


def _card_short(label: str, value) -> str:
    """A field of a card that withholds its approval, cut where the
    frontends cut it, with the same visible marker."""
    ct = _chat.card_text
    return ct.one_line(ct.strip_inert(str(value or "")), ct.field_limit(label))


def _withhold_event_approval(card: "_chat.ConfirmationCard", short_fields: list,
                             short_lines: list, button: str, where: str,
                             cancel: "_chat.CardAction") -> "_chat.ConfirmationCard":
    """`card` when it fits in one message and shows every field in full,
    else a short card with `short_fields` (each cut), `short_lines`, a line
    that says why, and only `cancel`: a click acts on all of it, so the
    owner sees all of it first or there is no click."""
    if _event_card_fits(card):
        return card
    fields = [_chat.CardField(f.label, _card_short(f.label, f.value)) for f in short_fields]
    cut = _cut_fields(card)
    why = (f"the {', '.join(cut)} line is longer than a card shows" if cut
           else "one message here cannot show every detail the "
                f"{button} button acts on")
    lines = list(short_lines) + [
        f":no_entry: *Not shown in full:* {why}, so this card has no {button} button. "
        f"{where}"]
    return dataclasses.replace(
        card, fields=fields, lines=lines, actions=[cancel], no_default=True,
        fallback_text="\n".join([card.title] + [f"*{f.label}:* {f.value}" for f in fields]
                                + lines))


def _event_card(channel: str, thread_ts: str, subject: str, start: str, end: str,
                attendees: str, location: str, repeat_summary: str, hold: bool,
                approve_value: str, optional_attendees: str = "",
                warning: str = "", calendar: str = "",
                body: str = "", closing: list | None = None) -> "_chat.ConfirmationCard":
    """The :lock: Create card for a calendar invite. `location` is already
    resolved, `repeat_summary` is _repeat_summary(repeat) or "", and
    `approve_value` is _staged_button_value's string. `calendar` is the
    Google account the event goes on, "" for Outlook; the card of a Google
    event with no guests names the calendar in their place. `body` is
    the event text as the calendar gets it (with the join block of an
    online invite). The card shows every attendee and all of the text, or
    it has no Create button. `closing` is the text (already inert) of each
    ledger row the press will close, one "Closes:" line each."""
    approve, cancel = _event_values(channel, thread_ts, approve_value)
    required = _card_csv_list(attendees)
    optional = _card_csv_list(optional_attendees)
    guests = bool(required or optional)
    title = (":lock: *Confirm calendar event*" if calendar and not guests
             else ":lock: *Confirm calendar invite*")
    location = _show_link_targets(location)
    fields = [_chat.CardField("Subject", _show_link_targets(subject)),
              _chat.CardField("When", f"{start} to {end}")]
    short = list(fields)
    if calendar:
        fields.append(_chat.CardField(
            "Calendar", f"{calendar} (Google)" if guests else f"{calendar} (Google, no invites)"))
        short.append(fields[-1])
    if guests or not calendar:
        fields.append(_chat.CardField("Attendees", _people_text(required) or "none"))
        short.append(_chat.CardField(
            "Attendees", f"{len(required)} required, {len(optional)} optional"))
    if optional:
        fields.append(_chat.CardField("Optional", _people_text(optional)))
    if location:
        fields.append(_chat.CardField("Location", location))
        short.append(fields[-1])
    if repeat_summary:
        fields.append(_chat.CardField("Repeats", repeat_summary))
        short.append(fields[-1])
    fallback = [title] + [f"*{f.label}:* {f.value}" for f in fields]
    if hold:
        fields.append(_chat.CardField("Hold", f"tentative, tagged EA Hold; {_brand.assistant()} may "
                                              "clear it later without asking"))
        fallback.append("*Hold:* tentative, tagged EA Hold")
    lines = [warning] if warning else []
    if warning:
        fallback.append(warning)
    for text in closing or ():
        lines.append(f"*Closes:* {text}")
        fallback.append(lines[-1])
    # The payload store refused and the inline button value shed the text
    # (_staged_button_value): a click would create the event without the
    # text this card shows, so the card offers no Create.
    unstored = bool(body) and "event" in approve and "body" not in (approve.get("event") or {})
    if unstored:
        lines.append(":no_entry: The bot could not store this invite's text, so this card "
                     f"has no Create button. Ask {_brand.assistant()} to stage it again.")
    head_lines = list(lines)
    if body:
        # Last, so no line after it can join the quote.
        label = ("*Invite text (every invitee gets it):*" if required or optional
                 else "*Event text:*")
        lines = lines + _event_text_lines(label, body)
    cancel_action = _chat.CardAction("cancel_event", "Cancel", cancel, "danger", "cancel")
    create = _chat.CardAction("approve_event", ":calendar: Create", approve, "primary", "create")
    card = _chat.ConfirmationCard(
        kind="event", title=title, fields=fields,
        lines=lines,
        actions=[cancel_action] if unstored else [create, cancel_action],
        no_default=unstored,
        block_id=f"confirm_event_{thread_ts}", fallback_text="\n".join(fallback),
        thread_ts=thread_ts, ea_channel=channel)
    where = (f"Ask {_brand.assistant()} to stage it again." if unstored else
             f"Create it in {'Google Calendar' if calendar else 'Outlook'} yourself, "
             f"or ask {_brand.assistant()} to shorten it.")
    return _withhold_event_approval(card, short, head_lines, "Create", where, cancel_action)


def _card_guests(people: list) -> list:
    """The people of an event who are mailed about it: no room, and not a
    Google event's own `kept` entry (the calendar's owner)."""
    return [p for p in people if p.get("type") != "resource" and not p.get("kept")]


def _mailed_people(people: list) -> str:
    """Who gets the mail about an event, in the words of its card, "" for no
    one. A Google list shows the calendar's own entry too, which gets none."""
    n = len(_card_guests(people))
    if any(p.get("kept") for p in people):
        return "" if not n else "the other guest" if n == 1 else f"the other {n} guests"
    return "" if not n else "the guest" if n == 1 else f"all {n} attendees"


def _attendee_change(current: list, required, optional):
    """What a reschedule's attendee fields do to the event, as Outlook's
    update does it (graph_client.update_event) and Google's
    (event_guests.merged): None when the staged change names no attendees,
    else (after, added, removed, retyped). A required list replaces the
    people on the event; anyone optional who stays stays optional;
    `optional` makes more people optional; rooms stay booked, and so does a
    Google event's own `kept` entry. Every list holds {name, address, type}
    dicts."""
    req, opt = _card_csv_list(required), _card_csv_list(optional)
    if not req and not opt:
        return None
    people = _card_guests(current)
    rooms = [p for p in current if p.get("type") == "resource" or p.get("kept")]
    own = {str(p.get("address") or "").lower() for p in rooms if p.get("kept")}
    if not req:
        req = [str(p.get("address") or "") for p in people]
    was_opt = {str(p.get("address") or "").lower() for p in people
               if p.get("type") == "optional"}
    keep = {a.lower() for a in req + opt}
    opt_set = {a.lower() for a in opt} | (was_opt & keep)
    names = {str(p.get("address") or "").lower(): p.get("name", "") for p in current}
    after, seen = [], set()
    for a in req + opt:
        if not a or a.lower() in seen or a.lower() in own:
            continue
        seen.add(a.lower())
        after.append({"address": a, "name": names.get(a.lower(), ""),
                      "type": "optional" if a.lower() in opt_set else "required"})
    before = {str(p.get("address") or "").lower(): p for p in people}
    now = {p["address"].lower(): p for p in after}
    added = [p for k, p in now.items() if k not in before]
    removed = [p for k, p in before.items() if k not in now]
    retyped = [p for k, p in now.items()
               if k in before and before[k].get("type") != p["type"]]
    return after + rooms, added, removed, retyped


def _event_head_fields(current: dict, calendar: str) -> list:
    """The fields a move or a delete card opens with, all from the
    owner-side read: the title, the calendar, the time, the organizer, the
    series and a cancelled state."""
    fields = [_chat.CardField("Event", _show_link_targets(current.get("subject") or "(no title)"))]
    if calendar:
        fields.append(_chat.CardField("Calendar", f"{calendar} (Google)"))
    fields.append(_chat.CardField("When", current.get("when") or "unknown"))
    if current.get("is_organizer"):
        fields.append(_chat.CardField("Organizer", "you"))
    else:
        fields.append(_chat.CardField(
            "Organizer", _show_link_targets(current.get("organizer") or "unknown")))
    if current.get("series") == "series":
        fields.append(_chat.CardField("Series", "the whole series: every occurrence"))
    elif current.get("series") == "occurrence":
        fields.append(_chat.CardField("Series", "this one occurrence of a series"))
    if current.get("cancelled"):
        fields.append(_chat.CardField("Status", "cancelled"))
    return fields


def _event_update_card(channel: str, thread_ts: str, current: dict, change: dict,
                       approve_value: str, calendar: str = "") -> "_chat.ConfirmationCard":
    """The :lock: Reschedule card, or the Change card when the staged change
    names no new time. `current` is the bot's own read of the
    event (_read_calendar_event): the card shows the event from that read,
    never from the staged labels. `change` is the staged request (subject,
    when, attendees, optional_attendees, location), shown as what it
    changes: a staged subject that differs from the event's is a rename.
    `calendar` is the Google account the event is on, "" for Outlook."""
    approve, cancel = _event_values(channel, thread_ts, approve_value)
    fields = _event_head_fields(current, calendar)
    if change.get("when"):
        fields.append(_chat.CardField("New time", change["when"]))
    old_title = str(current.get("subject") or "")
    new_title = str(change.get("subject") or "")
    if new_title.strip() and new_title.strip() != old_title.strip():
        fields.append(_chat.CardField(
            "Rename", f"{_show_link_targets(old_title) or '(no title)'} {_CARD_ARROW} "
                      f"{_show_link_targets(new_title)}"))
    old_loc = str(current.get("location") or "")
    new_loc = str(change.get("location") or "")
    if new_loc.strip() and new_loc.strip() != old_loc.strip():
        fields.append(_chat.CardField(
            "Location", f"{_show_link_targets(old_loc) or 'none'} {_CARD_ARROW} "
                        f"{_show_link_targets(new_loc)}"))
    elif old_loc:
        fields.append(_chat.CardField("Location", _show_link_targets(old_loc)))
    people = list(current.get("attendees") or [])
    delta = _attendee_change(people, change.get("attendees"), change.get("optional_attendees"))
    if delta is None:
        after = people
        lines = (_people_lines(f"*Attendees ({len(after)}):*", after) if after
                 else ["*Attendees:* none"])
    else:
        after, added, removed, retyped = delta
        lines = _people_lines(f"*Attendees after the change ({len(after)}):*", after)
        for label, group in (("Added", added), ("Removed", removed),
                             ("Changed between required and optional", retyped)):
            if group:
                lines += _people_lines(f"*{label} ({len(group)}):*", group)
    mailed = _mailed_people(after)
    mailer = "Google" if calendar else "Outlook"
    if not calendar or after:
        if not current.get("is_organizer"):
            lines.append(f":warning: You do not organize this event. {mailer} can refuse "
                         "the change, or change only your own copy.")
        elif mailed:
            lines.append(f"{mailer} mails the change to {mailed}.")
    verb = "Reschedule" if change.get("when") else "Change"
    title = f":lock: *Confirm {verb.lower()}*"
    cancel_action = _chat.CardAction("cancel_event_update", "Cancel", cancel, "danger",
                                     "cancel")
    card = _chat.ConfirmationCard(
        kind="event_update", title=title, fields=fields, lines=lines,
        actions=[_chat.CardAction("approve_event_update", f":calendar: {verb}", approve,
                                  "primary", verb.lower()), cancel_action],
        block_id=f"confirm_event_update_{thread_ts}",
        fallback_text="\n".join([title] + [f"*{f.label}:* {f.value}" for f in fields]),
        thread_ts=thread_ts, ea_channel=channel)
    where = f"Make the change in {'Google Calendar' if calendar else 'Outlook'} yourself."
    return _withhold_event_approval(card, fields, [], verb, where, cancel_action)


def _event_delete_card(channel: str, thread_ts: str, current: dict, approve_value: str,
                       calendar: str = "", staged_subject: str = "") -> "_chat.ConfirmationCard":
    """The :lock: Delete card, from the bot's own read of the event
    (`current`, _read_calendar_event), never from the staged labels. It
    names the organizer and every attendee, and says when the delete mails
    a cancellation. Delete carries danger; Keep has no style. `calendar` is
    the Google account the event is on, "" for Outlook. `staged_subject`
    is the request's own name for the event; a name that does not match
    the event gets a warning line."""
    approve, cancel = _event_values(channel, thread_ts, approve_value)
    fields = _event_head_fields(current, calendar)
    lines = []
    asked = str(staged_subject or "").strip()
    actual = str(current.get("subject") or "").strip()
    if asked and asked.lower() != actual.lower():
        # Both names are model or calendar text on a card line: inert, so
        # neither can end the line and forge a field after it.
        inert = _chat.card_text.inert
        lines.append(f":warning: The request named this event {_CARD_LQUOTE}"
                     f"{inert(_show_link_targets(asked))}{_CARD_RQUOTE}; the calendar has "
                     f"it as {_CARD_LQUOTE}{inert(_show_link_targets(actual))}{_CARD_RQUOTE}.")
    people = list(current.get("attendees") or [])
    lines += (_people_lines(f"*Attendees ({len(people)}):*", people) if people
              else ["*Attendees:* none"])
    mailed = _mailed_people(people)
    if not calendar or people:
        if current.get("is_organizer") and mailed:
            lines.append(f":warning: You organize this event. Deleting it sends a "
                         f"cancellation to {mailed}.")
        elif not current.get("is_organizer"):
            lines.append("You do not organize this event. Deleting it removes it from "
                         "your calendar.")
    title = ":lock: *Confirm event deletion*"
    keep = _chat.CardAction("cancel_event_delete", "Cancel", cancel, "", "keep")
    card = _chat.ConfirmationCard(
        kind="event_delete", title=title, fields=fields, lines=lines,
        actions=[_chat.CardAction("approve_event_delete", ":wastebasket: Delete", approve,
                                  "danger", "delete"), keep],
        block_id=f"confirm_event_delete_{thread_ts}",
        fallback_text="\n".join([title] + [f"*{f.label}:* {f.value}" for f in fields]),
        thread_ts=thread_ts, ea_channel=channel)
    where = f"Delete it in {'Google Calendar' if calendar else 'Outlook'} yourself."
    return _withhold_event_approval(card, fields, [], "Delete", where, keep)


_ROOM_PICKER_FOOTER = (f"Create hands this thread to {_brand.assistant()}, who registers the project "
                       "from what was discussed; the room opens right after. Or say "
                       "`open a channel for <project id>`.")


def _room_picker_card(channel: str, thread_ts: str, query: str, candidates: list,
                      active: list) -> "_chat.ConfirmationCard":
    """The room picker: the closest projects as Open buttons, a menu of
    every active project (`active` is project_store.list_active()), and a
    Create button. Labels and options go uncut; the renderer cuts them."""
    ctx = {"c": channel, "t": thread_ts}
    shown = [c for c in (candidates or []) if c.get("id")][:3]
    if query:
        head = f":file_folder: No project is called *{query}*."
        if shown:
            head += " The closest ones:"
    else:
        head = ":file_folder: Which project is this conversation about?"
        if shown:
            head += " It reads like one of these:"
    lines = [f"{_CARD_BULLET} *{c.get('name') or c['id']}*  `{c['id']}`" for c in shown]
    actions = [_chat.CardAction("room_open_project", f"Open: {c.get('name') or c['id']}",
                                {"p": c["id"], **ctx}, "", "open")
               for c in shown]
    create_label = (f"Create {_CARD_LQUOTE}{query}{_CARD_RQUOTE}" if query
                    else "Create a project from this thread")
    actions.append(_chat.CardAction("room_create_project", create_label,
                                    {"n": query, **ctx}, "primary", "create"))
    options = [(p["name"] or p["id"], p["id"]) for p in active]
    return _chat.ConfirmationCard(
        kind="room_picker", title=head, lines=lines, actions=actions,
        select=(_chat.CardSelect("room_pick_project", f"Another project{_CARD_ELLIPSIS}",
                                 options) if options else None),
        block_id=f"room-pick::{json.dumps(ctx)}",
        footer=_ROOM_PICKER_FOOTER,
        fallback_text="\n".join([head] + lines) + "\nSay `open a channel for <project id>`.",
        thread_ts=thread_ts, ea_channel=channel)


def _post_card(channel: str, card: "_chat.ConfirmationCard",
               thread_ts: str | None = None) -> "_chat.MessageRef":
    """Post a card and record it in the card registry, unless the frontend
    records its own. A registry write failure is logged; the card is up."""
    ref = FRONTEND.post_card(channel, card, thread_ts=thread_ts)
    if not FRONTEND.supports("registers_cards"):
        try:
            _CARDS.add(ref, card, code=None)
        except Exception as e:
            log.warning(f"card registry write failed: {e}")
    return ref


def _card_ref(channel: str, message_ts: str) -> "_chat.MessageRef":
    """The ref of a card already posted, from its channel and message id."""
    return _chat.MessageRef(channel, message_ts, message_ts)

# ── End confirmation cards ─────────────────────────────────────────────
