"""The project rooms as the web app shows them (docs/webchat.md, Home beside
the conversation): each room's project (preprocessor/web_rooms.projects),
the room a new topic's words name at the pack's threshold (web_rooms.hint),
the project each Home item is filed under (home_screen._filed), and the
bot's wiring of both hooks. Made-up data only."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "preprocessor"))

from preprocessor import web_rooms as rooms  # noqa: E402


class _Conn:
    def __init__(self, rows):
        self.rows, self.closed = rows, False

    def execute(self, sql):
        return [{"id": i, "name": n} for i, n in self.rows]

    def close(self):
        self.closed = True


class _Store:
    def __init__(self, hits, names):
        self.hits, self.conn = hits, _Conn(names)

    def match_projects(self, text):
        return [dict(h) for h in self.hits]

    def _get_db(self):
        return self.conn


class _Rooms:
    def __init__(self, bound):
        self.bound = bound

    def rooms(self):
        return dict(self.bound)


def _use(monkeypatch, *, bound, hits=(), names=(("ocean-paper", "Ocean paper"),)):
    store = _Store([dict(h) for h in hits], list(names))
    monkeypatch.setattr(rooms, "_modules", lambda: (_Rooms(bound), store))
    return store


def test_each_project_room_names_its_project_by_the_store(monkeypatch):
    store = _use(monkeypatch, bound={"ocean-paper": {"channel": "r1", "room": "ea-ocean-paper"},
                                     "lab-move": {"channel": "r2", "room": "ea-lab-move"}})
    assert rooms.projects() == {"r1": {"id": "ocean-paper", "name": "Ocean paper", "status": "active", "domain": ""},
                                "r2": {"id": "lab-move", "name": "lab-move", "status": "active", "domain": ""}}  # a project the store lacks: its id
    assert store.conn.closed
    _use(monkeypatch, bound={})
    assert rooms.projects() == {}
    monkeypatch.setattr(rooms, "_modules", lambda: 1 / 0)
    assert rooms.projects() == {}


def test_a_hint_takes_the_pack_threshold_and_a_room(monkeypatch):
    bound = {"ocean-paper": {"channel": "r1", "room": "ea-ocean-paper"}}
    _use(monkeypatch, bound=bound, hits=[{"id": "ocean-paper", "score": 3}])
    assert rooms.hint("where does the ocean paper stand") == {"channel": "r1", "project": "ocean-paper",
                                                              "name": "Ocean paper"}
    _use(monkeypatch, bound=bound, hits=[{"id": "ocean-paper", "score": 2}])  # a weak match brings no pack, no hint
    assert rooms.hint("ocean") is None
    _use(monkeypatch, bound=bound, hits=[{"id": "lab-move", "score": 5}])  # a project with no room
    assert rooms.hint("the lab move") is None
    _use(monkeypatch, bound=bound)
    assert rooms.hint("lunch") is None
    assert rooms.PACK_FLOOR == 3
    pack = (ROOT / "preprocessor" / "chatbot" / "turn_prompt.py").read_text()
    assert 'hits[0]["score"] < 3' in pack  # the bot's own pack threshold (_project_pack_for), which PACK_FLOOR repeats
    bot = (ROOT / "ea-chat-bot.py").read_text()
    assert "_web.room_projects, _web.project_hint = _web_rooms.projects, _web_rooms.hint" in bot


def test_each_home_item_takes_the_project_its_row_or_thread_is_filed_under(monkeypatch):
    import home_screen as H
    import web_requests as wr
    asked = []

    def projects(ids, convs, db):
        asked.append((ids, convs))
        return {"L1": "Ocean paper"}, {"C2": "Lab move"}
    monkeypatch.setattr(wr, "_projects", projects)
    out = [{"id": "a", "_lid": "L1"}, {"id": "b", "_conv": "C2"}, {"id": "c", "_lid": "L9"},
           {"id": "d", "_lid": "L1", "project": "Kept"}, {"id": "e"}]
    H._filed(out)
    assert [x.get("project") for x in out] == ["Ocean paper", "Lab move", None, "Kept", None]
    assert asked == [(["L1", "L9"], ["C2"])]
    monkeypatch.setattr(wr, "_projects", lambda *a: 1 / 0)
    again = [{"id": "a", "_lid": "L1"}]
    H._filed(again)
    assert "project" not in again[0]
