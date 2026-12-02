"""A room for a new project on Home (preprocessor/room_offers.py, docs/webchat.md,
A room for a new project): which projects Home asks about, the item it lists
("New project", its name, "Open a room for it?"), Open a room through the
bot's hook, Not now with its Undo and then for good, no deeper briefing and
no model, and no offer where the install opens no rooms. Made-up projects
and a pinned clock only."""
from __future__ import annotations

import json
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "tests"))

import home_fixtures as F  # noqa: E402
import home_items as I  # noqa: E402
import home_screen as H  # noqa: E402
import preferences as P  # noqa: E402
import project_store as PS  # noqa: E402
import room_offers as R  # noqa: E402
from plain_words import JARGON  # noqa: E402
from test_home_items import FakeFE  # noqa: E402

DAY = 86400
NOW = datetime(2026, 11, 30, 20, 10, tzinfo=timezone.utc).timestamp()   # a Monday, 1:10 PM in Denver


def stamp(days_ago: float) -> str:
    """A store's created_at, `days_ago` days before NOW."""
    return datetime.fromtimestamp(NOW - days_ago * DAY, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def project(pid: str, days_ago: float = 1, **over) -> dict:
    """One row as room_offers.recent reads it."""
    return {"id": pid, "name": pid.replace("-", " ").capitalize(), "status": "active", "horizon": "project",
            "parent": None, "parent_status": None, "created": stamp(days_ago), "room": False, **over}


@pytest.fixture(autouse=True)
def settings(tmp_path, monkeypatch):
    """A scratch preferences store, so a setting reads its code default."""
    path = tmp_path / "config" / "preferences.json"
    path.parent.mkdir()
    monkeypatch.setattr(P, "PREFS_FILE", path)
    monkeypatch.setattr(P, "STAGED_FILE", tmp_path / "staged.jsonl")
    monkeypatch.setattr(P, "_is_owner", lambda: False)
    P._SETTINGS_CACHE.clear()
    yield path
    P._SETTINGS_CACHE.clear()


@pytest.fixture(autouse=True)
def no_deeper(monkeypatch):
    """No deeper briefing may start for a room's offer: its module fails
    the test if it is asked anything."""
    class Never:
        def __getattr__(self, name):
            raise AssertionError(f"home_deeper.{name} was asked for a room's offer")
    monkeypatch.setattr(I, "_deeper_mod", lambda: Never())


def plain(text: str) -> None:
    assert not JARGON.search(text), text
    assert "\u2014" not in text and "\u2013" not in text, text


# ── which projects Home asks about ──────────────────────────────────

def test_a_new_active_project_with_no_room_is_offered_newest_first():
    got = R.offers([project("field-trial", 2), project("survey-paper", 0.1)], {}, NOW, days=14)
    assert [o["id"] for o in got] == ["survey-paper", "field-trial"]
    assert got[0]["name"] == "Survey paper"


@pytest.mark.parametrize("row", [
    project("lab-fleet", horizon="area"),
    project("research-lead", horizon="goal"),
    project("parked-idea", status="dormant"),
    project("old-grant", status="closed"),
    project("has-room", room=True),
    project("orphan-part", parent="gone-umbrella", parent_status=None),
    project("part-of-closed", parent="closed-umbrella", parent_status="closed"),
    project("too-old", days_ago=15),
    project("no-stamp", created=""),
    project("", name="Nameless"),
])
def test_what_is_not_new_work_without_a_room_is_not_offered(row):
    assert R.offers([row], {}, NOW, days=14) == []


def test_a_part_of_an_active_umbrella_is_offered():
    got = R.offers([project("site-visit", parent="field-trial", parent_status="active")], {}, NOW, days=14)
    assert [o["id"] for o in got] == ["site-visit"]


def test_the_window_holds_new_projects_and_lets_old_ones_rest():
    rows = [project("this-week", 6.9), project("last-month", 30), project("last-year", 400)]
    assert [o["id"] for o in R.offers(rows, {}, NOW, days=7)] == ["this-week"]
    assert [o["id"] for o in R.offers(rows, {}, NOW, days=60)] == ["this-week", "last-month"]
    assert R.offers(rows, {}, NOW, days=0) == []     # 0 asks about none


def test_not_now_is_kept_for_that_project_alone():
    rows = [project("field-trial"), project("survey-paper")]
    got = R.offers(rows, {"field-trial": NOW - 60}, NOW, days=14)
    assert [o["id"] for o in got] == ["survey-paper"]


def test_the_window_is_a_setting_with_its_code_default():
    assert P.code_default("home.room_offer_days") == R.OFFER_DAYS == R.offer_days()
    rows = [project("this-week", 6), project("last-month", 30)]
    assert [o["id"] for o in R.offers(rows, {}, NOW)] == ["this-week"]
    P.update(lambda d: P.set_setting(d, "home.room_offer_days", 45, provenance="owner"))
    assert R.offer_days() == 45
    assert [o["id"] for o in R.offers(rows, {}, NOW)] == ["this-week", "last-month"]


def test_recent_reads_the_store_and_the_room_registry_read_only(tmp_path):
    db = tmp_path / "state" / "obligations-ledger.db"
    conn = PS._get_db(db)
    for pid, days_ago, status, horizon, parent in (
            ("field-trial", 1, "active", "project", None), ("site-visit", 2, "active", "project", "field-trial"),
            ("lab-fleet", 3, "active", "area", None), ("survey-paper", 4, "active", "project", None),
            ("old-grant", 40, "active", "project", None)):
        conn.execute("INSERT INTO projects (id,name,domain,status,parent_id,created_at,updated_at,horizon) "
                     "VALUES (?,?,?,?,?,?,?,?)", (pid, pid.title(), "research", status, parent,
                                                  stamp(days_ago), stamp(days_ago), horizon))
    conn.commit()
    conn.close()
    registry = tmp_path / "config" / "ea-channels.json"
    registry.parent.mkdir(exist_ok=True)
    registry.write_text(json.dumps({"r1": {"kind": "project", "project": "survey-paper", "name": "ea-survey-paper",
                                           "archived": True},
                                    "r2": {"kind": "session", "session_id": "made-up", "name": "tmp-made"}}))
    before = db.stat().st_mtime_ns
    rows = R.recent(NOW, 14, db_path=db, registry=registry)
    assert [r["id"] for r in rows] == ["field-trial", "site-visit", "lab-fleet", "survey-paper"]
    by = {r["id"]: r for r in rows}
    assert by["site-visit"]["parent"] == "field-trial" and by["site-visit"]["parent_status"] == "active"
    assert by["survey-paper"]["room"] is True and by["field-trial"]["room"] is False   # an archived room counts
    assert [o["id"] for o in R.offers(rows, {}, NOW, days=14)] == ["field-trial", "site-visit"]
    assert db.stat().st_mtime_ns == before
    assert R.recent(NOW, 0, db_path=db, registry=registry) == []
    empty = tmp_path / "empty.db"
    sqlite3.connect(empty).close()
    assert R.recent(NOW, 14, db_path=empty, registry=registry) == []   # a store with no projects yet
    assert R.recent(NOW, 14, db_path=tmp_path / "none.db", registry=registry) == []   # no store at all
    assert not (tmp_path / "none.db").exists()


# ── the item on Home ────────────────────────────────────────────────

class Rooms:
    """The bot's Hooks.room, and the room registry it writes: a project
    whose room opened reads `room` True from then on."""

    def __init__(self):
        self.opened: list[str] = []

    def __call__(self, pid):
        self.opened.append(pid)
        return {"ok": True, "said": f"Opened a room for {pid.title()}. It is in your list of rooms."}


def sources_with(rows, rooms=None, state: str = "normal", one_list: bool = True):
    def src(tz=""):
        got = F.sources(state)
        got.one_list = one_list
        opened = set(getattr(rooms, "opened", ()))
        got.projects = [dict(r, room=r.get("room") or r["id"] in opened) for r in rows]
        return got
    return src


def home(rows, *, rooms=None, clock=None, fe=None, state="normal", one_list=True):
    fe = fe or FakeFE()
    clock = clock or [F.at(13, 10)]
    made = sources_with(rows, rooms, state, one_list)

    def src(tz=""):
        got = made(tz)
        got.room_not_now = h.rooms_not_now()  # as Home.new_projects reads them
        return got
    h = H.Home(fe, clock=lambda: clock[0], sources=src, background=False)
    if rooms is not None:
        h.hooks.room = rooms
    return fe, h, clock


def made(days_ago: float = 0.2) -> list[dict]:
    """One project made a few hours ago in the fixtures' day."""
    return [project("harbor-survey", created=datetime.fromtimestamp(F.at(13, 10) - days_ago * DAY, timezone.utc)
                    .strftime("%Y-%m-%dT%H:%M:%SZ"), name="Harbor survey")]


def offer_of(p: dict) -> dict | None:
    return next((x for x in p["left"] if x["kind"] == "room"), None)


def test_home_lists_the_offer_with_its_two_buttons_on_the_row():
    _fe, h, _c = home(made(), rooms=Rooms())
    x = offer_of(h.payload())
    assert x is not None
    assert (x["ref"], x["label"], x["title"], x["detail"]) == \
        ("room:harbor-survey", "New project", "Harbor survey", "Open a room for it?")
    assert [(a["id"], a["label"]) for a in x["acts"]] == [("room", "Open a room"), ("not_now", "Not now")]
    assert x["urgency"] == "calm" and not x["fire"] and not [k for k in x if k.startswith("_")]
    it = h.item("room:harbor-survey")
    assert it["choices"] == [] and [a["id"] for a in it["acts"]] == ["room", "not_now"]
    assert it["deeper"] == {"state": "unavailable"} and "note" not in it
    b = it["brief"]
    assert b["what"] == "Harbor survey is a new project. It has no room yet."
    assert b["standing"] == ["It was added today.", "A room keeps the talk about one project in one place."]
    for text in [b["what"], b["next"], *b["standing"], x["label"], x["title"], x["detail"],
                 *[a["label"] for a in x["acts"]], I.NOT_NOW_SAID, I.ROOM_FAILED]:
        plain(text)
    assert h.deeper("room:harbor-survey") == {"ok": False, "state": "unavailable"}


def test_without_one_list_the_buttons_are_the_items_choices():
    _fe, h, _c = home(made(), rooms=Rooms(), one_list=False)
    x = offer_of(h.payload())
    assert "acts" not in x
    assert [c["id"] for c in h.item(x["ref"])["choices"]] == ["room", "not_now"]


def test_a_long_name_is_cut_on_a_word():
    long = "A made up programme on the careful survey of every harbor wall along a very long coast"
    _fe, h, _c = home([dict(made()[0], name=long)], rooms=Rooms())
    title = offer_of(h.payload())["title"]
    assert len(title) <= H.ROOM_NAME_MAX and title.endswith("…") and long.startswith(title[:-1])


def test_open_a_room_runs_the_bots_hook_once_and_the_offer_goes(monkeypatch):
    rooms = Rooms()
    fe, h, _c = home(made(), rooms=rooms)
    acts: list = []
    monkeypatch.setattr(I, "_work_record", lambda: type("W", (), {
        "enabled": staticmethod(lambda: True), "item": staticmethod(lambda **k: dict(k)),
        "act": staticmethod(lambda surface, choice, item, **f: acts.append((surface, choice, f)))})())
    seen = fe.changed
    out, after = h.act("room:harbor-survey", "room", "", h.item("room:harbor-survey")["version"])
    assert out == {"ok": True, "said": "Opened a room for Harbor-Survey. It is in your list of rooms.",
                   "gone": True} and after is None
    assert rooms.opened == ["harbor-survey"] and fe.changed > seen
    assert offer_of(h.payload()) is None
    again, _ = h.act("room:harbor-survey", "room")
    assert again == {"ok": False, "said": I.GONE} and rooms.opened == ["harbor-survey"]
    assert acts == [("home", "room", {"home_ref": "room:harbor-survey", "item_kind": "room", "step": False,
                                      "project": "harbor-survey"})]


def test_open_a_room_the_bot_refuses_keeps_the_offer():
    _fe, h, _c = home(made(), rooms=lambda pid: {"ok": False, "said": ""})
    out, _ = h.act("room:harbor-survey", "room")
    assert out == {"ok": False, "said": I.ROOM_FAILED}
    assert offer_of(h.payload()) is not None
    _fe, h, _c = home(made())   # no bot behind Home
    assert h.act("room:harbor-survey", "room")[0] == {"ok": False, "said": "Tacitus cannot do that from here."}


def test_not_now_waits_for_its_undo_then_home_asks_no_more():
    rooms = Rooms()
    fe, h, clock = home(made(), rooms=rooms)
    out, _ = h.act("room:harbor-survey", "not_now", "", h.item("room:harbor-survey")["version"])
    assert out["ok"] and out["said"] == I.NOT_NOW_SAID and out["undo"]
    assert offer_of(h.payload()) is None                    # off Home at once
    assert h.undo(out["undo"])["ok"]
    assert offer_of(h.payload()) is not None and h.rooms_not_now() == {}   # undone in time: nothing kept
    out, _ = h.act("room:harbor-survey", "not_now")
    clock[0] += I.UNDO_S
    assert h.acts.commit_due() == [{"op": "not_now", "id": "room:harbor-survey", "ok": True}]
    assert set(h.rooms_not_now()) == {"harbor-survey"}
    assert rooms.opened == []
    # a later read, on any device, and a new Home over the same store: still gone
    _fe2, h2, _c2 = home(made(), rooms=rooms, fe=fe, clock=clock)
    assert offer_of(h2.payload()) is None and h2.item("room:harbor-survey") is None
    clock[0] += 30 * DAY
    assert offer_of(h2.payload()) is None


def test_not_now_is_not_written_for_a_project_whose_room_came_meanwhile():
    rooms = Rooms()
    _fe, h, clock = home(made(), rooms=rooms)
    out, _ = h.act("room:harbor-survey", "not_now")
    rooms.opened.append("harbor-survey")       # the chat command opened it in the window
    clock[0] += I.UNDO_S
    assert h.acts.commit_due() == [{"op": "not_now", "id": "", "ok": False, "why": "gone"}]
    assert h.rooms_not_now() == {}


def test_after_work_the_offer_stays_on_the_short_list():
    with F.on(F.fixture_day()):
        _fe, h, _c = home(made(), rooms=Rooms(), state="evening")
        p = h.payload()
    assert p["shape"] == "evening" and offer_of(p) is not None


def test_home_reads_new_projects_only_where_the_install_opens_rooms(monkeypatch):
    asked: list = []
    monkeypatch.setattr(R, "recent", lambda now, days=None, **kw: asked.append(now) or made())
    for rooms_on, want in ((False, []), (True, ["harbor-survey"])):
        fe = FakeFE()
        fe.rooms_on = lambda on=rooms_on: on
        h = H.Home(fe, clock=lambda: NOW, sources=lambda tz: F.sources(), background=False)
        h.room_not_now("survey-paper")
        src = F.sources()
        h.new_projects(src)
        assert [p["id"] for p in src.projects] == want, rooms_on
        assert set(src.room_not_now) == ({"survey-paper"} if rooms_on else set())
    assert len(asked) == 1     # the assistant mode reads nothing


def test_the_offer_rule_never_asks_a_model_and_runs_in_code():
    src = (REPO / "preprocessor" / "room_offers.py").read_text()
    for word in ("remote_llm", "hosted_text", "local_call", "anthropic", "openai"):
        assert word not in src, word


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
