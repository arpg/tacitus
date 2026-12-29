"""The Scheduling channel of the web chat alone (`"frontend": "web"`).

The web chat makes a fixed `sched` channel named "Scheduling" when it runs
alone, so the proactive scheduler works as on Slack: the queue writer
(preprocess.write_proactive_queue) takes a scheduling request found in
mail, the bot's proactive tick opens a conversation for it in Scheduling
on the proactive lane, the owner's reply there takes the scheduling lane,
a later message in the same mail conversation (an acceptance) posts into
that thread, and the Create card a turn there stages lands in the DM with
a pointer in the Scheduling thread. `"sched": false` in the web block
turns the channel off. Shadow mode (a Slack primary, the web chat as its
mirror) keeps the primary's scheduling channel as the sched channel.

The bot is hyphenated and heavy, so its functions are exec'd from its
source into a namespace of stubs, as tests/test_web_rooms.py does."""
from __future__ import annotations

import json
import re
import sys
import threading
import time
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "preprocessor"))
import bot_source  # noqa: E402  (the bot's source, its parts included)
bot_source.bind_private_state()  # a part file_drop imports makes a store's path as it loads
from preprocessor.chatbot.file_drop import filedrop_is_intake  # noqa: E402  (a drop with no conversation)
BOT_SRC = bot_source.text()

LOGIN = "owner@example.test"
CONV = "AAQkAGI2conv-sched-1"


def _fn_body(name: str) -> str:
    start = BOT_SRC.index(f"\ndef {name}(")
    end = BOT_SRC.index("\ndef ", start + 1)
    body = BOT_SRC[start:end]
    # a decorator line of the next function belongs to it, not to this one
    return re.sub(r"\n@app\.[^\n]*\s*$", "\n", body)


class _Log:
    def __init__(self):
        self.lines = []

    def __getattr__(self, level):
        return lambda msg, *a, **k: self.lines.append((level, str(msg)))


class _Thread:
    """threading.Thread for the bot: records the dispatch it would start."""
    started: list = []

    def __init__(self, target=None, args=(), daemon=None, **kw):
        self.target, self.args = target, args

    def start(self):
        _Thread.started.append(self.args)


def _web(tmp_path, **cfg):
    """The web chat as the owner's bot builds it: a trusted chat block and a
    private store; served on a loopback port."""
    from preprocessor.chat.web_frontend import WebFrontend
    block = {"port": 0, "tailscale_login": LOGIN, "public_url": "https://host.example.test/chat"}
    block.update(cfg)
    fe = WebFrontend.from_config(block, store_path=tmp_path / "webchat" / "webchat.sqlite",
                                 webui_dir=tmp_path / "webui", trusted_config=True)
    fe.poll_s = fe.pair_delay_s = 0.02
    return fe


# ── the channel ──

def test_the_web_chat_alone_makes_the_scheduling_channel(tmp_path):
    fe = _web(tmp_path)
    assert fe.sched_channel == "sched"            # before start: the bot reads it at import
    fe.start()
    try:
        row = fe.store.channel("sched")
        assert (row["name"], row["kind"], bool(row["archived"])) == ("Scheduling", "sched", False)
        assert [c["id"] for c in fe.store.channels()] == ["dm", "main", "sched"]
        assert fe.channel_info("sched").name == "Scheduling"
        assert not fe.is_dm("sched")
    finally:
        fe.stop()


def test_sched_false_leaves_it_out_and_archives_the_one_made_before(tmp_path):
    off = _web(tmp_path / "a", sched=False)
    assert off.sched_channel == ""
    off.start()
    try:
        assert off.store.channel("sched") is None
        assert {c["id"] for c in off.store.channels()} == {"main", "dm"}
    finally:
        off.stop()
    # on, then off: the row stays with its threads, archived; on again, back
    on = _web(tmp_path / "b")
    on.start()
    ref = on.post("sched", "a request")
    on.stop()
    off = _web(tmp_path / "b", sched="off")
    off.start()
    try:
        assert off.sched_channel == "" and off.store.channel("sched")["archived"]
        assert off.store.message("sched", ref.id) is not None
    finally:
        off.stop()
    again = _web(tmp_path / "b", sched=True)
    again.start()
    try:
        assert again.sched_channel == "sched" and not again.store.channel("sched")["archived"]
    finally:
        again.stop()


def test_the_switch_reads_alike_in_the_config_and_the_frontend(monkeypatch):
    import ea_config
    from preprocessor.chat import web_frontend as wf
    from preprocessor.preprocess import sched_channel_configured
    for val, on in ((None, True), (True, True), ("yes", True), (False, False),
                    ("false", False), ("Off", False), ("no", False), ("0", False), (0, False)):
        web = {} if val is None else {"sched": val}
        block = {"frontend": "web", "web": web}
        assert wf.sched_enabled(web) is on, val
        assert ea_config.web_sched_on(block) is on, val
        assert sched_channel_configured(block) is on, val
    # the defaults: a web-only install gets it
    chat = ea_config.chat_from_block({"frontend": "web"})
    assert chat["web"]["sched"] is True and sched_channel_configured(chat)
    # Slack with the web chat as its shadow: the Slack scheduling channel decides, as before
    for sched_id, on in (("", False), ("C0SCHED01", True)):
        monkeypatch.setenv("EA_SCHED_CHANNEL_ID", sched_id)
        block = ea_config.chat_from_block({"frontend": "slack", "shadow": "web"})
        assert sched_channel_configured(block) is on
        assert not ea_config.web_sched_on(block)


def test_shadow_mode_keeps_the_primary_scheduling_channel(tmp_path):
    from preprocessor.chat.memory_frontend import MemoryFrontend
    from preprocessor.chat.shadow_frontend import ShadowFrontend
    primary = MemoryFrontend()
    primary.sched_channel = "C0SCHED01"
    web = _web(tmp_path)
    fe = ShadowFrontend(primary, web)
    assert fe.sched_channel == "C0SCHED01" and web.sched_channel == ""
    fe.start()
    try:
        assert web.refused is None
        assert web.store.channel("C0SCHED01")["kind"] == "sched"
        assert web.store.channel("sched") is None
        assert [c["id"] for c in web.store.channels() if c["kind"] == "sched"] == ["C0SCHED01"]
    finally:
        fe.stop()


# ── the proactive path ──

BOT_FNS = (
    "_sched_seen", "_sched_mark_seen", "_sched_save_seen", "_untrusted_field",
    "_sched_owner_word", "_sched_word_note", "_booked_look", "_proactive_scheduling_prompt", "_proactive_followup_prompt", "_sched_private", "_scheduling_proactive_tick",
    "_turn_lane", "_core_room_names", "_core_channel", "_owner_dm_channels",
    "_owner_destination", "_thread_channel", "_web_thread_channel", "_delivery_channel",
    "_staged_route", "_owner_card_channel", "_cards_in_thread", "_card_home", "_post_dm_breadcrumb",
    "_deliver_confirmation",
    "on_message",
)


@pytest.fixture
def bot(tmp_path, monkeypatch):
    """(namespace, frontend, queue path) with the bot's scheduling functions
    exec'd against a started web chat alone."""
    monkeypatch.setitem(sys.modules, "quiet_hours",
                        types.SimpleNamespace(in_quiet_hours=lambda: False))
    fe = _web(tmp_path)
    fe.start()
    queue = tmp_path / "state" / "scheduling-proactive-queue.json"
    queue.parent.mkdir()
    seen = tmp_path / "private" / "scheduling-proactive-seen.json"
    seen.parent.mkdir(mode=0o700)
    _Thread.started = []
    posted_cards: list = []

    def post_card(ch, card, thread_ts=None):
        ref = fe.post_card(ch, card, thread_ts=thread_ts)
        posted_cards.append(ref)
        return ref

    ns = {"_signin_addresses": __import__("signin_addresses"), "json": json, "re": re, "time": time, "log": _Log(), "FRONTEND": fe, "_PS": fe.prompt_strings(),
          "CHANNEL_ID": fe.main_channel, "CHANNEL_NAME": fe.main_channel_name,
          "SCHED_CHANNEL_ID": fe.sched_channel, "OWNER_USER_ID": fe.owner_id,
          "BOT_USER_ID_CELL": [fe.bot_user_id], "EA_DIR": tmp_path, "_USER_FIRST_NAME": "Robin",
          "SCHED_PROACTIVE_QUEUE": queue, "SCHED_PROACTIVE_SEEN": seen,
          "_resident_text": lambda p: Path(p).read_text() if Path(p).exists() else None,
          "_atomic": types.SimpleNamespace(
              write_json=lambda path, data, **kw: Path(path).write_text(json.dumps(data))),
          "_resolve_dm_channel": lambda: fe.dm_channel(fe.owner_id),
          "_channel_scope": lambda channel: None,
          "_post_card": post_card, "_note_run_post": lambda kind: None,
          "threading": types.SimpleNamespace(Thread=_Thread, Lock=threading.Lock),
          "_last_message_lock": threading.Lock(), "_last_message_time": 0.0,
          "_active_lock": threading.Lock(), "_active_threads": set(), "_note_owner_sent": lambda ts: None,
          "_is_bot_command": lambda t: False, "handle_message_async": lambda *a: None,
          "filedrop_is_intake": filedrop_is_intake,
          "posted_cards": posted_cards}
    for name in BOT_FNS:
        exec(compile(_fn_body(name), f"ea-chat-bot.py[{name}]", "exec"), ns)
    fe.registry.event("message")(ns["on_message"])
    yield ns, fe, queue
    fe.stop()


def _queue(monkeypatch, queue: Path, req: dict) -> int:
    """The intake's queue write on a web-only install: the chat block is the
    web chat alone, as setup writes it."""
    from preprocessor import preprocess as pp
    monkeypatch.setattr(pp._ea_config, "get_chat",
                        lambda *a, **k: pp._ea_config.chat_from_block({"frontend": "web"}))
    return pp.write_proactive_queue([req], path=queue)


def test_a_scheduling_request_opens_a_conversation_in_scheduling(bot, monkeypatch):
    ns, fe, queue = bot
    received = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    req = {"conversation_id": CONV, "message_id": "m-1", "source_message_id": "m-1",
           "from_name": "Dana Example", "subject": "Meet next week?", "kind": "new",
           "received": received}
    assert _queue(monkeypatch, queue, req) == 1
    ns["_scheduling_proactive_tick"]()
    # the seed opens a new thread in Scheduling
    threads = fe.store.threads("sched", 10)
    assert len(threads) == 1, threads
    seed = fe.store.thread("sched", threads[0]["thread_key"])[0]
    assert seed["author"] == "bot" and "New scheduling request" in seed["text"]
    assert "Dana Example" in seed["text"]
    # the turn runs in that thread on the proactive lane
    assert len(_Thread.started) == 1
    channel, thread, msg_ts, prompt, user_id, is_reply = _Thread.started[0]
    assert (channel, thread, msg_ts, user_id, is_reply) == (
        "sched", seed["thread_key"], seed["id"], "proactive-scheduler", False)
    assert re.fullmatch(r"t\d+", thread)
    assert "[Proactive scheduling task" in prompt and f"--conversation-id {CONV}" in prompt
    assert ns["_turn_lane"](channel, user_id) == "proactive"
    assert json.loads(ns["SCHED_PROACTIVE_SEEN"].read_text())[CONV] == {
        "thread": thread, "messages": ["m-1"]}
    # the next tick opens nothing new
    ns["_scheduling_proactive_tick"]()
    assert len(_Thread.started) == 1

    # the owner's answer in that thread takes the scheduling lane, same thread
    row, after = fe.web_message("sched", "the Tuesday one", thread)
    if after is not None:
        after()
    assert len(_Thread.started) == 2
    channel, thread2, ts, _msg, user_id, is_reply = _Thread.started[1]
    assert (channel, thread2, ts, user_id, is_reply) == ("sched", thread, row["id"],
                                                          fe.owner_id, True)
    assert ns["_turn_lane"](channel, user_id) == "sched-channel"

    # an acceptance in the same mail conversation posts into the same thread
    req2 = dict(req, message_id="m-2", source_message_id="m-2", kind="confirmation",
                offered_times=["Tue 10:00"])
    assert _queue(monkeypatch, queue, req2) == 1
    ns["_scheduling_proactive_tick"]()
    assert len(fe.store.threads("sched", 10)) == 1
    said = [m["text"] for m in fe.store.thread("sched", thread)]
    assert any("New message from Dana Example" in t for t in said), said
    channel, thread3, _ts, prompt, user_id, is_reply = _Thread.started[2]
    assert (channel, thread3, user_id, is_reply) == ("sched", thread, "proactive-scheduler", True)
    assert "[Proactive scheduling follow-up" in prompt
    assert json.loads(ns["SCHED_PROACTIVE_SEEN"].read_text())[CONV]["messages"] == ["m-1", "m-2"]


@pytest.mark.parametrize("rule", ["person", "topic", ""])
def test_a_request_queued_before_a_privacy_rule_opens_no_thread(bot, monkeypatch, tmp_path, rule):
    """The queue holds a request for hours, so a rule stated since holds for
    it: nothing is posted and no turn gets a prompt. Without one it opens as
    before, and the next request in the queue still does."""
    from test_keep_levels import _rules
    import privacy_rules as pr
    import preferences
    import remote_llm
    ns, fe, queue = bot
    private = tmp_path / "rules"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(private))
    monkeypatch.setattr(preferences, "PREFS_FILE", private / "preferences.json")
    monkeypatch.setattr(remote_llm, "_owner", lambda: True)
    pr.reset()
    received = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    asks = {"conversation_id": CONV, "message_id": "m-1", "source_message_id": "m-1", "from_name": "Dana Example",
            "from": "dana@example.org", "subject": "Prospective PhD student: meet next week?", "kind": "new",
            "received": received}
    assert _queue(monkeypatch, queue, asks) == 1
    _rules(*({"person": [{"text": "Keep Dana private.", "match": "person:dana@example.org", "level": "local"}],
              "topic": [{"text": "Keep applicants private.", "match": "topic", "level": "local"}]}.get(rule, [])))
    ns["_scheduling_proactive_tick"]()
    said = json.dumps([fe.store.thread("sched", t["thread_key"]) for t in fe.store.threads("sched", 10)])
    assert ("Dana" in said, len(_Thread.started)) == ((False, 0) if rule else (True, 1))
    if rule:
        assert _queue(monkeypatch, queue, {**asks, "conversation_id": "c-lee", "message_id": "m-2",
                                           "source_message_id": "m-2", "from_name": "Lee Example",
                                           "from": "lee@example.net", "subject": "Lunch?"}) >= 1
        ns["_scheduling_proactive_tick"]()
        assert len(_Thread.started) == 1 and "Lee Example" in _Thread.started[0][3]
        assert "Dana" not in _Thread.started[0][3]


def test_the_create_card_lands_in_the_dm_with_a_pointer_in_scheduling(bot):
    from preprocessor import chat as _chat
    ns, fe, _queue_path = bot
    seed = fe.post("sched", ":calendar: New scheduling request")
    thread = seed.thread_key
    # Scheduling is one of the bot's own places, never a room to archive
    assert ns["_core_channel"]("sched") and ns["_owner_destination"]("sched")
    # a staged event names this thread: the post goes to Scheduling, from
    # the turn's channel or from the poller that has the key alone
    assert ns["_staged_route"]({"thread_ts": thread}, "sched", thread) == ("sched", thread)
    assert ns["_staged_route"]({"thread_ts": thread}, "main", None) == ("sched", thread)
    assert ns["_delivery_channel"](thread) == "sched"
    card = _chat.ConfirmationCard(
        kind="event", title=":lock: Create this event?",
        actions=[_chat.CardAction("approve_event", "Create", {"token": "t-1"}, "primary", "send"),
                 _chat.CardAction("cancel_event", "Cancel", {"token": "t-1"}, "danger", "cancel")],
        fallback_text=":lock: Create this event?")
    dm, card_ts = ns["_deliver_confirmation"]("sched", thread, card, "The Create card", "event")
    assert dm == "dm" and fe.store.message("dm", card_ts)["kind"] == "card"
    pointer = [m["text"] for m in fe.store.thread("sched", thread) if m["id"] != seed.id]
    # the web chat says the card is on Home (prompt strings, card_place); Slack's says "your DM"
    assert len(pointer) == 1 and "The Create card is in your list on Home" in pointer[0], pointer
    assert "#/dm/" in pointer[0]


# ── an accepted time: the invite staged by code ──

EVENT = {"subject": "Lab visit", "start": "2026-11-30T14:15:00-07:00", "end": "2026-11-30T14:45:00-07:00",
         "attendees": "dana.example77@example.org", "online": True, "timezone": "America/Denver",
         "conversation_id": CONV, "ledger_id": "sched-m-acc", "source": "sched-acceptance"}


@pytest.fixture
def acc_bot(bot):
    """The bot fixture with the acceptance path's functions and a stand-in
    for the staged-action poster that records what it would post."""
    ns, fe, queue = bot
    from datetime import datetime
    ns.setdefault("datetime", datetime)
    ns.setdefault("_EMAIL_IN_TEXT", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"))
    for name in ("_proactive_acceptance_reply_prompt", "_sched_acceptance_line", "_sched_post_acceptance"):
        exec(compile(_fn_body(name), f"ea-chat-bot.py[{name}]", "exec"), ns)
    posted: list = []
    ns["_post_staged_action"] = lambda channel, thread_ts, action: posted.append((channel, thread_ts, dict(action)))
    return ns, fe, queue, posted


def _acc_req(**kw):
    received = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return {"conversation_id": CONV, "message_id": "m-acc", "source_message_id": "m-acc",
            "from_name": "Dana Example", "subject": "Re: Lab visit", "kind": "confirmation",
            "received": received, "offered_times": [EVENT["start"]], "staged_event": dict(EVENT),
            "stage_when": "Mon Nov 30, 2:15-2:45 PM MT",
            "stage_notes": ["That time now overlaps Office hours on your calendar."], **kw}


def test_an_accepted_time_posts_its_create_card_and_a_reply_only_turn(acc_bot, monkeypatch):
    ns, fe, queue, posted = acc_bot
    assert _queue(monkeypatch, queue, _acc_req()) == 1
    ns["_scheduling_proactive_tick"]()
    thread = fe.store.threads("sched", 10)[0]["thread_key"]
    seed = fe.store.thread("sched", thread)[0]["text"]
    assert "Time accepted** by Dana Example" in seed and "I staged the invite for Mon Nov 30, 2:15-2:45 PM MT." in seed
    assert ":warning: That time now overlaps Office hours on your calendar." in seed
    # the card goes through the staged-action poster, in this thread, with no model turn
    assert len(posted) == 1
    channel, thread_ts, action = posted[0]
    assert (channel, thread_ts, action["action"], action["_route"]) == ("sched", thread, "event_create", {})
    assert {k: action[k] for k in EVENT} == EVENT
    # one turn follows, and it only drafts the confirming reply
    assert len(_Thread.started) == 1
    channel, t2, _ts, prompt, user_id, is_reply = _Thread.started[0]
    assert (channel, t2, user_id, is_reply) == ("sched", thread, "proactive-scheduler", False)
    assert "already staged" in prompt and "Do not stage another event" in prompt and "create-reply" in prompt
    # it checks the time first, with code's notes, and never confirms a taken one
    assert ("validate-draft --times '[\"2026-11-30T14:15:00-07:00\"]' --duration 30 "
            "--recipients dana.example77@example.org") in prompt
    assert "That time now overlaps Office hours" in prompt and "never confirm it" in prompt
    assert json.loads(ns["SCHED_PROACTIVE_SEEN"].read_text())[CONV] == {"thread": thread, "messages": ["m-acc"]}


def test_an_accepted_time_in_an_open_thread_posts_there_and_resumes(acc_bot, monkeypatch):
    ns, fe, queue, posted = acc_bot
    seed = fe.post("sched", ":calendar: New scheduling request")
    ns["_sched_mark_seen"](CONV, "m-ask", seed.thread_key)
    assert _queue(monkeypatch, queue, _acc_req()) == 1
    ns["_scheduling_proactive_tick"]()
    assert len(fe.store.threads("sched", 10)) == 1
    said = [m["text"] for m in fe.store.thread("sched", seed.thread_key)]
    assert any("I staged the invite" in t for t in said), said
    assert posted[0][1] == seed.thread_key
    assert _Thread.started[0][5] is True, "the thread's session resumes"


def test_kept_mail_gets_its_card_and_no_turn(acc_bot, monkeypatch):
    ns, fe, queue, posted = acc_bot
    assert _queue(monkeypatch, queue, _acc_req(kept=True, stage_notes=[])) == 1
    ns["_scheduling_proactive_tick"]()
    thread = fe.store.threads("sched", 10)[0]["thread_key"]
    said = [m["text"] for m in fe.store.thread("sched", thread)]
    assert len(posted) == 1 and _Thread.started == []
    assert any("kept from the assistant, so the reply to them is yours to write" in t for t in said), said
    # kept mail with no staged invite opens nothing
    queue.write_text("[]")
    assert _queue(monkeypatch, queue, _acc_req(kept=True, staged_event=None, conversation_id="conv-kept-2")) == 1
    ns["_scheduling_proactive_tick"]()
    assert len(fe.store.threads("sched", 10)) == 1 and len(posted) == 1 and _Thread.started == []


def test_an_acceptance_code_could_not_stage_says_why_first(acc_bot, monkeypatch):
    ns, fe, queue, posted = acc_bot
    why = "The offer went to 2 people, and one has answered."
    assert _queue(monkeypatch, queue, _acc_req(staged_event=None, handoff=why)) == 1
    ns["_scheduling_proactive_tick"]()
    thread = fe.store.threads("sched", 10)[0]["thread_key"]
    seed = fe.store.thread("sched", thread)[0]["text"]
    assert seed.splitlines()[0].endswith(f"I did not stage the invite: {why} Checking the thread…"), seed
    assert posted == [] and len(_Thread.started) == 1
    prompt = _Thread.started[0][3]
    assert f"Its reason: {json.dumps(why)}" in prompt and "pending-event.json" in prompt
    # a meeting that is booked already gets no draft, and a question in their mail still reaches the owner
    booked = prompt.index("events-with --person")
    assert booked < prompt.index("stage nothing and draft nothing") < prompt.index("pending-event.json")
    assert "any question the email still asks" in prompt
    assert EVENT["start"] in prompt and "is not one" in prompt and "window" not in prompt


def test_a_window_longer_than_the_meeting_reaches_the_turn_as_a_window(acc_bot, monkeypatch):
    ns, _fe, queue, posted = acc_bot
    window = "Mon Nov 30, 1:00-4:00 PM MT"
    assert _queue(monkeypatch, queue, _acc_req(staged_event=None, window=window,
                                               handoff="The start is open.")) == 1
    ns["_scheduling_proactive_tick"]()
    prompt = _Thread.started[0][3]
    assert posted == [] and json.dumps(window) in prompt
    assert EVENT["start"] not in prompt, "its start is not the accepted time"
    assert "earliest free start in that window" in prompt
    assert "If no start in the window is free: stage nothing and never confirm it." in prompt
    # the same in a conversation this thread handles already
    again = _acc_req(staged_event=None, window=window, handoff="The start is open.",
                     message_id="m-acc-2", source_message_id="m-acc-2")
    assert _queue(monkeypatch, queue, again) == 1
    ns["_scheduling_proactive_tick"]()
    prompt = _Thread.started[1][3]
    assert "follow-up" in prompt and json.dumps(window) in prompt
    assert "events-with --person" in prompt and "stage nothing and draft nothing" in prompt
