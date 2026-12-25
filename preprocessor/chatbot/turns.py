"""A turn's clocks, the words the owner typed for it, and the registry of
the turns running now: the in-flight message keys, one lock per session,
and each dispatch with its run id, kept in memory and mirrored to the
owner-private bot-inflight.json for a restart and the deploy hook.

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import logging
import threading
import time
import uuid
import preprocessor.owner_runs as _owner_runs
import preprocessor.owner_staged as _owner_staged
from preprocessor import atomic_io as _atomic, chat as _chat

log = logging.getLogger("ea-chat-bot")


# A turn's clocks (preprocessor/turn_watch.py). A turn that keeps calling
# tools is working, however long: the heartbeat says what it does and
# `cancel` ends it. STALL_SECONDS of silence on the stream (a hung tool
# call) stops it; TIMEOUT_SECONDS is the ceiling for the whole turn.
STALL_SECONDS = 600
TIMEOUT_SECONDS = 3600
# A turn in a project or session room: its specialist works a whole brief
# in one turn.
ROOM_TIMEOUT_SECONDS = 3600


# Track in-flight requests to avoid double-processing.
# KEY DISCIPLINE: the key is the *message* ts of the Slack event that
# started the work, the same value on_message adds and the worker's finally
# discards. thread_ts (the thread ROOT) is a different value for every
# thread reply, so discarding on it evicts the parent's still-in-flight
# key. Only the worker that added a key may discard it; button handlers
# never discard.
_active_lock = threading.Lock()
_active_threads: set[str] = set()
# One run per session at a time. A second message in a thread whose
# session is mid-turn waits under an hourglass and starts, with eyes, when
# the turn before it has posted.
_SESSION_LOCKS: dict[str, threading.Lock] = {}
_SESSION_LOCKS_GUARD = threading.Lock()
SESSION_WAIT_MAX_S = 20 * 60


def _session_lock(session_id: str) -> threading.Lock:
    with _SESSION_LOCKS_GUARD:
        lock = _SESSION_LOCKS.get(session_id)
        if lock is None:
            lock = _SESSION_LOCKS[session_id] = threading.Lock()
        return lock


# ---------------------------------------------------------------------------
# Dispatch run identity
# ---------------------------------------------------------------------------
# Every Claude dispatch gets an id. It is stamped into the Claude
# subprocess env as EA_RUN_ID (so draft-journal records are attributable)
# and registered here while the turn runs, so the out-of-band pollers can
# tell "nobody is working" from "a turn is mid-flight" and can attribute an
# orphaned staging file to the one dispatch that could have written it.
_dispatch_lock = threading.Lock()
_active_dispatches: dict[str, dict] = {}   # run_id -> {channel, thread_ts, ...}

# Every registration expires, so a dispatch that dies without unregistering
# cannot pin the sweepers into "busy" forever. It outlasts the longest
# mono turn: a room turn and then its reply check.
DISPATCH_TTL_S = ROOM_TIMEOUT_SECONDS + TIMEOUT_SECONDS + 300
DISPATCH_TIMEOUT_TTL_S = 2400   # a turn that blew its await window is still running


def _new_run_id(*, proactive: bool = False) -> str:
    """Short, unique, sortable-ish id for one dispatch. A proactive
    scheduler's turn carries draft_gate.PROACTIVE_PREFIX: no owner typed
    its request, so the draft gate holds the owner's earlier word against
    its drafts (draft_gate.cron_refusal)."""
    rid = f"{int(time.time() * 1000):x}-{uuid.uuid4().hex[:12]}"
    if proactive:
        from preprocessor import draft_gate as _dg
        return _dg.PROACTIVE_PREFIX + rid
    return rid


def _prune_dispatches_locked() -> None:
    now = time.time()
    for rid in [r for r, d in _active_dispatches.items()
                if d["expires_at"] <= now]:
        _active_dispatches.pop(rid, None)


def _inflight_file():
    """Owner-only: each row is re-dispatched as the owner's message after a
    restart, so it lives in the private dir and no copy from the resident's
    space is ever taken. A row's `owner_typed` is the proof a draft verb
    reads that the run is a chat turn the owner started
    (item_context.owner_run, INFLIGHT_FILE)."""
    return _chat.private_dir() / "bot-inflight.json"


# How soon a registry that was not written is written again.
PERSIST_RETRY_S = 5.0
_persist_retry: list = []   # the timer that waits to write it


def _persist_again() -> None:
    with _dispatch_lock:
        _persist_retry.clear()
        _persist_inflight_locked()


def _persist_inflight_locked() -> bool:
    """Mirror the live dispatches to disk, so a restart can re-dispatch
    what it interrupted, the deploy hook can wait for an idle bot and the
    mail mediator can tell a turn from any other run
    (item_context.run_standing). False when it was not written; it is then
    tried again until it is, since a turn that ended must leave the file
    and one that began must reach it."""
    try:
        data = {rid: {k: v for k, v in d.items() if k != "expires_at"}
                for rid, d in _active_dispatches.items()}
        _atomic.write_json(_inflight_file(), data, mode=0o600, indent=None)
    except Exception as e:
        # The registry in memory is the truth for this process. The mail
        # mediator reads the mirror, and holds a turn it does not name to
        # the limits of a scheduled run.
        log.warning(f"the registry of running turns was not written ({str(e)[:120]}); "
                    "it is tried again")
        if not _persist_retry:
            timer = threading.Timer(PERSIST_RETRY_S, _persist_again)
            timer.daemon = True
            _persist_retry.append(timer)
            timer.start()
        return False
    return True


def _register_dispatch(run_id: str, channel: str, thread_ts: str | None,
                       ttl_s: float = DISPATCH_TTL_S, *, lane: str = "mono",
                       msg_ts: str = "", user_msg: str = "", user_id: str = "",
                       is_thread_reply: bool = False, session_key: str = "",
                       room_project: str = "") -> None:
    # The owner typed this turn's message (owner_staged keeps it as typed):
    # the proof a draft verb asks before it revises a draft he edited.
    try:
        owner_typed = bool(msg_ts) and _owner_staged.holds(msg_ts)
    except Exception:
        owner_typed = False
    # The words he typed in it (none for a tap, those around a pasted
    # block), which a letter decision's words are checked against
    # (item_context.run_words); whether it carries a pasted block
    # (`work_order`) or asks for a Claude file (`handoff`, read by
    # item_context.run_turn).
    try:
        words = _owner_staged.typed(msg_ts) if msg_ts else ""
        said = _TURN_WORDS.get(str(msg_ts or "")) or {}
    except Exception:
        words, said = "", {}
    with _dispatch_lock:
        _prune_dispatches_locked()
        _active_dispatches[run_id] = {
            "channel": channel, "thread_ts": thread_ts, "lane": lane,
            "msg_ts": msg_ts, "user_msg": user_msg[:6000], "user_id": user_id,
            "is_thread_reply": is_thread_reply, "session_key": session_key,
            "room_project": room_project, "owner_typed": owner_typed,
            "owner_words": words[:4000], "work_order": said.get("kind") == "order",
            "handoff": bool(said.get("handoff")),
            "owner_sent": str(msg_ts or "") in _OWNER_SENT,
            "started_at": time.time(), "expires_at": time.time() + ttl_s,
        }
        _persist_inflight_locked()


# The variable that tells the ledger CLI a turn runs in a project room
# (project_store.ROOM_PROJECT_ENV): a row the turn adds, or an unplaced
# row it changes, goes under the room's project at once
# (project_store.room_link), so the briefing never guesses its room from
# words.
ROOM_PROJECT_ENV = "EA_ROOM_PROJECT"


def _room_env(run_id: str) -> dict:
    """{ROOM_PROJECT_ENV: project} for a registered turn in a project
    room; {} for any other turn. Every run of the turn (Claude, its
    resume and reruns, the Codex arm) carries it."""
    with _dispatch_lock:
        pid = str((_active_dispatches.get(run_id) or {}).get("room_project") or "")
    return {ROOM_PROJECT_ENV: pid} if pid else {}


def _extend_dispatch(run_id: str, ttl_s: float) -> None:
    """Keep a timed-out turn registered: it is still running in the pane and
    may still stage a calendar file that belongs to its thread."""
    with _dispatch_lock:
        entry = _active_dispatches.get(run_id)
        if entry:
            entry["expires_at"] = time.time() + ttl_s


def _renew_dispatch(run_id: str) -> None:
    """A turn can run the model more than once (a failed resume, a retry,
    a hand-over to Claude, the reply check), each for its own full time.
    Each start counts the entry's life anew, so the turn stays registered,
    and proven to the mail mediator (item_context._entry_of), to its end.
    An entry that is gone stays gone."""
    with _dispatch_lock:
        entry = _active_dispatches.get(run_id)
        if entry:
            now = time.time()
            entry["renewed_at"] = now
            entry["expires_at"] = max(float(entry.get("expires_at") or 0), now + DISPATCH_TTL_S)
            _persist_inflight_locked()


def _checked_runner(run_id: str, run):
    """The reply check's runner, which changes nothing. The pass runs under
    the turn's own run id after the turn's own work ended, so the id is
    marked first (owner_runs.mark_checked) and the mail mediator then lets
    it read only. The mark stays: a request the pass wrote can be handled
    after the pass, or the turn, has ended. A mark that cannot be kept
    raises, so no pass runs without it and the first reply posts."""
    def held(text: str):
        try:
            _owner_runs.mark_checked(run_id)
        except Exception as e:
            raise RuntimeError(f"the reply check could not be marked ({str(e)[:120]})") from e
        return run(text)
    return held


def _unregister_dispatch(run_id: str) -> None:
    with _dispatch_lock:
        _active_dispatches.pop(run_id, None)
        _persist_inflight_locked()


def _resident_dispatch_live() -> bool:
    """A resident turn is still registered: it frees the pane's slot before
    it posts its reply and claims its own drafts, so the slot alone says
    nothing about who owns a record written in that gap."""
    with _dispatch_lock:
        _prune_dispatches_locked()
        return any(d.get("lane") == "resident" for d in _active_dispatches.values())


def _mono_dispatches_active() -> int:
    """Dispatches a restart would kill: the per-thread runs. A resident
    turn survives a restart in its own pane and the pending registry
    delivers its reply late."""
    with _dispatch_lock:
        _prune_dispatches_locked()
        return sum(1 for d in _active_dispatches.values() if d.get("lane") != "resident")


def _dispatches_active() -> int:
    with _dispatch_lock:
        _prune_dispatches_locked()
        return len(_active_dispatches)


def _dispatch_that_could_have_written(mtime: float) -> dict | None:
    """The single live dispatch that was already running at `mtime`.

    Returns None when nothing was running (an out-of-band writer) or when
    more than one was (ambiguous — the sweeper falls back to the channel
    root rather than guessing a thread)."""
    with _dispatch_lock:
        _prune_dispatches_locked()
        candidates = [d for d in _active_dispatches.values()
                      if d["started_at"] <= mtime]
    return candidates[0] if len(candidates) == 1 else None


# What each message the bot took as the owner's carries (owner_words): the
# kind ("typed", "tap", "order"), the words he typed in it, whether it asks
# for a file for the Claude app, and for such an ask the hand-off setting
# and the proof on his typed words (handoff_file.py). By message id.
_TURN_WORDS: dict[str, dict] = {}
_TURN_WORDS_MAX = 256


# The messages the owner sent himself, by message id: the live handler, the
# restart catch-up and a replayed turn note each one. A turn whose message
# is not here is one the bot built (a hand-off, a scheduling follow-up, a
# card's turn): its text may quote mail, so nothing in it is a pasted link
# or a command of his (turn_gate._turn_gate).
_OWNER_SENT: dict[str, bool] = {}


def _note_owner_sent(ts: str) -> None:
    """Note that the owner sent the message `ts` himself."""
    if not ts:
        return
    while len(_OWNER_SENT) >= _TURN_WORDS_MAX:
        _OWNER_SENT.pop(next(iter(_OWNER_SENT)))
    _OWNER_SENT[str(ts)] = True


def _keep_owner_words(ts: str, text: str, raw: dict | None, files: bool = False) -> dict:
    """Keep what the owner typed in his message `ts` before any line the bot
    adds (owner_staged.remember): all of a typed message, none of a tap's
    fixed text, the words around a pasted return block. A message whose
    typed words differ from its text is noted for later checks against his
    messages (owner_staged.note_typed), and so is a message with `files`
    and every web message: in shadow mode the primary shows a web message
    as the bot's post (a web upload with no words as its file names, and a
    file's name is never his words), and the close check counts such a
    message only through its note. A hand-off ask reads by the hand-off
    setting, not as a turn he started. Returns what _TURN_WORDS keeps for
    it."""
    from preprocessor import owner_words as _ow, signin_addresses as _addresses
    # A pasted sign-in address is kept with its code left out.
    text = _addresses.redact(text)
    kind, words = _ow.typed_words(text, raw)
    handoff = kind != "order" and _ow.is_handoff_ask(text)
    _owner_staged.remember(ts, words, started=kind != "tap" and not handoff, handoff=handoff)
    web = isinstance(raw, dict) and raw.get("source") == "web"
    if files or web or words != text:
        _owner_staged.note_typed(ts, words)
    rec: dict = {"kind": kind, "words": words, "handoff": handoff}
    if handoff:
        from preprocessor import handoff_file as _hf, item_context as _ic
        rec["mode"] = _hf.setting()
        rec["proof"] = _ic.typed_turn(ts) if words.strip() else None
    while len(_TURN_WORDS) >= _TURN_WORDS_MAX:
        _TURN_WORDS.pop(next(iter(_TURN_WORDS)))
    _TURN_WORDS[str(ts)] = rec
    log.info(f"owner words for {ts}: {kind}" + (" (a hand-off ask)" if handoff else ""))
    return rec
