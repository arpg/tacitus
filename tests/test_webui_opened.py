"""The web app in a browser: Settings, Models, the private mail the owner
opened. The list shows only while there is one; each row has the subject,
the person, the day and the button that keeps it private again, at a
phone's width and with a finger's 44px.

The page's data and its rules are tested without a browser in
tests/test_opened_threads.py.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from webui_browser import (  # noqa: E402,F401  (the fixtures and helpers)
    SIDEWAYS, app, browser, open_today, settled, stub_factory, wait_for,
)

TOUCH = {"has_touch": True, "is_mobile": True, "device_scale_factor": 2, "timezone_id": "UTC"}
AGAIN = "Keep it private again"
SAID = "Done. This thread is private again. Answers already given from it stay in your chats."
LONG = "Re: Data access form for the summer field campaign and a-word-that-has-no-space-in-it-to-break-the-line-at"
LIST = {"label": AGAIN, "threads": [
    {"id": "conv/b", "title": LONG, "who": "a.long.address.of.somebody@a-long-name.other.example.org", "at": 1797000000},
    {"id": "conv/a", "title": "A mail conversation", "who": "", "at": 1796700000}]}
SMALL = """() => [...document.querySelectorAll('#opened button')].filter((el) => el.getClientRects().length)
    .map((el) => el.getBoundingClientRect().height).filter((h) => h < 44)"""


def _open(app, answer=LIST, **kw):
    page, stub, errors = app(settings=True, setup=lambda s: s.serve_page("opened", answer), **kw)
    page.wait_for_selector("html[data-placed]", state="attached")
    _models(page)
    return page, stub, errors


def _models(page):
    page.click("#open-settings")
    page.click("#go-routing")
    page.wait_for_selector("#settings-default *")
    settled(page)


@pytest.mark.parametrize("width", [320, 382, 1280])
def test_each_opened_thread_has_a_row_and_the_button_takes_it_back(app, width):
    from playwright.sync_api import expect
    page, stub, errors = _open(app, viewport={"width": width, "height": 800},
                               context=TOUCH if width < 1000 else {"timezone_id": "UTC"})
    stub.on_page_post = lambda _name, body: stub.pages.update(opened={**LIST, "threads": [
        t for t in stub.pages["opened"]["threads"] if t["id"] != body["unshow"]]}) or {**stub.pages["opened"], "said": SAID}
    rows = page.locator("#op-list li")
    expect(rows.locator(".s-name")).to_have_text([LONG, "A mail conversation"])
    expect(rows.nth(0).locator("p")).to_have_text(f"{LIST['threads'][0]['who']}. Opened Dec 11.")
    expect(rows.nth(1).locator("p")).to_have_text("Opened Dec 8.")
    expect(rows.locator("button")).to_have_text([AGAIN, AGAIN])
    if width < 1000:
        wait_for(lambda: page.evaluate(SMALL), equals=[])
    wait_for(lambda: page.evaluate("$('settings').scrollWidth - $('settings').clientWidth"), equals=0)
    wait_for(lambda: page.evaluate(SIDEWAYS), equals=[0, 0])
    rows.get_by_role("button", name=f"{AGAIN}: {LONG}").click()
    expect(rows.locator(".s-name")).to_have_text(["A mail conversation"])
    expect(page.locator("#op-note")).to_have_text(SAID)
    rows.locator("button").click()
    expect(rows).to_have_count(0)
    expect(page.locator("#op-note")).to_have_text(SAID)        # the last one's answer stays to be read
    wait_for(lambda: stub.page_posts, equals=[("opened", {"unshow": "conv/b"}), ("opened", {"unshow": "conv/a"})])
    page.click("#settings-back")
    page.click("#go-routing")
    settled(page)
    expect(page.locator("#opened")).to_be_hidden()             # and the next visit shows no empty list
    assert not errors, errors


def test_a_refused_change_says_why_and_keeps_the_button(app):
    from playwright.sync_api import expect
    page, stub, _errors = _open(app)
    stub.on_page_post = lambda *_a: (400, "Nothing was changed. Try again in a minute.")
    page.locator("#op-list button").first.click()
    expect(page.locator("#op-note")).to_have_text("Not changed: Nothing was changed. Try again in a minute.")
    expect(page.locator("#op-list button:enabled")).to_have_count(2)


def test_two_taps_at_once_send_one_request_and_home_is_read_again(app):
    import home_fixtures as F
    import webui_stub_server as stubs
    page, stub, errors = _open(app, home={**F.payload("normal", dm=stubs.DM, main=stubs.MAIN), "stale_after": 9e12},
                               viewport={"width": 390, "height": 844}, context=TOUCH)
    stub.on_page_post = lambda *_a: {**LIST, "threads": LIST["threads"][1:], "said": SAID}
    page.evaluate("document.querySelectorAll('#op-list button').forEach((el) => { el.click(); el.click(); })")
    wait_for(lambda: page.locator("#op-note").text_content(), equals=SAID)
    page.evaluate("S.homeAt = Date.now()")             # Home was open a moment ago: no read for the visit alone
    seen = len(stub.home_gets)
    page.click("#settings-close")
    open_today(page)
    wait_for(lambda: len(stub.home_gets) > seen)
    wait_for(lambda: stub.page_posts, equals=[("opened", {"unshow": "conv/b"})])
    assert not errors, errors


def test_a_list_that_cannot_be_read_says_so(app):
    from playwright.sync_api import expect
    page, stub, _errors = _open(app, (400, "Your privacy rules could not be read. Try again in a minute."))
    expect(page.locator("#op-note")).to_be_visible()
    expect(page.locator("#op-note")).to_have_text(
        "Could not read the list: Your privacy rules could not be read. Try again in a minute.")
    expect(page.locator("#op-list li")).to_have_count(0)
    stub.serve_page("opened", LIST)
    page.evaluate("settingsPage('routing', true)")     # the redraw that a change of the status light asks for
    expect(page.locator("#op-list li")).to_have_count(2)
    expect(page.locator("#op-note")).to_have_text("")


@pytest.mark.parametrize("answer", [{"label": AGAIN, "threads": []}, (403, "this device does not press card buttons")])
def test_with_nothing_opened_or_no_right_to_act_the_page_has_no_list(app, answer):
    from playwright.sync_api import expect
    page, _stub, _errors = _open(app, answer)
    expect(page.locator("#settings-default")).to_be_visible()
    expect(page.locator("#opened")).to_be_hidden()


def test_a_bot_without_the_list_is_not_asked_for_it(app):
    from playwright.sync_api import expect
    page, _stub, errors = app(settings=True)
    page.wait_for_selector("html[data-placed]", state="attached")
    _models(page)
    expect(page.locator("#opened")).to_be_hidden()
    assert not errors, errors
