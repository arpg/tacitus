"""The sky tile on Home in the web app, as a person sees it (docs/webchat.md,
The sky): a clear day, a clear night with its moon, rain and snow beside the
day at a folded and an open phone's width in both themes, its box held while
the weather comes, no tile when it is off, its motion only on screen and
never with reduced motion, "Where am I?" sending this device's place on a
tap alone, and its part of Home's Settings page. The tiles are the bot's own
(preprocessor/sky.py over made-up places, tests/test_sky.py)."""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import home_fixtures as F  # noqa: E402
from test_sky import EVENING, NOON, state, tile, weather  # noqa: E402
from webui_browser import SIDEWAYS, app, browser, settled, stub_factory, wait_for  # noqa: E402,F401  (the fixtures)

CLOCK = {"timezone_id": "America/Denver"}
PHONE_CTX = {**CLOCK, "has_touch": True, "is_mobile": True}
HERE = {"latitude": 40.0149, "longitude": -105.2712}


def skies() -> dict:
    """The four skies the owner asked to see, as the bot builds them."""
    return {
        "day": tile(NOON, state(w=weather(NOON, 0, 12.0, rows=[(0, 13), (1, 14)]))),
        "night": tile(EVENING, state(w=weather(EVENING, 0, -3.0, rows=[(0, -4), (1, -6)]))),
        "rain": tile(NOON, state(w=weather(NOON, 63, 7.0, rows=[(63, 7), (61, 7), (3, 6)]))),
        "snow": tile(EVENING, state(w=weather(EVENING, 73, -4.0, rows=[(73, -4)] * 14))),
    }


def home_with(sky) -> dict:
    import webui_stub_server as W
    p = F.payload("normal", dm=W.DM, main=W.MAIN)
    p["sky"] = sky
    return p


def box(page, sel: str) -> dict:
    return page.locator(sel).first.bounding_box()


USE = "getComputedStyle(document.querySelector('.h-sky use[href$=\"#rain\"]'))"


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [390, 669])
def test_the_tile_draws_day_night_rain_and_snow_beside_the_day(app, width, scheme):
    from playwright.sync_api import expect
    page, stub, errors = app(home=home_with(None), viewport={"width": width, "height": 800},
                             context={**PHONE_CTX, "color_scheme": scheme})
    expect(page.locator(".h-greet")).to_be_visible()
    for name, s in skies().items():
        stub.set_home(home_with(s))
        sky = page.locator(".h-sky")
        expect(sky).to_have_attribute("aria-label", s["say"])
        expect(sky).to_have_attribute("role", "img")
        expect(sky).to_have_class(re.compile(rf"\bsky-{s['time']}\b"))
        wait_for(lambda: "gray" in sky.get_attribute("class").split(), equals=s["gray"], msg=name)
        wait_for(lambda: [u.get_attribute("href") for u in sky.locator("use").all()], equals=[f"sky.svg#{i}" for i in s["sprites"]])
        expect(sky.locator("b")).to_have_text(s["temp"])
        expect(sky).to_contain_text(s["line"])
        expect(sky).to_contain_text(s["label"])
        def placed():
            win, tb, day = box(page, ".sky-win"), sky.bounding_box(), box(page, ".h-day")
            return ((round(win["width"]), round(win["height"])) == (48, 48) and tb["x"] >= 0
                    and tb["x"] + tb["width"] <= width
                    and day["x"] + day["width"] <= tb["x"] + 1)  # the day and the tile side by side
        wait_for(placed, msg=name)
        wait_for(lambda: page.evaluate(SIDEWAYS)[0], equals=0, msg=name)
        # each layer takes its colour from the sheet's palette, never the default black
        wait_for(lambda: (fills := page.evaluate("[...document.querySelectorAll('.h-sky use')].map((u) => getComputedStyle(u).fill)"))
                 and "rgb(0, 0, 0)" not in fills, msg=name)
    assert not errors, errors


def test_the_tile_holds_its_box_and_nothing_moves_when_the_weather_comes(app):
    """The sky comes with Home; the weather after it lands in the same box:
    the greeting, the day's split and the tile's height stay where they
    were. The window holds its size before its art has loaded."""
    from playwright.sync_api import expect
    page, stub, errors = app(home=home_with(tile(NOON, state("sky"))), viewport={"width": 390, "height": 800},
                             context=PHONE_CTX)
    stub.files_served["sky.svg"] = b'<svg xmlns="http://www.w3.org/2000/svg"/>'  # the art not in yet
    expect(page.locator(".h-sky")).to_have_attribute("aria-label", re.compile(r"^Sun up, sunset at "))
    settled(page)
    before = {k: box(page, k) for k in (".h-greet", ".h-tally", ".h-sky", ".sky-win")}  # settled: the tile drawn, no read on its way
    assert (round(before[".sky-win"]["width"]), round(before[".sky-win"]["height"])) == (48, 48)
    stub.files_served.pop("sky.svg")
    stub.set_home(home_with(skies()["rain"]))
    expect(page.locator(".h-sky use[href$='#rain']")).to_have_count(1)
    settled(page)
    wait_for(lambda: {k: box(page, k) for k in (".h-greet", ".h-tally", ".sky-win")},
             equals={k: before[k] for k in (".h-greet", ".h-tally", ".sky-win")})
    wait_for(lambda: [box(page, ".h-sky")[k] for k in ("y", "height")], equals=[before[".h-sky"][k] for k in ("y", "height")])
    assert not errors, errors


@pytest.mark.parametrize("width", [390, 669])
def test_with_the_sky_off_there_is_no_tile_and_the_day_sits_on_the_greeting(app, width):
    from playwright.sync_api import expect
    page, stub, errors = app(home=home_with(None), viewport={"width": width, "height": 800}, context=PHONE_CTX)
    expect(page.locator(".h-greet")).to_be_visible()
    expect(page.locator(".h-sky")).to_have_count(0)
    wait_for(lambda: 0 <= box(page, ".h-greet")["y"] - (box(page, ".h-day")["y"] + box(page, ".h-day")["height"]) <= 8)  # no room kept for a tile that is not there
    assert not errors, errors


def test_the_sky_moves_only_on_screen(app):
    from playwright.sync_api import expect
    page, stub, errors = app(home=home_with(skies()["rain"]), viewport={"width": 390, "height": 560},
                             context=PHONE_CTX)
    expect(page.locator(".h-sky use[href$='#rain']")).to_have_count(1)
    wait_for(lambda: page.evaluate(f"{USE}.animationName"), equals="sky-fall")
    wait_for(lambda: page.evaluate(f"{USE}.animationPlayState"), equals="running")
    page.evaluate("$('thread-list').scrollTop = 100000")
    expect(page.locator(".h-sky")).to_have_class(re.compile(r"\bstill\b"))
    wait_for(lambda: page.evaluate(f"{USE}.animationPlayState"), equals="paused")
    page.evaluate("$('thread-list').scrollTop = 0")
    expect(page.locator(".h-sky")).not_to_have_class(re.compile(r"\bstill\b"))
    assert not errors, errors


def test_with_reduced_motion_the_sky_stands_still(app):
    from playwright.sync_api import expect
    page, stub, errors = app(home=home_with(skies()["rain"]), viewport={"width": 390, "height": 800},
                             context={**PHONE_CTX, "reduced_motion": "reduce"})
    expect(page.locator(".h-sky use[href$='#rain']")).to_have_count(1)
    wait_for(lambda: page.evaluate(f"{USE}.animationName"), equals="none")
    wait_for(lambda: page.evaluate("getComputedStyle(document.querySelector('.h-sky use[href$=\"#cloud-up\"]')).animationName"), equals="none")
    assert not errors, errors


def test_where_am_i_sends_this_devices_place_to_tacitus_on_a_tap_alone(app):
    from playwright.sync_api import expect
    md = {"kind": "travel", "until": "", "why": "time zone"}
    away = tile(NOON, state("sky"), md, device_zone="Europe/Lisbon")
    page, stub, errors = app(home=home_with(away), viewport={"width": 390, "height": 800},
                             context={**PHONE_CTX, "timezone_id": "Europe/Lisbon", "permissions": ["geolocation"],
                                      "geolocation": {"latitude": 38.7223, "longitude": -9.1393}})
    button = page.get_by_role("button", name=re.compile(r"Where am I\?"))
    expect(button).to_contain_text("near Lisbon")
    expect(button.locator(".sky-ask")).to_have_text("Where am I?")
    wait_for(lambda: button.bounding_box()["height"] >= 44)
    page.wait_for_timeout(300)
    assert stub.heres == []  # nothing is read or sent before the tap
    button.click()
    wait_for(lambda: stub.heres)
    assert stub.heres == [{"lat": 38.7223, "lon": -9.1393, "tz": "Europe/Lisbon"}]
    expect(page.locator("#toast")).to_have_text("Tacitus uses this place until you are back.")
    assert not errors, errors


def test_where_am_i_says_so_when_the_device_keeps_its_place(app):
    from playwright.sync_api import expect
    md = {"kind": "travel", "until": "", "why": "time zone"}
    away = tile(NOON, state("sky"), md, device_zone="Europe/Lisbon")
    page, stub, errors = app(home=home_with(away), viewport={"width": 390, "height": 800},
                             context={**PHONE_CTX, "timezone_id": "Europe/Lisbon"})
    page.context.clear_permissions()
    page.evaluate("() => { navigator.geolocation.getCurrentPosition = (ok, no) => no({ code: 1 }); }")  # he said no
    page.get_by_role("button", name=re.compile(r"Where am I\?")).click()
    expect(page.locator("#toast")).to_have_text("Tacitus could not get this device's location.")
    assert stub.heres == []
    assert not errors, errors


def test_settings_home_turns_the_sky_on_and_saves_the_place(app):
    from playwright.sync_api import expect
    note = "Until you save your place, the sky is the one near Denver, with no weather."
    page, stub, errors = app(home=home_with(None), viewport={"width": 390, "height": 844},
                             sky={"sky": "sky", "temp": "F", "wind": "mph", "place": None, "note": note},
                             context={**PHONE_CTX, "permissions": ["geolocation"], "geolocation": HERE})
    page.click("#menu")  # the drawer, on a phone
    page.click("#open-settings")
    page.click("#go-home")
    rows = page.locator("#sky-rows")
    expect(rows).to_be_visible()
    expect(rows.locator("input[value='sky']")).to_be_checked()
    expect(rows.locator("input[value='F']")).to_be_checked()
    expect(page.locator("#sky-note")).to_have_text(note)
    expect(rows).to_contain_text("It sends your place rounded to about 10 km, and nothing else about you.")
    rows.locator("label:has-text('Weather too')").click()
    wait_for(lambda: stub.sky_posts)
    assert stub.sky_posts == [{"sky": "weather"}]
    expect(page.locator("#sky-note")).to_have_text("Saved.")
    rows.locator("label:has-text('°C')").click()
    wait_for(lambda: len(stub.sky_posts) == 2)
    assert stub.sky_posts[1] == {"temp": "C"}
    page.click("#sky-here")
    expect(page.locator("#sky-lat")).to_have_value("40.015")
    expect(page.locator("#sky-lon")).to_have_value("-105.271")
    wait_for(lambda: len(stub.sky_posts), equals=2)  # the button only fills the boxes
    page.fill("#sky-name", "Pine Hollow")
    page.press("#sky-name", "Enter")  # saves the place, and leaves Settings open
    wait_for(lambda: len(stub.sky_posts) == 3)
    assert stub.sky_posts[2] == {"place": {"name": "Pine Hollow", "lat": "40.015", "lon": "-105.271"}}
    expect(page.locator("#settings")).to_be_visible()
    expect(page.locator("#sky-note")).to_have_text("Saved.")
    page.fill("#sky-lat", "north")
    page.click("#sky-save")
    wait_for(lambda: len(stub.sky_posts) == 4)
    expect(page.locator("#sky-note")).to_have_text("Not saved: Latitude and longitude are numbers, like 40.01 and -105.27.")
    wait_for(lambda: page.evaluate("""() => [...document.querySelectorAll('#sky-rows button, #sky-rows .seg label')]
      .filter((el) => el.getBoundingClientRect().height < 44).map((el) => el.textContent)"""), equals=[])
    wait_for(lambda: page.evaluate("[document.documentElement.scrollWidth - innerWidth, $('settings').scrollWidth - $('settings').clientWidth]"), equals=[0, 0])
    assert [e for e in errors if "status of 400" not in e] == []  # the refused place, as the browser logs it


def test_a_save_on_its_way_never_erases_what_the_owner_types_next(app):
    """The answer to a save comes back while the owner already types the
    next thing: it keeps his words in the boxes, and "Saved." shows only
    once this save is answered, never left from the one before."""
    from playwright.sync_api import expect
    page, stub, errors = app(home=home_with(None))
    page.click("#open-settings")
    page.click("#go-home")
    page.locator("#sky-rows label:has-text('°C')").click()
    expect(page.locator("#sky-note")).to_have_text("Saved.")
    stub.sky_delay = 0.6
    page.fill("#sky-name", "Pine Hollow")
    page.fill("#sky-lat", "40.015")
    page.fill("#sky-lon", "-105.271")
    page.click("#sky-save")
    wait_for(lambda: len(stub.sky_posts) == 2)
    expect(page.locator("#sky-note")).to_have_text("")  # the last save's word is gone while this one is on its way
    page.fill("#sky-lat", "40.1")  # the owner types on before the answer comes
    expect(page.locator("#sky-note")).to_have_text("Saved.")
    expect(page.locator("#sky-lat")).to_have_value("40.1")
    assert not errors, errors


def test_enter_in_a_settings_field_leaves_settings_open(app):
    """Settings is one dialog form: Enter in any of its fields used to
    submit it, and so close Settings. Now Enter leaves it open: on the
    Debug mode switch, on a choice, on any text field, and in the home
    place, where it saves the place as Save place does."""
    from playwright.sync_api import expect
    page, stub, errors = app(home=home_with(None), debug=True)
    page.click("#open-settings")
    page.focus("#debug")
    page.keyboard.press("Enter")
    expect(page.locator("#settings")).to_be_visible()
    page.click("#go-home")
    expect(page.locator("#sky-rows")).to_be_visible()
    page.focus("#home-rows input[value='dry']")
    page.keyboard.press("Enter")
    page.evaluate("() => { const f = document.createElement('input'); f.id = 'any-field'; $('home-settings').append(f); }")
    page.fill("#any-field", "words")
    page.press("#any-field", "Enter")  # a text field Settings may hold later
    page.wait_for_timeout(200)
    expect(page.locator("#settings")).to_be_visible()
    wait_for(lambda: stub.home_posts == [] and stub.sky_posts == [])  # Enter chose nothing and saved nothing
    page.fill("#sky-name", "Pine Hollow")
    page.fill("#sky-lat", "40.015")
    page.fill("#sky-lon", "-105.271")
    page.press("#sky-lon", "Enter")
    wait_for(lambda: stub.sky_posts)
    assert stub.sky_posts == [{"place": {"name": "Pine Hollow", "lat": "40.015", "lon": "-105.271"}}]
    expect(page.locator("#settings")).to_be_visible()
    expect(page.locator("#sky-note")).to_have_text("Saved.")
    assert not errors, errors


def test_a_bot_without_the_sky_shows_no_sky_settings(app):
    from playwright.sync_api import expect
    page, stub, errors = app(home=home_with(None), sky=False)
    page.click("#open-settings")
    page.click("#go-home")
    expect(page.locator("#home-rows")).to_be_visible()
    expect(page.locator("#sky-rows")).to_be_hidden()
    assert [e for e in errors if "status of 404" not in e] == []  # an older bot answers 404


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
