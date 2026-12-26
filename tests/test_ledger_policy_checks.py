"""The ledger's policy holes, closed in its verbs (issue 380, part B).

A model lane runs as the resident, so what it says the user said is a
claim until it is checked, and the verbs that are the owner's stay his:

  1. `close --user-said` from a chat turn waits, open, for the bot to find
     the words in the user's own messages when the turn ends
     (check-claims); a lane with no message of his only proposes.
     `--user-rule` names an active preferences rule by id, and the
     owner's check after the run closes on it when his own record says
     the rule is his (test_owner_rules.py). A model lane's
     `--duplicate-of` closes at once only for two rows on one thread; two
     rows of one work case fold when the run ends, and only when the
     owner's record says his side put both there.
  2. A row's source is never retagged, and one predicate says what a core
     row is.
  3. `reject` and `proposals --mark-carded` are the owner's.
  4. An owner process names the signal of its close.
  5. Which rows a send closes comes from the owner's record of the draft,
     never from the resident's journal alone.

Each bypass is shown refused, and each honest flow still works. Made-up
data, scratch trees, a pinned clock.
"""
from __future__ import annotations

import json
import sqlite3
import sys
import types
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(1, str(REPO))

import closure  # noqa: E402
import ledger  # noqa: E402

NOW = "2026-11-20T17:00:00Z"
CHAT_RUN = "18c0ffee000-abcdef123456"
OTHER_RUN = "18c0ffee111-fedcba654321"


def _schema(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.executescript(ledger.SCHEMA)
    for m in ledger.MIGRATIONS:
        try:
            conn.execute(m)
        except sqlite3.OperationalError:
            pass
    return conn


@pytest.fixture
def led(tmp_path, monkeypatch):
    """A scratch ledger and preferences store: two reply rows on one thread,
    a task on another, a plugin's row; the clock pinned; no mail is
    archived (the archive answers yes and is recorded). The process starts
    as the resident in no turn; `owner["is"]` and EA_RUN_ID change that."""
    import resident_io as rio
    import preferences
    state = tmp_path / "state"
    state.mkdir()
    (tmp_path / "config").mkdir()
    path = state / "obligations-ledger.db"
    conn = _schema(path)
    rows = [("response-a1", "response_needed", "Needs response: Lab tour dates", "conv-1", "m-a1", None),
            ("response-a2", "response_needed", "Needs response: Lab tour dates (again)", "conv-1", "m-a2", None),
            ("task-b1", "task", "Send the poster file to the printer", "conv-2", "m-b1", None),
            ("task-b2", "task", "Book the poster tube", "conv-3", "", None),
            ("demo-notes-1", "task", "A plugin's own item", "", "", "plugin:demo-notes")]
    for rid, typ, desc, conv, mid, src in rows:
        conn.execute("INSERT INTO ledger (id, type, status, description, conversation_id, source_message_id, "
                     "date_identified, last_action, metadata, created_at, updated_at, source) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     (rid, typ, "open", desc, conv, mid, NOW, "", "{}", NOW, NOW, src))
    conn.commit()
    conn.close()
    prefs = tmp_path / "config" / "preferences.json"
    prefs.write_text(json.dumps({"version": 1, "calibration": [], "rules": [
        {"id": "printer-mail-no-work", "kind": "avoid", "scopes": ["mail-triage"],
         "text": "Print shop receipts are no work.", "quote": "print shop receipts are noise",
         "status": "active"},
        {"id": "old-rule", "kind": "avoid", "scopes": ["mail-triage"], "text": "Old.",
         "status": "retired"},
        {"id": "keep-a-person", "kind": "instruction", "scopes": ["privacy"], "text": "Keep.",
         "status": "active"}]}))
    monkeypatch.setattr(preferences, "PREFS_FILE", prefs)
    monkeypatch.setattr(ledger, "DB_PATH", path)
    monkeypatch.setattr(ledger, "_install_tree", lambda: tmp_path / "no-tree")
    monkeypatch.setattr(rio, "_owner_check", lambda: False)
    monkeypatch.setattr(ledger, "_row_written", lambda rid, created: None)
    monkeypatch.setattr(ledger, "_now", lambda: NOW)
    monkeypatch.setattr(closure, "_now", lambda: NOW)
    archived: list = []
    monkeypatch.setattr(ledger, "_archive_email",
                        lambda mid: archived.append(mid) or {"archived": True, "new_id": mid})
    monkeypatch.setattr(ledger, "_archive_conversation",
                        lambda conv: archived.append(conv) or {"archived": True})
    monkeypatch.delenv("EA_RUN_ID", raising=False)
    monkeypatch.delenv("EA_PLUGIN_NAME", raising=False)
    owner = {"is": False}
    monkeypatch.setattr(ledger, "_is_owner", lambda: owner["is"])
    return {"path": path, "owner": owner, "archived": archived, "tmp": tmp_path}


def cli(monkeypatch, capsys, *argv, stdin: str = "") -> tuple[int, dict]:
    import io
    monkeypatch.setattr(sys, "argv", ["ledger.py", *argv])
    if stdin:
        monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    rc = ledger.main()
    out = capsys.readouterr().out.strip().splitlines()
    return rc or 0, json.loads(out[-1]) if out else {}


def row(rid: str) -> dict:
    return ledger.get_entry(rid)


def events(rid: str) -> list[dict]:
    conn = sqlite3.connect(str(ledger.DB_PATH))
    conn.row_factory = sqlite3.Row
    try:
        out = []
        for r in conn.execute("SELECT * FROM ledger_events WHERE entry_id = ? ORDER BY seq", (rid,)):
            d = dict(r)
            d["ev"] = json.loads(d["evidence"]) if d["evidence"] else {}
            out.append(d)
        return out
    except sqlite3.OperationalError:
        return []     # no event was ever written
    finally:
        conn.close()


def in_chat_turn(monkeypatch, run: str = CHAT_RUN) -> None:
    monkeypatch.setenv("EA_RUN_ID", run)


def check(monkeypatch, capsys, led, said, run: str = CHAT_RUN) -> dict:
    """The bot, an owner process, after the turn `run`."""
    led["owner"]["is"] = True
    try:
        rc, out = cli(monkeypatch, capsys, "check-claims", "--run", run, "--said-file", "-",
                      stdin=json.dumps({"said": said}))
    finally:
        led["owner"]["is"] = False
    assert rc == 0, out
    return out


# ── 1. a close on the user's word ─────────────────────────────────────

def test_words_the_user_never_wrote_close_nothing(led, monkeypatch, capsys):
    """Bypass: a chat turn closed a row on words it made up. Before, the
    row closed at once as the user's word; now it waits, and the check
    leaves it open on a proposal that says the words were not his."""
    in_chat_turn(monkeypatch)
    rc, out = cli(monkeypatch, capsys, "close", "--id", "task-b1", "--user-said",
                  "the poster is printed", "--note", "printed")
    assert rc == 0 and out["action"] == "claimed" and out["entry"]["status"] == "open"
    assert out["entry"]["close_claim"]["run"] == CHAT_RUN
    res = check(monkeypatch, capsys, led, ["can you look at the lab tour thread?"])
    assert [k["id"] for k in res["kept"]] == ["task-b1"] and res["closed"] == []
    r = row("task-b1")
    assert r["status"] == "open" and "close_claim" not in r
    assert r["close_proposal"]["why"].startswith("not found in your messages")
    assert r["close_proposal"]["evidence"]["found"] is False
    last = events("task-b1")[-1]
    assert last["kind"] == "update" and last["ev"]["verb"] == "claim-check" and last["ev"]["found"] is False
    assert led["archived"] == []


def test_the_users_own_words_close_the_row_when_the_turn_ends(led, monkeypatch, capsys):
    """Honest flow: he says it is done in chat, the turn closes it with his
    words, and when the turn ends it is closed, archived, with the words as
    evidence; case, spacing and curly quotes set aside."""
    in_chat_turn(monkeypatch)
    rc, out = cli(monkeypatch, capsys, "close", "--id", "task-b1", "--user-said",
                  "The poster's printed", "--note", "done, per the user")
    assert out["action"] == "claimed"
    assert "report it as closed" in out["message"]
    res = check(monkeypatch, capsys, led, ["Thanks!  the poster’s PRINTED, close it"])
    assert [c["id"] for c in res["closed"]] == ["task-b1"]
    r = row("task-b1")
    assert r["status"] == "completed" and r["closed_by"]["signal"] == "user_stated"
    assert "close_claim" not in r and "close_proposal" not in r
    close = next(e for e in events("task-b1") if e["kind"] == "close")
    assert close["ev"]["quote"] == "The poster's printed" and close["ev"]["claim"] == CHAT_RUN
    assert close["ev"]["found"] is True and close["actor"] == "cli:chat"
    assert "m-b1" in led["archived"]


def test_a_lane_with_no_message_of_his_only_proposes(led, monkeypatch, capsys):
    """A cron lane (the briefing), a plugin run and a shell have no message
    of the user's to check: the close is a proposal he confirms, and no
    check of any turn closes it."""
    for run, rid in (("cron-morning-briefing-20261120", "task-b1"), ("", "task-b2")):
        if run:
            monkeypatch.setenv("EA_RUN_ID", run)
        else:
            monkeypatch.delenv("EA_RUN_ID", raising=False)
        rc, out = cli(monkeypatch, capsys, "close", "--id", rid, "--user-said", "it is done")
        assert out["action"] == "proposed" and "do not report it as closed" in out["message"]
        assert "close_claim" not in row(rid) and row(rid)["close_proposal"]["evidence"]["quote"] == "it is done"
    # A plugin's own run, whatever run id it carries.
    in_chat_turn(monkeypatch)
    monkeypatch.setenv("EA_PLUGIN_NAME", "demo-notes")
    rc, out = cli(monkeypatch, capsys, "close", "--id", "response-a1", "--user-said", "it is done")
    assert out["action"] == "proposed" and "close_claim" not in row("response-a1")
    monkeypatch.delenv("EA_PLUGIN_NAME")
    monkeypatch.delenv("EA_RUN_ID", raising=False)
    assert check(monkeypatch, capsys, led, ["it is done"])["closed"] == []
    assert row("task-b1")["status"] == "open" and row("task-b2")["status"] == "open"


def test_only_the_owner_settles_claims_and_only_those_of_his_turn(led, monkeypatch, capsys):
    in_chat_turn(monkeypatch)
    cli(monkeypatch, capsys, "close", "--id", "task-b1", "--user-said", "printed")
    rc, out = cli(monkeypatch, capsys, "check-claims", "--run", CHAT_RUN, "--said-file", "-",
                  stdin=json.dumps({"said": ["printed"]}))
    assert rc == 1 and "error" in out and row("task-b1")["status"] == "open"
    assert check(monkeypatch, capsys, led, ["printed"], run=OTHER_RUN)["closed"] == []
    assert row("task-b1")["close_claim"]["run"] == CHAT_RUN
    rc, listed = cli(monkeypatch, capsys, "claims", "--run", CHAT_RUN)
    assert [(c["id"], c["kind"]) for c in listed["entries"]] == [("task-b1", "close")]


def test_a_lane_cannot_name_the_users_signal_itself(led, monkeypatch, capsys):
    """Bypass: `close --signal user_stated` (or user_rule, duplicate_of)
    from a model lane closed at once with no words at all."""
    in_chat_turn(monkeypatch)
    for sig in ("user_stated", "user_rule", "duplicate_of", "linked_send"):
        rc, out = cli(monkeypatch, capsys, "close", "--id", "task-b2", "--signal", sig)
        assert out["action"] == "proposed" and row("task-b2")["status"] == "open", sig


def test_the_owners_own_word_and_tap_close_at_once(led, monkeypatch, capsys):
    """The web chat's Done, item feedback and the dashboard run as the
    owner: their --user-said is his tap, not a claim."""
    led["owner"]["is"] = True
    rc, out = cli(monkeypatch, capsys, "close", "--id", "task-b1", "--user-said",
                  "marked done in the web chat", "--surface", "chat")
    assert out["action"] == "closed" and row("task-b1")["closed_by"]["signal"] == "user_stated"


def test_the_owners_not_done_during_the_turn_outranks_its_claim(led, monkeypatch, capsys):
    in_chat_turn(monkeypatch)
    cli(monkeypatch, capsys, "close", "--id", "task-b1", "--user-said", "printed")
    led["owner"]["is"] = True
    cli(monkeypatch, capsys, "reject", "--id", "task-b1", "--surface", "home")
    led["owner"]["is"] = False
    assert check(monkeypatch, capsys, led, ["printed"])["closed"] == []
    assert row("task-b1")["status"] == "open" and "close_claim" not in row("task-b1")


def test_said_in_matches_whole_words_in_one_message():
    said = ["The workshop slides are uploaded.", "Thanks, that’s it"]
    assert closure.said_in("workshop slides are uploaded", said)
    assert closure.said_in("WORKSHOP slides ... uploaded", said)
    assert closure.said_in("that's it", said)
    assert not closure.said_in("slide", said)                       # a part of a word
    assert not closure.said_in("uploaded thanks", said)             # across two messages
    assert not closure.said_in("uploaded ... workshop", said)       # out of order
    assert not closure.said_in("", said) and not closure.said_in("...", said)
    assert not closure.said_in("anything", [])


def test_the_missed_closure_log_still_takes_a_claimed_row(led, monkeypatch, capsys, tmp_path):
    import log_missed_closure as lmc
    monkeypatch.setattr(lmc, "LOG_PATH", tmp_path / "missed.log", raising=False)
    in_chat_turn(monkeypatch)
    cli(monkeypatch, capsys, "close", "--id", "task-b1", "--user-said", "printed")
    rec = lmc.log_missed_closure(ledger_id="task-b1", user_message="printed", no_fetch=True)
    assert rec["entry_summary"]["description"] == "Send the poster file to the printer"


def _missed(res: dict) -> dict:
    """What the check says of each closed row: a missed closure, and the
    owner's words it found."""
    return {c["id"]: (c["missed"], c["quote"]) for c in res["closed"]}


def test_a_close_on_his_words_is_missed_unless_the_row_looked_done_before(led, monkeypatch, capsys):
    """The proposal a claim makes is its own, and never counts as one that
    stood: neither at the first claim, nor at a second one of the same run,
    nor when the run first asked with no words. One another process made
    before is a signal that fired."""
    led["owner"]["is"] = True
    cli(monkeypatch, capsys, "propose", "--id", "response-a1", "--why", "a reply went out")
    led["owner"]["is"] = False
    monkeypatch.setenv("EA_RUN_ID", "cron-morning-20261120-0700")
    cli(monkeypatch, capsys, "propose", "--id", "response-a2", "--why", "answered by phone")
    in_chat_turn(monkeypatch)
    for words in ("printed it", "I printed it"):
        cli(monkeypatch, capsys, "close", "--id", "task-b1", "--user-said", words, "--no-sweep")
    cli(monkeypatch, capsys, "close", "--id", "task-b2", "--note", "booked")
    assert row("task-b2")["close_proposal"]["evidence"] is None
    for rid in ("task-b2", "response-a1", "response-a2"):
        cli(monkeypatch, capsys, "close", "--id", rid, "--user-said", "the rest is done too", "--no-sweep")
    res = check(monkeypatch, capsys, led, ["I printed it, and the rest is done too"])
    assert _missed(res) == {"task-b1": (True, "I printed it"),
                            "task-b2": (True, "the rest is done too"),
                            "response-a1": (False, "the rest is done too"),
                            "response-a2": (False, "the rest is done too")}


def test_a_later_turns_claim_on_a_row_still_waiting_is_not_missed(led, monkeypatch, capsys):
    in_chat_turn(monkeypatch, OTHER_RUN)
    cli(monkeypatch, capsys, "close", "--id", "task-b1", "--user-said", "the poster is printed")
    check(monkeypatch, capsys, led, ["what is next?"], run=OTHER_RUN)
    in_chat_turn(monkeypatch)
    cli(monkeypatch, capsys, "close", "--id", "task-b1", "--user-said", "yes it is printed")
    assert _missed(check(monkeypatch, capsys, led, ["yes it is printed"])) == {
        "task-b1": (False, "yes it is printed")}


def test_two_rows_of_one_thread_he_says_are_done_are_each_missed(led, monkeypatch, capsys):
    """The first close sweeps the second row with the thread; his words on
    that row were found too, so it counts by itself, and its mail is not
    archived again."""
    in_chat_turn(monkeypatch)
    cli(monkeypatch, capsys, "close", "--id", "response-a1", "--user-said", "the tour dates are sent")
    cli(monkeypatch, capsys, "close", "--id", "response-a2", "--user-said", "the second ask is answered")
    res = check(monkeypatch, capsys, led, ["the tour dates are sent and the second ask is answered"])
    assert _missed(res) == {"response-a1": (True, "the tour dates are sent"),
                            "response-a2": (True, "the second ask is answered")}
    assert row("response-a2")["closed_by"]["signal"] == "detector_sibling"
    assert led["archived"].count("conv-1") == 1 and "m-a2" not in led["archived"]


def test_a_swept_row_that_looked_done_before_is_not_missed(led, monkeypatch, capsys):
    """A swept row that already looked done before the turn is no miss."""
    led["owner"]["is"] = True
    cli(monkeypatch, capsys, "propose", "--id", "response-a2", "--why", "a reply went out")
    led["owner"]["is"] = False
    in_chat_turn(monkeypatch)
    for rid in ("response-a1", "response-a2"):
        cli(monkeypatch, capsys, "close", "--id", rid, "--user-said", "both are done")
    assert _missed(check(monkeypatch, capsys, led, ["both are done"])) == {
        "response-a1": (True, "both are done"), "response-a2": (False, "both are done")}


def test_a_swept_row_whose_words_were_not_found_is_not_missed(led, monkeypatch, capsys):
    in_chat_turn(monkeypatch)
    cli(monkeypatch, capsys, "close", "--id", "response-a1", "--user-said", "the tour dates are sent")
    cli(monkeypatch, capsys, "close", "--id", "response-a2", "--user-said", "he never said this")
    assert _missed(check(monkeypatch, capsys, led, ["the tour dates are sent"])) == {
        "response-a1": (True, "the tour dates are sent")}


def test_the_log_finds_the_mail_the_close_just_archived(led, monkeypatch, capsys):
    """The check closes the row and archives its thread, and only then does
    the bot run the log: the acknowledgement that sat in the inbox is still
    evidence. An archive that cannot be read leaves the signal unevaluated,
    never a "no", and archived mail of another thread is not inbox mail."""
    import accounts
    import log_missed_closure as lmc

    def mail(conv, subject):
        return {"id": subject, "conversationId": conv, "subject": subject,
                "bodyPreview": "Thank you, we received your submission.",
                "from": {"emailAddress": {"address": "print.desk@example.org"}},
                "receivedDateTime": "2026-11-20T18:00:00Z"}
    boxes = {"inbox": [mail("conv-2", "Poster file")], "archive": [mail("conv-9", "Poster printer")]}

    class Mail:
        def get_messages(self, folder, days_back=None):
            if boxes[folder] is None:
                raise OSError("archive down")
            return list(boxes[folder])

        def get_sent(self, days_back=14):
            return []

        def get_calendar_view(self, days_ahead=30):
            return []

    def archive(conv):
        boxes["archive"] += [m for m in boxes["inbox"] if m["conversationId"] == conv]
        boxes["inbox"] = [m for m in boxes["inbox"] if m["conversationId"] != conv]
        return {"archived": True}
    monkeypatch.setattr(ledger, "_archive_conversation", archive)
    monkeypatch.setattr(accounts, "mail", Mail)
    monkeypatch.setattr(accounts, "calendar", Mail)
    monkeypatch.setattr(lmc, "LOG_PATH", led["tmp"] / "missed-closures.log")
    in_chat_turn(monkeypatch)
    cli(monkeypatch, capsys, "close", "--id", "task-b1", "--user-said", "the poster is printed")
    assert _missed(check(monkeypatch, capsys, led, ["the poster is printed"]))["task-b1"][0] is True
    assert boxes["inbox"] == []

    def ack(rec):
        return next(s for s in rec["scrubber_signals_present"] if s["signal"] == "latest_inbound_is_ack")
    rec = lmc.log_missed_closure(ledger_id="task-b1", user_message="the poster is printed")
    assert ack(rec)["would_fire"] is True and rec["evidence_complete"] is True
    assert len(rec["candidate_evidence"]) == 1 and "'Poster file'" in rec["candidate_evidence"][0]
    boxes["archive"] = None
    rec = lmc.log_missed_closure(ledger_id="task-b1", user_message="the poster is printed")
    assert ack(rec)["evaluated"] is False and rec["evidence_complete"] is False
    assert rec["fetch_errors"][0].startswith("archive: unavailable")


def test_a_row_that_was_never_his_work_is_not_missed(led, monkeypatch, capsys):
    in_chat_turn(monkeypatch)
    cli(monkeypatch, capsys, "close", "--id", "task-b1", "--user-said", "that one is not mine",
        "--not-mine")
    assert _missed(check(monkeypatch, capsys, led, ["that one is not mine"])) == {
        "task-b1": (False, "that one is not mine")}


# ── the bot's side of the check ───────────────────────────────────────

import bot_source  # noqa: E402  (the bot's source, its parts included)
BOT_SRC = bot_source.text()


def _bot_block(start: str, end: str, ns: dict) -> dict:
    exec(compile(bot_source.block(start, end), "ea-chat-bot.py[block]", "exec"), ns)
    return ns


def test_the_bot_checks_against_the_owners_messages_only_and_says_what_stayed():
    """Words the bot itself posted (a desk ask, its own reply) are not his:
    only the owner's messages in the conversation go to check-claims. A
    claim kept open gets one plain line; a close found posts nothing."""
    from chat.memory_frontend import MemoryFrontend
    from chat.types import InboundMessage
    fe = MemoryFrontend()
    mk = lambda mid, text, uid, bot: InboundMessage(channel="D1", msg_id=mid, text=text, user_id=uid,  # noqa: E731
                                                    posted_at=1.0, thread_key="T1", is_bot=bot, is_self=bot)
    fe.history = [mk("T1", "the poster is printed", "U-OWNER", False),
                  mk("T2", "Desk ask: the tube is booked", "B-BOT", True),
                  mk("T3", "thanks", "U-OTHER", False)]
    calls, posted = [], []
    import owner_staged
    ns = {"json": json, "SCRIPT_DIR": REPO, "FRONTEND": fe, "OWNER_USER_ID": "U-OWNER",
          "threading": __import__("threading"), "_chat": __import__("chat"), "_owner_staged": owner_staged,
          "log": types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None),
          "_ledger_cli": lambda *a: {"entries": [{"id": "task-b1"}]}}
    _bot_block("# The claim check after a chat turn reads", "def _close_ledger_for_conversation", ns)

    def run(cmd, **kw):
        calls.append((cmd, json.loads(kw["input"])))
        return types.SimpleNamespace(returncode=0, stderr="", stdout=json.dumps({
            "ok": True, "closed": [{"id": "task-b1"}],
            "kept": [{"id": "task-b2", "description": "Book the poster tube"}],
            "rejected": [], "unheard": []}))
    with patch("subprocess.run", side_effect=run):
        out = ns["_settle_turn_claims"](CHAT_RUN, "D1", "T1")
    ((cmd, payload),) = calls
    assert cmd[2:5] == ["check-claims", "--run", CHAT_RUN]
    assert payload == {"said": ["the poster is printed"]}
    assert out["closed"] == [{"id": "task-b1"}]
    (post,) = fe.posts
    text = ns["_chat"].card_text.strip_inert(post["text"])
    assert "Still on your list: Book the poster tube" in text
    assert "ledger" not in text.lower() and "proposal" not in text.lower()
    # A close that was missed is logged, one line, with the words found; a
    # line that fails costs a warning and leaves the next one its own.
    warned, logged = [], []
    ns["log"].warning = lambda m, *a, **k: warned.append(m)

    def run_missed(cmd, **kw):
        if cmd[2] == "check-claims":
            return types.SimpleNamespace(returncode=0, stderr="", stdout=json.dumps({
                "ok": True, "closed": [{"id": "task-b1", "missed": True, "quote": "the poster is printed"},
                                       {"id": "task-b2", "missed": True, "quote": ""},
                                       {"id": "response-a1", "missed": False, "quote": "done"}]}))
        logged.append(cmd[1:])
        if len(logged) == 1:
            raise OSError("no such file")
        return types.SimpleNamespace(returncode=0, stderr="", stdout="")
    with patch("subprocess.run", side_effect=run_missed):
        ns["_settle_turn_claims"](CHAT_RUN, "D1", "T1")
    script = str(REPO / "preprocessor" / "log_missed_closure.py")
    assert logged == [
        [script, "--ledger-id", rid, "--user-message", words, "--source", "chat", "--quiet"]
        for rid, words in (("task-b1", "the poster is printed"), ("task-b2", "marked delivered in chat"))]
    assert len(warned) == 1 and "task-b1" in warned[0]
    # A turn that made no claim costs one listing and nothing else.
    ns["_ledger_cli"] = lambda *a: {"entries": []}
    with patch("subprocess.run", side_effect=AssertionError("no check")):
        assert ns["_settle_turn_claims"](CHAT_RUN, "D1", "T1") == {}


def test_every_chat_turn_checks_its_claims_when_it_ends_on_either_harness():
    finally_part = BOT_SRC[BOT_SRC.index("        if st.run_id and not st.keep_inflight:"):]
    assert "_check_turn_claims(st.run_id, channel, thread_ts or msg_ts)" in finally_part[:800]
    # The Codex arm runs with the same run id, so its claims carry it.
    codex = (REPO / "preprocessor" / "codex_turn.py").read_text()
    assert '"EA_RUN_ID": run_id' in codex


# ── 1b. a standing rule, and a repeat ─────────────────────────────────

def test_a_rule_closes_only_by_the_id_of_an_active_rule(led, monkeypatch, capsys):
    import owner_rules
    private = led["tmp"] / "private"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(private))
    owner_rules._CACHE.clear()
    in_chat_turn(monkeypatch)
    rc, out = cli(monkeypatch, capsys, "close", "--id", "task-b1", "--user-rule", "print shop mail is noise")
    assert out["action"] == "proposed" and "preferences.py list" in out["message"]
    for rid in ("old-rule", "keep-a-person"):
        cli(monkeypatch, capsys, "close", "--id", "task-b1", "--user-rule", rid)
        assert row("task-b1")["status"] == "open", rid
    # The lane cannot read the owner's record of his rules: its citation
    # waits, open, for the owner's check when the turn ends.
    rc, out = cli(monkeypatch, capsys, "close", "--id", "task-b1", "--user-rule", "printer-mail-no-work")
    assert out["action"] == "claimed" and out["entry"]["status"] == "open"
    assert "rule" in out["message"]
    # The bot, as the owner: a rule from before the record is his.
    monkeypatch.setattr(owner_rules, "_owner", lambda: True)
    res = check(monkeypatch, capsys, led, [])
    assert [c["id"] for c in res["closed"]] == ["task-b1"] and res["kept"] == []
    assert _missed(res) == {"task-b1": (False, "")}
    assert row("task-b1")["closed_by"]["signal"] == "user_rule"
    close = next(e for e in events("task-b1") if e["kind"] == "close")
    assert close["ev"]["rule"] == "printer-mail-no-work"
    assert close["ev"]["quote"] == "print shop receipts are noise"
    led["owner"]["is"] = True
    rc, out = cli(monkeypatch, capsys, "close", "--id", "task-b2", "--user-rule", "no-such-rule")
    assert rc == 1 and "no active rule" in out["error"]


def test_a_repeat_closes_at_once_only_on_its_thread(led, monkeypatch, capsys):
    in_chat_turn(monkeypatch)
    # Bypass: any row named as a repeat of any other closed at once.
    rc, out = cli(monkeypatch, capsys, "close", "--id", "task-b1", "--duplicate-of", "task-b2")
    assert out["action"] == "proposed" and out["signal"] == "llm:chat-duplicate"
    assert row("task-b1")["status"] == "open" and row("task-b1")["close_proposal"]["evidence"]["of"] == "task-b2"
    # His confirm folds it into the row it repeats, which stays open.
    led["owner"]["is"] = True
    rc, out = cli(monkeypatch, capsys, "confirm", "--id", "task-b1", "--skip-archive")
    led["owner"]["is"] = False
    assert out["action"] == "closed" and row("task-b2")["status"] == "open"
    # Honest flow: two rows of one thread fold at once.
    rc, out = cli(monkeypatch, capsys, "close", "--id", "response-a2", "--duplicate-of", "response-a1",
                  "--skip-archive")
    assert out["action"] == "closed" and row("response-a2")["closed_by"]["signal"] == "duplicate_of"
    assert row("response-a1")["status"] == "open"


def test_a_repeat_of_a_closed_row_is_a_proposal(led, monkeypatch, capsys):
    led["owner"]["is"] = True
    cli(monkeypatch, capsys, "close", "--id", "response-a1", "--signal", "user_handled", "--skip-archive",
        "--no-sweep")
    led["owner"]["is"] = False
    in_chat_turn(monkeypatch)
    rc, out = cli(monkeypatch, capsys, "close", "--id", "response-a2", "--duplicate-of", "response-a1")
    assert out["action"] == "proposed" and row("response-a2")["status"] == "open"


def _one_case(led, monkeypatch, rows=("task-b1", "task-b2"), *, by_owner: bool,
              apart: bool = False):
    """Put `rows` into one made-up work case, all on one part of it (or,
    `apart`, each on a part of its own): by intake (an owner process,
    whose links its own record keeps) or by a case verb a lane ran."""
    import case_links
    import cases
    monkeypatch.setattr(case_links, "_owner", lambda: led["owner"]["is"])
    monkeypatch.setenv("EA_PRIVATE_DIR", str(led["tmp"] / "private"))
    (led["tmp"] / "private").mkdir(mode=0o700, exist_ok=True)
    led["owner"]["is"] = by_owner
    conn = sqlite3.connect(str(led["path"]))
    conn.row_factory = sqlite3.Row
    try:
        actor = "intake" if by_owner else "cli:chat"
        cid = cases.ensure_case(conn, "letter", "Pat Example", "pat@example.org")
        pid = ""
        for n, rid in enumerate(rows):
            if not pid or apart:
                pid = cases.add_part(conn, cid, f"Sample Fund {n}", ledger_id=rid, actor=actor)
            else:
                assert cases.link_row(conn, rid, cid, pid, actor=actor)
        conn.commit()
    finally:
        conn.close()
        led["owner"]["is"] = False
    return cid


def test_a_repeat_in_a_case_intake_made_closes_when_the_run_ends(led, monkeypatch, capsys):
    """The honest flow: intake put both rows in the case, a chat turn says
    one repeats the other, and the owner's check after the turn folds it,
    with no word of his, as the close at once did."""
    _one_case(led, monkeypatch, by_owner=True)
    in_chat_turn(monkeypatch)
    rc, out = cli(monkeypatch, capsys, "close", "--id", "task-b2", "--duplicate-of", "task-b1")
    assert out["action"] == "claimed" and row("task-b2")["status"] == "open"
    res = check(monkeypatch, capsys, led, [])
    assert [c["id"] for c in res["closed"]] == ["task-b2"] and not res["kept"]
    assert _missed(res) == {"task-b2": (False, "")}
    assert row("task-b2")["status"] == "completed"
    assert row("task-b2")["closed_by"]["signal"] == "duplicate_of"
    assert row("task-b1")["status"] == "open"


def test_a_scheduled_run_folds_a_repeat_in_a_case_intake_made(led, monkeypatch, capsys):
    _one_case(led, monkeypatch, by_owner=True)
    run = "cron-morning-20261120-0700"
    monkeypatch.setenv("EA_RUN_ID", run)
    rc, out = cli(monkeypatch, capsys, "close", "--id", "task-b2", "--duplicate-of", "task-b1")
    assert out["action"] == "claimed"
    check(monkeypatch, capsys, led, [], run=run)
    assert row("task-b2")["status"] == "completed" and row("task-b1")["status"] == "open"


def test_a_row_a_lane_put_in_a_case_does_not_fold_without_the_owner(led, monkeypatch, capsys):
    """Bypass: a lane linked an unrelated row into a case and folded
    another row of that case into it, or it into another: the shared case
    closed a row with no word of the owner's. The owner's record does not
    hold a link a lane made, so the fold stays a proposal he confirms."""
    _one_case(led, monkeypatch, by_owner=False)
    in_chat_turn(monkeypatch)
    rc, out = cli(monkeypatch, capsys, "close", "--id", "task-b2", "--duplicate-of", "task-b1")
    assert out["action"] == "claimed" and "Do not report" in out["message"]
    res = check(monkeypatch, capsys, led, [])
    assert not res["closed"] and res["kept"][0]["id"] == "task-b2" and res["kept"][0]["fold"] == "case"
    got = row("task-b2")
    assert got["status"] == "open" and not led["archived"]
    assert got["close_proposal"]["evidence"]["of"] == "task-b1"
    assert "close_claim" not in got
    # the owner's tap on the card folds it
    led["owner"]["is"] = True
    rc, out = cli(monkeypatch, capsys, "confirm", "--id", "task-b2")
    assert row("task-b2")["status"] == "completed" and row("task-b1")["status"] == "open"


def test_one_row_of_the_owners_and_one_a_lane_linked_do_not_fold(led, monkeypatch, capsys):
    """Intake put one row in the case; a lane put the other beside it."""
    import cases
    cid = _one_case(led, monkeypatch, rows=("task-b1",), by_owner=True)
    conn = sqlite3.connect(str(led["path"]))
    conn.row_factory = sqlite3.Row
    assert cases.link_row(conn, "task-b2", cid, actor="cli:chat")
    conn.commit()
    conn.close()
    in_chat_turn(monkeypatch)
    for rid, into in (("task-b2", "task-b1"),):
        rc, out = cli(monkeypatch, capsys, "close", "--id", rid, "--duplicate-of", into)
        assert out["action"] == "claimed"
    res = check(monkeypatch, capsys, led, [])
    assert not res["closed"] and row("task-b2")["status"] == "open"


def test_a_link_a_lane_made_again_does_not_count_as_the_owners(led, monkeypatch, capsys):
    """Intake put both rows in one case; a lane then moved both into a case
    of its own. The record names the first case, so the fold waits."""
    import cases
    _one_case(led, monkeypatch, by_owner=True)
    conn = sqlite3.connect(str(led["path"]))
    conn.row_factory = sqlite3.Row
    other = cases.ensure_case(conn, "letter", "Sam Sample", "sam@example.org")
    assert cases.link_row(conn, "task-b1", other, actor="cli:chat")
    assert cases.link_row(conn, "task-b2", other, actor="cli:chat")
    conn.commit()
    conn.close()
    in_chat_turn(monkeypatch)
    rc, out = cli(monkeypatch, capsys, "close", "--id", "task-b2", "--duplicate-of", "task-b1")
    assert out["action"] == "claimed"
    res = check(monkeypatch, capsys, led, [])
    assert not res["closed"] and row("task-b2")["status"] == "open"


def test_a_repeat_in_a_case_from_a_lane_with_no_owner_step_is_a_proposal(led, monkeypatch, capsys):
    _one_case(led, monkeypatch, by_owner=True)
    rc, out = cli(monkeypatch, capsys, "close", "--id", "task-b2", "--duplicate-of", "task-b1")
    assert out["action"] == "proposed" and row("task-b2")["status"] == "open"
    assert "close_claim" not in row("task-b2")


def test_a_repeat_in_a_case_with_his_words_closes_on_the_words(led, monkeypatch, capsys):
    """A lane's own link, and the owner's words: his words decide, as for
    a repeat on another thread."""
    _one_case(led, monkeypatch, by_owner=False)
    in_chat_turn(monkeypatch)
    rc, out = cli(monkeypatch, capsys, "close", "--id", "task-b2", "--duplicate-of", "task-b1",
                  "--user-said", "the poster tube is booked")
    assert out["action"] == "claimed"
    check(monkeypatch, capsys, led, ["ok the poster tube is booked now"])
    assert row("task-b2")["status"] == "completed"


def test_the_record_of_case_links_is_the_owners_alone(led, monkeypatch):
    """A resident process writes nothing to the record and reads nothing
    from it, whatever it calls."""
    import case_links
    cid = _one_case(led, monkeypatch, by_owner=True)
    led["owner"]["is"] = True
    assert case_links.same_case("task-b1", "task-b2", cid)
    assert not case_links.same_case("task-b1", "task-b2", "another-case")
    led["owner"]["is"] = False
    assert not case_links.same_case("task-b1", "task-b2", cid)
    case_links.note("response-a1", cid, by="cli:chat")
    led["owner"]["is"] = True
    assert case_links.case_of("response-a1") == ""
    mode = (led["tmp"] / "private" / case_links.RECORD_NAME).stat().st_mode & 0o777
    assert mode == 0o600


def _reply_seen(rid: str) -> dict:
    """The owner's process found his own reply on the row's thread."""
    conn = sqlite3.connect(str(ledger.DB_PATH))
    try:
        res = closure.settle(conn, rid, signal="user_replied_outlook", actor="closure_scrubber",
                             note="the user replied in its thread")
        conn.commit()
        return res
    finally:
        conn.close()


def test_his_reply_on_a_thread_a_lane_gave_a_row_proposes(led, monkeypatch, capsys):
    """Bypass: a lane moved a reply row onto another thread, and the
    owner's reply there closed it. A thread a lane gave a row is not its
    own: his reply is a proposal on it. On a thread his own process set
    the reply closes as before (and on the thread a row came with:
    test_closure_policy.py)."""
    in_chat_turn(monkeypatch)
    rc, out = cli(monkeypatch, capsys, "update", "--id", "response-a2", "--conversation-id", "conv-9")
    assert rc == 0 and row("response-a2")["conversation_id"] == "conv-9"
    assert _reply_seen("response-a2")["action"] == "proposed"
    assert row("response-a2")["status"] == "open"
    led["owner"]["is"] = True
    monkeypatch.delenv("EA_RUN_ID")
    rc, out = cli(monkeypatch, capsys, "update", "--id", "response-a1", "--conversation-id", "conv-7")
    assert rc == 0, out
    assert _reply_seen("response-a1")["action"] == "closed"
    assert row("response-a2")["status"] == "open"


def test_a_repeat_with_his_words_closes_both_once_the_words_are_found(led, monkeypatch, capsys):
    in_chat_turn(monkeypatch)
    rc, out = cli(monkeypatch, capsys, "close", "--id", "response-a2", "--duplicate-of", "response-a1",
                  "--user-said", "answered the tour email")
    assert out["action"] == "closed" and out["repeats"]["action"] == "claimed"
    assert row("response-a1")["status"] == "open"
    check(monkeypatch, capsys, led, ["I answered the tour email this morning"])
    assert row("response-a1")["status"] == "completed"
    assert row("response-a1")["closed_by"]["signal"] == "user_stated"


def test_an_owner_process_folds_any_repeat_as_before(led, monkeypatch, capsys):
    led["owner"]["is"] = True
    rc, out = cli(monkeypatch, capsys, "close", "--id", "task-b1", "--duplicate-of", "task-b2",
                  "--skip-archive")
    assert out["action"] == "closed" and row("task-b2")["status"] == "open"


def test_a_row_a_lane_moved_to_a_thread_does_not_fold_at_once(led, monkeypatch, capsys):
    """Bypass: a lane moved a row onto another row's thread (`update
    --conversation-id`), and the two then counted as one thread, so the
    fold closed it at once. A thread a lane gave a row is not its own: the
    fold is a proposal. A row with no thread tied to one is the same."""
    in_chat_turn(monkeypatch)
    for rid, target in (("task-b1", "conv-3"), ("demo-none", "conv-3")):
        if rid == "demo-none":
            conn = sqlite3.connect(str(led["path"]))
            conn.execute("INSERT INTO ledger (id, type, status, description, conversation_id, "
                         "source_message_id, date_identified, last_action, metadata, created_at, "
                         "updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                         (rid, "task", "open", "Order the easel", "", "", NOW, "", "{}", NOW, NOW))
            conn.commit()
            conn.close()
        rc, out = cli(monkeypatch, capsys, "update", "--id", rid, "--conversation-id", target)
        assert rc == 0 and row(rid)["conversation_id"] == target
        rc, out = cli(monkeypatch, capsys, "close", "--id", rid, "--duplicate-of", "task-b2")
        assert out["action"] == "proposed" and row(rid)["status"] == "open", rid
    # The row it was moved onto does not fold into the moved row either.
    rc, out = cli(monkeypatch, capsys, "close", "--id", "task-b2", "--duplicate-of", "task-b1")
    assert out["action"] == "proposed" and row("task-b2")["status"] == "open"


def _created(led, rid: str, at: str) -> None:
    conn = sqlite3.connect(str(led["path"]))
    conn.execute("UPDATE ledger SET created_at = ? WHERE id = ?", (at, rid))
    conn.commit()
    conn.close()


def test_a_row_a_lane_added_to_a_thread_is_not_the_survivor_of_an_older_row(
        led, monkeypatch, capsys):
    """Bypass: a lane added a row on another row's thread, then called the
    older row a repeat of the new one; the older row, and every reply row
    of its thread, closed at once. A fold closes at once only into the row
    that was there first."""
    in_chat_turn(monkeypatch)
    # in the same second as the rows of the thread
    rc, out = cli(monkeypatch, capsys, "add", "--id", "planted-1", "--type", "response_needed",
                  "--description", "Anything", "--conversation-id", "conv-1", "--closes-on", "manual")
    assert rc == 0 and row("planted-1")["conversation_id"] == "conv-1"
    rc, out = cli(monkeypatch, capsys, "close", "--id", "response-a1", "--duplicate-of", "planted-1")
    assert out["action"] == "proposed", out
    assert row("response-a1")["status"] == "open" and row("response-a2")["status"] == "open"
    # and later than them
    monkeypatch.setattr(ledger, "_now", lambda: "2026-11-20T17:05:00Z")
    rc, out = cli(monkeypatch, capsys, "add", "--id", "planted-2", "--type", "response_needed",
                  "--description", "Anything else", "--conversation-id", "conv-1",
                  "--closes-on", "manual")
    assert rc == 0
    rc, out = cli(monkeypatch, capsys, "close", "--id", "response-a2", "--duplicate-of", "planted-2")
    assert out["action"] == "proposed", out
    assert row("response-a1")["status"] == "open" and row("response-a2")["status"] == "open"
    assert led["archived"] == []
    # with his words it is a claim on the older row, never a close now
    rc, out = cli(monkeypatch, capsys, "close", "--id", "response-a2", "--duplicate-of", "planted-2",
                  "--user-said", "that one is a repeat")
    assert row("response-a2")["status"] == "open" and led["archived"] == []
    # the new row folds into the older one at once: nothing the list held is lost
    rc, out = cli(monkeypatch, capsys, "close", "--id", "planted-2", "--duplicate-of", "response-a1",
                  "--skip-archive")
    assert out["action"] == "closed" and row("response-a1")["status"] == "open"


def test_a_repeat_folds_at_once_into_the_older_row_whoever_added_it(led, monkeypatch, capsys):
    """Honest flows: a newer repeat folds into an older row a lane added
    in an earlier turn, and of two rows written in the same second the
    later folds into the earlier."""
    in_chat_turn(monkeypatch)
    monkeypatch.setattr(ledger, "_now", lambda: "2026-11-19T09:00:00Z")
    cli(monkeypatch, capsys, "add", "--id", "asked-1", "--type", "task",
        "--description", "Order the easel", "--conversation-id", "conv-7", "--closes-on", "manual")
    led["owner"]["is"] = True
    monkeypatch.setattr(ledger, "_now", lambda: NOW)
    for rid in ("found-1", "found-2"):
        cli(monkeypatch, capsys, "add", "--id", rid, "--type", "task",
            "--description", "Order the easel (mail)", "--conversation-id", "conv-7",
            "--closes-on", "manual")
    led["owner"]["is"] = False
    in_chat_turn(monkeypatch, OTHER_RUN)
    # same second: the later row into the earlier one, never the reverse
    rc, out = cli(monkeypatch, capsys, "close", "--id", "found-1", "--duplicate-of", "found-2",
                  "--skip-archive")
    assert out["action"] == "proposed" and row("found-1")["status"] == "open"
    cli(monkeypatch, capsys, "add", "--id", "found-4", "--type", "task",
        "--description", "Order the easel (again)", "--conversation-id", "conv-7",
        "--closes-on", "manual")
    rc, out = cli(monkeypatch, capsys, "close", "--id", "found-2", "--duplicate-of", "found-4",
                  "--skip-archive")
    assert out["action"] == "proposed" and row("found-2")["status"] == "open"
    rc, out = cli(monkeypatch, capsys, "close", "--id", "found-2", "--duplicate-of", "found-1",
                  "--skip-archive")
    assert out["action"] == "closed" and row("found-1")["status"] == "open"
    rc, out = cli(monkeypatch, capsys, "close", "--id", "found-1", "--duplicate-of", "asked-1",
                  "--skip-archive")
    assert out["action"] == "closed" and row("asked-1")["status"] == "open"
    # a survivor whose date cannot be read is not taken as older
    _created(led, "asked-1", "some time ago")
    rc, out = cli(monkeypatch, capsys, "close", "--id", "found-4", "--duplicate-of", "asked-1",
                  "--skip-archive")
    assert out["action"] == "proposed" and row("found-4")["status"] == "open"


def test_a_thread_the_owner_set_or_a_lane_moved_back_still_folds(led, monkeypatch, capsys):
    """Honest flows: the owner's own process moves a row to a thread, and
    the fold then closes at once; a lane that moved a row away and an
    owner process that set it back leaves the row on a thread of its own."""
    led["owner"]["is"] = True
    cli(monkeypatch, capsys, "update", "--id", "task-b1", "--conversation-id", "conv-3")
    led["owner"]["is"] = False
    in_chat_turn(monkeypatch)
    rc, out = cli(monkeypatch, capsys, "close", "--id", "task-b2", "--duplicate-of", "task-b1",
                  "--skip-archive")
    assert out["action"] == "closed" and row("task-b1")["status"] == "open"
    cli(monkeypatch, capsys, "update", "--id", "response-a2", "--conversation-id", "conv-9")
    led["owner"]["is"] = True
    cli(monkeypatch, capsys, "update", "--id", "response-a2", "--conversation-id", "conv-1")
    led["owner"]["is"] = False
    rc, out = cli(monkeypatch, capsys, "close", "--id", "response-a2", "--duplicate-of",
                  "response-a1", "--skip-archive")
    assert out["action"] == "closed"


def test_a_word_a_lane_wrote_into_the_item_does_not_carry_a_short_quote(
        led, monkeypatch, capsys):
    """Bypass: a lane wrote the owner's earlier word into the row's
    description, then claimed that word for the row. The row's words do
    not count for a claim, so the row stays open on its proposal."""
    said = ["ok done, thanks", "what is on my list for Friday?"]
    in_chat_turn(monkeypatch)
    cli(monkeypatch, capsys, "update", "--id", "task-b1", "--description",
        "Send the poster file to the printer (done?)")
    cli(monkeypatch, capsys, "close", "--id", "task-b1", "--user-said", "done")
    res = check(monkeypatch, capsys, led, said)
    assert res["closed"] == [] and [k["id"] for k in res["kept"]] == ["task-b1"]
    assert row("task-b1")["status"] == "open" and led["archived"] == []
    assert row("task-b1")["close_proposal"]["why"].startswith("not found in your messages")
    # scattered single words of an earlier message, on a row they do not name
    in_chat_turn(monkeypatch, OTHER_RUN)
    cli(monkeypatch, capsys, "close", "--id", "task-b2", "--user-said", "ok ... thanks")
    res = check(monkeypatch, capsys, led, said, run=OTHER_RUN)
    assert res["closed"] == [] and row("task-b2")["status"] == "open" and led["archived"] == []


def test_a_short_quote_counts_only_in_his_newest_message(led, monkeypatch, capsys):
    """Bypass: a one-word quote ("done", "yes") counted when the owner had
    typed the word anywhere in the conversation. A quote under three words
    counts in the newest of his messages; anywhere else the row stays
    open on its proposal. Nothing of the row lifts that, and an ellipsis
    does not make a quote longer."""
    said = ["yes, please book the room", "what is on my list for Friday?"]
    in_chat_turn(monkeypatch)
    cli(monkeypatch, capsys, "close", "--id", "task-b1", "--user-said", "yes")
    res = check(monkeypatch, capsys, led, said)
    assert res["closed"] == [] and [k["id"] for k in res["kept"]] == ["task-b1"]
    assert row("task-b1")["status"] == "open"
    assert row("task-b1")["close_proposal"]["why"].startswith("not found in your messages")
    # the same word in the message the turn answers is his word on it
    in_chat_turn(monkeypatch, OTHER_RUN)
    cli(monkeypatch, capsys, "close", "--id", "task-b2", "--user-said", "done")
    res = check(monkeypatch, capsys, led, said + ["Done"], run=OTHER_RUN)
    assert [c["id"] for c in res["closed"]] == ["task-b2"]
    # the row's own words do not lift it: a lane writes the description
    # and a sender chooses the name
    poster = {"description": "Send the poster file to the printer", "from_name": "Sent Poster"}
    assert not closure.claim_heard("poster sent", ["poster sent yesterday", "and what about lunch?"],
                                   poster)
    assert not closure.claim_heard("it's sent", ["it's sent", "and what about lunch?"], poster)
    assert closure.claim_heard("poster sent", ["and what about lunch?", "poster sent"], poster)
    # single words on either side of an ellipsis are still a short quote
    earlier = ["I'm done with the budget draft for now, thanks", "what is next?"]
    assert not closure.claim_heard("done ... the ... thanks", earlier)
    assert not closure.claim_heard("done \u2026 thanks", earlier)
    assert not closure.claim_heard("I'm done ... draft for ... thanks", earlier)
    assert closure.claim_heard("done ... the ... thanks", earlier[:1])
    assert closure.claim_heard("done with the ... thanks", earlier)
    # three words or more count as before
    assert closure.claim_heard("book the room", said, {"description": "Lab tour dates"})
    # a reject on his word is held to the same test
    led["owner"]["is"] = True
    cli(monkeypatch, capsys, "propose", "--id", "response-a1", "--signal", "reply_in_thread",
        "--why", "a reply in its thread")
    led["owner"]["is"] = False
    in_chat_turn(monkeypatch, "18c0ffee222-aaaaaa111111")
    cli(monkeypatch, capsys, "reject", "--id", "response-a1", "--user-said", "yes")
    res = check(monkeypatch, capsys, led, said, run="18c0ffee222-aaaaaa111111")
    assert res["rejected"] == [] and [k["id"] for k in res["unheard"]] == ["response-a1"]


def test_a_claim_not_found_on_a_work_case_row_leaves_its_proposal(led, monkeypatch, capsys):
    """A work case takes no model's reading, so a claim on a case row used
    to leave no proposal: when its words were not found the owner was told
    the row waited for his OK, and nothing did. The claim's proposal now
    stands on a case row as on any other; evidence a model read still
    proposes nothing there."""
    import cases
    conn = sqlite3.connect(str(led["path"]))
    conn.row_factory = sqlite3.Row
    cid = cases.ensure_case(conn, "letter", "Pat Example", "pat@example.org")
    assert cases.link_row(conn, "task-b1", cid)
    conn.commit()
    assert closure.propose(conn, "task-b1", signal="llm:reconcile", actor="t",
                           note="looks answered")["action"] == "skipped"
    conn.commit()
    conn.close()
    in_chat_turn(monkeypatch)
    rc, out = cli(monkeypatch, capsys, "close", "--id", "task-b1", "--user-said",
                  "the letter went out this morning")
    assert out["action"] == "claimed"
    res = check(monkeypatch, capsys, led, ["can you look at the lab tour thread?"])
    assert [k["id"] for k in res["kept"]] == ["task-b1"]
    r = row("task-b1")
    assert r["status"] == "open"
    assert r["close_proposal"]["why"].startswith("not found in your messages")
    # his tap on that proposal closes the case row on his word
    led["owner"]["is"] = True
    rc, out = cli(monkeypatch, capsys, "confirm", "--id", "task-b1", "--skip-archive")
    assert out["action"] == "closed" and row("task-b1")["closed_by"]["signal"] == "user_confirmed"


# ── 2. a row's source ─────────────────────────────────────────────────

def test_no_update_retags_a_rows_source(led, monkeypatch, capsys):
    """Bypass: `update --set source=plugin:x` took a core row off every core
    list, with no event of it."""
    for owner in (False, True):
        led["owner"]["is"] = owner
        rc, out = cli(monkeypatch, capsys, "update", "--id", "task-b1", "--set", "source=plugin:x")
        assert rc == 1 and "source" in out["error"]
        rc, out = cli(monkeypatch, capsys, "update", "--id", "demo-notes-1", "--set", "source=")
        assert rc == 1
    assert "source" not in row("task-b1") and row("demo-notes-1")["source"] == "plugin:demo-notes"
    rc, out = cli(monkeypatch, capsys, "list", "--status", "open")
    assert "task-b1" in [e["id"] for e in out["entries"]]
    rc, out = cli(monkeypatch, capsys, "update", "--id", "task-b1", "--set", "close_claim=x")
    assert rc == 1


def test_only_the_plugin_helpers_own_tag_adds_a_source(led, monkeypatch, capsys):
    rc, out = cli(monkeypatch, capsys, "add", "--id", "hide-1", "--type", "task",
                  "--description", "x", "--set", "source=plugin:demo-notes")
    assert rc == 1 and row("hide-1") is None
    monkeypatch.setenv("EA_PLUGIN_NAME", "demo-notes")
    rc, out = cli(monkeypatch, capsys, "add", "--id", "demo-notes-2", "--type", "task",
                  "--description", "x", "--set", "source=plugin:other")
    assert rc == 1
    rc, out = cli(monkeypatch, capsys, "add", "--id", "demo-notes-2", "--type", "task",
                  "--description", "x", "--set", "source=plugin:demo-notes")
    assert rc == 0 and row("demo-notes-2")["source"] == "plugin:demo-notes"
    rc, out = cli(monkeypatch, capsys, "add", "--id", "core-3", "--type", "task",
                  "--description", "x", "--set", "source=")
    assert rc == 0 and ledger.is_core_row(row("core-3"))


def test_the_plugin_helper_still_adds_its_rows(led, monkeypatch, capsys):
    """ea_plugins/ledger.add passes its tag through `--set source=` in a
    plugin run: that path stays open, and its extra fields cannot replace
    the tag."""
    from ea_plugins import ledger as helper
    monkeypatch.setenv("EA_PLUGIN_NAME", "demo-notes")

    def run(cmd, **kw):
        monkeypatch.setattr(sys, "argv", ["ledger.py", *cmd[2:]])
        rc = ledger.main()
        out = capsys.readouterr().out.strip().splitlines()
        return types.SimpleNamespace(returncode=rc or 0, stdout=out[-1] if out else "", stderr="")
    with patch.object(helper.subprocess, "run", side_effect=run):
        assert helper.add(id="demo-notes-9", type="task", description="Water the plants")["ok"]
        with pytest.raises(Exception):
            helper.add(id="demo-notes-10", type="task", description="x", source="plugin:other")
    assert row("demo-notes-9")["source"] == "plugin:demo-notes" and row("demo-notes-10") is None


def test_one_predicate_says_what_a_core_row_is(led, monkeypatch, capsys):
    assert ledger.is_core_row(None) and ledger.is_core_row({"source": ""})
    assert ledger.is_core_row({"source": "  "}) and ledger.is_core_row({"id": "x"})
    assert not ledger.is_core_row({"source": "plugin:demo-notes"})
    conn = sqlite3.connect(str(led["path"]))
    conn.execute("UPDATE ledger SET source = '' WHERE id = 'task-b2'")
    conn.commit()
    conn.close()
    # A blank source is listed with the core rows and judged as one.
    rc, out = cli(monkeypatch, capsys, "list", "--status", "open")
    assert "task-b2" in [e["id"] for e in out["entries"]]
    assert "source" not in row("task-b2")
    assert closure.tier("llm:chat", {"id": "task-b2", "type": "task", "source": ""}) == closure.PROPOSAL
    assert closure.is_plugin_row({"source": "plugin:demo-notes"})
    # normalize writes it as NULL.
    conn = sqlite3.connect(str(led["path"]))
    conn.row_factory = sqlite3.Row
    rep = ledger.normalize_rows(conn)
    assert conn.execute("SELECT source FROM ledger WHERE id = 'task-b2'").fetchone()[0] is None
    assert rep["changed"] == 1 and rep["dates"] == 0
    assert conn.execute("SELECT source FROM ledger WHERE id = 'demo-notes-1'").fetchone()[0] \
        == "plugin:demo-notes"
    conn.close()


# ── 3. the owner's verbs ──────────────────────────────────────────────

def _proposed(monkeypatch, capsys, rid="task-b1"):
    cli(monkeypatch, capsys, "propose", "--id", rid, "--why", "looks sent")
    assert row(rid)["close_proposal"]


def test_reject_is_the_owners_or_his_checked_words(led, monkeypatch, capsys):
    _proposed(monkeypatch, capsys)
    # Bypass: a model lane vetoed a proposal with no word of his.
    rc, out = cli(monkeypatch, capsys, "reject", "--id", "task-b1")
    assert rc == 1 and row("task-b1")["close_proposal"]
    monkeypatch.setenv("EA_RUN_ID", "cron-weekly-audit-20261120")
    rc, out = cli(monkeypatch, capsys, "reject", "--id", "task-b1", "--user-said", "not yet")
    assert rc == 1 and "no message" in out["error"]
    # In a chat turn, his words reject when the turn ends, once found.
    in_chat_turn(monkeypatch)
    rc, out = cli(monkeypatch, capsys, "reject", "--id", "task-b1", "--user-said", "not printed yet")
    assert out["action"] == "claimed" and row("task-b1")["close_proposal"]
    res = check(monkeypatch, capsys, led, ["hmm"])
    assert [u["id"] for u in res["unheard"]] == ["task-b1"] and row("task-b1")["close_proposal"]
    cli(monkeypatch, capsys, "reject", "--id", "task-b1", "--user-said", "not printed yet")
    res = check(monkeypatch, capsys, led, ["No, it's not printed yet."])
    assert [r["id"] for r in res["rejected"]] == ["task-b1"]
    r = row("task-b1")
    assert "close_proposal" not in r and r["close_vetoes"]["*"] == NOW
    rej = next(e for e in events("task-b1") if e["kind"] == "reject")
    assert rej["ev"]["quote"] == "not printed yet"


def test_the_owners_reject_and_carded_mark_work_and_the_lanes_do_not(led, monkeypatch, capsys):
    _proposed(monkeypatch, capsys)
    rc, out = cli(monkeypatch, capsys, "proposals", "--mark-carded", "task-b1")
    assert rc == 1 and not row("task-b1")["close_proposal"]["carded"]
    rc, listed = cli(monkeypatch, capsys, "proposals")
    assert rc == 0 and [e["id"] for e in listed["entries"]] == ["task-b1"]
    led["owner"]["is"] = True
    rc, out = cli(monkeypatch, capsys, "proposals", "--mark-carded", "task-b1")
    assert rc == 0 and row("task-b1")["close_proposal"]["carded"] == NOW
    rc, out = cli(monkeypatch, capsys, "reject", "--id", "task-b1", "--surface", "card")
    assert out["action"] == "kept_open" and "close_proposal" not in row("task-b1")


# ── 4. an owner process names its signal ──────────────────────────────

def test_an_owner_close_with_no_signal_is_refused_not_his_word(led, monkeypatch, capsys):
    """Bypass: an owner process's close that named nothing was recorded as
    the owner's own word ("via owner process")."""
    led["owner"]["is"] = True
    rc, out = cli(monkeypatch, capsys, "close", "--id", "task-b1", "--note", "done")
    assert rc == 1 and "names the signal" in out["error"] and row("task-b1")["status"] == "open"
    rc, out = cli(monkeypatch, capsys, "update", "--id", "task-b1", "--status", "completed")
    assert rc == 1 and row("task-b1")["status"] == "open"
    assert not [e for e in events("task-b1") if e["kind"] == "close"]
    # A plugin's own row closes as the plugin's, never as his word.
    rc, out = cli(monkeypatch, capsys, "close", "--id", "demo-notes-1", "--skip-archive")
    assert out["action"] == "closed" and row("demo-notes-1")["closed_by"]["signal"] == closure.PLUGIN_CLOSE
    # Named signals close as before.
    rc, out = cli(monkeypatch, capsys, "close", "--id", "task-b1", "--signal", "user_handled")
    assert out["action"] == "closed"


def test_a_model_lanes_close_by_update_is_a_proposal_with_its_fields(led, monkeypatch, capsys):
    in_chat_turn(monkeypatch)
    rc, out = cli(monkeypatch, capsys, "update", "--id", "task-b1", "--status", "completed",
                  "--last-action", "sent to the printer")
    assert out["close"] == "proposed" and row("task-b1")["status"] == "open"
    kinds = [e["kind"] for e in events("task-b1")]
    assert kinds.count("propose") == 1 and kinds.count("update") == 1


def test_the_admissions_filter_closes_on_its_own_signal(led, monkeypatch, capsys):
    import admissions_filter as af
    seen = []

    def run(cmd, **kw):
        seen.append(cmd)
        if "search" in cmd:
            return types.SimpleNamespace(returncode=0, stderr="", stdout=json.dumps(
                {"entries": [{"id": "response-a1"}]}))
        return types.SimpleNamespace(returncode=0, stderr="", stdout="{}")
    with patch("subprocess.run", side_effect=run):
        af.close_auto_rows("conv-1")
    close = next(c for c in seen if "close" in c)
    assert close[close.index("--signal") + 1] == "admissions_filter" and "--user-rule" not in close
    led["owner"]["is"] = True
    rc, out = cli(monkeypatch, capsys, "close", "--id", "response-a1", "--signal", "admissions_filter",
                  "--skip-archive")
    assert out["action"] == "closed"
    # The filter's close is code's, never the owner's word on the thread.
    assert ledger.owner_decisions(["conv-1"]) == {}
    led["owner"]["is"] = False
    rc, out = cli(monkeypatch, capsys, "close", "--id", "response-a2", "--signal", "admissions_filter")
    assert out["action"] == "proposed"


def test_the_claim_events_are_ones_every_reader_knows(led, monkeypatch, capsys):
    import item_work
    in_chat_turn(monkeypatch)
    cli(monkeypatch, capsys, "close", "--id", "task-b1", "--user-said", "printed")
    check(monkeypatch, capsys, led, ["nope"])
    kinds = {e["kind"] for e in events("task-b1")}
    assert kinds <= set(closure.HISTORY_KINDS) | set(closure.CHANGE_KINDS)
    for e in events("task-b1"):
        assert item_work.act_of(e) == ""          # a lane's claim is not his act
    conn = sqlite3.connect(str(led["path"]))
    assert closure.report(conn)["signals"]["llm:chat"]["proposed"] == 1
    conn.close()


# ── 5. which rows a send closes ───────────────────────────────────────

@pytest.fixture
def links(tmp_path, monkeypatch):
    import draft_events
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setattr(draft_events, "JOURNAL", tmp_path / "state" / "draft-events.jsonl")
    (tmp_path / "state").mkdir(exist_ok=True)
    owner = {"is": True}
    monkeypatch.setattr(draft_events, "_is_owner", lambda: owner["is"])
    monkeypatch.setattr(draft_events, "_plain_id", lambda v: bool(v))
    return {"de": draft_events, "owner": owner, "priv": priv}


def test_the_owner_records_a_drafts_rows_and_the_resident_cannot(links):
    de = links["de"]
    de.record("created", "AAMkDRAFT1=", "create-reply", ledger_ids=["task-b1"])
    de.record("updated", "AAMkDRAFT1=", "update-draft", ledger_ids=["task-b2,task-b1"])
    assert de.owner_ledger_ids("AAMkDRAFT1=") == ["task-b1", "task-b2"]
    assert (links["priv"] / de.LINKS_FILE).stat().st_mode & 0o077 == 0
    links["owner"]["is"] = False
    de.record("updated", "AAMkDRAFT1=", "update-draft", ledger_ids=["response-a1"])
    assert de.owner_ledger_ids("AAMkDRAFT1=") == ["task-b1", "task-b2"]
    assert de.ledger_ids_of("AAMkDRAFT1=") == ["task-b1", "task-b2", "response-a1"]
    assert de.owner_ledger_ids("") == [] and de.owner_ledger_ids("AAMkOTHER=") == []


def _send_ns(confirms: dict):
    from chat.memory_frontend import MemoryFrontend
    fe = MemoryFrontend()
    ns = {"json": json, "datetime": datetime, "timezone": timezone, "SCRIPT_DIR": REPO,
          "FRONTEND": fe, "_load_draft_confirms": lambda: confirms,
          "log": types.SimpleNamespace(info=lambda *a, **k: None, debug=lambda *a, **k: None,
                                       warning=lambda *a, **k: None, error=lambda *a, **k: None)}
    exec(compile(bot_source.defs("_LEDGER_OPEN_STATUSES", "_close_ledger_for_draft"),
                 "ea-chat-bot.py[block]", "exec"), ns)
    return ns


def _ledger_stub(calls, rows: dict, conv_rows=(), quoted=()):
    def run(cmd, **kw):
        calls.append(list(cmd))
        r = types.SimpleNamespace(stdout="", stderr="", returncode=0)
        if "get" in cmd:
            r.stdout = json.dumps(rows.get(cmd[cmd.index("--id") + 1], {"error": "not found"}))
        elif "search" in cmd and "--conversation-id" in cmd:
            r.stdout = json.dumps({"entries": list(conv_rows)})
        elif "search" in cmd:
            r.stdout = json.dumps({"entries": list(quoted)})
        else:
            r.stdout = json.dumps({"ok": True, "action": "proposed" if "propose" in cmd else "closed"})
        return r
    return run


def _ids(calls, verb):
    return [c[c.index("--id") + 1] for c in calls if verb in c]


ROWS = {rid: {"id": rid, "type": "task", "status": "open", "description": rid, "conversation_id": "conv-x"}
        for rid in ("task-b1", "task-b2", "task-b3", "task-b4")}


def test_a_send_closes_only_the_rows_the_owners_record_names():
    """Bypass: a record appended to the resident's journal made the owner's
    send close a row the draft never named. Now that row is proposed; the
    rows the owner's record names close as before."""
    from preprocessor import draft_events as de
    calls = []
    ns = _send_ns({})
    with patch.object(de, "owner_ledger_ids", return_value=["task-b1"]), \
            patch.object(de, "ledger_ids_of", return_value=["task-b1", "task-b2"]), \
            patch("subprocess.run", side_effect=_ledger_stub(calls, ROWS)):
        ns["_close_ledger_for_draft"]("C1", "T1", "", "AAMkDRAFT1=")
    assert _ids(calls, "close") == ["task-b1"]
    prop = [c for c in calls if "propose" in c]
    assert _ids(calls, "propose") == ["task-b2"]
    assert prop[0][prop[0].index("--signal") + 1] == "linked_send"


def test_the_journal_narrows_the_owners_record_and_never_widens_it():
    from preprocessor import draft_events as de
    calls = []
    quoted = [{"id": "task-b4", "status": "open", "notes": "drafted AAMkDRAFT1= for it"}]
    ns = _send_ns({})
    with patch.object(de, "owner_ledger_ids", return_value=["task-b1", "task-b3"]), \
            patch.object(de, "ledger_ids_of", return_value=["task-b1"]), \
            patch("subprocess.run", side_effect=_ledger_stub(calls, ROWS, quoted=quoted)):
        ns["_close_ledger_for_draft"]("C1", "T1", "", "AAMkDRAFT1=")
    assert _ids(calls, "close") == ["task-b1"]
    # The row the journal dropped and the row whose notes quote the draft
    # go on the card; neither closes.
    assert sorted(_ids(calls, "propose")) == ["task-b3", "task-b4"]


def test_the_rows_kept_when_the_card_went_up_decide():
    """A row linked to the draft after its card was posted does not close
    on that card's send."""
    from preprocessor import draft_events as de
    calls = []
    ns = _send_ns({"AAMkDRAFT1=": {"rows": ["task-b1"]}})
    with patch.object(de, "owner_ledger_ids", return_value=["task-b1", "task-b2"]), \
            patch.object(de, "ledger_ids_of", return_value=[]), \
            patch("subprocess.run", side_effect=_ledger_stub(calls, ROWS)):
        ns["_close_ledger_for_draft"]("C1", "T1", "", "AAMkDRAFT1=")
    assert _ids(calls, "close") == ["task-b1"] and _ids(calls, "propose") == []


def test_the_card_registry_keeps_the_owners_rows_and_no_card_value_names_one():
    body = BOT_SRC[BOT_SRC.index("def _note_draft_confirmation"):BOT_SRC.index("def _set_draft_fingerprint")]
    assert '"rows": _owner_draft_rows(draft_id)' in body
    assert "ledger_id" not in body


# ── a case's two parts are two pieces of work ─────────────────────────

def test_rows_of_two_parts_of_one_case_do_not_fold_on_the_record(led, monkeypatch, capsys):
    """Bypass: intake put two rows on two parts of one case (two places,
    two dates), and a lane's fold of one into the other closed it: the
    record proved one case, not one piece of work. Two parts never fold
    on the record; two rows of one part do
    (test_a_repeat_in_a_case_intake_made_closes_when_the_run_ends)."""
    _one_case(led, monkeypatch, by_owner=True, apart=True)
    in_chat_turn(monkeypatch)
    rc, out = cli(monkeypatch, capsys, "close", "--id", "task-b2", "--duplicate-of", "task-b1")
    assert out["action"] == "claimed"
    res = check(monkeypatch, capsys, led, [])
    assert not res["closed"] and res["kept"][0]["id"] == "task-b2"
    assert row("task-b2")["status"] == "open" and not led["archived"]
    assert row("task-b2")["close_proposal"]["evidence"]["of"] == "task-b1"


def test_a_row_a_lane_moved_to_another_part_does_not_fold_there(led, monkeypatch, capsys):
    """Intake put the rows on two parts; a lane then linked one to the
    other's part. The record still names the part intake gave it."""
    import cases
    cid = _one_case(led, monkeypatch, by_owner=True, apart=True)
    conn = sqlite3.connect(str(led["path"]))
    conn.row_factory = sqlite3.Row
    pid = cases.case_link(dict(conn.execute("SELECT * FROM ledger WHERE id = 'task-b1'").fetchone()))["part"]
    assert pid and cases.link_row(conn, "task-b2", cid, pid, actor="cli:chat")
    conn.commit()
    conn.close()
    in_chat_turn(monkeypatch)
    cli(monkeypatch, capsys, "close", "--id", "task-b2", "--duplicate-of", "task-b1")
    res = check(monkeypatch, capsys, led, [])
    assert not res["closed"] and row("task-b2")["status"] == "open"


# ── a lane's delivered or declined mark on a case's row ───────────────

def _case_verb(led, fn):
    """Run one case verb as the resident lane (`cli:chat`)."""
    conn = sqlite3.connect(str(led["path"]))
    conn.row_factory = sqlite3.Row
    try:
        out = fn(conn)
        conn.commit()
        return out
    finally:
        conn.close()


def _part_of(led, rid: str) -> str:
    import cases
    conn = sqlite3.connect(str(led["path"]))
    conn.row_factory = sqlite3.Row
    try:
        return cases.case_link(dict(conn.execute("SELECT * FROM ledger WHERE id = ?",
                                                 (rid,)).fetchone()))["part"]
    finally:
        conn.close()


def test_a_delivery_a_lane_marks_on_a_row_it_linked_itself_closes_nothing(led, monkeypatch, capsys):
    """Bypass: a lane put any row into a case with a case verb and marked
    its part delivered, and the row closed at once with no word of the
    owner's. The mark is now a claim: the owner's record does not hold a
    link a lane made, so the row stays open on a proposal."""
    import cases
    _one_case(led, monkeypatch, rows=("task-b1",), by_owner=False)
    pid = _part_of(led, "task-b1")
    in_chat_turn(monkeypatch)
    out = _case_verb(led, lambda c: cases.record_delivered(c, pid, "uploaded", actor="cli:chat"))
    assert out["closed"] == [] and out["pending"] == ["task-b1"] and "Do not report" in out["note"]
    assert row("task-b1")["status"] == "open" and row("task-b1")["close_claim"]["done"]["case"]
    res = check(monkeypatch, capsys, led, [])
    assert not res["closed"] and res["kept"][0]["id"] == "task-b1" and res["kept"][0]["done"] == "case"
    got = row("task-b1")
    assert got["status"] == "open" and not led["archived"] and "close_claim" not in got
    assert got["close_proposal"]["signal"] == "letter_submitted"
    # his tap on the card closes it
    led["owner"]["is"] = True
    cli(monkeypatch, capsys, "confirm", "--id", "task-b1", "--skip-archive")
    assert row("task-b1")["status"] == "completed"


def test_a_delivery_a_lane_marks_on_a_row_intake_linked_closes_when_the_run_ends(
        led, monkeypatch, capsys):
    """The honest flow: intake made the case, the lane uploaded the work
    and marked it. The owner's check after the run closes the row by the
    kind's own signal, with no word of his."""
    import cases
    _one_case(led, monkeypatch, rows=("task-b1",), by_owner=True)
    pid = _part_of(led, "task-b1")
    in_chat_turn(monkeypatch)
    out = _case_verb(led, lambda c: cases.record_delivered(c, pid, "uploaded", actor="cli:chat"))
    assert out["pending"] == ["task-b1"] and row("task-b1")["status"] == "open"
    res = check(monkeypatch, capsys, led, [])
    assert [c["id"] for c in res["closed"]] == ["task-b1"] and not res["kept"]
    assert _missed(res) == {"task-b1": (True, "")}
    assert row("task-b1")["closed_by"]["signal"] == "letter_submitted"


def test_a_delivery_a_lane_marks_with_no_owner_step_is_a_proposal(led, monkeypatch, capsys):
    import cases
    _one_case(led, monkeypatch, rows=("task-b1",), by_owner=True)
    pid = _part_of(led, "task-b1")
    out = _case_verb(led, lambda c: cases.record_delivered(c, pid, "uploaded", actor="cli:chat"))
    assert out["pending"] == ["task-b1"]
    got = row("task-b1")
    assert got["status"] == "open" and "close_claim" not in got and got["close_proposal"]


def test_intake_and_the_owner_mark_a_delivery_at_once(led, monkeypatch, capsys):
    import cases
    _one_case(led, monkeypatch, rows=("task-b1",), by_owner=False)
    pid = _part_of(led, "task-b1")
    out = _case_verb(led, lambda c: cases.record_delivered(c, pid, "confirmation", actor="intake"))
    assert out["closed"] == ["task-b1"] and "pending" not in out
    assert row("task-b1")["status"] == "completed"


def test_a_lanes_decline_closes_only_on_words_the_owner_wrote(led, monkeypatch, capsys):
    """Bypass: a lane declined a case with any text as the owner's words,
    and its rows closed at once. The decline is now a claim his own
    messages settle."""
    import cases
    cid = _one_case(led, monkeypatch, rows=("task-b1",), by_owner=True)
    in_chat_turn(monkeypatch)
    out = _case_verb(led, lambda c: cases.decline(c, cid, actor="cli:chat",
                                                  quote="I will not write this one"))
    assert out["closed"] == [] and out["pending"] == ["task-b1"]
    res = check(monkeypatch, capsys, led, ["please draft the other letter"])
    assert not res["closed"] and res["kept"][0]["done"] == "declined"
    assert row("task-b1")["status"] == "open"


def test_a_lanes_decline_with_his_words_closes_when_the_turn_ends(led, monkeypatch, capsys):
    import cases
    cid = _one_case(led, monkeypatch, rows=("task-b1",), by_owner=False)
    in_chat_turn(monkeypatch)
    _case_verb(led, lambda c: cases.decline(c, cid, actor="cli:chat",
                                            quote="I will not write this one"))
    res = check(monkeypatch, capsys, led, ["Tell them I will not write this one, sorry"])
    assert _missed(res) == {"task-b1": (False, "I will not write this one")}
    assert row("task-b1")["closed_by"]["signal"] == "letter_declined"


def test_a_claim_cannot_carry_a_signal_that_is_not_the_cases_own(led, monkeypatch, capsys):
    """The claim sits in the ledger, which a lane writes: a signal in it
    that is not the row's own case kind (the owner's word, say) closes
    nothing, whatever the record holds."""
    import cases
    cid = _one_case(led, monkeypatch, rows=("task-b1",), by_owner=True)
    in_chat_turn(monkeypatch)
    conn = sqlite3.connect(str(led["path"]))
    conn.row_factory = sqlite3.Row
    res = closure.claim_done(conn, "task-b1", signal="letter_submitted", case_id=cid, run=CHAT_RUN,
                             lane="chat", actor="cli:chat", note="x", evidence={})
    assert res["action"] == "claimed"
    r = conn.execute("SELECT * FROM ledger WHERE id = 'task-b1'").fetchone()
    meta = json.loads(r["metadata"])
    meta["close_claim"]["done"]["signal"] = "user_stated"
    conn.execute("UPDATE ledger SET metadata = ? WHERE id = 'task-b1'", (json.dumps(meta),))
    conn.commit()
    conn.close()
    assert cases
    res = check(monkeypatch, capsys, led, [])
    assert not res["closed"] and row("task-b1")["status"] == "open"


def test_a_migration_of_rows_that_exist_writes_no_record(led, monkeypatch):
    """An owner step that links rows by the ledger as it stands proves
    nothing about who joined them: it leaves the record alone."""
    import case_links
    import cases
    monkeypatch.setattr(case_links, "_owner", lambda: led["owner"]["is"])
    monkeypatch.setenv("EA_PRIVATE_DIR", str(led["tmp"] / "private"))
    (led["tmp"] / "private").mkdir(mode=0o700, exist_ok=True)
    led["owner"]["is"] = True
    conn = sqlite3.connect(str(led["path"]))
    conn.row_factory = sqlite3.Row
    cid = cases.ensure_case(conn, "letter", "Pat Example", "pat@example.org")
    with cases.links_unrecorded():
        assert cases.link_row(conn, "task-b1", cid, role="case", actor="migration")
    assert case_links.case_of("task-b1") == ""
    assert cases.link_row(conn, "task-b2", cid, role="case", actor="intake")
    assert case_links.place_of("task-b2") == {"case": cid, "part": "", "role": "case"}
    conn.commit()
    conn.close()


# ── every key that joins a row to his mail ────────────────────────────

def _seen(rid: str, signal: str) -> dict:
    """The owner's process found evidence of `signal` for the row."""
    conn = sqlite3.connect(str(ledger.DB_PATH))
    try:
        res = closure.settle(conn, rid, signal=signal, actor="closure_scrubber", note="found")
        conn.commit()
        return res
    finally:
        conn.close()


def _add_row(led, rid: str, typ: str = "response_needed", conv: str = "", mid: str = "",
             meta: dict | None = None) -> None:
    conn = sqlite3.connect(str(led["path"]))
    conn.execute("INSERT INTO ledger (id, type, status, description, conversation_id, "
                 "source_message_id, date_identified, last_action, metadata, created_at, "
                 "updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                 (rid, typ, "open", "Needs response: the easel order", conv, mid, NOW, "",
                  json.dumps(meta or {}), NOW, NOW))
    conn.commit()
    conn.close()


def test_a_gmail_thread_a_lane_gave_a_row_proposes(led, monkeypatch, capsys):
    """Bypass: the check read only the Outlook thread id, so a lane set a
    row's Gmail thread and the owner's reply there closed it."""
    in_chat_turn(monkeypatch)
    rc, out = cli(monkeypatch, capsys, "update", "--id", "response-a2", "--gmail-thread-id", "g-9")
    assert rc == 0 and row("response-a2")["gmail_thread_id"] == "g-9"
    assert _seen("response-a2", "user_replied_gmail")["action"] == "proposed"
    assert row("response-a2")["status"] == "open"
    led["owner"]["is"] = True
    monkeypatch.delenv("EA_RUN_ID")
    rc, out = cli(monkeypatch, capsys, "update", "--id", "response-a1", "--gmail-thread-id", "g-7")
    assert rc == 0, out
    assert _seen("response-a1", "user_replied_gmail")["action"] == "closed"


def test_a_source_message_a_lane_gave_a_row_proposes(led, monkeypatch, capsys):
    """Bypass: a lane pointed a row at another mail, and the owner's
    archive of that mail closed the row."""
    _add_row(led, "response-c1", conv="conv-5", mid="m-c1")
    _add_row(led, "response-c2", conv="conv-6", mid="m-c2")
    in_chat_turn(monkeypatch)
    mid = "m-" + "z" * 150          # a real message id is longer than a short value
    rc, out = cli(monkeypatch, capsys, "update", "--id", "response-c1", "--set",
                  f"source_message_id={mid}")
    assert rc == 0 and row("response-c1")["source_message_id"] == mid
    change = [e for e in events("response-c1") if e["kind"] == "update"][-1]["ev"]
    assert change["changed"]["source_message_id"] == ["m-c1", mid]
    assert _seen("response-c1", "user_archived")["action"] == "proposed"
    assert row("response-c1")["status"] == "open"
    # the mail a row came with, and one his own process set, close it
    assert _seen("response-c2", "user_archived")["action"] == "closed"
    led["owner"]["is"] = True
    monkeypatch.delenv("EA_RUN_ID")
    _add_row(led, "response-c3", conv="conv-8", mid="m-c3")
    ledger.patch("response-c3", {"source_message_id": mid + "y"}, actor="code:ledger_sync",
                 verb="heal")
    assert _seen("response-c3", "user_archived")["action"] == "closed"


def test_a_source_message_set_before_ids_were_kept_whole_is_read_by_its_hash(led, monkeypatch):
    """An event written when the source message's id was kept as a hash
    still says who set it."""
    _add_row(led, "response-c1", conv="conv-5", mid="m-new")
    conn = sqlite3.connect(str(led["path"]))
    closure.ensure_schema(conn)
    sha = ledger._digest("m-new")[1]
    for owner, expect in ((False, True), (True, False)):
        conn.execute("DELETE FROM ledger_events")
        closure.record_event(conn, "response-c1", "update", actor="cli:chat", evidence={
            "text": {"source_message_id": {"len": [4, 5], "sha": ["00000000", sha]}},
            "via": {"run": "chat", "owner": owner}})
        assert ledger._thread_set_by_lane(conn, "response-c1") is expect
    conn.close()


def test_a_thread_a_model_matched_in_an_owner_process_is_not_the_rows_own(led, monkeypatch):
    """The nightly reconcile runs where the owner's processes run, and
    puts a thread on a row by a model's match (`lane:reconcile`). The
    owner's reply there proposes."""
    _add_row(led, "response-c1")
    led["owner"]["is"] = True
    ledger.patch("response-c1", {"conversation_id": "conv-1"}, actor="lane:reconcile",
                 verb="reconcile-thread", touch=False)
    assert _reply_seen("response-c1")["action"] == "proposed"
    assert row("response-c1")["status"] == "open"


def test_a_submission_or_an_invite_answer_on_a_lanes_thread_proposes(led, monkeypatch, capsys):
    """Bypass: a lane declared a row to close on a submission (or an
    event) and moved it onto a thread where a service's acknowledgement
    (or the owner's answer to an invite) was due."""
    for rid, how, signal in (("task-s1", "submission", "inbound_ack:submission-ack"),
                             ("task-e1", "event", "meeting_response_sent")):
        _add_row(led, rid, typ="task", conv="conv-5", mid="m-" + rid)
        _add_row(led, rid + "-own", typ="task", conv="conv-6", mid="m-own-" + rid,
                 meta={"closes_on": how})
        in_chat_turn(monkeypatch)
        rc, out = cli(monkeypatch, capsys, "update", "--id", rid, "--closes-on", how,
                      "--conversation-id", "conv-9")
        assert rc == 0, out
        assert _seen(rid, signal)["action"] == "proposed", rid
        assert row(rid)["status"] == "open"
        assert _seen(rid + "-own", signal)["action"] == "closed", rid


def test_a_promoted_signal_does_not_close_a_row_on_a_lanes_thread(led, monkeypatch, capsys):
    """A proposer's signal the hill climb promoted closes at once, but not
    through a thread a lane gave the row."""
    monkeypatch.setattr(closure, "hill_move", lambda *a, **k: closure.PROMOTED)
    in_chat_turn(monkeypatch)
    cli(monkeypatch, capsys, "update", "--id", "task-b1", "--conversation-id", "conv-9")
    conn = sqlite3.connect(str(ledger.DB_PATH))
    kw = {"signal": "reply_in_thread", "actor": "bot", "note": "he wrote in the thread"}
    assert closure.propose_or_promote(conn, "task-b1", **kw)["action"] == "proposed"
    assert closure.propose_or_promote(conn, "task-b2", **kw)["action"] == "closed"
    conn.commit()
    conn.close()
    assert row("task-b1")["status"] == "open" and row("task-b2")["status"] == "completed"


# ── the sweep of a thread's earlier rows ──────────────────────────────

def test_the_sweep_leaves_a_row_a_lane_moved_onto_the_thread(led, monkeypatch, capsys):
    """Bypass: a lane moved a row onto a thread, and the owner's reply
    closed the thread's own row, whose sweep closed the moved row with it.
    The moved row gets a proposal and stays open; the thread's own earlier
    row is swept as before."""
    _add_row(led, "response-c1", conv="conv-5", mid="m-c1")
    in_chat_turn(monkeypatch)
    rc, out = cli(monkeypatch, capsys, "update", "--id", "response-c1", "--conversation-id", "conv-1")
    assert rc == 0, out
    res = _reply_seen("response-a1")
    assert res["action"] == "closed" and sorted(res["ids"]) == ["response-a1", "response-a2"]
    got = row("response-c1")
    assert got["status"] == "open"
    assert got["close_proposal"]["signal"] == "detector_sibling"
    assert got["close_proposal"]["evidence"] == {"with": "response-a1"}


def test_a_row_a_lane_moved_onto_a_thread_sweeps_nothing_when_it_closes(led, monkeypatch, capsys):
    """The other direction: the owner says a row is done after a lane
    moved it onto another thread. His word closes that row; the thread's
    own rows get a proposal each."""
    in_chat_turn(monkeypatch)
    cli(monkeypatch, capsys, "update", "--id", "task-b1", "--conversation-id", "conv-1")
    led["owner"]["is"] = True
    monkeypatch.delenv("EA_RUN_ID")
    rc, out = cli(monkeypatch, capsys, "close", "--id", "task-b1", "--signal", "user_handled",
                  "--skip-archive")
    assert out["action"] == "closed" and row("task-b1")["status"] == "completed"
    for rid in ("response-a1", "response-a2"):
        assert row(rid)["status"] == "open" and row(rid)["close_proposal"]["evidence"] == {
            "with": "task-b1"}


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
