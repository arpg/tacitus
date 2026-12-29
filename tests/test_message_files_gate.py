"""The files of an Outlook message are decided from the message and its
thread as they are in the mailbox (mail_privacy.file_decision), for every
verb that hands over a file and in every lane, and an error while deciding
refuses. Made-up people, domains and mail; the mailbox is
file_check_mail's, and nothing reaches the network or the real private
dir."""
import base64
import contextlib
import gzip
import io
import json
import random
import re
import struct
import sys
import time
import zipfile
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preprocessor"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import admissions_filter as af  # noqa: E402
import file_check_mail  # noqa: E402
import graph_actions as ga  # noqa: E402
import graph_client  # noqa: E402
import item_context  # noqa: E402
import mail_gate as mg  # noqa: E402
import mail_mediator  # noqa: E402
import mail_privacy as mp  # noqa: E402
import owner_trust  # noqa: E402
import preferences as prefs  # noqa: E402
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


def in_full(address):
    """The owner's rule: this person's mail is read in full. The files of
    applicant mail stay on the machine at every level."""
    levels({address: "full"})


def levels(people):
    """The owner's rules, one for each person: {address: keep level}."""
    data = {"version": 1, "rules": [], "calibration": []}
    pr.seed(data)
    for address, level in people.items():
        prefs.add_rule(data, kind="instruction", scopes=["privacy"], text=f"A made-up rule: {level}.", quote="x",
                       source="chat", match=f"person:{address}", level=level, date_str="2026-11-01")
    pr.change(lambda d: d.update(rules=data["rules"]))
    pr.reset()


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


def test_a_record_of_the_thread_keeps_its_files_where_the_mail_reads_plain(env, monkeypatch):
    """At level full the files can stay all the same: here they do by a
    record of the thread, under an id no message has now and with another
    received time."""
    in_full(PLAIN)
    mailbox(monkeypatch, msg("m1", "c1", PLAIN, text="Thanks.", hours=1))
    assert read() == ""
    record("before", "c1", PLAIN, keep_facts={"topic": "admissions", "participants": [PLAIN]})
    mailbox(monkeypatch, msg("m1", "c1", PLAIN, text="Thanks.", hours=1))
    assert mp.conversation_level("c1", mp.load_index(), mp.keep_context(rl.config())) == "full"
    assert [read(run=run) for run in LANES] == [mp.FILES_REFUSAL] * 3


def test_a_thread_message_read_in_full_can_keep_the_files(env, monkeypatch):
    in_full(PLAIN)
    box = mailbox(monkeypatch, msg("m1", "c1", "sam@partner.example.org"), msg("m0", "c1", PLAIN, text=APPLY))
    dec = mp.file_decision("m1", index=mp.load_index(), cfg=rl.config(), ctx=mp.keep_context(rl.config()), graph=box)
    assert dec["level"] == "full" and dec["files_kept"] is True
    assert read() == mp.FILES_REFUSAL


def test_a_record_with_no_keep_facts_leaves_the_files_to_the_row(env):
    in_full(PLAIN)
    record("m1", "c1", PLAIN, status="unread", result=None)
    index, cfg = mp.load_index(), rl.config()
    assert mp.decision_of(index["by_id"]["m1"], index=index, ctx=mp.keep_context(cfg))["files_kept"] is False
    row = {"id": "m1", "conversation_id": "c1", "subject": "Slides", "from": {"address": PLAIN, "name": "Made Up"},
           "to": [ME], "text": APPLY}
    dec = mp.row_decision(row, index, cfg)[1]
    assert dec["level"] == "full" and dec["files_kept"] is True
    assert mp.row_decision({**row, "text": "Thanks."}, index, cfg)[1]["files_kept"] is False


def test_messages_of_one_second_are_each_decided_from_themselves(env, monkeypatch):
    in_full(PLAIN)
    plain = {"keep_facts": {"participants": [PLAIN]}, "key": mp.message_key(msg("m1", "c1"))}
    m1, m2 = msg("m1", "c1"), msg("m2", "c1", text=APPLY)
    assert mp.message_key(m1) == mp.message_key(m2) == plain["key"]
    record("m1", "c1", PLAIN, **plain)                 # the other message's record alone
    mailbox(monkeypatch, m1, m2)
    assert read("m2") == mp.FILES_REFUSAL
    record("m2", "c1", PLAIN, **{**plain, "keep_facts": {"topic": "admissions", "participants": [PLAIN]}})
    record("m1", "c1", PLAIN, **plain)                 # and one that stands in the place of its own
    mailbox(monkeypatch, m1, m2)
    assert mp.load_index()["by_id"]["m2"]["id"] == "m1"
    assert read("m2") == mp.FILES_REFUSAL


# ── the people a text quotes ──────────────────────────────────────────

def _to_line(n, last=""):
    people = [f"guest{i}@partner{i % 7}.example.org" for i in range(n)] + ([last] if last else [])
    return "FYI\n\nFrom: Sam <sam@partner.example.org>\nTo: " + "; ".join(people) + "\n\nSee the file."


def test_a_person_far_down_a_quoted_list_counts(env, monkeypatch):
    mailbox(monkeypatch, msg(text=_to_line(120)))
    assert read() == ""
    mailbox(monkeypatch, msg(text=_to_line(120, KEPT)))
    assert read() == mp.FILES_REFUSAL


def test_more_people_than_the_check_decides_keep_the_files(env, monkeypatch):
    assert mp.QUOTED_PEOPLE_CAP == 400
    mailbox(monkeypatch, msg(text=_to_line(399)))                  # and the From line's one
    assert read() == ""
    mailbox(monkeypatch, msg(text=_to_line(400)))
    assert read() == mp.FILES_REFUSAL
    # the messages of a thread count together
    mailbox(monkeypatch, msg("m1", text=_to_line(250)), msg("m2", text=_to_line(200).replace("guest", "visitor")))
    assert read() == mp.FILES_REFUSAL


@pytest.mark.parametrize("html", [
    "<p>FYI</p><div><b>From:</b>\r\n Lee Rowan\r\n &lt;" + KEPT + "&gt;<br><b>Sent:</b> Monday</div>",
    "<p>FYI, here is what I said to them about the slides last week.</p><pre>\nHello\nFrom: Lee Rowan &lt;" + KEPT + "&gt;\nSent: Monday\n</pre>",
], ids=["wrapped-in-the-source", "laid-out-by-lines"])
def test_a_quoted_header_is_found_however_the_html_breaks_its_lines(env, monkeypatch, html):
    mailbox(monkeypatch, msg(html=html))
    assert read() == mp.FILES_REFUSAL


# ── the time a check takes ────────────────────────────────────────────

def _shapes(n):
    yield from ({
        "spaces": " " * n + "y", "nbsp": "\xa0" * n + "y", "lines": "\n" * n + "y", "crlf": "\r\n" * (n // 2) + "y",
        "open": "<" * n, "script": "<script " * (n // 8), "tag": "<br" + " " * n, "quote": ">" * n,
        "from": "From: " + "a" * n, "dots": "From: a@" + "b." * (n // 2) + "1", "ats": "From: " + "a@" * (n // 2),
        "on": "On wrote\n" * (n // 9), "wrote": "On " + "wrote " * (n // 6), "rule": "_" * n + "x",
        "entity": "&nbsp;" * (n // 6) + "x", "paragraphs": "<p> </p>" * (n // 8) + "x",
        "people": "From: " + " ".join(f"a{i}@b{i}.example" for i in range(n // 18)),
    }).items()


def test_reading_a_text_takes_time_in_proportion_to_it():
    """No text a sender writes holds up the mail of others: far above the
    time each shape takes, and far below what a quadratic step needs."""
    for name, content in _shapes(200_000):
        for kind in ("html", "text"):
            start = time.process_time()
            m = {**msg(), "body": {"contentType": kind, "content": "<p>x</p>" + content}}
            mp._check_row(m)
            assert time.process_time() - start < 3.0, (name, kind)


def test_a_check_past_its_time_refuses(env, monkeypatch):
    mailbox(monkeypatch, msg("m1"), msg("m2"))
    assert read() == ""
    mailbox(monkeypatch, msg("m1"), msg("m2"))
    monkeypatch.setattr(mp, "FILE_CHECK_S", -1.0)
    assert [read(run=run).startswith(CANNOT) for run in LANES] == [True] * 3


# The plain forms of the text steps: what each must answer.
_PLAIN_QUOTE = re.compile(
    r"^(?:\s*>|\s*From:\s|\s*On .{4,120} wrote:\s*$|\s*-{2,}\s*Original Message|\s*_{8,}\s*$|\s*Sent from my )",
    re.I | re.M)


def _plain_html(html):
    html = re.sub(r"(?is)<(script|style).*?</\1>", " ", html)
    html = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</tr>", "\n", html)
    return re.sub(r"<[^>]+>", " ", html)


def test_the_text_steps_answer_as_their_plain_forms():
    rng = random.Random(7)
    bits = ["<", ">", "<script>", "</script>", "<STYLE a>", "</style>", "<br>", "</p>", "\n", "\r\n", " ", "\t",
            "\xa0", "x", "From: ", "On May 3 Sam wrote:", "--", "-- Original Message", "________", "Sent from my ",
            "a@b.example", "@", ".", "a", "a@b.c", "%+-", "-", "é", "a.b@c-d.example.org"]
    for _ in range(4000):
        text = "".join(rng.choice(bits) for _ in range(rng.randrange(14)))
        assert mp._addresses(text) == mp._ADDR.findall(text), text
        assert af.html_to_text(text) == _plain_html(text), text
        m = _PLAIN_QUOTE.search(text)
        assert af._quote_start(text) == (m.start() if m else -1), text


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


@pytest.mark.parametrize("other", [
    msg("m0", frm=""), msg("m0", frm="", sender={"emailAddress": {"name": "Made Up", "address": None}}),
    msg("m0", frm="/O=EXCHANGELABS/OU=MADE UP/CN=RECIPIENTS/CN=0001"),
    msg("m0", to=(ME, "/o=ExchangeLabs/ou=Made Up/cn=Recipients/cn=0002")),
    msg("m0", cc=("/o=ExchangeLabs/cn=0003",)), msg("m0", frm=ME, bcc=("/o=ExchangeLabs/cn=0004",)),
    msg("m0", sender=person("/o=ExchangeLabs/cn=0005")),
], ids=["no-sender", "null-sender", "from", "to", "cc", "hidden", "sent-for"])
def test_a_person_of_the_thread_with_no_mail_address_refuses(env, monkeypatch, other):
    mailbox(monkeypatch, msg("m1"), other, msg("m2", "c2"))
    for run in LANES:
        assert read("m1", run).startswith(CANNOT) and read("m0", run).startswith(CANNOT)
    assert read("m2") == ""


DIRECTORY = "/o=ExchangeLabs/ou=Made Up/cn=Recipients/cn=0006"
NO_ADDRESS = {"emailAddress": {"name": "Made Up", "address": None}}


@pytest.mark.parametrize("other", [
    msg("m0", frm="", sender=person(PLAIN)), {**msg("m0"), "from": NO_ADDRESS},
    msg("m0", frm=DIRECTORY, isDraft=True), {**msg("m0"), "ccRecipients": [NO_ADDRESS]},
], ids=["sender-alone", "null-from", "own-draft", "null-recipient"])
def test_a_missing_address_the_decision_does_not_need_refuses_nothing(env, monkeypatch, other):
    mailbox(monkeypatch, msg("m1"), other)
    assert [read("m1", run) for run in LANES] == ["", "", ""] == [read("m0", run) for run in LANES]


@pytest.mark.parametrize("other", [
    msg("m0", frm="", sender=person(KEPT)), msg("m0", frm=DIRECTORY, isDraft=True, to=(KEPT,)),
], ids=["sender-alone", "own-draft"])
def test_the_people_beside_a_missing_address_still_count(env, monkeypatch, other):
    mailbox(monkeypatch, msg("m1"), other)
    assert [read("m1", run) for run in LANES] == [mp.FILES_REFUSAL] * 3


def test_a_read_that_is_not_checked_has_its_reason_in_the_log(env, monkeypatch, capsys):
    mailbox(monkeypatch, msg("m1"), msg("m0", frm=DIRECTORY))
    assert read("m1").startswith(CANNOT)
    line = "mail_privacy: read not checked: graph_actions download-attachment: a message of the thread names no sender"
    assert capsys.readouterr().err.splitlines() == [line]


def test_a_failed_check_is_not_remembered_as_an_answer(env, monkeypatch):
    box = mailbox(monkeypatch, msg(), fail=OSError("made-up outage"))
    assert read().startswith(CANNOT)
    box.fail = None
    assert read() == ""


def test_the_mediator_refuses_a_file_read_when_the_gate_fails(env):
    boom = RuntimeError("the rules did not load")
    for tool, verb in (*READS, ("gmail_client", "download-attachment")):
        for run in LANES:
            assert mail_mediator._gate_error(tool, verb, run, boom) == failed(run), (tool, verb, run)
    assert {(t, v) for t, v in mail_mediator.FILE_READS if t == "graph_actions"} == \
        {("graph_actions", v) for v in mp.FILE_VERBS if v != "describe-attachment"}
    # a chat turn's read of the text is refused with its files: a check that
    # did not run says of neither that it may be shown
    assert mail_mediator._gate_error("graph_actions", "get-message", CHAT, boom) == \
        mail_mediator.NOT_SHOWN.format(what="mail was")
    config(env, mail="off")
    assert mail_mediator._gate_error(*READS[0], CHAT, boom) == ""


def _no_answer(*a, **k):
    raise TimeoutError("Command '['made-up']' timed out after 5 seconds")


@pytest.mark.parametrize("tool,verb,argv,what", [
    ("graph_actions", "download-attachment", [], "file was"),
    ("graph_actions", "scan-attachments", [], "file was"),
    ("mail_actions", "describe-attachment", ["--provider", "outlook"], "file was"),
    ("mail_actions", "describe-attachment", ["--provider", "gmail"], "file was"),
    ("gmail_client", "download-attachment", [], "file was"),
    ("gmail_client", "list-attachments", [], "mail was"),
])
def test_a_check_with_no_answer_is_told_in_plain_words(env, monkeypatch, tool, verb, argv, what):
    """A mail server that does not answer in time is such a failure: a chat
    turn gets the sentence and nothing of the error, a scheduled lane the
    reason."""
    of_provider = "_gmail_message" if tool == "gmail_client" or "gmail" in argv else "file_decision"
    argv = [verb, *argv, "--message-id", "m1"]
    for name in ("load_index", of_provider):
        with monkeypatch.context() as m:
            mailbox(m, msg())
            m.setattr(mp, name, _no_answer)
            assert mail_mediator._gate_precheck(tool, verb, argv, CHAT) == mail_mediator.NOT_SHOWN.format(what=what)
            assert mail_mediator._gate_precheck(tool, verb, argv, CRON).startswith(CANNOT)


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
    assert read("m2", CRON, verb="get-attachments") == ""


@pytest.mark.parametrize("reads", ["off", "full"])
def test_the_list_of_files_follows_what_the_turn_reads_of_the_message(env, monkeypatch, reads):
    """The owner's own turn gets the file names with the record. A run he
    did not start gets a fixed line for a message kept on the machine, and
    the same of its files."""
    typed, listing = "typed-1", {"verb": "get-attachments"}
    turn = item_context.OwnerTurn("msg-1", typed, reads, item_context._SEAL)
    monkeypatch.setattr(mp, "run_turn", lambda run: turn if run == typed else None)
    levels({"facts@partner.example.org": "facts", "summary@partner.example.org": "summary"})
    box = mailbox(monkeypatch, msg("m1", "c1", KEPT), msg("m2", "c2", PLAIN),
                  msg("m3", "c3", "facts@partner.example.org"), msg("m4", "c4", "summary@partner.example.org"))
    assert [read(m, typed, **listing) for m in ("m1", "m2", "m3", "m4")] == [""] * 4 and box.calls == []
    assert read("m1", CHAT, **listing) == mp.FILES_REFUSAL
    assert [read(m, CHAT, **listing) for m in ("m2", "m3", "m4")] == [""] * 3


def test_a_thread_the_owner_opened_lists_its_files(env, monkeypatch):
    mailbox(monkeypatch, msg("m1", "c1", text=APPLY))
    assert read("m1", CHAT, verb="get-attachments") == mp.FILES_REFUSAL
    pr.open_thread("c1")
    assert [read("m1", run, verb="get-attachments") for run in (CHAT, CRON)] == ["", ""]


def test_a_list_of_files_that_cannot_be_checked_is_refused(env, monkeypatch):
    mailbox(monkeypatch, msg("m1", "c1"), fail=OSError("made-up outage"))
    assert read("m1", CHAT, verb="get-attachments").startswith(CANNOT)
    config(env, mail="off")
    assert read("m1", CHAT, verb="get-attachments") == ""


def test_a_removal_that_names_a_drafts_files_follows_the_list(env, monkeypatch, capsys):
    """Its answer lists the draft's files, by an error or as what is left.
    A run that gets no list of them gets their number."""
    typed = item_context.OwnerTurn("msg-1", "typed-1", "off", item_context._SEAL)
    monkeypatch.setattr(mp, "run_turn", lambda run: typed if run == "typed-1" else None)
    mailbox(monkeypatch, msg("m1", "c1", KEPT), msg("m2", "c2", PLAIN),
            msg("d1", "c1", ME, isDraft=True), msg("d2", "c2", ME, isDraft=True))
    monkeypatch.setattr(ga, "_not_a_draft", lambda mid: "")
    monkeypatch.setattr(ga.graph, "get_attachments", lambda mid: [
        {"id": "a1", "name": "made-up-plan.pdf"}, {"id": "a2", "name": "budget.pdf"}])
    monkeypatch.setattr(ga.graph, "graph_delete", lambda path: None)
    monkeypatch.setattr(ga._draft_events, "record", lambda *a, **k: None)

    def remove(draft, run, name):
        ga.cmd_remove_attachment(SimpleNamespace(message_id=draft, attachment_id=None, name=name))
        said = capsys.readouterr().out
        return json.loads(said), json.loads(mail_mediator._names_as_count(
            "graph_actions", "remove-attachment", ["remove-attachment", "--message-id", draft, "--name", name],
            run, said))
    for run in (CHAT, CRON):
        said, out = remove("d1", run, "none.pdf")
        assert out == {"error": said["error"], "attachments": 2, "_note": mail_mediator.FILE_COUNT_NOTE}
        said, out = remove("d1", run, "budget.pdf")
        assert out == {**said, "remaining": 1, "_note": mail_mediator.FILE_COUNT_NOTE}
    for draft, run in (("d1", "typed-1"), ("d2", CHAT), ("d2", CRON)):
        said, out = remove(draft, run, "none.pdf")
        assert out == said and "made-up-plan.pdf" in out["attachments"]


@pytest.mark.parametrize("tool,verb", sorted(mail_mediator.LIST_READS))
def test_a_list_of_files_is_refused_when_the_gate_fails(env, monkeypatch, tool, verb):
    def boom(*a):
        raise RuntimeError("the rules did not load")
    monkeypatch.setattr(mp, "release_precheck", boom)
    argv = [verb, "--message-id", "m1"]
    for run in LANES:
        said = mail_mediator._gate_precheck(tool, verb, argv, run)
        assert said == ("The mail gate failed (the rules did not load); refused for a cron lane." if run != CHAT
                        else mail_mediator.NOT_SHOWN.format(what="mail was")), run
    config(env, mail="off")
    assert mail_mediator._gate_precheck(tool, verb, argv, CHAT) == ""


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
    said = json.loads(capsys.readouterr().out)
    assert out.read_bytes() == b"made up" and said["name"] == "slides.pdf" and said["mime_type"] == ""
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


# ── a file that is itself mail ────────────────────────────────────────

SAVED = (f"Received: from mx.example.org\r\nFrom: Lee Rowan <{KEPT}>\r\nTo: {PLAIN}\r\nSubject: Slides\r\n"
         "Message-ID: <1@example.org>\r\n\r\nThe budget.").encode()
NOTE = b"From the lab: the slides are done.\nTo do: print them.\n"


def ole(content=b"The slides are done.", stream="WordDocument"):
    """The bytes of an old Office file: its header, its content and the name
    of a stream."""
    return (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1".ljust(512, b"\0") + content.ljust(512, b"\0")
            + stream.encode("utf-16-le").ljust(128, b"\0"))


OLE = ole()
POSE = b"# A pose\nstd_msgs/Header header\nfloat64 x\nfloat64 y\n"
PATCH = (b"From " + b"a1" * 20 + b" Mon Sep 17 00:00:00 2001\nFrom: Kim <kim@partner.example.org>\n"
         b"Date: Tue, 3 Nov 2026 16:00:00 +0000\nSubject: [PATCH] Fix\nMIME-Version: 1.0\n\n---\n")
PAGE = (b"From: <Saved by Blink>\r\nSnapshot-Content-Location: https://example.org/\r\nSubject: A page\r\n"
        b"Date: Tue, 3 Nov 2026 16:00:00 -0000\r\nMIME-Version: 1.0\r\nContent-Type: multipart/related;\r\n"
        b"\ttype=\"text/html\"\r\n\r\n")


def zipped(method=zipfile.ZIP_STORED, **members):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", method) as z:
        for name, data in members.items():
            z.writestr(name.replace("__", "."), data)
    return buf.getvalue()


@pytest.mark.parametrize("data,name,mime", [
    (b"x", "Fw slides.EML", ""), (OLE, "a.msg", ""), (OLE, "noext", "application/vnd.ms-outlook"),
    (b"x", "winmail.dat", ""), (b"x", "all.mbox", ""),
    (b"x", "noext", "message/rfc822"), (b"x", "noext", "Message/RFC822; charset=utf-8"),
    (SAVED, "slides.pdf", "application/pdf"), (b"\xef\xbb\xbf\r\n" + SAVED, "notes.txt", ""),
    (SAVED.decode().encode("utf-16"), "notes.txt", ""),
    (b"From lee Tue Nov  3 16:00:00 2026\n" + SAVED, "mail", ""), (b"512\n" + SAVED, "m", ""),
    (f"From: Lee <{KEPT}>\nSent: Monday\nTo: Kim\n\nThe budget.".encode(), "saved.txt", ""),
    (b"!BDN" + b"\0" * 60, "store", ""), (b"\x78\x9f\x3e\x22" + b"\0" * 9, "f", ""),
    (b"\xd0\xcf\x11\xe0" + b"\0" * 600 + "__substg1.0_0C1F001F".encode("utf-16-le"), "doc.doc", ""),
    (f"From:\tLee Rowan <{KEPT}>\nSent:\tMonday\nSubject:\tSlides\n\nThe budget.".encode(), "saved.txt", ""),
    (zipped(a__txt=NOTE, b__msg=OLE), "all.zip", ""),
    (zipped(zipfile.ZIP_DEFLATED, a=OLE + b"\0" * 90_000 + "__substg1.0_".encode("utf-16-le")), "all.zip", ""),
    (zipped(zipfile.ZIP_DEFLATED, a__txt=b"X-Made-Up: " + b"x" * 3000 + b"\r\n" + SAVED), "all.zip", ""),
    (zipped(a__txt=NOTE, inner__eml=b"x"), "all.zip", ""), (zipped(a__txt=NOTE, b__txt=SAVED), "all.zip", ""),
    (zipped(zipfile.ZIP_DEFLATED, inner__zip=zipped(b__txt=SAVED)), "all.zip", ""),
    (PATCH + b"+x\n" * 40_000 + b"\nFrom lee Tue Nov  3 16:00:00 2026\n" + SAVED, "changes", ""),
    (f"From: Lee <{KEPT}>\nTo: {PLAIN}\nSubject: Slides\n\nThe budget.".encode(), "saved.txt", ""),
    (f"from: {KEPT}\nto: {PLAIN}\ndate: Tue, 3 Nov 2026\nsubject: Slides\n\nThe budget.".encode(), "saved.txt", ""),
    (b"From:\tRowan, Lee\r\nSent:\tMonday\r\nTo:\tFox, Kim\r\nSubject:\tSlides\r\n\r\nThe budget.", "saved.txt", ""),
    ("Von:\tRowan, Lee\nGesendet:\tMontag\nAn:\tFox, Kim\nBetreff:\tFolien\n".encode(), "saved.txt", ""),
])
def test_saved_mail_is_known_by_its_name_its_type_or_its_bytes(data, name, mime):
    assert mp.is_mail_file(data, name, mime=mime)


@pytest.mark.parametrize("data,name,mime", [
    (NOTE, "notes.txt", "text/plain"), (b"%PDF-1.7 From: x", "slides.pdf", "application/pdf"),
    (OLE, "old.doc", "application/msword"),
    (zipped(word__xml=b"<w/>", notes__txt=NOTE), "paper.docx", ""), (b"", "empty", ""),
    (b"From: Physics\nDate: Monday\n\nThe room moved.", "memo.txt", ""),
    (b"To: All staff\nFrom: Physics\nDate: Monday\nSubject: Rooms\n\nThe room moved.", "memo.txt", ""),
    (b"Von: Physik\nAn: alle\nDatum: Montag\nBetreff: Raum\n\nDer Raum ist neu.", "memo.txt", ""),
    (POSE, "Pose.msg", ""), (POSE, "Pose.msg", "application/vnd.ms-outlook"),
    (zipped(package__xml=b"<package/>", **{"msg/Pose__msg": POSE}), "robot.zip", ""),
    (PATCH + PATCH, "series.patch", "text/x-patch"),
    (b"from: a@partner.example.org\nto: b@partner.example.org\nsubject: Alert\n", "alert.yaml", ""),
    (PATCH, "0001-Fix.patch", "text/x-patch"),
    (PATCH.replace(b"[PATCH] Fix\n", b"[RFC 1/2] Fix\nMessage-ID: <1@example.org>\n"), "0001.patch", ""), (zipped(a__patch=PATCH), "patches.zip", ""),
    (PAGE, "page.mhtml", "multipart/related"),
    (b"from: a@partner.example.org\nto: b@partner.example.org\ndate: 2026-11-03\n", "relay.yaml", ""),
    (b"To: All staff\nFrom: Physics\n\nWrite to desk@partner.example.org.", "memo.txt", ""),
    (b"From: Denver\nTo: Boulder\nDate: Monday\nHelp: desk@partner.example.org\n", "trip.txt", ""),
    (zipped(zipfile.ZIP_DEFLATED, **{f"f{i}__txt": NOTE for i in range(2000)}), "many.zip", ""),
])
def test_an_ordinary_file_is_not_taken_for_mail(data, name, mime):
    assert not mp.is_mail_file(data, name, mime=mime)


def _swap(data, at, new):
    return data[:at] + new + data[at + len(new):]


def _streamed(**members):
    """An archive written to a stream, with each member's sizes after it."""
    class Stream(io.RawIOBase):
        def __init__(self):
            self.data = b""

        def writable(self):
            return True

        def write(self, b):
            self.data += bytes(b)
            return len(b)
    out = Stream()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in members.items():
            z.writestr(name.replace("__", "."), data)
    return out.data


SHEET = zipped(zipfile.ZIP_DEFLATED, **{"[Content_Types]__xml": b"<t/>", "xl/workbook__xml": b"<w/>"})
SLIDES = zipped(zipfile.ZIP_DEFLATED, **{"[Content_Types]__xml": b"<t/>", "ppt/embeddings/Sheet1__xlsx": SHEET,
                                         "ppt/embeddings/oleObject1__bin": OLE, "ppt/media/image1__png": b"\x89PNG"})
THEME = zipped(**{"[Content_Types]__xml": b"<t/>", "theme/theme/theme1__xml": b"<a/>", "drs/shapexml__xml": b"<a/>"})
OPEN_DOCUMENT = zipped(mimetype=b"application/vnd.oasis.opendocument.text", content__xml=b"<office/>")
# What macOS puts beside a file in a ZIP file, under the file's name.
MAC_TWIN = b"\0\5\x16\7\0\2\0\0Mac OS X        " + b"\0" * 90
CALENDAR = b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nORGANIZER:mailto:kim@partner.example.org\r\nEND:VEVENT\r\n"


@pytest.mark.parametrize("data,name,mime", [
    (SHEET, "plan.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    (SLIDES, "talk.pptx", ""), (OPEN_DOCUMENT, "paper.odt", "application/vnd.oasis.opendocument.text"),
    (_streamed(word__xml=b"<w/>" * 99, notes__txt=NOTE), "paper.docx", ""),
    (_swap(_streamed(a__txt=NOTE), 22, struct.pack("<L", len(NOTE))), "all.zip", ""),
    (ole(b"a" * 90 + THEME + b"b" * 5000), "old.doc", ""),
    (CALENDAR, "invite.ics", "text/calendar"), (b"\x89PNG\r\n\x1a\n" + b"\0" * 99, "a.png", "image/png"),
    (zipped(zipfile.ZIP_DEFLATED, talk__pptx=SLIDES, plan__xlsx=SHEET, paper__odt=OPEN_DOCUMENT, invite__ics=CALENDAR,
            a__pdf=b"%PDF-1.7\n", **{"sub/": b"", "sub/a__txt": NOTE}), "all.zip", "application/zip"),
    (_streamed(**{"P/inner__zip": zipped(a__txt=NOTE), "MACOSX/P/._inner__zip": MAC_TWIN}), "P.zip", ""),
    (zipped(), "empty.zip", ""),
    *((SHEET + tail, "plan.xlsx", "") for tail in (b"\n", b"\r\n", b"\0" * 16)),
])
def test_an_archive_that_was_looked_through_completely_is_handed_over(data, name, mime):
    assert mp.is_mail_file(data, name, mime=mime) is False


def _raw(packed, content):
    """An archive whose one member is these packed bytes, as they are."""
    z = zipped(a=packed)
    entry, facts = z.index(b"PK\x01\x02"), struct.pack("<3L", zlib.crc32(content), len(packed), len(content))
    return _swap(_swap(_swap(_swap(z, 8, b"\x08"), 14, facts), entry + 10, b"\x08"), entry + 16, facts)


def _damaged():
    """One change in each part of an archive that opens without it."""
    whole = zipped(zipfile.ZIP_DEFLATED, a__txt=NOTE, b__txt=NOTE)
    second, entry, end = whole.index(b"PK\x03\x04", 4), whole.index(b"PK\x01\x02"), whole.index(b"PK\x05\x06")
    stream = _streamed(a__txt=NOTE, b__txt=NOTE)
    sizes = stream.index(b"PK\x07\x08")
    moved = whole[:end] + _swap(whole[end:], 16, struct.pack("<L", entry + 4))
    one = zipped(a__txt=NOTE)
    directory, last = one.index(b"PK\x01\x02"), one.index(b"PK\x05\x06")
    pack = zlib.compressobj(9, zlib.DEFLATED, -15)
    part = pack.compress(NOTE) + pack.flush(zlib.Z_SYNC_FLUSH)
    packed = part + pack.flush()
    assert mp.is_mail_file(_raw(packed, NOTE), "all.zip") is False
    yield from {
        "too high a count": _swap(whole, end + 8, b"\3\0\3"),
        "less than all": whole[:entry] + whole[end - 51:end] + _swap(
            whole[end:], 8, struct.pack("<2H2L", 1, 1, 51, entry)),
        "sizes at the start": _swap(stream, 18, b"\1"),
        "one count": _swap(whole, end + 8, b"\1"), "offset": _swap(whole, end - 51 + 42, b"\xf0\xff\xff\xff"),
        "password mark": _swap(one, directory + 8, b"\1"), "local password mark": _swap(one, 6, b"\1"),
        "stored size": _swap(_swap(one, directory + 24, b"\1"), 22, b"\1"),
        "before, counted": b"xxxx" + _swap(_swap(one, directory + 42, b"\4"), last + 16,
                                           struct.pack("<L", directory + 4)),
        "after the directory": one[:last] + b"xxxx" + _swap(one[last:], 12, struct.pack("<L", last - directory + 4)),
        "unfinished content": _raw(part, NOTE), "after the content": _raw(packed + b"xxxx", NOTE),
        "far after the content": _raw(packed + b"x" * (2 * mp._CHUNK), NOTE),
        "start": _swap(whole, 0, b"XX"), "local": _swap(whole, second, b"XX"),
        "local name": _swap(whole, 30, b"c"), "local size": _swap(whole, 18, b"\1"),
        "content": _swap(whole, 40, b"\xff\xff"), "directory": _swap(whole, entry, b"XX"),
        "checksum": _swap(_swap(whole, entry + 16, b"\0\0\0\0"), 14, b"\0\0\0\0"),
        "size": _swap(_swap(whole, entry + 24, b"\1\0"), 22, b"\1\0"),
        "count": _swap(whole, end + 8, b"\1\0\1\0"), "directory size": _swap(whole, end + 12, b"\1"),
        "disk": _swap(whole, end + 4, b"\1"), "end": _swap(whole, end, b"XX"), "cut": whole[:-30],
        "cut in the content": whole[:50], "before": b"x" + whole, "after": whole + b"\0" * 70_000,
        "after a little": whole + b"x", "after some": whole + b"\0" * 17, "between": moved[:entry] + b"\0\0\0\0" + moved[entry:],
        "sizes": _swap(stream, sizes + 4, b"\0\0\0\0"),
    }.items()


@pytest.mark.parametrize("part,data", [pytest.param(p, d, id=p) for p, d in _damaged()])
def test_an_archive_with_damage_in_any_part_is_refused(part, data):
    for name in ("all.zip", "noext"):
        with pytest.raises(mp.UncheckedArchive):
            mp.is_mail_file(data, name)
    with pytest.raises(mp.UncheckedArchive):
        mp.is_mail_file(zipped(inner=data), "all.zip")


OTHER_KINDS = [
    (b"\x1f\x8b\x08\0" + b"\0" * 20, "f", ""), (b"BZh91AY&SY", "f", ""), (b"\xfd7zXZ\0", "f", ""),
    (b"7z\xbc\xaf\x27\x1c\0\4", "f", ""), (b"Rar!\x1a\x07\x01\0", "f", ""), (b"\x28\xb5\x2f\xfd\0", "f", ""),
    (b"notes.txt".ljust(257, b"\0") + b"ustar\x0000", "f", ""), (b"MSCF\0\0", "f", ""),
    (b"\0" * 32769 + b"CD001", "f", ""), (b"MZ" + b"\0" * 500 + b"7z\xbc\xaf\x27\x1c", "f", ""),
    (b"%PDF-1.7\n" + zipped(a__txt=NOTE) + b"\n%%EOF" * 20_000, "a.pdf", "application/pdf"),
    (OLE + "EncryptedPackage".encode("utf-16-le"), "plan.docx", ""),
    (NOTE, "all.tar", ""), (NOTE, "ALL.RAR ", ""), (NOTE, "a.tgz", ""), (NOTE, "a.zip", ""),
    (NOTE, "f", "application/zip"), (NOTE, "f", "Application/X-Tar; name=f"),
]


@pytest.mark.parametrize("data,name,mime", OTHER_KINDS)
def test_an_archive_of_another_kind_is_refused(data, name, mime):
    with pytest.raises(mp.UncheckedArchive):
        mp.is_mail_file(data, name, mime=mime)
    if not mime or data != NOTE:
        with pytest.raises(mp.UncheckedArchive):
            mp.is_mail_file(zipped(a__txt=NOTE, **{name.replace(".", "__"): data}), "all.zip")


def _locked(data):
    """The same archive with its members marked as having a password."""
    i = data.index(b"PK\x01\x02")
    return data[:6] + b"\x01" + data[7:i + 8] + b"\x01" + data[i + 9:]


def test_an_archive_that_cannot_be_looked_through_is_not_unpacked(monkeypatch):
    """Only the two methods whose output can be limited are unpacked, and the
    members, their bytes, their depth and the time have a limit each, met
    before the work."""
    unpacked = []
    real = mp._unpack
    monkeypatch.setattr(mp, "_unpack", lambda *a: unpacked.append(a[2:]) or real(*a))
    for data in (zipped(zipfile.ZIP_BZIP2, a__txt=NOTE), zipped(zipfile.ZIP_LZMA, a__txt=NOTE),
                 _locked(zipped(a__txt=NOTE))):
        with pytest.raises(mp.UncheckedArchive):
            mp.is_mail_file(data, "all.zip")
    three = zipped(zipfile.ZIP_DEFLATED, a=OLE, b=OLE, c=OLE)
    limits = (("MAIL_ZIP_MEMBERS", 2), ("MAIL_ZIP_BYTES", 3 * len(OLE) - 1), ("MAIL_ZIP_S", -1.0))
    for limit, value in limits:
        with monkeypatch.context() as m:
            m.setattr(mp, limit, value)
            with pytest.raises(mp.UncheckedArchive):
                mp.is_mail_file(three, "all.zip")
    assert unpacked == []
    assert mp.is_mail_file(three, "all.zip") is False and len(unpacked) == 3
    # one budget for every depth
    inside = zipped(inner__zip=three, d=OLE)
    assert mp.is_mail_file(inside, "all.zip") is False
    for limit, value in (("MAIL_ZIP_MEMBERS", 4), ("MAIL_ZIP_BYTES", len(three) + 4 * len(OLE) - 1)):
        with monkeypatch.context() as m:
            m.setattr(mp, limit, value)
            with pytest.raises(mp.UncheckedArchive):
                mp.is_mail_file(inside, "all.zip")
    deep = zipped(a__txt=NOTE)
    for _ in range(mp.MAIL_ZIP_DEPTH):
        deep = zipped(inner__zip=deep)
    assert mp.is_mail_file(deep, "all.zip") is False
    with pytest.raises(mp.UncheckedArchive):
        mp.is_mail_file(zipped(inner__zip=deep), "all.zip")


def _wide(**members):
    """An archive whose local headers have the 64-bit form. Python 3.10
    leaves the 32-bit sizes in them too, so they are set to all ones here."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in members.items():
            with z.open(name.replace("__", "."), "w", force_zip64=True) as f:
                f.write(data)
    out = buf.getvalue()
    for info in z.infolist():
        out = _swap(out, info.header_offset + 18, b"\xff" * 8)
    return out


def _wide_end(data, count=None):
    """The same archive with a 64-bit end record too."""
    at = data.index(b"PK\5\6")
    n, size, start = struct.unpack_from("<10xHLL", data, at)
    record = struct.pack("<4sQ2H2L4Q", b"PK\6\6", 44, 45, 45, 0, 0, count or n, count or n, size, start)
    return (data[:at] + record + struct.pack("<4sLQL", b"PK\6\7", 0, at, 1)
            + struct.pack("<4s4H2LH", b"PK\5\6", 0, 0, 0xFFFF, 0xFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0))


def test_an_archive_with_64_bit_sizes_is_looked_through():
    """Programs write that form for small files also."""
    for data in (_wide(a__npy=b"\x93NUMPY", b__txt=NOTE), _wide_end(_wide(a__txt=NOTE)), _wide_end(zipped(a__txt=NOTE))):
        assert mp.is_mail_file(data, "arrays.npz") is False
    assert mp.is_mail_file(_wide(a__txt=SAVED), "all.zip") and mp.is_mail_file(_wide_end(zipped(a__txt=SAVED)), "all.zip")


def _wide_damage():
    data = _wide(a__txt=NOTE)
    field = data.index(struct.pack("<2H2Q", 1, 16, len(NOTE), len(NOTE) + 2)[:4])
    ended = _wide_end(zipped(a__txt=NOTE))
    record, locator = ended.index(b"PK\6\6"), ended.index(b"PK\6\7")
    return {"no field": _swap(data, field, b"\x99\x99"), "size": _swap(data, field + 4, b"\1"),
            "large size": _swap(data, field + 8, b"\1"), "short field": _swap(data, field + 2, b"\x08"),
            "count": _wide_end(zipped(a__txt=NOTE), 2), "record": _swap(ended, record, b"XX"),
            "locator": _swap(ended, locator + 8, b"\1"), "disk": _swap(ended, locator + 4, b"\1"),
            "between": ended[:locator] + b"\0\0\0\0" + ended[locator:],
            "other count": _swap(ended, len(ended) - 14, b"\2\0\2\0"), "start": _swap(ended, record + 48, b"\1")}


@pytest.mark.parametrize("part", _wide_damage())
def test_64_bit_sizes_that_do_not_fit_the_archive_are_refused(part):
    with pytest.raises(mp.UncheckedArchive):
        mp.is_mail_file(_wide_damage()[part], "all.zip")


# ── files in an Office file ───────────────────────────────────────────

def _office(**parts):
    return zipped(zipfile.ZIP_DEFLATED, **{"[Content_Types]__xml": b"<t/>", "word/document__xml": b"<w/>",
                                           **{f"word/embeddings/{k}": v for k, v in parts.items()}})


def _stored(name, data=b"\0\1"):
    """An object that stores a file: its name, two paths and its bytes."""
    path = name.encode() + b"\0"
    return ole(struct.pack("<L", 99) + b"\2\0" + path + path + b"\0\0\3\0" + struct.pack("<L", len(path)) + path
               + struct.pack("<L", len(data)) + data, "\1Ole10Native")


OUTLOOK = ole(b"x" * 300_000, "__substg1.0_0C1F001F")
OFFICE_PARTS = {"sheet": SHEET, "slides": SLIDES, "document": _office(), "theme": THEME,
                "styles": zipped(tableStyles__xml=b"<s/>"), "clipboard": zipped(**{"clipboard/theme/theme1__xml": b"<t/>"}),
                "cut name": THEME[:32] + b"\0\xe8\3J\x0c", "open document": OPEN_DOCUMENT,
                "label": zipped(**{"docMetadata/LabelInfo__xml": b"<l/>"}), "custom": zipped(**{"customXML/item1__xml": b"<c/>"}),
                "text": NOTE, "program's sheet": zipped(**{"docProps/app__xml": b"<a/>", "xl/workbook__xml": b"<w/>"})}


@pytest.mark.parametrize("part", OFFICE_PARTS)
def test_an_old_office_file_with_office_parts_in_it_is_handed_over(part):
    """Alone, and as an object of a new one: a chart's sheet, a document in
    a document and a theme are parts of Office."""
    old = ole(b"a" * 90 + OFFICE_PARTS[part] + b"b" * 90)
    for data, name in ((old, "old.doc"), (_office(oleObject1__bin=old), "paper.docx"),
                       (_stored("notes.txt", OFFICE_PARTS[part]), "old.ppt")):
        assert mp.is_mail_file(data, name) is False


@pytest.mark.parametrize("data", [
    pytest.param(OUTLOOK, id="outlook"), pytest.param(ole(b"a" * 90 + OUTLOOK), id="outlook in an object"),
    pytest.param(_stored("Fw slides.eml"), id="stored mail"), pytest.param(_stored("ALL.MBOX"), id="stored mailbox"),
])
def test_mail_in_an_office_file_is_known_by_its_marks(data):
    assert mp.is_mail_file(data, "old.doc") and mp.is_mail_file(_office(oleObject1__bin=data), "paper.docx")


@pytest.mark.parametrize("data", [zipped(a__txt=NOTE), b"7z\xbc\xaf\x27\x1c\0\4", b"Rar!\x1a\x07\1\0"])
def test_another_archive_in_an_old_office_file_is_refused(data):
    old = _stored("files", data)
    for data, name in ((old, "old.doc"), (_office(oleObject1__bin=old), "paper.docx")):
        with pytest.raises(mp.UncheckedArchive):
            mp.is_mail_file(data, name)


def test_a_picture_in_an_office_file_is_looked_into():
    assert mp.is_mail_file(_office(image1__emz=gzip.compress(NOTE)), "talk") is False
    assert mp.is_mail_file(_office(image1__emz=gzip.compress(SAVED)), "talk") is True


def test_a_gzip_file_is_unpacked_only_as_a_picture_of_an_office_file(monkeypatch):
    drawing = gzip.compress(b"\1\0\0\0" + b"\0" * 90)
    for name in ("image1.emz", "image2.wmz", "image3.svgz"):
        assert mp.is_mail_file(zipped(**{name: drawing}), "talk.pptx") is False
        for other in (drawing[:-1], drawing + b"\0", gzip.compress(drawing), _swap(drawing, len(drawing) - 4, b"\1")):
            with pytest.raises(mp.UncheckedArchive):
                mp.is_mail_file(zipped(**{name: other}), "talk.pptx")
    with pytest.raises(mp.UncheckedArchive):
        mp.is_mail_file(zipped(notes=drawing), "talk.pptx")
    monkeypatch.setattr(mp, "MAIL_ZIP_BYTES", 93)
    with pytest.raises(mp.UncheckedArchive, match="too much"):
        mp.is_mail_file(drawing, "image1.emz")


def test_a_mark_is_found_wherever_it_stands_in_a_large_file():
    """The bytes are read in pieces; a mark over the edge of two counts, and
    a patch's line over it is not taken for a mailbox."""
    for shift in range(-24, 3):
        with pytest.raises(mp.UncheckedArchive):
            mp.is_mail_file(b"\1" * (mp._CHUNK + shift) + b"7z\xbc\xaf\x27\x1c", "f")
    for cut in range(0, len(PATCH) + 1, 7):
        series = PATCH.ljust(2 * mp._CHUNK + 512 - cut, b"+") + b"\n" + PATCH
        assert mp.is_mail_file(series, "series.patch") is False


# ── what the bytes of a file say ──────────────────────────────────────

HEAD = f"From: Lee Rowan <{KEPT}>\nSent: Monday\nTo: {PLAIN}\nSubject: Slides\n\nThe budget."
TRANSLATED = ("Von: {}\nGesendet: Montag\nAn: {}\nBetreff: Folien\n", "De : {}\nEnvoyé : lundi\nÀ : {}\nObjet : Notes\n",
              "De: {}\nEnviado: lunes\nPara: {}\nAsunto: Notas\n", "De: {}\nEnviado el: lunes\nPara: {}\n",
              "De: {}\nEnviada em: segunda\nPara: {}\nAssunto: Notas\n", "Da: {}\nInviato: lunedì\nA: {}\nOggetto: Note\n")


@pytest.mark.parametrize("data", [
    pytest.param(b"-----Original Message-----\r\n" + HEAD.encode(), id="original"),
    pytest.param(b"---------- Forwarded message ---------\n" + HEAD.encode(), id="forwarded"),
    pytest.param(b"Begin forwarded message:\n\n" + HEAD.encode(), id="begin"),
    pytest.param("Début du message réexpédié :\r\n\r\n".encode() + TRANSLATED[1].format(KEPT, PLAIN).encode(), id="début"),
    pytest.param(b"________________________________\n" + HEAD.encode(), id="rule"),
    pytest.param(b"X-Made-Up: " + b"x" * 200_000 + b"\r\n" + SAVED, id="long header"),
    *(pytest.param(HEAD.encode(code), id=code) for code in ("utf-16-le", "utf-16-be", "utf-32", "utf-32-le")),
    *(pytest.param(t.format(KEPT, PLAIN).encode(code), id=f"{i}{code}") for i, t in enumerate(TRANSLATED)
      for code in ("utf-8", "cp1252")),
    pytest.param(b"From " + b"a1" * 20 + b" Mon Sep 17 00:00:00 2001\n" + SAVED, id="mail after a patch line"),
    pytest.param(b"\xcf\xad\x12\xfe" + b"\0" * 60, id="mail store"),
])
def test_each_form_of_saved_mail_text_is_known(data):
    assert mp.is_mail_file(data, "saved.txt") is True


@pytest.mark.parametrize("data,name", [
    (b"070701,first,row\n070702,second,row\n", "codes.csv"), (b"070707 is a number\n", "codes.txt"),
    (b"EGGA,flight,Tallinn\n", "airports.csv"), (b"SIT! Stay! Good dog.\n", "dog.txt"), (b"BZh9 is a mark\n", "n.txt"),
    (b"StuffIt is an old program.\n", "history.txt"), (b"hsqs is a mark\n", "n.txt"), (b"MSCF filings\n", "n.txt"),
    (b"\x89PNG\r\n\x1a\n" + b"\0" * 99, "scan.001"), (b"\0" * 128 + b"DICM\2\0", "slice.001"),
    (b"o mesh\nv 0 1 2\n", "mesh.z"), (b"%PDF-1.7\n\0", "paper.br"), (b"a text\n", "notes.r00"),
    (b"Von: Physik\nAn: alle\n\nDer Raum ist neu.", "memo.txt"),
    (b"a: PK\x03\x04 is one sign", "n.txt"), (b"----- Agenda -----\n1. Slides\n", "agenda.txt"),
])
def test_an_ordinary_file_is_not_taken_for_an_archive(data, name):
    assert mp.is_mail_file(data, name) is False


@pytest.mark.parametrize("data,name", [
    (b"\1\2\3\4", "backup.001"), (b"\1\2\3\4", "backup.r00"), (b"\1\2\3\4", "f.z"), (b"\1\2\3\4", "f.br"),
    (b"070701" + b"0" * 104 + b"a\0", "f"), (b"SIT!\0\1\0\0\0\1rLau", "f"), (b"EGGA\0\1", "f"), (b"MSCF\0\0", "f"),
])
def test_the_bytes_of_an_archive_are_known_without_its_name(data, name):
    with pytest.raises(mp.UncheckedArchive):
        mp.is_mail_file(data, name)


def _peak(data):
    """(unchecked, the most memory the look had at once)."""
    import tracemalloc
    tracemalloc.start()
    try:
        mp.is_mail_file(data, "all.zip")
        return False, tracemalloc.get_traced_memory()[1]
    except mp.UncheckedArchive:
        return True, tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def test_the_look_inside_an_archive_uses_no_more_than_its_limits():
    big = zipped(zipfile.ZIP_DEFLATED, a__txt=b"a" * 50_000_000)
    unchecked, peak = _peak(big)
    assert not unchecked and peak < 60_000_000
    entry = big.index(b"PK\x01\x02")
    small = struct.pack("<L", 5)
    unchecked, peak = _peak(_swap(_swap(big, entry + 24, small), 22, small))      # more in it than it says
    assert unchecked and peak < 5_000_000
    plain = zipped(a__txt=b"a" * 20_000_000)
    unchecked, peak = _peak(_swap(_swap(plain, plain.index(b"PK\x01\x02") + 24, small), 22, small))
    assert unchecked and peak < 5_000_000                                         # a stored member, likewise
    lines = zipped(zipfile.ZIP_DEFLATED, **{f"f{i}": b"a:\n" * 22_000 for i in range(400)})
    start = time.process_time()
    with contextlib.suppress(mp.UncheckedArchive):
        mp.is_mail_file(lines, "all.zip")
    assert time.process_time() - start < mp.MAIL_ZIP_S + 1.0


def test_the_time_limit_holds_while_a_member_is_unpacked(monkeypatch):
    clock = iter(range(0, 10_000))
    data = zipped(zipfile.ZIP_DEFLATED, a__txt=b"a" * 50_000_000)
    monkeypatch.setattr(mp, "MAIL_ZIP_S", 20)
    monkeypatch.setattr(mp.time, "thread_time", lambda: next(clock))
    with pytest.raises(mp.UncheckedArchive):
        mp.is_mail_file(data, "all.zip")
    assert next(clock) < 30


@pytest.mark.parametrize("start,rest,times", [
    pytest.param(b"", b"\1", 50_000_000, id="bytes"), pytest.param(OLE, b"\1", 50_000_000, id="ole"),
    pytest.param(PATCH, b"+", 50_000_000, id="patch"), pytest.param(b"", b"a:\n", 1000, id="header lines")])
def test_the_time_limit_holds_in_a_file_that_is_no_archive(monkeypatch, start, rest, times):
    """A search of the bytes, and the lines of a header, look at the clock."""
    data = start + rest * times
    clock = iter(range(0, 10_000))
    monkeypatch.setattr(mp, "MAIL_ZIP_S", 20)
    monkeypatch.setattr(mp.time, "thread_time", lambda: next(clock))
    with pytest.raises(mp.UncheckedArchive):
        mp.is_mail_file(data, "f")
    assert next(clock) < 30


def test_the_time_other_work_takes_on_the_machine_does_not_count(monkeypatch):
    clock = iter(range(0, 1_000_000, 60))
    monkeypatch.setattr(mp.time, "monotonic", lambda: next(clock))
    assert mp.is_mail_file(SLIDES, "talk.pptx") is False


def test_the_names_in_a_directory_count_against_the_limit(monkeypatch):
    data = zipped(**{f"{i}" + "a" * 5000: b"" for i in range(10)})
    assert mp.is_mail_file(data, "all.zip") is False
    monkeypatch.setattr(mp, "MAIL_ZIP_BYTES", 40_000)
    with pytest.raises(mp.UncheckedArchive):
        mp.is_mail_file(data, "all.zip")


def test_the_directory_of_an_archive_is_read_in_time_for_its_members_not_its_size():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for i in range(60):
            info = zipfile.ZipInfo(f"f{i}")
            info.extra = struct.pack("<HH", 0x9999, 0) * 16_000
            z.writestr(info, NOTE)
    start = time.process_time()
    assert mp.is_mail_file(buf.getvalue(), "all.zip") is False
    assert time.process_time() - start < 0.25


DOWNLOADS = (("graph_actions", "download-attachment", []), ("gmail_client", "download-attachment", []),
             ("mail_actions", "describe-attachment", ["--provider", "outlook"]),
             ("mail_actions", "describe-attachment", ["--provider", "gmail"]))


def failed(run, why="the rules did not load"):
    """The refusal of a file read when the gate itself fails: a chat turn
    gets the sentence for the person, a scheduled lane the reason."""
    return (mail_mediator.NOT_SHOWN.format(what="file was") if run == CHAT
            else f"The mail gate failed ({why}); refused for a cron lane.")


def released(tmp_path, tool, verb, argv, run, data=b"%PDF-1.7", dest="/x/slides.pdf", **said):
    staged = tmp_path / "staged"
    staged.write_bytes(data)
    return mail_mediator._gate_files(tool, verb, [verb, *argv], run, json.dumps(said), [(str(staged), dest)])


@pytest.mark.parametrize("run", LANES)
@pytest.mark.parametrize("tool,verb,argv", DOWNLOADS)
def test_a_file_that_is_mail_reaches_no_lane(env, tmp_path, tool, verb, argv, run):
    def got(**kw):
        return released(tmp_path, tool, verb, argv, run, **kw)
    assert got(name="slides.pdf", mime_type="application/pdf") == ""
    for kw in ({"data": SAVED}, {"name": "Fw.eml"}, {"mime_type": "message/rfc822"}, {"dest": "/x/Fw.eml"},
               {"in_message": True}, {"images": [{"name": "a.png"}, {"name": "b.png", "in_message": True}]}):
        assert got(**kw) == mp.MAIL_FILE_REFUSAL, kw
    for data in (zipped(zipfile.ZIP_BZIP2, a__txt=NOTE), zipped(a__txt=NOTE)[:-30], b"\x1f\x8b\x08\0"):
        assert got(data=data) == mp.ARCHIVE_REFUSAL
    assert got(data=NOTE, mime_type="application/gzip") == mp.ARCHIVE_REFUSAL
    assert got(data=zipped(a__txt=NOTE), dest="/x/all.zip") == ""
    # a description hands over text and no file
    assert mail_mediator._gate_files(tool, verb, [verb, *argv], run, json.dumps(
        {"images": [{"in_message": True, "text": "a budget"}]}), []) == mp.MAIL_FILE_REFUSAL


def test_the_owners_typed_turn_in_full_gets_saved_mail_and_the_gate_can_be_off(env, tmp_path, monkeypatch):
    tool, verb, argv = DOWNLOADS[0]
    monkeypatch.setattr(mp, "run_turn", lambda run: {"turn": run} if run == CHAT else None)
    monkeypatch.setattr(mp, "reads_full", lambda turn: bool(turn))
    assert released(tmp_path, tool, verb, argv, CHAT, SAVED) == ""
    assert released(tmp_path, tool, verb, argv, CRON, SAVED) == mp.MAIL_FILE_REFUSAL
    config(env, mail="off")
    assert released(tmp_path, tool, verb, argv, CRON, SAVED) == ""


def test_a_downloaded_file_the_gate_cannot_look_at_is_refused(env, tmp_path, monkeypatch):
    monkeypatch.setattr(mp, "is_mail_file", lambda *a, **k: (_ for _ in ()).throw(ValueError("made up")))
    for tool, verb, argv in DOWNLOADS:
        for run in LANES:
            assert released(tmp_path, tool, verb, argv, run) == failed(run, "made up"), (tool, run)


def test_a_download_says_what_the_gate_needs_about_the_file(tmp_path, monkeypatch, capsys):
    """The type the message gave the file, and whether it is a file of a
    message that is itself attached, also when the file is found by name."""
    row = {"id": "ATT-1", "name": "plan.csv", "contentType": "text/csv", "inMessage": True}
    data = {"contentBytes": base64.b64encode(b"a,b").decode(), "@odata.type": "#microsoft.graph.fileAttachment"}
    monkeypatch.setattr(ga.graph, "get_attachments", lambda mid: [{**row, **data}])
    monkeypatch.setattr(ga.graph, "graph_get", lambda e, *a, **k: dict(data))
    args = type("A", (), {"message_id": "m1", "attachment_id": None, "name": "plan", "name_pattern": "plan",
                          "output": str(tmp_path / "f.csv")})()
    ga.cmd_download_attachment(args)
    said = json.loads(capsys.readouterr().out)
    assert (said["mime_type"], said["in_message"]) == ("text/csv", True)
