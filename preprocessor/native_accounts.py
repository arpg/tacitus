#!/usr/bin/env python3
"""The macOS native-accounts backend, Python side.

On a Mac whose owner chose `mail.backend` or `calendar.backend` "macos",
the owner side reads and writes mail and calendars through the accounts
in System Settings > Internet Accounts, the way Mail and Calendar do. No
app registration and no OAuth token exist on this path: the owner's login
session is the credential. The design, the verb table and its gaps are in
docs/macos-native-accounts.md.

The macOS half is a small helper (deploy/macos/tacitus-native/): Swift for
EventKit and Contacts, and a JavaScript for Automation script for Mail.app,
run by the helper under /usr/bin/osascript. This module is the half that
runs anywhere:

  * the JSON protocol the helper speaks (make_request, parse_response,
    NativeError) and two transports to it: SubprocessTransport (one helper
    process per call, for a shell on the Mac) and QueueTransport (request
    files in an owner-private directory that the helper's launch agent
    serves in the owner's login session, the path every owner service
    takes);
  * NativeHelper, which refuses a gated helper verb unless a client's gate
    method minted a one-call approval for it;
  * FakeNativeHelper, an in-memory helper the tests drive on any OS;
  * NativeMailClient and NativeCalendarClient, the subset of graph_client
    the EA uses most, returning Graph-shaped dicts so that graph_actions,
    the preprocessor, the closure scrubber and the solver read them as
    they read Graph;
  * the owner-private scope (the accounts, mailboxes and calendars the EA
    sees) and the backend choice;
  * the doctor's rows.

The trust model is the mail mediator's (docs/mail-mediation-spec.md). The
resident never reaches the helper: the queue directory is owner-only, and
the helper and Mail.app run in the owner's login session, which another
user cannot send Apple events into. A gated operation (a send, a calendar
write outside the EA-Managed carve-out) passes the same one-time token
check as on Graph, in the method that owns it.

Owner CLI (on the Mac; nothing here is a mediated tool):
  python3 native_accounts.py status          the helper's view of the permissions
  python3 native_accounts.py request-access  ask for Calendars, Contacts and Mail once
  python3 native_accounts.py fill-scope      ask, then name the calendars and mailboxes of the chosen accounts
  python3 native_accounts.py calendars       every calendar EventKit sees, for the scope file
  python3 native_accounts.py accounts        every Mail account and its mailboxes
  python3 native_accounts.py doctor          the doctor's rows for this backend
"""
from __future__ import annotations

import argparse
import base64
import copy
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import address_lines  # noqa: E402

PROTOCOL_VERSION = 1
SCOPE_FILE = "native-accounts.json"
DRAFTS_FILE = "native-drafts.json"
QUEUE_DIR = "native-queue"
# The helper app, in the owner's own Applications folder.
HELPER_BIN = Path.home() / "Applications" / "Tacitus.app" / "Contents" / "MacOS" / "Tacitus"
RESIDENT_USER = "ea-bot"
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
# How long a sender waits for its answer. The helper reads the number from the
# request ("wait") and does not work past it. A Mail read has longer: Mail
# scans a large mailbox, and the reads run one after the other. It stays
# under the mediator's limit for one command (mail_mediator.EXEC_TIMEOUT_S).
# The helper's half is in app/Mail.swift; tests/test_native_helper_app.py
# holds the two together.
DEFAULT_TIMEOUT_S = 60.0
MAIL_TIMEOUT_S = 110.0
# With less than this left of a command's time no request is placed: the helper
# does not run one that has no more than its margin (3 seconds) left.
LEAST_WAIT_S = 5.0

# mail.backend, calendar.backend and availability.provider (availability.py:
# whose free/busy the solver reads, a choice apart from the two backends).
BACKENDS = {"mail": ("graph", "gmail", "macos"),
            "calendar": ("graph", "google", "macos"),
            "availability": ("graph", "owa", "none")}
DEFAULT_BACKENDS = {"mail": "graph", "calendar": "graph", "availability": "graph"}

# What each helper verb does. "gated" verbs leave the machine or write a
# calendar other people read; NativeHelper sends one only with an approval
# that the client's gate method minted for that one call.
HELPER_VERBS = {
    "status": "read", "request-access": "setup",
    "list-calendars": "read", "list-events": "read", "get-event": "read",
    "create-event": "gated", "update-event": "gated", "delete-event": "gated",
    "find-contacts": "read",
    "mail-status": "read", "list-mailboxes": "read", "list-messages": "read",
    "search-messages": "read", "get-message": "read", "find-thread": "read",
    "save-draft": "draft", "delete-draft": "draft",
    "move-message": "inbox", "set-flags": "inbox",
    "send-message": "gated",
}
# The classes the helper app serves. It answers a verb of any other class
# with permission-denied (`refusedVerbs` in app/main.swift).
SERVED_CLASSES = frozenset({"read", "setup"})
MAIL_HELPER_VERBS = frozenset({
    "mail-status", "list-mailboxes", "list-messages", "search-messages",
    "get-message", "find-thread", "save-draft", "delete-draft",
    "move-message", "set-flags", "send-message"})
ERROR_CODES = frozenset({
    "bad-request", "unknown-verb", "permission-denied", "not-determined",
    "not-found", "unsupported", "mail-not-running", "out-of-scope",
    "timeout", "internal", "protocol"})

# The graph_actions verbs this backend implements, and the client method
# behind each. The class of a verb is never this module's to choose:
# verb_class() reads it from mail_mediation, so the native backend runs
# under exactly the SAFE / GATED split the mediator enforces.
NATIVE_VERBS = {
    "search-mail": ("mail", "search_messages"),
    "list-mail": ("mail", "list_folder_messages"),
    "get-message": ("mail", "get_message_full"),
    "get-conversation": ("mail", "get_conversation_messages"),
    "create-draft": ("mail", "create_draft"),
    "create-reply": ("mail", "create_reply"),
    "update-draft": ("mail", "update_draft"),
    "delete-draft": ("mail", "delete_draft"),
    "archive-message": ("mail", "archive_message"),
    "send-draft": ("mail", "send_draft"),
    "calendar-view": ("calendar", "get_calendar_view"),
    "get-event": ("calendar", "get_event"),
    "create-event": ("calendar", "create_event"),
    "clear-hold": ("calendar", "clear_hold"),
}

# Mailbox names per account kind, the defaults a scope file may override.
# The doctor checks each against the helper's list-mailboxes.
ROLE_DEFAULTS = {
    "exchange": {"inbox": "Inbox", "sentitems": "Sent Items", "archive": "Archive",
                 "drafts": "Drafts", "deleteditems": "Deleted Items"},
    "gmail": {"inbox": "INBOX", "sentitems": "[Gmail]/Sent Mail",
              "archive": "[Gmail]/All Mail", "drafts": "[Gmail]/Drafts",
              "deleteditems": "[Gmail]/Trash"},
    "icloud": {"inbox": "INBOX", "sentitems": "Sent Messages", "archive": "Archive",
               "drafts": "Drafts", "deleteditems": "Deleted Messages"},
    "imap": {"inbox": "INBOX", "sentitems": "Sent", "archive": "Archive",
             "drafts": "Drafts", "deleteditems": "Trash"},
}
ROLES = ("inbox", "sentitems", "archive", "drafts", "deleteditems")
# The order a message id is looked up in: the copy in an inbox is the one
# a reply or an archive acts on, and a Gmail archive (All Mail) holds the
# sent mail and the drafts too, so it comes after them.
LOOKUP_ORDER = ("inbox", "sentitems", "drafts", "archive")
# How long the client keeps what one listing of a mailbox said it holds.
HELD_S = 60.0

# EventKit availability -> Graph showAs.
SHOW_AS = {"busy": "busy", "free": "free", "tentative": "tentative",
           "unavailable": "oof", "not-supported": "busy"}
# getSchedule's availability view characters, by showAs.
VIEW_CHAR = {"free": "0", "tentative": "1", "busy": "2", "oof": "3"}
RESPONSE = {"accepted": "accepted", "declined": "declined", "tentative": "tentativelyAccepted",
            "pending": "notResponded", "unknown": "none", "delegated": "none",
            "completed": "accepted", "in-process": "notResponded"}
# EventKit has no categories, so an EA hold carries this line in its notes;
# get_calendar_view reports it as the category graph_client.is_ea_hold reads.
HOLD_MARKER = "[EA Hold]"
EA_HOLD_CATEGORY = "EA Hold"


class NativeError(RuntimeError):
    """A refusal or failure from the helper or from this module. `code` is
    one of ERROR_CODES. `detail["no_answer"]` is true when the helper was
    asked and gave no answer, so it may have done what it was asked."""

    def __init__(self, code: str, message: str, detail: dict | None = None):
        self.code = code if code in ERROR_CODES else "internal"
        self.detail = detail or {}
        super().__init__(f"{self.code}: {message}")


class MacMailReadOnly(PermissionError):
    """A change to the mail on this Mac that is not a draft: a category, a
    folder, a move. `read_only` tells a caller that no try will do better."""

    read_only = True

    def __init__(self):
        super().__init__(f"{_product()} can read the mail on your Mac but cannot sort or move it there yet.")


# ── the protocol ─────────────────────────────────────────────────────

def make_request(verb: str, args: dict | None = None, *, request_id: str | None = None) -> dict:
    """One request: {"v", "id", "verb", "args"}. The id is 32 hex
    characters, the name the queue files carry."""
    if verb not in HELPER_VERBS:
        raise NativeError("unknown-verb", f"no helper verb {verb!r}")
    rid = request_id or uuid.uuid4().hex
    if not re.fullmatch(r"[0-9a-f]{32}", rid):
        raise NativeError("bad-request", "a request id is 32 hex characters")
    return {"v": PROTOCOL_VERSION, "id": rid, "verb": verb, "args": dict(args or {})}


def encode_request(req: dict) -> bytes:
    return json.dumps(req, sort_keys=True, ensure_ascii=False).encode("utf-8")


def wait_for(req: dict, timeout: float | None = None) -> float:
    """The seconds the sender of `req` waits: `timeout`, else by its verb,
    and never more than the "wait" that the request already names."""
    if timeout is None:
        timeout = MAIL_TIMEOUT_S if req.get("verb") in MAIL_HELPER_VERBS else DEFAULT_TIMEOUT_S
    return min(timeout, req["wait"]) if "wait" in req else timeout


# (when it ends by time.monotonic, its length) of the open time_limit.
_LIMIT: ContextVar[tuple[float, float] | None] = ContextVar("native_time_limit", default=None)


@contextmanager
def time_limit(seconds: float = MAIL_TIMEOUT_S):
    """One command's time for all its requests to the helper, of any kind:
    each waits for what is left, never for more. A limit inside another is
    part of the outer one. A client method that asks more than once
    opens one, so a process that runs on has the whole time for each read; a
    command that calls several methods opens one around them. It holds for the
    thread that opened it: work given to another thread needs a
    contextvars.copy_context()."""
    if _LIMIT.get() is not None:
        yield
        return
    token = _LIMIT.set((time.monotonic() + seconds, seconds))
    try:
        yield
    finally:
        _LIMIT.reset(token)


def parse_response(req: dict, raw) -> dict:
    """The result of `req` from the helper's answer `raw` (bytes, text or a
    dict), or NativeError: a protocol fault when the answer is not one
    response to this request, else the helper's own error."""
    if isinstance(raw, (bytes, bytearray)):
        if len(raw) > MAX_RESPONSE_BYTES:
            raise NativeError("protocol", f"the answer is over {MAX_RESPONSE_BYTES} bytes")
        raw = raw.decode("utf-8", "replace")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as e:
            raise NativeError("protocol", f"the answer is not JSON ({e.msg})") from None
    if not isinstance(raw, dict):
        raise NativeError("protocol", "the answer is not a JSON object")
    if raw.get("v") != PROTOCOL_VERSION:
        raise NativeError("protocol", f"protocol version {raw.get('v')!r}, expected {PROTOCOL_VERSION}")
    if raw.get("id") != req.get("id"):
        raise NativeError("protocol", "the answer is for another request")
    ok = raw.get("ok")
    if ok is True:
        result = raw.get("result")
        if not isinstance(result, dict):
            raise NativeError("protocol", "an ok answer carries no result object")
        return result
    if ok is False:
        err = raw.get("error") if isinstance(raw.get("error"), dict) else {}
        raise NativeError(str(err.get("code") or "internal"),
                          str(err.get("message") or "the helper gave no reason"),
                          {k: v for k, v in err.items() if k not in ("code", "message")})
    raise NativeError("protocol", "the answer has no ok field")


# ── transports ───────────────────────────────────────────────────────

class SubprocessTransport:
    """One helper process per call: `Tacitus call`, the request on
    stdin and the answer on stdout. For an owner shell on the Mac; the
    services use QueueTransport, since the helper must run in the owner's
    login session to reach EventKit and Mail. No `timeout`: by the verb."""

    def __init__(self, helper_path=HELPER_BIN, timeout: float | None = None,
                 runner=subprocess.run):
        self.helper_path = str(helper_path)
        self.timeout = timeout
        self._run = runner

    def __call__(self, req: dict) -> bytes:
        wait = wait_for(req, self.timeout)
        try:
            p = self._run([self.helper_path, "call"], input=encode_request({**req, "wait": wait}),
                          capture_output=True, timeout=wait)
        except subprocess.TimeoutExpired:
            raise NativeError("timeout", f"the helper did not answer in {wait:.0f} s",
                              {"no_answer": True}) from None
        except OSError as e:
            raise NativeError("internal", f"the helper did not start ({e.strerror})") from None
        if not p.stdout:
            tail = (p.stderr or b"")[-300:].decode("utf-8", "replace").strip()
            raise NativeError("internal", f"the helper exited {p.returncode} with no answer"
                              + (f": {tail}" if tail else ""), {"no_answer": True})
        return p.stdout


def _check_queue_dir(path: Path) -> None:
    """The queue must be a real directory of this euid that nobody else can
    read or enter: request files carry mail and drafts."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        raise NativeError("internal", f"the helper queue {path} does not exist") from None
    import stat as _stat
    if not _stat.S_ISDIR(st.st_mode):
        raise NativeError("protocol", f"the helper queue {path} is not a directory")
    if st.st_uid != os.geteuid() or st.st_mode & 0o077:
        raise NativeError("protocol", f"the helper queue {path} must be this user's, mode 0700")


class QueueTransport:
    """Request files in an owner-private directory, served by the helper's
    launch agent: `req-<id>.json` in, `resp-<id>.json` out. Both sides write
    a file under a temporary name and rename it, so a reader never sees half
    a file. No `timeout`: by the verb."""

    def __init__(self, queue_dir, timeout: float | None = None, poll_s: float = 0.1):
        self.queue_dir = Path(queue_dir)
        self.timeout = timeout
        self.poll_s = poll_s

    def __call__(self, req: dict) -> bytes:
        from owner_trust import read_owner_file, write_owner_file
        _check_queue_dir(self.queue_dir)
        req_path = self.queue_dir / f"req-{req['id']}.json"
        resp_path = self.queue_dir / f"resp-{req['id']}.json"
        wait = wait_for(req, self.timeout)
        write_owner_file(req_path, encode_request({**req, "wait": wait}), mode=0o600)
        deadline = time.monotonic() + wait
        try:
            while True:
                late = time.monotonic() >= deadline
                if resp_path.exists():
                    data = read_owner_file(resp_path)
                    resp_path.unlink(missing_ok=True)
                    return data
                if late:
                    break
                time.sleep(self.poll_s)
        finally:
            # A request nobody took is withdrawn, also when this process is
            # interrupted, so a late helper does not act on it.
            req_path.unlink(missing_ok=True)
        raise NativeError("timeout", f"the helper agent did not answer in {wait:.0f} s "
                          "(is it loaded? launchctl print gui/$(id -u)/org.ea-system.tacitus-native)",
                          {"no_answer": True})


class _Approval:
    """A pass for one gated helper call, minted by a client's gate method
    after its check and spent by the first use."""

    __slots__ = ("verb", "used")

    def __init__(self, verb: str):
        self.verb = verb
        self.used = False


class NativeHelper:
    """The helper behind a transport. A gated verb needs an _Approval for
    that verb that has not been used. Inside a time_limit a request waits for
    what is left of it."""

    def __init__(self, transport):
        self._transport = transport

    def call(self, verb: str, args: dict | None = None, *, approval: _Approval | None = None) -> dict:
        req = make_request(verb, args)
        if HELPER_VERBS[verb] == "gated":
            if not isinstance(approval, _Approval) or approval.verb != verb or approval.used:
                raise NativeError("permission-denied",
                                  f"{verb} is gated: it runs only after the owner's approval")
            approval.used = True
        account = req["args"].get("account")
        if _LIMIT.get() is not None:
            ends, seconds = _LIMIT.get()
            left = ends - time.monotonic()
            if left < LEAST_WAIT_S:
                whom = f"the Mail account {account!r}" if account else "for more"
                raise NativeError("timeout", f"no time was left to ask {whom}: the requests before "
                                  f"it took {seconds - left:.0f} of the {seconds:.0f} s for one command")
            req["wait"] = left
        try:
            return parse_response(req, self._transport(req))
        except NativeError as e:
            if e.code != "timeout" or not account:
                raise
            reason = str(e).split(": ", 1)[-1]
            raise NativeError("timeout", f"no answer in time from the Mail account {account!r}: {reason}",
                              e.detail) from None


# ── identities ───────────────────────────────────────────────────────
# Mail.app's own message id is a per-mailbox integer that changes when a
# message moves. The RFC 5322 Message-ID does not, so a message's handle is
# built from it. Every handle is a plain mail id (mail_mediation.is_plain_id):
# a prefix, then base64url without padding.

_MAX_HANDLE = 512
_MSGID_RE = re.compile(r"<([^<>\s]+)>")


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


def _unb64(text: str) -> str:
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        raise ValueError("not a native handle") from None


def bare_message_id(value: str) -> str:
    """A Message-ID without its angle brackets or surrounding space."""
    return str(value or "").strip().strip("<>").strip()


def _handle(prefix: str, value: str) -> str:
    if not value:
        raise ValueError(f"nothing to make a {prefix} handle from")
    h = prefix + _b64(value)
    if len(h) > _MAX_HANDLE:
        raise ValueError(f"a {prefix} handle would be longer than {_MAX_HANDLE} characters")
    return h


def _unhandle(prefix: str, handle: str) -> str:
    if not isinstance(handle, str) or not handle.startswith(prefix) or handle == prefix:
        raise ValueError(f"not a {prefix} handle")
    return _unb64(handle[len(prefix):])


def message_handle(message_id: str) -> str:
    return _handle("nm_", bare_message_id(message_id))


def message_id_of(handle: str) -> str:
    return _unhandle("nm_", handle)


def conversation_handle(root: str) -> str:
    return _handle("nt_", bare_message_id(root))


def root_of(conversation_id: str) -> str:
    return _unhandle("nt_", conversation_id)


def event_handle(event_id: str, occurrence: str = "") -> str:
    return _handle("ne_", f"{event_id}\x1f{occurrence or ''}")


def event_of(handle: str) -> tuple[str, str]:
    eid, _, occ = _unhandle("ne_", handle).partition("\x1f")
    return eid, occ


def new_draft_handle() -> str:
    return "nd_" + uuid.uuid4().hex


def thread_root(rec: dict) -> str:
    """The Message-ID a message's thread is named by: the first id in
    References (RFC 5322 keeps the first), else In-Reply-To, else its own.
    A reply that carries neither header starts a thread of its own. An id too
    long for a handle names no thread, so one sender's header cannot end a
    read of the whole mailbox."""
    headers = rec.get("headers") or {}
    for name in ("references", "in-reply-to"):
        for mid in _MSGID_RE.findall(str(headers.get(name) or "")):
            if len("nt_" + _b64(mid)) <= _MAX_HANDLE:
                return mid
    return bare_message_id(rec.get("message_id"))


# ── scope and backend ────────────────────────────────────────────────

@dataclass
class MailAccount:
    name: str
    kind: str
    addresses: list[str]
    mailboxes: dict[str, str]
    search: list[str]


@dataclass
class NativeScope:
    """What the EA sees: the owner's choice, from the owner-private
    native-accounts.json. The resident cannot write that file, so it cannot
    widen its own view."""
    accounts: list[MailAccount] = field(default_factory=list)
    calendars: dict[str, dict] = field(default_factory=dict)
    default_calendar: str = ""
    ea_managed: str = ""
    shared: dict[str, str] = field(default_factory=dict)
    contacts: bool = False
    search_days: int = 90
    search_body: bool = True
    backend: dict[str, str] = field(default_factory=dict)

    def addresses(self) -> set[str]:
        return {a.lower() for acct in self.accounts for a in acct.addresses}

    def account(self, name: str) -> MailAccount:
        for a in self.accounts:
            if a.name == name:
                return a
        raise NativeError("out-of-scope", f"the Mail account {name!r} is not in the EA's scope")

    def boxes(self, folder: str | None) -> list[tuple[MailAccount, str, str]]:
        """(account, mailbox name, role or "") for a folder argument: a role
        name (inbox, sentitems, ...) in every account, a mailbox name in
        the accounts whose scope lists it, or None for every searchable
        mailbox. A folder in no account's scope is refused, and so is any
        folder of a scope without an account: nothing was read there."""
        if not self.accounts:
            raise NativeError("out-of-scope", "no Mail account has been chosen yet")
        out = []
        if folder is None:
            for a in self.accounts:
                for name in a.search:
                    out.append((a, name, _role_of(a, name)))
            return out
        key = str(folder).strip()
        if key.lower() in ROLES:
            out = [(a, a.mailboxes[key.lower()], key.lower()) for a in self.accounts
                   if a.mailboxes.get(key.lower())]
        else:
            for a in self.accounts:
                for name in a.search:
                    if name.lower() == key.lower():
                        out.append((a, name, _role_of(a, name)))
        if not out:
            raise NativeError("out-of-scope", f"no mailbox named {folder!r} is in the EA's scope")
        return out


def _role_of(acct: MailAccount, mailbox: str) -> str:
    for role, name in acct.mailboxes.items():
        if name == mailbox:
            return role
    return ""


def scope_from_dict(doc: dict) -> NativeScope:
    """A NativeScope from the scope file's JSON; ValueError on a shape
    that would leave the EA reading something the owner did not name."""
    if not isinstance(doc, dict):
        raise ValueError("the scope file holds no JSON object")
    mail = doc.get("mail") or {}
    cal = doc.get("calendar") or {}
    accounts = []
    seen = set()
    for raw in mail.get("accounts") or []:
        name = str(raw.get("name") or "").strip()
        kind = str(raw.get("kind") or "imap").strip().lower()
        if not name or name in seen:
            raise ValueError("every Mail account needs a name of its own")
        if kind not in ROLE_DEFAULTS:
            raise ValueError(f"account {name!r}: kind is one of {', '.join(ROLE_DEFAULTS)}")
        boxes = dict(ROLE_DEFAULTS[kind])
        for role, mbox in (raw.get("mailboxes") or {}).items():
            if role not in ROLES:
                raise ValueError(f"account {name!r}: no mailbox role {role!r}")
            boxes[role] = str(mbox)
        addresses = [str(a).strip() for a in raw.get("addresses") or [] if str(a).strip()]
        if not addresses:
            raise ValueError(f"account {name!r}: list the addresses it sends and receives as")
        search = [str(s) for s in raw.get("search")
                  or [boxes["inbox"], boxes["sentitems"], boxes["archive"]]]
        accounts.append(MailAccount(name, kind, addresses, boxes, search))
        seen.add(name)
    calendars = {}
    for raw in cal.get("calendars") or []:
        cid = str(raw.get("id") or "").strip()
        if not cid:
            raise ValueError("every calendar in the scope needs its EventKit id")
        calendars[cid] = {"title": str(raw.get("title") or cid),
                          "blocking": bool(raw.get("blocking", True)),
                          "write": bool(raw.get("write", False))}
    default = str(cal.get("default") or "")
    ea_managed = str(cal.get("ea_managed") or "")
    for label, cid in (("default", default), ("ea_managed", ea_managed)):
        if cid and cid not in calendars:
            raise ValueError(f"calendar.{label} names a calendar that is not in calendar.calendars")
    shared = {str(k).lower(): str(v) for k, v in (cal.get("shared") or {}).items()}
    for addr, cid in shared.items():
        if cid not in calendars:
            raise ValueError(f"calendar.shared[{addr!r}] names a calendar that is not in the scope")
    backend = {}
    for kind, value in (doc.get("backend") or {}).items():
        if kind in BACKENDS and value in BACKENDS[kind]:
            backend[kind] = value
    return NativeScope(accounts=accounts, calendars=calendars, default_calendar=default,
                       ea_managed=ea_managed, shared=shared,
                       contacts=bool((doc.get("contacts") or {}).get("enabled", False)),
                       search_days=int(mail.get("search_days") or 90),
                       search_body=bool(mail.get("search_body", True)), backend=backend)


def scope_path() -> Path:
    from owner_trust import private_dir
    return private_dir() / SCOPE_FILE


def load_scope(path=None) -> NativeScope:
    """The owner-private scope, read through the owner checks."""
    from owner_trust import read_owner_file
    p = Path(path) if path else scope_path()
    return scope_from_dict(json.loads(read_owner_file(p).decode("utf-8")))


def account_kind(type_: str, server: str = "") -> str:
    """The ROLE_DEFAULTS entry of a Mail account, from the account type and
    the server name that Mail gives."""
    t, host = str(type_ or "").lower(), str(server or "").lower().rstrip(".")
    if "icloud" in t or re.search(r"(^|\.)mail\.me\.com$", host):
        return "icloud"
    if "ews" in t or "exchange" in t or re.search(r"(^|\.)(office365|outlook|outlook\.office)\.com$", host):
        return "exchange"
    if re.search(r"(^|\.)(gmail|googlemail|google)\.com$", host):
        return "gmail"
    return "imap"


def usual_mailboxes(kind: str, names) -> dict[str, str]:
    """{role: mailbox} for each role whose default for `kind` is not among
    the account's mailboxes `names`, when exactly one of them has the name
    another kind of account uses for that role."""
    out = {}
    for role, default in ROLE_DEFAULTS[kind].items():
        found = {boxes[role] for boxes in ROLE_DEFAULTS.values()} & set(names)
        if default not in found and len(found) == 1:
            out[role] = found.pop()
    return out


def _own_calendars(calendars: list[dict], names: set[str]) -> list[dict]:
    """The calendars of the account that `names` (lower case) name, which the
    person can write to: one that is only read there is someone else's, a
    subscription or the birthdays."""
    return [c for c in calendars if c.get("id") and str(c.get("source") or "").strip().lower() in names
            and c.get("writable") and c.get("source_type") not in ("subscribed", "birthdays")]


def _lower(addresses) -> set[str]:
    return {str(a).strip().lower() for a in addresses or [] if str(a).strip()}


def _name_in_mail(row: dict, listed: list[dict]) -> str:
    """The name Mail has for the account of `row`, an entry of the scope
    file: the entry's own name, or the new one when the account was renamed
    (no account of the old name has its address, and one of another name
    has). "" when the old name is another account's now."""
    mine, name = _lower(row["addresses"]), str(row["name"]).strip()
    same = [_lower(a.get("addresses")) for a in listed if str(a.get("name") or "").strip() == name]
    if not listed or any(not theirs or theirs & mine for theirs in same):
        return name
    now = {str(a.get("name") or "").strip() for a in listed if _lower(a.get("addresses")) & mine}
    return now.pop() if len(now) == 1 else "" if same else name


def scope_doc(mail_accounts: list[dict], calendars: list[dict], have: dict | None = None,
              listed: list[dict] | None = None, fill: bool = False) -> tuple[dict, list[dict]]:
    """(the scope file's JSON, the accounts left out). The JSON is `have`,
    the file as it is, plus `mail_accounts` ({"name", "type", "server",
    "addresses"}, and "mailboxes" when the helper listed them) and their own
    calendars from `calendars` (the helper's list-calendars), read and never
    written. `listed` is every account Mail has, also one that is turned off
    or not chosen: Mail finds an account by its name alone, so one whose name
    another account has is left out, with its calendars. Each account left
    out is {"addresses", "why"}, a sentence for the person.

    What `have` says stays as it is, but for the name of an account that was
    renamed in Mail. An account it has already (by address) gets a mailbox
    only for a role it does not name, and calendars only when the file names
    none at all, or with `fill` when it names none of that account.
    ValueError when the result is not a scope."""
    doc = copy.deepcopy(have or {})
    listed = listed or []
    mail = doc["mail"] = dict(doc.get("mail") or {})
    rows = mail["accounts"] = list(mail.get("accounts") or [])
    cal = doc.get("calendar") or {}
    named = {str(c.get("id")) for c in cal.get("calendars") or []}
    names = [str(a.get("name") or "").strip() for a in listed]
    new, left_out = [], []
    for acct in mail_accounts:
        name = str(acct.get("name") or "").strip()
        addresses = [str(a).strip() for a in acct.get("addresses") or [] if str(a).strip()]
        lower = _lower(addresses)
        if not name or not addresses:
            continue
        row = next((r for r in rows if lower & _lower(r["addresses"])), None)
        if row:
            name = _name_in_mail(row, listed)
        other = next((r for r in rows if r is not row and str(r["name"]).strip() == name), None)
        why = ""
        if not name:
            why = (f"The account named {row['name']} in Mail is not {row['addresses'][0]} any more. Mail is read "
                   "by the name of the account, so give that one another name in Mail.")
        elif names.count(name) > 1:
            why = f"Mail has two accounts named {name}. Give each its own name in Mail, then try again."
        elif other:
            why = (f"Another account named {name} was chosen before: {other['addresses'][0]}. Give "
                   f"{addresses[0]} its own name in Mail, then try again.")
        if why:
            left_out.append({"addresses": lower, "why": why})
            continue
        known = row is not None
        if not known:
            row = {"name": name, "kind": account_kind(acct.get("type"), acct.get("server")),
                   "addresses": addresses}
            rows.append(row)
        elif str(row["name"]).strip() != name:
            row["name"] = name
        kind = str(row.get("kind") or "imap").strip().lower()
        boxes = usual_mailboxes(kind, acct.get("mailboxes") or [])
        if set(boxes) - set(row.get("mailboxes") or {}):
            row["mailboxes"] = {**boxes, **(row.get("mailboxes") or {})}
        mine = _own_calendars(calendars, lower | {name.lower()})
        if (fill or not known or not named) and not named & {c["id"] for c in mine}:
            new += [{"id": c["id"], "title": str(c.get("title") or c["id"]), "blocking": True, "write": False}
                    for c in mine]
    if new:
        doc["calendar"] = {**cal, "calendars": [*(cal.get("calendars") or []), *new]}
    scope_from_dict(doc)
    return doc, left_out


def _scope_on_disk(path: Path) -> dict | None:
    """The scope file's JSON, or None with no file there; ValueError with a
    sentence for one that cannot be read or is not a scope."""
    from owner_trust import OwnerTrustError, read_owner_file
    try:
        doc = json.loads(read_owner_file(path).decode("utf-8"))
        scope_from_dict(doc)
        return doc
    except FileNotFoundError:
        return None
    except (OwnerTrustError, OSError, ValueError, TypeError, AttributeError, RecursionError) as e:
        raise ValueError(f"{path} cannot be used: {str(e)[:160]}") from None


def fill_scope(picked: list[dict] | None = None, helper: NativeHelper | None = None, path=None,
               listed: list[dict] | None = None, calendars: bool = True) -> dict:
    """Add `picked` (Mail accounts, as scope_doc takes them; None: the ones
    in the scope file) to the scope file, with the mailboxes and, with
    `calendars`, the calendars that `helper` names. `listed` is every account
    Mail has (None: the helper's mail-status). With no answer from the
    helper, no calendar is added and the mailboxes are the defaults. Returns
    {"scope": the scope now, "calendars": the titles added, "renamed": (old,
    new) names, "left_out": scope_doc's}. ValueError, with nothing written,
    when the file there cannot be used."""
    from owner_trust import OwnerTrustError, write_owner_file
    path = Path(path) if path else scope_path()
    have = _scope_on_disk(path)
    before = scope_from_dict(have or {})
    targets = copy.deepcopy(picked) if picked is not None else \
        [{"name": a.name, "addresses": a.addresses} for a in before.accounts]

    silent = helper is None

    def ask(verb: str, args: dict | None = None) -> dict:
        nonlocal silent
        if silent:
            return {}
        try:
            return helper.call(verb, args or {})
        except NativeError as e:
            # One with no answer has none for the next question either.
            silent = e.code in ("timeout", "protocol", "internal")
            return {}

    found = (ask("list-calendars").get("calendars") or []) if calendars else []
    if listed is None:
        listed = ask("mail-status").get("accounts") or []
    for acct in targets:
        name = (picked is None and _name_in_mail(acct, listed)) or acct.get("name")
        acct["mailboxes"] = ask("list-mailboxes", {"account": name}).get("mailboxes") or []
    doc, left_out = scope_doc(targets, found, have, listed, fill=picked is None)
    scope = scope_from_dict(doc)
    if scope != before:
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            write_owner_file(path, json.dumps(doc, indent=2, ensure_ascii=False) + "\n", mode=0o600)
        except (OwnerTrustError, OSError) as e:
            raise ValueError(f"{path} cannot be written: {str(e)[:160]}") from None
    return {"scope": scope, "left_out": left_out,
            "calendars": [c["title"] for cid, c in scope.calendars.items() if cid not in before.calendars],
            "renamed": [(old.name, now.name) for old, now in zip(before.accounts, scope.accounts)
                        if old.name != now.name]}


def calendars_from_mac() -> bool:
    """Whether the scope's calendars are read: not when the owner's copy of
    the choice reads the mail on this Mac and the calendar elsewhere."""
    import accounts
    choice = accounts.owner_choice()[0] or {}
    return not ((choice.get("mail") or {}).get("backend") == "macos"
                and (choice.get("calendar") or {}).get("backend") != "macos")


def backends(config_path=None, scope: NativeScope | None = None) -> dict:
    """{"mail", "calendar", "availability"}. ea-config.json gives the value the
    resident and the doctor read; in an owner process the owner-private
    scope file's `backend` block outranks it, since the resident can write
    ea-config.json, and accounts.json outranks both for mail and calendar,
    as accounts.configured reads them (one that cannot be read names nothing
    here: every read of mail or the calendar says so itself). Neither value
    widens what the resident may do: the verb gate is the same on every
    backend."""
    import accounts
    import ea_config
    out = dict(ea_config.get_backends(config_path))
    owner = accounts.is_owner()
    if scope is None and owner:
        try:
            scope = load_scope() if scope_path().exists() else None
        except Exception:
            scope = None
    if scope is not None:
        out.update(scope.backend)
    if owner and accounts.owner_file().exists():
        try:
            out.update({kind: accounts.configured(kind, owner=True) for kind in accounts.KNOWN})
        except accounts.AccountsUnreadable:
            pass
    return out


def verb_class(verb: str) -> str:
    """SAFE or GATED for a graph_actions verb, from mail_mediation."""
    import mail_mediation
    if verb in mail_mediation.GATED["graph_actions"]:
        return "GATED"
    if verb in mail_mediation.SAFE["graph_actions"]:
        return "SAFE"
    return "UNKNOWN"


# ── shapes ───────────────────────────────────────────────────────────

def _graph_time(value: str) -> str:
    """An ISO time as Graph writes one: UTC, seconds, a Z."""
    if not value:
        return ""
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _iso_utc(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _addr(name: str, address: str) -> dict:
    return {"emailAddress": {"name": name or "", "address": address or ""}}


def _recipients(rows) -> list:
    return [_addr(r.get("name", ""), r.get("address", "")) for r in rows or []
            if (r or {}).get("address")]


def folder_id(account: str, mailbox: str, role: str) -> str:
    """The `parentFolderId` of a mailbox: its role, the same in every account,
    else "<account>/<mailbox>"."""
    return role or f"{account}/{mailbox}"


def attachment_rows(rec: dict) -> list:
    """A record's files as Graph's attachment fields. The id is the file's
    place in the message: Mail gives none that a script can rely on."""
    return [{"id": str(n), "name": a.get("name", ""), "contentType": a.get("mime", ""),
             "size": a.get("size", 0), "isInline": False}
            for n, a in enumerate(rec.get("attachments") or [], 1)]


def graph_message(rec: dict, *, role: str = "", full: bool = False) -> dict:
    """A helper message record as the Graph message fields graph_client
    selects (MAIL_FIELDS, and `body` when full). Mail has no categories. A
    record whose Message-ID makes no handle raises ValueError."""
    name, address, others = address_lines.sender(rec.get("sender"))
    mid = bare_message_id(rec.get("message_id"))
    content = str(rec.get("content") or "")
    preview = str(rec.get("preview") or content)[:255]
    out = {
        "id": message_handle(mid),
        "internetMessageId": f"<{mid}>",
        "conversationId": conversation_handle(thread_root(rec)),
        "subject": rec.get("subject") or "",
        "from": _addr(name, address),
        "sender": _addr(name, address),
        "toRecipients": _recipients(rec.get("to")),
        "ccRecipients": _recipients(rec.get("cc")),
        "bccRecipients": _recipients(rec.get("bcc")) + [_addr("", a) for a in others],
        "receivedDateTime": _graph_time(rec.get("date_received")),
        "sentDateTime": _graph_time(rec.get("date_sent")),
        "bodyPreview": " ".join(preview.split())[:255],
        "hasAttachments": bool(rec.get("attachments")),
        "conversationIndex": "",
        "flag": {"flagStatus": "flagged" if rec.get("flagged") else "notFlagged"},
        "isRead": bool(rec.get("read")),
        "importance": "normal",
        "categories": [],
        "isDraft": role == "drafts",
        "parentFolderId": folder_id(rec.get("account", ""), rec.get("mailbox", ""), role),
        "mailbox": {"account": rec.get("account", ""), "name": rec.get("mailbox", ""),
                    "role": role},
    }
    if full:
        out["body"] = {"contentType": "Text", "content": content}
        out["attachments"] = attachment_rows(rec)
        out["internetMessageHeaders"] = [{"name": n, "value": v}
                                         for n, v in (rec.get("headers") or {}).items() if v]
    return out


def _sort_key(m: dict) -> str:
    return m.get("receivedDateTime") or m.get("sentDateTime") or ""


def _norm_text(text: str) -> str:
    return " ".join(str(text or "").split())


# ── drafts ───────────────────────────────────────────────────────────

class DraftRegistry:
    """The EA's drafts, owner-private: what each draft says, and which Mail
    draft holds it now. Mail has no way to edit a saved draft in place, so
    an edit saves a new Mail draft and deletes the old one; the EA's handle
    (nd_<hex>) stays, and the approval fingerprint is computed from here."""

    def __init__(self, path):
        self.path = Path(path)

    def _load(self) -> dict:
        from owner_trust import read_owner_file
        try:
            return json.loads(read_owner_file(self.path).decode("utf-8"))
        except FileNotFoundError:
            return {}

    def _save(self, doc: dict) -> None:
        from owner_trust import write_owner_file
        write_owner_file(self.path, json.dumps(doc, sort_keys=True, indent=1), mode=0o600)

    def get(self, handle: str) -> dict | None:
        return self._load().get(handle)

    def put(self, handle: str, entry: dict) -> None:
        doc = self._load()
        doc[handle] = entry
        self._save(doc)

    def delete(self, handle: str) -> None:
        doc = self._load()
        if doc.pop(handle, None) is not None:
            self._save(doc)


def draft_parts(entry: dict) -> dict:
    """The fingerprint parts (draft_fingerprint.canonical) of a registry
    entry. A reply's quote is Mail's to add and is not part of it; the
    message it answers is."""
    att = []
    for path in entry.get("attachments") or []:
        try:
            data = Path(path).read_bytes()
            att.append({"name": Path(path).name, "content_type": "", "size": len(data),
                        "content": "sha256:" + hashlib.sha256(data).hexdigest()})
        except OSError:
            att.append({"name": Path(path).name, "content_type": "", "size": 0,
                        "content": "missing"})
    reply_to = (entry.get("reply_to") or {}).get("message_id", "")
    return {
        "to": [(r.get("name", ""), r.get("address", "")) for r in entry.get("to") or []],
        "cc": [(r.get("name", ""), r.get("address", "")) for r in entry.get("cc") or []],
        "from": [("", entry.get("sender", ""))],
        "raw_headers": {"reply_to": [reply_to] if reply_to else []},
        "subject": entry.get("subject", ""),
        "body": [["text", entry.get("body", "")]],
        "attachments": att,
    }


def _resident_euid() -> bool:
    """True in a process of the resident user, which never sends."""
    try:
        import pwd
        return os.geteuid() == pwd.getpwnam(RESIDENT_USER).pw_uid
    except KeyError:
        return False


def _default_approve(token, action, identifier, fingerprint=None) -> bool:
    """The Graph path's own library gate (graph_client._validate_library_token):
    the one-time button tokens, the in-process approvals and the
    scheduled-send credential, all bound to the action and the id."""
    try:
        import graph_client
    except Exception:
        return False
    return graph_client._validate_library_token(token, action, identifier, fingerprint)


def _draft_lock(message_id: str):
    try:
        import draft_lock
    except Exception:
        return nullcontext()
    return draft_lock.hold([message_id])


class _Scoped:
    """A client's `scope`: the NativeScope it was given, or the one a function
    loads at the first read. A module that takes its client at import meets a
    missing scope as a failed read."""

    _what = ""      # what the owner chooses in it, for a failure's words

    @property
    def scope(self) -> NativeScope:
        if callable(self._scope):
            try:
                self._scope = self._scope()
            except FileNotFoundError:
                raise NativeError("out-of-scope", f"no {self._what} has been chosen yet") from None
            except Exception as e:
                raise NativeError("out-of-scope", f"the list of {self._what}s to read is damaged "
                                  f"({type(e).__name__})") from None
        return self._scope


# ── mail ─────────────────────────────────────────────────────────────

class NativeMailClient(_Scoped):
    """Mail.app through the helper, in graph_client's shapes: the mail
    contract and the readers' reads of accounts.py, and drafts.

    `scope` is a NativeScope or a function that loads one at the first read.
    `approve(token, action, identifier, fingerprint)` is the token check of
    a gated call (default: graph_client's); `is_resident()` says whether
    this process is the resident's (default: by euid); `lock(draft_id)` is
    the per-draft lock a send holds (default: draft_lock).

    A method that asks Mail more than once does it in one time_limit. When
    that runs out it raises `timeout`: a part of the mail is never returned
    as if it were all of it."""

    _what = "Mail account"

    # The mail cannot be sorted or moved: a reader whose work ends in a
    # category or a move does not start it.
    read_only = True

    def __init__(self, helper: NativeHelper, scope, drafts: DraftRegistry, *,
                 approve=None, is_resident=None, lock=None, now=None):
        self.helper = helper
        self._scope = scope
        self._held_by: dict[tuple, tuple] = {}      # _held
        self._sent_page: list | None = None         # get_sent_page
        self.drafts = drafts
        self._approve = approve or _default_approve
        self._is_resident = is_resident or _resident_euid
        self._lock = lock or _draft_lock
        self._now = now or (lambda: datetime.now(timezone.utc))

    # reads

    def _since(self, days) -> str | None:
        return None if days is None else _iso_utc(self._now() - timedelta(days=days))

    def _message(self, rec: dict, role: str, *, full: bool = False) -> dict:
        """graph_message, and for mail in a Sent mailbox own_mail's
        `sent_copy`: whether it is from an address of the scope."""
        m = graph_message(rec, role=role, full=full)
        if role == "sentitems":
            m["sent_copy"] = m["from"]["emailAddress"]["address"].lower() in self.scope.addresses()
        return m

    def _shaped(self, recs: list, boxes: list[dict], *, full: bool = False) -> list:
        """The records of one read of `boxes` as Graph messages. A message
        without a Message-ID that makes a handle is left out: it could not be
        told from another one. stderr says how many, and nothing about them: a
        verb's caller sees it beside the list, a scheduled run in its log."""
        roles = {(b["account"], b["mailbox"]): b["role"] for b in boxes}
        out, skipped = [], 0
        for r in recs:
            try:
                message_handle(r.get("message_id"))
            except ValueError:
                skipped += 1
                continue
            out.append(self._message(r, roles.get((r.get("account"), r.get("mailbox")), ""), full=full))
        if skipped:
            print(f"Not in this list: {skipped} message(s) in Mail that have no id to tell them apart.",
                  file=sys.stderr)
        return out

    def _ask(self, verb: str, args: dict, boxes: list[dict] | None = None) -> tuple[list, bool]:
        """(records, has_more) of one read. An answer without a list is a
        failed read, not an empty mailbox."""
        if boxes is not None:
            args = {"mailboxes": [{"account": b["account"], "mailbox": b["mailbox"]} for b in boxes], **args}
        res = self.helper.call(verb, args)
        if not isinstance(res.get("messages"), list):
            raise NativeError("protocol", "the helper gave no list of messages")
        return res["messages"], bool(res.get("has_more"))

    def _boxes(self, folder: str | None) -> list[dict]:
        return [{"account": a.name, "mailbox": m, "role": r} for a, m, r in self.scope.boxes(folder)]

    @time_limit()
    def _list(self, folder: str, *, since: str | None = None, top: int | None = None,
              preview: bool = True, full: bool = False) -> tuple[list, bool]:
        """(messages newest first, has_more) of one folder across the accounts
        in scope. Mail gives the start of a text only by a read of the whole
        text, one message at a time: without `preview` there is none."""
        recs, more, boxes = [], False, self._boxes(folder)
        for b in boxes:
            got, cut = self._ask("list-messages", {
                "account": b["account"], "mailbox": b["mailbox"], "since": since, "top": top,
                "detail": "full", "preview": preview or full})
            recs, more = recs + got, more or cut
        out = self._shaped(recs, boxes, full=full)
        out.sort(key=_sort_key, reverse=True)
        return out, more

    def list_folder_messages(self, folder: str = "inbox", top: int = 25,
                             order_by: str = "receivedDateTime", since: str | None = None):
        """Newest-first page of one folder across the accounts in scope.
        Returns (messages, has_more), as graph_client does."""
        out, more = self._list(folder, since=since, top=top)
        return out[:top], more or len(out) > top

    def get_messages(self, folder: str = "inbox", days_back: int | None = None,
                     unread_only: bool = False, full_body: bool = False) -> list:
        """A folder's mail, newest first. Without a window it has no
        `bodyPreview`."""
        out, _ = self._list(folder, since=self._since(days_back), full=full_body,
                            preview=days_back is not None)
        return [m for m in out if not (unread_only and m["isRead"])]

    @time_limit()
    def get_entire_inbox(self, **kwargs) -> list:
        """Every message in the inbox. The mail of the scope's search window
        has its `bodyPreview`; for older mail it is blank."""
        recent = self.get_messages("inbox", days_back=self.scope.search_days, **kwargs)
        out = _dedupe(recent + self.get_messages("inbox", **kwargs))
        out.sort(key=_sort_key, reverse=True)
        return out

    def get_sent(self, days_back: int = 14, **kwargs) -> list:
        return self.get_messages("sentitems", days_back=days_back, **kwargs)

    def search_messages(self, query: str, top: int = 25, folder: str | None = None):
        """Subject and sender (and the body, when the scope allows) within
        the scope's search window. Returns (messages, has_more)."""
        boxes = self._boxes(folder)
        recs, more = self._ask("search-messages", {
            "query": str(query), "since": self._since(self.scope.search_days),
            "top": top, "body": self.scope.search_body, "preview": True}, boxes)
        msgs = _dedupe(self._shaped(recs, boxes))
        msgs.sort(key=_sort_key, reverse=True)
        return msgs[:top], more or len(msgs) > top

    @time_limit()
    def list_messages_from(self, address: str, fields, top: int = 50) -> list:
        """The newest messages from one address, in any mailbox of the scope.
        The search also finds mail with the address in its subject, so it
        asks for more while that takes the place of the mail asked for."""
        fields = _gmail()._field_list(fields)
        boxes, ask, more, msgs = self._every_box(), top, True, []
        while more and len(msgs) < top:
            recs, more = self._ask("search-messages", {
                "query": address, "since": None, "top": ask, "body": False,
                "preview": bool({"body", "bodyPreview"} & set(fields))}, boxes)
            msgs = [m for m in _dedupe(self._shaped(recs, boxes, full=True))
                    if m["from"]["emailAddress"]["address"].lower() == address.strip().lower()]
            ask *= 4
        msgs.sort(key=_sort_key, reverse=True)
        return [_gmail()._pick(m, fields) for m in msgs[:top]]

    def _lookup_boxes(self) -> list[dict]:
        out = []
        for role in LOOKUP_ORDER:
            for a in self.scope.accounts:
                if a.mailboxes.get(role):
                    out.append({"account": a.name, "mailbox": a.mailboxes[role], "role": role})
        if not out:
            raise NativeError("out-of-scope", "the scope names no mailbox to look in")
        return out

    def _other_boxes(self, asked: list[dict]) -> list[dict]:
        """The mailboxes of the scope that are not in `asked`: the deleted
        mail, and what a search reads beyond the roles."""
        seen, out = {(b["account"], b["mailbox"]) for b in asked}, []
        for a in self.scope.accounts:
            for name in [a.mailboxes.get("deleteditems"), *a.search]:
                if name and (a.name, name) not in seen:
                    seen.add((a.name, name))
                    out.append({"account": a.name, "mailbox": name, "role": _role_of(a, name)})
        return out

    def _every_box(self) -> list[dict]:
        boxes = self._lookup_boxes()
        return boxes + self._other_boxes(boxes)

    def _one(self, boxes: list[dict], message_id: str, *, full: bool) -> dict | None:
        """The one message with that Message-ID in the mailboxes named, or
        None when each was read and none holds it. Two different messages
        with one Message-ID are neither: not-found, `detail["ambiguous"]`."""
        res = self.helper.call("get-message", {
            "mailboxes": [{"account": b["account"], "mailbox": b["mailbox"]} for b in boxes],
            "message_id": message_id, "full": full})
        if res.get("ambiguous"):
            raise NativeError("not-found", "more than one message has that Message-ID", {"ambiguous": True})
        rec = res.get("message")
        if rec and not bare_message_id(rec.get("message_id")):
            raise NativeError("internal", "the message moved while it was read")
        return rec or None

    @time_limit()
    def _find(self, message_handle_: str, *, full: bool = True) -> tuple[dict, str]:
        """(record, role) of a message by its handle, from the first mailbox
        in LOOKUP_ORDER that holds it, else from the other mailboxes of the
        scope. `detail["absent"]` of a not-found says that every mailbox of
        the scope was read and none holds it. Without it the message may
        exist: it is ambiguous, or a mailbox of the scope is not in Mail."""
        try:
            mid = message_id_of(message_handle_)
        except ValueError:
            raise NativeError("bad-request", "not a native message id") from None
        boxes = self._lookup_boxes()
        rec = self._one(boxes, mid, full=full)
        if rec is None and (others := self._other_boxes(boxes)):
            boxes, rec = others, self._one(others, mid, full=full)
        if rec is None:
            raise NativeError("not-found", "no mailbox in the scope holds that message", {"absent": True})
        role = next((b["role"] for b in boxes if b["account"] == rec.get("account")
                     and b["mailbox"] == rec.get("mailbox")), "")
        return rec, role

    def get_message_full(self, message_id: str) -> dict:
        if str(message_id).startswith("nd_"):
            return self._draft_message(message_id)
        rec, role = self._find(message_id)
        return self._message(rec, role, full=True)

    def _ids(self, box: dict, since: str | None = None) -> list[dict]:
        """What one mailbox holds, by Message-ID: one request, whatever its
        size. A part of it is no answer: what it leaves out would read as gone."""
        rows, more = self._ask("list-messages", {"account": box["account"], "mailbox": box["mailbox"],
                                              "since": since, "top": None, "detail": "ids"})
        if more:
            raise NativeError("protocol", "the helper listed only a part of a mailbox")
        return [r for r in rows if bare_message_id(r.get("message_id"))]

    def _held(self, box: dict) -> dict:
        """{Message-ID: its row} of one mailbox, kept for HELD_S. Messages
        that share an id are one row: flagged when one of them is, read when
        all are, with the date of the oldest. A failure is kept as long:
        ledger_sync asks once per row, and a mailbox that does not answer
        would cost each of them the whole wait."""
        key = (box["account"], box["mailbox"])
        until, held = self._held_by.get(key, (0.0, None))
        if held is None or time.monotonic() >= until:
            try:
                held = {}
                for r in self._ids(box):
                    had = held.setdefault(bare_message_id(r["message_id"]), dict(r))
                    had["read"] = had["read"] and r["read"]
                    had["flagged"] = had["flagged"] or r["flagged"]
                    had["date_received"] = min(had["date_received"] or "", r["date_received"] or "")
            except NativeError as e:
                held = e
            self._held_by[key] = (time.monotonic() + HELD_S, held)
        if isinstance(held, NativeError):
            raise held
        return held

    def _place(self, message_id: str) -> dict:
        """Where a message is, without a read of the message: the first
        mailbox in the order _find asks in. Two messages of one mailbox with
        one Message-ID are in that mailbox both (mail that came direct and
        through a list). Listings of different ages do not say that a message
        is gone: it can move after the first of them. So that answer comes from
        listings made in one pass, and serves for HELD_S."""
        try:
            mid = message_id_of(message_id)
        except ValueError:
            raise NativeError("bad-request", "not a native message id") from None
        while True:
            one_pass, start = not self._held_by, time.monotonic()
            for b in self._every_box():
                row = self._held(b).get(mid)
                if row:
                    return {"id": message_id, "isRead": bool(row.get("read")),
                            "parentFolderId": folder_id(b["account"], b["mailbox"], b["role"])}
            if one_pass:
                self._held_by["one pass",] = (start + HELD_S, {})
            if start < self._held_by.get(("one pass",), (0.0, {}))[0]:
                raise NativeError("not-found", "no mailbox in the scope holds that message", {"absent": True})
            self._held_by.clear()

    def get_folder(self, name: str) -> dict:
        """{"id"} of a folder, the `parentFolderId` of the mail in it: one id
        for a role, whichever account the mail is in."""
        try:
            b = self._boxes(name)[0]
        except NativeError:
            if not self.scope.accounts:
                raise
            raise _gmail().NotFound(f"the folder {name!r}") from None
        return {"id": folder_id(b["account"], b["mailbox"], b["role"])}

    def get_message_fields(self, message_id: str, fields, *, deadline: float | None = None) -> dict:
        """The named fields of one message. Where it is and whether it is read
        come from the listings of the mailboxes. The HTTPError with status 404
        says that every mailbox of the scope was read and none holds it. Mail
        keeps no lastModifiedDateTime. `deadline` is a time.monotonic() value."""
        fields = _gmail()._field_list(fields)
        listed = {"id", "parentFolderId", "isRead", "lastModifiedDateTime"}
        with _until(deadline):
            try:
                draft = str(message_id).startswith("nd_")
                m = (self._place if set(fields) <= listed and not draft else self.get_message_full)(message_id)
            except NativeError as e:
                if e.detail.get("absent"):
                    raise _gmail().NotFound("the message") from None
                raise
        return _gmail()._pick(m, fields)

    def find_rfc_message(self, rfc_id: str, top: int = 3, *, deadline: float | None = None) -> tuple:
        """(messages, more) for one Message-ID, in any mailbox of the scope.
        Two different messages with it are no match, and `more` says so."""
        try:
            handle = message_handle(rfc_id)
        except ValueError:
            return [], True
        with _until(deadline):
            try:
                rec, role = self._find(handle, full=False)
            except NativeError as e:
                if e.detail.get("absent") or e.detail.get("ambiguous"):
                    return [], bool(e.detail.get("ambiguous"))
                raise
        return [{**self._message(rec, role), "size": None}], False

    def _thread_in(self, conversation_id: str, boxes: list[dict], since: str | None) -> tuple[list, bool]:
        """(messages of one thread in `boxes`, oldest first and with bodies;
        whether one was left out). Mail has no conversation index: the helper
        finds the messages whose headers name the thread's root Message-ID,
        and this keeps those whose own root is that id."""
        try:
            root = root_of(conversation_id)
        except ValueError:
            raise NativeError("bad-request", "not a native conversation id") from None
        recs = [r for r in self._ask("find-thread", {"root": root, "since": since}, boxes)[0]
                if thread_root(r) == root]
        msgs = self._shaped(recs, boxes, full=True)
        return sorted(msgs, key=_sort_key), len(msgs) < len(recs)

    @time_limit()
    def _thread(self, conversation_id: str, boxes: list[dict], *, part: bool = False) -> tuple[list, bool]:
        """(the messages of one thread, one of each id; whether some are
        missing). The search window is read first, since all of a mailbox can
        take long. A thread whose root message is not in it can be older, so
        it is read again without a window. A thread that was not read whole
        raises; with `part` it gives what was read."""
        msgs, cut = self._thread_in(conversation_id, boxes, self._since(self.scope.search_days))
        if message_handle(root_of(conversation_id)) not in {m["id"] for m in msgs}:
            try:
                msgs, cut = self._thread_in(conversation_id, boxes, None)
            except NativeError as e:
                if not (part and msgs and e.code == "timeout"):
                    raise
                cut = True
        if cut and not part:
            raise NativeError("protocol", "a message of the thread has no usable Message-ID")
        return sorted(_dedupe(msgs), key=_sort_key), cut

    def get_conversation_messages(self, conversation_id: str, top: int = 50,
                                  include_drafts: bool = False, with_attachments: bool = False):
        """The newest `top` messages of one thread, oldest first, from the
        inbox, sent and archive (and drafts) mailboxes in scope. Each names
        its files, with or without `with_attachments`: that costs no request
        here. Returns (messages, truncated)."""
        msgs, cut = self._thread(conversation_id, self._lookup_boxes(), part=True)
        msgs = [m for m in msgs if include_drafts or not m["isDraft"]]
        top = max(1, int(top))
        return msgs[-top:], cut or len(msgs) > top

    def conversation_to_check(self, conversation_id: str, *, lane: str | None = None,
                              deadline: float | None = None) -> tuple[list, bool]:
        """A thread as the mail gate reads it before it hands over a file of
        it: (messages, truncated) of every mailbox of the scope, of any age,
        drafts and each message that shares an id included."""
        with _until(deadline):
            return self._thread_in(conversation_id, self._every_box(), None)

    def get_conversation_fields(self, conversation_id: str, fields, top: int = 25) -> list:
        """The named fields of a thread's newest messages, in any mailbox of
        the scope, the deleted mail too."""
        fields = _gmail()._field_list(fields)
        if set(fields) <= {"lastModifiedDateTime"}:
            return []       # Mail keeps none, so there is nothing to ask for
        msgs, _ = self._thread(conversation_id, self._every_box())
        return [_gmail()._pick(m, fields) for m in msgs[-max(1, int(top)):]]

    def list_conversation_messages(self, conversation_id: str, fields, top: int = 50) -> list:
        return self.get_conversation_fields(conversation_id, fields, top)

    def get_folder_conversation(self, folder: str, conversation_id: str, fields, top: int = 50) -> list:
        msgs, _ = self._thread(conversation_id, self._boxes(folder))
        return [_gmail()._pick(m, fields) for m in msgs[-max(1, int(top)):]]

    def conversation_latest_message(self, conversation_id: str) -> dict | None:
        msgs, _ = self.get_conversation_messages(conversation_id, top=100)
        if not msgs:
            return None
        m = msgs[-1]
        addr = lambda r: ((r or {}).get("emailAddress") or {}).get("address", "").lower()  # noqa: E731
        return {"from": addr(m.get("from")),
                "recipients": sorted({addr(r) for r in m["toRecipients"] + m["ccRecipients"]
                                      if addr(r)})}

    def list_folder_ids(self, folder: str, since: str, order_by: str = "receivedDateTime") -> list:
        """`id` and `conversationId` of every message since a time. A thread
        is named in the headers, so the messages are read, without their text."""
        return [_gmail()._pick(m, ("id", "conversationId"))
                for m in self._list(folder, since=since, preview=False)[0]]

    def get_list_mail(self, lists, days_back: int) -> list:
        """The inbox of the window: list_digest.match_list decides."""
        return self.get_messages("inbox", days_back=days_back)

    def get_sent_full(self, since: str) -> list:
        return self._list("sentitems", since=since, full=True)[0]

    def _each(self, found: list[tuple[list[dict], str, str]], *, flagged: bool = False) -> list:
        """The messages a listing named by (mailboxes, Message-ID, date of the
        oldest), with bodies. Messages that share an id are each read, and
        with `flagged` those of them that are. One that has left its mailbox
        since then is left out, and the log gets how many."""
        recs, left = [], 0
        for boxes, mid, oldest in found:
            try:
                got = [self._one(boxes, mid, full=True)]
            except NativeError as e:
                if not e.detail.get("ambiguous"):
                    raise
                since, copies = None, {}
                if start := _graph_time(oldest):
                    since = _iso_utc(datetime.fromisoformat(start.replace("Z", "+00:00")) - timedelta(seconds=1))
                for r in self._ask("find-thread", {"root": mid, "since": since}, boxes)[0]:
                    if bare_message_id(r.get("message_id")) == mid and (r.get("flagged") or not flagged):
                        copies.setdefault((r.get("sender"), r.get("date_sent"), r.get("subject")), r)
                got = list(copies.values())
            recs += [r for r in got if r]
            left += not any(got)
        if left:
            print(f"native mail: {left} listed message(s) left out, no longer there", file=sys.stderr)
        return self._shaped(recs, [b for boxes, _, _ in found for b in boxes], full=True)

    @time_limit()
    def get_sent_page(self, since: str, fields, top: int, cursor=None) -> tuple:
        """(messages oldest first, next cursor or None). The first page lists
        the Sent mailboxes by id; each page reads its own messages."""
        if not cursor or self._sent_page is None:
            rows = [(_graph_time(r.get("date_received")), i, b, bare_message_id(r["message_id"]))
                    for b in self._boxes("sentitems") for i, r in enumerate(self._ids(b, since))]
            page: dict[tuple, tuple] = {}
            for when, _, b, mid in sorted(rows, key=lambda r: r[:2]):
                page.setdefault((b["account"], b["mailbox"], mid), ([b], mid, when))
            self._sent_page = list(page.values())
        at, top = int(cursor or 0), max(1, int(top))
        msgs = self._each(self._sent_page[at:at + top])
        more = at + top < len(self._sent_page)
        return [_gmail()._pick(m, fields) for m in msgs], str(at + top) if more else None

    @time_limit()
    def get_flagged(self) -> list:
        """The flagged messages of every mailbox in the scope, newest first."""
        found: dict[str, tuple[list[dict], str, str]] = {}
        for b in self._every_box():
            for mid, row in self._held(b).items():
                if row["flagged"]:
                    when = row["date_received"] or ""
                    boxes, _, oldest = found.get(mid, ([], mid, when))
                    found[mid] = (boxes + [b], mid, min(oldest, when))
        msgs = self._each(list(found.values()), flagged=True)
        msgs.sort(key=_sort_key, reverse=True)
        return msgs

    def get_attachments(self, message_id: str) -> list:
        """What files a message has, without what is in them."""
        return attachment_rows(self._find(message_id, full=False)[0])

    get_attachment_list = get_attachments

    def download_attachment(self, message_id: str, attachment_id: str) -> bytes:
        raise NativeError("unsupported", "This file can be opened in Mail on your Mac. "
                          f"{_product()} cannot copy it from there yet.")

    # what Mail has no part for

    def get_inbox_index(self) -> dict:
        """Refused: Mail gives no thread with a bulk listing, and ledger_sync
        needs one. It asks row by row, which costs one listing per mailbox
        (_held)."""
        raise NativeError("unsupported", "Mail has no list of the inbox by thread")

    def get_todo_lists(self) -> list:
        return []

    def get_graph_teams_chats(self, days_back: int = 1) -> None:
        return None

    def throttled_calls(self) -> int:
        return 0

    def failure_line(self, exc) -> str | None:
        return mail_not_read_line(exc)

    def set_categories(self, message_id: str, categories) -> dict:
        raise MacMailReadOnly()

    def ensure_folder(self, name: str) -> str:
        raise MacMailReadOnly()

    def move_message(self, message_id: str, destination: str) -> dict:
        raise MacMailReadOnly()

    # drafts

    def _account_for(self, rec: dict | None) -> MailAccount:
        if rec:
            for a in self.scope.accounts:
                if a.name == rec.get("account"):
                    return a
        if not self.scope.accounts:
            raise NativeError("out-of-scope", "no Mail account has been chosen yet")
        return self.scope.accounts[0]

    def _save_to_mail(self, entry: dict) -> str:
        acct = self.scope.account(entry["account"])
        res = self.helper.call("save-draft", {
            "account": acct.name, "drafts_mailbox": acct.mailboxes["drafts"],
            "sender": entry["sender"], "to": entry["to"], "cc": entry["cc"],
            "subject": entry["subject"], "body": entry["body"],
            "reply_to": entry.get("reply_to"), "reply_all": entry.get("reply_all", True),
            "attachments": entry.get("attachments") or []})
        mid = bare_message_id(res.get("message_id"))
        if not mid:
            raise NativeError("internal", "Mail saved the draft but the helper found no Message-ID")
        return mid

    def _remove_from_mail(self, entry: dict) -> None:
        acct = self.scope.account(entry["account"])
        if entry.get("mail_message_id"):
            self.helper.call("delete-draft", {
                "account": acct.name, "drafts_mailbox": acct.mailboxes["drafts"],
                "message_id": entry["mail_message_id"]})

    def _clean_up_in_mail(self, entry: dict) -> list[str]:
        """Remove the Mail draft that an edit or a send, already done, leaves
        behind. A failure does not undo that; it is a warning."""
        try:
            self._remove_from_mail(entry)
        except NativeError as e:
            return [f"The old copy may still be in the Drafts of the Mail account "
                    f"{entry['account']!r}; delete it there ({e})."]
        return []

    def _draft_message(self, handle: str) -> dict:
        entry = self.drafts.get(handle)
        if entry is None:
            raise NativeError("not-found", "no EA draft has that id", {"absent": True})
        return {
            "id": handle, "isDraft": True, "subject": entry["subject"],
            "from": _addr("", entry["sender"]),
            "toRecipients": _recipients(entry["to"]), "ccRecipients": _recipients(entry["cc"]),
            "body": {"contentType": "Text", "content": entry["body"]},
            "conversationId": entry.get("conversation_id", ""),
            "internetMessageId": f"<{entry.get('mail_message_id', '')}>",
            "hasAttachments": bool(entry.get("attachments")),
            "parentFolderId": "drafts",
        }

    @time_limit()
    def create_draft(self, to: list[str], subject: str, body: str, cc: list[str] | None = None,
                     reply_to_id: str | None = None, content_type: str = "Text",
                     reply_all: bool = True, conversation_id: str | None = None) -> dict:
        """A new draft in Mail's Drafts mailbox of the account it belongs to
        (a reply: the account that holds the original). Returns the draft as
        graph_client does, with the EA's own handle as its id."""
        if content_type != "Text":
            raise NativeError("unsupported", "Mail scripting writes plain-text bodies only")
        if not str(body or "").strip():
            raise NativeError("bad-request", "a draft needs a body")
        orig, reply_to = None, None
        if reply_to_id:
            try:
                orig, role = self._find(reply_to_id, full=False)
            except NativeError as e:
                if not e.detail.get("absent") or not conversation_id:
                    raise
                latest, _ = self.get_conversation_messages(conversation_id)
                if not latest:
                    raise
                orig, role = self._find(latest[-1]["id"], full=False)
            reply_to = {"account": orig["account"], "mailbox": orig["mailbox"],
                        "message_id": bare_message_id(orig["message_id"])}
        acct = self._account_for(orig)
        own = {a.lower() for a in acct.addresses} | self.scope.addresses()
        if orig is not None and not to:
            _, sender = parseaddr(orig.get("sender") or "")
            people = [sender] + ([r.get("address", "") for r in (orig.get("to") or []) + (orig.get("cc") or [])]
                                 if reply_all else [])
            to = _unique([p for p in people if p and p.lower() not in own][:1])
            cc = cc if cc is not None else _unique(
                [p for p in people[1:] if p and p.lower() not in own and p not in to])
            subj = orig.get("subject") or ""
            subject = subj if re.match(r"(?i)^re:", subj) else f"Re: {subj}"
        if not to:
            raise NativeError("bad-request", "a draft needs a recipient")
        entry = {
            "account": acct.name, "sender": acct.addresses[0],
            "to": [{"name": "", "address": a} for a in _unique(to)],
            "cc": [{"name": "", "address": a} for a in _unique(cc or [])],
            "subject": subject or "", "body": body, "reply_to": reply_to,
            "reply_all": bool(reply_all), "attachments": [],
            "conversation_id": conversation_handle(thread_root(orig)) if orig else "",
            "created": _iso_utc(self._now()),
        }
        entry["mail_message_id"] = self._save_to_mail(entry)
        if not entry["conversation_id"]:
            entry["conversation_id"] = conversation_handle(entry["mail_message_id"])
        handle = new_draft_handle()
        self.drafts.put(handle, entry)
        return self._draft_message(handle)

    def create_reply(self, message_id: str, body: str, *, reply_all: bool = True,
                     conversation_id: str | None = None, to=None, cc=None) -> dict:
        return self.create_draft(to or [], "", body, cc=cc, reply_to_id=message_id,
                                 reply_all=reply_all, conversation_id=conversation_id)

    @time_limit()
    def _replace(self, handle: str, **changes) -> dict:
        entry = self.drafts.get(handle)
        if entry is None:
            raise NativeError("not-found", "no EA draft has that id")
        old = dict(entry)
        entry.update(changes)
        entry["mail_message_id"] = self._save_to_mail(entry)
        entry["updated"] = _iso_utc(self._now())
        self.drafts.put(handle, entry)
        return {**self._draft_message(handle), "warnings": self._clean_up_in_mail(old)}

    def update_draft(self, message_id: str, body: str, content_type: str = "Text") -> dict:
        """The draft's body replaced. Mail keeps no editable draft, so this
        saves a new Mail draft and deletes the old; the handle stays."""
        if content_type != "Text":
            raise NativeError("unsupported", "Mail scripting writes plain-text bodies only")
        if not str(body or "").strip():
            raise NativeError("bad-request", "a draft needs a body")
        return self._replace(message_id, body=body)

    def set_draft_recipients(self, message_id: str, to=None, cc=None) -> dict:
        changes = {}
        if to is not None:
            changes["to"] = [{"name": "", "address": a.strip()} for a in to if a.strip()]
        if cc is not None:
            changes["cc"] = [{"name": "", "address": a.strip()} for a in cc if a.strip()]
        return self._replace(message_id, **changes) if changes else {}

    def delete_draft(self, message_id: str) -> None:
        entry = self.drafts.get(message_id)
        if entry is None:
            raise NativeError("not-found", "no EA draft has that id")
        self._remove_from_mail(entry)
        self.drafts.delete(message_id)

    def draft_fingerprint(self, message_id: str) -> str:
        import draft_fingerprint
        entry = self.drafts.get(message_id)
        if entry is None:
            raise NativeError("not-found", "no EA draft has that id")
        return draft_fingerprint.fingerprint(draft_parts(entry))

    def _mail_copy(self, entry: dict) -> dict | None:
        acct = self.scope.account(entry["account"])
        return self._one([{"account": acct.name, "mailbox": acct.mailboxes["drafts"]}],
                         entry["mail_message_id"], full=True)

    @staticmethod
    def _matches(entry: dict, rec: dict) -> bool:
        """Does Mail's copy of a draft still say what the registry says? The
        owner may edit the draft in Mail after the card went up. A reply's
        copy carries Mail's quote after the EA's text, so the text is a
        prefix there."""
        addrs = lambda rows: sorted(r.get("address", "").lower() for r in rows or [])  # noqa: E731
        return (addrs(rec.get("to")) == addrs(entry["to"])
                and addrs(rec.get("cc")) == addrs(entry["cc"])
                and (rec.get("subject") or "") == entry["subject"]
                and _norm_text(rec.get("content")).startswith(_norm_text(entry["body"])))

    @time_limit()
    def send_draft(self, message_id: str, confirm_token: str | None = None,
                   fingerprint: str | None = None) -> dict:
        """Send an EA draft: GATED. The checks are graph_client.send_draft's:
        a fingerprint, a valid one-time token bound to this draft and that
        fingerprint, the content unchanged since the approval, all under
        the draft's lock. Mail's copy is read again too; an edit made in
        Mail is a change, and the owner reviews it on a new card."""
        if not fingerprint:
            return {"status": "blocked",
                    "error": "Send requires the fingerprint of the content the owner approved."}
        if self._is_resident():
            return {"status": "blocked", "error": "The resident cannot send mail."}
        if not self._approve(confirm_token, "send", message_id, fingerprint):
            return {"status": "blocked",
                    "error": "Missing or invalid confirmation token. Send requires approval."}
        with self._lock(message_id):
            entry = self.drafts.get(message_id)
            if entry is None:
                return {"status": "error", "error": "No EA draft has that id."}
            current = self.draft_fingerprint(message_id)
            if current != fingerprint:
                return {"status": "changed", "fingerprint": current,
                        "error": "The draft changed after it was approved. Nothing was sent."}
            rec = self._mail_copy(entry)
            if rec is None:
                return {"status": "error",
                        "error": "The draft is no longer in Mail's Drafts. Nothing was sent."}
            if not self._matches(entry, rec):
                return {"status": "changed", "fingerprint": current,
                        "error": "The draft was edited in Mail after it was approved. Nothing was "
                                 "sent; the owner reviews the new content on a new card."}
            acct = self.scope.account(entry["account"])
            try:
                res = self.helper.call("send-message", {
                    "account": acct.name, "sender": entry["sender"], "to": entry["to"],
                    "cc": entry["cc"], "subject": entry["subject"], "body": entry["body"],
                    "reply_to": entry.get("reply_to"), "reply_all": entry.get("reply_all", True),
                    "attachments": entry.get("attachments") or []},
                    approval=_Approval("send-message"))
            except NativeError as e:
                if not e.detail.get("no_answer"):
                    raise
                return {"status": "unsure",
                        "error": f"The send began and no answer says that it went: {e}"}
            if not res.get("sent"):
                return {"status": "error", "error": "Mail did not accept the message."}
            # The scheduled readers' shared Sent Items listing predates the
            # send (mail_snapshot).
            try:
                import mail_snapshot
                mail_snapshot.sent_quietly()
            except Exception:
                pass
            self.drafts.delete(message_id)
            return {"status": "sent", "warnings": self._clean_up_in_mail(entry)}

    # inbox state

    @time_limit()
    def archive_message(self, message_id: str) -> dict:
        """Move a message from an inbox to its account's archive mailbox."""
        rec, role = self._find(message_id, full=False)
        if role != "inbox":
            raise NativeError("bad-request", "only a message in an inbox is archived")
        acct = self.scope.account(rec["account"])
        self.helper.call("move-message", {
            "account": acct.name, "mailbox": rec["mailbox"],
            "message_id": bare_message_id(rec["message_id"]),
            "to_mailbox": acct.mailboxes["archive"]})
        # The message keeps its id through the move. ledger_sync tells this
        # archive from the user's own by the record, and the scheduled
        # readers' shared listing predates it (ea_moves.record retires it).
        try:
            try:
                import ea_moves
            except ModuleNotFoundError:
                from preprocessor import ea_moves
            ea_moves.record(message_id, message_id, "archive",
                            conversation_handle(thread_root(rec)))
        except Exception:
            pass
        self._held_by.clear()
        return {"id": message_id, "parentFolderId": "archive"}


def _gmail():
    """gmail_backend, for the parts of the seam that are not Gmail's own: the
    404 of a message that is gone and the choice of fields."""
    import gmail_backend
    return gmail_backend


def _until(deadline: float | None):
    """A time_limit that ends at a time.monotonic() value too."""
    return time_limit() if deadline is None else time_limit(min(MAIL_TIMEOUT_S, deadline - time.monotonic()))


def _unique(items) -> list:
    seen, out = set(), []
    for i in items or []:
        k = str(i).strip().lower()
        if k and k not in seen:
            seen.add(k)
            out.append(str(i).strip())
    return out


def _dedupe(msgs: list) -> list:
    """One copy per message id. The owner's own sent copy wins: only his
    mailbox puts one there, and mail he sends to himself is in the inbox too.
    Then the copy whose role comes first in LOOKUP_ORDER (a Gmail message
    shows in INBOX and in All Mail)."""
    def rank(m):
        role = m["mailbox"]["role"]
        return not m.get("sent_copy"), LOOKUP_ORDER.index(role) if role in LOOKUP_ORDER else 9
    best: dict[str, dict] = {}
    for m in msgs:
        cur = best.get(m["id"])
        if cur is None or rank(m) < rank(cur):
            best[m["id"]] = m
    return list(best.values())


# ── calendar ─────────────────────────────────────────────────────────

# The name the solver knows the EA-Managed calendar by. Only the calendar the
# scope names as `ea_managed` carries it: a title is anyone's text.
MANAGED_SOURCE = "ea-managed"


def _instant(ev: dict, key: str) -> datetime:
    """An event's start or end. An event with no readable time is a fault of
    the read, never an event to leave out: the time it takes would look
    free."""
    try:
        when = datetime.fromisoformat(str(ev.get(key) or "").replace("Z", "+00:00"))
    except ValueError:
        when = None
    if when is None or when.tzinfo is None:
        raise NativeError("protocol", f"the helper gave an event with no readable {key}")
    return when


def _all_day_dates(ev: dict) -> tuple:
    """(first date, the date after the last) of an all-day event. The app
    writes its first midnight and either the last second of its last day or
    the midnight after it, in the offset of the zone the app started in, so
    each is read as the date of the nearest midnight."""
    first, after = ((_instant(ev, k) + timedelta(hours=12)).date() for k in ("start", "end"))
    return first, max(after, first + timedelta(days=1))


def _source_calendar(calendar_id: str, title: str, scope: NativeScope) -> str:
    if calendar_id and calendar_id == scope.ea_managed:
        return MANAGED_SOURCE
    return f"{title} (Mac)" if title.strip().lower() == MANAGED_SOURCE else title


def graph_event(ev: dict, scope: NativeScope) -> dict:
    """A helper event as the calendarView fields graph_client selects. A
    timed event's times are UTC with Graph's seven fractional digits; an
    all-day event's are midnights of its local dates, the end exclusive,
    as Graph gives them."""
    if ev.get("all_day"):
        times = [f"{d.isoformat()}T00:00:00.0000000" for d in _all_day_dates(ev)]
    else:
        times = [_iso_utc(_instant(ev, k)).rstrip("Z") + ".0000000" for k in ("start", "end")]
    start, end = ({"dateTime": t, "timeZone": "UTC"} for t in times)
    org = ev.get("organizer") or {}
    attendees = []
    me = None
    for a in ev.get("attendees") or []:
        if a.get("is_current_user"):
            me = a
        if a.get("type") in ("room", "resource"):
            kind = "resource"
        else:
            kind = "optional" if a.get("role") == "optional" else "required"
        attendees.append({**_addr(a.get("name", ""), a.get("email", "")), "type": kind,
                          "status": {"response": RESPONSE.get(a.get("status", "unknown"), "none")}})
    is_organizer = bool(org.get("is_current_user")) or not org
    hold = HOLD_MARKER in str(ev.get("notes") or "")
    recurring = bool(ev.get("recurring"))
    cid = ev.get("calendar_id", "")
    cal = scope.calendars.get(cid, {})
    show = SHOW_AS.get(ev.get("availability", "busy"), "busy")
    if show == "busy" and "tentative" in (ev.get("status"), (me or {}).get("status")):
        show = "tentative"
    # Calendar goes on showing a declined meeting as busy. The solver reads
    # blocks_availability, the free/busy view reads showAs.
    answer = RESPONSE.get((me or {}).get("status", "unknown"), "none")
    declined = answer == "declined"
    if declined:
        show = "free"
    return {
        "id": event_handle(ev.get("id", ""), ev.get("occurrence", "") if recurring else ""),
        "subject": ev.get("title") or "",
        "start": start, "end": end,
        "isAllDay": bool(ev.get("all_day")),
        "showAs": show,
        "attendees": attendees,
        "organizer": _addr(org.get("name", ""), org.get("email", "")) if org else _addr("", ""),
        "isOrganizer": is_organizer,
        "responseStatus": {"response": "organizer" if is_organizer and answer in ("none", "accepted")
                           else answer},
        "location": {"displayName": ev.get("location") or ""},
        "categories": [EA_HOLD_CATEGORY] if hold else [],
        "type": "occurrence" if recurring else "singleInstance",
        "seriesMasterId": event_handle(ev.get("id", "")) if recurring else None,
        "isCancelled": ev.get("status") == "canceled",
        "bodyPreview": " ".join(str(ev.get("notes") or "").split())[:255],
        "source_calendar": _source_calendar(cid, cal.get("title") or ev.get("calendar_title", ""),
                                            scope),
        "source_type": "macos",
        "calendar_id": cid,
        "blocks_availability": cal.get("blocking", True) and not declined,
    }


# What a person reads when the Mac's calendars were not read, by the helper's
# error code: what is wrong, and what to do about it.
_NOT_READ = {
    "permission-denied": ("The Mac does not let {product} read your calendars. On the Mac, open System "
                          "Settings, Privacy & Security, Calendars, and give {product} full access."),
    "not-determined": ("{product} still needs your permission to read the calendars on your Mac. "
                       "On the Mac, answer its question about Calendar, or give it full access in "
                       "System Settings, Privacy & Security, Calendars."),
    "timeout": ("The {product} app on your Mac did not answer in time. Check that the Mac is awake "
                "and that you are logged in."),
}
_NOT_READ_ELSE = "{product} could not read the calendars on your Mac ({why})."
_MAIL_NOT_READ = {
    "permission-denied": ("The Mac does not let {product} read your mail. On the Mac, open System "
                          "Settings, Privacy & Security, Automation, and turn on Mail under {product}."),
    "not-determined": ("{product} still needs your permission to read the mail on your Mac. On the Mac, "
                       "open Mail, then answer the question about {product} and Mail."),
    "mail-not-running": "Mail is not open on your Mac. Open it and leave it open.",
    "timeout": ("Mail on your Mac did not answer in time. Check that the Mac is awake, that you are "
                "logged in and that Mail is open."),
    "out-of-scope": "{product} was not told to read that mail on your Mac ({why}).",
}
_MAIL_NOT_READ_ELSE = "{product} could not read the mail on your Mac ({why})."
NO_WRITES = ("{product} can read the calendars on your Mac but cannot add, move or delete events "
             "there. Make the change in the Calendar app.")
NO_MAIL_WRITES = ("{product} can read the mail on your Mac but cannot write, send or move mail there yet. "
                  "Do it in Mail.")


def _product() -> str:
    try:
        import brand
    except ModuleNotFoundError:
        from preprocessor import brand
    return brand.product()


def not_read_line(exc) -> str | None:
    """One plain sentence or two for a NativeError of a calendar read, else
    None. It ends with what the failure means: the times are not known, so
    none is free."""
    return _line(exc, _NOT_READ, _NOT_READ_ELSE, "Your calendar was not read, so no time can be called free.")


def mail_not_read_line(exc) -> str | None:
    """not_read_line for a read of the mail: what was not read says nothing.
    A thing Mail has no part for ("unsupported") says so in its own words."""
    if isinstance(exc, NativeError) and exc.code == "unsupported":
        return str(exc).split(": ", 1)[-1]
    return _line(exc, _MAIL_NOT_READ, _MAIL_NOT_READ_ELSE,
                 "Your mail was not read, so nothing is known to be missing or answered.")


def _line(exc, lines: dict, other: str, means: str) -> str | None:
    if not isinstance(exc, NativeError):
        return None
    why = str(exc).split(": ", 1)[-1][:200]
    return f"{lines.get(exc.code, other).format(product=_product(), why=why)} {means}"


def no_writes_line() -> str:
    """The refusal of every change to a calendar on this Mac."""
    return NO_WRITES.format(product=_product())


def no_mail_writes_line() -> str:
    """The refusal of every mail verb that does more than read, on a Mac."""
    return NO_MAIL_WRITES.format(product=_product())


class NativeCalendarClient(_Scoped):
    """EventKit through the helper, in graph_client's shapes. EventKit
    reads attendees but cannot add them, and reads no one else's free/busy;
    those calls answer "unsupported" rather than doing less than asked.

    `scope` is a NativeScope or a function that loads one at the first read.
    A calendar that cannot be read raises a NativeError and never reads as
    empty: no scope file, no calendar in it, a calendar that is no longer on
    the Mac, a permission that is not given, no answer in time."""

    _what = "calendar"

    # get_schedule_detail answers only for the calendars on this Mac; the
    # solver asks the availability provider for other people.
    reads_other_people = False

    def __init__(self, helper: NativeHelper, scope, *, approve=None, now=None):
        self.helper = helper
        self._scope = scope
        self._approve = approve or _default_approve
        self._now = now or (lambda: datetime.now(timezone.utc))

    def can_read(self, email: str) -> bool:
        """True for an address whose calendar is on this Mac: the owner's
        own, or a colleague's shared calendar the scope maps to it."""
        key = str(email or "").lower()
        try:
            return key in self.scope.addresses() or key in self.scope.shared
        except NativeError:
            return False

    def _on_mac(self) -> set:
        return {c.get("id") for c in self.helper.call("list-calendars").get("calendars") or []}

    def _events(self, start: datetime, end: datetime, calendars, on_mac: set | None = None) -> list:
        """The events of `calendars` in the window, the cancelled ones left
        out. Each calendar must be on the Mac (`on_mac`, asked for when not
        given): the app reads the ones it finds and says nothing of the
        others."""
        wanted = list(calendars)
        if not wanted:
            raise NativeError("out-of-scope", "no calendar has been chosen yet")
        on_mac = self._on_mac() if on_mac is None else on_mac
        gone = [c for c in wanted if c not in on_mac]
        if gone:
            raise NativeError("not-found", f"{len(gone)} of the {len(wanted)} chosen calendars "
                              "cannot be found there any more")
        res = self.helper.call("list-events", {"calendars": wanted,
                                               "start": _iso_utc(start), "end": _iso_utc(end)})
        if not isinstance(res.get("events"), list):
            raise NativeError("protocol", "the helper gave no list of events")
        return [e for e in res["events"] if e.get("calendar_id") in wanted
                and e.get("status") != "canceled"]

    @time_limit()
    def get_calendar_view(self, start: datetime | None = None, end: datetime | None = None,
                          days_ahead: int = 14) -> list:
        start = start or self._now()
        end = end or start + timedelta(days=days_ahead)
        # A colleague's shared calendar answers free/busy for that colleague
        # only; it is never the owner's time. The EA-Managed calendar holds
        # the EA's rules and mirrors, no meetings: ea_managed_events.
        own = [c for c in self.scope.calendars
               if c not in self.scope.shared.values() and c != self.scope.ea_managed]
        evs = [graph_event(e, self.scope) for e in self._events(start, end, own)]
        evs.sort(key=lambda e: e["start"]["dateTime"])
        return evs

    def get_working_hours(self) -> dict:
        """{}: EventKit keeps none. Working hours are the `wh` events of the
        EA-Managed calendar, on every backend."""
        return {}

    @time_limit()
    def ea_managed_events(self, start: datetime, end: datetime) -> list | None:
        """The events of the calendar the scope names as `ea_managed` (the
        working hours and the other rules the solver reads), or None when it
        names none."""
        if not self.scope.ea_managed:
            return None
        return [graph_event(e, self.scope) for e in self._events(start, end, [self.scope.ea_managed])]

    def failure_line(self, exc) -> str | None:
        return not_read_line(exc)

    def is_ea_hold(self, event: dict) -> tuple:
        """As graph_client.is_ea_hold: (True, "") for a hold the EA made."""
        if EA_HOLD_CATEGORY not in (event.get("categories") or []):
            return False, f"not tagged '{EA_HOLD_CATEGORY}'"
        if event.get("attendees"):
            return False, f"has {len(event['attendees'])} attendee(s)"
        if event.get("isOrganizer") is not True:
            return False, "the user is not the organiser"
        if event.get("showAs") not in ("tentative", "busy"):
            return False, f"shown as {event.get('showAs')}"
        return True, ""

    def get_event(self, event_id: str) -> dict:
        try:
            eid, occ = event_of(event_id)
        except ValueError:
            raise NativeError("bad-request", "not a native event id") from None
        ev = self.helper.call("get-event", {"id": eid, "occurrence": occ}).get("event") or {}
        if ev.get("calendar_id") not in self.scope.calendars:
            raise NativeError("out-of-scope", "that event is on a calendar outside the EA's scope")
        return graph_event(ev, self.scope)

    def _view(self, events: list, start: datetime, end: datetime, interval: int) -> str:
        slots = max(0, int((end - start).total_seconds() // (interval * 60)))
        view = ["0"] * slots
        for ev in events:
            show = graph_event(ev, self.scope)["showAs"]
            # An all-day event takes the day when it is marked so; a birthday
            # is on a calendar that keeps no such mark.
            if ev.get("all_day") and ev.get("availability") not in ("busy", "tentative", "unavailable"):
                continue
            ch = VIEW_CHAR.get(show, "2")
            s, t = _instant(ev, "start"), _instant(ev, "end")
            for i in range(slots):
                a = start + timedelta(minutes=interval * i)
                b = a + timedelta(minutes=interval)
                if a < t and b > s and ch > view[i]:
                    view[i] = ch
        return "".join(view)

    @time_limit()
    def get_schedule_detail(self, emails: list[str], start: datetime, end: datetime,
                            interval_minutes: int = 15) -> dict:
        """getSchedule's answer, {email: {"view", "error"}}. The owner's own
        addresses read the blocking calendars in scope; an address the scope
        maps to a calendar shared with the owner reads that calendar; any
        other address has no view, and the error says why."""
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        if end.tzinfo is None:
            end = end.replace(tzinfo=timezone.utc)
        own = self.scope.addresses()
        blocking = [c for c, v in self.scope.calendars.items() if v.get("blocking", True)
                    and c not in self.scope.shared.values() and c != self.scope.ea_managed]
        out, on_mac = {}, None
        for email in emails:
            key = email.lower()
            if key in own:
                cals = blocking
            elif key in self.scope.shared:
                cals = [self.scope.shared[key]]
            else:
                out[email] = {"view": "", "error": (
                    "free/busy of other people is not available on the macos backend: "
                    "EventKit reads only the calendars on this Mac")}
                continue
            try:
                on_mac = self._on_mac() if on_mac is None else on_mac
                events = self._events(start, end, cals, on_mac)
                out[email] = {"view": self._view(events, start, end, interval_minutes), "error": ""}
            except NativeError as e:
                out[email] = {"view": "", "error": not_read_line(e)}
        return out

    def get_schedule(self, emails, start, end, interval_minutes: int = 15) -> dict:
        return {k: v["view"] for k, v in
                self.get_schedule_detail(emails, start, end, interval_minutes).items()}

    def _writable(self, calendar_id: str) -> str:
        cid = calendar_id or self.scope.default_calendar
        cal = self.scope.calendars.get(cid)
        if not cal:
            raise NativeError("out-of-scope", "that calendar is not in the EA's scope")
        if not cal.get("write"):
            raise NativeError("permission-denied", "the scope does not let the EA write that calendar")
        return cid

    def create_event(self, subject: str, start: datetime, end: datetime,
                     attendees: list[str] | None = None, body: str = "", location: str = "",
                     is_online: bool = False, confirm_token: str | None = None,
                     recurrence: dict | None = None, hold: bool = False,
                     optional_attendees: list[str] | None = None,
                     calendar_id: str | None = None) -> dict:
        """A calendar event: GATED, as on Graph, except an attendee-less
        event on the EA-Managed calendar (the mediator's carve-out). What
        EventKit cannot do is refused before any token is spent."""
        if attendees or optional_attendees:
            return {"status": "unsupported", "error": (
                "EventKit cannot add attendees, so the macos backend sends no invitations. "
                "Create the invitation in Calendar or Outlook.")}
        if recurrence:
            return {"status": "unsupported",
                    "error": "a recurring series is not built on the macos backend yet"}
        try:
            cid = self._writable(calendar_id or "")
        except NativeError as e:
            return {"status": "blocked", "error": str(e)}
        carve_out = bool(self.scope.ea_managed) and cid == self.scope.ea_managed
        if not carve_out and not self._approve(confirm_token, "event", subject):
            return {"status": "blocked", "error": (
                "Missing or invalid confirmation token. Calendar event creation requires approval.")}
        notes = body or ""
        if is_online:
            notes = _with_video_link(notes)
        if hold:
            notes = f"{HOLD_MARKER}\n{notes}".strip()
        ev = self.helper.call("create-event", {
            "calendar_id": cid, "title": subject, "start": _iso_utc(start), "end": _iso_utc(end),
            "all_day": False, "location": location, "notes": notes,
            "availability": "tentative" if hold else "busy"},
            approval=_Approval("create-event")).get("event") or {}
        return graph_event(ev, self.scope)

    @time_limit()
    def clear_hold(self, event_id: str) -> dict:
        """Delete one EA hold: tagged, shown as tentative, no attendees, the
        owner's own. Anything else is refused, as graph_client.clear_hold
        refuses it."""
        hold, reason = self.is_ea_hold(self.get_event(event_id))
        if not hold:
            return {"status": "refused", "error": f"not an EA hold: {reason}"}
        eid, occ = event_of(event_id)
        self.helper.call("delete-event", {"id": eid, "occurrence": occ, "span": "this"},
                         approval=_Approval("delete-event"))
        return {"status": "deleted", "id": event_id}


def _with_video_link(notes: str) -> str:
    try:
        import institution
        block = institution.video_join_block() if institution.video_link() else ""
    except Exception:
        block = ""
    return f"{notes}\n\n{block}\n".strip() if block else notes


# ── contacts ─────────────────────────────────────────────────────────

def resolve_contact(helper: NativeHelper, scope: NativeScope, name: str, top: int = 3) -> list:
    """{"name", "email"} rows for a name, from the Contacts framework (the
    native stand-in for graph_actions resolve-contact's People API)."""
    if not scope.contacts:
        raise NativeError("out-of-scope", "Contacts is not in the EA's scope")
    res = helper.call("find-contacts", {"name": name, "top": top})
    rows = []
    for c in res.get("contacts") or []:
        for email in c.get("emails") or []:
            rows.append({"name": c.get("name", ""), "email": email})
            break
    return rows[:top]


# ── the fake helper ──────────────────────────────────────────────────

class FakeNativeHelper:
    """An in-memory helper that speaks the protocol: a transport for the
    tests. It keeps Mail accounts with mailboxes of message records,
    calendars with events, contacts and the three permissions, and answers
    each request the way deploy/macos/tacitus-native/app does, refusals
    included. With `read_only` it refuses the verbs the app refuses; without,
    it also plays the changes and sends the app does not have. `calls` lists
    every verb it was asked.

    `failing[(account, mailbox)] = code` makes each read of that mailbox's
    messages fail, and `delays[(account, mailbox)] = seconds` makes it slow.
    `sleep` spends that time, so a test can put a clock of its own there; a
    read that outlasts what the app gives mail.js is a timeout."""

    # mailLimit, mailSearchLimit, mailSearches and answerMargin of
    # app/Mail.swift; tests/test_native_helper_app.py holds them equal.
    LIMIT_S = 90.0
    SEARCH_LIMIT_S = 105.0
    SEARCHES = frozenset({"search-messages", "find-thread"})
    MARGIN_S = 3.0

    def __init__(self, read_only: bool = False):
        self.read_only = read_only
        self.permissions = {"calendar": "authorized", "contacts": "authorized", "mail": "authorized"}
        self.mail_running = True
        self.accounts: dict[str, dict] = {}
        self.calendars: dict[str, dict] = {}
        self.events: dict[str, dict] = {}
        self.contacts: list[dict] = []
        self.sent: list[dict] = []
        self.calls: list[str] = []
        self.failing: dict[tuple[str, str], str] = {}
        self.delays: dict[tuple[str, str], float] = {}
        self.sleep = time.sleep
        self._left = self.LIMIT_S
        self._n = 0

    # fixtures

    def add_account(self, name, addresses, mailboxes, kind="exchange"):
        self.accounts[name] = {"addresses": list(addresses), "kind": kind,
                               "mailboxes": {m: [] for m in mailboxes}}

    def add_message(self, account, mailbox, message_id, subject, sender, to=(), cc=(),
                    date="2026-10-01T09:00:00Z", content="", in_reply_to="", references="",
                    read=False, flagged=False):
        rec = {"account": account, "mailbox": mailbox, "local_id": self._next(),
               "message_id": bare_message_id(message_id), "subject": subject, "sender": sender,
               "to": [{"name": "", "address": a} for a in to],
               "cc": [{"name": "", "address": a} for a in cc],
               "date_received": date, "date_sent": date, "read": read, "flagged": flagged,
               "headers": {"in-reply-to": in_reply_to, "references": references},
               "content": content, "attachments": []}
        self.accounts[account]["mailboxes"][mailbox].append(rec)
        return rec

    def add_calendar(self, cid, title, writable=True, source_type="exchange"):
        self.calendars[cid] = {"id": cid, "title": title, "source": title,
                               "source_type": source_type, "writable": writable}

    def add_event(self, cid, title, start, end, **kw):
        eid = kw.pop("id", None) or f"EV-{self._next()}"
        ev = {"id": eid, "external_id": eid, "calendar_id": cid,
              "calendar_title": self.calendars[cid]["title"],
              "source_type": self.calendars[cid]["source_type"], "title": title,
              "start": start, "end": end, "all_day": False, "availability": "busy",
              "status": "confirmed", "location": "", "notes": "", "recurring": False,
              "detached": False, "attendees": [], "organizer": None}
        ev.update(kw)
        self.events[eid + "\x1f" + (ev.get("occurrence") or "")] = ev
        return ev

    def _next(self) -> int:
        self._n += 1
        return self._n

    # the protocol

    def __call__(self, req: dict) -> bytes:
        req = json.loads(encode_request(req))
        self.calls.append(req["verb"])
        self._left = max(0.0, min(self.SEARCH_LIMIT_S if req["verb"] in self.SEARCHES else self.LIMIT_S,
                                  wait_for(req) - self.MARGIN_S))
        resp = {"v": PROTOCOL_VERSION, "id": req["id"]}
        try:
            handler = getattr(self, "_v_" + req["verb"].replace("-", "_"), None)
            if handler is None:
                raise NativeError("unknown-verb", f"unknown verb {req['verb']}")
            if self.read_only and HELPER_VERBS.get(req["verb"]) not in SERVED_CLASSES:
                raise NativeError("permission-denied", "this version of the helper only reads")
            resp.update(ok=True, result=handler(req.get("args") or {}))
        except NativeError as e:
            resp.update(ok=False, error={"code": e.code, "message": str(e).split(": ", 1)[-1]})
        return json.dumps(resp).encode("utf-8")

    def _need(self, what: str) -> None:
        state = self.permissions.get(what)
        if what == "mail" and not self.mail_running:
            raise NativeError("mail-not-running", "Mail is not running")
        if state == "not-determined":
            raise NativeError("not-determined", f"{what} access was never asked for")
        if state != "authorized":
            raise NativeError("permission-denied", f"{what} access is {state}")

    def _v_status(self, args):
        return {"version": "fake", "protocol": PROTOCOL_VERSION,
                "permissions": dict(self.permissions, mail=(
                    self.permissions["mail"] if self.mail_running else "mail-not-running")),
                "mail_running": self.mail_running}

    def _v_request_access(self, args):
        for what in ("calendar", "contacts", "mail"):
            if args.get(what) and self.permissions[what] == "not-determined":
                self.permissions[what] = "authorized"
        return {"permissions": dict(self.permissions)}

    def _v_list_calendars(self, args):
        self._need("calendar")
        return {"calendars": list(self.calendars.values())}

    def _v_list_events(self, args):
        self._need("calendar")
        cals = set(args.get("calendars") or [])
        if not cals:
            raise NativeError("bad-request", "list-events names its calendars")
        # As the app: a calendar that is gone is left out, and only when all
        # are gone is it an error.
        if not cals & set(self.calendars):
            raise NativeError("not-found", "none of the calendars named exists")
        s, t = args["start"], args["end"]

        def utc(v):
            return _graph_time(v)
        return {"events": sorted((e for e in self.events.values() if e["calendar_id"] in cals
                                  and utc(e["start"]) < utc(t) and utc(e["end"]) > utc(s)),
                                 key=lambda e: utc(e["start"]))}

    def _v_get_event(self, args):
        self._need("calendar")
        ev = self.events.get(args.get("id", "") + "\x1f" + (args.get("occurrence") or ""))
        if ev is None:
            raise NativeError("not-found", "no such event")
        return {"event": ev}

    def _v_create_event(self, args):
        self._need("calendar")
        if args.get("attendees"):
            raise NativeError("unsupported", "EventKit cannot add attendees")
        cal = self.calendars.get(args.get("calendar_id"))
        if cal is None:
            raise NativeError("not-found", "no such calendar")
        if not cal["writable"]:
            raise NativeError("permission-denied", "the calendar does not allow changes")
        kw = {k: args[k] for k in ("location", "notes", "availability", "all_day") if k in args}
        return {"event": self.add_event(cal["id"], args.get("title", ""), args["start"],
                                        args["end"], **kw)}

    def _v_delete_event(self, args):
        self._need("calendar")
        key = args.get("id", "") + "\x1f" + (args.get("occurrence") or "")
        if self.events.pop(key, None) is None:
            raise NativeError("not-found", "no such event")
        return {"deleted": True}

    def _v_update_event(self, args):
        self._need("calendar")
        key = args.get("id", "") + "\x1f" + (args.get("occurrence") or "")
        ev = self.events.get(key)
        if ev is None:
            raise NativeError("not-found", "no such event")
        ev.update({k: args[k] for k in ("title", "start", "end", "location", "notes") if k in args})
        return {"event": ev}

    def _v_find_contacts(self, args):
        self._need("contacts")
        name = str(args.get("name") or "").lower()
        email = str(args.get("email") or "").lower()
        hits = [c for c in self.contacts if (name and name in c["name"].lower())
                or (email and email in [e.lower() for e in c["emails"]])]
        return {"contacts": hits[:int(args.get("top") or 10)]}

    # mail

    def _box(self, account, mailbox) -> list:
        self._need("mail")
        acct = self.accounts.get(account)
        if acct is None:
            raise NativeError("not-found", f"no Mail account named {account}")
        if mailbox not in acct["mailboxes"]:
            raise NativeError("not-found", f"no mailbox {mailbox} in {account}")
        return acct["mailboxes"][mailbox]

    @staticmethod
    def _named(args) -> list:
        if not args.get("mailboxes"):
            raise NativeError("bad-request", "the request names no mailbox")
        return args["mailboxes"]

    def _messages(self, account, mailbox, since=None) -> list:
        """What one read of a mailbox's messages gives: those received later
        than `since`, as the app's `_greaterThan`."""
        recs = self._box(account, mailbox)
        delay = self.delays.get((account, mailbox), 0)
        if delay:
            takes = min(delay, self._left)
            self.sleep(takes)
            self._left -= takes
            if takes < delay:
                raise NativeError("timeout", "Mail did not finish in time")
        if (account, mailbox) in self.failing:
            raise NativeError(self.failing[account, mailbox], "Mail did not read the mailbox")
        after = _graph_time(since) if since else ""
        return [r for r in recs if not after or _graph_time(r["date_received"]) > after]

    @staticmethod
    def _record(rec: dict, body: bool) -> dict:
        return copy.deepcopy(rec if body else {k: v for k, v in rec.items() if k != "content"})

    @staticmethod
    def _newest(recs, top):
        recs = sorted(recs, key=lambda r: r.get("date_received") or "", reverse=True)
        if top:
            return recs[:top], len(recs) > top
        return recs, False

    def _v_mail_status(self, args):
        return {"running": self.mail_running,
                "accounts": [{"name": n, "enabled": True, "addresses": a["addresses"],
                              "kind": a["kind"]} for n, a in self.accounts.items()]}

    def _v_list_mailboxes(self, args):
        self._need("mail")
        acct = self.accounts.get(args.get("account"))
        if acct is None:
            raise NativeError("not-found", "no such account")
        return {"mailboxes": sorted(acct["mailboxes"])}

    def _v_list_messages(self, args):
        detail = args.get("detail", "full")
        if detail not in ("full", "ids"):
            raise NativeError("bad-request", f"list-messages has no detail {detail}")
        msgs, more = self._newest(self._messages(args.get("account"), args.get("mailbox"), args.get("since")),
                                  args.get("top"))
        if detail == "ids":
            keys = ("account", "mailbox", "local_id", "message_id", "date_received", "read", "flagged")
            return {"messages": [{k: r[k] for k in keys} for r in msgs], "has_more": more}
        return {"messages": [self._record(r, bool(args.get("preview"))) for r in msgs], "has_more": more}

    def _v_search_messages(self, args):
        q = str(args.get("query") or "").lower()
        if not q:
            raise NativeError("bad-request", "search-messages needs a query")
        hits = []
        for b in self._named(args):
            for r in self._messages(b["account"], b["mailbox"], args.get("since")):
                text = [r["subject"], r["sender"]] + ([r["content"]] if args.get("body") else [])
                if any(q in str(t).lower() for t in text):
                    hits.append(r)
        msgs, more = self._newest(hits, args.get("top") or 25)
        return {"messages": [self._record(r, bool(args.get("preview"))) for r in msgs], "has_more": more}

    def _v_get_message(self, args):
        mid = bare_message_id(args.get("message_id"))
        if not mid:
            raise NativeError("bad-request", "get-message needs a Message-ID")
        hits = [r for b in self._named(args)
                for r in self._messages(b["account"], b["mailbox"]) if r["message_id"] == mid]
        if not hits:
            return {"message": None}
        out = {"message": self._record(hits[0], args.get("full") is not False)}
        if len({(r["sender"], r["date_sent"], r["subject"]) for r in hits}) > 1:
            out["ambiguous"] = True
        return out

    def _v_find_thread(self, args):
        root = bare_message_id(args.get("root"))
        if not root:
            raise NativeError("bad-request", "find-thread needs a root")
        hits = []
        for b in self._named(args):
            for r in self._messages(b["account"], b["mailbox"], args.get("since")):
                headers = " ".join(str(v) for v in r["headers"].values())
                if r["message_id"] == root or root in headers:
                    hits.append(copy.deepcopy(r))
        return {"messages": hits}

    def _compose(self, args) -> dict:
        subject, content = args.get("subject", ""), args.get("body", "")
        refs, irt = "", ""
        if args.get("reply_to"):
            ref = args["reply_to"]
            orig = self._v_get_message({"mailboxes": [ref], "message_id": ref["message_id"]})["message"]
            if orig is None:
                raise NativeError("not-found", "no mailbox named holds that message")
            irt = f"<{orig['message_id']}>"
            refs = " ".join(x for x in (orig["headers"].get("references", ""), irt) if x)
            content = f"{content}\n\nOn {orig['date_received']}, {orig['sender']} wrote:\n> " + \
                "\n> ".join(str(orig["content"]).splitlines())
        return {"subject": subject, "content": content, "in_reply_to": irt, "references": refs}

    def _v_save_draft(self, args):
        self._box(args["account"], args["drafts_mailbox"])
        c = self._compose(args)
        mid = f"draft-{self._next()}@fake.invalid"
        self.add_message(args["account"], args["drafts_mailbox"], mid, c["subject"],
                         args.get("sender", ""), [r["address"] for r in args.get("to") or []],
                         [r["address"] for r in args.get("cc") or []], content=c["content"],
                         in_reply_to=c["in_reply_to"], references=c["references"])
        return {"message_id": mid}

    def _v_delete_draft(self, args):
        box = self._box(args["account"], args["drafts_mailbox"])
        mid = bare_message_id(args.get("message_id"))
        keep = [r for r in box if r["message_id"] != mid]
        n = len(box) - len(keep)
        box[:] = keep
        return {"deleted": n}

    def _v_send_message(self, args):
        self._need("mail")
        c = self._compose(args)
        mid = f"sent-{self._next()}@fake.invalid"
        acct = self.accounts[args["account"]]
        sent_box = next((m for m in acct["mailboxes"] if "sent" in m.lower()), None)
        rec = {"account": args["account"], "message_id": mid, **c,
               "to": args.get("to"), "cc": args.get("cc")}
        self.sent.append(rec)
        if sent_box:
            self.add_message(args["account"], sent_box, mid, c["subject"], args.get("sender", ""),
                             [r["address"] for r in args.get("to") or []],
                             [r["address"] for r in args.get("cc") or []], content=c["content"],
                             in_reply_to=c["in_reply_to"], references=c["references"])
        return {"sent": True}

    def _v_move_message(self, args):
        src = self._box(args["account"], args["mailbox"])
        dst = self._box(args["account"], args["to_mailbox"])
        mid = bare_message_id(args.get("message_id"))
        for r in list(src):
            if r["message_id"] == mid:
                src.remove(r)
                r["mailbox"] = args["to_mailbox"]
                dst.append(r)
                return {"moved": True}
        raise NativeError("not-found", "no such message")

    def _v_set_flags(self, args):
        for r in self._box(args["account"], args["mailbox"]):
            if r["message_id"] == bare_message_id(args.get("message_id")):
                for k in ("read", "flagged"):
                    if k in args:
                        r[k] = bool(args[k])
                return {"ok": True}
        raise NativeError("not-found", "no such message")


# ── the doctor ───────────────────────────────────────────────────────

_PERMISSION_FIX = {
    "calendar": "System Settings > Privacy & Security > Calendars: turn on Tacitus (full access)",
    "contacts": "System Settings > Privacy & Security > Contacts: turn on Tacitus",
    "mail": "System Settings > Privacy & Security > Automation > Tacitus: turn on Mail",
}


def doctor_rows(*, config_path=None, scope: NativeScope | None = None, scope_file=None,
                helper: NativeHelper | None = None, platform: str | None = None,
                owa_token=None) -> list[dict]:
    """The doctor's rows for this backend: {"status": PASS|WARN|FAIL,
    "name", "detail", "fix"}. With no backend at "macos" it is one PASS
    row. Every probe goes through the helper agent, so the answer is the
    agent's own permissions, not this shell's."""
    rows = []

    def row(status, name, detail="", fix=""):
        rows.append({"status": status, "name": name, "detail": detail, "fix": fix})

    platform = platform or sys.platform
    if scope is None and scope_file is not None:
        try:
            scope = load_scope(scope_file)
        except FileNotFoundError:
            scope = None
        except Exception as e:
            row("FAIL", "native accounts: scope", f"unreadable: {e}",
                "docs/macos-native-accounts.md 'The scope file'")
            return rows
    chosen = backends(config_path, scope=scope or NativeScope())
    native = [k for k in ("mail", "calendar") if chosen.get(k) == "macos"]
    if not native:
        row("PASS", "native accounts (macOS)", "not used "
            f"(mail {chosen['mail']}, calendar {chosen['calendar']})")
        return rows
    provider = chosen.get("availability", "graph")
    row("PASS" if provider != "none" else "WARN", "native accounts: availability provider",
        {"graph": "graph (Graph getSchedule on a registration's token)",
         "owa": "owa (Graph getSchedule on the outlook-web-auth token)",
         "none": "none: no colleague's calendar is read; invitees pick"}[provider],
        "" if provider != "none" else
        "set availability.provider to owa (docs/macos-native-accounts.md "
        "'Other people's free/busy')")
    if provider == "owa":
        if owa_token is None:
            import availability
            owa_token = availability._owa_token
        has = bool(owa_token())
        row("PASS" if has else "WARN", "native accounts: outlook-web-auth token",
            "a token now" if has else "no token now: colleagues' free/busy is not read",
            "" if has else "SETUP.md 'Option C: no registration (outlook-web-auth)'")
    if platform != "darwin":
        row("FAIL", "native accounts (macOS)", f"{', '.join(native)} backend set on {platform}",
            "the macos backend runs only on a Mac; set mail.backend / calendar.backend back")
        return rows
    if scope is None:
        row("FAIL", "native accounts: scope", f"{SCOPE_FILE} missing in the private directory",
            "docs/macos-native-accounts.md 'The scope file'")
        return rows
    helper = helper or NativeHelper(QueueTransport(Path(scope_file or scope_path()).parent / QUEUE_DIR,
                                                   timeout=10))
    try:
        status = helper.call("status")
    except NativeError as e:
        row("FAIL", "native accounts: helper", str(e),
            "log in to the Mac as the owner; if the Tacitus app is not there: "
            "python3 scripts/native_app.py install")
        return rows
    row("PASS", "native accounts: helper", f"version {status.get('version', '?')}")
    perms = status.get("permissions") or {}
    wanted = (["calendar"] if "calendar" in native else []) + (["mail"] if "mail" in native else []) \
        + (["contacts"] if scope.contacts else [])
    for what in wanted:
        state = perms.get(what, "unknown")
        name = f"native accounts: {what} permission"
        if state == "authorized":
            row("PASS", name, state)
        elif state in ("not-determined", "mail-not-running"):
            row("WARN", name, state, "open Mail, then python3 preprocessor/native_accounts.py "
                "request-access and answer the prompt" if what == "mail" else
                "python3 preprocessor/native_accounts.py request-access, then answer the prompt")
        else:
            row("FAIL", name, state, _PERMISSION_FIX[what])
    if "mail" in native and not scope.accounts:
        row("FAIL", "native accounts: Mail accounts", "no Mail account in the scope: no mail is read",
            "python3 preprocessor/native_accounts.py accounts, then name one in the scope file")
    if "mail" in native and perms.get("mail") == "authorized":
        try:
            have = {a["name"]: a for a in helper.call("mail-status").get("accounts") or []}
            for acct in scope.accounts:
                if acct.name not in have:
                    row("FAIL", f"native accounts: Mail account {acct.name}", "not in Mail",
                        "System Settings > Internet Accounts: turn on Mail for the account")
                    continue
                boxes = set(helper.call("list-mailboxes", {"account": acct.name}).get("mailboxes") or [])
                missing = sorted({m for m in [*acct.mailboxes.values(), *acct.search] if m and m not in boxes})
                row("FAIL" if missing else "PASS", f"native accounts: Mail account {acct.name}",
                    f"missing mailboxes: {', '.join(missing)}" if missing else "mailboxes found",
                    "name the account's mailboxes in the scope file" if missing else "")
        except NativeError as e:
            row("WARN", "native accounts: Mail accounts", str(e), "open Mail and let it sync")
    if "calendar" in native and perms.get("calendar") == "authorized":
        try:
            have = {c["id"] for c in helper.call("list-calendars").get("calendars") or []}
            gone = sorted(set(scope.calendars) - have)
            own = [c for c in scope.calendars if c not in scope.shared.values()]
            row("FAIL" if gone or not own else "PASS", "native accounts: calendars",
                f"{len(gone)} calendar(s) in the scope not on this Mac: no calendar is read" if gone
                else f"{len(scope.calendars)} in scope" if own
                else "no calendar of the owner's in the scope: no calendar is read",
                "" if own and not gone
                else "python3 preprocessor/native_accounts.py fill-scope" if scope.accounts and not gone
                else "python3 preprocessor/native_accounts.py calendars, then fix the scope file")
        except NativeError as e:
            row("WARN", "native accounts: calendars", str(e))
    return rows


# ── the clients an owner process uses ───────────────────────────────

def helper_for_services(timeout: float | None = None) -> NativeHelper:
    """The helper agent behind the owner-private queue."""
    return NativeHelper(QueueTransport(scope_path().parent / QUEUE_DIR, timeout=timeout))


def mail_client() -> NativeMailClient:
    """The Mail client graph_actions uses on a macos mail backend. The scope
    is read at the first call, as calendar_client does."""
    from owner_trust import private_dir
    return NativeMailClient(helper_for_services(), load_scope,
                            DraftRegistry(private_dir() / DRAFTS_FILE))


def calendar_client() -> NativeCalendarClient:
    """The calendar client graph_actions and the solver use on a macos
    calendar backend. The scope is read at the first call, so a module that
    takes its client at import meets a missing one as a failed read."""
    return NativeCalendarClient(helper_for_services(), load_scope)


# ── owner CLI ────────────────────────────────────────────────────────

def _cli_helper(timeout: float | None = None) -> NativeHelper:
    return helper_for_services(timeout)


def request_access(helper: NativeHelper, seconds: float = 300, contacts: bool = True,
                   calendar: bool = True) -> dict:
    """Ask for the permission to read Mail, and for `contacts` and `calendar`
    too, and wait for the person. The agent answers `waiting` while a prompt is
    on the screen, so that it can serve other requests in between."""
    deadline = time.monotonic() + seconds
    while True:
        out = helper.call("request-access", {"calendar": calendar, "contacts": contacts, "mail": True})
        if not out.get("waiting") or time.monotonic() >= deadline:
            return out


def _fill_scope_command() -> int:
    """fill-scope: ask for the permissions, then name the mailboxes and the
    calendars of the accounts in the scope file, and say what is read."""
    import accounts
    if _resident_euid() or not accounts.is_owner():
        print("Run this as the owner of this Mac, not as the assistant's user. Nothing was changed.",
              file=sys.stderr)
        return 2
    try:
        have = scope_from_dict(_scope_on_disk(scope_path()) or {})
        if not have.accounts:
            print("No account of this Mac's Mail has been chosen yet.", file=sys.stderr)
            return 1
        helper, calendars = _cli_helper(), calendars_from_mac()
        print("If macOS asks whether Tacitus may read your calendars or mail, answer on this Mac's screen.",
              flush=True)
        try:
            request_access(helper, contacts=have.contacts, calendar=calendars)
            perms = helper.call("status").get("permissions") or {}
        except NativeError as e:
            print(f"The Tacitus app gave no answer ({e.code}). Put it on this Mac with "
                  "python3 scripts/native_app.py install, then run this again.", file=sys.stderr)
            return 1
        out = fill_scope(helper=helper, calendars=calendars)
    except ValueError as e:
        print(f"Nothing was changed. {e}", file=sys.stderr)
        return 1
    if out["calendars"]:
        print(f"Added: {', '.join(out['calendars'])}.")
    for line in fill_lines(out):
        print(line)
    print(scope_line(out["scope"], calendars))
    if calendars and perms.get("calendar") == "authorized" and not out["scope"].calendars:
        print("No calendar on this Mac goes with these accounts. To see all of them: "
              "python3 preprocessor/native_accounts.py calendars. To add one by hand: "
              "docs/macos-native-accounts.md, 'The scope file'.")
    todo = []
    for what in ("mail", "calendar") if calendars else ("mail",):
        if perms.get(what) == "mail-not-running":
            todo.append("Mail is closed: open it")
        elif perms.get(what) == "not-determined":
            todo.append(f"macOS's question about {what} has no answer yet: say yes to it")
        elif perms.get(what) != "authorized":
            todo.append(f"The permission is not given: {_PERMISSION_FIX[what]}")
    for line in todo:
        print(f"{line}, then run this again.")
    return 1 if todo else 0


def fill_lines(out: dict) -> list[str]:
    """What fill_scope left out or renamed, for the person."""
    return [x["why"] for x in out["left_out"]] + \
        [f"{old} is named {new} in Mail now, and is read under that name." for old, new in out["renamed"]]


def scope_line(scope: NativeScope, calendars: bool = True) -> str:
    """What the scope lets the assistant read, for the person; without
    `calendars`, which come from elsewhere, the mail alone."""
    who = ", ".join(a.addresses[0] for a in scope.accounts)
    n = len(scope.calendars)
    if not calendars:
        return f"May be read from this Mac: the mail of {who}."
    return f"May be read from this Mac: the mail of {who}, and " + \
        ("no calendar yet." if not n else "1 calendar." if n == 1 else f"{n} calendars.")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="macOS native accounts (owner, on the Mac)",
                                 allow_abbrev=False)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", allow_abbrev=False)
    sub.add_parser("request-access", allow_abbrev=False)
    sub.add_parser("fill-scope", allow_abbrev=False)
    sub.add_parser("calendars", allow_abbrev=False)
    sub.add_parser("accounts", allow_abbrev=False)
    sub.add_parser("doctor", allow_abbrev=False)
    a = ap.parse_args(argv)
    if a.cmd == "fill-scope":
        return _fill_scope_command()
    try:
        if a.cmd == "doctor":
            out = doctor_rows(scope_file=scope_path())
        elif a.cmd == "request-access":
            # The prompts come from the agent, so they name Tacitus,
            # the app that keeps the grants.
            out = request_access(_cli_helper())
        elif a.cmd == "accounts":
            h = _cli_helper()
            out = h.call("mail-status")
            for acct in out.get("accounts") or []:
                acct["mailboxes"] = h.call("list-mailboxes", {"account": acct["name"]}).get("mailboxes")
        else:
            out = _cli_helper().call({"status": "status", "calendars": "list-calendars"}[a.cmd])
    except NativeError as e:
        print(json.dumps({"error": e.code, "message": str(e)}), file=sys.stderr)
        return 1
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
