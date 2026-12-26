"""mail_gate and the enforce paths in mail_privacy: what the bulk lanes see
of each class of mail, the held mail, the inline read, the remote digest,
and the cron lanes' reads through the mediator. Nothing here reaches the
network or the real private dir."""
import json
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preprocessor"))
import owner_trust  # noqa: E402
import remote_llm as rl  # noqa: E402
import mail_privacy as mp  # noqa: E402
import mail_gate as mg  # noqa: E402

NOW = datetime(2026, 10, 9, 18, 0, tzinfo=timezone.utc)
ME = "owner@example.edu"


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _cfg(d, mail="enforce"):
    cfg = {"endpoint": "https://llm.example.edu/v1", "model": "m-1", "mail": mail,
           "scheduling": "off", "shadow_until": "2099-01-01",
           "keep_from_anthropic": {"domains": ["mil"], "addresses": [], "admissions": False}}
    owner_trust.write_owner_file(d / rl.CONFIG_FILE, json.dumps(cfg).encode(), mode=0o600)


@pytest.fixture
def store(tmp_path, monkeypatch):
    d = tmp_path / "private"
    d.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(d))
    monkeypatch.setattr(rl, "_owner", lambda: True)
    monkeypatch.setattr(rl, "_breaker", lambda *a: None)
    monkeypatch.setattr(mp, "_user_addresses", lambda: {ME})
    monkeypatch.setattr(mg, "_list_senders", lambda: {"list@lists.example.org"})
    mp._INDEX_CACHE.update(mtime=None, index=None)
    _cfg(d)
    return d


def _rec(mid, conv, state="fyi", needs=False, kept="", status="ok", frm="alice@example.edu",
         received=NOW - timedelta(hours=1), read=None, **res):
    r = {"ts": _iso(read or received + timedelta(minutes=5)),
         "key": f"k-{mid}", "id": mid, "conversation_id": conv, "received": _iso(received),
         "from": frm, "subject": f"subject {mid}", "status": status, "keep_from_anthropic": kept}
    if status == "ok":
        r["result"] = {"state": state, "needs_reply": needs, "summary": f"summary of {mid}",
                       "ask": res.get("ask", ""), "deadline": res.get("deadline", ""),
                       "offered_times": [], "people": [], "tone": [], "domain": res.get("domain", "research"),
                       "scheduling": "none", "sensitivity": "normal"}
    rl.append(mp.EXTRACTIONS, r)
    mp._INDEX_CACHE.update(mtime=None, index=None)
    return r


def _msg(mid, conv, frm="alice@example.edu", received=NOW - timedelta(hours=1)):
    return {"id": mid, "conversationId": conv, "receivedDateTime": _iso(received),
            "from": {"emailAddress": {"address": frm}}, "subject": f"subject {mid}",
            "parentFolderId": "f-sent" if frm == ME else "f-inbox",
            "bodyPreview": f"RAW TEXT of {mid}"}


class FakeGraph:
    def get_folder(self, name):
        assert name == "sentitems"
        return {"id": "f-sent"}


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



def _item(mid, conv):
    return {"message_id": mid, "conversation_id": conv, "subject": f"subject {mid}",
            "body_preview": f"RAW TEXT of {mid}"}


def _gate(msgs, **kw):
    kw.setdefault("now", NOW)
    kw.setdefault("graph", FakeGraph())
    return mg.Gate(msgs, label="test", **kw)


def test_off_passes_everything_through(store):
    _cfg(store, mail="shadow")
    g = _gate([_msg("m1", "c1")])
    items = [_item("m1", "c1")]
    assert g.items(items) == items and g.ready([_msg("m1", "c1")])[0]["id"] == "m1"
    assert g.summary() == {"mode": "off"}


def test_each_class(store):
    _rec("act", "c-act", state="needs-reply", needs=True, ask="send the slides", deadline="2026-10-12")
    _rec("fyi", "c-fyi")
    _rec("kept", "c-kept", state="needs-reply", needs=True, kept="listed domain mil")
    _rec("own", "c-own", frm=ME)
    msgs = [_msg("act", "c-act"), _msg("fyi", "c-fyi"), _msg("kept", "c-kept"), _msg("own", "c-own", frm=ME),
            _msg("new", "c-new"), _msg("old", "c-old", received=NOW - timedelta(hours=9))]
    g = _gate(msgs, budget_s=0.01)
    g.error = ""
    out = g.items([_item(m["id"], m["conversationId"]) for m in msgs])
    by = {o["message_id"]: o for o in out}
    assert set(by) == {"act", "own", "old"}                  # fyi, kept and held left out
    assert "RAW TEXT" not in json.dumps(out)
    assert by["act"]["body_preview"].startswith("summary of act")
    assert "Ask: send the slides" in by["act"]["body_preview"] and "Due: 2026-10-12" in by["act"]["body_preview"]
    assert by["act"]["remote_record"]["needs_reply"] is True
    assert by["old"]["remote_unread"] is True and by["old"]["body_preview"] == ""
    assert "new" in g.held
    assert {m["id"] for m in g.ready(msgs)} == {"act", "fyi", "kept", "own", "old"}   # held mail is not marked seen
    s = g.summary()
    assert s["mode"] == "enforce" and s["held_for_remote_read"] == 1


def test_unread_mail_is_read_inline(store, monkeypatch):
    calls = []

    def fake_process(msg, *, graph, cfg, chat=None):
        calls.append(msg["id"])
        return {"key": f"k-{msg['id']}", "id": msg["id"], "conversation_id": msg["conversationId"],
                "received": msg["receivedDateTime"], "from": "alice@example.edu", "status": "ok",
                "keep_from_anthropic": "",
                "result": {"state": "todo", "needs_reply": False, "summary": "fill the form"}}
    monkeypatch.setattr(mp, "process", fake_process)
    g = _gate([_msg("n1", "c1"), _msg("mine", "c2", frm=ME)])
    assert calls == ["n1"]                                        # mail the user sent is not read
    out = g.items([_item("n1", "c1")])
    assert out[0]["body_preview"] == "summary of n1" or out[0]["body_preview"].startswith("fill the form")


def test_kept_by_address_without_a_record(store):
    g = _gate([_msg("x", "cx", frm="someone@army.mil")], budget_s=0.01)
    assert g.items([_item("x", "cx")]) == [] and "x" not in g.held


def test_strip_keeps_threads_but_not_text_or_kept(store):
    _rec("g1", "c-g1")
    _rec("g2", "c-g2", kept="listed domain mil")
    g = _gate([])
    out = g.strip([{"conversation_id": "c-g1", "latest_preview": "RAW"},
                   {"conversation_id": "c-g2", "latest_preview": "RAW"}])
    assert len(out) == 1 and out[0]["latest_preview"].startswith("summary of g1")


def test_digest_posts_fyi_and_kept_only(store):
    _rec("f1", "c1", domain="teaching", deadline="2026-10-20")
    _rec("k1", "c2", state="needs-reply", needs=True, kept="listed domain mil")
    _rec("a1", "c3", state="needs-reply", needs=True)
    _rec("l1", "c4", frm="list@lists.example.org")
    _rec("o1", "c5", frm=ME)
    posted = []
    r = mg.digest(now=NOW, post=lambda text, now: posted.append(text) or True)
    assert r == {"posted": True, "rows": 2}
    text = posted[0]
    assert "summary of f1" in text and "Due 2026-10-20" in text and "*Teaching*" in text
    assert "Kept on your machine" in text and "Needs your reply" in text
    assert "a1" not in text and "l1" not in text and "o1" not in text
    assert mg.digest(now=NOW + timedelta(minutes=5), post=lambda *a: True) == {"posted": False, "rows": 0}
    _cfg(store, mail="shadow")
    assert "skipped" in mg.digest(now=NOW)


def test_digest_with_no_digest_channel_posts_nothing_and_keeps_its_window(store, monkeypatch,
                                                                          capsys):
    import chat_notify
    _rec("f1", "c1")
    monkeypatch.setattr(chat_notify, "diagnostics_on", lambda: True)   # debug mode on: the transport
    monkeypatch.setattr(chat_notify, "frontend_name", lambda: "slack")
    monkeypatch.setattr(chat_notify, "_load_webhooks",
                        lambda: {"ea-assistant": "https://hooks.example/A"})
    assert mg.digest(now=NOW) == {"error": "post failed", "rows": 1}
    assert "no digest channel" in capsys.readouterr().err
    assert rl.read(mg.DIGEST_STATE) in (None, [])
    # on the web chat the post opens a thread in the digest channel
    sent = []
    monkeypatch.setattr(chat_notify, "frontend_name", lambda: "web")
    monkeypatch.setattr(chat_notify, "_send_web",
                        lambda key, parts, *, channel="", direct=False:
                        sent.append((key, channel)) or "t-1")
    assert mg.digest(now=NOW) == {"posted": True, "rows": 1}
    assert sent == [(mg.DIGEST_KEY, chat_notify.WEB_DIGEST_ID)]
    assert rl.read(mg.DIGEST_STATE)[-1]["rows"] == 1


def test_cron_lanes_do_not_read_kept_threads(store):
    _rec("k1", "c-kept", kept="listed domain mil")
    _rec("n1", "c-ok")
    argv = ["get-conversation", "--conversation-id", "c-kept"]
    assert mp.release_precheck("graph_actions", "get-conversation", argv, "cron-morning-briefing-1")
    assert mp.release_precheck("graph_actions", "get-conversation", argv, "run-abc") == ""
    assert mp.release_precheck("graph_actions", "get-message", ["get-message", "--message-id", "k1"],
                               "cron-x") != ""
    assert mp.release_precheck("graph_actions", "get-message", ["get-message", "--message-id", "n1"],
                               "cron-x") == ""
    rows = [{"id": "k1", "conversation_id": "c-kept"}, {"id": "n1", "conversation_id": "c-ok"},
            {"id": "z9", "conversation_id": "c-new", "from": "Pat <someone@navy.mil>"}]
    out, refusal = mp.release_filter("graph_actions", "search-mail", [], "cron-x", json.dumps(rows))
    got = json.loads(out)
    assert refusal == "" and [r.get("id") for r in got[:-1]] == ["n1"] and "_note" in got[-1]
    thread = {"conversation_id": "c-new", "messages": [{"id": "z9", "from": {"address": "someone@navy.mil"}}]}
    out, refusal = mp.release_filter("graph_actions", "get-conversation", [], "cron-x", json.dumps(thread))
    assert out == "" and refusal
    assert mp.release_filter("graph_actions", "search-mail", [], "run-1", json.dumps(rows))[1] == ""
    out, refusal = mp.release_filter("graph_actions", "search-mail", [], "cron-x", "not json")
    assert out == "" and refusal                                  # an unreadable answer is refused
    _cfg(store, mail="shadow")
    assert mp.release_precheck("graph_actions", "get-conversation", argv, "cron-x") == ""


def test_cron_lanes_do_not_read_kept_threads_through_the_unified_cli(store):
    _rec("k1", "c-kept", kept="listed domain mil")
    _rec("n1", "c-ok")
    for verb in ("get-message", "get-draft"):
        flag = "--message-id" if verb == "get-message" else "--draft-id"
        argv = [verb, "--provider", "outlook", flag, "k1"]
        assert mp.release_precheck("mail_actions", verb, argv, "cron-x") != ""
        assert mp.release_precheck("mail_actions", verb, argv, "run-abc") == ""
    rows = [_unified_outlook("search", _msg(m, c)) for m, c in
            (("k1", "c-kept"), ("n1", "c-ok"))]
    out, refusal = mp.release_filter("mail_actions", "search",
                                     ["search", "--provider", "outlook", "--query", "x"],
                                     "cron-x", json.dumps(rows))
    got = json.loads(out)
    assert refusal == "" and [r.get("id") for r in got[:-1]] == ["n1"] and "_note" in got[-1]
    one = _unified_outlook("get-draft", dict(_msg("k1", "c-kept"), body={}))
    out, refusal = mp.release_filter("mail_actions", "get-draft",
                                     ["get-draft", "--provider", "outlook", "--draft-id", "k1"],
                                     "cron-x", json.dumps(one))
    assert out == "" and refusal


def test_dated_fyi_mail_stays_in_the_digest_until_its_day(store):
    _rec("new", "c1")
    _rec("talk", "c2", deadline="2026-10-11", received=NOW - timedelta(days=3))
    _rec("far", "c3", deadline="2026-10-30", received=NOW - timedelta(days=3))
    _rec("task", "c4", state="todo", deadline="2026-10-11", received=NOW - timedelta(days=3))
    posted = []
    mg.digest(now=NOW, post=lambda text, now: posted.append(text) or True)
    text = posted[0]
    coming = text.split("*Coming up*")[1]
    assert "summary of talk" in coming and "Due 2026-10-11" in coming
    assert "far" not in coming and "task" not in coming


def _digest_at(at):
    """The text the digest of `at` posts, "" for none."""
    posted = []
    assert "error" not in mg.digest(now=at, post=lambda text, now: posted.append(text) or True)
    return "".join(posted)


NOON = NOW.replace(hour=12)


def test_mail_read_after_the_digest_of_its_time_is_in_the_next_one_only(store):
    at = NOON - timedelta(minutes=10)
    _digest_at(NOON - timedelta(hours=4))
    _rec("late", "c1", status="error", received=at)
    assert _digest_at(NOON) == ""
    # Its read started just before that digest and ended after it.
    _rec("late", "c1", received=at, read=NOON - timedelta(minutes=2), deadline="2026-10-11")
    _rec("new", "c2", received=NOON + timedelta(hours=1))
    text = _digest_at(NOON + timedelta(hours=5))
    assert text.count("summary of late") == 1
    line = next(ln for ln in text.splitlines() if "summary of late" in ln)
    assert f"(arrived {at.astimezone():%a %H:%M}, read late)" in line
    assert "read late" not in next(ln for ln in text.splitlines() if "summary of new" in ln)
    assert "read late" not in _digest_at(NOON + timedelta(hours=6)).split("*Coming up*")[0]
    assert rl.read(mg.DIGEST_STATE)[-1]["rows"] == 0


def test_kept_mail_listed_before_it_was_read_is_not_listed_again(store):
    at = NOON - timedelta(minutes=10)
    _rec("k1", "c1", status="error", kept="listed domain mil", received=at)
    assert "subject k1: (not read)" in _digest_at(NOON)
    _rec("k1", "c1", kept="listed domain mil", received=at, read=NOON + timedelta(hours=1))
    assert _digest_at(NOON + timedelta(hours=5)) == ""


def test_old_mail_read_now_fills_no_digest(store):
    """The first digest of an install covers a day; later ones take late
    mail of three days, and mail whose record is older than the last
    digest was left out by it."""
    read = NOW + timedelta(minutes=30)
    _rec("backfill", "c1", received=NOW - timedelta(days=2), read=NOW - timedelta(minutes=5))
    _rec("new", "c2")
    assert "backfill" not in _digest_at(NOW)
    _rec("backfill", "c1", received=NOW - timedelta(days=2), read=read)
    assert _digest_at(NOW + timedelta(hours=1)) == ""
    later = NOW + timedelta(days=6)
    _digest_at(later)
    _rec("old", "c3", received=later - timedelta(days=4), read=later + timedelta(minutes=5))
    _rec("left-out", "c4", received=later - timedelta(hours=5), read=later - timedelta(hours=4))
    _rec("late", "c5", received=later - timedelta(days=2), read=later + timedelta(minutes=5))
    text = _digest_at(later + timedelta(hours=1))
    assert "summary of late" in text and "old" not in text and "left-out" not in text


def test_a_digest_that_did_not_post_loses_no_late_mail(store):
    _digest_at(NOON)
    _rec("late", "c1", received=NOON - timedelta(minutes=10), read=NOON + timedelta(hours=1))
    assert mg.digest(now=NOW, post=lambda *a: False) == {"error": "post failed", "rows": 1}
    assert "summary of late" in _digest_at(NOW + timedelta(hours=14))


def test_a_window_that_kept_no_list_of_its_mail_stays_closed(store):
    """The state of the version before, and of a run with debug mode off."""
    for st in ({}, {"muted": True}):
        rl.append(mg.DIGEST_STATE, {"ts": _iso(NOON), "until": NOON.isoformat(), "rows": 3, **st})
    _rec("before", "c1", received=NOON - timedelta(hours=1), read=NOON + timedelta(minutes=5))
    _rec("after", "c2", received=NOON + timedelta(minutes=30), read=NOW + timedelta(minutes=30))
    assert _digest_at(NOW) and rl.read(mg.DIGEST_STATE)[-1]["listed"] == ["k-after"]


def test_two_digests_at_once_post_once(store):
    _rec("f1", "c1")
    second = []

    def post(text, now):
        second.append(mg.digest(now=NOW, post=lambda *a: pytest.fail("posted twice")))
        return True
    assert mg.digest(now=NOW, post=post) == {"posted": True, "rows": 1}
    assert second == [{"skipped": "another digest is running"}]


# ── one extraction per message ───────────────────────────────────────

RESULT = {"sensitivity": "normal", "confidential_kind": "none", "needs_reply": True,
          "ask": "Send the form.", "deadline": "", "deadline_text": "", "scheduling": "none",
          "offered_times": [], "people": [], "tone": [], "state": "todo",
          "domain": "service", "summary": "A colleague asks for the form."}


class _Graph:
    MAIL_FIELDS = "id"

    def __init__(self, msgs):
        self.msgs = msgs

    def graph_get_all(self, endpoint, params=None):
        return list(self.msgs)

    def get_message_full(self, mid):
        return {"body": {"contentType": "text", "content": "Could you send the form by Friday?"}}


def _full_msg(mid, conv="c-form"):
    m = _msg(mid, conv)
    m.update(isDraft=False, hasAttachments=False,
             toRecipients=[{"emailAddress": {"address": ME}}], ccRecipients=[])
    return m


@pytest.fixture
def quiet_tick(monkeypatch):
    # The tick's enforce-mode follow-ups read the ledger and the threads;
    # these tests count model calls alone.
    monkeypatch.setattr(mp, "sync_kept_rows", lambda **kw: {})
    monkeypatch.setattr(mp, "sync_briefs", lambda **kw: {})


def test_a_tick_and_the_gate_reading_one_message_at_once_ask_the_model_once(store, quiet_tick):
    """mail_privacy.py tick and the intake check's gate start in the same
    minute and both find the message unread. The second reader waits on
    the message's claim and serves the first one's record: one model
    call and one record, so the two lanes cannot hold different records
    of one mail."""
    msg = _full_msg("form-1")
    graph = _Graph([msg])
    calls, entered, release = [], threading.Event(), threading.Event()

    def chat(messages, **kw):
        calls.append(kw.get("purpose"))
        entered.set()
        release.wait(10)
        return dict(RESULT), {"latency_ms": 5}

    out, box = {}, {}
    tick = threading.Thread(target=lambda: out.update(mp.tick(graph=graph, chat=chat, now=NOW)))
    tick.start()
    assert entered.wait(10)
    gate = threading.Thread(target=lambda: box.update(g=_gate([msg], graph=graph, chat=chat,
                                                              budget_s=20)))
    gate.start()
    # A bounded wait that proves nothing happens: with the tick's call
    # still open, the gate does not reach the model.
    end = time.monotonic() + 1.0
    while time.monotonic() < end and len(calls) < 2:
        time.sleep(0.02)
    release.set()
    tick.join(20)
    gate.join(30)
    assert len(calls) == 1
    recs = [r for r in rl.read(mp.EXTRACTIONS) if r.get("key") == mp.message_key(msg)]
    assert len(recs) == 1 and recs[0]["status"] == "ok"
    assert out["ok"] == 1
    g = box["g"]
    assert not g.held and g.record_fields(_item("form-1", "c-form"))["ask"] == "Send the form."


def test_the_gate_reads_mail_of_an_outage_once_the_model_is_back(store, quiet_tick):
    """While the server is down the mail is held, with no text shown, and
    one more try a run is all the waiting mail costs. The first run with a
    working model reads it."""
    msgs = [_full_msg(f"o{i}", f"c{i}") for i in range(6)]
    for i, m in enumerate(msgs):
        m["receivedDateTime"] = _iso(NOW - timedelta(minutes=30 + i))
    graph, asked = _Graph(msgs), []

    def down(messages, **kw):
        asked.append(1)
        raise rl.RemoteLLMError("request failed: <urlopen error [Errno 111] Connection refused>")
    g = _gate(msgs, graph=graph, chat=down)
    assert len(asked) == 6 and len(g.held) == 0
    assert g.items([_item("o1", "c1")]) == [] and g.held == {"o1"} and g.ready(msgs) == []
    del asked[:]
    late = _gate(msgs, graph=graph, chat=down, now=NOW + timedelta(hours=5))
    assert 1 <= len(asked) <= rl.max_parallel(rl.config())
    out = late.items([_item("o1", "c1")])
    assert out[0]["remote_unread"] and "RAW" not in json.dumps(out)
    g = _gate(msgs, graph=graph, chat=lambda messages, **kw: (dict(RESULT), {"latency_ms": 5}))
    assert g.record_fields(_item("o1", "c1"))["ask"] == "Send the form."
    assert len(g.items([_item(m["id"], m["conversationId"]) for m in msgs])) == 6


def test_the_gate_reads_new_mail_before_mail_that_waits(store, quiet_tick, monkeypatch):
    monkeypatch.setattr(rl, "max_parallel", lambda cfg=None: 1)
    old, new, asked = _full_msg("w-old", "c-old"), _full_msg("w-new", "c-new"), []

    def down(messages, **kw):
        raise rl.RemoteLLMError("HTTP 502: no answer from the backend")
    _gate([old], graph=_Graph([old]), chat=down)

    class Graph(_Graph):
        def get_message_full(self, mid):
            asked.append(mid)
            return super().get_message_full(mid)
    _gate([old, new], graph=Graph([old, new]), chat=lambda messages, **kw: (dict(RESULT), {"latency_ms": 5}))
    assert asked == ["w-new", "w-old"]


def test_the_gate_leaves_an_answer_it_cannot_use_to_the_tick(store, quiet_tick):
    msg, asked = _full_msg("bad-1"), []

    def chat(messages, **kw):
        asked.append(1)
        raise rl.ModelOutputError("completion is not valid JSON")
    for _ in range(2):
        g = _gate([msg], graph=_Graph([msg]), chat=chat)
        assert g.items([_item("bad-1", "c-form")]) == []
    assert len(asked) == 1


def test_a_copy_of_a_read_message_in_a_second_folder_is_not_read_again(store, quiet_tick):
    """A copy in a second folder shares the message's key under another
    id. The gate looked records up by id alone, so it read the copy again
    on every run while the tick kept the other id's record latest."""
    a = _full_msg("copy-a")
    b = dict(_full_msg("copy-b"))
    calls = []

    def chat(messages, **kw):
        calls.append(1)
        return dict(RESULT), {"latency_ms": 5}

    mp.tick(graph=_Graph([a]), chat=chat, now=NOW)
    for _ in range(3):
        g = _gate([a, b], graph=_Graph([a, b]), chat=chat, budget_s=10)
        assert not g.held
    mp.tick(graph=_Graph([a, b]), chat=chat, now=NOW)
    assert len(calls) == 1
    idx = mp.load_index()
    assert idx["by_id"]["copy-a"]["result"]["ask"] == idx["by_id"]["copy-b"]["result"]["ask"]
