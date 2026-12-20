"""The sky scene on Home in the web app, as a person sees it (docs/webchat.md,
The sky): the scene behind the top of Home for each scenery, at a folded and
an open phone's widths in both themes, the dark theme always evening; the
land and the sun or the moon kept under the greeting; the words over it at
WCAG AA; no scene when the sky is off and a clear sky with sun and moon
only; the scene ending above a plain line that comes first under the
header; the drift only on screen and never with Still scenery or reduced
motion; "Where am I?" sending this device's place on a tap alone; and its
part of Home's Settings page. The scenes are the bot's own
(preprocessor/sky.py over made-up places, tests/test_sky.py)."""
from __future__ import annotations

import base64
import re
import sys
from datetime import datetime
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import home_fixtures as F  # noqa: E402
from test_sky import DENVER, NOON, K, state, tile, weather  # noqa: E402
from webui_browser import SIDEWAYS, app, browser, settled, stub_factory, wait_for  # noqa: E402,F401  (the fixtures)

CLOCK = {"timezone_id": "America/Denver"}
PHONE_CTX = {**CLOCK, "has_touch": True, "is_mobile": True}
HERE = {"latitude": 40.0149, "longitude": -105.2712}
DAY = datetime(2026, 12, 19, tzinfo=DENVER)  # sunrise 7:18, sunset 4:38; a growing moon, high at 9 pm


def at(hh: int, mm: int = 0) -> float:
    return DAY.replace(hour=hh, minute=mm).timestamp()


def scene(hh: int, scenery: str = "mountain", code: int | None = None, t: float = 2.0, still: bool = False,
          mode: str = "weather") -> dict:
    """The bot's sky at hh:00 on DAY: weather `code` now and all evening, or none (mode "sky")."""
    now = at(hh)
    st = state(mode, weather(now, code, t, rows=[(code, t)] * 10) if code is not None else None)
    st.update(scenery=scenery, still=still)
    return tile(now, st)


def home_with(sky) -> dict:
    import webui_stub_server as W
    p = F.payload("normal", dm=W.DM, main=W.MAIN)
    p["sky"] = sky
    return p


def shown(page, s: dict, scheme: str | None = None) -> None:
    """Once the page draws the scene `s`."""
    from playwright.sync_api import expect
    expect(page.locator(f".h-hello.scene.sc-{s['look']}.b-{s['band']}.c-{s['cover']}.f-{s['fall'] or 'none'}")) \
        .to_have_count(1)
    expect(page.locator(".h-sky")).to_have_attribute("aria-label", s["say"])


# The scene's boxes against the words': where the greeting ends, where the land, the sun or the moon start, where the
# scene ends and what comes first under the header begins.
GEOMETRY = """() => { const r = (s) => { const el = document.querySelector(s); return el && el.getBoundingClientRect(); };
  const next = document.querySelector('#thread > .bar').getBoundingClientRect();
  const [g, land, body, sc, day, sky] = ['.h-greet', '.sc-land', '.sc-body svg', '.h-scene', '.h-day', '.h-sky'].map(r);
  return { greet: g.bottom, land: land ? land.top : null, body: body ? body.top : null, end: sc.bottom, next: next.top,
           side: day.right <= sky.left + 1 && sky.right <= innerWidth }; }"""
VAR = "(k) => { const el = document.querySelector('.h-hello'); return el && getComputedStyle(el).getPropertyValue(k).trim(); }"
ANIM = "(s) => { const el = document.querySelector(s); return el ? [getComputedStyle(el).animationName, getComputedStyle(el).animationPlayState] : null; }"


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [382, 390, 669, 951])
def test_each_scenery_draws_behind_the_header_and_keeps_its_land_under_the_greeting(app, width, scheme):
    from playwright.sync_api import expect
    page, stub, errors = app(home=home_with(None), viewport={"width": width, "height": 844},
                             context={**PHONE_CTX, "color_scheme": scheme})
    expect(page.locator(".h-greet")).to_be_visible()
    for s in (scene(12, "mountain", 0), scene(21, "city", 0), scene(16, "desert", 2), scene(21, "coast", 63, 6.0),
              scene(16, "paris", 0)):
        stub.set_home(home_with(s))
        shown(page, s)
        expect(page.locator(".h-scene")).to_have_attribute("aria-hidden", "true")
        land = page.locator(".sc-land svg > use:not([transform])")  # the header's own copy, back to front
        expect(land).to_have_count(len(s["land"]))
        for i, layer in enumerate(s["land"]):
            expect(land.nth(i)).to_have_attribute("href", layer)
        expect(page.locator(".sc-land svg > use")).to_have_count(5 * len(s["land"]))  # and twice more each side, for a wide window
        expect(page.locator(".sc-body use")).to_have_count(1 if s["body"] else 0)  # one sun or moon
        expect(page.locator(".sc-sky use:not([transform])")).to_have_count(len(s["sky"]))
        expect(page.locator(".sky-words b")).to_have_text(s["temp"])
        expect(page.locator(".h-sky")).to_contain_text(s["line"])
        # the land, the sun and the moon start under the greeting; the words sit beside the day
        wait_for(lambda: (lambda g: g["land"] >= g["greet"] - .5 and (g["body"] is None or g["body"] >= g["greet"] - 1)
                          and g["side"])(page.evaluate(GEOMETRY)))
        wait_for(lambda: page.evaluate(SIDEWAYS)[0] == 0)
    assert not errors, errors


# The scene's box and each layer's painted box against Home's scrolling area (the list's client box: a scrollbar that
# takes room is not part of it). Each `use` of a layer paints one 640-unit cell of its art, so a layer paints from its
# first copy's edge to its last one's, cut by its own box, the scene and the area. Also the header and where the land's
# own copy and the sun or the moon stand, and whether anything scrolls sideways.
EDGES = """() => { const tl = $('chat-sky'), r = tl.getBoundingClientRect(), sc = document.querySelector('.h-scene');
  const area = [r.left + tl.clientLeft, r.left + tl.clientLeft + tl.clientWidth], s = sc.getBoundingClientRect(), layers = {};
  for (const div of sc.querySelectorAll('div[class^="sc-"]:not(.sc-body)')) {
    const svg = div.querySelector('svg'), b = svg.getBoundingClientRect(), d = div.getBoundingClientRect();
    const cut = getComputedStyle(div).overflowX !== 'visible';
    const xs = [...svg.querySelectorAll(':scope > use')].flatMap((u) => [0, 640].map((x) => new DOMPoint(x, 0).matrixTransform(u.getScreenCTM()).x));
    layers[div.className] = [Math.max(Math.min(...xs), b.left, cut ? d.left : -1e9, s.left, area[0]),
      Math.min(Math.max(...xs), b.right, cut ? d.right : 1e9, s.right, area[1])];
  }
  const own = sc.querySelector('.sc-land svg > use:not([transform])'), body = sc.querySelector('.sc-body svg');
  const hello = document.querySelector('.h-hello').getBoundingClientRect();
  return { area, scene: [s.left, s.right], layers, hello: [hello.left, hello.right], bar: tl.offsetWidth - tl.clientWidth,
    land: new DOMPoint(320, 0).matrixTransform(own.getScreenCTM()).x,
    body: body ? (body.getBoundingClientRect().left + body.getBoundingClientRect().right) / 2 : null,
    sideways: [document.documentElement.scrollWidth - innerWidth, tl.scrollWidth - tl.clientWidth] }; }"""
SNOW, NIGHT = scene(13, "city", 73), scene(21, "mountain", 0)  # every layer but the body; and the moon over the land


def gaps(m: dict, two_columns: bool) -> list[str]:
    """What keeps the scene from spanning Home's scrolling area: an edge more than 1 px off, a sideways scroll, the
    land's own copy off the header's middle, or (on two columns) the sun or the moon outside the header."""
    (lo, hi), (hl, hr) = m["area"], m["hello"]
    off = [f"{k} paints {a:.1f} to {b:.1f} of {lo:.1f} to {hi:.1f}" for k, (a, b) in {"scene": m["scene"], **m["layers"]}.items()
           if abs(a - lo) > 1 or abs(b - hi) > 1]
    if m["sideways"] != [0, 0]:
        off.append(f"sideways {m['sideways']}")
    if abs(m["land"] - (hl + hr) / 2) > 1:
        off.append(f"the land's middle at {m['land']:.1f}, the header's at {(hl + hr) / 2:.1f}")
    if two_columns and m["body"] is not None and not hl + 100 <= m["body"] <= hr - 20:
        off.append(f"the body at {m['body']:.1f}, outside the header's {hl:.1f} to {hr:.1f}")
    return off


@pytest.mark.parametrize("width", [382, 390, 669, 951, 1024, 1225, 1280, 1440, 1920, 2560])
def test_the_scene_spans_the_chat_pane_at_every_width(app, width):
    """On a phone, a foldable, a laptop and a wide screen, in both themes:
    the sky, the stars, the drift, the land and what falls reach both edges
    of Home's scrolling area and nothing scrolls sideways. The land's own
    copy stays under the middle of the header, which spans both columns
    (1200 px and up), and the sun or the moon stays inside the header."""
    from playwright.sync_api import expect
    phone = width < 600
    page, stub, errors = app(home=home_with(SNOW), viewport={"width": width, "height": 844 if phone else 900},
                             context={**(PHONE_CTX if phone else CLOCK), "color_scheme": "dark"})
    for s in (SNOW, NIGHT):
        stub.set_home(home_with(s))
        shown(page, s)
        expect(page.locator(".h-scene div[class^='sc-']:not(.sc-body)")).to_have_count(4 if s is SNOW else 2)
        for scheme in ("dark", "light"):
            page.emulate_media(color_scheme=scheme)
            wait_for(lambda: gaps(page.evaluate(EDGES), width >= 1200), equals=[])
            wait_for(lambda: (lambda g: g["land"] >= g["greet"] - .5 and g["side"])(page.evaluate(GEOMETRY)))
    wait_for(lambda: page.evaluate(EDGES)["body"] is not None)  # the moon was measured
    assert not errors, errors


@pytest.fixture(scope="module")
def classic(browser):
    """Chromium with the scrollbars a desktop draws beside the page, which take room (the browser tests hide them)."""
    b = browser.browser_type.launch(ignore_default_args=["--hide-scrollbars"])
    yield type(browser)(b)
    b.close()


def test_the_scene_follows_the_chat_pane_as_the_window_resizes(classic, stub_factory):
    """The sky follows chat across desktop, split-screen and phone widths."""
    url, stub = stub_factory(home=home_with(SNOW))
    ctx = classic.new_context(viewport={"width": 2560, "height": 900}, **CLOCK)
    try:
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(url)
        shown(page, SNOW)
        for width in (2560, 1920, 1440, 1225, 1200, 1100, 1024, 951, 669):
            page.set_viewport_size({"width": width, "height": 900})
            wait_for(lambda: gaps(page.evaluate(EDGES), width >= 1200), equals=[])
        assert not errors, errors
    finally:
        ctx.close()


LANDMARK = {"house", "gold", "door", "smoke", "far-mark", "mid-mark", "cap-mark"}  # the layers that make the place (app.js, LANDMARK)
# Each copy of the land: its layer, whether it is one of the side copies (it has a transform), and its mask.
COPIES = """() => [...document.querySelectorAll('.sc-land svg > use')]
  .map((u) => [u.getAttribute('href'), u.hasAttribute('transform'), u.getAttribute('mask')])"""
# The land as the window shows it: the strip's box on screen, and where the middle copy's middle column is.
STRIP = """() => { const s = document.querySelector('.h-scene').getBoundingClientRect(), l = document.querySelector('.sc-land').getBoundingClientRect();
  const own = document.querySelector('.sc-land svg > use:not([transform])'), x = Math.max(s.left, 0), y = Math.max(s.top, l.top);
  return { x, y, width: Math.min(s.right, innerWidth) - x, height: Math.min(s.bottom, l.bottom) - y,
    mid: new DOMPoint(320, 0).matrixTransform(own.getScreenCTM()).x - x }; }"""
# The columns of a screenshot, in px from `mid`, that hold the gilded dome's hue (the red and the green well above the
# blue, the red the higher): no other colour of the scene is that warm by day.
GOLD_AT = r"""async ([shot, mid]) => {
  const i = await new Promise((ok) => { const im = new Image(); im.onload = () => ok(im); im.src = `data:image/png;base64,${shot}`; });
  const c = document.createElement('canvas'); [c.width, c.height] = [i.width, i.height];
  const g = c.getContext('2d'); g.drawImage(i, 0, 0); const d = g.getImageData(0, 0, c.width, c.height).data, xs = new Set();
  for (let p = 0; p < d.length; p += 4) if (d[p] - d[p + 2] > 60 && d[p + 1] - d[p + 2] > 30 && d[p] > d[p + 1]) xs.add(Math.round((p / 4) % c.width - mid));
  return [...xs].sort((a, b) => a - b); }"""


def gold_columns(page) -> tuple[dict, list[int]]:
    """The land's box on screen (STRIP) and the columns of its screenshot that hold the dome's hue (GOLD_AT)."""
    box = page.evaluate(STRIP)
    shot = base64.b64encode(page.screenshot(clip={k: box[k] for k in ("x", "y", "width", "height")})).decode()
    return box, page.evaluate(GOLD_AT, [shot, box["mid"]])


def test_a_wide_window_shows_each_landmark_once(app):
    """Past about 2,000 px of Home's width the copies of the land on each
    side would show a city's landmarks backwards or twice. The landmark
    layers stand in the middle copy alone: the other copies keep their
    outer columns (sky-edge) and hide a window that lies on a landmark
    (sky-pane), and every other layer repeats whole, as does a scene with
    no landmark layer. On a 3,400 px window Denver's gilded dome shows once,
    left of the middle, where both mirrored copies would show it too."""
    s = scene(12, "denver", 3)  # overcast: no sun over the land
    page, stub, errors = app(home=home_with(s), viewport={"width": 3400, "height": 900}, context={**CLOCK, "color_scheme": "light"})
    shown(page, s)

    def outer(href: str) -> str | None:
        role = href.rsplit("#", 1)[1]
        return "url(#sky-edge)" if role in LANDMARK else "url(#sky-pane)" if role == "window" else None
    assert {h.rsplit("#", 1)[1] for h in s["land"]} >= {"house", "gold", "door", "window", "far", "mid"}
    wait_for(lambda: page.evaluate(COPIES), equals=[[h, bool(i), outer(h) if i else None] for i in (0, -1, 1, -2, 2) for h in s["land"]])
    wait_for(lambda: page.evaluate("[...document.querySelectorAll('#sky-pane use')].map((u) => u.getAttribute('href'))"),
             equals=[h for h in s["land"] if h.rsplit("#", 1)[1] in LANDMARK])
    # Denver's dome is columns 287 to 300: in the middle copy alone, with both mirrored copies' in view.
    wait_for(lambda: (lambda b, g: b["mid"] > 1400 and b["width"] - b["mid"] > 1400 and g and -70 <= g[0] and g[-1] <= -30)(
        *gold_columns(page)))

    # A landmark drawn in a land layer of its own (<layer>-mark: Seattle's volcano) stands in the middle copy alone too.
    v = scene(12, "seattle", 3)
    stub.set_home(home_with(v))
    shown(page, v)
    assert {h.rsplit("#", 1)[1] for h in v["land"]} >= {"mid-mark", "cap-mark"}
    wait_for(lambda: page.evaluate(COPIES), equals=[[h, bool(i), outer(h) if i else None] for i in (0, -1, 1, -2, 2) for h in v["land"]])
    s = scene(12, "denver", 3)
    stub.set_home(home_with(s))
    shown(page, s)

    plain = dict(s, land=[h for h in s["land"] if outer(h) is None])  # no landmark layer: every copy whole
    stub.set_home(home_with(plain))
    wait_for(lambda: page.evaluate(COPIES), equals=[[h, bool(i), None] for i in (0, -1, 1, -2, 2) for h in plain["land"]])
    wait_for(lambda: page.locator("#sky-pane use").count(), equals=0)
    assert not errors, errors


def test_only_the_scenery_shown_is_fetched(app):
    """Each scenery's land is a file of its own, read only while it is the
    one shown: Home fetches sky.svg and that one file, and a new scenery
    fetches its own file then."""
    from playwright.sync_api import expect
    got: list[str] = []
    page, stub, errors = app(home=home_with(None), viewport={"width": 390, "height": 844}, context=PHONE_CTX,
                             init="")
    page.on("request", lambda r: got.append(r.url.split("/chat/", 1)[-1]) if ".svg" in r.url else None)
    s = scene(12, "desert", 0)
    stub.set_home(home_with(s))
    shown(page, s)
    expect(page.locator(".sc-land svg > use").first).to_have_attribute("href", "scenery/desert.svg#far")
    wait_for(lambda: "scenery/desert.svg" in got)
    page.wait_for_timeout(300)
    assert [u for u in got if u.startswith("scenery/")] == ["scenery/desert.svg"]  # no other scenery's land
    coast = scene(13, "coast", 0)
    stub.set_home(home_with(coast))
    shown(page, coast)
    wait_for(lambda: "scenery/coast.svg" in got)
    assert sorted({u for u in got if u.startswith("scenery/")}) == ["scenery/coast.svg", "scenery/desert.svg"]
    assert not errors, errors


def test_a_named_city_draws_from_its_own_file_and_where_it_never_snows_snow_is_drawn_as_rain(app):
    """A city of the pack is a file of its own like any scenery, drawn in the
    city's colours; in a city where it never snows, the service's snow falls
    as rain and the words still say snow."""
    from playwright.sync_api import expect
    got: list[str] = []
    page, stub, errors = app(home=home_with(None), viewport={"width": 390, "height": 844}, context=PHONE_CTX,
                             init="")
    page.on("request", lambda r: got.append(r.url.split("/chat/", 1)[-1]) if ".svg" in r.url else None)
    s = scene(21, "singapore", 73)  # snow, as a service may report it anywhere
    assert (s["look"], s["fall"], s["line"]) == ("city", "rain", "Snow all night")
    stub.set_home(home_with(s))
    shown(page, s)
    expect(page.locator(".h-hello.sc-city.f-rain")).to_have_count(1)
    expect(page.locator(".h-sky")).to_contain_text("Snow all night")
    expect(page.locator(".sc-land svg > use").first).to_have_attribute("href", s["land"][0])
    wait_for(lambda: "scenery/singapore.svg" in got)
    page.wait_for_timeout(300)
    assert [u for u in got if u.startswith("scenery/")] == ["scenery/singapore.svg"]  # no other city's skyline
    paris = scene(21, "paris", 73)
    stub.set_home(home_with(paris))
    shown(page, paris)
    expect(page.locator(".h-hello.sc-city.f-snow")).to_have_count(1)  # it snows in Paris
    wait_for(lambda: "scenery/paris.svg" in got)
    assert sorted({u for u in got if u.startswith("scenery/")}) == ["scenery/paris.svg", "scenery/singapore.svg"]
    assert not errors, errors


def test_settings_lists_the_cities_as_a_group_of_their_own(app):
    from playwright.sync_api import expect
    import webui_stub_server as W
    sceneries = [{"id": k, "name": v["name"], **({"group": v["group"]} if v["group"] else {})}
                 for k, v in K.sceneries().items()]
    page, stub, errors = app(home=home_with(None), viewport={"width": 390, "height": 844},
                             sky={**W.SKY, "sceneries": sceneries}, context=PHONE_CTX)
    page.click("#open-settings")
    page.click("#go-home")
    rows = page.locator("#sky-rows")
    expect(rows).to_be_visible()
    expect(page.locator("#sky-sceneries label")).to_have_count(5)  # Match my place and the four lands
    expect(page.locator("#sky-group")).to_have_text("Cities")
    cities = page.locator("#sky-cities label")
    expect(cities).to_have_count(16)
    expect(cities.first).to_have_text("Boston")  # by name
    expect(rows.locator("input[value='match']")).to_be_checked()
    page.locator("#sky-cities label:has-text('Paris')").click()
    wait_for(lambda: stub.sky_posts)
    assert stub.sky_posts == [{"scenery": "paris"}]
    expect(rows.locator("input[value='paris']")).to_be_checked()
    expect(rows.locator("input[value='match']")).not_to_be_checked()  # one choice across both groups
    wait_for(lambda: page.evaluate("""() => [...document.querySelectorAll('#sky-rows .seg label')]
      .filter((el) => el.getBoundingClientRect().height < 44).map((el) => el.textContent)"""), equals=[])
    wait_for(lambda: page.evaluate("[document.documentElement.scrollWidth - innerWidth, $('settings').scrollWidth - $('settings').clientWidth]"),
             equals=[0, 0])
    assert not errors, errors


def test_the_light_theme_follows_the_hour_and_the_dark_theme_is_always_evening(app):
    page, stub, errors = app(home=home_with(scene(12)), viewport={"width": 390, "height": 844},
                             context={**PHONE_CTX, "color_scheme": "light"})
    wait_for(lambda: page.evaluate(VAR, "--s1") == "#bcdcf4")  # a blue day
    stub.set_home(home_with(scene(21)))
    wait_for(lambda: page.evaluate(VAR, "--s1") == "#abb4d9")  # a pale night
    page.emulate_media(color_scheme="dark")
    wait_for(lambda: page.evaluate(VAR, "--s1") == "#090d1c")  # night
    for hh, s1 in ((8, "#171a33"), (16, "#171b35"), (12, "#151a33")):  # dawn, golden light and day: an evening sky
        stub.set_home(home_with(scene(hh)))
        wait_for(lambda: page.evaluate(VAR, "--s1") == s1)
    wait_for(lambda: page.evaluate(VAR, "--sun") == "#e0a04a")  # by day the sun low and dim
    assert not errors, errors


def test_sun_and_moon_only_is_a_clear_sky_with_the_body_and_no_weather(app):
    from playwright.sync_api import expect
    s = scene(10, mode="sky")
    page, stub, errors = app(home=home_with(s), viewport={"width": 390, "height": 844}, context=PHONE_CTX)
    shown(page, s)
    expect(page.locator(".h-hello")).to_have_class(re.compile(r"\bc-sky\b"))
    expect(page.locator(".sc-body use")).to_have_attribute("href", "sky.svg#sun")
    expect(page.locator(".sc-sky, .sc-drift, .sc-low")).to_have_count(0)
    expect(page.locator(".sky-words b")).to_have_count(0)
    expect(page.locator(".h-sky")).to_contain_text("Sunset at 4:38 pm")
    assert not errors, errors


@pytest.mark.parametrize("width", [390, 669])
def test_with_the_sky_off_there_is_no_scene_and_the_day_sits_on_the_greeting(app, width):
    from playwright.sync_api import expect
    page, stub, errors = app(home=home_with(None), viewport={"width": width, "height": 800}, context=PHONE_CTX)
    expect(page.locator(".h-greet")).to_be_visible()
    expect(page.locator(".h-scene")).to_have_count(0)
    expect(page.locator(".h-sky")).to_have_count(0)
    expect(page.locator(".h-hello")).not_to_have_class(re.compile(r"\bscene\b"))
    gap = """() => $('chat-sky').querySelector('.h-greet').getBoundingClientRect().top
      - $('chat-sky').querySelector('.h-day').getBoundingClientRect().bottom"""
    wait_for(lambda: 0 <= page.evaluate(gap) <= 8)  # no room kept for a sky that is not there
    assert not errors, errors


def test_the_header_keeps_the_strip_the_land_stands_in(app):
    from playwright.sync_api import expect
    s = scene(21, "desert", 0)
    page, stub, errors = app(home=home_with(s), viewport={"width": 390, "height": 844}, context=PHONE_CTX)
    shown(page, s)
    expect(page.locator(".h-vote")).to_have_count(0)
    wait_for(lambda: (lambda g: g["land"] >= g["greet"] - .5 and g["body"] >= g["greet"] - 1)(page.evaluate(GEOMETRY)))
    assert not errors, errors


def test_the_scene_ends_above_chat_and_an_old_today_is_read_again(app):
    from playwright.sync_api import expect
    s = scene(13, "coast", 63, 8.0)
    page, stub, errors = app(home=home_with(s), viewport={"width": 390, "height": 844}, context=PHONE_CTX)
    shown(page, s)
    wait_for(lambda: (lambda g: g["end"] <= g["next"] + .5)(page.evaluate(GEOMETRY)))
    page.locator("#today-open").click()
    wait_for(lambda: page.evaluate("S.homeAt > 0"))
    page.evaluate("S.homeGot -= 5 * 3600e3; renderThreads()")  # the phone slept five hours
    expect(page.locator(".h-stale")).to_have_count(0)                  # no line about it: Today is read again
    reads = len(stub.home_gets)
    page.evaluate("enterHome()")
    wait_for(lambda: len(stub.home_gets) > reads)
    wait_for(lambda: (lambda g: g["end"] <= g["next"] + .5)(page.evaluate(GEOMETRY)))
    assert not errors, errors


def test_clouds_and_snow_drift_on_screen_only_and_never_when_still(app):
    from playwright.sync_api import expect
    snow = scene(21, "city", 73, -4.0)
    page, stub, errors = app(home=home_with(snow), viewport={"width": 390, "height": 560}, context=PHONE_CTX)
    shown(page, snow)
    wait_for(lambda: page.evaluate(ANIM, ".sc-drift svg") == ["sky-drift", "running"])
    wait_for(lambda: page.evaluate(ANIM, ".sc-low svg") == ["sky-sink", "running"])
    wait_for(lambda: page.evaluate(ANIM, ".sc-land svg") == ["none", "running"])  # the land stands still
    page.set_viewport_size({"width": 390, "height": 450})
    expect(page.locator(".h-hello")).to_have_class(re.compile(r"\bhid\b"))
    wait_for(lambda: page.evaluate(ANIM, ".sc-low svg") == ["sky-sink", "paused"])
    page.set_viewport_size({"width": 390, "height": 560})
    expect(page.locator(".h-hello")).not_to_have_class(re.compile(r"\bhid\b"))
    wait_for(lambda: page.evaluate(ANIM, ".sc-drift svg") == ["sky-drift", "running"])
    still = scene(21, "city", 73, -4.0, still=True)
    stub.set_home(home_with(still))
    expect(page.locator(".h-hello")).to_have_class(re.compile(r"\bstill\b"))
    wait_for(lambda: page.evaluate(ANIM, ".sc-drift svg")[0] == "none" and page.evaluate(ANIM, ".sc-low svg")[0] == "none")
    assert not errors, errors


def test_with_reduced_motion_nothing_moves(app):
    s = scene(21, "mountain", 73, -4.0)
    page, stub, errors = app(home=home_with(s), viewport={"width": 390, "height": 800},
                             context={**PHONE_CTX, "reduced_motion": "reduce"})
    shown(page, s)
    wait_for(lambda: page.evaluate(ANIM, ".sc-drift svg")[0] == "none" and page.evaluate(ANIM, ".sc-low svg")[0] == "none")
    assert not errors, errors


# The worst contrast between a line's colour and what lies under its glyphs: one screenshot with the words in magenta
# (their glyphs' own pixels) and one with them clear (the colour under each, the halo kept), compared in the page.
WORST = r"""async ([a, b, colour]) => {
  const load = (s) => new Promise((ok) => { const i = new Image(); i.onload = () => ok(i); i.src = `data:image/png;base64,${s}`; });
  const px = (i) => { const c = document.createElement('canvas'); [c.width, c.height] = [i.width, i.height];
    const g = c.getContext('2d'); g.drawImage(i, 0, 0); return g.getImageData(0, 0, c.width, c.height).data; };
  const [m, k] = (await Promise.all([load(a), load(b)])).map(px);
  const lin = (v) => { v /= 255; return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; };
  const lum = (r, g, b) => 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
  const t = colour.match(/\d+/g).map(Number), lt = lum(t[0], t[1], t[2]);
  let worst = 99, n = 0;
  for (let i = 0; i < m.length; i += 4) {
    if (255 - m[i] + m[i + 1] + 255 - m[i + 2] >= 60) continue;
    n += 1;
    const lb = lum(k[i], k[i + 1], k[i + 2]);
    worst = Math.min(worst, (Math.max(lt, lb) + 0.05) / (Math.min(lt, lb) + 0.05));
  }
  return n > 20 ? worst : 0; }"""


PAINT = """async ([sel, paint]) => {
  const el = document.querySelector(sel);
  [el, ...el.querySelectorAll('*')].forEach((e) => (paint ? e.style.setProperty('color', paint, 'important') : e.style.removeProperty('color')));
  await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))); }"""


def worst(page, sel: str) -> float:
    box = page.locator(sel).first.bounding_box()
    clip = {"x": max(0, box["x"] - 2), "y": max(0, box["y"] - 2), "width": box["width"] + 4, "height": box["height"] + 4}
    colour = page.evaluate(f"getComputedStyle(document.querySelector({sel!r})).color")
    shots = []
    for paint in ("#ff00ff", "transparent", ""):  # the page's own rules refuse a style tag: the colour through the CSSOM
        page.evaluate(PAINT, [sel, paint])
        if paint:
            shots.append(base64.b64encode(page.screenshot(clip=clip)).decode())
    return page.evaluate(WORST, [shots[0], shots[1], colour])


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_words_over_the_scene_meet_wcag_aa_in_its_hardest_skies(app, scheme):
    """The day, the place and the line (small words: 4.5 to 1) and the
    greeting (large words: 3 to 1), measured where their glyphs lie, over
    the skies that came out hardest in each theme: the pale night, snow at
    night and golden light."""
    page, stub, errors = app(home=home_with(None), viewport={"width": 390, "height": 844},
                             context={**PHONE_CTX, "color_scheme": scheme, "device_scale_factor": 2})
    for s in (scene(21, "mountain", 0, -3.0), scene(21, "city", 73, -4.0), scene(16, "desert", 0, 5.0)):
        stub.set_home(home_with(s))
        shown(page, s)
        for sel, need in ((".h-day", 4.5), (".h-greet", 3.0), (".sky-words > span:first-child", 4.5),
                          (".sky-words > span:last-child", 4.5)):
            wait_for(lambda: worst(page, sel) >= need, timeout=10)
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
                             sky={"sky": "sky", "temp": "F", "wind": "mph", "scenery": "match", "still": False,
                                  "matched": "Matched to your place: City.", "place": None, "note": note,
                                  "sceneries": [{"id": "mountain", "name": "Mountains"}, {"id": "city", "name": "City"},
                                                {"id": "desert", "name": "Desert"}, {"id": "coast", "name": "Coast"}]},
                             context={**PHONE_CTX, "permissions": ["geolocation"], "geolocation": HERE})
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
    expect(rows.locator("input[value='match']")).to_be_checked()  # Match my place, the default
    expect(page.locator("#sky-matched")).to_have_text("Matched to your place: City.")
    expect(rows).to_contain_text("Match my place picks it on your own computer, from your place and a map that comes "
                                 "with Tacitus, and nothing is sent anywhere for it")
    rows.locator("label:has-text('Coast')").click()
    wait_for(lambda: len(stub.sky_posts) == 3)
    assert stub.sky_posts[2] == {"scenery": "coast"}
    expect(rows.locator("input[value='coast']")).to_be_checked()
    expect(page.locator("#sky-matched")).to_be_hidden()  # his own choice: nothing matched
    still = rows.get_by_role("switch", name="Still scenery")
    expect(still).not_to_be_checked()
    still.click()
    wait_for(lambda: len(stub.sky_posts) == 4)
    assert stub.sky_posts[3] == {"still": True}
    expect(still).to_be_checked()
    expect(page.locator("#sky-note")).to_have_text("Saved.")
    page.click("#sky-here")
    expect(page.locator("#sky-lat")).to_have_value("40.015")
    expect(page.locator("#sky-lon")).to_have_value("-105.271")
    settled(page)
    assert stub.sky_posts[4:] == []  # the button only fills the boxes
    page.fill("#sky-name", "Pine Hollow")
    page.press("#sky-name", "Enter")  # saves the place, and leaves Settings open
    wait_for(lambda: len(stub.sky_posts) == 5)
    assert stub.sky_posts[4] == {"place": {"name": "Pine Hollow", "lat": "40.015", "lon": "-105.271"}}
    expect(page.locator("#settings")).to_be_visible()
    expect(page.locator("#sky-note")).to_have_text("Saved.")
    page.fill("#sky-lat", "north")
    page.click("#sky-save")
    wait_for(lambda: len(stub.sky_posts) == 6)
    expect(page.locator("#sky-note")).to_have_text("Not saved: Latitude and longitude are numbers, like 40.01 and -105.27.")
    wait_for(lambda: page.evaluate("""() => [...document.querySelectorAll('#sky-rows button, #sky-rows .seg label')]
      .filter((el) => !el.hidden && el.getBoundingClientRect().height < 44).map((el) => el.textContent)"""), equals=[])
    wait_for(lambda: page.evaluate("[document.documentElement.scrollWidth - innerWidth, $('settings').scrollWidth - $('settings').clientWidth]"),
             equals=[0, 0])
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


LUMA = """() => { const px = (c) => { const g = document.createElement('canvas').getContext('2d'); g.fillStyle = c; g.fillRect(0, 0, 1, 1);
    return [...g.getImageData(0, 0, 1, 1).data].slice(0, 3).map((v) => { v /= 255; return v <= .03928 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4; }); };
  const y = (c) => { const [r, g, b] = px(c); return .2126 * r + .7152 * g + .0722 * b; };
  const root = document.querySelector('.h-hello.scene'), sky = getComputedStyle(root).getPropertyValue('--s3').trim();
  const fill = (role) => { const u = document.querySelector(`.sc-land svg > use[href$="#${role}"]`); return u && getComputedStyle(u).fill; };
  const ratio = (a, b) => (Math.max(a, b) + .05) / (Math.min(a, b) + .05);
  return Object.fromEntries(['door', 'house', 'cap-mark'].map((r) => [r, fill(r) && ratio(y(fill(r)), y(sky))])); }"""


def test_a_landmark_stands_out_from_the_sky_in_the_dark_theme(app):
    """In the dark theme (always evening) a city's dark landmark (the door
    role: Chicago's towers), its pale one and a volcano's snow each have
    a luminance ratio of at least 1.4 to the sky at the horizon."""
    s = scene(21, "chicago")
    page, stub, errors = app(home=home_with(s), viewport={"width": 951, "height": 700}, context={**CLOCK, "color_scheme": "dark"})
    shown(page, s)
    wait_for(lambda: page.evaluate(LUMA)["door"] is not None)
    seen = page.evaluate(LUMA)
    assert seen["door"] >= 1.4 and seen["house"] >= 1.4, seen
    v = scene(21, "seattle")
    stub.set_home(home_with(v))
    shown(page, v)
    wait_for(lambda: page.evaluate(LUMA)["cap-mark"] is not None)
    assert page.evaluate(LUMA)["cap-mark"] >= 1.4, page.evaluate(LUMA)
    assert not errors, errors
