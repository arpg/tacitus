"""Work cases (case_surface.py; letters through letter_surface.py): a new
case's one decision, one block per open case with its parts, dates and
states, the loud rungs of the date ladder and a new message on a case's
thread; the presses on them, the turns they start in the card's thread, and
the choices Home runs on a case.

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import json
import logging
import re
import threading
import time
from preprocessor import atomic_io as _atomic, brand as _brand, chat as _chat
from preprocessor.chatbot import app
from preprocessor.chatbot.cards import _card_ref, _post_card
from preprocessor.chatbot.private_state import _private_state
from preprocessor.chatbot.send import _verify_button_user
from preprocessor.chatbot.close_cards import _home_push, _one_list
from preprocessor.chatbot.drafts import _replace_buttons_with_status

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py once it has made the last of them, before any
# code of this module runs (chatbot.bind): the bot's own objects, never
# replaced after that.
BOUND = (
    "FRONTEND", "OWNER_USER_ID", "_CARDS", "_item_conversation", "_keep_item_conversation",
    "_resolve_dm_channel", "_strip_slack_markup", "handle_message_async",
)
FRONTEND = None
OWNER_USER_ID = None
_CARDS = None
_item_conversation = None
_keep_item_conversation = None
_resolve_dm_channel = None
_strip_slack_markup = None
handle_message_async = None


# ---------------------------------------------------------------------------
# Work cases: the new-case decision, one case block per open case, the
# loud rungs of the date ladder and a new message on a case's thread
# (case_surface.py; letters through letter_surface.py)
# ---------------------------------------------------------------------------
# letters.py keeps one case per person the owner was asked to write for;
# cases.py keeps every other kind (a review, a form, a report). The router
# posts in the owner's DM (Action requests on the web chat) a new case's
# one decision (a letter's "Will you write it?": Yes, Yes and ask for
# materials, No; a review's "Will you do this review?") and, once he said
# yes, one live block per open case with its parts, dates and states. A
# loud rung (the day before a part's date, the day itself, the day after)
# posts the block again, its old card retired: a new card pushes and tops
# the list. So does a new message from the other side on one of the
# case's threads (case rows are no replies owed, so nothing else would
# show it). A press runs the surface's answer (letters_work decides a
# letter's); a turn it asks for runs in the card's own thread, as Draft it
# does on a Replies row. Every button names the case's rows as `rows`,
# never `ledger_id`, so the web chat's Mark done never closes a part. No
# confirmation token is involved: no case card sends anything.
_LETTER_CARDS = _private_state("letter-cards.json")
_CASE_CARDS = _private_state("case-cards.json")
LETTER_CHECK_S = 300
_LAST_LETTER_CHECK = [0.0]
LETTER_CARD_GONE = ":information_source: It changed since the card. Nothing was done."
CASE_CARD_GONE = ":information_source: It changed since the card. Nothing was done."


def _load_cards_file(path) -> dict:
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_cards_file(path, data: dict) -> None:
    cutoff = time.time() - 60 * 86400
    data["sent"] = {k: v for k, v in (data.get("sent") or {}).items() if float(v or 0) > cutoff}
    try:
        _atomic.write_json(path, data, mode=0o600)
    except Exception as e:
        log.warning(f"case card store failed: {e}")


def _load_letter_cards() -> dict:
    return _load_cards_file(_LETTER_CARDS)


def _save_letter_cards(data: dict) -> None:
    _save_cards_file(_LETTER_CARDS, data)


def _load_case_cards() -> dict:
    return _load_cards_file(_CASE_CARDS)


def _save_case_cards(data: dict) -> None:
    _save_cards_file(_CASE_CARDS, data)


def _letter_card(spec: dict) -> "_chat.ConfirmationCard":
    """A case_surface card spec (a letter's or any kind's) as the
    frontend's card. An action's seventh item, when it has one, is its
    date picker (CardAction.date)."""
    inert = _chat.card_text.inert
    actions = [_chat.CardAction(a[0], a[1], a[2], a[3], a[4], ask=a[5],
                                **({"date": dict(a[6])} if len(a) > 6 and a[6] else {}))
               for a in spec["actions"]]
    sel = spec.get("select")
    select = _chat.CardSelect(sel[0], sel[1], list(sel[2])) if sel else None
    lines = [inert(ln, 300) if not ln.startswith("<https://") else ln for ln in spec["lines"]]
    # A field's value is plain: every frontend renders it as inert text.
    fields = [_chat.CardField(k, _chat.card_text.short(v, 120))
              for k, v in spec.get("fields") or []]
    return _chat.ConfirmationCard(
        kind=spec["kind"], title=spec["title"], lines=lines, fields=fields, actions=actions,
        select=select, block_id=spec["block_id"], no_default=bool(spec.get("no_default")),
        fallback_text="\n".join([spec["title"]] + lines))


def _case_rows() -> dict:
    """The open ledger rows by id ({} when they cannot be read)."""
    from preprocessor import ledger as _lg
    try:
        return {r.get("id"): r for r in _lg.get_open_entries() if r.get("id")}
    except Exception:
        return {}


def _letter_levels(cases: list) -> dict:
    """{case id: keep level}, the destinations' rows checked against the
    mail's records (keep_gate, failing closed)."""
    from preprocessor import letter_surface as _ls
    rows = _case_rows()
    return {str(c.get("id")): _ls.level(c, rows) for c in cases}


def _case_levels(cases: list) -> dict:
    """{case id: keep level} for the cases of every other kind."""
    from preprocessor import case_surface as _cs
    rows = _case_rows()
    return {str(c.get("id")): _cs.level(c, rows) for c in cases}


def _post_letter_cards(force: bool = False) -> int:
    """Router tick: post the cards card_plan asks for, for the letters and
    for every other kind, mark the quiet rungs, retire the cards of cases
    that are no longer open. Returns the count of cards posted."""
    now = time.time()
    if not force and now - _LAST_LETTER_CHECK[0] < LETTER_CHECK_S:
        return 0
    _LAST_LETTER_CHECK[0] = now
    from preprocessor import case_surface as _cs
    from preprocessor import letter_surface as _ls
    others = _cs.other_kinds()
    # A case he said yes to with no date takes the earliest date its places
    # state, with no question; he is told in one line for all of them.
    _cs.write_stated_dates()
    letters_now = _ls.load_cases()
    others_now = _cs.load_cases(kinds=others) if others else []
    posted = _tell_stated_dates([(_ls, letters_now, _load_letter_cards, _save_letter_cards, _letter_levels),
                                 (_cs, others_now, _load_case_cards, _save_case_cards, _case_levels)])
    posted += _post_kind_cards(_ls, letters_now, _load_letter_cards, _save_letter_cards,
                               _letter_levels, now, ":information_source: This letter case is closed now.")
    if others:
        posted += _post_kind_cards(_cs, others_now, _load_case_cards,
                                   _save_case_cards, _case_levels, now, ":information_source: This is closed now.")
    posted += _post_which_cards(_cs, now)
    if posted:
        log.info(f"Case cards posted: {posted}")
    return posted


def _tell_stated_dates(stores: list) -> int:
    """One line in the DM for every case whose date was set from what they
    asked and not yet told (case_surface.told_dates, stated_line); nothing
    to answer. `stores` is [(surface, cases, load, save, levels_of)].
    Returns 1 when it posted."""
    from preprocessor import case_surface as _cs
    items, marks = [], []
    for surface, cases, load, save, levels_of in stores:
        data = load()
        todo = surface.told_dates(cases, data.get("cards") or {})
        if todo:
            levels = levels_of(todo)
            items += [(_cs._tag(c, _cs.kind_of(c)), levels.get(str(c.get("id")), "local")) for c in todo]
            marks.append((data, save, todo))
    if not items:
        return 0
    dm_channel = _resolve_dm_channel()
    if not dm_channel:
        return 0
    if not _one_list():
        # One list: no line in Action requests; the yes on Home said its
        # date, and the case comes back on Home at its time with it.
        try:
            FRONTEND.post(channel=dm_channel, text=_cs.stated_line(items, _cs.today_local()))
        except Exception as e:
            log.warning(f"stated dates line not posted: {e}")
            return 0
    for data, save, todo in marks:
        cards = data.setdefault("cards", {})
        for c in todo:
            rec = cards.setdefault(str(c.get("id")), {})
            rec["told"] = rec["do_by"] = str(c.get("do_by") or "")
        save(data)
    return 1


def _cards_back(cards: dict) -> None:
    """One list turned off: a case or question Home held gets its card on
    the next tick. Its record from one list stands for no card: it goes,
    and what the owner was told (a date, its parts) stays."""
    for key in [k for k, r in cards.items() if r.get("home")]:
        rest = {k: v for k, v in cards[key].items()
                if k not in ("kind", "live", "card", "channel", "posted", "home", "sig", "asked_date")}
        if rest:
            cards[key] = rest
        else:
            del cards[key]


def _post_kind_cards(surface, cases: list, load, save, levels_of, now: float, closed: str) -> int:
    """One store's tick: `surface` is letter_surface (the letters) or
    case_surface (every other kind); `load` and `save` its card record;
    `closed` the status line of a retired card."""
    data = load()
    cards, sent = data.setdefault("cards", {}), data.setdefault("sent", {})
    home = _one_list()
    if not home:
        _cards_back(cards)
    for cid, rec in cards.items():
        if rec.get("live") and rec.get("card"):
            row = _CARDS.by_ref(rec.get("channel") or "", rec["card"])
            if row is not None and row.get("status") != "live":
                rec["live"] = False  # answered, expired or replaced elsewhere
    today = surface.today_local()
    # A message on a case's thread is news for a case with a card record
    # (a block, or a quiet case once answered): it surfaces once.
    watched = [c for c in cases if cards.get(str(c.get("id") or "")) and not surface.is_new(c)]
    news = surface.news_marks(watched, _case_rows()) if watched else {}
    plan = surface.card_plan(cases, cards, today, sent, news)
    if not plan:
        return 0
    dm_channel = _resolve_dm_channel()
    if not dm_channel:
        return 0
    levels = levels_of(cases) if any(p["what"] in ("ask", "case", "remind", "join", "news", "date",
                                                   "update", "note")
                                     for p in plan) else {}
    posted = 0
    for p in plan:
        cid, what = p["case"], p["what"]
        rec = cards.get(cid) or {}
        gone = {"retire": closed, "date": ":calendar: One date for all of it: a new card asks for it.",
                "case": ":white_check_mark: Answered. A new card has the next step."}
        if rec.get("live") and (rec.get("card") or rec.get("home")) and (
                what in ("retire", "remind", "news", "date", "quiet")
                or (what == "case" and rec.get("kind") in ("ask", "date"))):
            case = surface.find(cases, cid)
            try:
                if rec.get("card"):  # one list has no card to retire
                    _replace_buttons_with_status(
                        rec.get("channel") or dm_channel, rec["card"],
                        surface.quiet_words(case, today) if what == "quiet" and case is not None
                        else gone.get(what) or ":information_source: A newer card for this is in the list.")
            except Exception as e:
                log.warning(f"case card {cid}: not retired: {e}")
            rec["live"] = False
        for key in ("do_by", "parts"):
            if key in p:
                rec[key] = p[key]  # what the owner has been shown of the case
        if what in ("retire", "quiet", "mark"):
            sent.update({k: now for k in p.get("keys") or []})
            cards[cid] = rec
            continue
        if what == "note":
            case = surface.find(cases, cid)
            text = surface.note_text(case, p, today, levels.get(cid, "local")) if case is not None else ""
            if text and not home:  # one list: the case's item on Home says it
                try:
                    FRONTEND.post(channel=rec.get("channel") or dm_channel,
                                  thread_ts=rec.get("card") if rec.get("live") else None, text=text)
                    posted += 1
                except Exception as e:
                    log.warning(f"case note {cid}: not posted: {e}")
            if p.get("at"):
                rec["news_at"] = p["at"]
            cards[cid] = rec
            continue
        if what == "update":
            case = surface.find(cases, cid)
            if home and rec.get("home"):
                rec["sig"] = p.get("sig") or rec.get("sig")  # Home draws it as it is now
            elif case is not None and rec.get("card"):
                try:
                    FRONTEND.update_card(_card_ref(rec.get("channel") or dm_channel, rec["card"]),
                                         _letter_card(surface.case_spec(case, today, levels.get(cid, "local"))))
                    rec["sig"] = p.get("sig") or rec.get("sig")
                except Exception as e:
                    log.warning(f"case card {cid}: not redrawn: {e}")
            sent.update({k: now for k in p.get("keys") or []})
            cards[cid] = rec
            continue
        case = surface.find(cases, cid)
        if case is None:
            continue
        lv = levels.get(cid, "local")
        if what == "join":
            q = next((x for x in surface.questions(case, "join") if str(x.get("id")) == p["question"]), None)
            if q is None:
                continue
            if home:
                # its case's item on Home asks it first (case_surface.home_join)
                spec = surface.join_spec(case, q, lv)
                _home_push([f"case:{p['key']}"], _strip_slack_markup(spec["title"]), refs=[cid])
                cards[p["key"]] = {"kind": "join", "live": True, "card": "", "home": True,
                                   "channel": dm_channel, "posted": now}
                continue
            try:
                ref = _post_card(dm_channel, _letter_card(surface.join_spec(case, q, lv)))
            except Exception as e:
                log.warning(f"case question {p['question']}: not posted: {e}")
                continue
            posted += 1
            cards[p["key"]] = {"kind": "join", "live": True, "card": getattr(ref, "id", "") or "",
                               "channel": getattr(ref, "channel", "") or dm_channel, "posted": now}
            continue
        fresh = news.get(cid) or {}
        if what == "ask" or p.get("kind") == "ask":
            spec = surface.decision_spec(case, today, lv)
        elif what == "date":
            spec = surface.date_spec(case, today, lv)
        else:
            reminder = surface.reminder_text(case, p.get("items") or [], today, lv) if what == "remind" else ""
            spec = surface.case_spec(case, today, lv, reminder=reminder,
                                     news=fresh.get("items") if what == "news" else None)
        if home:
            # One list: the case is a Home item (case_surface.home_items) with
            # this card's answers; one push says it needs the owner, where
            # the card's own push did. The record stands for the card.
            _home_push([f"case:{cid}:{what}:{now:.0f}"], _strip_slack_markup(spec["title"]), refs=[cid])
            ref = None
        else:
            try:
                ref = _post_card(dm_channel, _letter_card(spec))
            except Exception as e:
                log.warning(f"case card {cid}: not posted: {e}")
                continue
            posted += 1
        kind = "date" if what == "date" else ("ask" if spec["kind"].endswith("_ask") else "case")
        cards[cid] = dict(rec, kind=kind, live=True, card=getattr(ref, "id", "") or "",
                          channel=getattr(ref, "channel", "") or dm_channel, posted=now, home=home)
        if what == "date":
            cards[cid]["asked_date"] = True  # the date is asked once
        if kind == "case":
            cards[cid]["sig"] = p.get("sig") or surface.block_sig(case, today)
        if fresh.get("at"):
            cards[cid]["news_at"] = fresh["at"]  # this message is on the card now
        sent.update({k: now for k in p.get("keys") or []})
    save(data)
    return posted


def _post_which_cards(surface, now: float) -> int:
    """The "which one was it?" questions (a delivery notice that matched no
    part for sure): one card each, asked once; the card of an answered
    question gives way."""
    questions = surface.part_questions()
    data = _load_case_cards()
    cards = data.setdefault("cards", {})
    if not _one_list():
        _cards_back(cards)
    plan = surface.which_plan(questions, cards)
    if not plan:
        return 0
    dm_channel = _resolve_dm_channel()
    if not dm_channel:
        return 0
    posted = 0
    for p in plan:
        key = p["case"]
        rec = cards.get(key) or {}
        if p["what"] == "retire":
            if rec.get("card"):
                try:
                    _replace_buttons_with_status(rec.get("channel") or dm_channel, rec["card"],
                                                 ":information_source: This is answered now.")
                except Exception as e:
                    log.warning(f"question card {key}: not retired: {e}")
            rec["live"] = False
            cards[key] = rec
            continue
        q = next((x for x in questions if str(x.get("id")) == p["question"]), None)
        if q is None:
            continue
        if _one_list():
            # a Home item of its own (case_surface.home_which), asked once
            _home_push([f"case:{key}"], _strip_slack_markup(surface.which_spec(q)["title"]),
                       refs=[f"which:{q['id']}"])
            cards[key] = {"kind": "which", "live": True, "card": "", "home": True,
                          "channel": dm_channel, "posted": now}
            continue
        try:
            ref = _post_card(dm_channel, _letter_card(surface.which_spec(q)))
        except Exception as e:
            log.warning(f"question card {key}: not posted: {e}")
            continue
        posted += 1
        cards[key] = {"kind": "which", "live": True, "card": getattr(ref, "id", "") or "",
                      "channel": getattr(ref, "channel", "") or dm_channel, "posted": now}
    _save_case_cards(data)
    return posted


def _letter_turn(prompt: str, channel: str, thread: str, user_id: str, case_id: str,
                 said: str) -> str:
    """One EA turn for a case answer, in the card's thread (a new line in
    the DM with none): a line that says what it does, then the turn in a
    side session of that thread. Returns the line's id, "" when it failed."""
    try:
        posted = FRONTEND.post(channel=channel, thread_ts=thread or None,
                               text=f":hourglass_flowing_sand: {said}")
    except Exception as e:
        log.warning(f"case turn status post failed: {e}")
        return ""
    ts = posted.id
    from preprocessor import session_registry as _sessions
    key = _sessions.side_key(thread or ts, f"letter-{case_id}")
    threading.Thread(target=handle_message_async,
                     args=(channel, thread or ts, ts, prompt, user_id, True),
                     kwargs={"session_key": key}, daemon=True).start()
    return ts


def _home_kind(surface, cases: list, case_id: str, answer: str, part: str, words: str,
               question_kind: str) -> dict:
    """Home's choice on a case item, as a press on its card runs it:
    {"ok", "said", "channel"?, "id"?} (the line that opens its turn, when
    it has one). The case's cards follow at once."""
    case = surface.find(cases, case_id)
    if case is None or (part and not any(str(d.get("id")) == part for d in surface.open_parts(case))):
        return {"ok": False, "said": "It changed since you opened it. Nothing was done."}
    joins = answer in ("join_same", "join_other")
    q = next(iter(surface.questions(case, "join")), None) if joins else \
        next(iter(surface.questions(case, question_kind)), None) if question_kind else \
        surface.decision_question(case)
    got = surface.answer(case, answer, dest=part, text=words,
                         question=str((q or {}).get("id") or "")
                         if joins or answer in ("yes", "yes_ask", "yes_date", "no") else "")
    out = {"ok": bool(got.get("ok")), "said": str(got.get("said") or "")}
    dm = _resolve_dm_channel()
    if got.get("turn") and dm and OWNER_USER_ID and _one_list():
        # One list: the turn runs in the case's one conversation (Ask on its
        # item opens it), and Home keeps the owner where he pressed.
        kept = surface.level(case, _case_rows()) in ("local", "facts")
        channel, thread = _item_conversation(f"case:{case_id}", case_rows=surface.ledger_ids(case),
                                             room=not kept)
        ts = _letter_turn(str(got["turn"]), channel, thread, OWNER_USER_ID, case_id, out["said"])
        if ts and not thread:
            _keep_item_conversation(f"case:{case_id}", channel, ts)
        if not ts:
            out.update(ok=False, said="It did not start. Try again in a minute.")
    elif got.get("turn") and dm and OWNER_USER_ID:
        ts = _letter_turn(str(got["turn"]), dm, "", OWNER_USER_ID, case_id, out["said"])
        out.update({"channel": dm, "id": ts} if ts else {"ok": False,
                                                          "said": "It did not start. Try again in a minute."})
    try:
        _post_letter_cards(force=True)
    except Exception as e:
        log.warning(f"case cards after a Home choice: {e}")
    return out


def _home_letter(case_id: str, answer: str, dest: str = "", words: str = "") -> dict:
    """Home's choice on a letter item (letter_surface.answer)."""
    from preprocessor import letter_surface as _ls
    return _home_kind(_ls, _ls.load_cases(), case_id, answer, dest, words, "write")


def _home_case(case_id: str, answer: str, part: str = "", words: str = "") -> dict:
    """Home's choice on a case item of any other kind (case_surface.answer)."""
    from preprocessor import case_surface as _cs
    return _home_kind(_cs, _cs.load_cases(kinds=_cs.other_kinds()), case_id, answer, part, words, "")


# The answers that carry the case's one date: a picked day (the press's
# text) or the day the button names in its value (`by`).
CASE_DATED = ("yes", "yes_ask", "yes_date", "date")
CASE_PICK_A_DATE = "Pick a date with the date button. Nothing was changed."


def _press_value(ev: "_chat.ActionEvent") -> dict:
    """The press's value: the event's, or the card registry's for the
    action when the frontend sent none (a Slack date picker carries no
    value)."""
    if isinstance(ev.value, dict) and ev.value:
        return ev.value
    try:
        row = _CARDS.by_ref(ev.card.channel, ev.card.id) or {}
        got = ((row.get("actions") or {}).get(ev.action_id) or {}).get("value")
        return got if isinstance(got, dict) else {}
    except Exception:
        return {}


def _case_card_failed(surface, case: dict, channel: str, card_id: str, said: str, load, save) -> bool:
    """A press that did nothing: its own card is drawn again in place, the
    bot's words on it (ConfirmationCard.failed), open for the next press.
    Never a status line and the same block posted again. False when the
    card is not one the record knows (the caller says it in a status
    line)."""
    data = load()
    cid = str(case.get("id") or "")
    rec = (data.get("cards") or {}).get(cid) or {}
    if rec.get("card") != card_id or rec.get("kind") not in ("ask", "date", "case"):
        return False
    today = surface.today_local()
    lv = (_letter_levels if surface.__name__.endswith("letter_surface") else _case_levels)([case]).get(cid, "local")
    build = {"ask": surface.decision_spec, "date": surface.date_spec, "case": surface.case_spec}[rec["kind"]]
    try:
        card = _letter_card(build(case, today, lv))
        card.failed = _chat.card_text.short(said, 200)
        ref = _card_ref(channel, card_id)
        FRONTEND.update_card(ref, card)
        if not FRONTEND.supports("registers_cards"):
            _CARDS.add(ref, card, code=None)
    except Exception as e:
        log.warning(f"case card {cid}: not drawn again after a failed press: {e}")
        return False
    rec["live"] = True
    save(data)
    return True


def _press_case(ev: "_chat.ActionEvent", surface, cases: list, choice: str, gone: str,
                load, save) -> None:
    """A press on a case card: the case must still be open, and a delivery
    must name one of its open parts. The answer is the surface's; its
    turn, when it has one, runs in the card's thread. A press that did
    something gives way to a status line, and the next tick posts the
    case's block only when what it shows changed (case_surface.block_sig).
    A press that did nothing (a date answer with no day in it, a refusal,
    a fault) draws its own card again in place with the bot's words on
    it: never a status line and the same block posted again."""
    channel, card_id = ev.card.channel, ev.card.id
    v = _press_value(ev)
    part = str(v.get("dest") or v.get("part") or ev.selected or "")
    case = surface.find(cases, str(v.get("case") or "")) or next(
        (c for c in cases if any(str(d.get("id")) == part for d in surface.open_parts(c))), None)
    if case is None or (part and not any(str(d.get("id")) == part for d in surface.open_parts(case))):
        _replace_buttons_with_status(channel, card_id, gone)
        return
    words = _chat.action_text(getattr(ev, "text", ""))
    thread = getattr(ev.card, "thread_key", "") or card_id
    if choice in CASE_DATED:
        words = words or str(v.get("by") or "")
        if (words or choice in ("yes_date",) or ev.action_id.endswith("_date_pick")) \
                and surface.picked_day(words, surface.today_local()) is None:
            if _case_card_failed(surface, case, channel, card_id, CASE_PICK_A_DATE, load, save):
                return
            try:
                FRONTEND.post(channel=channel, thread_ts=thread, text=f":calendar: {CASE_PICK_A_DATE}")
            except Exception as e:
                log.warning(f"case date line not posted: {e}")
            return
    _replace_buttons_with_status(channel, card_id, ":hourglass_flowing_sand: Working on it...")

    def run() -> None:
        try:
            got = surface.answer(case, choice, dest=part, text=words, question=str(v.get("question") or ""))
        except Exception as e:
            log.warning(f"case answer {choice} on {case.get('id')}: {e}")
            got = {"ok": False, "said": f"Nothing was done. Ask me in Ask {_brand.assistant()}."}
        said = _chat.card_text.short(str(got.get("said") or ""), 200) or "Done."
        if got.get("turn") and not _letter_turn(str(got["turn"]), channel, thread, ev.user_id,
                                                str(case.get("id")), said):
            said = f"It did not start. Ask me in Ask {_brand.assistant()}."
        if not got.get("ok") and _case_card_failed(surface, case, channel, card_id, said, load, save):
            return
        icon = ":white_check_mark:" if got.get("ok") else ":warning:"
        _replace_buttons_with_status(channel, card_id, f"{icon} {_chat.card_text.inert(said, 0)}")
        data = load()
        cid = str(case.get("id") or "")
        for key, rec in (data.get("cards") or {}).items():
            if rec.get("card") == card_id:
                rec["live"] = False
            if key == cid and got.get("ok") and choice in CASE_DATED:
                rec.pop("do_by", None)  # his own date: no line that it moved
        save(data)
        try:
            _post_letter_cards(force=True)
        except Exception as e:
            log.warning(f"case cards after an answer: {e}")
    threading.Thread(target=run, daemon=True).start()


@app.action(re.compile(r"^letter_(?:yes|yes_ask|yes_date|no|draft|submitted|all|date|date_pick|decline|"
                       r"join_same|join_other)$"))
def handle_letter(ev: "_chat.ActionEvent"):
    """A press on a letter card (letter_surface.answer)."""
    if not _verify_button_user(ev):
        return
    from preprocessor import letter_surface as _ls
    _press_case(ev, _ls, _ls.load_cases(), _ls.ACTION_CHOICE.get(ev.action_id, ""), LETTER_CARD_GONE,
                _load_letter_cards, _save_letter_cards)


@app.action("case_which")
def handle_case_which(ev: "_chat.ActionEvent"):
    """A pick on a "which one was it?" card: the store records the part
    named as delivered, or nothing for None of these."""
    if not _verify_button_user(ev):
        return
    from preprocessor import case_surface as _cs
    channel, card_id = ev.card.channel, ev.card.id
    v = ev.value if isinstance(ev.value, dict) else {}
    qid = str(v.get("question") or "")
    pick = v.get("pick") if v.get("pick") is not None else ev.selected
    q = next((x for x in _cs.part_questions() if str(x.get("id")) == qid), None) if qid else None
    if q is None:
        _replace_buttons_with_status(channel, card_id, CASE_CARD_GONE)
        return
    got = _cs.answer_which(q, pick)
    icon = ":white_check_mark:" if got.get("ok") else ":warning:"
    _replace_buttons_with_status(channel, card_id, f"{icon} {_chat.card_text.inert(str(got.get('said') or ''), 0)}")
    data = _load_case_cards()
    rec = (data.get("cards") or {}).get(f"q:{qid}")
    if rec:
        rec["live"] = False
        _save_case_cards(data)


@app.action(re.compile(r"^case_(?:yes|yes_ask|yes_date|no|draft|delivered|all|date|date_pick|decline|"
                       r"join_same|join_other)$"))
def handle_case(ev: "_chat.ActionEvent"):
    """A press on a card of a review, a form, a report or any other kind
    of work case (case_surface.answer)."""
    if not _verify_button_user(ev):
        return
    from preprocessor import case_surface as _cs
    _press_case(ev, _cs, _cs.load_cases(kinds=_cs.other_kinds()), _cs.action_choice(ev.action_id),
                CASE_CARD_GONE, _load_case_cards, _save_case_cards)
