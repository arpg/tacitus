"""The forecast line in the web app, as a person sees it (docs/webchat.md,
Weather): one quiet line at the very top of Today, in the tray on a phone
and in the column beside chat on a wide window, and nothing over chat: no
picture, no date, no place label, no temperature beside it and no sun line,
anywhere; no line with weather off, with no place, or once the reading is
old; the place before the line only away from home; a long line wrapping
inside Today; "Where am I?" in the line's place on a trip with no place,
sending this device's place on a tap alone; the line at the top of a
project's Today too; and Weather's part of Home's Settings page: one
switch, the units, Follow where I am and the home place. The lines are the
bot's own (preprocessor/sky.py over made-up places, tests/test_sky.py)."""
from __future__ import annotations

import re
import sys
from datetime import date
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import home_fixtures as F  # noqa: E402
from test_sky import NOON, K, state, tile, weather  # noqa: E402
from webui_browser import SIDEWAYS, app, browser, open_today, settled, stub_factory, wait_for  # noqa: E402,F401  (the fixtures)

CLOCK = {"timezone_id": "America/Denver"}
PHONE_CTX = {**CLOCK, "has_touch": True, "is_mobile": True}
HERE = {"latitude": 40.0149, "longitude": -105.2712}
TRAVEL = {"kind": "travel", "until": "", "why": "time zone"}
LISBON = {"lat": 38.72, "lon": -9.14, "tz": "Europe/Lisbon", "at": NOON - 3600}
LATER = [(2, 12), (61, 11), (63, 10)]  # dry now, rain from the second hour to the end of the day


def rain(rows=LATER, **kw) -> dict:
    """The bot's line at home with rain later."""
    return tile(NOON, state(w=weather(NOON, 2, 12.0, rows=rows, **kw)))


RAIN = rain(LATER + [(3, 9)])  # "Rain 3 to 5 pm"
ASKS = tile(NOON, state(), TRAVEL, device_zone="Europe/Lisbon")  # a trip with no place


def home_with(sky) -> dict:
    import webui_stub_server as W
    p = F.payload("normal", dm=W.DM, main=W.MAIN)
    p["forecast"] = sky
    return p


def opened(app, sky, width=382, **ctx):
    """The app with Home's `forecast`, at a phone's width (touch) or a computer's, once Home is read."""
    phone = width < 1000
    page, stub, errors = app(home=home_with(sky), viewport={"width": width, "height": 678 if phone else 800},
                             context={**(PHONE_CTX if phone else CLOCK), **ctx})
    page.wait_for_selector("html[data-placed]", state="attached")
    wait_for(lambda: page.evaluate("Boolean(S.home)"))
    return page, stub, errors


# Where the conversation's header starts under the top of its pane, and everything drawn that the picture, the date, the
# place label or the old words over chat were made of.
OVER_CHAT = """() => { const t = $('thread').getBoundingClientRect(), b = document.querySelector('#thread > .bar').getBoundingClientRect();
  return [Math.round(b.top - t.top), document.querySelectorAll('#chat-sky, .h-scene, .h-sky, .h-day, .h-hello.scene, .sky-words, #thread .h-fore, svg use[href*="sky"], svg use[href*="scenery"]').length]; }"""
# Today's first words: the class of the first thing in its list's column, and whether the line ends above the count line.
TOP = """() => { const main = document.querySelector('#thread-list .h-main'), f = main.querySelector('.h-fore'), c = main.querySelector('.h-count-head');
  return [main.firstElementChild.className, Boolean(f) && f.getBoundingClientRect().bottom <= c.getBoundingClientRect().top]; }"""
QUIET = """() => { const f = getComputedStyle(document.querySelector('.h-fore')), c = getComputedStyle(document.querySelector('.h-count-head h2'));
  return parseFloat(f.fontSize) < parseFloat(c.fontSize) && Number(f.fontWeight) < Number(c.fontWeight); }"""
FETCHED = "performance.getEntriesByType('resource').map((r) => r.name).filter((n) => /sky\\.(css|svg)|scenery\\//.test(n))"


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [382, 390, 669, 951, 1280])
def test_the_forecast_is_one_quiet_line_at_the_top_of_today_and_nothing_stands_over_chat(app, width, scheme):
    """On a phone, a phone on its side and a computer: the conversation
    starts right under the top bar, with no picture, no date, no place
    label and no words over it; the forecast is the first thing in Today,
    above the count line, which heads the list at every width; and no
    date, sun time, temperature or time of the reading stands beside it."""
    from playwright.sync_api import expect
    page, stub, errors = opened(app, RAIN, width, color_scheme=scheme)
    assert RAIN == {"line": "Rain 3 to 5 pm", "ask": ""}
    wait_for(lambda: page.evaluate(OVER_CHAT), equals=[0, 0])
    line = page.locator(".h-fore")
    expect(line).to_have_count(1)
    if page.evaluate("!docked()"):
        expect(line).to_be_hidden()  # on a phone it is in the tray, never over chat
        open_today(page)
    expect(line).to_be_visible()
    expect(line).to_have_text("Rain 3 to 5 pm")  # the line alone: no "54°" now, no "at 12:09 pm", no place at home
    expect(line).to_have_js_property("tagName", "P")
    wait_for(lambda: page.evaluate(TOP), equals=["h-fore", True])
    wait_for(lambda: page.evaluate(QUIET))
    head = page.locator("#thread-list .h-count-head h2")
    expect(head).to_be_visible()
    expect(head).to_have_text(stub.home["heading"])
    day = date.fromisoformat(stub.home["date"])
    said = page.locator("body")
    for gone in (f"{day:%A}, {day:%B} {day.day}", "Sunset", "Sunrise", "Pine Hollow", "near Denver"):
        expect(said).not_to_contain_text(gone)
    wait_for(lambda: page.evaluate(OVER_CHAT), equals=[0, 0])
    wait_for(lambda: page.evaluate(FETCHED), equals=[])  # no picture is fetched
    wait_for(lambda: page.evaluate(SIDEWAYS), equals=[0, 0])
    assert not errors, errors


@pytest.mark.parametrize("width", [382, 1280])
def test_no_line_shows_with_weather_off_with_no_place_or_once_the_reading_is_old(app, width):
    """Each as the bot answers it: weather off; on with no place anybody
    gave; a reading over three hours old (no sun line takes its place).
    Today then starts with its list."""
    from playwright.sync_api import expect
    page, stub, errors = opened(app, RAIN, width)
    open_today(page)
    line = page.locator(".h-fore")
    expect(line).to_have_text("Rain 3 to 5 pm")
    off = tile(NOON, state("off", w=weather(NOON, 2, 12.0, rows=LATER)))
    no_place = tile(NOON, state(place=None, w=weather(NOON, 2, 12.0, rows=LATER)))
    old = rain(age=K.STALE_S + 60)
    assert (off, no_place, old) == (None, {"line": "", "ask": ""}, {"line": "", "ask": ""})
    for sky in (off, no_place, old):
        stub.set_home(home_with(sky))
        expect(line).to_have_count(0)
        wait_for(lambda: page.evaluate("document.querySelector('#thread-list .h-main').firstElementChild.className"),
                 equals="h-card h-list")
        expect(page.locator("#thread-list")).not_to_contain_text("Sunset")
        stub.set_home(home_with(RAIN))
        expect(line).to_have_text("Rain 3 to 5 pm")
    assert not errors, errors


def test_the_line_names_the_place_only_when_the_forecast_is_not_for_home(app):
    from playwright.sync_api import expect
    at_home = rain()
    away = tile(NOON, state(w=weather(NOON, 2, 12.0, rows=LATER, place=LISBON), trip=LISBON), TRAVEL, device_zone="Europe/Lisbon")
    page, stub, errors = opened(app, at_home)
    open_today(page)
    expect(page.locator(".h-fore")).to_have_text("Rain from 3 pm")
    stub.set_home(home_with(away))
    expect(page.locator(".h-fore")).to_have_text("Near Lisbon: rain from 9 pm")
    assert not errors, errors


@pytest.mark.parametrize("width", [382, 951, 1280])
def test_a_long_line_wraps_inside_today(app, width):
    """The longest the bot writes, a far place and a spell with both its
    hours: it stays inside Today's pane, in the tray and in the slim
    column, and nothing scrolls sideways."""
    from playwright.sync_api import expect
    long = {"line": "Near Port of Spain: heavy snow 11:30 am to 12:30 pm", "ask": ""}
    page, stub, errors = opened(app, long, width)
    open_today(page)
    expect(page.locator(".h-fore")).to_have_text(long["line"])
    inside = """() => { const f = document.querySelector('.h-fore').getBoundingClientRect(), p = $('thread-list').getBoundingClientRect();
      return f.left >= p.left && f.right <= p.right && f.width > 0 && $('thread-list').scrollWidth <= $('thread-list').clientWidth; }"""
    wait_for(lambda: page.evaluate(inside))
    wait_for(lambda: page.evaluate(SIDEWAYS), equals=[0, 0])
    assert not errors, errors


def test_a_projects_today_has_the_line_at_its_top_and_no_date(app):
    from playwright.sync_api import expect
    page, stub, errors = opened(app, RAIN)
    page.locator("#channel-list .chip.room", has_text="Example project").click()
    open_today(page)
    expect(page.locator(".h-lens .h-greet")).to_have_text("Example project")
    expect(page.locator(".h-lens .h-hello > :first-child")).to_have_text("Rain 3 to 5 pm")
    expect(page.locator(".h-fore")).to_have_count(1)
    expect(page.locator(".h-day")).to_have_count(0)
    assert not errors, errors


@pytest.mark.parametrize("width", [390, 1280])
def test_where_am_i_sends_this_devices_place_to_tacitus_on_a_tap_alone(app, width):
    """On a trip with no place the line's slot says so and asks: one
    button, a finger high, at the top of Today."""
    from playwright.sync_api import expect
    assert ASKS == {"line": "No forecast for this trip yet.", "ask": "Where am I?"}
    page, stub, errors = opened(app, ASKS, width, timezone_id="Europe/Lisbon", permissions=["geolocation"],
                                geolocation={"latitude": 38.7223, "longitude": -9.1393})
    open_today(page)
    button = page.get_by_role("button", name="No forecast for this trip yet. Where am I?")
    expect(button).to_be_visible()
    expect(button.locator(".sky-ask")).to_have_text("Where am I?")
    expect(page.locator(".h-fore")).to_have_count(1)
    wait_for(lambda: button.bounding_box()["height"] >= 44)
    wait_for(lambda: page.evaluate(TOP)[0], equals="h-fore")
    settled(page)
    assert stub.heres == []  # nothing is read or sent before the tap
    button.click()
    wait_for(lambda: stub.heres)
    assert stub.heres == [{"lat": 38.7223, "lon": -9.1393, "tz": "Europe/Lisbon"}]
    expect(page.locator("#toast")).to_have_text("Tacitus uses this place until you are back.")
    assert not errors, errors


def test_where_am_i_says_so_when_the_device_keeps_its_place(app):
    from playwright.sync_api import expect
    page, stub, errors = opened(app, ASKS, 390, timezone_id="Europe/Lisbon")
    page.context.clear_permissions()
    page.evaluate("() => { navigator.geolocation.getCurrentPosition = (ok, no) => no({ code: 1 }); }")  # he said no
    open_today(page)
    page.get_by_role("button", name=re.compile(r"Where am I\?")).click()
    expect(page.locator("#toast")).to_have_text("Tacitus could not get this device's location.")
    assert stub.heres == []
    assert not errors, errors


def test_a_phone_that_slept_reads_today_again_so_an_old_line_does_not_stay(app):
    """The bot drops the line once its reading is three hours old; a phone
    that slept through that reads Today again when it is opened."""
    from playwright.sync_api import expect
    page, stub, errors = opened(app, RAIN)
    open_today(page)
    expect(page.locator(".h-fore")).to_have_text("Rain 3 to 5 pm")
    wait_for(lambda: page.evaluate("S.homeAt > 0"))
    page.locator("#today-close").click()
    stub.home = home_with(rain(age=K.STALE_S + 60))  # what the bot answers now; no event reached the sleeping phone
    page.evaluate("S.homeGot -= 5 * 3600e3; S.homeAt -= 5 * 3600e3")  # the phone slept five hours
    reads = len(stub.home_gets)
    open_today(page)
    wait_for(lambda: len(stub.home_gets) > reads)
    expect(page.locator(".h-fore")).to_have_count(0)
    expect(page.locator(".h-stale")).to_have_count(0)  # no line about it either
    assert not errors, errors


# ── Settings, Home, Weather ──────────────────────────────────────────

SHOWN = """() => [...document.querySelectorAll('#sky-rows > li')].map((li) => li.getBoundingClientRect().height > 0)"""


def test_settings_home_has_weather_as_one_switch_with_the_units_follow_and_the_home_place(app):
    """Weather is one switch, on by default; under it the units, Follow
    where I am and the home place, and nothing of a scenery. Off leaves
    the switch alone on the page."""
    from playwright.sync_api import expect
    note = "No forecast until you save your home place, or your phone says where it is."
    page, stub, errors = app(home=home_with(None), viewport={"width": 390, "height": 844},
                             context={**PHONE_CTX, "permissions": ["geolocation"], "geolocation": HERE,
                                      "service_workers": "block"})  # the failed save below is routed
    page.click("#open-settings")
    page.click("#go-home")
    rows = page.locator("#sky-rows")
    expect(rows).to_be_visible()
    weather_on = rows.get_by_role("switch", name="Weather")
    expect(weather_on).to_be_checked()
    expect(rows.get_by_role("switch")).to_have_count(2)  # Weather, and Follow where I am
    expect(rows.locator("input[value='F']")).to_be_checked()
    expect(page.locator("#sky-note")).to_have_text(note)
    expect(rows).to_contain_text("On the day you fly, it is for where you fly to, from your calendar.")
    expect(rows).to_contain_text("It sends the place the forecast is for, rounded to about 10 km, and nothing else about you.")
    expect(rows).to_contain_text("Nothing is asked until Tacitus knows your place or a place from your calendar.")
    for gone in ("The sky", "Sun and moon", "Scenery", "Still scenery", "Match my place", "Cities"):
        expect(rows).not_to_contain_text(gone)
    expect(page.locator("#sky-sceneries, #sky-cities, #sky-matched, #sky-rows [name='still'], #sky-rows [name='scenery']")).to_have_count(0)
    wait_for(lambda: page.evaluate(SHOWN), equals=[True, True, True, True])
    weather_on.click()
    wait_for(lambda: stub.sky_posts)
    assert stub.sky_posts == [{"weather": False}]
    expect(weather_on).not_to_be_checked()
    wait_for(lambda: page.evaluate(SHOWN), equals=[True, False, False, False])  # off: its switch and what it is, alone
    weather_on.click()
    wait_for(lambda: len(stub.sky_posts) == 2)
    assert stub.sky_posts[1] == {"weather": True}
    expect(weather_on).to_be_checked()
    wait_for(lambda: page.evaluate(SHOWN), equals=[True, True, True, True])
    rows.locator("label:has-text('°C')").click()
    wait_for(lambda: len(stub.sky_posts) == 3)
    assert stub.sky_posts[2] == {"temp": "C"}
    expect(page.locator("#sky-note")).to_have_text("Saved.")
    page.click("#sky-here")
    expect(page.locator("#sky-lat")).to_have_value("40.015")
    expect(page.locator("#sky-lon")).to_have_value("-105.271")
    settled(page)
    assert stub.sky_posts[3:] == []  # the button only fills the boxes
    page.fill("#sky-name", "Pine Hollow")
    page.press("#sky-name", "Enter")  # saves the place, and leaves Settings open
    wait_for(lambda: len(stub.sky_posts) == 4)
    assert stub.sky_posts[3] == {"place": {"name": "Pine Hollow", "lat": "40.015", "lon": "-105.271"}}
    expect(page.locator("#settings")).to_be_visible()
    expect(page.locator("#sky-note")).to_have_text("Saved.")
    page.fill("#sky-lat", "north")
    page.click("#sky-save")
    wait_for(lambda: len(stub.sky_posts) == 5)
    expect(page.locator("#sky-note")).to_have_text("Not saved: Latitude and longitude are numbers, like 40.01 and -105.27.")
    wait_for(lambda: page.evaluate("""() => [...document.querySelectorAll('#sky-rows button, #sky-rows .seg label, #sky-rows label.toggle')]
      .filter((el) => !el.hidden && el.getBoundingClientRect().height < 44).map((el) => el.textContent)"""), equals=[])
    wait_for(lambda: page.evaluate("[document.documentElement.scrollWidth - innerWidth, $('settings').scrollWidth - $('settings').clientWidth]"),
             equals=[0, 0])
    # a save of Off that fails: the switch goes back on, so its rows and the reason still show
    page.route("**/api/settings/sky", lambda route: route.fulfill(status=503, json={"error": "Tacitus could not write its settings file."})
               if route.request.method == "POST" else route.continue_())
    weather_on.click()
    expect(page.locator("#sky-note")).to_have_text("Not saved: Tacitus could not write its settings file.")
    expect(page.locator("#sky-note")).to_be_visible()
    expect(weather_on).to_be_checked()
    wait_for(lambda: page.evaluate(SHOWN), equals=[True, True, True, True])
    assert [e for e in errors if "status of 400" not in e and "status of 503" not in e] == []  # the refused saves, as the browser logs them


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
    page.focus("#home-rows input[value='post']")
    page.keyboard.press("Enter")
    page.evaluate("() => { const f = document.createElement('input'); f.id = 'any-field'; $('home-settings').append(f); }")
    page.fill("#any-field", "words")
    page.press("#any-field", "Enter")  # a text field Settings may hold later
    page.wait_for_timeout(200)
    expect(page.locator("#settings")).to_be_visible()
    assert stub.home_posts == []  # Enter chose nothing
    assert stub.sky_posts == []  # and saved nothing
    page.fill("#sky-name", "Pine Hollow")
    page.fill("#sky-lat", "40.015")
    page.fill("#sky-lon", "-105.271")
    page.press("#sky-lon", "Enter")
    wait_for(lambda: stub.sky_posts)
    assert stub.sky_posts == [{"place": {"name": "Pine Hollow", "lat": "40.015", "lon": "-105.271"}}]
    expect(page.locator("#settings")).to_be_visible()
    expect(page.locator("#sky-note")).to_have_text("Saved.")
    assert not errors, errors


def test_a_bot_without_the_weather_line_shows_no_weather_settings(app):
    from playwright.sync_api import expect
    page, stub, errors = app(home=home_with(None), sky=False)
    page.click("#open-settings")
    page.click("#go-home")
    expect(page.locator("#home-rows")).to_be_visible()
    expect(page.locator("#sky-rows")).to_be_hidden()
    assert [e for e in errors if "status of 404" not in e] == []  # an older bot answers 404


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
