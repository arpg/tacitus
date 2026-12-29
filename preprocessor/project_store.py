#!/usr/bin/env python3
"""Relational project store: projects, people, and their connective tissue.

The ledger tracks TASKS; this tracks the CONTEXT they belong to. Each
project carries a living summary, the people attached to it (with their
role in THAT project — the same person means different things in
different rooms), links to ledger items, filed email gists, and an
append-only journal of decisions. `pack` renders the whole situation as
one prompt-sized blob so a conversation starts warm instead of grepping
mail and ledger from cold.

Domain taxonomy is the academic's five-way split and is deliberately
orthogonal to the parent/child hierarchy: an AI course sounds like a
research concern but is a TEACHING project; a new degree program
build is SERVICE. Domain answers "which hat", parent_id answers "which
umbrella".

Same database file as the ledger (joins are the point), same access
pattern: atomic CLI verbs, JSON out, the LLM never touches the file.

Usage:
    python3 project_store.py add-project --id field-trial --name "Field trial" --domain research
    python3 project_store.py add-person --email x@example.edu --name "..." [--org --role --notes]
    python3 project_store.py link-person --project field-trial --email x@example.edu --role "POC"
    python3 project_store.py link-ledger --project state-grant --ledger-id state-grant-application
    python3 project_store.py move-ledger --ledger-id <id> --project <id|none> [--quote "<owner's words>"]
    python3 project_store.py merge --ledger-id <newer row> --into <open row> [--quote "<owner's words>"]
    python3 project_store.py merges | unmerge --ledger-id <id>   # every merge; undo one
    python3 project_store.py same-matter --ledger-id <row> same|apart   # answer a may-belong-with offer
    python3 project_store.py placement --ledger-id <id>   # which rooms a row goes to, and why
    python3 project_store.py file-message --project survey-paper --conversation-id <id> --subject "..." [--gist "..."]
    python3 project_store.py journal --project state-grant --text "Report submitted" [--kind milestone] [--file-id N]
    python3 project_store.py files [--project <id|none>] [--since YYYY-MM-DD] [--query "..."]   # dropped files
    python3 project_store.py file-document --path <file> [--project <id|none>] [--kind ...] [--gist "..."]
    python3 project_store.py move-file --id N --project <id|none>   # with its journal entries and ledger rows
    python3 project_store.py link-file --id N --event-id <id> [--event-title "..."]
    python3 project_store.py update-project --id survey-paper [--summary ...] [--next-actions ...] [--status dormant]
    python3 project_store.py get --project survey-paper | list [--domain teaching] | tree | people [--project x]
    python3 project_store.py pack --project survey-paper          # the monolithic read
    python3 project_store.py match --text "message text"   # project lookup for dispatch injection
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    import owner_trust as _owner_trust
    import ledger as _ledger  # guarded_connect: the shared database's owner-side open
except ModuleNotFoundError:  # imported as preprocessor.<mod>
    from preprocessor import owner_trust as _owner_trust
    from preprocessor import ledger as _ledger

EA_DIR = _owner_trust.ea_dir()
DB_PATH = EA_DIR / "state" / "obligations-ledger.db"

try:
    import role_vocabulary as _vocab
except ImportError:  # imported as preprocessor.project_store
    from preprocessor import role_vocabulary as _vocab  # type: ignore

# A project's domain is one of the install's domain words
# (role_vocabulary.py), the same the mail tagger gives.
DOMAINS = _vocab.domains()

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    domain      TEXT NOT NULL,
    kind        TEXT,
    status      TEXT NOT NULL DEFAULT 'active',
    parent_id   TEXT,
    summary     TEXT,
    next_actions TEXT,
    aliases     TEXT DEFAULT '',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS people (
    email       TEXT PRIMARY KEY,
    name        TEXT,
    org         TEXT,
    role        TEXT,
    notes       TEXT,
    aliases     TEXT DEFAULT '',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS project_people (
    project_id      TEXT NOT NULL,
    email           TEXT NOT NULL,
    role_in_project TEXT,
    note            TEXT,
    PRIMARY KEY (project_id, email)
);
CREATE TABLE IF NOT EXISTS project_ledger (
    project_id TEXT NOT NULL,
    ledger_id  TEXT NOT NULL,
    PRIMARY KEY (project_id, ledger_id)
);
CREATE TABLE IF NOT EXISTS project_messages (
    project_id      TEXT NOT NULL,
    message_id      TEXT NOT NULL DEFAULT '',
    conversation_id TEXT DEFAULT '',
    subject         TEXT,
    from_email      TEXT,
    received        TEXT,
    direction       TEXT,
    gist            TEXT,
    filed_at        TEXT NOT NULL,
    PRIMARY KEY (project_id, message_id, conversation_id)
);
CREATE TABLE IF NOT EXISTS project_events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL,
    ts         TEXT NOT NULL,
    kind       TEXT DEFAULT 'note',
    text       TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS loose_ledger (
    ledger_id TEXT PRIMARY KEY,
    marked_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS merge_vetoes (
    merged_id TEXT NOT NULL,
    entity    TEXT NOT NULL,
    vetoed_at TEXT NOT NULL,
    PRIMARY KEY (merged_id, entity)
);
CREATE TABLE IF NOT EXISTS item_merges (
    merged_id  TEXT PRIMARY KEY,
    primary_id TEXT NOT NULL,
    entity     TEXT NOT NULL,
    merged_at  TEXT NOT NULL,
    auto       INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS project_links (
    project_id TEXT NOT NULL,
    url        TEXT NOT NULL,
    title      TEXT DEFAULT '',
    added_at   TEXT NOT NULL,
    PRIMARY KEY (project_id, url)
);
CREATE TABLE IF NOT EXISTS project_files (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id  TEXT NOT NULL DEFAULT '',
    path        TEXT NOT NULL,
    name        TEXT DEFAULT '',
    kind        TEXT DEFAULT '',
    gist        TEXT DEFAULT '',
    text_path   TEXT DEFAULT '',
    event_id    TEXT DEFAULT '',
    event_title TEXT DEFAULT '',
    how         TEXT DEFAULT '',
    received    TEXT DEFAULT '',
    filed_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pmsg_conv ON project_messages(conversation_id);
CREATE INDEX IF NOT EXISTS idx_pevents ON project_events(project_id, ts);
CREATE INDEX IF NOT EXISTS idx_pfiles ON project_files(project_id, received);
"""


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# Additive migrations for existing databases (safe to re-run).
MIGRATIONS = [
    "ALTER TABLE projects ADD COLUMN instructions TEXT DEFAULT ''",
    "ALTER TABLE projects ADD COLUMN horizon TEXT DEFAULT 'project'",
    # The file a journal entry was written from (project_files.id), so the
    # entry moves with the file when the owner says it is in the wrong
    # project (move_file).
    "ALTER TABLE project_events ADD COLUMN file_id INTEGER",
    # The level the owner's privacy rules give a filed message
    # (label_filed_mail), as a ledger row carries it.
    "ALTER TABLE project_messages ADD COLUMN rule_level TEXT DEFAULT ''",
]

# The PARA distinction the status column cannot express. A project has an
# outcome and an end and can go dormant; an area is a standing
# responsibility and a goal is a long-term direction, and both keep their
# room and never go dormant on their own.
HORIZONS = ("project", "area", "goal")


def _get_db(db_path: Path | None = None) -> sqlite3.Connection:
    path = db_path or DB_PATH
    if not _ledger._is_owner():
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = _ledger.guarded_connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    ensure_schema(conn)
    return conn


def ensure_schema(conn) -> None:
    """The store's tables on a connection to the shared database (the
    ledger CLI's own, when it links a row it adds)."""
    conn.executescript(SCHEMA)
    for migration in MIGRATIONS:
        try:
            conn.execute(migration)
        except sqlite3.OperationalError:
            pass  # column already exists


def _out(obj) -> int:
    print(json.dumps(obj, indent=2))
    return 0


def _err(msg: str) -> int:
    print(json.dumps({"ok": False, "error": msg}))
    return 1


def _project(conn, pid: str):
    return conn.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()


def _slug_ok(s: str) -> bool:
    return bool(re.fullmatch(r"[a-z0-9][a-z0-9-]{1,63}", s))


# ── Mutations ───────────────────────────────────────────────────────────

def cmd_add_project(args) -> int:
    if not _slug_ok(args.id):
        return _err(f"id must be a kebab-case slug, got {args.id!r}")
    if args.domain not in DOMAINS:
        return _err(f"domain must be one of {DOMAINS}")
    horizon = (getattr(args, "horizon", None) or "project").lower()
    if horizon not in HORIZONS:
        return _err(f"horizon must be one of {HORIZONS}")
    conn = _get_db()
    if _project(conn, args.id):
        return _err(f"project {args.id} already exists")
    if args.parent and not _project(conn, args.parent):
        return _err(f"parent {args.parent} does not exist (create it first)")
    now = _now()
    conn.execute(
        "INSERT INTO projects (id,name,domain,kind,status,parent_id,summary,"
        "next_actions,aliases,created_at,updated_at,horizon) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (args.id, args.name, args.domain, args.kind, args.status, args.parent,
         args.summary or "", args.next_actions or "", args.aliases or "",
         now, now, horizon))
    conn.commit()
    return _out({"ok": True, "action": "added", "id": args.id, "room": _room_note()})


def _room_note() -> str:
    """What add-project says about the project's room: in the collaborator
    mode the bot opens one after a chat turn, and a project made outside
    one has none until the owner opens it (the web chat's Home asks him,
    room_offers); the other modes have none."""
    try:
        try:
            import ea_config as _ea_config
        except ModuleNotFoundError:  # imported as preprocessor.<mod>
            from preprocessor import ea_config as _ea_config
        rooms = _ea_config.profile_features()["rooms"]
    except Exception:
        rooms = False
    if rooms:
        return ("the bot opens its room after this chat turn; made outside a chat turn it has none "
                "until the user opens it: the web chat's Home asks him, or `open a channel for <id>`")
    return ("none: project rooms come with the collaborator mode; this install has no "
            "rooms, so the project lives in the main chat")


def projects_created_since(since_epoch: float, conn=None) -> list[dict]:
    """Projects whose row was created at or after `since_epoch`, newest
    first. The bot asks this after a Slack turn to open a room for a
    project the turn created."""
    conn = conn or _get_db()
    since = datetime.fromtimestamp(since_epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = conn.execute(
        "SELECT id,name,domain,status,created_at,COALESCE(horizon,'project') AS horizon "
        "FROM projects WHERE created_at >= ? ORDER BY created_at DESC", (since,))
    return [dict(r) for r in rows]


def alias_of(name: str) -> str:
    """A name as an alias match_projects reads: its words, in their own
    case, joined by spaces. No comma (aliases are comma-separated) and no
    punctuation the matcher cannot see."""
    return " ".join(w for w in re.split(r"\W+", name or "") if w)


def rename_project(conn, pid: str, name: str, *, old_name: str = "") -> dict:
    """Set a project's display name. The name it had (`old_name` when the
    caller knows it better, as a rename finished after a stop does) stays as
    an alias, so `match` still finds the project by it, and the journal
    says what changed. The id never changes. A name the project has already
    changes nothing. {"changed", "old", "alias"}; KeyError for no such
    project, ValueError for an empty name."""
    row = _project(conn, pid)
    if not row:
        raise KeyError(pid)
    name = " ".join((name or "").split())
    if not name:
        raise ValueError("a project name cannot be empty")
    current = row["name"] or ""
    if current == name:
        return {"changed": False, "old": current, "alias": ""}
    old = " ".join((old_name or current).split())
    aliases = [a.strip() for a in (row["aliases"] or "").split(",") if a.strip()]
    alias = alias_of(old)
    added = ""
    if (alias and alias.lower() not in {a.lower() for a in aliases}
            and alias.lower() != alias_of(name).lower()):
        aliases.append(alias)
        added = alias
    now = _now()
    conn.execute("UPDATE projects SET name=?, aliases=?, updated_at=? WHERE id=?",
                 (name, ",".join(aliases), now, pid))
    conn.execute("INSERT INTO project_events (project_id,ts,kind,text) VALUES (?,?,?,?)",
                 (pid, now, "note", f"Renamed from {old} to {name}"))
    conn.commit()
    return {"changed": True, "old": old, "alias": added}


# What update-project answers when it is asked to rename a project that has
# a room: the project's name and its room's name change together, and only
# the bot can rename a room (project_rename.py).
RENAME_WITH_ROOM = (
    "nothing changed: project {pid} has a room, and its name and the room's name "
    "change together. Write ~/.ea/state/pending-rename.json with "
    "{{\"project\": \"{pid}\", \"name\": \"<new name>\"}} (with your staging token "
    "before .json when your instructions give you one); the bot renames the project "
    "and its room after this turn and says so in the thread. Never ask the user to "
    "rename the room himself.")


def _has_room(pid: str) -> bool:
    """The room registry names a project room for `pid`."""
    try:
        try:
            import ea_channels as _ea_channels
        except ModuleNotFoundError:  # imported as preprocessor.<mod>
            from preprocessor import ea_channels as _ea_channels
        return bool(_ea_channels.for_project(pid))
    except Exception:
        return False


def cmd_update_project(args) -> int:
    conn = _get_db()
    row = _project(conn, args.id)
    if not row:
        return _err(f"no project {args.id}")
    new_name = " ".join((args.name or "").split()) if args.name is not None else None
    if new_name == "":
        return _err("a project name cannot be empty")
    if new_name == row["name"]:
        new_name = None
    if new_name and _has_room(args.id):
        return _err(RENAME_WITH_ROOM.format(pid=args.id))
    fields, vals = [], []
    for col, val in (("domain", args.domain),
                     ("kind", args.kind), ("status", args.status),
                     ("horizon", getattr(args, "horizon", None)),
                     ("parent_id", args.parent), ("summary", args.summary),
                     ("next_actions", args.next_actions),
                     ("aliases", args.aliases),
                     ("instructions", getattr(args, "instructions", None))):
        if val is not None:
            if col == "domain" and val not in DOMAINS:
                return _err(f"domain must be one of {DOMAINS}")
            fields.append(f"{col}=?")
            vals.append(val)
    if not fields and not new_name and args.name is None:
        return _err("nothing to update")
    if fields:
        fields.append("updated_at=?")
        vals += [_now(), args.id]
        conn.execute(f"UPDATE projects SET {', '.join(fields)} WHERE id=?", vals)
        conn.commit()
    if new_name:
        # after --aliases, so the old name joins the aliases given here
        rename_project(conn, args.id, new_name)
    return _out({"ok": True, "action": "updated", "id": args.id})


def cmd_add_person(args) -> int:
    conn = _get_db()
    email = args.email.lower()
    now = _now()
    row = conn.execute("SELECT * FROM people WHERE email=?", (email,)).fetchone()
    if row:
        fields, vals = [], []
        for col, val in (("name", args.name), ("org", args.org),
                         ("role", args.role), ("notes", args.notes),
                         ("aliases", args.aliases)):
            if val is not None:
                fields.append(f"{col}=?")
                vals.append(val)
        if fields:
            fields.append("updated_at=?")
            vals += [now, email]
            conn.execute(f"UPDATE people SET {', '.join(fields)} WHERE email=?",
                         vals)
            conn.commit()
        return _out({"ok": True, "action": "updated", "email": email})
    conn.execute(
        "INSERT INTO people (email,name,org,role,notes,aliases,created_at,"
        "updated_at) VALUES (?,?,?,?,?,?,?,?)",
        (email, args.name or "", args.org or "", args.role or "",
         args.notes or "", args.aliases or "", now, now))
    conn.commit()
    return _out({"ok": True, "action": "added", "email": email})


def cmd_link_person(args) -> int:
    conn = _get_db()
    email = args.email.lower()
    if not _project(conn, args.project):
        return _err(f"no project {args.project}")
    if not conn.execute("SELECT 1 FROM people WHERE email=?", (email,)).fetchone():
        return _err(f"no person {email} (add-person first)")
    put_person(conn, args.project, email, args.role or "", args.note or "")
    conn.commit()
    return _out({"ok": True, "action": "linked", "project": args.project,
                 "email": email})


# Who made a project link. Every new link writes one `linked` ledger event
# in the same transaction: its actor names the path (reconcile,
# code:intake, room:<project>, cli, dashboard, file-drop, ...) and its
# evidence says {"project": id, "source": one of LINK_SOURCES}, so a later
# measurement knows when and by what each link was made. `intake` is the
# project link at intake (project_intake.py): a guess, annotation only.
LINK_SOURCES = ("owner", "assistant", "reconcile", "intake")
GUESS = "intake"


def link_source(by: str = "") -> str:
    """The source of a link whose caller names none: the owner for his own
    act (`by` "owner", or an owner process outside any EA run: his shell,
    his bot's buttons), else the assistant (a chat turn, a lane, the
    resident's shell)."""
    if by == "owner":
        return "owner"
    if os.environ.get("EA_RUN_ID"):
        return "assistant"
    try:
        return "owner" if _ledger._is_owner() else "assistant"
    except Exception:
        return "assistant"


def guessed_links(conn, ledger_id: str | None = None) -> set:
    """(ledger id, project) of the links whose latest `linked` event is the
    intake rule's: links no one but the rule has made. Every reader that
    decides what closes, merges or counts as important leaves them out
    (firm_links); the places a project tag shows keep them. Empty when the
    events cannot be read."""
    sql = "SELECT entry_id, evidence FROM ledger_events WHERE kind = 'linked'"
    now_sql = "SELECT ledger_id, project_id FROM project_ledger"
    args: tuple = ()
    if ledger_id is not None:
        sql, now_sql, args = sql + " AND entry_id = ?", now_sql + " WHERE ledger_id = ?", (ledger_id,)
    latest: dict = {}
    try:
        for entry_id, raw in conn.execute(sql + " ORDER BY seq", args):
            try:
                ev = json.loads(raw or "{}")
            except (TypeError, ValueError):
                continue
            if isinstance(ev, dict) and ev.get("project"):
                latest[(entry_id, ev["project"])] = ev.get("source")
        guesses = {k for k, src in latest.items() if src == GUESS}
        if not guesses:
            return set()
        return guesses & {(lid, p) for lid, p in conn.execute(now_sql, args)}
    except sqlite3.Error:
        return set()


def link_history(conn, ledger_id: str) -> dict:
    """{project: {"source", "actor", "at"}} from the row's latest `linked`
    event per project, for its links today; a link from before the events
    has no entry."""
    out: dict = {}
    try:
        now = {r[0] for r in conn.execute(
            "SELECT project_id FROM project_ledger WHERE ledger_id = ?", (ledger_id,))}
        for ts, actor, raw in conn.execute(
                "SELECT ts, actor, evidence FROM ledger_events WHERE kind = 'linked' "
                "AND entry_id = ? ORDER BY seq", (ledger_id,)):
            try:
                ev = json.loads(raw or "{}")
            except (TypeError, ValueError):
                continue
            p = ev.get("project") if isinstance(ev, dict) else None
            if p in now:
                out[p] = {"source": ev.get("source") or "", "actor": actor or "", "at": ts or ""}
    except sqlite3.Error:
        return {}
    return out


def firm_links(conn) -> list[tuple[str, str]]:
    """[(project, ledger id)] of every link but the intake rule's guesses
    (guessed_links): the links a closure signal, the merge scan or This
    week may act on, the same set they read before the rule existed."""
    guessed = guessed_links(conn)
    return [(p, lid) for p, lid in conn.execute("SELECT project_id, ledger_id FROM project_ledger")
            if (lid, p) not in guessed]


def link_ledger(conn, project: str, ledger_id: str, *, actor: str = "", source: str = "",
                evidence: dict | None = None) -> bool:
    """Link a ledger row to a project: an explicit placement, which also
    ends a mark that the row belongs to no project. The caller commits.

    A new link writes one `linked` ledger event (actor `actor`, default
    `cli`; `source` one of LINK_SOURCES, default link_source()); an
    existing one writes none, unless it was the intake rule's guess and
    this link is someone else's, which makes it theirs. Any link but the
    rule's own also replaces the rule's guesses on the row: the owner's,
    the assistant's and today's placement win over the guess, and the
    rule never links a row that has a link. Returns True when an event
    was written."""
    source = source if source in LINK_SOURCES else link_source()
    cur = conn.execute("INSERT OR IGNORE INTO project_ledger (project_id,ledger_id) "
                       "VALUES (?,?)", (project, ledger_id))
    new = cur.rowcount == 1
    conn.execute("DELETE FROM loose_ledger WHERE ledger_id=?", (ledger_id,))
    replaced = []
    firmed = False
    if source != GUESS:
        guessed = {p for _, p in guessed_links(conn, ledger_id)}
        firmed = not new and project in guessed
        replaced = sorted(guessed - {project})
        for p in replaced:
            conn.execute("DELETE FROM project_ledger WHERE project_id=? AND ledger_id=?",
                         (p, ledger_id))
    if not (new or firmed):
        return False
    ev = {**(evidence or {}), "project": project, "source": source}
    if replaced:
        ev["replaced"] = replaced
    try:
        try:
            import closure as _closure
        except ModuleNotFoundError:  # imported as preprocessor.<mod>
            from preprocessor import closure as _closure
        return _closure.record_event(conn, ledger_id, "linked", actor=actor or "cli", evidence=ev)
    except Exception as e:
        print(f"NOTE: the link of {ledger_id} is not in the ledger events: {e}", file=sys.stderr)
        return False


def mark_loose(conn, ledger_id: str) -> None:
    """Mark a ledger row as no project's: the dashboard's unfiled tray
    leaves it out, and no word match places it in a room. The caller
    commits."""
    conn.execute("INSERT OR REPLACE INTO loose_ledger (ledger_id, marked_at) VALUES (?,?)",
                 (ledger_id, _now()))


def unmark_loose(conn, ledger_id: str) -> None:
    """End a row's "no project" mark. The caller commits."""
    conn.execute("DELETE FROM loose_ledger WHERE ledger_id=?", (ledger_id,))


def mark_loose_by_owner(conn, ledger_id: str) -> None:
    """The owner's "no project" on a row: the mark, and the end of the
    intake rule's guesses on it. The caller commits."""
    mark_loose(conn, ledger_id)
    for _, p in guessed_links(conn, ledger_id):
        conn.execute("DELETE FROM project_ledger WHERE project_id=? AND ledger_id=?", (p, ledger_id))


def cmd_link_ledger(args) -> int:
    conn = _get_db()
    if not _project(conn, args.project):
        return _err(f"no project {args.project}")
    link_ledger(conn, args.project, args.ledger_id, actor="cli")
    conn.commit()
    return _out({"ok": True, "action": "linked", "project": args.project,
                 "ledger_id": args.ledger_id})


def cmd_unlink_ledger(args) -> int:
    conn = _get_db()
    conn.execute("DELETE FROM project_ledger WHERE project_id=? AND ledger_id=?",
                 (args.project, args.ledger_id))
    conn.commit()
    return _out({"ok": True, "action": "unlinked", "project": args.project,
                 "ledger_id": args.ledger_id})


def move_ledger(conn, ledger_id: str, project: str, *, quote: str = "",
                actor: str = "") -> dict:
    """Place a ledger row in exactly one project, or in none: the fix when
    the owner says an item is in the wrong room. Every other link of the
    row goes; `project` "none" marks the row loose, so no word match
    places it again (briefing_rooms.placement). The move is recorded as a
    `placed` ledger event and, with the owner's words, in the journal of
    the project it goes to. A move with the owner's words is his (source
    `owner`), so a guess it corrects is never mistaken for his choice;
    without them the source is link_source()'s. Returns {"ok", "from",
    "to"} or {"ok": False, "error"}. The caller commits."""
    target = "" if project.strip().lower() == "none" else project.strip()
    source = "owner" if quote.strip() else link_source()
    if target:
        row = _project(conn, target)
        if not row:
            return {"ok": False, "error": f"no project {target}"}
        if row["status"] == "closed":
            return {"ok": False, "error": f"project {target} is closed"}
    before = [r["project_id"] for r in conn.execute(
        "SELECT project_id FROM project_ledger WHERE ledger_id=?", (ledger_id,))]
    conn.execute("DELETE FROM project_ledger WHERE ledger_id=?", (ledger_id,))
    if target:
        link_ledger(conn, target, ledger_id, actor=actor or "cli", source=source)
    else:
        mark_loose(conn, ledger_id)
    try:
        try:
            import closure as _closure
        except ModuleNotFoundError:  # imported as preprocessor.<mod>
            from preprocessor import closure as _closure
        _closure.record_event(conn, ledger_id, "placed", actor=actor or "cli",
                              evidence={"from": before, "to": target or "none", "source": source},
                              note=quote[:500])
    except Exception as e:
        print(f"NOTE: the move of {ledger_id} is not in the ledger events: {e}", file=sys.stderr)
    if target:
        said = f' The owner said: "{quote[:300]}"' if quote else ""
        conn.execute("INSERT INTO project_events (project_id,ts,kind,text) VALUES (?,?,?,?)",
                     (target, _now(), "note",
                      f"Ledger row {ledger_id} placed here"
                      + (f" (it was under {', '.join(before)})" if before else "") + "." + said))
    return {"ok": True, "ledger_id": ledger_id, "from": before, "to": target or "none"}


def cmd_move_ledger(args) -> int:
    conn = _get_db()
    out = move_ledger(conn, args.ledger_id, args.project, quote=args.quote or "",
                      actor="cli:" + ("chat" if os.environ.get("EA_RUN_ID") else "cli"))
    if not out.get("ok"):
        return _err(out["error"])
    conn.commit()
    return _out({**out, "action": "moved"})


# The environment variable the chat bot sets for a turn in a project room
# (ea-chat-bot.py _room_env): the project the room is bound to.
ROOM_PROJECT_ENV = "EA_ROOM_PROJECT"


def room_project() -> str:
    """The project of the room this process's chat turn runs in, from the
    environment; "" outside a project room."""
    pid = os.environ.get(ROOM_PROJECT_ENV, "").strip()
    return pid if _slug_ok(pid) else ""


def project_error(conn, project: str) -> str:
    """Why `project` cannot take a ledger row ("" when it can): "none" (no
    project) always can; otherwise it must exist and not be closed."""
    if project.strip().lower() == "none":
        return ""
    row = _project(conn, project.strip())
    if not row:
        return f"no project {project}; `project_store.py suggest --text ...` finds the id"
    if row["status"] == "closed":
        return f"project {project} is closed"
    return ""


def place_new_row(conn, ledger_id: str, project: str, *, actor: str = "",
                  source: str = "") -> dict:
    """Place a row the caller just added in `project`, or in none
    ("none" marks it loose). The caller checked project_error and
    commits."""
    if project.strip().lower() == "none":
        mark_loose(conn, ledger_id)
        return {"linked": "none"}
    link_ledger(conn, project.strip(), ledger_id, actor=actor or "cli", source=source)
    return {"linked": project.strip()}


def room_link_verdict(conn, ledger_id: str, room: str, text: str, *, created: bool) -> dict:
    """Whether a row that a project room's turn added (`created`) or
    changed goes under the room's project, writing nothing: {"link":
    room} or {"skipped": reason}. A row the turn added goes there: the
    room is where the owner asked for it, and a row for another project
    names it with `ledger.py add --project`. A row the turn changed goes
    there only when it has no project, the owner never marked it as no
    project's, and its words name no other project: such a row is often
    one the briefing posted in this room by its words, maybe wrongly
    (two projects tied on them), and acting on it here is no proof of
    its place. The intake rule's guess (guessed_links) counts as no
    project here: the room's link replaces it, as it would have found the
    row with none."""
    row = _project(conn, room)
    if not row or row["status"] == "closed":
        return {"skipped": f"the room's project {room} is not an open project"}
    guessed = {p for _, p in guessed_links(conn, ledger_id)}
    linked = [r["project_id"] for r in conn.execute(
        "SELECT project_id FROM project_ledger WHERE ledger_id=?", (ledger_id,))
        if r["project_id"] not in guessed]
    if room in linked:
        return {"skipped": f"already under {room}", "already": True}
    if created:
        return {"link": room}
    if linked:
        return {"skipped": f"already under {', '.join(linked)}"}
    if conn.execute("SELECT 1 FROM loose_ledger WHERE ledger_id=?", (ledger_id,)).fetchone():
        return {"skipped": "the owner marked it as no project's"}
    others = [h["id"] for h in match_projects(text, conn) if h["score"] >= 3 and h["id"] != room]
    if others:
        return {"skipped": f"its words name {', '.join(others)}; move-ledger places it"}
    return {"link": room}


def room_link(conn, ledger_id: str, room: str, text: str, *, created: bool) -> dict:
    """Link a row a project room's turn added or changed to the room's
    project (room_link_verdict decides), so the briefing never has to
    guess its place from words. Returns {"linked": project} or
    {"skipped": reason}. The caller commits."""
    verdict = room_link_verdict(conn, ledger_id, room, text, created=created)
    if verdict.get("already"):
        return {"linked": room, "already": True}
    if "link" not in verdict:
        return verdict
    link_ledger(conn, room, ledger_id, actor=f"room:{room}", source="assistant")
    return {"linked": room}


def cmd_file_message(args) -> int:
    conn = _get_db()
    if not _project(conn, args.project):
        return _err(f"no project {args.project}")
    conn.execute(
        "INSERT OR REPLACE INTO project_messages (project_id,message_id,"
        "conversation_id,subject,from_email,received,direction,gist,filed_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (args.project, args.message_id or "", args.conversation_id or "",
         args.subject or "", (args.from_email or "").lower(),
         args.received or "", args.direction or "in", args.gist or "",
         _now()))
    conn.commit()
    return _out({"ok": True, "action": "filed", "project": args.project})


def label_filed_mail(rows: list[dict]) -> int:
    """Write onto each message filed to a project the level the owner's
    privacy rules, his keep list and the mail's records give it, as
    mail_privacy.sync_levels does for the ledger's rows (`rows`, all of
    them): build_pack goes by it. A message counts everyone who asked on
    its thread, in the ledger and in the other filed messages, since a
    thread filed as one entry names no sender. Returns the labels changed.
    Owner process."""
    import keep_gate
    conn = _get_db(_ledger.DB_PATH)
    try:
        filed = [dict(r) for r in conn.execute(
            "SELECT rowid AS id, message_id AS source_message_id, conversation_id, from_email, rule_level "
            "FROM project_messages")]
        asked: dict[str, set] = {}
        for r in [*rows, *filed]:
            if r.get("conversation_id"):
                asked.setdefault(r["conversation_id"], set()).update(keep_gate._addresses(r))
        for m in filed:
            m["earlier_senders"] = sorted(asked.get(m["conversation_id"], ()))
        changes = keep_gate.label_changes(filed)
        conn.executemany("UPDATE project_messages SET rule_level=? WHERE rowid=?",
                         [(level, rowid) for rowid, level in changes.items()])
        conn.commit()
        return len(changes)
    finally:
        conn.close()


def _shown_mail(rows: list[dict]) -> list[dict]:
    """A project's filed messages as this process may read them
    (ledger.shown_kept): a kept one gives its day and direction, and its
    sender and subject only where the rule lets this reader have them."""
    import keep_gate
    out = []
    for m, s in zip(rows, _ledger.shown_kept(rows)):
        if s is not m:
            m = {**m, "subject": s.get("subject") or keep_gate.KEPT_NAME, "from_email": s.get("from_email") or "",
                 "gist": "", "kept_level": s.get("kept_level", "")}
        out.append({k: v for k, v in m.items() if k not in ("id", "rule_level")})
    return out


def cmd_journal(args) -> int:
    conn = _get_db()
    if not _project(conn, args.project):
        return _err(f"no project {args.project}")
    file_id = getattr(args, "file_id", None)
    if file_id is not None and get_file(conn, file_id) is None:
        return _err(f"no file {file_id}; `project_store.py files` lists them")
    add_event(conn, args.project, args.kind or "note", args.text, touch=True, file_id=file_id)
    conn.commit()
    return _out({"ok": True, "action": "journaled", "project": args.project})


# A project's own fields and its journal. The caller commits.
EDITABLE_FIELDS = ("domain", "parent_id", "status", "summary", "next_actions", "instructions")


def add_event(conn, project: str, kind: str, text: str, *, touch: bool = False, file_id=None) -> None:
    """One journal entry; `touch` also moves the project's updated_at."""
    now = _now()
    conn.execute("INSERT INTO project_events (project_id,ts,kind,text,file_id) VALUES (?,?,?,?,?)",
                 (project, now, kind, text, file_id))
    if touch:
        touch_project(conn, project, now)


def touch_project(conn, project: str, now: str = "") -> None:
    conn.execute("UPDATE projects SET updated_at=? WHERE id=?", (now or _now(), project))


def set_field(conn, project: str, field: str, value, *, touch: bool = False) -> None:
    """Set one of EDITABLE_FIELDS; `touch` also moves updated_at in the same
    write. Checks no value: the caller does."""
    if field not in EDITABLE_FIELDS:
        raise ValueError(f"not an editable project field: {field}")
    if touch:
        conn.execute(f"UPDATE projects SET {field}=?, updated_at=? WHERE id=?", (value, _now(), project))
    else:
        conn.execute(f"UPDATE projects SET {field}=? WHERE id=?", (value, project))


def set_next_action(conn, project: str, text: str, *, note_old: str = "") -> None:
    """The project's next action, with the old one kept in the journal as
    `note_old` says (the caller's words) when there was one."""
    old = conn.execute("SELECT next_actions FROM projects WHERE id=?", (project,)).fetchone()
    if old and old[0] and note_old:
        add_event(conn, project, "note", f"{note_old}{old[0]}")
    set_field(conn, project, "next_actions", text, touch=True)


def put_link(conn, project: str, url: str, title: str = "") -> None:
    conn.execute("INSERT OR REPLACE INTO project_links (project_id,url,title,added_at) VALUES (?,?,?,?)",
                 (project, url, title, _now()))


def put_person(conn, project: str, email: str, role: str = "", note: str | None = None) -> None:
    """A person on a project, with a role; one already there takes the new
    role, and the new note when one is given."""
    sets = "role_in_project=excluded.role_in_project" + ("" if note is None else ", note=excluded.note")
    conn.execute("INSERT INTO project_people (project_id,email,role_in_project,note) VALUES (?,?,?,?) "
                 f"ON CONFLICT(project_id,email) DO UPDATE SET {sets}", (project, email, role, note or ""))


# ── Files the owner dropped (file_intake.py) ────────────────────────────
#
# A document, a spreadsheet, an image or a meeting transcript the owner
# handed over with no conversation chosen. Each is one row whatever its
# project: `project_id` '' while it waits for the owner's choice or when he
# chose none, so a file is findable by date the moment it lands. `how`
# says who placed it: `match` (the content matched one project clearly),
# `owner` (his tap), `pending` (asked, no answer yet), `none` (nothing to
# match: unreadable). Journal entries written from a file carry its id
# (journal --file-id), and ledger rows the metadata key `source_file`, so
# a correction moves them with it.

FILE_HOWS = ("match", "owner", "pending", "none")


def _file_dict(row) -> dict:
    return dict(row) if row is not None else None


def get_file(conn, file_id) -> dict | None:
    try:
        fid = int(file_id)
    except (TypeError, ValueError):
        return None
    return _file_dict(conn.execute("SELECT * FROM project_files WHERE id=?", (fid,)).fetchone())


def file_document(conn, *, path: str, name: str = "", kind: str = "", gist: str = "",
                  project: str = "", text_path: str = "", how: str = "",
                  received: str = "") -> dict:
    """Record one file. `project` '' (or "none") keeps it with no project.
    Returns {"ok", "id", "project"} or {"ok": False, "error"}. The caller
    commits."""
    target = "" if (project or "").strip().lower() in ("", "none") else project.strip()
    if target:
        err = project_error(conn, target)
        if err:
            return {"ok": False, "error": err}
    if not str(path or "").strip():
        return {"ok": False, "error": "a file needs its path"}
    how = how if how in FILE_HOWS else ("match" if target else "none")
    cur = conn.execute(
        "INSERT INTO project_files (project_id,path,name,kind,gist,text_path,how,received,"
        "filed_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (target, str(path), (name or Path(str(path)).name)[:200], (kind or "")[:20],
         (gist or "")[:300], str(text_path or ""), how, received or _now(), _now()))
    if target:
        conn.execute("UPDATE projects SET updated_at=? WHERE id=?", (_now(), target))
    return {"ok": True, "id": cur.lastrowid, "project": target}


def move_file(conn, file_id, project: str, *, how: str = "owner", quote: str = "") -> dict:
    """Put a file in `project` ('' or "none": in none), with what was
    written from it: its journal entries move to the new project (with no
    project they are taken out: they were read from a file the owner says
    is not that project's), and the ledger rows whose `source_file` names
    it are moved with move_ledger. Returns {"ok", "id", "from", "to",
    "journal", "rows"} or {"ok": False, "error"}. The caller commits."""
    row = get_file(conn, file_id)
    if row is None:
        return {"ok": False, "error": f"no file {file_id}"}
    target = "" if (project or "").strip().lower() in ("", "none") else project.strip()
    if target:
        err = project_error(conn, target)
        if err:
            return {"ok": False, "error": err}
    fid = row["id"]
    conn.execute("UPDATE project_files SET project_id=?, how=? WHERE id=?",
                 (target, how if how in FILE_HOWS else "owner", fid))
    if target:
        journal = conn.execute("UPDATE project_events SET project_id=? WHERE file_id=?",
                               (target, fid)).rowcount
        conn.execute("UPDATE projects SET updated_at=? WHERE id=?", (_now(), target))
    else:
        journal = conn.execute("DELETE FROM project_events WHERE file_id=?", (fid,)).rowcount
    moved = []
    try:
        ids = [r[0] for r in conn.execute(
            "SELECT id FROM ledger WHERE json_valid(metadata) AND "
            "CAST(json_extract(metadata, '$.source_file') AS TEXT)=?", (str(fid),))]
    except sqlite3.OperationalError:
        ids = []  # no ledger table yet (a fresh install)
    for lid in ids:
        out = move_ledger(conn, lid, target or "none", quote=quote, actor="file-drop")
        if out.get("ok"):
            moved.append(lid)
    return {"ok": True, "id": fid, "from": row["project_id"], "to": target,
            "journal": journal, "rows": moved}


def link_file_event(conn, file_id, event_id: str, title: str = "") -> dict:
    """Name the calendar event a file (a meeting's transcript) belongs to.
    The id is kept as data, never put into a request. The caller commits."""
    row = get_file(conn, file_id)
    if row is None:
        return {"ok": False, "error": f"no file {file_id}"}
    eid = str(event_id or "").strip()
    if not eid or len(eid) > 400 or any(c.isspace() for c in eid):
        return {"ok": False, "error": "an event id is one word"}
    conn.execute("UPDATE project_files SET event_id=?, event_title=? WHERE id=?",
                 (eid, str(title or "")[:200], row["id"]))
    return {"ok": True, "id": row["id"], "event_id": eid}


def list_files(conn, *, project: str | None = None, since: str = "", query: str = "",
               limit: int = 20) -> list[dict]:
    """The files the owner dropped, newest first: `project` one project's
    ("none" for those with none), `since` received on or after a day
    (YYYY-MM-DD), `query` words that must all be in the name, the gist or
    the meeting's title."""
    q = "SELECT * FROM project_files WHERE 1=1"
    vals: list = []
    if project is not None:
        q += " AND project_id=?"
        vals.append("" if project.strip().lower() == "none" else project.strip())
    if since:
        q += " AND received >= ?"
        vals.append(since)
    for word in _words(query):
        q += " AND LOWER(name || ' ' || gist || ' ' || event_title) LIKE ?"
        vals.append(f"%{word}%")
    q += " ORDER BY received DESC, id DESC LIMIT ?"
    vals.append(max(1, min(int(limit or 20), 200)))
    return [dict(r) for r in conn.execute(q, vals)]


def file_line(f: dict) -> str:
    """One line for a pack or a list: the day, the name, the kind, the gist,
    the meeting and the path."""
    bits = f"- {str(f.get('received') or '')[:10]} {f.get('name') or ''}"
    if f.get("kind"):
        bits += f" ({f['kind']})"
    if f.get("gist"):
        bits += f": {str(f['gist'])[:120]}"
    if f.get("event_title"):
        bits += f" [meeting: {str(f['event_title'])[:60]}]"
    return bits + f" [{f.get('text_path') or f.get('path')}]"


def cmd_file_document(args) -> int:
    conn = _get_db()
    out = file_document(conn, path=args.path, name=args.name or "", kind=args.kind or "",
                        gist=args.gist or "", project=args.project or "",
                        text_path=args.text_path or "", how="owner" if args.project else "none")
    if not out.get("ok"):
        return _err(out["error"])
    conn.commit()
    return _out({**out, "action": "filed"})


def cmd_move_file(args) -> int:
    conn = _get_db()
    out = move_file(conn, args.id, args.project, quote=args.quote or "")
    if not out.get("ok"):
        return _err(out["error"])
    conn.commit()
    return _out({**out, "action": "moved"})


def cmd_link_file(args) -> int:
    conn = _get_db()
    out = link_file_event(conn, args.id, args.event_id, args.event_title or "")
    if not out.get("ok"):
        return _err(out["error"])
    conn.commit()
    return _out({**out, "action": "linked"})


def cmd_files(args) -> int:
    conn = _get_db()
    return _out(list_files(conn, project=args.project, since=args.since or "",
                           query=args.query or "", limit=args.limit))


# ── Reads ───────────────────────────────────────────────────────────────

def cmd_get(args) -> int:
    conn = _get_db()
    row = _project(conn, args.project)
    if not row:
        return _err(f"no project {args.project}")
    d = dict(row)
    d["people"] = [dict(r) for r in conn.execute(
        "SELECT pp.email, pp.role_in_project, pp.note, p.name, p.org "
        "FROM project_people pp LEFT JOIN people p ON p.email=pp.email "
        "WHERE pp.project_id=?", (args.project,))]
    d["ledger_ids"] = [r["ledger_id"] for r in conn.execute(
        "SELECT ledger_id FROM project_ledger WHERE project_id=?",
        (args.project,))]
    d["children"] = [r["id"] for r in conn.execute(
        "SELECT id FROM projects WHERE parent_id=?", (args.project,))]
    return _out(d)


def list_projects(conn=None) -> list[dict]:
    """Every project with its parent, summary, aliases and the addresses
    of its people: what the mail tagger needs to tell projects apart."""
    conn = conn or _get_db()
    rows = [dict(r) for r in conn.execute(
        "SELECT id,name,domain,status,parent_id,summary,aliases FROM projects "
        "ORDER BY domain,name")]
    people: dict = {}
    for r in conn.execute("SELECT project_id,email FROM project_people ORDER BY project_id,email"):
        people.setdefault(r["project_id"], []).append(r["email"])
    for r in rows:
        r["people"] = people.get(r["id"], [])
    return rows


def cmd_list(args) -> int:
    conn = _get_db()
    q = "SELECT id,name,domain,kind,status,parent_id,updated_at,horizon FROM projects WHERE 1=1"
    vals = []
    if args.domain:
        q += " AND domain=?"; vals.append(args.domain)
    if args.status:
        q += " AND status=?"; vals.append(args.status)
    if args.parent:
        q += " AND parent_id=?"; vals.append(args.parent)
    q += " ORDER BY domain, name"
    return _out([dict(r) for r in conn.execute(q, vals)])


def cmd_tree(args) -> int:
    conn = _get_db()
    rows = [dict(r) for r in conn.execute(
        "SELECT id,name,domain,status,parent_id FROM projects ORDER BY domain,name")]
    kids: dict = {}
    for r in rows:
        kids.setdefault(r["parent_id"], []).append(r)
    lines = []

    def walk(pid, depth):
        for r in kids.get(pid, []):
            flag = "" if r["status"] == "active" else f" [{r['status']}]"
            lines.append(f"{'  ' * depth}{r['id']}  ({r['domain']}){flag}")
            walk(r["id"], depth + 1)

    walk(None, 0)
    print("\n".join(lines))
    return 0


def cmd_people(args) -> int:
    conn = _get_db()
    if args.project:
        rows = conn.execute(
            "SELECT p.*, pp.role_in_project, pp.note AS project_note "
            "FROM project_people pp JOIN people p ON p.email=pp.email "
            "WHERE pp.project_id=?", (args.project,))
    else:
        rows = conn.execute("SELECT * FROM people ORDER BY name")
    return _out([dict(r) for r in rows])


def _tone_line(email: str, turn=None) -> str:
    """One line of measured voice for this contact, if the style DB has
    them. Import is lazy and failure is silent: tone is garnish here.
    The pack goes to hosted models, so a contact with mail kept from them
    gets the closing word alone (style_profiles.profile_for), unless
    `turn` is item_context.owner_turn's proof of a chat turn the owner
    started and his `chat_reads` setting is `full`."""
    try:
        import style_profiles  # noqa: PLC0415
        p = style_profiles.profile_for(email, reader="hosted", purpose="chat_item", turn=turn)
        if not p or not p.get("found", True):
            return ""
        return (f"{p.get('greeting', '?')} / sign-off {p.get('sign_off', '?')}"
                f" / ~{p.get('median_words', '?')}w")
    except Exception:
        return ""


def build_pack(pid: str, conn=None, max_messages: int = 8,
               max_events: int = 10, *, turn=None, max_files: int = 5) -> dict | None:
    """The project's whole context for a model. `turn` is the owner's
    proof for a pack built into a chat turn he typed (_tone_line)."""
    conn = conn or _get_db()
    row = _project(conn, pid)
    if not row:
        return None
    d = dict(row)
    people = [dict(r) for r in conn.execute(
        "SELECT pp.email, pp.role_in_project, pp.note, p.name, p.org, p.notes "
        "AS person_notes FROM project_people pp LEFT JOIN people p "
        "ON p.email=pp.email WHERE pp.project_id=?", (pid,))]
    for p in people:
        tone = _tone_line(p["email"], turn)
        if tone:
            p["tone"] = tone
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT l.id, l.type, l.status, l.description, l.deadline, "
            "l.last_action, l.metadata FROM project_ledger pl JOIN ledger l "
            "ON l.id=pl.ledger_id WHERE pl.project_id=? "
            "AND l.status NOT IN ('completed','closed')", (pid,))]
    except sqlite3.OperationalError:
        rows = []  # ledger table not created yet (fresh install)
    # A row kept from this reader by its privacy label shows no words.
    open_items = _ledger.shown_kept([{k: v for k, v in r.items() if k != "metadata"} for r in rows], rows)
    messages = _shown_mail([dict(r) for r in conn.execute(
        "SELECT rowid AS id, subject, from_email, received, direction, gist, rule_level "
        "FROM project_messages WHERE project_id=? "
        "ORDER BY COALESCE(received, filed_at) DESC LIMIT ?",
        (pid, max_messages))])
    events = [dict(r) for r in conn.execute(
        "SELECT ts, kind, text FROM project_events WHERE project_id=? "
        "ORDER BY ts DESC, id DESC LIMIT ?", (pid, max_events))]
    children = [dict(r) for r in conn.execute(
        "SELECT id, name, status FROM projects WHERE parent_id=?", (pid,))]
    links = [dict(r) for r in conn.execute(
        "SELECT url, title FROM project_links WHERE project_id=? "
        "ORDER BY added_at", (pid,))]
    try:
        files = list_files(conn, project=pid, limit=max_files)
    except sqlite3.OperationalError:
        files = []  # a connection opened before the files table

    lines = [f"# {d['name']} ({d['domain']}"
             + (f", {d['kind']}" if d.get("kind") else "") + ")"]
    if d.get("parent_id"):
        lines.append(f"Part of: {d['parent_id']}")
    if children:
        lines.append("Children: " + ", ".join(
            f"{c['id']}{'' if c['status'] == 'active' else ' [' + c['status'] + ']'}"
            for c in children))
    if d.get("summary"):
        lines += ["", d["summary"].strip()]
    if d.get("instructions"):
        lines += ["", "Operating notes for this project (follow these):",
                  d["instructions"].strip()]
    if d.get("next_actions"):
        lines += ["", "Next: " + d["next_actions"].strip()]
    if links:
        lines += ["", "Links:"]
        lines += [f"- {li['title'] or li['url']}: {li['url']}" for li in links]
    if people:
        lines += ["", "People:"]
        for p in people:
            bits = [p.get("name") or p["email"]]
            if p.get("role_in_project"):
                bits.append(p["role_in_project"])
            if p.get("org"):
                bits.append(p["org"])
            line = "- " + ", ".join(bits)
            if p.get("person_notes"):
                line += f" ({p['person_notes']})"
            if p.get("tone"):
                line += f" [voice: {p['tone']}]"
            lines.append(line)
    if open_items:
        lines += ["", "Open ledger items:"]
        for o in open_items:
            dl = f" (due {o['deadline']})" if o.get("deadline") else ""
            lines.append(f"- {o['id']}: {(o.get('description') or '')[:100]}{dl}")
    if events:
        lines += ["", "Journal:"]
        for e in reversed(events):
            lines.append(f"- {e['ts'][:10]} [{e['kind']}] {e['text'][:140]}")
    if messages:
        lines += ["", "Recent mail:"]
        for m in messages:
            arrow = "<-" if m["direction"] == "in" else "->"
            lines.append(f"- {str(m['received'])[:10]} {arrow} "
                         f"{m['from_email']}: {m['subject'][:70]}"
                         + (f" — {m['gist'][:90]}" if m["gist"] else ""))
    if files:
        lines += ["", "Files the user dropped (read one at its path):"]
        lines += [file_line(f) for f in files]
    return {"project": pid, "brief": "\n".join(lines),
            "people": people, "open_items": open_items,
            "events": events, "messages": messages, "links": links, "files": files}


def cmd_pack(args) -> int:
    pack = build_pack(args.project, max_messages=args.max_messages)
    if pack is None:
        return _err(f"no project {args.project}")
    return _out(pack)


def alias_weight(alias: str) -> int:
    """What one alias hit scores. A name, an acronym, a number or a
    phrase (`Northwind`, `ORION`, `4417`, `foundation repair`) names the
    project: 3, the floor every caller places on. One lowercase word
    (`foundation`, `settlement`) is a common word that turns up in
    unrelated mail (a science foundation, a court settlement): 2, so it
    places an item only with a second signal."""
    return 2 if alias.isalpha() and alias.islower() else 3


# Words that say what kind of work a project is, never which one: a
# project named "Project and proposal" would otherwise claim every text
# about any project or proposal. A plural counts as its singular.
GENERIC_WORDS = frozenset("""
    project proposal research researcher workshop network review meeting
    engagement program programme committee group working center centre
    advising advisor advisory award grant team plan planning study course
    class seminar initiative collaboration partnership application submission
    report paper campaign effort work task support update call session
    service office development activity matter general misc other
""".split())

# A name word that this many open projects' names share names none of
# them; 0 turns the count off.
SHARED_NAME_WORD = 4


def _words(text: str) -> list[str]:
    return [t for t in re.split(r"\W+", (text or "").lower()) if t]


def _name_words(name: str) -> list[str]:
    """The words of a project name the matcher reads: four letters or more."""
    return [t for t in _words(name) if len(t) >= 4]


def _is_generic(word: str) -> bool:
    return word in GENERIC_WORDS or (word.endswith("s") and word[:-1] in GENERIC_WORDS)


def generic_name_words(names) -> set[str]:
    """The name words that tell no project apart: GENERIC_WORDS (and
    their plurals), and any word SHARED_NAME_WORD or more of `names` share
    (a word in four project names belongs to none of them)."""
    df: dict[str, int] = {}
    for n in names:
        for t in set(_name_words(n)):
            df[t] = df.get(t, 0) + 1
    return {t for t, k in df.items()
            if _is_generic(t) or (SHARED_NAME_WORD and k >= SHARED_NAME_WORD)}


def match_projects(text: str, conn=None) -> list:
    """Deterministic project lookup for dispatch injection: name words,
    aliases, the project id, and member names/emails, scored. Returns
    [{id, score, by}], best first; `by` names the kinds of evidence
    (alias, name, id, member), so a caller can tell a match that rests on
    name words alone (name_only).

    The full name (every name word of four letters or more) in the text
    scores 3 when one of its words is distinctive (generic_name_words);
    two distinctive name words score 2; generic words alone score
    nothing. A name with no distinctive word ("Project and proposal")
    places by its aliases, id and people only. The id counts as a phrase
    (`lab-210` reads `lab 210`); a one-word id never counts inside
    another word (`ridges` in "bridges"), a hyphenated one does (`ms-geo`
    in "MS-GEOX")."""
    conn = conn or _get_db()
    raw = (text or "").lower()
    hay = " " + " ".join(_words(raw)) + " "
    scores: dict = {}
    kinds: dict = {}

    def bump(pid, n, kind):
        scores[pid] = scores.get(pid, 0) + n
        kinds.setdefault(pid, set()).add(kind)

    rows = [r for r in conn.execute("SELECT id,name,aliases,status FROM projects")
            if r["status"] != "closed"]
    generic = generic_name_words(r["name"] for r in rows)
    for r in rows:
        for alias in filter(None, (a.strip() for a in (r["aliases"] or "").split(","))):
            if f" {alias.lower()} " in hay:
                bump(r["id"], alias_weight(alias), "alias")
        words = list(dict.fromkeys(_name_words(r["name"])))
        hit = [t for t in words if f" {t} " in hay]
        distinct = [t for t in hit if t not in generic]
        if words and len(hit) == len(words) and distinct:
            bump(r["id"], 3, "name")
        elif len(distinct) >= 2:
            bump(r["id"], 2, "name")
        if f" {' '.join(_words(r['id']))} " in hay or ("-" in r["id"] and r["id"] in raw):
            bump(r["id"], 3, "id")
    for r in conn.execute(
            "SELECT pp.project_id, pp.email, p.name FROM project_people pp "
            "LEFT JOIN people p ON p.email=pp.email"):
        if r["email"] and r["email"] in raw:
            bump(r["project_id"], 2, "member")
        last = (r["name"] or "").split()[-1].lower() if r["name"] else ""
        if len(last) >= 4 and f" {last} " in hay:
            bump(r["project_id"], 1, "member")
    return sorted(({"id": k, "score": v, "by": sorted(kinds[k])} for k, v in scores.items()),
                  key=lambda x: -x["score"])


def name_only(hit: dict) -> bool:
    """A match_projects hit that rests on name words alone."""
    return list(hit.get("by") or []) == ["name"]


TRACE = 1   # the least word score that confirms the mail tagger's call


def checked_call(call: str | None, hits: list) -> list | None:
    """The mail tagger's project call on an item (mail_tagger.call_for)
    checked against the item's word match (`hits`, match_projects).
    [call] when the words show any trace of that project (a member, two
    name words, an alias: a score of TRACE or more); [] when they show
    none, or when the tagger named no project; None when the tagger made
    no call (Gmail, a row from chat, the tagger off), and the word match
    decides alone. The model reads the whole message and the words keep
    it honest: a call the words do not echo is most often a guess."""
    if call is None:
        return None
    if call and any(h["id"] == call and h["score"] >= TRACE for h in hits):
        return [call]
    return []


def suggest_projects(text: str, conn=None, limit: int = 3) -> list:
    """Fuzzy candidates for a project the user named loosely: a guessed id,
    a nickname, a misspelling, a fragment of the name. The strict matcher's
    hits rank first; then token overlap (whole tokens and prefixes) and
    difflib similarity against ids, names and aliases. Closed projects are
    skipped. Returns [{id, name, status, score}], best first, at most
    `limit`. An empty list means nothing is close enough to offer."""
    import difflib
    conn = conn or _get_db()
    q = (text or "").strip().lower()
    if not q:
        return []
    q_tokens = {t for t in re.split(r"\W+", q) if len(t) >= 3}
    strict = {h["id"]: h["score"] for h in match_projects(q, conn)}
    out = []
    for r in conn.execute("SELECT id,name,aliases,status FROM projects "
                          "WHERE status != 'closed'"):
        cands = [r["id"], r["name"]] + [a.strip() for a in (r["aliases"] or "").split(",")
                                        if a.strip()]
        best = 0.0
        for c in cands:
            cl = c.lower()
            # whole-string similarity counts only when it is real; below
            # 0.7 difflib pairs almost anything with anything
            ratio = difflib.SequenceMatcher(None, q, cl).ratio()
            ratio = ratio if ratio >= 0.7 else 0.0
            toks = {t for t in re.split(r"\W+", cl) if len(t) >= 3}
            overlap = (len(q_tokens & toks) / len(q_tokens)) if q_tokens else 0.0
            # a token that extends another (fire / fires, foundation /
            # foundations): both at least four letters, and the short one
            # at least half the long one, so "sab" never claims "sabbatical"
            prefixes = sum(1 for a in q_tokens if any(
                a != b and min(len(a), len(b)) >= 4
                and min(len(a), len(b)) * 2 >= max(len(a), len(b))
                and (a.startswith(b) or b.startswith(a)) for b in toks))
            prefix = (prefixes / len(q_tokens)) if q_tokens else 0.0
            best = max(best, ratio, overlap, 0.8 * prefix)
        score = best + 0.5 * strict.get(r["id"], 0)
        if score >= 0.5:
            out.append({"id": r["id"], "name": r["name"], "status": r["status"],
                        "score": round(score, 3)})
    out.sort(key=lambda x: (-x["score"], x["id"]))
    return out[:limit]


def list_active(conn=None) -> list:
    """[{id, name}] for every active project, by name. The room picker's
    menu."""
    conn = conn or _get_db()
    return [{"id": r["id"], "name": r["name"]} for r in conn.execute(
        "SELECT id,name FROM projects WHERE status='active' "
        "ORDER BY name COLLATE NOCASE")]


def cmd_match(args) -> int:
    return _out(match_projects(args.text))


def cmd_suggest(args) -> int:
    return _out(suggest_projects(args.text, limit=args.limit))


def explain_placement(conn, ledger_id: str) -> dict | None:
    """Which projects (and so which rooms) the briefing gives a ledger row,
    and why, in one sentence a room turn can tell the owner
    (briefing_rooms.placement). None when there is no such row. Run by
    the EA, it cannot read the mail sorter's (mail_tagger) calls, which
    only the owner's processes read; `sorter_calls_read` says so."""
    try:
        import briefing_rooms as _br
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import briefing_rooms as _br
    row = conn.execute("SELECT * FROM ledger WHERE id=?", (ledger_id,)).fetchone()
    if not row:
        return None
    try:
        idx = _br.index(conn)
    except Exception:  # the mail sorter's log, which only the owner reads
        idx = _br.index(conn, {"messages": {}, "conversations": {}})
    item = {"ledger_id": row["id"], "conversation_id": row["conversation_id"] or "",
            "title": row["description"] or "", "summary": row["notes"] or ""}
    got = _br.placement(item, idx, conn)
    pids, hits = got["projects"], got.get("hits") or []
    names = ", ".join(pids)
    linked_by = link_history(conn, ledger_id)
    guess = got["by"] == "link" and pids and all(
        (linked_by.get(p) or {}).get("source") == GUESS for p in pids)
    why = {
        "link": f"It is linked to {names}." + (
            " The link is a guess made when the row came in (the mail sorter's call and the "
            "row's words agree, or its words name the project); it shows the project and "
            "changes nothing else." if guess else ""),
        "thread": f"Its mail thread is filed under {names}.",
        "loose": "The owner marked it as no project's, so no room gets it.",
        "tagger": (f"The mail sorter put its mail under {got.get('call')}, and its words "
                   f"show that project too." if pids else
                   "The mail sorter put its mail under no project, or its words do not "
                   "show the project the sorter named, so no room gets it."),
        "words": f"It has no link. Its words match {names}: " + "; ".join(
            f"{h['id']} by {' and '.join(h.get('by') or ['words'])}, score {h['score']}"
            for h in hits if h["id"] in pids) + ".",
        "none": ("It has no link, and its words match two projects equally only by "
                 "their names, so no room gets it." if got.get("tie") else
                 "It has no link, and its words name no project clearly, so no room gets it."),
    }[got["by"]]
    return {"ledger_id": ledger_id, "description": row["description"] or "",
            "projects": pids, "by": got["by"], "why": why, "linked_by": linked_by,
            "word_matches": [{k: h.get(k) for k in ("id", "score", "by")} for h in hits[:4]],
            "sorter_calls_read": bool((idx.get("votes") or {}).get("messages")),
            "fix": ("project_store.py move-ledger --ledger-id <id> --project <project or none> "
                    "--quote \"<the owner's words>\"")}


def cmd_placement(args) -> int:
    out = explain_placement(_get_db(), args.ledger_id)
    if out is None:
        return _err(f"no ledger row {args.ledger_id}")
    return _out(out)


def index_brief(conn=None, max_chars: int = 3200, status: str = "active") -> str:
    """Every project on one screen: the cross-project awareness a room
    scoped to ONE project otherwise lacks. One line per project, by
    domain, with its parent, open-item count and next action, so the EA
    in one room can say the work belongs to another project and file it
    there. Cut at `max_chars` on a line boundary."""
    conn = conn or _get_db()
    rows = [dict(r) for r in conn.execute(
        "SELECT id,name,domain,status,parent_id,COALESCE(horizon,'project') AS horizon,"
        "substr(COALESCE(next_actions,''),1,70) AS next_actions "
        "FROM projects WHERE status=? ORDER BY domain,name", (status,))]
    counts: dict = {}
    try:
        for r in conn.execute(
                "SELECT pl.project_id, COUNT(*) AS n FROM project_ledger pl "
                "JOIN ledger l ON l.id=pl.ledger_id "
                "WHERE l.status NOT IN ('completed','closed') GROUP BY pl.project_id"):
            counts[r["project_id"]] = r["n"]
    except sqlite3.OperationalError:
        pass
    lines = [f"PROJECT INDEX ({len(rows)} {status}; id | name | open items | next):"]
    domain = None
    for r in rows:
        if r["domain"] != domain:
            domain = r["domain"]
            lines.append(f"[{domain}]")
        parent = f" (under {r['parent_id']})" if r.get("parent_id") else ""
        hz = f" [{r['horizon']}]" if r.get("horizon") and r["horizon"] != "project" else ""
        nxt = f" | next: {r['next_actions']}" if r.get("next_actions") else ""
        lines.append(f"- {r['id']} | {r['name'][:60]}{hz}{parent} | {counts.get(r['id'], 0)} open{nxt}")
    out: list[str] = []
    size = 0
    for ln in lines:
        if size + len(ln) + 1 > max_chars:
            out.append("- ... (cut; `project_store.py index` for the rest)")
            break
        out.append(ln)
        size += len(ln) + 1
    return "\n".join(out)


def dormancy_candidates(conn=None, days: int = 30) -> list[dict]:
    """Active projects of horizon `project` with no open ledger items and
    no activity within `days`. Activity is a journal entry that is not
    bookkeeping (room opened, dormancy set), a filed message, or a ledger
    item touched; a project with none of those counts from its creation.
    Areas and goals are never candidates."""
    conn = conn or _get_db()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = [dict(r) for r in conn.execute(
        "SELECT id,name,domain,created_at,COALESCE(horizon,'project') AS horizon "
        "FROM projects WHERE status='active' ORDER BY domain,name")]
    out: list[dict] = []
    for r in rows:
        if r["horizon"] != "project":
            continue
        try:
            open_n = conn.execute(
                "SELECT COUNT(*) FROM project_ledger pl JOIN ledger l ON l.id=pl.ledger_id "
                "WHERE pl.project_id=? AND l.status NOT IN ('completed','closed')",
                (r["id"],)).fetchone()[0]
            last_item = conn.execute(
                "SELECT MAX(l.updated_at) FROM project_ledger pl JOIN ledger l ON l.id=pl.ledger_id "
                "WHERE pl.project_id=?", (r["id"],)).fetchone()[0] or ""
        except sqlite3.OperationalError:
            open_n, last_item = 0, ""
        if open_n:
            continue
        last_event = conn.execute(
            "SELECT MAX(ts) FROM project_events WHERE project_id=? AND kind!='note' "
            "OR (project_id=? AND kind='note' AND text NOT LIKE 'Slack channel %' "
            "AND text NOT LIKE 'set dormant by%')",
            (r["id"], r["id"])).fetchone()[0] or ""
        last_msg = conn.execute(
            "SELECT MAX(received) FROM project_messages WHERE project_id=?", (r["id"],)).fetchone()[0] or ""
        last = max(x for x in (last_event, last_msg, last_item, r["created_at"] or ""))
        if last >= cutoff:
            continue
        out.append({"id": r["id"], "name": r["name"], "domain": r["domain"],
                    "last_activity": last[:10], "open_items": 0})
    return out


def cmd_dormancy_scan(args) -> int:
    conn = _get_db()
    cands = dormancy_candidates(conn, days=args.days)
    if args.apply:
        now = _now()
        for c in cands:
            conn.execute("UPDATE projects SET status='dormant', updated_at=? WHERE id=?", (now, c["id"]))
            conn.execute("INSERT INTO project_events (project_id,ts,kind,text) VALUES (?,?,?,?)",
                         (c["id"], now, "note",
                          f"set dormant by the dormancy scan: no open items and no activity "
                          f"since {c['last_activity']} ({args.days}-day rule); "
                          f"`update-project --status active` revives it"))
        conn.commit()
    return _out({"days": args.days, "applied": bool(args.apply), "candidates": cands})


def cmd_index(args) -> int:
    print(index_brief(max_chars=args.max_chars, status=args.status))
    return 0


def cmd_add_link(args) -> int:
    conn = _get_db()
    if not _project(conn, args.project):
        return _err(f"no project {args.project}")
    put_link(conn, args.project, args.url, args.title or "")
    conn.commit()
    return _out({"ok": True, "action": "linked", "url": args.url})


def cmd_remove_link(args) -> int:
    conn = _get_db()
    conn.execute("DELETE FROM project_links WHERE project_id=? AND url=?",
                 (args.project, args.url))
    conn.commit()
    return _out({"ok": True, "action": "unlinked"})


# ── Entity-level auto-merge ─────────────────────────────────────────────
# Multiple open items about one underlying matter (a ticket, a
# manuscript, an award) arrive as separate emails and become separate
# items. The scan groups OPEN items whose descriptions share an entity
# token and records a view-level aggregation: ledger entries are never
# touched, the merge is a row that surfaces (loudly) in the briefing and
# App Home and can be undone with one command. False positives are
# managed by that visibility, not by silence.

ENTITY_RE = re.compile(
    r"\b((?:[A-Z]{2,8}-\d{2,6}(?:-\d{2,6})+"  # JRNL-2026-0001, XR-26-0001
    r"|[A-Z]{2,8}-?\d{5,10})"                 # CIS123456, DA-123456789
    r"(?:\.R\d+)?)\b")
_ENTITY_BLOCKLIST = {"COVID19", "COVID-19"}


def extract_entities(text: str) -> set:
    return {m.group(1) for m in ENTITY_RE.finditer(text or "")
            if m.group(1) not in _ENTITY_BLOCKLIST}


def auto_merge_scan(conn=None) -> list:
    """Group open ledger items by shared entity token; record NEW merges.

    Primary = the project-filed item if exactly one group member is
    filed (a firm link: the intake rule's guess never steers a merge),
    else the oldest. Groups spanning two different projects are
    skipped (ambiguous). Groups larger than 5 are skipped (a token that
    common is probably not an entity). Returns the merges created THIS
    call: [{entity, primary_id, merged_ids}]."""
    conn = conn or _get_db()
    try:
        rows = conn.execute(
            "SELECT id, description, created_at FROM ledger "
            "WHERE status NOT IN ('completed','closed') "
            "AND id NOT IN (SELECT merged_id FROM item_merges)").fetchall()
    except sqlite3.OperationalError:
        return []
    filed = {lid: pid for pid, lid in firm_links(conn)}
    groups: dict = {}
    for r in rows:
        for ent in extract_entities(r["description"] or ""):
            groups.setdefault(ent, []).append(r)
    created = []
    for ent, members in groups.items():
        if not 2 <= len(members) <= 5:
            continue
        projects = {filed[m["id"]] for m in members if m["id"] in filed}
        if len(projects) > 1:
            continue
        vetoed = {r["merged_id"] for r in conn.execute(
            "SELECT merged_id FROM merge_vetoes WHERE entity=?", (ent,))}
        if any(m["id"] in vetoed for m in members):
            continue  # a human said no to this grouping; never redo it
        # A purpose-built item (plugin or hand-created id) outranks an
        # auto-captured email item, so the merge never hides the deliberate
        # row under a generic capture. Order: the single filed member, else
        # a purpose-built member, else the oldest.
        filed_members = [m for m in members if m["id"] in filed]
        auto_re = re.compile(r"^(response|priority|thread|sched)-")
        purpose = [m for m in members if not auto_re.match(m["id"])]
        if len(filed_members) == 1:
            primary = filed_members[0]
        elif len(purpose) >= 1:
            primary = min(purpose, key=lambda m: m["created_at"] or "z")
        else:
            primary = min(members, key=lambda m: m["created_at"] or "z")
        merged_ids = []
        for m in members:
            if m["id"] == primary["id"]:
                continue
            conn.execute(
                "INSERT OR IGNORE INTO item_merges (merged_id, primary_id, "
                "entity, merged_at, auto) VALUES (?,?,?,?,1)",
                (m["id"], primary["id"], ent, _now()))
            if conn.execute("SELECT changes()").fetchone()[0]:
                merged_ids.append(m["id"])
        if merged_ids:
            created.append({"entity": ent, "primary_id": primary["id"],
                            "primary_desc": (primary["description"] or "")[:90],
                            "merged_ids": merged_ids})
    conn.commit()
    return created


def merged_into(conn=None) -> dict:
    """merged_id -> primary_id for every merge whose primary row is still
    open (a plugin's row too): the primary carries the item, so a reader
    of open work shows the primary, never the merged row as well."""
    conn = conn or _get_db()
    try:
        return {r["merged_id"]: r["primary_id"] for r in conn.execute(
            "SELECT m.merged_id, m.primary_id FROM item_merges m JOIN ledger p "
            "ON p.id = m.primary_id WHERE p.status NOT IN ('completed', 'closed')")}
    except sqlite3.OperationalError:
        return {}


def merge_info_for(conn=None) -> dict:
    """primary_id -> {entity, count} for rendering aggregation badges."""
    conn = conn or _get_db()
    out: dict = {}
    for r in conn.execute(
            "SELECT primary_id, entity, COUNT(*) AS n FROM item_merges "
            "GROUP BY primary_id, entity"):
        out[r["primary_id"]] = {"entity": r["entity"], "count": r["n"]}
    return out


def cmd_auto_merge(args) -> int:
    return _out(auto_merge_scan())


def cmd_merges(args) -> int:
    conn = _get_db()
    return _out([dict(r) for r in conn.execute(
        "SELECT * FROM item_merges ORDER BY merged_at DESC")])


# A merge someone made (merge_items): the owner's, or the assistant's on his
# word. Its `entity` names who; `auto` is 0. Undone by unmerge, as an
# automatic one is.
MERGE_BY = ("owner", "assistant")


def _merge_event(conn, ledger_id: str, kind: str, actor: str, evidence: dict) -> None:
    try:
        try:
            import closure as _closure
        except ModuleNotFoundError:  # imported as preprocessor.<mod>
            from preprocessor import closure as _closure
        _closure.record_event(conn, ledger_id, kind, actor=actor or "cli", evidence=evidence)
    except Exception as e:
        print(f"NOTE: the {kind} event of {ledger_id} is not in the ledger events: {e}",
              file=sys.stderr)


def merge_items(conn, merged_id: str, primary_id: str, *, by: str = "", actor: str = "",
                quote: str = "") -> dict:
    """One item of two rows: `merged_id` (the newer chain's row) joins
    `primary_id`, an open row, as an automatic merge does (item_merges:
    the readers of open work show the primary for both). It records who
    (`by`: the owner, or the assistant on his word; link_source() when
    none is named) and writes one `merged` ledger event on the merged row,
    so a later measurement counts it. Refused, with nothing written, for a
    row that is not there, a row merged already, a primary that is closed
    or merged itself, or a pair that would loop. The caller commits."""
    by = by if by in MERGE_BY else link_source(by)
    if not merged_id or not primary_id or merged_id == primary_id:
        return {"ok": False, "error": "a merge names two different rows"}
    got = {r["id"]: r for r in conn.execute(
        "SELECT id, status FROM ledger WHERE id IN (?, ?)", (merged_id, primary_id))}
    if merged_id not in got or primary_id not in got:
        return {"ok": False, "error": "no such row"}
    if got[primary_id]["status"] in ("completed", "closed"):
        return {"ok": False, "error": f"{primary_id} is closed: merge into an open row"}
    merges = {r["merged_id"]: r["primary_id"] for r in conn.execute(
        "SELECT merged_id, primary_id FROM item_merges")}
    if merged_id in merges:
        return {"ok": False, "error": f"{merged_id} is merged already: unmerge it first"}
    if primary_id in merges:
        return {"ok": False, "error": f"{primary_id} is merged into another row: merge into that one"}
    conn.execute("INSERT INTO item_merges (merged_id, primary_id, entity, merged_at, auto) "
                 "VALUES (?,?,?,?,0)", (merged_id, primary_id, by, _now()))
    _merge_event(conn, merged_id, "merged", actor,
                 {"into": primary_id, "by": by, **({"quote": quote[:300]} if quote else {})})
    return {"ok": True, "action": "merged", "ledger_id": merged_id, "into": primary_id, "by": by}


def unmerge_item(conn, ledger_id: str, *, actor: str = "") -> dict:
    """Undo a merge: the row stands alone again, and the veto keeps any
    scan from making that merge again. One `unmerged` event when a merge
    was there. The caller commits."""
    rows = conn.execute("SELECT primary_id, entity FROM item_merges WHERE merged_id=?",
                        (ledger_id,)).fetchall()
    # Persist the human veto: the scan must never redo a rejected merge.
    for r in rows:
        conn.execute("INSERT OR IGNORE INTO merge_vetoes (merged_id, entity, "
                     "vetoed_at) VALUES (?,?,?)",
                     (ledger_id, r["entity"], _now()))
    conn.execute("DELETE FROM item_merges WHERE merged_id=?", (ledger_id,))
    if rows:
        try:
            try:
                import closure as _closure
            except ModuleNotFoundError:  # imported as preprocessor.<mod>
                from preprocessor import closure as _closure
            _closure.withdraw_merged_proposal(conn, ledger_id)
        except Exception as e:
            print(f"NOTE: the close proposal of {ledger_id} was not withdrawn: {e}",
                  file=sys.stderr)
        _merge_event(conn, ledger_id, "unmerged", actor,
                     {"from": rows[0]["primary_id"], "entity": rows[0]["entity"]})
    return {"ok": True, "action": "unmerged", "ledger_id": ledger_id}


def cmd_merge(args) -> int:
    conn = _get_db()
    out = merge_items(conn, args.ledger_id, args.into, by=args.by or "",
                      actor=args.actor or "cli", quote=args.quote or "")
    if not out.get("ok"):
        return _err(out.get("error") or "not merged")
    conn.commit()
    return _out(out)


def cmd_same_matter(args) -> int:
    """The answer to a row's "may belong with" offer (same_matter.answer):
    same, the row joins the offer's row; apart, they stay two."""
    try:
        import same_matter
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import same_matter
    conn = _get_db()
    out = same_matter.answer(conn, args.ledger_id, args.said, actor=args.actor or "cli",
                             surface=args.surface or "")
    if not out.get("ok"):
        return _err(out.get("error") or "not answered")
    conn.commit()
    return _out(out)


def cmd_unmerge(args) -> int:
    conn = _get_db()
    out = unmerge_item(conn, args.ledger_id, actor=getattr(args, "actor", "") or "cli")
    conn.commit()
    return _out(out)


def cmd_loose(args) -> int:
    """Mark / unmark ledger items as deliberately project-less. The
    dashboard's unfiled tray shows only items that are NEITHER filed NOR
    loose, so triage converges to empty."""
    conn = _get_db()
    if args.mark:
        mark_loose(conn, args.mark)
        conn.commit()
        return _out({"ok": True, "action": "loose", "ledger_id": args.mark})
    if args.unmark:
        conn.execute("DELETE FROM loose_ledger WHERE ledger_id=?",
                     (args.unmark,))
        conn.commit()
        return _out({"ok": True, "action": "unloose", "ledger_id": args.unmark})
    return _out([r["ledger_id"] for r in
                 conn.execute("SELECT ledger_id FROM loose_ledger")])


# ── Entry point ─────────────────────────────────────────────────────────

def main() -> int:
    ap = argparse.ArgumentParser(description="EA project store", allow_abbrev=False)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("add-project", allow_abbrev=False)
    p.add_argument("--id", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--domain", required=True)
    p.add_argument("--kind")
    p.add_argument("--status", default="active")
    p.add_argument("--horizon", default="project", choices=HORIZONS,
                   help="project (has an end), area (standing responsibility), goal (long-term direction)")
    p.add_argument("--parent")
    p.add_argument("--summary")
    p.add_argument("--next-actions", dest="next_actions")
    p.add_argument("--aliases", help="comma-separated match aliases; one lowercase "
                   "word is a common word and needs a second signal to place mail")
    p.set_defaults(func=cmd_add_project)

    p = sub.add_parser("update-project", allow_abbrev=False)
    p.add_argument("--id", required=True)
    for f in ("--name", "--domain", "--kind", "--status", "--parent",
              "--summary", "--aliases", "--instructions"):
        p.add_argument(f)
    p.add_argument("--horizon", choices=HORIZONS)
    p.add_argument("--next-actions", dest="next_actions")
    p.set_defaults(func=cmd_update_project)

    p = sub.add_parser("dormancy-scan",
                       help="projects (horizon project) with no open items and no activity for --days",
                       allow_abbrev=False)
    p.add_argument("--days", type=int, default=30)
    p.add_argument("--apply", action="store_true", help="set them dormant and journal it")
    p.set_defaults(func=cmd_dormancy_scan)

    p = sub.add_parser("add-link", allow_abbrev=False)
    p.add_argument("--project", required=True)
    p.add_argument("--url", required=True)
    p.add_argument("--title")
    p.set_defaults(func=cmd_add_link)

    p = sub.add_parser("remove-link", allow_abbrev=False)
    p.add_argument("--project", required=True)
    p.add_argument("--url", required=True)
    p.set_defaults(func=cmd_remove_link)

    p = sub.add_parser("add-person", allow_abbrev=False)
    p.add_argument("--email", required=True)
    for f in ("--name", "--org", "--role", "--notes", "--aliases"):
        p.add_argument(f)
    p.set_defaults(func=cmd_add_person)

    p = sub.add_parser("link-person", allow_abbrev=False)
    p.add_argument("--project", required=True)
    p.add_argument("--email", required=True)
    p.add_argument("--role")
    p.add_argument("--note")
    p.set_defaults(func=cmd_link_person)

    p = sub.add_parser("link-ledger", allow_abbrev=False)
    p.add_argument("--project", required=True)
    p.add_argument("--ledger-id", dest="ledger_id", required=True)
    p.set_defaults(func=cmd_link_ledger)

    p = sub.add_parser("unlink-ledger", allow_abbrev=False)
    p.add_argument("--project", required=True)
    p.add_argument("--ledger-id", dest="ledger_id", required=True)
    p.set_defaults(func=cmd_unlink_ledger)

    p = sub.add_parser("move-ledger", allow_abbrev=False,
                       help="place a ledger row in one project (or none), dropping its other links")
    p.add_argument("--ledger-id", dest="ledger_id", required=True)
    p.add_argument("--project", required=True, help="the project it belongs to, or none")
    p.add_argument("--quote", help="the owner's words that asked for the move")
    p.set_defaults(func=cmd_move_ledger)

    p = sub.add_parser("placement", allow_abbrev=False,
                       help="which project rooms a ledger row goes to, and why")
    p.add_argument("--ledger-id", dest="ledger_id", required=True)
    p.set_defaults(func=cmd_placement)

    p = sub.add_parser("file-message", allow_abbrev=False)
    p.add_argument("--project", required=True)
    p.add_argument("--message-id", dest="message_id")
    p.add_argument("--conversation-id", dest="conversation_id")
    p.add_argument("--subject")
    p.add_argument("--from", dest="from_email")
    p.add_argument("--received")
    p.add_argument("--direction", choices=("in", "out"), default="in")
    p.add_argument("--gist")
    p.set_defaults(func=cmd_file_message)

    p = sub.add_parser("journal", allow_abbrev=False)
    p.add_argument("--project", required=True)
    p.add_argument("--text", required=True)
    p.add_argument("--kind", choices=("note", "decision", "milestone",
                                      "status"), default="note")
    p.add_argument("--file-id", dest="file_id", type=int,
                   help="the dropped file the entry was read from (`files` lists them)")
    p.set_defaults(func=cmd_journal)

    p = sub.add_parser("file-document", allow_abbrev=False,
                       help="record a file the user handed over, under a project or none")
    p.add_argument("--path", required=True)
    p.add_argument("--project", help="a project id, or none")
    p.add_argument("--name")
    p.add_argument("--kind", choices=("transcript", "document", "spreadsheet", "image",
                                      "unknown"))
    p.add_argument("--gist", help="one line: what it is")
    p.add_argument("--text-path", dest="text_path", help="its text, when kept apart")
    p.set_defaults(func=cmd_file_document)

    p = sub.add_parser("files", allow_abbrev=False,
                       help="the files the user dropped, newest first")
    p.add_argument("--project", help="one project's, or none for those with no project")
    p.add_argument("--since", help="received on or after YYYY-MM-DD")
    p.add_argument("--query", help="words in the name, the gist or the meeting")
    p.add_argument("--limit", type=int, default=20)
    p.set_defaults(func=cmd_files)

    p = sub.add_parser("move-file", allow_abbrev=False,
                       help="put a file, its journal entries and its ledger rows in another project")
    p.add_argument("--id", required=True, type=int)
    p.add_argument("--project", required=True, help="a project id, or none")
    p.add_argument("--quote", help="the owner's words that asked for the move")
    p.set_defaults(func=cmd_move_file)

    p = sub.add_parser("link-file", allow_abbrev=False,
                       help="name the calendar event a transcript belongs to")
    p.add_argument("--id", required=True, type=int)
    p.add_argument("--event-id", dest="event_id", required=True)
    p.add_argument("--event-title", dest="event_title")
    p.set_defaults(func=cmd_link_file)

    p = sub.add_parser("get", allow_abbrev=False)
    p.add_argument("--project", required=True)
    p.set_defaults(func=cmd_get)

    p = sub.add_parser("list", allow_abbrev=False)
    p.add_argument("--domain")
    p.add_argument("--status")
    p.add_argument("--parent")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("tree", allow_abbrev=False)
    p.set_defaults(func=cmd_tree)

    p = sub.add_parser("people", allow_abbrev=False)
    p.add_argument("--project")
    p.set_defaults(func=cmd_people)

    p = sub.add_parser("pack", allow_abbrev=False)
    p.add_argument("--project", required=True)
    p.add_argument("--max-messages", dest="max_messages", type=int, default=8)
    p.set_defaults(func=cmd_pack)

    p = sub.add_parser("match", allow_abbrev=False)
    p.add_argument("--text", required=True)
    p.set_defaults(func=cmd_match)

    p = sub.add_parser("suggest", help="fuzzy candidates for a loosely named project", allow_abbrev=False)
    p.add_argument("--text", required=True)
    p.add_argument("--limit", type=int, default=3)
    p.set_defaults(func=cmd_suggest)

    p = sub.add_parser("index", help="every project on one screen (cross-project awareness)", allow_abbrev=False)
    p.add_argument("--max-chars", type=int, default=3200)
    p.add_argument("--status", default="active")
    p.set_defaults(func=cmd_index)

    p = sub.add_parser("loose", allow_abbrev=False)
    p.add_argument("--mark")
    p.add_argument("--unmark")
    p.set_defaults(func=cmd_loose)

    p = sub.add_parser("auto-merge", allow_abbrev=False)
    p.set_defaults(func=cmd_auto_merge)

    p = sub.add_parser("merges", allow_abbrev=False)
    p.set_defaults(func=cmd_merges)

    p = sub.add_parser("merge", allow_abbrev=False,
                       help="one item of two rows: the newer chain's row joins an open row")
    p.add_argument("--ledger-id", dest="ledger_id", required=True)
    p.add_argument("--into", required=True)
    p.add_argument("--by", choices=MERGE_BY, help="whose call it is (default: as link sources)")
    p.add_argument("--quote", help="the owner's words, when he asked for it")
    p.add_argument("--actor")
    p.set_defaults(func=cmd_merge)

    p = sub.add_parser("same-matter", allow_abbrev=False,
                       help="answer a row's may-belong-with offer: same or apart")
    p.add_argument("--ledger-id", dest="ledger_id", required=True)
    p.add_argument("said", choices=("same", "apart"))
    p.add_argument("--actor")
    p.add_argument("--surface")
    p.set_defaults(func=cmd_same_matter)

    p = sub.add_parser("unmerge", allow_abbrev=False)
    p.add_argument("--ledger-id", dest="ledger_id", required=True)
    p.add_argument("--actor")
    p.set_defaults(func=cmd_unmerge)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
