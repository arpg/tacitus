#!/usr/bin/env python3
"""reply_anchor: which message of a thread an Outlook reply goes under.

A ledger row's source can be an older message of its thread, from before
someone was added. create-reply then moves the reply under a newer
message, so the quoted text is current and the people added later are on
it, but only when every one of these holds:

  1. The newer message counts: it is in a folder the owner reads (the
     Inbox or a folder under it, or Archive), and a person wrote it, not
     an automatic reply, a meeting message, a delivery report or a read
     receipt (`automatic`, `plain_kind`).
  2. Its sender is someone the reply reaches anyway: the sender of the
     message asked for, or one of its recipients. With --sender-only, the
     sender of the message asked for alone.
  3. Nothing of the owner's is passed over: the message asked for is not
     his own, and the newer message came after his last message in the
     thread, so no text or person he added is lost.
  4. The reply reaches every person it reached before (with
     --sender-only, the same person and no one else).

The newest message that meets all four is chosen. When a newer message
counts but fails 2 or 4, the reply stays where the caller put it, and
`note` says why in one line. Pure: graph_client.reply_anchor reads the
thread and passes in the two checks that need Graph (`read_folder`,
`plain`). The line names dates and counts only, never a person or a
subject, so it is safe for a lane that reads kept mail as a fixed line.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Callable, Iterable

# Subjects that Outlook and mail servers write on mail no person wrote.
AUTO_SUBJECTS = (
    "automatic reply:", "auto:", "autoreply:", "auto-reply:", "auto reply:", "out of office",
    "accepted:", "declined:", "tentative:", "tentatively accepted:", "canceled:",
    "cancelled:", "new time proposed:", "undeliverable:", "undelivered mail",
    "delivery status notification", "mail delivery failed", "delivery has failed",
    "returned mail:", "read:", "not read:", "recall:",
)
AUTO_SENDER = re.compile(r"^(mailer-daemon|postmaster|microsoftexchange[0-9a-f]*)@", re.I)

# PR_MESSAGE_CLASS (graph_client.MESSAGE_CLASS_PROPERTY): a message a
# person wrote is IPM.Note, or a signed or encrypted IPM.Note.SMIME. An
# automatic reply is IPM.Note.Rules.OofTemplate.Microsoft, a meeting
# message IPM.Schedule.Meeting.*, a delivery report or read receipt
# REPORT.*.
_CLASS_ID = re.compile(r"^string\s+0x0*1a$", re.I)

# Headers that mark a message as sent by a machine (RFC 3834 and the
# common vendor forms). Mail that never left the organization has no
# headers; its class answers alone.
_AUTO_HEADERS = ("x-auto-response-suppress", "x-autoreply", "x-autorespond")


def addr(recipient) -> str:
    """The lowercased address of one Graph recipient, or ''."""
    if not isinstance(recipient, dict):
        return ""
    return str((recipient.get("emailAddress") or {}).get("address") or "").strip().lower()


def _list(value) -> list:
    return value if isinstance(value, list) else []


def people(m: dict) -> set:
    """Everyone on a message: its sender, Reply-To, To and Cc."""
    out = {addr(m.get("from"))}
    for key in ("replyTo", "toRecipients", "ccRecipients"):
        out |= {addr(r) for r in _list(m.get(key))}
    return out - {""}


def reach(m: dict, own: set, sender_only: bool = False) -> set:
    """Who a reply to `m` goes to besides the owner, as Outlook makes it:
    the Reply-To (else the sender), and on a reply-all To and Cc too."""
    out = {addr(r) for r in _list(m.get("replyTo"))} - {""} or {addr(m.get("from"))}
    if not sender_only:
        for key in ("toRecipients", "ccRecipients"):
            out |= {addr(r) for r in _list(m.get(key))}
    return out - set(own) - {""}


def when(m: dict) -> str:
    return str(m.get("receivedDateTime") or m.get("sentDateTime") or "")


def automatic(m: dict) -> bool:
    """What the listing alone shows of mail no person wrote: a meeting
    message (its @odata.type), a subject Outlook or a mail server writes,
    a mail server's sender."""
    if "eventmessage" in str(m.get("@odata.type") or "").lower():
        return True
    if str(m.get("subject") or "").strip().lower().startswith(AUTO_SUBJECTS):
        return True
    return bool(AUTO_SENDER.match(addr(m.get("from"))))


def plain_kind(m: dict) -> bool:
    """Whether one message, read with its class and headers
    (graph_client.message_is_plain), is mail a person wrote. A message
    whose class is not in the answer is not."""
    cls = ""
    for prop in _list(m.get("singleValueExtendedProperties")):
        if isinstance(prop, dict) and _CLASS_ID.match(str(prop.get("id") or prop.get("propertyId") or "")):
            cls = str(prop.get("value") or "").strip().lower()
    if not (cls == "ipm.note" or cls.startswith("ipm.note.smime")):
        return False
    for h in _list(m.get("internetMessageHeaders")):
        if not isinstance(h, dict):
            continue
        name = str(h.get("name") or "").strip().lower()
        value = str(h.get("value") or "").strip().lower()
        if name in _AUTO_HEADERS:
            return False
        if name == "auto-submitted" and value not in ("", "no"):
            return False
        if name == "precedence" and value in ("auto_reply", "auto-reply"):
            return False
        if name == "content-type" and value.startswith("multipart/report"):
            return False
    return True


def choose(asked: dict, thread: Iterable[dict], own: set, *, sender_only: bool = False,
           read_folder: Callable[[str], bool], plain: Callable[[str], bool]) -> dict:
    """The message a reply to `asked` goes under, from `thread` (its
    conversation's messages, any order, drafts included or not).

    Returns {"id": the newer message's id, "received", "added": how many
    people it reaches that `asked` did not} when the reply moves; else
    {"id": ""} and, when a newer message counted but was passed over,
    "why" ("sender": from someone the reply does not reach, "drops": it
    leaves out someone the reply reaches), "received", "dropped" and
    "added". The checks that read Graph run on the fewest messages:
    `read_folder` on a message that passed the listing's own test,
    `plain` on one that is chosen or whose refusal is reported."""
    own = {str(a).lower() for a in own}
    asked_from = addr(asked.get("from"))
    if not asked_from or asked_from in own:
        return {"id": ""}
    msgs = [m for m in thread if isinstance(m, dict) and not m.get("isDraft") and m.get("id")]
    floor = max([when(asked)] + [when(m) for m in msgs if addr(m.get("from")) in own])
    before = reach(asked, own, sender_only)
    senders = {asked_from} if sender_only else people(asked) - own
    newer = sorted((m for m in msgs if m.get("id") != asked.get("id")
                    and addr(m.get("from")) not in own and when(m) > floor),
                   key=when, reverse=True)
    passed = None
    for m in newer:
        if automatic(m) or not read_folder(str(m.get("parentFolderId") or "")):
            continue
        after = reach(m, own, sender_only)
        why = ""
        if addr(m.get("from")) not in senders:
            why = "sender"
        elif (after != before) if sender_only else not before <= after:
            why = "drops"
        if why:
            if passed is None and plain(m["id"]):
                passed = {"why": why, "received": when(m), "dropped": len(before - after),
                          "added": len(after - before)}
            continue
        if not plain(m["id"]):
            continue
        return {"id": m["id"], "received": when(m), "added": len(after - before)}
    return {"id": "", **(passed or {})}


def _people(n: int) -> str:
    return "1 person" if n == 1 else f"{n} people"


def _date(iso: str, tz=None) -> str:
    try:
        d = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return iso[:16].replace("T", " ")
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    d = d.astimezone(tz or timezone.utc)
    return f"{d:%b} {d.day}, {d:%H:%M}" + ("" if tz else " UTC")


def note(decision: dict, tz=None) -> str:
    """The one line create-reply prints for `decision` (choose's answer,
    or {"latest": True, "received"} for a --to reply that create-reply put
    under the thread's newest message): where the reply went and why, or
    '' when nothing newer counted."""
    if not decision:
        return ""
    at = _date(decision.get("received") or "", tz)
    if decision.get("latest"):
        return (f"The reply goes under the newest message in this thread, of {at}, not under "
                "the message asked for. It goes to the people named with --to.")
    if decision.get("id"):
        added = decision.get("added") or 0
        reach_line = (f"It also reaches {_people(added)} added since." if added
                      else "It reaches the same people.")
        return (f"The reply goes under the newer message of {at} in this thread, "
                f"not under the message asked for. {reach_line}")
    why = decision.get("why")
    if why == "sender":
        return (f"The reply stays under the message asked for. The newer message of {at} "
                "is from someone the reply does not reach.")
    if why == "drops":
        line = (f"The reply stays under the message asked for. Under the newer message of {at} "
                f"it would not reach {_people(decision.get('dropped') or 0)} it reaches now")
        added = decision.get("added") or 0
        return line + (f", and it would reach {_people(added)} more." if added else ".")
    return ""


STALE_NOTE = ("The message asked for has moved, so its id is no longer valid. The reply goes "
              "under the newest message in this thread.")
