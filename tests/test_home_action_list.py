"""The bot's side of the action list and the item's thread (docs/webchat.md,
The action list and the item's thread): an item's read names its
conversation, a row whose note or reply turn runs is marked Working, and a
row a send moved on but left open says what was sent and what still waits.
Made-up data only."""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "tests"))

import home_fixtures as F  # noqa: E402
import home_items as I  # noqa: E402
import home_screen as H  # noqa: E402


@pytest.fixture(autouse=True)
def no_deeper_module(monkeypatch):
    monkeypatch.setattr(I, "_deeper_mod", lambda: None)


def one_list(**more):
    src = F.sources()
    src.one_list = True
    for k, v in more.items():
        setattr(src, k, v)
    return src


def listed(src, ref):
    return next(x for x in H.build(src)["left"] if x["ref"] == ref)


def test_an_items_read_names_the_conversation_its_note_went_to():
    note = {"ref": "reply:response-r1", "key": "conv-r1", "lid": "response-r1", "conv": "conv-r1", "state": "answered",
            "asked": "When is the room free?", "said": "Thursday.", "at": F.at(12), "route": "#/main/t-note"}
    src = one_list(notes=[note])
    assert I.item(src, "reply:response-r1")["thread"] == {"channel": "main", "thread_key": "t-note"}
    assert "thread" not in I.item(one_list(), "reply:response-r1")       # none yet: opening starts none


def test_an_items_read_names_the_conversation_kept_for_it(monkeypatch):
    fe = SimpleNamespace(store=SimpleNamespace(channel=lambda cid: {"id": cid}), main_channel="main")
    monkeypatch.setattr(I, "conversation", lambda fe_, key: ("r2", "t40") if key == "conv-r2" else None)
    got = I.item(one_list(), "reply:response-r2", fe=fe)
    assert got["thread"] == {"channel": "r2", "thread_key": "t40"}


def test_a_row_whose_note_or_reply_turn_runs_is_marked_working():
    note = {"ref": "reply:response-r2", "key": "conv-r2", "lid": "response-r2", "conv": "conv-r2", "state": "working",
            "asked": "Is it signed?", "said": "", "at": F.at(13)}
    assert listed(one_list(notes=[note]), "reply:response-r2")["state"] == "working"
    assert "state" not in listed(one_list(notes=[dict(note, state="answered")]), "reply:response-r2")
    assert listed(one_list(turns={"response-r1": {"state": "writing"}}), "reply:response-r1")["state"] == "working"


def test_a_send_that_left_its_row_open_says_what_it_did_and_what_still_waits():
    src = one_list(sent=[{"rows": ["deadline-w1"], "at": F.at(11, 34)}])
    assert listed(src, "item:deadline-w1")["after"] == "Sent 11:34. Still open: due tomorrow."
    assert "after" not in listed(src, "reply:response-r2")               # a row no send named
    old = one_list(sent=[{"rows": ["deadline-w1"], "at": F.at(11, 34) - 3 * 86400}])
    assert "after" not in listed(old, "item:deadline-w1")                # a send days ago says nothing now
    yesterday = one_list(sent=[{"rows": ["task-s2"], "at": F.at(16, 5, -1)}])
    assert listed(yesterday, "item:task-s2")["after"].startswith("Sent ")
    assert "Still open: it needs more than an email." in listed(yesterday, "item:task-s2")["after"]


def _r1_since(at: float, **over):
    """one_list with the other side's last message on response-r1 at `at`."""
    src, came = one_list(**over), datetime.fromtimestamp(at, timezone.utc).isoformat()
    next(e for e in src.replies if e["id"] == "response-r1")["since"] = came
    src.rows["response-r1"]["date_identified"] = came
    src.briefing["today_top"].append({"ref": "response-r1", "title": "Seminar date", "reason": "It waits"})
    return src


def test_a_thread_he_answered_himself_leaves_home_until_they_write_again():
    """His own mail in the thread, before the ledger has read it: the reply
    item goes and the count with it, and the briefing's list does not bring
    its row back as a to-do. A newer message from them does."""
    his = {"rows": [], "conv": "conv-r1", "at": F.at(11)}

    def here(src):
        return sum(x.get("_lid") == "response-r1" for x in H.left(src))
    for on in (True, False):
        waits, gone = _r1_since(F.at(9), one_list=on), _r1_since(F.at(9), one_list=on, sent=[his])
        assert here(waits) == 1 and not [x for x in H.left(gone) if x.get("_lid") == "response-r1"]
        assert len(H.left(gone)) == len(H.left(waits)) - 1
        assert not any("after" in x for x in H.left(gone)), "no draft went out"
    assert here(_r1_since(F.at(12), sent=[his])) == 1, "they wrote again"
    for other in ({"conv": "conv-r2"}, {"conv": ""}, {"at": F.at(11, 0, -9)}):
        assert here(_r1_since(F.at(9, 0, -10), sent=[{**his, **other}])) == 1, other


def test_a_thread_he_answered_that_needs_more_than_a_reply_stays():
    """A deadline, a task or a form to sign on the thread is no reply: his
    answer does not end it."""
    src = one_list()
    src.replies = []
    src.briefing["today_top"].append({"ref": "response-r2", "title": "Data access form", "reason": "It waits"})
    src.sent = [{"rows": [], "conv": c, "at": src.now} for c in ("conv-w1", "conv-s2", "conv-r2")]
    src.rows["task-s2"].update(conversation_id="conv-s2", close_proposal=None)
    for lid in ("deadline-w1", "task-s2", "response-r2"):
        src.rows[lid]["date_identified"] = datetime.fromtimestamp(F.at(9, 0, -1), timezone.utc).isoformat()
        assert listed(src, f"item:{lid}"), lid


def test_sent_of_reads_the_sent_cards_and_their_rows():
    now = 1_800_000_000.0
    went = {"status": "consumed", "sent": True, "status_at": now - 60}
    confirms = {"d1": {**went, "rows": ["task-a1", "response-a2"]},
                "d2": {**went, "status": "live", "rows": ["task-b1"]},
                "d3": {**went, "status_at": now - 3 * 86400, "rows": ["task-c1"]},
                "d4": {**went, "rows": []}}
    assert I.sent_of(confirms, now) == [{"rows": ["task-a1", "response-a2"], "at": now - 60}]
    assert I.sent_of({}, now) == [] and I.sent_of(None, now) == []
    # The mail's own time counts, not when the bot found it.
    found = {**went, "rows": ["task-a1"]}
    assert I.sent_of({"d1": {**found, "sent_at": "2027-01-15T07:00:00Z"}}, now) \
        == [{"rows": ["task-a1"], "at": now - 3600}]
    assert I.sent_of({"d1": {**found, "sent_at": "2027-01-10T07:00:00Z"}}, now) == []
    assert I.sent_of({"d1": {**found, "sent_at": "soon"}}, now)[0]["at"] == now - 60


def test_a_finished_draft_with_no_sent_mark_is_not_sent():
    """A deleted draft, and one scheduled for later, is `consumed` too."""
    now = 1_800_000_000.0
    row = {"status": "consumed", "status_at": now - 60, "rows": ["task-a1"]}
    for entry in (row, {**row, "sent": False}, {**row, "sent": "yes"}):
        assert I.sent_of({"d1": entry}, now) == [], entry


def test_the_bot_wires_the_sent_drafts_into_home():
    import bot_source
    src = bot_source.text()
    assert "_home_of.hooks.sent = lambda: (_home_items_mod.sent_of(_load_draft_confirms())" in src
    assert "+ _scheduled_sends_mod.sent_rows())" in src
