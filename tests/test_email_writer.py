"""email_writer: the switch, the body written to --out and recorded, the
fallbacks (NEED, empty, endpoint error, late, unreadable draft), the
thread and current-draft sections, the brief cap and the refused brief
paths. Nothing here reaches the network or the real private dir."""
import json
import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preprocessor"))
import draft_ab as ab  # noqa: E402
import email_writer as ew  # noqa: E402
import owner_trust  # noqa: E402
import remote_llm as rl  # noqa: E402
import resident_io  # noqa: E402

BRIEF = ("Recipient: pat@example.edu. Pat asks whether the slides are ready. "
         "Reply: yes, they go out tonight.")
DRAFT_HTML = ("<html><body><p>Hi Pat,</p><p>Yes, tomorrow.</p><p>Kit</p><hr>"
              "<div id=\"divRplyFwdMsg\">From: Pat<br>Are the slides ready?</div></body></html>")


def _cfg(drafting="remote"):
    return {"endpoint": "https://llm.example.edu/v1", "model": "m-1", "mail": "off",
            "scheduling": "off", "shadow_until": "2000-01-01", "drafting": drafting}


@pytest.fixture
def store(tmp_path, monkeypatch):
    d = tmp_path / "private"
    d.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(d))
    monkeypatch.setenv("EA_RUN_ID", "run-7")
    monkeypatch.setattr(rl, "_owner", lambda: True)
    monkeypatch.setattr(rl, "_breaker", lambda *a: None)
    monkeypatch.setattr(ab, "_style_profile", lambda addr: json.dumps({"found": True, "contact": addr}))
    monkeypatch.setattr(resident_io, "read_text", lambda p: None)
    owner_trust.write_owner_file(d / rl.CONFIG_FILE, json.dumps(_cfg()).encode(), mode=0o600)
    return d


@pytest.fixture
def work(tmp_path):
    w = tmp_path / "work"
    w.mkdir(mode=0o700)
    return w


def _brief(work, text=BRIEF):
    p = work / "brief.txt"
    p.write_text(text)
    os.chmod(p, 0o600)
    return p


def _chat(text, monkeypatch=None, delay=0.0):
    def fn(messages, **kw):
        fn.messages, fn.kw = messages, kw
        if delay:
            time.sleep(delay)
        if isinstance(text, Exception):
            raise text
        return {"content": text, "contents": [text], "latency_ms": 800}
    if monkeypatch is not None:
        monkeypatch.setattr(rl, "chat", fn)
    return fn


def _msg(name, addr, when, text, to=("kit@example.edu",)):
    return {"from": {"emailAddress": {"name": name, "address": addr}},
            "toRecipients": [{"emailAddress": {"address": a}} for a in to],
            "receivedDateTime": when,
            "body": {"contentType": "text", "content": text}}


class Graph:
    def __init__(self, thread=(), draft_html=DRAFT_HTML, fail=()):
        self.thread, self.draft_html, self.fail = list(thread), draft_html, set(fail)

    def get_conversation_messages(self, conversation_id, top=50, include_drafts=False):
        if "thread" in self.fail:
            raise RuntimeError("graph 503")
        return list(self.thread), False

    def get_message_full(self, mid):
        if "draft" in self.fail:
            raise RuntimeError("graph 404")
        return {"body": {"contentType": "HTML", "content": self.draft_html},
                "conversationId": "conv-from-draft"}


def _run(capsys, *argv):
    code = ew.main(["write", *map(str, argv)])
    cap = capsys.readouterr()
    return code, (json.loads(cap.out) if cap.out.strip() else None), cap.err


def test_switch_off_falls_back(store, work, capsys, monkeypatch):
    chat = _chat("Hi Pat,\n\nYes.\n\nKit", monkeypatch)
    out = work / "body.txt"
    for drafting in ("ab", "off"):
        owner_trust.write_owner_file(store / rl.CONFIG_FILE, json.dumps(_cfg(drafting)).encode(),
                                     mode=0o600)
        code, ans, _ = _run(capsys, "--to", "pat@example.edu", "--brief-file", _brief(work),
                            "--out", out)
        assert code == 4 and ans == {"status": "fallback", "reason": "writer off"}
    monkeypatch.setattr(rl, "_owner", lambda: False)          # the resident never writes
    code, ans, _ = _run(capsys, "--to", "pat@example.edu", "--brief-file", _brief(work),
                        "--out", out)
    assert code == 4 and ans["reason"] == "writer off"
    assert not out.exists() and not hasattr(chat, "messages")


def test_ok_writes_the_body_to_out_and_records_it(store, work, capsys, monkeypatch):
    chat = _chat("Hi Pat,\n\nYes — tonight.\n\nKit\n\n---\nNote: attach the PDF.", monkeypatch)
    out = work / "body.txt"
    code, ans, err = _run(capsys, "--to", "Pat@Example.edu", "--brief-file", _brief(work),
                          "--out", out)
    assert code == 0, err
    body = out.read_text()
    assert body.startswith("Hi Pat,") and body.endswith("Kit")
    assert "—" not in body and "attach the PDF" not in body
    assert ans == {"status": "ok", "writer": "remote", "out": str(out), "words": len(body.split()),
                   "notes": "---\nNote: attach the PDF.", "body": body}
    assert chat.kw["purpose"] == "draft-writer" and 5 <= chat.kw["timeout"] <= 90
    system, user = chat.messages[0]["content"], chat.messages[1]["content"]
    assert '"contact": "pat@example.edu"' in system and user.startswith(BRIEF)
    assert "=== The thread" not in user and "=== The current draft" not in user
    rec = rl.read(ew.STORE)[-1]
    assert rec["status"] == "ok" and rec["run_id"] == "run-7"
    assert rec["recipient_domain"] == "example.edu" and rec["body"] == body
    assert rec["notes"] == ans["notes"] and rec["latency_ms"] == 800
    assert rec["conversation_id"] == "" and rec["draft_id"] == ""
    got = ew.recent_bodies("2000-01-01T00:00:00Z")
    assert [r["body"] for r in got] == [body] and got[0]["run_id"] == "run-7"
    assert ew.recent_bodies("2999-01-01T00:00:00+00:00") == []


def test_need_falls_back_with_the_question(store, work, capsys, monkeypatch):
    _chat("NEED: the date of the talk", monkeypatch)
    out = work / "body.txt"
    code, ans, _ = _run(capsys, "--to", "pat@example.edu", "--brief-file", _brief(work),
                        "--out", out)
    assert code == 4 and ans["status"] == "fallback" and ans["need"] == "the date of the talk"
    assert not out.exists()
    rec = rl.read(ew.STORE)[-1]
    assert rec["status"] == "need" and rec["body"] == "" and rec["need"] == "the date of the talk"
    assert ew.recent_bodies("2000-01-01T00:00:00Z") == []


@pytest.mark.parametrize("answer, status", [
    ("", "empty"),
    (rl.RemoteLLMError("request failed: timed out"), "timeout"),
    (rl.RemoteLLMError("HTTP 502: bad gateway"), "error"),
])
def test_unusable_answers_fall_back(store, work, answer, status):
    out = work / "body.txt"
    ans, code = ew.write("pat@example.edu", BRIEF, str(out), chat=_chat(answer))
    assert code == 4 and ans["status"] == "fallback" and "need" not in ans
    assert not out.exists()
    assert rl.read(ew.STORE)[-1]["status"] == status


def test_late_answer_falls_back_within_the_budget(store, work):
    out = work / "body.txt"
    t0 = time.monotonic()
    ans, code = ew.write("pat@example.edu", BRIEF, str(out), budget=1,
                         chat=_chat("Hi Pat,\n\nYes.\n\nKit", delay=5))
    assert time.monotonic() - t0 < 4
    assert code == 4 and ans["reason"].startswith("late")
    assert rl.read(ew.STORE)[-1]["status"] == "timeout" and not out.exists()


def test_thread_and_current_draft_sections(store, work, capsys, monkeypatch):
    thread = [
        _msg("Kit Calloway", "kit@example.edu", "2026-10-07T09:00:00Z",
             "Slides by Friday?", to=("pat@example.edu",)),
        _msg("Pat Lee", "pat@example.edu", "2026-10-08T14:03:00Z",
             "Are the slides ready?\n\nFrom: Kit Calloway\nSlides by Friday?"),
    ]
    monkeypatch.setitem(sys.modules, "graph_client", Graph(thread=thread))
    chat = _chat("Hi Pat,\n\nYes, tonight.\n\nKit", monkeypatch)
    code, ans, err = _run(capsys, "--to", "pat@example.edu", "--brief-file", _brief(work),
                          "--out", work / "body.txt", "--conversation-id", "conv-1",
                          "--draft-id", "draft-9")
    assert code == 0, err
    user = chat.messages[1]["content"]
    assert user.startswith(BRIEF)
    t = user.index("=== The thread (oldest first) ===")
    d = user.index("=== The current draft. Revise it as the request says; keep what the "
                   "request does not change. ===")
    assert t < d
    section = user[t:d]
    assert section.index("Slides by Friday?") < section.index("Are the slides ready?")
    assert "From: Pat Lee <pat@example.edu>" in section and section.count("Slides by Friday?") == 1
    assert user[d:].endswith("Hi Pat,\nYes, tomorrow.\nKit")      # the quoted thread cut
    rec = rl.read(ew.STORE)[-1]
    assert rec["conversation_id"] == "conv-1" and rec["draft_id"] == "draft-9"
    assert rec["thread_messages"] == 2


def test_thread_keeps_the_last_messages_within_the_cap(store):
    thread = [_msg("Pat Lee", "pat@example.edu", f"2026-10-0{i}T10:00:00Z", f"M{i} " + "x" * 3800)
              for i in range(1, 9)]
    text, shown = ew.thread_text("conv-1", graph=Graph(thread=thread))
    assert shown == 3 and len(text) <= ew.THREAD_CHARS
    assert text.index("M6 ") < text.index("M7 ") < text.index("M8 ") and "M5 " not in text
    big = [_msg("Pat Lee", "pat@example.edu", "2026-10-08T10:00:00Z", "y" * 30000)]
    text, shown = ew.thread_text("conv-1", graph=Graph(thread=big))
    assert shown == 1 and text.count("y") == ew.MESSAGE_CHARS


def test_draft_id_takes_the_drafts_conversation_and_a_dead_draft_falls_back(store, work):
    chat = _chat("Hi Pat,\n\nYes.\n\nKit")
    ans, code = ew.write("pat@example.edu", BRIEF, str(work / "a.txt"), draft_id="d1",
                         graph=Graph(), chat=chat)
    assert code == 0 and rl.read(ew.STORE)[-1]["conversation_id"] == "conv-from-draft"
    ans, code = ew.write("pat@example.edu", BRIEF, str(work / "b.txt"), draft_id="d2",
                         graph=Graph(fail={"draft"}), chat=chat)
    assert code == 4 and ans["reason"].startswith("draft unreadable")
    assert not (work / "b.txt").exists()


def test_an_unreadable_thread_still_writes(store, work):
    ans, code = ew.write("pat@example.edu", BRIEF, str(work / "a.txt"), conversation_id="c1",
                         graph=Graph(fail={"thread"}), chat=_chat("Hi Pat,\n\nYes.\n\nKit"))
    assert code == 0 and rl.read(ew.STORE)[-1]["thread_error"] == "graph 503"


def test_the_brief_is_capped(store, work, capsys, monkeypatch):
    chat = _chat("Hi Pat,\n\nYes.\n\nKit", monkeypatch)
    brief = _brief(work, "A" * ew.BRIEF_CHARS + "B" * 10_000)
    code, _, _ = _run(capsys, "--to", "pat@example.edu", "--brief-file", brief,
                      "--out", work / "body.txt")
    assert code == 0
    user = chat.messages[1]["content"]
    assert user.startswith("A" * ew.BRIEF_CHARS) and "B" not in user
    assert len(rl.read(ew.STORE)[-1]["brief"]) == 20_000


def test_bad_arguments_are_refused(store, work, tmp_path, capsys, monkeypatch):
    chat = _chat("Hi Pat,\n\nYes.\n\nKit", monkeypatch)
    out = work / "body.txt"
    code, ans, err = _run(capsys, "--to", "not-an-address", "--brief-file", _brief(work),
                          "--out", out)
    assert code == 2 and ans is None and json.loads(err)["status"] == "error"
    link = work / "link.txt"
    link.symlink_to(_brief(work))
    code, _, err = _run(capsys, "--to", "pat@example.edu", "--brief-file", link, "--out", out)
    assert code == 2 and "symlink" in json.loads(err)["message"]     # never followed
    code, _, err = _run(capsys, "--to", "pat@example.edu", "--brief-file", _brief(work, "  \n"),
                        "--out", out)
    assert code == 2 and "empty" in json.loads(err)["message"]
    assert not out.exists() and not hasattr(chat, "messages") and rl.read(ew.STORE) == []


def test_a_resident_run_falls_back_before_it_reads_the_brief(store, tmp_path, capsys, monkeypatch):
    # An install without mail mediation: ea-bot runs the CLI itself and
    # writes its brief in its own state directory, which is group-writable.
    chat = _chat("Hi Pat,\n\nYes.\n\nKit", monkeypatch)
    state = tmp_path / "state"
    state.mkdir()
    os.chmod(state, 0o2775)
    brief = state / "pat-brief.txt"
    brief.write_text(BRIEF)
    out = state / "reply-body.txt"
    monkeypatch.setattr(ew, "read_brief", lambda path: pytest.fail("brief read"))
    monkeypatch.setattr(rl, "_owner", lambda: False)
    code, ans, _ = _run(capsys, "--to", "pat@example.edu", "--brief-file", brief, "--out", out)
    assert code == 4 and ans == {"status": "fallback", "reason": "writer off"}
    assert not out.exists() and not hasattr(chat, "messages")
    code, _, err = _run(capsys, "--to", "not-an-address", "--brief-file", brief, "--out", out)
    assert code == 2 and json.loads(err)["status"] == "error"


def test_finish_body_kinds():
    assert ab.finish_body("NEED: the date")[1]["kind"] == "need"
    assert ab.finish_body("  ")[1]["kind"] == "empty"
    body, meta = ab.finish_body("Hi Pat,\n\nYes — tonight.\n\nKit")
    assert body == "Hi Pat,\n\nYes, tonight.\n\nKit" and "kind" not in meta


def test_each_brief_sent_is_recorded_owner_side(store, work, capsys, monkeypatch):
    import outbound_log
    monkeypatch.setattr(outbound_log._owner_trust, "is_owner_process", lambda: True)
    chat = _chat("Hi Pat,\n\nYes.\n\nKit", monkeypatch)
    brief = BRIEF + " " + "x" * 300
    code, _, _ = _run(capsys, "--to", "pat@example.edu", "--brief-file", _brief(work, brief),
                      "--out", work / "body.txt", "--conversation-id", "")
    assert code == 0
    log = store / "logs" / outbound_log.OWNER_LOG_NAME
    rec = json.loads(log.read_text().splitlines()[-1])
    assert rec["event"] == "remote_brief" and rec["source"] == "email_writer"
    assert rec["host"] == "llm.example.edu" and rec["run_id"] == "run-7"
    assert rec["brief_chars"] == len(brief) and rec["brief_head"] == brief[:200]
    assert rec["brief_sha256"] == __import__("hashlib").sha256(brief.encode()).hexdigest()
    sent = sum(len(m["content"]) for m in chat.messages)
    assert rec["sent_chars"] == sent and sent > len(brief)
    assert "body" not in rec and (log.stat().st_mode & 0o777) == 0o600
    # the writer off sends nothing and records nothing
    owner_trust.write_owner_file(store / rl.CONFIG_FILE, json.dumps(_cfg("off")).encode(),
                                 mode=0o600)
    _run(capsys, "--to", "pat@example.edu", "--brief-file", _brief(work), "--out", work / "b2.txt")
    assert len(log.read_text().splitlines()) == 1


# ── the brief's KNOW part ─────────────────────────────────────────────

KNOW_BRIEF = (
    "Recipient: pat@example.edu.\n"
    "SAY: Ask Pat whether the field team can build the sensor mount and "
    "join two week-long site visits in March.\n"
    "KNOW: The prototype has not been tested outdoors yet. The core work needs no "
    "aircraft support. Funding is expected but not awarded.")
LEAKY = ("Hi Pat,\n\nCould your field team build the sensor mount and join two "
         "week-long site visits in March? The prototype has not been tested outdoors "
         "yet. The core work needs no aircraft support. If you want to fly something "
         "anyway, that is fine with me.\n\nKit")
CLEAN = ("Hi Pat,\n\nCould your field team build the sensor mount and join two "
         "week-long site visits in March?\n\nKit")


def test_brief_parts_split_say_from_know():
    say, know = ew.brief_parts(KNOW_BRIEF)
    assert "sensor mount" in say and "outdoors" not in say
    assert know == ["The prototype has not been tested outdoors yet.",
                    "The core work needs no aircraft support.",
                    "Funding is expected but not awarded."]
    assert ew.brief_parts(BRIEF) == (BRIEF, [])


def test_know_leaks_find_restated_lines_only():
    assert ew.know_leaks(KNOW_BRIEF, LEAKY) == [
        "The prototype has not been tested outdoors yet.",
        "The core work needs no aircraft support."]
    assert ew.know_leaks(KNOW_BRIEF, CLEAN) == []
    # A brief with no KNOW part has nothing to leak.
    assert ew.know_leaks(BRIEF, LEAKY) == []
    # A fact the SAY part carries too may be said.
    both = KNOW_BRIEF.replace("in March.", "in March. The core work needs no aircraft support.")
    assert ew.know_leaks(both, LEAKY) == ["The prototype has not been tested outdoors yet."]


def test_cut_sentences_keeps_paragraphs():
    out = ew.cut_sentences(LEAKY, ew.know_leaks(KNOW_BRIEF, LEAKY))
    assert out.startswith("Hi Pat,\n\nCould your field team") and out.endswith("\n\nKit")
    assert "outdoors" not in out and "aircraft" not in out and "  " not in out


def _chats(*answers):
    def fn(messages, **kw):
        fn.calls.append(messages)
        text = answers[min(len(fn.calls), len(answers)) - 1]
        return {"content": text, "contents": [text], "latency_ms": 500}
    fn.calls = []
    return fn


def test_a_know_leak_gets_one_revision(store, work):
    out = work / "body.txt"
    chat = _chats(LEAKY, CLEAN)
    ans, code = ew.write("pat@example.edu", KNOW_BRIEF, str(out), chat=chat)
    assert code == 0 and out.read_text() == CLEAN
    assert len(chat.calls) == 2
    ask = chat.calls[1][-1]["content"]
    assert chat.calls[1][-2] == {"role": "assistant", "content": LEAKY}
    assert "- The core work needs no aircraft support." in ask
    rec = rl.read(ew.STORE)[-1]
    assert rec["know_fix"] == "revised" and len(rec["know_leaks"]) == 2


def test_a_leak_the_revision_keeps_is_cut(store, work):
    out = work / "body.txt"
    chat = _chats(LEAKY, LEAKY)
    ans, code = ew.write("pat@example.edu", KNOW_BRIEF, str(out), chat=chat)
    body = out.read_text()
    assert code == 0 and "outdoors" not in body and "aircraft" not in body
    assert rl.read(ew.STORE)[-1]["know_fix"] == "cut"


def test_no_time_for_a_revision_cuts_at_once(store, work, monkeypatch):
    monkeypatch.setattr(ew, "FIX_MIN_S", 10_000)
    out = work / "body.txt"
    chat = _chats(LEAKY, CLEAN)
    ans, code = ew.write("pat@example.edu", KNOW_BRIEF, str(out), chat=chat)
    assert code == 0 and len(chat.calls) == 1 and "aircraft" not in out.read_text()


def test_a_clean_body_makes_one_call(store, work):
    chat = _chats(CLEAN)
    ans, code = ew.write("pat@example.edu", KNOW_BRIEF, str(work / "b.txt"), chat=chat)
    assert code == 0 and len(chat.calls) == 1
    assert "know_fix" not in rl.read(ew.STORE)[-1]


# ── what the owner already said in another thread (issue #690) ────────
#
# Pat asks for a decision on conv-budget; later the owner settles it in a
# message to Pat and Sam on conv-plan. The row on conv-budget carries the
# `elsewhere` record (ledger.wrote_elsewhere). Made-up people and words.

OWNER = "kit@example.edu"
PAT, SAM = "pat@example.edu", "sam@example.org"
ASK_AT, SAID_AT = "2026-03-10T21:32:00Z", "2026-03-11T04:04:00Z"
SETTLED = ("Hi Pat and Sam,\n\nThe revised estimate of forty thousand looks right to me. "
           "The second grant pays for the field season.\n\nKit")
SAID_BRIEF = ("Recipient: pat@example.edu.\nSAY: Correct the start date field to June 3.\n"
              "KNOW: the start date in the form is wrong.")
REPEATS = ("Hi Pat,\n\nThe start date should be June 3. The second grant pays for the "
           "field season.\n\nKit")
NEW_ONLY = "Hi Pat,\n\nThe start date should be June 3.\n\nKit"


def _said_msg(mid, conv, sender, when, text, to=(PAT,), cc=()):
    return {"id": mid, "conversationId": conv, "isDraft": False, "subject": "Budget",
            "from": {"emailAddress": {"address": sender}},
            "toRecipients": [{"emailAddress": {"address": a}} for a in to],
            "ccRecipients": [{"emailAddress": {"address": a}} for a in cc],
            "receivedDateTime": when, "sentDateTime": when,
            "body": {"contentType": "text", "content": text}}


class Mailbox:
    """The mailbox the writer reads, thread by thread, with every read
    recorded."""

    def __init__(self, threads):
        self.threads, self.reads = threads, []

    def get_conversation_messages(self, conversation_id, top=50, include_drafts=False):
        self.reads.append(conversation_id)
        return list(self.threads.get(conversation_id, [])), False

    def get_message_full(self, mid):
        return {}


def _said_threads():
    return {
        "conv-budget": [_said_msg("m-a", "conv-budget", PAT, ASK_AT,
                                  "Here are the revised numbers. Which grant pays?", to=(OWNER,))],
        "conv-plan": [
            _said_msg("m-old", "conv-plan", OWNER, "2026-03-09T10:00:00Z",
                      "Before the ask: an older note on the plan for the spring workshop."),
            _said_msg("m-other", "conv-plan", OWNER, "2026-03-11T05:00:00Z",
                      "A later note to someone else about the shared lab calendar.",
                      to=("lee@example.net",)),
            _said_msg("m-said", "conv-plan", OWNER, SAID_AT, SETTLED, to=(PAT,), cc=(SAM,))]}


def _said_row(**over):
    row = {"id": "response-budget", "type": "response_needed", "status": "open",
           "from_email": PAT, "conversation_id": "conv-budget", "source_message_id": "m-a",
           "date_identified": ASK_AT,
           "thread_brief": {"needs_reply": True, "user_replied_after_latest": False,
                            "last_inbound": ASK_AT, "messages": [
                                {"id": "m-a", "from": PAT, "own": False, "received": ASK_AT}]},
           "elsewhere": {"asof": ASK_AT, "first": SAID_AT, "at": SAID_AT, "count": 1,
                         "conversation_ids": ["conv-plan"], "last": {"conv-plan": SAID_AT}}}
    row.update(over)
    return row


@pytest.fixture
def said_rows(monkeypatch):
    import institution
    import ledger
    rows = {"response-budget": _said_row()}
    monkeypatch.setattr(ledger, "get_entry", lambda lid, db_path=None: rows.get(lid))
    monkeypatch.setattr(institution, "owner_addresses", lambda prof=None: {OWNER})
    return rows


def test_the_writer_gets_what_he_already_said_in_the_other_thread(store, work, said_rows):
    box = Mailbox(_said_threads())
    chat = _chats(NEW_ONLY)
    ans, code = ew.write(PAT, SAID_BRIEF, str(work / "b.txt"), conversation_id="conv-budget",
                         graph=box, chat=chat, ledger_ids=["response-budget"])
    assert code == 0 and (work / "b.txt").read_text() == NEW_ONLY
    user = chat.calls[0][-1]["content"]
    head = user.index(ew.SAID_HEAD)
    assert "say none of it again; write only what is new" in ew.SAID_HEAD
    assert user.index("=== The thread (oldest first) ===") < head
    section = user[head:]
    # His message after their ask, to these people; not one from before
    # the ask, and not one to someone else.
    assert "The second grant pays for the field season." in section
    assert "older note" not in section and "lab calendar" not in section
    assert box.reads == ["conv-budget", "conv-plan"]
    rec = rl.read(ew.STORE)[-1]
    assert rec["elsewhere_threads"] == 1 and rec["elsewhere_read"] == 1
    assert "said_leaks" not in rec and len(chat.calls) == 1


def test_a_body_that_repeats_his_other_message_gets_the_know_revision(store, work, said_rows):
    chat = _chats(REPEATS, NEW_ONLY)
    ans, code = ew.write(PAT, SAID_BRIEF, str(work / "b.txt"), conversation_id="conv-budget",
                         graph=Mailbox(_said_threads()), chat=chat, ledger_ids=["response-budget"])
    assert code == 0 and (work / "b.txt").read_text() == NEW_ONLY
    ask = chat.calls[1][-1]["content"]
    assert ask.startswith("These sentences repeat what the owner already wrote to them in another thread:")
    assert "- The second grant pays for the field season." in ask
    rec = rl.read(ew.STORE)[-1]
    assert rec["know_fix"] == "revised" and rec["said_leaks"] == 1
    # The SAY part may carry the point again on purpose.
    again = SAID_BRIEF.replace("June 3.", "June 3. Say again that the second grant pays for the field season.")
    chat = _chats(REPEATS)
    ew.write(PAT, again, str(work / "b2.txt"), conversation_id="conv-budget",
             graph=Mailbox(_said_threads()), chat=chat, ledger_ids=["response-budget"])
    assert len(chat.calls) == 1


def test_a_greeting_or_sign_off_is_no_point_he_made():
    assert ew.said_lines("Hi Pat and Sam,\n\nThanks so much!\n\nKit") == []
    assert ew.said_lines(SETTLED) == ["The revised estimate of forty thousand looks right to me.",
                                      "The second grant pays for the field season."]


def test_no_record_reads_no_other_thread(store, work, said_rows):
    said_rows["response-budget"] = _said_row(elsewhere=None)
    box = Mailbox(_said_threads())
    chat = _chats(NEW_ONLY)
    ew.write(PAT, SAID_BRIEF, str(work / "b.txt"), conversation_id="conv-budget", graph=box,
             chat=chat, ledger_ids=["response-budget"])
    assert box.reads == ["conv-budget"] and ew.SAID_HEAD not in chat.calls[0][-1]["content"]
    rec = rl.read(ew.STORE)[-1]
    assert "elsewhere_read" not in rec and "elsewhere_threads" not in rec
    # Nor does a run that names no row.
    box = Mailbox(_said_threads())
    ew.write(PAT, SAID_BRIEF, str(work / "b.txt"), conversation_id="conv-budget", graph=box,
             chat=_chats(NEW_ONLY))
    assert box.reads == ["conv-budget"]


def test_an_id_from_the_row_that_is_no_plain_mail_id_is_never_read(store, work, said_rows):
    said_rows["response-budget"] = _said_row(elsewhere=dict(
        _said_row()["elsewhere"], conversation_ids=["../me/messages", "conv-budget", "conv-plan"]))
    box = Mailbox(_said_threads())
    ew.write(PAT, SAID_BRIEF, str(work / "b.txt"), conversation_id="conv-budget", graph=box,
             chat=_chats(NEW_ONLY), ledger_ids=["response-budget"])
    # Never the draft's own thread twice, never a path.
    assert box.reads == ["conv-budget", "conv-plan"]


class _Keep:
    """The keep decision: anything on conv-kept is kept on the machine."""
    ok, ctx = True, {"user": [OWNER]}

    def message(self, msg):
        return "local" if msg.get("conversationId") == "conv-kept" else "full"

    def contact(self, addr):
        return "full"


def test_a_body_for_a_hosted_lane_gets_only_what_the_keep_decision_leaves_at_full(store, work, said_rows):
    said_rows["response-budget"] = _said_row(elsewhere=dict(
        _said_row()["elsewhere"], conversation_ids=["conv-plan", "conv-kept"],
        last={"conv-plan": SAID_AT, "conv-kept": SAID_AT}))
    threads = _said_threads()
    threads["conv-kept"] = [_said_msg("m-kept", "conv-kept", OWNER, SAID_AT,
                                      "The kept matter of the private appeal is settled now.")]
    route = ew.Route(to=PAT, message_id="m-a", ledger_ids=["response-budget"], active=True,
                     owner_full=False, keep=_Keep(), runner=lambda *a: pytest.fail("draft made"))
    chat = _chats(NEW_ONLY)
    ans, code = ew.write(PAT, SAID_BRIEF, str(work / "b.txt"), conversation_id="conv-budget",
                         graph=Mailbox(threads), chat=chat, route=route)
    assert code == 0 and ans["body"] == NEW_ONLY and route.level == "full"
    user = chat.calls[0][-1]["content"]
    assert "second grant" in user and "private appeal" not in user
    rec = rl.read(ew.STORE)[-1]
    assert rec["elsewhere_read"] == 1 and rec["elsewhere_kept_out"] == 1
    # A body that stays on the owner's side may read it all.
    route = ew.Route(to=PAT, message_id="m-a", ledger_ids=["response-budget"], active=True,
                     owner_full=True, keep=_Keep())
    chat = _chats(NEW_ONLY)
    ew.write(PAT, SAID_BRIEF, str(work / "b.txt"), conversation_id="conv-budget",
             graph=Mailbox(threads), chat=chat, route=route)
    assert "private appeal" in chat.calls[0][-1]["content"]


# ── the user's own emails ─────────────────────────────────────────────

def _switch(store, value):
    cfg = {**_cfg(), "voice_examples": value}
    owner_trust.write_owner_file(store / rl.CONFIG_FILE, json.dumps(cfg).encode(), mode=0o600)


FOUND = [{"id": "AAMk-example-0001", "conversation_id": "c1", "sent_at": "2024-03-01T10:00:00Z",
          "subject": "s", "text": "Hi Pat, sounds good! I'll bring the slides. Kit", "words": 9,
          "recipients": ["pat@example.edu"], "score": 0.81}]


def test_examples_are_off_by_default(store, work, monkeypatch):
    import sent_index
    monkeypatch.setattr(sent_index, "examples", lambda *a, **k: pytest.fail("looked up"))
    chat = _chats(CLEAN)
    ans, code = ew.write("pat@example.edu", BRIEF, str(work / "b.txt"), chat=chat)
    assert code == 0 and "The user's own emails" not in chat.calls[0][0]["content"]
    assert "examples" not in rl.read(ew.STORE)[-1]


def test_examples_on_put_the_users_emails_in_the_instructions(store, work, monkeypatch):
    import sent_index
    _switch(store, "on")
    seen = {}

    def examples(say, to, **kw):
        seen.update(say=say, to=to, **kw)
        return FOUND
    monkeypatch.setattr(sent_index, "examples", examples)
    monkeypatch.setattr(ab, "_style_profile", lambda addr: json.dumps(
        {"found": True, "contact": addr, "recent_examples": [{"snippet": "SAMPLE-FROM-PROFILE"}]}))
    chat = _chats(CLEAN)
    ans, code = ew.write("pat@example.edu", KNOW_BRIEF, str(work / "b.txt"), chat=chat,
                         conversation_id="", graph=None)
    assert "SAMPLE-FROM-PROFILE" not in chat.calls[0][0]["content"]
    system = chat.calls[0][0]["content"]
    assert code == 0 and "=== The user's own emails" in system and "I'll bring the slides" in system
    assert "Across these 1 emails" in system
    # The profile keeps its numbers, not its own samples.
    assert '"contact": "pat@example.edu"' in system
    # Matched on what the email says, not on the limits behind it.
    assert "sensor mount" in seen["say"] and "outdoors" not in seen["say"]
    assert seen["to"] == "pat@example.edu"
    rec = rl.read(ew.STORE)[-1]
    assert rec["examples"] == [{"id": FOUND[0]["id"][-16:], "sent_at": "2024-03-01T10:00:00Z",
                                "score": 0.81, "same_recipient": True}]


def test_a_failed_lookup_still_writes(store, work, monkeypatch):
    import sent_index
    _switch(store, "on")

    def down(*a, **k):
        raise sent_index.EmbedError("connection refused")
    monkeypatch.setattr(sent_index, "examples", down)
    chat = _chats(CLEAN)
    ans, code = ew.write("pat@example.edu", BRIEF, str(work / "b.txt"), chat=chat)
    assert code == 0 and "The user's own emails" not in chat.calls[0][0]["content"]
    assert "connection refused" in rl.read(ew.STORE)[-1]["examples_error"]


def test_the_switch_is_registered():
    assert rl.SWITCHES["voice_examples"] == ("off", "on")



# ── decoding ──────────────────────────────────────────────────────────

def _sampling(store, value):
    cfg = {**_cfg(), "writer_sampling": value}
    owner_trust.write_owner_file(store / rl.CONFIG_FILE, json.dumps(cfg).encode(), mode=0o600)


def _kw_chats(*answers):
    def fn(messages, **kw):
        fn.kws.append(kw)
        text = answers[min(len(fn.kws), len(answers)) - 1]
        return {"content": text, "contents": [text], "latency_ms": 5}
    fn.kws = []
    return fn


def test_greedy_by_default(store, work):
    chat = _kw_chats(CLEAN)
    ew.write("pat@example.edu", BRIEF, str(work / "b.txt"), chat=chat)
    assert "temperature" not in chat.kws[0] and "sampling" not in rl.read(ew.STORE)[-1]


def test_warm_samples_the_draft_and_keeps_the_know_revision_greedy(store, work):
    _sampling(store, "warm")
    chat = _kw_chats(LEAKY, CLEAN)
    ans, code = ew.write("pat@example.edu", KNOW_BRIEF, str(work / "b.txt"), chat=chat)
    assert code == 0 and len(chat.kws) == 2
    assert chat.kws[0]["temperature"] == 0.7 and chat.kws[0]["sampling"]["top_p"] == 0.8
    assert "temperature" not in chat.kws[1]
    assert rl.read(ew.STORE)[-1]["sampling"] == "warm"


def test_the_sampling_switch_takes_its_presets_only(store):
    assert rl.SWITCHES["writer_sampling"] == ("off", "warm", "hot")
    _sampling(store, "scorching")
    assert ew.writer_sampling() is None
    _sampling(store, "hot")
    assert ew.writer_sampling()["temperature"] == 1.0


def test_a_sampled_need_gets_one_greedy_retry(store, work):
    _sampling(store, "hot")
    chat = _kw_chats("NEED: the date", CLEAN)
    ans, code = ew.write("pat@example.edu", BRIEF, str(work / "b.txt"), chat=chat)
    assert code == 0 and (work / "b.txt").read_text() == CLEAN
    assert chat.kws[0]["temperature"] == 1.0 and "temperature" not in chat.kws[1]
    assert rl.read(ew.STORE)[-1]["greedy_retry"] == "need"


def test_a_need_the_greedy_retry_repeats_falls_back(store, work):
    _sampling(store, "warm")
    chat = _kw_chats("NEED: the date", "NEED: the date")
    ans, code = ew.write("pat@example.edu", BRIEF, str(work / "b.txt"), chat=chat)
    assert code == 4 and ans["need"] == "the date" and len(chat.kws) == 2


def test_a_greedy_need_is_not_retried(store, work):
    chat = _kw_chats("NEED: the date", CLEAN)
    ans, code = ew.write("pat@example.edu", BRIEF, str(work / "b.txt"), chat=chat)
    assert code == 4 and len(chat.kws) == 1


def test_unsourced_numbers():
    assert ew.unsourced_numbers("See you at 3:30 on the 9th, room 214.", "meet 3:30, 9th") == ["214"]
    assert ew.unsourced_numbers("Two weeks, then 5 more.", "") == ["5"]
    assert ew.unsourced_numbers("No numbers here.", "") == []


def test_a_sampled_draft_with_a_number_no_source_gave_is_redone_greedily(store, work):
    _sampling(store, "hot")
    invented = "Hi Pat,\n\nYes, they go out tonight to all 12 reviewers!\n\nKit"
    chat = _kw_chats(invented, CLEAN)
    ans, code = ew.write("pat@example.edu", BRIEF, str(work / "b.txt"), chat=chat)
    assert code == 0 and (work / "b.txt").read_text() == CLEAN
    assert "temperature" not in chat.kws[1]
    assert rl.read(ew.STORE)[-1]["greedy_retry"] == "number"


def test_a_sampled_draft_with_sourced_numbers_stands(store, work):
    _sampling(store, "hot")
    brief = BRIEF + " The slides have 12 pages."
    body = "Hi Pat,\n\nYes! All 12 pages go out tonight.\n\nKit"
    chat = _kw_chats(body)
    ans, code = ew.write("pat@example.edu", brief, str(work / "b.txt"), chat=chat)
    assert code == 0 and (work / "b.txt").read_text() == body and len(chat.kws) == 1


# ── the owner's drafting rules ────────────────────────────────────────

def _rules_store():
    import preferences
    d = preferences._empty()
    preferences.add_rule(d, kind="avoid", scopes=["drafting"], text="Never open with Hope you are well.",
                         quote="no hope-you-are-well openers", rule_id="no-hope-opener", date_str="2026-11-01")
    preferences.add_rule(d, kind="fact", scopes=["*"], text="Signs as Kit.", rule_id="signs-kit",
                         date_str="2026-11-01")
    preferences.add_rule(d, kind="avoid", scopes=["briefing"], text="Skip seminar mail.", rule_id="skip-seminars",
                         date_str="2026-11-01")
    d["rules"].append({"id": "legacy-keep", "kind": "instruction", "scopes": ["privacy", "drafting"],
                       "text": "Keep a person's mail on the machine.", "status": "active",
                       "privacy": {"match": "person", "value": "pat@example.edu", "level": "local"}})
    preferences.add_calibration(d, scope="drafting", note="The reply to a kept thread landed well.")
    return d


def test_the_writer_follows_the_owners_drafting_rules_and_only_his_words(store, work, monkeypatch):
    import preferences
    data = _rules_store()
    monkeypatch.setattr(preferences, "load", lambda path=None: data)
    chat = _chats(CLEAN)
    ans, code = ew.write("pat@example.edu", BRIEF, str(work / "b.txt"), chat=chat)
    system = chat.calls[0][0]["content"]
    assert code == 0 and "## User rules (scopes: drafting)" in system
    assert "Never open with Hope you are well." in system and "Signs as Kit." in system
    # not another scope's rule, a privacy rule, or a lane's calibration note
    assert "Skip seminar mail." not in system and "Keep a person's mail" not in system
    assert "kept thread" not in system and "Calibration" not in system
    assert rl.read(ew.STORE)[-1]["rules_chars"] == len(ew.drafting_rules())


def test_the_writers_rules_are_bounded_and_an_unreadable_store_writes_without_them(store, work, monkeypatch):
    import preferences
    data = preferences._empty()
    for n in range(200):
        preferences.add_rule(data, kind="avoid", scopes=["drafting"], text=f"Rule number {n} about tone.",
                             rule_id=f"tone-{n}", date_str="2026-11-01")
    monkeypatch.setattr(preferences, "load", lambda path=None: data)
    got = ew.drafting_rules()
    assert len(got) <= ew.RULES_CHARS and got.rstrip().endswith("more not shown here)")

    def broken(path=None):
        raise OSError("unreadable")
    monkeypatch.setattr(preferences, "load", broken)
    chat = _chats(CLEAN)
    ans, code = ew.write("pat@example.edu", BRIEF, str(work / "b.txt"), chat=chat)
    assert code == 0 and "User rules" not in chat.calls[0][0]["content"]
    assert "rules_chars" not in rl.read(ew.STORE)[-1]
