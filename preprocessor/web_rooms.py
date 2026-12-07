"""The project rooms as the web app shows them (docs/webchat.md, Home
beside the conversation): the web front end's room_projects and
project_hint.

- `projects()`: {room id: {"id", "name", "status", "domain"}}, each
  project room's project, read-only. A room counts as briefing_rooms.rooms counts it (bound to the
  project in the registry, not archived, and named the same in the owner's
  own record), so nothing the resident writes alone names a room's
  project. The app narrows Home to the project a colour picks.
- `hint(text)`: the room of the project a new topic's words name, by the
  same match and threshold the bot's turn uses to bring a project's pack
  in (_project_pack_for, preprocessor/chatbot/turn_prompt.py:
  project_store.match_projects, a
  best score of PACK_FLOOR or more). The app offers "Move this to
  <project>" under the reply; nothing moves by itself, and the turn itself
  is unchanged.

A store that cannot be read gives nothing (logged): no project on any
room, and no hint.
"""
from __future__ import annotations

import logging

log = logging.getLogger("chat.web.rooms")

# The least best score that brings a project in: _project_pack_for's.
PACK_FLOOR = 3


def _modules():
    try:
        import briefing_rooms
        import project_store
    except ModuleNotFoundError:  # imported as preprocessor.web_rooms
        from preprocessor import briefing_rooms, project_store
    return briefing_rooms, project_store


def projects() -> dict[str, dict]:
    """{room id: {"id": project id, "name": the project's name}} for each
    project room; {} when the rooms or the store cannot be read."""
    try:
        briefing_rooms, project_store = _modules()
        bound = briefing_rooms.rooms()
        if not bound:
            return {}
        conn = project_store._get_db()
        try:
            rows = {r["id"]: r for r in conn.execute("SELECT id, name, status, domain FROM projects")}
        finally:
            conn.close()
    except Exception as e:
        log.warning("rooms: the rooms' projects could not be read: %s", e)
        return {}
    return {v["channel"]: {"id": pid, "name": (rows[pid]["name"] if pid in rows else "") or pid,
                           "status": (rows[pid]["status"] if pid in rows else "") or "active",
                           "domain": (rows[pid]["domain"] if pid in rows else "") or ""} for pid, v in bound.items()}


def hint(text: str) -> dict | None:
    """{"channel", "project", "name"}: the room of the project the words
    name, at the pack's threshold; None for no match, a project with no
    room, or a store out of reach."""
    try:
        briefing_rooms, project_store = _modules()
        hits = project_store.match_projects(text or "")
        if not hits or hits[0]["score"] < PACK_FLOOR:
            return None
        room = briefing_rooms.rooms().get(hits[0]["id"])
        if not room:
            return None
        name = (projects().get(room["channel"]) or {}).get("name") or hits[0]["id"]
    except Exception as e:
        log.warning("rooms: no project hint: %s", e)
        return None
    return {"channel": room["channel"], "project": hits[0]["id"], "name": name}
