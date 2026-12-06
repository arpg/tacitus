"""The accounts seam: where intake and the other readers get their mail and
calendar client.

    import accounts
    graph = accounts.mail()          # the mail client
    cal = accounts.calendar()        # the calendar client

Each call returns the client of the backend ea-config.json names
(`mail.backend`, `calendar.backend`; docs/macos-native-accounts.md, "The
three settings"). Today one backend is wired, `graph`, and for it both calls
return the `graph_client` module itself: the very object `import
graph_client` gives, imported at the moment of the call. So a caller that
used `import graph_client as graph` and now uses `graph = accounts.mail()`
holds the same object, reaches Microsoft through the same function
(graph_client._http, which sends through the Graph gate when it is
installed), and sees the same exception when the import fails: a
PermissionError for a resident process under mail mediation, whose token
read at import is refused, so the caller's own fallback to the mediator runs
as before.

A value that is not wired (`gmail`, `google`, `macos`) gives the `graph`
client, which is what every reader did before the seam with any value, and
the doctor fails it with a sentence that says what is wired
(`unwired_message`). A value outside the known choices reads as the default,
as ea_config.get_backends reads it.

The value comes from ea-config.json, which the resident can write. While
`graph` is the only wired backend no value changes what a process reads. A
second wired backend has to take an owner process's choice from the
owner-private file instead (native_accounts.backends lays it over), so that
the resident cannot move the owner's intake to another account.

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
(`{"emailAddress": {"address", "name"}}`), `toRecipients` and
`ccRecipients` (lists of the same), `receivedDateTime` and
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
  where the account has none. Weekly.
- get_graph_teams_chats(days_back=1) -> list[chat] | None. Recent chats in
  the teams-dms plugin's shape; None when the account has no chat.
- get_message_full(message_id) -> message, with `body`. The mail gate.
- get_conversation_messages(conversation_id, top=50) -> (list[message],
  truncated: bool). The thread, oldest first. The mail gate.
- get_attachments(message_id) -> list[dict]. Each attachment's `id`,
  `name`, `contentType`, `size`, `isInline` and, for a small file,
  `contentBytes` (base64). The mail gate.
- download_attachment(message_id, attachment_id) -> bytes. The mail gate.
- graph_get(endpoint, params=None) -> dict. ledger_sync's reads, in Graph
  paths: "/me/mailFolders/inbox" ({"id"}), "/me/messages/{id}"
  ({"parentFolderId"}, an HTTPError with status 404 when the id is gone)
  and "/me/messages" with a `conversationId eq '<id>'` filter
  ({"value": [{"id", "parentFolderId", "isDraft", "receivedDateTime"}]}).
  A second backend answers these three paths or gives ledger_sync named
  functions in their place.
- throttled_calls() -> int. How many calls in this process the service
  refused for rate; ledger_sync backs off on a rise.

Calendar (`accounts.calendar()`):

- get_calendar_view(start=None, end=None, days_ahead=14) -> list[event].
  Every event that overlaps the window (start defaults to now, end to start
  plus `days_ahead`), recurring ones expanded, in start order.
- get_working_hours() -> dict. `{"daysOfWeek", "startTime", "endTime",
  "timeZone": {"name"}}`, or {} when the account keeps none.
"""
from __future__ import annotations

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
    "graph_get": (("endpoint", "params="), "dict"),
    "throttled_calls": ((), "int"),
}

CALENDAR_CONTRACT = {
    "get_calendar_view": (("start=", "end=", "days_ahead="), "list[event]"),
    "get_working_hours": ((), "dict"),
}

# The backends each setting can name (ea_config.BACKEND_CHOICES) and the
# ones wired to a client.
KNOWN = {"mail": ("graph", "gmail", "macos"), "calendar": ("graph", "google", "macos")}
WIRED = {"mail": ("graph",), "calendar": ("graph",)}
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


_CLIENTS = {"mail": {"graph": _graph}, "calendar": {"graph": _graph}}


def configured(kind: str) -> str:
    """The backend ea-config.json names for `kind` ("mail" or "calendar"),
    or the default when the file, the block or the value is missing or not
    one of KNOWN. Never raises."""
    try:
        try:
            import ea_config
        except ModuleNotFoundError:
            from preprocessor import ea_config
        value = ea_config.get_backends().get(kind)
    except Exception:
        return DEFAULT
    return value if value in KNOWN.get(kind, ()) else DEFAULT


def is_wired(kind: str, value: str) -> bool:
    return value in WIRED.get(kind, ())


def _client(kind: str):
    value = configured(kind)
    return _CLIENTS[kind][value if is_wired(kind, value) else DEFAULT]()


def mail():
    """The mail client of the configured backend (graph_client for graph)."""
    return _client("mail")


def calendar():
    """The calendar client of the configured backend (graph_client for
    graph)."""
    return _client("calendar")


NAMES = {"graph": "Microsoft 365 (Outlook)", "gmail": "Gmail",
         "google": "Google Calendar", "macos": "this Mac's own accounts"}


def unwired_message(kind: str, value: str) -> str:
    """The doctor's sentence for a backend that is not wired."""
    what = "mail" if kind == "mail" else "calendars"
    return (f'{kind}.backend is "{value}", but Tacitus cannot read {what} from '
            f"{NAMES.get(value, value)} yet. Today it reads mail and calendars only "
            f'through {NAMES[DEFAULT]} ("{DEFAULT}"), so this install still needs a '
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
