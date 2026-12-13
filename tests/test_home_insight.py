"""This week's patterns (preprocessor/home_insight.py, docs/webchat.md,
This week): a pattern in the owner's own work, counted in code from the
ledger, said plainly on Settings, This week, naming its item where it is
about one. Every ledger here is made up, in memory; every clock is
pinned."""
from __future__ import annotations

import json
import sqlite3
import sys
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "tests"))

import cases as CS  # noqa: E402
import closure as C  # noqa: E402
import home_fixtures as F  # noqa: E402
import home_insight as I  # noqa: E402
import home_screen as H  # noqa: E402
import ledger as L  # noqa: E402
import project_store as P  # noqa: E402
from plain_words import JARGON  # noqa: E402

Z = F.ZONE
WED = date(2026, 12, 2)
OWNER = H.OWNER_SIGNALS


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    """Every setting at its code default, whatever a store holds."""
    monkeypatch.setattr(H, "_setting", lambda key, default: default)


def at(day: date, hour: int, minute: int = 0) -> float:
    return datetime.combine(day, dtime(hour, minute), Z).timestamp()


NOW = at(WED, 16)


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Book:
    """A made-up ledger in memory: rows, their close history, projects."""

    def __init__(self) -> None:
        self.conn = sqlite3.connect(":memory:")
        self.conn.executescript(L.SCHEMA)
        L.migrate(self.conn)
        C.ensure_schema(self.conn)
        P.ensure_schema(self.conn)
        CS.ensure_schema(self.conn)
        self.n = 0

    def row(self, rid: str, created: float, kind: str = "response_needed", **fields) -> str:
        meta = fields.pop("metadata", {})
        self.conn.execute(
            "INSERT INTO ledger (id, type, status, created_at, updated_at, metadata, priority, from_email, "
            "deadline, parent_id) VALUES (?, ?, 'open', ?, ?, ?, ?, ?, ?, ?)",
            (rid, kind, iso(created), iso(created), json.dumps(meta), fields.get("priority"),
             fields.get("from_email"), fields.get("deadline"), fields.get("parent_id")))
        return rid

    def event(self, rid: str, ts: float, kind: str, signal: str = "", actor: str = "cli:test", tier: str = ""):
        self.conn.execute("INSERT INTO ledger_events (ts, entry_id, kind, tier, signal, actor) VALUES (?,?,?,?,?,?)",
                          (iso(ts), rid, kind, tier, signal, actor))
        if kind == "close":
            self.conn.execute("UPDATE ledger SET status='completed', closed_at=? WHERE id=?", (iso(ts), rid))
        else:
            self.conn.execute("UPDATE ledger SET status='open', closed_at=NULL WHERE id=?", (rid,))

    def close(self, rid: str, ts: float, signal: str = "user_replied_outlook", **kw):
        self.event(rid, ts, "close", signal=signal, **kw)

    def project(self, pid: str, *rows: str, horizon: str = "project"):
        self.conn.execute("INSERT OR IGNORE INTO projects (id, name, domain, status, horizon, created_at, updated_at) "
                          "VALUES (?, 'A project', 'research', 'active', ?, ?, ?)", (pid, horizon, iso(NOW), iso(NOW)))
        for r in rows:
            self.conn.execute("INSERT INTO project_ledger (project_id, ledger_id) VALUES (?, ?)", (pid, r))

    def small(self, created: float, closed: float | None = None) -> str:
        self.n += 1
        rid = self.row(f"small-{self.n}", created)
        if closed is not None:
            self.close(rid, closed)
        return rid

    def big(self, created: float, closed: float | None = None, kind: str = "task") -> str:
        self.n += 1
        rid = self.row(f"big-{self.n}", created, kind, priority="high")
        if closed is not None:
            self.close(rid, closed)
        return rid

    def history(self, now: float = NOW, vips=frozenset()) -> I.History:
        return I.read(self.conn, now=now, vips=vips, owner_signals=OWNER)


def kinds(h: I.History, open_ids, now: float = NOW) -> dict:
    return {c["kind"]: {k: v for k, v in c.items() if k not in ("kind", "id", "ids")}
            for c in I.candidates(h, now=now, zone=Z, open_ids=open_ids)}


# ── what is important ────────────────────────────────────────────────

def test_important_is_priority_vip_work_or_a_dated_project_item_and_never_age():
    imp = lambda row, **kw: I.important(row, **kw)  # noqa: E731
    assert imp({"id": "a", "type": "task", "priority": "high"}) == ("priority",)
    assert imp({"id": "a", "type": "task", "priority": "Urgent "}) == ("priority",)
    assert imp({"id": "a", "type": "task", "priority": "normal"}) == ()
    assert imp({"id": "a", "type": "response_needed", "from_email": "Chair@Example.org"},
               vips={"chair@example.org"}) == ("vip",)
    assert imp({"id": "a", "type": "task", "parent_id": "item-1"}) == ("work",)
    assert imp({"id": "a", "type": "task", "metadata": json.dumps({"letter": {"case": "lc-1"}})}) == ("work",)
    assert imp({"id": "a", "type": "task"}, work={"a"}) == ("work",)
    # a date alone, or a project alone, is small; both together are important
    assert imp({"id": "a", "type": "deadline", "deadline": "2026-12-04"}) == ()
    assert imp({"id": "a", "type": "deadline"}, projects={"a"}) == ()          # no date of its own
    assert imp({"id": "a", "type": "task"}, projects={"a"}) == ()
    assert imp({"id": "a", "type": "deadline", "deadline": "2026-12-04"}, projects={"a"}) == ("dated_project",)
    # a meeting's date and a date others owe are not his commitments
    assert imp({"id": "a", "type": "scheduling", "deadline": "2026-12-04"}, projects={"a"}) == ()
    assert imp({"id": "a", "type": "waiting", "deadline": "2026-12-04"}, projects={"a"}) == ()
    assert imp({"id": "a", "type": "meeting", "deadline": "2026-12-04"}, projects={"a"}) == ()  # an alias
    # an old reply is still small: age is never a signal
    assert imp({"id": "a", "type": "response_needed", "created_at": "2026-01-01T00:00:00Z"}) == ()


def test_the_history_reads_projects_cases_and_vips_from_the_ledger():
    b = Book()
    b.row("d1", NOW - 3 * 86400, "deadline", deadline="2026-12-09")
    b.row("d2", NOW - 3 * 86400, "deadline", deadline="2026-12-09")
    b.project("p1", "d1")
    b.project("area", "d2", horizon="area")             # an area is not a project
    b.row("v1", NOW - 86400, from_email="dean@example.org")
    b.conn.execute("INSERT INTO cases (id, kind, title, status, opened, updated_at) VALUES "
                   "('lc-1', 'letter', 'A letter', 'open', ?, ?)", (iso(NOW - 5 * 86400), iso(NOW)))
    h = b.history(vips={"dean@example.org"})
    assert h.rows["d1"]["important"] == ("dated_project",)
    assert h.rows["d2"]["important"] == ()
    assert h.rows["v1"]["important"] == ("vip",)
    assert h.rows["case:lc-1"] == {"type": "case", "created": NOW - 5 * 86400, "important": ("work",),
                                   "what": "a letter"}


def test_a_close_counts_once_it_stands():
    b = Book()
    kept, undone, renewed, dup, lapsed, twice = (b.small(NOW - 86400) for _ in range(6))
    b.close(kept, NOW - 3600)
    b.close(undone, NOW - 7200)
    b.event(undone, NOW - 3600, "reopen", actor="user")          # the close was wrong
    b.close(renewed, NOW - 7200)
    b.event(renewed, NOW - 3600, "renew", actor="intake")      # a new message: the close stands
    b.close(dup, NOW - 3600, signal="duplicate_of")             # a repeat folded in: no item
    b.close(lapsed, NOW - 3600, signal="lapsed")                # nothing was done
    b.close(twice, NOW - 7200, signal="user_stated", actor="user")
    b.close(twice, NOW - 3600)
    h = b.history()
    got = sorted(c["id"] for c in h.closes)
    assert got == sorted([kept, renewed, twice, twice])
    assert {c["by"] for c in h.closes if c["id"] == twice} == {"you"}
    assert set(h.open) == {undone, renewed}
    # an earlier time reads the ledger as it was then
    then = b.history(now=NOW - 5000)
    assert sorted(c["id"] for c in then.closes) == sorted([undone, renewed, twice])
    assert kept in then.open


# ── each insight on a made-up ledger ─────────────────────────────────

def test_split_today_all_small_closes_with_the_important_still_open():
    b = Book()
    big = b.big(NOW - 2 * 86400)
    for i in range(I.SPLIT_MIN):
        b.small(NOW - 86400, at(WED, 9 + i))
    h = b.history()
    assert kinds(h, {big})["split_today"] == {"closed": I.SPLIT_MIN, "important_left": 1}
    assert next(c for c in I.candidates(h, now=NOW, zone=Z, open_ids={big}) if c["kind"] == "split_today")["ids"] == [big]
    # one fewer close is no pattern; an important close today is not "all small"
    assert "split_today" not in kinds(b.history(now=at(WED, 12, 30)), {big})
    b.close(b.big(NOW - 86400), at(WED, 15))
    assert "split_today" not in kinds(b.history(), {big})
    # nothing important open on Home: nothing to say
    assert "split_today" not in kinds(h, set())


def test_passed_over_names_the_oldest_important_item_while_newer_small_ones_close():
    b = Book()
    old = b.row("let-1", NOW - 12 * 86400, "task", metadata={"letter": {"case": "lc-9"}})
    for i in range(I.PASSED_MIN):
        b.small(NOW - (10 - i * 0.5) * 86400, NOW - (9 - i * 0.5) * 86400)
    b.small(NOW - 20 * 86400, NOW - 86400)                     # older than it: not newer
    h = b.history()
    assert kinds(h, {old})["passed_over"] == {"what": "a letter", "days": 12, "closed_since": I.PASSED_MIN}
    assert next(c for c in I.candidates(h, now=NOW, zone=Z, open_ids={old}) if c["kind"] == "passed_over")["id"] == old
    # not open long enough, or too few closed since: no pattern
    young = Book()
    y = young.big(NOW - 5 * 86400)
    for _ in range(20):
        young.small(NOW - 4 * 86400, NOW - 3 * 86400)
    assert "passed_over" not in kinds(young.history(), {y})
    few = Book()
    f = few.big(NOW - 12 * 86400)
    for _ in range(I.PASSED_MIN - 1):
        few.small(NOW - 10 * 86400, NOW - 9 * 86400)
    assert "passed_over" not in kinds(few.history(), {f})
    # only an item Home lists counts
    assert "passed_over" not in kinds(h, set())


def test_a_streak_counts_days_with_an_important_close_of_his_and_a_quiet_day_breaks_nothing():
    b = Book()
    mon, tue, fri = WED - timedelta(days=2), WED - timedelta(days=1), WED - timedelta(days=5)
    for d in (fri, mon, tue):
        b.close(b.big(at(d, 8) - 86400), at(d, 10), signal="user_replied_outlook")
        b.close(b.small(at(d, 8) - 86400), at(d, 9), signal="user_archived")
    # the weekend between had no close of his: it breaks nothing
    h = b.history(now=at(WED, 9))
    assert kinds(h, set(), now=at(WED, 9))["streak"] == {"days": 3}
    # a close Tacitus made alone is not his
    b2 = Book()
    for d in (fri, mon, tue):
        b2.close(b2.big(at(d, 8) - 86400), at(d, 10), signal="date_passed", actor="cli:intake")
    assert "streak" not in kinds(b2.history(), set())
    # a day of his with only small closes ends it
    b3 = Book()
    for d in (fri, mon):
        b3.close(b3.big(at(d, 8) - 86400), at(d, 10))
    b3.close(b3.small(at(tue, 8) - 86400), at(tue, 10))
    assert "streak" not in kinds(b3.history(), set())


def test_a_faster_week_against_the_five_before():
    b = Book()
    for i in range(I.FASTER_USUAL_MIN):
        b.big(NOW - (30 - i) * 86400, NOW - (25 - i) * 86400)    # five days each, usually
    for i in range(I.FASTER_RECENT_MIN):
        b.big(NOW - (4 - i) * 86400, NOW - (3 - i) * 86400)       # one day each this week
    assert kinds(b.history(), set())["faster_week"] == {"days": 1, "usual_days": 5}


def test_small_items_close_fast_while_important_ones_wait():
    b = Book()
    for i in range(I.PACE_SMALL_MIN):
        b.small(NOW - (10 - i * 0.5) * 86400, NOW - (10 - i * 0.5) * 86400 + 6 * 3600)
    for i in range(I.PACE_IMPORTANT_MIN - 1):
        b.big(NOW - (13 - i) * 86400, NOW - (6 - i) * 86400)      # seven days each
    still = b.big(NOW - 9 * 86400)                               # open nine days so far
    assert kinds(b.history(), {still})["admin_fast"] == {"small_days": 1, "important_days": 7}
    # with too few important items there is no pattern to name
    assert "admin_fast" not in kinds(b.history(), set())


# ── the words on This week ───────────────────────────────────────────

CANDS = [
    {"kind": "split_today", "closed": 18, "important_left": 2, "ids": ["a", "b"]},
    {"kind": "passed_over", "what": "a review", "days": 123, "closed_since": 518, "id": "c"},
    {"kind": "streak", "days": 3},
    {"kind": "faster_week", "days": 2, "usual_days": 6},
    {"kind": "admin_fast", "small_days": 1, "important_days": 9},
]
NAMES = {"a": "Budget memo", "b": "Lab safety form", "c": "Review of the workshop papers"}
# No nudge, no cheer, no guilt, nothing about people: the fact and its numbers.
COACHING = ("should", "lazy", "behind", "fail", "disappoint", "come on", "excuse", "people", "colleague",
            "well done", "keep", "matters", "can wait", "next", "start", "give your", "all right", "steady")


def test_each_pattern_is_one_plain_line_that_names_its_item():
    lines = I.week_lines(CANDS, NAMES)
    assert lines == [
        "18 items closed today, none of them important. Important and still open: Budget memo; Lab safety form.",
        "Review of the workshop papers has waited 123 days; 518 items made after it have closed.",
        "You closed an important item on each of the last 3 days you closed anything.",
        "Important items closed in about 2 days this week; usually they take about 6 days.",
        "Small items close in about a day; important ones wait about 9 days."]
    for line in lines:
        assert not JARGON.search(line) and "\u2014" not in line and "\u2013" not in line, line
        assert not any(w in line.lower() for w in COACHING), line


def test_a_pattern_about_an_item_with_no_name_is_not_shown():
    assert I.week_lines(CANDS[:2], {}) == []
    assert I.week_lines([CANDS[0]], {"b": "Lab safety form"}) == [  # the one with no name is a count
        "18 items closed today, none of them important. Important and still open: Lab safety form; and 1 more."]
    many = {"kind": "split_today", "closed": 6, "important_left": 5, "ids": list("vwxyz")}
    got = I.week_lines([many], {k: k.upper() for k in "vwxyz"})
    assert got == ["6 items closed today, none of them important. Important and still open: V; W; X; and 2 more."]


def test_this_week_names_the_passed_over_item_by_todays_words(monkeypatch):
    """Home.week: the patterns from the ledger, each item named as Today
    lists it (its row's id to its title)."""
    b = Book()
    b.row("deadline-w1", NOW - 12 * 86400, "deadline", deadline="2026-12-20", priority="high")
    for i in range(I.PASSED_MIN):
        b.small(NOW - (10 - i * 0.5) * 86400, NOW - (9 - i * 0.5) * 86400)
    monkeypatch.setattr(I, "load", lambda now, owner_signals=frozenset(): b.history(now=now))
    import closure_scorecard
    import user_tz
    monkeypatch.setattr(closure_scorecard, "_open_ledger", lambda: (_ for _ in ()).throw(OSError("none")))
    monkeypatch.setattr(user_tz, "zone", lambda: Z)

    class FE:
        cfg: dict = {}
        store = None

    def sources(tz):
        with F.on(WED):
            src = F.sources()
        src.cases = []
        src.now = NOW
        return src
    home = H.Home(FE(), clock=lambda: NOW, sources=sources, background=False)
    with F.on(WED):
        got = home.week()
    assert got["patterns"] == ["Send the workshop review has waited 12 days; 10 items made after it have closed."]


def test_the_live_history_reads_the_ledger_read_only(tmp_path, monkeypatch):
    """load(): the ledger file through the guarded read-only open, the VIP
    list from the install's config; nothing is written."""
    db = tmp_path / "ledger.db"
    conn = sqlite3.connect(db)
    conn.executescript(L.SCHEMA)
    L.migrate(conn)
    C.ensure_schema(conn)
    conn.execute("INSERT INTO ledger (id, type, status, created_at, updated_at, from_email) VALUES "
                 "('r1', 'response_needed', 'open', ?, ?, 'vip@example.org')", (iso(NOW - 86400), iso(NOW - 86400)))
    conn.commit()
    conn.close()
    monkeypatch.setattr(L, "DB_PATH", db)
    monkeypatch.setattr(I, "vip_senders", lambda: {"vip@example.org"})
    before = db.read_bytes()
    h = I.load(NOW)
    assert h.rows["r1"]["important"] == ("vip",) and "r1" in h.open
    assert db.read_bytes() == before
    monkeypatch.setattr(L, "DB_PATH", tmp_path / "missing.db")
    assert I.load(NOW) is None


def test_the_vip_list_is_read_from_the_install(tmp_path, monkeypatch):
    import owner_trust
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "vip_senders.txt").write_text("# who matters\nDean@Example.org\n\n")
    monkeypatch.setattr(owner_trust, "ea_dir", lambda: tmp_path)
    assert I.vip_senders() == {"dean@example.org"}
