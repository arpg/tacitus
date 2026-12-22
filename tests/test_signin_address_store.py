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


ENCODED = [ADDRESS.replace("?", "&#63;"), ADDRESS.replace("&", "&amp;"),
           ADDRESS.replace("localhost", "&#108;ocalhost").replace("?", "&#x3f;")]


@pytest.mark.parametrize("pasted", ENCODED)
def test_an_address_written_with_html_entities_is_left_out_as_the_sign_in_reads_it(web, pasted):
    """The sign-ins read a pasted address with its HTML entities decoded
    (queries), so `redact` reads it the same way: what a sign-in would
    trade is what the store and every reader leave out."""
    assert A.queries(pasted) and A.queries(pasted)[0]["code"] == CODE
    assert CODE not in A.redact(f"see {pasted}") and A.LEFT_OUT in A.redact(pasted)
    row, _dispatch = web.web_message("main", f"here: {pasted}", None)
    assert CODE not in _everything(web)
    # Text with no sign-in address keeps its entities as written.
    assert A.redact("a &amp; b at localhost:3000?tab=2") == "a &amp; b at localhost:3000?tab=2"


class _Boom(Exception):
    pass


def _failing(_text):
    raise _Boom("made-up failure")


def test_a_failing_filter_keeps_a_placeholder_and_the_message_still_goes(web, caplog):
    """A filter that raises keeps none of the text: the row holds the
    placeholder, the log names the error's kind and never the text, and
    the bot still gets the message as typed."""
    got = []
    web.registry.event("message")(got.append)
    before = owner_text._filter[:]
    owner_text.use(_failing)
    try:
        with caplog.at_level("ERROR"):
            row, dispatch = web.web_message("main", f"here: {ADDRESS}", None)
    finally:
        owner_text._filter[:] = before
    assert web.store.message("main", row["id"])["text"] == owner_text.PLACEHOLDER
    assert "_Boom" in caplog.text and CODE not in caplog.text and CODE not in _everything(web)
    dispatch()
    assert got and CODE in got[-1].text


def test_in_shadow_mode_a_failing_filter_hands_the_message_on_once(web):
    """Shadow mode hands the owner's words to the primary before they are
    stored; a filter that raises does not fail the request, so the browser
    does not send the message again."""
    handed = []

    def inbound(ev):
        handed.append(ev.text)
        return MessageRef("main", "1700000000.000200", "1700000000.000200")
    web.inbound = inbound
    before = owner_text._filter[:]
    owner_text.use(_failing)
    try:
        row, dispatch = web.web_message("main", f"here: {ADDRESS}", None)
    finally:
        owner_text._filter[:] = before
        web.inbound = None
    assert len(handed) == 1 and dispatch is None
    assert web.store.message("main", "1700000000.000200")["text"] == owner_text.PLACEHOLDER


def test_the_primarys_echo_of_a_pasted_address_is_not_an_edit(web):
    """In shadow mode the primary's echo carries the owner's words as typed;
    the row holds them with the code left out, and the echo is the same
    message, so it writes nothing and the row is not marked edited."""
    ref = MessageRef("C-main", "1700000000.000300", "1700000000.000300")
    first = web.mirror_post(ref, f"here: {ADDRESS}", OWNER)
    seq = web.store.events_since(0, limit=5000)[-1][0]
    again = web.mirror_post(ref, f"here: {ADDRESS}", OWNER)
    web.mirror_update(ref, f"here: {ADDRESS}")
    row = web.store.message("C-main", ref.id)
    assert row["updated_at"] == row["posted_at"] == first["posted_at"] and again["text"] == row["text"]
    assert not [e for e in web.store.events_since(seq, limit=5000) if e[1] == "update"]


def test_the_bots_rewrite_of_a_pasted_address_leaves_the_owners_row_alone(web):
    """The bot's rewrite after it answered (the sign-in handler's update)
    finds the row holding that text already: nothing is written, the row is
    not marked edited, and the owner's words get none of the bot's own
    Markdown conversion (#908)."""
    typed = f"see *this* {ADDRESS}"
    row, _dispatch = web.web_message("main", typed, None)
    ref = MessageRef("main", row["id"], row["thread_key"])
    assert web.update(ref, A.redact(typed)) is True
    stored = web.store.message("main", row["id"])
    assert stored["text"] == A.redact(typed) and "**this**" not in stored["text"]
    assert stored["updated_at"] == stored["posted_at"]
    assert web.update(ref, "see *this* and more") is True
    assert web.store.message("main", row["id"])["text"] == "see *this* and more"
    assert web.update(MessageRef("main", "w-none", "w-none"), "x") is False


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
