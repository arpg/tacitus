"""The assistant's mail tools on a Gmail install (preprocessor/mail_routes.py).

graph_actions' mail verbs answer with their Gmail command, or say they are
Outlook only, before the call leaves; archive-message and
archive-conversation run on the Gmail backend; on an Outlook install none
of it answers and the archive verbs make the requests they made before.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

EA_DIR = Path(tempfile.mkdtemp(prefix="ea-test-mail-routes-"))
os.environ["EA_DIR"] = str(EA_DIR)
for sub in ("config", "state", "logs"):
    (EA_DIR / sub).mkdir(parents=True, exist_ok=True)
OWNER = "wren.fairbanks84@example.com"
(EA_DIR / "config" / "user-profile.json").write_text(json.dumps({
    "name": "Wren Fairbanks", "email": OWNER}))

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "tests"))

import accounts  # noqa: E402
import ea_config  # noqa: E402
import gmail_client  # noqa: E402
import graph_actions as ga  # noqa: E402
import mail_actions  # noqa: E402
import mail_mediation as MM  # noqa: E402
import mail_routes  # noqa: E402

CONFIG = Path(ea_config.CONFIG_FILE)


@pytest.fixture()
def gmail_install():
    CONFIG.write_text(json.dumps({"mail": {"backend": "gmail", "account": OWNER},
                                  "calendar": {"backend": "google", "account": OWNER}}))
    yield
    CONFIG.unlink()


@pytest.fixture()
def outlook_install():
    CONFIG.write_text(json.dumps({"mail": {"backend": "graph"}}))
    yield
    CONFIG.unlink()


def _verbs(parser) -> set:
    sub = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    return set(sub.choices)


def test_every_verb_in_the_table_is_a_graph_actions_verb():
    have = _verbs(ga.build_parser())
    named = set(mail_routes.TWINS) | set(mail_routes.OUTLOOK_ONLY) | set(mail_routes.ON_GMAIL)
    assert named <= have, named - have
    assert not set(mail_routes.TWINS) & set(mail_routes.OUTLOOK_ONLY)


def test_every_twin_names_a_verb_the_assistant_may_run():
    """A twin is a unified verb, or a gmail_client verb the unified CLI does
    not run (those are denied to the assistant directly); each is a SAFE
    verb, so it reaches the mediator."""
    unified = _verbs(mail_actions.build_parser())
    gmail_verbs = _verbs(gmail_client.build_parser())
    denied = {v for by in mail_actions.DELEGATE.values() for t, v in by.values() if t == "gmail_client"}
    for verb, use in mail_routes.TWINS.items():
        tool, twin = use.split()[0], use.split()[1]
        if tool == "mail_actions.py":
            assert twin in unified and "--provider gmail" in use, verb
            assert MM.is_safe("mail_actions", twin), verb
        else:
            assert tool == "gmail_client.py", verb
            assert twin in gmail_verbs and twin not in denied, verb
            assert MM.is_safe("gmail_client", twin), verb


def test_nothing_answers_on_an_outlook_install(outlook_install):
    for verb in list(mail_routes.TWINS) + list(mail_routes.OUTLOOK_ONLY):
        assert mail_routes.gmail_answer(verb) is None, verb
    assert mail_routes.gmail_client_or_none() is None


def test_a_gmail_install_gets_the_gmail_command_with_its_account(gmail_install):
    a = mail_routes.gmail_answer("get-conversation")
    assert a["status"] == "error" and a["provider"] == "gmail"
    assert a["use"] == f"gmail_client.py get-thread --email {OWNER} --thread-id <thread id>"
    assert "get-thread" in a["message"] and "Outlook only" in a["message"]
    s = mail_routes.gmail_answer("search-mail")
    assert s["use"].startswith("mail_actions.py search --provider gmail")


def test_an_outlook_only_verb_says_what_to_do_instead(gmail_install):
    a = mail_routes.gmail_answer("snooze-message")
    assert a["outlook_only"] is True and "--deadline" in a["message"]
    assert "labels" in mail_routes.gmail_answer("set-categories")["message"]


def test_calendar_bot_and_archive_verbs_run_on_a_gmail_install(gmail_install):
    for verb in ("calendar-view", "get-event", "create-event", "send-draft", "request-confirm",
                 "draft-states", "get-gmail-draft", "send-gmail-draft", "web-links",
                 "archive-message", "archive-conversation"):
        assert mail_routes.gmail_answer(verb) is None, verb


def test_the_cli_answers_before_the_call_leaves(gmail_install):
    """graph_actions on a Gmail install: the answer and exit 2, with no
    mediator request (the refusal comes before forward_or_none)."""
    env = dict(os.environ, EA_DIR=str(EA_DIR))
    r = subprocess.run([sys.executable, str(REPO / "preprocessor" / "graph_actions.py"),
                        "get-conversation", "--conversation-id", "thread-made-up-1"],
                       capture_output=True, text=True, env=env, timeout=60)
    assert r.returncode == 2, r.stderr[-1500:]
    out = json.loads(r.stdout)
    assert out["use"].startswith("gmail_client.py get-thread --email")


# ── the archive verbs ─────────────────────────────────────────────────

def _run(fn, **kw):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        fn(argparse.Namespace(**kw))
    return json.loads(out.getvalue())


def test_archive_on_outlook_makes_the_requests_it_made_before(outlook_install, monkeypatch):
    calls = []
    monkeypatch.setattr(ga.graph, "graph_post",
                        lambda ep, body: calls.append(("POST", ep, body)) or {"id": "M1-NEW"})
    monkeypatch.setattr(ga.graph, "graph_get", lambda ep, params=None: calls.append(
        ("GET", ep, params)) or {"value": [{"id": "M2", "subject": "s"}]})
    assert _run(ga.cmd_archive_message, message_id="M1") == {"archived": True, "id": "M1-NEW"}
    out = _run(ga.cmd_archive_conversation, conversation_id="conv-1")
    assert out["archived_ids"] == ["M2"]
    assert calls == [
        ("POST", "/me/messages/M1/move", {"destinationId": "archive"}),
        ("GET", "/me/mailFolders/inbox/messages",
         {"$filter": "conversationId eq 'conv-1'", "$select": "id,subject", "$top": 50}),
        ("POST", "/me/messages/M2/move", {"destinationId": "archive"}),
    ]


def _gmail_backend(scopes=None):
    import gmail_backend
    from gmail_stub import FakeGmail, from_graph
    who = {"emailAddress": {"address": "sol.dunmore11@example.com", "name": "Sol Dunmore"}}
    base = {"subject": "Notes", "bodyPreview": "Here are the notes.", "from": who, "sender": who,
            "toRecipients": [{"emailAddress": {"address": OWNER, "name": OWNER}}],
            "ccRecipients": [], "isRead": True, "flag": {"flagStatus": "notFlagged"}}
    raw = {
        "G1": from_graph(dict(base, id="G1", conversationId="T1",
                              receivedDateTime="2026-11-30T10:00:00Z",
                              sentDateTime="2026-11-30T10:00:00Z")),
        "G2": from_graph(dict(base, id="G2", conversationId="T1",
                              receivedDateTime="2026-11-30T11:00:00Z",
                              sentDateTime="2026-11-30T11:00:00Z")),
    }
    svc = FakeGmail(raw, scopes=scopes)
    return gmail_backend.GmailBackend(OWNER, service=svc), svc


def test_archive_on_gmail_takes_the_inbox_label_off(gmail_install, monkeypatch):
    backend, svc = _gmail_backend()
    monkeypatch.setitem(accounts._CLIENTS["mail"], "gmail", lambda: backend)
    monkeypatch.setattr(ga.graph, "graph_post", lambda *a, **k: pytest.fail("Graph was asked"))
    assert _run(ga.cmd_archive_message, message_id="G1") == {"archived": True, "id": "G1"}
    assert "INBOX" not in svc.messages_by_id["G1"]["labelIds"]
    out = _run(ga.cmd_archive_conversation, conversation_id="T1")
    assert out["archived_ids"] == ["G2"] and out["errors"] == []
    assert "INBOX" not in svc.messages_by_id["G2"]["labelIds"]


def test_archive_on_gmail_without_the_label_sign_in_says_which_sign_in(gmail_install, monkeypatch):
    backend, _svc = _gmail_backend(scopes=[])
    monkeypatch.setitem(accounts._CLIENTS["mail"], "gmail", lambda: backend)
    out = _run(ga.cmd_archive_message, message_id="G1")
    assert out["status"] == "error" and "--labels" in out["message"]


# ── the unified CLI's account ─────────────────────────────────────────

def test_a_gmail_install_with_no_gmail_accounts_list_drafts_from_its_mail_account(gmail_install):
    assert mail_actions._gmail_account(None) == OWNER
    assert mail_actions._gmail_account("other.box@example.com") == "other.box@example.com"


def test_an_outlook_install_with_no_gmail_accounts_has_no_gmail_account(outlook_install):
    assert mail_actions._gmail_account(None) == ""
