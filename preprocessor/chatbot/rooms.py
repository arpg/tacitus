"""Project rooms (docs/webchat.md, Rooms): opening a project's or a
session's room, one at a time, with its intro and the pointer back; the
picker when the project is not known and its three buttons; Google
sign-in links and the Outlook sign-in card; the staged room opens and
project renames, and the rooms for new projects.

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import dataclasses
import json
import logging
import re
import sys
import threading
import time
from pathlib import Path
from preprocessor import brand as _brand, chat as _chat, owner_rooms as _owner_rooms
from preprocessor.chatbot import app
from preprocessor.chatbot.turns import _active_lock, _active_threads
from preprocessor.chatbot.cards import _post_card, _room_picker_card
from preprocessor.chatbot.replies import _home_rooms_changed, _home_rooms_not_now
from preprocessor.chatbot.send import _card_value, _reject_if_stale_confirmation, _verify_button_user
from preprocessor.chatbot.send_cards import _deliver_confirmation
from preprocessor.chatbot.drafts import _replace_buttons_with_status
from preprocessor.chatbot.bot_commands import _dashboard_project_url
from preprocessor.chatbot.home_desk import _journal_room_note, _publish_home
from preprocessor.chatbot.room_scope import (
    _CHANNEL_SCOPE_CACHE, _ROOM_MEMBERS_CACHE, _channel_scope, _core_channel, _google_signin_mod,
    _owned_room, _record_owner_room,
)

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py once it has made the last of them, before any
# code of this module runs (chatbot.bind): the bot's own objects, never
# replaced after that.
BOUND = ("CHANNEL_ID", "FRONTEND", "OWNER_USER_ID", "_swap_reaction", "handle_message_async")
CHANNEL_ID = None
FRONTEND = None
OWNER_USER_ID = None
_swap_reaction = None
handle_message_async = None


ROOMS_OFF_TEXT = (":information_source: Project rooms come with the collaborator mode. "
                  "This install runs the assistant mode: one chat and no rooms, so we "
                  "keep working here. To add rooms, run `python3 preprocessor/ea_config.py "
                  "set-profile collaborator` in the Tacitus folder on the computer that "
                  "runs it.")


def _rooms_on() -> bool:
    """Project and session rooms are the collaborator mode's (the `rooms`
    feature of preprocessor/ea_config.py). With it off, every path that
    opens a room answers ROOMS_OFF_TEXT instead. Read on each call, so a
    mode change needs no restart."""
    try:
        from preprocessor import ea_config as _ea_config
        return bool(_ea_config.profile_features()["rooms"])
    except Exception as e:
        log.warning(f"rooms switch unreadable, no room opened: {e}")
        return False


# One project room opens at a time: two taps on Home's offer (two devices),
# a turn's end and a tap together, or the command twice. The first opens
# the room; the next finds it registered and names it.
_ROOM_OPEN_LOCK = threading.Lock()


def _one_room_at_a_time(fn):
    """`fn` (_open_project_channel) under _ROOM_OPEN_LOCK; a room it opened
    or reopened tells Home at once, so Home's offer of a room for that
    project goes (_home_rooms_changed, room_offers)."""
    def run(*args, **kwargs):
        with _ROOM_OPEN_LOCK:
            res = fn(*args, **kwargs)
        if isinstance(res, dict) and res.get("ok") and (res.get("opened") or res.get("reopened")):
            _home_rooms_changed()
        return res
    run.__name__, run.__doc__ = fn.__name__, fn.__doc__
    return run


def _open_session_channel(session_id: str, model: str = "") -> dict:
    """Spawn #tmp-<id8>, a private room that mirrors one Claude session
    (a shell conversation, or a thread promoted to a room). Every
    message in it resumes that session."""
    if not _rooms_on():
        return {"ok": False, "rooms_off": True, "text": ROOMS_OFF_TEXT}
    from preprocessor import ea_channels as _ea_channels
    from preprocessor import session_registry as _sessions_mod
    sid = (session_id or "").strip().lower()
    if not _sessions_mod.SESSION_ID_RE.match(sid):
        return {"ok": False, "text": f":x: `{session_id}` is not a session id."}
    if not _sessions_mod.session_exists(sid):
        return {"ok": False,
                "text": (f":x: No transcript for session `{sid[:8]}…` on the host. "
                         f"A shell session prints its id when it starts; a chat "
                         f"thread's id is in `conversations`.")}
    existing = _ea_channels.for_session(sid)
    if existing:
        if _channel_scope(existing[0]) is None:
            return {"ok": False, "text": _untrusted_room_text(existing[0])}
        return {"ok": True, "room": existing[0],
                "text": f":speech_balloon: Session `{sid[:8]}…` already has {FRONTEND.mention(existing[0])}."}
    name = _ea_channels.session_slug(sid, max_len=FRONTEND.limits.room_name_chars)
    try:
        room = FRONTEND.create_private_room(
            name, f"mirrors Claude session {sid} (one driver at a time)"[:250])
    except _chat.NotPermitted as e:
        return {"ok": False, "text": _room_not_permitted_text(e)}
    except _chat.RoomNameTaken:
        room = _unregistered_own_room(name, "session")
        if room is None:
            return {"ok": False, "text": f":x: `#{name}` already exists (archived channels keep their names). Unarchive it if it is the room I made for this session; I serve only rooms I create for you."}
    except Exception as e:
        err = str(e)
        log.error(f"conversations_create failed: {e}")
        return {"ok": False, "text": f":x: The chat server refused to create the room: {err[:160]}"}
    cid = room.id
    _record_owner_room(cid, name, "session")
    try:
        if OWNER_USER_ID:
            FRONTEND.invite(cid, OWNER_USER_ID)
    except Exception as e:
        log.warning(f"invite to {cid} failed: {e}")
    url = room.url
    try:
        _ea_channels.register(cid, name=name, kind="session", session_id=sid,
                              url=url, model=model, created_by="slack")
        _CHANNEL_SCOPE_CACHE.pop(cid, None)
    except Exception as e:
        log.error(f"channel registry write failed: {e}")
        return {"ok": False, "text": f":warning: Created {FRONTEND.mention(cid)} but could not register it ({e})."}
    try:
        _post_room_intro(
            cid,
            (f":speech_balloon: *This room mirrors session `{sid}`*"
                  f"{' on `' + model + '`' if model else ''}.\n"
                  f"Every message here, top level or in a thread, continues that "
                  f"conversation with its whole memory. Drive it from one place "
                  f"at a time: if the shell is still open on it, it will not see "
                  f"what happens here until it is restarted with "
                  f"`bash scripts/ea-bot-shell.sh --resume {sid}`. Archive this "
                  f"room from the menu when you are done."))
    except Exception as e:
        log.warning(f"opening post in {cid} failed: {e}")
    return {"ok": True, "room": cid,
            "text": (f":speech_balloon: Opened {FRONTEND.mention(cid)}, mirroring session "
                     f"`{sid[:8]}…`. Talk to it there.")}


def _resolve_project(query: str) -> tuple[str, str]:
    """(project id, name) for free text: an exact id, else the project
    store's own matcher."""
    pid, pname, _ = _resolve_project_candidates(query)
    return pid, pname


def _resolve_project_candidates(query: str) -> tuple[str, str, list]:
    """(project id, name, candidates) for free text. An exact id or a
    clear winner from the store's matcher resolves; anything weaker
    resolves to nothing and returns the fuzzy candidates the room picker
    offers as buttons, so a guessed id, a nickname or a misspelling gets
    a choice rather than a bounce."""
    from preprocessor import project_store as _ps
    q = (query or "").strip().strip("\"'")
    if not q:
        return "", "", []
    try:
        conn = _ps._get_db()
        row = _ps._project(conn, q)
        if row:
            return row["id"], row["name"], []
        hits = _ps.match_projects(q, conn)
        if hits and hits[0].get("score", 0) >= 3 and (
                len(hits) == 1 or hits[0]["score"] >= hits[1].get("score", 0) + 2):
            top = _ps._project(conn, hits[0]["id"])
            if top:
                return top["id"], top["name"], []
        return "", "", _ps.suggest_projects(q, conn, limit=3)
    except Exception as e:
        log.warning(f"project resolve failed for {q!r}: {e}")
    return "", "", []


def _room_not_permitted_text(err: Exception) -> str:
    """The reply when the chat server refuses to create a room
    (chat.NotPermitted): on Slack the missing scope, elsewhere the
    server's own answer."""
    if FRONTEND.name.split("+", 1)[0] == "slack":
        return (":x: The Slack app cannot create channels yet. Add the "
                "`groups:write` bot scope (OAuth & Permissions), "
                "reinstall the app, and say this again.")
    return (f":x: The chat server does not let me create rooms: {str(err)[:160]}. "
            f"Give the bot's account the right to create private rooms, and say this again.")


def _unregistered_own_room(name: str, kind: str):
    """The room named `name` that the bot created for the owner earlier
    (the owner room record names it, `how` "created", of this kind) but
    that the registry does not hold: its registration failed after the
    room was made. Its RoomRef, so the caller registers it as a room just
    made; None when no such room exists, when the registry binds it
    already, or when it is archived or renamed on the platform."""
    from preprocessor import ea_channels as _ea_channels
    try:
        rooms = _owner_rooms.load() or {}
    except Exception as e:
        log.warning(f"owner room record unreadable ({e}); #{name} is not taken back")
        return None
    for cid, row in rooms.items():
        if row.get("name") != name or row.get("kind", "project") != kind \
                or row.get("how") != "created" or _core_channel(cid) \
                or _ea_channels.scope_of(cid) is not None:
            continue
        try:
            info = FRONTEND.channel_info(cid)
        except Exception as e:
            log.warning(f"room {cid} lookup failed: {e}")
            continue
        if not info.exists or info.is_archived or info.name != name:
            continue
        log.info(f"room {cid} (#{name}) was created earlier and never registered; "
                 f"registering it now")
        return _chat.RoomRef(cid, name, FRONTEND.room_url(cid))
    return None


def _untrusted_room_text(cid: str) -> str:
    """The reply when the registry names a room the bot does not serve."""
    return (f":x: The room registry names `{cid}` here, but it is not a room I created "
            f"for you, or someone besides you and me is in it, so I do not post there. "
            f"Remove the row from ea-channels.json, or remove the other members.")


def _post_room_intro(room: str, text: str, unfurl: bool = True) -> None:
    """Post a room's own context (its opening pack, a back-link) at the
    channel's top level, outside every conversation, so the owner's first
    message there starts a thread of its own. Only in a room the bot
    serves (_channel_scope: in the owner room record, private, and only
    the owner and the bot in it); raises PermissionError otherwise."""
    if _channel_scope(room) is None:
        raise PermissionError(f"{room} is not a room the bot serves for the owner")
    FRONTEND.post(channel=room, thread_ts=FRONTEND.channel_top(room), text=text,
                  unfurl=unfurl)


def _project_opening_post(project_id: str) -> str:
    """What the new channel opens with: the pack's summary, next actions
    and open items, so the room starts with its own context visible."""
    from preprocessor import project_store as _ps
    try:
        pack = _ps.build_pack(project_id, max_messages=0, max_events=3) or {}
    except Exception as e:
        log.warning(f"pack for {project_id} failed: {e}")
        pack = {}
    fields = pack.get("fields") or {}
    conn = None
    try:
        conn = _ps._get_db()
        row = _ps._project(conn, project_id)
        fields = fields or (dict(row) if row else {})
    except Exception:
        pass
    board = _dashboard_project_url(project_id)
    lines = [f":file_folder: *{fields.get('name') or project_id}*  "
             f"({fields.get('domain') or 'project'})"
             + (f"  ·  <{board}|open on the board>" if board else "")]
    if fields.get("summary"):
        lines.append(fields["summary"][:600])
    if fields.get("next_actions"):
        lines.append(f":arrow_right: *Next:* {fields['next_actions'][:300]}")
    items = pack.get("open_items") or []
    if items:
        lines.append(f":memo: *Open items* ({len(items)}):")
        for it in items[:6]:
            due = f" · due {it['deadline']}" if it.get("deadline") else ""
            lines.append(f"- {(it.get('description') or '')[:110]}{due}")
    people = pack.get("people") or []
    if people:
        lines.append(":busts_in_silhouette: " + ", ".join(
            (p.get("name") or p.get("email") or "") for p in people[:8]))
    lines.append("_This channel is scoped to the project: every thread here "
                 "is its own conversation with the project pack in hand. Only "
                 f"you can prompt {_brand.assistant()} in it._")
    return "\n".join(lines)


@_one_room_at_a_time
def _open_project_channel(channel: str, thread_ts: str, name: str,
                          project_query: str) -> dict:
    """Create a private room for a project (a Slack channel or a web chat
    room, through the chat frontend), invite the owner, register it, and
    post the project's opening context. A server that refuses the room
    gets _room_not_permitted_text."""
    if not _rooms_on():
        return {"ok": False, "rooms_off": True, "text": ROOMS_OFF_TEXT}
    from preprocessor import ea_channels as _ea_channels
    query = (project_query or name).strip().strip("\"'")
    pid, pname, candidates = _resolve_project_candidates(query)
    if pid:
        try:
            from preprocessor import project_store as _ps
            row = _ps._project(_ps._get_db(), pid)
            if row and row["status"] != "active":
                return {"ok": False,
                        "text": (f":x: *{pname}* is {row['status']}. Rooms are for active "
                                 f"projects, areas and goals; revive it first with "
                                 f"`project_store.py update-project --id {pid} --status active`.")}
        except Exception as e:
            log.warning(f"status check for {pid} failed: {e}")
    if not pid:
        # No bounce: the closest projects as buttons, the full menu, and a
        # Create button that hands this thread to Claude to mint the row.
        return _room_picker(channel, thread_ts, query, candidates)
    existing = _ea_channels.for_project(pid)
    if existing:
        cid = existing[0]
        row = _ea_channels.scope_of(cid) or {}
        if not _owned_room(cid):
            # The registry (ea-bot space) names a room the bot did not
            # create for the owner: never unarchive it or post there.
            log.warning(f"room request for {pid}: registry room {cid} is not in the owner "
                        f"room record; refused")
            return {"ok": False, "text": _untrusted_room_text(cid)}
        if row.get("archived"):
            try:
                FRONTEND.unarchive(cid)
            except _chat.NotArchived:
                pass
            except Exception as e:
                return {"ok": False, "text": f":x: Could not reopen {FRONTEND.mention(cid)}: {str(e)[:140]}"}
            _owner_rooms.update(cid, archived_by_bot=False)
            _CHANNEL_SCOPE_CACHE.pop(cid, None)
            _ROOM_MEMBERS_CACHE.pop(cid, None)
            if _channel_scope(cid) is None:
                # someone else is in it now, or it went public: back to the archive
                try:
                    FRONTEND.archive(cid)
                except Exception as e:
                    log.warning(f"re-archiving {cid} failed: {e}")
                return {"ok": False, "text": _untrusted_room_text(cid)}
            _ea_channels.set_archived(cid, False)
            _journal_room_note(pid, f"Room #{row.get('name')} reopened by the owner")
            try:
                _post_room_intro(cid, _project_opening_post(pid))
            except Exception as e:
                log.warning(f"reopening post in {cid} failed: {e}")
            _publish_home()
            return {"ok": True, "room": cid, "reopened": True,
                    "text": f":file_folder: Reopened {FRONTEND.mention(cid)} for *{pname}* with the current pack posted."}
        if _channel_scope(cid) is None:
            return {"ok": False, "text": _untrusted_room_text(cid)}
        return {"ok": True, "room": cid,
                "text": f":file_folder: *{pname}* already has a channel: {FRONTEND.mention(cid)}."}
    from preprocessor import project_rename as _project_rename
    slack_name = _project_rename.room_name_for(name.lstrip("#") if name else pid, FRONTEND)
    try:
        room = FRONTEND.create_private_room(
            slack_name, f"{_brand.assistant()} project channel: {pname}"[:250])
    except _chat.NotPermitted as e:
        return {"ok": False, "text": _room_not_permitted_text(e)}
    except _chat.RoomNameTaken:
        room = _unregistered_own_room(slack_name, "project")
        if room is None:
            return {"ok": False,
                    "text": (f":x: A channel named `{slack_name}` already exists. "
                             f"I serve only rooms I create for you: rename or delete that "
                             f"one, or say `open a channel named <other-name> for {pid}`.")}
    except Exception as e:
        err = str(e)
        log.error(f"conversations_create failed: {e}")
        return {"ok": False, "text": f":x: The chat server refused to create the room: {err[:160]}"}
    cid = room.id
    _record_owner_room(cid, slack_name, "project")
    try:
        if OWNER_USER_ID:
            FRONTEND.invite(cid, OWNER_USER_ID)
    except Exception as e:
        log.warning(f"invite to {cid} failed: {e}")
    try:
        _ea_channels.register(cid, pid, slack_name, kind="project",
                              url=room.url, created_by="slack")
        _CHANNEL_SCOPE_CACHE.pop(cid, None)
    except Exception as e:
        log.error(f"channel registry write failed: {e}")
        return {"ok": False,
                "text": (f":warning: Created {FRONTEND.mention(cid)} but could not register it "
                         f"({e}); register it by hand with ea_channels.py.")}
    try:
        _post_room_intro(cid, _project_opening_post(pid))
    except Exception as e:
        log.warning(f"opening post in {cid} failed: {e}")
    try:
        # the project journal is the store's own record of the room
        from preprocessor import project_store as _ps
        conn = _ps._get_db()
        conn.execute("INSERT INTO project_events (project_id,ts,kind,text) "
                     "VALUES (?,?,?,?)",
                     (pid, _ps._now(), "note",
                      f"Room #{slack_name} opened for this project"))
        conn.commit()
    except Exception as e:
        log.warning(f"journal note for {pid} failed: {e}")
    _publish_home()  # the App Home card gains its #ea- badge now
    return {"ok": True, "room": cid, "opened": True,
            "text": (f":file_folder: Opened {FRONTEND.mention(cid)} for *{pname}*. Every thread "
                     f"there is its own conversation with the project in hand.")}


def _announce_room(channel: str, thread_ts: str | None, res: dict,
                   lead: str = "") -> None:
    """Tell the thread what happened to a room request, and, when a room was
    opened from a thread, leave a link back to that thread in the room."""
    text = (lead + res.get("text", "")) if res.get("ok") else res.get("text", "")
    try:
        if res.get("card"):
            _post_card(channel, dataclasses.replace(res["card"], fallback_text=text),
                       thread_ts=thread_ts or None)
        else:
            FRONTEND.post(channel=channel, thread_ts=thread_ts or None, text=text)
    except Exception as e:
        log.warning(f"room announcement failed: {e}")
    _room_back_link(channel, thread_ts, res)


def _room_back_link(channel: str, thread_ts: str | None, res: dict) -> None:
    """A room opened from a thread gets a link back to that thread."""
    room = res.get("room", "") if res.get("ok") and not res.get("picker") else ""
    if room and thread_ts and _channel_scope(room) is None:
        log.warning(f"room back-link: {room} is not a room the bot serves; not posted")
        return
    if room and thread_ts:
        try:
            link = FRONTEND.permalink(channel, thread_ts) or ""
            back = (f":link: Opened from <{link}|the conversation> in {FRONTEND.mention(channel)}."
                    if link else f":link: Opened from a conversation in {FRONTEND.mention(channel)}.")
            _post_room_intro(room, back, unfurl=False)
        except Exception as e:
            log.debug(f"room back-link failed: {e}")


def _room_picker(channel: str, thread_ts: str, query: str, candidates: list) -> dict:
    """What replaces the old bounce when no project matches a room request:
    the closest projects as Open buttons, a menu of every active project,
    and a Create button that hands this thread to Claude to mint the row
    (the room then opens by itself, as for any project created in a turn).
    Returns a command result with the `card` and its plain-text fallback."""
    if not _rooms_on():
        return {"ok": False, "rooms_off": True, "text": ROOMS_OFF_TEXT}
    from preprocessor import project_store as _ps
    try:
        active = _ps.list_active()
    except Exception as e:
        log.warning(f"active project list failed: {e}")
        active = []
    card = _room_picker_card(channel, thread_ts, query, candidates, active)
    return {"ok": True, "picker": True, "text": card.fallback_text, "card": card}


def _open_project_channel_from_thread(channel: str, thread_ts: str) -> dict:
    """`open a channel for this project`: the project is what the thread is
    about. A project room answers itself; elsewhere the thread's text is
    matched against the store and the ledger items it names are followed to
    their projects. One clear winner opens; anything else is the picker."""
    from preprocessor import project_store as _ps
    scope = _channel_scope(channel) if channel != CHANNEL_ID else None
    if scope and scope.get("project"):
        return _open_project_channel(channel, thread_ts, "", scope["project"])
    texts: list[str] = []
    if thread_ts:
        try:
            texts = [m.text for m in FRONTEND.thread_replies(channel, thread_ts, 60) if m.text]
        except Exception as e:
            log.warning(f"thread read for room request failed: {e}")
    hay = "\n".join(texts)
    scores: dict = {}
    names: dict = {}
    try:
        conn = _ps._get_db()
        for h in _ps.match_projects(hay, conn):
            scores[h["id"]] = scores.get(h["id"], 0) + h["score"]
        # ledger items the EA named in the thread (`fire-shield-...`) point
        # at their projects harder than any word match
        for lid in set(re.findall(r"`([a-z0-9][a-z0-9_-]{6,})`", hay)):
            for r in conn.execute("SELECT project_id FROM project_ledger WHERE ledger_id=?",
                                  (lid,)):
                scores[r["project_id"]] = scores.get(r["project_id"], 0) + 4
        names = {r["id"]: r["name"] for r in conn.execute(
            "SELECT id,name FROM projects WHERE status != 'closed'")}
    except Exception as e:
        log.warning(f"thread project match failed: {e}")
    ranked = sorted(((pid, s) for pid, s in scores.items() if pid in names),
                    key=lambda x: -x[1])
    if ranked and ranked[0][1] >= 3 and (len(ranked) == 1 or ranked[0][1] >= ranked[1][1] + 2):
        return _open_project_channel(channel, thread_ts, "", ranked[0][0])
    candidates = [{"id": pid, "name": names[pid], "score": s}
                  for pid, s in ranked[:3] if s >= 2]
    return _room_picker(channel, thread_ts, "", candidates)


def _dispatch_room_create(channel: str, thread_ts: str, name: str, user_id: str) -> None:
    """The Create button: hand the thread to Claude with one instruction,
    register the project from this conversation. The row it writes makes
    the room appear by itself (_open_rooms_for_new_projects), so the
    instruction forbids the model from staging or announcing one."""
    if not _rooms_on():
        try:
            FRONTEND.post(channel=channel, thread_ts=thread_ts or None, text=ROOMS_OFF_TEXT)
        except Exception as e:
            log.warning(f"rooms-off answer failed: {e}")
        return
    from preprocessor import ea_channels as _ea_channels
    slug = _ea_channels.slug(name)[len(_ea_channels.NAME_PREFIX):] if name else ""
    try:
        posted = FRONTEND.post(
            channel=channel, thread_ts=thread_ts or None,
            text=(f":hourglass_flowing_sand: Registering *{name}* from this conversation; "
                  f"the room follows." if name else
                  ":hourglass_flowing_sand: Registering a project from this conversation; "
                  "the room follows."))
        ts = posted.id
    except Exception as e:
        log.warning(f"room-create status post failed: {e}")
        return
    with _active_lock:
        if ts in _active_threads:
            return
        _active_threads.add(ts)
    named = (f"The user asked to open a channel for '{name}' and no project row matched. "
             f"Use the id `{slug}` and the name '{name}' unless this conversation shows a "
             f"better id or name."
             if name else
             "The user asked to open a channel for the project this conversation is about, "
             "and no project row matched. Choose a short kebab-case id and a name from the "
             "conversation.")
    msg = ("[Room request from a button click; answer in one short line.] " + named +
           " Create the project now with `python3 /home/ea-bot/ea-system/preprocessor/"
           "project_store.py add-project`: set --domain (research, teaching, service, "
           "professional or personal), --kind, --horizon, --summary (what it is, who is in it, "
           "the dates and deadlines this thread names), --next-actions and --aliases from the "
           "conversation. Then link what the thread already holds: `link-ledger` for the "
           "ledger items it mentions, `add-person` and `link-person` for the people, "
           "`add-link` for the URLs. Do NOT write pending-channel.json and do NOT say a room "
           "is opening: the bot opens the room itself after this turn and posts the link "
           "here. Reply with one line naming the project id.")
    threading.Thread(target=handle_message_async,
                     args=(channel, thread_ts or ts, ts, msg, user_id, True),
                     daemon=True).start()


def _room_pick_ctx(raw) -> dict:
    """The picker context {c, t, p, n} from a button value (a dict, or its
    JSON string) or the JSON after `room-pick::` in the block id."""
    if isinstance(raw, dict):
        d = raw
    else:
        try:
            d = json.loads(raw or "{}")
        except (json.JSONDecodeError, TypeError):
            d = {}
        if not isinstance(d, dict):
            d = {}
    return {"c": str(d.get("c") or ""), "t": str(d.get("t") or ""), "p": str(d.get("p") or ""),
            "n": str(d.get("n") or "")}


def _finish_room_pick(card: "_chat.MessageRef", pid: str, ctx: dict) -> None:
    """Open the chosen project's room from a picker click and turn the
    picker card into a status line."""
    channel = ctx.get("c") or card.channel
    thread_ts = ctx.get("t") or ""
    res = _open_project_channel(channel, thread_ts, "", pid)
    try:
        _replace_buttons_with_status(card.channel, card.id, res.get("text", ""))
    except Exception as e:
        log.warning(f"picker status update failed: {e}")
    if res.get("picker"):
        # the pick itself could not resolve (a row vanished): show a fresh picker
        _announce_room(channel, thread_ts, res)
        return
    _room_back_link(channel, thread_ts, res)


@app.action("room_open_project")
def on_room_open_project(ev: "_chat.ActionEvent"):
    if not _verify_button_user(ev):
        return
    try:
        ctx = _room_pick_ctx(ev.value)
        if ctx["p"]:
            _finish_room_pick(ev.card, ctx["p"], ctx)
    except Exception as e:
        log.warning(f"room_open_project failed: {e}")


@app.action("room_pick_project")
def on_room_pick_project(ev: "_chat.ActionEvent"):
    if not _verify_button_user(ev):
        return
    try:
        pid = ev.selected
        block_id = ev.block_id
        ctx = _room_pick_ctx(block_id.split("::", 1)[1] if "::" in block_id else "")
        if pid:
            _finish_room_pick(ev.card, pid, ctx)
    except Exception as e:
        log.warning(f"room_pick_project failed: {e}")


@app.action("room_create_project")
def on_room_create_project(ev: "_chat.ActionEvent"):
    if not _verify_button_user(ev):
        return
    try:
        ctx = _room_pick_ctx(ev.value)
        channel = ctx["c"] or ev.card.channel
        try:
            _replace_buttons_with_status(
                ev.card.channel, ev.card.id,
                (f":file_folder: Creating *{ctx['n']}* from this conversation."
                 if ctx["n"] else ":file_folder: Creating a project from this conversation."))
        except Exception as e:
            log.warning(f"picker status update failed: {e}")
        _dispatch_room_create(channel, ctx["t"], ctx["n"], ev.user_id)
    except Exception as e:
        log.warning(f"room_create_project failed: {e}")


def _post_google_signin_link(channel: str, thread_ts: str | None, account: str,
                             service: str = "drive", labels: bool = False) -> bool:
    """Post a Google sign-in link (google_signin.start) where it was asked
    for. True when the link went out."""
    gs = _google_signin_mod()
    if gs is None:
        FRONTEND.post(channel=channel, thread_ts=thread_ts or None,
                      text=":x: The Google sign-in is not available on this install.")
        return False
    try:
        started = gs.start(account, service, channel=channel, thread_ts=thread_ts or "",
                           labels=labels)
    except gs.SigninError as e:
        FRONTEND.post(channel=channel, thread_ts=thread_ts or None, text=e.text)
        return False
    FRONTEND.post(channel=channel, thread_ts=thread_ts or None, text=gs.link_text(started))
    log.info(f"google sign-in: link posted for {started['service']}")
    return True


def _google_signin_action(channel: str, thread_ts: str | None, act: dict) -> None:
    """A staged sign-in request (pending-google-signin.json). The EA cannot
    sign anyone in; it stages {"account", "service"} and the bot posts the
    link. A request carries no token and grants nothing: the user still
    approves at Google and pastes the address back."""
    account = str(act.get("account") or act.get("email") or "").strip()
    service = str(act.get("service") or "drive").strip().lower()
    if not account:
        FRONTEND.post(channel=channel, thread_ts=thread_ts or None,
                      text=":x: A Google sign-in was asked for without an account; write "
                           "pending-google-signin.json with {\"account\": \"<address>\"}.")
        return
    _post_google_signin_link(channel, thread_ts, account, service)


def _handle_google_signin(channel: str, thread_ts: str, msg_ts: str, user_msg: str) -> bool:
    """`connect Google Drive <account>` (or Google Calendar, or Gmail) posts
    a sign-in link for that service; a pasted sign-in address finishes it
    (google_signin.finish), owner side, with no model call, so the code in
    the address reaches no model. True when the message was one of the
    two."""
    gs = _google_signin_mod()
    if gs is None:
        return False
    redirect = gs.is_redirect(user_msg)
    asked = None if redirect else gs.parse_connect(user_msg)
    if not redirect and asked is None:
        return False
    service, account = asked or ("drive", "")
    try:
        if redirect:
            result = gs.finish(user_msg)
            FRONTEND.post(channel=channel, thread_ts=thread_ts, text=result["text"])
            log.info(f"google sign-in: finished, {result['status']}")
            _swap_reaction(channel, msg_ts, "eyes",
                           "x" if result["status"] == "error" else "white_check_mark")
        elif not account:
            FRONTEND.post(channel=channel, thread_ts=thread_ts,
                          text="Which Google account? Say, for example: "
                               f"`connect {gs.SERVICES[service]['label']} you@gmail.com`.")
            _swap_reaction(channel, msg_ts, "eyes", "white_check_mark")
        else:
            ok = _post_google_signin_link(channel, thread_ts, account, service,
                                          labels=gs.wants_labels(user_msg))
            _swap_reaction(channel, msg_ts, "eyes", "white_check_mark" if ok else "x")
    except Exception as e:
        log.error(f"google sign-in failed: {e}")
        FRONTEND.post(channel=channel, thread_ts=thread_ts,
                      text=":x: The Google sign-in failed on this machine. Try again in a minute.")
        _swap_reaction(channel, msg_ts, "eyes", "x")
    finally:
        with _active_lock:
            _active_threads.discard(msg_ts)
    return True


# ── Outlook signs in again from the chat (preprocessor/outlook_signin.py) ──
# `connect Outlook` (the owner's message, or the status light's Sign in
# again) posts a :lock: card and starts nothing. Only the owner's tap on
# its Sign in button starts the sign-in, through a one-time token minted at
# the tap (graph_actions.py request-confirm, as the Send button's is). The
# link takes the card's place and leaves it when the sign-in ends or the
# link expires; the pasted address finishes it here, with no model call.
# Each step runs outlook_signin.py as this process, the owner, with its
# request on stdin.

_SIGNIN_SCRIPTS = Path(__file__).resolve().parents[1]
OUTLOOK_SIGNIN_FAILED = ":x: The Outlook sign-in failed on this machine. Try again in a minute."
# The card's line once its sign-in ended (the reply to the pasted address
# says the rest).
OUTLOOK_SIGNED_IN = ":white_check_mark: Outlook is signed in again."
OUTLOOK_NOT_SIGNED_IN = ":x: This sign-in link was used, and the sign-in did not finish."


def _outlook_signin_mod():
    """preprocessor/outlook_signin.py, or None when it cannot load (then the
    command and a pasted address go on as text)."""
    try:
        from preprocessor import outlook_signin
        return outlook_signin
    except Exception as e:
        log.warning(f"outlook sign-in unavailable: {e}")
        return None


def _run_outlook_signin(verb: str, request: str = "") -> dict:
    """One step of outlook_signin.py (check, begin, finish), run as this
    process, the owner, with its request on stdin and never on the command
    line: its one JSON answer. The log keeps the exit status, never the
    output."""
    import subprocess as sp
    try:
        p = sp.run([sys.executable, str(_SIGNIN_SCRIPTS / "outlook_signin.py"), verb],
                   input=request, capture_output=True, text=True, timeout=90,
                   cwd=str(_SIGNIN_SCRIPTS.parent))
    except Exception as e:
        log.error(f"outlook sign-in {verb}: {type(e).__name__}")
        return {"status": "error", "text": OUTLOOK_SIGNIN_FAILED}
    for line in reversed((p.stdout or "").splitlines()):
        try:
            out = json.loads(line)
        except ValueError:
            continue
        if isinstance(out, dict) and out.get("status"):
            return out
    log.error(f"outlook sign-in {verb}: no answer (exit {p.returncode})")
    return {"status": "error", "text": OUTLOOK_SIGNIN_FAILED}


def _mint_outlook_token(nonce: str) -> str:
    """The tap's one-time token, bound to the card's nonce
    (graph_actions.py request-confirm). Only this click path mints one: the
    model's lanes cannot run request-confirm (mail_mediation.GATED,
    scripts/disallowed-tools.txt)."""
    import subprocess as sp
    p = sp.run([sys.executable, str(_SIGNIN_SCRIPTS / "graph_actions.py"), "request-confirm",
                "--action", "outlook_sign_in", f"--message-id={nonce}",
                "--description", "The owner tapped Sign in on the Outlook sign-in card"],
               capture_output=True, text=True, timeout=30, cwd=str(_SIGNIN_SCRIPTS.parent))
    return json.loads(p.stdout)["token"]


def _post_outlook_signin_card(channel: str, thread_ts: str | None) -> bool:
    """The :lock: card for `connect Outlook`, where :lock: cards go
    (_deliver_confirmation: the conversation on the web chat, the owner's
    DM on Slack), or the line that says why there is none. True when the
    card went out."""
    osi = _outlook_signin_mod()
    ok, why = osi.available()
    checked = _run_outlook_signin("check") if ok else {"status": "error", "text": why}
    if checked.get("status") != "ok":
        FRONTEND.post(channel=channel, thread_ts=thread_ts or None,
                      text=checked.get("text") or OUTLOOK_SIGNIN_FAILED)
        return False
    nonce = osi.new_card()
    value = {"nonce": nonce, "thread_ts": thread_ts or "", "ea_channel": channel}
    card = _chat.ConfirmationCard(
        kind="signin", title=":lock: *Sign in to Outlook again*",
        lines=osi.card_lines(str(checked.get("account") or "")),
        actions=[_chat.CardAction("outlook_signin_start", "Sign in", value, "primary", "sign in"),
                 _chat.CardAction("outlook_signin_cancel", "Cancel", value, "danger", "cancel")],
        block_id=f"outlook_signin_{nonce}", fallback_text="Sign in to Outlook again",
        thread_ts=thread_ts or "", ea_channel=channel, no_default=True)
    where, _ts = _deliver_confirmation(channel, thread_ts, card, "The Outlook sign-in card", "signin")
    log.info("outlook sign-in: card posted" if where else "outlook sign-in: no place for the card")
    return bool(where)


def _handle_outlook_signin(channel: str, thread_ts: str, msg_ts: str, user_msg: str) -> bool:
    """`connect Outlook` posts the sign-in card; a pasted Outlook sign-in
    address finishes the sign-in its card's tap began (outlook_signin.py
    finish), owner side, with no model call, so the code in the address
    reaches no model. True when the message was one of the two."""
    osi = _outlook_signin_mod()
    if osi is None:
        return False
    pasted = osi.owns_redirect(user_msg)
    if not pasted and not osi.parse_command(user_msg):
        return False
    try:
        if pasted:
            res = _run_outlook_signin("finish", user_msg)
            card = res.get("card") or {}
            if card.get("channel") and card.get("id"):
                try:
                    _replace_buttons_with_status(
                        card["channel"], card["id"],
                        OUTLOOK_SIGNED_IN if res.get("status") == "ok" else OUTLOOK_NOT_SIGNED_IN)
                except Exception as e:
                    log.warning(f"outlook sign-in: the card's line was not updated: {e}")
            FRONTEND.post(channel=channel, thread_ts=thread_ts,
                          text=res.get("text") or OUTLOOK_SIGNIN_FAILED)
            log.info(f"outlook sign-in: finished, {res.get('status')}")
            _swap_reaction(channel, msg_ts, "eyes",
                           "white_check_mark" if res.get("status") == "ok" else "x")
        else:
            ok = _post_outlook_signin_card(channel, thread_ts)
            _swap_reaction(channel, msg_ts, "eyes", "white_check_mark" if ok else "x")
    except Exception as e:
        log.error(f"outlook sign-in failed: {type(e).__name__}")
        FRONTEND.post(channel=channel, thread_ts=thread_ts, text=OUTLOOK_SIGNIN_FAILED)
        _swap_reaction(channel, msg_ts, "eyes", "x")
    finally:
        with _active_lock:
            _active_threads.discard(msg_ts)
    return True


def _handle_unmatched_signin(channel: str, thread_ts: str, msg_ts: str, user_msg: str) -> bool:
    """A pasted sign-in address that neither sign-in answered (no state at
    all, signin_addresses.py): the warning, with no model call. True when
    the message held one."""
    from preprocessor import signin_addresses as _addresses
    if not _addresses.has_address(user_msg):
        return False
    try:
        FRONTEND.post(channel=channel, thread_ts=thread_ts, text=_addresses.unmatched_text())
        log.info("sign-in address: none of the bot's links made it; warned")
        _swap_reaction(channel, msg_ts, "eyes", "x")
    finally:
        with _active_lock:
            _active_threads.discard(msg_ts)
    return True


def _end_pair_codes(user_msg: str) -> int:
    """End the code of each pairing link in the message, where this bot
    serves the web chat's store (the web chat as the shadow of another
    front end); how many ended. The bot is an owner process, so the store
    is its own to write. No code is logged."""
    from preprocessor import signin_addresses as _addresses
    codes = _addresses.pair_codes(user_msg)[:8]
    ended = 0
    for fe in (FRONTEND, getattr(FRONTEND, "shadow", None)):
        burn = getattr(getattr(fe, "store", None), "burn_pair_codes", None)
        if not callable(burn):
            continue
        for code in codes:
            try:
                ended += int(burn(code) or 0)
            except Exception as e:
                log.warning(f"pairing link: a code was not ended ({type(e).__name__})")
    return ended


def _handle_pair_link(channel: str, thread_ts: str, msg_ts: str, user_msg: str) -> bool:
    """A message that holds a pairing link of the web chat
    (signin_addresses.py): the bot's own to answer on every front end, with
    no model call. Its code is ended where the bot can, the message gives
    way to its text with the link left out where the front end allows, and
    the answer says how to make a new code (and, where the message stays as
    sent, to delete it). True when the message held one. The web chat
    refuses such a message itself, so this is every other front end's
    rule. The gate asks only for a message the owner sent."""
    from preprocessor import signin_addresses as _addresses
    if not _addresses.has_pair_link(user_msg):
        return False
    try:
        ended = _end_pair_codes(user_msg)
        replaced = _leave_out_signin_address(channel, thread_ts, msg_ts, user_msg)
        FRONTEND.post(channel=channel, thread_ts=thread_ts,
                      text=_addresses.pair_link_text(bool(ended), replaced))
        log.info("pairing link: pasted in the chat; warned, no model turn"
                 + (", its code ended" if ended else ""))
        FRONTEND.react(channel, msg_ts, "x")
    except Exception as e:
        log.error(f"pairing link: the answer failed ({type(e).__name__}); no model turn")
    finally:
        with _active_lock:
            _active_threads.discard(msg_ts)
    return True


def _leave_out_signin_address(channel: str, thread_ts: str, msg_ts: str, user_msg: str) -> bool:
    """Once the bot answered a pasted sign-in address, the message itself
    gives way to its text with the address left out, where the front end
    lets the bot change the owner's message (the web chat). Slack lets a
    bot change only its own posts; there every reader that hands chat text
    on leaves the code out (signin_addresses.py). True when the message
    now shows the redacted text."""
    from preprocessor import signin_addresses as _addresses
    try:
        changed = FRONTEND.update(_chat.MessageRef(channel, msg_ts, thread_ts or msg_ts),
                                  _addresses.redact(user_msg))
    except Exception as e:
        changed = False
        log.info(f"sign-in address: the pasted message stays as sent ({type(e).__name__})")
    if changed:
        log.info("sign-in address: the pasted message now leaves its code out")
    return bool(changed)


@app.action("outlook_signin_start")
def on_outlook_signin_start(ev: "_chat.ActionEvent"):
    """The owner's tap on Sign in: the one way an Outlook sign-in starts.
    Refused for anyone but the owner, for a reaction or a typed code (a
    tap only), for a stale card, and for a card tapped already."""
    if not _verify_button_user(ev):
        log.warning(f"outlook sign-in: a tap by {ev.user_id} was refused: not the owner")
        return
    if ev.source != "button":
        log.info(f"outlook sign-in: a {ev.source} on the card starts nothing; only a tap does")
        return
    if _reject_if_stale_confirmation(ev, "sign-in"):
        return
    osi = _outlook_signin_mod()
    nonce = str(_card_value(ev).get("nonce") or "")
    got = osi.claim_card(nonce) if osi is not None else "unknown"
    if got == "used":
        # The first tap's line (its link) stays on the card.
        log.info("outlook sign-in: a second tap on one card; nothing more started")
        return
    if got != "ok":
        _replace_buttons_with_status(ev.card.channel, ev.card.id, {
            "cancelled": ":no_entry_sign: This card was cancelled. Say `connect Outlook` for a new one.",
            "expired": ":hourglass: This card is too old. Say `connect Outlook` for a new one.",
        }.get(got, ":x: I have no record of this card, so no sign-in started. Say "
                   "`connect Outlook` for a new one."))
        return
    _replace_buttons_with_status(ev.card.channel, ev.card.id,
                                 ":hourglass_flowing_sand: Asking Microsoft for your sign-in link...")
    threading.Thread(target=_begin_outlook_signin, args=(ev.card.channel, ev.card.id, nonce),
                     daemon=True).start()


def _begin_outlook_signin(card_channel: str, card_id: str, nonce: str) -> None:
    """Mint the tap's token and run `begin` with it: the link, or why not,
    takes the card's place. A link nobody used leaves the card when it
    expires (_expire_outlook_link)."""
    osi = _outlook_signin_mod()
    try:
        token = _mint_outlook_token(nonce)
    except Exception as e:
        log.error(f"outlook sign-in: the tap's token was not minted: {type(e).__name__}")
        _replace_buttons_with_status(card_channel, card_id, OUTLOOK_SIGNIN_FAILED)
        return
    res = _run_outlook_signin("begin", json.dumps(
        {"token": token, "nonce": nonce, "card": {"channel": card_channel, "id": card_id}}))
    _replace_buttons_with_status(card_channel, card_id, res.get("text") or OUTLOOK_SIGNIN_FAILED)
    log.info(f"outlook sign-in: {res.get('status')}")
    if res.get("status") == "link" and res.get("state") and osi is not None:
        timer = threading.Timer(osi.LINK_TTL_S + 5, _expire_outlook_link,
                                args=(card_channel, card_id, str(res["state"])))
        timer.daemon = True
        timer.start()


def _expire_outlook_link(card_channel: str, card_id: str, state: str) -> None:
    """The link's time is up: a link no address came back for is dropped
    and leaves the card. One that finished already left it."""
    osi = _outlook_signin_mod()
    if osi is not None and osi.drop_link(state):
        _replace_buttons_with_status(card_channel, card_id, osi.expired_text())


_LAST_LINK_SWEEP = [0.0]
LINK_SWEEP_S = 60


def _sweep_outlook_links() -> None:
    """The links whose timer a restart lost leave their cards: once a
    minute, each link past its time is dropped and its card says so."""
    now = time.time()
    if now - _LAST_LINK_SWEEP[0] < LINK_SWEEP_S:
        return
    _LAST_LINK_SWEEP[0] = now
    osi = _outlook_signin_mod()
    if osi is None:
        return
    for card in osi.drop_expired_links():
        _replace_buttons_with_status(card["channel"], card["id"], osi.expired_text())


@app.action("outlook_signin_cancel")
def on_outlook_signin_cancel(ev: "_chat.ActionEvent"):
    if not _verify_button_user(ev):
        return
    osi = _outlook_signin_mod()
    if osi is not None and osi.drop_card(str(_card_value(ev).get("nonce") or "")) == "ok":
        _replace_buttons_with_status(ev.card.channel, ev.card.id,
                                     ":no_entry_sign: No sign-in started. Outlook stays as it was.")


def _open_channel_action(channel: str, thread_ts: str | None, act: dict) -> None:
    """A staged room request (pending-channel.json). The model cannot create
    Slack channels; it stages {"project": "<id or name>"} and the bot runs
    the same path the `open a channel` command uses, then announces it."""
    if not _rooms_on():
        _announce_room(channel, thread_ts, {"ok": False, "rooms_off": True,
                                            "text": ROOMS_OFF_TEXT})
        log.info("Staged room request refused: rooms are off in this mode")
        return
    query = str(act.get("project") or act.get("name") or "").strip()
    if not query:
        try:
            FRONTEND.post(
                channel=channel, thread_ts=thread_ts or None,
                text=":x: A room was staged without a project; write "
                     "pending-channel.json with {\"project\": \"<id>\"}.")
        except Exception:
            pass
        return
    res = _open_project_channel(channel, thread_ts or "", str(act.get("channel_name") or ""), query)
    log.info(f"Staged room request for {query!r}: {'opened' if res.get('ok') else 'refused'}")
    _announce_room(channel, thread_ts, res)


def _rename_project(project: str, name: str = "", *, room_name: str = "",
                    channel: str = "", source: str = "chat") -> dict:
    """The one rename of a project and its room (preprocessor/project_rename.py)
    in this bot's chat app, under the room lock, for a room the owner room
    record names (_owned_room). Door 1 is a room renamed in the chat app
    (on_message, `source` "room"); door 2 is a staged pending-rename.json
    (_rename_project_action). The scope cache, App Home and Home follow."""
    from preprocessor import project_rename as _project_rename
    res = _project_rename.rename(project, name, frontend=FRONTEND, room_name=room_name,
                                 channel=channel, owned=_owned_room, source=source,
                                 lock=_ROOM_OPEN_LOCK)
    _project_renamed(res)
    return res


def _project_renamed(res: dict) -> None:
    """What follows a rename: the room's cached scope, App Home and Home."""
    if res.get("room"):
        _CHANNEL_SCOPE_CACHE.pop(res["room"], None)
    if res.get("changed"):
        _publish_home()
        _home_rooms_changed()


def _rename_project_action(channel: str, thread_ts: str | None, act: dict) -> None:
    """A staged rename (pending-rename.json, {"project": "<id>", "name":
    "<new name>"}): the model cannot rename a room, so the bot renames the
    project and its room together and says how it went in one line."""
    project = str(act.get("project") or "").strip()
    name = str(act.get("name") or "").strip()
    if not project:
        res = {"ok": False, "text": ":x: The rename named no project. Nothing changed."}
    else:
        res = _rename_project(project, name)
    log.info(f"Staged rename of {project!r}: {'done' if res.get('ok') else 'refused'}: "
             f"{res.get('text', '')[:160]}")
    try:
        FRONTEND.post(channel=channel, thread_ts=thread_ts or None, text=res.get("text", ""))
    except Exception as e:
        log.warning(f"rename answer failed: {e}")


def _finish_project_renames() -> None:
    """Take each rename a stop left unfinished to its end (the bot's start
    and each room hygiene tick run this)."""
    from preprocessor import project_rename as _project_rename
    if not _project_rename.pending():
        return
    for res in _project_rename.finish_pending(frontend=FRONTEND, owned=_owned_room,
                                              lock=_ROOM_OPEN_LOCK):
        _project_renamed(res)
        log.info(f"unfinished rename of {res.get('project') or '?'}: {res.get('text', '')[:160]}")


def _open_rooms_for_new_projects(channel: str, thread_ts: str | None,
                                 run_started: float, label: str) -> int:
    """A project created during this turn gets its #ea- room now: opened,
    the owner invited, the link posted in the thread, a link back to the
    thread posted in the room. The conversation can move there without a
    second command.

    Idempotent: a project that already has a room is left alone, so a
    concurrent dispatch that sees the same new row cannot open a second
    one. A project the owner said Not now to on Home's offer of a room
    (room_offers) while the turn ran gets none. Attribution is by time
    (the store has no run id): the resident lane is serial, and in the
    per-thread lane the worst case is the announcement landing in a
    sibling thread while the room itself is right. Returns the number of rooms opened. With rooms off (the
    assistant mode) the project is registered and no room opens."""
    if not run_started or not _rooms_on():
        return 0
    try:
        from preprocessor import project_store as _ps
        from preprocessor import ea_channels as _ea_channels
        rows = _ps.projects_created_since(run_started - 2)
    except Exception as e:
        log.warning(f"new-project room check failed ({label}): {e}")
        return 0
    opened = 0
    not_now = _home_rooms_not_now() if rows else set()
    for row in rows:
        pid = row.get("id") or ""
        if not pid or row.get("status") != "active" or _ea_channels.for_project(pid):
            continue
        if pid in not_now:
            log.info(f"no room for new project {pid} ({label}): the owner said Not now on Home")
            continue
        try:
            res = _open_project_channel(channel, thread_ts or "", "", pid)
        except Exception as e:
            log.warning(f"room for new project {pid} failed ({label}): {e}")
            continue
        if res.get("ok"):
            opened += 1
            log.info(f"Room opened for new project {pid} ({label})")
        else:
            log.warning(f"room for new project {pid} not opened ({label}): "
                        f"{res.get('text', '')[:160]}")
        _announce_room(channel, thread_ts, res,
                       lead=f":file_folder: *{row.get('name') or pid}* is registered. ")
    return opened
