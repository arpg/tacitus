"""item_context: the owner's word on an item (owner_word), the one keep
decision (view), the parts read from what exists (for_item), the copies
audit (audit-copies), the shadow in the local briefing run, and the
ledger's read function (ledger.records) that briefing_review.read_ledger
now calls. One made-up world (tests/context_world.py), a pinned clock."""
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
import web_thread_state  # noqa: E402,F401


@pytest.fixture
def world(tmp_path, monkeypatch):
    path = W.build(tmp_path / "obligations-ledger.db")
    monkeypatch.setattr(ledger, "_is_owner", lambda: False)
    monkeypatch.setattr(ledger, "DB_PATH", path)
    return path


# ── the ledger's read function: pinned on the old code, then moved ─────

RECORDS_PIN = {
    "rows": ["response-budget1", "task-room2"],
    "by_conv": {"conv-budget": ["response-budget1", "task-budget2"],
                "conv-panel": ["response-panel1", "sched-panel2", "thread-panel3", "response-panel4"]},
    "events": {"response-budget1": [("close", "user_stated"), ("reopen", "user_stated")],
               "response-panel1": [("close", "user_stated")]},
    "naming": {},
}


def _shape(got: dict) -> dict:
    return {"rows": sorted(got["rows"]),
            "by_conv": {c: [r["id"] for r in rs] for c, rs in sorted(got["by_conv"].items())},
            "events": {k: [(e["kind"], e["signal"]) for e in v] for k, v in sorted(got["events"].items())},
            "naming": {k: [e["kind"] for e in v] for k, v in got["naming"].items()}}


def test_read_ledger_reads_rows_threads_history_and_naming_as_pinned(world):
    import briefing_review
    conn = sqlite3.connect(str(world))
    try:
        got = briefing_review.read_ledger(["response-budget1", "task-room2"],
                                          ["conv-budget", "conv-panel"], conn=conn)
    finally:
        conn.close()
    assert _shape(got) == RECORDS_PIN
    # A row's metadata stays the stored text; its fields are the table's.
    assert isinstance(got["rows"]["task-room2"]["metadata"], str)
    assert got["rows"]["response-budget1"]["status"] == "open"


def test_read_ledger_as_of_leaves_out_later_events_rows_and_closes(world):
    import briefing_review
    got = briefing_review.read_ledger(["response-budget1"], ["conv-panel"], as_of="2026-03-05T00:00:00Z")
    assert [e["kind"] for e in got["events"]["response-budget1"]] == ["close"]
    # The panel's later rows were not there yet; its reply row closed after.
    assert [r["id"] for r in got["by_conv"]["conv-panel"]] == ["response-panel1"]
    assert got["by_conv"]["conv-panel"][0]["status"] == "completed"
    led = briefing_review.read_ledger(["response-panel1"], [], as_of="2026-03-03T00:00:00Z")
    assert led["rows"]["response-panel1"]["status"] == "open"


def test_read_ledger_names_the_rows_whose_events_name_an_item(world):
    import briefing_review
    conn = sqlite3.connect(str(world))
    conn.execute("INSERT INTO ledger_events (ts, entry_id, kind, signal, actor, evidence, note) "
                 "VALUES ('2026-03-09T09:00:00Z', 'task-room2', 'fold', 'duplicate_of', 'cli:cli', "
                 "'{\"duplicate_of\": \"response-room1\"}', 'folded into response-room1')")
    conn.commit()
    got = briefing_review.read_ledger(["response-room1"], [], conn=conn)
    conn.close()
    assert [e["entry_id"] for e in got["naming"]["response-room1"]] == ["task-room2"]


# ── the owner's word ─────────────────────────────────────────────────

import item_context as ic  # noqa: E402
import item_registry as R  # noqa: E402

KEYS = ["conv:conv-panel", "conv:conv-room", "conv:conv-budget", "conv:conv-tour", "conv:conv-renew",
        "conv:conv-kept", "case:case-k", "conv:conv-facts"]


def _snap(path: Path) -> R.Snap:
    return R.Snap(today=W.TODAY, rows={r["id"]: r for r in W.open_rows(path)}, cases=[W.CASE])


def _word(path: Path, keys=KEYS, **kw) -> dict:
    conn = sqlite3.connect(str(path))
    try:
        return ic.owner_word(keys, snap=kw.pop("snap", None) or _snap(path), conn=conn, **kw)
    finally:
        conn.close()


def _brief(d: dict) -> tuple:
    return (d["row"], d["at"], d["signal"], d["provenance"], d["no_reply"], d["said"], d["text"])


def test_owner_word_reads_his_word_on_every_row_and_thread_the_key_covers(world):
    got = {k: [_brief(d) for d in v] for k, v in _word(world).items()}
    quote = "Not joining the panel. No response please."
    assert got["conv:conv-panel"] == [("response-panel1", "2026-03-04", "user_stated", "owner", True,
                                       quote, quote)]
    # The case's key covers its thread, closed rows included.
    assert got["case:case-k"][0][:4] == ("response-k0", "2026-03-02", "user_stated", "owner")
    assert got["conv:conv-facts"] == []
    one = _word(world)["conv:conv-panel"][0]
    assert one["source"] == "ledger" and one["follow_up"] is None and one["conversation_id"] == "conv-panel"


def test_only_text_he_wrote_is_his_said(world):
    got = _word(world)
    room, tour = got["conv:conv-room"][0], got["conv:conv-tour"][0]
    # His No reply needed click: no words of his, code's words, still no reply.
    assert (room["said"], room["provenance"], room["no_reply"]) == ("", "code", True)
    assert room["text"] == W.REPLY_CARD_NOTE
    # A close with no words and no note: the assistant's last action, never his.
    assert (tour["said"], tour["provenance"], tour["text"]) == ("", "assistant",
                                                               "Sent the tour times to the group")


def _db(path: Path):
    conn = sqlite3.connect(str(path))
    return conn


def _close(conn, ts, rid, signal, evidence=None, note="", actor="cli:cli", kind="close"):
    conn.execute("INSERT INTO ledger_events (ts, entry_id, kind, signal, actor, evidence, note) "
                 "VALUES (?,?,?,?,?,?,?)", (ts, rid, kind, signal, actor,
                                            json.dumps(evidence) if evidence else "", note))
    conn.commit()


@pytest.mark.parametrize("signal,evidence,note,word", [
    ("user_stated", {"quote": "Decline it."}, "", ("Decline it.", "owner", True)),
    ("user_rule", {"rule": "r-1", "quote": "Never answer vendor mail."}, "",
     ("Never answer vendor mail.", "owner", True)),
    ("user_handled", None, "handled, per the owner's click", ("", "code", False)),
    ("user_dashboard", None, "done from the dashboard", ("", "code", False)),
    ("user_stated", {"quote": "marked done in the web chat"}, "", ("", "code", False)),
    ("user_stated", {"quote": "closed from the dashboard"}, "", ("", "code", False)),
    ("user_rule", {"rule": "the rule a lane named"}, "", ("", "assistant", False)),
    ("user_confirmed", {"quote": "Close it."}, "", None),
    ("llm:chat", {"quote": "Close it."}, "", None),
    ("user_replied_outlook", None, "", None),
])
def test_each_signal(world, signal, evidence, note, word):
    conn = _db(world)
    _close(conn, "2026-03-09T10:00:00Z", "deadline-tour2", signal, evidence, note)
    conn.close()
    got = [d for d in _word(world, ["conv:conv-tour"])["conv:conv-tour"] if d["row"] == "deadline-tour2"]
    if word is None:
        assert got == []
    else:
        assert [(d["said"], d["provenance"], d["no_reply"]) for d in got] == [word]


def test_a_reopen_of_any_row_ends_every_earlier_word_on_the_item(world):
    assert _word(world, ["conv:conv-budget"])["conv:conv-budget"] == []   # the row itself reopened
    conn = _db(world)
    _close(conn, "2026-03-09T09:00:00Z", "thread-panel3", "user_stated", kind="reopen")
    conn.close()
    # A reopen of another row of the item ends the panel word too.
    assert _word(world, ["conv:conv-panel"])["conv:conv-panel"] == []
    # As it stood before the reopen, the word was there.
    before = _word(world, ["conv:conv-panel"], as_of="2026-03-09T08:00:00Z")["conv:conv-panel"]
    assert [d["row"] for d in before] == ["response-panel1"]
    # A word said after the reopen stands.
    conn = _db(world)
    _close(conn, "2026-03-09T11:00:00Z", "sched-panel2", "user_stated", {"quote": "No call, thanks."})
    conn.close()
    assert [d["said"] for d in _word(world, ["conv:conv-panel"])["conv:conv-panel"]] == ["No call, thanks."]


def test_a_renewal_on_new_mail_leaves_his_word_standing(world):
    got = _word(world, ["conv:conv-renew"])["conv:conv-renew"]
    assert [(d["said"], d["no_reply"]) for d in got] == [("Not interested, ignore it.", True)]


def test_a_no_reply_word_has_no_day_limit(world):
    conn = _db(world)
    conn.execute("UPDATE ledger_events SET ts = '2024-01-05T09:00:00Z' WHERE entry_id = 'response-panel1'")
    conn.commit()
    conn.close()
    got = _word(world, ["conv:conv-panel"], as_of="2026-11-29T00:00:00Z")["conv:conv-panel"]
    assert [(d["at"], d["no_reply"]) for d in got] == [("2024-01-05", True)]


def test_a_newer_word_on_the_same_row_replaces_the_older(world):
    conn = _db(world)
    _close(conn, "2026-03-09T09:00:00Z", "response-panel1", "user_stated", {"quote": "Yes, I will join."})
    conn.close()
    got = _word(world, ["conv:conv-panel"])["conv:conv-panel"]
    assert [(d["said"], d["no_reply"]) for d in got] == [("Yes, I will join.", False)]


def test_a_word_can_carry_a_follow_up_and_come_from_chat():
    up = ic.follow_up("Did you call them?", "2026-03-12")
    d = ic.decision(row="response-kept1", conversation_id="conv-kept", ts="2026-03-10T15:00:00Z",
                    signal="", text="No reply, I will call them.", provenance="owner", no_reply=True,
                    source="chat", follow_up=up)
    assert d["follow_up"] == {"ask": "Did you call them?", "after": "2026-03-12"}
    assert (d["source"], d["said"], d["at"]) == ("chat", "No reply, I will call them.", "2026-03-10")
    assert set(d) == set(ic.Decision.__annotations__)
    for bad in (lambda: ic.follow_up("", "2026-03-12"), lambda: ic.follow_up("Did you call?", "soon"),
                lambda: ic.decision(row="r", conversation_id="", ts="", signal="", text="", provenance="owner",
                                    no_reply=False, source="mail"),
                lambda: ic.decision(row="r", conversation_id="", ts="", signal="", text="", provenance="owner",
                                    no_reply=False, follow_up={"ask": "x"})):
        with pytest.raises(ValueError):
            bad()


def test_owner_word_raises_when_the_ledger_cannot_be_read(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "_is_owner", lambda: False)
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "missing" / "ledger.db")
    with pytest.raises(sqlite3.Error):
        ic.owner_word(["conv:x"], snap=R.Snap(today=W.TODAY))


# ── the one keep decision ────────────────────────────────────────────

def _part(name="row", keep="summary", provenance="assistant"):
    return ic.make_part(name, "ledger", {"x": 1}, keep=keep, provenance=provenance)


def _turn(monkeypatch, reads="full", typed=True):
    import owner_staged
    import remote_llm
    monkeypatch.setattr(ic._ot, "is_owner_process", lambda: True)
    monkeypatch.setattr(remote_llm, "config", lambda: {"chat_reads": reads})
    owner_staged.recall("msg-1")
    if typed:
        owner_staged.remember("msg-1", "what did the applicant ask?")
    return ic.owner_turn("msg-1", "run-1")


@pytest.mark.parametrize("level,want", [("local", "fixed line"), ("facts", "facts"), ("summary", "summary"),
                                        ("full", "full"), ("bogus", "fixed line")])
def test_a_lane_on_its_own_gets_each_level_as_keep_gate_gives_it(level, want):
    for purpose in ("review", "plan", "reconcile", "handoff", "chat_item"):
        assert ic.view(_part(), level, "hosted", purpose) == want


def test_his_own_words_and_level_free_parts_go_at_every_level():
    assert ic.view(_part("owner_word", keep="none", provenance="owner"), "local", "hosted", "review") == "full"
    assert ic.view(_part("identity", keep="none", provenance="code"), "local", "hosted", "review") == "full"
    mixed = _part("owner_word", keep="summary", provenance="code")
    assert ic.view(mixed, "local", "hosted", "review") == "fixed line"


def test_mail_text_goes_to_a_hosted_lane_only_at_full_and_only_to_the_fallback_writer():
    text = _part("mail_text", keep="full", provenance="mail")
    assert ic.view(text, "full", "hosted", "draft_brief") == "full"
    assert ic.view(text, "full", "hosted", "review") == "none"
    assert ic.view(text, "summary", "hosted", "draft_brief") == "none"


def test_local_and_code_readers_see_everything_and_screens_the_fixed_line():
    for level in ("local", "facts", "summary", "full"):
        assert ic.view(_part(), level, "local", "plan") == "full"
        assert ic.view(_part(), level, "code", "plan") == "full"
    assert ic.view(_part(), "local", "screen", "screen_item") == "fixed line"
    assert ic.view(_part(), "facts", "screen", "screen_item") == "fixed line"
    assert ic.view(_part(), "summary", "screen", "screen_item") == "summary"
    assert ic.view(_part("mail_text", keep="full", provenance="mail"), "full", "screen", "screen_item") == "none"
    assert ic.view(_part(), "full", "nobody", "plan") == "none"
    assert ic.view(_part(), "full", "hosted", "no-such-purpose") == "none"


def test_a_chat_turn_the_owner_started_reads_any_mail_at_full(monkeypatch):
    turn = _turn(monkeypatch, reads="full")
    assert ic.proven(turn) and turn.reads == "full"
    text = _part("mail_text", keep="full", provenance="mail")
    for level in ("local", "facts", "summary", "full"):
        assert ic.view(_part(), level, "hosted", "chat_item", turn=turn) == "full"
        assert ic.view(text, level, "hosted", "chat_item", turn=turn) == "full"
        # Only a purpose a chat turn can have: a lane on its own stays strict.
        assert ic.view(_part(), "local", "hosted", "review", turn=turn) == "fixed line"


def test_with_chat_reads_off_a_chat_turn_reads_kept_mail_as_the_mail_gate_gives_it(monkeypatch):
    turn = _turn(monkeypatch, reads="off")
    assert ic.view(_part(), "local", "hosted", "chat_item", turn=turn) == "summary"
    assert ic.view(_part(), "facts", "hosted", "chat_item", turn=turn) == "facts"
    assert ic.view(_part("mail_text", keep="full", provenance="mail"), "summary", "hosted", "chat_item",
                   turn=turn) == "none"


def test_a_chat_turn_is_proven_never_claimed(monkeypatch):
    assert _turn(monkeypatch, typed=False) is None            # a button, a scheduled run: no typed message
    forged = ic.OwnerTurn("msg-1", "run-1", "full")           # made by hand: no seal
    assert ic.view(_part(), "local", "hosted", "chat_item", turn=forged) == "fixed line"
    assert ic.view(_part(), "local", "hosted", "chat_item", turn="chat") == "fixed line"
    monkeypatch.setattr(ic._ot, "is_owner_process", lambda: False)
    assert ic.owner_turn("msg-1") is None                     # any process but the owner's
    import owner_staged
    owner_staged.recall("msg-1")


def test_for_item_packs_each_part_at_its_view(world):
    conn = sqlite3.connect(str(world))
    try:
        snap = _snap(world)
        ctx = ic.for_item("conv:conv-kept", purpose="review", reader="hosted", snap=snap, conn=conn,
                          records=False)
        full = ic.for_item(("row", "response-panel4"), purpose="review", reader="hosted", snap=snap,
                           conn=conn, records=False)
        mine = ic.for_item("conv:conv-kept", purpose="plan", reader="local", snap=snap, conn=conn,
                           records=False)
    finally:
        conn.close()
    assert ctx.level == "local" and ctx.rows == ("response-kept0", "response-kept1")
    assert ctx.views == {"identity": "full", "row": "fixed line", "owner_word": "full",
                         "thread": "fixed line", "project": "full", "people": "fixed line"}
    assert ctx.packed["row"] == {"id": "response-kept1", "type": "response_needed", "status": "open",
                                 "date_identified": "2026-03-08T09:00:00Z"}
    assert ctx.packed["thread"] == {} and ctx.packed["people"] == {}
    assert ctx.packed["owner_word"][0]["said"] == "No reply, I will call them."
    assert ctx.packed["line"] == "A kept message from 2026-03-08 needs you. Open it in Outlook."
    assert "Asks about the deadline" not in json.dumps(ctx.packed)
    assert set(ctx.missing) == {"mail_text", "history", "work", "outcomes", "calendar", "rules",
                                "conversation", "digest"}
    assert all(ctx.parts[n].gaps for n in ("row", "owner_word", "thread", "project", "people"))
    assert full.key == "conv:conv-panel" and full.level == "full"
    assert full.packed["thread"]["ask"] == "Join the review panel in April."
    assert full.parts["identity"].data["lead"] in ("response-panel4", "sched-panel2", "thread-panel3")
    assert mine.views["thread"] == "full" and mine.packed["thread"]["ask"] == "Say when the deadline is."
    m = ic.manifest([ctx])[0]
    assert m["key"] == "conv:conv-kept" and {p["name"] for p in m["parts"]} == set(ctx.parts)
    assert all(len(p["version"]) == 16 for p in m["parts"])


# ── the copies audit ─────────────────────────────────────────────────

def test_audit_copies_classes(world):
    conn = sqlite3.connect(str(world))
    try:
        rep = ic.audit_copies(conn=conn, snap=_snap(world))
    finally:
        conn.close()
    h = lambda rid: ic.hashed_key(f"row:{rid}")  # noqa: E731
    assert rep["open_rows"] == 12 and rep["with_copy"] == 4 and rep["said_not_his"] == 1
    # (a) his word live, no copy: the scheduling and dropped-thread rows, the
    # deadline row, the case's row and the kept row.
    assert sorted(k["row"] for k in rep["classes"]["a"]["keys"]) == sorted(
        h(r) for r in ("sched-panel2", "thread-panel3", "deadline-tour2", "task-k1", "response-kept1"))
    # (b) a copy, no word live: the task that carried a word he reopened.
    assert [k["row"] for k in rep["classes"]["b"]["keys"]] == [h("task-budget2")]
    assert rep["classes"]["c"]["count"] == 0
    text = json.dumps(rep)
    assert "panel" not in text and "budget" not in text and "conv-" not in text


def test_audit_copies_class_c_when_copy_and_live_differ(world):
    conn = sqlite3.connect(str(world))
    _close(conn, "2026-03-09T09:00:00Z", "response-panel1", "user_stated", {"quote": "Yes, I will join."})
    try:
        rep = ic.audit_copies(conn=conn, snap=_snap(world))
    finally:
        conn.close()
    assert [k["row"] for k in rep["classes"]["c"]["keys"]] == [ic.hashed_key("row:response-panel4")]


def test_the_cli_refuses_outside_the_owner_process(monkeypatch, capsys):
    monkeypatch.setattr(ic._ot, "is_owner_process", lambda: False)
    assert ic.main(["audit-copies"]) == 2
    assert "as the owner" in capsys.readouterr().err


def test_the_cli_prints_counts_only(world, monkeypatch, capsys):
    monkeypatch.setattr(ic._ot, "is_owner_process", lambda: True)
    monkeypatch.setattr(ic, "live_snap", lambda **kw: _snap(world))
    assert ic.main(["audit-copies", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["classes"]["b"]["count"] == 1 and "budget" not in json.dumps(out)


# ── the shadow ───────────────────────────────────────────────────────

def _old_rows(world):
    """The open rows as the lanes read them before they moved onto
    item_context: each with the older read of his word on its conversation
    (ledger.owner_decisions) where it found one, else its own copy."""
    rows = W.open_rows(world)
    found = ledger.owner_decisions({r.get("conversation_id") for r in rows}, world)
    for r in rows:
        if found.get(r.get("conversation_id")):
            r["owner_said"] = found[r["conversation_id"]]
    return rows


def _cands(world):
    """Plan candidates that carry the word as a pack did before step 2 (the
    shadow compares any pack with the live read)."""
    import remote_briefing as rb
    b = {"open_obligations": _old_rows(world), "owner_decisions": {}, "recently_closed": []}
    real = rb.item_context.attach_words
    rb.item_context.attach_words = lambda items, **k: items
    try:
        return rb.candidates(b, today=W.TODAY)
    finally:
        rb.item_context.attach_words = real


WORDS = ("panel", "budget", "tour", "room", "phone", "joining", "robin", "example", "conv-", "response-",
         "task-", "deadline-", "said")


def test_the_shadow_logs_codes_and_hashed_keys_once_a_day(world, tmp_path):
    log = tmp_path / "priv" / "item-context" / "shadow.jsonl"
    conn = sqlite3.connect(str(world))
    try:
        first = ic.shadow(_cands(world), now=W.NOW, path=log, conn=conn, snap=_snap(world))
        again = ic.shadow(_cands(world), now=W.NOW, path=log, conn=conn, snap=_snap(world))
    finally:
        conn.close()
    assert sorted((r["code"], r.get("what", ""), r["key"]) for r in first) == sorted([
        ("copy_only", "", ic.hashed_key("conv:conv-budget")),
        ("differs", "provenance", ic.hashed_key("conv:conv-tour")),
        ("differs", "provenance", ic.hashed_key("conv:conv-room"))])
    assert again == []
    text = log.read_text()
    assert len(text.splitlines()) == 3
    assert not any(w in text.lower() for w in WORDS)
    assert all(set(json.loads(x)) <= set(ic.SHADOW_LINE_KEYS) for x in text.splitlines())
    assert oct(log.stat().st_mode & 0o777) == "0o600" and oct(log.parent.stat().st_mode & 0o777) == "0o700"


def test_the_thread_state_shadow_logs_what_the_call_is_given(world, tmp_path):
    import web_thread_state as wts
    log = tmp_path / "priv" / "item-context" / "shadow.jsonl"
    rows = wts.ledger_rows(["response-panel4"], ["conv-panel", "conv-room", "conv-tour"], db_path=world)
    conn = sqlite3.connect(str(world))
    try:
        got = ic.thread_state_shadow(rows, now=W.NOW, path=log, conn=conn, snap=_snap(world))
    finally:
        conn.close()
    assert sorted((r["lane"], r["code"], r.get("what", ""), r["key"]) for r in got) == sorted([
        ("thread_state", "differs", "provenance", ic.hashed_key("conv:conv-panel")),
        ("thread_state", "differs", "provenance", ic.hashed_key("conv:conv-room")),
        ("thread_state", "differs", "provenance", ic.hashed_key("conv:conv-tour"))])
    assert not any(w in log.read_text().lower() for w in WORDS)


def test_nothing_runs_or_is_written_while_the_switch_is_off(world, tmp_path, monkeypatch):
    import remote_briefing as rb
    import remote_llm
    import web_thread_state as wts
    monkeypatch.setattr(remote_llm, "config", lambda: remote_llm._off())
    assert remote_llm._off()["item_context"] == "off" and remote_llm._off()["chat_reads"] == "off"
    monkeypatch.setattr(ic, "shadow", lambda *a, **k: pytest.fail("the shadow ran"))
    monkeypatch.setattr(ic, "thread_state_shadow", lambda *a, **k: pytest.fail("the shadow ran"))
    rb.context_shadow(_cands(world), W.NOW)
    monkeypatch.setattr(wts, "_context_shadow_at", [-1e18])
    wts.ledger_rows(["response-panel4"], [], db_path=world)


def test_a_shadow_failure_never_reaches_the_run(world, monkeypatch, capsys):
    import remote_briefing as rb
    import web_thread_state as wts
    monkeypatch.setattr(ic, "shadow_on", lambda cfg=None: True)

    def boom(*a, **k):
        raise RuntimeError("the store is gone")
    monkeypatch.setattr(ic, "shadow", boom)
    monkeypatch.setattr(ic, "thread_state_shadow", boom)
    rb.context_shadow(_cands(world), W.NOW)
    assert "item context shadow was skipped" in capsys.readouterr().err
    monkeypatch.setattr(wts, "_context_shadow_at", [-1e18])
    assert wts.ledger_rows(["response-panel4"], [], db_path=world)[0]["id"] == "response-panel4"


def test_a_morning_run_with_the_shadow_on_writes_its_log_and_a_failing_shadow_leaves_it(
        world, tmp_path, monkeypatch):
    import remote_briefing as rb
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setattr(ic._ot, "is_owner_process", lambda: True)
    monkeypatch.setattr(ic, "shadow_on", lambda cfg=None: True)
    monkeypatch.setattr(ic, "live_snap", lambda **kw: _snap(world))
    monkeypatch.setattr(rb, "outlook_links", lambda convs, **k: {})
    monkeypatch.setattr(rb, "_rules", lambda: "")
    monkeypatch.setattr(rb, "room_slices", lambda *a, **k: [])
    plan = {"get_done_today": [], "flexes": [], "drafts": [], "needs_you": [], "escalate": []}

    def chat(messages, **kw):
        return json.loads(json.dumps(plan)), {"latency_ms": 1}
    b = {"open_obligations": _old_rows(world), "recently_closed": []}
    kw = dict(run_id="cron-morning-briefing-1", now=W.NOW, chat=chat, audit=lambda *a, **k: {},
              drafter=lambda *a, **k: {"ok": True}, queue=lambda *a, **k: 0, keep_records=False)
    text, rec = rb.run("morning-briefing", b, **kw)
    log = priv / "item-context" / "shadow.jsonl"
    # The plan's pack reads his word live now: the shadow finds nothing
    # to log for it, whatever copies the briefing file carried.
    assert not log.exists() and "item_context" not in rec

    def boom(*a, **k):
        raise RuntimeError("the store is gone")
    monkeypatch.setattr(ic, "owner_word", boom)
    text2, rec2 = rb.run("morning-briefing", b, **kw)
    assert text2 == text


def test_the_report_counts_the_shadow_by_lane_and_code(world, tmp_path, monkeypatch, capsys):
    log = tmp_path / "priv" / "item-context" / "shadow.jsonl"
    conn = sqlite3.connect(str(world))
    try:
        ic.shadow(_cands(world), now=W.NOW, path=log, conn=conn, snap=_snap(world))
    finally:
        conn.close()
    with log.open("a") as f:
        f.write(json.dumps({"day": "2026-02-01", "lane": "plan", "code": "copy_missing", "key": "conv:#0"}) + "\n")
    rep = ic.report(7, today=W.TODAY, path=log)
    assert rep == {"days": 7, "lines": 3, "keys": 3,
                   "by": {"plan": {"copy_only": 1, "differs:provenance": 2}}}
    monkeypatch.setattr(ic._ot, "is_owner_process", lambda: True)
    monkeypatch.setattr(ic, "shadow_path", lambda: log)
    monkeypatch.setattr(ic, "_today", lambda: W.TODAY)
    assert ic.main(["report", "--days", "60"]) == 0
    assert "plan: copy_missing 1, copy_only 1, differs:provenance 2" in capsys.readouterr().out


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
