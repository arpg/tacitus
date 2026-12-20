"""The words of the bot's own commands: the patterns that name a command,
the web chat's names for the conversations and the names the owner gave
them, and the colleague commands (adopt a session, list conversations,
name one, open a room).

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import json
import re
import time
from datetime import datetime, timezone
from preprocessor import brand as _brand
from preprocessor.chatbot.turn_prompt import _session_index_run
from preprocessor.chatbot.room_scope import _channel_scope

# Bound by ea-chat-bot.py once it has made the last of them, before any
# code of this module runs (chatbot.bind): the bot's own objects, never
# replaced after that.
BOUND = (
    "CHANNEL_ID", "CHANNEL_NAME", "EA_DIR", "FRONTEND", "ROOMS_OFF_TEXT", "SCHED_CHANNEL_ID",
    "SCRIPT_DIR", "_open_project_channel", "_open_project_channel_from_thread",
    "_open_session_channel", "_rooms_on",
)
CHANNEL_ID = None
CHANNEL_NAME = None
EA_DIR = None
FRONTEND = None
ROOMS_OFF_TEXT = None
SCHED_CHANNEL_ID = None
SCRIPT_DIR = None
_open_project_channel = None
_open_project_channel_from_thread = None
_open_session_channel = None
_rooms_on = None


_CONVERSATIONS_RE = re.compile(r"^\s*(?:list\s+)?conversations\s*$", re.I)
_VERSION_RE = re.compile(r"^\s*/?version\s*[?.!]?\s*$", re.I)
_ROUTING_RE = re.compile(r"^\s*/?(?:model\s+)?routing\s*[?.!]?\s*$", re.I)
_NAME_THREAD_RE = re.compile(
    r"^\s*(?:name|call)\s+this\s+(?:conversation|thread)\s+(.+?)\s*$", re.I | re.S)
_ROOM_VERB = r"(?:open|create|make|start|spin\s+up)\s+(?:up\s+)?(?:me\s+)?(?:a\s+)?(?:new\s+)?(?:private\s+)?(?:project\s+)?(?:channel|room)"
_OPEN_CHANNEL_RE = re.compile(
    r"^\s*" + _ROOM_VERB +
    r"(?:\s+(?:named|called)\s+(?P<name>[#\w-]+))?"
    r"(?:\s+(?:for|about|on)\s+(?:"
    r"session\s+(?P<session>[0-9a-f-]{36})(?:\s+(?:as|with|model)\s+(?P<model>\S+))?|"
    r"(?P<this>this\s+(?:conversation|thread|session))|"
    r"(?P<thisproj>(?:this|the|the\s+current)\s+project|this|it)|"
    r"(?P<project>.+?)))?\s*[.!]?\s*$", re.I | re.S)
_RESUME_THREAD_RE = re.compile(
    r"^\s*(?:resume|continue|revive)\s+this\s+(?:conversation|thread)\s*$", re.I)
def _dashboard_project_url(project_id: str) -> str:
    try:
        from preprocessor import project_dashboard as _pd
        return _pd.absolute_email_link(f"/?open={project_id}")
    except Exception:
        return ""


# The web chat's own channels by the names its app shows them under
# (webui/app.js, KIND_NAMES), by the channel's kind in the store.
_WEB_CHANNEL_NAMES = {"main": f"Ask {_brand.assistant()}", "dm": "Action requests", "sched": "Scheduling",
                      "digest": "Mail digests"}


def _channel_label(channel_id: str) -> str:
    """Where a conversation lives, for the conversation index: on the web
    chat alone the app's name for its fixed channels, else the channel's
    `#name` (a room's from its scope) or "DM"."""
    if getattr(FRONTEND, "name", "") == "web":
        try:
            row = FRONTEND.store.channel(channel_id) or {}
        except Exception:
            row = {}
        if row.get("kind") in _WEB_CHANNEL_NAMES:
            return _WEB_CHANNEL_NAMES[row["kind"]]
    if channel_id == CHANNEL_ID:
        return f"#{CHANNEL_NAME}" if "CHANNEL_NAME" in globals() else "#ea"
    if SCHED_CHANNEL_ID and channel_id == SCHED_CHANNEL_ID:
        return "#scheduling"
    scope = _channel_scope(channel_id)
    if scope:
        return f"#{scope.get('name') or channel_id}"
    return "DM" if FRONTEND.is_dm(channel_id) else channel_id


# The names the owner gave conversations (`name this conversation`), read
# from the session registry at most once a NAMES_TTL_S; a new name drops it.
_NAMES_CACHE: list = [None, {}]
NAMES_TTL_S = 30.0


def _conversation_names() -> dict:
    """{thread key: name} for the web chat's titles (session_registry.names)."""
    if _NAMES_CACHE[0] is None or time.monotonic() - _NAMES_CACHE[0] > NAMES_TTL_S:
        from preprocessor import session_registry as _sessions_mod
        _NAMES_CACHE[:] = [time.monotonic(), _sessions_mod.names()]
    return _NAMES_CACHE[1]


def _colleague_command(channel: str, thread_ts: str, msg_ts: str,
                       user_msg: str) -> dict | None:
    """The three commands that make threads and channels navigable, the
    installed version and the routing table:

      conversations                      the index of recent threads
      name this conversation <title>     title the current thread
      open a channel for <project>       spawn a private project channel
      version (or /version)              the installed release and its channel
      routing (or /routing)              which model does each task, and why

    Returns None when the message is not one of them; otherwise
    {"ok": bool, "text": reply}. No Claude call on this path."""
    from preprocessor import session_registry as _sessions_mod
    text = (user_msg or "").strip()

    if _VERSION_RE.match(text):
        # The installed release (the tree the services run, which the
        # updater switches), its channel and what the updater last did
        # (docs/updates.md); this process's own tree when it is behind.
        from preprocessor import update_status as _us
        return {"ok": True, "text": _us.version_text(
            _us.live_dir(), _us.private_dir(), EA_DIR, running=SCRIPT_DIR)}

    if _ROUTING_RE.match(text):
        # The owner's routing table (model_routing.py): each task's value,
        # the model it runs on now and the local model's state.
        from preprocessor import model_routing as _mr
        return {"ok": True, "text": "\n".join(_mr.lines())}

    if _CONVERSATIONS_RE.match(text):
        rows = _sessions_mod.recent(limit=12)
        if not rows:
            return {"ok": True, "text": "No conversations in the last two weeks."}
        lines = [":card_index: *Recent conversations* (newest first)"]
        for r in rows:
            age = datetime.now(timezone.utc) - r["last_used"]
            when = ("today" if age.days == 0 else "yesterday" if age.days == 1
                    else f"{age.days}d ago")
            title = r["title"] or f"(untitled, session {r['session_id'][:8]}…)"
            link = ""
            try:
                cid = r["channel"] or channel
                link = FRONTEND.permalink(cid, r["thread_ts"])
            except Exception:
                pass
            where = _channel_label(r["channel"]) if r["channel"] else ""
            tag = f" `{r['model']}`" if r["model"] else ""
            shown = f"<{link}|{title}>" if link else title
            aged = (f"  _(aged out; `resume this conversation` there revives "
                    f"`{r['expired_session_id'][:8]}…`)_"
                    if r.get("expired_session_id") else "")
            lines.append(f"- {shown}  ·  {where} · {when}{tag}  `{r['session_id'][:8]}`{aged}")
        # The other kinds of conversation: shells and session rooms, from
        # the host's own index (a shell has no thread to list from).
        try:
            raw = _session_index_run("--json", "--days", "7", "--limit", "12")
            others = [r for r in (json.loads(raw) if raw else [])
                      if r.get("kind") in ("shell", "room")]
        except Exception:
            others = []
        if others:
            lines.append("*Shells and session rooms on the host*")
            for r in others:
                tag = f" `{r['model']}`" if r.get("model") else ""
                asked = f" · asked: {r['last_prompt']}" if r.get("last_prompt") else ""
                lines.append(f"- {r['where']}{tag} · `{r['session_id'][:8]}`{asked}")
        lines.append("_`name this conversation <title>` renames a thread; "
                     "`adopt session <uuid>` continues a shell session here; "
                     "`resume this conversation` revives an aged-out thread; "
                     + ("`open a channel for this conversation` gives it a room; "
                        if _rooms_on() else "")
                     + "`which model` names the topic's arm, `use claude` / `use qwen` pins it._")
        return {"ok": True, "text": "\n".join(lines)}

    m = _NAME_THREAD_RE.match(text)
    if m:
        title = m.group(1).strip().strip("\"'")
        if not _sessions_mod.describe(thread_ts):
            # first message of a thread: the session does not exist yet,
            # so mint it now (the next message resumes it)
            _sessions_mod.lookup(thread_ts)
            _sessions_mod.remember(thread_ts, channel=channel)
        ok = _sessions_mod.set_title(thread_ts, title)
        _NAMES_CACHE[0] = None
        return {"ok": ok, "text": (f":label: This conversation is now *{title}*."
                                   if ok else ":x: Could not name this thread.")}

    if _RESUME_THREAD_RE.match(text):
        # A thread whose session aged out (MAX_AGE_DAYS) got a fresh one
        # on its next message; the old id is kept on the row, and this
        # re-adopts it.
        row = _sessions_mod.describe(thread_ts) or {}
        meta = row.get("meta") or {}
        old = meta.get("expired_session_id", "")
        if not old:
            if row.get("session_id"):
                return {"ok": True,
                        "text": (f":link: This thread is already live on session "
                                 f"`{row['session_id'][:8]}…`; just keep talking.")}
            return {"ok": False,
                    "text": ":x: This thread has no earlier session to resume."}
        try:
            _sessions_mod.adopt(thread_ts, old, source="resume-thread",
                                model=meta.get("model", ""))
        except (ValueError, FileNotFoundError) as e:
            return {"ok": False, "text": f":x: Could not resume `{old[:8]}…`: {e}"}
        return {"ok": True,
                "text": (f":link: Resumed session `{old[:8]}…` for this thread. "
                         f"Your next message continues it with its whole memory.")}

    m = _OPEN_CHANNEL_RE.match(text)
    if m and not _rooms_on():
        return {"ok": True, "text": ROOMS_OFF_TEXT}
    if m:
        if m.group("session") or m.group("this"):
            sid = (m.group("session") or "").lower()
            if not sid:
                row = _sessions_mod.describe(thread_ts)
                if not row:
                    # the very first message of a thread: give it a session
                    sid, _, _ = _sessions_mod.lookup(thread_ts)
                    _sessions_mod.remember(thread_ts, channel=channel)
                else:
                    sid = row.get("session_id", "")
            model = m.group("model") or ""
            if not model:
                row = _sessions_mod.describe(_sessions_mod.find_thread(sid) or "")
                if row:
                    model = (row.get("meta") or {}).get("model", "")
            return _open_session_channel(sid, model=model)
        if m.group("thisproj") or not (m.group("project") or m.group("name")):
            # "open a channel for this project", "…for it", or a bare
            # "open a channel": the project is whatever this thread is
            # about, read from the room, the thread and its ledger items.
            return _open_project_channel_from_thread(channel, thread_ts)
        return _open_project_channel(channel, thread_ts,
                                     m.group("name") or "", m.group("project") or "")
    return None
