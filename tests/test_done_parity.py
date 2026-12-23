"""Done is one verb, whatever surface it is pressed or said on.

A row closed on Home, by a card's button (the close card, the Send
card's "Done: handled"), by the conversation header's Done, in chat by the
owner's own words and by the typed "done" of a quick answer goes through
the same closing function (closure.settle or
closure.confirm, then ledger.write_close) and leaves the same record.
Slack has no Home and no header: its Done is the same cards (their
handlers are registered once, for every front end) and the same words in
chat, so those two entries are its entries too.

Each test here builds the same made-up world on a scratch ledger, drives
one surface's own entry point with the ledger's command line run for
real, and reads what it left (record()):

  the row       closed, with a close time; its proposal, claims and hold
                gone; closed at once on the owner's own act (a decisive
                close under one of closure.USER_SIGNALS)
  the thread    the earlier detector row of the same mail thread closed
                with it; a row on another thread untouched
  the history   one close event for the row, and for a row that looked
                done the one verdict the hill climb reads: its proposal
                was right
  the mail      the same archive calls
  Home          the close is the owner's ("you")
  where         the row's history says where he pressed or said it: home,
                card or chat
  the miss      a close the owner had to state, on a row nothing had
                proposed, is a missed closure; the surfaces whose code
                writes that log all write it, and the chat lane's close is
                logged by its own step (the EA's operating file)

Every surface's record must be the same, but for where it happened. A
surface that differs fails here by name.

Made-up rows only; nothing is read from or written to a real ledger.
"""
from __future__ import annotations

import io
import json
import os
import sqlite3
import sys
import tempfile
import types
from contextlib import redirect_stdout
from datetime import date
from pathlib import Path

import pytest

# preprocess.py makes its state dir at import: a sandbox first.
os.environ["EA_DIR"] = tempfile.mkdtemp(prefix="ea-test-done-parity-")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))
sys.path.insert(0, str(ROOT / "tests"))

import cases  # noqa: E402
import closure  # noqa: E402
import closure_policy  # noqa: E402
import home_fixtures as F  # noqa: E402
import home_items as I  # noqa: E402
import home_screen as H  # noqa: E402
import ledger  # noqa: E402
import quick_answers  # noqa: E402
import web_thread_state as wts  # noqa: E402

NOW = "2026-11-20T17:00:00Z"
SINCE = "2026-11-17T09:00:00Z"
EARLIER = "2026-11-16T09:00:00Z"
ROW = "deadline-w1"            # a row Home's made-up sources list
SIBLING = "response-w0"        # an earlier detector row on its mail thread
OTHER = "task-other"
CONV = "conv-w1"
PROPOSAL = {"signal": "calendar_event_match", "signals": ["calendar_event_match"],
            "why": "The reviews went in", "actor": "code:scrub", "evidence": None, "evidence_ts": "",
            "first_at": SINCE, "at": SINCE, "carded": ""}
WORDS = "the reviews are all in now"


# ── the world ─────────────────────────────────────────────────────────

class World:
    def __init__(self, monkeypatch, tmp_path):
        self.mp, self.tmp = monkeypatch, tmp_path
        self.archived: list = []
        self.logged: list = []
        self.feedback: list = []

    def cli(self, *argv, owner: bool = True, run: str = "", stdin: str = "") -> dict:
        """ledger.py's own command line, in this process, as the owner or
        as a chat lane (`run`: the turn's id)."""
        self.mp.setattr(ledger, "_is_owner", lambda: owner)
        if run:
            self.mp.setenv("EA_RUN_ID", run)
        else:
            self.mp.delenv("EA_RUN_ID", raising=False)
        self.mp.setattr(sys, "argv", ["ledger.py", *[str(a) for a in argv]])
        self.mp.setattr(sys, "stdin", io.StringIO(stdin))
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = ledger.main()
        self.mp.setattr(ledger, "_is_owner", lambda: True)
        self.mp.delenv("EA_RUN_ID", raising=False)
        lines = [x for x in buf.getvalue().strip().splitlines() if x.strip()]
        try:
            out = json.loads(lines[-1]) if lines else {}
        except ValueError:
            out = json.loads(buf.getvalue()[buf.getvalue().find("{"):])
        return {**out, "_exit": rc}

    def run(self, script: str, *args) -> dict:
        """web_thread_state.RUN: the CLIs the web chat runs."""
        if script == "ledger.py":
            return self.cli(*args)
        if script == "log_missed_closure.py":
            self.logged.append(dict(zip(args[0::2], args[1::2])).get("--ledger-id"))
            return {"ok": True, "_exit": 0}
        if script == "item_feedback.py":
            self.feedback.append(args)
            return {"ok": True, "_exit": 0}
        raise AssertionError(f"an unexpected CLI: {script}")


def _schema(path) -> None:
    conn = sqlite3.connect(str(path))
    conn.executescript(ledger.SCHEMA)
    for m in ledger.MIGRATIONS:
        try:
            conn.execute(m)
        except sqlite3.OperationalError:
            pass
    closure.ensure_schema(conn)
    conn.commit()
    conn.close()


def _put(rid: str, **cols) -> None:
    row = {"type": "task", "status": "open", "description": f"desc {rid}", "date_identified": SINCE,
           "last_action": "first seen", "notes": "", "metadata": {}, "created_at": SINCE,
           "updated_at": SINCE, **cols}
    row["metadata"] = json.dumps(row["metadata"])
    c = sqlite3.connect(str(ledger.DB_PATH))
    c.execute(f"INSERT INTO ledger (id, {', '.join(row)}) VALUES (?{', ?' * len(row)})",
              (rid, *row.values()))
    c.commit()
    c.close()


@pytest.fixture
def world(tmp_path, monkeypatch):
    import resident_io as rio
    state = tmp_path / "state"
    state.mkdir()
    path = state / "obligations-ledger.db"
    _schema(path)
    w = World(monkeypatch, tmp_path)
    monkeypatch.setattr(ledger, "DB_PATH", path)
    monkeypatch.setattr(ledger, "_install_tree", lambda: tmp_path / "no-tree")
    monkeypatch.setattr(rio, "_owner_check", lambda: False)
    monkeypatch.setattr(ledger, "_is_owner", lambda: True)
    monkeypatch.setattr(ledger, "_row_written", lambda rid, created: None)
    for mod in (ledger, closure, cases):
        monkeypatch.setattr(mod, "_now", lambda: NOW)
    monkeypatch.setattr(ledger, "local_today", lambda: date(2026, 11, 20))
    monkeypatch.setattr(ledger, "_close_moves_mail", lambda: True)
    monkeypatch.setattr(ledger, "_archive_email",
                        lambda mid: w.archived.append(("message", mid)) or {"archived": True, "new_id": mid})
    monkeypatch.setattr(ledger, "_archive_conversation",
                        lambda conv: w.archived.append(("thread", conv)) or {"archived": True})
    monkeypatch.setattr(closure_policy, "demote_now", lambda signal, how, entry_id="": None)
    monkeypatch.setattr(closure_policy, "state", lambda signal: "")
    monkeypatch.setattr(wts, "RUN", w.run)
    for var in ("EA_RUN_ID", "EA_PLUGIN_NAME", "EA_ROOM_PROJECT"):
        monkeypatch.delenv(var, raising=False)
    return w


def build(world, *, proposed: bool) -> None:
    """The same rows for every surface: the row Done is pressed on (held
    once, with or without a close proposal), an earlier detector row on
    its mail thread, and a row on another thread."""
    meta = {"hold": {"at": SINCE, "day": "2026-11-17", "inbound": "", "by": "owner", "ended": SINCE}}
    if proposed:
        meta["close_proposal"] = dict(PROPOSAL)
    _put(ROW, type="deadline", conversation_id=CONV, source_message_id="msg-w1", metadata=meta)
    _put(SIBLING, type="response_needed", conversation_id=CONV, source_message_id="msg-w0",
         date_identified=EARLIER, created_at=EARLIER)
    _put(OTHER, conversation_id="conv-other")
    if proposed:
        conn = ledger.guarded_connect(ledger.DB_PATH)
        closure.record_event(conn, ROW, "propose", tier="proposal", signal="calendar_event_match",
                             actor="code:scrub", ts=SINCE)
        conn.commit()
        conn.close()


def _entry(rid: str) -> dict:
    conn = ledger.guarded_connect(ledger.DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        return ledger._row_to_dict(conn.execute("SELECT * FROM ledger WHERE id = ?", (rid,)).fetchone())
    finally:
        conn.close()


def record(world) -> dict:
    """What a Done left, in the terms every surface must agree on."""
    conn = ledger.guarded_connect(ledger.DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        rows = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM ledger")}
        events = [dict(e) for e in conn.execute("SELECT * FROM ledger_events ORDER BY seq")]
        verdicts = sorted((d.signal, d.right, d.entry) for d in closure_policy.decisions(conn))
    finally:
        conn.close()
    row = rows[ROW]
    meta = json.loads(row["metadata"] or "{}")
    by = meta.get("closed_by") or {}
    sib = json.loads(rows[SIBLING]["metadata"] or "{}").get("closed_by") or {}
    closes = [e for e in events if e["entry_id"] == ROW and e["kind"] == "close"]
    return {
        "status": row["status"], "closed": bool(row["closed_at"]),
        "tier": by.get("tier"), "owners_act": by.get("signal") in closure.USER_SIGNALS,
        "left_on_the_row": sorted(k for k in ("close_proposal", "close_claim", "reject_claim")
                                  if k in meta),
        "archived_flag": bool(row["email_archived"]),
        "sibling": (rows[SIBLING]["status"], sib.get("signal"), sib.get("with")),
        "other": rows[OTHER]["status"],
        "close_events": [(e["tier"], e["signal"] in closure.USER_SIGNALS) for e in closes],
        "verdicts": verdicts,
        "mail": sorted(world.archived),
        "home_says": H._closed_by(row),
        "where": [json.loads(e["evidence"] or "{}").get("surface") for e in closes],
    }


# ── each surface's own entry point ────────────────────────────────────

def _log():
    return types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None,
                                 error=lambda *a, **k: None, debug=lambda *a, **k: None)


def _as_subprocess(world):
    """subprocess.run for the bot's own `python3 ledger.py <verb>` calls,
    answered by the same command line in this process."""
    import subprocess

    def run(argv, **kw):
        out = world.cli(*argv[2:], stdin=kw.get("input") or "")
        return types.SimpleNamespace(returncode=out.pop("_exit"), stdout=json.dumps(out), stderr="")
    world.mp.setattr(subprocess, "run", run)


def _close_card_ns(world) -> dict:
    import test_closure_policy as T
    ns = T._bot_ns({})
    ns["_ledger_cli"] = world.cli
    return ns


def on_home(world, *, proposed: bool) -> None:
    """Home's Done: the tap, its Undo window, then the write."""
    import test_home_items as T
    src = F.sources()
    if proposed:
        src.rows[ROW]["close_proposal"] = dict(PROPOSAL)
    _fe, h, _bot, clock = T.home(src=lambda tz: src)
    out, _after = h.act(f"item:{ROW}", "done")
    assert out["ok"], out
    clock[0] += I.UNDO_S
    h.tick()
    h.acts.commit_due()


def on_homes_close_item(world, *, proposed: bool) -> None:
    """Home's Done on the item a close proposal makes: the hook the bot
    wires to the close card's own Done (close_cards._home_close)."""
    assert _close_card_ns(world)["_home_close"](ROW, False)["ok"]


def on_the_close_card(world, *, proposed: bool) -> None:
    """The close card's Done button."""
    ns = _close_card_ns(world)
    ev = types.SimpleNamespace(value={"ledger_id": ROW, "batch": "", "ledger_ids": [ROW]},
                               card=types.SimpleNamespace(channel="dm", id="m1"))
    ns["handle_close_all_proposed"](ev)


def on_the_send_card(world, *, proposed: bool) -> None:
    """The Send card's "Done: handled" for a draft that names the row."""
    import bot_source
    ns = {"SCRIPT_DIR": ROOT, "json": json, "log": _log(), "datetime": __import__("datetime").datetime,
          "timezone": __import__("datetime").timezone, "_LEDGER_OPEN_STATUSES": ("open", "follow_up", "snoozed"),
          "FRONTEND": types.SimpleNamespace(post=lambda **kw: None)}
    for first, last in (("_close_ledger_row", "_close_ledger_row"),
                        ("_close_ledger_for_conversation", "_close_ledger_for_conversation"),
                        ("_DRAFT_OUTCOMES", "_close_ledger_for_draft")):
        exec(compile(bot_source.defs(first, last), "bot[drafts]", "exec"), ns)
    ns["_ledger_rows_for_draft"] = lambda draft_id: ([_entry(ROW)], [])
    ns["_propose_ledger_row"] = lambda *a, **k: None
    ns["_new_ask_reply_signal"] = lambda rid: ""
    _as_subprocess(world)
    ns["_close_ledger_for_draft"]("dm", "t1", CONV, "draft-1", how="handled", announced=[])


def _tap(world, said: str = "") -> None:
    entries = [_entry(ROW)]
    ctx = {"ledger": [{"id": ROW}], "messages": [], "channel_row": {"kind": "thread"}}
    plan = wts.writeback_plan(ctx, "done", now=0.0, entries=entries)
    assert plan["ops"] and {op for op, _ in plan["ops"]} <= set(quick_answers.DONE_OPS), plan
    wts.run_writeback({**plan, "surface": "chat", **({"said": said} if said else {})})


def in_the_header(world, *, proposed: bool) -> None:
    """The conversation header's Done: the tap's plan, then its write."""
    _tap(world)


def by_a_typed_done(world, *, proposed: bool) -> None:
    """A quick answer's typed "done" in an item's conversation: the same
    plan as the header's tap, with his own words."""
    _tap(world, said="done")


def in_chat_by_his_words(world, *, proposed: bool) -> None:
    """The owner says it in chat (the web chat or Slack): the lane's close
    on his words, a claim, then the bot's check of them when the turn ends
    (_settle_turn_claims)."""
    import bot_source
    got = world.cli("close", "--id", ROW, "--user-said", WORDS, "--note", "Done, per the user.",
                    owner=False, run="chat-run-1")
    assert got.get("action") == "claimed", got
    ns = {"json": json, "SCRIPT_DIR": ROOT, "log": _log(), "_ledger_cli": world.cli,
          "_owner_words": lambda channel, thread_ts: [f"ok, {WORDS}, thanks"],
          "FRONTEND": types.SimpleNamespace(post=lambda **kw: None),
          "_chat": __import__("preprocessor.chat", fromlist=["card_text"])}
    exec(compile(bot_source.defs("_settle_turn_claims", "_settle_turn_claims"), "bot[claims]", "exec"), ns)
    _as_subprocess(world)
    done = ns["_settle_turn_claims"]("chat-run-1", "dm", "t1")
    assert [c["id"] for c in done.get("closed") or []] == [ROW], done


# name -> (the entry point, where the row's history says it happened,
# whether its own code logs a close nothing had proposed as a miss)
ON_A_ROW_THAT_LOOKED_DONE = {
    "Home": (on_home, "home"),
    "Home's close item": (on_homes_close_item, "home"),
    "the close card": (on_the_close_card, "card"),
    "the conversation header": (in_the_header, "chat"),
    "a typed done": (by_a_typed_done, "chat"),
    "chat, his own words": (in_chat_by_his_words, "chat"),
}
# The chat lane's close is logged as a miss by the lane's next step (the
# EA's operating file, "User-stated closure is a bug: log it"); the Send
# card's "Done: handled" answers a draft Tacitus made, which is no miss.
ON_ANY_OTHER_ROW = {
    "Home": (on_home, "home", True),
    "the Send card": (on_the_send_card, "card", False),
    "the conversation header": (in_the_header, "chat", True),
    "a typed done": (by_a_typed_done, "chat", True),
    "chat, his own words": (in_chat_by_his_words, "chat", False),
}


def _drive(world, drive, *, proposed: bool) -> dict:
    build(world, proposed=proposed)
    drive(world, proposed=proposed)
    return record(world)


# ── the parity ────────────────────────────────────────────────────────

WANT_PROPOSED = {
    "status": "completed", "closed": True, "tier": "decisive", "owners_act": True,
    "left_on_the_row": [], "archived_flag": True,
    "sibling": ("completed", "detector_sibling", ROW), "other": "open",
    "close_events": [("decisive", True)],
    "verdicts": [("calendar_event_match+work", True, ROW)],
    "mail": [("message", "msg-w1"), ("thread", CONV)],
    "home_says": "you",
}
WANT_PLAIN = {**WANT_PROPOSED, "verdicts": []}


@pytest.mark.parametrize("name", list(ON_A_ROW_THAT_LOOKED_DONE))
def test_done_on_a_row_that_looked_done_leaves_the_same_record(world, name):
    drive, where = ON_A_ROW_THAT_LOOKED_DONE[name]
    got = _drive(world, drive, proposed=True)
    assert got.pop("where") == [where], name
    assert got == WANT_PROPOSED, name
    assert world.logged == [], f"{name}: a proposal that was right is no missed closure"


@pytest.mark.parametrize("name", list(ON_ANY_OTHER_ROW))
def test_done_on_any_other_row_leaves_the_same_record(world, name):
    drive, where, logs = ON_ANY_OTHER_ROW[name]
    got = _drive(world, drive, proposed=False)
    assert got.pop("where") == [where], name
    assert got == WANT_PLAIN, name
    assert world.logged == ([ROW] if logs else []), name


def test_every_surface_reaches_the_one_close_door(world, monkeypatch):
    """Each surface's Done ends in ledger.write_close for the row, once,
    through closure's own close (settle or confirm): no surface writes the
    row another way."""
    seen: dict[str, list] = {}
    real_write, real_close = ledger.write_close, closure._close_row
    cases_ = [(n, v[0], True) for n, v in ON_A_ROW_THAT_LOOKED_DONE.items()] \
        + [(n, v[0], False) for n, v in ON_ANY_OTHER_ROW.items()]
    for name, drive, proposed in cases_:
        path = world.tmp / "state" / "obligations-ledger.db"
        path.unlink()
        _schema(path)
        world.archived.clear()
        calls: list = []

        def write(db, entry_id, _calls=calls, **kw):
            _calls.append(("write_close", entry_id, kw["signal"]))
            return real_write(db, entry_id, **kw)

        def close(conn, row, _calls=calls, **kw):
            _calls.append(("closure", row["id"], kw["signal"]))
            return real_close(conn, row, **kw)
        monkeypatch.setattr(ledger, "write_close", write)
        monkeypatch.setattr(closure, "_close_row", close)
        _drive(world, drive, proposed=proposed)
        seen[f"{name}/{'looked done' if proposed else 'plain'}"] = calls
    assert len(seen) == len(cases_)
    for key, calls in seen.items():
        mine = [c for c in calls if c[1] == ROW]
        assert [c[0] for c in mine] == ["closure", "write_close"], (key, calls)
        assert mine[0][2] == mine[1][2] and mine[0][2] in closure.USER_SIGNALS, (key, calls)
        assert ("write_close", SIBLING, "detector_sibling") in calls, (key, calls)


def test_the_cards_handlers_are_the_same_on_every_front_end():
    """Slack's Done is the cards and the words in chat. A card's handler
    is registered by its action id alone (`app.action`), with no front end
    in its name or its body, so the Slack card runs the code this file
    drives."""
    import bot_source
    for first in ("handle_close_all_proposed", "_confirm_proposed", "_home_close",
                  "_close_ledger_row", "_settle_turn_claims"):
        text = bot_source.defs(first, first)
        assert "FRONTEND.name" not in text and "slack" not in text.lower(), first
    assert '@app.action("close_all_proposed")' in bot_source.defs("handle_close_all_proposed",
                                                                  "handle_close_all_proposed")
