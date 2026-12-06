"""The insights at the top of Home (preprocessor/home_insight.py,
docs/webchat.md, Home, the greeting): a pattern in the owner's own work,
counted in code from the ledger, said at the owner's push level, shown once
a day at most. Every ledger here is made up, in memory; every clock is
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
    return {c["kind"]: {k: v for k, v in c.items() if k not in ("lead", "kind", "_key")}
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
    # one fewer close is no pattern; an important close today is not "all small"
    assert "split_today" not in kinds(b.history(now=at(WED, 12, 30)), {big})
    b.close(b.big(NOW - 86400), at(WED, 15))
    assert "split_today" not in kinds(b.history(), {big})
    # nothing important open on Home: nothing to say
    assert "split_today" not in kinds(h, set())


def test_important_done_when_the_important_ones_closed_today_and_only_small_ones_wait():
    b = Book()
    b.close(b.big(NOW - 3 * 86400), at(WED, 10))
    b.close(b.big(NOW - 3 * 86400), at(WED, 11))
    left = b.small(NOW - 86400)
    other = b.big(NOW - 86400)
    h = b.history()
    assert kinds(h, {left})["important_done"] == {"important_closed": 2}
    assert "important_done" not in kinds(h, {left, other})
    assert "important_done" not in kinds(h, set())          # nothing left: the clear card says it


def test_passed_over_names_the_oldest_important_item_while_newer_small_ones_close():
    b = Book()
    old = b.row("let-1", NOW - 12 * 86400, "task", metadata={"letter": {"case": "lc-9"}})
    for i in range(I.PASSED_MIN):
        b.small(NOW - (10 - i * 0.5) * 86400, NOW - (9 - i * 0.5) * 86400)
    b.small(NOW - 20 * 86400, NOW - 86400)                     # older than it: not newer
    h = b.history()
    assert kinds(h, {old})["passed_over"] == {"what": "a letter", "days": 12, "closed_since": I.PASSED_MIN}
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
    assert kinds(h, set(), now=at(WED, 9))["streak"] == {"days": 3, "each_day": 1}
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


# ── the words at each push level ─────────────────────────────────────

LEADS = [
    {"lead": "insight", "kind": "split_today", "closed": 18, "important_left": 2},
    {"lead": "insight", "kind": "split_today", "closed": 7, "important_left": 1},
    {"lead": "insight", "kind": "important_done", "important_closed": 2},
    {"lead": "insight", "kind": "important_done", "important_closed": 1},
    {"lead": "insight", "kind": "passed_over", "what": "a review", "days": 12, "closed_since": 31},
    {"lead": "insight", "kind": "streak", "days": 3, "each_day": 1},
    {"lead": "insight", "kind": "faster_week", "days": 2, "usual_days": 6},
    {"lead": "insight", "kind": "admin_fast", "small_days": 1, "important_days": 9},
]
FACTS = {"part_of_day": "afternoon", "weekday": "Wednesday", "light": "ok", "overdue": 0, "left": 20,
         "done_today": 18, "mode": "normal", "first_look": False}
# No guilt and nothing about people: a push is about the work.
GUILT = ("should", "lazy", "behind", "fail", "disappoint", "again?", "only managed", "you never", "come on",
         "excuse", "people", "colleague")


@pytest.mark.parametrize("ld", LEADS, ids=lambda ld: f"{ld['kind']}-{list(ld.values())[2]}")
def test_each_kind_has_its_words_at_each_level_true_to_its_facts(ld):
    said = {}
    for level in I.LEVELS:
        f = {**FACTS, "lead": ld, "level": level}
        line = H.template(f, "facts", "k")
        said[level] = line
        assert line and not JARGON.search(line) and "\u2014" not in line and "\u2013" not in line, line
        assert len(line) <= H.GREETING_MAX, line
        assert H.checked_line(line, f) == line, line
        assert not any(w in line.lower() for w in GUILT), line
        assert "20" not in line, line                     # never the size of the list
    assert len(set(said.values())) == 3, said            # the level changes the words
    # after work a push reads as plain: the day is over
    eve = {**FACTS, "lead": ld, "level": "push", "shape": "evening", "part_of_day": "evening"}
    assert H.template(eve, "facts", "k") == H.template({**eve, "level": "plain"}, "facts", "k")


def test_the_lines_say_the_examples_the_owner_valued():
    def say(ld, level="plain"):
        return H.template({**FACTS, "lead": ld, "level": level}, "facts", "k")
    assert say(LEADS[0]) == "Everything closed today was small. The 2 important ones are still open."
    assert say(LEADS[7]) == "You close small items in about a day. Important ones wait about 9 days."
    assert say(LEADS[4], "push") == ("A review has waited 12 days while 31 newer items closed. It is the one that "
                                     "matters today; the rest can wait.")
    assert say(LEADS[0], "gentle") == ("Today went to small things, and that is all right. The 2 important ones "
                                       "wait for you.")


def test_a_model_line_must_hold_the_insights_counts():
    f = {**FACTS, "lead": LEADS[0], "level": "plain"}
    for ok in ("All 18 things you closed today were small; 2 important ones wait.",
               "The 2 important ones are still open after a day of small things."):
        assert H.checked_line(ok, f) == ok, ok
    for bad in ("The 3 important ones are still open.", "You closed 17 small things today.",
                "20 things are left, 2 of them important.", "Only a few important ones are left."):
        assert H.checked_line(bad, f) == "", bad
    p = {**FACTS, "lead": LEADS[4], "level": "plain"}
    assert H.checked_line("A review has waited 12 days while 31 newer items closed.", p)
    assert not H.checked_line("A review has waited 12 days while 40 newer items closed.", p)
    s = {**FACTS, "lead": LEADS[5], "level": "plain"}
    assert H.checked_line("3 days running, you closed an important item.", s)
    assert not H.checked_line("4 days running, you closed an important item.", s)


def test_the_prompt_carries_the_level_and_never_a_title():
    f = {**FACTS, "lead": LEADS[4], "level": "push"}
    prompt = H.greeting_prompt(f, "breezy", [], [])
    assert I.LEVEL_WORDS["push"] in prompt
    assert "A review has waited 12 days while 31 newer items closed." in prompt   # the plain point
    assert "Never blame him or anyone else." in prompt
    assert json.dumps(H.writer_facts(f), sort_keys=True) in prompt
    assert I.LEVEL_WORDS["gentle"] in H.greeting_prompt({**f, "level": "gentle"}, "dry", [], [])
    late = {**f, "shape": "evening", "when": "tonight", "back": "for the morning"}
    assert I.LEVEL_WORDS["plain"] in H.greeting_prompt(late, "breezy", [], [])   # no push after work
    # every lead carries the level now; a lead that is no insight gets no insight words
    other = H.greeting_prompt({**FACTS, "lead": {"lead": "first", "what": "a reply"}, "level": "gentle"},
                              "breezy", [], [])
    assert I.LEVEL_WORDS["gentle"] in other and "pattern in the owner's own work" not in other


# ── once a day, never the same kind two days running ─────────────────

def test_fresh_shows_one_insight_a_day_and_rests_each_kind():
    a = {"lead": "insight", "kind": "split_today", "_key": "k1"}
    b = {"lead": "insight", "kind": "passed_over", "_key": "k2"}
    day = WED
    # nothing said yet: both may show
    assert I.fresh([a, b], [], today=day, visit_start=NOW) == [a, b]
    said = I.noted([], day=day, key="k1", kind="split_today", at=NOW)
    assert I.noted(said, day=day, key="k1", kind="split_today", at=NOW + 60) is None
    # the same visit: only that one goes on showing
    assert I.fresh([a, b], said, today=day, visit_start=NOW - 60) == [a]
    # a later visit the same day: none
    assert I.fresh([a, b], said, today=day, visit_start=NOW + 3600) == []
    # the next day: never the same kind two days running, another kind may show
    nxt = day + timedelta(days=1)
    assert I.fresh([a, b], said, today=nxt, visit_start=NOW + 86400) == [b]
    assert I.fresh([a], said, today=day + timedelta(days=2), visit_start=NOW) == [a]
    # a passed-over item rests a week
    said = I.noted([], day=day, key="k2", kind="passed_over", at=NOW)
    assert I.fresh([b], said, today=day + timedelta(days=6), visit_start=NOW) == []
    assert I.fresh([b], said, today=day + timedelta(days=7), visit_start=NOW) == [b]
    assert len(I.noted([[day.isoformat(), str(i), "streak", NOW] for i in range(40)], day=nxt, key="x",
                       kind="streak", at=NOW)) == I.SAID_MAX


# ── on Home ──────────────────────────────────────────────────────────

def split_book(listed_big: str = "deadline-w1") -> Book:
    """A day of small closes, with the fixture's workshop review (listed on
    Home as deadline-w1) the important item still open."""
    b = Book()
    b.row(listed_big, NOW - 4 * 86400, "deadline", deadline="2026-12-03", priority="high")
    for i in range(6):
        b.small(at(WED, 6), at(WED, 8 + i))
    return b


def home_src(hour: int = 13, minute: int = 10, *, state: str = "normal", level: str = "plain",
             book: Book | None = None, said=None, tone: str = "breezy") -> H.Sources:
    with F.on(WED):
        src = F.sources(state)
        src.cases = []
        F.work_hours(src)
    src.now = at(WED, hour, minute)
    src.checkin = {"prev": at(WED, 8, 12), "last": src.now}
    src.tone, src.level = tone, level
    src.history = (book or split_book()).history(now=src.now)
    src.insight_said = list(said or [])
    return src


def test_an_insight_leads_after_what_is_due_and_before_the_rest():
    src = home_src()
    with F.on(WED):
        p = H.build(src)
    assert p["facts"]["lead"] == {"lead": "insight", "kind": "split_today", "closed": 6, "important_left": 1}
    assert p["greeting"]["text"] == "Everything closed today was small. The important one is still open."
    assert p["facts"]["insight"]["kind"] == "split_today" and p["facts"]["insight"]["key"]
    say = H.writer_facts(p["facts"])
    assert "insight" not in json.dumps({k: v for k, v in say.items() if k != "lead"}) and "_key" not in say
    # the push level changes the words, never the fact
    with F.on(WED):
        push = H.build(home_src(level="push"))
    assert push["facts"]["lead"] == p["facts"]["lead"]
    assert push["greeting"]["text"].endswith("The important one is next; the rest can wait.")
    # something due today still comes first
    due = home_src()
    due.rows["deadline-w1"]["deadline"] = WED.isoformat()
    due.briefing["today_top"][0]["title"] = f"Due {WED.isoformat()}: Send the workshop review"
    with F.on(WED):
        assert H.build(due)["facts"]["lead"]["lead"] == "due"


def test_no_insight_on_a_trip_or_a_vacation_or_without_the_history():
    for state in ("travel", "vacation"):
        with F.on(WED):
            assert H.build(home_src(state=state))["facts"]["lead"]["lead"] == "away"
    src = home_src()
    src.history = None
    with F.on(WED):
        assert H.build(src)["facts"]["lead"]["lead"] != "insight"


def test_home_shows_an_insight_once_a_day_and_records_it(monkeypatch):
    class Store:
        def __init__(self):
            self.meta = {}

        def home_get(self, name):
            return dict(self.meta.get(name) or {})

        def home_set(self, name, value):
            self.meta[name] = dict(value)

    class FE:
        def __init__(self):
            self.store, self.cfg, self.changed = Store(), {}, 0

        def home_changed(self):
            self.changed += 1
    now = [at(WED, 13, 10)]
    fe = FE()
    book = split_book()

    def sources(tz):
        src = home_src(book=book)
        src.now = now[0]
        src.checkin = fe.store.home_get("checkin")
        src.history = book.history(now=now[0])
        return src
    home = H.Home(fe, clock=lambda: now[0], sources=sources, background=False)
    with F.on(WED):
        first = home.payload(F.ZONE_NAME, checkin=True)
        assert first["facts"]["lead"]["kind"] == "split_today"
        said = fe.store.meta[H.INSIGHT_STATE]["said"]
        assert [x[:3] for x in said] == [[WED.isoformat(), first["facts"]["insight"]["key"], "split_today"]]
        now[0] += 600                                   # the same visit: the same insight
        assert home.payload(F.ZONE_NAME)["facts"]["lead"]["lead"] == "insight"
        now[0] += H.VISIT_GAP_S + 60                    # a later visit today: no insight
        assert home.payload(F.ZONE_NAME, checkin=True)["facts"]["lead"]["lead"] != "insight"
    assert len(fe.store.meta[H.INSIGHT_STATE]["said"]) == 1
    # the tick's own look records nothing
    with F.on(WED):
        home.payload()
    assert len(fe.store.meta[H.INSIGHT_STATE]["said"]) == 1


def test_the_greeting_key_and_the_vote_carry_the_level():
    with F.on(WED):
        p = H.build(home_src())
        q = H.build(home_src(level="gentle"))
    assert H.Home._greeting_key(p) != H.Home._greeting_key(q)


def test_home_reads_the_history_at_most_every_few_minutes(monkeypatch):
    calls = []
    monkeypatch.setattr(I, "load", lambda now, owner_signals=frozenset(): calls.append(now) or I.History(at=now))

    class FE:
        cfg: dict = {}
    home = H.Home(FE(), clock=lambda: NOW, sources=lambda tz: H.Sources(now=NOW, zone=Z), background=False)
    assert home.history(NOW).at == NOW
    assert home.history(NOW + 60).at == NOW
    assert home.history(NOW + H.HISTORY_EVERY_S + 1).at == NOW + H.HISTORY_EVERY_S + 1
    assert len(calls) == 2
    # a read that fails keeps the last one
    monkeypatch.setattr(I, "load", lambda now, owner_signals=frozenset(): None)
    assert home.history(NOW + 3 * H.HISTORY_EVERY_S).at == NOW + H.HISTORY_EVERY_S + 1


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


def test_a_verb_of_doing_counts_only_right_after_its_noun():
    f = {"lead": {"lead": "news", "since": "Since 9:40", "closed": 3, "drafted": 0}, "part_of_day": "afternoon"}
    assert H.checked_line("Since 9:40, 3 items were closed by Tacitus.", f)
    # "3 things left to get done" counts what is left, not what got done
    assert H.checked_line("Since 9:40, 3 things left to get done.", f) == ""
