"""mail_privacy: the record validator, the keep-from-Anthropic label, one pass over
injected Graph data with a fake model, the mediator's release note, the
calendar shim and the reduced briefing. Nothing here reaches the network
or the real private dir."""
import json
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preprocessor"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import owner_trust  # noqa: E402
import remote_llm as rl  # noqa: E402
import mail_privacy as mp  # noqa: E402
from owner_answer import ask_once  # noqa: E402

NOW = datetime(2026, 10, 9, 16, 0, tzinfo=timezone.utc)
GOOD = {"sensitivity": "normal", "confidential_kind": "none", "needs_reply": True,
        "ask": "Pick a time.", "deadline": "2026-10-30", "deadline_text": "by Oct 30",
        "scheduling": "request", "offered_times": ["2026-10-20T14:00:00"],
        "people": [{"name": "Pat", "role": "student"}], "tone": [], "state": "scheduling",
        "domain": "teaching", "summary": "Pat asks for a meeting."}


@pytest.fixture
def priv(tmp_path, monkeypatch):
    d = tmp_path / "private"
    d.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(d))
    ea = tmp_path / "ea"
    (ea / "config").mkdir(parents=True)
    (ea / "config" / "user-profile.json").write_text(json.dumps({"email": "owner@example.edu"}))
    monkeypatch.setenv("EA_DIR", str(ea))
    monkeypatch.setattr(rl, "_owner", lambda: True)
    monkeypatch.setattr(rl, "_breaker", lambda *a: None)
    monkeypatch.setattr(mp, "_user_addresses", lambda: {"owner@example.edu"})
    monkeypatch.setattr(mp, "_profile_line", lambda: "The user is a professor.")
    mp._INDEX_CACHE.update(mtime=None, index=None)
    cfg = {"endpoint": "https://llm.example.edu/v1", "model": "m-1", "mail": "shadow",
           "scheduling": "off", "shadow_until": "2099-01-01",
           "keep_from_anthropic": {"domains": ["mil"], "addresses": [], "admissions": True}}
    owner_trust.write_owner_file(d / rl.CONFIG_FILE, json.dumps(cfg).encode(), mode=0o600)
    return d


def _msg(i, frm="pat@example.edu", cc=(), subject="Meeting", cid=None, received=None):
    return {"id": f"AAMk{'x' * 40}{i}", "conversationId": cid or f"conv{i}",
            "receivedDateTime": received or f"2026-10-09T1{i % 10}:00:00Z",
            "subject": subject, "hasAttachments": False, "isDraft": False,
            "parentFolderId": "f-sent" if frm == "owner@example.edu" else "f-inbox",
            "from": {"emailAddress": {"name": "P", "address": frm}},
            "toRecipients": [{"emailAddress": {"address": "owner@example.edu"}}],
            "ccRecipients": [{"emailAddress": {"address": a}} for a in cc]}

def _unified_outlook(verb, m):
    """What mail_actions prints for an Outlook read of Graph message `m`:
    the graph_actions verb's shape, then mail_actions._shape."""
    import mail_actions
    row = {"id": m["id"], "subject": m.get("subject"),
           "from": m["from"]["emailAddress"]["address"],
           "received": m.get("receivedDateTime", ""), "conversation_id": m.get("conversationId", ""),
           "preview": m.get("bodyPreview", "")}
    if verb == "search":
        return mail_actions._shape("search", "outlook", [row])[0]
    full = dict(row, **{"from": m["from"]["emailAddress"],
                        "body": (m.get("body") or {}).get("content", ""),
                        "body_type": (m.get("body") or {}).get("contentType", "")})
    return mail_actions._shape(verb, "outlook", full)



class FakeGraph:
    MAIL_FIELDS = "id"

    def __init__(self, msgs, body="Could we meet next week? Tue at 2 works."):
        self.msgs, self.body, self.fetched = msgs, body, []

    def graph_get_all(self, endpoint, params=None):
        return [m for m in self.msgs if "sentitems" not in endpoint or m["parentFolderId"] == "f-sent"]

    def get_folder(self, name):
        assert name == "sentitems"
        return {"id": "f-sent"}

    def get_message_full(self, mid):
        self.fetched.append(mid)
        return {"body": {"contentType": "text", "content": self.body}}


def _chat(result=GOOD, calls=None):
    def fn(messages, **kw):
        if calls is not None:
            calls.append(messages)
        return dict(result), {"latency_ms": 1200}
    return fn


def test_validate_turns_a_dated_reminder_into_a_todo():
    """'Your recommendation is due in two days' filed as fyi carries a
    deadline the lanes never tracked; the repair makes it a todo. A dated
    fyi with no due words (a seminar announcement) stays fyi."""
    rec = mp.validate({"state": "fyi", "deadline": "2026-10-07", "deadline_text": "due in two days",
                       "summary": "A nudge."})
    assert rec["state"] == "todo" and rec["deadline"] == "2026-10-07"
    rec = mp.validate({"state": "fyi", "deadline": "2026-10-07", "deadline_text": "", "ask": "",
                       "summary": "Seminar on October 7."})
    assert rec["state"] == "fyi"
    rec = mp.validate({"state": "fyi", "deadline": "", "deadline_text": "overdue"})
    assert rec["state"] == "fyi"


def _kept_rec(i, *, conv, received, state="todo", needs_reply=True, deadline="", ask="Submit it.",
              own=False, kept="never-send domain journal.example.org", frm="notices@journal.example.org",
              subject="Communication regarding Manuscript ID JRNL-26-7385"):
    rec = {"key": f"k{i}", "id": f"m{i}", "conversation_id": conv, "received": received, "from": frm,
           "subject": subject, "status": "ok", "keep_from_anthropic": kept,
           "result": {"state": state, "needs_reply": needs_reply, "ask": ask, "deadline": deadline,
                      "deadline_text": "a few days overdue" if deadline else "", "scheduling": "none",
                      "summary": "Pat Lee asks for the recommendation."}}
    if own:
        rec["own"] = True
        rec["from"] = "owner@example.edu"
    return rec


def _index(recs):
    by_conv = {}
    for r in recs:
        by_conv.setdefault(r["conversation_id"], []).append(r)
    return {"by_key": {r["key"]: r for r in recs}, "by_id": {r["id"]: r for r in recs}, "by_conv": by_conv}


def test_kept_row_plan_creates_folds_nudges_and_closes_from_the_records():
    now = datetime(2026, 10, 14, 20, 0, tzinfo=timezone.utc)
    user = {"owner@example.edu"}
    # A kept todo with a deadline in a thread no row covers: a deadline row.
    nudge = _kept_rec(1, conv="c-oct13", received="2026-10-13T12:04:31Z", deadline="2026-10-15")
    plan = mp.kept_row_plan(_index([nudge]), [], user=user, now=now)
    assert plan["update"] == [] and plan["close"] == []
    [row] = plan["create"]
    assert row["id"] == "kept-c-oct13" and row["type"] == "deadline" and row["deadline"] == "2026-10-15"
    assert row["description"].startswith("Communication regarding Manuscript")
    assert "Pat Lee asks" in row["notes"] and "Ask: Submit it." in row["notes"]
    assert row["metadata"]["kept_from_frontier"].startswith("never-send") and row["conversation_id"] == "c-oct13"
    # Typed by state: an undated todo is a task, a plain ask a response row,
    # a meeting a scheduling row; FYI and the user's own mail make nothing.
    kinds = {}
    for state, needs, dl, sched in (("todo", False, "", "none"), ("needs-reply", True, "", "none"),
                                    ("scheduling", True, "", "propose"), ("fyi", False, "", "none")):
        r = _kept_rec(9, conv=f"c-{state}", received="2026-10-13T13:00:00Z", state=state, needs_reply=needs,
                      deadline=dl)
        r["result"]["scheduling"] = sched
        p = mp.kept_row_plan(_index([r]), [], user=user, now=now)
        kinds[state] = p["create"][0]["type"] if p["create"] else None
    assert kinds == {"todo": "task", "needs-reply": "response_needed", "scheduling": "scheduling", "fyi": None}
    own = _kept_rec(3, conv="c-own", received="2026-10-13T13:00:00Z", own=True)
    assert mp.kept_row_plan(_index([own]), [], user=user, now=now)["create"] == []
    # an applicant's inquiry, kept by the admissions rule, is the admissions filter's
    applicant = _kept_rec(8, conv="c-app", received="2026-10-13T13:00:00Z", kept="admissions",
                          frm="student@example.edu", subject="Prospective PhD student for Fall 2027")
    assert mp.kept_row_plan(_index([applicant]), [], user=user, now=now)["create"] == []
    # A thread a row already tracks (the user's own hand-made row) is left alone.
    rows = [{"id": "ijrr-ae-rec", "status": "open", "conversation_id": "c-oct13", "source_message_id": "",
             "from_email": "", "description": "Journal recommendation", "deadline": "2026-10-07", "metadata": {}}]
    assert mp.kept_row_plan(_index([nudge]), rows, user=user, now=now) == {"create": [], "update": [], "close": []}
    # The same sender nudging again under the same subject, in a new
    # conversation, folds onto the open kept row instead of a second row.
    again = _kept_rec(4, conv="c-oct20", received="2026-10-20T09:00:00Z", deadline="2026-10-22")
    open_row = {"id": "kept-c-oct13", "status": "open", "conversation_id": "c-oct13", "source_message_id": "m1",
                "from_email": nudge["from"], "description": nudge["subject"], "deadline": "2026-10-15",
                "metadata": {"kept_received": "2026-10-13T12:04:31Z"}}
    plan = mp.kept_row_plan(_index([nudge, again]), [open_row], user=user,
                            now=datetime(2026, 10, 21, tzinfo=timezone.utc))
    assert plan["create"] == [] and len(plan["update"]) == 1
    rid, fields = plan["update"][0]
    assert rid == "kept-c-oct13" and fields["deadline"] == "2026-10-22" and "nudged again" in fields["last_action"]
    # Closure from the records: the user's own reply in the thread, or a
    # later inbound message that asks nothing.
    reply = _kept_rec(5, conv="c-oct13", received="2026-10-14T08:00:00Z", own=True)
    plan = mp.kept_row_plan(_index([nudge, reply]), [open_row], user=user, now=now)
    assert plan["close"] == [("kept-c-oct13", "the user replied in the thread on 2026-10-14",
                              "user_wrote_in_thread", "2026-10-14T08:00:00Z")]
    moved = _kept_rec(6, conv="c-oct13", received="2026-10-14T09:00:00Z", state="fyi", needs_reply=False, ask="")
    plan = mp.kept_row_plan(_index([nudge, moved]), [open_row], user=user, now=now)
    assert len(plan["close"]) == 1 and "asks nothing" in plan["close"][0][1]
    # Outside the window, nothing is created; a meeting notice whose date
    # has passed is over, not owed (a dated task past due still is).
    old = _kept_rec(7, conv="c-old", received="2026-09-01T12:00:00Z", deadline="2026-09-05")
    assert mp.kept_row_plan(_index([old]), [], user=user, now=now)["create"] == []
    past_meeting = _kept_rec(10, conv="c-mtg", received="2026-10-05T12:00:00Z", state="scheduling",
                             deadline="2026-10-06", kept="listed domain mil", frm="someone@army.mil",
                             subject="Invitation: CRADA call")
    past_meeting["result"]["scheduling"] = "propose"
    assert mp.kept_row_plan(_index([past_meeting]), [], user=user, now=now)["create"] == []
    late_task = _kept_rec(11, conv="c-late", received="2026-10-05T12:00:00Z", deadline="2026-10-07")
    assert mp.kept_row_plan(_index([late_task]), [], user=user, now=now)["create"][0]["type"] == "deadline"


def test_sync_kept_rows_applies_the_plan_through_the_seam():
    now = datetime(2026, 10, 14, 20, 0, tzinfo=timezone.utc)
    nudge = _kept_rec(1, conv="c-oct13", received="2026-10-13T12:04:31Z", deadline="2026-10-15")
    calls = []
    out = mp.sync_kept_rows(now=now, index=_index([nudge]), rows=[], user={"owner@example.edu"},
                            write=lambda verb, rid, fields: calls.append((verb, rid, fields["type"])))
    assert calls == [("create", "kept-c-oct13", "deadline")] and out["created"] == ["kept-c-oct13"]


def test_validate_coerces_every_field():
    rec = mp.validate({"sensitivity": "secret", "confidential_kind": "health",
                       "deadline": "next week", "tone": ["distress", "angry"],
                       "state": "later", "people": [{"name": " A "}, "junk"], "summary": 5})
    assert rec["sensitivity"] == "normal" and rec["confidential_kind"] == "none"
    assert rec["deadline"] == "" and rec["tone"] == ["distress"]
    assert rec["state"] == "fyi" and rec["people"] == [{"name": "A", "role": ""}]
    assert rec["summary"] == ""
    assert mp.validate({"sensitivity": "confidential"})["confidential_kind"] == "other"


def test_keep_reason_checks_every_participant_and_admissions(priv):
    cfg = rl.config()
    text = "Could we meet?"
    assert mp.keep_reason(_msg(1, cc=["admin@army.mil"]), text, cfg) == "listed domain mil"
    applicant = _msg(2, frm="someone@gmail.com", subject="Prospective PhD student")
    text = ("Dear Professor, I am applying to the PhD program and would like to join "
            "your lab. My GPA is 3.9 and my CV is attached. Are you accepting students?")
    assert mp.keep_reason(applicant, text, cfg) == "admissions"
    assert mp.keep_reason(_msg(3), text, cfg) == ""  # an internal sender is never an applicant


def test_tick_extracts_everything_labels_kept_and_skips_own_mail(priv):
    msgs = [_msg(1), _msg(2, cc=["someone@navy.mil"]), _msg(3, frm="owner@example.edu")]
    graph, calls = FakeGraph(msgs), []
    res = mp.tick(graph=graph, chat=_chat(calls=calls), now=NOW)
    assert res["ok"] == 2 and res["kept"] == 1 and res["skipped"] == 1
    assert len(calls) == 2 and len(graph.fetched) == 2  # the listed one goes to the model too
    recs = {r["conversation_id"]: r for r in rl.read(mp.EXTRACTIONS)}
    assert recs["conv2"]["keep_from_frontier"] == "listed domain mil" and recs["conv2"]["keep_level"] == "local"
    assert recs["conv1"]["keep_from_frontier"] == "" and recs["conv1"]["keep_level"] == "full"
    again = mp.tick(graph=graph, chat=_chat(), now=NOW)
    assert again["ok"] == 0 and again["skipped"] == 3


def test_redo_withheld_extracts_what_an_older_version_held_back(priv):
    msg = _msg(4, cc=["user@army.mil"])
    old = dict(mp._base_record(msg), status="withheld", reason="never-send domain mil")
    rl.append(mp.EXTRACTIONS, old)
    st = mp.load_state()
    st["seen"][old["key"]] = old["ts"]
    st["last_tick"] = "2026-10-09T15:00:00Z"
    mp.save_state(st)
    res = mp.redo_withheld(graph=FakeGraph([msg]), chat=_chat())
    assert res["redone"] == 1 and res["ok"] == 1
    mp._INDEX_CACHE.update(mtime=None, index=None)
    rec = mp.load_index()["by_key"][old["key"]]
    assert rec["status"] == "ok" and rec["keep_from_frontier"] == "listed domain mil"


def test_tick_is_a_noop_with_the_switch_off(priv):
    owner_trust.write_owner_file(priv / rl.CONFIG_FILE, b'{"mail": "off"}', mode=0o600)
    assert mp.tick(graph=FakeGraph([_msg(1)]), chat=_chat()) == {"skipped": "mail switch is off"}


def _fails(error, only=None, asked=None):
    """A model whose every call raises `error`, or only the calls whose
    text holds `only`; `asked` collects each call's text."""
    def fn(messages, **kw):
        text = messages[-1]["content"]
        if asked is not None:
            asked.append(text)
        if only is None or only in text:
            raise error
        return dict(GOOD), {"latency_ms": 1200}
    return fn


REFUSED = rl.RemoteLLMError("request failed: <urlopen error [Errno 111] Connection refused>")
TIMED_OUT = rl.RemoteLLMError("request failed: timed out")
SWITCHED_OFF = rl.RemoteLLMError("request failed: <urlopen error [Errno 110] Connection timed out>")
BAD_GATEWAY = rl.RemoteLLMError("HTTP 502: no answer from the backend")


@pytest.mark.parametrize("error", [
    rl.ModelOutputError("completion is not valid JSON"), rl.ModelOutputError("empty completion (finish: length)"),
    rl.RemoteLLMError("HTTP 400: too long")])
def test_an_answer_that_cannot_be_used_stops_after_three_tries(priv, error):
    graph = FakeGraph([_msg(1)])
    for _ in range(mp.RETRY_LIMIT):
        assert mp.tick(graph=graph, chat=_fails(error), now=NOW)["error"] == 1
    assert mp.tick(graph=graph, chat=_chat(), now=NOW)["skipped"] == 1


@pytest.mark.parametrize("error,whose", [
    (REFUSED, "server"), (SWITCHED_OFF, "server"),
    (rl.RemoteLLMError("request failed: <urlopen error timed out>"), "server"), (rl.BreakerOpenError("circuit open"), "server"),
    (rl.RemoteLLMError("HTTP 401: no"), "server"), (rl.RemoteLLMError("HTTP 503: starting"), "server"),
    (rl.RemoteLLMError("HTTP 404: no such model"), "server"),
    (rl.RemoteLLMError("answered by other, not m-1"), "server"),
    (rl.ModelLoadingError(1e12, now=1e12, form="reloaded", sent=True), "server"),
    (rl.ModelLoadingError(1e12, now=1e12, form="timeout", sent=False), "server"),
    (rl.ModelLoadingError(1e12, now=1e12, form="timeout", sent=True), "text"),
    (TIMED_OUT, "text"), (rl.RemoteLLMError("HTTP 500: crashed"), "text"),
    (rl.RemoteLLMError("server error: crashed"), "text"),
    (rl.RemoteLLMError("request failed: Remote end closed connection without response"), "text"),
    (rl.RemoteLLMError("HTTP 400: too long"), "answer"), (rl.ModelOutputError("empty"), "answer")])
def test_whose_fault_a_failed_call_is(error, whose):
    assert rl.fault(error) == whose


def test_a_completion_that_is_not_json_is_the_models_answer():
    for text in ("no json here", "[1, 2]"):
        with pytest.raises(rl.ModelOutputError):
            rl._parse_obj(text)


def test_mail_that_arrives_in_an_outage_is_read_when_the_model_is_back(priv):
    """Six ticks with the server down, one new message at each: no message
    spends an attempt, the clock stays, and each has its error record (the
    keep decision, the health numbers). The first tick with a working
    model reads them all."""
    graph = FakeGraph([_msg(9)])
    mp.tick(graph=graph, chat=_chat(), now=NOW)
    start = mp.load_state()["last_tick"]
    for i in range(6):
        graph.msgs.append(_msg(i))
        res = mp.tick(graph=graph, chat=_fails(REFUSED), now=NOW + timedelta(minutes=10 * (i + 1)))
        assert res["waiting"] == i + 1 and res["ok"] == 0
    st = mp.load_state()
    assert st["last_tick"] == start and st["attempts"] == {} and len(st["seen"]) == 1
    assert len(st["waits"]) == 6
    numbers = mp.warn_numbers()
    assert numbers["errors"] == 6 and numbers["messages"] == 7
    assert mp.errors_by_kind(mp.load_index()["by_key"].values()) == {"endpoint": 6}
    res = mp.tick(graph=graph, chat=_chat(), now=NOW + timedelta(minutes=70))
    assert res["ok"] == 6 and res["waiting"] == 0
    st = mp.load_state()
    assert st["waits"] == {} and st["last_tick"] == mp._iso(NOW + timedelta(minutes=70))
    assert mp.warn_numbers()["errors"] == 0


def test_an_outage_asks_and_stores_little(priv):
    """Every message gets one try and one record; from then on one try a
    tick shows whether the server is back, and it stores nothing new."""
    graph, asked = FakeGraph([_msg(i) for i in range(5)]), []
    for _ in range(4):
        assert mp.tick(graph=graph, chat=_fails(REFUSED, asked=asked), now=NOW)["waiting"] == 5
    assert len(asked) == 5 + 3
    assert len(rl.read(mp.EXTRACTIONS)) == 5


@pytest.mark.parametrize("error", [REFUSED, SWITCHED_OFF, TIMED_OUT, BAD_GATEWAY])
def test_an_outage_of_any_length_and_kind_costs_the_mail_nothing(priv, monkeypatch, error):
    """With the limits at their lowest, one counted failure would end a
    message. Forty ticks over ten days count none."""
    monkeypatch.setattr(mp, "WAIT_TRIES", 1)
    monkeypatch.setattr(mp, "WAIT_TIME", timedelta(0))
    graph = FakeGraph([_msg(1), _msg(2)])
    for i in range(40):
        mp.tick(graph=graph, chat=_fails(error), now=NOW + timedelta(hours=6 * i))
    assert mp.load_state()["seen"] == {}
    assert mp.tick(graph=graph, chat=_chat(), now=NOW + timedelta(days=10))["ok"] == 2


@pytest.mark.parametrize("error", [
    TIMED_OUT, rl.RemoteLLMError("HTTP 500: crashed"), BAD_GATEWAY, rl.RemoteLLMError("response is not JSON"),
    rl.ModelLoadingError(1e12, now=1e12 - 200, form="timeout", sent=True),
    rl.ModelLoadingError(1e12, now=1e12 - 200, form="server-error", sent=True)])
def test_mail_the_server_never_answers_for_does_not_hold_up_the_others_and_ends(priv, error):
    """An outage, then a server that answers for all mail but two messages,
    the oldest. The others are read within a few ticks. The two end after
    two days, while other mail is read, and the clock moves again."""
    graph, asked = FakeGraph([_msg(1, subject="Poison one"), _msg(2, subject="Poison two"), _msg(3), _msg(4)]), []
    mp.tick(graph=graph, chat=_fails(REFUSED), now=NOW)
    bad = _fails(error, only="Poison", asked=asked)
    poison = {mp.message_key(_msg(1)), mp.message_key(_msg(2))}
    for i in range(1, 4):
        mp.tick(graph=graph, chat=bad, now=NOW + timedelta(minutes=10 * i))
    seen = set(mp.load_state()["seen"])
    assert {mp.message_key(_msg(3)), mp.message_key(_msg(4))} <= seen and not poison & seen
    ended = {}
    for i in range(1, 60):
        at = NOW + timedelta(hours=2 * i)
        graph.msgs.append(_msg(10 + i))
        res = mp.tick(graph=graph, chat=bad, now=at)
        assert mp.message_key(_msg(10 + i)) in mp.load_state()["seen"], "new mail is read at once"
        ended.update({k: at for k in poison & set(mp.load_state()["seen"]) if k not in ended})
    assert set(ended) == poison
    assert all(timedelta(days=2) <= at - NOW <= timedelta(days=4) for at in ended.values())
    st = mp.load_state()
    assert res["waiting"] == res["loading"] == 0 and st["waits"] == {} and st["last_tick"] == mp._iso(at)
    for key in poison:
        rec = mp.load_index()["by_key"][key]
        assert rec["status"] == "error" and not mp.waits_for_server(rec) and not rec.get("loading")


def test_mail_that_failed_often_is_asked_for_only_beside_an_answer(priv):
    """With no other mail to read, nothing says that the server is up, so
    the message neither ends nor costs a call at every tick."""
    graph, asked = FakeGraph([_msg(1, subject="Poison")]), []
    bad = _fails(BAD_GATEWAY, only="Poison", asked=asked)
    for i in range(mp.RETRY_LIMIT):
        graph.msgs.append(_msg(2 + i))
        mp.tick(graph=graph, chat=bad, now=NOW)
    del asked[:]
    for i in range(20):
        assert mp.tick(graph=graph, chat=bad, now=NOW + timedelta(days=i))["waiting"] == 1
    assert asked == []
    graph.msgs.append(_msg(9))
    assert mp.tick(graph=graph, chat=_chat(), now=NOW)["ok"] == 2


def test_an_answer_lets_the_pass_go_on_to_the_waiting_mail(priv):
    graph = FakeGraph([_msg(1), _msg(2)])
    mp.tick(graph=graph, chat=_fails(REFUSED), now=NOW)
    graph.msgs += [_msg(3, subject="Poison"), _msg(4)]
    res = mp.tick(graph=graph, chat=_fails(BAD_GATEWAY, only="Poison"), now=NOW)
    assert res["ok"] == 3 and res["waiting"] == 1


def test_mail_no_request_was_sent_for_keeps_its_turn(priv):
    """The breaker lets one call through at every second tick. Were the
    turn lost at the ticks between, two waiting messages could change
    places for ever and the same one be asked for each time."""
    graph = FakeGraph([_msg(1, subject="Poison"), _msg(2)])
    mp.tick(graph=graph, chat=_fails(REFUSED), now=NOW)
    for _ in range(2):
        mp.tick(graph=graph, chat=_fails(BAD_GATEWAY, only="Poison"), now=NOW)
        mp.tick(graph=graph, chat=_fails(rl.BreakerOpenError("circuit open")), now=NOW)
    assert set(mp.load_state()["seen"]) == {mp.message_key(_msg(2))}


def test_mail_that_left_the_mailbox_waits_no_more(priv):
    graph = FakeGraph([_msg(1)])
    mp.tick(graph=graph, chat=_fails(REFUSED), now=NOW)
    assert len(mp.load_state()["waits"]) == 1
    graph.msgs = []
    mp.tick(graph=graph, chat=_fails(REFUSED), now=NOW)
    assert mp.load_state()["waits"] == {} and mp.load_state()["last_tick"] == mp._iso(NOW)


def test_a_first_tick_in_an_outage_starts_the_clock_where_it_listed(priv):
    for i in range(20):
        mp.tick(graph=FakeGraph([_msg(1)]), chat=_fails(REFUSED), now=NOW + timedelta(minutes=10 * i))
    assert mp._parse(mp.load_state()["last_tick"]) - mp.TICK_OVERLAP == NOW - mp.FIRST_LOOKBACK


def test_a_try_that_reads_no_text_keeps_the_earlier_keep_decision(priv):
    """The error record of an outage holds the message's keep level, from
    its text. A later try that cannot fetch the text knows less, so it
    does not take that record's place."""
    graph = FakeGraph([_msg(1, frm="kim@other.example.org", cc=["user@army.mil"])])
    mp.tick(graph=graph, chat=_fails(REFUSED), now=NOW)
    before = mp.load_index()["by_key"][mp.message_key(_msg(1))]
    assert before["keep_level"] and before["keep_facts"]

    def gone(mid):
        raise RuntimeError("404")
    graph.get_message_full = gone
    mp.tick(graph=graph, chat=_chat(), now=NOW)
    assert mp.load_index()["by_key"][mp.message_key(_msg(1))] == before


def test_a_state_file_with_no_waiting_mail_in_it_reads(priv):
    key = mp.message_key(_msg(1))
    owner_trust.write_owner_file(rl.store_dir() / mp.STATE_FILE, json.dumps(
        {"last_tick": "2026-10-09T15:00:00Z", "seen": {}, "attempts": {key: 2}}).encode(), mode=0o600)
    graph = FakeGraph([_msg(1)])
    assert mp.tick(graph=graph, chat=_fails(REFUSED), now=NOW)["waiting"] == 1
    assert mp.load_state()["attempts"] == {key: 2}
    assert mp.tick(graph=graph, chat=_chat(), now=NOW)["ok"] == 1


def test_a_load_costs_no_attempt_stops_the_pass_and_keeps_the_clock(priv):
    """While the server loads the model, a message costs none of its
    attempts, the rest of the pass waits for the next tick (which reads
    from the same point), and no error record is stored."""
    asked = []

    def loading(messages, **kw):
        asked.append(1)
        raise rl.ModelLoadingError(1e12, now=1e12 - 200, sent=False)
    graph = FakeGraph([_msg(1), _msg(2), _msg(3)])
    for _ in range(mp.RETRY_LIMIT + 2):
        res = mp.tick(graph=graph, chat=loading, now=NOW)
        assert res["loading"] == 1 and res["error"] == 0 and res["ok"] == 0
    assert len(asked) == mp.RETRY_LIMIT + 2, "one message a tick, then the pass stops"
    st = mp.load_state()
    assert st["attempts"] == {} and st["seen"] == {}
    assert mp._parse(st["last_tick"]) - mp.TICK_OVERLAP == NOW - mp.FIRST_LOOKBACK
    assert rl.read(mp.EXTRACTIONS) == []
    res = mp.tick(graph=graph, chat=_chat(), now=NOW)
    assert res["ok"] == 3


def test_note_release_classes_threads_and_never_raises(priv):
    conf = dict(GOOD, sensitivity="confidential", confidential_kind="student-record")
    mp.tick(graph=FakeGraph([_msg(1)]), chat=_chat(conf), now=NOW)
    out = json.dumps({"conversation_id": "conv1", "messages": [{"id": "AAMk" + "y" * 50}]})
    mp.note_release("graph_actions", "get-conversation", ["--conversation-id", "conv1"],
                    "run-1", out)
    mp.note_release("graph_actions", "get-message", [], "shadow-run-2", "not json")
    mp.note_release("graph_actions", "send-draft", [], "run-3", out)  # not a read: ignored
    mp.tick(graph=FakeGraph([_msg(5, cc=["user@army.mil"])]), chat=_chat(), now=NOW)
    mp.note_release("graph_actions", "get-conversation", ["--conversation-id", "conv5"],
                    "run-4", "{}")
    rel = rl.read(mp.RELEASES)
    assert len(rel) == 3
    assert rel[0]["classes"] == {"confidential": 1} and rel[0]["flagged_threads"] == ["conv1"]
    assert rel[1]["shadow"] is True
    assert rel[2]["classes"] == {"kept": 1} and rel[2]["flagged_threads"] == ["conv5"]


def test_shim_masks_personal_events():
    ev = {"id": "e1", "subject": "Dentist", "categories": ["Personal"],
          "start": {"dateTime": "2026-10-09T09:00:00.0000000"},
          "end": {"dateTime": "2026-10-09T10:00:00.0000000"},
          "attendees": [{}, {}], "showAs": "busy"}
    s = mp.shim_event(ev)
    assert s["title"] == "personal" and s["attendees"] == 2 and s["start"] == "2026-10-09T09:00:00"
    assert mp.shim_event(dict(ev, categories=["EA Hold"]))["ea_hold"] is True


def test_reduce_briefing_replaces_previews_and_stubs_confidential(priv):
    conf = dict(GOOD, sensitivity="confidential", confidential_kind="health")
    mp.tick(graph=FakeGraph([_msg(1)]), chat=_chat(), now=NOW)
    mp.tick(graph=FakeGraph([_msg(2)]), chat=_chat(conf), now=NOW)
    mp.tick(graph=FakeGraph([_msg(3, cc=["someone@army.mil"])]), chat=_chat(), now=NOW)
    briefing = {
        "new_needs_response": [
            {"message_id": _msg(1)["id"], "body_preview": "raw text one"},
            {"conversation_id": "conv2", "body_preview": "raw text two"},
            {"conversation_id": "conv3", "subject": "Range test", "body_preview": "raw text three"},
            {"conversation_id": "conv9", "body_preview": "raw text nine"}],
        "todays_events": [{"subject": "Lab meeting", "start": {"dateTime": "2026-10-09T10:00:00"},
                           "end": {"dateTime": "2026-10-09T11:00:00"}, "attendees": []}],
    }
    reduced, stats = mp.reduce_briefing(briefing, mp.load_index())
    items = reduced["new_needs_response"]
    assert items[0]["extracted"]["ask"] == "Pick a time." and "body_preview" not in items[0]
    assert items[1]["extracted"] == {"confidential": "health", "needs_reply": True,
                                     "deadline": "2026-10-30"}
    assert items[2] == {"conversation_id": "conv3", "subject": "(kept on your machine)",
                        "extracted": {"kept_from_frontier": True, "kept_level": "Kept on your machine", "needs_reply": True,
                                      "deadline": "2026-10-30"}}
    assert items[3]["body_preview"] == "raw text nine"   # never extracted
    assert stats == {"previews": 4, "replaced": 2, "confidential": 1, "kept": 1,
                     "unknown": 1, "events": 1}
    assert reduced["todays_events"][0]["title"] == "Lab meeting"


def test_the_reports_errors_are_split_by_kind_in_fixed_words():
    """#882: counts and fixed words only, from the first words of each
    record's error; no error text reaches the report."""
    recs = [{"status": "error", "error": "fetch failed: secret subject line"},
            {"status": "error", "error": "fetch failed: 504"},
            {"status": "error", "error": "circuit open after repeated failures"},
            {"status": "error", "error": "HTTP 503: private detail"},
            {"status": "error", "error": "model is loading", "loading": True},
            {"status": "error", "error": "frozen setup failed: KeyError"},
            {"status": "error", "error": "extraction failed: ValueError"},
            {"status": "error", "error": "response is not JSON"},
            {"status": "ok"}]
    assert mp.errors_by_kind(recs) == {"mail read": 2, "breaker open": 1, "endpoint": 2, "frozen setup": 1,
                                       "extraction code": 1, "model answer": 1}
    assert mp.errors_by_kind([{"status": "ok"}]) == {}
    m = {"messages": 9, "ok": 1, "errors": 8, "errors_by_kind": mp.errors_by_kind(recs), "confidential": 0,
         "tone_flags": 0, "chat_reads": 0, "chat_reads_flagged": 0}
    text = mp.summary_text(m, {}, 1, cfg={"mail": "enforce", "scheduling": "off", "drafting": "remote"})
    assert ("1 extracted, 8 errors (mail read 2, breaker open 1, endpoint 2, frozen setup 1, "
            "extraction code 1, model answer 1).") in text
    assert "secret" not in text and "private" not in text
    m["errors"], m["errors_by_kind"] = 0, {}
    assert "0 errors." in mp.summary_text(m, {}, 1, cfg={"mail": "enforce", "scheduling": "off", "drafting": "remote"})


def test_measure_without_mail_reads(priv):
    mp.tick(graph=FakeGraph([_msg(1), _msg(2, cc=["user@army.mil"])]), chat=_chat(), now=NOW)
    m = mp.measure(with_mail=False, now=NOW)
    recs = {k: {kk: v.get(kk) for kk in ("status", "keep_from_anthropic", "keep_reason", "error")}
            for k, v in mp.load_index()["by_key"].items()}
    assert m["ok"] == 2, (m, recs)
    assert m["kept"] == 1 and m["kept_by_reason"] == {"list": 1}, (m, recs)
    text = mp.summary_text(m, {}, 1, cfg={"mail": "enforce", "scheduling": "off", "drafting": "remote",
                                          "ghost": {"mail": {"from": "2026-10-11", "until": "2026-10-17"}}})
    assert "Mail: 2 messages" in text
    assert text.startswith("*Remote LLM report* (mail enforce, scheduling off; numbers only)")
    shadow = mp.summary_text(m, {}, 3, cfg={"mail": "shadow", "scheduling": "off",
                                             "shadow_until": "2999-01-01"})
    assert shadow.startswith("*Remote LLM shadow run, day 3* (mail shadow to 2999-01-01"), shadow
    # The briefing reduction and the drafting A/B lines appear only while they run.
    assert "Briefing:" not in text and "Drafting A/B" not in text


# ── the report's numbers past a limit warn in any mode ───────────────
# The daily report is a routine diagnostic: its reader is the health room.
# Numbers past a limit are a warning on the status light whatever the
# debug mode; a routine day posts no warning.

def test_breaches_name_only_numbers_past_a_limit():
    today = datetime(2026, 10, 9).date()
    routine = {"messages": 5900, "errors": 25,
               "reloads": {"reloads": 46, "lost_s": 17355, "by_day": {"2026-10-08": {"lost_s": 41 * 60}}}}
    assert mp.breaches(routine, today) == []
    bad = {"messages": 400, "errors": 40,
           "reloads": {"reloads": 30, "lost_s": 9000, "by_day": {"2026-10-08": {"lost_s": 95 * 60},
                                                                 "2026-10-07": {"lost_s": 500 * 60}}}}
    assert mp.breaches(bad, today) == [
        "Mail extraction failed on 40 of 400 messages (10%). The limit is 5%.",
        "Own model reloads cost 95 minutes on 2026-10-08. The limit is 60 minutes a day."]
    # a few errors on little mail are no share worth a warning
    assert mp.breaches({"messages": 30, "errors": 6}, today) == []
    assert mp.breaches({"reloads": {"error": "ValueError"}}, today) == []


def test_a_breach_posts_one_warning_the_light_keeps_and_a_routine_day_none(priv, monkeypatch):
    import chat_alerts
    posted = []
    monkeypatch.setattr(chat_alerts, "post_to_chat", lambda key, text, **kw: posted.append((text, kw)) or True)
    bad = {"messages": 100, "errors": 30}
    cfg = {"mail": "enforce", "scheduling": "off"}
    assert mp.warn_if_breached(bad, cfg) == ["Mail extraction failed on 30 of 100 messages (30%). The limit is 5%."]
    [(text, kw)] = posted
    assert kw == {"light": "remote-warning"} and "diagnostic" not in kw
    assert text.startswith("Your own AI model's numbers passed a limit:\n- Mail extraction failed")
    posted.clear()
    assert mp.warn_if_breached({"messages": 100, "errors": 1}, cfg) == [] and posted == []
    # the own model reads nothing: its numbers ask nothing
    assert mp.warn_if_breached(bad, {"mail": "off", "scheduling": "off"}) == [] and posted == []


def test_with_debug_mode_off_the_report_is_not_built_and_a_breach_still_warns(priv, monkeypatch):
    import chat_notify
    monkeypatch.setattr(chat_notify, "diagnostic_muted", lambda key, what="": True)
    monkeypatch.setattr(mp, "measure", lambda **kw: pytest.fail("the report was built"))
    monkeypatch.setattr(mp, "warn_numbers", lambda: {"messages": 100, "errors": 30})
    seen = []
    monkeypatch.setattr(mp, "warn_if_breached", lambda m=None, cfg=None: seen.append(m) or ["a line"])
    out = mp.report(post=True)
    assert out["skipped"] == "debug mode is off" and out["warned"] == ["a line"] and seen == [None]


# ── sealed: the remote model's record in place of the text ───────────

def _sealed(priv, mail="sealed"):
    cfg = json.loads((priv / rl.CONFIG_FILE).read_text())
    cfg["mail"] = mail
    owner_trust.write_owner_file(priv / rl.CONFIG_FILE, json.dumps(cfg).encode(), mode=0o600)
    mp._INDEX_CACHE.update(mtime=None, index=None)


def _store(msg, result=GOOD, **extra):
    rec = dict(mp._base_record(msg, bool(extra.get("own"))), status="ok", latency_ms=5, result=dict(result),
               **extra)
    rl.append(mp.EXTRACTIONS, rec)
    mp._INDEX_CACHE.update(mtime=None, index=None)
    return rec


def test_sealed_get_message_returns_the_record_not_the_text(priv):
    _sealed(priv)
    msg = _msg(1)
    _store(msg)
    raw = json.dumps({"id": msg["id"], "subject": "Meeting", "from": {"address": "pat@example.edu"},
                      "to": [], "cc": [], "received": msg["receivedDateTime"],
                      "body": "SECRET BODY TEXT", "body_type": "text",
                      "conversation_id": "conv1"})
    out, refusal = mp.release_filter("graph_actions", "get-message",
                                     ["--message-id", msg["id"]], "room-run-1", raw)
    assert refusal == ""
    got = json.loads(out)
    assert "SECRET" not in out
    assert got["sealed"] is True and got["body"].startswith("Pat asks for a meeting.")
    assert got["remote_record"]["offered_times"] == ["2026-10-20T14:00:00"]
    assert got["id"] == msg["id"] and got["conversation_id"] == "conv1"


def test_every_unified_read_is_checked_as_its_graph_actions_twin():
    import mail_mediation as MM
    reads = {v for v, why in __import__("test_send_content_binding").NOT_DRAFT_CHANGING[
        "mail_actions"].items() if why == "read"} - {"preflight-check"}
    for verb in reads:
        tool, twin = mp.as_graph_read("mail_actions", verb, [verb, "--provider", "outlook"])
        assert tool == "graph_actions" and twin in mp.RELEASE_VERBS, verb
        assert twin in MM.SAFE["graph_actions"], verb
    # Gmail reads are not filtered on either CLI (gmail_client's are not)
    assert mp.as_graph_read("mail_actions", "search", ["search", "--provider", "gmail"]) == \
        ("mail_actions", "search")


def test_sealed_unified_outlook_reads_return_the_record(priv, monkeypatch):
    _sealed(priv)
    msg = dict(_msg(1), body={"contentType": "text", "content": "SECRET BODY TEXT"},
               bodyPreview="SECRET PREVIEW")
    _store(msg)
    one = _unified_outlook("get-message", msg)
    out, refusal = mp.release_filter("mail_actions", "get-message",
                                     ["get-message", "--provider", "outlook", "--message-id",
                                      msg["id"]], "room-run-1", json.dumps(one))
    assert refusal == "" and "SECRET" not in out
    got = json.loads(out)
    assert got["sealed"] is True and got["body"].startswith("Pat asks for a meeting.")
    rows = [_unified_outlook("search", msg)]
    out, refusal = mp.release_filter("mail_actions", "search",
                                     ["search", "--provider", "outlook", "--query", "x"],
                                     "room-run-2", json.dumps(rows))
    assert refusal == "" and "SECRET" not in out
    assert json.loads(out)[0]["preview"].startswith("Pat asks")
    # the same output as a Gmail read passes as gmail_client's does (the
    # gate reads the row's thread itself; here the thread holds nothing more)
    monkeypatch.setattr(mp, "_gmail_thread", lambda thread_id, account, **k: {"thread_id": thread_id,
                                                                            "messages": []})
    out, _ =mp.release_filter("mail_actions", "search", ["search", "--provider", "gmail"],
                               "room-run-3", json.dumps(rows))
    assert "SECRET" in out


def test_sealed_get_conversation_extracts_unread_and_own_mail_inline(priv):
    _sealed(priv)
    inbound, own = _msg(1, cid="convA"), _msg(2, frm="owner@example.edu", cid="convA")
    raw = json.dumps({"conversation_id": "convA", "subject": "Meeting", "message_count": 2,
                      "participants": ["pat@example.edu", "owner@example.edu"],
                      "messages": [
                          {"id": inbound["id"], "subject": "Meeting",
                           "from": {"address": "pat@example.edu"}, "to": ["owner@example.edu"],
                           "cc": [], "sent": inbound["receivedDateTime"], "is_draft": False,
                           "has_attachments": False, "text": "RAW INBOUND"},
                          {"id": own["id"], "subject": "RE: Meeting",
                           "from": {"address": "owner@example.edu"}, "to": ["pat@example.edu"],
                           "cc": [], "sent": own["receivedDateTime"], "is_draft": False, "sent_copy": True,
                           "has_attachments": False, "text": "RAW OWN REPLY"}]})
    calls = []
    data = mp.seal_output("get-conversation", json.loads(raw), graph=FakeGraph([]),
                          chat=_chat(calls=calls), budget_s=10)
    text = json.dumps(data)
    assert "RAW" not in text and data["sealed"] is True
    assert len(calls) == 2                      # both were unread: extracted here
    m_in, m_own = data["messages"]
    assert m_in["text"].startswith("Pat asks") and "remote_record" in m_in
    assert m_own["own"] is True and m_own["text"].startswith("Pat asks")
    recs = mp.load_index()["by_id"]
    assert recs[own["id"]]["own"] is True and recs[inbound["id"]].get("own") is None


def test_sealed_list_rows_lose_previews_and_mark_unread(priv):
    _sealed(priv)
    known, unknown = _msg(1), _msg(2)
    _store(known)
    raw = json.dumps([
        {"id": known["id"], "subject": "Meeting", "from": "pat@example.edu",
         "received": known["receivedDateTime"], "conversation_id": "conv1",
         "preview": "RAW PREVIEW ONE"},
        {"id": unknown["id"], "subject": "Other", "from": "lee@example.edu",
         "received": unknown["receivedDateTime"], "conversation_id": "conv2",
         "preview": "RAW PREVIEW TWO"}])
    out, refusal = mp.release_filter("graph_actions", "search-mail", ["--query", "x"],
                                     "room-run-2", raw)
    assert refusal == "" and "RAW" not in out
    rows = json.loads(out)
    assert rows[0]["preview"].startswith("Pat asks") and "remote_unread" not in rows[0]
    assert rows[1]["remote_unread"] is True and rows[1]["preview"] == ""
    assert rows[1]["read_again"] is True
    assert rows[-1]["_note"] == f"{mp.SEALED_NOTE} {mp.UNREAD_NOTE}"


def test_enforce_leaves_a_room_read_alone_and_sealed_keeps_the_cron_rules(priv):
    _sealed(priv, mail="enforce")
    msg = _msg(1)
    raw = json.dumps({"id": msg["id"], "body": "RAW", "conversation_id": "conv1"})
    assert mp.release_filter("graph_actions", "get-message", [], "room-run", raw) == (raw, "")
    _sealed(priv)
    kept = _msg(3, cc=["someone@navy.mil"])
    _store(kept, keep_from_anthropic="listed domain mil")
    raw = json.dumps({"id": kept["id"], "body": "RAW", "conversation_id": "conv3"})
    out, refusal = mp.release_filter("graph_actions", "get-message", [], "cron-morning", raw)
    assert out == "" and refusal == mp.KEPT_REFUSAL
    # A run the bot's registry does not name as his typed turn is a lane on
    # its own: a message kept on the machine is its fixed line
    # (tests/test_chat_reads.py has his own turn).
    out, refusal = mp.release_filter("graph_actions", "get-message", [], "room-run", raw)
    assert refusal == "" and "RAW" not in out
    got = json.loads(out)
    assert got["kept_level"] == "Kept on your machine" and "kept_from_frontier" not in got
    assert got["body"].startswith("A kept message") and mp.FIXED_NOTE in got["_note"]


def test_sealed_failure_refuses_the_read(priv, monkeypatch):
    _sealed(priv)
    monkeypatch.setattr(mp, "seal_output", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    out, refusal = mp.release_filter("graph_actions", "get-message", [],
                                     "room-run", json.dumps({"id": "m", "body": "RAW"}))
    assert out == "" and refusal.startswith("The mail gate could not check this read")


# ── the thread brief ─────────────────────────────────────────────────

def test_thread_brief_composes_the_thread_and_its_latest_ask(priv):
    first = _msg(1, cid="convB", received="2026-10-09T10:00:00Z")
    own = _msg(2, frm="owner@example.edu", cid="convB", received="2026-10-09T11:00:00Z")
    second = _msg(3, cid="convB", received="2026-10-09T12:00:00Z")
    _store(first, dict(GOOD, ask="Pick a time.", summary="Pat asks to meet."))
    _store(own, dict(GOOD, ask="", needs_reply=False, summary="You offered Tuesday."), own=True)
    _store(second, dict(GOOD, ask="Confirm Tuesday 2pm.", deadline="2026-10-13",
                        summary="Pat takes Tuesday."))
    b = mp.thread_brief("convB", now=NOW)
    assert [m["own"] for m in b["messages"]] == [False, True, False]
    assert b["messages"][1]["gist"] == "You offered Tuesday." and "ask" not in b["messages"][1]
    assert b["ask"] == "Confirm Tuesday 2pm." and b["deadline"] == "2026-10-13"
    assert b["last_from_user"] == "2026-10-09T11:00:00Z" and b["user_replied_after_latest"] is False
    assert b["people"] == [{"name": "Pat", "role": "student"}]
    assert b["written_by"] == "remote model" and b["message_count"] == 3
    assert mp.thread_brief("nope") is None


def test_sync_briefs_writes_the_row_and_extracts_the_users_own_replies(priv):
    _sealed(priv, mail="enforce")
    inbound = _msg(1, cid="convC", received="2026-10-09T10:00:00Z")
    own = _msg(2, frm="owner@example.edu", cid="convC", received="2026-10-09T11:00:00Z")
    _store(inbound)

    class Graph(FakeGraph):
        def get_conversation_messages(self, cid, top=50, include_drafts=False):
            assert cid == "convC"
            return [dict(inbound, body={"contentType": "text", "content": "in"}),
                    dict(own, body={"contentType": "text", "content": "mine"})], False

    writes = []
    rows = [{"id": "row-1", "conversation_id": "convC"}, {"id": "row-2", "conversation_id": ""}]
    calls = []
    res = mp.sync_briefs(graph=Graph([]), chat=_chat(calls=calls), rows=rows,
                         write=lambda i, **f: writes.append((i, f)), now=NOW)
    assert res["rows"] == 1 and res["written"] == 1 and res["own_extracted"] == 1
    assert len(calls) == 1                       # only the user's own reply was unread
    rid, fields = writes[0]
    brief = fields["thread_brief"]
    assert rid == "row-1" and brief["own_checked"] is True
    assert [m["own"] for m in brief["messages"]] == [False, True]
    # Unchanged thread, brief on the row already: nothing is fetched or written.
    rows[0]["thread_brief"] = brief
    again = mp.sync_briefs(graph=Graph([]), chat=_chat(), rows=rows,
                           write=lambda i, **f: writes.append((i, f)), now=NOW)
    assert again["fetched"] == 0 and again["written"] == 0 and len(writes) == 1


def test_the_users_own_record_keeps_what_he_asked_them(priv):
    """Slides for the sensor-fusion working group: the user's reply asked how long
    his slot is. His record clears the ask of him and keeps the question he
    put to them, and the model is told whose message it is."""
    r = mp._own_result({"ask": "Say how long the slot is.", "state": "awaiting-reply",
                        "needs_reply": True, "deadline": "2026-10-26", "scheduling": "none"})
    assert r["asked_of_them"] == "Say how long the slot is." and r["awaits_reply"] is True
    assert r["ask"] == "" and r["needs_reply"] is False and r["deadline"] == "" and r["state"] == "fyi"
    plain = mp._own_result({"ask": "", "state": "fyi", "scheduling": "none"})
    assert plain["awaits_reply"] is False and plain["asked_of_them"] == ""
    # The model calls a plain "thanks" awaiting-reply too; only an ask waits.
    thanks = mp._own_result({"ask": "", "state": "awaiting-reply", "scheduling": "none"})
    assert thanks["awaits_reply"] is False
    calls = []
    mp.process(_msg(4, frm="owner@example.edu"), graph=FakeGraph([]), cfg=rl.config(),
               chat=_chat(calls=calls), own=True)
    assert mp.OWN_NOTE in calls[0][1]["content"]


def test_the_users_own_message_goes_to_the_frozen_setup_without_the_thread(priv, monkeypatch):
    """Given the thread, the model took the ask his reply answered for the
    one he made; his own message is read alone."""
    import mail_tuning
    seen = []
    monkeypatch.setattr(mp, "_frozen_setup", lambda: {"context": True, "candidate": "c-test"})
    monkeypatch.setattr(mail_tuning, "conversation", lambda graph, cid: seen.append(cid) or [{"x": 1}])
    monkeypatch.setattr(mail_tuning, "live_row", lambda msg, body, conv, user: {"conv": conv})
    rows = []
    monkeypatch.setattr(mail_tuning, "run_frozen", lambda fz, row, chat=None: rows.append(row) or (
        {"state": "fyi", "summary": "s", "ask": ""}, {"latency_ms": 1}))
    monkeypatch.setattr(mail_tuning, "to_record", lambda ans: dict(GOOD, **ans))
    mp.process(_msg(6, frm="owner@example.edu"), graph=FakeGraph([]), cfg=rl.config(), own=True)
    mp.process(_msg(7), graph=FakeGraph([]), cfg=rl.config())
    assert seen == ["conv7"] and rows[0]["conv"] == [] and rows[1]["conv"] == [{"x": 1}]


def test_a_thread_that_ends_on_the_users_question_waits_on_them(priv):
    ask = _msg(1, cid="convW", received="2026-10-16T01:51:21Z")
    mine = _msg(2, frm="owner@example.edu", cid="convW", received="2026-10-16T02:53:58Z")
    _store(ask, dict(GOOD, ask="Send your slides.", state="todo", summary="Flo asks for slides."))
    _store(mine, mp._own_result(dict(GOOD, ask="Say how long the slot is.", state="awaiting-reply",
                                     summary="You asked for the slot length.")), own=True)
    b = mp.thread_brief("convW", now=NOW)
    assert b["waiting_on_reply"] == {"since": "2026-10-16T02:53:58Z", "asked": "Say how long the slot is."}
    assert b["messages"][1]["asked"] == "Say how long the slot is."
    # Their answer ends the wait; the row is the user's again.
    _store(_msg(3, cid="convW", received="2026-10-16T18:00:00Z"),
           dict(GOOD, ask="Ten minutes; slides by Thursday.", state="todo"))
    assert "waiting_on_reply" not in mp.thread_brief("convW", now=NOW)
    # A reply that asks nothing does not wait.
    _store(_msg(5, frm="owner@example.edu", cid="convX", received="2026-10-16T03:00:00Z"),
           mp._own_result(dict(GOOD, ask="", state="fyi")), own=True)
    assert "waiting_on_reply" not in mp.thread_brief("convX", now=NOW)


def test_sync_briefs_refetches_a_thread_the_user_wrote_in(priv):
    """The brief was written before the user replied. His reply is the
    newest message and nothing came in after it, so only his send can say
    the thread changed."""
    _sealed(priv, mail="enforce")
    inbound = _msg(1, cid="convS", received="2026-10-09T10:00:00Z")
    own = _msg(2, frm="owner@example.edu", cid="convS", received="2026-10-09T17:00:00Z")
    _store(inbound)
    thread = [dict(inbound, body={"contentType": "text", "content": "in"})]

    class Graph(FakeGraph):
        def get_conversation_messages(self, cid, top=50, include_drafts=False):
            return list(thread), False

    writes = []
    rows = [{"id": "row-s", "conversation_id": "convS"}]
    mp.sync_briefs(graph=Graph([]), chat=_chat(), rows=rows, own_sent={},
                   write=lambda i, **f: writes.append((i, f)), now=NOW)
    rows[0]["thread_brief"] = writes[-1][1]["thread_brief"]
    assert rows[0]["thread_brief"]["updated"] == "2026-10-09T16:00:00Z"
    # A send older than the brief changes nothing.
    quiet = mp.sync_briefs(graph=Graph([]), chat=_chat(), rows=rows,
                           own_sent={"convS": "2026-10-09T09:00:00Z"},
                           write=lambda i, **f: writes.append((i, f)), now=NOW)
    assert quiet["fetched"] == 0 and len(writes) == 1
    # His reply at 17:00, after the brief: fetched, extracted, rewritten.
    thread.append(dict(own, body={"contentType": "text", "content": "How long is my slot?"}))
    asked = dict(GOOD, ask="Say how long the slot is.", state="awaiting-reply")
    res = mp.sync_briefs(graph=Graph([]), chat=_chat(asked), rows=rows,
                         own_sent={"convS": "2026-10-09T17:00:00Z"},
                         write=lambda i, **f: writes.append((i, f)),
                         now=NOW + timedelta(hours=2))
    assert res["fetched"] == 1 and res["own_extracted"] == 1 and res["written"] == 1
    brief = writes[-1][1]["thread_brief"]
    assert brief["message_count"] == 2 and brief["user_replied_after_latest"] is True
    assert brief["waiting_on_reply"]["since"] == "2026-10-09T17:00:00Z"


LOADING = rl.ModelLoadingError(1e12, now=1e12 - 200, sent=False)


@pytest.mark.parametrize("error", [REFUSED, LOADING])
def test_the_users_own_reply_sent_in_an_outage_is_read_later(priv, error):
    _sealed(priv, mail="enforce")
    inbound = _msg(1, cid="convS", received="2026-10-09T10:00:00Z")
    own = _msg(2, frm="owner@example.edu", cid="convS", received="2026-10-09T15:00:00Z")
    _store(inbound)

    class Graph(FakeGraph):
        def get_conversation_messages(self, cid, top=50, include_drafts=False):
            return [dict(m, body={"contentType": "text", "content": "x"}) for m in (inbound, own)], False
    row = {"id": "row-s", "conversation_id": "convS"}

    def brief(chat, now=NOW):
        mp.sync_briefs(graph=Graph([]), chat=chat, rows=[row], own_sent={},
                       write=lambda i, **f: row.update(f), now=now)
        return row["thread_brief"]["own_checked"]
    assert brief(_fails(error)) is False
    if error is REFUSED:
        assert brief(_fails(error), now=NOW + mp.OWN_WAIT) is True, "not asked for without end"
        row["thread_brief"]["own_checked"] = False
    assert brief(_chat()) is True
    assert mp.load_index()["by_key"][mp.message_key(own, True)]["status"] == "ok"


@pytest.mark.parametrize("error", [REFUSED, LOADING])
def test_the_users_own_reply_in_another_thread_sent_in_an_outage_is_read_later(priv, monkeypatch, error):
    _sealed(priv, mail="enforce")
    own = _msg(2, frm="owner@example.edu", cid="convE", received="2026-10-09T15:00:00Z")
    monkeypatch.setattr(mp, "_elsewhere_convs", lambda rows, ledger: {"convE": own["receivedDateTime"]})

    class Graph(FakeGraph):
        def get_conversation_messages(self, cid, top=50, include_drafts=False):
            return [dict(own, body={"contentType": "text", "content": "x"})], False

    def fetched(chat):
        return mp.sync_briefs(graph=Graph([]), chat=chat, rows=[], own_sent={}, now=NOW)["fetched"]
    assert fetched(_fails(error)) == 1
    assert fetched(_chat()) == 1
    assert mp.load_index()["by_key"][mp.message_key(own, True)]["status"] == "ok"
    assert fetched(_chat()) == 0


CRASHED = rl.RemoteLLMError("HTTP 500: crashed")
LOAD_TIMED_OUT = rl.ModelLoadingError(1e12, now=1e12 - 200, form="timeout", sent=True)


@pytest.fixture(params=["its own thread", "another thread"])
def reply_ticks(request, priv, monkeypatch):
    """The user's reply in a row's own thread, or in another thread of the
    row's people. The function returned runs one tick's end at `now`; its
    `send` puts one more reply of his in the thread, and `thread` is the
    thread's mail."""
    ask_once(monkeypatch, mp._owner_trust)
    _sealed(priv, mail="enforce")
    inbound = _msg(1, cid="convS", received="2026-10-09T10:00:00Z")
    own = _msg(2, frm="owner@example.edu", cid="convS", received="2026-10-09T15:00:00Z")
    _store(inbound)
    thread = [dict(m, body={"contentType": "text", "content": "x"}) for m in (inbound, own)]
    row = {"id": "row-s", "conversation_id": "convS"}
    rows = [row]
    sent = {}
    if request.param == "another thread":
        rows = []
        monkeypatch.setattr(mp, "_elsewhere_convs", lambda rows, ledger: {
            "convS": sent.get("convS", own["receivedDateTime"])})

    class Graph(FakeGraph):
        def get_conversation_messages(self, cid, top=50, include_drafts=False):
            return thread, False

    def tick(chat, now):
        monkeypatch.setattr(mp, "_now", lambda: now)
        out = mp.sync_briefs(graph=Graph([]), chat=chat, rows=rows, own_sent=sent,
                             write=lambda i, **f: row.update(f), now=now)
        return out, mp.load_index()["by_key"].get(mp.message_key(own, True)) or {}, row.get("thread_brief")

    def send(now):
        msg = _msg(3, frm="owner@example.edu", cid="convS", received=mp._iso(now))
        thread.append(dict(msg, body={"contentType": "text", "content": "y"}))
        sent["convS"] = msg["receivedDateTime"]
        return mp.message_key(msg, True)
    tick.send, tick.thread = send, thread
    return tick


@pytest.mark.parametrize("error", [TIMED_OUT, CRASHED, BAD_GATEWAY, LOAD_TIMED_OUT])
def test_the_users_own_reply_met_in_a_timeout_outage_is_read_after_it(reply_ticks, error):
    for i in range(18):     # three hours of ticks
        _, rec, brief = reply_ticks(_fails(error), NOW + timedelta(minutes=10 * i))
        assert rec["status"] == "error" and (brief is None or brief["own_checked"] is False)
    # The server answers: read at the next try, which is due within hours.
    asked = 0
    for i in range(18, 40):
        out, rec, brief = reply_ticks(_chat(), NOW + timedelta(minutes=10 * i))
        asked += out["own_extracted"]
    assert rec["status"] == "ok" and asked == 1
    assert brief is None or (brief["own_checked"] is True and "own_next" not in brief
                             and brief["user_replied_after_latest"] is True)


@pytest.mark.parametrize("error", [TIMED_OUT, CRASHED, LOAD_TIMED_OUT])
def test_an_own_reply_the_server_always_breaks_on_has_a_fixed_number_of_tries(reply_ticks, error):
    asked, last = [], None
    for i in range(6 * 24 * 3):     # three days of ticks
        now = NOW + timedelta(minutes=10 * i)
        # Between two tries the server can also be down for all.
        chat = _fails(REFUSED) if i == 3 else _fails(error, asked=asked)
        n = len(asked)
        out, rec, brief = reply_ticks(chat, now)
        last = now if len(asked) > n else last
    assert len(asked) == mp.OWN_TRIES == rec["tries"]
    assert timedelta(hours=24) < last - NOW < mp.WAIT_TIME, "the tries outlive an outage of a night"
    assert out["fetched"] == 0 and (brief is None or brief["own_checked"] is True)


def test_an_own_reply_that_waits_is_read_though_a_newer_one_was_read_first(reply_ticks):
    for i in range(10):     # his first reply times out; its next try is not due yet
        now = NOW + timedelta(minutes=10 * i)
        _, rec, _ = reply_ticks(_fails(TIMED_OUT), now)
    now += timedelta(minutes=5)
    assert rec["tries"] == 4 and not mp._own_due(rec, now)
    newer = reply_ticks.send(now)
    asked = []
    out, rec, brief = reply_ticks(_chat(calls=asked), now)
    assert mp.load_index()["by_key"][newer]["status"] == "ok" and len(asked) == 1
    assert rec["status"] == "error" and (brief is None or brief["own_checked"] is False)
    for i in range(1, 6 * 7):
        out, rec, brief = reply_ticks(_chat(calls=asked), now + timedelta(minutes=10 * i))
    assert rec["status"] == "ok" and len(asked) == 2 and out["fetched"] == 0
    assert brief is None or brief["own_checked"] is True


def test_two_own_replies_that_wait_are_each_read_at_their_own_time(reply_ticks):
    for i in range(10):
        now = NOW + timedelta(minutes=10 * i)
        reply_ticks(_fails(TIMED_OUT), now)
    now += timedelta(minutes=5)
    newer = reply_ticks.send(now)
    reply_ticks(_fails(TIMED_OUT), now)     # its first try; the older one waits for its fifth
    _, rec, _ = reply_ticks(_chat(), now + mp.OWN_GAP)
    assert mp.load_index()["by_key"][newer]["status"] == "ok" and rec["status"] == "error"


def test_an_own_reply_out_of_tries_has_one_more_when_its_thread_has_newer_mail(reply_ticks):
    asked = []
    for i in range(6 * 24 * 2):
        now = NOW + timedelta(minutes=10 * i)
        _, rec, _ = reply_ticks(_fails(TIMED_OUT, asked=asked), now)
    assert len(asked) == mp.OWN_TRIES == rec["tries"]
    reply_ticks.send(now + timedelta(minutes=5))
    old_only = _fails(TIMED_OUT, only="\nx", asked=asked)
    for i in range(1, 6 * 24):      # it breaks the server once more, and that is all
        out, rec, _ = reply_ticks(old_only, now + timedelta(minutes=10 * i))
    assert rec["tries"] == mp.OWN_TRIES + 1 and out["fetched"] == 0
    assert len(asked) == mp.OWN_TRIES + 2, "one call more for each reply"


def test_an_own_reply_gone_from_its_thread_is_not_looked_for_without_end(reply_ticks):
    reply_ticks(_fails(TIMED_OUT), NOW)
    reply_ticks.thread.pop()
    for i in range(16):
        out, _, _ = reply_ticks(_chat(), NOW + timedelta(days=i))
    assert out["fetched"] == 0


@pytest.fixture
def real_client(monkeypatch):
    """The real client on a server that never answers in the tick's time:
    the list of requests that went out, and a function that ends the calls."""
    monkeypatch.setattr(mp, "SEAL_BUDGET_S", 0.5)
    monkeypatch.setattr(rl, "api_key", lambda: "k")
    go, before, sent = threading.Event(), set(threading.enumerate()), []

    def post(url, key, payload, timeout, opener=None):
        sent.append(payload)
        go.wait(30)
        raise TIMED_OUT

    def end():
        go.set()
        for t in set(threading.enumerate()) - before:
            t.join(30)      # it writes to this test's store
    monkeypatch.setattr(rl, "_post", post)
    monkeypatch.setattr(rl, "_sleep", lambda s: go.wait(30))
    yield sent, end
    end()


@pytest.mark.parametrize("held", ["another reader has the message", "no free slot", "the model loads"])
def test_an_own_reply_whose_request_did_not_go_out_has_used_no_try(reply_ticks, real_client, held):
    sent, _end = real_client
    msg = reply_ticks.thread[1]
    slots, claim = [], None
    if held == "no free slot":
        slots = [rl._acquire_slot(9) for _ in range(9)]
    elif held == "the model loads":
        t = rl._clock()
        rl._edit_reload(lambda st: st.update(episode={"since": t, "until": t + 200, "seen": t}))
    else:
        claim = mp._message_claim(mp.message_key(msg, True)).__enter__()
    try:
        _, rec, brief = reply_ticks(None, NOW)
        assert sent == [] and rec == {} and (brief is None or brief["own_checked"] is False)
    finally:
        for fd in slots:
            rl.os.close(fd)
        if claim:
            claim.__exit__()


def test_an_own_reply_with_no_answer_in_the_ticks_time_counts_as_a_try(reply_ticks, real_client):
    """The tick ends before the call does, so the call can leave no record.
    One that fails after all is the same try."""
    sent, end = real_client
    _, rec, brief = reply_ticks(None, NOW)
    end()
    assert len(sent) == 1 and rec["tries"] == 1 and rec["own"] is True and rec["keep_level"] == "full"
    assert mp.errors_by_kind([rec]) == {"endpoint": 1}
    assert brief is None or brief["own_checked"] is False
    assert mp.load_index()["by_key"][rec["key"]]["tries"] == 1


def test_the_tick_keeps_the_users_latest_send_per_thread(priv):
    mine = dict(_msg(3, frm="owner@example.edu", cid="convT"), sentDateTime="2026-10-09T13:00:00Z")
    mp.tick(graph=FakeGraph([_msg(1), mine]), chat=_chat(), now=NOW)
    assert mp.load_state()["sent_threads"]["convT"] == "2026-10-09T13:00:00Z"


def test_a_kept_row_is_not_proposed_done_by_the_users_question(priv):
    now = datetime(2026, 10, 16, 20, 0, tzinfo=timezone.utc)
    nudge = _kept_rec(1, conv="c-sl", received="2026-10-16T01:51:21Z", kept="listed domain mil",
                      frm="someone@us.af.mil", subject="Slides for Sensor-Fusion Working Group")
    question = _kept_rec(2, conv="c-sl", received="2026-10-16T02:53:58Z", own=True)
    question["result"] = mp._own_result(dict(question["result"], ask="Say how long the slot is.",
                                             state="awaiting-reply"))
    row = {"id": "kept-c-sl", "status": "open", "conversation_id": "c-sl", "source_message_id": "m1",
           "from_email": "someone@us.af.mil", "description": "Slides for Sensor-Fusion Working Group",
           "deadline": "", "metadata": {"kept_received": "2026-10-16T01:51:21Z"}}
    plan = mp.kept_row_plan(_index([nudge, question]), [row], user={"owner@example.edu"}, now=now)
    assert plan["close"] == []


def test_sync_briefs_is_a_noop_unless_mail_is_enforced(priv):
    assert "skipped" in mp.sync_briefs(rows=[{"id": "r", "conversation_id": "c"}])


def test_ledger_set_metadata_merges_without_touching_updated_at(tmp_path):
    import sqlite3
    import ledger
    db = tmp_path / "l.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE ledger (id TEXT PRIMARY KEY, metadata TEXT, updated_at TEXT)")
    conn.execute("INSERT INTO ledger VALUES ('r1', '{\"a\": 1}', 't0')")
    conn.commit()
    conn.close()
    assert ledger.set_metadata("r1", db_path=db, thread_brief={"ask": "x"}) is True
    assert ledger.set_metadata("nope", db_path=db, thread_brief={}) is False
    conn = ledger.guarded_connect(db)
    meta, upd = conn.execute("SELECT metadata, updated_at FROM ledger WHERE id='r1'").fetchone()
    conn.close()
    assert json.loads(meta) == {"a": 1, "thread_brief": {"ask": "x"}} and upd == "t0"


# ── what a paraphrase loses: links, quotes, files; the user's own mail ──

def test_process_adds_links_quotes_and_files_and_guards_offered_times(priv):
    body = ("Could we meet Tue Oct 20 at 2pm? The fee is $3,000; the form is at "
            "https://x.example/form. I could do 8:30 MT most days next week.")
    msg = dict(_msg(1, received="2026-10-15T14:00:00Z"), hasAttachments=True)

    class G(FakeGraph):
        def get_attachments(self, mid):
            return [{"id": "a1", "name": "award.pdf", "contentType": "application/pdf", "size": 1000,
                     "contentBytes": ""}, {"id": "a2", "name": "photo.png", "contentType": "image/png", "size": 5}]

        def download_attachment(self, mid, aid):
            raise RuntimeError("no pdf here")
    res = dict(GOOD, offered_times=["2026-10-20T14:00:00", "2026-10-21T08:30:00", "2026-10-22T08:30:00"],
               summary="Pat asks to meet and names a fee.")
    rec = mp.process(msg, graph=G([msg], body=body), cfg=rl.config(), chat=_chat(res))
    r = rec["result"]
    assert r["links"] == ["https://x.example/form"]
    assert r["offered_times"] == ["2026-10-20T14:00:00"]          # the 8:30 "most days" slots were inferred
    assert any("$3,000" in q for q in r["quotes"]) and len(r["quotes"]) <= 3
    assert [a["name"] for a in r["attachments"]] == ["award.pdf", "photo.png"]
    assert r["attachments"][0].get("error")                        # unreadable PDF is noted, not fatal
    rl.append(mp.EXTRACTIONS, rec)
    mp._INDEX_CACHE.update(mtime=None, index=None)
    assert "award.pdf" in mp.thread_brief("conv1")["messages"][0]["attachments"]
    assert mp.thread_brief("conv1")["links"] == ["https://x.example/form"]
    import mail_gate
    assert "Links: https://x.example/form" in mail_gate.remote_text(rec) and "Files: award.pdf" in mail_gate.remote_text(rec)
    assert mp._sealed_fields(rec)["remote_record"]["links"] == ["https://x.example/form"]


def test_own_message_record_carries_no_ask_deadline_or_needs_reply(priv):
    msg = _msg(2, frm="owner@example.edu")
    res = dict(GOOD, needs_reply=True, ask="Confirm the time.", deadline="2026-10-09", state="needs-reply",
               scheduling="proposes-times", offered_times=["2026-10-20T14:00:00"])
    calls = []
    rec = mp.process(msg, graph=FakeGraph([msg], body="I could do Tue Oct 20 at 2pm."), cfg=rl.config(),
                     chat=_chat(res, calls=calls), full=None, own=True)
    r = rec["result"]
    assert rec["own"] is True and r["needs_reply"] is False and r["ask"] == "" and r["deadline"] == ""
    assert r["state"] == "scheduling" and r["offered_times"] == ["2026-10-20T14:00:00"]
    assert f"\n\n{mp.OWN_NOTE}\n\n" in calls[0][1]["content"]
    # What he asked them is kept: the next move is theirs.
    assert r["asked_of_them"] == "Confirm the time." and r["awaits_reply"] is True


def test_validate_keeps_code_side_fields_when_present():
    rec = mp.validate(dict(GOOD, links=["https://a.example", 5], quotes=["q1"], attachments=[{"name": "f.pdf"}, "x"]))
    assert rec["links"] == ["https://a.example"] and rec["quotes"] == ["q1"]
    assert rec["attachments"] == [{"name": "f.pdf"}]
    assert "links" not in mp.validate(dict(GOOD))


# ── a sealed read of mail the model gave no answer for ───────────────

def _failed(msg, fault, body="Could we meet?", **extra):
    """Store the error record a try at `msg` left."""
    own = msg["parentFolderId"] == "f-sent"
    rl.append(mp.EXTRACTIONS, {
        **mp._base_record(msg, own), **({"own": True} if own else {}),
        **mp._keep_fields(msg, body, rl.config(), own=own)[1],
        "status": "error", "error": "request failed", "fault": fault, **extra})
    return mp.load_index()["by_id"][msg["id"]]


def _reads(msg, chat, graph=None, budget_s=10, **more):
    row = {"id": msg["id"], "subject": msg["subject"], "from": msg["from"]["emailAddress"],
           "to": [], "cc": [a["emailAddress"]["address"] for a in msg["ccRecipients"]],
           "received": msg["receivedDateTime"], "conversation_id": msg["conversationId"],
           "sent_copy": msg["parentFolderId"] == "f-sent", "body": "Could we", "body_type": "text", **more}
    return mp.seal_output("get-message", row, graph=graph or FakeGraph([]), chat=chat, budget_s=budget_s)


def _reads_thread(msgs, chat, **more):
    data = {"conversation_id": "convR", "messages": [
        {"id": m["id"], "subject": m["subject"], "from": m["from"]["emailAddress"], "to": [], "cc": [],
         "sent": m["receivedDateTime"], "is_draft": False, "text": f"Message {m['id'][-1]}"} for m in msgs]}
    return mp.seal_output("get-conversation", data, chat=chat,
                          **{"budget_s": 10, "graph": FakeGraph([]), **more})


@pytest.fixture
def sealed(priv, monkeypatch):
    _sealed(priv)
    monkeypatch.setattr(mp, "_now", lambda: NOW)
    monkeypatch.setattr(mp, "_ASKED_AGAIN", {})
    return priv


@pytest.mark.parametrize("frm", ["pat@example.edu", "owner@example.edu"])
@pytest.mark.parametrize("fault, tries", [(rl.TEXT, {"tries": 1}), (rl.SERVER, {})])
def test_a_read_asks_again_for_a_message_the_model_gave_no_answer_for(sealed, fault, tries, frm):
    msg, calls, graph = _msg(1, frm=frm), [], FakeGraph([])
    _failed(msg, fault, **tries)
    got = _reads(msg, _fails(TIMED_OUT, asked=calls))
    assert len(calls) == 1 and got["remote_unread"] is True and got["read_again"] is True
    assert mp.UNREAD_NOTE in got["_note"]
    got = _reads(msg, _chat(calls=calls), graph)
    assert len(calls) == 2 and got["body"].startswith("Pat asks")
    assert "remote_unread" not in got and "read_again" not in got and got["_note"] == mp.SEALED_NOTE
    # A row can be cut, or without its quotes: the record is of the whole message.
    assert graph.fetched == [msg["id"]] and graph.body in calls[-1][-1]["content"]


@pytest.mark.parametrize("case", ["given up", "given up long ago", "given up, then moved", "an answer of no use",
                                  "his own, given up, then moved", "his own, no tries left",
                                  "names him, no tries left", "his own, too old", "a draft",
                                  "a draft by its id"])
def test_a_read_that_cannot_help_asks_nothing_and_says_so(sealed, case):
    msg, more = _msg(1, frm="owner@example.edu" if "his own" in case else "pat@example.edu"), {}
    if "names him" in case:
        # Received mail with his address in the sender line.
        msg = dict(_msg(1, frm="owner@example.edu"), parentFolderId="f-inbox")
        _failed(msg, rl.TEXT, tries=mp.OWN_TRIES)
    elif "given up" in case and "his own" in case:
        _failed(msg, rl.TEXT, tries=mp.OWN_TRIES)
        msg = dict(msg, id="its-new-id")
    elif case.startswith("given up"):
        ts = NOW - (mp.SEEN_TTL if "long" in case else timedelta(hours=1))
        _failed(msg, rl.TEXT, ts=mp._iso(ts))
        if "long" not in case:
            mp.save_state({**mp.load_state(), "seen": {mp.message_key(msg): mp._iso(ts)}})
        if "moved" in case:
            msg = dict(msg, id="its-new-id")
    elif case == "a draft":
        more = {"is_draft": True}
    elif case == "a draft by its id":
        more = {"draft_id": msg["id"]}
    elif "too old" in case:
        msg = dict(msg, receivedDateTime=mp._iso(NOW - mp.OWN_WAIT))
        _failed(msg, rl.TEXT, tries=1)
    else:
        _failed(msg, rl.TEXT if "his own" in case else rl.ANSWER, tries=mp.OWN_TRIES)
    calls = []
    got = _reads(msg, _chat(calls=calls), **more)
    assert calls == [] and got["remote_unread"] is True and "read_again" not in got
    assert mp.UNREAD_NOTE in got["_note"]


def test_a_search_row_of_a_given_up_message_that_moved_does_not_say_that_a_read_helps(sealed, monkeypatch):
    msg = _msg(1)
    row = {"id": "its-new-id", "subject": msg["subject"], "from": "pat@example.edu", "preview": "Could we",
           "received": msg["receivedDateTime"], "conversation_id": msg["conversationId"]}
    _failed(msg, rl.TEXT, ts=mp._iso(NOW))
    assert mp.seal_output("search-mail", [dict(row)])[0]["read_again"] is True
    mp.save_state({**mp.load_state(), "seen": {mp.message_key(msg): mp._iso(NOW)}})
    got = mp.seal_output("search-mail", [dict(row)])[0]
    assert got["remote_unread"] is True and "read_again" not in got
    # One the model has read since: a read of it returns the record, with
    # no call to the server.
    _store(msg)
    monkeypatch.setattr(rl, "answers_now", lambda: False)
    assert mp.seal_output("search-mail", [dict(row)])[0]["read_again"] is True


@pytest.mark.parametrize("held", ["the breaker is open", "the model loads"])
def test_a_read_in_an_outage_answers_at_once_and_does_not_say_in_a_minute(sealed, monkeypatch, held):
    msg, calls, graph = _msg(1), [], FakeGraph([])
    _failed(msg, rl.SERVER)
    if held == "the model loads":
        t = rl._clock()
        rl._edit_reload(lambda st: st.update(episode={"since": t, "until": t + 200, "seen": t}))
    else:
        monkeypatch.setattr(rl, "_breaker", lambda *a: type("Open", (), {"is_open": lambda self: True})())
    got = _reads(msg, _chat(calls=calls), graph)
    assert calls == [] and graph.fetched == []
    assert got["remote_unread"] is True and "read_again" not in got


def test_reads_do_not_use_up_the_tries_of_the_users_own_reply(sealed):
    msg, calls = _msg(1, frm="owner@example.edu"), []
    _reads(msg, _fails(TIMED_OUT, asked=calls))
    first = mp.load_index()["by_id"][msg["id"]]
    assert first["tries"] == 1 and first["own"] is True
    for _ in range(mp.OWN_TRIES + 2):
        assert _reads(msg, _fails(TIMED_OUT, asked=calls))["read_again"] is True
    assert len(calls) == mp.OWN_TRIES + 3
    assert mp.load_index()["by_id"][msg["id"]] == first, "the tick's next try is where it was"


def test_a_second_read_changes_no_keep_decision(sealed):
    """The earlier decision was made of text that this fetch does not show."""
    msg = _msg(1)
    before = _failed(msg, rl.TEXT, body="From: Sam Lund <sam@navy.mil>\nTo: pat@example.edu\nThe plan.",
                     keep_level="local", keep_facts={"listed": "listed domain mil"},
                     **{mp.KEEP_FIELD: "listed domain mil"})
    assert mp.level_of(before) == "local"
    got = _reads(msg, _chat())
    after = mp.load_index()["by_id"][msg["id"]]
    assert after["status"] == "ok" and mp.level_of(after) == "local" and got["kept_level"]
    assert after["keep_level"] == "local" and after[mp.KEEP_FIELD] == before[mp.KEEP_FIELD]


INQUIRY = ("What do you think?\n\nFrom: Sam Lund <sam@mail.example.com>\nTo: pat@partner.example.org\n"
           "Dear Professor, I am writing to express my interest in PhD positions in your lab. "
           "Would you consider my application for admission?")


@pytest.mark.parametrize("error", [TIMED_OUT, REFUSED])
def test_a_second_read_keeps_what_only_the_whole_message_shows_to_be_kept(sealed, error):
    """The row of the first read has no quoted history, so the decision made
    of it is more open than the one the whole message gives."""
    msg = _msg(1, frm="pat@partner.example.org", cid="convR")
    graph, answer = FakeGraph([], body=INQUIRY), dict(GOOD, summary="Pat forwards an inquiry.")
    _reads_thread([msg], _fails(error))
    assert mp.level_of(mp.load_index()["by_id"][msg["id"]]) == "full"
    got = _reads_thread([msg], _chat(answer), graph=graph)["messages"][0]
    after = mp.load_index()["by_id"][msg["id"]]
    assert after["status"] == "ok" and after["keep_level"] == "local" and mp.level_of(after) == "local"
    assert mp.decision_of(after)["files_kept"] is True
    assert got["kept_level"] == mp.privacy_rules.plain("local") and "quotes" not in got["remote_record"]
    # A lane on its own gets the fixed line alone.
    alone = mp.seal_output("get-message", {"id": msg["id"], "from": "pat@partner.example.org", "body": "x"},
                           fixed_local=True)
    assert "forwards" not in json.dumps(alone) and "PhD" not in json.dumps([got, alone])


def test_the_closest_of_two_keep_decisions_takes_the_facts_of_both(sealed):
    def rec(**facts):
        return {"status": "ok", "from": "sam@mail.example.com", "conversation_id": "c1",
                "keep_facts": {"listed": "", "topic": False, "score": 0, "exempt": "", "name": "",
                               "participants": ["sam@mail.example.com"], **facts}}

    def level(new, old):
        return mp._keep_closest(new, old, rl.config())["keep_level"]
    act = {"topic": True, "score": 3, "exempt": "sender restored by the user"}
    applicant = {"topic": True, "score": 3}
    assert level(rec(), rec()) == "full"
    assert level(rec(**applicant), rec()) == level(rec(), rec(**applicant)) == "local"
    assert level(rec(**act), rec()) == level(rec(), rec(**act)) == level(rec(**act), rec(**act)) == "summary"
    # The user's act counts only when both decisions saw it.
    assert level(rec(**applicant), rec(**act)) == level(rec(**act), rec(**applicant)) == "local"
    people = ["sam@mail.example.com", "lee@base.mil"]
    assert level(rec(participants=people), rec()) == level(rec(), rec(participants=people)) == "local"


def test_never_read_mail_goes_first_and_one_call_with_no_answer_ends_the_second_tries(sealed, monkeypatch):
    monkeypatch.setattr(rl, "max_parallel", lambda cfg=None: 1)
    msgs, calls = [_msg(i, cid="convR") for i in range(1, 5)], []
    for m in msgs[:3]:
        _failed(m, rl.SERVER)
    got = _reads_thread(msgs, _fails(TIMED_OUT, asked=calls))
    assert len(calls) == 1 and "Message 4" in calls[0]
    assert all(m["read_again"] is True for m in got["messages"])
    got = _reads_thread(msgs, _chat(calls=calls))
    assert len(calls) == 5 and not any(m.get("remote_unread") for m in got["messages"])


@pytest.mark.parametrize("fault", [rl.SERVER, rl.TEXT])
def test_a_message_that_fails_each_time_does_not_hold_up_the_others_that_wait(sealed, monkeypatch, fault):
    """The one that fails is the first of the thread, and one call goes out
    at a time."""
    monkeypatch.setattr(rl, "max_parallel", lambda cfg=None: 1)
    msgs, calls = [_msg(i, cid="convR") for i in range(1, 4)], []

    class Texts(FakeGraph):
        def get_message_full(self, mid):
            return {"body": {"contentType": "text", "content": f"Whole text {mid[-1]}"}}
    for m in msgs:
        _failed(m, rl.TEXT if m is msgs[0] else fault)
    model = _fails(CRASHED, only="Whole text 1", asked=calls)
    reads = [_reads_thread(msgs, model, graph=Texts([]))["messages"] for _ in range(2)]
    waits = [[bool(m.get("remote_unread")) for m in read] for read in reads]
    assert waits[-1] == [True, False, False]
    # Mail the server never saw goes before mail it broke on.
    assert waits[0] == ([True, False, False] if fault == rl.SERVER else [True, True, True])


def test_a_server_that_refuses_ends_the_second_tries_of_a_read(sealed, monkeypatch):
    monkeypatch.setattr(rl, "max_parallel", lambda cfg=None: 1)
    msgs, calls = [_msg(i, cid="convR") for i in range(1, 4)], []
    for m in msgs:
        _failed(m, rl.SERVER)
    _reads_thread(msgs, _fails(REFUSED, asked=calls))
    assert len(calls) == 1


def test_a_second_try_waits_for_another_reader_no_longer_than_the_read_has(sealed):
    msg, calls = _msg(1), []
    _failed(msg, rl.SERVER)
    before = set(threading.enumerate())
    with mp._message_claim(mp.message_key(msg)):
        got = _reads(msg, _chat(calls=calls), budget_s=0.3)
        for t in set(threading.enumerate()) - before:
            t.join(10)
            assert not t.is_alive(), "the second try waits on after the read is over"
    assert calls == [] and got["read_again"] is True


def test_a_second_try_of_the_users_own_reply_is_stored_as_his(sealed):
    msg = _msg(1, frm="owner@example.edu")
    before = _failed(msg, rl.TEXT, tries=1)
    got, after = _reads(msg, _chat()), mp.load_index()["by_id"][msg["id"]]
    assert after["status"] == "ok" and after["own"] is True and after["key"] == before["key"]
    assert got["own"] is True and after["key"].endswith(mp.SENT_KEY)


def test_no_second_try_starts_once_the_reads_time_is_over(sealed, monkeypatch):
    monkeypatch.setattr(rl, "max_parallel", lambda cfg=None: 1)
    new, waiting = _msg(1, cid="convR"), _msg(2, cid="convR")
    _failed(waiting, rl.SERVER)
    go, calls, before = threading.Event(), [], set(threading.enumerate())

    def slow(messages, **kw):
        calls.append(messages)
        go.wait(30)
        return dict(GOOD), {"latency_ms": 1}
    got = _reads_thread([waiting, new], slow, budget_s=0.2)
    go.set()
    for t in set(threading.enumerate()) - before:
        t.join(30)
    assert len(calls) == 1 and all(m["read_again"] is True for m in got["messages"])
    assert mp.load_index()["by_id"][waiting["id"]]["status"] == "error"


def test_a_row_at_facts_keeps_the_mark_that_a_read_helps():
    assert mp.facts_view({"id": "m1", "remote_unread": True, "read_again": True, "text": "x"}) == {
        "id": "m1", "remote_unread": True, "read_again": True}


@pytest.mark.parametrize("state, code", [("paused", 0), ("unreadable", 1)])
def test_a_pause_holds_the_reads_and_the_clock(priv, monkeypatch, capsys, state, code):
    """The clock stays, so the first tick after the pause lists its mail."""
    import ea_config
    ticks = []
    monkeypatch.setattr(mp._owner_trust, "is_owner_process", lambda: True)
    before = mp.load_state()
    monkeypatch.setattr(mp, "tick", lambda: ticks.append(1) or {"listed": 0})
    monkeypatch.setattr(ea_config, "scheduled_pause", lambda: (state, "the line."))
    assert mp.main(["tick"]) == code
    assert ticks == [] and mp.load_state() == before
    assert capsys.readouterr().out == "mail_privacy tick: the line.\n"
    monkeypatch.setattr(ea_config, "scheduled_pause", lambda: ("running", ""))
    mp.main(["tick"])
    assert ticks == [1]
