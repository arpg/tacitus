"""Follow where I am in the web app (docs/webchat.md, The sky), as a person
sees it: Home sends this device's time zone and its own key with each read;
when Home asks and the browser already may tell where it is, the place goes
rounded on the device to 0.1 degree; without that permission nothing is
sent and Settings offers the tap that opens the browser's own prompt; when
the browser says no, Settings says where to change it; and the switch
saves. Stubbed permissions, place and time zone; web-first waits only."""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import home_fixtures as F  # noqa: E402
from test_sky import NOON, state, tile  # noqa: E402
from webui_browser import app, browser, stub_factory, wait_for  # noqa: E402,F401  (the fixtures)

LISBON = {"latitude": 38.7223, "longitude": -9.1393}
AWAY = {"timezone_id": "Europe/Lisbon", "has_touch": True, "is_mobile": True}
DENIED = ("Object.defineProperty(navigator, 'permissions', { configurable: true, value: { query: "
          "() => Promise.resolve({ state: 'denied' }) } });")


def home_asking(want=True) -> dict:
    import webui_stub_server as W
    p = F.payload("normal", dm=W.DM, main=W.MAIN)
    p["sky"] = {**tile(NOON, state("sky")), "want": want}
    return p


def test_home_sends_this_devices_place_rounded_when_asked_and_the_browser_may(app):
    from playwright.sync_api import expect
    page, stub, errors = app(home=home_asking(), viewport={"width": 390, "height": 844},
                             context={**AWAY, "permissions": ["geolocation"], "geolocation": LISBON})
    expect(page.locator(".h-greet")).to_be_visible()
    wait_for(lambda: stub.heres)
    sent = stub.heres[0]
    assert sent == {"lat": 38.7, "lon": -9.1, "tz": "Europe/Lisbon", "dev": sent["dev"], "auto": True}  # 0.1 degree, here
    assert re.fullmatch(r"[0-9a-f]{16}", sent["dev"])
    wait_for(lambda: stub.home_gets and stub.home_gets[0]["tz"] == "Europe/Lisbon" and stub.home_gets[0]["dev"] == sent["dev"])
    assert not errors, errors


def test_home_does_not_ask_for_a_place_it_did_not_ask_for(app):
    from playwright.sync_api import expect
    page, stub, errors = app(home=home_asking(want=False), viewport={"width": 390, "height": 844},
                             context={**AWAY, "permissions": ["geolocation"], "geolocation": LISBON})
    expect(page.locator(".h-greet")).to_be_visible()
    wait_for(lambda: stub.home_gets and stub.home_gets[0]["dev"])  # the zone and the key go with every read
    page.wait_for_timeout(400)
    assert stub.heres == []
    assert not errors, errors


def test_without_the_permission_nothing_is_sent_and_settings_offers_the_tap(app):
    from playwright.sync_api import expect
    page, stub, errors = app(home=home_asking(), viewport={"width": 390, "height": 844}, context=AWAY)
    expect(page.locator(".h-greet")).to_be_visible()
    page.wait_for_timeout(400)
    assert stub.heres == []  # Home never opens the browser's prompt on its own
    page.click("#menu")
    page.click("#open-settings")
    page.click("#go-home")
    allow = page.get_by_role("button", name="Follow this device")
    expect(allow).to_be_visible()
    expect(page.locator("#sky-rows")).to_contain_text("Tacitus keeps them on your computer for the sky and sends them nowhere")
    page.context.grant_permissions(["geolocation"])
    page.context.set_geolocation(LISBON)
    allow.click()  # his tap: the browser's own prompt, here granted
    wait_for(lambda: stub.heres)
    assert stub.heres[0]["auto"] is True and (stub.heres[0]["lat"], stub.heres[0]["lon"]) == (38.7, -9.1)
    expect(allow).to_be_hidden()
    assert not errors, errors


def test_when_the_browser_says_no_settings_says_where_to_change_it(app):
    from playwright.sync_api import expect
    page, stub, errors = app(home=home_asking(), viewport={"width": 390, "height": 844}, context=AWAY, init=DENIED)
    expect(page.locator(".h-greet")).to_be_visible()
    page.click("#menu")
    page.click("#open-settings")
    page.click("#go-home")
    expect(page.locator("#sky-following")).to_contain_text("you can allow it in its settings for this site")
    expect(page.get_by_role("button", name="Follow this device")).to_be_hidden()
    page.wait_for_timeout(200)
    assert stub.heres == []
    assert not errors, errors


def test_follow_where_i_am_is_a_switch_that_saves(app):
    from playwright.sync_api import expect
    page, stub, errors = app(home=home_asking(want=False), viewport={"width": 390, "height": 844}, context=AWAY)
    page.click("#menu")
    page.click("#open-settings")
    page.click("#go-home")
    follow = page.get_by_role("switch", name="Follow where I am")
    expect(follow).to_be_checked()
    follow.click()
    wait_for(lambda: stub.sky_posts)
    assert stub.sky_posts == [{"follow": False}]
    expect(follow).not_to_be_checked()
    expect(page.get_by_role("button", name="Follow this device")).to_be_hidden()  # off: nothing to allow
    assert not errors, errors


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
