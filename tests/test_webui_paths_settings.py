"""The web app in a browser: an open Settings page when the app moves between
the relay and the bot's own API. It is drawn again from the new connection,
and what the owner was typing or had not saved stays.

The browser fixtures are in tests/webui_browser.py.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from webui_browser import (  # noqa: E402,F401  (the fixtures and helpers)
    _pair_and_approve, API, away_settings, browser, relay_bot, wait_for,
)

# The Closed page's answer after 100 ms, with 200 rows; the note below says which connection drew it.
SLOW_CLOSED = """() => { window.__drawn = []; const real = call;
  call = (m, p, ...r) => {
    if (p !== '/settings/closed') return real(m, p, ...r);
    __drawn.push(Boolean(T.relay));
    const closes = Array.from({ length: 200 }, (_, i) => ({ id: `c${i}`, title: `Made-up item ${i}`, at: 1700000000, why: 'a made-up reason', state: 'done' }));
    return new Promise((ok) => { setTimeout(() => ok({ closes, signals: [], days: 30, on: true }), 100); });
  }; }"""


def test_an_open_settings_page_is_drawn_again_after_a_move_between_connections(browser, relay_bot):
    """A Settings page left open on the away-from-home connection reads again
    and draws for the owner's network when the app moves back: its rows and
    note are the new connection's, and the page stays where it was scrolled."""
    from playwright.sync_api import expect
    contexts = []
    try:
        _tail, page, errors, _asked = _pair_and_approve(browser, relay_bot, contexts)
        ctx = page.context
        page.evaluate("() => { tryDirect.steps = [3600000]; PATH.tries = 0; watchDirect(); }")  # no try of its own
        wait_for(lambda: page.evaluate("[T.relay, PATH.ui]"), equals=[True, True])
        page.evaluate(SLOW_CLOSED)
        page.click("#open-settings")
        page.evaluate("settingsPage('closed')")
        wait_for(lambda: page.evaluate("__drawn"), equals=[True])
        expect(page.locator("#cl-list li")).to_have_count(200)
        expect(page.locator("#cl-note")).to_contain_text("open ")  # the away-from-home note
        expect(page.locator("#cl-list li button")).to_have_count(0)  # no Not done away from home
        page.evaluate("$('settings').scrollTop = 900")
        wait_for(lambda: page.evaluate("$('settings').scrollTop") > 0)
        before = page.evaluate("$('settings').scrollTop")
        ctx.unroute(API)
        page.evaluate("window.dispatchEvent(new Event('online'))")
        wait_for(lambda: page.evaluate("T.relay") is False, 15)
        wait_for(lambda: page.evaluate("__drawn"), equals=[True, False])
        expect(page.locator("#closed-settings")).to_be_visible()
        expect(page.locator("#cl-note")).to_have_text("")  # the owner's network: nothing to say
        expect(page.locator("#cl-list li").first).to_be_visible()
        expect(page.locator("#cl-list li")).to_have_count(200)
        wait_for(lambda: page.evaluate("$('settings').scrollTop"), equals=before)
        assert not errors, errors
    finally:
        for c in contexts:
            c.close()


@pytest.mark.parametrize("focused", [True, False])
def test_a_place_being_typed_stays_when_the_connection_moves(away_settings, focused):
    """The rows that take no input still follow the new connection."""
    from playwright.sync_api import expect
    page, move = away_settings
    page.evaluate("settingsPage('home')")
    expect(page.locator("#sky-name")).to_have_value("Saved place")
    page.fill("#sky-name", "Typed place")
    if not focused:
        page.evaluate("document.activeElement.blur()")
    move()
    expect(page.locator("#sky-following")).to_have_text("Read 2")
    expect(page.locator("#sky-name")).to_have_value("Typed place")
    expect(page.locator("#sky-lat")).to_have_value("1")
    if focused:
        expect(page.locator("#sky-name")).to_be_focused()


@pytest.mark.parametrize("pick", ["row", "preset"])
def test_an_unsaved_model_choice_stays_when_the_connection_moves(away_settings, pick):
    from playwright.sync_api import expect
    page, move = away_settings
    page.evaluate("settingsPage('routing')")
    page.click("#settings-advanced > summary")
    row = page.locator("input[name='route-t1'][value='hosted']")
    preset = page.locator("#settings-presets button", has_text="Preset one")
    if pick == "row":
        row.check(force=True)
    else:
        preset.click()
    move()
    wait_for(lambda: page.evaluate("__drawn"), equals=2)
    wait_for(lambda: page.evaluate("$('settings-advanced').open"), equals=True)
    if pick == "row":
        expect(row).to_be_checked()
        expect(row).to_be_focused()
    else:
        expect(preset).to_have_attribute("aria-pressed", "true")
        wait_for(lambda: page.evaluate("presetPick"), equals="p1")


def test_a_models_page_with_nothing_unsaved_follows_the_move_and_keeps_the_place(away_settings):
    """The redraw keeps Advanced open and the focus on its choice, and a
    scroll made while the read is on its way stays."""
    from playwright.sync_api import expect
    page, move = away_settings
    page.evaluate("settingsPage('routing')")
    page.click("#settings-advanced > summary")
    page.evaluate("document.querySelector(\"input[name='route-t1']:checked\").focus()")
    page.evaluate("() => { __hold = true; $('settings').scrollTop = 100; }")
    wait_for(lambda: page.evaluate("$('settings').scrollTop"), equals=100)
    move()
    page.evaluate("$('settings').scrollTop = 500")
    page.evaluate("__hold = false")
    expect(page.locator("#settings-local")).to_have_text("Read 2")
    wait_for(lambda: page.evaluate("__drawn"), equals=2)
    wait_for(lambda: page.evaluate("[$('settings').scrollTop, $('settings-advanced').open]"), equals=[500, True])
    expect(page.locator("input[name='route-t1'][value='local']")).to_be_focused()


@pytest.mark.parametrize("fails", ["before the move", "after the new answer", "before the new answer"])
def test_a_models_page_that_drew_nothing_yet_draws_after_the_move(away_settings, fails):
    """The page's first read fails, before the connection moves or while the
    new connection's read is on its way or drawn: the new answer is drawn, and
    the page says nothing of the old read."""
    from playwright.sync_api import expect
    page, move = away_settings
    before = fails == "before the move"
    page.evaluate("(first) => { __first = first; }", "fails" if before else "open")
    page.evaluate("() => { settingsPage('routing'); }")
    wait_for(lambda: page.evaluate("__reads"), equals=1)
    if before:
        expect(page.locator("#simple-note")).to_have_text("Could not read the settings: a made-up failure")
    page.evaluate("(hold) => { __hold = hold; }", fails == "before the new answer")
    move()
    if fails == "after the new answer":
        wait_for(lambda: page.evaluate("__drawn"), equals=1)
    page.evaluate("__first = 'fails'")
    wait_for(lambda: page.evaluate("__failed"), equals=True)
    page.evaluate("__hold = false")
    expect(page.locator("#settings-rows > li")).to_have_count(40)
    expect(page.locator("#settings-local")).to_have_text("Read 2")
    expect(page.locator("#simple-note")).to_have_text("")
