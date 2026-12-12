"""Home after work in the web app, as a person sees it (docs/webchat.md,
Home, After work): the short list under its evening heading, the next work
day's first things, what waits for the morning in the one fold with the
line that says so, the way to the whole list for this evening only and
back, the Settings row, finished events on the calendar, the day of the
last check-in, an old view that says when it was last updated, and the
phone and foldable widths. The payloads are the bot's own
(tests/home_fixtures.py, the `evening` state on a pinned Wednesday; the
bot's side is tests/test_home_evening.py). Made-up data only."""
from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import home_fixtures as F  # noqa: E402
from webui_browser import SIDEWAYS, SMALL_TARGETS, app, browser, open_today, stub_factory, wait_for  # noqa: E402,F401

WED = date(2026, 12, 2)
KEY = f"{(WED + timedelta(days=1)).isoformat()}T08:00"
CLOCK = {"timezone_id": F.ZONE_NAME}


@pytest.fixture(autouse=True)
def _wednesday():
    with F.on(WED):
        yield


def payload(full: str = "") -> dict:
    """The evening as the bot builds it; with `full`, for a device that
    asked for the whole list this evening."""
    import home_screen as H
    src = sources()
    src.full = full
    return H.build(src)


def sources():
    """The evening's sources, with no case store read."""
    import webui_stub_server as W
    src = F.sources("evening", dm=W.DM, main=W.MAIN)
    src.cases = []
    return src


def evening_app(app, **kw):
    kw.setdefault("context", CLOCK)
    def setup(stub):  # before the page reads Home: an evening kept on the device asks for it at once
        stub.home_full = lambda key: payload(key)
    return app(home=payload(), home_src=lambda tz: sources(), setup=setup, **kw)


def test_after_work_home_shows_the_short_list_tomorrow_and_the_rest_folded_for_the_morning(app):
    from playwright.sync_api import expect
    page, stub, errors = evening_app(app)
    expect(page.locator(".h-greet")).to_have_text(stub.home["greeting"]["text"])
    expect(page.locator(".h-tally")).to_have_attribute("aria-label", "5 done today, 2 for tonight. Open the first one.")
    expect(page.locator(".h-count")).to_contain_text("2 things for tonight")
    acts, left = page.locator(".h-actions .h-items"), page.locator(".h-list:not(.h-actions) .h-items")
    expect(acts.locator("> li")).to_have_count(2)  # tonight's two both wait for a tap: Actions lead
    expect(acts.locator("> li").first).to_contain_text("Re: Lab budget")
    expect(page.locator(".h-main h2").filter(has_text="For tonight")).to_have_text("For tonight (0)")
    expect(left).to_have_count(0)
    expect(page.locator(".h-list:not(.h-actions) .h-quiet")).to_have_text("Nothing else waits.")
    expect(page.locator(".h-tomorrow h2")).to_have_text("Tomorrow")
    expect(page.locator(".h-tomorrow p")).to_have_text(
        "First on the calendar: Planning call at 9:30. First on your list: Data access form.")
    expect(page.locator(".h-next:not(.h-tomorrow)")).to_have_count(0)  # no gap to fill tonight
    fold = page.locator("details.h-peek")
    expect(fold.locator("summary")).to_have_text("For the morning (4)")
    expect(fold).not_to_have_attribute("open", "")
    fold.locator("summary").click()
    expect(fold.locator(".h-fold-line")).to_have_text("These wait for the morning.")
    expect(fold.locator(".h-items > li")).to_have_count(4)  # nothing is hidden: one tap shows the rest
    expect(page.locator(".h-cal li.past")).to_have_count(2)  # the day's two meetings have ended
    expect(page.locator(".h-stale")).to_have_count(0)
    assert not errors, errors


def test_after_work_home_is_short_no_question_and_the_rest_is_a_line_each(app):
    """Greeting, the ring, the short list, the way to the whole list, the
    next work day, then the folds: no question of the day, and Since you
    last checked in and So far today one line each with their count, one
    tap away."""
    from playwright.sync_api import expect
    page, stub, errors = evening_app(app, viewport={"width": 390, "height": 844},
                                     context={"has_touch": True, "is_mobile": True, **CLOCK})
    expect(page.locator(".h-greet")).to_be_visible()
    open_today(page)
    expect(page.locator(".h-question")).to_have_count(0)
    since, done = page.locator("details.h-since"), page.locator("details.h-done")
    expect(since.locator("summary")).to_have_text("Since you last checked in at 8:12 AM (4)")
    expect(done.locator("summary")).to_have_text("So far today (5)")
    expect(since.locator("li").first).to_be_hidden()
    expect(done.locator(".h-block").first).to_be_hidden()
    done.locator("summary").click()
    expect(done.locator(".h-block")).to_have_count(5)
    parts = ".h-page .h-tally, .h-page .h-main > section, .h-page .h-shape, .h-page .h-side > *, .h-page > details"
    wait_for(lambda: page.evaluate("(sel) => [...document.querySelectorAll(sel)].map((el) => el.className.split(' ')"
                                   ".find((c) => c.startsWith('h-') && c !== 'h-card') || el.tagName)", parts),
             equals=["h-list", "h-list", "h-tally", "h-shape", "h-next", "h-since", "h-done", "h-cal", "h-report", "h-peek"])  # Actions, then the list
    stub.set_home(payload("2026-12-03T08:00"))  # the whole list: the day's Home again
    expect(page.locator(".h-question")).to_have_count(1)
    expect(page.locator("details.h-since summary")).to_contain_text("Since you last checked in at 8:12 AM")  # a line by day too
    assert not errors, errors


def test_the_whole_list_for_this_evening_and_back(app):
    from playwright.sync_api import expect
    page, stub, errors = evening_app(app)
    page.get_by_role("button", name="Show the whole list").click()
    expect(page.locator(".h-main h2").filter(has_text="Left for you")).to_have_text("Left for you (4)")  # and Actions (2)
    wait_for(lambda: stub.home_gets and stub.home_gets[-1].get("full") == KEY)
    expect(page.locator("details.h-peek")).to_have_count(0)
    expect(page.locator(".h-next h2")).to_have_text("The rest of today")
    # remembered on this device for this evening: a new visit asks for it again
    page.reload()
    expect(page.locator(".h-main h2").filter(has_text="Left for you")).to_have_text("Left for you (4)")  # and Actions (2)
    wait_for(lambda: stub.home_gets[-1]["full"], equals=KEY)
    page.get_by_role("button", name="Show the short list").click()
    expect(page.locator(".h-main h2").filter(has_text="For tonight")).to_have_text("For tonight (0)")
    wait_for(lambda: "full" not in stub.home_gets[-1])
    wait_for(lambda: page.evaluate("localStorage.getItem('tacitus-home-full')"), equals="")
    assert not errors, errors


def test_settings_home_turns_the_short_list_after_work_off_and_on(app):
    from playwright.sync_api import expect
    page, stub, errors = evening_app(app)
    page.click("#open-settings")
    page.click("#go-home")
    expect(page.locator("#home-rows input[name='evening'][value='short']")).to_be_checked()
    page.click("#home-rows label:has-text('Everything')")
    wait_for(lambda: stub.home_posts)
    wait_for(lambda: stub.home_posts == [{"evening": "whole"}] and stub.home_settings["evening"] == "whole")
    expect(page.locator("#home-note")).to_have_text("Saved.")
    page.click("#home-rows label:has-text('A short list')")
    wait_for(lambda: len(stub.home_posts) == 2)
    assert stub.home_posts[1] == {"evening": "short"}
    assert not errors, errors


def test_an_old_view_says_when_it_was_last_updated_and_is_read_again(app):
    """A view kept past the moment its words change (the bot's
    `stale_after`, counted from when the page read it) says when it is
    from, and coming back to Home reads it again."""
    from playwright.sync_api import expect
    page, stub, errors = evening_app(app)
    expect(page.locator(".h-greet")).to_be_visible()
    open_today(page)
    reads = len(stub.home_gets)
    page.evaluate("S.homeGot -= 5 * 3600e3; renderThreads()")  # the phone slept five hours
    expect(page.locator(".h-stale")).to_have_text("Last updated 6:30 PM.")
    page.evaluate("enterHome()")
    wait_for(lambda: len(stub.home_gets) > reads)
    expect(page.locator(".h-stale")).to_have_count(0)
    assert not errors, errors


def test_the_last_check_in_names_its_day(app):
    from playwright.sync_api import expect
    page, stub, errors = evening_app(app)
    p = payload()
    p["since"] = {"at": F.at(21, 40, -1), "day": "yesterday", "lines": [{"text": "Tacitus closed 2 items."}]}
    stub.set_home(p)
    expect(page.locator(".h-since summary")).to_have_text("Since you last checked in yesterday at 9:40 PM (1)")
    assert not errors, errors


@pytest.mark.parametrize("width,height", [(382, 800), (390, 844), (669, 951), (951, 669)])
def test_the_evening_fits_a_phone_and_a_foldable_and_every_control_takes_a_finger(app, width, height):
    from playwright.sync_api import expect
    page, stub, errors = evening_app(app, viewport={"width": width, "height": height},
                                     context={"has_touch": True, "is_mobile": True, **CLOCK})
    expect(page.locator(".h-greet")).to_be_visible()
    open_today(page)
    page.evaluate("document.querySelectorAll('details.h-card').forEach((d) => { d.open = true; })")
    wait_for(lambda: page.evaluate(SIDEWAYS)[0], equals=0)
    wait_for(lambda: page.evaluate("$('thread-list').scrollWidth - $('thread-list').clientWidth"), equals=0)
    page.evaluate("$('thread-list').style.height = 'auto'; $('thread-list').style.overflow = 'visible'")
    wait_for(lambda: page.evaluate(SMALL_TARGETS.replace("a.thread-item", "a.thread-item, .h-page a, .h-item, .h-shape .btn")),
             equals=[], msg=width)
    assert not errors, errors
