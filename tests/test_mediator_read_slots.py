"""The mediator's queue loop and the reads that wait for the local model
(mail_mediator._reads, mail_privacy.waits_on_model): such a read holds no
other verb, every one is answered in the end, and each read's row in the
release log names the levels it was served at itself. Made-up people and
domains only; the mail tools and the local model are stubs."""
import json
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_gmail_keep as G  # noqa: E402
from test_gmail_keep import env, summary_rule  # noqa: E402,F401  (the gate's fixtures)

import mail_mediation as M  # noqa: E402
import mail_mediator as MM  # noqa: E402
import mail_privacy as mp  # noqa: E402
import remote_llm as rl  # noqa: E402

WAIT_S = 10.0
QUICK = ("graph_actions", "search-mail", ["search-mail", "--query", "visit"])


def _until(ready, what: str) -> None:
    end = time.monotonic() + WAIT_S
    while not ready():
        assert time.monotonic() < end, what
        time.sleep(0.01)


def _get(mid: str) -> tuple:
    return ("gmail_client", "get-message",
            ["get-message", "--email", G.OWN_ACCOUNT, "--message-id", mid])


class Mediator:
    """The queue on a folder of the test's own. `mail` holds each
    message a get-message prints; `ran` the verbs whose tool ran."""

    def __init__(self, root: Path):
        self.queue, self.audit = root / "mail-queue", root / "mediator.log"
        self.queue.mkdir()
        self.mail: dict = {}
        self.ran: list = []
        self.count = 0

    def child(self, cmd, **kw):
        verb = cmd[2]
        self.ran.append(verb)
        out = self.mail[cmd[cmd.index("--message-id") + 1]] if verb == "get-message" else {"messages": []}
        return types.SimpleNamespace(stdout=json.dumps(out), stderr="", returncode=0)

    def ask(self, tool, verb, argv, **fields) -> str:
        self.count += 1
        rid = f"{self.count:04d}"
        (self.queue / f"req-{rid}.json").write_text(json.dumps(
            {"tool": tool, "verb": verb, "argv": argv, "run_id": G.CHAT, "model": "hosted-model-1",
             "ts": time.time(), **fields}))
        return rid

    def turn(self) -> None:
        """One pass of the queue loop (mail_mediator.main)."""
        for req in sorted(self.queue.glob("req-*.json")):
            MM.handle(str(req))

    def answer(self, rid: str):
        path = self.queue / f"resp-{rid}.json"
        return json.loads(path.read_text()) if path.exists() else None

    def finished(self, rid: str):
        _until(lambda: self.answer(rid) and f"req-{rid}.json" not in MM._reading, f"no answer to {rid}")
        return self.answer(rid)


@pytest.fixture
def med(tmp_path, monkeypatch):
    box = Mediator(tmp_path)
    monkeypatch.setattr(M, "QUEUE", box.queue)
    monkeypatch.setattr(MM, "AUDIT", box.audit)
    monkeypatch.setattr(MM, "STAGING_ROOT", tmp_path / "staging")
    monkeypatch.setattr(MM, "_run_as_resident", None)
    monkeypatch.setattr(MM, "_standing", lambda run_id, owner_run: (run_id, ""))
    monkeypatch.setattr(MM, "subprocess", types.SimpleNamespace(
        run=box.child, TimeoutExpired=subprocess.TimeoutExpired))
    yield box
    _until(lambda: not MM._reading, "a read of this test still runs")


@pytest.fixture
def model(summary_rule, monkeypatch):  # noqa: F811
    """The local model, holding every answer until `go` is set."""
    go, answer = threading.Event(), rl.chat_json

    def held(messages, **kw):
        out = answer(messages, **kw)
        go.wait(timeout=WAIT_S)
        return out
    G.MODEL["answer"] = G.ANSWER
    monkeypatch.setattr(rl, "chat_json", held)
    monkeypatch.setattr(rl, "max_parallel", lambda cfg=None: 2)
    yield types.SimpleNamespace(go=go, calls=G.MODEL["calls"])
    go.set()
    G._settle(WAIT_S)


def _summary_mail(box: Mediator, *mids: str) -> None:
    for mid in mids:
        box.mail[mid] = G.gmail(mid, f"t-{mid}", frm=G.SUMMARY, name="Sam Lund", body=f"{mid} {G.RAW}")


def test_a_verb_is_answered_while_a_kept_read_waits_for_the_local_model(med, model):
    _summary_mail(med, "g1")
    kept, quick = med.ask(*_get("g1")), med.ask(*QUICK)
    med.turn()
    assert med.answer(quick)["rc"] == 0
    _until(lambda: model.calls, "the read never asked the local model")
    assert med.answer(kept) is None
    # The loop comes round again: the waiting read keeps its request file
    # and is not run a second time.
    med.turn()
    assert (med.queue / f"req-{kept}.json").exists() and med.ran.count("get-message") == 1
    model.go.set()
    got = json.loads(med.finished(kept)["stdout"])
    assert got["body"].startswith("Sam asks") and "RAW" not in json.dumps(got)
    assert not (med.queue / f"req-{kept}.json").exists()


def test_more_kept_reads_than_places_are_all_answered_and_hold_no_quick_verb(med, model):
    mids = [f"g{i}" for i in range(MM.READ_MAX + 3)]
    _summary_mail(med, *mids)
    kept = [med.ask(*_get(mid)) for mid in mids]
    med.turn()
    for _ in range(3):
        quick = med.ask(*QUICK)
        med.turn()
        assert med.answer(quick)["rc"] == 0
    assert [med.answer(rid) for rid in kept] == [None] * len(kept)
    assert med.ran.count("get-message") <= MM.READ_MAX
    model.go.set()
    for rid in kept:
        assert json.loads(med.finished(rid)["stdout"])["body"].startswith("Sam asks")
    assert med.ran.count("get-message") == len(kept)


def test_reads_at_the_same_time_are_each_logged_with_their_own_levels(med, model, monkeypatch):
    """Every read is decided before the first is logged, so a level that
    one read left for another would show."""
    med.mail = {"g1": G.gmail("g1", "t1", frm=G.SUMMARY, name="Sam Lund"),
                "g2": G.gmail("g2", "t2", frm=G.PLAIN, name="Kim")}
    model.go.set()
    both, note, decided = threading.Barrier(2), mp.note_release, []

    def noted(*a, **k):
        decided.append(k["decided"])
        both.wait(timeout=WAIT_S)
        note(*a, **k)
    monkeypatch.setattr(mp, "note_release", noted)
    rids = [med.ask(*_get("g1")), med.ask(*_get("g2"))]
    med.turn()
    for rid in rids:
        assert med.finished(rid)["rc"] == 0
    rows = rl.read(mp.RELEASES)
    assert sorted(json.dumps(r["levels"]) for r in rows) == ['{"full": 1}', '{"summary": 1}']
    assert all(r["messages"] == 1 and r["provider"] == "gmail" for r in rows)
    # The levels come from the read's own gate, not from a second look at
    # what it served.
    assert sorted(json.dumps(d, sort_keys=True) for d in decided) == [
        '{"levels": {"t1": "summary"}, "messages": 1}', '{"levels": {"t2": "full"}, "messages": 1}']


def test_a_read_whose_caller_gave_up_takes_no_place(med, model):
    _summary_mail(med, "g1", "g2", "g3", "g4")
    late = med.ask(*_get("g1"), ts=time.time() - M.TIMEOUT_S - 1)
    model.go.set()
    med.turn()
    _until(lambda: not MM._reading, "the read never left the queue")
    assert med.ran == [] and model.calls == [] and med.answer(late) is None
    assert list(med.queue.glob("req-*")) == []
    assert med.audit.read_text().count("CALLER-GONE") == 1
    # A request that does not say when it was sent is answered.
    for mid, ts in (("g2", None), ("g3", "soon"), ("g4", 10 ** 400)):
        rid = med.ask(*_get(mid), ts=ts)
        med.turn()
        assert json.loads(med.finished(rid)["stdout"])["body"].startswith("Sam asks")


def test_a_read_that_breaks_is_answered_and_leaves_the_queue(med, model, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("words of a message")
    monkeypatch.setattr(MM, "_execute", broken)
    rid = med.ask(*_get("g1"))
    med.turn()
    got = med.finished(rid)
    assert got["rc"] == 3 and "words of a message" not in json.dumps(got) + med.audit.read_text()
    assert list(med.queue.glob("req-*")) == []


def test_reads_that_ask_the_local_model_take_turns_and_each_gets_its_records(summary_rule, monkeypatch):  # noqa: F811
    """With a model that answers within the budget, a second read neither
    finds the model's places taken nor spends its time waiting for them."""
    answer = rl.chat_json

    def slow(messages, **kw):
        time.sleep(0.3)
        return answer(messages, **kw)
    G.MODEL["answer"] = G.ANSWER
    monkeypatch.setattr(rl, "chat_json", slow)
    monkeypatch.setattr(rl, "max_parallel", lambda cfg=None: 1)
    monkeypatch.setattr(mp, "TRANSIENT_BUDGET_S", 2.0)
    got: dict = {}

    def read(mid):
        out, _ = mp.release_filter(*_get(mid), G.CHAT, json.dumps(
            G.gmail(mid, f"t-{mid}", frm=G.SUMMARY, name="Sam Lund", body=f"{mid} {G.RAW}")))
        got[mid] = json.loads(out)
    readers = [threading.Thread(target=read, args=(f"g{i}",)) for i in range(4)]
    for t in readers:
        t.start()
    for t in readers:
        t.join(timeout=WAIT_S)
    assert len(got) == 4 and all(m["body"].startswith("Sam asks") for m in got.values()), got


def test_a_read_that_finds_the_model_held_by_a_late_call_ends_at_once(summary_rule, monkeypatch):  # noqa: F811
    """A model slower than the budget: its late call keeps the one place,
    so the next read asks nothing, waits for nothing and shows no kept
    text. When that call ends, a read is answered again."""
    answer, go = rl.chat_json, threading.Event()

    def held(messages, **kw):
        out = answer(messages, **kw)
        go.wait(timeout=WAIT_S)
        return out
    G.MODEL["answer"] = G.ANSWER
    monkeypatch.setattr(rl, "chat_json", held)
    monkeypatch.setattr(rl, "max_parallel", lambda cfg=None: 1)
    monkeypatch.setattr(mp, "TRANSIENT_BUDGET_S", 0.2)

    def read(mid):
        out, refusal = mp.release_filter(*_get(mid), G.CHAT, json.dumps(
            G.gmail(mid, f"t-{mid}", frm=G.SUMMARY, name="Sam Lund", body=f"{mid} {G.RAW}")))
        assert refusal == "" and "RAW" not in out
        return json.loads(out)
    try:
        assert read("g0")["remote_unread"] is True
        monkeypatch.setattr(mp, "TRANSIENT_BUDGET_S", WAIT_S)
        t0 = time.monotonic()
        assert read("g1")["remote_unread"] is True
        assert time.monotonic() - t0 < WAIT_S / 2 and len(G.MODEL["calls"]) == 1
    finally:
        go.set()
        G._settle(WAIT_S)
    assert read("g0")["body"].startswith("Sam asks") and len(G.MODEL["calls"]) == 1
    assert read("g1")["body"].startswith("Sam asks") and len(G.MODEL["calls"]) == 2


@pytest.mark.parametrize("tool, argv, waits", [
    ("graph_actions", ["get-message", "--message-id", "m"], True),
    ("graph_actions", ["get-conversation", "--conversation-id", "c"], True),
    ("mail_actions", ["get-message", "--provider", "outlook", "--message-id", "m"], True),
    ("mail_actions", ["get-message", "--provider", "gmail", "--message-id", "m"], True),
    ("gmail_client", ["get-thread", "--thread-id", "t"], True),
    # The rest stay in the loop, in the order they came.
    ("graph_actions", ["search-mail", "--query", "x"], False),
    ("graph_actions", ["list-mail"], False),
    ("mail_actions", ["search", "--provider", "gmail", "--query", "x"], False),
    ("gmail_client", ["get-draft", "--draft-id", "d"], False),
    ("mail_actions", ["get-draft", "--provider", "outlook", "--draft-id", "d"], False),
    ("graph_actions", ["download-attachment", "--message-id", "m"], False),
    ("graph_actions", ["create-reply", "--message-id", "m"], False),
    ("mail_actions", ["update-draft", "--provider", "gmail", "--draft-id", "d"], False),
    ("google_calendar_client", ["get-events"], False),
    ("plugin:p", ["get-message"], False),
])
def test_only_the_reads_a_record_is_made_for_leave_the_loop(env, tool, argv, waits):  # noqa: F811
    assert MM._waits_on_model(tool, argv[0], argv) is waits


def test_a_read_stays_in_the_loop_when_no_model_reads_kept_mail(env, monkeypatch):  # noqa: F811
    tool, verb, argv = _get("g1")
    G._write_cfg(env, mail="off")
    assert MM._waits_on_model(tool, verb, argv) is False
    monkeypatch.setattr(mp, "waits_on_model", lambda *a: 1 / 0)
    assert MM._waits_on_model(tool, verb, argv) is False


def test_the_threads_of_served_messages_are_kept_from_many_reads_at_once(monkeypatch):
    class Seen(dict):
        """Gives way to the other threads between the look for the oldest
        entry and its removal."""

        def __iter__(self):
            first = super().__iter__()
            time.sleep(0.002)
            return first
    monkeypatch.setattr(mp, "_SEEN_CONVS", Seen())
    monkeypatch.setattr(mp, "SEEN_CONVS_CAP", 3)
    failed: list = []

    def note(n):
        try:
            for i in range(20):
                mp._note_convs([(f"m{n}-{i}", f"c{i}")])
        except Exception as e:
            failed.append(e)
    threads = [threading.Thread(target=note, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert failed == [] and len(mp._SEEN_CONVS) == 3


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
