"""The web app in a browser: the top bar (docs/webchat.md, Home beside the
conversation). The name keeps its place when the logo fails, debug mode
leaves the health room's colour out, and on a phone every control is 44px
high and nothing scrolls sideways, a wide message included.

The browser fixtures (one Chromium per file, a fresh context and stub per
test) and the helpers more than one file uses are in tests/webui_browser.py;
tests/test_webui.py holds the checks that need no browser.
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from webui_browser import (  # noqa: E402,F401  (the fixtures and helpers)
    PHONE, SIDEWAYS, SMALL_TARGETS, app, browser, open_thread, settled, stub_factory, wait_for,
)


def test_a_phone_gets_44px_targets_and_never_scrolls_sideways(app):
    import webui_stub_server as W
    page, stub, errors = app(**PHONE)
    page.wait_for_selector("html[data-placed]", state="attached")
    settled(page)
    wait_for(lambda: page.evaluate(SMALL_TARGETS), equals=[])
    open_thread(page, "Draft a reply")
    page.evaluate("document.querySelector('.card-actions').scrollIntoView({ block: 'center' })")
    wait_for(lambda: page.evaluate(SMALL_TARGETS), equals=[])
    wait_for(lambda: page.evaluate(SIDEWAYS), equals=[0, 0])
    stub.emit_bot(W.MAIN, "Wide: https://e.example/" + "a/" * 80 + " " + "x" * 120
                  + "\n\n```\n" + "y = 1  " * 40 + "\n```\n\n| a | b | c |\n|---|---|---|\n"
                  + "| one two three four | five six seven eight | nine ten eleven twelve |")
    open_thread(page, "Wide:")
    wait_for(lambda: page.evaluate(SIDEWAYS), equals=[0, 0])
    page.click("#to-channel")  # the channel's rows, the wide one among them
    wait_for(lambda: page.evaluate(SIDEWAYS), equals=[0, 0])
    wait_for(lambda: page.evaluate(SMALL_TARGETS), equals=[])
    assert not errors, errors


def test_a_logo_that_fails_loads_again_and_never_shows_a_broken_image(app):
    """A logo that fails (the proxy in front of the bot answers 502 while
    the bot restarts) is hidden, so the top bar shows the name alone,
    never the browser's broken-image mark, and loads once more a moment
    later. One that fails again stays hidden, with no third try."""
    from playwright.sync_api import expect
    page, stub, errors = app(context={"service_workers": "block"},
                             setup=lambda stub: stub.files_down.update({"favicon.svg": 502}))
    logo, name = page.locator("#logo"), page.locator("#channels .brand [data-brand=product]")
    expect(logo).to_be_hidden()
    expect(name).to_have_text("Tacitus")
    expect(name).to_be_visible()
    stub.files_down.clear()
    expect(logo).to_be_visible()
    wait_for(lambda: page.evaluate("$('logo').naturalWidth") > 0)
    stub.files_down["favicon.svg"] = 502
    page.reload()
    expect(logo).to_be_hidden()
    wait_for(lambda: page.evaluate("$('logo').dataset.again"), equals="1")
    page.wait_for_timeout(2500)  # proving nothing happens: the one try more is spent
    expect(logo).to_be_hidden()
    expect(name).to_be_visible()
    # The logo's three loads that failed: the first, then the second page's and its one try more.
    wait_for(lambda: errors, equals=["Failed to load resource: the server responded with a status of 502 (Bad Gateway)"] * 3)


def test_debug_mode_off_leaves_the_health_room_out_and_the_switch_brings_it_back(app):
    """With debug mode off the bot marks the health room hidden: the top bar
    leaves its colour out, and its unread report adds nothing to the title. The
    Debug mode switch in the Settings menu shows the bot's answer when the
    menu opens and saves at once; the bot's `channel` event then shows the
    room, and turning the switch off hides it again."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = app(debug=False)
    page.wait_for_selector("html[data-placed]", state="attached")
    room = page.locator(f'#channel-list .chip[data-room="{W.HEALTH}"]')
    expect(page.locator("#channel-list .chip .c-name").first).to_be_visible()
    expect(room).to_have_count(0)
    shown = lambda: int((re.match(r"\((\d+)\)", page.title()) or [0, 0])[1])  # noqa: E731
    before = shown()
    page.locator("#open-settings").click()
    row, box = page.locator("#debug-row"), page.locator("#debug")
    expect(row.locator(".s-label")).to_have_text("Debug mode")
    expect(row.locator(".s-detail")).to_have_text(
        "Shows the checks and reports Tacitus runs on itself. Problems you need to fix show either way.")
    expect(box).not_to_be_checked()
    row.click()
    expect(box).to_be_checked()  # at the click, before the save reaches the bot
    wait_for(lambda: stub.debug_posts == [{"on": True}])
    expect(room).to_have_count(1)
    expect(room.locator(".c-name")).to_have_text("health")
    expect(page).to_have_title(f"({before + 1}) Tacitus")
    expect(box).to_be_enabled()  # the save answered: a tap before then is one the switch ignores
    row.click()
    expect(box).not_to_be_checked()
    wait_for(lambda: stub.debug_posts[-1] == {"on": False})
    expect(room).to_have_count(0)
    expect(page).to_have_title(f"({before}) Tacitus" if before else "Tacitus")
    # the menu opened again reads the switch from the bot
    stub.debug = True
    page.locator("#settings-close").click()
    page.locator("#open-settings").click()
    expect(box).to_be_checked()
    assert not errors, errors


def test_the_debug_switch_shows_only_where_the_bot_serves_it(app):
    from playwright.sync_api import expect
    page, stub, errors = app()
    page.wait_for_selector("html[data-placed]", state="attached")
    page.locator("#open-settings").click()
    expect(page.locator("#tour-again")).to_be_visible()
    expect(page.locator("#debug-row")).to_be_hidden()
    assert not errors, errors
