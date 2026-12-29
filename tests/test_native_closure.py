"""What closes a row when the mail is the one Mail shows on this Mac: made-up
threads in FakeNativeHelper, read and judged as the hourly closure check and
ledger_sync do.

A thread there is named by its messages' own headers, and a sender line is
the sender's own text. So the user's reply is the copy in his Sent mailbox,
an acknowledgement only asks (closure.on_macs_mail), and a read that failed
closes nothing. Rows that Outlook or Gmail feeds are judged as before."""
import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "preprocessor"))
import accounts  # noqa: E402
import closure  # noqa: E402
import closure_scrubber as cs  # noqa: E402
import ledger  # noqa: E402
import ledger_sync as ls  # noqa: E402
import native_accounts as na  # noqa: E402

ME = "owner@example.edu"
HOME = "owner@home.example.net"
KIM = "kim@partner.example.org"
ROOT_ID = "<ask-1@partner.example.org>"
THREAD = na.conversation_handle("ask-1@partner.example.org")
ASK = na.message_handle("ask-1@partner.example.org")
WHOLE = ["Inbox", "Sent Items", "Archive", "Drafts", "Deleted Items"]
SCOPE = {"backend": {"mail": "macos"}, "mail": {"accounts": [
    {"name": "Work", "kind": "exchange", "addresses": [ME]},
    {"name": "Home", "kind": "exchange", "addresses": [HOME]}]}}


def _ago(hours):
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
def choose(tmp_path, monkeypatch):
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(private))
    monkeypatch.setenv("EA_DIR", str(tmp_path / "ea"))
    monkeypatch.setattr(accounts, "is_owner", lambda: True)

    def choose(backend, account=""):
        accounts.write_owner_choice({"mail": {"backend": backend, "account": account},
                                     "calendar": {"backend": "graph", "account": ""}})
        assert accounts.configured("mail") == backend
    return choose


@pytest.fixture
def fake():
    f = na.FakeNativeHelper(read_only=True)
    f.add_account("Work", [ME], WHOLE)
    f.add_account("Home", [HOME], WHOLE)
    f.add_message("Work", "Inbox", ROOT_ID, "Budget review", f"Kim Roe <{KIM}>", to=[ME], date=_ago(30),
                  content="Can you send the budget?")
    return f


@pytest.fixture
def mail(fake, choose, tmp_path, monkeypatch):
    choose("macos")
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "ledger.db")
    monkeypatch.setattr(cs, "_user_addresses", lambda: {ME})
    client = na.NativeMailClient(na.NativeHelper(fake), na.scope_from_dict(SCOPE), None,
                                 is_resident=lambda: False)
    monkeypatch.setattr(accounts, "mail", lambda: client)
    monkeypatch.setattr(cs, "_backend_calendar", lambda client: None)
    monkeypatch.setattr(cs, "_move_reader", lambda graph: None)
    monkeypatch.setattr(ls, "_GRAPH", client)
    monkeypatch.setattr(ls, "_SENT_FOLDER", [])
    return client


def _row(rid="response-1", description="Kim Roe asks for the budget", *, conv=THREAD, sender=KIM,
         kind="response_needed", meta=None, at=29, source=ASK):
    db = ledger._get_db()
    db.execute("INSERT INTO ledger (id, type, status, description, from_email, from_name, source_message_id, "
               "conversation_id, date_identified, last_action, notes, metadata, created_at, updated_at) "
               "VALUES (?, ?, 'open', ?, ?, '', ?, ?, ?, '', '', ?, ?, ?)",
               (rid, kind, description, sender, source, conv, _ago(at), json.dumps(meta or {}), _ago(at), _ago(at)))
    db.commit()
    db.close()


def _renewed(hours, **meta):
    """The metadata of a row that a new message opened again."""
    return {"close_vetoes": {closure.NEW_ASK: _ago(hours)}, **meta}


def _reply(fake, account="Work", mailbox="Sent Items", sender=ME, *, mid="<answer-2@example.edu>",
           subject="Re: Budget review", to=(KIM,), hours=20, content="Here it is."):
    return fake.add_message(account, mailbox, mid, subject, sender, to=list(to), date=_ago(hours),
                            content=content, in_reply_to=ROOT_ID, references=ROOT_ID)


def _check(capsys):
    """{row: (what the run did, its signal)} of one live check."""
    cs.cmd_check(argparse.Namespace(dry_run=False, no_gmail=True, json=True))
    got = json.loads(capsys.readouterr().out)
    return {c["id"]: (c["action"], c["reason"].split(" ", 1)[0]) for c in got["closures"]}


def _archive_all(fake):
    boxes = fake.accounts["Work"]["mailboxes"]
    boxes["Archive"] += [{**m, "mailbox": "Archive"} for m in boxes["Inbox"]]
    boxes["Inbox"].clear()


def _sync(mail, capsys):
    """What one run of ledger_sync says, with the mailboxes listed anew."""
    mail._held_by.clear()
    ls.cmd_check(argparse.Namespace())
    return json.loads(capsys.readouterr().out)


CLOSED = {"response-1": ("closed", "user_replied_outlook")}


# ── the user's own reply ──────────────────────────────────────────────

@pytest.mark.parametrize("account, sender", [("Work", ME), ("Home", HOME)])
def test_the_users_reply_closes_the_row_from_whichever_account(mail, fake, capsys, account, sender):
    _row()
    assert _check(capsys) == {}
    _reply(fake, account, sender=sender)
    assert _check(capsys) == CLOSED
    assert ledger.get_entry("response-1")["status"] == "completed"


def test_an_archived_conversation_is_still_joined(mail, fake, capsys):
    _row()
    _archive_all(fake)
    _reply(fake)
    assert _check(capsys) == CLOSED


@pytest.mark.parametrize("mailbox, sender", [("Inbox", ME), ("Archive", ME), ("Sent Items", "x@other.example.org")])
def test_only_the_users_copy_in_a_sent_mailbox_is_his_reply(mail, fake, capsys, mailbox, sender):
    _row()
    _row("response-2", "RSVP: respond to the invitation Quarterly Sensor Review", conv="", sender="")
    _reply(fake, mailbox=mailbox, sender=sender)
    _reply(fake, mailbox=mailbox, sender=sender, mid="<answer-3@example.edu>",
           subject="Accepted: Quarterly Sensor Review")
    assert _check(capsys) == {}


def test_an_answer_to_an_invite_closes_only_the_row_that_quotes_it(mail, fake, capsys):
    _row("response-2", "RSVP: respond to the invitation Quarterly Sensor Review", conv="", sender="")
    _row("response-3", "RSVP: respond to the invitation Spring Sensor Workshop", conv="", sender="")
    fake.add_message("Work", "Sent Items", "<yes-4@example.edu>", "Accepted: Quarterly Sensor Review", ME,
                     to=[KIM], date=_ago(5))
    assert {k: v[1] for k, v in _check(capsys).items()} == {"response-2": "meeting_response_sent"}


def test_a_renewed_row_takes_only_the_users_own_answer(mail, fake, capsys):
    """Kim wrote again after the row closed. A message that only names the
    user as its sender is no answer to that."""
    _row(meta=_renewed(10))
    _reply(fake, mailbox="Inbox", sender=f"Kim Roe <{KIM}>", mid="<more-5@partner.example.org>", to=[ME], hours=9)
    _reply(fake, mailbox="Inbox", mid="<says-6@other.example.org>", hours=8)

    def signal():
        cs.cmd_new_ask_reply(argparse.Namespace(id="response-1", sent_now=False))
        return json.loads(capsys.readouterr().out)["signal"]
    assert signal() == ""
    _reply(fake, hours=7)
    assert signal() == closure.NEW_ASK_REPLY
    assert _check(capsys)["response-1"][1] == closure.NEW_ASK_REPLY


def test_a_message_that_names_the_user_never_answers_the_newer_ask(mail, fake, capsys):
    """He answered, Kim wrote again, and then a message came that only says
    it is from him."""
    _row(meta=_renewed(10))
    _reply(fake, hours=9)
    _reply(fake, mailbox="Inbox", sender=f"Kim Roe <{KIM}>", mid="<more-5@partner.example.org>", to=[ME], hours=8)
    _reply(fake, mailbox="Inbox", mid="<says-6@other.example.org>", hours=7)
    assert _check(capsys) == {"response-1": ("proposed", "user_replied_outlook")}


# ── what other people send ────────────────────────────────────────────

@pytest.mark.parametrize("sender", ["Desk <desk@other.example.org>", f"Kim Roe <{KIM}>"])
def test_an_acknowledgement_in_the_thread_closes_nothing(mail, fake, capsys, sender):
    _row(description="Submit the budget to the portal", kind="deadline")
    _reply(fake, mailbox="Inbox", sender=sender, mid="<ack-7@other.example.org>", to=[ME],
           subject="Budget review: submission received", content="Thank you for your submission. We have received it.")
    got = _check(capsys)
    assert ledger.get_entry("response-1")["status"] == "open"
    assert {a for a, _s in got.values()} <= {"proposed"}


# ── a read that failed ────────────────────────────────────────────────

@pytest.mark.parametrize("code", ["timeout", "mail-not-running"])
def test_a_sent_mailbox_that_does_not_answer_closes_nothing(mail, fake, capsys, monkeypatch, code):
    # The row is quiet for longer than a week: only a run that read the mail
    # may say so.
    _row(at=24 * 20, conv=na.conversation_handle("old-8@partner.example.org"),
         meta=_renewed(24 * 9, thread_brief={"latest": _ago(24 * 9)}))
    told = []
    scrub = cs.scrub_closures
    monkeypatch.setattr(cs, "scrub_closures", lambda **kw: told.append(kw["mail_read"]) or scrub(**kw))
    fake.failing = {("Home", "Sent Items"): code}
    assert _check(capsys) == {} and told == [False]
    fake.failing = {}
    assert _check(capsys)["response-1"][1] == cs.QUIET_WEEK_SIGNAL and told == [False, True]


# ── where the row's mail is ───────────────────────────────────────────

def _state(mid=ASK):
    return ls._message_inbox_state(mid, ls._get_inbox_folder_id(), THREAD)[0]


def test_where_the_mail_is_and_how_it_left(mail, fake):
    boxes = fake.accounts["Work"]["mailboxes"]
    assert _state() == ls.IN_INBOX
    for box, how in (("Archive", "moved"), ("Deleted Items", "deleted")):
        mail._held_by.clear()
        held = next(b for b in ("Inbox", "Archive") if boxes[b])
        boxes[box].append({**boxes[held].pop(), "mailbox": box})
        assert _state() == ls.ARCHIVED and ls._left_how(ASK) == how
    mail._held_by.clear()
    fake.failing = {("Work", "Inbox"): "timeout"}
    assert _state() == ls.UNKNOWN


def test_a_message_id_that_two_messages_carry_closes_nothing(mail, fake):
    """One of the two is in the inbox, and nothing says which one the row
    is about: its mail has not left."""
    fake.add_message("Work", "Archive", ROOT_ID, "Another", "x@other.example.org", to=[ME], date=_ago(5))
    assert _state() == ls.IN_INBOX
    with pytest.raises(na.NativeError) as e:
        mail.get_message_fields(ASK, ("subject",))
    assert e.value.detail == {"ambiguous": True}


TASK = "task-abcdefghijkl"
EVE = "eve@other.example.org"


@pytest.mark.parametrize("mailbox, sender", [("Sent Items", ME), ("Inbox", EVE), ("Deleted Items", EVE)])
def test_a_row_whose_mail_is_in_no_mailbox_is_left_alone(mail, fake, capsys, mailbox, sender):
    """The inbox can be empty while Mail downloads an account again. Another
    message of the thread, his own or a stranger's, is not the row's mail."""
    _row()
    assert _sync(mail, capsys)["closed"] == 0
    fake.accounts["Work"]["mailboxes"]["Inbox"].clear()
    _reply(fake, mailbox=mailbox, sender=sender)
    got = _sync(mail, capsys)
    row = ledger.get_entry("response-1")
    assert (got["closed"], got["unresolved"], row["status"], row["source_message_id"]) == (0, 1, "open", ASK)
    assert "healed_message_ids" not in got


@pytest.mark.parametrize("sender, to, closed", [
    (ME, KIM, 1), (HOME, KIM, 1), (ME, EVE, 0), ("alias@other.example", KIM, 0), (None, None, 0)])
def test_a_reply_and_an_archive_close_the_work_only_when_the_asker_got_the_reply(
        mail, fake, capsys, sender, to, closed):
    """Kim's mail is archived. The user answered Kim, or only someone else
    who wrote in the thread, or nobody."""
    _row(TASK, kind="task")
    _reply(fake, mailbox="Inbox", sender=EVE, mid="<too-6@other.example.org>", to=[ME], hours=22)
    _reply(fake, mailbox="Inbox", sender=KIM, mid="<more-5@partner.example.org>", to=[ME], hours=21)
    if sender:
        _reply(fake, sender=sender, to=[to])
    assert _sync(mail, capsys)["closed"] == 0
    _archive_all(fake)
    got = _sync(mail, capsys)
    assert got["closed"] == closed and got.get("proposed", []) == ([] if closed else [TASK])
    assert ledger.get_entry(TASK)["status"] == ("completed" if closed else "open")


# ── a choice that cannot be read ──────────────────────────────────────

def test_an_acknowledgement_asks_when_the_choice_of_mail_cannot_be_read(choose):
    row = {"id": "deadline-1", "type": "deadline", "status": "open", "description": "Submit the budget",
           "closes_on": "submission"}
    ack = "inbound_ack:submission-ack"
    choose("graph")
    assert closure.tier(ack, row) == closure.DECISIVE
    accounts.owner_file().write_text("{")
    with pytest.raises(accounts.AccountsUnreadable):
        accounts.configured("mail")
    assert closure.tier(ack, row) == closure.PROPOSAL


# ── the other two mailboxes ───────────────────────────────────────────

@pytest.mark.parametrize("backend, account", [("graph", ""), ("gmail", ME)])
def test_outlook_and_gmail_rows_are_judged_as_before(mail, choose, backend, account):
    choose(backend, account)
    msg = {"conversationId": THREAD, "subject": "Re: Budget review", "sentDateTime": _ago(3),
           "receivedDateTime": _ago(3), "from": {"emailAddress": {"address": ME}},
           "toRecipients": [{"emailAddress": {"address": KIM}}], "ccRecipients": []}
    msgs = [msg]
    assert cs._by_the_user(msgs, {ME}) is msgs
    _row()
    got = cs.scrub_closures(outlook_sent=msgs, outlook_inbox=[])
    assert [(c["id"], c["action"]) for c in got["closures"]] == [("response-1", "closed")]
