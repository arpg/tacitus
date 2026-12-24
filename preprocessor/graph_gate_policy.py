"""The Graph gate's list: what one Microsoft request may do (docs/security-model.md,
The Graph gate). Pure: no network, no file, no clock, so the list is tested
as a table and read in one sitting.

decide() answers one of

  ALLOW    the gate sends the request
  CHECK    the gate reads one fact first (is the message a draft, has the
           event guests) and then allows the request or asks for a
           confirmation
  CONFIRM  the request needs the confirmation of a tap (a send, an event
           with guests, a delete of mail)
  DENY     the gate never sends it

Everything the list does not name is DENY: a mailbox rule, a forwarding
address, the mailbox settings, and every write outside the owner's own mail,
calendar and task lists (the directory, groups, apps, files).

Reads are allowed on the whole API: the sign-in can read, and so can the
owner's processes. A read is a GET; no GET on this API changes anything.
"""
from __future__ import annotations

import re
from typing import NamedTuple, Optional
from urllib.parse import urlsplit

ALLOW, CHECK, CONFIRM, DENY = "allow", "check", "confirm", "deny"

# The two API bases the client uses (graph_client.GRAPH_URL and
# OUTLOOK_REST_URL): scheme, host, and the version prefix of the path.
BASES = (
    ("graph.microsoft.com", "/v1.0"),
    ("outlook.office.com", "/api/v2.0"),
)

# What a confirmation is for. The client names the same words
# (graph_gate_client.confirming).
SEND = "send"
EVENT = "event"
UPDATE_EVENT = "update_event"
DELETE_EVENT = "delete_event"
DELETE_MESSAGE = "delete_message"

# What the gate reads before it decides a CHECK.
IS_DRAFT = "is_draft"        # a message: a draft is the EA's own to delete
NO_GUESTS = "no_guests"      # an event: one with no guests mails nobody

_ID = r"[^/?#]+"


class Decision(NamedTuple):
    verdict: str
    why: str
    action: str = ""       # what a confirmation must name (CONFIRM, CHECK)
    target: str = ""       # the message or event id in the path, when one is
    check: str = ""        # IS_DRAFT or NO_GUESTS (CHECK)
    probe: str = ""        # the path the gate reads for the check


def split(url: str) -> Optional[tuple[str, str]]:
    """(base, path under the base) for a URL on one of the two APIs, else
    None. https only, no user or port in the host, no dot segment and no
    encoded slash in the path, so the path the list reads is the path
    Microsoft serves."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != "https" or parts.netloc != (parts.hostname or ""):
        return None
    path = parts.path
    low = path.lower()
    if "%2f" in low or "%5c" in low or "\\" in path or "//" in path:
        return None
    if any(seg in (".", "..") for seg in path.split("/")):
        return None
    for host, prefix in BASES:
        if parts.netloc == host and (path == prefix or path.startswith(prefix + "/")):
            return f"https://{host}{prefix}", path[len(prefix):] or "/"
    return None


def _has_guests(body) -> bool:
    """True when a request body names attendees (either API's spelling)."""
    if not isinstance(body, dict):
        return False
    return any(str(k).lower() == "attendees" and v for k, v in body.items())


def _names_guests(body) -> bool:
    """True when a request body carries the attendees key at all: an update
    that sets the list, to anything, changes who is invited."""
    return isinstance(body, dict) and any(str(k).lower() == "attendees" for k in body)


def _target(segment: str) -> str:
    """The id a path segment names. A write's path carries no escape, so the
    segment is the id."""
    return segment


def _m(pattern: str, path: str):
    return re.fullmatch(pattern, path, flags=re.IGNORECASE)


# POSTs that change nothing a person outside sees, or nothing at all.
_POST_ALLOW = (
    r"/me/messages",                                              # a new draft
    rf"/me/messages/{_ID}/(createReply|createReplyAll|createForward)",
    rf"/me/messages/{_ID}/(move|copy)",
    rf"/me/messages/{_ID}/attachments",
    rf"/me/messages/{_ID}/attachments/createUploadSession",
    r"/me/mailFolders",
    rf"/me/mailFolders/{_ID}/childFolders",
    r"/me/calendar/getSchedule",
    r"/me/findMeetingTimes",
    r"/me/todo/lists",
    rf"/me/todo/lists/{_ID}/tasks",
)

# POSTs that send mail at once.
_POST_SEND = (
    rf"/me/messages/({_ID})/send",
)

# POSTs that send with no draft the owner saw. Tacitus never makes them.
_POST_NEVER = (
    r"/me/sendMail",
    rf"/me/messages/{_ID}/(reply|replyAll|forward)",
    rf"/me/events/{_ID}/(accept|decline|tentativelyAccept|forward|cancel)",
)


def decide(method: str, url: str, body=None) -> Decision:
    """The list's answer for one request. `body` is the parsed JSON body, or
    None."""
    method = (method or "").upper()
    where = split(url)
    if where is None:
        return Decision(DENY, "not a Microsoft mail API address")
    _base, path = where

    if method == "GET":
        return Decision(ALLOW, "a read")
    if method not in ("POST", "PATCH", "DELETE"):
        return Decision(DENY, f"{method or 'no method'} is not on the list")
    if not path.lower().startswith("/me/"):
        return Decision(DENY, "a write outside your own mailbox")
    if "%" in path:
        # graph_client puts plain ids in a path; an escape in a write's path
        # could name another endpoint than the one the list reads.
        return Decision(DENY, "an encoded character in the path of a write")

    if method == "POST":
        for pat in _POST_SEND:
            hit = _m(pat, path)
            if hit:
                return Decision(CONFIRM, "a send", SEND, _target(hit.group(1)))
        for pat in _POST_NEVER:
            if _m(pat, path):
                return Decision(DENY, "a send or a meeting answer with no draft")
        if _m(r"/me/events", path) or _m(rf"/me/calendars/{_ID}/events", path) \
                or _m(r"/me/calendar/events", path):
            if _has_guests(body):
                return Decision(CONFIRM, "an event with guests", EVENT)
            return Decision(ALLOW, "an event with no guests")
        for pat in _POST_ALLOW:
            if _m(pat, path):
                return Decision(ALLOW, "a draft, a move or a lookup")
        return Decision(DENY, "this write is not on the list")

    if method == "PATCH":
        hit = _m(rf"/me/messages/({_ID})", path)
        if hit:
            return Decision(ALLOW, "a change to a draft or to a message's marks")
        hit = _m(rf"/me/events/({_ID})", path)
        if hit:
            if _names_guests(body):
                return Decision(CONFIRM, "a change to an event's guests", UPDATE_EVENT, _target(hit.group(1)))
            return Decision(CHECK, "a change to an event", UPDATE_EVENT, _target(hit.group(1)),
                            NO_GUESTS, f"/me/events/{hit.group(1)}")
        hit = _m(rf"/me/todo/lists/{_ID}/tasks/{_ID}", path)
        if hit:
            return Decision(ALLOW, "a change to a task")
        return Decision(DENY, "this change is not on the list")

    # DELETE
    if _m(rf"/me/messages/{_ID}/attachments/{_ID}", path):
        return Decision(ALLOW, "a file off a draft")
    hit = _m(rf"/me/messages/({_ID})", path)
    if hit:
        return Decision(CHECK, "a delete of a message", DELETE_MESSAGE, _target(hit.group(1)),
                        IS_DRAFT, f"/me/messages/{hit.group(1)}")
    hit = _m(rf"/me/events/({_ID})", path)
    if hit:
        return Decision(CHECK, "a delete of an event", DELETE_EVENT, _target(hit.group(1)),
                        NO_GUESTS, f"/me/events/{hit.group(1)}")
    return Decision(DENY, "this delete is not on the list")


def settle(decision: Decision, fact) -> Decision:
    """A CHECK after the gate read its fact: `fact` is the message or the
    event (parsed JSON, either API's spelling), or None when the read
    failed. A draft, and an event with no guests, are allowed; anything
    else, an unread fact included, needs a confirmation."""
    if decision.verdict != CHECK:
        return decision
    low = {str(k).lower(): v for k, v in fact.items()} if isinstance(fact, dict) else None
    if low is not None:
        if decision.check == IS_DRAFT and low.get("isdraft") is True:
            return decision._replace(verdict=ALLOW, why="a delete of a draft")
        if decision.check == NO_GUESTS and "attendees" in low and not low["attendees"]:
            return decision._replace(verdict=ALLOW, why=decision.why + " with no guests")
    return decision._replace(verdict=CONFIRM)


def confirmed(decision: Decision, confirm) -> bool:
    """True when `confirm` ({"action", "id", "fingerprint"}) is a
    confirmation for this request: the same action, the same message or
    event when the path names one, and for a send the fingerprint of the
    content that was reviewed."""
    if not isinstance(confirm, dict) or confirm.get("action") != decision.action:
        return False
    if decision.target and str(confirm.get("id") or "") != decision.target:
        return False
    if decision.action == SEND and not confirm.get("fingerprint"):
        return False
    return True
