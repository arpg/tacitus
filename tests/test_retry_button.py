"""Try again on a failed turn: the line the bot posts when a turn fails carries
a Try again button that runs the owner's message again through the normal
path, once (ea-chat-bot.py _failed_line, _retry_button, handle_retry_turn).

The button reads the record a typed "try again" reads (quick_answers.
Failures), and both take it (Failures.take), so a tap, a second tap and a
typed "try again" run the message once between them. The line is a note
that waits on nobody (`undo`): it is no request and blocks no quick answer.

The bot's functions are exec'd from its source into a namespace over a
real web chat store, as tests/test_card_in_thread.py does."""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "preprocessor"))

import quick_answers as qa  # noqa: E402
from chat import thread_state as ts  # noqa: E402
from test_card_in_thread import BOT_SRC, _ask, _fn_body, bot  # noqa: E402,F401

LINE = ":warning: Something went wrong on my side, so this turn stopped before a reply. Ask me again."
RETRY_FNS = ("_quick_failed", "_failed_line", "_retry_button", "handle_retry_turn")


@pytest.fixture
def retry(bot, tmp_path):
    """(namespace, front end, the turns the button starts, the record)."""
    ns, fe, _mail = bot.make()
    failures = qa.Failures(tmp_path / "priv" / "failed-turns.json")
    runs: list[tuple] = []
    ns.update({"_quick": qa, "_quick_failures": lambda: failures, "_retry_on": lambda: True,
               "_TURN_WORDS": {}, "uuid": __import__("uuid"), "RETRY_ACTION": "retry_turn",
               "RETRY_SAID": ":repeat: Trying your message again.", "_active_lock": threading.Lock(),
               "_active_threads": set(), "handle_message_async": lambda *a, **k: runs.append(a)})
    for name in RETRY_FNS:
        exec(compile(_fn_body(name), f"ea-chat-bot.py[{name}]", "exec"), ns)
    fe.registry.action("retry_turn")(ns["handle_retry_turn"])
    return ns, fe, runs, failures


def _last(fe, key):
    return fe.store.thread("main", key)[-1]


def test_a_failed_turn_s_line_carries_retry_and_one_tap_runs_the_message_again(retry):
    ns, fe, runs, failures = retry
    key = _ask(fe, text="Find a time with the review panel.")
    mid = fe.store.thread("main", key)[0]["id"]
    fe.store.toggle_reaction("main", mid, "x", True)
    ns["_failed_line"]("main", key, mid, "Find a time with the review panel.", "error", LINE)
    line = _last(fe, key)
    assert line["kind"] == "card" and line["text"] == LINE
    card = line["card"]
    assert card["title"] == LINE and card["undo"] and card["kind"] == "retry"
    assert [(a["id"], a["label"], a["value"]) for a in card["actions"]] == [
        ("retry_turn", ":repeat: Try again", {"msg_id": mid})]
    assert not ts.is_live_card(line, time.time())        # no request: it waits on nobody
    assert "x" in str(fe.store.message("main", mid).get("reactions"))
    fe.web_action("main", line["id"], "retry_turn")()
    assert runs == [("main", key, mid, "Find a time with the review panel.", fe.owner_id, True)]
    after = fe.store.message("main", line["id"])
    assert after["kind"] == "status" and after["text"] == f"{LINE}\n:repeat: Trying your message again."
    assert failures.find("main", key) is None             # taken: a typed "try again" runs nothing
    assert "x" not in str(fe.store.message("main", mid).get("reactions"))


def test_a_second_tap_or_a_tap_after_a_typed_retry_runs_nothing(retry):
    ns, fe, runs, failures = retry
    key = _ask(fe)
    ns["_failed_line"]("main", key, key, "Draft a yes to Pat for Tuesday.", "not_started", LINE)
    line = _last(fe, key)
    tap = fe.web_action("main", line["id"], "retry_turn")
    assert failures.take("main", key, key) is not None    # a typed "try again" came first
    tap()
    assert runs == []
    assert fe.store.message("main", line["id"])["text"].endswith("That message already ran again.")
    ns["_failed_line"]("main", key, key, "Draft a yes to Pat for Tuesday.", "error", LINE)
    again = _last(fe, key)
    first, second = (fe.web_action("main", again["id"], "retry_turn") for _ in range(2))
    first(), second()
    assert len(runs) == 1


def test_no_button_where_the_message_cannot_run_again(retry):
    """A side session's turn, a hand-off ask's, a line in Action requests,
    or a record that names another message: the line stays a line."""
    ns, fe, runs, failures = retry
    key = _ask(fe)
    ns["_failed_line"]("main", key, key, "Draft it.", "error", LINE, side=f"{key}::x")
    assert _last(fe, key)["kind"] == "message"
    ns["_TURN_WORDS"][key] = {"kind": "typed", "words": "Draft it.", "handoff": True}
    ns["_failed_line"]("main", key, key, "Draft it.", "error", LINE + " ")
    assert _last(fe, key)["kind"] == "message"
    ns["_TURN_WORDS"].clear()
    failures.note("main", key, "w-other", "Something else.", kind="error")
    ref = fe.post("main", LINE + "  ", thread_ts=key)
    assert not ns["_retry_button"]("main", key, key, ref, LINE)
    dm = fe.post("dm", "Reply to Pat.")
    failures.note("dm", dm.thread_key, dm.id, "Reply to Pat.", kind="error")
    ref = fe.post("dm", LINE, thread_ts=dm.thread_key)
    assert not ns["_retry_button"]("dm", dm.thread_key, dm.id, ref, LINE)


def test_the_bot_posts_each_failure_through_the_line_with_the_button():
    body = BOT_SRC[BOT_SRC.index("\ndef handle_message_async("):BOT_SRC.index("\n@app.event(\"message\")")]
    assert body.count("_failed_line(channel, thread_ts, msg_ts, turn_msg,") == 2
    assert '_quick_failed(channel, thread_ts, msg_ts, turn_msg, "no_output"' in body
    assert "_retry_button(channel, thread_ts, msg_ts, posted_ref, chunks[-1])" in body
    assert "FRONTEND.post(channel=channel, thread_ts=thread_ts, text=TURN_FAILED_LINE)" not in body
    assert "@app.action(RETRY_ACTION)\ndef handle_retry_turn(" in BOT_SRC
    # recorded where the web chat runs alone, whether or not the quick answers are on
    assert "or not _retry_on():" in _fn_body("_quick_failed")
