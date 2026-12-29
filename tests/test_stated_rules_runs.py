"""A privacy rule the owner stated holds for what the scheduled runs make of
the mail where no local model works: the briefing, the alerts, the ledger
and the scheduling queue. Made-up mail, people and addresses only; the
detectors run as they are over a mailbox of the test."""
import contextlib
import io
import json
import types
from datetime import datetime, timedelta, timezone

import pytest

from test_keep_levels import COLLEAGUE, _write_cfg, _rules, env  # noqa: F401
from test_accounts_no_change import OWNER, _msg, world  # noqa: F401
import test_accounts_no_change as A
import test_keep_whole_text as W
from test_list_privacy import _main

import chat_alerts
import item_context as ic
import keep_gate
import ledger
import mail_gate
import mail_privacy as mp
import privacy_rules as pr
import remote_llm as rl

pp = A.pp
PAT = {"text": "Keep mail from Pat private.", "match": f"person:{COLLEAGUE}", "level": "local"}
PAT_FACTS = {**PAT, "level": "facts"}
APPLY = {"text": "Keep applicant mail private.", "match": "topic", "level": "local"}
LEE = "lee@example.edu"
MEET = "Can we meet next week about it? Would Tuesday or Wednesday afternoon work? Please confirm by Friday."
ASKED = f"I am seeking PhD positions in your lab. {MEET}"
GROUP = "all-hands@example.edu"


def _pat(mid="m-pat", **kw):
    return _msg(mid, "Urgent: PURPLE plan", f"PURPLE. {MEET}", frm=COLLEAGUE, name="Pat Doe",
                **{"minutes_ago": 60, **kw})


def _applicant(mid="m-app", **kw):
    return _msg(mid, "Urgent: prospective PhD student PURPLE", f"PURPLE. {ASKED}", frm="morgan@mail.example.net",
                name="Morgan Roe", **{"minutes_ago": 60, **kw})


def _lee(mid="m-lee", **kw):
    return _msg(mid, "Urgent: the GREEN plan", f"GREEN. {MEET}", frm=LEE, name="Lee Roe",
                **{"minutes_ago": 60, **kw})


KEPT = {"person": (PAT, _pat), "facts": (PAT_FACTS, _pat), "topic": (APPLY, _applicant)}


@pytest.fixture(params=["no model", "switch off"])
def runs(env, world, tmp_path, monkeypatch, request):  # noqa: F811
    """run(mode, *mail): the mode's own output and what a scheduled run may
    read of it."""
    if request.param == "no model":
        (env / rl.CONFIG_FILE).unlink()
    else:
        _write_cfg(env, mail="off")
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setattr(pp, "PROACTIVE_QUEUE_FILE", state / "queue.json")
    monkeypatch.setattr(pp, "sched_channel_configured", lambda chat=None: True)
    monkeypatch.setattr(pp, "enrich_with_attachment_hints", lambda *a, **k: None)
    monkeypatch.setitem(pp._ADDR_TO_GROUP, GROUP, "Everyone")
    for name, empty in (("load_seen_messages", set), ("load_seen_conversations", dict),
                        ("load_surfaced_responses", dict)):
        if hasattr(pp, name):
            monkeypatch.setattr(pp, name, lambda e=empty: e())
    monkeypatch.setattr(A, "SENT", [])
    mp._SEEN_CONVS.clear()

    def run(mode, *mail):
        monkeypatch.setattr(A, "INBOX", list(mail))
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            whole = pp.MODES[mode]()
            mp.sync_levels()
        return whole, ic.briefing_view(whole)
    run.queue = lambda: json.loads((state / "queue.json").read_text())
    return run


@pytest.mark.parametrize("rule", list(KEPT))
@pytest.mark.parametrize("mode", ["full-daily", "full-weekly", "intake-check", "priority-check", "scheduling-check"])
def test_no_run_hands_on_the_text_of_kept_mail(runs, monkeypatch, mode, rule):
    stated, kept = KEPT[rule]
    _rules(stated)
    old = {"minutes_ago": 60 * 24 * 6}
    _whole, lane = runs(mode, kept(), _lee(), kept("m-old", conv="c-old", **old), _lee("l-old", conv="l-old", **old))
    said = json.dumps(lane)
    if rule == "facts":
        said = said.replace("Urgent: PURPLE plan", "")       # the subject is a fact
    assert "PURPLE" not in said
    if mode != "intake-check":
        assert "GREEN" in said
    rows = _main(monkeypatch, "list", "--status", "open")
    said = json.dumps(rows)
    if rule == "facts":
        assert f"PURPLE. {MEET[:9]}" not in said
    else:
        assert "PURPLE" not in said and "Pat Doe" not in said and "Morgan" not in said
    assert "GREEN" in said
    # the owner's ledger names it, with one line in place of the text
    mine = json.dumps([r for r in ledger.get_open_entries() if r.get(keep_gate.ROW_KEY)])
    assert "PURPLE" in mine and "PURPLE. " not in mine and "open it in your mail app" in mine


@pytest.mark.parametrize("rule", ["person", "topic"])
@pytest.mark.parametrize("mode", ["full-daily", "full-weekly"])
def test_a_long_group_thread_is_as_private_as_its_most_private_message(runs, mode, rule):
    stated, kept = KEPT[rule]
    _rules(stated)
    to = {"toRecipients": [{"emailAddress": {"address": GROUP}}]}
    thread = [{**kept("m1", conv="c1", minutes_ago=90), **to}] + [
        {**_lee(f"m{n}", conv="c1", minutes_ago=90 - n), **to, "subject": "RE: PURPLE plan",
         "bodyPreview": "PURPLE as Pat said"} for n in (2, 3)]
    other = [{**_lee(f"o{n}", conv="c2"), **to} for n in range(3)]
    whole, lane = runs(mode, *thread, *other)
    level = {t["conversation_id"]: t.get("keep_level") for t in whole["noisy_group_threads"]}
    assert level == {"c1": "local", "c2": None}
    said = json.dumps(lane)
    assert "PURPLE" not in said and "GREEN" in json.dumps(lane["noisy_group_threads"])


@pytest.mark.parametrize("found_by", ["a run", "a read"])
def test_a_thread_stays_private_when_the_kept_message_is_no_longer_listed(runs, monkeypatch, found_by):
    """A run and a read store what they find, so a run that lists only a
    colleague's later message knows the thread."""
    _rules(PAT)
    hers = _pat("m1", conv="c1", minutes_ago=300)
    reply = _lee("m2", conv="c1", minutes_ago=30)
    if found_by == "a run":
        runs("intake-check", hers)
    else:
        box = W.Mailbox(*({**m, "body": {"contentType": "text", "content": m["bodyPreview"]}} for m in (hers, reply)))
        monkeypatch.setattr(mp, "_default_graph", lambda: box)
        printed = json.dumps({"id": "m2", "conversation_id": "c1", "from": f"Lee <{LEE}>", "subject": "x",
                              "received": reply["receivedDateTime"], "body": "GREEN"}) + "\n"
        said, _err = mp.release_filter("graph_actions", "get-message", ["get-message", "--message-id", "m2"],
                                       W.CHAT, printed)
        assert "GREEN" not in said
    _whole, lane = runs("full-daily", reply)
    assert "GREEN" not in json.dumps(lane) and "GREEN" not in json.dumps(_main(monkeypatch, "list", "--status", "open"))


@pytest.mark.parametrize("rule", ["person", "topic"])
@pytest.mark.parametrize("mode", ["intake-check", "scheduling-check"])
def test_a_kept_scheduling_request_gets_a_row_and_no_turn(runs, monkeypatch, mode, rule):
    stated, kept = KEPT[rule]
    _rules(stated)
    monkeypatch.setattr(pp, "detect_needs_response", lambda *a, **k: [])    # intake's first pass has its own test
    whole, lane = runs(mode, kept(), _lee())
    assert [r["message_id"] for r in runs.queue()] == ["m-lee"]
    assert {r["message_id"] for r in whole["scheduling_requests"]} == {"m-pat" if rule == "person" else "m-app", "m-lee"}
    assert "PURPLE" not in json.dumps(lane)
    rows = {r["source_message_id"]: r for r in ledger.get_open_entries()}
    assert rows["m-pat" if rule == "person" else "m-app"][keep_gate.ROW_KEY] == "local"


def test_with_no_stated_rule_the_runs_change_nothing(runs, monkeypatch):
    _rules()
    gate = pp._mail_gate([_pat()], "intake-check")
    items = [{"message_id": "m-pat", "body_preview": "PURPLE"}]
    assert gate.levels is None and gate.items(items) is items and gate.strip(items) is items
    with monkeypatch.context() as m:
        m.setattr(mp, "load_index", lambda *a, **k: pytest.fail("no record is read for it"))
        mail_gate.Gate([_pat()], label="x")
    _whole, lane = runs("scheduling-check", _pat())
    assert "PURPLE" in json.dumps(lane) and [r["message_id"] for r in runs.queue()] == ["m-pat"]


@pytest.mark.parametrize("rule", ["person", "facts"])
def test_an_alert_on_kept_mail_is_one_neutral_line_and_the_next_still_comes(runs, monkeypatch, rule):
    _rules(KEPT[rule][0])
    posts = []
    monkeypatch.setattr(chat_alerts, "post_to_chat", lambda ch, text, *a, **k: posts.append(text))
    monkeypatch.setattr(chat_alerts, "scheduling_channel_key", lambda: "sched")
    _whole, lane = runs("priority-check", _pat(), _lee())
    chat_alerts.notify_priority_emails(lane["priority_emails"])
    assert len(posts) == 2 and "PURPLE. " not in posts[0] and "kept" in posts[0].lower() and "GREEN" in posts[1]
