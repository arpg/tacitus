#!/usr/bin/env python3
"""
Sync the obligations ledger with Outlook inbox state.

When the user manually archives an email from their inbox (via Outlook,
mobile, etc.), this script detects the change and marks the corresponding
ledger item as completed. The inbox is treated as an alternate completion
signal: if you moved it out, you handled it.

This behavior is controlled by the `inbox_as_completion` block of the
autonomy tiers (the owner's own copy, autonomy_tiers.py; the cron reads
nothing from ~/.ea/config/autonomy-tiers.json). When enabled (default), archiving
an email closes the ledger item. When disabled, ledger items stay open
regardless of inbox state.

Arbitration, three outcomes per row (only the first one closes):

  ARCHIVED  the mail is demonstrably out of the inbox -> close.
  IN_INBOX  the mail is demonstrably in the inbox -> defer, and heal the
            stored source_message_id if Outlook has rewritten it.
  UNKNOWN   the stored id is dead and the conversation cannot be
            re-resolved, or Graph errored -> defer and report. A row the
            sync cannot adjudicate is never closed. On a Mac's own mail an
            id names one message wherever it is moved, so an id that no
            mailbox holds is UNKNOWN and the conversation is not asked.

An archive closes the rows the inbox detectors write (ids starting
response-, priority-, sched-, thread-: one row per mail that asks for
something), where archiving the mail is the user's answer. Intake's other
mail rows (task-, deadline-, kept-: mail that owes work or carries a date)
are read with the thread: when the user wrote in it after the mail came
and then archived it, that pair closes the row (signal
replied_and_archived); the archive alone is put to him as a proposal. Every
other row is work the EA tracks (a task from a conversation, a follow-up),
linked to its thread as evidence; the user archives that mail once he has
handed it over, so an archive says nothing about such a row. Evidence
(closure_scrubber) or the user closes it. Such rows are still checked, to
heal their message ids, and reported as held.

Among detector rows, an archive closes a row only when it can be the
user's answer to that row. A row the sync has never seen with its mail in the inbox, whose
thread was last changed before the row was created, was attached to mail
already archived (a task from a conversation, linked to an old thread for
context): that archive predates the obligation, so it defers. When the
timing cannot be read, the archive closes as before. A row reopened after an
archive closed it (metadata `archive_not_evidence`, set by `ledger.py
update --status open`) is never closed by an archive again.

The EA's own moves never count: graph_client records every move it makes
(ea_moves), and a row whose mail the EA moved during its life defers. The
close itself goes through the closure policy (closure.settle, signal
user_archived), one row per mail: a sibling whose own mail is still in the
inbox is a separate ask and stays open.

Rows the candidate SELECT declines outright (future snooze_until, future
follow_up_after, plugin-sourced) are not adjudicated at all: the system
itself moved that mail out of the inbox, so its absence carries no
information about the user.

A row that waits on someone (type `waiting`) comes back to the do-list when
anyone but the user writes on its thread after the wait began
(wake_waiting), as a `response_needed` row.

A check that meets HTTP 429 from Graph makes the next three checks skip
(retry_policy.TickBackoff, state in ~/.ea/state/tick-backoff.json).

The mail client is accounts.mail(): graph_client on Outlook, a
gmail_backend.GmailBackend on Gmail. The sync reads it through three named
functions of the accounts contract (get_folder, get_message_fields,
get_conversation_fields), which on Outlook make the Graph calls the sync made
itself before. On Gmail the inbox is the INBOX label, a message id survives
a label change (a 404 means the mail is gone, and the thread is asked), and
no message carries a change time, so the archive-predates-row test finds no
time and lets the archive count.

How the sync reads the mailbox (the owner's setting `reads`)
------------------------------------------------------------

per-row   Each candidate row's own read, every run: its message, and its
          thread when the stored id is gone. About one and a quarter
          requests a row; nearly every answer is the one of 15 minutes
          before.
listing   One listing of the whole inbox (get_inbox_index: every message
          by id and thread, and the count the folder reports) answers the
          rows first, and each row's own read is made only where an answer
          can change something (plan_row):
            LISTED  the row's stored id is in the inbox: IN_INBOX with that
                    id, what its own read would say.
            SKIP    neither the id nor any mail of the row's thread is in
                    the inbox, and no answer about mail out of the inbox can
                    change the row (answer_can_matter_out_of_inbox): work
                    the EA tracks, a row reopened after an archive closed
                    it, a row whose mail left before it existed and has
                    not been back. Every answer the read could give leaves
                    such a row as it is, so the read is not made.
            READ    every other row: its own read, as per-row makes it.
          The listing is used only when it is whole: its length is the
          folder's own count and every id is plain and listed once; any
          other listing, or one that fails, makes the run a per-row run.
          Once a day (FULL_PASS_HOURS) a run reads every row as per-row
          does and compares.
shadow    per-row decides; after it the listing is read and the plan it
          gives each row is compared with what the row's own read found.
          The default, so an install runs both side by side before the
          listing decides anything.

A comparison counts a row where the two disagree: a LISTED row whose own
read did not find its id in the inbox, or a SKIP row whose own read found
its mail in the inbox or changed the row. The record (RECORD_FILE in the
owner-private directory, counts and row ids only) keeps each day's runs,
rows, plans, disagreements and requests; the weekly closing line on Home
carries the week's count (closure_scorecard.sync_line).

Usage:
  python ledger_sync.py check   # cron calls this every 15 min
  python ledger_sync.py status  # show what would be closed
  python ledger_sync.py reads [--set per-row|shadow|listing]   # the setting and the last days
"""

import argparse
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import release_packages  # noqa: E402,F401  (this release's pinned packages first, docs/updates.md)
import ledger as ledger_mod
import closure  # noqa: E402
import ea_moves  # noqa: E402
import own_mail  # noqa: E402
import owner_trust as _owner_trust  # noqa: E402

EA_DIR = _owner_trust.ea_dir()
AUTONOMY_FILE = EA_DIR / "config" / "autonomy-tiers.json"

# Inbox states a candidate row can be in. ARCHIVED is the ONLY one that
# closes; the other two defer. "unknown" exists because a Graph 404 does
# not mean "the user archived it": Outlook changes a message id on every
# folder move, so a 404 is equally consistent with a snooze or wake that
# just put the mail back in front of the user.
IN_INBOX = "in_inbox"
ARCHIVED = "archived"
UNKNOWN = "unknown"


def _plain(value) -> bool:
    """A ledger row is resident state: an id read from one goes into a
    Graph path only when it is a plain mail id (mail_mediation.is_plain_id)."""
    try:
        import mail_mediation as _mm
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import mail_mediation as _mm
    return _mm.is_plain_id(value)

# Candidate predicate, shared by `check` and `status` and importable by
# tests, so a change here cannot pass a test that inlined its own copy.
#
# Guards, in order:
#   * status: active rows only.
#   * snoozed rows with a FUTURE snooze_until are opted out: archiving a
#     snoozed email is part of the snooze flow, so closing on archive
#     would defeat the snooze.
#   * follow_up_after in the FUTURE is opted out for the same reason: the
#     follow-up flow archives the mail and then parks the row for a later
#     date, so the archive is the system's own doing, not a completion
#     signal. The predicate is deliberately identical to
#     ledger.resurrect_due_follow_ups so the two never disagree about
#     when a follow-up is due.
#   * no source (NULL or blank, ledger.CORE_ROW_SQL): main-EA rows only.
#     source_message_id semantics here
#     are Outlook-specific (Graph checks the owner's Outlook inbox) and
#     plugin rows may use other id namespaces. Each plugin handles its
#     own lifecycle, which is why the sibling co-close in cmd_check
#     carries the same core-row predicate.
CANDIDATE_WHERE = """
        (
            status IN ('open', 'follow_up')
            OR (status = 'snoozed'
                AND (snooze_until IS NULL OR snooze_until <= datetime('now')))
        )
        AND (follow_up_after IS NULL OR follow_up_after <= date('now'))
        AND source_message_id IS NOT NULL
        AND source_message_id != ''
        AND (source IS NULL OR source = '')
"""

CANDIDATE_SQL = f"""
    SELECT id, description, source_message_id, last_action, conversation_id,
           created_at, metadata, from_email
    FROM ledger
    WHERE {CANDIDATE_WHERE}
"""


def candidate_rows(db) -> list:
    """Rows ledger_sync is allowed to reconcile against the inbox."""
    return db.execute(CANDIDATE_SQL).fetchall()


_GRAPH = None

# The mail reads the sync makes, counted per call (_Counted): each call
# counts as one request (Gmail's get_folder takes the sign-in and makes none), but
# get_inbox_index, which says how many it made.
COUNTED = frozenset({"get_folder", "get_message_fields", "get_conversation_fields",
                     "get_inbox_index"})
_REQUESTS = [0]


class _Counted:
    """The mail client, with each call of a read in COUNTED added to
    _REQUESTS; everything else is the client's own."""

    __slots__ = ("_client",)

    def __init__(self, client):
        self._client = client

    def __getattr__(self, name):
        attr = getattr(self._client, name)
        if name not in COUNTED or not callable(attr):
            return attr

        def call(*args, **kwargs):
            _REQUESTS[0] += 1
            out = attr(*args, **kwargs)
            if name == "get_inbox_index" and isinstance(out, dict):
                try:
                    _REQUESTS[0] += max(0, int(out.get("requests") or 1) - 1)
                except (TypeError, ValueError):
                    pass
            return out
        return call


def _graph():
    """The mail client (accounts.mail(): graph_client on the graph
    backend), imported lazily, its reads counted (_Counted).

    At module scope the import makes ledger_sync unimportable for tests
    and for any ea-bot-side caller under mail mediation (the MSAL cache is
    owner-owned, so the import itself raises PermissionError). Deferring it
    keeps the SQL half of this module loadable everywhere.
    """
    global _GRAPH
    if _GRAPH is None:
        import accounts
        _GRAPH = accounts.mail()
    return _Counted(_GRAPH)


def _load_env():
    """Fill in the Graph settings and secrets not already in the environment:
    secrets by the owner_trust rule, settings from ~/.ea/.env as data (only
    owner_trust.DOTENV_SETTING_KEYS; the file is the resident's)."""
    try:
        import owner_trust
    except ImportError:
        from preprocessor import owner_trust
    owner_trust.load_owner_env()


# What the source mail can do to close its row (`close_on` in the
# inbox_as_completion block): be read in the inbox, be moved out of it
# (archived or filed) or be deleted. Without `close_on`, `enabled` means the
# mail leaving the inbox, either way, as it always has.
CLOSE_SIGNALS = ("read", "moved", "deleted")
LEFT_INBOX = frozenset({"moved", "deleted"})


def close_on_of(block) -> frozenset:
    """The mail states that close a row, from an inbox_as_completion block."""
    block = block if isinstance(block, dict) else {}
    named = block.get("close_on")
    if isinstance(named, list):
        return frozenset(s for s in named if s in CLOSE_SIGNALS)
    return LEFT_INBOX if block.get("enabled", True) else frozenset()


def _inbox_completion_block() -> dict | None:
    """The inbox_as_completion block of the autonomy tiers: the owner's own
    tiers in an owner process (the cron), never the copy in resident space.
    {} when there are no tiers (the default), None when they cannot be read."""
    if _owner_trust.is_owner_process():
        try:
            import autonomy_tiers
        except ModuleNotFoundError:  # imported as preprocessor.<mod>
            from preprocessor import autonomy_tiers
        try:
            if autonomy_tiers.read_store() is None and not AUTONOMY_FILE.exists():
                return {}
            config = autonomy_tiers.owner_load()
        except Exception as e:
            print(f"ledger_sync: the owner's tiers are unreadable ({str(e)[:120]}); "
                  "inbox-as-completion is off this run", file=sys.stderr)
            return None
        return config.get("inbox_as_completion") or {}
    if not AUTONOMY_FILE.exists():
        return {}
    return json.loads(AUTONOMY_FILE.read_text()).get("inbox_as_completion") or {}


def _close_on() -> frozenset:
    block = _inbox_completion_block()
    return frozenset() if block is None else close_on_of(block)


def _inbox_as_completion_enabled() -> bool:
    """Check if inbox-as-completion is enabled in the autonomy tiers: any
    mail state closes a row."""
    return bool(_close_on())


def _left_how(message_id) -> str:
    """"deleted" when the mail is in Deleted Items (Trash on Gmail), else
    "moved". A read that fails reads "moved", as the archive it was taken for."""
    try:
        mail = _graph()
        folder = mail.get_message_fields(message_id, ("parentFolderId",)).get("parentFolderId")
        return "deleted" if folder and folder == mail.get_folder("deleteditems")["id"] else "moved"
    except Exception:
        return "moved"


def _is_read(message_id) -> bool | None:
    """Whether the mail is read; None when the read fails."""
    try:
        return bool(_graph().get_message_fields(message_id, ("isRead",)).get("isRead"))
    except Exception:
        return None


def _get_inbox_folder_id() -> str:
    """Get the actual folder ID for the inbox."""
    return _graph().get_folder("inbox")["id"]


def _conversation_inbox_state(conversation_id: str,
                              inbox_id: str) -> tuple[str, str | None]:
    """Re-resolve a stale message id through its conversation.

    Outlook rewrites a message's id on every folder move and nothing writes
    the new id back to the ledger, so a stored source_message_id goes stale
    the first time the message is archived, snoozed or woken. Asking the
    conversation instead of the dead id answers the question that actually
    matters: is ANY live message of this thread still in the inbox?

    Same recovery pattern as graph_client._resolve_latest_in_conversation
    (used by create-reply for the identical staleness class), extended to
    carry parentFolderId so the answer is a folder, not just an id.

    Returns (state, live_id). UNKNOWN means "could not tell", never
    "archived".
    """
    if not conversation_id or "'" in conversation_id:
        # No thread to ask, or an id that cannot be safely quoted into an
        # OData filter. Either way: unknown, not archived.
        return (UNKNOWN, None)
    try:
        found = _graph().get_conversation_fields(
            conversation_id, ("id", "parentFolderId", "isDraft", "receivedDateTime"), top=25)
    except Exception:
        return (UNKNOWN, None)
    msgs = [m for m in (found or []) if not m.get("isDraft")]
    if not msgs:
        # The thread is not resolvable at all. It may have been hard
        # deleted, or the query may have failed silently. Not evidence of
        # a user archive.
        return (UNKNOWN, None)
    # Graph won't reliably $orderby alongside a conversationId $filter, so
    # sort client-side.
    msgs.sort(key=lambda m: m.get("receivedDateTime", ""), reverse=True)
    for m in msgs:
        if m.get("parentFolderId") == inbox_id:
            return (IN_INBOX, m.get("id"))
    return (ARCHIVED, msgs[0].get("id"))


def _message_inbox_state(message_id: str, inbox_id: str,
                         conversation_id: str = "") -> tuple[str, str | None, str]:
    """Where does this ledger row's mail live right now?

    Returns (state, live_id, note). `live_id` is the message's current
    Outlook id when we managed to re-resolve it, so the caller can heal the
    stored source_message_id. `note` is a short diagnostic for the UNKNOWN
    case.
    """
    import requests as req
    if not _plain(message_id):
        return (UNKNOWN, None, "the stored id is not a plain mail id")
    try:
        data = _graph().get_message_fields(message_id, ("parentFolderId",))
        if data.get("parentFolderId") == inbox_id:
            return (IN_INBOX, message_id, "")
        return (ARCHIVED, message_id, "")
    except req.exceptions.HTTPError as e:
        code = getattr(e.response, "status_code", None) if e.response is not None else None
        if code == 404 and closure.mail_is_the_macs():
            # A Message-ID stays the same on a move. What else is in the
            # thread is another message, and its sender chose the thread.
            return (UNKNOWN, None, "no mailbox that is read holds the mail")
        if code == 404:
            # The stored id is dead. It does NOT follow that the user
            # archived the mail: snooze and wake-snoozed both move the
            # message and both mint a fresh id. Ask the conversation.
            state, live_id = _conversation_inbox_state(conversation_id, inbox_id)
            if state == UNKNOWN:
                note = ("stale source_message_id (404) and conversation "
                        "could not be re-resolved"
                        if conversation_id else
                        "stale source_message_id (404) and row has no "
                        "conversation_id to re-resolve through")
                return (UNKNOWN, None, note)
            return (state, live_id, "")
        return (UNKNOWN, None, f"graph HTTP {code}")
    except Exception as e:
        return (UNKNOWN, None, f"{type(e).__name__}")


def _check_message_in_inbox(message_id: str, inbox_id: str,
                            conversation_id: str = "") -> bool | None:
    """Tri-state wrapper kept for callers that only want the boolean.

    True = still in inbox, False = archived/moved out, None = cannot tell.
    None NEVER closes.
    """
    state, _, _ = _message_inbox_state(message_id, inbox_id, conversation_id)
    if state == IN_INBOX:
        return True
    if state == ARCHIVED:
        return False
    return None


def _heal_source_message_id(entry_id: str, live_id: str) -> None:
    """Write a re-resolved Outlook id back onto the ledger row.

    Without this the row 404s again on every subsequent pass. Touches only
    source_message_id: last_action carries closure provenance and
    updated_at feeds staleness ranking, so neither is disturbed by what is
    really a pointer repair.
    """
    try:
        ledger_mod.patch(entry_id, {"source_message_id": live_id}, actor="code:ledger_sync",
                         verb="heal-id", touch=False)
    except Exception:
        pass  # Best effort: a failed heal costs one extra 404 next pass.


DETECTOR_PREFIXES = ledger_mod.DETECTOR_PREFIXES


def _moved_by_ea(msg_id: str, live_id: str, created_at, raw_metadata=None) -> bool:
    """True when the EA's own move took this mail out of the inbox during
    the row's life (ea_moves, recorded by graph_client on every move) and
    the mail has not been seen back in the inbox since."""
    try:
        cleared = str(_metadata(raw_metadata).get("ea_move_cleared") or "")
        return ea_moves.moved_out_by_ea([msg_id, live_id], since=str(created_at or ""),
                                        after=cleared) is not None
    except Exception:
        return False


def _clear_ea_move(entry_id: str, msg_id: str, live_id: str, created_at, raw_metadata) -> bool:
    """The mail is in the inbox again after an EA move took it out: a later
    absence is the user's own doing, so that move stops counting. True when
    it wrote."""
    try:
        hit = ea_moves.moved_out_by_ea([msg_id, live_id], since=str(created_at or ""),
                                       after=str(_metadata(raw_metadata).get("ea_move_cleared") or ""))
    except Exception:
        hit = None
    if hit:
        return _set_metadata(entry_id, raw_metadata, ea_move_cleared=hit.get("ts", ""))
    return False


def archive_closes(entry_id: str) -> bool:
    """Whether an archive of its mail can close this row: detector rows only."""
    return ledger_mod.is_detector_row(entry_id)


# An archive this long before the row's creation still counts as after
# it: a detector can see the mail in the inbox and write the row a moment
# later, and the two clocks are not the same clock.
PREDATE_MARGIN_S = 120


def archive_heard(entry_id: str) -> bool:
    """An archive of this row's mail is evidence about the row: intake made
    the row from that mail (a detector row, or a task-, deadline- or kept-
    row). Never a row the EA or the owner wrote and linked to a thread."""
    return ledger_mod.row_origin(entry_id) != ledger_mod.ORIGIN_WORK


_SENT_FOLDER: list = []


def _sent_folder_id() -> str:
    if not _SENT_FOLDER:
        try:
            _SENT_FOLDER.append(_graph().get_folder("sentitems").get("id") or "")
        except Exception:
            return ""
    return _SENT_FOLDER[0]


def _went_to(m: dict, address: str) -> bool:
    """Whether `m` is the user's sent copy of a message to `address`."""
    to = {str(((p or {}).get("emailAddress") or {}).get("address") or "").strip().lower()
          for f in ("toRecipients", "ccRecipients") for p in m.get(f) or []}
    address = (address or "").strip().lower()
    return m.get(own_mail.SENT_COPY) is True and bool(address) and address in to


def _user_wrote_after(message_id: str, conversation_id: str, created_at, asker: str = "") -> str:
    """When the user last wrote in this row's thread after the row's mail
    arrived (a reply, a forward to whoever does the work), or "". The mail's
    own arrival is the clock, so a reply sent before intake made the row
    counts; when the mail cannot be found among the thread's messages the
    row's creation is. "" also when Graph cannot say. On a Mac's own mail
    anyone can put a message in the thread, so what counts there is a sent
    copy (own_mail.SENT_COPY) that went to `asker`, the row's from_email."""
    if not conversation_id or "'" in conversation_id:
        return ""
    sent_id = _sent_folder_id()
    if not sent_id:
        return ""
    macs = closure.mail_is_the_macs()
    try:
        found = _graph().get_conversation_fields(
            conversation_id, ("id", "parentFolderId", "isDraft", "receivedDateTime", "sentDateTime",
                              *(("from", "toRecipients", "ccRecipients") if macs else ())),
            top=50)
    except Exception:
        return ""
    msgs = [m for m in (found or []) if not m.get("isDraft")]
    since = next((m.get("receivedDateTime") or "" for m in msgs if m.get("id") == message_id), "")
    if not since:
        created = _parse_ts(created_at)
        since = created.strftime("%Y-%m-%dT%H:%M:%SZ") if created else ""
    if not since:
        return ""
    own = [m.get("sentDateTime") or "" for m in msgs
           if m.get("parentFolderId") == sent_id and (m.get("sentDateTime") or "") > since
           and (not macs or _went_to(m, asker))]
    return max(own) if own else ""


def _metadata(raw) -> dict:
    try:
        data = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _set_metadata(entry_id: str, raw_metadata, **fields) -> bool:
    """Merge fields into the row's metadata as it stands now (ledger.patch,
    so a key another writer set since the row was read is kept). The row
    as read first skips a write that would change nothing. Best effort.
    True when a write was made (or tried)."""
    meta = _metadata(raw_metadata)
    if all(meta.get(k) == v for k, v in fields.items()):
        return False
    try:
        ledger_mod.patch(entry_id, meta=fields, actor="code:ledger_sync", verb="mail-sync",
                         touch=False)
    except Exception:
        pass
    return True


def _mark_inbox_seen(entry_id: str, raw_metadata) -> bool:
    """Record that the row's mail has been in the inbox during its life, so
    a later archive is the user's answer. True when it wrote."""
    return _set_metadata(entry_id, raw_metadata, inbox_seen=True)


def _parse_ts(value) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def _thread_last_modified(message_id: str, conversation_id: str) -> datetime | None:
    """The latest lastModifiedDateTime of the row's message and its thread,
    or None when Graph gives none. A move out of the inbox changes it."""
    stamps = []
    if not _plain(message_id):
        return None
    try:
        d = _graph().get_message_fields(message_id, ("lastModifiedDateTime",))
        stamps.append(_parse_ts(d.get("lastModifiedDateTime")))
    except Exception:
        pass
    if conversation_id and "'" not in conversation_id:
        try:
            found = _graph().get_conversation_fields(
                conversation_id, ("lastModifiedDateTime",), top=25)
            stamps += [_parse_ts(m.get("lastModifiedDateTime")) for m in found or []]
        except Exception:
            pass
    stamps = [t for t in stamps if t is not None]
    return max(stamps) if stamps else None


def _archive_predates_row(entry_id: str, message_id: str, conversation_id: str,
                          created_at, raw_metadata, writes: list | None = None) -> bool:
    """True only on evidence that the mail left the inbox before the row
    existed: the sync never saw it in the inbox for this row, and nothing in
    the thread changed after the row was created. The finding is kept, since
    a later unrelated touch of the thread (a mailbox-wide change) would make
    the old archive look new; the thread's return to the inbox ends it.
    A write it makes is named in `writes`, when given."""
    meta = _metadata(raw_metadata)
    if meta.get("archive_not_evidence"):
        return True  # reopened after an archive closed it: the archive was not the answer
    if meta.get("inbox_seen"):
        return False
    if meta.get("archived_before_row"):
        return True
    created = _parse_ts(created_at)
    if created is None:
        return False
    last = _thread_last_modified(message_id, conversation_id)
    if last is None or (created - last).total_seconds() <= PREDATE_MARGIN_S:
        return False
    if (_set_metadata(entry_id, raw_metadata,
                      archived_before_row=last.strftime("%Y-%m-%dT%H:%M:%SZ"))
            and writes is not None):
        writes.append("archived_before_row")
    return True


# ── The inbox listing and each row's plan ─────────────────────────────

LISTED, READ, SKIP = "listed", "read", "skip"


def answer_can_matter_out_of_inbox(entry_id: str, raw_metadata) -> bool:
    """Whether any answer about this row's mail, once it is out of the
    inbox, can change the row. False for the rows cmd_check leaves alone
    whatever that answer is (ARCHIVED or UNKNOWN; IN_INBOX cannot be the
    answer for mail out of the inbox):

    - work the EA tracks (not archive_heard): an archive is held, unknown
      is reported, and neither writes;
    - a row reopened after an archive closed it (archive_not_evidence):
      _archive_predates_row says True at once, and it never goes away;
    - a row whose mail left the inbox before it existed and has not been
      seen there since (archived_before_row without inbox_seen): the same,
      until the mail is back in the inbox, which the listing shows.

    The metadata is the row as the run read it, as cmd_check reads it."""
    if not archive_heard(entry_id):
        return False
    meta = _metadata(raw_metadata)
    if meta.get("archive_not_evidence"):
        return False
    if meta.get("archived_before_row") and not meta.get("inbox_seen"):
        return False
    return True


class InboxIndex:
    """get_inbox_index's answer, checked: usable only when whole (`note`
    says why not)."""

    def __init__(self, raw):
        self.ids: set = set()
        self.conversations: set = set()
        self.folder_id = ""
        self.total = None
        self.requests = 0
        self.note = ""
        if not isinstance(raw, dict):
            self.note = "the listing is not a record"
            return
        self.folder_id = str(raw.get("id") or "")
        self.total = raw.get("total")
        try:
            self.requests = int(raw.get("requests") or 0)
        except (TypeError, ValueError):
            self.requests = 0
        msgs = raw.get("messages")
        if not self.folder_id:
            self.note = "the listing names no inbox folder"
        elif not isinstance(msgs, list) or not all(isinstance(m, dict) for m in msgs):
            self.note = "the listing has no message list"
        elif isinstance(self.total, bool) or not isinstance(self.total, int):
            self.note = "the folder gave no count"
        elif len(msgs) != self.total:
            self.note = f"the listing has {len(msgs)} messages and the folder counts {self.total}"
        else:
            ids = [m.get("id") for m in msgs]
            if not all(_plain(i) for i in ids):
                self.note = "the listing holds an id that is not a plain mail id"
            elif len(set(ids)) != len(ids):
                self.note = "the listing names a message twice"
            else:
                self.ids = set(ids)
                self.conversations = {str(m.get("conversationId") or "").strip() for m in msgs} - {""}

    @property
    def usable(self) -> bool:
        return not self.note


def plan_row(row, index: InboxIndex) -> str:
    """LISTED, READ or SKIP for one candidate row (the module docstring).
    A row the listing cannot speak for is READ."""
    if index is None or not index.usable:
        return READ
    msg_id = row[2]
    conv = (row[4] or "").strip() if len(row) > 4 else ""
    if not _plain(msg_id):
        return READ  # its own "read" is UNKNOWN with no request
    if msg_id in index.ids:
        return LISTED
    if conv and conv in index.conversations:
        return READ  # only its own read tells a moved id in the inbox from an archive
    if not answer_can_matter_out_of_inbox(row[0], row[6] if len(row) > 6 else None):
        return SKIP
    return READ


def _inbox_index() -> tuple[InboxIndex | None, str, BaseException | None]:
    """(the index, "" or why it cannot be used, the exception a failed read
    raised). Never raises."""
    try:
        raw = _graph().get_inbox_index()
    except Exception as e:
        return None, f"the listing failed ({type(e).__name__})", e
    index = InboxIndex(raw)
    return index, index.note, None


# The check's throttle backoff (retry_policy.TickBackoff): a check that met
# HTTP 429 makes the next TICK_SKIPS checks skip, so a mailbox Microsoft
# throttles is not asked once per ledger row every 15 minutes.
BACKOFF_JOB = "ledger_sync"


def _backoff():
    try:
        import retry_policy
    except ImportError:
        from preprocessor import retry_policy
    return retry_policy.TickBackoff(BACKOFF_JOB)


def _throttled_calls() -> int:
    """How many of this process's Graph reads ended on 429 so far."""
    try:
        return int(_graph().throttled_calls())
    except Exception:
        return 0


def _note_throttle(backoff, before: int, exc: BaseException | None = None) -> bool:
    """Start the backoff when this check met HTTP 429 (a read that spent its
    retries, raised or swallowed): True when it did."""
    try:
        import retry_policy
    except ImportError:
        from preprocessor import retry_policy
    if not (retry_policy.is_throttled(exc) or _throttled_calls() > before):
        return False
    backoff.throttled("HTTP 429")
    return True


# ── The owner's setting and the comparison record ─────────────────────

READS_PER_ROW, READS_SHADOW, READS_LISTING = "per-row", "shadow", "listing"
READS_MODES = (READS_PER_ROW, READS_SHADOW, READS_LISTING)
DEFAULT_READS = READS_SHADOW
# The owner's setting ({"reads": one of READS_MODES}) and the record, both
# in the owner-private directory: the resident can neither choose how the
# sync reads nor write what a comparison found.
SETTING_FILE = "ledger-sync.json"
RECORD_FILE = "ledger-sync-reads.json"
RECORD_VERSION = 1
# How often a listing run reads every row instead, and compares.
FULL_PASS_HOURS = 24
# The days of counts the record keeps, and the disagreements it names.
RECORD_DAYS = 70
RECENT_KEEP = 200
# A day's counts: runs; runs compared; candidate rows; the plan's LISTED,
# SKIP and READ rows (runs with a whole listing); disagreements; runs
# whose listing could not be used; requests made; and, on compared runs,
# the requests of each way.
DAY_KEYS = ("runs", "compared", "rows", "listed", "skipped", "read", "disagreed", "unusable",
            "requests", "cmp_per_row", "cmp_listing")


def _private_path(name: str) -> Path | None:
    """`name` in the owner-private directory, or None in the resident's own
    process or when the directory fails the owner checks."""
    try:
        if _owner_trust.hosts_ea_tree():
            return None
        d = _owner_trust.private_dir()
        _owner_trust.check_owner_dir(d)
    except Exception:
        return None
    return d / name


def reads_mode() -> str:
    """How this run reads the mailbox: the owner's setting (SETTING_FILE),
    DEFAULT_READS when there is none or it holds no known value, and
    READS_PER_ROW where no owner directory can be used, since there is
    nowhere to record a comparison."""
    path = _private_path(SETTING_FILE)
    if path is None:
        return READS_PER_ROW
    try:
        doc = json.loads(_owner_trust.read_owner_file(path))
    except FileNotFoundError:
        return DEFAULT_READS
    except Exception as e:
        print(f"ledger_sync: {path.name} is unreadable ({str(e)[:120]}); reading {DEFAULT_READS}",
              file=sys.stderr)
        return DEFAULT_READS
    value = doc.get("reads") if isinstance(doc, dict) else None
    if value in READS_MODES:
        return value
    print(f"ledger_sync: {path.name} names no known way to read; reading {DEFAULT_READS}",
          file=sys.stderr)
    return DEFAULT_READS


def set_reads_mode(value: str) -> Path:
    """Write the owner's setting. ValueError for an unknown value;
    PermissionError where there is no owner directory (the resident's own
    process)."""
    if value not in READS_MODES:
        raise ValueError(f"reads is one of {', '.join(READS_MODES)}")
    path = _private_path(SETTING_FILE)
    if path is None:
        raise PermissionError("the setting lives in the owner-private directory: "
                              "run this as the owner, not as the assistant's user")

    def fn(old: str) -> str:
        try:
            doc = json.loads(old) if old.strip() else {}
        except ValueError:
            doc = {}
        doc = doc if isinstance(doc, dict) else {}
        doc["reads"] = value
        doc["changed"] = _stamp()
        return json.dumps(doc, indent=2) + "\n"
    _owner_trust.update_owner_file(path, fn)
    return path


def _stamp(when: datetime | None = None) -> str:
    return (when or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _zone():
    try:
        import user_tz
    except ModuleNotFoundError:
        from preprocessor import user_tz
    try:
        return user_tz.zone()
    except Exception:
        return timezone.utc


def _day(when: datetime | None = None) -> str:
    """The owner's date (user_tz) of `when` (default now): the record's day,
    so its weeks are the closing line's."""
    return (when or datetime.now(timezone.utc)).astimezone(_zone()).date().isoformat()


def _blank_record() -> dict:
    return {"v": RECORD_VERSION, "last_full": "", "days": {}, "recent": []}


def _valid_record(doc) -> bool:
    return (isinstance(doc, dict) and doc.get("v") == RECORD_VERSION
            and isinstance(doc.get("last_full"), str) and isinstance(doc.get("days"), dict)
            and all(isinstance(v, dict) for v in doc["days"].values())
            and isinstance(doc.get("recent"), list))


def load_record() -> dict:
    """The record, or a blank one when there is none or it cannot be read
    (a blank record makes the next listing run a full pass)."""
    path = _private_path(RECORD_FILE)
    if path is None:
        return _blank_record()
    try:
        doc = json.loads(_owner_trust.read_owner_file(path))
    except FileNotFoundError:
        return _blank_record()
    except Exception as e:
        print(f"ledger_sync: {path.name} is unreadable ({str(e)[:120]})", file=sys.stderr)
        return _blank_record()
    return doc if _valid_record(doc) else _blank_record()


def _record_run(run: dict) -> None:
    """Add one run's counts to the record, under its lock. Best effort: a
    record that cannot be written leaves the next listing run due a full
    pass."""
    path = _private_path(RECORD_FILE)
    if path is None:
        return

    def fn(old: str) -> str:
        try:
            doc = json.loads(old) if old.strip() else None
        except ValueError:
            doc = None
        if not _valid_record(doc):
            doc = _blank_record()
        day = doc["days"].setdefault(run["day"], {})
        for key in DAY_KEYS:
            try:
                day[key] = int(day.get(key) or 0) + int(run.get(key) or 0)
            except (TypeError, ValueError):
                day[key] = int(run.get(key) or 0)
        if run.get("full"):
            doc["last_full"] = run["at"]
        doc["recent"] = (doc["recent"] + [dict(d, at=run["at"]) for d in run.get("disagreements") or []]
                         )[-RECENT_KEEP:]
        keep = sorted(doc["days"])[-RECORD_DAYS:]
        doc["days"] = {k: doc["days"][k] for k in keep}
        return json.dumps(doc, separators=(",", ":")) + "\n"
    try:
        _owner_trust.update_owner_file(path, fn)
    except Exception as e:
        print(f"ledger_sync: the reads record was not written ({str(e)[:120]})", file=sys.stderr)


def _full_pass_due(now: datetime | None = None) -> bool:
    """True when no run read every row in the last FULL_PASS_HOURS, or the
    record cannot tell."""
    last = _parse_ts(load_record().get("last_full"))
    if last is None:
        return True
    now = now or datetime.now(timezone.utc)
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    return (now - last) >= timedelta(hours=FULL_PASS_HOURS) or last > now + timedelta(minutes=5)


def week_counts(start: date, end: date) -> dict:
    """The record's counts summed over the days from `start` up to `end`
    (not included), with the distinct rows named in its disagreements of
    those days ("rows_disagreed")."""
    doc = load_record()
    out = {key: 0 for key in DAY_KEYS}
    for day, counts in doc["days"].items():
        try:
            d = date.fromisoformat(day)
        except ValueError:
            continue
        if start <= d < end:
            for key in DAY_KEYS:
                try:
                    out[key] += int(counts.get(key) or 0)
                except (TypeError, ValueError):
                    pass
    rows = set()
    for item in doc["recent"]:
        at = _parse_ts(item.get("at")) if isinstance(item, dict) else None
        if at is None:
            continue
        day = _day(at if at.tzinfo else at.replace(tzinfo=timezone.utc))
        if start.isoformat() <= day < end.isoformat():
            rows.add(str(item.get("row") or ""))
    out["rows_disagreed"] = len(rows)
    return out


# ── One row, judged ───────────────────────────────────────────────────

class _Tally:
    """What one run did, for its output line."""

    def __init__(self):
        self.closed: list[str] = []
        self.checked = 0
        self.unresolved: list[dict] = []
        self.predated: list[str] = []
        self.held: list[str] = []
        self.not_counted: list[str] = []
        self.ea_moved: list[str] = []
        self.proposed: list[str] = []
        self.healed = 0
        self.listed = 0
        self.skipped: list[str] = []

    def report(self) -> dict:
        out = {"checked": self.checked, "closed": len(self.closed), "descriptions": self.closed}
        if self.healed:
            out["healed_message_ids"] = self.healed
        if self.predated:
            out["archived_before_row"] = self.predated
        if self.held:
            out["held_ea_rows"] = len(self.held)
            out["held_ea_ids"] = self.held[:20]
        if self.ea_moved:
            out["moved_by_ea"] = self.ea_moved[:20]
        if self.not_counted:
            # close_on leaves out how this mail left the inbox.
            out["not_counted"] = self.not_counted[:20]
        if self.proposed:
            out["proposed"] = self.proposed[:20]
        if self.unresolved:
            # Deliberately reported, not swallowed: these are rows the sync
            # could not adjudicate, and a growing count means stale ids are
            # accumulating rather than that nothing happened.
            out["unresolved"] = len(self.unresolved)
            out["unresolved_items"] = self.unresolved[:20]
        return out


def _judge(row, state: str, live_id, note: str, t: _Tally,
           close_on: frozenset = LEFT_INBOX) -> tuple[str, list]:
    """The arbitration of the module docstring for one row, given where its
    mail is: (the outcome, the writes it made). The outcome is unresolved,
    in_inbox, held, predated, ea_moved or settled:<closure.settle's
    action>."""
    writes: list[str] = []
    msg_id = row[2]  # source_message_id
    conv_id_stored = (row[4] or "").strip() if len(row) > 4 else ""
    raw = row[6] if len(row) > 6 else None
    t.checked += 1

    if state == UNKNOWN:
        # "I cannot tell" is not "the user archived it". Defer, and
        # surface the row so a stuck id is visible instead of silently
        # closing an obligation.
        t.unresolved.append({"id": row[0], "reason": note})
        return "unresolved", writes

    if state == IN_INBOX:
        if live_id and live_id != msg_id:
            _heal_source_message_id(row[0], live_id)
            t.healed += 1
            writes.append("heal")
        if _mark_inbox_seen(row[0], raw):
            writes.append("inbox_seen")
        if _clear_ea_move(row[0], msg_id, live_id, row[5], raw):
            writes.append("ea_move_cleared")
        if "read" not in close_on:
            return "in_inbox", writes
        # Read in the inbox closes only mail the sync saw unread before:
        # a row made for mail already read is not answered by that read.
        read = _is_read(live_id or msg_id)
        if read is False:
            if _set_metadata(row[0], raw, inbox_unread_seen=True):
                writes.append("unread_seen")
            return "in_inbox", writes
        if not read or not _metadata(raw).get("inbox_unread_seen"):
            return "in_inbox", writes
        if not archive_heard(row[0]):
            t.held.append(row[0])
            return "held", writes

    if state == ARCHIVED and not archive_heard(row[0]):
        # Work the EA tracks: the archive is not the answer to it.
        t.held.append(row[0])
        return "held", writes

    if state == ARCHIVED and len(row) > 6 and _archive_predates_row(
            row[0], live_id or msg_id, conv_id_stored, row[5], row[6], writes):
        # The mail was archived before this row existed, so archiving
        # it says nothing about the row. Defer, and report it.
        t.predated.append(row[0])
        return "predated", writes

    if state == ARCHIVED and _moved_by_ea(msg_id, live_id, row[5], raw):
        # The EA moved this mail itself (a snooze, a close's thread
        # archive, the admissions filter, the list digest): its absence
        # from the inbox says nothing about the user. Defer.
        t.ea_moved.append(row[0])
        return "ea_moved", writes

    if state == ARCHIVED and close_on != LEFT_INBOX:
        how = _left_how(live_id or msg_id)
        if how not in close_on:
            # An install that closes on some of the mail's states only
            # (close_on): this way of leaving the inbox is not one of them.
            t.not_counted.append(row[0])
            return "not_counted", writes

    # The user moved this row's own mail out of the inbox (or, with
    # close_on read, read it there). The policy closes a detector row on
    # it; each row is judged by its own mail, so a sibling whose mail is
    # still in the inbox stays open.
    entry_id = row[0]
    description = row[1]
    prev_action = row[3] or ""
    signal, what, why, wrote = "user_archived", "email archived from inbox by user", \
        "you archived its mail", ""
    if state == IN_INBOX:
        signal, what, why = "user_read", "email read by user", "you read its mail"
    elif not archive_closes(entry_id):
        # Mail that owes work: the archive counts with the user's
        # own message in the thread, and is a question without one.
        wrote = _user_wrote_after(live_id or msg_id, conv_id_stored, row[5],
                                  (row[7] or "") if len(row) > 7 else "")
        if wrote:
            signal = "replied_and_archived"
            what = "user wrote in the thread and archived its mail"
            why = f"you wrote in its thread on {wrote[:10]} and archived its mail"
    close_note = (
        f"{datetime.now().strftime('%Y-%m-%d')}: "
        f"Auto-closed: {what}. "
        f"Previous: {prev_action}"
    )
    db = ledger_mod._get_db()
    res = closure.settle(db, entry_id, signal=signal, actor="ledger_sync",
                         note=close_note, why=why,
                         evidence={"message_id": live_id or msg_id,
                                   **({"sent": wrote} if wrote else {})},
                         evidence_ts=wrote, sweep=False)
    if res["action"] == "closed":
        if state == ARCHIVED:
            ledger_mod._mark_archived(db, entry_id)
        t.closed.append(description)
        writes.append("close")
    elif res["action"] == "proposed":
        t.proposed.append(entry_id)
        writes.append("propose")
    db.commit()
    db.close()
    return f"settled:{res['action']}", writes


# An outcome that leaves a row as it is: a SKIP row agrees with its own
# read only when the read ended in one of these and wrote nothing.
UNCHANGED = ("held", "predated", "unresolved", "not_counted")


def compare(rows, index: InboxIndex | None, inbox_id: str, seen: dict) -> dict:
    """The plan the listing gives each row (plan_row), against what the
    row's own read found this run (`seen`: {row id: (state, live_id,
    outcome, writes, requests)}). A READ row is the same read and the same
    code either way, so it agrees; its requests are what the listing way
    would spend on it. Returns the counts for the record and the
    disagreements as {"row", "kind"}."""
    res = {"compared": 0, "listed": 0, "skipped": 0, "read": 0, "unusable": 0,
           "cmp_listing": 0, "disagreements": []}
    if index is None or not index.usable:
        res["unusable"] = 1
        return res
    res["compared"] = 1
    spent = index.requests
    if index.folder_id != inbox_id:
        res["disagreements"].append({"row": "", "kind": "the listing names another inbox folder"})
    for row in rows:
        got = seen.get(row[0])
        if got is None:
            continue
        state, live_id, outcome, writes, requests = got
        step = plan_row(row, index)
        res[{LISTED: "listed", SKIP: "skipped", READ: "read"}[step]] += 1
        if step == READ:
            spent += requests
            continue
        if step == LISTED:
            if state == IN_INBOX and live_id == row[2]:
                continue
            kind = f"listed in the inbox; its read found {outcome}"
        else:
            if outcome in UNCHANGED and not writes:
                continue
            kind = f"not read; its read found {outcome}" + (
                f" and wrote {', '.join(writes)}" if writes else "")
        res["disagreements"].append({"row": row[0], "kind": kind})
    res["cmp_listing"] = spent
    return res


def _inbox_id(backoff, before) -> tuple[str, dict]:
    """The inbox folder's id and {}; "" and the line to print when the mail
    service does not give it."""
    try:
        return _get_inbox_folder_id(), {}
    except Exception as e:
        out = {"error": f"Could not get inbox folder: {e}"}
        if _note_throttle(backoff, before, e):
            out["backoff"] = f"skipping the next {backoff.skips} checks"
        return "", out


def _wrote_since(row: dict, since: datetime, own: set) -> tuple[datetime, str] | None:
    """(when, who) of the newest message on the row's thread that someone
    other than the user wrote after `since`; None with none, or when the
    thread cannot be read. An automatic reply is no answer."""
    from email.utils import parseaddr, parsedate_to_datetime

    import own_mail
    got = []
    if row.get("conversation_id"):
        for m in _graph().get_conversation_fields(
                row["conversation_id"], ("subject", "from", "isDraft", "receivedDateTime"), top=50):
            who = (m.get("from") or {}).get("emailAddress") or {}
            if not m.get("isDraft"):
                got.append((_parse_ts(m.get("receivedDateTime")), who.get("name") or "", who.get("address") or "",
                            m.get("subject") or ""))
    elif row.get("gmail_thread_id"):
        import closure_scrubber
        import gmail_client
        for account in closure_scrubber._load_user_gmail_accounts():
            for m in gmail_client.get_thread(account, row["gmail_thread_id"]).get("messages") or []:
                if "DRAFT" not in (m.get("label_ids") or []):
                    got.append((parsedate_to_datetime(m["date"]) if m.get("date") else None,
                                *parseaddr(m.get("from") or ""), m.get("subject") or ""))
    news = [(at, name or addr) for at, name, addr, subject in got
            if at and at > since and addr and addr.lower() not in own
            and not own_mail.automatic({"subject": subject})]
    return max(news) if news else None


def wake_waiting(db_path: Path | None = None) -> list[str]:
    """Make each waiting row somebody has answered since the wait began a
    `response_needed` row, so it is on the do-list again; the ids. The wait
    began at the row's last change when the check first met it waiting
    (`waiting_since`)."""
    import institution
    own = institution.owner_addresses()
    if not own:
        return []  # nothing says which messages are the user's
    woke = []
    for row in ledger_mod.get_open_entries(db_path):
        if not ledger_mod.is_waiting(row) or row.get("status") != "open":
            continue
        if not row.get("waiting_since"):
            # Fixed now, since a later edit of the row would move it past
            # an answer.
            row["waiting_since"] = row.get("updated_at")
            ledger_mod.set_metadata(row["id"], db_path, waiting_since=row["waiting_since"])
        since = _parse_ts(row["waiting_since"])
        try:
            got = _wrote_since(row, since, own) if since else None
        except Exception as e:
            print(f"ledger_sync: the thread of waiting row {row['id']} was not read: {type(e).__name__}",
                  file=sys.stderr)
            continue
        if not got:
            continue
        said = f"{_day(got[0])}: {got[1]} wrote on the thread, so it waits on you again."
        ledger_mod.patch(row["id"], {"type": "response_needed",
                                     "last_action": lambda old, said=said: f"{said} Before: {old or ''}".strip()},
                         {"waiting_since": ledger_mod.DROP},
                         actor="code:ledger_sync", verb="wake", note="answered", db_path=db_path)
        woke.append(row["id"])
    return woke


def cmd_check(args):
    """Check inbox state for all active ledger items with message IDs."""
    _load_env()

    backoff = _backoff()
    left = backoff.take()
    if left:
        print(json.dumps({"skipped": True,
                          "reason": f"Graph throttled a recent check ({left - 1} more to skip)"}))
        return
    before = _throttled_calls()
    woke = wake_waiting()

    close_on = _close_on()
    if not close_on:
        _note_throttle(backoff, before)
        print(json.dumps({"skipped": True, "reason": "inbox_as_completion disabled",
                          **({"woke": woke} if woke else {})}))
        return

    # Candidate set: see CANDIDATE_WHERE for every guard and why it exists.
    db = ledger_mod._get_db()
    rows = candidate_rows(db)
    db.close()

    if not rows:
        # The sentinel reads the mail sign-in's state from this line, so a run
        # with no row still asks for the inbox.
        _, bad = _inbox_id(backoff, before)
        print(json.dumps(bad or {"checked": 0, "closed": 0, **({"woke": woke} if woke else {})}))
        return

    # How this run reads: every row (per-row, shadow, a listing run's full
    # pass, a listing that cannot be used) or by the listing's plan.
    mode = reads_mode()
    _REQUESTS[0] = 0
    index: InboxIndex | None = None
    index_note = ""
    full = True
    tried = False
    first = 0  # the requests of a listing read before the rows
    if mode == READS_LISTING and not _full_pass_due():
        index, index_note, exc = _inbox_index()
        tried, first = True, _REQUESTS[0]
        if index is not None and index.usable:
            full = False
        elif exc is not None and _note_throttle(backoff, before, exc):
            print(json.dumps({"error": f"Could not list the inbox: {index_note}",
                              "backoff": f"skipping the next {backoff.skips} checks"}))
            return
    plan = {} if full else {row[0]: plan_row(row, index) for row in rows}

    if full:
        # Get inbox folder ID once
        inbox_id, bad = _inbox_id(backoff, before)
        if bad:
            print(json.dumps(bad))
            return
    else:
        inbox_id = index.folder_id

    t = _Tally()
    seen: dict = {}
    for row in rows:
        step = plan.get(row[0], READ)
        if step == SKIP:
            t.skipped.append(row[0])
            continue
        mark = _REQUESTS[0]
        if step == LISTED:
            # Its stored id is in the inbox: what its own read would say.
            t.listed += 1
            state, live_id, note = IN_INBOX, row[2], ""
        else:
            state, live_id, note = _message_inbox_state(
                row[2], inbox_id, (row[4] or "").strip() if len(row) > 4 else "")
        outcome, writes = _judge(row, state, live_id, note, t, close_on)
        seen[row[0]] = (state, live_id, outcome, writes, _REQUESTS[0] - mark)

    out = t.report()
    if woke:
        out["woke"] = woke
    if _note_throttle(backoff, before):
        out["backoff"] = f"Graph answered HTTP 429; skipping the next {backoff.skips} checks"

    if mode != READS_PER_ROW:
        made = _REQUESTS[0]
        run = {"at": _stamp(), "day": _day(), "runs": 1, "rows": len(rows), "requests": made,
               "full": full}
        reads = {"mode": mode, "requests": made}
        if full:
            # Read every row; now compare the listing's plan with what the
            # reads found. Read after the backoff decision, so a throttled
            # comparison never makes the next checks skip.
            if not tried:
                index, index_note, _exc = _inbox_index()
            got = compare(rows, index, inbox_id, seen)
            run.update({k: v for k, v in got.items() if k != "disagreements"},
                       disagreed=len(got["disagreements"]),
                       cmp_per_row=(made - first) if got["compared"] else 0,
                       disagreements=got["disagreements"])
            reads["compared"] = {"listing_requests": got["cmp_listing"],
                                 "disagreed": len(got["disagreements"]),
                                 "disagreements": got["disagreements"][:20]}
            if not got["compared"]:
                reads["compared"] = {"listing": index_note or "unusable"}
            run["requests"] = reads["requests"] = _REQUESTS[0]
        else:
            run.update(listed=t.listed, skipped=len(t.skipped),
                       read=len(rows) - t.listed - len(t.skipped))
            reads.update(listed=t.listed, not_read=len(t.skipped))
        out["reads"] = reads
        _record_run(run)
    print(json.dumps(out))


def cmd_reads(args):
    """The owner's setting, and the record's last days; --set writes the
    setting."""
    if args.set:
        try:
            path = set_reads_mode(args.set)
        except (ValueError, PermissionError) as e:
            print(f"ledger_sync: {e}", file=sys.stderr)
            return 2
        print(f"Wrote {path}: reads {args.set}.")
        return 0
    doc = load_record()
    days = dict(sorted(doc["days"].items())[-7:])
    print(json.dumps({"reads": reads_mode(), "last_full": doc["last_full"], "days": days,
                      "recent_disagreements": doc["recent"][-10:]}, indent=1))
    return 0


def cmd_status(args):
    """Dry run: show which items would be closed."""
    _load_env()

    enabled = _inbox_as_completion_enabled()
    print(f"inbox_as_completion: {'closes on ' + ', '.join(sorted(_close_on())) if enabled else 'disabled'}")

    if not enabled:
        print("No checks performed (disabled).")
        return

    db = ledger_mod._get_db()
    rows = candidate_rows(db)
    db.close()

    print(f"Active items with message IDs: {len(rows)}")

    if not rows:
        return

    try:
        inbox_id = _get_inbox_folder_id()
    except Exception as e:
        print(f"Error getting inbox folder: {e}")
        return

    labels = {IN_INBOX: "IN INBOX", ARCHIVED: "ARCHIVED", UNKNOWN: "UNRESOLVED"}
    for row in rows:
        state, live_id, note = _message_inbox_state(
            row[2], inbox_id, (row[4] or "").strip())
        would_close = " -> WOULD CLOSE" if state == ARCHIVED else ""
        detail = f"  ({note})" if note else ""
        if state == IN_INBOX and live_id and live_id != row[2]:
            detail = "  (stale id; would heal from conversation)"
        print(f"  [{labels[state]}] {row[1]}{would_close}{detail}")


if __name__ == "__main__":
    # A tick: its Graph calls run in the background lane unless its caller
    # set one (retry_policy.graph_lane).
    import retry_policy
    retry_policy.set_graph_lane(retry_policy.BACKGROUND, only_if_unset=True)
    parser = argparse.ArgumentParser(description="Sync ledger with inbox state")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("check")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("status")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("reads", help="how the check reads the mailbox, and the last days' counts")
    p.add_argument("--set", choices=READS_MODES, default=None,
                   help="the owner's setting: listing makes the inbox listing decide")
    p.set_defaults(func=cmd_reads)

    args = parser.parse_args()
    sys.exit(args.func(args) or 0)
