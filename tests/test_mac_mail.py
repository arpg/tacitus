"""The mail on a Mac, read through the accounts seam (mail.backend macos) by
the assistant's mail verbs, against FakeNativeHelper.

Three rules run through it. The Outlook mailbox is never read or changed in
place of the Mac's: each request to Graph is recorded, and none is made. A
verb that does more than read is refused in plain words, before an approval
is spent. And mail kept from hosted models comes back as its record, decided
in the owner's process by the owner's own record of the choice. The client's
own behaviour is in test_native_accounts.py. Made-up mail only."""
import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "preprocessor"))
import accounts  # noqa: E402
import closure  # noqa: E402
import closure_policy  # noqa: E402
import ea_config  # noqa: E402
import graph_actions as ga  # noqa: E402
import graph_client  # noqa: E402
import mail_actions  # noqa: E402
import mail_privacy as mp  # noqa: E402
import mail_routes  # noqa: E402
import native_accounts as na  # noqa: E402
import owner_trust  # noqa: E402
import privacy_rules as pr  # noqa: E402
import remote_llm as rl  # noqa: E402
import sched_pipeline as sp  # noqa: E402
import scheduled_sends as ss  # noqa: E402
import thread_keys  # noqa: E402

ME = "owner@example.edu"
PLAIN = "kim@partner.example.org"
KEPT = "lee.rowan@kept.example.org"
SCOPE = {"backend": {"mail": "macos"},
         "mail": {"accounts": [{"name": "Work", "kind": "exchange", "addresses": [ME]}]}}
REFUSED = "can read the mail on your Mac but cannot write, send or move mail there yet. Do it in Mail."


def _ago(hours):
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
def fake():
    f = na.FakeNativeHelper(read_only=True)
    f.add_account("Work", [ME], ["Inbox", "Sent Items", "Archive", "Drafts", "Deleted Items"])
    m = f.add_message("Work", "Inbox", "<ask-1@partner.example.org>", "Budget review", f"Kim Roe <{PLAIN}>",
                      to=[ME], date=_ago(30), content="Can we review the budget on Thursday?")
    m["attachments"] = [{"id": "1", "name": "budget.pdf", "size": 10, "content_type": "application/pdf"}]
    f.add_message("Work", "Sent Items", "<answer-2@example.edu>", "Re: Budget review", ME, to=[PLAIN],
                  date=_ago(20), content="Yes, Thursday works.", in_reply_to="<ask-1@partner.example.org>",
                  references="<ask-1@partner.example.org>")
    f.add_message("Work", "Inbox", "<kept-3@kept.example.org>", "Results", f"Lee Rowan <{KEPT}>",
                  to=[ME], date=_ago(10), content="The secret word is heliotrope.")
    return f


@pytest.fixture
def asked(monkeypatch):
    """Every request that would leave for Microsoft, which there is none of."""
    seen = []

    def request(method, url, **kw):
        seen.append((method, url))
        raise AssertionError(f"Outlook was asked: {method} {url}")
    monkeypatch.setattr(graph_client, "_direct", request)
    monkeypatch.setattr(graph_client._gate, "request", request)
    monkeypatch.setattr(graph_client._gate, "on", lambda: False)
    return seen


@pytest.fixture
def private(tmp_path, monkeypatch):
    d = tmp_path / "private"
    d.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(d))
    yield d
    ea_config.CONFIG_FILE.unlink(missing_ok=True)


def _resident_says(mail):
    ea_config.CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    ea_config.CONFIG_FILE.write_text(json.dumps({"mail": {"backend": mail}}))


@pytest.fixture
def mac(fake, asked, private, monkeypatch):
    """An owner process whose private copy names the mail on this Mac, while
    ea-config.json, which the resident can write, names Outlook."""
    monkeypatch.setattr(accounts, "is_owner", lambda: True)
    accounts.write_owner_choice({"mail": {"backend": "macos", "account": ""},
                                 "calendar": {"backend": "graph", "account": ""}})
    _resident_says("graph")
    client = na.NativeMailClient(na.NativeHelper(fake), na.scope_from_dict(SCOPE),
                                 na.DraftRegistry(private / na.DRAFTS_FILE), is_resident=lambda: False)
    monkeypatch.setattr(na, "mail_client", lambda: client)
    monkeypatch.setattr(ga, "_user_addresses", lambda: {ME})
    return client


def _run(capsys, *argv):
    """(exit status, the answer) of one verb, as the mediator's child runs it."""
    args = ga.build_parser().parse_args(list(argv))
    try:
        ga.run_verb(args)
        code = 0
    except SystemExit as e:
        code = e.code or 0
    return code, json.loads(capsys.readouterr().out)


def _ids(capsys):
    _code, got = _run(capsys, "search-mail", "--query", "budget")
    row = next(r for r in _rows(got) if "ask-1" in na.message_id_of(r["id"]))
    return row["id"], row["conversation_id"]


def _rows(got):
    return got if isinstance(got, list) else got.get("messages") or got.get("results") or []


# ── the five reads ────────────────────────────────────────────────────

def test_the_five_reads_come_from_the_mac_and_outlook_is_never_asked(mac, asked, capsys):
    mid, conv = _ids(capsys)
    _code, got = _run(capsys, "list-mail", "--folder", "inbox")
    assert {r["subject"] for r in _rows(got)} == {"Budget review", "Results"}
    _code, got = _run(capsys, "get-message", "--message-id", mid)
    assert "review the budget on Thursday" in json.dumps(got) and got["conversation_id"] == conv
    assert [a["name"] for a in got["attachments"]] == ["budget.pdf"]
    _code, got = _run(capsys, "get-conversation", "--conversation-id", conv)
    assert [m["subject"] for m in _rows(got)] == ["Budget review", "Re: Budget review"]
    _code, got = _run(capsys, "get-attachments", "--message-id", mid)
    assert [a["name"] for a in got] == ["budget.pdf"]
    assert asked == []


READS = [("search-mail", "--query", "budget"), ("list-mail", "--folder", "inbox"),
         ("get-message", "--message-id", "{mid}"), ("get-conversation", "--conversation-id", "{conv}"),
         ("get-attachments", "--message-id", "{mid}")]


@pytest.mark.parametrize("argv", READS, ids=lambda a: a[0])
def test_a_read_that_failed_says_so_and_never_looks_empty(mac, fake, asked, capsys, argv):
    mid, conv = _ids(capsys)
    fake.mail_running = False
    _code, got = _run(capsys, *[a.format(mid=mid, conv=conv) for a in argv])
    assert "error" in got and not _rows(got), got
    assert "Your mail was not read, so nothing is known to be missing or answered." in got["error"]
    assert asked == []


def test_a_file_is_opened_in_mail_not_copied(mac, asked, capsys, tmp_path):
    mid, _conv = _ids(capsys)
    out = tmp_path / "budget.pdf"
    code, got = _run(capsys, "download-attachment", "--message-id", mid, "--name-pattern", "budget",
                     "--output", str(out))
    assert code == 1 and got["error"].startswith("This file can be opened in Mail on your Mac.")
    rows, fetch, err = mail_actions._attachment_source("outlook", None, mid)
    assert [r["name"] for r in rows] == ["budget.pdf"] and err == ""
    assert "This file can be opened in Mail on your Mac." in fetch(rows[0])["error"]
    assert not out.exists() and asked == []


# ── every other verb ──────────────────────────────────────────────────

def _verbs():
    parser = ga.build_parser()
    sub = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    return sorted(sub.choices)


ELSEWHERE = [v for v in _verbs() if v not in mail_routes.ON_MAC]


def test_what_runs_on_a_mac_is_this_list():
    """Written out, so a verb joins or leaves the list by a change here too."""
    assert mail_routes.ON_MAC == {
        "search-mail", "list-mail", "get-message", "get-conversation", "get-attachments",
        "download-attachment", "scan-attachments",
        "calendar-view", "get-event", "events-with", "check-tie", "create-event", "update-event",
        "delete-event", "clear-hold",
        "request-confirm", "get-gmail-draft", "send-gmail-draft"}
    assert mail_routes.ON_MAC <= set(_verbs())


@pytest.mark.parametrize("verb", [*ELSEWHERE, "a-verb-added-later"])
def test_every_other_verb_is_refused_before_anything_is_read_or_approved(
        mac, fake, asked, capsys, monkeypatch, verb):
    spent = []
    monkeypatch.setattr(ga, "_validate_and_consume_token", lambda *a, **k: spent.append(a) or {"ok": True})
    before = list(fake.calls)
    args = argparse.Namespace(command=verb, func=lambda a: spent.append(verb), body_file="/nowhere")
    with pytest.raises(SystemExit) as e:
        ga.run_verb(args)
    got = json.loads(capsys.readouterr().out)
    assert e.value.code == 2 and got["status"] == "unsupported" and got["error"].endswith(REFUSED)
    assert spent == [] and fake.calls == before and asked == []


def test_the_mail_commands_give_the_same_refusal(mac, asked, capsys, monkeypatch, tmp_path):
    body = tmp_path / "body.txt"
    body.write_text("Thursday works.")
    for argv in (["create-draft", "--provider", "outlook", "--to", PLAIN, "--subject", "x",
                  "--body-file", str(body)],
                 ["delete-draft", "--provider", "outlook", "--draft-id", "made-up"]):
        monkeypatch.setattr(sys, "argv", ["mail_actions.py", *argv])
        try:
            mail_actions.main()
        except SystemExit:
            pass
        assert REFUSED in capsys.readouterr().out
    assert asked == []


def test_the_entry_point_refuses_from_the_callers_record(asked, private, monkeypatch, capsys):
    """The resident's own call ends before it goes to the mediator."""
    monkeypatch.setattr(accounts, "is_owner", lambda: False)
    _resident_says("macos")
    with pytest.raises(SystemExit):
        mail_routes.refuse_on_mac("create-draft")
    assert json.loads(capsys.readouterr().out)["error"].endswith(REFUSED)
    mail_routes.refuse_on_mac("search-mail")
    mail_routes.refuse_on_mac("draft-states", gmail=True)  # a Gmail account's drafts


def test_the_command_itself_refuses_before_it_calls_the_mediator(private):
    """The whole command, as the assistant runs it: this process mediates
    its mail, and nothing is put in the mediator's queue."""
    _resident_says("macos")
    ea = ea_config.CONFIG_FILE.parent.parent
    env = {**os.environ, "EA_DIR": str(ea), "EA_PRIVATE_DIR": str(private), "EA_FORCE_MEDIATE": "1"}
    queue = ea / "state" / "mail-queue"
    before = sorted(queue.rglob("*")) if queue.exists() else []
    p = subprocess.run([sys.executable, str(ROOT / "preprocessor" / "graph_actions.py"), "get-teams-chats"],
                       env=env, capture_output=True, text=True, timeout=60)
    assert p.returncode == 2 and json.loads(p.stdout)["error"].endswith(REFUSED), p.stderr
    assert (sorted(queue.rglob("*")) if queue.exists() else []) == before


def test_the_residents_process_gets_no_client_for_the_macs_mail(private, monkeypatch):
    _resident_says("macos")
    monkeypatch.setattr(accounts, "is_owner", lambda: False)
    monkeypatch.setenv("EA_FORCE_MEDIATE", "1")
    monkeypatch.setattr(na, "mail_client", lambda: pytest.fail("a client was made"))
    with pytest.raises(PermissionError, match="Mac Mail"):
        accounts.mail()


def test_whether_the_user_sent_a_message_is_asked_of_the_mac(mac, asked):
    """A row with no answer of its own is checked against the Sent mailbox."""
    row = {"from": {"emailAddress": {"address": ME}}, "parentFolderId": "sentitems"}
    assert ga._sent_copy(row, {ME}) == {"sent_copy": True}
    assert ga._sent_copy({**row, "parentFolderId": "inbox"}, {ME}) == {"sent_copy": False}
    assert asked == []


@pytest.mark.parametrize("backend", ["graph", "gmail"])
def test_an_install_on_outlook_or_gmail_is_not_touched(private, monkeypatch, capsys, backend):
    monkeypatch.setattr(accounts, "is_owner", lambda: True)
    accounts.write_owner_choice({"mail": {"backend": backend, "account": ME if backend == "gmail" else ""},
                                 "calendar": {"backend": "graph", "account": ""}})
    _resident_says("macos")
    for verb in _verbs():
        mail_routes.refuse_on_mac(verb)
    assert capsys.readouterr().out == "" and ga.mail_client() is graph_client
    went = []
    monkeypatch.setattr(graph_client._gate, "on", lambda: False)
    monkeypatch.setattr(graph_client, "_direct", lambda m, url, **kw: went.append(url))
    graph_client._http("get", graph_client.GRAPH_URL + "/me/messages")
    assert went == [graph_client.GRAPH_URL + "/me/messages"]


# ── a caller that holds the Outlook client by name ────────────────────

@pytest.mark.parametrize("path", [
    "/me/messages", "/me/mailFolders/inbox/messages?$top=1", "/me/sendMail", "/me/messages/x/move",
    "/users/someone@example.edu/messages", "/me/todo/lists", "/me/people", "/$batch"])
def test_a_request_for_outlook_mail_never_leaves(mac, asked, path):
    for base in (graph_client.GRAPH_URL, graph_client.OUTLOOK_REST_URL):
        with pytest.raises(graph_client.MailIsOnThisMac):
            graph_client._http("get", base + path)
    assert asked == []


@pytest.mark.parametrize("path", [
    "/me", "/me/calendarView?startDateTime=x", "/me/calendar/getSchedule", "/me/events/abc",
    "/me/mailboxSettings", "/users/someone@example.edu/calendarView"])
def test_an_outlook_calendar_beside_the_macs_mail_is_still_read(mac, asked, path):
    with pytest.raises(AssertionError):
        graph_client._http("get", graph_client.GRAPH_URL + path)
    assert len(asked) == 1


def _outlook_choice():
    accounts.write_owner_choice({"mail": {"backend": "graph", "account": ""},
                                 "calendar": {"backend": "graph", "account": ""}})


def test_a_snooze_from_before_waits(mac, asked, monkeypatch, tmp_path):
    monkeypatch.setenv("EA_DIR", str(tmp_path))
    held = tmp_path / "state" / "snoozed-messages.json"
    held.parent.mkdir()
    held.write_text(json.dumps([{"message_id": "m", "conversation_id": "c", "snooze_until": "2020-01-01",
                                 "description": "Budget review"}]))
    before = held.read_bytes()
    assert ga.wake_snoozed_emails()["woken"] == 0
    assert held.read_bytes() == before and asked == []
    _outlook_choice()   # the same file is due on Outlook, so the test reads the one the code reads
    moved = []
    monkeypatch.setattr(ga, "_wake_one", moved.append)
    assert ga.wake_snoozed_emails()["woken"] == 1 and len(moved) == 1


@pytest.fixture
def queued(mac, monkeypatch, tmp_path):
    """A send the user approved on Outlook, due now; (its queue, the notices)."""
    said = []
    key = tmp_path / "send.key"
    key.write_bytes(b"0123456789abcdef0123456789abcdef")
    key.chmod(0o600)
    monkeypatch.setattr(ss, "HMAC_KEY_FILE", key)
    monkeypatch.setattr(ss, "SENDS_FILE", tmp_path / "scheduled-sends.json")
    monkeypatch.setattr(ss, "_post_slack", said.append)
    entry = {"draft_id": "draft-1", "send_after": "2020-01-01T09:00", "description": "Note to Kim",
             "ledger_id": "", "fingerprint": "sha256:" + "ab" * 32}
    entry["confirm_token"] = ss.make_send_token(entry["draft_id"], entry["send_after"], entry["fingerprint"])
    ss._save_sends([entry])
    return said


def test_a_send_from_before_waits_and_says_so_once(queued, asked, monkeypatch):
    for _ in range(ss.MAX_SEND_ATTEMPTS + 2):
        assert ss._check_pass()["remaining"] == 1
    entry, = ss._load_sends()
    assert not entry.get("attempts") and asked == []
    assert len(queued) == 1 and "Mail on this Mac" in queued[0] and "sign" not in queued[0]
    _outlook_choice()
    sent = []
    monkeypatch.setattr(graph_client, "draft_fingerprint", lambda _id: entry["fingerprint"])
    monkeypatch.setattr(graph_client, "send_draft", lambda i, **kw: sent.append(i) or {"status": "sent"})
    assert ss._check_pass()["sent"] == 1 and sent == ["draft-1"] and ss._load_sends() == []


def test_a_send_waits_when_the_choice_of_mail_cannot_be_read(queued, asked, private):
    path = next(p for p in private.iterdir() if p.name == accounts.OWNER_FILE)
    path.write_text("{")
    for _ in range(ss.MAX_SEND_ATTEMPTS + 2):
        assert ss._check_pass()["remaining"] == 1
    assert len(queued) == 1 and asked == []


# ── the scheduling lane, and what may close a row ─────────────────────

def test_the_scheduling_lane_says_that_the_mail_was_not_read(mac, fake, capsys):
    def runner(cmd):
        _code, got = _run(capsys, *cmd[cmd.index("search-mail"):])
        return 0, json.dumps(got), ""
    find = lambda: sp.locate_thread("Follow up with Kim", run_id="r", runner=runner,  # noqa: E731
                                    user={"email": ME, "name": "Owner"}, prompts={})
    assert find()[0]
    fake.mail_running = False
    cid, detail = find()
    assert cid == "" and "Your mail was not read" in detail["need"] and "found no" not in detail["need"]


@pytest.mark.parametrize("row", [
    {"id": "s", "type": "deadline", "closes_on": "submission"}, {"id": "t", "type": "task"},
    {"id": "p", "type": "task", "source": "plugin:made-up"}], ids=lambda r: r["id"])
def test_an_acknowledgement_only_proposes_on_the_macs_mail(mac, monkeypatch, row):
    signal = "inbound_ack:submission-ack"
    monkeypatch.setattr(closure_policy, "state", lambda key: closure.PROMOTED)
    assert closure.tier(signal, row) == closure.PROPOSAL
    assert closure.hill_move(signal, row, "closure_scrubber", closure.PROPOSAL) == ""
    _outlook_choice()
    if row["id"] != "t":
        assert closure.tier(signal, row) == closure.DECISIVE
    else:
        assert closure.hill_move(signal, row, "closure_scrubber", closure.PROPOSAL) == closure.PROMOTED


# ── whose record of the choice counts ─────────────────────────────────

@pytest.mark.parametrize("resident", ["graph", "gmail", "macos"])
def test_the_resident_cannot_change_what_the_owners_process_reads(mac, asked, capsys, resident):
    _resident_says(resident)
    _code, got = _run(capsys, "search-mail", "--query", "budget")
    assert [r["subject"] for r in _rows(got)] and ga.mail_client() is mac and asked == []


def test_the_resident_cannot_turn_the_macs_mail_on(private, monkeypatch):
    monkeypatch.setattr(accounts, "is_owner", lambda: True)
    accounts.write_owner_choice({"mail": {"backend": "graph", "account": ""},
                                 "calendar": {"backend": "graph", "account": ""}})
    _resident_says("macos")
    assert accounts.mail() is graph_client and mail_routes.mac_refusal("create-draft") == ""


# ── mail kept from hosted models ──────────────────────────────────────

@pytest.fixture
def gate(mac, private, monkeypatch):
    monkeypatch.setattr(rl, "_owner", lambda: True)
    monkeypatch.setattr(rl, "_breaker", lambda *a: None)
    monkeypatch.setattr(mp, "_user_addresses", lambda: {ME})
    owner_trust.write_owner_file(private / rl.CONFIG_FILE, json.dumps({
        "endpoint": "https://llm.example.edu/v1", "model": "m-1", "mail": "enforce", "scheduling": "off",
        "shadow_until": "2099-01-01",
        "keep_from_frontier": {"domains": ["kept.example.org"], "addresses": [], "admissions": True},
    }).encode(), mode=0o600)
    monkeypatch.setattr(mp, "_FILE_THREADS", {})
    monkeypatch.setattr(mp, "_SEEN_CONVS", {})
    mp._INDEX_CACHE.update(mtime=None, index=None)
    pr.reset()
    yield
    mp._INDEX_CACHE.update(mtime=None, index=None)
    pr.reset()


@pytest.mark.parametrize("resident", ["graph", "gmail", "macos"])
@pytest.mark.parametrize("run", ["1a2b-c3d4", "cron-morning-1"])
def test_kept_mail_stays_kept_on_every_read(gate, fake, asked, capsys, run, resident):
    _resident_says(resident)
    kept_id = na.message_handle("<kept-3@kept.example.org>")
    _code, row = _run(capsys, "get-message", "--message-id", kept_id)
    assert "heliotrope" in json.dumps(row)  # what the owner's process holds
    conv = row["conversation_id"]
    for argv in (("search-mail", "--query", "heliotrope"), ("list-mail", "--folder", "inbox"),
                 ("get-message", "--message-id", kept_id), ("get-conversation", "--conversation-id", conv)):
        _code, got = _run(capsys, *argv)
        out, refusal = mp.release_filter("graph_actions", argv[0], list(argv), run, json.dumps(got))
        assert "heliotrope" not in out + refusal, argv[0]
        assert out != json.dumps(got) or refusal
        if run == "1a2b-c3d4":  # a chat gets the record, and is told why
            shown = json.loads(out)
            shown = next((r for r in _rows(shown) if r["id"] == kept_id), shown)
            assert shown["kept_level"] and not refusal
    for verb in ("get-attachments", "download-attachment"):
        said = mp.release_precheck("graph_actions", verb, [verb, "--message-id", kept_id], run)
        if verb == "download-attachment":
            assert said == mp.FILES_REFUSAL
        elif run.startswith("cron-"):
            assert said == mp.KEPT_REFUSAL
    assert asked == []


def test_ordinary_mail_is_not_kept(gate, asked, capsys):
    _mid, conv = _ids(capsys)
    argv = ["get-conversation", "--conversation-id", conv]
    _code, got = _run(capsys, *argv)
    out, refusal = mp.release_filter("graph_actions", argv[0], argv, "1a2b-c3d4", json.dumps(got))
    assert not refusal and "kept_level" not in out and asked == []


# ── the row's message, and the doctor ─────────────────────────────────

def test_a_message_id_that_two_messages_carry_finds_neither(mac, fake, asked):
    assert thread_keys._primary() == ("macos", "")
    row, = [m for m in fake.accounts["Work"]["mailboxes"]["Inbox"] if "ask-1" in m["message_id"]]
    line = {"entry_id": "e1", "provider": "macos", "account": "", "message_id": "an-outlook-id", "thread_id": "c",
            "rfc_message_id": "ask-1@partner.example.org", "from_email": PLAIN,
            "message_date": row["date_received"], "mailbox": "inbox", "state": "recorded"}
    assert thread_keys.resolve(mac, line)["answer"] == "moved"
    fake.add_message("Work", "Archive", "<ask-1@partner.example.org>", "Another", "x@other.example.org",
                     to=[ME], date=_ago(5), content="Not the same one.")
    got = thread_keys.resolve(mac, line)
    assert got["answer"] == "ambiguous" and got["message_id"] == ""
    assert asked == []


def test_the_doctor_passes_the_mail_and_names_a_scope_with_no_mail_account(mac, fake):
    row, = [r for r in accounts.doctor_rows({"mail": "macos", "calendar": "graph", "availability": "graph"})
            if r["name"] == "mail backend"]
    assert row["status"] == "PASS"
    helper = na.NativeHelper(fake)
    for scope, want in ((SCOPE, False), ({"backend": {"mail": "macos"}}, True)):
        rows = na.doctor_rows(scope=na.scope_from_dict(scope), helper=helper, platform="darwin")
        said = [r for r in rows if "no Mail account in the scope" in r["detail"]]
        assert bool(said) is want and all(r["status"] == "FAIL" for r in said)
