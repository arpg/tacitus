"""Everything's list (docs/webchat.md, Everything), on the web front end's
side: GET /api/everything pages the threads of every conversation the
owner has (the EA channel's and each room's that is not archived, a muted
one too, and Scheduling's that wait on the owner; never the DM's, the
digests' or a hidden room's) in a channel's order, each row as a
channel's thread rows are, with Active now beside the first page: what
waits on the owner, and what a channel's order buries (a thread begun
before the last day with a reply in it). The first page of a store with
fifty rooms and ten thousand threads reads in well under 100 ms, walking
the messages from the newest back. Made-up data only."""
from __future__ import annotations

import json
import random
import sqlite3
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "botcore"))
sys.path.insert(0, str(ROOT / "tests"))

from botcore.chat.cards import CardAction, ConfirmationCard  # noqa: E402
from botcore.chat.web_frontend import WebFrontend, WebStore  # noqa: E402

WEBUI = ROOT / "botcore" / "botcore" / "chat" / "webui"
DAY = 86400


def _fe(tmp_path):
    fe = WebFrontend({"port": 0, "public_url": "https://host.example.test/chat"},
                     store_path=tmp_path / "priv" / "webchat.sqlite", webui_dir=WEBUI, trusted_config=True)
    s = fe.store
    for cid, name, kind in (("main", "Ask", "main"), ("dm", "DM", "dm"), ("sched", "Scheduling", "sched"),
                            ("dig", "Digests", "digest"), ("r1", "ea-field-paper", "room"),
                            ("r2", "ea-lab-move", "room"), ("r3", "ea-old-survey", "room"), ("r4", "ea-health", "room")):
        s.upsert_channel(cid, name, kind, archived=cid == "r3")
    s.upsert_channel("r2", "ea-lab-move", "room", muted=True)
    return fe


def _say(s, ch, text, at, key=None, author="owner"):
    return s.add_message(ch, mid=None, thread_key=key, author=author, kind="message", text=text, posted_at=at)


def test_everything_holds_every_conversation_and_scheduling_only_where_it_waits(tmp_path):
    fe = _fe(tmp_path)
    s, now = fe.store, time.time()
    main = _say(s, "main", "What is on Thursday?", now - 9 * 3600)
    paper = _say(s, "r1", "Draft the abstract.", now - 8 * 3600)
    move = _say(s, "r2", "Book the van.", now - 7 * 3600)  # a muted room: its threads stay
    _say(s, "r3", "An archived room's note.", now - 6 * 3600)
    _say(s, "r4", "Health report.", now - 5 * 3600, author="bot")
    _say(s, "dm", "A card's note.", now - 4 * 3600, author="bot")
    _say(s, "dig", "Your digest.", now - 3 * 3600, author="bot")
    quiet = _say(s, "sched", "Finding a time with the panel.", now - 2 * 3600, author="bot")
    asks = _say(s, "sched", "Which of these times works for you?", now - 3500, author="bot")
    s.set_thread_state("sched", asks["thread_key"], "needs_you", "rule", "A question waits.", judged_seq=asks["seq"])
    s.set_thread_state("sched", quiet["thread_key"], "waiting", "rule", "The other side picks.", judged_seq=quiet["seq"])
    tapped = _say(s, "sched", "An invite to send.", now - 3000, author="bot")
    fe.post_card("sched", ConfirmationCard(kind="event", title=":lock: Create this event?", body="Thursday 10:00.",
                                           actions=[CardAction("create", "Create", {"t": 1}, "primary", "create")]),
                 thread_ts=tapped["thread_key"])
    out = s.everything(hidden={"r4"})
    got = [(r["channel"], r["thread_key"]) for r in out["threads"]]
    assert got == [("sched", tapped["thread_key"]), ("sched", asks["thread_key"]), ("r2", move["thread_key"]),
                   ("r1", paper["thread_key"]), ("main", main["thread_key"])]  # newest first message first
    row = out["threads"][0]
    assert row["waiting"] == 1 and row["cards"][0]["card"]["title"] == ":lock: Create this event?"
    assert {"reply_count", "last_at", "state", "stale"} <= set(out["threads"][1])
    # With the health room shown (debug mode on) it is one more conversation.
    assert ("r4",) in [(r["channel"],) for r in s.everything()["threads"]]


def test_scheduling_rows_and_the_needs_list_count_what_waits_on_the_owner(tmp_path):
    """One rule (activity.waits_on_you): a needs_you thread on the stale
    shelf is not a Scheduling row on Everything, and /api/needs lists the
    same threads Active now lists as waiting on the owner by state."""
    from botcore.chat import activity as act
    fe = _fe(tmp_path)
    s, now = fe.store, time.time()
    fresh = _say(s, "sched", "Which time works?", now - 3600, author="bot")
    old = _say(s, "sched", "An older question.", now - 9 * DAY, author="bot")
    other = _say(s, "main", "A question for you.", now - 2 * 3600, author="bot")
    stale_main = _say(s, "main", "A week-old question.", now - 9 * DAY, author="bot")
    side = _say(s, "r1", "The other side picks.", now - 5000, author="bot")
    for ch, m in (("sched", fresh), ("sched", old), ("main", other), ("main", stale_main)):
        s.set_thread_state(ch, m["thread_key"], "needs_you", "rule", "A question waits.", judged_seq=m["seq"])
    s.set_thread_state("r1", side["thread_key"], "waiting", "rule", "The other side picks.", judged_seq=side["seq"])
    s.mark_stale(now - 7 * DAY)
    assert {r["thread_key"]: r["stale"] for r in s.needs()} == {
        fresh["thread_key"]: False, old["thread_key"]: True, other["thread_key"]: False,
        stale_main["thread_key"]: True, side["thread_key"]: False}
    out = s.everything()
    sched_rows = {r["thread_key"] for r in out["threads"] if r["channel"] == "sched"}
    assert sched_rows == {fresh["thread_key"]}                        # the stale one is off Everything
    waits = {(r["channel"], r["thread_key"]) for r in out["threads"]
             if act.waits_on_you(live_card=bool(r["waiting"]), state=r["state"], stale=bool(r["stale"]))}
    listed = {(r["channel"], r["thread_key"]) for r in s.needs(waits_on_you=True)}
    assert listed == waits and len(listed) == 2                       # the count equals the rows it points to
    assert (("main", stale_main["thread_key"]) not in listed) and (("r1", side["thread_key"]) not in listed)


def test_everything_pages_in_a_channel_s_order(tmp_path):
    fe = _fe(tmp_path)
    s, now = fe.store, time.time()
    made = [_say(s, ("main", "r1", "r2")[i % 3], f"Ask {i:02d}", now - 5000 + i) for i in range(7)]
    for m in made[:3]:
        _say(s, m["channel"], "A reply.", now - 100, key=m["thread_key"], author="bot")  # a late reply moves no row
    first = s.everything(3)
    assert [r["text"] for r in first["threads"]] == ["Ask 06", "Ask 05", "Ask 04"]
    second = s.everything(3, min(r["seq"] for r in first["threads"]))
    assert [r["text"] for r in second["threads"]] == ["Ask 03", "Ask 02", "Ask 01"] and second["active"] == []
    last = s.everything(3, min(r["seq"] for r in second["threads"]))
    assert [r["text"] for r in last["threads"]] == ["Ask 00"]


def test_active_now_holds_what_waits_and_what_the_order_buries(tmp_path):
    fe = _fe(tmp_path)
    s, now = fe.store, time.time()
    old = _say(s, "r1", "Collect the buoy readings.", now - 3 * DAY)
    _say(s, "r1", "One buoy sent nothing since Monday.", now - 1200, key=old["thread_key"], author="bot")
    new = _say(s, "r2", "Draft the call for talks.", now - 5 * 3600)
    _say(s, "r2", "The draft is ready.", now - 5 * 3600 + 60, key=new["thread_key"], author="bot")  # at the foot already
    hour = _say(s, "r1", "Draft the abstract.", now - 3600)
    reply = _say(s, "r1", "Which venue is it for?", now - 3540, key=hour["thread_key"], author="bot")
    s.set_thread_state("r1", hour["thread_key"], "needs_you", "rule", "A question waits.", judged_seq=reply["seq"])
    shelf = _say(s, "main", "An old question.", now - 20 * DAY)
    s.set_thread_state("main", shelf["thread_key"], "needs_you", "model", "", judged_seq=shelf["seq"])
    assert s.thread_state("main", shelf["thread_key"])["stale"] == 1  # on the shelf: Still open on Home, not active
    stale_reply = _say(s, "main", "Long ago.", now - 30 * DAY)
    _say(s, "main", "Also long ago.", now - 29 * DAY, key=stale_reply["thread_key"], author="bot")
    active = [(r["channel"], r["thread_key"]) for r in s.everything()["active"]]
    assert active == [("r1", hour["thread_key"]), ("r1", old["thread_key"])]  # what waits first, then what a reply woke


def _keys(s):
    return {(r["channel"], r["thread_key"]) for r in s.everything()["active"]}


def _old(s, ch, text, reply, state=None, by="bot", kind="message", now=None):
    """A thread begun two days ago with one reply an hour ago."""
    now = now or time.time()
    top = _say(s, ch, text, now - 2 * DAY)
    got = s.add_message(ch, mid=None, thread_key=top["thread_key"], author=by, kind=kind, text=reply,
                        posted_at=now - 3600)
    if state:
        s.set_thread_state(ch, top["thread_key"], state, "rule", "", judged_seq=got["seq"])
    return (ch, top["thread_key"])


def test_a_finished_thread_with_a_recent_message_is_not_active(tmp_path):
    """The owner's own act or an answered card's line last, or a done state,
    settles a thread: a recent message in it does not list it."""
    s = _fe(tmp_path).store
    done = _old(s, "r1", "Send the form.", ":white_check_mark: Sent.", state="done", kind="status")
    answered = _old(s, "r1", "Approve the quote.", ":white_check_mark: Sent.", kind="status")
    owner_last = _old(s, "r1", "Plan the trip.", "Thanks, that settles it.", by="owner")
    closed = _old(s, "r1", "Order the part.", "The part is ordered.", state="done")
    assert not _keys(s) & {done, answered, owner_last, closed}


def test_a_needs_you_thread_an_open_one_the_assistant_answered_last_and_a_running_turn_are_active(tmp_path):
    s = _fe(tmp_path).store
    needs = _old(s, "r1", "Pick a date.", "Which date?", state="needs_you")
    open_ = _old(s, "r1", "Collect the readings.", "One buoy is silent.")
    running = _old(s, "r1", "Write the summary.", "Working on it.", state="working")
    assert {needs, open_, running} <= _keys(s)


def test_a_stale_needs_you_thread_that_is_settled_is_not_active(tmp_path):
    s = _fe(tmp_path).store
    top = _say(s, "r1", "Old question.", time.time() - 20 * DAY)
    s.set_thread_state("r1", top["thread_key"], "needs_you", "model", "", judged_seq=top["seq"])
    assert s.thread_state("r1", top["thread_key"])["stale"] == 1
    assert ("r1", top["thread_key"]) not in _keys(s)


def test_the_rule_is_the_one_in_activity_and_its_status_line_carries_the_outcome(tmp_path):
    from botcore.chat import activity
    s = _fe(tmp_path).store
    ans = _old(s, "r1", "Approve it.", ":white_check_mark: Sent.", kind="status")
    row = next(j for j in s.threads("r1", 50) if j["thread_key"] == ans[1])
    assert row["last"]["outcome"] == "acted"
    assert not activity.is_active(live_card=False, state="none", stale=False, replies=1, last_author="bot",
                                  last_kind="status", last_outcome="acted", moved_at=1e9, began_at=1e9 - 2 * DAY, now=1e9 + 60)


def test_the_route_answers_the_list_with_the_health_room_left_out_even_in_debug_mode(tmp_path):
    """The health room is the log of the system's own posts, no project:
    Everything leaves it out with debug mode on as well as off."""
    from test_web_frontend import make, owner
    fe = make(tmp_path, notify={"health": {"channel": "r8"}})
    fe.debug_on = lambda: True
    fe.start()
    try:
        fe.store.upsert_channel("main", "Ask", "main")
        fe.store.upsert_channel("r8", "ea-health", "room")
        fe.store.upsert_channel("r9", "ea-field-paper", "room")
        now = time.time()
        _say(fe.store, "main", "What is on Thursday?", now - 60)
        _say(fe.store, "r8", "Health report.", now - 50, author="bot")
        _say(fe.store, "r9", "Draft the abstract.", now - 40)
        assert fe.hidden_channels() == set() and fe.diagnostic_channels() == {"r8"}
        status, _h, body = owner(fe, "GET", "/api/everything?limit=10")
        assert status == 200, body
        out = json.loads(body)
        assert [r["channel"] for r in out["threads"]] == ["r9", "main"] and out["active"] == [] and out["as_of"] > 0
        rows = {r["id"]: r for r in json.loads(owner(fe, "GET", "/api/channels")[2])}
        assert rows["r8"].get("diagnostic") is True and not rows["r8"].get("hidden") and "diagnostic" not in rows["r9"]
        status, _h, body = owner(fe, "GET", "/api/everything?limit=0")
        assert status == 400
    finally:
        fe.stop()


def _big_store(path: Path) -> WebStore:
    """Fifty rooms, the EA channel, Scheduling, the digests and the DM; ten
    thousand threads with nought to nine replies each, some states, and late
    replies in old threads."""
    rng = random.Random(7)
    s = WebStore(path)
    for cid, kind in (("main", "main"), ("dm", "dm"), ("sched", "sched"), ("dig", "digest")):
        s.upsert_channel(cid, cid, kind)
    rooms = [f"r{i}" for i in range(1, 51)]
    for r in rooms:
        s.upsert_channel(r, f"ea-project-{r}", "room")
    places = ["main"] * 30 + rooms + ["sched"] * 5 + ["dig"] * 8 + ["dm"] * 5
    now, seq, rows, states = time.time(), 0, [], []
    for i in range(10000):
        ch, at = rng.choice(places), now - 400 * DAY + i * 40 * DAY / 1000
        seq += 1
        key = f"t{seq}"
        rows.append((ch, f"w{seq}", key, "owner", "message", f"Ask {i}", at))
        for j in range(rng.choice([0, 1, 2, 3, 4, 6, 9])):
            seq += 1
            rows.append((ch, f"w{seq}", key, ("bot", "owner")[j % 2], "message", f"Reply {j}", at + 60 * (j + 1)))
        if rng.random() < .3:
            states.append((ch, key, rng.choice(["needs_you", "waiting", "done"]), "rule", "", at, 0, int(rng.random() < .5)))
    for _ in range(300):
        seq += 1
        old = rows[rng.randrange(len(rows) // 2)]
        rows.append((old[0], f"w{seq}", old[2], "bot", "message", "A late reply", now - rng.random() * DAY))
    conn = sqlite3.connect(path)
    conn.executemany("INSERT INTO messages(channel, id, thread_key, author, kind, text, posted_at, updated_at) "
                     "VALUES (?,?,?,?,?,?,?,?)", [(*r, r[-1]) for r in rows])
    conn.executemany("INSERT OR REPLACE INTO thread_state(channel, thread_key, state, by, reason, at, judged_seq, "
                     "stale) VALUES (?,?,?,?,?,?,?,?)", states)
    conn.commit()
    conn.close()
    return WebStore(path)


def test_the_first_page_of_a_large_store_reads_in_well_under_100_ms(tmp_path):
    s = _big_store(tmp_path / "webchat.sqlite")
    assert s._one("SELECT COUNT(DISTINCT channel || ' ' || thread_key) AS n FROM messages")["n"] == 10000
    times = []
    for _ in range(7):
        t = time.perf_counter()
        out = s.everything(50)
        times.append(time.perf_counter() - t)
    assert len(out["threads"]) == 50 and out["active"]
    assert statistics.median(times) < 0.1, times
    # The page's own statement walks messages by seq, newest first, with no sort of its own.
    said = []
    s._conn.set_trace_callback(said.append)
    s.everything(50)
    s._conn.set_trace_callback(None)
    page = next(q for q in said if "o.seq < m.seq" in q)
    plan = " | ".join(r["detail"] for r in s._all("EXPLAIN QUERY PLAN " + page))
    assert "TEMP B-TREE" not in plan and "SEARCH m USING INTEGER PRIMARY KEY" in plan and "messages_thread" in plan, plan
