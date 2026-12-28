"""A card in the conversation that asked for it (docs/webchat.md, Home,
"Where you answer": in the conversation).

On the web chat with that setting a Send, Schedule, Create, Reschedule,
Delete, Publish or plugin card a turn in a thread produces is posted in
that thread, under the reply, and its state changes on the same message:
no pointer, no outcome line echoed in the thread, no second card for a
revision. A card from no conversation, or from the DM, keeps the DM. The
button press is the same press: the bot mints the one-time token at the
tap, bound to the fingerprint of what the card shows, and the send verb
consumes it once, wherever the card is drawn. Action requests and Home
list the card as a link to it in its thread.

The bot is hyphenated and heavy, so its functions are exec'd from its
source into a namespace over a real web chat store, as
tests/test_web_sched.py does."""
from __future__ import annotations

import ast
import dataclasses
import json
import re
import sys
import threading
import time
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "preprocessor"))
import bot_source  # noqa: E402  (the bot's source, its parts included)
BOT_SRC = bot_source.text()

LOGIN = "owner@example.test"
DRAFT = "AAMkDraftExample1="
CONV = "AAQkConvExample1"


_TREE = ast.parse(BOT_SRC)


def _fn_body(name: str) -> str:
    """One top-level function's source, without its decorators."""
    node = next(n for n in _TREE.body if isinstance(n, ast.FunctionDef) and n.name == name)
    lines = BOT_SRC.splitlines(keepends=True)
    return "".join(lines[node.lineno - 1:node.end_lineno])


class _Log:
    def __init__(self):
        self.lines = []

    def __getattr__(self, level):
        return lambda msg, *a, **k: self.lines.append((level, str(msg)))


class _NowThread:
    """threading.Thread for the bot's press handlers: runs at start()."""

    def __init__(self, target=None, args=(), kwargs=None, daemon=None, **kw):
        self.target, self.args, self.kwargs = target, args, kwargs or {}

    def start(self):
        self.target(*self.args, **self.kwargs)


def _web(tmp_path, home: dict | None):
    """A started web chat with Home on (so one list is on) and the web
    block's `home` as given: {} is a new install (cards in the conversation)."""
    from preprocessor.chat.web_frontend import WebFrontend
    block = {"port": 0, "tailscale_login": LOGIN, "public_url": "https://host.example.test/chat"}
    if home is not None:
        block["home"] = home
    fe = WebFrontend.from_config(block, store_path=tmp_path / "webchat" / "webchat.sqlite",
                                 webui_dir=tmp_path / "webui", trusted_config=True)
    fe.poll_s = fe.pair_delay_s = 0.02
    fe.start()
    fe.home = types.SimpleNamespace(settings={}, tick=lambda: None)
    return fe


BOT_FNS = (
    "_cards_in_thread", "_card_home", "_owner_card_channel", "_post_dm_breadcrumb",
    "_deliver_confirmation", "_post_card", "_card_ref", "_post_send_confirmation",
    "_load_draft_confirms", "_save_draft_confirms", "_note_draft_confirmation",
    "_set_draft_fingerprint", "_mark_draft_confirmation", "_claim_draft_for_send",
    "_draft_confirmation_state", "_retire_confirmation_message", "_replace_buttons_with_status",
    "_quietly", "_post_result", "_clicked_card", "_card_value", "_verify_button_user",
    "_reject_if_stale_confirmation", "handle_approve_send", "handle_cancel_send", "_execute_send",
    "_recard_changed_draft", "_recard_in_place", "_refresh_send_confirmation",
    "_reconfirm_updated_drafts", "_journal_update_times", "_card_says", "_press_refused", "_press_unclear", "_move_draft_row", "_wait_for_delete", "_tell_lost_press",
)


class _Mail:
    """The draft as Outlook holds it, and the CLI calls the bot makes: a
    request-confirm mints a real one-time token (graph_actions), and a
    send-draft consumes it and sends only when it is bound to the draft's
    fingerprint now, as send_draft checks."""

    def __init__(self, tmp: Path):
        import graph_actions as ga
        self.ga = ga
        self.saved = (ga.PENDING_CONFIRMS_FILE, ga.PENDING_CONFIRMS_LOCK)
        ga.PENDING_CONFIRMS_FILE = tmp / "pending-confirmations.json"
        ga.PENDING_CONFIRMS_LOCK = tmp / "pending-confirmations.lock"
        self.body = "Tuesday at ten works. See you then."
        self.calls: list[list] = []
        self.minted: list[str] = []
        self.sent: list[dict] = []

    def restore(self):
        self.ga.PENDING_CONFIRMS_FILE, self.ga.PENDING_CONFIRMS_LOCK = self.saved

    @property
    def fp(self) -> str:
        return "sha256:" + str(abs(hash(self.body)))

    def draft(self, *a, **k) -> dict:
        return {"to": "pat@example.org", "subject": "Re: Tuesday", "body": self.body,
                "fingerprint": self.fp, "conversation_id": CONV}

    def run(self, cmd, **kw):
        self.calls.append(cmd)
        verb = cmd[2]
        args = dict(a.split("=", 1) for a in cmd if a.startswith("--") and "=" in a)
        if verb == "preflight-check":
            out = {"ok": True, "errors": [], "warnings": []}
        elif verb == "request-confirm":
            draft = cmd[cmd.index("--message-id") + 1]
            token = self.ga._create_confirmation("send", draft, "test", fingerprint=args["--fingerprint"])
            self.minted.append(token)
            out = {"token": token}
        elif verb == "send-draft":
            entry = self.ga._validate_and_consume_token(args["--confirm-token"], "send", DRAFT)
            if entry and entry.get("fingerprint") == self.fp:
                self.sent.append(dict(entry))
                out = {"status": "sent"}
            else:
                out = {"status": "error", "error": "no token"}
        else:
            raise AssertionError(cmd)
        return types.SimpleNamespace(stdout=json.dumps(out), stderr="", returncode=0)


@pytest.fixture
def bot(tmp_path):
    """(namespace, frontend, mail) for one placement: `bot.make(home)`."""
    from preprocessor import atomic_io, chat as _chat
    made = []

    def make(home: dict | str | None = None):
        if home == "before":
            # a store made before the choice: its default is the DM
            from preprocessor.chat.web_frontend import CARDS_DEFAULT_KEY, WebStore
            old = WebStore(tmp_path / f"w{len(made)}" / "webchat" / "webchat.sqlite")
            with old._lock:
                old._conn.execute("DELETE FROM meta WHERE key=?", (CARDS_DEFAULT_KEY,))
                old._conn.commit()
            old.close()
            home = {}
        fe = _web(tmp_path / f"w{len(made)}", {} if home is None else home)
        mail = _Mail(tmp_path / f"w{len(made)}")
        made.append((fe, mail))
        private = tmp_path / f"w{len(made)}" / "private"
        private.mkdir(parents=True, exist_ok=True)
        log, posts = _Log(), []

        def card(channel, thread_ts, draft_id, system="outlook", acct="", **kw):
            d = mail.draft()
            value = {"draft_id": draft_id, "thread_ts": thread_ts, "ea_channel": channel,
                     "conversation_id": CONV, "email_system": "outlook"}
            return _chat.ConfirmationCard(
                kind="send", title=":lock: Send this email?",
                fields=[_chat.CardField("To", d["to"]), _chat.CardField("Subject", d["subject"])],
                body=d["body"], content_fingerprint=d["fingerprint"],
                actions=[_chat.CardAction("approve_send", "Send", value, "primary", "send"),
                         _chat.CardAction("cancel_send", "Cancel", value, "danger", "cancel")],
                fallback_text=":lock: Send this email?", thread_ts=thread_ts, ea_channel=channel), None

        ns = {"json": json, "re": re, "time": time, "datetime": datetime, "timezone": timezone,
              "timedelta": timedelta, "dataclasses": dataclasses, "log": log, "FRONTEND": fe,
              "_chat": _chat, "_atomic": atomic_io, "_PS": fe.prompt_strings(),
              "CHANNEL_ID": fe.main_channel, "OWNER_USER_ID": fe.owner_id,
              "MAX_CONFIRM_AGE_HOURS": 48, "_DRAFT_CONFIRMS": private / "draft-confirmations.json",
              "_draft_confirm_lock": threading.Lock(), "_DRAFT_CONFIRM_RETENTION_S": 7 * 86400,
              "_CARDS": _chat.CardRegistry(private / "chat-cards.json"),
              "CARD_IN_CONVERSATION": "its conversation",
              "_CHANGED_DRAFT_NOTE": ":pencil2: changed, a new card shows it",
              "_CHANGED_IN_PLACE_NOTE": "This draft changed after the card was posted.",
              "threading": types.SimpleNamespace(Thread=_NowThread, Lock=threading.Lock),
              "_resolve_dm_channel": lambda: fe.dm_channel(fe.owner_id),
              "_note_run_post": lambda kind: None, "_one_list": lambda: True,
              "_build_send_confirmation": card, "_card_summary": lambda c: {},
              "_owner_draft_rows": lambda did: [], "_reply_draft_carded": lambda *a: None,
              "_hold_drafted": lambda *a, **k: None, "_fetch_draft_body": mail.draft,
              "_send_card": lambda *a, **k: card("", "", DRAFT)[0], "_draft_sendable": lambda c: True,
              "_close_ledger_for_draft": lambda *a, **k: None, "_with_closed": lambda s, c: s,
              "_note_draft_sent": lambda *a, **k: None, "_file_admissions_after_send": lambda *a: None,
              "_hold_offered_times": lambda *a, **k: None, "_offer_invite": lambda *a, **k: None,
              "_send_error_is_missing": lambda e: False,
              "_plain_error": lambda e, *a: str(e), "_mail_client_name": lambda s: "Outlook",
              "_draft_events": types.SimpleNamespace(system_of=lambda ev, did: ("outlook", "")),
              "_post_ownerless_refusal": lambda ev: None, "SCRIPT_DIR": ROOT, "posts": posts}
        for name in BOT_FNS:
            exec(compile(_fn_body(name), f"ea-chat-bot.py[{name}]", "exec"), ns)
        exec(bot_source.defs("_SEND_UNSURE", "_SEND_UNSURE"), ns)
        # the handlers the bot registers with @app.action, on this front end
        fe.registry.action("approve_send")(ns["handle_approve_send"])
        fe.registry.action("cancel_send")(ns["handle_cancel_send"])
        return ns, fe, mail

    yield types.SimpleNamespace(make=make)
    for fe, mail in made:
        mail.restore()
        fe.stop()


def _ask(fe, channel="main", text="Draft a yes to Pat for Tuesday."):
    """The owner's message and the turn's reply in a new conversation: the
    thread key."""
    row = fe.store.add_message(channel, mid=None, thread_key=None, author="owner", kind="message",
                               text=text)
    fe.post(channel, "Drafted the yes to Pat.", thread_ts=row["thread_key"])
    return row["thread_key"]


def _thread(fe, channel, key):
    return fe.store.thread(channel, key)


def _press(ns, fe, channel, card_id, action="approve_send"):
    """The owner's tap, as the web front end hands it to the core
    (web_action): the value the store keeps with the card."""
    ev = fe.web_action(channel, card_id, action)
    assert ev is not None
    ev()


# ── where the card goes ───────────────────────────────────────────────

def test_a_draft_asked_for_in_a_conversation_gets_its_card_there(bot):
    ns, fe, _mail = bot.make()
    assert fe.one_list and fe.cards_in_thread
    key = _ask(fe)
    where = ns["_post_send_confirmation"]("main", key, DRAFT)
    assert where[0] == "main"
    rows = _thread(fe, "main", key)
    # the owner's words, the reply, the card under it: no pointer line, nothing in the DM
    assert [r["kind"] for r in rows] == ["message", "message", "card"]
    assert rows[-1]["id"] == where[1] and "your list on Home" not in " ".join(r["text"] for r in rows)
    assert not [m for m in fe.store.requests("dm")["waiting"] if not m.get("elsewhere")]
    # the registry names the card where it is
    entry = ns["_load_draft_confirms"]()[DRAFT]
    assert (entry["channel"], entry["message_ts"], entry["ea_channel"], entry["thread_ts"]) == \
        ("main", where[1], "main", key)


@pytest.mark.parametrize("channel", ["sched", "room"])
def test_scheduling_and_a_project_room_are_conversations_too(bot, channel):
    ns, fe, _mail = bot.make()
    if channel == "room":
        channel = fe.create_private_room("ea-example-project").id
    key = _ask(fe, channel)
    card = ns["_build_send_confirmation"](channel, key, DRAFT)[0]
    got = ns["_deliver_confirmation"](channel, key, dataclasses.replace(card, kind="event"),
                                      "The Create card", "event")
    assert got[0] == channel
    assert [r["kind"] for r in _thread(fe, channel, key)] == ["message", "message", "card"]


def test_a_card_from_no_conversation_or_from_the_dm_keeps_the_dm(bot):
    ns, fe, _mail = bot.make()
    card = ns["_build_send_confirmation"]("main", "", DRAFT)[0]
    # a cron run's draft: no thread
    assert ns["_card_home"]("main", "", "x") == ("dm", None)
    # the DM's own threads (a reply turn's), an unknown thread, an archived room
    dm_card = fe.post_card("dm", card)
    assert ns["_card_home"]("dm", dm_card.thread_key, "x") == ("dm", None)
    assert ns["_card_home"]("main", "t99999", "x") == ("dm", None)
    room = fe.create_private_room("ea-old-project").id
    key = _ask(fe, room)
    fe.archive(room)
    assert ns["_card_home"](room, key, "x") == ("dm", None)
    # a card that goes to the DM leaves the pointer in its conversation, as before
    key = _ask(fe)
    ns["FRONTEND"] = types.SimpleNamespace(**{k: getattr(fe, k) for k in (
        "is_dm", "channel_info", "thread_replies", "dm_channel", "post", "post_card",
        "permalink", "supports")}, cards_in_thread=False)
    got = ns["_deliver_confirmation"]("main", key, card, "The Send button for this draft", "send")
    assert got[0] == "dm"
    said = [r["text"] for r in _thread(fe, "main", key)][-1]
    assert "is in your list on Home" in said and "#/dm/" in said


@pytest.mark.parametrize("home", [{"cards": "dm"}, {"one_list": False, "cards": "dm"}, {"one_list": False}, "before"])
def test_an_install_from_before_or_with_a_stored_choice_keeps_its_cards_gathered(bot, home):
    """On Home (`cards` "dm"), the old In Action requests (`"one_list":
    false`) and a store from before the choice (no `cards` stored: the
    owner's install keeps On Home): the card goes to the DM, an item on
    Home, as before, and its pointer in the conversation says so."""
    ns, fe, _mail = bot.make(home)
    assert fe.one_list and not fe.cards_in_thread
    key = _ask(fe)
    where = ns["_post_send_confirmation"]("main", key, DRAFT)
    assert where[0] == "dm"
    said = _thread(fe, "main", key)[-1]["text"]
    assert "is in your list on Home" in said and "Action requests" not in said


# ── the press: the same token, the same gate ──────────────────────────

@pytest.mark.parametrize("home", [{}, {"cards": "dm"}])
def test_a_tap_mints_and_consumes_its_token_as_a_dm_card_does(bot, home):
    ns, fe, mail = bot.make(home)
    key = _ask(fe)
    channel, card_id = ns["_post_send_confirmation"]("main", key, DRAFT)
    with patch("subprocess.run", side_effect=mail.run):
        _press(ns, fe, channel, card_id)
    verbs = [c[2] for c in mail.calls]
    assert verbs == ["preflight-check", "request-confirm", "send-draft"]
    confirm = mail.calls[1]
    assert f"--fingerprint={mail.fp}" in confirm and DRAFT in confirm
    assert mail.sent and mail.sent[0]["fingerprint"] == mail.fp
    # the token is spent: a second use of it sends nothing
    assert mail.ga._validate_and_consume_token(mail.minted[0], "send", DRAFT) is None
    # the card itself says so, in place
    card = fe.store.message(channel, card_id)
    assert card["kind"] == "status" and "Sent." in card["text"]
    assert ns["_draft_confirmation_state"](DRAFT) == "consumed"
    if channel == "main":
        # no echo of the outcome in the conversation: the card shows it
        assert [r["kind"] for r in _thread(fe, "main", key)] == ["message", "message", "status"]
    else:
        assert "Sent." in _thread(fe, "main", key)[-1]["text"]


def test_a_tap_on_a_finished_draft_says_sent_only_when_it_was(bot):
    """A deleted draft and one that waits in the send queue are finished too."""
    for sent in (False, True):
        ns, fe, mail = bot.make()
        channel, card_id = ns["_post_send_confirmation"]("main", _ask(fe), DRAFT)
        ns["_mark_draft_confirmation"](DRAFT, "consumed", sent=sent)
        with patch("subprocess.run", side_effect=mail.run):
            _press(ns, fe, channel, card_id)
        text = json.dumps(fe.store.message(channel, card_id), default=str)
        assert ("Already sent" in text) is sent and not mail.sent, text


def test_a_second_tap_and_a_changed_draft_send_nothing(bot):
    ns, fe, mail = bot.make()
    key = _ask(fe)
    channel, card_id = ns["_post_send_confirmation"]("main", key, DRAFT)
    mail.body = "Wednesday at ten works."  # changed after the card, with no journal record
    with patch("subprocess.run", side_effect=mail.run):
        _press(ns, fe, channel, card_id)
    assert not mail.sent and [c[2] for c in mail.calls] == []
    # the same card, drawn again with what the draft says now, live, its new fingerprint
    card = fe.store.message(channel, card_id)
    assert card["kind"] == "card" and card["card"]["body"] == mail.body and card["card"]["failed"]
    assert ns["_load_draft_confirms"]()[DRAFT]["fingerprint"] == mail.fp
    assert [r["kind"] for r in _thread(fe, "main", key)] == ["message", "message", "card"]
    # a tap now sends exactly that
    with patch("subprocess.run", side_effect=mail.run):
        _press(ns, fe, channel, card_id)
    assert mail.sent and mail.sent[0]["fingerprint"] == mail.fp
    # a tap on the settled card is refused by the store
    with pytest.raises(Exception):
        fe.web_action(channel, card_id, "approve_send")


def test_a_send_cut_off_by_a_restart_gets_its_words(bot):
    """The bot stops while the send runs. The card says "Sending..." and the
    record stays claimed, so the check can find the press and say that its
    result is not known, on the card and in the conversation."""
    ns, fe, mail = bot.make()
    key = _ask(fe)
    channel, card_id = ns["_post_send_confirmation"]("main", key, DRAFT)

    def cut_off(cmd, **kw):
        if cmd[2] == "send-draft":
            raise SystemExit
        return mail.run(cmd, **kw)
    with patch("subprocess.run", side_effect=cut_off), pytest.raises(SystemExit):
        _press(ns, fe, channel, card_id)
    row = ns["_load_draft_confirms"]()[DRAFT]
    assert row["status"] == "sending" and "ending" in fe.store.message(channel, card_id)["text"]
    ns["_tell_lost_press"](DRAFT, row, time.time())
    after = ns["_load_draft_confirms"]()[DRAFT]
    assert (after["status"], after["unsure"], after["unsure_at"]) == ("retired", True, row["status_at"])
    said = [r["text"] for r in _thread(fe, "main", key)]
    assert any("may have gone out" in t for t in said) and not any("ending..." in t for t in said)


def test_cancel_and_a_revision_change_the_same_card(bot):
    ns, fe, mail = bot.make()
    key = _ask(fe)
    channel, card_id = ns["_post_send_confirmation"]("main", key, DRAFT)
    # a revision the journal records: the same message shows the new body
    mail.body = "Tuesday at ten works. I will bring the slides."
    ns["_reconfirm_updated_drafts"]("main", key, [DRAFT], "test", events=[])
    card = fe.store.message(channel, card_id)
    assert card["kind"] == "card" and card["card"]["body"] == mail.body
    assert ns["_load_draft_confirms"]()[DRAFT]["fingerprint"] == mail.fp
    assert [r["kind"] for r in _thread(fe, "main", key)] == ["message", "message", "card"]
    # Cancel: the card says it, and the question what to do instead follows it
    _press(ns, fe, channel, card_id, "cancel_send")
    rows = _thread(fe, "main", key)
    assert rows[2]["kind"] == "status" and "cancelled" in rows[2]["text"]
    assert [r["kind"] for r in rows] == ["message", "message", "status", "message"]


def test_a_revision_asked_in_another_conversation_points_there(bot):
    ns, fe, mail = bot.make()
    key = _ask(fe)
    channel, card_id = ns["_post_send_confirmation"]("main", key, DRAFT)
    other = _ask(fe, text="Make the Pat reply shorter.")
    mail.body = "Tuesday works."
    ns["_reconfirm_updated_drafts"]("main", other, [DRAFT], "test", events=[])
    said = _thread(fe, "main", other)[-1]["text"]
    assert "is in its conversation" in said and f"#/main/{key}/{card_id}" in said
    from preprocessor.chat import thread_state as ts
    assert ts.pointer_targets(said) == [("main", card_id)]
    # the conversation that asked for it got nothing more
    assert len(_thread(fe, "main", key)) == 3


# ── what waits on the owner ───────────────────────────────────────────

def test_action_requests_and_home_link_to_the_card_in_its_conversation(bot):
    ns, fe, mail = bot.make()
    key = _ask(fe)
    channel, card_id = ns["_post_send_confirmation"]("main", key, DRAFT)
    got = fe.requests()
    item = next(j for j in got["waiting"] if j["id"] == card_id)
    assert item["elsewhere"] is True and item["place"]["channel"] == "main"
    assert item["action"] == "Send email" and item["thread_key"] == key
    assert fe.store.channel("dm")["waiting"] == 1
    from preprocessor import home_screen as H
    assert H._request_href(item, "dm") == f"#/main/{key}/{card_id}"
    # the card's own conversation waits on the tap alone: Needs you leaves it to the request
    from preprocessor.chat import thread_state as ts
    state = ts.decide(fe.store.thread("main", key), channel=fe.store.channel("main"))
    assert state and state[0] == "needs_you" and ts.waits_on_tap(*state)
    # no link from the conversation to a card in itself
    assert fe.store.linked_cards("main", key) == []
    # pressed: it leaves the waiting list and the count, and stays as an earlier one
    with patch("subprocess.run", side_effect=mail.run):
        _press(ns, fe, channel, card_id)
    got = fe.requests()
    assert not [j for j in got["waiting"] if j["id"] == card_id]
    assert [j for j in got["done"] if j["id"] == card_id][0]["elsewhere"] is True
    assert fe.store.channel("dm")["waiting"] == 0
    state = ts.decide(fe.store.thread("main", key), channel=fe.store.channel("main"))
    assert state and state[0] == "done"


def test_home_opens_a_card_in_its_conversation_by_name():
    from preprocessor import home_items as I
    there = types.SimpleNamespace(item={"href": "#/main/t5/w9", "_there": True})
    here = types.SimpleNamespace(item={"href": "#/dm/t5/w9"})
    src = types.SimpleNamespace(dm="dm")
    assert I._open_choice(there, src)["label"] == "Open it in its conversation"
    assert I._open_choice(here, src)["label"] == "Open the card"
    assert I._open_choice(there, src)["id"] == I._open_choice(here, src)["id"] == "open"


# ── the notification ──────────────────────────────────────────────────

def test_a_card_in_its_conversation_notifies_once_with_its_title_and_opens_there(bot):
    ns, fe, mail = bot.make()
    pushed = []
    fe.notify = lambda title, body="", url="", tag="", **k: pushed.append((title, body, url, tag, k))
    key = _ask(fe)
    channel, card_id = ns["_post_send_confirmation"]("main", key, DRAFT)
    cards = [p for p in pushed if p[4].get("urgency") == "high"]
    assert len(cards) == 1
    title, body, url, tag, _k = cards[0]
    assert body == ":lock: Send this email?" and "pat@" not in body and mail.body not in body
    assert url.endswith(f"/#/main/{key}/{card_id}") and tag == f"main/{key}"
    # a revision in place and the press notify nothing more
    mail.body = "Tuesday works."
    ns["_reconfirm_updated_drafts"]("main", key, [DRAFT], "test", events=[])
    with patch("subprocess.run", side_effect=mail.run):
        _press(ns, fe, channel, card_id)
    assert len([p for p in pushed if p[4].get("urgency") == "high"]) == 1


# ── the source shape: no echo, no pointer, every poster ───────────────

def test_every_poster_takes_its_place_from_one_rule():
    for name in ("_post_send_confirmation", "_post_schedule_send_confirmation", "_deliver_confirmation"):
        src = _fn_body(name)
        assert "_card_home(" in src and "if not card_thread:" in src, name
    # the outcome line goes only to a conversation the card is not in
    assert "if not thread_ts or not channel or channel == confirm_channel:" in _fn_body("_post_result")
    # a publish or a plugin's result is on its card when the card is in the conversation
    for name in ("_run_publish", "_run_plugin_card"):
        assert "here = _cards_in_thread() and result_channel == dm_channel" in _fn_body(name), name
    # Edit asks in the card's own conversation and adds no pointer to itself
    assert "_cards_in_thread() and ev.card.channel == channel" in _fn_body("handle_edit_draft")
