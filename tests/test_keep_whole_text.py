"""The keep level of a message is decided from its whole text, the quoted
history included, and a later read can only make it closer. Made-up people
and domains only; nothing reaches the network or the real private dir."""
import json
from types import SimpleNamespace

import pytest

import file_check_mail
from test_keep_levels import (  # noqa: F401  (env is the fixture)
    COLLEAGUE, ME, RECORD, _extract, _msg, _rules, _write_cfg, env)

import admissions_filter as af
import graph_actions as ga
import mail_privacy as mp
import mail_tagger as mt
import plugin_mail as pm
import privacy_rules as pr
import remote_llm as rl

NEW = "The slides for Monday are ready, and the room is booked for all of us from nine."
OLD = "Dear Professor, I am seeking PhD positions in your lab. SECRET-LINE is my number."
WHOLE = (f"{NEW}\n\nOn Mon, Nov 2, 2026 at 9:00 AM Morgan <morgan.applicant@mail.example.net> wrote:\n"
         + "\n".join("> " + ln for ln in OLD.splitlines()))
CHAT = "1a2b-c3d4"


class Mailbox:
    """The mail client of these tests: it counts what is read."""

    def __init__(self, *msgs):
        self.msgs, self.reads = {m["id"]: m for m in msgs}, []

    def get_message_full(self, mid, **kw):
        self.reads.append(mid)
        return self.msgs[mid]

    def get_conversation_messages(self, conv, **kw):
        self.reads.append(conv)
        return [m for m in self.msgs.values() if m["conversationId"] == conv], False

    def get_attachments(self, mid, **kw):
        return []


def _mail(mid="m1", body=WHOLE, frm=COLLEAGUE, kind="text", conv="c1", **kw):
    return {**_msg(mid, conv, frm=frm, subject="Monday", name="Pat Doe", **kw),
            "body": {"contentType": kind, "content": body}}


@pytest.fixture(params=["enforce", "sealed"])
def mode(env, request):  # noqa: F811
    _write_cfg(env, mail=request.param)
    return request.param


@pytest.fixture
def lane(env, monkeypatch, capsys):  # noqa: F811
    """read(verb, id) as a chat lane gets it: the verb prints, the gate
    decides. `lane.model` is what the local model answers, or an error."""
    box = SimpleNamespace(model=dict(RECORD), asked=0, mail=Mailbox())

    def extract(msg, text, cfg, chat=None):
        box.asked += 1
        if isinstance(box.model, Exception):
            raise box.model
        return dict(box.model), {"latency_ms": 1}

    def use(*msgs):
        box.mail = Mailbox(*msgs)
        monkeypatch.setattr(mp, "_default_graph", lambda: box.mail)
        monkeypatch.setattr(ga, "graph", box.mail)

    def read(verb, ident, run=CHAT, **kw):
        if verb == "get-conversation":
            ga.cmd_get_conversation(SimpleNamespace(conversation_id=ident, top=50, max_chars=2000,
                                                    include_drafts=False, **{"full": False, **kw}))
            argv = [verb, "--conversation-id", ident]
        else:
            ga.cmd_get_message(SimpleNamespace(message_id=ident, raw_html=kw.get("raw_html", False)))
            argv = [verb, "--message-id", ident]
        box.printed = capsys.readouterr().out
        out, refusal = mp.release_filter("graph_actions", verb, argv, run, box.printed)
        mp._INDEX_CACHE.update(mtime=None, index=None)
        return json.loads(out) if out else refusal
    monkeypatch.setattr(mp, "extract", extract)
    monkeypatch.setattr(rl, "answers_now", lambda *a, **k: True)
    monkeypatch.setattr(ga, "_user_addresses", lambda: {ME})
    monkeypatch.setattr(ga, "message_attachments", lambda msg: ([], ""))
    box.use, box.read = use, read
    return box


def _level(mid="m1"):
    return mp.level_of(mp.load_index()["by_id"][mid])


def _closed(got) -> bool:
    text = json.dumps(got)
    return "SECRET-LINE" not in text and "slides for Monday" not in text and mp.privacy_rules.plain("local") in text


# ── the texts ─────────────────────────────────────────────────────────

def test_the_whole_text_keeps_the_quoted_lines_without_their_marks():
    msg = _mail(body="Yes.\n\nOn Mon, Pat wrote:\n> > seeking a\n>> PhD   position")
    assert af.whole_text(msg).splitlines() == ["Yes.", "On Mon, Pat wrote:", "seeking a", "PhD position"]
    html = _mail(body="<p>Yes.</p><blockquote>a <b>PhD</b> position</blockquote>", kind="html")
    assert "a PhD position" in af.whole_text(html)
    assert af.whole_text({}) == "" and OLD not in af.body_text(_mail())


def test_a_row_says_what_its_message_scores_only_where_its_text_does_not():
    assert af.whole_score(_mail(), NEW)[af.WHOLE_SCORE] >= af.MATCH_SCORE
    assert af.whole_score(_mail(), WHOLE) == {} == af.whole_score(_mail(body=NEW), NEW)


# ── every read of a message ───────────────────────────────────────────

READS = [("get-message", "m1"), ("get-conversation", "c1")]


@pytest.mark.parametrize("reads", [READS + READS, READS[::-1] * 2])
@pytest.mark.parametrize("answers", [True, False])
def test_each_read_of_a_message_has_the_level_of_its_whole_text(mode, lane, answers, reads):
    lane.use(_mail())
    if not answers:
        lane.model = rl.RemoteLLMError("no answer")
    for verb, ident in reads:
        assert _closed(lane.read(verb, ident)), verb
    if mode == "sealed":
        assert _level() == "local"
    assert _closed(lane.read("get-message", "m1", raw_html=True))
    assert _closed(lane.read("get-conversation", "c1", full=True))
    assert lane.read("get-conversation", "c1", run="cron-morning-1") == mp.KEPT_REFUSAL


def test_a_read_costs_no_second_read_of_the_mail(mode, lane):
    lane.use(_mail(), _mail("m2", body="Noon works for me.", conv="c2"))
    lane.read("get-conversation", "c1")
    lane.read("get-conversation", "c2")
    assert lane.mail.reads == ["c1", "c2"]


def test_a_message_that_quotes_nothing_is_as_before(mode, lane):
    lane.use(_mail(body=NEW))
    got = lane.read("get-conversation", "c1")
    assert "kept_level" not in json.dumps(got) and af.WHOLE_SCORE not in lane.printed
    if mode == "sealed":
        assert _level() == "full" and got["messages"][0]["remote_record"]
    else:
        assert got["messages"][0]["text"] == NEW
        assert lane.read("get-message", "m1")["body"] == NEW


def test_the_other_rows_of_the_thread_are_no_more_open(mode, lane):
    lane.use(_mail(), _mail("m2", body="Pat, the slides for Monday look good."))
    assert _closed(lane.read("get-conversation", "c1"))


# ── the record and the text ───────────────────────────────────────────

def _record(**kw):
    rec = _extract(_msg("m1", "c1", frm=COLLEAGUE, subject="Monday", name="Pat Doe"), NEW, **kw)
    assert rec["keep_level"] == "full"
    return rec


def test_the_text_of_a_read_counts_beside_the_record(mode, lane):
    _record()
    lane.use(_mail())
    assert _closed(lane.read("get-message", "m1"))
    assert _closed(lane.read("get-conversation", "c1"))
    # A row with less in it than the record knows still has the sender.
    index, cfg = mp.load_index(), rl.config()
    assert mp.row_decision({"id": "m1", "text": WHOLE}, index, cfg)[1]["level"] == "local"
    assert mp.row_decision({"id": "m1", "text": NEW}, index, cfg)[1]["level"] == "full"
    assert mp.row_decision({"id": "m1"}, index, cfg)[1]["level"] == "full"


def test_a_text_opens_nothing_that_the_record_keeps(env):  # noqa: F811
    rec = _extract(_mail(), WHOLE)
    assert rec["keep_level"] == "local" and rec["body_chars"] == len(NEW)
    row = {"id": "m1", "text": NEW, "from": {"address": COLLEAGUE}}
    assert mp.row_decision(row, mp.load_index(), rl.config())[1]["level"] == "local"


def test_what_the_user_opened_stays_open(mode, lane):
    """A rule for the sender, and a sender he wrote to."""
    _record()
    lane.use(_mail())
    _rules({"text": "Pat's mail is open.", "match": f"person:{COLLEAGUE}", "level": "full"})
    got = lane.read("get-message", "m1")
    assert "kept_level" not in got
    if mode == "enforce":
        assert "SECRET-LINE" in got["body"]
    assert "kept_level" not in json.dumps(lane.read("get-conversation", "c1"))
    _rules()
    assert _closed(lane.read("get-message", "m1"))
    pr.note_engaged({COLLEAGUE: "2026-11-01T00:00:00Z"})
    pr.reset()
    index, cfg = mp.load_index(), rl.config()
    engaged = mp.decision_of(_extract(_mail("m9", conv="c9"), WHOLE), ctx=mp.keep_context(cfg))
    assert engaged["engaged"] and engaged["level"] != "local"
    for row in ({"id": "m1", "text": WHOLE}, {"id": "m1", "text": WHOLE, "from": {"address": COLLEAGUE}}):
        dec = mp.row_decision(row, index, cfg)[1]
        assert (dec["level"], dec["files_kept"]) == (engaged["level"], True)


def test_a_stored_act_of_the_user_and_his_own_mail_hold(env):  # noqa: F811
    rec = _extract(_mail(), WHOLE)
    rec["keep_facts"].update(exempt="sender restored by the user")
    rl.append(mp.EXTRACTIONS, rec)
    mp._INDEX_CACHE.update(mtime=None, index=None)
    row = {"id": "m1", "text": WHOLE, "from": {"address": COLLEAGUE}}
    opened = mp.level_of(rec)
    assert opened != "local"
    assert mp.row_decision(row, mp.load_index(), rl.config())[1]["level"] == opened
    mine = _extract(_mail("m2", frm=ME, conv="c2"), NEW, own=True)
    assert mine["own"] is True
    got = mp.row_decision({"id": "m2", "text": WHOLE, "from": {"address": ME}}, mp.load_index(), rl.config())
    assert got[1]["level"] == "full"


# ── the other readers of a level ──────────────────────────────────────

def test_the_files_of_a_message_follow_its_whole_text(env, monkeypatch):  # noqa: F811
    _record()
    cfg = rl.config()
    for body, want in ((NEW, ("full", False)), (WHOLE, ("local", True))):
        box = file_check_mail.install(monkeypatch, mp, [_mail(body=body)])
        dec = mp.file_decision("m1", index=mp.load_index(), cfg=cfg, ctx=mp.keep_context(cfg), graph=box)
        assert (dec["level"], bool(dec["files_kept"])) == want


def test_a_plugin_and_the_tagger_take_the_closest_of_the_two(env, monkeypatch):  # noqa: F811
    import model_routing
    monkeypatch.setattr(model_routing, "local_ready", lambda cfg=None: True)
    _record()
    msg = _msg("m1", "c1", frm=COLLEAGUE, subject="Monday", name="Pat Doe")
    assert pm._kept(msg, rl.config(), _mail()) == "admissions"
    assert pm._kept(msg, rl.config(), _mail(body=NEW)) == ""
    assert mt.kept_ids([{**msg, "bodyPreview": NEW}], rl.config()) == set()
    assert mt.kept_ids([{**msg, "bodyPreview": OLD}], rl.config()) == {"m1"}
    # A record of a message that could not be read says nothing of its text.
    rl.append(mp.EXTRACTIONS, {**mp._base_record(msg), "status": "error", "error": "fetch failed"})
    mp._INDEX_CACHE.update(mtime=None, index=None)
    assert mt.kept_ids([{**msg, "bodyPreview": OLD}], rl.config()) == {"m1"}


def test_the_admissions_digest_takes_the_level_of_the_whole_text(env, monkeypatch, tmp_path):  # noqa: F811
    import model_routing
    import preprocess as pp
    monkeypatch.setattr(model_routing, "local_ready", lambda cfg=None: True)
    monkeypatch.setattr(af, "ensure_folder", lambda graph, state: "f1")
    monkeypatch.setattr(af, "_profile", dict)
    for body, kept in ((WHOLE, True), (NEW, False)):
        box = Mailbox(_mail(body=body))
        box.get_messages = lambda fid, days_back, box=box: list(box.msgs.values())
        data = af.collect(graph=box, state_path=tmp_path / "state.json")
        shown = pp.keep_admissions_digest(data, rl.config())["digests"][0]["messages"][0]
        assert (shown["text"], "kept_level" in shown) == (("", True) if kept else (NEW, False))
        assert af.WHOLE_SCORE not in shown and box.reads == ["m1"]


def test_the_model_reads_the_new_text_alone(env, monkeypatch):  # noqa: F811
    seen = []
    monkeypatch.setattr(mp, "extract", lambda msg, text, cfg, chat=None: seen.append(text) or (dict(RECORD), {}))
    rec = mp.process(_mail(), graph=Mailbox(), cfg=rl.config(), full=_mail())
    assert seen == [NEW] and rec["keep_level"] == "local"
    assert "SECRET-LINE" not in json.dumps(rec)
