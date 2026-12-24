"""The files of an Outlook message are decided from the message and its
thread as they are in the mailbox (mail_privacy.file_decision), for every
verb that hands over a file and in every lane, and an error while deciding
refuses. Made-up people, domains and mail; the mailbox is
file_check_mail's, and nothing reaches the network or the real private
dir."""
import base64
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preprocessor"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import file_check_mail  # noqa: E402
import graph_actions as ga  # noqa: E402
import graph_client  # noqa: E402
import mail_gate as mg  # noqa: E402
import mail_mediator  # noqa: E402
import mail_privacy as mp  # noqa: E402
import owner_trust  # noqa: E402
import privacy_rules as pr  # noqa: E402
import remote_llm as rl  # noqa: E402

NOW = datetime(2026, 11, 3, 18, 0, tzinfo=timezone.utc)
ME = "owner@example.edu"
KEPT = "lee.rowan@kept.example.org"
PLAIN = "kim@partner.example.org"
CHAT, CRON, GHOST = "1a2b-c3d4", "cron-morning-1", "cron-ghost-codex-y1"
LANES = (CHAT, CRON, GHOST)
READS = (("graph_actions", "download-attachment"), ("graph_actions", "scan-attachments"),
         ("mail_actions", "describe-attachment"))
CANNOT = "The mail gate could not check this read"


@pytest.fixture
def env(tmp_path, monkeypatch):
    d = tmp_path / "private"
    d.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(d))
    monkeypatch.setattr(rl, "_owner", lambda: True)
    monkeypatch.setattr(rl, "_breaker", lambda *a: None)
    monkeypatch.setattr(mp, "_user_addresses", lambda: {ME})
    monkeypatch.setattr(mg, "_list_senders", lambda: set())
    config(d)
    return d


def config(d, mail="enforce"):
    owner_trust.write_owner_file(d / rl.CONFIG_FILE, json.dumps({
        "endpoint": "https://llm.example.edu/v1", "model": "m-1", "mail": mail, "scheduling": "off",
        "shadow_until": "2099-01-01",
        "keep_from_frontier": {"domains": ["kept.example.org"], "addresses": [], "admissions": True},
    }).encode(), mode=0o600)
    mp._INDEX_CACHE.update(mtime=None, index=None)
    pr.reset()


def person(address, name="Made Up"):
    return {"emailAddress": {"name": name, "address": address}}


def msg(mid="m1", conv="c1", frm=PLAIN, *, to=(ME,), cc=(), bcc=(), text="The slides are attached.",
        html="", hours=2, **more):
    at = (NOW - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"id": mid, "conversationId": conv, "subject": "Slides", "receivedDateTime": at, "isDraft": False,
            "from": person(frm) if frm else None, "sender": person(frm) if frm else None,
            "toRecipients": [person(a) for a in to], "ccRecipients": [person(a) for a in cc],
            "bccRecipients": [person(a) for a in bcc],
            "body": {"contentType": "html" if html else "text", "content": html or text}, **more}


def record(mid, conv, frm, **more):
    rl.append(mp.EXTRACTIONS, {"key": f"{conv}|{mid}", "id": mid, "conversation_id": conv, "from": frm,
                               "received": "2026-11-03T16:00:00Z", "subject": "Slides", "status": "ok",
                               "result": {"summary": "s"}, **more})
    mp._INDEX_CACHE.update(mtime=None, index=None)


def read(mid="m1", run=CHAT, tool="graph_actions", verb="download-attachment"):
    argv = [verb, *(["--provider", "outlook", "--all-images"] if tool == "mail_actions" else []),
            "--message-id", mid]
    return mp.release_precheck(tool, verb, argv, run)


def mailbox(monkeypatch, *messages, **kw):
    return file_check_mail.install(monkeypatch, mp, messages, **kw)


# ── who is on the message, and on its thread ──────────────────────────

@pytest.mark.parametrize("run", LANES)
@pytest.mark.parametrize("tool,verb", READS)
def test_the_message_itself_decides_its_files(env, monkeypatch, tool, verb, run):
    mailbox(monkeypatch, msg("m1", "c1", KEPT), msg("m2", "c2", PLAIN))
    assert read("m1", run, tool, verb) == mp.FILES_REFUSAL
    assert read("m2", run, tool, verb) == ""


KEPT_LINES = (f"FYI\n\n-----Original Message-----\nFrom: Lee Rowan <{KEPT}>\nSent: Monday\n\nSee the file.")
KEPT_HTML = ("<html><body><p>FYI</p><div><b>From:</b> Lee Rowan &lt;<a href=\"mailto:" + KEPT + "\">" + KEPT +
             "</a>&gt;<br>\n<b>Sent:</b> Monday</div><p>See the file.</p></body></html>")
APPLY = "I am a prospective PhD student and I am seeking PhD positions in your lab. My CV is attached."


@pytest.mark.parametrize("case", [
    msg(to=(ME, KEPT)), msg(cc=(KEPT,)), msg(frm=ME, bcc=(KEPT,)), msg(sender=person(KEPT)),
    msg(text=KEPT_LINES), msg(html=KEPT_HTML), msg(text=APPLY),
], ids=["to", "cc", "hidden", "sent-for", "quoted-text", "quoted-html", "applicant"])
def test_every_person_and_the_text_of_the_message_count(env, monkeypatch, case):
    mailbox(monkeypatch, case)
    assert [read(run=run) for run in LANES] == [mp.FILES_REFUSAL] * 3


@pytest.mark.parametrize("other", [
    msg("m0", "c1", KEPT, hours=30), msg("m0", "c1", ME, to=(KEPT,), hours=30),
    msg("m0", "c1", ME, to=(KEPT,), isDraft=True, receivedDateTime=None),
], ids=["earlier", "owner-wrote", "draft"])
def test_one_kept_message_keeps_the_files_of_its_thread(env, monkeypatch, other):
    mailbox(monkeypatch, msg("m1", "c1", PLAIN), other, msg("m2", "c2", PLAIN))
    assert [read(run=run) for run in LANES] == [mp.FILES_REFUSAL] * 3
    assert read("m2") == ""


def test_a_draft_has_the_files_of_its_thread(env, monkeypatch):
    draft = msg("d1", "c1", "", to=(PLAIN,), isDraft=True, text="")
    mailbox(monkeypatch, draft, msg("m1", "c1", KEPT))
    assert read("d1") == mp.FILES_REFUSAL
    mailbox(monkeypatch, draft, msg("m1", "c1", PLAIN))
    assert read("d1") == ""


def test_the_message_is_looked_up_by_the_id_it_has_now(env, monkeypatch):
    """The mailbox and the records of the thread decide together."""
    record("before", "c1", KEPT)
    mailbox(monkeypatch, msg("after", "c1", KEPT))
    assert [read("after", run) for run in LANES] == [mp.FILES_REFUSAL] * 3
    # a record that keeps the files counts for a thread whose mail reads plain
    record("r3", "c3", KEPT)
    mailbox(monkeypatch, msg("m3", "c3", PLAIN))
    assert read("m3") == mp.FILES_REFUSAL
    # and the id of an earlier read may name another thread by now
    box = mailbox(monkeypatch, msg("m4", "c4", KEPT))
    mp._note_convs([("m4", "c-before")])
    assert read("m4") == mp.FILES_REFUSAL and len(box.calls) == 3


def test_the_message_decides_beside_a_record_that_was_not_read(env, monkeypatch):
    record("m1", "c1", PLAIN, status="unread", result=None)
    mailbox(monkeypatch, msg("m1", "c1", PLAIN, cc=(KEPT,)))
    assert read("m1") == mp.FILES_REFUSAL
    mailbox(monkeypatch, msg("m1", "c1", PLAIN))
    assert read("m1") == ""


# ── an error while deciding ───────────────────────────────────────────

@pytest.mark.parametrize("run", LANES)
@pytest.mark.parametrize("tool,verb", READS)
def test_a_check_that_cannot_be_done_refuses(env, monkeypatch, tool, verb, run):
    mailbox(monkeypatch, msg(), fail=OSError("made-up outage"))
    assert read("m1", run, tool, verb).startswith(CANNOT)
    mailbox(monkeypatch, msg())
    assert read("gone", run, tool, verb).startswith(CANNOT)
    mailbox(monkeypatch, msg(), cut=True)                         # a thread not read whole
    assert read("m1", run, tool, verb).startswith(CANNOT)
    mailbox(monkeypatch, msg(frm=""))                             # nobody to decide it by
    assert read("m1", run, tool, verb).startswith(CANNOT)
    mailbox(monkeypatch, msg())
    monkeypatch.setattr(mp, "load_index", lambda: (_ for _ in ()).throw(ValueError("made up")))
    assert read("m1", run, tool, verb).startswith(CANNOT)


def test_a_failed_check_is_not_remembered_as_an_answer(env, monkeypatch):
    box = mailbox(monkeypatch, msg(), fail=OSError("made-up outage"))
    assert read().startswith(CANNOT)
    box.fail = None
    assert read() == ""


def test_the_mediator_refuses_a_file_read_when_the_gate_fails(env):
    boom = RuntimeError("the rules did not load")
    outlook, gmail = ["--provider", "outlook"], ["--provider", "gmail"]
    for tool, verb, argv in ((*READS[0], []), (*READS[1], []), (*READS[2], outlook), (*READS[2], gmail),
                             ("gmail_client", "download-attachment", [])):
        for run in LANES:
            assert mail_mediator._gate_error(tool, verb, run, boom, [verb, *argv]).startswith(
                "The mail gate failed"), (tool, verb, run)
    assert {(t, v) for t, v in mail_mediator.FILE_READS if t == "graph_actions"} == \
        {("graph_actions", v) for v in mp.FILE_VERBS if v != "describe-attachment"}
    # a chat turn's other reads go on as before
    assert mail_mediator._gate_error("graph_actions", "get-message", CHAT, boom, ["get-message"]) == ""
    config(env, mail="off")
    assert mail_mediator._gate_error(*READS[0], CHAT, boom, []) == ""


# ── what stays as it was, and what a check costs ──────────────────────

def test_the_owners_typed_turn_in_full_reads_files_with_no_check(env, monkeypatch):
    box = mailbox(monkeypatch, msg("m1", "c1", KEPT), fail=OSError("made-up outage"))
    monkeypatch.setattr(mp, "run_turn", lambda run: {"turn": run} if run == CHAT else None)
    monkeypatch.setattr(mp, "reads_full", lambda turn: bool(turn))
    assert [read(tool=t, verb=v) for t, v in READS] == ["", "", ""] and box.calls == []
    assert read(run=CRON).startswith(CANNOT)


def test_with_the_gate_off_nothing_is_asked(env, monkeypatch):
    config(env, mail="off")
    box = mailbox(monkeypatch, msg("m1", "c1", KEPT))
    assert read() == "" and box.calls == []


def test_a_known_thread_takes_one_request_and_its_next_files_none(env, monkeypatch):
    m1 = "AAMkMADEUP" + "x" * 40                # as long as a Graph id
    box = mailbox(monkeypatch, msg(m1, "c1"), msg("m2", "c1", hours=1))
    out = json.dumps({"id": m1, "conversation_id": "c1"})
    mp.note_release("graph_actions", "get-message", ["get-message", "--message-id", m1], CHAT, out)
    assert read(m1) == "" and box.calls == [("thread", "c1", "interactive")]
    for tool, verb in READS:                    # the same message again, and the thread's other one
        assert read(m1, CHAT, tool, verb) == read("m2", CRON, tool, verb) == ""
    assert len(box.calls) == 1
    # held for a moment only
    monkeypatch.setattr(mp, "FILE_HELD_S", -1.0)
    assert read(m1, CRON) == "" and box.calls[1:] == [("thread", "c1", "background")]


def test_an_unknown_thread_takes_one_request_more(env, monkeypatch):
    box = mailbox(monkeypatch, msg("m1", "c1"))
    assert read("m1") == "" and [c[0] for c in box.calls] == ["message", "thread"]
    # a message whose own record keeps it is refused with none
    record("m2", "c2", KEPT)
    box.calls.clear()
    assert read("m2") == mp.FILES_REFUSAL and box.calls == []


def test_a_new_message_in_a_held_thread_is_read_before_its_files(env, monkeypatch):
    box = mailbox(monkeypatch, msg("m1", "c1"))
    assert read("m1") == ""
    box.messages.append(msg("m2", "c1", KEPT, hours=1))
    assert read("m2") == mp.FILES_REFUSAL and read("m1") == mp.FILES_REFUSAL


def test_a_cron_lane_gets_no_list_of_the_files_kept_on_the_machine(env, monkeypatch):
    mailbox(monkeypatch, msg("m1", "c1", KEPT), msg("m2", "c2", PLAIN))
    assert read("m1", CRON, verb="get-attachments") == mp.KEPT_REFUSAL
    assert read("m2", CRON, verb="get-attachments") == "" == read("m1", CHAT, verb="get-attachments")


def test_the_owners_own_processes_ask_the_same_question(env, monkeypatch):
    mailbox(monkeypatch, msg("m1", "c1", KEPT), msg("m2", "c2", PLAIN))
    assert mp.message_files_reach_resident("m1") is False
    assert mp.message_files_reach_resident("m2", conv="c2") is True
    assert mp.message_files_reach_resident("gone") is False


# ── the two Graph reads, and the download by a file's id ──────────────

def test_the_thread_read_takes_every_address_and_drafts_and_says_when_it_is_cut(monkeypatch):
    asked, pages = [], []

    def graph_get(endpoint, params=None, *, lane=None, deadline=None):
        asked.append((endpoint, params, lane, deadline))
        return pages.pop(0)
    monkeypatch.setattr(graph_client, "graph_get", graph_get)
    pages[:] = [{"value": [{"id": "a"}]}]
    assert graph_client.conversation_to_check("c'1", lane="background", deadline=9.0) == ([{"id": "a"}], False)
    endpoint, params, lane, deadline = asked[0]
    assert (endpoint, lane, deadline) == ("/me/messages", "background", 9.0)
    assert params["$filter"] == "conversationId eq 'c''1'"       # no clause leaves drafts out
    for field in ("from", "sender", "toRecipients", "ccRecipients", "bccRecipients", "body", "isDraft"):
        assert field in params["$select"].split(",")
    # a long thread takes one request more, and one longer than that is cut
    pages[:] = [{"value": [{"id": "a"}], "@odata.nextLink": "x"}, {"value": [{"id": "a"}, {"id": "b"}]}]
    assert graph_client.conversation_to_check("c1") == ([{"id": "a"}, {"id": "b"}], False)
    pages[:] = [{"value": [], "@odata.nextLink": "x"}, {"value": [], "@odata.nextLink": "x"}]
    assert graph_client.conversation_to_check("c1")[1] is True
    assert len(asked) == 5
    with pytest.raises(ValueError):
        graph_client.message_to_check("a/../b")


class _Status(Exception):
    def __init__(self, code):
        super().__init__(str(code))
        self.response = type("R", (), {"status_code": code})()


def test_a_download_by_file_id_takes_one_request(tmp_path, monkeypatch, capsys):
    att = {"id": "AAMkFILE1=", "name": "slides.pdf", "contentBytes": base64.b64encode(b"made up").decode(),
           "@odata.type": "#microsoft.graph.fileAttachment"}
    listed, asked = [], []
    monkeypatch.setattr(ga.graph, "get_attachments", lambda mid: listed.append(mid) or [dict(att)])
    monkeypatch.setattr(ga.graph, "graph_get", lambda e, *a, **k: asked.append(e) or dict(att))
    out = tmp_path / "f.pdf"
    args = type("A", (), {"message_id": "m1", "attachment_id": att["id"], "name": None, "output": str(out)})()
    ga.cmd_download_attachment(args)
    assert out.read_bytes() == b"made up" and json.loads(capsys.readouterr().out)["name"] == "slides.pdf"
    assert listed == [] and len(asked) == 1

    def fails(code):
        def get(*a, **k):
            raise _Status(code)
        return get
    # an id Graph does not know goes to the listing, any other error stands
    monkeypatch.setattr(ga.graph, "graph_get", fails(404))
    assert ga._attachment_by_id("m1", att["id"]) is None
    assert ga._attachment_by_id("m1", "a/../b") is None
    monkeypatch.setattr(ga.graph, "graph_get", fails(503))
    with pytest.raises(_Status):
        ga._attachment_by_id("m1", att["id"])
