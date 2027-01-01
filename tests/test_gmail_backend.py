"""preprocessor/gmail_backend.py and google_calendar_backend.py: the Gmail
and Google calendar backends of the accounts seam, over a made-up Gmail and
Calendar API (tests/gmail_stub.py). No call reaches Google.

  1. A Gmail message reads back in Graph's shape, field by field.
  2. Folders, windows, stars, threads and attachments map as the module's
     field map says; what Gmail lacks reads as the contract allows.
  3. ledger_sync's three reads, and a 404 that ledger_sync reads as Outlook's.
  4. Rate refusals are retried and counted; other errors are not.
  5. Google calendar events read back as calendarView events.
"""
from __future__ import annotations

import base64
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

EA_DIR = Path(tempfile.mkdtemp(prefix="ea-test-gmail-backend-"))
os.environ["EA_DIR"] = str(EA_DIR)
(EA_DIR / "config").mkdir(parents=True, exist_ok=True)

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "tests"))

import gmail_backend as gb  # noqa: E402
import google_calendar_backend as gcb  # noqa: E402
import requests  # noqa: E402
from gmail_stub import FakeGmail, from_graph, http_error  # noqa: E402

NOW = datetime.now(timezone.utc).replace(microsecond=0)
ME = "rook.talbot@example.com"


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _graph_msg(mid, subject, preview, *, minutes_ago=60, frm="mara.quill4@example.org",
               name="Mara Quill", conv=None, importance="normal", cc=(), flagged=False,
               read=False):
    return {
        "id": mid, "conversationId": conv or f"thread-{mid}", "subject": subject,
        "bodyPreview": preview,
        "from": {"emailAddress": {"address": frm, "name": name}},
        "sender": {"emailAddress": {"address": frm, "name": name}},
        "toRecipients": [{"emailAddress": {"address": ME, "name": "Rook Talbot"}}],
        "ccRecipients": [{"emailAddress": {"address": a, "name": n}} for n, a in cc],
        "receivedDateTime": _iso(NOW - timedelta(minutes=minutes_ago)),
        "sentDateTime": _iso(NOW - timedelta(minutes=minutes_ago + 1)),
        "importance": importance, "isRead": read, "isDraft": False, "hasAttachments": False,
        "flag": {"flagStatus": "flagged" if flagged else "notFlagged"}, "categories": [],
    }


# The fields intake and ledger_sync read on a message (accounts.py, "A
# message"). parentFolderId is each service's own id and is read against
# get_folder, so it is checked apart.
FIELDS = ("id", "conversationId", "subject", "bodyPreview", "from", "sender", "toRecipients",
          "ccRecipients", "receivedDateTime", "sentDateTime", "importance", "isRead", "isDraft",
          "hasAttachments", "categories", "flag")


@pytest.fixture()
def world():
    a = _graph_msg("m-ask", "Lab schedule", "Can you send the schedule & the room?",
                   minutes_ago=30, importance="high", cc=[("Ivo Brandt", "ivo.brandt2@example.org")])
    b = _graph_msg("m-old", "Old thread", "From last week.", minutes_ago=60 * 24 * 9, read=True,
                   flagged=True)
    c = _graph_msg("m-sent", "RE: Lab schedule", "Here it is.", minutes_ago=10, frm=ME,
                   name="Rook Talbot", conv="thread-m-ask")
    d = _graph_msg("m-arch", "Archived note", "Done.", minutes_ago=60 * 3)
    raw = {"m-ask": from_graph(a, ["Label_7"]), "m-old": from_graph(b),
           "m-sent": from_graph(c, folder="SENT"), "m-arch": from_graph(d, folder="")}
    svc = FakeGmail(raw, labels=[{"id": "Label_7", "name": "Lab", "type": "user"},
                                 {"id": "INBOX", "name": "INBOX", "type": "system"}])
    return {"graph": {"m-ask": a, "m-old": b, "m-sent": c, "m-arch": d}, "svc": svc,
            "backend": gb.GmailBackend(ME, service=svc)}


# ── 1. Graph's shape ──────────────────────────────────────────────────

def test_a_gmail_message_reads_back_as_the_graph_message(world):
    got = {m["id"]: m for m in world["backend"].get_entire_inbox()}
    assert set(got) == {"m-ask", "m-old"}
    for mid, want in world["graph"].items():
        if mid not in got:
            continue
        for f in FIELDS:
            if f == "categories":
                continue
            assert got[mid][f] == want[f], (mid, f)
    assert got["m-ask"]["categories"] == ["Lab"]
    assert got["m-old"]["categories"] == []
    assert got["m-ask"]["parentFolderId"] == "INBOX"
    assert got["m-ask"]["importance"] == "high"
    assert got["m-old"]["flag"] == {"flagStatus": "flagged"}
    assert "body" not in got["m-ask"]


def test_newest_first_and_the_body_on_request(world):
    inbox = world["backend"].get_messages("inbox", full_body=True)
    assert [m["id"] for m in inbox] == ["m-ask", "m-old"]
    assert inbox[0]["body"] == {"contentType": "text",
                                "content": "Can you send the schedule & the room?"}


@pytest.mark.parametrize("headers,want", [
    ({"importance": "High"}, "high"), ({"x-priority": "1 (Highest)"}, "high"),
    ({"importance": "low"}, "low"), ({"x-priority": "5"}, "low"), ({}, "normal")])
def test_importance_comes_from_the_senders_headers(headers, want):
    assert gb._importance(headers) == want


@pytest.mark.parametrize("labels,folder", [
    (["INBOX", "UNREAD"], "INBOX"), (["SENT"], "SENT"), (["INBOX", "SENT"], "INBOX"),
    (["DRAFT"], "DRAFT"), (["TRASH"], "TRASH"), (["SPAM"], "SPAM"), ([], "ARCHIVE"),
    (["IMPORTANT", "Label_3"], "ARCHIVE")])
def test_the_folder_of_a_label_set(labels, folder):
    assert gb.folder_of(labels) == folder


def test_an_html_part_is_the_body_and_inline_images_are_not_attachments():
    def b64(s):
        return base64.urlsafe_b64encode(s.encode()).decode()
    raw = {"id": "m1", "threadId": "t1", "labelIds": ["INBOX"], "snippet": "Hi &amp; bye",
           "internalDate": "1700000000000",
           "payload": {"mimeType": "multipart/related", "headers": [
               {"name": "From", "value": "Mara Quill <mara.quill4@example.org>"},
               {"name": "Sender", "value": "list-owner@example.org"}],
               "parts": [{"mimeType": "text/html", "body": {"data": b64("<p>Hi</p>")}},
                         {"mimeType": "image/png", "filename": "",
                          "headers": [{"name": "Content-ID", "value": "<logo>"}],
                          "body": {"attachmentId": "A1", "size": 10}}]}}
    m = gb.to_message(raw, {}, full_body=True)
    assert m["body"] == {"contentType": "html", "content": "<p>Hi</p>"}
    assert m["bodyPreview"] == "Hi & bye"
    assert m["hasAttachments"] is False
    assert m["sender"]["emailAddress"]["address"] == "list-owner@example.org"
    assert m["subject"] == ""
    assert m["sentDateTime"] == m["receivedDateTime"] == "2023-11-14T22:13:20Z"
    raw["payload"]["parts"].append({"mimeType": "application/pdf", "filename": "plan.pdf",
                                    "body": {"attachmentId": "A2", "size": 900}})
    assert gb.to_message(raw, {})["hasAttachments"] is True


# ── 2. folders, windows, stars, threads, attachments ──────────────────

def test_sent_and_the_window(world):
    svc, b = world["svc"], world["backend"]
    assert [m["id"] for m in b.get_sent(days_back=1)] == ["m-sent"]
    lst = [c for c in svc.calls if c["call"] == "messages.list"][-1]
    assert lst["labelIds"] == ["SENT"] and lst["q"].startswith("after:")
    assert [m["id"] for m in b.get_messages("inbox", days_back=2)] == ["m-ask"]
    assert [m["id"] for m in b.get_messages("inbox", unread_only=True)] == ["m-ask"]


def test_archive_drafts_and_a_label_by_name(world):
    b = world["backend"]
    assert [m["id"] for m in b.get_messages("archive", days_back=30)] == ["m-arch"]
    assert b.get_messages("drafts") == []
    assert [m["id"] for m in b.get_messages("Lab")] == ["m-ask"]
    with pytest.raises(LookupError):
        b.get_messages("No Such Label")


def test_flagged_is_starred_and_what_gmail_lacks(world):
    b = world["backend"]
    assert [m["id"] for m in b.get_flagged()] == ["m-old"]
    assert b.get_todo_lists() == []
    assert b.get_graph_teams_chats(days_back=3) is None


def test_a_thread_oldest_first_and_the_full_message(world):
    b = world["backend"]
    msgs, truncated = b.get_conversation_messages("thread-m-ask")
    assert [m["id"] for m in msgs] == ["m-ask", "m-sent"] and truncated is False
    assert all("body" in m for m in msgs)
    msgs, truncated = b.get_conversation_messages("thread-m-ask", top=1)
    assert [m["id"] for m in msgs] == ["m-sent"] and truncated is True
    assert b.get_conversation_messages("thread-none") == ([], False)
    full = b.get_message_full("m-ask")
    assert full["body"]["content"].startswith("Can you send")


def test_attachments_and_their_bytes():
    raw = {"id": "m1", "threadId": "t1", "labelIds": ["INBOX"], "snippet": "", "internalDate": "0",
           "payload": {"mimeType": "multipart/mixed", "headers": [], "parts": [
               {"mimeType": "text/plain", "body": {"data": ""}},
               {"mimeType": "application/pdf", "filename": "plan.pdf",
                "body": {"attachmentId": "ATT-1", "size": 4}},
               {"mimeType": "text/csv", "filename": "t.csv",
                "body": {"data": base64.urlsafe_b64encode(b"a,b").decode().rstrip("="), "size": 3}}]}}
    svc = FakeGmail({"m1": raw}, attachments={("m1", "ATT-1"): b"%PDF"})
    b = gb.GmailBackend(ME, service=svc)
    rows = b.get_attachments("m1")
    assert rows[0] == {"id": "ATT-1", "name": "plan.pdf", "contentType": "application/pdf",
                       "size": 4, "isInline": False}
    assert base64.b64decode(rows[1]["contentBytes"]) == b"a,b"
    assert b.download_attachment("m1", "ATT-1") == b"%PDF"


def test_a_file_of_an_attached_message_is_marked():
    raw = {"id": "m1", "threadId": "t1", "labelIds": ["INBOX"], "snippet": "", "internalDate": "0",
           "payload": {"mimeType": "multipart/mixed", "headers": [], "parts": [
               {"mimeType": "text/csv", "filename": "own.csv", "body": {"data": "YSxi", "size": 3}},
               {"mimeType": "message/rfc822", "filename": "Fw.eml", "body": {"attachmentId": "ATT-2", "size": 9},
                "parts": [{"mimeType": "text/csv", "filename": "inner.csv", "body": {"data": "YSxi", "size": 3}}]}]}}
    rows = gb.GmailBackend(ME, service=FakeGmail({"m1": raw})).get_attachments("m1")
    assert [(r["name"], r.get("inMessage")) for r in rows] == [
        ("own.csv", None), ("Fw.eml", None), ("inner.csv", True)]


# ── 3. ledger_sync's reads ────────────────────────────────────────────

def test_the_folders_ledger_sync_and_the_admissions_filter_read(world):
    """Each well-known folder is the value parentFolderId holds for a
    message in it; any other name is refused."""
    b = world["backend"]
    assert b.get_folder("inbox") == {"id": "INBOX"}
    assert b.get_folder("sentitems") == {"id": "SENT"}
    assert b.get_folder("drafts") == {"id": "DRAFT"}
    assert b.get_folder("deleteditems") == {"id": "TRASH"}
    assert b.get_folder("archive") == {"id": "ARCHIVE"}
    with pytest.raises(LookupError):
        b.get_folder("junkemail")


def test_message_fields_and_a_gone_message(world):
    b, svc = world["backend"], world["svc"]
    assert b.get_message_fields("m-ask", ["parentFolderId"]) == {"parentFolderId": "INBOX"}
    assert svc.calls[-1]["format"] == "minimal"
    assert b.get_message_fields("m-arch", ["parentFolderId"]) == {"parentFolderId": "ARCHIVE"}
    # Gmail keeps no change time: the field is left out.
    assert b.get_message_fields("m-ask", ["lastModifiedDateTime"]) == {}
    with pytest.raises(requests.exceptions.HTTPError) as e:
        b.get_message_fields("m-gone", ["parentFolderId"])
    assert e.value.response.status_code == 404


def test_conversation_fields(world):
    b, svc = world["backend"], world["svc"]
    rows = b.get_conversation_fields("thread-m-ask", ["id", "parentFolderId", "isDraft",
                                                      "receivedDateTime", "sentDateTime"], top=50)
    want = world["graph"]
    assert rows == [
        {"id": "m-ask", "parentFolderId": "INBOX", "isDraft": False,
         "receivedDateTime": want["m-ask"]["receivedDateTime"],
         "sentDateTime": want["m-ask"]["sentDateTime"]},
        {"id": "m-sent", "parentFolderId": "SENT", "isDraft": False,
         "receivedDateTime": want["m-sent"]["receivedDateTime"],
         "sentDateTime": want["m-sent"]["sentDateTime"]}]
    assert svc.calls[-1]["format"] == "metadata"
    who = b.get_conversation_fields("thread-m-ask", ["from", "subject"], top=50)
    assert who == [{k: want[m][k] for k in ("from", "subject")} for m in ("m-ask", "m-sent")]
    assert b.get_conversation_fields("thread-none", ["id"]) == []


def test_the_message_ledger_sync_cannot_find_reads_as_outlooks_404(world, monkeypatch):
    """ledger_sync's _message_inbox_state over the Gmail backend: in the
    inbox, archived, and gone with the thread asked."""
    import ledger_sync
    monkeypatch.setattr(ledger_sync, "_GRAPH", world["backend"])
    inbox = ledger_sync._get_inbox_folder_id()
    assert inbox == "INBOX"
    assert ledger_sync._message_inbox_state("m-ask", inbox, "thread-m-ask")[0] == ledger_sync.IN_INBOX
    assert ledger_sync._message_inbox_state("m-arch", inbox, "thread-m-arch")[0] == ledger_sync.ARCHIVED
    state, live, _ = ledger_sync._message_inbox_state("m-gone", inbox, "thread-m-ask")
    assert (state, live) == (ledger_sync.IN_INBOX, "m-ask")
    state, live, note = ledger_sync._message_inbox_state("m-gone", inbox, "thread-none")
    assert state == ledger_sync.UNKNOWN and "404" in note
    assert ledger_sync._user_wrote_after("m-ask", "thread-m-ask", "") == world["graph"]["m-sent"]["sentDateTime"]
    assert ledger_sync._thread_last_modified("m-ask", "thread-m-ask") is None


# ── 4. rate refusals ──────────────────────────────────────────────────

def test_a_rate_refusal_is_retried_then_counted(world, monkeypatch):
    waits = []
    monkeypatch.setattr(gb, "_sleep", waits.append)
    b, svc = world["backend"], world["svc"]
    before = gb.throttled_calls()
    svc.fail["messages.get"] = [http_error(429), http_error(403, "userRateLimitExceeded")]
    assert b.get_message_fields("m-ask", ["parentFolderId"]) == {"parentFolderId": "INBOX"}
    assert waits == [2, 8] and gb.throttled_calls() == before
    svc.fail["messages.get"] = [http_error(429)] * 4
    with pytest.raises(Exception):
        b.get_message_fields("m-ask", ["parentFolderId"])
    assert gb.throttled_calls() == before + 1 == b.throttled_calls()


def test_other_errors_are_not_retried(world, monkeypatch):
    monkeypatch.setattr(gb, "_sleep", lambda s: pytest.fail("waited"))
    svc = world["svc"]
    svc.fail["messages.get"] = [http_error(403, "insufficientPermissions")]
    with pytest.raises(Exception):
        world["backend"].get_message_fields("m-ask", ["parentFolderId"])


def test_no_account_or_no_sign_in_says_what_to_run(monkeypatch):
    with pytest.raises(RuntimeError, match="accounts.py set"):
        gb.GmailBackend("").get_flagged()
    import gmail_client
    monkeypatch.setattr(gmail_client, "_get_service", lambda email: None)
    with pytest.raises(RuntimeError, match="gmail_client.py --setup --email rook.talbot"):
        gb.GmailBackend(ME).get_flagged()
    with pytest.raises(RuntimeError, match="no Gmail sign-in"):     # the ledger sync's first read
        gb.GmailBackend(ME).get_folder("inbox")


# ── 5. the Google calendar view ───────────────────────────────────────

class _Events:
    def __init__(self, pages):
        self.pages, self.calls = list(pages), []

    def events(self):
        return self

    def list(self, **kw):
        self.calls.append(kw)
        page = self.pages.pop(0)

        class R:
            def execute(self_inner):
                return page
        return R()


def test_google_events_read_back_as_calendar_view_events():
    items = [
        {"id": "e1", "summary": "Group meeting", "status": "confirmed",
         "start": {"dateTime": "2026-03-02T10:00:00-07:00"},
         "end": {"dateTime": "2026-03-02T11:00:00-07:00"},
         "organizer": {"email": ME, "self": True}, "recurringEventId": "series-1",
         "attendees": [{"email": ME, "self": True, "responseStatus": "accepted"},
                       {"email": "ivo.brandt2@example.org", "displayName": "Ivo Brandt",
                        "responseStatus": "tentative", "optional": True}]},
        {"id": "e2", "summary": "Holiday", "transparency": "transparent",
         "start": {"date": "2026-03-03"}, "end": {"date": "2026-03-04"},
         "organizer": {"email": "calendar@example.org"}},
        {"id": "e3", "status": "cancelled", "start": {"dateTime": "2026-03-02T09:00:00Z"},
         "end": {"dateTime": "2026-03-02T09:30:00Z"}},
    ]
    svc = _Events([{"items": items[:1], "nextPageToken": "p2"}, {"items": items[1:]}])
    cal = gcb.GoogleCalendarBackend(ME, service=svc)
    got = cal.get_calendar_view(start=datetime(2026, 3, 1, tzinfo=timezone.utc), days_ahead=7)
    assert [e["id"] for e in got] == ["e1", "e2"]
    e1, e2 = got
    assert e1["start"] == {"dateTime": "2026-03-02T17:00:00.0000000", "timeZone": "UTC"}
    assert e1["isAllDay"] is False and e1["showAs"] == "busy" and e1["isOrganizer"] is True
    assert e1["responseStatus"] == {"response": "organizer"}
    assert e1["type"] == "occurrence" and e1["seriesMasterId"] == "series-1"
    assert e1["attendees"][1] == {"emailAddress": {"address": "ivo.brandt2@example.org",
                                                   "name": "Ivo Brandt"},
                                  "type": "optional", "status": {"response": "tentativelyAccepted"}}
    assert e2["isAllDay"] is True and e2["showAs"] == "free"
    assert e2["start"]["dateTime"] == "2026-03-03T00:00:00.0000000"
    assert e2["responseStatus"] == {"response": "none"} and e2["seriesMasterId"] is None
    assert svc.calls[0]["singleEvents"] is True and svc.calls[1]["pageToken"] == "p2"
    assert cal.get_working_hours() == {}
