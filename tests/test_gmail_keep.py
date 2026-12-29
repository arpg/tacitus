"""The keep rules on Gmail reads (mail_privacy.gmail_read, release_filter,
release_precheck): every mediated Gmail read is named, a kept Gmail
message comes back as the keep view an Outlook message gets, a cron lane
loses or is refused what is kept on the machine, the files of kept mail
stay with the mail, and ordinary Gmail mail comes back as the Gmail verb
printed it. Made-up people and domains only; nothing reaches the network,
the local model or the real private dir."""
import ast
import base64
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preprocessor"))
import item_context  # noqa: E402
import owner_trust  # noqa: E402
import remote_llm as rl  # noqa: E402
import mail_mediation as M  # noqa: E402
import mail_privacy as mp  # noqa: E402
import mail_gate as mg  # noqa: E402
import preferences as prefs  # noqa: E402
import privacy_rules as pr  # noqa: E402

NOW = datetime(2026, 11, 3, 18, 0, tzinfo=timezone.utc)
ME = "owner@example.edu"
KEPT = "lee.rowan@base.example.mil"           # on the keep list (the domain)
FACTS = "pat@partner.example.org"             # a rule of the owner's: facts only
PLAIN = "kim@partner.example.org"
RAW = "RAW TEXT 555-0100"
HTML = "<p>RAW HTML 555-0100</p>"
DATE = "Tue, 03 Nov 2026 18:00:00 +0000"
CHAT, CRON = "1a2b-c3d4", "cron-morning-1"
OWN_ACCOUNT = "owner.home@mail.example.com"


def _write_cfg(d, **over):
    cfg = {"endpoint": "https://llm.example.edu/v1", "model": "m-1", "mail": "enforce",
           "scheduling": "off", "shadow_until": "2099-01-01",
           "keep_from_frontier": {"domains": ["mil"], "addresses": [], "admissions": True}}
    cfg.update(over)
    owner_trust.write_owner_file(d / rl.CONFIG_FILE, json.dumps(cfg).encode(), mode=0o600)
    mp._INDEX_CACHE.update(mtime=None, index=None)
    pr.reset()


@pytest.fixture
def env(tmp_path, monkeypatch):
    d = tmp_path / "private"
    d.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(d))
    ea = tmp_path / "ea"
    (ea / "config").mkdir(parents=True)
    (ea / "state").mkdir()
    (ea / "config" / "user-profile.json").write_text(json.dumps({"email": ME}))
    monkeypatch.setenv("EA_DIR", str(ea))
    monkeypatch.setattr(prefs, "PREFS_FILE", ea / "config" / "preferences.json")
    monkeypatch.setattr(rl, "_owner", lambda: True)
    monkeypatch.setattr(rl, "_breaker", lambda *a: None)
    monkeypatch.setattr(mp, "_user_addresses", lambda: {ME})
    monkeypatch.setattr(mg, "_list_senders", lambda: set())

    def no_model(*a, **k):
        # An Outlook read of a message with no record asks the local model
        # for one and stores it; here that call does nothing. A Gmail read
        # never stores a record.
        if not OUTLOOK_READ["on"]:
            raise AssertionError("a Gmail read asked for a stored record")
    monkeypatch.setitem(OUTLOOK_READ, "on", False)
    monkeypatch.setattr(mp, "_inline_records", no_model)
    # The local model itself is this stub, never the server: it is down
    # unless a test gives MODEL["answer"], and MODEL["calls"] holds each
    # request (the configured model's name and the text it was shown).
    MODEL.update(answer=None, calls=[])
    # The records live in the process: each test starts with none.
    monkeypatch.setattr(mp, "_TRANSIENT", {}, raising=False)
    monkeypatch.setattr(mp, "_TRANSIENT_BUSY", set(), raising=False)

    def chat_json(messages, *, purpose, schema, **kw):
        MODEL["calls"].append({"purpose": purpose, "model": (kw.get("cfg") or {}).get("model"),
                               "text": messages[-1]["content"]})
        if MODEL["answer"] is None:
            raise rl.RemoteLLMError("the local model is not answering")
        return dict(MODEL["answer"]), {"latency_ms": 5}
    monkeypatch.setattr(rl, "chat_json", chat_json)
    monkeypatch.setattr(rl, "chat", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("a test reached for the model server")))
    monkeypatch.setattr(mp, "_frozen_setup", lambda: None)
    monkeypatch.setattr(mp, "_ghost", no_model)
    monkeypatch.setattr(mp, "_ghost_record", no_model)
    # The gate reads a row's thread owner-side; here that read is this
    # table, and a thread it does not hold has no other message.
    THREADS.clear()
    ASKED.clear()

    def thread(thread_id, account, timeout=0):
        ASKED.append((thread_id, account))
        if thread_id in DOWN:
            raise RuntimeError("the thread could not be read")
        return {"thread_id": thread_id, "messages": list(THREADS.get(thread_id, []))}
    monkeypatch.setattr(mp, "_gmail_thread", thread)
    monkeypatch.setattr(mp, "_gmail_default_account", lambda: OWN_ACCOUNT)
    monkeypatch.setattr(mp, "_gmail_cli", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("a test reached for the real mailbox")))
    DOWN.clear()
    _write_cfg(d)
    data = {"version": 1, "rules": [], "calibration": []}
    pr.seed(data)
    prefs.add_rule(data, kind="instruction", scopes=["privacy"], text="Facts only for Pat.", quote="x",
                   source="chat", match=f"person:{FACTS}", level="facts", date_str="2026-11-01")
    pr.change(lambda s: s.update(rules=data["rules"]))
    pr.reset()
    return d


def gmail(mid="g1", thread="t1", frm=KEPT, name="Lee Rowan", to=ME, cc="", body=RAW, **more) -> dict:
    """One message as gmail_client.py get-message prints it."""
    return {"id": mid, "thread_id": thread, "subject": "The site visit", "from": f"{name} <{frm}>",
            "to": to, "cc": cc, "date": DATE, "body": body, "html": HTML, "attachments": [], **more}


def unified(mid="g1", thread="t1", frm=KEPT, name="Lee Rowan", body=RAW) -> dict:
    """The same message as mail_actions.py get-message --provider gmail prints it."""
    return {"id": mid, "thread_id": thread, "conversation_id": thread, "subject": "The site visit",
            "from": frm, "from_name": name, "to": [ME], "cc": [], "date": DATE, "body": body, "html": HTML,
            "attachments": [], "provider": "gmail", "account": OWN_ACCOUNT, "images_hint": "one image: RAW"}


def outlook(mid="g1", conv="t1", frm=KEPT, name="Lee Rowan", body=RAW) -> dict:
    """The same message as graph_actions.py get-message prints it."""
    return {"id": mid, "subject": "The site visit", "from": {"address": frm, "name": name}, "to": [ME],
            "cc": [], "received": "2026-11-03T18:00:00Z", "body": body, "body_type": "text",
            "conversation_id": conv}


OUTLOOK_READ = {"on": False}
MODEL: dict = {"answer": None, "calls": []}   # the stub of the local model (the env fixture)
THREADS: dict = {}     # thread id -> the messages the owner-side thread read returns
ASKED: list = []       # (thread id, account) of each owner-side thread read
DOWN: set = set()      # thread ids whose owner-side read fails


def served(tool, verb, argv, run, data):
    OUTLOOK_READ["on"] = tool == "graph_actions"
    try:
        out, refusal = mp.release_filter(tool, verb, argv, run, json.dumps(data, indent=2))
    finally:
        OUTLOOK_READ["on"] = False
    return (json.loads(out) if out else None), refusal


GET = ("gmail_client", "get-message", ["get-message", "--email", OWN_ACCOUNT, "--message-id", "g1"])
UNIFIED_GET = ("mail_actions", "get-message", ["get-message", "--provider", "gmail", "--message-id", "g1"])


# ── every mediated Gmail read is named ────────────────────────────────

def test_every_gmail_verb_the_mediator_runs_is_a_gated_read_or_hands_over_no_mail():
    """A read verb added to the mediator's Gmail list has to be named here
    or in mail_privacy.GMAIL_READS, so none reaches a lane unchecked."""
    no_mail = {"create-draft", "update-draft", "delete-draft", "create-forward", "preflight-check",
               "mark-read", "mark-unread", "attach-file", "remove-attachment", "list-drafts"}
    assert M.SAFE["gmail_client"] == set(mp.GMAIL_READS) | no_mail
    assert not set(mp.GMAIL_READS) & no_mail
    # The unified CLI's reads are gated on Gmail wherever they are on Outlook.
    assert set(mp.UNIFIED_GMAIL_READS) == set(mp.UNIFIED_OUTLOOK_READS)
    assert set(mp.UNIFIED_GMAIL_READS) <= M.SAFE["mail_actions"]
    assert set(mp.GMAIL_READS.values()) | set(mp.UNIFIED_GMAIL_READS.values()) <= mp.RELEASE_VERBS
    for verb, twin in mp.UNIFIED_GMAIL_READS.items():
        assert mp.gmail_read("mail_actions", verb, [verb, "--provider", "gmail"]) == twin
        assert mp.gmail_read("mail_actions", verb, [verb, "--provider=gmail"]) == twin
        assert mp.gmail_read("mail_actions", verb, [verb, "--provider", "outlook"]) == ""
        assert mp.gated_read("mail_actions", verb, [verb, "--provider", "outlook"])
    assert mp.gmail_read("gmail_client", "get-thread", []) == "get-conversation"
    assert mp.gmail_read("gmail_client", "create-draft", []) == ""
    assert mp.gated_read(*GET[:2], GET[2]) and not mp.gated_read("gmail_client", "list-drafts", [])
    assert not mp.gated_read("drive_client", "read", [])


def _verbs_that_reach_gmail(module: str) -> set:
    """The CLI verbs of preprocessor/<module>.py whose handler (`cmd_<verb>`)
    names the Gmail client or the Gmail backend in its own code."""
    src = (Path(mp.__file__).resolve().parent / f"{module}.py").read_text()
    out = set()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.FunctionDef) and node.name.startswith("cmd_"):
            body = ast.get_source_segment(src, node) or ""
            if "gmail" in body.lower():
                out.add(node.name[4:].replace("_", "-"))
    return out


def test_every_other_mediated_tool_that_reaches_gmail_is_gated_too(env):
    """The mediator is the wall, so the check covers every tool it runs
    whose code reaches the Gmail client, not the two Gmail CLIs alone: a
    mediated verb that reads Gmail mail is a gated read, by name."""
    no_mail = {
        # label changes on the Gmail backend; they print no mail
        "archive-message", "archive-conversation",
        # the list a Gmail install's mailbox is read through is Graph's own
        # shape, gated as graph_actions' reads are (the last test here)
    }
    reach = _verbs_that_reach_gmail("graph_actions") & M.SAFE["graph_actions"]
    assert "get-gmail-draft" in reach
    reads = reach - no_mail - mp.RELEASE_VERBS
    assert reads == set(mp.GRAPH_GMAIL_READS), reads
    assert set(mp.GRAPH_GMAIL_READS.values()) <= mp.SEAL_VERBS
    for verb in reads:
        assert mp.gated_read("graph_actions", verb, [verb])
    # No other mediated tool's code names the Gmail client.
    here = Path(mp.__file__).resolve().parent
    known = {"gmail_client", "mail_actions", "graph_actions"}
    for tool in set(M.SAFE) - known:
        path = here / f"{tool}.py"
        if path.exists():
            assert not re.search(r"^\s*(?:import|from)\s+(?:preprocessor\.)?gmail_(?:client|backend)\b",
                                 path.read_text(), re.M), tool
    # The proof: a reply draft to a keep-list person, which quotes that
    # person's text, is the keep view by this route as by get-draft.
    draft = {"from": ME, "to": KEPT, "cc": "", "bcc": "", "subject": "Re: The site visit",
             "body": "Yes.\n\n> " + RAW, "conversation_id": "t1", "message_id": "g9", "attachments": [],
             "reply_to": "", "redirects": [], "remote_resources": [], "text_parts": [],
             "fingerprint": "f" * 16, "quote_cut": 4}
    argv = ["get-gmail-draft", "--email", OWN_ACCOUNT, "--draft-id", "d1", "--with-fingerprint"]
    want, _ = served("gmail_client", "get-draft", ["get-draft", "--email", OWN_ACCOUNT, "--draft-id", "d1"],
                     CHAT, draft)
    got, refusal = served("graph_actions", "get-gmail-draft", argv, CHAT, draft)
    assert refusal == "" and got == want and got["kept_level"] == "Kept on your machine"
    assert "RAW" not in json.dumps(got)
    assert served("graph_actions", "get-gmail-draft", argv, CRON, draft) == (None, mp.KEPT_REFUSAL)
    import mail_mediator
    boom = RuntimeError("the rules did not load")
    assert mail_mediator._gate_error("graph_actions", "get-gmail-draft", CRON, boom).startswith(
        "The mail gate failed")


# ── the same view as Outlook ──────────────────────────────────────────

def test_a_kept_gmail_message_comes_back_in_the_shape_an_outlook_one_does(env):
    """A lane on its own (no typed turn of the owner's behind it) gets a
    message kept on the machine as its ids, its date and the fixed line,
    whichever provider it came from and whichever CLI read it."""
    want, refusal = served("graph_actions", "get-message", ["--message-id", "g1"], CHAT, outlook())
    assert refusal == "" and want["kept_level"] == "Kept on your machine"
    for tool, verb, argv, row in ((*GET, gmail()), (*UNIFIED_GET, unified())):
        got, refusal = served(tool, verb, argv, CHAT, row)
        assert refusal == ""
        # the same keys and values; the gate's own lines name the mailbox to open
        assert got == {k: v.replace("in Outlook", "in Gmail") for k, v in want.items()}
        assert set(got) == {"id", "conversation_id", "received", "body", "kept_level", "_note"}
        assert "Open it in Gmail." in got["body"] and "Outlook" not in json.dumps(got)
        assert "RAW" not in json.dumps(got) and "base.example.mil" not in json.dumps(got)


def test_a_gmail_row_kept_at_facts_keeps_its_facts_alone(env):
    out, refusal = served(*GET, CHAT, gmail(frm=FACTS, name="Pat Doe", attachments=[{"filename": "plan.pdf"}]))
    assert refusal == "" and out["kept_level"] == "Facts only"
    assert set(out) <= mp.FACT_FIELDS | {"_note"} and "body" not in out and "html" not in out
    assert out["subject"] == "The site visit" and out["from"] == {"address": FACTS, "name": "Pat Doe"}
    assert "RAW" not in json.dumps(out)
    want, _ = served("graph_actions", "get-message", ["--message-id", "g1"], CHAT,
                     dict(outlook(frm=FACTS, name="Pat Doe"), attachments=[{"filename": "plan.pdf"}]))
    assert set(out) == set(want) and out["kept_level"] == want["kept_level"]


def test_ordinary_gmail_mail_comes_back_as_the_verb_printed_it(env):
    for mode in ("enforce", "ghost", "sealed"):
        _write_cfg(env, mail=mode)
        for run in (CHAT, CRON):
            for tool, verb, argv, row in ((*GET, gmail(frm=PLAIN)), (*UNIFIED_GET, unified(frm=PLAIN))):
                raw = json.dumps(row, indent=2)
                assert mp.release_filter(tool, verb, argv, run, raw) == (raw, ""), (mode, run, tool)
    # With the gate off nothing is checked, as for Outlook.
    _write_cfg(env, mail="off")
    raw = json.dumps(gmail())
    assert mp.release_filter(*GET, CHAT, raw) == (raw, "")
    _write_cfg(env, mail="shadow")
    assert mp.release_filter(*GET, CRON, raw) == (raw, "")


def test_a_kept_gmail_row_is_kept_in_every_gate_mode_and_no_text_field_survives(env):
    draft = {"from": ME, "to": PLAIN, "cc": "", "bcc": KEPT, "subject": "Re: The site visit", "body": RAW,
             "redirects": ["https://example.org/RAW"], "conversation_id": "t1", "message_id": "g9",
             "attachments": [], "reply_to": "", "remote_resources": ["https://example.org/RAW.png"],
             "text_parts": [RAW, RAW], "quote_cut": 4}
    for mode in ("enforce", "ghost", "sealed"):
        _write_cfg(env, mail=mode)
        out, refusal = served(*GET, CHAT, gmail(snippet=RAW))
        assert refusal == "" and out["kept_level"] == "Kept on your machine" and "RAW" not in json.dumps(out)
        # a draft is read as its message; a hidden recipient counts as a person on it
        out, refusal = served("gmail_client", "get-draft", ["get-draft", "--email", OWN_ACCOUNT,
                                                             "--draft-id", "d1"], CHAT, draft)
        assert refusal == "" and out["kept_level"] == "Kept on your machine", mode
        assert "RAW" not in json.dumps(out) and not set(out) & set(mp.GMAIL_TEXT_KEYS)


def test_a_search_keeps_its_ordinary_rows_whole_and_shows_the_kept_ones_by_level(env):
    rows = [{"id": "g1", "thread_id": "t1", "subject": "The site visit", "from": f"Lee Rowan <{KEPT}>",
             "to": ME, "date": DATE, "snippet": RAW, "label_ids": ["INBOX"]},
            {"id": "g2", "thread_id": "t2", "subject": "Lunch", "from": f"Kim <{PLAIN}>", "to": ME,
             "date": DATE, "snippet": "Noon?", "label_ids": ["INBOX", "UNREAD"]},
            {"id": "g3", "thread_id": "t3", "subject": "Budget", "from": f"Pat Doe <{FACTS}>", "to": ME,
             "date": DATE, "snippet": RAW, "label_ids": []}]
    out, refusal = served("gmail_client", "search", ["search", "--email", OWN_ACCOUNT, "--query", "x"], CHAT, rows)
    assert refusal == "" and out[1] == rows[1]
    assert out[0]["kept_level"] == "Kept on your machine" and out[2]["kept_level"] == "Facts only"
    assert "RAW" not in json.dumps(out) and "_note" in out[-1]
    # a cron lane loses the row kept on the machine and is told one was left out
    out, refusal = served("mail_actions", "search", ["search", "--provider", "gmail", "--query", "x"], CRON, rows)
    assert refusal == "" and [r.get("id") for r in out if r.get("id")] == ["g2", "g3"]
    assert out[0] == rows[1] and out[1]["kept_level"] == "Facts only"
    assert any("1 result(s) kept" in str(r.get("_note")) for r in out) and "RAW" not in json.dumps(out)


def test_a_cron_lane_is_refused_a_kept_gmail_message_and_a_thread_that_holds_one(env):
    assert served(*GET, CRON, gmail()) == (None, mp.KEPT_REFUSAL)
    assert served(*UNIFIED_GET, "cron-plugin-notes-20261103-180000", unified()) == (None, mp.KEPT_REFUSAL)
    thread = {"thread_id": "t1", "messages": [gmail("g1"), gmail("g2", frm=PLAIN, name="Kim")]}
    argv = ["get-thread", "--email", OWN_ACCOUNT, "--thread-id", "t1"]
    assert served("gmail_client", "get-thread", argv, CRON, thread) == (None, mp.KEPT_REFUSAL)
    # an ordinary thread passes whole
    plain = {"thread_id": "t5", "messages": [gmail("g5", "t5", frm=PLAIN), gmail("g6", "t5", frm=ME)]}
    raw = json.dumps(plain, indent=2)
    assert mp.release_filter("gmail_client", "get-thread", argv, CRON, raw) == (raw, "")


def test_no_row_of_a_gmail_thread_is_more_open_than_its_strictest_row(env):
    """A reply from someone else that quotes a kept message carries its
    text; with no record of the thread, the read's own rows give its level."""
    reply = gmail("g2", frm=PLAIN, name="Kim", body="> " + RAW)
    thread = {"thread_id": "t1", "messages": [gmail("g1"), reply]}
    out, refusal = served("gmail_client", "get-thread", ["get-thread", "--email", OWN_ACCOUNT,
                                                         "--thread-id", "t1"], CHAT, thread)
    assert refusal == "" and [m["kept_level"] for m in out["messages"]] == ["Kept on your machine"] * 2
    assert "RAW" not in json.dumps(out)
    # the reply read alone is no more open: the gate reads its thread itself
    THREADS["t1"] = [gmail("g1"), reply]
    for run in (CHAT, CRON):
        ASKED.clear()
        out, refusal = served(*GET, run, reply)
        assert ASKED == [("t1", OWN_ACCOUNT)]
        if run == CRON:
            assert (out, refusal) == (None, mp.KEPT_REFUSAL)
        else:
            assert refusal == "" and out["kept_level"] == "Kept on your machine" and "RAW" not in json.dumps(out)
    # in a thread with no kept message it is ordinary mail, as the verb printed it
    THREADS["t1"] = [gmail("g0", frm=PLAIN), reply]
    raw = json.dumps(reply, indent=2)
    assert mp.release_filter(*GET, CHAT, raw) == (raw, "")


KEPT_THREAD = "t1"


def _kept_thread():
    """A thread that holds one message from a keep-list person."""
    THREADS[KEPT_THREAD] = [gmail("g1"), gmail("g2", frm=PLAIN, name="Kim", body="Agreed.\n\n> " + RAW)]


def test_a_draft_in_a_kept_thread_is_kept_whoever_it_is_addressed_to(env):
    _kept_thread()
    draft = {"from": ME, "to": PLAIN, "cc": "", "bcc": "", "subject": "Re: The site visit",
             "body": "For you.\n\n> " + RAW, "conversation_id": KEPT_THREAD, "message_id": "g9",
             "attachments": [], "reply_to": "", "redirects": [], "remote_resources": [], "text_parts": []}
    for tool, verb, argv in (
            ("gmail_client", "get-draft", ["get-draft", "--email", OWN_ACCOUNT, "--draft-id", "d1"]),
            ("mail_actions", "get-draft", ["get-draft", "--provider", "gmail", "--draft-id", "d1"]),
            ("graph_actions", "get-gmail-draft", ["get-gmail-draft", "--email", OWN_ACCOUNT, "--draft-id", "d1"])):
        out, refusal = served(tool, verb, argv, CHAT, draft)
        assert refusal == "" and out["kept_level"] == "Kept on your machine", tool
        assert "RAW" not in json.dumps(out)
        assert served(tool, verb, argv, CRON, draft) == (None, mp.KEPT_REFUSAL), tool
    # the unified CLI names no account: the gate reads the thread in the install's own
    assert ASKED[2] == (KEPT_THREAD, OWN_ACCOUNT)


def test_a_third_persons_reply_in_a_kept_thread_is_kept_alone_and_in_a_search(env):
    _kept_thread()
    reply = THREADS[KEPT_THREAD][1]
    out, refusal = served(*GET, CHAT, reply)
    assert refusal == "" and out["kept_level"] == "Kept on your machine" and "RAW" not in json.dumps(out)
    assert served(*UNIFIED_GET, CRON, unified("g2", frm=PLAIN, name="Kim", body="> " + RAW)) == (
        None, mp.KEPT_REFUSAL)
    rows = [{"id": "g2", "thread_id": KEPT_THREAD, "subject": "Re: The site visit", "from": f"Kim <{PLAIN}>",
             "to": ME, "date": DATE, "snippet": RAW, "label_ids": ["INBOX"]},
            {"id": "g7", "thread_id": "t7", "subject": "Lunch", "from": f"Kim <{PLAIN}>", "to": ME,
             "date": DATE, "snippet": "Noon?", "label_ids": ["INBOX"]}]
    argv = ["search", "--email", OWN_ACCOUNT, "--query", "x"]
    out, refusal = served("gmail_client", "search", argv, CHAT, rows)
    assert refusal == "" and out[0]["kept_level"] == "Kept on your machine" and out[1] == rows[1]
    assert "RAW" not in json.dumps(out)
    out, refusal = served("gmail_client", "search", argv, CRON, rows)
    assert refusal == "" and [r.get("id") for r in out if r.get("id")] == ["g7"] and "RAW" not in json.dumps(out)
    # each distinct thread is read once
    ASKED.clear()
    served("gmail_client", "search", argv, CRON, rows + [dict(rows[1], id="g8")])
    assert sorted(ASKED) == [(KEPT_THREAD, OWN_ACCOUNT), ("t7", OWN_ACCOUNT)]


def test_the_files_of_any_message_in_a_kept_thread_stay_with_the_mail(env, monkeypatch):
    _kept_thread()
    monkeypatch.setattr(mp, "_gmail_message", lambda mid, account="": unified(mid, frm=PLAIN, name="Kim"))
    argv = ["download-attachment", "--email", OWN_ACCOUNT, "--message-id", "g2", "--output", "/x/f.pdf"]
    assert mp.release_precheck("gmail_client", "download-attachment", argv, CHAT) == mp.GMAIL_FILES_REFUSAL
    assert mp.release_precheck("gmail_client", "download-attachment", argv, CRON) == mp.KEPT_REFUSAL
    argv = ["list-attachments", "--email", OWN_ACCOUNT, "--message-id", "g2"]
    assert mp.release_precheck("gmail_client", "list-attachments", argv, CRON) == mp.KEPT_REFUSAL
    # the same message in a thread with no kept mail
    THREADS[KEPT_THREAD] = [gmail("g2", frm=PLAIN)]
    argv = ["download-attachment", "--email", OWN_ACCOUNT, "--message-id", "g2", "--output", "/x/f.pdf"]
    assert mp.release_precheck("gmail_client", "download-attachment", argv, CRON) == ""


def test_text_forwarded_or_quoted_from_a_kept_person_is_kept_in_a_thread_of_its_own(env):
    """A forward opens a new thread, so the thread read finds nothing: the
    header lines of the forwarded text name whose text it is."""
    forward = {"from": ME, "to": PLAIN, "cc": "", "bcc": "", "subject": "Fwd: The site visit",
               "body": ("FYI\n\n---------- Forwarded message ---------\n"
                        f"From: Lee Rowan <{KEPT}>\nDate: {DATE}\nSubject: The site visit\nTo: {ME}\n\n" + RAW),
               "conversation_id": "t40", "message_id": "g40", "attachments": [], "reply_to": "",
               "redirects": [], "remote_resources": [], "text_parts": []}
    argv = ["get-draft", "--email", OWN_ACCOUNT, "--draft-id", "d40"]
    out, refusal = served("gmail_client", "get-draft", argv, CHAT, forward)
    assert refusal == "" and out["kept_level"] == "Kept on your machine" and "RAW" not in json.dumps(out)
    assert served("gmail_client", "get-draft", argv, CRON, forward) == (None, mp.KEPT_REFUSAL)
    # a reply's attribution line, wrapped as a mail program wraps it
    quoted = gmail("g41", "t41", frm=PLAIN, name="Kim",
                   body=f"Yes.\n\nOn Tue, Nov 3, 2026 at 6:00 PM Lee Rowan <{KEPT}>\nwrote:\n> " + RAW)
    assert served(*GET, CRON, quoted) == (None, mp.KEPT_REFUSAL)
    # a person under a rule of the owner's gives the text that rule's level
    facts = dict(forward, body=forward["body"].replace(KEPT, FACTS), message_id="g42", conversation_id="t42")
    out, refusal = served("gmail_client", "get-draft", argv, CHAT, facts)
    assert refusal == "" and out["kept_level"] == "Facts only" and "RAW" not in json.dumps(out)
    # the owner's own address on such a line, or an ordinary person's, keeps nothing
    plain = dict(forward, body=forward["body"].replace(KEPT, PLAIN), message_id="g43", conversation_id="t43")
    raw = json.dumps(plain, indent=2)
    assert mp.release_filter("gmail_client", "get-draft", argv, CRON, raw) == (raw, "")
    assert mp._quoted_people(f"> From: A <a@x.example.org>\nplain a2@x.example.org text") == ["a@x.example.org"]


def test_a_thread_the_gate_cannot_read_closes_the_read(env):
    """One message or draft: refused. A search: the row is withheld as
    kept, and so is every row of a thread past the number one search reads."""
    DOWN.add("t5")
    row = gmail("g5", "t5", frm=PLAIN)
    for run in (CHAT, CRON):
        out, refusal = served(*GET, run, row)
        assert out is None and refusal.startswith("The mail gate could not check this read"), run
    rows = [{"id": "g5", "thread_id": "t5", "subject": "A", "from": f"Kim <{PLAIN}>", "to": ME, "date": DATE,
             "snippet": "one"},
            {"id": "g6", "thread_id": "t6", "subject": "B", "from": f"Kim <{PLAIN}>", "to": ME, "date": DATE,
             "snippet": "two"}]
    argv = ["search", "--email", OWN_ACCOUNT, "--query", "x"]
    out, refusal = served("gmail_client", "search", argv, CRON, rows)
    assert refusal == "" and [r.get("id") for r in out if r.get("id")] == ["g6"]
    out, refusal = served("gmail_client", "search", argv, CHAT, rows)
    assert out[0]["kept_level"] == "Kept on your machine" and "one" not in json.dumps(out[0]) and out[1] == rows[1]
    DOWN.clear()
    many = [{"id": f"m{i}", "thread_id": f"th{i}", "subject": "S", "from": f"Kim <{PLAIN}>", "to": ME,
             "date": DATE, "snippet": "s"} for i in range(mp.GMAIL_SEARCH_THREADS + 3)]
    ASKED.clear()
    out, refusal = served("gmail_client", "search", argv, CRON, many)
    assert refusal == "" and len(ASKED) == mp.GMAIL_SEARCH_THREADS
    assert [r["id"] for r in out if r.get("id")] == [f"m{i}" for i in range(mp.GMAIL_SEARCH_THREADS)]
    assert any("3 result(s) kept" in str(r.get("_note")) for r in out)


def test_a_turn_that_reads_in_full_asks_for_no_thread(env, monkeypatch):
    monkeypatch.setattr(mp, "run_turn", lambda run_id: object() if run_id == CHAT else None)
    monkeypatch.setattr(mp, "_read", lambda level, turn: "full" if turn is not None else level)
    raw = json.dumps(gmail(frm=PLAIN), indent=2)
    assert mp.release_filter(*GET, CHAT, raw) == (raw, "") and ASKED == []


def test_a_message_with_no_id_is_no_shape_the_gate_serves(env):
    for verb, argv in (("get-message", GET[2]),
                       ("get-draft", ["get-draft", "--email", OWN_ACCOUNT, "--draft-id", "d1"])):
        row = gmail()
        row["id"] = ""
        for run in (CHAT, CRON):
            out, refusal = served("gmail_client", verb, argv, run, row)
            assert out is None and refusal.startswith("The mail gate could not check this read"), (verb, run)
    # an error, or a note with no message field, is not a message
    err = json.dumps({"error": "No Gmail credentials for " + OWN_ACCOUNT, "subject": "x"})
    assert mp.release_filter(*GET, CRON, err) == (err, "")
    assert mp.gmail_rows("search-mail", [{"_note": "nothing found"}]) == [{"_note": "nothing found"}]


def test_no_view_of_a_kept_gmail_row_carries_a_gmail_text_field(env):
    """The fields only Gmail's verbs print (the HTML body, each text part,
    link and image lists) are text of the message: a view that keeps a
    row's other fields drops them."""
    shaped = mp._gmail_row(dict(gmail(), text_parts=[RAW], redirects=["https://example.org/RAW"],
                                remote_resources=["https://example.org/RAW.png"], images_hint="RAW",
                                quote_cut=3))
    assert not set(shaped) & set(mp.GMAIL_TEXT_KEYS) and "RAW HTML" not in json.dumps(shaped)
    # A thread row at full that is served beside a kept one is the row the
    # verb printed; the kept one has none of the fields.
    thread = {"thread_id": "t9", "messages": [gmail("g1", "t9", frm=FACTS, name="Pat Doe"),
                                              gmail("g2", "t9", frm=PLAIN, name="Kim")]}
    out, refusal = served("gmail_client", "get-thread", ["get-thread", "--email", OWN_ACCOUNT,
                                                         "--thread-id", "t9"], CHAT, thread)
    assert refusal == ""
    for m in out["messages"]:
        assert m["kept_level"] == "Facts only" and not set(m) & set(mp.GMAIL_TEXT_KEYS), m
    assert "RAW" not in json.dumps(out)


def test_the_owners_own_typed_turn_reads_gmail_in_full_with_the_note(env, monkeypatch):
    monkeypatch.setattr(mp, "run_turn", lambda run_id: object() if run_id == CHAT else None)
    monkeypatch.setattr(mp, "_read", lambda level, turn: "full" if turn is not None else level)
    row = gmail()
    out, refusal = served(*GET, CHAT, row)
    assert refusal == "" and out == {**row, "_note": mp.FULL_NOTE}
    raw = json.dumps(gmail(frm=PLAIN), indent=2)
    assert mp.release_filter(*GET, CHAT, raw) == (raw, "")
    assert served(*GET, CRON, row) == (None, mp.KEPT_REFUSAL)   # never a cron lane


def test_a_read_the_gate_cannot_parse_is_refused_for_a_cron_lane(env):
    assert mp.release_filter(*GET, CRON, "not json")[1].startswith("The mail gate could not check this read")
    assert mp.release_filter(*GET, CHAT, "not json") == ("not json", "")
    err = json.dumps({"error": "No Gmail credentials for " + OWN_ACCOUNT})
    assert mp.release_filter(*GET, CRON, err) == (err, "")
    import mail_mediator
    boom = RuntimeError("the rules did not load")
    assert mail_mediator._gate_error(*GET[:2], CRON, boom).startswith("The mail gate failed")
    # a chat turn is refused too: nobody can say that the message is not kept
    assert mail_mediator._gate_error(*GET[:2], CHAT, boom) == mail_mediator.NOT_SHOWN.format(what="mail was")
    assert mail_mediator._gate_error("gmail_client", "list-drafts", CRON, boom) == ""


# ── the files of kept mail ────────────────────────────────────────────

def test_the_files_of_kept_gmail_mail_stay_with_the_mail(env, monkeypatch):
    asked = []
    box = {"g1": unified("g1"), "g3": unified("g3", "t3", frm=FACTS, name="Pat Doe"),
           "g4": unified("g4", "t4", frm=PLAIN)}

    def fetch(mid, account=""):
        asked.append((mid, account))
        return dict(box[mid])
    monkeypatch.setattr(mp, "_gmail_message", fetch)

    def pre(tool, verb, mid, run):
        argv = ([verb, "--email", OWN_ACCOUNT, "--message-id", mid, "--output", "/x/f.pdf"]
                if tool == "gmail_client" else
                [verb, "--provider", "gmail", "--account", OWN_ACCOUNT, "--message-id", mid, "--all-images"])
        return mp.release_precheck(tool, verb, argv, run)
    for tool, verb in (("gmail_client", "download-attachment"), ("mail_actions", "describe-attachment")):
        for mid in ("g1", "g3"):   # kept on the machine, and kept at facts
            assert pre(tool, verb, mid, CHAT) == mp.GMAIL_FILES_REFUSAL, (tool, mid)
        assert pre(tool, verb, "g1", CRON) == mp.KEPT_REFUSAL
        assert pre(tool, verb, "g3", CRON) == mp.GMAIL_FILES_REFUSAL
        assert pre(tool, verb, "g4", CHAT) == "" and pre(tool, verb, "g4", CRON) == ""
    assert all(a == OWN_ACCOUNT for _m, a in asked)
    # the list of files is a fact: only the owner's own turn gets that of a message kept on the machine
    assert pre("gmail_client", "list-attachments", "g1", CRON) == mp.KEPT_REFUSAL
    assert pre("gmail_client", "list-attachments", "g1", CHAT) == mp.GMAIL_FILES_REFUSAL
    for run in (CHAT, CRON):
        assert pre("gmail_client", "list-attachments", "g3", run) == ""
        assert pre("gmail_client", "list-attachments", "g4", run) == ""
    with monkeypatch.context() as m:
        for reads in ("off", "full"):
            turn = item_context.OwnerTurn("msg-1", CHAT, reads, item_context._SEAL)
            m.setattr(mp, "run_turn", lambda run, turn=turn: turn if run == CHAT else None)
            assert pre("gmail_client", "list-attachments", "g1", CHAT) == ""
    # a message or thread read is decided from its own rows, after it ran: no second fetch
    asked.clear()
    assert mp.release_precheck(*GET[:2], GET[2], CRON) == "" and asked == []
    # a message the gate cannot read is refused, for every lane
    monkeypatch.setattr(mp, "_gmail_message", lambda mid, account="": (_ for _ in ()).throw(OSError("down")))
    for run in (CHAT, CRON):
        assert pre("gmail_client", "download-attachment", "g4", run).startswith(
            "The mail gate could not check this read")
    # with the gate off a rule the owner stated is still checked, and the keep list is not
    _write_cfg(env, mail="off")
    assert pre("gmail_client", "download-attachment", "g4", CRON).startswith("The mail gate could not check")
    monkeypatch.setattr(mp, "_gmail_message", fetch)
    assert pre("gmail_client", "download-attachment", "g1", CRON) == ""
    assert "private by a rule of yours" in pre("gmail_client", "download-attachment", "g3", CRON)
    # with no such rule the read runs unchecked, and nothing is fetched for it
    pr.change(lambda s: s.update(rules=[]))
    pr.reset()
    asked.clear()
    assert pre("gmail_client", "download-attachment", "g3", CRON) == "" and asked == []


class _Drafts:
    """The Gmail API as the draft verbs use it: one draft with one file."""

    def __init__(self):
        from email.message import EmailMessage
        mime = EmailMessage()
        mime["Subject"] = "The site visit"
        mime.set_content("See the file.")
        mime.add_attachment(b"x", maintype="application", subtype="pdf", filename="made-up-plan.pdf")
        self.raw = base64.urlsafe_b64encode(mime.as_bytes()).decode()

    def users(self):
        return self

    drafts = users

    def get(self, **kw):
        return self

    create = update = get

    def execute(self):
        return {"id": "d1", "message": {"id": "g1", "threadId": "t1", "raw": self.raw}}


def _answers(monkeypatch, tool, verb, argv, run, printed, rc=0):
    """What the mediator answers a run with when the verb prints `printed`."""
    import mail_mediator as med
    got = []
    monkeypatch.setattr(med, "_respond", lambda rid, out, err, code: got.append((out, code)))
    for name in ("_audit", "_cleanup", "_note_release"):
        monkeypatch.setattr(med, name, lambda *a: None)
    monkeypatch.setattr(med.subprocess, "run", lambda *a, **k: SimpleNamespace(
        stdout=json.dumps(printed), stderr="", returncode=rc))
    med._execute("rid1", tool, verb, [verb, *argv], run, [verb, *argv], None, [], [], "/nonexistent")
    return json.loads(got[-1][0]), got[-1][1]


@pytest.mark.parametrize("tool", ["gmail_client", "mail_actions"])
def test_a_draft_verb_gives_the_number_of_files_the_run_gets_no_list_of(env, monkeypatch, tool):
    """The answer of a forward, of a removal and of a draft's preflight can
    name files. The run that is refused the list gets a number there."""
    import gmail_client as gc
    named = {"attachments": [{"filename": "made-up-plan.pdf"}]}
    row, box = {}, _Drafts()
    monkeypatch.setattr(gc, "_get_service", lambda *a, **k: box)
    monkeypatch.setattr(gc, "get_message", lambda *a: {**row, **named})
    monkeypatch.setattr(gc, "get_thread", lambda *a: {"messages": [{**row, **named}, {**row, **named}]})
    monkeypatch.setattr(gc, "get_draft", lambda *a: {"to": ME, "subject": "S", "body": "x",
                                                     "attachments": ["made-up-plan.pdf"]})
    asked = []
    monkeypatch.setattr(mp, "_gmail_message", lambda mid, account="": asked.append((mid, account)) or unified(
        mid, frm=row["sender"]))
    monkeypatch.setattr(mp, "_gmail_cli", lambda script, argv, timeout=0: {"message_id": "g1"})
    turn = item_context.OwnerTurn("msg-1", "typed-1", "off", item_context._SEAL)
    monkeypatch.setattr(mp, "run_turn", lambda run: turn if run == "typed-1" else None)
    where = ["--email", OWN_ACCOUNT] if tool == "gmail_client" else ["--provider", "gmail", "--account", OWN_ACCOUNT]

    def calls():
        yield ("create-forward", ["--message-id", "g1"],
               gc.create_forward(OWN_ACCOUNT, "g1", [ME], "See below."), 0)
        yield "preflight-check", ["--draft-id", "d1"], gc.preflight_check(OWN_ACCOUNT, "d1"), 0
        if tool == "gmail_client":
            yield "remove-attachment", ["--draft-id", "d1"], gc.remove_attachment(OWN_ACCOUNT, "d1", "none.pdf"), 1
    for sender, run, open_ in ((KEPT, CHAT, False), (KEPT, CRON, False), (KEPT, "typed-1", True),
                               (PLAIN, CHAT, True), (PLAIN, CRON, True), (FACTS, CHAT, True)):
        row.update(gmail(frm=sender), sender=sender)
        for verb, argv, printed, rc in calls():
            assert "made-up-plan.pdf" in json.dumps(printed), verb
            out, code = _answers(monkeypatch, tool, verb, [*where, *argv], run, printed, rc)
            assert code == rc
            if open_:
                assert out == printed, (sender, run, verb)
                continue
            assert "made-up-plan" not in json.dumps(out) and "a number" in out["_note"], (run, verb)
            if verb == "create-forward":
                assert out["attachments_not_carried"] == 2 and out["draft_id"] == "d1"
            elif verb == "preflight-check":
                assert out["draft_summary"]["attachments"] == 1 and out["ok"] == printed["ok"]
            else:
                assert out["attachments"] == 1 and out["error"] == printed["error"]
    assert set(asked) == {("g1", OWN_ACCOUNT)}
    # a mailbox that cannot be read gives the number too, and with the gate off and no rule of his nothing is asked
    row.update(gmail(frm=PLAIN), sender=PLAIN)
    call = ("create-forward", [*where, "--message-id", "g1"], CHAT, gc.create_forward(OWN_ACCOUNT, "g1", [ME], "See."))
    monkeypatch.setattr(mp, "_gmail_message", lambda *a: (_ for _ in ()).throw(OSError("down")))
    assert _answers(monkeypatch, tool, *call)[0]["attachments_not_carried"] == 2
    _write_cfg(env, mail="off")
    assert _answers(monkeypatch, tool, *call)[0]["attachments_not_carried"] == 2      # his rule for Pat holds
    pr.change(lambda s: s.update(rules=[r for r in s["rules"] if r["id"] in pr.DEFAULT_IDS]))
    assert _answers(monkeypatch, tool, *call)[0] == call[-1]


def test_the_owners_typed_turn_reads_the_files_too(env, monkeypatch):
    monkeypatch.setattr(mp, "_gmail_message", lambda mid, account="": unified(mid))
    monkeypatch.setattr(mp, "run_turn", lambda run_id: object() if run_id == CHAT else None)
    monkeypatch.setattr(mp, "_read", lambda level, turn: "full" if turn is not None else level)
    argv = ["download-attachment", "--email", OWN_ACCOUNT, "--message-id", "g1", "--output", "/x/f.pdf"]
    assert mp.release_precheck("gmail_client", "download-attachment", argv, CHAT) == ""
    assert mp.release_precheck("gmail_client", "download-attachment", argv, CRON) == mp.KEPT_REFUSAL


# ── a Gmail install's own mailbox ─────────────────────────────────────

def test_a_gmail_backed_mailbox_is_read_in_graphs_shape_and_was_always_gated(env):
    """Where Gmail is the install's mailbox (mail.backend "gmail"), intake
    and graph_actions read it through GmailBackend in Graph's shape, so the
    one rule decides those rows as it decides Outlook's."""
    import gmail_backend
    api = {"id": "g1", "threadId": "t1", "snippet": RAW, "internalDate": "1793728800000", "labelIds": ["INBOX"],
           "payload": {"headers": [{"name": "From", "value": f"Lee Rowan <{KEPT}>"},
                                   {"name": "To", "value": ME}, {"name": "Subject", "value": "The site visit"},
                                   {"name": "Date", "value": DATE}]}}
    msg = gmail_backend.to_message(api)
    cfg = rl.config()
    _rec, dec = mp.row_decision(msg, mp.load_index(), cfg, mp.keep_context(cfg))
    assert dec["level"] == "local" and dec["reason"]
    assert mp.gated_read("graph_actions", "get-message", []) and mp.gated_read("graph_actions", "list-mail", [])


# ── a kept Gmail row's summary: the local model's record, for one read ─

SUMMARY = "sam@partner.example.org"           # a rule of the owner's: summaries only
ANSWER = {"sensitivity": "normal", "confidential_kind": "none", "needs_reply": True,
          "response_mode": "email", "ask": "Confirm the visit date.", "deadline": "2026-11-10",
          "deadline_text": "by next Tuesday", "scheduling": "none", "offered_times": [],
          "people": [], "summary": "Sam asks to confirm the date of the site visit.",
          "state": "needs_reply", "tone": "neutral", "domain": "work"}


@pytest.fixture
def summary_rule(env):
    data = {"version": 1, "rules": [], "calibration": []}
    prefs.add_rule(data, kind="instruction", scopes=["privacy"], text="Facts only for Pat.", quote="x",
                   source="chat", match=f"person:{FACTS}", level="facts", date_str="2026-11-01")
    prefs.add_rule(data, kind="instruction", scopes=["privacy"], text="Summaries only for Sam.", quote="x",
                   source="chat", match=f"person:{SUMMARY}", level="summary", date_str="2026-11-01")
    pr.change(lambda s: s.update(rules=data["rules"]))
    pr.reset()
    return env


def _store() -> list:
    return rl.read(mp.EXTRACTIONS)


def test_a_gmail_row_kept_at_summary_carries_the_local_models_summary_and_no_text(summary_rule):
    MODEL["answer"] = ANSWER
    for tool, verb, argv, row in ((*GET, gmail(frm=SUMMARY, name="Sam Lund")),
                                  (*UNIFIED_GET, unified(frm=SUMMARY, name="Sam Lund"))):
        MODEL["calls"].clear()
        mp._TRANSIENT.clear()    # each CLI's print of the message is read afresh
        out, refusal = served(tool, verb, argv, CHAT, row)
        assert refusal == "" and out["kept_level"] == "Summary"
        assert "remote_unread" not in out
        assert out["body"].startswith("Sam asks to confirm the date of the site visit.")
        assert "Ask: Confirm the visit date." in out["body"] and "Due: 2026-11-10" in out["body"]
        assert out["remote_record"]["ask"] == "Confirm the visit date."
        assert "quotes" not in out["remote_record"]
        assert "RAW" not in json.dumps(out) and not set(out) & set(mp.GMAIL_TEXT_KEYS)
        # One request, to the configured model, with the message's own text.
        (call,) = MODEL["calls"]
        assert (call["purpose"], call["model"]) == ("mail-extract", "m-1")
        assert RAW in call["text"] and SUMMARY in call["text"]
    # Nothing of it is in the store after the reads.
    assert _store() == []
    assert mp.load_index()["by_id"] == {}


def test_the_record_is_held_in_memory_for_the_next_read_and_written_to_no_file(summary_rule):
    MODEL["answer"] = ANSWER
    first, _ = served(*GET, CHAT, gmail(frm=SUMMARY))
    again, _ = served(*GET, CHAT, gmail(frm=SUMMARY))
    assert len(MODEL["calls"]) == 1 and again == first and again["body"].startswith("Sam asks")
    assert _store() == []
    for path in summary_rule.parent.rglob("*"):
        if path.is_file():
            assert "Sam asks" not in path.read_text(errors="replace"), path.name
    # The same id with other text is another message to the model.
    served(*GET, CHAT, gmail(frm=SUMMARY, body="Other words. " + RAW))
    assert len(MODEL["calls"]) == 2
    # No more than TRANSIENT_KEEP records stay in memory.
    assert len(mp._TRANSIENT) == 2 and mp.TRANSIENT_KEEP >= 2


def test_with_the_local_model_down_a_kept_gmail_row_has_no_summary_and_no_text(summary_rule):
    out, refusal = served(*GET, CHAT, gmail(frm=SUMMARY))
    assert len(MODEL["calls"]) == 1
    assert refusal == "" and out["kept_level"] == "Summary" and out["remote_unread"] is True
    assert out["body"] == "" and "RAW" not in json.dumps(out)


def test_a_model_answer_outside_the_schema_reaches_the_lane_as_its_checked_fields_alone(summary_rule):
    MODEL["answer"] = {**ANSWER, "ask": 7, "deadline": "soon", "extra": RAW, "sensitivity": "odd"}
    out, _ = served(*GET, CHAT, gmail(frm=SUMMARY))
    assert out["remote_record"]["ask"] == "" and out["remote_record"]["deadline"] == ""
    assert "RAW" not in json.dumps(out)


def test_ordinary_gmail_mail_and_a_fixed_line_ask_the_local_model_nothing(summary_rule):
    MODEL["answer"] = ANSWER
    raw = json.dumps(gmail(frm=PLAIN), indent=2)
    assert mp.release_filter(*GET, CHAT, raw) == (raw, "")
    # A lane on its own gets a message kept on the machine as its fixed line.
    out, _ = served(*GET, CHAT, gmail())
    assert "Open it in Gmail." in out["body"]
    # A cron lane is refused it before any view is made.
    assert served(*GET, CRON, gmail()) == (None, mp.KEPT_REFUSAL)
    # A search row carries no text to read.
    rows = [{"id": "g1", "thread_id": "t1", "subject": "The site visit", "from": f"Sam <{SUMMARY}>",
             "to": ME, "date": DATE, "snippet": RAW, "label_ids": ["INBOX"]}]
    out, _ = served("gmail_client", "search", ["search", "--email", OWN_ACCOUNT, "--query", "x"], CHAT, rows)
    assert out[0]["kept_level"] == "Summary" and "RAW" not in json.dumps(out)
    assert MODEL["calls"] == []


def test_a_turn_that_reads_in_full_asks_the_local_model_nothing(summary_rule, monkeypatch):
    MODEL["answer"] = ANSWER
    monkeypatch.setattr(mp, "run_turn", lambda run_id: object() if run_id == CHAT else None)
    monkeypatch.setattr(mp, "_read", lambda level, turn: "full" if turn is not None else level)
    row = gmail(frm=SUMMARY)
    out, refusal = served(*GET, CHAT, row)
    assert refusal == "" and out == {**row, "_note": mp.FULL_NOTE}
    assert MODEL["calls"] == []


def test_the_owners_turn_with_chat_reads_off_gets_the_record_of_mail_kept_on_the_machine(env, monkeypatch):
    """His own typed turn, `chat_reads` off: a message kept on the machine
    reads as its record, as it does on Outlook."""
    MODEL["answer"] = ANSWER
    monkeypatch.setattr(mp, "run_turn", lambda run_id: object() if run_id == CHAT else None)
    monkeypatch.setattr(mp, "_read", lambda level, turn: "summary" if turn is not None and level == "local"
                        else level)
    out, refusal = served(*GET, CHAT, gmail())
    assert refusal == "" and out["kept_level"] == "Kept on your machine"
    assert out["body"].startswith("Sam asks to confirm") and "RAW" not in json.dumps(out)
    assert len(MODEL["calls"]) == 1 and _store() == []


def test_a_row_kept_at_facts_gets_the_records_facts_and_none_of_its_words(env):
    MODEL["answer"] = ANSWER
    out, refusal = served(*GET, CHAT, gmail(frm=FACTS, name="Pat Doe"))
    assert refusal == "" and out["kept_level"] == "Facts only"
    assert set(out) <= mp.FACT_FIELDS | {"_note"}
    assert out["remote_record"]["deadline"] == "2026-11-10"
    assert "Confirm the visit date" not in json.dumps(out) and "Sam asks" not in json.dumps(out)
    assert "RAW" not in json.dumps(out) and _store() == []


def test_each_row_of_a_kept_thread_gets_its_own_record_and_a_draft_gets_none(summary_rule):
    MODEL["answer"] = ANSWER
    thread = {"thread_id": "t7", "messages": [gmail("g1", "t7", frm=SUMMARY, name="Sam Lund"),
                                              gmail("g2", "t7", frm=ME, name="Owner", to=SUMMARY,
                                                    body="I will confirm. " + RAW, sent_copy=True)]}
    out, refusal = served("gmail_client", "get-thread", ["get-thread", "--email", OWN_ACCOUNT,
                                                         "--thread-id", "t7"], CHAT, thread)
    assert refusal == "" and [m["kept_level"] for m in out["messages"]] == ["Summary"] * 2
    assert all(m["text"].startswith("Sam asks") for m in out["messages"])
    assert out["messages"][1]["own"] is True and "RAW" not in json.dumps(out)
    assert len(MODEL["calls"]) == 2
    # his own message is read with the note that says so
    assert sum(1 for c in MODEL["calls"] if "sent by the user himself" in c["text"]) == 1
    MODEL["calls"].clear()
    THREADS["t7"] = thread["messages"]
    draft = {"from": ME, "to": SUMMARY, "cc": "", "bcc": "", "subject": "Re: The site visit",
             "body": "Draft words. " + RAW, "conversation_id": "t7", "message_id": "g9",
             "attachments": [], "reply_to": "", "redirects": [], "remote_resources": [], "text_parts": []}
    out, refusal = served("gmail_client", "get-draft", ["get-draft", "--email", OWN_ACCOUNT,
                                                         "--draft-id", "d1"], CHAT, draft)
    assert refusal == "" and out["kept_level"] == "Summary" and out["remote_unread"] is True
    assert MODEL["calls"] == [] and "RAW" not in json.dumps(out)
    assert "read_again" not in out, "no later read has the model read a draft"
    assert _store() == []


def test_a_kept_message_with_no_text_is_not_said_to_be_worth_another_read(summary_rule):
    MODEL["answer"] = ANSWER
    out, refusal = served(*GET, CHAT, gmail(frm=SUMMARY, body=""))
    assert refusal == "" and out["remote_unread"] is True and MODEL["calls"] == []
    assert "read_again" not in out


def test_a_message_gmail_does_not_show_as_sent_is_read_as_a_senders(summary_rule):
    """Gmail does not show it as sent by him: the local model reads it
    without the note that says so, and its record is not his."""
    MODEL["answer"] = ANSWER
    thread = {"thread_id": "t8", "messages": [
        gmail("g1", "t8", frm=SUMMARY, name="Sam Lund"),
        gmail("g2", "t8", frm=ME, name="Owner", to=SUMMARY, sent_copy=False)]}
    out, refusal = served("gmail_client", "get-thread", ["get-thread", "--email", OWN_ACCOUNT,
                                                         "--thread-id", "t8"], CHAT, thread)
    assert refusal == "" and "own" not in out["messages"][1] and "RAW" not in json.dumps(out)
    assert len(MODEL["calls"]) == 2
    assert not any("sent by the user himself" in c["text"] for c in MODEL["calls"])


def test_a_transient_record_reads_no_more_mail(summary_rule, monkeypatch):
    """The row's own text is all the model is shown: no thread read, no
    file read, whatever the row says it carries."""
    MODEL["answer"] = ANSWER
    monkeypatch.setattr(mp, "_default_graph", lambda: (_ for _ in ()).throw(
        AssertionError("a transient record took a mail client")))
    out, refusal = served(*GET, CHAT, gmail(frm=SUMMARY, attachments=[{"filename": "plan.pdf"}]))
    assert refusal == "" and out["body"].startswith("Sam asks")
    with pytest.raises(AttributeError):
        mp._NoMailClient().get_attachments("g1")


# ── the release log counts Gmail reads ───────────────────────────────

def _log(tool, verb, argv, run, data, model="hosted-model-1"):
    out, refusal = mp.release_filter(tool, verb, argv, run, json.dumps(data, indent=2))
    assert refusal == ""
    mp.note_release(tool, verb, list(argv), run, out, model=model)
    return rl.read(mp.RELEASES)


def test_the_release_log_holds_one_row_for_a_gmail_read_of_a_kept_message_with_its_level(summary_rule):
    MODEL["answer"] = ANSWER
    rows = _log(*GET, CHAT, gmail(frm=SUMMARY))
    assert len(rows) == 1
    row = rows[0]
    assert (row["provider"], row["verb"], row["messages"], row["threads"]) == ("gmail", "get-message", 1, 1)
    assert row["levels"] == {"summary": 1} and row["read"] == {"summary": 1}
    assert row["flagged_threads"] == ["t1"] and row["sealed"] is False and row["owner_turn"] is False
    assert "RAW" not in json.dumps(row) and SUMMARY not in json.dumps(row)
    # Ordinary mail and a message kept on the machine are counted too.
    rows = _log(*GET, CHAT, gmail("g2", "t2", frm=PLAIN))
    assert rows[-1]["levels"] == {"full": 1} and rows[-1]["flagged_threads"] == []
    rows = _log(*GET, CHAT, gmail("g3", "t3"))
    assert rows[-1]["levels"] == {"local": 1} and rows[-1]["read"] == {"fixed line": 1}
    assert rows[-1]["classes"] == {"kept": 1} and len(rows) == 3


def test_a_gmail_thread_and_a_search_are_one_row_each(summary_rule):
    thread = {"thread_id": "t7", "messages": [gmail("g1", "t7", frm=SUMMARY), gmail("g2", "t7", frm=PLAIN)]}
    rows = _log("gmail_client", "get-thread", ["get-thread", "--email", OWN_ACCOUNT, "--thread-id", "t7"],
                CHAT, thread)
    assert (rows[-1]["verb"], rows[-1]["messages"], rows[-1]["threads"]) == ("get-conversation", 2, 1)
    assert rows[-1]["levels"] == {"summary": 1}
    found = [{"id": "g1", "thread_id": "t1", "subject": "A", "from": f"Sam <{SUMMARY}>", "to": ME,
              "date": DATE, "snippet": RAW, "label_ids": []},
             {"id": "g2", "thread_id": "t2", "subject": "B", "from": f"Kim <{PLAIN}>", "to": ME,
              "date": DATE, "snippet": "Noon?", "label_ids": []}]
    rows = _log("mail_actions", "search", ["search", "--provider", "gmail", "--query", "x"], CHAT, found)
    assert (rows[-1]["verb"], rows[-1]["messages"], rows[-1]["threads"]) == ("search-mail", 2, 2)
    assert rows[-1]["levels"] == {"full": 1, "summary": 1} and len(rows) == 2


def test_with_the_gate_only_watching_a_gmail_read_is_counted_from_its_rows(summary_rule):
    # The keep list holds nothing back there; a rule he stated does, at its facts.
    _write_cfg(summary_rule, mail="shadow")
    rows = _log(*GET, CHAT, gmail(frm=KEPT))
    assert (rows[-1]["provider"], rows[-1]["levels"], rows[-1]["read"]) == ("gmail", {"local": 1}, {"full": 1})
    rows = _log(*GET, CHAT, gmail(frm=SUMMARY))
    assert (rows[-1]["levels"], rows[-1]["read"]) == ({"facts": 1}, {"facts": 1})
    assert MODEL["calls"] == []
    _write_cfg(summary_rule, mail="off")
    assert len(_log(*GET, CHAT, gmail(frm=SUMMARY))) == 2


def test_an_outlook_release_row_names_its_provider(env):
    OUTLOOK_READ["on"] = True
    try:
        mid = "A" * 60
        rows = _log("graph_actions", "get-message", ["--message-id", mid], CHAT,
                    dict(outlook(mid=mid, conv="c" * 50, frm=PLAIN)))
    finally:
        OUTLOOK_READ["on"] = False
    assert rows[-1]["provider"] == "outlook" and rows[-1]["messages"] == 1


# ── the read's time, the memory of a record, and the log's holder ─────

THREAD_GET = ("gmail_client", "get-thread", ["get-thread", "--email", OWN_ACCOUNT, "--thread-id", "t8"])


def _summary_thread(n: int, **last) -> dict:
    """A thread of `n` messages kept at Summary, the oldest first, each
    with its own text."""
    rows = [gmail(f"g{i}", "t8", frm=SUMMARY, name="Sam Lund", body=f"Message {i}. {RAW}",
                  date=f"Tue, 03 Nov 2026 18:{i:02d}:00 +0000") for i in range(1, n + 1)]
    rows[-1].update(last)
    return {"thread_id": "t8", "messages": rows}


def _asked() -> list:
    """The messages the local model was shown, by number, in call order."""
    return [int(re.search(r"Message (\d+)\.", c["text"]).group(1)) for c in MODEL["calls"]]


def _settle(seconds: float = 5.0) -> None:
    import time
    until = time.monotonic() + seconds
    while mp._TRANSIENT_BUSY and time.monotonic() < until:
        time.sleep(0.01)
    assert not mp._TRANSIENT_BUSY


def test_a_read_ends_with_its_budget_and_no_call_starts_after_it(summary_rule, monkeypatch):
    """A local model that does not answer: the read comes back in its
    time with no summary, the rows still waiting are never sent, and the
    next read sends nothing twice."""
    import threading
    import time
    hold = threading.Event()
    answer = rl.chat_json

    def slow(messages, **kw):
        out = answer(messages, **kw)
        hold.wait(timeout=20)
        return out
    MODEL["answer"] = ANSWER
    monkeypatch.setattr(rl, "chat_json", slow)
    monkeypatch.setattr(rl, "max_parallel", lambda cfg=None: 2)
    monkeypatch.setattr(mp, "TRANSIENT_BUDGET_S", 0.3)
    got = {}
    reader = threading.Thread(target=lambda: got.update(out=served(*THREAD_GET, CHAT, _summary_thread(6))),
                              daemon=True)
    t0 = time.monotonic()
    reader.start()
    reader.join(timeout=10)
    assert not reader.is_alive(), "the read waited on the local model past its budget"
    assert time.monotonic() - t0 < 5
    out, refusal = got["out"]
    assert refusal == "" and all(m["remote_unread"] is True and m["read_again"] is True for m in out["messages"])
    assert "RAW" not in json.dumps(out)
    assert sorted(_asked()) == [5, 6]
    # A second read while the model still holds those two starts no call.
    out, _ = served(*THREAD_GET, CHAT, _summary_thread(6))
    assert sorted(_asked()) == [5, 6] and all(m["remote_unread"] is True for m in out["messages"])
    # The model answers at last: the rows that waited were never sent.
    hold.set()
    _settle()
    time.sleep(0.2)
    assert sorted(_asked()) == [5, 6]
    # The late answers serve the next read from memory; nothing is sent twice.
    monkeypatch.setattr(mp, "TRANSIENT_BUDGET_S", 10)
    out, _ = served(*THREAD_GET, CHAT, _summary_thread(6))
    assert sorted(_asked()) == [1, 2, 3, 4, 5, 6]
    assert all(m["text"].startswith("Sam asks") for m in out["messages"])
    assert _store() == []


def test_a_long_thread_gets_its_newest_rows_first_and_the_rest_at_the_next_read(summary_rule, monkeypatch):
    MODEL["answer"] = ANSWER
    monkeypatch.setattr(mp, "INLINE_MSG_CAP", 2)
    out, _ = served(*THREAD_GET, CHAT, _summary_thread(4))
    assert sorted(_asked()) == [3, 4]
    assert [m.get("remote_unread", False) for m in out["messages"]] == [True, True, False, False]
    out, _ = served(*THREAD_GET, CHAT, _summary_thread(4))
    assert sorted(_asked()) == [1, 2, 3, 4]
    assert all(m["text"].startswith("Sam asks") for m in out["messages"])


def test_a_draft_inside_a_gmail_thread_is_never_shown_to_the_local_model(summary_rule):
    """Gmail marks a draft in a thread by its label alone."""
    MODEL["answer"] = ANSWER
    thread = _summary_thread(3, label_ids=["DRAFT"], body="Message 3. Unsent words. " + RAW)
    out, refusal = served(*THREAD_GET, CHAT, thread)
    assert refusal == "" and sorted(_asked()) == [1, 2]
    assert not any("Unsent words" in c["text"] for c in MODEL["calls"])
    draft = out["messages"][2]
    assert "read_again" not in draft
    assert draft["remote_unread"] is True and draft["text"] == "" and "Unsent" not in json.dumps(out)
    assert mp._gmail_row({"id": "g3", "label_ids": ["INBOX"]}).get("is_draft") is None


def test_a_read_that_was_refused_leaves_nothing_for_the_log(summary_rule):
    """The levels one read decided are logged with that read alone."""
    MODEL["answer"] = ANSWER
    # A served read whose log call never came (the delivery failed).
    first: dict = {}
    out, refusal = mp.release_filter(*GET, CHAT, json.dumps(gmail(frm=SUMMARY), indent=2), first)
    assert refusal == "" and first["levels"] == {"t1": "summary"}
    # The next read of that run and verb printed nothing: it has no row,
    # and never the earlier read's.
    second: dict = {}
    assert mp.release_filter(*GET, CHAT, "", second) == ("", "")
    mp.note_release(*GET, CHAT, "", model="hosted-model-1", decided=second)
    assert rl.read(mp.RELEASES) == [] and second == {}
    # A read the gate refuses holds nothing either.
    refused: dict = {}
    assert mp.release_filter(*GET, CRON, json.dumps(gmail()), refused) == ("", mp.KEPT_REFUSAL)
    assert refused == {}
    # A read with nothing decided is logged from the rows it served.
    mp.note_release(*GET, CHAT, json.dumps(gmail("g2", "t2", frm=PLAIN), indent=2), model="hosted-model-1",
                    decided={})
    assert rl.read(mp.RELEASES)[-1]["levels"] == {"full": 1}


def test_a_view_logged_from_its_rows_keeps_the_level_it_was_served_at(env):
    """A row kept for its thread says so itself once it is a view: the
    log reads that when it has the rows alone."""
    THREADS["t5"] = [gmail("g0", "t5"), gmail("g1", "t5", frm=PLAIN, name="Kim")]
    out, refusal = mp.release_filter(*GET, CHAT, json.dumps(gmail("g1", "t5", frm=PLAIN, name="Kim"), indent=2))
    assert refusal == "" and json.loads(out)["kept_level"] == "Kept on your machine"
    mp.note_release(*GET, CHAT, out, model="hosted-model-1")
    assert rl.read(mp.RELEASES)[-1]["levels"] == {"local": 1}


def test_a_gmail_install_read_through_the_outlook_verbs_is_logged_as_gmail(env, monkeypatch):
    import accounts
    monkeypatch.setattr(accounts, "configured", lambda kind: "gmail")
    OUTLOOK_READ["on"] = True
    try:
        mid = "B" * 60
        rows = _log("graph_actions", "get-message", ["--message-id", mid], CHAT,
                    dict(outlook(mid=mid, conv="d" * 50, frm=PLAIN)))
    finally:
        OUTLOOK_READ["on"] = False
    assert rows[-1]["provider"] == "gmail"


# ── the level comes from every text part a read shows ─────────────────

ASK = "Dear Professor, I am seeking PhD positions in your lab. SECRET-LINE is my number."
HEAD = "On Mon, Nov 2, 2026 at 9:00 AM Morgan <morgan@mail.example.net> wrote:"
SHAPES = {
    "the quote is in the html alone": {"body": "Noon works for me.",
                                       "html": f"<p>Noon works for me.</p><p>{HEAD}</p><blockquote>"
                                               f"{ASK.replace('PhD', '<b>PhD</b>')}</blockquote>"},
    "two html parts around a file": {"body": "<p>Noon works for me.</p>", "html": "<p>Noon works for me.</p>",
                                     "text_parts": ["<p>Noon works for me.</p>",
                                                    f"<p>{ASK.replace(' positions', '<br> positions')}</p>"]},
    "a plain part beside another body": {"body": "Noon works for me.", "html": "",
                                         "text_parts": ["Noon works for me.", ASK]},
}


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("tool", ["gmail_client", "mail_actions"])
@pytest.mark.parametrize("mode", ["enforce", "sealed"])
def test_a_gmail_message_is_decided_from_every_text_the_read_shows(env, shape, tool, mode):
    _write_cfg(env, mail=mode)
    make, get = (gmail, GET) if tool == "gmail_client" else (unified, UNIFIED_GET)
    msg = {**make(frm=PLAIN, name="Kim Reed"), **SHAPES[shape]}
    out, refusal = served(*get, CHAT, msg)
    text = json.dumps(out)
    assert not refusal and "SECRET-LINE" not in text and "whole_score" not in text
    assert pr.plain("local") in text
    assert served(*get, CRON, msg) == (None, mp.KEPT_REFUSAL)
    # The same shapes with nothing of the kind in them are open.
    plain = json.loads(json.dumps(msg).replace("PhD", "good").replace("Professor", "Kim"))
    out, _ = served(*get, CHAT, plain)
    if mode == "enforce":
        assert out == plain
    assert pr.plain("local") not in json.dumps(out)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
