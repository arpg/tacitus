"""The resident router and the watchdog: the loop that delivers what the
resident staged (its posts and files, the cards it asked for) and runs the
minute sweeps, and the watchdog of a dead connection.

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import logging
import os
import threading
import time
from preprocessor import brand as _brand
from preprocessor import reply_files as _reply_files
from preprocessor.chatbot.staged_claims import _web_thread_channel
from preprocessor.chatbot.cases import _post_letter_cards
from preprocessor.chatbot.replies import (
    _post_reply_queue, _reply_taps_only, _reply_watch_tick, _settle_for_home,
)
from preprocessor.chatbot.rooms import _sweep_outlook_links
from preprocessor.chatbot.model_signin import _settle_cut_off_signins
from preprocessor.chatbot.send_cards import _resolve_dm_channel
from preprocessor.chatbot.close_cards import (
    _expire_close_cards, _note_promoted_closes, _post_close_proposals,
)
from preprocessor.chatbot.draft_sweeps import (
    _note_resident_completion, _reconcile_vanished_drafts, _sweep_late_resident_drafts,
)
from preprocessor.chatbot.resident_dispatch import (
    _SENT_FILES, _attach_reply_files, _file_digest, _resident_post_run_detection,
)
from preprocessor.chatbot.room_scope import _channel_scope

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py once it has made the last of them, before any
# code of this module runs (chatbot.bind): the bot's own objects, never
# replaced after that.
BOUND = (
    "CHANNEL_ID", "EA_DIR", "FRONTEND", "SCHED_CHANNEL_ID", "_smart_chunk",
    "_sweep_invite_offers", "_sweep_offer_holds",
)
CHANNEL_ID = None
EA_DIR = None
FRONTEND = None
SCHED_CHANNEL_ID = None
_smart_chunk = None
_sweep_invite_offers = None
_sweep_offer_holds = None


# ---------------------------------------------------------------------------
# Watchdog — detect zombie websocket connections and exit so systemd restarts
# ---------------------------------------------------------------------------
WATCHDOG_INTERVAL = 300  # check every 5 minutes
WATCHDOG_API_TIMEOUT = 30  # seconds to wait for auth_test


ROUTER_POLL_S = 5


def _delivery_channel(thread_ts: str) -> str:
    """The channel a staged job or background delivery posts in.

    The frontend refuses a thread outside the channel it is given. A web
    chat key names its channel only in the web store, which says which
    channel holds the thread; that channel is used when it is one of the
    EA's own (the main, scheduling or DM channel, or a registered room).
    A Slack ts names no channel: the EA channel."""
    head = _web_thread_channel(thread_ts)
    if not head:
        return CHANNEL_ID
    return head if _owner_destination(head) else CHANNEL_ID


def _owner_dm_channels() -> set:
    """The owner's own DM destinations: the DM the frontend opens for the
    owner."""
    out = set()
    try:
        dm = _resolve_dm_channel()
        if dm:
            out.add(dm)
    except Exception as e:
        log.warning(f"owner DM lookup failed: {e}")
    return out


def _owner_destination(channel: str) -> bool:
    """True when the bot may post in `channel` on a request from ea-bot
    space (a staged file, a thread key): the EA channel, the scheduling
    channel, the owner's DM, or a registered room the bot serves, which
    _channel_scope checks is private and holds only the owner and the bot.
    Any other channel or DM is someone else's room."""
    channel = str(channel or "")
    if not channel:
        return False
    if channel == CHANNEL_ID or (SCHED_CHANNEL_ID and channel == SCHED_CHANNEL_ID):
        return True
    if FRONTEND.is_dm(channel):
        return channel in _owner_dm_channels()
    try:
        return _channel_scope(channel) is not None
    except Exception as e:
        log.warning(f"room lookup for {channel} failed: {e}")
        return False


def resident_router_loop():
    """The router tick, on every install: deliver what ea-bot lanes
    staged in the outbox, post the Send block for a draft no dispatch
    claimed (a cron agent's, a shell's), and retire blocks whose draft
    left Drafts outside the card.

    With the resident pane on (`resident_mode`), it also delivers the
    orchestrator's async [deliver:<thread_ts>] reports: background
    subagents finish whenever they finish, the orchestrator writes their
    reports as tagged turns in the resident transcript, and this loop
    tails the transcript and posts unseen reports to their threads (the
    OUT half of the full-orchestrator protocol, resident_bridge.py
    docstring), then late replies. Best-effort: any error waits out the
    next tick; never crashes the bot."""
    from preprocessor import resident_bridge as _resident
    log.info("Resident router thread started")
    while True:
        time.sleep(ROUTER_POLL_S)
        try:
            # Bot-mediated delivery: the resident (ea-bot) has no chat
            # credential (and on the web chat no access to the owner's
            # store), so it stages files -- and text destined for a THREAD,
            # which incoming webhooks cannot reach -- in the outbox; send
            # them here through the bot's own front end. Independent of
            # pane liveness -- anything staged before a rotation should
            # still go out.
            try:
                from preprocessor import chat_outbox as _outbox

                # The staged file sits in the ea-bot-writable outbox, so the
                # bot (the owner) reads it with the resident's access into an
                # owner-private copy and uploads that, never the staged path
                # the resident could swap for a symlink after staging.
                def _deliver_upload(channel, thread_ts, file, filename, title,
                                    initial_comment):
                    _safe = _outbox.materialize_for_owner(file)
                    # A file for the Claude app comes only from a hand-off
                    # ask's turn (_attach_reply_files): a staged one goes as
                    # plain Markdown, with no Send to Claude.
                    if _reply_files.is_handoff_name(filename or os.path.basename(str(file))):
                        filename = _reply_files.plain_name(filename or os.path.basename(str(file)))
                    try:
                        FRONTEND.upload(
                            _delivery_channel(thread_ts), str(_safe),
                            thread_ts=thread_ts,
                            filename=filename or "", title=title or "",
                            comment=initial_comment or "")
                        # A reply that names this file later does not
                        # attach it again (_attach_reply_files).
                        _SENT_FILES.first_time(thread_ts, _file_digest(_safe))
                    finally:
                        _outbox.discard_materialized(_safe)

                for _r in _outbox.drain(
                        _deliver_upload,
                        channel=CHANNEL_ID,
                        post_fn=lambda channel, thread_ts, text: [
                            FRONTEND.post(
                                channel=_delivery_channel(thread_ts),
                                thread_ts=thread_ts, text=_c)
                            for _c in _smart_chunk(text, FRONTEND.limits.message_chars)],
                        outbox=EA_DIR / "state" / "outbox"):
                    _what = ("message" if _r.get("kind") == "text"
                             else f"file {_r['file']}")
                    if _r["status"] == "sent":
                        log.info(f"Delivered staged {_what} to "
                                 f"thread {_r['thread_ts']}")
                    else:
                        log.warning(f"staged {_what} {_r['status']}: "
                                    f"{_r.get('error')}")
            except Exception as e:
                log.warning(f"outbox drain failed: {e}")
            # A delivery or late reply noted below anchors the next tick's
            # sweep; an unowned record waits ORPHAN_DRAFT_GRACE_S, so the
            # order within a tick does not move a block.
            try:
                _sweep_late_resident_drafts()
            except Exception as e:
                log.warning(f"late draft sweep failed: {e}")
            try:
                _reconcile_vanished_drafts()
            except Exception as e:
                log.warning(f"vanished draft check failed: {e}")
            try:
                _sweep_offer_holds()
            except Exception as e:
                log.warning(f"offer hold sweep failed: {e}")
            try:
                _sweep_invite_offers()
            except Exception as e:
                log.warning(f"invite offer sweep failed: {e}")
            try:
                _sweep_outlook_links()
            except Exception as e:
                log.warning(f"outlook link sweep failed: {e}")
            try:
                _settle_cut_off_signins()
            except Exception as e:
                log.warning(f"the AI sign-in a restart cut off was not settled: {e}")
            try:
                _settle_for_home()
            except Exception as e:
                log.warning(f"one list: the cards did not give way to Home: {e}")
            try:
                _post_close_proposals()
            except Exception as e:
                log.warning(f"close-proposal card failed: {e}")
            try:
                _note_promoted_closes()
            except Exception as e:
                log.warning(f"promoted-close note failed: {e}")
            try:
                _expire_close_cards()
            except Exception as e:
                log.warning(f"close-proposal card expiry failed: {e}")
            try:
                _post_reply_queue()
            except Exception as e:
                log.warning(f"Replies card failed: {e}")
            try:
                _post_letter_cards()
            except Exception as e:
                log.warning(f"case cards failed: {e}")
            try:
                if _reply_taps_only() or getattr(FRONTEND, "item_talk", False):
                    _reply_watch_tick()
            except Exception as e:
                log.warning(f"Replies turns check failed: {e}")
            if not (_resident.enabled() and _resident.pane_alive()):
                continue
            for d in _resident.router_poll():
                text = d["text"]
                if not text:
                    _resident.mark_posted(d["uuid"])
                    continue
                try:
                    from preprocessor.style_guard import \
                        strip_em_dashes as _strip_em
                    text, _n = _strip_em(text)
                except Exception:
                    pass
                ch = _delivery_channel(d["thread_ts"])
                try:
                    for chunk in _smart_chunk(
                            text + f"\n\n---\n_{_brand.assistant()}, background_",
                            FRONTEND.limits.message_chars):
                        FRONTEND.post(
                            channel=ch,
                            thread_ts=d["thread_ts"], text=chunk)
                    _resident.mark_posted(d["uuid"])
                    log.info(f"Routed async delivery to thread "
                             f"{d['thread_ts']}")
                    _note_resident_completion(ch, d["thread_ts"], kind="delivery")
                except Exception as e:
                    # Post failed — do NOT mark posted; retried next tick.
                    log.warning(f"async delivery post failed: {e}")
                    continue
                try:
                    _attach_reply_files(ch, d["thread_ts"], text, (), "delivery")
                except Exception as e:
                    log.warning(f"async delivery files failed: {e}")

            # Late-reply recovery: dispatches whose await timed out but
            # whose segment reply has now materialized. Without it an
            # answer that finished after the window is lost.
            for r in _resident.recover_pending():
                ch = r.get("channel") or CHANNEL_ID
                tts = r.get("thread_ts") or ""
                # This timed-out turn has now finished: free the slot it
                # left held, and only that one. A newer dispatch may hold
                # the slot now; freeing it would let the next paste land
                # mid-turn.
                _resident.release_inflight(tts, r.get("created"))
                if not r.get("reply"):
                    log.warning(f"pending dispatch {r['dispatch_id']} "
                                f"expired unanswered (>12h)")
                    try:
                        FRONTEND.post(
                            channel=ch, thread_ts=tts,
                            text=(":x: I lost track of this request "
                                  "(no result after 12h). Please "
                                  "resend it."))
                    except Exception:
                        pass
                    continue
                try:
                    text = r["reply"]
                    try:
                        from preprocessor.style_guard import \
                            strip_em_dashes as _strip_em
                        text, _n = _strip_em(text)
                    except Exception:
                        pass
                    text += (f"\n\n---\n_{_brand.assistant()}, delayed reply, ran "
                             "past the response window_")
                    for chunk in _smart_chunk(text, FRONTEND.limits.message_chars):
                        FRONTEND.post(
                            channel=ch, thread_ts=tts, text=chunk)
                    log.info(f"Delivered LATE reply for dispatch "
                             f"{r['dispatch_id']} to thread {tts}")
                    _note_resident_completion(ch, tts)
                    # `created` is when this dispatch was sent to the pane,
                    # so it bounds what the turn could have staged.
                    _resident_post_run_detection(
                        ch, tts, r.get("journal_offset") or 0,
                        r.get("raw") or "",
                        started_at=float(r.get("created") or 0),
                        reply=r["reply"])
                except Exception as e:
                    log.warning(f"late-reply delivery failed: {e}")
        except Exception as e:
            log.warning(f"resident router tick failed: {e}")


def watchdog_loop():
    """Periodically verify the Slack connection is alive.

    Tests with FRONTEND.ping() (auth_test on Slack, a lightweight API
    call). If the call fails or hangs, the websocket is likely dead. Exit
    the process so systemd can restart it cleanly.
    """
    while True:
        time.sleep(WATCHDOG_INTERVAL)
        # Run auth_test in a worker thread so a HUNG socket (no error, no
        # response, e.g. half-closed TCP after a network blip) is detected
        # too, not just an erroring one. An unbounded call here would block
        # the watchdog thread forever.
        result: dict = {}

        def _probe():
            try:
                result["ok"] = FRONTEND.ping()
            except Exception as e:  # noqa: BLE001
                result["exc"] = e

        t = threading.Thread(target=_probe, daemon=True)
        t.start()
        t.join(WATCHDOG_API_TIMEOUT)
        if t.is_alive():
            log.error(f"Watchdog: auth_test hung for {WATCHDOG_API_TIMEOUT}s "
                      "(no response, no error). Connection is a zombie. "
                      "Exiting for restart.")
            os._exit(1)
        if "exc" in result:
            log.error(f"Watchdog: auth_test failed: {result['exc']}")
            log.error("Watchdog: connection appears dead. Exiting for restart.")
            os._exit(1)
        if not result.get("ok"):
            log.error("Watchdog: auth_test returned not-ok")
            log.error("Watchdog: connection appears dead. Exiting for restart.")
            os._exit(1)
        log.debug("Watchdog: connection healthy")
