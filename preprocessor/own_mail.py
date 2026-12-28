#!/usr/bin/env python3
"""Whether the user sent a message, from what his mailbox says.

The keep rules (mail_privacy.py, privacy_rules.py) ask here before they
count a message as the user's own.

Outlook: a sent message is in the mailbox's Sent Items folder
(`parentFolderId` is the id of the well-known folder `sentitems`).

Gmail: a sent message has the label SENT, none of DRAFT, INBOX, SPAM and
TRASH, and none of the header fields a mail server writes on a message it
delivers (DELIVERY_HEADERS). All of these are needed. The Gmail readers
(gmail_client.py, gmail_backend.py) hold the labels and the headers, so
they answer with gmail_sent() and hand the answer on as SENT_COPY. The
Outlook read verbs (graph_actions.py) put the same key on each row that
names the user as its sender.

In both, the sender must be an address of the user too. Whatever cannot be
seen counts as "no": the message is then read and scored like anyone
else's, which can only keep it closer. So a sent message the user moved to
another folder is not his own here, and neither is one sent as him by
other software, unless the mailbox keeps a sent copy of it.
"""

from __future__ import annotations

import re

SENT_COPY = "sent_copy"     # on a row a reader made: whether the mailbox shows it as sent

# The trace and result fields a receiving or relaying server adds: RFC 5321
# (4.4: Received, Return-Path), RFC 7208 (Received-SPF), RFC 8601
# (Authentication-Results), RFC 8617 (ARC-*), RFC 9228 (Delivered-To), and
# the X-Google- and X-Received forms of the same. Received itself is left
# out: a message sent through Gmail's own SMTP service carries one.
DELIVERY_HEADERS = ("Delivered-To", "X-Delivered-To", "X-Original-To", "Envelope-To",
                    "Return-Path", "X-Received", "Received-SPF", "X-Received-SPF",
                    "Authentication-Results", "X-Original-Authentication-Results",
                    "ARC-Seal", "ARC-Message-Signature", "ARC-Authentication-Results",
                    "X-Forwarded-To", "X-Forwarded-For")
_DELIVERY = frozenset(h.lower() for h in DELIVERY_HEADERS)
# The ones only the last delivery writes. A sending service may add
# Authentication-Results and ARC-* itself, so on an Outlook message, whose
# folder is the proof, those say nothing.
_LAST_DELIVERY = frozenset({"delivered-to", "x-delivered-to", "x-original-to", "envelope-to",
                            "return-path", "x-received", "received-spf"})
_NOT_SENT_LABELS = frozenset({"DRAFT", "INBOX", "SPAM", "TRASH"})


def gmail_sent(labels, headers) -> bool:
    """Whether a Gmail message is a copy Gmail kept of a message sent from
    the account. `headers` are its header names, read with DELIVERY_HEADERS
    asked for."""
    names = {str(h).lower() for h in headers or ()}
    labels = set(labels or ())
    return ("SENT" in labels and not labels & _NOT_SENT_LABELS and bool(names)
            and not names & _DELIVERY)


def _address(m: dict) -> str:
    frm = m.get("from")
    if isinstance(frm, dict):
        frm = (frm.get("emailAddress") or frm).get("address")
    return str(frm or "").strip().lower()


def from_line_names(m: dict, user) -> bool:
    """Whether the sender line names the user. A label, never a proof."""
    return _address(m) in (user or ())


# (mail client, id of its Sent Items folder), the last client asked for.
_SENT_FOLDER: tuple = (None, "")


def _client(graph):
    """The mail client itself: a tick's shared reads wrap it anew each time."""
    return getattr(graph, "_client", None) or graph


def sent_folder(graph) -> str:
    """The id of the mailbox's Sent Items folder. Raises when it cannot be
    read; only an id that was read is kept."""
    global _SENT_FOLDER
    client = _client(graph)
    held, fid = _SENT_FOLDER
    if held is client and fid:
        return fid
    fid = str((graph.get_folder("sentitems") or {}).get("id") or "")
    if not fid:
        raise LookupError("the mailbox gives no id for Sent Items")
    _SENT_FOLDER = (client, fid)
    return fid


def sent_by_user(m: dict, user, graph=None, *, strict: bool = False) -> bool:
    """Whether the user sent `m` (a Graph-shaped message, or a read verb's
    row): the sender line names him and the mailbox shows it as sent. The
    message must say where the mailbox keeps it (SENT_COPY or
    `parentFolderId`), else the answer is no. When the id of Sent Items
    cannot be read the answer is no too; with `strict` that error is raised,
    for a caller that can come back."""
    if not from_line_names(m, user) or m.get("isDraft") or m.get("is_draft"):
        return False
    if SENT_COPY in m:
        return m[SENT_COPY] is True
    folder = m.get("parentFolderId")
    if not folder or folder == "SENT" or graph is None:
        # Gmail's label by itself is not the proof (gmail_sent).
        return False
    try:
        return folder == sent_folder(graph)
    except Exception:
        if strict:
            raise
        return False


def delivered(m: dict) -> bool:
    """Whether the headers of a message in Sent Items say that it was
    delivered to the mailbox, so it was not sent from it. False when the
    message shows no headers, as a sent copy mostly does."""
    return any(str((h or {}).get("name") or "").lower() in _LAST_DELIVERY
               for h in m.get("internetMessageHeaders") or [])


# What Outlook and Gmail put before the subject of an automatic reply, in
# English and in the languages Outlook is most used in.
_AUTO_SUBJECT = re.compile(
    r"^\s*(automatic reply|auto(matic)?[- ]?reply|out of office|automatische antwort|automatisch antwoord"
    r"|r[ée]ponse automatique|respuesta autom[áa]tica|risposta automatica|resposta autom[áa]tica)\s*:",
    re.IGNORECASE)


# The headers automatic() reads.
AUTOMATIC_HEADERS = ("Auto-Submitted", "X-Autoreply", "X-Autorespond", "Precedence")


def automatic(m: dict) -> bool:
    """Whether a message is an automatic reply (RFC 3834: Auto-Submitted
    with a value other than `no`), which is nobody writing to anyone: no
    word of the user's own, and no ask of another person's.
    X-Auto-Response-Suppress only asks the other side for no automatic
    answer, so it does not count."""
    for h in m.get("internetMessageHeaders") or []:
        name = str((h or {}).get("name") or "").lower()
        value = str((h or {}).get("value") or "").strip().lower()
        if name == "auto-submitted" and value.split(";")[0].strip() not in ("", "no"):
            return True
        if name in ("x-autoreply", "x-autorespond") and value not in ("", "no"):
            return True
        if name == "precedence" and value == "auto_reply":
            return True
    return bool(_AUTO_SUBJECT.match(str(m.get("subject") or "")))
