"""A file dropped with no conversation chosen (the web chat's POST
/api/intake; docs/webchat.md, Filing a dropped file).

The drop opens a conversation in the EA channel. Each file in it is read
and matched to a project in code (file_intake.py: the reading runs as the
resident), recorded in the project store (project_files) at once, and
answered there with one receipt:

  - a clear match (file_intake.decide) is filed under its project; the
    receipt names the project and offers Wrong project;
  - anything else is asked once: the closest projects as buttons, No
    project, and a menu of every active project. Nothing is placed in a
    project until the owner chooses;
  - a file nothing can read gets a plain line that says so.

A meeting transcript, once it has its project (or none), gets one model
turn with a fixed instruction (filedrop_transcript_prompt): in the
project's room, whose session holds the project's context, or in the
drop's conversation when the project has no room or there is none. That turn records the
decisions in the project's journal and the obligations in the ledger, ties
the meeting on the calendar to the file, and answers in five lines or
fewer. It runs on the tier any message in that conversation runs on.

A meeting transcript imported from a watched folder (docs/transcripts.md)
takes the same path from the step after the download: filedrop_file, which
transcript_offer.hand_to_intake calls in the bot's process.

New code, not a move (docs/dev/bot-split.md), but for the @app.action
handlers of the receipt's three buttons at its end, moved here unchanged
from the bot. The bot calls filedrop_start from its message handler and
binds what this part reads of its own objects.
"""
import json
import logging
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from preprocessor import chat as _chat, claude_cli as _claude_cli, file_intake as _intake
from preprocessor import owner_trust as _owner_trust, project_store as _ps
from preprocessor.chatbot import app
from preprocessor.chatbot.cards import _post_card
from preprocessor.chatbot.turns import _active_lock, _active_threads
from preprocessor.chatbot.send import _verify_button_user
from preprocessor.chatbot.drafts import _replace_buttons_with_status
from preprocessor.chatbot.rooms import _rooms_on
from preprocessor.chatbot.room_scope import _channel_scope

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py when it imports this module (chatbot.bind):
# the bot's own objects, made once at its start and never replaced.
BOUND = (
    "EA_BOT_HOME", "EA_BOT_SCRIPT_DIR", "EA_BOT_USER", "EA_DIR", "FRONTEND", "SCRIPT_DIR",
    "_resident_text", "_swap_reaction", "handle_message_async",
)
EA_BOT_HOME = None
EA_BOT_SCRIPT_DIR = None
EA_BOT_USER = None
EA_DIR = None
FRONTEND = None
SCRIPT_DIR = None
_resident_text = None
_swap_reaction = None
handle_message_async = None

# The card kinds of the receipts (the web app tells them apart by these).
FILEDROP_FILED_CARD, FILEDROP_ASK_CARD = "file_filed", "file_ask"
# The dispatch's user for a transcript turn, as other automated turns name theirs.
FILEDROP_USER = "file-drop"
FILEDROP_MAX_FILES = 10
_FILEDROP_PICK_BLOCK = "filedrop-pick::"


def filedrop_is_intake(msg) -> bool:
    """A message of files the web chat marked as dropped with no
    conversation chosen (web_frontend.web_intake)."""
    raw = getattr(msg, "raw", None)
    return bool(getattr(msg, "files", None)) and isinstance(raw, dict) and raw.get("intake") is True


def filedrop_start(channel: str, thread_ts: str, ts: str, files: list, typed: str) -> bool:
    """File the dropped files in a worker, off the event loop. True: the
    message is handled here (also when it already was)."""
    with _active_lock:
        if ts in _active_threads:
            return True
        _active_threads.add(ts)
    threading.Thread(target=_filedrop_run, args=(channel, thread_ts, ts, list(files), typed or ""),
                     daemon=True).start()
    return True


def _filedrop_inert(text, limit: int = 120) -> str:
    return _chat.card_text.inert(str(text or ""), limit)


def _filedrop_post(channel: str, thread_ts: str, text: str) -> None:
    try:
        FRONTEND.post(channel=channel, thread_ts=thread_ts or None, text=text)
    except Exception as e:
        log.warning(f"file drop: a receipt did not post in {channel}: {e}")


def _filedrop_run(channel: str, thread_ts: str, msg_ts: str, files: list, typed: str) -> None:
    try:
        FRONTEND.react(channel, msg_ts, "eyes")
        for f in files[:FILEDROP_MAX_FILES]:
            try:
                _filedrop_one(channel, thread_ts, f, typed)
            except Exception as e:
                log.warning(f"file drop: {getattr(f, 'name', '?')!r} not filed: {e}")
                _filedrop_post(channel, thread_ts,
                               f":x: I could not file {_filedrop_inert(getattr(f, 'name', ''))}: "
                               f"{_filedrop_inert(e, 200)}. It is saved in the conversation.")
        _swap_reaction(channel, msg_ts, "eyes", "white_check_mark")
    except Exception as e:
        log.warning(f"file drop in {channel} failed: {e}")
    finally:
        with _active_lock:
            _active_threads.discard(msg_ts)


def _filedrop_resident() -> dict | None:
    """How the reading runs as the resident (file_intake.inspect_file),
    or None when this process may read the file itself (it is not the
    install's owner: the resident, a single-user install, a test)."""
    try:
        if not _owner_trust.is_owner_process():
            return None
    except Exception:
        pass  # unknown: read it as the resident, as an owner process does
    lead = _claude_cli.resident_path_dirs(
        Path(EA_BOT_SCRIPT_DIR) / ".venv", Path(EA_BOT_HOME) / ".local" / "bin",
        Path(SCRIPT_DIR) / "requirements.txt")
    return {"user": EA_BOT_USER, "home": str(EA_BOT_HOME), "ea_dir": str(EA_DIR),
            "path_env": ":".join(lead + [os.environ.get("PATH", "/usr/bin:/bin")])}


def _filedrop_owner_names() -> list:
    """The owner's own name from the profile: he speaks in every meeting
    and is in many projects, so the match leaves him out."""
    try:
        name = (json.loads(_resident_text(Path(EA_DIR) / "config" / "user-profile.json") or "{}")
                .get("name") or "")
    except (ValueError, TypeError, AttributeError):
        name = ""
    return [name] if isinstance(name, str) and name.strip() else []


def _filedrop_project_name(conn, pid: str) -> str:
    row = _ps._project(conn, pid) if pid else None
    return (row["name"] or pid) if row else pid


def _filedrop_project_room(pid: str) -> str:
    """The project's room, when rooms are on and the bot serves one for
    it; '' otherwise."""
    if not pid or not _rooms_on():
        return ""
    from preprocessor import ea_channels as _ea_channels
    for cid in _ea_channels.for_project(pid):
        scope = _channel_scope(cid)
        if scope and scope.get("project") == pid and not scope.get("archived"):
            return cid
    return ""


def _filedrop_one(channel: str, thread_ts: str, f, typed: str) -> None:
    name = getattr(f, "name", "") or "upload"
    local = FRONTEND.download(f, Path(EA_DIR) / "uploads") if getattr(f, "url", "") else None
    if not local:
        _filedrop_post(channel, thread_ts, f":warning: I could not save {_filedrop_inert(name)}, so "
                                           "nothing was filed. Drop it again.")
        return
    filedrop_file(channel, thread_ts, local, name, typed)


def filedrop_file(channel: str, thread_ts: str, local, name: str, typed: str = "") -> None:
    """File one file already in the uploads, with its receipt in the
    conversation (channel, thread_ts): read it, match its project, record
    it, post the receipt, and give a transcript its turn. A dropped file
    comes here after its download; a meeting transcript imported from a
    watched folder comes here from transcript_offer.hand_to_intake, with
    the matched meeting's subject as `typed`."""
    uploads = Path(EA_DIR) / "uploads"
    info = _intake.inspect_file(local, name, resident=_filedrop_resident(), uploads=uploads,
                                ea_dir=Path(EA_DIR))
    conn = _ps._get_db()
    if not info["readable"]:
        _ps.file_document(conn, path=local, name=name, kind=info["kind"],
                          gist=f"Not read: {info['error']}", how="none")
        conn.commit()
        _filedrop_post(channel, thread_ts,
                       f":warning: I could not read {_filedrop_inert(name)}: "
                       f"{_filedrop_inert(info['error'], 200)}. It is saved; nothing was filed.")
        return
    d = _intake.match(info, typed, exclude=_filedrop_owner_names(), conn=conn)
    high = d["confidence"] == "high"
    rec = _ps.file_document(conn, path=local, name=name, kind=info["kind"], gist=info["gist"],
                            project=d["project"] if high else "", text_path=info["text_path"],
                            how="match" if high else "pending")
    if not rec.get("ok"):
        raise RuntimeError(rec.get("error") or "the project store refused it")
    conn.commit()
    fid = rec["id"]
    runners = [{"id": c["id"], "name": _filedrop_project_name(conn, c["id"])} for c in d["candidates"]]
    if not high:
        _post_card(channel, filedrop_ask_card(fid, name, info["gist"], runners,
                                              _filedrop_active_projects()), thread_ts=thread_ts)
        return
    pname = _filedrop_project_name(conn, d["project"])
    reading = ""
    if info["kind"] == "transcript":
        room = _filedrop_project_room(d["project"])
        reading = FRONTEND.mention(room) if room else "here"
    _post_card(channel, filedrop_filed_card(fid, name, info["gist"], pname, _intake.why(d["by"]),
                                            [r["id"] for r in runners], reading),
               thread_ts=thread_ts)
    if info["kind"] == "transcript":
        filedrop_transcript_turn(fid, channel, thread_ts)


def _filedrop_active_projects() -> list:
    try:
        return _ps.list_active()
    except Exception as e:
        log.warning(f"file drop: the project list did not read: {e}")
        return []


# ── the receipts ──────────────────────────────────────────────────────

def filedrop_filed_card(fid: int, name: str, gist: str, project_name: str, why: str,
                        runners: list, reading: str = "") -> "_chat.ConfirmationCard":
    """A file filed by a clear match: where it went, what it is, why, and
    Wrong project. `reading` names where a transcript's turn runs (a
    room's mention, or "here"). A note of something done: it asks nothing
    and pushes nothing (undo)."""
    title = f":file_folder: Filed {_filedrop_inert(name)} under *{_filedrop_inert(project_name, 80)}*."
    lines = [_filedrop_inert(gist, 300)] if gist else []
    if why:
        lines.append(f"Matched by {why}.")
    if reading:
        lines.append(f"I am reading it {'here' if reading == 'here' else 'in ' + reading} "
                     "for decisions and to-dos.")
    return _chat.ConfirmationCard(
        kind=FILEDROP_FILED_CARD, title=title, lines=lines, undo=True,
        actions=[_chat.CardAction("filedrop_wrong", "Wrong project", {"f": fid, "c": list(runners)},
                                  "", "wrong")],
        fallback_text=" ".join(
            [f"Filed {_filedrop_inert(name)} under {_filedrop_inert(project_name, 80)}."]
            + ([_filedrop_inert(gist, 300)] if gist else [])))


def filedrop_ask_card(fid: int, name: str, gist: str, candidates: list, active: list,
                      now_under: str = "") -> "_chat.ConfirmationCard":
    """The one question for a file with no clear match: the closest
    projects as buttons, No project, and every other active project in a
    menu. The title holds no file name: a card's title is its push, on a
    locked screen. `now_under` names the project a correction moves it
    from."""
    shown = [c for c in candidates if c.get("id") and c["id"] != now_under][:_intake.MAX_CHOICES]
    lines = [f"{_filedrop_inert(name)}: {_filedrop_inert(gist, 300)}" if gist
             else _filedrop_inert(name)]
    if now_under:
        lines.append(f"It is under *{_filedrop_inert(now_under, 80)}* now.")
    elif not shown:
        lines.append("What it holds names no project I know.")
    lines.append("Nothing is filed under a project until you choose.")
    actions = [_chat.CardAction("filedrop_pick", c.get("name") or c["id"], {"f": fid, "p": c["id"]},
                                "", "pick") for c in shown]
    actions.append(_chat.CardAction("filedrop_pick", "No project", {"f": fid, "p": ""}, "", "none"))
    taken = {c["id"] for c in shown} | {now_under}
    options = [(p.get("name") or p["id"], p["id"]) for p in active if p.get("id") not in taken]
    return _chat.ConfirmationCard(
        kind=FILEDROP_ASK_CARD, title=":file_folder: Which project is this file for?", lines=lines,
        actions=actions, no_default=True,
        select=_chat.CardSelect("filedrop_pick_menu", "Another project…", options) if options else None,
        block_id=f"{_FILEDROP_PICK_BLOCK}{fid}",
        fallback_text=(f"Which project is {_filedrop_inert(name)} for?"
                       + (f" {_filedrop_inert(gist, 300)}" if gist else "")))


# ── the owner's answer ────────────────────────────────────────────────

def _filedrop_value(raw) -> dict:
    """A receipt button's value ({"f": file id, "p": project, "c": the
    runners-up}), from a dict or its JSON."""
    if not isinstance(raw, dict):
        try:
            raw = json.loads(raw or "{}")
        except (ValueError, TypeError):
            raw = {}
    raw = raw if isinstance(raw, dict) else {}
    try:
        fid = int(raw.get("f"))
    except (TypeError, ValueError):
        fid = None
    got = raw.get("c")
    runners = [c for c in got if isinstance(c, str)] if isinstance(got, list) else []
    return {"f": fid, "p": str(raw.get("p") or ""), "c": runners}


def filedrop_pick(ev) -> None:
    """A project button or No project on the question."""
    v = _filedrop_value(ev.value)
    if v["f"] is not None:
        filedrop_place(ev.card, v["f"], v["p"])


def filedrop_pick_menu(ev) -> None:
    """A project from the question's menu (the file's id rides in the
    block id)."""
    block = str(getattr(ev, "block_id", "") or "")
    try:
        fid = (int(block[len(_FILEDROP_PICK_BLOCK):]) if block.startswith(_FILEDROP_PICK_BLOCK)
               else None)
    except ValueError:
        fid = None
    if fid is not None and ev.selected:
        filedrop_place(ev.card, fid, str(ev.selected))


def filedrop_place(card, fid: int, pid: str) -> None:
    """Put the file where the owner chose, with what was written from it,
    and turn the question into a status line. A transcript that waited for
    this answer gets its turn now."""
    conn = _ps._get_db()
    row = _ps.get_file(conn, fid)
    if row is None:
        _replace_buttons_with_status(card.channel, card.id, "That file is no longer on record.")
        return
    waited = row["how"] == "pending"
    before = row["project_id"]
    out = _ps.move_file(conn, fid, pid, how="owner")
    name = _filedrop_inert(row["name"])
    if not out.get("ok"):
        _replace_buttons_with_status(card.channel, card.id, f":x: {name} did not move: "
                                                            f"{_filedrop_inert(out.get('error'), 200)}.")
        return
    conn.commit()
    if out["to"]:
        status = f":file_folder: Filed {name} under *{_filedrop_inert(_filedrop_project_name(conn, pid), 80)}*."
    else:
        status = f":file_folder: Kept {name} with no project."
    if before and (out["journal"] or out["rows"]):
        n, m = out["journal"], len(out["rows"])
        status += (f" From {_filedrop_inert(_filedrop_project_name(conn, before), 80)}: {n} journal "
                   f"entr{'y' if n == 1 else 'ies'} and {m} ledger row{'' if m == 1 else 's'} "
                   f"{'went' if out['to'] else 'came off'} with it.")
    if waited and row["kind"] == "transcript":
        where = filedrop_transcript_turn(fid, card.channel, card.thread_key or card.id)
        status += (f" I am reading it {'in ' + FRONTEND.mention(where) if where else 'here'} "
                   "for decisions and to-dos.")
    _replace_buttons_with_status(card.channel, card.id, status)


def filedrop_wrong(ev) -> None:
    """Wrong project on a filed receipt: the question again, without the
    project it is under."""
    v = _filedrop_value(ev.value)
    if v["f"] is None:
        return
    conn = _ps._get_db()
    row = _ps.get_file(conn, v["f"])
    if row is None:
        _replace_buttons_with_status(ev.card.channel, ev.card.id, "That file is no longer on record.")
        return
    runners = [{"id": c, "name": _filedrop_project_name(conn, c)} for c in v["c"] if _ps._project(conn, c)]
    _replace_buttons_with_status(ev.card.channel, ev.card.id,
                                 f":file_folder: {_filedrop_inert(row['name'])}: choose its project below.")
    card = filedrop_ask_card(row["id"], row["name"], row["gist"], runners, _filedrop_active_projects(),
                             now_under=row["project_id"])
    _post_card(ev.card.channel, card, thread_ts=ev.card.thread_key or ev.card.id)


# ── the transcript's turn ─────────────────────────────────────────────

def filedrop_transcript_prompt(row: dict, project_name: str, hint: str, script_dir) -> str:
    """The fixed instruction for a transcript's one turn."""
    fid, pid = row["id"], row["project_id"]
    tool = f"python3 {script_dir}/preprocessor"
    where = (f"under project '{pid}' ({project_name})" if pid else "with no project")
    text = row.get("text_path") or row["path"]
    lines = [
        f"[A meeting transcript the user dropped in the chat with no conversation chosen. The bot "
        f"filed it {where} as file {fid} in the project store; do not file it again.]",
        "",
        f"Read it: {text}"
        + (f" (its speaker turns, times dropped; the original is {row['path']})" if row.get("text_path") else "")
        + f". {row.get('gist') or ''} {hint}".rstrip(),
        "",
        "Do these, then reply:",
    ]
    if pid:
        lines.append(f"1. Each decision the meeting made: `{tool}/project_store.py journal --project {pid} "
                     f"--kind decision --file-id {fid} --text \"<who decided what>\"`.")
    else:
        lines.append("1. Each decision the meeting made: there is no project to journal under, so name "
                     "the decisions in your reply.")
    project_flag = f" --project {pid}" if pid else ""
    lines += [
        f"2. Each thing the user agreed to do: a ledger row (`{tool}/ledger.py add`, a rich row: what, "
        f"for whom, by when, from this meeting) with `--set source_file={fid}{project_flag}`, and "
        f"`--deadline` when the meeting set a date, else `--closes-on manual`.",
        "3. Each thing someone agreed to do for the user, only when the user asked them for it: a "
        "`waiting` row, the same way. Nothing for work people took on among themselves.",
        f"4. The meeting on the calendar: look for one event at that time with these people "
        f"(`{tool}/graph_actions.py calendar-view` and `{tool}/google_calendar_client.py get-events`; "
        f"reads only). When one matches, `{tool}/project_store.py link-file --id {fid} --event-id "
        f"<its id> --event-title \"<its subject>\"`.",
        "",
        "Draft no mail and stage no event. Reply in five lines or fewer: what you filed where, the "
        "ledger rows you added (their ids), and what you were not sure of.",
    ]
    return "\n".join(lines)


def filedrop_transcript_turn(fid: int, channel: str, thread_ts: str) -> str:
    """Start the transcript's turn: in its project's room (a new thread
    there, opened by one line) when it has one, else in the drop's
    conversation. Returns the room's id, or '' for the conversation."""
    conn = _ps._get_db()
    row = _ps.get_file(conn, fid)
    if row is None:
        return ""
    pid = row["project_id"]
    room = _filedrop_project_room(pid)
    try:
        received = datetime.fromisoformat(str(row["received"]).replace("Z", "+00:00"))
    except ValueError:
        received = datetime.now(timezone.utc)
    # The gist says how long it runs; the hint says when it was.
    prompt = filedrop_transcript_prompt(row, _filedrop_project_name(conn, pid),
                                        _intake.meeting_hint(row["name"], received), EA_BOT_SCRIPT_DIR)
    line = (f":page_facing_up: Reading {_filedrop_inert(row['name'])}, a meeting transcript you dropped, "
            "for decisions and to-dos.")
    where_ch, where_ts = (room, None) if room else (channel, thread_ts)
    try:
        seed = FRONTEND.post(channel=where_ch, thread_ts=where_ts, text=line)
    except Exception as e:
        log.warning(f"file drop: the transcript turn for file {fid} did not start: {e}")
        return ""
    key, ts = where_ts or seed.thread_key or seed.id, seed.id
    with _active_lock:
        if ts in _active_threads:
            return room
        _active_threads.add(ts)
    log.info(f"file drop: transcript file {fid} read in {where_ch} {key}")
    threading.Thread(target=handle_message_async,
                     args=(where_ch, key, ts, prompt, FILEDROP_USER, bool(where_ts)),
                     daemon=True).start()
    return room


@app.action("filedrop_pick")
def on_filedrop_pick(ev: "_chat.ActionEvent"):
    if not _verify_button_user(ev):
        return
    try:
        filedrop_pick(ev)
    except Exception as e:
        log.warning(f"filedrop_pick failed: {e}")


@app.action("filedrop_pick_menu")
def on_filedrop_pick_menu(ev: "_chat.ActionEvent"):
    if not _verify_button_user(ev):
        return
    try:
        filedrop_pick_menu(ev)
    except Exception as e:
        log.warning(f"filedrop_pick_menu failed: {e}")


@app.action("filedrop_wrong")
def on_filedrop_wrong(ev: "_chat.ActionEvent"):
    if not _verify_button_user(ev):
        return
    try:
        filedrop_wrong(ev)
    except Exception as e:
        log.warning(f"filedrop_wrong failed: {e}")
