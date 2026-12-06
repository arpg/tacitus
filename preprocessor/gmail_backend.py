"""The Gmail backend of the accounts seam (accounts.py): intake and
ledger_sync read a Gmail account through the same contract graph_client
meets for Outlook.

    import accounts
    mail = accounts.mail()      # a GmailBackend when mail.backend is "gmail"

An owner process (intake under run-agent.sh, the ledger_sync cron) builds
the Gmail service with gmail_client's own token handling: the per-account
token file in the auth directory, read through the owner checks, refreshed
and saved the way the draft verbs do it. A resident process under mail
mediation holds no Gmail token, so accounts.mail() raises PermissionError
for it, as `import graph_client` does, and the caller's own fallback to the
mediator runs (docs/mail-mediation-spec.md). The account comes from the
owner's copy of the choice (accounts.account), never from a file the
resident can write.

Field map
---------

Each message is a dict in Graph's shape, built from one users.messages.get
(format=full). Gmail field on the right:

    id                    id
    conversationId        threadId
    subject               the Subject header ("" when there is none)
    bodyPreview           snippet, HTML entities decoded, at most 255 chars
    from                  the From header: {"emailAddress": {"address", "name"}}
    sender                the Sender header, else From
    toRecipients          the To header, one entry per address
    ccRecipients          the Cc header, one entry per address
    receivedDateTime      internalDate (milliseconds) as ISO 8601 UTC, "Z"
    sentDateTime          the Date header in UTC, else internalDate
    importance            the Importance or X-Priority header ("high" for
                          high, 1 or 2; "low" for low, 4 or 5; else
                          "normal"). Gmail's own IMPORTANT label is a guess
                          by Gmail, not the sender's mark, so it is not read.
    isRead                no UNREAD label
    isDraft               a DRAFT label
    hasAttachments        a part with a file that the body does not show
                          inline (Graph's hasAttachments leaves inline
                          images out too)
    categories            the names of the message's own labels (labels of
                          type "user"); system labels are left out
    flag                  {"flagStatus": "flagged"} for STARRED, else
                          {"flagStatus": "notFlagged"}
    parentFolderId        INBOX, SENT, DRAFT, TRASH or SPAM from the labels,
                          in that order, else ARCHIVE (All Mail). A message
                          with both INBOX and SENT (mail to oneself) is in
                          INBOX.
    body                  on request: the text/html part as {"contentType":
                          "html"}, else the plain text as "text"

Folders by well-known name: "inbox" is the INBOX label, "sentitems" SENT,
"drafts" DRAFT, "archive" the query `-in:inbox -in:sent -in:drafts
-in:spam -in:trash -in:chats` (Gmail keeps the user's own sent copy under
SENT whatever happens to the thread, so the archive read that Outlook needs
for archived replies only adds old mail here). Any other name is one of the
account's own labels, by name.

What Gmail does not give, and what intake does without it:

- To Do lists: Gmail has none. get_todo_lists() returns [], as graph_client
  does on the Outlook REST API.
- Teams chats: none. get_graph_teams_chats() returns None, the contract's
  "not available", and intake reads no chats.
- lastModifiedDateTime: Gmail keeps no change time on a message. A
  get_message_fields or get_conversation_fields read leaves it out, so
  ledger_sync cannot tell an archive from before a row from one after it
  and lets the archive count, as it does on Outlook when the time is
  missing.
- A message id that changes on a move: Gmail ids stay the same when labels
  change, so a 404 means the message was deleted. ledger_sync then asks the
  thread, as it does on Outlook.

Throttling: a call Gmail refuses for rate (HTTP 429, or 403 with reason
rateLimitExceeded, userRateLimitExceeded or quotaExceeded) or answers with
a 5xx is tried again after RETRY_WAITS; a call that still ends on a rate
refusal counts in throttled_calls(), which ledger_sync reads to back off.
"""
from __future__ import annotations

import base64
import html
import json
import time
from datetime import datetime, timedelta, timezone
from email.utils import getaddresses, parseaddr, parsedate_to_datetime

import requests

INBOX, SENT, DRAFT, TRASH, SPAM, ARCHIVE = "INBOX", "SENT", "DRAFT", "TRASH", "SPAM", "ARCHIVE"
FOLDER_LABELS = {"inbox": INBOX, "sentitems": SENT, "drafts": DRAFT}
ARCHIVE_QUERY = "-in:inbox -in:sent -in:drafts -in:spam -in:trash -in:chats"
PREVIEW_CHARS = 255
PAGE_SIZE = 500

RATE_REASONS = {"rateLimitExceeded", "userRateLimitExceeded", "quotaExceeded"}
RETRY_STATUSES = {500, 502, 503, 504}
RETRY_WAITS = (2, 8, 30)
_sleep = time.sleep
_throttled = 0


def throttled_calls() -> int:
    """How many Gmail calls in this process ended on a rate refusal."""
    return _throttled


class NotFound(requests.exceptions.HTTPError):
    """A message Gmail does not have (HTTP 404), raised as the HTTPError
    ledger_sync reads on Outlook: `.response.status_code` is 404."""

    class _Response:
        status_code = 404
        reason = "Not Found"

    def __init__(self, what: str):
        super().__init__(f"404 Not Found: {what}", response=self._Response())


def _http_error_class():
    from googleapiclient.errors import HttpError
    return HttpError


def _status(e) -> int:
    try:
        return int(getattr(e, "status_code", None) or e.resp.status)
    except Exception:
        return 0


def _reason(e) -> str:
    try:
        doc = json.loads(e.content.decode("utf-8") if isinstance(e.content, bytes) else e.content)
        errs = (doc.get("error") or {}).get("errors") or []
        return str(errs[0].get("reason") or "") if errs else ""
    except Exception:
        return ""


def _rate_limited(e) -> bool:
    status = _status(e)
    return status == 429 or (status == 403 and _reason(e) in RATE_REASONS)


def _iso_ms(ms) -> str:
    try:
        return datetime.fromtimestamp(int(ms) / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def _iso_header(value: str) -> str:
    try:
        dt = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return ""
    if dt is None:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _headers(payload: dict) -> dict:
    out: dict = {}
    for h in (payload or {}).get("headers") or []:
        name = str(h.get("name") or "").lower()
        if name and name not in out:
            out[name] = str(h.get("value") or "")
    return out


def _address(name: str, addr: str) -> dict:
    return {"emailAddress": {"address": addr, "name": name or addr}}


def _one(value: str) -> dict:
    name, addr = parseaddr(value or "")
    return _address(name, addr)


def _many(value: str) -> list:
    return [_address(n, a) for n, a in getaddresses([value]) if a] if value else []


def _importance(h: dict) -> str:
    imp = h.get("importance", "").strip().lower()
    prio = h.get("x-priority", "").strip()
    if imp == "high" or prio[:1] in ("1", "2"):
        return "high"
    if imp == "low" or prio[:1] in ("4", "5"):
        return "low"
    return "normal"


def folder_of(labels) -> str:
    labels = set(labels or ())
    for label in (INBOX, SENT, DRAFT, TRASH, SPAM):
        if label in labels:
            return label
    return ARCHIVE


def _gmail_client():
    try:
        import gmail_client
    except ModuleNotFoundError as e:
        if e.name != "gmail_client":
            raise
        from preprocessor import gmail_client
    return gmail_client


def _files(payload: dict) -> list:
    """The attachment parts of a payload with their metadata:
    [(part, meta)], gmail_client's own reading of the parts."""
    gc = _gmail_client()
    return [(p, gc._attachment_meta(p)) for p in gc._attachment_parts(payload or {})]


def to_message(msg: dict, user_labels: dict | None = None, full_body: bool = False) -> dict:
    """One Gmail message (users.messages.get, format=full) in Graph's shape
    (the field map above). `user_labels` maps a label id to its name for
    the account's own labels."""
    payload = msg.get("payload") or {}
    h = _headers(payload)
    labels = list(msg.get("labelIds") or [])
    received = _iso_ms(msg.get("internalDate"))
    frm = _one(h.get("from", ""))
    out = {
        "id": msg.get("id", ""),
        "conversationId": msg.get("threadId", ""),
        "subject": h.get("subject", ""),
        "bodyPreview": html.unescape(msg.get("snippet") or "")[:PREVIEW_CHARS],
        "from": frm,
        "sender": _one(h["sender"]) if h.get("sender") else frm,
        "toRecipients": _many(h.get("to", "")),
        "ccRecipients": _many(h.get("cc", "")),
        "receivedDateTime": received,
        "sentDateTime": _iso_header(h.get("date", "")) or received,
        "importance": _importance(h),
        "isRead": "UNREAD" not in labels,
        "isDraft": DRAFT in labels,
        "hasAttachments": any(not meta["is_inline"] for _p, meta in _files(payload)),
        "parentFolderId": folder_of(labels),
        "flag": {"flagStatus": "flagged" if "STARRED" in labels else "notFlagged"},
        "categories": [user_labels[x] for x in labels if user_labels and x in user_labels],
    }
    if full_body:
        gc = _gmail_client()
        rich = gc._extract_html(payload)
        out["body"] = ({"contentType": "html", "content": rich} if rich
                       else {"contentType": "text", "content": gc._extract_body(payload)})
    return out


def _fields(msg: dict, fields) -> dict:
    """The named Graph fields of a minimal or metadata read. A field Gmail
    does not give (lastModifiedDateTime) is left out."""
    labels = msg.get("labelIds") or []
    received = _iso_ms(msg.get("internalDate"))
    have = {
        "id": msg.get("id", ""),
        "conversationId": msg.get("threadId", ""),
        "parentFolderId": folder_of(labels),
        "isDraft": DRAFT in labels,
        "isRead": "UNREAD" not in labels,
        "receivedDateTime": received,
    }
    if "sentDateTime" in fields:
        have["sentDateTime"] = _iso_header(_headers(msg.get("payload") or {}).get("date", "")) or received
    return {f: have[f] for f in fields if f in have}


def _sort_key(m: dict) -> str:
    return m.get("receivedDateTime") or m.get("sentDateTime") or ""


class GmailBackend:
    """The mail contract over one Gmail account. The service is built on
    the first call, through gmail_client's token handling; `service` hands
    in one (the tests' recorded answers)."""

    def __init__(self, account: str, service=None):
        self.account = (account or "").strip().lower()
        self._service = service
        self._user_labels: dict | None = None

    def __repr__(self) -> str:
        return f"GmailBackend({self.account!r})"

    # ── plumbing ──────────────────────────────────────────────────────

    def _svc(self):
        if self._service is None:
            if not self.account:
                raise RuntimeError("mail.backend is gmail but no Gmail account is named; "
                                   "run: python3 preprocessor/accounts.py set --mail gmail "
                                   "--mail-account <address>")
            service = _gmail_client()._get_service(self.account)
            if service is None:
                raise RuntimeError(f"no Gmail sign-in for {self.account}; run: python3 "
                                   f"preprocessor/gmail_client.py --setup --email {self.account}")
            self._service = service
        return self._service

    def _execute(self, request):
        """Run one request, again after each RETRY_WAITS on a rate refusal
        or a 5xx; a call that still ends on a rate refusal counts."""
        global _throttled
        http_error = _http_error_class()
        last = None
        for wait in (0,) + tuple(RETRY_WAITS):
            if wait:
                _sleep(wait)
            try:
                return request.execute()
            except http_error as e:
                if not (_rate_limited(e) or _status(e) in RETRY_STATUSES):
                    raise
                last = e
        if _rate_limited(last):
            _throttled += 1
        raise last

    def _get(self, message_id: str, fmt: str = "full", headers=None) -> dict:
        kw = {"userId": "me", "id": message_id, "format": fmt}
        if headers:
            kw["metadataHeaders"] = list(headers)
        try:
            return self._execute(self._svc().users().messages().get(**kw))
        except _http_error_class() as e:
            if _status(e) == 404:
                raise NotFound(f"message {message_id}") from None
            raise

    def _labels(self) -> dict:
        """{label id: name} of the account's own labels, read once."""
        if self._user_labels is None:
            resp = self._execute(self._svc().users().labels().list(userId="me"))
            self._user_labels = {lb["id"]: lb.get("name", "") for lb in resp.get("labels") or []
                                 if lb.get("type") == "user" and lb.get("id")}
        return self._user_labels

    def _list_ids(self, label_ids=None, query: str = "") -> list:
        ids, token = [], None
        while True:
            kw = {"userId": "me", "maxResults": PAGE_SIZE}
            if label_ids:
                kw["labelIds"] = list(label_ids)
            if query:
                kw["q"] = query
            if token:
                kw["pageToken"] = token
            resp = self._execute(self._svc().users().messages().list(**kw))
            ids += [m["id"] for m in resp.get("messages") or [] if m.get("id")]
            token = resp.get("nextPageToken")
            if not token:
                return ids

    def _messages(self, ids, full_body: bool) -> list:
        labels = self._labels()
        out = []
        for mid in ids:
            try:
                out.append(to_message(self._get(mid), labels, full_body=full_body))
            except NotFound:
                continue  # deleted between the listing and the read
        out.sort(key=_sort_key, reverse=True)
        return out

    def _label_id(self, name: str) -> str:
        key = name.strip().lower()
        for lid, lname in self._labels().items():
            if lname.lower() == key:
                return lid
        raise LookupError(f"no Gmail label named {name!r}")

    # ── the mail contract ─────────────────────────────────────────────

    def get_messages(self, folder: str = "inbox", days_back=None, unread_only: bool = False,
                     full_body: bool = False) -> list:
        key = (folder or "inbox").strip().lower()
        label_ids, query = [], []
        if key in FOLDER_LABELS:
            label_ids = [FOLDER_LABELS[key]]
        elif key == "archive":
            query.append(ARCHIVE_QUERY)
        else:
            label_ids = [self._label_id(folder)]
        if days_back is not None:
            since = datetime.now(timezone.utc) - timedelta(days=days_back)
            query.append(f"after:{int(since.timestamp())}")
        if unread_only:
            query.append("is:unread")
        return self._messages(self._list_ids(label_ids, " ".join(query)), full_body)

    def get_entire_inbox(self, **kwargs) -> list:
        return self.get_messages("inbox", days_back=None, **kwargs)

    def get_sent(self, days_back: int = 14, **kwargs) -> list:
        return self.get_messages("sentitems", days_back=days_back, **kwargs)

    def get_flagged(self) -> list:
        return self._messages(self._list_ids(["STARRED"]), False)

    def get_todo_lists(self) -> list:
        return []

    def get_graph_teams_chats(self, days_back: int = 1):
        return None

    def get_message_full(self, message_id: str) -> dict:
        return to_message(self._get(message_id), self._labels(), full_body=True)

    def get_conversation_messages(self, conversation_id: str, top: int = 50) -> tuple:
        top = max(1, min(int(top), 100))
        try:
            thread = self._execute(self._svc().users().threads().get(
                userId="me", id=conversation_id, format="full"))
        except _http_error_class() as e:
            if _status(e) == 404:
                return [], False
            raise
        labels = self._labels()
        msgs = [to_message(m, labels, full_body=True) for m in thread.get("messages") or []]
        msgs = sorted((m for m in msgs if not m["isDraft"]), key=_sort_key)
        return msgs[-top:], len(msgs) > top

    def get_attachments(self, message_id: str) -> list:
        out = []
        for part, meta in _files(self._get(message_id).get("payload") or {}):
            body = part.get("body") or {}
            row = {"id": meta["attachment_id"], "name": meta["filename"],
                   "contentType": meta["mime_type"], "size": meta["size"],
                   "isInline": meta["is_inline"]}
            if body.get("data"):
                raw = body["data"]
                row["contentBytes"] = base64.b64encode(
                    base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))).decode("ascii")
            out.append(row)
        return out

    def download_attachment(self, message_id: str, attachment_id: str) -> bytes:
        att = self._execute(self._svc().users().messages().attachments().get(
            userId="me", messageId=message_id, id=attachment_id))
        data = att.get("data") or ""
        return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))

    # ledger_sync's three reads

    def get_folder(self, name: str) -> dict:
        key = (name or "").strip().lower()
        if key not in ("inbox", "sentitems"):
            raise LookupError(f"ledger_sync reads only inbox and sentitems, not {name!r}")
        return {"id": FOLDER_LABELS[key]}

    def get_message_fields(self, message_id: str, fields) -> dict:
        fields = list(fields)
        if "sentDateTime" in fields:
            msg = self._get(message_id, "metadata", headers=["Date"])
        else:
            msg = self._get(message_id, "minimal")
        return _fields(msg, fields)

    def get_conversation_fields(self, conversation_id: str, fields, top: int = 25) -> list:
        fields = list(fields)
        kw = {"userId": "me", "id": conversation_id, "format": "minimal"}
        if "sentDateTime" in fields:
            kw.update(format="metadata", metadataHeaders=["Date"])
        try:
            thread = self._execute(self._svc().users().threads().get(**kw))
        except _http_error_class() as e:
            if _status(e) == 404:
                return []
            raise
        msgs = thread.get("messages") or []
        return [_fields(m, fields) for m in msgs[-max(1, int(top)):]]

    def throttled_calls(self) -> int:
        return throttled_calls()

    def failure_line(self, exc) -> None:
        """No plain line for a Gmail error: the caller raises it as it is
        (graph_client.failure_line's answer for an error that is not
        Graph's)."""
        return None
