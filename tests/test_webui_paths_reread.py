"""The web app in a browser: what the owner does on a Settings page while it
is read again after a move. A choice, a save or a place typed meanwhile
wins over the late answer, and a press that changes nothing drops none.

The browser fixtures are in tests/webui_browser.py.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from webui_browser import (  # noqa: E402,F401  (the fixtures and helpers)
    away_settings, browser, relay_bot, wait_for,
)


@pytest.mark.parametrize("press", ["advanced", "help"])
def test_a_press_that_changes_nothing_does_not_drop_the_new_answer(away_settings, press):
    """Advanced or a "?" help opened while the page is read again: the answer
    is drawn, and what was opened stays open."""
    from playwright.sync_api import expect
    page, move = away_settings
    page.evaluate("settingsPage('routing')")
    expect(page.locator("#settings-local")).to_have_text("Read 1")
    if press == "help":
        page.click("#settings-advanced > summary")
    page.evaluate("__hold = true")
    move()
    button = page.locator("button[aria-controls='help-t1']")
    if press == "help":
        button.click()
    else:
        page.click("#settings-advanced > summary")
    page.evaluate("__hold = false")
    expect(page.locator("#settings-local")).to_have_text("Read 2")
    wait_for(lambda: page.evaluate("$('settings-advanced').open"), equals=True)
    if press == "help":
        expect(page.locator("#help-t1")).to_be_visible()
        expect(button).to_have_attribute("aria-expanded", "true")
        expect(button).to_be_focused()


@pytest.mark.parametrize("pick", ["row", "preset"])
def test_a_model_picked_while_the_page_is_read_again_stays(away_settings, pick):
    from playwright.sync_api import expect
    page, move = away_settings
    page.evaluate("settingsPage('routing')")
    page.click("#settings-advanced > summary")
    page.evaluate("__hold = true")
    move()
    row = page.locator("input[name='route-t1'][value='hosted']")
    preset = page.locator("#settings-presets button", has_text="Preset one")
    if pick == "row":
        row.check(force=True)
    else:
        preset.click()
    page.evaluate("__hold = false")
    wait_for(lambda: page.evaluate("__drawn"), equals=2)
    expect(page.locator("#settings-local")).to_have_text("Read 1")
    if pick == "row":
        expect(row).to_be_checked()
    else:
        expect(preset).to_have_attribute("aria-pressed", "true")


@pytest.mark.parametrize("pick", ["row", "preset"])
@pytest.mark.parametrize("first", ["fails", "open"])
def test_a_model_picked_on_a_page_opened_again_stays(away_settings, first, pick):
    """The rows of the visit before show while this visit's first read failed
    or is on its way; a pick in them outlives the move."""
    from playwright.sync_api import expect
    page, move = away_settings
    page.evaluate("settingsPage('routing')")
    expect(page.locator("#settings-local")).to_have_text("Read 1")
    page.evaluate("(first) => { __reads = 0; __first = first; settingsPage('routing'); }", first)
    wait_for(lambda: page.evaluate("__reads"), equals=1)
    if first == "fails":
        expect(page.locator("#simple-note")).to_have_text("Could not read the settings: a made-up failure")
    page.click("#settings-advanced > summary")
    row = page.locator("input[name='route-t1'][value='hosted']")
    preset = page.locator("#settings-presets button", has_text="Preset one")
    if pick == "row":
        row.check(force=True)
    else:
        preset.click()
    move()
    wait_for(lambda: page.evaluate("__drawn"), equals=2)
    if pick == "row":
        expect(row).to_be_checked()
    else:
        expect(preset).to_have_attribute("aria-pressed", "true")


def test_a_save_while_the_page_is_read_again_keeps_its_word(away_settings):
    """A save on Home's page that fails while the page is read again: the
    answer is drawn, and "Not saved" stays."""
    from playwright.sync_api import expect
    page, move = away_settings
    page.evaluate("settingsPage('home')")
    expect(page.locator("#sky-following")).to_have_text("Read 1")
    page.evaluate("__hold = true")
    move()
    page.evaluate("""() => { const reads = call;
      call = async (m, p, ...r) => { if (m === 'POST' && p === '/settings/sky') throw new Error('a made-up failure'); return reads(m, p, ...r); }; }""")
    page.click("#sky-save")
    expect(page.locator("#sky-note")).to_have_text("Not saved: a made-up failure")
    page.evaluate("__hold = false")
    expect(page.locator("#sky-following")).to_have_text("Read 2")
    expect(page.locator("#sky-note")).to_have_text("Not saved: a made-up failure")


def test_a_place_typed_while_the_page_is_read_again_wins_over_the_answer(away_settings):
    """The rows that take no input still follow the new connection."""
    from playwright.sync_api import expect
    page, move = away_settings
    page.evaluate("settingsPage('home')")
    expect(page.locator("#sky-name")).to_have_value("Saved place")
    page.evaluate("__hold = true")
    move()
    page.fill("#sky-name", "Typed place")
    page.evaluate("() => { document.activeElement.blur(); __hold = false; }")
    wait_for(lambda: page.evaluate("__drawn"), equals=2)
    expect(page.locator("#sky-name")).to_have_value("Typed place")
    expect(page.locator("#sky-following")).to_have_text("Read 2")
