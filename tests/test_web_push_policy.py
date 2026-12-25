"""The web chat's push policy (botcore/botcore/chat/web_push_policy.py;
docs/webchat.md, Notifications): which of the bot's posts notify the
owner's devices, the collapse of a thread's pushes, the check that lets
one text push once (a direct message and its alert), the quiet a card's
push gives the answer in the conversation that asked for it, the queue
during quiet hours (a thread read on any device drops the push queued for
what it showed), the owner's `notify_push` switches, and the wiring
through the chat package and the notifier. Digests, nudges and progress
lines never push. The owner's reply, in the web app or mirrored from the
primary, drops the thread's queued push, sends one clear to each browser
a push under the thread reached, and under an alert whose text the
thread carries (within its budget, and never to Apple's push service),
and runs the thread-state rules at once. A page that shows the thread
(push on there or not), a card settled here or on the primary, and the
owner's Mark done clear the thread the same way. A browser no clear
reaches (Apple's push service, one past its budget) keeps the tag as
unclosed: its next push or clear carries it, and the app's sweep takes
it. A push still on its way when its thread is cleared goes to no further
browser and is cleared after it where it went."""
from __future__ import annotations

import json
import logging
import sqlite3
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))
sys.path.insert(0, str(ROOT / "tests"))

import chat as chat_pkg  # noqa: E402
import chat.direct as direct  # noqa: E402
import chat_notify  # noqa: E402
import ea_config  # noqa: E402
from chat import web_frontend as wf  # noqa: E402
from chat.cards import CardAction, ConfirmationCard  # noqa: E402
from chat.types import MessageRef  # noqa: E402
from chat.web_frontend import WebFrontend  # noqa: E402
from test_web_frontend import make, owner  # noqa: E402

pol = wf.web_push_policy
wp = wf.web_push
needs_push = pytest.mark.skipif(not wp.AVAILABLE, reason="web push needs the cryptography package")

BRIEFING = ":sunny: *Morning Briefing — Sun Nov 1*\n1. Answer the review request"
UPDATE = ":coffee: *Afternoon Update — Sun Nov 1*\nNothing new since the morning."
PROGRESS = (":hourglass_flowing_sand: Still working... (3m)",
            ":hourglass_flowing_sand: 4 min in. So far: read the mail.",
            ":time_ticking: Still working...")        # Zulip's name, in imported history
POINTER = (":lock: The draft to the committee is in your DM: "
           "[open it](https://host.example.test:8444/chat/#/dm/t9/w9)")
FCM = "https://fcm.googleapis.com/fcm/send/made-up-subscription"


def channels(f: WebFrontend) -> WebFrontend:
    s = f.store
    s.upsert_channel("main", "ea", "main")
    s.upsert_channel("dm", "dm", "dm")
    s.upsert_channel("sched", "ea-scheduling", "sched")
    s.upsert_channel("r1", "ea-atlas", "room")
    s.upsert_channel("digests", "Mail digests", "digest")
    return f


@pytest.fixture
def fe(tmp_path):
    f = channels(make(tmp_path))
    yield f
    f.stop()


def row(f, channel, author, text, thread=None, kind="message", origin=""):
    r = f.store.add_message(channel, mid=None, thread_key=thread, author=author, kind=kind,
                            text=text)
    if origin:
        f.store.note_origin(channel, r["thread_key"], origin)
    return r


def decide(f, r, **settings):
    return pol.message_push(f.store, r, pol.Settings(**settings))


# the policy, clause by clause


def test_a_notifier_s_message_in_the_dm_pushes_and_a_direct_message_goes_high(fe):
    r = row(fe, "dm", "bot", "Your flight leaves at 9.", origin="travel")
    p = decide(fe, r)
    assert (p.clause, p.title, p.body, p.urgency, p.may_wait) == \
        ("dm", "Tacitus", "Your flight leaves at 9.", "normal", False)
    d = row(fe, "dm", "bot", "Tickets on sale now.", origin="personal")
    assert decide(fe, d).urgency == "high"
    # the switches leave the DM alone
    assert decide(fe, r, briefings=False, replies=False, rooms=False).clause == "dm"


def test_the_bot_s_own_lines_in_action_requests_never_push(fe):
    """Action requests asks the owner for presses alone, and each card
    pushes itself. A line the bot posts there asks nothing: a reply turn's
    progress and result lines, the result a card shows already, a notice
    of dates it set, a pointer to a conversation."""
    turn = row(fe, "dm", "bot", ":hourglass_flowing_sand: Writing the reply: Budget. Its Send card "
                                "comes to Action requests.")
    for text in (":email: Draft created to Pat.", ":white_check_mark: Sent.\n:white_check_mark: Closed: "
                 "Reply to Pat", "I could not find the thread."):
        assert decide(fe, row(fe, "dm", "bot", text, thread=turn["thread_key"])) is None
    for text in (":calendar: I set dates for 2 letters from what they asked.",
                 ":pencil2: Tell me the change in the conversation."):
        assert decide(fe, row(fe, "dm", "bot", text)) is None
    # a DM thread the owner wrote in (a Slack DM in shadow mode): its answer pushes once
    asked = row(fe, "dm", "owner", "What is due this week?")
    first = decide(fe, row(fe, "dm", "bot", "Two reviews.", thread=asked["thread_key"]))
    assert (first.clause, first.title, first.urgency) == ("dm", "Tacitus", "normal")
    assert decide(fe, row(fe, "dm", "bot", "And a report.", thread=asked["thread_key"])) is None


def test_a_briefing_and_an_update_push_their_title_alone(fe):
    for text, title in ((BRIEFING, "Your morning briefing is ready"),
                        (UPDATE, "Afternoon update"),
                        (":sunny: *Morning Briefing, Sun Nov 1*", "Your morning briefing is ready"),
                        ("_(held 04:00)_\n" + BRIEFING, "Your morning briefing is ready")):
        r = row(fe, "main", "bot", text)
        assert decide(fe, r) is None                     # no notifier opened it
        fe.store.note_origin("main", r["thread_key"], "ea-assistant")
        p = decide(fe, r)
        assert (p.clause, p.title, p.body, p.urgency, p.may_wait) == \
            ("briefing", title, "", "normal", True)
        assert decide(fe, r, briefings=False) is None
        part = row(fe, "main", "bot", "2. Book the room", thread=r["thread_key"])
        assert decide(fe, part) is None                  # the report's later parts
    # other notices from a notifier, and the title anywhere else
    for text in (":clipboard: *Weekly audit*\nAll green.",
                 "morning-briefing: nothing new since the last run.",
                 "Notes on the morning briefing format"):
        assert decide(fe, row(fe, "main", "bot", text, origin="ea-assistant")) is None
    for channel, origin in (("r1", "room:r1"), ("sched", "scheduling"),
                            ("digests", "briefing-preview"), ("dm", "")):
        p = decide(fe, row(fe, channel, "bot", BRIEFING, origin=origin))
        assert p is None or p.clause == "dm"


def test_an_answer_to_the_owner_pushes_once_per_turn(fe):
    first = row(fe, "main", "owner", "What is on my calendar tomorrow?")
    key = first["thread_key"]
    p = decide(fe, row(fe, "main", "bot", "Two meetings: 10:00 and 14:00.", thread=key))
    assert (p.clause, p.title, p.body, p.urgency, p.may_wait) == \
        ("reply", "Tacitus replied", "Two meetings: 10:00 and 14:00.", "normal", True)
    assert decide(fe, row(fe, "main", "bot", "The 14:00 moved.", thread=key)) is None
    row(fe, "main", "owner", "Move the 10:00 to Friday.", thread=key)
    assert decide(fe, row(fe, "main", "bot", "Moved.", thread=key)).clause == "reply"
    # a thread the bot opened (a briefing) that the owner answered
    b = row(fe, "main", "bot", BRIEFING, origin="ea-assistant")
    row(fe, "main", "owner", "Draft the reply in item 1.", thread=b["thread_key"])
    assert decide(fe, row(fe, "main", "bot", "Draft created.",
                          thread=b["thread_key"])).title == "Tacitus replied"
    # the scheduling channel answers count as replies too
    s = row(fe, "sched", "owner", "Find an hour with the lab next week.")
    assert decide(fe, row(fe, "sched", "bot", "Tuesday 10:00 works.",
                          thread=s["thread_key"])).clause == "reply"


def test_an_answer_in_a_room_names_the_room_and_rooms_has_its_own_switch(fe):
    o = row(fe, "r1", "owner", "Where is the review draft?")
    a = row(fe, "r1", "bot", "In the project folder.", thread=o["thread_key"])
    assert decide(fe, a).title == "Tacitus replied in ea-atlas"
    assert decide(fe, a, rooms=False) is None
    assert decide(fe, a, replies=False).clause == "reply"
    m = row(fe, "main", "owner", "Any news?")
    ma = row(fe, "main", "bot", "None today.", thread=m["thread_key"])
    assert decide(fe, ma, replies=False) is None
    assert decide(fe, ma, rooms=False).clause == "reply"


def test_progress_lines_pointers_and_nudges_never_push_nor_answer(fe):
    o = row(fe, "main", "owner", "Summarise the thread with the reviewers.")
    key = o["thread_key"]
    for text in PROGRESS + (POINTER,):
        assert decide(fe, row(fe, "main", "bot", text, thread=key)) is None
        assert decide(fe, row(fe, "dm", "bot", text)) is None
    nudge = fe.store.post_nudge("main", key, "Still need this?")
    assert nudge is not None and decide(fe, nudge) is None
    # none of them was the answer, so the answer still pushes
    assert decide(fe, row(fe, "main", "bot", "Here is the summary.", thread=key)).clause == "reply"


def test_a_card_in_the_conversation_counts_as_the_answer(fe):
    o = row(fe, "main", "owner", "Draft a reply to the committee.")
    row(fe, "main", "bot", "Send this draft?", thread=o["thread_key"], kind="card")
    assert decide(fe, row(fe, "main", "bot", "Draft created.", thread=o["thread_key"])) is None


def test_a_card_asked_for_elsewhere_quiets_the_reply_for_two_minutes(fe):
    """A card in the DM that a conversation asked for (its card names the
    conversation, or the bot's pointer there links it) pushes on its own;
    the answer in that conversation within CARD_QUIETS_S of it does not."""
    assert pol.CARD_QUIETS_S == 120.0
    key = row(fe, "main", "owner", "Draft a reply to the committee.")["thread_key"]
    t0 = time.time()
    fe.store.add_message("dm", mid=None, thread_key=None, author="bot", kind="card",
                         text="Send this draft?", posted_at=t0,
                         card={"title": "Send this draft?", "ea_channel": "main", "thread_ts": key})

    def answer(at, text, thread=key, channel="main"):
        return fe.store.add_message(channel, mid=None, thread_key=thread, author="bot",
                                    kind="message", text=text, posted_at=at)
    assert decide(fe, answer(t0 + 5, "Draft created.")) is None
    row(fe, "main", "owner", "Also check the room.", thread=key)
    assert decide(fe, answer(t0 + 119, "The room is free.")) is None
    row(fe, "main", "owner", "And tomorrow?", thread=key)
    assert decide(fe, answer(t0 + 121, "Tomorrow is clear.")).clause == "reply"
    # a card linked by the bot's pointer, and settled since (a status row), counts too
    room = row(fe, "r1", "owner", "Book the lab for Friday.")["thread_key"]
    c = fe.store.add_message("dm", mid=None, thread_key=None, author="bot", kind="card",
                             text="Create this event?", card={"title": "Create this event?"})
    answer(time.time(), f":lock: The event is in your DM: [open it](https://host.example.test:8444/"
                        f"chat/#/dm/{c['thread_key']}/{c['id']})", room, "r1")
    fe.store.change_message("dm", c["id"], "status", kind="status", text="Created.")
    assert decide(fe, answer(time.time(), "Booked.", room, "r1")) is None
    # a conversation that asked for no card answers as before
    other = row(fe, "main", "owner", "What is on tomorrow?")["thread_key"]
    assert decide(fe, answer(time.time(), "Nothing.", other)).clause == "reply"


def test_digests_and_notices_the_owner_never_wrote_in_never_push(fe):
    d = row(fe, "digests", "bot", "*Kept mail*: two messages", origin="mail-digest")
    assert decide(fe, d) is None
    row(fe, "digests", "owner", "thanks", thread=d["thread_key"])
    assert decide(fe, row(fe, "digests", "bot", "noted", thread=d["thread_key"])) is None
    for channel in ("main", "sched", "r1"):
        assert decide(fe, row(fe, channel, "bot", "Calendar check: all clear.",
                              origin="ea-assistant")) is None
    assert decide(fe, row(fe, "main", "owner", "hello")) is None
    assert decide(fe, row(fe, "nowhere", "bot", "a channel the store lacks")) is None
    assert decide(fe, None) is None


def test_the_settings_read_the_notify_push_block(tmp_path):
    S = pol.Settings
    assert S.from_config(None) == S(True, True, True, "queue")
    assert S.from_config({"briefings": False, "replies": "off", "rooms": "no",
                          "quiet": "SEND"}) == S(False, False, False, "send")
    assert S.from_config({"replies": "yes", "quiet": "later"}) == S()
    assert S.from_config(["not", "a", "block"]) == S()
    f = make(tmp_path, notify_push={"rooms": False, "quiet": "send"})
    assert f.push_settings == S(rooms=False, quiet="send")
    assert make(tmp_path / "b").push_settings == S()


def test_the_fingerprint_reads_the_line_a_notification_shows():
    fp = pol.fingerprint
    raw = ":rotating_light: *Tickets* on sale <https://tix.example.test|now>\nLedger `tix`."
    md = ":rotating_light: **Tickets** on sale [now](https://tix.example.test)"
    assert fp("Tacitus", raw) == fp("Tacitus", md) != ""
    assert fp("Tacitus", "Tickets on sale later") != fp("Tacitus", raw)
    assert fp("Your morning briefing is ready") != fp("Afternoon update")
    assert fp("", "") == ""


# the front end: what goes out, when, and once


def pushing_fe(tmp_path, **cfg) -> WebFrontend:
    """A front end with one made-up subscription whose sends are recorded
    in `f.sent` ((payload, urgency)), never made; `f.to` records the
    endpoint of each."""
    f = channels(make(tmp_path, **cfg))
    f.store.push_subscribe(FCM, {"p256dh": "made-up", "auth": "made-up"})
    f.sent, f.to = [], []

    def send_one(sub, payload, urgency="normal"):
        f.sent.append((json.loads(payload), urgency))
        f.to.append(sub["endpoint"])
        return "sent"
    f.push.send_one = send_one
    return f


@pytest.fixture
def pushing(tmp_path):
    f = pushing_fe(tmp_path)
    yield f
    f.stop()


def until(cond, timeout: float = 5.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


def shown(f) -> list[dict]:
    """The pushes that show a notification: every one but the clears."""
    return [p for p, _u in f.sent if p.get("type") != "clear"]


def recorded(f, n: int) -> bool:
    """Wait until the store has `n` pushes that show a notification, one
    for each browser: what a test waits for before the step that clears
    them. The worker records a push after the push service takes it, so
    `f.sent` has the push first, and a clear asked for between the two
    finds nothing to clear."""
    return until(lambda: len(f.store.pushes_shown()) == n)


def owner_says(f, channel, text, thread=None) -> str:
    """The owner's message, as web_message stores it; its thread key."""
    return row(f, channel, "owner", text, thread=thread)["thread_key"]


def card() -> ConfirmationCard:
    return ConfirmationCard(kind="send", title=":lock: Send this draft?", body="Hello.",
                            actions=[CardAction("approve_send", "Send", {"token": "t"},
                                                "primary", "send")])


@needs_push
def test_an_answer_pushes_and_its_thread_collapses_for_two_minutes(pushing):
    f = pushing
    assert wp.MIN_GAP_S == 120.0
    key = owner_says(f, "main", "What is on tomorrow?")
    ref = f.post("main", "Two *meetings*.", thread_ts=key)
    assert until(lambda: len(f.sent) == 1)
    payload, urgency = f.sent[0]
    assert (payload["title"], payload["body"], payload["tag"], urgency) == \
        ("Tacitus replied", "Two meetings.", f"main/{key}", "normal")
    assert payload["url"].endswith(f"#/main/{key}/{ref.id}")
    owner_says(f, "main", "Move the first one.", key)
    f.post("main", "Moved.", thread_ts=key)              # within two minutes: collapsed
    time.sleep(0.2)
    assert len(shown(f)) == 1
    f.push._last = {k: t - 121 for k, t in f.push._last.items()}
    owner_says(f, "main", "And the second?", key)
    f.post("main", "Moved as well.", thread_ts=key)      # two minutes on: pushed
    assert until(lambda: len(shown(f)) == 2)
    assert shown(f)[1]["body"] == "Moved as well."


@needs_push
def test_a_card_push_and_the_answer_that_follows_buzz_once(pushing):
    f = pushing
    key = owner_says(f, "main", "Draft a reply to the committee.")
    asked = ConfirmationCard(kind="send", title=":lock: Send this draft?", body="Hello.",
                             ea_channel="main", thread_ts=key)
    ref = f.post_card("dm", asked)
    assert until(lambda: len(f.sent) == 1)
    f.post("main", f":lock: The draft is in your DM: [open it]({f._permalink('dm', ref.thread_key, ref.id)})",
           thread_ts=key)
    f.post("main", "Draft created; the Send button is in your DM.", thread_ts=key)
    time.sleep(0.2)
    assert [(p["title"], p["body"], u) for p, u in f.sent] == [("A card to tap", "Send this draft?", "high")]


@needs_push
def test_a_reply_and_the_card_under_it_buzz_once_with_the_card_s_title(tmp_path, monkeypatch):
    """Where cards come in the conversation, the push of a reply waits
    CARD_FOLLOWS_S under the conversation's tag; the Send card the turn
    posts under it takes its place, so the phone buzzes once, with the
    card's title. A reply with no card pushes when the wait ends, and one
    the owner reads meanwhile does not push at all."""
    f = pushing_fe(tmp_path, home={"cards": "thread"})
    f.home = SimpleNamespace()   # Home runs: one list, cards in the conversation
    try:
        assert f.cards_in_thread and 0 < pol.CARD_FOLLOWS_S <= 10
        key = owner_says(f, "main", "Draft a reply to the committee.")
        f.post("main", "The draft is ready.", thread_ts=key)
        assert [q["tag"] for q in f.store.push_queued()] == [f"main/{key}"]
        f.post_card("main", card(), thread_ts=key)
        assert until(lambda: len(f.sent) == 1)
        assert f.store.push_queued() == []
        monkeypatch.setattr(pol, "CARD_FOLLOWS_S", 0.3)
        other = owner_says(f, "main", "What is on tomorrow?")
        f.post("main", "Two meetings.", thread_ts=other)
        assert until(lambda: len(f.sent) == 2)
        assert [(p["title"], p["body"], u) for p, u in f.sent] == [
            ("A card to tap", "Send this draft?", "high"), ("Tacitus replied", "Two meetings.", "normal")]
        read = owner_says(f, "main", "And Friday?")
        f.post("main", "Nothing on Friday.", thread_ts=read)
        owner_says(f, "main", "Thanks.", read)   # he read it: its push is dropped
        time.sleep(0.6)
        assert len(shown(f)) == 2 and f.store.push_queued() == []
    finally:
        f.stop()


@needs_push
def test_a_briefing_pushes_its_title_and_a_notice_nothing(pushing):
    f = pushing
    first = f.post("main", BRIEFING, origin="ea-assistant")
    assert until(lambda: len(f.sent) == 1)
    assert (f.sent[0][0]["title"], f.sent[0][0]["body"]) == ("Your morning briefing is ready", "")
    assert f.sent[0][0]["tag"] == f"main/{first.thread_key}"
    assert f.store.thread_origin("main", first.thread_key) == "ea-assistant"
    f.post("main", "2. Book the room", thread_ts=first.thread_key)
    f.post("main", ":clipboard: *Weekly audit*\nAll green.", origin="ea-assistant")
    f.post("digests", "*Morning briefing, Sun Nov 1*", origin="briefing-preview")
    f.post("main", UPDATE, origin="ea-assistant")
    assert until(lambda: len(f.sent) == 2)
    time.sleep(0.2)
    assert [s[0]["title"] for s in f.sent] == ["Your morning briefing is ready",
                                               "Afternoon update"]


@needs_push
def test_digests_nudges_and_progress_lines_never_push(pushing):
    f = pushing
    f.post("digests", "*Kept mail*: two messages", origin="mail-digest")
    key = owner_says(f, "main", "Summarise the reviews.")
    for text in PROGRESS + (POINTER,):
        f.post("main", text, thread_ts=key)
        f.post("dm", text)
    assert f._post_nudge("main", key, "Still need this?") is not None
    time.sleep(0.2)
    assert f.sent == []
    f.post("main", "The summary.", thread_ts=key)
    assert until(lambda: len(f.sent) == 1)


@needs_push
def test_a_note_of_a_close_made_at_once_pushes_nothing(pushing):
    """An auto-close note (a card with `undo`: Closed, with Reopen) asks
    nothing, so it pushes nothing; a card that waits for a press does."""
    f = pushing
    note = ConfirmationCard(kind="closed", title=":white_check_mark: *Closed:* Room booking",
                            actions=[CardAction("reopen_closed", "Reopen", {"ledger_id": "x"})],
                            no_default=True, undo=True)
    f.post_card("dm", note)
    time.sleep(0.2)
    assert f.sent == []
    f.post_card("dm", card())
    assert until(lambda: len(f.sent) == 1)
    assert f.sent[0][0]["body"] == "Send this draft?"


@needs_push
def test_a_line_posted_quietly_pushes_nothing(pushing):
    """The result of a press, in the conversation that asked for the card
    (the bot's _post_result), pushes nothing, nor a card posted so; a post
    after the quiet block pushes as before."""
    f = pushing
    key = owner_says(f, "main", "Draft a reply to the committee.")
    with f.quietly():
        f.post("main", ":white_check_mark: Sent.", thread_ts=key)
        f.post_card("dm", card())
    time.sleep(0.2)
    assert f.sent == []
    owner_says(f, "main", "Thanks. What else is due?", key)
    f.post("main", "Two reviews.", thread_ts=key)
    assert until(lambda: len(f.sent) == 1)


@needs_push
def test_the_day_s_reply_cards_push_once(pushing):
    """Cards posted inside one_push notify once at its end: several, one
    push with the line the caller gives, opening the last one posted (the
    top of the list) under its thread's tag; one card, its own push; none,
    no push."""
    f = pushing
    with f.one_push(lambda n: f"{n} replies wait for you."):
        refs = [f.post_card("dm", card()) for _ in range(3)]
        time.sleep(0.1)
        assert f.sent == []                              # nothing until the end
    assert until(lambda: len(f.sent) == 1)
    time.sleep(0.2)
    ((payload, urgency),) = f.sent
    assert (payload["title"], payload["body"], urgency) == ("Cards to tap", "3 replies wait for you.", "high")
    assert payload["tag"] == f"dm/{refs[-1].thread_key}" and payload["url"].endswith(f"/{refs[-1].id}")
    f.sent.clear()
    with f.one_push(lambda n: f"{n} replies wait for you."):
        f.post_card("dm", card())
    assert until(lambda: len(f.sent) == 1)
    assert (f.sent[0][0]["title"], f.sent[0][0]["body"]) == ("A card to tap", "Send this draft?")
    f.sent.clear()
    with f.one_push(lambda n: "never"):
        pass
    time.sleep(0.2)
    assert f.sent == []


@needs_push
def test_a_relay_notice_in_the_dm_still_pushes(pushing):
    """A new device asks to reach Tacitus: the owner must approve or remove
    it, so its notice pushes though the bot posts it in the DM."""
    f = pushing
    f._relay_notice("A new device asks to reach Tacitus through the relay: \"Pixel\", pairing code "
                    "123 456. Approve it under Add a device only when the device shows the same code.")
    assert until(lambda: len(f.sent) == 1)
    assert f.sent[0][0]["title"] == "Tacitus" and f.sent[0][1] == "normal"


def test_the_contexts_do_nothing_where_the_bot_sends_no_pushes():
    from chat.memory_frontend import MemoryFrontend
    m = MemoryFrontend()
    with m.quietly(), m.one_push(lambda n: "x"):
        pass


@needs_push
def test_a_direct_message_and_its_alert_push_once(pushing):
    f = pushing
    text = ":rotating_light: In 15 minutes: *Tickets*\nLedger `tix`."
    f.post("dm", text, origin="personal")               # what send_direct posts
    assert until(lambda: len(f.sent) == 1)
    assert f.sent[0][1] == "high"
    out = f.notify("Tacitus", text, f.app_url(), "alert:tix", urgency="high", wait=True,
                   dedupe=True)
    assert out == {"sent": 0, "skipped": "duplicate"}
    # the other order: the alert's push first, then the DM post
    other = ":rotating_light: Registration opens now"
    assert f.notify("Tacitus", other, f.app_url(), "alert:reg", urgency="high", wait=True,
                    dedupe=True)["sent"] == 1
    f.post("dm", other, origin="personal")
    time.sleep(0.2)
    assert len(f.sent) == 2
    # ten seconds on, the same text pushes again
    f.store.push_note("text:" + pol.fingerprint("Tacitus", other), time.time() - 11)
    assert f.notify("Tacitus", other, f.app_url(), "alert:reg2", urgency="high", wait=True,
                    dedupe=True)["sent"] == 1
    # a plain notify and a card never take part in the check
    assert f.notify("Tacitus", other, tag="x", wait=True)["sent"] == 1
    f.post_card("dm", card())
    f.post_card("dm", card())
    assert until(lambda: len(f.sent) == 6)


@needs_push
def test_an_alert_after_its_direct_message_pushes_once_across_front_ends(tmp_path, monkeypatch):
    """alert.py's path: send_direct's DM post through one front end, then
    chat.direct.web_notify through another on the same store."""
    from test_web_push import FakePushService, browser
    svc = FakePushService()
    f = channels(make(tmp_path))
    try:
        store = tmp_path / "priv" / "webchat.sqlite"
        ea = tmp_path / "ea"
        (ea / "config").mkdir(parents=True)
        (ea / "config" / "ea-config.json").write_text(json.dumps({"chat": {
            "frontend": "slack", "shadow": "web",
            "web": {"store_path": str(store), "public_url": "https://host.example.test/chat"}}}))
        f.store.push_subscribe(f"{svc.origin}/push/a", browser()[2])
        monkeypatch.setattr(wp, "endpoint_allowed", lambda url: True)
        f.push.allow = lambda url: True
        text = ":rotating_light: In 15 minutes, at 10:00 am MT: Tickets\nLedger `tix`."
        f.post("dm", text, origin="personal")
        svc.wait(1)
        assert direct.web_notify(text, tag="alert:tix", ea_dir=ea) == \
            {"sent": 0, "skipped": "duplicate"}
        time.sleep(0.2)
        assert len(svc.requests) == 1 and svc.requests[0]["headers"]["urgency"] == "high"
    finally:
        f.stop()
        svc.close()


@needs_push
def test_quiet_hours_hold_a_briefing_and_a_reply_until_they_end(pushing):
    f = pushing
    end = time.time() + 3600
    f.quiet_until = lambda: end
    b = f.post("main", BRIEFING, origin="ea-assistant")
    key = owner_says(f, "main", "Anything for tomorrow?")
    answer = f.post("main", "Nothing booked.", thread_ts=key)
    rkey = owner_says(f, "r1", "Status of the draft?")
    f.post("r1", "With the coauthors.", thread_ts=rkey)
    f.post("dm", "A direct message.", origin="personal")    # the DM goes at once
    f.post_card("dm", card())                               # and so does a card
    assert until(lambda: len(f.sent) == 2)
    time.sleep(0.2)
    assert sorted(s[0]["title"] for s in f.sent) == ["A card to tap", "Tacitus"]
    queued = {q["tag"]: q for q in f.store.push_queued()}
    assert set(queued) == {f"main/{b.thread_key}", f"main/{key}", f"r1/{rkey}"}
    assert {q["due_at"] for q in queued.values()} == {end}
    assert json.loads(queued[f"main/{b.thread_key}"]["payload"])["title"] == \
        "Your morning briefing is ready"
    assert queued[f"main/{key}"]["seq"] == f.store.message("main", answer.id)["seq"]
    # the owner reads the EA channel meanwhile: only the room's push is left
    f.store.mark_read("main")
    assert [q["tag"] for q in f.store.push_claim_due(end + 1)] == [f"r1/{rkey}"]
    assert f.store.push_queued() == []


@needs_push
def test_a_later_owner_message_drops_a_queued_reply(pushing):
    f = pushing
    f.quiet_until = lambda: time.time() + 3600
    key = owner_says(f, "r1", "Status of the draft?")
    f.post("r1", "With the coauthors.", thread_ts=key)
    owner_says(f, "r1", "Thanks.", key)
    assert f.store.push_claim_due(time.time() + 7200) == []


@needs_push
def test_a_thread_read_on_any_device_drops_its_queued_push(pushing):
    """The read marks are the server's: a thread read on any device drops
    the queued push of a message it showed, never of one after the newest
    message the app showed, and the owner's message in another conversation
    of the channel drops nothing, as `unread` counts."""
    f = pushing
    f.quiet_until = lambda: time.time() + 3600
    key = owner_says(f, "main", "Anything for tomorrow?")
    answer = f.post("main", "Nothing booked.", thread_ts=key)
    owner_says(f, "main", "A conversation of its own.")
    rkey = owner_says(f, "r1", "Status of the draft?")
    f.post("r1", "With the coauthors.", thread_ts=rkey)
    assert {q["tag"] for q in f.store.push_queued()} == {f"main/{key}", f"r1/{rkey}"}
    f.store.mark_thread_read("main", key, upto=f.store.message("main", answer.id)["seq"] - 1)
    f.store.mark_thread_read("r1", rkey)
    assert [q["tag"] for q in f.store.push_claim_due(time.time() + 7200)] == [f"main/{key}"]
    time.sleep(0.2)
    assert f.sent == []                                  # a read sends no clear


@needs_push
def test_quiet_send_and_a_failing_quiet_hook_push_at_once(tmp_path):
    f = pushing_fe(tmp_path / "a", notify_push={"quiet": "send"})
    g = pushing_fe(tmp_path / "b")
    try:
        f.quiet_until = lambda: time.time() + 3600

        def boom():
            raise RuntimeError("no quiet hours here")
        g.quiet_until = boom
        for x in (f, g):
            key = owner_says(x, "main", "Anything new?")
            x.post("main", "Nothing new.", thread_ts=key)
            assert until(lambda: len(x.sent) == 1)
            assert x.store.push_queued() == []
    finally:
        f.stop()
        g.stop()


@needs_push
def test_the_switches_turn_the_pushes_off(tmp_path):
    f = pushing_fe(tmp_path, notify_push={"briefings": False, "replies": False, "rooms": False})
    try:
        f.post("main", BRIEFING, origin="ea-assistant")
        f.post("main", "Answer.", thread_ts=owner_says(f, "main", "Question?"))
        f.post("r1", "Answer.", thread_ts=owner_says(f, "r1", "Question?"))
        f.post("dm", "Still pushed: the DM.", origin="personal")
        assert until(lambda: len(f.sent) == 1)
        time.sleep(0.2)
        assert f.sent[0][0]["body"] == "Still pushed: the DM."
    finally:
        f.stop()


@needs_push
def test_a_writer_only_copy_sends_before_returning(tmp_path):
    base = make(tmp_path)
    f = WebFrontend.from_config({"port": 0}, store_path=base.store_path, writer_only=True)
    f.start()
    try:
        channels(f)
        f.store.push_subscribe(FCM, {"p256dh": "made-up", "auth": "made-up"})
        sent: list = []
        f.push.send_all = lambda payload, urgency="normal": sent.append(urgency) or {"sent": 1}
        f.post("dm", "A note from a command-line sender.", origin="travel")
        assert sent == ["normal"]                          # no worker: sent in the call
        assert f.push._thread is None
    finally:
        f.stop()
        base.stop()


# the owner's reply clears the conversation's notifications


def clears(f) -> list[dict]:
    return [p for p, _u in f.sent if p.get("type") == "clear"]


@needs_push
def test_an_owner_reply_sends_one_clear_for_a_thread_that_notified(pushing):
    f = pushing
    key = owner_says(f, "main", "What is on tomorrow?")
    f.post("main", "Two meetings.", thread_ts=key)
    assert recorded(f, 1)
    owner_says(f, "main", "Move the first one.", key)
    assert until(lambda: len(f.sent) == 2)
    # the title of the thread's notification, for the worker's quiet "Handled."
    assert f.sent[1][0] == {"type": "clear", "tag": f"main/{key}", "title": "Tacitus replied"}
    owner_says(f, "main", "And the second.", key)                    # nothing shows: no clear
    # the two-minute window holds: the answer right after the reply does not buzz
    f.post("main", "Both moved.", thread_ts=key)
    other = owner_says(f, "main", "A thread that never notified.")
    owner_says(f, "main", "Still nothing to clear.", other)
    time.sleep(0.2)
    assert len(clears(f)) == 1 and len(f.sent) == 2


@needs_push
def test_an_owner_reply_drops_the_threads_queued_push(pushing):
    f = pushing
    f.quiet_until = lambda: time.time() + 3600
    key = owner_says(f, "r1", "Status of the draft?")
    f.post("r1", "With the coauthors.", thread_ts=key)
    other = owner_says(f, "main", "Anything for tomorrow?")
    f.post("main", "Nothing booked.", thread_ts=other)
    assert {q["tag"] for q in f.store.push_queued()} == {f"r1/{key}", f"main/{other}"}
    owner_says(f, "r1", "Thanks.", key)
    assert [q["tag"] for q in f.store.push_queued()] == [f"main/{other}"]
    time.sleep(0.2)
    assert f.sent == []                                  # nothing showed, so no clear


@needs_push
def test_a_queued_push_that_goes_is_cleared_by_the_next_reply(pushing):
    f = pushing
    f.quiet_until = lambda: time.time() + 3600
    key = owner_says(f, "main", "Anything for tomorrow?")
    f.post("main", "Nothing booked.", thread_ts=key)
    (due,) = f.store.push_claim_due(time.time() + 7200)  # the worker sends it at the end
    assert due["tag"] == f"main/{key}"
    f.push.send_all(due["payload"].encode("utf-8"), due["urgency"])
    owner_says(f, "main", "Book the lab for 10.", key)
    assert until(lambda: clears(f) == [{"type": "clear", "tag": f"main/{key}",
                                        "title": "Tacitus replied"}])


MOZ = "https://updates.push.services.mozilla.com/wpush/v2/made-up-subscription"
APPLE = "https://web.push.apple.com/made-up-subscription"
WNS = "https://wns2-par02p.notify.windows.com/w/?token=made-up-subscription"


def subscribe(f, *endpoints) -> None:
    for endpoint in endpoints:
        f.store.push_subscribe(endpoint, {"p256dh": "made-up", "auth": "made-up"})


def clears_to(f) -> list[tuple[str, dict]]:
    """(endpoint, payload) of each clear sent."""
    return [(to, p) for to, (p, _u) in zip(f.to, f.sent) if p.get("type") == "clear"]


def skipped(caplog) -> list[dict]:
    """The diag lines of the clears skipped."""
    out = []
    for r in caplog.records:
        msg = r.getMessage()
        if msg.startswith("web chat diag: ") and "push clear skipped" in msg:
            out.append(json.loads(msg[len("web chat diag: "):]))
    return out


@needs_push
def test_a_clear_goes_only_where_a_push_went_and_the_page_has_not_shown_the_thread(pushing):
    """Per subscription: the clear goes to the browsers the thread's push
    reached, not to one subscribed after it, one whose send failed, or one
    whose page showed the thread since (POST /api/push/seen; here with
    `elsewhere` false, a page the owner may not be at, which clears no
    other browser)."""
    f = pushing
    subscribe(f, MOZ, WNS)
    real = f.push.send_one
    f.push.send_one = lambda sub, payload, urgency="normal": (
        "failed" if sub["endpoint"] == WNS else real(sub, payload, urgency))
    key = owner_says(f, "main", "What is on tomorrow?")
    f.post("main", "Two meetings.", thread_ts=key)
    assert recorded(f, 2) and sorted(f.to) == sorted([FCM, MOZ])
    late = "https://fcm.googleapis.com/fcm/send/made-up-later"
    subscribe(f, late)                                   # after the push: owed nothing
    f.start()
    tag = f"main/{key}"
    seen = {"endpoint": MOZ, "tag": tag, "elsewhere": False}
    status, _h, body = owner(f, "POST", "/api/push/seen", seen)
    assert status == 200 and json.loads(body) == {"ok": True, "owed": True}
    status, _h, body = owner(f, "POST", "/api/push/seen", seen)
    assert status == 200 and json.loads(body) == {"ok": True, "owed": False}
    assert owner(f, "POST", "/api/push/seen", {"endpoint": MOZ})[0] == 400
    time.sleep(0.2)
    assert clears_to(f) == []
    owner_says(f, "main", "Move the first one.", key)
    assert until(lambda: len(clears_to(f)) == 1)
    time.sleep(0.2)
    assert clears_to(f) == [(FCM, {"type": "clear", "tag": tag, "title": "Tacitus replied"})]


@needs_push
def test_a_thread_a_page_shows_is_cleared_on_every_other_browser(pushing):
    """Seen elsewhere: a page that shows the thread (POST /api/push/seen)
    closed the thread's notifications in its own browser, which gets no
    clear, and every other browser the thread's push reached gets one at
    once, as on the owner's reply. A page with push off names no endpoint:
    each browser owed one gets it. The push queued for the thread goes
    too, and a thread that notified nothing gets no clear."""
    f = pushing
    f.push.clear_gap_s = 0                               # the budget has its own test
    subscribe(f, MOZ)
    key = owner_says(f, "main", "What is on tomorrow?")
    f.post("main", "Two meetings.", thread_ts=key)
    assert recorded(f, 2) and sorted(f.to) == sorted([FCM, MOZ])
    f.start()
    tag = f"main/{key}"
    status, _h, body = owner(f, "POST", "/api/push/seen", {"endpoint": MOZ, "tag": tag})
    assert status == 200 and json.loads(body) == {"ok": True, "owed": True}
    assert until(lambda: len(clears_to(f)) == 1)
    assert clears_to(f) == [(FCM, {"type": "clear", "tag": tag, "title": "Tacitus replied"})]
    owner_says(f, "main", "Move the first one.", key)    # cleared already: owed to no one
    # a computer with push off: the tag alone, and every browser the push reached
    other = owner_says(f, "r1", "Status of the draft?")
    f.post("r1", "With the coauthors.", thread_ts=other)
    assert recorded(f, 4) and len(f.sent) == 5           # a push to each, the clear, a push to each
    status, _h, body = owner(f, "POST", "/api/push/seen", {"tag": f"r1/{other}"})
    assert status == 200 and json.loads(body) == {"ok": True, "owed": False}
    assert until(lambda: len(clears_to(f)) == 3)
    assert sorted(to for to, p in clears_to(f)[1:]) == sorted([FCM, MOZ])
    assert {p["tag"] for _to, p in clears_to(f)[1:]} == {f"r1/{other}"}
    # quiet hours: the queued push goes, and nothing showed, so no clear
    f.quiet_until = lambda: time.time() + 3600
    night = owner_says(f, "main", "Anything for Friday?")
    f.post("main", "Nothing booked.", thread_ts=night)
    assert [q["tag"] for q in f.store.push_queued()] == [f"main/{night}"]
    assert owner(f, "POST", "/api/push/seen", {"tag": f"main/{night}"})[0] == 200
    assert f.store.push_queued() == []
    for bad in ({"tag": tag, "endpoint": 7}, {"tag": tag, "elsewhere": "no"}, {"tag": ""}):
        assert owner(f, "POST", "/api/push/seen", bad)[0] == 400
    time.sleep(0.2)
    assert len(clears_to(f)) == 3


@needs_push
def test_a_browser_gets_one_clear_in_ten_minutes_and_twenty_a_day(pushing, caplog):
    f = pushing
    caplog.set_level(logging.INFO, logger="chat.web.push")
    assert (wp.CLEAR_GAP_S, wp.CLEAR_DAY_CAP) == (600.0, 20)
    t0 = time.time()

    def clear_at(at: float, tag: str = "main/t1") -> dict:
        f.store.push_shown(FCM, tag, "Tacitus replied", at)
        return f.push.clear(tag, f.store.push_shown_take(tag), wait=True, now=at)

    assert clear_at(t0)["sent"] == 1
    assert clear_at(t0 + 60, "main/t2") == {"skipped": 1}          # within ten minutes
    assert skipped(caplog) == [{"what": "push clear skipped", "why": "gap", "tag": "main/t2",
                                "host": "fcm.googleapis.com"}]
    for k in range(1, 20):                                          # 20 in the day in all
        assert clear_at(t0 + 601 * k)["sent"] == 1
    assert clear_at(t0 + 601 * 20) == {"skipped": 1}               # past the daily cap
    assert skipped(caplog)[-1]["why"] == "cap"
    assert clear_at(t0 + 86400 + 1)["sent"] == 1                    # the first left the day
    assert len(clears(f)) == 21


@needs_push
def test_safari_gets_no_clear_and_its_notification_waits_for_the_next_push(pushing, caplog):
    """WebKit revokes a subscription after three pushes that show nothing:
    Apple's push service gets no clear. The tag waits as unclosed for the
    phone: the next push to it, in any thread, shows its own notification
    and carries the tag to close, and goes once the service accepts it."""
    f = pushing
    caplog.set_level(logging.INFO, logger="chat.web.push")
    subscribe(f, APPLE)
    assert not wp.takes_clears(APPLE) and wp.takes_clears(FCM) and wp.takes_clears(MOZ)
    key = owner_says(f, "main", "What is on tomorrow?")
    f.post("main", "Two meetings.", thread_ts=key)
    assert recorded(f, 2) and sorted(f.to) == sorted([FCM, APPLE])
    owner_says(f, "main", "Move the first one.", key)
    assert until(lambda: len(clears_to(f)) == 1)
    time.sleep(0.2)
    assert [to for to, _p in clears_to(f)] == [FCM]
    assert skipped(caplog) == [{"what": "push clear skipped", "why": "safari",
                                "tag": f"main/{key}", "host": "web.push.apple.com"}]
    assert f.store.push_shown_take(f"main/{key}") == []            # taken: owed to no one
    assert until(lambda: f.store.push_unclosed(APPLE, 10) == [f"main/{key}"])  # but owed a close
    assert f.store.push_unclosed(FCM, 10) == []
    other = owner_says(f, "r1", "Status of the draft?")
    f.post("r1", "With the coauthors.", thread_ts=other)
    assert until(lambda: len(f.sent) == 5)               # a push to each, the clear, a push to each
    to_apple = [p for to, (p, _u) in zip(f.to, f.sent) if to == APPLE]
    assert [p["tag"] for p in to_apple] == [f"main/{key}", f"r1/{other}"]
    assert to_apple[1]["close"] == [f"main/{key}"]
    assert "close" not in f.sent[-2][0]                  # the computer's: it got its clear
    assert until(lambda: f.store.push_unclosed(APPLE, 10) == [])  # accepted: the record goes


@needs_push
def test_a_clear_past_its_budget_waits_for_the_next_push_or_clear(pushing, caplog):
    """A browser past its clear budget gets no clear either: the tag waits
    as unclosed, and the next push or clear to that browser carries it."""
    f = pushing
    caplog.set_level(logging.INFO, logger="chat.web.push")
    first = owner_says(f, "main", "What is on tomorrow?")
    f.post("main", "Two meetings.", thread_ts=first)
    second = owner_says(f, "main", "Anything for Friday?")
    f.post("main", "Nothing booked.", thread_ts=second)
    assert recorded(f, 2)
    owner_says(f, "main", "Move the first one.", first)
    assert until(lambda: len(clears(f)) == 1)            # sent: a clear still queued would carry it
    owner_says(f, "main", "Book the lab.", second)      # within ten minutes of the first clear
    assert until(lambda: skipped(caplog) and skipped(caplog)[-1]["why"] == "gap")
    assert until(lambda: f.store.push_unclosed(FCM, 10) == [f"main/{second}"])
    third = owner_says(f, "r1", "Status of the draft?")
    f.post("r1", "With the coauthors.", thread_ts=third)
    assert recorded(f, 3) and len(f.sent) == 4
    assert f.sent[-1][0]["tag"] == f"r1/{third}" and f.sent[-1][0]["close"] == [f"main/{second}"]
    assert until(lambda: f.store.push_unclosed(FCM, 10) == [])  # the sender's thread drops it once accepted
    # a clear carries them as well
    f.push.clear_gap_s = 0
    f.store.push_unclosed_add(FCM, "dm/t-left", time.time())
    owner_says(f, "r1", "Thanks.", third)
    assert until(lambda: len(clears(f)) == 2)
    assert clears(f)[1] == {"type": "clear", "tag": f"r1/{third}",
                            "title": "Tacitus replied in ea-atlas", "close": ["dm/t-left"]}
    assert until(lambda: f.store.push_unclosed(FCM, 10) == [])


@needs_push
def test_a_newer_push_under_the_tag_drops_its_record_and_a_failed_send_keeps_them(pushing):
    """A push under a tag the browser owed a close replaces that
    notification: it never carries its own tag, and its acceptance drops
    the record, so no later close reaches the newer notification. A push
    that fails carries nothing away, and a clear that fails leaves its tag
    unclosed."""
    f = pushing
    subscribe(f, APPLE)
    key = owner_says(f, "main", "What is on tomorrow?")
    now = time.time()
    f.store.push_unclosed_add(APPLE, f"main/{key}", now - 60)
    f.store.push_unclosed_add(APPLE, "dm/t-other", now - 30)
    f.post("main", "Two meetings.", thread_ts=key)
    assert until(lambda: APPLE in f.to)
    (payload,) = [p for to, (p, _u) in zip(f.to, f.sent) if to == APPLE]
    assert payload["tag"] == f"main/{key}" and payload["close"] == ["dm/t-other"]
    # the sender's thread drops the records once the push is accepted
    assert until(lambda: f.store.push_unclosed(APPLE, 10) == [])
    f.store.push_unclosed_add(APPLE, "dm/t-other", time.time())
    f.push.send_one = lambda sub, payload, urgency="normal": "failed"
    assert f.push.send_all(f.push.payload("Tacitus", "Moved.", "", "r1/t9"))["failed"] == 2
    assert f.store.push_unclosed(APPLE, 10) == ["dm/t-other"]
    clear = json.dumps({"type": "clear", "tag": "main/t8", "title": "Tacitus"}).encode()
    assert f.push.send_all(clear, only=frozenset({FCM}))["failed"] == 1
    assert f.store.push_unclosed(FCM, 10) == ["main/t8"]


@needs_push
def test_the_apps_sweep_takes_the_tags_and_a_gone_subscription_takes_its_own(pushing):
    """POST /api/push/unclosed: the app, as it opens, takes the tags owed a
    close in its browser, newest first, and closes them; the bot drops
    what it answered. A page that shows a thread owes its tag no close. A
    subscription that goes takes its records, and none is kept for an
    endpoint that is no subscription."""
    f = pushing
    subscribe(f, APPLE)
    f.start()
    now = time.time()
    f.store.push_unclosed_add(APPLE, "main/t1", now - 10)
    f.store.push_unclosed_add(APPLE, "dm/t2", now)
    f.store.push_unclosed_add(FCM, "main/t3", now)
    stranger = "https://fcm.googleapis.com/fcm/send/made-up-unknown"
    f.store.push_unclosed_add(stranger, "main/t4", now)
    status, _h, body = owner(f, "POST", "/api/push/unclosed", {"endpoint": APPLE})
    assert status == 200 and json.loads(body) == {"ok": True, "tags": ["dm/t2", "main/t1"]}
    assert json.loads(owner(f, "POST", "/api/push/unclosed", {"endpoint": APPLE})[2])["tags"] == []
    assert owner(f, "POST", "/api/push/unclosed", {})[0] == 400
    assert f.store.push_unclosed(stranger, 10) == []
    owner(f, "POST", "/api/push/seen", {"endpoint": FCM, "tag": "main/t3", "elsewhere": False})
    assert f.store.push_unclosed(FCM, 10) == []
    f.store.push_unclosed_add(APPLE, "main/t5", now)
    assert f.store.push_unsubscribe(APPLE)
    subscribe(f, APPLE)                                  # the same browser again: nothing kept
    assert f.store.push_unclosed(APPLE, 10) == []
    f.store.push_unclosed_add(APPLE, "main/t6", now - wp.UNCLOSED_KEEP_S - 1)
    assert f.store.push_unclosed(APPLE, 10) == []        # too old to close


# a clear while a push is on its way


class Slow:
    """A push service that takes the notifications to `endpoint` only when
    the test says `go`; `began` is set while one waits there."""

    def __init__(self, f, endpoint: str) -> None:
        self.began, self.go = threading.Event(), threading.Event()
        real = f.push.send_one

        def send_one(sub, payload, urgency="normal"):
            if sub["endpoint"] == endpoint and json.loads(payload).get("type") != "clear":
                self.began.set()
                assert self.go.wait(10)
            return real(sub, payload, urgency)
        f.push.send_one = send_one


def idle(f) -> bool:
    """Wait until no push is on its way and nothing is left to send."""
    return until(lambda: not f.push._on_way and f.push._jobs.empty())


def went(f) -> list[tuple[str, str, str]]:
    """(endpoint, "clear" or "push", tag) of each send, in order."""
    return [(to, "clear" if p.get("type") == "clear" else "push", p["tag"])
            for to, (p, _u) in zip(f.to, f.sent)]


@needs_push
def test_an_answer_while_the_push_is_sent_leads_to_one_clear_after_it(pushing):
    """The later answer of the bot in the thread, made while the first push
    is still on its way, goes after that clear and keeps its notification."""
    f = pushing
    slow = Slow(f, FCM)
    key = owner_says(f, "main", "What is on tomorrow?")
    tag = f"main/{key}"
    f.post("main", "Two meetings.", thread_ts=key)
    assert slow.began.wait(5)
    owner_says(f, "main", "Move the first one.", key)
    f.push._last.clear()                                 # past the thread's two minutes
    f.post("main", "Moved.", thread_ts=key)
    assert f.sent == []                                  # nothing before the push itself
    slow.go.set()
    assert recorded(f, 2) and idle(f)
    assert went(f) == [(FCM, "push", tag), (FCM, "clear", tag), (FCM, "push", tag)]
    assert shown(f)[1]["body"] == "Moved."
    assert [r["title"] for r in f.store.push_shown_take(tag)] == ["Tacitus replied"]  # still shows


@needs_push
def test_an_answer_before_the_send_begins_stops_the_push_and_frees_its_window(pushing):
    """The worker is busy with another thread's push: the one behind it
    never goes, no clear goes, and the next answer pushes at once, posted
    while the worker is still busy or later."""
    f = pushing
    slow = Slow(f, FCM)
    busy = owner_says(f, "r1", "Status of the draft?")
    f.post("r1", "With the coauthors.", thread_ts=busy)
    assert slow.began.wait(5)
    key = owner_says(f, "main", "What is on tomorrow?")
    f.post("main", "Two meetings.", thread_ts=key)
    owner_says(f, "main", "Move the first one.", key)
    f.post("main", "Moved.", thread_ts=key)
    owner_says(f, "main", "And the second one.", key)
    slow.go.set()
    assert idle(f)
    assert went(f) == [(FCM, "push", f"r1/{busy}")]
    f.post("main", "Moved both.", thread_ts=key)
    assert recorded(f, 2) and idle(f)
    slow.began.clear(), slow.go.clear()
    f.post("r1", "They answered.", thread_ts=owner_says(f, "r1", "Any news?"))
    assert slow.began.wait(5)
    key = owner_says(f, "main", "What is on Friday?")
    f.post("main", "One meeting.", thread_ts=key)
    owner_says(f, "main", "Cancel it.", key)
    f.post("main", "Cancelled.", thread_ts=key)          # the worker is still busy
    slow.go.set()
    assert recorded(f, 4) and idle(f)
    assert [p["body"] for p in shown(f)] == ["With the coauthors.", "Moved both.",
                                             "They answered.", "Cancelled."]
    assert clears(f) == []


@needs_push
def test_a_card_settled_after_its_replacement_leaves_the_new_card_s_push(pushing):
    """A new card is posted and the one it replaces is settled right after
    it, in one conversation: the new card's push goes and is not cleared.
    A settled card still stops its own push and an earlier one's."""
    f = pushing
    key = owner_says(f, "main", "Draft the reply.")
    old = f.post_card("main", card(), thread_ts=key)
    assert recorded(f, 1)
    owner_says(f, "main", "Make it shorter.", key)
    assert until(lambda: len(clears(f)) == 1) and idle(f)
    f.push._last.clear()                                 # past the thread's two minutes
    slow = Slow(f, FCM)
    new = f.post_card("main", card(), thread_ts=key)
    assert slow.began.wait(5)
    assert f.replace_card_with_status(old, ":pencil2: Revised.")
    slow.go.set()
    assert recorded(f, 2) and idle(f)
    assert [kind for _to, kind, _tag in went(f)] == ["push", "clear", "push"]
    assert f.store.push_shown_open(FCM, f"main/{key}")
    seq = f.store.message("main", new.id)["seq"]
    for at, stopped in ((seq - 1, True), (seq, True), (seq + 1, False), (None, True)):
        way = f.push._begin(f.push.payload("A card to tap", "", "", f"main/{key}"), seq=at)
        f.push.cleared(f"main/{key}", seq)
        assert way.cleared is stopped
        f.push._end(way)


@needs_push
@pytest.mark.parametrize("both", [False, True], ids=["the old one", "both"])
@pytest.mark.parametrize("queued", [False, True], ids=["being sent", "in the queue"])
def test_a_replacement_inside_the_window_keeps_the_push_on_its_way(pushing, queued, both):
    """The new card gets no push of its own (two minutes), so the old
    card's push, still on its way, stands for it when the old one settles.
    When the new card settles too, that push is stopped or cleared."""
    f = pushing
    slow = Slow(f, FCM)
    if queued:                                           # the worker is busy with another thread
        f.post("r1", "Sent.", thread_ts=owner_says(f, "r1", "Send it."))
        assert slow.began.wait(5)
    key = owner_says(f, "main", "Draft the reply.")
    old = f.post_card("main", card(), thread_ts=key)
    assert slow.began.wait(5)
    new = f.post_card("main", card(), thread_ts=key)
    assert f.replace_card_with_status(old, ":pencil2: Revised.")
    if both:
        assert f.replace_card_with_status(new, ":white_check_mark: Sent.")
    slow.go.set()
    assert idle(f)
    want = ["push"] if not both else [] if queued else ["push", "clear"]
    assert [kind for _to, kind, tag in went(f) if tag == f"main/{key}"] == want
    assert f.store.push_shown_open(FCM, f"main/{key}") is not both


@needs_push
def test_the_window_is_given_back_only_when_no_browser_was_sent_to(pushing):
    """An answer after the send began keeps the thread's two minutes; one
    noted just before the worker's own check gives them back."""
    f = pushing
    slow = Slow(f, FCM)
    key = owner_says(f, "main", "What is on tomorrow?")
    f.post("main", "Two meetings.", thread_ts=key)
    assert slow.began.wait(5)
    owner_says(f, "main", "Move the first one.", key)
    f.post("main", "Moved.", thread_ts=key)
    slow.go.set()
    assert idle(f)
    f.post("main", "Anything else?", thread_ts=key)
    assert idle(f)
    assert [kind for _to, kind, _tag in went(f)] == ["push", "clear"]
    slot = ("r1/k", False, time.time())
    f.push._last[slot[:2]] = slot[2]
    way = f.push._begin(f.push.payload("Tacitus replied", "", "", "r1/k"), slot, 1)
    way.cleared = True
    assert f.push.send_all(f.push.payload("Tacitus replied", "", "", "r1/k"), way=way)["sent"] == 0
    assert slot[:2] not in f.push._last


@needs_push
def test_the_owner_s_reply_leaves_the_push_of_a_later_message(pushing):
    f = pushing
    reply = row(f, "main", "owner", "What is on tomorrow?")
    tag = f"main/{reply['thread_key']}"
    before, after = (f.push._begin(f.push.payload("Tacitus replied", "", "", tag), seq=reply["seq"] + d)
                     for d in (-1, 1))
    f._owner_wrote(reply)
    assert (before.cleared, after.cleared) == (True, False)


@needs_push
def test_a_clear_between_two_browsers_stops_the_second_and_clears_the_first(pushing):
    f = pushing
    subscribe(f, MOZ, WNS)
    slow = Slow(f, MOZ)
    order = [s["endpoint"] for s in f.store.push_subscriptions()]
    assert order == [FCM, MOZ, WNS]
    key = owner_says(f, "main", "What is on tomorrow?")
    tag = f"main/{key}"
    f.post("main", "Two meetings.", thread_ts=key)
    assert slow.began.wait(5) and recorded(f, 1)
    owner_says(f, "main", "Move the first one.", key)
    slow.go.set()
    assert until(lambda: len(clears(f)) == 2) and idle(f)
    # the slow one gets its clear right after its push, the last one nothing
    assert went(f) == [(FCM, "push", tag), (MOZ, "push", tag), (MOZ, "clear", tag),
                       (FCM, "clear", tag)]
    assert f.store.push_shown_take(tag) == []


@needs_push
def test_a_clear_of_a_push_on_its_way_keeps_the_budget_and_spares_the_iphone(pushing, caplog):
    """Apple's push service gets no clear, and a browser past its budget
    none either: the tag waits as unclosed for both."""
    f = pushing
    caplog.set_level(logging.INFO, logger="chat.web.push")
    assert f.store.push_clear_slot(FCM, time.time(), wp.CLEAR_GAP_S, wp.CLEAR_DAY_CAP) == ""
    for endpoint, why in ((FCM, "gap"), (APPLE, "safari")):
        if endpoint == APPLE:
            f.store.push_unsubscribe(FCM)
            subscribe(f, APPLE)
        slow = Slow(f, endpoint)
        key = owner_says(f, "main", "What is on tomorrow?")
        f.post("main", f"Two meetings ({why}).", thread_ts=key)     # one text pushes once
        assert slow.began.wait(5)
        owner_says(f, "main", "Move the first one.", key)
        slow.go.set()
        assert until(lambda: f.store.push_unclosed(endpoint, 10) == [f"main/{key}"])
        assert skipped(caplog)[-1]["why"] == why
    assert idle(f) and clears(f) == []


@needs_push
def test_a_page_that_shows_the_thread_during_the_send_gets_the_clear_too(pushing):
    """The page closes its notifications when it reports the thread, before
    this one arrives, so its browser gets the clear as well, with or
    without an answer of the owner's."""
    f = pushing
    f.push.clear_gap_s = 0                               # the budget has its own test
    for n, answered in enumerate((False, True), start=1):
        slow = Slow(f, FCM)
        key = owner_says(f, "main", "What is on tomorrow?")
        f.post("main", f"{n} meetings.", thread_ts=key)  # one text pushes once
        assert slow.began.wait(5)
        if answered:
            owner_says(f, "main", "Move the first one.", key)
        f.web_seen(f"main/{key}", FCM)
        slow.go.set()
        assert until(lambda: len(clears(f)) == n) and idle(f)


@needs_push
def test_a_clear_while_the_worker_claims_a_due_push_stops_it(pushing):
    """The push is then off the store's queue and not yet noted as on its
    way. The clear of another thread leaves it alone, and a claim that
    fails ends the wait for clears."""
    f = pushing
    f.quiet_until = lambda: time.time() + 3600
    keys = []
    for text in ("Anything for tomorrow?", "Anything for Friday?"):
        keys.append(owner_says(f, "main", text))
        f.post("main", "Nothing booked.", thread_ts=keys[-1])
    claim = f.store.push_claim_due

    def claimed_then_answered(now):
        rows = claim(now)
        owner_says(f, "main", "Book the lab for 10.", keys[0])
        return rows
    f.store.push_claim_due = claimed_then_answered
    for payload, urgency, way in f.push._due(time.time() + 7200 - f.push.ttl):
        f.push._send_logged(payload, urgency, way=way)
    assert went(f) == [(FCM, "push", f"main/{keys[1]}")]

    def unreadable(now):
        raise OSError("made up")
    f.store.push_claim_due = unreadable
    assert f.push._due(time.time()) == []
    assert f.push._claim_clears is None and f.push._on_way == {}


@needs_push
def test_a_clear_sent_after_a_newer_push_leaves_its_notification(pushing):
    """A due push goes ahead of the worker's queue: a clear made before it
    and sent after it would close the newer notification."""
    f = pushing
    f.store.push_shown(FCM, "main/t1", "Tacitus replied", time.time())
    owed = f.store.push_shown_take("main/t1")
    f.push.send_all(f.push.payload("Tacitus replied", "Moved.", "", "main/t1"))
    f.push.clear("main/t1", owed, wait=True)
    assert went(f) == [(FCM, "push", "main/t1")]
    assert f.store.push_shown_open(FCM, "main/t1")


@needs_push
def test_a_store_error_in_a_send_loses_no_clear(pushing):
    """The two reads and writes beside the record fail: the clears still go
    to every browser, and a push that went is still recorded."""
    f = pushing
    subscribe(f, MOZ, WNS)

    def broken(*_a, **_kw):
        raise sqlite3.OperationalError("made up")
    f.store.push_unclosed_drop = f.store.push_shown_open = broken
    f.push.send_all(f.push.payload("Tacitus replied", "Moved.", "", "main/t1"))
    f.push.clear("main/t1", f.store.push_shown_take("main/t1"), wait=True)
    assert [to for to, kind, _tag in went(f) if kind == "clear"] == [FCM, MOZ, WNS]


@needs_push
def test_clears_leave_nothing_in_the_pusher_s_memory(pushing):
    """A clear is noted on the pushes on their way alone, so no list of
    cleared threads grows, and a failed send leaves no note."""
    f = pushing
    for k in range(50):
        f.push.cleared(f"main/t{k}")
    f.push.send_one = lambda sub, payload, urgency="normal": 1 / 0
    with pytest.raises(ZeroDivisionError):
        f.push.send_all(f.push.payload("Tacitus", "Moved.", "", "main/t1"))
    assert f.push._on_way == {} and f.push._claim_clears is None


@needs_push
def test_an_owner_reply_clears_the_alert_its_conversation_carries(pushing, caplog):
    """A scheduled alert on the web chat alone: the bot posts its text in the
    DM when due (post_due, no push of its own) and the worker sends the
    alert's push under `alert:<id>`, which names no conversation. The
    owner's reply in that DM conversation clears it too, by each browser's
    rules (none to Apple's push service); an alert whose text the
    conversation does not carry stays."""
    f = pushing
    caplog.set_level(logging.INFO, logger="chat.web.push")
    subscribe(f, APPLE)
    text = ":rotating_light: In 15 minutes, at 10:00 am MT: *Tickets*\nLedger `tix`."
    other = ":rotating_light: The registration page changed"
    assert pol.is_alert_tag("alert:tix") and pol.is_alert_tag("watch:reg")
    assert not pol.is_alert_tag("dm/t1")
    assert "queued_for" in f.notify("Tacitus", text, f.app_url(), "alert:tix", urgency="high",
                                    at=time.time() + 60, wait=True, dedupe=True)
    assert f.notify("Tacitus", other, f.app_url(), "watch:reg", urgency="high", wait=True,
                    dedupe=True)["sent"] == 2
    f.schedule_post("dm", text, time.time() - 1)
    assert f.post_due() == 1
    (due,) = f.store.push_claim_due(time.time() + 120)  # the worker, at the alert's moment
    f.push.send_all(due["payload"].encode("utf-8"), due["urgency"])
    assert {p["tag"] for p, _u in f.sent} == {"alert:tix", "watch:reg"}
    (dm,) = [t for t in f.store.threads("dm") if "Tickets" in t["text"]]
    owner_says(f, "main", "A conversation the alerts are not in.")
    owner_says(f, "dm", "Bought them.", dm["thread_key"])
    assert until(lambda: len(clears_to(f)) == 1)
    time.sleep(0.2)
    assert clears_to(f) == [(FCM, {"type": "clear", "tag": "alert:tix", "title": "Tacitus"})]
    assert skipped(caplog) == [{"what": "push clear skipped", "why": "safari", "tag": "alert:tix",
                                "host": "web.push.apple.com"}]
    assert f.store.alerts_shown() == [("watch:reg", pol.fingerprint("Tacitus", other))]
    assert f.store.push_queued() == []


@needs_push
def test_a_settled_card_clears_its_notifications_once(pushing):
    """A card that becomes a status line (the owner pressed Send, or the
    bot retired it) clears the notification its push left, under the
    card's thread's tag. A later change of the status clears nothing, so a
    card the bot posts in the thread meanwhile keeps its notification."""
    f = pushing
    f.push.clear_gap_s = 0                               # the budget has its own test
    ref = f.post_card("dm", card())
    assert recorded(f, 1)
    tag = f"dm/{ref.thread_key}"
    assert f.sent[0][0]["tag"] == tag
    assert f.replace_card_with_status(ref, ":hourglass_flowing_sand: Sending...")
    assert until(lambda: clears(f) == [{"type": "clear", "tag": tag, "title": "A card to tap"}])
    f.push._last = {k: t - 121 for k, t in f.push._last.items()}   # past the thread's two minutes
    f.post_card("dm", card(), thread_ts=ref.thread_key)
    assert recorded(f, 2)
    assert f.replace_card_with_status(ref, ":x: Not sent.")
    assert not f.replace_card_with_status(MessageRef("dm", "no-such-card", "no-such-card"), "Sent.")
    time.sleep(0.2)
    assert len(clears(f)) == 1


@needs_push
def test_marking_a_thread_done_clears_its_notifications(pushing):
    """The owner's Mark done (POST /api/threads/<channel>/<key>/state), on
    any device, clears the thread's notifications everywhere; Waiting and
    Needs me do not."""
    f = pushing
    key = owner_says(f, "main", "What is on tomorrow?")
    f.post("main", "Two meetings.", thread_ts=key)
    assert recorded(f, 1)
    f.start()
    for state in ("waiting", "needs_you"):
        assert owner(f, "POST", f"/api/threads/main/{key}/state", {"state": state})[0] == 200
    time.sleep(0.2)
    assert clears(f) == []
    assert owner(f, "POST", f"/api/threads/main/{key}/state", {"state": "done"})[0] == 200
    assert until(lambda: clears(f) == [{"type": "clear", "tag": f"main/{key}",
                                        "title": "Tacitus replied"}])


@needs_push
def test_a_mirrored_owner_reply_clears_like_one_from_the_app(tmp_path):
    """Shadow mode: the owner answers on the primary, the composite mirrors
    the message, and the phone's notification for the thread goes."""
    f = pushing_fe(tmp_path)
    f.inbound = lambda ev: None
    try:
        f.mirror_channel("stream:7", "ea-dm", "dm")
        key = "stream:7:topic:lock"
        f.mirror_card(MessageRef("stream:7", "1001", key, time.time()), card())
        assert recorded(f, 1)
        f.mirror_post(MessageRef("stream:7", "900", key, time.time() - 60), "older", "owner",
                      quiet=True)                        # history: no clear
        f.mirror_post(MessageRef("stream:7", "1002", key, time.time()), "Sent it myself.",
                      "owner")
        assert until(lambda: clears(f) == [{"type": "clear", "tag": f"stream:7/{key}",
                                            "title": "A card to tap"}])
    finally:
        f.stop()


@needs_push
def test_a_card_settled_on_the_primary_clears_like_one_settled_here(tmp_path):
    """Shadow mode: the owner presses Send on the primary (or here, which
    the composite carries there), the composite mirrors the status line,
    and the phone's notification for the card goes. The same status again,
    or a status for a card this store never held, clears nothing."""
    f = pushing_fe(tmp_path)
    f.inbound = lambda ev: None
    try:
        f.mirror_channel("stream:7", "ea-dm", "dm")
        key = "stream:7:topic:lock"
        ref = MessageRef("stream:7", "1001", key, time.time())
        f.mirror_card(ref, card())
        assert recorded(f, 1)
        f.mirror_card_status(ref, ":white_check_mark: Sent.")
        assert until(lambda: clears(f) == [{"type": "clear", "tag": f"stream:7/{key}",
                                            "title": "A card to tap"}])
        f.mirror_card_status(ref, ":white_check_mark: Sent.")
        f.mirror_card_status(MessageRef("stream:7", "1003", "stream:7:topic:other", time.time()),
                             ":white_check_mark: Sent.")
        time.sleep(0.2)
        assert len(clears(f)) == 1
    finally:
        f.stop()


def test_a_mirrored_owner_message_runs_the_state_rules_at_once(tmp_path):
    """The rules read the store's event log, so a message the composite
    mirrors from the primary moves the thread's state as one typed in the
    web app does: a failed turn needs the owner, the next message is work."""
    f = make(tmp_path)
    f.inbound = lambda ev: None
    try:
        ts = f.enable_thread_state()
        f.mirror_channel("stream:9", "ea", "main")
        key = "stream:9:topic:room booking"
        ts.changed()                                      # the first call takes the log's end
        f.mirror_post(MessageRef("stream:9", "101", key, time.time()), "Book the room.", "owner")
        f.mirror_reaction("stream:9", "101", "x", True)   # the turn failed
        assert ts.changed() == 1
        assert f.store.thread_state("stream:9", key)["state"] == "needs_you"
        f.mirror_post(MessageRef("stream:9", "102", key, time.time()), "Try again.", "owner")
        assert ts.changed() == 1
        row = f.store.thread_state("stream:9", key)
        assert (row["state"], row["by"]) == ("working", "rule")
    finally:
        f.stop()


# the wiring: the chat package's quiet hours and the notifier's posts


def test_the_chat_package_gives_the_web_chat_the_owners_quiet_hours(tmp_path, monkeypatch):
    end = datetime(2026, 11, 2, 14, 30, tzinfo=timezone.utc)
    monkeypatch.setitem(sys.modules, "quiet_hours", SimpleNamespace(quiet_end=lambda: end))
    assert chat_pkg.quiet_until() == end.timestamp()
    monkeypatch.setitem(sys.modules, "quiet_hours", SimpleNamespace(quiet_end=lambda: None))
    assert chat_pkg.quiet_until() is None
    monkeypatch.setitem(sys.modules, "quiet_hours", SimpleNamespace())
    assert chat_pkg.quiet_until() is None                  # unread: the push goes now
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "ea-config.json").write_text(json.dumps({"chat": {
        "frontend": "slack", "shadow": "web",
        "web": {"store_path": str(tmp_path / "priv" / "webchat.sqlite")}}}))
    fe = chat_pkg.load_web_frontend(ea_dir=tmp_path)
    assert fe.quiet_until is chat_pkg.quiet_until


@pytest.fixture
def web_alone(tmp_path, monkeypatch):
    """The web chat alone in the owner-private chat.json, an owner process,
    quiet hours off, and every push the front ends ask for recorded."""
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setenv("EA_DIR", str(tmp_path / "ea"))
    cfg = tmp_path / "ea-config.json"
    cfg.write_text("{}")
    monkeypatch.setattr(ea_config, "CONFIG_FILE", cfg)
    monkeypatch.setattr(chat_pkg.owner_trust, "is_owner_process", lambda: True)
    monkeypatch.setattr(chat_notify, "_ROOM_FE", [])
    monkeypatch.setitem(sys.modules, "quiet_hours", SimpleNamespace(
        should_defer=lambda priority: False, defer=lambda *a: None, quiet_end=lambda: None))
    (priv / "chat.json").write_text(json.dumps({"frontend": "web", "web": {"port": 0}}))
    (priv / "chat.json").chmod(0o600)
    pushed: list = []
    monkeypatch.setattr(wp, "AVAILABLE", True)
    monkeypatch.setattr(WebFrontend, "notify", lambda self, title, body="", url="", tag="", **kw:
                        pushed.append((title, body, tag, kw)) or {"queued": True})
    return pushed


def test_the_notifiers_briefing_and_direct_message_push_and_a_digest_does_not(web_alone):
    pushed = web_alone
    assert chat_notify.post("ea-assistant", BRIEFING)
    ((title, body, tag, kw),) = pushed
    assert (title, body, tag.split("/")[0]) == ("Your morning briefing is ready", "", "main")
    assert kw == {"urgency": "normal", "wait": True, "dedupe": True, "seq": 1}
    assert chat_notify.post("ea-assistant", ":clipboard: *Weekly audit*\nAll green.")
    assert chat_notify.post("mail-digest", "*Kept* mail")
    assert len(pushed) == 1
    assert direct.send_direct("Tickets go on sale at 10:00.", direct.frontend()) == \
        {"posted": True}
    assert pushed[1][0:2] == ("Tacitus", "Tickets go on sale at 10:00.")
    assert pushed[1][2].startswith("dm/") and pushed[1][3]["urgency"] == "high"
