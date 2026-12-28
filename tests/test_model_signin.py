#!/usr/bin/env python3
"""The AI sign-in in the bot (preprocessor/chatbot/model_signin.py): from
the owner's words to a finished login.

The bot's own handlers run against a scratch install and a made-up codex
(fake_codex_signin.py) or Claude Code (fake_claude_signin.py). The tests hold: words, Settings, the status light
and a failed reply post a card and start nothing; only the owner's own tap
starts a sign-in, once; the link and the code are on the card while they
work and in no stored message, push or log; the card, Settings and the
status light change when the login is in place.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))

import bot_source  # noqa: E402

bot_source.bind_private_state()

import codex_login as cl  # noqa: E402
import fake_claude_signin as fake_claude  # noqa: E402
import fake_codex_signin as fake  # noqa: E402
import graph_actions as ga  # noqa: E402
import status_light as L  # noqa: E402
from plain_words import JARGON  # noqa: E402
from claude_signin_world import place as claude_place  # noqa: E402,F401
from test_hosted_signin import A, O, H, place  # noqa: E402,F401
from test_web_frontend import call, make, owner  # noqa: E402

from preprocessor import chat as _chat  # noqa: E402
from preprocessor import hosted_failure as F  # noqa: E402
from preprocessor.chatbot import model_signin as M  # noqa: E402
from preprocessor.chatbot import cards, room_scope, send  # noqa: E402

SIGNED_OUT = ("unexpected status 401 Unauthorized: Your access token could not be refreshed because your refresh "
              "token was revoked. Please log out and sign in again.")
OWNER = "U-OWNER"


class _Front:
    bot_user_id = "U-BOT"

    def __init__(self):
        self.posts, self.cards, self.lit, self.light = [], [], 0, self

    def tick(self):
        self.lit += 1

    def post(self, channel=None, thread_ts=None, text="", **kw):
        self.posts.append(text)

    def message_posted_at(self, ref):
        return None

    def supports(self, what):
        return False

    def update_card(self, ref, card):
        self.cards.append(card)


class _Registry:
    at = None

    def posted_at(self, ref):
        return self.at

    def add(self, ref, card, code=None):
        pass


@pytest.fixture
def bot(place, monkeypatch):  # noqa: F811 - the fixture's own name
    yield from _bot(place, monkeypatch)


@pytest.fixture
def claude(claude_place, monkeypatch):  # noqa: F811
    """The same handlers in front of a made-up Claude Code, with the web app
    as the front end: the one place that takes a pasted code."""
    for b in _bot(claude_place, monkeypatch):
        b.front.settings_pages = {}
        yield b


def _bot(place, monkeypatch):  # noqa: F811
    """The bot's sign-in handlers with `place` behind them. Its own copy of
    the live sign-in is H's, so a sign-in runs as the bot's thread runs it,
    in this process."""
    front, registry = _Front(), _Registry()

    class Bot:
        posted, ends, reactions, where = [], [], [], ("C-dm", "card-9")

        def press(self, card=None, action="model_signin_start", user=OWNER, source="button"):
            act = next(a for a in (card or self.posted[-1][2]).actions if a.id == action)
            fn = {"model_signin_start": M.on_model_signin_start, "model_signin_cancel": M.on_model_signin_cancel}
            fn[action](_chat.ActionEvent(action_id=action, user_id=user, value=act.value, source=source,
                                         card=_chat.MessageRef("C-dm", "card-9", "card-9")))

        def say(self, text="connect Codex", thread="t1"):
            return M._handle_model_signin("C-main", thread, "m1", text)

        def code(self):
            """Wait for the card that has a code on it."""
            return _until(lambda: next((c for c in reversed(front.cards) if c.passing), None))

        def end(self, n=1):
            _until(lambda: len(self.ends) >= n and not live.running())
            return self.ends[-1]

    b = Bot()
    b.posted, b.ends, b.reactions = [], [], []
    b.front, b.place, b.registry = front, place, registry
    live = H.Live(_Child)
    monkeypatch.setattr(H, "LIVE", live)
    b.live = live
    monkeypatch.setattr(H, "SIGN_IN_PAGE", H.SignInSettings())
    monkeypatch.setitem(H._ROWS, "claude", lambda: {"ok": True, "words": "Signed in."})
    monkeypatch.setattr(M, "_model_signin_mod", lambda: H)
    monkeypatch.setattr(M, "_MODEL_SIGNIN_STARTED", [False])
    monkeypatch.setattr(M, "_MODEL_SIGNIN_LAST", {})
    monkeypatch.setattr(M, "_mint_model_signin_token",
                        lambda nonce: ga._mint_confirmation(H.TOKEN_ACTION, nonce, "made-up tap"))
    monkeypatch.setattr(M, "_replace_buttons_with_status", lambda ch, ts, text: b.ends.append(text))
    monkeypatch.setattr(M, "_deliver_confirmation",
                        lambda ch, ts, card, what, kind: b.posted.append((ch, ts, card)) or b.where)
    monkeypatch.setattr(M, "_swap_reaction", lambda ch, ts, old, new: b.reactions.append(new))
    for part in (M, send, cards):
        monkeypatch.setattr(part, "FRONTEND", front)
        monkeypatch.setattr(part, "_CARDS", registry)
    monkeypatch.setattr(send, "OWNER_USER_ID", OWNER)
    monkeypatch.setattr(send, "_replace_buttons_with_status", lambda ch, ts, text: b.ends.append(text), raising=False)
    yield b
    if live.running():
        live.cancel(live._now["nonce"])
        _until(lambda: not live.running())


def _until(fn, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        got = fn()
        if got:
            return got
        time.sleep(0.02)
    raise AssertionError("it did not happen in time")


class _Child:
    """hosted_signin's child as a thread of this process, with the pipes
    that the real one has, so the scratch install of `place` holds in it."""

    def __init__(self):
        r_in, w_in = os.pipe()
        r_out, w_out = os.pipe()
        self.stdin, self.stdout = os.fdopen(w_in, "w", buffering=1), os.fdopen(r_out)
        self._in, self._out = r_in, os.fdopen(w_out, "w", buffering=1)
        self._t = threading.Thread(target=self._go, daemon=True)
        self._t.start()

    def _go(self):
        line = b""
        while not line.endswith(b"\n"):
            got = os.read(self._in, 1)
            if not got:
                break
            line += got
        try:
            try:
                out = H.run(json.loads(line), self._in, lambda e: print(json.dumps(e), file=self._out, flush=True))
            except H.Refused as e:
                out = {"status": "ended", "why": e.why, "text": e.text}
            print(json.dumps(out), file=self._out, flush=True)
        finally:
            self._out.close()
            os.close(self._in)

    def wait(self, timeout=None):
        self._t.join(timeout)

    def poll(self):
        return None if self._t.is_alive() else 0

    def kill(self):
        pass


# ── asking for the card starts nothing ───────────────────────────────

def test_connect_codex_posts_a_card_and_starts_nothing(bot):
    assert bot.say()
    [(channel, thread, card)] = bot.posted
    assert (channel, thread, card.kind, card.no_default) == ("C-main", "t1", "signin", True)
    assert card.title == ":lock: *Sign in to Codex again*"
    assert [a.id for a in card.actions] == ["model_signin_start", "model_signin_cancel"]
    assert not card.live and not card.passing
    assert bot.place.runs() == [] and bot.live.running() is None
    assert bot.reactions == ["white_check_mark"]
    assert not bot.say("what does Codex cost?")


def test_the_words_are_a_bot_command_before_any_model():
    for text in ("connect Codex", "sign in to Codex again"):
        assert room_scope._is_bot_command(text), text
    chain = bot_source.block("def _handle_bot_command", "    # \"adopt session <uuid>")
    assert "_handle_model_signin(" in chain


def test_where_the_chat_has_no_sign_in_the_words_give_the_step(bot, monkeypatch):
    monkeypatch.setattr(H, "trusted_program", lambda key: "")
    assert bot.say()
    assert bot.posted == [] and "is done at the computer" in bot.front.posts[-1]
    assert bot.reactions == ["x"]


# ── the owner's tap ──────────────────────────────────────────────────

def test_from_the_tap_to_a_finished_login(bot, caplog):
    caplog.set_level(logging.DEBUG)
    bot.say()
    bot.press()
    card = bot.code()
    assert card.title == ":lock: *Sign in to Codex again*"
    assert card.live == "signin" and card.passing[0] == fake.LINK and fake.CODE in card.passing[1]
    assert "Never type a code that someone sent you" in card.passing[2]
    assert [a.id for a in card.actions] == ["model_signin_cancel"]
    assert H.LiveSettings(bot.live).get()["signin"]["code"] == fake.CODE
    assert bot.place.login(A) == fake.login("pat")           # the old login still stands
    lit = bot.front.lit
    bot.place.approve()
    assert bot.end().startswith(":white_check_mark: Codex is signed in.")
    assert "tap Try again" in bot.ends[-1]
    assert bot.place.login(A) == fake.login("pat", 2)
    assert H.LiveSettings(bot.live).get() == {"signin": None}
    _until(lambda: bot.front.lit > lit)                      # the light looked again
    words = caplog.text + bot.place.kept() + "".join(bot.ends) + "".join(bot.front.posts)
    for secret in (fake.CODE, "made-up-refresh", "made-up-access", "pat@example.test"):
        assert secret not in words
    n = len(bot.place.runs())
    bot.press()                                              # a tap on the card that is done
    assert len(bot.place.runs()) == n and len(bot.ends) == 1


def test_a_second_tap_starts_no_second_sign_in(bot):
    bot.say()
    bot.press()
    bot.press()
    bot.code()
    bot.press()
    assert len(bot.place.runs()) == 1 and bot.ends == []
    assert bot.live.running()


def test_another_card_waits_while_a_sign_in_runs(bot):
    bot.say()
    first = bot.posted[-1][2]
    bot.press(first)
    bot.code()
    bot.say(thread="t2")
    second = bot.posted[-1][2]
    bot.press(second)
    again = bot.front.cards[-1]
    assert again.failed == M.MODEL_SIGNIN_BUSY
    assert (again.title, again.lines) == (second.title, second.lines) and second.lines    # it still says what it is for
    assert len(bot.place.runs()) == 1
    bot.press(first, action="model_signin_cancel")
    assert "cancelled" in bot.end()
    bot.press(second)                                        # the second card still works
    _until(lambda: len(bot.place.runs()) == 2)


@pytest.mark.parametrize("how", [{"user": "U-SOMEONE-ELSE"}, {"user": "U-BOT"}, {"source": "reaction"},
                                 {"source": "code"}, {"source": "text"}])
def test_only_the_owners_own_tap_starts_it(bot, how):
    bot.say()
    bot.press(**how)
    assert bot.place.runs() == [] and bot.live.running() is None
    assert H.card_live(bot.posted[-1][2].actions[0].value["nonce"])


def test_a_stale_an_expired_and_an_unknown_card_start_nothing(bot):
    bot.say()
    bot.registry.at = time.time() - 49 * 3600
    bot.press()
    assert bot.place.runs() == []
    bot.registry.at = None
    card = bot.posted[-1][2]
    H._cards_update(lambda cards, now: [row.update(at=now - H.CARD_TTL_S - 60) for row in cards.values()])
    bot.press(card)
    assert "too old" in bot.ends[-1]
    card.actions[0].value["nonce"] = "made-up-nonce-that-no-card-has"
    bot.press(card)
    assert "no record of this card" in bot.ends[-1] and bot.place.runs() == []


def test_cancel_before_the_tap_and_while_it_runs(bot):
    bot.say()
    first = bot.posted[-1][2]
    bot.press(first, action="model_signin_cancel")
    assert "stays as it was" in bot.ends[-1]
    bot.press(first)
    assert "cancelled" in bot.ends[-1] and bot.place.runs() == []
    bot.say()
    bot.press()
    bot.code()
    bot.press(action="model_signin_cancel", user="U-SOMEONE-ELSE")
    assert bot.live.running()
    bot.press(action="model_signin_cancel")
    assert bot.end(3) == ":no_entry_sign: The sign-in was cancelled."
    assert bot.place.login(A) == fake.login("pat")


def test_no_token_no_sign_in(bot, monkeypatch):
    def refuse(_nonce):
        raise RuntimeError("made-up")
    monkeypatch.setattr(M, "_mint_model_signin_token", refuse)
    bot.say()
    bot.press()
    assert bot.end() == M.MODEL_SIGNIN_FAILED
    assert bot.place.runs() == [] and bot.live.running() is None


def test_two_ended_sign_ins_show_two_codes_on_one_card(bot):
    bot.place.said[O] = cl.REFUSED
    bot.place.how(codes=[fake.CODE, "WXYZ-67890"])
    bot.say()
    assert "Two Codex sign-ins ended" in bot.posted[-1][2].lines[0]
    bot.press()
    assert bot.code().lines == ["Sign-in 1 of 2: the one that answers you."]
    bot.place.approve(1)
    second = _until(lambda: next((c for c in bot.front.cards if any("WXYZ-67890" in p for p in c.passing)), None))
    assert second.lines == ["Sign-in 2 of 2: the one that sorts your mail."] and fake.CODE not in "".join(second.passing)
    bot.place.approve(2)
    assert bot.end().startswith(":white_check_mark:")
    assert bot.place.login(A) == fake.login("pat", 2) and bot.place.login(O) == fake.login("pat", 3)


def test_the_first_of_two_that_worked_is_in_settings_and_the_light_at_once(bot):
    bot.place.said[O] = cl.REFUSED
    bot.place.how(codes=[fake.CODE, "not-a-code"])
    bot.say()
    before = H.SIGN_IN_PAGE.get()["models"]
    bot.press()
    bot.code()
    lit = bot.front.lit
    bot.place.said[A] = cl.SIGNED_IN
    bot.place.approve(1)
    assert "The first of the two sign-ins worked" in bot.end()
    _until(lambda: bot.front.lit > lit)
    assert H.SIGN_IN_PAGE.get()["models"] != before


def test_a_restart_settles_the_card_that_it_cut_off(bot, monkeypatch):
    bot.say()
    nonce = bot.posted[-1][2].actions[0].value["nonce"]
    assert H.claim_card(nonce, "C-dm", "card-9") == "ok"
    left = H._new_folder()
    M._settle_cut_off_signins()
    assert "restarted" in bot.ends[-1] and not left.exists()
    M._settle_cut_off_signins()                              # once
    assert len(bot.ends) == 1
    bot.press()
    assert bot.place.runs() == []


# ── a reply that failed ──────────────────────────────────────────────

def test_a_reply_that_failed_on_the_sign_in_gets_one_card(bot):
    assert M._offer_model_signin("C-main", "t1", "codex", SIGNED_OUT)
    assert not M._offer_model_signin("C-main", "t1", "codex", SIGNED_OUT)     # it waits already
    assert len(bot.posted) == 1 and bot.place.runs() == []
    assert M._offer_model_signin("C-main", "t2", "codex", SIGNED_OUT)         # another conversation
    bot.press()
    bot.code()
    assert not M._offer_model_signin("C-main", "t3", "codex", SIGNED_OUT)     # one runs now


@pytest.mark.parametrize("key,error", [("antigravity", SIGNED_OUT), ("codex", "rate limit reached"), ("codex", "")])
def test_other_failures_get_no_card(bot, key, error):
    assert not M._offer_model_signin("C-main", "t1", key, error)
    assert bot.posted == []


def test_a_failed_reply_names_the_words_that_work(monkeypatch):
    assert F.CHAT_SIGN_IN == {p.name: H.words(k) for k, p in H.PROVIDERS.items()}
    assert "Say `connect Codex`" in F.todo(SIGNED_OUT, "Codex")
    src = bot_source.text()
    assert "if st.failed_ref and hosted_failed:" in src
    assert "elif st.failed_ref and claude_lost:" in src
    from preprocessor.chatbot import claude_run
    monkeypatch.setattr(claude_run, "_model_signin_app", lambda: True)
    monkeypatch.setattr(sys, "platform", "linux")        # a Mac has no card
    said = claude_run._login_lost_message()
    assert "Say `connect Claude`" in said and "with the card below, then tap Try again." in F.with_card(said)


def test_on_a_mac_a_failed_reply_sends_claude_to_the_computer(monkeypatch):
    """Claude has no card there. Codex has one."""
    monkeypatch.setattr(sys, "platform", "darwin")
    assert F.todo(SIGNED_OUT, "Claude") == "Sign in to Claude again on the computer that runs it, then ask again."
    assert F.fell_back(SIGNED_OUT, "Claude", "Codex").endswith(" Sign in to Claude again on the computer that runs it.")
    assert "Say `connect Codex`" in F.todo(SIGNED_OUT, "Codex") and "`connect Codex`" in F.fell_back(SIGNED_OUT, "Codex")


def test_a_failed_reply_with_the_card_under_it_points_to_the_card(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    for name in ("Codex", "Claude"):
        said = F.with_card(F.ended(SIGNED_OUT, name))
        assert said.endswith("Sign in again with the card below, then tap Try again.") and "connect" not in said
        assert not JARGON.search(said)
    for other in (F.ended("rate limit reached", "Codex"), F.ended(SIGNED_OUT, "Antigravity")):
        assert F.with_card(other) == other
    # only when the card went out, and on the line's own note
    assert ('if _offer_model_signin(channel, thread_ts, hosted_harness, str(hosted_turn_rec["harness_error"])):\n'
            "            _retry_button(channel, thread_ts, msg_ts, posted_ref, _hosted_failure.with_card(chunks[-1]))"
            ) in bot_source.text()


def test_the_bot_serves_both_pages_and_settles_a_cut_off_sign_in_at_its_start():
    src = bot_source.text()
    assert '_web.settings_pages["signin"] = _hosted_signin.SIGN_IN_PAGE' in src
    assert '_web.settings_pages["signin-live"] = _hosted_signin.LiveSettings()' in src
    router = (REPO / "preprocessor" / "chatbot" / "router.py").read_text()
    assert "\n                _settle_cut_off_signins()\n" in router


# ── Claude: the page gives the code, and the app passes it on ────────

PATH = "/api/settings/signin-live"
APP_MAY = {"X-Tacitus-Relay": "1", "X-Tacitus-Relay-Cards": "allow"}


def _answer(code=fake_claude.CODE, **over):
    """What the app sends for the card and the question on the screen."""
    now = H.LIVE.shown()
    return {"channel": now["channel"], "id": now["id"], "ask": now["ask"], "code": code, **over}


def test_claude_from_the_tap_to_a_finished_login(claude, tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    claude.say("connect Claude")
    assert claude.posted[-1][2].title == ":lock: *Sign in to Claude Code*" and claude.place.notes() == []
    fe = make(tmp_path)
    fe.settings_pages["signin-live"] = H.LiveSettings(claude.live)
    fe.start()
    try:
        claude.press()
        card = claude.code()
        assert card.live == "signin" and card.passing[0] == fake_claude.LINK
        assert "Paste it on this same card" in card.passing[1] and "Never send it as a message" in card.passing[1]
        assert "Anthropic's own page" in card.passing[2]
        assert [a.id for a in card.actions] == ["model_signin_cancel"]
        n = len(claude.front.cards)
        assert owner(fe, "POST", PATH, _answer("half-a-code"))[0] == 200
        _until(lambda: H.LIVE.shown().get("again"))                  # the app reads this, and asks for all of it
        assert len(claude.front.cards) == n
        assert owner(fe, "POST", PATH, _answer())[0] == 200
        assert claude.end().startswith(":white_check_mark: Claude is signed in.")
        assert claude.place.login()["n"] == 2 and H.LiveSettings(claude.live).get() == {"signin": None}
    finally:
        fe.stop()
    words = (caplog.text + "".join(claude.ends) + "".join(claude.front.posts) + repr(claude.front.cards)
             + repr(claude.posted))
    assert "pat@example.test" not in words
    for part in (*fake_claude.CODE.split("#"), "half-a-code"):
        assert part not in words + claude.place.everything()


def test_the_code_is_taken_only_from_a_request_that_may_press_the_card(claude, tmp_path):
    fe = make(tmp_path)
    fe.settings_pages["signin-live"] = H.LiveSettings(claude.live)
    fe.start()
    try:
        claude.say("connect Claude")
        claude.press()
        claude.code()
        body = _answer()
        assert call(fe, "POST", PATH, body)[0] == 401
        for headers in ({"X-Tacitus-Relay": "1"}, {"Sec-Fetch-Site": "cross-site"},
                        {"Origin": "https://evil.example.test"}):
            assert owner(fe, "POST", PATH, body, headers)[0] == 403
        for other in ({"id": "card-8"}, {"channel": "C-main"}, {"ask": "another"}, {"ask": ""}):
            status, _h, raw = owner(fe, "POST", PATH, {**body, **other})
            assert status == 400 and fake_claude.CODE.encode() not in raw
        assert H.LIVE.shown()["ask"] == body["ask"]                  # none of them reached Claude Code
        status, _h, raw = owner(fe, "POST", PATH, body, APP_MAY)     # the owner's phone, through the relay
        assert status == 200 and fake_claude.CODE.encode() not in raw
        assert owner(fe, "POST", PATH, body)[0] == 400               # once
        claude.end()
        assert owner(fe, "POST", PATH, body)[0] == 400               # and not after the end
    finally:
        fe.stop()


def test_without_the_web_app_the_words_give_the_step_and_ask_for_no_code(claude):
    del claude.front.settings_pages
    assert claude.say("connect Claude")
    assert claude.posted == [] and "is done at the computer" in claude.front.posts[-1]
    assert not M._offer_model_signin("C-main", "t1", "claude", SIGNED_OUT)
    (claude.place.homes[O] / ".claude" / "login.json").unlink()      # the one that sorts the mail
    assert claude.say("connect Claude") and "`claude auth login`" in claude.front.posts[-1]
    claude.front.shadow = type("Web", (), {"settings_pages": {}, "light": None})()   # Slack with the web app beside it
    assert M._offer_model_signin("C-main", "t1", "claude", SIGNED_OUT)


def test_two_claude_sign_ins_are_told_apart_on_one_card(claude):
    for account in (A, O):
        (claude.place.homes[account] / ".claude" / "login.json").unlink()
    claude.say("connect Claude")
    claude.press()
    assert claude.code().lines == ["Sign-in 1 of 2: the one that answers you."]
    H.LiveSettings(claude.live).save(_answer())
    second = _until(lambda: next((c for c in claude.front.cards if c.lines[0].startswith("Sign-in 2 of 2")), None))
    assert second.lines == ["Sign-in 2 of 2: the one that sorts your mail."]
    assert any("Asking Claude Code for the second link" in c.lines[0] for c in claude.front.cards)
    _until(lambda: H.LIVE.shown().get("ask"))
    H.LiveSettings(claude.live).save(_answer())
    assert claude.end().startswith(":white_check_mark:")
    assert claude.place.login(A) and claude.place.login(O)


def test_cancel_ends_claudes_sign_in(claude):
    claude.say("connect Claude")
    claude.press()
    claude.code()
    claude.press(action="model_signin_cancel")
    assert claude.end() == ":no_entry_sign: The sign-in was cancelled."
    assert claude.place.login()["n"] == 1


def test_a_turn_that_met_a_lost_claude_login_is_known_by_the_run_alone():
    """A reply that quotes the line is no lost login: the model wrote it."""
    src = bot_source.text()
    assert 'login_lost=bool(_hit) and not usage.get("output_tokens")' in src


# ── what a front end keeps ───────────────────────────────────────────

def _coded(ea_channel="dm"):
    return M._model_signin_card("made-up-nonce-0123", "Sign in to Codex", ["Open the link."], thread_ts="",
                                ea_channel=ea_channel, live="signin", passing=[fake.LINK, f"Your code: `{fake.CODE}`"])


def test_the_web_chat_stores_and_pushes_no_link_and_no_code(tmp_path):
    fe = make(tmp_path)
    fe.start()
    try:
        ref = fe.post_card("dm", _coded())
        fe.update_card(ref, _coded())
        stored = json.dumps(fe.store.message(ref.channel, ref.id)).encode()
        assert b'"live"' in stored and b"Sign in to Codex" in stored
        kept = stored + b"".join(p.read_bytes() for p in tmp_path.rglob("*") if p.is_file())
        assert fake.CODE.encode() not in kept and fake.LINK.encode() not in kept
    finally:
        fe.stop()


def test_slack_shows_them_on_the_card_and_never_in_the_notice():
    from preprocessor.chat import slack_frontend as sf
    card = _coded()
    blocks = json.dumps(sf._render_plain(card))
    assert fake.CODE in blocks and fake.LINK in blocks
    assert fake.CODE not in card.fallback_text


# ── the web app's routes ─────────────────────────────────────────────

def test_the_code_is_for_the_owners_login_alone(bot, tmp_path):
    fe = make(tmp_path)
    fe.settings_pages["signin"] = H.SIGN_IN_PAGE
    fe.settings_pages["signin-live"] = H.LiveSettings(bot.live)
    fe.start()
    try:
        bot.say()
        bot.press()
        bot.code()
        path = "/api/settings/signin-live"
        for route in (path, "/api/settings/signin"):
            assert call(fe, "GET", route)[0] == 401
            assert call(fe, "POST", route, {"start": True})[0] == 401
            assert owner(fe, "POST", route, {}, {"Sec-Fetch-Site": "cross-site"})[0] == 403
            assert owner(fe, "POST", route, {}, {"Origin": "https://evil.example.test"})[0] == 403
            assert owner(fe, "POST", route, {"start": True})[0] == 400      # it starts nothing
        assert call(fe, "GET", path, headers={"Origin": "https://evil.example.test"})[0] == 401
        assert owner(fe, "GET", path, headers={"X-Tacitus-Relay": "1"})[0] == 403
        status, headers, raw = owner(fe, "GET", path)
        assert status == 200 and json.loads(raw)["signin"]["code"] == fake.CODE
        assert "no-store" in str(headers).lower()
        status, _h, raw = owner(fe, "GET", "/api/settings/signin")
        assert status == 200 and fake.CODE.encode() not in raw
        assert len(bot.place.runs()) == 1
    finally:
        fe.stop()


# ── the status light ─────────────────────────────────────────────────

NOW = time.time()


def _light(place, tmp_path, checked, failed=("ea_bot_codex_login",)):  # noqa: F811
    ctx = L.Ctx(now=NOW, private=place.private, logs=tmp_path / "logs", sentinel_dir=tmp_path / "sentinel",
                boundary_file=tmp_path / "audit" / "state.json", ea=tmp_path / "ea", live=tmp_path / "live")
    ctx.sentinel_dir.mkdir(exist_ok=True)
    path = ctx.sentinel_dir / "results.json"
    path.write_text(json.dumps({
        "version": 1, "checked": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(checked)),
        "results": [{"check": c, "ok": False, "detail": "made-up"} for c in failed], "since": {}, "cleared": []}))
    path.chmod(0o600)
    return ctx


def test_the_light_offers_the_card_and_clears_when_the_login_is_in_place(bot, tmp_path):
    ctx = _light(bot.place, tmp_path, time.time() - 60)
    [c] = L.src_sentinel(ctx)
    assert c.action == {"label": "Sign in again", "say": "connect Codex"} and H.parse_command(c.action["say"])
    for words in (c.title, c.line, c.todo, c.action["label"]):
        assert not JARGON.search(words) and "—" not in words, words
    bot.say()
    bot.press()
    bot.code()
    bot.place.approve()
    bot.end()
    assert L.src_sentinel(ctx) == []
    ctx = _light(bot.place, tmp_path, time.time() + 60)      # a later check that still finds it gone
    assert len(L.src_sentinel(ctx)) == 1
    ctx = _light(bot.place, tmp_path, time.time() - 60, ("owner_codex_login",))
    assert len(L.src_sentinel(ctx)) == 1                      # the owner's own is another login


def test_the_light_offers_the_card_for_claude_and_clears(claude, tmp_path):
    ctx = _light(claude.place, tmp_path, time.time() - 60, ("ea_bot_login",))
    [c] = L.src_sentinel(ctx)
    assert c.action == {"label": "Sign in again", "say": "connect Claude"} and "to Claude again" in c.todo
    claude.say(c.action["say"])
    claude.press()
    claude.code()
    H.LiveSettings(claude.live).save(_answer())
    claude.end()
    assert L.src_sentinel(ctx) == []


def test_the_light_offers_the_card_for_the_claude_that_sorts_the_mail(claude, tmp_path, monkeypatch):
    import claude_login
    at = time.time() - 60
    claude_login.note_owner("Not logged in. Please run /login")
    [c] = L.src_sentinel(_light(claude.place, tmp_path, at, ("owner_claude_login",)))
    assert c.action == {"label": "Sign in again", "say": "connect Claude"}
    claude.say(c.action["say"])
    claude.press()
    claude.code()
    H.LiveSettings(claude.live).save(_answer())
    claude.end()
    assert L.src_sentinel(_light(claude.place, tmp_path, at, ("owner_claude_login",))) == []
    assert len(L.src_sentinel(_light(claude.place, tmp_path, at, ("ea_bot_login",)))) == 1, "the other account's"
    monkeypatch.setattr(claude_login, "owner_used", lambda: False)      # the bot's container in Docker
    [c] = L.src_sentinel(_light(claude.place, tmp_path, time.time() + 60, ("owner_claude_login",)))
    assert c.action is None and c.todo == L.SENTINEL_WORDS["owner_claude_login"][3]


def test_where_the_chat_has_no_sign_in_the_light_keeps_the_computers_step(place, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(H, "trusted_program", lambda key: "")
    [c] = L.src_sentinel(_light(place, tmp_path, time.time() - 60))
    assert c.action is None and c.todo == L.SENTINEL_WORDS["ea_bot_codex_login"][3]
