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
    status its read answers with. `windows` holds the days of each read of a
    whole window, which ends at `now`; `broken` makes those reads fail."""

    def __init__(self, inbox=(), sent=(), page=1000):
        super().__init__()
        self.inbox, self.sent, self.asks = list(inbox), list(sent), []
        self.page, self.reads, self.fail, self.moved = page, [], {}, []
        self.now, self.windows, self.broken = T0, [], None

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

    def get_messages(self, folder="inbox", days_back=None):
        self.windows.append((folder, days_back))
        if self.broken:
            raise self.broken
        since = mt._iso(self.now - timedelta(days=days_back))
        return [dict(m) for m in (self.inbox if folder == "inbox" else self.sent) if m["receivedDateTime"] >= since]

    def set_categories(self, mid, cats):
        super().set_categories(mid, cats)
        next(m for m in self.inbox if m["id"] == mid)["categories"] = list(cats)

    def get_folder_conversation(self, folder, cid, fields, top=50):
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
    monkeypatch.setattr(mt, "_hosted_tagger", lambda: True)
    monkeypatch.setattr(mt, "kept_ids", lambda msgs, cfg=None: set())
    routed = []

    def tick(box, model, at, **kw):
        kw.setdefault("router", lambda inbox, **k: routed.append((inbox, k)) or {})
        box.now = at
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
    assert "1 message(s) got no answer" in capsys.readouterr().err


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
    run(box, model, T0 + timedelta(hours=1, minutes=2))
    assert box.tags(3) and run.state()["waiting"] == {}


def test_a_throttled_mailbox_is_not_asked_for_each_waiting_message(run):
    box, model = Box([_mail(i, T0) for i in range(20)]), Model("limit")
    run(box, model, T0)
    run(box, model, T0 + timedelta(minutes=30))
    for status, reads in ((429, 1), (503, mt.RETRY_LIMIT)):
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
    copies(box, model, at + timedelta(minutes=2), dry_run=True)
    assert copies.queue() == [] and copies.state()["copies"], "a dry run changes nothing"
    _ticks(copies, box, model, at + timedelta(minutes=2), at + timedelta(minutes=10))
    assert copies.queue() == ["m0"] and copies.state()["copies"] == {}
    assert len(model.calls) == asked and box.copied == 3


def test_a_copy_ends_with_the_message_or_after_a_day(copies):
    box, model, at = _late_tags(copies, n=3)
    box.inbox, box.moved = box.inbox[2:], [box.inbox[1]]         # m0 deleted, m1 moved
    copies(box, model, at + timedelta(minutes=2))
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


def test_mail_whose_tags_cannot_be_written_waits_three_times_at_most(run, tmp_path):
    _state(tmp_path, [0])
    box, model = Box([_mail(0, T0)]), Model()

    def refuse(mid, cats):
        raise RuntimeError("write refused")
    box.set_categories = refuse
    for k in range(6):
        run(box, model, T0 + timedelta(hours=1, minutes=2 * k))
    assert run.state()["waiting"] == {} and len(model.calls) == mt.RETRY_LIMIT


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
    assert "m0" in {m["id"] for m in run.routed[-1][0]}, "a plugin sees the oldest one too"
    _ticks(run, box, model, back + timedelta(minutes=2), back + timedelta(minutes=8))
    assert all(m["categories"] for m in box.inbox) and run.state()["waiting"] == {}
    assert len(box.windows) == 1, "the window is read once"


def test_a_normal_tick_is_two_listings_of_one_page(run):
    box, model = Box([_mail(0, T0)]), Model()
    run(box, model, T0)
    run(box, model, T0 + timedelta(minutes=2))
    assert [a[:2] for a in box.asks] == [("inbox", 100), ("sentitems", 50)] * 2
    assert box.windows == box.reads == []


def test_a_window_that_cannot_be_read_is_read_by_a_later_tick(run, capsys):
    run(Box(), Model(), T0)
    box, back = _away(150)
    model, box.broken = Model(), RuntimeError("503")
    run(box, model, back)
    assert sum(bool(m["categories"]) for m in box.inbox) == 100, "the newest page is sorted meanwhile"
    assert "the next tick reads it again" in capsys.readouterr().err
    box.inbox.append(_mail(900, back + timedelta(minutes=1)))
    run(box, model, back + timedelta(minutes=2))
    assert box.tags(900) and not box.tags(0)
    box.broken = None
    _ticks(run, box, model, back + timedelta(minutes=4), back + timedelta(minutes=10))
    assert all(m["categories"] for m in box.inbox) and run.state()["last_tick"] == mt._iso(back + timedelta(minutes=8))
    asked = [s for c in model.calls for s in c]
    assert len(asked) == 151, "no message is asked for twice"


def test_a_very_long_time_away_is_bounded(run):
    run(Box(), Model(), T0)
    box, back = _away(900, days=60)
    model = Model()
    _ticks(run, box, model, back, back + timedelta(minutes=10))
    assert box.windows == [("inbox", mt.WAIT_KEEP / timedelta(days=1))]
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
    run(box, model, T0 + timedelta(days=2))
    assert "awaiting-reply" in box.tags(0) and [w[0] for w in box.windows] == ["sentitems"]


def test_the_plugin_triggers_alone_see_the_mail_of_a_time_away(run):
    run(Box(), Model(), T0, tag=False)
    box, back = _away(150)
    run(box, Model(), back, tag=False)
    assert len(run.routed[-1][0]) == 150 and run.state()["waiting"] == {}


def test_a_time_away_on_gmail_loses_no_mail(run):
    """The real Gmail backend over pages of 40: its window ends at the real
    time, and it reads each message by itself."""
    from gmail_backend import GmailBackend
    from gmail_stub import FakeGmail, from_graph
    back = datetime.now(timezone.utc)
    left = back - timedelta(days=2)
    svc = FakeGmail()
    svc.page = 40
    box, model = GmailBackend("wren.fairbanks84@example.edu", service=svc), Model()
    run(box, model, left)
    msgs = [_mail(i, left + timedelta(minutes=10 * i)) for i in range(150)]
    svc.messages_by_id.update({m["id"]: from_graph({**m, "sentDateTime": m["receivedDateTime"]}) for m in msgs})
    s = run(box, model, back)
    assert s["tag"]["tagged"] == 100 and s["tag"]["waiting"] == 50
    run(box, model, back + timedelta(minutes=2))
    assert run.state()["waiting"] == {} and sum(map(len, model.calls)) == 150
    names = {lb["id"]: lb["name"] for lb in svc.label_list}
    assert all("auto-tagged" in {names.get(x) for x in m["labelIds"]} for m in svc.messages_by_id.values())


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
    ("request failed: timed out", "timeout"), ("HTTP 400: too long", "error"), ("HTTP 500: crashed", "error")])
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
    (1, False, "Not logged in. Please run /login", "sign-in"), (3, False, '{"tags": {"0": {"state": ["fyi"]}}}', "error")])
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
    assert mt.ask_model("p", "haiku") == ({}, {"failed": kind})


def test_a_missing_program_is_no_answer(monkeypatch, tmp_path):
    import hosted_text
    import model_routing
    monkeypatch.setattr(mt, "_remote_mode", lambda: False)
    monkeypatch.setattr(mt, "_owner_state_dir", lambda: tmp_path)
    monkeypatch.setattr(hosted_text, "model_for", lambda task: model_routing.BASE)
    monkeypatch.setattr(model_routing, "need_set_up", lambda *a: None)
    monkeypatch.setattr(mt, "_claude_cmd", lambda: [str(tmp_path / "no-such-program")])
    assert mt.ask_model("p", "haiku") == ({}, {"failed": "missing"})
