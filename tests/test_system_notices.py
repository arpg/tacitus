#!/usr/bin/env python3
"""preprocessor/system_notices.py: the system's own notices stop counting
as unread once nothing is left to do about them.

These pin: a priority alert settles when its mail is answered or its
ledger rows are past open; a run's status line settles when a later run of
the job ends cleanly; an alert for the light that posted settles once the
light runs, except a check the owner must read; every other kind settles
after NOTICE_DAYS; a later message in the thread stays unread; and the
one-time cleanup of notices from before the record is a dry run unless
told to apply. All on made-up data.
"""
from __future__ import annotations

import json
import sys
import time
import types
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(HERE))

import chat_alerts  # noqa: E402
import chat_notify  # noqa: E402
import system_notices as sn  # noqa: E402
from test_chat_notify import env, web_env  # noqa: E402,F401  (fixtures)

DAY = 86400.0
T0 = 1_790_000_000.0


@pytest.fixture
def store(tmp_path, monkeypatch):
    """A web chat store with its EA channel, and an owner-private dir."""
    from chat import web_frontend as wf
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(private))
    monkeypatch.setitem(sn._LAST_TICK, "at", 0.0)
    s = wf.WebStore(private / "webchat.sqlite")
    s.upsert_channel("main", "ea", "main")
    return s


def _bot(store, text: str, at: float, thread: str | None = None) -> str:
    return store.add_message("main", mid=None, thread_key=thread, author="bot", kind="message",
                             text=text, posted_at=at)["thread_key"]


def _unread(store) -> dict:
    return store.channel("main")["unread_threads"]


def _never(_mid: str) -> bool:
    return False


def test_a_priority_alert_settles_once_its_mail_is_handled(store):
    key = _bot(store, "*New priority email*: from someone on your list.", T0)
    sn.record("main", key, "priority", conversation_id="conv-a", message_id="msg-a", now=T0)
    assert sn.settle(store, now=T0 + 600, runs={}, handled=_never) == []
    assert _unread(store) == {key: 1}
    done = sn.settle(store, now=T0 + 900, runs={}, handled=lambda mid: mid == "msg-a")
    assert [why for _, why in done] == ["handled"] and _unread(store) == {}
    # settled once: the record says so, and the next pass leaves it
    assert sn.settle(store, now=T0 + 1200, runs={}, handled=lambda mid: True) == []


def test_an_answered_conversation_settles_its_alert_and_a_later_message_stays_unread(store):
    key = _bot(store, "*New priority email*: you flagged it.", T0)
    sn.record("main", key, "priority", conversation_id="conv-b", message_id="msg-b", now=T0)
    # a reply sent before the alert is not an answer to it
    assert sn.note_answered([{"conversationId": "conv-b", "sentDateTime": "2026-09-21T00:00:00Z"}],
                            now=T0) == 0
    _bot(store, "A follow-up the owner has not seen.", T0 + 60, thread=key)
    later = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(T0 + 120))
    assert sn.note_answered([{"conversationId": "conv-b", "sentDateTime": later},
                             {"conversationId": "conv-other", "sentDateTime": later}], now=T0) == 1
    done = sn.settle(store, now=T0 + 300, runs={}, handled=_never)
    assert [why for _, why in done] == ["answered"]
    assert _unread(store) == {key: 1}          # the follow-up, posted after the alert


def test_a_run_notice_settles_on_a_later_clean_run_of_its_job(store):
    key = _bot(store, ":warning: weekly-audit could not run.", T0)
    sn.record("main", key, "run:weekly-audit", now=T0)
    runs = {"weekly-audit": {"last_ok": T0 - DAY, "fails": 1}}
    assert sn.settle(store, now=T0 + 60, runs=runs, handled=_never) == []
    runs["other-job"] = {"last_ok": T0 + 30}
    assert sn.settle(store, now=T0 + 60, runs=runs, handled=_never) == []
    runs["weekly-audit"] = {"last_ok": T0 + 3600, "fails": 0}
    assert [w for _, w in sn.settle(store, now=T0 + 4000, runs=runs, handled=_never)] == \
        ["a later run worked"]
    assert _unread(store) == {}


def test_a_light_state_alert_settles_once_the_light_runs_and_a_check_to_read_never(store):
    state = _bot(store, ":rotating_light: *EA SENTINEL* a check failed.", T0)
    check = _bot(store, "Sealed mail did not seal.", T0 + 1)
    sn.record("main", state, "light:sentinel", now=T0)
    sn.record("main", check, "light:tripwire", now=T0 + 1)
    assert sn.settle(store, now=T0 + 60, runs={}, handled=_never) == []
    done = sn.settle(store, now=T0 + 60, light_running=True, runs={}, handled=_never)
    assert [r["notice"] for r, _ in done] == ["light:sentinel"]
    # weeks later the tripwire still counts: the owner must read it
    assert sn.settle(store, now=T0 + 30 * DAY, light_running=True, runs={}, handled=_never) == []
    assert _unread(store) == {check: 1}


def test_every_other_kind_settles_after_notice_days(store):
    key = _bot(store, ":sunny: *Held while you were offline (2 items)*", T0)
    sn.record("main", key, "held", now=T0)
    assert sn.settle(store, now=T0 + sn.NOTICE_DAYS * DAY - 60, runs={}, handled=_never) == []
    assert [w for _, w in sn.settle(store, now=T0 + sn.NOTICE_DAYS * DAY, runs={}, handled=_never)] == ["old"]
    assert _unread(store) == {}


def test_in_one_thread_the_notices_settle_in_order_up_to_the_first_still_open(store):
    key = _bot(store, "*New priority email*: from someone on your list.", T0)
    sn.record("main", key, "priority", message_id="msg-1", now=T0)
    _bot(store, "*New priority email*: from someone on your list.", T0 + 100, thread=key)
    sn.record("main", key, "priority", message_id="msg-2", now=T0 + 100)
    # the second is handled, the first is not: nothing moves
    assert sn.settle(store, now=T0 + 200, runs={}, handled=lambda mid: mid == "msg-2") == []
    assert _unread(store) == {key: 2}
    # the first handled too: both settle, the mark moves past both
    assert len(sn.settle(store, now=T0 + 300, runs={}, handled=lambda mid: True)) == 2
    assert _unread(store) == {}


def test_the_light_tick_settles_at_most_once_in_its_interval(store, monkeypatch):
    calls = []
    monkeypatch.setattr(sn, "settle", lambda s, **k: calls.append(k) or [])
    sn.tick(store, now=T0)
    sn.tick(store, now=T0 + sn.SETTLE_EVERY_S - 1)
    sn.tick(store, now=T0 + sn.SETTLE_EVERY_S)
    assert [c["light_running"] for c in calls] == [True, True]


def test_the_status_light_tick_runs_the_settle(store, monkeypatch):
    import status_light as L
    seen = []
    monkeypatch.setattr(sn, "tick", lambda s, now=None: seen.append((s, now)) or [])
    fe = types.SimpleNamespace(store=store, light_changed=lambda summary: None, notify=lambda *a, **k: None,
                               light_clear=lambda: None, app_url=lambda: "http://localhost")
    ctx = L.Ctx.live_ctx(store=store)
    light = L.Light(fe, ctx=lambda: ctx, clock=lambda: T0, sources=[])
    light.tick()
    assert seen == [(store, T0)]


def test_a_record_that_fails_the_owner_checks_counts_as_none(store):
    sn.path().write_text(json.dumps({"x": {"channel": "main", "thread": "t1", "notice": "held", "at": T0}}))
    sn.path().chmod(0o666)
    assert sn._load() == {}


# ── the one-time cleanup ──────────────────────────────────────────────

def test_the_cleanup_is_a_dry_run_unless_told_to_apply(store):
    now = T0 + 10 * DAY
    old_alert = _bot(store, ":star: VIP *New priority email*\nFrom: Pat Example", T0)
    old_run = _bot(store, ":warning: morning-briefing could not run, Claude was unavailable.", T0 + 1)
    old_sentinel = _bot(store, ":rotating_light: *EA SENTINEL* the bot stopped.", T0 + 2)
    young = _bot(store, ":warning: list-digest could not run.", now - DAY)
    answered = _bot(store, "*New priority email*", T0 + 3)
    store.add_message("main", mid=None, thread_key=answered, author="owner", kind="message",
                      text="draft", posted_at=T0 + 4)
    _bot(store, "Here is the draft.", T0 + 5, thread=answered)
    reply = _bot(store, "A reply to something the owner asked.", T0 + 6)
    out = sn.cleanup(store, "main", now=now)
    assert out == {"threads": 3, "messages": 3, "kinds": {"light": 1, "priority": 1, "run": 1}}
    before = _unread(store)
    assert {old_alert, old_run, old_sentinel, young, answered, reply} == set(before)
    out = sn.cleanup(store, "main", now=now, apply=True)
    assert out["threads"] == 3
    assert set(_unread(store)) == {young, answered, reply}


def test_the_cleanup_command_says_what_it_would_do(web_env, capsys):  # noqa: F811
    store = web_env.wf.WebStore(web_env.store)
    store.upsert_channel("main", "ea", "main")
    _bot(store, ":warning: weekly-audit could not run.", time.time() - 9 * DAY)
    assert sn.main(["cleanup"]) == 0
    out = capsys.readouterr().out
    assert "Would mark read: 1 old system notices (1 unread messages)" in out and "--apply" in out
    assert len(web_env.wf.WebStore(web_env.store).channel("main")["unread_threads"]) == 1
    assert sn.main(["cleanup", "--apply"]) == 0
    assert "Marked read: 1" in capsys.readouterr().out
    assert web_env.wf.WebStore(web_env.store).channel("main")["unread_threads"] == {}


# ── the posters record their notices ──────────────────────────────────

def test_a_priority_alert_says_why_and_is_recorded(web_env):  # noqa: F811
    chat_alerts.notify_priority_emails([{
        "message_id": "msg-z", "conversation_id": "AAQkConvZeta0001=", "subject": "Lab keys",
        "from": "pat@example.edu", "from_name": "Pat Example", "received": "2026-03-18T16:03:00Z",
        "body_preview": "The keys are at the desk.", "is_vip": True, "is_flagged": True,
        "triggers": ["vip", "flag"], "reason": "from someone on your list, and you flagged it"}])
    store = web_env.wf.WebStore(web_env.store)
    (row,) = store.threads("main")
    assert row["text"].startswith("**New priority email**: from someone on your list, and you flagged it.")
    (rec,) = sn._load().values()
    assert (rec["notice"], rec["thread"], rec["message_id"], rec["conversation_id"]) == \
        ("priority", row["thread_key"], "msg-z", "AAQkConvZeta0001=")


def test_an_alert_from_before_the_reason_still_says_why():
    assert chat_alerts._alert_reason({"is_vip": True}) == "from someone on your list"
    assert chat_alerts._alert_reason({"is_urgent": True}) == "it looks urgent"


def test_a_run_notice_and_a_light_alert_that_posted_are_recorded(web_env, monkeypatch):  # noqa: F811
    key = chat_notify.post("ea-assistant", ":warning: weekly-audit could not run.", _bypass_quiet=True,
                           notice="run:weekly-audit")
    monkeypatch.setattr(chat_notify, "_light", lambda kind, text: False)   # the light is not running
    light = chat_notify.post("ea-assistant", ":rotating_light: *EA SENTINEL*", _bypass_quiet=True,
                             light="sentinel")
    plain = chat_notify.post("ea-assistant", "A weekly tip.", _bypass_quiet=True)
    rows = {r["thread"]: r["notice"] for r in sn._load().values()}
    assert rows == {key: "run:weekly-audit", light: "light:sentinel"} and plain not in rows
    # debug mode changes nothing: the light carries alerts in either mode, so the one that posted
    # while the light was not running is a notice too, settled once the light runs
    monkeypatch.setattr(chat_notify, "diagnostics_on", lambda: True)
    debug = chat_notify.post("ea-assistant", ":rotating_light: *EA SENTINEL* again", _bypass_quiet=True,
                             light="sentinel")
    assert debug and sn._load()[next(k for k, r in sn._load().items() if r["thread"] == debug)]["notice"] == \
        "light:sentinel"


def test_slack_records_no_notice(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(chat_notify, "_send_slack", lambda key, parts, blocks: True)
    assert chat_notify.post("ea-assistant", "x", _bypass_quiet=True, notice="run:weekly-audit")
    assert sn._load() == {}
