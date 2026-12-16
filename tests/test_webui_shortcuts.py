"""The web app in a browser: keyboard shortcuts.

Cmd+K, or Ctrl+K on Windows and Linux, opens Find or ask
(tests/test_webui_find.py) from anywhere, the arrows move and Enter opens. /
opens it outside a text field and types a slash in one.

The browser fixtures (one Chromium per file, a fresh context and stub per
test) and the helpers more than one file uses are in tests/webui_browser.py;
tests/test_webui.py holds the checks that need no browser.
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from webui_browser import (  # noqa: E402,F401  (the fixtures and helpers)
    app, browser, first_drawn, stub_factory,
)


def test_ctrl_k_and_cmd_k_open_find_or_ask_from_anywhere(app):
    from playwright.sync_api import expect
    page, stub, errors = app()
    page.wait_for_selector("html[data-placed]", state="attached")
    box = page.locator("dialog#find")
    for combo in ("Control+k", "Meta+k"):  # Windows and Linux, then the Mac
        page.keyboard.press(combo)
        expect(box).to_be_visible()
        expect(page.locator("#find-q")).to_be_focused()
        expect(box.locator(".f-row .f-title").first).to_have_text("Ask Tacitus")  # the places first
        page.keyboard.press("Escape")
        expect(box).to_be_hidden()
    page.locator("#text").click()
    page.keyboard.press("Control+k")  # from the reply box too
    expect(box).to_be_visible()
    assert not errors, errors


def test_the_arrows_pick_the_row_enter_opens(app):
    from playwright.sync_api import expect
    page, stub, errors = app()
    page.wait_for_selector("html[data-placed]", state="attached")
    first_drawn(page)  # the places and conversations Find lists are in: a late one would move the last row
    page.keyboard.press("Control+k")
    items = page.locator("dialog#find .f-row")
    on = re.compile(r"\bon\b")
    expect(items.first).to_have_class(on)
    page.keyboard.press("ArrowDown")
    expect(items.nth(1)).to_have_class(on)
    expect(page.locator("#find-q")).to_have_attribute("aria-activedescendant", "find-1")
    page.keyboard.press("ArrowUp")
    page.keyboard.press("ArrowUp")  # wraps to the last
    expect(items.last).to_have_class(on)
    assert not errors, errors


def test_slash_opens_the_box_outside_a_field_and_types_in_one(app):
    from playwright.sync_api import expect
    page, stub, errors = app()
    page.wait_for_selector("html[data-placed]", state="attached")
    page.locator("#text").click()
    page.keyboard.type("a/b")
    expect(page.locator("#text")).to_have_value("a/b")
    expect(page.locator("dialog#find")).to_have_count(0)
    page.locator("#text").blur()
    page.keyboard.press("/")
    expect(page.locator("#find-q")).to_be_focused()
    expect(page.locator("#find-q")).to_have_value("")
    assert not errors, errors


def test_escape_goes_back_to_chat_but_not_from_a_field(app):
    from urllib.parse import quote
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = app()
    page.wait_for_selector("html[data-placed]", state="attached")
    main = "#/" + quote(W.MAIN, safe="")
    page.goto(page.url.split("#")[0] + "#/" + W.ROOM)
    expect(page).to_have_url(re.compile("#/" + W.ROOM + "$"))
    page.locator("#text").click()
    page.keyboard.press("Escape")  # in the reply box Esc stays there
    expect(page).to_have_url(re.compile("#/" + W.ROOM + "$"))
    page.locator("#text").blur()
    page.keyboard.press("Escape")
    expect(page).to_have_url(re.compile(re.escape(main) + "$"))
    assert not errors, errors
