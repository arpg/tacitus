"""Plugin, publish and browser cards (docs/plugins.md, publish_gate.py):
each card from its staged file, its approve and cancel handlers, one
press per card, and the run the press starts; and the pending-events
poller, the sweeper that claims staged files a turn left and posts
their cards.

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import json
import logging
import threading
import time
from preprocessor import chat as _chat
from preprocessor import sentinel_host as _sentinel_host
from preprocessor.chatbot import app
from preprocessor.chatbot.turns import (
    ROOM_TIMEOUT_SECONDS, _dispatch_that_could_have_written, _dispatches_active,
)
from preprocessor.chatbot.send import (
    _card_value, _reject_if_stale_confirmation, _verify_button_user,
)
from preprocessor.chatbot.drafts import _replace_buttons_with_status

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py once it has made the last of them, before any
# code of this module runs (chatbot.bind): the bot's own objects, never
# replaced after that.
BOUND = (
    "BROWSER_ACTION_FILES", "CALENDAR_ACTION_FILES", "CHANNEL_ACTION_FILES", "CHANNEL_ID",
    "EA_DIR", "FRONTEND", "GOOGLE_SIGNIN_ACTION_FILES", "PLUGIN_ACTION_FILES",
    "PUBLISH_ACTION_FILES", "SCHEDULE_ACTION_FILES", "SCRIPT_DIR", "TEAMS_ACTION_FILES",
    "_cards_in_thread", "_claim_event_actions", "_deliver_confirmation", "_post_staged_action",
    "_recover_abandoned_claims", "transcripts_tick",
)
BROWSER_ACTION_FILES = None
CALENDAR_ACTION_FILES = None
CHANNEL_ACTION_FILES = None
CHANNEL_ID = None
EA_DIR = None
FRONTEND = None
GOOGLE_SIGNIN_ACTION_FILES = None
PLUGIN_ACTION_FILES = None
PUBLISH_ACTION_FILES = None
SCHEDULE_ACTION_FILES = None
SCRIPT_DIR = None
TEAMS_ACTION_FILES = None
_cards_in_thread = None
_claim_event_actions = None
_deliver_confirmation = None
_post_staged_action = None
_recover_abandoned_claims = None
transcripts_tick = None


# ---- Plugin confirmation cards (docs/plugins.md) ---------------------------
# A plugin declares a card in its manifest: the pending file, the wording
# and the executor. The claim protocol above picks the file up like a core
# staged file (PLUGIN_ACTION_FILES); plugin_cards renders the card, mints
# the click token and runs the executor.

def _plugin_card_entry(action_type: str):
    """(LockedPlugin, card spec) for a plugin card action type, or None."""
    try:
        from preprocessor import plugin_registry as _plugins
        return _plugins.card_spec(action_type)
    except Exception as e:
        log.warning(f"plugin card {action_type} unavailable: {e}")
        return None


def _post_plugin_card(channel: str, thread_ts: str | None, action_type: str, item: dict):
    """Post the :lock: card a plugin declares for one staged item, or the
    plugin's own line in the thread when the item lacks a required field."""
    from preprocessor import plugin_cards as _pcards
    entry = _plugin_card_entry(action_type)
    if entry is None:
        log.warning(f"plugin card {action_type}: no enabled plugin declares it; item dropped")
        return
    lp, spec = entry
    item = _pcards.clean_item(item)
    r = _pcards.render(lp.name, spec, item)
    if not r["ok"]:
        log.warning(f"plugin card {action_type}: missing {r.get('missing')}; no card")
        FRONTEND.post(channel=channel, thread_ts=thread_ts, text=r["text"])
        return
    value = {"thread_ts": thread_ts, "ea_channel": channel, "card": action_type, "item": item}
    actions = [_chat.CardAction("plugin_card_approve", r["approve_label"], value,
                                "primary", r["approve_word"]),
               _chat.CardAction("plugin_card_cancel", r["cancel_label"], value,
                                "danger", r["cancel_word"])]
    lines = list(r["lines"])
    if r.get("cut"):
        # The executor gets the whole item; the owner approves only what
        # the card shows, so a card that cuts a value offers no approval.
        actions = actions[1:]
        lines.append(f":no_entry: *Not shown in full:* {', '.join(r['cut'])} "
                     f"{'is' if len(r['cut']) == 1 else 'are'} longer than a card shows, "
                     f"so this card has no approve button.")
    card = _chat.ConfirmationCard(
        kind="plugin", title=r["title"], lines=lines,
        actions=actions, no_default=bool(r.get("cut")),
        block_id=f"confirm_plugin_{lp.name}_{spec['id']}_{thread_ts}_{r['key']}",
        fallback_text=r["fallback"], thread_ts=thread_ts, ea_channel=channel)
    _deliver_confirmation(channel, thread_ts, card, r["button_noun"], "plugin")


def _run_plugin_card(ev: "_chat.ActionEvent", which: str) -> None:
    """Run the approve or cancel executor of the clicked plugin card and
    put its result on the card and in the thread."""
    from preprocessor import plugin_cards as _pcards
    value = _card_value(ev)
    action_type = str(value.get("card") or "")
    item = value.get("item") if isinstance(value.get("item"), dict) else {}
    thread_ts = value.get("thread_ts")
    dm_channel, message_ts = ev.card.channel, ev.card.id
    result_channel = value.get("ea_channel") or dm_channel
    entry = _plugin_card_entry(action_type)
    if entry is None:
        _replace_buttons_with_status(
            dm_channel, message_ts,
            ":x: This card's plugin is no longer enabled; nothing ran.")
        return
    lp, spec = entry
    token = ""
    if which == "approve":
        try:
            # plugin_cards picks the store: owner-private on a mediated
            # install (the resident cannot forge a token there), else the
            # resident's state directory.
            token = _pcards.mint_token(lp.name, spec["id"], item)
        except Exception as e:
            log.error(f"plugin card {action_type}: token mint failed: {e}")
            _replace_buttons_with_status(dm_channel, message_ts,
                                         f":x: Could not authorize this card: {str(e)[:120]}")
            return
    res = _pcards.execute(lp, spec, item, which, token=token, ea_dir=EA_DIR)
    status = res.get("status") or (":white_check_mark: Done" if res.get("ok") else ":x: Failed")
    # A card in the conversation it reports to carries the message itself.
    here = _cards_in_thread() and result_channel == dm_channel and not FRONTEND.is_dm(dm_channel)
    try:
        _replace_buttons_with_status(dm_channel, message_ts, status + (
            f"\n{res['message']}" if here and res.get("message") else ""))
    except Exception as e:
        log.warning(f"plugin card {action_type}: status update failed: {e}")
    if res.get("message") and not here:
        FRONTEND.post(channel=result_channel, thread_ts=thread_ts, text=res["message"])
    log.info(f"plugin card {action_type} {which}: ok={res.get('ok')} rc={res.get('rc')}")


# One click per plugin card. The registry row is retired only once the
# buttons are repainted, so two reaction events in one batch (two chips,
# a redelivered event) would both resolve and each mint a token and run
# the executor; the claim is the guard, as _claim_draft_for_send is for a
# Send. A card is claimed for good: there is no second run.
_PLUGIN_CARD_CLAIMS: set = set()
_PLUGIN_CARD_CLAIMS_LOCK = threading.Lock()


def _claim_plugin_card(ev: "_chat.ActionEvent") -> bool:
    key = (str(ev.card.channel), str(ev.card.id))
    with _PLUGIN_CARD_CLAIMS_LOCK:
        if key in _PLUGIN_CARD_CLAIMS:
            log.info(f"plugin card {key[1]} already claimed; second click ignored")
            return False
        _PLUGIN_CARD_CLAIMS.add(key)
        return True


@app.action("plugin_card_approve")
def handle_approve_plugin_card(ev: "_chat.ActionEvent"):
    if not _verify_button_user(ev):
        return
    if _reject_if_stale_confirmation(ev, "plugin card"):
        return
    if not _claim_plugin_card(ev):
        return
    entry = _plugin_card_entry(str(_card_value(ev).get("card") or ""))
    busy = ":hourglass_flowing_sand: Working..."
    if entry is not None:
        from preprocessor import plugin_cards as _pcards
        item = _card_value(ev).get("item") or {}
        r = _pcards.render(entry[0].name, entry[1], item if isinstance(item, dict) else {})
        busy = r.get("busy_status") or busy
    _replace_buttons_with_status(ev.card.channel, ev.card.id, busy)
    threading.Thread(target=_run_plugin_card, args=(ev, "approve"), daemon=True).start()


@app.action("plugin_card_cancel")
def handle_cancel_plugin_card(ev: "_chat.ActionEvent"):
    if not _verify_button_user(ev):
        return
    if _reject_if_stale_confirmation(ev, "plugin card"):
        return
    if not _claim_plugin_card(ev):
        return
    threading.Thread(target=_run_plugin_card, args=(ev, "cancel"), daemon=True).start()


def _plugin_cards_poller():
    """Watch the pending files of plugin cards for items staged outside a
    dispatch (a plugin's cron job), and post their cards, with the same
    claim protocol and age gate as the core sweepers."""
    while True:
        try:
            busy = _dispatches_active() > 0
            min_age = EVENT_SWEEP_BUSY_AGE_S if busy else EVENT_SWEEP_IDLE_AGE_S
            pending = _claim_event_actions(min_age_s=min_age, files=PLUGIN_ACTION_FILES,
                                           any_token=True)
            pending += _recover_abandoned_claims(EVENT_SWEEP_BUSY_AGE_S,
                                                 files=PLUGIN_ACTION_FILES)
            for action in pending:
                owner = _dispatch_that_could_have_written(action.get("_mtime") or 0)
                channel = (owner or {}).get("channel") or CHANNEL_ID
                thread_ts = (owner or {}).get("thread_ts")
                try:
                    _post_staged_action(channel, thread_ts, action)
                    log.info(f"plugin cards poller: posted {action.get('action')}")
                except Exception as e:
                    log.error(f"plugin cards poller: post failed: {e}")
        except Exception as e:
            log.warning(f"plugin cards poller loop error: {e}")
        time.sleep(60)


# ---- Publish cards (publish_gate.py) ----------------------------------------
# A site publish (site_tools.py) or an Overleaf push (overleaf_tools.py)
# runs only on the owner's click. The EA stages pending-publish.json naming
# one commit; the card shows what that commit sends and a scan of its added
# lines; the click mints a token bound to that commit and the remote head
# the card showed, and the gated verb runs as the resident with it.

def _post_publish_card(channel: str, thread_ts: str | None, act: dict) -> None:
    from preprocessor import publish_gate as _pg
    req, why = _pg.parse_request(act)
    if req is None:
        FRONTEND.post(channel=channel, thread_ts=thread_ts,
                      text=f":warning: I posted no Publish card: {why}.")
        return
    pv = _pg.preview(req, tree=SCRIPT_DIR, ea_dir=str(EA_DIR))
    if pv.get("status") != "ok":
        FRONTEND.post(channel=channel, thread_ts=thread_ts,
                      text=f":warning: I posted no Publish card for `{req['commit'][:7]}`: "
                           f"{str(pv.get('error') or 'the preview failed')[:400]}")
        return
    try:
        item = _pg.item_of(req, pv)
    except _pg.GateError as e:
        FRONTEND.post(channel=channel, thread_ts=thread_ts,
                      text=f":warning: I posted no Publish card: {e}.")
        return
    facts = _pg.site_facts(req, pv) if req["target"] == "site" else None
    if facts and facts.get("refuse"):
        FRONTEND.post(channel=channel, thread_ts=thread_ts,
                      text=f":warning: I posted no Publish card: {facts['refuse']}.")
        return
    r = _pg.render(req, pv, _pg.scan_diff(pv.get("diff") or ""), facts)
    value = {"thread_ts": thread_ts, "ea_channel": channel, "item": item}
    card = _chat.ConfirmationCard(
        kind="publish", title=r["title"], lines=r["lines"],
        actions=[_chat.CardAction("approve_publish", r["approve_label"], value,
                                  "primary", r["approve_word"]),
                 _chat.CardAction("cancel_publish", "Cancel", value, "danger", "cancel")],
        block_id=f"confirm_publish_{item['commit'][:12]}_{thread_ts}",
        fallback_text=r["fallback"], thread_ts=thread_ts, ea_channel=channel)
    _deliver_confirmation(channel, thread_ts, card, r["button_noun"], "publish")


def _publish_item(ev: "_chat.ActionEvent") -> dict:
    item = _card_value(ev).get("item")
    return item if isinstance(item, dict) else {}


def _run_publish(ev: "_chat.ActionEvent") -> None:
    """Mint the click's token and run the gated verb as the resident; put
    the result on the card and in the thread."""
    from preprocessor import publish_gate as _pg
    value, item = _card_value(ev), _publish_item(ev)
    dm_channel, message_ts = ev.card.channel, ev.card.id
    result_channel = value.get("ea_channel") or dm_channel
    try:
        token = _pg.mint(item)
    except Exception as e:
        log.error(f"publish card: token mint failed: {e}")
        _replace_buttons_with_status(dm_channel, message_ts,
                                     f":x: Could not authorize this publish: {str(e)[:120]}")
        return
    res = _pg.execute(item, token, tree=SCRIPT_DIR, ea_dir=str(EA_DIR))
    status, message = _pg.result_lines(item, res)
    # A card in the conversation it reports to carries the message itself.
    here = _cards_in_thread() and result_channel == dm_channel and not FRONTEND.is_dm(dm_channel)
    try:
        _replace_buttons_with_status(dm_channel, message_ts,
                                     status + (f"\n{message}" if here and message else ""))
    except Exception as e:
        log.warning(f"publish card: status update failed: {e}")
    if not here:
        FRONTEND.post(channel=result_channel, thread_ts=value.get("thread_ts"), text=message)
    log.info(f"publish card {item.get('target')} {item.get('commit', '')[:7]}: "
             f"{res.get('status')}")


@app.action("approve_publish")
def handle_approve_publish(ev: "_chat.ActionEvent"):
    if not _verify_button_user(ev):
        return
    if _reject_if_stale_confirmation(ev, "publish"):
        return
    if not _claim_plugin_card(ev):   # one click per card, the same guard
        return
    item = _publish_item(ev)
    if not item.get("commit"):
        _replace_buttons_with_status(ev.card.channel, ev.card.id,
                                     ":x: I no longer have this card's commit; nothing ran.")
        return
    busy = (":hourglass_flowing_sand: Publishing..." if item.get("target") == "site"
            else ":hourglass_flowing_sand: Pushing to Overleaf...")
    _replace_buttons_with_status(ev.card.channel, ev.card.id, busy)
    threading.Thread(target=_run_publish, args=(ev,), daemon=True).start()


@app.action("cancel_publish")
def handle_cancel_publish(ev: "_chat.ActionEvent"):
    if not _verify_button_user(ev):
        return
    if not _claim_plugin_card(ev):
        return
    _replace_buttons_with_status(ev.card.channel, ev.card.id,
                                 ":no_entry_sign: Not published. The commit stays in the clone.")


def _post_browser_card(channel: str, thread_ts: str | None, act: dict) -> None:
    from preprocessor import browser_gate as bg
    try:
        item = bg.validate(act.get("item"))
        review = bg.render(item)
    except Exception as e:
        FRONTEND.post(channel=channel, thread_ts=thread_ts,
                      text=f":warning: No form approval was posted: {str(e)[:300]}")
        return
    value = {"thread_ts": thread_ts, "ea_channel": channel, "item": item}
    card = _chat.ConfirmationCard(
        kind="browser", title=review["title"], lines=review["lines"],
        actions=[_chat.CardAction("approve_browser", review["label"], value, "primary", "approve"),
                 _chat.CardAction("cancel_browser", "Cancel", value, "danger", "cancel")],
        block_id=f"confirm_browser_{bg.digest(item)[:12]}_{thread_ts}",
        fallback_text=review["title"], thread_ts=thread_ts, ea_channel=channel)
    _deliver_confirmation(channel, thread_ts, card, "Form approval", "browser")


def _run_browser(ev: "_chat.ActionEvent") -> None:
    from preprocessor import browser_gate as bg
    value = _card_value(ev)
    try:
        item = bg.validate(value.get("item"))
        token = bg.mint(item)
        result = bg.execute(item, token, tree=SCRIPT_DIR, ea_dir=str(EA_DIR))
        if result.get("submitted") is True:
            message = "The form confirmed submission."
        elif result.get("started") is False:
            message = "The form was not opened, so nothing was submitted: " + str(result.get("error") or "unknown error")[:400]
        elif item["verb"] == "submit" and result.get("submitted") is None:
            message = "Submission status is unknown. I will not retry automatically."
            if result.get("error"):
                message += " " + str(result["error"])[:300]
        elif result.get("ok"):
            message = "The approved answers were entered. The final Submit control was not clicked."
        else:
            message = "The approved form action did not complete: " + str(result.get("error") or "unknown error")[:400]
        if result.get("screenshot"):
            message += "\nScreenshot: " + result["screenshot"]
    except Exception as e:
        message = "The form action stopped: " + str(e)[:400]
    _replace_buttons_with_status(ev.card.channel, ev.card.id, message)
    FRONTEND.post(channel=value.get("ea_channel") or ev.card.channel,
                  thread_ts=value.get("thread_ts"), text=message)


@app.action("approve_browser")
def handle_approve_browser(ev: "_chat.ActionEvent"):
    if not _verify_button_user(ev) or _reject_if_stale_confirmation(ev, "browser"):
        return
    if not _claim_plugin_card(ev):
        return
    _replace_buttons_with_status(ev.card.channel, ev.card.id, ":hourglass_flowing_sand: Running the approved form action...")
    threading.Thread(target=_run_browser, args=(ev,), daemon=True).start()


@app.action("cancel_browser")
def handle_cancel_browser(ev: "_chat.ActionEvent"):
    if _verify_button_user(ev) and _claim_plugin_card(ev):
        _replace_buttons_with_status(ev.card.channel, ev.card.id, "Cancelled. No form answers were sent.")


# The sweeper is a fallback, not a competitor. It may claim a staged file
# only once no dispatch can still be finishing it. IDLE: nothing is running,
# so a file this old was written out of band (cron, plugin, maintenance
# shell). BUSY: something IS running, so wait out the longest dispatch
# window (the turn ceilings TIMEOUT_SECONDS and ROOM_TIMEOUT_SECONDS,
# resident await 420 s) before
# treating the file as abandoned, or the 60 s tick steals a live
# dispatch's event mid-turn.
EVENT_SWEEP_IDLE_AGE_S = 120
EVENT_SWEEP_BUSY_AGE_S = ROOM_TIMEOUT_SECONDS + 300


SCHEDULED_RUN_MAX_S = 3600  # a run marker older than this was left by a killed run


def _run_posts_recorded() -> bool:
    """True where chat_notify records the EA-channel post a scheduled run
    makes: Slack with the web chat as its shadow (_send_through_shadow).
    The web chat alone and Slack alone record no post, so there the
    sweeper never waits for a run and posts each card where it did."""
    return getattr(FRONTEND, "shadow", None) is not None


def _scheduled_run_active(now: float | None = None) -> bool:
    """True while run-agent.sh runs a scheduled lane (its marker in the
    private dir, younger than SCHEDULED_RUN_MAX_S)."""
    now = time.time() if now is None else now
    try:
        marks = list(_chat.private_dir().glob("scheduled-run.*"))
    except OSError:
        return False
    for m in marks:
        try:
            if now - m.stat().st_mtime < SCHEDULED_RUN_MAX_S:
                return True
        except OSError:
            continue
    return False


def _scheduled_post_for(mtime: float) -> dict | None:
    """{channel, thread_ts} of the EA-channel post the scheduled run that
    staged a card at `mtime` made, so the card goes into that post's
    thread, beside the briefing that names it, not at the channel's top
    level. chat_notify's record says when the run began (`run_start`, from
    run-agent.sh); the card must be staged between that start and the
    post, within an hour. None otherwise: a post no run made (an alert, a
    tip, a flush after quiet hours) or a card staged before the run."""
    try:
        rec = json.loads((_chat.private_dir() / "last-ea-post.json").read_text())
        at = float(rec.get("at") or 0)
        start = float(rec.get("run_start") or 0)
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    if (mtime and start and rec.get("ts") and start <= mtime <= at
            and at - mtime < SCHEDULED_RUN_MAX_S):
        return {"channel": rec.get("channel") or CHANNEL_ID, "thread_ts": rec["ts"]}
    return None


def _pending_events_poller():
    """Sweep pending-event*.json and pending-schedule-send.json that no
    dispatch claimed.

    Calendar staging files are normally claimed by the post-run scan of the
    dispatch whose Claude run wrote them. Anything that writes them out of
    band -- a cron job, a plugin, or a maintenance shell -- has no run to be
    scanned, so the file would sit on disk and the buttons would never
    appear. This sweeper picks those up, claiming atomically (see the
    staged-action claim protocol) and age-gated so it cannot outrace the
    dispatch that is still writing.

    pending-schedule-send.json rides the same loop rather than getting a
    thread of its own: same cadence, same age gate, same attribution, and
    one owner per staged write. `_plugin_cards_poller` keeps the plugin card
    files, so the two sweepers never contend.

    Attribution: a payload that carries thread_ts/channel is posted there,
    and a tokened file with neither goes to the thread whose session has
    its token. Failing that, if exactly one dispatch was already running
    when the file was written, the confirmation goes into THAT
    conversation. Where a run's post is recorded (_run_posts_recorded:
    Slack with the web chat as its shadow), the sweeper waits out a
    scheduled run, and a card staged during it goes into the thread of the
    post that run made (_scheduled_post_for). Only a genuinely orphaned
    file lands at the channel root."""
    swept = (TEAMS_ACTION_FILES + CALENDAR_ACTION_FILES + SCHEDULE_ACTION_FILES + CHANNEL_ACTION_FILES
             + PUBLISH_ACTION_FILES + GOOGLE_SIGNIN_ACTION_FILES + BROWSER_ACTION_FILES)
    threads_runs = _run_posts_recorded()
    while True:
        _sentinel_host.note_bot_alive()     # for the health check in the containers
        # The watched transcript folders' minute (preprocessor/chatbot/transcripts.py):
        # their pass runs in a worker of its own, so it never holds this sweep.
        transcripts_tick()
        try:
            if threads_runs and _scheduled_run_active():
                time.sleep(60)  # its cards wait for the post it makes at its end
                continue
            busy = _dispatches_active() > 0
            min_age = EVENT_SWEEP_BUSY_AGE_S if busy else EVENT_SWEEP_IDLE_AGE_S
            actions = _claim_event_actions(min_age_s=min_age,
                                           files=swept, any_token=True)
            actions += _recover_abandoned_claims(EVENT_SWEEP_BUSY_AGE_S,
                                                 files=swept)
            for action in actions:
                mtime = action.get("_mtime") or 0
                owner = _dispatch_that_could_have_written(mtime) or (
                    _scheduled_post_for(mtime) if threads_runs else None)
                channel = (owner or {}).get("channel") or CHANNEL_ID
                thread_ts = (owner or {}).get("thread_ts")
                try:
                    _post_staged_action(channel, thread_ts, action)
                    log.info(f"event sweeper: posted "
                             f"{action.get('action', '?')} button(s) to "
                             f"{channel}/{thread_ts or 'channel-root'}")
                except Exception as e:
                    log.error(f"event sweeper: post failed for "
                              f"{action.get('action', '?')}: {e}")
        except Exception as e:
            log.warning(f"event sweeper loop error: {e}")
        time.sleep(60)
