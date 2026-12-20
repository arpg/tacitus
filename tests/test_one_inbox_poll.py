"""One listing of the inbox and one of Sent Items per tick feed every
scheduled reader (preprocessor/mail_snapshot.py, accounts.share_tick_reads).

The replay: one made-up mailbox, served at the one place every Graph
request leaves the process (`requests` under graph_client._http, the Graph
gate off and the token stubbed), or as made-up Gmail API answers
(tests/gmail_stub.py). A tick runs the scheduled readers of one minute: the
mail tagger, the admissions sweep, then the urgent-mail, meeting-request
and intake checks, each with the admissions sweep it runs first. The tick runs twice on fresh copies of the same world:
each reader with its client as before, and each with sharing on, as its
entry point now turns it on. Each reader makes the same decisions both
ways: the same writes to the mailbox (tags, moves), the same answer, the
same ledger rows. Then a quiet tick (no new mail, nothing to write) lists
the inbox once with sharing on, where it listed it eight times before, and
Sent Items once, where it listed it four times.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sqlite3
import sys
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

EA_DIR = Path(tempfile.mkdtemp(prefix="ea-test-onepoll-"))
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
sys.path.insert(0, str(REPO / "tests"))

import requests  # noqa: E402

import academic_vocabulary  # noqa: E402
academic_vocabulary.use()
import accounts  # noqa: E402
import admissions_filter  # noqa: E402
import ea_moves  # noqa: E402
import graph_client as gc  # noqa: E402
import ledger as ledger_mod  # noqa: E402
import mail_snapshot  # noqa: E402
import mail_tagger  # noqa: E402
import retry_policy  # noqa: E402
from preprocessor import preprocess as pp  # noqa: E402

NOW = datetime.now(timezone.utc).replace(microsecond=0)
APPLICANT = "drew.stavros88@example.org"
COLLEAGUE = "sol.dunmore11@example.edu"
APPLICANT_TEXT = ("Dear Professor Fairbanks,\nI am a final-year student and I am applying to "
                  "PhD programs for Fall 2027. I read your field robotics papers and I am "
                  "seeking a PhD position in your group. I have attached my CV and transcript "
                  "for your consideration as a prospective PhD student.\nBest regards,\nDrew")
ADM_FOLDER = "AAMkAGFkbWlzc2lvbnMtaW5xdWlyaWVzLWZvbGRlci1pZA=="
INBOX_LIST = "/me/mailFolders/inbox/messages"
SENT_LIST = "/me/mailFolders/sentitems/messages"


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _who(addr: str, name: str = "") -> dict:
    return {"emailAddress": {"address": addr, "name": name or addr}}


def _msg(mid, subject, preview, *, frm=COLLEAGUE, name="Sol Dunmore", conv=None,
         minutes_ago=60, folder="inbox", to=(OWNER,), cats=(), body=None,
         importance="normal"):
    return {
        "id": mid, "conversationId": conv or f"conv-{mid}", "subject": subject,
        "bodyPreview": preview[:255], "from": _who(frm, name), "sender": _who(frm, name),
        "toRecipients": [_who(a) for a in to], "ccRecipients": [],
        "receivedDateTime": _iso(NOW - timedelta(minutes=minutes_ago)),
        "sentDateTime": _iso(NOW - timedelta(minutes=minutes_ago + 1)),
        "importance": importance, "isRead": False, "isDraft": False, "hasAttachments": False,
        "flag": {"flagStatus": "notFlagged"}, "categories": list(cats),
        "body": {"contentType": "text", "content": body if body is not None else preview},
        "_folder": folder,
    }


def mailbox() -> list:
    """A question from a colleague, an urgent form, a meeting request, an
    applicant's inquiry, a thread the owner answered (tagged needs-reply
    before his reply), a message two and a half days old (inside the
    admissions window, outside intake's), one five days old (outside every
    window), and the owner's sent reply."""
    return [
        _msg("MSG-ASK-1", "Syllabus question for the spring course",
             "Could you confirm the reading list by Friday? Thanks.", minutes_ago=30),
        _msg("MSG-URGENT-1", "Urgent: the room booking form",
             "Action required. Please send the signed form back today.",
             frm="ari.abernathy7@example.edu", name="Ari Abernathy", minutes_ago=20,
             importance="high"),
        _msg("MSG-MEET-1", "Meeting next week?",
             "Could we meet next week to talk about the proposal? Would Tuesday or "
             "Wednesday afternoon work for a 30 minute call?",
             frm="indra.galloway9@example.edu", name="Indra Galloway", minutes_ago=60 * 3),
        _msg("MSG-APP-1", "Prospective PhD Student (Fall 2027)", APPLICANT_TEXT[:200],
             frm=APPLICANT, name="Drew Stavros", minutes_ago=120, body=APPLICANT_TEXT),
        _msg("MSG-WAIT-1", "Review plan", "Here are my notes on the review plan.",
             conv="conv-REVIEW", minutes_ago=60 * 5, cats=("auto-tagged", "needs-reply")),
        _msg("MSG-OLD-1", "Lab safety walkthrough", "Please sign the walkthrough sheet.",
             frm="casey.whitlock5@example.edu", name="Casey Whitlock",
             minutes_ago=60 * 60, cats=("auto-tagged", "fyi")),
        _msg("MSG-OLDER-1", "Archived plans", "The plans from last week.",
             frm="lior.okonkwo3@example.edu", name="Lior Okonkwo", minutes_ago=60 * 24 * 5,
             cats=("auto-tagged", "fyi")),
        _msg("MSG-SENT-1", "RE: Review plan", "Thanks, I agree with the plan.", frm=OWNER,
             name="Wren Fairbanks", conv="conv-REVIEW", minutes_ago=60 * 2,
             folder="sentitems", to=(COLLEAGUE,)),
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


def _when(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


class FakeGraph:
    """The mailbox above as Graph answers, routed by path. A folder listing
    keeps Graph's filter (receivedDateTime or sentDateTime ge, conversation),
    order and $top; a PATCH sets categories; a move changes the message's
    folder and id. Every request is recorded."""

    FOLDER_IDS = {"inbox": "FOLDER-INBOX", "sentitems": "FOLDER-SENT", "drafts": "FOLDER-DRAFTS",
                  "deleteditems": "FOLDER-DELETED", "archive": "FOLDER-ARCHIVE"}

    def __init__(self):
        self.calls: list = []
        self.msgs = {m["id"]: m for m in mailbox()}
        self.adm_folder = ""

    def handler(self, method):
        def call(url, params=None, json=None, **_kw):
            parts = urlsplit(url)
            path = parts.path.split("/v1.0", 1)[-1]
            params = dict(params or {})
            for k, v in parse_qs(parts.query).items():
                params.setdefault(k, v[0])
            self.calls.append({"method": method, "path": path, "params": params or None,
                               "json": json})
            return self.answer(method, path, params, json or {})
        return call

    def _rows(self, folder, params):
        rows = [_public(m) for m in self.msgs.values() if m["_folder"] == folder]
        flt = params.get("$filter", "")
        conv = re.search(r"conversationId eq '([^']*)'", flt)
        if conv:
            rows = [r for r in rows if r["conversationId"] == conv.group(1)]
        since = re.search(r"(receivedDateTime|sentDateTime) ge (\S+)", flt)
        if since:
            field, at = since.group(1), _when(since.group(2))
            rows = [r for r in rows if _when(r[field]) >= at]
        order = (params.get("$orderby") or "receivedDateTime desc").split()[0]
        rows.sort(key=lambda r: r.get(order) or "", reverse=True)
        top = int(params.get("$top") or 1000)
        return rows[:top], len(rows) > top

    def answer(self, method, path, params, body):
        if method == "PATCH" and path.startswith("/me/messages/"):
            mid = path.split("/")[3]
            self.msgs[mid]["categories"] = list(body.get("categories") or [])
            return _Resp(200, {"id": mid, "categories": self.msgs[mid]["categories"]})
        if method == "POST" and path == "/me/mailFolders":
            self.adm_folder = ADM_FOLDER
            return _Resp(201, {"id": ADM_FOLDER, "displayName": body.get("displayName")})
        if method == "POST" and path.endswith("/send"):
            mid = path.split("/")[3]
            m = self.msgs[mid]
            m["_folder"] = "sentitems"
            m["sentDateTime"] = m["receivedDateTime"] = _iso(datetime.now(timezone.utc))
            return _Resp(202, None)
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
            rows, more = self._rows("admissions" if name == ADM_FOLDER else name, params)
            out = {"value": rows}
            if more:
                out["@odata.nextLink"] = f"https://graph.microsoft.com/v1.0{path}?$skip=1"
            return _Resp(200, out)
        if path.startswith("/me/messages/"):
            mid = path.split("/")[3]
            if mid not in self.msgs:
                return _Resp(404, {"error": {"code": "ErrorItemNotFound"}})
            return _Resp(200, _public(self.msgs[mid]))
        if path == "/me/mailboxSettings":
            return _Resp(200, {"workingHours": {"daysOfWeek": ["monday"],
                                                "startTime": "09:00:00.0000000",
                                                "endTime": "17:00:00.0000000",
                                                "timeZone": {"name": "UTC"}}})
        return _Resp(200, {"value": []})

    def lists(self, path: str, bodies: bool = True) -> int:
        """Listings of a folder: GETs of its messages with no thread filter;
        with `bodies` False, only those that select no message body."""
        return sum(1 for c in self.calls if c["method"] == "GET" and c["path"] == path
                   and "conversationId" not in ((c["params"] or {}).get("$filter") or "")
                   and (bodies or "body" not in
                        ((c["params"] or {}).get("$select") or "").split(",")))

    def inbox_lists(self) -> int:
        return self.lists(INBOX_LIST)

    def sent_lists(self) -> int:
        """Listings of Sent Items without bodies, the reads that share. The
        meeting-request pass reads its sent mail with bodies on its own."""
        return self.lists(SENT_LIST, bodies=False)

    def writes(self) -> list:
        return [{"method": c["method"], "path": c["path"], "json": c["json"]}
                for c in self.calls if c["method"] != "GET"]


_TS = re.compile(r"\d{4}-\d\d-\d\d(?:[T ]\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:?\d\d)?)?")


def _mask(value):
    if isinstance(value, dict):
        return {k: _mask(v) for k, v in value.items() if k != "generated_at"}
    if isinstance(value, (list, tuple)):
        return [_mask(v) for v in value]
    if isinstance(value, str):
        return _TS.sub("<ts>", value)
    return value


def _style_db(tmp: Path) -> Path:
    db = tmp / "style.db"
    con = sqlite3.connect(str(db))
    con.execute("CREATE TABLE IF NOT EXISTS profiles (contact TEXT PRIMARY KEY, display_name TEXT)")
    con.commit()
    con.close()
    return db


def _asker(prompt):
    """The tagger's model: every message of a batch is a reply the owner owes."""
    return ({str(i): {"project": "service", "state": ["needs-reply"], "topic": None}
             for i in range(25)}, {"cost_usd": 0.0})


def _rows() -> list:
    con = sqlite3.connect(ledger_mod.DB_PATH)
    con.row_factory = sqlite3.Row
    try:
        return _mask([dict(r) for r in con.execute("SELECT * FROM ledger ORDER BY id")])
    finally:
        con.close()


# ── the world and the tick ───────────────────────────────────────────

class World:
    """One install's state for a replay: its own ledger, reader state and
    owner-private directory (where the shared listing lives)."""

    def __init__(self, root: Path, monkeypatch):
        self.root = root
        self.mp = monkeypatch
        root.mkdir(parents=True, exist_ok=True)
        self.private = root / "private"
        self.private.mkdir(mode=0o700)
        self.style = _style_db(root)
        self.clock = [datetime.now(timezone.utc).timestamp()]

    def enter(self):
        """Point every reader at this world's files."""
        mp = self.mp
        mp.setenv("EA_PRIVATE_DIR", str(self.private))
        mp.setattr(ledger_mod, "DB_PATH", self.root / "ledger.db")
        mp.setattr(admissions_filter, "STATE_FILE", self.root / "adm.json")
        mp.setattr(admissions_filter, "MOVE_LOG", self.root / "adm.jsonl")
        mp.setattr(admissions_filter, "STYLE_DB", self.style)
        mp.setattr(mail_snapshot, "_now", lambda: self.clock[0])
        ledger_mod._get_db().close()

    def later(self, seconds: float) -> None:
        self.clock[0] += seconds


@pytest.fixture()
def quiet(monkeypatch):
    """The side paths of the readers that touch no mail, the same both ways."""
    monkeypatch.setattr(retry_policy, "TICK_BACKOFF_FILE",
                        Path(tempfile.mkdtemp(prefix="ea-onepoll-backoff-")) / "tick-backoff.json")
    monkeypatch.setattr(pp, "get_teams_dms", lambda **k: [])
    # The priority check with every trigger on (priority_alerts.mode).
    monkeypatch.setattr(pp._priority_alerts, "mode", lambda *a, **k: "all")
    monkeypatch.setattr(admissions_filter, "enabled", lambda: True)
    monkeypatch.setattr(admissions_filter, "close_auto_rows", lambda cid: [])
    monkeypatch.setattr(accounts, "_SHARED", {})
    monkeypatch.setattr(gc, "authenticate", lambda: "made-up-token")
    monkeypatch.setattr(gc, "_chat_token", lambda: None)
    monkeypatch.setattr(gc._gate, "on", lambda: False)


def use_graph(monkeypatch) -> FakeGraph:
    fake = FakeGraph()
    for verb in ("GET", "POST", "PATCH", "DELETE", "PUT"):
        monkeypatch.setattr(requests, verb.lower(), fake.handler(verb))
    return fake


def _client(shared: bool, max_age: float):
    """The client a reader's entry point leaves accounts.mail() giving:
    the client itself, or wrapped after share_tick_reads(max_age)."""
    accounts._SHARED.clear()
    if shared:
        assert accounts.share_tick_reads(max_age)
    return accounts.mail()


def _step(fake, fn) -> dict:
    """Run one reader; what it decided: its writes, its answer, the ledger."""
    before = len(fake.calls) if fake is not None else 0
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        result = fn()
    writes = []
    if fake is not None:
        writes = [{"method": c["method"], "path": c["path"], "json": c["json"]}
                  for c in fake.calls[before:] if c["method"] != "GET"]
    return {"writes": _mask(writes), "result": _mask(json.loads(json.dumps(result, default=str))),
            "rows": _rows()}


def tick(world: World, fake, shared: bool) -> dict:
    """The readers of one minute, in the order cron starts them. Each takes
    the client its own entry point would give it."""
    def tagger():
        return mail_tagger.tick(graph=_client(shared, mail_snapshot.MAX_AGE_TICK),
                                now=NOW, state_path=world.root / "tagger.json",
                                log_path=world.root / "tagger.jsonl", asker=_asker, vocab=[],
                                router=lambda *a, **k: {"delivered": 0, "matched": 0})

    def sweep():
        return admissions_filter.sweep(graph=_client(shared, mail_snapshot.MAX_AGE_WINDOW),
                                       days=3, lists=[], style_db=world.style,
                                       state_path=world.root / "adm.json",
                                       log_path=world.root / "adm.jsonl", now=NOW,
                                       closer=lambda cid: [])

    def check(run):
        def go():
            pp.graph = _client(shared, mail_snapshot.MAX_AGE_WINDOW)
            admissions_filter.preprocess_hook()
            return run()
        return go

    out = {}
    for name, fn in (("mail_tagger.tick", tagger), ("admissions_filter.sweep", sweep),
                     ("priority-check", check(pp.run_priority_check)),
                     ("scheduling-check", check(pp.run_scheduling_check)),
                     ("intake-check", check(pp.run_intake_check))):
        out[name] = _step(fake, fn)
    return out


@pytest.fixture()
def worlds(tmp_path, monkeypatch, quiet):
    orig_graph = pp.graph
    yield (World(tmp_path / "before", monkeypatch), World(tmp_path / "after", monkeypatch))
    pp.graph = orig_graph


# ── the replay on Outlook ────────────────────────────────────────────

def test_each_reader_decides_the_same_with_one_shared_listing(worlds, monkeypatch):
    before_w, after_w = worlds
    before_w.enter()
    fake_b = use_graph(monkeypatch)
    before = tick(before_w, fake_b, shared=False)
    after_w.enter()
    fake_a = use_graph(monkeypatch)
    after = tick(after_w, fake_a, shared=True)

    assert list(after) == list(before)
    for reader in before:
        assert after[reader]["writes"] == before[reader]["writes"], reader
        assert after[reader]["result"] == before[reader]["result"], reader
        assert after[reader]["rows"] == before[reader]["rows"], reader
    # The tick did decide things: tags, the answered flip, the move of the
    # applicant's mail, and ledger rows from the checks.
    assert before["mail_tagger.tick"]["result"]["tag"]["tagged"] >= 3
    assert before["mail_tagger.tick"]["result"]["flip"]["flipped"] == 1
    assert len(before["admissions_filter.sweep"]["result"]["moved"]) == 1
    assert {"POST"} <= {w["method"] for w in before["admissions_filter.sweep"]["writes"]}
    assert len(before["priority-check"]["result"]["priority_emails"]) == 1
    ids = {r["id"] for r in before["intake-check"]["rows"]}
    assert any(i.startswith("priority-") for i in ids)
    assert before["intake-check"]["result"]["created"] >= 2
    # Each write retired the listing, so each reader after a write listed
    # anew: the tagger's listing, the sweep's after the tags, and the first
    # check's after the move; the other checks took that one. Sent Items
    # the same way: the tagger's listing and the first check's after the
    # tags and the move, with the sweep's thirty days, a longer read, its
    # own; before, the tagger, the sweep and each check listed it.
    assert fake_a.inbox_lists() == 3
    assert fake_b.inbox_lists() == 8
    assert fake_a.sent_lists() == 3
    assert fake_b.sent_lists() == 5


def test_a_quiet_tick_lists_the_inbox_once_for_every_reader(worlds, monkeypatch):
    """The second minute: no new mail, nothing to tag or move. Before, each
    of the eight inbox reads of the tick (the tagger, the sweep, and each
    check's sweep and own read) listed the inbox; now the tagger's listing
    serves them all."""
    before_w, after_w = worlds
    before_w.enter()
    fake_b = use_graph(monkeypatch)
    tick(before_w, fake_b, shared=False)
    fake_b.calls.clear()
    quiet_before = tick(before_w, fake_b, shared=False)
    assert fake_b.inbox_lists() == 8
    assert fake_b.sent_lists() == 4

    after_w.enter()
    fake_a = use_graph(monkeypatch)
    tick(after_w, fake_a, shared=True)
    after_w.later(120)
    fake_a.calls.clear()
    quiet_after = tick(after_w, fake_a, shared=True)
    assert fake_a.inbox_lists() == 1
    assert fake_a.sent_lists() == 1
    assert fake_a.writes() == [] == fake_b.writes()
    for reader in quiet_before:
        assert quiet_after[reader]["result"] == quiet_before[reader]["result"], reader
        assert quiet_after[reader]["rows"] == quiet_before[reader]["rows"], reader

    # A minute on, the slower readers still take that listing; the tagger,
    # a minute after that, lists again.
    after_w.later(60)
    fake_a.calls.clear()
    with contextlib.redirect_stderr(io.StringIO()):
        admissions_filter.sweep(graph=_client(True, mail_snapshot.MAX_AGE_WINDOW), days=3,
                                lists=[], style_db=after_w.style,
                                state_path=after_w.root / "adm.json",
                                log_path=after_w.root / "adm.jsonl", now=NOW, closer=lambda c: [])
    assert fake_a.inbox_lists() == 0
    after_w.later(60)
    with contextlib.redirect_stderr(io.StringIO()):
        mail_tagger.tick(graph=_client(True, mail_snapshot.MAX_AGE_TICK), now=NOW,
                         state_path=after_w.root / "tagger.json",
                         log_path=after_w.root / "tagger.jsonl", asker=_asker, vocab=[],
                         router=lambda *a, **k: {"delivered": 0, "matched": 0})
    assert fake_a.inbox_lists() == 1


def test_a_move_by_one_reader_reaches_the_next_reader_at_once(worlds, monkeypatch):
    """The sweep moves the applicant's mail; the intake check right after
    it, inside the listing's age, does not see that mail: the move retired
    the listing and the check listed again."""
    _, w = worlds
    w.enter()
    fake = use_graph(monkeypatch)
    with contextlib.redirect_stderr(io.StringIO()):
        mail_tagger.tick(graph=_client(True, mail_snapshot.MAX_AGE_TICK), now=NOW,
                         state_path=w.root / "tagger.json", log_path=w.root / "tagger.jsonl",
                         asker=_asker, vocab=[],
                         router=lambda *a, **k: {"delivered": 0, "matched": 0})
        res = admissions_filter.sweep(graph=_client(True, mail_snapshot.MAX_AGE_WINDOW), days=3,
                                      lists=[], style_db=w.style, state_path=w.root / "adm.json",
                                      log_path=w.root / "adm.jsonl", now=NOW,
                                      closer=lambda c: [])
    assert len(res["moved"]) == 1
    seen = _client(True, mail_snapshot.MAX_AGE_WINDOW).get_messages("inbox", days_back=2)
    assert "MSG-APP-1" not in {m["id"] for m in seen}
    assert {"MSG-ASK-1", "MSG-URGENT-1"} <= {m["id"] for m in seen}
    # The two-and-a-half-day message is in the sweep's window, not intake's.
    assert "MSG-OLD-1" not in {m["id"] for m in seen}
    wide = _client(True, mail_snapshot.MAX_AGE_WINDOW).get_messages("inbox", days_back=3)
    assert "MSG-OLD-1" in {m["id"] for m in wide}
    assert "MSG-OLDER-1" not in {m["id"] for m in wide}


# ── Sent Items on Outlook ────────────────────────────────────────────

def _ids(rows) -> list:
    return [m["id"] for m in rows]


def test_each_sent_read_gets_from_the_listing_what_it_got_alone(worlds, monkeypatch):
    """The tagger's read of what was sent since its last tick (ordered and
    filtered on sentDateTime, capped), each check's days of sent mail and
    a plain window read of Sent Items: one listing answers them all with
    the rows, the order and the more-flag the client gives each read on
    its own."""
    _, w = worlds
    w.enter()
    fake = use_graph(monkeypatch)
    for i, minutes in enumerate((15, 90, 60 * 30, 60 * 60, 60 * 24 * 5, 60 * 24 * 8)):
        m = _msg(f"MSG-SENT-{i + 2}", f"RE: thread {i}", "Thanks.", frm=OWNER,
                 name="Wren Fairbanks", folder="sentitems", minutes_ago=minutes, to=(COLLEAGUE,))
        fake.msgs[m["id"]] = m
    since = _iso(NOW - timedelta(hours=3))
    reads = {
        "tagger": (mail_snapshot.MAX_AGE_TICK,
                   lambda g: g.list_folder_messages("sentitems", top=2, order_by="sentDateTime",
                                                    since=since)),
        "tagger-all": (mail_snapshot.MAX_AGE_TICK,
                       lambda g: g.list_folder_messages("sentitems", top=50,
                                                        order_by="sentDateTime", since=since)),
        "priority-check": (mail_snapshot.MAX_AGE_WINDOW, lambda g: g.get_sent(days_back=2)),
        "intake-check": (mail_snapshot.MAX_AGE_WINDOW, lambda g: g.get_sent(days_back=3)),
        "scheduling-check": (mail_snapshot.MAX_AGE_WINDOW, lambda g: g.get_sent(days_back=7)),
        "window": (mail_snapshot.MAX_AGE_WINDOW,
                   lambda g: g.get_messages("sentitems", days_back=7)),
    }
    alone = {name: read(gc) for name, (_, read) in reads.items()}
    assert fake.sent_lists() == len(reads)
    fake.calls.clear()
    shared = {name: read(_client(True, age)) for name, (age, read) in reads.items()}
    assert shared == alone
    assert fake.sent_lists() == 1
    # The reads did differ: the cap, the windows, the copy eight days old.
    rows, more = alone["tagger"]
    assert _ids(rows) == ["MSG-SENT-2", "MSG-SENT-3"] and more is True
    assert len(alone["priority-check"]) == 4 and len(alone["intake-check"]) == 5
    assert "MSG-SENT-6" in _ids(alone["scheduling-check"])
    assert "MSG-SENT-7" not in _ids(alone["scheduling-check"])


def test_one_sent_listing_serves_the_tagger_and_a_check_until_a_send(worlds, monkeypatch):
    """A quiet minute: the tagger's tick lists Sent Items and the
    meeting-request check takes that listing. Then the owner sends a reply
    (graph_client's send): the next check lists again and sees the reply;
    a listing made in the minute after the send serves only its own
    reader."""
    _, w = worlds
    w.enter()
    fake = use_graph(monkeypatch)
    tick(w, fake, shared=True)
    w.later(120)
    fake.calls.clear()
    with contextlib.redirect_stderr(io.StringIO()):
        mail_tagger.tick(graph=_client(True, mail_snapshot.MAX_AGE_TICK), now=NOW,
                         state_path=w.root / "tagger.json", log_path=w.root / "tagger.jsonl",
                         asker=_asker, vocab=[],
                         router=lambda *a, **k: {"delivered": 0, "matched": 0})
    seen = _client(True, mail_snapshot.MAX_AGE_WINDOW).get_sent(days_back=7)
    assert fake.sent_lists() == 1 and fake.writes() == []
    assert _ids(seen) == ["MSG-SENT-1"]

    draft = _msg("DRAFT-1", "RE: Syllabus question for the spring course", "Yes, by Friday.",
                 frm=OWNER, name="Wren Fairbanks", conv="conv-MSG-ASK-1", folder="drafts",
                 minutes_ago=5, to=(COLLEAGUE,))
    fake.msgs[draft["id"]] = draft
    gc.graph_post("/me/messages/DRAFT-1/send", {})
    after = _client(True, mail_snapshot.MAX_AGE_WINDOW).get_sent(days_back=7)
    assert fake.sent_lists() == 2
    assert _ids(after) == ["DRAFT-1", "MSG-SENT-1"]

    _client(True, mail_snapshot.MAX_AGE_WINDOW).get_sent(days_back=3)
    assert fake.sent_lists() == 3
    w.later(mail_snapshot.SEND_SETTLE_S + 1)
    for days in (3, 2, 7):
        got = _client(True, mail_snapshot.MAX_AGE_WINDOW).get_sent(days_back=days)
        assert "DRAFT-1" in _ids(got)
    assert fake.sent_lists() == 4


# ── the replay on Gmail ──────────────────────────────────────────────

TAGS = ("auto-tagged", "needs-reply", "fyi")


def gmail_service():
    from gmail_stub import FakeGmail, from_graph
    labels = [{"id": f"Label_{i + 1}", "name": n, "type": "user"} for i, n in enumerate(TAGS)]
    by_name = {lb["name"]: lb["id"] for lb in labels}
    raw = {}
    for m in mailbox():
        folder = {"inbox": "INBOX", "sentitems": "SENT"}.get(m["_folder"], "")
        raw[m["id"]] = from_graph(_public(m), [by_name[c] for c in m["categories"]],
                                  folder=folder)
    return FakeGmail(raw, labels=labels)


def _config_file() -> Path:
    import ea_config
    return Path(ea_config.CONFIG_FILE)


@pytest.fixture()
def on_gmail(monkeypatch):
    """mail.backend gmail; each call of `make()` gives a fresh mailbox."""
    import gmail_backend
    box = {}

    def make():
        svc = gmail_service()
        box["svc"] = svc
        box["backend"] = gmail_backend.GmailBackend(OWNER, service=svc)
        return svc

    monkeypatch.setitem(accounts._CLIENTS["mail"], "gmail", lambda: box["backend"])
    _config_file().write_text(json.dumps(
        {"mail": {"backend": "gmail", "account": OWNER}, "calendar": {"backend": "graph"}}))
    try:
        yield make
    finally:
        _config_file().unlink()


def _gmail_inbox_lists(svc) -> int:
    return sum(1 for c in svc.calls if c["call"] == "messages.list"
               and list(c.get("labelIds") or []) == ["INBOX"])


def _gmail_writes(svc, start: int) -> list:
    return [c for c in svc.calls[start:] if c["call"] in ("messages.modify", "labels.create")]


def test_on_gmail_each_reader_decides_the_same_and_the_checks_take_the_listing(
        worlds, monkeypatch, on_gmail):
    use_graph(monkeypatch)  # the calendar stays on Graph; mail never goes there
    before_w, after_w = worlds

    def gets(svc):
        return sum(1 for c in svc.calls if c["call"] == "messages.get")

    before_w.enter()
    svc_b = on_gmail()
    before = tick(before_w, None, shared=False)
    writes_before, lists_before = _gmail_writes(svc_b, 0), _gmail_inbox_lists(svc_b)
    svc_b.calls.clear()
    tick(before_w, None, shared=False)
    quiet_lists_before, quiet_gets_before = _gmail_inbox_lists(svc_b), gets(svc_b)

    after_w.enter()
    svc_a = on_gmail()
    after = tick(after_w, None, shared=True)
    for reader in before:
        assert after[reader]["result"] == before[reader]["result"], reader
        assert after[reader]["rows"] == before[reader]["rows"], reader
    assert _gmail_writes(svc_a, 0) == writes_before
    assert lists_before == 8 == quiet_lists_before
    assert _gmail_inbox_lists(svc_a) < lists_before

    # A quiet minute, once the last listing is too old for every reader:
    # the tagger's small read stays its own (a Gmail listing reads each
    # message), and the sweep and the checks take one listing between them.
    after_w.later(mail_snapshot.MAX_AGE_WINDOW + 30)
    svc_a.calls.clear()
    tick(after_w, None, shared=True)
    assert _gmail_inbox_lists(svc_a) == 2
    assert gets(svc_a) < quiet_gets_before


# ── the listing's rules, on a stand-in client ────────────────────────

class Box:
    """A mail client that answers the inbox (and Sent Items, `sent`) from a
    list and counts its listings; `fail` makes the next listing raise."""

    def __init__(self, rows=None):
        now = datetime.now(timezone.utc)
        self.rows = rows if rows is not None else [
            {"id": f"M{i}", "receivedDateTime": _iso(now - timedelta(hours=10 * i)),
             "categories": []} for i in range(8)]
        self.sent = []
        self.lists = 0
        self.small = 0
        self.fail = None
        self.gate = None
        self.moved = []

    def _folder(self, folder):
        return self.sent if folder == "sentitems" else self.rows

    def get_messages(self, folder="inbox", days_back=None, unread_only=False, full_body=False):
        self.lists += 1
        if self.gate is not None:
            self.gate()
        if self.fail is not None:
            err, self.fail = self.fail, None
            raise err
        cutoff = datetime.now(timezone.utc) - timedelta(days=days_back or 3650)
        return [dict(r) for r in self._folder(folder) if _when(r["receivedDateTime"]) >= cutoff]

    def get_sent(self, days_back=14, **kwargs):
        return self.get_messages("sentitems", days_back=days_back, **kwargs)

    def list_folder_messages(self, folder="inbox", top=25, order_by="receivedDateTime", since=None):
        self.small += 1
        rows = [dict(r) for r in self._folder(folder)
                if r.get(order_by) and _when(r[order_by]) >= _when(since)]
        rows.sort(key=lambda r: _when(r[order_by]), reverse=True)
        return rows[:top], len(rows) > top

    def move_message(self, message_id, destination):
        self.moved.append(message_id)
        self.rows = [r for r in self.rows if r["id"] != message_id]
        return {"id": message_id}

    def throttled_calls(self):
        return 0


def _sent_copy(mid: str, sent_at: datetime, filed_after_s: int = 4) -> dict:
    """A sent copy: Microsoft files it in Sent Items (receivedDateTime) a
    few seconds after the send (sentDateTime)."""
    return {"id": mid, "conversationId": f"conv-{mid}", "sentDateTime": _iso(sent_at),
            "receivedDateTime": _iso(sent_at + timedelta(seconds=filed_after_s)), "categories": []}


class Folders(Box):
    """Box with four sent copies: one hour, thirty hours, sixty hours and
    five and a half days old, from `now` (default: the clock)."""

    def __init__(self, now: datetime | None = None):
        super().__init__()
        now = now or datetime.now(timezone.utc)
        self.sent = [_sent_copy(f"S{i}", now - timedelta(hours=h))
                     for i, h in enumerate((1, 30, 60, 130))]


@pytest.fixture()
def store(tmp_path, monkeypatch):
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setattr(accounts, "_SHARED", {})
    s = mail_snapshot.Store.default()
    assert s is not None and s.root == priv / "mail-snapshot"
    return s


def _ids_of(rows) -> list:
    return [m["id"] for m in rows]


def _shared(client, store, max_age=mail_snapshot.MAX_AGE_WINDOW, backend="graph"):
    return mail_snapshot.wrap(client, {"backend": backend, "account": OWNER},
                              max_age=max_age, store=store)


def test_readers_share_one_listing_and_each_gets_its_own_window(store):
    box = Box()
    a, b = _shared(box, store), _shared(box, store)
    two = a.get_messages("inbox", days_back=2)
    one = b.get_messages("inbox", days_back=1)
    rows, more = b.list_folder_messages("inbox", top=2, since=_iso(datetime.now(timezone.utc)
                                                                   - timedelta(days=1)))
    assert box.lists == 1 and box.small == 0
    assert [m["id"] for m in two] == ["M0", "M1", "M2", "M3", "M4"]
    assert [m["id"] for m in one] == ["M0", "M1", "M2"]
    assert [m["id"] for m in rows] == ["M0", "M1"] and more is True
    # Copies: a reader that changes a message changes no other reader's.
    two[0]["categories"].append("x")
    assert b.get_messages("inbox", days_back=2)[0]["categories"] == []


def test_reads_the_listing_cannot_answer_go_to_the_client(store):
    box = Folders()
    s = _shared(box, store)
    s.get_messages("inbox", days_back=4)
    s.get_messages("inbox", days_back=None)
    s.get_messages("inbox", days_back=1, unread_only=True)
    s.get_messages("inbox", days_back=1, full_body=True)
    s.get_messages("sentitems", days_back=8)
    s.get_messages("drafts", days_back=1)
    s.get_sent(days_back=14)
    s.get_sent(days_back=2, full_body=True)
    s.list_folder_messages("inbox", top=5, order_by="sentDateTime",
                           since=_iso(datetime.now(timezone.utc)))
    s.list_folder_messages("sentitems", top=5, order_by="lastModifiedDateTime",
                           since=_iso(datetime.now(timezone.utc)))
    assert box.lists == 8 and box.small == 2
    # And none of them made a listing to share.
    assert [p.name for p in store.root.glob("*.json")
            if p.name not in mail_snapshot.Store.NOT_LISTINGS] == []


def test_a_listing_older_than_the_readers_max_age_is_made_again(store, monkeypatch):
    clock = [datetime.now(timezone.utc).timestamp()]
    monkeypatch.setattr(mail_snapshot, "_now", lambda: clock[0])
    box = Box()
    _shared(box, store).get_messages("inbox", days_back=1)
    clock[0] += 100
    _shared(box, store, max_age=150).get_messages("inbox", days_back=1)
    assert box.lists == 1
    _shared(box, store, max_age=60).get_messages("inbox", days_back=1)
    assert box.lists == 2
    clock[0] += 151
    _shared(box, store, max_age=150).get_messages("inbox", days_back=1)
    assert box.lists == 3


def test_a_write_retires_the_listing_in_every_reader(store):
    box = Box()
    a, b = _shared(box, store), _shared(box, store)
    assert "M1" in {m["id"] for m in a.get_messages("inbox", days_back=1)}
    b.move_message("M1", "archive")
    assert "M1" not in {m["id"] for m in a.get_messages("inbox", days_back=1)}
    assert box.lists == 2 and box.moved == ["M1"]


def test_a_move_any_owner_process_makes_retires_the_listing(store):
    """graph_client and the Gmail backend record every move (ea_moves); the
    record retires the listing, so an archive made for a chat turn through
    the mediator reaches the next reader too."""
    box = Box()
    s = _shared(box, store)
    s.get_messages("inbox", days_back=1)
    box.rows = box.rows[1:]
    ea_moves.record("M0", "M0-NEW", "archive", "conv-M0")
    assert "M0" not in {m["id"] for m in s.get_messages("inbox", days_back=1)}
    assert box.lists == 2


def test_a_listing_made_while_a_write_landed_is_not_taken(store):
    box = Box()
    s = _shared(box, store)
    box.gate = lambda: store.retire()   # a move elsewhere, during the listing
    s.get_messages("inbox", days_back=1)
    box.gate = None
    s.get_messages("inbox", days_back=1)
    assert box.lists == 2


def test_a_failed_listing_raises_as_the_read_did_and_stores_nothing(store):
    box = Box()
    s = _shared(box, store)
    box.fail = requests.exceptions.HTTPError("429")
    with pytest.raises(requests.exceptions.HTTPError):
        s.get_messages("inbox", days_back=1)
    assert box.lists == 1
    assert list(store.root.glob("inbox-*.json")) == []
    s.get_messages("inbox", days_back=1)
    assert box.lists == 2


def test_a_planted_or_loose_listing_is_never_taken(store):
    box = Box()
    s = _shared(box, store)
    s.get_messages("inbox", days_back=1)
    (path,) = store.root.glob("inbox-*.json")
    rec = json.loads(path.read_text())
    rec["rows"] = [{"id": "PLANTED", "receivedDateTime": _iso(datetime.now(timezone.utc))}]
    path.write_text(json.dumps(rec))
    os.chmod(path, 0o664)
    with contextlib.redirect_stderr(io.StringIO()):
        got = s.get_messages("inbox", days_back=1)
    assert "PLANTED" not in {m["id"] for m in got}
    path.unlink()
    path.symlink_to(store.root.parent / "elsewhere.json")
    (store.root.parent / "elsewhere.json").write_text(json.dumps(rec))
    with contextlib.redirect_stderr(io.StringIO()):
        got = s.get_messages("inbox", days_back=1)
    assert "PLANTED" not in {m["id"] for m in got}


def test_a_reader_that_cannot_take_the_lock_reads_alone(store, monkeypatch):
    monkeypatch.setattr(mail_snapshot, "LOCK_WAIT_S", 0.0)
    import fcntl
    box = Box()
    fd = os.open(store.root / mail_snapshot.Store.LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        rows = _shared(box, store).get_messages("inbox", days_back=1)
    finally:
        os.close(fd)
    assert [m["id"] for m in rows] == ["M0", "M1", "M2"]
    assert box.lists == 1
    assert list(store.root.glob("inbox-*.json")) == []


def test_readers_that_arrive_together_make_one_listing(store):
    inside, release = threading.Event(), threading.Event()
    box = Box()

    def gate():
        inside.set()
        assert release.wait(30)
    box.gate = gate
    got = {}
    first = threading.Thread(target=lambda: got.setdefault(
        "first", _shared(box, store).get_messages("inbox", days_back=1)))
    first.start()
    assert inside.wait(30)
    box.gate = None
    second = threading.Thread(target=lambda: got.setdefault(
        "second", _shared(box, store).get_messages("inbox", days_back=2)))
    second.start()
    release.set()
    first.join(30)
    second.join(30)
    assert box.lists == 1
    assert len(got["first"]) == 3 and len(got["second"]) == 5


def test_on_gmail_the_small_read_never_makes_a_listing(store):
    box = Box()
    s = _shared(box, store, max_age=mail_snapshot.MAX_AGE_TICK, backend="gmail")
    since = _iso(datetime.now(timezone.utc) - timedelta(hours=1))
    s.list_folder_messages("inbox", top=10, since=since)
    assert box.small == 1 and box.lists == 0
    _shared(box, store, backend="gmail").get_messages("inbox", days_back=3)
    rows, _ = s.list_folder_messages("inbox", top=10, since=since)
    assert box.small == 1 and box.lists == 1 and [m["id"] for m in rows] == ["M0"]


def test_sharing_stays_off_where_no_listing_can_be_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(accounts, "_SHARED", {})
    monkeypatch.setenv("EA_PRIVATE_DIR", str(tmp_path / "missing"))
    assert accounts.share_tick_reads(60) is False
    assert accounts.mail() is gc
    loose = tmp_path / "loose"
    loose.mkdir(mode=0o700)
    os.chmod(loose, 0o770)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(loose))
    assert accounts.share_tick_reads(60) is False
    ok = tmp_path / "ok"
    ok.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(ok))
    monkeypatch.setattr(mail_snapshot, "_is_resident", lambda: True)
    assert accounts.share_tick_reads(60) is False
    assert accounts.mail() is gc
    monkeypatch.setattr(mail_snapshot, "_is_resident", lambda: False)
    assert accounts.share_tick_reads(60) is True
    wrapped = accounts.mail()
    assert isinstance(wrapped, mail_snapshot.SharedReads)
    # Everything else is the client's own.
    assert wrapped.MAIL_FIELDS == gc.MAIL_FIELDS
    assert wrapped.get_entire_inbox is gc.get_entire_inbox


def test_the_scheduled_readers_turn_sharing_on_in_their_entry_points():
    """The tagger takes another job's listing only when it is under a
    minute old; the sweep and the preprocessor's runs take the last
    tick's. Nothing else turns it on."""
    want = {"mail_tagger.py": "MAX_AGE_TICK", "admissions_filter.py": "MAX_AGE_WINDOW",
            "preprocess.py": "MAX_AGE_WINDOW"}
    for name, age in want.items():
        src = (REPO / "preprocessor" / name).read_text()
        main = src[src.index('if __name__ == "__main__":'):]
        assert f"accounts.share_tick_reads(mail_snapshot.{age})" in main, name
    callers = sorted(p.name for p in (REPO / "preprocessor").glob("*.py")
                     if "share_tick_reads(" in p.read_text()
                     and p.name not in ("accounts.py", "mail_snapshot.py"))
    assert callers == sorted(want)


def test_one_sent_listing_answers_every_window_and_the_taggers_read(store):
    # One clock for both boxes: built a second apart, their copies differ.
    now = datetime.now(timezone.utc)
    box = Folders(now)
    since = _iso(now - timedelta(hours=2))
    rows, more = _shared(box, store, max_age=mail_snapshot.MAX_AGE_TICK).list_folder_messages(
        "sentitems", top=50, order_by="sentDateTime", since=since)
    check = _shared(box, store)
    two, three, seven = check.get_sent(days_back=2), check.get_sent(3), check.get_sent(days_back=7)
    assert box.lists == 1 and box.small == 0
    assert _ids_of(rows) == ["S0"] and more is False
    assert _ids_of(two) == ["S0", "S1"] and _ids_of(three) == ["S0", "S1", "S2"]
    assert _ids_of(seven) == ["S0", "S1", "S2", "S3"]
    assert (rows, more) == Folders(now).list_folder_messages("sentitems", top=50,
                                                          order_by="sentDateTime", since=since)


def test_the_taggers_read_comes_in_sent_order_as_the_client_gives_it(store):
    """Two replies sent seconds apart and filed in the other order: the
    listing is in filed order, the tagger's read in sent order."""
    now = datetime.now(timezone.utc) - timedelta(minutes=5)
    box = Folders()
    box.sent[:0] = [_sent_copy("EARLY", now, filed_after_s=10),
                    _sent_copy("LATE", now + timedelta(seconds=5), filed_after_s=1)]
    since = _iso(now - timedelta(minutes=1))
    got = _shared(box, store).list_folder_messages("sentitems", top=1, order_by="sentDateTime",
                                                   since=since)
    want = box.list_folder_messages("sentitems", top=1, order_by="sentDateTime", since=since)
    assert got == want == ([box.sent[1]], True)
    assert _ids_of(_shared(box, store).get_sent(days_back=1))[:2] == ["EARLY", "LATE"]


def test_a_send_retires_the_sent_listing_and_the_next_minute_lists_alone(store, monkeypatch):
    clock = [datetime.now(timezone.utc).timestamp()]
    monkeypatch.setattr(mail_snapshot, "_now", lambda: clock[0])
    box = Folders()
    s = _shared(box, store)
    s.get_sent(days_back=7)
    s.get_sent(days_back=3)
    assert box.lists == 1
    box.sent.insert(0, _sent_copy("S-NEW", datetime.now(timezone.utc)))
    mail_snapshot.sent_quietly()
    assert _ids_of(s.get_sent(days_back=3))[0] == "S-NEW"
    assert box.lists == 2
    s.get_sent(days_back=3)
    assert box.lists == 3
    clock[0] += mail_snapshot.SEND_SETTLE_S + 1
    s.get_sent(days_back=3)
    s.get_sent(days_back=7)
    assert box.lists == 4
    # The send retired the inbox listing too.
    s.get_messages("inbox", days_back=1)
    s.get_messages("inbox", days_back=1)
    assert box.lists == 5


def test_an_unreadable_send_time_keeps_sent_items_unshared(store):
    box = Folders()
    s = _shared(box, store)
    store._write(mail_snapshot.Store.SENT, "not a time")
    with contextlib.redirect_stderr(io.StringIO()):
        s.get_sent(days_back=2)
        s.get_sent(days_back=2)
    assert box.lists == 2


def test_on_gmail_only_a_whole_window_read_makes_a_sent_listing(store):
    """A Gmail listing reads each message: the tagger's small read and a
    check's narrower window never make one, so none reads more than it
    read alone; the meeting-request check's seven days do, and the others
    take that listing."""
    box = Folders()
    tagger = _shared(box, store, max_age=mail_snapshot.MAX_AGE_TICK, backend="gmail")
    check = _shared(box, store, backend="gmail")
    since = _iso(datetime.now(timezone.utc) - timedelta(hours=2))
    tagger.list_folder_messages("sentitems", top=50, order_by="sentDateTime", since=since)
    check.get_sent(days_back=3)
    assert box.small == 1 and box.lists == 1
    assert list(store.root.glob("sentitems-*.json")) == []
    check.get_sent(days_back=7)
    assert box.lists == 2
    rows, _ = tagger.list_folder_messages("sentitems", top=50, order_by="sentDateTime", since=since)
    assert _ids_of(check.get_sent(days_back=2)) == ["S0", "S1"] and _ids_of(rows) == ["S0"]
    assert box.small == 1 and box.lists == 2


def test_status_reports_each_listing_and_the_listings_a_day(store, capsys):
    box = Folders()
    _shared(box, store).get_messages("inbox", days_back=1)
    _shared(box, store).get_sent(days_back=2)
    assert mail_snapshot.main(["status"]) == 0
    doc = json.loads(capsys.readouterr().out)
    inbox, sent = sorted(doc["listings"], key=lambda r: r["folder"])
    assert inbox["folder"] == "inbox" and inbox["rows"] == 8
    assert sent["folder"] == "sentitems" and sent["rows"] == 4
    for listing in (inbox, sent):
        assert listing["fresh_for_window"] is True and listing["retired"] is False
        # No address in a file name.
        assert OWNER not in listing["file"]
    assert list(doc["listings_a_day"].values()) == [{"inbox": 1, "sentitems": 1}]


def test_listing_counts_from_before_sent_items_read_as_inbox_listings(store):
    """The counts from before stay in their own file, which code from
    before keeps writing if it runs again; status adds them in."""
    old = json.dumps({"2030-03-01": 719, "2030-03-02": 300})
    store._write(mail_snapshot.Store.INBOX_COUNTS, old)
    assert store.counts() == {"2030-03-01": {"inbox": 719}, "2030-03-02": {"inbox": 300}}
    store.count("2030-03-02", "inbox")
    store.count("2030-03-02", "sentitems")
    assert store.counts() == {"2030-03-01": {"inbox": 719},
                              "2030-03-02": {"inbox": 301, "sentitems": 1}}
    assert store._read(mail_snapshot.Store.INBOX_COUNTS).decode() == old
