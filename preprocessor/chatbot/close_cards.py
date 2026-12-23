"""Close proposals (closure.py): the rows a signal says look done, gathered
on one card in the owner's DM with Close all, and Close or Still open per
row; the notes for the closes a promoted signal made at once, with Reopen;
the presses on both and the quick answer's Not done. With them the one
list of the web chat (_one_list), where Home lists those rows instead of
the cards, and the one notification that opens Home (_home_push).

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import json
import logging
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from preprocessor import atomic_io as _atomic, brand as _brand, chat as _chat
from preprocessor.chatbot import app
from preprocessor.chatbot.turns import _active_dispatches, _dispatch_lock
from preprocessor.chatbot.cards import _post_card
from preprocessor.chatbot.private_state import _private_state
from preprocessor.chatbot.send import _verify_button_user
from preprocessor.chatbot.drafts import _LEDGER_OPEN_STATUSES, _replace_buttons_with_status

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py once it has made the last of them, before any
# code of this module runs (chatbot.bind): the bot's own objects, never
# replaced after that.
BOUND = (
    "FRONTEND", "SCRIPT_DIR", "_CARDS", "_GMAIL_ACCOUNT", "_graph_json", "_quick_corrected",
    "_resolve_dm_channel",
)
FRONTEND = None
SCRIPT_DIR = None
_CARDS = None
_GMAIL_ACCOUNT = None
_graph_json = None
_quick_corrected = None
_resolve_dm_channel = None


# ---------------------------------------------------------------------------
# Close proposals: rows that look done close on the user's click
# ---------------------------------------------------------------------------
# A signal that is not decisive (closure.py) leaves the row open with a
# proposal on it. The router gathers the new ones for CLOSE_CARD_WINDOW_S
# from the oldest, then puts them all on one card in the owner's DM: Close
# all, or one by one with Close / Still open per row, in the card's own
# thread. A row the user keeps open has that signal vetoed for it. Every
# button names its rows (`ledger_id`, `ledger_ids`), so the web chat's Mark
# done on the card's thread is its Close (web_thread_state). A card with no
# answer in CLOSE_CARD_EXPIRE_S gives way to a status line; its rows stay
# on the briefing's "Looks done?" line.
#
# A signal the hill climb promoted (closure_policy.py) closes at once
# instead. The router posts a note for each such close, all of one tick in
# one thread, whose Reopen button opens the row again, and then archives
# the row's mail as any close does (ledger.py promoted --noted). A note
# waits on nobody (`undo`): it never enters Needs you.
_CLOSE_BATCHES = _private_state("close-proposal-batches.json")
CLOSE_PROPOSAL_CHECK_S = 300
CLOSE_CARD_WINDOW_S = 3600
CLOSE_CARD_EXPIRE_S = 7 * 86400
CLOSE_CARD_MAX = 15
PROMOTED_NOTE_MAX = 10
_LAST_PROPOSAL_CHECK = [0.0]
_LAST_EXPIRY_CHECK = [0.0]
_LAST_PROMOTED_CHECK = [0.0]
CLOSE_CARD_EXPIRED = (":zzz: No answer in 7 days. It stays on your list, on the briefing's "
                      "Looks done? line.")


# One list (ChatFrontend.one_list, the web chat's default; docs/webchat.md,
# Home): every card whose press needs no token is a Home item, never a card
# in Action requests. The ticks below then post no close card, no close
# note, no reply block and no case card: Home lists the same rows and cases
# (home_screen, home_items), and a press there runs the same code a press
# on the card ran (the hooks set on Home below). What first needs the owner
# notifies once, opening Today on the items it names (_home_push). Slack,
# and the web chat with `"one_list": false` in its `home` block, keep the
# cards.
_HOME_PUSHED = _private_state("home-pushed.json")
_HOME_PUSHED_LOCK = threading.Lock()
HOME_PUSH_TITLE = "Today"
HOME_PUSH_KEEP_S = 60 * 86400


def _one_list() -> bool:
    return bool(getattr(FRONTEND, "one_list", False))


def _home_url(refs) -> str:
    """The address a Today push opens: Today with the items it names
    (`refs`: an item's ref, or the last part of it, a ledger id or a case
    id) marked and in view (docs/webchat.md, Today, A push names its
    items); Today alone with none."""
    from urllib.parse import quote
    names = [quote(str(r), safe="") for r in refs or () if r][:20]
    return f"{FRONTEND.app_url()}#/today/{','.join(names)}" if names else f"{FRONTEND.app_url()}#/home"


def _home_push(keys, line: str, refs=None) -> bool:
    """One list: one notification that opens Today on the items it names
    (`refs`, _home_url), for something that first needs the owner there
    (what a card's own push said before). Once per key in `keys`: a key
    pushed before pushes nothing again. `line` says what the items are, as
    they are now: the caller counts only what still waits. True when it
    went."""
    keys = [str(k) for k in keys or () if k]
    if not _one_list() or not keys:
        return False
    now = time.time()
    with _HOME_PUSHED_LOCK:
        try:
            done = json.loads(_HOME_PUSHED.read_text())
            done = done if isinstance(done, dict) else {}
        except Exception:
            done = {}
        new = [k for k in keys if k not in done]
        if not new:
            return False
        done = {k: v for k, v in done.items() if now - float(v or 0) < HOME_PUSH_KEEP_S}
        done.update({k: now for k in new})
        try:
            _atomic.write_json(_HOME_PUSHED, done, mode=0o600)
        except Exception as e:
            log.warning(f"Home push record failed: {e}")
    notify = getattr(FRONTEND, "notify", None)
    if not callable(notify):
        return False
    try:
        notify(HOME_PUSH_TITLE, _chat.card_text.short(line, 200), _home_url(refs), "home", urgency="high")
    except Exception as e:
        log.warning(f"Home push failed: {e}")
        return False
    return True


def _load_close_batches() -> dict:
    try:
        return json.loads(_CLOSE_BATCHES.read_text())
    except Exception:
        return {}


def _save_close_batches(data: dict) -> None:
    cutoff = time.time() - 14 * 86400
    data = {k: v for k, v in data.items() if v.get("created", 0) > cutoff}
    try:
        _atomic.write_json(_CLOSE_BATCHES, data, mode=0o600)
    except Exception as e:
        log.warning(f"close-proposal batch store failed: {e}")


def _ledger_cli(*argv) -> dict:
    """One ledger.py verb as the owner; {} when it printed no JSON."""
    import subprocess as sp
    r = sp.run(["python3", str(SCRIPT_DIR / "preprocessor" / "ledger.py"), *argv],
               capture_output=True, text=True, timeout=60, cwd=str(SCRIPT_DIR))
    out = r.stdout or ""
    try:
        return json.loads(out[out.find("{"):]) if "{" in out else {}
    except ValueError:
        return {}


def _proposal_line(n: int, row: dict) -> str:
    why = ((row.get("proposal") or {}).get("why") or row.get("why") or "").strip()
    desc = (row.get("description") or row.get("id") or "").strip()
    inert = _chat.card_text.inert
    return f"{n}. {inert(desc, 110)}" + (f" ({inert(why, 140)})" if why else "")


# A row on a close card carries its thread: the last messages (ledger
# recent_messages: who, when, the remote model's gist, never the mail's
# text, and no gist of a kept thread) and a link to the newest mail. An
# Outlook link carries the message's id, which a move to another folder
# changes, so the bot looks it up by conversation when it posts the card.
_MAIL_LINK_PREFIXES = ("https://outlook.office365.com/", "https://outlook.office.com/",
                       "https://outlook.live.com/")
_GMAIL_THREAD_RE = re.compile(r"[0-9a-f]{8,32}")


def _proposal_mail_links(rows: list[dict]) -> dict:
    """{ledger id: the link to its thread's newest mail}, for the rows that
    have one: one graph_actions call for all the Outlook threads; a Gmail
    thread's link needs no call. A lookup that fails leaves the row with
    no link."""
    from urllib.parse import quote
    links, convs = {}, {}
    for r in rows:
        tid = str(r.get("gmail_thread_id") or "")
        conv = str(r.get("conversation_id") or "")
        if tid:
            if _GMAIL_ACCOUNT and _GMAIL_THREAD_RE.fullmatch(tid):
                links[r["id"]] = (f"https://mail.google.com/mail/u/"
                                  f"{quote(_GMAIL_ACCOUNT, safe='@.')}/#all/{tid}")
        elif conv:
            convs.setdefault(conv, []).append(r["id"])
    if not convs:
        return links
    try:
        got = _graph_json("web-links", *[f"--conversation-id={c}" for c in convs])
    except Exception as e:
        log.warning(f"close-proposal mail links failed: {e}")
        return links
    found = got.get("links") if isinstance(got.get("links"), dict) else {}
    for conv, ids in convs.items():
        url = str((found.get(conv) or {}).get("web_link") or "")
        # The link goes into Slack's <url|label>: none of its marks inside.
        if url.startswith(_MAIL_LINK_PREFIXES) and not re.search(r"[\s<>|]", url):
            for rid in ids:
                links[rid] = url
    return links


def _mail_day(ts: str) -> str:
    """'Nov 14' in the user's zone; '' for a time that does not parse."""
    try:
        at = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return ""
    try:
        from preprocessor import user_tz as _user_tz
        at = at.astimezone(_user_tz.zone())
    except Exception:
        at = at.astimezone()
    return f"{at:%b} {at.day}"


def _recent_line(m: dict, row: dict) -> str:
    """One message of a row's thread: who, the day, the gist."""
    sender = str(m.get("from") or "").strip()
    if m.get("own"):
        who = "You"
    elif sender and sender.lower() == str(row.get("from_email") or "").lower() \
            and row.get("from_name"):
        who = str(row["from_name"]).strip()
    else:
        who = sender or "Someone"
    day = _mail_day(m.get("received") or "")
    head = f"{who}, {day}" if day else who
    gist = str(m.get("gist") or "").strip()
    note = gist or ("kept on your machine" if m.get("kept") else "")
    return _chat.card_text.inert(f"{head}: {note}" if note else head, 200)


def _mail_link(url: str, label: str) -> str:
    return f"<{url}|{label}>" if url else ""


def _close_proposals_card(batch_id: str, rows: list[dict],
                          links: dict | None = None) -> "_chat.ConfirmationCard":
    """The confirm card for rows that look done. `links` maps a ledger id
    to its thread's newest mail (_proposal_mail_links)."""
    links = links or {}
    n = len(rows)
    if n == 1:
        rid = rows[0]["id"]
        title = (":white_check_mark: *This looks done.* Tap Done, or Not done to keep it.\n"
                 + _proposal_line(1, rows[0])[3:])
        recent = [m for m in rows[0].get("recent") or [] if isinstance(m, dict)]
        lines = (["The last messages in its thread:"]
                 + [f"• {_recent_line(m, rows[0])}" for m in recent]) if recent else []
        link = _mail_link(links.get(rid, ""), "Open the newest email")
        lines += [link] if link else []
        value = {"ledger_id": rid, "batch": batch_id}
        return _chat.ConfirmationCard(
            kind="close", title=title, lines=lines,
            actions=[_chat.CardAction("close_proposed", ":white_check_mark: Done", value,
                                      "primary", "close"),
                     _chat.CardAction("keep_open_proposed", "Not done", value, "danger",
                                      "keep")],
            block_id=f"close_proposed_{batch_id}", fallback_text="\n".join([title] + lines))
    title = (f":white_check_mark: *{n} items look done.* Tap Done for all of them, or go "
             f"one by one and keep any that are not done.")
    lines = []
    for i, r in enumerate(rows):
        recent = [m for m in r.get("recent") or [] if isinstance(m, dict)]
        last = "Last: " + _recent_line(recent[-1], r) if recent else ""
        link = _mail_link(links.get(r["id"], ""), "open it")
        tail = " ".join(x for x in (last, link) if x)
        lines.append(_proposal_line(i + 1, r) + (f"\n{tail}" if tail else ""))
    value = {"batch": batch_id, "ledger_ids": [r["id"] for r in rows]}
    return _chat.ConfirmationCard(
        kind="close", title=title, lines=lines,
        actions=[_chat.CardAction("close_all_proposed", f":white_check_mark: Done ({n})",
                                  value, "primary", "close all"),
                 _chat.CardAction("review_proposed", ":memo: One by one", value, "",
                                  "one by one")],
        block_id=f"close_proposals_{batch_id}",
        fallback_text="\n".join([title] + lines))


def _proposal_value(ev: "_chat.ActionEvent") -> tuple[str, str, list]:
    """(ledger id, batch id, ledger ids) a close-proposal button names. A
    card from before the buttons named their rows carries a bare string:
    the row's id on a one-row card, the batch's id on a batch card."""
    v = ev.value
    if isinstance(v, dict):
        ids = [x for x in v.get("ledger_ids") or [] if isinstance(x, str)]
        return str(v.get("ledger_id") or ""), str(v.get("batch") or ""), ids
    return (str(v) if isinstance(v, str) else ""), "", []


def _epoch(ts) -> float:
    try:
        return datetime.strptime(str(ts)[:19], "%Y-%m-%dT%H:%M:%S") \
            .replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return 0.0


def _record_close_card(batch_id: str, rows: list[dict], ref, channel: str) -> None:
    batches = _load_close_batches()
    batches[batch_id] = {"ids": [r["id"] for r in rows], "created": time.time(),
                         "descriptions": {r["id"]: r.get("description") or "" for r in rows},
                         "channel": getattr(ref, "channel", "") or channel,
                         "card": getattr(ref, "id", "") or ""}
    _save_close_batches(batches)


def _post_close_proposals(force: bool = False) -> int:
    """Router tick: put the proposals no card carries yet on one card, once
    the oldest of them is CLOSE_CARD_WINDOW_S old, so the proposals of an
    hour (a briefing, a send, a night's reconcile) make one card and never
    a card each. Returns the count carded."""
    now = time.time()
    if not force and now - _LAST_PROPOSAL_CHECK[0] < CLOSE_PROPOSAL_CHECK_S:
        return 0
    _LAST_PROPOSAL_CHECK[0] = now
    with _dispatch_lock:
        live_runs = set(_active_dispatches)
    # A close on the owner's word that waits for its turn's check
    # (_settle_turn_claims) is carded only once that turn is over.
    rows = [r for r in (_ledger_cli("proposals").get("entries") or [])
            if not (r.get("proposal") or {}).get("carded")
            and not (r.get("claim_run") and r["claim_run"] in live_runs)]
    if not rows:
        return 0
    oldest = min(_epoch((r.get("proposal") or {}).get("first_at")
                        or (r.get("proposal") or {}).get("at") or "") for r in rows)
    if not force and now - oldest < CLOSE_CARD_WINDOW_S:
        return 0
    if _one_list():
        # Each is a Home item ("Looks done": Done, Not done). They stay
        # uncarded, so the cards come back if the owner turns one list off.
        n = len(rows)
        _home_push([f"close:{r['id']}" for r in rows],
                   "This looks done." if n == 1 else f"{n} items look done.", refs=[r["id"] for r in rows])
        return 0
    dm_channel = _resolve_dm_channel()
    if not dm_channel:
        return 0
    rows = rows[:CLOSE_CARD_MAX]
    batch_id = uuid.uuid4().hex[:12]
    try:
        ref = _post_card(dm_channel, _close_proposals_card(batch_id, rows,
                                                           _proposal_mail_links(rows)))
    except Exception as e:
        log.warning(f"close-proposal card failed: {e}")
        return 0
    _record_close_card(batch_id, rows, ref, dm_channel)
    _ledger_cli("proposals", "--mark-carded", *[r["id"] for r in rows])
    log.info(f"Close-proposal card posted for {len(rows)} row(s) (batch {batch_id})")
    return len(rows)


def _expire_close_cards(force: bool = False) -> int:
    """Router tick: a close-proposal card with no answer in
    CLOSE_CARD_EXPIRE_S gives way to a status line, so it leaves Needs you;
    its rows keep their proposals, on the briefing's "Looks done?" line. A
    card already answered (retired) is dropped from the store. A card none
    of whose rows still waits on the user (each was closed, or kept open,
    another way: the date rule, his word in chat) gives way at once, so no
    live card asks about a closed row. Returns the count retired."""
    now = time.time()
    if not force and now - _LAST_EXPIRY_CHECK[0] < CLOSE_PROPOSAL_CHECK_S:
        return 0
    _LAST_EXPIRY_CHECK[0] = now
    batches = _load_close_batches()
    if not batches:
        return 0
    listed = _ledger_cli("proposals")
    pending = {r.get("id") for r in (listed.get("entries") or [])}
    # No answer from the ledger is no news: only an answer can retire a card early.
    known = isinstance(listed.get("entries"), list)
    due = {k: v for k, v in batches.items()
           if now - float(v.get("created") or now) >= CLOSE_CARD_EXPIRE_S
           or (known and not any(i in pending for i in v.get("ids") or []))}
    if not due:
        return 0
    retired = 0
    for batch_id, b in due.items():
        batches.pop(batch_id, None)
        channel, card_id = b.get("channel") or "", b.get("card") or ""
        row = _CARDS.by_ref(channel, card_id) if channel and card_id else None
        if not row or row.get("status") != "live":
            continue
        open_ = any(i in pending for i in b.get("ids") or [])
        try:
            _replace_buttons_with_status(channel, card_id, CLOSE_CARD_EXPIRED if open_
                                         else ":information_source: It changed since the card. Nothing was done.")
            retired += 1
        except Exception as e:
            log.warning(f"close-proposal card expiry failed for batch {batch_id}: {e}")
    _save_close_batches(batches)
    if retired:
        log.info(f"Close-proposal cards expired: {retired}")
    return retired


def _promoted_note_card(row: dict) -> "_chat.ConfirmationCard":
    """The do-and-tell note for a row the hill climb closed at once."""
    inert = _chat.card_text.inert
    desc = inert((row.get("description") or row.get("id") or "").strip(), 110)
    why = inert((row.get("why") or "").strip(), 140)
    title = (f":white_check_mark: *Done:* {desc}" + (f" ({why})" if why else "")
             + "\nItems like this are done about nine times in ten, so it is off your list. "
               "Tap Not done if it still needs you.")
    return _chat.ConfirmationCard(
        kind="closed", title=title,
        actions=[_chat.CardAction("reopen_closed", ":leftwards_arrow_with_hook: Not done",
                                  {"ledger_id": row["id"]}, "", "reopen")],
        block_id=f"reopen_closed_{uuid.uuid4().hex[:12]}", fallback_text=title,
        no_default=True, undo=True)


def _note_promoted_closes(force: bool = False) -> int:
    """Router tick: one note for each row the hill climb closed at once that
    the user was not told of, the tick's notes in one thread (at most
    PROMOTED_NOTE_MAX; the rest wait for the next tick); then the rows'
    mail is archived and they are marked told. Returns the count."""
    now = time.time()
    if not force and now - _LAST_PROMOTED_CHECK[0] < CLOSE_PROPOSAL_CHECK_S:
        return 0
    _LAST_PROMOTED_CHECK[0] = now
    rows = (_ledger_cli("promoted").get("entries") or [])[:PROMOTED_NOTE_MAX]
    if not rows:
        return 0
    if _one_list():
        # Home's So far today lists each with Not done (the note's own);
        # no note, and no push: it asks nothing.
        told = [r["id"] for r in rows if r.get("id")]
        _ledger_cli("promoted", "--noted", *told)
        log.info(f"Promoted closes noted on Home: {len(told)}")
        return len(told)
    dm_channel = _resolve_dm_channel()
    if not dm_channel:
        return 0
    thread, told = None, []
    for row in rows:
        try:
            ref = _post_card(dm_channel, _promoted_note_card(row), thread_ts=thread)
        except Exception as e:
            log.warning(f"promoted-close note failed for {row.get('id')}: {e}")
            break
        thread = thread or getattr(ref, "thread_key", None) or getattr(ref, "id", None)
        told.append(row["id"])
    if told:
        _ledger_cli("promoted", "--noted", *told)
        log.info(f"Promoted closes noted: {len(told)}")
    return len(told)


@app.action("close_all_proposed")
def handle_close_all_proposed(ev: "_chat.ActionEvent"):
    if not _verify_button_user(ev):
        return
    _rid, batch_id, named = _proposal_value(ev)
    batch_id = batch_id or _rid
    batch = _load_close_batches().get(batch_id)
    ids = (batch or {}).get("ids") or named
    if not ids:
        _replace_buttons_with_status(ev.card.channel, ev.card.id,
                                     ":x: Nothing was done: this card is too old. Each item stays on your list.")
        return
    closed = [rid for rid in ids if _confirm_proposed(rid)]
    skipped = len(ids) - len(closed)
    if not closed:
        note = ":information_source: They changed since the card. Nothing was done."
    elif len(closed) == 1 and not skipped:
        note = ":white_check_mark: Done. It is off your list."
    else:
        note = (f":white_check_mark: Done. {len(closed)} "
                f"{'is' if len(closed) == 1 else 'are'} off your list.")
        if skipped:
            note += f" {skipped} changed since the card, so nothing was done to them."
    _replace_buttons_with_status(ev.card.channel, ev.card.id, note)
    batches = _load_close_batches()
    batches.pop(batch_id, None)
    _save_close_batches(batches)


def _confirm_proposed(rid: str, surface: str = "card") -> bool:
    """Done on a close proposal: the row closes on the owner's click. The
    row's history says where he pressed it (`surface`: a card, or Home
    through _home_close), as it does for Home's and the header's Done."""
    return _ledger_cli("confirm", "--id", rid, "--surface", surface).get("action") == "closed"


# What Not done says: the row is open, and held until the owner wants it
# (ledger.is_held: new mail on its thread or its date two days away brings
# it back on its own).
HOLD_SAID = f"Not done. {_brand.assistant()} holds it for a week, or until something changes."


def _hold_row(rid: str) -> None:
    """Not done means "still open, not now": the row is held (ledger.py
    hold), out of Home's list and the briefing until it comes back. A hold
    that is not written leaves the row on the list, as before."""
    out = _ledger_cli("hold", "--id", rid)
    if not out.get("ok"):
        log.warning(f"Not done kept {rid} open but did not hold it: {out.get('error') or out}")


def _keep_open_proposed(rid: str) -> bool:
    """Not done on a close card (and on Home): the row stays open, the
    evidence is vetoed for it, and it is held."""
    ok = bool(_ledger_cli("reject", "--id", rid).get("ok"))
    if ok:
        _hold_row(rid)
    return ok


def _reopen_closed(rid: str) -> bool:
    """Not done on a promoted close's note (and on Home): the row opens
    again through the ledger's reopen, which vetoes the signal for the
    row, and the hill climb moves the signal back to proposing; the row
    is then held."""
    day = datetime.now().strftime("%Y-%m-%d")
    out = _ledger_cli("update", "--id", rid, "--status", "open", "--last-action",
                      f"{day}: reopened by the owner from the close note")
    ok = (out.get("entry") or {}).get("status") in _LEDGER_OPEN_STATUSES and not out.get("warning")
    if ok:
        _hold_row(rid)
    return ok


def _home_close(rid: str, keep: bool) -> dict:
    """Home's Done (once its Undo window passed) or Not done on a close
    proposal: the close card's own Done or Not done."""
    if keep:
        ok = _keep_open_proposed(rid)
        return {"ok": ok, "said": HOLD_SAID if ok else "Nothing was done. Try again in a minute."}
    ok = _confirm_proposed(rid, "home")
    return {"ok": ok, "said": "Done. It is off your list." if ok
            else "It changed since you opened it. Nothing was done."}


def _home_reopen(rid: str) -> dict:
    """Home's Not done on a row Tacitus closed: the auto-close note's Not done."""
    ok = _reopen_closed(rid)
    return {"ok": ok, "said": HOLD_SAID if ok else "It changed since you opened it. Nothing was done."}


@app.action("review_proposed")
def handle_review_proposed(ev: "_chat.ActionEvent"):
    """One by one: a card per row, in the batch card's own thread, so the
    batch stays one conversation."""
    if not _verify_button_user(ev):
        return
    _rid, batch_id, named = _proposal_value(ev)
    batch_id = batch_id or _rid
    batches = _load_close_batches()
    batch = batches.pop(batch_id, None) or {}
    _save_close_batches(batches)
    pending = {r["id"]: r for r in (_ledger_cli("proposals").get("entries") or [])}
    _replace_buttons_with_status(ev.card.channel, ev.card.id, ":ok_hand: One by one:")
    thread = getattr(ev.card, "thread_key", "") or ev.card.id
    ids = [rid for rid in batch.get("ids") or named if rid in pending]
    links = _proposal_mail_links([pending[rid] for rid in ids])
    for rid in ids:
        row = pending[rid]
        sub = f"{batch_id}-{rid[-8:]}"
        try:
            ref = _post_card(ev.card.channel, _close_proposals_card(sub, [row], links),
                             thread_ts=thread)
        except Exception as e:
            log.warning(f"close-proposal row card failed for {rid}: {e}")
            continue
        _record_close_card(sub, [row], ref, ev.card.channel)


def _close_batch_answered(batch_id: str) -> None:
    if not batch_id:
        return
    batches = _load_close_batches()
    if batches.pop(batch_id, None) is not None:
        _save_close_batches(batches)


@app.action("close_proposed")
def handle_close_proposed(ev: "_chat.ActionEvent"):
    if not _verify_button_user(ev):
        return
    rid, batch_id, _ids = _proposal_value(ev)
    ok = bool(rid) and _confirm_proposed(rid)
    _replace_buttons_with_status(ev.card.channel, ev.card.id,
                                 ":white_check_mark: Done. It is off your list." if ok
                                 else ":information_source: It changed since the card. Nothing was done.")
    _close_batch_answered(batch_id)


@app.action("keep_open_proposed")
def handle_keep_open_proposed(ev: "_chat.ActionEvent"):
    if not _verify_button_user(ev):
        return
    rid, batch_id, _ids = _proposal_value(ev)
    if rid:
        _keep_open_proposed(rid)
    _replace_buttons_with_status(ev.card.channel, ev.card.id, f":pushpin: {HOLD_SAID}")
    _close_batch_answered(batch_id)


@app.action("reopen_closed")
def handle_reopen_closed(ev: "_chat.ActionEvent"):
    """Not done on a promoted close's note: the row opens again through the
    ledger's reopen (which vetoes the signal for the row), and the hill
    climb moves the signal back to proposing (closure.note_reopen)."""
    if not _verify_button_user(ev):
        return
    v = ev.value if isinstance(ev.value, dict) else {}
    rid = str(v.get("ledger_id") or "")
    if not rid:
        return
    ok = _reopen_closed(rid)
    _replace_buttons_with_status(ev.card.channel, ev.card.id,
                                 f":leftwards_arrow_with_hook: {HOLD_SAID}" if ok
                                 else ":information_source: It changed since the card. Nothing was done.")
    if v.get("quick"):
        _quick_reopened(ev.card.channel, ev.card.thread_key, ok)


def _quick_reopened(channel: str, thread_ts: str, ok: bool) -> None:
    """Not done on a quick close's line, in the conversation the owner
    typed "done" in: the quick answer was wrong (the dispatch log says so),
    and the conversation takes his Not done as its header button sets it,
    so it waits with the held item instead of reading as done. The row is
    already open and held; the state's own write-back is not run again."""
    _quick_corrected(channel, thread_ts)
    setter = getattr(FRONTEND, "web_set_state", None)
    if not (ok and channel and thread_ts and callable(setter)):
        return
    try:
        setter(channel, thread_ts, "needs_you", tap=False)
    except Exception as e:
        log.warning(f"quick close reopened in {thread_ts}, its state not set: {e}")
