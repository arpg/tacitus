"""A privacy rule the owner stated holds on every install: with no local
model, and with the mail switch off. Such mail is refused to a hosted model
with one plain sentence, in chat, in a scheduled run and in the lists, and
an install with no stated rule reads mail as it did. Made-up people and
domains only; nothing reaches the network or the real private dir."""
import contextlib
import io
import json
from datetime import timezone
from types import SimpleNamespace

import pytest

from test_gmail_keep import gmail
from test_keep_levels import COLLEAGUE, ME, _rules, _write_cfg, env  # noqa: F401
from test_keep_whole_text import CHAT, WHOLE, _mail, lane  # noqa: F401
import test_keep_whole_text as W

import accounts
import context_export
import draft_owner
import email_writer
import home_items as I
import keep_gate
import ledger
import mail_mediator
import mail_privacy as mp
import mail_tagger as mt
import model_routing as mr
import owner_staged
import owner_trust
import plugin_mail
import preferences
import preprocess
import privacy_rules as pr
import remote_llm as rl
import sched_agent
import thread_keep as tk

CRON = "cron-morning-20261130"
PAT = {"text": "Keep mail from Pat private.", "match": f"person:{COLLEAGUE}", "level": "local"}
PAT_FACTS = {**PAT, "level": "facts"}
PAT_SUMMARY = {**PAT, "level": "summary"}
APPLY = {"text": "Keep applicant mail private.", "match": "topic", "level": "local"}
SAID = "This mail is private by a rule of yours: open it in your mail app."
FILES_SAID = "The files on this mail are private by a rule of yours: open them in your mail app."
LEE = "lee@third.example.org"


@pytest.fixture(params=["no model", "switch off"])
def alone(env, monkeypatch, request):  # noqa: F811
    """An install where the mail gate is off: with no local model at all, or
    with one whose mail switch is off."""
    if request.param == "no model":
        (env / rl.CONFIG_FILE).unlink()
    else:
        _write_cfg(env, mail="off")
    monkeypatch.setattr(mr, "set_up", lambda home=None: ["claude"])
    monkeypatch.setattr(ledger, "get_open_entries", lambda: [])
    mp._SEEN_CONVS.clear()
    mp._FILE_THREADS.clear()
    pr.reset()
    return env


@pytest.fixture
def bare(env, monkeypatch):  # noqa: F811
    (env / rl.CONFIG_FILE).unlink()
    pr.reset()
    return env


# ── a read, in chat and in a scheduled run ────────────────────────────

def test_a_message_of_a_kept_person_is_refused_with_one_sentence(alone, lane):  # noqa: F811
    _rules(PAT)
    lane.use(_mail())
    got = lane.read("get-message", "m1")
    assert got["body"] == SAID and got["id"] == "m1" and "from" not in got and "subject" not in got
    assert lane.read("get-message", "m1", run=CRON) == SAID
    [row] = lane.read("get-conversation", "c1")["messages"]
    assert row["text"] == SAID and "slides" not in json.dumps(row)
    assert lane.read("get-conversation", "c1", run=CRON) == SAID
    assert lane.asked == 0, "no model is asked for a summary"


@pytest.mark.parametrize("rule", [PAT_FACTS, PAT_SUMMARY])
def test_a_rule_that_leaves_the_facts_gives_the_headers_and_the_sentence(alone, lane, rule):  # noqa: F811
    _rules(rule)
    lane.use(_mail())
    for run in (CHAT, CRON):
        got = lane.read("get-message", "m1", run=run)
        assert got["body"] == SAID and got["subject"] == "Monday" and COLLEAGUE in json.dumps(got["from"])
        assert got["kept_level"] == pr.plain("facts") and "slides" not in json.dumps(got)
    assert lane.asked == 0


def test_a_colleagues_message_in_a_thread_with_a_kept_person_is_as_private(alone, lane):  # noqa: F811
    _rules(PAT)
    lane.use(_mail("m1"), _mail("m2", frm=LEE, body="Lunch at noon?"))
    assert lane.read("get-message", "m2")["body"] == SAID
    assert lane.read("get-message", "m2", run=CRON) == SAID


def test_only_what_he_stated_counts(alone, lane):  # noqa: F811
    """The keep list and the built-in rule for applicant mail need a local
    model that reads the mail; a stated rule for one person changes neither."""
    _rules(PAT)
    lane.use(_mail("m1", frm=LEE, body=WHOLE), _mail("m2", frm="someone@army.mil", conv="c2", body="Hello."))
    for mid in ("m1", "m2"):
        got = lane.read("get-message", mid)
        assert json.dumps(got) == json.dumps(json.loads(lane.printed)), "the read is as the verb printed it"
    # a rule he stated for applicant mail does count
    _rules(APPLY)
    assert lane.read("get-message", "m1")["body"] == SAID
    assert "Hello" in json.dumps(lane.read("get-message", "m2"))


@pytest.mark.parametrize("match", ["domain:partner.example.org", "name:Pat Doe"])
def test_a_domain_and_a_name_rule_hold_too(alone, lane, match):  # noqa: F811
    _rules({**PAT, "match": match})
    lane.use(_mail())
    assert lane.read("get-message", "m1")["body"] == SAID


def test_a_thread_that_cannot_be_read_is_refused(alone, lane, monkeypatch):  # noqa: F811
    _rules(PAT)
    lane.use(_mail("m1", frm=LEE, body="Lunch at noon?"))
    monkeypatch.setattr(mp, "file_decision", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no answer")))
    for run in (CHAT, CRON):
        assert "could not check this read" in lane.read("get-message", "m1", run=run)


def test_his_own_typed_turn_reads_as_his_setting_says(env, lane, monkeypatch):  # noqa: F811
    """`chat_reads` full is his own choice for a message he types himself."""
    _write_cfg(env, mail="off", chat_reads="full")
    _rules(PAT)
    lane.use(_mail())
    monkeypatch.setattr(mp, "reads_full", lambda turn: turn == "his")
    monkeypatch.setattr(mp, "run_turn", lambda run: "his" if run == CHAT else None)
    assert "slides for Monday" in json.dumps(lane.read("get-message", "m1"))
    assert lane.read("get-message", "m1", run=CRON) == SAID


@pytest.mark.parametrize("run", [CHAT, CRON])
def test_the_files_of_kept_mail_are_refused(alone, monkeypatch, run):
    _rules(PAT_FACTS)
    box = W.Mailbox(_mail("m1"), _mail("m2", frm=LEE, conv="c2", body="Lunch at noon?"),
                    _mail("m3", frm=ARMY, conv="c3", body="Hello."), _mail("m4", frm=LEE, conv="c4", body=WHOLE))
    monkeypatch.setattr(mp, "_default_graph", lambda: box)

    def pre(mid):
        return mp.release_precheck("graph_actions", "download-attachment", ["download-attachment", "--message-id", mid], run)
    assert pre("m1") == FILES_SAID and pre("m2") == pre("m3") == pre("m4") == ""
    assert not mp.message_files_reach_resident("m1", graph=box) and mp.message_files_reach_resident("m2", graph=box)


def test_the_files_of_kept_gmail_are_refused(alone, monkeypatch):
    _rules(PAT_FACTS)
    box = {"g1": gmail("g1", "t1", frm=COLLEAGUE), "g2": gmail("g2", "t2", frm=LEE)}
    monkeypatch.setattr(mp, "_gmail_message", lambda mid, account: box[mid])
    monkeypatch.setattr(mp, "_gmail_thread", lambda t, account, timeout=0: {
        "messages": [m for m in box.values() if m["thread_id"] == t]})
    monkeypatch.setattr(mp, "_gmail_default_account", lambda: ME)
    for run in (CHAT, CRON):
        said = [mp.release_precheck("gmail_client", "download-attachment",
                                    ["download-attachment", "--email", ME, "--message-id", mid], run) for mid in box]
        assert said == [FILES_SAID, ""]


def test_a_saved_message_among_the_files_is_not_handed_over(alone, tmp_path):
    """It carries people and text of its own, which no check of the message
    it came with has seen."""
    saved, plain = tmp_path / "a", tmp_path / "b"
    saved.write_bytes(f"From: Pat Doe <{COLLEAGUE}>\r\nTo: {ME}\r\nSubject: Monday\r\n\r\nSlides.".encode())
    plain.write_bytes(b"Lunch at noon?")
    argv = ["download-attachment", "--message-id", "m2"]

    def after(path, name):
        return mp.release_files("graph_actions", "download-attachment", argv, CHAT, json.dumps({"name": name}),
                                [(str(path), name)])
    _rules()
    assert after(saved, "note.eml") == ""
    _rules(PAT)
    assert after(saved, "note.eml") == mp.MAIL_FILE_REFUSAL and after(plain, "note.txt") == ""


def test_a_read_whose_check_fails_is_refused_while_a_rule_holds(alone):
    _rules(PAT)
    assert "refused" in mail_mediator._gate_error("graph_actions", "get-message", CRON, RuntimeError("x"))
    for verb, what in (("download-attachment", "file was"), ("get-message", "mail was")):
        got = mail_mediator._gate_error("graph_actions", verb, CHAT, RuntimeError("x"))
        assert got == mail_mediator.NOT_SHOWN.format(what=what)


def test_gmail_is_held_to_the_same_rules(alone, monkeypatch):
    _rules(PAT)
    threads = {"t2": [gmail("g3", "t2", frm=COLLEAGUE)]}
    monkeypatch.setattr(mp, "_gmail_thread", lambda t, account, timeout=0: {"messages": threads.get(t, [])})
    monkeypatch.setattr(mp, "_gmail_default_account", lambda: ME)

    def read(row, run):
        argv = ["get-message", "--email", ME, "--message-id", row["id"]]
        out, refusal = mp.release_filter("gmail_client", "get-message", argv, run, json.dumps(row))
        return json.loads(out) if out else refusal
    kept = gmail("g1", "t1", frm=COLLEAGUE)
    assert SAID in json.dumps(read(kept, CHAT)) and kept["body"][:20] not in json.dumps(read(kept, CHAT))
    assert read(kept, CRON) == SAID
    # a third person's message in a thread that holds one of hers
    assert SAID in json.dumps(read(gmail("g2", "t2", frm=LEE), CHAT))
    plain = gmail("g4", "t4", frm=LEE)
    assert read(plain, CHAT) == plain and read(plain, CRON) == plain


def test_a_scheduled_search_loses_the_kept_rows_and_chat_says_they_are_private(alone):
    _rules(PAT)
    rows = [{"id": "m1", "conversation_id": "c1", "from": {"name": "Pat Doe", "address": COLLEAGUE}, "subject": "Monday", "preview": "Slides"},
            {"id": "m2", "conversation_id": "c2", "from": {"name": "Lee Roe", "address": LEE}, "subject": "Lunch", "preview": "At noon?"}]
    out = {}
    for run in (CHAT, CRON):
        got, refusal = mp.release_filter("graph_actions", "search-mail", ["search-mail"], run, json.dumps(rows))
        assert refusal == ""
        out[run] = json.loads(got)
    assert out[CRON][0] == rows[1] and "Monday" not in json.dumps(out[CRON]) and "m1" not in json.dumps(out[CRON])
    assert out[CHAT][0]["preview"] == SAID and "subject" not in out[CHAT][0] and out[CHAT][1] == rows[1]


def test_a_teams_chat_with_a_kept_person_is_kept(alone):
    _rules(PAT)
    monday = {"chat_id": "t1", "messages": [{"from": "Pat Doe", "body": "Slides", "time": "2026-11-02T10:00:00Z"}],
              "members": [{"name": "Pat Doe", "email": COLLEAGUE}, {"name": "Me", "email": ME}]}
    [view] = mp.chats_view([monday])
    assert "Slides" not in json.dumps(view)
    _rules()
    [view] = mp.chats_view([monday])
    assert "Slides" in json.dumps(view)


# ── the lists, the briefing and the records ───────────────────────────

ROWS = [{"id": "row-pat", "from_email": COLLEAGUE, "conversation_id": "c1", "summary": "Send the slides"},
        {"id": "row-lee", "from_email": LEE, "conversation_id": "c2", "summary": "Lunch"}]


def test_the_lists_keep_a_neutral_line_for_kept_mail(alone):
    _rules(PAT)
    assert keep_gate.levels(ROWS) == {"row-pat": "local", "row-lee": "full"}
    line = keep_gate.kept_line("local", day="2026-11-02")
    assert "Pat" not in line and "Outlook" in line
    assert keep_gate.refusal(ROWS[:1]) == keep_gate.STATED_REFUSAL and keep_gate.refusal(ROWS[1:]) == ""


def test_what_a_rule_he_withdrew_left_behind_opens_with_it(bare, lane):  # noqa: F811
    """The record of a read says that a thread is applicant mail. It keeps
    the thread only as long as his rule does: the built-in one is not in force."""
    _rules(APPLY)
    lane.use(_mail("m1", frm=LEE, body=WHOLE))
    assert lane.read("get-message", "m1")["body"] == SAID
    row = {"id": "row", "from_email": LEE, "conversation_id": "c1", "source_message_id": "m1", "summary": "Reply"}
    assert keep_gate.levels([row]) == {"row": "local"}
    _rules(PAT)
    assert keep_gate.levels([row]) == {"row": "full"}


def test_the_rules_for_people_are_the_stated_ones_alone_whoever_asks(bare):
    _rules(PAT)
    cfg = rl.config()
    whole = {**mp.keep_context(cfg), "cfg": {**cfg, rl.KEEP_KEY: {"domains": ["army.mil"], "addresses": []}},
             "keep": {"domains": ["army.mil"], "addresses": []}}
    assert [keep_gate.rules_level({"from_email": a}, cfg, whole) for a in (COLLEAGUE, ARMY)] == ["local", "full"]


def test_a_row_of_mail_that_names_nobody_is_kept_while_the_rules_cannot_be_read(alone):
    _damage(alone)
    assert keep_gate.levels([{"id": "row", "conversation_id": "c9", "summary": "Reply"}]) != {"row": "full"}
    _damage(alone, rule=None)
    held = "facts" if mr.keeps_mail(rl.config()) else "full"     # a model that sorts goes by all the rules
    assert keep_gate.levels([{"id": "row", "conversation_id": "c9", "summary": "Reply"}]) == {"row": held}


def test_the_line_names_the_mail_app_there_is(alone, monkeypatch):
    monkeypatch.setattr(accounts, "configured", lambda kind: "gmail")
    f = I.Found(item={"kind": "task"}, keep="local", conv="c1", lid="row-pat")
    src = SimpleNamespace(now=0, zone=timezone.utc)
    line = keep_gate.kept_line("local", day="2026-11-02")
    assert "Open it in your mail app" in line and "Outlook" not in line
    assert I.OUTLOOK["id"] not in [c["id"] for c in I.choices(f, src)]
    monkeypatch.setattr(accounts, "configured", lambda kind: "graph")
    assert I.OUTLOOK["id"] in [c["id"] for c in I.choices(f, src)]


def test_the_rows_get_the_label_a_scheduled_run_goes_by(bare, monkeypatch, tmp_path):
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "ledger.db")
    monkeypatch.setattr(ledger, "_derive_conversation_id", lambda mid: "")
    for r in ROWS:
        ledger.add_entry(r["id"], "task", r["summary"], from_email=r["from_email"])
    _rules(PAT)
    mp.sync_levels()
    label = {r["id"]: ledger.get_entry(r["id"]).get(keep_gate.ROW_KEY) for r in ROWS}
    assert label == {"row-pat": "local", "row-lee": None}


def test_applicant_mail_of_the_digest_is_kept_by_a_stated_rule_alone(bare):
    def digest():
        got = preprocess.keep_admissions_digest({"digests": [{"from": LEE, "name": "Lee Roe", "messages": [
            {"message_id": "m1", "conversation_id": "c1", "subject": "Prospective PhD student",
             "text": "I am seeking PhD positions."}]}]})
        return got["digests"][0]["messages"][0]
    _rules()
    assert "seeking" in digest()["text"] and "kept_level" not in digest()
    _rules({**PAT, "match": f"person:{LEE}"})
    assert "seeking" not in json.dumps(digest())


def test_a_plugin_and_the_tagger_get_none_of_it(alone, monkeypatch):
    msg = {**_mail(), "bodyPreview": "The slides", "body_preview": "The slides"}
    _rules()
    assert plugin_mail._kept(msg, rl.config()) == "" and mt.kept_ids([msg]) == set()
    _rules(PAT)
    assert plugin_mail._kept(msg, rl.config()) and mt.kept_ids([msg]) == {"m1"}


def test_with_no_model_of_his_own_kept_mail_is_marked_and_never_sent(bare, monkeypatch, tmp_path):
    from test_mail_tagger import NOW, VOCAB, FakeGraph, Model, _msg
    monkeypatch.setattr(mt, "_hosted_tagger", lambda: True)
    monkeypatch.setattr(mt, "ask_remote", lambda p: pytest.fail("no local model is asked"))
    g, model, state = FakeGraph(), Model(), mt._empty_state()
    s = mt.tag_messages([_msg(0)], graph=g, state=state, dry_run=False, now=NOW, vocab=VOCAB, asker=model,
                        kept={"m0"}, log_path=tmp_path / "log.jsonl")
    assert g.patches == [("/me/messages/m0", ["auto-tagged"])] and s["kept_skipped"] == 1
    assert model.calls == [] and not state["waiting"]


@pytest.mark.parametrize("unsure", ["the rules", "the check"])
def test_mail_waits_while_the_rules_cannot_be_asked_and_is_sorted_after(bare, monkeypatch, tmp_path, unsure):
    """The marker is for good, so a pass that cannot ask the rules sets
    none: the next pass that can sorts the mail as on any day."""
    from test_mail_tagger import NOW, VOCAB, FakeGraph, Model, _msg
    monkeypatch.setattr(mt, "_hosted_tagger", lambda: True)
    _rules(PAT)
    store = (bare / pr.STORE_FILE).read_bytes()
    g, model, state = FakeGraph(), Model(), mt._empty_state()

    def tick():
        pr.reset()
        return mt.tag_messages([_msg(0)], graph=g, state=state, dry_run=False, now=NOW, vocab=VOCAB, asker=model,
                               wait=True, log_path=tmp_path / "log.jsonl")
    with monkeypatch.context() as m:
        if unsure == "the rules":
            owner_trust.write_owner_file(bare / pr.STORE_FILE, b"{", mode=0o600)
        else:
            m.setattr(mp, "load_index", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no store")))
        assert tick()["kept_skipped"] == 0
    assert g.patches == [] and model.calls == [] and "m0" in state["waiting"]
    owner_trust.write_owner_file(bare / pr.STORE_FILE, store, mode=0o600)
    tick()
    assert len(model.calls) == 1 and [mid for mid, _cats in g.patches] == ["/me/messages/m0"]
    assert not state["waiting"]


# ── what the assistant's own programs hand to a hosted model ──────────

ARMY = "someone@army.mil"      # the keep list of the test's settings names it
ASKS = "I am seeking PhD positions in your lab."


def _draft(to):
    return {"id": "d1", "conversationId": "c9", "isDraft": True, "subject": "Monday",
            "toRecipients": [{"emailAddress": {"address": to}}], "body": {"contentType": "text", "content": "Fine."}}


def test_mail_the_bot_reads_ahead_for_a_turn_is_checked(alone):
    _rules(PAT)

    def ahead(frm, body):
        row = {"id": "m1", "from": {"name": "X", "address": frm}, "subject": "Monday", "received": "2026-11-02T10:00:00Z", "text": body}
        return json.dumps(mp.read_view("get-conversation", {"conversation_id": "c1", "messages": [row]}))
    assert SAID in ahead(COLLEAGUE, "PURPLE") and "PURPLE" not in ahead(COLLEAGUE, "PURPLE")
    assert "GREEN" in ahead(ARMY, "GREEN") and ASKS in ahead(LEE, ASKS)
    assert "PURPLE" not in json.dumps(sched_agent._lane_view("get-conversation", {"conversation_id": "c1", "messages": [
        {"id": "m1", "from": {"name": "Pat", "address": COLLEAGUE}, "text": "PURPLE"}]}))


def test_messages_a_run_hands_on_are_checked(alone):
    _rules(PAT)
    kept, plain = mp.messages_view([_mail("m1"), _mail("m2", frm=LEE, conv="c2", body="Lunch at noon?")])
    assert plain is None and kept["text"] == SAID and "slides" not in json.dumps(kept)


def test_a_draft_to_a_kept_person_stays_with_the_owner(alone):
    _rules(PAT)
    assert not draft_owner.lane_sees_text(_draft(COLLEAGUE))
    assert draft_owner.lane_sees_text(_draft(ARMY)) and draft_owner.lane_sees_text(_draft(LEE))
    _rules()
    assert draft_owner.lane_sees_text(_draft(COLLEAGUE))


def test_the_writer_keeps_the_body_of_a_letter_to_a_kept_person(alone):
    _rules(PAT)

    def private(to):
        route = email_writer.Route(to=to, subject="Monday", owner_full=False)
        route.decide()
        return route.private()
    assert private(COLLEAGUE) and not private(ARMY) and not private(LEE)
    _rules()
    assert not email_writer._gate_on() and not private(COLLEAGUE)


def test_the_check_of_a_scheduling_turn_gets_no_text_to_a_kept_person(alone):
    _rules(PAT)

    def shown(to, conv):
        turn = {"writes": [{"tool": "create-draft", "result": "ok", "executed": True, "conversation_id": conv,
                            "args": {"to": to, "subject": "Monday", "body": "PURPLE"}}]}
        return "".join(sched_agent._backstop_writes({}, turn, []))
    assert "PURPLE" not in shown(COLLEAGUE, "c1") and "PURPLE" in shown(LEE, "c3")
    if not mr.keeps_mail(rl.config()):
        assert "PURPLE" in shown(ARMY, "c2")
    _rules()
    assert "PURPLE" in shown(COLLEAGUE, "c1")


def test_an_export_leaves_out_the_row_of_mail_it_could_not_read(alone):
    manifest = {"emails": [], "emails_unread": ["m1"],
                "ledger_entries": [{"id": "r1", "description": "PURPLE", "source_message_id": "m1"}]}
    _rules(PAT)
    assert "PURPLE" not in json.dumps(context_export.hosted_manifest(manifest, {}))
    _rules()
    assert "PURPLE" in json.dumps(context_export.hosted_manifest(manifest, {}))


@pytest.mark.parametrize("frm, text", [(ARMY, "Hello."), (LEE, ASKS)])
def test_a_person_rule_turns_on_no_built_in_rule_anywhere(bare, frm, text):
    """With no local model the keep list and the rule for applicant mail stay
    off, in each part that asks the rules on its own."""
    _rules(PAT)
    msg = {**_mail("m9", frm=frm, conv="c9", body=text), "bodyPreview": text, "body_preview": text}
    item = {"id": "r9", "message_id": "m9", "conversation_id": "c9", "from_email": frm, "summary": text}
    assert keep_gate.levels([item]) == {"r9": "full"}
    assert plugin_mail._kept(msg, rl.config()) == "" and mt.kept_ids([msg]) == set()
    got = preprocess.keep_admissions_digest({"digests": [{"from": frm, "name": "X", "messages": [
        {"message_id": "m9", "conversation_id": "c9", "subject": "Hello", "text": text}]}]})
    assert got["digests"][0]["messages"][0] == {"message_id": "m9", "conversation_id": "c9", "subject": "Hello",
                                                "text": text}


# ── opening one thread, and what he is told ───────────────────────────

@pytest.mark.parametrize("model", ["claude", "codex"])
def test_the_button_opens_a_thread_that_a_topic_rule_keeps(alone, lane, monkeypatch, model):  # noqa: F811
    monkeypatch.setattr(mr, "set_up", lambda home=None: [model])
    name = {"claude": "Claude", "codex": "Codex"}[model]
    _rules(APPLY)
    lane.use(_mail("m1", frm=LEE))
    row = {"id": "r1", "from_email": COLLEAGUE, "conversation_id": "c1", "source_message_id": "m1"}
    assert lane.read("get-message", "m1")["body"] == SAID
    got = tk.state("c1", row)
    assert got["can"] is True and got["open"] is False and got["names"] == name
    assert tk.show("c1", True, row) == {"ok": True, "said": f"Done. {name} can read this thread now."}
    assert "slides for Monday" in json.dumps(lane.read("get-message", "m1"))
    assert tk.state("c1", row)["open"] is True
    said = tk.show("c1", False, row)["said"]
    assert said.startswith("Done.") and "summary" not in said and "model" not in said
    assert lane.read("get-message", "m1")["body"] == SAID


def test_a_person_rule_says_why_there_is_no_button_and_how_it_ends(alone, monkeypatch):
    _rules(PAT)
    monkeypatch.setattr(mp, "_default_graph", lambda: pytest.fail("no mail is read for it"))
    got = tk.state("c1", ROWS[0])
    assert got["can"] is False and "privacy rules keeps" in got["why"] and "To end that rule, tell" in got["why"]
    assert tk.state("c2", ROWS[1]) == {}


def _saved(rule):
    data = _rules(rule)
    [added] = [r for r in data["rules"] if r["text"] == rule["text"]]
    return owner_staged._applied_line({"tool": "preferences", "argv": ["add"], "output": json.dumps({"added": added}),
                                       "stdout": json.dumps({"added": added})})


def test_the_answer_to_a_stated_rule_is_true_there(bare, monkeypatch):
    monkeypatch.setattr(owner_staged, "_output", lambda rec: json.loads(rec["output"]))
    said = _saved(PAT)
    assert said.startswith(":lock: Saved your privacy rule: Keep mail from Pat private.")
    assert said.endswith("I do not read the text of that mail from now on. Open it in your mail app.")
    # a rule that opens mail promises nothing, and with a local model the gate has its own record
    assert "from now on" not in _saved({**PAT, "level": "full"})
    # his own choice that a chat he types reads all mail stands, and the answer says so
    _write_cfg(bare, mail="off", chat_reads="full")
    assert _saved(PAT).endswith("My scheduled runs do not read that mail from now on. "
                                "I still read it when you ask me in chat.")
    _write_cfg(bare)
    assert "from now on" not in _saved(PAT)


# ── with no stated rule nothing changes ───────────────────────────────

def test_an_install_with_no_stated_rule_reads_as_it_did(alone, lane, monkeypatch):  # noqa: F811
    _rules()
    assert not pr.stated_holds()
    for name in ("load_index", "keep_context", "_stated_levels", "_gmail_thread", "file_decision"):
        monkeypatch.setattr(mp, name, lambda *a, _n=name, **k: pytest.fail(f"{_n} ran for a read with no rule"))
    raw = json.dumps({"id": "m1", "conversation_id": "c1", "from": f"Pat <{COLLEAGUE}>", "body": "Slides."}) + "\n"
    for run in (CHAT, CRON):
        for tool in ("graph_actions", "gmail_client"):
            argv = ["get-message", "--message-id", "m1"]
            assert mp.release_precheck(tool, "get-message", argv, run) == ""
            assert mp.release_filter(tool, "get-message", argv, run, raw) == (raw, "")
            assert mp.release_precheck(tool, "download-attachment", ["download-attachment", "--message-id", "m1"], run) == ""
        assert mail_mediator._gate_error("graph_actions", "get-message", run, RuntimeError("x")) == ""
    assert tk.state("c1", ROWS[0]) == {}


def test_a_new_install_makes_no_store_for_the_answer(bare):
    assert not pr.stated_holds() and not (bare / pr.STORE_FILE).exists()


def test_the_answer_is_held_and_follows_a_new_rule_at_once(bare, monkeypatch):
    _rules()
    reads, real = [], pr.read_store
    monkeypatch.setattr(pr, "read_store", lambda *a, **k: reads.append(1) or real(*a, **k))
    pr.reset()
    assert not any(pr.stated_holds() for _ in range(50)) and len(reads) == 1
    import preferences as prefs
    data = json.loads((bare / pr.STORE_FILE).read_text())
    prefs.add_rule(data, kind="instruction", scopes=["privacy"], text=PAT["text"], quote="x", source="chat",
                   match=PAT["match"], level="local", date_str="2026-11-01")
    owner_trust.write_owner_file(bare / pr.STORE_FILE, json.dumps(data).encode(), mode=0o600)  # another process
    assert pr.stated_holds()


def test_a_rule_he_withdrew_holds_no_more(alone, lane):  # noqa: F811
    _rules(PAT)
    assert pr.stated_holds()
    pr.change(lambda d: [r.update(status="retired") for r in d["rules"] if r["text"] == PAT["text"]])
    pr.reset()
    assert not pr.stated_holds()
    lane.use(_mail())
    assert "slides for Monday" in json.dumps(lane.read("get-message", "m1"))


@pytest.mark.parametrize("match", ["person:" + COLLEAGUE, "name:Pat Doe", "domain:partner.example.org", "topic",
                                   "attachments"])
def test_each_kind_of_rule_he_can_state_counts(bare, match):
    _rules({**PAT, "match": match})
    assert pr.stated_holds()


def test_rules_that_cannot_be_read_hold_mail_and_say_so(alone, lane):  # noqa: F811
    """With no copy of them that can be read, nobody can say that he stated none."""
    owner_trust.write_owner_file(alone / pr.STORE_FILE, b"{", mode=0o600)
    pr.reset()
    lane.use(_mail())
    got = lane.read("get-message", "m1")
    assert got["body"] == "This mail is private while your privacy rules cannot be read: open it in your mail app."
    assert "your privacy rules cannot be read" in pr.repairs()[0]
    assert 'type "repair my privacy rules" in chat' in pr.repairs()[0]


def _damage(home, *, rule=PAT):
    """His rules (none for None), read once, then a store that cannot be read."""
    (home / pr.STORE_FILE).unlink(missing_ok=True)
    _rules(*([rule] if rule else []))
    assert pr.stated_holds() == bool(rule)
    owner_trust.write_owner_file(home / pr.STORE_FILE, b"{", mode=0o600)
    pr.reset()


def test_a_damaged_store_shuts_nobody_out_who_never_stated_a_rule(alone, lane):  # noqa: F811
    lane.use(_mail())
    _damage(alone, rule=None)
    assert not pr.stated_holds()
    assert "slides for Monday" in json.dumps(lane.read("get-message", "m1"))
    assert "slides for Monday" in json.dumps(lane.read("get-message", "m1", run=CRON))
    _damage(alone)
    assert lane.read("get-message", "m1")["body"].startswith("This mail is private while")


def test_an_entry_of_his_that_cannot_be_read_counts(alone):
    data = _rules()
    data["rules"].append({"id": "p-9", "scopes": ["privacy"], "text": "Keep Pat close.", "status": "active",
                          "privacy": {"match": "person", "value": ""}})
    owner_trust.write_owner_file(alone / pr.STORE_FILE, json.dumps(data).encode(), mode=0o600)
    pr.reset()
    assert pr.unreadable() and pr.stated_holds()


def test_a_rule_still_in_the_old_store_counts(bare):
    old = {"rules": [{"id": "p-9", "kind": "instruction", "scopes": ["privacy"], "text": PAT["text"],
                      "date": "2026-11-02", "status": "active",
                      "privacy": {"match": "person", "value": COLLEAGUE, "level": "local"}}]}
    pr.prefs_path().parent.mkdir(parents=True, exist_ok=True)
    pr.prefs_path().write_text(json.dumps(old))
    pr.reset()
    assert not (bare / pr.STORE_FILE).exists() and pr.stated_holds()


@pytest.mark.parametrize("damage", ["file", "entry"])
def test_he_puts_his_rules_back_from_chat(alone, lane, monkeypatch, damage):  # noqa: F811
    lane.use(_mail())
    if damage == "file":
        _damage(alone)
    else:
        data = _rules(PAT, {**PAT, "text": "Keep Lee private.", "match": f"person:{LEE}"})
        assert pr.stated_holds()
        for r in data["rules"]:
            if r["text"] == PAT["text"]:
                r["privacy"] = {"match": "person"}
        owner_trust.write_owner_file(alone / pr.STORE_FILE, json.dumps(data).encode(), mode=0o600)
        pr.reset()
        assert pr.unreadable()
    broken = (alone / pr.STORE_FILE).read_bytes()
    monkeypatch.setattr(pr, "relabel", lambda *a, **k: None)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert preferences.main(["repair", "--quote", pr.REPAIR_WORDS]) in (0, None)
    pr.reset()
    assert pr.repairs() == [] and lane.read("get-message", "m1")["body"] == SAID
    assert (alone / pr.DAMAGED_FILE).read_bytes() == broken
    said = owner_staged._applied_line({"tool": "preferences", "argv": ["repair"], "output": out.getvalue(),
                                       "stdout": out.getvalue()})
    assert "can be read again" in said and PAT["text"] in said and ("Keep Lee" in said) == (damage == "entry")
    # rules that can all be read stay as they are
    before = (alone / pr.STORE_FILE).read_bytes()
    pr.repair()
    assert (alone / pr.STORE_FILE).read_bytes() == before


def test_only_his_own_words_put_the_rules_back(alone, monkeypatch, capsys):
    """A program of the assistant's account stages it, and the owner's
    process takes it only when his message says it."""
    _damage(alone)
    assert ("preferences", "repair") in [(t, v) for t, vs in owner_staged.VERBS.items() for v in vs]
    assert owner_staged._subject_words("preferences", ["repair", "--quote", "x"]) == ["privacy"]
    monkeypatch.setattr(pr, "owner", lambda: False)
    assert preferences.main(["repair"]) == 2 and "own words" in capsys.readouterr().out
    with pytest.raises(PermissionError):
        pr.repair()
