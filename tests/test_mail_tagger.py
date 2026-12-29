"""mail_tagger: the vocabulary gate, the merge with the user's own
categories, the model-output parser, and the two passes on injected
Graph data."""
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preprocessor"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import academic_vocabulary  # noqa: E402
academic_vocabulary.use()  # the cases use the academic topics and domains
import mail_tagger as mt  # noqa: E402
from owner_answer import ask_once  # noqa: E402

NOW = datetime(2026, 10, 5, 16, 0, tzinfo=timezone.utc)
VOCAB = [{"id": "robo-5000", "name": "ROBO 5000", "domain": "teaching", "status": "active"},
         {"id": "bs-ai", "name": "BS in AI", "domain": "service", "status": "active"}]
IDS = {v["id"] for v in VOCAB}


def _msg(i, frm="yael.quillon56@example.edu", subject="s", cats=None, cid="c1"):
    return {"id": f"m{i}", "subject": subject, "conversationId": cid,
            "from": {"emailAddress": {"address": frm}},
            "toRecipients": [{"emailAddress": {"address": "wren.fairbanks84@example.edu"}}],
            "ccRecipients": [], "bodyPreview": "hello", "receivedDateTime": "2026-10-05T15:00:00Z",
            "hasAttachments": False, "categories": cats or []}


def test_validate_keeps_only_vocabulary():
    assert mt.validate({"project": "robo-5000", "state": ["needs-reply", "deadline"],
                        "topic": "lor"}, IDS) == ["auto-tagged", "robo-5000", "needs-reply", "deadline", "lor"]
    # an invented project and topic vanish; a domain word is accepted
    assert mt.validate({"project": "made-up", "state": "fyi", "topic": "nonsense"}, IDS) == ["auto-tagged", "fyi"]
    assert mt.validate({"project": "service", "state": ["todo"]}, IDS) == ["auto-tagged", "service", "todo"]
    # no legal state tag: unusable
    assert mt.validate({"project": "bs-ai", "state": ["later"]}, IDS) is None
    assert mt.validate("garbage", IDS) is None


def test_merge_keeps_user_categories_and_replaces_state():
    assert mt.merge(["Red category", "needs-reply", "auto-tagged"],
                    ["auto-tagged", "bs-ai", "fyi"]) == ["Red category", "auto-tagged", "bs-ai", "fyi"]


def test_parse_verdicts_tolerates_fence_and_prose():
    text = 'Here you go:\n```json\n{"tags": {"0": {"project": "bs-ai", "state": ["fyi"], "topic": null}}}\n```'
    assert mt.parse_verdicts(text) == {"0": {"project": "bs-ai", "state": ["fyi"], "topic": None}}
    assert mt.parse_verdicts("no json here") == {}
    assert mt.parse_verdicts({"tags": {"1": {"state": "todo"}}}) == {"1": {"state": "todo"}}


class FakeGraph:
    def __init__(self, inbox_by_conv=None):
        self.patches = []
        self.inbox_by_conv = inbox_by_conv or {}

    def graph_patch(self, endpoint, body):
        self.patches.append((endpoint, body["categories"]))
        return {"id": endpoint.rsplit("/", 1)[-1], **body}

    def graph_get(self, url, params=None):
        for cid, rows in self.inbox_by_conv.items():
            if cid in url + str(params or ""):
                return {"value": rows}
        return {"value": []}

    # graph_client's named functions, over the two calls above
    def set_categories(self, mid, cats):
        return self.graph_patch(f"/me/messages/{mid}", {"categories": list(cats)})

    def get_folder_conversation(self, folder, cid, fields, top=50):
        return self.graph_get(f"/me/mailFolders/{folder}/messages", {
            "$filter": f"conversationId eq '{cid}'", "$select": ",".join(fields),
            "$top": top}).get("value", [])


def test_tag_messages_tags_untagged_rows_and_retries_failures(tmp_path):
    g = FakeGraph()
    state = mt._empty_state()
    msgs = [_msg(0, subject="Quote request"), _msg(1, cats=["auto-tagged", "fyi"]), _msg(2)]
    seen = {}

    def asker(prompt):
        seen["prompt"] = prompt
        return ({"0": {"project": "bs-ai", "state": ["needs-reply"], "topic": "purchasing"},
                 "1": {"project": "x", "state": ["nope"]}}, {"cost_usd": 0.001})

    s = mt.tag_messages(msgs, graph=g, state=state, dry_run=False, now=NOW, vocab=VOCAB,
                        asker=asker, log_path=tmp_path / "log.jsonl")
    # m1 already carried the marker and was skipped; m0 tagged; m2 had no verdict -> failure counted
    assert s["tagged"] == 1 and s["skipped"] == 1 and s["failed"] == 1
    assert g.patches == [("/me/messages/m0", ["auto-tagged", "bs-ai", "needs-reply", "purchasing"])]
    assert state["failures"] == {"m2": 1}
    assert "m0" in state["recent"]
    assert "Quote request" in seen["prompt"] and "robo-5000 | ROBO 5000" in seen["prompt"]
    lines = (tmp_path / "log.jsonl").read_text().splitlines()
    assert json.loads(lines[0])["event"] == "tagged"
    assert json.loads(lines[0])["conversation_id"] == "c1"


def test_project_votes_read_the_log_by_message_and_conversation(tmp_path):
    log = tmp_path / "log.jsonl"
    recs = [
        {"event": "tagged", "id": "m0", "conversation_id": "c1",
         "cats": ["auto-tagged", "robo-5000", "fyi"]},
        {"event": "tagged", "id": "m1", "conversation_id": "c2", "cats": ["auto-tagged", "needs-reply"]},
        {"event": "tagged", "id": "m2", "cats": ["auto-tagged"]},              # never answered
        {"event": "tagged", "id": "m3", "cats": ["auto-tagged", "old-closed", "todo"]},
        {"event": "flipped", "id": "m4", "cats": ["bs-ai"]},
    ]
    log.write_text("\n".join(json.dumps(r) for r in recs) + "\nnot json\n")
    v = mt.project_votes(IDS, path=log)
    assert v["messages"] == {"m0": "robo-5000", "m1": "", "m3": ""}
    assert v["conversations"] == {"c1": "robo-5000", "c2": ""}
    # the message's own call first, then its conversation; else no call
    assert mt.call_for(v, "m1", "c1") == ""
    assert mt.call_for(v, "m-unknown", "c1") == "robo-5000"
    assert mt.call_for(v, "m2", "c-unknown") is None
    assert mt.project_votes(IDS, path=tmp_path / "absent.jsonl") == {"messages": {},
                                                                      "conversations": {}}


def test_tag_messages_gives_up_with_marker_after_retry_limit(tmp_path):
    g = FakeGraph()
    state = mt._empty_state()
    state["failures"]["m0"] = mt.RETRY_LIMIT - 1
    s = mt.tag_messages([_msg(0)], graph=g, state=state, dry_run=False, now=NOW, vocab=VOCAB,
                        asker=lambda p: ({"0": {"project": "x", "state": ["nope"]}}, {}),
                        log_path=tmp_path / "log.jsonl")
    assert s["tagged"] == 1
    assert g.patches == [("/me/messages/m0", ["auto-tagged"])]


def test_flip_answered_swaps_needs_reply_for_awaiting_only_before_the_send(tmp_path):
    g = FakeGraph({"c1": [
        {"id": "m0", "subject": "s", "receivedDateTime": "2026-10-05T10:00:00Z",
         "categories": ["auto-tagged", "bs-ai", "needs-reply"]},
        {"id": "m1", "subject": "t", "receivedDateTime": "2026-10-05T10:00:00Z",
         "categories": ["auto-tagged", "fyi"]},
        {"id": "m2", "subject": "u", "receivedDateTime": "2026-10-05T13:00:00Z",
         "categories": ["auto-tagged", "bs-ai", "needs-reply"]},   # arrived after the send
    ]})
    sent = [{"conversationId": "c1", "sentDateTime": "2026-10-05T11:00:00Z"},
            {"conversationId": "c1", "sentDateTime": "2026-10-05T12:00:00Z"},
            {"conversationId": "c9", "sentDateTime": "2026-10-05T12:00:00Z"}]
    s = mt.flip_answered(sent, graph=g, dry_run=False, now=NOW, log_path=tmp_path / "log.jsonl")
    assert s["flipped"] == 1 and s["conversations"] == 2
    assert g.patches == [("/me/messages/m0", ["auto-tagged", "bs-ai", "awaiting-reply"])]


def test_tick_dry_run_writes_nothing(tmp_path):
    g = FakeGraph()
    s = mt.tick(dry_run=True, graph=g, now=NOW, state_path=tmp_path / "st.json",
                log_path=tmp_path / "log.jsonl", inbox=[_msg(0)], sent=[],
                asker=lambda p: ({"0": {"project": "teaching", "state": ["fyi"]}}, {}), vocab=VOCAB)
    assert s["tag"]["tagged"] == 1 and g.patches == []
    assert not (tmp_path / "st.json").exists()


def test_sender_topic_hints_feed_the_prompt_and_labels_are_remembered(tmp_path):
    g = FakeGraph()
    state = mt._empty_state()
    state["senders"]["bri.foxworth13@example.org"] = {"cats": ["auto-tagged", "front-range-consortium", "fyi", "funding"], "at": "2026-10-01T00:00:00Z"}
    seen = {}

    def asker(prompt):
        seen["prompt"] = prompt
        return ({"0": {"project": "bs-ai", "state": ["fyi"]}}, {})

    mt.tag_messages([_msg(0, frm="bri.foxworth13@example.org")], graph=g, state=state, dry_run=False, now=NOW,
                    vocab=VOCAB, asker=asker, log_path=tmp_path / "log.jsonl")
    # the topic carries over; the project call does not follow the sender
    assert "bri.foxworth13@example.org: funding" in seen["prompt"]
    assert "front-range-consortium" not in seen["prompt"]
    assert state["senders"]["bri.foxworth13@example.org"]["cats"] == ["auto-tagged", "bs-ai", "fyi"]


def test_project_lines_carry_parent_aliases_people_and_summary():
    """The model tells projects apart by more than a name: the parent, the
    aliases, the members' addresses and the first sentence of the summary.
    Fields left empty stay out of the line; dormant projects stay out of
    the prompt."""
    vocab = [{"id": "ai-dir", "name": "AI Faculty Director", "domain": "service", "status": "active"},
             {"id": "bs-ai", "name": "BS in AI", "domain": "service", "status": "active",
              "parent": "ai-dir", "aliases": "BS-AIE", "people": ["tamsin.rook@example.edu"],
              "about": "The new undergraduate degree."},
             {"id": "old-grant", "name": "Old grant", "domain": "research", "status": "dormant"}]
    prompt = mt.build_prompt([mt.compact(_msg(0), 0, set())], vocab)
    assert "\nai-dir | AI Faculty Director | service\n" in prompt
    assert ("bs-ai | BS in AI | service | under: ai-dir | aka: BS-AIE | "
            "people: tamsin.rook@example.edu | The new undergraduate degree.") in prompt
    assert "old-grant" not in prompt
    assert mt._first_sentence("Two tracks. The second starts in fall.") == "Two tracks."
    assert mt._first_sentence("x" * 200, cap=20) == "x" * 17 + "..."


# ── the throttle backoff ──────────────────────────────────────────────

import retry_policy  # noqa: E402


class _Resp429:
    status_code = 429


class ThrottledGraph(FakeGraph):
    """Graph whose folder reads answer 429 ("raise"), answer while counting
    a 429 another read of the tick met ("swallow"), or answer ("ok")."""

    def __init__(self, mode="raise"):
        super().__init__()
        self.mode = mode
        self.reads = 0
        self.count = 0

    def list_folder_messages(self, folder, **kw):
        self.reads += 1
        if self.mode == "raise":
            import requests
            err = requests.exceptions.HTTPError("429")
            err.response = _Resp429()
            raise err
        if self.mode == "swallow":
            self.count += 1
        return [], False

    def throttled_calls(self):
        return self.count


def _guarded(g, tmp_path, **kw):
    return mt.guarded_tick(graph=g, now=NOW, state_path=tmp_path / "st.json",
                           log_path=tmp_path / "log.jsonl", router=lambda *a, **k: {},
                           asker=lambda p: ({}, {}), vocab=VOCAB, **kw)


def test_a_throttled_tick_makes_the_next_three_skip(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(retry_policy, "TICK_BACKOFF_FILE", tmp_path / "tick-backoff.json")
    g = ThrottledGraph()
    assert _guarded(g, tmp_path) == (None, 1)
    out = capsys.readouterr().out
    assert "HTTP 429" in out and "skipping the next 3 ticks" in out
    assert "Traceback" not in out
    for left in (2, 1, 0):
        assert _guarded(g, tmp_path) == (None, 0)
        lines = capsys.readouterr().out.strip().splitlines()
        assert len(lines) == 1 and f"skipped; Graph throttled a recent tick ({left} more to skip)" in lines[0]
    assert g.reads == 1                        # the skipped ticks never asked Graph
    g.mode = "ok"
    summary, rc = _guarded(g, tmp_path)         # the fourth tick runs
    assert rc == 0 and g.reads > 1 and summary["inbox_rows"] == 0
    assert retry_policy.TickBackoff(mt.BACKOFF_JOB).pending() == 0


def test_a_429_the_tick_swallowed_starts_the_backoff_too(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(retry_policy, "TICK_BACKOFF_FILE", tmp_path / "tick-backoff.json")
    g = ThrottledGraph("swallow")
    summary, rc = _guarded(g, tmp_path)
    assert rc == 0 and summary["inbox_rows"] == 0
    assert "skipping the next 3 ticks" in capsys.readouterr().out
    assert retry_policy.TickBackoff(mt.BACKOFF_JOB).pending() == 3


def test_a_dry_run_neither_skips_nor_starts_the_backoff(tmp_path, monkeypatch):
    monkeypatch.setattr(retry_policy, "TICK_BACKOFF_FILE", tmp_path / "tick-backoff.json")
    assert _guarded(ThrottledGraph(), tmp_path, dry_run=True) == (None, 1)
    assert retry_policy.TickBackoff(mt.BACKOFF_JOB).pending() == 0


def test_an_open_breaker_ends_the_tick_in_one_line(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(retry_policy, "TICK_BACKOFF_FILE", tmp_path / "tick-backoff.json")

    class Closed(FakeGraph):
        def list_folder_messages(self, folder, **kw):
            raise retry_policy.CircuitOpen("graph-background circuit open (3 consecutive failures)",
                                           service="graph-background")
    assert _guarded(Closed(), tmp_path) == (None, 1)
    out = capsys.readouterr().out.strip().splitlines()
    assert len(out) == 1 and "graph-background circuit open" in out[0]
    # an open breaker is no throttled answer: nothing to skip
    assert retry_policy.TickBackoff(mt.BACKOFF_JOB).pending() == 0


# ── mail the model gives no answer for ────────────────────────────────

T0 = datetime(2026, 10, 5, 8, 0, tzinfo=timezone.utc)


def _mail(i, at, cid=None, **kw):
    return {**_msg(i, cid=cid or f"c{i}", **kw), "receivedDateTime": mt._iso(at)}


class NoAnswer(Exception):
    def __init__(self, status):
        super().__init__(str(status))
        self.response = type("R", (), {"status_code": status})()


class Box(FakeGraph):
    """An inbox and Sent Items over time: a listing gives the newest `top`
    rows since `since`, `page` of them at most, and a tag stays on its
    message. `reads` holds the ids read one by one; `fail` maps an id to the
    status its read answers with. `windows` holds the start of each listing
    by id, `threads` each thread read; `broken` maps a folder to the error its
    listing by id ends with."""

    def __init__(self, inbox=(), sent=(), page=1000):
        super().__init__()
        self.inbox, self.sent, self.asks = list(inbox), list(sent), []
        self.page, self.reads, self.fail, self.moved = page, [], {}, []
        self.windows, self.threads, self.broken = [], [], {}

    def get_folder(self, name):
        return {"id": f"id-of-{name}"}

    def get_message_fields(self, mid, fields):
        self.reads.append(mid)
        if mid in self.fail:
            raise NoAnswer(self.fail[mid])
        for folder, rows in (("inbox", self.inbox), ("archive", self.moved)):
            for m in rows:
                if m["id"] == mid:
                    return {**{k: v for k, v in m.items() if k in fields}, "parentFolderId": f"id-of-{folder}"}
        raise NoAnswer(404)

    def list_folder_messages(self, folder, top=25, order_by="receivedDateTime", since=None):
        self.asks.append((folder, top, since))
        rows = self.inbox if folder == "inbox" else self.sent
        rows = sorted((m for m in rows if not since or m[order_by] >= since),
                      key=lambda m: m[order_by], reverse=True)
        top = min(top, self.page)
        return [dict(m) for m in rows[:top]], len(rows) > top

    def list_folder_ids(self, folder, since, order_by="receivedDateTime"):
        self.windows.append((folder, since))
        if folder in self.broken:
            raise self.broken[folder]
        rows = [m for m in (self.inbox if folder == "inbox" else self.sent) if m[order_by] >= since]
        return [{"id": m["id"], "conversationId": m["conversationId"]}
                for m in sorted(rows, key=lambda m: m[order_by], reverse=True)]

    def set_categories(self, mid, cats):
        super().set_categories(mid, cats)
        next(m for m in self.inbox if m["id"] == mid)["categories"] = list(cats)

    def get_folder_conversation(self, folder, cid, fields, top=50):
        self.threads.append((folder, cid))
        return [dict(m) for m in (self.inbox if folder == "inbox" else self.sent) if m["conversationId"] == cid]

    def tags(self, i):
        return next(m for m in self.inbox if m["id"] == f"m{i}")["categories"]


class Model:
    """A model that is up or down; `calls` holds the subjects of each call."""

    def __init__(self, down="", state="fyi", **more):
        self.down, self.state, self.calls, self.more = down, state, [], more

    def __call__(self, prompt):
        subjects = re.findall(r'"subject": "([^"]*)"', prompt)
        self.calls.append(subjects)
        if self.down or "poison" in subjects:
            return {}, {"failed": self.down or "error"}
        return {str(i): {"project": "bs-ai", "state": [self.state], **self.more} for i in range(len(subjects))}, {}


@pytest.fixture
def run(tmp_path, monkeypatch):
    ask_once(monkeypatch, mt._owner_trust)
    monkeypatch.setattr(mt, "_hosted_tagger", lambda: True)
    monkeypatch.setattr(mt, "kept_ids", lambda msgs, cfg=None: set())
    monkeypatch.setattr(mt, "_no_local_tagger", lambda: False)
    routed = []

    def tick(box, model, at, **kw):
        kw.setdefault("router", lambda inbox, **k: routed.append((inbox, k)) or {})
        return mt.tick(graph=box, now=at, state_path=tmp_path / "st.json", vocab=VOCAB,
                       log_path=tmp_path / "log.jsonl", asker=model, **kw)
    tick.state = lambda: mt.load_state(tmp_path / "st.json")
    tick.path, tick.routed = tmp_path / "st.json", routed
    return tick


def _ticks(run, box, model, start, end, step=2):
    at = start
    while at < end:
        run(box, model, at)
        at += timedelta(minutes=step)
    return at


@pytest.mark.parametrize("kind", ["limit", "sign-in", "timeout", "error"])
def test_mail_that_got_no_answer_is_sorted_when_the_model_is_back(run, kind):
    """An outage much longer than the tick's own window costs the messages
    none of their attempts, and the first ask after it reaches them."""
    box, model = Box([_mail(0, T0 - timedelta(minutes=1)), _mail(1, T0 + timedelta(hours=2))]), Model(kind)
    back = _ticks(run, box, model, T0, T0 + timedelta(hours=5))
    assert box.patches == [] and run.state()["failures"] == {}
    assert set(run.state()["waiting"]) == {"m0", "m1"}
    model.down = ""
    _ticks(run, box, model, back, back + timedelta(minutes=mt.RETRY_MAX_MIN + 2))
    assert box.tags(0) == box.tags(1) == ["auto-tagged", "bs-ai", "fyi"]
    st = run.state()
    assert st["waiting"] == {} and st["pause"] == {}
    # The tick after it reads its own small window alone.
    box.asks.clear(), box.reads.clear()
    run(box, model, back + timedelta(hours=1))
    assert box.asks[0][1] == 100 and box.reads == []


def test_an_outage_costs_few_calls_and_one_a_tick(run):
    box = Box([_mail(i, T0 - timedelta(minutes=1)) for i in range(60)])
    model = Model("limit")
    run(box, model, T0)
    assert len(model.calls) == 1, "three batches, and the first gave nothing"
    assert len(run.state()["waiting"]) == 60
    box.inbox.append(_mail(99, T0 + timedelta(minutes=5)))
    _ticks(run, box, model, T0 + timedelta(minutes=2), T0 + timedelta(hours=2))
    assert len(model.calls) <= 12, "60 ticks"
    gaps = run.state()["pause"]["hosted"]
    assert gaps["all"] is True


def test_new_mail_is_still_asked_for_when_the_failure_says_nothing_about_the_next_call(run):
    box, model = Box([_mail(0, T0, subject="poison")]), Model()
    run(box, model, T0)
    run(box, model, T0 + timedelta(minutes=2))
    box.inbox.append(_mail(1, T0 + timedelta(minutes=3)))
    s = run(box, model, T0 + timedelta(minutes=4))
    assert box.tags(1) and s["tag"]["waiting"] == 1
    assert model.calls[-1] == ["s"], "never in one batch with the mail that failed"


def test_a_backlog_is_taken_a_few_batches_a_tick(run):
    box = Box([_mail(i, T0 - timedelta(seconds=i)) for i in range(100)])
    model = Model("limit")
    run(box, model, T0)
    box.inbox += [_mail(200 + i, T0 + timedelta(minutes=1, seconds=i)) for i in range(80)]
    run(box, model, T0 + timedelta(minutes=2))
    model.down, model.calls = "", []
    at = T0 + timedelta(minutes=20)
    s = run(box, model, at)
    assert len(model.calls) == mt.TICK_BATCHES and s["tag"]["tagged"] == 100
    assert s["tag"]["waiting"] == 80
    s = run(box, model, at + timedelta(minutes=2))
    assert s["tag"]["tagged"] == 80 and run.state()["waiting"] == {}


def test_mail_that_makes_the_model_fail_each_time_ends_with_the_marker_alone(run):
    """About two days of failures of its own batch, and few calls for them."""
    box, model = Box([_mail(0, T0, subject="poison")]), Model()
    at = _ticks(run, box, model, T0, T0 + timedelta(days=1, hours=18))
    assert box.patches == []
    _ticks(run, box, model, at, T0 + timedelta(days=2, hours=6))
    assert box.tags(0) == ["auto-tagged"]
    assert run.state()["waiting"] == {} and len(model.calls) == mt.WAIT_TRIES


def test_one_message_that_makes_the_model_fail_does_not_keep_the_others(run):
    """It is parted from the 24 beside it in a few asks, and it alone ends
    with the marker."""
    box = Box([_mail(i, T0 - timedelta(seconds=i), subject="poison" if i == 7 else "s") for i in range(25)])
    model = Model()
    at = _ticks(run, box, model, T0, T0 + timedelta(hours=2))
    assert all("bs-ai" in m["categories"] for m in box.inbox if m["id"] != "m7")
    assert set(run.state()["waiting"]) == {"m7"} and len(model.calls) < 25
    _ticks(run, box, model, at, T0 + timedelta(days=3))
    assert box.tags(7) == ["auto-tagged"] and run.state()["pause"]["hosted"]["size"] == 1


def test_after_hours_of_failures_the_mail_is_asked_for_in_whole_batches_again(run):
    """The model was down in a way the mail could have caused: the batches
    shrink, and grow back with the answers."""
    box, model = Box([_mail(i, T0 - timedelta(seconds=i)) for i in range(100)]), Model("timeout")
    at = _ticks(run, box, model, T0, T0 + timedelta(hours=8))
    assert [len(c) for c in model.calls[:6]] == [25, 12, 6, 3, 1, 1]
    model.down, model.calls = "", []
    _ticks(run, box, model, at, at + timedelta(minutes=45))
    assert all(m["categories"] for m in box.inbox) and run.state()["pause"] == {}
    assert [len(c) for c in model.calls] == [1, 2, 4, 8, 16, 25, 25, 19]


def test_an_outage_that_no_mail_can_cause_leaves_the_batches_whole(run):
    box, model = Box([_mail(i, T0 - timedelta(seconds=i)) for i in range(60)]), Model("limit")
    _ticks(run, box, model, T0, T0 + timedelta(hours=3))
    assert {len(c) for c in model.calls} == {25}


@pytest.mark.parametrize("kind", ["limit", "sign-in", "busy", "missing", "permission"])
def test_a_long_outage_never_ends_the_wait(run, kind):
    """A model that answers nobody says nothing about the mail: five days of
    it, and one failure of another kind after it, leave the mail to wait."""
    box, model = Box([_mail(0, T0)]), Model(kind)
    at = _ticks(run, box, model, T0, T0 + timedelta(days=5), step=10)
    model.down = "error"
    at = _ticks(run, box, model, at, at + timedelta(hours=1))
    assert box.patches == []
    model.down = ""
    _ticks(run, box, model, at, at + timedelta(minutes=mt.RETRY_MAX_MIN + 2))
    assert box.tags(0) == ["auto-tagged", "bs-ai", "fyi"]


def test_mail_with_no_answer_for_the_longest_wait_is_left_to_a_backfill(run, capsys):
    box, model = Box([_mail(0, T0)]), Model("sign-in")
    run(box, model, T0)
    run(box, model, T0 + mt.WAIT_KEEP - timedelta(hours=1))
    assert set(run.state()["waiting"]) == {"m0"}
    run(box, model, T0 + mt.WAIT_KEEP + timedelta(hours=1))
    assert run.state()["waiting"] == {} and box.patches == []
    assert "1 message(s) got no tag" in capsys.readouterr().err


def test_a_backlog_larger_than_a_page_of_the_mailbox_is_all_sorted(run):
    """The listing answers with the newest 30 messages at most, while 130
    wait: no waiting message is lost and each one gets its tags."""
    box = Box([_mail(0, T0 - timedelta(minutes=1))], page=30)
    model, at = Model("limit"), T0
    for i in range(1, 131):
        box.inbox.append(_mail(i, at))
        run(box, model, at)
        at += timedelta(minutes=2)
    assert len(run.state()["waiting"]) == 131
    assert len(box.reads) <= 25 * len(model.calls), "an outage reads one batch for each ask"
    model.down = ""
    _ticks(run, box, model, at, at + timedelta(minutes=30))
    assert all(m["categories"] for m in box.inbox) and run.state()["waiting"] == {}


def test_waiting_mail_is_dropped_only_when_it_is_seen_to_be_gone(run):
    """Deleted, moved or tagged by hand: it waits no more. A read that fails
    in another way says nothing, and the mail waits on."""
    box, model = Box([_mail(i, T0) for i in range(5)]), Model("limit")
    run(box, model, T0)
    run(box, model, T0 + timedelta(minutes=30))                  # the listing no longer holds them
    m0, m1, m2, m3, m4 = box.inbox
    box.inbox, box.moved = [m2, m3, m4], [m1]                    # m0 deleted, m1 moved
    m2["categories"] = ["auto-tagged", "fyi"]
    box.fail = {"m3": 503}
    model.down, model.calls = "", []
    run(box, model, T0 + timedelta(hours=1))
    assert set(run.state()["waiting"]) == {"m3"} and box.tags(4) and len(model.calls) == 1
    box.fail = {}
    run(box, model, T0 + timedelta(hours=1, minutes=mt.RETRY_MAX_MIN))
    assert box.tags(3) and run.state()["waiting"] == {}


def test_a_throttled_mailbox_is_not_asked_for_each_waiting_message(run):
    box, model = Box([_mail(i, T0) for i in range(20)]), Model("limit")
    run(box, model, T0)
    run(box, model, T0 + timedelta(minutes=30))
    for status, reads in ((429, 1), (503, mt.RETRY_LIMIT)):          # a 429 is no fault of the message
        box.reads, box.fail = [], {m["id"]: status for m in box.inbox}
        run(box, model, T0 + timedelta(hours=1))
        assert len(box.reads) == reads and len(run.state()["waiting"]) == 20


# ── a plugin's copy that failed ───────────────────────────────────────

class CopyBox(Box):
    """A mailbox whose read of a whole message, which the copy needs, fails
    while `down` holds; `copied` counts those reads."""
    down, copied = True, 0

    def get_message_fields(self, mid, fields):
        if "body" not in fields:
            return super().get_message_fields(mid, fields)
        self.copied += 1
        if self.down:
            raise NoAnswer(503)
        return {"id": mid, "internetMessageHeaders": [{"name": "List-Id", "value": "x"}],
                "body": {"contentType": "text", "content": "b"}}


@pytest.fixture
def copies(run, tmp_path, monkeypatch):
    """Ticks that hand the mail tagged hiring to one plugin; `.queue()` gives
    the ids that arrived."""
    import plugin_mail
    monkeypatch.setattr(plugin_mail._rio, "_owner_check", lambda: False)
    trigger = {"id": "t", "from": [], "topics": ["hiring"], "subject": [], "exclude_from": [], "bulk": True}

    def router(msgs, **kw):
        return plugin_mail.route(msgs, triggers=[("p", "agent", trigger)], base=tmp_path, ea_dir=tmp_path / "ea",
                                 cfg={}, **kw)

    def tick(box, model, at, **kw):
        return run(box, model, at, router=router, **kw)
    tick.state, tick.queue = run.state, lambda: [
        r["id"] for r in plugin_mail._read_owner_json(plugin_mail.queue_path("p", tmp_path), [])]
    return tick


def _late_tags(copies, n=1):
    """Mail that got its topic hours after it arrived, and whose copy to the
    plugin failed then."""
    box, model = CopyBox([_mail(i, T0) for i in range(n)]), Model("limit", topic="hiring")
    copies(box, model, T0)
    model.down, at = "", T0 + timedelta(hours=5)
    copies(box, model, at)
    assert box.tags(0) and copies.queue() == [] and len(copies.state()["copies"]) == n
    return box, model, at


def test_a_copy_that_failed_after_a_long_wait_is_made_once_by_a_later_tick(copies):
    box, model, at = _late_tags(copies)
    box.down, asked = False, len(model.calls)
    copies(box, model, at + timedelta(minutes=mt.RETRY_MAX_MIN), dry_run=True)
    assert copies.queue() == [] and copies.state()["copies"], "a dry run changes nothing"
    _ticks(copies, box, model, at + timedelta(minutes=2), at + timedelta(minutes=mt.RETRY_MAX_MIN + 2))
    assert copies.queue() == ["m0"] and copies.state()["copies"] == {}
    assert len(model.calls) == asked and box.copied == 3


def test_a_copy_ends_with_the_message_or_after_a_day(copies):
    box, model, at = _late_tags(copies, n=3)
    box.inbox, box.moved = box.inbox[2:], [box.inbox[1]]         # m0 deleted, m1 moved
    copies(box, model, at + timedelta(minutes=mt.RETRY_MAX_MIN))
    assert set(copies.state()["copies"]) == {"m2"}
    copies(box, model, at + mt.COPY_KEEP + timedelta(minutes=2))
    assert copies.state()["copies"] == {}


def test_waiting_mail_is_read_with_the_fields_of_a_listing():
    import graph_client
    assert {*mt.WAIT_FIELDS} == {*graph_client.MAIL_FIELDS.split(","), "parentFolderId"}


def test_steady_new_mail_does_not_ask_again_sooner_for_mail_that_fails(run):
    """New mail that is answered every four minutes says nothing about the
    message whose own batch fails: that one keeps its longer pause."""
    box, model = Box([_mail(0, T0, subject="poison")]), Model()
    for k in range(6 * 30):
        at = T0 + timedelta(minutes=2 * k)
        if k and k % 2 == 0:
            box.inbox.append(_mail(k, at - timedelta(seconds=30)))
        run(box, model, at)
    assert all(m["categories"] for m in box.inbox[1:])
    assert sum(c == ["poison"] for c in model.calls) <= 6 * 60 / (mt.RETRY_MAX_MIN - 1) + 4
    assert run.state()["pause"]["hosted"]["n"] > 10


def test_the_pause_ends_when_no_mail_waits_for_that_model(run):
    box, model = Box([_mail(0, T0, subject="poison")]), Model()
    run(box, model, T0)
    box.inbox[0]["categories"] = ["auto-tagged"]                 # settled elsewhere
    box.inbox.append(_mail(1, T0 + timedelta(minutes=1)))
    run(box, model, T0 + timedelta(minutes=2))
    assert box.tags(1) and run.state()["pause"] == {}


def _state(tmp_path, tries, **pause):
    st = mt._empty_state()
    st["waiting"] = {f"m{i}": {"since": mt._iso(T0), "received": mt._iso(T0 + timedelta(minutes=i)), "who": "hosted",
                               "tries": n} for i, n in enumerate(tries)}
    st["pause"] = pause
    (tmp_path / "st.json").write_text(json.dumps(st))


def test_new_mail_goes_first_then_the_least_failed_then_the_newest(run, tmp_path, monkeypatch):
    monkeypatch.setattr(mt, "BATCH_CAP", 1)
    at = T0 + timedelta(hours=2)
    _state(tmp_path, [3, 0, 0])
    box = Box([_mail(i, T0 + timedelta(minutes=i), subject=f"w{i}") for i in range(3)]
              + [_mail(9, at, subject="new")])
    model = Model()
    run(box, model, at)
    assert model.calls == [["new"], ["w2"], ["w1"], ["w0"]]


def test_a_batch_that_fails_after_an_answer_does_not_stop_the_next_one(run, tmp_path, monkeypatch):
    monkeypatch.setattr(mt, "BATCH_CAP", 1)
    at = T0 + timedelta(hours=2)
    _state(tmp_path, [0, 0, 0])
    box = Box([_mail(i, T0 + timedelta(minutes=i), subject="poison" if i == 1 else f"w{i}") for i in range(3)])
    model = Model()
    run(box, model, at)
    assert model.calls == [["w2"], ["poison"], ["w0"]] and set(run.state()["waiting"]) == {"m1"}
    # The first call of a tick that gives nothing ends the asking.
    _state(tmp_path, [0, 1, 0])
    model, down = Model("timeout"), Box([_mail(i, T0 + timedelta(minutes=i), subject=f"w{i}") for i in range(3)])
    run(down, model, at)
    assert model.calls == [["w2"]]


def test_a_pause_from_a_wrong_clock_holds_nothing(run, tmp_path):
    _state(tmp_path, [0], hosted={"until": mt._iso(T0 + timedelta(days=400)), "n": 1, "all": True})
    box, model = Box([_mail(0, T0)]), Model()
    run(box, model, T0 + timedelta(hours=1))
    assert box.tags(0) and len(model.calls) == 1


class NoWrite(Box):
    """A mailbox that takes no tag for the messages in `refused`, or for any
    message while `refused` is None."""
    refused = None

    def set_categories(self, mid, cats):
        if self.refused is None or mid in self.refused:
            raise NoAnswer(503)
        super().set_categories(mid, cats)


def test_mail_whose_write_failed_past_the_listing_is_tagged_when_writes_work(run):
    """Writes fail for longer than the listing's overlap; the message left it."""
    box, model = NoWrite([_mail(0, T0)]), Model()
    back = _ticks(run, box, model, T0, T0 + timedelta(minutes=16))
    assert box.tags(0) == [] and set(run.state()["waiting"]) == {"m0"} and len(model.calls) == 4
    box.refused = ()
    _ticks(run, box, model, back, back + timedelta(minutes=mt.RETRY_MAX_MIN + 2))
    assert box.tags(0) == ["auto-tagged", "bs-ai", "fyi"] and len(model.calls) == 5
    assert run.state()["waiting"] == {} == run.state()["failures"]


def test_one_failed_write_is_made_again_at_the_next_tick(run):
    box, model = NoWrite([_mail(0, T0), _mail(1, T0)]), Model()
    box.refused = {"m0"}
    run(box, model, T0)
    assert box.tags(1) and set(run.state()["waiting"]) == {"m0"}
    box.refused = ()
    run(box, model, T0 + timedelta(minutes=2))
    assert box.tags(0) and run.state()["waiting"] == {}


def test_a_message_no_write_works_for_costs_a_bounded_number_of_calls(run, capsys):
    """And new mail beside it is tagged in the tick that lists it."""
    box, model = NoWrite([_mail(0, T0, subject="stuck")]), Model()
    box.refused = {"m0"}
    for k in range(1, 30 * 24 * 4):                              # four days
        at = T0 + timedelta(minutes=2 * k)
        if k % 10 == 0:
            box.inbox = [box.inbox[0], _mail(k, at - timedelta(seconds=30))]
        run(box, model, at)
        assert all(m["categories"] for m in box.inbox[1:])
    calls = sum("stuck" in c for c in model.calls)
    assert calls == mt.WAIT_TRIES + mt.RETRY_LIMIT and run.state()["waiting"] == {}
    assert "keeps no tag; `backfill` tags it" in capsys.readouterr().err


@pytest.mark.parametrize("stuck", [1, 2])
def test_new_mail_that_takes_no_tag_does_not_hold_up_the_waiting_mail(run, tmp_path, stuck):
    """As when a person files the new message while the model is asked."""
    _state(tmp_path, [0] * 60)
    at = T0 + timedelta(hours=2)
    box = NoWrite([_mail(i, T0) for i in range(60)] + [_mail(90 + i, at) for i in range(stuck)])
    box.refused = {"m90", "m91"}
    run(box, Model(), at)
    assert all(m["categories"] for m in box.inbox[:60])
    assert len(run.state()["waiting"]) == stuck and run.state()["pause"] == {}


def test_a_steady_flow_of_mail_that_takes_no_tag_does_not_hold_up_the_rest(run):
    """One such message every ten minutes for two hours, then a healthy
    message whose first write fails."""
    box, model = NoWrite(), Model()
    box.refused = {f"m{k}" for k in range(1, 100)}
    for k in range(70):
        at = T0 + timedelta(minutes=2 * k)
        if k % 5 == 0:
            box.inbox.append(_mail(k + 1, at))
        if k == 61:
            box.inbox.append(_mail(0, at))
        box.refused = box.refused | {"m0"} if k == 61 else box.refused - {"m0"}
        run(box, model, at)
        assert k != 61 or "m0" in run.state()["waiting"]
    assert box.tags(0) and "m0" not in run.state()["waiting"]


def test_after_an_outage_a_message_that_takes_no_tag_does_not_go_first_for_hours(run):
    box, model = NoWrite([_mail(i, T0) for i in range(3)]), Model("timeout")
    back = _ticks(run, box, model, T0, T0 + timedelta(hours=24))
    assert run.state()["pause"]["hosted"]["size"] == 1
    model.down, box.refused = "", {"m9"}
    box.inbox.append(_mail(9, back))
    _ticks(run, box, model, back, back + timedelta(hours=1))
    assert box.tags(0) and box.tags(1) and box.tags(2) and set(run.state()["waiting"]) == {"m9"}


def test_one_failed_write_in_a_batch_does_not_pause_the_waiting_mail(run, tmp_path):
    _state(tmp_path, [0] * 26)
    box, model = NoWrite([_mail(i, T0) for i in range(26)]), Model()
    box.refused = {"m25"}
    run(box, model, T0 + timedelta(hours=2))
    assert run.state()["pause"] == {} and set(run.state()["waiting"]) == {"m25"}


def test_a_waiting_batch_that_takes_no_tag_after_written_mail_does_not_stop_the_next(run, tmp_path, monkeypatch):
    monkeypatch.setattr(mt, "BATCH_CAP", 1)
    at = T0 + timedelta(hours=2)
    _state(tmp_path, [0, 0])
    box, model = NoWrite([_mail(i, T0 + timedelta(minutes=i)) for i in range(2)] + [_mail(9, at)]), Model()
    box.refused = {"m1"}
    run(box, model, at)
    assert box.tags(9) and box.tags(0) and set(run.state()["waiting"]) == {"m1"} and len(model.calls) == 3


def test_the_marker_alone_gets_its_tries_when_the_mailbox_refuses_it(run, tmp_path, monkeypatch):
    _state(tmp_path, [mt.WAIT_TRIES - 1])
    box, model, tries = NoWrite([_mail(0, T0, subject="poison")]), Model(), []
    monkeypatch.setattr(mt, "_set", lambda graph, mid, cats: tries.append(cats) or box.set_categories(mid, cats))
    _ticks(run, box, model, T0 + timedelta(hours=1), T0 + timedelta(hours=3))
    assert run.state()["waiting"] == {} and tries == [["auto-tagged"]] * (mt.RETRY_LIMIT + 1)


def test_a_backfill_goes_on_past_a_new_message_that_takes_no_tag(tmp_path):
    _state(tmp_path, [0] * 40)
    box, state = NoWrite([_mail(i, T0) for i in range(41)]), mt.load_state(tmp_path / "st.json")
    box.refused = {"m40"}
    s = mt.tag_messages(box.inbox, graph=box, state=state, dry_run=False, now=T0, vocab=VOCAB, kept=set(),
                        asker=Model(), log_path=tmp_path / "log.jsonl", wait=False)
    assert s["tagged"] == 40 and s["failed"] == 1 and state["waiting"] == {}


def test_a_backfill_with_no_usable_verdict_leaves_nothing_waiting(tmp_path):
    box, state = Box([_mail(0, T0)]), mt._empty_state()
    s = mt.tag_messages(box.inbox, graph=box, state=state, dry_run=False, now=T0, vocab=VOCAB, kept=set(),
                        asker=_nameless, log_path=tmp_path / "log.jsonl", wait=False)
    assert s["failed"] == 1 and state["waiting"] == {}


def test_a_tag_written_by_a_call_that_ended_in_an_error_still_reaches_the_plugin(copies):
    """The next tick finds the message tagged, out of its listing."""
    box, model = CopyBox([_mail(0, T0)]), Model("limit", topic="hiring")
    copies(box, model, T0)
    model.down, box.down, write, at = "", False, box.set_categories, T0 + timedelta(hours=5)

    def set_categories(mid, cats):
        write(mid, cats)
        raise NoAnswer(504)
    box.set_categories = set_categories
    copies(box, model, at)
    assert box.tags(0) and copies.queue() == [] and set(copies.state()["waiting"]) == {"m0"}
    _ticks(copies, box, model, at + timedelta(minutes=2), at + timedelta(minutes=8))
    assert copies.queue() == ["m0"] and copies.state()["waiting"] == {} and box.copied == 1


def test_a_mailbox_that_takes_no_tag_costs_one_call_at_a_time(run):
    box, model = NoWrite([_mail(i, T0) for i in range(90)]), Model()
    run(box, model, T0)
    assert len(model.calls) == 1 and len(run.state()["waiting"]) == 90
    back = _ticks(run, box, model, T0 + timedelta(minutes=2), T0 + timedelta(hours=3))
    assert len(model.calls) <= 15 and max(map(len, model.calls)) == mt.BATCH_CAP
    gone, moved = box.inbox.pop(0), box.inbox.pop(0)             # one deleted, one moved
    box.moved, box.refused = [moved], ()
    _ticks(run, box, model, back, back + timedelta(minutes=mt.RETRY_MAX_MIN + 6))
    assert all(m["categories"] for m in box.inbox) and run.state()["waiting"] == {}
    assert not gone["categories"] and not moved["categories"]


def test_a_backfill_whose_writes_fail_leaves_nothing_behind(tmp_path):
    box, state, model = NoWrite([_mail(i, T0) for i in range(60)]), mt._empty_state(), Model()
    s = mt.tag_messages(box.inbox, graph=box, state=state, dry_run=False, now=T0, vocab=VOCAB, kept=set(),
                        asker=model, log_path=tmp_path / "log.jsonl", wait=False)
    assert len(model.calls) == 1 and s["tagged"] == 0 and state == mt._empty_state()


def test_kept_mail_whose_write_failed_never_goes_to_the_hosted_model(run, monkeypatch):
    monkeypatch.setattr(mt, "kept_ids", lambda msgs, cfg=None: {m["id"] for m in msgs if m["id"] == "m0"})
    local, model = Model(), Model()
    monkeypatch.setattr(mt, "ask_remote", local)
    box = NoWrite([_mail(0, T0, subject="kept"), _mail(1, T0, subject="open")])
    back = _ticks(run, box, model, T0, T0 + timedelta(hours=1))
    assert {i: r["who"] for i, r in run.state()["waiting"].items()} == {"m0": "local", "m1": "hosted"}
    box.refused = ()
    _ticks(run, box, model, back, back + timedelta(minutes=mt.RETRY_MAX_MIN + 2))
    assert box.tags(0) and box.tags(1)
    assert {x for c in model.calls for x in c} == {"open"} and {x for c in local.calls for x in c} == {"kept"}


def test_a_throttled_write_makes_the_next_ticks_skip_and_the_mail_waits(run, tmp_path, monkeypatch):
    monkeypatch.setattr(retry_policy, "TICK_BACKOFF_FILE", tmp_path / "tick-backoff.json")
    box, model = NoWrite([_mail(0, T0)]), Model()
    box.throttled_calls = lambda: 0 if box.refused == () else len(model.calls)

    def guarded(k):
        return mt.guarded_tick(graph=box, now=T0 + timedelta(minutes=2 * k), vocab=VOCAB, asker=model,
                               state_path=run.path, log_path=tmp_path / "log.jsonl", router=lambda *a, **kw: {})
    skips = retry_policy.TICK_SKIPS
    assert guarded(0)[0]["tag"]["failed"] == 1 and set(run.state()["waiting"]) == {"m0"}
    assert [guarded(k) for k in range(1, 1 + skips)] == [(None, 0)] * skips
    box.refused = ()
    assert guarded(1 + skips)[0]["tag"]["tagged"] == 1 and len(model.calls) == 2


def test_failed_writes_on_gmail_lose_no_mail(run, monkeypatch):
    """The real Gmail backend: each label write answers 503 for an hour, and
    meanwhile one message is deleted and one leaves the inbox."""
    from gmail_backend import GmailBackend
    from gmail_stub import FakeGmail, from_graph, http_error
    monkeypatch.setattr("gmail_backend._sleep", lambda s: None)
    svc = FakeGmail({m["id"]: from_graph({**m, "sentDateTime": m["receivedDateTime"]})
                     for m in (_mail(i, T0 - timedelta(minutes=1)) for i in range(4))})
    real, down = svc._call, [True]

    def refuse():
        raise http_error(503)
    svc._call = lambda name, kw, fn: real(name, kw, refuse if down and name == "messages.modify" else fn)
    box, model = GmailBackend("wren.fairbanks84@example.edu", service=svc), Model()
    at = _ticks(run, box, model, T0, T0 + timedelta(hours=1))
    assert set(run.state()["waiting"]) == {"m0", "m1", "m2", "m3"} and len(model.calls) <= 8
    raw = svc.messages_by_id
    del raw["m2"]
    raw["m3"]["labelIds"] = ["UNREAD"]
    down.clear()
    _ticks(run, box, model, at, at + timedelta(minutes=mt.RETRY_MAX_MIN + 2))
    assert run.state()["waiting"] == {} and len(model.calls[-1]) == 2
    names = {lb["id"]: lb["name"] for lb in svc.label_list}
    tagged = {mid for mid, m in raw.items() if {"auto-tagged", "bs-ai", "fyi"} <= {names.get(x) for x in m["labelIds"]}}
    assert tagged == {"m0", "m1"}


def test_an_outage_on_gmail_loses_no_mail(run):
    """The real Gmail backend: `after:` is strictly later than its second,
    and a listing is one page."""
    from gmail_backend import GmailBackend
    from gmail_stub import FakeGmail, from_graph
    raw = {m["id"]: from_graph({**m, "sentDateTime": m["receivedDateTime"]})
           for m in (_mail(0, T0 - timedelta(minutes=1)), _mail(1, T0 + timedelta(hours=1)),
                     _mail(2, T0 + timedelta(hours=1)), _mail(3, T0 + timedelta(hours=1)))}
    held = {k: raw.pop(k) for k in ("m1", "m2", "m3")}
    svc = FakeGmail(raw)
    box, model = GmailBackend("wren.fairbanks84@example.edu", service=svc), Model("limit")
    run(box, model, T0)
    assert set(run.state()["waiting"]) == {"m0"}
    raw = svc.messages_by_id
    raw.update(held)
    at = _ticks(run, box, model, T0 + timedelta(minutes=2), T0 + timedelta(hours=3))
    assert set(run.state()["waiting"]) == {"m0", "m1", "m2", "m3"}
    del raw["m2"]                                                # deleted for good
    raw["m3"]["labelIds"] = ["TRASH"]
    model.down = ""
    _ticks(run, box, model, at, at + timedelta(minutes=mt.RETRY_MAX_MIN + 2))
    assert run.state()["waiting"] == {} and sum(map(len, model.calls[-1:])) == 2
    names = {lb["id"]: lb["name"] for lb in svc.label_list}
    for mid in ("m0", "m1"):
        assert {"auto-tagged", "bs-ai", "fyi"} <= {names.get(x) for x in raw[mid]["labelIds"]}


def _away(n, days=2, page=1000, **kw):
    """A tick at T0, then `n` messages spread over the `days` after it."""
    step = timedelta(days=days) / (n + 1)
    return Box([_mail(i, T0 + step * (i + 1), **kw) for i in range(n)], page=page), T0 + timedelta(days=days)


@pytest.mark.parametrize("page", [1000, 30])
def test_mail_of_a_time_away_is_all_sorted(run, page):
    model = Model()
    run(Box(), model, T0)
    box, back = _away(250, page=page)
    s = run(box, model, back)
    assert len(model.calls) == mt.TICK_BATCHES and s["tag"]["tagged"] == 100 and s["tag"]["waiting"] == 150
    _ticks(run, box, model, back + timedelta(minutes=2), back + timedelta(minutes=8))
    assert all(m["categories"] for m in box.inbox) and run.state()["waiting"] == {}
    assert len({m["id"] for inbox, k in run.routed for m in inbox}) == 250, "a plugin sees each of them"
    assert len(box.windows) == 1 and len(box.reads) == len(set(box.reads)) == 250 - min(page, 100)
    assert [len(c) for c in model.calls] == [25] * 10


def test_a_normal_tick_is_two_listings_of_one_page(run):
    box, model = Box([_mail(0, T0)]), Model()
    run(box, model, T0)
    run(box, model, T0 + timedelta(minutes=2))
    assert [a[:2] for a in box.asks] == [("inbox", 100), ("sentitems", 50)] * 2
    assert box.windows == box.reads == []


def test_a_window_that_cannot_be_read_is_read_by_a_later_tick(run, capsys):
    run(Box(), Model(), T0)
    box, back = _away(150)
    model, box.broken = Model(), {"inbox": RuntimeError("503")}
    run(box, model, back)
    assert sum(bool(m["categories"]) for m in box.inbox) == 100, "the newest page is sorted meanwhile"
    assert "the next tick reads it again" in capsys.readouterr().err
    box.inbox.append(_mail(900, back + timedelta(minutes=1)))
    run(box, model, back + timedelta(minutes=2))
    assert box.tags(900) and not box.tags(0)
    box.broken = {}
    _ticks(run, box, model, back + timedelta(minutes=4), back + timedelta(minutes=10))
    assert all(m["categories"] for m in box.inbox) and run.state()["last_tick"] == mt._iso(back + timedelta(minutes=8))
    asked = [s for c in model.calls for s in c]
    assert len(asked) == 151 and len(box.reads) == 50, "no message is asked for or read twice"


def test_a_very_long_time_away_is_bounded(run):
    run(Box(), Model(), T0)
    box, back = _away(900, days=60)
    model = Model()
    _ticks(run, box, model, back, back + timedelta(minutes=10))
    assert box.windows == [("inbox", mt._iso(back - mt.WAIT_KEEP))]
    old = [m for m in box.inbox if m["receivedDateTime"] < mt._iso(back - mt.WAIT_KEEP)]
    assert old and not any(m["categories"] for m in old)
    assert all(m["categories"] for m in box.inbox if m not in old)


def test_answers_sent_in_a_busy_time_away_are_all_seen(run):
    """The oldest of 80 sent messages answers mail tagged before the time away."""
    box, model = Box([_mail(0, T0)]), Model(state="needs-reply")
    run(box, model, T0)
    assert "needs-reply" in box.tags(0)
    for i in range(80):
        at = mt._iso(T0 + timedelta(minutes=30 + i))
        box.sent.append({"id": f"s{i}", "conversationId": f"c{i}", "sentDateTime": at, "receivedDateTime": at})
    at, box.threads = T0 + timedelta(days=2), []
    run(box, model, at)
    assert len(box.threads) - 80 <= mt.BATCH_CAP and len(run.state()["answers"]) == 30 - mt.BATCH_CAP
    _ticks(run, box, model, at + timedelta(minutes=2), at + timedelta(minutes=6))
    assert "awaiting-reply" in box.tags(0) and [w[0] for w in box.windows] == ["sentitems"]
    assert run.state()["answers"] == {}


def test_the_plugin_triggers_alone_see_the_mail_of_a_time_away(run):
    run(Box(), Model(), T0, tag=False)
    box, back = _away(150)
    _ticks(lambda b, m, at: run(b, m, at, tag=False), box, Model(), back, back + timedelta(minutes=4))
    assert len({m["id"] for inbox, k in run.routed for m in inbox}) == 150 and run.state()["waiting"] == {}


def _gmail_away(run, n, days=2):
    """The real Gmail backend over pages of 40, which reads each message by
    itself: a tick at T0, then `n` messages in the time away."""
    from gmail_backend import GmailBackend
    from gmail_stub import FakeGmail, from_graph
    svc = FakeGmail()
    svc.page = 40
    box, model = GmailBackend("wren.fairbanks84@example.edu", service=svc), Model()
    run(box, model, T0)
    step = timedelta(days=days) / (n + 1)
    svc.messages_by_id.update({f"m{i}": from_graph({**m, "sentDateTime": m["receivedDateTime"]})
                               for i, m in ((i, _mail(i, T0 + step * (i + 1))) for i in range(n))})

    def tagged():
        names = {lb["id"]: lb["name"] for lb in svc.label_list}
        return {k for k, m in svc.messages_by_id.items() if "auto-tagged" in {names.get(x) for x in m["labelIds"]}}
    return svc, box, model, T0 + timedelta(days=days), tagged


def test_a_time_away_on_gmail_loses_no_mail(run):
    svc, box, model, back, tagged = _gmail_away(run, 150)
    s = run(box, model, back)
    assert s["tag"]["tagged"] == 100 and s["tag"]["waiting"] == 50
    run(box, model, back + timedelta(minutes=2))
    assert run.state()["waiting"] == {} and sum(map(len, model.calls)) == 150 == len(tagged())


@pytest.mark.parametrize("bad", ["m149", "m3"])                  # on the newest page, and beyond it
def test_one_message_gmail_cannot_give_costs_no_other_one_its_tags(run, monkeypatch, bad):
    from gmail_stub import http_error
    monkeypatch.setattr("gmail_backend._sleep", lambda s: None)
    svc, box, model, back, tagged = _gmail_away(run, 150)
    svc.broken = {bad: http_error(500)}
    at = _ticks(run, box, model, back, back + timedelta(minutes=30))
    assert tagged() == set(svc.messages_by_id) - {bad} and set(run.state()["waiting"]) == {bad}
    assert sum(map(len, model.calls)) == 149, "no message is asked for twice"
    svc.calls.clear()
    _ticks(run, box, model, at, at + timedelta(minutes=30))
    assert len({k for k, c in enumerate(svc.calls) if c["call"] == "messages.get"}) <= 2 * 4 * 2
    svc.broken = {}
    _ticks(run, box, model, at + timedelta(minutes=30), at + timedelta(minutes=50))
    assert len(tagged()) == 150 and run.state()["waiting"] == {}


@pytest.mark.parametrize("bad", ["m200", "m100"])
def test_a_connection_lost_in_the_middle_keeps_what_was_read(run, bad):
    """The read of `bad` meets a lost connection once, on the page of the
    first tick or among the messages the second one reads by id."""
    svc, box, model, back, tagged = _gmail_away(run, 250)
    real, reads = svc._call, []

    def call(name, kw, fn):
        def lost():
            reads.append(bad)
            raise ConnectionResetError("reset by peer")
        return real(name, kw, lost if name == "messages.get" and kw["id"] == bad and not reads else fn)
    svc._call = call
    run(box, model, back)
    assert len(tagged()) == 100
    run(box, model, back + timedelta(minutes=2))
    assert reads and len(tagged()) == 200
    _ticks(run, box, model, back + timedelta(minutes=4), back + timedelta(minutes=22))
    assert len(tagged()) == 250 == sum(map(len, model.calls)) and run.state()["waiting"] == {}


def test_one_waiting_message_that_cannot_be_read_stops_no_other_one(run):
    """After three hours of failures one message is asked for at a time, and
    the first in turn cannot be read."""
    box, model = Box([_mail(i, T0 + timedelta(seconds=i)) for i in range(40)]), Model("timeout")
    at = _ticks(run, box, model, T0 + timedelta(minutes=1), T0 + timedelta(hours=3))
    waiting = run.state()["waiting"]
    first = mt._in_turn(waiting, waiting)[:2]
    box.fail, model.down = {m: 500 for m in first}, ""
    _ticks(run, box, model, at, at + timedelta(minutes=40))
    assert set(run.state()["waiting"]) == set(first)
    assert {m["id"] for m in box.inbox if not m["categories"]} == set(first)


def test_many_messages_that_cannot_be_read_leave_the_others_their_turn(run, tmp_path):
    """More of them than the ticks of one pause can try."""
    _state(tmp_path, [0] * 41)
    box, model, at = Box([_mail(i, T0) for i in range(41)]), Model(), T0 + timedelta(hours=10)
    box.fail = {f"m{i}": 500 for i in range(1, 41)}
    _ticks(run, box, model, at, at + timedelta(minutes=60))
    assert box.tags(0) and len(run.state()["waiting"]) == 40


def test_one_tick_reads_as_much_mail_as_it_asks_for(run, tmp_path):
    """Mail of a time away and mail that waits for the model share one tick."""
    _state(tmp_path, [0] * 160)
    st = json.loads(run.path.read_text())
    for i in range(60):
        st["waiting"][f"m{i}"]["who"] = mt.UNREAD
    run.path.write_text(json.dumps(st))
    box, model = Box([_mail(i, T0) for i in range(160)]), Model()
    run(box, model, T0 + timedelta(hours=10))
    assert len(box.reads) == mt.TICK_BATCHES * mt.BATCH_CAP and all(box.tags(i) for i in range(60))


def test_a_folder_that_gives_no_page_and_no_ids_ends_the_tick(run, monkeypatch):
    box = Box([_mail(0, T0)])
    box.broken = {"inbox": RuntimeError("ids")}

    def page(*a, **k):
        raise RuntimeError("page")
    box.list_folder_messages = page
    with pytest.raises(RuntimeError, match="page"):
        run(box, Model(), T0)
    assert not run.path.exists()


def test_a_thread_that_can_never_be_read_is_given_up(run):
    st = mt._empty_state()
    st["answers"] = {"c0": {"since": mt._iso(T0)}}
    run.path.write_text(json.dumps(st))
    box = Box()

    def read(*a, **k):
        raise NoAnswer(500)
    box.get_folder_conversation = read
    run(box, Model(), T0 + mt.WAIT_KEEP - timedelta(hours=1))
    assert set(run.state()["answers"]) == {"c0"}
    run(box, Model(), T0 + mt.WAIT_KEEP + timedelta(hours=1))
    assert run.state()["answers"] == {}


def test_mail_of_a_time_away_is_read_also_while_the_model_is_down(run):
    """A model that is down does not stop the reading of a time away: each
    message goes to the plugins, and then waits for the model."""
    run(Box(), Model(), T0)
    box, back = _away(250)
    model = Model("limit")
    at = _ticks(run, box, model, back, back + timedelta(minutes=8))
    assert len(box.reads) >= 150 and {r["who"] for r in run.state()["waiting"].values()} == {"hosted"}
    model.down = ""
    _ticks(run, box, model, at, at + timedelta(minutes=40))
    assert all(m["categories"] for m in box.inbox) and run.state()["waiting"] == {}


def test_a_sent_items_read_that_fails_is_made_again(run):
    """Sent Items keep their own start: the inbox goes on, and each older
    answer is still found."""
    box, model = Box([_mail(0, T0)]), Model(state="needs-reply")
    run(box, model, T0)
    for i in range(80):
        at = mt._iso(T0 + timedelta(minutes=30 + i))
        box.sent.append({"id": f"s{i}", "conversationId": f"c{i}", "sentDateTime": at, "receivedDateTime": at})
    box.broken, at = {"sentitems": RuntimeError("503")}, T0 + timedelta(days=2)
    run(box, model, at)
    assert (run.state()["last_tick"], run.state()["last_sent"]) == (mt._iso(at), mt._iso(T0))
    run(box, model, at + timedelta(minutes=2))
    assert [a[2] for a in box.asks[-2:]] == [mt._iso(at - mt.TICK_OVERLAP), mt._iso(T0 - mt.TICK_OVERLAP)]
    box.broken = {}
    _ticks(run, box, model, at + timedelta(minutes=4), at + timedelta(minutes=8))
    assert "awaiting-reply" in box.tags(0) and run.state()["last_sent"] == mt._iso(at + timedelta(minutes=6))


def test_an_inbox_that_cannot_be_listed_does_not_look_up_the_sent_mail_again(run):
    run(Box(), Model(), T0)
    box, back = _away(150)
    for i in range(80):
        at = mt._iso(T0 + timedelta(minutes=30 + i))
        box.sent.append({"id": f"s{i}", "conversationId": f"z{i}", "sentDateTime": at, "receivedDateTime": at})
    box.broken = {"inbox": RuntimeError("503")}
    at = _ticks(run, box, Model(), back, back + timedelta(minutes=8))
    n = len(box.threads)
    _ticks(run, box, Model(), at, at + timedelta(minutes=20))
    assert len(box.threads) == n and [w[0] for w in box.windows].count("sentitems") == 1


def test_a_thread_whose_sent_mail_cannot_be_read_does_not_stop_the_others(run):
    box = Box([_mail(i, T0) for i in range(6)])
    box.sent = [{"id": f"s{i}", "conversationId": f"c{i}", "sentDateTime": mt._iso(T0 + timedelta(minutes=30)),
                 "receivedDateTime": mt._iso(T0 + timedelta(minutes=30))} for i in range(6)]
    model, real, bad = Model("limit", state="needs-reply"), box.get_folder_conversation, {"c0", "c1", "c2", "c3"}

    def read(folder, cid, fields, top=50):
        if cid in bad:
            raise NoAnswer(500)
        return real(folder, cid, fields, top)
    box.get_folder_conversation = read
    at = _ticks(run, box, model, T0, T0 + timedelta(hours=3))
    model.down = ""
    at = _ticks(run, box, model, at, at + timedelta(minutes=mt.RETRY_MAX_MIN + 4))
    assert set(run.state()["answers"]) == bad
    assert "awaiting-reply" in box.tags(4) and "awaiting-reply" in box.tags(5)
    bad = set()
    _ticks(run, box, model, at, at + timedelta(minutes=2 * mt.RETRY_MAX_MIN))
    assert run.state()["answers"] == {} and all("awaiting-reply" in m["categories"] for m in box.inbox)


def test_a_kept_batch_that_shrinks_leaves_the_hosted_one_whole(run, tmp_path, monkeypatch):
    """The two models have a batch size each."""
    st, kept = mt._empty_state(), {f"m{i}" for i in range(40)}
    st["waiting"] = {f"m{i}": {"since": mt._iso(T0), "received": mt._iso(T0), "who": "local" if i < 40 else "hosted"}
                     for i in range(80)}
    run.path.write_text(json.dumps(st))
    monkeypatch.setattr(mt, "kept_ids", lambda msgs, cfg=None: {m["id"] for m in msgs} & kept)
    local, model = Model("error"), Model()
    monkeypatch.setattr(mt, "ask_remote", local)
    box, at = Box([_mail(i, T0) for i in range(80)]), T0 + timedelta(hours=2)
    run(box, model, at)
    assert [len(c) for c in model.calls] == [25, 15] and [len(c) for c in local.calls] == [25]
    assert run.state()["pause"]["local"]["size"] == 12 and "hosted" not in run.state()["pause"]
    box.inbox += [_mail(100 + i, at + timedelta(minutes=1)) for i in range(30)]
    kept |= {f"m{100 + i}" for i in range(30)}
    run(box, model, at + timedelta(minutes=2))
    assert len(local.calls[-1]) == 25, "new mail is asked for in whole batches"
    run(box, model, at + timedelta(minutes=30))
    assert len(local.calls[-1]) <= 12


def test_a_backfill_takes_whole_batches_after_a_failure(tmp_path):
    state, model = mt._empty_state(), Model()
    state["pause"] = {"hosted": {"size": 1, "n": 3, "until": mt._iso(NOW + timedelta(minutes=9))}}
    msgs = [_msg(i) for i in range(50)]
    state["waiting"] = {m["id"]: {"since": mt._iso(NOW), "received": mt._iso(NOW), "who": "hosted"} for m in msgs}
    s = mt.tag_messages(msgs, graph=FakeGraph(), state=state, dry_run=False, now=NOW, vocab=VOCAB, kept=set(),
                        asker=model, log_path=tmp_path / "log.jsonl", wait=False)
    assert [len(c) for c in model.calls] == [25, 25] and s["tagged"] == 50 and state["waiting"] == {}


def test_the_state_drops_what_is_no_row(tmp_path):
    p = tmp_path / "st.json"
    row = {"since": mt._iso(T0)}
    p.write_text(json.dumps({"copies": {"m0": mt._iso(T0), "m1": 3, "m2": row}, "answers": {"c0": "x", "c1": row}}))
    st = mt.load_state(p)
    assert st["copies"] == {"m2": row} and st["answers"] == {"c1": row}


# ── the copies of a plugin ────────────────────────────────────────────

def test_copies_that_cannot_be_read_starve_no_other_one(copies):
    """More copies than one tick makes, and the first of them unreadable."""
    n = 40
    box, model, at = _late_tags(copies, n=n)
    bad = [f"m{i}" for i in range(n)][-4:]
    box.down, box.fail = False, {m: 500 for m in bad}
    box.reads = []
    copies(box, model, at + timedelta(minutes=mt.RETRY_MAX_MIN))
    assert len(box.reads) <= mt.BATCH_CAP + mt.RETRY_LIMIT and len(copies.queue()) <= mt.BATCH_CAP
    at = _ticks(copies, box, model, at + timedelta(minutes=mt.RETRY_MAX_MIN + 2), at + timedelta(minutes=60))
    assert len(copies.queue()) == n - 4 and set(copies.state()["copies"]) == set(bad)
    box.fail = {}
    _ticks(copies, box, model, at, at + timedelta(minutes=2 * mt.RETRY_MAX_MIN))
    assert len(copies.queue()) == n and copies.state()["copies"] == {}


def test_one_tick_makes_a_batch_of_copies_and_the_next_takes_others(copies):
    """Copies that fail for a plugin that cannot take them go behind the others."""
    n = 60
    box, model, at = _late_tags(copies, n=n)
    seen = []
    for k in range(3):
        box.reads, box.copied = [], 0
        copies(box, model, at + timedelta(minutes=mt.RETRY_MAX_MIN + 2 * k))
        assert len(box.reads) == box.copied == min(mt.BATCH_CAP, n - len(seen))
        seen += box.reads
    assert len(set(seen)) == n, "each one had its turn"


def test_a_copy_whose_delivery_fails_is_made_later(copies, monkeypatch):
    import plugin_mail
    box, model = CopyBox([_mail(0, T0)]), Model(topic="hiring")
    box.down, real = False, plugin_mail.deliver

    def full(*a, **k):
        raise OSError("no space")
    monkeypatch.setattr(plugin_mail, "deliver", full)
    copies(box, model, T0)
    assert box.tags(0) and set(copies.state()["copies"]) == {"m0"}
    monkeypatch.setattr(plugin_mail, "deliver", real)
    copies(box, model, T0 + timedelta(hours=1))
    assert copies.queue() == ["m0"] and copies.state()["copies"] == {}


@pytest.mark.parametrize("answer", [{"delivered": 0, "matched": 0}, RuntimeError("the plugin list is not readable")])
def test_a_copy_waits_while_no_plugin_takes_mail(copies, run, answer):
    """A plugin that is off for an hour, or a plugin list that cannot be read."""
    box, model, at = _late_tags(copies)
    box.down = False

    def router(msgs, **kw):
        if isinstance(answer, Exception):
            raise answer
        return dict(answer)
    run(box, model, at + timedelta(minutes=20), router=router)
    assert set(copies.state()["copies"]) == {"m0"}
    copies(box, model, at + timedelta(minutes=40))
    assert copies.queue() == ["m0"] and copies.state()["copies"] == {}


def test_a_hand_over_that_breaks_is_made_again_for_new_mail(copies, run):
    box, model = CopyBox([_mail(0, T0)]), Model(topic="hiring")
    box.down = False

    def router(msgs, **kw):
        raise RuntimeError("the plugin list is not readable")
    s = run(box, model, T0, router=router)
    assert "error" in s["route"] and set(copies.state()["copies"]) == {"m0"}
    copies(box, model, T0 + timedelta(hours=1))
    assert copies.queue() == ["m0"] and copies.state()["copies"] == {}


# ── one run at a time ─────────────────────────────────────────────────

def test_a_tick_beside_another_one_leaves_at_once(run, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("EA_DIR", str(tmp_path))
    box, model, inner = Box([_mail(0, T0)]), Model(), []
    kw = dict(graph=box, state_path=run.path, vocab=VOCAB, log_path=tmp_path / "log.jsonl", router=lambda *a, **k: {})

    class Backoff:
        skips, taken = 3, 0

        def take(self):
            self.taken += 1
            return 0
    backoff = Backoff()

    def slow(prompt):
        inner.append(mt.guarded_tick(now=T0, asker=model, backoff=backoff, **kw))
        inner.append(mt.backfill(graph=box, now=T0, state_path=run.path, log_path=kw["log_path"]))
        assert not run.path.exists() and model.calls == [] and backoff.taken == 1
        assert mt.guarded_tick(now=T0, asker=model, backoff=backoff, dry_run=True, **kw)[0]["tag"]["tagged"] == 1
        return Model()(prompt)
    s, rc = mt.guarded_tick(now=T0, asker=slow, backoff=backoff, **kw)
    assert (s["tag"]["tagged"], rc) == (1, 0) and inner == [(None, 0), None]
    assert "another run" in capsys.readouterr().out
    box.inbox.append(_mail(1, T0))
    s, rc = mt.guarded_tick(now=T0 + timedelta(minutes=2), asker=model, backoff=backoff, **kw)
    assert s["tag"]["tagged"] == 1 and model.calls[-1] == ["s"]


def test_an_answer_that_leaves_a_waiting_message_out_counts(run):
    box, model = Box([_mail(0, T0)]), Model("limit")
    run(box, model, T0)

    def leaves_out(prompt):
        return {"7": {"project": "bs-ai", "state": ["fyi"]}}, {}
    at = T0 + timedelta(hours=3)
    for n in range(1, mt.RETRY_LIMIT):
        run(box, leaves_out, at + timedelta(minutes=2 * n))
        assert run.state()["failures"] == {"m0": n} and box.patches == []
    run(box, leaves_out, at + timedelta(minutes=10))
    assert box.tags(0) == ["auto-tagged"]


def _nameless(prompt):
    """A model whose answer names no message it was asked about."""
    return {"99": {"project": "bs-ai", "state": ["fyi"]}}, {}


def test_a_message_with_no_usable_verdict_waits_past_the_listing(run):
    """No tick runs between the tries until the listing holds it no more."""
    box = Box([_mail(0, T0)])
    run(box, _nameless, T0)
    assert run.state()["failures"] == {"m0": 1} and set(run.state()["waiting"]) == {"m0"}
    run(box, Model(), T0 + timedelta(hours=1))
    assert box.tags(0) == ["auto-tagged", "bs-ai", "fyi"] and run.state()["waiting"] == {}


def test_a_message_that_is_gone_is_no_longer_counted_as_failing(run, monkeypatch, capsys):
    """One archived between the listing and the write, and the plain counts an
    older state file holds for mail that is long gone."""
    run.path.write_text(json.dumps({"last_tick": mt._iso(T0), "failures": {"old1": 1, "old2": 7}}))
    box = Box([_mail(0, T0), _mail(1, T0)])
    run(box, _nameless, T0)
    assert run.state()["failures"] == {"m0": 1, "m1": 1}
    del box.inbox[0]
    run(box, _nameless, T0 + timedelta(minutes=2))
    assert run.state()["failures"] == {"m1": 2}
    monkeypatch.setattr(mt, "STATE_FILE", run.path)
    assert mt.main(["status"]) == 0 and json.loads(capsys.readouterr().out)["failing"] == 1


def test_a_message_out_of_one_listing_keeps_its_count(run):
    """A listing that could not be read whole, and a page that could not be
    read at all, give the message no new attempts."""
    run.path.write_text(json.dumps({"last_tick": mt._iso(T0), "failures": {"m0": 1}}))
    box = Box([_mail(0, T0)] + [_mail(i, T0 + timedelta(minutes=1)) for i in range(1, 3)])
    box.page, box.broken = 2, {"inbox": NoAnswer(503)}
    run(box, Model(), T0 + timedelta(minutes=2))        # the page holds m1 and m2 alone
    assert box.tags(1) and not box.tags(0) and run.state()["failures"] == {"m0": 1}
    box.broken, listing = {}, box.list_folder_messages

    def unreadable(folder, **kw):
        if folder == "inbox":
            raise NoAnswer(500)
        return listing(folder, **kw)
    box.list_folder_messages = unreadable
    box.fail = {"m0": 503}
    run(box, _nameless, T0 + timedelta(minutes=4))      # its own read by id fails too
    assert run.state()["failures"] == {"m0": 1} and "m0" in run.state()["waiting"]
    box.fail, box.list_folder_messages = {}, listing
    run(box, _nameless, T0 + timedelta(minutes=30))     # past the listing, it is read by its id
    assert run.state()["failures"] == {"m0": 2}
    run(box, _nameless, T0 + timedelta(minutes=32))
    assert box.tags(0) == ["auto-tagged"] and run.state()["failures"] == {}


def test_kept_mail_waits_for_the_local_model_and_never_goes_to_the_hosted_one(run, monkeypatch):
    monkeypatch.setattr(mt, "kept_ids", lambda msgs, cfg=None: {m["id"] for m in msgs if m["id"] == "m0"})
    local = Model("error")
    monkeypatch.setattr(mt, "ask_remote", local)
    box, model = Box([_mail(0, T0, subject="kept"), _mail(1, T0, subject="open")]), Model()
    at = _ticks(run, box, model, T0, T0 + timedelta(hours=3))
    assert box.tags(0) == [] and box.tags(1)
    assert all("kept" not in c for c in model.calls)
    local.down = ""
    _ticks(run, box, model, at, at + timedelta(minutes=mt.RETRY_MAX_MIN + 2))
    assert box.tags(0) == ["auto-tagged", "bs-ai", "fyi"]
    assert all("kept" not in c for c in model.calls)


def test_kept_mail_the_local_model_fails_on_each_time_gets_the_marker_alone(monkeypatch, tmp_path):
    monkeypatch.setattr(mt, "_hosted_tagger", lambda: True)
    state = mt._empty_state()
    state["waiting"]["m0"] = {"since": mt._iso(NOW), "received": mt._iso(NOW), "who": "local",
                              "tries": mt.WAIT_TRIES - 1}
    g, model = FakeGraph(), Model()
    s = mt.tag_messages([_msg(0)], graph=g, state=state, dry_run=False, now=NOW, vocab=VOCAB, asker=model,
                        local_asker=lambda p: ({}, {}), kept={"m0"}, log_path=tmp_path / "log.jsonl")
    assert g.patches == [("/me/messages/m0", ["auto-tagged"])] and s["kept_skipped"] == 1
    assert model.calls == []


def test_mail_answered_during_the_wait_is_tagged_as_answered(run):
    box = Box([_mail(0, T0), _mail(1, T0)],
              [{"id": "s0", "conversationId": "c0", "sentDateTime": mt._iso(T0 + timedelta(minutes=30)),
                "receivedDateTime": mt._iso(T0 + timedelta(minutes=30))}])
    model = Model("limit", state="needs-reply")
    at = _ticks(run, box, model, T0, T0 + timedelta(hours=3))
    model.down = ""
    _ticks(run, box, model, at, at + timedelta(minutes=mt.RETRY_MAX_MIN + 2))
    assert box.tags(0) == ["auto-tagged", "bs-ai", "awaiting-reply"]
    assert box.tags(1) == ["auto-tagged", "bs-ai", "needs-reply"]


def test_a_plugin_gets_the_mail_when_it_is_sorted_and_no_old_mail_with_it(run):
    old = _mail(5, T0 + timedelta(minutes=10))
    box, model = Box([_mail(0, T0), old]), Model("limit")
    run(box, model, T0)
    old["categories"] = ["auto-tagged", "fyi"]      # tagged by hand meanwhile
    at = _ticks(run, box, model, T0 + timedelta(minutes=2), T0 + timedelta(hours=3))
    model.down = ""
    run.routed.clear()
    _ticks(run, box, model, at, at + timedelta(minutes=mt.RETRY_MAX_MIN + 2))
    got = [(sorted(m["id"] for m in inbox), sorted(k["cats_by_id"])) for inbox, k in run.routed]
    assert (["m0"], ["m0"]) in got and all("m5" not in ids for ids, _ in got)


def test_mail_moved_out_of_the_inbox_waits_no_more(run):
    box, model = Box([_mail(0, T0)]), Model("limit")
    run(box, model, T0)
    box.inbox.clear()
    _ticks(run, box, model, T0 + timedelta(hours=1), T0 + timedelta(hours=2))
    assert run.state()["waiting"] == {} and len(model.calls) == 1


@pytest.mark.parametrize("error,kind", [
    ("request failed: <urlopen error [Errno 111] Connection refused>", "busy"),
    ("circuit open after repeated failures", "busy"), ("HTTP 401: no", "busy"), ("HTTP 503: starting", "busy"),
    ("request failed: timed out", "timeout"), ("HTTP 400: too long", "error"), ("HTTP 500: crashed", "error"),
    ("HTTP 404: no such model", "busy"),
    ("request failed: Remote end closed connection without response", "error")])
def test_the_local_model_says_whether_the_mail_can_be_the_cause(monkeypatch, error, kind):
    import remote_llm

    def chat(*a, **k):
        raise remote_llm.RemoteLLMError(error)
    monkeypatch.setattr(remote_llm, "chat", chat)
    assert mt.ask_remote("p") == ({}, {"failed": kind})
    assert (kind in mt.OUTAGE) is (kind == "busy")


def test_a_state_file_with_no_waiting_mail_in_it_reads(tmp_path):
    p = tmp_path / "st.json"
    p.write_text(json.dumps({"last_tick": "2026-10-05T07:58:00Z", "recent": {"m9": {"at": "x", "cats": []}},
                             "failures": {"m0": 2}, "senders": {}}))
    st = mt.load_state(p)
    assert st["failures"] == {"m0": 2} and st["recent"]["m9"] and st["waiting"] == {} == st["pause"]
    p.write_text(json.dumps({"waiting": {"m0": "x", "m1": {"since": 3, "tries": "y"}}, "pause": ["x"]}))
    st = mt.load_state(p)
    assert st["waiting"] == {"m1": {"since": 3, "tries": "y"}} and st["pause"] == {}
    s = mt.tag_messages([_msg(1)], graph=FakeGraph(), state=st, dry_run=False, now=NOW, vocab=VOCAB, kept=set(),
                        asker=lambda p: ({}, {}), log_path=tmp_path / "log.jsonl")
    assert s["waiting"] == 1 and st["waiting"]["m1"]["tries"] == 1


def test_a_backfill_with_no_answer_leaves_nothing_behind(tmp_path):
    state, model = mt._empty_state(), Model("limit")
    msgs = [_msg(i) for i in range(60)]
    s = mt.tag_messages(msgs, graph=FakeGraph(), state=state, dry_run=False, now=NOW, vocab=VOCAB, kept=set(),
                        asker=model, log_path=tmp_path / "log.jsonl", wait=False)
    assert len(model.calls) == 1 and s["waiting"] == 60 and state == mt._empty_state()


@pytest.mark.parametrize("rc,is_error,result,kind", [
    (1, True, "You've hit your limit. It resets 5pm", "limit"), (0, True, "Not logged in. Please run /login", "sign-in"),
    (1, True, "You've hit your 5-hour limit", "limit"), (1, True, "You've reached your Opus limit", "limit"),
    (1, False, "Not logged in. Please run /login", "sign-in"), (0, False, "Not logged in · Please run /login", "sign-in"),
    (3, False, '{"tags": {"0": {"state": ["fyi"]}}}', "error")])
def test_the_error_claude_writes_as_its_result_is_no_answer(monkeypatch, tmp_path, rc, is_error, result, kind):
    import subprocess
    import hosted_text
    import item_work
    import model_routing
    monkeypatch.setattr(mt, "_remote_mode", lambda: False)
    monkeypatch.setattr(mt, "_owner_state_dir", lambda: tmp_path)
    monkeypatch.setattr(hosted_text, "model_for", lambda task: model_routing.BASE)
    monkeypatch.setattr(model_routing, "need_set_up", lambda *a: None)
    monkeypatch.setattr(item_work, "hosted_call", lambda *a, **k: None)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(
        a, rc, json.dumps({"is_error": is_error, "result": result}), ""))
    noted = []
    monkeypatch.setattr(mt.claude_login, "note_owner", noted.append)
    assert mt.ask_model("p", "haiku") == ({}, {"failed": kind})
    assert noted == [result], "Settings and the doctor learn of a sign-in that ended"


def test_an_answer_ends_the_record_of_a_refused_run(monkeypatch, tmp_path):
    """Also one whose text is the words of a sign-in that ended: only a run
    without a cost gave no answer."""
    import subprocess
    import hosted_text
    import item_work
    import model_routing
    monkeypatch.setattr(mt, "_remote_mode", lambda: False)
    monkeypatch.setattr(mt, "_owner_state_dir", lambda: tmp_path)
    monkeypatch.setattr(hosted_text, "model_for", lambda task: model_routing.BASE)
    monkeypatch.setattr(model_routing, "need_set_up", lambda *a: None)
    monkeypatch.setattr(item_work, "hosted_call", lambda *a, **k: None)
    noted = []
    monkeypatch.setattr(mt.claude_login, "note_owner", noted.append)
    for result in ('{"tags": {"0": {"state": ["fyi"]}}}', "Not logged in, says the mail"):
        monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(
            a, 0, json.dumps({"is_error": False, "result": result, "total_cost_usd": 0.01}), ""))
        assert "failed" not in mt.ask_model("p", "haiku")[1]
    assert noted == ["", ""]


def test_a_schedule_finds_the_claude_in_the_owners_home(monkeypatch, tmp_path):
    """Cron's PATH has no ~/.local/bin, where Claude Code's installer puts it."""
    import claude_cli
    import hosted_text
    import model_routing
    exe = tmp_path / ".local" / "bin" / "claude"
    exe.parent.mkdir(parents=True)
    said = json.dumps({"is_error": False, "result": '{"tags": {"0": {"categories": []}}}', "total_cost_usd": 0.01})
    exe.write_text(f"#!/bin/sh\ncat >/dev/null\necho '{said}'\n")
    exe.chmod(0o755)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.delenv("EA_CLAUDE_BIN", raising=False)
    monkeypatch.setattr(mt, "_remote_mode", lambda: False)
    monkeypatch.setattr(mt, "_owner_state_dir", lambda: tmp_path)
    monkeypatch.setattr(hosted_text, "model_for", lambda task: model_routing.BASE)
    monkeypatch.setattr(model_routing, "need_set_up", lambda *a: None)
    verdicts, usage = mt.ask_model("p", "haiku")
    assert verdicts == {"0": {"categories": []}} and "failed" not in usage
    asked = []
    monkeypatch.setattr(claude_cli, "_auth_status", asked.append)
    claude_cli.owner_signed_in()
    assert asked == [str(exe)], "the sign-in is asked of the same program"
    monkeypatch.setenv("EA_CLAUDE_BIN", "/opt/made-up/claude")
    assert mt._claude_cmd() == ["/opt/made-up/claude"], "a program the owner named is the only one"


def test_a_missing_program_is_no_answer(monkeypatch, tmp_path):
    import hosted_text
    import model_routing
    monkeypatch.setattr(mt, "_remote_mode", lambda: False)
    monkeypatch.setattr(mt, "_owner_state_dir", lambda: tmp_path)
    monkeypatch.setattr(hosted_text, "model_for", lambda task: model_routing.BASE)
    monkeypatch.setattr(model_routing, "need_set_up", lambda *a: None)
    monkeypatch.setattr(mt, "_claude_cmd", lambda: [str(tmp_path / "no-such-program")])
    assert mt.ask_model("p", "haiku") == ({}, {"failed": "missing"})


# ── a pause of the assistant ─────────────────────────────────────────

@pytest.fixture
def cron(run, tmp_path, monkeypatch):
    """`mail_tagger.py tick` as the schedule runs it, on a made-up mailbox."""
    import ea_config
    monkeypatch.setattr(retry_policy, "TICK_BACKOFF_FILE", tmp_path / "tick-backoff.json")
    real = mt.enabled
    monkeypatch.setattr(mt, "enabled", lambda: True)
    guarded, now = mt.guarded_tick, {}

    def with_box(**kw):
        return guarded(graph=now["box"], now=now["at"], vocab=VOCAB, asker=now["model"], state_path=run.path,
                       log_path=tmp_path / "log.jsonl", router=lambda inbox, **k: now["routed"].append(inbox) or {},
                       **kw)
    monkeypatch.setattr(mt, "guarded_tick", with_box)

    def go(box, model, at, state="running", *args):
        now.update(box=box, model=model, at=at, routed=[])
        if state:  # None: the pause as the files say it
            monkeypatch.setattr(ea_config, "scheduled_pause",
                                lambda: (state, "" if state == "running" else "the line."))
        return mt.main(["tick", *args])
    go.now, go.enabled = now, real
    return go


@pytest.mark.parametrize("state, code", [("paused", 0), ("owner-paused", 0), ("unreadable", 1)])
def test_in_a_pause_no_model_is_asked_and_the_other_work_goes_on(cron, run, capsys, state, code):
    answered = _mail(5, T0 - timedelta(hours=3), cats=["auto-tagged", "needs-reply"])
    sent = {**_mail(6, T0, cid="c5"), "sentDateTime": mt._iso(T0)}
    box, model = Box([_mail(0, T0 - timedelta(minutes=1)), answered], [sent]), Model()
    assert cron(box, model, T0, state) == code
    assert model.calls == [] and box.tags(0) == [] and set(run.state()["waiting"]) == {"m0"}
    assert run.state()["waiting"]["m0"]["tries"] == 0 and run.state()["failures"] == {}
    assert box.tags(5) == ["auto-tagged", "awaiting-reply"], "the answered mail is flipped with no model"
    assert "m0" in [m["id"] for m in cron.now["routed"][0]], "the plugin triggers see the new mail"
    lines = capsys.readouterr().out.splitlines()
    assert sum("the line." in ln for ln in lines) == 1
    import sentinel
    assert sentinel._TAGGER_RUN_LINE.match(lines[0]) and sentinel._TAGGER_RUN_LINE.match(lines[1])


@pytest.mark.parametrize("days", [1, 20])
def test_mail_from_a_pause_is_sorted_on_the_first_tick_after_it(cron, run, days):
    """Also after a pause longer than mail waits for a model that is down."""
    box, model = Box([_mail(0, T0 - timedelta(minutes=1))]), Model()
    at, end = T0, T0 + timedelta(days=days)
    while at < end:
        cron(box, model, at, "paused")
        at += timedelta(hours=6)
    box.inbox.append(_mail(1, at - timedelta(minutes=1)))
    cron(box, model, at, "paused")
    assert model.calls == [] and set(run.state()["waiting"]) == {"m0", "m1"}
    assert cron(box, model, at + timedelta(minutes=2)) == 0
    assert box.tags(0) == box.tags(1) == ["auto-tagged", "bs-ai", "fyi"] and run.state()["waiting"] == {}


def test_a_paused_tick_does_not_read_the_mail_that_waits_for_a_model(cron, run):
    box, model = Box([_mail(0, T0 - timedelta(minutes=1))]), Model()
    for day in range(4):  # from the third one on, the listing does not hold it
        cron(box, model, T0 + timedelta(days=day), "paused")
    assert box.reads == [] and set(run.state()["waiting"]) == {"m0"}


@pytest.mark.parametrize("state, code", [("paused", 0), ("unreadable", 1)])
def test_a_tick_skipped_after_a_429_still_says_the_pause_cannot_be_read(cron, capsys, state, code):
    box = Box([_mail(0, T0)])
    retry_policy.TickBackoff(mt.BACKOFF_JOB).throttled()
    assert cron(box, Model(), T0, state) == code
    assert box.asks == [] and "skipped; Graph throttled" in capsys.readouterr().out


@pytest.mark.parametrize("plugin", [False, True])
@pytest.mark.parametrize("by_owner", [False, True])
def test_a_damaged_ea_config_does_not_turn_the_tagger_off(cron, run, tmp_path, monkeypatch, capsys, plugin, by_owner):
    """The real file, enabled() and pause: mail that waited in the pause, and
    mail that came while the file was damaged, are tagged after the repair,
    also when the owner's own pause holds meanwhile."""
    import ea_config
    import policy_switches
    path = tmp_path / "ea-config.json"
    monkeypatch.setattr(ea_config, "CONFIG_FILE", path)
    monkeypatch.setattr(ea_config, "PAUSE_READ_WAIT_S", 0)
    monkeypatch.setattr(policy_switches, "owner_paused_strict", lambda: owner["paused"])
    monkeypatch.setattr(mt, "enabled", cron.enabled)
    monkeypatch.setattr(mt, "_plugin_triggers", lambda: plugin)
    owner = {"paused": False}
    box, model = Box([_mail(0, T0 - timedelta(minutes=1))]), Model()

    def write(on):
        path.write_text(json.dumps({"ea_enabled": on, "mail_tagger": {"enabled": True}}))

    write(False)
    assert cron(box, model, T0, None) == 0
    held = run.state()
    path.write_text(path.read_text()[:-9])
    owner["paused"] = by_owner
    box.inbox.append(_mail(1, T0 + timedelta(minutes=1)))
    capsys.readouterr()
    for minute in (2, 4):
        assert cron(box, model, T0 + timedelta(minutes=minute), None) == (0 if by_owner else 1)
        out = capsys.readouterr().out
        assert ("paused by the owner" if by_owner else "REFUSED: the pause cannot be read") in out
        assert "disabled" not in out and len(out.splitlines()) == 1
    assert run.state() == held and set(held["waiting"]) == {"m0"} and model.calls == []
    write(True)
    owner["paused"] = False
    assert cron(box, model, T0 + timedelta(hours=2), None) == 0
    assert box.tags(0) == box.tags(1) == ["auto-tagged", "bs-ai", "fyi"]


def test_a_dry_run_by_hand_does_not_look_at_the_pause(cron):
    box, model = Box([_mail(0, T0 - timedelta(minutes=1))]), Model()
    assert cron(box, model, T0, "unreadable", "--dry-run") == 0
    assert len(model.calls) == 1 and box.patches == []
