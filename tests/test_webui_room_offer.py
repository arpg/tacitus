"""A room for a new project on Home, as a person sees it (docs/webchat.md, A
room for a new project): a project made outside a chat turn has no room,
and Home lists it once as "New project", its name, "Open a room for it?"
with Open a room and Not now on its row. Open a room opens the room once
(the bot's hook), says where it is, and the room shows with the other
rooms; Not now takes the offer off Home, waits for its Undo, and then the
offer stays gone, a reload too. On a phone 382 px wide and on a wide
window; a device that may not press card buttons sees them locked.

The bot's own code answers (tests/webui_stub_server.py, `home_src`,
`one_list`): Home, the item and the choices are home_screen's and
home_items' over made-up sources; Home's hook for a room is the stub's,
which opens it as the bot does (a `channel` event). Made-up data only."""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import home_fixtures as F  # noqa: E402
import webui_stub_server as W  # noqa: E402
from webui_browser import (  # noqa: E402,F401  (the fixtures)
    SIDEWAYS, app, browser, open_item, open_today, settled, stub_factory, wait_for,
)

CLOCK = {"timezone_id": F.ZONE_NAME}
SIZES = {"phone": {"viewport": {"width": 382, "height": 800},
                   "context": {"has_touch": True, "is_mobile": True, "device_scale_factor": 3, **CLOCK}},
         "wide": {"viewport": {"width": 1280, "height": 800}, "context": CLOCK}}
OFFER = ".h-main .h-block[data-ref='room:harbor-survey']"
LONG = ".h-main .h-block[data-ref='room:lighthouse-study']"
LONG_NAME = "A made up programme on the careful survey of every lighthouse along a very long coast"
OPENED = "Opened a room for Harbor survey. It is in your list of rooms."
NOT_NOW = "Not now. Tacitus will not ask about this project again."


def made(pid: str, name: str, hours_ago: float) -> dict:
    """A project as Home reads it from the store, made `hours_ago` before
    the fixtures' afternoon."""
    at = datetime.fromtimestamp(F.at(13, 10) - hours_ago * 3600, timezone.utc)
    return {"id": pid, "name": name, "status": "active", "horizon": "project", "parent": None,
            "parent_status": None, "created": at.strftime("%Y-%m-%dT%H:%M:%SZ"), "room": False}


def sources(tz=""):
    """One list's afternoon with two projects made today outside a chat
    turn, neither with a room yet."""
    got = F.sources("normal", dm=W.DM, main=W.MAIN)
    got.one_list = True
    got.projects = [made("harbor-survey", "Harbor survey", 2), made("lighthouse-study", LONG_NAME, 5)]
    return got


def offer_app(app, size):
    from playwright.sync_api import expect
    page, stub, errors = app(home_src=sources, one_list=True, **SIZES[size])
    expect(page.locator("#live.on")).to_be_attached()
    open_today(page)
    expect(page.locator(OFFER)).to_be_visible()
    settled(page)
    return page, stub, errors


def rooms_list(page, size):
    """The projects' colours in the top bar (the ones that fit its line)."""
    return page.locator("#channel-list .chip.room .c-name")


@pytest.mark.parametrize("size", list(SIZES))
def test_home_asks_once_about_a_room_for_a_new_project(app, size):
    from playwright.sync_api import expect
    page, stub, errors = offer_app(app, size)
    block = page.locator(OFFER)
    expect(block.locator(".h-reason")).to_have_text("A new project with no room")
    expect(block.locator(".h-title")).to_have_text("Harbor survey")
    block.locator(".h-menu").click()                                              # its choices, under the row's menu
    expect(block.locator("[data-part='row'] .btn")).to_have_text(["Open a room", "Not now"])
    page.locator(LONG).locator(".h-menu").click()
    expect(page.locator(".h-main .h-block[data-ref^='room:']")).to_have_count(2)   # one offer per project
    # a long name is cut on a word and wraps inside the phone's width
    expect(page.locator(LONG).locator(".h-title")).to_have_text("A made up programme on the careful survey of every…")
    wait_for(lambda: page.evaluate(SIDEWAYS)[0], equals=0)
    wait_for(lambda: page.evaluate("$('thread-list').scrollWidth - $('thread-list').clientWidth"), equals=0)
    tall = 44 if size == "phone" else 0                                   # a finger presses each button on a phone
    for sel in (OFFER, LONG):
        wait_for(lambda: all(b.bounding_box()["height"] >= tall and b.bounding_box()["x"] >= 0 and
                             b.bounding_box()["x"] + b.bounding_box()["width"] <= SIZES[size]["viewport"]["width"]
                             for b in page.locator(sel).locator("[data-part='row'] .btn").all()), msg=sel)
    # opened, it says what a room is; nothing reads further, no model is asked
    pane = open_item(page, "room:harbor-survey")
    expect(block.locator("> a")).to_have_attribute("aria-current", "true")
    expect(pane.locator("[data-part='brief'] p").first).to_have_text(
        "Harbor survey is a new project. It has no room yet.")
    expect(pane.locator("[data-part='brief'] li").last).to_have_text(
        "A room keeps the talk about one project in one place.")
    settled(page)
    assert stub.deeper_posts == []
    assert stub.room_presses == []
    assert not errors, errors


@pytest.mark.parametrize("size", list(SIZES))
def test_open_a_room_opens_it_once_and_the_offer_goes(app, size):
    from playwright.sync_api import expect
    page, stub, errors = offer_app(app, size)
    block = page.locator(OFFER)
    block.locator(".h-menu").click()
    block.get_by_role("button", name="Open a room", exact=True).click()
    wait_for(lambda: stub.room_presses, equals=["harbor-survey"])
    expect(block.locator(".h-said")).to_have_text(OPENED)               # its line alone
    expect(block.locator("[data-part='row'] .btn")).to_have_count(0)
    names = rooms_list(page, size)
    expect(names.filter(has_text="harbor-survey")).to_have_count(1)
    expect(names.filter(has_text="harbor-survey")).to_be_visible()
    page.reload()
    open_today(page)
    expect(page.locator(LONG)).to_be_visible()                          # Home drawn again, the other offer kept
    expect(page.locator(OFFER)).to_have_count(0)
    if size == "phone":
        page.locator("#today-close").click()
    page.click("#all-rooms")  # after a reload a project with no message yet is in the explorer, if not on the bar
    expect(page.locator("#explorer .ex-row", has_text="harbor-survey")).to_have_count(1)
    page.keyboard.press("Escape")
    settled(page)
    wait_for(lambda: stub.room_presses, equals=["harbor-survey"])       # pressed once, opened once
    assert not errors, errors


@pytest.mark.parametrize("size", list(SIZES))
def test_not_now_takes_the_offer_away_for_good(app, size):
    from playwright.sync_api import expect
    import home_items as I
    page, stub, errors = offer_app(app, size)
    block = page.locator(OFFER)
    block.locator(".h-menu").click()
    block.get_by_role("button", name="Not now", exact=True).click()
    expect(block.locator(".h-said")).to_have_text(NOT_NOW)
    expect(block.get_by_role("button", name="Undo")).to_be_visible()
    wait_for(lambda: [a["choice"] for a in stub.acts], equals=["not_now"])
    page.reload()                                                        # inside the Undo window: off Home
    open_today(page)
    expect(page.locator(LONG)).to_be_visible()
    expect(page.locator(OFFER)).to_have_count(0)
    stub.clock_offset += I.UNDO_S + 1                                    # the window ends; Home's tick writes it
    stub.real.acts.commit_due()
    wait_for(lambda: list((stub.home_meta.get("room-offers") or {}).get("not_now") or {}),
             equals=["harbor-survey"])
    page.reload()
    open_today(page)
    expect(page.locator(LONG)).to_be_visible()
    expect(page.locator(OFFER)).to_have_count(0)
    settled(page)
    assert stub.room_presses == []                                       # no room was opened
    assert not errors, errors


def test_a_device_that_may_not_press_card_buttons_sees_the_offer_locked(app):
    """A phone paired through the relay below "all": the offer's buttons are
    locked, as every Home choice is, with the line that says where to allow
    it."""
    from playwright.sync_api import expect
    page, stub, errors = offer_app(app, "phone")
    page.evaluate("S.me.card_actions = false")
    block = page.locator(OFFER)
    page.evaluate("renderThreads()")                                    # drawn again with the device's rule
    block.locator(".h-menu").click()
    for name in ("Open a room", "Not now"):
        expect(block.get_by_role("button", name=name, exact=True)).to_be_disabled()
    expect(block.locator("[data-part='row'] .card-note")).to_contain_text("does not press card buttons")
    settled(page)
    assert stub.room_presses == []
    assert not errors, errors


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
