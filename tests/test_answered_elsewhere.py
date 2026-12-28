"""A reply the owner may have given in another thread (issue #685).

One person writes about one matter on two chains; the owner answers on one
of them. The other chain's reply row must say so wherever it shows, never
be drafted blind by a scheduled lane, give a drafting turn the other
thread to read first, and reach the nightly reconcile with both chains.
It never closes or proposes by itself.

The made-up fixture: two conversations with the same two people. Message A
(conv-budget) asks for a decision; later the owner writes on conv-plan to
both of them. Made-up names, addresses and ids only."""
from __future__ import annotations

import json
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "tests"))

import closure_scrubber as cs  # noqa: E402
import draft_gate  # noqa: E402
import item_context  # noqa: E402
import ledger  # noqa: E402
import ledger_reconcile as lr  # noqa: E402
import mail_privacy  # noqa: E402
import preprocess  # noqa: E402
import remote_audit  # noqa: E402
import remote_briefing as rb  # noqa: E402

OWNER = "owner@example.edu"
PAT = "pat.lee@example.org"
SAM = "sam.ortiz@example.org"
ASK_AT = "2026-03-10T21:32:00Z"     # message A, on conv-budget
SENT_AT = "2026-03-11T04:04:00Z"    # his message on conv-plan, after it


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    monkeypatch.setenv("EA_DIR", str(tmp_path / "ea"))
    monkeypatch.setattr(cs, "LOG_PATH", tmp_path / "closure-scrubber.log")
    monkeypatch.setattr(cs, "_user_addresses", lambda: {OWNER})


def _brief(**over) -> dict:
    brief = {"needs_reply": True, "state": "needs-reply", "subject": "Revised numbers",
             "ask": "Confirm the estimate and which grant pays.", "scheduling": "none",
             "user_replied_after_latest": False, "last_inbound": ASK_AT, "latest": ASK_AT,
             "conversation_id": "conv-budget",
             "messages": [{"id": "m-a", "from": PAT, "own": False, "received": ASK_AT,
                           "gist": "Pat sends revised numbers and asks for a decision."}]}
    brief.update(over)
    return brief


def _row(**over) -> dict:
    row = {"id": "response-budget", "type": "response_needed", "status": "open",
           "description": "Needs response: Revised numbers", "from_email": PAT,
           "from_name": "Pat Lee", "source_message_id": "m-a", "conversation_id": "conv-budget",
           "date_identified": ASK_AT, "thread_brief": _brief()}
    row.update(over)
    return row


def _sent(conv="conv-plan", at=SENT_AT, to=(PAT,), cc=(SAM,)) -> dict:
    return {"id": f"s-{conv}-{at}", "conversationId": conv, "sentDateTime": at,
            "from": {"emailAddress": {"address": OWNER}},
            "toRecipients": [{"emailAddress": {"address": a}} for a in to],
            "ccRecipients": [{"emailAddress": {"address": a}} for a in cc]}


def _with_record(row: dict, sent=None) -> dict:
    rec = ledger.wrote_elsewhere(row, sent if sent is not None else [_sent()], {OWNER})
    assert rec
    return dict(row, elsewhere=rec)


# ── the fact ─────────────────────────────────────────────────────────

def test_his_later_mail_to_them_in_another_thread_is_recorded():
    rec = ledger.wrote_elsewhere(_row(), [_sent()], {OWNER})
    assert rec == {"asof": ASK_AT, "first": SENT_AT, "at": SENT_AT, "count": 1,
                   "conversation_ids": ["conv-plan"], "last": {"conv-plan": SENT_AT}}


@pytest.mark.parametrize("sent", [
    _sent(at="2026-03-10T20:00:00Z"),            # before their message
    _sent(conv="conv-budget"),                    # in the row's own thread: signal 1's
    _sent(to=("someone@example.org",), cc=()),    # to other people
    dict(_sent(), isDraft=True),                  # a draft, not mail he sent
])
def test_nothing_is_recorded_for_mail_that_is_not_his_later_word_to_them(sent):
    assert ledger.wrote_elsewhere(_row(), [sent], {OWNER}) is None


def test_a_row_that_owes_no_reply_gets_no_record():
    answered = _row(thread_brief=_brief(user_replied_after_latest=True))
    assert ledger.wrote_elsewhere(answered, [_sent()], {OWNER}) is None
    assert ledger.wrote_elsewhere(_row(conversation_id=""), [_sent()], {OWNER}) is None


def test_anyone_who_wrote_in_the_thread_counts_as_its_people():
    row = _row(thread_brief=_brief(messages=[
        {"id": "m-a", "from": PAT, "own": False, "received": "2026-03-09T10:00:00Z"},
        {"id": "m-b", "from": SAM, "own": False, "received": ASK_AT}]))
    assert ledger.reply_people(row) == {PAT, SAM}
    assert ledger.wrote_elsewhere(row, [_sent(to=(SAM,), cc=())], {OWNER})["conversation_ids"] == ["conv-plan"]


def test_a_newer_message_from_them_ends_the_record():
    row = _with_record(_row())
    assert ledger.elsewhere(row)
    later = "2026-03-11T09:00:00Z"
    renewed = dict(row, thread_brief=_brief(last_inbound=later, latest=later, messages=[
        *_brief()["messages"], {"id": "m-c", "from": PAT, "own": False, "received": later}]))
    assert ledger.elsewhere(renewed) is None


def test_the_note_names_the_day_on_his_clock():
    rec = ledger.wrote_elsewhere(_row(), [_sent()], {OWNER})
    assert ledger.elsewhere_note(rec, timezone(timedelta(hours=-7))) == \
        "you wrote to them on Mar 10, in another thread"
    two = ledger.wrote_elsewhere(_row(), [_sent(), _sent(conv="conv-other", at="2026-03-11T05:00:00Z")],
                                 {OWNER})
    assert two["conversation_ids"] == ["conv-other", "conv-plan"] and two["count"] == 2
    assert ledger.elsewhere_note(two, timezone.utc).endswith("in 2 other threads")


# ── the scrubber keeps it, and closes nothing on it ───────────────────

def _db(tmp_path: Path) -> Path:
    db = tmp_path / "ledger.db"
    conn = sqlite3.connect(str(db))
    conn.executescript(ledger.SCHEMA)
    for m in ledger.MIGRATIONS:
        try:
            conn.execute(m)
        except sqlite3.OperationalError:
            pass
    now = ledger._now()
    row = _row()
    conn.execute(
        "INSERT INTO ledger (id, type, status, description, from_email, from_name, source_message_id, "
        "conversation_id, date_identified, last_action, notes, metadata, created_at, updated_at) "
        "VALUES (?, ?, 'open', ?, ?, ?, ?, ?, ?, '', '', ?, ?, ?)",
        (row["id"], row["type"], row["description"], row["from_email"], row["from_name"],
         row["source_message_id"], row["conversation_id"], row["date_identified"],
         json.dumps({"thread_brief": row["thread_brief"]}), now, now))
    conn.commit()
    conn.close()
    return db


def test_the_scrubber_records_it_on_the_row_and_closes_nothing(tmp_path):
    db = _db(tmp_path)
    out = cs.scrub_closures(open_entries=ledger.get_open_entries(db_path=db),
                            outlook_sent=[_sent()], outlook_inbox=[], db_path=db)
    assert out["closed"] == 0 and out["proposed"] == 0 and out["elsewhere"] == 1
    row = ledger.get_entry("response-budget", db_path=db)
    assert row["status"] == "open" and "close_proposal" not in row
    assert row["elsewhere"]["conversation_ids"] == ["conv-plan"]
    # The same mail again changes nothing, and writes nothing.
    again = cs.scrub_closures(open_entries=ledger.get_open_entries(db_path=db),
                              outlook_sent=[_sent()], outlook_inbox=[], db_path=db)
    assert again["elsewhere"] == 0


def test_a_record_that_still_holds_stays_when_the_sent_window_moves_on(tmp_path):
    db = _db(tmp_path)
    cs.scrub_closures(open_entries=ledger.get_open_entries(db_path=db),
                      outlook_sent=[_sent()], outlook_inbox=[], db_path=db)
    out = cs.scrub_closures(open_entries=ledger.get_open_entries(db_path=db),
                            outlook_sent=[], outlook_inbox=[], db_path=db)
    assert out["elsewhere"] == 0
    assert ledger.get_entry("response-budget", db_path=db)["elsewhere"]


def test_a_dry_run_writes_no_record(tmp_path):
    db = _db(tmp_path)
    out = cs.scrub_closures(open_entries=ledger.get_open_entries(db_path=db),
                            outlook_sent=[_sent()], outlook_inbox=[], db_path=db, dry_run=True)
    assert out["elsewhere"] == 1
    assert "elsewhere" not in ledger.get_entry("response-budget", db_path=db)


def _elsewhere_events(db, entry_id="response-budget") -> int:
    conn = sqlite3.connect(str(db))
    try:
        return conn.execute("SELECT count(*) FROM ledger_events WHERE entry_id = ? "
                            "AND evidence LIKE '%\"verb\": \"elsewhere\"%'", (entry_id,)).fetchone()[0]
    finally:
        conn.close()


def test_a_further_send_in_a_named_thread_refreshes_the_record_with_no_event(tmp_path):
    db = _db(tmp_path)

    def scrub(*sent):
        return cs.scrub_closures(open_entries=ledger.get_open_entries(db_path=db),
                                 outlook_sent=list(sent), outlook_inbox=[], db_path=db)

    first = _sent("conv-plan", "2026-03-11T04:04:00Z")
    assert scrub(first)["elsewhere"] == 1 and _elsewhere_events(db) == 1
    second = _sent("conv-plan", "2026-03-11T09:30:00Z")
    assert scrub(first, second)["elsewhere"] == 1
    rec = ledger.get_entry("response-budget", db_path=db)["elsewhere"]
    assert rec["count"] == 2 and rec["at"] == "2026-03-11T09:30:00Z"
    assert _elsewhere_events(db) == 1
    third = _sent("conv-other", "2026-03-11T11:00:00Z")
    assert scrub(first, second, third)["elsewhere"] == 1
    rec = ledger.get_entry("response-budget", db_path=db)["elsewhere"]
    assert rec["count"] == 3 and set(rec["conversation_ids"]) == {"conv-plan", "conv-other"}
    assert _elsewhere_events(db) == 2


# ── where the row shows ───────────────────────────────────────────────

def test_the_ranking_does_not_call_it_a_plain_reply_owed(monkeypatch):
    monkeypatch.setattr(preprocess, "_user_zone", lambda: timezone.utc)
    now = datetime.now(timezone.utc)
    ask = (now - timedelta(days=6)).strftime("%Y-%m-%dT%H:%M:%SZ")
    sent = (now - timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    brief = _brief(last_inbound=ask, latest=ask,
                   messages=[dict(_brief()["messages"][0], received=ask)])
    plain = _row(thread_brief=brief, days_stale=0)
    there = _with_record(dict(plain, id="response-there", description="Needs response: Other numbers"),
                         [_sent(at=sent)])
    top, rest = preprocess.build_today_top([], [], [], [], [plain, there], [])
    assert [t["ref"] for t in top] == ["response-budget"] and top[0]["reason"] == "reply owed for 6d"
    # Listed still, below the floor, without the ladder's ask-day credit.
    assert [r["score"] for r in rest if "Other numbers" in r["title"]] == [top[0]["score"] - 15]
    scored = preprocess.build_today_top([], [], [], [], [there], [], floor=0)[0]
    assert scored[0]["reason"].startswith("reply owed? you wrote to them on")


def test_the_reply_queue_entry_carries_it():
    row = _with_record(_row())
    got = ledger.reply_backlog([row], date(2026, 3, 13), zone=timezone.utc, draft_convs=())
    assert got[0]["elsewhere"] == {"at": SENT_AT, "count": 1, "conversation_ids": ["conv-plan"]}
    assert "elsewhere" not in ledger.reply_backlog([_row()], date(2026, 3, 13), zone=timezone.utc,
                                                   draft_convs=())[0]


def test_home_lists_it_with_its_reason_and_does_not_raise_it():
    import home_fixtures as F
    import home_screen as H
    src = F.sources()
    src.replies[0]["elsewhere"] = {"at": SENT_AT, "count": 1, "conversation_ids": ["conv-plan"]}
    src.replies[0]["age_days"] = 9
    got = {x["ref"]: x for x in H.build(src)["left"]}
    item = got["reply:response-r1"]
    assert item["why"] == "You wrote to them since, in another thread"
    assert item["label"] == "Reply owed?" and item["urgency"] == "calm"
    assert "in another thread" in item["detail"]


def test_the_audit_line_says_it_in_codes_words():
    row = _with_record(_row())
    cands = remote_audit.candidates([row], {}, today=date(2026, 3, 13))
    c = next(c for c in cands.values() if c.get("ledger_id") == "response-budget")
    line = remote_audit._line(c, "Review the numbers and reply.")
    assert "Needs response" not in line and "in another thread)" in line
    item = next(i for i in remote_audit._prompt_items(cands) if i["ref"] == "L1")
    assert item["wrote_since"].startswith("he wrote to them on 2026-03-11 since, in another thread")
    assert "wrote_since" in remote_audit.AUDIT_PROMPT


def test_the_briefing_candidate_carries_it_and_its_queue_name_says_it():
    row = _with_record(_row())
    cands = rb.candidates({"open_obligations": [row]}, today=date(2026, 3, 13))
    c = next(c for c in cands.values() if c.get("ledger_id") == "response-budget")
    assert c["elsewhere"]["conversation_ids"] == ["conv-plan"]
    assert rb.in_motion(c) == "he wrote to them on 2026-03-11 since, in another thread"


# ── no blind draft ────────────────────────────────────────────────────

def test_a_scheduled_lane_offers_it_instead_of_drafting():
    row = _with_record(_row())
    cand = {"title": "Revised numbers", "ask": "Confirm the estimate.", "elsewhere": row["elsewhere"]}
    held = draft_gate.check(cand, "Yes, use the estimate.", unasked=True)
    assert held["rule"] == "elsewhere" and held.get("offer") and held["line"] == draft_gate.ELSEWHERE_LINE
    assert draft_gate.check(cand, "Yes, use the estimate.") is None   # a turn he asked for is not gated
    why = draft_gate.cron_refusal(run_id="cron-morning-briefing-1", conversation_id="conv-budget",
                                  rows=[row], decisions=[], keep_records=lambda _r: "full",
                                  local_writer=True)
    assert why == draft_gate.ELSEWHERE_REFUSAL
    assert draft_gate.hint_for(why) == draft_gate.OFFER_HINT
    assert rb._refused({"title": "x"}, why)["offer"]


def test_a_chat_turn_is_never_refused_for_it():
    row = _with_record(_row())
    assert draft_gate.cron_refusal(run_id="1a2b3c", conversation_id="conv-budget", rows=[row],
                                   decisions=[]) == ""


# ── the drafting turn ─────────────────────────────────────────────────

def test_the_item_block_names_the_other_thread_and_what_to_do_first():
    lines = item_context.elsewhere_lines(_with_record(_row()))
    text = "\n".join(lines)
    assert "conv-plan" in text and "get-conversation" in text
    assert "KNOW:" in text and "only what" in text
    assert "ledger.py propose --id response-budget" in text
    assert "email_writer.py with --ledger-id response-budget" in text
    assert item_context.elsewhere_lines(_row()) == []
    assert "—" not in text


# ── the reconcile reads both chains as one ────────────────────────────

def test_the_reconcile_gives_the_row_its_other_threads(monkeypatch):
    monkeypatch.setattr(lr, "_user_zone", lambda: timezone(timedelta(hours=-6)))
    row = _with_record(_row())
    briefs = {"conv-plan": {"subject": "Plan", "latest": SENT_AT, "message_count": 2, "messages": [
        {"received": "2026-03-10T21:19:00Z", "from": PAT, "own": False, "gist": "Pat asks about the plan."},
        {"received": SENT_AT, "from": OWNER, "own": True, "gist": "The user settles the estimate."}]}}
    got = lr.other_threads(row, briefs.get)
    # The ask and each message on one clock, to the minute: his answer at
    # 22:04 comes after the ask at 15:32 of the same day.
    assert len(got) == 1 and got[0]["since"] == "2026-03-10 15:32"
    assert [m["when"] for m in got[0]["messages"]] == ["2026-03-10 15:19", "2026-03-10 22:04"]
    assert [m["from"] for m in got[0]["messages"]] == ["pat.lee", "the user"]
    kept = lr.other_threads(row, lambda _c: {"kept_from_frontier": True, "latest": SENT_AT})
    assert kept[0]["kept"] is True and "messages" not in kept[0]
    assert lr.other_threads(_row(), briefs.get) == []
    assert "other_threads" in lr.SYSTEM


def test_a_done_read_across_threads_is_its_own_signal_and_only_proposes(monkeypatch):
    row = _with_record(_row())
    seen = []

    def propose(entry_id, **kw):
        seen.append(kw)
        return {"action": "proposed"}
    group = {"rows": [row], "label": "loose", "project": None}
    items = [{"ref": "R1", "thread": {"latest": ASK_AT}, "other_threads": [{"since": ASK_AT}]}]
    verdicts = [{"ref": "R1", "verdict": "done", "of": "", "thread": "", "note": "",
                 "why": "On Mar 11 the user settled it in the plan thread."}]
    out = lr.apply(group, items, {}, verdicts, now=datetime(2026, 3, 12, tzinfo=timezone.utc),
                   dry_run=False, propose=propose, set_meta=lambda *a, **k: True,
                   append_action=lambda *a: None, set_conv=lambda *a: None)
    assert out["proposed"] and seen[0]["signal"] == lr.ELSEWHERE_SIGNAL == "llm:reconcile-elsewhere"
    assert seen[0]["evidence"]["elsewhere"] == ["conv-plan"] and seen[0]["evidence_ts"] == SENT_AT
    import closure
    import closure_policy
    assert closure.tier(lr.ELSEWHERE_SIGNAL, row) == closure.PROPOSAL
    assert lr.ELSEWHERE_SIGNAL in closure_policy.LLM_LOOP and not closure_policy.seeded(lr.ELSEWHERE_SIGNAL)
    # A row read with its own thread alone keeps the plain signal.
    seen.clear()
    lr.apply(group, [{"ref": "R1", "thread": {"latest": ASK_AT}}], {}, verdicts,
             now=datetime(2026, 3, 12, tzinfo=timezone.utc), dry_run=False, propose=propose,
             set_meta=lambda *a, **k: True, append_action=lambda *a: None, set_conv=lambda *a: None)
    assert seen[0]["signal"] == lr.SIGNAL


def test_the_mail_tick_reads_his_messages_in_those_threads():
    row = _with_record(_row())
    assert mail_privacy._elsewhere_convs([row, _row(id="response-other")], ledger) == {"conv-plan": SENT_AT}


# ── on Gmail (issue #691) ─────────────────────────────────────────────
#
# A row whose thread is a Gmail thread id alone (no conversation_id) gets
# the fact from the Gmail sent read the reply signal already makes. Made-up
# Gmail rows: search_messages' metadata shape, RFC 2822 dates.

GMAIL_ACCT = "owner.mail@example.com"


def _gmail_row(**over) -> dict:
    return _row(id="response-gmail", conversation_id="", gmail_thread_id="g-budget", **over)


def _gmail_sent_row(thread="g-plan", date="Tue, 10 Mar 2026 22:04:00 -0600", to=PAT, cc=SAM,
                    bcc="", mid=None) -> dict:
    return {"id": mid or f"g-s-{thread}", "thread_id": thread, "subject": "Plan",
            "from": f"Owner <{OWNER}>", "to": f"Pat Lee <{to}>" if to else "", "cc": cc,
            "bcc": bcc, "date": date, "snippet": "made-up words", "label_ids": ["SENT"]}


def test_gmail_sent_mail_takes_the_one_shape_with_no_text():
    got = cs._gmail_sent_as_graph([_gmail_sent_row(bcc="third@example.org"),
                                   {"error": "No Gmail credentials"},
                                   _gmail_sent_row(date="not a date"),
                                   dict(_gmail_sent_row(), label_ids=["DRAFT"])])
    assert got == [{"conversationId": "g-plan", "sentDateTime": SENT_AT,
                    "toRecipients": [{"emailAddress": {"address": PAT}}],
                    "ccRecipients": [{"emailAddress": {"address": SAM}}],
                    "bccRecipients": [{"emailAddress": {"address": "third@example.org"}}]}]


def test_a_gmail_rows_thread_is_its_gmail_thread_id():
    sent = cs._gmail_sent_as_graph([_gmail_sent_row()])
    rec = ledger.wrote_elsewhere(_gmail_row(), sent, {OWNER})
    assert rec["conversation_ids"] == ["g-plan"] and rec["asof"] == ASK_AT
    # His reply in the row's own Gmail thread is no other thread.
    own = cs._gmail_sent_as_graph([_gmail_sent_row(thread="g-budget")])
    assert ledger.wrote_elsewhere(_gmail_row(), own, {OWNER}) is None
    assert ledger.row_thread_id(_gmail_row()) == "g-budget"
    assert ledger.row_thread_id(_row(gmail_thread_id="g-x")) == "conv-budget"


def _gmail_db(tmp_path: Path, rows) -> Path:
    db = _db(tmp_path)
    conn = sqlite3.connect(str(db))
    conn.execute("DELETE FROM ledger")
    now = ledger._now()
    for row in rows:
        conn.execute(
            "INSERT INTO ledger (id, type, status, description, from_email, from_name, "
            "source_message_id, conversation_id, gmail_thread_id, date_identified, last_action, "
            "notes, metadata, created_at, updated_at) VALUES (?, ?, 'open', ?, ?, ?, ?, ?, ?, ?, '', '', ?, ?, ?)",
            (row["id"], row["type"], row["description"], row["from_email"], row["from_name"],
             row["source_message_id"], row.get("conversation_id") or None,
             row.get("gmail_thread_id") or None, row["date_identified"],
             json.dumps({"thread_brief": row["thread_brief"]}), now, now))
    conn.commit()
    conn.close()
    return db


def test_the_scrubber_records_it_on_a_gmail_row_from_one_read_per_account(tmp_path, monkeypatch):
    db = _gmail_db(tmp_path, [_gmail_row(), _row(id="response-answered", conversation_id="",
                                                 gmail_thread_id="g-answered")])
    reads = []

    def read(account, days_back=60):
        reads.append(account)
        return [_gmail_sent_row(),
                # His reply in the second row's own thread, which the reply
                # signal holds without a thread it can read.
                _gmail_sent_row(thread="g-answered", mid="g-s-answered")]
    monkeypatch.setattr(cs, "_read_gmail_sent", read)
    out = cs.scrub_closures(open_entries=ledger.get_open_entries(db_path=db), outlook_sent=[],
                            outlook_inbox=[], gmail_accounts=[GMAIL_ACCT],
                            gmail_threads={GMAIL_ACCT: {}}, db_path=db)
    assert reads == [GMAIL_ACCT]
    assert out["closed"] == 0 and out["proposed"] == 0
    row = ledger.get_entry("response-gmail", db_path=db)
    assert row["status"] == "open" and sorted(row["elsewhere"]["conversation_ids"]) == ["g-answered", "g-plan"]
    # The second row's own thread is never its "other" thread.
    other = ledger.get_entry("response-answered", db_path=db)
    assert other["elsewhere"]["conversation_ids"] == ["g-plan"]


def test_injected_gmail_sent_mail_gives_the_fact_and_never_on_its_own_thread(tmp_path):
    db = _gmail_db(tmp_path, [_gmail_row()])
    out = cs.scrub_closures(open_entries=ledger.get_open_entries(db_path=db), outlook_sent=[],
                            outlook_inbox=[], gmail_sent={GMAIL_ACCT: [_gmail_sent_row(thread="g-budget")]},
                            gmail_threads={GMAIL_ACCT: {}}, db_path=db)
    assert out["elsewhere"] == 0
    assert "elsewhere" not in ledger.get_entry("response-gmail", db_path=db)
    out = cs.scrub_closures(open_entries=ledger.get_open_entries(db_path=db), outlook_sent=[],
                            outlook_inbox=[], gmail_sent={GMAIL_ACCT: [_gmail_sent_row()]},
                            gmail_threads={GMAIL_ACCT: {}}, db_path=db)
    assert out["elsewhere"] == 1
    assert ledger.get_entry("response-gmail", db_path=db)["elsewhere"]["conversation_ids"] == ["g-plan"]


def test_each_mailbox_reads_its_own_sent_mail(tmp_path):
    """An Outlook row never takes a Gmail thread as its other thread, and a
    Gmail row never an Outlook conversation."""
    db = _gmail_db(tmp_path, [_row(), _gmail_row()])
    cs.scrub_closures(open_entries=ledger.get_open_entries(db_path=db),
                      outlook_sent=[_sent(conv="conv-plan")], outlook_inbox=[],
                      gmail_sent={GMAIL_ACCT: [_gmail_sent_row(thread="g-plan")]},
                      gmail_threads={GMAIL_ACCT: {}}, db_path=db)
    assert ledger.get_entry("response-budget", db_path=db)["elsewhere"]["conversation_ids"] == ["conv-plan"]
    assert ledger.get_entry("response-gmail", db_path=db)["elsewhere"]["conversation_ids"] == ["g-plan"]


def test_the_gmail_sent_read_asks_for_the_cc_and_bcc_headers(monkeypatch):
    import gmail_client
    seen = {}

    def search(account, query, max_results=20, extra_headers=()):
        seen.update(account=account, query=query, extra=tuple(extra_headers))
        return [_gmail_sent_row()]
    monkeypatch.setattr(gmail_client, "search_messages", search)
    assert cs._read_gmail_sent(GMAIL_ACCT) == [_gmail_sent_row()]
    assert seen == {"account": GMAIL_ACCT, "query": "in:sent newer_than:60d", "extra": ("Cc", "Bcc")}
    assert cs._build_gmail_sent_index(GMAIL_ACCT) == {"g-plan": SENT_AT}


def test_search_messages_gives_the_extra_headers_asked_for():
    import gmail_client
    import gmail_stub
    import own_mail
    msg = {"id": "g-s-1", "conversationId": "g-plan", "subject": "Plan", "sentDateTime": SENT_AT,
           "receivedDateTime": SENT_AT, "from": {"emailAddress": {"address": OWNER}},
           "toRecipients": [{"emailAddress": {"address": PAT}}],
           "ccRecipients": [{"emailAddress": {"address": SAM}}], "isRead": True}
    fake = gmail_stub.FakeGmail({"g-s-1": gmail_stub.from_graph(msg, folder="SENT")})
    real = gmail_client._get_service
    gmail_client._get_service = lambda email, interactive=False: fake
    try:
        got = gmail_client.search_messages(GMAIL_ACCT, "", extra_headers=("Cc", "Bcc"))
        plain = gmail_client.search_messages(GMAIL_ACCT, "")
    finally:
        gmail_client._get_service = real
    assert got[0]["cc"] == SAM and got[0]["bcc"] == "" and got[0]["thread_id"] == "g-plan"
    assert plain[0]["cc"] == SAM and "bcc" not in plain[0], "everyone on it, and no empty line"
    gets = [c for c in fake.calls if c["call"] == "messages.get"]
    assert [h for h in gets[0]["metadataHeaders"] 
            if h not in own_mail.DELIVERY_HEADERS + own_mail.AUTOMATIC_HEADERS] == \
        ["Subject", "From", "To", "Date", "Cc", "Bcc"]


def test_a_gmail_install_briefing_records_it_from_the_gmail_backends_sent_mail(tmp_path):
    """On a Gmail install intake keys a row by the Gmail thread id in
    conversation_id, and the briefing's pass gets the sent mail from the
    Gmail backend in Graph's shape, recipients included."""
    import gmail_backend
    import gmail_stub
    now = datetime.now(timezone.utc)
    ask = (now - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    sent_at = (now - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    msg = {"id": "g-s-1", "conversationId": "g-plan", "subject": "Plan", "sentDateTime": sent_at,
           "receivedDateTime": sent_at, "from": {"emailAddress": {"address": OWNER}},
           "toRecipients": [{"emailAddress": {"address": PAT}}],
           "ccRecipients": [{"emailAddress": {"address": SAM}}], "isRead": True}
    svc = gmail_stub.FakeGmail({"g-s-1": gmail_stub.from_graph(msg, folder="SENT")})
    sent = gmail_backend.GmailBackend(GMAIL_ACCT, service=svc).get_sent(days_back=14)
    brief = _brief(last_inbound=ask, latest=ask, conversation_id="g-budget",
                   messages=[dict(_brief()["messages"][0], received=ask)])
    db = _gmail_db(tmp_path, [_row(id="response-gmail-intake", conversation_id="g-budget",
                                   date_identified=ask, thread_brief=brief)])
    cs.scrub_closures(open_entries=ledger.get_open_entries(db_path=db), outlook_sent=sent,
                      outlook_inbox=[], db_path=db)
    rec = ledger.get_entry("response-gmail-intake", db_path=db)["elsewhere"]
    assert rec["conversation_ids"] == ["g-plan"] and rec["count"] == 1


def test_a_gmail_rows_block_names_the_gmail_thread_read():
    row = dict(_gmail_row(), elsewhere=ledger.wrote_elsewhere(
        _gmail_row(), cs._gmail_sent_as_graph([_gmail_sent_row()]), {OWNER}))
    text = "\n".join(item_context.elsewhere_lines(row))
    assert "gmail_client.py get-thread" in text and "g-plan" in text and "get-conversation" not in text
    # The mail tick's Outlook reads take only rows with a conversation id.
    assert mail_privacy._elsewhere_convs([row], ledger) == {}
