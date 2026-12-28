"""Everything's list (docs/webchat.md, Everything), on the web front end's
side: GET /api/everything pages the threads of every conversation the
owner has (the EA channel's and each room's that is not archived, a muted
one too, and Scheduling's that wait on the owner; never the DM's, the
digests' or a hidden room's) in a channel's order, each row as a
channel's thread rows are. And Recent (GET /api/recent): the
conversations the owner worked in, his newest own act first. In a store
with fifty rooms and ten thousand threads the first page reads in well
under 100 ms, walking the messages from the newest back, and Recent in a
few ms from its own indexes. Made-up data only."""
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
from botcore.chat.thread_state import OWNER_REASONS  # noqa: E402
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
    """One rule: a needs_you thread on the stale shelf is not a Scheduling
    row on Everything, and /api/needs lists the same threads Everything
    shows as waiting on the owner by state."""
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
             if r["waiting"] or (r["state"] == "needs_you" and not r["stale"])}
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
    assert [r["text"] for r in second["threads"]] == ["Ask 03", "Ask 02", "Ask 01"]
    last = s.everything(3, min(r["seq"] for r in second["threads"]))
    assert [r["text"] for r in last["threads"]] == ["Ask 00"]


def _recent(s, **kw):
    return [(r["channel"], r["thread_key"]) for r in s.recent(**kw)["threads"]]


def _at(m):
    return (m["channel"], m["thread_key"])


def test_recent_holds_what_the_owner_wrote_in_newest_own_act_first(tmp_path):
    """Every place but an archived one, the digests and a hidden room; the
    DM only where the owner typed. What the assistant writes adds nothing
    and moves nothing, and a Done keeps the conversation."""
    s, now = _fe(tmp_path).store, time.time()
    old = _say(s, "r1", "Collect the buoy readings.", now - 30 * DAY)
    ask = _say(s, "main", "What is on Thursday?", now - 5000)
    move = _say(s, "r2", "Book the van.", now - 4000)  # a muted room counts
    times = _say(s, "sched", "Finding a time with the panel.", now - 9000, author="bot")
    _say(s, "sched", "Any day but Friday.", now - 3000, key=times["thread_key"])
    typed = _say(s, "dm", "Is the form signed?", now - 2000)
    _say(s, "dm", "A card's note.", now - 1900, author="bot")
    _say(s, "r3", "An archived room's note.", now - 1800)
    _say(s, "r4", "Look at the log.", now - 1700)
    _say(s, "dig", "A word on this digest.", now - 1600)
    _say(s, "r1", "A notice.", now - 1500, author="bot")
    gone = _say(s, "r1", "Sent by mistake.", now - 1400)
    s.owner_remove("r1", gone["id"])
    _say(s, "main", "Thursday is free.", now - 100, key=ask["thread_key"], author="bot")  # his reply moves no one up
    want = [_at(typed), _at(times), _at(move), _at(ask), _at(old)]
    assert _recent(s, hidden={"r4"}) == want
    _say(s, "r1", "One buoy is still silent.", now - 50, key=old["thread_key"])
    assert _recent(s, hidden={"r4"}) == [_at(old), *want[:-1]]  # an old thread, first at once
    s.set_thread_state("r1", old["thread_key"], "done", "owner", "", judged_seq=99)
    out = s.recent(2, hidden={"r4"})
    assert [_at(r) for r in out["threads"]] == [_at(old), _at(typed)] and out["as_of"] == s.max_event_seq()
    row = out["threads"][0]
    assert row["state"] == "done" and row["reply_count"] == 1 and row["last"]["author"] == "owner"


def test_recent_takes_in_a_press_and_an_answer_and_tells_every_open_app(tmp_path):
    fe = _fe(tmp_path)
    s, now = fe.store, time.time()
    mine = _say(s, "main", "What is on Thursday?", now - 500)
    asked = _say(s, "r1", "Shall I order the part?", now - 400, author="bot")
    card = fe.post_card("r2", ConfirmationCard(kind="event", title=":lock: Create this event?", body="Thursday 10:00.",
                                               actions=[CardAction("create", "Create", {"t": 1}, "primary", "create")]),
                        thread_ts=_say(s, "r2", "An invite to send.", now - 300, author="bot")["thread_key"])
    assert _recent(s) == [_at(mine)]
    s.set_thread_state("r1", asked["thread_key"], "needs_you", "rule", "A question waits.", judged_seq=asked["seq"])
    assert _recent(s) == [_at(mine)]  # a rule's state is not his act
    seen = s.max_event_seq()
    fe.web_set_state("r1", asked["thread_key"], "done")
    assert _recent(s) == [_at(asked), _at(mine)]
    pressed = s.message("r2", card.id)
    fe.web_action("r2", pressed["id"], "create", {"t": 1})
    assert _recent(s) == [_at(pressed), _at(asked), _at(mine)]
    acted = [json.loads(p) for _seq, typ, p in s.events_since(seen) if typ == "acted"]
    assert acted == [{"channel": c, "thread_key": k} for c, k in (_at(asked), _at(pressed))]


def test_a_card_answered_in_the_dm_counts_for_the_conversation_that_asked(tmp_path):
    """The DM takes presses for the whole app: Recent gets the conversation
    that asked for the card, first, and never the DM's thread."""
    fe = _fe(tmp_path)
    s, now = fe.store, time.time()
    mine = _say(s, "main", "What is on Thursday?", now - 500)
    asked = _say(s, "r1", "A mail to the harbour office is ready.", now - 400, author="bot")
    card = fe.post_card("dm", ConfirmationCard(kind="event", title=":lock: Create this event?", body="Thursday 10:00.",
                                               actions=[CardAction("create", "Create", {"t": 1}, "primary", "create")]))
    with s._lock, s._conn:
        s._conn.execute("INSERT INTO card_link(channel, thread_key, card_channel, card_id, at) VALUES (?,?,?,?,?)",
                        (*_at(asked), "dm", card.id, now))
    fe.web_action("dm", card.id, "create", {"t": 1})
    assert _recent(s) == [_at(asked), _at(mine)]


def test_done_with_many_conversations_in_one_tap_leaves_recent_as_it_was(tmp_path):
    """The app marks each one done with `bulk`; a Done of its own still counts."""
    from test_web_frontend import make, owner
    fe = make(tmp_path)
    fe.start()
    try:
        s, now = fe.store, time.time()
        s.upsert_channel("main", "Ask", "main")
        worked = [_say(s, "main", f"Question {i}", now - 100 * i) for i in range(1, 4)]
        old = [_say(s, "main", f"Is note {i} right?", now - DAY - i, author="bot") for i in range(25)]
        want, seen = _recent(s), s.max_event_seq()
        assert want == [_at(m) for m in worked]
        for m in old:
            status, _h, body = owner(fe, "POST", f"/api/threads/main/{m['thread_key']}/state", {"state": "done", "bulk": True})
            assert (status, json.loads(body)["state"]) == (200, "done"), body
        assert _recent(s) == want
        assert not [typ for _seq, typ, _p in s.events_since(seen) if typ == "acted"]
        assert owner(fe, "POST", f"/api/threads/main/{old[7]['thread_key']}/state", {"state": "done"})[0] == 200
        assert _recent(s) == [_at(old[7]), *want]
    finally:
        fe.stop()


def test_a_store_from_before_opens_with_what_the_owner_wrote_and_no_old_done(tmp_path):
    """Its answers do not say which came from one tap for many, so Recent
    starts with his messages, and the next answer counts."""
    fe = _fe(tmp_path)
    s, now = fe.store, time.time()
    mine = _say(s, "main", "What is on Thursday?", now - 900)
    done = _say(s, "r1", "Shall I order it?", now - 800, author="bot")
    s.set_thread_state("r1", done["thread_key"], "done", "owner", OWNER_REASONS["done"], judged_seq=done["seq"])
    with s._lock, s._conn:
        s._conn.execute("DROP TABLE owner_acts")
    again = WebStore(s.path)
    assert _recent(again) == [_at(mine)]
    again.note_act(_at(done))
    assert _recent(again) == [_at(done), _at(mine)]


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
        assert [r["channel"] for r in out["threads"]] == ["r9", "main"] and out["as_of"] > 0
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


def test_the_first_page_and_recent_of_a_large_store_read_fast(tmp_path):
    s = _big_store(tmp_path / "webchat.sqlite")
    assert s._one("SELECT COUNT(DISTINCT channel || ' ' || thread_key) AS n FROM messages")["n"] == 10000
    times = []
    for _ in range(7):
        t = time.perf_counter()
        out = s.everything(50)
        times.append(time.perf_counter() - t)
    assert len(out["threads"]) == 50
    assert statistics.median(times) < 0.1, times
    # The page's own statement walks messages by seq, newest first, with no sort of its own.
    said = []
    s._conn.set_trace_callback(said.append)
    s.everything(50)
    s._conn.set_trace_callback(None)
    page = next(q for q in said if "o.seq < m.seq" in q)
    plan = " | ".join(r["detail"] for r in s._all("EXPLAIN QUERY PLAN " + page))
    assert "TEMP B-TREE" not in plan and "SEARCH m USING INTEGER PRIMARY KEY" in plan and "messages_thread" in plan, plan
    # Recent walks its two indexes from the newest act back and stops at its last row.
    conn = sqlite3.connect(s.path)
    conn.execute("INSERT INTO owner_acts SELECT channel, thread_key, MAX(posted_at) FROM messages GROUP BY 1, 2")
    conn.commit()
    conn.close()
    times, said = [], []
    for _ in range(7):
        t = time.perf_counter()
        out = s.recent(20)
        times.append(time.perf_counter() - t)
    assert len(out["threads"]) == 20 and statistics.median(times) < 0.05, times
    s._conn.set_trace_callback(said.append)
    s.recent(20)
    s._conn.set_trace_callback(None)
    for q, index in ((next(q for q in said if "1 AS said" in q), "messages_owner"),
                     (next(q for q in said if "0 AS said" in q), "owner_acts_at")):
        plan = " | ".join(r["detail"] for r in s._all("EXPLAIN QUERY PLAN " + q))
        assert "TEMP B-TREE" not in plan and index in plan, plan
    print(f"recent: {statistics.median(times) * 1000:.1f} ms")
