"""The AI sign-in card (preprocessor/hosted_signin.py; docs/security-model.md,
"AI sign-in from the chat"): `connect Codex` or `connect Claude` posts it,
the owner's tap on its Sign in button starts the sign-in, and the card shows
the link while it works. Codex gives a code with it, to type on the page
behind the link. For Claude that page gives the code, and the owner pastes it
on the card in the web app, the one place that passes it on
(hosted_signin.LiveSettings): it is never asked for as a chat message, and
nothing here sees it.

`connect Codex` comes from the owner's message, a tap in Settings or on the
status light, and the card alone also follows a reply that failed because
the sign-in ended. None of them starts anything. A tap on the card does,
through a one-time token minted at the tap (graph_actions.py
request-confirm, as the Send button's is). The sign-in runs as this
process's child, the owner; the link and Codex's code stay in memory
(hosted_signin.Live), on the card for as long as they work, and nowhere
else.
"""
import json
import logging
import sys
import threading
from pathlib import Path
from preprocessor import chat as _chat
from preprocessor.chatbot import app
from preprocessor.chatbot.turns import _active_lock, _active_threads
from preprocessor.chatbot.cards import _card_ref
from preprocessor.chatbot.send import _card_value, _reject_if_stale_confirmation, _verify_button_user
from preprocessor.chatbot.send_cards import _deliver_confirmation
from preprocessor.chatbot.drafts import _replace_buttons_with_status

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py once it has made the last of them, before any
# code of this module runs (chatbot.bind): the bot's own objects, never
# replaced after that.
BOUND = ("FRONTEND", "_CARDS", "_swap_reaction")
FRONTEND = None
_CARDS = None
_swap_reaction = None

_MODEL_SIGNIN_SCRIPTS = Path(__file__).resolve().parents[1]
MODEL_SIGNIN_FAILED = ":x: The sign-in failed on this computer. Try again in a minute."
MODEL_SIGNIN_BUSY = "Another sign-in runs now. Finish it or cancel it, then tap Sign in here again."
# Which sign-in a code is for, where one card has two.
MODEL_SIGNIN_FOR = {"assistant": ": the one that answers you", "owner": ": the one that sorts your mail"}
# The card this process posted last for each provider: {provider: (nonce,
# channel, thread)}, so a second failed reply in one conversation posts no
# second card.
_MODEL_SIGNIN_LAST: dict = {}
_MODEL_SIGNIN_STARTED = [False]
_MODEL_SIGNIN_LOCK = threading.Lock()


def _model_signin_mod():
    """preprocessor/hosted_signin.py, or None when it cannot load (then the
    command goes on as text)."""
    try:
        from preprocessor import hosted_signin
        return hosted_signin
    except Exception as e:
        log.warning(f"AI sign-in unavailable: {e}")
        return None


def _mint_model_signin_token(nonce: str) -> str:
    """The tap's one-time token, bound to the card's nonce (graph_actions.py
    request-confirm). Only this click path mints one: the model's lanes
    cannot run request-confirm (mail_mediation.GATED,
    scripts/disallowed-tools.txt)."""
    import subprocess as sp
    p = sp.run([sys.executable, str(_MODEL_SIGNIN_SCRIPTS / "graph_actions.py"), "request-confirm",
                "--action", "hosted_sign_in", f"--message-id={nonce}",
                "--description", "The owner tapped Sign in on the AI sign-in card"],
               capture_output=True, text=True, timeout=30, cwd=str(_MODEL_SIGNIN_SCRIPTS.parent))
    return json.loads(p.stdout)["token"]


def _model_signin_card(nonce: str, title: str, lines: list, *, thread_ts: str, ea_channel: str,
                       start: bool = False, live: str = "", passing: list | None = None,
                       failed: str = "") -> "_chat.ConfirmationCard":
    """The card at one step: with `start` it waits for the tap; without, the
    sign-in runs and Cancel ends it."""
    value = {"nonce": nonce, "thread_ts": thread_ts, "ea_channel": ea_channel}
    actions = [_chat.CardAction("model_signin_start", "Sign in", value, "primary", "sign in")] if start else []
    actions.append(_chat.CardAction("model_signin_cancel", "Cancel", value, "danger", "cancel"))
    return _chat.ConfirmationCard(
        kind="signin", title=f":lock: *{title}*", lines=lines, actions=actions,
        block_id=f"model_signin_{nonce}", fallback_text=title, thread_ts=thread_ts,
        ea_channel=ea_channel, no_default=True, live=live, passing=passing or [], failed=failed)


def _model_signin_app() -> bool:
    """The web app is here, alone or beside Slack: the one place where a
    card takes a pasted code."""
    return any(isinstance(getattr(fe, "settings_pages", None), dict)
               for fe in (FRONTEND, getattr(FRONTEND, "shadow", None)))


def _draw_model_signin(channel: str, msg_id: str, card: "_chat.ConfirmationCard") -> None:
    """The card at its new step, in place of the one before."""
    ref = _card_ref(channel, msg_id)
    FRONTEND.update_card(ref, card)
    if not FRONTEND.supports("registers_cards"):
        try:
            _CARDS.add(ref, card, code=None)
        except Exception as e:
            log.warning(f"card registry write failed: {e}")


def _post_model_signin_card(key: str, channel: str, thread_ts: str | None) -> bool:
    """The :lock: card for a sign-in to `key`, where :lock: cards go
    (_deliver_confirmation), or the line that says what to do instead. True
    when the card went out."""
    hs = _model_signin_mod()
    if hs.PROVIDERS[key].paste and not _model_signin_app():
        plan = {"status": "error", "text": f":information_source: {hs.at_the_computer(key)}"}
    else:
        plan = hs.plan(key)
    if plan.get("status") != "ok":
        FRONTEND.post(channel=channel, thread_ts=thread_ts or None,
                      text=plan.get("text") or MODEL_SIGNIN_FAILED)
        return False
    nonce = hs.new_card(key, plan["accounts"], plan["title"], plan["lines"])
    card = _model_signin_card(nonce, plan["title"], plan["lines"], thread_ts=thread_ts or "",
                              ea_channel=channel, start=True)
    where, _ts = _deliver_confirmation(channel, thread_ts, card, "The sign-in card", "signin")
    if where:
        _MODEL_SIGNIN_LAST[key] = (nonce, channel, thread_ts or "")
    log.info(f"AI sign-in: {key} card posted" if where else "AI sign-in: no place for the card")
    return bool(where)


def _handle_model_signin(channel: str, thread_ts: str, msg_ts: str, user_msg: str) -> bool:
    """`connect Codex` or `connect Claude` posts the sign-in card, with no
    model call. True when the message was that."""
    hs = _model_signin_mod()
    key = hs.parse_command(user_msg) if hs is not None else ""
    if not key:
        return False
    try:
        ok = _post_model_signin_card(key, channel, thread_ts)
        _swap_reaction(channel, msg_ts, "eyes", "white_check_mark" if ok else "x")
    except Exception as e:
        log.error(f"AI sign-in failed: {type(e).__name__}")
        FRONTEND.post(channel=channel, thread_ts=thread_ts, text=MODEL_SIGNIN_FAILED)
        _swap_reaction(channel, msg_ts, "eyes", "x")
    finally:
        with _active_lock:
            _active_threads.discard(msg_ts)
    return True


def _offer_model_signin(channel: str, thread_ts: str, key: str, error: str) -> bool:
    """After a reply that failed because `key`'s sign-in ended: the card
    under it, unless this conversation has one that still waits, or a
    sign-in runs. The bot's own code reads the run's error; nothing a model
    wrote gets here. True when a card went out."""
    hs = _model_signin_mod()
    try:
        from preprocessor import hosted_failure as _failure
        if hs is None or key not in hs.PROVIDERS or _failure.kind(error) != _failure.SIGN_IN:
            return False
        nonce, at, thread = _MODEL_SIGNIN_LAST.get(key) or ("", "", "")
        if hs.LIVE.running() or not hs.available(key)[0] or hs.PROVIDERS[key].paste and not _model_signin_app() \
                or ((at, thread) == (channel, thread_ts or "") and hs.card_live(nonce)):
            return False
        return _post_model_signin_card(key, channel, thread_ts)
    except Exception as e:
        log.warning(f"AI sign-in: no card after the failed reply ({type(e).__name__})")
        return False


@app.action("model_signin_start")
def on_model_signin_start(ev: "_chat.ActionEvent"):
    """The owner's tap on Sign in: the one way an AI sign-in starts. Refused
    for anyone but the owner, for a reaction or a typed code (a tap only),
    for a stale card, and for a card tapped already."""
    if not _verify_button_user(ev):
        log.warning(f"AI sign-in: a tap by {ev.user_id} was refused: not the owner")
        return
    if ev.source != "button":
        log.info(f"AI sign-in: a {ev.source} on the card starts nothing; only a tap does")
        return
    if _reject_if_stale_confirmation(ev, "sign-in"):
        return
    _settle_cut_off_signins()
    hs = _model_signin_mod()
    value, card = _card_value(ev), ev.card
    nonce = str(value.get("nonce") or "")
    key = hs.card_provider(nonce) if hs is not None else ""
    got = hs.claim_card(nonce, card.channel, card.id) if key else "unknown"
    if got == "used":
        log.info("AI sign-in: a second tap on one card; nothing more started")
        return
    if got != "ok":
        again = f"Say `{hs.words(key)}` for a new one." if key else "Ask for a new one in Settings, under Models."
        _replace_buttons_with_status(card.channel, card.id, {
            "cancelled": f":no_entry_sign: This card was cancelled. {again}",
            "expired": f":hourglass: This card is too old. {again}",
        }.get(got, f":x: I have no record of this card, so no sign-in started. {again}"))
        return
    where = {"thread_ts": str(value.get("thread_ts") or ""), "ea_channel": str(value.get("ea_channel") or "")}
    if not hs.LIVE.take(key, nonce, card.channel, card.id):
        hs.release_card(nonce)
        title, lines = hs.card_words(nonce)
        _draw_model_signin(card.channel, card.id, _model_signin_card(
            nonce, title or f"Sign in to {hs.PROVIDERS[key].name}", lines, start=True,
            failed=MODEL_SIGNIN_BUSY, **where))
        return
    threading.Thread(target=_run_model_signin, args=(key, nonce, card.channel, card.id, where),
                     daemon=True).start()


def _run_model_signin(key: str, nonce: str, card_channel: str, card_id: str, where: dict) -> None:
    """The tapped card's sign-in, from its token to the line that takes the
    card's place. The log gets the step, never the code."""
    hs = _model_signin_mod()
    p = hs.PROVIDERS[key]
    title = hs.card_words(nonce)[0] or f"Sign in to {p.name}"
    accounts = hs.card_accounts(nonce)
    asks, gives = ("Claude Code", "link") if p.paste else (p.company, "code")

    def draw(lines, **kw):
        _draw_model_signin(card_channel, card_id, _model_signin_card(nonce, title, lines, **kw, **where))

    def on_code(line):
        n, of = int(line.get("n") or 1), int(line.get("of") or 1)
        # Which of the two it is, so an owner with two accounts gives each its own.
        which = MODEL_SIGNIN_FOR.get(accounts[n - 1] if n <= len(accounts) else "", "")
        if line.get("again"):
            return      # the app, where the code was pasted, asks for all of it
        step = "Open the link, sign in and " + ("copy the code." if p.paste else "type the code.")
        draw([f"Sign-in {n} of {of}{which}." if of > 1 else step],
             live="signin", passing=[str(line["link"]), _model_signin_app_step() if p.paste
                                     else f"Your code: `{line['code']}`", _model_signin_care(p)])
        log.info(f"AI sign-in: {key} {gives} {n} of {of} is on the card")

    landed: list = []

    def on_saved(line):
        landed.append(line)
        if int(line.get("n") or 1) < int(line.get("of") or 1):
            draw([f"The first sign-in worked. Asking {asks} for the second {gives}..."])

    out: dict = {}
    try:
        draw([f"Asking {asks} for your link{'' if p.paste else ' and code'}..."])
        out = hs.LIVE.run(_mint_model_signin_token(nonce), on_code, on_saved)
    except Exception as e:
        log.error(f"AI sign-in: {type(e).__name__}")
    finally:
        hs.LIVE.give_up(nonce)
        hs.end_card(nonce)
        _replace_buttons_with_status(card_channel, card_id, out.get("text") or MODEL_SIGNIN_FAILED)
    log.info(f"AI sign-in: {key} {out.get('status') or 'gave no answer'}")
    # A login that is in place, or that may be: Settings looks again.
    if landed or out.get("why") in ("sent", "old token stays", "not taken"):
        _model_signin_landed(hs)


def _model_signin_app_step() -> str:
    """Where the code goes, for a card outside the web app."""
    from preprocessor import brand
    return (f"The page gives you a code. Paste it on this same card in the {brand.product()} app in your browser. "
            "Never send it as a message.")


def _model_signin_care(p) -> str:
    """The line under a sign-in: what the code gives away, and to whom."""
    if p.paste:
        return (f"The link opens {p.company}'s own page. Sign in there only because you tapped Sign in here. "
                "Never paste a code that someone sent you.")
    return (f"Type it only on {p.company}'s own page, and only because you tapped Sign in here. "
            f"Never type a code that someone sent you. {p.help}")


def _model_signin_landed(hs) -> None:
    """A login is in place: Settings' answer is forgotten and the status
    light looks again. Its change reaches the app, which reads an open
    Settings page again."""
    hs.SIGN_IN_PAGE.forget()
    for fe in (FRONTEND, getattr(FRONTEND, "shadow", None)):
        light = getattr(fe, "light", None)
        if light is not None:
            try:
                light.tick()
            except Exception as e:
                log.warning(f"AI sign-in: the status light did not look again: {type(e).__name__}")


@app.action("model_signin_cancel")
def on_model_signin_cancel(ev: "_chat.ActionEvent"):
    """Cancel: a sign-in that runs ends, and its card says how it ended when
    its program is gone; a card that still waits goes."""
    if not _verify_button_user(ev):
        return
    hs = _model_signin_mod()
    nonce = str(_card_value(ev).get("nonce") or "")
    if hs is None or hs.LIVE.cancel(nonce):
        return
    if hs.drop_card(nonce) == "ok":
        name = hs.PROVIDERS[hs.card_provider(nonce)].name
        _replace_buttons_with_status(ev.card.channel, ev.card.id,
                                     f":no_entry_sign: No sign-in started. {name} stays as it was.")


def _settle_cut_off_signins() -> None:
    """Once, at the bot's start and before the first tap: a sign-in that the
    last stop of the bot cut off leaves its card, and its folder is
    removed (hosted_signin.cut_off_cards)."""
    with _MODEL_SIGNIN_LOCK:
        if _MODEL_SIGNIN_STARTED[0]:
            return
        _MODEL_SIGNIN_STARTED[0] = True
        hs = _model_signin_mod()
        if hs is None:
            return
        for card in hs.cut_off_cards():
            _replace_buttons_with_status(card["channel"], card["id"], hs.cut_off_text(card["provider"], card["sent"]))
