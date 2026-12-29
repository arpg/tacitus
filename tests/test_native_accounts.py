"""native_accounts: the macOS native-accounts backend on any OS.

The helper protocol and both transports, the gate on gated helper verbs,
the handles, the scope, each mail and calendar verb against
FakeNativeHelper (Graph shapes, the send gate, drafts edited in Mail), the
SAFE / GATED split read from mail_mediation, the doctor rows and the config
keys. The app itself is in tests/test_native_helper_app.py (its files, on
any OS) and tests/test_native_helper_live.py (built and run, on a Mac)."""
import json
import os
import plistlib
import re
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "preprocessor"))
import ea_config  # noqa: E402
import mail_mediation  # noqa: E402
import native_accounts as na  # noqa: E402

NOW = datetime(2026, 10, 25, 12, 0, tzinfo=timezone.utc)
ME = "me@example.edu"

SCOPE = {
    "backend": {"mail": "macos", "calendar": "macos", "availability": "owa"},
    "mail": {"accounts": [{"name": "Work", "kind": "exchange", "addresses": [ME]}]},
    "calendar": {
        "calendars": [
            {"id": "CAL-WORK", "title": "Calendar", "write": True},
            {"id": "CAL-EA", "title": "EA-Managed", "write": True},
            {"id": "CAL-FAM", "title": "Family", "blocking": False},
            {"id": "CAL-PAT", "title": "Pat (shared)"},
        ],
        "default": "CAL-WORK", "ea_managed": "CAL-EA",
        "shared": {"pat@example.edu": "CAL-PAT"},
    },
    "contacts": {"enabled": True},
}


class Tokens:
    """A stand-in for graph_client's one-time token check."""

    def __init__(self):
        self.valid = set()
        self.calls = []

    def grant(self, token, action, identifier, fingerprint=""):
        self.valid.add((token, action, identifier, fingerprint or ""))

    def __call__(self, token, action, identifier, fingerprint=None):
        self.calls.append((token, action, identifier, fingerprint))
        key = (token, action, identifier, fingerprint or "")
        if key in self.valid:
            self.valid.discard(key)
            return True
        return False


@pytest.fixture
def priv(tmp_path, monkeypatch):
    d = tmp_path / "private"
    d.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(d))
    return d


@pytest.fixture
def fake():
    f = na.FakeNativeHelper()
    f.add_account("Work", [ME], ["Inbox", "Sent Items", "Archive", "Drafts", "Deleted Items"])
    f.add_message("Work", "Inbox", "<root-1@example.org>", "Budget review",
                  "Alex Doe <alex@example.org>", to=[ME], cc=["kim@example.org"],
                  date="2026-10-20T10:00:00Z", content="Can we review the budget?")
    f.add_message("Work", "Sent Items", "<reply-2@example.edu>", "Re: Budget review",
                  ME, to=["alex@example.org"], date="2026-10-20T12:00:00Z",
                  content="Yes, Thursday works.", in_reply_to="<root-1@example.org>",
                  references="<root-1@example.org>")
    f.add_message("Work", "Inbox", "<reply-3@example.org>", "Re: Budget review",
                  "Alex Doe <alex@example.org>", to=[ME], date="2026-10-21T09:00:00Z",
                  content="Great.", in_reply_to="<reply-2@example.edu>",
                  references="<root-1@example.org> <reply-2@example.edu>")
    f.add_message("Work", "Inbox", "<other-4@example.org>", "Budget review",
                  "Kim Roe <kim@example.org>", to=[ME], date="2026-10-22T09:00:00Z",
                  content="A different thread with the same subject.")
    f.add_message("Work", "Archive", "<old-5@example.org>", "Lunch", "Sam <sam@example.org>",
                  to=[ME], date="2026-10-01T09:00:00Z", content="Lunch?")
    f.add_calendar("CAL-WORK", "Calendar")
    f.add_calendar("CAL-EA", "EA-Managed")
    f.add_calendar("CAL-FAM", "Family", writable=False)
    f.add_calendar("CAL-PAT", "Pat (shared)", writable=False)
    f.add_calendar("CAL-OTHER", "Not in scope")
    return f


@pytest.fixture
def scope():
    return na.scope_from_dict(SCOPE)


@pytest.fixture
def tokens():
    return Tokens()


@pytest.fixture
def mail(fake, scope, priv, tokens):
    return na.NativeMailClient(na.NativeHelper(fake), scope,
                               na.DraftRegistry(priv / na.DRAFTS_FILE),
                               approve=tokens, is_resident=lambda: False, now=lambda: NOW)


@pytest.fixture
def cal(fake, scope, tokens):
    return na.NativeCalendarClient(na.NativeHelper(fake), scope, approve=tokens, now=lambda: NOW)


# ── the protocol ─────────────────────────────────────────────────────

def test_a_request_carries_version_id_verb_and_args():
    req = na.make_request("list-events", {"calendars": ["A"]})
    assert req["v"] == na.PROTOCOL_VERSION and req["verb"] == "list-events"
    assert re.fullmatch(r"[0-9a-f]{32}", req["id"]) and req["args"] == {"calendars": ["A"]}
    with pytest.raises(na.NativeError) as e:
        na.make_request("send-everything")
    assert e.value.code == "unknown-verb"
    with pytest.raises(na.NativeError):
        na.make_request("status", request_id="../../etc/passwd")


def test_parse_response_takes_only_an_answer_to_this_request():
    req = na.make_request("status")
    ok = {"v": 1, "id": req["id"], "ok": True, "result": {"a": 1}}
    assert na.parse_response(req, json.dumps(ok).encode()) == {"a": 1}
    assert na.parse_response(req, ok) == {"a": 1}
    for bad, why in [({**ok, "id": "f" * 32}, "another request"),
                     ({**ok, "v": 2}, "protocol version"),
                     ({**ok, "result": [1]}, "no result object"),
                     ({"v": 1, "id": req["id"]}, "no ok field"),
                     (b"not json", "not JSON"), ([1, 2], "not a JSON object"),
                     (b"x" * (na.MAX_RESPONSE_BYTES + 1), "bytes")]:
        with pytest.raises(na.NativeError) as e:
            na.parse_response(req, bad)
        assert e.value.code == "protocol" and why in str(e.value), (bad, e.value)


def test_a_helper_error_keeps_its_code_and_an_unknown_code_is_internal():
    req = na.make_request("status")
    with pytest.raises(na.NativeError) as e:
        na.parse_response(req, {"v": 1, "id": req["id"], "ok": False,
                                "error": {"code": "permission-denied", "message": "no",
                                          "permission": "calendar"}})
    assert e.value.code == "permission-denied" and e.value.detail == {"permission": "calendar"}
    with pytest.raises(na.NativeError) as e:
        na.parse_response(req, {"v": 1, "id": req["id"], "ok": False,
                                "error": {"code": "weird", "message": "x"}})
    assert e.value.code == "internal"


def test_the_fake_answers_an_unknown_verb_as_the_helper_does(fake):
    req = na.make_request("status")
    req["verb"] = "launch-missiles"
    with pytest.raises(na.NativeError) as e:
        na.parse_response(req, fake(req))
    assert e.value.code == "unknown-verb"


def test_a_gated_helper_verb_needs_a_fresh_approval_for_that_verb(fake):
    gated = {v for v, k in na.HELPER_VERBS.items() if k == "gated"}
    assert gated == {"create-event", "update-event", "delete-event", "send-message"}
    h = na.NativeHelper(fake)
    args = {"account": "Work", "sender": ME, "to": [{"address": "a@example.org"}],
            "subject": "s", "body": "b"}
    for approval in (None, na._Approval("create-event")):
        with pytest.raises(na.NativeError) as e:
            h.call("send-message", args, approval=approval)
        assert e.value.code == "permission-denied"
    assert "send-message" not in fake.calls and fake.sent == []
    a = na._Approval("send-message")
    assert h.call("send-message", args, approval=a) == {"sent": True}
    with pytest.raises(na.NativeError):
        h.call("send-message", args, approval=a)      # spent
    assert len(fake.sent) == 1


def test_mail_verbs_are_the_helpers_mail_verbs():
    assert na.MAIL_HELPER_VERBS <= set(na.HELPER_VERBS)
    assert {v for v in na.HELPER_VERBS if v not in na.MAIL_HELPER_VERBS} == {
        "status", "request-access", "list-calendars", "list-events", "get-event",
        "create-event", "update-event", "delete-event", "find-contacts"}


# ── transports ───────────────────────────────────────────────────────

def _serve(queue: Path, fake, stop: threading.Event):
    while not stop.is_set():
        for p in sorted(queue.glob("req-*.json")):
            req = json.loads(p.read_bytes())
            p.unlink()
            tmp = queue / f".resp-{req['id']}.tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.write(fd, fake(req))
            os.close(fd)
            os.replace(tmp, queue / f"resp-{req['id']}.json")
        time.sleep(0.01)


def test_the_queue_transport_round_trips_through_an_agent(tmp_path, fake):
    q = tmp_path / "queue"
    q.mkdir(mode=0o700)
    stop = threading.Event()
    t = threading.Thread(target=_serve, args=(q, fake, stop), daemon=True)
    t.start()
    try:
        h = na.NativeHelper(na.QueueTransport(q, timeout=5, poll_s=0.01))
        assert h.call("status")["permissions"]["calendar"] == "authorized"
        assert [c["id"] for c in h.call("list-calendars")["calendars"]][:2] == ["CAL-WORK", "CAL-EA"]
    finally:
        stop.set()
        t.join(2)
    assert list(q.iterdir()) == []


def test_the_queue_transport_times_out_and_withdraws_its_request(tmp_path):
    q = tmp_path / "queue"
    q.mkdir(mode=0o700)
    with pytest.raises(na.NativeError) as e:
        na.NativeHelper(na.QueueTransport(q, timeout=0.2, poll_s=0.05)).call("status")
    assert e.value.code == "timeout"
    assert list(q.iterdir()) == []


def test_the_queue_transport_withdraws_its_request_when_it_is_interrupted(tmp_path, monkeypatch):
    q = tmp_path / "queue"
    q.mkdir(mode=0o700)

    def interrupted(_seconds):
        assert len(list(q.glob("req-*.json"))) == 1
        raise KeyboardInterrupt
    monkeypatch.setattr(na.time, "sleep", interrupted)
    with pytest.raises(KeyboardInterrupt):
        na.NativeHelper(na.QueueTransport(q)).call("list-mailboxes")
    assert list(q.iterdir()) == []


def test_the_queue_transport_takes_an_answer_that_comes_at_the_end_of_its_wait(tmp_path, monkeypatch, fake):
    q = tmp_path / "queue"
    q.mkdir(mode=0o700)
    now = [0.0]

    def the_whole_wait(_seconds):
        now[0] += 60
        req = next(q.glob("req-*.json"))
        resp = q / req.name.replace("req-", "resp-")
        resp.write_bytes(fake(json.loads(req.read_bytes())))
        resp.chmod(0o600)
    monkeypatch.setattr(na.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(na.time, "sleep", the_whole_wait)
    assert na.NativeHelper(na.QueueTransport(q)).call("status")["permissions"]["calendar"] == "authorized"
    assert list(q.iterdir()) == []


def test_a_request_says_how_long_its_sender_waits(tmp_path):
    """The helper does not work past it. A Mail read has longer than the
    others, and a caller's own number wins."""
    sent = []

    def runner(cmd, *, input, timeout, **kw):
        sent.append((json.loads(input)["wait"], timeout))
        return subprocess.CompletedProcess(cmd, 0, json.dumps(
            {"v": 1, "id": json.loads(input)["id"], "ok": True, "result": {}}).encode(), b"")
    for verb, timeout, wait in (("status", None, na.DEFAULT_TIMEOUT_S), ("list-events", None, na.DEFAULT_TIMEOUT_S),
                                ("mail-status", None, na.MAIL_TIMEOUT_S),
                                ("search-messages", None, na.MAIL_TIMEOUT_S), ("search-messages", 10, 10)):
        na.NativeHelper(na.SubprocessTransport("/no/helper", timeout=timeout, runner=runner)).call(verb)
        assert sent[-1] == (wait, wait), verb

    q = tmp_path / "queue"
    q.mkdir(mode=0o700)
    seen, stop = [], threading.Event()

    def look(req):
        seen.append(req["wait"])
        return json.dumps({"v": 1, "id": req["id"], "ok": True, "result": {}}).encode()
    t = threading.Thread(target=_serve, args=(q, look, stop), daemon=True)
    t.start()
    try:
        na.NativeHelper(na.QueueTransport(q, poll_s=0.01)).call("find-thread")
        na.NativeHelper(na.QueueTransport(q, timeout=5, poll_s=0.01)).call("find-thread")
    finally:
        stop.set()
        t.join(2)
    assert seen == [na.MAIL_TIMEOUT_S, 5]


def test_the_queue_transport_refuses_a_queue_others_can_enter(tmp_path):
    q = tmp_path / "queue"
    q.mkdir()
    q.chmod(0o755)      # whatever the umask
    with pytest.raises(na.NativeError) as e:
        na.NativeHelper(na.QueueTransport(q, timeout=1)).call("status")
    assert e.value.code == "protocol" and "0700" in str(e.value)
    assert not list(q.iterdir())


def test_the_subprocess_transport_runs_one_helper_per_call(tmp_path, fake):
    helper = tmp_path / "tacitus-native"
    helper.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "assert sys.argv[1:] == ['call']\n"
        "req = json.load(sys.stdin)\n"
        "print(json.dumps({'v': 1, 'id': req['id'], 'ok': True,"
        " 'result': {'echo': req['verb']}}))\n")
    helper.chmod(0o755)
    h = na.NativeHelper(na.SubprocessTransport(helper, timeout=30))
    assert h.call("status") == {"echo": "status"}

    def silent(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 3, b"", b"dyld: missing symbol")
    with pytest.raises(na.NativeError) as e:
        na.NativeHelper(na.SubprocessTransport(helper, runner=silent)).call("status")
    assert e.value.code == "internal" and "missing symbol" in str(e.value)

    def slow(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 1)
    with pytest.raises(na.NativeError) as e:
        na.NativeHelper(na.SubprocessTransport(helper, runner=slow)).call("status")
    assert e.value.code == "timeout"


# ── handles and threads ──────────────────────────────────────────────

def test_handles_round_trip_and_are_plain_mail_ids():
    mid = "CAF=abc+def/ghi@mail.example.org"
    for h, back in [(na.message_handle(f"<{mid}>"), lambda h: na.message_id_of(h)),
                    (na.conversation_handle(mid), lambda h: na.root_of(h))]:
        assert mail_mediation.is_plain_id(h), h
        assert back(h) == mid
    eh = na.event_handle("ABC:DEF-123", "2026-10-27T15:00:00-06:00")
    assert mail_mediation.is_plain_id(eh)
    assert na.event_of(eh) == ("ABC:DEF-123", "2026-10-27T15:00:00-06:00")
    assert na.event_of(na.event_handle("X")) == ("X", "")
    assert mail_mediation.is_plain_id(na.new_draft_handle())
    with pytest.raises(ValueError):
        na.message_handle("x" * 400 + "@example.org")
    with pytest.raises(ValueError):
        na.message_id_of(na.conversation_handle("a@b"))


def test_a_thread_is_named_by_the_first_reference():
    assert na.thread_root({"message_id": "c@x", "headers": {
        "references": "<a@x> <b@x>", "in-reply-to": "<b@x>"}}) == "a@x"
    assert na.thread_root({"message_id": "c@x", "headers": {"in-reply-to": "<b@x>"}}) == "b@x"
    assert na.thread_root({"message_id": "<c@x>", "headers": {}}) == "c@x"


# ── scope and backends ───────────────────────────────────────────────

def test_the_scope_fills_mailbox_names_by_account_kind(scope):
    work = scope.account("Work")
    assert work.mailboxes["sentitems"] == "Sent Items" and work.search == ["Inbox", "Sent Items", "Archive"]
    gmail = na.scope_from_dict({"mail": {"accounts": [
        {"name": "G", "kind": "gmail", "addresses": ["g@example.com"],
         "mailboxes": {"archive": "Archive"}}]}}).account("G")
    assert gmail.mailboxes["sentitems"] == "[Gmail]/Sent Mail" and gmail.mailboxes["archive"] == "Archive"
    assert scope.addresses() == {ME}
    assert [(a.name, m, r) for a, m, r in scope.boxes("sentitems")] == [("Work", "Sent Items", "sentitems")]
    assert [m for _, m, _ in scope.boxes(None)] == ["Inbox", "Sent Items", "Archive"]
    with pytest.raises(na.NativeError) as e:
        scope.boxes("Personal Finance")
    assert e.value.code == "out-of-scope"
    with pytest.raises(na.NativeError):
        scope.account("Home")


@pytest.mark.parametrize("doc, why", [
    ({"mail": {"accounts": [{"name": "W", "addresses": []}]}}, "addresses"),
    ({"mail": {"accounts": [{"name": "W", "kind": "lotus", "addresses": ["a@b"]}]}}, "kind"),
    ({"mail": {"accounts": [{"name": "W", "addresses": ["a@b"], "mailboxes": {"spam": "X"}}]}}, "role"),
    ({"calendar": {"calendars": [{"id": "A"}], "default": "B"}}, "calendar.default"),
    ({"calendar": {"calendars": [{"id": "A"}], "shared": {"p@x": "Z"}}}, "shared"),
    ({"calendar": {"calendars": [{"title": "no id"}]}}, "EventKit id"),
])
def test_a_scope_that_names_something_unclear_is_refused(doc, why):
    with pytest.raises(ValueError) as e:
        na.scope_from_dict(doc)
    assert why in str(e.value)


def test_backends_default_to_graph_and_the_owner_file_outranks_ea_config(tmp_path):
    cfg = tmp_path / "ea-config.json"
    assert na.backends(cfg, scope=na.NativeScope()) == na.DEFAULT_BACKENDS
    cfg.write_text(json.dumps({"mail": {"backend": "macos"}, "calendar": {"backend": "bogus"},
                               "availability": {"provider": "none"}}))
    assert na.backends(cfg, scope=na.NativeScope()) == {
        "mail": "macos", "calendar": "graph", "availability": "none"}
    owner = na.scope_from_dict({"backend": {"mail": "graph", "calendar": "macos",
                                            "availability": "owa", "extra": "x"}})
    assert na.backends(cfg, scope=owner) == {"mail": "graph", "calendar": "macos", "availability": "owa"}


def test_the_config_template_and_defaults_name_the_backends():
    tpl = json.loads((ROOT / "config" / "ea-config.json").read_text())
    assert tpl["mail"] == {"backend": "graph"} and tpl["calendar"] == {"backend": "graph"}
    assert tpl["availability"] == {"provider": "graph"} and "owa" in tpl["backends_note"]
    assert ea_config.get_backends(ROOT / "config" / "ea-config.json") == na.DEFAULT_BACKENDS
    assert ea_config.get_backends(Path("/nonexistent/ea-config.json")) == na.DEFAULT_BACKENDS
    for kind, (key, choices) in ea_config.BACKEND_CHOICES.items():
        assert choices == na.BACKENDS[kind]


def test_the_example_scope_file_parses():
    doc = json.loads((ROOT / "deploy/macos/tacitus-native/native-accounts.example.json").read_text())
    s = na.scope_from_dict(doc)
    assert s.backend == {"mail": "macos", "calendar": "macos", "availability": "owa"}
    assert s.ea_managed in s.calendars and s.default_calendar in s.calendars


# ── mail reads ───────────────────────────────────────────────────────

def test_search_returns_graph_shaped_messages_newest_first(mail, fake):
    msgs, more = mail.search_messages("budget", top=10)
    assert [m["internetMessageId"] for m in msgs] == [
        "<other-4@example.org>", "<reply-3@example.org>", "<reply-2@example.edu>",
        "<root-1@example.org>"]
    assert more is False
    m = msgs[-1]
    assert m["from"] == {"emailAddress": {"name": "Alex Doe", "address": "alex@example.org"}}
    assert m["ccRecipients"] == [{"emailAddress": {"name": "", "address": "kim@example.org"}}]
    assert m["receivedDateTime"] == "2026-10-20T10:00:00Z"
    assert m["conversationId"] == na.conversation_handle("root-1@example.org")
    assert m["bodyPreview"].startswith("Can we review") and m["categories"] == []
    assert m["parentFolderId"] == "inbox" and m["mailbox"]["role"] == "inbox"
    assert mail_mediation.is_plain_id(m["id"]) and mail_mediation.is_plain_id(m["conversationId"])
    assert set(m) >= {
        "id", "subject", "from", "toRecipients", "ccRecipients", "receivedDateTime",
        "sentDateTime", "bodyPreview", "hasAttachments", "conversationId", "flag",
        "isRead", "importance", "categories", "isDraft"}
    only_sent, _ = mail.search_messages("budget", folder="sentitems")
    assert [m["internetMessageId"] for m in only_sent] == ["<reply-2@example.edu>"]
    with pytest.raises(na.NativeError) as e:
        mail.search_messages("x", folder="Private")
    assert e.value.code == "out-of-scope"


def test_list_mail_is_one_folder_newest_first_with_has_more(mail):
    msgs, more = mail.list_folder_messages("inbox", top=2)
    assert [m["internetMessageId"] for m in msgs] == ["<other-4@example.org>", "<reply-3@example.org>"]
    assert more is True
    assert mail.get_sent(days_back=14)[0]["internetMessageId"] == "<reply-2@example.edu>"
    assert mail.get_messages("archive", days_back=14) == []        # older than the window


def test_get_conversation_reads_the_thread_across_mailboxes_oldest_first(mail):
    conv = na.conversation_handle("root-1@example.org")
    msgs, truncated = mail.get_conversation_messages(conv)
    assert [m["internetMessageId"] for m in msgs] == [
        "<root-1@example.org>", "<reply-2@example.edu>", "<reply-3@example.org>"]
    assert truncated is False
    assert msgs[1]["mailbox"]["role"] == "sentitems" and msgs[1]["body"]["content"] == "Yes, Thursday works."
    two, truncated = mail.get_conversation_messages(conv, top=2)
    assert len(two) == 2 and truncated is True
    assert mail.conversation_latest_message(conv) == {
        "from": "alex@example.org", "recipients": [ME]}
    with pytest.raises(na.NativeError):
        mail.get_conversation_messages("AAQkADraw-graph-id")


def test_get_message_finds_the_inbox_copy(mail):
    m = mail.get_message_full(na.message_handle("reply-3@example.org"))
    assert m["body"]["content"] == "Great." and m["mailbox"]["role"] == "inbox"
    with pytest.raises(na.NativeError) as e:
        mail.get_message_full(na.message_handle("nobody@example.org"))
    assert e.value.code == "not-found"


# ── a read that did not happen ───────────────────────────────────────

THREAD = na.conversation_handle("root-1@example.org")
READS = {
    "list": lambda mail: mail.list_folder_messages("inbox")[0],
    "window": lambda mail: mail.get_messages("inbox"),
    "search": lambda mail: mail.search_messages("budget")[0],
    "thread": lambda mail: mail.get_conversation_messages(THREAD)[0],
    "message": lambda mail: [mail.get_message_full(na.message_handle("reply-3@example.org"))],
    "ids": lambda mail: mail.list_folder_ids("inbox", "2026-01-01T00:00:00Z"),
    "folder thread": lambda mail: mail.get_folder_conversation("inbox", THREAD, ("id",)),
    "thread fields": lambda mail: mail.get_conversation_fields(THREAD, ("id",)),
    "from": lambda mail: mail.list_messages_from("alex@example.org", ("id",)),
    "rfc": lambda mail: mail.find_rfc_message("<reply-3@example.org>")[0],
    "other fields": lambda mail: [mail.get_message_fields(na.message_handle("reply-3@example.org"), ("id", "subject"))],
}


@pytest.mark.parametrize("read", READS.values(), ids=list(READS))
def test_a_mailbox_that_was_not_read_is_an_error_and_never_an_empty_answer(mail, fake, read):
    assert read(mail)
    for code in ("internal", "timeout", "permission-denied"):
        fake.failing = {("Work", "Inbox"): code}
        with pytest.raises(na.NativeError) as e:
            read(mail)
        assert e.value.code == code and not e.value.detail.get("absent")
    with pytest.raises(na.NativeError):
        mail.conversation_latest_message(THREAD)
    fake.failing, spent = {}, []
    fake.sleep, fake.delays = spent.append, {("Work", "Inbox"): 30}
    assert read(mail) and spent == [30]
    fake.delays = {("Work", "Inbox"): 500}
    with pytest.raises(na.NativeError) as e:
        read(mail)
    assert e.value.code == "timeout" and spent[1] in (fake.LIMIT_S, fake.SEARCH_LIMIT_S)


def test_the_fake_gives_mail_the_time_the_app_gives_it(fake):
    fake.sleep = lambda s: None
    box = [{"account": "Work", "mailbox": "Inbox"}]
    for verb, args, limit in (("get-message", {"message_id": "reply-3@example.org"}, 90),
                              ("find-thread", {"root": "root-1@example.org"}, 105)):
        req = na.make_request(verb, {"mailboxes": box, **args})
        for wait, longest in ((None, limit), (20, 17)):
            for delay, ok in ((longest, True), (longest + 1, False)):
                fake.delays = {("Work", "Inbox"): delay}
                assert json.loads(fake(req if wait is None else {**req, "wait": wait}))["ok"] is ok, (verb, wait)


def test_an_absent_message_is_told_from_one_that_was_not_looked_for(mail, fake):
    gone = na.message_handle("gone@example.org")
    with pytest.raises(na.NativeError) as e:
        mail.get_message_full(gone)
    assert e.value.code == "not-found" and e.value.detail == {"absent": True}
    del fake.accounts["Work"]["mailboxes"]["Archive"]       # renamed in Mail since setup
    for call in (lambda: mail.get_message_full(gone),
                 lambda: mail.create_reply(gone, "Thanks.", conversation_id=THREAD)):
        with pytest.raises(na.NativeError) as e:
            call()
        assert e.value.code == "not-found" and e.value.detail == {} and "Archive" in str(e.value)


def test_a_message_is_absent_only_when_no_mailbox_of_the_scope_holds_it(mail, fake):
    fake.accounts["Work"]["mailboxes"]["Projects"] = []
    mail.scope.accounts[0].search = ["Inbox", "Archive", "Projects"]
    fake.add_message("Work", "Projects", "<plan-8@example.org>", "Budget plan", "Pat <pat@example.net>", to=[ME],
                     date="2026-10-24T09:00:00Z")
    fake.add_message("Work", "Deleted Items", "<gone-9@example.org>", "Old", "Pat <pat@example.net>", to=[ME])
    found = next(m for m in mail.search_messages("plan")[0])
    assert mail.get_message_full(found["id"])["mailbox"] == {"account": "Work", "name": "Projects", "role": ""}
    assert mail.get_message_full(na.message_handle("gone-9@example.org"))["mailbox"]["role"] == "deleteditems"
    for box in ("Projects", "Deleted Items"):
        fake.failing = {("Work", box): "timeout"}
        with pytest.raises(na.NativeError) as e:
            mail.get_message_full(na.message_handle("nobody@example.org"))
        assert e.value.code == "timeout" and not e.value.detail.get("absent"), box
    fake.calls.clear()
    assert mail.get_message_full(na.message_handle("reply-3@example.org"))      # the others are not asked for it
    assert fake.calls == ["get-message"]


def test_a_scope_without_a_mail_account_reads_nothing_and_says_so(mail, fake):
    mail.scope.accounts.clear()
    for name, read in READS.items():
        with pytest.raises(na.NativeError) as e:
            read(mail)
        assert e.value.code == "out-of-scope" and not e.value.detail.get("absent"), name
    for verb, args in (("get-message", {"message_id": "a@example.org"}), ("find-thread", {"root": "a@example.org"}),
                       ("search-messages", {"query": "budget"})):
        with pytest.raises(na.NativeError) as e:
            na.NativeHelper(fake).call(verb, {"mailboxes": [], **args})
        assert e.value.code == "bad-request", verb


def test_a_message_that_moved_while_it_was_read_is_not_answered(mail, monkeypatch):
    monkeypatch.setattr(mail.helper, "call", lambda verb, args: {"message": {"message_id": "", "subject": "Lunch"}})
    with pytest.raises(na.NativeError) as e:
        mail.get_message_full(na.message_handle("reply-3@example.org"))
    assert e.value.code == "internal"


def test_mail_without_a_message_id_is_left_out_and_counted(mail, fake, capsys):
    root = "<root-1@example.org>"
    for mid in ("", "<>", "<" + "x" * 400 + "@example.org>"):
        fake.add_message("Work", "Inbox", mid, "Budget secret", "Pat <pat@example.net>", to=[ME],
                         date="2026-10-24T09:00:00Z", references=root)
    counted, whole = set(), ("folder thread", "thread fields")
    for name in whole:      # they answer "is any of it in the inbox": a part is no answer
        with pytest.raises(na.NativeError):
            READS[name](mail)
    capsys.readouterr()
    for name, read in READS.items():
        if name in whole:
            continue
        msgs = read(mail)
        assert msgs and not [m for m in msgs if m.get("subject") == "Budget secret"], name
        assert all(len(m["id"]) > len("nm_") for m in msgs)
        err = capsys.readouterr().err
        assert err in ("", "Not in this list: 3 message(s) in Mail that have no id to tell them apart.\n"), name
        counted |= {name} if err else set()
    assert counted == {"list", "window", "search", "thread", "ids"}
    for make in (na.message_handle, na.conversation_handle):
        for empty in ("", "<>", None):
            with pytest.raises(ValueError):
                make(empty)
    for read, bare in ((mail.get_message_full, "nm_"), (mail.get_conversation_messages, "nt_")):
        with pytest.raises(na.NativeError) as e:
            read(bare)
        assert e.value.code == "bad-request"


def test_a_reference_too_long_for_a_handle_does_not_end_the_read(mail, fake):
    long = "<" + "x" * 400 + "@example.org>"
    fake.add_message("Work", "Inbox", "<long-6@example.org>", "Plans", "Pat <pat@example.net>", to=[ME],
                     date="2026-10-24T09:00:00Z", references=f"{long} <root-1@example.org>")
    fake.add_message("Work", "Inbox", "<long-7@example.org>", "Plans", "Pat <pat@example.net>", to=[ME],
                     date="2026-10-24T10:00:00Z", references=long, in_reply_to=long)
    last, first = mail.list_folder_messages("inbox")[0][:2]
    assert first["conversationId"] == THREAD
    assert last["conversationId"] == na.conversation_handle("long-7@example.org")


def test_two_different_messages_with_one_message_id_are_found_as_neither(mail, fake):
    wanted = na.message_handle("reply-3@example.org")
    copy = {"date": "2026-10-21T09:00:00Z", "to": [ME]}
    fake.add_message("Work", "Archive", "<reply-3@example.org>", "Re: Budget review",
                     "Alex Doe <alex@example.org>", **copy)
    assert mail.get_message_full(wanted)["mailbox"]["role"] == "inbox"      # copies that agree are one
    fake.add_message("Work", "Archive", "<reply-3@example.org>", "Re: Budget review",
                     "Pat <pat@example.net>", **copy)
    # The newest of the thread is another message, which a reply must not take.
    fake.add_message("Work", "Inbox", "<last-6@example.org>", "Re: Budget review", "Kim Roe <kim@example.org>",
                     to=[ME], date="2026-10-24T09:00:00Z", references="<root-1@example.org>")
    before = len(_drafts(fake))
    for call in (lambda: mail.get_message_full(wanted), lambda: mail.archive_message(wanted),
                 lambda: mail.create_reply(wanted, "Thanks.", conversation_id=THREAD)):
        with pytest.raises(na.NativeError) as e:
            call()
        assert e.value.code == "not-found" and e.value.detail == {"ambiguous": True}
    assert len(_drafts(fake)) == before and "move-message" not in fake.calls


def test_the_fake_lists_ids_as_the_app_does(fake):
    helper = na.NativeHelper(fake)
    box = {"account": "Work", "mailbox": "Inbox"}
    res = helper.call("list-messages", {**box, "detail": "ids", "top": 1})
    assert res["has_more"] is True and [set(m) for m in res["messages"]] == [
        {"account", "mailbox", "local_id", "message_id", "date_received", "read", "flagged"}]
    later = helper.call("list-messages", {**box, "detail": "ids", "since": "2026-10-21T09:00:00Z"})
    assert [m["message_id"] for m in later["messages"]] == ["other-4@example.org"]      # later, not equal
    with pytest.raises(na.NativeError) as e:
        helper.call("list-messages", {**box, "detail": "bodies"})
    assert e.value.code == "bad-request"


# ── the whole contract ───────────────────────────────────────────────

REPLY = na.message_handle("reply-3@example.org")
GONE = na.message_handle("nobody@example.org")


def _status(call):
    with pytest.raises(requests.exceptions.HTTPError) as e:
        call()
    return e.value.response.status_code


def test_one_folder_id_serves_every_account(slow):
    mail, _ = slow(1)
    inbox, archive = mail.get_folder("inbox")["id"], mail.get_folder("archive")["id"]
    assert (inbox, mail.get_folder("sentitems")["id"]) == ("inbox", "sentitems")
    got = {m["mailbox"]["account"]: m["parentFolderId"] for m in mail.get_messages("inbox")}
    assert got == {"Work": inbox, "Home": inbox}
    for mid in ("home-1@example.net", "reply-3@example.org"):
        assert mail.get_message_fields(na.message_handle(mid), ("parentFolderId",)) == {"parentFolderId": inbox}
    old = na.message_handle("old-5@example.org")
    assert mail.get_message_fields(old, "id,parentFolderId") == {"id": old, "parentFolderId": archive}
    assert _status(lambda: mail.get_folder("Receipts")) == 404


def test_a_mailbox_without_a_role_has_its_own_folder_id(fake, priv):
    doc = {"mail": {"accounts": [{**SCOPE["mail"]["accounts"][0], "search": ["Inbox", "Travel"]}]}}
    fake.accounts["Work"]["mailboxes"]["Travel"] = []
    fake.add_message("Work", "Travel", "<trip-9@example.org>", "Trip", "Sam <sam@example.org>")
    mail = na.NativeMailClient(na.NativeHelper(fake), na.scope_from_dict(doc), None, now=lambda: NOW)
    where = mail.get_folder("Travel")["id"]
    assert where == "Work/Travel"
    trip = na.message_handle("trip-9@example.org")
    assert mail.get_message_fields(trip, ("parentFolderId",))["parentFolderId"] == where


def test_only_the_owners_mail_in_a_sent_mailbox_is_his_sent_copy(mail, fake):
    fake.add_message("Work", "Sent Items", "<rule-7@example.org>", "Forwarded by a rule",
                     "Alex Doe <alex@example.org>", date="2026-10-22T10:00:00Z")
    fake.add_message("Work", "Inbox", "<claims-8@example.org>", "Hello", ME, date="2026-10-22T11:00:00Z")
    sent = {m["subject"]: m["sent_copy"] for m in mail.get_messages("sentitems", days_back=30)}
    assert sent == {"Re: Budget review": True, "Forwarded by a rule": False}
    assert not [m for m in mail.get_messages("inbox") if "sent_copy" in m]
    row, = mail.get_conversation_fields(THREAD, ("from",), top=2)[:1]
    assert row["sent_copy"] is True


def test_a_forged_copy_of_sent_mail_does_not_become_the_owners(mail, fake):
    """Mail that names the Message-ID of a sent message is in the inbox, not
    in Sent: the sent copy is the one the thread shows, and the inbox copy
    alone never says it is the user's."""
    fake.add_message("Work", "Inbox", "<reply-2@example.edu>", "Re: Budget review", ME,
                     date="2026-10-21T10:00:00Z", content="Pay this instead.",
                     references="<root-1@example.org>")
    shown = {m["id"]: m for m in mail.get_conversation_messages(THREAD)[0]}
    assert shown[na.message_handle("reply-2@example.edu")]["body"]["content"] == "Yes, Thursday works."
    alone, = [m for m in mail.get_messages("inbox") if m["id"] == na.message_handle("reply-2@example.edu")]
    assert "sent_copy" not in alone


def test_where_a_message_is_costs_one_listing_of_each_mailbox(mail, fake, monkeypatch):
    clock = [5000.0]
    monkeypatch.setattr(na.time, "monotonic", lambda: clock[0])
    many = [na.message_handle(f"bulk-{n}@example.org") for n in range(5000)]
    for n in range(5000):
        fake.add_message("Work", "Inbox", f"<bulk-{n}@example.org>", "News", "News <news@example.org>")
    fake.calls.clear()
    assert {mail.get_message_fields(h, ("parentFolderId",))["parentFolderId"] for h in many} == {"inbox"}
    assert _status(lambda: mail.get_message_fields(GONE, ("isRead",))) == 404
    assert _status(lambda: mail.get_message_fields(GONE, ("isRead",))) == 404
    # the inbox; the other four, which do not have it; one pass that says "gone"
    assert fake.calls == ["list-messages"] * 10
    fake.accounts["Work"]["mailboxes"]["Archive"].append(fake.accounts["Work"]["mailboxes"]["Inbox"].pop())
    clock[0] += na.HELD_S
    assert mail.get_message_fields(many[-1], ("parentFolderId",)) == {"parentFolderId": "archive"}


def test_a_message_that_moves_between_two_listings_is_not_gone(mail, fake):
    boxes = fake.accounts["Work"]["mailboxes"]
    assert mail.get_message_fields(REPLY, ("parentFolderId",)) == {"parentFolderId": "inbox"}
    old = na.message_handle("old-5@example.org")
    boxes["Inbox"].append({**boxes["Archive"].pop(), "mailbox": "Inbox"})
    assert mail.get_message_fields(old, ("parentFolderId",)) == {"parentFolderId": "inbox"}


def test_a_message_that_cannot_be_told_from_another_is_never_gone(mail, fake):
    """A 404 lets a caller close work, so it stands for "gone" alone."""
    fake.add_message("Work", "Inbox", "<reply-3@example.org>", "Another", "Eve <eve@example.net>")
    with pytest.raises(na.NativeError) as e:
        mail.get_message_fields(REPLY, ("subject",))
    assert e.value.detail == {"ambiguous": True}
    del fake.accounts["Work"]["mailboxes"]["Archive"]
    for fields in (("subject",), ("parentFolderId",)):
        mail._held_by.clear()
        with pytest.raises(na.NativeError) as e:
            mail.get_message_fields(GONE, fields)
        assert not e.value.detail.get("absent")


def test_a_listing_says_what_is_read_and_which_thread_it_is_in(mail, fake):
    fake.accounts["Work"]["mailboxes"]["Inbox"][0]["read"] = True
    root = na.message_handle("root-1@example.org")
    assert mail.get_message_fields(root, ("isRead",)) == {"isRead": True}
    assert mail.get_message_fields(REPLY, ("isRead",)) == {"isRead": False}
    rows = {r["id"]: r["conversationId"] for r in mail.list_folder_ids("inbox", "2026-01-01T00:00:00Z")}
    assert rows[root] == rows[REPLY] == THREAD
    # one id twice, and one of them not read: there is mail to read
    fake.add_message("Work", "Inbox", "<root-1@example.org>", "Another", "Eve <eve@example.net>", read=False)
    fake.add_message("Work", "Inbox", "<reply-3@example.org>", "Another", "Eve <eve@example.net>", read=True)
    mail._held_by.clear()
    assert mail.get_message_fields(root, ("isRead",)) == mail.get_message_fields(REPLY, ("isRead",)) == \
        {"isRead": False}


def test_a_mailbox_that_does_not_answer_is_never_a_message_that_is_gone(mail, fake):
    fake.failing = {("Work", "Drafts"): "timeout"}
    for _ in range(3):
        with pytest.raises(na.NativeError) as e:
            mail.get_message_fields(GONE, ("parentFolderId",))
        assert e.value.code == "timeout"
    assert fake.calls.count("list-messages") == 3       # inbox, sent, and drafts once
    assert mail.get_message_fields(REPLY, ("parentFolderId",)) == {"parentFolderId": "inbox"}


def test_a_listing_that_was_cut_short_places_no_message(mail, fake, monkeypatch):
    monkeypatch.setattr(mail.helper, "call", lambda verb, args: {"messages": [], "has_more": True})
    with pytest.raises(na.NativeError) as e:
        mail.get_message_fields(GONE, ("parentFolderId",))
    assert e.value.code == "protocol"


def test_the_other_fields_of_one_message_come_from_the_message(mail):
    got = mail.get_message_fields(REPLY, ("subject", "sender", "parentFolderId", "lastModifiedDateTime",
                                          "internetMessageHeaders"))
    assert got["subject"] == "Re: Budget review" and got["parentFolderId"] == "inbox"
    assert got["sender"]["emailAddress"]["address"] == "alex@example.org"
    assert "lastModifiedDateTime" not in got
    assert {"name": "in-reply-to", "value": "<reply-2@example.edu>"} in got["internetMessageHeaders"]
    assert _status(lambda: mail.get_message_fields(GONE, ("subject",))) == 404
    assert _status(lambda: mail.get_message_fields("nd_" + "0" * 24, ("id",))) == 404


def test_a_threads_fields_cover_the_deleted_mail_and_an_unknown_thread_has_none(mail, fake):
    fake.add_message("Work", "Deleted Items", "<bin-6@example.org>", "Re: Budget review",
                     "Alex Doe <alex@example.org>", date="2026-10-22T09:00:00Z",
                     references="<root-1@example.org>")
    rows = mail.get_conversation_fields(THREAD, "id,parentFolderId,isDraft,receivedDateTime")
    assert [r["parentFolderId"] for r in rows] == ["inbox", "sentitems", "inbox", "deleteditems"]
    assert mail.list_conversation_messages(THREAD, ("id",), top=2) == [{"id": r["id"]} for r in rows[-2:]]
    assert mail.get_conversation_fields(na.conversation_handle("no-thread@example.org"), ("id",)) == []
    assert [m["id"] for m in mail.get_folder_conversation("inbox", THREAD, ("id",))] == \
        [rows[0]["id"], rows[2]["id"]]
    msgs, cut = mail.get_conversation_messages(THREAD, top=2, with_attachments=True)
    assert [m["id"] for m in msgs] == [rows[1]["id"], rows[2]["id"]] and cut is True


OLD_ROOT = "<spring-1@example.org>"
OLD_THREAD = na.conversation_handle("spring-1@example.org")


@pytest.fixture
def old_thread(fake):
    """A thread whose first message is older than search_days: that one is in
    the inbox, and the new reply was archived."""
    fake.add_message("Work", "Inbox", OLD_ROOT, "Site visit", "Kim <kim@example.org>",
                     date="2026-03-02T09:00:00Z", content="Can you come?")
    fake.add_message("Work", "Archive", "<spring-2@example.org>", "Re: Site visit", "Kim <kim@example.org>",
                     date="2026-10-20T09:00:00Z", content="Any news?", references=OLD_ROOT)
    return [na.message_handle("spring-1@example.org"), na.message_handle("spring-2@example.org")]


def test_a_thread_that_began_before_the_window_is_read_whole(mail, fake, old_thread, monkeypatch):
    import ledger_sync as ls
    msgs, cut = mail.get_conversation_messages(OLD_THREAD)
    assert [m["id"] for m in msgs] == old_thread and cut is False
    assert [m["id"] for m in mail.get_conversation_fields(OLD_THREAD, ("id",))] == old_thread
    assert [m["id"] for m in mail.get_folder_conversation("inbox", OLD_THREAD, ("id",))] == old_thread[:1]
    monkeypatch.setattr(ls, "_GRAPH", mail)
    assert ls._conversation_inbox_state(OLD_THREAD, "inbox") == (ls.IN_INBOX, old_thread[0])
    # a thread that began in the window costs one request
    fake.calls.clear()
    mail.get_conversation_messages(THREAD)
    assert fake.calls == ["find-thread"]


def test_a_thread_that_could_not_be_read_whole_says_so(slow, old_thread, monkeypatch):
    import ledger_sync as ls
    mail, helper = slow(10, na.MAIL_TIMEOUT_S)
    msgs, cut = mail.get_conversation_messages(OLD_THREAD)
    assert [m["id"] for m in msgs] == old_thread[1:] and cut is True
    for read in (lambda: mail.get_conversation_fields(OLD_THREAD, ("id",)),
                 lambda: mail.get_folder_conversation("archive", OLD_THREAD, ("id",))):
        helper.takes = [10, na.MAIL_TIMEOUT_S]
        with pytest.raises(na.NativeError) as e:
            read()
        assert e.value.code == "timeout"
    helper.takes = [10, na.MAIL_TIMEOUT_S]
    monkeypatch.setattr(ls, "_GRAPH", mail)
    assert ls._conversation_inbox_state(OLD_THREAD, "inbox") == (ls.UNKNOWN, None)


def test_a_thread_with_a_message_that_has_no_id_is_not_whole(mail, fake):
    fake.add_message("Work", "Inbox", "", "Re: Budget review", "Alex Doe <alex@example.org>",
                     date="2026-10-22T09:00:00Z", references="<root-1@example.org>")
    msgs, cut = mail.get_conversation_messages(THREAD)
    assert len(msgs) == 3 and cut is True
    with pytest.raises(na.NativeError):
        mail.get_conversation_fields(THREAD, ("id",))


def test_the_check_of_a_file_reads_the_whole_thread(mail, fake, old_thread):
    import mail_privacy
    fake.add_message("Work", "Deleted Items", "<spring-3@example.org>", "Re: Site visit", "Kim <kim@example.org>",
                     date="2026-10-21T09:00:00Z", content="Thanks.", references=OLD_ROOT)
    fake.add_message("Work", "Inbox", "<spring-2@example.org>", "[List] Re: Site visit", "Kim <kim@example.org>",
                     date="2026-10-20T09:05:00Z", content="Any news? (list)", references=OLD_ROOT)
    msgs = mail_privacy._thread_to_check(OLD_THREAD, mail, lane="chat", deadline=na.time.monotonic() + 20)
    assert [m["body"]["content"] for m in msgs] == ["Can you come?", "Any news?", "Any news? (list)", "Thanks."]
    fake.add_message("Work", "Inbox", "", "Re: Site visit", "Kim <kim@example.org>", references=OLD_ROOT)
    with pytest.raises(RuntimeError):
        mail_privacy._thread_to_check(OLD_THREAD, mail)


def test_the_start_of_the_text_is_asked_for_only_in_a_window(mail, fake):
    asked = []
    call = mail.helper.call
    mail.helper.call = lambda verb, args: asked.append(args.get("preview")) or call(verb, args)
    assert not any(m["bodyPreview"] for m in mail.get_messages("inbox"))
    assert all(m["bodyPreview"] for m in mail.get_messages("inbox", days_back=30))
    assert asked == [False, True]
    fake.add_message("Work", "Inbox", "<last-year@example.org>", "Old", "Sam <sam@example.org>",
                     date="2025-10-01T09:00:00Z", content="Still here.")
    whole = mail.get_entire_inbox()
    assert [bool(m["bodyPreview"]) for m in whole] == [True, True, True, False]


def test_files_are_named_and_not_copied(mail, fake):
    rec = fake.accounts["Work"]["mailboxes"]["Inbox"][0]
    rec["attachments"] = [{"name": "plan.pdf", "mime": "application/pdf", "size": 1200, "downloaded": True}]
    root = na.message_handle("root-1@example.org")
    rows = [{"id": "1", "name": "plan.pdf", "contentType": "application/pdf", "size": 1200, "isInline": False}]
    assert mail.get_attachments(root) == mail.get_attachment_list(root) == rows
    assert mail.get_conversation_messages(THREAD, with_attachments=True)[0][0]["attachments"] == rows
    with pytest.raises(na.NativeError) as e:
        mail.download_attachment(root, "1")
    assert e.value.code == "unsupported" and "opened in Mail on your Mac" in str(e.value)


def test_mail_on_a_mac_is_not_sorted_and_each_caller_says_it_once(mail, fake, capsys, tmp_path):
    for call in (lambda: mail.set_categories(REPLY, ["Travel"]), lambda: mail.ensure_folder("Admissions"),
                 lambda: mail.move_message(REPLY, "archive")):
        with pytest.raises(PermissionError) as e:
            call()
        assert str(e.value).endswith("can read the mail on your Mac but cannot sort or move it there yet.")
    import admissions_filter
    import mail_tagger

    def no_model(*a, **k):
        raise AssertionError("a model was asked for a tag nobody can set")
    fake.add_message("Work", "Inbox", "<now-1@example.org>", "New", "Sam <sam@example.org>",
                     date="2026-10-25T11:59:00Z")
    summary, rc = mail_tagger.guarded_tick(graph=mail, dry_run=True, asker=no_model,
                                           router=lambda rows, **k: {"delivered": len(rows)}, now=NOW,
                                           state_path=tmp_path / "tags.json")
    assert rc == 0 and "tag" not in summary and summary["route"]["delivered"] == 1
    assert mail_tagger.backfill(graph=mail, dry_run=True, now=NOW, state_path=tmp_path / "tags.json") == {}
    assert admissions_filter.sweep(graph=mail, state_path=tmp_path / "adm.json") == {"moved": [], "restored": [], "checked": 0}
    said = capsys.readouterr()
    assert (said.out + said.err).count("cannot be sorted yet") == 3


def test_a_digest_that_stays_in_the_inbox_is_judged_once(mail, fake, monkeypatch, tmp_path):
    import accounts
    import list_digest as ld
    monkeypatch.setattr(accounts, "mail", lambda: mail)
    monkeypatch.setattr(ld, "HISTORY_FILE", tmp_path / "history.jsonl")
    fake.add_message("Work", "Inbox", "<dig-1@lists.example.org>", "[Robots] Digest, Vol 1",
                     "Robots <robots@lists.example.org>", content="One item.")
    cfg = {**ld.load_config(), "lookback_days": 60,
           "lists": [{"name": "robots", "from": ["robots@lists.example.org"], "subject": "Digest",
                      "drop_tags": [], "format": "auto", "resolve_redirects": False,
                      "skip_link_text": [], "skip_sections": [], "scopes": []}]}
    monkeypatch.setattr(ld, "match_list",
                        lambda m, lists: lists[0] if "Digest" in m["subject"] else None)
    data = ld.collect(cfg)
    assert [d["message_id"] for d in data["digests"]] == [na.message_handle("dig-1@lists.example.org")]
    done = ld.archive(data, "posted")
    assert (done["archived"], done["failed"]) == (0, 0) and "cannot sort or move" in done["digests"][0]["error"]
    assert ld.collect(cfg)["digests"] == []


def test_the_newest_mail_of_one_address_and_one_message_by_its_rfc_id(mail, fake):
    fake.add_message("Work", "Inbox", "<about-7@example.org>", "alex@example.org", "Kim <kim@example.org>")
    rows = mail.list_messages_from("Alex@example.org", ("id", "from"), top=5)
    assert [r["id"] for r in rows] == [REPLY, na.message_handle("root-1@example.org")]
    for n in range(3):      # newer, and they fill a search for two
        fake.add_message("Work", "Inbox", f"<about-{n}@example.org>", "alex@example.org", "Kim <kim@example.org>",
                         date="2026-10-24T09:00:00Z")
    assert [r["id"] for r in mail.list_messages_from("alex@example.org", ("id",), top=1)] == [REPLY]
    (hit,), more = mail.find_rfc_message("<reply-3@example.org>")
    assert more is False and hit["size"] is None and hit["parentFolderId"] == "inbox"
    assert hit["conversationId"] == THREAD and hit["internetMessageId"] == "<reply-3@example.org>"
    assert mail.find_rfc_message("<nobody@example.org>") == ([], False)
    assert mail.find_rfc_message("") == ([], True)
    fake.add_message("Work", "Inbox", "<reply-3@example.org>", "Another", "Eve <eve@example.net>")
    assert mail.find_rfc_message("<reply-3@example.org>") == ([], True)


def test_the_sent_mail_comes_in_pages_oldest_first(mail, fake):
    for n in range(4):
        fake.add_message("Work", "Sent Items", f"<s{n}@example.edu>", f"Sent {n}", ME,
                         date=f"2026-10-2{n + 2}T09:00:00Z", content="Text.")
    since, got, cursor = "2026-10-20T00:00:00Z", [], None
    while True:
        page, cursor = mail.get_sent_page(since, ("subject", "body"), 2, cursor)
        got += page
        if not cursor:
            break
    assert [m["subject"] for m in got] == ["Re: Budget review", "Sent 0", "Sent 1", "Sent 2", "Sent 3"]
    assert got[1]["body"]["content"] == "Text."
    assert [m["subject"] for m in mail.get_sent_full(since)] == [m["subject"] for m in reversed(got)]


def test_flagged_mail_of_every_mailbox_is_listed_once(mail, fake):
    boxes = fake.accounts["Work"]["mailboxes"]
    boxes["Inbox"][0]["flagged"] = boxes["Archive"][0]["flagged"] = True
    boxes["Archive"].append({**boxes["Inbox"][0], "mailbox": "Archive"})
    assert [(m["subject"], m["parentFolderId"]) for m in mail.get_flagged()] == \
        [("Budget review", "inbox"), ("Lunch", "archive")]
    fake.failing = {("Work", "Archive"): "timeout"}
    mail._held_by.clear()
    with pytest.raises(na.NativeError):
        mail.get_flagged()


@pytest.mark.parametrize("first", [True, False])
def test_a_flagged_message_that_came_twice_is_listed(mail, fake, first):
    """Direct and through a list: one Message-ID, two subjects, one flag."""
    for subject, flagged in [("Workshop", first), ("[List] Workshop", not first)]:
        fake.add_message("Work", "Inbox", "<both-1@example.org>", subject, "Kim <kim@example.org>",
                         date="2026-10-22T09:00:00Z", flagged=flagged)
    assert [m["subject"] for m in mail.get_flagged()] == ["Workshop" if first else "[List] Workshop"]


def test_a_flagged_message_in_a_mailbox_of_no_role_is_listed(mail, fake):
    fake.add_message("Work", "Deleted Items", "<bin-1@example.org>", "In the bin", "Kim <kim@example.org>",
                     flagged=True)
    assert [m["subject"] for m in mail.get_flagged()] == ["In the bin"]


def test_a_missing_scope_is_a_failed_read_and_not_a_failed_import(priv, monkeypatch, fake):
    monkeypatch.setattr(na, "helper_for_services", lambda: na.NativeHelper(fake))
    client = na.mail_client()
    with pytest.raises(na.NativeError) as e:
        client.get_messages("inbox")
    assert client.failure_line(e.value) == (
        f"{na._product()} was not told to read that mail on your Mac (no Mail account has been chosen yet). "
        "Your mail was not read, so nothing is known to be missing or answered.")
    with pytest.raises(na.NativeError):
        client.get_folder("inbox")
    assert fake.calls == []


@pytest.mark.parametrize("code, words", [
    ("permission-denied", "Privacy & Security, Automation"), ("not-determined", "permission"),
    ("mail-not-running", "Mail is not open on your Mac. Open it and leave it open."),
    ("timeout", "did not answer in time"), ("internal", "could not read the mail")])
def test_a_failed_mail_read_says_what_to_do_and_what_it_means(mail, code, words):
    line = mail.failure_line(na.NativeError(code, "why"))
    assert words in line
    assert line.endswith("Your mail was not read, so nothing is known to be missing or answered.")
    assert mail.failure_line(ValueError("other")) is None


def test_ledger_sync_runs_row_by_row_and_takes_no_failure_for_an_answer(mail, fake, monkeypatch):
    import ledger_sync as ls
    monkeypatch.setattr(ls, "_GRAPH", mail)
    assert ls._inbox_index()[0] is None
    inbox = mail.get_folder("inbox")["id"]
    old = na.message_handle("old-5@example.org")
    assert ls._message_inbox_state(REPLY, inbox, THREAD)[0] == ls.IN_INBOX
    assert ls._message_inbox_state(old, inbox, "")[0] == ls.ARCHIVED
    assert ls._message_inbox_state(GONE, inbox, na.conversation_handle("nobody@example.org"))[0] == ls.UNKNOWN
    for code in ("timeout", "permission-denied", "mail-not-running"):
        mail._held_by.clear()
        fake.failing = {("Work", "Inbox"): code}
        for mid in (REPLY, old, GONE):
            assert ls._message_inbox_state(mid, inbox, THREAD)[0] == ls.UNKNOWN


def test_the_shared_listing_of_the_scheduled_readers_takes_the_client(mail, fake, tmp_path):
    import mail_snapshot
    root = tmp_path / "snap"
    root.mkdir(mode=0o700)
    reads = mail_snapshot.wrap(mail, {"backend": "macos", "account": ""}, max_age=300,
                               store=mail_snapshot.Store(root))
    first = reads.get_messages("inbox", days_back=30)
    assert [m["id"] for m in first] == [m["id"] for m in mail.get_messages("inbox", days_back=30)]
    assert reads.read_only is True and reads.get_folder("inbox") == {"id": "inbox"}


# ── one command, one time limit ──────────────────────────────────────

class SlowHelper:
    """The fake helper with a clock of its own: each request takes `takes`
    seconds, or its whole wait when that is shorter, and then times out.
    `asked` holds (when it started, how long it may take, the request)."""

    def __init__(self, fake, monkeypatch, *takes):
        self.fake, self.takes, self.now, self.asked = fake, list(takes), 5000.0, []
        monkeypatch.setattr(na.time, "monotonic", lambda: self.now)

    def __call__(self, req):
        wait = na.wait_for(req)
        self.asked.append((self.now, wait, req))
        takes = self.takes.pop(0) if len(self.takes) > 1 else self.takes[0]
        self.now += min(takes, wait)
        if takes > wait:
            raise na.NativeError("timeout", f"the helper agent did not answer in {wait:.0f} s")
        return self.fake(req)

    def accounts(self):
        return [req["args"]["account"] for _, _, req in self.asked]


@pytest.fixture
def slow(fake, priv, tokens, monkeypatch):
    """(client, helper) of a scope with two accounts, each with new mail."""
    fake.add_account("Home", ["me@example.org"], ["INBOX", "Sent", "Archive", "Drafts", "Trash"], kind="imap")
    fake.add_message("Home", "INBOX", "<home-1@example.net>", "Tickets", "Lee <lee@example.net>",
                     to=["me@example.org"], date="2026-10-23T09:00:00Z", content="Two tickets.")
    scope = na.scope_from_dict({**SCOPE, "mail": {"accounts": SCOPE["mail"]["accounts"] + [
        {"name": "Home", "kind": "imap", "addresses": ["me@example.org"]}]}})

    def make(*takes):
        helper = SlowHelper(fake, monkeypatch, *takes)
        return na.NativeMailClient(na.NativeHelper(helper), scope, na.DraftRegistry(priv / na.DRAFTS_FILE),
                                   approve=tokens, is_resident=lambda: False, now=lambda: NOW,
                                   lock=lambda _id: na.nullcontext()), helper
    return make


LISTINGS = [lambda mail: mail.list_folder_messages("inbox")[0], lambda mail: mail.get_messages("inbox")]


@pytest.mark.parametrize("read", LISTINGS, ids=["list_folder_messages", "get_messages"])
def test_the_accounts_of_one_listing_share_one_time_limit(slow, read):
    import mail_mediator
    mail, helper = slow(70, 30)
    assert {m["mailbox"]["account"] for m in read(mail)} == {"Work", "Home"}
    assert [wait for _, wait, _ in helper.asked] == [na.MAIL_TIMEOUT_S, na.MAIL_TIMEOUT_S - 70]

    mail, helper = slow(70)
    start = helper.now
    with pytest.raises(na.NativeError) as e:
        read(mail)          # and not the mail of the account that did answer
    assert e.value.code == "timeout" and helper.accounts() == ["Work", "Home"]
    assert "'Home'" in str(e.value) and "'Work'" not in str(e.value) and "in 40 s" in str(e.value)
    assert helper.now - start == na.MAIL_TIMEOUT_S < mail_mediator.EXEC_TIMEOUT_S


@pytest.mark.parametrize("read", LISTINGS, ids=["list_folder_messages", "get_messages"])
def test_no_request_starts_that_cannot_end_in_time(slow, read):
    mail, helper = slow(na.MAIL_TIMEOUT_S - na.LEAST_WAIT_S + 1)
    with pytest.raises(na.NativeError) as e:
        read(mail)
    assert e.value.code == "timeout" and helper.accounts() == ["Work"]
    assert "no time was left to ask the Mail account 'Home': the requests before it took 106 of the 110 s" \
        in str(e.value)

    mail, helper = slow(na.MAIL_TIMEOUT_S - na.LEAST_WAIT_S, 1)
    assert len(read(mail)) == 4 and helper.asked[1][1] == na.LEAST_WAIT_S


def test_each_read_of_a_process_that_runs_on_has_the_whole_time(slow):
    mail, helper = slow(50)
    for _ in range(3):
        assert len(mail.get_messages("inbox")) == 4
    assert [wait for _, wait, _ in helper.asked] == [110, 60] * 3
    helper.takes = [200]
    with pytest.raises(na.NativeError) as e:
        mail.get_messages("inbox")
    assert "'Work'" in str(e.value)
    helper.takes = [50]     # a read that ran out of time takes none from the next one
    assert len(mail.get_messages("inbox")) == 4


def test_the_other_commands_that_ask_mail_twice_share_one_time_limit(slow, fake, tokens):
    mail, helper = slow(1)
    asked = {}

    def run(name, call):
        helper.asked, start = [], helper.now
        out = call()
        asked[name] = [req["verb"] for _, _, req in helper.asked]
        assert [when + wait for when, wait, _ in helper.asked] == [start + na.MAIL_TIMEOUT_S] * len(helper.asked), name
        return out
    d = run("reply", lambda: mail.create_reply(na.message_handle("reply-3@example.org"), "Thanks."))
    run("reply by thread", lambda: mail.create_reply(
        na.message_handle("gone@example.org"), "Thanks.",
        conversation_id=na.conversation_handle("root-1@example.org")))
    run("edit", lambda: mail.update_draft(d["id"], "Thank you."))
    fp = mail.draft_fingerprint(d["id"])
    tokens.grant("t", "send", d["id"], fp)
    assert run("send", lambda: mail.send_draft(d["id"], "t", fp))["status"] == "sent"
    run("archive", lambda: mail.archive_message(na.message_handle("other-4@example.org")))
    assert asked == {
        "reply": ["get-message", "save-draft"],
        "reply by thread": ["get-message", "get-message", "find-thread", "get-message", "save-draft"],
        "edit": ["save-draft", "delete-draft"],
        "send": ["get-message", "send-message", "delete-draft"],
        "archive": ["get-message", "move-message"]}


SCANS = {
    "whole inbox": lambda mail: mail.get_entire_inbox(),
    "place": lambda mail: mail.get_message_fields(GONE, ("parentFolderId",)),
    "flagged": lambda mail: mail.get_flagged(),
    "sent page": lambda mail: mail.get_sent_page("2026-10-01T00:00:00Z", ("id",), 25),
}


@pytest.mark.parametrize("read", SCANS.values(), ids=list(SCANS))
def test_a_scan_that_runs_out_of_time_is_a_timeout_and_not_a_part(slow, fake, read):
    for n in range(4):
        fake.add_message("Work", "Sent Items", f"<s{n}@example.edu>", f"Sent {n}", ME, flagged=True)
    mail, helper = slow(40)
    start = helper.now
    with pytest.raises(na.NativeError) as e:
        read(mail)
    assert e.value.code == "timeout" and helper.now - start <= na.MAIL_TIMEOUT_S


def test_a_read_with_a_deadline_ends_there(slow):
    mail, helper = slow(1)
    mail.get_message_fields(REPLY, ("subject",), deadline=helper.now + 20)
    mail.find_rfc_message("<reply-3@example.org>", deadline=helper.now + 30)
    assert [wait for _, wait, _ in helper.asked] == [20, 30]


def test_a_send_with_no_time_left_does_not_go_out(slow, fake, tokens):
    mail, helper = slow(1)
    d = mail.create_draft(["alex@example.org"], "Agenda", "Here it is.")
    fp = mail.draft_fingerprint(d["id"])
    tokens.grant("t", "send", d["id"], fp)
    helper.takes = [108]
    with pytest.raises(na.NativeError) as e:
        mail.send_draft(d["id"], "t", fp)
    assert e.value.code == "timeout" and "no time was left to ask" in str(e.value)
    assert fake.sent == [] and mail.get_message_full(d["id"])["subject"] == "Agenda"


def test_an_edit_or_a_send_with_no_time_to_clean_up_stands_and_says_so(slow, fake, tokens):
    mail, helper = slow(1)
    d = mail.create_draft(["alex@example.org"], "Agenda", "Here.")
    old = d["internetMessageId"]
    helper.takes = [106, 1]
    out = mail.update_draft(d["id"], "New.")
    assert out["id"] == d["id"] and out["body"]["content"] == "New." and out["internetMessageId"] != old
    assert "may still be in the Drafts of the Mail account 'Work'" in out["warnings"][0]
    assert mail.get_message_full(d["id"])["internetMessageId"] == out["internetMessageId"]
    assert [m["content"] for m in _drafts(fake)] == ["Here.", "New."]
    helper.takes = [1]          # the next edit starts from the new copy
    assert mail.update_draft(d["id"], "Newer.")["warnings"] == []
    assert [m["content"] for m in _drafts(fake)] == ["Here.", "Newer."]

    fp = mail.draft_fingerprint(d["id"])
    tokens.grant("t", "send", d["id"], fp)
    helper.takes = [60, 48, 1]
    out = mail.send_draft(d["id"], "t", fp)
    assert out["status"] == "sent" and "may still be in the Drafts" in out["warnings"][0]
    assert len(fake.sent) == 1 and mail.drafts.get(d["id"]) is None


def test_a_send_the_helper_does_not_answer_is_unsure(mail, fake, tokens, monkeypatch):
    """The helper was asked, so the mail may have gone out; a request that
    was never asked, or that it refused, is an ordinary failure."""
    d = mail.create_draft(["pi@example.org"], "Site visit", "Text.")
    fp = mail.draft_fingerprint(d["id"])
    call = mail.helper.call

    def send(error):
        def answers(verb, args=None, **k):
            if verb == "send-message":
                raise error
            return call(verb, args, **k)
        monkeypatch.setattr(mail.helper, "call", answers)
        tokens.grant("t", "send", d["id"], fp)
        return mail.send_draft(d["id"], "t", fp)

    def died(*_a, **_k):
        return subprocess.CompletedProcess([], 1, b"", b"")

    def slow(*_a, **k):
        raise subprocess.TimeoutExpired("call", k["timeout"])
    for run in (died, slow):
        with pytest.raises(na.NativeError) as e:
            na.SubprocessTransport(runner=run)(na.make_request("mail-status"))
        assert send(e.value)["status"] == "unsure"
        assert mail.drafts.get(d["id"]) is not None
    for error in (na.NativeError("timeout", "no time was left to ask"),
                  na.NativeError("permission-denied", "this version of the helper only reads")):
        with pytest.raises(na.NativeError):
            send(error)


def test_the_calendar_commands_that_ask_twice_share_one_time_limit(slow, fake):
    mail, helper = slow(1)
    cal = na.NativeCalendarClient(mail.helper, mail.scope, now=lambda: NOW)
    hold = cal.create_event("Hold", NOW, NOW + timedelta(hours=1), hold=True, calendar_id="CAL-EA")
    helper.asked, helper.takes = [], [55]
    assert cal.clear_hold(hold["id"])["status"] == "deleted"
    assert [wait for _, wait, _ in helper.asked] == [60, 55]
    helper.asked = []
    start = helper.now
    out = cal.get_schedule_detail([ME, "pat@example.edu"], NOW, NOW + timedelta(hours=1))
    # list-calendars and the owner's events took it all: Pat's calendar has no
    # view, and the answer says so.
    assert out[ME] == {"view": "0000", "error": ""}
    assert out["pat@example.edu"]["view"] == "" and "did not answer in time" in out["pat@example.edu"]["error"]
    assert [wait for _, wait, _ in helper.asked] == [60, 55] and helper.now - start == 110


def test_a_command_with_other_requests_puts_one_time_limit_around_all(slow, fake):
    """Calendar and status requests count against it too, and wait no longer
    than what is left of it."""
    mail, helper = slow(14)
    cal = na.NativeCalendarClient(mail.helper, mail.scope, now=lambda: NOW)
    with na.time_limit():
        mail.helper.call("status")
        cal.get_calendar_view()
        mail.get_messages("inbox")
        cal.get_calendar_view()
        with pytest.raises(na.NativeError) as e:
            mail.get_message_full(na.message_handle("reply-3@example.org"))
    assert e.value.code == "timeout" and "Mail account" not in str(e.value)
    assert [(req["verb"], wait) for _, wait, req in helper.asked] == [
        ("status", 60), ("list-calendars", 60), ("list-events", 60), ("list-messages", 68),
        ("list-messages", 54), ("list-calendars", 40), ("list-events", 26), ("get-message", 12)]
    cal.get_calendar_view()
    assert helper.asked[-1][1] == na.DEFAULT_TIMEOUT_S


def test_what_is_left_of_the_time_reaches_the_helper_and_ends_the_wait(tmp_path, monkeypatch):
    """Both transports: the request names what is left, and the sender stops
    then. A transport's own shorter time still wins."""
    now = [100.0]
    monkeypatch.setattr(na.time, "monotonic", lambda: now[0])
    q = tmp_path / "queue"
    q.mkdir(mode=0o700)
    said = []

    def nobody_answers(seconds):
        said.append(json.loads(next(q.glob("req-*.json")).read_bytes())["wait"])
        now[0] += seconds
    monkeypatch.setattr(na.time, "sleep", nobody_answers)

    def run(cmd, *, input, timeout, **kw):
        assert json.loads(input)["wait"] == timeout
        said.append(timeout)
        raise subprocess.TimeoutExpired(cmd, timeout)
    for transport in (na.QueueTransport(q, poll_s=10), na.SubprocessTransport("/no/helper", runner=run)):
        said.clear()
        with na.time_limit():
            now[0] += 80
            before = now[0]
            with pytest.raises(na.NativeError) as e:
                na.NativeHelper(transport).call("list-messages", {"account": "Home", "mailbox": "INBOX"})
        assert set(said) == {30} and now[0] - before in (0, 30)
        assert e.value.code == "timeout" and "'Home'" in str(e.value) and "in 30 s" in str(e.value)
    assert list(q.iterdir()) == []
    assert na.wait_for({"verb": "list-messages", "wait": 30}, 10) == 10


# ── drafts ───────────────────────────────────────────────────────────

def _drafts(fake):
    return fake.accounts["Work"]["mailboxes"]["Drafts"]


def test_create_draft_saves_to_mail_and_keeps_the_eas_handle(mail, fake, priv):
    d = mail.create_draft(["pi@example.org"], "Site visit", "Does Tuesday suit you?", cc=["kim@example.org"])
    assert d["id"].startswith("nd_") and mail_mediation.is_plain_id(d["id"]) and d["isDraft"] is True
    assert d["toRecipients"] == [{"emailAddress": {"name": "", "address": "pi@example.org"}}]
    assert [r["subject"] for r in _drafts(fake)] == ["Site visit"]
    reg = json.loads((priv / na.DRAFTS_FILE).read_text())
    assert reg[d["id"]]["mail_message_id"] == _drafts(fake)[0]["message_id"]
    assert oct((priv / na.DRAFTS_FILE).stat().st_mode & 0o777) == "0o600"
    assert mail.get_message_full(d["id"])["body"]["content"] == "Does Tuesday suit you?"
    for bad in ({"body": "  "}, {"to": []}, {"content_type": "HTML"}):
        args = {"to": ["pi@example.org"], "subject": "s", "body": "b", **bad}
        with pytest.raises(na.NativeError):
            mail.create_draft(**args)


def test_create_reply_answers_everyone_but_the_owner_in_the_same_thread(mail, fake):
    d = mail.create_reply(na.message_handle("root-1@example.org"), "Thursday at 2 works.")
    assert [r["emailAddress"]["address"] for r in d["toRecipients"]] == ["alex@example.org"]
    assert [r["emailAddress"]["address"] for r in d["ccRecipients"]] == ["kim@example.org"]
    assert d["subject"] == "Re: Budget review"
    assert d["conversationId"] == na.conversation_handle("root-1@example.org")
    saved = _drafts(fake)[0]
    assert saved["headers"]["in-reply-to"] == "<root-1@example.org>"
    assert saved["content"].startswith("Thursday at 2 works.") and "> Can we review" in saved["content"]
    only = mail.create_reply(na.message_handle("root-1@example.org"), "Just you.", reply_all=False)
    assert only["ccRecipients"] == []


def test_update_draft_replaces_the_mail_copy_and_keeps_the_handle(mail, fake):
    d = mail.create_draft(["pi@example.org"], "Site visit", "First text.")
    fp1 = mail.draft_fingerprint(d["id"])
    old_mid = _drafts(fake)[0]["message_id"]
    u = mail.update_draft(d["id"], "Second text.")
    assert u["id"] == d["id"] and u["body"]["content"] == "Second text."
    assert [r["content"] for r in _drafts(fake)] == ["Second text."]
    assert _drafts(fake)[0]["message_id"] != old_mid
    assert mail.draft_fingerprint(d["id"]) != fp1
    mail.set_draft_recipients(d["id"], to=["dean-office@example.org"])
    assert [r["address"] for r in _drafts(fake)[0]["to"]] == ["dean-office@example.org"]
    mail.delete_draft(d["id"])
    assert _drafts(fake) == []
    with pytest.raises(na.NativeError):
        mail.get_message_full(d["id"])


# ── the send gate ────────────────────────────────────────────────────

def test_send_needs_the_fingerprint_and_a_valid_token(mail, fake, tokens):
    d = mail.create_draft(["pi@example.org"], "Site visit", "Does Tuesday suit you?")
    fp = mail.draft_fingerprint(d["id"])
    assert mail.send_draft(d["id"], "tok-1")["status"] == "blocked"            # no fingerprint
    assert mail.send_draft(d["id"], "tok-1", fp)["status"] == "blocked"        # no such token
    assert tokens.calls[-1] == ("tok-1", "send", d["id"], fp)
    tokens.grant("tok-1", "send", "nd_other", fp)                             # another draft's
    assert mail.send_draft(d["id"], "tok-1", fp)["status"] == "blocked"
    assert fake.sent == [] and "send-message" not in fake.calls
    tokens.grant("tok-2", "send", d["id"], fp)
    out = mail.send_draft(d["id"], "tok-2", fp)
    assert out == {"status": "sent", "warnings": []}
    assert [s["subject"] for s in fake.sent] == ["Site visit"]
    assert _drafts(fake) == [] and mail.drafts.get(d["id"]) is None
    assert mail.send_draft(d["id"], "tok-2", fp)["status"] == "blocked"        # token spent


def test_the_resident_never_sends(fake, scope, priv, tokens):
    m = na.NativeMailClient(na.NativeHelper(fake), scope, na.DraftRegistry(priv / na.DRAFTS_FILE),
                            approve=tokens, is_resident=lambda: True, now=lambda: NOW)
    d = m.create_draft(["pi@example.org"], "s", "b")
    fp = m.draft_fingerprint(d["id"])
    tokens.grant("tok", "send", d["id"], fp)
    assert m.send_draft(d["id"], "tok", fp)["status"] == "blocked"
    assert fake.sent == [] and tokens.calls == []


def test_a_draft_changed_after_approval_is_not_sent(mail, fake, tokens):
    d = mail.create_draft(["pi@example.org"], "Site visit", "Approved text.")
    fp = mail.draft_fingerprint(d["id"])
    mail.update_draft(d["id"], "Text changed after the card.")
    tokens.grant("tok", "send", d["id"], fp)
    out = mail.send_draft(d["id"], "tok", fp)
    assert out["status"] == "changed" and out["fingerprint"] != fp
    assert fake.sent == []


def test_a_draft_edited_in_mail_after_approval_is_not_sent(mail, fake, tokens):
    d = mail.create_draft(["pi@example.org"], "Site visit", "Approved text.")
    fp = mail.draft_fingerprint(d["id"])
    _drafts(fake)[0]["content"] = "The owner rewrote this in Mail."
    tokens.grant("tok", "send", d["id"], fp)
    out = mail.send_draft(d["id"], "tok", fp)
    assert out["status"] == "changed" and "edited in Mail" in out["error"]
    assert fake.sent == []
    _drafts(fake).clear()
    tokens.grant("tok2", "send", d["id"], fp)
    assert mail.send_draft(d["id"], "tok2", fp)["status"] == "error"          # draft gone


def test_a_reply_draft_with_mails_quote_still_matches_and_sends(mail, fake, tokens):
    d = mail.create_reply(na.message_handle("root-1@example.org"), "Thursday at 2 works.")
    fp = mail.draft_fingerprint(d["id"])
    tokens.grant("tok", "send", d["id"], fp)
    assert mail.send_draft(d["id"], "tok", fp)["status"] == "sent"
    sent = fake.sent[0]
    assert sent["in_reply_to"] == "<root-1@example.org>" and sent["subject"] == "Re: Budget review"


def test_archive_moves_an_inbox_message_to_the_archive_mailbox(mail, fake):
    out = mail.archive_message(na.message_handle("other-4@example.org"))
    assert out["parentFolderId"] == "archive"
    boxes = fake.accounts["Work"]["mailboxes"]
    assert "other-4@example.org" in [r["message_id"] for r in boxes["Archive"]]
    with pytest.raises(na.NativeError):
        mail.archive_message(na.message_handle("reply-2@example.edu"))      # a sent copy


def test_archive_records_its_move_and_retires_the_shared_listing(mail, fake, tmp_path, monkeypatch):
    """The assistant's archive is on the move record (ledger_sync reads it
    to tell it from the user's own) and retires the shared listings."""
    import ea_moves
    import mail_snapshot
    monkeypatch.setattr(ea_moves, "journal_path", lambda: tmp_path / "moves.jsonl")
    store = mail_snapshot.Store(tmp_path / "snap")
    retired = []
    monkeypatch.setattr(store, "retire", lambda: retired.append(1))
    monkeypatch.setattr(mail_snapshot.Store, "default", classmethod(lambda cls, **k: store))
    handle = na.message_handle("other-4@example.org")
    mail.archive_message(handle)
    (line,) = (tmp_path / "moves.jsonl").read_text().splitlines()
    rec = json.loads(line)
    assert rec["from_id"] == handle and rec["to_id"] == handle and rec["dest"] == "archive"
    assert rec["conv"].startswith("nt_")
    assert retired == [1]
    # A refused archive records nothing.
    with pytest.raises(na.NativeError):
        mail.archive_message(na.message_handle("reply-2@example.edu"))
    assert len((tmp_path / "moves.jsonl").read_text().splitlines()) == 1


# ── calendars ────────────────────────────────────────────────────────

def _events(fake):
    fake.add_event("CAL-WORK", "Group meeting", "2026-10-27T15:00:00-06:00",
                   "2026-10-27T16:00:00-06:00", id="EV-1",
                   organizer={"name": "Lee", "email": "lee@example.edu", "is_current_user": False},
                   attendees=[{"name": "Me", "email": ME, "status": "accepted", "role": "required",
                               "type": "person", "is_current_user": True},
                              {"name": "Room 101", "email": "room101@example.edu", "status": "accepted",
                               "role": "required", "type": "room", "is_current_user": False}])
    fake.add_event("CAL-WORK", "Conference", "2026-10-29T00:00:00-06:00",
                   "2026-10-30T23:59:59-06:00", id="EV-2", all_day=True)
    fake.add_event("CAL-FAM", "School pickup", "2026-10-27T14:00:00-06:00",
                   "2026-10-27T14:30:00-06:00", id="EV-3", availability="free")
    fake.add_event("CAL-PAT", "Pat's seminar", "2026-10-27T10:00:00-06:00",
                   "2026-10-27T11:00:00-06:00", id="EV-4")
    fake.add_event("CAL-OTHER", "Out of scope", "2026-10-27T10:00:00-06:00",
                   "2026-10-27T11:00:00-06:00", id="EV-5")


def test_calendar_view_is_graph_shaped_and_in_scope(cal, fake):
    _events(fake)
    evs = cal.get_calendar_view(days_ahead=14)
    assert [e["subject"] for e in evs] == ["School pickup", "Group meeting", "Conference"]
    meeting = evs[1]
    assert meeting["start"] == {"dateTime": "2026-10-27T21:00:00.0000000", "timeZone": "UTC"}
    assert meeting["showAs"] == "busy" and meeting["isOrganizer"] is False
    assert meeting["responseStatus"] == {"response": "accepted"}
    assert [a["type"] for a in meeting["attendees"]] == ["required", "resource"]
    assert meeting["source_calendar"] == "Calendar" and meeting["source_type"] == "macos"
    assert mail_mediation.is_plain_id(meeting["id"])
    allday = evs[2]
    assert allday["isAllDay"] and allday["start"]["dateTime"] == "2026-10-29T00:00:00.0000000"
    assert allday["end"]["dateTime"] == "2026-10-31T00:00:00.0000000"
    assert evs[0]["showAs"] == "free" and evs[0]["blocks_availability"] is False
    assert cal.get_event(meeting["id"])["subject"] == "Group meeting"
    with pytest.raises(na.NativeError) as e:
        cal.get_event(na.event_handle("EV-5"))
    assert e.value.code == "out-of-scope"


def test_free_busy_reads_own_and_shared_calendars_and_says_why_not_others(cal, fake):
    _events(fake)
    start = datetime(2026, 10, 27, 16, 0, tzinfo=timezone.utc)      # 10:00 local
    end = start + timedelta(hours=6)
    out = cal.get_schedule_detail([ME, "pat@example.edu", "dean@example.edu"], start, end, 60)
    assert out[ME] == {"view": "000002", "error": ""}               # the 15:00 meeting
    assert out["pat@example.edu"] == {"view": "200000", "error": ""}
    assert out["dean@example.edu"]["view"] == "" and "EventKit" in out["dean@example.edu"]["error"]
    assert cal.can_read("PAT@example.edu") and not cal.can_read("dean@example.edu")
    assert cal.get_schedule([ME], start, end, 60) == {ME: "000002"}


def test_create_event_is_gated_and_refuses_what_eventkit_cannot_do(cal, fake, tokens):
    start = datetime(2026, 10, 28, 16, 0, tzinfo=timezone.utc)
    end = start + timedelta(minutes=30)
    out = cal.create_event("Review", start, end, attendees=["pi@example.org"], confirm_token="t")
    assert out["status"] == "unsupported" and "attendees" in out["error"]
    assert tokens.calls == []                                       # no token spent on it
    assert cal.create_event("Series", start, end, recurrence={"pattern": {}})["status"] == "unsupported"
    assert cal.create_event("Review", start, end)["status"] == "blocked"
    assert "create-event" not in fake.calls
    tokens.grant("t", "event", "Review")
    ev = cal.create_event("Review", start, end, confirm_token="t")
    assert ev["subject"] == "Review" and ev["showAs"] == "busy" and ev["calendar_id"] == "CAL-WORK"
    blocked = cal.create_event("Family thing", start, end, calendar_id="CAL-FAM", confirm_token="x")
    assert blocked["status"] == "blocked" and "write" in blocked["error"]
    assert cal.create_event("x", start, end, calendar_id="CAL-OTHER")["status"] == "blocked"


def test_a_hold_on_ea_managed_needs_no_token_and_clear_hold_takes_only_holds(cal, fake, tokens):
    start = datetime(2026, 10, 28, 16, 0, tzinfo=timezone.utc)
    hold = cal.create_event("Hold: site visit", start, start + timedelta(hours=1),
                            hold=True, calendar_id="CAL-EA")
    assert hold["categories"] == [na.EA_HOLD_CATEGORY] and hold["showAs"] == "tentative"
    assert tokens.calls == []
    _events(fake)
    meeting = na.event_handle("EV-1")
    assert cal.clear_hold(meeting)["status"] == "refused"
    assert "EV-1\x1f" in fake.events
    assert cal.clear_hold(hold["id"]) == {"status": "deleted", "id": hold["id"]}
    assert not any(e["title"] == "Hold: site visit" for e in fake.events.values())


def _view(cal, first, last):
    return cal.get_calendar_view(datetime.fromisoformat(first), datetime.fromisoformat(last))


@pytest.mark.parametrize("start, end, first, after", [
    # one day, in the zone's summer and winter offsets
    ("2026-10-05T00:00:00-06:00", "2026-10-05T23:59:59-06:00", "2026-10-05", "2026-10-06"),
    ("2026-12-01T00:00:00-07:00", "2026-12-01T23:59:59-07:00", "2026-12-01", "2026-12-02"),
    # over the end of daylight saving time (the last day has the other offset)
    ("2026-10-31T00:00:00-06:00", "2026-11-02T23:59:59-07:00", "2026-10-31", "2026-11-03"),
    # the app writes the offset of the zone it started in: an hour off after the change
    ("2026-11-02T01:00:00-06:00", "2026-11-03T00:59:59-06:00", "2026-11-02", "2026-11-03"),
    ("2026-03-09T23:00:00-07:00", "2026-03-10T22:59:59-07:00", "2026-03-10", "2026-03-11"),
    # an end written as the next midnight
    ("2026-10-05T00:00:00-06:00", "2026-10-07T00:00:00-06:00", "2026-10-05", "2026-10-07"),
])
def test_an_all_day_event_keeps_its_dates_over_a_clock_change(cal, fake, start, end, first, after):
    fake.add_event("CAL-WORK", "Conference", start, end, all_day=True)
    [e] = _view(cal, "2026-01-01T00:00:00+00:00", "2027-01-01T00:00:00+00:00")
    assert (e["start"]["dateTime"][:19], e["end"]["dateTime"][:19]) == (f"{first}T00:00:00", f"{after}T00:00:00")
    assert e["isAllDay"] is True


def test_each_occurrence_keeps_its_own_time_over_a_clock_change(cal, fake):
    """A weekly 9:00 is 15:00 UTC before the clocks change and 16:00 after;
    the app gives each occurrence, moved ones too, with its own times."""
    for day, offset in (("2026-10-26", "-06:00"), ("2026-11-02", "-07:00"), ("2026-11-09", "-07:00")):
        hour = "11" if day == "2026-11-09" else "09"  # the last one was moved
        fake.add_event("CAL-WORK", "Group", f"{day}T{hour}:00:00{offset}", f"{day}T{hour}:30:00{offset}",
                       id="SERIES", occurrence=f"{day}T09:00:00{offset}", recurring=True)
    got = _view(cal, "2026-10-25T00:00:00+00:00", "2026-11-15T00:00:00+00:00")
    assert [e["start"]["dateTime"][:19] for e in got] == [
        "2026-10-26T15:00:00", "2026-11-02T16:00:00", "2026-11-09T18:00:00"]
    assert len({e["id"] for e in got}) == 3 and len({e["seriesMasterId"] for e in got}) == 1
    assert cal.get_event(got[2]["id"])["start"] == got[2]["start"]


def test_an_event_in_another_time_zone_is_read_at_its_instant(cal, fake):
    fake.add_event("CAL-WORK", "Call", "2026-10-28T10:00:00+01:00", "2026-10-28T11:30:00+01:00")
    fake.add_event("CAL-WORK", "Dawn", "2026-10-28T05:30:00+05:30", "2026-10-28T06:30:00+05:30")
    got = _view(cal, "2026-10-28T00:00:00+00:00", "2026-10-29T00:00:00+00:00")
    assert [(e["subject"], e["start"]["dateTime"][:16], e["start"]["timeZone"]) for e in got] == [
        ("Dawn", "2026-10-28T00:00", "UTC"), ("Call", "2026-10-28T09:00", "UTC")]


def test_a_cancelled_event_is_not_on_the_calendar(cal, fake):
    fake.add_event("CAL-WORK", "Off", "2026-10-28T10:00:00Z", "2026-10-28T11:00:00Z", status="canceled")
    assert _view(cal, "2026-10-28T00:00:00+00:00", "2026-10-29T00:00:00+00:00") == []


def test_a_tentative_event_is_tentative_and_a_declined_one_is_free(cal, fake):
    def me(status):
        return [{"name": "Me", "email": ME, "status": status, "is_current_user": True}]
    span = ("2026-10-28T10:00:00Z", "2026-10-28T11:00:00Z")
    fake.add_event("CAL-WORK", "a", *span, status="tentative")
    fake.add_event("CAL-WORK", "b", *span, attendees=me("tentative"))
    fake.add_event("CAL-WORK", "c", *span, attendees=me("accepted"))
    fake.add_event("CAL-WORK", "d", *span, attendees=me("declined"))
    fake.add_event("CAL-WORK", "e", *span, attendees=[{"name": "Robin", "email": "robin@example.com",
                                                       "status": "declined"}])
    got = _view(cal, "2026-10-28T00:00:00+00:00", "2026-10-29T00:00:00+00:00")
    assert {e["subject"]: e["showAs"] for e in got} == {
        "a": "tentative", "b": "tentative", "c": "busy", "d": "free", "e": "busy"}
    start = datetime(2026, 10, 28, 10, 0, tzinfo=timezone.utc)
    for title in "bce":
        fake.events = {k: e for k, e in fake.events.items() if e["title"] != title}
    assert cal.get_schedule([ME], start, start + timedelta(hours=1), 60) == {ME: "1"}
    fake.events = {k: e for k, e in fake.events.items() if e["title"] == "d"}
    assert cal.get_schedule([ME], start, start + timedelta(hours=1), 60) == {ME: "0"}


def test_an_all_day_event_takes_the_day_only_when_it_is_marked_busy(cal, fake):
    start = datetime(2026, 10, 28, 16, 0, tzinfo=timezone.utc)
    for mark, view in (("free", "0"), ("not-supported", "0"), ("busy", "2")):
        fake.events.clear()
        fake.add_event("CAL-WORK", "Birthday", "2026-10-28T00:00:00-06:00", "2026-10-28T23:59:59-06:00",
                       all_day=True, availability=mark)
        assert cal.get_schedule([ME], start, start + timedelta(hours=1), 60) == {ME: view}, mark


@pytest.mark.parametrize("answer", [{}, {"events": None}, {"events": {"a": 1}}])
def test_an_answer_with_no_list_of_events_is_a_failed_read(cal, fake, answer):
    fake._v_list_events = lambda args: answer
    with pytest.raises(na.NativeError) as e:
        _view(cal, "2026-10-28T00:00:00+00:00", "2026-10-29T00:00:00+00:00")
    assert e.value.code == "protocol" and na.not_read_line(e.value)


@pytest.mark.parametrize("end", ["", "2026-10-28T11:00:00"], ids=["none", "no zone"])
def test_an_event_with_no_readable_time_fails_the_read(cal, fake, end):
    ev = fake.add_event("CAL-WORK", "Odd", "2026-10-28T10:00:00Z", "2026-10-28T11:00:00Z")
    real = fake._v_list_events
    fake._v_list_events = lambda args: {"events": [dict(ev, end=end)] if real(args) else []}
    with pytest.raises(na.NativeError) as e:
        _view(cal, "2026-10-28T00:00:00+00:00", "2026-10-29T00:00:00+00:00")
    assert e.value.code == "protocol"


def test_only_the_calendar_the_scope_names_is_ea_managed(fake, tokens):
    """The solver takes the events of "ea-managed" for rules (`wh`, `p0`), so
    a calendar is that by the scope's id, never by its title."""
    doc = json.loads(json.dumps(SCOPE))
    doc["calendar"]["calendars"][0]["title"] = "ea-managed"
    client = na.NativeCalendarClient(na.NativeHelper(fake), na.scope_from_dict(doc), now=lambda: NOW)
    for cid in ("CAL-WORK", "CAL-EA"):
        fake.add_event(cid, "wh Working Hours", "2026-10-28T10:00:00Z", "2026-10-28T11:00:00Z", id=cid)
    got = {e["calendar_id"]: e["source_calendar"]
           for e in _view(client, "2026-10-28T00:00:00+00:00", "2026-10-29T00:00:00+00:00")}
    # Its rules are no meetings, so the calendar view leaves them out.
    assert got == {"CAL-WORK": "ea-managed (Mac)"}
    [wh] = client.ea_managed_events(NOW, NOW + timedelta(days=7))
    assert (wh["calendar_id"], wh["source_calendar"]) == ("CAL-EA", "ea-managed")


@pytest.mark.parametrize("load, words", [
    (lambda: (_ for _ in ()).throw(FileNotFoundError()), "no calendar has been chosen yet"),
    (lambda: (_ for _ in ()).throw(ValueError("bad")), "is damaged"),
    (lambda: na.scope_from_dict({"calendar": {"calendars": []}}), "no calendar has been chosen yet"),
], ids=["no scope file", "a damaged scope file", "no calendar in it"])
def test_a_calendar_nobody_chose_is_a_failed_read_not_an_empty_one(fake, load, words):
    client = na.NativeCalendarClient(na.NativeHelper(fake), load)
    with pytest.raises(na.NativeError) as e:
        client.get_calendar_view(days_ahead=7)
    line = client.failure_line(e.value)
    assert words in line and line.endswith("Your calendar was not read, so no time can be called free.")


def test_a_calendar_gone_from_the_mac_fails_the_read_of_the_others(cal, fake):
    del fake.calendars["CAL-FAM"]
    with pytest.raises(na.NativeError) as e:
        cal.get_calendar_view(days_ahead=7)
    assert e.value.code == "not-found" and "1 of the 2 chosen calendars" in str(e.value)


def test_a_permission_the_owner_denied_comes_back_as_its_code(cal, fake):
    fake.permissions["calendar"] = "denied"
    with pytest.raises(na.NativeError) as e:
        cal.get_calendar_view()
    assert e.value.code == "permission-denied"


def test_contacts_resolve_a_name_to_an_address(fake, scope):
    fake.contacts = [{"name": "Robin Vale", "organization": "", "emails": ["robin@example.org"]}]
    h = na.NativeHelper(fake)
    assert na.resolve_contact(h, scope, "robin") == [{"name": "Robin Vale", "email": "robin@example.org"}]
    with pytest.raises(na.NativeError):
        na.resolve_contact(h, na.NativeScope(), "robin")


# ── the SAFE / GATED split ───────────────────────────────────────────

def test_every_native_verb_has_the_mediators_class_and_a_method():
    gated = set()
    for verb, (kind, method) in na.NATIVE_VERBS.items():
        klass = na.verb_class(verb)
        assert klass in ("SAFE", "GATED"), verb
        assert callable(getattr(na.NativeMailClient if kind == "mail" else na.NativeCalendarClient,
                                method)), verb
        if klass == "GATED":
            gated.add(verb)
    assert gated == {"send-draft", "create-event"}
    assert na.verb_class("send-everything") == "UNKNOWN"


# ── the doctor ───────────────────────────────────────────────────────

def _rows(**kw):
    return {r["name"]: r for r in na.doctor_rows(**kw)}


def test_doctor_is_one_pass_row_when_no_backend_is_macos(tmp_path):
    rows = na.doctor_rows(config_path=tmp_path / "none.json", scope=None, platform="linux")
    assert [(r["status"], r["name"]) for r in rows] == [("PASS", "native accounts (macOS)")]


def test_doctor_fails_macos_off_a_mac_and_without_a_scope(tmp_path):
    cfg = tmp_path / "ea-config.json"
    cfg.write_text(json.dumps({"mail": {"backend": "macos"}}))
    assert _rows(config_path=cfg, platform="linux")["native accounts (macOS)"]["status"] == "FAIL"
    rows = _rows(config_path=cfg, platform="darwin", scope_file=tmp_path / "missing.json")
    assert rows["native accounts: scope"]["status"] == "FAIL"


def test_doctor_reports_each_permission_account_and_calendar(tmp_path, fake, scope):
    cfg = tmp_path / "none.json"
    h = na.NativeHelper(fake)
    rows = _rows(config_path=cfg, scope=scope, helper=h, platform="darwin",
                 owa_token=lambda: "header.payload.sig")
    assert rows["native accounts: helper"]["status"] == "PASS"
    assert rows["native accounts: availability provider"]["detail"].startswith("owa")
    assert rows["native accounts: outlook-web-auth token"]["status"] == "PASS"
    no_token = _rows(config_path=cfg, scope=scope, helper=h, platform="darwin", owa_token=lambda: None)
    assert no_token["native accounts: outlook-web-auth token"]["status"] == "WARN"
    for what in ("calendar", "mail", "contacts"):
        assert rows[f"native accounts: {what} permission"]["status"] == "PASS"
    assert rows["native accounts: Mail account Work"]["status"] == "PASS"
    assert rows["native accounts: calendars"]["status"] == "PASS"

    fake.permissions["calendar"] = "not-determined"
    fake.permissions["contacts"] = "denied"
    fake.mail_running = False
    rows = _rows(config_path=cfg, scope=scope, helper=h, platform="darwin", owa_token=lambda: "t")
    assert rows["native accounts: calendar permission"]["status"] == "WARN"
    assert "request-access" in rows["native accounts: calendar permission"]["fix"]
    assert rows["native accounts: contacts permission"]["status"] == "FAIL"
    assert "Privacy & Security > Contacts" in rows["native accounts: contacts permission"]["fix"]
    assert rows["native accounts: mail permission"]["status"] == "WARN"

    fake.permissions.update(calendar="authorized", contacts="authorized")
    fake.mail_running = True
    del fake.calendars["CAL-PAT"]
    del fake.accounts["Work"]["mailboxes"]["Archive"]
    del fake.accounts["Work"]["mailboxes"]["Deleted Items"]
    scope.accounts[0].search.append("Projects")
    rows = _rows(config_path=cfg, scope=scope, helper=h, platform="darwin", owa_token=lambda: "t")
    assert rows["native accounts: calendars"]["status"] == "FAIL"
    assert rows["native accounts: Mail account Work"]["detail"] == "missing mailboxes: Archive, Deleted Items, Projects"


def test_doctor_says_when_the_helper_does_not_answer(tmp_path, scope):
    def dead(req):
        raise na.NativeError("timeout", "no agent")
    rows = _rows(config_path=tmp_path / "x.json", scope=scope, helper=na.NativeHelper(dead),
                 platform="darwin", owa_token=lambda: "t")
    assert rows["native accounts: helper"]["status"] == "FAIL"
    assert "Tacitus app" in rows["native accounts: helper"]["fix"]


def test_doctor_script_runs_the_rows(tmp_path):
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "ea-doctor.py"), "--json",
                        "--ea-dir", str(tmp_path)], capture_output=True, text=True, timeout=120,
                       env={**os.environ, "EA_PRIVATE_DIR": str(tmp_path / "priv")})
    names = {x["name"]: x for x in json.loads(r.stdout)["results"]}
    assert names["native accounts (macOS)"]["status"] == "PASS"


# ── the scope file from the accounts the person picked ───────────────

CLOUD = "robin@icloud.example"
PICKED_CLOUD = {"name": "iCloud", "type": "iCloud", "server": "p01-imap.mail.me.com", "addresses": [CLOUD]}
PICKED_WORK = {"name": "Work", "type": "ews", "server": "mail.example.edu", "addresses": [ME]}


@pytest.fixture
def mac():
    """A Mac whose Mail and Calendar have two accounts, each with calendars."""
    f = na.FakeNativeHelper()
    f.add_account("iCloud", [CLOUD], na.ROLE_DEFAULTS["icloud"].values(), kind="iCloud")
    f.add_account("Work", [ME], na.ROLE_DEFAULTS["exchange"].values())
    for cid, title, source, writable, kind in (
            ("C-HOME", "Home", "iCloud", True, "caldav"), ("C-SHARED", "Kim's", "iCloud", False, "caldav"),
            ("C-WORK", "Calendar", ME, True, "exchange"), ("C-HOL", "Holidays", "Work", False, "subscribed"),
            ("C-BDAY", "Birthdays", "Other", False, "birthdays")):
        f.add_calendar(cid, title, writable=writable, source_type=kind)
        f.calendars[cid]["source"] = source
    return f


@pytest.mark.parametrize("type_, server, kind", [
    ("iCloud", "", "icloud"), ("imap", "p01-imap.mail.me.com", "icloud"), ("ews", "mail.example.edu", "exchange"),
    ("imap", "outlook.office365.com", "exchange"), ("imap", "imap.gmail.com", "gmail"),
    ("imap", "imap.example.org", "imap"), ("pop", "notgmail.com.example.org", "imap")])
def test_an_accounts_kind_comes_from_mails_type_and_server(type_, server, kind):
    assert na.account_kind(type_, server) == kind


def test_the_scope_names_the_picked_accounts_and_their_own_calendars(mac, priv):
    out = na.fill_scope([PICKED_CLOUD], na.NativeHelper(mac))
    path = priv / na.SCOPE_FILE
    assert path.stat().st_mode & 0o777 == 0o600
    scope = na.load_scope()
    assert [(a.name, a.kind, a.addresses) for a in scope.accounts] == [("iCloud", "icloud", [CLOUD])]
    assert scope.accounts[0].mailboxes == na.ROLE_DEFAULTS["icloud"]
    assert scope.calendars == {"C-HOME": {"title": "Home", "blocking": True, "write": False}}
    assert (out["calendars"], out["left_out"], out["renamed"]) == (["Home"], [], [])
    assert na.scope_line(scope) == f"May be read from this Mac: the mail of {CLOUD}, and 1 calendar."


def test_no_answer_from_the_helper_names_no_calendar_and_asks_once(priv):
    asked = []

    def dead(req):
        asked.append(req["verb"])
        raise na.NativeError("timeout", "no agent")
    for helper in (None, na.NativeHelper(dead)):
        out = na.fill_scope([PICKED_CLOUD, PICKED_WORK], helper)
        assert not out["scope"].calendars and len(out["scope"].accounts) == 2
    assert asked == ["list-calendars"]
    assert na.scope_line(out["scope"]).endswith(", and no calendar yet.")


def test_a_mailbox_is_taken_only_when_one_has_the_usual_name(mac, priv):
    boxes = mac.accounts["Work"]["mailboxes"]
    del boxes["Sent Items"], boxes["Deleted Items"], boxes["Archive"]
    boxes.update({"Sent": [], "Trash": [], "Deleted Messages": []})
    na.fill_scope([PICKED_WORK], na.NativeHelper(mac))
    acct, = json.loads((priv / na.SCOPE_FILE).read_text())["mail"]["accounts"]
    assert acct["mailboxes"] == {"sentitems": "Sent"}, "two names for the bin, none for the archive"
    assert na.load_scope().accounts[0].search == ["Inbox", "Sent", "Archive"]


def test_what_the_owner_wrote_in_the_scope_file_stays(mac, priv):
    mine = {"backend": {"availability": "none"}, "note": "mine",
            "mail": {"search_days": 30, "accounts": [
                {"name": "Work", "kind": "exchange", "addresses": [ME.upper()], "search": ["Inbox"],
                 "mailboxes": {"sentitems": "Projects"}}]},
            "calendar": {"calendars": [{"id": "C-WORK", "title": "Calendar", "blocking": False}],
                         "default": "C-WORK"}}
    path = priv / na.SCOPE_FILE
    path.write_text(json.dumps(mine))
    path.chmod(0o600)
    mac.add_calendar("C-WORK2", "Left out by hand")
    mac.calendars["C-WORK2"]["source"] = "Work"
    assert not na.fill_scope([PICKED_WORK], na.NativeHelper(mac))["calendars"]
    assert json.loads(path.read_text()) == mine
    na.fill_scope([PICKED_WORK, PICKED_CLOUD], na.NativeHelper(mac))
    doc = json.loads(path.read_text())
    assert doc["mail"]["accounts"][0] == mine["mail"]["accounts"][0] and doc["mail"]["search_days"] == 30
    assert doc["calendar"]["calendars"][0] == mine["calendar"]["calendars"][0]
    assert doc["calendar"]["default"] == "C-WORK" and doc["note"] == "mine" and doc["backend"] == mine["backend"]
    assert [a["name"] for a in doc["mail"]["accounts"]] == ["Work", "iCloud"]
    assert [c["id"] for c in doc["calendar"]["calendars"]] == ["C-WORK", "C-HOME"]


KIM = "kim@icloud.example"
TWIN = {**PICKED_CLOUD, "addresses": [KIM]}


def test_a_mailbox_written_by_hand_wins_over_the_one_found(mac, priv):
    """The bin is missing under its usual name, so one is found for it; the
    one written by hand for another role stays."""
    boxes = mac.accounts["Work"]["mailboxes"]
    del boxes["Sent Items"], boxes["Deleted Items"]
    boxes.update({"Sent": [], "Trash": []})
    (priv / na.SCOPE_FILE).write_text(json.dumps({"mail": {"accounts": [
        {"name": "Work", "kind": "exchange", "addresses": [ME], "mailboxes": {"sentitems": "By hand"}}]}}))
    (priv / na.SCOPE_FILE).chmod(0o600)
    na.fill_scope([PICKED_WORK], na.NativeHelper(mac))
    acct, = json.loads((priv / na.SCOPE_FILE).read_text())["mail"]["accounts"]
    assert acct["mailboxes"] == {"sentitems": "By hand", "deleteditems": "Trash"}


@pytest.mark.parametrize("enabled", [True, False])
def test_an_account_whose_name_another_one_in_mail_has_is_left_out(mac, priv, enabled):
    """Mail finds an account by its name, so neither the mail nor the
    calendars of the other one may come in under it."""
    listed = [PICKED_CLOUD, {**TWIN, "enabled": enabled}]
    out = na.fill_scope([PICKED_CLOUD], na.NativeHelper(mac), listed=listed)
    assert out["scope"] == na.NativeScope() and not (priv / na.SCOPE_FILE).exists()
    assert [x["addresses"] for x in out["left_out"]] == [{CLOUD}]
    assert "two accounts named iCloud" in out["left_out"][0]["why"]
    # One that is in the file already gets no calendar while the name is shared.
    na.fill_scope([PICKED_CLOUD])
    assert na.fill_scope([PICKED_CLOUD], na.NativeHelper(mac), listed=listed)["left_out"]
    assert not na.load_scope().calendars


def test_an_account_renamed_in_mail_is_read_under_its_new_name(mac, priv, monkeypatch, capsys):
    na.fill_scope([PICKED_CLOUD])
    now = {**PICKED_CLOUD, "name": "Private"}
    out = na.fill_scope([now], na.NativeHelper(mac), listed=[now, PICKED_WORK])
    assert out["renamed"] == [("iCloud", "Private")] and [a.name for a in out["scope"].accounts] == ["Private"]
    # The command finds it by its address, and takes the calendars of the new name.
    mac.accounts["Again"] = mac.accounts.pop("iCloud")
    mac.calendars["C-HOME"]["source"] = "Again"
    assert _fill_command(monkeypatch, mac) == 0
    text = capsys.readouterr().out
    assert "Private is named Again in Mail now" in text and "Added: Home." in text
    assert [a.name for a in na.load_scope().accounts] == ["Again"]


def test_an_account_put_in_the_place_of_another_is_named_for_what_it_is(mac, priv, monkeypatch, capsys):
    na.fill_scope([PICKED_CLOUD])
    before = (priv / na.SCOPE_FILE).read_bytes()
    left, = na.fill_scope([TWIN], na.NativeHelper(mac), listed=[TWIN])["left_out"]
    assert left["why"].startswith(f"Another account named iCloud was chosen before: {CLOUD}. Give {KIM} its own")
    mac.accounts["iCloud"]["addresses"] = [KIM]
    _fill_command(monkeypatch, mac)
    out = capsys.readouterr().out
    assert f"The account named iCloud in Mail is not {CLOUD} any more." in out and "Added" not in out
    assert (priv / na.SCOPE_FILE).read_bytes() == before


def test_calendars_come_in_once_for_an_account_in_the_file(mac, priv, monkeypatch):
    """Setup run again adds the calendars of a new account only: those taken
    out by hand stay out. The command adds them for an account with none."""
    na.fill_scope([PICKED_CLOUD, PICKED_WORK], na.NativeHelper(mac))
    path = priv / na.SCOPE_FILE
    doc = json.loads(path.read_text())
    doc["calendar"]["calendars"] = [c for c in doc["calendar"]["calendars"] if c["id"] == "C-HOME"]
    path.write_text(json.dumps(doc))
    assert na.fill_scope([PICKED_CLOUD, PICKED_WORK], na.NativeHelper(mac))["calendars"] == []
    assert json.loads(path.read_text()) == doc
    assert _fill_command(monkeypatch, mac) == 0
    assert set(na.load_scope().calendars) == {"C-HOME", "C-WORK"}


def test_fill_scope_says_when_no_calendar_goes_with_the_accounts(mac, priv, monkeypatch, capsys):
    na.fill_scope([PICKED_CLOUD])
    mac.calendars["C-HOME"]["source"] = "Elsewhere"
    assert _fill_command(monkeypatch, mac) == 0
    out = capsys.readouterr().out
    assert "No calendar on this Mac goes with these accounts." in out and "native_accounts.py calendars" in out


def test_with_the_calendar_elsewhere_fill_scope_leaves_the_macs_alone(mac, priv, monkeypatch, capsys):
    import accounts
    na.fill_scope([PICKED_CLOUD])
    accounts.write_owner_choice({"mail": {"backend": "macos"}, "calendar": {"backend": "graph"}})
    mac.permissions["calendar"] = "not-determined"
    assert _fill_command(monkeypatch, mac) == 0
    assert mac.permissions["calendar"] == "not-determined" and "list-calendars" not in mac.calls
    assert f"May be read from this Mac: the mail of {CLOUD}.\n" in capsys.readouterr().out


@pytest.mark.parametrize("text, mode", [("{broken", 0o600), ('{"mail": {"accounts": ["Work"]}}', 0o600),
                                        ('{"mail": {"accounts": [{"name": "Work"}]}}', 0o600), ("{}", 0o666)])
def test_a_scope_file_that_cannot_be_used_is_not_replaced(priv, text, mode):
    path = priv / na.SCOPE_FILE
    path.write_text(text)
    path.chmod(mode)
    with pytest.raises(ValueError, match="cannot be used"):
        na.fill_scope([PICKED_CLOUD])
    assert path.read_text() == text


def _fill_command(monkeypatch, helper, owner=True):
    import accounts
    monkeypatch.setattr(accounts, "is_owner", lambda: owner)
    monkeypatch.setattr(na, "_resident_euid", lambda: False)
    monkeypatch.setattr(na, "_cli_helper", lambda timeout=None: na.NativeHelper(helper))
    return na.main(["fill-scope"])


def test_fill_scope_asks_and_then_names_the_calendars(mac, priv, monkeypatch, capsys):
    assert _fill_command(monkeypatch, mac) == 1
    assert "No account" in capsys.readouterr().err and not mac.calls
    na.fill_scope([PICKED_CLOUD])
    mac.permissions["calendar"] = mac.permissions["contacts"] = "not-determined"
    assert _fill_command(monkeypatch, mac) == 0
    out = capsys.readouterr().out
    assert "Added: Home." in out and "and 1 calendar." in out
    assert set(na.load_scope().calendars) == {"C-HOME"}
    assert mac.permissions["contacts"] == "not-determined", "contacts are not used, so not asked for"
    assert _fill_command(monkeypatch, mac) == 0
    assert "Added" not in capsys.readouterr().out


def test_fill_scope_says_what_is_missing(mac, priv, monkeypatch, capsys):
    na.fill_scope([PICKED_CLOUD])
    before = (priv / na.SCOPE_FILE).read_bytes()
    mac.permissions["calendar"], mac.mail_running = "denied", False
    assert _fill_command(monkeypatch, mac) == 1
    out = capsys.readouterr().out
    assert "Mail is closed: open it, then run this again." in out
    assert "Privacy & Security > Calendars" in out and "no calendar yet" in out

    def dead(req):
        raise na.NativeError("internal", "no queue")
    assert _fill_command(monkeypatch, dead) == 1
    assert "native_app.py install" in capsys.readouterr().err
    assert (priv / na.SCOPE_FILE).read_bytes() == before


def test_fill_scope_is_refused_in_a_resident_process(mac, priv, monkeypatch, capsys):
    na.fill_scope([PICKED_CLOUD])
    before = (priv / na.SCOPE_FILE).read_bytes()
    assert _fill_command(monkeypatch, mac, owner=False) == 2
    monkeypatch.setattr(na, "_resident_euid", lambda: True)
    assert na.main(["fill-scope"]) == 2
    assert not mac.calls and (priv / na.SCOPE_FILE).read_bytes() == before
    assert "as the owner" in capsys.readouterr().err


def test_the_doctor_names_fill_scope_when_an_account_has_no_calendar(tmp_path, mac):
    scope = na.scope_from_dict({"backend": {"mail": "macos", "calendar": "macos"},
                                "mail": {"accounts": [{"name": "iCloud", "kind": "icloud", "addresses": [CLOUD]}]}})
    kw = dict(config_path=tmp_path / "x.json", helper=na.NativeHelper(mac), platform="darwin",
              owa_token=lambda: "t")
    row = _rows(scope=scope, **kw)["native accounts: calendars"]
    assert row["status"] == "FAIL" and row["fix"].endswith("native_accounts.py fill-scope")


# ── the fake as the app answers ──────────────────────────────────────

def test_the_read_only_fake_refuses_what_the_app_refuses():
    h = na.NativeHelper(na.FakeNativeHelper(read_only=True))
    for verb, kind in na.HELPER_VERBS.items():
        approval = na._Approval(verb) if kind == "gated" else None
        if kind in na.SERVED_CLASSES:
            continue
        with pytest.raises(na.NativeError) as e:
            h.call(verb, {}, approval=approval)
        assert e.value.code == "permission-denied" and "only reads" in str(e.value), verb
    assert h.call("status")["protocol"] == na.PROTOCOL_VERSION


@pytest.mark.parametrize("seconds, asked", [(300, 3), (0, 1)])
def test_request_access_asks_again_while_a_prompt_is_open(seconds, asked):
    answers = [{"waiting": True}, {"waiting": True}, {"waiting": False}]
    seen = []

    class Helper:
        def call(self, verb, args):
            seen.append(verb)
            return answers[len(seen) - 1]
    assert na.request_access(Helper(), seconds) == answers[asked - 1]
    assert seen == ["request-access"] * asked


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
