"""The web app in a browser: Settings, Closed without asking.

One list of what was closed without a card (the standing ones first, each
with Not done), then each kind of evidence with what it does now, what it
still needs and the owner's choice for it; the empty page in plain words;
a phone's width and a finger's 44px; and a copy that reaches the bot
through the relay reads the page and offers no control.

The browser fixtures and helpers are in tests/webui_browser.py; the page's
data and its owner-only write path are tested without a browser in
tests/test_closed_unasked_page.py.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from webui_browser import (  # noqa: E402,F401  (the fixtures and helpers)
    SIDEWAYS, app, browser, settled, stub_factory, wait_for,
)
from plain_words import JARGON  # noqa: E402

DAY = 86400
AT = 1797000000
SIG, WEEK = "llm:reconcile-elsewhere", "quiet_week"
NEEDS = ("Asks you first. You agreed with 4 of its last 4. It needs 6 more Done answers in a row "
         "before it closes without asking, about 3 weeks at the rate you answer.")
CLOSED = {
    "closes": [
        {"id": "response-a", "title": "Send the budget table to the committee", "at": AT - 2 * DAY,
         "why": "You answered it in another conversation", "state": "Still closed", "undo": True},
        {"id": "response-b", "title": "Confirm the room for the review", "at": AT - 5 * DAY,
         "why": "Nothing new came for a week", "state": "Still closed", "undo": True},
        {"id": "response-c", "title": "Pick a date for the site visit", "at": AT - 1 * DAY,
         "why": "Nothing new came for a week", "state": "New mail opened it again", "undo": False}],
    "signals": [
        {"signal": WEEK, "name": "Nothing new came for a week", "hand": "auto", "now": "Closes without asking",
         "lines": ["Closes without asking now. You agreed with 11 of its last 12."]},
        {"signal": SIG, "name": "You answered it in another conversation", "hand": "auto", "now": "Asks you first",
         "lines": [NEEDS]}],
}
SMALL = """() => [...document.querySelectorAll('#closed-settings .seg label, #closed-settings button')]
    .filter((el) => el.getClientRects().length).map((el) => el.getBoundingClientRect().height).filter((h) => h < 44)"""
WIDTHS = {382: 800, 669: 820, 1280: 820}


def _open(app, **kw):
    page, stub, errors = app(**kw)
    page.wait_for_selector("html[data-placed]", state="attached")
    page.click("#open-settings")
    page.click("#go-closed")
    return page, stub, errors


@pytest.mark.parametrize("width", list(WIDTHS))
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_page_lists_the_closes_undoes_one_and_sets_a_kind_by_hand(app, width, scheme):
    """The list names each item, its day, its evidence and whether it still
    stands; Not done sends the row's id, shows the bot's line and the row
    moves under the standing ones without its button. A kind's choice sends
    the signal and the hand, and the row redraws from the answer. It fits
    the width, and on a touch screen each control is a finger's 44px."""
    from playwright.sync_api import expect
    touch = {"has_touch": True, "is_mobile": True, "device_scale_factor": 2} if width < 1000 else {}
    page, stub, errors = _open(app, viewport={"width": width, "height": WIDTHS[width]}, unasked=CLOSED,
                               context={"color_scheme": scheme, **touch})
    expect(page.locator("#settings-title")).to_have_text("Closed without asking")
    rows = page.locator("#cl-list li")
    expect(rows.locator(".cl-title")).to_have_text([c["title"] for c in CLOSED["closes"]])
    expect(rows.nth(0).locator("p")).to_contain_text("You answered it in another conversation. Still closed.")
    expect(rows.nth(2).locator("p")).to_contain_text("Nothing new came for a week. New mail opened it again.")
    expect(rows.locator("button")).to_have_count(2)       # the two that stand
    expect(rows.nth(2).locator("button")).to_have_count(0)
    kinds = page.locator("#cl-kinds li")
    expect(kinds.locator(".s-name")).to_have_text(["Nothing new came for a week", "You answered it in another conversation"])
    expect(kinds.locator(".cl-now")).to_have_text(["Closes without asking", "Asks you first"])
    expect(kinds.nth(1).locator("p")).to_have_text(NEEDS)
    expect(kinds.nth(1).locator("input[value=auto]")).to_be_checked()
    expect(kinds.nth(1).locator("label")).to_have_text([" Ask me", " Close quietly", " Let my record decide"])
    if touch:
        settled(page)
        wait_for(lambda: page.evaluate(SMALL), equals=[])
    wait_for(lambda: page.evaluate("$('settings').scrollWidth - $('settings').clientWidth"), equals=0)
    wait_for(lambda: page.evaluate(SIDEWAYS), equals=[0, 0])
    # Not done on the first close
    rows.nth(0).get_by_role("button", name="Not done: Send the budget table to the committee").click()
    wait_for(lambda: stub.unasked_posts, equals=[{"undo": "response-a"}])
    expect(page.locator("#cl-note")).to_have_text("Not done. Tacitus holds it for a week, or until something changes.")
    expect(rows.locator(".cl-title")).to_have_text(["Confirm the room for the review", "Send the budget table to the committee",
                                                    "Pick a date for the site visit"])
    expect(rows.nth(1).locator("p")).to_contain_text("You opened it again.")
    expect(rows.locator("button")).to_have_count(1)
    # a kind set by hand
    kinds.nth(1).locator("label:has-text('Close quietly')").click()
    wait_for(lambda: stub.unasked_posts[-1], equals={"signal": SIG, "hand": "quiet"})
    expect(page.locator("#cl-note")).to_have_text("Saved.")
    expect(kinds.nth(1).locator("input[value=quiet]")).to_be_checked()
    expect(kinds.nth(1).locator("input[value=quiet]")).to_be_focused()   # the redraw keeps the keys on the choice
    expect(kinds.nth(1).locator(".cl-now")).to_have_text("Closes without asking")
    kinds.nth(1).locator("label:has-text('Ask me')").click()
    wait_for(lambda: stub.unasked_posts[-1], equals={"signal": SIG, "hand": "ask"})
    expect(kinds.nth(1).locator("p")).to_have_text("Asks you first, because you set it. You agreed with 4 of its last 4.")
    assert len(stub.unasked_posts) == 3
    wait_for(lambda: [t for t in page.locator("#closed-settings").all_inner_texts() if JARGON.search(t)], equals=[])
    wait_for(lambda: page.evaluate("$('settings').scrollWidth - $('settings').clientWidth"), equals=0)
    page.click("#settings-back")
    expect(page.locator("#go-closed")).to_be_focused()
    assert not errors, errors


def test_a_refused_change_says_why_and_shows_what_the_bot_holds(app):
    from playwright.sync_api import expect
    page, stub, errors = _open(app, unasked=CLOSED)
    rows = page.locator("#cl-list li")
    expect(rows.locator("button")).to_have_count(2)
    stub.unasked["closes"][0]["undo"] = False   # it changed on the bot since the page was read
    stub.unasked["closes"][0]["state"] = "New mail opened it again"
    rows.nth(0).locator("button").click()
    expect(page.locator("#cl-note")).to_have_text("Not saved: It changed since you opened this page. Nothing was done.")
    expect(rows.nth(0).locator("p")).to_contain_text("New mail opened it again.")
    expect(rows.locator("button")).to_have_count(1)
    expect(rows.locator("button").first).to_be_enabled()
    assert errors == ["Failed to load resource: the server responded with a status of 400 (Bad Request)"]


def test_a_save_that_gets_no_answer_at_all_puts_the_choice_back(app):
    """The save fails and so does the read after it: the page draws the
    last answer it has again, so the choice that was not saved is not the
    one checked, and the controls work."""
    from playwright.sync_api import expect
    page, stub, _errors = _open(app, unasked=CLOSED, context={"service_workers": "block"})
    kinds = page.locator("#cl-kinds li")
    expect(kinds.nth(1).locator("input[value=auto]")).to_be_checked()
    page.route("**/api/settings/closed", lambda route: route.abort())
    kinds.nth(1).locator("label:has-text('Close quietly')").click()
    expect(page.locator("#cl-note")).to_contain_text("Not saved")
    expect(kinds.nth(1).locator("input[value=auto]")).to_be_checked()
    expect(kinds.nth(1).locator("input[value=quiet]")).not_to_be_checked()
    expect(page.locator("#cl-kinds input:enabled")).to_have_count(6)
    expect(page.locator("#cl-list button:enabled")).to_have_count(2)
    assert stub.unasked_posts == []


def test_the_empty_page_says_what_will_show_here_in_plain_words(app):
    from playwright.sync_api import expect
    page, _stub, errors = _open(app, unasked={"closes": [], "signals": []},
                                viewport={"width": 382, "height": 800},
                                context={"has_touch": True, "is_mobile": True, "device_scale_factor": 2})
    expect(page.locator("#cl-list li")).to_have_text(
        ["Nothing was closed without asking in the last 30 days. When Tacitus takes an item off your list by itself, "
         "it shows here with Not done."])
    expect(page.locator("#cl-kinds li")).to_have_text(
        ["No kind of evidence has a record yet, so Tacitus asks you before it closes anything. "
         "Each Done or Not done you answer on a card builds the record."])
    expect(page.locator("#cl-note")).to_be_hidden()
    wait_for(lambda: [t for t in page.locator("#closed-settings").all_inner_texts() if JARGON.search(t)], equals=[])
    wait_for(lambda: page.evaluate("$('settings').scrollWidth - $('settings').clientWidth"), equals=0)
    assert not errors, errors


def test_the_page_shows_only_where_the_bot_serves_it(app):
    from playwright.sync_api import expect
    page, _stub, errors = app(settings=True)
    page.wait_for_selector("html[data-placed]", state="attached")
    page.click("#open-settings")
    expect(page.locator("#go-closed")).to_be_hidden()
    assert not errors, errors


def test_a_copy_through_the_relay_reads_the_page_and_offers_no_control(app):
    """Away from home the bot refuses every settings save, so the page
    draws the list and each kind's choice with nothing to press, and says
    where a change is made."""
    from playwright.sync_api import expect
    page, stub, errors = _open(app, unasked=CLOSED)
    expect(page.locator("#cl-list button")).to_have_count(2)
    page.evaluate("""async () => { const own = T, d = await call('GET', '/settings/closed');
        T = { ...own, relay: true }; try { renderClosed(d); } finally { T = own; } }""")
    expect(page.locator("#cl-list .cl-title")).to_have_count(3)
    expect(page.locator("#cl-list button")).to_have_count(0)
    expect(page.locator("#cl-kinds input:enabled")).to_have_count(0)
    expect(page.locator("#cl-kinds input")).to_have_count(6)
    expect(page.locator("#cl-note")).to_have_text("To change these, open Tacitus on your own network.")
    assert stub.unasked_posts == []
    assert not errors, errors
