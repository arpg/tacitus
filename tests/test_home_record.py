"""What Home lists, and what the owner does there, in the work record
(item_registry.shown_changes, home_screen.Home._record_shown,
home_items.Acts, item_work.outcomes; docs/ARCHITECTURE.md, The work
record).

Here: a `shown` record when an item appears, changes section, moves three
places or more, is still listed on a new day, or has been gone two looks
and a minute;
nothing when nothing changed (and no items built then); the day's bound;
a look whose reads failed; the state kept across a restart; the tick
never slowed or broken by it, and nothing written with the record off or
in a resident process; each choice on Home and an Undo recorded; the
outcomes join counting a choice and the ledger write behind it once,
taking an undone choice back, following a merged row, and naming what
followed; and one key rule for the registry and the record. Made-up data,
a pinned clock, a scratch private dir."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
import types
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "tests"))

import home_screen as H  # noqa: E402
import item_registry as R  # noqa: E402
import item_work as iw  # noqa: E402
import test_not_done_hold as T  # noqa: E402
import web_thread_state as wts  # noqa: E402


_real_enabled = iw.enabled


class Clock:
    def __init__(self, at):
        self.at = at

    def __call__(self):
        return self.at


@pytest.fixture
def store(tmp_path, monkeypatch):
    """An owner process with the record on, on a scratch private dir, its
    clock at the Home fixture's afternoon."""
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    (tmp_path / "ea").mkdir()
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setenv("EA_DIR", str(tmp_path / "ea"))
    monkeypatch.delenv(iw.PURPOSE_ENV, raising=False)
    monkeypatch.delenv("EA_RUN_ID", raising=False)
    clock = Clock(datetime.fromtimestamp(T.sources().now, timezone.utc))
    monkeypatch.setattr(iw, "_now", clock)
    monkeypatch.setattr(iw, "_zone", lambda: timezone.utc)
    monkeypatch.setattr(iw, "_owner", lambda: True)
    monkeypatch.setattr(iw, "enabled", lambda: True)
    monkeypatch.setattr(iw, "_ENV_SECRETS", None)
    for k in iw.COUNTS:
        iw.COUNTS[k] = 0
    return types.SimpleNamespace(base=priv / iw.DIRNAME, clock=clock)


def recs(base, kind=None) -> list[dict]:
    if not base.exists():
        return []
    return [r for _m, _o, r in iw.records(base) if kind is None or r.get("kind") == kind]


class _FE:
    """The web front end as Home uses it, with a store that keeps Home's records."""
    one_list = True
    owner_id = "owner"

    def __init__(self, kept=None):
        self.kept = kept if kept is not None else {}
        self.store = types.SimpleNamespace(home_get=lambda name: dict(self.kept.get(name) or {}),
                                           home_set=lambda name, value: self.kept.__setitem__(
                                               name, json.loads(json.dumps(value))))

    def home_changed(self):
        pass

    def dm_channel(self, user):
        return "dm"


def home(src, kept=None):
    return H.Home(_FE(kept), clock=lambda: src.now, sources=lambda tz: src, background=False)


def no_extras(src) -> dict:
    return {"cases": [], "merges": {}, "drafts": {}, "threads": {}}


# ── what changed since the last look (item_registry) ──────────────────

def _src(order, *, held=(), now=None):
    """The fixture's afternoon with Home's lists set by hand: the rows
    `task-<x>` for each x of `order` in Left for you, `held` in Open, not
    now."""
    src = T.sources()
    if now is not None:
        src.now = now
    for x in set(order) | set(held):
        src.rows[f"task-{x}"] = {"id": f"task-{x}", "type": "task", "status": "open", "description": f"Task {x}"}
    line = lambda x: {"id": f"item:task-{x}", "kind": "item", "_lid": f"task-{x}"}  # noqa: E731
    src.listed = {"shown": [line(x) for x in order], "held": [line(x) for x in held], "done": []}
    return src


def _changes(src, state, built=None):
    def extras(s):
        if built is not None:
            built.append(1)
        return no_extras(s)
    return [(p["key"], sec, rank, x["change"], x.get("was"))
            for p, sec, rank, x in R.shown_changes(src, state, extras=extras)]


def test_an_item_is_recorded_when_it_appears_moves_or_leaves_and_never_when_nothing_changed():
    state, built = {}, []
    got = _changes(_src("abcde"), state, built)
    assert got == [(f"row:task-{x}", "left", i, "new", None) for i, x in enumerate("abcde", 1)]
    assert _changes(_src("abcde"), state, built) == [] and len(built) == 1   # no items built for nothing
    # e jumps from fifth to first: a move of four; the others move one place each
    assert _changes(_src("eabcd"), state) == [("row:task-e", "left", 1, "rank", 5)]
    # a drift of one place a look is recorded once it reaches three
    assert _changes(_src("abecd"), state) == []
    assert _changes(_src("abced"), state) == [("row:task-e", "left", 4, "rank", 1)]
    assert _changes(_src("abcde"), state) == []
    # Not done moves d to Open, not now: one record, its old section named
    assert _changes(_src("abce", held="d"), state) == [("row:task-d", "held", 1, "moved", "left")]
    # c leaves: after two looks a minute apart, not one
    left = _src("abe", held="d")
    assert _changes(left, state) == []
    left.now += R.GONE_S
    assert _changes(left, state) == [("row:task-c", "left", None, "gone", None)]
    assert "row:task-c" not in state["items"]


def test_a_choice_hidden_for_its_undo_and_undone_records_nothing():
    state = {}
    _changes(_src("abc"), state)
    assert _changes(_src("ac"), state) == []           # b is hidden while its undo runs
    assert _changes(_src("abc"), state) == []          # undone before a second look
    assert state["items"]["row:task-b"]["miss"] == 0


def test_looks_seconds_apart_inside_the_undo_record_nothing():
    """Each ledger write brings a look within seconds: an item off Home at two
    of them and back after the Undo never left. One that stays off is recorded
    once, a minute after the first look without it, and an earlier absence
    does not count toward that minute."""
    state, t0 = {}, _src("abc").now
    _changes(_src("abc", now=t0), state)
    for at, order in ((2, "ac"), (4, "ac"), (35, "abc"), (50, "ac"), (70, "ac"), (109, "ac")):
        assert _changes(_src(order, now=t0 + at), state) == [], at
    assert _changes(_src("ac", now=t0 + 110), state) == [("row:task-b", "left", None, "gone", None)]
    assert _changes(_src("ac", now=t0 + 112), state) == []


def test_a_new_day_records_each_item_still_listed_once_and_a_failed_read_records_nothing():
    state = {}
    src = _src("ab")
    _changes(src, state)
    tomorrow = _src("ab", now=src.now + 86400)
    got = _changes(tomorrow, state)
    assert got == [("row:task-a", "left", 1, "day", None), ("row:task-b", "left", 2, "day", None)]
    assert _changes(tomorrow, state) == []
    broken = _src("", now=src.now + 86400)
    broken.rows = None                                 # the ledger read failed: it says nothing of what left
    before = json.dumps(state, sort_keys=True)
    assert _changes(broken, state) == [] and json.dumps(state, sort_keys=True) == before


def test_the_day_is_bounded(monkeypatch):
    monkeypatch.setattr(R, "SHOWN_DAY_MAX", 3)
    state = {}
    src = _src("abcde")
    assert len(_changes(src, state)) == 3 and state["dropped"] == 2 and state["day_count"] == 3
    assert _changes(_src("abcd"), state) == []        # the day is full: c's leaving is not written
    assert len(_changes(_src("abcd", now=src.now + 86400), state)) == 3     # a new day, a new bound


# ── the tick (home_screen) ────────────────────────────────────────────

def test_the_tick_records_what_home_lists_once_and_after_a_restart_nothing_again(store):
    src = T.sources()
    kept: dict = {}
    h = home(src, kept)
    h.tick()
    shown = recs(store.base, "shown")
    assert len(shown) == 11 and {r["surface"] for r in shown} == {"home"}
    assert {r["change"] for r in shown} == {"new"} and {r["section"] for r in shown} == {"left", "done"}
    first = next(r for r in shown if r["items"][0]["key"] == "row:task-s2")
    assert (first["section"], first["rank"], first["ref"]) == ("left", 6, "item:task-s2")
    assert first["items"][0]["rows"] == ["task-s2"] and first["purpose"] == "work" and first["task"] == "shown"
    h.tick()
    assert len(recs(store.base, "shown")) == 11
    T.hold(src, "task-s2", 0)                          # Not done: it moves to Open, not now
    h.tick()
    moved = recs(store.base, "shown")[-1]
    assert (moved["change"], moved["section"], moved["was"], moved["items"][0]["key"]) == \
        ("moved", "held", "left", "row:task-s2")
    again = home(src, kept)                            # the bot restarted: the store kept the last look
    again.tick()
    assert len(recs(store.base, "shown")) == 12 and kept[H.SHOWN_STATE]["items"]


def test_with_the_record_off_or_in_a_resident_process_the_tick_writes_nothing(store, monkeypatch):
    asked = []
    with monkeypatch.context() as m:
        m.setattr(R, "shown_changes", lambda *a, **k: asked.append(1) or [])
        m.setattr(iw, "enabled", lambda: False)
        home(T.sources()).tick()
    assert asked == [] and recs(store.base) == []
    import owner_trust
    import remote_llm
    priv = store.base.parent
    cfg = {"endpoint": "https://llm.example.edu/v1", "model": "m-1", "work_record": "on"}
    owner_trust.write_owner_file(priv / remote_llm.CONFIG_FILE, json.dumps(cfg).encode(), mode=0o600)
    for owner in (False, True):
        with monkeypatch.context() as m:
            m.setattr(iw, "enabled", _real_enabled)    # the switch as it reads it
            m.setattr(iw, "_owner", lambda: owner)
            m.setattr(remote_llm, "_owner", lambda: owner)
            iw.reset_switch()
            home(T.sources()).tick()
            iw.reset_switch()
        # a resident process reads the switch off and writes nothing; the owner's writes
        assert store.base.exists() is owner


def test_a_failure_in_the_record_never_breaks_or_changes_the_tick(store, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(iw, "enabled", lambda: False)
        want = home(T.sources()).tick()

    def boom(*a, **k):
        raise RuntimeError("the record broke")
    for mod, name in ((R, "shown_changes"), (R, "snapshot"), (R, "build"), (iw, "shown"), (iw, "item")):
        with monkeypatch.context() as m:
            m.setattr(mod, name, boom)
            assert home(T.sources()).tick() == want
    assert recs(store.base, "shown") == []


# ── the owner's choices on Home (home_items) ──────────────────────────

def test_each_choice_and_its_undo_are_recorded_and_a_refused_one_is_not(store, monkeypatch):
    runs = []
    monkeypatch.setattr(wts, "RUN", lambda *a: runs.append(a) or {"ok": True})
    src = T.sources()
    src.one_list = True                                # an item opens with its note box
    h = home(src)                                      # a store that keeps the choice for its undo
    h.hooks.note = lambda info, words: {"ok": True}
    out, _ = h.act("item:task-s2", "later", "tomorrow")
    assert out["ok"] and out["undo"]
    (later,) = recs(store.base, "act")
    assert (later["choice"], later["act"], later["surface"], later["deferred"]) == ("later", "later", "home", True)
    assert later["undo"] == hashlib.sha256(out["undo"].encode()).hexdigest()[:16]
    assert out["undo"] not in json.dumps(later) and later["items"][0]["key"] == "row:task-s2"
    assert h.undo(out["undo"])["ok"]
    undo = recs(store.base, "act")[-1]
    assert (undo["choice"], undo["act"], undo["undo"], undo["undid"]) == ("undo", "undo", later["undo"], "later")
    assert h.act("item:task-s2", "note", "Send them to the chair first")[0]["ok"]
    note = recs(store.base, "act")[-1]
    assert (note["act"], note["words"]) == ("told_tacitus", "Send them to the chair first")
    n = len(recs(store.base, "act"))
    assert not h.act("item:task-s2", "no-such-choice")[0]["ok"]
    assert len(recs(store.base, "act")) == n


# ── the outcomes join ─────────────────────────────────────────────────

T0 = datetime(2026, 3, 10, 16, 0, tzinfo=timezone.utc)


def _z(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _ledger(events, merges=()):
    import closure
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE ledger (id TEXT PRIMARY KEY, conversation_id TEXT, status TEXT)")
    conn.execute("CREATE TABLE item_merges (merged_id TEXT, primary_id TEXT)")
    conn.executemany("INSERT INTO item_merges VALUES (?,?)", merges)
    closure.ensure_schema(conn)
    for at, eid, kind, signal, actor, ev in events:
        conn.execute("INSERT OR IGNORE INTO ledger VALUES (?, '', 'open')", (eid,))
        closure.record_event(conn, eid, kind, signal=signal, actor=actor, ts=_z(at), evidence=ev)
    return conn


def _at(store, dt):
    store.clock.at = dt


def _outcomes(store, conn, sends=([], {}), rows=None):
    _at(store, T0 + timedelta(days=4))
    return iw.outcomes(date(2026, 3, 10), conn=conn, drafts_rows=rows or {}, draft_outcomes=sends)


def test_a_choice_on_home_and_the_ledger_write_behind_it_count_once(store):
    _at(store, T0)
    d = iw.item(rows=["task-a"])
    iw.shown("home", [(d, "left", 2, {"change": "new", "since": _z(T0)})])
    _at(store, T0 + timedelta(minutes=10))
    iw.act("home", "later", d, deferred=True, undo="m1")
    conn = _ledger([(T0 + timedelta(minutes=10, seconds=40), "task-a", "update", "", "owner",
                     {"what": "later", "surface": "home"})])
    acts = iw.owner_acts(T0, T0 + timedelta(days=1), conn=conn, base=store.base, drafts_rows={},
                         draft_outcomes=([], {}))
    assert [a["act"] for a in acts] == ["later"] and acts[0]["surface"] == "home"
    got = _outcomes(store, conn)
    assert got["shown"] == 1 and got["misses"] == 0 and got["acts"] == {"later": 1}
    (o,) = recs(store.base, "outcome")
    assert (o["act"], o["seconds"], o["section"], o["rank"], o["change"]) == ("later", 600, "left", 2, "new")
    assert o["act_id"] and "then" not in o


def test_an_undone_choice_is_taken_back_and_not_done_written_at_once_counts_once(store):
    _at(store, T0)
    a, b = iw.item(rows=["task-a"]), iw.item(rows=["task-b"], conv="conv-b")
    iw.shown("home", [(a, "left", 1, {"change": "new"}), (b, "left", 2, {"change": "new"})])
    _at(store, T0 + timedelta(minutes=5))
    iw.act("home", "later", a, deferred=True, undo="m2")
    _at(store, T0 + timedelta(minutes=5, seconds=10))
    iw.act("home", "undo", iw.item(rows=["task-a"]), undo="m2", undid="later")
    _at(store, T0 + timedelta(minutes=20))
    iw.act("home", "not_done", b)
    conn = _ledger([(T0 + timedelta(minutes=19, seconds=59), "task-b", "reject", "llm:reconcile", "user", None),
                    (T0 + timedelta(minutes=19, seconds=59), "task-b", "hold", "", "user", None),
                    (T0 + timedelta(hours=2), "task-a", "close", "user_stated", "cli:owner", {"quote": "done"})])
    _outcomes(store, conn)
    outs = {o["items"][0]["key"]: o for o in recs(store.base, "outcome")}
    assert outs["row:task-a"]["act"] == "done" and outs["row:task-a"]["seconds"] == 7200
    assert outs["conv:conv-b"]["act"] == "not_done" and outs["conv:conv-b"]["seconds"] == 1200
    assert not any(o.get("miss") for o in outs.values())


def test_what_followed_the_first_act_is_named_and_a_home_choice_is_never_a_miss(store):
    _at(store, T0)
    d = iw.item(rows=["response-c"], conv="conv-c")
    iw.shown("home", [(d, "left", 1, {"change": "new"})])
    _at(store, T0 + timedelta(minutes=10))
    iw.act("home", "draft", d)
    _at(store, T0 + timedelta(hours=1))
    iw.act("home", "done", iw.item(rows=["task-unseen"]), deferred=True, undo="m3")   # shown before the record began
    conn = _ledger([(T0 + timedelta(minutes=40), "response-c", "close", "linked_send", "bot", None)])
    sends = ([{"ts": _z(T0 + timedelta(minutes=40, seconds=30)), "draft_id": "d-c", "outcome": "sent",
               "unchanged": False}], {"d-c": "conv-c"})
    got = _outcomes(store, conn, sends, rows={"d-c": ["response-c"]})
    assert got["misses"] == 0
    (o,) = recs(store.base, "outcome")
    assert o["act"] == "told_tacitus" and o["then"] == [{"act": "sent_after_edit", "seconds": 2430}]


def test_a_merged_row_joins_its_primary_and_leaving_or_a_rank_move_is_no_showing(store):
    _at(store, T0)
    iw.shown("home", [(iw.item(rows=["task-p"], key="row:task-p"), "left", 1, {"change": "new"})])
    _at(store, T0 + timedelta(minutes=1))
    iw.shown("home", [(iw.item(rows=["task-p"]), "left", 5, {"change": "rank", "was": 1}),
                      (iw.item(rows=["task-q"]), "left", None, {"change": "gone"})])
    conn = _ledger([(T0 + timedelta(hours=1), "task-m", "close", "user_stated", "cli:owner", None)],
                   merges=[("task-m", "task-p")])
    got = _outcomes(store, conn)
    assert got["shown"] == 1 and got["misses"] == 0
    (o,) = recs(store.base, "outcome")
    assert o["items"][0]["key"] == "row:task-p" and o["act"] == "done"


# ── one key rule ──────────────────────────────────────────────────────

def test_the_record_and_the_registry_use_one_key_rule(monkeypatch):
    for case, conv, row in (("k1", "c1", "r1"), ("", "c1", "r1"), ("", "", "r1"), ("", "", "")):
        assert iw.item_key(case=case, conversation_id=conv, row_id=row) == R.key_of(case=case, conv=conv, row=row)
    assert R.key_for_row({"id": "r1", "conversation_id": "c1"}) == iw.item(rows=["r1"], conv="c1")["key"]
    monkeypatch.setattr(R, "key_of", lambda **k: "case:from-the-registry")
    assert iw.item(rows=["r9"])["key"] == "case:from-the-registry"


def test_a_record_written_under_an_old_key_still_names_its_item():
    old = {"key": "conv:c-old", "rows": ["r-old"], "conv": "c-old"}      # before the row joined a case
    assert iw.matches(old, "row:r-old") and iw.matches(old, "conv:c-old") and not iw.matches(old, "row:r-new")
    assert R.primary("r-m", {"r-m": "r-p", "r-p": "r-q"}) == "r-q"
    assert R.primary("r-a", {"r-a": "r-b", "r-b": "r-a"}) == "r-b"      # a loop stops where it closes


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
