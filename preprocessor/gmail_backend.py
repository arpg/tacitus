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
    bccRecipients         the Bcc header, which Gmail keeps on sent mail
                          and drafts, and any address in the text of the
                          From, To or Cc line beside the people it names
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
    sent_copy             Gmail's own field, beside `from`: whether the
                          message is a copy of one sent from the account
                          (own_mail.gmail_sent, from its labels and headers)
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

The readers
-----------

The other readers' functions (accounts.READER_CONTRACT), on Gmail:

    list_folder_messages      the folder's label (or the archive query)
                              with after:<since>, one page of `top`
    list_folder_ids           the same query, every page, and no message is
                              read by itself
    get_folder_conversation   the thread (threads.get), less the messages
                              outside the folder
    set_categories            the message's own labels become exactly the
                              categories: each one is a label of the same
                              name, made the first time it is used and
                              shown in the label list; system labels
                              (INBOX, UNREAD, STARRED, ...) stay as they are
    get_message_fields        a full read when a field needs one (`body`,
                              `internetMessageId` from Message-ID,
                              `internetMessageHeaders` as name and value)
    get_list_mail             INBOX with after:<window> and one OR group of
                              from:<sender> and list:<address> for each
                              list; each message carries `listAddress`
                              (List-Post's address, else List-Id written
                              as an address, local part before the first
                              dot)
    ensure_folder             a label of that name, made when missing
    move_message              the destination's label goes on (none for
                              "archive") and INBOX comes off, in one
                              messages.modify; the id stays, and the move
                              is recorded for ledger_sync (ea_moves)
    find_rfc_message          the query rfc822msgid:<id>, spam and trash
                              included, then a metadata read of each
                              message found (`size` is sizeEstimate); an id
                              with a character that means something in a
                              Gmail query is not searched, and the answer
                              says the list may not be whole
    get_folder                inbox INBOX, sentitems SENT, drafts DRAFT,
                              deleteditems TRASH, archive ARCHIVE
    list_conversation_messages  the thread, each message with its
                              labelIds as well
    list_messages_from        the query from:<address>
    get_messages              also by a label id (ensure_folder's)
    get_sent_full             SENT with after:<since>, with bodies
    get_sent_page             SENT with after:<since>, oldest first, `top`
                              at a time; the cursor is an offset into the
                              ids the first call listed

A write (set_categories, ensure_folder, move_message) needs a Gmail
sign-in that allows label changes: the gmail.modify scope, which the
sign-in asks for only with `gmail_client.py setup --email <a> --labels`.
Without it Gmail answers 403 insufficientPermissions and the backend
raises LabelsNotAllowed, a PermissionError whose sentence names that
sign-in. Reads need only the scopes every Gmail sign-in has.

Throttling: a call Gmail refuses for rate (HTTP 429, or 403 with reason
rateLimitExceeded, userRateLimitExceeded or quotaExceeded) or answers with
a 5xx is tried again after RETRY_WAITS; a call that still ends on a rate
refusal counts in throttled_calls(), which ledger_sync reads to back off.
"""
from __future__ import annotations

import base64
import html
import json
import re
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

try:
    import release_packages  # noqa: F401  (this release's pinned packages first, docs/updates.md)
except ModuleNotFoundError:  # imported as preprocessor.<module>
    from preprocessor import release_packages  # noqa: F401
import requests

try:
    import address_lines
    import own_mail
except ModuleNotFoundError as e:
    if e.name not in ("address_lines", "own_mail"):
        raise
    from preprocessor import address_lines
    from preprocessor import own_mail

INBOX, SENT, DRAFT, TRASH, SPAM, ARCHIVE = "INBOX", "SENT", "DRAFT", "TRASH", "SPAM", "ARCHIVE"
FOLDER_LABELS = {"inbox": INBOX, "sentitems": SENT, "drafts": DRAFT}
# get_folder's well-known names: the label a message's parentFolderId holds
# when it is in that folder.
WELL_KNOWN = {**FOLDER_LABELS, "deleteditems": TRASH, "archive": ARCHIVE}
# The fields a minimal or metadata read gives (_fields); any other field
# asks for a full read.
MINIMAL_FIELDS = {"id", "conversationId", "parentFolderId", "isDraft", "isRead",
                  "receivedDateTime", "sentDateTime"}
SCOPE_REASONS = {"insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT"}
ARCHIVE_QUERY = "-in:inbox -in:sent -in:drafts -in:spam -in:trash -in:chats"
PREVIEW_CHARS = 255
PAGE_SIZE = 500
# The Message-IDs a search may hold: none of the spaces, double quotes,
# parentheses and braces that Gmail reads as part of a query.
_QUERY_SAFE = re.compile(r"[A-Za-z0-9!#$%&'*+/=?^_`~.@:\[\]-]+")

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


class LabelsNotAllowed(PermissionError):
    """The Gmail sign-in does not allow label changes (no gmail.modify)."""

    def __init__(self, account: str):
        super().__init__(
            f"the Gmail sign-in for {account} does not allow label changes; sign in again "
            f"with: python3 preprocessor/gmail_client.py setup --email {account} --labels")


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
    return {**out, **{k: address_lines.joined(payload["headers"], k) for k in address_lines.LINES if k in out}}


def _address(name: str, addr: str) -> dict:
    return {"emailAddress": {"address": addr, "name": name or addr}}


def _one(value: str) -> dict:
    name, addr, _others = address_lines.sender(value)
    return _address(name, addr)


def _many(value: str) -> list:
    return [_address(n, a) for n, a in address_lines.named(value)]


def _hidden(h: dict) -> list:
    """The Bcc people, and each address that only the text of another line
    holds. The keep rules count everyone here. The To and Cc lines alone say
    whom the user wrote to, so such an address is not on them."""
    beside = [p for k in ("to", "cc") for p in address_lines.beside(h.get(k))]
    beside += [("", a) for a in address_lines.sender(h.get("from"))[2]]
    return [_address(n, a) for n, a in address_lines.people(h.get("bcc")) + beside]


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
        "bccRecipients": _hidden(h),
        "receivedDateTime": received,
        "sentDateTime": _iso_header(h.get("date", "")) or received,
        "importance": _importance(h),
        "isRead": "UNREAD" not in labels,
        "isDraft": DRAFT in labels,
        "hasAttachments": any(not meta["is_inline"] for _p, meta in _files(payload)),
        "parentFolderId": folder_of(labels),
        own_mail.SENT_COPY: own_mail.gmail_sent(labels, h),
        "flag": {"flagStatus": "flagged" if "STARRED" in labels else "notFlagged"},
        "categories": [user_labels[x] for x in labels if user_labels and x in user_labels],
    }
    if h.get("list-post") or h.get("list-id"):
        out["listAddress"] = list_address(h)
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
    headers = _headers(msg.get("payload") or {})
    if "sentDateTime" in fields:
        have["sentDateTime"] = _iso_header(headers.get("date", "")) or received
    if "from" in fields:
        have["from"] = _one(headers.get("from", ""))
    if "subject" in fields:
        have["subject"] = headers.get("subject", "")
    return {f: have[f] for f in fields if f in have}


def _epoch(iso: str) -> int:
    """Seconds since the epoch of an ISO 8601 time ("Z" or an offset; a
    bare date is midnight UTC)."""
    text = (iso or "").strip().replace("Z", "+00:00")
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def _field_list(fields) -> list:
    if isinstance(fields, str):
        return [f.strip() for f in fields.split(",") if f.strip()]
    return list(fields)


def _pick(m: dict, fields) -> dict:
    fields = _field_list(fields)
    # Who sent a message is its sender line and whether Gmail holds it as
    # sent (own_mail.py), so the two go together.
    return {f: m[f] for f in (*fields, *([own_mail.SENT_COPY] if "from" in fields else [])) if f in m}


def list_address(h: dict) -> str:
    """The list's address from a message's headers: List-Post's mailto,
    else List-Id written as an address (a Mailman List-Id "<name.host>"
    is the list name@host). "" when there is neither."""
    post = h.get("list-post", "")
    if "mailto:" in post.lower():
        addr = post[post.lower().index("mailto:") + 7:].split(">", 1)[0].split("?", 1)[0]
        return addr.strip().lower()
    lid = h.get("list-id", "")
    if "<" in lid:
        lid = lid.split("<", 1)[1].split(">", 1)[0]
    lid = lid.strip().lower()
    if "." in lid and "@" not in lid and " " not in lid:
        local, host = lid.split(".", 1)
        return f"{local}@{host}"
    return ""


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

    def _execute(self, request, *, deadline=None):
        """Run one request, again after each RETRY_WAITS on a rate refusal
        or a 5xx; a call that still ends on a rate refusal counts. With
        `deadline` (a time.monotonic() value) it does not wait to retry
        past it."""
        global _throttled
        http_error = _http_error_class()
        last = None
        for wait in (0,) + tuple(RETRY_WAITS):
            if wait:
                if deadline is not None and time.monotonic() + wait > deadline:
                    break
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

    def _get(self, message_id: str, fmt: str = "full", headers=None, *, deadline=None) -> dict:
        kw = {"userId": "me", "id": message_id, "format": fmt}
        if headers:
            kw["metadataHeaders"] = list(headers)
        try:
            return self._execute(self._svc().users().messages().get(**kw), deadline=deadline)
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
        return [m["id"] for m in self._list(label_ids, query)]

    def _list(self, label_ids=None, query: str = "") -> list:
        """Every hit as Gmail lists it (`id`, `threadId`), newest first."""
        found, token = [], None
        while True:
            kw = {"userId": "me", "maxResults": PAGE_SIZE}
            if label_ids:
                kw["labelIds"] = list(label_ids)
            if query:
                kw["q"] = query
            if token:
                kw["pageToken"] = token
            resp = self._execute(self._svc().users().messages().list(**kw))
            found += [m for m in resp.get("messages") or [] if m.get("id")]
            token = resp.get("nextPageToken")
            if not token:
                return found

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
        """The id of one of the account's own labels, by name (any case) or
        by its id."""
        if name in self._labels():
            return name
        key = name.strip().lower()
        for lid, lname in self._labels().items():
            if lname.lower() == key:
                return lid
        raise LookupError(f"no Gmail label named {name!r}")

    # ── the mail contract ─────────────────────────────────────────────

    def _folder_query(self, folder: str) -> tuple:
        """(label ids, query terms) that select one folder."""
        key = (folder or "inbox").strip().lower()
        if key in FOLDER_LABELS:
            return [FOLDER_LABELS[key]], []
        if key == "archive":
            return [], [ARCHIVE_QUERY]
        return [self._label_id(folder)], []

    def get_messages(self, folder: str = "inbox", days_back=None, unread_only: bool = False,
                     full_body: bool = False) -> list:
        label_ids, query = self._folder_query(folder)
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
                   "isInline": meta["is_inline"], **({"inMessage": True} if meta.get("in_message") else {})}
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

    # ledger_sync's reads

    def get_folder(self, name: str) -> dict:
        key = (name or "").strip().lower()
        if key not in WELL_KNOWN:
            raise LookupError(f"no well-known Gmail folder named {name!r}")
        self._svc()     # as Outlook's: no answer without a sign-in
        return {"id": WELL_KNOWN[key]}

    def get_message_fields(self, message_id: str, fields, *, deadline=None) -> dict:
        fields = _field_list(fields)
        if set(fields) - MINIMAL_FIELDS:
            raw = self._get(message_id, deadline=deadline)
            m = to_message(raw, self._labels(), full_body="body" in fields)
            payload = raw.get("payload") or {}
            m["internetMessageId"] = _headers(payload).get("message-id", "")
            m["internetMessageHeaders"] = [{"name": str(x.get("name") or ""),
                                            "value": str(x.get("value") or "")}
                                           for x in payload.get("headers") or []]
            return _pick(m, fields)
        if "sentDateTime" in fields:
            msg = self._get(message_id, "metadata", headers=["Date"])
        else:
            msg = self._get(message_id, "minimal")
        return _fields(msg, fields)

    def get_conversation_fields(self, conversation_id: str, fields, top: int = 25) -> list:
        fields = list(fields)
        kw = {"userId": "me", "id": conversation_id, "format": "minimal"}
        wanted = [h for f, h in (("sentDateTime", "Date"), ("from", "From"), ("subject", "Subject"))
                  if f in fields]
        if wanted:
            kw.update(format="metadata", metadataHeaders=wanted)
        try:
            thread = self._execute(self._svc().users().threads().get(**kw))
        except _http_error_class() as e:
            if _status(e) == 404:
                return []
            raise
        msgs = thread.get("messages") or []
        return [_fields(m, fields) for m in msgs[-max(1, int(top)):]]

    def find_rfc_message(self, rfc_id: str, top: int = 3, *, deadline=None) -> tuple:
        if not _QUERY_SAFE.fullmatch(rfc_id or ""):
            return [], True
        resp = self._execute(self._svc().users().messages().list(
            userId="me", q=f"rfc822msgid:{rfc_id}", includeSpamTrash=True, maxResults=top),
            deadline=deadline)
        ids = [m["id"] for m in resp.get("messages") or [] if m.get("id")]
        out = []
        for mid in ids[:top]:
            try:
                raw = self._get(mid, "metadata", headers=["From", "Message-ID"], deadline=deadline)
            except NotFound:
                continue  # deleted between the search and the read
            h = _headers(raw.get("payload") or {})
            m = _fields(raw, ("id", "conversationId", "parentFolderId", "receivedDateTime"))
            m.update({"from": _one(h.get("from", "")), "internetMessageId": h.get("message-id", ""),
                      "size": raw.get("sizeEstimate")})
            out.append(m)
        return out, bool(resp.get("nextPageToken")) or len(ids) > top

    def get_inbox_index(self) -> dict:
        """Every message whose parentFolderId reads INBOX (folder_of: the
        INBOX label, whatever else it carries, so spam and trash are
        listed too) by id and thread, and the label's own count. A failed
        page raises."""
        label = self._execute(self._svc().users().labels().get(userId="me", id=INBOX))
        made, found, token = 1, [], None
        while True:
            kw = {"userId": "me", "labelIds": [INBOX], "maxResults": PAGE_SIZE,
                  "includeSpamTrash": True}
            if token:
                kw["pageToken"] = token
            resp = self._execute(self._svc().users().messages().list(**kw))
            made += 1
            found += [{"id": m["id"], "conversationId": m.get("threadId") or ""}
                      for m in resp.get("messages") or [] if m.get("id")]
            token = resp.get("nextPageToken")
            if not token:
                break
        return {"id": INBOX, "total": (label or {}).get("messagesTotal"), "messages": found,
                "requests": made}

    def throttled_calls(self) -> int:
        return throttled_calls()

    # ── the other readers (accounts.READER_CONTRACT) ──────────────────

    def _write(self, request):
        """Run one label write; a sign-in without gmail.modify raises
        LabelsNotAllowed."""
        try:
            return self._execute(request)
        except _http_error_class() as e:
            if _status(e) == 403 and _reason(e) in SCOPE_REASONS:
                raise LabelsNotAllowed(self.account) from None
            raise

    def _thread(self, conversation_id: str) -> list:
        """The raw messages (format=full) of one thread; [] when unknown."""
        try:
            thread = self._execute(self._svc().users().threads().get(
                userId="me", id=conversation_id, format="full"))
        except _http_error_class() as e:
            if _status(e) == 404:
                return []
            raise
        return thread.get("messages") or []

    def list_folder_messages(self, folder: str = "inbox", top: int = 25,
                             order_by: str = "receivedDateTime", since=None) -> tuple:
        label_ids, query = self._folder_query(folder)
        if since:
            query.append(f"after:{_epoch(since)}")
        kw = {"userId": "me", "maxResults": max(1, min(int(top), PAGE_SIZE))}
        if label_ids:
            kw["labelIds"] = list(label_ids)
        if query:
            kw["q"] = " ".join(query)
        resp = self._execute(self._svc().users().messages().list(**kw))
        ids = [m["id"] for m in resp.get("messages") or [] if m.get("id")]
        msgs = self._messages(ids, False)
        msgs.sort(key=lambda m: m.get(order_by) or _sort_key(m), reverse=True)
        return msgs[:top], bool(resp.get("nextPageToken"))

    def list_folder_ids(self, folder: str, since: str, order_by: str = "receivedDateTime") -> list:
        label_ids, query = self._folder_query(folder)
        query.append(f"after:{_epoch(since)}")
        return [{"id": m["id"], "conversationId": m.get("threadId") or ""}
                for m in self._list(label_ids, " ".join(query))]

    def get_folder_conversation(self, folder: str, conversation_id: str, fields,
                                top: int = 50) -> list:
        key = (folder or "").strip().lower()
        well_known = key in WELL_KNOWN
        want = WELL_KNOWN[key] if well_known else self._label_id(folder)
        labels = self._labels()
        msgs = []
        for raw in self._thread(conversation_id):
            m = to_message(raw, labels)
            if (m["parentFolderId"] == want if well_known
                    else want in (raw.get("labelIds") or [])):
                msgs.append(m)
        return [_pick(m, fields) for m in msgs[-max(1, int(top)):]]

    def _label_for(self, name: str, create: bool = False) -> str:
        """The id of the account's own label `name` (any case), made when
        missing and `create`."""
        try:
            return self._label_id(name)
        except LookupError:
            if not create:
                raise
        body = {"name": name, "labelListVisibility": "labelShow",
                "messageListVisibility": "show"}
        try:
            made = self._write(self._svc().users().labels().create(userId="me", body=body))
        except _http_error_class() as e:
            if _status(e) != 409:
                raise
            self._user_labels = None   # made meanwhile: read the list again
            return self._label_id(name)
        self._labels()[made["id"]] = made.get("name", name)
        return made["id"]

    def set_categories(self, message_id: str, categories) -> dict:
        want = [c for c in dict.fromkeys(str(c).strip() for c in categories or []) if c]
        ids = [self._label_for(c, create=True) for c in want]
        own = self._labels()
        have = [x for x in self._get(message_id, "minimal").get("labelIds") or [] if x in own]
        add = [x for x in ids if x not in have]
        remove = [x for x in have if x not in ids]
        if add or remove:
            self._write(self._svc().users().messages().modify(
                userId="me", id=message_id,
                body={"addLabelIds": add, "removeLabelIds": remove}))
        return {"id": message_id, "categories": want}

    def get_list_mail(self, lists, days_back: int) -> list:
        terms = []
        for lst in lists or []:
            terms += [f"from:{str(x).strip().lower()}" for x in lst.get("senders") or [] if x]
            if lst.get("list_address"):
                terms.append(f"list:{str(lst['list_address']).strip().lower()}")
        if not terms:
            return []
        since = datetime.now(timezone.utc) - timedelta(days=days_back)
        query = f"after:{int(since.timestamp())} ({' OR '.join(terms)})"
        return self._messages(self._list_ids([INBOX], query), False)

    def ensure_folder(self, name: str) -> str:
        return self._label_for(name, create=True)

    def move_message(self, message_id: str, destination: str) -> dict:
        dest = (destination or "").strip()
        key = dest.lower()
        if key == "archive":
            add = []
        elif key in FOLDER_LABELS:
            add = [FOLDER_LABELS[key]]
        else:
            add = [self._label_id(dest)]
        resp = self._write(self._svc().users().messages().modify(
            userId="me", id=message_id, body={"addLabelIds": add, "removeLabelIds": [INBOX]}))
        try:
            try:
                import ea_moves
            except ModuleNotFoundError:
                from preprocessor import ea_moves
            ea_moves.record(message_id, message_id, dest, (resp or {}).get("threadId", ""))
        except Exception:
            pass
        return {"id": message_id, "conversationId": (resp or {}).get("threadId", "")}

    def list_conversation_messages(self, conversation_id: str, fields, top: int = 50) -> list:
        """The thread's messages, each with `labelIds` too: a message moved
        into a label is out of the inbox with that label on it, which its
        parentFolderId (ARCHIVE) does not say."""
        labels = self._labels()
        return [dict(_pick(to_message(m, labels), fields), labelIds=list(m.get("labelIds") or []))
                for m in self._thread(conversation_id)]

    def list_messages_from(self, address: str, fields, top: int = 50) -> list:
        addr = (address or "").strip().lower()
        return [_pick(m, fields) for m in self._messages(self._list_ids(query=f"from:{addr}"),
                                                          False)]

    def get_sent_full(self, since: str) -> list:
        msgs = self._messages(self._list_ids([SENT], f"after:{_epoch(since)}"), True)
        msgs.sort(key=lambda m: m.get("sentDateTime") or "", reverse=True)
        return msgs

    def get_sent_page(self, since: str, fields, top: int, cursor=None) -> tuple:
        if not cursor or getattr(self, "_sent_ids", None) is None:
            ids = self._list_ids([SENT], f"after:{_epoch(since)}")
            self._sent_ids = list(reversed(ids))   # oldest first
        offset = int(str(cursor).rsplit(":", 1)[-1]) if cursor else 0
        top = max(1, int(top))
        chunk = self._sent_ids[offset:offset + top]
        msgs = self._messages(chunk, "body" in _field_list(fields))
        msgs.sort(key=lambda m: m.get("sentDateTime") or "")
        nxt = f"gmail-sent:{offset + top}" if offset + top < len(self._sent_ids) else None
        return [_pick(m, fields) for m in msgs], nxt

    def failure_line(self, exc) -> None:
        """No plain line for a Gmail error: the caller raises it as it is
        (graph_client.failure_line's answer for an error that is not
        Graph's)."""
        return None
