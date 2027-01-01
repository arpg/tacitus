"""The forecast line at the top of Today, at the bot (preprocessor/sky.py,
docs/webchat.md, Weather): sunrise and sunset worked out here against
published times (the line is tonight's after sunset), the coordinates that
leave the machine, the weather kept on disk and how long its line shows, no
request from a resident process, from a test or for a place nobody gave,
weather on by default and a saved "off" kept, where the owner is (home, a
trip, travel mode, the calendar), where he goes today (a flight on the
calendar in each form, a trip block on the day it starts, with the phone
still at home), the weather of home and of a destination kept apart, the
airports table, the line and the place it names only away
from home, the payload (no picture, no date, no place label, no sun line),
the settings page and its file, the "Where am I?" route and the CLI.
Made-up places; the reference times are published ones. Every clock is
pinned."""
from __future__ import annotations

import json
import stat
import sys
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "tests"))

import home_fixtures as F  # noqa: E402
import home_screen as H  # noqa: E402
import owner_trust  # noqa: E402
import preferences as P  # noqa: E402
import sky as K  # noqa: E402
from plain_words import JARGON  # noqa: E402

DENVER = ZoneInfo("America/Denver")
# A made-up home: a place in the mountains with a name nobody lives at.
HOME = {"name": "Pine Hollow", "lat": 40.0149, "lon": -105.2705, "tz": "America/Denver"}
NOON = datetime(2026, 3, 24, 13, 10, tzinfo=DENVER).timestamp()       # a spring afternoon
EVENING = datetime(2024, 1, 15, 19, 30, tzinfo=DENVER).timestamp()    # a winter evening, after dark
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
            place=HOME, beside: dict | None = None, tz: str = "") -> dict:
    """The weather kept for `place`, as sky-weather.json holds it; `beside`: another place's, kept with it;
    `tz`: the place's zone, as the weather service named it."""
    reading = {"at": now - age, "tried": now - age, "now": {"t": t, "code": code, "wind": wind, "time": now - age},
               "hours": hours(now, rows), **({"tz": tz} if tz else {})}
    return {"tried": now - age, "places": {**(beside or {}).get("places", {}),
                                           K.place_key(place["lat"], place["lon"]): reading}}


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


def place(now, st, md=None, **kw) -> dict | None:
    """Where the forecast is for (K.where)."""
    return K.where(src_at(now, st, **kw), md or {"kind": "normal"}, st)


def line(now, st, md=None, **kw) -> str:
    return tile(now, st, md, **kw)["line"]


def plain(text: str) -> None:
    assert not JARGON.search(text), text
    assert "\u2014" not in text and "\u2013" not in text, text


# ── the sun ──────────────────────────────────────────────────────────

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


# ── what leaves the machine ──────────────────────────────────────────

def test_the_coordinates_leave_rounded_to_a_tenth_and_nothing_else_about_him():
    url = K.OpenMeteo().address(40.0149, -105.2705)
    parts = urllib.parse.urlsplit(url)
    assert parts.scheme == "https" and parts.hostname == "api.open-meteo.com"
    q = dict(urllib.parse.parse_qsl(parts.query))
    assert q == {"latitude": "40.0", "longitude": "-105.3", "current": "temperature_2m,weather_code,wind_speed_10m",
                 "hourly": "temperature_2m,weather_code", "forecast_days": "2", "timeformat": "unixtime",
                 "timezone": "auto"}  # "auto": the service names the place's zone; his own zone is not sent
    assert K.rounded(-33.8688, 151.2093) == (-33.9, 151.2)
    assert K.place_key(40.0149, -105.2705) == "40.0,-105.3" == K.place_key(40.04, -105.26)


def test_a_request_sends_the_rounded_place_and_reads_a_checked_answer(monkeypatch, private):
    seen = {}
    body = json.dumps({"timezone": "Europe/Zurich", "current": {"time": NOON, "temperature_2m": 11.5, "weather_code": 2, "wind_speed_10m": 9.0},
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
                   "hours": [[NOON + 3600, 3, 11.0]],  # an unknown code and a missing reading are dropped
                   "tz": "Europe/Zurich"}  # the place's zone, as the service names it
    assert K.OpenMeteo.parse({**json.loads(body), "timezone": "Not/AZone"})["tz"] == ""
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
    assert list(kept["places"]) == ["40.0,-105.3"] and kept["tried"] == t
    assert kept["places"]["40.0,-105.3"]["at"] == t and kept["places"]["40.0,-105.3"]["now"]["code"] == 0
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


def test_the_line_shows_while_the_reading_is_under_three_hours_old_and_then_nothing_does():
    """No temperature now beside it, no time of the reading, and no sun
    line in its place once the reading is old: the line, or nothing."""
    rows = [(0, 13), (1, 14)]
    fresh = tile(NOON, state(w=weather(NOON, 0, 12.0, rows=rows, age=600)))
    assert fresh == {"line": "Dry today, high 57°", "ask": ""}
    aging = tile(NOON, state(w=weather(NOON, 0, 12.0, rows=rows, age=K.STALE_S - 60)))
    assert aging == fresh  # an hour old, two hours old: the same words, with no "at 12:09 pm"
    gone = tile(NOON, state(w=weather(NOON, 0, 12.0, rows=rows, age=K.STALE_S + 60)))
    assert gone == {"line": "", "ask": ""}
    assert tile(NOON, state()) == {"line": "", "ask": ""}  # no reading yet


def test_weather_kept_for_another_place_is_not_shown_there():
    elsewhere = {"name": "Elsewhere", "lat": 38.7, "lon": -9.1, "tz": "Europe/Lisbon"}
    assert line(NOON, state(w=weather(NOON, 63, 7.0, place=elsewhere))) == ""


# ── no request from a resident process, and none without a place ─────

def test_a_resident_process_never_asks_and_reads_nothing(monkeypatch, private):
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: False)
    fake = Fake()
    assert not K.refresh(40.0, -105.3, now=NOON, provider=fake, background=False)
    assert fake.asked == [] and not (private / K.CACHE_FILE).exists()
    assert K.read(src_at(NOON, {}, device_zone="America/Denver")) == {}
    with pytest.raises(ValueError):
        K.save({"weather": True})


def test_weather_is_on_by_default_a_saved_off_stays_off_and_the_old_sun_and_moon_mode_is_weather(private):
    assert K.MODES == ("off", "weather")
    assert K.settings({})["sky"] == "weather" == K.load()["sky"]  # an install that never chose
    assert K.settings({"sky": "sky"})["sky"] == "weather"  # a value an older file may hold
    assert K.settings({"sky": "weather"})["sky"] == "weather"
    assert K.settings({"sky": "off"})["sky"] == "off"
    assert "scenery" not in K.settings({"scenery": "coast", "still": True}) and "still" not in K.settings({"still": True})
    K._write_json(K.STATE_FILE, {"sky": "off"})
    assert K.load()["sky"] == "off"
    K._write_json(K.STATE_FILE, {"sky": "sky", "scenery": "paris"})  # a file an older version wrote
    assert K.load()["sky"] == "weather"


def test_read_asks_only_for_a_place_he_gave_while_someone_looks_and_never_when_off(monkeypatch, private):
    asked = []
    monkeypatch.setattr(K, "refresh", lambda lat, lon, **kw: asked.append((lat, lon, kw["now"])) or True)
    looking = src_at(NOON, {}, device_zone="America/Denver")
    st = K.read(looking)
    assert st["sky"] == "weather" and asked == []  # on by default, and no place given: nothing is asked
    away = src_at(NOON, {}, device_zone="Europe/Lisbon")
    K.read(away)
    assert asked == []  # a time zone alone is no place: its city gets no request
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
    K.save({"weather": False})
    assert K.read(looking)["sky"] == "off" and len(asked) == 2
    K.save({"weather": True})
    K.read(looking)
    assert len(asked) == 3


def test_the_tick_reads_the_weather_and_the_new_line_tells_the_apps(monkeypatch, private):
    """Home's live sources read the weather in the bot; an answer that
    lands clears Home's cache and sends the `home` event."""
    K.save({"place": {"name": "Pine Hollow", "lat": 40.0149, "lon": -105.2705}})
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
    assert H.build(src)["forecast"] == {"line": "Rain all day", "ask": ""}


# ── where he is ──────────────────────────────────────────────────────

def test_at_home_the_forecast_is_for_his_place_and_without_one_his_zones_city_gets_none():
    got = place(NOON, state())
    assert (got["label"], got["exact"], got["home"]) == ("Pine Hollow", True, True)
    none = place(NOON, state(place=None))
    assert (none["label"], none["exact"], none["ask"], none["home"]) == ("near Denver", False, False, True)
    assert tile(NOON, state(place=None, w=weather(NOON, 63, 7.0))) == {"line": "", "ask": ""}  # no place he gave
    vacation = place(NOON, state(), {"kind": "vacation", "until": "", "why": "calendar"})
    assert vacation["label"] == "Pine Hollow"  # off at home: still home


def test_in_another_time_zone_with_no_place_there_is_no_forecast_and_a_where_am_i():
    md = {"kind": "travel", "until": "", "why": "time zone"}
    asks = {"line": "No forecast for this trip yet.", "ask": "Where am I?"}
    assert tile(NOON, state(w=weather(NOON, 63, 7.0)), md, device_zone="Europe/Lisbon") == asks  # home's rain is not said there
    got = place(NOON, state(), md, device_zone="Europe/Lisbon")
    assert (got["label"], got["exact"], got["ask"], got.get("home")) == ("near Lisbon", False, True, None)
    by_mode = {"kind": "travel", "until": "", "why": "travel mode"}
    assert tile(NOON, state(), by_mode, travel={"enabled": True, "timezone": "Asia/Tokyo", "until": "2026-03-30"}) == asks
    assert tile(NOON, state(), {"kind": "travel", "until": "", "why": "calendar"}) == asks  # away, but nothing says where
    plain(asks["line"])


def test_the_place_where_am_i_set_holds_for_this_trip_alone():
    trip = {"lat": 38.72, "lon": -9.14, "tz": "Europe/Lisbon", "at": NOON - 3600}
    md = {"kind": "travel", "until": "", "why": "time zone"}
    got = tile(NOON, state(w=weather(NOON, 0, 15.0, place=trip), trip=trip), md, device_zone="Europe/Lisbon")
    assert got == {"line": "Near Lisbon: clear tonight, 59°", "ask": ""}  # a place he set: its forecast, on its clock
    assert place(NOON, state(trip=trip))["label"] == "Pine Hollow"  # back home: the trip's place is not used
    other = tile(NOON, state(trip=trip), md, device_zone="Asia/Tokyo")
    assert other["ask"] == "Where am I?"  # another trip, another zone
    later = NOON + (K.TRIP_DAYS + 1) * 86400
    assert tile(later, state(trip=trip), md, device_zone="Europe/Lisbon")["ask"]  # too old: asked again
    far = {"lat": 41.15, "lon": -8.61, "tz": "Europe/Lisbon", "at": NOON - 60}
    near = tile(NOON, state(w=weather(NOON, 0, 15.0, place=far), trip=far), md, device_zone="Europe/Lisbon")
    assert near["line"] == "Here: clear tonight, 59°"  # more than NEAR_KM from Lisbon: no city's name is guessed


def test_todays_trip_block_on_the_calendar_gives_its_place():
    first = datetime.fromtimestamp(NOON, DENVER).date()
    block = F.all_day("Conference trip", first, 3)
    block["location"] = {"displayName": "Harbor Hall, Seaport",
                         "address": {"city": "Seaport"}, "coordinates": {"latitude": 47.61, "longitude": -122.33}}
    md = {"kind": "travel", "until": "", "why": "calendar"}
    got = place(NOON, state(), md, briefing={"todays_events": [block]})
    assert (got["label"], got["exact"], got["ask"]) == ("Seaport", True, False)
    seaport = {"lat": 47.61, "lon": -122.33}
    there = tile(NOON, state(w=weather(NOON, 2, 12.0, rows=[(2, 12), (61, 11)], place=seaport)), md,
                 briefing={"todays_events": [block]})
    assert there == {"line": "Seaport: rain from 3 pm", "ask": ""}
    block["location"] = {"displayName": "Somewhere", "address": {"city": "Chicago"}}
    by_city = place(NOON, state(), md, briefing={"todays_events": [block]})
    assert by_city["label"] == "Chicago" and by_city["exact"]  # a city tzdata names: its point
    for typed, town in (("Chicago", "Chicago"), ("Tokyo, Japan", "Tokyo")):  # a location typed by hand, as every Google block has it
        block["location"] = {"displayName": typed}
        by_name = place(NOON, state(), md, briefing={"todays_events": [block]})
        assert (by_name["label"], by_name["exact"], by_name["ask"]) == (town, True, False), typed
    block["location"] = {"displayName": "Room 4"}
    unnamed = place(NOON, state(), md, briefing={"todays_events": [block]})
    assert unnamed["label"] == "near Denver" and unnamed["ask"]  # nothing is looked up anywhere
    block["subject"] = "Dentist"
    block["location"] = {"coordinates": {"latitude": 47.61, "longitude": -122.33}}
    assert place(NOON, state(), md, briefing={"todays_events": [block]})["label"] == "near Denver"


def test_the_zone_he_is_in_is_the_devices_then_travel_modes_then_home():
    """The clock Home's words read: the device's zone, else travel mode's
    while it is on, else home; the line's times are on it."""
    home = "America/Denver"
    on = {"enabled": True, "timezone": "Asia/Tokyo", "until": "2026-03-30"}
    assert K.here_zone(src_at(NOON, {}, device_zone="Europe/Lisbon", travel=on), home) == "Europe/Lisbon"
    assert K.here_zone(src_at(NOON, {}, travel=on), home) == "Asia/Tokyo"
    assert K.here_zone(src_at(NOON, {}, travel={**on, "until": "2026-03-20"}), home) == home  # the trip is over
    assert K.here_zone(src_at(NOON, {}, travel={**on, "enabled": False}), home) == home
    assert K.here_zone(src_at(NOON, {}, device_zone="Not/AZone"), home) == home
    assert K.away_zone(src_at(NOON, {}, device_zone=home), home) == ""
    # on a trip block in another zone with the phone on its time, the rain's hour is said on the phone's clock
    first = datetime.fromtimestamp(NOON, DENVER).date()
    block = F.all_day("Workshop trip", first, 2)
    block["location"] = {"address": {"city": "Chicago"}}
    md = {"kind": "travel", "until": "", "why": "calendar"}
    lat, lon = K.zones()["America/Chicago"][:2]
    w = weather(NOON, 2, 12.0, rows=[(2, 12), (61, 11)], place={"lat": lat, "lon": lon})
    got = tile(NOON, state(w=w), md, device_zone="America/Chicago", briefing={"todays_events": [block]})
    assert got["line"] == "Chicago: rain from 4 pm"  # 3 pm at home


def test_with_no_place_and_no_known_zone_there_is_nothing_to_show():
    src = H.Sources(now=NOON, zone=ZoneInfo("UTC"))
    src.sky = state(place=None)
    assert K.where(src, {"kind": "normal"}, src.sky) is None
    assert K.tile(src, {"kind": "normal"}) == {"line": "", "ask": ""}


# ── where he goes today ──────────────────────────────────────────────

FLY = datetime(2026, 3, 24, 8, 0, tzinfo=DENVER).timestamp()    # the morning of a flight, the phone still at home
ZURICH = dict(zip(("lat", "lon"), K.zones()["Europe/Zurich"][:2]))
SNOW = [(3, 2)] * 6 + [(73, 0)] * 9    # dry until 3 pm at home, which is 10 pm in Zurich, then snow
FAIR = [(0, 13)] * 15
PHONE = "phone0123456789a"
TRIP = {"kind": "travel", "until": "", "why": "calendar"}


def flight(title: str, hour: int, spot: str = "", day: int = 0) -> dict:
    """A timed event as a calendar holds a flight: its title, where it leaves from, two hours long."""
    start = datetime(2026, 3, 24 + day, hour, 0, tzinfo=DENVER).timestamp()
    return {**F.event(title, start, start + 2 * 3600), "location": {"displayName": spot}}


def phone_at(st: dict, now: float, pos=(40.0, -105.3), tz="America/Denver") -> dict:
    """`st` with the phone's newest report: at home unless `pos` says elsewhere."""
    st["devices"] = {PHONE: {"tz": tz, "seen": now - 600, "pos": list(pos), "pos_at": now - 600, "pos_tz": tz}}
    return st


def two_places(now: float = FLY) -> dict:
    """The weather kept for home (fair) and for Zurich (snow from 10 pm there), apart."""
    return weather(now, 0, 4.0, rows=SNOW, place=ZURICH, tz="Europe/Zurich", beside=weather(now, 0, 12.0, rows=FAIR))


def test_on_the_day_of_a_flight_the_line_is_the_destinations_while_the_phone_is_at_home():
    st = phone_at(state(w=two_places()), FLY)
    assert tile(FLY, st) == {"line": "Dry today, high 55°", "ask": ""}  # no flight: home's, with no name
    day = {"todays_events": [flight("Flight to Zurich (LX 39)", 17, "Denver DEN")]}  # as a calendar writes a booking
    assert tile(FLY, st, briefing=day) == {"line": "Zurich: snow from 10 pm", "ask": ""}  # one line, on Zurich's clock
    src = F.sources()
    src.now, src.sky, src.briefing = FLY, st, {**src.briefing, **day}
    assert H.build(src)["forecast"] == {"line": "Zurich: snow from 10 pm", "ask": ""}  # as Home's payload carries it
    got = place(FLY, st, briefing=day)
    assert (got["label"], got["exact"], got["ask"], got.get("home")) == ("Zurich", True, False, None)
    assert line(FLY, state(w=two_places()), briefing=day) == "Zurich: snow from 10 pm"  # no phone's place at all: the same
    plain("Zurich: snow from 10 pm")
    unnamed = weather(FLY, 0, 4.0, rows=SNOW, place=ZURICH)  # an answer that names no zone: the clock he reads
    assert line(FLY, state(w=unnamed), briefing=day) == "Zurich: snow from 3 pm"
    # after landing the phone's own place takes over, as on any trip
    landed = phone_at(state(w=two_places()), FLY + 12 * 3600, pos=(47.4, 8.6), tz="Europe/Zurich")
    there = place(FLY + 12 * 3600, landed, briefing=day, device_zone="Europe/Zurich")
    assert (there["label"], there["lat"], there["lon"]) == ("near Zurich", 47.4, 8.6)
    # a flight tomorrow leaves today's line at home; a briefing a day old still knows the flight's own day
    later = {"tomorrows_events": [flight("Flight to Zurich (LX 39)", 9, "Denver DEN", day=1)]}
    assert line(FLY, st, briefing=later) == "Dry today, high 55°"
    next_day = FLY + 86400
    st = phone_at(state(w=two_places(next_day)), next_day)
    assert line(next_day, st, briefing=later) == "Zurich: snow from 10 pm"
    for skipped in ({"isCancelled": True}, {"responseStatus": {"response": "declined"}}):
        off = {"todays_events": [{**flight("Flight to Zurich (LX 39)", 17), **skipped}]}
        assert place(FLY, st, briefing=off)["home"]


@pytest.mark.parametrize("title, spot, name, at", [
    ("Flight to Zurich (LX 39)", "Denver DEN", "Zurich", "Europe/Zurich"),   # a calendar's own event from a booking
    ("Flight to Zurich", "", "Zurich", "Europe/Zurich"),                     # typed by hand
    ("Flight to Zurich - LX 39", "", "Zurich", "Europe/Zurich"),
    ("Flight to Z\u00fcrich (LX 39)", "", "Z\u00fcrich", "Europe/Zurich"),         # names compare without accents
    ("Flight to San Francisco (UA 234)", "", "San Francisco", "SFO"),        # a town a large airport serves
    ("Flight to Washington, DC (UA 5)", "", "Washington", "DCA"),
    ("Flight to Frankfurt (LH 447)", "", "Frankfurt", "FRA"),                # a city its airport's town does not name
    ("Flight to Milan (LH 1)", "", "Milan", "LIN"),
    ("Flight to Lyon (LH 1)", "", "Lyon", "LYS"),
    ("Flight to Venice (LH 1)", "", "Venice", "VCE"),
    ("Flight to Delhi (LH 1)", "", "Delhi", "DEL"),
    ("Flight to ZRH", "", "ZRH", "ZRH"),                                     # a code in place of the city
    ("UA 234 to Boston", "Denver International Airport", "Boston", "BOS"),   # the location is an airport
    ("LX 39 to Zurich", "Terminal 1 (DEN)", "Zurich", "Europe/Zurich"),      # the location holds an airport's code
    ("DEN \u2192 ZRH", "", "ZRH", "ZRH"),                                    # two codes and an arrow
    ("DEN -> ZRH", "", "ZRH", "ZRH"),
    ("UA 123 DEN-ZRH", "", "ZRH", "ZRH"),                                    # a dash beside the flight's number
    ("Flight DEN-ZRH", "", "ZRH", "ZRH"),                                    # or beside "Flight"
    ("DEN to ZRH", "Denver International Airport (DEN)", "ZRH", "ZRH"),      # "to" between them, at an airport
])
def test_each_form_of_a_flight_on_the_calendar_names_its_destination(title, spot, name, at):
    want = K.zones()[at][:2] if "/" in at else K.airports()[0][at]
    assert K.flight_to(flight(title, 17, spot)) == (*want, name)
    st = state()
    got = place(FLY, st, briefing={"todays_events": [flight(title, 17, spot)]})
    assert (got["label"], got["lat"], got["lon"], got["exact"]) == (name, *want, True)


@pytest.mark.parametrize("title, spot", [
    ("Book a flight to Zurich", ""),                            # a thing to do, not a flight
    ("Drive Sam to the airport", "Denver International Airport"),
    ("Seminar: the path to Zurich", "Room 4"),
    ("Flight to Smallville (ZZ 1)", ""),                        # a town no table here knows
    ("Flight to Portland (AS 12)", ""),                         # two cities far apart share the name: not guessed
    ("Flight to San Jose (UA 1)", ""),
    ("Flight to Barcelona (UA 1)", ""),
    ("FAQ - DEN", ""),                                          # one code is no flight
    ("MAR-JUL budget", ""),                                     # two months that are also two airports' codes
    ("MST to MDT", ""),
    ("Lunch", "Denver DEN"),                                    # at an airport, going nowhere
    ("Walk to Boston Common", "BUS station"),                   # a code's letters inside a location are no airport
    ("Welcome to Boston", "Room 4 (LAB)"),                      # three capitals that are no airport's code
])
def test_what_is_no_flight_or_cannot_be_placed_leaves_the_line_at_home(title, spot):
    assert K.flight_to(flight(title, 17, spot)) == (() if title.startswith("Flight") else None)  # a flight or none
    st = phone_at(state(w=two_places()), FLY)
    day = {"todays_events": [flight(title, 17, spot)]}
    assert place(FLY, st, briefing=day)["home"]
    assert tile(FLY, st, briefing=day) == {"line": "Dry today, high 55°", "ask": ""}


def test_a_day_trip_holds_its_place_until_the_flight_home_leaves_and_a_flight_home_is_no_destination():
    chicago = dict(zip(("lat", "lon"), K.zones()["America/Chicago"][:2]))
    w = weather(FLY, 61, 6.0, rows=[(61, 6)] * 15, place=chicago, beside=weather(FLY, 0, 12.0, rows=FAIR))
    day = {"todays_events": [flight("Flight to Chicago (UA 1)", 9), flight("Flight to Denver (UA 2)", 18)]}
    st = phone_at(state(w=w), FLY)
    assert line(FLY, st, briefing=day) == "Chicago: rain all day"  # the flight home has not left: the day's place
    evening = datetime(2026, 3, 24, 18, 30, tzinfo=DENVER).timestamp()
    assert place(evening, phone_at(state(), evening), briefing=day)["home"]  # it has left: no destination
    back = {"todays_events": [flight("Flight to Denver (UA 2)", 18)]}  # Denver is nearer home than the trip distance
    assert place(FLY, phone_at(state(), FLY), briefing=back)["home"]
    away = place(FLY, state(), {"kind": "travel", "until": "", "why": "time zone"}, briefing=back,
                 device_zone="Europe/Lisbon")
    assert away["label"] == "near Lisbon" and away["ask"]  # still away that morning: as on any day of the trip
    connection = {"todays_events": [flight("Flight to Chicago (UA 1)", 9), flight("ORD \u2192 ZRH", 15)]}
    assert place(FLY, st, briefing=connection)["label"] == "ZRH"  # the day's last flight
    connection["todays_events"].reverse()
    assert place(FLY, st, briefing=connection)["label"] == "ZRH"  # by its time, whatever the list's order
    for first, last in (("Flight to Chicago (UA 1)", "Flight to Smallville (ZZ 431)"),
                        ("Flight to Salt Lake City (DL 1)", "DL 2 to Smallville"),
                        ("Flight to San Francisco (UA 1)", "Flight to Portland (AS 2)")):
        hub = {"todays_events": [flight(first, 9), flight(last, 15, "Terminal 2 (ORD)")]}
        assert K.flight_to(flight(first, 9)) and K.flight_to(flight(last, 15, "Terminal 2 (ORD)")) == ()
        assert place(FLY, st, briefing=hub)["home"]  # the last flight cannot be placed: where he changes planes is no destination
        assert line(FLY, st, briefing=hub) == "Dry today, high 55°"
    ride = {"todays_events": [flight("Flight to Chicago (UA 1)", 9), flight("Car to the hotel", 15, "Midway Airport")]}
    assert place(FLY, st, briefing=ride)["label"] == "Chicago"  # an event at an airport that is no flight changes nothing


def test_a_trip_block_turns_the_line_to_its_place_on_the_day_it_starts_and_not_the_day_before():
    first = datetime.fromtimestamp(FLY, DENVER).date()
    block = {**F.all_day("Conference trip", first, 3), "location": {"displayName": "Boston"}}
    boston = dict(zip(("lat", "lon"), K.airports()[0]["BOS"]))
    w = weather(FLY, 61, 6.0, rows=[(61, 6)] * 15, place=boston, beside=weather(FLY, 0, 12.0, rows=FAIR))
    st = phone_at(state(w=w), FLY)
    day = {"todays_events": [block]}
    assert line(FLY, st, TRIP, briefing=day) == "Boston: rain all day"  # the phone at home does not keep the line home
    second = FLY + 86400
    assert place(second, phone_at(state(), second), TRIP, briefing=day)["home"]  # a later day, the phone at home: home
    assert place(second, state(), TRIP, briefing=day)["label"] == "Boston"  # with no place from the phone: the trip's
    hop = {"todays_events": [block, flight("Flight to Chicago (UA 1)", 9, day=1)]}
    assert place(second, state(), TRIP, briefing=hop)["label"] == "Chicago"  # a flight that day comes before the block
    ahead = {**F.all_day("Conference trip", first + timedelta(days=1), 3), "location": {"displayName": "Boston"}}
    tomorrow = {"tomorrows_events": [ahead]}
    assert tile(FLY, st, briefing=tomorrow) == {"line": "Dry today, high 55°", "ask": ""}  # the day before: home's
    st = phone_at(state(w=weather(second, 61, 6.0, rows=[(61, 6)] * 15, place=boston)), second)
    assert line(second, st, TRIP, briefing=tomorrow) == "Boston: rain all day"  # on the day, from a briefing a day old
    for title, spot in (("Workshop", "Hall 2, Boston, MA"), ("Team trip to Boston", ""), ("Away in Boston", ""),
                        ("Boston trip", ""), ("Travel: Boston", ""), ("Workshop at Boston", "Room 4")):
        named = {**F.all_day(title, first, 3), "location": {"displayName": spot}}
        assert line(FLY, phone_at(state(w=w), FLY), TRIP, briefing={"todays_events": [named]}) == "Boston: rain all day", title
    for title in ("Conference trip", "Away", "Easter trip", "Trip to Smallville"):  # no town, or a zone's city that is no town
        bare = {"todays_events": [F.all_day(title, first, 3)]}
        assert place(FLY, phone_at(state(), FLY), TRIP, briefing=bare)["home"], title
    near = {**block, "location": {"displayName": "Denver"}}
    assert place(FLY, phone_at(state(), FLY), TRIP, briefing={"todays_events": [near]})["home"]  # a block at home: no destination


def test_the_weather_of_home_and_of_the_destination_are_kept_apart(private):
    fake = Fake(answer={"now": {"t": 3.0, "code": 0, "wind": 4.0, "time": FLY}, "hours": []})
    kw = {"provider": fake, "background": False}
    assert K.refresh(HOME["lat"], HOME["lon"], now=FLY, wall=lambda: FLY, **kw)
    there = FLY + K.MIN_GAP_S
    assert K.refresh(ZURICH["lat"], ZURICH["lon"], now=there, wall=lambda: there, **kw)
    cache = json.loads((private / K.CACHE_FILE).read_text())
    home_key, zurich_key = K.place_key(HOME["lat"], HOME["lon"]), K.place_key(ZURICH["lat"], ZURICH["lon"])
    assert set(cache["places"]) == {home_key, zurich_key}  # the second answer did not take the first one's place
    assert cache["places"][home_key]["at"] == FLY and cache["places"][zurich_key]["at"] == there
    assert not K.refresh(HOME["lat"], HOME["lon"], now=there + K.MIN_GAP_S, **kw)  # home's is young: not asked again
    assert not K.refresh(ZURICH["lat"], ZURICH["lon"], now=there + K.REFRESH_S - 1, **kw)
    assert len(fake.asked) == 2
    st = phone_at({**state(), "weather": cache}, there)
    day = {"todays_events": [flight("Flight to Zurich (LX 39)", 17)]}
    assert line(there, st) == "Dry today, high 37°"  # each place reads its own answer
    assert line(there, st, briefing=day) == "Zurich: dry today, high 37°"
    for n in range(K.CACHE_PLACES):  # more places than are kept: the ones tried longest ago go
        later = there + K.REFRESH_S * (n + 1)
        assert K.refresh(10.0 + n, 20.0, now=later, wall=lambda: later, **kw)
    kept = json.loads((private / K.CACHE_FILE).read_text())["places"]
    assert len(kept) == K.CACHE_PLACES and home_key not in kept and zurich_key not in kept
    K._write_json(K.CACHE_FILE, {"key": home_key, "at": FLY, "tried": FLY, "now": {"t": 3.0, "code": 0}, "hours": []})
    assert K.kept(json.loads((private / K.CACHE_FILE).read_text())) == {}  # a file of the one-place shape holds none


def test_the_destination_is_asked_for_rounded_and_nothing_is_asked_for_a_place_nobody_could_name(monkeypatch, private):
    asked = []
    monkeypatch.setattr(K, "refresh", lambda lat, lon, **kw: asked.append(K.rounded(lat, lon)) or True)
    K.save({"place": {"name": "Pine Hollow", "lat": "40.0149", "lon": "-105.2705"}})
    K.note_place(PHONE, 40.0, -105.3, "America/Denver", now=FLY - 600)
    home, zurich = K.rounded(HOME["lat"], HOME["lon"]), K.rounded(ZURICH["lat"], ZURICH["lon"])
    unknown = {"todays_events": [flight("Flight to Smallville (ZZ 1)", 17)]}
    K.read(src_at(FLY, {}, device_zone="America/Denver", briefing=unknown))
    assert asked == [home]  # a destination no table knows: the line stays home's, and only home is asked for
    known = {"todays_events": [flight("Flight to Zurich (LX 39)", 17, "Denver DEN")]}
    K.read(src_at(FLY, {}, device_zone="America/Denver", briefing=known))
    assert asked == [home, zurich]  # the destination, to one decimal, and one place a read
    K.save({"weather": False})
    assert K.read(src_at(FLY, {}, device_zone="America/Denver", briefing=known))["sky"] == "off"
    assert asked == [home, zurich]  # weather off: nothing at all, flight or no flight
    assert K.tile(src_at(FLY, state("off", w=two_places()), briefing=known), {"kind": "normal"}) is None


def test_the_airports_table_is_the_large_airports_with_its_source_named():
    codes, towns = K.airports()
    assert len(codes) > 1000 and all(len(c) == 3 and c.isupper() for c in codes)
    assert all(-90 <= lat <= 90 and -180 <= lon <= 180 for lat, lon in codes.values())
    assert towns["san francisco"] == codes["SFO"] and towns["raleigh"] == towns["durham"] == codes["RDU"]
    assert "portland" not in towns and "santiago" not in towns  # a name two far cities share is never guessed
    head = K.AIRPORTS_FILE.read_text(encoding="utf-8").splitlines()[1]
    assert "OurAirports" in head and "public domain" in head
    readme = " ".join((REPO / "README.md").read_text(encoding="utf-8").split())
    assert "sky_airports.tsv" in readme and "OurAirports" in readme


# ── the line ─────────────────────────────────────────────────────────

MORNING = datetime(2026, 3, 24, 6, 50, tzinfo=DENVER).timestamp()   # just before sunrise
LATE = datetime(2024, 1, 15, 21, 30, tzinfo=DENVER).timestamp()


@pytest.mark.parametrize("now, code, t, rows, wind, want", [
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
    # what falls later and stops the same day, or the same night: both hours
    (NOON, 2, 12.0, [(2, 12), (61, 11), (63, 10), (3, 9)], 5, "Rain 3 to 5 pm"),
    (MORNING, 3, 1.0, [(3, 1)] * 4 + [(73, 0)] * 3 + [(3, 1)], 5, "Snow 11 am to 2 pm"),
    (NOON, 3, 1.0, [(3, 1)] * 2 + [(75, -2)] + [(3, -2)], 5, "Heavy snow 4 to 5 pm"),
    (LATE, 3, 1.0, [(3, 1), (73, 0), (73, 0), (73, 0), (3, 0)], 5, "Snow 11 pm to 2 am"),
    (NOON, 2, 12.0, [(2, 12)] * 7 + [(61, 9)] * 5 + [(3, 8)], 5, "Rain from 9 pm"),  # it stops after midnight: tomorrow's
])
def test_one_short_line_for_the_rest_of_the_day_or_the_night(now, code, t, rows, wind, want):
    got = tile(now, state(w=weather(now, code, t, rows=rows, wind=wind)))
    assert got == {"line": want, "ask": ""}  # at home: the line alone, no place before it
    assert len(want) <= 32  # the longest it gets is "Heavy snow 11:30 am to 12:30 pm": one line on a phone
    plain(want)


def test_the_line_names_the_place_only_when_the_forecast_is_not_for_home():
    rows = [(2, 12), (61, 11), (63, 10)]
    assert line(NOON, state(w=weather(NOON, 2, 12.0, rows=rows))) == "Rain from 3 pm"
    trip = {"lat": 38.72, "lon": -9.14, "tz": "Europe/Lisbon", "at": NOON - 3600}
    md = {"kind": "travel", "until": "", "why": "time zone"}
    away = line(NOON, state(w=weather(NOON, 2, 12.0, rows=rows, place=trip), trip=trip), md, device_zone="Europe/Lisbon")
    assert away == "Near Lisbon: rain from 9 pm"  # the place, then the line in lower case, on that place's clock
    plain(away)
    celsius = line(NOON, state(w=weather(NOON, 0, 12.0), temp="C"))
    assert celsius == "Dry today, high 12°"


# ── the payload ──────────────────────────────────────────────────────

def test_home_carries_the_line_and_nothing_of_a_picture_a_date_a_place_or_the_sun():
    src = F.sources()
    p = H.build(src)
    assert p["forecast"] is None  # no weather read (a test, a resident): no line
    assert "sky" not in p  # a copy of the app from before the line draws a picture from that key, and fails on a line
    assert "day" not in p  # no date for the app to draw ("Tuesday, March 24")
    src.now = NOON
    src.sky = state(w=weather(NOON, 63, 7.0, rows=[(63, 7), (3, 6)]))
    assert H.build(src)["forecast"] == {"line": "Rain until 3 pm", "ask": ""}  # no label, temp, say, scenery or layers
    src.sky = state(w=weather(NOON, 63, 7.0, age=K.STALE_S + 60))
    assert H.build(src)["forecast"] == {"line": "", "ask": ""}  # an old reading: no sunset time in its place
    src.sky = state("off", w=weather(NOON, 63, 7.0, rows=[(63, 7), (3, 6)]))
    assert H.build(src)["forecast"] is None
    for gone in ("moon", "band", "body", "scene", "sceneries", "scenery_for", "MOON_NAMES"):
        assert not hasattr(K, gone), gone


def test_the_home_event_does_not_go_out_as_the_minutes_pass():
    """The line changes Home's signature only when its words change,
    never because its reading got a minute older."""
    a, b = F.sources(), F.sources()
    w = weather(NOON, 2, 12.0, rows=[(2, 12), (3, 11)])
    a.now, b.now = NOON, NOON + 60
    a.sky, b.sky = state(w=w), state(w=w)
    pa, pb = H.build(a), H.build(b)
    assert pa["forecast"] == pb["forecast"] == {"line": "Dry today, high 54°", "ask": ""}
    assert H.signature(pa)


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
    note = "No forecast until you save your home place, or your phone says where it is."
    assert page.get() == {"weather": True, "temp": "F", "wind": "mph", "place": None, "follow": True, "following": "",
                          "note": note}  # one switch, the units, Follow where I am, the home place: no scenery
    plain(note)
    out = page.save({"weather": False, "temp": "C"})
    assert out["weather"] is False and out["temp"] == "C" and out["saved"] and fe.home.changes == 1
    assert page.save({"weather": True})["weather"] is True
    out = page.save({"place": {"name": " Pine\nHollow <b> ", "lat": "40.01494", "lon": -105.27049}})
    assert out["place"] == {"name": "Pine Hollow b", "lat": 40.015, "lon": -105.27} and out["note"] == ""
    raw = json.loads((private / K.STATE_FILE).read_text())
    assert raw == {"sky": "weather", "temp": "C", "place": {"name": "Pine Hollow b", "lat": 40.015, "lon": -105.27,
                                                            "tz": "America/Denver"}}
    assert stat.S_IMODE((private / K.STATE_FILE).stat().st_mode) == 0o600
    for bad in ({}, {"weather": "on"}, {"weather": 1}, {"sky": "sky"}, {"sky": "loud"}, {"temp": "K"}, {"wind": "knots"},
                {"place": {"lat": 91, "lon": 0}}, {"place": {"lat": "north", "lon": 3}}, {"colour": "red"}, "sky",
                {"scenery": "coast"}, {"still": True}):
        with pytest.raises(ValueError) as e:
            page.save(bad)
        plain(str(e.value))
    assert fe.home.changes == 3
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
    assert not {"home.sky.city_km", "home.sky.coast_km"} & set(P.SETTINGS)  # no setting for a scenery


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

def test_the_cli_sets_the_mode_the_place_and_the_units_and_shows_the_line(private, monkeypatch, capsys):
    monkeypatch.setattr(K.time, "time", lambda: NOON)
    assert K.main(["mode", "off"]) == 0 and K.load()["sky"] == "off"
    capsys.readouterr()
    assert K.main(["tile"]) == 0 and json.loads(capsys.readouterr().out) is None
    assert K.main(["mode", "weather"]) == 0
    assert K.main(["place", "--name", "Pine Hollow", "--lat", "40.0149", "--lon", "-105.2705"]) == 0
    assert K.main(["units", "--temp", "C", "--wind", "kmh"]) == 0
    capsys.readouterr()
    assert K.main(["show"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["sky"] == "weather" and shown["temp"] == "C" and shown["place"]["tz"] == "America/Denver"
    assert shown["weather"] is None and "scenery" not in shown and "still" not in shown
    K._write_json(K.CACHE_FILE, weather(NOON, 63, 7.0, rows=[(63, 7), (3, 6)]))
    assert K.main(["show"]) == 0
    assert json.loads(capsys.readouterr().out)["weather"] == [
        {"place": "40.0,-105.3", "read_at": NOON - 600, "tried_at": NOON - 600}]  # each place kept, by its key
    assert K.main(["tile"]) == 0
    assert json.loads(capsys.readouterr().out) == {"line": "Rain until 3 pm", "ask": ""}
    assert K.main(["place", "--lat", "100", "--lon", "1"]) == 1
    assert "Latitude runs" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        K.main(["place", "--lat", "40", "--lon", "1", "--tz", "Mars/Olympus"])
    for gone in (["mode", "sky"], ["scenery", "coast"], ["still", "on"]):
        with pytest.raises(SystemExit):
            K.main(gone)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
