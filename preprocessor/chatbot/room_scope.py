"""The room scope: which channel a message came from belongs to the
owner's rooms, the membership check that lets the bot post and take
instructions in a room only when the owner and the bot are in it, and the
registered rooms the bot adopts.

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import logging
import re
import time
from preprocessor import owner_rooms as _owner_rooms

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py once it has made the last of them, before any
# code of this module runs (chatbot.bind): the bot's own objects, never
# replaced after that.
BOUND = (
    "BOT_USER_ID_CELL", "CHANNEL_ID", "FRONTEND", "OWNER_USER_ID", "SCHED_CHANNEL_ID",
    "_owner_dm_channels",
)
BOT_USER_ID_CELL = None
CHANNEL_ID = None
FRONTEND = None
OWNER_USER_ID = None
SCHED_CHANNEL_ID = None
_owner_dm_channels = None


# ── Project-scoped channels ───────────────────────────────────────────
# ~/.ea/config/ea-channels.json maps channel_id -> {"project": id,
# "name": "ea-atlas"}. Two hard rails, enforced in code: only the
# OWNER's messages dispatch there (a shared room must never prompt the
# EA), and the channel must be PRIVATE (checked once, cached; a public
# channel is refused so the user's data cannot leak into a browsable room).

_CHANNEL_SCOPE_CACHE: dict = {}


# Messages the bot answers itself, with no Claude call. They must reach
# handle_message_async unprefixed from any lane (the project-channel and
# DM prefixes would otherwise hide them from the regexes there).
_BOT_COMMAND_RE = re.compile(
    r"^\s*(?:usage|quota|limits|conversations|list conversations|"
    r"(?:adopt|continue|resume)\s+session\s+\S+.*|"
    r"(?:resume|continue|revive)\s+this\s+(?:conversation|thread)|"
    r"(?:name|call)\s+this\s+(?:conversation|thread)\s+.+|"
    r"(?:open|create|make|start|spin\s+up)\s+(?:up\s+)?(?:me\s+)?(?:a\s+)?(?:new\s+)?(?:private\s+)?(?:project\s+)?(?:channel|room)\b.*)\s*$",
    re.I | re.S)


def _google_signin_mod():
    """preprocessor/google_signin.py, or None when it cannot load (then the
    connect command and a pasted sign-in address go to the EA as text)."""
    try:
        from preprocessor import google_signin
        return google_signin
    except Exception as e:
        log.warning(f"google sign-in unavailable: {e}")
        return None


def _is_google_signin_text(text: str) -> bool:
    """`connect Google Drive <account>` (or Google Calendar, or Gmail), or a
    pasted Google sign-in address: both are the bot's own to answer, and
    the address never reaches a model."""
    gs = _google_signin_mod()
    return bool(gs and (gs.parse_command(text) is not None or gs.is_redirect(text)))


def _is_outlook_signin_text(text: str) -> bool:
    """`connect Outlook`, or any pasted sign-in address (outlook_signin.py,
    signin_addresses.py): the bot's own to answer, like Google's, and never
    a model's to read."""
    try:
        from preprocessor import outlook_signin, signin_addresses
    except Exception as e:
        log.warning(f"outlook sign-in unavailable: {e}")
        return False
    return outlook_signin.parse_command(text) or signin_addresses.has_address(text)


def _is_pair_link_text(text: str) -> bool:
    """A message that holds a pairing link of the web chat
    (signin_addresses.py): the bot's own to answer, never a model's to read."""
    try:
        from preprocessor import signin_addresses
    except Exception as e:
        log.warning(f"pairing links are not read: {e}")
        return False
    return signin_addresses.has_pair_link(text)


def _is_model_signin_text(text: str) -> bool:
    """`connect Codex`, `connect Claude` (hosted_signin.py): the bot's own to answer, since
    the model that would read it can be the one that is signed out."""
    try:
        from preprocessor import hosted_signin
    except Exception as e:
        log.warning(f"AI sign-in unavailable: {e}")
        return False
    return bool(hosted_signin.parse_command(text))


def _is_bot_command(text: str) -> bool:
    return (bool(_BOT_COMMAND_RE.match(text or "")) or _is_google_signin_text(text)
            or _is_outlook_signin_text(text) or _is_pair_link_text(text) or _is_model_signin_text(text))


# How long one membership answer for a registered room stands.
ROOM_MEMBERS_TTL_S = 300
_ROOM_MEMBERS_CACHE: dict = {}


def _room_members_ok(channel_id: str) -> bool:
    """True when the room's members, read owner side from the chat API, are
    the owner and the bot and no one else. The registry that names the room
    (ea-channels.json) is ea-bot space, so the bot posts to a registered
    room, and takes instructions there, only after this check. An unknown
    membership fails. Each answer stands for ROOM_MEMBERS_TTL_S."""
    now = time.time()
    hit = _ROOM_MEMBERS_CACHE.get(channel_id)
    if hit and now - hit[0] < ROOM_MEMBERS_TTL_S:
        return hit[1]
    allowed = {str(x) for x in (OWNER_USER_ID, FRONTEND.bot_user_id, BOT_USER_ID_CELL[0]) if x}
    ok = False
    try:
        members = FRONTEND.channel_members(channel_id)
    except Exception as e:
        log.warning(f"room {channel_id}: membership lookup failed: {e}")
        members = None
    if members is None:
        log.warning(f"room {channel_id}: membership unknown; the bot does not post there")
    elif not OWNER_USER_ID:
        log.warning(f"room {channel_id}: no owner id is set; the bot does not post there")
    else:
        others = {str(m) for m in members} - allowed
        if others:
            log.warning(f"room {channel_id} has {len(others)} member(s) besides the owner "
                        f"and the bot; the bot does not post there")
        else:
            ok = True
    _ROOM_MEMBERS_CACHE[channel_id] = (now, ok)
    return ok


def _core_room_names() -> set:
    """The names of the bot's own fixed channels (the EA channel), from the
    frontend. None of them is ever a room."""
    name = getattr(FRONTEND, "main_channel_name", "")
    return {str(name)} if name else set()


def _core_channel(channel_id: str, name: str = "") -> bool:
    """True for one of the bot's own fixed channels: the EA channel, the
    scheduling channel, the owner's DM, or a channel named like one of them
    (_core_room_names). A registry row that names one is refused, so room
    hygiene can never archive it."""
    cid = str(channel_id or "")
    if cid in {str(CHANNEL_ID or ""), str(SCHED_CHANNEL_ID or "")} - {""}:
        return True
    try:
        if cid in _owner_dm_channels():
            return True
    except Exception as e:
        log.warning(f"owner DM lookup for {cid} failed: {e}")
        return True
    return bool(name) and name in _core_room_names()


def _owned_room(channel_id: str) -> bool:
    """True when the owner-private record (owner_rooms) names the room: one
    the bot created for the owner, or took over once when the record began.
    A registry row alone never makes a room the owner's."""
    try:
        return _owner_rooms.has(channel_id) and not _core_channel(channel_id)
    except Exception as e:
        log.warning(f"owner room record lookup for {channel_id} failed: {e}")
        return False


def _channel_scope(channel_id: str):
    """The registry row of a project or session room the bot serves: a
    registered room the owner-private record names as the bot's own
    (_owned_room), that is private and not one of the bot's fixed channels
    (checked once, cached), and whose members are the owner and the bot
    (_room_members_ok, checked again after ROOM_MEMBERS_TTL_S). None for
    any other channel."""
    if channel_id in _CHANNEL_SCOPE_CACHE:
        scope = _CHANNEL_SCOPE_CACHE[channel_id]
        return scope if scope is not None and _room_members_ok(channel_id) else None
    scope = None
    try:
        from preprocessor import ea_channels as _ea_channels
        entry = _ea_channels.scope_of(channel_id)
        if entry and (entry.get("project") or entry.get("session_id")):
            info = FRONTEND.channel_info(channel_id) if _owned_room(channel_id) else None
            if info is None:
                log.warning(f"ea-channels: {channel_id} is not a room the bot created for "
                            f"the owner (owner-rooms.json); refusing to scope it")
            elif not info.exists:
                log.warning(f"channel scope lookup failed for {channel_id}: channel_not_found")
            elif _core_channel(channel_id, info.name):
                log.warning(f"ea-channels: {channel_id} is one of the bot's own channels "
                            f"({info.name}), not a room; refusing to scope it")
            elif info.is_private:
                scope = dict(entry)
            else:
                log.warning(f"ea-channels: {channel_id} is PUBLIC — refusing "
                            f"to scope it (private channels only)")
    except Exception as e:
        log.warning(f"channel scope lookup failed for {channel_id}: {e}")
    _CHANNEL_SCOPE_CACHE[channel_id] = scope
    return scope if scope is not None and _room_members_ok(channel_id) else None


def _adopt_registered_rooms() -> list:
    """Begin the owner-private room record (owner_rooms) once, on the first
    start that has none: each registered room that exists, is private, is
    not one of the bot's fixed channels, and whose members are exactly the
    owner and the bot is taken over; every other row is left out and named
    in the log. Once the record exists, only a room the bot creates joins
    it. Returns the ids taken over."""
    from preprocessor import ea_channels as _ea_channels
    try:
        if _owner_rooms.load() is not None:
            return []
    except Exception as e:
        log.error(f"owner room record {_owner_rooms.path()} is unreadable ({e}); no "
                  f"registered room is served until it is fixed")
        return []
    owner = str(OWNER_USER_ID or "")
    bots = {str(x) for x in (FRONTEND.bot_user_id, BOT_USER_ID_CELL[0]) if x}
    adopt: dict = {}
    for cid, e in (_ea_channels.load() or {}).items():
        if not isinstance(e, dict) or not (e.get("project") or e.get("session_id")):
            continue
        why = ""
        try:
            info = FRONTEND.channel_info(cid)
            members = FRONTEND.channel_members(cid)
        except Exception as ex:
            info, members, why = None, None, f"lookup failed: {str(ex)[:120]}"
        if info is None:
            pass
        elif not info.exists:
            why = "not found"
        elif _core_channel(cid, info.name):
            why = f"one of the bot's own channels ({info.name})"
        elif not info.is_private:
            why = "public"
        elif members is None:
            why = "members unknown"
        else:
            members = {str(m) for m in members}
            if not owner or owner not in members or not (members & bots) \
                    or members - bots - {owner}:
                why = "members are not exactly the owner and the bot"
        if why:
            log.warning(f"owner room record: registered room {cid} ({e.get('name')}) not "
                        f"taken over: {why}")
            continue
        adopt[cid] = {"name": info.name or e.get("name") or "",
                      "kind": e.get("kind", "project")}
    try:
        taken = _owner_rooms.start(adopt) or []
    except Exception as e:
        log.error(f"owner room record could not be written: {e}")
        return []
    for cid in taken:
        _CHANNEL_SCOPE_CACHE.pop(cid, None)
    log.info(f"owner room record begun at {_owner_rooms.path()}: took over "
             f"{len(taken)} registered room(s) {taken}")
    return taken


def _record_owner_room(cid: str, name: str, kind: str) -> None:
    """Name a room the bot just created in the owner-private record."""
    try:
        _owner_rooms.record(cid, name=name, kind=kind)
    except Exception as e:
        log.error(f"owner room record write for {cid} failed: {e}; the bot does not "
                  f"serve the room until it is recorded")
    _CHANNEL_SCOPE_CACHE.pop(cid, None)
