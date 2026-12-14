"""App Home, the phone-native desk: its publisher and loop, the asks and
files sent from it, its card menu and journal, an item done there; and
the hygiene loop that keeps the project rooms registered and journals
what it changed.

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import json
import logging
import re
import threading
import time
from preprocessor import brand as _brand, chat as _chat, owner_rooms as _owner_rooms
from preprocessor.chatbot import app
from preprocessor.chatbot.turns import _active_lock, _active_threads
from preprocessor.chatbot.turn_prompt import _owner_staged
from preprocessor.chatbot.replies import _note_turn_items
from preprocessor.chatbot.send import _card_value, _verify_button_user

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py once it has made the last of them, before any
# code of this module runs (chatbot.bind): the bot's own objects, never
# replaced after that.
BOUND = (
    "CHANNEL_ID", "FRONTEND", "OWNER_USER_ID", "_CHANNEL_SCOPE_CACHE", "_finish_project_renames",
    "_owned_room", "handle_message_async",
)
CHANNEL_ID = None
FRONTEND = None
OWNER_USER_ID = None
_CHANNEL_SCOPE_CACHE = None
_finish_project_renames = None
_owned_room = None
handle_message_async = None


# ── App Home: the phone-native desk ───────────────────────────────────

def _publish_home():
    """Build the desk from the project store and publish the Home tab.
    Returns False when the frontend has no home tab."""
    if not FRONTEND.supports("home_tab"):
        return False
    try:
        from preprocessor import app_home, project_dashboard
        desk = project_dashboard.build_desk()
        unfiled = project_dashboard.unfiled_items()
        # Slack requires absolute URLs; the resolver links are relative
        # for the same-origin board page.
        for coll in (unfiled, *[e.get("items") or [] for e in desk]):
            for it in coll:
                if it.get("email_link", "").startswith("/"):
                    it["email_link"] = project_dashboard.absolute_email_link(
                        it["email_link"])
        view = app_home.build_home_view(
            desk=desk,
            unfiled=unfiled,
            projects=[p for p in json.loads(
                _run_project_store_list()) if p["status"] == "active"],
            loose_count=len(project_dashboard.loose_items()),
        )
        FRONTEND.publish_home(OWNER_USER_ID, view)
        return True
    except Exception as e:
        log.warning(f"App Home publish failed: {e}")
        return False


def _run_project_store_list() -> str:
    from preprocessor import project_store
    conn = project_store._get_db()
    rows = [dict(r) for r in conn.execute(
        "SELECT id, name, status FROM projects ORDER BY name")]
    return json.dumps(rows)


@app.event("home_opened")
def on_home_opened(payload: dict):
    if payload.get("user") == OWNER_USER_ID:
        _publish_home()


@app.action("home_refresh")
def on_home_refresh(ev: "_chat.ActionEvent"):
    if _verify_button_user(ev):
        _publish_home()


@app.action(re.compile(r"^home_link_\d+$"))
def on_home_link(ev: "_chat.ActionEvent"):
    """URL buttons still deliver an action event (acknowledged by the
    frontend); nothing to do."""


def _item_context(ledger_id: str, *, purpose: str = "chat_item", turn=None,
                  parts: list | None = None) -> str:
    """The item block about one ledger row for a hosted turn (the Draft
    turn's, the desk ask's, a Home note's): item_context.block, so the
    chat-reads rule decides what of the row and its thread the turn gets.
    `turn` is item_context.owner_turn's proof; None is a lane on its own
    (a tap, a re-run), which gets a row kept on the machine as a fixed
    line. `parts` gets what the block sent (item_context.sent_parts), for
    the turn's work record."""
    try:
        from preprocessor import item_context as _ic
        text, ctx = _ic.block(("row", ledger_id), purpose=purpose, row=ledger_id, turn=turn)
        if parts is not None:
            parts.append(_ic.sent_parts(ctx))
        return text
    except Exception as e:
        return f"(item context lookup failed: {e})"


def _desk_dispatch(project: str | None, question: str, user_id: str,
                   item: str | None = None, typed: bool = False):
    """Post a desk question as a thread root in the EA channel and
    dispatch it DIRECTLY (the click/submit is the trigger — no marker
    round trip, no event-delivery dependence). `typed`: the owner wrote
    the question (the Ask window, checked as his): his words are kept as
    typed, so the turn is one he started and the chat-reads rule reads
    for it as for a message he typed; a preset question (a button) is a
    lane on its own."""
    tag = f" [{project}]" if project else f" [item {item}]" if item else ""
    try:
        posted = FRONTEND.post(
            channel=CHANNEL_ID,
            text=f":card_index_dividers: *Desk ask*{tag}: {question}")
        ts = posted.id
    except Exception as e:
        log.warning(f"desk dispatch post failed: {e}")
        return
    with _active_lock:
        if ts in _active_threads:
            return
        _active_threads.add(ts)
    turn = None
    if typed:
        try:
            _owner_staged.remember(ts, question)
            from preprocessor import item_context as _ic
            turn = _ic.owner_turn(ts)
        except Exception as e:
            log.warning(f"desk ask: his words not kept for {ts}: {e}")
    parts: list = []
    if item:
        scope = "about ONE ledger item (context below, not project-bound)"
        extra = "\n\n" + _item_context(item, turn=turn, parts=parts)
    else:
        scope = (f"about project '{project}'" if project
                 else "with no project scope")
        extra = ""
    msg = (f"[Desk ask {scope} — sent from the App Home desk, likely from "
           f"the user's phone. Keep the answer tight, lead with the "
           f"answer.]{extra}\n\n{question}")
    if item:
        _note_turn_items(ts, "desk_ask", [{"rows": [item], **p} for p in parts])
    threading.Thread(
        target=handle_message_async,
        args=(CHANNEL_ID, ts, ts, msg, user_id, False),
        daemon=True).start()


@app.action("home_ask_item")
def on_home_ask_item(ev: "_chat.ActionEvent"):
    if not _verify_button_user(ev):
        return
    try:
        from preprocessor import app_home, project_store
        lid = ev.value if isinstance(ev.value, str) else ""
        conn = project_store._get_db()
        row = conn.execute("SELECT description FROM ledger WHERE id=?",
                           (lid,)).fetchone()
        FRONTEND.open_modal(ev.trigger_id,
                            app_home.ask_modal(
                                item=lid,
                                item_desc=row["description"] if row else lid))
    except Exception as e:
        log.warning(f"home_ask_item failed: {e}")


@app.action("home_ask")
def on_home_ask(ev: "_chat.ActionEvent"):
    if not _verify_button_user(ev):
        return
    value = _card_value(ev)
    try:
        project, question = value["project"], value["question"]
    except KeyError as e:
        log.warning(f"home_ask bad value: {e}")
        return
    _desk_dispatch(project, question, ev.user_id)


@app.action("home_ask_custom")
def on_home_ask_custom(ev: "_chat.ActionEvent"):
    if not _verify_button_user(ev):
        return
    try:
        from preprocessor import app_home
        project = (ev.value if isinstance(ev.value, str) else "") or None
        FRONTEND.open_modal(ev.trigger_id, app_home.ask_modal(project))
    except Exception as e:
        log.warning(f"home_ask_custom failed: {e}")


# A modal is submitted by whoever had it open: each submission is checked
# as the owner's, as a card button is (_verify_button_user), before it is
# acted on. Anyone else's is refused, and the owner is told in one line,
# at most once a minute.
_FOREIGN_VIEW_NOTICE_S = 60.0
_foreign_view_at: list = [-_FOREIGN_VIEW_NOTICE_S]


def _view_from_owner(ev: "_chat.ViewEvent", what: str) -> bool:
    """True when the owner submitted this modal. Otherwise nothing is
    done with it, and the owner's EA channel gets a plain line."""
    if _verify_button_user(ev):
        return True
    log.warning(f"Refused {what} submitted by {ev.user_id or 'an unknown user'}: not the owner")
    if OWNER_USER_ID and ev.user_id != OWNER_USER_ID:
        now = time.monotonic()
        if now - _foreign_view_at[0] >= _FOREIGN_VIEW_NOTICE_S:
            _foreign_view_at[0] = now
            try:
                FRONTEND.post(channel=CHANNEL_ID,
                              text=f"Someone other than you sent {what} from the app. {_brand.assistant()} did "
                                   "nothing with it.")
            except Exception as e:
                log.warning(f"could not tell the owner of a refused {what}: {e}")
    return False


@app.view("home_ask_modal")
def on_home_ask_submit(ev: "_chat.ViewEvent"):
    if not _view_from_owner(ev, "a question"):
        return
    try:
        raw = ev.private_metadata or "{}"
        try:
            meta = json.loads(raw)
        except json.JSONDecodeError:
            meta = {"project": raw}  # pre-JSON modal still open somewhere
        question = ev.values["q"]["text"]["value"].strip()
        if question:
            _desk_dispatch(meta.get("project"), question,
                           ev.user_id, item=meta.get("item"), typed=True)
    except Exception as e:
        log.warning(f"ask modal submit failed: {e}")


@app.action("home_file")
def on_home_file(ev: "_chat.ActionEvent"):
    """File an unfiled ledger item to a project (or mark it loose)."""
    if not _verify_button_user(ev):
        return
    try:
        from preprocessor import app_home, project_dashboard
        parsed = app_home.parse_file_action(ev.block_id, ev.selected)
        if not parsed["ledger_id"]:
            return
        if parsed["loose"]:
            res = project_dashboard.apply_op(
                {"op": "mark_loose", "ledger_id": parsed["ledger_id"]})
        else:
            res = project_dashboard.apply_op(
                {"op": "link_ledger", "project": parsed["project"],
                 "ledger_id": parsed["ledger_id"]})
        log.info(f"home_file {parsed}: {res}")
    except Exception as e:
        log.warning(f"home_file failed: {e}")
    _publish_home()


@app.action("home_card_menu")
def on_home_card_menu(ev: "_chat.ActionEvent"):
    if not _verify_button_user(ev):
        return
    try:
        value = json.loads(ev.selected)
        do, project = value["do"], value["project"]
    except (json.JSONDecodeError, KeyError, TypeError) as e:
        log.warning(f"home_card_menu bad value: {e}")
        return
    try:
        from preprocessor import app_home, project_dashboard, project_store
        if do == "brief":
            pack = project_store.build_pack(project)
            if pack:
                FRONTEND.post(
                    channel=CHANNEL_ID,
                    text=f":card_index_dividers: *{project}* brief:\n"
                         f"```{pack['brief'][:2800]}```")
        elif do == "journal":
            FRONTEND.open_modal(ev.trigger_id, app_home.journal_modal(project))
        elif do == "dormant":
            project_dashboard.apply_op(
                {"op": "set_status", "project": project, "value": "dormant"})
            _publish_home()
    except Exception as e:
        log.warning(f"home_card_menu {do} failed: {e}")


@app.view("home_journal_modal")
def on_home_journal_submit(ev: "_chat.ViewEvent"):
    if not _view_from_owner(ev, "a project note"):
        return
    try:
        from preprocessor import project_dashboard
        project = ev.private_metadata
        vals = ev.values
        text = vals["note"]["text"]["value"]
        kind = (vals.get("kind", {}).get("value", {})
                .get("selected_option") or {}).get("value", "note")
        project_dashboard.apply_op(
            {"op": "journal_add", "project": project, "text": text,
             "kind": kind})
        _publish_home()
    except Exception as e:
        log.warning(f"journal modal submit failed: {e}")


@app.action("home_item_done")
def on_home_item_done(ev: "_chat.ActionEvent"):
    if not _verify_button_user(ev):
        return
    try:
        from preprocessor import project_dashboard
        lid = ev.value if isinstance(ev.value, str) else ""
        res = project_dashboard.apply_op(
            {"op": "close_ledger", "ledger_id": lid})
        log.info(f"home_item_done {lid}: {res}")
    except Exception as e:
        log.warning(f"home_item_done failed: {e}")
    _publish_home()


ROOM_HYGIENE_INTERVAL_S = 600


def _room_hygiene_pass() -> list[str]:
    """Archive the room of a project that is dormant or closed; unarchive
    it when the project is active again. The registry row stays, so a
    revived project gets the same room back. A room the owner brings back
    while its project is dormant or closed stays open until the project's
    status changes (`kept_open` in the owner room record). Returns what
    changed."""
    from preprocessor import ea_channels as _ea_channels
    from preprocessor import project_store as _ps
    changed: list[str] = []
    try:
        conn = _ps._get_db()
        status = {r["id"]: r["status"] for r in conn.execute("SELECT id,status FROM projects")}
    except Exception as e:
        log.warning(f"room hygiene: store unavailable: {e}")
        return changed
    # The chat (Slack or the web chat's store) is the truth about
    # what is archived; the owner archives rooms by hand too (the web app's
    # room menu among the ways), and a room he archived stays archived.
    slack_archived = FRONTEND.archived_map()
    for cid, e in _ea_channels.load().items():
        if e.get("kind", "project") != "project" or not e.get("project"):
            continue
        if not _owned_room(cid):
            # The registry is ea-bot space: a row naming a room the bot
            # did not create for the owner never gets it archived.
            log.debug(f"room hygiene: {cid} is not in the owner room record; left alone")
            continue
        st = status.get(e["project"], "")
        archived = bool(e.get("archived"))
        by = e.get("archived_by") or ""
        in_slack = slack_archived.get(cid)
        if in_slack is True and not archived:
            _ea_channels.set_archived(cid, True, by="user")
            _CHANNEL_SCOPE_CACHE.pop(cid, None)
            _journal_room_note(e["project"], f"Room #{e.get('name')} archived by the owner; "
                                             f"`open a channel for {e['project']}` reopens it")
            changed.append(f"noted #{e.get('name')} archived by the owner ({e['project']} is {st})")
            archived, by = True, "user"
        elif in_slack is False and archived:
            _ea_channels.set_archived(cid, False)
            _CHANNEL_SCOPE_CACHE.pop(cid, None)
            if st in ("dormant", "closed"):
                # The owner brought it back: it stays while the project is st.
                _owner_rooms.update(cid, archived_by_bot=False, kept_open=st)
            changed.append(f"noted #{e.get('name')} reopened in chat")
            archived, by = False, ""
        try:
            kept = "" if archived else (_owner_rooms.get(cid) or {}).get("kept_open") or ""
            if kept and kept != st:
                _owner_rooms.update(cid, kept_open="")
                kept = ""
            if st in ("dormant", "closed") and not archived and not kept:
                FRONTEND.archive(cid)
                _ea_channels.set_archived(cid, True, by="bot")
                _owner_rooms.update(cid, archived_by_bot=True)
                _CHANNEL_SCOPE_CACHE.pop(cid, None)
                changed.append(f"archived #{e.get('name')} ({e['project']} is {st})")
            elif st == "active" and archived and by == "bot":
                # archived_by in the registry is ea-bot's word; the owner
                # record says whether this pass archived the room.
                if not (_owner_rooms.get(cid) or {}).get("archived_by_bot"):
                    continue
                FRONTEND.unarchive(cid)
                _owner_rooms.update(cid, archived_by_bot=False)
                _ea_channels.set_archived(cid, False)
                _CHANNEL_SCOPE_CACHE.pop(cid, None)
                changed.append(f"unarchived #{e.get('name')} ({e['project']} is active again)")
        except (_chat.AlreadyArchived, _chat.NotArchived):
            _ea_channels.set_archived(cid, st in ("dormant", "closed"), by="bot")
        except Exception as ex:
            log.warning(f"room hygiene for {cid}: {str(ex)[:160]}")
    return changed



def _journal_room_note(pid: str, text: str) -> None:
    try:
        from preprocessor import project_store as _ps
        conn = _ps._get_db()
        conn.execute("INSERT INTO project_events (project_id,ts,kind,text) VALUES (?,?,?,?)",
                     (pid, _ps._now(), "note", text))
        conn.commit()
    except Exception as e:
        log.warning(f"journal note for {pid} failed: {e}")


def _room_hygiene_loop():
    """Every ROOM_HYGIENE_INTERVAL_S: rooms follow their project's status."""
    while True:
        try:
            _finish_project_renames()
        except Exception as e:
            log.warning(f"unfinished project renames: {e}")
        try:
            for line in _room_hygiene_pass():
                log.info(f"room hygiene: {line}")
        except Exception as e:
            log.warning(f"room hygiene failed: {e}")
        time.sleep(ROOM_HYGIENE_INTERVAL_S)


def _home_publisher_loop():
    """Keep the Home tab fresh even if app_home_opened is not subscribed
    in the app manifest: publish at startup and every 15 minutes. The
    same heartbeat runs the entity auto-merge scan, so intraday sibling
    emails fold within minutes, not at the next 4 AM briefing — each new
    merge announced in-channel (loud by design, same as the briefing)."""
    time.sleep(12)
    while True:
        try:
            from preprocessor import project_store
            for m in project_store.auto_merge_scan():
                FRONTEND.post(
                    channel=CHANNEL_ID,
                    text=(f":link: Auto-merged {len(m['merged_ids'])} item(s) "
                          f"about *{m['entity']}* under "
                          f"“{m['primary_desc']}”. Say *unmerge* if wrong."))
        except Exception as e:
            log.warning(f"intraday auto-merge scan failed: {e}")
        _publish_home()
        time.sleep(900)
