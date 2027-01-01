#!/usr/bin/env python3
"""The forecast where the owner is: one line at the top of Today (docs/webchat.md, Weather).

One line for the rest of the day or the night, from an hourly forecast:
"Rain from 3 pm", "Rain 3 to 5 pm", "Dry today, high 44°", "Clear tonight,
19°"; with the place before it only when the forecast is not for home
("Near Lisbon: rain from 3 pm"), and on the day he flies, for where he
flies to ("Zurich: snow from 3 pm"). Home's payload carries it ready to show
(`forecast`, tile()). No picture, no date, no place beside it and no sun time.
No model is asked anywhere here.

The settings, in the owner-private `sky.json` (Settings, Home, Weather, or
this CLI; only an owner process writes it):

  sky     "weather" (the default) or "off"; a file that says anything else
          ("sky", which an older file may hold) means weather
  temp    "F" or "C", and wind "mph" or "kmh": by default from the country
          of the home time zone (tzdata's zone.tab), F and mph in the US
  follow  false stops the devices' reports (Follow where I am)
  place   the home place: {"name", "lat", "lon", "tz"}
  trip    the place "Where am I?" set on a trip: {"lat", "lon", "tz",
          "name", "at"}

Where he is (where()), never guessed from mail:
  where he goes today (destination()), from the calendar alone, while his
  phone is not yet away from home: the place today's flight goes to (a timed
  event that is a flight, flight_to()), else the place of a trip block that
  starts today; a place the tables here do not know is no destination;
  away (Home's mode is travel or vacation): the trip's place while its
  time zone is the one he is in and it is younger than the
  `home.sky.trip_days` setting; else the place of today's trip block on the
  calendar when the event's location has coordinates, or a city a table here
  knows (_named; the block's title is read when its location names none);
  else, in another time zone (the device's, or travel mode's), a
  representative point of that zone, with no forecast and a "Where am I?"
  that sets the trip's place in one tap;
  at home: the home place, else the home zone's point (no forecast).
  The zone he is in (here_zone) is the clock Home's words read
  (home_screen.here: the device's, else travel mode's while it is on, else
  home); every time the line says is on it. A calendar place's line (a
  destination's) is on that place's own clock, which the weather's answer
  names.

Sunrise and sunset are computed here from the time and a latitude and
longitude (the NOAA solar formulas, a zenith of 90.833 degrees): after
sunset the line is tonight's, else the day's.

The weather: a provider (PROVIDERS; Open-Meteo, open-meteo.com, by default:
free, no key, worldwide, WMO weather codes) is asked by an owner process
only (the bot, through read()), never by the resident, the browser or a
test, and only for a place he, his phone or his calendar gave (a saved home
place, a place his phone sent with his permission, a "Where am I?" place,
a calendar place, today's destination among them): an install that never
gave a place asks nothing. What
leaves the machine, in one HTTPS GET to api.open-meteo.com: the latitude
and longitude rounded to one decimal (about 11 km), the names of the fields
asked for (the place's time zone among them), and the machine's own
internet address. No name, no time zone of his, no unit. At most one request every REFRESH_S, a failed one included (no
retry storm), at least MIN_GAP_S apart whatever the place, and only while a
device reads Home or one looked in the last LOOK_S. The answers are kept in
the owner-private `sky-weather.json`, each place's apart (the CACHE_PLACES
newest: home, a destination, where the phone is); the line shows while its
place's answer is younger than STALE_S, and after that nothing shows. Each request is logged in the
owner-private outbound log (outbound_log.note_owner).

CLI (run as the owner; nothing here reaches the network):
    sky.py show                         the settings, the place and the weather kept
    sky.py mode off|weather
    sky.py place --name NAME --lat LAT --lon LON [--tz ZONE]
    sky.py place --clear
    sky.py units [--temp F|C] [--wind mph|kmh]
    sky.py tile                         what Today shows now, as JSON
"""
from __future__ import annotations

import argparse
import functools
import json
import logging
import math
import re
import sys
import threading
import time
import unicodedata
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

MODES = ("off", "weather")
DEFAULT_MODE = "weather"
# The zone table shipped with Tacitus (scripts/sky_places.py): each time zone's principal place.
PLACES_FILE = Path(__file__).with_name("sky_places.bin")
# The airports table shipped with Tacitus (scripts/sky_airports.py): the large airports, for a flight's destination.
AIRPORTS_FILE = Path(__file__).with_name("sky_airports.tsv")
TEMPS = ("F", "C")
WINDS = ("mph", "kmh")
# Where Fahrenheit and miles per hour are the everyday units (by zone.tab's country).
FAHRENHEIT = frozenset({"US", "PR", "GU", "VI", "AS", "MP", "UM", "BS", "KY", "LR", "PW", "FM", "MH"})
MPH = frozenset({"US", "PR", "GU", "VI", "AS", "MP", "UM", "GB", "IM", "JE", "GG", "LR"})

STATE_FILE = "sky.json"
CACHE_FILE = "sky-weather.json"
CACHE_PLACES = 4            # the places whose weather is kept apart: home, a destination, where the phone is
ROUND = 1                   # decimals of a coordinate that leave the machine (0.1 degree, about 11 km)
REFRESH_S = 30 * 60         # one request per place at most this often, a failed one included
MIN_GAP_S = 60              # between any two requests, a new place included
STALE_S = 3 * 3600          # weather older than this is not shown
LOOK_S = 2 * 3600           # the bot asks only while a device looked at Home this recently
TIMEOUT_S = 6
MAX_BYTES = 512 * 1024
TRIP_DAYS = 14              # home.sky.trip_days: how long a trip's place holds
# Follow where I am: a device that may report sends its place at most every FOLLOW_HOURS
# (home.sky.follow_hours), and at once when its time zone changed; a place farther than
# TRIP_KM (home.sky.trip_km) from home is a trip. SEEN_S: how often a device's time zone,
# unchanged, is written again (its newest sighting); DEVICES_MAX: the devices kept.
FOLLOW_HOURS = 12
TRIP_KM = 80
SEEN_S = 3600
DEVICES_MAX = 8
NAME_MAX = 40
LABEL_MAX = 18
# Beaufort force 6 ("strong breeze") and up: the line says it is windy.
WINDY_KMH = 39.0
NEAR_KM = 100.0             # a trip's place this close to a zone's city is "near" it

# WMO weather code (Open-Meteo's weather_code) -> (cover, what falls).
# cover: clear, few (mostly clear), part (partly cloudy), over (overcast),
# fog, wet (a cloud with something falling), dark (heavy, a storm).
WMO = {
    0: ("clear", ""), 1: ("few", ""), 2: ("part", ""),
    3: ("over", ""), 45: ("fog", ""), 48: ("fog", ""),
    51: ("wet", "drizzle"), 53: ("wet", "drizzle"), 55: ("wet", "drizzle"),
    56: ("wet", "sleet"), 57: ("wet", "sleet"),
    61: ("wet", "rain"), 63: ("wet", "rain"), 65: ("dark", "rain-heavy"),
    66: ("wet", "sleet"), 67: ("dark", "sleet"),
    71: ("wet", "snow"), 73: ("wet", "snow"), 75: ("dark", "snow-heavy"),
    77: ("wet", "snow"),
    80: ("wet", "rain"), 81: ("wet", "rain"), 82: ("dark", "rain-heavy"),
    85: ("wet", "snow"), 86: ("dark", "snow-heavy"),
    95: ("dark", "storm"), 96: ("dark", "storm"),
    99: ("dark", "storm"),
}
# What falls, as the line names it.
FALL_WORD = {"drizzle": "Drizzle", "rain": "Rain", "rain-heavy": "Heavy rain", "sleet": "Sleet",
             "snow": "Snow", "snow-heavy": "Heavy snow", "storm": "Storms"}
TONIGHT = {"clear": "Clear tonight", "few": "Clear tonight", "part": "Partly cloudy", "over": "Cloudy tonight",
           "fog": "Foggy tonight"}

ASK = "Where am I?"
NO_PLACE = "No forecast for this trip yet."  # the words before ASK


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
    shipped = _places()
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
    zone leaves the machine; `timezone=auto` asks it to name the zone of
    the place asked for."""
    name = "open-meteo"
    url = "https://api.open-meteo.com/v1/forecast"
    fields = {"current": "temperature_2m,weather_code,wind_speed_10m",
              "hourly": "temperature_2m,weather_code", "forecast_days": "2", "timeformat": "unixtime",
              "timezone": "auto"}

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
        t], ...], "tz": the place's zone or ""}: metric, checked; ValueError
        on a shape it does not know."""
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
        return {"now": now, "hours": hours[:72], "tz": _zone(data.get("timezone"))}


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


def kept(cache: Any) -> dict:
    """The weather kept, by place: {key: {"tried", "at", "now", "hours",
    "tz"}} (`at`, `now`, `hours` and the place's zone once an answer came). A file of another shape
    (one a version before this wrote, which held one place) holds none."""
    places = cache.get("places") if isinstance(cache, dict) else None
    return {k: v for k, v in (places.items() if isinstance(places, dict) else ()) if isinstance(v, dict)}


def due(cache: dict, key: str, now: float) -> bool:
    """Whether the weather for `key` may be asked for now: no request in
    the last MIN_GAP_S, none for this place in the last REFRESH_S (a
    failed one counts), and no answer for it younger than REFRESH_S."""
    if now - (_num(cache.get("tried")) or 0) < MIN_GAP_S:
        return False
    place = kept(cache).get(key) or {}
    return now - max(_num(place.get("tried")) or 0, _num(place.get("at")) or 0) >= REFRESH_S


def _keep(cache: dict, key: str, now: float, reading: dict) -> dict:
    """`cache` with this try for `key`, and its `reading` when one came:
    the other places stay as they are, the CACHE_PLACES last tried."""
    places = {**kept(cache), key: {**(kept(cache).get(key) or {}), "tried": now, **reading}}
    last = sorted(places, key=lambda k: _num(places[k].get("tried")) or 0, reverse=True)[:CACHE_PLACES]
    return {"tried": now, "places": {k: places[k] for k in last}}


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
            _write_json(CACHE_FILE, _keep(cache, key, now, {}))
        except (OSError, _ot.OwnerTrustError) as e:
            log.warning("sky: the weather was not asked for: %s is not writable: %s", CACHE_FILE, e)
            return False
        _BUSY.add(key)

    def run() -> None:
        try:
            got = (provider or PROVIDERS[PROVIDER]).get(*rounded(lat, lon))
            _write_json(CACHE_FILE, _keep(cache, key, now, {"at": wall(), **got}))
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
    out = {"sky": "off" if raw.get("sky") == "off" else DEFAULT_MODE,
           "temp": raw.get("temp") if raw.get("temp") in TEMPS else units["temp"],
           "wind": raw.get("wind") if raw.get("wind") in WINDS else units["wind"],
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
    """Settings, Home, Weather: `weather` (true or false; `sky`, a mode's
    name, from the CLI), `temp`, `wind`, `follow` (true or false), and
    `place` ({name, lat, lon} and a `tz`, else the home time zone; null
    clears it). ValueError in plain words."""
    if not isinstance(body, dict) or not body:
        raise ValueError("Choose a setting to change.")
    changes: dict = {}
    for k, v in body.items():
        if k == "weather" and isinstance(v, bool):
            changes["sky"] = "weather" if v else "off"
        elif k == "sky" and v in MODES:
            changes[k] = v
        elif k == "temp" and v in TEMPS:
            changes[k] = v
        elif k == "wind" and v in WINDS:
            changes[k] = v
        elif k == "follow" and isinstance(v, bool):
            changes[k] = v
        elif k == "place" and v is None:
            changes[k] = None
        elif k == "place" and isinstance(v, dict):
            lat, lon = _lat_lon(v.get("lat"), v.get("lon"))
            changes[k] = {"name": _plain_name(v.get("name")), "lat": lat, "lon": lon,
                          "tz": _zone(v.get("tz")) or _home_zone()}
        elif k in ("weather", "sky", "temp", "wind", "follow"):
            raise ValueError({"weather": "Weather is on or off.", "sky": "Weather is on or off.",
                              "temp": "Temperature is in °F or °C.", "wind": "Wind is in mph or km/h.",
                              "follow": "Follow where I am is on or off."}[k])
        else:
            raise ValueError(f"Weather has no setting named {str(k)[:40]!r}.")

    def change(data: dict) -> None:
        for k, v in changes.items():
            if v is None:
                data.pop(k, None)
            else:
                data[k] = v
        if changes.get("follow") is False or changes.get("sky") == "off":  # off: nothing reported is kept, and no trip's place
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

def _follows(st: dict) -> bool:
    """Whether the devices' reports are kept: Follow where I am on, and weather on (they serve nothing else)."""
    return st.get("follow", True) and st.get("sky") != "off"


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
    if not _follows(st) or not _DEV_RE.fullmatch(dev or "") or not zone:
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
    if not _follows(load()):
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
    """Whether Home asks this device for its place now: following is on
    (and weather), and its last place is FOLLOW_HOURS old, or its time zone changed since."""
    if not _follows(st) or not _DEV_RE.fullmatch(dev or ""):
        return False
    rec = (st.get("devices") or {}).get(dev) or {}
    hours = st.get("follow_hours", FOLLOW_HOURS)
    return not rec.get("pos") or now - (rec.get("pos_at") or 0) >= hours * 3600 or \
        bool(_zone(tz) and _zone(tz) != rec.get("pos_tz"))


def followed(st: dict, now: float) -> dict | None:
    """Where the devices say he is: the newest place that still holds
    ({"lat", "lon", "tz", "at", "rough": False}); else the newest time
    zone seen ({"tz", "at", "rough": True}); None with nothing reported or
    following off. A place holds for FOLLOW_HOURS, and after that for as
    long as no device was seen in another time zone since: a
    phone left in a pocket did not move him to the zone's city. A zone
    alone never outweighs a place."""
    if not _follows(st):
        return None
    devs = list((st.get("devices") or {}).values())
    hours = st.get("follow_hours", FOLLOW_HOURS) * 3600

    def holds(d: dict) -> bool:
        age = now - (d.get("pos_at") or 0)
        stayed = d.get("pos_tz") and not any(o.get("tz") and o["tz"] != d["pos_tz"] and (o.get("seen") or 0) >= d["pos_at"]
                                             for o in devs)
        return bool(d.get("pos")) and age >= 0 and bool(age <= hours or stayed)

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
    else home). The line's times are on it, so it and Home's words agree."""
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


def _fold(text: Any) -> str:
    """A place's name as two spellings of it compare: no accents, no capitals, no full stops."""
    plain = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    return " ".join(plain.lower().replace(".", "").split())


@functools.lru_cache(maxsize=1)
def airports() -> tuple[dict, dict]:
    """({code: (lat, lon)}, {town: (lat, lon)}) from the airports table
    shipped with Tacitus (AIRPORTS_FILE, scripts/sky_airports.py: the large
    airports of OurAirports, public domain). A town is each name its row
    gives ("Raleigh/Durham" is two), folded (_fold); a name that airports
    farther than NEAR_KM apart share is left out, so a city that is two
    cities is never guessed. Both empty when the file is not there."""
    codes: dict = {}
    towns: dict = {}
    shared = set()
    try:
        lines = AIRPORTS_FILE.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as e:
        log.warning("sky: the airports table was not read: %s", e)
        return {}, {}
    for line in lines:
        parts = line.split("\t")
        try:
            at = (float(parts[1]), float(parts[2]))
        except (IndexError, ValueError):
            continue
        codes[parts[0]] = at
        for name in (_fold(n) for n in re.split(r"[/(),]", parts[-1])):
            if len(name) < 3:
                continue
            if _km(*towns.setdefault(name, at), *at) > NEAR_KM:
                shared.add(name)
    return codes, {k: v for k, v in towns.items() if k not in shared}


def _named(name: str) -> tuple[float, float] | None:
    """The point of a city by its name alone: a city tzdata names a zone
    after, else a town a large airport serves. Nothing is looked up
    anywhere: a name neither table holds has no point."""
    want = _fold(name)
    hit = next((z for z in zones() if _fold(city(z)) == want), "") if want else ""
    return zones()[hit][:2] if hit else airports()[1].get(want)


def _run(text: str, towns: bool = False) -> tuple[float, float, str] | None:
    """(lat, lon, name) of the place the first words of `text` name, the
    longest run first: "San Francisco", and "Zurich - LX 39" by its first
    word. `towns`: only a town a large airport serves."""
    words = text.split(",")[0].split()[:5]
    for n in range(len(words), 0, -1):
        name = " ".join(words[:n])
        at = airports()[1].get(_fold(name)) if towns else _named(name)
        if at:
            return (*at, name)
    return None


def _placed(lat: float, lon: float, name: str) -> dict:
    """A place the calendar names. Its zone is not known here: the line is
    on the clock the weather's answer names for it (tile())."""
    return {"lat": lat, "lon": lon, "tz": "", "label": _label(name), "exact": True, "ask": False}


def _events(src) -> list[dict]:
    """Today's and tomorrow's events as the briefing holds them (Home's own
    list keeps no location), without the cancelled and the declined. The
    briefing's split into the two days is not trusted, as in Home: each
    event's own start says its day."""
    b = src.briefing or {}
    return [e for key in ("todays_events", "tomorrows_events") for e in b.get(key) or []
            if isinstance(e, dict) and not e.get("isCancelled")
            and str((e.get("responseStatus") or {}).get("response") or "").lower() != "declined"]


def calendar_place(src, first_day: bool = False) -> dict | None:
    """The place of today's trip block on the calendar (an all-day event
    whose title says travel, as Home's mode reads it): its location's
    coordinates, or its city when a table here knows it (_named): the
    address's, else a part of a typed location ("Hall 2, Boston, MA"), else
    the town its title names after "to", "in" or "at" or in its own
    capitals ("Trip to Boston", "Zurich trip"; a title's town is one a
    large airport serves, so a word that is also some zone's city is not
    one). `first_day`: only a block that starts today. None otherwise, and
    for a block that starts tomorrow; nothing is looked up anywhere."""
    today = datetime.fromtimestamp(src.now, src.zone).date().isoformat()
    for e in _events(src):
        if not e.get("isAllDay") or not _travel_block(e):
            continue
        first = str((e.get("start") or {}).get("dateTime") or "")[:10]
        end = str((e.get("end") or {}).get("dateTime") or "")[:10]
        if not (first <= today < (end or first + "~")) or (first_day and first != today):
            continue
        loc = e.get("location") if isinstance(e.get("location"), dict) else {}
        addr = loc.get("address") if isinstance(loc.get("address"), dict) else {}
        parts = [_plain_name(addr.get("city")), *(p.strip() for p in _plain_name(loc.get("displayName")).split(","))]
        co = loc.get("coordinates") if isinstance(loc.get("coordinates"), dict) else {}
        lat, lon = _num(co.get("latitude")), _num(co.get("longitude"))
        if lat is not None and lon is not None and (lat or lon) and -90 <= lat <= 90 and -180 <= lon <= 180:
            return _placed(lat, lon, parts[0] or parts[1] or "Your trip")
        title = _plain_name(e.get("subject"))
        after = _AT.search(title)
        own = " ".join(w for w in re.findall(r"[^\W\d_][\w.'-]*", title)
                       if w[0].isupper() and w.lower() not in _home_screen().TRAVEL_WORDS)
        at = (next(((*_named(p), p) for p in parts if _named(p)), None)
              or (_run(after[1], towns=True) if after else None) or _run(own, towns=True))
        if at:
            return _placed(*at)
    return None


# A flight on the calendar, in one of three forms. Its title starts with "Flight" and says where it goes after "to"
# (as a calendar writes one from a booking: "Flight to Zurich (LX 39)"). Or its location is an airport (the word, or
# a large airport's code in brackets or at its end: "Terminal 1 (DEN)", "Denver DEN") and its title says where it
# goes after "to": a flight's location is where it leaves from, never where it goes. Or its title holds two large
# airports' codes with an arrow between them ("DEN → ZRH"); with a dash, ">" or "to" in the arrow's place ("UA 123
# DEN-ZRH") only beside a flight's number, "Flight" or an airport, since two months or two days can look the same.
_FLIGHT = re.compile(r"^\W*flight\b", re.I)
_AIRPORT = re.compile(r"\bairport\b", re.I)
_SPOT = re.compile(r"[(\[]([A-Z]{3})[)\]]|\b([A-Z]{3})$")
_TO = re.compile(r"\bto\s+([^()\[\]]+)", re.I)
_AT = re.compile(r"\b(?:to|in|at)\s+([^()\[\]]+)", re.I)
_NUMBER = re.compile(r"\b[A-Z][A-Z0-9] ?\d{1,4}\b")
_PAIR = re.compile(r"(\b[A-Z][A-Z0-9] ?\d{1,4}:?\s+)?\b([A-Z]{3})\s*(→|➔|->|✈\ufe0f?|>|–|—|-|\bto\b)\s*([A-Z]{3})\b")
_ARROWS = ("→", "➔", "->", "✈")
_CODE = re.compile(r"\b[A-Z]{3}\b")


def flight_to(e: dict) -> tuple | None:
    """Where a calendar event flies to: (lat, lon, the name its title
    gives the place); () for a flight (its title starts with "Flight" or
    holds a flight's number) that goes where no table here knows (_named,
    airports); None when it is no flight (the forms above)."""
    title = " ".join(str(e.get("subject") or "").split())[:200]
    loc = e.get("location") if isinstance(e.get("location"), dict) else {}
    spot = " ".join(str(loc.get("displayName") or "").split())[:200]
    codes = airports()[0]
    code = _SPOT.search(spot)
    sure = bool(_FLIGHT.search(title) or _AIRPORT.search(spot) or (code and (code[1] or code[2]) in codes))
    pair = _PAIR.search(title)
    if pair and pair[2] in codes and pair[4] in codes and (sure or pair[1] or pair[3].startswith(_ARROWS)):
        return (*codes[pair[4]], pair[4])
    to = _TO.search(title)
    if not to or not sure:
        return None
    named = next((c for c in _CODE.findall(to[1]) if c in codes), "")
    if _run(to[1]) or named:
        return _run(to[1]) or (*codes[named], named)
    return () if _FLIGHT.search(title) or _NUMBER.search(title) else None


def destination(src, st: dict) -> dict | None:
    """Where he goes today, from the calendar alone: the place today's
    flight goes to (the day's last flight; a flight home that has not left
    yet does not count, so a day trip's place holds until he flies back),
    else the place of a trip block that starts today. None when the
    calendar names none, when no table here knows the place (a connection
    whose last flight cannot be placed names none: the city he changes
    planes in is no destination), and when the place is home (nearer than
    TRIP_KM): after the flight home has left the day has no destination."""
    H = _home_screen()
    home = _home_point(st, src.zone.key)

    def is_home(lat: float, lon: float) -> bool:
        return home is not None and _km(lat, lon, *home) <= st.get("trip_km", TRIP_KM)
    zone, legs = H.here(src), []
    today = datetime.fromtimestamp(src.now, zone).date()
    for e in _events(src):
        start = None if e.get("isAllDay") else H._event_time(e.get("start"))
        to = flight_to(e) if start is not None and datetime.fromtimestamp(start, zone).date() == today else None
        if to is not None:
            legs.append((start, to))
    legs.sort(key=lambda leg: leg[0])
    while legs and legs[-1][0] > src.now and legs[-1][1] and is_home(*legs[-1][1][:2]):
        legs.pop()
    if legs and legs[-1][1]:
        lat, lon, name = legs[-1][1]
        return None if is_home(lat, lon) else _placed(lat, lon, name)
    got = calendar_place(src, first_day=True)
    return got if got and not is_home(got["lat"], got["lon"]) else None


def where(src, md: dict | None, st: dict) -> dict | None:
    """Where the forecast is for: {"lat", "lon", "tz" ("" for a calendar
    place: the weather's answer names its zone), "label", "exact" (a
    place he, his phone or his calendar gave: the only kind the weather is
    asked for), "ask" (offer "Where am I?"), "rough" (from a time zone
    alone), "home" (it is his home: the line does not name it)}, or None
    when no place can be named. In this order: the place "Where am I?" set on this trip (away,
    in the zone he is in, younger than the trip days), until a place his
    phone sends after it says he is home; the phone's place (followed())
    when it is farther than TRIP_KM from home; where he goes today
    (destination()), so on the morning of a flight the phone at home does
    not keep the line at home, and once the phone is away its own place
    stands; home, when the phone is nearer than TRIP_KM (with
    no home place set, the phone's own place, and on a day that is no trip
    that place is home however far from the zone's city it is);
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
        if point is not None and (_km(fol["lat"], fol["lon"], *point) <= st.get("trip_km", TRIP_KM)
                                  or not st.get("place") and kind == "normal"):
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
    dest = destination(src, st)
    if dest:
        return dest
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
                "label": _label(place["name"] or "Home"), "exact": True, "ask": False, "home": True}
    got = _zone_place(home, ask=False)
    if got and at_home:  # no home place set: his phone's own place stands, not the zone's city it is near
        got = {**got, "lat": fol["lat"], "lon": fol["lon"], "exact": True}
    return {**got, "tz": here_zone(src, home), "home": True} if got else None


# ── the zone table ───────────────────────────────────────────────────

@functools.lru_cache(maxsize=1)
def _places() -> dict | None:
    """{zone: (lat, lon, country)} from the table shipped with Tacitus (the
    fourth block of PLACES_FILE, scripts/sky_places.py), or None."""
    try:
        data = PLACES_FILE.read_bytes()
        if data[:5] != b"SKYP\x01":
            return None
        blocks, i = [], 5
        while i < len(data):
            n = int.from_bytes(data[i:i + 4], "little")
            blocks.append(data[i + 4:i + 4 + n])
            i += 4 + n
        rows = [r.split("\t") for r in zlib.decompress(blocks[3]).decode("utf-8").splitlines()]
        return {z: (float(a), float(b), cc) for z, a, b, cc in rows}
    except (OSError, ValueError, IndexError, zlib.error) as e:
        log.warning("sky: the zone table was not read: %s", e)
        return None


# ── the line ─────────────────────────────────────────────────────────

def _temp(c: float, unit: str) -> int:
    return round(c * 9 / 5 + 32) if unit == "F" else round(c)


def _weather(st: dict, pl: dict, now: float) -> dict | None:
    w = kept(st.get("weather")).get(place_key(pl["lat"], pl["lon"]))
    if not pl["exact"] or not w:
        return None
    at = _num(w.get("at"))
    if at is None or not 0 <= now - at <= STALE_S or not isinstance(w.get("now"), dict):
        return None
    return w


def _line(w: dict, now: float, sun: dict, zone: ZoneInfo, unit: str, wind_unit: str) -> str:
    """One line for the rest of the day (until midnight) or the night
    (until sunrise), from the hourly forecast: what falls now and until
    when; else what starts to fall and when, with the hour it stops when
    that is before the day or the night ends ("Rain 3 to 5 pm"); else
    wind, else the day's high or the night's low. Before sunrise in the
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
        word, start = FALL_WORD[WMO[wet[1]][1]], clock(wet[0], zone)
        dry = next((h for h in ahead if h[0] > wet[0] and not WMO[h[1]][1]), None)
        if dry:  # "Rain 3 to 5 pm", "Snow 11 am to 2 pm"
            stop = clock(dry[0], zone)
            return f"{word} {start[:-3] if start[-2:] == stop[-2:] else start} to {stop}"
        return f"{word} from {start}"
    if (cur.get("wind") or 0) >= WINDY_KMH:
        speed = cur["wind"] / 1.609344 if wind_unit == "mph" else cur["wind"]
        return f"Windy, {round(speed)} {'mph' if wind_unit == 'mph' else 'km/h'}"
    temps = [cur["t"]] + [h[2] for h in ahead]
    if night:
        covers = Counter(WMO[h[1]][0] for h in ahead) or Counter([WMO[cur["code"]][0]])
        return f"{TONIGHT.get(covers.most_common(1)[0][0], 'Cloudy tonight')}, {_temp(min(temps), unit)}°"
    return f"Dry today, high {_temp(max(temps), unit)}°"


def tile(src, md: dict | None) -> dict | None:
    """Home's `forecast`, the one line at the top of Today: {"line", "ask"}.
    `line` is the forecast (_line) for where he is (where()), with the
    place before it only when that is not home ("Near Lisbon: rain from 3
    pm"), and only while the reading kept is for that place and younger
    than STALE_S; else "". `ask` is "Where am I?" on a trip with no place
    (the line then says there is no forecast yet), else "". None when
    weather is off. From `src` alone (Sources.sky, which read() fills);
    nothing here reaches the network."""
    st = getattr(src, "sky", None) or {}
    if st.get("sky") != "weather":
        return None
    pl = where(src, md, st)
    w = _weather(st, pl, src.now) if pl else None
    if w is None:
        ask = ASK if pl and pl["ask"] else ""
        return {"line": NO_PLACE if ask else "", "ask": ask}
    zone = ZoneInfo(_zone(pl["tz"]) or _zone(w.get("tz")) or here_zone(src, src.zone.key))
    line = _line(w, src.now, sun_now(src.now, pl["lat"], pl["lon"], zone), zone, st["temp"], st["wind"])
    if not pl.get("home"):
        line = f"{pl['label'][0].upper()}{pl['label'][1:]}: {line[0].lower()}{line[1:]}"
    return {"line": line, "ask": ""}


# ── the live side ────────────────────────────────────────────────────

def _looking(src) -> bool:
    """A device reads Home now, or one looked in the last LOOK_S."""
    if getattr(src, "device_zone", ""):
        return True
    last = _num((getattr(src, "checkin", None) or {}).get("last")) or 0
    return 0 <= src.now - last <= LOOK_S


def read(src=None, on_new: Callable[[], None] | None = None) -> dict:
    """The weather's part of Home's sources (Sources.sky), in an owner
    process only: the settings, the trip, the weather kept on disk and the
    trip days setting. With weather on, a place he, his phone or his
    calendar gave (where()'s `exact`) and a device that reads Home or
    looked lately, it starts one request in the background when one is due
    (refresh); `on_new` runs when the answer is kept. With no such place
    nothing is asked. Never raises: {} (no line) on any failure."""
    try:
        if not _ot.is_owner_process():
            return {}
        st = load()
        st["trip_days"] = _setting("home.sky.trip_days", TRIP_DAYS)
        st["follow_hours"] = _setting("home.sky.follow_hours", FOLLOW_HOURS)
        st["trip_km"] = _setting("home.sky.trip_km", TRIP_KM)
        if st["sky"] == "off":
            if st["devices"] or st["trip"]:  # what a version before this one kept while off
                _save(lambda data: (data.pop("devices", None), data.pop("trip", None)))
            return {**st, "devices": {}, "trip": None}
        st["weather"] = _read_json(CACHE_FILE)
        if src is not None and _looking(src):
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
    if point is not None and (_km(fol["lat"], fol["lon"], *point) <= _setting("home.sky.trip_km", TRIP_KM)
                              or not st.get("place") and (fol["tz"] or home) == home):  # no home place saved: as where()
        return "Following where you are: at home."
    zone, km = nearest(fol["lat"], fol["lon"])
    return f"Following where you are: near {city(zone)}." if zone and km <= NEAR_KM else "Following where you are: away."


def page(st: dict) -> dict:
    """The Settings page's data: the settings, the home place, and a note
    while no place is known that a forecast can be asked for."""
    now, home = time.time(), _home_zone()
    fol = followed({**st, "follow_hours": _setting("home.sky.follow_hours", FOLLOW_HOURS)}, now)
    note = "" if st.get("place") or (fol and not fol["rough"]) else \
        "No forecast until you save your home place, or your phone says where it is."
    return {"weather": st["sky"] == "weather", "temp": st["temp"], "wind": st["wind"],
            "follow": st["follow"], "following": following(st, now, home),
            "place": {k: st["place"][k] for k in ("name", "lat", "lon")} if st.get("place") else None, "note": note}


class SkySettings:
    """Weather's part of Settings, Home (/api/settings/sky): GET is the
    settings in force, POST the ones to change (save()). The front end
    refuses a relayed save, as for every settings page."""

    def __init__(self, fe) -> None:
        self.fe = fe

    def get(self) -> dict:
        return page(load())

    def save(self, body: Any, who: dict | None = None) -> dict:
        st = save(body)
        log.info("web chat: weather settings saved (%s): %s", str((who or {}).get("credential") or "unknown")[:20],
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
    ap = argparse.ArgumentParser(description="The forecast line on Today (docs/webchat.md, Weather)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("show", help="the settings, the place and the weather kept")
    m = sub.add_parser("mode", help="off or weather")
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
    sub.add_parser("tile", help="what Today shows now (no network)")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "show":
            st = load()
            w = _read_json(CACHE_FILE)
            out = {**{k: st[k] for k in ("sky", "temp", "wind", "place", "trip")},
                   "weather": [{"place": k, "read_at": v.get("at"), "tried_at": v.get("tried")}
                               for k, v in sorted(kept(w).items())] or None}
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
