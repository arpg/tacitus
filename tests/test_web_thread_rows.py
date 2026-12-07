"""A conversation as a channel of threads (docs/webchat.md, Threads), on
the web front end's side: each thread's row carries its newest reply (who,
what kind, one line, when) and the cards in it that wait for a tap, so the
app draws the reply line and the card on the row without reading each
thread; a message the box sends with no thread starts a stored thread of
its own, and one sent into a thread is a reply there. Nothing stored moves.
Made-up data only."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "botcore"))

from botcore.chat.cards import CardAction, ConfirmationCard  # noqa: E402
from botcore.chat.web_frontend import WebFrontend  # noqa: E402

WEBUI = ROOT / "botcore" / "botcore" / "chat" / "webui"


def _fe(tmp_path):
    fe = WebFrontend({"port": 0, "public_url": "https://host.example.test/chat"},
                     store_path=tmp_path / "priv" / "webchat.sqlite", webui_dir=WEBUI, trusted_config=True)
    fe.store.upsert_channel("main", "Ask", "main")
    fe.store.upsert_channel("r9", "ea-field-paper", "room")
    return fe


def test_a_row_carries_its_newest_reply_and_the_cards_that_wait(tmp_path):
    fe = _fe(tmp_path)
    s = fe.store
    ask = s.add_message("main", mid=None, thread_key=None, author="owner", kind="message", text="Draft the reply to the lab.")
    s.add_message("main", mid=None, thread_key=ask["thread_key"], author="bot", kind="message", text="Here is the draft.")
    card = ConfirmationCard(kind="send", title=":lock: Send this draft?", body="Tuesday works.",
                            actions=[CardAction("approve_send", "Send", {"t": 1}, "primary", "send")])
    fe.post_card("main", card, thread_ts=ask["thread_key"])
    lone = s.add_message("main", mid=None, thread_key=None, author="bot", kind="message", text="A note with no replies.")
    rows = {r["thread_key"]: r for r in s.threads("main")}
    row = rows[ask["thread_key"]]
    assert row["reply_count"] == 2 and row["waiting"] == 1
    assert row["last"]["author"] == "bot" and row["last"]["kind"] == "card" and "Send this draft?" in row["last"]["text"]
    assert [c["kind"] for c in row["cards"]] == ["card"] and row["cards"][0]["card"]["actions"][0]["label"] == "Send"
    assert "last" not in rows[lone["thread_key"]] and "cards" not in rows[lone["thread_key"]]
    # Nothing stored moved: the thread holds its three messages in order.
    assert [m["kind"] for m in s.thread("main", ask["thread_key"])] == ["message", "message", "card"]


def test_an_answered_card_leaves_the_row(tmp_path):
    fe = _fe(tmp_path)
    s = fe.store
    ask = s.add_message("main", mid=None, thread_key=None, author="owner", kind="message", text="Book the room.")
    card = ConfirmationCard(kind="send", title=":lock: Send this?", body="Booked.",
                            actions=[CardAction("approve_send", "Send", {"t": 1}, "primary", "send")])
    ref = fe.post_card("main", card, thread_ts=ask["thread_key"])
    fe.replace_card_with_status(ref, ":white_check_mark: Sent.")
    row = next(r for r in s.threads("main") if r["thread_key"] == ask["thread_key"])
    assert row["waiting"] == 0 and "cards" not in row


def test_the_box_starts_a_thread_and_a_thread_s_box_replies_there(tmp_path):
    fe = _fe(tmp_path)
    first, _go = fe.web_message("r9", "Where do the field notes stand?", None)
    assert first["thread_key"] and first["channel"] == "r9"
    second, _go = fe.web_message("r9", "And the budget table?", None)
    assert second["thread_key"] != first["thread_key"]  # a new message in the channel is a thread of its own
    reply, _go = fe.web_message("r9", "Thursday works.", first["thread_key"])
    assert reply["thread_key"] == first["thread_key"]
    rows = {r["thread_key"]: r for r in fe.store.threads("r9")}
    assert set(rows) == {first["thread_key"], second["thread_key"]}
    assert rows[first["thread_key"]]["reply_count"] == 1 and rows[first["thread_key"]]["last"]["text"] == "Thursday works."
