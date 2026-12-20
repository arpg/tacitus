"""The sky tile on Home at the bot (preprocessor/sky.py, docs/webchat.md, The
sky): the sun and the moon worked out here against published times, the
weather codes drawn from sprites the sheet has, the coordinates that leave
the machine, the weather kept on disk and how long it shows, no request from
a resident process or from a test, where the owner is (home, a trip, travel
mode, the calendar), the payload, the settings page and its file, the
"Where am I?" route, the CLI, and the sprite sheet itself. Made-up places;
the reference times are published ones. Every clock is pinned."""
from __future__ import annotations

import json
import re
import stat
import sys
import urllib.parse
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "tests"))
sys.path.insert(0, str(REPO / "scripts"))

import home_fixtures as F  # noqa: E402
import home_screen as H  # noqa: E402
import owner_trust  # noqa: E402
import preferences as P  # noqa: E402
import sky as K  # noqa: E402
import sky_sprites as S  # noqa: E402
from plain_words import JARGON  # noqa: E402

DENVER = ZoneInfo("America/Denver")
# A made-up home: a place in the mountains with a name nobody lives at.
HOME = {"name": "Pine Hollow", "lat": 40.0149, "lon": -105.2705, "tz": "America/Denver"}
NOON = datetime(2026, 3, 24, 13, 10, tzinfo=DENVER).timestamp()       # a spring afternoon
EVENING = datetime(2024, 1, 15, 19, 30, tzinfo=DENVER).timestamp()    # a growing crescent after dark
DAWN = datetime(2026, 11, 30, 6, 30, tzinfo=DENVER).timestamp()       # a weekday before sunrise


def utc(text: str) -> float:
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp()


def clock_at(ts: float, zone: ZoneInfo = DENVER) -> str:
    return datetime.fromtimestamp(ts, zone).strftime("%H:%M")


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """No test reaches the network: a request anywhere but this machine
    fails the test, and the weather service is never the real one."""
    real = urllib.request.urlopen

    def guard(req, *a, **kw):
        url = req.full_url if isinstance(req, urllib.request.Request) else str(req)
        if urllib.parse.urlsplit(url).hostname not in ("127.0.0.1", "localhost"):
            raise AssertionError(f"a test reached the network: {url}")
        return real(req, *a, **kw)
    monkeypatch.setattr(urllib.request, "urlopen", guard)
    monkeypatch.setitem(K.PROVIDERS, K.PROVIDER, Fake(error=AssertionError("the real weather service was asked")))
    K._BUSY.clear()


class Fake:
    """A weather provider that answers from the test, and counts the asks."""

    def __init__(self, answer=None, error=None):
        self.asked: list[tuple] = []
        self.answer, self.error = answer, error

    def get(self, lat, lon):
        self.asked.append((lat, lon))
        if self.error:
            raise self.error
        return self.answer or {"now": {"t": 10.0, "code": 0, "wind": 5.0, "time": NOON}, "hours": []}


@pytest.fixture
def private(tmp_path, monkeypatch):
    """An owner process with a private directory of its own and a home in
    America/Denver; the trip days setting at its code default."""
    d = tmp_path / "private"
    d.mkdir(mode=0o700)
    ea = tmp_path / "ea"
    (ea / "config").mkdir(parents=True)
    (ea / "config" / "user-profile.json").write_text(json.dumps({"timezone": "America/Denver"}))
    monkeypatch.setenv("EA_PRIVATE_DIR", str(d))
    monkeypatch.setenv("EA_DIR", str(ea))
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)
    monkeypatch.setattr(K, "_setting", lambda key, default: default)
    return d


def hours(now: float, rows) -> list:
    """The hourly forecast from the next whole hour: (code, °C) a row."""
    base = int(now // 3600) * 3600
    return [[float(base + 3600 * (i + 1)), code, float(t)] for i, (code, t) in enumerate(rows)]


def weather(now: float, code: int, t: float, *, wind: float = 8.0, rows=(), age: float = 600,
            place=HOME) -> dict:
    return {"key": K.place_key(place["lat"], place["lon"]), "at": now - age, "tried": now - age,
            "now": {"t": t, "code": code, "wind": wind, "time": now - age}, "hours": hours(now, rows)}


def state(mode="weather", w=None, *, place=HOME, trip=None, temp="F") -> dict:
    st = K.settings({"sky": mode, "place": place, "trip": trip, "temp": temp}, "America/Denver")
    st.update(weather=w or {}, trip_days=K.TRIP_DAYS)
    return st


def src_at(now: float, st: dict, *, device_zone="", travel=None, briefing=None) -> H.Sources:
    src = H.Sources(now=now, zone=DENVER, device_zone=device_zone, travel=travel or {}, briefing=briefing or {})
    src.sky = st
    return src


def tile(now, st, md=None, **kw):
    return K.tile(src_at(now, st, **kw), md or {"kind": "normal"})


def plain(text: str) -> None:
    assert not JARGON.search(text), text
    assert "\u2014" not in text and "\u2013" not in text, text


# ── the sun and the moon ─────────────────────────────────────────────

@pytest.mark.parametrize("when, age, phase", [
    ("2024-01-11T11:57", 0, 0),      # new moon
    ("2024-01-18T03:53", 90, 2),     # first quarter
    ("2024-01-25T17:54", 180, 4),    # full moon
    ("2024-02-02T23:18", 270, 6),    # last quarter
    ("2024-04-08T18:21", 0, 0),      # the new moon of the April 2024 eclipse
    ("2025-03-14T06:55", 180, 4),    # the full moon of the March 2025 eclipse
])
def test_the_moon_is_where_the_almanac_puts_it(when, age, phase):
    m = K.moon(utc(when))
    assert abs((m["age"] - age + 180) % 360 - 180) < 1.5
    assert m["phase"] == phase
    assert abs(m["lit"] - (1 - __import__("math").cos(__import__("math").radians(age))) / 2) < 0.01


def test_solar_noon_follows_the_equation_of_time():
    """The sun is late by about 14 minutes in mid February and early by
    about 16 in early November, on the prime meridian."""
    feb = K.solar_noon(date(2024, 2, 11), 0.0)
    nov = K.solar_noon(date(2024, 11, 3), 0.0)
    assert abs(feb - utc("2024-02-11T12:14:13")) < 60
    assert abs(nov - utc("2024-11-03T11:43:35")) < 60


@pytest.mark.parametrize("day, lat, lon, zone, rise, set_", [
    (date(2024, 6, 20), 51.5074, -0.1278, "Europe/London", "04:43", "21:21"),
    (date(2024, 12, 21), 39.7392, -104.9903, "America/Denver", "07:18", "16:39"),
    (date(2024, 6, 21), -33.8688, 151.2093, "Australia/Sydney", "07:00", "16:54"),
])
def test_sunrise_and_sunset_match_the_published_times(day, lat, lon, zone, rise, set_):
    r, s, polar = K.sun_times(day, lat, lon)
    z = ZoneInfo(zone)
    minutes = lambda hm: int(hm[:2]) * 60 + int(hm[3:])  # noqa: E731
    assert polar == ""
    assert abs(minutes(clock_at(r, z)) - minutes(rise)) <= 2
    assert abs(minutes(clock_at(s, z)) - minutes(set_)) <= 2


def test_the_sun_stays_down_or_up_in_the_arctic_and_a_day_at_the_equator_is_twelve_hours():
    assert K.sun_times(date(2024, 12, 21), 69.65, 18.96) == (None, None, "night")
    assert K.sun_times(date(2024, 6, 21), 69.65, 18.96) == (None, None, "day")
    r, s, _ = K.sun_times(date(2024, 3, 20), 0.0, 0.0)
    assert 12 * 60 + 2 <= (s - r) / 60 <= 12 * 60 + 10  # refraction and the disc add a few minutes


def test_day_and_night_turn_at_sunrise_and_sunset():
    day = date(2026, 3, 24)
    rise, set_, _ = K.sun_times(day, HOME["lat"], HOME["lon"])
    before = K.sun_now(rise - 60, HOME["lat"], HOME["lon"], DENVER)
    assert before == {"up": False, "next": rise, "polar": ""}
    assert K.sun_now(rise + 60, HOME["lat"], HOME["lon"], DENVER) == {"up": True, "next": set_, "polar": ""}
    after = K.sun_now(set_ + 60, HOME["lat"], HOME["lon"], DENVER)
    assert not after["up"] and after["next"] == K.sun_times(date(2026, 3, 25), HOME["lat"], HOME["lon"])[0]


def test_the_clock_says_the_time_as_people_say_it():
    assert K.clock(datetime(2026, 3, 24, 15, 0, tzinfo=DENVER).timestamp(), DENVER) == "3 pm"
    assert K.clock(datetime(2026, 3, 24, 7, 5, tzinfo=DENVER).timestamp(), DENVER) == "7:05 am"
    assert K.clock(datetime(2026, 3, 24, 0, 30, tzinfo=DENVER).timestamp(), DENVER) == "12:30 am"


# ── the scene: the hour, the body, the layers ────────────────────────

WINTER = datetime(2026, 12, 19, 0, 0, tzinfo=DENVER)  # sunrise 7:18, sunset 4:38; a growing moon, nearly full at night


def winter(hh: int, mm: int = 0) -> float:
    return WINTER.replace(hour=hh, minute=mm).timestamp()


@pytest.mark.parametrize("hh, mm, want", [
    (5, 0, "night"), (6, 40, "dawn"), (7, 30, "dawn"), (8, 10, "day"), (12, 0, "day"), (15, 30, "golden"),
    (16, 40, "dusk"), (17, 25, "night"), (23, 0, "night")])
def test_the_sky_turns_dawn_day_golden_dusk_and_night_by_the_sun_there(hh, mm, want):
    assert K.band(winter(hh, mm), HOME["lat"], HOME["lon"], DENVER) == want


def test_the_bands_hold_through_a_polar_day_and_night():
    north = (78.2, 15.6)
    summer = datetime(2026, 6, 21, 2, 0, tzinfo=ZoneInfo("Arctic/Longyearbyen")).timestamp()
    assert K.band(summer, *north, ZoneInfo("Arctic/Longyearbyen")) == "day"
    assert K.band(winter(12), *north, ZoneInfo("Arctic/Longyearbyen")) == "night"


def test_the_sun_rises_at_the_left_stands_highest_at_noon_and_sets_at_the_right():
    mo = K.moon(winter(12))
    rise, set_, _ = K.sun_times(WINTER.date(), HOME["lat"], HOME["lon"])
    early = K.body(rise + 60, HOME["lat"], HOME["lon"], DENVER, mo, 3)
    noon = K.body(K.solar_noon(WINTER.date(), HOME["lon"]), HOME["lat"], HOME["lon"], DENVER, mo, 3)
    late = K.body(set_ - 60, HOME["lat"], HOME["lon"], DENVER, mo, 3)
    assert early[0] == noon[0] == late[0] == "sun"
    assert early[1] < .01 and early[2] < .05 and abs(noon[1] - .5) < .01 and noon[2] > .99
    assert late[1] > .99 and late[2] < .05


def test_at_night_the_moon_shows_while_it_is_up_and_not_after_it_sets():
    up = K.body(winter(21), HOME["lat"], HOME["lon"], DENVER, K.moon(winter(21)), 3)
    assert up[0] == "moon-3" and .4 < up[1] < .7 and up[2] > .9  # a growing moon, high in the south at 9 pm
    waning = datetime(2026, 12, 3, 21, 0, tzinfo=DENVER).timestamp()  # a moon past last quarter rises after midnight
    assert K.body(waning, HOME["lat"], HOME["lon"], DENVER, K.moon(waning), 6) == ("", 0.0, 0.0)


def test_every_weather_code_hour_and_scenery_draws_layers_the_sheet_has():
    have = {f"sky.svg#{i}" for i in S.ORDER} | {f"scenery/{k}.svg#{r}" for k, v in K.sceneries().items() for r in v["roles"]}
    for code, (cover, fall, word) in K.WMO.items():
        plain(word)
        for hour in ("dawn", "day", "golden", "dusk", "night"):
            for scenery in K.sceneries():
                got = K.scene(scenery, hour, cover, fall, "moon-3", True)
                ids = got["sky"] + got["land"] + got["drift"] + got["low"] + ([got["body"]] if got["body"] else [])
                assert set(ids) <= have, (code, hour, scenery, set(ids) - have)
                assert ("sky.svg#bolt" in got["sky"]) == (fall == "storm"), code
                assert bool(got["low"]) == bool(fall), code  # what falls falls over the land too
                if cover in ("clear", "few", "part"):
                    assert got["body"] == "sky.svg#moon-3" and not got["drift"], code
                else:
                    assert got["body"] == "" and "sky.svg#clouds-deck" in got["sky"], code  # a gray sky hides the body
                assert got["land"][0].startswith(f"scenery/{scenery}.svg#")


def test_a_few_skies_compose_as_drawn():
    roles = {k: v["roles"] for k, v in K.sceneries().items()}
    sky = lambda *ids: [f"sky.svg#{i}" for i in ids]  # noqa: E731
    clear_night = K.scene("mountain", "night", "clear", "", "moon-3", True)
    assert clear_night == {"body": "sky.svg#moon-3", "sky": sky("stars"), "drift": [], "low": [],
                           "land": [f"scenery/mountain.svg#{r}" for r in roles["mountain"]]}  # the chimney smokes at night
    assert K.scene("mountain", "day", "sky", "", "sun", True)["sky"] == []  # sun and moon only: a clear sky
    assert K.scene("mountain", "day", "sky", "", "sun", True)["land"][-1] == "scenery/mountain.svg#window"  # no smoke by day
    assert K.scene("city", "dusk", "few", "", "", True)["sky"] == sky("star-first", "clouds-few")
    assert K.scene("desert", "dawn", "clear", "", "sun", True)["sky"] == sky("birds")
    assert K.scene("desert", "dawn", "clear", "", "sun", False)["sky"] == []  # not every morning
    assert K.scene("coast", "day", "part", "", "sun", True)["sky"] == sky("clouds-few", "clouds-part")
    fog = K.scene("mountain", "dawn", "fog", "", "sun", True)
    assert fog["land"][2] == "sky.svg#fog" and fog["body"] == "" and fog["drift"] == []
    rain_night = K.scene("coast", "night", "wet", "rain", "moon-3", True)
    assert rain_night == {"body": "", "sky": sky("clouds-deck", "rain"), "drift": sky("low-clouds"), "low": sky("rain-low"),
                          "land": [f"scenery/coast.svg#{r}" for r in roles["coast"]]}
    snow = K.scene("city", "day", "dark", "snow-heavy", "sun", True)
    assert snow["sky"] == sky("clouds-deck", "snow") and snow["low"] == sky("snow-low")
    assert K.scene("desert", "day", "wet", "snow", "", True)["land"][-1] == "scenery/desert.svg#smoke"  # a fire on a snowy day
    assert K.scene("mountain", "day", "dark", "storm", "", True)["sky"] == sky("clouds-deck", "rain", "bolt")
    assert K.scene("mountain", "night", "wet", "sleet", "", True)["low"] == sky("sleet-low")


# ── Match my place: the scenery from where he is, offline ────────────

@pytest.fixture
def table_defaults(monkeypatch):
    """The matching rule at its code defaults, the cache empty before and after."""
    monkeypatch.setattr(K, "_setting", lambda key, default: default)
    match = K._match
    match.cache_clear()
    yield
    match.cache_clear()


@pytest.mark.parametrize("lat, lon, want", [
    (32.72, -117.16, "city"),       # a large city on a sea coast: the city wins
    (40.71, -74.01, "new-york"),    # a city with a scenery of its own
    (33.45, -112.07, "city"),       # a large city in a desert climate
    (44.9, -66.99, "coast"),        # a small town on a sea coast, far from large cities
    (0.0, -140.0, "coast"),         # the middle of an ocean
    (23.0, 12.0, "desert"),         # a hot desert far from any city
    (43.0, 103.0, "desert"),        # a cold desert
    (40.0149, -105.2705, "mountain"),  # the tests' home: a dry steppe, not a desert, beyond a city's reach
    (90.0, 0.0, "coast"),           # the north pole: sea ice on open sea
    (-90.0, 0.0, "mountain"),       # the south pole: land, an ice climate
    (10.0, 180.0, "coast"), (10.0, -180.0, "coast"),  # the date line from either side
])
def test_match_my_place_finds_a_city_a_coast_a_desert_or_mountains(table_defaults, lat, lon, want):
    assert K.scenery_for(lat, lon) == want


def test_a_citys_reach_grows_with_the_city_and_follows_the_setting(table_defaults, monkeypatch):
    """On a made-up map, all land and all desert, with one city of four
    million people: it reaches farther than the setting's distance."""
    made_up = {"cities": [(30.0, 30.0, 4000)], "land": bytes([255]) * (1440 * 720 // 8), "dry": bytes([1]) * (720 * 360)}
    monkeypatch.setattr(K, "_places", lambda: made_up)
    reach = K.CITY_KM * 4 ** 0.25
    assert reach > K.CITY_KM
    assert K.scenery_for(*K._ahead(30.0, 30.0, reach - 4, 90)) == "city"
    assert K.scenery_for(*K._ahead(30.0, 30.0, reach + 6, 90)) == "desert"
    K._match.cache_clear()
    monkeypatch.setattr(K, "_setting", lambda key, default: 5 if key == "home.sky.city_km" else default)
    assert K.scenery_for(*K._ahead(30.0, 30.0, reach - 4, 90)) == "desert"
    assert K.scenery_for(30.0, 30.0) == "city"


def test_match_takes_the_place_rounded_as_the_weather_does(table_defaults, monkeypatch):
    seen = []
    monkeypatch.setattr(K, "_match", lambda lat, lon, city_km, coast_km: seen.append((lat, lon)) or "mountain")
    K.scenery_for(40.01494, -105.27049)
    K.scenery_for(40.0, 254.73)  # a longitude past 180 turns round
    assert seen == [K.rounded(40.01494, -105.27049), (40.0, -105.3)]


def test_the_table_is_small_reads_with_the_standard_library_and_without_it_the_land_is_mountains(
        table_defaults, monkeypatch, tmp_path):
    assert K.PLACES_FILE.stat().st_size < 150_000
    t = K._places()
    assert len(t["cities"]) > 1000 and len(t["land"]) == 1440 * 720 // 8 and len(t["dry"]) == 720 * 360
    assert all(-90 <= lat <= 90 and -180 <= lon <= 180 and pop >= 250 for lat, lon, pop in t["cities"])
    monkeypatch.setattr(K, "PLACES_FILE", tmp_path / "none.bin")
    K._places.cache_clear()
    try:
        assert K.scenery_for(33.45, -112.07) == "mountain"  # no table, no guess: the default land
    finally:
        K._places.cache_clear()


def test_match_my_place_follows_where_he_is_and_his_choice_wins(table_defaults):
    city = {"name": "Sun Flats", "lat": 33.45, "lon": -112.07, "tz": "America/Phoenix"}
    assert tile(NOON, state("sky", place=city))["scenery"] == "city"
    assert tile(NOON, state("sky"))["scenery"] == "mountain"  # the tests' home
    trip = {"lat": 23.0, "lon": 12.0, "tz": "Africa/Tripoli", "at": NOON - 3600}
    md = {"kind": "travel", "until": "", "why": "time zone"}
    away = tile(NOON, state("sky", trip=trip), md, device_zone="Africa/Tripoli")
    assert away["scenery"] == "desert" and away["land"][0] == "scenery/desert.svg#far"  # a trip's place has its own
    chosen = state("sky", place=city)
    chosen.update(scenery="coast")
    assert tile(NOON, chosen)["scenery"] == "coast"  # his choice is never changed by code


def test_the_matching_distances_are_typed_settings_and_no_policy():
    for key in ("home.sky.city_km", "home.sky.coast_km"):
        assert key in P.SETTINGS and not P.is_policy_key(key)
        assert P.check_value(key, "30") == 30
        with pytest.raises(ValueError):
            P.check_value(key, 0)


def test_the_scene_names_the_scenery_and_the_still_setting():
    st = state("sky")
    st.update(scenery="coast", still=True)
    got = tile(winter(12), st)
    assert (got["scenery"], got["still"], got["band"], got["cover"], got["body"]) == ("coast", True, "day", "sky", "sky.svg#sun")
    assert got["land"] == [f"scenery/coast.svg#{r}" for r in K.sceneries()["coast"]["roles"]]
    st.update(scenery="volcano")  # a value from an older or a hand-made file: the default
    assert tile(winter(12), st)["scenery"] == "mountain"
    rain_night = tile(winter(21), state(w=weather(winter(21), 63, 6.0, rows=[(63, 6)] * 8)))
    assert (rain_night["band"], rain_night["cover"], rain_night["fall"], rain_night["body"]) == ("night", "wet", "rain", "")
    assert (rain_night["x"], rain_night["h"]) == (0.0, 0.0)
    snow_dawn = tile(winter(7, 30), state(w=weather(winter(7, 30), 73, -4.0, rows=[(73, -4)] * 6)))
    assert snow_dawn["band"] == "dawn" and snow_dawn["low"] == ["sky.svg#snow-low"] and snow_dawn["still"] is False


def test_south_of_the_equator_the_moon_is_lit_on_the_other_side():
    south = {"name": "Far South", "lat": -33.9, "lon": 151.2, "tz": "Australia/Sydney"}
    north = tile(EVENING, state("sky"))
    assert north["body"] == "sky.svg#moon-1"  # growing: lit on the right, as the northern sky shows it
    at_night_south = utc("2024-01-15T11:00")  # 10 pm in the south, the same moon
    got = K.tile(src_at(at_night_south, state("sky", place=south)), {"kind": "normal"})
    assert got["body"] == "sky.svg#moon-7" and got["band"] == "night"  # the same moon, lit on the left


# ── what leaves the machine ──────────────────────────────────────────

def test_the_coordinates_leave_rounded_to_a_tenth_and_nothing_else_about_him():
    url = K.OpenMeteo().address(40.0149, -105.2705)
    parts = urllib.parse.urlsplit(url)
    assert parts.scheme == "https" and parts.hostname == "api.open-meteo.com"
    q = dict(urllib.parse.parse_qsl(parts.query))
    assert q == {"latitude": "40.0", "longitude": "-105.3", "current": "temperature_2m,weather_code,wind_speed_10m",
                 "hourly": "temperature_2m,weather_code", "forecast_days": "2", "timeformat": "unixtime"}
    assert K.rounded(-33.8688, 151.2093) == (-33.9, 151.2)
    assert K.place_key(40.0149, -105.2705) == "40.0,-105.3" == K.place_key(40.04, -105.26)


def test_a_request_sends_the_rounded_place_and_reads_a_checked_answer(monkeypatch, private):
    seen = {}
    body = json.dumps({"current": {"time": NOON, "temperature_2m": 11.5, "weather_code": 2, "wind_speed_10m": 9.0},
                       "hourly": {"time": [NOON + 3600, NOON + 7200, NOON + 10800],
                                  "weather_code": [3, 777, 61], "temperature_2m": [11.0, 10.0, None]}}).encode()

    class Answer:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n):
            return body

    def fake(req, timeout):
        seen.update(url=req.full_url, headers=dict(req.header_items()), timeout=timeout)
        return Answer()
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    got = K.OpenMeteo().get(40.0, -105.3)
    assert "latitude=40.0&longitude=-105.3" in seen["url"] and seen["timeout"] == K.TIMEOUT_S
    assert seen["headers"]["User-agent"] == "Tacitus"
    assert got == {"now": {"t": 11.5, "code": 2, "wind": 9.0, "time": NOON},
                   "hours": [[NOON + 3600, 3, 11.0]]}  # an unknown code and a missing reading are dropped
    log = private / "logs" / "outbound-owner.jsonl"
    rec = json.loads(log.read_text().splitlines()[-1])
    assert rec["event"] == "fetch" and rec["source"] == "sky" and rec["host"] == "api.open-meteo.com"
    assert rec["status"] == 200


@pytest.mark.parametrize("bad", [None, [], {}, {"current": {"time": 1, "temperature_2m": 3}},
                                 {"current": {"time": 1, "temperature_2m": "warm", "weather_code": 0}},
                                 {"current": {"time": 1, "temperature_2m": 3, "weather_code": 12}}])
def test_an_answer_of_another_shape_is_refused(bad):
    with pytest.raises(ValueError):
        K.OpenMeteo.parse(bad)


# ── the weather kept on disk ─────────────────────────────────────────

def test_one_request_per_place_each_half_hour_and_the_answer_is_kept(private):
    fake, news = Fake(), []
    t = NOON
    assert K.refresh(40.0149, -105.2705, now=t, provider=fake, wall=lambda: t, background=False,
                     on_new=lambda: news.append(1))
    kept = json.loads((private / K.CACHE_FILE).read_text())
    assert kept["key"] == "40.0,-105.3" and kept["at"] == t and kept["now"]["code"] == 0
    assert stat.S_IMODE((private / K.CACHE_FILE).stat().st_mode) == 0o600
    assert fake.asked == [(40.0, -105.3)] and news == [1]
    assert not K.refresh(40.0149, -105.2705, now=t + 120, provider=fake, background=False)
    assert not K.refresh(40.0149, -105.2705, now=t + K.REFRESH_S - 1, provider=fake, background=False)
    assert K.refresh(40.0149, -105.2705, now=t + K.REFRESH_S + 1, provider=fake, background=False)
    assert len(fake.asked) == 2


def test_a_failed_request_waits_as_long_as_an_answer_does(private):
    broken = Fake(error=OSError("no route"))
    assert K.refresh(40.0, -105.3, now=NOON, provider=broken, background=False)
    for later in (60, 600, K.REFRESH_S - 1):
        assert not K.refresh(40.0, -105.3, now=NOON + later, provider=broken, background=False)
    assert len(broken.asked) == 1
    assert K.refresh(40.0, -105.3, now=NOON + K.REFRESH_S, provider=broken, background=False)
    assert len(broken.asked) == 2


def test_a_new_place_waits_a_minute_after_any_request_and_one_runs_at_a_time(private):
    fake = Fake()
    assert K.refresh(40.0, -105.3, now=NOON, provider=fake, background=False)
    assert not K.refresh(38.7, -9.1, now=NOON + 30, provider=fake, background=False)
    assert K.refresh(38.7, -9.1, now=NOON + K.MIN_GAP_S, provider=fake, background=False)
    K._BUSY.add("somewhere")
    assert not K.refresh(51.5, -0.1, now=NOON + K.REFRESH_S * 4, provider=fake, background=False)
    assert len(fake.asked) == 2


def test_the_weather_shows_while_fresh_with_its_time_once_old_and_then_only_the_sky():
    rows = [(0, 13), (1, 14)]
    fresh = tile(NOON, state(w=weather(NOON, 0, 12.0, rows=rows, age=600)))
    assert fresh["temp"] == "54°" and fresh["at"] == "" and fresh["read_at"] == NOON - 600
    old = tile(NOON, state(w=weather(NOON, 0, 12.0, rows=rows, age=K.SHOW_AGE_S + 60)))
    assert old["temp"] == "54°" and old["at"] == "12:09 pm" and "at 12:09 pm" in old["say"]
    gone = tile(NOON, state(w=weather(NOON, 0, 12.0, rows=rows, age=K.STALE_S + 60)))
    assert gone["temp"] == "" and gone["read_at"] is None and gone["cover"] == "sky" and gone["body"] == "sky.svg#sun"
    assert gone["line"].startswith("Sunset at ")


def test_weather_kept_for_another_place_is_not_shown_there():
    elsewhere = {"name": "Elsewhere", "lat": 38.7, "lon": -9.1, "tz": "Europe/Lisbon"}
    got = tile(NOON, state(w=weather(NOON, 63, 7.0, place=elsewhere)))
    assert got["temp"] == "" and got["fall"] == "" and "sky.svg#rain" not in got["sky"]


# ── no request from a resident process ───────────────────────────────

def test_a_resident_process_never_asks_and_reads_nothing(monkeypatch, private):
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: False)
    fake = Fake()
    assert not K.refresh(40.0, -105.3, now=NOON, provider=fake, background=False)
    assert fake.asked == [] and not (private / K.CACHE_FILE).exists()
    assert K.read(src_at(NOON, {}, device_zone="America/Denver")) == {}
    with pytest.raises(ValueError):
        K.save({"sky": "weather"})


def test_read_asks_only_in_weather_mode_for_a_place_he_set_while_someone_looks(monkeypatch, private):
    asked = []
    monkeypatch.setattr(K, "refresh", lambda lat, lon, **kw: asked.append((lat, lon, kw["now"])) or True)
    looking = src_at(NOON, {}, device_zone="America/Denver")
    assert K.read(looking)["sky"] == "sky" and asked == []  # the default asks nothing
    K.save({"sky": "weather"})
    st = K.read(looking)
    assert st["sky"] == "weather" and asked == []  # no place set: the zone's point gets no weather
    K.save({"place": {"name": "Pine Hollow", "lat": "40.0149", "lon": "-105.2705"}})
    K.read(looking)
    assert asked == [(40.015, -105.27, NOON)]
    nobody = src_at(NOON, {})
    nobody.checkin = {"last": NOON - K.LOOK_S - 60}
    K.read(nobody)
    assert len(asked) == 1  # nobody looked lately: the tick asks nothing
    nobody.checkin = {"last": NOON - 600}
    K.read(nobody)
    assert len(asked) == 2
    K.save({"sky": "off"})
    assert K.read(looking)["sky"] == "off" and len(asked) == 2


def test_the_tick_reads_the_sky_and_the_new_weather_tells_the_apps(monkeypatch, private):
    """Home's live sources read the sky in the bot; an answer that lands
    clears Home's cache and sends the `home` event."""
    K.save({"sky": "weather", "place": {"name": "Pine Hollow", "lat": 40.0149, "lon": -105.2705}})
    fake = Fake(answer={"now": {"t": 5.0, "code": 63, "wind": 3.0, "time": NOON}, "hours": []})
    monkeypatch.setitem(K.PROVIDERS, K.PROVIDER, fake)
    real = K.refresh
    monkeypatch.setattr(K, "refresh", lambda *a, **kw: real(*a, **{**kw, "background": False, "wall": lambda: NOON}))
    src = F.sources()
    src.now, src.device_zone = NOON, "America/Denver"
    changed = []
    st = K.read(src, lambda: changed.append(1))
    assert fake.asked == [(40.0, -105.3)] and changed == [1]
    assert st["weather"] == {}  # this read had none yet; the next read has it
    src.sky = K.read(src)
    drawn = H.build(src)["sky"]
    assert (drawn["cover"], drawn["fall"], drawn["sky"], drawn["low"]) == ("wet", "rain", ["sky.svg#clouds-deck", "sky.svg#rain"], ["sky.svg#rain-low"])


# ── where he is ──────────────────────────────────────────────────────

def test_at_home_the_tile_is_for_his_place_and_without_one_for_his_zones_city():
    assert tile(NOON, state("sky"))["label"] == "Pine Hollow"
    none = tile(NOON, state("sky", place=None))
    assert none["label"] == "near Denver" and none["ask"] == ""
    vacation = tile(NOON, state("sky"), {"kind": "vacation", "until": "", "why": "calendar"})
    assert vacation["label"] == "Pine Hollow"  # off at home: still home


def test_in_another_time_zone_the_sky_is_near_its_city_with_no_weather_and_a_where_am_i():
    md = {"kind": "travel", "until": "", "why": "time zone"}
    got = tile(NOON, state(w=weather(NOON, 63, 7.0)), md, device_zone="Europe/Lisbon")
    assert got["label"] == "near Lisbon" and got["ask"] == "Where am I?" and got["temp"] == ""
    assert got["band"] == "dusk" and got["body"] == "sky.svg#moon-2"  # evening there: the sun has set, a half moon is up
    assert "Where am I?" in got["say"]
    by_mode = tile(NOON, state("sky"), {"kind": "travel", "until": "", "why": "travel mode"},
                   travel={"enabled": True, "timezone": "Asia/Tokyo", "until": "2026-03-30"})
    assert by_mode["label"] == "near Tokyo" and by_mode["ask"]
    same_zone_trip = tile(NOON, state("sky"), {"kind": "travel", "until": "", "why": "calendar"})
    assert same_zone_trip["label"] == "near Denver" and same_zone_trip["ask"]  # away, but nothing says where


def test_the_place_where_am_i_set_holds_for_this_trip_alone():
    trip = {"lat": 38.72, "lon": -9.14, "tz": "Europe/Lisbon", "at": NOON - 3600}
    md = {"kind": "travel", "until": "", "why": "time zone"}
    got = tile(NOON, state(w=weather(NOON, 0, 15.0, place=trip), trip=trip), md, device_zone="Europe/Lisbon")
    assert got["label"] == "near Lisbon" and got["ask"] == "" and got["temp"] == "59°"  # a place he set: weather
    home_again = tile(NOON, state("sky", trip=trip))
    assert home_again["label"] == "Pine Hollow"  # back home: the trip's place is not used
    other = tile(NOON, state("sky", trip=trip), md, device_zone="Asia/Tokyo")
    assert other["label"] == "near Tokyo"  # another trip, another zone
    later = NOON + (K.TRIP_DAYS + 1) * 86400
    stale = tile(later, state("sky", trip=trip), md, device_zone="Europe/Lisbon")
    assert stale["ask"]  # too old: asked again
    far = {"lat": 41.15, "lon": -8.61, "tz": "Europe/Lisbon", "at": NOON - 60}
    near = tile(NOON, state("sky", trip=far), md, device_zone="Europe/Lisbon")
    assert near["label"] == "Here"  # more than NEAR_KM from Lisbon: no city's name is guessed
    assert near["say"].endswith(", where you are.")


def test_todays_trip_block_on_the_calendar_gives_its_place():
    first = datetime.fromtimestamp(NOON, DENVER).date()
    block = F.all_day("Conference trip", first, 3)
    block["location"] = {"displayName": "Harbor Hall, Seaport",
                         "address": {"city": "Seaport"}, "coordinates": {"latitude": 47.61, "longitude": -122.33}}
    md = {"kind": "travel", "until": "", "why": "calendar"}
    got = tile(NOON, state("sky"), md, briefing={"todays_events": [block]})
    assert got["label"] == "Seaport" and got["ask"] == ""
    block["location"] = {"displayName": "Somewhere", "address": {"city": "Chicago"}}
    by_city = tile(NOON, state("sky"), md, briefing={"todays_events": [block]})
    assert by_city["label"] == "Chicago"  # a city tzdata names: its point
    block["location"] = {"displayName": "Room 4"}
    unnamed = tile(NOON, state("sky"), md, briefing={"todays_events": [block]})
    assert unnamed["label"] == "near Denver" and unnamed["ask"]  # nothing is looked up anywhere
    block["subject"] = "Dentist"
    block["location"] = {"coordinates": {"latitude": 47.61, "longitude": -122.33}}
    assert tile(NOON, state("sky"), md, briefing={"todays_events": [block]})["label"] == "near Denver"


def test_the_zone_he_is_in_is_the_devices_then_travel_modes_then_home():
    """The clock Home's words read: the device's zone, else travel mode's
    while it is on, else home; the tile's times are on it."""
    home = "America/Denver"
    on = {"enabled": True, "timezone": "Asia/Tokyo", "until": "2026-03-30"}
    assert K.here_zone(src_at(NOON, {}, device_zone="Europe/Lisbon", travel=on), home) == "Europe/Lisbon"
    assert K.here_zone(src_at(NOON, {}, travel=on), home) == "Asia/Tokyo"
    assert K.here_zone(src_at(NOON, {}, travel={**on, "until": "2026-03-20"}), home) == home  # the trip is over
    assert K.here_zone(src_at(NOON, {}, travel={**on, "enabled": False}), home) == home
    assert K.here_zone(src_at(NOON, {}, device_zone="Not/AZone"), home) == home
    assert K.away_zone(src_at(NOON, {}, device_zone=home), home) == ""
    # on a trip block in another zone with the phone on its time, the sunset is said on the phone's clock
    first = datetime.fromtimestamp(NOON, DENVER).date()
    block = F.all_day("Workshop trip", first, 2)
    block["location"] = {"address": {"city": "Chicago"}}
    md = {"kind": "travel", "until": "", "why": "calendar"}
    got = tile(NOON, state("sky"), md, device_zone="America/Chicago", briefing={"todays_events": [block]})
    sunset = K.sun_times(first, *K.zones()["America/Chicago"][:2])[1]
    assert got["label"] == "Chicago" and got["line"] == f"Sunset at {K.clock(sunset, ZoneInfo('America/Chicago'))}"


def test_no_place_and_no_known_zone_is_no_tile():
    src = H.Sources(now=NOON, zone=ZoneInfo("UTC"))
    src.sky = state("sky", place=None)
    assert K.tile(src, {"kind": "normal"}) is None


# ── the line and the sentence ────────────────────────────────────────

@pytest.mark.parametrize("now, code, t, rows, wind, line", [
    (NOON, 63, 7.0, [(63, 7), (61, 7), (3, 6)], 5, "Rain until 4 pm"),
    (NOON, 2, 12.0, [(2, 12), (61, 11), (63, 10)], 5, "Rain from 3 pm"),
    (NOON, 3, 9.0, [(3, 9), (95, 8)], 5, "Storms from 3 pm"),
    (NOON, 0, 12.0, [(0, 13), (1, 14), (1, 12)], 5, "Dry today, high 57°"),
    (NOON, 0, 12.0, [(0, 13)], 52, "Windy, 32 mph"),
    (NOON, 73, -2.0, [(73, -2)] * 14, 5, "Snow all day"),
    (EVENING, 0, -3.0, [(0, -4), (0, -6), (1, -7)], 5, "Clear tonight, 19°"),
    (EVENING, 2, -3.0, [(2, -4), (2, -5)], 5, "Partly cloudy, 23°"),
    (EVENING, 3, 1.0, [(3, 1), (3, 0), (71, -1)], 5, "Snow from 10 pm"),
    (DAWN, 0, -1.0, [(0, 0), (1, 4), (2, 9)], 5, "Dry today, high 48°"),  # before sunrise: the day ahead
])
def test_one_short_line_for_the_rest_of_the_day_or_the_night(now, code, t, rows, wind, line):
    got = tile(now, state(w=weather(now, code, t, rows=rows, wind=wind)))
    assert got["line"] == line
    assert len(got["line"]) <= 22
    for words in (got["line"], got["say"], got["label"]):
        plain(words)
    assert f"{got['temp'][:-1]} degrees" in got["say"]


def test_the_sentence_names_the_sky_the_moon_the_temperature_and_the_place():
    night = tile(EVENING, state(w=weather(EVENING, 0, -3.0, rows=[(0, -4)])))
    assert night["say"] == "Clear, growing crescent moon, 27 degrees, clear tonight, 25°, in Pine Hollow."
    assert (night["body"], night["band"], night["sky"]) == ("sky.svg#moon-1", "night", ["sky.svg#stars"])
    rain = tile(NOON, state(w=weather(NOON, 63, 7.0, rows=[(63, 7), (3, 6)])))
    assert rain["say"] == "Rain, 45 degrees, rain until 3 pm, in Pine Hollow." and rain["body"] == ""
    sky_only = tile(EVENING, state("sky"))
    assert re.fullmatch(r"Growing crescent moon, sunrise at 7:\d\d am, in Pine Hollow\.", sky_only["say"])
    celsius = tile(NOON, state(w=weather(NOON, 0, 12.0), temp="C"))
    assert celsius["temp"] == "12°"


# ── the payload ──────────────────────────────────────────────────────

def test_home_carries_the_sky_ready_to_draw_and_none_when_off():
    src = F.sources()
    assert H.build(src)["sky"] is None  # no sky read (a test, a resident): no tile
    src.now = NOON
    src.sky = state(w=weather(NOON, 63, 7.0, rows=[(63, 7), (3, 6)]))
    got = H.build(src)["sky"]
    assert set(got) == {"label", "temp", "line", "at", "read_at", "say", "ask", "scenery", "look", "band", "cover", "fall",
                        "body", "x", "h", "sky", "land", "drift", "low", "still"}
    assert (got["cover"], got["fall"], got["body"], got["temp"]) == ("wet", "rain", "", "45°")
    src.sky = state("off")
    assert H.build(src)["sky"] is None


def test_the_home_event_does_not_go_out_as_the_minutes_pass():
    """The sky changes Home's signature only when what it draws changes,
    never because its weather got a minute older; the sun takes a step
    every BODY_STEP, a few times an hour."""
    a, b = F.sources(), F.sources()
    w = weather(NOON, 2, 12.0, rows=[(2, 12), (3, 11)])
    a.now, b.now = NOON, NOON + 60
    a.sky, b.sky = state(w=w), state(w=w)
    pa, pb = H.build(a), H.build(b)
    assert pa["sky"] == pb["sky"]
    assert H.signature(pa)
    a.now = NOON - NOON % K.BODY_STEP + K.BODY_STEP  # the next step
    assert H.build(a)["sky"]["x"] > pa["sky"]["x"]


# ── the settings ─────────────────────────────────────────────────────

class FakeHome:
    def __init__(self):
        self.changes = 0

    def changed(self):
        self.changes += 1


class FakeFE:
    def __init__(self):
        self.home = FakeHome()


def test_the_settings_page_checks_and_saves_sky_json(private):
    fe = FakeFE()
    page = K.SkySettings(fe)
    assert page.get() == {"sky": "sky", "temp": "F", "wind": "mph", "scenery": "match", "still": False, "place": None,
                          "matched": "Matched to your place: Denver.",  # the home zone's city, until he saves a place
                          "sceneries": [{"id": k, "name": v["name"], **({"group": v["group"]} if v["group"] else {})}
                                        for k, v in K.sceneries().items()],
                          "follow": True, "following": "",
                          "note": "Until you save your place, the sky is the one near Denver, with no weather."}
    out = page.save({"sky": "weather", "temp": "C"})
    assert out["sky"] == "weather" and out["temp"] == "C" and out["saved"] and fe.home.changes == 1
    out = page.save({"place": {"name": " Pine\nHollow <b> ", "lat": "40.01494", "lon": -105.27049}})
    assert out["place"] == {"name": "Pine Hollow b", "lat": 40.015, "lon": -105.27} and out["note"] == ""
    assert out["matched"] == "Matched to your place: Mountains."
    raw = json.loads((private / K.STATE_FILE).read_text())
    assert raw == {"sky": "weather", "temp": "C", "place": {"name": "Pine Hollow b", "lat": 40.015, "lon": -105.27,
                                                            "tz": "America/Denver"}}  # no scenery: Mountains, the default
    assert stat.S_IMODE((private / K.STATE_FILE).stat().st_mode) == 0o600
    out = page.save({"scenery": "coast", "still": True})
    assert (out["scenery"], out["still"], out["matched"]) == ("coast", True, "") and fe.home.changes == 3
    assert json.loads((private / K.STATE_FILE).read_text())["scenery"] == "coast"
    for bad in ({}, {"sky": "loud"}, {"temp": "K"}, {"wind": "knots"}, {"place": {"lat": 91, "lon": 0}},
                {"place": {"lat": "north", "lon": 3}}, {"colour": "red"}, "sky", {"scenery": "moon"}, {"scenery": True},
                {"still": "yes"}, {"still": 1}):
        with pytest.raises(ValueError) as e:
            page.save(bad)
        plain(str(e.value))
    assert page.save({"place": None})["place"] is None


def test_the_units_follow_the_home_zones_country_until_he_picks():
    assert K.default_units("America/Denver") == {"temp": "F", "wind": "mph"}
    assert K.default_units("Europe/Lisbon") == {"temp": "C", "wind": "kmh"}
    assert K.default_units("Europe/London") == {"temp": "C", "wind": "mph"}
    assert K.default_units("UTC") == {"temp": "C", "wind": "kmh"}
    assert K.settings({"temp": "C"}, "America/Denver")["temp"] == "C"


def test_where_am_i_keeps_the_trips_place_and_zone(private):
    assert K.set_trip(38.7223, -9.1393, "Europe/Lisbon", now=NOON)["said"] == \
        "Tacitus uses this place until you are back."
    assert K.load()["trip"] == {"name": "", "lat": 38.722, "lon": -9.139, "tz": "Europe/Lisbon", "at": NOON}
    K.set_trip(35.68, 139.69, "Not/AZone", now=NOON)
    assert K.load()["trip"]["tz"] == "Asia/Tokyo"  # a zone the device did not name: the nearest city's
    with pytest.raises(ValueError):
        K.set_trip("here", 3, now=NOON)


def test_the_trip_days_are_a_typed_setting_and_no_policy():
    assert "home.sky.trip_days" in P.SETTINGS and not P.is_policy_key("home.sky.trip_days")
    assert P.code_default("home.sky.trip_days") == K.TRIP_DAYS
    assert P.check_value("home.sky.trip_days", "5") == 5


# ── the route ────────────────────────────────────────────────────────

from test_web_frontend import make, owner  # noqa: E402


class StaticHome:
    def __init__(self):
        self.heres = []

    def payload(self, tz="", checkin=False):
        return {"greeting": {"text": "Hello."}}

    def here(self, lat, lon, tz=""):
        if lat > 90:
            raise ValueError("Latitude runs from -90 to 90 and longitude from -180 to 180.")
        self.heres.append((lat, lon, tz))
        return {"ok": True, "said": "Tacitus uses this place until you are back."}

    def tick(self):
        return {}


@pytest.fixture
def served(tmp_path):
    f = make(tmp_path)
    f.home = StaticHome()
    f.start()
    yield f
    f.stop()


def test_where_am_i_reaches_home_from_a_phone_away_from_home_too(served):
    relay = {"X-Tacitus-Relay": "0123456789abcdef"}
    status, _h, raw = owner(served, "POST", "/api/home/here", {"lat": 38.72, "lon": -9.14, "tz": "Europe/Lisbon"}, relay)
    assert status == 200 and json.loads(raw)["ok"] is True
    assert served.home.heres == [(38.72, -9.14, "Europe/Lisbon")]
    for bad in ({"lat": "38", "lon": 1}, {"lat": True, "lon": 1}, {"lon": 1}, {"lat": 1, "lon": 2, "tz": 5}):
        assert owner(served, "POST", "/api/home/here", bad)[0] == 400
    status, _h, raw = owner(served, "POST", "/api/home/here", {"lat": 95, "lon": 2})
    assert status == 400 and b"Latitude runs" in raw


def test_home_here_keeps_the_trip_and_reads_home_again(private):
    class FE:
        cfg: dict = {}

        def __init__(self):
            self.changed = 0

        def home_changed(self):
            self.changed += 1
    fe = FE()
    home = H.Home(fe, clock=lambda: NOON, sources=lambda tz: F.sources(), background=False)
    assert home.here(38.72, -9.14, "Europe/Lisbon")["ok"] and fe.changed == 1
    assert K.load()["trip"]["at"] == NOON


# ── the CLI ──────────────────────────────────────────────────────────

def test_the_cli_sets_the_mode_the_place_the_units_and_the_scenery_and_shows_the_scene(private, monkeypatch, capsys):
    monkeypatch.setattr(K.time, "time", lambda: NOON)
    assert K.main(["mode", "weather"]) == 0
    assert K.main(["place", "--name", "Pine Hollow", "--lat", "40.0149", "--lon", "-105.2705"]) == 0
    assert K.main(["units", "--temp", "C", "--wind", "kmh"]) == 0
    capsys.readouterr()
    assert K.main(["show"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["sky"] == "weather" and shown["temp"] == "C" and shown["place"]["tz"] == "America/Denver"
    assert shown["weather"] is None
    assert K.main(["tile"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert got["label"] == "Pine Hollow" and got["band"] == "day" and got["temp"] == "" and got["scenery"] == "mountain"
    assert K.main(["scenery", "desert"]) == 0 and K.main(["still", "on"]) == 0
    capsys.readouterr()
    assert K.main(["tile"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert got["scenery"] == "desert" and got["still"] is True and got["land"][0] == "scenery/desert.svg#far"
    assert K.main(["place", "--lat", "100", "--lon", "1"]) == 1
    assert "Latitude runs" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        K.main(["place", "--lat", "40", "--lon", "1", "--tz", "Mars/Olympus"])


# ── the sprite sheet ─────────────────────────────────────────────────

SVG = REPO / "botcore" / "botcore" / "chat" / "webui" / "sky.svg"


def test_sky_svg_and_the_scenery_files_are_what_the_script_draws():
    for path, text in S.files().items():
        assert path.read_text(encoding="utf-8") == text, f"run python3 scripts/sky_sprites.py ({path.name})"
    assert sorted(p.name for p in S.SCENERY_DIR.glob("*.svg")) == sorted(p.name for p in S.files() if p != S.OUT)


def test_each_sprite_is_whole_cells_inside_its_box_and_named_once():
    for path, order in [(SVG, S.ORDER)] + [(S.SCENERY_DIR / f"{k}.svg", list(v)) for k, v in S.LAYERS.items()]:
        text = path.read_text(encoding="utf-8")
        found = re.findall(r'<symbol id="([a-z0-9-]+)" viewBox="(-?\d+) (-?\d+) (\d+) (\d+)" shape-rendering="crispEdges">(.*?)</symbol>',
                           text)
        assert [f[0] for f in found] == order and len(set(order)) == len(order), path.name
        for name, x0, y0, w, h, body in found:
            for d in re.findall(r' d="([^"]+)"', body):
                assert re.fullmatch(r"(M\d+ -?\d+h\d+v\d+h-\d+z)+", d), (name, d[:80])
                for x, y, rw, rh in re.findall(r"M(\d+) (-?\d+)h(\d+)v(\d+)h-\d+z", d):
                    assert int(x0) <= int(x) and int(x) + int(rw) <= int(x0) + int(w), (name, x, rw)
                    assert int(y0) <= int(y) and int(y) + int(rh) <= int(y0) + int(h), (name, y, rh)
        assert "<script" not in text and "href" not in text and "style" not in text  # shapes only
    assert len([i for i in S.ORDER if re.fullmatch(r"moon-\d", i)]) == 8
    assert len(SVG.read_text(encoding="utf-8")) < 40_000  # every page reads it: the bodies, the sky, the weather
    for k in S.LAYERS:
        assert (S.SCENERY_DIR / f"{k}.svg").stat().st_size < 20_000  # one scenery's land, read only while it shows


def test_the_server_names_each_scenerys_layers_as_the_sheet_draws_them():
    got = K.sceneries()
    assert list(got)[:4] == ["mountain", "city", "desert", "coast"] and K.DEFAULT_SCENERY == "mountain"
    assert {k: got[k]["roles"] for k in S.LAYERS} == S.LAYERS
    assert {k: got[k]["name"] for k in S.NAMES} == S.NAMES
    assert all(got[k]["look"] == k and got[k]["group"] == "" and got[k]["snow"] for k in S.NAMES)
    assert K.choices()[:5] == ("match", "mountain", "city", "desert", "coast") and len(K.choices()) == 1 + len(got)


def test_a_scenery_is_a_file_present_and_one_taken_away_falls_back(tmp_path, monkeypatch):
    """The sceneries are the files present: one added is a choice with its
    title as its name; one gone is no choice, and a setting naming it
    matches the place again."""
    import shutil
    for k in ("mountain", "coast"):
        shutil.copy(S.SCENERY_DIR / f"{k}.svg", tmp_path / f"{k}.svg")
    (tmp_path / "harbour-town.svg").write_text('<svg><title>Harbour Town</title><symbol id="far"/><symbol id="near"/></svg>')
    (tmp_path / "Bad Name.svg").write_text('<svg><title>No</title><symbol id="far"/></svg>')
    (tmp_path / "untitled.svg").write_text('<svg><symbol id="far"/></svg>')
    monkeypatch.setattr(K, "SCENERY_DIR", tmp_path)
    K.sceneries.cache_clear()
    try:
        assert list(K.sceneries()) == ["mountain", "coast", "harbour-town"]
        assert K.sceneries()["harbour-town"] == {"name": "Harbour Town", "roles": ("far", "near"), "look": "harbour-town",
                                                 "group": "", "snow": True}
        assert K.settings({"scenery": "harbour-town"})["scenery"] == "harbour-town"
        assert K.settings({"scenery": "desert"})["scenery"] == "match"  # its file is gone
        st = state("sky")
        st.update(scenery="harbour-town")
        assert tile(NOON, st)["land"] == ["scenery/harbour-town.svg#far", "scenery/harbour-town.svg#near"]
    finally:
        K.sceneries.cache_clear()


def test_the_land_stays_under_the_bodies_and_what_stands_on_it_right_of_the_vote_buttons():
    """No land is higher than row 8, where the sun and the moon rise (rows
    0 to 15 of the land); a house, a water tower, a boat or a lighthouse
    stands right of column 300, which is right of the vote buttons on a
    phone (the city's windows are on every block)."""
    for scenery in S.SCENERIES:
        sheet = S.land_sheet(scenery)
        for role in S.LAYERS[scenery]:
            cells, _box = sheet[role]
            top = min(y for _x, y in cells)
            if role in ("far", "mid", "near", "sea", "tree-far", "tree"):
                assert top >= 8, (scenery, role, top)
            if role in ("house", "door", "window", "smoke") and (scenery, role) != ("city", "window"):
                assert min(x for x, _y in cells) >= 300, (scenery, role)
                assert top >= 1, (scenery, role)  # never up against the greeting


# ── the city pack ────────────────────────────────────────────────────

import sky_cities as C  # noqa: E402

NO_SNOW = ("san-francisco", "los-angeles", "rome", "sydney", "brisbane", "singapore")


def test_each_city_is_a_file_that_says_where_it_is_and_whether_it_snows():
    got = K.sceneries()
    cities = [k for k, v in got.items() if v["group"] == "Cities"]
    assert sorted(cities) == sorted(C.CITIES) and len(cities) == 16
    assert [got[k]["name"] for k in cities] == sorted(got[k]["name"] for k in cities)  # listed by name
    for k in cities:
        name, _draw, lat, lon, km, snow = C.CITIES[k]
        assert got[k]["name"] == name and got[k]["look"] == "city" and got[k]["at"] == (lat, lon) and got[k]["km"] == km
        assert got[k]["snow"] is snow and (k in NO_SNOW) is (not snow)
    page = K.page(K.settings({}))
    assert {"id": "paris", "name": "Paris", "group": "Cities"} in page["sceneries"]
    assert {"id": "mountain", "name": "Mountains"} in page["sceneries"]


@pytest.mark.parametrize("lat, lon, want", [
    (37.77, -122.42, "san-francisco"), (37.34, -121.89, "san-francisco"),  # the city, and the far end of its bay
    (47.37, 8.54, "zurich"), (47.5, 8.7, "city"),  # a small city matches close in only; farther, a city all the same
    (48.86, 2.35, "paris"), (-33.87, 151.21, "sydney"), (1.3, 103.8, "singapore"),
    (40.0149, -105.2705, "mountain"),  # the tests' home: beyond its big city's reach
])
def test_match_my_place_finds_a_named_city_within_its_reach(table_defaults, lat, lon, want):
    assert K.scenery_for(lat, lon) == want


@pytest.mark.parametrize("city", NO_SNOW)
def test_where_it_never_snows_snow_is_drawn_as_rain_and_the_words_stay(city):
    _name, _draw, lat, lon, _km, _snow = C.CITIES[city]
    place = {"name": "Somewhere", "lat": lat, "lon": lon, "tz": "UTC"}
    for code, drawn, low in ((73, "rain", "rain-low"), (75, "rain-heavy", "rain-low"), (66, "rain", "rain-low")):
        st = state(w=weather(NOON, code, -1.0, rows=[(code, -1)] * 4, place=place), place=place)
        st.update(scenery=city)
        got = tile(NOON, st)
        assert got["scenery"] == city and got["look"] == "city" and got["fall"] == drawn, code
        assert "sky.svg#rain" in got["sky"] and got["low"] == [f"sky.svg#{low}"] and "sky.svg#snow" not in got["sky"]
        assert got["say"].split(",")[0] == K.WMO[code][2]  # the words are the report's: snow, freezing rain
    st = state(w=weather(NOON, 73, -1.0, rows=[(73, -1)] * 4))
    st.update(scenery="paris")
    assert tile(NOON, st)["fall"] == "snow"  # a city where it snows draws snow

def folded(cid):
    """A city's layers with each landmark layer (<layer>-mark) folded back into its layer, and its roles without them."""
    drawn, roles = C.layers(cid)
    out = {r: dict(c) for r, c in drawn.items() if not r.endswith("-mark")}
    for r, c in drawn.items():
        if r.endswith("-mark"):
            out[r[:-5]].update(c)
    return out, tuple(dict.fromkeys(r.removesuffix("-mark") for r in roles))



def test_each_city_stands_inside_the_land_and_its_landmarks_where_a_phone_shows_them():
    for cid in C.CITIES:
        drawn, roles = folded(cid)
        for role in roles:
            cells = drawn[role]
            assert all(0 <= x < S.LW and 1 <= y < S.LH for x, y in cells), (cid, role)
        marks = [x for r in ("house", "door") for x, y in drawn[r] if y < 12]  # above where Home starts to fade the land
        shown = [x for x in marks if 280 <= x <= 415]  # right of the vote buttons on a 390 px phone
        assert len(shown) > 40 and len(shown) > len(marks) / 2, (cid, len(shown), len(marks))
        assert (S.SCENERY_DIR / f"{cid}.svg").stat().st_size < 20_000, cid


def test_mountains_behind_a_city_are_one_range_and_its_landmarks_keep_off_the_mirrored_edges():
    """Denver's and Zurich's mountains are one wall across the whole width,
    never single peaks: in every column the range stands higher than row 12,
    and snow lies on it. Every city keeps its landmarks off the outer
    columns, which a wide window shows mirrored: what stands there is no
    taller than a row of houses (Boston's brick rows reach row 11)."""
    for cid in ("denver", "zurich"):
        drawn, roles = folded(cid)
        assert roles[:3] == ("mid", "cap", "far"), cid  # the range at the back, its snow, the pale city in front
        tops = {}
        for x, y in drawn["mid"]:
            tops[x] = min(y, tops.get(x, S.LH))
        assert sorted(tops) == list(range(S.LW)) and max(tops.values()) <= 12, cid
        assert len(drawn["cap"]) > 300, cid
    for cid in C.CITIES:
        drawn, _roles = folded(cid)
        edge = [x for r in ("house", "gold", "door") for x, y in drawn[r] if y < 11 and not 200 <= x < 440]
        assert not edge, (cid, sorted(set(edge))[:5])


def test_fuji_stands_clear_the_stepped_tower_narrows_and_the_sign_is_nine_letters_on_the_hills():
    """Tokyo's volcano is a cone with a flat top and snow under its
    outline, with nothing in front of it above row 12; New York's stepped
    tower narrows from its shaft through its crown and mast to the antenna
    (a tower, not a block), the river in front across the whole width; Los
    Angeles's sign is nine pale letters standing on its green hills."""
    drawn, roles = folded("tokyo")
    assert roles[:3] == ("mid", "cap", "far")
    summit = min(y for _x, y in drawn["mid"])
    cone = {x for x, y in drawn["mid"] if y < 12}
    assert len([x for x, y in drawn["mid"] if y == summit]) >= 5 and len(cone) > 30
    assert not cone & {x for r in ("far", "house", "door") for x, y in drawn[r] if y < 12}
    snow_tops = [(x, y) for x, y in drawn["cap"] if (x, y - 1) not in drawn["cap"]]
    assert len(drawn["cap"]) > 60 and all((x, y - 1) in drawn["mid"] for x, y in snow_tops)  # under the outline
    drawn, _roles = folded("new-york")
    widths = [len([x for x, y in drawn["door"] if y == row and 300 <= x <= 316]) for row in range(1, 17)]
    assert widths == sorted(widths) and widths[0] == 1 and max(widths) == 7, widths
    assert {x for x, y in drawn["sea"] if y == 17} == set(range(S.LW))
    drawn, roles = folded("los-angeles")
    assert roles[0] == "near" and roles.index("cap") < roles.index("far")
    row = sorted(x for x, y in drawn["cap"] if y == min(y for _x, y in drawn["cap"]))
    assert len([x for x in row if x - 1 not in row]) == 9  # nine letters, a gap between each
    assert all((x, y) in drawn["near"] for x, y in drawn["cap"])  # standing on the hills, not in the sky


def _widths(cells, x0, x1, rows):
    return [len([x for x, y in cells if y == row and x0 <= x <= x1]) for row in rows]


def test_the_obelisk_and_the_dome_the_shells_and_the_arch_and_the_two_black_towers_stand_where_home_shows_them():
    """Washington's obelisk is a slim shaft from row 1, higher than
    anything else, the great dome stands on its colonnade above row 16
    and the city behind stays low; Sydney's shells rise to points in front
    of the arch, whose two chords stand apart over its deck, with the gold
    turret above row 8; Chicago's tube tower steps in to its top and two
    antennas, and the tapering tower carries two masts, over a wall of
    towers. All of it stands in rows 1 to 16, where Home shows the land."""
    drawn, _roles = folded("washington-dc")
    stone = {c for r in ("house", "door") for c in drawn[r]}
    assert (290, 1) in stone and all(0 < w <= 3 for w in _widths(stone, 286, 294, range(2, 17)))
    assert min(y for x, y in stone if not 286 <= x <= 294) > 1  # the obelisk is the tallest
    dark = sorted(x for x, y in drawn["door"] if y == 13 and 340 <= x <= 372 and drawn["door"][(x, y)] == "#")
    assert len(dark) >= 7 and all(b - a == 2 for a, b in zip(dark, dark[1:]))  # the columns, dark between them
    assert min(y for x, y in drawn["house"] if 346 <= x <= 366) <= 3 and min(y for _x, y in drawn["far"]) >= 13
    drawn, _roles = folded("sydney")
    shells = {c for r in ("house", "door") for c in drawn[r] if 276 <= c[0] <= 320 and c[1] < 15}
    top = {x: min(y for xx, y in shells if xx == x) for x in {x for x, _y in shells}}
    points = [x for x in top if x + 1 in top and top[x + 1] - top[x] >= 3]
    assert points and min(top.values()) <= 4 and len([c for c in shells if drawn["house"].get(c) == "#"]) > 120
    chords = sorted(y for x, y in drawn["door"] if x == 374 and y < 12)
    assert chords[0] <= 4 and chords[-1] - chords[0] >= 2 and all((x, 12) in drawn["door"] for x in range(330, 422))
    assert drawn["gold"] and max(y for _x, y in drawn["gold"]) < 8
    drawn, _roles = folded("chicago")
    widths = _widths(drawn["door"], 290, 310, range(4, 17))
    assert widths == sorted(widths) and len(set(widths)) >= 3 and _widths(drawn["door"], 290, 310, range(1, 4)) == [2, 2, 2]
    assert _widths(drawn["door"], 390, 406, range(2, 6)) == [2, 2, 2, 2]
    widths = _widths(drawn["door"], 390, 406, range(6, 18))
    assert widths == sorted(widths) and widths[0] < widths[-1]  # it tapers
    wall = {x for r in ("far", "mid") for x, y in drawn[r] if y == 12}
    assert set(range(200, 440)) <= wall


def test_the_deck_is_pale_the_needle_stands_on_its_legs_and_the_bridges_and_row_houses_come_up_where_home_shows_them():
    """Singapore's deck across its three towers is pale (the wall's colour,
    not the roof's red) and reaches past the last tower; Seattle's needle
    has its wide saucer, its waist and its legs spread, in front of the
    volcano, whose top stands clear of the towers; Brisbane's bridge peaks
    over each pier and dips between them, its deck at row 13; Boston's
    brick row houses stand above row 16."""
    drawn, _roles = folded("singapore")
    deck = sorted(x for x, y in drawn["house"] if y == 5)
    assert deck[0] < 332 and deck[-1] >= 376 and all(drawn["house"][(x, 5)] == "#" for x in deck)
    assert not [c for c, tone in drawn["house"].items() if tone == "+"]  # no roof red
    drawn, roles = folded("seattle")
    assert roles[:3] == ("mid", "cap", "far")
    needle = {c for r in ("house", "door") for c in drawn[r] if 280 <= c[0] <= 304}
    saucer, waist, legs = (_widths(needle, 280, 304, [row])[0] for row in (4, 9, 17))
    assert saucer >= 13 and waist <= 3 and legs == 3
    feet = sorted(x for x, y in needle if y == 17)
    assert feet[-1] - feet[0] >= 9
    summit = min(y for _x, y in drawn["mid"])
    peak = [x for x, y in drawn["mid"] if y == summit]
    assert summit <= 3 and not {x for r in ("far", "house", "door") for x, y in drawn[r] if y < 7} & set(peak)
    drawn, _roles = folded("brisbane")
    over = {px: min(y for x, y in drawn["door"] if x == px) for px in (288, 312, 336)}
    assert over[288] <= 3 and over[336] <= 3 and over[312] >= 8
    assert all((x, 13) in drawn["door"] for x in range(258, 367))
    drawn, _roles = folded("boston")
    assert len([x for (x, y), tone in drawn["house"].items() if x < 280 and y <= 15 and tone == "+"]) > 200


def test_a_landmarks_windows_and_gilding_show_and_sky_css_colours_every_layer():
    """A window drawn on a landmark lies over it (London's clock face), a
    landmark drawn over a skyline's window hides it, and every layer any
    scenery file names has its colour rule in sky.css."""
    drawn, roles = folded("london")
    assert roles.index("window") > roles.index("house") and (292, 8) in drawn["window"] and (292, 8) in drawn["house"]
    drawn, _roles = folded("sydney")  # the turret and the bridge drawn over the city's lit windows
    assert len(drawn["window"]) > 50 and not set(drawn["window"]) & {c for r in ("house", "gold", "door") for c in drawn[r]}
    drawn, roles = folded("denver")
    assert "gold" in roles and all(280 <= x <= 300 for x, _y in drawn["gold"])
    css = (S.OUT.parent / "sky.css").read_text(encoding="utf-8")
    for k, v in K.sceneries().items():
        for role in v["roles"]:
            assert f'use[href$="#{role}"]' in css, (k, role)


def test_what_falls_low_repeats_every_few_rows_so_it_can_wrap():
    sheet = S.sheet()
    for name in ("rain-low", "drizzle-low", "sleet-low", "snow-low"):
        cells, box = sheet[name]
        assert box == f"0 -{S.FALL} {S.LW} {S.LH + S.FALL}"
        for (x, y), tone in cells.items():
            if y + S.FALL < S.LH:
                assert cells.get((x, y + S.FALL)) == tone, (name, x, y)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
