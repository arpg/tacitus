#!/usr/bin/env python3
"""The sky where the owner is: the scene behind the top of Home (docs/webchat.md, The sky).

A pixel-art scenery behind the day and the greeting: the sky by the hour,
the sun or the moon (with its real phase) where it stands, the weather now,
and the land the owner chose (mountains, a city, a desert or a coast);
beside the day, the place, the temperature and one line for the rest of the
day or the night ("Rain from 3 pm", "Clear tonight, low 28°"). Home's
payload carries it ready to draw (`sky`, tile()): the hour's band, the
cover and what falls, the body and its place, the ids of webui/sky.svg's
layers in drawing order, the words and the place's label. The app only
stacks them. No model is asked anywhere here.

The settings, in the owner-private `sky.json` (Settings, Home, The sky, or
this CLI; only an owner process writes it):

  sky     "off"; "sky", the sun and the moon, worked out here with no
          network (the default); or "weather", with the forecast
  temp    "F" or "C", and wind "mph" or "kmh": by default from the country
          of the home time zone (tzdata's zone.tab), F and mph in the US
  scenery "match" (the default: the land that matches where he is, from a
          table shipped with Tacitus, scenery_for), or the one he picks
          (a file in webui/scenery/: "mountain", "city", "desert",
          "coast"), wherever he is
  still   true stops the scene's slow drift of clouds and snow
  place   the home place: {"name", "lat", "lon", "tz"}
  trip    the place "Where am I?" beside the day set on a trip: {"lat", "lon",
          "tz", "name", "at"}

Where he is (where()), never guessed from mail:
  away (Home's mode is travel or vacation): the trip's place while its
  time zone is the one he is in and it is younger than the
  `home.sky.trip_days` setting; else the place of today's trip block on the
  calendar when the event's location has coordinates, or a city tzdata
  names; else, in another time zone (the device's, or travel mode's), a
  representative point of that zone, labelled "near <its city>", with no
  weather and a "Where am I?" that sets the trip's place in one tap;
  at home: the home place, else the home zone's point ("near Denver").
  The zone he is in (here_zone) is the clock Home's words read
  (home_screen.here: the device's, else travel mode's while it is on, else
  home); every time the scene says is on it.

Sun and moon are computed here from the time and a latitude and longitude:
the NOAA solar formulas (sunrise and sunset at a zenith of 90.833 degrees)
and Meeus' phase-angle terms for the moon (Astronomical Algorithms, ch. 48).

The weather: a provider (PROVIDERS; Open-Meteo, open-meteo.com, by default:
free, no key, worldwide, WMO weather codes) is asked by an owner process
only (the bot, through read()), never by the resident, the browser or a
test, and only in "weather" mode for a place he set (home or trip, or a
calendar place). What leaves the machine, in one HTTPS GET to
api.open-meteo.com: the latitude and longitude rounded to one decimal
(about 11 km), the names of the fields asked for, and the machine's own
internet address. No name, no time zone, no unit. At most one request every
REFRESH_S, a failed one included (no retry storm), at least MIN_GAP_S
apart whatever the place, and only while a device reads Home or one looked
in the last LOOK_S. The answer is kept in the owner-private
`sky-weather.json`; it is shown while it is younger than STALE_S (with its
time once it is older than SHOW_AGE_S), and after that the scene shows the
sun and the moon alone. Each request is logged in the owner-private
outbound log (outbound_log.note_owner).

CLI (run as the owner; nothing here reaches the network):
    sky.py show                         the settings, the place and the weather kept
    sky.py mode off|sky|weather
    sky.py place --name NAME --lat LAT --lon LON [--tz ZONE]
    sky.py place --clear
    sky.py units [--temp F|C] [--wind mph|kmh]
    sky.py scenery match|<a scenery's id>
    sky.py still on|off
    sky.py tile                         the scene Home draws now, as JSON
"""
from __future__ import annotations

import argparse
import functools
import json
import logging
import math
import re
import struct
import sys
import threading
import time
import urllib.parse
import urllib.request
import zlib
import zoneinfo
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

try:
    import owner_trust as _ot
except ModuleNotFoundError:  # imported as preprocessor.sky
    from preprocessor import owner_trust as _ot

log = logging.getLogger("chat.web.sky")

MODES = ("off", "sky", "weather")
DEFAULT_MODE = "sky"
# The sceneries are the files in webui/scenery/ (scripts/sky_sprites.py): each one's land, its name
# its file's title, its layers its symbols back to front. The app loads a file only while it is the
# scenery shown, so a scenery added costs room on disk and nothing on Home.
SCENERY_DIR = Path(__file__).resolve().parents[1] / "botcore" / "botcore" / "chat" / "webui" / "scenery"
GENERIC = ("mountain", "city", "desert", "coast")  # listed first, in this order; any other file after them
DEFAULT_SCENERY = "mountain"  # the land when nothing else is known
# Match my place (scenery_for), from preprocessor/sky_places.bin (scripts/sky_places.py): a place within
# home.sky.city_km of the centre of a city of a million people is a city (the distance grows with the
# city, 0.7 to 1.6 times as far; the table holds the cities of at least 250,000 people); else within
# home.sky.coast_km of the sea a coast; else in a desert climate a desert; else mountains.
PLACES_FILE = Path(__file__).with_name("sky_places.bin")
CITY_KM = 25
COAST_KM = 15
LAND_STEP, DRY_STEP = 0.25, 0.5
# The sky's bands around sunrise and sunset, in minutes: dawn from DAWN_BEFORE
# before sunrise to DAWN_AFTER after it; golden light GOLDEN before sunset;
# dusk until DUSK after it. Night is the rest of the dark, day the rest of the light.
DAWN_BEFORE, DAWN_AFTER, GOLDEN, DUSK = 40, 50, 70, 45
# The sun and the moon move a step every BODY_STEP seconds, so Home's sky
# changes, and its event goes out, a few times an hour, not every minute.
BODY_STEP = 20 * 60
TEMPS = ("F", "C")
WINDS = ("mph", "kmh")
# Where Fahrenheit and miles per hour are the everyday units (by zone.tab's country).
FAHRENHEIT = frozenset({"US", "PR", "GU", "VI", "AS", "MP", "UM", "BS", "KY", "LR", "PW", "FM", "MH"})
MPH = frozenset({"US", "PR", "GU", "VI", "AS", "MP", "UM", "GB", "IM", "JE", "GG", "LR"})

STATE_FILE = "sky.json"
CACHE_FILE = "sky-weather.json"
ROUND = 1                   # decimals of a coordinate that leave the machine (0.1 degree, about 11 km)
REFRESH_S = 30 * 60         # one request per place at most this often, a failed one included
MIN_GAP_S = 60              # between any two requests, a new place included
STALE_S = 3 * 3600          # weather older than this is not shown
SHOW_AGE_S = 60 * 60        # weather older than this shows its time
LOOK_S = 2 * 3600           # the bot asks only while a device looked at Home this recently
TIMEOUT_S = 6
MAX_BYTES = 512 * 1024
TRIP_DAYS = 14              # home.sky.trip_days: how long a trip's place holds
# Follow where I am: a device that may report sends its place at most every FOLLOW_HOURS
# (home.sky.follow_hours), and at once when its time zone changed; a place farther than
# TRIP_KM (home.sky.trip_km) from home is a trip. SEEN_S: how often a device's time zone,
# unchanged, is written again (its newest sighting); DEVICES_MAX: the devices kept.
FOLLOW_HOURS = 6
TRIP_KM = 80
SEEN_S = 3600
DEVICES_MAX = 8
NAME_MAX = 40
LABEL_MAX = 18
# Beaufort force 6 ("strong breeze") and up: the line says it is windy.
WINDY_KMH = 39.0
NEAR_KM = 100.0             # a trip's place this close to a zone's city is "near" it

MOON_NAMES = ("new moon", "growing crescent moon", "growing half moon", "nearly full moon", "full moon",
              "moon just past full", "shrinking half moon", "shrinking crescent moon")

# WMO weather code (Open-Meteo's weather_code) -> (cover, what falls, the word).
# cover: clear, few (mostly clear), part (partly cloudy), over (overcast),
# fog, wet (a cloud with something falling), dark (heavy, a storm). The
# scene's layers come from these (scene()).
WMO = {
    0: ("clear", "", "Clear"), 1: ("few", "", "Mostly clear"), 2: ("part", "", "Partly cloudy"),
    3: ("over", "", "Cloudy"), 45: ("fog", "", "Fog"), 48: ("fog", "", "Fog"),
    51: ("wet", "drizzle", "Drizzle"), 53: ("wet", "drizzle", "Drizzle"), 55: ("wet", "drizzle", "Drizzle"),
    56: ("wet", "sleet", "Freezing drizzle"), 57: ("wet", "sleet", "Freezing drizzle"),
    61: ("wet", "rain", "Light rain"), 63: ("wet", "rain", "Rain"), 65: ("dark", "rain-heavy", "Heavy rain"),
    66: ("wet", "sleet", "Freezing rain"), 67: ("dark", "sleet", "Freezing rain"),
    71: ("wet", "snow", "Light snow"), 73: ("wet", "snow", "Snow"), 75: ("dark", "snow-heavy", "Heavy snow"),
    77: ("wet", "snow", "Snow"),
    80: ("wet", "rain", "Showers"), 81: ("wet", "rain", "Showers"), 82: ("dark", "rain-heavy", "Heavy showers"),
    85: ("wet", "snow", "Snow showers"), 86: ("dark", "snow-heavy", "Heavy snow showers"),
    95: ("dark", "storm", "Thunderstorm"), 96: ("dark", "storm", "Thunderstorm with hail"),
    99: ("dark", "storm", "Thunderstorm with hail"),
}
# What falls, as the line names it.
FALL_WORD = {"drizzle": "Drizzle", "rain": "Rain", "rain-heavy": "Heavy rain", "sleet": "Sleet",
             "snow": "Snow", "snow-heavy": "Heavy snow", "storm": "Storms"}
TONIGHT = {"clear": "Clear tonight", "few": "Clear tonight", "part": "Partly cloudy", "over": "Cloudy tonight",
           "fog": "Foggy tonight"}

ASK = "Where am I?"


# ── the clock and the zone table ─────────────────────────────────────

def clock(ts: float, zone: ZoneInfo) -> str:
    """"3 pm", "7:05 am": the time as people say it."""
    dt = datetime.fromtimestamp(ts, zone)
    mins = f":{dt.minute:02d}" if dt.minute else ""
    return f"{(dt.hour % 12) or 12}{mins} {'am' if dt.hour < 12 else 'pm'}"


_COORD = re.compile(r"^([+-])(\d{2})(\d{2})(\d{2})?([+-])(\d{3})(\d{2})(\d{2})?$")


def _coord(text: str) -> tuple[float, float] | None:
    m = _COORD.match(text)
    if not m:
        return None
    lat = int(m[2]) + int(m[3]) / 60 + int(m[4] or 0) / 3600
    lon = int(m[6]) + int(m[7]) / 60 + int(m[8] or 0) / 3600
    return (-lat if m[1] == "-" else lat, -lon if m[5] == "-" else lon)


def _tab_dirs() -> list[Path]:
    dirs = [Path(p) for p in zoneinfo.TZPATH]
    try:
        import importlib.resources
        dirs.append(Path(str(importlib.resources.files("tzdata") / "zoneinfo")))
    except Exception:
        pass
    return dirs


@functools.lru_cache(maxsize=1)
def zones() -> dict[str, tuple[float, float, str]]:
    """{zone: (lat, lon, country)}: each zone's principal place, from the
    table shipped with Tacitus (PLACES_FILE, tzdata's zone1970.tab and
    zone.tab), else from this machine's tzdata. Empty when neither has it."""
    shipped = (_places() or {}).get("zones")
    if shipped:
        return shipped
    out: dict[str, tuple[float, float, str]] = {}
    for base in _tab_dirs():
        for name in ("zone1970.tab", "zone.tab"):
            try:
                lines = (base / name).read_text(encoding="utf-8").splitlines()
            except (OSError, UnicodeDecodeError):
                continue
            for line in lines:
                if not line or line.startswith("#"):
                    continue
                parts = line.split("\t")
                if len(parts) < 3:
                    continue
                at = _coord(parts[1])
                if at:
                    out[parts[2]] = (at[0], at[1], parts[0].split(",")[0])
        if out:
            break
    return out


def city(zone: str) -> str:
    """"America/Denver" -> "Denver", "America/Port_of_Spain" -> "Port of Spain"."""
    return zone.rsplit("/", 1)[-1].replace("_", " ")


def _km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371.0 * 2 * math.asin(min(1.0, math.sqrt(a)))


def nearest(lat: float, lon: float) -> tuple[str, float]:
    """The zone whose principal place is nearest, and how far it is in km."""
    best, far = "", float("inf")
    for name, (zlat, zlon, _cc) in zones().items():
        d = _km(lat, lon, zlat, zlon)
        if d < far:
            best, far = name, d
    return best, far


def default_units(zone_name: str) -> dict:
    cc = (zones().get(zone_name) or (0, 0, ""))[2]
    return {"temp": "F" if cc in FAHRENHEIT else "C", "wind": "mph" if cc in MPH else "kmh"}


# ── the sun ──────────────────────────────────────────────────────────

def _jc(ts: float) -> float:
    """Julian centuries since J2000.0."""
    return (ts / 86400.0 + 2440587.5 - 2451545.0) / 36525.0


def _solar(ts: float) -> tuple[float, float]:
    """(the sun's declination in degrees, the equation of time in minutes)
    at `ts` (NOAA's solar calculator formulas)."""
    t = _jc(ts)
    l0 = (280.46646 + t * (36000.76983 + t * 0.0003032)) % 360
    m = 357.52911 + t * (35999.05029 - 0.0001537 * t)
    e = 0.016708634 - t * (0.000042037 + 0.0000001267 * t)
    mr = math.radians(m)
    c = (math.sin(mr) * (1.914602 - t * (0.004817 + 0.000014 * t)) + math.sin(2 * mr) * (0.019993 - 0.000101 * t)
         + math.sin(3 * mr) * 0.000289)
    omega = math.radians(125.04 - 1934.136 * t)
    lam = math.radians(l0 + c - 0.00569 - 0.00478 * math.sin(omega))
    eps0 = 23 + (26 + (21.448 - t * (46.815 + t * (0.00059 - t * 0.001813))) / 60) / 60
    eps = math.radians(eps0 + 0.00256 * math.cos(omega))
    decl = math.degrees(math.asin(math.sin(eps) * math.sin(lam)))
    y = math.tan(eps / 2) ** 2
    l0r = math.radians(l0)
    eq = 4 * math.degrees(y * math.sin(2 * l0r) - 2 * e * math.sin(mr) + 4 * e * y * math.sin(mr) * math.cos(2 * l0r)
                          - 0.5 * y * y * math.sin(4 * l0r) - 1.25 * e * e * math.sin(2 * mr))
    return decl, eq


def solar_noon(day: date, lon: float) -> float:
    """The time of the sun's highest point on `day` at longitude `lon`."""
    base = datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp()
    noon = base + (720 - 4 * lon) * 60
    for _ in range(2):
        noon = base + (720 - 4 * lon - _solar(noon)[1]) * 60
    return noon


def sun_times(day: date, lat: float, lon: float) -> tuple[float | None, float | None, str]:
    """(sunrise, sunset, polar) on the local solar `day`: polar is "day"
    when the sun never sets, "night" when it never rises (both times
    None), else ""."""
    noon = solar_noon(day, lon)
    out = []
    for sign in (-1, 1):
        at = noon
        for _ in range(3):
            decl = math.radians(_solar(at)[0])
            la = math.radians(lat)
            cos_h = (math.cos(math.radians(90.833)) / (math.cos(la) * math.cos(decl))
                     - math.tan(la) * math.tan(decl))
            if cos_h < -1:
                return None, None, "day"
            if cos_h > 1:
                return None, None, "night"
            ha = math.degrees(math.acos(cos_h))
            base = datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp()
            at = base + (720 - 4 * (lon - sign * ha) - _solar(at)[1]) * 60
        out.append(at)
    return out[0], out[1], ""


def sun_now(ts: float, lat: float, lon: float, zone: ZoneInfo) -> dict:
    """{"up": the sun is up, "next": the next sunset (up) or sunrise (down),
    None in a polar day or night, "polar": "day", "night" or ""}."""
    day = datetime.fromtimestamp(ts, zone).date()
    rise, set_, polar = sun_times(day, lat, lon)
    if polar:
        return {"up": polar == "day", "next": None, "polar": polar}
    if ts < rise:
        return {"up": False, "next": rise, "polar": ""}
    if ts < set_:
        return {"up": True, "next": set_, "polar": ""}
    rise2, _s, polar2 = sun_times(day + timedelta(days=1), lat, lon)
    return {"up": False, "next": rise2, "polar": "" if rise2 else polar2}


# ── the moon ─────────────────────────────────────────────────────────

def moon(ts: float) -> dict:
    """The moon's phase at `ts`: {"age": the elongation from the sun in
    degrees, 0 new, 90 first quarter, 180 full, 270 last quarter; "lit":
    the lit fraction of its disk, 0 to 1; "phase": one of 8, 0 new to 4
    full (MOON_NAMES)}. Meeus' phase angle, good to about a degree."""
    t = _jc(ts)
    d = 297.8501921 + t * (445267.1114034 + t * (-0.0018819 + t * (1 / 545868 - t / 113065000)))
    m = 357.5291092 + t * (35999.0502909 + t * (-0.0001536 + t / 24490000))
    mp = 134.9633964 + t * (477198.8675055 + t * (0.0087414 + t * (1 / 69699 - t / 14712000)))
    r = math.radians
    i = (180 - d - 6.289 * math.sin(r(mp)) + 2.100 * math.sin(r(m)) - 1.274 * math.sin(r(2 * d - mp))
         - 0.658 * math.sin(r(2 * d)) - 0.214 * math.sin(r(2 * mp)) - 0.110 * math.sin(r(d)))
    age = (180 - i) % 360
    lit = (1 - math.cos(math.radians(age))) / 2
    return {"age": age, "lit": lit, "phase": int(((age + 22.5) % 360) // 45)}


# ── the weather ──────────────────────────────────────────────────────

def rounded(lat: float, lon: float) -> tuple[float, float]:
    """The coordinates as they leave the machine: ROUND decimals."""
    return round(float(lat), ROUND), round(float(lon), ROUND)


def place_key(lat: float, lon: float) -> str:
    a, b = rounded(lat, lon)
    return f"{a:.{ROUND}f},{b:.{ROUND}f}"


def _num(v) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return None
    return float(v)


class OpenMeteo:
    """Open-Meteo's forecast API (open-meteo.com): free, no key, metric
    units and times in seconds since 1970, so neither a unit nor a time
    zone leaves the machine."""
    name = "open-meteo"
    url = "https://api.open-meteo.com/v1/forecast"
    fields = {"current": "temperature_2m,weather_code,wind_speed_10m",
              "hourly": "temperature_2m,weather_code", "forecast_days": "2", "timeformat": "unixtime"}

    def address(self, lat: float, lon: float) -> str:
        a, b = rounded(lat, lon)
        return f"{self.url}?{urllib.parse.urlencode({'latitude': a, 'longitude': b, **self.fields})}"

    def get(self, lat: float, lon: float) -> dict:
        url = self.address(lat, lon)
        req = urllib.request.Request(url, headers={"User-Agent": "Tacitus", "Accept": "application/json"})
        status = 0
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_S) as res:  # noqa: S310 (a fixed https host)
                status = res.status
                raw = res.read(MAX_BYTES + 1)
        finally:
            _outbound(url, status)
        if status != 200 or len(raw) > MAX_BYTES:
            raise ValueError(f"the weather service answered {status or 'nothing'}")
        return self.parse(json.loads(raw))

    @staticmethod
    def parse(data: Any) -> dict:
        """{"now": {"t", "code", "wind", "time"}, "hours": [[time, code,
        t], ...]}: metric, checked; ValueError on a shape it does not know."""
        if not isinstance(data, dict):
            raise ValueError("not a forecast")
        cur, hrs = data.get("current") or {}, data.get("hourly") or {}
        now = {"t": _num(cur.get("temperature_2m")), "code": cur.get("weather_code"),
               "wind": _num(cur.get("wind_speed_10m")), "time": _num(cur.get("time"))}
        if now["t"] is None or now["code"] not in WMO or now["time"] is None:
            raise ValueError("the forecast has no reading for now")
        hours = []
        for ts, code, t in zip(hrs.get("time") or [], hrs.get("weather_code") or [],
                               hrs.get("temperature_2m") or []):
            if _num(ts) is not None and code in WMO and _num(t) is not None:
                hours.append([float(ts), int(code), float(t)])
        return {"now": now, "hours": hours[:72]}


PROVIDERS: dict[str, Any] = {"open-meteo": OpenMeteo()}
PROVIDER = "open-meteo"


def _outbound(url: str, status: int) -> None:
    try:
        try:
            import outbound_log
        except ModuleNotFoundError:
            from preprocessor import outbound_log
        outbound_log.note_owner("fetch", "sky", url=url, method="GET", status=status)
    except Exception:
        pass


def _path(name: str) -> Path:
    return _ot.private_dir() / name


def _read_json(name: str) -> dict:
    try:
        data = json.loads(_ot.read_owner_file(_path(name)))
    except (OSError, ValueError, _ot.OwnerTrustError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_json(name: str, data: dict) -> None:
    _ot.write_owner_file(_path(name), json.dumps(data, sort_keys=True) + "\n", mode=0o600)


def due(cache: dict, key: str, now: float) -> bool:
    """Whether the weather for `key` may be asked for now: no request in
    the last MIN_GAP_S, none for this place in the last REFRESH_S (a
    failed one counts), and no answer for it younger than REFRESH_S."""
    tried = _num(cache.get("tried")) or 0
    if now - tried < MIN_GAP_S:
        return False
    if cache.get("tried_key") == key and now - tried < REFRESH_S:
        return False
    return not (cache.get("key") == key and now - (_num(cache.get("at")) or 0) < REFRESH_S)


_LOCK = threading.Lock()
_BUSY: set = set()


def refresh(lat: float, lon: float, *, now: float, on_new: Callable[[], None] | None = None,
            provider: Any = None, wall: Callable[[], float] = time.time, background: bool = True) -> bool:
    """Ask the provider for the weather at (lat, lon), rounded, when it is
    due (due()), from an owner process only, one request at a time. The
    attempt is written before the request, so a failure or a restart never
    asks again inside REFRESH_S. `on_new` runs when a new answer is kept.
    True when a request started."""
    if not _ot.is_owner_process():
        return False
    key = place_key(lat, lon)
    with _LOCK:
        if _BUSY:
            return False
        cache = _read_json(CACHE_FILE)
        if not due(cache, key, now):
            return False
        try:
            _write_json(CACHE_FILE, {**cache, "tried": now, "tried_key": key})
        except (OSError, _ot.OwnerTrustError) as e:
            log.warning("sky: the weather was not asked for: %s is not writable: %s", CACHE_FILE, e)
            return False
        _BUSY.add(key)

    def run() -> None:
        try:
            got = (provider or PROVIDERS[PROVIDER]).get(*rounded(lat, lon))
            _write_json(CACHE_FILE, {"key": key, "at": wall(), "tried": now, "tried_key": key, **got})
            if on_new is not None:
                on_new()
        except Exception as e:
            log.warning("sky: no weather this time (the next try is in %d minutes): %s",
                        REFRESH_S // 60, str(e)[:200])
        finally:
            with _LOCK:
                _BUSY.discard(key)
    if background:
        threading.Thread(target=run, name="webchat-home-sky", daemon=True).start()
    else:
        run()
    return True


# ── the settings ─────────────────────────────────────────────────────

def _plain_name(value: Any) -> str:
    text = " ".join(re.sub(r"[\x00-\x1f\x7f<>]", " ", str(value or "")).split())
    return text[:NAME_MAX]


def _lat_lon(lat: Any, lon: Any) -> tuple[float, float]:
    try:
        a, b = float(str(lat).strip()), float(str(lon).strip())
    except (TypeError, ValueError):
        raise ValueError("Latitude and longitude are numbers, like 40.01 and -105.27.") from None
    if not (math.isfinite(a) and math.isfinite(b) and -90 <= a <= 90 and -180 <= b <= 180):
        raise ValueError("Latitude runs from -90 to 90 and longitude from -180 to 180.")
    return round(a, 3), round(b, 3)


def _zone(name: Any) -> str:
    if not isinstance(name, str) or not name.strip() or len(name) > 64:
        return ""
    try:
        ZoneInfo(name.strip())
    except Exception:
        return ""
    return name.strip()


def _home_zone() -> str:
    try:
        try:
            import user_tz
        except ModuleNotFoundError:
            from preprocessor import user_tz
        return user_tz.zone().key
    except Exception:
        return "UTC"


def settings(raw: dict | None, home_zone: str = "") -> dict:
    """The settings in force: `raw` (sky.json) checked, with the defaults."""
    raw = raw if isinstance(raw, dict) else {}
    units = default_units(home_zone or _home_zone())
    out = {"sky": raw.get("sky") if raw.get("sky") in MODES else DEFAULT_MODE,
           "temp": raw.get("temp") if raw.get("temp") in TEMPS else units["temp"],
           "wind": raw.get("wind") if raw.get("wind") in WINDS else units["wind"],
           "scenery": raw.get("scenery") if raw.get("scenery") in choices() else "match",
           "still": raw.get("still") is True,
           "follow": raw.get("follow") is not False,
           "devices": _devices(raw.get("devices")),
           "place": None, "trip": None}
    for key in ("place", "trip"):
        p = raw.get(key)
        if isinstance(p, dict):
            try:
                lat, lon = _lat_lon(p.get("lat"), p.get("lon"))
            except ValueError:
                continue
            out[key] = {"name": _plain_name(p.get("name")), "lat": lat, "lon": lon, "tz": _zone(p.get("tz")),
                        **({"at": _num(p.get("at")) or 0} if key == "trip" else {})}
    return out


_DEV_RE = re.compile(r"[A-Za-z0-9_-]{8,40}")


def _devices(raw: Any) -> dict:
    """The devices' reports kept in sky.json, checked: {key: {"tz",
    "seen" (when that zone was last seen), "pos" ([lat, lon] to 0.1 degree,
    or absent), "pos_at", "pos_tz"}}."""
    out = {}
    for key, d in (raw.items() if isinstance(raw, dict) else ()):
        if not isinstance(key, str) or not _DEV_RE.fullmatch(key) or not isinstance(d, dict):
            continue
        rec = {"tz": _zone(d.get("tz")), "seen": _num(d.get("seen")) or 0}
        pos = d.get("pos")
        if isinstance(pos, list) and len(pos) == 2:
            try:
                rec.update(pos=list(rounded(*_lat_lon(*pos))), pos_at=_num(d.get("pos_at")) or 0, pos_tz=_zone(d.get("pos_tz")))
            except ValueError:
                pass
        out[key] = rec
    return out


def load() -> dict:
    return settings(_read_json(STATE_FILE))


def _save(change: Callable[[dict], None]) -> dict:
    """Read sky.json, let `change` edit it, write it back (owner processes
    only, under its lock); the settings now in force."""
    if not _ot.is_owner_process():
        raise ValueError("Tacitus could not save: only the part of Tacitus that runs as you may change this.")
    out: dict = {}

    def edit(text: str) -> str:
        try:
            data = json.loads(text) if text.strip() else {}
        except ValueError:
            data = {}
        data = data if isinstance(data, dict) else {}
        change(data)
        out.update(settings(data))
        return json.dumps(data, sort_keys=True, indent=2) + "\n"
    try:
        _ot.update_owner_file(_path(STATE_FILE), edit)
    except (OSError, _ot.OwnerTrustError) as e:
        log.warning("sky: %s was not written: %s", STATE_FILE, e)
        raise ValueError("Tacitus could not write its settings file.") from None
    return out


def save(body: Any) -> dict:
    """Settings, Home, The sky: `sky`, `temp`, `wind`, `scenery`, `still`
    (true or false), and `place` ({name, lat, lon} and a `tz`, else the
    home time zone; null clears it). ValueError in plain words."""
    if not isinstance(body, dict) or not body:
        raise ValueError("Choose a setting to change.")
    changes: dict = {}
    for k, v in body.items():
        if k == "sky" and v in MODES:
            changes[k] = v
        elif k == "temp" and v in TEMPS:
            changes[k] = v
        elif k == "wind" and v in WINDS:
            changes[k] = v
        elif k == "scenery" and v in choices():
            changes[k] = v
        elif k == "still" and isinstance(v, bool):
            changes[k] = v
        elif k == "follow" and isinstance(v, bool):
            changes[k] = v
        elif k == "place" and v is None:
            changes[k] = None
        elif k == "place" and isinstance(v, dict):
            lat, lon = _lat_lon(v.get("lat"), v.get("lon"))
            changes[k] = {"name": _plain_name(v.get("name")), "lat": lat, "lon": lon,
                          "tz": _zone(v.get("tz")) or _home_zone()}
        elif k in ("sky", "temp", "wind", "scenery", "still", "follow"):
            raise ValueError({"sky": "The sky is Off, Sun and moon, or Weather too.",
                              "temp": "Temperature is in °F or °C.", "wind": "Wind is in mph or km/h.",
                              "scenery": "Choose Match my place or one of the sceneries listed.",
                              "still": "Still scenery is on or off.",
                              "follow": "Follow where I am is on or off."}[k])
        else:
            raise ValueError(f"The sky has no setting named {str(k)[:40]!r}.")

    def change(data: dict) -> None:
        for k, v in changes.items():
            if v is None:
                data.pop(k, None)
            else:
                data[k] = v
        if changes.get("follow") is False:  # off: nothing reported is kept, and no trip's place
            data.pop("devices", None)
            data.pop("trip", None)
    return _save(change)


def set_trip(lat: Any, lon: Any, tz: Any = "", *, now: float) -> dict:
    """The place "Where am I?" sends from a device on a trip: kept until
    Home says he is back (where())."""
    a, b = _lat_lon(lat, lon)
    zone = _zone(tz) or nearest(a, b)[0] or _home_zone()

    def change(data: dict) -> None:
        data["trip"] = {"lat": a, "lon": b, "tz": zone, "at": now}
    _save(change)
    return {"ok": True, "said": "Tacitus uses this place until you are back."}


# ── Follow where I am: the devices' reports ─────────────────────────

def _note(dev: str, now: float, change: Callable[[dict], None]) -> None:
    """Edit one device's record in sky.json, keeping the DEVICES_MAX newest."""
    def edit(data: dict) -> None:
        devs = data.get("devices") if isinstance(data.get("devices"), dict) else {}
        rec = devs.get(dev) if isinstance(devs.get(dev), dict) else {}
        change(rec)
        devs[dev] = rec
        keep = sorted(devs, key=lambda k: max(_num((devs[k] or {}).get("seen")) or 0,
                                              _num((devs[k] or {}).get("pos_at")) or 0), reverse=True)
        data["devices"] = {k: devs[k] for k in keep[:DEVICES_MAX]}
    _save(edit)


def note_zone(st: dict, dev: str, tz: str, now: float) -> bool:
    """A Home read from a device whose place may be followed: its time
    zone, kept when it changed or was last kept SEEN_S ago (its newest
    sighting). True when the zone changed (the place may have)."""
    zone = _zone(tz)
    if not st.get("follow", True) or not _DEV_RE.fullmatch(dev or "") or not zone:
        return False
    rec = (st.get("devices") or {}).get(dev) or {}
    if rec.get("tz") == zone and now - (rec.get("seen") or 0) < SEEN_S:
        return False

    def change(r: dict) -> None:
        r.update(tz=zone, seen=now)
    _note(dev, now, change)
    return rec.get("tz") != zone


def note_place(dev: str, lat: Any, lon: Any, tz: Any, *, now: float) -> dict:
    """POST /api/home/here from Home on its own (Follow where I am): the
    device's place, which it rounded to 0.1 degree, rounded so again here,
    with its time zone. ValueError in plain words."""
    if not load()["follow"]:
        raise ValueError("Follow where I am is off.")
    if not _DEV_RE.fullmatch(dev or ""):
        raise ValueError("This device has no name Tacitus keeps.")
    a, b = rounded(*_lat_lon(lat, lon))
    zone = _zone(tz) or nearest(a, b)[0] or _home_zone()

    def change(r: dict) -> None:
        r.update(pos=[a, b], pos_at=now, pos_tz=zone, tz=zone, seen=now)
    _note(dev, now, change)
    return {"ok": True}


def device_state() -> dict:
    """The settings with the devices' reports and the follow settings in
    force, for a read of Home (an owner process)."""
    st = load()
    st["follow_hours"] = _setting("home.sky.follow_hours", FOLLOW_HOURS)
    st["trip_km"] = _setting("home.sky.trip_km", TRIP_KM)
    return st


def wants_place(st: dict, dev: str, tz: str, now: float) -> bool:
    """Whether Home asks this device for its place now: following is on,
    and its last place is FOLLOW_HOURS old, or its time zone changed since."""
    if not st.get("follow", True) or not _DEV_RE.fullmatch(dev or ""):
        return False
    rec = (st.get("devices") or {}).get(dev) or {}
    hours = st.get("follow_hours", FOLLOW_HOURS)
    return not rec.get("pos") or now - (rec.get("pos_at") or 0) >= hours * 3600 or \
        bool(_zone(tz) and _zone(tz) != rec.get("pos_tz"))


def followed(st: dict, now: float) -> dict | None:
    """Where the devices say he is: the newest place that still holds
    ({"lat", "lon", "tz", "at", "rough": False}); else the newest time
    zone seen ({"tz", "at", "rough": True}); None with nothing reported or
    following off. A place holds for FOLLOW_HOURS, and after that for the
    trip days while no device was seen in another time zone since: a
    phone left in a pocket did not move him to the zone's city. A zone
    alone never outweighs a place."""
    if not st.get("follow", True):
        return None
    devs = list((st.get("devices") or {}).values())
    hours = st.get("follow_hours", FOLLOW_HOURS) * 3600
    days = st.get("trip_days", TRIP_DAYS) * 86400

    def holds(d: dict) -> bool:
        age = now - (d.get("pos_at") or 0)
        stayed = d.get("pos_tz") and not any(o.get("tz") and o["tz"] != d["pos_tz"] and (o.get("seen") or 0) >= d["pos_at"]
                                             for o in devs)
        return bool(d.get("pos")) and (0 <= age <= hours or (stayed and 0 <= age <= days))

    placed = [d for d in devs if holds(d)]
    if placed:
        d = max(placed, key=lambda d: d["pos_at"])
        return {"lat": d["pos"][0], "lon": d["pos"][1], "tz": d.get("pos_tz") or "", "at": d["pos_at"], "rough": False}
    seen = [d for d in devs if d.get("tz")]
    if seen:
        d = max(seen, key=lambda d: d.get("seen") or 0)
        return {"tz": d["tz"], "at": d.get("seen") or 0, "rough": True}
    return None


def _home_point(st: dict, home: str) -> tuple[float, float] | None:
    place = st.get("place")
    if place:
        return place["lat"], place["lon"]
    z = zones().get(home)
    return (z[0], z[1]) if z else None


def _home_screen():
    """home_screen as this process loaded it (by either name), so its mode
    and its words are the ones Home uses."""
    for name in ("home_screen", "preprocessor.home_screen"):
        if name in sys.modules:
            return sys.modules[name]
    try:
        import home_screen
    except ModuleNotFoundError:
        from preprocessor import home_screen
    return home_screen


def _setting(key: str, default):
    try:
        try:
            import preferences
        except ModuleNotFoundError:
            from preprocessor import preferences
        return preferences.setting(key, default).value
    except Exception:
        return default


# ── where he is ──────────────────────────────────────────────────────

def _offset(zone: str, now: float) -> float | None:
    try:
        return datetime.fromtimestamp(now, ZoneInfo(zone)).utcoffset().total_seconds()
    except Exception:
        return None


def here_zone(src, home: str) -> str:
    """The zone the owner is in: the clock Home's words read
    (home_screen.here: the device's, else travel mode's while it is on,
    else home). The scene's times are on it, so the sky and Home's words
    agree."""
    try:
        return _home_screen().here(src).key
    except Exception:
        return home


def away_zone(src, home: str) -> str:
    """The zone he is in when it is not home's, else ""."""
    zone = here_zone(src, home)
    return zone if zone != home else ""


def _label(text: str) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= LABEL_MAX else text[:LABEL_MAX - 1].rstrip() + "…"


def _zone_place(zone: str, ask: bool) -> dict | None:
    z = zones().get(zone)
    if not z:
        return None
    return {"lat": z[0], "lon": z[1], "tz": zone, "label": _label(f"near {city(zone)}"), "exact": False,
            "ask": ask}


def _travel_block(e: dict) -> bool:
    words = str(e.get("subject") or "").lower()
    return any(re.search(rf"\b{re.escape(w)}\b", words) for w in _home_screen().TRAVEL_WORDS)


def calendar_place(src) -> dict | None:
    """The place of today's trip block on the calendar (an all-day event
    whose title says travel, as Home's mode reads it): its location's
    coordinates, or its city when tzdata names a zone after it. None
    otherwise; nothing is looked up anywhere."""
    today = datetime.fromtimestamp(src.now, src.zone).date().isoformat()
    for e in (src.briefing or {}).get("todays_events") or []:
        if not isinstance(e, dict) or not e.get("isAllDay") or e.get("isCancelled") or not _travel_block(e):
            continue
        first = str((e.get("start") or {}).get("dateTime") or "")[:10]
        end = str((e.get("end") or {}).get("dateTime") or "")[:10]
        if not (first <= today < (end or first + "~")):
            continue
        loc = e.get("location") if isinstance(e.get("location"), dict) else {}
        addr = loc.get("address") if isinstance(loc.get("address"), dict) else {}
        town = _plain_name(addr.get("city"))
        co = loc.get("coordinates") if isinstance(loc.get("coordinates"), dict) else {}
        lat, lon = _num(co.get("latitude")), _num(co.get("longitude"))
        if lat is not None and lon is not None and (lat or lon) and -90 <= lat <= 90 and -180 <= lon <= 180:
            name = town or _plain_name(loc.get("displayName")).split(",")[0]
            return {"lat": lat, "lon": lon, "tz": here_zone(src, src.zone.key), "label": _label(name or "Your trip"),
                    "exact": True, "ask": False}
        if town:
            hit = next((z for z in zones() if city(z).lower() == town.lower()), "")
            if hit:
                z = zones()[hit]
                return {"lat": z[0], "lon": z[1], "tz": here_zone(src, src.zone.key), "label": _label(town),
                        "exact": True, "ask": False}
    return None


def where(src, md: dict | None, st: dict) -> dict | None:
    """Where the scene is for: {"lat", "lon", "tz", "label", "exact" (a
    place he, his phone or his calendar gave), "ask" (offer "Where am
    I?"), "rough" (from a time zone alone)}, or None when no place can be
    named. In this order: the place "Where am I?" set on this trip (away,
    in the zone he is in, younger than the trip days), until a place his
    phone sends after it says he is home; the phone's place (followed())
    when it is farther than TRIP_KM from home; home, when it is nearer (with
    no home place set, the phone's own place, named by the zone's city);
    away, today's trip block on the calendar or the zone's city; a time
    zone alone that is not home's, roughly at its city; else home."""
    home = src.zone.key
    kind = (md or {}).get("kind") or "normal"
    here = away_zone(src, home)
    trip = st.get("trip")
    days = st.get("trip_days", TRIP_DAYS)
    manual = trip if (kind != "normal" and trip and trip.get("tz") == (here or home)
                      and 0 <= src.now - (trip.get("at") or 0) <= days * 86400) else None
    fol = followed(st, src.now)
    at_home = False
    if fol and not fol["rough"]:
        point = _home_point(st, home)
        if point is not None and _km(fol["lat"], fol["lon"], *point) <= st.get("trip_km", TRIP_KM):
            at_home = True
            if manual and fol["at"] >= (manual.get("at") or 0):
                manual = None  # home again: the place "Where am I?" set is done
        elif not manual:
            zone, km = nearest(fol["lat"], fol["lon"])
            return {"lat": fol["lat"], "lon": fol["lon"], "tz": fol["tz"] or zone or home,
                    "label": _label(f"near {city(zone)}" if zone and km <= NEAR_KM else "Here"),
                    "exact": True, "ask": False}
    if manual:
        zone, far = nearest(manual["lat"], manual["lon"])
        name = f"near {city(zone)}" if zone and far <= NEAR_KM else "Here"
        return {"lat": manual["lat"], "lon": manual["lon"], "tz": manual["tz"], "label": _label(name),
                "exact": True, "ask": False}
    if kind != "normal" and not at_home:
        cal = calendar_place(src)
        if cal:
            return cal
        if here or kind == "travel":
            return _zone_place(here or home, ask=True)
    if fol and fol["rough"] and fol["tz"] != home and not at_home:
        got = _zone_place(fol["tz"], ask=False)
        if got:
            return {**got, "rough": True}
    place = st.get("place")
    if place:
        return {"lat": place["lat"], "lon": place["lon"], "tz": here_zone(src, home),
                "label": _label(place["name"] or "Home"), "exact": True, "ask": False}
    got = _zone_place(home, ask=False)
    if got and at_home:  # no home place set: his phone's own place stands, not the zone's city it is near
        got = {**got, "lat": fol["lat"], "lon": fol["lon"], "exact": True}
    return {**got, "tz": here_zone(src, home)} if got else None


# ── the sceneries present ────────────────────────────────────────────

@functools.lru_cache(maxsize=1)
def sceneries() -> dict[str, dict]:
    """{id: {"name", "roles", "look" (the palette family sky.css colours it
    with), "group" (its Settings group, "" for none), "snow" (False where it
    practically never snows), and for a named place "at" and "km"}} for each
    scenery file present: GENERIC first, then the rest by name. A file
    without a title or a layer is no scenery."""
    found = {}
    for f in sorted(SCENERY_DIR.glob("*.svg")):
        if not re.fullmatch(r"[a-z0-9-]{1,40}", f.stem):
            continue
        try:
            text = f.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        name = re.search(r"<title>([^<]{1,40})</title>", text)
        roles = re.findall(r'<symbol id="([a-z][a-z-]{0,20})"', text)
        if not (name and roles):
            continue
        root = text[:text.find(">") + 1]
        attr = dict(re.findall(r'data-([a-z]+)="([^"]{0,60})"', root))
        rec = {"name": name.group(1), "roles": tuple(roles), "look": attr.get("look") or f.stem,
               "group": attr.get("group", ""), "snow": attr.get("snow") != "no"}
        try:  # a named place: where Match my place matches it, and how far
            lat, lon = (float(v) for v in attr["at"].split(","))
            rec.update(at=(lat, lon), km=float(attr["km"]))
        except (KeyError, ValueError):
            pass
        found[f.stem] = rec
    return {k: found[k] for k in sorted(found, key=lambda k: (GENERIC.index(k) if k in GENERIC else len(GENERIC),
                                                           found[k]["name"]))}


def choices() -> tuple[str, ...]:
    """The Scenery setting's values: "match" (the default: the land that
    matches where he is, scenery_for) and each scenery present."""
    return ("match",) + tuple(sceneries())


# ── the scenery that matches a place ─────────────────────────────────

@functools.lru_cache(maxsize=1)
def _places() -> dict | None:
    """The table Match my place reads (scripts/sky_places.py), or None."""
    try:
        data = PLACES_FILE.read_bytes()
        if data[:5] != b"SKYP\x01":
            return None
        blocks, i = [], 5
        while i < len(data):
            n = int.from_bytes(data[i:i + 4], "little")
            blocks.append(zlib.decompress(data[i + 4:i + 4 + n]))
            i += 4 + n
        raw = blocks[0]
        count = int.from_bytes(raw[:2], "little")
        cities = [(lat / 100, lon / 100, pop) for lat, lon, pop in struct.iter_unpack("<hhH", raw[2:2 + 6 * count])]
        zone_rows = [r.split("\t") for r in blocks[3].decode("utf-8").splitlines()] if len(blocks) > 3 else []
        return {"cities": cities, "land": blocks[1], "dry": blocks[2],
                "zones": {z: (float(a), float(b), cc) for z, a, b, cc in zone_rows}}
    except (OSError, ValueError, IndexError, zlib.error, struct.error) as e:
        log.warning("sky: the places table was not read: %s", e)
        return None


def _on_land(t: dict, lat: float, lon: float) -> bool:
    cols = int(360 / LAND_STEP)
    r = min(int(180 / LAND_STEP) - 1, max(0, int((90 - lat) / LAND_STEP)))
    i = r * cols + int(((lon + 180) % 360) / LAND_STEP) % cols
    return bool(t["land"][i >> 3] & (0x80 >> (i & 7)))


def _dry(t: dict, lat: float, lon: float) -> int:
    cols = int(360 / DRY_STEP)
    r = min(int(180 / DRY_STEP) - 1, max(0, int((90 - lat) / DRY_STEP)))
    return t["dry"][r * cols + int(((lon + 180) % 360) / DRY_STEP) % cols]


def _ahead(lat: float, lon: float, km: float, bearing: float) -> tuple[float, float]:
    """The point `km` away on `bearing` (degrees), near enough on a sphere."""
    d, b, la, lo = km / 6371.0, math.radians(bearing), math.radians(lat), math.radians(lon)
    la2 = math.asin(math.sin(la) * math.cos(d) + math.cos(la) * math.sin(d) * math.cos(b))
    lo2 = lo + math.atan2(math.sin(b) * math.sin(d) * math.cos(la), math.cos(d) - math.sin(la) * math.sin(la2))
    return math.degrees(la2), (math.degrees(lo2) + 180) % 360 - 180


@functools.lru_cache(maxsize=256)
def _match(lat: float, lon: float, city_km: int, coast_km: int) -> str:
    near = sorted((d, k) for k, v in sceneries().items() if "at" in v for d in [_km(lat, lon, *v["at"])] if d <= v["km"])
    if near:
        return near[0][1]  # a named city: its own scenery, the nearest when two reach
    t = _places()
    if t is None:
        return DEFAULT_SCENERY
    for clat, clon, pop in t["cities"]:
        if abs(clat - lat) < 1.0:
            reach = city_km * min(1.6, max(0.7, (pop / 1000) ** 0.25))
            if _km(lat, lon, clat, clon) <= reach:
                return "city"
    if not _on_land(t, lat, lon) or any(not _on_land(t, *_ahead(lat, lon, k, b))
                                        for k in (coast_km / 2, coast_km) for b in range(0, 360, 30)):
        return "coast"
    return "desert" if _dry(t, lat, lon) == 1 else "mountain"


def scenery_for(lat: float, lon: float) -> str:
    """The scenery that matches a place: a named city's id when the place is
    within its file's `data-km` of its `data-at`, else "city", "coast",
    "desert" or "mountain" (the rule above PLACES_FILE), from the table
    shipped with Tacitus; nothing leaves the machine. The place is taken rounded as the
    weather takes it (rounded()), so this never needs it more precisely."""
    lat, lon = rounded(max(-90.0, min(90.0, float(lat))), (float(lon) + 180) % 360 - 180)
    return _match(lat, lon, int(_setting("home.sky.city_km", CITY_KM)), int(_setting("home.sky.coast_km", COAST_KM)))


# ── the scene ────────────────────────────────────────────────────────

def _temp(c: float, unit: str) -> int:
    return round(c * 9 / 5 + 32) if unit == "F" else round(c)


def band(now: float, lat: float, lon: float, zone: ZoneInfo) -> str:
    """The sky's hour: "dawn", "day", "golden", "dusk" or "night", from
    today's sunrise and sunset there (DAWN_BEFORE and the rest)."""
    rise, set_, polar = sun_times(datetime.fromtimestamp(now, zone).date(), lat, lon)
    if polar:
        return "day" if polar == "day" else "night"
    m = 60
    if rise - DAWN_BEFORE * m <= now < rise + DAWN_AFTER * m:
        return "dawn"
    if rise + DAWN_AFTER * m <= now < set_ - GOLDEN * m:
        return "day"
    if set_ - GOLDEN * m <= now < set_:
        return "golden"
    if set_ <= now < set_ + DUSK * m:
        return "dusk"
    return "night"


def _turn(deg: float) -> float:
    return (deg + 180) % 360 - 180


def body(now: float, lat: float, lon: float, zone: ZoneInfo, mo: dict, shape: int) -> tuple[str, float, float]:
    """The body to draw and where: (sprite id, x, h). x runs 0 to 1 from
    where it rises (left) to where it sets (right), h is its height, 0 on
    the horizon to 1 at its highest. The sun between sunrise and sunset;
    else the moon while it is up, from its hour angle: the sun's less the
    moon's elongation, up within a quarter turn of the meridian. ("", 0, 0)
    when neither is up."""
    day = datetime.fromtimestamp(now, zone).date()
    rise, set_, polar = sun_times(day, lat, lon)
    if polar == "day" or (rise is not None and rise <= now < set_):
        f = ((now - solar_noon(day, lon)) / 86400 + .5) % 1 if polar else (now - rise) / (set_ - rise)
        return "sun", round(f, 3), round(math.sin(math.pi * f), 3)
    ha = _turn(_turn((now - solar_noon(day, lon)) / 86400 * 360) - mo["age"])
    if abs(ha) >= 90:
        return "", 0.0, 0.0
    f = (ha + 90) / 180
    return f"moon-{shape}", round(f, 3), round(math.sin(math.pi * f), 3)


def scene(scenery: str, hour: str, cover: str, fall: str, sprite: str, morning_birds: bool) -> dict:
    """The layers one sky draws, back to front, as the app's hrefs (sky.svg's
    and the scenery file's), by where they sit: `sky` from the top of the
    header, `land` under the greeting, `drift` (the low clouds, which drift)
    and `low` (what falls over the land, which falls slowly when it is
    snow); `body` the sun's or the moon's."""
    clear = cover in ("sky", "clear", "few", "part")  # "sky": no weather, the clear sky
    sky: list[str] = []
    if hour == "night" and clear:
        sky.append("stars")
    elif hour == "dusk" and cover in ("sky", "clear", "few"):
        sky.append("star-first")
    if morning_birds and hour == "dawn" and cover in ("sky", "clear", "few"):
        sky.append("birds")
    sky += {"few": ["clouds-few"], "part": ["clouds-few", "clouds-part"]}.get(cover, [] if clear else ["clouds-deck"])
    sky += {"drizzle": ["drizzle"], "rain": ["rain"], "rain-heavy": ["rain"], "sleet": ["sleet"], "snow": ["snow"],
            "snow-heavy": ["snow"], "storm": ["rain", "bolt"]}.get(fall, [])
    roles = (sceneries().get(scenery) or sceneries().get(DEFAULT_SCENERY) or {"roles": ()})["roles"]
    land = [f"scenery/{scenery}.svg#{r}" for r in roles
            if r != "smoke" or hour in ("dusk", "night") or fall in ("snow", "snow-heavy", "sleet")]
    if cover == "fog":
        land.insert(2, "sky.svg#fog")
    low = {"drizzle": "drizzle-low", "rain": "rain-low", "rain-heavy": "rain-low", "storm": "rain-low",
           "sleet": "sleet-low", "snow": "snow-low", "snow-heavy": "snow-low"}.get(fall)
    return {"body": f"sky.svg#{sprite}" if clear and sprite else "", "sky": [f"sky.svg#{i}" for i in sky], "land": land,
            "drift": [] if clear or cover == "fog" else ["sky.svg#low-clouds"], "low": [f"sky.svg#{low}"] if low else []}


def drawn_fall(fall: str, snows: bool) -> str:
    """What falls as the scene draws it: in a place where it practically never
    snows (a scenery's `data-snow="no"`), snow and sleet are drawn as rain
    and heavy snow as heavy rain; the words stay the report's."""
    if snows:
        return fall
    return {"snow": "rain", "sleet": "rain", "snow-heavy": "rain-heavy"}.get(fall, fall)


def _weather(st: dict, pl: dict, now: float) -> dict | None:
    w = st.get("weather") or {}
    if not pl["exact"] or w.get("key") != place_key(pl["lat"], pl["lon"]):
        return None
    at = _num(w.get("at"))
    if at is None or not 0 <= now - at <= STALE_S or not isinstance(w.get("now"), dict):
        return None
    return w


def _line(w: dict, now: float, sun: dict, zone: ZoneInfo, unit: str, wind_unit: str) -> str:
    """One line for the rest of the day (until midnight) or the night
    (until sunrise), from the hourly forecast. Before sunrise in the
    morning the line is the day's ahead."""
    cur = w["now"]
    night = not sun["up"] and not 3 <= datetime.fromtimestamp(now, zone).hour < 12
    end_of_day = datetime.combine(datetime.fromtimestamp(now, zone).date() + timedelta(days=1),
                                  datetime.min.time(), zone).timestamp()
    end = (sun["next"] or now + 12 * 3600) if night else end_of_day
    end = min(end, now + 18 * 3600)
    hours = [h for h in w.get("hours") or [] if now - 3600 < h[0] < end]
    ahead = [h for h in hours if h[0] > now]
    wet_now = WMO[cur["code"]][1]
    if wet_now:
        dry = next((h for h in ahead if not WMO[h[1]][1]), None)
        word = FALL_WORD[wet_now]
        if dry:
            return f"{word} until {clock(dry[0], zone)}"
        return f"{word} all night" if night else f"{word} all day"
    wet = next((h for h in ahead if WMO[h[1]][1]), None)
    if wet:
        return f"{FALL_WORD[WMO[wet[1]][1]]} from {clock(wet[0], zone)}"
    if (cur.get("wind") or 0) >= WINDY_KMH:
        speed = cur["wind"] / 1.609344 if wind_unit == "mph" else cur["wind"]
        return f"Windy, {round(speed)} {'mph' if wind_unit == 'mph' else 'km/h'}"
    temps = [cur["t"]] + [h[2] for h in ahead]
    if night:
        covers = Counter(WMO[h[1]][0] for h in ahead) or Counter([WMO[cur["code"]][0]])
        return f"{TONIGHT.get(covers.most_common(1)[0][0], 'Cloudy tonight')}, {_temp(min(temps), unit)}°"
    return f"Dry today, high {_temp(max(temps), unit)}°"


def tile(src, md: dict | None) -> dict | None:
    """Home's `sky`, ready to draw: {"label", "temp" ("41°" or ""), "line",
    "at" (the reading's time once it is older than SHOW_AGE_S), "read_at"
    (when the weather was read, or None), "say" (the one sentence a screen
    reader says), "ask" ("Where am I?" or ""), and the scene: "scenery",
    "band" (band()), "cover" (clear, few, part, over, fog, wet or dark;
    "sky" with no weather), "fall" (what falls, or ""), "body" (the sun or
    the moon's sprite, or ""), "x" and "h" (its place, body()), "sky",
    "land", "drift" and "low" (sky.svg's layers, scene()), "still" (no
    drift)}; None when the sky is off or no place can be named. From `src`
    alone (Sources.sky, which read() fills); nothing here reaches the
    network."""
    st = getattr(src, "sky", None) or {}
    if not st or st.get("sky") not in ("sky", "weather"):
        return None
    pl = where(src, md, st)
    if pl is None:
        return None
    zone = ZoneInfo(_zone(pl["tz"]) or src.zone.key)
    sun = sun_now(src.now, pl["lat"], pl["lon"], zone)
    mo = moon(src.now)
    # Seen from the south the lit side is on the left: the shape of the
    # northern sky's mirror phase.
    shape = mo["phase"] if pl["lat"] >= 0 else (8 - mo["phase"]) % 8
    night = not sun["up"]
    w = _weather(st, pl, src.now) if st["sky"] == "weather" else None
    where_words = pl["label"] if pl["label"].startswith("near ") else \
        "where you are" if pl["label"] == "Here" else f"in {pl['label']}"
    moon_words = MOON_NAMES[mo["phase"]]
    if w is None:
        line = (f"Sunset at {clock(sun['next'], zone)}" if sun["next"] else "Sun up all day") if sun["up"] \
            else (f"Sunrise at {clock(sun['next'], zone)}" if sun["next"] else "No sunrise today")
        cover, fall, temp, at = "sky", "", "", ""
        say = f"{'Sun up' if sun['up'] else moon_words.capitalize()}, {line.lower()}, {where_words}."
    else:
        cur = w["now"]
        cover, fall, word = WMO[cur["code"]]
        line = _line(w, src.now, sun, zone, st["temp"], st["wind"])
        temp = f"{_temp(cur['t'], st['temp'])}°"
        at = clock(w["at"], zone) if src.now - w["at"] > SHOW_AGE_S else ""
        sees = f", {moon_words}" if night and cover in ("clear", "few", "part") else ""
        said = line[0].lower() + line[1:]
        say = f"{word}{sees}, {temp[:-1]} degrees{f' at {at}' if at else ''}, {said}, {where_words}."
    ask = ASK if pl["ask"] else ""
    if ask:
        say += " Where am I? Tap to use this device's location for this trip."
    sprite, x, h = body(src.now - src.now % BODY_STEP, pl["lat"], pl["lon"], zone, mo, shape)
    hour = band(src.now, pl["lat"], pl["lon"], zone)
    # birds on two mornings in three, the same all morning
    birds = datetime.fromtimestamp(src.now, zone).timetuple().tm_yday % 3 != 0
    # his choice, else the land that matches where he is now (a trip's place has its own)
    scenery = st.get("scenery") if st.get("scenery") in sceneries() else scenery_for(pl["lat"], pl["lon"])
    scenery = scenery if scenery in sceneries() else DEFAULT_SCENERY
    fall = drawn_fall(fall, sceneries()[scenery]["snow"])
    drawn = scene(scenery, hour, cover, fall, sprite, birds)
    return {"label": pl["label"], "temp": temp, "line": line, "at": at, "read_at": w["at"] if w else None,
            "say": say, "ask": ask, "scenery": scenery, "look": sceneries()[scenery]["look"], "band": hour,
            "cover": cover, "fall": fall,
            "x": x if drawn["body"] else 0.0, "h": h if drawn["body"] else 0.0, "still": st.get("still") is True,
            **drawn}


# ── the live side ────────────────────────────────────────────────────

def _looking(src) -> bool:
    """A device reads Home now, or one looked in the last LOOK_S."""
    if getattr(src, "device_zone", ""):
        return True
    last = _num((getattr(src, "checkin", None) or {}).get("last")) or 0
    return 0 <= src.now - last <= LOOK_S


def read(src=None, on_new: Callable[[], None] | None = None) -> dict:
    """The sky's part of Home's sources (Sources.sky), in an owner process
    only: the settings, the trip, the weather kept on disk and the trip
    days setting. In "weather" mode, with a place he set and a device that
    reads Home or looked lately, it starts one request in the background
    when one is due (refresh); `on_new` runs when the answer is kept.
    Never raises: {} (no scene) on any failure."""
    try:
        if not _ot.is_owner_process():
            return {}
        st = load()
        st["trip_days"] = _setting("home.sky.trip_days", TRIP_DAYS)
        st["follow_hours"] = _setting("home.sky.follow_hours", FOLLOW_HOURS)
        st["trip_km"] = _setting("home.sky.trip_km", TRIP_KM)
        if st["sky"] == "off":
            return st
        st["weather"] = _read_json(CACHE_FILE) if st["sky"] == "weather" else {}
        if st["sky"] == "weather" and src is not None and _looking(src):
            H = _home_screen()
            pl = where(src, H.mode(src, H.events(src)), st)
            if pl and pl["exact"]:
                refresh(pl["lat"], pl["lon"], now=src.now, on_new=on_new)
        return st
    except Exception as e:
        log.warning("sky: not read: %s", e)
        return {}


def following(st: dict, now: float, home: str) -> str:
    """The Settings line for Follow where I am: where the reports place him."""
    fol = followed({**st, "follow_hours": _setting("home.sky.follow_hours", FOLLOW_HOURS)}, now)
    if not fol:
        return ""
    if fol["rough"]:
        return f"Roughly placed from your phone's time zone: near {city(fol['tz'])}." if fol["tz"] != home else ""
    point = _home_point(st, home)
    if point is not None and _km(fol["lat"], fol["lon"], *point) <= _setting("home.sky.trip_km", TRIP_KM):
        return "Following where you are: at home."
    zone, km = nearest(fol["lat"], fol["lon"])
    return f"Following where you are: near {city(zone)}." if zone and km <= NEAR_KM else "Following where you are: away."


def page(st: dict) -> dict:
    """The Settings page's data: the settings, the home place, a note while
    no place is saved, and with Match my place the scenery it matched for
    the home place (or the home zone's city)."""
    home = _home_zone()
    note = "" if st.get("place") else (
        f"Until you save your place, the sky is the one near {city(home)}, with no weather." if home in zones()
        else "Save your place to see the sky.")
    spot = st.get("place") or ({"lat": zones()[home][0], "lon": zones()[home][1]} if home in zones() else None)
    got = sceneries().get(scenery_for(spot["lat"], spot["lon"])) if st["scenery"] == "match" and spot else None
    matched = f"Matched to your place: {got['name']}." if got else ""
    return {"sky": st["sky"], "temp": st["temp"], "wind": st["wind"], "scenery": st["scenery"], "still": st["still"],
            "matched": matched,
            "sceneries": [{"id": k, "name": v["name"], **({"group": v["group"]} if v["group"] else {})}
                          for k, v in sceneries().items()],
            "follow": st["follow"], "following": following(st, time.time(), home),
            "place": {k: st["place"][k] for k in ("name", "lat", "lon")} if st.get("place") else None, "note": note}


class SkySettings:
    """The sky's part of Settings, Home (/api/settings/sky): GET is the
    settings in force, POST the ones to change (save()). The front end
    refuses a relayed save, as for every settings page."""

    def __init__(self, fe) -> None:
        self.fe = fe

    def get(self) -> dict:
        return page(load())

    def save(self, body: Any, who: dict | None = None) -> dict:
        st = save(body)
        log.info("web chat: sky settings saved (%s): %s", str((who or {}).get("credential") or "unknown")[:20],
                 ", ".join(sorted(body)))
        home = getattr(self.fe, "home", None)
        if home is not None:
            try:
                home.changed()
            except Exception:
                pass
        return {**page(st), "saved": True}


# ── CLI ──────────────────────────────────────────────────────────────

def _cli_src():
    H = _home_screen()
    try:
        import user_tz
    except ModuleNotFoundError:
        from preprocessor import user_tz
    return H.Sources(now=time.time(), zone=user_tz.zone())


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="The sky scene on Home (docs/webchat.md, The sky)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("show", help="the settings, the place and the weather kept")
    m = sub.add_parser("mode", help="off, sky (sun and moon) or weather")
    m.add_argument("value", choices=MODES)
    p = sub.add_parser("place", help="the home place")
    p.add_argument("--name", default="")
    p.add_argument("--lat")
    p.add_argument("--lon")
    p.add_argument("--tz", default="")
    p.add_argument("--clear", action="store_true")
    u = sub.add_parser("units", help="temperature and wind units")
    u.add_argument("--temp", choices=TEMPS)
    u.add_argument("--wind", choices=WINDS)
    sc = sub.add_parser("scenery", help="the land under the sky")
    sc.add_argument("value", choices=choices())
    sl = sub.add_parser("still", help="on stops the slow drift of clouds and snow")
    sl.add_argument("value", choices=("on", "off"))
    sub.add_parser("tile", help="the scene Home draws now (no network)")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "show":
            st = load()
            w = _read_json(CACHE_FILE)
            out = {**{k: st[k] for k in ("sky", "temp", "wind", "scenery", "still", "place", "trip")},
                   "weather": {"place": w.get("key"), "read_at": w.get("at"), "tried_at": w.get("tried")} if w else None}
        elif args.cmd == "mode":
            out = save({"sky": args.value})
        elif args.cmd == "place":
            if args.clear:
                out = save({"place": None})
            else:
                if args.lat is None or args.lon is None:
                    ap.error("place needs --lat and --lon (or --clear)")
                if args.tz and not _zone(args.tz):
                    ap.error(f"{args.tz!r} is not a time zone name")
                out = save({"place": {"name": args.name, "lat": args.lat, "lon": args.lon, "tz": args.tz}})
        elif args.cmd == "scenery":
            out = save({"scenery": args.value})
        elif args.cmd == "still":
            out = save({"still": args.value == "on"})
        elif args.cmd == "units":
            body = {k: v for k, v in (("temp", args.temp), ("wind", args.wind)) if v}
            out = save(body) if body else load()
        else:
            src = _cli_src()
            src.sky = {**load(), "trip_days": _setting("home.sky.trip_days", TRIP_DAYS),
                       "weather": _read_json(CACHE_FILE)}
            H = _home_screen()
            out = tile(src, H.mode(src, H.events(src)))
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 1
    print(json.dumps(out, indent=2, sort_keys=True, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
