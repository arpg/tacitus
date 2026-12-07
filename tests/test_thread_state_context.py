"""The thread-state call and item context (docs/webchat-state.md, "What
the model reads about items"): what the hosted model may read about a
conversation follows the keep level of what it is about; the owner's
word reaches the call as his word and code admits the model's answer
against it; the conversation's state against its item's state goes to
the item context shadow; the work record names the items of each call.

One made-up world (tests/context_world.py) and a scratch web chat store,
a pinned clock. Every name, address and id here is invented."""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import context_world as W  # noqa: E402
import ledger  # noqa: E402
import remote_briefing  # noqa: E402,F401  (first: it puts botcore's own path in place)
import item_context as ic  # noqa: E402
import item_registry as R  # noqa: E402
import web_thread_state as wts  # noqa: E402
from chat import thread_state as ts  # noqa: E402
from chat.web_frontend import WebStore  # noqa: E402

NOW = W.NOW.timestamp()
HOUR = 3600.0


@pytest.fixture
def world(tmp_path, monkeypatch):
    path = W.build(tmp_path / "obligations-ledger.db")
    monkeypatch.setattr(ledger, "_is_owner", lambda: False)
    monkeypatch.setattr(ledger, "DB_PATH", path)
    # a hold ends a week on (ledger.HOLD_WEEK_DAYS): every reader's day is the world's
    monkeypatch.setattr(ledger, "local_today", lambda: W.TODAY)
    return path


@pytest.fixture
def store(tmp_path):
    s = WebStore(tmp_path / "webchat.sqlite")
    s.upsert_channel("main", "ea", "main")
    s.upsert_channel("dm", "dm", "dm")
    yield s
    s.close()


def talk(store, ask: str, answer: str, *, at: float = NOW - 3 * HOUR) -> str:
    """A conversation no rule settles: the owner asks, Tacitus answers."""
    first = store.add_message("main", mid=None, thread_key=None, author="owner", kind="message",
                              text=ask, posted_at=at)
    store.add_message("main", mid=None, thread_key=first["thread_key"], author="bot",
                      kind="message", text=answer, posted_at=at + 60)
    return first["thread_key"]


class Hosted:
    """The hosted call: keeps each prompt, answers every ref as waiting."""

    def __init__(self, state="waiting"):
        self.state = state
        self.prompts: list[str] = []

    def __call__(self, prompt):
        import re
        self.prompts.append(prompt)
        refs = re.findall(r"^=== conversation (c\d+) ===$", prompt, re.M)
        return json.dumps([{"ref": r, "state": self.state, "reason": "It waits on them.",
                            "confidence": 0.9} for r in refs])


def _ledger(world):
    return lambda ids, convs: wts.ledger_rows(ids, convs, db_path=world)


def _snap(world) -> R.Snap:
    return R.Snap(today=W.TODAY, rows={r["id"]: r for r in W.open_rows(world)}, cases=[W.CASE])


def _about(world):
    """The EA's about() over the world, on its labels (no mail records) and
    a pinned day."""
    return lambda ctxs, reader: wts.about(ctxs, reader, db_path=world, records=False, snap=_snap(world))


def _stands(world):
    """The EA's stands() over the world, on a pinned day."""
    return lambda ctxs: wts.stands(ctxs, db_path=world, snap=_snap(world))


def engine(store, world, *, host=True, route="hosted", hosted=None, model=None, kept=None, **kw):
    """The engine over the store and the world's ledger, with the EA's
    about() and stands() when `host`."""
    more = {"about": _about(world), "stands": _stands(world)} if host else {}
    return ts.ThreadStates(lambda: store, ledger=_ledger(world), hosted=hosted, model=model,
                           kept=kept, route=lambda: route, clock=lambda: NOW, **more, **kw)


ANSWER = '{"state": "%s", "reason": "It reads so.", "confidence": 0.9}'


class Local:
    """The owner's own model: keeps each prompt, answers `state`, or None
    (it does not answer)."""

    def __init__(self, state="waiting"):
        self.state = state
        self.prompts: list[str] = []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        return None if self.state is None else ANSWER % self.state


@pytest.fixture
def no_local(monkeypatch):
    """An install with no local model: nothing is kept on its machine."""
    monkeypatch.setattr(wts, "keeps_mail", lambda: False)


@pytest.fixture
def keeps(monkeypatch):
    """An install that keeps mail on its own machine (a local model is set up)."""
    monkeypatch.setattr(wts, "keeps_mail", lambda: True)


KEPT_NOTE = "Called the applicant about the late letter"


def more_rows(world) -> None:
    """Open tasks on the kept threads, one at each level below full: the
    model reads a conversation about them (an open task is no rule)."""
    conn = sqlite3.connect(str(world))
    for rid, conv, level, note in (("task-kept2", "conv-kept", "Kept on your machine", KEPT_NOTE),
                                   ("task-facts2", "conv-facts", "Facts only", "Asked for the room number"),
                                   ("task-summary2", "conv-summary", "Summary", "Booked a slot")):
        W._row(conn, rid, "task", "open", f"Follow up: {level}", conv, "jo.brandt@example.org",
               "2026-03-09T09:00:00Z", last_action=note, meta={"kept_level": level})
    conn.commit()
    conn.close()


def hold(world, rid: str) -> None:
    """The owner's Not done on a row: its hold record (ledger.cmd_hold)."""
    conn = sqlite3.connect(str(world))
    meta = json.loads(conn.execute("SELECT metadata FROM ledger WHERE id = ?", (rid,)).fetchone()[0] or "{}")
    meta["hold"] = {"at": "2026-03-09T10:00:00Z", "day": "2026-03-09", "inbound": "2026-03-08T08:00:00Z",
                    "by": "web-chat"}
    conn.execute("UPDATE ledger SET metadata = ? WHERE id = ?", (json.dumps(meta), rid))
    conn.commit()
    conn.close()


def reopen(world, rid: str) -> None:
    """The owner reopened a row he had closed (not a renewal on new mail)."""
    conn = sqlite3.connect(str(world))
    W._event(conn, "2026-03-09T12:00:00Z", rid, "reopen", signal="user_stated", actor="web-chat")
    conn.execute("UPDATE ledger SET status = 'open', closed_at = NULL WHERE id = ?", (rid,))
    conn.commit()
    conn.close()


# ── the pack of a conversation about nothing kept: pinned first ───────

BUDGET_ASK = "Is the budget table still open?"
BUDGET_ANSWER = "Yes: `task-budget2` is still open. The table is due this week."
PLAIN_ASK = "What is on my calendar on Friday?"
PLAIN_ANSWER = "Two meetings, at 10:00 and at 14:00."

HOSTED_PIN = (
    'You read 2 conversations from a chat between a person (the owner) and their assistant bot. '
    'For each one, say what state it is in now. Judge each conversation by its own messages alone.\n\n'
    + ts.STATES_TEXT + '\n\n'
    'Today is Tuesday 2026-03-10. Each conversation below opens with a line that gives its ref, then '
    'its channel and the items on the owner\'s task list it is linked to, if any. Its messages follow, '
    'oldest first. Each line gives the author, the time and the text. A card shows its title and what '
    'happened to it. A card in your list on Home is one this conversation asked for, posted where the '
    'owner\'s buttons wait.\n\n'
    '=== conversation c1 ===\nThe channel is "ea" (kind: main).\n\n'
    '[owner, 2026-03-10 06:01] ' + PLAIN_ASK + '\n[bot, 2026-03-10 06:02] ' + PLAIN_ANSWER + '\n\n'
    '=== conversation c2 ===\nThe channel is "ea" (kind: main).\n'
    'The conversation is linked to items on the owner\'s task list:\n'
    '- type task, status open\n\n'
    '[owner, 2026-03-10 06:00] ' + BUDGET_ASK + '\n[bot, 2026-03-10 06:01] ' + BUDGET_ANSWER + '\n\n'
    'Answer with one JSON array and nothing else, with one object for each conversation:\n'
    '[{"ref": "<the conversation\'s ref>", "state": "needs_you" | "working" | "waiting" | "done" | '
    '"none", "reason": "<one short sentence in plain words, for the owner>", "confidence": <a number '
    'from 0 to 1>}]')


def _unkept(store):
    budget = talk(store, BUDGET_ASK, BUDGET_ANSWER)
    plain = talk(store, PLAIN_ASK, PLAIN_ANSWER, at=NOW - 3 * HOUR + 60)
    return budget, plain


@pytest.mark.parametrize("host", [False, True], ids=["before", "with-the-keep-check"])
def test_an_unkept_conversation_s_hosted_pack_is_pinned(world, store, no_local, host):
    _unkept(store)
    hosted = Hosted()
    out = engine(store, world, host=host, hosted=hosted).tick()
    assert (out["hosted_threads"], out["kept_local"], out["kept_code"]) == (2, 0, 0)
    assert hosted.prompts == [HOSTED_PIN]


@pytest.mark.parametrize("host", [False, True], ids=["before", "with-the-keep-check"])
def test_an_unkept_conversation_s_local_pack_is_pinned(world, store, keeps, host):
    _unkept(store)
    local = Local()
    engine(store, world, host=host, route="local", model=local).tick()
    mine = next(p for p in local.prompts if BUDGET_ASK in p)
    assert mine.split("Today is ")[1].split("\n\nThe messages")[0] == (
        'Tuesday 2026-03-10. The channel is "ea" (kind: main).\n'
        'The conversation is linked to items on the owner\'s task list:\n'
        '- type task, status open')
    assert len(local.prompts) == 2


# ── the keep check: kept conversations never reach the hosted model ───

KEPT_ASK = "Did I sort out `task-kept2`?"
KEPT_ANSWER = "Not yet: the applicant still waits for an answer about the late letter."
KEPT_WORDS = ("task-kept2", "applicant", "late letter", KEPT_NOTE, "Follow up")


def test_a_conversation_about_a_kept_row_sends_nothing_to_the_hosted_model(world, store, no_local):
    more_rows(world)
    key = talk(store, KEPT_ASK, KEPT_ANSWER)
    budget, plain = _unkept(store)
    hosted = Hosted()
    out = engine(store, world, hosted=hosted).tick()
    assert (out["hosted_threads"], out["kept_local"], out["kept_code"]) == (2, 0, 1)
    assert len(hosted.prompts) == 1
    assert not any(w in hosted.prompts[0] for w in KEPT_WORDS)
    assert BUDGET_ASK in hosted.prompts[0] and PLAIN_ASK in hosted.prompts[0]
    # no local model to read it: code sets it from its open row, as a rule,
    # so a model reads it again once one can
    row = store.thread_state("main", key)
    assert (row["state"], row["by"], row["reason"]) == ("needs_you", "rule", ts.CODE_OPEN)
    # the next tick asks again: still never the hosted model
    out = engine(store, world, hosted=hosted).tick()
    assert out["kept_code"] == 1 and not any(w in p for p in hosted.prompts for w in KEPT_WORDS)


def test_a_kept_conversation_goes_to_the_owner_s_own_model_whole(world, store, keeps):
    more_rows(world)
    key = talk(store, KEPT_ASK, KEPT_ANSWER)
    hosted, local = Hosted(), Local("done")
    out = engine(store, world, hosted=hosted, kept=local).tick()
    assert (out["hosted_threads"], out["kept_local"], out["kept_code"]) == (0, 1, 0)
    assert hosted.prompts == []
    assert KEPT_ANSWER in local.prompts[0] and KEPT_NOTE in local.prompts[0]
    row = store.thread_state("main", key)
    assert (row["state"], row["by"]) == ("done", "model")
    # an own model that does not answer: code, and no second call this tick
    key2 = talk(store, "And `task-facts2`?", "The room number is still missing.", at=NOW - 2 * HOUR)
    local.state = None
    store.add_message("main", mid=None, thread_key=key, author="bot", kind="message",
                      text="One more line.", posted_at=NOW - HOUR)
    out = engine(store, world, hosted=hosted, kept=local).tick()
    assert (out["kept_local"], out["kept_code"], len(local.prompts)) == (0, 2, 2)
    assert store.thread_state("main", key2)["by"] == "rule" and hosted.prompts == []


@pytest.mark.parametrize("rid,level,view", [("task-kept2", "local", "fixed line"),
                                            ("task-facts2", "facts", "facts"),
                                            ("task-summary2", "summary", "summary")])
def test_each_linked_row_goes_at_its_item_s_view(world, rid, level, view):
    more_rows(world)
    rows = wts.ledger_rows([rid], [], db_path=world)
    ctx = {"channel": "main", "key": "t1", "messages": [], "ledger": rows, "convs": [], "linked": []}
    got = ic.for_conversations([{"rows": rows}], records=False, snap=_snap(world),
                               conn=sqlite3.connect(str(world)))[0]
    info = wts.about([ctx], "hosted", db_path=world, records=False, snap=_snap(world))[0]
    assert got["level"] == level and got["rows"][rid]["view"] == view
    assert info["hosted"] is False and got["messages"] != "full"
    row = info["ledger"][0]
    assert (row["type"], row["status"]) == ("task", "open")
    if level == "summary":
        assert row["last_action"] == "Booked a slot" and "line" not in row
    else:
        assert "last_action" not in row
    if level == "local":
        assert row["line"] == "A kept message from 2026-03-08 needs you. Open it in Outlook."
    # the owner's own model reads the row whole
    assert wts.about([ctx], "local", db_path=world, records=False, snap=_snap(world))[0]["ledger"] == rows


def test_a_conversation_that_names_nothing_is_kept_where_mail_is_kept(world, store, keeps):
    budget, plain = _unkept(store)
    hosted = Hosted()
    seen: list = []
    e = engine(store, world, hosted=hosted)
    e.observer = lambda event, ctx, **info: seen.append(event)
    out = e.tick()
    assert (out["hosted_threads"], out["kept_code"]) == (1, 1)
    assert PLAIN_ASK not in hosted.prompts[0] and BUDGET_ASK in hosted.prompts[0]
    # code: Tacitus asked nothing and it had no state
    row = store.thread_state("main", plain)
    assert (row["state"], row["reason"]) == ("none", ts.CODE_STAYS)
    assert seen.count("code") == 1
    # the next tick asks again; the same state is no new decision
    assert e.tick()["kept_code"] == 1 and seen.count("code") == 1
    # Tacitus asks him something: code says it needs him
    store.add_message("main", mid=None, thread_key=plain, author="bot", kind="message",
                      text="Shall I move the 14:00 meeting?", posted_at=NOW - HOUR)
    e.tick()
    row = store.thread_state("main", plain)
    assert (row["state"], row["by"], row["reason"]) == ("needs_you", "rule", ts.CODE_ASKED)
    assert seen.count("code") == 2 and len(hosted.prompts) == 1


def test_a_thread_opened_for_an_item_reads_that_item_s_level(world, store, keeps, monkeypatch):
    plain = talk(store, PLAIN_ASK, PLAIN_ANSWER)
    hosted = Hosted()
    monkeypatch.setattr(wts, "thread_keys", lambda: {("main", plain): ["conv-tour"]})
    assert engine(store, world, hosted=hosted).tick()["hosted_threads"] == 1
    monkeypatch.setattr(wts, "thread_keys", lambda: {("main", plain): ["conv-kept"]})
    store.add_message("main", mid=None, thread_key=plain, author="owner", kind="message",
                      text="And Saturday?", posted_at=NOW - HOUR)
    store.add_message("main", mid=None, thread_key=plain, author="bot", kind="message",
                      text="Nothing on Saturday.", posted_at=NOW - HOUR + 60)
    out = engine(store, world, hosted=hosted).tick()
    assert (out["hosted_threads"], out["kept_code"]) == (0, 1) and len(hosted.prompts) == 1


SEND = {"kind": "send", "title": ":lock: *Confirm send* to Jo Brandt: Applicant question",
        "actions": [{"id": "approve_send", "label": "Send", "style": "primary", "word": "send",
                     "value": {"draft_id": "d-1", "conversation_id": "conv-kept"}}]}
CLOSE = {"kind": "close", "title": ":white_check_mark: *This looks done.* Applicant question",
         "actions": [{"id": "close_proposed", "label": "Done", "style": "primary", "word": "close",
                      "value": {"ledger_id": "response-kept1"}}]}


def test_kept_cards_are_named_in_their_kept_form(world, store, no_local):
    key = talk(store, "Draft the answer to the applicant.", "It is in Action requests.")
    card = store.add_message("dm", mid=None, thread_key=None, author="bot", kind="card",
                             card={**SEND, "ea_channel": "main", "thread_ts": key}, posted_at=NOW - 2 * HOUR)
    here = store.add_message("main", mid=None, thread_key=key, author="bot", kind="card", card=CLOSE,
                             posted_at=NOW - 2 * HOUR + 5)
    msgs = store.thread("main", key, history=True)
    ctx = {"channel": "main", "key": key, "messages": msgs, "ledger": [], "convs": [],
           "linked": store.linked_cards("main", key)}
    info = wts.about([ctx], "hosted", db_path=world, records=False, snap=_snap(world))[0]
    assert info["titles"] == {card["id"]: "A reply to the kept message is ready.",
                              here["id"]: "A kept message needs you. Open it in Outlook."}
    # what the conversation's cards name keeps it off the hosted model too
    assert info["hosted"] is False and info["named"] is True
    part = ts.batch_part("c1", msgs, ledger=[], linked=ctx["linked"], titles=info["titles"], now=NOW)
    assert "Applicant" not in part and "Jo Brandt" not in part
    assert 'card "A reply to the kept message is ready." in your list on Home: waiting for a button' in part
    # a settled kept card shows its outcome in one word, never its status line
    done = {**ctx["linked"][0], "kind": "status", "text": ":outbox_tray: Sent to Jo Brandt."}
    line = ts._linked_line(done, NOW, info["titles"])[1]
    assert line.endswith('card "A reply to the kept message is ready." in your list on Home: handled')
    status = {**msgs[-1], "kind": "status", "text": ":white_check_mark: Done. Jo Brandt is off your list."}
    assert ts._line(status, NOW, info["titles"]).endswith(
        'card "A kept message needs you. Open it in Outlook.": handled')


# ── his word reaches the call as his word; code admits the answer ─────

PANEL_ASK = "What happened with `thread-panel3`?"
PANEL_ANSWER = "The panel thread went quiet. Shall I write to Robin?"
PANEL_WORD = ('- 2026-03-04, in his own words: "Not joining the panel. No response please." '
              'No reply goes out.')


def test_his_no_reply_word_stands_against_the_model_s_needs_you(world, store, no_local):
    key = talk(store, PANEL_ASK, PANEL_ANSWER)
    heard: list = []
    for route, kw in (("local", {"model": Local("needs_you")}), ("hosted", {"hosted": Hosted("needs_you")})):
        e = engine(store, world, route=route, **kw)
        e.observer = lambda event, ctx, **info: heard.append((event, info.get("admitted"),
                                                              (info.get("answer") or {}).get("state")))
        store.add_message("main", mid=None, thread_key=key, author="bot", kind="message",
                          text="Still quiet.", posted_at=NOW - HOUR)
        e.tick()
        prompt = (kw.get("model") or kw.get("hosted")).prompts[-1]
        assert PANEL_WORD in prompt, route
        row = store.thread_state("main", key)
        assert (row["state"], row["by"], row["reason"]) == ("done", "model", "You said this needs no reply.")
    assert ("model", "no_reply", "needs_you") in heard


@pytest.mark.parametrize("state", ["done", "none", "waiting", "working"])
def test_every_other_state_the_model_may_set_when_his_word_stands(world, store, no_local, state):
    key = talk(store, PANEL_ASK, PANEL_ANSWER)
    engine(store, world, route="local", model=Local(state)).tick()
    assert store.thread_state("main", key)["state"] == state


def test_his_hold_stands_against_the_model_s_needs_you(world, store, no_local):
    hold(world, "task-budget2")
    budget, _plain = _unkept(store)
    engine(store, world, route="local", model=Local("needs_you")).tick()
    row = store.thread_state("main", budget)
    assert (row["state"], row["reason"]) == ("waiting", "You put this aside for now.")


def test_a_reopen_ends_his_word(world, store, no_local):
    reopen(world, "response-panel1")
    key = talk(store, PANEL_ASK, PANEL_ANSWER)
    local = Local("needs_you")
    engine(store, world, route="local", model=local).tick()
    assert "Not joining the panel" not in local.prompts[0] and ts.WORDS_HEAD not in local.prompts[0]
    assert store.thread_state("main", key)["state"] == "needs_you"


def test_no_reply_covers_the_reply_not_other_work_on_the_item(world, store, no_local):
    key = talk(store, "Is `task-room2` booked?", "Not yet. Shall I ask the office?")
    local = Local("needs_you")
    engine(store, world, route="local", model=local).tick()
    assert ("- 2026-03-05, by his tap; the app's words for it: No reply needed: the owner's click on "
            "the Replies card. No reply goes out.") in local.prompts[0]
    assert store.thread_state("main", key)["state"] == "needs_you"


def test_admit_holds_only_a_needs_you_that_counts():
    sure = {"state": "needs_you", "reason": "He must answer.", "confidence": 0.9}
    assert ts.admit(sure, {"stands": "no_reply"}) == (
        {"state": "done", "reason": "You said this needs no reply.", "confidence": 0.9}, "no_reply")
    assert ts.admit(sure, {"stands": "hold"})[0]["state"] == "waiting"
    assert ts.admit(sure, {"stands": ""}) == (sure, "")
    assert ts.admit(sure, None) == (sure, "")
    unsure = {**sure, "confidence": 0.3}
    assert ts.admit(unsure, {"stands": "no_reply"}) == (unsure, "")
    assert ts.admit(None, {"stands": "no_reply"}) == (None, "")


# ── the rules hold to his word too ───────────────────────────────────

def test_rule_6_needs_nothing_under_his_no_reply_word_until_a_reopen(world, store, no_local):
    key = talk(store, "Did `response-panel4` get an answer?", "Not yet.")
    e = engine(store, world, hosted=Hosted())
    e.tick()
    row = store.thread_state("main", key)
    assert (row["state"], row["by"], row["reason"]) == ("done", "rule", "You said this needs no reply.")
    # without the owner's word (no host), rule 6 says needs you, as before
    assert ts.decide(store.thread("main", key), ledger=wts.ledger_rows(["response-panel4"], [], db_path=world),
                     now=NOW)[0] == "needs_you"
    reopen(world, "response-panel1")
    e.tick()
    row = store.thread_state("main", key)
    assert (row["state"], row["by"], row["reason"]) == ("needs_you", "rule",
                                                         ts.LEDGER_REASONS["response_needed"])


def test_an_open_task_on_the_thread_stands_outside_his_no_reply_word(world, store, no_local):
    conn = sqlite3.connect(str(world))
    W._row(conn, "task-panel5", "task", "open", "Book the panel room", "conv-panel",
           "robin.vale@example.org", "2026-03-09T09:00:00Z")
    conn.commit()
    conn.close()
    key = talk(store, "Did `response-panel4` get an answer?", "Not yet.")
    engine(store, world, hosted=Hosted()).tick()
    assert store.thread_state("main", key)["state"] == "needs_you"


# ── Not done holds the item and puts the conversation aside ──────────

class WorldCLI:
    """The CLIs a tap runs, against the world's ledger: a hold and its end
    as ledger.py writes them (cmd_hold, cmd_unhold); the rest recorded."""

    def __init__(self, world):
        self.world = world
        self.calls: list[tuple] = []

    def __call__(self, script, *args):
        self.calls.append((script, *args))
        if script != "ledger.py" or args[0] not in ("hold", "unhold"):
            return {"ok": True, "_exit": 0}
        rid = args[args.index("--id") + 1]
        conn = sqlite3.connect(str(self.world))
        conn.row_factory = sqlite3.Row
        row = ledger._row_to_dict(conn.execute("SELECT * FROM ledger WHERE id = ?", (rid,)).fetchone())
        meta = json.loads(conn.execute("SELECT metadata FROM ledger WHERE id = ?", (rid,)).fetchone()[0] or "{}")
        if args[0] == "hold":
            meta["hold"] = {"at": W.NOW_TS, "day": "2026-03-10", "inbound": ledger.latest_inbound(row),
                            "by": "web-chat"}
        else:
            meta["hold"] = {**meta["hold"], "ended": W.NOW_TS}
        conn.execute("UPDATE ledger SET metadata = ? WHERE id = ?", (json.dumps(meta), rid))
        conn.commit()
        conn.close()
        return {"ok": True, "_exit": 0, "id": rid}

    def ran(self, verb: str) -> list[str]:
        return [c[c.index("--id") + 1] for c in self.calls if c[:2] == ("ledger.py", verb)]


VISIT_BRIEF = {"conversation_id": "conv-visit", "subject": "Visit dates", "last_inbound": "2026-03-08T08:00:00Z",
               "messages": [{"id": "m-visit", "own": False, "from": "dana.reyes@example.org",
                             "received": "2026-03-08T08:00:00Z", "gist": "Asks for visit dates."}]}


def visit(world) -> None:
    """An open reply row with nothing of his on it: the rules say needs you."""
    conn = sqlite3.connect(str(world))
    W._row(conn, "response-visit1", "response_needed", "open", "Needs response: Visit dates", "conv-visit",
           "dana.reyes@example.org", "2026-03-08T09:00:00Z", meta={"thread_brief": VISIT_BRIEF})
    conn.commit()
    conn.close()


def new_mail(world) -> None:
    """The other side writes again on the thread: the thread record says so."""
    conn = sqlite3.connect(str(world))
    meta = json.loads(conn.execute("SELECT metadata FROM ledger WHERE id = 'response-visit1'").fetchone()[0])
    meta["thread_brief"] = {**meta["thread_brief"], "last_inbound": "2026-03-10T12:00:00Z"}
    conn.execute("UPDATE ledger SET metadata = ? WHERE id = 'response-visit1'", (json.dumps(meta),))
    conn.commit()
    conn.close()


def not_done(store, e, key) -> dict:
    """The header's Not done on a conversation shown as done, as the route
    writes it (web_frontend.web_set_state), then the engine's tap."""
    seq = store.newest_seq("main", key)
    store.set_thread_state("main", key, "done", "model", "It reads so.", judged_seq=seq)
    before = store.thread_state("main", key)
    row = store.set_thread_state("main", key, "needs_you", "owner", ts.OWNER_REASONS["needs_you"],
                                 judged_seq=seq)
    e.owner_tap("main", key, row, before).join(5)
    return store.thread_state("main", key)


@pytest.fixture
def tap(world, store, no_local, monkeypatch, tmp_path):
    visit(world)
    cli = WorldCLI(world)
    monkeypatch.setattr(wts, "RUN", cli)
    log = tmp_path / "priv" / "item-context" / "shadow.jsonl"
    monkeypatch.setattr(ic, "shadow_on", lambda cfg=None: True)
    monkeypatch.setattr(ic, "shadow_path", lambda: log)
    e = engine(store, world, hosted=Hosted())
    e.observer = wts.observe
    e.changed()  # the watermark
    return {"cli": cli, "e": e, "log": log}


def _held(world) -> bool:
    return ledger.is_held(next(r for r in W.open_rows(world) if r["id"] == "response-visit1"), W.TODAY)


def test_not_done_holds_the_row_and_puts_the_conversation_aside(world, store, tap):
    key = talk(store, "Is `response-visit1` answered?", "Not yet: the dates are still open.")
    tap["e"].tick()
    assert store.thread_state("main", key)["state"] == "needs_you"       # rule 6
    row = not_done(store, tap["e"], key)
    assert tap["cli"].ran("hold") == ["response-visit1"] and _held(world)
    assert (row["state"], row["by"], row["reason"]) == ("waiting", "owner", ts.ASIDE)
    # out of Needs you: the store marks it, the route and the app leave it out
    mine = next(r for r in store.needs() if r["thread_key"] == key)
    assert mine["aside"] is True and mine["state"] == "waiting"
    # a new message from Tacitus alone does not bring it back
    store.add_message("main", mid=None, thread_key=key, author="bot", kind="message",
                      text="Dana asked about the dates again in the thread.", posted_at=NOW - HOUR)
    tap["e"].changed()
    tap["e"].tick()
    row = store.thread_state("main", key)
    assert (row["state"], row["by"], row["reason"]) == ("waiting", "rule", ts.ASIDE)
    # new mail on its thread ends the hold, and brings both back
    new_mail(world)
    assert not _held(world)
    tap["e"].tick()
    row = store.thread_state("main", key)
    assert (row["state"], row["by"]) == ("needs_you", "rule")
    assert not next(r for r in store.needs() if r["thread_key"] == key)["aside"]


def test_a_hold_that_ends_with_nothing_new_brings_his_not_done_back(world, store, tap):
    key = talk(store, "Is `response-visit1` answered?", "Not yet.")
    assert not_done(store, tap["e"], key)["state"] == "waiting"
    tap["e"].tick()
    assert store.thread_state("main", key)["reason"] == ts.ASIDE
    new_mail(world)
    tap["e"].tick()
    row = store.thread_state("main", key)
    assert (row["state"], row["by"], row["reason"]) == ("needs_you", "owner", ts.BACK)


def test_a_hold_that_ends_in_a_close_shows_the_close(world, store, tap):
    key = talk(store, "Is `response-visit1` answered?", "Not yet.")
    not_done(store, tap["e"], key)
    conn = sqlite3.connect(str(world))
    conn.execute("UPDATE ledger SET status = 'completed', closed_at = ? WHERE id = 'response-visit1'",
                 (W.NOW_TS,))
    conn.commit()
    conn.close()
    tap["e"].tick()
    assert store.thread_state("main", key)["state"] == "done"


def test_his_own_message_is_his_work_on_it(world, store, tap):
    key = talk(store, "Is `response-visit1` answered?", "Not yet.")
    not_done(store, tap["e"], key)
    store.add_message("main", mid=None, thread_key=key, author="owner", kind="message",
                      text="Let us answer Dana today.", posted_at=NOW - 120)
    tap["e"].changed()
    assert tap["cli"].ran("unhold") == ["response-visit1"] and not _held(world)
    assert store.thread_state("main", key)["state"] == "working"
    store.add_message("main", mid=None, thread_key=key, author="bot", kind="message",
                      text="Which dates should I offer?", posted_at=NOW - 60)
    tap["e"].changed()
    assert store.thread_state("main", key)["state"] == "needs_you"


def test_a_not_done_with_nothing_to_hold_is_as_before_and_counted(world, store, tap):
    key = talk(store, PLAIN_ASK, PLAIN_ANSWER)
    row = not_done(store, tap["e"], key)
    assert (row["state"], row["by"], row["reason"]) == ("needs_you", "owner", "You tapped Not done.")
    assert tap["cli"].ran("hold") == []
    lines = [json.loads(x) for x in tap["log"].read_text().splitlines()]
    assert [(x["code"], x["what"], x["key"]) for x in lines] == [
        ("not_done_unheld", "unlinked", ic.hashed_key(f"chat:main/{key}"))]


def test_put_aside_is_its_own_mark():
    assert ts.put_aside("waiting", "owner", ts.ASIDE) and ts.put_aside("waiting", "rule", ts.ASIDE)
    assert not ts.put_aside("waiting", "model", "It waits on them.")
    assert not ts.put_aside("needs_you", "owner", ts.ASIDE)


# ── one state for one item: the disagreements, in the shadow ──────────

LEAK = ("panel", "budget", "room", "robin", "example", "conv-", "response-", "task-", "said",
        "main/")


def test_the_conversation_and_its_item_disagree_codes(world, tmp_path):
    hold(world, "task-budget2")
    rows = lambda *ids: wts.ledger_rows(list(ids), [], db_path=world)  # noqa: E731
    threads = [{"state": "done", "by": "model", "ledger": rows("task-room2")},
               {"state": "needs_you", "by": "rule", "ledger": rows("response-budget1")},
               {"state": "needs_you", "by": "rule", "ledger": rows("response-panel4")},
               {"state": "needs_you", "by": "model", "ledger": rows("task-room2")},
               {"state": "done", "by": "owner", "ledger": rows("response-panel1")},
               {"state": "waiting", "by": "model", "ledger": rows("task-budget2")}]
    conn = sqlite3.connect(str(world))
    try:
        found = ic.state_codes(threads, conn=conn, snap=_snap(world))
    finally:
        conn.close()
    assert sorted(found) == sorted([("done_open", "conv:conv-room", "model"),
                                    ("held_needs_you", "conv:conv-budget", "rule"),
                                    ("no_reply_needs_you", "conv:conv-panel", "rule")])
    log = tmp_path / "priv" / "item-context" / "shadow.jsonl"
    lines = ic.log_codes(found, now=W.NOW, path=log)
    assert ic.log_codes(found, now=W.NOW, path=log) == []          # once a day
    assert {(x["code"], x["key"], x["what"]) for x in lines} == {
        ("done_open", ic.hashed_key("conv:conv-room"), "model"),
        ("held_needs_you", ic.hashed_key("conv:conv-budget"), "rule"),
        ("no_reply_needs_you", ic.hashed_key("conv:conv-panel"), "rule")}
    assert not any(w in log.read_text().lower() for w in LEAK)
    rep = ic.report(7, today=W.TODAY, path=log)
    assert rep["by"] == {"thread_state": {"done_open:model": 1, "held_needs_you:rule": 1,
                                          "no_reply_needs_you:rule": 1}}


def test_the_tick_tells_the_shadow_each_state_and_what_was_kept(world, store, keeps, tmp_path,
                                                                 monkeypatch):
    log = tmp_path / "priv" / "item-context" / "shadow.jsonl"
    monkeypatch.setattr(ic, "shadow_on", lambda cfg=None: True)
    monkeypatch.setattr(ic, "shadow_path", lambda: log)
    monkeypatch.setattr(ic, "live_snap", lambda **kw: _snap(world))
    monkeypatch.setattr(wts, "_states_at", [-1e18])
    # its open reply row under his word that no reply goes out: done by rule
    # 6, so no disagreement is left to count
    panel = talk(store, "Did `response-panel4` get an answer?", "Not yet.")
    _unkept(store)
    e = engine(store, world, hosted=Hosted())
    e.observer = wts.observe
    e.tick()
    assert store.thread_state("main", panel)["state"] == "done"
    got = {(json.loads(x)["code"], json.loads(x).get("what")) for x in log.read_text().splitlines()}
    assert got == {("kept_off", "unlinked"), ("kept_code", "unlinked")}
    # on the local route the keep rule is counted too: the owner's own model reads it
    more_rows(world)
    kept = talk(store, KEPT_ASK, KEPT_ANSWER)
    engine(store, world, route="local", model=Local()).tick()
    assert store.thread_state("main", kept)["by"] == "model"
    lines = [json.loads(x) for x in log.read_text().splitlines()]
    assert {"code": "kept_off", "what": "linked", "key": ic.hashed_key(f"chat:main/{kept}")} \
        in [{k: x[k] for k in ("code", "what", "key")} for x in lines]
    assert not any(w in log.read_text().lower() for w in LEAK)
    # with the shadow off, nothing more is written
    monkeypatch.setattr(ic, "shadow_on", lambda cfg=None: False)
    monkeypatch.setattr(wts, "_states_at", [-1e18])
    before = log.read_text()
    store.add_message("main", mid=None, thread_key=panel, author="bot", kind="message", text="Still not.",
                      posted_at=NOW - HOUR)
    e.tick()
    assert log.read_text() == before


# ── the work record names the items of each call ─────────────────────

def test_each_call_names_its_items_their_levels_and_views(world, store, no_local):
    import item_work
    key = talk(store, PANEL_ASK, PANEL_ANSWER)
    budget, plain = _unkept(store)
    framed: list = []

    def local(prompt):
        framed.append(("local", list((item_work._FRAME.get() or {}).get("items") or [])))
        return ANSWER % "waiting"

    def hosted(prompt):
        framed.append(("hosted", list((item_work._FRAME.get() or {}).get("items") or [])))
        return Hosted()(prompt)
    engine(store, world, route="local", model=local, work=wts.work).tick()
    store.add_message("main", mid=None, thread_key=key, author="bot", kind="message", text="More.",
                      posted_at=NOW - HOUR)
    engine(store, world, route="hosted", hosted=hosted, work=wts.work).tick()
    by = {(via, d["key"]): d for via, ds in framed for d in ds}
    one = by[("local", "conv:conv-panel")]
    assert (one["keep"], one["view"]) == ("full", "full") and "response-panel1" in one["rows"]
    assert {p["name"]: p["view"] for p in one["parts"]} == {"conversation": "full", "row": "full",
                                                           "owner_word": "full"}
    assert by[("hosted", "conv:conv-panel")]["ref"] == "c1"
    assert ("local", "conv:conv-budget") in by
    # a conversation that names nothing names no item
    assert all(ds for via, ds in framed if via == "hosted")


# ── a failure in any of this never stops the tick ────────────────────

def test_a_failing_keep_check_keeps_everything_off_the_hosted_model(world, store, no_local, caplog):
    _unkept(store)
    hosted = Hosted()

    def boom(ctxs, reader):
        raise sqlite3.OperationalError("the ledger is gone")
    e = engine(store, world, hosted=hosted, host=False, about=boom)
    with caplog.at_level("WARNING", logger="chat.web.state"):
        out = e.tick()
    assert (out["hosted_threads"], out["kept_code"]) == (0, 2) and hosted.prompts == []
    assert any("could not be read" in r.getMessage() for r in caplog.records)
    # the real about over a ledger that cannot be opened fails the same way
    gone = world.parent / "gone" / "ledger.db"
    e = engine(store, gone, hosted=hosted)
    e.ledger = _ledger(world)
    store.add_message("main", mid=None, thread_key=_unkept(store)[0], author="bot", kind="message",
                      text="Later.", posted_at=NOW - HOUR)
    assert e.tick()["hosted_threads"] == 0 and hosted.prompts == []


def test_a_failing_observer_or_record_frame_never_stops_the_tick(world, store, no_local):
    key = talk(store, PANEL_ASK, PANEL_ANSWER)

    def boom(*a, **k):
        raise RuntimeError("no store")
    e = engine(store, world, route="local", model=Local("needs_you"), work=boom)
    e.observer = boom
    out = e.tick()
    assert out["model_calls"] == 1 and store.thread_state("main", key)["state"] == "done"


# ── how often each way applies, on the made-up conversations ─────────

def fixture_conversations(store, world, monkeypatch) -> dict[str, str]:
    """Ten conversations the rules leave to a model, one of each shape."""
    more_rows(world)
    keys = {"budget": talk(store, BUDGET_ASK, BUDGET_ANSWER),
            "plain": talk(store, PLAIN_ASK, PLAIN_ANSWER),
            "kept": talk(store, KEPT_ASK, KEPT_ANSWER),
            "facts": talk(store, "And `task-facts2`?", "The room number is still missing."),
            "summary": talk(store, "And `task-summary2`?", "The slot is booked."),
            "panel": talk(store, PANEL_ASK, PANEL_ANSWER),
            "room": talk(store, "Is `task-room2` booked?", "Not yet."),
            "tour": talk(store, "Is `deadline-tour2` met?", "The headcount is due Thursday."),
            "alert": talk(store, "Who wrote this?", "The lab tour organizer.")}
    # the reply it asked for went out from Action requests; then he wrote again
    card = talk(store, "Draft the answer to the applicant.", "It is in Action requests.")
    store.add_message("dm", mid=None, thread_key=None, author="bot", kind="status", text=":outbox_tray: Sent.",
                      card={**SEND, "ea_channel": "main", "thread_ts": card}, posted_at=NOW - 4 * HOUR)
    keys["card"] = card
    monkeypatch.setattr(wts, "thread_keys", lambda: {("main", keys["alert"]): ["conv-tour"]})
    return keys


@pytest.mark.parametrize("install,want", [
    ("no local model", {"hosted": 6, "local": 0, "code": 4}),
    ("local model answers", {"hosted": 5, "local": 5, "code": 0}),
    ("local model down", {"hosted": 5, "local": 0, "code": 5})])
def test_how_many_fixture_conversations_go_each_way(world, store, monkeypatch, install, want):
    keys = fixture_conversations(store, world, monkeypatch)
    monkeypatch.setattr(wts, "keeps_mail", lambda: install != "no local model")
    hosted = Hosted()
    kept = None if install == "no local model" else Local("waiting" if install == "local model answers" else None)
    out = engine(store, world, hosted=hosted, kept=kept).tick()
    assert out["open"] == len(keys) == 10
    assert {"hosted": out["hosted_threads"], "local": out["kept_local"], "code": out["kept_code"]} == want
    sent = hosted.prompts[0]
    assert not any(w in sent for w in KEPT_WORDS + ("room number", "slot is booked"))


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
