#!/usr/bin/env python3
"""A pasted sign-in address never reaches the web chat's store with its code.

The owner pastes back the loopback address a sign-in ended on
(google_signin.py, outlook_signin.py). The bot needs the code in it to
finish the sign-in; nothing else may keep it (signin_addresses.py). The web
chat's store keeps the owner's words with each sign-in address left out
from its first write on (botcore's owner_text, installed by the chat
package), so a read of the store taken between the message's arrival and
the bot's answer (the conversation-state judge hands a thread to a hosted
model from there) never shows a code, while the bot is handed the message
as typed. Made-up codes and states only.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))

import chat  # noqa: E402,F401  (installs the store's filter)
import signin_addresses as A  # noqa: E402
from botcore.chat import owner_text  # noqa: E402
from chat.types import MessageRef  # noqa: E402
from chat.web_frontend import OWNER, WebFrontend  # noqa: E402

CODE = "madeupsecretcode"
STATE = "outlook-" + "Q" * 32
ADDRESS = f"http://localhost:8400/?code={CODE}&state={STATE}"


@pytest.fixture
def web(tmp_path):
    """The web chat as the owner's bot runs it, on a loopback port."""
    f = WebFrontend.from_config({"port": 0, "tailscale_login": "owner@example.test",
                                 "public_url": "https://host.example.test/chat"},
                                store_path=tmp_path / "web" / "webchat.sqlite",
                                webui_dir=tmp_path / "webui", trusted_config=True)
    f.start()
    yield f
    f.stop()


def _everything(web: WebFrontend) -> str:
    """Every message row and every logged event the store holds, as text."""
    rows = web.store._all("SELECT * FROM messages")
    return json.dumps([dict(r) for r in rows]) + json.dumps(web.store.events_since(0, limit=5000))


def test_a_read_before_the_bot_answers_shows_no_code_and_the_bot_gets_it(web):
    got = []
    web.registry.event("message")(got.append)
    typed = f"here it is: {ADDRESS}"
    row, dispatch = web.web_message("main", typed, None)
    # Received and stored, not answered yet: the row, its thread, the
    # search and the event log hold no code.
    stored = web.store.message("main", row["id"])["text"]
    assert CODE not in stored and A.LEFT_OUT in stored and stored.startswith("here it is:")
    assert all(CODE not in m["text"] for m in web.store.thread("main", row["thread_key"]))
    assert not web.store.search(CODE)
    assert CODE not in _everything(web)
    # The bot is handed the words as typed, so the sign-in can finish.
    dispatch()
    assert got and got[-1].text == typed


def test_an_edit_a_mirrored_post_and_a_changed_text_keep_no_code(web):
    row = web.store.add_message("main", mid=None, thread_key=None, author=OWNER,
                                kind="message", text="the address comes next")
    web.store.owner_edit("main", row["id"], f"it is {ADDRESS}")
    web.store.change_message("main", row["id"], "update", text=f"again {ADDRESS}")
    # Shadow mode: the owner's post on the primary, mirrored in.
    web.mirror_post(MessageRef("C-main", "1700000000.000100", "1700000000.000100"),
                    ADDRESS.replace("localhost", "127.0.0.1"), OWNER)
    assert CODE not in _everything(web)
    assert A.LEFT_OUT in web.store.message("main", row["id"])["text"]


def test_other_words_and_the_bots_own_text_stay_as_they_are(web):
    plain = "the dev server at localhost:3000?tab=2 and https://docs.example.test/x?code=1"
    row, _dispatch = web.web_message("main", plain, None)
    assert web.store.message("main", row["id"])["text"] == plain
    ref = web.post("main", "a link of mine: http://localhost:8400/?code=bot-made-up&state=s")
    assert "bot-made-up" in web.store.message("main", ref.id)["text"]


def test_without_a_host_filter_botcore_keeps_every_word():
    before = owner_text._filter[:]
    try:
        owner_text.use(None)
        assert owner_text.keep(ADDRESS) == ADDRESS
        owner_text.use(str.upper)
        assert owner_text.keep("abc") == "ABC" and owner_text.keep("") == ""
    finally:
        owner_text._filter[:] = before
    assert CODE not in owner_text.keep(ADDRESS)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
