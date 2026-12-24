"""A long first message folds on its conversation's row (docs/webchat.md,
Threads), as a person sees it: a briefing-length post shows five lines
and Show more, which unfolds it in place and stays open through a redraw;
a short post and a card never fold; the open thread shows the long post
whole. At the phone and desktop widths. Made-up data only.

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
LONG = "\n".join([":sunny: **Morning Briefing, Mon**", "", ":dart: **Get done today**"]
                 + [f"{i}. Reply to the made-up venue about item {i} before noon." for i in range(1, 13)])


def _talk(page):
    from playwright.sync_api import expect
    page.wait_for_selector("html[data-placed]", state="attached")
    if not page.evaluate("talkShown()"):
        page.click("#thread > .bar")
    expect(page.locator("#messages .trow").first).to_be_visible()


@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_a_long_post_folds_on_its_row_and_unfolds_in_place(app, size):
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = app(**(PHONE if size == "phone" else {}))
    _talk(page)
    long = stub.add(W.MAIN, LONG, author="bot", event="message")
    short = stub.add(W.MAIN, "Two drafts are ready.", author="bot", event="message")
    row = page.locator(f"#messages .trow[data-thread='{long['thread_key']}']")
    text = row.locator(".msg .text").first
    more = row.get_by_role("button", name="Show more")
    expect(more).to_be_visible()
    expect(text).to_have_class("text r-fold")
    # Five lines, no more: the folded height against the text's own line height.
    folded, line = wait_for(lambda: text.evaluate(
        "t => (t.clientHeight <= 5 * parseFloat(getComputedStyle(t).lineHeight) + 2)"
        " && [t.clientHeight, parseFloat(getComputedStyle(t).lineHeight)]"))
    assert folded > 4 * line, (folded, line)
    # The short post keeps no fold and no button.
    small = page.locator(f"#messages .trow[data-thread='{short['thread_key']}']")
    expect(small.locator(".r-fold")).to_have_count(0)
    expect(small.get_by_role("button", name="Show more")).to_have_count(0)
    # Show more unfolds in place and does not open the thread.
    more.click()
    expect(row.get_by_role("button", name="Show less")).to_have_attribute("aria-expanded", "true")
    expect(text).not_to_have_class("text r-fold")
    wait_for(lambda: text.evaluate("t => t.clientHeight") > folded)
    assert "/" + long["thread_key"] not in page.url
    # A redraw (a new post at the foot) keeps it open.
    rows = page.locator("#messages .trow").count()
    stub.add(W.MAIN, "One more short post.", author="bot", event="message")
    expect(page.locator("#messages .trow")).to_have_count(rows + 1)
    expect(row.get_by_role("button", name="Show less")).to_be_visible()
    # The open thread shows the post whole, with no fold.
    row.locator(".rline").click()
    expect(page.locator("#messages .msg .text").first).to_contain_text("item 12")
    expect(page.locator("#messages .r-fold")).to_have_count(0)
    assert not errors, errors
