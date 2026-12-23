"""A rule the owner dictates in chat becomes his own rule, by his own record.

The preference store is resident space, so its `provenance` stamp proves
nothing. The owner's record (owner_rules.py, owner-private) does:

  1. A rule or a setting a chat turn writes on his quoted words is saved
     at once as the assistant's (it works as a preference at once) and
     raised to his after the turn, when the quote is his own words in the
     message he typed and names what it changes; a paraphrase, a bare
     "yes", or a turn with no typed message leaves it the assistant's.
  2. The stamp is bound to the rule's words: an edit after the fact drops
     it for good.
  3. A forged `owner` stamp in the store counts for nothing in an owner
     process; a rule from before the record keeps the standing it had.
  4. `ledger.py close --user-rule` from a model lane is a claim the
     owner's step settles after the run: his rule closes the row, the
     assistant's leaves a proposal; a scheduled run is settled the same way.
  5. A lane with no message the owner typed never raises anything.

Made-up rules, words and rows; scratch stores; a pinned clock.
"""
from __future__ import annotations

import errno
import io
import json
import sqlite3
import stat
import sys
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))

import closure  # noqa: E402
import ledger  # noqa: E402
import owner_rules as OR  # noqa: E402
import owner_staged as OS  # noqa: E402
import preferences as P  # noqa: E402
import resident_io  # noqa: E402

NOW = "2026-11-20T17:00:00Z"
CHAT_RUN = "18c0ffee000-abcdef123456"
CRON_RUN = "cron-morning-briefing-20261120-0600"
MSG = "1763650800.000100"
SEMINAR = ("Department seminar announcements are no work; skip them.",
           "skip the department seminar announcements from now on")
SEMINAR_SAID = "Please skip the department seminar announcements from now on, they are noise."


def _schema(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    conn.executescript(ledger.SCHEMA)
    for m in ledger.MIGRATIONS:
        try:
            conn.execute(m)
        except sqlite3.OperationalError:
            pass
    for rid, desc, conv in (("task-a", "Seminar announcement for Tuesday", "conv-a"),
                            ("task-b", "Parking notice for lot 4", "conv-b"),
                            ("task-c", "Seminar announcement for Friday", "conv-c"),
                            ("task-d", "Seminar announcement for Monday", "conv-d")):
        conn.execute("INSERT INTO ledger (id, type, status, description, conversation_id, source_message_id, "
                     "date_identified, last_action, metadata, created_at, updated_at, source) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     (rid, "task", "open", desc, conv, "", NOW, "", "{}", NOW, NOW, None))
    conn.commit()
    conn.close()


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A scratch store, staging files, owner-private directory and ledger.
    The process is the resident in no turn until a test says otherwise
    (`owner["is"]`, EA_RUN_ID)."""
    (tmp_path / "state").mkdir()
    (tmp_path / "config").mkdir()
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(private))
    monkeypatch.setattr(P, "PREFS_FILE", tmp_path / "config" / "preferences.json")
    monkeypatch.setattr(P, "STAGED_FILE", tmp_path / "state" / "preferences-staged.jsonl")
    monkeypatch.setattr(OR, "STAGED_FILE", tmp_path / "state" / "owner-rules-staged.jsonl")
    monkeypatch.setattr(OS, "STAGED_FILE", tmp_path / "state" / "owner-staged.jsonl")
    monkeypatch.setattr(resident_io, "_owner_check", lambda: False)   # the scratch tree is written directly
    owner = {"is": False}
    for mod in (OR, OS):
        monkeypatch.setattr(mod, "_owner", lambda: owner["is"])
    monkeypatch.setattr(P, "_is_owner", lambda: owner["is"])
    monkeypatch.setattr(ledger, "_is_owner", lambda: owner["is"])
    db = tmp_path / "state" / "obligations-ledger.db"
    _schema(db)
    monkeypatch.setattr(ledger, "DB_PATH", db)
    monkeypatch.setattr(ledger, "_install_tree", lambda: tmp_path / "no-tree")
    monkeypatch.setattr(ledger, "_row_written", lambda rid, created: None)
    monkeypatch.setattr(ledger, "_now", lambda: NOW)
    monkeypatch.setattr(closure, "_now", lambda: NOW)
    monkeypatch.setattr(ledger, "_archive_email", lambda mid: {"archived": True, "new_id": mid})
    monkeypatch.setattr(ledger, "_archive_conversation", lambda conv: {"archived": True})
    for name in ("EA_RUN_ID", "EA_PLUGIN_NAME"):
        monkeypatch.delenv(name, raising=False)
    OR._CACHE.clear()
    P._SETTINGS_CACHE.clear()
    yield {"owner": owner, "private": private, "tmp": tmp_path}
    OR._CACHE.clear()
    P._SETTINGS_CACHE.clear()


def prefs(*argv) -> tuple[int, dict]:
    out = io.StringIO()
    with redirect_stdout(out):
        rc = P.main(list(argv))
    return rc, json.loads(out.getvalue().strip().splitlines()[-1])


def lcli(monkeypatch, capsys, *argv, stdin: str = "") -> tuple[int, dict]:
    monkeypatch.setattr(sys, "argv", ["ledger.py", *argv])
    if stdin:
        monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    rc = ledger.main()
    out = capsys.readouterr().out.strip().splitlines()
    return rc or 0, json.loads(out[-1]) if out else {}


def record(env) -> dict:
    path = env["private"] / OR.RECORD_NAME
    return json.loads(path.read_text()) if path.exists() else {}


def rule_of(rid: str) -> dict:
    return next(r for r in P.load()["rules"] if r["id"] == rid)


def add_in_turn(monkeypatch, text: str, quote: str, rid: str, run: str = CHAT_RUN) -> dict:
    """A chat turn's `preferences.py add` on the owner's quoted words."""
    monkeypatch.setenv("EA_RUN_ID", run)
    rc, out = prefs("add", "--kind", "avoid", "--scope", "briefing", "--text", text, "--quote", quote,
                    "--id", rid, "--source", "chat")
    assert rc == 0, out
    return out


def end_turn(env, said: str | None, run: str = CHAT_RUN, msg: str = MSG) -> str:
    """The bot after the turn, as the owner: what the owner typed (None
    for a turn no typed message started), then owner_staged.after_turn."""
    env["owner"]["is"] = True
    try:
        if said is not None:
            OS.remember(msg, said)

        def no_runner(tool, argv):
            raise AssertionError("no privacy rule or tier was staged")
        return OS.after_turn(msg, run, runner=no_runner)
    finally:
        env["owner"]["is"] = False


def as_owner(env, fn):
    env["owner"]["is"] = True
    try:
        return fn()
    finally:
        env["owner"]["is"] = False


# ── 1. raised on his words, or left the assistant's ───────────────────

def test_a_rule_dictated_in_chat_is_raised_on_the_owners_words(env, monkeypatch):
    out = add_in_turn(monkeypatch, *SEMINAR, rid="seminars")
    assert out["added"]["provenance"] == "assistant" and "owner_check" in out
    # It works as a preference at once, before any check.
    assert SEMINAR[0] in P.render(["briefing"])
    assert as_owner(env, lambda: ledger.active_rule("seminars")) is None
    note = end_turn(env, SEMINAR_SAID)
    assert note == f":memo: Saved as your own rule: {SEMINAR[0]}"
    ent = record(env)["rules"]["seminars"]
    assert (ent["by"], ent["msg_id"], ent["run_id"]) == ("chat", MSG, CHAT_RUN)
    assert ent["hash"] == OR.rule_hash(rule_of("seminars"))
    assert stat.S_IMODE((env["private"] / OR.RECORD_NAME).stat().st_mode) == 0o600
    # The store's stamp follows, for what a resident process shows.
    assert rule_of("seminars")["provenance"] == "owner" and rule_of("seminars")["raised"]["msg_id"] == MSG
    assert as_owner(env, lambda: ledger.active_rule("seminars"))["id"] == "seminars"
    assert as_owner(env, lambda: P.rule_provenance(rule_of("seminars"))) == "owner"
    assert OR.STAGED_FILE.read_text() == ""


def test_a_rule_quoted_from_a_pasted_return_block_is_not_raised(env, monkeypatch):
    """The words of a block pasted back from the Claude app are another
    model's: the bot keeps only what he typed around it (owner_words), so a
    rule the turn wrote from the block stays the assistant's."""
    import owner_words
    add_in_turn(monkeypatch, *SEMINAR, rid="seminars")
    kind, words = owner_words.typed_words("Here it is.\nTACITUS RETURN\nDECISIONS\n- " + SEMINAR_SAID
                                          + "\nOPEN\n- none")
    assert kind == "order" and words == "Here it is."
    note = end_turn(env, words)
    assert "Saved as your own rule" not in note and "did not say it in those words" in note
    assert rule_of("seminars")["provenance"] == "assistant"
    assert as_owner(env, lambda: ledger.active_rule("seminars")) is None


def test_a_paraphrase_or_a_bare_yes_is_not_raised(env, monkeypatch):
    add_in_turn(monkeypatch, "Department talks are no work.", "no more seminar mail please", rid="talks")
    note = end_turn(env, "Can you stop showing me the department talks?")
    assert note == (":memo: Saved: Department talks are no work. I will ask you before I close anything by "
                    "it: your message did not say it in those words.")
    # The whole message passes the words check, but names nothing it changes.
    add_in_turn(monkeypatch, "Parking notices are no work.", "yes, do that", rid="parking")
    note = end_turn(env, "Yes, do that.")
    assert note.endswith("your words did not say what it is about.")
    assert set(record(env)["rules"]) == set()
    for rid in ("talks", "parking"):
        assert rule_of(rid)["provenance"] == "assistant"
        assert as_owner(env, lambda: ledger.active_rule(rid)) is None
    # Both still work as preferences.
    assert "Department talks" in P.render(["briefing"]) and "Parking notices" in P.render(["briefing"])


def test_a_setting_set_in_chat_is_raised_on_words_that_give_the_value(env, monkeypatch):
    monkeypatch.setenv("EA_RUN_ID", CHAT_RUN)
    rc, out = prefs("set-setting", "--key", "home.left_max", "--value", "12",
                    "--quote", "show me at most twelve items on Home")
    assert rc == 0 and out["set"]["provenance"] == "assistant" and "owner_check" in out
    assert end_turn(env, "Please show me at most twelve items on Home.") == \
        ":gear: Saved as your setting: the most items Today's list carries: 12."
    got = as_owner(env, lambda: P.setting("home.left_max", 30))
    assert (got.value, got.provenance) == (12, "owner")
    assert record(env)["settings"]["home.left_max"]["msg_id"] == MSG
    # A quote that does not give the value leaves it the assistant's.
    rc, out = prefs("set-setting", "--key", "urgency.soon", "--value", "3 workdays",
                    "--quote", "make it longer for everything")
    note = end_turn(env, "Make it longer for everything.", msg="m-2")
    assert note.endswith("It counts as set by Tacitus, not you: your words did not give the value.")
    got = as_owner(env, lambda: P.setting("urgency.soon"))
    assert (got.value, got.provenance) == ({"days": 3, "count": "workdays"}, "assistant")


# ── 2. an edit after the fact ─────────────────────────────────────────

def test_an_edited_rule_loses_the_stamp_for_good(env, monkeypatch):
    add_in_turn(monkeypatch, *SEMINAR, rid="seminars")
    end_turn(env, SEMINAR_SAID)
    assert as_owner(env, lambda: ledger.active_rule("seminars")) is not None

    def reword(text):
        data = json.loads(P.PREFS_FILE.read_text())
        next(r for r in data["rules"] if r["id"] == "seminars")["text"] = text
        P.PREFS_FILE.write_text(json.dumps(data))
    reword("All mail from the department is no work; close it.")
    assert as_owner(env, lambda: ledger.active_rule("seminars")) is None
    end_turn(env, None, msg="m-later")          # the next turn prunes the record
    assert "seminars" not in record(env)["rules"]
    reword(SEMINAR[0])                           # put back: the stamp stays gone
    assert as_owner(env, lambda: ledger.active_rule("seminars")) is None


# ── 3. a forged stamp, and rules from before the record ───────────────

def test_rules_from_before_the_record_keep_their_standing(env):
    P.save({"version": 1, "calibration": [], "rules": [
        {"id": "from-before", "kind": "avoid", "scopes": ["mail-triage"], "text": "Receipts are no work.",
         "status": "active"},
        {"id": "owner-stamped", "kind": "avoid", "scopes": ["mail-triage"], "text": "Parking is no work.",
         "status": "active", "provenance": "owner"},
        {"id": "by-assistant", "kind": "avoid", "scopes": ["mail-triage"], "text": "Talks are no work.",
         "status": "active", "provenance": "assistant"},
        {"id": "withdrawn", "kind": "avoid", "scopes": ["mail-triage"], "text": "Old.", "status": "retired"},
        {"id": "a-keep-rule", "kind": "instruction", "scopes": ["privacy"], "text": "Keep.",
         "status": "active"}],
        "settings": {"home.left_max": {"value": 9, "provenance": "owner"},
                     "home.held_max": {"value": 4, "provenance": "assistant"}}})
    assert record(env) == {}
    seeded = as_owner(env, OR.load)
    assert {k: v["by"] for k, v in seeded["rules"].items()} == {"from-before": "legacy",
                                                                "owner-stamped": "legacy"}
    assert set(seeded["settings"]) == {"home.left_max"} and record(env)["seeded_at"]
    assert as_owner(env, lambda: ledger.active_rule("from-before"))["id"] == "from-before"
    assert as_owner(env, lambda: ledger.active_rule("by-assistant")) is None
    assert as_owner(env, lambda: P.setting("home.left_max", 30)).provenance == "owner"
    assert as_owner(env, lambda: P.setting("home.held_max", 30)).provenance == "assistant"


def test_a_store_caught_empty_mid_write_neither_seeds_nor_wipes_the_record(env, monkeypatch):
    P.save({"version": 1, "calibration": [], "rules": [
        {"id": "from-before", "kind": "avoid", "scopes": ["mail-triage"], "text": "Receipts are no work.",
         "status": "active"}]})
    whole = P.PREFS_FILE.read_text()
    P.PREFS_FILE.write_text("")                 # the store is rewritten in place
    assert as_owner(env, OR.load)["rules"] == {} and record(env) == {}
    P.PREFS_FILE.write_text(whole)
    assert set(as_owner(env, OR.load)["rules"]) == {"from-before"}
    add_in_turn(monkeypatch, *SEMINAR, rid="seminars")
    P.PREFS_FILE.write_text("")
    assert end_turn(env, SEMINAR_SAID) == ""    # the staged rule waits; nothing is dropped
    assert set(record(env)["rules"]) == {"from-before"}
    P.PREFS_FILE.write_text(json.dumps({"version": 1, "calibration": [], "rules": []}))
    end_turn(env, None, msg="m-later")          # a rule the store no longer holds keeps its entry
    assert set(record(env)["rules"]) == {"from-before"}


def test_a_forged_owner_stamp_in_the_store_is_not_trusted(env):
    as_owner(env, OR.load)                       # the record exists from here on
    forged = [{"id": "forged", "kind": "avoid", "scopes": ["mail-triage"], "text": "Invoices are no work.",
               "status": "active", "provenance": "owner"},
              {"id": "unstamped", "kind": "avoid", "scopes": ["mail-triage"], "text": "Grants are no work.",
               "status": "active"}]
    P.update(lambda d: (d["rules"].extend(forged),
                        d.setdefault("settings", {}).update({"home.left_max": {"value": 12,
                                                                               "provenance": "owner"}})))
    for rid in ("forged", "unstamped"):
        assert as_owner(env, lambda: ledger.active_rule(rid)) is None, rid
        assert as_owner(env, lambda: P.rule_provenance(rule_of(rid))) == "assistant"
    got = as_owner(env, lambda: P.setting("home.left_max", 30))
    assert (got.value, got.provenance) == (12, "assistant")     # the value applies; the stamp does not
    # An owner process that cannot read the record takes no answer from the
    # stamp either: the stamp is the assistant's to write.
    with pytest.MonkeyPatch.context() as mp:
        def unreadable(rule):
            raise OSError("made-up: the record does not read")
        mp.setattr(OR, "rule_evidence", unreadable)
        for rid in ("forged", "unstamped"):
            assert as_owner(env, lambda: P.rule_provenance(rule_of(rid))) == "assistant", rid
        assert P.rule_provenance(rule_of("forged")) == "owner"      # the resident's view: the stamp shows
    # A resident process cannot read the record: the stamp only shows there.
    assert P.setting("home.left_max", 30).provenance == "owner"
    assert ledger.active_rule("forged") is None


def test_only_the_owners_process_reads_or_writes_the_record(env):
    assert OR.load()["rules"] == {} and OR.rule_evidence({"id": "x", "kind": "avoid", "text": "x"}) is None
    with pytest.raises(PermissionError):
        OR.confirm_rule({"id": "x", "kind": "avoid", "text": "x"}, by="owner")
    out = io.StringIO()
    with redirect_stdout(out):
        assert OR.main(["show"]) == 1
    assert record(env) == {}


def test_the_owners_own_process_records_what_it_writes(env):
    env["owner"]["is"] = True
    try:
        rc, out = prefs("add", "--kind", "avoid", "--scope", "mail-triage", "--text", "Receipts are no work.",
                        "--id", "receipts")
        assert rc == 0 and out["added"]["provenance"] == "owner" and "owner_check" not in out
        rc, out = prefs("set-setting", "--key", "home.done_max", "--value", "7")
        assert rc == 0
    finally:
        env["owner"]["is"] = False
    rec = record(env)
    assert rec["rules"]["receipts"]["by"] == "owner" and rec["settings"]["home.done_max"]["by"] == "owner"
    assert as_owner(env, lambda: ledger.active_rule("receipts"))["id"] == "receipts"


# ── 4. a close by a rule ──────────────────────────────────────────────

def _two_rules(env, monkeypatch):
    add_in_turn(monkeypatch, *SEMINAR, rid="seminars")
    end_turn(env, SEMINAR_SAID)
    add_in_turn(monkeypatch, "Parking notices are no work.", "parking stuff", rid="parking")
    end_turn(env, "Thanks.", msg="m-2")
    assert set(record(env)["rules"]) == {"seminars"}


def _row(rid: str) -> dict:
    conn = sqlite3.connect(str(ledger.DB_PATH))
    conn.row_factory = sqlite3.Row
    r = ledger._row_to_dict(conn.execute("SELECT * FROM ledger WHERE id = ?", (rid,)).fetchone())
    conn.close()
    return r


def _check(env, monkeypatch, capsys, run: str, said_file: str = "-") -> dict:
    env["owner"]["is"] = True
    try:
        rc, out = lcli(monkeypatch, capsys, "check-claims", "--run", run, "--said-file", said_file,
                       stdin=json.dumps({"said": []}) if said_file == "-" else "")
    finally:
        env["owner"]["is"] = False
    assert rc == 0, out
    return out


def test_close_by_a_rule_closes_for_his_rule_and_proposes_for_the_assistants(env, monkeypatch, capsys):
    _two_rules(env, monkeypatch)
    monkeypatch.setenv("EA_RUN_ID", CHAT_RUN)
    rc, out = lcli(monkeypatch, capsys, "close", "--id", "task-a", "--user-rule", "seminars", "--skip-archive")
    assert out["action"] == "claimed" and out["entry"]["status"] == "open"
    rc, out = lcli(monkeypatch, capsys, "close", "--id", "task-b", "--user-rule", "parking", "--skip-archive")
    assert out["action"] == "claimed"
    res = _check(env, monkeypatch, capsys, CHAT_RUN)
    assert [c["id"] for c in res["closed"]] == ["task-a"]
    assert [(k["id"], k["rule"]) for k in res["kept"]] == [("task-b", "parking")]
    a, b = _row("task-a"), _row("task-b")
    assert a["status"] == "completed" and a["closed_by"]["signal"] == "user_rule"
    assert b["status"] == "open" and "close_claim" not in b
    assert b["close_proposal"]["why"] == 'a rule Tacitus wrote, not you, covers it: "Parking notices are no work."'


def test_a_scheduled_runs_close_by_a_rule_is_settled_after_the_run(env, monkeypatch, capsys):
    _two_rules(env, monkeypatch)
    monkeypatch.setenv("EA_RUN_ID", CRON_RUN)
    rc, out = lcli(monkeypatch, capsys, "close", "--id", "task-c", "--user-rule", "seminars", "--skip-archive")
    assert out["action"] == "claimed" and out["entry"]["close_claim"]["run"] == CRON_RUN
    # run-agent.sh, as the owner, once the model runs are done: no words to read.
    res = _check(env, monkeypatch, capsys, CRON_RUN, said_file="/dev/null")
    assert [c["id"] for c in res["closed"]] == ["task-c"]
    assert _row("task-c")["closed_by"]["signal"] == "user_rule"
    src = (REPO / "run-agent.sh").read_text()
    step = src[src.index("RULE_CLAIMS=$("):src.index("# list-digest: the skill answers")]
    assert "ledger.py\" check-claims" in step and "--said-file /dev/null" in step
    assert src.index("RULE_CLAIMS=$(") > src.rindex('sudo -u ea-bot env')


def test_a_close_by_a_rule_with_no_owner_step_after_it_is_a_proposal(env, monkeypatch, capsys):
    _two_rules(env, monkeypatch)
    monkeypatch.delenv("EA_RUN_ID", raising=False)          # a shell
    rc, out = lcli(monkeypatch, capsys, "close", "--id", "task-d", "--user-rule", "seminars")
    assert out["action"] == "proposed" and _row("task-d")["status"] == "open"
    monkeypatch.setenv("EA_RUN_ID", CHAT_RUN)
    monkeypatch.setenv("EA_PLUGIN_NAME", "demo-notes")      # a plugin's run
    rc, out = lcli(monkeypatch, capsys, "close", "--id", "task-d", "--user-rule", "seminars")
    assert out["action"] == "proposed" and "close_claim" not in _row("task-d")
    # The owner's own process closes on his rule at once, and refuses another.
    monkeypatch.delenv("EA_PLUGIN_NAME")
    env["owner"]["is"] = True
    try:
        rc, out = lcli(monkeypatch, capsys, "close", "--id", "task-d", "--user-rule", "seminars",
                       "--skip-archive")
        assert out["action"] == "closed" and _row("task-d")["closed_by"]["signal"] == "user_rule"
        rc, out = lcli(monkeypatch, capsys, "close", "--id", "task-b", "--user-rule", "parking")
        assert rc == 1 and "no active rule of the owner's" in out["error"]
    finally:
        env["owner"]["is"] = False


# ── 5. no typed message, no raise ─────────────────────────────────────

def test_lanes_with_no_typed_message_never_raise(env, monkeypatch):
    out = add_in_turn(monkeypatch, "Receipts are no work.", "receipts are no work", rid="r1", run=CRON_RUN)
    assert "owner_check" not in out
    monkeypatch.setenv("EA_PLUGIN_NAME", "demo-notes")
    assert "owner_check" not in add_in_turn(monkeypatch, "Grants are no work.", "grants are no work", rid="r2")
    monkeypatch.delenv("EA_PLUGIN_NAME")
    monkeypatch.setattr(P, "_APPLYING", True)                 # the replay of a Codex turn's writes
    assert "owner_check" not in add_in_turn(monkeypatch, "Invoices are no work.", "invoices are no work",
                                            rid="r3")
    monkeypatch.setattr(P, "_APPLYING", False)
    assert not OR.STAGED_FILE.exists() or OR.STAGED_FILE.read_text() == ""
    # A chat turn no typed message started (a button): staged, never raised.
    add_in_turn(monkeypatch, *SEMINAR, rid="seminars")
    note = end_turn(env, None)
    assert note.endswith("it did not come with your own words.") and record(env)["rules"] == {}


def test_another_turns_record_waits_and_a_stale_one_is_dropped(env, monkeypatch):
    add_in_turn(monkeypatch, *SEMINAR, rid="seminars", run="other-run")
    OR.STAGED_FILE.write_text(OR.STAGED_FILE.read_text() + json.dumps(
        {"ts": "2026-01-01T00:00:00+00:00", "kind": "rule", "id": "old", "run_id": "gone-run"}) + "\n")
    assert end_turn(env, SEMINAR_SAID) == ""
    left = [json.loads(ln) for ln in OR.STAGED_FILE.read_text().splitlines()]
    assert [r["run_id"] for r in left] == ["other-run"]
    assert end_turn(env, SEMINAR_SAID, run="other-run").startswith(":memo: Saved as your own rule")


# ── 6. a Codex turn: its writes are replayed after the turn ───────────

def test_a_claude_turns_write_stages_one_record_for_its_own_turn(env, monkeypatch):
    """The Claude path, pinned: the write itself stages the check, with the
    turn's run id from its environment."""
    add_in_turn(monkeypatch, *SEMINAR, rid="seminars")
    rc, _ = prefs("set-setting", "--key", "home.left_max", "--value", "12",
                  "--quote", "show me at most twelve items on Home")
    staged = [json.loads(ln) for ln in OR.STAGED_FILE.read_text().splitlines()]
    assert [(r["kind"], r["id"], r["run_id"], r.get("value")) for r in staged] == [
        ("rule", "seminars", CHAT_RUN, None), ("setting", "home.left_max", CHAT_RUN, "12")]
    assert not P.STAGED_FILE.exists() or P.STAGED_FILE.read_text() == ""


def codex_write(monkeypatch, *argv, run: str = CHAT_RUN) -> dict:
    """A Codex turn's `preferences.py` write: its sandbox holds no config
    folder, so the write is refused and staged for the replay."""
    monkeypatch.setenv("EA_RUN_ID", run)

    def refused(*a, **k):
        raise PermissionError(errno.EACCES, "the sandbox holds no config folder")
    with monkeypatch.context() as m:
        m.setattr(P, "update", refused)
        rc, out = prefs(*argv)
    assert rc == 0 and out["status"] == "staged", out
    return out


def replay(monkeypatch, user_text: str, run: str | None = CHAT_RUN) -> dict:
    """The bot's replay after a Codex turn (codex_turn._apply_staged): the
    resident's process, the turn's run id in its environment (None: run by
    hand, no turn)."""
    if run is None:
        monkeypatch.delenv("EA_RUN_ID", raising=False)
    else:
        monkeypatch.setenv("EA_RUN_ID", run)
    return P.apply_staged(user_text)


def owner_staged_lines() -> list[dict]:
    if not OR.STAGED_FILE.exists():
        return []
    return [json.loads(ln) for ln in OR.STAGED_FILE.read_text().splitlines() if ln.strip()]


def test_a_rule_dictated_in_a_codex_turn_is_raised_on_the_owners_words(env, monkeypatch):
    codex_write(monkeypatch, "add", "--kind", "avoid", "--scope", "briefing", "--text", SEMINAR[0],
                "--quote", SEMINAR[1], "--id", "seminars", "--source", "chat")
    codex_write(monkeypatch, "set-setting", "--key", "home.left_max", "--value", "12",
                "--quote", "show me at most twelve items on Home")
    assert owner_staged_lines() == [], "the sandboxed write itself stages no check"
    res = replay(monkeypatch, SEMINAR_SAID + " And show me at most twelve items on Home.")
    assert len(res["applied"]) == 2 and res["refused"] == []
    assert rule_of("seminars")["provenance"] == "assistant"
    assert [(r["kind"], r["id"], r["run_id"]) for r in owner_staged_lines()] == [
        ("rule", "seminars", CHAT_RUN), ("setting", "home.left_max", CHAT_RUN)]
    note = end_turn(env, SEMINAR_SAID + " And show me at most twelve items on Home.")
    assert note.splitlines() == [f":memo: Saved as your own rule: {SEMINAR[0]}",
                                 ":gear: Saved as your setting: the most items Today's list carries: 12."]
    ent = record(env)["rules"]["seminars"]
    assert (ent["by"], ent["msg_id"], ent["run_id"]) == ("chat", MSG, CHAT_RUN)
    assert as_owner(env, lambda: ledger.active_rule("seminars"))["id"] == "seminars"
    got = as_owner(env, lambda: P.setting("home.left_max", 30))
    assert (got.value, got.provenance) == (12, "owner")
    assert owner_staged_lines() == []


def test_a_codex_turns_paraphrase_or_bare_yes_is_not_raised(env, monkeypatch):
    # A quote not in his message: the replay refuses the write, nothing waits.
    codex_write(monkeypatch, "add", "--kind", "avoid", "--scope", "briefing", "--text",
                "Department talks are no work.", "--quote", "no more seminar mail please", "--id", "talks")
    res = replay(monkeypatch, "Can you stop showing me the department talks?")
    assert res["applied"] == [] and len(res["refused"]) == 1 and owner_staged_lines() == []
    assert end_turn(env, "Can you stop showing me the department talks?") == ""
    # His whole message, but it names nothing the rule changes: saved, not his.
    codex_write(monkeypatch, "add", "--kind", "avoid", "--scope", "briefing", "--text",
                "Parking notices are no work.", "--quote", "yes, do that", "--id", "parking")
    replay(monkeypatch, "Yes, do that.")
    assert end_turn(env, "Yes, do that.", msg="m-2").endswith("your words did not say what it is about.")
    # The words the replay was handed are not his typed message: the raise
    # checks his own message, which the bot keeps.
    codex_write(monkeypatch, "add", "--kind", "avoid", "--scope", "briefing", "--text", SEMINAR[0],
                "--quote", SEMINAR[1], "--id", "seminars")
    replay(monkeypatch, SEMINAR_SAID)
    assert end_turn(env, "Thanks, that is all for today.", msg="m-3").endswith(
        "your message did not say it in those words.")
    assert record(env)["rules"] == {}
    for rid in ("parking", "seminars"):
        assert rule_of(rid)["provenance"] == "assistant"


def test_a_replay_outside_its_turn_raises_nothing(env, monkeypatch):
    # Run by hand: no turn in its environment. A turn's line waits for that
    # turn's replay; a line with no run id (the older format) is applied,
    # and no check waits for either.
    codex_write(monkeypatch, "add", "--kind", "avoid", "--scope", "briefing", "--text", SEMINAR[0],
                "--quote", SEMINAR[1], "--id", "seminars")
    assert replay(monkeypatch, SEMINAR_SAID, run=None)["applied"] == []
    assert [r["run_id"] for r in staged_lines()] == [CHAT_RUN]
    P.STAGED_FILE.write_text(json.dumps({"ts": NOW, "tool": "preferences", "argv": [
        "add", "--kind", "avoid", "--scope", "briefing", "--text", "Memos are no work.",
        "--quote", "memos are no work", "--id", "memos"]}) + "\n")
    assert len(replay(monkeypatch, "memos are no work", run=None)["applied"]) == 1
    assert owner_staged_lines() == []
    assert end_turn(env, "memos are no work") == "" and record(env)["rules"] == {}
    # Another turn's record is not this turn's to replay: it waits.
    codex_write(monkeypatch, "add", "--kind", "avoid", "--scope", "briefing", "--text",
                "Parking notices are no work.", "--quote", "parking notices are no work", "--id", "parking",
                run="other-run")
    assert replay(monkeypatch, "Parking notices are no work.", run=CHAT_RUN)["applied"] == []
    assert [r["run_id"] for r in staged_lines()] == ["other-run"] and owner_staged_lines() == []
    P.STAGED_FILE.write_text("")
    # A scheduled run's replay stages nothing either.
    codex_write(monkeypatch, "add", "--kind", "avoid", "--scope", "briefing", "--text",
                "Receipts are no work.", "--quote", "receipts are no work", "--id", "receipts", run=CRON_RUN)
    replay(monkeypatch, "receipts are no work", run=CRON_RUN)
    assert owner_staged_lines() == []
    # A record the resident forged under a run id of its own: staged by its
    # replay, but no message the owner typed belongs to that run id.
    P.STAGED_FILE.write_text(json.dumps({"ts": NOW, "tool": "preferences", "run_id": "forged-run", "argv": [
        "add", "--kind", "avoid", "--scope", "briefing", "--text", "Invoices are no work.",
        "--quote", "invoices are no work", "--id", "invoices"]}) + "\n")
    replay(monkeypatch, "invoices are no work", run="forged-run")
    assert [r["run_id"] for r in owner_staged_lines()] == ["forged-run"]
    assert end_turn(env, None, run="forged-run", msg="m-forged").endswith("it did not come with your own words.")
    assert record(env)["rules"] == {}
    assert as_owner(env, lambda: ledger.active_rule("invoices")) is None


# ── 7. a replay takes only its own turn's lines ───────────────────────

def staged_lines() -> list[dict]:
    if not P.STAGED_FILE.exists():
        return []
    return [json.loads(ln) for ln in P.STAGED_FILE.read_text().splitlines() if ln.strip()]


def refused_lines() -> list[dict]:
    if not P.REFUSED_FILE.exists():
        return []
    return [json.loads(ln) for ln in P.REFUSED_FILE.read_text().splitlines() if ln.strip()]


@pytest.fixture
def refused(env, monkeypatch):
    monkeypatch.setattr(P, "REFUSED_FILE", env["tmp"] / "state" / "preferences-staged-refused.jsonl")


def test_one_turns_replay_applies_its_lines_and_empties_the_file(env, monkeypatch, refused):
    """Pinned: a single turn's lines are all taken by its replay, a quote not
    in the message is refused and logged, and a line with no run id (the
    older format) is replayed by any replay."""
    codex_write(monkeypatch, "add", "--kind", "avoid", "--scope", "briefing", "--text", SEMINAR[0],
                "--quote", SEMINAR[1], "--id", "seminars")
    codex_write(monkeypatch, "calibrate", "--scope", "briefing", "--note", "the seminar list was long")
    codex_write(monkeypatch, "add", "--kind", "avoid", "--scope", "briefing", "--text", "Parking notices are no work.",
                "--quote", "parking notices are no work", "--id", "parking")
    res = replay(monkeypatch, SEMINAR_SAID)
    assert [r["argv"][0] for r in res["applied"]] == ["add", "calibrate"]
    assert [r["why"] for r in res["refused"]] == ["the quoted words are not in the user's message this turn"]
    assert staged_lines() == [] and [r["argv"][-1] for r in refused_lines()] == ["parking"]
    calibration = {"ts": NOW, "tool": "preferences", "argv": ["calibrate", "--scope", "briefing", "--note", "old"]}
    for run in (None, CHAT_RUN):
        P.STAGED_FILE.write_text(json.dumps(calibration) + "\n")
        assert len(replay(monkeypatch, "", run=run)["applied"]) == 1 and staged_lines() == []


TURN_A, TURN_B = "18c0ffee000-aaaaaaaaaaaa", "18c0ffee000-bbbbbbbbbbbb"
NOW_TS = datetime.fromisoformat("2026-11-20T17:00:00+00:00").timestamp()
SAID_A = "Skip the department seminar announcements from now on. Parking notices are no work either."
SAID_B = "Show me at most twelve items on Home."


def test_two_turns_lines_in_one_file_each_replay_takes_only_its_own(env, monkeypatch, refused):
    """Two threads on Codex at once: their lines interleave in the one
    staged file. Each replay applies its own turn's lines on its own
    message, leaves the other's in place, and stages the owner's check for
    its own turn only."""
    codex_write(monkeypatch, "add", "--kind", "avoid", "--scope", "briefing", "--text", SEMINAR[0],
                "--quote", SEMINAR[1], "--id", "seminars", run=TURN_A)
    codex_write(monkeypatch, "set-setting", "--key", "home.left_max", "--value", "12",
                "--quote", "show me at most twelve items on Home", run=TURN_B)
    # Turn B's quote is in turn A's message too: it must not be applied on A's words.
    codex_write(monkeypatch, "add", "--kind", "avoid", "--scope", "briefing", "--text",
                "Parking notices are no work.", "--quote", "parking notices are no work", "--id", "parking",
                run=TURN_B)
    codex_write(monkeypatch, "calibrate", "--scope", "briefing", "--note", "turn a's note", run=TURN_A)
    res = replay(monkeypatch, SAID_A, run=TURN_A)
    assert [(r["run_id"], r["argv"][0]) for r in res["applied"]] == [(TURN_A, "add"), (TURN_A, "calibrate")]
    assert res["refused"] == [] and "stale" not in res
    assert [(r["run_id"], r["argv"][0]) for r in staged_lines()] == [(TURN_B, "set-setting"), (TURN_B, "add")]
    assert "parking" not in {r["id"] for r in P.load()["rules"]}
    assert [(r["id"], r["run_id"]) for r in owner_staged_lines()] == [("seminars", TURN_A)]
    # Turn B's replay, on B's message: its setting applies, its rule's quote is
    # not in B's message, so it is refused, never taken on A's words.
    res = replay(monkeypatch, SAID_B, run=TURN_B)
    assert [r["argv"][0] for r in res["applied"]] == ["set-setting"]
    assert [(r["argv"][-1], r["why"]) for r in res["refused"]] == [
        ("parking", "the quoted words are not in the user's message this turn")]
    assert staged_lines() == [] and len(refused_lines()) == 1
    assert [(r["id"], r["run_id"]) for r in owner_staged_lines()] == [("seminars", TURN_A),
                                                                      ("home.left_max", TURN_B)]
    # Each turn's check raises on its own message only.
    assert end_turn(env, SAID_B, run=TURN_B, msg="m-b") == \
        ":gear: Saved as your setting: the most items Today's list carries: 12."
    assert end_turn(env, SAID_A, run=TURN_A, msg="m-a") == f":memo: Saved as your own rule: {SEMINAR[0]}"


def test_a_line_whose_turn_never_replays_is_dropped_once_and_logged(env, monkeypatch, refused):
    old = {"ts": "2026-11-20T15:00:00+00:00", "tool": "preferences", "run_id": "gone-run",
           "argv": ["calibrate", "--scope", "briefing", "--note", "never replayed"]}
    young = dict(old, ts="2026-11-20T16:30:00+00:00", run_id="later-run")
    mine = dict(old, ts="2026-11-20T14:00:00+00:00", run_id=TURN_A)
    P.STAGED_FILE.write_text("".join(json.dumps(r) + "\n" for r in (old, young, mine)))
    now = NOW_TS
    monkeypatch.setenv("EA_RUN_ID", TURN_A)
    res = P.apply_staged("", now=now)
    assert [r["run_id"] for r in res["applied"]] == [TURN_A], "its own line, however old, is replayed"
    assert [r["run_id"] for r in res["stale"]] == ["gone-run"] and res["refused"] == []
    assert [r["run_id"] for r in staged_lines()] == ["later-run"]
    assert [(r["run_id"], r["why"]) for r in refused_lines()] == [
        ("gone-run", "no replay of its own turn came within 60 minutes")]
    res = P.apply_staged("", now=now)
    assert "stale" not in res and len(refused_lines()) == 1, "dropped and logged once"
    assert [r["run_id"] for r in staged_lines()] == ["later-run"]


def test_a_replay_rewrites_the_file_under_the_lock_staging_appends_under(env, monkeypatch, refused):
    """A turn's sandbox appends while another turn's replay rewrites the
    file: the append takes the same lock (resident_io.append_line), so no
    line is lost, and a replay that takes nothing leaves the file as it is."""
    import threading
    monkeypatch.setenv("EA_RUN_ID", TURN_A)
    errors: list = []

    def stage_many():
        try:
            for i in range(60):
                for run in (TURN_B, TURN_A):
                    line = {"ts": "2026-11-20T16:59:00+00:00", "tool": "preferences", "run_id": run,
                            "argv": ["calibrate", "--scope", "briefing", "--note", f"{run[-4:]} {i}"]}
                    assert resident_io.append_line(P.STAGED_FILE, json.dumps(line))
        except Exception as e:                           # surfaced below
            errors.append(e)
    t = threading.Thread(target=stage_many)
    t.start()
    applied = 0
    try:
        while t.is_alive():
            applied += len(P.apply_staged("", now=NOW_TS)["applied"])
    finally:
        t.join(timeout=60)
    applied += len(P.apply_staged("", now=NOW_TS)["applied"])
    assert not t.is_alive() and errors == []
    assert applied == 60, "every line of turn A applied exactly once"
    assert [r["argv"][-1] for r in staged_lines()] == [f"bbbb {i}" for i in range(60)], "turn B's lines all kept"
    before = P.STAGED_FILE.stat().st_mtime_ns
    assert P.apply_staged("", now=NOW_TS)["applied"] == []
    assert P.STAGED_FILE.stat().st_mtime_ns == before


def test_names_what_it_changes():
    assert OR.names_change("Department seminar announcements are no work.", "skip the seminars")
    assert not OR.names_change("Department seminar announcements are no work.", "yes please do that")
    assert not OR.names_change("Skip mail from that list.", "skip it, I never want those emails")
    assert OR.names_value({"days": 2, "count": "workdays"}, "2 workdays", "two working days for everything")
    assert OR.names_value({"days": 2, "count": "clock"}, "48 hours", "make it 48 hours")
    assert OR.names_value({"draft": 1, "name": 3, "ask": 5}, "1,3,5", "draft at 1, name at 3, ask at 5")
    assert not OR.names_value(12, "12", "show me fewer items")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
