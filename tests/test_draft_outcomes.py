"""How each draft ends, by who asked for it (preprocessor/draft_outcomes.py).

What must hold: a draft's source is the run that made it (a scheduled
lane's or the proactive scheduler's is one nobody asked for, a chat turn's
is asked for, a briefing run's own record splits its plan from its reply
queue); its outcome is its send line when there is one, else its last
card's settled line, else live (open) or retired with no send once the send
record runs (dropped); the row it answers gives the categories; the report
and its text carry counts only, no address, name or subject; and the edit
measure reads the send record on every path and the A/B on the button's.
All values are made up.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "preprocessor"))
os.environ.setdefault("EA_DIR", tempfile.mkdtemp(prefix="ea-test-draft-outcomes-"))

import draft_gate  # noqa: E402
import draft_outcomes as do  # noqa: E402
import pytest  # noqa: E402
import send_record as sr  # noqa: E402

INSIDE = "example.edu"
SECRETS = ("pat.lee@example.edu", "sam.ray@vendor.test", "Pat Lee", "Budget review")


def _ts(day: int, hour: int = 9) -> float:
    return datetime(2026, 3, day, hour, tzinfo=timezone.utc).timestamp()


def _iso(day: int, hour: int = 9) -> str:
    return datetime(2026, 3, day, hour, tzinfo=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _inside(addr: str) -> bool:
    return addr.endswith("@" + INSIDE)


@pytest.fixture(autouse=True)
def _institution(monkeypatch):
    """The owner's institution is example.edu (draft_gate rule 7's sender)."""
    monkeypatch.setattr(draft_gate, "_inside", _inside)


def test_a_settled_line_says_how_the_card_ended():
    assert do.line_kind(":white_check_mark: Sent.") == "button"
    assert do.line_kind(":incoming_envelope: Sent from Outlook.") == "mail_program"
    assert do.line_kind(":incoming_envelope: Sent from Gmail.") == "mail_program"
    assert do.line_kind(":incoming_envelope: Done. You sent it yourself. Closed: x") == "told"
    assert do.line_kind(":incoming_envelope: Marked as sent by us") == "told"
    assert do.line_kind(":pencil2: Revised. The new Send card for it is below.") == "revised"
    assert do.line_kind(":wastebasket: Deleted in Outlook; not sent.") == "deleted"
    assert do.line_kind(":no_entry_sign: Send cancelled. Draft kept in Outlook.") == "cancelled"
    assert do.line_kind(":white_check_mark: Handled. Draft deleted.") == "handled"
    assert do.line_kind(":white_check_mark: No reply needed. The draft is deleted.") == "handled"
    assert do.line_kind("") == "" and do.line_kind("Something else") == ""


def test_the_outcome_is_the_send_line_then_the_last_card():
    live = {"status": "live", "posted_at": _ts(2), "line": ""}
    revised = {"status": "retired", "posted_at": _ts(2), "line": ":pencil2: Revised. New card."}
    cancelled = {"status": "retired", "posted_at": _ts(3), "line": ":no_entry_sign: Send cancelled."}
    quiet = {"status": "retired", "posted_at": _ts(4), "line": ""}
    assert do.outcome_of([live], "mail_program", None) == ("sent", "mail_program")
    assert do.outcome_of([revised, cancelled], "", None) == ("dropped", "cancelled")
    assert do.outcome_of([revised, live], "", None) == ("open", "live")
    # retired with no word on it: dropped once the send record runs, else unknown
    assert do.outcome_of([quiet], "", _ts(3)) == ("dropped", "retired")
    assert do.outcome_of([quiet], "", _ts(5)) == ("unknown", "")
    assert do.outcome_of([quiet], "", None) == ("unknown", "")


def test_the_source_is_the_run_that_made_the_draft():
    runs = do._run_kinds([
        {"run_id": "cron-morning-briefing-1", "draft_ids": {"plan": ["d1"], "queue": ["d2"]}},
        {"run_id": "cron-afternoon-catchup-2", "drafts": 2, "backlog": {"drafted": 2}},
        {"run_id": "cron-morning-briefing-3", "drafts": 2, "backlog": {"drafted": 1}},
        {"run_id": "cron-morning-briefing-4", "drafts": 1, "backlog": {"drafted": 0}},
    ])
    assert do.source_of("cron-morning-briefing-1", "d1", runs) == "sweep"
    assert do.source_of("cron-morning-briefing-1", "d2", runs) == "queue"
    assert do.source_of("cron-afternoon-catchup-2", "dx", runs) == "queue"
    assert do.source_of("cron-morning-briefing-3", "dx", runs) == "sweep_or_queue"
    assert do.source_of("cron-morning-briefing-4", "dx", runs) == "sweep"
    # a Claude lane run keeps no record: its drafts count as the sweep's
    assert do.source_of("cron-morning-briefing-9", "dx", runs) == "sweep"
    assert do.source_of("proactive-abc", "dx", runs) == "proactive"
    assert do.source_of("19af3c2b1d0-a1b2c3", "dx", runs) == "asked"
    assert do.source_of("", "dx", runs) == "unattributed"


def _world():
    """Four drafts with cards: two nobody asked for (one dropped, one
    sent), one asked for, one with no run on record."""
    cards = [
        {"draft_id": "d-sweep", "conversation_id": "c1", "posted_at": _ts(2, 10), "status": "retired",
         "line": ":white_check_mark: Handled. Draft deleted."},
        {"draft_id": "d-queue", "conversation_id": "c2", "posted_at": _ts(3, 10), "status": "retired",
         "line": ":incoming_envelope: Sent from Outlook."},
        {"draft_id": "d-asked", "conversation_id": "c3", "posted_at": _ts(4, 10), "status": "retired",
         "line": ":white_check_mark: Sent."},
        {"draft_id": "d-none", "conversation_id": "c4", "posted_at": _ts(5, 10), "status": "live", "line": ""},
    ]
    journal = [
        {"action": "created", "draft_id": "d-sweep", "run_id": "cron-morning-briefing-1", "ts": _iso(2, 10),
         "ledger_ids": ["r1"]},
        {"action": "created", "draft_id": "d-queue", "run_id": "cron-morning-briefing-2", "ts": _iso(3, 10)},
        {"action": "created", "draft_id": "d-asked", "run_id": "19af3c2b1d0-a1b2c3", "ts": _iso(4, 10)},
    ]
    runs = [{"run_id": "cron-morning-briefing-1", "draft_ids": {"plan": ["d-sweep"], "queue": []}},
            {"run_id": "cron-morning-briefing-2", "draft_ids": {"plan": [], "queue": ["d-queue"]}}]
    rows = [
        {"id": "r1", "type": "response_needed", "from_email": SECRETS[0], "conversation_id": "c1",
         "created_at": _iso(1), "thread_brief": {"state": "needs-reply", "needs_reply": True,
                                                  "ask": "Asks for the " + SECRETS[3],
                                                  "last_inbound": _iso(1, 18), "scheduling": "none"},
         "reply_queue": {}},
        {"id": "r2", "type": "scheduling", "from_email": SECRETS[1], "conversation_id": "c2",
         "created_at": _iso(1), "thread_brief": {"state": "scheduling", "needs_reply": True, "ask": "A time",
                                                  "last_inbound": _iso(1, 8), "scheduling": "request"},
         "reply_queue": {}},
        {"id": "r3", "type": "task", "from_email": SECRETS[0], "conversation_id": "c3",
         "created_at": _iso(1), "thread_brief": {}, "reply_queue": {}},
    ]
    sent_to = {SECRETS[0]: [_iso(1, 7)]}
    return dict(cards=cards, journal=journal, runs=runs, rows=rows, sent_to=sent_to,
                vips={"vendor.test"})


def test_collect_joins_each_draft_to_its_run_its_outcome_and_its_row():
    recs = {r["source"]: r for r in do.collect(**_world())}
    sweep, queue, asked, none = recs["sweep"], recs["queue"], recs["asked"], recs["unattributed"]
    assert (sweep["unasked"], sweep["outcome"], sweep["how"]) == (True, "dropped", "handled")
    assert sweep["type"] == "response_needed" and sweep["sender"] == "inside"
    assert sweep["contact"] == "known" and sweep["vip"] == "not VIP"
    assert sweep["age"] == "under 1 day" and sweep["ask"] == "asks for a reply"
    assert sweep["record"] == "needs-reply" and sweep["kind"] == "reply"
    assert sweep["category"] == "inside reply" and queue["category"] == "outside meeting"
    assert (queue["unasked"], queue["outcome"]) == (True, "sent")
    assert queue["sender"] == "outside" and queue["vip"] == "VIP" and queue["contact"] == "first contact"
    assert queue["age"] == "1 to 2 days" and queue["kind"] == "meeting"
    assert (asked["unasked"], asked["outcome"], asked["how"]) == (False, "sent", "button")
    assert asked["ask"] == "unknown" and asked["kind"] == "reply"
    assert (none["unasked"], none["outcome"], none["type"]) == (None, "open", "no row")
    assert all(r["week"] == "2026-W10" for r in recs.values())


def test_a_send_line_settles_a_draft_its_card_does_not():
    w = _world()
    w["sends"] = [{"card": sr.card_id("d-none"), "path": "told", "sent_at": _iso(6)}]
    recs = {r["source"]: r for r in do.collect(**w)}
    assert (recs["unattributed"]["outcome"], recs["unattributed"]["how"]) == ("sent", "told")


def test_the_report_counts_and_its_text_names_nothing():
    rep = do.report(do.collect(**_world()))
    assert rep["unasked"]["drafts"] == 2 and rep["unasked"]["dropped"] == 1
    assert rep["unasked"]["drop_rate"] == 0.5
    assert rep["by_source"]["asked"]["sent"] == 1
    assert rep["by"]["sender"]["inside"]["unasked"]["dropped"] == 1
    assert rep["by"]["sender"]["inside"]["asked"]["sent"] == 1
    text = do.render(rep) + json.dumps(rep)
    assert "@" not in text
    for secret in SECRETS:
        assert secret not in text and secret.split("@")[0] not in text
    assert "morning sweep" in text and "reply queue" in text
    # rule 7's table: one inside reply dropped of one settled is under the
    # thresholds' minimum, so they pick nothing; the held set is shown
    assert rep["rule"]["categories"]["inside reply"]["dropped"] == 1
    assert rep["rule"]["picked"] == [] and rep["rule"]["held"] == ["inside reply"]
    assert "They differ" in text


def test_the_thresholds_pick_a_category_dropped_more_than_half_over_enough_drafts():
    pick = draft_gate.unasked_picks
    assert pick({("inside", "reply"): (5, 8), ("outside", "reply"): (1, 6),
                 ("inside", "meeting"): (0, 6)}) == {("inside", "reply")}
    assert pick({("inside", "reply"): (3, 6)}) == set()          # half is not more than half
    assert pick({("inside", "reply"): (5, 5)}) == set()          # too few settled


def test_edits_read_the_send_record_and_the_button_record():
    lines = [sr.line_for("d1", provider="outlook", path="button", sent_at=_ts(5),
                         held=sr.hold("one two three"), sent_text="one two three"),
             sr.line_for("d2", provider="outlook", path="mail_program", sent_at=_ts(6),
                         held=sr.hold("one two three"), sent_text="one two four five"),
             sr.line_for("d3", provider="outlook", path="told", sent_at=_ts(6))]
    ab = [{"outcome": "sent", "edit_ratio": 0.0, "unchanged": True, "revisions": 0, "ts": _iso(1)},
          {"outcome": "sent", "edit_ratio": 0.4, "unchanged": False, "revisions": 1, "ts": _iso(2)},
          {"outcome": "cancelled", "revisions": 0, "ts": _iso(3)}]
    ed = do.edits(lines, ab)
    assert ed["sends"] == 3 and ed["measured"] == 2 and ed["edited"] == 1
    assert ed["edited_by_path"]["mail_program"] == [1, 1] and ed["median_words_changed"] == 3
    assert ed["days"] == 2
    assert ed["button_ab"] == {"sends": 2, "unchanged": 1, "changed_after_revision": 1,
                               "changed_without_revision": 0, "median_edit_ratio": 0.4,
                               "first": "2026-03-01T09:00:00+00:00", "last": "2026-03-02T09:00:00+00:00"}
    text = do.render_edits(ed)
    assert "Thin:" in text and "3 sends" in text
    assert "Edits before sending: the send record holds no send yet." in do.render_edits(do.edits([]))


def test_cards_come_from_the_registry_with_the_web_chats_settled_line(tmp_path):
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    value = {"draft_id": "d-1", "conversation_id": "c-1", "thread_ts": "t1"}
    registry = {
        "dm|w10": {"kind": "send", "channel": "dm", "msg_id": "w10", "posted_at": _ts(2), "status": "retired",
                   "actions": {"approve_send": {"value": value}, "cancel_send": {"value": value}}},
        "dm|w11": {"kind": "close", "channel": "dm", "msg_id": "w11", "posted_at": _ts(2), "status": "live",
                   "actions": {}},
    }
    reg = priv / "chat-cards.json"
    reg.write_text(json.dumps(registry))
    reg.chmod(0o600)
    store = priv / "webchat.sqlite"
    conn = sqlite3.connect(store)
    conn.execute("CREATE TABLE messages (channel TEXT, id TEXT, kind TEXT, text TEXT)")
    conn.execute("INSERT INTO messages VALUES ('dm', 'w10', 'status', ':no_entry_sign: Send cancelled.\nmore')")
    conn.commit()
    conn.close()
    got = do.load_cards(reg, store)
    assert got == [{"draft_id": "d-1", "conversation_id": "c-1", "posted_at": _ts(2), "status": "retired",
                    "line": ":no_entry_sign: Send cancelled."}]
    # no web chat store: the registry alone
    assert do.load_cards(reg, priv / "absent.sqlite")[0]["line"] == ""


def test_the_weekly_line_counts_last_weeks_drafts_nobody_asked_for():
    recs = do.collect(**_world())
    w = do.week_count(recs, "2026-W10")
    assert w == {"week": "2026-W10", "made": 2, "sent": 1, "dropped": 1, "open": 0, "unknown": 0,
                 "drop_rate": 0.5}
    assert do.sentence(w) == "Last week Tacitus made 2 drafts you did not ask for. You sent 1 and dropped 1."
    assert do.sentence(dict(w, made=1, sent=0, dropped=0, open=1)) == \
        "Last week Tacitus made 1 draft you did not ask for. 1 still waits."
    assert do.sentence(do.week_count(recs, "2026-W11")) == ""
    assert "—" not in do.sentence(w)


def test_the_backtest_replays_rule_7_on_the_drafts_nobody_asked_for():
    w = _world()
    # the proactive scheduler's reply inside the institution: rule 7 is a
    # scheduled lane's rule, so it is still made
    w["cards"].append({"draft_id": "d-pro", "conversation_id": "c1", "posted_at": _ts(5, 11),
                       "status": "retired", "line": ":incoming_envelope: Sent from Outlook."})
    w["journal"].append({"action": "created", "draft_id": "d-pro", "run_id": "proactive-1",
                         "ts": _iso(5, 11), "ledger_ids": ["r1"]})
    bt = do.backtest(do.collect(**w))
    assert (bt["all"]["drafts"], bt["held"]["drafts"], bt["made"]["drafts"]) == (3, 1, 2)
    assert bt["held"]["dropped"] == 1 and bt["held"]["sent"] == 0       # saved work, no lost help
    assert bt["made"]["sent"] == 2 and bt["made"]["drop_rate"] == 0.0
    assert bt["by_source"]["sweep"]["held"]["drafts"] == 1
    assert bt["by_source"]["proactive"]["made"]["drafts"] == 1
    text = do.render_backtest(bt)
    assert "Saved work (he dropped it): 1. Lost help (he sent it): 0." in text
    assert "Of the drops, 1 of 1 (100%) are not made; of the sends, 0 of 2 (0%)." in text
    for secret in SECRETS:
        assert secret not in text
    # with nothing held, every draft is made as before
    assert do.backtest(do.collect(**w), held=frozenset())["held"]["drafts"] == 0
