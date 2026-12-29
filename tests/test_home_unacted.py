"""Home's lists leave out what carries no work (made-up data): a thread
imported from the old chat (rule 1b and its cleanup), a conversation
whose last word is not the assistant's question or card, or that is past
the wait, an id in a thread's text that is no ledger row, and a request
card the owner pressed counts as his act."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))

from chat import thread_state as ts  # noqa: E402

NOW = 1_800_000_000.0
DAY = 86400.0
ZK = "stream:7:topic:Budget%20plan"


def m(seq, author="bot", text="", *, kind="message", card=None, at=None, history=False, key="t1"):
    at = NOW - 3600 + seq if at is None else at
    return {"seq": seq, "channel": "c1", "id": f"w{seq}", "thread_key": key, "author": author,
            "kind": kind, "text": text, "card": card, "file": None, "reactions": [],
            "posted_at": at, "updated_at": at, "reply_count": 0, "history": history}


def card():
    return {"kind": "send", "title": "Confirm send", "actions": [{"id": "approve_send", "label": "Send",
                                                                  "value": {"token": "t"}}], "select": None}


# ── rule 1b: a thread imported from the old chat ──────────────────────

def test_imported_key():
    assert ts.imported_key(ZK)
    assert not ts.imported_key("t812")
    assert not ts.imported_key("w812")


def test_imported_thread_needs_nothing():
    msgs = [m(1, "owner", "Can you check the plan?", at=NOW - 40 * DAY, history=True, key=ZK),
            m(2, text="Which version do you want?", at=NOW - 40 * DAY, history=True, key=ZK)]
    got = ts.decide(msgs, now=NOW, thread_key=ZK)
    assert got == ("none", "rule", ts.IMPORTED_REASON)
    # the key comes from the messages when the caller gives none
    assert ts.decide(msgs, now=NOW) == ("none", "rule", ts.IMPORTED_REASON)


def test_imported_thread_with_old_live_messages_still_quiet():
    msgs = [m(1, "owner", "Plan?", at=NOW - 30 * DAY, history=True, key=ZK),
            m(2, "owner", "Any news?", at=NOW - 20 * DAY, key=ZK),
            m(3, text="Shall I send it?", at=NOW - 20 * DAY, key=ZK)]
    assert ts.decide(msgs, now=NOW)[0] == "none"


def test_imported_thread_comes_back_when_the_owner_writes():
    msgs = [m(1, "owner", "Plan?", at=NOW - 30 * DAY, history=True, key=ZK),
            m(2, "owner", "Back to this: send the plan.", at=NOW - 60, key=ZK)]
    got = ts.decide(msgs, now=NOW)
    assert got is not None and got[0] == "working"


def test_owner_override_outranks_rule_1b():
    msgs = [m(1, "owner", "Plan?", at=NOW - 30 * DAY, history=True, key=ZK)]
    prev = {"state": "needs_you", "by": "owner", "reason": "You tapped Not done.", "judged_seq": 1}
    assert ts.decide(msgs, now=NOW, prev=prev)[:2] == ("needs_you", "owner")


def test_live_thread_unaffected():
    msgs = [m(1, "owner", "Plan?", at=NOW - 30 * DAY), m(2, text="Which one?", at=NOW - 30 * DAY)]
    assert ts.decide(msgs, now=NOW) is None  # the model's, as before


# ── what waits on the owner: the assistant's question or card ─────────

def test_asks_owner_question():
    got = ts.asks_owner([m(1, "owner", "Find a time."), m(2, text="Tuesday or Wednesday?", at=NOW - 3600)], NOW)
    assert got == {"at": NOW - 3600, "age": 3600.0}


def test_asks_owner_card():
    assert ts.asks_owner([m(1, kind="card", card=card(), at=NOW - 60)], NOW)


def test_asks_owner_not_a_statement_or_his_own():
    assert ts.asks_owner([m(1, text="Done. The draft is in Outlook.")], NOW) is None
    assert ts.asks_owner([m(1, text="Which one?"), m(2, "owner", "The first.")], NOW) is None
    assert ts.asks_owner([], NOW) is None


def test_asks_owner_failed_turn():
    assert ts.asks_owner([m(1, "owner", "Send it."), m(2, text=":x: The send failed.")], NOW)


# ── the one-time cleanup of imported threads' states ──────────────────

def test_cleanup_is_a_dry_run_by_default(tmp_path, capsys):
    import time as _time
    import imported_threads as it
    from chat.web_frontend import WebStore
    path = tmp_path / "webchat.sqlite"
    s = WebStore(path)
    s.upsert_channel("main", "ea", "main")
    old = _time.time() - 40 * DAY
    for key, by in ((ZK, "model"), ("stream:7:topic:Owner%20set", "owner"), ("stream:7:topic:Done", "rule")):
        s.add_message("main", mid=None, thread_key=key, author="owner", kind="message", text="Plan?",
                      posted_at=old, history=True)
        seq = s.newest_seq("main", key)
        s.set_thread_state("main", key, "needs_you" if key != "stream:7:topic:Done" else "done", by,
                           "Earlier.", judged_seq=seq)
    live = s.add_message("main", mid=None, thread_key=None, author="owner", kind="message", text="Plan?",
                         posted_at=old)["thread_key"]
    s.set_thread_state("main", live, "needs_you", "model", "Earlier.", judged_seq=s.newest_seq("main", live))
    s.close()
    assert it.main(["--store", str(path)]) == 0
    out = capsys.readouterr().out
    assert "States to end: 1 (1 needs_you)" in out and "1 set by the owner" in out and "dry run" in out
    s = WebStore(path)
    assert s.thread_state("main", ZK)["state"] == "needs_you"
    s.close()
    assert it.main(["--store", str(path), "--apply"]) == 0
    s = WebStore(path)
    assert (s.thread_state("main", ZK)["state"], s.thread_state("main", ZK)["by"]) == ("none", "rule")
    assert s.thread_state("main", "stream:7:topic:Owner%20set")["state"] == "needs_you"
    assert s.thread_state("main", live)["state"] == "needs_you"  # not imported: left alone
    s.close()


# ── a card the owner pressed is his act on its item ───────────────────

def _press_src(done):
    import types
    return types.SimpleNamespace(requests={"waiting": [], "done": done})


def test_pressed_reads_an_acted_status_line():
    import item_registry as R
    line = {"id": "w90", "kind": "status", "text": ":white_check_mark: Sent.", "waiting": False,
            "posted_at": NOW - 600, "updated_at": NOW - 300}
    assert R.pressed(_press_src([line]), "request:w90") == NOW - 300
    assert R.pressed(_press_src([line]), "request:w91") is None
    assert R.pressed(_press_src([line]), "item:task-a") is None
    expired = dict(line, text=":zzz: No answer in 7 days.")
    assert R.pressed(_press_src([expired]), "request:w90") is None
    failed = dict(line, text=":x: The send failed.")
    assert R.pressed(_press_src([failed]), "request:w90") is None


def test_gone_request_line_carries_the_press(monkeypatch):
    import types
    import item_registry as R
    from datetime import timezone
    snap_rows = {}
    line = {"id": "request:w90", "kind": "request", "_rid": "w90"}
    src = types.SimpleNamespace(now=NOW, zone=timezone.utc, rows=snap_rows,
                                listed={"shown": [line], "held": [], "done": []},
                                requests={"waiting": [], "done": []})
    monkeypatch.setattr(R, "snapshot", lambda s, **k: types.SimpleNamespace(rows={}, requests=s.requests))
    monkeypatch.setattr(R, "build", lambda snap: [])
    monkeypatch.setattr(R, "entry_key", lambda x, snap: ("ref:request:w90", False))
    extras = lambda s: {}  # noqa: E731
    state: dict = {}
    assert [x["change"] for _p, _s, _r, x in R.shown_changes(src, state, extras=extras)] == ["new"]
    src.listed = {"shown": [], "held": [], "done": []}
    src.requests = {"waiting": [], "done": [{"id": "w90", "kind": "status", "text": "Sent.", "waiting": False,
                                              "posted_at": NOW - 60, "updated_at": NOW - 30}]}
    for tick in (1, 61):
        src.now = NOW + tick
        got = R.shown_changes(src, state, extras=extras)
    assert [(p["key"], x["change"], x.get("pressed")) for p, _s, _r, x in got] == \
        [("ref:request:w90", "gone", R._stamp(NOW - 30))]


def test_the_join_finds_a_press_by_the_item_key():
    import item_work as iw
    from datetime import datetime, timezone
    at = datetime.fromtimestamp(NOW, timezone.utc)
    acts = [{"ts": at, "act": "pressed_card", "rows": [], "conv": "", "key": "ref:request:w90"}]
    assert iw._acts_on(acts, {"key": "ref:request:w90", "rows": [], "conv": ""})
    assert not iw._acts_on(acts, {"key": "ref:request:w91", "rows": [], "conv": ""})
    assert iw.home_act("pressed") == "pressed_card"


# ── Home: a conversation waits on him only with a fresh question ──────

def _home_src(*convs):
    sys.path.insert(0, str(ROOT / "tests"))
    import home_fixtures as F
    src = F.sources()
    src.one_list = True
    src.cases, src.questions = [], []
    src.conversations = list(convs)
    return src


def _talk(tk, asks):
    return {"channel": "main", "thread_key": tk, "text": f"Thread {tk}", "state": "needs_you",
            "state_reason": "A question waits for you.", "_ids": [], "_convs": [], "_asks": asks}


def test_conversation_waits_only_with_a_fresh_question():
    import home_screen as H
    src = _home_src(_talk("t1", {"at": 0, "age": 3600.0}), _talk("t2", None),
                    _talk("t3", {"at": 0, "age": 6 * DAY}))
    left = {x["id"] for x in H.left(src) if x["kind"] == "conversation"}
    quiet = {x["id"] for x in H.still_open(src) if x["kind"] == "conversation"}
    assert left == {"thread:main:t1"}
    assert quiet == {"thread:main:t3"}   # past the wait: Still open
    # t2 ends on a statement, not a question: not on Home at all


def test_needs_keeps_only_real_ids(monkeypatch):
    import types
    import home_screen as H
    monkeypatch.setattr(H, "_real_ids", lambda ids: {"task-real": "task-real", "task-merged": "task-primary"})

    class Store:
        def needs(self):
            return [{"channel": "main", "thread_key": "t1", "state": "needs_you"}]

        def thread(self, ch, tk, history=False):
            return [m(1, text="Filed under `task-real`, `task-merged` and `sign-ups`. Which one first?")]

        def nudge_ids(self, ch, tk):
            return set()

        def channel(self, ch):
            return {"kind": "ea"}
    got = H._needs(types.SimpleNamespace(store=Store()))
    assert sorted(got[0]["_ids"]) == ["task-primary", "task-real"]
    assert got[0]["_asks"] is not None


def test_real_ids_reads_rows_cases_and_merges(tmp_path, monkeypatch):
    import sqlite3
    import home_screen as H
    db = tmp_path / "ledger.db"
    c = sqlite3.connect(db)
    c.executescript("CREATE TABLE ledger (id TEXT); CREATE TABLE cases (id TEXT);"
                    "CREATE TABLE item_merges (merged_id TEXT, primary_id TEXT);"
                    "INSERT INTO ledger VALUES ('task-a'), ('task-b'); INSERT INTO cases VALUES ('lc-1');"
                    "INSERT INTO item_merges VALUES ('task-old', 'task-b');")
    c.commit()
    c.close()
    led = H._ledger()
    monkeypatch.setattr(led, "DB_PATH", db)
    monkeypatch.setattr(led, "guarded_connect", lambda p, read_only=True: sqlite3.connect(p))
    assert H._real_ids(["task-a", "task-old", "lc-1", "sign-ups", "voice-chat"]) == \
        {"task-a": "task-a", "task-old": "task-b", "lc-1": "lc-1"}


def test_request_follows_the_change_rule():
    import home_screen as H
    import item_change as ic
    from datetime import datetime, timezone
    src = _home_src()
    lid = next(iter(src.rows))
    first = datetime.fromtimestamp(src.now - 2 * DAY, timezone.utc)
    src.showings = {"items": {f"row:{lid}": {"first": ic.stamp(first), "last": ic.stamp(first), "by": "home"}}}
    src.events = {}
    req = {"kind": "request", "_lid": lid, "_conv": "", "_at": src.now - 3 * DAY}
    got = H.seen_as(src, req)
    assert got == ic.classify(ic.entry(src.showings, lid, ""), src.rows[lid], now=src.now, events={},
                              zone=src.zone, same_day=True)
    assert H.seen_as(src, dict(req, _at=src.now - 60)) == "changed:card"   # a new card is a change
    assert H.seen_as(src, dict(req, _lid="")) == "new"                      # no row: always shown


# ── the repeat report's dry run applies the same rules ────────────────

def test_replay_applies_home_rules():
    import repeat_report as rr
    from datetime import datetime, timezone
    at = datetime.fromtimestamp(NOW, timezone.utc)

    def show(ref, key, rows=()):
        return {"id": "s", "at": at, "day": at.date(), "surface": "home", "section": "left", "ref": ref,
                "key": key, "rows": list(rows), "conv": "", "case": "", "change": "new", "open": True, "d": {}}
    threads = {
        ("r1", ZK): [m(1, "owner", "Plan?", at=NOW - 30 * DAY, history=True, key=ZK)],
        ("r1", "t5"): [m(1, "owner", "Plan?", at=NOW - 7200), m(2, text="Which one?", at=NOW - 3600)],
        ("r1", "t6"): [m(1, "owner", "Plan?", at=NOW - 8 * DAY), m(2, text="Which one?", at=NOW - 7 * DAY)],
        ("r1", "t7"): [m(1, "owner", "Plan?", at=NOW - 7200), m(2, text="Done, filed it.", at=NOW - 3600)],
    }
    shows = [show(f"thread:r1:{ZK}", f"ref:thread:r1:{ZK}"),
             show("thread:r1:t5", "row:sign-ups", rows=["sign-ups"]),
             show("thread:r1:t6", "ref:thread:r1:t6"),
             show("thread:r1:t7", "ref:thread:r1:t7"),
             show("item:gone-row", "row:gone-row", rows=["gone-row"])]
    got = rr.replay(shows, {}, {}, {}, timezone.utc, threads=lambda ch, k: threads[(ch, k)], merges={})
    assert [got[i] for i in range(5)] == ["gone", "show", "quiet", "gone", "gone"]
    assert rr.kind_of(shows[0], None) == "conversation (imported)"
    assert rr.kind_of(shows[1], None) == "conversation"
    assert rr.kind_of(show("request:w9", "ref:request:w9"), None) == "request"


def test_a_question_waits_on_home_for_five_days():
    """The owner's choice: a conversation whose last message is a question
    to him stays on Home for five days, then moves to Still open."""
    import home_screen as H
    assert ts.WAIT_S == 5 * DAY
    src = _home_src(_talk("t1", {"at": 0, "age": 4.9 * DAY}), _talk("t2", {"at": 0, "age": 5.1 * DAY}))
    left = {x["id"] for x in H.left(src) if x["kind"] == "conversation"}
    quiet = {x["id"] for x in H.still_open(src) if x["kind"] == "conversation"}
    assert left == {"thread:main:t1"} and quiet == {"thread:main:t2"}
