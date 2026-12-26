"""The resident's dispatch (resident_bridge.py): a message run in the
long-lived resident session, with what follows its run (drafts, staged
cards, files); and the files a reply names by full path, attached once
to its thread.

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import logging
import os
import threading
import time
import turn_usage as _turn_usage
from preprocessor import brand as _brand, reply_files as _reply_files
from preprocessor.chatbot.turns import (
    DISPATCH_TIMEOUT_TTL_S, _extend_dispatch, _new_run_id, _register_dispatch,
    _unregister_dispatch,
)
from preprocessor.chatbot.claude_run import _GMAIL_TOOL_USE_RE
from preprocessor.chatbot.turn_prompt import (
    _build_scheduling_context, _detect_needed_modules, _detect_skills_logic,
    _load_briefing_extract,
)
from preprocessor.chatbot.staged_claims import _claim_event_actions
from preprocessor.chatbot.send_cards import (
    _begin_run_tally, _post_new_draft, _post_unjournalled_gmail_drafts, _warn_if_button_promised,
)
from preprocessor.chatbot.drafts import _reconfirm_updated_drafts, _retire_deleted_drafts
from preprocessor.chatbot.staged_posting import _post_claimed_actions
from preprocessor.chatbot.room_scope import _channel_scope

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py once it has made the last of them, before any
# code of this module runs (chatbot.bind): the bot's own objects, never
# replaced after that.
BOUND = (
    "CHANNEL_ID", "EA_BOT_HOME", "FRONTEND", "_note_resident_completion",
    "_open_rooms_for_new_projects", "_smart_chunk", "_swap_reaction", "fetch_thread_history",
)
CHANNEL_ID = None
EA_BOT_HOME = None
FRONTEND = None
_note_resident_completion = None
_open_rooms_for_new_projects = None
_smart_chunk = None
_swap_reaction = None
fetch_thread_history = None


# The files posted to each thread, from the outbox and from replies.
_SENT_FILES = _reply_files.SentLog()


def _file_digest(path) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _attach_reply_files(channel: str, thread_ts: str | None, reply: str,
                        commands=(), label: str = "", *,
                        handoff: dict | None = None, run_id: str = "") -> int:
    """Attach to the thread the files the reply names by full path
    (preprocessor/reply_files.py), whenever they were written: a reply that
    names a file an earlier turn made brings it too. `commands` are the
    turn's Bash commands, so a file it uploaded itself is not sent twice.
    Each file is read as the resident, with the size check on the
    descriptor it is read from. A file for the Claude app (<name>.claude.md,
    which the app offers to send to Claude) goes only from a hand-off ask's
    turn (`handoff`, _TURN_WORDS), as code's copy with its header
    (handoff_file.build); any other turn's stays a path, and one line says
    why. Returns how many files were attached."""
    from preprocessor import chat_outbox as _outbox
    if not reply:
        return 0
    paths = _reply_files.named_paths(reply, EA_BOT_HOME)
    if not paths:
        return 0
    own = _reply_files.uploaded_names(commands)
    sent = 0
    for path in paths:
        if sent >= _reply_files.MAX_ATTACH_FILES:
            log.info(f"reply files ({label}): {len(paths) - sent} more not "
                     f"attached (limit {_reply_files.MAX_ATTACH_FILES})")
            break
        name = os.path.basename(path)
        if name in own:
            continue
        try:
            safe = _outbox.materialize_for_owner(
                path, max_bytes=_reply_files.MAX_ATTACH_BYTES, fallback=False)
        except Exception as e:
            log.info(f"reply file not attached ({label}): {path}: {e}")
            continue
        up = str(safe)
        try:
            claude = _reply_files.is_handoff_name(name)
            if claude and not handoff:
                log.info(f"reply file not attached ({label}): {path}: not a hand-off ask's turn")
                FRONTEND.post(channel=channel, thread_ts=thread_ts,
                              text=f":information_source: {name} is not attached: a file for Claude "
                                   "comes only when you ask for one. To get it, type: make a Claude handoff file.")
                continue
            if not _SENT_FILES.first_time(thread_ts, _file_digest(safe)):
                continue
            if claude:
                up = _handoff_copy(str(safe), name, channel, thread_ts or "", run_id, handoff)
            FRONTEND.upload(channel, up, thread_ts=thread_ts,
                            filename=name, title=name)
            sent += 1
            log.info(f"reply file attached ({label}): {path} -> {thread_ts}")
        except Exception as e:
            log.warning(f"reply file upload failed ({label}): {path}: {e}")
        finally:
            _outbox.discard_materialized(safe)
            if up != str(safe):
                try:
                    os.unlink(up)
                except OSError:
                    pass
    return sent


def _handoff_copy(src: str, name: str, channel: str, thread_ts: str, run_id: str,
                  handoff: dict) -> str:
    """Code's copy of a hand-off file in a private temp file: its header on
    what the file holds, the model's text, and the kept items the owner's
    typed words put in (handoff_file.build, which also records it)."""
    import tempfile
    from preprocessor import handoff_file as _hf
    with open(src, "rb") as f:
        data = f.read()
    out = _hf.build(data, name=name, channel=channel, thread=thread_ts, run_id=run_id,
                    mode=str(handoff.get("mode") or "off"), words=str(handoff.get("words") or ""),
                    proof=handoff.get("proof"))
    fd, tmp = tempfile.mkstemp(prefix="claude-file-", suffix=".md")
    with os.fdopen(fd, "wb") as f:
        f.write(out)
    return tmp


def _resident_post_run_detection(channel: str, thread_ts: str,
                                 journal_offset: int,
                                 raw_slice: str,
                                 run_id: str = "",
                                 started_at: float = 0.0,
                                 reply: str = "") -> None:
    """Post-run detection for resident dispatches — used by the live
    await path AND by the router's late-reply recovery, so answers
    that land after the response window still get their :lock:
    confirmations."""
    from preprocessor import draft_events as _draft_events
    # Post-run detection, the same sources as the mono path: the draft-
    # events journal (Outlook and Gmail CLI records), the Gmail ids in the
    # raw transcript slice (an MCP draft journals nothing), and the
    # pending-event files.
    try:
        claimed_events = _draft_events.claim_since(journal_offset, run_id)
        net = _draft_events.effective_drafts(claimed_events)
        for draft_id in sorted(net["created"]):
            system, acct = _draft_events.system_of(claimed_events, draft_id)
            log.info(f"Draft detected via journal (resident, {system}): "
                     f"...{draft_id[-20:]}")
            _post_new_draft(channel, thread_ts, draft_id, system, acct)
        _reconfirm_updated_drafts(channel, thread_ts, net["updated"],
                                  "resident", events=claimed_events)
        _retire_deleted_drafts(net["deleted"], "resident")
    except Exception as e:
        log.warning(f"resident draft detection failed: {e}")
    try:
        # The transcript slice carries the tool results, so an MCP draft's
        # id is in it; the CLI's is journalled above and skipped here.
        _post_unjournalled_gmail_drafts(
            channel, thread_ts, _draft_events.gmail_ids_in(raw_slice),
            called_gmail_tool=bool(_GMAIL_TOOL_USE_RE.search(raw_slice or "")),
            run_started=started_at, label="resident")
    except Exception as e:
        log.warning(f"resident gmail detection failed: {e}")
    try:
        # Claim only what THIS turn staged: a file written before the turn
        # began belongs to whoever wrote it, not to us.
        _post_claimed_actions(
            channel, thread_ts,
            _claim_event_actions(newer_than=started_at),
            "resident")
    except Exception as e:
        log.warning(f"resident event detection failed: {e}")
    try:
        _open_rooms_for_new_projects(channel, thread_ts, started_at, "resident")
    except Exception as e:
        log.warning(f"resident new-project rooms failed: {e}")
    try:
        _attach_reply_files(channel, thread_ts, reply,
                            _reply_files.transcript_commands(raw_slice),
                            "resident")
    except Exception as e:
        log.warning(f"resident reply files failed: {e}")


def _try_resident_dispatch(channel: str, thread_ts: str, msg_ts: str,
                           user_msg: str, is_thread_reply: bool,
                           skill_instructions: str) -> bool:
    """Dispatch a Slack message into the resident tmux Claude pane.

    Returns True if the message was handled (including handled-by-
    telling-the-user-to-wait on timeout); False means the bridge is
    down and the caller should fall back to the per-thread session path.

    The resident pane is ONE continuous interactive conversation as
    ea-bot (subscription-billed, attachable via
    `tmux attach -t ea-resident`). On timeout we deliberately do NOT
    re-dispatch or fall back — the model may still be mid-task, and a
    second execution is how duplicate drafts happen.
    """
    from preprocessor import resident_bridge as _resident
    from preprocessor import resident_context as _rctx
    from preprocessor import draft_events as _draft_events
    from preprocessor import session_registry as _sticky

    # Sticky routing: a thread already living on the per-thread session
    # path stays there (its context is in THAT session, not the pane).
    if _sticky.has(thread_ts):
        log.info(f"Thread {thread_ts} is sticky to per-thread path")
        return False
    # A project room or a session room has a session of its own (the
    # room's specialist, or the mirrored shell conversation). The resident
    # serves the main channel and the DM only.
    if channel != CHANNEL_ID and _channel_scope(channel) is not None:
        log.info(f"channel {channel} is a scoped room; per-room session path")
        return False

    # Rotate an outgrown session BEFORE dispatching: a large transcript
    # costs minutes per routine turn. Skipped automatically while late
    # replies are pending.
    #
    # DEFERRED on a thread follow-up: a rotated session is cold
    # (continuation=False, primer + skill re-injected) and has to rebuild
    # the thread's context from scratch, which is where rotation costs the
    # most and buys the least. The next new-thread turn pays for it
    # instead. thread_seen() (not Slack's is_thread_reply) is the right
    # test: it means the resident replied in THIS thread during THIS
    # session, so there is live context to lose.
    try:
        if _resident.rotation_due():
            if (_rctx.thread_seen(_resident.session_id(), thread_ts)
                    and not _resident.rotation_due(
                        max_bytes=_resident.ROTATE_HARD_MAX_BYTES)):
                log.info(f"Resident rotation deferred: thread {thread_ts} "
                         f"is a follow-up in the live session (will rotate "
                         f"on the next new thread)")
            elif _resident.maybe_rotate():
                log.info("Resident session rotated (transcript over size cap)")
    except Exception as e:
        log.warning(f"rotation check failed: {e}")

    if not _resident.ensure_healthy():
        return False

    # Concurrency control: the resident is ONE serial conversation, so only
    # one foreground turn may hold it. Claim the slot; if another turn holds
    # it, a follow-up to a resident-OWNED thread queues for it (continuity),
    # while a new/unseen thread spills to the per-thread lane (parallel, its
    # own process and reply), so two concurrent tasks never cross and both
    # get answered.
    _rctx_sid = _resident.session_id()
    if not _resident.claim_inflight(thread_ts):
        # The pane owns the thread once it has replied there, and also
        # while it is still on the thread's first message: a quick second
        # message waits its turn instead of opening a session of its own.
        if (_rctx.thread_seen(_rctx_sid, thread_ts)
                or _resident.inflight_thread() == thread_ts):
            log.info(f"resident busy; queueing owned thread {thread_ts}")
            _swap_reaction(channel, msg_ts, "eyes", "hourglass_flowing_sand")
            deadline = time.monotonic() + 360
            claimed = False
            while time.monotonic() < deadline:
                time.sleep(4)
                if _resident.claim_inflight(thread_ts):
                    claimed = True
                    break
            if not claimed:
                log.warning("resident queue wait exhausted — spilling "
                            f"owned thread {thread_ts} to per-thread lane")
                return False
            _swap_reaction(channel, msg_ts, "hourglass_flowing_sand", "eyes")
        else:
            log.info(f"resident busy; spilling new thread {thread_ts} "
                     "to per-thread lane (parallel)")
            return False
    # We now hold the resident's single foreground slot (released on
    # success/error below; a timeout leaves it to age out / be released
    # by the router when the late reply lands).

    journal_offset = _draft_events.offset()
    # Run identity: the pane's env is fixed at pane creation, so resident
    # draft records stay unlabelled and the journal's claim cursor does the
    # attribution. The registration is still what tells the out-of-band
    # sweepers that a turn is live and which thread it belongs to.
    run_id = _new_run_id()
    run_started = time.time()
    _begin_run_tally()
    _register_dispatch(run_id, channel, thread_ts, lane="resident", msg_ts=msg_ts)

    # Per-message entity-grounding — matched to THIS message, kept compact.
    # Always injected (defeats the wrong-thread staleness bug).
    briefing_blurb = ""
    try:
        briefing_extract, _ = _load_briefing_extract(user_msg, msg_ts)
        if briefing_extract.strip():
            briefing_blurb = (f"[Current obligations data matched to this "
                              f"message — ground entities HERE before "
                              f"acting; if no match, ask rather than "
                              f"guess]\n{briefing_extract}")
    except Exception as e:
        log.debug(f"resident briefing extract failed: {e}")

    # Type-targeted context (reuse the per-thread path's selectors). The
    # smart builder injects the durable primer once per session and gates
    # skills/scheduling per (session, thread) so continuations stay lean.
    try:
        needed_modules = _detect_needed_modules(user_msg)
    except Exception:
        needed_modules = set()
    detected_skills = _detect_skills_logic(user_msg, is_thread_reply)
    scheduling_ctx = _build_scheduling_context(needed_modules)
    skill_blurb = skill_instructions if skill_instructions.strip() else ""
    rctx_session_id = _resident.session_id()

    # A follow-up the pane has not seen in this session (it rotated past
    # the hard cap, or restarted) carries the thread so far, as the
    # per-thread lane does; a cold pane cannot know who "him" is.
    dispatch_msg = user_msg
    if is_thread_reply and not _rctx.thread_seen(rctx_session_id, thread_ts):
        history = fetch_thread_history(channel, thread_ts)
        if history:
            dispatch_msg = (f"{user_msg}\n\n[This is a follow-up in a thread this "
                            f"session has not seen. The thread so far ([EA] is you, "
                            f"[User] is the user):]\n{history}")

    dispatch_text, rctx_debug = _rctx.build_dispatch(
        user_msg=dispatch_msg, thread_ts=thread_ts, msg_ts=msg_ts,
        session_id=rctx_session_id, briefing_blurb=briefing_blurb,
        skill_blurb=skill_blurb, detected_skills=detected_skills,
        scheduling_ctx=scheduling_ctx, needed_modules=needed_modules)
    log.info(f"resident context: injected={rctx_debug['injected']} "
             f"continuation={rctx_debug['is_continuation']} "
             f"bytes={rctx_debug['bytes']}")

    t0 = time.monotonic()
    heartbeat_stop = threading.Event()

    def _heartbeat():
        elapsed_min = 0
        while not heartbeat_stop.wait(180):
            elapsed_min += 3
            try:
                FRONTEND.post(
                    channel=channel, thread_ts=thread_ts,
                    text=f":hourglass_flowing_sand: Still working... "
                         f"({elapsed_min}m, resident session)")
            except Exception:
                pass

    threading.Thread(target=_heartbeat, daemon=True).start()
    try:
        reply, raw_slice = _resident.dispatch_and_await(
            dispatch_text, msg_ts, thread_ts=thread_ts, channel=channel,
            journal_offset=journal_offset)
    except _resident.ResidentUsageLimitError as e:
        heartbeat_stop.set()
        _resident.release_inflight()  # the turn ended on a limit — free the slot
        reset = f" (resets {e.reset})" if getattr(e, "reset", "") else ""
        log.warning(f"resident hit a Claude usage limit{reset} — surfaced to user")
        try:
            FRONTEND.post(
                channel=channel, thread_ts=thread_ts,
                text=(f":warning: I hit my Claude usage limit and couldn't "
                      f"process that{reset}. Re-send it after the limit resets "
                      f"— type `usage` to see where things stand."))
        except Exception:
            pass
        _swap_reaction(channel, msg_ts, "eyes", "warning")
        _unregister_dispatch(run_id)
        return True
    except TimeoutError:
        heartbeat_stop.set()
        # The text WAS injected — record so the next turn stays lean.
        _rctx.note_dispatched(rctx_session_id, thread_ts,
                              rctx_debug["injected"])
        log.warning("resident dispatch timed out — router will deliver "
                    "the reply late (pending entry retained)")
        try:
            FRONTEND.post(
                channel=channel, thread_ts=thread_ts,
                text=(":hourglass_flowing_sand: This is taking longer "
                      "than my response window. The work is still "
                      "running and I'll post the result in this thread "
                      "the moment it finishes — no need to resend."))
        except Exception:
            pass
        _swap_reaction(channel, msg_ts, "eyes", "hourglass_flowing_sand")
        # Deliberately do NOT release the inflight slot here: the turn is
        # still running. It ages out after INFLIGHT_TTL, or the router
        # releases it when it delivers this dispatch's late reply.
        # Same reasoning for the dispatch registration: the pane may still
        # stage a calendar file that belongs to THIS thread, so keep the
        # attribution alive (bounded) instead of dropping it to the root.
        _extend_dispatch(run_id, DISPATCH_TIMEOUT_TTL_S)
        return True
    except Exception as e:
        # Send failed (RuntimeError) — nothing was injected; do NOT record.
        heartbeat_stop.set()
        _resident.release_inflight()  # free the slot; turn never started
        log.warning(f"resident dispatch failed ({e}) — falling back")
        _unregister_dispatch(run_id)
        return False
    heartbeat_stop.set()
    _resident.release_inflight()  # foreground turn done — free the slot
    elapsed = time.monotonic() - t0
    # Injected context landed and was answered — record so continuations
    # in this thread/session skip the primer + already-sent skills.
    _rctx.note_dispatched(rctx_session_id, thread_ts, rctx_debug["injected"])

    # Deterministic diction backstop: STYLE_RULES forbid em-dashes, and a
    # Slack reply has no other guard (a draft gets the dash rewrite).
    from preprocessor.style_guard import strip_em_dashes as _strip_em
    reply, n_fixed = _strip_em(reply)
    if n_fixed:
        log.info(f"style_guard: removed {n_fixed} em-dash(es) from "
                 f"resident reply")

    # The same usage line as the per-thread lane: the resident is a Claude
    # session on the resident's Claude account (turn_usage.turn_footer).
    footer = _turn_usage.turn_footer("claude", elapsed, label=f"{_brand.assistant()} resident")
    response = reply + footer
    for chunk in _smart_chunk(response, FRONTEND.limits.message_chars):
        FRONTEND.post(channel=channel, thread_ts=thread_ts,
                      text=chunk)
    _swap_reaction(channel, msg_ts, "eyes", "white_check_mark")
    log.info(f"Resident dispatch complete in {elapsed:.1f}s")

    try:
        _resident_post_run_detection(channel, thread_ts, journal_offset,
                                     raw_slice, run_id=run_id,
                                     started_at=run_started, reply=reply)
        try:
            _warn_if_button_promised(channel, thread_ts, reply, "resident")
        except Exception as e:
            log.warning(f"promise check failed: {e}")
    finally:
        _unregister_dispatch(run_id)
        _note_resident_completion(channel, thread_ts)
    return True
