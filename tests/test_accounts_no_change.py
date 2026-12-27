"""Intake and ledger_sync read the same mail the same way through the
accounts seam (preprocessor/accounts.py) as they did before it.

The runs here go over a fixed set of made-up Graph answers, served at the
one place every Graph request leaves the process (`requests` under
graph_client._http, with the Graph gate off and the token stubbed). For each
run the test records the requests (method, path, parameters), the run's
output and the ledger rows after it, with clock values masked, and compares
them with `tests/fixtures/accounts_no_change.json`.

That file was recorded from the code before the seam existed: a pull request
that routes a call site through `accounts` and leaves the file as it is has
changed none of these. Set ACCOUNTS_GOLDEN_WRITE=1 to record it again, which
is right only for a change that means to alter what intake reads.

The same mail as made-up Gmail API answers (tests/gmail_stub.py), read
through the Gmail backend, gives the rows the Graph replay gives, field by
field, and the same run output, with no mail request to Graph.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

EA_DIR = Path(tempfile.mkdtemp(prefix="ea-test-accounts-"))
os.environ["EA_DIR"] = str(EA_DIR)
for sub in ("config", "state", "logs"):
    (EA_DIR / sub).mkdir(parents=True, exist_ok=True)
OWNER = "wren.fairbanks84@example.edu"
(EA_DIR / "config" / "user-profile.json").write_text(json.dumps({
    "name": "Wren Fairbanks", "email": OWNER, "role": "Professor",
    "institution": {"domains": ["example.edu"]},
}))
(EA_DIR / "config" / "list-digests.json").write_text(json.dumps({"lists": []}))

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "preprocessor"))

import requests  # noqa: E402

import graph_client as gc  # noqa: E402
import ledger as ledger_mod  # noqa: E402
import ledger_sync  # noqa: E402
import retry_policy  # noqa: E402
from preprocessor import preprocess as pp  # noqa: E402

GOLDEN = REPO / "tests" / "fixtures" / "accounts_no_change.json"
NOW = datetime.now(timezone.utc)
INBOX_ID = "FOLDER-INBOX"
ARCHIVE_ID = "FOLDER-ARCHIVE"


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _msg(mid, subject, preview, *, frm="sol.dunmore11@example.edu",
         name="Sol Dunmore", conv=None, minutes_ago=60 * 20, folder=INBOX_ID,
         importance="normal"):
    return {
        "id": mid,
        "conversationId": conv or f"conv-{mid}",
        "subject": subject,
        "bodyPreview": preview,
        "from": {"emailAddress": {"address": frm, "name": name}},
        "sender": {"emailAddress": {"address": frm, "name": name}},
        "toRecipients": [{"emailAddress": {"address": OWNER, "name": "Wren Fairbanks"}}],
        "ccRecipients": [],
        "receivedDateTime": _iso(NOW - timedelta(minutes=minutes_ago)),
        "sentDateTime": _iso(NOW - timedelta(minutes=minutes_ago + 1)),
        "importance": importance,
        "isRead": False,
        "isDraft": False,
        "hasAttachments": False,
        "parentFolderId": folder,
        "flag": {"flagStatus": "notFlagged"},
        "categories": [],
    }


INBOX = [
    _msg("MSG-ASK-1", "Syllabus question for the spring course",
         "Could you confirm the reading list by Friday? Thanks."),
    _msg("MSG-URGENT-1", "Urgent: the room booking form",
         "Action required. Please send the signed form back today.",
         frm="ari.abernathy7@example.edu", name="Ari Abernathy", minutes_ago=30,
         importance="high"),
    _msg("MSG-REPLIED-1", "Seminar slides", "Can you send the slides from Tuesday?",
         frm="lior.okonkwo3@example.edu", name="Lior Okonkwo", minutes_ago=60 * 30),
    _msg("MSG-TRACKED-1", "Committee notes", "Please review the attached notes.",
         frm="casey.whitlock5@example.edu", name="Casey Whitlock", minutes_ago=60 * 26),
    _msg("MSG-MEET-1", "Meeting next week?",
         "Could we meet next week to talk about the proposal? Would Tuesday or "
         "Wednesday afternoon work for a 30 minute call?",
         frm="indra.galloway9@example.edu", name="Indra Galloway", minutes_ago=60 * 5),
]
SENT = [
    dict(_msg("MSG-SENT-1", "RE: Seminar slides", "Here they are.", frm=OWNER,
              name="Wren Fairbanks", conv="conv-MSG-REPLIED-1", minutes_ago=60 * 2),
         toRecipients=[{"emailAddress": {"address": "lior.okonkwo3@example.edu",
                                         "name": "Lior Okonkwo"}}]),
]
# Where each message the ledger names lives now. An id absent here 404s,
# as Outlook does to an id after a move.
MESSAGE_FOLDERS = {"MSG-TRACKED-1": INBOX_ID}
CONVERSATIONS = {
    "conv-MSG-GONE-1": [{"id": "MSG-GONE-1-NEW", "parentFolderId": ARCHIVE_ID,
                         "isDraft": False,
                         "receivedDateTime": _iso(NOW - timedelta(days=3))}],
}


class _Resp:
    def __init__(self, status: int, body):
        self.status_code = status
        self._body = body
        self.headers = {}
        self.content = json.dumps(body).encode() if body is not None else b""
        self.text = self.content.decode()
        self.ok = status < 400
        self.url = ""

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(f"{self.status_code}", response=self)


class FakeGraph:
    """The Graph answers, routed by path; every request is recorded."""

    def __init__(self):
        self.calls: list = []

    def handler(self, method):
        def call(url, params=None, json=None, **_kw):
            path = url.split("/v1.0", 1)[-1] if "/v1.0" in url else url
            self.calls.append({"method": method, "path": path,
                               "params": dict(params) if params else None,
                               "json": json})
            return self.answer(method, path, params or {})
        return call

    def answer(self, method, path, params):
        if method != "GET":
            return _Resp(200, {})
        if path == "/me/mailFolders/inbox":
            return _Resp(200, {"id": INBOX_ID})
        if path == "/me/mailFolders/inbox/messages":
            return _Resp(200, {"value": [dict(m) for m in INBOX]})
        if path == "/me/mailFolders/sentitems/messages":
            return _Resp(200, {"value": [dict(m) for m in SENT]})
        if path == "/me/messages":
            m = re.search(r"conversationId eq '([^']*)'", params.get("$filter", ""))
            return _Resp(200, {"value": list(CONVERSATIONS.get(m.group(1), [])) if m else []})
        if path.startswith("/me/messages/"):
            mid = path.split("/me/messages/", 1)[1]
            if mid in MESSAGE_FOLDERS:
                return _Resp(200, {"id": mid, "parentFolderId": MESSAGE_FOLDERS[mid]})
            return _Resp(404, {"error": {"code": "ErrorItemNotFound"}})
        if path == "/me/mailboxSettings":
            return _Resp(200, {"workingHours": {"daysOfWeek": ["monday"],
                                                "startTime": "09:00:00.0000000",
                                                "endTime": "17:00:00.0000000",
                                                "timeZone": {"name": "UTC"}}})
        return _Resp(200, {"value": []})


_TS = re.compile(r"\d{4}-\d\d-\d\d(?:[T ]\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:?\d\d)?)?")


def _mask(value):
    """Clock values out: every date and time becomes <ts>."""
    if isinstance(value, dict):
        return {k: _mask(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_mask(v) for v in value]
    if isinstance(value, str):
        return _TS.sub("<ts>", value)
    return value


def _rows() -> list:
    con = sqlite3.connect(ledger_mod.DB_PATH)
    con.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in con.execute("SELECT * FROM ledger ORDER BY id")]
    finally:
        con.close()
    return _mask(rows)


@pytest.fixture()
def world(tmp_path, monkeypatch):
    """A fresh ledger with two rows ledger_sync reconciles, the fake Graph
    under graph_client, and every clock-free side path of the runs stubbed
    to the same answer before and after."""
    monkeypatch.setattr(ledger_mod, "DB_PATH", tmp_path / "ledger.db")
    monkeypatch.setattr(ledger_sync, "AUTONOMY_FILE", tmp_path / "autonomy-tiers.json")
    monkeypatch.setattr(ledger_sync, "EA_DIR", tmp_path)
    monkeypatch.setattr(ledger_sync, "_load_env", lambda: None)
    monkeypatch.setattr(retry_policy, "TICK_BACKOFF_FILE", tmp_path / "tick-backoff.json")
    # The sync as it read before the inbox listing: its per-row way, which
    # the shadow and listing ways compare against
    # (tests/test_ledger_sync_reads.py).
    monkeypatch.setattr(ledger_sync, "reads_mode", lambda: ledger_sync.READS_PER_ROW)
    # The priority check with every trigger on, as it ran before the
    # install chose (priority_alerts.mode; the default is people and flags).
    monkeypatch.setattr(pp._priority_alerts, "mode", lambda *a, **k: "all")
    fake = FakeGraph()
    for verb in ("GET", "POST", "PATCH", "DELETE", "PUT"):
        monkeypatch.setattr(requests, verb.lower(), fake.handler(verb))
    monkeypatch.setattr(gc, "authenticate", lambda: "made-up-token")
    monkeypatch.setattr(gc, "_chat_token", lambda: None)
    monkeypatch.setattr(gc._gate, "on", lambda: False)
    monkeypatch.setattr(pp, "get_teams_dms", lambda **k: [])
    _seed_ledger()
    fake.calls.clear()
    return fake


def _seed_ledger() -> None:
    """The two rows ledger_sync reconciles."""
    ledger_mod.add_entry(entry_id="response-tracked1", entry_type="response_needed",
                         description="Committee notes", from_email="casey.whitlock5@example.edu",
                         source_message_id="MSG-TRACKED-1", conversation_id="conv-MSG-TRACKED-1")
    ledger_mod.add_entry(entry_id="response-gone1", entry_type="response_needed",
                         description="An archived question", from_email="harper.jamison2@example.edu",
                         source_message_id="MSG-GONE-1", conversation_id="conv-MSG-GONE-1")


def _run(fake, fn):
    fake.calls.clear()
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        result = fn()
    if isinstance(result, dict):
        result = {k: v for k, v in result.items() if k != "generated_at"}
    return {"calls": _mask(fake.calls), "result": _mask(json.loads(json.dumps(result, default=str))),
            "stdout": _mask(out.getvalue()), "rows": _rows()}


def _record(fake) -> dict:
    return {
        "ledger_sync.cmd_check": _run(fake, lambda: ledger_sync.cmd_check(argparse.Namespace())),
        "preprocess.run_priority_check": _run(fake, pp.run_priority_check),
        "preprocess.run_intake_check": _run(fake, pp.run_intake_check),
        "preprocess.run_scheduling_check": _run(fake, pp.run_scheduling_check),
    }


def test_intake_and_ledger_sync_read_and_write_as_before(world):
    got = _record(world)
    if os.environ.get("ACCOUNTS_GOLDEN_WRITE"):
        GOLDEN.write_text(json.dumps(got, indent=1, sort_keys=True) + "\n")
        pytest.skip("recorded the golden file")
    want = json.loads(GOLDEN.read_text())
    for step in want:
        assert got[step]["calls"] == want[step]["calls"], step
        assert got[step]["rows"] == want[step]["rows"], step
        assert got[step]["result"] == want[step]["result"], step
        assert got[step]["stdout"] == want[step]["stdout"], step
    assert sorted(got) == sorted(want)


def test_the_recorded_runs_exercise_reads_and_writes(world):
    """The golden file is not a run that did nothing: ledger_sync asked
    Graph about both rows, and intake read the inbox and sent mail and
    wrote rows."""
    want = json.loads(GOLDEN.read_text())
    paths = {c["path"] for c in want["ledger_sync.cmd_check"]["calls"]}
    assert {"/me/mailFolders/inbox", "/me/messages/MSG-TRACKED-1",
            "/me/messages/MSG-GONE-1", "/me/messages"} <= paths
    intake = {c["path"] for c in want["preprocess.run_intake_check"]["calls"]}
    assert {"/me/mailFolders/inbox/messages", "/me/mailFolders/sentitems/messages"} <= intake
    ids = {r["id"] for r in want["preprocess.run_priority_check"]["rows"]}
    assert len(ids) > 2


def test_ledger_sync_reads_through_named_functions_that_make_the_calls_it_made(world, monkeypatch):
    """ledger_sync names its reads (get_folder, get_message_fields,
    get_conversation_fields) instead of Graph paths, and graph_client's
    implementations make the requests the sync made itself before the
    seam: the recorded ones above, and the sent-folder pair the recorded
    rows do not reach (a non-detector row's reply check)."""
    src = (REPO / "preprocessor" / "ledger_sync.py").read_text()
    assert "graph_get" not in src and "/me/" not in src
    calls = [(c["path"], c["params"]) for c in
             json.loads(GOLDEN.read_text())["ledger_sync.cmd_check"]["calls"]]
    assert calls == [
        ("/me/mailFolders/inbox", {"$select": "id"}),
        ("/me/messages/MSG-TRACKED-1", {"$select": "parentFolderId"}),
        ("/me/messages/MSG-GONE-1", {"$select": "parentFolderId"}),
        ("/me/messages", {"$filter": "conversationId eq 'conv-MSG-GONE-1'",
                          "$select": "id,parentFolderId,isDraft,receivedDateTime", "$top": 25}),
        ("/me/messages/MSG-GONE-1-NEW", {"$select": "lastModifiedDateTime"}),
        ("/me/messages", {"$filter": "conversationId eq 'conv-MSG-GONE-1'",
                          "$select": "lastModifiedDateTime", "$top": 25}),
    ]
    import accounts
    answer = world.answer
    monkeypatch.setattr(world, "answer", lambda method, path, params: (
        _Resp(200, {"id": "FOLDER-SENT"}) if path == "/me/mailFolders/sentitems"
        else answer(method, path, params)))
    monkey = ledger_sync._SENT_FOLDER[:]
    ledger_sync._SENT_FOLDER.clear()
    try:
        world.calls.clear()
        ledger_sync._GRAPH = accounts.mail()
        ledger_sync._user_wrote_after("MSG-X", "conv-MSG-X", "2026-01-01T00:00:00Z")
    finally:
        ledger_sync._SENT_FOLDER[:] = monkey
        ledger_sync._GRAPH = None
    assert [(c["method"], c["path"], c["params"]) for c in world.calls] == [
        ("GET", "/me/mailFolders/sentitems", {"$select": "id"}),
        ("GET", "/me/messages", {"$filter": "conversationId eq 'conv-MSG-X'",
                                 "$select": "id,parentFolderId,isDraft,receivedDateTime,sentDateTime",
                                 "$top": 50}),
    ]



# ── the same mail through the Gmail backend ───────────────────────────

# The ledger columns that hold the clock of the run, not of the mail.
RUN_CLOCK = ("created_at", "updated_at", "date_identified", "closed_at")


def _config_file() -> Path:
    """The ea-config.json the seam reads in this process (ea_config's own
    path, fixed at its first import)."""
    import ea_config
    return Path(ea_config.CONFIG_FILE)


def _gmail_service():
    """The made-up mail above as Gmail API answers (tests/gmail_stub.py):
    the inbox under INBOX, the sent copy under SENT, and the moved-away
    message of the gone row archived in its thread. Message and thread ids
    are the Graph fixture's, so rows can be compared field by field."""
    sys.path.insert(0, str(REPO / "tests"))
    from gmail_stub import FakeGmail, from_graph
    raw = {m["id"]: from_graph(m) for m in INBOX}
    raw.update({m["id"]: from_graph(m, folder="SENT") for m in SENT})
    gone = _msg("MSG-GONE-1-NEW", "An archived question", "Is this settled?",
                frm="harper.jamison2@example.edu", name="Harper Jamison",
                conv="conv-MSG-GONE-1", minutes_ago=60 * 24 * 3)
    raw[gone["id"]] = from_graph(gone, folder="")
    return FakeGmail(raw, labels=[])


def _unclocked(rows: list) -> list:
    """Rows less the run's clock: its columns, and the time a close was
    recorded in the metadata."""
    out = []
    for r in rows:
        r = {k: v for k, v in r.items() if k not in RUN_CLOCK}
        meta = json.loads(r.get("metadata") or "{}")
        if isinstance(meta.get("closed_by"), dict):
            meta["closed_by"].pop("at", None)
        r["metadata"] = meta
        out.append(r)
    return out


def _raw_rows() -> list:
    con = sqlite3.connect(ledger_mod.DB_PATH)
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute("SELECT * FROM ledger ORDER BY id")]
    finally:
        con.close()


def _replay(fake, steps) -> dict:
    out = {}
    for name, fn in steps.items():
        out[name] = _run(fake, fn)
        out[name]["raw_rows"] = _raw_rows()
    return out


STEPS = {
    "ledger_sync.cmd_check": lambda: ledger_sync.cmd_check(argparse.Namespace()),
    "preprocess.run_priority_check": lambda: pp.run_priority_check(),
    "preprocess.run_intake_check": lambda: pp.run_intake_check(),
    "preprocess.run_scheduling_check": lambda: pp.run_scheduling_check(),
}


def test_the_same_mail_through_gmail_gives_the_same_ledger_rows(world, tmp_path, monkeypatch):
    """Intake and ledger_sync over made-up Gmail API answers for the same
    mail write the rows the Graph replay writes: the same people,
    subjects, message and thread ids, states and mail times, field by field
    (only the run's own clock columns differ), and the same run output.
    No mail request goes to Graph; the calendar stays on Graph, as
    configured."""
    import accounts
    import gmail_backend
    graph = _replay(world, STEPS)

    monkeypatch.setattr(ledger_mod, "DB_PATH", tmp_path / "ledger-gmail.db")
    _seed_ledger()
    svc = _gmail_service()
    backend = gmail_backend.GmailBackend(OWNER, service=svc)
    _config_file().write_text(json.dumps(
        {"mail": {"backend": "gmail", "account": OWNER}, "calendar": {"backend": "graph"}}))
    monkeypatch.setitem(accounts._CLIENTS["mail"], "gmail", lambda: backend)
    monkeypatch.setattr(pp, "graph", backend)
    monkeypatch.setattr(ledger_sync, "_GRAPH", None)
    try:
        assert accounts.mail() is backend
        gmail = _replay(world, STEPS)
    finally:
        _config_file().unlink()

    for step in STEPS:
        mail_paths = [c["path"] for c in gmail[step]["calls"]
                      if c["path"].startswith(("/me/messages", "/me/mailFolders"))]
        assert mail_paths == [], (step, mail_paths)
        assert _unclocked(gmail[step]["raw_rows"]) == _unclocked(graph[step]["raw_rows"]), step
        assert gmail[step]["result"] == graph[step]["result"], step
        assert gmail[step]["stdout"] == graph[step]["stdout"], step
    want = json.loads(GOLDEN.read_text())
    assert gmail["preprocess.run_scheduling_check"]["rows"] == \
        want["preprocess.run_scheduling_check"]["rows"]
    # The runs did read Gmail: the inbox, the sent mail, the tracked
    # message and the gone message's thread.
    calls = {(c["call"], tuple(c.get("labelIds") or ()), c.get("id")) for c in svc.calls}
    assert ("messages.list", ("INBOX",), None) in calls
    assert ("messages.list", ("SENT",), None) in calls
    assert ("messages.get", (), "MSG-TRACKED-1") in calls
    assert ("threads.get", (), "conv-MSG-GONE-1") in calls
    rows = {r["id"]: r for r in gmail["ledger_sync.cmd_check"]["raw_rows"]}
    assert rows["response-tracked1"]["status"] == "open"
    assert json.loads(rows["response-gone1"]["metadata"])["closed_by"]["signal"] == "user_archived"


def test_the_gmail_backend_meets_the_message_shape_of_the_graph_fixture():
    """Every message of the made-up mail, read through the Gmail backend,
    equals the Graph fixture on each field intake reads; parentFolderId is
    each service's own folder id, which ledger_sync compares with
    get_folder's."""
    import gmail_backend
    b = gmail_backend.GmailBackend(OWNER, service=_gmail_service())
    got = {m["id"]: m for m in b.get_entire_inbox() + b.get_sent(days_back=30)}
    for want in INBOX + SENT:
        m = got[want["id"]]
        for field in ("id", "conversationId", "subject", "bodyPreview", "from", "sender",
                      "toRecipients", "ccRecipients", "receivedDateTime", "sentDateTime",
                      "importance", "isRead", "isDraft", "hasAttachments", "categories", "flag"):
            assert m[field] == want[field], (want["id"], field)
    assert got["MSG-ASK-1"]["parentFolderId"] == b.get_folder("inbox")["id"]
    assert got["MSG-SENT-1"]["parentFolderId"] == b.get_folder("sentitems")["id"]


def test_the_briefings_closure_pass_can_read_a_thread(world, monkeypatch):
    """A reply on a row a new message reopened is judged by who has written
    in the thread since (closure_scrubber.thread_reader)."""
    import closure_scrubber
    import scheduling_engine
    got = {}
    monkeypatch.setattr(closure_scrubber, "scrub_closures", lambda **kw: got.update(kw) or {
        "closed": 0, "checked": 0, "closures": []})
    monkeypatch.setattr(pp, "graph", gc)
    monkeypatch.setattr(scheduling_engine, "graph", gc)
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        pp.run_full_daily(force_full=True)
    msgs = got["outlook_thread_fetch"]("conv-MSG-GONE-1")
    assert [m["id"] for m in msgs] == ["MSG-GONE-1-NEW"]


def test_full_daily_and_weekly_run_on_gmail_and_a_google_calendar_with_no_microsoft_call(
        world, monkeypatch):
    """A person with no Microsoft account: the daily and weekly runs read
    Gmail and the Google calendar, and nothing asks Graph."""
    import accounts
    import gmail_backend
    import google_calendar_backend
    import scheduling_engine

    class _NoEvents:
        def events(self):
            return self

        def list(self, **kw):
            class _R:
                def execute(self):
                    return {"items": []}
            return _R()

    backend = gmail_backend.GmailBackend(OWNER, service=_gmail_service())
    cal = google_calendar_backend.GoogleCalendarBackend(OWNER, service=_NoEvents())
    monkeypatch.setitem(accounts._CLIENTS["mail"], "gmail", lambda: backend)
    monkeypatch.setitem(accounts._CLIENTS["calendar"], "google", lambda: cal)
    _config_file().write_text(json.dumps(
        {"mail": {"backend": "gmail", "account": OWNER},
         "calendar": {"backend": "google", "account": OWNER}}))
    monkeypatch.setattr(pp, "graph", backend)
    monkeypatch.setattr(pp, "calendar_client", cal)
    monkeypatch.setattr(scheduling_engine, "graph", cal)
    monkeypatch.setattr(ledger_sync, "_GRAPH", None)
    world.calls.clear()
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            daily = pp.run_full_daily(force_full=True)
            weekly = pp.run_full_weekly()
    finally:
        _config_file().unlink()
    assert world.calls == []
    assert daily["mode"] and weekly
    assert "Ledger sync: reconciled with inbox" in out.getvalue()
    asks = json.dumps(daily["new_needs_response"])
    assert "Syllabus question for the spring course" in asks, asks[:400]
