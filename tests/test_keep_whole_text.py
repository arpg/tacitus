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

MORGAN = "morgan.applicant@mail.example.net"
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

    def get_folder(self, name):
        return {"id": f"f-{name}"}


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


def test_the_words_of_a_message_are_told_from_the_words_it_quotes():
    head = "On Mon, Nov 2, 2026 at 9:00 AM Pat <pat@a.example.org> wrote:"
    msg = _mail(body=f"Mine.\n\n{head}\n> Theirs.\n>\n> On Sun, Kim <kim@b.example.org> wrote:\n> > Older.")
    assert [(a, t.split()[-1]) for a, t in af.whole_text(msg).blocks if a and not t.endswith(":")] == [
        ("pat@a.example.org", "Theirs."), ("kim@b.example.org", "Older.")]
    html = _mail(body=f"<p>Mine.</p><p>{head.replace('<', '&lt;').replace('>', '&gt;')}</p>"
                      "<blockquote><p>Theirs.</p></blockquote>", kind="html")
    outlook = _mail(body="Mine.\n\nFrom: Pat <pat@a.example.org>\nSent: Monday\nTo: Kim\nSubject: Hi\n\nTheirs.")
    for m in (html, outlook):
        blocks = af.whole_text(m).blocks
        assert "Theirs." in "".join(t for a, t in blocks if a == "pat@a.example.org")
        assert "Mine." in "".join(t for a, t in blocks if a is None)
    nobody = af.whole_text(_mail(body="Mine.\n> Theirs.")).blocks
    assert [a for a, _t in nobody] == [None, ""]


def test_a_row_says_what_its_message_scores_only_where_its_text_does_not():
    said = af.whole_score(_mail(), NEW)[af.WHOLE_SCORE]
    assert said["score"] >= af.MATCH_SCORE and said["quoted"] == [MORGAN] and not said["alone"]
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
    assert _level() == "local"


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


# ── what a read finds closer is stored ────────────────────────────────

def _old(rec: dict) -> dict:
    """The record as one that was made from the new text alone."""
    rec = {**rec, "keep_facts": {k: v for k, v in rec["keep_facts"].items() if k != "quoted"}}
    rl.append(mp.EXTRACTIONS, rec)
    _fresh()
    return rec


def _fresh():
    mp._INDEX_CACHE.update(mtime=None, index=None)


def _row(mid="m1", conv="c1", frm=COLLEAGUE, preview=NEW, **kw):
    return {"id": mid, "conversation_id": conv, "subject": "Monday", "from": {"address": frm, "name": "Pat Doe"},
            "to": [ME], "cc": [], "received": _msg(mid, conv)["receivedDateTime"], "preview": preview, **kw}


def _listed(verb, *rows, run=CHAT):
    data = list(rows)
    out, refusal = mp.release_filter("graph_actions", verb, [verb], run, json.dumps(data))
    _fresh()
    return refusal or json.loads(out)


def _shows(got) -> bool:
    return "slides for Monday" in json.dumps(got)


@pytest.mark.parametrize("first", READS + [("get-message", "raw")])
@pytest.mark.parametrize("stored", [True, False])
def test_after_one_whole_read_every_other_reader_is_as_close(env, lane, first, stored):  # noqa: F811
    import keep_gate
    if stored:
        _old(_record())
    lane.use(_mail())
    lane.model = rl.RemoteLLMError("no answer")
    assert _shows(_listed("search-mail", _row())) and _shows(_listed("list-mail", _row()))
    verb, ident = first
    assert _closed(lane.read(verb, "m1" if ident == "raw" else ident, raw_html=ident == "raw"))
    for name in ("search-mail", "list-mail"):
        assert not _shows(_listed(name, _row()))
        assert not _shows(_listed(name, _row(), run="cron-morning-1"))
    index, cfg = mp.load_index(), rl.config()
    assert mp.conversation_level("c1", index, mp.keep_context(cfg)) == "local"
    item = {"id": "i1", "message_id": "m1", "conversation_id": "c1"}
    assert keep_gate.levels([item])["i1"] == "local"
    # One read says it once.
    n = len(rl.read(mp.EXTRACTIONS))
    lane.read("get-message", "m1")
    assert len(rl.read(mp.EXTRACTIONS)) == n


def test_the_owners_full_turn_and_a_refused_run_store_the_level_too(env, lane):  # noqa: F811
    _old(_record())
    lane.use(_mail())
    assert lane.read("get-message", "m1", run="cron-morning-1") == mp.KEPT_REFUSAL
    assert _level() == "local"


def test_a_message_kept_by_a_read_is_still_new_mail_for_the_model(env, lane):  # noqa: F811
    msg = _mail()
    lane.use(msg)
    lane.read("get-conversation", "c1")
    rec = mp.load_index()["by_id"]["m1"]
    if rec["status"] != "ok":
        assert rec["status"] == mp.UNREAD
    rl.append(mp.EXTRACTIONS, {**mp._base_record(msg), "status": mp.UNREAD, "keep_level": "local",
                               mp.KEEP_FIELD: "admissions", "keep_facts": rec["keep_facts"], "id": "m5",
                               "key": "c5|" + msg["receivedDateTime"], "conversation_id": "c5"})
    _fresh()
    new, state = {**msg, "id": "m5", "conversationId": "c5"}, {"seen": {}, "attempts": {}, "waits": {}}
    lane.use(msg, new)
    counts = mp.run_pass([new], graph=lane.mail, cfg=rl.config(), state=state, cap=None, user={ME})
    old = {**mp.load_index()["by_id"]["m1"], "received": "2025-01-01T00:00:00Z", "status": mp.UNREAD}
    assert mp._read_asks(old, state, {ME}, mp._now())
    assert counts["ok"] == 1 and mp.load_index()["by_id"]["m5"]["status"] == "ok" and _level("m5") == "local"


def test_a_read_that_shows_less_stores_nothing(env, lane):  # noqa: F811
    _old(_record())
    n = len(rl.read(mp.EXTRACTIONS))
    _listed("search-mail", _row(preview=OLD))
    assert len(rl.read(mp.EXTRACTIONS)) == n
    lane.use(_mail(body=NEW))
    lane.read("get-message", "m1")
    assert len(rl.read(mp.EXTRACTIONS)) == n


@pytest.mark.parametrize("stored", [True, False])
def test_a_thread_kept_by_its_first_read_asks_the_model_once(env, lane, stored):  # noqa: F811
    """An answer that cannot be used is stored, and the tick alone asks for
    the message again."""
    lane.model = rl.ModelOutputError("not the JSON asked for")
    _write_cfg(env, mail="sealed")
    msgs = [_mail(f"m{i}", received=f"2026-11-0{i}T09:00:00Z") for i in range(1, 5)]
    lane.use(*msgs)
    if stored:
        mp._store_closer({m["id"]: (None, m, mp.keep_decision(m, af.whole_text(m), rl.config())[0])
                          for m in msgs}, rl.config())
        assert mp.load_index()["by_id"]["m1"]["status"] == mp.UNREAD
        _fresh()
    for n in range(1, 4):
        assert _closed(lane.read("get-conversation", "c1"))
        assert (lane.asked, len(lane.mail.reads)) == (4, n)
    rec = mp.load_index()["by_id"]["m1"]
    assert rec["status"] == "error" and rec["keep_level"] == "local"


def test_the_record_of_the_model_keeps_what_the_first_read_found(env, lane):  # noqa: F811
    """The read had more of the text than the one the model's record is of."""
    msg = _mail(body=NEW)
    facts = mp.keep_decision(msg, af.whole_text(_mail()), rl.config())[0]
    assert mp._store_closer({"m1": (None, msg, facts)}, rl.config()) == 1
    # Without its date a message has no key of its own to store under.
    assert mp._store_closer({"m2": (None, {**msg, "id": "m2", "receivedDateTime": ""}, facts)}, rl.config()) == 0
    _fresh()
    lane.use(msg)
    rec, asked = mp.read_once(msg, graph=lane.mail, cfg=rl.config())
    _fresh()
    assert asked and rec["status"] == "ok" and _level() == "local"


def test_the_briefing_reads_a_message_that_has_its_level_alone(env, lane):  # noqa: F811
    import mail_gate
    pr.note_engaged({COLLEAGUE: "2026-11-01T00:00:00Z"})
    pr.reset()
    msg = _mail(received=mp._iso(mp._now()))
    lane.use(msg)
    facts = mp.keep_decision(msg, af.whole_text(msg), rl.config())[0]
    mp._store_closer({"m1": (None, msg, facts)}, rl.config())
    _fresh()
    assert mp.load_index()["by_id"]["m1"]["status"] == mp.UNREAD
    gate = mail_gate.Gate([msg], label="briefing", cfg=rl.config(), graph=lane.mail)
    assert lane.asked == 1 and gate.classify({"id": "m1"})[1]["result"]["ask"] == RECORD["ask"]
    assert _level() == "summary"


def test_a_message_that_moved_keeps_the_level_of_its_first_whole_read(mode, lane):
    """The mailbox gives it a new id when it moves."""
    _old(_record())
    lane.use(_mail("m1-moved"))
    assert _closed(lane.read("get-message", "m1-moved"))
    assert _level("m1") == _level("m1-moved") == "local"
    assert not _shows(_listed("search-mail", _row("m1-moved")))
    assert mp.conversation_level("c1", mp.load_index(), mp.keep_context(rl.config())) == "local"


# ── whose words match ─────────────────────────────────────────────────

MINE = "I have two PhD positions open in my lab this year, and we are looking for PhD students."


def _quoting(words, who, own="Noon works for me, see you then at the usual place."):
    return (f"{own}\n\nOn Mon, Nov 2, 2026 at 9:00 AM Someone <{who}> wrote:\n"
            + "\n".join("> " + ln for ln in words.splitlines()))


def test_the_users_own_words_in_a_reply_close_no_mail_of_someone_he_writes_with(mode, lane):
    body = _quoting(MINE, ME)
    lane.use(_mail(body=body))
    index, cfg = mp.load_index(), rl.config()
    assert mp.row_decision(_row(preview="", text=body), index, cfg)[1]["level"] == "local"
    pr.note_engaged({COLLEAGUE: "2026-11-01T00:00:00Z"})
    pr.reset()
    dec = mp.row_decision(_row(preview="", text=body), index, cfg)[1]
    assert (dec["level"], dec["files_kept"]) == ("full", False)
    assert "kept_level" not in json.dumps(lane.read("get-message", "m1"))
    assert lane.read("get-conversation", "c1", run="cron-morning-1") != mp.KEPT_REFUSAL
    # Someone else's words, or his own, still count.
    for text in (_quoting(OLD, MORGAN), _quoting(MINE, ME, own=OLD), _quoting(MINE + "\n" + _quoting(OLD, MORGAN), ME)):
        assert mp.row_decision(_row(preview="", text=text), index, cfg)[1]["level"] == "summary"


@pytest.mark.parametrize("opened", ["rule", "engaged", "restored"])
@pytest.mark.parametrize("stored", [True, False])
def test_a_reply_is_no_closer_than_the_message_it_quotes(mode, lane, opened, stored):
    first = _mail("a1", body=OLD, frm=MORGAN, received="2026-11-02T16:00:00Z")
    reply = _mail("b1", body=_quoting(OLD, MORGAN), received="2026-11-02T18:00:00Z")
    want = "summary"
    if opened == "rule":
        _rules({"text": "Morgan's mail is open.", "match": f"person:{MORGAN}", "level": "full"})
        want = "full"
    elif opened == "engaged":
        pr.note_engaged({MORGAN: "2026-11-01T00:00:00Z"})
        pr.reset()
    if stored or opened == "restored":
        rec = _extract(first, OLD)
        if opened == "restored":
            rec["keep_facts"].update(exempt="sender restored by the user")
            rl.append(mp.EXTRACTIONS, rec)
        if stored:
            _extract(reply, reply["body"]["content"])
        _fresh()
    lane.use(first, reply)
    got = lane.read("get-conversation", "c1", full=True)
    assert mp.privacy_rules.plain("local") not in json.dumps(got)
    if want == "full":
        assert "kept_level" not in json.dumps(got)
    index, cfg = mp.load_index(), rl.config()
    if stored:
        import thread_keys
        assert thread_keys.keep_check()("e1", reply) == want
        assert mp.level_of(index["by_id"]["b1"]) == want
        assert mp.conversation_level("c1", index, mp.keep_context(cfg)) == want


def test_a_quote_opens_nothing_the_user_did_not_open(env):  # noqa: F811
    """The one quoted has no message of his in the thread, or is not the only
    one quoted, or a rule keeps the one who quotes."""
    _rules({"text": "Morgan's mail is open.", "match": f"person:{MORGAN}", "level": "full"})
    cfg, body = rl.config(), _quoting(OLD, MORGAN)
    row = _row("b1", preview="", text=body)
    assert mp.row_decision(row, mp.load_index(), cfg)[1]["level"] == "local"
    _extract(_mail("a1", body=OLD, frm=MORGAN), OLD)
    assert mp.row_decision(row, mp.load_index(), cfg)[1]["level"] == "full"
    two = body + "\n\n" + _quoting(OLD, "kim.applicant@mail.example.net", own="")
    assert mp.row_decision({**row, "text": two}, mp.load_index(), cfg)[1]["level"] == "local"
    nobody = "Yes.\n" + "\n".join("> " + ln for ln in OLD.splitlines())
    assert mp.row_decision({**row, "text": nobody}, mp.load_index(), cfg)[1]["level"] == "local"
    _rules({"text": "Morgan's mail is open.", "match": f"person:{MORGAN}", "level": "full"},
           {"text": "Pat's mail stays here.", "match": f"person:{COLLEAGUE}", "level": "local"})
    assert mp.row_decision(row, mp.load_index(), rl.config())[1]["level"] == "local"


@pytest.mark.parametrize("engaged", [True, False])
def test_the_users_draft_is_as_close_as_the_message_it_quotes(env, lane, engaged):  # noqa: F811
    draft = {**_mail("d1", body=_quoting(OLD, MORGAN, own="Dear Morgan, thank you for the note."), frm=ME),
             "isDraft": True}
    lane.use(draft)
    if engaged:
        pr.note_engaged({MORGAN: "2026-11-01T00:00:00Z"})
        pr.reset()
    got = lane.read("get-message", "d1")
    assert "SECRET-LINE" not in json.dumps(got) and "kept_level" in got
    assert "SECRET-LINE" not in json.dumps(lane.read("get-message", "d1", run="cron-morning-1"))
    # A draft with his own words alone, or a colleague's inside, is open.
    for body in (MINE, _quoting(MINE, ME), _quoting(MINE, "staff@example.edu")):
        lane.use({**draft, "body": {"contentType": "text", "content": body}})
        assert "kept_level" not in lane.read("get-message", "d1")


@pytest.mark.parametrize("engaged", [True, False])
def test_the_users_own_question_is_no_closer_than_the_answer_that_quotes_it(mode, lane, engaged):
    """What is kept of his thread is what the answers in it are kept for."""
    import keep_gate
    if engaged:
        pr.note_engaged({COLLEAGUE: "2026-11-01T00:00:00Z"})
        pr.reset()
    asked = _mail("q1", body=MINE, frm=ME, received="2026-11-02T16:00:00Z")
    answer = _mail("a1", body=_quoting(MINE, ME), received="2026-11-02T18:00:00Z")
    _extract(asked, MINE, own=True)
    _extract(answer, answer["body"]["content"])
    _fresh()
    lane.use(asked, answer)
    got = [lane.read("get-message", "q1"), lane.read("get-conversation", "c1")]
    assert ("kept_level" in json.dumps(got)) != engaged
    item = {"id": "i1", "message_id": "q1", "conversation_id": "c1"}
    assert (keep_gate.levels([item])["i1"] == "full") == engaged


@pytest.mark.parametrize("stored", [True, False])
def test_the_users_answer_is_no_closer_than_the_message_it_answers(mode, lane, stored):
    """He opened Pat's mail, which quotes Morgan; his answer quotes both."""
    asks = _mail("a1", body=_quoting(OLD, MORGAN), received="2026-11-02T16:00:00Z")
    mine = _mail("b1", body=_quoting(asks["body"]["content"], COLLEAGUE), frm=ME,
                 received="2026-11-02T18:00:00Z")
    other = _mail("b2", body=_quoting(OLD, "kim.applicant@mail.example.net"), frm=ME,
                  received="2026-11-02T19:00:00Z")
    rule = {"text": "Pat's mail is open.", "match": f"person:{COLLEAGUE}", "level": "full"}
    _rules(rule)
    lane.use(asks, {**mine, "parentFolderId": "f-sentitems"})
    if stored:
        _extract(asks, asks["body"]["content"])
        _extract(mine, mine["body"]["content"], own=True)
        _fresh()
        got = lane.read("get-conversation", "c1", full=True)
        assert "kept_level" not in json.dumps(got) and _level("b1") == "full"
        assert mp.conversation_level("c1", mp.load_index(), mp.keep_context(rl.config())) == "full"
        # Someone that message does not quote is not opened with it.
        assert _extract(other, other["body"]["content"], own=True)["keep_level"] != "full"
        _rules()
        assert _level("b1") != "full"
        return
    rows = [_row(m["id"], frm=m["from"]["emailAddress"]["address"], preview="", text=m["body"]["content"],
                 is_draft=m["id"] == "b1") for m in (asks, mine)]
    levels = {m["id"]: mp.row_decision(m, mp.load_index(), rl.config(),
                                       {**mp.keep_context(rl.config()), "read_rows": {"c1": rows}})[1]["level"]
              for m in rows}
    assert levels == {"a1": "full", "b1": "full"}


def test_each_quoted_person_counts_by_his_own_words(env):  # noqa: F811
    """One weak phrase each from two people is not applicant mail, and two
    from one person are."""
    weak = ["We are looking for PhD students.", "The CV is attached."]
    assert [af.score_text("", w)[0] for w in weak] == [1, 1]
    two = _quoting(weak[0], MORGAN) + "\n\n" + _quoting(weak[1], "kim@b.example.org", own="")
    assert af.match("", af.whole_text(_mail(body=two))) == {"score": 0, "alone": False, "quoted": []}
    assert mp.row_decision(_row(preview="", text=two), mp.load_index(), rl.config())[1]["level"] == "full"
    one = af.match("", af.whole_text(_mail(body=_quoting("\n".join(weak), MORGAN))))
    assert one == {"score": 2, "alone": False, "quoted": [MORGAN]}
    # The parts of one message are its sender's words together.
    parts = af.match("", *map(af.whole_text, (_mail(body=w) for w in weak)))
    assert parts == {"score": 2, "alone": True, "quoted": []}


@pytest.mark.parametrize("to,is_open", [("staff@example.edu", True), (COLLEAGUE, False)])
def test_a_quote_that_names_nobody_is_a_colleagues_among_colleagues(env, to, is_open):  # noqa: F811
    body = "I agree.\n" + "\n".join("> " + ln for ln in MINE.splitlines())
    row = _row(frm=ME, preview="", text=body, is_draft=True, to=[to])
    pr.note_engaged({COLLEAGUE: "2026-11-01T00:00:00Z"})
    pr.reset()
    assert (mp.row_decision(row, mp.load_index(), rl.config())[1]["level"] == "full") == is_open


# ── the texts a reader shows a part of ────────────────────────────────

LONG = "<p>" + "The agenda for the board has many points. " * 160 + "</p>"


@pytest.mark.parametrize("raw", [True, False])
def test_a_long_message_is_decided_from_what_is_past_the_cut_too(mode, lane, raw):
    lane.use(_mail(body=f"{LONG}<p>{OLD}</p>", kind="html"))
    got = lane.read("get-message", "m1", raw_html=raw)
    assert "SECRET-LINE" not in json.dumps(got) and "agenda" not in json.dumps(got)
    assert af.WHOLE_SCORE in lane.printed and af.WHOLE_SCORE not in json.dumps(got)
    assert lane.read("get-message", "m1", run="cron-morning-1", raw_html=raw) == mp.KEPT_REFUSAL


def test_one_phrase_far_down_a_long_text_does_not_close_it(mode, lane):
    """A digest has a line about open positions by the way. An applicant's
    letter below a long text says more than one."""
    digest = "The agenda for the board has many points. " * 210
    line = "Three PhD positions are open in Ghent. "
    assert len(digest) > af.BODY_CHARS and af.score_text("", line)[0] == af.MATCH_SCORE
    lane.use(_mail(body=digest + line + digest))
    assert "kept_level" not in json.dumps([lane.read(*r) for r in READS])
    index, cfg = mp.load_index(), rl.config()
    for body, level in ((digest + line, "full"), (_quoting(digest + line, MORGAN), "full"),
                        (line + digest, "local"), (digest + OLD, "local"), (_quoting(digest + OLD, MORGAN), "local")):
        assert mp.row_decision(_row("m9", "c9", preview="", text=body), index, cfg)[1]["level"] == level
    # The marks of its HTML, read as text, push no line past that point.
    row = mp._gmail_whole({"subject": "Monday", "body": "<p>" + "<br class='wide-line'>" * 400 + line})
    assert row[af.WHOLE_SCORE]["alone"]


def test_a_first_read_of_the_html_stores_the_level_the_tick_would(mode, lane):
    html = "<p>Hello.</p><p>I am seeking <b>PhD</b> <i>positions</i> in your lab. SECRET-LINE</p>"
    msg = _mail(body=html, kind="html")
    lane.use(msg)
    assert "SECRET-LINE" not in json.dumps(lane.read("get-message", "m1", raw_html=True))
    assert _level() == "local"
    mp.run_pass([msg], graph=lane.mail, cfg=rl.config(), state={"seen": {}, "attempts": {}, "waits": {}},
                cap=None, user={ME})
    _fresh()
    assert _level() == "local"


def test_a_message_with_no_words_of_its_own_is_decided_from_the_ones_it_quotes(mode, lane):
    _old(_record())
    lane.use(_mail(body="\n".join("> " + ln for ln in OLD.splitlines())))
    got = lane.read("get-conversation", "c1")
    assert mp.privacy_rules.plain("local") in json.dumps(got)
    index, cfg = mp.load_index(), rl.config()
    _old(_extract(_msg("m7", "c7", frm=COLLEAGUE, subject="Monday"), NEW))
    said = af.whole_score(_mail(), "")
    assert mp.row_decision(_row("m7", "c7", preview="", text="", **said), mp.load_index(), cfg)[1]["level"] == "local"


def test_the_bots_own_read_closes_the_thread_and_shows_no_mark(mode, lane):
    _old(_record())
    lane.use(_mail(), _mail("m2", body="Pat, the slides for Monday look good."))
    lane.read("get-conversation", "c1")
    _old(_record())
    data = json.loads(lane.printed)
    assert af.WHOLE_SCORE in json.dumps(data)
    got = mp.read_view("get-conversation", data)
    assert not _shows(got) and af.WHOLE_SCORE not in json.dumps(got)


def test_a_row_that_names_no_thread_has_the_one_of_its_record(env):  # noqa: F811
    """The thread is one the user wrote in, so its mail is open to him at
    the summary."""
    _old(_record())
    import remote_llm
    st = mp.load_state()
    st["sent_threads"] = {"c1": "2026-11-02T09:00:00Z"}
    st["sent_rule"] = pr.SENT_RULE
    with mp._tick_lock():
        mp.save_state(st)
    pr.reset()
    pr.note_engaged({"someone@else.example.org": "2026-11-01T00:00:00Z"}, fresh=True)
    pr.reset()
    cfg = remote_llm.config()
    row = {"id": "m1", "text": WHOLE, "from": {"address": COLLEAGUE}}
    assert mp.row_decision(row, mp.load_index(), cfg)[1]["level"] == \
        mp.row_decision({**row, "conversation_id": "c1"}, mp.load_index(), cfg)[1]["level"] == "summary"


def test_the_users_own_message_and_the_thread_keys_see_the_quoted_words(env, monkeypatch):  # noqa: F811
    import thread_keys
    assert thread_keys.keep_check()("e1", _mail()) == "local"
    assert thread_keys.keep_check()("e2", _mail(body=NEW)) == "full"
    mine = _mail("m3", body=_quoting(OLD, MORGAN), frm=ME, conv="c3")
    monkeypatch.setattr(mp.own_mail, "sent_by_user", lambda *a, **k: True)
    monkeypatch.setattr(mp, "_inline_records", lambda todo, **k: list(todo))
    from test_keep_levels import NOW
    mp._read_own([mine], graph=Mailbox(mine), cfg=rl.config(), chat=None, user={ME}, now=NOW)
    _fresh()
    rec = mp.load_index()["by_id"]["m3"]
    assert rec["own"] and mp.level_of(rec) == "local"


def test_words_below_a_quote_are_the_senders_in_every_reader(mode, lane):
    """With no mark for a quote the end of it is lost when the HTML becomes
    text, so the check of a message's files keeps who wrote what."""
    pr.note_engaged({COLLEAGUE: "2026-11-01T00:00:00Z"})
    pr.reset()
    msg = _mail(body=f"<p>On Mon, Nov 2, 2026 at 9:00 AM Someone &lt;{ME}&gt; wrote:</p>"
                     f"<blockquote><p>See you then.</p></blockquote><p>{OLD}</p>", kind="html")
    row, _people = mp._check_row(json.loads(json.dumps(msg)))
    assert mp.row_decision(row, mp.load_index(), rl.config())[1]["level"] == "summary"
    lane.use(msg)
    # A row kept at the summary shows no mark, in a turn and in a scheduled run.
    for run in (CHAT, "cron-morning-1"):
        got = json.dumps(lane.read("get-message", "m1", run=run))
        assert af.WHOLE_SCORE in lane.printed
        assert pr.plain("summary") in got and "SECRET-LINE" not in got and af.WHOLE_SCORE not in got
    data = json.loads(lane.printed)
    view = mp.level_view(data, *mp.row_decision(data, mp.load_index(), rl.config()))
    assert view["kept_level"] == pr.plain("summary") and af.WHOLE_SCORE not in view


@pytest.mark.parametrize("level", ["facts", "summary", "full"])
@pytest.mark.parametrize("kept_by", ["domain:other.example.org", "person:kim@other.example.org"])
def test_the_rules_for_whom_the_user_writes_to_count_beside_the_quoted_words(env, kept_by, level):  # noqa: F811
    """The user's own message is as close as his rule for the one he writes
    to, whatever words are below his and in whichever order the rules came."""
    keeps = {"text": "This mail stays private.", "match": kept_by, "level": "local"}
    lifts = {"text": "This applicant is known.", "match": f"person:{MORGAN}", "level": level}
    for first, then in ((keeps, lifts), (lifts, keeps)):
        _rules(first, then)
        ctx = pr.build_context()
        for quoted in ([], [MORGAN]):
            facts = {"listed": "", "topic": bool(quoted), "participants": [ME, "kim@other.example.org"],
                     "quoted": quoted}
            got = pr.decide(facts, sender=ME, conv="c9", own=True, ctx=ctx)
            assert (got["level"], got["files_kept"]) == ("local", True), (first, quoted, got)


def test_a_rule_for_the_quoted_person_that_keeps_mail_opens_no_message_of_the_user(env):  # noqa: F811
    _rules({"text": "Only the facts of this mail.", "match": f"person:{MORGAN}", "level": "facts"})
    facts = {"listed": "", "topic": True, "participants": [ME, COLLEAGUE], "quoted": [MORGAN]}
    assert pr.decide(facts, sender=ME, conv="c9", own=True, ctx=pr.build_context())["level"] == "local"


def test_two_records_of_one_message_keep_who_is_quoted(env):  # noqa: F811
    pr.note_engaged({COLLEAGUE: "2026-11-01T00:00:00Z"})
    pr.reset()
    rec = _extract(_mail(), _quoting(MINE, ME))
    assert rec["keep_facts"]["quoted"] == [ME] and rec["keep_level"] == "full"
    assert mp._keep_closest(rec, rec, rl.config())["keep_level"] == "full"
    other = _extract(_mail(), _quoting(OLD, MORGAN))
    for a, b in ((rec, other), (other, rec)):
        got = mp._keep_closest(a, b, rl.config())
        assert got["keep_facts"]["quoted"] == sorted([ME, MORGAN]) and got["keep_level"] == "summary"
