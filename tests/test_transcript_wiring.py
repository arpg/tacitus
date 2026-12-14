"""The bot's hook into the watched transcript folders, end to end
(preprocessor/chatbot/transcripts.py, docs/transcripts.md): the minute step
offers a new transcript once, after its quiet minute; Import files it
through the dropped file's path (preprocessor/chatbot/file_drop.py) with its
receipt in the card's thread; Skip is remembered; with automatic import on
there is no card. The owner's pass, the offers, the reading, the project
match and the project store are real, in a scratch EA tree; the front end
and the turn are fakes. Every folder, file, name and meeting here is made
up."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import types
from datetime import timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "preprocessor"))
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import transcript_offer as to  # noqa: E402
import transcript_watch as tw  # noqa: E402
from preprocessor import project_store as ps  # noqa: E402
from preprocessor.chat.types import ActionEvent, MessageRef  # noqa: E402
import bot_source  # noqa: E402
bot_source.bind_private_state()  # a part these import makes a store's path as it loads
from preprocessor.chatbot import file_drop as fd  # noqa: E402
from preprocessor.chatbot import transcripts as tp  # noqa: E402

STORE = str(ROOT / "preprocessor" / "project_store.py")
UTC = timezone.utc
MEETING = "GMT20261204-210012_Recording.transcript.vtt"

VTT = """WEBVTT

00:00:01.000 --> 00:00:04.000
Ana Ruiz: Good morning. The boat dates first.

00:00:04.500 --> 00:00:09.000
<v Ben Okafor>We agreed on the week of the 14th.</v>

00:00:09.500 --> 00:00:14.000
Ana Ruiz: Good. Pat, can you send the permit form by Friday?

00:00:14.500 --> 00:00:20.000
Cy Parker: I will book the crew.

00:20:00.000 --> 00:20:05.000
Pat Owner: Yes, I will send it.
"""


class Front:
    """The front end as the two parts use it: posts, cards, reactions."""

    def __init__(self):
        self.posts, self.cards, self.reacts, self.n = [], [], [], 0

    def _ref(self, channel, thread_ts):
        self.n += 1
        mid = f"m{self.n}"
        return MessageRef(channel, mid, thread_ts or mid)

    def post(self, channel, text, thread_ts=None, **kw):
        ref = self._ref(channel, thread_ts)
        self.posts.append({"channel": channel, "thread": thread_ts, "text": text, "ref": ref})
        return ref

    def post_card(self, channel, card, thread_ts=None):
        ref = self._ref(channel, thread_ts)
        self.cards.append({"channel": channel, "thread": thread_ts, "card": card, "ref": ref})
        return ref

    def react(self, channel, ts, name):
        self.reacts.append((ts, name))
        return True

    def mention(self, cid):
        return f"#room-{cid}"


class Now:
    """A worker that runs at once, so a test reads what it did."""

    def __init__(self, target, args=(), kwargs=None, **kw):
        self.target, self.args, self.kwargs = target, args, kwargs or {}

    def start(self):
        self.target(*self.args, **self.kwargs)


@pytest.fixture
def bot(tmp_path, monkeypatch):
    """The owner's process with the bot's two parts bound to a fake front end."""
    ea = tmp_path / "ea"
    (ea / "state").mkdir(parents=True)
    (ea / "config").mkdir()
    (ea / "config" / "user-profile.json").write_text(json.dumps({"name": "Pat Owner"}))
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    home = tmp_path / "home"
    folder = home / "Meetings" / "Recorder"
    folder.mkdir(parents=True)
    monkeypatch.setenv("EA_DIR", str(ea))
    monkeypatch.setenv("EA_PRIVATE_DIR", str(private))
    monkeypatch.setattr(tw, "_owner", lambda: True)
    monkeypatch.setattr(tw._owner_trust, "owner_home", lambda: home)
    monkeypatch.setattr(tw._owner_trust, "resident_roots", lambda *a: (ea.resolve(),))
    monkeypatch.setattr(tw, "SYSTEM_ROOTS", ("/etc", "/usr"))
    monkeypatch.setattr(tw, "_zone", lambda: UTC)
    monkeypatch.setattr(to, "_zone", lambda: UTC)
    clock = {"now": time.time()}
    monkeypatch.setattr(tw, "_now", lambda: clock["now"])
    events = [{"subject": "Sensor review", "start": {"dateTime": "2026-12-04T21:00:00", "timeZone": "UTC"},
               "end": {"dateTime": "2026-12-04T21:45:00", "timeZone": "UTC"}}]
    monkeypatch.setattr(tw, "_calendar_events", lambda lo, hi: events)

    monkeypatch.setattr(ps, "DB_PATH", ea / "state" / "obligations-ledger.db")

    def store(*argv):
        out = subprocess.run([sys.executable, STORE, *argv], capture_output=True, text=True,
                             env=dict(os.environ, EA_DIR=str(ea)))
        assert out.returncode == 0, out.stdout + out.stderr
    store("add-project", "--id", "harbor-survey", "--name", "Harbor survey", "--domain", "work")
    store("add-project", "--id", "lab-move", "--name", "Lab move", "--domain", "work")
    for email, name, project in [("ana.ruiz@example.edu", "Ana Ruiz", "harbor-survey"),
                                 ("ben.okafor@example.edu", "Ben Okafor", "harbor-survey"),
                                 ("cy.parker@example.edu", "Cy Parker", "harbor-survey"),
                                 ("owner@example.edu", "Pat Owner", "lab-move")]:
        store("add-person", "--email", email, "--name", name)
        store("link-person", "--project", project, "--email", email)

    front, turns, status = Front(), [], []

    def turn(*a):  # the turn ends at once and lets its message go, as the real one does
        turns.append(a)
        with fd._active_lock:
            fd._active_threads.discard(a[2])

    def replace(channel, mid, text):
        status.append((channel, mid, text))

    workers = types.SimpleNamespace(Thread=Now, Lock=threading.Lock)
    # The file-drop part, bound as the bot binds it.
    monkeypatch.setattr(fd, "FRONTEND", front)
    monkeypatch.setattr(fd, "EA_DIR", ea)
    monkeypatch.setattr(fd, "EA_BOT_SCRIPT_DIR", Path("/home/resident/ea-system"))
    monkeypatch.setattr(fd, "_resident_text", lambda p: Path(p).read_text() if Path(p).exists() else None)
    monkeypatch.setattr(fd, "_rooms_on", lambda: False)
    monkeypatch.setattr(fd, "_channel_scope", lambda cid: None)
    monkeypatch.setattr(fd, "_swap_reaction", lambda *a: None)
    monkeypatch.setattr(fd, "_replace_buttons_with_status", replace)
    monkeypatch.setattr(fd, "_post_card", lambda ch, card, thread_ts=None: front.post_card(ch, card, thread_ts))
    monkeypatch.setattr(fd, "_filedrop_resident", lambda: None)
    monkeypatch.setattr(fd, "handle_message_async", turn)
    monkeypatch.setattr(fd, "threading", workers)
    # This part, bound as the bot binds it.
    monkeypatch.setattr(tp, "FRONTEND", front)
    monkeypatch.setattr(tp, "CHANNEL_ID", "C-main")
    monkeypatch.setattr(tp, "_replace_buttons_with_status", replace)
    monkeypatch.setattr(tp, "_post_card", lambda ch, card, thread_ts=None: front.post_card(ch, card, thread_ts))
    monkeypatch.setattr(tp, "handle_message_async", turn)
    monkeypatch.setattr(tp, "threading", workers)

    def put(name: str, text: str = VTT) -> Path:
        """A file just written: the pass's clock stands at its change time."""
        p = folder / name
        p.write_text(text)
        clock["now"] = max(clock["now"], os.stat(p).st_ctime)
        return p

    def later(seconds: float) -> None:
        clock["now"] += seconds

    return types.SimpleNamespace(ea=ea, folder=folder, front=front, turns=turns, status=status,
                                 put=put, later=later, clock=clock)


def _offer_cards(bot):
    return [c for c in bot.front.cards if c["card"].kind == "transcript"]


def _press(bot, card, which: str):
    action = next(a for a in card["card"].actions if a.id == f"transcript_{which}")
    tp.transcripts_press(ActionEvent(action_id=action.id, user_id="owner", card=card["ref"],
                                     value=action.value), which)


def test_with_no_folder_named_the_minute_does_nothing(bot):
    assert tp.transcripts_tick()
    assert not tw.bot_alive(bot.clock["now"])
    assert bot.front.posts == [] and bot.front.cards == []


def test_a_new_transcript_is_offered_once_after_its_quiet_minute_and_import_files_it(bot):
    tw.add_folder(str(bot.folder))
    bot.put(MEETING)
    tp.transcripts_tick()                                    # just written: it waits
    assert bot.front.cards == [] and bot.front.posts == [] and tw.bot_alive(bot.clock["now"])
    bot.later(61)
    tp.transcripts_tick()
    (offer,) = _offer_cards(bot)
    card = offer["card"]
    assert (offer["channel"], offer["thread"]) == ("C-main", None)  # its own conversation
    assert card.title == ":page_facing_up: *Meeting transcript*"
    assert ("Event", "Sensor review") in [(f.label, f.value) for f in card.fields]
    assert [(a.id, a.label) for a in card.actions] == [("transcript_import", "Import"),
                                                      ("transcript_skip", "Skip")]
    for a in card.actions:
        assert set(a.value) == {"batch", "offers"}         # never a ledger row
    assert card.block_id == f"transcript_{card.actions[0].value['batch']}"
    assert "Ref: tr" in card.fallback_text
    bot.later(61)
    tp.transcripts_tick()
    assert len(_offer_cards(bot)) == 1                       # offered once

    _press(bot, offer, "import")
    ref = offer["ref"]
    assert [s[2] for s in bot.status] == [tp.TRANSCRIPTS_BUSY, ":white_check_mark: Imported."]
    assert {s[1] for s in bot.status} == {ref.id}
    (row,) = ps.list_files(ps._get_db())
    (o,) = to.read_index(bot.ea).values()
    assert row["path"] == o["drop_copy"] == o["copy"]        # a .vtt goes to the filing as it is
    assert (row["project_id"], row["how"], row["kind"]) == ("harbor-survey", "match", "transcript")
    (receipt,) = [c for c in bot.front.cards if c["card"].kind == fd.FILEDROP_FILED_CARD]
    assert (receipt["channel"], receipt["thread"]) == ("C-main", ref.thread_key)
    assert MEETING in receipt["card"].title and "Harbor survey" in receipt["card"].title
    ((channel, key, _ts, prompt, user, is_reply),) = bot.turns
    assert (channel, key, user, is_reply) == ("C-main", ref.thread_key, fd.FILEDROP_USER, True)
    assert f"as file {row['id']}" in prompt and "--project harbor-survey" in prompt
    assert o["status"] == "imported" and o["how"] == "card"
    # a second press finds nothing left to do
    action = offer["card"].actions[0]
    assert "Already done" in tw.act(action.value, "import", channel="C-main", thread_ts=ref.thread_key)["status"]
    assert len(ps.list_files(ps._get_db())) == 1


def test_skip_is_remembered_and_the_same_transcript_is_never_offered_again(bot):
    tw.add_folder(str(bot.folder))
    bot.put(MEETING)
    bot.later(61)
    tp.transcripts_tick()
    (offer,) = _offer_cards(bot)
    _press(bot, offer, "skip")
    assert [s[2] for s in bot.status] == [":white_check_mark: Skipped."]
    (o,) = to.read_index(bot.ea).values()
    assert o["status"] == "skipped" and Path(o["copy"]).read_bytes() == b""
    assert ps.list_files(ps._get_db()) == [] and bot.turns == []
    assert [c["card"].kind for c in bot.front.cards] == ["transcript"]   # no receipt
    bot.put("second download.vtt")                           # the same content again
    bot.later(61)
    tp.transcripts_tick()
    assert len(_offer_cards(bot)) == 1


def test_with_automatic_import_on_there_is_no_card_and_the_line_carries_the_receipt(bot):
    tw.add_folder(str(bot.folder))
    tw.set_auto(True)
    bot.put(MEETING)
    bot.later(61)
    tp.transcripts_tick()
    assert _offer_cards(bot) == []
    (line,) = bot.front.posts[:1]
    assert (line["channel"], line["thread"]) == ("C-main", None)
    assert line["text"].startswith(":page_facing_up: Imported on its own: Sensor review, from 9:00 to 9:20 PM")
    (receipt,) = bot.front.cards
    assert receipt["card"].kind == fd.FILEDROP_FILED_CARD
    assert (receipt["channel"], receipt["thread"]) == ("C-main", line["ref"].thread_key)
    (row,) = ps.list_files(ps._get_db())
    assert row["project_id"] == "harbor-survey"
    (o,) = to.read_index(bot.ea).values()
    assert o["status"] == "imported" and o["how"] == "auto"
    ((channel, key, *_rest),) = bot.turns
    assert (channel, key) == ("C-main", line["ref"].thread_key)
    bot.later(61)
    tp.transcripts_tick()
    assert len(ps.list_files(ps._get_db())) == 1 and len(bot.front.cards) == 1


def test_with_no_filing_step_the_press_hands_the_file_to_a_turn(bot, monkeypatch):
    tw.add_folder(str(bot.folder))
    bot.put(MEETING)
    bot.later(61)
    tp.transcripts_tick()
    (offer,) = _offer_cards(bot)
    monkeypatch.delitem(sys.modules, to.DROP_MODULE)
    _press(bot, offer, "import")
    assert bot.status[-1][2] == ":white_check_mark: Imported."
    assert ps.list_files(ps._get_db()) == []
    ((channel, key, ts, text, user, is_reply),) = bot.turns
    assert (channel, key, user, is_reply) == ("C-main", offer["ref"].thread_key, tp.TRANSCRIPTS_USER, True)
    assert ts == bot.front.posts[-1]["ref"].id and "Reading the transcript" in bot.front.posts[-1]["text"]
    (o,) = to.read_index(bot.ea).values()
    assert f"saved at {o['copy']}" in text


def test_a_pass_still_running_starts_no_second_one_and_a_failed_pass_lets_the_next_run(bot, monkeypatch):
    assert tp._TRANSCRIPTS_PASS.acquire(blocking=False)
    try:
        assert tp.transcripts_tick() is False
    finally:
        tp._TRANSCRIPTS_PASS.release()

    def boom():
        raise RuntimeError("the folder went away")
    monkeypatch.setattr(tw, "bot_tick", boom)
    assert tp.transcripts_tick() is True
    assert tp.transcripts_tick() is True                     # the lock was let go


def test_a_card_the_chat_did_not_take_comes_the_next_minute_three_tries_in_all(bot, monkeypatch):
    """Its file is in the seen index and never offered again, so a card
    the chat refused is staged again, not lost; a card that never posts
    stops after three tries."""
    tw.add_folder(str(bot.folder))
    bot.put(MEETING)
    bot.later(61)
    fails = {"left": 1}

    def flaky(channel, card, thread_ts=None):
        if fails["left"]:
            fails["left"] -= 1
            raise RuntimeError("the chat answered 504")
        return bot.front.post_card(channel, card, thread_ts)
    monkeypatch.setattr(tp, "_post_card", flaky)
    tp.transcripts_tick()
    assert _offer_cards(bot) == []
    bot.later(61)
    tp.transcripts_tick()
    assert len(_offer_cards(bot)) == 1
    bot.later(61)
    tp.transcripts_tick()
    assert len(_offer_cards(bot)) == 1                       # posted once

    bot.put("second meeting.vtt", VTT.replace("the crew", "the van"))
    bot.later(61)
    fails["left"] = 99
    for _ in range(4):
        tp.transcripts_tick()
        bot.later(61)
    assert fails["left"] == 99 - tw.POST_TRIES and tw.claim_posts() == []


def test_the_bot_runs_the_minute_and_checks_the_owner_and_one_press_per_card():
    src = bot_source.text()
    sweep = src[src.index("\ndef _pending_events_poller("):]
    sweep = sweep[:sweep.index("\ndef ", 1)]
    loop = sweep[sweep.index("while True:"):]
    assert loop.index("transcripts_tick()") < loop.index("try:")   # before a scheduled run's wait
    for which in ("import", "skip"):
        start = src.index(f'@app.action("transcript_{which}")')
        handler = src[start:src.index("\n\n\n", start)]
        assert ("if not _verify_button_user(ev) or not _claim_plugin_card(ev):\n        return"
                in handler)
        assert handler.index("_claim_plugin_card") < handler.index(f'transcripts_press(ev, "{which}")')
