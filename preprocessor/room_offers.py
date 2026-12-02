#!/usr/bin/env python3
"""Home asks the owner once whether to open a room for a new project
(docs/webchat.md, A room for a new project).

A room opens by itself only for a project made during a chat turn
(ea-chat-bot's _open_rooms_for_new_projects, after the turn). A project
made anywhere else (the ea-bot shell, a development session that starts the
resident's Claude, a cron lane, a plugin, a turn stopped or cut off before
its end) has no room, and nothing told the owner. Home lists each such
project as an item of kind `room` ("New project: <name>. Open a room for
it?") with two choices: Open a room, the bot's `open a channel for
<project>` path (home_items, Hooks.room), and Not now, kept in Home's own
store for good (Home.room_not_now).

Which projects Home offers a room (offers()):

  - status active and horizon `project`: an area or a goal is a standing
    part of the owner's work, and is not asked about;
  - no room in the registry (ea_channels), an archived one included: the
    owner or the hygiene pass closed it, and Open a room is not the way
    back;
  - a parent, where it names one, that is in the store and active: a part
    of a closed or dormant umbrella is an oddity, not new work;
  - made in the last `home.room_offer_days` days (OFFER_DAYS, a setting; 0
    asks about none). A store keeps older projects the owner runs without
    a room on purpose, so the first day of this offer is no flood of old
    ones, and an offer he leaves alone goes once the project is no longer
    new;
  - not one he said Not now to.

Home reads the projects (recent()) only where the install opens rooms
(the collaborator mode, the front end's rooms_on(), the bot's _rooms_on):
in the assistant mode there is no offer. Every read here is read-only; no
model is asked.
"""
from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger("chat.web.home")

# The days a new project with no room is offered one on Home: the default
# of the `home.room_offer_days` setting.
OFFER_DAYS = 14
# Home's own store keeps the owner's Not now under this name: {"not_now":
# {project id: when}}.
STORE = "room-offers"


def offer_days() -> int:
    """The `home.room_offer_days` setting in force, else OFFER_DAYS."""
    try:
        try:
            import preferences
        except ModuleNotFoundError:  # imported as preprocessor.room_offers
            from preprocessor import preferences
        return int(preferences.setting("home.room_offer_days", OFFER_DAYS).value)
    except Exception:
        return OFFER_DAYS


def _when(value: Any) -> float | None:
    """A store's UTC stamp ("2026-11-30T09:15:00Z") as epoch seconds."""
    try:
        d = datetime.fromisoformat(str(value or "").strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()


def offers(projects: list[dict] | None, not_now: dict | None, now: float,
           days: int | None = None) -> list[dict]:
    """The projects Home offers a room (the rule above), newest first:
    [{"id", "name", "created"}]. `projects` are recent()'s rows, `not_now`
    the projects the owner said Not now to (any container of ids), `days`
    the window (offer_days() when None)."""
    days = offer_days() if days is None else max(0, int(days))
    since = now - days * 86400
    said = set(not_now or ())
    out = []
    for p in projects or []:
        if not isinstance(p, dict):
            continue
        pid = str(p.get("id") or "")
        created = _when(p.get("created"))
        if not pid or pid in said or p.get("room") or created is None or created < since or not days:
            continue
        if p.get("status") != "active" or (p.get("horizon") or "project") != "project":
            continue
        if p.get("parent") and p.get("parent_status") != "active":
            continue
        out.append({"id": pid, "name": str(p.get("name") or "").strip() or pid, "created": created})
    out.sort(key=lambda o: -o["created"])
    return out


def recent(now: float, days: int | None = None, *, db_path=None, registry=None) -> list[dict]:
    """The projects made in the last `days` days (offer_days() when None),
    read-only, as offers() reads them: {"id", "name", "status", "horizon",
    "parent", "parent_status", "created", "room"} (`room`: the registry
    names a project room for it, archived or not). [] when there is no
    store, or it has no projects yet."""
    try:
        import ea_channels
        import ledger
        import project_store
    except ModuleNotFoundError:  # imported as preprocessor.room_offers
        from preprocessor import ea_channels, ledger, project_store
    days = offer_days() if days is None else max(0, int(days))
    path = Path(db_path or project_store.DB_PATH)
    if not days or not path.exists():
        return []
    since = datetime.fromtimestamp(now - days * 86400, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn = ledger.guarded_connect(path, read_only=True)
    try:
        conn.row_factory = sqlite3.Row
        rows = [dict(r) for r in conn.execute(
            "SELECT p.id, p.name, p.status, COALESCE(p.horizon, 'project') AS horizon, "
            "p.parent_id AS parent, q.status AS parent_status, p.created_at AS created "
            "FROM projects p LEFT JOIN projects q ON q.id = p.parent_id "
            "WHERE p.created_at >= ? ORDER BY p.created_at DESC", (since,))]
    except sqlite3.OperationalError as e:
        log.debug("home: no projects to offer a room: %s", e)
        return []
    finally:
        conn.close()
    roomed = set(ea_channels.by_project(registry))
    for r in rows:
        r["room"] = r["id"] in roomed
    return rows
