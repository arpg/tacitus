"""The staged-action claim protocol: the files a turn stages for a
button, claimed by one consumer through an atomic rename, with the
staging tokens and the recovery of claims a crash left behind; and the
thread a staged action posts in.

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import json
import logging
import os
import re
import time
import uuid
from preprocessor import chat as _chat, resident_io as _resident_io

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py when it imports this module (chatbot.bind):
# the bot's own objects, made once at its start and never replaced.
BOUND = ("EA_DIR", "FRONTEND")
EA_DIR = None
FRONTEND = None


# === staged-action claim protocol =========================================
#
# The LLM stages calendar/invite confirmations by writing a JSON file into
# ~/.ea/state (the contract CLAUDE.md gives the resident). Three consumers
# want it: the post-run scan of the mono lane, the post-run scan of the
# resident lane, and the 60 s out-of-band sweeper. A non-atomic
# exists() -> read_text() -> unlink() lets the sweeper steal a live
# dispatch's event mid-turn, and lets two live buttons exist for one event.
#
# ONE OWNER, taken by an atomic rename:
#   * _claim_staged_file() moves state/<name>.json into state/event-claims/
#     under a unique name. os.rename is atomic on POSIX, so exactly one
#     consumer wins a given staged write and the loser sees nothing.
#   * the winner then works from the file IT moved. Nothing ever deletes
#     state/<name>.json by name, so a delete cannot destroy a newer staged
#     write nobody has read.
#   * the sweeper is a FALLBACK: it claims only files old enough that no
#     dispatch can still be writing them, and it attributes what it claims
#     to a thread instead of dumping it at the channel root.
#
# Writer contract: a bare JSON object, or a JSON array of them, at the
# documented path. Two OPTIONAL keys are honoured, "thread_ts" and
# "channel", which pin the confirmation to the conversation that asked
# for it.
#
# Staging tokens. A per-thread turn's prompt names its session's token
# (session_registry.stage_token), and the turn writes
# state/<name>.<token>.json in place of state/<name>.json. Two turns that
# stage at the same time then never write over each other, and a turn's
# claim takes its own token's files and the bare names staged during the
# run, never another conversation's tokened file. The sweepers take every
# token; a payload with no routing keys goes to the thread whose session
# has the token. A claim keeps the bare name, so recovery reads it the
# same way. The bare name stays valid for the lanes with no token (the
# resident, a cron, a plugin's own job).

STAGED_ACTION_FILES = (
    ("event_create", "pending-event.json"),
    ("event_update", "pending-event-update.json"),
    ("event_delete", "pending-event-delete.json"),
    ("schedule_send", "pending-schedule-send.json"),
    # A room for an EXISTING project, asked for in words: the model stages
    # {"project": "<id or name>", "thread_ts": ...}; the bot opens it.
    ("open_channel", "pending-channel.json"),
    # A project renamed in words: the model stages {"project": "<id>",
    # "name": "<new name>"}; the bot renames the project and its room
    # together (_rename_project_action, project_rename.py).
    ("rename_project", "pending-rename.json"),
    # A site publish or an Overleaf push of one commit (publish_gate.py):
    # {"site"|"overleaf": ..., "commit": "<sha>", "thread_ts": ...}.
    ("publish", "pending-publish.json"),
    ("browser", "pending-browser.json"),
    # A Teams message (teams_cards.py): {"chat_id" or "email": ..., "body": ...}.
    ("teams_chat", "pending-teams-chat.json"),
    # A Google sign-in link for the user (google_signin.py):
    # {"account": "<address>", "service": "drive", "thread_ts": ...}. The
    # bot posts the link; nothing is signed in until the user approves.
    ("google_signin", "pending-google-signin.json"),
)


def _plugin_card_files(core) -> tuple:
    """(action type, file) for each card an enabled plugin declares
    (docs/plugins.md), read from the owner's lock once at startup. A file
    that a core action already uses is skipped: the core keeps it."""
    try:
        from preprocessor import plugin_registry as _plugins
        taken = {name for _t, name in core}
        out = []
        for action_type, name in _plugins.card_pending_files():
            if name in taken:
                log.warning(f"plugin card {action_type}: {name} is a core staged file; skipped")
                continue
            taken.add(name)
            out.append((action_type, name))
        return tuple(out)
    except Exception as e:
        log.warning(f"plugin cards unavailable: {e}")
        return ()


STAGED_ACTION_FILES = STAGED_ACTION_FILES + _plugin_card_files(STAGED_ACTION_FILES)
# The out-of-band sweepers split the file set between them so they never
# contend for the same staged write. Every staged file must land in exactly
# one of these sets: one that belongs to no sweeper sits on disk with no
# buttons whenever it is written outside a dispatch, which is the silent
# drop this protocol exists to prevent (see test_schedule_send_flow).
CALENDAR_ACTION_FILES = tuple(f for f in STAGED_ACTION_FILES
                              if f[0].startswith("event_"))
SCHEDULE_ACTION_FILES = tuple(f for f in STAGED_ACTION_FILES
                              if f[0] == "schedule_send")
CHANNEL_ACTION_FILES = tuple(f for f in STAGED_ACTION_FILES
                             if f[0] in ("open_channel", "rename_project"))
PUBLISH_ACTION_FILES = tuple(f for f in STAGED_ACTION_FILES
                             if f[0] == "publish")
GOOGLE_SIGNIN_ACTION_FILES = tuple(f for f in STAGED_ACTION_FILES
                                   if f[0] == "google_signin")
BROWSER_ACTION_FILES = tuple(f for f in STAGED_ACTION_FILES if f[0] == "browser")
TEAMS_ACTION_FILES = tuple(f for f in STAGED_ACTION_FILES if f[0] == "teams_chat")
PLUGIN_ACTION_FILES = tuple(f for f in STAGED_ACTION_FILES
                            if f[0].startswith("plugin_card:"))

# Keys the bot reads off a staged payload for routing rather than content.
STAGED_ROUTING_KEYS = ("thread_ts", "channel")


def _event_claims_dir() -> "Path":
    """Where a claimed staged file waits while its buttons are posted: the
    owner-private dir, so the claim is out of the resident's reach."""
    d = _chat.private_dir() / "event-claims"
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    return d


def _read_claim(path) -> str:
    """The text of a claimed file. The claim is the resident's inode moved
    into the private dir, so it is opened without following a link and
    taken only as a single-linked regular file: a link cannot hand the
    bot a file only the owner may read."""
    import stat
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                 | getattr(os, "O_CLOEXEC", 0))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise OSError(f"{path} is not a plain single-linked file")
        chunks = []
        while True:
            b = os.read(fd, 65536)
            if not b:
                break
            chunks.append(b)
    finally:
        os.close(fd)
    return b"".join(chunks).decode("utf-8")


def _claim_across_devices(src, claim) -> bool:
    """The claim when the state dir and the private dir are on different
    filesystems: a rename inside the resident's space picks the one winner
    (with the resident's access), then the winner copies the text it reads
    as the resident into the private claim and drops the moved entry."""
    moving = src.with_name(f".{src.name}.claiming.{uuid.uuid4().hex[:8]}")
    if not _resident_io.move(src, moving):
        return False
    try:
        text = _resident_io.read_text(moving)
        if text is None:
            return False
        fd = os.open(claim, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        return True
    finally:
        try:
            os.unlink(moving)
        except OSError:
            pass


def _staged_name(filename: str, token: str) -> str:
    """The name a staging token gives a staged file: pending-event.json
    under token 0a1b2c3d is pending-event.0a1b2c3d.json."""
    stem, _, ext = filename.rpartition(".")
    return f"{stem}.{token}.{ext}"


def _staged_tokens(filename: str) -> list[str]:
    """The tokens of the staged copies of `filename` in state/."""
    stem, _, ext = filename.rpartition(".")
    pattern = re.compile(re.escape(stem) + r"\.([0-9a-f]{8})\." + re.escape(ext))
    try:
        names = os.listdir(EA_DIR / "state")
    except OSError:
        return []
    return sorted(m.group(1) for m in map(pattern.fullmatch, names) if m)


def _staged_exists(filename: str, token: str = "") -> bool:
    """A staged copy of `filename` is on disk: the bare name, or the one
    under `token`."""
    state = EA_DIR / "state"
    return (state / filename).exists() or bool(
        token and (state / _staged_name(filename, token)).exists())


def _token_route(token: str) -> dict:
    """The route of a staged file that names none: the thread of the
    session whose staging token it carries, and that thread's channel."""
    try:
        from preprocessor import session_registry as _sessions
        thread, meta = _sessions.by_stage_token(token)
    except Exception as e:
        log.warning(f"staging token {token} has no thread: {e}")
        return {}
    if not thread:
        return {}
    return {k: v for k, v in (("thread_ts", thread), ("channel", meta.get("channel"))) if v}


def _claim_staged_file(filename: str, min_age_s: float = 0.0,
                       newer_than: float = 0.0, token: str = ""):
    """Atomically take ownership of one staged pending-*.json.

    Returns (claim_path, mtime) or None. The rename is the claim: two
    consumers racing the same file cannot both win, and the winner holds
    the exact inode it validated.

    min_age_s   -- refuse a file younger than this (sweeper: leave a file a
                   live dispatch may still be finishing).
    newer_than  -- refuse a file whose mtime predates this wall time (a
                   dispatch claims only what was staged during its own run).
    token       -- claim the copy staged under this token
                   (_staged_name); the claim keeps the bare name.
    """
    src = EA_DIR / "state" / (_staged_name(filename, token) if token else filename)
    try:
        st = src.stat()
    except OSError:
        return None
    if min_age_s and (time.time() - st.st_mtime) < min_age_s:
        return None
    if newer_than and st.st_mtime < newer_than:
        return None
    claim = (_event_claims_dir()
             / f"{filename}.{os.getpid()}.{uuid.uuid4().hex[:8]}")
    try:
        os.rename(src, claim)
    except OSError as e:
        import errno
        if e.errno != errno.EXDEV or not _claim_across_devices(src, claim):
            return None      # another consumer won it, or it vanished
    return claim, st.st_mtime


def _release_claim(claim_path) -> None:
    """Drop a claimed file. Only ever the path WE renamed, never a name a
    newer write could have taken over."""
    try:
        claim_path.unlink()
    except OSError:
        pass


def _staged_actions_from(action_type: str, data) -> list[dict]:
    """Turn one staged payload into the action dicts the posters consume.

    A JSON ARRAY fans out: one staged file produces N buttons in one pass
    instead of forcing a round trip per event. Create, update and delete
    all fan out, so a multi-reschedule is not read, deleted and dropped.
    """
    if not data:
        return []
    if action_type.startswith("plugin_card:"):
        items = data if isinstance(data, list) else [data]
        items = [i for i in items if isinstance(i, dict) and i]
        return [{"action": action_type, "items": items}] if items else []
    items = data if isinstance(data, list) else [data]
    items = [i for i in items if isinstance(i, dict)]
    if not items:
        return []
    if action_type == "event_create":
        if len(items) > 1:
            return [{"action": "event_create_multi", "events": items}]
        return [{"action": "event_create", **items[0]}]
    return [{"action": action_type, **it} for it in items]


def _route_from(data) -> dict:
    """The optional routing keys a staged payload may carry. Absent from a
    bare payload, which is the documented contract and stays valid."""
    items = data if isinstance(data, list) else [data]
    for item in items:
        if isinstance(item, dict):
            route = {k: item.get(k) for k in STAGED_ROUTING_KEYS
                     if item.get(k)}
            if route:
                return route
    return {}


def _claim_event_actions(min_age_s: float = 0.0, newer_than: float = 0.0,
                         files=None, token: str = "",
                         any_token: bool = False) -> list[dict]:
    """Claim every eligible staged file and return the actions in them.

    Each action carries `_route` = {"thread_ts", "channel"} taken from the
    payload when the writer supplied it (else, for a tokened file, the
    thread of the session with that token), plus `_mtime` so a caller can
    ask which dispatch could have written it.

    The bare names always; with `token`, that token's copies too, at any
    age (they are the run's own conversation's); with `any_token` (the
    sweepers), every token's copies.

    All the staged files are collected in ONE pass, so a scan cannot leave
    the rest of them for a racing poller."""
    actions: list[dict] = []
    for action_type, filename in (files if files is not None
                                  else STAGED_ACTION_FILES):
        copies = [("", newer_than)]
        if any_token:
            copies += [(t, newer_than) for t in _staged_tokens(filename)]
        elif token:
            copies.append((token, 0.0))
        for tok, since in copies:
            actions += _claim_staged_copy(action_type, filename, tok,
                                          min_age_s=min_age_s, newer_than=since)
    return actions


def _claim_staged_copy(action_type: str, filename: str, token: str, *,
                       min_age_s: float, newer_than: float) -> list[dict]:
    """The actions in one staged copy of `filename`, claimed; [] when
    there is none to claim."""
    claimed = _claim_staged_file(filename, min_age_s=min_age_s,
                                 newer_than=newer_than, token=token)
    if not claimed:
        return []
    claim_path, mtime = claimed
    actions: list[dict] = []
    try:
        try:
            data = json.loads(_read_claim(claim_path))
        except Exception as e:
            log.warning(f"staged {filename} is unparseable, discarded: {e}")
            return []
        route = _route_from(data) or (_token_route(token) if token else {})
        for action in _staged_actions_from(action_type, data):
            action["_route"] = route
            action["_mtime"] = mtime
            actions.append(action)
    finally:
        _release_claim(claim_path)
    return actions


def _recover_abandoned_claims(older_than_s: float, files=None) -> list[dict]:
    """Re-open claim files whose owner died before it finished posting.

    A claim is held for the few seconds it takes to post the buttons, so a
    claim file older than a dispatch window means the bot restarted (or
    crashed) mid-processing. Without this the staged event would be lost in
    the claims directory, which is the same silent-drop the whole protocol
    exists to prevent."""
    actions: list[dict] = []
    try:
        entries = sorted(_event_claims_dir().iterdir())
    except OSError:
        return actions
    for path in entries:
        try:
            st = path.stat()
        except OSError:
            continue
        if (time.time() - st.st_mtime) < older_than_s:
            continue
        action_type = next(
            (t for t, name in (files if files is not None
                               else STAGED_ACTION_FILES)
             if path.name.startswith(name + ".")), "")
        if not action_type:
            continue
        try:
            try:
                data = json.loads(_read_claim(path))
            except Exception as e:
                log.warning(f"abandoned claim {path.name} is unparseable, "
                            f"discarded: {e}")
                continue
            log.warning(f"recovering abandoned staged action from "
                        f"{path.name}")
            for action in _staged_actions_from(action_type, data):
                action["_route"] = _route_from(data)
                action["_mtime"] = st.st_mtime
                actions.append(action)
        finally:
            _release_claim(path)
    return actions


def _remote_llm_note(fn_name: str, *args) -> None:
    """Bookkeeping for the experimental remote-LLM shadow run
    (docs/remote-llm.md). A no-op while the experiment is off; never
    raises."""
    try:
        from preprocessor import sched_agent as _sched_agent
        getattr(_sched_agent, fn_name)(*args)
    except Exception:
        pass
    if fn_name == "note_event_outcome":
        # The model A/B counts the same button in the topic's arm.
        try:
            from preprocessor import model_arms as _arms
            _arms.note_event_outcome(*args)
        except Exception:
            pass


def _thread_channel(thread_ts: str) -> str | None:
    """The channel a thread key names: the web chat channel that holds it
    (_web_thread_channel). None for a key that names no channel (a Slack
    ts)."""
    return _web_thread_channel(thread_ts)


def _web_thread_channel(thread_ts: str) -> str | None:
    """The web chat channel that holds thread `thread_ts`, from the web
    front end's store (`thread_channel`): a web key (`t<seq>`, or a
    message's `w<seq>`), or the `stream:<id>:topic:<topic>` key a thread
    imported from Zulip kept. The store gives the channel's id now. None
    for any other key (a Slack ts), on any other front end, a composite
    included (its keys are the primary's), and for a key the store does
    not hold."""
    key = str(thread_ts or "")
    if not re.fullmatch(r"[tw]\d+|stream:\d+:topic:.+", key):
        return None
    find = getattr(FRONTEND, "thread_channel", None)
    if not callable(find):
        return None
    try:
        return find(key) or None
    except Exception as e:
        log.warning(f"web chat thread lookup failed: {e}")
        return None
