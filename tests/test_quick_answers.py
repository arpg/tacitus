"""Quick answers (preprocessor/quick_answers.py): a few fixed phrases the bot
answers in code, with no model, when the conversation gives each one meaning.

What must hold: only the whole message matches, never a phrase inside a
longer one, a quoted one or a question; "done" closes through the Done
button's own planner and write-back, with the owner's words and the
missed-closure log, and only when one row is open and no card waits;
"cancel" runs the card's own Cancel handler, and only that; "send it"
points at the card and presses nothing; "try again" runs the failed
message once more, only after a failure the bot recorded; nothing here can
mint or use a confirmation token; the setting turns the step off; each use
is recorded. Every name, address and id here is made up.
"""
from __future__ import annotations

import ast
import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))
sys.path.insert(0, str(ROOT))

import chat  # noqa: E402
from chat import thread_state as ts  # noqa: E402
from chat.web_frontend import WebStore  # noqa: E402
import dispatch_log as dl  # noqa: E402
import ea_config  # noqa: E402
import quick_answers as qa  # noqa: E402
import web_thread_state as wts  # noqa: E402

import bot_source  # noqa: E402  (the bot's source, its parts included)
BOT_SRC = bot_source.text()
OWNER = "UOWNER1"


def _fn_src(name: str) -> str:
    """One top-level function of the bot: up to the next column-0 def or
    decorator."""
    start = BOT_SRC.index(f"\ndef {name}(")
    ends = [i for i in (BOT_SRC.find("\ndef ", start + 1), BOT_SRC.find("\n@", start + 1)) if i > 0]
    return BOT_SRC[start:min(ends)]


# ── the matcher ───────────────────────────────────────────────────────

def test_every_listed_phrase_matches_its_action_and_only_it():
    seen = {}
    for action, phrases in qa.PHRASES.items():
        assert action in qa.ACTIONS
        for p in phrases:
            assert p == qa.normalize(p), f"{p!r} is not written as normalize leaves it"
            assert p not in seen, f"{p!r} is in {seen.get(p)} and {action}"
            seen[p] = action
            assert qa.match(p) == action
            assert qa.match(p.upper() + "!") == action
            assert qa.match(f"  {p.capitalize()}.  ") == action


def test_the_forms_the_owner_types_match():
    assert qa.match("Done.") == "done"
    assert qa.match("This is done!") == "done"
    assert qa.match("That’s done") == "done"
    assert qa.match("Sent") == "done"
    assert qa.match("Cancel that.") == "cancel"
    assert qa.match("Never mind") == "cancel"
    assert qa.match("Send it") == "approve"
    assert qa.match("Yes, send it.") == "approve"
    assert qa.match("Try again") == "retry"
    assert qa.match("RETRY") == "retry"


@pytest.mark.parametrize("text", [
    "done but check the date",            # a listed phrase inside a longer message
    "this is done, thanks Avery",
    "please mark the visa form done",
    "done?", "is it done?", "is this done",  # a question
    '"done"', "'done'", "`done`", "> done",  # a quoted phrase
    "not done", "undone", "doneish", "done done",
    "send it to Robin too", "cancel the meeting with Robin", "cancel?",
    "try again later", "again?", "continue",
    "yes", "go ahead", "ok", "",
])
def test_near_misses_fall_through(text):
    assert qa.match(text) == "", text


def test_the_lists_hold_no_approval_words_that_answer_a_question():
    # "yes" or "go ahead" answer the assistant's own question: the model's.
    for word in ("yes", "go ahead", "sounds good", "ok", "sure"):
        assert qa.match(word) == ""


# ── a scratch conversation ────────────────────────────────────────────

NOW = time.time()


@pytest.fixture
def store(tmp_path):
    s = WebStore(tmp_path / "webchat.sqlite")
    s.upsert_channel("main", "ea", "main")
    s.upsert_channel("dm", "dm", "dm")
    yield s
    s.close()


def send_card(origin_channel="main", origin_key="", kind="send"):
    ids = {"send": ("approve_send", ":outbox_tray: Send", "cancel_send"),
           "event": ("approve_event", ":calendar: Create", "cancel_event"),
           "update": ("approve_event_update", ":calendar: Reschedule", "cancel_event_update"),
           "close": ("close_proposed", ":white_check_mark: Done", "keep_open_proposed")}[kind]
    value = {"thread_ts": origin_key, "ea_channel": origin_channel, "draft_id": "AAMkD1="}
    return {"kind": kind, "title": ":lock: *Confirm*", "ea_channel": origin_channel,
            "thread_ts": origin_key, "fields": [], "body": "",
            "actions": [{"id": ids[0], "label": ids[1], "value": value, "style": "primary",
                         "word": "send"},
                        {"id": ids[2], "label": "Cancel", "value": value, "style": "danger",
                         "word": "cancel"}]}


def conversation(store, rows=(), *, words="done", at=None):
    """The owner's ask, the bot's answer naming each row's id, then the
    owner's quick message. Returns (thread key, the quick message's id)."""
    at = NOW - 3 * 3600 if at is None else at
    first = store.add_message("main", mid=None, thread_key=None, author="owner", kind="message",
                              text="Please file the signed form with the department.",
                              posted_at=at)
    key = first["thread_key"]
    ids = " ".join(f"`{r['id']}`" for r in rows)
    store.add_message("main", mid=None, thread_key=key, author="bot", kind="message",
                      text=f"Filed as {ids}." if rows else "Noted.", posted_at=at + 60)
    msg = store.add_message("main", mid=None, thread_key=key, author="owner", kind="message",
                            text=words, posted_at=at + 120)
    return key, msg["id"]


def _row(rid, status="open", conv="AAQkconv1=", **kw):
    return {"id": rid, "type": "task", "status": status, "conversation_id": conv,
            "description": f"File the form ({rid[-4:]})", **kw}


class FakeLedgerCLI:
    """The CLIs the Done write-back runs, recorded; each answers as it would."""

    def __init__(self, fail=False):
        self.calls: list[tuple] = []
        self.fail = fail

    def __call__(self, script, *args):
        self.calls.append((script, *args))
        if script == "ledger.py":
            if self.fail:
                return {"ok": False, "_exit": 1, "error": "locked"}
            return {"ok": True, "_exit": 0, "action": {"close": "closed"}.get(args[0], "updated")}
        if any("request-confirm" in str(a) for a in args):
            raise AssertionError("a quick answer asked for a confirmation token")
        return {"ok": True, "_exit": 0}


class Harness:
    """The step's hooks over the scratch store: the Done button's real
    planner and write-back (web_thread_state, with the ledger CLI faked),
    the bot's real Cancel handlers, and records of every post and press."""

    def __init__(self, store, rows, monkeypatch, tmp_path, *, cli=None):
        self.store, self.rows = store, list(rows)
        self.cli = cli or FakeLedgerCLI()
        monkeypatch.setattr(wts, "RUN", self.cli)
        monkeypatch.setattr(wts, "_entries", lambda ids, db_path=None: [
            r for r in self.rows if r["id"] in set(ids)])
        self.card_status: list[tuple] = []
        monkeypatch.setattr(wts, "CARD_STATUS", lambda ch, mid, text: self.card_status.append(
            (ch, mid, text)))
        self.posts: list[tuple] = []
        self.cards: list[tuple] = []
        self.presses: list = []
        self.handler_posts: list[tuple] = []
        self.registry = chat.HandlerRegistry()
        for action, name in (("cancel_send", "handle_cancel_send"),
                             ("cancel_event", "handle_cancel_event"),
                             ("cancel_event_update", "handle_cancel_event_update"),
                             ("approve_send", None), ("approve_event", None)):
            self.registry.action(action)(self._bot_handler(name) if name else self._never(action))
        self.states = ts.ThreadStates(lambda: store, ledger=lambda ids, convs: [
            {k: r[k] for k in ("id", "type", "status", "conversation_id")} for r in self.rows
            if r["id"] in ids or r["conversation_id"] in convs])
        self.failures = qa.Failures(tmp_path / "priv" / "failed-turns.json")
        self.links: list[tuple] = []

    def _never(self, action):
        def run(ev):
            raise AssertionError(f"a quick answer pressed {action}")
        return run

    def _bot_handler(self, name):
        """The bot's own handler, run with stubs for what it touches."""
        replaced = self.card_status

        class Front:
            def post(_self, channel=None, thread_ts=None, text="", **kw):
                self.handler_posts.append((channel, thread_ts, text))

        ns = {"_verify_button_user": lambda ev: ev.user_id == OWNER,
              "_replace_buttons_with_status": lambda ch, mid, text: replaced.append((ch, mid, text)),
              "_drop_button_payload": lambda ref: None, "_wait_for_delete": lambda *a: False,
              "FRONTEND": Front(), "log": None}
        exec(_fn_src("_card_value"), ns)
        exec(_fn_src("_mail_client_name"), ns)
        exec(_fn_src(name), ns)
        return ns[name]

    def press(self, ev):
        # The bot's own guard (_quick_hooks): only a Cancel reaches a handler.
        self.presses.append(ev.action_id)
        if ev.action_id not in qa.CANCEL_ACTIONS:
            return False
        return self.registry.dispatch_action(ev)

    def hooks(self):
        def context(channel, key):
            got = self.states.contexts([(channel, key)])
            return got[0] if got else None

        def link(channel, mid):
            self.links.append((channel, mid))
            return f"https://chat.example.test/#/{channel}/{mid}"
        return qa.Hooks(
            store=self.store, context=context,
            plan=lambda ctx, now: wts.writeback_plan(ctx, "done", now=now),
            write_back=wts.run_writeback,
            item_name=lambda lid: next((r["description"] for r in self.rows if r["id"] == lid), "the item"),
            post=lambda ch, key, text: self.posts.append((ch, key, text)),
            post_card=lambda ch, key, title, actions: self.cards.append((ch, key, title, actions)),
            press=self.press, link=link, failures=self.failures, owner_id=OWNER)

    def answer(self, action, key, msg_id, words=None, now=None):
        return qa.QuickAnswers(self.hooks()).answer(
            action, "main", key, msg_id, words or action, now=now or time.time())


@pytest.fixture
def harness(store, monkeypatch, tmp_path):
    def make(rows=(), **kw):
        return Harness(store, rows, monkeypatch, tmp_path, **kw)
    return make


def _join_logs():
    for t in list(wts.LOGGING):
        t.join(timeout=10)


# ── done ──────────────────────────────────────────────────────────────

def test_done_closes_the_one_open_row_as_the_done_button_does(store, harness):
    rows = [_row("task-Qa1=")]
    h = harness(rows)
    key, mid = conversation(store, rows, words="this is done")
    got = h.answer("done", key, mid, "this is done")
    _join_logs()
    assert (got.outcome, got.why, got.ledger_id) == ("answered", "close", "task-Qa1=")
    assert h.cli.calls[0] == ("ledger.py", "close", "--id", "task-Qa1=", "--user-said",
                              "this is done", "--note", wts.WEB_DONE_NOTE, "--surface", "chat")
    # the missed-closure log, with his words,
    # after the answer
    assert h.cli.calls[1:] == [("log_missed_closure.py", "--ledger-id", "task-Qa1=",
                                "--user-message", "this is done", "--source", "web-chat",
                                "--quiet")]
    ((ch, k, title, actions),) = h.cards
    assert (ch, k) == ("main", key) and "Done:" in title and "File the form (Qa1=)" in title
    assert actions == [(qa.REOPEN_ACTION, ":leftwards_arrow_with_hook: Not done",
                        {"ledger_id": "task-Qa1=", "quick": 1})]
    assert not h.posts and not h.presses
    assert "task-Qa1=" in got.note and '"this is done"' in got.note


def test_the_missed_closure_log_does_not_hold_the_answer(store, harness):
    rows = [_row("task-Qa2=")]
    gate = __import__("threading").Event()

    class SlowLog(FakeLedgerCLI):
        def __call__(self, script, *args):
            if script == "log_missed_closure.py":
                gate.wait(10)
            return super().__call__(script, *args)
    h = harness(rows, cli=SlowLog())
    key, mid = conversation(store, rows)
    got = h.answer("done", key, mid)
    assert got.outcome == "answered" and h.cards   # answered while the log still waits
    assert [c[0] for c in h.cli.calls] == ["ledger.py"]
    gate.set()
    _join_logs()
    assert [c[0] for c in h.cli.calls] == ["ledger.py", "log_missed_closure.py"]


def test_the_done_button_keeps_its_own_words(monkeypatch):
    cli = FakeLedgerCLI()
    monkeypatch.setattr(wts, "RUN", cli)
    wts.run_writeback({"action": "close", "ops": [("close", "task-Qa3=")]})
    assert cli.calls[0][5] == wts.WEB_DONE_PHRASE and cli.calls[1][4] == wts.WEB_DONE_PHRASE


@pytest.mark.parametrize("rows,why", [
    ([_row("task-Qa4="), _row("task-Qa5=", conv="AAQkother=")], "ambiguous"),
    ([_row("task-Qa6="), _row("task-Qa7=")], "close with 2 rows"),
    ([], "none"),
    ([_row("task-Qa8=", status="completed")], "none"),
])
def test_done_falls_through_unless_exactly_one_row_is_open(store, harness, rows, why):
    h = harness(rows)
    key, mid = conversation(store, rows)
    got = h.answer("done", key, mid)
    assert got.outcome == "" and why in got.why
    assert not h.cli.calls and not h.posts and not h.cards


def test_done_falls_through_while_a_card_waits(store, harness):
    rows = [_row("task-Qa9=")]
    h = harness(rows)
    key, mid = conversation(store, rows, words="sent")
    store.add_message("dm", mid=None, thread_key=None, author="bot", kind="card",
                      text="Confirm send", card=send_card("main", key))
    got = h.answer("done", key, mid, "sent")
    assert got.outcome == "" and "card" in got.why
    assert not h.cli.calls and not h.cards


def test_done_on_a_looks_done_card_confirms_its_row(store, harness):
    rows = [_row("task-Qb1=", close_proposal={"signal": "inbound_ack", "why": "acknowledged"})]
    h = harness(rows)
    key, mid = conversation(store, rows)
    card = send_card("main", key, kind="close")
    for a in card["actions"]:
        a["value"] = {"ledger_id": "task-Qb1="}
    c = store.add_message("main", mid=None, thread_key=key, author="bot", kind="card",
                          text="This looks done", card=card, posted_at=NOW - 3 * 3600 + 90)
    got = h.answer("done", key, mid)
    assert (got.outcome, got.why) == ("answered", "confirm")
    assert h.cli.calls == [("ledger.py", "confirm", "--id", "task-Qb1=", "--actor", "web-chat",
                            "--surface", "chat")]
    assert h.card_status == [("main", c["id"], wts.CARD_DONE["confirm"])]


def test_a_close_that_fails_says_so_and_closes_nothing(store, harness):
    rows = [_row("task-Qb2=")]
    h = harness(rows, cli=FakeLedgerCLI(fail=True))
    key, mid = conversation(store, rows)
    got = h.answer("done", key, mid)
    assert got.outcome == "answered" and got.extra["ok"] is False and not got.note
    assert not h.cards and "Nothing was closed" in h.posts[0][2]
    assert [c[0] for c in h.cli.calls] == ["ledger.py"]


def test_an_automated_post_is_never_closed_by_a_typed_done(store, harness):
    rows = [_row("task-Qb3=")]
    h = harness(rows)
    first = store.add_message("main", mid=None, thread_key=None, author="bot", kind="message",
                              text="Morning briefing\n`task-Qb3=` is due.", posted_at=NOW - 7200)
    msg = store.add_message("main", mid=None, thread_key=first["thread_key"], author="owner",
                            kind="message", text="done", posted_at=NOW - 7000)
    got = h.answer("done", first["thread_key"], msg["id"])
    assert got.outcome == "" and "automated" in got.why and not h.cli.calls


# ── cancel ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("system,client", [("", "Outlook"), ("gmail", "Gmail")])
def test_cancel_runs_the_send_card_s_own_cancel(system, client, store, harness):
    h = harness()
    key, _ = conversation(store, words="draft a reply")
    made = send_card("main", key)
    for action in made["actions"] if system else ():
        action["value"]["email_system"] = system
    card = store.add_message("dm", mid=None, thread_key=None, author="bot", kind="card",
                             text="Confirm send", card=made)
    msg = store.add_message("main", mid=None, thread_key=key, author="owner", kind="message",
                            text="cancel", posted_at=time.time() + 1)
    got = h.answer("cancel", key, msg["id"])
    assert (got.outcome, got.why) == ("answered", "cancel_send")
    assert h.presses == ["cancel_send"]
    # the handler's own status line and its own line in the conversation
    assert h.card_status == [("dm", card["id"], f":no_entry_sign: Send cancelled. Draft kept in {client}.")]
    assert h.handler_posts and h.handler_posts[0][:2] == ("main", key)
    assert not h.posts   # its line is the one line back
    assert "Send card" in got.note and "unsent" in got.note


def test_cancel_on_a_reschedule_card_gets_one_line_here(store, harness):
    h = harness()
    key, _ = conversation(store, words="move it to Friday")
    store.add_message("dm", mid=None, thread_key=None, author="bot", kind="card",
                      text="Reschedule", card=send_card("main", key, kind="update"))
    msg = store.add_message("main", mid=None, thread_key=key, author="owner", kind="message",
                            text="never mind", posted_at=time.time() + 1)
    got = h.answer("cancel", key, msg["id"], "never mind")
    assert got.outcome == "answered" and h.presses == ["cancel_event_update"]
    assert h.posts == [("main", key, qa.CANCEL_SAID["cancel_event_update"])]


def test_cancel_falls_through_with_no_card_or_two(store, harness):
    h = harness()
    key, _ = conversation(store, words="draft two replies")
    msg = store.add_message("main", mid=None, thread_key=key, author="owner", kind="message",
                            text="cancel", posted_at=time.time() + 1)
    assert h.answer("cancel", key, msg["id"]).why == "0 cards wait in the conversation"
    for _ in range(2):
        store.add_message("dm", mid=None, thread_key=None, author="bot", kind="card",
                          text="Confirm send", card=send_card("main", key))
    assert h.answer("cancel", key, msg["id"]).why == "2 cards wait in the conversation"
    assert not h.presses and not h.posts


def test_a_card_already_settled_is_no_card(store, harness):
    h = harness()
    key, _ = conversation(store, words="draft a reply")
    c = store.add_message("dm", mid=None, thread_key=None, author="bot", kind="card",
                          text="Confirm send", card=send_card("main", key))
    store.change_message("dm", c["id"], "status", kind="status",
                         text=":no_entry_sign: Send cancelled. Draft kept in Outlook.")
    msg = store.add_message("main", mid=None, thread_key=key, author="owner", kind="message",
                            text="cancel", posted_at=time.time() + 1)
    assert h.answer("cancel", key, msg["id"]).outcome == ""
    assert h.answer("approve", key, msg["id"], "send it").outcome == ""
    assert not h.presses and not h.posts and not h.card_status


def test_cancel_falls_through_when_the_owner_wrote_after_the_card(store, harness):
    h = harness()
    key, _ = conversation(store, words="draft a reply")
    store.add_message("dm", mid=None, thread_key=None, author="bot", kind="card",
                      text="Confirm send", card=send_card("main", key))
    store.add_message("main", mid=None, thread_key=key, author="owner", kind="message",
                      text="make it shorter", posted_at=time.time() + 1)
    msg = store.add_message("main", mid=None, thread_key=key, author="owner", kind="message",
                            text="never mind", posted_at=time.time() + 2)
    got = h.answer("cancel", key, msg["id"], "never mind")
    assert got.outcome == "" and got.why == "the owner wrote after the card" and not h.presses


def test_cancel_never_presses_a_card_it_has_no_cancel_for(store, harness):
    h = harness()
    key, _ = conversation(store, words="is it done")
    card = send_card("main", key, kind="close")
    store.add_message("main", mid=None, thread_key=key, author="bot", kind="card",
                      text="This looks done", card=card, posted_at=time.time() + 1)
    msg = store.add_message("main", mid=None, thread_key=key, author="owner", kind="message",
                            text="cancel", posted_at=time.time() + 2)
    got = h.answer("cancel", key, msg["id"])
    assert got.outcome == "" and "no Cancel" in got.why and not h.presses


# ── approve ───────────────────────────────────────────────────────────

def test_send_it_points_at_the_card_and_presses_nothing(store, harness, monkeypatch):
    h = harness()
    key, _ = conversation(store, words="draft a reply")
    card = store.add_message("dm", mid=None, thread_key=None, author="bot", kind="card",
                             text="Confirm send", card=send_card("main", key))
    msg = store.add_message("main", mid=None, thread_key=key, author="owner", kind="message",
                            text="send it", posted_at=time.time() + 1)

    def no_process(*a, **kw):
        raise AssertionError(f"a quick answer started a process: {a}")
    monkeypatch.setattr(subprocess, "run", no_process)
    monkeypatch.setattr(subprocess, "Popen", no_process)
    got = h.answer("approve", key, msg["id"], "send it")
    assert got.outcome == "answered" and not h.presses and not h.card_status
    ((ch, k, text),) = h.posts
    assert (ch, k) == ("main", key) and "tap on Send" in text and "open it" in text
    assert h.links == [("dm", card["id"])]
    assert store.message("dm", card["id"])["kind"] == "card"   # still waiting, untouched
    assert not got.note


@pytest.mark.parametrize("cards", [0, 2])
def test_send_it_falls_through_unless_one_card_waits(store, harness, cards):
    h = harness()
    key, _ = conversation(store, words="draft a reply")
    for _ in range(cards):
        store.add_message("dm", mid=None, thread_key=None, author="bot", kind="card",
                          text="Confirm send", card=send_card("main", key))
    msg = store.add_message("main", mid=None, thread_key=key, author="owner", kind="message",
                            text="send it", posted_at=time.time() + 1)
    got = h.answer("approve", key, msg["id"], "send it")
    assert got.outcome == "" and not h.posts and not h.presses


def test_create_it_names_the_card_s_own_button(store, harness):
    h = harness()
    key, _ = conversation(store, words="invite them")
    store.add_message("main", mid=None, thread_key=key, author="bot", kind="card",
                      text="Create", card=send_card("main", key, kind="event"),
                      posted_at=time.time() + 1)
    msg = store.add_message("main", mid=None, thread_key=key, author="owner", kind="message",
                            text="create it", posted_at=time.time() + 2)
    got = h.answer("approve", key, msg["id"], "create it")
    assert got.outcome == "answered" and "tap on Create" in h.posts[0][2]
    assert "card above" in h.posts[0][2] and not h.links and not h.presses


# ── the confirmation token ────────────────────────────────────────────

TOKEN_WORDS = ("request-confirm", "request_confirm", "confirm_token", "_mint", "send-draft",
               "send_draft", "send-gmail-draft", "create-event", "update-event", "delete-event",
               "schedule-send", "approve_send", "approve_event", "approve_schedule_send",
               "_execute_send", "_execute_event", "_execute_schedule")
QUICK_FUNCS = ("_quick_failures", "_quick_on", "_quick_item_name", "_quick_hooks", "_quick_answer", "_quick_record",
               "_quick_corrected", "_quick_failed", "_quick_reopened")


def test_no_code_in_the_quick_path_can_mint_or_use_a_confirmation_token():
    src = (ROOT / "preprocessor" / "quick_answers.py").read_text()
    code = "\n".join(ast.get_source_segment(src, n) or "" for n in ast.parse(src).body
                     if not isinstance(n, ast.Expr))
    for word in TOKEN_WORDS:
        assert word not in code, f"quick_answers.py names {word}"
    for fn in QUICK_FUNCS:
        body = _fn_src(fn)
        for word in TOKEN_WORDS:
            assert word not in body, f"{fn} names {word}"
    # the only events the step builds are a Cancel's, and the bot's press
    # refuses any other id before a handler runs
    assert all(a.startswith("cancel_") for a in qa.CANCEL_ACTIONS)
    assert "if ev.action_id not in _quick.CANCEL_ACTIONS:" in _fn_src("_quick_hooks")
    tree = ast.parse(src)
    events = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
              and getattr(n.func, "id", "") == "ActionEvent"]
    assert len(events) == 1
    (ev,) = events
    action = next(k.value for k in ev.keywords if k.arg == "action_id")
    assert "act" in ast.unparse(action)   # cancel_of's action, from CANCEL_ACTIONS only


def test_every_action_on_a_send_card_presses_only_its_cancel(store, harness):
    for action, words in (("done", "done"), ("cancel", "cancel"), ("approve", "send it"),
                          ("retry", "try again")):
        h = harness([_row("task-Qc1=")])
        key, _ = conversation(store, [_row("task-Qc1=")], words="draft a reply")
        store.add_message("dm", mid=None, thread_key=None, author="bot", kind="card",
                          text="Confirm send", card=send_card("main", key))
        msg = store.add_message("main", mid=None, thread_key=key, author="owner",
                                kind="message", text=words, posted_at=time.time() + 1)
        h.answer(action, key, msg["id"], words)
        assert set(h.presses) <= {"cancel_send"}, (action, h.presses)
        assert not any("confirm" in str(c) and "request" in str(c) for c in h.cli.calls)


# ── retry ─────────────────────────────────────────────────────────────

def _failed(store, h, *, at=None, kind="error"):
    key, _ = conversation(store, words="hello")
    ask = store.add_message("main", mid=None, thread_key=key, author="owner", kind="message",
                            text="find a time with Robin next week", posted_at=time.time())
    store.add_message("main", mid=None, thread_key=key, author="bot", kind="message",
                      text=":warning: Something went wrong on my side.", posted_at=time.time() + 1)
    h.failures.note("main", key, ask["id"], "find a time with Robin next week", kind=kind, now=at)
    msg = store.add_message("main", mid=None, thread_key=key, author="owner", kind="message",
                            text="try again", posted_at=time.time() + 2)
    return key, ask, msg


def test_try_again_runs_the_failed_message_once_more(store, harness):
    h = harness()
    key, ask, msg = _failed(store, h)
    got = h.answer("retry", key, msg["id"], "try again")
    assert (got.outcome, got.user_msg, got.why) == ("retry", "find a time with Robin next week", "error")
    assert h.posts == [("main", key, ":repeat: Trying your previous message again.")]
    # the record is taken: the Retry button on the failure line runs nothing more
    assert h.failures.find("main", key) is None


def test_the_record_gives_a_failed_message_once_and_only_its_own(tmp_path):
    f = qa.Failures(tmp_path / "priv" / "failed-turns.json")
    f.note("main", "t1", "w1", "find a time", kind="error")
    assert f.take("main", "t1", "w9") is None and f.find("main", "t1")   # another message: kept
    assert f.take("main", "t1", "w1", now=time.time() + qa.RETRY_HOURS * 3600) is None
    assert f.take("main", "t1", "w1")["user_msg"] == "find a time"
    assert f.take("main", "t1", "w1") is None and f.find("main", "t1") is None


def test_a_typed_retry_after_the_button_runs_nothing(store, harness):
    h = harness()
    key, ask, msg = _failed(store, h)
    assert h.failures.take("main", key, ask["id"])          # the Retry button came first
    got = h.answer("retry", key, msg["id"], "try again")
    assert got.outcome == "" and h.posts == []


def test_try_again_falls_through_when_the_previous_turn_did_not_fail(store, harness):
    h = harness()
    key, ask, msg = _failed(store, h)
    # a later message answered; then "again" again
    store.add_message("main", mid=None, thread_key=key, author="bot", kind="message",
                      text="Two times work.", posted_at=time.time() + 3)
    m2 = store.add_message("main", mid=None, thread_key=key, author="owner", kind="message",
                           text="again", posted_at=time.time() + 4)
    got = h.answer("retry", key, m2["id"], "again")
    assert got.outcome == "" and got.why == "the previous message did not fail" and not h.posts
    h2 = harness()
    key2, _ = conversation(store, words="hello")
    m3 = store.add_message("main", mid=None, thread_key=key2, author="owner", kind="message",
                           text="retry", posted_at=time.time() + 5)
    assert h2.answer("retry", key2, m3["id"], "retry").why == "no failed turn in the conversation"


def test_a_failure_older_than_a_day_is_not_retried(store, harness):
    h = harness()
    key, ask, msg = _failed(store, h, at=time.time() - (qa.RETRY_HOURS * 3600 + 60))
    assert h.answer("retry", key, msg["id"]).outcome == ""


def test_the_failure_record_keeps_one_row_per_conversation(tmp_path):
    f = qa.Failures(tmp_path / "priv" / "failed-turns.json")
    f.note("main", "t1", "w1", "first", kind="error", now=100.0)
    f.note("main", "t1", "w5", "second", kind="no_output", now=200.0)
    f.note("main", "t2", "w9", "other", kind="error", now=150.0)
    assert f.find("main", "t1", now=300.0)["msg_id"] == "w5"
    assert f.find("main", "t3", now=300.0) is None
    assert oct(f.path.stat().st_mode & 0o777) == "0o600"
    f.KEEP = 1
    f.note("main", "t4", "w10", "newest", kind="error", now=400.0)
    assert list(json.loads(f.path.read_text())) == ["main|t4"]


def test_the_bot_records_each_failure_the_owner_can_retry():
    body = bot_source.turn()
    for kind in ("error", "no_output", "not_started"):
        assert f'turn_msg, "{kind}"' in body, kind
    # a timeout keeps its work and asks for `continue`, and a stop is his
    # own: neither leaves a retry record. The seven: a turn no model may take,
    # one whose model gave no answer with no other to take over, Claude's
    # limit line, Claude signed out, no output, any other error, and a run
    # that did not start.
    assert body.count("_quick_failed(") + body.count("_failed_line(") == 7
    fail = _fn_src("_quick_failed")
    assert "side or asked.get(\"handoff\")" in fail


# ── the note for the conversation's session ───────────────────────────

class FakeSessions:
    def __init__(self, rows):
        self.rows = rows

    def has(self, key):
        return key in self.rows

    def describe(self, key):
        return self.rows.get(key)

    def remember(self, key, **meta):
        if key in self.rows:
            self.rows[key].setdefault("meta", {}).update(meta)

    def forget_meta(self, key, *keys):
        for k in keys:
            (self.rows.get(key) or {}).get("meta", {}).pop(k, None)


def test_the_next_turn_reads_what_the_bot_did_once():
    s = FakeSessions({"t1": {"session_id": "s1", "meta": {}}})
    qa.remember_note(s, "t1", "closed task-Qd1=")
    qa.remember_note(s, "t1", "cancelled a card")
    qa.remember_note(s, "t2", "no session here")
    assert "t2" not in s.rows
    note = qa.take_note(s, "t1", s.rows["t1"]["meta"])
    assert "closed task-Qd1=" in note and "cancelled a card" in note and "Do not do them again" in note
    assert qa.take_note(s, "t1", s.rows["t1"]["meta"]) == ""
    for _ in range(qa.NOTE_MAX + 3):
        qa.remember_note(s, "t1", "x")
    assert len(s.rows["t1"]["meta"][qa.NOTE_KEY]) == qa.NOTE_MAX


def test_the_bot_hands_the_note_to_both_prompts():
    body = bot_source.turn() + bot_source.templates()
    assert "quick_note = _quick.take_note(_sessions, skey, session_meta)" in body
    assert 'task_block = task_block + "\\n\\n" + quick_note' in body
    assert 'stopped_block = f"{quick_note}\\n\\n" + stopped_block' in body


# ── the setting ───────────────────────────────────────────────────────

def test_the_setting_is_on_for_the_web_chat_alone_unless_turned_off():
    on = ea_config.quick_answers_on
    assert ea_config.DEFAULTS["chat"]["web"]["quick_answers"] is True
    assert on(ea_config.chat_from_block({"frontend": "web"}))
    assert on({"frontend": "web"})
    for val in (False, "false", "0", "no", "off", "Off"):
        assert not on({"frontend": "web", "web": {"quick_answers": val}}), val
    assert not on({"frontend": "slack"})
    assert not on({"frontend": "web", "shadow": "web"})
    assert not on(None)


def _quick_answer_ns(**over):
    """The bot's _quick_answer with stubs for what it reads."""
    class Store:
        def thread_of(self, channel, key):
            return key

    class Front:
        store = Store()
    calls = []

    class Step:
        def __init__(self, hooks):
            pass

        def answer(self, action, channel, key, msg_id, words):
            calls.append((action, words))
            return qa.Answer(action, "answered", why="stub")
    import turn_cancel
    ns = {"_quick_on": lambda: True, "_TURN_WORDS": {"w9": {"kind": "typed", "words": "Done."}},
          "_QUICK_GATE": qa.Gate(),
          "_turn_cancel": turn_cancel, "_thread_busy": lambda ch, key: False, "FRONTEND": Front(),
          "_quick_hooks": lambda: None, "log": type("L", (), {"info": staticmethod(print)})}
    ns["_quick"] = type("Q", (), {"match": staticmethod(qa.match), "QuickAnswers": Step})
    ns.update(over)
    exec(_fn_src("_quick_answer"), ns)
    return ns["_quick_answer"], calls


def test_the_bot_runs_the_step_only_on_a_typed_phrase_in_a_quiet_conversation():
    f, calls = _quick_answer_ns()
    assert f("main", "t1", "w9", "Done.", is_thread_reply=True).outcome == "answered"
    assert calls == [("done", "Done.")]
    assert f("main", "t1", "w9", "Done.", is_thread_reply=False) is None      # a new conversation
    assert f("main", "t1", "w9", "Done.", is_thread_reply=True, side="t1::x") is None
    assert f("main", "t1", "w9", "Done.\n\n[The user attached a file to THIS message]",
             is_thread_reply=True) is None                                       # a file came with it
    off, _ = _quick_answer_ns(_quick_on=lambda: False)
    assert off("main", "t1", "w9", "Done.", is_thread_reply=True) is None
    tap, _ = _quick_answer_ns(_TURN_WORDS={"w9": {"kind": "tap", "words": ""}})
    assert tap("main", "t1", "w9", "Done.", is_thread_reply=True) is None
    busy, _ = _quick_answer_ns(_thread_busy=lambda ch, key: True)
    assert busy("main", "t1", "w9", "Done.", is_thread_reply=True) is None
    longer, _ = _quick_answer_ns(_TURN_WORDS={"w9": {"kind": "typed", "words": "done, check the date"}})
    assert longer("main", "t1", "w9", "done, check the date", is_thread_reply=True) is None
    room, calls = _quick_answer_ns()
    assert room("main", "t1", "w9", "[From the private #ea-x channel, scoped to project 'x'.]\n\nDone.",
                is_thread_reply=True).outcome == "answered"


def test_the_same_words_twice_in_a_second_get_one_answer():
    """Two identical quick messages at once: the second waits for the
    first's answer and gets a repeat, with no second answer and no model
    turn. Other words, another conversation, or the same words once the
    window has passed get their own answer."""
    import threading
    gate, ran, inside = qa.Gate(), [], threading.Event()
    release = threading.Event()

    def slow():
        ran.append(1)
        inside.set()
        release.wait(5)
        return qa.Answer("done", "answered")
    got = []
    first = threading.Thread(target=lambda: got.append(gate.once("done", "main", "t1", "Done", slow)))
    first.start()
    assert inside.wait(5)
    second = threading.Thread(target=lambda: got.append(gate.once("done", "main", "t1", "done.", slow)))
    second.start()
    second.join(0.2)
    assert second.is_alive()          # it waits on the conversation's lock
    release.set()
    first.join(5), second.join(5)
    assert ran == [1] and sorted(a.outcome for a in got) == ["answered", "repeat"]
    answer = lambda: qa.Answer("done", "answered")  # noqa: E731
    assert gate.once("cancel", "main", "t1", "cancel", answer).outcome == "answered"
    assert gate.once("cancel", "main", "t2", "cancel", answer).outcome == "answered"
    later = time.time() + qa.REPEAT_S + 1
    assert gate.once("cancel", "main", "t1", "cancel", answer, clock=lambda: later).outcome == "answered"
    passed = qa.Gate()
    assert passed.once("done", "main", "t1", "done", lambda: qa.Answer("done")).outcome == ""
    assert passed.once("done", "main", "t1", "done", answer).outcome == "answered"  # a pass sets nothing


def test_the_bot_runs_each_quick_answer_through_the_gate_and_a_repeat_ends_the_turn():
    assert "_QUICK_GATE = _quick.Gate()" in BOT_SRC
    assert "_QUICK_GATE.once(action, channel, thread_ts, words," in _fn_src("_quick_answer")
    body = bot_source.turn()
    assert 'quick.outcome in ("answered", "repeat")' in body


def test_the_settings_switch_reads_and_writes_the_web_block(tmp_path, monkeypatch):
    """The Settings menu's "Answer done, cancel and try again at once"
    (web_notify_settings.QuickSettings): on by default, a save writes the
    web block's `quick_answers` and keeps every other key, and the bot then
    reads it off. The bot serves the page only where the step runs."""
    import owner_trust
    import web_notify_settings as wns
    priv = tmp_path / "priv"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)
    (priv / "chat.json").write_text(json.dumps({"frontend": "web", "web": {"port": 8470, "extra": "kept"}}))
    (priv / "chat.json").chmod(0o600)
    page = wns.QuickSettings()
    assert page.get() == {"on": True}
    assert ea_config.quick_answers_on(ea_config.get_chat())
    assert page.save({"on": False}) == {"on": False, "saved": True}
    saved = json.loads((priv / "chat.json").read_text())
    assert saved["web"] == {"port": 8470, "extra": "kept", "quick_answers": False}
    assert page.get() == {"on": False}
    assert not ea_config.quick_answers_on(ea_config.get_chat())
    for body in ({"on": "no"}, {}, {"on": True, "x": 1}):
        with pytest.raises(wns.NotifyRefused, match="takes on or off"):
            page.save(body)
    assert ea_config.quick_answers_switch({"frontend": "slack"}) is True
    assert '_web.settings_pages["quick"] = _web_notify_settings.QuickSettings()' in BOT_SRC
    assert 'if _web is FRONTEND and getattr(_web, "inbound", None) is None:' in BOT_SRC


def test_the_step_runs_after_a_running_turn_s_stop_and_before_the_model():
    body = bot_source.turn()
    stop = body.index("_turn_cancel.is_cancel(user_msg)")
    paused = body.index("if not _is_ea_enabled():")
    step = body.index("quick = _quick_answer(")
    model = body.index("_sessions.lookup(skey)")
    assert stop < paused < step < model


# ── the record ────────────────────────────────────────────────────────

def test_each_use_is_recorded_and_a_correction_flags_it(tmp_path, monkeypatch):
    monkeypatch.setattr(dl, "DB_PATH", tmp_path / "state" / "dispatch-log.db")
    dl.log_quick("done", "done", "answered", duration_ms=40, ledger_id="task-Qe1=",
                 channel="main", thread="t1")
    dl.log_quick("send it", "approve", "passed", channel="main", thread="t2")
    dl.log_quick("cancel", "cancel", "answered", channel="main", thread="t2")
    conn = sqlite3.connect(str(dl.DB_PATH))
    rows = conn.execute("SELECT path, handler_name, category, ledger_match_id, duration_ms, "
                        "thread_ref, produced_ledger_op FROM dispatch_log ORDER BY id").fetchall()
    assert rows[0] == ("quick", "done", "quick-answered", "task-Qe1=", 40,
                       dl.thread_ref("main", "t1"), 1)
    assert rows[1][:3] == ("quick", "approve", "quick-passed")
    assert dl.mark_quick_corrected("main", "t2")
    flags = [r[0] for r in conn.execute("SELECT user_correction FROM dispatch_log ORDER BY id")]
    assert flags == [0, 0, 1]   # the acted row, never the one that passed
    assert not dl.mark_quick_corrected("main", "t2")
    assert not dl.mark_quick_corrected("main", "t1", within_s=-1)
    conn.close()
    assert {r["path"] for r in dl.query_path_summary(days=1)} == {"quick"}


def test_the_bot_records_every_answer_and_the_corrections():
    body = bot_source.turn()
    assert "_quick_record(quick," in body and "_quick_corrected(channel, thread_ts)" in body
    reopen = _fn_src("handle_reopen_closed")
    assert 'if v.get("quick"):' in reopen and "_quick_reopened(" in reopen
    assert "setter(channel, thread_ts, \"needs_you\", tap=False)" in _fn_src("_quick_reopened")


def test_a_failure_record_that_fails_the_owner_checks_counts_as_none(tmp_path):
    # A retry runs the record's text as the owner's message, so a file
    # anyone else could write is never read, and none is copied from the
    # resident's space.
    f = qa.Failures(tmp_path / "priv" / "failed-turns.json")
    f.note("main", "t1", "w1", "find a time", kind="error")
    assert f.find("main", "t1")
    f.path.chmod(0o666)
    assert f.find("main", "t1") is None
    f.path.unlink()
    (tmp_path / "elsewhere.json").write_text(json.dumps(
        {"main|t1": {"msg_id": "w1", "user_msg": "planted", "kind": "error", "at": time.time()}}))
    f.path.symlink_to(tmp_path / "elsewhere.json")
    assert f.find("main", "t1") is None
    assert 'return _quick.Failures(_chat.private_dir() / "failed-turns.json")' in \
        _fn_src("_quick_failures")
