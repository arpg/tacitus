"""The accounts seam: where intake and the other readers get their mail and
calendar client.

    import accounts
    graph = accounts.mail()          # the mail client
    cal = accounts.calendar()        # the calendar client

Each call returns the client of the backend the choice names (`mail.backend`,
`calendar.backend`; docs/macos-native-accounts.md, "The three settings";
"Where the choice is read" below). For `graph` both calls return the
`graph_client` module itself: the very object `import graph_client` gives,
imported at the moment of the call. So a caller that used `import
graph_client as graph` and now uses `graph = accounts.mail()` holds the same
object, reaches Microsoft through the same function (graph_client._http,
which sends through the Graph gate when it is installed), and sees the same
exception when the import fails: a PermissionError for a resident process
under mail mediation, whose token read at import is refused, so the caller's
own fallback to the mediator runs as before.

For mail `gmail`, accounts.mail() returns a gmail_backend.GmailBackend over
the named account; for calendar `google`, accounts.calendar() returns a
google_calendar_backend.GoogleCalendarBackend. Each holds no token until
its first call, which goes through the client the Gmail draft verbs and the
Google free-time read already use (gmail_client, google_calendar_client).
A resident process under mail mediation gets the same PermissionError the
graph import gives it, so it never holds a Google token either. These
backends carry the contract below and failure_line (and, for the calendar,
is_ea_hold), which the solver asks; a reader outside intake and ledger_sync
that calls a Graph-only function outside the contract and READER_CONTRACT
(search_messages, graph_get_all, ...) gets an AttributeError on a Gmail
install. The closure scrubber's live check (closure_scrubber.read_mail)
reads a client with no graph_get through the contract: sent mail, the
inbox and the archive, three reads a run, served by the shared listings.

For calendar `macos`, accounts.calendar() returns a
native_accounts.NativeCalendarClient over the Mac app, which reads the
calendars the owner-private native-accounts.json names. It only reads: a
command or a staged event that would change a calendar answers
`calendar_write_refusal()`. A calendar it cannot read raises, so a reader
never takes it for an empty one. A resident process under mail mediation
gets the PermissionError here too, since the app answers only the owner's
processes.

For mail `macos`, accounts.mail() returns a native_accounts.NativeMailClient
over the same app, which reads the Mail accounts that file names. It only
reads: a verb that would write, send or move mail is refused
(mail_routes.mac_refusal), and graph_client makes no request for mail there
(graph_client.MailIsOnThisMac), so a caller that holds that module by name
never reads or changes an Outlook mailbox in its place.

A value with no client (not in WIRED) gives the `graph` client, and the
doctor fails it with a sentence that says what is wired (`unwired_message`).
A value outside the known choices reads as the default, as
ea_config.get_backends reads it.

Where the choice is read
------------------------

Two copies hold the choice, each a `mail` and a `calendar` block with a
`backend` and, for a Google backend, the `account` it reads:

- ea-config.json, the resident's copy. The resident can write it, so only
  resident processes (the chat turns, the resident's own readers, which
  hold no token under mail mediation) and the doctor's report read it.
- `<private dir>/accounts.json` (OWNER_FILE), the owner's copy, which the
  resident cannot reach. An owner process (intake under run-agent.sh, the
  ledger_sync cron, the bot, the mediator's child) reads only this copy, so
  a resident that writes "gmail" into ea-config.json does not move the
  owner's intake to another account. With no accounts.json, the backend
  block of the owner-private native-accounts.json counts (the Mac's
  copy, native_accounts.backends); with neither, an owner process reads
  `graph`, which is what every install read before a second backend
  existed. A copy that is there and cannot be read (torn, not a JSON
  object, or refused by the owner checks) is never taken for the default:
  `mail()`, `calendar()` and the questions about the choice raise
  AccountsUnreadable, whose text is one plain sentence, so nothing is read
  from an account the owner did not pick. A script ends on it with that one
  line and EX_TEMPFAIL (plain_errors.py), and the status light has a
  condition for it (status_light.src_accounts). An empty JSON object,
  a missing block or an unknown value is no such error: each reads as the
  default. A copy written in the last seconds is read again for a moment
  first, since it may be seen half written.

When the two copies disagree, the owner's copy wins for owner processes and
the doctor names the difference (`disagreements`). Setup writes both.

The contract
------------

What a mail or calendar backend gives: the functions intake
(`preprocess.py`: the full-daily, weekly, intake, priority and scheduling
runs, and the mail gate those runs call when the mail switch is on) and
`ledger_sync` call on the client, with the arguments they pass and the
shapes they read back. MAIL_CONTRACT and CALENDAR_CONTRACT below hold the
same list as data; tests/test_accounts.py checks each backend against it.

A *message* is a dict in Graph's camelCase shape with at least `id`,
`conversationId`, `subject`, `bodyPreview`, `from` and `sender`
(`{"emailAddress": {"address", "name"}}`), `toRecipients`,
`ccRecipients` and `bccRecipients` (lists of the same), `receivedDateTime` and
`sentDateTime` (ISO 8601, UTC), `importance`, `isRead`, `isDraft`,
`hasAttachments`, `categories` and `flag` (`{"flagStatus"}`), newest
first; `body` (`{"contentType", "content"}`) as well when the full body
was asked for. An *event* is a Graph calendarView event: `id`, `subject`,
`start` and `end` (`{"dateTime", "timeZone"}`), `isAllDay`, `showAs`,
`attendees`, `organizer`, `location`, `responseStatus`, `type`,
`seriesMasterId`, `categories`, `isOrganizer`.

Mail (`accounts.mail()`):

- get_entire_inbox(**kwargs) -> list[message]. Every message in the inbox,
  no window, no cap. Full-daily and weekly.
- get_messages(folder="inbox", days_back=None, unread_only=False,
  full_body=False) -> list[message]. A folder by well-known name
  ("inbox", "sentitems", "archive", "drafts") over the last `days_back`
  days. Intake, priority and scheduling runs; full-daily for archive and
  drafts.
- get_sent(days_back=14, **kwargs) -> list[message]. Sent mail over the
  window (`full_body=True` for the style sample).
- get_flagged() -> list[message]. Flagged messages in any folder; [] where
  the account has no flags.
- get_todo_lists() -> list[dict]. Task lists (`id`, `displayName`); []
  where the account has none (Gmail has none, so the Gmail backend always
  returns []). Weekly.
- get_graph_teams_chats(days_back=1) -> list[chat] | None. Recent chats in
  the teams-dms plugin's shape, each with its `members` for the keep rules
  (mail_privacy.chats_view); None when the account has no chat (Gmail:
  always None, and intake reads no chats).
- get_message_full(message_id) -> message, with `body`. The mail gate.
- get_conversation_messages(conversation_id, top=50) -> (list[message],
  truncated: bool). The thread, oldest first. The mail gate.
- get_attachments(message_id) -> list[dict]. Each attachment's `id`,
  `name`, `contentType`, `size`, `isInline` and, for a small file,
  `contentBytes` (base64). The mail gate.
- download_attachment(message_id, attachment_id) -> bytes. The mail gate.
- get_folder(name) -> dict. ledger_sync: a well-known folder's `{"id"}`
  ("inbox", "sentitems"), the value a message's `parentFolderId` holds when
  it is in that folder. Graph: GET /me/mailFolders/{name}. Gmail: the
  INBOX and SENT labels.
- get_message_fields(message_id, fields) -> dict. ledger_sync: the named
  fields of one message (`parentFolderId`, `lastModifiedDateTime`); an
  HTTPError whose `.response.status_code` is 404 when the id is gone. A
  field the service does not keep is left out (Gmail has no
  lastModifiedDateTime). Graph: GET /me/messages/{id} with $select.
- get_conversation_fields(conversation_id, fields, top=25) -> list[dict].
  ledger_sync: the named fields (`id`, `parentFolderId`, `isDraft`,
  `receivedDateTime`, `sentDateTime`, `lastModifiedDateTime`) of up to `top`
  messages of a thread, in no set order; [] for an unknown thread. Graph:
  GET /me/messages with a `conversationId eq '<id>'` filter.
- get_inbox_index() -> dict. ledger_sync's listing: `{"id"` the inbox
  folder's id as get_folder("inbox") gives it, `"total"` the count the
  folder reports, `"messages"` every message in the inbox as `{"id",
  "conversationId"}`, `"requests"` the requests it made`}`; a failed page
  raises. Graph: GET /me/mailFolders/inbox (id, totalItemCount), then its
  messages with $select=id,conversationId, 1000 a page. Gmail: the INBOX
  label's messagesTotal, then users.messages.list over INBOX with spam and
  trash included (every message parentFolderId reads as INBOX), 500 a
  page, threadId as conversationId.
- throttled_calls() -> int. How many calls in this process the service
  refused for rate; ledger_sync backs off on a rise.

Calendar (`accounts.calendar()`):

- get_calendar_view(start=None, end=None, days_ahead=14) -> list[event].
  Every event that overlaps the window (start defaults to now, end to start
  plus `days_ahead`), recurring ones expanded, in start order.
- get_working_hours() -> dict. `{"daysOfWeek", "startTime", "endTime",
  "timeZone": {"name"}}`, or {} when the account keeps none.

The other readers (READER_CONTRACT)
-----------------------------------

What the mail tagger (and the plugin mail fetch of its tick), the list
digests, the admissions filter, the writing-style refresh, the sent index
and the reschedule brief call on accounts.mail() beyond the contract
above. Each graph_client function makes the request its reader made
itself before (tests/test_accounts_readers.py); the Gmail backend's
mapping is in gmail_backend.py, "The readers". A write (set_categories,
ensure_folder, move_message) on Gmail needs the sign-in that allows label
changes (gmail_client.py setup --labels); without it the backend raises
gmail_backend.LabelsNotAllowed, a PermissionError whose sentence names
that sign-in.

- list_folder_messages(folder, top=25, order_by="receivedDateTime",
  since=None) -> (list[message], has_more). The newest page of one folder
  since a time. The tagger's tick.
- list_folder_ids(folder, since, order_by="receivedDateTime") ->
  list[dict]. Every message of one folder since a time, newest first, by
  `id` and `conversationId` alone, so that one message the service cannot
  read does not cost the others. The tagger's tick after a time away.
- get_folder_conversation(folder, conversation_id, fields, top=50) ->
  list[dict]. The named fields of a thread's messages in one folder. The
  tagger's answered pass.
- set_categories(message_id, categories) -> dict. Replace the message's
  categories (Gmail: its own labels, each made the first time it is used;
  system labels stay). The tagger.
- get_message_fields(message_id, fields) -> dict, as above, with `body`,
  `internetMessageId` and `internetMessageHeaders` as well. The plugin mail
  fetch.
- find_rfc_message(rfc_id, top=3, deadline=None) -> (list[message], more).
  The messages of the mailbox, in any folder, that carry one Message-ID
  (given without angle brackets), `top` at most, each with `id`,
  `conversationId`, `parentFolderId`, `from`, `receivedDateTime`,
  `internetMessageId` and `size` (None when unknown). `more` is True when
  the list may not be whole. `deadline` is a time.monotonic() value. The
  sender chose the Message-ID, so an answer is a set of candidates:
  thread_keys.resolve decides. Graph: GET /me/messages with an
  `internetMessageId eq` filter, and a second read for the sizes when
  several answer. Gmail: an `rfc822msgid:` search and one read for each
  message found.
- get_list_mail(lists, days_back) -> list[message]. Inbox mail of the
  window that may be list mail; list_digest.match_list decides. Graph: the
  whole window. Gmail: the window's mail from a list's sender or carrying a
  list's address in List-Id (`list:`), each message with `listAddress`.
- ensure_folder(name) -> str. The id of a top-level folder (Gmail: a
  label), made when missing. The admissions filter.
- move_message(message_id, destination) -> dict with the message's `id`
  after the move. `destination` is a folder id or "archive". Gmail: the
  destination's label goes on (none for "archive") and INBOX comes off;
  the id stays. Every move is recorded for ledger_sync (ea_moves). The
  admissions filter, the list digest archive.
- get_folder(name) as above, for "sentitems", "drafts" and "deleteditems"
  too (Gmail: SENT, DRAFT, TRASH). The admissions filter.
- list_conversation_messages(conversation_id, fields, top=50) -> list[dict].
  Every message of a thread, in any folder (Gmail: each with its labelIds
  as well). The admissions filter, the closure scrubber.
- list_messages_from(address, fields, top=50) -> list[dict]. Every message
  from one address, in any folder. The admissions filter.
- get_messages(folder) as above, where `folder` may also be the id
  ensure_folder gave. The admissions filter's weekly collection.
- get_sent_full(since) -> list[message] with `body`, newest first. The
  style refresh.
- get_sent_page(since, fields, top, cursor=None) -> (list[message], next
  cursor or None), oldest first. The sent index.
- get_conversation_messages, get_message_full as above. The reschedule
  brief, which reads its thread through accounts.mail(), not through the
  solver's calendar client.

One listing per tick
--------------------

The scheduled readers of the inbox (the mail tagger, the admissions sweep,
the preprocessor's runs) call share_tick_reads(max_age) in their entry
point. From then on mail() in that process returns its client wrapped in
mail_snapshot.SharedReads, whose inbox and Sent Items window reads
(get_messages("inbox", days_back=d) for d up to three days, get_sent and
get_messages("sentitems") for up to seven, and the tagger's
list_folder_messages of either folder since its last tick) come from the
last listing of the folder any of them made, when it is younger than
max_age and no move or send came after it; everything else is the
client's own call. with_shared_reads(client) wraps a client taken before
(the preprocessor takes its own at import). A process that never calls
share_tick_reads (the bot, the mediator, a chat turn, a test) gets the
client itself, as above.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

# Each contract entry: name -> (parameters a caller passes, what it returns).
# A parameter written "name=" is passed by keyword with a default; "*kw"
# means the caller passes keywords the backend must accept.
MAIL_CONTRACT = {
    "get_entire_inbox": ((), "list[message]"),
    "get_messages": (("folder", "days_back=", "unread_only=", "full_body="), "list[message]"),
    "get_sent": (("days_back=", "*kw"), "list[message]"),
    "get_flagged": ((), "list[message]"),
    "get_todo_lists": ((), "list[dict]"),
    "get_graph_teams_chats": (("days_back=",), "list[chat] | None"),
    "get_message_full": (("message_id",), "message"),
    "get_conversation_messages": (("conversation_id", "top="), "(list[message], bool)"),
    "get_attachments": (("message_id",), "list[dict]"),
    "download_attachment": (("message_id", "attachment_id"), "bytes"),
    "get_folder": (("name",), "dict"),
    "get_message_fields": (("message_id", "fields"), "dict"),
    "get_conversation_fields": (("conversation_id", "fields", "top="), "list[dict]"),
    "get_inbox_index": ((), "dict"),
    "throttled_calls": ((), "int"),
}

READER_CONTRACT = {
    "list_folder_messages": (("folder", "top=", "order_by=", "since="), "(list[message], bool)"),
    "list_folder_ids": (("folder", "since", "order_by="), "list[dict]"),
    "get_folder_conversation": (("folder", "conversation_id", "fields", "top="), "list[dict]"),
    "set_categories": (("message_id", "categories"), "dict"),
    "find_rfc_message": (("rfc_id", "top=", "deadline="), "(list[message], bool)"),
    "get_list_mail": (("lists", "days_back"), "list[message]"),
    "ensure_folder": (("name",), "str"),
    "move_message": (("message_id", "destination"), "dict"),
    "list_conversation_messages": (("conversation_id", "fields", "top="), "list[dict]"),
    "list_messages_from": (("address", "fields", "top="), "list[dict]"),
    "get_sent_full": (("since",), "list[message]"),
    "get_sent_page": (("since", "fields", "top", "cursor="), "(list[message], str | None)"),
}

CALENDAR_CONTRACT = {
    "get_calendar_view": (("start=", "end=", "days_ahead="), "list[event]"),
    "get_working_hours": ((), "dict"),
}

# The backends each setting can name (ea_config.BACKEND_CHOICES) and the
# ones wired to a client.
KNOWN = {"mail": ("graph", "gmail", "macos"), "calendar": ("graph", "google", "macos")}
WIRED = {"mail": ("graph", "gmail", "macos"), "calendar": ("graph", "google", "macos")}
DEFAULT = "graph"


def _graph():
    """The graph_client module, as `import graph_client` gives it here."""
    try:
        import graph_client
    except ModuleNotFoundError as e:
        # Imported as preprocessor.accounts, as the other modules do.
        if e.name != "graph_client":
            raise
        from preprocessor import graph_client
    return graph_client


def _refuse_resident(what: str) -> None:
    """A resident process under mail mediation holds no Google token and
    does not reach the Mac app: the same PermissionError a refused
    graph_client import gives it, so its caller's own fallback to the
    mediator runs."""
    if _mod("mail_mediation").should_mediate():
        raise PermissionError(13, f"Permission denied: a resident process reads no {what} "
                                  f"token under mail mediation; the mediator reads it")


def _gmail():
    """A GmailBackend over the account this process's choice names."""
    _refuse_resident("Gmail")
    return _mod("gmail_backend").GmailBackend(account("mail"))


def _google_calendar():
    """A GoogleCalendarBackend over the account this process's choice
    names."""
    _refuse_resident("Google Calendar")
    return _mod("google_calendar_backend").GoogleCalendarBackend(account("calendar"))


def _macos_mail():
    """The mail on this Mac, through the app the owner's processes reach."""
    _refuse_resident("Mac Mail")
    return _mod("native_accounts").mail_client()


def _macos_calendar():
    """The calendars on this Mac, through the app the owner's processes
    reach."""
    _refuse_resident("Mac Calendar")
    return _mod("native_accounts").calendar_client()


_CLIENTS = {"mail": {"graph": _graph, "gmail": _gmail, "macos": _macos_mail},
            "calendar": {"graph": _graph, "google": _google_calendar, "macos": _macos_calendar}}


def calendar_write_refusal(*, owner: bool | None = None) -> str:
    """Why this install cannot add, move or delete an event on the main
    calendar, in one plain sentence, or "" when it can. The Google calendars
    a staged event names with its `calendar` key are not the main calendar.
    With an owner's copy that cannot be read, that sentence: no event goes
    on a calendar the owner may not have picked."""
    try:
        if configured("calendar", owner=owner) != "macos":
            return ""
    except AccountsUnreadable as e:
        return str(e)
    return _mod("native_accounts").no_writes_line()


def calendar_write_note(*, owner: bool | None = None) -> str:
    """What a lane's prompt says where calendar_write_refusal refuses, ""
    where the main calendar takes changes."""
    line = calendar_write_refusal(owner=owner)
    if line and line == unreadable_line(owner=owner):
        return (f"THE USER'S MAIL AND MAIN CALENDAR ARE NOT READ NOW. {line} Say so in those words when mail, "
                "the calendar or a meeting time is asked for. Offer no time, and never stage an event, a hold, a "
                "move or a delete on the main calendar (a pending-event*.json with no \"calendar\" key).")
    return (f"THE USER'S MAIN CALENDAR IS ONLY READ ON THIS INSTALL. {line} Never stage an event, a hold, "
            "a move or a delete on it (a pending-event*.json with no \"calendar\" key), and never say one is "
            "coming: give the time and say to change it in the Calendar app. Offered times are not held. A "
            "Google account named in \"calendar\" and the EA-Managed calendar on Google work as always."
            if line else "")


# The owner's copy of the choice, in the owner-private directory.
OWNER_FILE = "accounts.json"

# A copy that fails to read is read once more at once (it may be the file
# another was just moved over) and, when it was written less than
# SETTLE_AGE_S ago, after these waits (seconds): a file saved by hand can be
# seen half written.
SETTLE_WAITS = (0, 0.05, 0.1, 0.2, 0.4)
SETTLE_AGE_S = 2.0


class AccountsUnreadable(RuntimeError):
    """The owner's copy of the choice is there and cannot be read. The
    message is one plain sentence for a person, printed with no traceback
    (plain_errors.py); the technical reason is owner_choice's."""
    plain_line = True
    exit_code = 75      # EX_TEMPFAIL, as scheduling_engine.GRAPH_TEMPFAIL_EXIT
    code = "accounts-unreadable"

    def __init__(self):
        product = _mod("brand").product()
        super().__init__(
            f"{product} cannot read the file that says which mail and calendar are yours, so it reads "
            f"neither. Run {product}'s setup again on its computer to write that file new.")


def _mod(name: str):
    try:
        return __import__(name)
    except ModuleNotFoundError as e:
        if e.name != name:
            raise
        import importlib
        return importlib.import_module(f"preprocessor.{name}")


def _block(kind: str, raw) -> dict:
    """{"backend", "account"} for one kind from a raw block: an unknown or
    missing backend reads as the default, the account as a trimmed lower-case
    address or ""."""
    raw = raw if isinstance(raw, dict) else {}
    value = raw.get("backend")
    acct = raw.get("account")
    return {"backend": value if value in KNOWN.get(kind, ()) else DEFAULT,
            "account": acct.strip().lower() if isinstance(acct, str) else ""}


def _default_choice() -> dict:
    return {kind: {"backend": DEFAULT, "account": ""} for kind in KNOWN}


def is_owner() -> bool:
    """True in an owner process (owner_trust.is_owner_process); False when
    that cannot be answered."""
    try:
        return bool(_mod("owner_trust").is_owner_process())
    except Exception:
        return False


def resident_choice(config_path=None) -> dict:
    """The choice as ea-config.json holds it: {kind: {"backend",
    "account"}}. A missing or torn file gives the defaults. Never raises."""
    try:
        ea_config = _mod("ea_config")
        path = config_path or ea_config.CONFIG_FILE
        doc = json.loads(Path(path).read_text())
        doc = doc if isinstance(doc, dict) else {}
    except Exception:
        doc = {}
    return {kind: _block(kind, doc.get(kind)) for kind in KNOWN}


def owner_file() -> Path:
    return _mod("owner_trust").private_dir() / OWNER_FILE


def owner_choice() -> tuple[dict | None, str]:
    """(the owner's copy as {kind: {"backend", "account"}}, or None when the
    owner keeps none; a sentence when it could not be read, else ""). Read
    through the owner checks. With no accounts.json, the backend block of
    native-accounts.json is the owner's copy when it has one (the rest of
    that file is the Mac backend's to judge)."""
    path = owner_file()
    try:
        doc = _read_copy(path)
        if doc is not None:
            return {kind: _block(kind, doc.get(kind)) for kind in KNOWN}, ""
        path = _mod("native_accounts").scope_path()
        backend = (_read_copy(path) or {}).get("backend")
    except (OSError, ValueError, RecursionError, _mod("owner_trust").OwnerTrustError) as e:
        return None, f"{path} is unreadable ({str(e)[:160]})"
    if isinstance(backend, dict) and any(backend.get(kind) in KNOWN[kind] for kind in KNOWN):
        return {kind: _block(kind, {"backend": backend.get(kind)}) for kind in KNOWN}, ""
    return None, ""


def _read_copy(path: Path) -> dict | None:
    """The JSON object `path` holds, read through the owner checks; None when
    there is no such file. Raises OSError, ValueError, RecursionError (nested
    too deep) or OwnerTrustError for one that is there and cannot be read
    (SETTLE_WAITS)."""
    ot = _mod("owner_trust")
    for wait in (*SETTLE_WAITS, None):
        try:
            doc = json.loads(ot.read_owner_file(path))
            if not isinstance(doc, dict):
                raise ValueError("it does not hold a JSON object")
            return doc
        except FileNotFoundError:
            return None
        except (OSError, ValueError, RecursionError, ot.OwnerTrustError):
            try:
                age = time.time() - os.lstat(path).st_mtime
            except FileNotFoundError:
                return None     # only its directory fails the checks
            except OSError:
                age = SETTLE_AGE_S
            if wait is None or (wait and abs(age) >= SETTLE_AGE_S):
                raise
            time.sleep(wait)


def _owner_doc() -> dict:
    """The owner's copy, or the defaults when the owner keeps none. Raises
    AccountsUnreadable when it is there and cannot be read; left uncaught,
    that ends a script with its one line."""
    doc, err = owner_choice()
    if err:
        _mod("plain_errors").install()
        raise AccountsUnreadable()
    return doc or _default_choice()


def unreadable_line(*, owner: bool | None = None) -> str:
    """The plain sentence when this process reads the owner's copy and it
    cannot be read, else "". Never raises."""
    try:
        choice("mail", owner=owner)
    except AccountsUnreadable as e:
        return str(e)
    except Exception:
        pass
    return ""


def choice(kind: str, *, owner: bool | None = None, config_path=None) -> dict:
    """{"backend", "account"} this process reads for `kind`: the owner's
    copy in an owner process (`graph` and no account when it keeps none),
    ea-config.json in any other. Raises AccountsUnreadable when the owner's
    copy is there and cannot be read."""
    owner = is_owner() if owner is None else owner
    return dict((_owner_doc() if owner else resident_choice(config_path))[kind])


def configured(kind: str, *, owner: bool | None = None, config_path=None) -> str:
    """The backend this process reads for `kind` ("mail" or "calendar"):
    the owner's copy in an owner process, ea-config.json in any other, or
    the default when the copy, the block or the value is missing or not one
    of KNOWN. Raises AccountsUnreadable as choice does."""
    return choice(kind, owner=owner, config_path=config_path)["backend"]


def account(kind: str, *, owner: bool | None = None, config_path=None) -> str:
    """The Google account a gmail or google backend reads, as this process
    reads the choice (for the calendar, the Gmail account when none is named
    for it); for a resident process with none named, the address
    in user-profile.json. "" when none is known. Raises AccountsUnreadable
    as choice does."""
    owner = is_owner() if owner is None else owner
    acct = choice(kind, owner=owner, config_path=config_path)["account"]
    if not acct and kind == "calendar":
        mail = choice("mail", owner=owner, config_path=config_path)
        acct = mail["account"] if mail["backend"] == "gmail" else ""
    if acct or owner:
        return acct
    try:
        ea_config = _mod("ea_config")
        cfg = Path(config_path or ea_config.CONFIG_FILE)
        prof = json.loads((cfg.parent / "user-profile.json").read_text())
        return _mod("institution").own_address(prof)
    except Exception:
        return ""


def disagreements(config_path=None) -> list[str]:
    """Sentences for each way ea-config.json and the owner's copy differ,
    for the doctor (an owner process). [] when they agree, or when the
    owner keeps no copy and ea-config.json names only the defaults."""
    resident = resident_choice(config_path)
    doc, err = owner_choice()
    if err:
        return [f"{err}; owner processes read no mail and no main calendar until it is fixed"]
    out = []
    owner = doc or _default_choice()
    for kind in KNOWN:
        r, o = resident[kind], owner[kind]
        if r["backend"] != o["backend"]:
            where = "the owner's accounts.json" if doc else "no owner copy, so the default"
            out.append(f'{kind}.backend is "{r["backend"]}" in ea-config.json but '
                       f'"{o["backend"]}" for owner processes ({where}); intake and '
                       f"ledger_sync read {NAMES.get(o['backend'], o['backend'])}")
        elif r["account"] and o["account"] and r["account"] != o["account"]:
            out.append(f"{kind}.account differs between ea-config.json and the owner's "
                       f"accounts.json; owner processes read the account in accounts.json")
    return out


def is_wired(kind: str, value: str) -> bool:
    return value in WIRED.get(kind, ())


def _client(kind: str):
    value = configured(kind)
    return _CLIENTS[kind][value if is_wired(kind, value) else DEFAULT]()


# The shared inbox and Sent Items listings (mail_snapshot), set by
# share_tick_reads in the entry point of a scheduled reader; empty in
# every other process.
_SHARED: dict = {}


def share_tick_reads(max_age: float) -> bool:
    """Share this process's inbox and Sent Items window reads with the
    other scheduled readers (mail_snapshot): from now on mail() wraps its
    client in mail_snapshot.SharedReads, which takes a listing up to
    `max_age` seconds old. False, and mail() stays as it was, where no
    listing can be kept: a resident process, or no owner-private directory
    that passes the owner checks."""
    snap = _mod("mail_snapshot")
    store = snap.Store.default()
    if store is None:
        return False
    _SHARED.update(max_age=float(max_age), store=store)
    return True


def with_shared_reads(client):
    """`client`, a mail client this process took from mail(), wrapped in
    mail_snapshot.SharedReads once share_tick_reads has run; else `client`
    itself. For a module that took its client at import, before its entry
    point turned sharing on."""
    if not _SHARED or isinstance(client, _mod("mail_snapshot").SharedReads):
        return client
    picked = choice("mail")
    if not is_wired("mail", picked["backend"]):
        picked = {"backend": DEFAULT, "account": picked["account"]}
    return _mod("mail_snapshot").wrap(client, picked, **_SHARED)


def mail():
    """The mail client of the configured backend (graph_client for graph),
    wrapped in mail_snapshot.SharedReads after share_tick_reads."""
    return with_shared_reads(_client("mail"))


def calendar():
    """The calendar client of the configured backend (graph_client for
    graph)."""
    return _client("calendar")


NAMES = {"graph": "Microsoft 365 (Outlook)", "gmail": "Gmail",
         "google": "Google Calendar", "macos": "this Mac's own accounts"}


def unwired_message(kind: str, value: str) -> str:
    """The doctor's sentence for a backend that is not wired."""
    what = "mail" if kind == "mail" else "calendars"
    wired = " or ".join(f'{NAMES[w]} ("{w}")' for w in WIRED[kind])
    return (f'{kind}.backend is "{value}", but Tacitus cannot read {what} from '
            f"{NAMES.get(value, value)} yet. It reads {what} through {wired}; with this "
            f'value it reads {NAMES[DEFAULT]} ("{DEFAULT}"), so this install still needs a '
            f"Microsoft sign-in and reads nothing from {NAMES.get(value, value)}.")


def doctor_rows(backends: dict) -> list[dict]:
    """The doctor's rows for mail.backend and calendar.backend, from
    `backends` as native_accounts.backends gives them: {"status", "name",
    "detail", "fix"}."""
    rows = []
    for kind in ("mail", "calendar"):
        value = backends.get(kind) or DEFAULT
        name = f"{kind} backend"
        if is_wired(kind, value):
            rows.append({"status": "PASS", "name": name,
                         "detail": f"{value}: {NAMES.get(value, value)}", "fix": ""})
        else:
            rows.append({"status": "FAIL", "name": name,
                         "detail": unwired_message(kind, value),
                         "fix": f'set {kind}.backend to "{DEFAULT}" in ~/.ea/config/ea-config.json '
                                f"(on a Mac, also in the backend block of "
                                f"~/.ea-private/native-accounts.json)"})
    return rows


def _reads() -> dict | None:
    """What this process reads for each kind, None when it reads nothing."""
    try:
        return {k: choice(k) for k in KNOWN}
    except AccountsUnreadable:
        return None


def write_owner_choice(doc: dict) -> Path:
    """Write the owner's copy of the choice ({kind: {"backend", "account"}},
    unknown values as the default) to <private dir>/accounts.json, 0600,
    through the owner checks. Returns the path."""
    path = owner_file()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    clean = {kind: _block(kind, (doc or {}).get(kind)) for kind in KNOWN}
    _mod("owner_trust").write_owner_file(path, json.dumps(clean, indent=2) + "\n")
    return path


def main(argv=None) -> int:
    """show: both copies and what this process reads. set: write the
    owner's copy (an owner process only); ea-config.json is the resident's
    copy, which setup writes beside it."""
    import argparse
    import sys
    ap = argparse.ArgumentParser(description="Where mail and calendars come from.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("show")
    s = sub.add_parser("set", allow_abbrev=False)
    s.add_argument("--mail", choices=KNOWN["mail"], required=True)
    s.add_argument("--mail-account", default="")
    s.add_argument("--calendar", choices=KNOWN["calendar"], default=None)
    s.add_argument("--calendar-account", default="")
    a = ap.parse_args(argv)
    if a.cmd == "show":
        doc, err = owner_choice()
        print(json.dumps({"resident_copy": resident_choice(), "owner_copy": doc,
                          "owner_copy_error": err, "owner_process": is_owner(),
                          "this_process_reads": _reads(),
                          "disagreements": disagreements() if is_owner() else []}, indent=1))
        return 0
    if not is_owner():
        print("accounts.py set writes the owner's copy: run it as the owner, not as the "
              "assistant's user.", file=sys.stderr)
        return 2
    current, err = owner_choice()
    if err and not a.calendar:
        print(f"{err}, so the calendar it names is not known: give --calendar too.", file=sys.stderr)
        return 2
    current = current or _default_choice()
    cal = {"backend": a.calendar or current["calendar"]["backend"],
           "account": a.calendar_account or current["calendar"]["account"]}
    try:
        path = write_owner_choice({"mail": {"backend": a.mail, "account": a.mail_account},
                                   "calendar": cal})
    except _mod("owner_trust").OwnerTrustError as e:
        print(f"Not written: {e}", file=sys.stderr)
        return 1
    print(f"Wrote {path}. Set the same values in ea-config.json (mail.backend, mail.account, "
          f"calendar.backend, calendar.account) so the assistant's own view matches.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
