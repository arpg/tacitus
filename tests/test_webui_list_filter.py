"""The words in a conversation list's filter find a thread by any of its
messages (docs/webchat.md, Threads), as a person sees it: a word only in
a middle reply shows its thread, a word in no message shows none, and the
title's words still narrow at once. The bot's index answers the middle
(GET /api/search). Made-up data only.

The browser fixtures are in tests/webui_browser.py.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
from webui_browser import _request, app, browser, settled, stub_factory, wait_for  # noqa: E402,F401  (the fixtures)

PHONE = {"viewport": {"width": 382, "height": 678}, "context": {"has_touch": True, "is_mobile": True, "device_scale_factor": 2}}


def _talk(page):
    from playwright.sync_api import expect
    page.wait_for_selector("html[data-placed]", state="attached")
    if not page.evaluate("talkShown()"):
        page.click("#thread > .bar")
    expect(page.locator("#messages .trow").first).to_be_visible()


@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_the_filter_finds_a_thread_by_a_word_in_a_middle_reply(app, size):
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = app(**(PHONE if size == "phone" else {}))
    _talk(page)
    ask = stub.add(W.MAIN, "Gather the packet for the approval.", author="owner", event="message")
    tk = ask["thread_key"]
    stub.add(W.MAIN, "Seven drafts to the zephyrine finalists are ready.", author="bot", thread_key=tk, event="message")
    stub.add(W.MAIN, "What should I change in the draft?", author="bot", thread_key=tk, event="message")
    other = stub.add(W.MAIN, "The room is booked for Tuesday.", author="bot", event="message")
    row = page.locator(f"#messages .trow[data-thread='{tk}']")
    elsewhere = page.locator(f"#messages .trow[data-thread='{other['thread_key']}']")
    expect(row).to_be_visible()
    page.click("#talk-find")
    page.fill("#talk-q", "zephyrine")  # only in the middle reply
    expect(row).to_be_visible()
    expect(elsewhere).to_have_count(0)
    wait_for(lambda: [a["q"] for a in stub.owner_actions if a["verb"] == "search"][-1], equals="zephyrine")
    page.fill("#talk-q", "quarzwort")  # in no message
    expect(page.locator("#messages .empty")).to_have_text("Nothing here has those words.")
    page.fill("#talk-q", "approval")  # in the first message: narrows at once
    expect(row).to_be_visible()
    expect(elsewhere).to_have_count(0)
    assert not errors, errors
