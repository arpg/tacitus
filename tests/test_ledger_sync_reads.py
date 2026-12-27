#!/usr/bin/env python3
"""ledger_sync's ways of reading the mailbox: per-row, shadow and listing
(the module docstring, "How the sync reads the mailbox").

The listing way must leave every row as the per-row way leaves it. These
tests hold it to that in three ways:

- the plan, row by row: what plan_row gives each kind of row, and when a
  listing is whole enough to use (InboxIndex);
- one run: the requests each way makes, the fallbacks (a short listing, a
  failed one, a throttled one), the shadow comparison and its record, the
  daily full pass and the owner's setting;
- a recorded replay: a made-up mailbox (World) on Outlook's rules (an id
  changes on every move) and on Gmail's (it does not), driven by a seeded
  timeline of what a mailbox does in a week (new mail and new rows, the
  owner's archives, a tidy archive he reopens, replies, the EA's snoozes and
  wakes, unarchives, deletions, thread touches, rows other closers close,
  and the faults: a listing one message short, a listing that fails, a
  thread read that fails, ids that answer 400). Three copies of the same
  ledger read it tick by tick, one per way, and after every tick the rows,
  their metadata and their close, proposal and reopen events must be the
  same, and the shadow and full-pass comparisons must find nothing.
  LEDGER_SYNC_REPLAY_WEEKS=6 runs six weeks and prints the table the pull
  request carries.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import random
import re
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path

import pytest
import requests

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(HERE))

import ea_moves  # noqa: E402
import gmail_backend  # noqa: E402
import graph_client as gc  # noqa: E402
import ledger as ledger_mod  # noqa: E402
import ledger_sync  # noqa: E402
import retry_policy  # noqa: E402
from gmail_stub import FakeGmail, http_error  # noqa: E402
from owner_answer import ask_once  # noqa: E402

INBOX_ID, ARCHIVE_ID, SENT_ID, SNOOZE_ID = ("FOLDER-INBOX", "FOLDER-ARCHIVE", "FOLDER-SENT",
                                             "FOLDER-SNOOZED")
FOLDER_IDS = {"inbox": INBOX_ID, "archive": ARCHIVE_ID, "sent": SENT_ID, "snoozed": SNOOZE_ID}
GMAIL_LABELS = {"inbox": ["INBOX"], "archive": [], "sent": ["SENT"], "snoozed": ["Label_9"]}
BASE = datetime(2026, 1, 5, 8, 0, tzinfo=timezone.utc)   # a made-up timeline's first tick
TICK = timedelta(minutes=15)
TICKS_A_DAY = 96


def _http_error(code: int) -> requests.exceptions.HTTPError:
    resp = requests.Response()
    resp.status_code = code
    return requests.exceptions.HTTPError(f"HTTP {code}", response=resp)


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


# ── The made-up mailbox ───────────────────────────────────────────────

class Mail:
    __slots__ = ("key", "conv", "folder", "received", "modified", "ver", "raw")

    def __init__(self, key, conv, folder, when):
        self.key, self.conv, self.folder = key, conv, folder
        self.received = self.modified = when
        self.ver = 1
        self.raw = ("", {})     # the folder the Gmail message was built for, and that message


class World:
    """One mailbox, read through Outlook's rules (`outlook`: a message's id
    changes on every move) or Gmail's (it stays). Nothing here is real mail:
    keys, threads and folders are made up."""

    def __init__(self, flavor: str = "outlook"):
        self.flavor = flavor
        self.now = BASE
        self.mail: dict[str, Mail] = {}
        self._by_id: dict[str, Mail] = {}
        self.n = 0
        self.fail_ids: set = set()     # message ids that answer 400
        self.conv_fail: set = set()    # threads whose read fails
        self.index_fault = ""          # "", "short" (the count is one more), "fail"
        self.page = 20                 # Outlook's listing page in the replay
        self.paths: list = []          # the ledgers that hear of an EA move

    # ids and clocks
    def mid(self, m: Mail) -> str:
        return f"AAMk{m.key}-v{m.ver}" if self.flavor == "outlook" else f"g{m.key}"

    def stamp(self) -> str:
        return _iso(self.now)

    def get(self, mid: str) -> Mail | None:
        m = self._by_id.get(mid)
        return m if m is not None and self.mid(m) == mid and m.key in self.mail else None

    def _index(self, m: Mail) -> None:
        self._by_id[self.mid(m)] = m

    # what happens to mail
    def deliver(self, conv: str | None = None, folder: str = "inbox") -> Mail:
        self.n += 1
        key = f"{self.n:07d}"
        conv = conv or f"CNV{self.n:09d}xQ"
        m = Mail(key, conv, folder, self.now)
        self.mail[key] = m
        self._index(m)
        return m

    def move(self, m: Mail, folder: str, *, ea: bool = False) -> None:
        old = self.mid(m)
        if self.flavor == "outlook":
            m.ver += 1
        m.folder = folder
        m.modified = self.now
        self._index(m)
        if ea:
            dest = "inbox" if folder == "inbox" else FOLDER_IDS[folder]
            for p in self.paths:
                with p.active():
                    ea_moves.record(old, self.mid(m), dest, m.conv)

    def delete(self, m: Mail) -> None:
        self.mail.pop(m.key, None)

    def reply(self, conv: str) -> Mail:
        return self.deliver(conv, "sent")

    def touch(self, conv: str | None = None) -> None:
        for m in self.mail.values():
            if conv is None or m.conv == conv:
                m.modified = self.now

    def inbox(self) -> list[Mail]:
        return sorted((m for m in self.mail.values() if m.folder == "inbox"), key=lambda m: m.key)

    # Outlook: graph_client's reads, answered at graph_get
    def _fields(self, m: Mail, select: str) -> dict:
        have = {"id": self.mid(m), "conversationId": m.conv, "parentFolderId": FOLDER_IDS[m.folder],
                "isDraft": False, "receivedDateTime": _iso(m.received),
                "sentDateTime": _iso(m.received), "lastModifiedDateTime": _iso(m.modified)}
        return {f: have[f] for f in select.split(",") if f in have}

    def _page(self, start: int, top: int) -> dict:
        box = self.inbox()
        chunk = box[start:start + top]
        out = {"value": [self._fields(m, "id,conversationId") for m in chunk]}
        if start + top < len(box):
            out["@odata.nextLink"] = (f"{gc.GRAPH_URL}/me/mailFolders/inbox/messages"
                                      f"?start={start + top}&top={top}")
        return out

    def graph_get(self, endpoint, params=None, *a, **kw):
        params = params or {}
        if endpoint.startswith("http"):
            q = dict(re.findall(r"(start|top)=(\d+)", endpoint))
            return self._page(int(q["start"]), int(q["top"]))
        if endpoint == "/me/mailFolders/inbox":
            out = {"id": INBOX_ID}
            if "totalItemCount" in params.get("$select", ""):
                out["totalItemCount"] = len(self.inbox()) + (1 if self.index_fault == "short" else 0)
            return out
        if endpoint == "/me/mailFolders/sentitems":
            return {"id": SENT_ID}
        if endpoint == "/me/mailFolders/inbox/messages":
            if self.index_fault == "fail":
                raise _http_error(503)
            return self._page(0, min(int(params.get("$top") or 10), self.page))
        if endpoint == "/me/messages":
            conv = re.search(r"conversationId eq '([^']*)'", params.get("$filter", "")).group(1)
            if conv in self.conv_fail:
                raise RuntimeError("the thread read failed")
            msgs = sorted((m for m in self.mail.values() if m.conv == conv), key=lambda m: m.key)
            return {"value": [self._fields(m, params["$select"])
                              for m in msgs[:int(params.get("$top") or 25)]]}
        if endpoint.startswith("/me/messages/"):
            mid = endpoint.split("/me/messages/", 1)[1]
            if mid in self.fail_ids:
                raise _http_error(400)
            m = self.get(mid)
            if m is None:
                raise _http_error(404)
            return self._fields(m, params["$select"])
        raise AssertionError(f"the made-up Graph has no {endpoint}")

    # Gmail: raw messages for the Gmail stub
    def gmail_raw(self) -> dict:
        """Every message by id. The stub asks on each read, so a message is
        built again only when its folder, the one part that changes, does."""
        out = {}
        for m in self.mail.values():
            if m.raw[0] != m.folder:
                m.raw = (m.folder, {
                    "id": self.mid(m), "threadId": m.conv, "labelIds": list(GMAIL_LABELS[m.folder]),
                    "snippet": "", "internalDate": str(int(m.received.timestamp() * 1000)),
                    "payload": {"mimeType": "text/plain", "body": {"size": 0},
                                "headers": [{"name": "Date", "value": format_datetime(m.received)}]}})
            out[m.raw[1]["id"]] = m.raw[1]
        return out

    def client(self):
        if self.flavor == "outlook":
            return gc
        return gmail_backend.GmailBackend("wren.fairbanks84@example.com", service=WorldGmail(self))


class WorldGmail(FakeGmail):
    """The Gmail stub over the World's mail, with its faults."""

    def __init__(self, world: World):
        self.world = world
        self.label_list = []
        self.attachment_data = {}
        self.scopes = {self.MODIFY}
        self.calls = []
        self.fail = {}
        self.broken = {}

    @property
    def messages_by_id(self):
        raw = self.world.gmail_raw()
        for mid in self.world.fail_ids:
            raw.pop(mid, None)
        return raw

    def _call(self, name, kw, fn):
        w = self.world

        def refuse(reason):
            def answer():
                raise http_error(400, reason)
            return answer
        if name == "messages.get" and kw.get("id") in w.fail_ids:
            fn = refuse("badRequest")
        elif name == "threads.get" and kw.get("id") in w.conv_fail:
            fn = refuse("failedPrecondition")
        elif name == "messages.list" and w.index_fault == "fail":
            fn = refuse("failedPrecondition")
        elif name == "labels.get" and w.index_fault == "short":
            def fn():
                return {"id": kw["id"], "messagesTotal": len(w.inbox()) + 1}
        return super()._call(name, kw, fn)


# ── Three ledgers, one per way ────────────────────────────────────────

class Way:
    """One copy of the ledger and its own EA tree and owner directory, read
    one way. `active()` points every module at it."""

    def __init__(self, root: Path, name: str, mode: str, monkeypatch):
        self.name, self.mode, self.mp = name, mode, monkeypatch
        self.root = root / name
        self.ea = self.root / "ea"
        (self.ea / "state").mkdir(parents=True)
        (self.ea / "config").mkdir(parents=True)
        self.private = self.root / "private"
        self.private.mkdir(mode=0o700)
        self.db = self.root / "ledger.db"
        self.full_every = 0        # listing: a full pass every N ticks (0: never)
        self.tick = 0
        self.requests = 0
        self.runs: list[dict] = []

    @contextlib.contextmanager
    def active(self):
        saved = (os.environ.get("EA_DIR"), os.environ.get("EA_PRIVATE_DIR"), ledger_mod.DB_PATH)
        os.environ["EA_DIR"] = str(self.ea)
        os.environ["EA_PRIVATE_DIR"] = str(self.private)
        ledger_mod.DB_PATH = self.db
        try:
            yield self
        finally:
            for key, val in (("EA_DIR", saved[0]), ("EA_PRIVATE_DIR", saved[1])):
                if val is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = val
            ledger_mod.DB_PATH = saved[2]

    def run(self, world: World) -> dict:
        with self.active():
            self.mp.setattr(ledger_sync, "reads_mode", lambda: self.mode)
            self.mp.setattr(ledger_sync, "_full_pass_due",
                            lambda now=None: bool(self.full_every) and self.tick % self.full_every == 0)
            ledger_sync._GRAPH = world.client()
            ledger_sync._SENT_FOLDER.clear()
            ledger_sync._REQUESTS[0] = 0
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                ledger_sync.cmd_check(None)
            ledger_sync._GRAPH = None
        out = json.loads(buf.getvalue().strip().splitlines()[-1])
        self.requests += ledger_sync._REQUESTS[0] if out.get("checked") is not None else 0
        self.runs.append(out)
        self.tick += 1
        return out

    def sql(self, query: str, args=()) -> list:
        con = sqlite3.connect(self.db)
        try:
            return con.execute(query, args).fetchall()
        finally:
            con.close()

    def record(self) -> dict:
        with self.active():
            return ledger_sync.load_record()


_CLOCK = re.compile(r"\d{4}-\d\d-\d\d(?:[T ]\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:?\d\d)?)?")


def _state(way: Way) -> list:
    """The rows as the sync and the policy left them, clock values out."""
    return [(i, s, mid, _CLOCK.sub("<ts>", meta or "")) for i, s, mid, meta in way.sql(
        "SELECT id, status, source_message_id, metadata FROM ledger ORDER BY id")]


def _events(way: Way) -> list:
    return way.sql("SELECT entry_id, kind, signal, actor FROM ledger_events "
                   "WHERE kind IN ('close', 'propose', 'reopen', 'reject', 'confirm') ORDER BY seq")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger_sync, "_load_env", lambda: None)
    monkeypatch.setattr(ledger_sync, "AUTONOMY_FILE", tmp_path / "no-tiers.json")
    monkeypatch.setattr(retry_policy, "TICK_BACKOFF_FILE", tmp_path / "tick-backoff.json")
    monkeypatch.setattr(gmail_backend, "_sleep", lambda s: None)
    monkeypatch.setattr(ledger_sync, "_GRAPH", None)
    # The owner's side on any machine: a host whose own home would hold the
    # EA tree (one account, no install) reads as the resident otherwise.
    monkeypatch.setattr(ledger_sync._owner_trust, "hosts_ea_tree", lambda: False)
    return tmp_path


def _ways(root, monkeypatch, *modes) -> list[Way]:
    return [Way(root, mode, mode, monkeypatch) for mode in modes]


def _wire(world: World, ways: list[Way], monkeypatch) -> None:
    world.paths = ways
    monkeypatch.setattr(gc, "graph_get", world.graph_get)
    monkeypatch.setattr(ea_moves, "_now", world.stamp)


def add_row(ways, entry_id: str, *, msg_id: str, conv: str, created: str, kind: str = "") -> None:
    kind = kind or ("response_needed" if ledger_mod.is_detector_row(entry_id) else
                    "task" if entry_id.startswith(("task-", "kept-")) else "follow_up")
    for way in ways:
        with way.active():
            db = ledger_mod._get_db()
            db.execute(
                """INSERT INTO ledger (id, type, status, description, source_message_id,
                       conversation_id, date_identified, last_action, notes, metadata,
                       created_at, updated_at)
                   VALUES (?, ?, 'open', ?, ?, ?, ?, '', '', '{}', ?, ?)""",
                (entry_id, kind, f"made-up row {entry_id}", msg_id, conv, created, created, created))
            db.commit()
            db.close()


def close_elsewhere(ways, entry_id: str) -> None:
    """Another closer (the scrubber, the owner's word) closed the row."""
    for way in ways:
        with way.active():
            db = ledger_mod._get_db()
            db.execute("UPDATE ledger SET status = 'completed' WHERE id = ?", (entry_id,))
            db.commit()
            db.close()


def reopen(ways, entry_id: str) -> None:
    """The owner reopened a row: ledger.patch's own reopen, so a close the
    sync made on an archive leaves archive_not_evidence."""
    for way in ways:
        with way.active():
            ledger_mod.patch(entry_id, {"status": "open"}, actor="cli:owner", verb="update",
                             note="still open")


def answer_proposal(ways, entry_id: str, yes: bool) -> None:
    """The owner's Close or Still open on a "Looks done?" card."""
    import closure
    for way in ways:
        with way.active():
            db = ledger_mod._get_db()
            if yes:
                closure.confirm(db, entry_id, actor="user")
            else:
                closure.reject(db, entry_id, actor="user")
            db.commit()
            db.close()


# ── The plan, row by row ──────────────────────────────────────────────

def _index(ids=(), convs=None, *, total=None, folder="FOLDER-INBOX", requests_made=2):
    convs = list(convs) if convs is not None else [f"conv-{i}" for i in ids]
    msgs = [{"id": i, "conversationId": c} for i, c in zip(ids, convs)]
    return ledger_sync.InboxIndex({"id": folder, "total": len(msgs) if total is None else total,
                                   "messages": msgs, "requests": requests_made})


def _row(entry_id, msg_id="M1", conv="conv-X", meta=None):
    return (entry_id, "desc", msg_id, "", conv, "2026-01-05T08:00:00Z", json.dumps(meta or {}))


def test_a_row_whose_id_is_in_the_inbox_is_listed():
    idx = _index(["M1"])
    assert ledger_sync.plan_row(_row("response-a"), idx) == ledger_sync.LISTED
    assert ledger_sync.plan_row(_row("work-followup-1"), idx) == ledger_sync.LISTED


def test_a_row_whose_thread_has_mail_in_the_inbox_is_read():
    """Only its own read tells a moved id still in the inbox (a woken
    snooze, healed) from its mail archived beside a newer one."""
    idx = _index(["OTHER"], ["conv-X"])
    for entry in ("response-a", "task-AbCdEfGhIjKl", "work-followup-1"):
        assert ledger_sync.plan_row(_row(entry), idx) == ledger_sync.READ, entry


@pytest.mark.parametrize("entry,meta,step", [
    ("work-followup-1", {}, "skip"),                                        # held whatever
    ("work-followup-1", {"inbox_seen": True}, "skip"),
    ("response-a", {"archive_not_evidence": "reopened"}, "skip"),           # predated forever
    ("task-AbCdEfGhIjKl", {"archived_before_row": "2026-01-01T00:00:00Z"}, "skip"),
    ("task-AbCdEfGhIjKl", {"archived_before_row": "x", "inbox_seen": True}, "read"),
    ("response-a", {"inbox_seen": True}, "read"),                          # an archive closes
    ("response-a", {}, "read"),                                            # the timing is read
    ("task-AbCdEfGhIjKl", {}, "read"),                                     # a reply may close
    ("kept-AbCdEfGhIjKl", {"inbox_seen": True}, "read"),
])
def test_a_row_out_of_the_inbox_is_skipped_only_when_no_answer_can_change_it(entry, meta, step):
    assert ledger_sync.plan_row(_row(entry, meta=meta), _index(["ELSE"], ["conv-ELSE"])) == step


def test_a_row_with_no_thread_or_an_id_that_is_not_plain():
    idx = _index(["ELSE"])
    assert ledger_sync.plan_row(_row("work-followup-1", conv=""), idx) == ledger_sync.SKIP
    assert ledger_sync.plan_row(_row("response-a", conv=""), idx) == ledger_sync.READ
    assert ledger_sync.plan_row(_row("response-a", msg_id="../x"), idx) == ledger_sync.READ


@pytest.mark.parametrize("raw,why", [
    (None, "not a record"),
    ({"id": "", "total": 0, "messages": []}, "no inbox folder"),
    ({"id": "F", "total": None, "messages": []}, "no count"),
    ({"id": "F", "total": True, "messages": [{"id": "A"}]}, "no count"),
    ({"id": "F", "total": 2, "messages": [{"id": "A"}]}, "folder counts 2"),
    ({"id": "F", "total": 2, "messages": [{"id": "A"}, {"id": "A"}]}, "twice"),
    ({"id": "F", "total": 1, "messages": [{"id": "a/../b"}]}, "not a plain"),
    ({"id": "F", "total": 1, "messages": "A"}, "no message list"),
])
def test_a_listing_that_is_not_whole_is_not_used(raw, why):
    idx = ledger_sync.InboxIndex(raw)
    assert not idx.usable and why in idx.note
    assert ledger_sync.plan_row(_row("work-followup-1"), idx) == ledger_sync.READ


def test_a_whole_listing_is_used():
    idx = ledger_sync.InboxIndex({"id": "F", "total": 2, "requests": 2, "messages": [
        {"id": "A", "conversationId": "c1"}, {"id": "B", "conversationId": ""}]})
    assert idx.usable and idx.ids == {"A", "B"} and idx.conversations == {"c1"}


# ── One run ───────────────────────────────────────────────────────────

def _quiet_world(env, monkeypatch, flavor="outlook", *modes):
    ask_once(monkeypatch, ledger_sync._owner_trust)
    world = World(flavor)
    ways = _ways(env, monkeypatch, *(modes or ("per-row",)))
    _wire(world, ways, monkeypatch)
    created = world.stamp()
    world.now += timedelta(hours=1)
    inbox = world.deliver()
    add_row(ways, "response-in1", msg_id=world.mid(inbox), conv=inbox.conv, created=created)
    old = world.deliver(folder="archive")
    add_row(ways, "work-followup-1", msg_id=world.mid(old), conv=old.conv, created=created)
    gone = world.deliver(folder="archive")
    add_row(ways, "work-followup-2", msg_id="AAMkGONE-v1", conv="", created=created)
    world.delete(gone)
    world.now += timedelta(hours=1)
    return world, ways


def _calls(monkeypatch, world):
    seen = []
    real = world.graph_get

    def rec(endpoint, params=None, *a, **kw):
        seen.append((endpoint.split("?")[0], dict(params or {})))
        return real(endpoint, params, *a, **kw)
    monkeypatch.setattr(gc, "graph_get", rec)
    return seen


def test_a_listing_run_asks_the_inbox_once_and_reads_no_row_it_can_answer(env, monkeypatch):
    world, (way,) = _quiet_world(env, monkeypatch, "outlook", "listing")
    seen = _calls(monkeypatch, world)
    out = way.run(world)
    assert seen == [("/me/mailFolders/inbox", {"$select": "id,totalItemCount"}),
                    ("/me/mailFolders/inbox/messages",
                     {"$select": "id,conversationId", "$top": gc.INBOX_INDEX_PAGE})]
    assert out["reads"] == {"mode": "listing", "requests": 2, "listed": 1, "not_read": 2}
    assert out["checked"] == 1 and out["closed"] == 0


def test_a_per_row_run_reads_every_row(env, monkeypatch):
    world, (way,) = _quiet_world(env, monkeypatch, "outlook", "per-row")
    seen = _calls(monkeypatch, world)
    out = way.run(world)
    assert [p for p, _ in seen] == ["/me/mailFolders/inbox", "/me/messages/" + world.mid(world.inbox()[0]),
                                    "/me/messages/AAMk0000002-v1", "/me/messages/AAMkGONE-v1"]
    assert "reads" not in out and out["checked"] == 3 and out["held_ea_rows"] == 1
    assert out["unresolved"] == 1


def test_shadow_decides_as_per_row_does_and_then_lists_the_inbox_once(env, monkeypatch):
    world, (old, shadow) = _quiet_world(env, monkeypatch, "outlook", "per-row", "shadow")
    out_old = old.run(world)
    seen = _calls(monkeypatch, world)
    out = shadow.run(world)
    assert [p for p, _ in seen][-2:] == ["/me/mailFolders/inbox", "/me/mailFolders/inbox/messages"]
    assert {k: v for k, v in out.items() if k != "reads"} == out_old
    assert _state(old) == _state(shadow)
    assert out["reads"]["compared"] == {"listing_requests": 2, "disagreed": 0, "disagreements": []}
    day = shadow.record()["days"]
    (counts,) = day.values()
    assert counts["runs"] == 1 and counts["compared"] == 1 and counts["listed"] == 1
    assert counts["skipped"] == 2 and counts["disagreed"] == 0
    assert counts["cmp_per_row"] == 4 and counts["cmp_listing"] == 2


def test_shadow_counts_a_row_the_listing_answers_wrongly(env, monkeypatch):
    """A listing that names an id its own read finds archived (a listing
    from before the move) is a disagreement, by row id."""
    world, (shadow,) = _quiet_world(env, monkeypatch, "outlook", "shadow")
    real = world.graph_get
    inbox_mail = world.inbox()[0]
    listed = world.mid(inbox_mail)

    def stale(endpoint, params=None, *a, **kw):
        if endpoint == "/me/mailFolders/inbox/messages":
            return {"value": [{"id": listed, "conversationId": inbox_mail.conv}]}
        if endpoint == "/me/mailFolders/inbox" and "totalItemCount" in (params or {}).get("$select", ""):
            return {"id": INBOX_ID, "totalItemCount": 1}
        return real(endpoint, params, *a, **kw)
    monkeypatch.setattr(gc, "graph_get", stale)
    world.move(inbox_mail, "snoozed")            # Outlook gives it a new id
    world.move(inbox_mail, "inbox")
    world.move(inbox_mail, "archive")
    out = shadow.run(world)
    assert out["reads"]["compared"]["disagreed"] == 1
    (d,) = out["reads"]["compared"]["disagreements"]
    assert d["row"] == "response-in1" and d["kind"].startswith("listed in the inbox")
    rec = shadow.record()
    assert [r["row"] for r in rec["recent"]] == ["response-in1"]
    assert next(iter(rec["days"].values()))["disagreed"] == 1


@pytest.mark.parametrize("fault", ["short", "fail"])
def test_a_listing_that_cannot_be_used_makes_the_run_read_every_row(env, monkeypatch, fault):
    world, (old, listing) = _quiet_world(env, monkeypatch, "outlook", "per-row", "listing")
    world.index_fault = fault
    out_old = old.run(world)
    out = listing.run(world)
    assert out["checked"] == out_old["checked"] == 3
    assert _state(old) == _state(listing)
    assert out["reads"]["compared"] == {"listing": out["reads"]["compared"]["listing"]}
    (counts,) = listing.record()["days"].values()
    assert counts["unusable"] == 1 and counts["compared"] == 0


def test_a_throttled_listing_starts_the_backoff_as_a_throttled_folder_read_does(env, monkeypatch):
    world, (way,) = _quiet_world(env, monkeypatch, "outlook", "listing")

    def throttled(endpoint, params=None, *a, **kw):
        raise _http_error(429)
    monkeypatch.setattr(gc, "graph_get", throttled)
    out = way.run(world)
    assert out["error"].startswith("Could not list the inbox") and "next 3 checks" in out["backoff"]
    assert retry_policy.TickBackoff(ledger_sync.BACKOFF_JOB).pending() == 3


def test_a_throttled_shadow_listing_never_makes_the_next_checks_skip(env, monkeypatch):
    world, (way,) = _quiet_world(env, monkeypatch, "outlook", "shadow")
    real = world.graph_get

    def throttled(endpoint, params=None, *a, **kw):
        if endpoint == "/me/mailFolders/inbox/messages":
            raise _http_error(429)
        return real(endpoint, params, *a, **kw)
    monkeypatch.setattr(gc, "graph_get", throttled)
    out = way.run(world)
    assert "backoff" not in out and out["checked"] == 3
    assert retry_policy.TickBackoff(ledger_sync.BACKOFF_JOB).pending() == 0


def test_the_full_pass_comes_once_a_day(env, monkeypatch):
    way = Way(env, "w", "listing", monkeypatch)
    with way.active():
        assert ledger_sync._full_pass_due() is True          # no record yet
        now = datetime(2026, 1, 6, 12, 0, tzinfo=timezone.utc)
        ledger_sync._record_run({"at": _iso(now - timedelta(hours=23)), "day": "2026-01-06",
                                 "runs": 1, "full": True})
        assert ledger_sync._full_pass_due(now) is False
        assert ledger_sync._full_pass_due(now + timedelta(hours=1)) is True
        ledger_sync._record_run({"at": _iso(now + timedelta(days=3)), "day": "2026-01-09",
                                 "runs": 1, "full": True})
        assert ledger_sync._full_pass_due(now) is True        # a stamp from the future


def test_a_due_full_pass_reads_every_row_and_compares(env, monkeypatch):
    world, (way,) = _quiet_world(env, monkeypatch, "outlook", "listing")
    way.full_every = 1
    out = way.run(world)
    assert out["checked"] == 3 and out["reads"]["compared"]["disagreed"] == 0


def test_the_setting_is_the_owners_and_defaults_to_shadow(env, monkeypatch):
    way = Way(env, "w", "unused", monkeypatch)
    with way.active():
        assert ledger_sync.reads_mode() == "shadow"
        ledger_sync.set_reads_mode("listing")
        assert ledger_sync.reads_mode() == "listing"
        assert json.loads((way.private / "ledger-sync.json").read_text())["reads"] == "listing"
        with pytest.raises(ValueError):
            ledger_sync.set_reads_mode("fast")
        (way.private / "ledger-sync.json").write_text('{"reads": "fast"}')
        assert ledger_sync.reads_mode() == "shadow"
        os.chmod(way.private / "ledger-sync.json", 0o666)          # a file anyone could have written
        assert ledger_sync.reads_mode() == "shadow"
        os.chmod(way.private, 0o777)                               # a directory that is not the owner's
        assert ledger_sync.reads_mode() == "per-row"
        with pytest.raises(PermissionError):
            ledger_sync.set_reads_mode("listing")
        os.chmod(way.private, 0o700)


def test_the_resident_reads_per_row_and_keeps_no_record(env, monkeypatch):
    way = Way(env, "w", "unused", monkeypatch)
    with way.active():
        monkeypatch.setattr(ledger_sync._owner_trust, "hosts_ea_tree", lambda: True)
        assert ledger_sync.reads_mode() == "per-row"
        ledger_sync._record_run({"at": "2026-01-06T00:00:00Z", "day": "2026-01-06", "runs": 1})
        assert not (way.private / ledger_sync.RECORD_FILE).exists()


def test_the_record_keeps_its_days_and_sums_a_week(env, monkeypatch):
    way = Way(env, "w", "unused", monkeypatch)
    with way.active():
        monkeypatch.setattr(ledger_sync, "RECORD_DAYS", 3)
        for d in range(1, 6):
            ledger_sync._record_run({"at": f"2026-01-0{d}T12:00:00Z", "day": f"2026-01-0{d}",
                                     "runs": 2, "compared": 2, "disagreed": d % 2,
                                     "disagreements": [{"row": f"response-{d}", "kind": "k"}] * (d % 2)})
        rec = ledger_sync.load_record()
        assert sorted(rec["days"]) == ["2026-01-03", "2026-01-04", "2026-01-05"]
        monkeypatch.setattr(ledger_sync, "_zone", lambda: timezone.utc)
        week = ledger_sync.week_counts(date(2026, 1, 3), date(2026, 1, 5))
        assert week["runs"] == 4 and week["disagreed"] == 1 and week["rows_disagreed"] == 1


def test_gmail_reads_the_label_count_and_one_listing(env, monkeypatch):
    world, (way,) = _quiet_world(env, monkeypatch, "gmail", "listing")
    svc = WorldGmail(world)
    monkeypatch.setattr(World, "client", lambda self: gmail_backend.GmailBackend(
        "wren.fairbanks84@example.com", service=svc))
    out = way.run(world)
    assert [c["call"] for c in svc.calls] == ["labels.get", "messages.list"]
    assert svc.calls[1]["labelIds"] == ["INBOX"] and svc.calls[1]["includeSpamTrash"] is True
    assert out["reads"]["listed"] == 1 and out["reads"]["not_read"] == 2


# ── The recorded replay ───────────────────────────────────────────────

class Timeline:
    """A seeded week (or more) of what a mailbox does, at about the rates of
    the owner's install over six weeks of ledger_sync logs: new rows a
    day, the owner's archives (one in ten a tidy-up he reopens next day),
    replies, the EA's snoozes and wakes, unarchives, deletions, thread
    touches and a mailbox-wide one a week, rows other closers close, and the
    faults."""

    def __init__(self, world: World, ways: list[Way], seed: int):
        self.w, self.ways, self.rng = world, ways, random.Random(seed)
        self.rows: dict[str, dict] = {}      # id -> {"mail", "kind", "open"}
        self.wakes: list = []
        self.reopen_at: dict = {}
        self.answer_at: dict = {}
        self.answered: set = set()
        self.tidy: set = set()
        self.n = 0

    def chance(self, per_day: float) -> bool:
        return self.rng.random() < per_day / TICKS_A_DAY

    def _new(self, entry_id: str, mail: Mail, *, conv=True, created=None) -> None:
        add_row(self.ways, entry_id, msg_id=self.w.mid(mail), conv=mail.conv if conv else "",
                created=created or self.w.stamp())
        self.rows[entry_id] = {"mail": mail, "open": True}

    def _open(self, pred=lambda eid, r: True) -> list:
        return [eid for eid, r in self.rows.items() if r["open"] and pred(eid, r)]

    def seed_rows(self) -> None:
        """The live map's mix: rows in the inbox, intake rows whose mail left
        before them, threads gone, work rows held, rows with no thread."""
        w = self.w
        for _ in range(5):
            m = w.deliver()
            self._new(f"response-{m.key}", m)
        for _ in range(6):
            m = w.deliver()
            self._new(f"task-{m.conv[-12:]}", m)
        for _ in range(4):
            m = w.deliver(folder="archive")
            w.now += timedelta(minutes=10)
            self._new(f"kept-{m.conv[-12:]}", m)
        for _ in range(2):
            m = w.deliver(folder="archive")
            self._new(f"task-{m.conv[-12:]}", m)
            w.delete(m)
        for i in range(5):
            m = w.deliver(folder="archive")
            self._new(f"work-followup-{i}", m)
        for i in range(2):
            m = w.deliver(folder="archive")
            self._new(f"work-noconv-{i}", m, conv=False)
            w.move(m, "archive")
        m = w.deliver(folder="archive")
        self._new("work-badid-0", m)
        w.fail_ids.add(w.mid(m))

    def step(self) -> None:
        w, rng = self.w, self.rng
        w.index_fault = "short" if rng.random() < 0.01 else "fail" if rng.random() < 0.005 else ""
        w.conv_fail = ({rng.choice(list(self.rows.values()))["mail"].conv}
                       if self.rows and rng.random() < 0.01 else set())
        if self.chance(5):
            m = w.deliver()
            self._new(f"response-{m.key}", m)
            if self.chance(48):
                self._new(f"priority-{m.key}", m)
        if self.chance(2):
            m = w.deliver()
            self._new(f"task-{m.conv[-12:]}", m)
        if self.chance(1):
            m = w.deliver(folder="archive")
            w.now += timedelta(seconds=1)
            self._new(f"kept-{m.conv[-12:]}", m, created=_iso(w.now + timedelta(minutes=10)))
        if self.chance(4) and w.mail:
            m = w.mail[rng.choice(list(w.mail))]
            self.n += 1
            self._new(f"work-linked-{self.n}", m, conv=rng.random() > 0.2)
        if self.chance(4.5):
            heard = self._open(lambda eid, r: ledger_sync.archive_heard(eid)
                               and r["mail"].key in w.mail and r["mail"].folder == "inbox")
            if heard:
                eid = rng.choice(heard)
                w.move(self.rows[eid]["mail"], "archive")
                if rng.random() < 0.1:
                    self.tidy.add(eid)
        if self.chance(1):
            work = self._open(lambda eid, r: not ledger_sync.archive_heard(eid)
                              and r["mail"].key in w.mail and r["mail"].folder == "inbox")
            if work:
                w.move(self.rows[rng.choice(work)]["mail"], "archive")
        if self.chance(2):
            tasks = self._open(lambda eid, r: eid.startswith(("task-", "kept-")))
            if tasks:
                w.reply(self.rows[rng.choice(tasks)]["mail"].conv)
        if self.chance(0.5):
            box = [m for m in w.inbox()]
            if box:
                m = rng.choice(box)
                w.move(m, "snoozed", ea=True)
                self.wakes.append((w.now + timedelta(hours=rng.randint(12, 60)), m))
        for when, m in list(self.wakes):
            if when <= w.now:
                self.wakes.remove((when, m))
                if m.key in w.mail and m.folder == "snoozed":
                    w.move(m, "inbox", ea=True)
        if self.chance(0.3):
            out = [m for m in w.mail.values() if m.folder == "archive"]
            if out:
                w.move(rng.choice(out), "inbox")
        if self.chance(0.3):
            out = [m for m in w.mail.values() if m.folder == "archive"]
            if out:
                w.delete(rng.choice(out))
        if self.chance(1) and w.mail:
            w.touch(w.mail[rng.choice(list(w.mail))].conv)
        if self.chance(1 / 7):
            w.touch()
        if self.chance(7):
            opened = self._open()
            if opened:
                eid = rng.choice(opened)
                close_elsewhere(self.ways, eid)
                self.rows[eid]["open"] = False

    def after(self, way: Way) -> None:
        """Rows the sync closed leave the timeline's open set; a tidy archive
        it closed is reopened by the owner a day later; a proposal it made
        is answered a day later, Close or, for a tidy archive, Still open."""
        status = dict(way.sql("SELECT id, status FROM ledger"))
        for eid, r in self.rows.items():
            if r["open"] and status.get(eid) not in ledger_mod.OPEN_STATUSES:
                r["open"] = False
                if eid in self.tidy:
                    self.reopen_at[eid] = self.w.now + timedelta(days=1)
        for (eid,) in way.sql("SELECT DISTINCT entry_id FROM ledger_events "
                              "WHERE kind = 'propose' AND actor = 'ledger_sync'"):
            if eid not in self.answered and eid not in self.answer_at and self.rows[eid]["open"]:
                self.answer_at[eid] = self.w.now + timedelta(days=1)
        for eid, when in list(self.answer_at.items()):
            if when <= self.w.now:
                del self.answer_at[eid]
                self.answered.add(eid)
                if self.rows[eid]["open"]:
                    answer_proposal(self.ways, eid, eid not in self.tidy)
        for eid, when in list(self.reopen_at.items()):
            if when <= self.w.now:
                del self.reopen_at[eid]
                reopen(self.ways, eid)
                self.rows[eid]["open"] = True


def replay(env, monkeypatch, flavor: str, *, days: int, seed: int) -> dict:
    """Run the timeline through the three ways, comparing after each tick.
    Returns the per-way totals."""
    ask_once(monkeypatch, ledger_sync._owner_trust)
    world = World(flavor)
    ways = _ways(env, monkeypatch, "per-row", "listing", "shadow")
    old, listing, shadow = ways
    listing.full_every = TICKS_A_DAY
    _wire(world, ways, monkeypatch)
    tl = Timeline(world, ways, seed)
    tl.seed_rows()
    for tick in range(days * TICKS_A_DAY):
        tl.step()
        for way in ways:
            way.run(world)
        want_rows, want_events = _state(old), _events(old)
        for way in (listing, shadow):
            assert _state(way) == want_rows, (flavor, seed, tick, way.name)
            assert _events(way) == want_events, (flavor, seed, tick, way.name)
        tl.after(old)
        world.now += TICK
    out = {}
    for way in ways:
        ev = _events(way)
        rec = way.record()
        out[way.name] = {
            "requests": way.requests,
            "closes": sum(1 for e in ev if e[1] == "close" and e[3] == "ledger_sync"),
            "proposals": sum(1 for e in ev if e[1] == "propose" and e[3] == "ledger_sync"),
            "reopens": sum(1 for e in ev if e[1] == "reopen"),
            "compared": sum(d.get("compared", 0) for d in rec["days"].values()),
            "disagreed": sum(d.get("disagreed", 0) for d in rec["days"].values()),
            "unusable": sum(d.get("unusable", 0) for d in rec["days"].values()),
        }
    return out


@pytest.mark.parametrize("flavor", ["outlook", "gmail"])
def test_a_recorded_week_leaves_every_row_as_the_per_row_way_leaves_it(env, monkeypatch, flavor):
    weeks = float(os.environ.get("LEDGER_SYNC_REPLAY_WEEKS") or 0)
    days = int(weeks * 7) if weeks else 4
    seeds = [int(s) for s in (os.environ.get("LEDGER_SYNC_REPLAY_SEEDS") or "7").split(",")]
    for seed in seeds:
        got = replay(env / f"{flavor}-{seed}", monkeypatch, flavor, days=days, seed=seed)
        old, listing, shadow = got["per-row"], got["listing"], got["shadow"]
        for key in ("closes", "proposals", "reopens"):
            assert old[key] == listing[key] == shadow[key], (key, got)
        assert old["closes"] + old["proposals"] > 0 and old["reopens"] > 0, got
        assert shadow["disagreed"] == 0 and listing["disagreed"] == 0, got
        assert shadow["compared"] > 0 and listing["compared"] >= days // 2, got
        assert listing["requests"] < old["requests"] / 2, got
        if weeks:
            print(f"\n{flavor} seed {seed}, {days} days: {json.dumps(got)}")
