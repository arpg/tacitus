#!/usr/bin/env python3
"""Obligations ledger backed by SQLite.

CLI tool for the EA agent to manage tracked items (emails needing response,
scheduling requests, reimbursements, follow-ups, etc.). Each operation is
atomic — the LLM never edits the database directly.

Usage:
    python3 ledger.py add --id <id> --type <type> --description <desc> [--from <email>] ...
    python3 ledger.py update --id <id> [--status <s>] [--last-action <a>] [--notes <n>] ...
    python3 ledger.py close --id <id> [--note <reason>] [--user-said "<words>" | --duplicate-of <id>]
    python3 ledger.py propose --id <id> --why "<why it looks done>"
    python3 ledger.py note-reply --id <id> --outcome drafted|decision|left|blocked [--draft-id <id>] [--note "<line>"]
    python3 ledger.py reply-queue [--min-age <days>]
    python3 ledger.py proposals | reject --id <id> [--user-said "<words>"] | closure-report [--days 30]
    python3 ledger.py unasked [--days 30] [--signal <signal>]   (every close made without a card)
    python3 ledger.py claims [--run <id>] | check-claims --run <id> --said-file <path|->
    python3 ledger.py hold --id <id> | unhold --id <id>   (the owner's Not done: still open, not now)
    python3 ledger.py get --id <id>
    python3 ledger.py list [--status open] [--type response_needed] [--stale <days>] [--limit 20]
    python3 ledger.py search --query <text>
    python3 ledger.py stats
    python3 ledger.py dump [--status open]
    python3 ledger.py types
    python3 ledger.py normalize [--apply]
    python3 ledger.py backfill [--apply] [--all]   (closes_on_derived for rows written before it)

Closing follows closure.py: the user's word, a standing rule, a duplicate
or decisive evidence closes; any other close is recorded as a proposal the
user confirms in chat, and the row stays open. A model lane's word is
checked first (the table at _close_request): its --user-said waits for the
bot to find the words in the user's own messages when the chat turn ends.

Every row is born through lodge() and every change to it goes through
patch(); each leaves one event in `ledger_events` (the row's history,
record_change): every verb that writes a row takes --actor (who acted:
owner, lane:<name>, detector:<name>, code:<name>; `unknown` without it)
and --surface (home, card, chat).

A main-EA row's --type is one of TYPES (`ledger.py types` lists them with
their meaning), built in or from ea-config.json's `ledger_types`; other
spellings fold into them and anything else is refused. --status is open, follow_up, snoozed or completed.

All output is JSON for easy parsing by the LLM.
"""

import argparse
import contextlib
import contextvars
import hashlib
import importlib
import json
import os
import pwd
import re
import sqlite3
import stat
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import NamedTuple
from urllib.parse import quote as _url_quote

try:
    import owner_trust as _owner_trust
except ModuleNotFoundError:  # imported as preprocessor.<mod>
    from preprocessor import owner_trust as _owner_trust
try:
    import ea_config as _ea_config
except ModuleNotFoundError:  # imported as preprocessor.<mod>
    from preprocessor import ea_config as _ea_config
try:
    import mail_completion as _mail_completion
except ModuleNotFoundError:
    from preprocessor import mail_completion as _mail_completion
try:
    import cases as _cases
except ModuleNotFoundError:
    from preprocessor import cases as _cases

EA_DIR = _owner_trust.ea_dir()
DB_PATH = EA_DIR / "state" / "obligations-ledger.db"

# ── Guarded open of a shared database ───────────────────────────────────
# The ledger database (the project store shares it) and the style-profile
# database sit in the resident's state directory, and both users write them
# by design: the resident through the CLIs, the owner through the bot, the
# crons and the preprocessor. The resident owns every directory on the way,
# so it can put a link at the database's name, or at the names SQLite opens
# beside it (-wal, -shm, -journal), where an owner open would create,
# rewrite or truncate whatever the link names. guarded_connect() is how an
# owner process opens such a database:
#
#   1. The directory is opened by walking its resolved path from / with
#      O_NOFOLLOW on every component, and for a database under the install
#      tree it must be the tree's own directory (no link below the owner's
#      ~/.ea). Every check below is made relative to that descriptor.
#   2. The database must already exist as a regular, single-linked file
#      owned by the resident or the owner and not writable by others. An
#      owner process never creates it: a missing database is created empty
#      with the resident's access (resident_io.ensure_file), then opened
#      with mode=rw, which never creates a file.
#   3. Each sidecar is absent, or passes the same test.
#   4. The connection gets trusted_schema=OFF and SQLite's defensive mode,
#      so schema the resident wrote (views, triggers) cannot call into
#      application functions. No caller registers functions or extensions
#      on these connections.
#   5. After one read (SQLite now holds the WAL files), the database and
#      sidecars are checked again, and the descriptor this process holds on
#      the database must be the file checked in step 2.
#
# Any failed check raises UnsafeDatabase and nothing is written.
#
# Residual race: between step 3 and SQLite's own open of a sidecar there is
# a window Python's sqlite3 module cannot close (it offers no hook on the
# files SQLite opens). A link planted in that window is caught by step 5,
# after SQLite has opened it. The race-free design is an owner process that
# reaches the database only with the resident's access (the verb run as the
# resident, the way the bot runs doc_review.py).

SQLITE_SIDECARS = ("-wal", "-shm", "-journal")
RESIDENT_USER = "ea-bot"
_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)


class UnsafeDatabase(sqlite3.DatabaseError):
    """An owner process refused to open a shared database."""


def _default_is_owner() -> bool:
    return _owner_trust.is_owner_process()


def _default_install_tree() -> Path:
    return _owner_trust.install_ea_dir()


# Seams for tests.
_is_owner = _default_is_owner
_install_tree = _default_install_tree


def _allowed_uids() -> set[int]:
    uids = {os.geteuid()}
    try:
        uids.add(pwd.getpwnam(RESIDENT_USER).pw_uid)
    except KeyError:
        pass
    return uids


def _open_dir_nofollow(real_dir: str) -> int:
    """A descriptor for `real_dir` (an absolute, resolved path), walked from
    / without following a link at any component."""
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY | _O_CLOEXEC)
    try:
        for comp in real_dir.strip("/").split("/"):
            if not comp:
                continue
            try:
                nxt = os.open(comp, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | _O_CLOEXEC,
                              dir_fd=fd)
            except OSError as e:
                raise UnsafeDatabase(f"{real_dir}: component {comp!r} is not a plain "
                                     f"directory ({e.strerror})") from None
            os.close(fd)
            fd = nxt
    except BaseException:
        os.close(fd)
        raise
    return fd


def _expected_parent(path: Path) -> str | None:
    """For a path under the install tree (named through the owner's ~/.ea
    or its resolved target), the resolved directory it must be in; None for
    a path outside the tree."""
    try:
        tree = _install_tree()
        tree_real = os.path.realpath(tree)
    except Exception:
        return None
    parent = os.path.abspath(os.fspath(path.parent))
    for root in {os.path.abspath(os.fspath(tree)), tree_real}:
        if parent == root or parent.startswith(root.rstrip(os.sep) + os.sep):
            rel = os.path.relpath(parent, root)
            return os.path.normpath(os.path.join(tree_real, rel))
    return None


def _check_db_entry(dfd: int, name: str, shown: str, required: bool):
    """The lstat of `name` in `dfd`, after the plain-file checks; None when
    it is absent and not required."""
    try:
        st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
    except FileNotFoundError:
        if required:
            raise UnsafeDatabase(f"{shown} does not exist") from None
        return None
    if not stat.S_ISREG(st.st_mode):
        raise UnsafeDatabase(f"{shown} is not a regular file (a link or special file); "
                             f"an owner process does not open it")
    if st.st_nlink != 1:
        raise UnsafeDatabase(f"{shown} has {st.st_nlink} hard links")
    if st.st_uid not in _allowed_uids():
        raise UnsafeDatabase(f"{shown} is owned by uid {st.st_uid}, neither the owner "
                             f"nor {RESIDENT_USER}")
    if st.st_mode & stat.S_IWOTH:
        raise UnsafeDatabase(f"{shown} is writable by others")
    return st


def _held_inodes_darwin(target: str) -> set[tuple[int, int]] | None:
    """macOS has no /proc: its /dev/fd lists this process's descriptors, and
    fcntl F_GETPATH names the file each is open on. The names are compared
    without case, as the default macOS volume compares them."""
    import fcntl
    getpath = getattr(fcntl, "F_GETPATH", None)
    if getpath is None:
        return None
    try:
        names = os.listdir("/dev/fd")
    except OSError:
        return None
    want = target.casefold()
    out = set()
    for n in names:
        try:
            fd = int(n)
            raw = fcntl.fcntl(fd, getpath, bytes(1024))
            if raw.split(b"\0", 1)[0].decode("utf-8").casefold() == want:
                st = os.fstat(fd)
                out.add((st.st_dev, st.st_ino))
        except (OSError, ValueError):
            continue
    return out


def _held_inodes(target: str) -> set[tuple[int, int]] | None:
    """(st_dev, st_ino) of every descriptor this process holds on `target`;
    None when the descriptors cannot be read (no /proc/self/fd off Linux and
    macOS), and then the check that uses it does not run."""
    if sys.platform == "darwin":
        return _held_inodes_darwin(target)
    out = set()
    try:
        names = os.listdir("/proc/self/fd")
    except OSError:
        return None
    for n in names:
        try:
            if os.readlink(f"/proc/self/fd/{n}") == target:
                st = os.fstat(int(n))
                out.add((st.st_dev, st.st_ino))
        except (OSError, ValueError):
            continue
    return out


def _check_all(dfd: int, name: str, real_path: str):
    db = _check_db_entry(dfd, name, real_path, required=True)
    for suffix in SQLITE_SIDECARS:
        _check_db_entry(dfd, name + suffix, real_path + suffix, required=False)
    return db


def guarded_connect(path, *, timeout: float = 10.0,
                    read_only: bool = False) -> sqlite3.Connection:
    """Open the SQLite database at `path`. In an owner process the checks
    above run first and the connection never creates a file; any other
    process (the resident, a test on a scratch tree) opens it directly.
    Raises UnsafeDatabase when a check fails."""
    path = Path(path)
    try:
        owner = bool(_is_owner())
    except Exception:
        owner = True
    if not owner:
        if read_only:
            return sqlite3.connect(f"file:{_url_quote(str(path))}?mode=ro", uri=True,
                                   timeout=timeout)
        return sqlite3.connect(str(path), timeout=timeout)

    real_parent = os.path.realpath(path.parent)
    want = _expected_parent(path)
    if want is not None and real_parent != want:
        raise UnsafeDatabase(f"{path.parent} resolves to {real_parent}, not {want}: "
                             f"a link below the install tree")
    name = path.name
    real_path = os.path.join(real_parent, name)
    dfd = _open_dir_nofollow(real_parent)
    try:
        try:
            os.stat(name, dir_fd=dfd, follow_symlinks=False)
        except FileNotFoundError:
            if read_only:
                raise UnsafeDatabase(f"{real_path} does not exist") from None
            try:
                import resident_io as _rio
            except ModuleNotFoundError:
                from preprocessor import resident_io as _rio
            if not _rio.ensure_file(real_path):
                raise UnsafeDatabase(f"{real_path} does not exist and could not be "
                                     f"created with the resident's access") from None
        before = _check_all(dfd, name, real_path)
        mode = "ro" if read_only else "rw"
        conn = sqlite3.connect(f"file:{_url_quote(real_path)}?mode={mode}", uri=True,
                               timeout=timeout)
        try:
            conn.execute("PRAGMA trusted_schema=OFF")
            if hasattr(conn, "setconfig") and hasattr(sqlite3, "SQLITE_DBCONFIG_DEFENSIVE"):
                conn.setconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE, True)
            conn.execute("PRAGMA schema_version").fetchone()
            after = _check_all(dfd, name, real_path)
            if (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino):
                raise UnsafeDatabase(f"{real_path} was replaced while it was opened")
            held = _held_inodes(real_path)
            if held is not None and (before.st_dev, before.st_ino) not in held:
                raise UnsafeDatabase(f"the open database is not the file checked at "
                                     f"{real_path}")
        except BaseException:
            conn.close()
            raise
        return conn
    finally:
        os.close(dfd)

# ── Schema ──────────────────────────────────────────────────────────────

SCHEMA = """
CREATE TABLE IF NOT EXISTS ledger (
    id              TEXT PRIMARY KEY,
    type            TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'open',
    description     TEXT,
    from_email      TEXT,
    from_name       TEXT,
    source_message_id TEXT,
    conversation_id TEXT,
    date_identified TEXT,
    deadline        TEXT,
    follow_up_after TEXT,
    snooze_until    TEXT,
    last_action     TEXT,
    notes           TEXT,
    priority        TEXT,
    email_archived  INTEGER NOT NULL DEFAULT 0,
    source          TEXT,
    metadata        TEXT DEFAULT '{}',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    closed_at       TEXT
);

CREATE INDEX IF NOT EXISTS idx_ledger_status ON ledger(status);
CREATE INDEX IF NOT EXISTS idx_ledger_type ON ledger(type);
CREATE INDEX IF NOT EXISTS idx_ledger_from ON ledger(from_email);
CREATE INDEX IF NOT EXISTS idx_ledger_deadline ON ledger(deadline);
-- Note: idx_ledger_source is created in MIGRATIONS so it runs after the
-- ALTER TABLE ADD COLUMN for `source` on pre-existing databases.
"""

# ── Parts: one level under an item (issue #381) ─────────────────────────
# A row may be a part of an item: `parent_id` names the item. An item is a
# row of type `item` (ITEM), which only code writes: it holds the request,
# and each of its parts one thing owed. One level only. Code writes them
# (case_tree.py mirrors the work cases once the owner's backfill ran);
# roll-up (below, after patch's notes) keeps an item's state with its parts.
#
# The guards are SQLite triggers, so they hold for every writer of the
# file, a direct `sqlite3` write included: a part's item exists, is
# top-level, is of type item and has the part's source; a row is never its
# own item and an item is never a part; a row that holds parts never
# becomes a part; an item that holds parts keeps its type, id and source
# and is never deleted. lodge and patch check the same first
# (_part_problem), so code gets a plain error before the trigger's.
#
# The column, its index and the triggers are migrations (PARTS_MIGRATIONS,
# the tail of MIGRATIONS). migrate_parts adds what is missing, and puts
# back an index or trigger whose text is not its definition (one a writer
# dropped or replaced), in one transaction: a failure rolls back whole,
# leaves the ledger as it was and usable, and is tried again at the next
# open. Every open of the ledger runs it (_get_db, cases.connect); the
# sentinel runs it too and reports a failure to the health channel
# (parts_health).
ITEM = "item"
PARTS_COLUMN = "ALTER TABLE ledger ADD COLUMN parent_id TEXT"
PART_INDEX = "idx_ledger_parent"
# Each definition as SQLite keeps it in sqlite_master (no IF NOT EXISTS).
PART_SCHEMA = {
    PART_INDEX: "CREATE INDEX idx_ledger_parent ON ledger(parent_id)",
    "ledger_part_insert": """CREATE TRIGGER ledger_part_insert BEFORE INSERT ON ledger
BEGIN
  SELECT RAISE(ABORT, 'parts: a row is never its own item') WHERE NEW.parent_id = NEW.id;
  SELECT RAISE(ABORT, 'parts: no such item')
    WHERE NEW.parent_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM ledger WHERE id = NEW.parent_id);
  SELECT RAISE(ABORT, 'parts: only an item holds parts')
    WHERE NEW.parent_id IS NOT NULL AND (SELECT type FROM ledger WHERE id = NEW.parent_id) IS NOT 'item';
  SELECT RAISE(ABORT, 'parts: a part holds no parts (one level)')
    WHERE NEW.parent_id IS NOT NULL AND (SELECT parent_id FROM ledger WHERE id = NEW.parent_id) IS NOT NULL;
  SELECT RAISE(ABORT, 'parts: an item is never a part') WHERE NEW.parent_id IS NOT NULL AND NEW.type = 'item';
  SELECT RAISE(ABORT, 'parts: a part and its item share a source')
    WHERE NEW.parent_id IS NOT NULL AND TRIM(COALESCE((SELECT source FROM ledger WHERE id = NEW.parent_id), ''))
      != TRIM(COALESCE(NEW.source, ''));
  SELECT RAISE(ABORT, 'parts: a row that holds parts stays a top-level item with their source')
    WHERE EXISTS (SELECT 1 FROM ledger WHERE parent_id = NEW.id)
      AND (NEW.type IS NOT 'item' OR NEW.parent_id IS NOT NULL OR EXISTS (
        SELECT 1 FROM ledger WHERE parent_id = NEW.id
          AND TRIM(COALESCE(source, '')) != TRIM(COALESCE(NEW.source, ''))));
END""",
    "ledger_part_update": """CREATE TRIGGER ledger_part_update BEFORE UPDATE OF id, type, source, parent_id ON ledger
BEGIN
  SELECT RAISE(ABORT, 'parts: a row is never its own item') WHERE NEW.parent_id = NEW.id;
  SELECT RAISE(ABORT, 'parts: no such item')
    WHERE NEW.parent_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM ledger WHERE id = NEW.parent_id);
  SELECT RAISE(ABORT, 'parts: only an item holds parts')
    WHERE NEW.parent_id IS NOT NULL AND (SELECT type FROM ledger WHERE id = NEW.parent_id) IS NOT 'item';
  SELECT RAISE(ABORT, 'parts: a part holds no parts (one level)')
    WHERE NEW.parent_id IS NOT NULL AND (SELECT parent_id FROM ledger WHERE id = NEW.parent_id) IS NOT NULL;
  SELECT RAISE(ABORT, 'parts: an item is never a part') WHERE NEW.parent_id IS NOT NULL AND NEW.type = 'item';
  SELECT RAISE(ABORT, 'parts: a part and its item share a source')
    WHERE NEW.parent_id IS NOT NULL AND TRIM(COALESCE((SELECT source FROM ledger WHERE id = NEW.parent_id), ''))
      != TRIM(COALESCE(NEW.source, ''));
  SELECT RAISE(ABORT, 'parts: a row that holds parts cannot become a part')
    WHERE NEW.parent_id IS NOT NULL AND EXISTS (SELECT 1 FROM ledger WHERE parent_id = OLD.id);
  SELECT RAISE(ABORT, 'parts: an item keeps its type, id and source while it holds parts')
    WHERE EXISTS (SELECT 1 FROM ledger WHERE parent_id = OLD.id)
      AND (NEW.type IS NOT 'item' OR NEW.id IS NOT OLD.id
           OR TRIM(COALESCE(NEW.source, '')) != TRIM(COALESCE(OLD.source, '')));
END""",
    "ledger_part_delete": """CREATE TRIGGER ledger_part_delete BEFORE DELETE ON ledger
WHEN EXISTS (SELECT 1 FROM ledger WHERE parent_id = OLD.id)
BEGIN
  SELECT RAISE(ABORT, 'parts: an item that holds parts is never deleted');
END""",
}
PART_TRIGGERS = tuple(k for k in PART_SCHEMA if k != PART_INDEX)
PARTS_MIGRATIONS = (PARTS_COLUMN, *(re.sub(r"^CREATE (INDEX|TRIGGER) ", r"CREATE \1 IF NOT EXISTS ", sql)
                                    for sql in PART_SCHEMA.values()))

# ── People on a row (issue #405): item_people ───────────────────────────
# Who a row involves, one line per row, role and identifier: `ref` the row
# (a plain row, an item or a part: a link stays on the row it describes,
# so nothing moves when a row becomes a part), `role` one of PEOPLE_ROLES,
# `ident` what the source named (`mail:<address>` or `teams:<id>` as
# people.ident gives it, `name:<as written>`, `pid:<person id>`), never
# rewritten; `person_id` the people store's person, filled only by an
# owner process (NULL until then: a resident process cannot open the
# store); `src` where the link came from (PEOPLE_SRCS, best first; a lane's
# claim is `assistant` and never outranks a header's); `at`, and `by` the
# writer's actor. write_people is its one writer. Nothing reads it to make
# a decision: no keep, privacy or autonomy check reads a row's people
# (people design 6.1); the readers are people.people_of and items_of, the
# item context's people part and the item tree's shadow.
PEOPLE_ROLES = ("asker", "owed_to", "waiting_on", "copied", "about")
PEOPLE_SRCS = ("owner", "header", "code", "case", "record", "assistant")
PEOPLE_SRC_RANK = {s: i for i, s in enumerate(PEOPLE_SRCS)}
PEOPLE_IDENT_KINDS = ("mail", "teams", "name", "pid")
PEOPLE_IDENT_MAX = 300
# Copied people on one row, at most (the design's cap on a Cc line).
PEOPLE_COPIED_MAX = 20
ITEM_PEOPLE_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS item_people (ref TEXT NOT NULL, role TEXT NOT NULL, ident TEXT NOT NULL, "
    "person_id TEXT, src TEXT NOT NULL, at TEXT NOT NULL, by TEXT NOT NULL, PRIMARY KEY (ref, role, ident))",
    "CREATE INDEX IF NOT EXISTS idx_item_people_person ON item_people(person_id)",
)

# ── The mail ids beside a row (issue #989): thread_keys ─────────────────
# One line per (row, message it was lodged from): what the provider itself
# said of that message when the line was filled (`provider`, `account`,
# `mailbox`, the provider's own `message_id` and `thread_id`), and beside it
# the RFC ids the sender wrote (`rfc_message_id`, `rfc_root_id`, the
# References chain as a JSON list). lodge notes a `pending` line with no
# mail read (LODGE_STEPS "thread_keys"); thread_keys.py fills it in an
# owner process and holds every reader. Nothing joins on this table: no
# closure signal, no intake dedupe and no draft path reads it
# (tests/test_thread_keys.py holds that).
THREAD_KEYS_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS thread_keys (entry_id TEXT NOT NULL, message_id TEXT NOT NULL, "
    "provider TEXT NOT NULL DEFAULT '', account TEXT NOT NULL DEFAULT '', "
    "thread_id TEXT NOT NULL DEFAULT '', mailbox TEXT NOT NULL DEFAULT '', "
    "rfc_message_id TEXT NOT NULL DEFAULT '', rfc_root_id TEXT NOT NULL DEFAULT '', "
    "rfc_references TEXT NOT NULL DEFAULT '[]', from_email TEXT NOT NULL DEFAULT '', "
    "message_date TEXT NOT NULL DEFAULT '', state TEXT NOT NULL DEFAULT 'pending', "
    "via TEXT NOT NULL DEFAULT '', tries INTEGER NOT NULL DEFAULT 0, noted_at TEXT NOT NULL, "
    "recorded_at TEXT, PRIMARY KEY (entry_id, message_id))",
    "CREATE INDEX IF NOT EXISTS idx_thread_keys_state ON thread_keys(state)",
)

# Migrations for existing databases (ALTER TABLE is idempotent-safe via try/except)
MIGRATIONS = [
    "ALTER TABLE ledger ADD COLUMN conversation_id TEXT",
    "ALTER TABLE ledger ADD COLUMN email_archived INTEGER NOT NULL DEFAULT 0",
    # `source` tags plugin-originated rows so EA core can filter them out.
    # NULL = main EA. 'plugin:<name>' = written by the ea_plugins.ledger
    # helper from a plugin's collect.py or skill run. See
    # docs/plugin-architecture.md.
    "ALTER TABLE ledger ADD COLUMN source TEXT",
    "CREATE INDEX IF NOT EXISTS idx_ledger_source ON ledger(source)",
    # Gmail thread ID — symmetric counterpart to Outlook's conversation_id.
    # Populated when an item originates from a Gmail mailbox (a primary or
    # a plugin-monitored co-owner account). Used by
    # closure_scrubber.py to detect when the user has replied via Gmail
    # to a thread the ledger is still tracking.
    "ALTER TABLE ledger ADD COLUMN gmail_thread_id TEXT",
    "CREATE INDEX IF NOT EXISTS idx_ledger_gmail_thread ON ledger(gmail_thread_id)",
    # A part's item (the parts block above). migrate() runs these as one
    # transaction (migrate_parts); a caller that runs the list one statement
    # at a time gets the same schema.
    *PARTS_MIGRATIONS,
    # The people a row involves (item_people, above).
    *ITEM_PEOPLE_SCHEMA,
    # The mail ids beside a row (thread_keys, above).
    *THREAD_KEYS_SCHEMA,
]

# The id prefixes of the rows preprocess.py's inbox detectors write: one
# row per mail that asks for something, so several can describe one
# obligation. Every other row is work the EA tracks, linked to its thread
# as evidence, and is its own obligation.
DETECTOR_PREFIXES = ("response-", "priority-", "sched-", "thread-")


def is_detector_row(entry_id: str) -> bool:
    return str(entry_id).startswith(DETECTOR_PREFIXES)


# The other ids intake makes from one mail (preprocess.mail_row_kind, the
# kept-mail rows): the mail owes work or carries a date, so the row tracks
# that work. Intake's id is the prefix and the last 12 characters of the
# conversation id; a row the EA names itself ("task-journal-first-pass")
# has another shape.
MAIL_WORK_PREFIXES = ("deadline-", "task-", "kept-")
_INTAKE_ID = re.compile(r"(?:%s)[A-Za-z0-9_+/=-]{12}" % "|".join(
    re.escape(p) for p in MAIL_WORK_PREFIXES))

# Where a row came from, for the closure policy: evidence in a thread says
# more about a row intake made from that thread's mail than about work the
# EA tracks and linked to the thread.
ORIGIN_DETECTOR = "detector"   # one row per mail that asks for a reply
ORIGIN_MAIL_WORK = "task"      # intake's row for mail that owes work or a date
ORIGIN_WORK = "work"           # a row the EA or the owner wrote


def row_origin(entry_id: str) -> str:
    """ORIGIN_DETECTOR, ORIGIN_MAIL_WORK or ORIGIN_WORK, read from the id."""
    eid = str(entry_id or "")
    if is_detector_row(eid):
        return ORIGIN_DETECTOR
    return ORIGIN_MAIL_WORK if _INTAKE_ID.fullmatch(eid) else ORIGIN_WORK


def is_mail_work_row(entry_id: str) -> bool:
    return row_origin(entry_id) == ORIGIN_MAIL_WORK


# ── Vocabulary ──────────────────────────────────────────────────────────
# One word for each kind of row a reader acts on. Writers fold the other
# spellings in TYPE_ALIASES into these, and a main-EA row of any other type
# is refused, so a rule written against a type sees every row of that kind.
# A plugin row ('plugin:<name>' in source) keeps its own type: the plugin
# owns its rows and queries them by that type.
class Type(NamedTuple):
    """A kind of row: what it means, and the traits the rules read.

    closes_on_reply  a send in the row's thread finishes it (REPLY_TYPES)
    reply_shaped     "the user wrote back" may close it (sender_reply_match)
    deliverable      only completion evidence closes it; the calendar
                     signal is refused (a guard)
    calendar_match   the calendar-match signal may close it
    waiting          someone else owes it; off the user's list (a guard)
    on_user          counted as work on the user (project dashboard)
    high_stakes      a wrong close costs more than a card: a quiet signal
                     still asks (closure.high_stakes)
    """
    meaning: str
    closes_on_reply: bool = False
    reply_shaped: bool = False
    deliverable: bool = False
    calendar_match: bool = False
    waiting: bool = False
    on_user: bool = False
    high_stakes: bool = False


TYPES = {
    "response_needed": Type("a reply to someone is owed",
                            closes_on_reply=True, reply_shaped=True, on_user=True),
    "follow_up": Type("the user owes someone a nudge or a follow-up message",
                      closes_on_reply=True, reply_shaped=True),
    "scheduling": Type("a meeting to arrange or attend",
                       reply_shaped=True, calendar_match=True, on_user=True),
    "task": Type("work the user owes: a document, form, purchase, introduction, decision",
                 deliverable=True, on_user=True),
    "deadline": Type("a dated submission, registration or report",
                     deliverable=True, on_user=True, high_stakes=True),
    "waiting": Type("someone else owes the user a deliverable", waiting=True),
    "reimbursement": Type("receipts and reimbursement paperwork", deliverable=True,
                          high_stakes=True),
    "dispute": Type("a billing or refund dispute", high_stakes=True),
    "draft_pending": Type("a staged draft waiting for the user to send it",
                          closes_on_reply=True, deliverable=True),
    # Every trait off: a rule keyed on a type set never reaches an item.
    ITEM: Type("a request that holds the things owed for it (its parts); it closes when they do"),
}
# The types only code writes (lodge and patch refuse them otherwise):
# `ledger.py types` lists them apart, and no lane adds or sets one.
CODE_TYPES = frozenset({ITEM})
ITEM_REFUSED_ADD = ("only code makes an item (the type `item`): add the row with its own type, "
                    "and code puts it with an item")
ITEM_REFUSED_SET = "only code makes a row an item or changes an item's type"
PARENT_REFUSED = "--set parent_id is refused: only code puts a row under an item"
PARENT_FIELD_REFUSED = ("parent_id is refused as a column or a metadata key: only code puts a row "
                        "under an item, with lodge's or patch's own parent_id")


def column_key_problem(keys) -> str:
    """Why a metadata write that names these keys is refused, or "": a key
    named like a column would stand for the column to some readers and not
    to others, so the column is set instead (normalize repairs an old row
    that has one)."""
    bad = sorted(k for k in keys if k in CORE_COLUMNS)
    if not bad:
        return ""
    if "parent_id" in bad:
        return PARENT_FIELD_REFUSED
    return (f"metadata key {bad[0]!r} is the name of a column: set the column {bad[0]} itself "
            f"(a field, or --set {bad[0]}=...)")


def types_with(trait: str) -> frozenset:
    """The types that have `trait` on. Rules read these sets, never a list
    of type names of their own."""
    return frozenset(t for t, d in {**TYPES, **PLUGIN_TYPES}.items() if getattr(d, trait))


TYPE_ALIASES = {
    "needs_response": "response_needed", "priority_alert": "response_needed",
    "dropped_thread": "response_needed",
    "followup": "follow_up",
    "scheduling_request": "scheduling", "scheduling_needed": "scheduling",
    "meeting_request": "scheduling", "meeting": "scheduling",
    "awaiting": "waiting", "waiting_on": "waiting",
    "travel_reimbursement": "reimbursement", "watch": "reimbursement",
    **{t: "task" for t in (
        "action_item", "action_needed", "action_required", "deliverable",
        "project", "project_task", "admin", "purchase", "proposal", "decision",
        "grant_action", "grant_opportunity", "opportunity", "collaboration_lead",
        "networking", "relationship_building", "outreach", "intro",
        "obligation", "phone_call", "property", "email_draft", "email_to_send",
        "outbound_email", "note", "informational", "reminder", "test")},
}

TRAITS = Type._fields[1:]


def config_types(block) -> tuple[dict, list[str]]:
    """An install's own types (ea-config.json `ledger_types`), and why each
    refused one was refused. Every trait must be stated: deliverable and
    waiting are guards, so a trait left off is not the safe side. A refused
    type is left out, so a row of it fails on add as an unknown type."""
    if block is None:
        return {}, []
    if not isinstance(block, dict):
        return {}, ["ledger_types must be an object of type name to definition"]
    types, errors = {}, []
    for raw, spec in block.items():
        name = _word(raw)
        if not name or name in TYPES or name in TYPE_ALIASES or name in STATUS_IS_TYPE:
            errors.append(f"{raw!r}: the name is empty or already a type or an alias")
            continue
        if not isinstance(spec, dict) or not isinstance(spec.get("meaning"), str) \
                or not spec["meaning"].strip():
            errors.append(f"{raw!r}: needs a 'meaning'")
            continue
        traits = spec.get("traits")
        if not isinstance(traits, dict):
            errors.append(f"{raw!r}: needs 'traits' with each of {', '.join(TRAITS)}")
            continue
        unknown = sorted(set(traits) - set(TRAITS))
        missing = [t for t in TRAITS if t not in traits]
        if unknown or missing:
            errors.append(f"{raw!r}: " + "; ".join(
                ([f"unknown traits {', '.join(unknown)}"] if unknown else [])
                + ([f"missing traits {', '.join(missing)}"] if missing else [])))
            continue
        if not all(isinstance(v, bool) for v in traits.values()):
            errors.append(f"{raw!r}: each trait is true or false")
            continue
        types[name] = Type(spec["meaning"].strip(), **traits)
    return types, errors


# A row is open, parked until a date (follow_up: follow_up_after; snoozed:
# snooze_until), or done. Readers still accept 'closed' for done.
OPEN_STATUSES = ("open", "follow_up", "snoozed")
DONE_STATUS = "completed"
STATUSES = OPEN_STATUSES + (DONE_STATUS,)
STATUS_ALIASES = {
    "closed": DONE_STATUS, "done": DONE_STATUS, "complete": DONE_STATUS,
    "in_progress": "open", "pending_confirm": "open", "response_needed": "open",
    "active": "open", "followup": "follow_up",
}
# A status that names a kind of row: the row is open, and its type is this.
STATUS_IS_TYPE = {"waiting": "waiting", "awaiting": "waiting", "waiting_on": "waiting"}


def _word(value: str | None) -> str:
    return (value or "").strip().lower().replace("-", "_").replace(" ", "_")


# No ledger_types block means no change: TYPES stays the built-ins.
CONFIG_TYPES, CONFIG_TYPE_ERRORS = config_types(
    _ea_config.load(EA_DIR / "config" / "ea-config.json").get("ledger_types"))
for _err in CONFIG_TYPE_ERRORS:
    print(f"ledger: ea-config.json ledger_types: {_err}", file=sys.stderr)
TYPES.update(CONFIG_TYPES)


def _declared_plugin_types() -> dict:
    """The enabled plugins' ledger_types blocks (plugin_registry). Empty
    outside an owner process, where a plugin type reads as undeclared."""
    try:
        try:
            import plugin_registry as _plugins
        except ModuleNotFoundError:
            from preprocessor import plugin_registry as _plugins
        return _plugins.ledger_types()
    except Exception:
        return {}


def plugin_types(declared: dict) -> tuple[dict, list[str]]:
    """The plugin types the rules read by trait, checked as a config type
    is, and why each refused one was refused. A plugin row keeps any type
    either way (checked_type); an undeclared or refused one keeps today's
    behaviour. These never join TYPES, so a main-EA row cannot use one."""
    types, errors = {}, []
    for plugin, block in sorted(declared.items()):
        found, errs = config_types(block)
        errors += [f"plugin {plugin}: {e}" for e in errs]
        for name, t in found.items():
            if name in types:
                errors.append(f"plugin {plugin}: {name!r}: another plugin declares it")
                types.pop(name)
            else:
                types[name] = t
    return types, errors


# Plugin types only add traits to a word no core or config type uses.
PLUGIN_TYPES, PLUGIN_TYPE_ERRORS = plugin_types(_declared_plugin_types())
for _err in PLUGIN_TYPE_ERRORS:
    print(f"ledger: {_err}", file=sys.stderr)


def _status_filter(text: str) -> list[str]:
    """A --status filter in canonical words; done still matches 'closed'."""
    out: list[str] = []
    for part in text.split(","):
        if not part.strip():
            continue
        w = _word(part)
        s = "open" if w in STATUS_IS_TYPE else STATUS_ALIASES.get(w, w)
        out += [s] + (["closed"] if s == DONE_STATUS else [])
    return sorted(set(out))


def canonical_type(value: str | None) -> str:
    """The type a spelling means: a TYPES key, or a plugin's own type."""
    w = _word(value)
    return TYPE_ALIASES.get(w, w)


def is_waiting(entry: dict) -> bool:
    """Someone else owes this row's deliverable. The user's own send in the
    thread (a nudge, a thank-you, an answer to a side question) never
    finishes it; only their delivery does."""
    return canonical_type(entry.get("type")) in WAITING_TYPES


# Types whose deliverable is the user's own message in the row's thread.
REPLY_TYPES = types_with("closes_on_reply")
REPLY_SHAPED_TYPES = types_with("reply_shaped")
DELIVERABLE_TYPES = types_with("deliverable")
CALENDAR_MATCH_TYPES = types_with("calendar_match")
HIGH_STAKES_TYPES = types_with("high_stakes")
WAITING_TYPES = types_with("waiting")
ON_USER_TYPES = types_with("on_user")

# What finishes a row, declared when it is written (`add --closes-on`):
#   reply       the user's reply to its correspondent (a task that is an
#               email: "send Zion the doc", "confirm the date")
#   submission  an acknowledgement of the submission in its own thread
#   event       the meeting it asks for is on the calendar or answered
#   manual      only the user's word, or a draft that names it (an invite
#               that names it proposes: closure.LINKED_EVENT)
#   lapse       its date passing: a chance that closes (a vote, an RSVP,
#               a registration, a call for nominations, an event), not
#               work still owed after the date (lapses())
# A row without one falls back on its kind: a detector row and a reply
# type close on a reply; everything else needs the user or a link.
CLOSES_ON = ("reply", "submission", "event", "manual", "lapse")

# How a row closes when its writer declared nothing, by its kind: the rule
# the closure policy applies to such a row (closes_on_reply's fallback),
# written down. lodge stores it under DERIVED_CLOSES_ON, beside the
# declared `closes_on` and never in it, so every new row says how it
# closes and the add event records that the word was derived. No closing
# decision reads it: closes_on() returns the declared word alone, and the
# policy reads the row's kind as it always did. how_it_closes() reads the
# declared word, else this one.
#   a plugin's row                                  manual  the plugin ends its own rows
#   a waiting row                                   manual  his own send never finishes it
#   a detector row (response-, priority-,           reply   the row for mail that asks a reply
#     sched-, thread-)
#   by type, below                                  the rest
# "manual" is: his word, or a draft or send that names the row; other
# evidence (an invite that names it among them) proposes. A dated row
# intake made from mail still lapses when its thread asks nothing
# (lapses() reads the thread, not this word), and a row whose mail asks
# for work done elsewhere (a submission, a form) is declared by intake.
DERIVED_CLOSES_ON = "closes_on_derived"
DERIVED_BY_TYPE = {
    "response_needed": "reply",
    "follow_up": "reply",
    "draft_pending": "reply",
    "scheduling": "manual",
    "task": "manual",
    "deadline": "manual",
    "waiting": "manual",
    "reimbursement": "manual",
    "dispute": "manual",
    ITEM: "manual",
}


def closes_on(entry: dict) -> str:
    how = str(entry.get("closes_on") or "").strip().lower()
    return how if how in CLOSES_ON else ""


def derive_closes_on(entry: dict) -> str:
    """The word DERIVED_BY_TYPE and the rules above give a row of this id,
    type and source."""
    if not is_core_row(entry):
        return "manual"
    t = canonical_type(entry.get("type"))
    if t in WAITING_TYPES:
        return "manual"
    if is_detector_row(entry.get("id") or ""):
        return "reply"
    return DERIVED_BY_TYPE.get(t, "manual")


def how_it_closes(entry: dict) -> tuple[str, str]:
    """(the word, "declared" or "derived"): the writer's own `closes_on`,
    else the one the row's kind gives (derive_closes_on)."""
    how = closes_on(entry)
    return (how, "declared") if how else (derive_closes_on(entry), "derived")


def closes_on_reply(entry: dict) -> bool:
    """A send in this row's thread finishes it: a row declared to close on
    a reply, a detector row (the "needs a reply" row) or a row whose type
    is a reply. Any other row is finished by a send only when the draft
    names it (`--ledger-id`); a reply in the same thread about something
    else leaves it open."""
    if is_waiting(entry) or _mail_completion.non_email_work(entry) or _cases.is_case_row(entry):
        return False
    how = closes_on(entry)
    if how:
        return how == "reply"
    return (is_detector_row(entry.get("id") or "")
            or canonical_type(entry.get("type")) in REPLY_TYPES)


def send_finishes(entry: dict) -> bool:
    """A send of a draft written for this row finishes it: a row a reply
    finishes (closes_on_reply), or one that closes by hand ("manual": his
    word, or a draft or send that names it). Never a row waiting on
    someone else, work beyond an email (a submission, a form), a work case's
    row, a plugin's row (the plugin ends its own), or one declared to close
    on a submission, an event or its date: the send only moves those on."""
    if closes_on_reply(entry):
        return True
    if not is_core_row(entry) or is_waiting(entry) or _mail_completion.non_email_work(entry) \
            or _cases.is_case_row(entry):
        return False
    return how_it_closes(entry)[0] == "manual"


def checked_type(value: str | None, source: str | None) -> str:
    """The canonical type for a write; ValueError for a main-EA row whose
    type is not one of TYPES."""
    t = canonical_type(value)
    if source and str(source).startswith("plugin:") and t:
        return t
    if t not in TYPES:
        raise ValueError(f"unknown type {value!r}; use one of: "
                         + ", ".join(f"{k} ({v.meaning})" for k, v in TYPES.items()
                                     if k not in CODE_TYPES))
    return t


def checked_status(value: str | None) -> tuple[str, str]:
    """(status, type it implies or ''); ValueError for an unknown status."""
    w = _word(value)
    if w in STATUS_IS_TYPE:
        return "open", STATUS_IS_TYPE[w]
    s = STATUS_ALIASES.get(w, w)
    if s not in STATUSES:
        raise ValueError(f"unknown status {value!r}; use one of: {', '.join(STATUSES)}")
    return s, ""


def iso_utc(value: str | None) -> str | None:
    """A timestamp as YYYY-MM-DDTHH:MM:SSZ in UTC; a bare date as midnight
    UTC. Anything unparseable is returned unchanged."""
    if not value:
        return value
    text = str(value).strip()
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return value
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def field_name(key: str) -> str:
    """A --set key as the column or metadata key it names: hyphens are
    underscores, and the old JSON names map to their columns."""
    k = key.strip().replace("-", "_")
    return FIELD_ALIASES.get(k, k)


# Core columns that have their own DB columns (everything else goes in metadata)
CORE_COLUMNS = {
    "id", "type", "status", "description", "from_email", "from_name",
    "source_message_id", "conversation_id", "gmail_thread_id",
    "date_identified", "deadline",
    "follow_up_after", "snooze_until", "last_action", "notes", "priority",
    "email_archived", "source", "metadata", "created_at", "updated_at", "closed_at",
    "parent_id",
}

# Metadata only the close policy writes (closure.claim, closure.claim_reject):
# `--set` refuses these keys.
POLICY_META = ("close_claim", "reject_claim")

# Map from old JSON field names to DB column names
FIELD_ALIASES = {
    "from": "from_email",
    "due_by": "deadline",
    "due_date": "deadline",
    "completed_date": "closed_at",
}


# A core (main-EA) row has no source; a plugin's row has `plugin:<name>`,
# set when the row is added through the plugin helper and never changed
# after. One predicate in Python (is_core_row) and one in SQL
# (CORE_ROW_SQL, core_row_sql): a blank source is a core row, and
# `normalize --apply` writes it as NULL.
CORE_ROW_SQL = "(source IS NULL OR source = '')"


def core_row_sql(alias: str = "") -> str:
    """CORE_ROW_SQL for a query that names the ledger table `alias`."""
    col = f"{alias}.source" if alias else "source"
    return f"({col} IS NULL OR {col} = '')"


def is_core_row(row) -> bool:
    """True for a main-EA row (no source, or a blank one), False for a
    plugin's row. `row` is a dict, a sqlite3.Row or None (a core row)."""
    if row is None:
        return True
    try:
        src = row["source"]
    except (KeyError, IndexError, TypeError):
        src = row.get("source") if isinstance(row, dict) else None
    return not str(src or "").strip()


def plugin_source() -> str:
    """The source the plugin helper tags a plugin run's rows with
    (`plugin:<EA_PLUGIN_NAME>`, ea_plugins/ledger.py), or '' outside a
    plugin run."""
    name = (os.environ.get("EA_PLUGIN_NAME") or "").strip()
    return f"plugin:{name}" if name else ""


def _source_filter_sql(source: str | None = None,
                       include_plugins: bool = False, made_items: bool = False) -> tuple[str, list]:
    """Build a source-column filter clause for ledger queries.

    Returns (sql_fragment, params) where sql_fragment is either empty,
    " AND (source IS NULL OR source = '')" (default: main-EA-only rows,
    CORE_ROW_SQL), " AND source = ?" (a specific plugin), or empty
    (include_plugins=True: no filter).

    The fragment begins with " AND " so callers can append it directly
    to an existing WHERE clause. Callers wanting it as a standalone
    WHERE should strip the leading " AND".

    The CLI accepts --source NULL as a synonym for the default
    (main-EA-only) so scripts can be explicit; it is normalized here.

    An item code made as a new row (made_item) is left out unless
    `made_items`: every reader listed rows before such a row existed.
    """
    made = "" if made_items else f" AND NOT {MADE_ITEM_SQL}"
    if source is not None and source.upper() in ("NULL", "NONE"):
        source = None
    if source is not None:
        return (" AND source = ?", [source])
    if not include_plugins:
        return (" AND " + CORE_ROW_SQL + made, [])
    return (made, [])


def _get_db() -> sqlite3.Connection:
    """Open (and initialize if needed) the ledger database."""
    if not _is_owner():
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = guarded_connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    migrate(conn)
    return conn


def migrate(conn) -> dict:
    """Every migration, on an open connection: each earlier one on its own
    (one already done fails and is passed by), then the parts schema in
    one transaction (migrate_parts, whose result this returns). Never
    raises for the parts schema: the ledger works without it."""
    for migration in MIGRATIONS:
        if migration in PARTS_MIGRATIONS:
            continue
        try:
            conn.execute(migration)
        except sqlite3.OperationalError:
            pass  # Column already exists
    return migrate_parts(conn)


def parts_state(conn, *, count: bool = False) -> dict:
    """The parts schema as the database holds it, read-only: "column" (the
    ledger has parent_id), "schema" ({index or trigger: "ok" | "missing" |
    "changed"}), "complete" (all of it, as defined). With `count`: "parts"
    (rows with an item), "items" (rows of type item) and "broken" (parts
    whose item is missing, not an item, not top-level or of another
    source, or that are items themselves); None without the column."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(ledger)").fetchall()}
    have = {(r[0], r[1]): r[2] for r in conn.execute(
        "SELECT type, name, sql FROM sqlite_master WHERE type IN ('index', 'trigger') AND name IN (%s)"
        % ",".join("?" * len(PART_SCHEMA)), tuple(PART_SCHEMA)).fetchall()}
    schema = {}
    for name, sql in PART_SCHEMA.items():
        key = ("index" if name == PART_INDEX else "trigger", name)
        schema[name] = "missing" if key not in have else "ok" if have[key] == sql else "changed"
    out = {"column": "parent_id" in cols, "schema": schema,
           "complete": "parent_id" in cols and all(v == "ok" for v in schema.values())}
    if count:
        if out["column"]:
            out["parts"] = conn.execute("SELECT COUNT(*) FROM ledger WHERE parent_id IS NOT NULL").fetchone()[0]
            out["broken"] = conn.execute(
                "SELECT COUNT(*) FROM ledger p LEFT JOIN ledger i ON i.id = p.parent_id "
                "WHERE p.parent_id IS NOT NULL AND (i.id IS NULL OR i.type IS NOT 'item' "
                "OR i.parent_id IS NOT NULL OR p.type = 'item' OR p.id = p.parent_id "
                "OR TRIM(COALESCE(i.source, '')) != TRIM(COALESCE(p.source, '')))").fetchone()[0]
        else:
            out["parts"] = out["broken"] = None
        out["items"] = conn.execute("SELECT COUNT(*) FROM ledger WHERE type = ?", (ITEM,)).fetchone()[0]
    return out


def migrate_parts(conn) -> dict:
    """Add the parts column, its index and its triggers where missing, and
    put back any whose text is not its definition, in one transaction
    (BEGIN IMMEDIATE, or a savepoint in the caller's). Already complete: one
    read, no lock. Returns {"ok", "added": [names], "error"}; a failure
    rolls everything back and is not raised."""
    try:
        if parts_state(conn)["complete"]:
            return {"ok": True, "added": [], "error": ""}
    except sqlite3.Error as e:
        return {"ok": False, "added": [], "error": f"{type(e).__name__}: {str(e)[:200]}"}
    begun = not conn.in_transaction
    added: list[str] = []
    try:
        conn.execute("BEGIN IMMEDIATE" if begun else "SAVEPOINT ledger_parts")
        state = parts_state(conn)       # again, under the write lock
        if not state["column"]:
            conn.execute(PARTS_COLUMN)
            added.append("parent_id")
        for name, sql in PART_SCHEMA.items():
            if state["schema"][name] == "ok":
                continue
            if state["schema"][name] == "changed":
                kind = "INDEX" if name == PART_INDEX else "TRIGGER"
                conn.execute(f"DROP {kind} IF EXISTS {name}")
            conn.execute(sql)
            added.append(name)
        conn.execute("COMMIT" if begun else "RELEASE ledger_parts")
        return {"ok": True, "added": added, "error": ""}
    except sqlite3.Error as e:
        try:
            if begun:
                conn.rollback()
            else:
                conn.execute("ROLLBACK TO ledger_parts")
                conn.execute("RELEASE ledger_parts")
        except sqlite3.Error:
            pass
        return {"ok": False, "added": [], "error": f"{type(e).__name__}: {str(e)[:200]}"}


def parts_health(db_path: Path | None = None) -> tuple[bool, str]:
    """The sentinel's check of the parts schema (ok, one line): the same
    step every open of the ledger runs (migrate_parts), so it never alerts
    only because nothing opened the ledger since an update, and a schema a
    writer changed is put back here too. A database busy past its timeout
    is tried again at the next check."""
    path = Path(db_path or DB_PATH)
    if not path.exists():
        return True, "no ledger database yet"
    try:
        conn = guarded_connect(path)
    except Exception as e:
        return True, f"parts check skipped: the ledger did not open ({type(e).__name__})"
    try:
        got = migrate_parts(conn)
    finally:
        conn.close()
    if got["ok"]:
        return True, ("the parts column and its guards are in place"
                      + (f" (put back now: {', '.join(got['added'])})" if got["added"] else ""))
    if "locked" in got["error"] or "busy" in got["error"]:
        return True, "the ledger was busy; the parts schema is checked again next time"
    return False, ("the ledger's parts column or its guards could not be added "
                   f"({got['error']}); the assistant works without them, "
                   "and every open of the ledger tries again")


def _source_word(value) -> str:
    """A source as the triggers compare it (TRIM, NULL as blank)."""
    return str(value or "").strip(" ")


def _holds_parts(db, entry_id: str) -> bool:
    try:
        return db.execute("SELECT 1 FROM ledger WHERE parent_id = ? LIMIT 1", (entry_id,)).fetchone() \
            is not None
    except sqlite3.OperationalError:
        return False    # no parts column yet: no row holds parts


def _part_problem(db, entry_id: str, row_type, row_source, parent_id: str) -> str:
    """Why row `entry_id` (of `row_type` and `row_source`) cannot be a part
    of `parent_id`, or "": the triggers' rules, in plain words, checked
    before the write so code gets this error and not the trigger's."""
    if "parent_id" not in {r[1] for r in db.execute("PRAGMA table_info(ledger)").fetchall()}:
        return "the ledger has no parts column yet; the next open of the ledger adds it"
    if parent_id == entry_id:
        return "a row is never its own item"
    item = _sql_row(db, parent_id)
    if item is None:
        return f"no row {parent_id}"
    if item["type"] != ITEM:
        return f"{parent_id} is not an item: only an item holds parts"
    if item["parent_id"]:
        return f"{parent_id} is a part itself: one level only"
    if row_type == ITEM:
        return "an item is never a part"
    if _source_word(item["source"]) != _source_word(row_source):
        return "a part and its item share a source"
    if _holds_parts(db, entry_id):
        return f"{entry_id} holds parts and cannot become a part"
    return ""


def _field(row, key: str):
    if row is None:
        return None
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return row.get(key) if isinstance(row, dict) else None


def is_item(row) -> bool:
    """True for an item: a row of type `item` (which only code writes), the
    request its parts are owed for. Pure, over one row (a dict as get
    reads it, a sqlite3.Row, or None). A row dict of a request row code
    made a work case's item reads with the type it had (shown_type), so
    is_item is False for it there, as every reader saw it in phase A."""
    return canonical_type(_field(row, "type")) == ITEM


def _reader(conn, db_path):
    if conn is not None:
        return conn, False
    return guarded_connect(db_path or DB_PATH, read_only=True), True


def parent_of(row, *, conn=None, db_path: Path | None = None) -> dict | None:
    """The item a part is under, as get reads it; None for a row that is no
    part, or whose item is gone. One read by primary key."""
    pid = _field(row, "parent_id")
    if not pid:
        return None
    db, own = _reader(conn, db_path)
    try:
        found = _sql_row(db, str(pid))
    finally:
        if own:
            db.close()
    return _row_to_dict(found) if found is not None else None


def parts_of(item_id: str, *, conn=None, db_path: Path | None = None) -> list[dict]:
    """The parts under an item, as get reads them, by id (their order on
    screen is the reader's: no date decides it); [] for a row with none, or
    a ledger with no parts column yet. One read on idx_ledger_parent."""
    if not item_id:
        return []
    db, own = _reader(conn, db_path)
    try:
        cur = db.cursor()
        cur.row_factory = sqlite3.Row
        try:
            found = cur.execute("SELECT * FROM ledger WHERE parent_id = ? ORDER BY id",
                                (str(item_id),)).fetchall()
        except sqlite3.OperationalError as e:
            if "no such column" in str(e):
                return []
            raise
    finally:
        if own:
            db.close()
    return [_row_to_dict(r) for r in found]


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# Phase A of the parts design: a work case's request row that code made
# the case's item (case_tree.py) holds the type `item` in its column, which
# the shape's guards need, while every reader keeps reading it as the row
# it was: its row dict (_row_to_dict) and a reader's own query
# (SHOWN_TYPE_SQL) give the type it had (`work.type`). Step A5 moves the
# readers to the item and drops this. A row code made as an item (no type
# before it) reads as `item`; raw reads (patch, the triggers, parts_state,
# item_tree) see the column.
PROMOTED = "request_row"


def shown_type_sql(alias: str = "") -> str:
    """shown_type as SQL over the ledger table (named `alias` in a join)."""
    a = f"{alias}." if alias else ""
    was = f"json_extract({a}metadata, '$.work.type')"
    return (f"(CASE WHEN {a}type = 'item' AND json_valid({a}metadata) THEN (CASE WHEN "
            f"json_extract({a}metadata, '$.work.made') = 'request_row' AND "
            f"COALESCE({was}, '') NOT IN ('', 'item') THEN {was} ELSE {a}type END) ELSE {a}type END)")


def made_item_sql(alias: str = "") -> str:
    """made_item as SQL over the ledger table (named `alias` in a join)."""
    a = f"{alias}." if alias else ""
    return (f"({a}type = 'item' AND COALESCE(CASE WHEN json_valid({a}metadata) THEN "
            f"json_extract({a}metadata, '$.work.made') END, '') NOT IN ('', 'request_row'))")


SHOWN_TYPE_SQL = shown_type_sql()


def shown_type(row) -> str:
    """The type readers see for a row: its own, or for a request row code
    made a work case's item, the type it had (SHOWN_TYPE_SQL)."""
    t = _field(row, "type")
    if t != ITEM:
        return t
    work = _field(row, "work")
    if not isinstance(work, dict):
        try:
            work = json.loads(_field(row, "metadata") or "{}").get("work")
        except (TypeError, ValueError, AttributeError):
            work = None
    was = work.get("type") if isinstance(work, dict) and work.get("made") == PROMOTED else None
    return str(was) if was and was in TYPES and was != ITEM else t


def _row_to_dict(row: sqlite3.Row) -> dict:
    """Convert a database row to a clean dict, merging metadata (never over
    a column)."""
    d = dict(row)
    meta = {}
    if d.get("metadata"):
        try:
            meta = json.loads(d["metadata"])
        except (json.JSONDecodeError, TypeError):
            pass
    del d["metadata"]

    d = {k: v for k, v in d.items() if v is not None}
    if "source" in d and is_core_row(d):
        del d["source"]   # a blank source is a core row's (is_core_row)
    if d.get("type") == ITEM:
        d["type"] = shown_type({"type": ITEM, "work": meta.get("work")})

    if "date_identified" in d and d.get("status") not in ("completed", "closed"):
        try:
            identified = datetime.fromisoformat(d["date_identified"].replace("Z", "+00:00"))
            d["days_stale"] = (datetime.now(timezone.utc) - identified).days
        except (ValueError, TypeError):
            pass

    # A metadata key named like a column never shows over it, nor fills it
    # when it is empty: the column is the row's value (normalize moves an
    # old row's key into its empty column; lodge and patch refuse to write
    # one, column_key_problem).
    columns = set(dict(row)) | CORE_COLUMNS
    d.update({k: v for k, v in meta.items() if k not in columns})
    return d


def _output(data, pretty=False):
    """Print JSON to stdout."""
    indent = 2 if pretty else None
    print(json.dumps(data, indent=indent, default=str))


def _graph_cli(*args) -> dict:
    """Run the mediation-aware graph_actions CLI and parse its JSON tail.

    The CLI, never a graph_client import: under mail mediation the ea-bot
    caller cannot import graph_client (the token is owner-only, so the import
    itself PermissionErrors), and the CLI forwards SAFE verbs to the owner-side
    mediator. A library import here makes every resident-side close skip
    its archive in silence."""
    cmd = [sys.executable, str(Path(__file__).parent / "graph_actions.py"),
           *[str(a) for a in args]]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
        out = p.stdout or ""
        i = out.find("{")
        if i < 0:
            return {"error": f"no JSON from graph_actions (rc={p.returncode}): "
                             f"{(p.stderr or out)[:160]}"}
        r = json.loads(out[i:])
        if isinstance(r, dict) and r.get("status") == "error":
            return {"error": r.get("message", "unknown graph_actions error")}
        return r
    except Exception as e:
        return {"error": str(e)}


def _archive_email(message_id: str) -> dict:
    """Archive an email (mediated CLI). {"archived": True} or {"error": ...}."""
    r = _graph_cli("archive-message", "--message-id", message_id)
    if r.get("error"):
        return {"archived": False, "error": r["error"]}
    if r.get("gone"):
        return {"archived": False, "gone": True, "note": r.get("message", "the message id is stale")}
    return {"archived": True, "new_id": r.get("new_id", r.get("message_id",
                                                              message_id))}


def _archive_conversation(conversation_id: str) -> dict:
    """Archive ALL inbox messages of a conversation (mediated CLI). Kills
    re-derivation: without this, sibling messages left in the inbox re-create
    the obligation the morning after the user closes it."""
    r = _graph_cli("archive-conversation", "--conversation-id", conversation_id)
    if r.get("error"):
        return {"archived": False, "error": r["error"]}
    return {"archived": True, **{k: v for k, v in r.items() if k != "status"}}


# ── Commands ────────────────────────────────────────────────────────────

def _checked_closes_on(value: str) -> str:
    how = str(value or "").strip().lower()
    if how not in CLOSES_ON:
        raise ValueError(f"unknown --closes-on {value!r}; use one of: {', '.join(CLOSES_ON)}")
    return how


def _project_store():
    try:
        import project_store as _ps
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import project_store as _ps
    return _ps


def _place(db, entry_id: str, *, created: bool, project: str | None = None,
           commit: bool = True, by: str = "") -> dict:
    """The project a row this command added or changed goes under:
    `project` (add --project, an id or "none") when given; else, in a
    chat turn in a project room, the room's project
    (project_store.room_link). {} when neither applies. A failure is
    reported in the result and never fails the command: the row is
    written.

    `commit` False places the row in the caller's open transaction (a
    work case's): under a savepoint, so a failure undoes the placement
    alone, and with no commit and no schema script (which would commit).
    A store with no project tables then has no project to place it in.
    `by` is the writer the add event names; the link's event takes it as
    its actor (project_store.link_ledger)."""
    ps = _project_store()
    room = ps.room_project()
    if not project and not room:
        return {}
    factory, db.row_factory = db.row_factory, sqlite3.Row
    saved = False
    try:
        if commit:
            ps.ensure_schema(db)
        else:
            db.execute("SAVEPOINT lodge_place")
            saved = True
        if project:
            out = ps.place_new_row(db, entry_id, project, actor=by or "cli",
                                   source=ps.link_source(by))
            out["by"] = "--project"
        else:
            row = _sql_row(db, entry_id)
            text = f"{row['description'] or ''} {(row['notes'] or '')[:300]}" if row else ""
            out = ps.room_link(db, entry_id, room, text, created=created)
            out["by"] = "room"
        if commit:
            db.commit()
        else:
            db.execute("RELEASE lodge_place")
        return out
    except Exception as e:
        if saved:
            try:
                db.execute("ROLLBACK TO lodge_place")
                db.execute("RELEASE lodge_place")
            except sqlite3.Error:
                pass
        return {"skipped": f"not placed in a project: {str(e)[:160]}"}
    finally:
        db.row_factory = factory


# The modules told when `add` or `update` writes an open main-EA row (each
# in preprocessor/, with row_written(entry_id, created=bool)): the Home
# item briefing's note (home_briefing_queue, a small module of its own so
# the write stays cheap) queues the row for a briefing. A
# module that is not there is skipped; a hook that fails never fails the
# command. The hook runs in the writer's process (often the resident's
# chat turn), so it records the row and returns; the work happens elsewhere.
ROW_WRITTEN_HOOKS = ("home_briefing_queue",)


def _row_written(entry_id: str, *, created: bool) -> None:
    """Tell ROW_WRITTEN_HOOKS that this command added or changed the open
    main-EA row `entry_id`."""
    for name in ROW_WRITTEN_HOOKS:
        mod = sys.modules.get(name) or sys.modules.get(f"preprocessor.{name}")
        if mod is None:
            # Loaded only when its source has the hook: the resident's
            # process cannot cache bytecode in the install tree, so a large
            # module would compile on every write for nothing.
            path = Path(__file__).resolve().parent / f"{name}.py"
            try:
                if "def row_written(" not in path.read_text(encoding="utf-8"):
                    continue
            except OSError:
                continue
            for full in (name, f"preprocessor.{name}"):
                try:
                    mod = importlib.import_module(full)
                    break
                except ImportError:
                    continue
                except Exception as e:
                    print(f"NOTE: {name} did not load, so it was not told of {entry_id}: "
                          f"{str(e)[:160]}", file=sys.stderr)
                    break
        fn = getattr(mod, "row_written", None) if mod is not None else None
        if not callable(fn):
            continue
        try:
            fn(entry_id, created=created)
        except Exception as e:
            print(f"NOTE: {name} was not told of {entry_id}: {str(e)[:160]}", file=sys.stderr)


# ── the row's history: every change is one event ───────────────────────
# lodge (a new row) and patch (any change to one) record what they wrote
# as one `ledger_events` row (closure.record_event), in the same
# transaction as the write; the close policy's own transitions (close,
# propose, confirm, reject, reopen, renew) are recorded by closure.py, and
# hold and unhold by patch under their own kinds. A new row is `add`, any
# other change `update`, with:
#   changed  {field: [old, new]} for short values (a status, a date, a
#            type, a flag, a short metadata value as `meta.<key>`) and for
#            the thread ids and the source message's id, whole
#            (JOIN_FIELDS);
#   text     {field: {"len": [old, new], "sha": [old, new]}} for long text
#            and structured values (a description, notes, a last action,
#            a sender, a thread brief): the fact of the change, never the
#            text twice;
#   what     the owner's act it records, where it is one (later, waiting);
#   verb     the code path; via: the run it came from and whether the
#            process is the owner's.
# The actor is the caller's (`--actor`, or the library caller's word):
# `owner` for his own tap or words, `lane:<name>`, `detector:<name>`,
# `code:<name>`; `unknown` when the caller names none, never a guess.
# `--surface` (home, card, chat) is where it happened, where known.
# A failed event never fails the write (closure.record_event).

UNKNOWN_ACTOR = "unknown"
# Text a row carries (and the sender, which names a person): a length and a
# hash in the event, never the words.
TEXT_FIELDS = frozenset({"description", "notes", "last_action", "from_email", "from_name"})
# Columns every write moves, or that an event never needs.
UNRECORDED = frozenset({"updated_at", "metadata", "id"})
# The thread ids, kept whole in an event whatever their length: a row moved
# to another thread is read back from its history. A part's item too.
THREAD_FIELDS = frozenset({"conversation_id", "gmail_thread_id"})
# Every key that joins a row to mail of the owner's: its thread on either
# provider and its source message (his archive of that message reaches
# the row). Evidence that arrives by a key a model lane set proposes and
# never closes (_thread_set_by_lane).
JOIN_FIELDS = THREAD_FIELDS | {"source_message_id"}
WHOLE_FIELDS = JOIN_FIELDS | {"parent_id"}
# A value this short (and not text) is kept as it is; longer, a hash.
SHORT_CHARS = 80


def _as_map(row) -> dict:
    """A row (sqlite3.Row or dict) as a plain dict with its metadata parsed
    under "_meta"; {} for None."""
    if row is None:
        return {}
    d = dict(row)
    try:
        meta = json.loads(d.get("metadata") or "{}")
    except (json.JSONDecodeError, TypeError):
        meta = {}
    d["_meta"] = meta if isinstance(meta, dict) else {}
    return d


def _digest(value) -> tuple[int, str]:
    if value in (None, ""):
        return 0, ""
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True, default=str)
    return len(text), hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:8]


def _short(field: str, value) -> bool:
    if field in TEXT_FIELDS:
        return False
    if field in WHOLE_FIELDS:
        return value is None or isinstance(value, str)
    return value is None or isinstance(value, (bool, int, float)) or \
        (isinstance(value, str) and len(value) <= SHORT_CHARS)


def row_changes(before, after, *, skip=()) -> dict:
    """What a write changed between two states of one row (sqlite3.Row,
    dict or None for a row that did not exist): {"changed", "text"}, each
    left out when empty. `skip` names fields (or `meta.<key>`) another
    event records."""
    b, a = _as_map(before), _as_map(after)
    pairs = [(k, b.get(k), a.get(k)) for k in sorted(set(b) | set(a))
             if not k.startswith("_") and k not in UNRECORDED]
    bm, am = b.get("_meta") or {}, a.get("_meta") or {}
    pairs += [(f"meta.{k}", bm.get(k), am.get(k)) for k in sorted(set(bm) | set(am))]
    changed, text = {}, {}
    for field, old, new in pairs:
        if field in skip or old == new or (old in (None, "") and new in (None, "")):
            continue
        if _short(field, old) and _short(field, new):
            changed[field] = [old, new]
        else:
            (lo, so), (ln, sn) = _digest(old), _digest(new)
            text[field] = {"len": [lo, ln], "sha": [so, sn]}
    out = {}
    if changed:
        out["changed"] = changed
    if text:
        out["text"] = text
    return out


def _via() -> dict:
    try:
        owner = bool(_is_owner())
    except Exception:
        owner = False
    return {"run": _lane(), "owner": owner}


def _actor(value) -> str:
    return " ".join(str(value or "").split())[:80] or UNKNOWN_ACTOR


def record_change(db, entry_id: str, kind: str, *, before=None, after=None, actor: str = "",
                  surface: str = "", what: str = "", verb: str = "", skip=(), note: str = "",
                  extra: dict | None = None) -> bool:
    """One `add` or `update` event for a change this process just made to
    `entry_id` (before and after as row_changes reads them), in db's open
    transaction. Nothing is recorded when nothing changed. Never raises."""
    try:
        import closure
        if kind not in closure.CHANGE_KINDS:
            raise ValueError(f"not a change kind: {kind}")
        diff = row_changes(before, after, skip=skip)
        if kind != "add" and not diff:
            return False
        ev = {**diff, "via": _via()}
        for k, v in (("what", what), ("verb", verb), ("surface", surface)):
            if v:
                ev[k] = v
        ev.update(extra or {})
        return closure.record_event(db, entry_id, kind, actor=_actor(actor), evidence=ev, note=note)
    except Exception as e:
        print(f"NOTE: the {kind} event of {entry_id} was not recorded: {type(e).__name__}: "
              f"{str(e)[:160]}", file=sys.stderr)
        return False


def _read_row(db, entry_id: str):
    return db.execute("SELECT * FROM ledger WHERE id = ?", (entry_id,)).fetchone()


# What a reopen's own event records (closure.note_reopen): its update event
# leaves these out.
REOPEN_FIELDS = frozenset({"status", "closed_at", "meta.reopened_at", "meta.close_vetoes"})


# ── item_people: the one writer ────────────────────────────────────────
# A link added, raised, filled or removed is a change to its row: one
# `update` event (the #378 shape) whose evidence names each link by role,
# the identifier's kind and a hash of it, never the address or the name.
# lodge folds a new row's links into its `add` event instead (event=False).

def _people_hash(ident: str) -> str:
    return hashlib.sha256(str(ident).encode("utf-8", "replace")).hexdigest()[:8]


def _people_ev(role: str, ident: str, *rest) -> list:
    return [role, str(ident).partition(":")[0], _people_hash(ident), *rest]


def people_link_problem(link) -> str:
    """Why `link` ({role, ident, src, person_id?}) cannot be written, or ''."""
    if not isinstance(link, dict):
        return "a link is a dict"
    if link.get("role") not in PEOPLE_ROLES:
        return f"role is one of {', '.join(PEOPLE_ROLES)}"
    if link.get("src") not in PEOPLE_SRCS:
        return f"src is one of {', '.join(PEOPLE_SRCS)}"
    ident = link.get("ident")
    kind, _, value = str(ident or "").partition(":")
    if kind not in PEOPLE_IDENT_KINDS or not value.strip() or len(str(ident)) > PEOPLE_IDENT_MAX:
        return "ident is mail:, teams:, name: or pid: and a value"
    pid = link.get("person_id")
    if pid is not None and not (isinstance(pid, str) and pid.startswith("p_")):
        return "person_id is a person id or None"
    return ""


def ensure_people_table(db) -> None:
    """The item_people table and its index, where missing (CREATE IF NOT
    EXISTS: no write when they exist)."""
    for sql in ITEM_PEOPLE_SCHEMA:
        db.execute(sql)


def write_people(db, ref: str, *, add=(), remove=(), actor: str, verb: str = "people",
                 surface: str = "", backfill: bool = False, event: bool = True) -> dict:
    """The one writer of item_people, in db's open transaction (it commits
    nothing). `add`: links {role, ident, src, person_id?}; a new (role,
    ident) on the row is written as given (copied people at most
    PEOPLE_COPIED_MAX); one the row has keeps its ident and its writer,
    takes a better src (PEOPLE_SRCS order: a header confirms a lane's
    claim, nothing lowers one) and a person_id when it had none (an owner
    pass). `remove`: (role, ident) pairs. With `event`, one `update` event
    on the row records the change (`backfill` marks the owner's backfill).
    Returns {"added", "raised", "filled", "removed", "skipped", "people"
    (the event's evidence, {} when nothing changed)}. ValueError, with
    nothing written, for a bad link or a row that does not exist."""
    add = list(add or ())
    remove = [tuple(x) for x in remove or ()]
    for link in add:
        problem = people_link_problem(link)
        if problem:
            raise ValueError(f"item_people: {problem}")
    for x in remove:
        if len(x) != 2 or x[0] not in PEOPLE_ROLES:
            raise ValueError("item_people: a removal is (role, ident)")
    if _sql_row(db, ref) is None:
        raise ValueError(f"item_people: no row {ref}")
    ensure_people_table(db)
    at, by = _now(), _actor(actor)
    ev: dict = {"added": [], "raised": [], "filled": [], "removed": []}
    skipped = 0
    for role, ident in remove:
        cur = db.execute("DELETE FROM item_people WHERE ref = ? AND role = ? AND ident = ?", (ref, role, ident))
        if cur.rowcount:
            ev["removed"].append(_people_ev(role, ident))
    for link in add:
        role, ident, src, pid = link["role"], str(link["ident"]), link["src"], link.get("person_id")
        have = db.execute("SELECT person_id, src FROM item_people WHERE ref = ? AND role = ? AND ident = ?",
                          (ref, role, ident)).fetchone()
        if have is None:
            if role == "copied" and db.execute(
                    "SELECT COUNT(*) FROM item_people WHERE ref = ? AND role = 'copied'",
                    (ref,)).fetchone()[0] >= PEOPLE_COPIED_MAX:
                skipped += 1
                continue
            db.execute("INSERT INTO item_people (ref, role, ident, person_id, src, at, by) VALUES (?,?,?,?,?,?,?)",
                       (ref, role, ident, pid, src, at, by))
            ev["added"].append(_people_ev(role, ident, src) + (["person"] if pid else []))
            continue
        old_pid, old_src = have[0], have[1]
        if PEOPLE_SRC_RANK.get(src, 99) < PEOPLE_SRC_RANK.get(old_src, 99):
            db.execute("UPDATE item_people SET src = ? WHERE ref = ? AND role = ? AND ident = ?",
                       (src, ref, role, ident))
            ev["raised"].append(_people_ev(role, ident, old_src, src))
        if old_pid is None and pid:
            db.execute("UPDATE item_people SET person_id = ? WHERE ref = ? AND role = ? AND ident = ?",
                       (pid, ref, role, ident))
            ev["filled"].append(_people_ev(role, ident))
    ev = {k: v for k, v in ev.items() if v}
    if ev and event:
        evidence = {"people": ev, "via": _via(), "verb": verb}
        if surface:
            evidence["surface"] = surface
        if backfill:
            evidence["backfill"] = True
        try:
            import closure
            closure.record_event(db, ref, "update", actor=by, evidence=evidence)
        except Exception as e:
            print(f"NOTE: the people event of {ref} was not recorded: {type(e).__name__}", file=sys.stderr)
    return {"added": len(ev.get("added", ())), "raised": len(ev.get("raised", ())),
            "filled": len(ev.get("filled", ())), "removed": len(ev.get("removed", ())),
            "skipped": skipped, "people": ev}


def _lodge_people(entry_id: str, fields: dict, meta: dict, seen: dict | None, *, verb: str) -> list:
    """The people step's links for a new row (people.lodge_links): built
    from structure, never from a model deciding identity. Never raises: a
    failure leaves the row with no links, and the owner's backfill
    (`people.py link-items`) finds them again."""
    try:
        try:
            from . import people as _people
        except ImportError:
            import people as _people
        return _people.lodge_links(entry_id, fields, meta, seen, verb=verb)
    except Exception as e:
        print(f"NOTE: the people of {entry_id} were not linked: {type(e).__name__}: {str(e)[:160]}",
              file=sys.stderr)
        return []


def link_people(entry_id: str, seen: dict | None = None, *, actor: str, verb: str) -> dict:
    """The people step for a row that exists and whose message is a new one
    (intake's reopen): the links lodge would work out from the row's columns
    and `seen`, added to the ones it has. Nothing is removed. Returns
    write_people's result, {} when nothing was linked. Never raises: the
    owner's backfill finds what a failure leaves out."""
    try:
        entry = get_entry(entry_id)
        # No metadata goes in: the row's thread brief describes the thread
        # before the new message, so a wait it holds is not on this sender.
        links = _lodge_people(entry_id, entry, {}, seen, verb=verb) if entry else []
        if not links:
            return {}
        db = _patch_db(None)
        try:
            db.execute("BEGIN IMMEDIATE")
            out = write_people(db, entry_id, add=links, actor=actor, verb=verb)
            db.commit()
            return out
        finally:
            db.close()      # an open transaction rolls back
    except Exception as e:
        print(f"NOTE: the people of {entry_id} were not linked: {type(e).__name__}: {str(e)[:160]}",
              file=sys.stderr)
        return {}


# ── lodge: the one door a new row comes in by ──────────────────────────
# Every path that creates a row calls lodge(): the CLI's `add` (the model
# lanes, the plugin helper), add_entry (intake's scheduling and priority
# rows), intake's own rows (preprocess.update_ledger_from_analysis), a work
# case's new row (cases._new_row) and a kept-mail row
# (mail_privacy.sync_kept_rows). It always checks, in this order, and
# writes nothing when one refuses: the id is new, a project given can take
# the row, no metadata only the close policy writes, the source (only the
# running plugin's own tag, plugin_source), the status, the type and
# closes_on. It records one `add` event in the insert's transaction, with
# the caller's actor (`by`), surface and verb. Each of LODGE_STEPS runs
# too, unless the caller leaves it out by name, with its reason, in
# `skip`: a step is never left out by taking another path.
LODGE_STEPS = {
    "end_on_add": "row_end_on_add: work its description gives to someone else is stored as "
                  "waiting; a row with no mail and no date takes the date its description names",
    "conversation": "the conversation id read from the message (one mail read) when only the "
                    "message id is given",
    "owner_decisions": "the owner's earlier word on the thread carried to the row "
                       "(carry_owner_decisions)",
    "placement": "the project the row goes under: the one given, or the chat turn's project "
                 "room (_place); in a caller's own transaction it writes there, under a "
                 "savepoint, and commits nothing",
    "row_written": "the note that puts an open main-EA row first for its Home briefing "
                   "(ROW_WRITTEN_HOOKS)",
    "people": "the people the row involves (item_people, people.lodge_links): from structure, "
              "the sender as asker, the other side as waiting_on, the Cc as copied, the record's "
              "about and owed_to; an owner process resolves each to a person at once, any other "
              "leaves person_id for the owner's pass; folded into the add event",
    "thread_keys": "a pending line in thread_keys for a row lodged from a message, with no mail "
                   "read (note_thread_key); a failure to write it never stops the row",
}
# The steps intake leaves out: preprocess.py's rows, add_entry, the
# kept-mail rows.
INTAKE_SKIPS = {
    "end_on_add": "intake keeps the type its detector or the mail record gives: the "
                  "description is the mail's subject, not a line on who does the work",
    "placement": "intake runs on a timer, in no project room, and names no project",
    "row_written": "Home's refresh finds intake's rows by their version; the note puts a chat "
                   "turn's own row first",
}
# The columns a new row may be given; lodge sets created_at and updated_at,
# and metadata comes as a dict under "metadata".
LODGE_COLUMNS = ("type", "status", "description", "from_email", "from_name",
                 "source_message_id", "conversation_id", "gmail_thread_id", "date_identified",
                 "deadline", "follow_up_after", "last_action", "notes", "priority", "source")


def note_thread_key(db, entry_id: str, fields: dict, *, via: str = "lodge") -> bool:
    """A pending thread_keys line for the message a row names (`fields`:
    its source_message_id, conversation_id, gmail_thread_id, from_email),
    written under a savepoint in the caller's transaction. No mail is read
    and nothing is committed. A line already there stays as it is. Never
    raises: a database with no thread_keys table, or any other failure,
    leaves the row's own write untouched and returns False."""
    try:
        mid = str(fields.get("source_message_id") or "").strip()
        if not mid:
            return False
        conv = str(fields.get("conversation_id") or "").strip()
        gmail = str(fields.get("gmail_thread_id") or "").strip()
        hint = "gmail" if (gmail and not conv) or str(entry_id).startswith("gmail-") else ""
        sender = str(fields.get("from_email") or "").strip().lower()[:320]
        db.execute("SAVEPOINT thread_key")
    except Exception:
        return False
    try:
        db.execute("INSERT OR IGNORE INTO thread_keys (entry_id, message_id, provider, thread_id, "
                   "from_email, via, noted_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (entry_id, mid, hint, conv or gmail, sender, via, _now()))
        db.execute("RELEASE thread_key")
        return True
    except Exception:
        try:
            db.execute("ROLLBACK TO thread_key")
            db.execute("RELEASE thread_key")
        except Exception:
            pass
        return False


def _sql_row(db, entry_id: str):
    """The row as sqlite3.Row on any connection, whatever its row factory."""
    cur = db.cursor()
    cur.row_factory = sqlite3.Row
    return cur.execute("SELECT * FROM ledger WHERE id = ?", (entry_id,)).fetchone()


def _lodge_db(db_path: Path | None) -> sqlite3.Connection:
    if db_path is None:
        return _get_db()
    conn = guarded_connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def _checked_skips(skip, project: str) -> dict:
    out = dict(skip or {})
    for step, why in out.items():
        if step not in LODGE_STEPS:
            raise ValueError(f"no lodge step {step!r}; the steps are: {', '.join(LODGE_STEPS)}")
        if not str(why or "").strip():
            raise ValueError(f"lodge leaves out {step!r} only with its reason")
    if project and "placement" in out:
        raise ValueError("a project is given and placement is left out")
    return out


def lodge(fields: dict, *, by: str, surface: str = "", verb: str = "lodge",
          skip: dict | None = None, project: str | None = None,
          conn: sqlite3.Connection | None = None, db_path: Path | None = None,
          parent_id: str = "", item_type: bool = False, people: dict | None = None,
          before_event: dict | None = None) -> dict:
    """Create one ledger row from `fields` (LODGE_COLUMNS, an "id", and
    the row's first metadata as a dict under "metadata"). A column given is
    written as given (None is NULL, "" is ""); one not given is NULL, or
    the table's default. `date_identified` is stored in UTC
    (iso_utc), now when not given.

    `by` is the actor its `add` event names (owner, lane:<name>,
    detector:<name>, code:<name>); `surface` and `verb` go in the event.
    `skip` maps a LODGE_STEPS name to why this caller leaves it out.
    `project` places the row (an id, or "none"). With `conn`, the row, its
    event and its placement are written in the caller's open transaction
    and nothing is committed (the caller commits or rolls back); without
    it, lodge opens the ledger (`db_path`, else DB_PATH).

    Structure is code's alone, by two arguments no command line passes:
    `parent_id` lodges the row as a part of that item (checked as the
    triggers check it, _part_problem; recorded in the add event's
    `changed`), and `item_type` lets the row be an item (type `item`,
    CODE_TYPES), which is refused otherwise. An item keeps its type through
    the end-on-add step.

    `people` is what the caller saw of the row's people beyond its columns
    (people.lodge_links: the headers' To, Cc and sender's name, the local
    model's record, a lane's role claims); the people step reads it.

    `before_event` ties the new row to a meeting, as patch's argument of
    that name does: its deadline is derived from the tie (tie_due).

    Returns {"added": True, "id", "entry" (the stored row, as get reads
    it), "told" (what row_end_on_add tells the writer), "project" (when
    placed)}, or {"added": False, "exists": True, "id"} when the id is
    taken. Raises ValueError, with nothing written, for a row a check
    refuses."""
    fields = dict(fields)
    entry_id = str(fields.pop("id", "") or "")
    meta = dict(fields.pop("metadata", None) or {})
    if "parent_id" in fields:
        raise ValueError(PARENT_FIELD_REFUSED)
    problem = column_key_problem(meta)
    if problem:
        raise ValueError(problem)
    unknown = sorted(set(fields) - set(LODGE_COLUMNS))
    if unknown:
        raise ValueError(f"lodge takes no column {', '.join(unknown)}")
    if not entry_id or not fields.get("type"):
        raise ValueError("a new row needs an id and a type")
    project = (project or "").strip()
    skip = _checked_skips(skip, project)
    own = conn is None
    db = _lodge_db(db_path) if own else conn
    try:
        if _sql_row(db, entry_id) is not None:
            return {"added": False, "exists": True, "id": entry_id}
        if project:
            ps = _project_store()
            factory, db.row_factory = db.row_factory, sqlite3.Row
            try:
                if own:     # the schema script commits: never in a caller's transaction
                    ps.ensure_schema(db)
                problem = ps.project_error(db, project)
            except Exception as e:
                problem = f"the project store cannot be read: {str(e)[:160]}"
            finally:
                db.row_factory = factory
            if problem:
                raise ValueError(f"--project {project}: {problem}")
        policy = next((k for k in meta if k in POLICY_META), None)
        if policy:
            raise ValueError(f"--set {policy} is refused: only `close --user-said` and "
                             f"`reject --user-said` write it")
        if TIE_KEY in meta:
            raise ValueError(TIE_REFUSED)
        if before_event is not None:
            if fields.get("deadline"):
                raise ValueError(TIE_DEADLINE_REFUSED)
            meta[TIE_KEY] = _checked_tie(before_event)
            fields["deadline"] = tie_due(meta[TIE_KEY])
        # A source marks a plugin's row, which every core list leaves out:
        # only the plugin helper's own tag, in a plugin run, sets one.
        if "source" in fields:
            src = str(fields.get("source") or "").strip()
            if src and src != plugin_source():
                raise ValueError(f"source {src!r} is refused: only the plugin helper "
                                 "(python3 -m ea_plugins.ledger add) tags a row, with its own "
                                 "plugin's source, in that plugin's run")
            fields["source"] = src or None
        status, implied_type = checked_status(fields.get("status") or "open")
        fields["status"] = status
        fields["type"] = checked_type(implied_type or fields["type"], fields.get("source"))
        if fields["type"] in CODE_TYPES and not item_type:
            raise ValueError(ITEM_REFUSED_ADD)
        if meta.get("closes_on"):
            meta["closes_on"] = _checked_closes_on(meta["closes_on"])
        parent_id = str(parent_id or "")
        if parent_id:
            problem = _part_problem(db, entry_id, fields["type"], fields.get("source"), parent_id)
            if problem:
                raise ValueError(f"parent_id: {problem}")

        # Every closure signal on mail joins on the thread's id: read it
        # from the message when only the message id is given.
        if "conversation" not in skip and fields.get("source_message_id") \
                and not fields.get("conversation_id") and not fields.get("gmail_thread_id"):
            fields["conversation_id"] = _derive_conversation_id(fields["source_message_id"])
        told = {}
        if "end_on_add" not in skip and status in OPEN_STATUSES:
            told = row_end_on_add(entry_id, fields, meta)
            retyped = told.pop("type", fields["type"])
            if fields["type"] not in CODE_TYPES:
                fields["type"] = retyped
        # Every row says how it closes: the word its writer declared, else
        # the one its kind gives, recorded as derived (DERIVED_CLOSES_ON).
        if meta.get("closes_on"):
            meta.pop(DERIVED_CLOSES_ON, None)
        else:
            meta[DERIVED_CLOSES_ON] = derive_closes_on(
                {"id": entry_id, "type": fields["type"], "source": fields.get("source")})

        # The people step: links worked out (and, in an owner process,
        # resolved in the people store) before the insert, so no store is
        # opened while this write holds the ledger.
        plinks = [] if "people" in skip else _lodge_people(entry_id, fields, meta, people, verb=verb)

        now = _now()
        given = fields.get("date_identified")
        fields["date_identified"] = iso_utc(given) if given is not None else now
        cols = ["id", *(c for c in LODGE_COLUMNS if c in fields), "metadata", "created_at",
                "updated_at"]
        values = [entry_id, *(fields[c] for c in LODGE_COLUMNS if c in fields),
                  json.dumps(meta), now, now]
        if parent_id:
            cols.append("parent_id")
            values.append(parent_id)
        try:
            db.execute(f"INSERT INTO ledger ({', '.join(cols)}) "
                       f"VALUES ({', '.join('?' * len(cols))})", values)
        except sqlite3.IntegrityError:
            if _sql_row(db, entry_id) is not None:   # another writer took the id first
                return {"added": False, "exists": True, "id": entry_id}
            raise
        linked = {}
        if plinks:
            db.execute("SAVEPOINT lodge_people")
            try:
                linked = write_people(db, entry_id, add=plinks, actor=by, verb=verb, event=False)["people"]
                db.execute("RELEASE lodge_people")
            except (ValueError, sqlite3.Error) as e:
                db.execute("ROLLBACK TO lodge_people")
                db.execute("RELEASE lodge_people")
                print(f"NOTE: the people of {entry_id} were not linked: {str(e)[:160]}", file=sys.stderr)
        record_change(db, entry_id, "add", after=_sql_row(db, entry_id), actor=by,
                      surface=surface, verb=verb, extra={"people": linked} if linked else None)
        if parent_id:
            roll_up(db, parent_id, cause={"kind": "add", "part": entry_id})
        if "thread_keys" not in skip:
            note_thread_key(db, entry_id, fields)
        if own:
            db.commit()
        placed = {} if "placement" in skip else \
            _place(db, entry_id, created=True, project=project or None, commit=own, by=by)
        if "owner_decisions" not in skip:
            # A row on a thread the owner already decided carries his word.
            _carry_owner_decisions(db, entry_id)
            if own:
                db.commit()
        stored = _sql_row(db, entry_id)
    finally:
        if own:
            db.close()
    if "row_written" not in skip and stored["status"] in OPEN_STATUSES and is_core_row(stored):
        _row_written(entry_id, created=True)
    out = {"added": True, "id": entry_id, "entry": _row_to_dict(stored), "told": told}
    if placed:
        out["project"] = placed
    return out


# ── patch: the one door a change to a row comes in by ──────────────────
# Every write to an existing row calls patch(): the CLI's `update`, the
# library setters (set_metadata, set_last_action, note_reply), hold and
# unhold, the archive flag a close sets, the code's sweeps (resurrect_*,
# normalize, repair-ids, the owner's earlier word), intake's reopen and its
# draft-claim note (preprocess.py), the work cases (cases.py) and the
# letter migration (letters.py), the mail sync (ledger_sync.py), the
# nightly reconcile (ledger_reconcile.py) and the kept-mail rows
# (mail_privacy.py), and closure.py's repeat fold and card stamps. A close
# (closure.settle's decision, its sibling sweep included) comes in by
# write_close, below. The close policy's own state (a proposal, a claim, a
# reject's vetoes: closure._write_meta) stays closure's.
#
# One transaction: the row is read under the write lock (BEGIN IMMEDIATE,
# or inside the caller's open transaction), the change is worked out from
# that read (a column or a metadata key may be given as a function of its
# current value), and the row, its event and a reopen's own event are
# written together. Two writers that change different metadata keys never
# lose each other's. With `conn`, nothing is committed: the caller's
# transaction holds the change (a connection in autocommit mode gets its
# own short transaction, as each of its statements does).
#
# It always checks, and writes nothing when one refuses: the columns are
# columns; closes_on, the status and the type are words of the vocabulary
# (a status that names a type sets it); the source never changes; no
# close-policy metadata (POLICY_META); no close of an open row (that is
# closure.settle's). It always: reopens a closed row set open the way every
# reopen is (closure.note_reopen: its event, a veto on what closed it,
# reopened_at, and archive_not_evidence after an archive's close), or as
# intake's renew (`renew`, closure.note_renew); calls status_changed once
# when the status changes; records the write's event. Each of PATCH_STEPS
# runs too, unless the caller names it in `skip` with its reason.
#
# The event: one `update` (row_changes: old and new for short values and
# for the thread ids, a length and a hash for text), or the transition the
# caller names (`kind`: hold, unhold, fold) with its own evidence and
# signal; none when nothing changed. A reopen keeps its own event beside
# the update, which leaves out what the reopen records. A write under
# `quiet` records none: QUIET names the refreshes that are not work on the
# item, and such a write changes its own metadata key and nothing else.
#
# A close is closure.settle's decision, and its row change comes in by
# write_close (below), patch's sibling: the same transaction, lock and
# status hook, and the `close` event as the write's one event.
PATCH_STEPS = {
    "hold": "a status, a snooze date or a follow-up date set on the row is a new decision on "
            "it: the owner's hold ends for good",
    "closed_note": "a new last action on a closed row keeps the closing line as closed_note, "
                   "since the new one replaces it",
    "closed_at": "a closed row set completed again is closed again now: closed_at is stamped",
    "demote": "a reopen of a close made at once moves its signal back to proposing "
              "(closure_policy.demote_now, in closure.note_reopen)",
}
# The refreshes a sync rewrites many times a day: not activity on the item,
# so no event. A quiet write changes only the key its reason names.
QUIET = {
    "thread_brief": "the mail sync rewrites the thread's brief whenever its mail moves",
    "rule_level": "the mail sync labels a row with the level the owner's privacy rules give "
                  "it, and takes the label off when none holds it",
    "kept_received": "the kept-mail sync stamps the newest record of the thread it has read",
    "elsewhere": "the answered-elsewhere record's newest time, count and per-thread times move "
                 "with each further send in a thread it names; its start, its end and a new "
                 "conversation are events",
}
QUIET_META = frozenset(QUIET)
# The transitions patch records in place of an `update` for its caller
# (a fold: a repeat's newer date handed to the row it repeats,
# closure.fold_duplicate).
PATCH_KINDS = ("update", "hold", "unhold", "fold")
# The columns a write may change (updated_at moves with `touch`); a part's
# item only by patch's own parent_id.
PATCH_COLUMNS = frozenset(CORE_COLUMNS - {"id", "metadata", "created_at", "updated_at", "parent_id"})
# What a renew's own event records (closure.note_renew): its update event
# leaves these out.
RENEW_FIELDS = frozenset({"status", "closed_at", "meta.renewed_at", "meta.close_vetoes"})


class _Drop:
    def __repr__(self) -> str:
        return "ledger.DROP"


# A metadata value that removes its key.
DROP = _Drop()

# A row tied to a meeting (calendar_people): {"id", "calendar", "start",
# "all_day", "lead_days", "why", "checked_at"}, and "gone" once the meeting
# is. Written only through patch's and lodge's named argument
# `before_event`, after calendar_people.check_tie read the calendars; the
# row's deadline is then derived from it (tie_due), never set by hand.
TIE_KEY = "before_event"
TIE_KEYS = ("id", "calendar", "start", "lead_days")
TIE_REFUSED = (f"--set {TIE_KEY} is refused: `--before-event <event id>` ties a row to a meeting, "
               "once the calendars show it")
TIE_DEADLINE_REFUSED = ("this row's date follows its meeting: leave out --deadline, or untie it first "
                        "with --before-event none")
# Who a meeting of a row is with: its counterparts (people.COUNTERPART_ROLES).
TIE_ROLES = ("asker", "owed_to", "waiting_on", "about")


def tie_due(tie: dict) -> str:
    """The date a tied row is due (YYYY-MM-DD): the meeting's day on the
    owner's clock less its lead; the day it was found gone, once it is."""
    if tie.get("gone"):
        return _local_date_of(tie["gone"])
    start = str(tie.get("start") or "")
    day = date.fromisoformat(start[:10] if tie.get("all_day") else _local_date_of(start))
    return (day - timedelta(days=int(tie.get("lead_days") or 0))).isoformat()


def _checked_tie(tie) -> dict:
    if tie is DROP:
        return tie
    if not isinstance(tie, dict) or not all(tie.get(k) not in (None, "") for k in TIE_KEYS):
        raise ValueError(f"{TIE_KEY}: a tie names the meeting's {', '.join(TIE_KEYS)}")
    tie_due(tie)    # a start that is no date raises
    return dict(tie)


def tie_people(db, entry_id: str) -> list[str]:
    """Who a meeting of row `entry_id` is with, as calendar_people takes
    them: each counterpart link of the row and of its item (TIE_ROLES) as
    its person id, else its address or name, and the row's sender."""
    row = _sql_row(db, entry_id)
    if row is None:
        return []
    row = dict(row)
    refs = [str(row.get("parent_id") or "")]
    out: list[str] = []
    try:
        marks = ",".join("?" * len(TIE_ROLES))
        got = db.execute(f"SELECT ident, person_id FROM item_people WHERE ref IN (?, ?) AND role IN ({marks}) "
                         "ORDER BY ref, role, ident", (entry_id, refs[0], *TIE_ROLES)).fetchall()
    except sqlite3.Error:
        got = []
    for ident, pid in got:
        kind, _, value = str(ident or "").partition(":")
        out.append(str(pid) if pid else (value if kind in ("mail", "name", "pid") else ""))
    out.append(str(row.get("from_email") or ""))
    return [x for x in dict.fromkeys(out) if x]


# ── Roll-up: an item follows its parts (issue #381) ─────────────────────
# An item (type `item`) takes no evidence of its own. It closes when its
# last open part closes (parts_done; parts_declined when every part ended
# in a decline). A part the owner reopens reopens it (part_reopened); a
# part a new message renews, or a new open part, renews it; an item left
# with no part when a part is taken out closes (item_emptied). The owner's
# word on the whole item closes its open parts first, then the item
# (closure.settle's item branch), and roll-up stands aside for that item
# meanwhile (holding_roll_up). The closing signals are structural
# (closure.STRUCTURAL_SIGNALS): decisive, never the owner's word, never a
# signal the hill climb or the close labels learn from.
#
# A work case's item (it carries the case's link: cases.is_case_row)
# follows its case, not its parts, while the case store is the writer
# (phase A of the parts design): the case store closes it when the case
# closes, as it always closed the case's own row, and case_tree.sync keeps
# the rows in step with the store. Roll-up leaves such an item alone, so
# the two never both close it and never disagree.
ROLLUP_ACTOR = "code:roll_up"
PARTS_DONE = "parts_done"
PARTS_DECLINED = "parts_declined"
ITEM_EMPTIED = "item_emptied"
PART_REOPENED = "part_reopened"
ROLLUP_SIGNALS = frozenset({PARTS_DONE, PARTS_DECLINED, ITEM_EMPTIED})
# A part that ended in one of these was declined, not done.
DECLINE_SIGNALS = frozenset({"user_declined"})
ITEM_REFUSAL = "an item closes when its parts do; name the part"
_HELD: contextvars.ContextVar = contextvars.ContextVar("ledger_rollup_held", default=frozenset())


@contextlib.contextmanager
def holding_roll_up(item_id: str):
    """Roll-up leaves `item_id` alone inside: the item's own close on the
    owner's word (its open parts close first, then the item) or its own
    reopen."""
    token = _HELD.set(_HELD.get() | {str(item_id)})
    try:
        yield
    finally:
        _HELD.reset(token)


def work_of(row) -> dict:
    """An item's `work` metadata ({kind, case_id, made}), {} for none: a
    row as get reads it (metadata merged), a sqlite3.Row or a dict with its
    metadata as text."""
    if row is None:
        return {}
    work = row.get("work") if isinstance(row, dict) else None
    if not isinstance(work, dict):
        work = _meta_of(row).get("work") if _field(row, "metadata") is not None else None
    return work if isinstance(work, dict) else {}


def made_item(row) -> bool:
    """True for an item code made as a new row (for a work case with no
    request row of its own), not a row it promoted to be the item: a reader
    that listed rows before items existed leaves such a row out, since it
    never saw one."""
    return is_item(row) and str(work_of(row).get("made") or "") not in ("", "request_row")


# made_item as SQL, for a reader's own query of the table.
MADE_ITEM_SQL = made_item_sql()


def _closing_signal(row) -> str:
    by = _meta_of(row).get("closed_by")
    return str(by.get("signal") or "") if isinstance(by, dict) else ""


def rollup_plan(item_status: str, parts: list, cause: str = "close") -> dict:
    """What roll-up does to an item, pure: `parts` are (status, closing
    signal) pairs, `cause` what moved (close, reopen, renew, add, move).
    {"action": "close" | "reopen" | "renew" | "none", "signal"}."""
    open_parts = [p for p in parts if p[0] in OPEN_STATUSES]
    if item_status in OPEN_STATUSES:
        if not parts:
            return ({"action": "close", "signal": ITEM_EMPTIED} if cause == "move"
                    else {"action": "none", "signal": ""})
        if open_parts:
            return {"action": "none", "signal": ""}
        declined = all(sig in DECLINE_SIGNALS for _st, sig in parts)
        return {"action": "close", "signal": PARTS_DECLINED if declined else PARTS_DONE}
    if open_parts and cause in ("reopen", "renew", "add", "move"):
        return {"action": "reopen" if cause == "reopen" else "renew",
                "signal": PART_REOPENED if cause == "reopen" else ""}
    return {"action": "none", "signal": ""}


ROLLUP_NOTES = {PARTS_DONE: "Every part is done", PARTS_DECLINED: "Every part was declined",
                ITEM_EMPTIED: "No part is left"}


def roll_up(db, item_id: str, *, cause: dict) -> dict:
    """Make the item's stored status agree with its parts, in db's open
    transaction (rollup_plan): a close goes through closure.settle (its
    item branch), a reopen or renewal through patch. Idempotent; a close
    another process made first is skipped (write_close). A work case's
    item, an item roll-up holds and a row that is no item are left alone.
    Returns {"action", "why"?, "signal"?}."""
    item_id = str(item_id or "")
    if not item_id or item_id in _HELD.get():
        return {"action": "none", "why": "held"}
    item = _sql_row(db, item_id)
    if item is None or not is_item(item):
        return {"action": "none", "why": "no item"}
    if _cases.is_case_row(_row_to_dict(item)):
        return {"action": "none", "why": "a work case's item follows its case"}
    kind = str(cause.get("kind") or "close")
    parts = [(r["status"], _closing_signal(r)) for r in _part_rows(db, item_id)]
    plan = rollup_plan(item["status"], parts, kind)
    if plan["action"] == "none":
        return {"action": "none"}
    factory = db.row_factory
    try:
        if plan["action"] == "close":
            res = _closure_mod().settle(db, item_id, signal=plan["signal"], actor=ROLLUP_ACTOR,
                                        note=ROLLUP_NOTES[plan["signal"]],
                                        evidence={"parts": len(parts), "cause": cause}, sweep=False)
            return {"action": str(res.get("action") or ""), "signal": plan["signal"]}
        with holding_roll_up(item_id):
            patch(item_id, {"status": "open"}, actor=ROLLUP_ACTOR, verb="roll_up",
                  note=f"a part is open again: {cause.get('part') or ''}"[:200],
                  renew=_now() if plan["action"] == "renew" else "", reopen_signal=plan["signal"],
                  reopen_actor=ROLLUP_ACTOR,
                  skip={"demote": "an item a part reopened says nothing of its closing signal"},
                  conn=db)
        return {"action": plan["action"], "signal": plan["signal"]}
    finally:
        db.row_factory = factory


def _part_rows(db, item_id: str) -> list:
    cur = db.cursor()
    cur.row_factory = sqlite3.Row
    try:
        return cur.execute("SELECT * FROM ledger WHERE parent_id = ? ORDER BY id", (item_id,)).fetchall()
    except sqlite3.OperationalError:
        return []   # no parts column yet


def _last_kind(db, entry_id: str) -> str:
    try:
        r = db.execute("SELECT kind FROM ledger_events WHERE entry_id = ? ORDER BY seq DESC LIMIT 1",
                       (entry_id,)).fetchone()
    except sqlite3.OperationalError:
        return ""
    return str(r[0]) if r else ""


def status_changed(db, entry_id: str, old: str, new: str) -> None:
    """Called once for each write that changes a row's status (patch, and
    write_close for every close), in the write's transaction, after the
    write's own events. A part's close, reopen or renewal rolls up to its
    item (roll_up); a move between open states (Later, waiting) does not."""
    if (old in OPEN_STATUSES) == (new in OPEN_STATUSES):
        return None
    row = _sql_row(db, entry_id)
    pid = row["parent_id"] if row is not None and "parent_id" in row.keys() else None
    if not pid:
        return None
    kind = "close" if old in OPEN_STATUSES else (
        "renew" if _last_kind(db, entry_id) == "renew" else "reopen")
    roll_up(db, str(pid), cause={"kind": kind, "part": entry_id})
    return None


def _apply(db, entry_id: str, before, sets: dict, *, hook: bool = True):
    """Write `sets` to the row (read as `before` under the write lock) and
    call status_changed when its status moved, unless `hook` is False (the
    caller calls it after its own events). The row after the write."""
    if not sets:
        return before
    db.execute(f"UPDATE ledger SET {', '.join(f'{c} = ?' for c in sets)} WHERE id = ?",
               (*sets.values(), entry_id))
    after = _sql_row(db, entry_id)
    old, new = dict(before).get("status"), dict(after).get("status")
    if new != old and hook:
        status_changed(db, entry_id, old, new)
    return after


def _one_write(db, write, *, own: bool) -> dict:
    """Run `write()` (it returns a dict with "changed") as one write: under
    the write lock (BEGIN IMMEDIATE when no transaction is open, else in the
    caller's) and a savepoint that a failure rolls back. A write that
    changed nothing gives back a lock it took at once; one this call began
    is committed when the connection is its own or in autocommit mode, and
    is otherwise the caller's to commit."""
    begun = False
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
        begun = True
    db.execute("SAVEPOINT ledger_patch")
    try:
        out = write()
    except BaseException:
        db.execute("ROLLBACK TO ledger_patch")
        db.execute("RELEASE ledger_patch")
        if begun:
            db.rollback()
        raise
    db.execute("RELEASE ledger_patch")
    if begun and not out["changed"]:
        db.rollback()       # nothing written: the write lock goes back at once
    elif own or (begun and _autocommits(db)):
        db.commit()
    return out


def _closure_mod():
    try:
        import closure
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import closure
    return closure


def _checked_patch_skips(skip) -> dict:
    out = dict(skip or {})
    for step, why in out.items():
        if step not in PATCH_STEPS:
            raise ValueError(f"no patch step {step!r}; the steps are: {', '.join(PATCH_STEPS)}")
        if not str(why or "").strip():
            raise ValueError(f"patch leaves out {step!r} only with its reason")
    return out


def _checked_quiet(quiet: str, fields: dict, meta, touch: bool, kind: str) -> None:
    if quiet not in QUIET:
        raise ValueError(f"no quiet reason {quiet!r}; the reasons are: {', '.join(QUIET)}")
    if fields or touch or kind != "update" or not isinstance(meta, dict) or set(meta) != {quiet}:
        raise ValueError(f"a quiet write ({quiet}) changes the {quiet!r} key and nothing else")


def _patch_db(db_path: Path | None) -> sqlite3.Connection:
    conn = guarded_connect(db_path or DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _autocommits(db) -> bool:
    return db.isolation_level is None or getattr(db, "autocommit", None) is True


def patch(entry_id: str, fields: dict | None = None, meta=None, *, actor: str, surface: str = "",
          verb: str = "patch", what: str = "", note: str = "", kind: str = "update",
          evidence=None, quiet: str = "", skip: dict | None = None, touch: bool = True,
          renew: str = "", reopen_actor: str = "", signal: str = "",
          conn: sqlite3.Connection | None = None, db_path: Path | None = None,
          parent_id=None, item_type: bool = False, reopen_signal: str = "",
          before_event=None) -> dict:
    """Change one existing row: `fields` (PATCH_COLUMNS) and `meta`
    (metadata keys merged into the row's; DROP removes one). A value may be
    a function of the current one (None for a key the row lacks; DROP
    leaves it out), called on the row as read under the write lock. `meta`
    may also be a function from the whole metadata dict to the new one.
    `touch` stamps updated_at (work on the item).

    `actor` is the event's (owner, lane:<name>, detector:<name>,
    code:<name>); `surface`, `verb`, `what` and `note` go in it. `kind`
    names a transition (hold, unhold, fold) recorded with `evidence` and
    `signal` in place of the update event. `quiet` names a refresh (QUIET)
    that records none.
    `skip` maps a PATCH_STEPS name to why this caller leaves it out.
    `renew` is the time of the new message a closed row opens again on
    (intake's renew, closure.note_renew); `reopen_actor` is the reopen's
    actor when it is not `actor`. With `conn`, everything is written in the
    caller's transaction and nothing is committed; without it, patch opens
    the ledger (`db_path`, else DB_PATH).

    Structure is code's alone, by two arguments no command line passes:
    `parent_id` puts the row under that item (checked as the triggers check
    it, _part_problem), or takes it out with DROP; None leaves it. The
    change is in the update event's `changed`, old and new, whole.
    `item_type` lets the write make the row an item or change an item's
    type (CODE_TYPES), which is refused otherwise; an item that holds parts
    keeps its type either way. A part that moves rolls both items up
    (roll_up). `reopen_signal` names a reopen's own signal in its event
    (roll-up's part_reopened), in place of the closing one.

    `before_event` ties the row to a meeting (TIE_KEY: the tie
    calendar_people.check_tie or follow gives) and sets its deadline from
    it (tie_due); DROP unties it and leaves the date it has. No other
    write sets the tie, and on a tied row a `deadline` another write gives
    is left out: the meeting decides the date. A tie to a meeting that is
    gone also ends the owner's hold.

    Returns {"found", "id", "changed", "before", "after" (sqlite3.Row),
    "reopened", "event"}; "found" False, with nothing written, when there
    is no such row. Raises ValueError, with nothing written, for a write a
    check refuses."""
    fields = dict(fields or {})
    if "parent_id" in fields:
        raise ValueError(PARENT_FIELD_REFUSED)
    if isinstance(meta, dict):
        # A key named like a column may only be taken out (DROP: the repair).
        problem = column_key_problem(k for k, v in meta.items() if v is not DROP)
        if problem:
            raise ValueError(problem)
    if parent_id is not None and (kind != "update" or quiet):
        raise ValueError("parent_id: a part's item moves in an update write, with its event")
    unknown = sorted(set(fields) - PATCH_COLUMNS)
    if unknown:
        raise ValueError(f"patch takes no column {', '.join(unknown)}")
    if kind not in PATCH_KINDS:
        raise ValueError(f"patch records no {kind!r} event; the kinds are: {', '.join(PATCH_KINDS)}")
    skip = _checked_patch_skips(skip)
    if quiet:
        _checked_quiet(quiet, fields, meta, touch, kind)
    if isinstance(meta, dict):
        policy = next((k for k in meta if k in POLICY_META), None)
        if policy:
            raise ValueError(f"--set {policy} is refused: only `close --user-said` and "
                             f"`reject --user-said` write it")
        if TIE_KEY in meta:
            raise ValueError(TIE_REFUSED)
    if before_event is not None:
        before_event = _checked_tie(before_event)
    own = conn is None
    db = _patch_db(db_path) if own else conn
    try:
        return _one_write(db, lambda: _patch_row(
            db, entry_id, fields, meta, actor=actor, surface=surface, verb=verb, what=what,
            note=note, kind=kind, evidence=evidence, quiet=quiet, skip=skip, touch=touch,
            renew=renew, reopen_actor=reopen_actor, signal=signal, parent_id=parent_id,
            item_type=item_type, reopen_signal=reopen_signal, before_event=before_event), own=own)
    finally:
        if own:
            db.close()


def _patch_row(db, entry_id: str, fields: dict, meta, *, actor: str, surface: str, verb: str,
               what: str, note: str, kind: str, evidence, quiet: str, skip: dict, touch: bool,
               renew: str, reopen_actor: str, signal: str, parent_id, item_type: bool,
               reopen_signal: str = "", before_event=None) -> dict:
    """patch's read, checks and write, in its transaction."""
    closure = _closure_mod()
    row = _sql_row(db, entry_id)
    if row is None:
        return {"found": False, "id": entry_id, "changed": False, "before": None, "after": None,
                "reopened": False, "event": False}
    cur = dict(row)     # a column a table lacks reads as None (a scratch table in a test)
    prior = _meta_of({"metadata": cur.get("metadata")})
    new = {col: (val(cur.get(col)) if callable(val) else val) for col, val in fields.items()}
    if callable(meta):
        m = dict(meta(dict(prior)) or {})
        if any(m.get(k) != prior.get(k) for k in POLICY_META):
            raise ValueError("close-policy metadata is written only by `close --user-said` and "
                             "`reject --user-said`")
        problem = column_key_problem(k for k in m if k not in prior or m[k] != prior[k])
        if problem:
            raise ValueError(problem)
        if m.get(TIE_KEY) != prior.get(TIE_KEY):
            raise ValueError(TIE_REFUSED)
    else:
        m = dict(prior)
        for k, v in (meta or {}).items():
            v = v(m.get(k)) if callable(v) else v
            if v is DROP:
                m.pop(k, None)
            else:
                m[k] = v

    # A tie to a meeting: the date follows it (tie_due); a tied row's date
    # is never written by hand.
    if before_event is DROP:
        m.pop(TIE_KEY, None)
    elif before_event is not None:
        m[TIE_KEY] = before_event
        new["deadline"] = tie_due(before_event)
        if before_event.get("gone"):
            m.pop(HOLD, None)
    elif "deadline" in new and isinstance(prior.get(TIE_KEY), dict):
        # The meeting decides a tied row's date: a writer's own date (a
        # case's due date, a kept record's, a repeat's) is not taken. The
        # command line refuses one (cmd_update).
        new.pop("deadline")

    # The vocabulary, in the order `update` has always checked it.
    if m.get("closes_on") and m.get("closes_on") != prior.get("closes_on"):
        m["closes_on"] = _checked_closes_on(m["closes_on"])
    status, implied = "", ""
    if "status" in new:
        if not new["status"]:
            raise ValueError("a row's status is never empty")
        status, implied = checked_status(new["status"])
        new["status"] = status
    if implied:
        new["type"] = implied
    if "type" in new:
        new["type"] = checked_type(new["type"], cur.get("source"))
    # How the row closes: a declared word replaces the derived one; the
    # derived one follows the row's type, and comes back when the declared
    # word is taken off. A quiet write changes nothing but its own key.
    if m.get("closes_on"):
        m.pop(DERIVED_CLOSES_ON, None)
    elif not quiet and (DERIVED_CLOSES_ON in m or prior.get("closes_on")):
        m[DERIVED_CLOSES_ON] = derive_closes_on(
            {"id": entry_id, "type": new.get("type", cur.get("type")), "source": cur.get("source")})
    if "date_identified" in new:
        new["date_identified"] = iso_utc(new["date_identified"])
    if "source" in new and str(new["source"] or "").strip() != str(cur.get("source") or "").strip():
        raise ValueError("--set source is refused: a row's source never changes")
    if status == DONE_STATUS and cur.get("status") in OPEN_STATUSES:
        raise ValueError(f"{entry_id} is open: a close is closure.settle's decision "
                         "(`ledger.py close`), never a field write")
    # Structure: a row becomes an item, stops being one or moves under one
    # only by code (item_type, parent_id); the triggers hold the same rules.
    if "type" in new and (new["type"] in CODE_TYPES) != (cur.get("type") in CODE_TYPES):
        if not item_type:
            raise ValueError(ITEM_REFUSED_SET)
        if cur.get("type") in CODE_TYPES and _holds_parts(db, entry_id):
            raise ValueError("parent_id: an item keeps its type while it holds parts")
    if parent_id is not None:
        if "parent_id" not in cur:
            raise ValueError("parent_id: the ledger has no parts column yet; the next open of the "
                             "ledger adds it")
        if parent_id is DROP:
            new["parent_id"] = None
        else:
            pid = str(parent_id or "")
            problem = _part_problem(db, entry_id, new.get("type", cur.get("type")), cur.get("source"),
                                    pid) if pid else "name the item, or DROP to take the row out"
            if problem:
                raise ValueError(f"parent_id: {problem}")
            new["parent_id"] = pid
    elif cur.get("parent_id") and new.get("type") in CODE_TYPES:
        raise ValueError("parent_id: an item is never a part")

    now = _now()
    closed = cur.get("status") in ("completed", "closed")
    reopening = closed and status in OPEN_STATUSES
    if status == DONE_STATUS and closed and "closed_at" not in new and "closed_at" not in skip:
        new["closed_at"] = now
    if reopening and "closed_at" not in new:
        new["closed_at"] = None  # an open row was closed at no time
    if not reopening and closed and "last_action" in new and "closed_note" not in skip:
        closing = (cur.get("last_action") or "").strip()
        if closing and not prior.get("closed_note"):
            m["closed_note"] = closing
    if "hold" not in skip and HOLD in prior and \
            (status or new.get("snooze_until") or new.get("follow_up_after")):
        m.pop(HOLD, None)
    if "hold" not in skip and (new.get("snooze_until") or new.get("follow_up_after")):
        # The owner's Later (a snooze, a follow-up date): the other side's
        # latest message then, so a newer one wakes the row (parked_until).
        m[PARKED] = {"at": now, "inbound": latest_inbound({**cur, **prior})}
    if reopening and renew:
        # A new message on a closed thread: a new ask, and the close stood.
        renewed = closure.note_renew(db, row, received=renew, meta=prior,
                                     actor=reopen_actor or closure.RENEW_ACTOR)
        m["close_vetoes"] = renewed["close_vetoes"]
        m["renewed_at"] = renewed["renewed_at"]
    elif reopening:
        # The evidence that closed it was not the answer: the event, a veto
        # on its signal, and reopened_at, after which only newer evidence
        # counts. A reopen after an archive's close says the archive was
        # not the answer, so the mail sync never closes it on one again.
        reopened = closure.note_reopen(db, row, actor=reopen_actor or actor, meta=prior,
                                       note=note, demote="demote" not in skip,
                                       signal=reopen_signal)
        m["reopened_at"] = reopened["reopened_at"]
        m["close_vetoes"] = reopened.get("close_vetoes", {})
        closing = f"{cur.get('last_action') or ''} {prior.get('closed_note') or ''}"
        if ("Auto-closed: email archived from inbox" in closing
                or "(user archived conversation email)" in closing):
            m["archive_not_evidence"] = f"{now[:10]}: reopened after an archive closed it"
    if touch:
        new["updated_at"] = now

    sets = {col: val for col, val in new.items() if col == "updated_at" or val != cur.get(col)}
    if m != prior:
        sets["metadata"] = json.dumps(m, sort_keys=True, default=str)
    after = _apply(db, entry_id, row, sets)
    event = False
    if sets and not quiet:
        if kind == "update":
            event = record_change(db, entry_id, "update", before=row, after=after, actor=actor,
                                  surface=surface, what=what, verb=verb, note=note,
                                  skip=(RENEW_FIELDS if renew else REOPEN_FIELDS) if reopening else ())
        else:
            event = closure.record_event(db, entry_id, kind, signal=signal, actor=actor,
                                         evidence=evidence, note=note)
    if "parent_id" in sets:
        # A part moved: the item it left and the one it joined roll up.
        for pid in (cur.get("parent_id"), sets["parent_id"]):
            if pid:
                roll_up(db, str(pid), cause={"kind": "move", "part": entry_id})
    return {"found": True, "id": entry_id, "changed": bool(sets), "before": row, "after": after,
            "reopened": reopening, "event": event}


# ── write_close: the row change of a close settle decided ──────────────
# closure.settle decides a close (closure._close_row for the row,
# _sweep_siblings for the detector rows the same evidence answers); this is
# its write, and nothing else calls it. patch refuses a close of an open
# row, so a close never comes in by a field write. The same door as patch
# (_one_write: the write lock, a savepoint, the caller's transaction) and
# the same status hook; the `close` event, in the shape every reader of
# closes knows (the hill climb, closure_labels, owner_decisions, the item
# context, the work record, closure.report), is the write's one event.

def write_close(db, entry_id: str, *, meta, note: str, at: str, signal: str, tier: str,
                actor: str, evidence=None, lead: dict | None = None) -> dict:
    """Close one row as closure decided, in `db`'s transaction: status
    completed, closed_at and updated_at `at`, the closing note as the last
    action, and the metadata `meta(current)` returns (`meta` is called on
    the row's metadata as read under the write lock). Records the `close`
    event (tier, signal, actor, evidence, note, at), after `lead` (the
    record_event arguments of an event that belongs before it: a confirm),
    and calls status_changed when the status moves. Commits only what it
    began on a connection in autocommit mode; otherwise the caller commits.

    A row that is no longer open under the lock (another process closed it
    after the caller read it) is left as it is: nothing is written and no
    event is recorded, as settle would have done had it read the row then,
    so no close is counted twice. Returns {"found", "id", "changed",
    "before", "after", "event"}, with "already" (the status) and
    "closed_by" (the signal that closed it) for such a row."""
    return _one_write(db, lambda: _write_close_row(
        db, entry_id, meta=meta, note=note, at=at, signal=signal, tier=tier, actor=actor,
        evidence=evidence, lead=lead), own=False)


def _write_close_row(db, entry_id: str, *, meta, note: str, at: str, signal: str, tier: str,
                     actor: str, evidence, lead) -> dict:
    row = _sql_row(db, entry_id)
    if row is None:
        return {"found": False, "id": entry_id, "changed": False, "before": None, "after": None,
                "event": False}
    if row["status"] not in OPEN_STATUSES:
        by = _meta_of(row).get("closed_by")
        return {"found": True, "id": entry_id, "changed": False, "before": row, "after": row,
                "event": False, "already": row["status"],
                "closed_by": str(by.get("signal") or "") if isinstance(by, dict) else ""}
    m = meta(_meta_of(row))
    sets = {"status": DONE_STATUS, "closed_at": at, "last_action": note, "updated_at": at,
            "metadata": json.dumps(m, sort_keys=True, default=str)}
    after = _apply(db, entry_id, row, sets, hook=False)
    closure = _closure_mod()
    if lead:
        closure.record_event(db, entry_id, **lead)
    event = closure.record_event(db, entry_id, "close", tier=tier, signal=signal,
                                 actor=actor, evidence=evidence, note=note, ts=at)
    # The owner's own record of the close (an owner process only): what
    # says later that this close was his process's, whatever the row says.
    # The line holds the close's own signal, tier, actor and policy key, a
    # hash of the words it rests on, and the signals of the proposal it
    # answers (what the hill climb may credit): each is read from the line
    # later, never from the row or the event. It is written inside this
    # transaction; a rollback leaves the line, and closure.note_seen_open
    # ends it when it finds the row open.
    by = m.get("closed_by") if isinstance(m.get("closed_by"), dict) else {}
    prop = _meta_of(row).get("close_proposal")
    prop = prop if isinstance(prop, dict) else {}
    credit = [s for s in (prop.get("signals") or [prop.get("signal")]) if isinstance(s, str) and s]
    closure._note("close", entry_id, at=at, signal=signal, tier=tier, actor=actor,
                  key=by.get("key") or "", said=closure.said_hash(evidence, note), credit=credit)
    # The close's own event first, then its item's roll-up.
    status_changed(db, entry_id, row["status"], DONE_STATUS)
    return {"found": True, "id": entry_id, "changed": True, "before": row, "after": after,
            "event": event}


def write_policy_meta(db, entry_id: str, change) -> dict:
    """The close policy's own metadata write (closure._write_meta, and only
    it): `change(current)` returns the row's new metadata from its metadata
    as read under the write lock (_one_write), the close-policy keys
    (POLICY_META) included, which patch and lodge refuse. Metadata only: no
    updated_at, no status, no event (the policy records its own). Returns
    {"found", "changed"}."""
    return _one_write(db, lambda: _write_policy_meta_row(db, entry_id, change), own=False)


def _write_policy_meta_row(db, entry_id: str, change) -> dict:
    row = _sql_row(db, entry_id)
    if row is None:
        return {"found": False, "changed": False}
    prior = _meta_of(row)
    new = change(dict(prior))
    if new == prior:
        return {"found": True, "changed": False}
    problem = column_key_problem(k for k in new if k not in prior or new[k] != prior[k])
    if problem:
        raise ValueError(problem)
    _apply(db, entry_id, row, {"metadata": json.dumps(new, sort_keys=True, default=str)})
    return {"found": True, "changed": True}


def unmake_item(entry_id: str, *, by: str, verb: str = "unmake",
                conn: sqlite3.Connection | None = None, db_path: Path | None = None) -> dict:
    """Remove an item code made as a new row (made_item) that holds no
    part: the way back from making it (item_tree.py unbackfill, and a case
    whose made item gave way to its request row, case_tree.retire). Its
    last event is an `update` (what "unmade") with every field it had; its
    earlier events stay. Refuses any other row (ValueError). Returns
    {"found", "changed"}."""
    own = conn is None
    db = _patch_db(db_path) if own else conn

    def write() -> dict:
        row = _sql_row(db, entry_id)
        if row is None:
            return {"found": False, "changed": False}
        if not made_item(row):
            raise ValueError(f"{entry_id} is no item code made: only such an item is removed")
        if _holds_parts(db, entry_id):
            raise ValueError(f"{entry_id} still holds parts: take them out first")
        record_change(db, entry_id, "update", before=row, after=None, actor=by, verb=verb,
                      what="unmade")
        db.execute("DELETE FROM ledger WHERE id = ?", (entry_id,))
        return {"found": True, "changed": True}
    try:
        return _one_write(db, write, own=own)
    finally:
        if own:
            db.close()


def _event_ref(value: str) -> str:
    """An event id as given, or the id a run's short handle (id_handles,
    "e4") stands for, in the resident's own process only."""
    try:
        try:
            import id_handles as _h
        except ModuleNotFoundError:  # imported as preprocessor.<mod>
            from preprocessor import id_handles as _h
        if _h.run_id() and _h._is_resident():
            return _h.resolve(value)
    except Exception:
        pass
    return value


def _cli_tie(args, people: list[str], conversation_id: str, prior: dict | None = None):
    """The tie `--before-event` asks for, checked against the calendars
    (calendar_people.checked_tie: owner-side), as (tie, None), or (None,
    the refusal in plain words). `none` unties (DROP). With only
    --lead-days on a tied row, the same meeting with the new lead."""
    raw = str(getattr(args, "before_event", None) or "").strip()
    lead = getattr(args, "lead_days", None)
    if not raw:
        if lead is not None and isinstance(prior, dict):
            if not 0 <= int(lead) <= 60:
                return None, "--lead-days is 0 to 60"
            return dict(prior, lead_days=int(lead)), None
        if lead is not None:
            return None, "--lead-days goes with --before-event <event id>"
        return None, None
    if raw.lower() == "none":
        return DROP, None
    try:
        import calendar_people as _cp
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import calendar_people as _cp
    got = _cp.checked_tie(_event_ref(raw), people=people, conversation_id=conversation_id,
                          lead_days=_cp.LEAD_DAYS if lead is None else lead,
                          owner_named=bool(getattr(args, "owner_named", False)))
    if not got.get("ok"):
        return None, str(got.get("error") or "the meeting could not be checked: nothing is tied")
    return got["tie"], None


def cmd_add(args) -> int:
    """Add a new ledger entry (lodge, every step)."""
    if not args.id or not args.type:
        _output({"error": "--id and --type are required"})
        return 1
    metadata, core_extra = {}, {}
    for pair in args.set or ():
        if "=" not in pair:
            continue
        k, v = pair.split("=", 1)
        k = field_name(k)
        if k == "parent_id":
            _output({"error": PARENT_REFUSED})
            return 1
        (core_extra if k in CORE_COLUMNS else metadata)[k] = v
    if getattr(args, "closes_on", None):
        metadata["closes_on"] = args.closes_on
    # A flag wins over the same column in --set; a column --set names that
    # is not taken here (snooze_until, closed_at, ...) is dropped.
    fields = {
        "id": args.id, "type": args.type,
        "status": args.status or core_extra.get("status") or "open",
        "description": args.description or "",
        "date_identified": args.date_identified or core_extra.get("date_identified"),
        **{c: getattr(args, c, None) or core_extra.get(c, "") for c in (
            "from_email", "from_name", "source_message_id", "conversation_id",
            "last_action", "notes")},
        **{c: getattr(args, c, None) or core_extra.get(c) for c in (
            "gmail_thread_id", "deadline", "follow_up_after", "priority")},
        "metadata": metadata,
    }
    if "source" in core_extra:
        fields["source"] = core_extra["source"]
    claims = []
    for pair in getattr(args, "person", None) or ():
        role, sep, who = str(pair).partition(":")
        role = role.strip().lower().replace("-", "_")
        if not sep or role not in PEOPLE_ROLES or not who.strip():
            _output({"error": f"--person {pair!r}: ROLE:WHO, ROLE one of {', '.join(PEOPLE_ROLES)}"})
            return 1
        claims.append([role, who.strip()])
    tie = None
    if getattr(args, "before_event", None) or getattr(args, "lead_days", None) is not None:
        if fields.get("deadline"):
            _output({"error": TIE_DEADLINE_REFUSED})
            return 1
        who = [w for r, w in claims if r in TIE_ROLES] + [fields.get("from_email") or ""]
        tie, refused = _cli_tie(args, [w for w in who if w], str(fields.get("conversation_id") or ""))
        if refused or tie is DROP:
            _output({"error": refused or "a new row has no tie to take off"})
            return 1
    try:
        out = lodge(fields, by=getattr(args, "actor", None) or "",
                    surface=getattr(args, "surface", None) or "", verb="add",
                    project=getattr(args, "project", None),
                    people={"claims": claims} if claims else None, before_event=tie)
    except ValueError as e:
        _output({"error": str(e)})
        return 1
    if not out["added"]:
        _output({"error": f"Entry already exists: {args.id}", "hint": "Use 'update' to modify"})
        return 1
    if len(args.description or "") > TITLE_CHARS:
        print(f"NOTE: ledger row {args.id!r} has a {len(args.description)}-character description. "
              f"A description is a title (under {TITLE_CHARS} characters): briefings show it cut. "
              f"Put the detail in --notes.", file=sys.stderr)
    res = {"ok": True, "action": "added", "entry": out["entry"], **out["told"]}
    if out.get("project"):
        res["project"] = out["project"]
    if tie:
        res["tied"] = _tied_line(tie)
    _output(res)
    return 0


def _tied_line(tie: dict) -> str:
    return (f"Tied to the meeting at {tie['start']} (UTC){' (all day)' if tie.get('all_day') else ''}: "
            f"due {tie_due(tie)}, {tie['lead_days']} day(s) before. The date follows the meeting if it moves.")


def row_end_on_add(entry_id: str, fields: dict, metadata: dict) -> dict:
    """What lodge tells the writer about how a new main-EA row ends, and
    the changes it makes for it (metadata in place; a new type under
    "type"):
      - a task or deadline row whose description says someone else does
        the work is stored as `waiting` ("type_changed");
      - a row with no mail behind it, no deadline, no follow-up date and
        no closes_on takes the date its description names as
        `event_date` ("end"): once that date passes, the user is asked to
        close it. With no date there, "warning" says nothing can end it
        but the user's word."""
    source = fields.get("source") or ""
    if str(source).startswith("plugin:"):
        return {}
    entry_type = fields.get("type")
    out: dict = {}
    desc = fields.get("description") or ""
    if entry_type in OWN_WORK_TYPES and reads_as_waiting(desc):
        out["type"] = "waiting"
        out["type_changed"] = {"from": entry_type, "to": "waiting",
                               "why": "the description says someone else does the work"}
        print(f"NOTE: ledger row {entry_id!r} is stored as `waiting`, not `{entry_type}`: its "
              f"description says someone else does the work, so it stays off the user's "
              f"do-list until its date passes. If the work is the user's, say so in the "
              f"description (\"Integrate the edits ...\") and update the type.", file=sys.stderr)
    entry = {"id": entry_id, "source": source,
             **{k: fields.get(k) for k in ("conversation_id", "source_message_id", "gmail_thread_id")}}
    dated = fields.get("deadline") or fields.get("follow_up_after") or metadata.get("event_date")
    if not chat_row(entry) or dated or metadata.get("closes_on"):
        return out
    # The description only: notes carry dated history ("<date>: the user
    # said ..."), and such a stamp is never the row's end.
    when, words = date_in_text(desc, local_today())
    if when:
        metadata["event_date"] = when
        metadata["event_date_from"] = words[:40]
        out["end"] = (f"No mail is behind this row, so its date ends it: {when} (from "
                      f"\"{words[:40]}\"). Once it passes, the user is asked to close it. "
                      f"Pass --deadline if the date is wrong.")
        print(f"NOTE: ledger row {entry_id!r}: {out['end']}", file=sys.stderr)
        return out
    out["warning"] = (f"WARNING: ledger row {entry_id!r} has no mail, no date and no "
                      f"--closes-on: nothing can end it but the user's word, and it will stay "
                      f"on every briefing until he says it is done. Give it --deadline "
                      f"<YYYY-MM-DD> (the date of the event or the due date), or --closes-on "
                      f"manual if only the user can say it is done.")
    print(out["warning"], file=sys.stderr)
    return out


def cmd_update(args) -> int:
    """Update fields on an existing entry (patch, every step)."""
    if not args.id:
        _output({"error": "--id is required"})
        return 1

    db = _get_db()
    row = db.execute("SELECT * FROM ledger WHERE id = ?", (args.id,)).fetchone()
    if not row:
        _output({"error": f"Entry not found: {args.id}"})
        db.close()
        return 1

    now = _now()
    core_set: dict[str, str] = {}
    meta_updates: dict = {}
    for pair in args.set or []:
        if "=" not in pair:
            continue
        k, v = pair.split("=", 1)
        k = field_name(k)
        if k == "source" or k in POLICY_META or k == "parent_id":
            # A row's source is set once, when a plugin adds it: a new one
            # would take a core row off every list. The claim keys are the
            # close policy's (closure.claim). A part's item is code's.
            _output({"error": PARENT_REFUSED if k == "parent_id" else f"--set {k} is refused: "
                              + ("a row's source never changes" if k == "source"
                                 else "only `close --user-said` and `reject --user-said` write it")})
            db.close()
            return 1
        if k in CORE_COLUMNS and k not in ("id", "created_at", "updated_at", "metadata"):
            core_set[k] = v
        else:
            meta_updates[k] = v

    raw_status = args.status or core_set.pop("status", None)
    raw_type = core_set.pop("type", None)
    try:
        how = getattr(args, "closes_on", None) or meta_updates.get("closes_on")
        if how:
            meta_updates["closes_on"] = _checked_closes_on(how)
        status, implied_type = checked_status(raw_status) if raw_status else ("", "")
        new_type = implied_type or raw_type
        if new_type:
            new_type = checked_type(new_type, row["source"])
    except ValueError as e:
        _output({"error": str(e)})
        db.close()
        return 1

    # A close by update goes through the same policy as `close`: the other
    # fields are written here, and the status change is closure.settle's.
    settle_close = bool(status == DONE_STATUS and row["status"] in OPEN_STATUSES)
    if settle_close and _is_owner() and is_core_row(row):
        # An owner process names the signal of its close (_close_signal),
        # and `update` takes none.
        _output({"error": "an owner process closes a row with `close --signal <signal>` "
                          "(or --user-said, --user-rule, --duplicate-of), never `update "
                          "--status completed`"})
        db.close()
        return 1

    fields: dict = {}
    if status and not settle_close:
        fields["status"] = status
    if new_type:
        fields["type"] = new_type
    for col in ("last_action", "notes", "description", "deadline", "follow_up_after",
                "snooze_until", "priority", "conversation_id", "gmail_thread_id"):
        if getattr(args, col, None):
            fields[col] = getattr(args, col)
    if args.email_archived:
        fields["email_archived"] = 1
    fields.update(core_set)     # a column named by --set wins over its flag, as it always has
    tie = None
    prior_tie = _meta_of(row).get(TIE_KEY)
    untie = str(getattr(args, "before_event", "") or "").strip().lower() == "none"
    if fields.get("deadline") and (getattr(args, "before_event", None) or isinstance(prior_tie, dict)) \
            and not untie:
        _output({"error": TIE_DEADLINE_REFUSED})
        db.close()
        return 1
    if getattr(args, "before_event", None) or getattr(args, "lead_days", None) is not None:
        tie, refused = _cli_tie(args, tie_people(db, args.id), str(row["conversation_id"] or ""),
                                prior=prior_tie if isinstance(prior_tie, dict) else None)
        if refused:
            _output({"error": refused})
            db.close()
            return 1
    if settle_close:
        # The close is settle's, below; it is still a decision on the row,
        # so the owner's hold ends here as it does for any status set.
        meta_updates[HOLD] = DROP

    # An update to a closed row does not reopen it. Say so, with how it was
    # closed, so the caller does not report as open work the ledger has
    # closed; patch keeps the closing note, which a new last_action replaces.
    warning = ""
    if row["status"] in ("completed", "closed") and status not in OPEN_STATUSES:
        closing = (row["last_action"] or "").strip()
        warning = (f"entry {args.id} is {row['status']} (closed_at {row['closed_at'] or '?'}"
                   f"{': ' + closing[:160] if closing else ''}). This update does not "
                   f"reopen it; pass --status open if the work is still owed.")
        print(f"NOTE: {warning}", file=sys.stderr)

    # The work recorded (CLAUDE.md rule 8a) names the document the EA made.
    # On a row with no mail behind it nothing else ever says the work went
    # out: the row keeps the delivery, and the user is asked to close a
    # staged-document row (draft_pending) once its document is ready.
    delivered = ""
    if args.last_action and row["status"] in OPEN_STATUSES and not settle_close \
            and chat_row(_row_to_dict(row)):
        delivered = delivered_file(args.last_action)
        if delivered:
            meta_updates["delivered"] = {"at": now, "path": delivered}

    # The event of this write: what changed, beside the reopen's own event
    # (closure.note_reopen) and the close settle writes below.
    what = ""
    if raw_status and status == "snoozed":
        what = "later"
    elif raw_status and (implied_type == "waiting" or status == "follow_up"):
        what = "waiting"
    with_parts: list[str] = []
    if status in OPEN_STATUSES and row["status"] not in OPEN_STATUSES:
        with_parts, ask = _item_reopen(db, row)
        if ask:
            _output(ask)
            db.close()
            return 1
    try:
        with holding_roll_up(args.id):
            for pid in with_parts:
                patch(pid, {"status": "open"}, actor=getattr(args, "actor", "") or "",
                      surface=getattr(args, "surface", "") or "", verb="update",
                      note=f"reopened with its item {args.id}", reopen_actor="cli:" + _lane(), conn=db)
            patch(args.id, fields, meta_updates, actor=getattr(args, "actor", "") or "",
                  surface=getattr(args, "surface", "") or "", verb="update", what=what,
                  reopen_actor="cli:" + _lane(), conn=db, before_event=tie)
    except ValueError as e:
        db.rollback()
        db.close()
        _output({"error": str(e)})
        return 1
    db.commit()

    settled = None
    if settle_close:
        import closure
        signal, evidence, _err = _close_signal(
            argparse.Namespace(id=args.id, duplicate_of=None, user_said=None,
                               user_rule=None, signal=None, evidence=None), row)
        settled = closure.settle(db, args.id, signal=signal,
                                 actor="cli:" + (_lane() if not _is_owner() else "owner"),
                                 note=args.last_action or "closed", evidence=evidence or None)
        db.commit()
    elif delivered and canonical_type(new_type or row["type"]) == "draft_pending":
        import closure
        name = Path(delivered).name
        settled = closure.settle(db, args.id, signal="delivered",
                                 actor="cli:" + (_lane() if not _is_owner() else "owner"),
                                 note=f"{now[:10]}: the document is ready ({name})",
                                 evidence={"path": delivered}, evidence_ts=now,
                                 why=f"the document is ready: {name}")
        db.commit()

    updated = db.execute("SELECT * FROM ledger WHERE id = ?", (args.id,)).fetchone()
    placed = _place(db, args.id, created=False) if updated["status"] in OPEN_STATUSES else {}
    db.close()
    if updated["status"] in OPEN_STATUSES and is_core_row(updated):
        _row_written(args.id, created=False)
    out = {"ok": True, "action": "updated", "entry": shown_kept([_row_to_dict(updated)])[0]}
    if isinstance(tie, dict):
        out["tied"] = _tied_line(tie)
    elif tie is DROP:
        out["tied"] = "No longer tied to a meeting; its date stays as it was."
    if with_parts:
        out["reopened_parts"] = with_parts
    if placed:
        out["project"] = placed
    if settled is not None:
        out["close"] = settled["action"]
        if settled["action"] == "proposed" and delivered:
            out["message"] = ("The document is recorded as delivered. The user gets a card to "
                              "close the row once he has used it; it stays open until then.")
        elif settled["action"] == "proposed":
            out["message"] = ("The close is recorded as a proposal; the row stays open "
                              "until the user confirms. Use `close --user-said` when "
                              "the user told you it is done.")
    if warning:
        out["warning"] = warning
    _output(out)
    return 0


# Who may close how. An owner process (the bot's buttons, the web chat's
# Done, the dashboard, item feedback, the code closers) names its signal
# (`--signal`, or the word it passes: --user-said, --user-rule,
# --duplicate-of) and is trusted with it; a close that names none is
# refused, except on a plugin's own row, whose close is the plugin's
# (closure.PLUGIN_CLOSE). A model lane runs as the resident: no `--signal`
# of its own closes, and its three closes are checked first:
#   --user-said    a claim (closure.claim): in a chat turn the row closes
#                  when the turn ends, once the bot finds the words in the
#                  user's own messages of that conversation; in a lane
#                  with no message of his (a cron lane, a plugin run, a
#                  shell) it is a proposal he confirms on a card;
#   --user-rule    the id of an active rule of the preferences store: a
#                  claim (closure.claim) the owner's process settles when
#                  the run ends, the bot after a chat turn and run-agent.sh
#                  after a scheduled run (check-claims): it closes when his
#                  own record says the rule is his (active_rule), else it
#                  stays a proposal; in a lane no owner step follows (a
#                  plugin's run, a shell), and for any other id, a proposal;
#   --duplicate-of closes at once when the two rows share a conversation,
#                  the row it repeats is open and that row was on the list
#                  first (_stands_before). Two rows of one work case are a
#                  claim (closure.CASE_FOLD) the owner's process settles
#                  when the run ends: a lane can put a row into a case
#                  itself, so the fold closes only when the owner's record
#                  holds both rows in that case (owner_joined), else it
#                  stays a proposal. Any other repeat is a proposal, which
#                  a confirm folds.
# Everything else a model lane closes is a proposal (llm:<lane>).


def _lane() -> str:
    """The model lane a resident close comes from, for its signal name."""
    run = os.environ.get("EA_RUN_ID", "") or ""
    if run.startswith("cron-"):
        parts = run[5:].split("-")
        while parts and parts[-1].isdigit():
            parts.pop()
        return "-".join(parts) or "cron"
    return "chat" if run else "cli"


def _rule_run() -> str:
    """The run whose end an owner process checks a rule close in: a chat
    turn's (the bot, after the turn) or a scheduled run's (run-agent.sh,
    after its model run); '' for a plugin's own run or a shell, where no
    owner step follows."""
    if plugin_source():
        return ""
    return (os.environ.get("EA_RUN_ID") or "").strip()


def _claim_run() -> str:
    """The chat turn a model lane's claim belongs to (its run id, which the
    bot checks when the turn ends), or '' in a lane with no message of the
    user's to check it against: a cron lane, a shell, a plugin's own run
    (run-plugin.sh sets EA_PLUGIN_NAME)."""
    if _lane() != "chat" or plugin_source():
        return ""
    return (os.environ.get("EA_RUN_ID") or "").strip()


def active_rule(rule_id: str) -> dict | None:
    """The owner's active rule of the preferences store with this id, or
    None: a rule find_rule finds that his own record holds with the words
    it has now (owner_rules.rule_evidence). The record is owner-private and
    the store's own stamp is not proof, so a lane cannot write a rule, or
    stamp one `owner`, and then close by it. Only an owner process reads
    the record: in any other this is None, and a model lane's citation of a
    rule is a claim the owner's process settles after the run
    (_close_request)."""
    rule = find_rule(rule_id)
    if rule is None:
        return None
    try:
        try:
            import owner_rules as _orules
        except ModuleNotFoundError:  # imported as preprocessor.<mod>
            from preprocessor import owner_rules as _orules
        return rule if _orules.rule_evidence(rule) else None
    except Exception as e:
        print(f"NOTE: the owner's record of rules could not be read: {str(e)[:160]}", file=sys.stderr)
        return None


def find_rule(rule_id: str) -> dict | None:
    """The active rule of the preferences store with this id, whoever
    wrote it, or None. A keep rule (scope privacy) is applied by code and
    never says mail is no work, so it is not one."""
    rule_id = str(rule_id or "").strip()
    if not rule_id:
        return None
    try:
        try:
            import preferences as _prefs
        except ModuleNotFoundError:  # imported as preprocessor.<mod>
            from preprocessor import preferences as _prefs
        rules = _prefs.load().get("rules") or []
    except Exception as e:
        print(f"NOTE: the preferences store could not be read: {str(e)[:160]}", file=sys.stderr)
        return None
    for r in rules:
        if not isinstance(r, dict) or str(r.get("id") or "") != rule_id:
            continue
        scopes = [str(s) for s in (r.get("scopes") or [])]
        if r.get("status", "active") != "active" or (scopes and all(
                s == "privacy" or s.startswith("privacy:") for s in scopes)):
            return None
        return r
    return None


# An actor that names a model's own judgment even in an owner process:
# the nightly reconcile puts a thread on a row by a model's match.
LANE_ACTOR_PREFIX = "lane:"


def _thread_set_by_lane(db, entry_id: str) -> bool:
    """Whether a write that was not the owner's gave the row the mail it
    is joined to now: an `update` event that set its conversation id, its
    Gmail thread id or its source message id (JOIN_FIELDS) from a process
    that was not his (record_change keeps the ids whole and says whose
    process wrote, `via.owner`), or under a model's own actor
    (LANE_ACTOR_PREFIX). The keys a row was added with, or ones an owner
    process set, are its own. A history that cannot be read counts as set
    by a lane."""
    try:
        cur = db.execute("SELECT * FROM ledger WHERE id = ?", (entry_id,))
        got = cur.fetchone()
        row = dict(zip((d[0] for d in cur.description), got)) if got is not None else None
        events = db.execute(
            "SELECT actor, evidence FROM ledger_events WHERE entry_id = ? AND kind = 'update' "
            "AND (" + " OR ".join(f"evidence LIKE '%{f}%'" for f in sorted(JOIN_FIELDS)) + ") "
            "ORDER BY seq DESC", (entry_id,)).fetchall()
    except sqlite3.Error as e:
        # No event was ever written: the row is as it was added.
        return "no such table" not in str(e)
    if row is None:
        return False
    parsed = []
    for actor, raw in events:
        try:
            ev = json.loads(raw or "{}")
        except ValueError:
            return True
        if isinstance(ev, dict):
            parsed.append((str(actor or ""), ev))
    for field in sorted(JOIN_FIELDS):
        now = str(row.get(field) or "")
        if not now.strip():
            continue
        for actor, ev in parsed:
            if not _event_set(ev, field, now):
                continue        # another field, or an older move since replaced
            owners = isinstance(ev.get("via"), dict) and ev["via"].get("owner") is True
            if not owners or actor.startswith(LANE_ACTOR_PREFIX):
                return True
            break
    return False


def _event_set(ev: dict, field: str, now: str) -> bool:
    """Whether the update event `ev` set `field` to the value `now`: by
    its whole value (`changed`), or by its hash where the event kept only
    that (`text`)."""
    change = (ev.get("changed") or {}).get(field)
    if isinstance(change, list) and len(change) == 2:
        return str(change[1] or "").strip() == now.strip()
    text = (ev.get("text") or {}).get(field)
    sha = text.get("sha") if isinstance(text, dict) else None
    if isinstance(sha, list) and len(sha) == 2:
        return str(sha[1] or "") == _digest(now)[1]
    return False


def _shared_case(db, row, other) -> str:
    """The id of the work case both rows are in now, or ""."""
    try:
        mine = _cases.case_for_row(db, row["id"])
        theirs = _cases.case_for_row(db, other["id"])
    except Exception:
        return ""
    same = mine and theirs and mine.get("id") and mine.get("id") == theirs.get("id")
    return str(mine["id"]) if same else ""


def _same_item(db, row, other) -> str:
    """How two rows are one item for a model lane's fold: "thread" (they
    share a mail conversation that is each row's own: it folds at once),
    "case" (they share a work case: a claim the owner's process settles,
    owner_joined), or "" (a proposal)."""
    conv = str(row["conversation_id"] or "").strip()
    if conv and conv == str(other["conversation_id"] or "").strip() \
            and not _thread_set_by_lane(db, row["id"]) and not _thread_set_by_lane(db, other["id"]):
        return "thread"
    return "case" if _shared_case(db, row, other) else ""


def _case_links():
    try:
        import case_links
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import case_links
    return case_links


def _case_place(row) -> dict:
    """Where the ledger says a row sits in its work case now: {"case",
    "part", "role"} (the part's id is "" for a row of the case itself)."""
    link = _cases.case_link(dict(row))
    if not link:
        return {}
    role = "case" if link.get("role") == "case" else "part"
    return {"case": str(link.get("case") or ""),
            "part": "" if role == "case" else str(link.get("part") or ""), "role": role}


def owner_joined(db, row, other) -> bool:
    """Whether a fold of `row` into `other` through their shared work case
    stands (closure.check_claims' link_check): `other` was on the list
    first, and the owner's own record holds both rows in the same place of
    the case they share now (case_links.place_of: intake or the owner put
    them there, not a case verb a lane ran). The same place is one part of
    the case, or the case itself (its request row and a later request of
    the same person). Rows of two parts are two pieces of work, whoever
    joined them, so they never fold on the record. False in any process
    but the owner's."""
    if not _is_owner():
        return False
    case_id = _shared_case(db, row, other)
    if not case_id or not _stands_before(db, row, other):
        return False
    mine, theirs = _case_place(row), _case_place(other)
    if not mine or mine != theirs or mine["case"] != case_id:
        return False
    if mine["role"] == "part" and not mine["part"]:
        return False
    links = _case_links()
    return links.place_of(row["id"]) == mine and links.place_of(other["id"]) == theirs


def owner_linked(db, row, case_id: str) -> bool:
    """Whether a lane's mark that `row` is delivered in the work case
    `case_id` stands (closure.check_claims' done_check): the ledger has
    the row in that case now, and the owner's own record holds it there in
    the same place (intake or the owner linked it, not a case verb a lane
    ran). False in any process but the owner's."""
    if not _is_owner():
        return False
    mine = _case_place(row)
    if not case_id or not mine or mine["case"] != str(case_id):
        return False
    return _case_links().place_of(row["id"]) == mine


def _when(value) -> datetime | None:
    try:
        at = datetime.fromisoformat(str(value or "").strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def _stands_before(db, row, other) -> bool:
    """Whether `other` was on the list before `row`, so that folding `row`
    into it loses nothing the list held: `other` is the older row, or, of
    two written in the same second, the one written first. A row a lane
    adds next to an older one is not that older row's survivor. No verb
    sets when a row was written (PATCH_COLUMNS); a date that cannot be
    read is not taken as older."""
    mine, theirs = _when(row["created_at"]), _when(other["created_at"])
    if mine is None or theirs is None or theirs > mine:
        return False
    if theirs < mine:
        return True
    try:
        order = dict(db.execute("SELECT id, rowid FROM ledger WHERE id IN (?, ?)",
                                (row["id"], other["id"])).fetchall())
        return order[other["id"]] < order[row["id"]]
    except (sqlite3.Error, KeyError, TypeError, ValueError):
        return False


class CloseRequest(NamedTuple):
    """What a close asks for, once the policy read it (_close_request):
    `how` is settle (close on `signal`, or propose by closure.tier),
    propose (a proposal only), claim (closure.claim on `target`) or error.
    `then_claim` is a claim on the row a repeat folds into."""
    how: str
    signal: str = ""
    evidence: dict | None = None
    error: str = ""
    target: str = ""
    quote: str = ""
    duplicate_of: str = ""
    then_claim: str = ""
    why: str = ""
    rule: str = ""
    fold: str = ""


def _close_signal(args, row) -> tuple[str, dict, str]:
    """(signal, evidence, error) for a close request whose word needs no
    check: an owner process's, or a model lane's that ends in settle()
    (closure.tier then makes anything a lane asks a proposal)."""
    req = _close_request(None, args, row)
    if req.how == "error":
        return "", dict(req.evidence or {}), req.error
    return req.signal, dict(req.evidence or {}), ""


def rule_quote(rule: dict) -> str:
    """What a close by a rule records as its words: the owner's quote, else
    the rule's own words."""
    return " ".join(str(rule.get("quote") or rule.get("text") or "").split())[:300]


def _close_request(db, args, row) -> CloseRequest:
    """Read a close request against the policy (see the table above)."""
    from closure import USER_SIGNALS, LINKED_SIGNALS, REPLY_SIGNALS, \
        ARCHIVE_SIGNALS, STRUCTURAL_SIGNALS, RULE_SIGNALS, PLUGIN_CLOSE
    known = (USER_SIGNALS | LINKED_SIGNALS | REPLY_SIGNALS | ARCHIVE_SIGNALS
             | STRUCTURAL_SIGNALS | RULE_SIGNALS)
    owner = bool(_is_owner())
    # A plugin's own row keeps its lifecycle (closure.tier): its closes
    # are never claims.
    resident = not owner and is_core_row(row)
    lane = _lane()
    evidence: dict = {}
    if getattr(args, "evidence", None):
        try:
            evidence = json.loads(args.evidence)
            if not isinstance(evidence, dict):
                evidence = {"evidence": evidence}
        except ValueError:
            evidence = {"evidence": args.evidence}
    quote = " ".join(str(getattr(args, "user_said", None) or "").split())
    dup = getattr(args, "duplicate_of", None)
    if dup:
        if dup == args.id:
            return CloseRequest("error", evidence=evidence, error="--duplicate-of names the row itself")
        if not entry_exists(dup):
            return CloseRequest("error", evidence=evidence, error=f"--duplicate-of {dup}: no such row")
        evidence["duplicate_of"] = dup
        if resident:
            other = _read_row(db, dup) if db is not None else None
            same = _same_item(db, row, other) if (
                other is not None and other["status"] in OPEN_STATUSES
                and _stands_before(db, row, other)) else ""
            if same == "thread":
                # A repeat on the same thread, folded into the row that
                # was there first, loses no obligation: it closes now; his
                # words, if given, are a claim on the row it folds into.
                return CloseRequest("settle", "duplicate_of", evidence,
                                    then_claim=dup if quote else "", quote=quote)
            if same == "case":
                # Two rows of one work case: the owner's process folds
                # them when the run ends, on its own record of who put
                # them in the case (owner_joined), or on his words.
                return CloseRequest("claim", target=args.id, quote=quote, duplicate_of=dup,
                                    evidence=evidence, fold="case")
            if quote:
                return CloseRequest("claim", target=args.id, quote=quote, duplicate_of=dup,
                                    evidence=evidence)
            return CloseRequest("propose", f"llm:{lane}-duplicate", {"of": dup},
                                why=f"repeats {dup}")
        if quote:
            # The user said the item is done: the row it repeats closes on
            # the same words (closure.fold_duplicate).
            evidence["quote"] = quote
        return CloseRequest("settle", "duplicate_of", evidence)
    if getattr(args, "user_said", None) is not None and (quote or resident):
        if resident:
            return CloseRequest("claim", target=args.id, quote=quote, evidence=evidence)
        evidence["quote"] = quote
        return CloseRequest("settle", "user_stated", evidence)
    if getattr(args, "user_rule", None):
        rule_id = str(args.user_rule).strip()
        if owner:
            rule = active_rule(rule_id)
            if rule is not None:
                evidence["rule"] = rule_id
                evidence["quote"] = rule_quote(rule)
                return CloseRequest("settle", "user_rule", evidence)
            return CloseRequest("error", evidence=evidence,
                                error=f"--user-rule {rule_id!r}: no active rule of the owner's has that id")
        if resident and _rule_run() and find_rule(rule_id) is not None:
            return CloseRequest("claim", target=args.id, rule=rule_id, evidence=evidence)
        evidence.update(asked_signal="user_rule", rule=rule_id[:200])
        return CloseRequest("settle", f"llm:{lane}", evidence)
    sig = (getattr(args, "signal", None) or "").strip()
    if sig:
        if sig.startswith("llm:"):
            return CloseRequest("settle", sig, evidence)
        if sig not in known:
            return CloseRequest("error", evidence=evidence, error=f"unknown --signal {sig!r}")
        if owner:
            return CloseRequest("settle", sig, evidence)
        evidence["asked_signal"] = sig
    if owner:
        if not is_core_row(row):
            return CloseRequest("settle", PLUGIN_CLOSE, evidence)
        return CloseRequest("error", evidence=evidence, error=(
            "an owner process names the signal of its close: --signal <signal> (closure.py), "
            "or the word it passes with --user-said, --user-rule or --duplicate-of"))
    return CloseRequest("settle", f"llm:{lane}", evidence)


def _mark_archived(db, entry_id: str) -> None:
    """The row's mail is out of the inbox (a close's archive step), with
    its event."""
    patch(entry_id, {"email_archived": 1}, actor="code:archive", verb="archive", touch=False,
          conn=db)


def _close_moves_mail() -> bool:
    """Whether a close moves its mail out of the inbox (the default), or
    only marks it read in place: `close_moves_mail: false` in the
    inbox_as_completion block of the autonomy tiers, for an install where
    read mail is done mail and nothing is archived."""
    try:
        try:
            import ledger_sync as _sync
        except ModuleNotFoundError:  # imported as preprocessor.<mod>
            from preprocessor import ledger_sync as _sync
        block = _sync._inbox_completion_block() or {}
    except Exception:
        return True
    return block.get("close_moves_mail", True) is not False


def _mark_read(message_id: str, gmail: bool) -> dict:
    """Mark one message read in place (mediated CLIs); never moves it."""
    if gmail:
        try:
            p = subprocess.run([sys.executable, str(Path(__file__).parent / "mail_actions.py"),
                                "mark-read", "--provider", "gmail", "--message-id", message_id],
                               capture_output=True, text=True, timeout=60)
            out = p.stdout or ""
            r = json.loads(out[out.find("{"):]) if "{" in out else {"error": (p.stderr or "")[:160]}
        except Exception as e:
            r = {"error": str(e)}
    else:
        r = _graph_cli("mark-read", "--message-id", message_id)
    return {"marked_read": False, "error": r["error"]} if r.get("error") else {"marked_read": True}


def _unread_through(conversation_id: str, message_id: str) -> list[str]:
    """Ids of the unread received messages of a thread that came at or
    before `message_id` (itself left out). A later message may be a new
    ask, so it is left alone."""
    r = _graph_cli("get-conversation", "--conversation-id", conversation_id, "--max-chars", "0")
    if r.get("error"):
        raise RuntimeError(r["error"])
    msgs = [m for m in r.get("messages") or [] if not m.get("is_draft")]
    cut = next((m.get("sent") or "" for m in msgs if m.get("id") == message_id), "")
    if not cut:
        return []
    return [m["id"] for m in msgs if m.get("id") != message_id and not m.get("is_read")
            and (m.get("sent") or "") <= cut]


def _read_after_close(row) -> dict:
    """A close on an install that keeps its mail in the inbox: the row's
    mail, and the unread mail before it in its thread, is marked read."""
    out: dict = {}
    msg_id = row["source_message_id"]
    if not msg_id:
        return out
    gmail = bool(row["gmail_thread_id"]) or str(row["id"] or "").startswith("gmail-")
    out["email_read"] = _mark_read(msg_id, gmail)
    conv = (row["conversation_id"] or "").strip()
    if conv and not gmail:
        try:
            earlier = _unread_through(conv, msg_id)
        except Exception as e:
            earlier, out["thread_read_error"] = [], str(e)[:160]
        if earlier:
            out["thread_read"] = [{"message_id": m, **_mark_read(m, False)} for m in earlier]
    return out


def _archive_after_close(db, row, closed_ids: list[str], skip: bool) -> dict:
    """Move the closed rows' mail out of the inbox. The whole thread goes
    only when nothing open is left on it; otherwise only the closed rows'
    own messages, so an open row's mail stays where the user sees it."""
    out: dict = {}
    if skip:
        return out
    if not _close_moves_mail():
        return _read_after_close(row)
    msg_id = row["source_message_id"]
    if msg_id and not row["email_archived"]:
        res = _archive_email(msg_id)
        out["email_archive"] = res
        if res.get("archived"):
            _mark_archived(db, row["id"])
    conv_id = (row["conversation_id"] or "").strip()
    if not conv_id:
        return out
    still_open = db.execute(
        "SELECT id FROM ledger WHERE conversation_id = ? AND status IN "
        "('open', 'snoozed', 'follow_up') AND " + CORE_ROW_SQL, (conv_id,)).fetchall()
    if not still_open:
        conv = _archive_conversation(conv_id)
        out["conversation_archive"] = conv
        # The message id was stale and the thread has nothing left in the
        # inbox: the mail is already where a close puts it.
        if msg_id and (out.get("email_archive") or {}).get("gone") and conv.get("archived") \
                and not conv.get("errors"):
            out["email_archive"] = {"archived": True, "by": "conversation",
                                    "note": "the message had already left the inbox; its id was stale"}
            _mark_archived(db, row["id"])
        return out
    out["conversation_kept"] = [r[0] for r in still_open][:10]
    for cid in closed_ids[1:]:
        sib = db.execute("SELECT source_message_id, email_archived FROM ledger WHERE id = ?",
                         (cid,)).fetchone()
        if sib and sib[0] and not sib[1]:
            _archive_email(sib[0])
    return out


def cmd_close(args) -> int:
    """Close an entry on decisive evidence, or record a proposal.

    closure.settle applies the policy to the request's signal: the user's
    word (--user-said), a standing rule (--user-rule), a duplicate
    (--duplicate-of) or a signal an owner process names (--signal) can
    close; anything else a model lane asks for is recorded as a proposal
    the user confirms in one click, and the row stays open."""
    import closure
    if not args.id:
        _output({"error": "--id is required"})
        return 1

    db = _get_db()
    row = db.execute("SELECT * FROM ledger WHERE id = ?", (args.id,)).fetchone()
    if not row:
        _output({"error": f"Entry not found: {args.id}"})
        db.close()
        return 1
    req = _close_request(db, args, row)
    if req.how == "error":
        _output({"error": req.error})
        db.close()
        return 1
    refused = _all_parts_refusal(db, args, row, req)
    if refused:
        _output(refused)
        db.close()
        return 1
    signal, evidence = req.signal, dict(req.evidence or {})
    note = args.note or "closed"
    actor = "cli:" + (_lane() if not _is_owner() else "owner")
    sweep = False if getattr(args, "no_sweep", False) else None
    if req.how in ("claim", "propose"):
        if req.how == "claim" and req.rule:
            res = closure.claim(db, req.target, quote="", run=_rule_run(), lane=_lane(), actor=actor,
                                note=note, skip_archive=bool(args.skip_archive), sweep=sweep,
                                rule=req.rule, rule_text=str((find_rule(req.rule) or {}).get("text") or ""))
        elif req.how == "claim":
            res = closure.claim(db, req.target, quote=req.quote,
                                run=_rule_run() if req.fold else _claim_run(), lane=_lane(),
                                actor=actor, note=note, duplicate_of=req.duplicate_of,
                                skip_archive=bool(args.skip_archive), sweep=sweep, fold=req.fold,
                                not_mine=bool(getattr(args, "not_mine", False)))
        else:
            res = closure.propose(db, args.id, signal=signal, actor=actor,
                                  note=f"{req.why}: {note}" if req.why else note, evidence=evidence)
        db.commit()
        out = {"ok": res["action"] in ("claimed", "proposed"), "action": res["action"],
               "signal": res.get("signal") or signal,
               "message": _claim_message(res["action"], req)}
        if res["action"] not in ("claimed", "proposed"):
            out["why"] = res.get("why", "")
        updated = _read_row(db, args.id)
        db.close()
        out["entry"] = shown_kept([_row_to_dict(updated)])[0]
        return _output(out) or 0
    res = closure.settle(db, args.id, signal=signal, actor=actor, note=note,
                         evidence=evidence or None,
                         evidence_ts=getattr(args, "evidence_ts", None) or "",
                         sweep=sweep)
    db.commit()
    out: dict = {"ok": res["action"] in ("closed", "proposed"), "action": res["action"],
                 "signal": signal}
    if req.then_claim and res["action"] == "closed":
        # A repeat closed at once; the user's words, as a claim, close the
        # row it repeats when the turn ends (closure.claim).
        then = closure.claim(db, req.then_claim, quote=req.quote, run=_claim_run(), lane=_lane(),
                             actor=actor, note=note, skip_archive=bool(args.skip_archive))
        db.commit()
        out["repeats"] = {"id": req.then_claim, "action": then["action"],
                          "message": _claim_message(then["action"], req)}
    if res["action"] == "closed":
        out.update(_archive_after_close(db, row, res["ids"], args.skip_archive))
        db.commit()
        if len(res["ids"]) > 1:
            out["co_closed_siblings"] = res["ids"][1:]
        folded = res.get("folded") or {}
        if folded:
            out["folded_into"] = {"id": evidence.get("duplicate_of"), **folded}
            if folded.get("closed"):
                prim = db.execute("SELECT * FROM ledger WHERE id = ?",
                                  (folded["closed"][0],)).fetchone()
                if prim is not None:
                    _archive_after_close(db, prim, folded["closed"], args.skip_archive)
                    db.commit()
    elif res["action"] == "proposed":
        out["message"] = (
            "Recorded as a proposal; the row stays open. The user confirms it in "
            "chat with one click. If the user told you it is done, close it with "
            "--user-said \"<their words>\"; if it repeats another row, with "
            "--duplicate-of <id>.")
        if evidence.get("asked_signal") == "user_rule":
            out["message"] += (" --user-rule takes the id of an active rule the owner set: python3 "
                               "/home/ea-bot/ea-system/preprocessor/preferences.py list "
                               "shows each rule with its id; a rule written by the assistant "
                               "does not count.")
    else:
        out["why"] = res.get("why", "")
    updated = db.execute("SELECT * FROM ledger WHERE id = ?", (args.id,)).fetchone()
    db.close()
    out["entry"] = shown_kept([_row_to_dict(updated)])[0]
    return _output(out) or 0


# A model lane's close of a whole item (the owner's word on all of it)
# closes every open part first (closure.settle's item branch). With two or
# more open parts a vague "done" must not end them all: the lane names
# --all-parts, or closes the part that is done. Each refusal is an event
# (`refuse`, signal all_parts) the parts metrics count by lane.
ALL_PARTS = "all_parts"


def _part_title(r) -> str:
    r = shown_kept([_row_to_dict(r)])[0]
    return brief_title(str(_field(r, "description") or "") or str(_field(r, "id") or ""), 80)


def _all_parts_refusal(db, args, row, req: CloseRequest) -> dict | None:
    """The answer for a model lane's close of an item with two or more open
    parts that names neither --all-parts nor a part, else None."""
    if req.how not in ("claim", "settle") or _is_owner() or getattr(args, "all_parts", False):
        return None
    if req.how == "settle" and req.signal not in ("user_stated", "user_rule"):
        return None     # anything else a lane asks is refused on an item by settle
    entry = _row_to_dict(row)
    if not is_item(entry) or _cases.is_case_row(entry):
        return None
    open_parts = [r for r in _part_rows(db, row["id"]) if r["status"] in OPEN_STATUSES]
    if len(open_parts) < 2:
        return None
    lane = _lane()
    _closure_mod().record_event(db, row["id"], "refuse", signal=ALL_PARTS, actor=f"cli:{lane}",
                                evidence={"open_parts": len(open_parts), "lane": lane})
    db.commit()
    titles = [_part_title(r) for r in open_parts]
    return {"ok": False, "action": "refused", "error": (
        f"This item has {len(open_parts)} open parts: " + "; ".join(titles[:8])
        + ". Close the part that is done (close --id <part>), or pass --all-parts when the user "
          "said all of it is done."),
        "open_parts": [{"id": r["id"], "title": t} for r, t in zip(open_parts, titles)]}


def _item_reopen(db, row) -> tuple[list[str], dict | None]:
    """A reopen of a whole item that is no work case's ("Not done" on it):
    (the parts to reopen with it, None), or ([], the answer) when its parts
    were done one by one and the owner must say which is not done. The
    parts its own close on his word closed (their close names the item:
    `with_item`) reopen with it."""
    entry = _row_to_dict(row)
    if not is_item(entry) or _cases.is_case_row(entry) or row["status"] in OPEN_STATUSES:
        return [], None
    last = db.execute("SELECT seq, signal FROM ledger_events WHERE entry_id = ? AND kind = 'close' "
                      "ORDER BY seq DESC LIMIT 1", (row["id"],)).fetchone()
    closed = [r for r in _part_rows(db, row["id"]) if r["status"] not in OPEN_STATUSES]
    if last is None or not closed:
        return [], None
    if str(last[1] or "") not in ROLLUP_SIGNALS:
        batch = []
        for r in closed:
            e = db.execute("SELECT evidence FROM ledger_events WHERE entry_id = ? AND kind = 'close' "
                           "ORDER BY seq DESC LIMIT 1", (r["id"],)).fetchone()
            try:
                ev = json.loads(e[0]) if e and e[0] else {}
            except ValueError:
                ev = {}
            if isinstance(ev, dict) and ev.get("with_item") == row["id"]:
                batch.append(r["id"])
        return batch, None
    order = sorted(closed, key=lambda r: str(r["closed_at"] or ""), reverse=True)
    return [], {"ok": False, "action": "which_part", "error": (
        "Its parts were done one at a time. Which one is not done? Reopen that part "
        "(update --id <part> --status open); the item opens with it."),
        "parts": [{"id": r["id"], "title": _part_title(r), "closed_at": r["closed_at"] or ""}
                  for r in order]}


def _claim_message(action: str, req: CloseRequest) -> str:
    """What a model lane's checked close did, in its own words."""
    if action == "claimed" and req.rule:
        return ("Recorded under the rule. It closes when this run ends if the user's own record "
                "says he set that rule; a rule the assistant wrote leaves it open for his OK. Say "
                "it is closed only for a rule `preferences.py list` shows without \"written by the "
                "assistant\".")
    if action == "claimed" and req.fold:
        return ("Recorded as a repeat inside one work case. It closes when this run ends if the "
                "user's own record says both rows were put in the case by his mail or by him"
                + (", or once his words are found in his own messages" if req.quote else "")
                + "; a row the assistant put in the case stays open for his OK. Do not report "
                "it as closed.")
    if action == "claimed":
        return ("Recorded with the user's words. It closes when this turn ends, once those "
                "words are found in the user's own messages in this conversation; report it "
                "as closed. Words that are not the user's leave it open for him to confirm.")
    if action != "proposed":
        return "Nothing was recorded."
    if req.how == "claim" and req.fold and not req.quote:
        return ("Recorded as a proposal: no step of the user's follows this run to check who put "
                "the rows in the case. The row stays open until the user confirms it on a card; "
                "do not report it as closed.")
    if req.how == "claim":
        return ("Recorded as a proposal: this run has no message from the user to check the "
                "words against. The row stays open until the user confirms it on a card; do "
                "not report it as closed.")
    return ("Recorded as a proposal: the row it repeats is on another thread or case, or "
            "closed. The row stays open until the user confirms it on a card; do not report "
            "it as closed.")


def cmd_propose(args) -> int:
    """Record that a row looks done, without closing it. For an owner
    process whose signal the hill climb promoted (closure_policy.py), the
    row closes at once instead, and the bot's note tells the user."""
    import closure
    db = _get_db()
    if not db.execute("SELECT 1 FROM ledger WHERE id = ?", (args.id,)).fetchone():
        _output({"error": f"Entry not found: {args.id}"})
        db.close()
        return 1
    sig = (args.signal or "").strip() or f"llm:{_lane()}"
    evidence = {"evidence": args.evidence} if args.evidence else None
    res = closure.propose_or_promote(db, args.id, signal=sig,
                                     actor="cli:" + ("owner" if _is_owner() else _lane()),
                                     note=args.why or "", evidence=evidence,
                                     evidence_ts=args.evidence_ts or "")
    db.commit()
    db.close()
    _output({"ok": res["action"] in ("proposed", "closed"), **res})
    return 0


def cmd_note_reply(args) -> int:
    """Record what this run did about the reply a row owes (a draft made,
    a decision asked of the user, or nothing to send), so the next run
    does not do it again. The record stands until the other side writes
    again."""
    rec = note_reply(args.id, args.outcome, draft_id=args.draft_id or "", note=args.note or "",
                     choices=args.choice or (), actor=getattr(args, "actor", "") or "",
                     surface=getattr(args, "surface", "") or "")
    if rec is None:
        _output({"error": f"Entry not found, or it names no message to answer: {args.id}"})
        return 1
    _output({"ok": True, "id": args.id, "reply_queue": rec})
    return 0


def cmd_reply_queue(args) -> int:
    """The replies that wait now (reply_backlog on the live rows), oldest
    first: the rows `--min-age` days old or more, with `owed` counting the
    whole queue. The bot's Replies card reads it, and so does a chat turn
    that scans the inbox (`--min-age 0`: the replies that came today too);
    the briefing's own copy is as old as the run that made it."""
    try:
        import user_tz
        zone = user_tz.zone()
    except Exception:
        zone = None   # the system's zone
    first = reply_ladder()["draft"]
    min_age = first if args.min_age is None else args.min_age
    # The owner's word on each row's item, live and in the carried shape
    # (his own words only): the bot's Replies card, the Draft turn and a
    # chat turn's scan block read it from here.
    rows = _item_context().attach_words(get_open_entries(), lane="reply_queue", compact=True)
    queue = reply_backlog(rows, draft_convs=None, zone=zone,
                          cap=REPLY_BACKLOG_CAP, min_days=min(min_age, first))
    owed = queue[0]["total"] if queue else 0
    entries = shown_kept([e for e in queue if e["age_days"] >= min_age], rows)
    _output({"owed": owed, "count": len(entries), "entries": entries})
    return 0


def cmd_promoted(args) -> int:
    """The rows the hill climb closed at once that the user has not been
    told of. `--noted ID...` (the bot, after its note is up) archives each
    row's mail as any close does and marks it told."""
    import closure
    db = _get_db()
    out: dict = {}
    if args.noted:
        if not _is_owner():
            _output({"error": "promoted --noted is the bot's, after it posts the note"})
            db.close()
            return 1
        done = []
        for rid in args.noted:
            row = db.execute("SELECT * FROM ledger WHERE id = ?", (rid,)).fetchone()
            if row is None or not closure.mark_noted(db, rid, actor=getattr(args, "actor", ""),
                                                     surface=getattr(args, "surface", "")):
                continue
            arch = _archive_after_close(db, row, [rid], skip=False)
            db.commit()
            done.append({"id": rid, **arch})
        out["noted"] = done
    rows = closure.promoted_closes(db)
    db.close()
    out.update(count=len(rows), entries=shown_kept([
        {"id": r["id"], "type": r.get("type"), "description": r.get("description"),
         "signal": (r.get("closed_by") or {}).get("signal"),
         "why": (r.get("closed_by") or {}).get("why") or "",
         "closed_at": r.get("closed_at")} for r in rows], rows))
    _output(out)
    return 0


# What undoes a close made without a card, as the close note's Not done does.
UNASKED_UNDO = ("Not done on Home or on its note; or ledger.py update --id <id> --status open "
                "--last-action \"<date>: reopened, the owner says it is not done\"")


def cmd_unasked(args) -> int:
    """Every close Tacitus made without a card (the hill climb's promoted
    and quiet tiers) in the last `--days`, newest first, with its signal in
    words and whether it still stands: the one list of them, and how to undo
    one."""
    import closure
    import closure_policy
    db = _get_db()
    since = (datetime.now(timezone.utc) - timedelta(days=max(args.days, 0))).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        found = closure.unasked_closes(db, since=since)
        if args.signal:
            want = {closure_policy.base_signal(s) for s in args.signal}
            found = [r for r in found if closure_policy.base_signal(r["signal"]) in want]
        ids = sorted({r["id"] for r in found})
        rows = []
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            rows += [_row_to_dict(r) for r in db.execute(
                f"SELECT * FROM ledger WHERE id IN ({','.join('?' * len(chunk))})", chunk)]
    finally:
        db.close()
    by_id = {r["id"]: r for r in rows}
    entries = [{"id": r["id"], "description": (by_id.get(r["id"]) or {}).get("description") or "",
                "signal": r["signal"], "kind": closure_policy.label(r["signal"]), "tier": r["tier"],
                "closed_at": r["at"], "why": r["why"], "now": r["now"]} for r in found]
    _output({"days": args.days, "count": len(entries),
             "standing": sum(1 for e in entries if e["now"] == "closed"),
             "undone": sum(1 for e in entries if e["now"] == "reopened"),
             "undo": UNASKED_UNDO, "entries": shown_kept(entries, rows)})
    return 0


def cmd_confirm(args) -> int:
    """The user agreed a proposed row is done: close it. The bot's card
    click runs this as the owner; a model lane that heard the user say so
    closes with `close --user-said` instead, which records their words."""
    import closure
    if not _is_owner():
        _output({"error": "confirm is the user's click on the card; when the user "
                          "told you the row is done, use close --user-said \"<their words>\""})
        return 1
    db = _get_db()
    res = closure.confirm(db, args.id, actor=args.actor or "user")
    db.commit()
    out = {"ok": res["action"] == "closed", **res}
    if res["action"] == "closed":
        row = db.execute("SELECT * FROM ledger WHERE id = ?", (args.id,)).fetchone()
        out.update(_archive_after_close(db, row, res["ids"], args.skip_archive))
        db.commit()
    db.close()
    _output(out)
    return 0


def cmd_reject(args) -> int:
    """The user says a proposed row is still open: keep it, veto the signal.
    The owner's tap (the bot, Home, a card) rejects at once. A model lane
    that heard him say so passes his words (`--user-said`): a claim that
    rejects when the chat turn ends, once the bot finds them in his
    messages (closure.claim_reject); a lane with no message of his to
    check them against cannot reject."""
    import closure
    if not _is_owner():
        quote = " ".join(str(getattr(args, "user_said", None) or "").split())
        run = _claim_run()
        if not quote or not run:
            _output({"error": "reject is the user's: his Not done on a card or on Home, or his "
                              "words in a chat turn (reject --id <id> --user-said \"<their "
                              "words>\")" + ("" if run else "; this run has no message of his "
                                             "to check them against")})
            return 1
        db = _get_db()
        if _read_row(db, args.id) is None:
            db.close()
            _output({"error": f"Entry not found: {args.id}"})
            return 1
        res = closure.claim_reject(db, args.id, quote=quote, run=run, actor=f"cli:{_lane()}")
        db.commit()
        db.close()
        _output({"ok": res["action"] == "claimed", **res,
                 "message": "Recorded with the user's words. The row is kept open when this turn "
                            "ends, once those words are found in his own messages in this "
                            "conversation."})
        return 0
    db = _get_db()
    res = closure.reject(db, args.id, actor=args.actor or "user")
    db.commit()
    db.close()
    _output({"ok": res["action"] == "kept_open", **res})
    return 0


def cmd_claims(args) -> int:
    """The claims of the user's word that wait for their check: those of
    one chat turn with --run."""
    import closure
    db = _get_db()
    rows = closure.claims(db, args.run or "")
    rows = shown_kept(rows, _claim_rows(db, rows)) if rows and not _is_owner() else rows
    db.close()
    _output({"count": len(rows), "entries": rows})
    return 0


def cmd_check_claims(args) -> int:
    """After a chat turn (the bot) or a scheduled run (run-agent.sh), as
    the owner: settle the claims the run made, those on the user's word
    against his own messages in its conversation, read from --said-file
    (JSON {"said": ["...", ...]}, `-` for stdin; a scheduled run has none),
    those by a rule against his own record of the rules he set
    (active_rule), a repeat inside one work case against his own record of
    who put the rows in the case (owner_joined), a delivery a lane marked
    on a case's row against the same record (owner_linked). A close found
    closes the row and archives its mail as
    `close` does; any other leaves the row open on its proposal
    (closure.check_claims)."""
    import closure
    if not _is_owner():
        _output({"error": "check-claims is the owner's step after a chat turn or a scheduled run"})
        return 1
    try:
        raw = sys.stdin.read() if args.said_file == "-" else Path(args.said_file).read_text()
        said = json.loads(raw or "{}").get("said") or []
        said = [str(t) for t in said if isinstance(t, str)]
    except (OSError, ValueError, AttributeError) as e:
        _output({"error": f"--said-file unreadable: {str(e)[:160]}"})
        return 1
    db = _get_db()
    before = {c["id"]: _read_row(db, c["id"]) for c in closure.claims(db, args.run)}
    res = closure.check_claims(db, args.run, said, rule_check=active_rule,
                               link_check=owner_joined, done_check=owner_linked)
    db.commit()
    # A row the run opened again (the assistant on his word) is written
    # into the owner's record here: the run's own process writes no line.
    try:
        closure.note_seen_open(db)
    except Exception as e:
        print(f"NOTE: rows opened in the run were not written to the owner's record: "
              f"{type(e).__name__}: {str(e)[:160]}", file=sys.stderr)
    for c in res["closed"]:
        row = before.get(c["id"])
        if row is None:
            continue
        c.update(_archive_after_close(db, row, c["ids"], c.get("skip_archive")))
        db.commit()
        for rid in (c.get("folded") or {}).get("closed") or []:
            prim = _read_row(db, rid)
            if prim is not None:
                _archive_after_close(db, prim, [rid], c.get("skip_archive"))
                db.commit()
    db.close()
    _output({"ok": True, "run": args.run, **res})
    return 0


def _meta_of(row) -> dict:
    try:
        meta = json.loads(row["metadata"] or "{}")
    except (json.JSONDecodeError, TypeError):
        meta = {}
    return meta if isinstance(meta, dict) else {}


def cmd_hold(args) -> int:
    """The owner's Not done: the open row is held, still open and not now
    (is_held). It records when (and the user's local date then, which the
    date rule counts from), and the other side's latest message then, so a
    newer one ends the hold. The owner's tap alone: a model lane
    never holds a row. updated_at stays: a hold is no work on the item."""
    if not _is_owner():
        _output({"error": "hold is the owner's Not done on Home or a card; a model lane never holds a row"})
        return 1
    db = _get_db()
    row = db.execute("SELECT * FROM ledger WHERE id = ?", (args.id,)).fetchone()
    if row is None or row["status"] not in OPEN_STATUSES:
        db.close()
        _output({"error": f"No open row: {args.id}"})
        return 1
    rec = {"at": _now(), "day": local_today().isoformat(), "inbound": latest_inbound(_row_to_dict(row)),
           "by": args.actor or "user"}
    patch(args.id, meta={HOLD: rec}, actor=rec["by"], kind="hold", evidence={"inbound": rec["inbound"]},
          verb="hold", touch=False, conn=db)
    db.commit()
    db.close()
    _output({"ok": True, "id": args.id, "hold": rec})
    return 0


def cmd_unhold(args) -> int:
    """The owner works on a held row (a note, a draft, an answer, Ask): its
    hold ends for good (`ended`), and Home lists it again at once. A row
    with no hold, or one already ended, is left as it is."""
    db = _get_db()
    row = db.execute("SELECT * FROM ledger WHERE id = ?", (args.id,)).fetchone()
    if row is None:
        db.close()
        _output({"error": f"Entry not found: {args.id}"})
        return 1
    def end(meta: dict) -> dict:
        rec = hold_of(meta)
        if rec and not rec.get("ended"):
            meta[HOLD] = {**rec, "ended": _now()}
        return meta

    res = patch(args.id, meta=end, actor=args.actor or "user", kind="unhold",
                note=args.why or "", verb="unhold", touch=False, conn=db)
    ended = res["changed"]
    db.commit()
    db.close()
    _output({"ok": True, "id": args.id, "ended": ended})
    return 0


def cmd_proposals(args) -> int:
    """Open rows that carry a close proposal. `--mark-carded` notes that
    the listed ids are on a confirm card, so the next card skips them."""
    import closure
    if getattr(args, "mark_carded", None) and not _is_owner():
        _output({"error": "proposals --mark-carded is the bot's, after it posts the card"})
        return 1
    db = _get_db()
    if getattr(args, "mark_carded", None):
        closure.mark_carded(db, args.mark_carded, actor=getattr(args, "actor", ""),
                            surface=getattr(args, "surface", ""))
        db.commit()
    rows = closure.pending_proposals(db)
    db.close()
    _output({"count": len(rows), "entries": shown_kept([
        {"id": r["id"], "type": r.get("type"), "description": r.get("description"),
         "from_email": r.get("from_email"), "from_name": r.get("from_name"),
         "conversation_id": r.get("conversation_id"),
         "gmail_thread_id": r.get("gmail_thread_id"),
         "recent": recent_messages(r), "proposal": r["close_proposal"],
         # a claim of the user's word that waits for its turn's check
         # (closure.claim): the bot cards it only once that turn is over
         **({"claim_run": str(r["close_claim"].get("run") or "")}
            if isinstance(r.get("close_claim"), dict) else {})} for r in rows], rows)})
    return 0


RECENT_MESSAGES = 3


def kept_thread(entry: dict, brief: dict | None = None) -> bool:
    """The row's mail is kept from the frontier models (on the machine, or
    facts only): a surface they read shows no gist of it. A row the
    briefing stamped `local` from the shared check (keep_gate) counts too."""
    brief = brief if brief is not None else entry.get("thread_brief")
    brief = brief if isinstance(brief, dict) else {}
    return bool(entry.get("kept_from_frontier") or entry.get("kept_from_claude")
                or brief.get("kept_from_frontier") or brief.get("kept_from_claude")
                or entry.get("keep_level") == "local"
                or brief.get("keep_level") in ("local", "facts"))


def recent_messages(entry: dict, n: int = RECENT_MESSAGES) -> list[dict]:
    """The last `n` messages of the row's thread, oldest first, from its
    thread brief: who sent each, when, whether the user did, and the
    remote model's gist. A chat card shows them, and the chat's models read
    its history, so a kept thread (kept_thread) gives no gist and says so
    (`kept`); a message the model has not read yet has none either."""
    brief = entry.get("thread_brief")
    msgs = brief.get("messages") if isinstance(brief, dict) else None
    if not isinstance(msgs, list):
        return []
    kept = kept_thread(entry, brief)
    msgs = sorted((m for m in msgs if isinstance(m, dict)),
                  key=lambda m: str(m.get("received") or ""))
    return [{"from": str(m.get("from") or ""), "received": str(m.get("received") or ""),
             "own": bool(m.get("own")), "gist": "" if kept else str(m.get("gist") or ""),
             **({"kept": True} if kept else {})}
            for m in msgs[-n:]]


def cmd_closure_report(args) -> int:
    """Per signal: closes, false closes (reopened), proposals and their
    fate, and the hill climb's state for it (`policy`: promoted, demoted,
    base, or never for a signal outside the loop)."""
    import closure
    import closure_policy
    db = _get_db()
    since = ""
    if args.days:
        since = (datetime.now(timezone.utc) - timedelta(days=args.days)).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
    rep = closure.report(db, since=since)
    db.close()
    for sig, row in rep["signals"].items():
        row["policy"] = (closure_policy.recorded(sig) or "base") if closure_policy.in_loop(sig) \
            else "never"
    data = closure_policy.load()
    rep["policy"] = {"enabled": closure_policy.enabled(), "frozen": bool(data.get("frozen")),
                     "updated_at": data.get("updated_at") or ""}
    _output(rep, pretty=True)
    return 0


def cmd_get(args) -> int:
    """Get a single entry by ID."""
    if not args.id:
        _output({"error": "--id is required"})
        return 1

    db = _get_db()
    row = db.execute("SELECT * FROM ledger WHERE id = ?", (args.id,)).fetchone()
    db.close()

    if not row:
        _output({"error": f"Entry not found: {args.id}"})
        return 1

    _output(shown_kept([shown_hold(_row_to_dict(row))])[0])
    return 0


def cmd_list(args) -> int:
    """List entries with optional filters."""
    db = _get_db()
    where = []
    params = []

    if args.status:
        statuses = _status_filter(args.status)
        where.append(f"status IN ({','.join('?' * len(statuses))})")
        params.extend(statuses)

    if args.type:
        types = sorted({canonical_type(t) for t in args.type.split(",") if t.strip()})
        where.append(f"{SHOWN_TYPE_SQL} IN ({','.join('?' * len(types))})")
        params.extend(types)

    if args.stale:
        # Items older than N days that are still open
        where.append("status NOT IN ('completed', 'closed')")
        where.append("date_identified IS NOT NULL")
        where.append("""
            julianday('now') - julianday(
                CASE WHEN date_identified LIKE '%T%'
                     THEN substr(date_identified, 1, 10)
                     ELSE date_identified END
            ) >= ?
        """)
        params.append(args.stale)

    if args.from_email:
        where.append("from_email LIKE ?")
        params.append(f"%{args.from_email}%")

    if args.has_deadline:
        where.append("deadline IS NOT NULL")
        # Default to open items only (like --stale) unless status already filtered
        if not args.status:
            where.append("status NOT IN ('completed', 'closed')")

    # Source filter: defaults to main-EA-only. Plugins pass --source
    # plugin:<name> via the ea_plugins.ledger helper; admin paths can
    # pass --include-plugins to see everything.
    src_sql, src_params = _source_filter_sql(
        getattr(args, "source", None),
        getattr(args, "include_plugins", False),
    )
    if src_sql:
        # _source_filter_sql returns " AND ..."; this list is joined with
        # " AND " of its own, so the fragment goes in bare.
        where.append(src_sql.removeprefix(" AND "))
        params.extend(src_params)

    where_clause = (" WHERE " + " AND ".join(where)) if where else ""
    limit = min(args.limit or 50, 200)

    rows = db.execute(
        f"SELECT * FROM ledger{where_clause} ORDER BY date_identified DESC LIMIT ?",
        params + [limit]
    ).fetchall()
    db.close()

    today = local_today()
    entries = shown_kept([shown_hold(_row_to_dict(r), today) for r in rows])
    _output({"count": len(entries), "entries": entries})
    return 0


def cmd_search(args) -> int:
    """Search entries by text, by conversation id, or both.

    `--conversation-id` matches the COLUMN exactly. The LIKE below covers
    text columns only, so a conversation id passed as --query matches
    nothing: callers looking a thread up by id need the exact-column form.
    """
    conv_id = (getattr(args, "conversation_id", None) or "").strip()
    if not args.query and not conv_id:
        _output({"error": "--query or --conversation-id is required"})
        return 1

    db = _get_db()
    clauses = []
    params: list = []

    if args.query:
        q = f"%{args.query}%"
        clauses.append("(description LIKE ? OR notes LIKE ? OR from_name LIKE ?"
                       " OR from_email LIKE ? OR last_action LIKE ?)")
        params.extend([q, q, q, q, q])

    if conv_id:
        clauses.append("conversation_id = ?")
        params.append(conv_id)

    text_match = " AND ".join(clauses)

    if args.status:
        statuses = _status_filter(args.status)
        status_filter = f" AND status IN ({','.join('?' * len(statuses))})"
        params.extend(statuses)
    else:
        status_filter = ""

    src_sql, src_params = _source_filter_sql(
        getattr(args, "source", None),
        getattr(args, "include_plugins", False),
    )
    params.extend(src_params)

    rows = db.execute(f"""
        SELECT * FROM ledger
        WHERE {text_match}{status_filter}{src_sql}
        ORDER BY date_identified DESC LIMIT ?
    """, params + [args.limit or 20]).fetchall()
    db.close()

    today = local_today()
    entries = shown_kept([shown_hold(_row_to_dict(r), today) for r in rows])
    out = {"count": len(entries), "query": args.query, "entries": entries}
    if conv_id:
        out["conversation_id"] = conv_id
    _output(out)
    return 0


def cmd_stats(args) -> int:
    """Quick summary statistics."""
    db = _get_db()
    src_sql, src_params = _source_filter_sql(
        getattr(args, "source", None),
        getattr(args, "include_plugins", False),
    )
    # _source_filter_sql returns " AND ..."; for queries with no WHERE
    # clause, swap leading AND for WHERE. For the queries below that
    # already have a WHERE, just append the fragment.
    src_where_only = src_sql.replace(" AND ", " WHERE ", 1) if src_sql else ""

    total = db.execute(
        f"SELECT COUNT(*) FROM ledger{src_where_only}",
        src_params
    ).fetchone()[0]
    by_status = db.execute(
        f"SELECT status, COUNT(*) as n FROM ledger{src_where_only} "
        f"GROUP BY status ORDER BY n DESC",
        src_params
    ).fetchall()
    by_type = db.execute(
        f"SELECT {SHOWN_TYPE_SQL} AS type, COUNT(*) as n FROM ledger "
        f"WHERE status NOT IN ('completed','closed'){src_sql} "
        f"GROUP BY 1 ORDER BY n DESC",
        src_params
    ).fetchall()
    stale_7 = db.execute(f"""
        SELECT COUNT(*) FROM ledger
        WHERE status NOT IN ('completed','closed')
        AND date_identified IS NOT NULL
        AND julianday('now') - julianday(
            CASE WHEN date_identified LIKE '%T%'
                 THEN substr(date_identified, 1, 10)
                 ELSE date_identified END
        ) >= 7
        {src_sql}
    """, src_params).fetchone()[0]
    upcoming_deadlines = db.execute(f"""
        SELECT * FROM ledger
        WHERE status NOT IN ('completed','closed')
        AND deadline IS NOT NULL
        AND deadline >= date('now')
        {src_sql}
        ORDER BY deadline LIMIT 5
    """, src_params).fetchall()
    db.close()
    upcoming_deadlines = shown_kept([_row_to_dict(r) for r in upcoming_deadlines])

    _output({
        "total": total,
        "by_status": {r[0]: r[1] for r in by_status},
        "open_by_type": {r[0]: r[1] for r in by_type},
        "stale_7_days": stale_7,
        "upcoming_deadlines": [
            {"id": r["id"], "description": brief_title(r["description"], 60), "deadline": r["deadline"]}
            for r in upcoming_deadlines
        ],
    })
    return 0


def cmd_dump(args) -> int:
    """Dump all entries as JSON (for backup/debug)."""
    db = _get_db()
    where = ""
    params = []
    if args.status:
        statuses = _status_filter(args.status)
        where = f" WHERE status IN ({','.join('?' * len(statuses))})"
        params = statuses

    rows = db.execute(
        f"SELECT * FROM ledger{where} ORDER BY date_identified DESC", params
    ).fetchall()
    db.close()

    entries = shown_kept([_row_to_dict(r) for r in rows])
    _output(entries, pretty=True)
    return 0


# ── Programmatic API (for import by preprocess.py etc.) ─────────────────

def get_open_entries(db_path: Path | None = None,
                     source: str | None = None,
                     include_plugins: bool = False) -> list[dict]:
    """Return all non-closed entries. For use by preprocessor.

    By default returns only main-EA rows (is_core_row). Set
    include_plugins=True for cross-cutting reads, or pass source="plugin:<name>"
    for a plugin-scoped read.
    """
    path = db_path or DB_PATH
    conn = guarded_connect(path)
    conn.row_factory = sqlite3.Row
    src_sql, src_params = _source_filter_sql(source, include_plugins)
    rows = conn.execute(
        f"SELECT * FROM ledger WHERE status NOT IN ('completed','closed'){src_sql} "
        f"ORDER BY date_identified DESC",
        src_params
    ).fetchall()
    conn.close()
    return [_row_to_dict(r) for r in rows]


def get_all_entries() -> list[dict]:
    """Every row, open and closed, a plugin's too."""
    conn = guarded_connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        return [_row_to_dict(r) for r in conn.execute("SELECT * FROM ledger")]
    finally:
        conn.close()


def set_metadata(entry_id: str, db_path: Path | None = None, **fields) -> bool:
    """Merge fields into one row's metadata without touching updated_at,
    for owner-side writers (patch). False when the row is missing. A
    refresh of one QUIET key (the thread brief, the privacy label) is
    quiet; any other change is an event."""
    quiet = next(iter(fields)) if len(fields) == 1 and set(fields) <= QUIET_META else ""
    return _merge_meta(entry_id, db_path, fields, quiet=quiet)


def _merge_meta(entry_id: str, db_path: Path | None, fields: dict, *, actor: str = "",
                surface: str = "", verb: str = "set_metadata", quiet: str = "") -> bool:
    return patch(entry_id, meta=fields, actor=actor, surface=surface, verb=verb, quiet=quiet,
                 touch=False, db_path=db_path)["found"]


def set_last_action(entry_id: str, text: str, db_path: Path | None = None, *, actor: str = "",
                    surface: str = "") -> bool:
    """Replace one row's last_action (work done on it, by an owner-side
    writer). False when the row is missing."""
    return patch(entry_id, {"last_action": str(text)}, actor=actor, surface=surface,
                 verb="set_last_action", db_path=db_path,
                 skip={"closed_note": "an owner-side line replaces the last action as it always "
                                      "has; its closing line was never kept here"})["found"]


def entry_ids_for_message(message_id: str, db_path: Path | None = None) -> list[str]:
    """The ids of the rows whose source is this message, newest first."""
    if not message_id:
        return []
    path = db_path or DB_PATH
    conn = guarded_connect(path)
    try:
        rows = conn.execute("SELECT id FROM ledger WHERE source_message_id = ? ORDER BY updated_at DESC",
                            (message_id,)).fetchall()
    finally:
        conn.close()
    return [r[0] for r in rows]


def get_entry(entry_id: str, db_path: Path | None = None) -> dict | None:
    """Get a single entry by ID. For use by preprocessor."""
    path = db_path or DB_PATH
    conn = guarded_connect(path)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM ledger WHERE id = ?", (entry_id,)).fetchone()
    conn.close()
    return _row_to_dict(row) if row else None


def entry_exists(entry_id: str, db_path: Path | None = None) -> bool:
    """Check if an entry exists. For use by preprocessor."""
    path = db_path or DB_PATH
    conn = guarded_connect(path)
    exists = conn.execute("SELECT 1 FROM ledger WHERE id = ?", (entry_id,)).fetchone() is not None
    conn.close()
    return exists


def parked_until(entry: dict, today=None) -> str:
    """The date before which this row must not be raised, or ''.

    A future `follow_up_after` or `snooze_until` parks a row whatever its
    status: the user or the EA set it to say "not before this day". The
    later of the two wins. `today` is a local date (the dates are written
    in the user's own terms); it defaults to the machine's local today."""
    if today is None:
        today = datetime.now().astimezone().date()
    best = ""
    for field in ("follow_up_after", "snooze_until"):
        raw = str(entry.get(field) or "").strip()[:10]
        if len(raw) == 10 and raw > today.isoformat() and raw > best:
            best = raw
    if best and woken_by_mail(entry):
        return ""
    return best


# The owner's Later on a row (a snooze or a follow-up date, from Home, the
# Replies card or a chat turn) records the other side's latest message then
# (`parked` in its metadata: {"at", "inbound"}); a newer message ends it
# before its date, as it ends a hold. Later, Not done and the date share
# the one rule: the row stays away until new mail on its thread or its date.
PARKED = "parked"


def woken_by_mail(entry: dict) -> bool:
    """The other side wrote on the row's thread after the owner put it off
    with a date (PARKED)."""
    rec = (entry or {}).get(PARKED)
    if not isinstance(rec, dict) or not rec.get("at"):
        return False
    now_in, mark = _utc(latest_inbound(entry)), _utc(rec.get("inbound")) or _utc(rec.get("at"))
    return now_in is not None and mark is not None and now_in > mark


# How long a row whose thread ends on the user's own question stays off
# the do-list: after this the briefing raises it again as unanswered.
WAITING_DAYS = 5


def waiting_on_reply(entry: dict, today=None) -> dict:
    """{"since", "asked"} when the row's thread ends on the user's own
    message asking the other side something, sent within WAITING_DAYS;
    else {}. The thread brief (mail_privacy.thread_brief) records it; a
    newer inbound message clears it there. `today` is a local date."""
    brief = entry.get("thread_brief")
    wait = brief.get("waiting_on_reply") if isinstance(brief, dict) else None
    if not isinstance(wait, dict) or not wait.get("since"):
        return {}
    if today is None:
        today = datetime.now().astimezone().date()
    try:
        since = datetime.fromisoformat(str(wait["since"]).replace("Z", "+00:00"))
    except ValueError:
        return {}
    if (today - since.astimezone().date()).days > WAITING_DAYS:
        return {}
    return {"since": wait["since"], "asked": str(wait.get("asked") or "")}


# A remote record's scheduling kinds that make the thread a meeting: the
# date on such a row is the meeting's date, never a submission date.
MEETING_KINDS = frozenset({"request", "proposes-times", "reschedule", "booking-link",
                           "poll", "confirmation"})


def is_meeting_date(entry: dict) -> bool:
    """The row's deadline is a meeting's date: a scheduling row, a row that
    closes on its event, or a row whose thread brief reads the mail as a
    meeting (reminder, invitation, time proposal)."""
    if canonical_type(entry.get("type")) == "scheduling" or closes_on(entry) == "event":
        return True
    brief = entry.get("thread_brief")
    kind = brief.get("scheduling") if isinstance(brief, dict) else ""
    return str(kind or "").strip().lower() in MEETING_KINDS


def acted_since(entry: dict, day) -> str:
    """The local date of the user's own message in the row's thread after
    `day` (a local date), from the thread brief's `last_from_user`; ''
    when there is none."""
    brief = entry.get("thread_brief")
    raw = brief.get("last_from_user") if isinstance(brief, dict) else ""
    if not raw:
        return ""
    try:
        at = datetime.fromisoformat(str(raw).replace("Z", "+00:00")).astimezone().date()
    except ValueError:
        return ""
    return at.isoformat() if at > day else ""


def asks_nothing(entry: dict) -> bool:
    """The row's mail asks nothing of the user: its thread brief (the
    remote model's record of each message) names no ask, in the thread or
    in any message from someone else, and wants no reply, and intake
    noted no ask. A row with no brief (the EA's own rows, a row from
    before the records) is never read this way."""
    brief = entry.get("thread_brief")
    if not isinstance(brief, dict) or not brief.get("messages"):
        return False
    if brief.get("needs_reply") or str(brief.get("ask") or "").strip():
        return False
    if "Ask:" in str(entry.get("notes") or ""):
        return False
    return not any(str(m.get("ask") or "").strip() for m in brief["messages"]
                   if isinstance(m, dict) and not m.get("own"))


def record_asks_nothing(rec: dict | None) -> bool:
    """A single message's record asks nothing of the user and wants no
    reply: its date can only be a chance or an event, never a debt."""
    return isinstance(rec, dict) and bool(rec) and not rec.get("needs_reply") \
        and not str(rec.get("ask") or "").strip()


# An ask that is only a courtesy: the local model is told to invent no
# acknowledgement as the ask, and still writes "Acknowledge receipt of the
# CV" for a message that asks nothing. Such an ask names no second act.
_COURTESY_ASK = re.compile(
    r"\s*(?:(?:send|write|reply with)\s+(?:a|an)\s+(?:brief|short|quick)?\s*"
    r"(?:note\s+|reply\s+|message\s+)?(?:of\s+)?(?:acknowledg\w+|thank\w*)"
    r"|acknowledg\w+|thank\w*)\b", re.I)
_SECOND_ACT = re.compile(
    r"\b(?:and|then|also|,)\s+(?:to\s+)?(?:confirm|answer|address|decide|provide|send|share|"
    r"review|clarify|schedule|propose|let|tell|give|reply|respond|ask|explain|choose|"
    r"approve|sign|submit|complete|update|check|offer|suggest|indicate|state|say)\w*\b|\?",
    re.I)


def record_courtesy_only(rec: dict | None) -> bool:
    """A single message's record owes the user nothing new: it asks
    nothing (record_asks_nothing), or its whole ask is to acknowledge or
    thank. A message
    with work or a decision is never read this way (the date the model
    notes on a courtesy is a meeting's or a mention, no debt); with no
    record nothing is known and the answer is False."""
    if not isinstance(rec, dict) or not rec:
        return False
    if rec.get("state") in ("todo", "decide"):
        return False
    if _mail_completion.non_email_work(rec):
        return False
    ask = str(rec.get("ask") or "").strip()
    if not ask:
        return not rec.get("needs_reply")
    return bool(_COURTESY_ASK.match(ask)) and not _SECOND_ACT.search(ask)


def lapses(entry: dict) -> bool:
    """The row's date ends it: once the date passes there is nothing left
    to do. A row the EA wrote lapses when it is declared to (`closes_on`
    lapse). A dated row intake made from mail lapses while its mail asks
    nothing of the user (asks_nothing): a vote, a contest, a talk, a town
    hall, a call for volunteers. Intake declares it from the first
    message's record; once the thread brief exists the whole thread
    decides, so a later ask in the thread (a nomination to confirm) keeps
    the row. A row declared to close another way never lapses."""
    how = closes_on(entry)
    if (how and how != "lapse") or _cases.is_case_row(entry):
        return False
    if not str(entry.get("id") or "").startswith("deadline-"):
        return how == "lapse"
    brief = entry.get("thread_brief")
    if isinstance(brief, dict) and brief.get("messages"):
        return asks_nothing(entry)
    return how == "lapse"


# ── Rows from chat: how each one ends ───────────────────────────────────
# A row the EA writes from a chat turn or its own work has no mail behind
# it, so no evidence from mail ever joins it. Its date ends it: the date
# it was given (`deadline`), or the one its description names
# (`event_date`, which `add` reads). Once that date passes, the row is
# put to the user to close (close_lapsed, the `date_passed` signal).

# Ids intake makes from mail: a row with one of these has mail behind it.
INTAKE_PREFIXES = DETECTOR_PREFIXES + ("deadline-", "task-", "kept-")


def chat_row(entry: dict) -> bool:
    """A main-EA row with no mail behind it: no conversation, message or
    Gmail thread, and not an id intake makes from mail."""
    if str(entry.get("source") or "").strip():
        return False
    if any(str(entry.get(k) or "").strip()
           for k in ("conversation_id", "source_message_id", "gmail_thread_id")):
        return False
    return not str(entry.get("id") or "").startswith(INTAKE_PREFIXES)


def row_date(entry: dict) -> str:
    """The date that ends the row: its deadline, else the date its
    description names (`event_date`); '' with neither."""
    for key in ("deadline", "event_date"):
        raw = str(entry.get(key) or "").strip()[:10]
        try:
            return date.fromisoformat(raw).isoformat()
        except ValueError:
            continue
    return ""


_MONTHS = {m: i for i, ms in enumerate(
    (("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"), ("may",),
     ("jun", "june"), ("jul", "july"), ("aug", "august"), ("sep", "sept", "september"),
     ("oct", "october"), ("nov", "november"), ("dec", "december")), 1) for m in ms}
_MONTH_RE = "|".join(sorted(_MONTHS, key=len, reverse=True))
_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_DATE_RES = (
    ("iso", re.compile(r"\b(20\d\d)-(\d\d)-(\d\d)\b")),
    ("md", re.compile(rf"\b({_MONTH_RE})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?\b(?:,?\s+(20\d\d))?",
                      re.I)),
    ("dm", re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTH_RE})\b(?:,?\s+(20\d\d))?", re.I)),
    ("num", re.compile(r"(?<![\d/])(\d{1,2})/(\d{1,2})(?:/(\d{4}|\d{2}))?(?![\d/])")),
    ("wd", re.compile(r"\b(" + "|".join(_WEEKDAYS) + r")\b", re.I)),
)
# Words just before a date that make it the row's own date: due by it.
_DATE_CUE = re.compile(r"\b(?:by|due|before|until|on|for|deadline)\W{0,3}(?:\w+,?\s+)?$", re.I)


def _next_day_of(month: int, day: int, today: date) -> date | None:
    """The month and day on or after today, within the coming year. A day
    that passed lately names past mail or a past meeting: None."""
    try:
        d = date(today.year, month, day)
    except ValueError:
        return None
    if d >= today:
        return d
    if (today - d).days > 180:
        try:
            return date(today.year + 1, month, day)
        except ValueError:
            return None
    return None


def _text_dates(text: str, today: date):
    """(date, start, words) for each date `text` names on or after today."""
    for kind, rx in _DATE_RES:
        for m in rx.finditer(text or ""):
            g = m.groups()
            try:
                if kind == "iso":
                    d = date(int(g[0]), int(g[1]), int(g[2]))
                elif kind in ("md", "dm"):
                    mon, day = (g[0], g[1]) if kind == "md" else (g[1], g[0])
                    month = _MONTHS[mon.lower()]
                    d = (date(int(g[2]), month, int(day)) if g[2]
                         else _next_day_of(month, int(day), today))
                elif kind == "num":
                    month, day = int(g[0]), int(g[1])
                    if not (1 <= month <= 12 and 1 <= day <= 31):
                        continue
                    year = int(g[2]) + (2000 if len(g[2] or "") == 2 else 0) if g[2] else 0
                    d = date(year, month, day) if year else _next_day_of(month, day, today)
                else:
                    want = _WEEKDAYS.index(g[0].lower())
                    d = today + timedelta(days=(want - today.weekday()) % 7)
            except (ValueError, KeyError):
                continue
            if d and d >= today:
                yield d, m.start(), m.group(0).strip(), kind == "num" and not g[2]


def date_in_text(text: str, today: date) -> tuple[str, str]:
    """(YYYY-MM-DD, the words it came from) for the date `text` names, or
    ("", ""). Only a date on or after `today` counts. A weekday is
    its next day from `today`, today included; "11/19" counts only after
    "by", "due" and the like ("2/3 of the budget" is no date). Of several
    dates, the first one after "by", "due", "before", "until", "on" or
    "for" wins, else the earliest."""
    best = None
    for d, at, words, needs_cue in _text_dates(text, today):
        cue = bool(_DATE_CUE.search(text[max(0, at - 24):at]))
        if needs_cue and not cue:
            continue
        key = (not cue, d, at)
        if best is None or key < best[0]:
            best = (key, d, words)
    return (best[1].isoformat(), best[2]) if best else ("", "")


# A row whose own words say someone else owes the work: its subject is
# another party doing it ("collaborators finish the edits"), or it waits
# ("Waiting on ...", "Await ..."). A label ("Project name: ") may lead.
_OTHERS = (r"(?:the\s+|all\s+|our\s+|my\s+)?(?:collaborators?|co-?authors?|co-?pis?|reviewers?|"
           r"referees?|students?|partners?|team\s+members?|they|others|committee|sponsors?|"
           r"vendors?|contractors?|installers?|department|office|utility|agency)")
_THEIR_VERBS = (r"(?:finish|send|submit|return|deliver|complete|review|repl(?:y|ies|ied)|"
                r"respond|provide|sign|approve|confirm|decide|share|fill|upload|finali[sz]e|"
                r"edit|write|draft|prepare)")
_WAITS_ON_OTHERS = re.compile(
    rf"^\s*(?:[^:]{{1,60}}:\s*)?(?:{_OTHERS}\s+(?:to\s+|will\s+|must\s+|should\s+|need\s+to\s+)?"
    rf"{_THEIR_VERBS}\w*\b|(?:waiting|wait)\s+(?:on|for)\b|await\w*\b)", re.I)
# The types a row of the user's own dated work takes. One whose words say
# someone else does the work is a `waiting` row.
OWN_WORK_TYPES = frozenset({"task", "deadline"})


def reads_as_waiting(text: str) -> bool:
    """The row's description says someone else owes the work."""
    return bool(_WAITS_ON_OTHERS.search(text or ""))


def waits_on_others(entry: dict) -> bool:
    """Someone else owes this row's work: its type is `waiting`, or it is
    a task or deadline row whose own description says others do it."""
    if is_waiting(entry):
        return True
    return (canonical_type(entry.get("type")) in OWN_WORK_TYPES
            and not str(entry.get("source") or "").startswith("plugin:")
            and reads_as_waiting(str(entry.get("description") or "")))


def waiting_off_list(entry: dict, today=None) -> bool:
    """A row that waits on others and asks nothing of the user today: its
    date has not passed, and its thread does not ask him anything. It
    stays off the do-list, the decisions and the hand-offs, and no action
    is made up for it."""
    if not waits_on_others(entry):
        return False
    if today is None:
        today = datetime.now().astimezone().date()
    due = row_date(entry)
    if due and due < today.isoformat():
        return False
    brief = entry.get("thread_brief")
    return not (isinstance(brief, dict) and brief.get("needs_reply"))


def local_today() -> date:
    """Today on the user's clock (user_tz), else the machine's."""
    try:
        try:
            import user_tz as _user_tz
        except ModuleNotFoundError:  # imported as preprocessor.<mod>
            from preprocessor import user_tz as _user_tz
        return datetime.now(_user_tz.zone()).date()
    except Exception:
        return datetime.now().astimezone().date()


def _local_date_of(stamp) -> str:
    """The user's local date (YYYY-MM-DD) of a stored stamp (user_tz.local_day):
    the day he made a decision on his own clock, never the UTC date."""
    try:
        try:
            import user_tz as _user_tz
        except ModuleNotFoundError:  # imported as preprocessor.<mod>
            from preprocessor import user_tz as _user_tz
        return _user_tz.local_day(stamp)
    except Exception:
        return str(stamp or "")[:10]


def _local_day(at: datetime) -> date:
    """The user's local date (user_tz, else the machine's) of an aware time."""
    try:
        try:
            import user_tz as _user_tz
        except ModuleNotFoundError:  # imported as preprocessor.<mod>
            from preprocessor import user_tz as _user_tz
        return at.astimezone(_user_tz.zone()).date()
    except Exception:
        return at.astimezone().date()


# ── The owner's "not now": a held row ───────────────────────────────────
# Not done on a "Looks done" item, or on a row Tacitus closed, means "still
# open, not now". The row stays open (closure signals still reach it) and
# carries a hold (`hold` in its metadata: {"at", "day" (the user's local
# date then), "inbound", "by"}, and "ended" once the owner works on it).
# While the hold stands the row is
# left out of Home's list, the briefing's lists, the reply queue and the
# "Looks done" lines; Home folds it into "Open, not now". It ends on its own
# at read time (is_held), and for good when a status is set on the row
# (update --status, a snooze, a follow-up) or the owner works on it
# (`unhold`). Only an owner process holds a row: the owner's own tap.

HOLD = "hold"
# A held row comes back when its date comes this many days away (or
# passes) after the hold began; a date already that near when the owner held
# it never brings it back.
HOLD_DUE_DAYS = 2
# A held row comes back this many days after the hold began, whatever else
# happened: the next week's look.
HOLD_WEEK_DAYS = 7


def _utc(value) -> datetime | None:
    """A timestamp as an aware UTC datetime (a naive one is UTC), or None."""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def latest_inbound(entry: dict) -> str:
    """When the other side last wrote on the row's thread, as the thread
    brief records it (its newest message not the user's own, else its
    `last_inbound`), else when the row's kept mail came (`kept_received`);
    '' with none. A row with no mail behind it has none."""
    brief = entry.get("thread_brief") if isinstance(entry.get("thread_brief"), dict) else {}
    times = [m.get("received") for m in brief.get("messages") or [] if isinstance(m, dict) and not m.get("own")]
    times += [brief.get("last_inbound"), entry.get("kept_received")]
    got = [(t, _utc(t)) for t in times if _utc(t) is not None]
    return str(max(got, key=lambda x: x[1])[0]) if got else ""


def hold_of(entry: dict) -> dict:
    """The row's hold record, or {}."""
    rec = (entry or {}).get(HOLD)
    return rec if isinstance(rec, dict) and rec.get("at") else {}


def hold_due(entry: dict) -> date | None:
    """The date that brings a held row back: its own (row_date), else the
    one its thread names; None with neither."""
    raw = row_date(entry)
    if not raw:
        brief = entry.get("thread_brief") if isinstance(entry.get("thread_brief"), dict) else {}
        raw = str(brief.get("deadline") or "")[:10]
    try:
        return date.fromisoformat(raw) if raw else None
    except ValueError:
        return None


def hold_day(rec: dict) -> date | None:
    """The user's local date the hold began: the `day` it records, else the
    local date of its `at`; None with neither."""
    try:
        return date.fromisoformat(str(rec.get("day") or "")[:10])
    except ValueError:
        at = _utc(rec.get("at"))
        return _local_day(at) if at is not None else None


def hold_date_counts(entry: dict) -> bool:
    """The row's date can bring its hold back: it has one, and it was more
    than HOLD_DUE_DAYS days after the day the hold began. A date already
    that near (or past) then was known to the owner when he held the row,
    so it never ends the hold; a date moved later to one that was not near
    then does."""
    due, began = hold_due(entry), hold_day(hold_of(entry))
    return due is not None and began is not None and due > began + timedelta(days=HOLD_DUE_DAYS)


def hold_released(entry: dict, today=None) -> str:
    """Why the row's hold no longer stands, or '' while it holds (or the
    row has none): `worked` (the owner worked on it), `closed`,
    `looks_done` (a new close proposal), `mail` (the other side wrote
    after the hold began), `due` (its date came HOLD_DUE_DAYS days away,
    or passed, after the hold began: hold_date_counts), `week` (HOLD_WEEK_DAYS
    days passed since the day the hold began)."""
    rec = hold_of(entry)
    if not rec:
        return ""
    if rec.get("ended"):
        return "worked"
    if str(entry.get("status") or "open") not in OPEN_STATUSES:
        return "closed"
    if isinstance(entry.get("close_proposal"), dict):
        return "looks_done"
    now_in, mark = _utc(latest_inbound(entry)), _utc(rec.get("inbound")) or _utc(rec.get("at"))
    if now_in is not None and mark is not None and now_in > mark:
        return "mail"
    due = hold_due(entry)
    if today is None:
        today = local_today()
    if hold_date_counts(entry) and due <= today + timedelta(days=HOLD_DUE_DAYS):
        return "due"
    began = hold_day(rec)
    if began is not None and today >= began + timedelta(days=HOLD_WEEK_DAYS):
        return "week"
    return ""


def is_held(entry: dict, today=None) -> bool:
    """The owner holds this open row ("Not done": still open, not now). It
    is held until a new message from the other side comes in on its thread
    after the hold began, its date comes HOLD_DUE_DAYS days away (or passes)
    after the hold began (a date already that near when he held it does not
    count: hold_date_counts), a week passes (HOLD_WEEK_DAYS), it looks done
    again (a new close proposal), or the owner works on it.
    Pure: Home and the briefing both ask it, so the two never disagree.
    `today` is the user's local date (local_today by default)."""
    return bool(hold_of(entry)) and not hold_released(entry, today)


def put_off(entry: dict, today=None) -> str:
    """How the owner put this open row off, or '': `not_done` (held:
    is_held), `later` (a snooze or follow-up date ahead: parked_until).
    Each ends on new mail on its thread or its date, a hold also after a
    week (hold_released)."""
    if is_held(entry, today):
        return "not_done"
    if parked_until(entry, today):
        return "later"
    return ""


def group_put_off(entry: dict, rows_by_id: dict | None, today=None) -> str:
    """put_off of the row, else of the item it is a part of (`parent_id`):
    a part stays away while its item does and comes back with it, so a
    group shares one date."""
    own = put_off(entry, today)
    if own:
        return own
    lead = (rows_by_id or {}).get(str(entry.get("parent_id") or "")) if entry.get("parent_id") else None
    return put_off(lead, today) if isinstance(lead, dict) else ""


def without_held(rows: list[dict], today=None) -> list[dict]:
    """`rows` less the ones the owner holds (is_held)."""
    return [o for o in rows or [] if not is_held(o, today)]


def shown_kept(entries: list[dict], rows: list[dict] | None = None) -> list[dict]:
    """What a verb prints (`get`, `list`, `search`, `dump`, the row
    `update` and `close` answer with, a part's title, the next dates of
    `stats`, and the entries `reply-queue`, `claims`, `proposals` and
    `promoted` give about rows, matched by `id` to their full `rows`), as
    the run that asked may read it (item_context.entry_view, the chat-reads rule): in a resident
    process an entry about a row kept below Summary reads at the level the
    rule gives this run, so a lane on its own gets its fixed line, dates
    and ids (or its facts) and a chat turn the owner started gets it as it
    is. An owner process (code) prints every entry as it is. The database
    is the resident's own file: this governs what these verbs print, not
    what a process that opens the file can read."""
    if _is_owner():
        return entries
    rows = entries if rows is None else rows
    import keep_gate
    found = {str(r.get("id")): keep_gate.label_level(r) for r in rows if isinstance(r, dict) and r.get("id")}
    if not any(lv in ("local", "facts") for lv in found.values()):
        return entries
    try:
        ic = _item_context()
        levels = ic.reader_levels()["levels"]
        view = ic.entry_view
    except Exception:
        levels = {}

        def view(e, lv, read):
            return {"id": e.get("id"), "status": e.get("status"), "kept_level": "Kept on your machine"}
    out = []
    for e in entries:
        lv = found.get(str(e.get("id"))) if isinstance(e, dict) else None
        out.append(view(e, lv, levels.get(lv, lv)) if lv in ("local", "facts") else e)
    return out


def _claim_rows(db, entries: list[dict]) -> list[dict]:
    """The full rows the claims name, for shown_kept."""
    ids = sorted({str(e.get("id")) for e in entries if e.get("id")})
    if not ids:
        return []
    q = ",".join("?" * len(ids))
    return [_row_to_dict(r) for r in db.execute(f"SELECT * FROM ledger WHERE id IN ({q})", ids)]


def shown_hold(entry: dict, today=None) -> dict:
    """A row as `get`, `list` and `search` print it: `held` true (with
    `held_since`) while the owner holds it, and no hold record otherwise.
    A model lane never briefs a held row (docs/ea/briefing-data.md)."""
    rec = hold_of(entry)
    entry.pop(HOLD, None)
    if rec and is_held({**entry, HOLD: rec}, today):
        entry["held"] = True
        entry["held_since"] = str(rec.get("at") or "")
    return entry


# A file the EA made for a row, named in the last action it records for
# it (CLAUDE.md rule 8a: "<date>: <what and where>").
_DELIVERED_RE = re.compile(r"(?:~|/home/[\w.-]+)/\.ea/(?:docs|letters)/[^\s'\"<>|]+?"
                           r"\.(?:pdf|docx?|pptx?|xlsx|csv|md|tex|html?|zip)\b", re.I)


def delivered_file(text: str) -> str:
    """The path of the document a last action says the EA made, or ''."""
    m = _DELIVERED_RE.search(text or "")
    return m.group(0) if m else ""


def date_spent(entry: dict, today=None) -> str:
    """Why the row's past deadline is not overdue work, or '' when it is
    (or the date has not passed). A meeting's date passes when the meeting
    happens; a date the user has written in the thread since is history
    (the reminder was taken up). OVERDUE names only a date the user still
    owes something by."""
    raw = str(entry.get("deadline") or "").strip()[:10]
    if len(raw) != 10:
        return ""
    try:
        due = date.fromisoformat(raw)
    except ValueError:
        return ""
    if today is None:
        today = datetime.now().astimezone().date()
    if due >= today:
        return ""
    if is_meeting_date(entry):
        return f"the meeting was {due:%b} {due.day}"
    if lapses(entry):
        return "nothing was asked of you"
    acted = "" if (_mail_completion.non_email_work(entry)
                   or _cases.is_case_row(entry)) else acted_since(entry, due)
    if acted:
        at = date.fromisoformat(acted)
        return f"you wrote {at:%b} {at.day}"
    return ""


def unanswered_since(entry: dict, today=None) -> str:
    """The local date of the user's own question that has waited past
    WAITING_DAYS with no answer in the thread, or ''."""
    brief = entry.get("thread_brief")
    wait = brief.get("waiting_on_reply") if isinstance(brief, dict) else None
    if not isinstance(wait, dict) or not wait.get("since") or waiting_on_reply(entry, today):
        return ""
    try:
        since = datetime.fromisoformat(str(wait["since"]).replace("Z", "+00:00"))
    except ValueError:
        return ""
    return since.astimezone().date().isoformat()


# The reply ladder: what a thread that owes the user's reply gets as it
# ages, in whole local days since the other side's last message. The one
# copy: Home, the bot's Replies card and the briefing read it through
# reply_ladder(), where the `reply.ladder` setting (preferences.py) can
# replace these defaults.
REPLY_DRAFT_DAYS = 1    # a reply is drafted ahead, ready for Send
REPLY_NAME_DAYS = 3     # the briefing's reply-queue line names it
REPLY_ASK_DAYS = 5      # it ranks with today's work
REPLY_LADDER = {"draft": REPLY_DRAFT_DAYS, "name": REPLY_NAME_DAYS, "ask": REPLY_ASK_DAYS}
REPLY_BACKLOG_CAP = 40


def reply_ladder() -> dict:
    """{"draft", "name", "ask"}: the days at which a reply is drafted,
    named and ranked, as the `reply.ladder` setting has them, else
    REPLY_LADDER."""
    try:
        try:
            import preferences as _prefs
        except ModuleNotFoundError:  # imported as preprocessor.<mod>
            from preprocessor import preferences as _prefs
        got = _prefs.setting("reply.ladder", REPLY_LADDER).value
    except Exception:
        return dict(REPLY_LADDER)
    return dict(got) if isinstance(got, dict) and set(got) == set(REPLY_LADDER) else dict(REPLY_LADDER)


def _thread(entry: dict) -> dict:
    brief = entry.get("thread_brief")
    return brief if isinstance(brief, dict) and brief.get("messages") else {}


def reply_owed(entry: dict) -> bool:
    """The other side's last message wants the user's reply and he has
    not written since. The thread brief decides; a row without one (an
    install with no mail records) owes a reply when its type says so and
    it came from a message."""
    if (is_waiting(entry) or _mail_completion.non_email_work(entry)
            or _cases.is_case_row(entry)):
        # A work case (a letter, a review, a form, a report) is work with
        # dates: the delivery, not an email reply (cases.py). Its one
        # decision is a question with buttons.
        return False
    brief = _thread(entry)
    if brief:
        return bool(brief.get("needs_reply")) and not brief.get("user_replied_after_latest")
    return canonical_type(entry.get("type")) == "response_needed" and bool(entry.get("source_message_id"))


def reply_target(entry: dict) -> dict:
    """{"message_id", "from", "since"}: the message a reply answers (the
    other side's latest), its sender and when it came. The row's own
    source message when the thread brief names none."""
    brief = _thread(entry)
    last = max((m for m in brief.get("messages") or []
                if isinstance(m, dict) and not m.get("own") and m.get("id")),
               key=lambda m: str(m.get("received") or ""), default=None)
    if last:
        return {"message_id": last["id"], "from": str(last.get("from") or entry.get("from_email") or ""),
                "since": str(last.get("received") or brief.get("last_inbound") or "")}
    return {"message_id": str(entry.get("source_message_id") or ""),
            "from": str(entry.get("from_email") or ""),
            "since": str(brief.get("last_inbound") or entry.get("kept_received")
                         or entry.get("date_identified") or "")}


def reply_age(entry: dict, today=None, zone=None) -> int | None:
    """Whole days the reply has been owed: from the local day the other
    side's last message came to `today` (a local date). None when the
    row carries no usable time."""
    try:
        since = datetime.fromisoformat(reply_target(entry)["since"].replace("Z", "+00:00"))
    except ValueError:
        return None
    if since.tzinfo is None:
        since = since.replace(tzinfo=timezone.utc)
    if today is None:
        today = datetime.now(zone).date() if zone else datetime.now().astimezone().date()
    return max((today - since.astimezone(zone).date()).days, 0)


def reply_rung(age: int | None, ladder: dict | None = None) -> str:
    """'' | draft | name | ask: the ladder step a reply of this age is on."""
    rungs = ladder or reply_ladder()
    if age is None or age < rungs["draft"]:
        return ""
    return "ask" if age >= rungs["ask"] else "name" if age >= rungs["name"] else "draft"


# The owner's later mail to a reply row's people in another conversation:
# the row may be answered there. One person often writes about one matter
# on two chains, and the owner answers on one of them. The closure scrubber
# works it out on each run from the Sent Items it reads already and keeps
# it on the row (`elsewhere`). It is code's fact, never a close: whether
# that mail answered the row is a reading of both chains (the nightly
# reconcile), so every place that shows the row says the fact, scheduled
# lanes do not draft the row blind (draft_gate) and a drafting turn reads
# those conversations first (item_context.block).
ELSEWHERE = "elsewhere"
ELSEWHERE_CONVS = 3


def _addr(value) -> str:
    if isinstance(value, dict):
        value = (value.get("emailAddress") or {}).get("address") if "emailAddress" in value \
            else value.get("address")
    return str(value or "").strip().lower()


def reply_people(entry: dict) -> set[str]:
    """The addresses of the people a reply row answers: its sender and
    everyone who wrote in its thread (the thread record's senders)."""
    out = {_addr(entry.get("from_email"))}
    for m in _thread(entry).get("messages") or []:
        if isinstance(m, dict) and not m.get("own"):
            out.add(_addr(m.get("from")))
    return {a for a in out if "@" in a}


def _iso_time(value) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def row_thread_id(entry: dict) -> str:
    """The row's thread: its `conversation_id`, else its
    `gmail_thread_id`, else ''."""
    return str(entry.get("conversation_id") or entry.get("gmail_thread_id") or "").strip()


def wrote_elsewhere(entry: dict, sent, owner=()) -> dict | None:
    """The owner's messages in `sent` (one shape for both mailboxes,
    Graph's fields: conversationId, sentDateTime, toRecipients,
    ccRecipients, bccRecipients; a Gmail message carries its thread id as
    conversationId) that went to one of the row's people (reply_people)
    after the message the reply answers (reply_target), in a thread other
    than the row's own (row_thread_id): {"asof" (that message's time),
    "first", "at" (the newest), "count", "conversation_ids" (newest
    first, ELSEWHERE_CONVS at most), "last" (each of those
    conversations: his newest message there)}. None when the row owes no
    reply, has no thread or no such message went. The caller gives the
    sent mail of the row's own mailbox."""
    conv = row_thread_id(entry)
    if not conv or not reply_owed(entry):
        return None
    since = reply_target(entry)["since"]
    after = _iso_time(since)
    people = reply_people(entry) - {_addr(a) for a in owner or ()}
    if after is None or not people:
        return None
    hits = []
    for m in sent or ():
        if not isinstance(m, dict) or m.get("isDraft"):
            continue
        other = str(m.get("conversationId") or "")
        at = _iso_time(m.get("sentDateTime") or m.get("receivedDateTime"))
        if not other or other == conv or at is None or at <= after:
            continue
        to = {_addr(r) for f in ("toRecipients", "ccRecipients", "bccRecipients")
              for r in m.get(f) or [] if isinstance(r, dict)}
        if to & people:
            hits.append((at, other))
    if not hits:
        return None
    hits.sort(reverse=True)
    convs = list(dict.fromkeys(c for _at, c in hits))[:ELSEWHERE_CONVS]

    def z(dt):
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    last = {c: z(next(at for at, c2 in hits if c2 == c)) for c in convs}
    return {"asof": since, "first": z(hits[-1][0]), "at": z(hits[0][0]), "count": len(hits),
            "conversation_ids": convs, "last": last}


def elsewhere(entry: dict) -> dict | None:
    """The row's `elsewhere` record while it still holds: about the message
    the reply answers now (a newer one from them clears it) on a row that
    still owes a reply; else None."""
    rec = entry.get(ELSEWHERE) if isinstance(entry, dict) else None
    if not isinstance(rec, dict) or not rec.get("conversation_ids") or not reply_owed(entry):
        return None
    return rec if str(rec.get("asof") or "") == reply_target(entry)["since"] else None


def elsewhere_note(rec: dict | None, zone=None) -> str:
    """'you wrote to them on Dec 11, in another thread' (the newest of his
    messages, on his clock), or '' with no record."""
    when = _iso_time((rec or {}).get("at"))
    if when is None:
        return ""
    day = when.astimezone(zone) if zone else when.astimezone()
    n = len((rec or {}).get("conversation_ids") or [])
    where = "in another thread" if n <= 1 else f"in {n} other threads"
    return f"you wrote to them on {day:%b} {day.day}, {where}"


# The Scheduling channel's mark on a row of a thread it holds: {"channel",
# "thread", "at"}, and "ended" once that thread is done. The bot sets it
# (ea-chat-bot.py, _sched_mark_held) on the open scheduling rows of each
# mail conversation it opened a thread for.
SCHED_THREAD = "sched_thread"


def sched_held(rows: list[dict]) -> set[str]:
    """The conversations the Scheduling channel holds: a row on it that is
    not closed carries the channel's mark, and its thread has not ended.
    While it holds one, no reply list names the thread (reply_backlog);
    once its rows close or its thread ends, a reply still owed comes back."""
    out = set()
    for o in rows or []:
        mark = o.get(SCHED_THREAD)
        if (o.get("status", "open") not in ("completed", "closed") and isinstance(mark, dict)
                and mark.get("thread") and not mark.get("ended") and o.get("conversation_id")):
            out.add(str(o["conversation_id"]))
    return out


def _move_fresh(entry: dict, brief: dict) -> bool:
    move = entry.get("move")
    return isinstance(move, dict) and bool(move.get("verdict")) \
        and str(move.get("asof") or "") >= str(brief.get("latest") or "")


def reply_backlog(rows: list[dict], today=None, *, draft_convs=(), zone=None,
                  cap: int = REPLY_BACKLOG_CAP, min_days: int | None = None) -> list[dict]:
    """The open rows that have owed a reply for `min_days` or more (the
    ladder's first step, reply_ladder()["draft"], unless a caller wants
    the replies that came today too: 0), one per thread, oldest first, `cap`
    at most; `total` on each entry counts them all. A reply younger than
    the ladder's first step has no `rung`.

    Pure. A row is out while it is parked, snoozed, in follow-up, waiting
    on the other side or proposed for closing, while it is merged into
    another open row (`merged_into`, when the caller marks it), while the owner holds it
    (is_held) or the item it is a part of (group_put_off), and while the
    Scheduling channel holds its thread
    (sched_held). `draft_convs` are the conversations with a draft in
    the Drafts folder: `has_draft` says a
    reply is already staged (None when the folder could not be read and
    `draft_convs` is None). `queued` is the row's `reply_queue` record
    when it is about this same message (a draft made or a decision asked
    by an earlier run), so no run does that work twice; a newer message
    from the other side clears it. `kept` marks a thread whose text stays
    on the machine or at facts: there is nothing to write a reply from.
    Each entry carries what a writer needs, since most of these rows are
    cut from the briefing's slice, and everyone who asked on the row, for
    the keep check (keep_gate.people)."""
    import keep_gate
    if today is None:
        today = datetime.now(zone).date() if zone else datetime.now().astimezone().date()
    ladder = reply_ladder()
    if min_days is None:
        min_days = ladder["draft"]
    drafts = None if draft_convs is None else {c for c in draft_convs if c}
    held = sched_held(rows)
    by_id = {str(o.get("id")): o for o in rows or [] if isinstance(o, dict) and o.get("id")}
    out, threads = [], set()
    # The row a reply closes stands for its thread when two rows share one.
    for o in sorted(rows or [], key=lambda o: not closes_on_reply(o)):
        if o.get("status", "open") != "open" or o.get("source") or not reply_owed(o):
            continue
        if group_put_off(o, by_id, today) or isinstance(o.get("close_proposal"), dict) \
                or waiting_on_reply(o, today) or o.get("merged_into"):
            continue
        age = reply_age(o, today, zone)
        if age is None or age < max(min_days, 0):
            continue
        brief, target = _thread(o), reply_target(o)
        conv = str(o.get("conversation_id") or brief.get("conversation_id") or "")
        if conv and (conv in threads or conv in held):
            continue
        threads.add(conv)
        queued = o.get("reply_queue") if isinstance(o.get("reply_queue"), dict) else {}
        if queued.get("inbound") != target["since"]:
            queued = {}
        kept = kept_thread(o, brief)
        thread =[{"own": bool(m.get("own")), "received": str(m.get("received") or "")[:10],
                   "gist": str(m.get("gist") or "")[:300],
                   **({"state": str(m["state"])} if m.get("state") else {})}
                  for m in (brief.get("messages") or [])[-3:] if isinstance(m, dict)]
        same_sender = target["from"].lower() == str(o.get("from_email") or "").lower()
        out.append({
            "id": o.get("id") or "", "description": o.get("description") or "",
            "type": o.get("type") or "", "conversation_id": conv,
            "message_id": target["message_id"], "from": target["from"],
            "from_name": (o.get("from_name") or "") if same_sender else "",
            "since": target["since"], "age_days": age, "rung": reply_rung(age, ladder),
            "subject": brief.get("subject") or "", "ask": brief.get("ask") or "",
            "state": brief.get("state") or "", "scheduling": brief.get("scheduling") or "none",
            "people": list(brief.get("people") or [])[:6], "thread": thread,
            "notes": str(o.get("notes") or "")[:300],
            "last_action": str(o.get("last_action") or "")[:200],
            "has_draft": None if drafts is None else bool(conv) and conv in drafts,
            "queued": queued, "kept": kept,
            # The owner wrote to these people in another thread since
            # (elsewhere): the reply may be done there.
            **({"elsewhere": {k: elsewhere(o)[k] for k in ("at", "count", "conversation_ids")}}
               if elsewhere(o) else {}),
            # The local model's reading of whose move it is (whose_move.py),
            # when the row has one of the thread as it stands.
            **({"move": {k: str(o["move"].get(k) or "") for k in
                         ("verdict", "owner_last_act", "since_then")}}
               if _move_fresh(o, brief) else {}),
            # What the owner already decided on this thread (owner_decisions),
            # when a caller read it (with_owner_decisions): a reply that goes
            # against it is never drafted (draft_gate).
            **({"owner_said": o["owner_said"]} if o.get("owner_said") else {}),
            **keep_gate.people(o, sender=target["from"]), "from": target["from"]})
    out.sort(key=lambda e: (-e["age_days"], e["id"]))
    for e in out:
        e["total"] = len(out)
    return out[:cap]


# ── the records behind items: the ledger's read function ──────────────
# What a reader of items needs from the ledger in one read: the rows by id,
# every row on the threads named, the transitions of all of them and the
# other rows whose events name an item. The pre-send review, the deeper
# briefing and item_context read through it; `as_of` reads the ledger as
# it stood then, for a replay.

RECORDS_NAMING_MAX = 3
RECORDS_CHUNK = 400


def row_as_of(row: dict, as_of: str) -> dict:
    """The row as it stood at `as_of`: a close or a snooze written after
    it is not yet there (a replay of an earlier run; in a live run
    `as_of` is now and nothing changes). A row whose text changed after
    `as_of` carries `_newer`: a caller holding its own copy of the row
    from then reads that copy."""
    if not as_of:
        return row
    out = dict(row)
    if (out.get("closed_at") or "") > as_of:
        out.update(status="open", closed_at=None)
    if (out.get("updated_at") or "") > as_of:
        out["_newer"] = True
        if out.get("status") == "snoozed":
            out["status"] = "open"
    return out


def _records_dict_row(cursor, row) -> dict:
    out = {d[0]: row[i] for i, d in enumerate(cursor.description)}
    if out.get("type") == ITEM and "metadata" in out:
        out["type"] = shown_type(out)   # phase A: the type a promoted row had
    return out


def _records_chunks(seq):
    seq = list(seq)
    for i in range(0, len(seq), RECORDS_CHUNK):
        yield seq[i:i + RECORDS_CHUNK]


def records(ids, convs, *, conn=None, as_of: str = "", naming: bool = True,
            naming_max: int = RECORDS_NAMING_MAX) -> dict:
    """The records behind items, read-only: {"rows": {id: row}, "events":
    {id: [event]}, "by_conv": {conv: [row]}, "naming": {id: [event of
    another row that names it]}}. Rows are the table's own columns
    (`metadata` the stored text), each as of `as_of` (row_as_of); a row
    on a thread is there when it was made by then, events only when they
    were written by then. Events are the transitions
    (closure.HISTORY_KINDS), oldest first; `naming` is read only with
    `naming`, newest first, `naming_max` an item. Opens the ledger
    read-only when no `conn` is given."""
    ids = sorted({i for i in ids if i})
    convs = sorted({c for c in convs if c})
    own = conn is None
    conn = conn or guarded_connect(DB_PATH, read_only=True)
    factory, conn.row_factory = conn.row_factory, _records_dict_row
    cut = as_of or "9999"
    try:
        rows: dict[str, dict] = {}
        by_conv: dict[str, list[dict]] = {}
        for chunk in _records_chunks(ids):
            q = ",".join("?" * len(chunk))
            for r in conn.execute(f"SELECT * FROM ledger WHERE id IN ({q})", chunk):
                rows[r["id"]] = row_as_of(r, as_of)
        for chunk in _records_chunks(convs):
            q = ",".join("?" * len(chunk))
            for r in conn.execute(f"SELECT * FROM ledger WHERE conversation_id IN ({q}) "
                                  f"ORDER BY created_at", chunk):
                if (r.get("created_at") or "") <= cut:
                    by_conv.setdefault(r["conversation_id"], []).append(row_as_of(r, as_of))
        every = sorted(set(ids) | {r["id"] for rs in by_conv.values() for r in rs})
        events: dict[str, list[dict]] = {}
        named: dict[str, list[dict]] = {}
        try:
            # The row's history is its transitions (closure.HISTORY_KINDS):
            # the field changes every write records stay out of it.
            import closure
            kinds = list(closure.HISTORY_KINDS)
            ks = ",".join("?" * len(kinds))
            for chunk in _records_chunks(every):
                q = ",".join("?" * len(chunk))
                for e in conn.execute(f"SELECT * FROM ledger_events WHERE entry_id IN ({q}) "
                                      f"AND ts <= ? AND kind IN ({ks}) ORDER BY seq", [*chunk, cut, *kinds]):
                    events.setdefault(e["entry_id"], []).append(e)
            for i in ids if naming else ():
                for e in conn.execute(f"SELECT * FROM ledger_events WHERE entry_id != ? AND ts <= ? "
                                      f"AND kind IN ({ks}) AND (note LIKE ? OR evidence LIKE ?) "
                                      f"ORDER BY seq DESC LIMIT ?",
                                      (i, cut, *kinds, f"%{i}%", f"%{i}%", naming_max)):
                    named.setdefault(i, []).append(e)
        except Exception:   # a ledger from before the events table
            named = {}
        return {"rows": rows, "events": events, "by_conv": by_conv, "naming": named}
    finally:
        conn.row_factory = factory
        if own:
            conn.close()


# ── the owner's word on a thread ──────────────────────────────────────
# A row the owner closed in his own words, or by his click, is his
# decision on that thread. Every lane reads it through the one definition,
# item_context.owner_word (attach_words, word_line). owner_decisions()
# below is the older read, kept only for the copy a new row still gets
# (carry_owner_decisions) until the copies stop; no lane reads the copy.

# The close signals that carry the owner's own word: what he said in chat,
# his click (Handled, No reply needed), a standing rule he wrote.
OWNER_SIGNALS = ("user_stated", "user_handled", "user_rule")
OWNER_SAID_MAX = 3
OWNER_SAID_CHARS = 160
# His words that mean no reply goes out: "no response", "don't reply",
# "not joining", "decline", "not needed". The Replies card's No reply
# needed note matches too.
NO_REPLY_RE = re.compile(
    r"\bno (?:reply|replies|response|answer|email|mail)\b|"
    r"\b(?:don'?t|do not|never|won'?t|will not|not) (?:reply|respond|answer|send|write)\b|"
    r"\bnot (?:joining|join|attending|attend|participating|participate|going|interested|"
    r"taking part|serving|needed|doing (?:it|this))\b|"
    r"\b(?:will not|won'?t|can'?t|cannot) (?:join|attend|participate|take part|serve|make it|go)\b|"
    r"\bdeclin\w*|\bturn(?:ed|ing)? (?:it|this|them) down\b|\bpass(?:ing)? on (?:it|this)\b|"
    r"\b(?:just )?file (?:it|this)(?: away)?\b|\bignore (?:it|this|them)\b",
    re.I)


def says_no_reply(text: str) -> bool:
    """Whether the owner's words say no reply goes out on the thread."""
    return bool(NO_REPLY_RE.search(str(text or "")))


# A line typed where a reply's words go (a reply card's answer line, Home's
# Tell Tacitus what to say) that says only "no reply is needed": the whole
# line, in one of these fixed forms, so it runs No reply needed and starts
# no draft. Never part of a longer line ("no reply needed until Friday,
# then say yes"), never a bare "no" or "not needed" (an answer to the
# mail's own question), never a question ("No reply needed?").
_NO_REPLY_NOUNS = ("reply", "response", "email", "answer")
_NO_REPLY_VERBS = ("reply", "respond", "answer", "email")
NO_REPLY_LINES = frozenset(
    [f"no {n} {w}" for n in _NO_REPLY_NOUNS
     for w in ("needed", "necessary", "required", "is needed", "is necessary", "is required")]
    + ["no reply", "no response", "no reply please", "no response please"]
    + [f"no need to {v}" for v in _NO_REPLY_VERBS]
    + [f"no need for a {n}" for n in ("reply", "response")]
    + [f"{d} {v}" for d in ("don't", "dont", "do not") for v in ("reply", "respond", "answer")])
# Thanks may close the line after the phrase.
_NO_REPLY_TAIL = re.compile(r"[\s,.;:!-]+(?:thanks|thank you)$")
_NO_REPLY_ENDS = " .,;:!-\"'"


def no_reply_line(text: str) -> bool:
    """Whether a typed line says only that no reply is needed
    (NO_REPLY_LINES), with case, curly quotes, spaces and the marks at its
    ends set aside."""
    t = " ".join(str(text or "").lower().replace("’", "'").split()).strip(_NO_REPLY_ENDS)
    if not t or "?" in t:
        return False
    return _NO_REPLY_TAIL.sub("", t).strip(_NO_REPLY_ENDS) in NO_REPLY_LINES


def owner_decisions(conversation_ids, db_path: Path | None = None) -> dict[str, list[dict]]:
    """{conversation id: [decision, ...]}, newest first, OWNER_SAID_MAX
    each, for the conversations given that carry one. A decision is a
    close of a main-EA row on that conversation under an OWNER_SIGNALS
    signal: {"row", "at" (the day), "signal", "said" (his quote, else the
    close's note), "no_reply"}. A close the owner later reopened by hand
    is no decision; a renewal (a new message) leaves it standing.
    {} when nothing is asked or the ledger cannot be read."""
    convs = sorted({str(c) for c in conversation_ids or () if c})
    if not convs:
        return {}
    try:
        conn = guarded_connect(db_path or DB_PATH)
    except Exception:
        return {}
    try:
        return _owner_decisions_on(conn, convs)
    finally:
        conn.close()


def _owner_decisions_on(conn, conversation_ids) -> dict[str, list[dict]]:
    """owner_decisions on an open connection (any row factory); it sees
    the connection's own uncommitted writes."""
    convs = sorted({str(c) for c in conversation_ids or () if c})
    if not convs:
        return {}
    try:
        import closure
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import closure
    cur = conn.cursor()
    cur.row_factory = sqlite3.Row
    out: dict[str, list[dict]] = {}
    try:
        for i in range(0, len(convs), 400):
            part = convs[i:i + 400]
            marks = ",".join("?" * len(part))
            rows = cur.execute(f"""
                SELECT e.seq, e.ts, e.entry_id, e.kind, e.signal, e.actor, e.evidence, e.note,
                       l.conversation_id, COALESCE(l.last_action, '') AS last_action
                FROM ledger_events e JOIN ledger l ON l.id = e.entry_id
                WHERE l.conversation_id IN ({marks}) AND {core_row_sql("l")}
                  AND e.kind IN ('close', 'reopen')
                ORDER BY e.seq
            """, part).fetchall()
            standing: dict[str, dict] = {}
            for r in rows:
                if r["kind"] == "reopen":
                    if not closure.is_renewal(r["kind"], r["actor"]):
                        standing.pop(r["entry_id"], None)
                    continue
                if r["signal"] not in OWNER_SIGNALS:
                    continue
                try:
                    ev = json.loads(r["evidence"] or "{}")
                except (json.JSONDecodeError, TypeError):
                    ev = {}
                ev = ev if isinstance(ev, dict) else {}
                # His own record holds the close, under this signal and on
                # these words, or it is no word of his: the event's signal,
                # quote and note are fields the assistant account can write.
                held = closure.word_held(str(r["entry_id"]), str(r["ts"] or ""),
                                         str(r["signal"] or ""), ev, str(r["note"] or ""))
                if held is False:
                    continue
                quote = str(ev.get("quote") or ev.get("rule") or "").strip()
                note = str(r["note"] or "").strip()
                # the row's last action stands in only where the record
                # does not decide: it is the row's own field
                said = " ".join((quote or note or ("" if held else r["last_action"])).split())
                if not said:
                    continue
                standing[r["entry_id"]] = {
                    "row": r["entry_id"], "at": _local_date_of(r["ts"]), "signal": r["signal"],
                    "said": brief_title(said, OWNER_SAID_CHARS), "conversation_id": r["conversation_id"],
                    "no_reply": says_no_reply(" ".join((quote, note)))}
            for d in standing.values():
                out.setdefault(d.pop("conversation_id"), []).append(d)
    except sqlite3.Error:
        return {}
    for conv, found in out.items():
        found.sort(key=lambda d: d["at"], reverse=True)
        out[conv] = found[:OWNER_SAID_MAX]
    return out


def _conversation_of(entry: dict) -> str:
    brief = entry.get("thread_brief") if isinstance(entry.get("thread_brief"), dict) else {}
    return str(entry.get("conversation_id") or brief.get("conversation_id") or "")


def _item_context():
    try:
        import item_context
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import item_context
    return item_context


def with_owner_decisions(rows: list[dict], db_path: Path | None = None) -> list[dict]:
    """The rows, each with `owner_said`: the owner's word on its item, read
    live through the one definition (item_context.attach_words: a reopen
    ends it, his own words are told from code's and the assistant's). The
    key goes from a row he has no word on, so its copy is never read.
    Changes the dicts in place and returns the list. Kept for callers
    outside the repository; the lanes call item_context themselves."""
    return _item_context().attach_words(rows, lane="ledger", db_path=db_path)


def owner_said_line(decisions) -> str:
    """The owner's newest decision on a thread as one line for a note or a
    model's brief: 'On Nov 14 the user said: "Not joining. No response."
    No reply goes out.' '' when there is none."""
    d = next((x for x in decisions or () if isinstance(x, dict) and x.get("said")), None)
    if not d:
        return ""
    try:
        day = date.fromisoformat(str(d.get("at") or "")[:10])
        when = f"On {day:%b} {day.day} the user"
    except ValueError:
        when = "Earlier the user"
    line = f'{when} said: "{d["said"]}"'
    return line + (" No reply goes out." if d.get("no_reply") else "")


def carry_owner_decisions(entry_id: str, db_path: Path | None = None) -> list[dict]:
    """On a row just added (or opened again) on a conversation the owner
    already decided: `owner_said` in its metadata and his line first in
    its notes, so every reader of the row sees it. Returns the decisions
    ([] when there are none). Never raises: a row without the note is
    still read with owner_decisions by every lane that drafts."""
    try:
        conn = guarded_connect(db_path or DB_PATH)
    except Exception as e:
        print(f"NOTE: the owner's earlier word was not carried to {entry_id}: {str(e)[:160]}",
              file=sys.stderr)
        return []
    try:
        found = _carry_owner_decisions(conn, entry_id)
        conn.commit()
        return found
    finally:
        conn.close()


def _carry_owner_decisions(conn, entry_id: str) -> list[dict]:
    """carry_owner_decisions in the open transaction of `conn` (lodge's,
    or the caller's); the caller commits. Never raises."""
    try:
        row = _sql_row(conn, entry_id)
        entry = _row_to_dict(row) if row is not None else None
        conv = _conversation_of(entry) if entry else ""
        decisions = _owner_decisions_on(conn, [conv]).get(conv) if conv else None
        if not decisions:
            return []
        line = owner_said_line(decisions)

        def first(notes):
            notes = str(notes or "")
            return f"{line} {notes}".strip() if line and line not in notes else notes

        patch(entry_id, {"notes": first}, {"owner_said": decisions}, actor="code:owner-said",
              verb="owner_said", touch=False, conn=conn)
        return decisions
    except Exception as e:
        print(f"NOTE: the owner's earlier word was not carried to {entry_id}: {str(e)[:160]}",
              file=sys.stderr)
        return []


# drafted: a draft is made; decision: a question for the user, in `note`;
# left: no reply is needed; escalated: handed to the EA channel; blocked:
# this run could not write it, why in `note` (the next run may try again);
# offered: no draft until the user asks (draft_gate rule 7), the Replies
# card and Home show it with Draft it from the ladder's first rung.
REPLY_OUTCOMES = ("drafted", "decision", "left", "escalated", "blocked", "offered")
REPLY_CHOICES_MAX, REPLY_CHOICE_CHARS = 3, 48
# Why a reply's gate held it for the user (remote_briefing.rail), as a
# decision's typed `rail`: a dean or a program officer, money, a contract
# or a legal matter, a decline, a thread he is only copied on, a first
# mail outside his institution.
REPLY_RAILS = ("dean", "money", "decline", "copied", "outside")


def reply_choices(choices) -> list[str]:
    """The answers a decision offers the user, as the row keeps them: each
    on one line, no repeats, REPLY_CHOICES_MAX at most. An answer longer
    than REPLY_CHOICE_CHARS is dropped, never cut: a button shows the whole
    of what its click says. One answer alone is no choice: []."""
    out: list[str] = []
    for c in choices or ():
        text = " ".join(str(c or "").split())
        if text and len(text) <= REPLY_CHOICE_CHARS \
                and text.lower() not in (o.lower() for o in out):
            out.append(text)
    return out[:REPLY_CHOICES_MAX] if len(out) > 1 else []


def note_reply(entry_id: str, outcome: str, *, draft_id: str = "", note: str = "",
               choices=(), inbound: str = "", at: str = "", rail: str = "",
               db_path: Path | None = None, actor: str = "", surface: str = "") -> dict | None:
    """Record what a run did about the reply a row owes, as the row's
    `reply_queue`: the message it was about (`inbound`, when the other
    side's last message came; read from the row when not given), the
    outcome (REPLY_OUTCOMES), and the draft id or the line shown to the
    user. A decision may carry `choices`, the answers the user can pick
    from (reply_choices), and the `rail` its gate held it for
    (REPLY_RAILS; another value is not kept). reply_backlog hands the
    record back as `queued` until a newer message comes. None when the row
    is missing or names no message."""
    if outcome not in REPLY_OUTCOMES:
        raise ValueError(f"outcome must be one of {', '.join(REPLY_OUTCOMES)}")
    if not inbound:
        entry = get_entry(entry_id, db_path) if entry_id else None
        inbound = reply_target(entry)["since"] if entry else ""
    if not entry_id or not inbound:
        return None
    rec = {"inbound": inbound, "at": at or _now(), "outcome": outcome}
    if draft_id:
        rec["draft_id"] = draft_id
    if note:
        rec["note"] = " ".join(str(note).split())[:300]
    picks = reply_choices(choices) if outcome == "decision" else []
    if picks:
        rec["choices"] = picks
    if outcome == "decision" and rail in REPLY_RAILS:
        rec["rail"] = rail
    return rec if _merge_meta(entry_id, db_path, {"reply_queue": rec}, actor=actor, surface=surface,
                              verb="note-reply") else None


# What the date sweeps leave out (patch): the date the owner set coming
# round is no new decision on the row.
SWEEP_SKIPS = {
    "hold": "a snooze or a follow-up date coming round is the date the owner set, not a new "
            "decision on the row; a held row keeps its hold, whose own rule brings it back",
}


def resurrect_due_snoozed(db_path: Path | None = None,
                          source: str | None = None,
                          include_plugins: bool = False) -> list[dict]:
    """Reopen snoozed rows whose date has arrived: `snooze_until`, or
    `follow_up_after` on a row snoozed with that field (the later of the
    two when both are set), and the ones the other side wrote on since the
    owner put them off (woken_by_mail).

    The mail comes back to the inbox on that day (graph_actions
    wake_snoozed_emails); this puts its row back on the open list, which
    every reader of open work filters on. The row keeps its last action
    behind a note that the snooze ended. A row snoozed with no date stays
    snoozed. Returns the rows it reopened. Called by the preprocessor
    before the briefing is built, beside resurrect_due_follow_ups."""
    path = db_path or DB_PATH
    conn = guarded_connect(path)
    conn.row_factory = sqlite3.Row
    src_sql, src_params = _source_filter_sql(source, include_plugins)
    today = datetime.now().astimezone().date().isoformat()
    due = []
    why: dict = {}
    for r in conn.execute(f"SELECT * FROM ledger WHERE status = 'snoozed'{src_sql}",
                          src_params).fetchall():
        dates = [d for d in (str(r[f] or "").strip()[:10] for f in ("snooze_until", "follow_up_after"))
                 if len(d) == 10]
        if dates and max(dates) <= today:
            due.append(r)
        elif dates and woken_by_mail(_row_to_dict(r)):
            due.append(r)
            why[r["id"]] = "new mail came"
    for r in due:
        said = why.get(r["id"]) or "snooze ended"
        patch(r["id"], {"status": "open",
                        "last_action": lambda old, said=said: f"{today}: {said}, open again. "
                                                              f"{str(old or '').strip()}".strip()},
              actor="code:resurrect", verb="resurrect", skip=SWEEP_SKIPS, conn=conn)
    if due:
        conn.commit()
    conn.close()
    return [dict(_row_to_dict(r), status="open") for r in due]


def resurrect_due_follow_ups(db_path: Path | None = None,
                             source: str | None = None,
                             include_plugins: bool = False) -> list[dict]:
    """Reopen follow_up items whose follow_up_after date has arrived.

    Changes status from 'follow_up' to 'open' and returns the list of
    resurrected entries. Called by the preprocessor before briefing
    generation; scoped to main-EA rows by default so plugins manage their
    own resurrection.
    """
    path = db_path or DB_PATH
    conn = guarded_connect(path)
    conn.row_factory = sqlite3.Row
    src_sql, src_params = _source_filter_sql(source, include_plugins)
    rows = conn.execute(f"""
        SELECT * FROM ledger
        WHERE status = 'follow_up'
        AND follow_up_after IS NOT NULL
        AND follow_up_after <= date('now')
        {src_sql}
    """, src_params).fetchall()
    for r in rows:
        patch(r["id"], {"status": "open",
                        "last_action": "Auto-resurrected: follow_up_after date reached"},
              actor="code:resurrect", verb="resurrect", skip=SWEEP_SKIPS, conn=conn)
    if rows:
        conn.commit()
    conn.close()
    return [_row_to_dict(r) for r in rows]


def close_lapsed(db_path: Path | None = None, today=None) -> list[dict]:
    """Close the open main-EA rows whose date has passed and ended them
    (lapses()): a vote, an RSVP or an event that asked nothing of the
    user leaves nothing to do once its day is over. closure.settle decides
    each one under its `lapsed` signal: a declared lapse, or a row whose
    thread the user never wrote in, closes; a row the user wrote in or
    kept open is proposed instead.

    A row with no mail behind it (chat_row) that does not lapse is put to
    the user once its date (row_date: the deadline, or the date its words
    name) has passed: no mail can ever say it is done, and its day is
    over. It is proposed under `date_passed`, never closed, with the
    document the EA made for it when the row records one. A row that waits
    on others is left alone: past their date the user may need to chase.

    Returns [{"id", "action", "description", "deadline"}] for each row it
    settled. Called by the preprocessor before the briefing is built, and
    by the nightly reconcile before it judges the rows."""
    import closure
    if today is None:
        today = datetime.now().astimezone().date()
    path = db_path or DB_PATH
    conn = guarded_connect(path)
    conn.row_factory = sqlite3.Row
    src_sql, src_params = _source_filter_sql(None, False)
    rows = conn.execute(f"""
        SELECT * FROM ledger
        WHERE status IN ('open', 'follow_up', 'snoozed')
        AND ((deadline IS NOT NULL AND deadline != '' AND substr(deadline, 1, 10) < ?)
             OR metadata LIKE '%"event_date"%')
        {src_sql}
    """, [today.isoformat()] + list(src_params)).fetchall()
    out = []
    for r in rows:
        entry = _row_to_dict(r)
        if not lapses(entry):
            res = _propose_date_passed(conn, entry, today)
            if res:
                out.append(res)
            continue
        due = str(entry.get("deadline") or "")[:10]
        try:
            d = date.fromisoformat(due)
        except ValueError:
            continue
        note = (f"{today.isoformat()}: closed when its {d:%b} {d.day} date passed; "
                "its mail asked nothing of you")
        res = closure.settle(conn, entry["id"], signal="lapsed", actor="intake", note=note,
                             evidence={"deadline": due}, sweep=False,
                             why=f"Its {d:%b} {d.day} date passed, and its mail asked nothing of you.")
        if res.get("action") in ("closed", "proposed"):
            out.append({"id": entry["id"], "action": res["action"],
                        "description": entry.get("description") or "", "deadline": due})
    conn.commit()
    conn.close()
    return out


DATE_PASSED = "date_passed"


def _propose_date_passed(conn, entry: dict, today: date) -> dict | None:
    """close_lapsed's ask for a chat row whose date passed: the proposal
    (closure.settle under DATE_PASSED), or None when the row is not one,
    waits on others, is parked or already carries this proposal."""
    due = row_date(entry)
    if not due or due >= today.isoformat() or not chat_row(entry) \
            or waits_on_others(entry) or parked_until(entry, today):
        return None
    prop = entry.get("close_proposal")
    if isinstance(prop, dict) and DATE_PASSED in (prop.get("signals") or []):
        return None
    d = date.fromisoformat(due)
    why = f"its {d:%b} {d.day} date passed"
    sent = entry.get("delivered") if isinstance(entry.get("delivered"), dict) else {}
    try:
        at = datetime.fromisoformat(str(sent.get("at")).replace("Z", "+00:00")).astimezone().date()
        why += f", and the document was ready on {at:%b} {at.day}"
    except (TypeError, ValueError):
        pass
    import closure
    res = closure.settle(conn, entry["id"], signal=DATE_PASSED, actor="intake",
                         note=f"{today.isoformat()}: {why}", why=why[0].upper() + why[1:] + ".",
                         evidence={"date": due, **({"delivered": sent.get("path")} if sent else {})},
                         evidence_ts=f"{due}T23:59:59Z", sweep=False)
    if res.get("action") not in ("closed", "proposed"):
        return None
    return {"id": entry["id"], "action": res["action"],
            "description": entry.get("description") or "", "deadline": due}


def get_closed_conversation_ids(db_path: Path | None = None,
                                source: str | None = None,
                                include_plugins: bool = False) -> set[str]:
    """Return conversation_ids of all closed/completed ledger entries.

    Used by the preprocessor to filter out items that have already been
    handled — prevents stale items from appearing in briefings.
    """
    path = db_path or DB_PATH
    conn = guarded_connect(path)
    src_sql, src_params = _source_filter_sql(source, include_plugins)
    rows = conn.execute(f"""
        SELECT DISTINCT conversation_id FROM ledger
        WHERE status IN ('completed', 'closed')
        AND conversation_id IS NOT NULL AND conversation_id != ''
        {src_sql}
    """, src_params).fetchall()
    conn.close()
    return {r[0] for r in rows}


def get_closed_source_message_ids(db_path: Path | None = None,
                                  source: str | None = None,
                                  include_plugins: bool = False) -> set[str]:
    """Return source_message_ids of all closed/completed ledger entries.

    Used by the preprocessor to filter out items whose specific email
    has been handled, even if the conversation_id is shared.
    """
    path = db_path or DB_PATH
    conn = guarded_connect(path)
    src_sql, src_params = _source_filter_sql(source, include_plugins)
    rows = conn.execute(f"""
        SELECT DISTINCT source_message_id FROM ledger
        WHERE status IN ('completed', 'closed')
        AND source_message_id IS NOT NULL AND source_message_id != ''
        {src_sql}
    """, src_params).fetchall()
    conn.close()
    return {r[0] for r in rows}


def get_all_source_message_ids(db_path: Path | None = None,
                               source: str | None = None,
                               include_plugins: bool = False) -> set[str]:
    """Return source_message_ids from ALL ledger entries (any status).

    Used by priority-check and scheduling-check to avoid re-notifying
    about emails already tracked in the ledger.
    """
    path = db_path or DB_PATH
    conn = guarded_connect(path)
    src_sql, src_params = _source_filter_sql(source, include_plugins)
    rows = conn.execute(f"""
        SELECT DISTINCT source_message_id FROM ledger
        WHERE source_message_id IS NOT NULL AND source_message_id != ''
        {src_sql}
    """, src_params).fetchall()
    conn.close()
    return {r[0] for r in rows}


def get_closed_conversation_times(db_path: Path | None = None,
                                  source: str | None = None,
                                  include_plugins: bool = False
                                  ) -> dict[str, str]:
    """Map conversation_id -> latest closed_at ISO for completed/closed entries.

    Used by the preprocessor to SUPPRESS re-derivation: an inbox message in a
    conversation the user already closed must not become a fresh
    needs_response/dropped item unless it arrived AFTER the closure.

    Source-scoped like every other getter here, main-EA-only by default.
    Without the filter a plugin closing its OWN row puts that conversation
    into the map, and closure_scrubber's closed-sibling signal then sweeps
    the main-EA rows of the same thread."""
    path = db_path or DB_PATH
    conn = guarded_connect(path)
    src_sql, src_params = _source_filter_sql(source, include_plugins)
    rows = conn.execute(f"""
        SELECT conversation_id, MAX(COALESCE(closed_at, updated_at))
        FROM ledger
        WHERE status IN ('completed', 'closed')
          AND conversation_id IS NOT NULL AND conversation_id != ''
          {src_sql}
        GROUP BY conversation_id
    """, src_params).fetchall()
    conn.close()
    return {r[0]: (r[1] or "") for r in rows}


def get_closed_entries_brief(db_path: Path | None = None,
                             source: str | None = None,
                             include_plugins: bool = False,
                             since: str | None = None) -> list[dict]:
    """Completed/closed rows with the fields a closure signal needs to
    judge them: id, type, description, notes (first 400 chars),
    last_action, conversation_id, created_at, closed_at, from_email.

    closure_scrubber's identifier-sibling signal reads these: a hand-made
    row that names manuscript or proposal ids closes once every row that
    carries the same id was closed by the user. `since` (ISO) bounds
    closed_at from below. Source-scoped like every other getter here,
    main-EA-only by default."""
    path = db_path or DB_PATH
    conn = guarded_connect(path)
    src_sql, src_params = _source_filter_sql(source, include_plugins)
    params = list(src_params)
    since_sql = ""
    if since:
        since_sql = " AND COALESCE(closed_at, updated_at) >= ?"
        params.append(since)
    rows = conn.execute(f"""
        SELECT id, {SHOWN_TYPE_SQL}, description, substr(COALESCE(notes, ''), 1, 400),
               COALESCE(last_action, ''), COALESCE(conversation_id, ''),
               COALESCE(created_at, ''), COALESCE(closed_at, updated_at, ''),
               lower(COALESCE(from_email, ''))
        FROM ledger
        WHERE status IN ('completed', 'closed'){src_sql}{since_sql}
    """, params).fetchall()
    conn.close()
    return [{
        "id": r[0], "type": r[1] or "", "description": r[2] or "",
        "notes": r[3] or "", "last_action": r[4], "conversation_id": r[5],
        "created_at": r[6], "closed_at": r[7], "from_email": r[8],
    } for r in rows]


def get_recently_closed(days: int = 7,
                        db_path: Path | None = None) -> list[dict]:
    """Entries closed in the last N days: {id, description, closed_at, note}.

    Included in the briefing JSON as `recently_closed` so the model KNOWS
    what was just resolved and never re-surfaces it from carried-forward
    narrative."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    path = db_path or DB_PATH
    conn = guarded_connect(path)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("""
        SELECT id, description, COALESCE(closed_at, updated_at) AS closed_at,
               last_action, conversation_id
        FROM ledger
        WHERE status IN ('completed', 'closed')
          AND COALESCE(closed_at, updated_at) >= ? AND NOT {MADE_ITEM_SQL}
        ORDER BY closed_at DESC
    """.replace("{MADE_ITEM_SQL}", MADE_ITEM_SQL), (cutoff,)).fetchall()
    conn.close()
    return [{"id": r["id"], "description": brief_title(r["description"], 120),
             "closed_at": r["closed_at"], "note": brief_title(r["last_action"], 120),
             "conversation_id": r["conversation_id"] or ""}
            for r in rows]


# A description is a title. Where a brief shows one in a fixed width,
# the cut lands on a word and says it is a cut, so a reader never sees
# "send the CSCI 5848 recomme".
TITLE_CHARS = 140


def brief_title(text: str, limit: int = 120) -> str:
    """`text` whole when it fits, else its longest word-boundary prefix
    under `limit` with an ellipsis."""
    t = " ".join((text or "").split())
    if len(t) <= limit:
        return t
    cut = t[:limit - 1]
    if " " in cut:
        cut = cut[:cut.rfind(" ")]
    return cut.rstrip(" ,;:-") + "…"


def _derive_conversation_id(source_message_id: str) -> str:
    """conversation_id for a message id, or "" if it cannot be had.

    Every email closure signal joins on conversation_id, so a row without
    one can never be closed by evidence at any revision of
    closure_scrubber. Deriving it from source_message_id is one Graph read
    and no guessing; matching an id-less row to a thread by description
    tokens is not attempted, because it is wrong more often than right.

    Never raises and never blocks the add: a ledger row without a
    conversation id is worse than one with, but far better than none.
    """
    if not source_message_id:
        return ""
    r = _graph_cli("get-message", "--message-id", source_message_id)
    if r.get("error"):
        return ""
    return (r.get("conversation_id") or "").strip()


def add_entry(entry_id: str, entry_type: str, description: str,
              from_email: str = "", from_name: str = "",
              source_message_id: str = "", conversation_id: str = "",
              gmail_thread_id: str | None = None,
              notes: str = "", priority: str | None = None,
              source: str | None = None,
              db_path: Path | None = None,
              deadline: str | None = None,
              metadata: dict | None = None,
              actor: str = "", surface: str = "") -> bool:
    """Add an intake row through lodge, with INTAKE_SKIPS left out. Returns
    True if added, False if the id is taken; ValueError for a type or a
    source lodge refuses.

    Its conversation id is read from the message when only the message id
    is given (rule 7a). `source` is NULL for main-EA rows; lodge takes only
    the running plugin's own tag. `deadline` is YYYY-MM-DD or None;
    `metadata` is the row's first metadata (default empty). `actor` names
    the detector (`detector:<name>`) in the row's `add` event.
    """
    entry_type = checked_type(entry_type, source)
    out = lodge({"id": entry_id, "type": entry_type, "status": "open", "description": description,
                 "from_email": from_email, "from_name": from_name,
                 "source_message_id": source_message_id, "conversation_id": conversation_id,
                 "gmail_thread_id": gmail_thread_id, "deadline": deadline or None,
                 "last_action": f"Auto-added by {entry_type} check", "notes": notes,
                 "priority": priority, "source": source, "metadata": metadata or {}},
                by=actor, surface=surface, verb="add_entry", skip=INTAKE_SKIPS, db_path=db_path)
    if not out["added"]:
        return False
    if not conversation_id and not source_message_id and not gmail_thread_id:
        print(f"NOTE: ledger row {entry_id!r} has no conversation_id, "
              f"source_message_id or gmail_thread_id. No email evidence can "
              f"ever auto-close it; it will stay open until closed by hand. "
              f"If this came from an email, pass --source-message-id.",
              file=sys.stderr)
    if len(description or "") > TITLE_CHARS:
        print(f"NOTE: ledger row {entry_id!r} has a {len(description)}-character description. "
              f"A description is a title (under {TITLE_CHARS} characters): briefings show it cut. "
              f"Put the detail in --notes.", file=sys.stderr)
    return True


def get_stale_entries(days: int = 7, db_path: Path | None = None,
                      source: str | None = None,
                      include_plugins: bool = False) -> list[dict]:
    """Return open entries older than N days. For preprocessor briefing."""
    path = db_path or DB_PATH
    conn = guarded_connect(path)
    conn.row_factory = sqlite3.Row
    src_sql, src_params = _source_filter_sql(source, include_plugins)
    rows = conn.execute(f"""
        SELECT * FROM ledger
        WHERE status NOT IN ('completed', 'closed')
        AND date_identified IS NOT NULL
        AND julianday('now') - julianday(
            CASE WHEN date_identified LIKE '%T%'
                 THEN substr(date_identified, 1, 10)
                 ELSE date_identified END
        ) >= ?
        {src_sql}
        ORDER BY date_identified ASC
    """, [days] + src_params).fetchall()
    conn.close()
    return [_row_to_dict(r) for r in rows]


# ── CLI entrypoint ──────────────────────────────────────────────────────

def normalize_rows(conn: sqlite3.Connection) -> dict:
    """Fold every row onto the vocabulary, in place; the caller commits.

    Types and statuses take their canonical words (a status that names a
    kind of row, such as 'waiting', becomes that type and 'open'). A
    metadata key that spells a column moves into the column when the
    column is empty; a later date wins for follow_up_after and
    snooze_until; any other text is kept by appending it to notes.
    date_identified takes one format. An open row loses a close date left
    on it by an old reopen. A main-EA type that maps to nothing
    is reported and left alone. Running it twice changes nothing."""
    conn.row_factory = sqlite3.Row
    report = {"rows": 0, "changed": 0, "types": {}, "statuses": {},
              "moved_keys": [], "dates": 0, "closed_dates": 0, "unknown_types": []}
    for row in conn.execute("SELECT * FROM ledger").fetchall():
        report["rows"] += 1
        upd: dict = {}
        plugin = not is_core_row(row)
        try:
            status, implied = checked_status(row["status"])
        except ValueError:
            status, implied = row["status"], ""
        new_type = implied or canonical_type(row["type"])
        if row["type"] in CODE_TYPES:
            new_type = row["type"]      # an item's type is code's (patch, item_type)
        if not plugin and new_type not in TYPES:
            report["unknown_types"].append([row["id"], row["type"]])
            new_type = row["type"]
        if new_type != row["type"]:
            upd["type"] = new_type
            key = f"{row['type']} -> {new_type}"
            report["types"][key] = report["types"].get(key, 0) + 1
        if status != row["status"]:
            upd["status"] = status
            key = f"{row['status']} -> {status}"
            report["statuses"][key] = report["statuses"].get(key, 0) + 1

        try:
            meta = json.loads(row["metadata"] or "{}")
        except (json.JSONDecodeError, TypeError):
            meta = {}
        notes = row["notes"] or ""
        meta_changed = False
        for key in list(meta):
            name = field_name(key)
            if name == key and name not in CORE_COLUMNS:
                continue
            value = meta.pop(key)
            meta_changed = True
            if name not in CORE_COLUMNS or name in ("id", "type", "status", "metadata",
                                                     "created_at", "updated_at", "source",
                                                     "parent_id"):
                if name not in CORE_COLUMNS:
                    meta.setdefault(name, value)
                continue
            if value in (None, "", "None"):
                continue
            current = upd.get(name, row[name])
            if current in (None, "", "None"):
                upd[name] = value
            elif str(current) == str(value):
                pass
            elif name in ("follow_up_after", "snooze_until"):
                upd[name] = max(str(current), str(value))
            else:
                notes = f"{notes}\nEarlier note, written to metadata as {key}: {value}".strip()
            report["moved_keys"].append([row["id"], key, name])
        if notes != (row["notes"] or ""):
            upd["notes"] = notes

        date = iso_utc(row["date_identified"])
        if date != row["date_identified"]:
            upd["date_identified"] = date
            report["dates"] += 1
        # A blank source is a core row's (is_core_row); it is written NULL.
        if row["source"] is not None and not plugin:
            upd["source"] = None
        # An open row keeps no close date (one reopened before patch cleared it).
        if upd.get("status", status) in OPEN_STATUSES and row["closed_at"]:
            upd["closed_at"] = None
            report["closed_dates"] += 1

        if upd or meta_changed:
            report["changed"] += 1
            patch(row["id"], upd, (lambda _cur, folded=meta: folded) if meta_changed else None,
                  actor="code:normalize", verb="normalize", touch=False, skip=NORMALIZE_SKIPS,
                  conn=conn)
    return report


# What normalize leaves out (patch): a word folded onto the vocabulary is
# the same decision spelled the canonical way.
NORMALIZE_SKIPS = {
    "hold": "a status or a date folded onto the vocabulary is the same decision, spelled the "
            "canonical way, not a new one",
    "closed_at": "a closed row's status word folded to `completed` is no new close",
}


def cmd_normalize(args) -> int:
    """Report what normalize_rows would change; write it with --apply."""
    path = args.db and Path(args.db) or DB_PATH
    conn = guarded_connect(path)
    try:
        report = normalize_rows(conn)
        if args.apply:
            conn.commit()
        else:
            conn.rollback()
    finally:
        conn.close()
    report["applied"] = bool(args.apply)
    _output(report)
    return 0


def backfill_closes_on(conn, *, every: bool = False) -> list[dict]:
    """The rows that say nothing of how they close (no declared closes_on,
    no derived word), open rows only unless `every`, each with the word its
    kind gives: [{"id", "type", "status", "closes_on_derived"}]."""
    cur = conn.cursor()
    cur.row_factory = sqlite3.Row
    where = "" if every else f" WHERE status IN ({', '.join('?' * len(OPEN_STATUSES))})"
    out = []
    for r in cur.execute(f"SELECT id, type, status, source, metadata FROM ledger{where} ORDER BY id",
                         () if every else OPEN_STATUSES):
        meta = _meta_of(r)
        if closes_on(meta) or meta.get(DERIVED_CLOSES_ON):
            continue
        out.append({"id": r["id"], "type": r["type"], "status": r["status"],
                    DERIVED_CLOSES_ON: derive_closes_on(dict(r))})
    return out


def cmd_backfill(args) -> int:
    """Give each row that says nothing of how it closes the word its kind
    gives (closes_on_derived), as lodge gives a new row. A dry run that
    prints what it would set; --apply writes it (patch: one update event
    per row, updated_at kept). Open rows only; --all takes every row."""
    path = args.db and Path(args.db) or DB_PATH
    conn = guarded_connect(path, read_only=not args.apply)
    conn.row_factory = sqlite3.Row
    try:
        todo = backfill_closes_on(conn, every=args.all)
        if args.apply:
            for r in todo:
                patch(r["id"], meta={DERIVED_CLOSES_ON: r[DERIVED_CLOSES_ON]}, actor="code:backfill",
                      verb="backfill", touch=False, conn=conn)
            conn.commit()
    finally:
        conn.close()
    words: dict[str, int] = {}
    for r in todo:
        words[r[DERIVED_CLOSES_ON]] = words.get(r[DERIVED_CLOSES_ON], 0) + 1
    _output({"applied": bool(args.apply), "rows": len(todo), "by_word": words, "set": todo})
    return 0


def cmd_types(args) -> int:
    """The type and status words a row may carry."""
    _output({"types": {k: v.meaning for k, v in TYPES.items() if k not in CODE_TYPES},
             "code_types": {k: TYPES[k].meaning for k in sorted(CODE_TYPES)},
             "statuses": list(STATUSES),
             "aliases": {**TYPE_ALIASES, **STATUS_IS_TYPE},
             "config_types": {k: v._asdict() for k, v in CONFIG_TYPES.items()},
             "config_errors": CONFIG_TYPE_ERRORS,
             "plugin_types": {k: v._asdict() for k, v in PLUGIN_TYPES.items()},
             "plugin_errors": PLUGIN_TYPE_ERRORS})
    return 0


def cmd_repair_ids(args):
    """Backfill conversation_id on rows that carry a source_message_id.

    A row without conversation_id cannot be closed by any email signal, and
    older rows never captured the join key even when the message id was
    right there.

    Only rows that already name a message are touched, and the id is read
    from that message. Nothing is guessed: a row with no message id is
    reported and left alone.
    """
    path = args.db and Path(args.db) or DB_PATH
    conn = guarded_connect(path)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT id, source_message_id FROM ledger "
        "WHERE status IN ('open','snoozed','follow_up') "
        "AND (conversation_id IS NULL OR conversation_id = '') "
        "AND source_message_id IS NOT NULL AND source_message_id != ''"
    ).fetchall()
    orphans = conn.execute(
        "SELECT COUNT(*) c FROM ledger "
        "WHERE status IN ('open','snoozed','follow_up') "
        "AND (conversation_id IS NULL OR conversation_id = '') "
        "AND (source_message_id IS NULL OR source_message_id = '')"
    ).fetchone()["c"]

    repaired, failed = [], []
    for r in rows:
        cid = _derive_conversation_id(r["source_message_id"])
        if not cid:
            failed.append(r["id"])
            continue
        if not args.dry_run:
            patch(r["id"], {"conversation_id": cid}, actor="code:repair-ids", verb="repair-ids",
                  conn=conn)
        repaired.append(r["id"])
    if not args.dry_run:
        conn.commit()
    conn.close()
    print(json.dumps({
        "mode": "dry-run" if args.dry_run else "applied",
        "candidates": len(rows),
        "repaired": repaired,
        "unresolvable": failed,
        "no_message_id_left_alone": orphans,
        "note": ("Rows with no source_message_id cannot be repaired from "
                 "data and are left open by design."),
    }, indent=2))
    return 0


# Who and where, on every verb that writes a row (the row's history).
ACTOR_HELP = ("Who acted, for the row's history: owner (his own tap or words), lane:<name>, "
              "detector:<name> or code:<name>. Without it the event says unknown.")
SURFACE_HELP = "Where it happened, for the row's history: home, card, chat, dashboard"


def main():
    parser = argparse.ArgumentParser(description="EA obligations ledger (SQLite-backed)", allow_abbrev=False)
    sub = parser.add_subparsers(dest="command", required=True)

    # add
    p_add = sub.add_parser("add", help="Add a new entry", allow_abbrev=False)
    p_add.add_argument("--id", required=True)
    p_add.add_argument("--type", required=True)
    p_add.add_argument("--status", default="open")
    p_add.add_argument("--description", "-d")
    p_add.add_argument("--from-email")
    p_add.add_argument("--from-name")
    p_add.add_argument("--source-message-id")
    p_add.add_argument("--conversation-id")
    p_add.add_argument("--gmail-thread-id")
    p_add.add_argument("--date-identified")
    p_add.add_argument("--deadline")
    p_add.add_argument("--follow-up-after")
    p_add.add_argument("--last-action")
    p_add.add_argument("--notes")
    p_add.add_argument("--priority")
    p_add.add_argument("--closes-on", choices=CLOSES_ON,
                       help="What finishes this row: reply (the user's reply to its "
                            "correspondent), submission (an acknowledgement in its "
                            "thread), event (the meeting is set), manual (only the "
                            "user or a draft/event that names it), lapse (its date "
                            "passing: a vote, an RSVP, a sign-up)")
    p_add.add_argument("--set", nargs="*", metavar="KEY=VALUE",
                       help="Extra fields (core or metadata)")
    p_add.add_argument("--project",
                       help="The project the row belongs to (an id, or none). In a project "
                            "room a new row goes under the room's project without it.")
    p_add.add_argument("--person", action="append", metavar="ROLE:WHO",
                       help="Someone the row involves, as you read it: ROLE is one of "
                            + ", ".join(PEOPLE_ROLES) + "; WHO an address or a full name "
                            "(repeat for more). Kept as your claim; the mail's own headers "
                            "outrank it.")
    p_add.add_argument("--before-event", metavar="EVENT_ID",
                       help="Tie the row to a meeting (an event id from graph_actions.py events-with, or "
                            "its short handle): its date is the meeting's day less --lead-days, and it "
                            "follows the meeting. Refused when the meeting is not on the calendars or "
                            "is not with the row's people.")
    p_add.add_argument("--lead-days", type=int, metavar="N",
                       help="Days before the meeting the row is due (default 1)")
    p_add.add_argument("--owner-named", action="store_true",
                       help="The owner named this meeting himself, in this turn he started: a meeting "
                            "that is not with the row's people may then be tied")
    p_add.add_argument("--actor", help=ACTOR_HELP)
    p_add.add_argument("--surface", help=SURFACE_HELP)

    # update
    p_upd = sub.add_parser("update", help="Update an existing entry", allow_abbrev=False)
    p_upd.add_argument("--id", required=True)
    p_upd.add_argument("--status")
    p_upd.add_argument("--description")
    p_upd.add_argument("--last-action")
    p_upd.add_argument("--notes")
    p_upd.add_argument("--deadline")
    p_upd.add_argument("--follow-up-after")
    p_upd.add_argument("--snooze-until")
    p_upd.add_argument("--priority")
    p_upd.add_argument("--conversation-id")
    p_upd.add_argument("--gmail-thread-id")
    p_upd.add_argument("--email-archived", action="store_true")
    p_upd.add_argument("--closes-on", choices=CLOSES_ON,
                       help="What finishes this row (see add --closes-on)")
    p_upd.add_argument("--set", nargs="*", metavar="KEY=VALUE",
                       help="Extra fields (core or metadata)")
    p_upd.add_argument("--before-event", metavar="EVENT_ID",
                       help="Tie the row to a meeting (an event id from graph_actions.py events-with, or "
                            "its short handle): its date is the meeting's day less --lead-days, and it "
                            "follows the meeting. Refused when the meeting is not on the calendars or "
                            "is not with the row's people. `none` unties it.")
    p_upd.add_argument("--lead-days", type=int, metavar="N",
                       help="Days before the meeting the row is due (default 1)")
    p_upd.add_argument("--owner-named", action="store_true",
                       help="The owner named this meeting himself, in this turn he started: a meeting "
                            "that is not with the row's people may then be tied")
    p_upd.add_argument("--actor", help=ACTOR_HELP)
    p_upd.add_argument("--surface", help=SURFACE_HELP)

    # close
    p_close = sub.add_parser("close", help="Close/complete an entry (archives its email, or marks it read: close_moves_mail)", allow_abbrev=False)
    p_close.add_argument("--id", required=True)
    p_close.add_argument("--note", help="Closing reason/note")
    p_close.add_argument("--skip-archive", action="store_true",
                         help="Don't archive the email (e.g., already archived)")
    p_close.add_argument("--user-said",
                         help="The user's own words saying the work is done, copied from "
                              "his message. From a model lane it closes when the chat turn "
                              "ends, once the words are found in his messages there; in a "
                              "lane with none it is a proposal")
    p_close.add_argument("--not-mine", action="store_true",
                         help="With --user-said: he says the row was never his work, so "
                              "its close is not logged as a missed closure")
    p_close.add_argument("--duplicate-of",
                         help="Fold this row into another row that tracks the same "
                              "obligation (closes; from a model lane only when the two "
                              "share a thread; two rows of one work case fold when "
                              "the run ends, on the owner's record of who joined them; "
                              "else a proposal)")
    p_close.add_argument("--user-rule",
                         help="The id of the active preferences rule that says this is "
                              "no work (closes; `preferences.py list` shows the ids; "
                              "anything else is a proposal)")
    p_close.add_argument("--signal",
                         help="Evidence signal (owner processes; see closure.py)")
    p_close.add_argument("--evidence", help="Evidence ids, as JSON or text")
    p_close.add_argument("--evidence-ts",
                         help="When the evidence happened (ISO UTC); detector "
                              "siblings that came later stay open")
    p_close.add_argument("--no-sweep", action="store_true",
                         help="Close this row only, not the detector rows on its thread")
    p_close.add_argument("--all-parts", action="store_true",
                         help="The user said the whole item is done: close every open part of it "
                              "too (needed from a model lane when two or more parts are open)")
    p_close.add_argument("--actor", help=ACTOR_HELP)
    p_close.add_argument("--surface", help=SURFACE_HELP)

    p_prop = sub.add_parser("propose", help="Record that a row looks done (it stays open)", allow_abbrev=False)
    p_prop.add_argument("--id", required=True)
    p_prop.add_argument("--why", help="One line: why it looks done, in the user's terms")
    p_prop.add_argument("--signal", help="Evidence signal (default llm:<lane>)")
    p_prop.add_argument("--evidence", help="Evidence ids or text")
    p_prop.add_argument("--evidence-ts", help="When the evidence happened (UTC ISO); "
                        "evidence no newer than a 'Still open' on the row proposes nothing")
    p_prop.add_argument("--actor", help=ACTOR_HELP)
    p_prop.add_argument("--surface", help=SURFACE_HELP)

    p_note = sub.add_parser("note-reply",
                            help="Record what was done about the reply a row owes",
                            allow_abbrev=False)
    p_note.add_argument("--id", required=True)
    p_note.add_argument("--outcome", required=True, choices=REPLY_OUTCOMES,
                        help="drafted: a reply draft exists; decision: the user was asked; "
                             "left: nothing to send; escalated: handed to another lane; "
                             "blocked: this run could not write it")
    p_note.add_argument("--draft-id", help="The draft, when the outcome is drafted")
    p_note.add_argument("--note", help="The line shown to the user, or why nothing was sent")
    p_note.add_argument("--choice", action="append",
                        help="With decision: one answer the user can pick, a few words "
                             f"({REPLY_CHOICE_CHARS} characters at most). Repeat for 2 or "
                             f"{REPLY_CHOICES_MAX}; the Replies card shows each as a button")
    p_note.add_argument("--actor", help=ACTOR_HELP)
    p_note.add_argument("--surface", help=SURFACE_HELP)

    p_rq = sub.add_parser("reply-queue", help="List the replies that wait, oldest first",
                          allow_abbrev=False)
    p_rq.add_argument("--min-age", type=int, default=None,
                      help="Only the rows this many days old or more (default: the ladder's first "
                           "rung); 0 adds the replies that came today")

    p_conf = sub.add_parser("confirm", help="The user confirmed a proposed row is done", allow_abbrev=False)
    p_conf.add_argument("--id", required=True)
    p_conf.add_argument("--actor", default="user")
    p_conf.add_argument("--skip-archive", action="store_true")
    p_conf.add_argument("--surface", help=SURFACE_HELP)

    p_rej = sub.add_parser("reject", help="The user says a proposed row is still open", allow_abbrev=False)
    p_rej.add_argument("--id", required=True)
    p_rej.add_argument("--user-said",
                       help="A model lane: the user's own words saying it is still open; it "
                            "rejects when the chat turn ends, once they are found")
    p_rej.add_argument("--actor", default="user")
    p_rej.add_argument("--surface", help=SURFACE_HELP)

    p_claims = sub.add_parser("claims", help="The closes and rejects on the user's word that "
                                             "wait for their check", allow_abbrev=False)
    p_claims.add_argument("--run", help="Those of one chat turn (its run id)")

    p_check = sub.add_parser("check-claims",
                             help="The owner's step after a chat turn or a scheduled run: settle "
                                  "its claims against the user's own messages and his record of "
                                  "his rules", allow_abbrev=False)
    p_check.add_argument("--run", required=True, help="The run id of the turn or the scheduled run")
    p_check.add_argument("--said-file", required=True,
                         help='JSON {"said": ["<his message>", ...]}; - for stdin')
    p_check.add_argument("--surface", help=SURFACE_HELP)

    p_hold = sub.add_parser("hold", help="The owner's Not done: still open, not now (owner processes)",
                            allow_abbrev=False)
    p_hold.add_argument("--id", required=True)
    p_hold.add_argument("--actor", default="user")
    p_hold.add_argument("--surface", help=SURFACE_HELP)

    p_unhold = sub.add_parser("unhold", help="The owner works on a held row: its hold ends",
                              allow_abbrev=False)
    p_unhold.add_argument("--id", required=True)
    p_unhold.add_argument("--actor", default="user")
    p_unhold.add_argument("--why", help="What the owner did (a note, a draft, an answer)")
    p_unhold.add_argument("--surface", help=SURFACE_HELP)

    p_props = sub.add_parser("proposals", help="List open rows that carry a close proposal", allow_abbrev=False)
    p_props.add_argument("--mark-carded", nargs="*", metavar="ID",
                         help="Note these ids are on a confirm card")
    p_props.add_argument("--actor", help=ACTOR_HELP)
    p_props.add_argument("--surface", help=SURFACE_HELP)

    p_rep = sub.add_parser("closure-report",
                           help="Closes, false closes and proposals per signal",
                           allow_abbrev=False)
    p_rep.add_argument("--days", type=int, default=30)

    p_promo = sub.add_parser("promoted",
                             help="Rows the hill climb closed at once that the user was "
                                  "not told of yet", allow_abbrev=False)
    p_promo.add_argument("--noted", nargs="*", metavar="ID",
                         help="The bot posted the note for these: archive their mail "
                              "and mark them told (owner processes)")
    p_promo.add_argument("--actor", help=ACTOR_HELP)
    p_promo.add_argument("--surface", help=SURFACE_HELP)

    p_unasked = sub.add_parser("unasked",
                               help="Every close made without a card in the last days, and "
                                    "whether it still stands", allow_abbrev=False)
    p_unasked.add_argument("--days", type=int, default=30)
    p_unasked.add_argument("--signal", action="append",
                           help="only this signal's closes (repeatable)")

    # get
    p_get = sub.add_parser("get", help="Get a single entry", allow_abbrev=False)
    p_get.add_argument("--id", required=True)

    # list
    p_list = sub.add_parser("list", help="List entries with filters", allow_abbrev=False)
    p_list.add_argument("--status", help="Filter by status (comma-separated)")
    p_list.add_argument("--type", help="Filter by type (comma-separated)")
    p_list.add_argument("--stale", type=int, help="Items older than N days")
    p_list.add_argument("--from-email", help="Filter by sender email (substring)")
    p_list.add_argument("--has-deadline", action="store_true")
    p_list.add_argument("--limit", type=int, default=50)
    p_list.add_argument("--source",
                       help="Filter by source ('plugin:<name>' or 'NULL' for main EA)")
    p_list.add_argument("--include-plugins", action="store_true",
                       help="Include plugin-sourced rows (default: main EA only)")

    # search
    p_search = sub.add_parser(
        "search", help="Search entries by text and/or conversation id",
        allow_abbrev=False)
    p_search.add_argument("--query", "-q",
                          help="Substring match on description/notes/from/"
                               "last_action (one of --query or "
                               "--conversation-id is required)")
    p_search.add_argument("--conversation-id",
                          help="Exact match on the conversation_id COLUMN "
                               "(what --query never covers)")
    p_search.add_argument("--status", help="Filter by status (comma-separated)")
    p_search.add_argument("--limit", type=int, default=20)
    p_search.add_argument("--source",
                         help="Filter by source ('plugin:<name>' or 'NULL' for main EA)")
    p_search.add_argument("--include-plugins", action="store_true",
                         help="Include plugin-sourced rows (default: main EA only)")

    # stats
    p_stats = sub.add_parser("stats", help="Summary statistics", allow_abbrev=False)
    p_stats.add_argument("--source",
                        help="Filter by source ('plugin:<name>' or 'NULL' for main EA)")
    p_stats.add_argument("--include-plugins", action="store_true",
                        help="Include plugin-sourced rows (default: main EA only)")

    # dump
    p_dump = sub.add_parser("dump", help="Dump all entries as JSON", allow_abbrev=False)
    p_dump.add_argument("--status", help="Filter by status (comma-separated)")

    # repair-ids
    p_rep = sub.add_parser(
        "repair-ids",
        help="Backfill conversation_id on open rows that name a message. "
             "Without it those rows can never be auto-closed.",
        allow_abbrev=False)
    p_rep.add_argument("--dry-run", action="store_true",
                       help="Report what would change, write nothing")
    p_rep.add_argument("--db", default=None, help="Ledger DB path override")

    p_norm = sub.add_parser(
        "normalize",
        help="Fold every row onto the type and status vocabulary, move "
             "column-named metadata into its column, one date format. "
             "Reports only; --apply writes.",
        allow_abbrev=False)
    p_norm.add_argument("--apply", action="store_true")
    p_norm.add_argument("--db", default=None, help="Ledger DB path override")

    p_back = sub.add_parser(
        "backfill",
        help="Give each open row that says nothing of how it closes the word its kind gives "
             "(closes_on_derived), as a new row gets. Reports only; --apply writes.",
        allow_abbrev=False)
    p_back.add_argument("--apply", action="store_true")
    p_back.add_argument("--all", action="store_true", help="Every row, closed ones too")
    p_back.add_argument("--db", default=None, help="Ledger DB path override")

    sub.add_parser("types", help="The type and status words a row may carry", allow_abbrev=False)

    args = parser.parse_args()

    commands = {
        "add": cmd_add,
        "update": cmd_update,
        "close": cmd_close,
        "propose": cmd_propose,
        "note-reply": cmd_note_reply,
        "reply-queue": cmd_reply_queue,
        "confirm": cmd_confirm,
        "reject": cmd_reject,
        "claims": cmd_claims,
        "check-claims": cmd_check_claims,
        "hold": cmd_hold,
        "unhold": cmd_unhold,
        "proposals": cmd_proposals,
        "closure-report": cmd_closure_report,
        "promoted": cmd_promoted,
        "unasked": cmd_unasked,
        "get": cmd_get,
        "list": cmd_list,
        "search": cmd_search,
        "stats": cmd_stats,
        "dump": cmd_dump,
        "repair-ids": cmd_repair_ids,
        "normalize": cmd_normalize,
        "backfill": cmd_backfill,
        "types": cmd_types,
    }

    # The events this command writes carry where it happened and who its
    # caller says acted (closure.tagged), beside the actor column.
    surface, caller = getattr(args, "surface", None) or "", getattr(args, "actor", None) or ""
    if surface or caller:
        import closure
        with closure.tagged(surface=surface, caller=caller):
            return commands[args.command](args)
    return commands[args.command](args)


if __name__ == "__main__":
    sys.exit(main() or 0)
