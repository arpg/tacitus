"""Rename a project and its room together: one function, two doors.

A project has three names. Its display name is the project store's `name`.
Its room's name is the chat room's own, which the room registry
(ea_channels) and the owner room record (owner_rooms) copy. Its id is the
key every table, folder, session and ledger link holds, and never changes.
rename() changes the first two as one, in the bot (an owner process):

  Door 1, the room menu. The owner renames a project room in the chat app
  (the web app's room menu, or Slack). The bot hears a channel_rename and
  calls rename() with the room's new name as he typed it; the display
  name follows (display_name_from_room).
  Door 2, chat. The assistant cannot rename a room. It stages
  ~/.ea/state/pending-rename.json, {"project": "<id>", "name": "<new
  name>"}; after the turn the bot calls rename() and posts one line.
  `project_store.py update-project --name` on a project with a room is
  refused and names that file, so the assistant never changes one name
  alone.

The names. A room's name is the display name through ea_channels.slug, the
rule that names every new project room (room_name_for): "Harbor Survey
2027" is `ea-harbor-survey-2027`, cut to the chat app's room-name limit.
Door 1 goes the other way (display_name_from_room): it drops the `ea-`
prefix, reads a slug's dashes as spaces and keeps the case the current
display name gives a word ("ea-nsf-harbor-survey" with "NSF Harbor"
gives "NSF Harbor survey"); a name typed with spaces stays as typed; and a
room name that is only the current display name re-slugged keeps the
display name as it is.

Order and repair. Under one lock: the checks (a known project, a usable
name, no other room with the room name); then the intent goes to the
owner-private record (INTENTS) before anything changes; then the chat
room, the registry, the owner room record, the store's name (the old name
kept as an alias, a journal note) and the room's description; then the
intent goes. Each step leaves alone what is right already, so
finish_pending() (at the bot's start and each room hygiene tick) takes an
intent a stop left behind to its end, and a second rename to the same name
changes nothing. A name another room holds (the registry's, or the chat
app's RoomNameTaken) and a chat app that refuses the rename fail the whole
rename before the registry or the store change: nothing changed.

Only a room the owner room record names is renamed (the registry is
ea-bot space; `owned` is the bot's _owned_room). The words the owner reads
name the project and the room, never the id.
"""
from __future__ import annotations

import json
import logging
import re
import sys
import threading
import time
import unicodedata
from pathlib import Path

try:
    from . import brand, ea_channels, owner_rooms, owner_trust
except ImportError:  # run from preprocessor/
    import brand
    import ea_channels
    import owner_rooms
    import owner_trust

_BOTCORE = str(Path(__file__).resolve().parents[1] / "botcore")
if _BOTCORE not in sys.path:
    sys.path.insert(0, _BOTCORE)
from botcore.chat.base import ChatError, NotSupported, RoomNameTaken  # noqa: E402

INTENTS = "project-renames.json"
MAX_NAME_CHARS = 120
_LOCK = threading.Lock()
log = logging.getLogger("project_rename")

UNKNOWN_TEXT = ":x: I did not find that project. Nothing changed."
EMPTY_TEXT = ":x: The new name is empty. Nothing changed."
LONG_TEXT = f":x: The new name is too long. Use {MAX_NAME_CHARS} characters or fewer. Nothing changed."
BAD_TEXT = ":x: The new name has a character I cannot use. Nothing changed."
TAKEN_TEXT = ":x: Another room already has the name #{room}. Nothing changed. Choose a different name."
REFUSED_TEXT = ":x: The chat app did not accept the new room name. Nothing changed."
PARTIAL_TEXT = (":warning: The rename stopped before the end. "
                "I will finish it in the next 10 minutes.")
NOT_STARTED_TEXT = ":x: I could not start the rename. Nothing changed."


def _store():
    """The project store module, looked up at call time as the bot looks
    it up (`from preprocessor import project_store`)."""
    try:
        from . import project_store
    except ImportError:  # run from preprocessor/
        import project_store
    return project_store


def room_name_for(name: str, frontend) -> str:
    """The room name for a display name: the rule every new project room
    is named by (ea_channels.slug), cut to the chat app's limit."""
    limit = getattr(getattr(frontend, "limits", None), "room_name_chars", 0) or ea_channels.MAX_NAME
    return ea_channels.slug(name, max_len=limit)


def display_name_from_room(room: str, current: str) -> str:
    """The display name a room name gives (door 1). A room name that is the
    current display name re-slugged keeps it; one typed with spaces is the
    owner's words as typed (the `ea-` prefix dropped); a slug reads its
    dashes as spaces, each word in the case the current name gives it and
    the first letter capital."""
    room = " ".join((room or "").split()).lstrip("#").strip()
    if not room:
        return current
    if current and ea_channels.slug(room) == ea_channels.slug(current):
        return current
    words = room[len(ea_channels.NAME_PREFIX):] if room.lower().startswith(ea_channels.NAME_PREFIX) \
        else room
    words = words.strip(" -_")
    if not words:
        return current or room
    if " " in words or words != words.lower():
        return words
    known = {w.lower(): w for w in re.split(r"[\s\-_]+", current or "") if w}
    out = [known.get(w, w) for w in re.split(r"[\-_]+", words) if w]
    if not out:
        return current or room
    if out[0] == out[0].lower():
        out[0] = out[0][:1].upper() + out[0][1:]
    return " ".join(out)


def _clean(name) -> str:
    return " ".join(str(name or "").split()).strip()


def _name_problem(name: str) -> str:
    if not name:
        return EMPTY_TEXT
    if len(name) > MAX_NAME_CHARS:
        return LONG_TEXT
    if any(unicodedata.category(c)[0] == "C" for c in name):
        return BAD_TEXT
    return ""


# ── the owner-private intent record ──────────────────────────────────

def _intents_path() -> Path:
    return owner_trust.private_dir() / INTENTS


def pending() -> dict:
    """{project id: intent} a rename left unfinished; {} when there is
    none or the record fails the owner checks."""
    try:
        raw = owner_trust.read_owner_file(_intents_path())
    except FileNotFoundError:
        return {}
    except (OSError, owner_trust.OwnerTrustError):
        return {}
    try:
        doc = json.loads(raw or b"{}")
    except ValueError:
        return {}
    rows = doc.get("renames") if isinstance(doc, dict) else None
    return {str(k): dict(v) for k, v in (rows or {}).items() if isinstance(v, dict)}


def _edit_intents(fn) -> None:
    path = _intents_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)

    def apply(old: str):
        try:
            doc = json.loads(old or "{}")
        except ValueError:
            doc = {}
        rows = doc.get("renames") if isinstance(doc, dict) else None
        rows = dict(rows) if isinstance(rows, dict) else {}
        fn(rows)
        return json.dumps({"renames": rows}, indent=2, ensure_ascii=False) + "\n"

    owner_trust.update_owner_file(path, apply)


def _put_intent(project: str, intent: dict) -> None:
    _edit_intents(lambda rows: rows.__setitem__(project, intent))


def _drop_intent(project: str) -> None:
    """Forget the project's intent. A record that cannot be written keeps
    it: the next tick finds the rename done and drops it then."""
    try:
        if project in pending():
            _edit_intents(lambda rows: rows.pop(project, None))
    except Exception as e:
        log.warning("project rename: the intent of %s stays: %s", project, e)


# ── the one rename ───────────────────────────────────────────────────

def _result(ok: bool, text: str, *, changed: bool = False, project: str = "", name: str = "",
            room: str = "", room_name: str = "") -> dict:
    return {"ok": ok, "changed": changed, "text": text, "project": project, "name": name,
            "room": room, "room_name": room_name}


def _room_of(project: str, channel: str, owned) -> str:
    """The project's room: the channel a room rename names, else the first
    registered project room the owner room record names. '' for none."""
    if channel:
        return channel if owned(channel) else ""
    for cid in ea_channels.for_project(project):
        if owned(cid):
            return cid
    return ""


def _taken(room_name: str, cid: str) -> bool:
    """Another room (the registry's or the owner record's) has the name."""
    key = room_name.lower()
    rows = list(ea_channels.load().items())
    try:
        rows += list((owner_rooms.load() or {}).items())
    except Exception:
        pass
    return any(other != cid and str(row.get("name") or "").lower() == key for other, row in rows)


def _platform_name(frontend, cid: str) -> str:
    """The chat app's name for the room; '' when it cannot say."""
    try:
        info = frontend.channel_info(cid)
    except Exception:
        return ""
    return info.name if getattr(info, "exists", True) else ""


def _mention(frontend, cid: str, room_name: str) -> str:
    try:
        return frontend.mention(cid)
    except Exception:
        return f"#{room_name}"


def rename(project: str, name: str = "", *, frontend, room_name: str = "", channel: str = "",
           owned=None, source: str = "chat", old_name: str = "", lock=None,
           connect=None, repair: bool = False) -> dict:
    """Rename `project` to `name` and its room to match; see the module
    docstring. Door 1 (`source` "room") passes `channel` and the
    `room_name` the owner gave the room, which the chat app holds already
    (`name` empty: it follows the room); door 2 passes `name`. `repair`
    finishes an intent a stop left. Returns {"ok", "changed", "text",
    "project", "name", "room", "room_name"}; `text` is the one line for the
    owner. A step that raises leaves the intent for finish_pending and
    answers PARTIAL_TEXT."""
    owned = owned or (lambda cid: True)
    with (lock or _LOCK):
        project_store = _store()
        conn = (connect or project_store._get_db)()
        row = project_store._project(conn, project or "")
        if row is None:
            _drop_intent(project or "")
            return _result(False, UNKNOWN_TEXT)
        current = row["name"] or ""
        if channel and not owned(channel):
            # a room the bot does not serve for the owner: nothing follows it
            _drop_intent(project)
            return _result(False, UNKNOWN_TEXT, project=project)
        cid = _room_of(project, channel, owned)
        room_name = _clean(room_name).lstrip("#")
        if not _clean(name) and room_name:
            name = display_name_from_room(room_name, current)
        name = _clean(name)
        problem = _name_problem(name)
        if problem:
            _drop_intent(project)
            return _result(False, problem, project=project)
        target = (room_name or room_name_for(name, frontend)) if cid else ""
        if cid and source != "room" and _taken(target, cid):
            _drop_intent(project)
            return _result(False, TAKEN_TEXT.format(room=target), project=project, name=name)
        on_platform = _platform_name(frontend, cid) if cid else ""
        reg = (ea_channels.scope_of(cid) or {}) if cid else {}
        mine = (owner_rooms.get(cid) or {}) if cid else {}
        todo_room = bool(cid) and on_platform != target and source != "room"
        todo_reg = bool(cid) and reg.get("name") != target
        todo_mine = bool(cid) and bool(mine) and mine.get("name") != target
        todo_store = current != name
        if not (todo_room or todo_reg or todo_mine or todo_store):
            _drop_intent(project)
            where = f" Its room is {_mention(frontend, cid, target)}." if cid else ""
            return _result(True, f":file_folder: The project is already called *{name}*.{where}",
                           project=project, name=name, room=cid, room_name=target)
        if not repair:
            try:
                _put_intent(project, {"name": name, "room_name": target, "channel": cid,
                                      "old_name": old_name or current, "source": source,
                                      "at": int(time.time())})
            except Exception as e:
                log.warning("project rename: the intent of %s was not written: %s", project, e)
                return _result(False, NOT_STARTED_TEXT, project=project, name=name)
        if todo_room:
            try:
                frontend.rename(cid, target)
            except RoomNameTaken:
                _drop_intent(project)
                return _result(False, TAKEN_TEXT.format(room=target), project=project, name=name)
            except NotSupported as e:
                _drop_intent(project)
                why = str(e).strip()
                return _result(False, REFUSED_TEXT + (f" {why}" if why else ""),
                               project=project, name=name)
            except ChatError as e:
                log.warning("project rename: the chat app refused %s: %s", target, e)
                _drop_intent(project)
                return _result(False, REFUSED_TEXT, project=project, name=name)
            except Exception as e:
                log.warning("project rename: renaming room %s stopped: %s", cid, e)
                return _result(False, PARTIAL_TEXT, project=project, name=name, room=cid,
                               room_name=target)
        try:
            if todo_reg:
                ea_channels.rename(cid, target)
            if todo_mine:
                owner_rooms.update(cid, name=target)
            if todo_store:
                project_store.rename_project(conn, project, name, old_name=old_name or current)
        except Exception as e:
            log.warning("project rename of %s stopped: %s", project, e)
            return _result(False, PARTIAL_TEXT, project=project, name=name, room=cid,
                           room_name=target)
        if cid and (todo_room or todo_store):
            try:
                frontend.set_description(cid, f"{brand.assistant()} project channel: {name}"[:250])
            except Exception:
                pass
        _drop_intent(project)
        where = f" Its room is {_mention(frontend, cid, target)}." if cid else ""
        return _result(True, f":file_folder: The project is now called *{name}*.{where}",
                       changed=True, project=project, name=name, room=cid, room_name=target)


def finish_pending(*, frontend, owned=None, lock=None, connect=None) -> list[dict]:
    """Take each rename a stop left unfinished to its end, in the order they
    began. Returns the result of each."""
    out = []
    for project, intent in sorted(pending().items(), key=lambda kv: kv[1].get("at") or 0):
        out.append(rename(project, intent.get("name") or "", frontend=frontend,
                          room_name=intent.get("room_name") or "",
                          channel=intent.get("channel") or "", owned=owned,
                          source=intent.get("source") or "chat",
                          old_name=intent.get("old_name") or "",
                          lock=lock, connect=connect, repair=True))
    return out
