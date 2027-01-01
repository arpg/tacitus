"""Follow where I am (docs/webchat.md, Weather): the devices' time zones and
rounded places in the owner-private sky store, how often Home asks for a
place, the trip a place far from home makes and the home a near one
does, the place "Where am I?" set winning until he is home, a time zone
alone placing him roughly from the zone table shipped with Tacitus, which
devices may report and which report wins, and Follow where I am off, or
weather off, stopping the reports and deleting what was kept. Made-up
places and pinned clocks."""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import home_fixtures as F  # noqa: E402
import home_screen as H  # noqa: E402
import preferences as P  # noqa: E402
import sky as K  # noqa: E402
from test_sky import HOME, NOON, line, no_network, place, private, src_at, state, tile, weather  # noqa: E402,F401  (the fixtures)

PHONE, DESK = "phone0123456789a", "desk0123456789ab"
HOUR = 3600
LISBON = (38.7, -9.1)  # a made-up trip's place, rounded as the phone sends it


def report(st: dict, dev: str, *, tz: str, at: float, pos=None) -> dict:
    """A device's report as the store keeps it, put into the settings `st`."""
    rec = {"tz": tz, "seen": at}
    if pos:
        rec.update(pos=list(pos), pos_at=at, pos_tz=tz)
    st.setdefault("devices", {})[dev] = rec
    return st


# ── the reports and how often Home asks ──────────────────────────────

def test_a_devices_time_zone_is_kept_when_it_changes_and_now_and_then(private):
    assert K.note_zone(K.device_state(), PHONE, "America/Denver", NOON) is True  # first seen
    assert K.load()["devices"][PHONE] == {"tz": "America/Denver", "seen": NOON}
    assert K.note_zone(K.device_state(), PHONE, "America/Denver", NOON + 60) is False
    assert K.load()["devices"][PHONE]["seen"] == NOON  # the same zone a minute on: nothing written
    assert K.note_zone(K.device_state(), PHONE, "America/Denver", NOON + K.SEEN_S) is False
    assert K.load()["devices"][PHONE]["seen"] == NOON + K.SEEN_S  # an hour on: its newest sighting
    assert K.note_zone(K.device_state(), PHONE, "Europe/Lisbon", NOON + 2 * HOUR) is True  # he moved
    for dev, tz in (("short", "Europe/Lisbon"), (PHONE, "Mars/Olympus"), ("bad key with spaces!", "UTC")):
        assert K.note_zone(K.device_state(), dev, tz, NOON + 3 * HOUR) is False
    assert set(K.load()["devices"]) == {PHONE}


def test_home_asks_a_device_for_its_place_twice_a_day_and_at_once_in_a_new_zone(private):
    assert K.wants_place(K.device_state(), PHONE, "America/Denver", NOON) is True  # no place yet
    assert K.note_place(PHONE, 40.0149, -105.2705, "America/Denver", now=NOON) == {"ok": True}
    kept = K.load()["devices"][PHONE]
    assert kept["pos"] == [40.0, -105.3] and kept["pos_at"] == NOON  # rounded again here to 0.1 degree
    assert K.wants_place(K.device_state(), PHONE, "America/Denver", NOON + 11 * HOUR) is False
    assert K.wants_place(K.device_state(), PHONE, "America/Denver", NOON + 12 * HOUR) is True
    assert K.wants_place(K.device_state(), PHONE, "Europe/Lisbon", NOON + HOUR) is True  # a new zone: at once
    assert K.wants_place(K.device_state(), "", "America/Denver", NOON) is False


def test_the_follow_settings_are_typed_and_no_policy():
    for key, kind_ok, kind_bad in (("home.sky.follow_hours", "12", 0), ("home.sky.trip_km", "80", 500)):
        assert key in P.SETTINGS and not P.is_policy_key(key)
        assert P.check_value(key, kind_ok) == int(kind_ok)
        with pytest.raises(ValueError):
            P.check_value(key, kind_bad)
    assert P.code_default("home.sky.follow_hours") == K.FOLLOW_HOURS == 12
    assert P.code_default("home.sky.trip_km") == K.TRIP_KM == 80


# ── where the forecast is for ────────────────────────────────────────

RAIN = [(2, 12), (61, 11)]  # dry now, rain from the second hour on


def at_place(pos) -> dict:
    return {"lat": pos[0], "lon": pos[1]}


def ahead(lat: float, lon: float, km: float) -> tuple[float, float]:
    """The point `km` east of (lat, lon), near enough."""
    return lat, lon + math.degrees(km / (6371.0 * math.cos(math.radians(lat))))


def test_a_place_far_from_home_is_a_trip_and_a_near_one_is_home():
    far = report(state(w=weather(NOON, 2, 12.0, rows=RAIN, place=at_place(LISBON))), PHONE, tz="Europe/Lisbon",
                 at=NOON - 600, pos=LISBON)
    got = place(NOON, far)
    assert (got["label"], got["exact"], got.get("home")) == ("near Lisbon", True, None)
    assert line(NOON, far) == "Near Lisbon: rain from 9 pm"  # the trip's own forecast, named, on its clock
    for km, label, home in ((60, "Pine Hollow", True), (110, "near Denver", None)):
        lat, lon = K.rounded(*ahead(HOME["lat"], HOME["lon"], km))
        st = report(state(), PHONE, tz="America/Denver", at=NOON - 600, pos=(lat, lon))
        got = place(NOON, st)
        assert (got["label"], got.get("home")) == (label, home), km  # within 80 km he is home; beyond it, a trip


def test_with_no_home_place_set_the_phones_own_place_gets_the_forecast_not_the_zones_city():
    """Home is then only a guess, the zone's city. A phone 40 km from it is
    at home, and the forecast is for where the phone is, with no name
    before it."""
    here = (40.0, -105.3)
    st = report(state(place=None, w=weather(NOON, 2, 12.0, rows=RAIN, place=at_place(here))), PHONE,
                tz="America/Denver", at=NOON - 600, pos=here)
    got = place(NOON, st)
    assert (got["lat"], got["lon"], got["label"], got["exact"], got["home"]) == (*here, "near Denver", True, True)
    assert line(NOON, st) == "Rain from 3 pm"
    assert line(NOON, state(place=None, w=st["weather"])) == ""  # without the phone's place: the zone's city, no forecast
    # a home far from the zone's city: on a day that is no trip the phone's place is still home, with no name
    far = K.rounded(*ahead(*here, 300))
    st = report(state(place=None, w=weather(NOON, 2, 12.0, rows=RAIN, place=at_place(far))), PHONE,
                tz="America/Denver", at=NOON - 600, pos=far)
    assert line(NOON, st) == "Rain from 3 pm" and place(NOON, st)["home"]
    assert K.following(st, NOON, "America/Denver") == "Following where you are: at home."
    away = line(NOON, st, {"kind": "travel", "until": "", "why": "calendar"})
    assert away != "Rain from 3 pm" and away.endswith(": rain from 3 pm")  # on a trip that place has a name


def test_a_place_holds_past_the_follow_hours_while_no_device_changed_time_zone():
    """A phone not opened since last night did not move him to the zone's
    city. Its place holds until a device is seen in another zone."""
    here = (40.0, -105.3)
    late = NOON - (K.FOLLOW_HOURS + 10) * HOUR
    old = report(state(place=None), PHONE, tz="America/Denver", at=late, pos=here)
    assert (place(NOON, old)["lat"], place(NOON, old)["lon"], place(NOON, old)["exact"]) == (*here, True)
    assert K.wants_place(old, PHONE, "America/Denver", NOON)  # and Home asks the phone again when it next looks
    moved = report(old, DESK, tz="Europe/Lisbon", at=NOON - 600)
    assert K.followed(moved, NOON) == {"tz": "Europe/Lisbon", "at": NOON - 600, "rough": True}
    months = report(state(place=None), PHONE, tz="America/Denver", at=NOON - 90 * 86400, pos=here)
    assert place(NOON, months)["exact"]  # no end while the zone is the same


def test_where_am_i_wins_until_a_place_from_his_phone_says_he_is_home():
    md = {"kind": "travel", "until": "", "why": "time zone"}
    manual = {"lat": 41.15, "lon": -8.61, "tz": "Europe/Lisbon", "at": NOON - HOUR}
    st = report(state(trip=manual), PHONE, tz="Europe/Lisbon", at=NOON - 2 * HOUR, pos=LISBON)
    assert place(NOON, st, md, device_zone="Europe/Lisbon")["label"] == "Here"  # his tap, not the phone's older place
    home_again = report(state(trip=manual), PHONE, tz="America/Denver", at=NOON - 60, pos=(40.0, -105.3))
    assert place(NOON, home_again, md, device_zone="Europe/Lisbon")["label"] == "Pine Hollow"  # home: the trip is done


def test_a_time_zone_alone_places_him_roughly_and_never_over_a_fresh_place():
    rough = report(state(w=weather(NOON, 0, 12.0)), PHONE, tz="Europe/Lisbon", at=NOON - 600)
    got = place(NOON, rough)  # read on the computer at home: the phone's zone still places him
    assert (got["label"], got["exact"], got["rough"]) == ("near Lisbon", False, True)
    assert tile(NOON, rough) == {"line": "", "ask": ""}  # a whole zone: no forecast for it, and home's is not said
    assert K.following(rough, NOON, "America/Denver") == "Roughly placed from your phone's time zone: near Lisbon."
    placed = report(dict(rough), DESK, tz="America/Denver", at=NOON - 3 * HOUR, pos=(40.0, -105.3))
    assert line(NOON, placed) == "Dry today, high 54°"  # a place younger than the follow hours outweighs a zone
    assert K.following(placed, NOON, "America/Denver") == "Following where you are: at home."
    later = NOON + 10 * HOUR  # the place is now older than the follow hours: the zone counts again
    assert place(later, placed)["label"] == "near Lisbon"
    home_zone = report(state(), PHONE, tz="America/Denver", at=NOON - 600)
    assert place(NOON, home_zone)["label"] == "Pine Hollow" and K.following(home_zone, NOON, "America/Denver") == ""


def test_the_newest_place_wins_across_his_devices():
    st = report(state(), DESK, tz="America/Denver", at=NOON - 2 * HOUR, pos=(40.0, -105.3))
    report(st, PHONE, tz="Europe/Lisbon", at=NOON - HOUR, pos=LISBON)
    assert place(NOON, st)["label"] == "near Lisbon"
    report(st, DESK, tz="America/Denver", at=NOON - 60, pos=(40.0, -105.3))
    assert place(NOON, st)["label"] == "Pine Hollow"


def test_the_zone_table_ships_with_tacitus(monkeypatch):
    monkeypatch.setattr(K, "_tab_dirs", lambda: [])  # a machine with no tzdata of its own
    K.zones.cache_clear()
    try:
        assert K.zones()["Europe/Lisbon"][:2] == pytest.approx((38.717, -9.133), abs=.01)
        assert len(K.zones()) > 300
    finally:
        K.zones.cache_clear()


def test_follow_off_stops_the_reports_and_deletes_what_was_kept(private):
    K.note_place(PHONE, 38.72, -9.14, "Europe/Lisbon", now=NOON)
    K.set_trip(38.72, -9.14, "Europe/Lisbon", now=NOON)
    out = K.save({"follow": False})
    assert out["follow"] is False and out["devices"] == {} and out["trip"] is None
    raw = json.loads((private / K.STATE_FILE).read_text())
    assert "devices" not in raw and "trip" not in raw and raw["follow"] is False
    assert K.note_zone(K.device_state(), PHONE, "Europe/Lisbon", NOON + 60) is False
    assert K.wants_place(K.device_state(), PHONE, "Europe/Lisbon", NOON + 60) is False
    with pytest.raises(ValueError):
        K.note_place(PHONE, 38.72, -9.14, "Europe/Lisbon", now=NOON + 60)
    assert K.save({"follow": True})["follow"] is True
    with pytest.raises(ValueError):
        K.save({"follow": "yes"})


def test_weather_off_stops_the_reports_and_deletes_what_was_kept(private):
    """The phone's zone and place serve the forecast alone: with weather
    off none is kept, none is asked for, and what was kept goes."""
    K.note_place(PHONE, 38.72, -9.14, "Europe/Lisbon", now=NOON)
    K.set_trip(38.72, -9.14, "Europe/Lisbon", now=NOON)
    assert K.load()["devices"] and K.load()["trip"]
    out = K.save({"weather": False})
    assert out["sky"] == "off" and out["devices"] == {} and out["trip"] is None and out["follow"] is True
    raw = json.loads((private / K.STATE_FILE).read_text())
    assert "devices" not in raw and "trip" not in raw
    assert K.note_zone(K.device_state(), PHONE, "Europe/Lisbon", NOON + 60) is False
    assert K.wants_place(K.device_state(), PHONE, "Europe/Lisbon", NOON + 60) is False
    with pytest.raises(ValueError):
        K.note_place(PHONE, 38.72, -9.14, "Europe/Lisbon", now=NOON + 60)
    assert K.load()["devices"] == {}
    kept = report(state("off"), PHONE, tz="Europe/Lisbon", at=NOON - 600, pos=LISBON)
    assert K.followed(kept, NOON) is None and K.following(kept, NOON, "America/Denver") == ""  # off: a report still on disk places nobody
    # a file from a version that kept the reports while off: the next read of Home deletes them
    old = {"sky": "off", "devices": {PHONE: {"tz": "Europe/Lisbon", "seen": NOON - 60, "pos": list(LISBON),
                                              "pos_at": NOON - 60, "pos_tz": "Europe/Lisbon"}},
           "trip": {"lat": 38.7, "lon": -9.1, "tz": "Europe/Lisbon", "at": NOON - 60}}
    (private / K.STATE_FILE).write_text(json.dumps(old))
    got = K.read(src_at(NOON, {}, device_zone="America/Denver"))
    assert got["sky"] == "off" and got["devices"] == {} and got["trip"] is None
    assert json.loads((private / K.STATE_FILE).read_text()) == {"sky": "off"}
    K.save({"weather": True})
    assert K.note_zone(K.device_state(), PHONE, "Europe/Lisbon", NOON + 120) is True  # on again: the reports too
    assert K.wants_place(K.device_state(), PHONE, "Europe/Lisbon", NOON + 120) is True


def test_the_store_keeps_eight_devices_at_most(private):
    for i in range(10):
        K.note_zone(K.device_state(), f"device{i:02d}abcdefgh", "America/Denver", NOON + i)
    assert sorted(K.load()["devices"]) == [f"device{i:02d}abcdefgh" for i in range(2, 10)]


# ── Home and the front end ───────────────────────────────────────────

def test_home_keeps_a_devices_zone_and_place_and_reads_home_again(private):
    class FE:
        cfg: dict = {}

        def __init__(self):
            self.changed = 0

        def home_changed(self):
            self.changed += 1
    fe = FE()
    home = H.Home(fe, clock=lambda: NOON, sources=lambda tz: F.sources(), background=False)
    home.follow_zone(PHONE, "Europe/Lisbon")
    assert fe.changed == 1 and home.wants_place(PHONE, "Europe/Lisbon") is True
    home.follow_zone(PHONE, "Europe/Lisbon")
    assert fe.changed == 1  # nothing new
    assert home.follow_here(PHONE, 38.72, -9.14, "Europe/Lisbon")["ok"] and fe.changed == 2
    assert home.wants_place(PHONE, "Europe/Lisbon") is False


from test_web_frontend import make, owner  # noqa: E402


class FollowHome:
    def __init__(self):
        self.zones, self.places, self.heres = [], [], []

    def payload(self, tz="", checkin=False, full=""):
        return {"heading": "Nothing waits for you.", "forecast": {"line": "", "ask": ""}}  # weather on, no line yet

    def here(self, lat, lon, tz=""):
        self.heres.append((lat, lon, tz))
        return {"ok": True, "said": "Tacitus uses this place until you are back."}

    def follow_zone(self, device, tz):
        self.zones.append((device, tz))

    def wants_place(self, device, tz):
        return True

    def follow_here(self, device, lat, lon, tz=""):
        self.places.append((device, lat, lon, tz))
        return {"ok": True}

    def tick(self):
        return {}


class Devices:
    """A relay's paired devices, by id."""

    def __init__(self, devices: dict):
        self.store = self
        self.devices = devices

    def device_by_id(self, device):
        return self.devices.get(device)

    def stop(self):
        pass


@pytest.fixture
def served(tmp_path):
    f = make(tmp_path)
    f.home = FollowHome()
    f.relay = Devices({"0000000000000a01": {"origin": "own", "pending": False},
                       "0000000000000b01": {"origin": "relay", "pending": False},
                       "0000000000000c01": {"origin": "hosted", "pending": False}})
    f.start()
    yield f
    f.stop()


def test_only_the_owners_own_devices_report_where_they_are(served):
    body = {"lat": 38.7, "lon": -9.1, "tz": "Europe/Lisbon", "auto": True, "dev": PHONE}
    status, _h, raw = owner(served, "GET", f"/api/home?tz=Europe/Lisbon&dev={PHONE}")
    assert status == 200 and json.loads(raw)["forecast"] == {"line": "", "ask": "", "want": True}  # his own web chat
    assert served.home.zones == [(PHONE, "Europe/Lisbon")]
    assert owner(served, "POST", "/api/home/here", body)[0] == 200
    own = {"X-Tacitus-Relay": "0000000000000a01", "X-Tacitus-Relay-Cards": "allow"}
    assert owner(served, "POST", "/api/home/here", body, own)[0] == 200  # a phone of his at "all"
    for headers in ({"X-Tacitus-Relay": "0000000000000b01", "X-Tacitus-Relay-Cards": "deny"},  # below "all"
                    {"X-Tacitus-Relay": "0000000000000c01", "X-Tacitus-Relay-Cards": "allow"},  # a computer handed off
                    {"X-Tacitus-Relay": "0000000000000a01"}):  # its relay did not say it may
        assert owner(served, "POST", "/api/home/here", body, headers)[0] == 403
        status, _h, raw = owner(served, "GET", f"/api/home?tz=Europe/Lisbon&dev={PHONE}", None, headers)
        assert status == 200 and "want" not in json.loads(raw)["forecast"]
    assert served.home.places == [(PHONE, 38.7, -9.1, "Europe/Lisbon")] * 2 and len(served.home.zones) == 1
    manual = {"lat": 38.72, "lon": -9.14, "tz": "Europe/Lisbon"}
    assert owner(served, "POST", "/api/home/here", manual, {"X-Tacitus-Relay": "0000000000000b01"})[0] == 200
    assert served.home.heres == [(38.72, -9.14, "Europe/Lisbon")]  # "Where am I?" as before
    assert owner(served, "POST", "/api/home/here", {**body, "dev": 5})[0] == 400
    served.home.payload = lambda tz="", checkin=False, full="": {"heading": "Nothing waits for you.", "forecast": None}
    status, _h, raw = owner(served, "GET", f"/api/home?tz=Europe/Lisbon&dev={PHONE}")
    assert status == 200 and json.loads(raw)["forecast"] is None  # weather off: the phone is not asked where it is


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
