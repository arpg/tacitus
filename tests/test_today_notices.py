"""A notice that says something waits (docs/webchat.md, Today, A push
names its items): it is not delivered once the thing is settled, a tap
lands on the things it names, and every push a browser was shown is kept
two weeks so the next report of one can be traced. Made-up subscriptions,
threads and rows only."""
from __future__ import annotations

import json
import sqlite3
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))
sys.path.insert(0, str(ROOT / "tests"))

from chat import web_frontend as wf  # noqa: E402
from test_web_push_policy import FCM, card, needs_push, owner_says, pushing_fe, shown, until  # noqa: E402

APPLE = "https://web.push.apple.com/made-up-subscription"


@pytest.fixture
def pushing(tmp_path):
    f = pushing_fe(tmp_path)
    yield f
    f.stop()


# ── the record of what was shown ─────────────────────────────────────

def test_each_push_shown_is_kept_two_weeks_after_its_clear(tmp_path):
    s = wf.WebStore(tmp_path / "web" / "webchat.sqlite")
    try:
        s.push_subscribe(FCM, {"p256dh": "made-up", "auth": "made-up"})
        now = time.time()
        s.push_shown(FCM, "home", "Today", now - 60, body="2 replies wait for you.", url="https://x.example/#/today/r1,r2")
        s.push_shown(FCM, "home", "Today", now, body="A reply waits for you.", url="https://x.example/#/today/r3")
        # a newer push under the tag replaced the older notification: one clear is owed, for the newer
        owed = s.push_shown_take("home")
        assert [(r["endpoint"], r["title"]) for r in owed] == [(FCM, "Today")]
        assert s.push_shown_take("home") == []                   # taken: owed to no one
        got = s.pushes_shown()
        assert [(r["host"], r["tag"], r["body"], r["url"]) for r in got] == [
            ("fcm.googleapis.com", "home", "A reply waits for you.", "https://x.example/#/today/r3"),
            ("fcm.googleapis.com", "home", "2 replies wait for you.", "https://x.example/#/today/r1,r2")]
        assert all(r["done_at"] for r in got)                    # cleared, and still on record
        # seen on the page: done, still kept
        s.push_shown(FCM, "main/t1", "Tacitus replied", now, body="Two meetings.")
        assert s.push_seen(FCM, "main/t1") is True and s.push_seen(FCM, "main/t1") is False
        assert len(s.pushes_shown()) == 3
        # two weeks on, a new push prunes what is older
        s.push_shown(FCM, "main/t2", "Tacitus replied", now + wf.PUSH_SHOWN_KEEP_S + 1)
        assert [r["tag"] for r in s.pushes_shown()] == ["main/t2"]
        assert wf.PUSH_SHOWN_KEEP_S == 14 * 86400
    finally:
        s.close()


def test_a_store_from_before_keeps_the_clears_it_owed(tmp_path):
    path = tmp_path / "web" / "webchat.sqlite"
    path.parent.mkdir(parents=True)
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE push_shown(endpoint TEXT, tag TEXT, title TEXT, at REAL, PRIMARY KEY(endpoint, tag))")
    old.execute("INSERT INTO push_shown VALUES (?, 'main/t1', 'Tacitus replied', ?)", (FCM, time.time()))
    old.commit()
    old.close()
    s = wf.WebStore(path)
    try:
        s.push_subscribe(FCM, {"p256dh": "made-up", "auth": "made-up"})
        assert [r["title"] for r in s.push_shown_take("main/t1")] == ["Tacitus replied"]
        assert len(s.pushes_shown()) == 1
    finally:
        s.close()


@needs_push
def test_a_delivered_push_is_recorded_with_its_line_and_address(pushing):
    f = pushing
    f.store.push_subscribe(APPLE, {"p256dh": "made-up", "auth": "made-up"})
    f.notify("Today", "2 replies wait for you.", "https://x.example/#/today/r1,r2", "home", urgency="high")
    assert until(lambda: len(f.store.pushes_shown()) == 2)
    got = {r["host"]: r for r in f.store.pushes_shown()}
    assert set(got) == {"fcm.googleapis.com", "web.push.apple.com"}
    assert got["web.push.apple.com"]["body"] == "2 replies wait for you."
    assert got["web.push.apple.com"]["url"] == "https://x.example/#/today/r1,r2"


# ── a notice about a settled thing is not delivered ──────────────────

@needs_push
def test_a_held_push_for_a_settled_draft_is_dropped(pushing):
    """Quiet hours hold the answer that says a draft is ready; the owner
    sends the draft from its card before they end: the held push is
    dropped, and nothing about a sent draft reaches the phone."""
    f = pushing
    f.quiet_until = lambda: time.time() + 3600
    key = owner_says(f, "main", "Draft a reply to the committee.")
    f.post("main", "The draft is ready.", thread_ts=key)
    assert [q["tag"] for q in f.store.push_queued()] == [f"main/{key}"]
    ref = f.post_card("main", card(), thread_ts=key)
    assert until(lambda: len(shown(f)) == 1)          # the Send card's own push goes at once
    f.replace_card_with_status(ref, "Sent.")            # he sends it
    assert f.store.push_queued() == []                 # the held "draft is ready" never goes
    f.push.due_poll_s = 0.05
    time.sleep(0.3)
    assert len(shown(f)) == 1


@needs_push
def test_todays_held_push_is_dropped_once_today_shows_on_a_device(pushing):
    """The briefing on Today alone pushes at the end of quiet hours; the
    owner opens Today on his computer first: the held push is dropped."""
    f = pushing
    f.notify("Your morning is ready", "Tap to see your day.", "https://x.example/#/home/morning-briefing", "home",
             at=time.time() + 3600)
    assert [q["tag"] for q in f.store.push_queued()] == ["home"]
    f.web_seen("home", "", elsewhere=True)
    assert f.store.push_queued() == []


@needs_push
def test_today_seen_on_one_device_clears_its_notification_on_the_others(pushing):
    f = pushing
    f.notify("Today", "A reply waits for you.", "https://x.example/#/today/r1", "home", urgency="high")
    assert until(lambda: len(shown(f)) == 1)
    f.web_seen("home", "", elsewhere=True)
    assert until(lambda: [p for p, _u in f.sent if p.get("type") == "clear"] != [])
    clear = next(p for p, _u in f.sent if p.get("type") == "clear")
    assert clear["tag"] == "home"


# ── a tap lands on the things it names ───────────────────────────────

def test_the_report_push_opens_the_report_and_a_today_push_its_rows():
    src = (ROOT / "preprocessor" / "chat_notify.py").read_text()
    assert 'f"{fe.app_url()}#/home/{kind}"' in src
    # The bot's source with its parts (preprocessor/chatbot/, docs/dev/bot-split.md).
    bot = "".join(p.read_text() for p in [ROOT / "ea-chat-bot.py",
                                          *sorted((ROOT / "preprocessor" / "chatbot").glob("*.py"))])
    assert 'f"{FRONTEND.app_url()}#/today/{\',\'.join(names)}"' in bot
    for call in ('refs=[r["id"] for r in rows]', 'refs=[r["id"] for r, _s in todo]', "refs=[cid]",
                 'refs=[f"which:{q[\'id\']}"]'):
        assert call in bot, call


def test_the_card_push_opens_the_card_itself(pushing):
    f = pushing
    key = owner_says(f, "main", "Draft it.")
    ref = f.post_card("main", card(), thread_ts=key)
    assert until(lambda: len(shown(f)) == 1)
    url = shown(f)[0]["url"]
    assert url.endswith(f"#/main/{key}/{ref.id}") or f"/{ref.id}" in url
    assert json.dumps(shown(f)[0]).count("Send this draft?") == 1
