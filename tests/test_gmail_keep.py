"""The keep rules on Gmail reads (mail_privacy.gmail_read, release_filter,
release_precheck): every mediated Gmail read is named, a kept Gmail
message comes back as the keep view an Outlook message gets, a cron lane
loses or is refused what is kept on the machine, the files of kept mail
stay with the mail, and ordinary Gmail mail comes back as the Gmail verb
printed it. Made-up people and domains only; nothing reaches the network,
the local model or the real private dir."""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preprocessor"))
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
        # for one; here that call does nothing. A Gmail read never asks.
        if not OUTLOOK_READ["on"]:
            raise AssertionError("a Gmail read asked the local model for a record")
    monkeypatch.setitem(OUTLOOK_READ, "on", False)
    monkeypatch.setattr(mp, "_inline_records", no_model)
    monkeypatch.setattr(mp, "_ghost", no_model)
    monkeypatch.setattr(mp, "_ghost_record", no_model)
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
    # the reply read alone, with nothing on it of the kept sender, is ordinary mail
    raw = json.dumps(reply, indent=2)
    assert mp.release_filter(*GET, CHAT, raw) == (raw, "")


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
    assert mail_mediator._gate_error(*GET[:2], CRON, boom, GET[2]).startswith("The mail gate failed")
    assert mail_mediator._gate_error(*GET[:2], CHAT, boom, GET[2]) == ""
    assert mail_mediator._gate_error("gmail_client", "list-drafts", CRON, boom, ["list-drafts"]) == ""


# ── the files of kept mail ────────────────────────────────────────────

def test_the_files_of_kept_gmail_mail_stay_with_the_mail(env, monkeypatch):
    asked = []
    box = {"g1": unified("g1"), "g3": unified("g3", frm=FACTS, name="Pat Doe"), "g4": unified("g4", frm=PLAIN)}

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
    # the list of files is a fact: a cron lane gets none of a message kept on the machine
    assert pre("gmail_client", "list-attachments", "g1", CRON) == mp.KEPT_REFUSAL
    assert pre("gmail_client", "list-attachments", "g1", CHAT) == ""
    assert pre("gmail_client", "list-attachments", "g3", CRON) == ""
    # a message or thread read is decided from its own rows, after it ran: no second fetch
    asked.clear()
    assert mp.release_precheck(*GET[:2], GET[2], CRON) == "" and asked == []
    # a message the gate cannot read is refused, for every lane
    monkeypatch.setattr(mp, "_gmail_message", lambda mid, account="": (_ for _ in ()).throw(OSError("down")))
    for run in (CHAT, CRON):
        assert pre("gmail_client", "download-attachment", "g4", run).startswith(
            "The mail gate could not check this read")
    # with the gate off the read runs unchecked, and nothing is fetched for it
    _write_cfg(env, mail="off")
    assert pre("gmail_client", "download-attachment", "g1", CRON) == ""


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


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
