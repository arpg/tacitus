"""The mail readers outside intake read Outlook the same way through the
accounts seam (preprocessor/accounts.py) as they did before they could
read Gmail, and read Gmail through the same named functions.

This extends the recorded replay of intake and ledger_sync
(tests/test_accounts_no_change.py) to the other readers: the mail tagger
(and the plugin mail fetch its tick makes), the list digests, the
admissions filter, the writing-style refresh, the sent index and the
scheduler's reschedule brief. Each runs over made-up Graph answers served
at the one place every Graph request leaves the process (`requests` under
graph_client._http, with the Graph gate off and the token stubbed). For
each run the test records the requests (method, path, parameters, body)
and what the run returned, with clock values masked, and compares them
with `tests/fixtures/accounts_readers_no_change.json`.

That file was recorded from the code before the readers took their reads
from named functions: a change that leaves it as it is has changed none of
the Outlook requests. Set ACCOUNTS_GOLDEN_WRITE=1 to record it again,
which is right only for a change that means to alter what a reader asks
Outlook.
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

EA_DIR = Path(tempfile.mkdtemp(prefix="ea-test-readers-"))
os.environ["EA_DIR"] = str(EA_DIR)
for sub in ("config", "state", "logs"):
    (EA_DIR / sub).mkdir(parents=True, exist_ok=True)
OWNER = "wren.fairbanks84@example.edu"
(EA_DIR / "config" / "user-profile.json").write_text(json.dumps({
    "name": "Wren Fairbanks", "email": OWNER, "role": "Professor",
    "institution": {"domains": ["example.edu"]},
}))
LIST_SENDER = "digest-request@lists.example.org"
LIST_ADDRESS = "field-robots@lists.example.org"
(EA_DIR / "config" / "list-digests.json").write_text(json.dumps({"lists": [{
    "name": "field-robots", "senders": [LIST_SENDER], "list_address": LIST_ADDRESS,
    "mode": "filter"}]}))

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "tests"))

import requests  # noqa: E402

import academic_vocabulary  # noqa: E402
academic_vocabulary.use()
import graph_client as gc  # noqa: E402

GOLDEN = REPO / "tests" / "fixtures" / "accounts_readers_no_change.json"
NOW = datetime(2026, 11, 2, 16, 0, tzinfo=timezone.utc)
ADM_FOLDER = "AAMkAGFkbWlzc2lvbnMtaW5xdWlyaWVzLWZvbGRlci1pZA=="
APPLICANT = "drew.stavros88@example.org"
SECOND_APPLICANT = "tam.nakashima50@example.org"
COLLEAGUE = "sol.dunmore11@example.edu"
APPLICANT_TEXT = ("Dear Professor Fairbanks,\nI am a final-year student and I am applying to "
                  "PhD programs for Fall 2027. I read your field robotics papers and I am "
                  "seeking a PhD position in your group. I have attached my CV and transcript "
                  "for your consideration as a prospective PhD student.\nBest regards,\nDrew")
DIGEST_TEXT = ("Field robots digest, Vol 4, Issue 12\n\nToday's Topics:\n\n"
               "   1. Workshop on marine autonomy (Ari Abernathy)\n\n"
               "----------------------------------------------------------------------\n\n"
               "Message: 1\nDate: Mon, 2 Nov 2026 09:00:00 -0700\n"
               "From: Ari Abernathy <ari.abernathy7@example.org>\n"
               "Subject: [field-robots] Workshop on marine autonomy\n\n"
               "The workshop on marine autonomy takes papers until December 1.\n"
               "https://example.org/marine-workshop\n\n"
               "------------------------------\n\nEnd of field-robots Digest\n")
SENT_TEXT = ("Thanks for the notes. I read them and I agree with the plan for the review; "
             "let us talk it through at the next meeting.\n\nWren")


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _who(addr: str, name: str = "") -> dict:
    return {"emailAddress": {"address": addr, "name": name or addr}}


def _msg(mid, subject, preview, *, frm=COLLEAGUE, name="Sol Dunmore", conv=None,
         minutes_ago=60, folder="inbox", to=(OWNER,), cats=(), body=None):
    m = {
        "id": mid, "conversationId": conv or f"conv-{mid}", "subject": subject,
        "bodyPreview": preview[:255], "from": _who(frm, name), "sender": _who(frm, name),
        "toRecipients": [_who(a) for a in to], "ccRecipients": [],
        "receivedDateTime": _iso(NOW - timedelta(minutes=minutes_ago)),
        "sentDateTime": _iso(NOW - timedelta(minutes=minutes_ago + 1)),
        "importance": "normal", "isRead": False, "isDraft": False, "hasAttachments": False,
        "flag": {"flagStatus": "notFlagged"}, "categories": list(cats),
        "body": {"contentType": "text", "content": body if body is not None else preview},
        "_folder": folder,
    }
    return m


def mailbox() -> list:
    """The made-up mail every reader reads: two colleague messages (one of
    them waiting on a reply the owner then sent), a list digest, an
    applicant's inquiry in the inbox and two older ones in the archive, and
    the owner's sent reply."""
    return [
        _msg("MSG-NEW-1", "Committee schedule", "Could you send your availability for the "
             "committee by Thursday?", minutes_ago=30),
        _msg("MSG-WAIT-1", "Review plan", "Here are my notes on the review plan.",
             conv="conv-REVIEW", minutes_ago=60 * 5, cats=("auto-tagged", "needs-reply")),
        _msg("MSG-LIST-1", "field-robots Digest, Vol 4, Issue 12", DIGEST_TEXT[:200],
             frm=LIST_SENDER, name="field-robots list", to=(LIST_ADDRESS,), minutes_ago=90,
             body=DIGEST_TEXT),
        _msg("MSG-APP-1", "Prospective PhD Student (Fall 2027)", APPLICANT_TEXT[:200],
             frm=APPLICANT, name="Drew Stavros", minutes_ago=120, body=APPLICANT_TEXT),
        _msg("MSG-APP-2", "PhD inquiry", APPLICANT_TEXT[:200], frm=APPLICANT,
             name="Drew Stavros", conv="conv-APP-OLD", minutes_ago=60 * 24 * 20,
             folder="archive", body=APPLICANT_TEXT),
        _msg("MSG-APP-3", "Prospective PhD student", APPLICANT_TEXT[:200],
             frm=SECOND_APPLICANT, name="Tam Nakashima", minutes_ago=60 * 24 * 9,
             folder="archive", body=APPLICANT_TEXT),
        _msg("MSG-SENT-1", "RE: Review plan", SENT_TEXT[:200], frm=OWNER, name="Wren Fairbanks",
             conv="conv-REVIEW", minutes_ago=60 * 2, folder="sentitems", to=(COLLEAGUE,),
             body=SENT_TEXT),
    ]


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


def _public(m: dict) -> dict:
    return {k: v for k, v in m.items() if not k.startswith("_")}


class FakeGraph:
    """The Graph answers for the mailbox above, routed by path; every
    request is recorded. A move changes the message's folder and id."""

    FOLDER_IDS = {"inbox": "FOLDER-INBOX", "sentitems": "FOLDER-SENT", "drafts": "FOLDER-DRAFTS",
                  "deleteditems": "FOLDER-DELETED", "archive": "FOLDER-ARCHIVE"}

    def __init__(self):
        self.calls: list = []
        self.msgs = {m["id"]: m for m in mailbox()}
        self.adm_folder = ""

    def handler(self, method):
        def call(url, params=None, json=None, **_kw):
            path = url.split("/v1.0", 1)[-1] if "/v1.0" in url else url
            self.calls.append({"method": method, "path": path,
                               "params": dict(params) if params else None, "json": json})
            return self.answer(method, path, params or {}, json or {})
        return call

    def _in(self, folder):
        return [_public(m) for m in self.msgs.values() if m["_folder"] == folder]

    def answer(self, method, path, params, body):
        conv = re.search(r"conversationId eq '([^']*)'", params.get("$filter", ""))
        frm = re.search(r"from/emailAddress/address eq '([^']*)'", params.get("$filter", ""))
        if method == "PATCH" and path.startswith("/me/messages/"):
            mid = path.split("/")[3]
            self.msgs[mid]["categories"] = list(body.get("categories") or [])
            return _Resp(200, {"id": mid, "categories": self.msgs[mid]["categories"]})
        if method == "POST" and path == "/me/mailFolders":
            self.adm_folder = ADM_FOLDER
            return _Resp(201, {"id": ADM_FOLDER, "displayName": body.get("displayName")})
        if method == "POST" and path.endswith("/move"):
            mid = path.split("/")[3]
            m = self.msgs.pop(mid)
            dest = body.get("destinationId")
            m["_folder"] = "admissions" if dest == ADM_FOLDER else dest
            m["id"] = f"{mid}-MOVED"
            self.msgs[m["id"]] = m
            return _Resp(201, {"id": m["id"], "conversationId": m["conversationId"]})
        if method != "GET":
            return _Resp(200, {})
        if path == "/me/mailFolders":
            return _Resp(200, {"value": [{"id": self.adm_folder}] if self.adm_folder else []})
        if path.startswith("/me/mailFolders/") and path.count("/") == 3:
            name = path.rsplit("/", 1)[1]
            return _Resp(200, {"id": self.FOLDER_IDS.get(name, name)})
        folder = re.match(r"^/me/mail[fF]olders/([^/]+)/messages$", path)
        if folder:
            name = folder.group(1)
            rows = self._in("admissions" if name == ADM_FOLDER else name)
            if conv:
                rows = [r for r in rows if r["conversationId"] == conv.group(1)]
            return _Resp(200, {"value": rows})
        if path == "/me/messages":
            rows = [dict(_public(m), parentFolderId=self.FOLDER_IDS.get(m["_folder"], ADM_FOLDER))
                    for m in self.msgs.values()]
            if conv:
                rows = [r for r in rows if r["conversationId"] == conv.group(1)]
            if frm:
                rows = [r for r in rows if r["from"]["emailAddress"]["address"] == frm.group(1)]
            return _Resp(200, {"value": rows})
        if path.startswith("/me/messages/"):
            mid = path.split("/")[3]
            if mid not in self.msgs:
                return _Resp(404, {"error": {"code": "ErrorItemNotFound"}})
            full = _public(self.msgs[mid])
            if params.get("$select") and "internetMessageHeaders" in params["$select"]:
                full["internetMessageId"] = f"<{mid}@example.org>"
                full["internetMessageHeaders"] = [{"name": "Received", "value": "from a host"}]
            return _Resp(200, full)
        return _Resp(200, {"value": []})


_TS = re.compile(r"\d{4}-\d\d-\d\d(?:[T ]\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:?\d\d)?)?")


def _mask(value):
    if isinstance(value, dict):
        return {k: _mask(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_mask(v) for v in value]
    if isinstance(value, str):
        return _TS.sub("<ts>", value)
    return value


@pytest.fixture()
def graph(tmp_path, monkeypatch):
    fake = FakeGraph()
    for verb in ("GET", "POST", "PATCH", "DELETE", "PUT"):
        monkeypatch.setattr(requests, verb.lower(), fake.handler(verb))
    monkeypatch.setattr(gc, "authenticate", lambda: "made-up-token")
    monkeypatch.setattr(gc._gate, "on", lambda: False)
    return fake


def _asker(prompt):
    """The tagger's model: every message of a batch is a reply the owner owes."""
    return ({str(i): {"project": "service", "state": ["needs-reply"], "topic": None}
             for i in range(25)}, {"cost_usd": 0.0})


# ── the runs ──────────────────────────────────────────────────────────

def run_tagger(tmp: Path):
    import mail_tagger
    import accounts
    return mail_tagger.tick(graph=accounts.mail(), now=NOW, state_path=tmp / "tagger.json",
                            log_path=tmp / "tagger.jsonl", asker=_asker, vocab=[],
                            router=lambda *a, **k: {"delivered": 0, "matched": 0})


def run_tagger_backfill(tmp: Path):
    import mail_tagger
    return mail_tagger.backfill(days=30, now=NOW, state_path=tmp / "tagger-backfill.json",
                                log_path=tmp / "tagger.jsonl", dry_run=True)


def run_plugin_fetch(tmp: Path):
    import plugin_mail
    import accounts
    return plugin_mail._fetch(accounts.mail(), "MSG-NEW-1")


def run_digest_collect(tmp: Path):
    import list_digest
    cfg = list_digest.load_config(EA_DIR / "config" / "list-digests.json")
    out = list_digest.collect(cfg, resolver=lambda u: u, prefs_data={})
    return {k: v for k, v in out.items() if k not in ("generated_at", "profile")}


def run_digest_archive(tmp: Path):
    import list_digest
    data = {"digests": [{"message_id": "MSG-LIST-1", "list": "field-robots", "kind": "digest",
                         "subject": "s", "items": [], "dropped": []}]}
    return list_digest.archive(data, "posted")


def _style_db(tmp: Path) -> Path:
    db = tmp / "style.db"
    con = sqlite3.connect(str(db))
    con.execute("CREATE TABLE IF NOT EXISTS profiles (contact TEXT PRIMARY KEY, display_name TEXT)")
    con.commit()
    con.close()
    return db


def run_admissions_sweep(tmp: Path):
    import admissions_filter
    return admissions_filter.sweep(days=3, lists=[], style_db=_style_db(tmp),
                                   state_path=tmp / "adm.json", log_path=tmp / "adm.jsonl",
                                   now=NOW, closer=lambda cid: [])


def run_admissions_file_conversation(tmp: Path):
    import admissions_filter
    return admissions_filter.file_conversation("conv-MSG-APP-3", force=True,
                                               state_path=tmp / "adm.json",
                                               log_path=tmp / "adm.jsonl", now=NOW)


def run_admissions_file_senders(tmp: Path):
    import admissions_filter
    return admissions_filter.file_senders([APPLICANT], state_path=tmp / "adm.json",
                                          log_path=tmp / "adm.jsonl")


def run_admissions_collect(tmp: Path):
    import admissions_filter
    out = admissions_filter.collect(days=7, state_path=tmp / "adm.json", now=NOW)
    return {k: v for k, v in out.items() if k not in ("generated_at", "profile")}


def run_style_fetch(tmp: Path):
    import style_profiles
    return style_profiles._fetch_sent(30)


class _NoEA:
    available = True

    def is_ea_written(self, text, conversation_id="", sent_at=""):
        return False


def run_sent_index(tmp: Path):
    import sent_index
    con = sent_index.connect(tmp / "sent-index.db")
    try:
        out = sent_index.sync(since="2026-10-01", con=con, matcher=_NoEA(),
                              embedder=lambda texts: [[1.0, 0.0] for _ in texts])
        out["rows"] = [r["id"] for r in con.execute("SELECT id FROM mail ORDER BY id")]
    finally:
        con.close()
    return out


def run_reschedule_brief(tmp: Path, monkeypatch=None):
    import scheduling_engine
    args = argparse.Namespace(conversation_id="conv-REVIEW", message_id="", sender="",
                              times="", duration=30, days_ahead=14, history_days=30)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        scheduling_engine.cmd_reschedule_brief(args)
    doc = json.loads(out.getvalue())
    return {k: doc.get(k) for k in ("sender", "sender_name", "thread", "latest_inbound")}


RUNS = {
    "mail_tagger.tick": run_tagger,
    "mail_tagger.backfill": run_tagger_backfill,
    "plugin_mail._fetch": run_plugin_fetch,
    "list_digest.collect": run_digest_collect,
    "list_digest.archive": run_digest_archive,
    "admissions_filter.sweep": run_admissions_sweep,
    "admissions_filter.file_conversation": run_admissions_file_conversation,
    "admissions_filter.file_senders": run_admissions_file_senders,
    "admissions_filter.collect": run_admissions_collect,
    "style_profiles._fetch_sent": run_style_fetch,
    "sent_index.sync": run_sent_index,
    "scheduling_engine.reschedule_brief": run_reschedule_brief,
}


@pytest.fixture()
def quiet_sides(monkeypatch):
    """The side paths of the runs that touch no mail, stubbed to the same
    answer before and after."""
    import list_digest
    import scheduling_engine
    monkeypatch.setattr(list_digest, "_append_history", lambda rec: None)
    monkeypatch.setattr(scheduling_engine, "_run_self", lambda *a: {"options": []})
    monkeypatch.setattr(scheduling_engine, "_user_email", lambda: OWNER)


def _record(fake, tmp: Path) -> dict:
    out = {}
    for name, fn in RUNS.items():
        fake.calls.clear()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            result = fn(tmp)
        out[name] = {"calls": _mask(fake.calls),
                     "result": _mask(json.loads(json.dumps(result, default=str)))}
    return out


def test_the_readers_ask_outlook_as_before(graph, quiet_sides, tmp_path):
    got = _record(graph, tmp_path)
    if os.environ.get("ACCOUNTS_GOLDEN_WRITE"):
        GOLDEN.write_text(json.dumps(got, indent=1, sort_keys=True) + "\n")
        pytest.skip("recorded the golden file")
    want = json.loads(GOLDEN.read_text())
    assert sorted(got) == sorted(want)
    for name in want:
        assert got[name]["calls"] == want[name]["calls"], name
        assert got[name]["result"] == want[name]["result"], name


def test_the_recorded_runs_read_and_write():
    """The golden file is no run that did nothing: each reader asked
    Outlook, and the writers tagged, moved and archived."""
    want = json.loads(GOLDEN.read_text())
    for name, rec in want.items():
        assert rec["calls"], name
    methods = {(c["method"], c["path"].split("/")[-1])
               for name in ("mail_tagger.tick", "admissions_filter.sweep", "list_digest.archive")
               for c in want[name]["calls"]}
    assert ("PATCH", "MSG-NEW-1") in methods and ("POST", "move") in methods
    tick = want["mail_tagger.tick"]["result"]
    assert tick["tag"]["tagged"] >= 1 and tick["flip"]["flipped"] == 1
    assert len(want["admissions_filter.sweep"]["result"]["moved"]) == 1
    assert want["admissions_filter.file_conversation"]["result"]["moved"] == 1
    assert want["admissions_filter.file_senders"]["result"]["moved"] == 1
    assert want["list_digest.collect"]["result"]["digests"][0]["message_id"] == "MSG-LIST-1"
    assert want["sent_index.sync"]["result"]["rows"] == ["MSG-SENT-1"]
    assert want["scheduling_engine.reschedule_brief"]["result"]["sender"] == COLLEAGUE
