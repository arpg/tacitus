"""The mail ids beside a ledger row (preprocessor/thread_keys.py, the
`thread_keys` table of the ledger database; docs/macos-native-accounts.md,
"The row key"). Made-up mail; no call leaves the machine.

  1. lodge notes a pending line with no mail read, and a ledger without the
     table, or a failed write, still lodges the row.
  2. fill records what the provider said and what the sender wrote, through
     the Outlook client's own request and the Gmail backend's.
  3. A provider that fails, forgets the message or answers for another id
     never stops the run and never binds a line.
  4. The migration is additive and can run again on a ledger with lines.
  5. compare prints counts only, and a Message-ID two messages share joins
     nothing.
  6. Nothing else reads the table, and no deploy step runs the backfill.
  7. A line holds no sender from the read and, for a message kept on the
     machine, no RFC id; a provider that cannot answer ends the run within
     its time and counts against no line.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import tempfile
from pathlib import Path

import pytest

os.environ["EA_DIR"] = tempfile.mkdtemp(prefix="ea-test-thread-keys-")

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "tests"))

import ledger  # noqa: E402
import thread_keys as tk  # noqa: E402

NOW = "2026-03-02T10:00:00Z"
ASKER = "nell.harrow7@example.org"


def _schema(path: Path, *, table: bool = True) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.executescript(ledger.SCHEMA)
    for m in ledger.MIGRATIONS:
        if not table and m in ledger.THREAD_KEYS_SCHEMA:
            continue
        try:
            conn.execute(m)
        except sqlite3.OperationalError:
            pass
    conn.commit()
    return conn


@pytest.fixture
def led(tmp_path, monkeypatch):
    path = tmp_path / "state" / "obligations-ledger.db"
    path.parent.mkdir()
    _schema(path).close()
    monkeypatch.setattr(ledger, "DB_PATH", path)
    monkeypatch.setattr(ledger, "_is_owner", lambda: False)
    monkeypatch.setattr(ledger, "_row_written", lambda rid, created: None)
    monkeypatch.setattr(ledger, "_derive_conversation_id", lambda mid: "")
    monkeypatch.delenv("EA_PLUGIN_NAME", raising=False)
    monkeypatch.delenv("EA_ROOM_PROJECT", raising=False)
    return path


SKIPS = dict(ledger.INTAKE_SKIPS, conversation="the test hands over the id", people="not under test",
             owner_decisions="not under test")


def _lodge(rid, mid, conv, **kw):
    out = ledger.lodge({"id": rid, "type": "task", "status": "open", "description": "Send the form",
                        "from_email": ASKER, "source_message_id": mid, "conversation_id": conv, **kw},
                       by="detector:test", verb="intake", skip=SKIPS)
    assert out["added"], out
    return out


def _lines(path) -> list[dict]:
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM thread_keys ORDER BY entry_id, message_id")]
    finally:
        conn.close()


def _msg(mid, conv, rfc, *, refs="", reply_to="", folder="inbox-folder", frm=ASKER):
    headers = [{"name": "Message-ID", "value": f"<{rfc}>"}] if rfc else []
    if refs:
        headers.append({"name": "References", "value": refs})
    if reply_to:
        headers.append({"name": "In-Reply-To", "value": reply_to})
    return {"id": mid, "conversationId": conv, "parentFolderId": folder,
            "from": {"emailAddress": {"address": frm, "name": "Nell Harrow"}},
            "receivedDateTime": "2026-03-01T09:00:00Z",
            "internetMessageId": f"<{rfc}>" if rfc else "", "internetMessageHeaders": headers}


class Client:
    """A mail client with the one function fill calls."""

    def __init__(self, messages=None, fail=None):
        self.messages = messages or {}
        self.fail = fail or {}
        self.asked = []

    def get_message_fields(self, message_id, fields):
        self.asked.append((message_id, tuple(fields)))
        if message_id in self.fail:
            raise self.fail[message_id]
        return self.messages[message_id]


class Gone(Exception):
    class response:
        status_code = 404


# ── 1. lodge ──────────────────────────────────────────────────────────

def test_lodge_notes_a_pending_line_and_reads_no_mail(led, monkeypatch):
    monkeypatch.setattr(ledger, "_graph_cli", lambda *a: pytest.fail("lodge read mail"))
    _lodge("task-aaa", "msg-aaa", "conv-aaa")
    assert _lines(led) == [{
        "entry_id": "task-aaa", "message_id": "msg-aaa", "provider": "", "account": "",
        "thread_id": "conv-aaa", "mailbox": "", "rfc_message_id": "", "rfc_root_id": "",
        "rfc_references": "[]", "from_email": ASKER, "message_date": "", "state": "pending",
        "via": "lodge", "tries": 0, "noted_at": _lines(led)[0]["noted_at"], "recorded_at": None}]


def test_a_row_from_no_mail_gets_no_line(led):
    out = ledger.lodge({"id": "task-nomail", "type": "task", "status": "open",
                        "description": "Book the room", "deadline": "2026-04-01"},
                       by="owner", skip=SKIPS)
    assert out["added"]
    assert _lines(led) == []


def test_a_gmail_row_is_marked_for_its_own_reader(led):
    ledger.lodge({"id": "task-g", "type": "task", "status": "open", "description": "Reply",
                  "source_message_id": "18c0ffee18c0ffee", "gmail_thread_id": "18c0ffee00000001"},
                 by="detector:test", skip=SKIPS)
    (line,) = _lines(led)
    assert (line["provider"], line["thread_id"]) == ("gmail", "18c0ffee00000001")


def test_a_ledger_without_the_table_still_lodges_the_row(tmp_path):
    path = tmp_path / "old.db"
    conn = _schema(path, table=False)
    out = ledger.lodge({"id": "task-old", "type": "task", "status": "open", "description": "Reply",
                        "source_message_id": "msg-old", "conversation_id": "conv-old"},
                       by="detector:test", conn=conn, skip=SKIPS)
    conn.commit()
    assert out["added"]
    assert conn.execute("SELECT COUNT(*) FROM ledger WHERE id = 'task-old'").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM ledger_events WHERE entry_id = 'task-old'"
                        ).fetchone()[0] == 1 if _has(conn, "ledger_events") else True
    assert not _has(conn, "thread_keys")


def _has(conn, table) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone() is not None


def test_a_line_that_cannot_be_written_never_stops_the_row(tmp_path):
    path = tmp_path / "odd.db"
    conn = _schema(path, table=False)
    # A table of that name with other columns: the insert fails.
    conn.execute("CREATE TABLE thread_keys (something TEXT)")
    out = ledger.lodge({"id": "task-odd", "type": "task", "status": "open", "description": "Reply",
                        "source_message_id": "msg-odd", "conversation_id": "conv-odd"},
                       by="detector:test", conn=conn, skip=SKIPS)
    conn.commit()
    assert out["added"]
    assert conn.execute("SELECT status FROM ledger WHERE id = 'task-odd'").fetchone()[0] == "open"
    assert conn.execute("SELECT COUNT(*) FROM thread_keys").fetchone()[0] == 0


def test_the_step_can_be_left_out_by_name(led):
    ledger.lodge({"id": "task-skip", "type": "task", "status": "open", "description": "Reply",
                  "source_message_id": "msg-skip", "conversation_id": "conv-skip"},
                 by="detector:test", skip=dict(SKIPS, thread_keys="not wanted here"))
    assert _lines(led) == []


# ── 2. fill ───────────────────────────────────────────────────────────

def test_fill_records_the_provider_facts_and_the_rfc_ids(led):
    _lodge("task-aaa", "msg-aaa", "conv-aaa")
    client = Client({"msg-aaa": _msg(
        "msg-aaa", "conv-aaa", "c3@mail.example.org",
        refs="<c1@mail.example.org> <c2@mail.example.org>", reply_to="<c2@mail.example.org>")})
    got = tk.fill(client, provider="graph", account="", via="intake")
    assert (got["read"], got["recorded"], got["stopped"]) == (1, 1, "")
    assert client.asked == [("msg-aaa", tk.FIELDS)]
    (line,) = _lines(led)
    assert line["state"] == "recorded" and line["via"] == "intake"
    assert (line["provider"], line["mailbox"], line["thread_id"]) == ("graph", "inbox-folder", "conv-aaa")
    assert line["rfc_message_id"] == "c3@mail.example.org"
    assert line["rfc_root_id"] == "c1@mail.example.org"
    assert json.loads(line["rfc_references"]) == ["c1@mail.example.org", "c2@mail.example.org"]
    assert line["message_date"] == "2026-03-01T09:00:00Z" and line["recorded_at"]
    assert tk.usable(line) == ""
    # A second run reads nothing: the line is no longer pending.
    assert tk.fill(client, provider="graph", account="")["read"] == 0
    # The ledger row itself is as it was lodged.
    conn = sqlite3.connect(str(led))
    assert conn.execute("SELECT source_message_id, conversation_id FROM ledger").fetchone() == \
        ("msg-aaa", "conv-aaa")


def test_fill_through_the_outlook_client_asks_one_message_by_its_id(led, monkeypatch):
    import graph_client
    _lodge("task-out", "AAMkAD-out", "conv-out")
    seen = []

    def graph_get(endpoint, params=None, **kw):
        seen.append((endpoint, dict(params or {})))
        return _msg("AAMkAD-out", "conv-out", "o1@mail.example.net")
    monkeypatch.setattr(graph_client, "graph_get", graph_get)
    got = tk.fill(graph_client, provider="graph", account="")
    assert got["recorded"] == 1
    assert seen == [("/me/messages/AAMkAD-out", {"$select": ",".join(tk.FIELDS)})]
    (line,) = _lines(led)
    assert (line["rfc_message_id"], line["rfc_root_id"]) == ("o1@mail.example.net", "o1@mail.example.net")
    assert json.loads(line["rfc_references"]) == []


def test_fill_through_the_gmail_backend(led):
    import gmail_backend as gb
    from gmail_stub import FakeGmail, from_graph
    me = "rook.talbot@example.com"
    m = {"id": "18aa00000000beef", "conversationId": "18aa000000000001", "subject": "Form",
         "bodyPreview": "Please send it.", "from": {"emailAddress": {"address": ASKER, "name": "Nell"}},
         "toRecipients": [{"emailAddress": {"address": me, "name": "Rook"}}],
         "receivedDateTime": "2026-03-01T09:00:00Z", "sentDateTime": "2026-03-01T08:59:00Z"}
    svc = FakeGmail({m["id"]: from_graph(m, headers=[
        ("Message-ID", "<g2@mail.example.org>"), ("References", "<g1@mail.example.org>")])})
    _lodge("task-gm", m["id"], m["conversationId"])
    got = tk.fill(gb.GmailBackend(me, service=svc), provider="gmail", account=me)
    assert got["recorded"] == 1
    (line,) = _lines(led)
    assert (line["provider"], line["account"], line["mailbox"]) == ("gmail", me, "INBOX")
    assert (line["rfc_message_id"], line["rfc_root_id"]) == ("g2@mail.example.org", "g1@mail.example.org")
    assert line["from_email"] == ASKER


def test_the_root_is_read_as_the_native_backend_reads_it():
    import native_accounts as na
    for refs, reply in (("<r1@x.example> <r2@x.example>", "<r2@x.example>"), ("", "<p@x.example>"), ("", "")):
        msg = _msg("m", "c", "own@x.example", refs=refs, reply_to=reply)
        rec = {"message_id": "<own@x.example>", "headers": {"references": refs, "in-reply-to": reply}}
        assert tk.rfc_ids(msg)["root"] == na.thread_root(rec)


def test_a_long_chain_keeps_its_root_and_its_newest_ids():
    refs = " ".join(f"<n{i}@x.example>" for i in range(200))
    got = tk.rfc_ids(_msg("m", "c", "own@x.example", refs=refs))
    assert len(got["references"]) == tk.MAX_REFERENCES
    assert got["root"] == got["references"][0] == "n0@x.example"
    assert got["references"][-1] == "n199@x.example"


# ── 3. a provider that fails ──────────────────────────────────────────

def test_fill_is_bounded_and_takes_the_newest_lines_first(led, monkeypatch):
    stamps = iter(f"2026-03-02T10:00:{i:02d}Z" for i in range(60))
    monkeypatch.setattr(ledger, "_now", lambda: next(stamps))
    for i in range(6):
        _lodge(f"task-b{i}", f"msg-b{i}", f"conv-b{i}")
    client = Client({f"msg-b{i}": _msg(f"msg-b{i}", f"conv-b{i}", f"b{i}@x.example") for i in range(6)})
    got = tk.fill(client, limit=2, provider="graph", account="")
    assert got["read"] == 2 and len(client.asked) == 2
    assert {m for m, _ in client.asked} == {"msg-b5", "msg-b4"}
    assert sum(1 for ln in _lines(led) if ln["state"] == "pending") == 4


def test_fill_stops_when_its_time_is_spent(led):
    for i in range(3):
        _lodge(f"task-t{i}", f"msg-t{i}", f"conv-t{i}")
    client = Client({f"msg-t{i}": _msg(f"msg-t{i}", f"conv-t{i}", f"t{i}@x.example") for i in range(3)})
    ticks = iter([0.0, 0.0, 99.0, 99.0, 99.0])
    got = tk.fill(client, provider="graph", account="", seconds=5, clock=lambda: next(ticks))
    assert got["read"] == 1 and got["stopped"] == "time"


def test_a_message_the_provider_no_longer_has_is_gone(led):
    _lodge("task-gone", "msg-gone", "conv-gone")
    got = tk.fill(Client(fail={"msg-gone": Gone()}), provider="graph", account="")
    assert got["gone"] == 1
    assert _lines(led)[0]["state"] == "gone" and _lines(led)[0]["rfc_message_id"] == ""


def test_a_failing_provider_is_tried_three_times_then_left(led):
    _lodge("task-err", "msg-err", "conv-err")
    client = Client(fail={"msg-err": RuntimeError("the service timed out")})
    for want in ("pending", "pending", "failed"):
        tk.fill(client, provider="graph", account="")
        assert _lines(led)[0]["state"] == want
    assert _lines(led)[0]["tries"] == 3
    assert tk.fill(client, provider="graph", account="")["read"] == 0


def test_a_process_that_reads_no_mail_changes_nothing(led):
    _lodge("task-res", "msg-res", "conv-res")
    got = tk.fill(Client(fail={"msg-res": PermissionError(13, "no token")}), provider="graph", account="")
    assert got["read"] == 0 and got["stopped"].startswith("no reader")
    assert (_lines(led)[0]["state"], _lines(led)[0]["tries"]) == ("pending", 0)
    assert tk.fill(object(), provider="graph", account="")["stopped"].startswith("no reader")


def test_an_answer_for_another_id_binds_nothing(led):
    _lodge("task-x", "msg-x", "conv-x")
    client = Client({"msg-x": _msg("msg-other", "conv-other", "x1@x.example")})
    assert tk.fill(client, provider="graph", account="")["unbound"] == 1
    (line,) = _lines(led)
    assert line["state"] == "unbound" and line["rfc_message_id"] == "" and line["thread_id"] == "conv-x"


def test_a_row_of_a_second_gmail_mailbox_is_not_read_through_outlook(led):
    ledger.lodge({"id": "task-g2", "type": "task", "status": "open", "description": "Reply",
                  "source_message_id": "18c0ffee18c0ffee", "gmail_thread_id": "18c0ffee00000001"},
                 by="detector:test", skip=SKIPS)
    client = Client()
    got = tk.fill(client, provider="graph", account="")
    assert (got["read"], got["skipped"], client.asked) == (0, 1, [])


def test_fill_never_raises(tmp_path, monkeypatch):
    (tmp_path / "a-file").write_text("not a directory")
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "a-file" / "state" / "nothing.db")
    monkeypatch.setattr(ledger, "_is_owner", lambda: False)
    got = tk.fill(Client(), provider="graph", account="")
    assert got["read"] == 0 and got["stopped"]


def test_intake_fills_only_in_a_real_run_and_never_fails_on_it(led, monkeypatch):
    import preprocess
    _lodge("task-in", "msg-in", "conv-in")
    calls = []
    monkeypatch.setattr(tk, "fill", lambda client, **kw: calls.append(kw) or {"read": 0})
    preprocess._record_thread_keys()
    assert calls == []          # an import of the module reads no mail
    monkeypatch.setattr(preprocess, "THREAD_KEYS_FILL", True)
    preprocess._record_thread_keys()
    assert calls == [{"via": "intake"}]

    def boom(client, **kw):
        raise RuntimeError("boom")
    monkeypatch.setattr(tk, "fill", boom)
    preprocess._record_thread_keys()


def test_a_row_reopened_on_a_newer_message_gets_a_line_for_it(led):
    _lodge("task-re", "msg-re-1", "conv-re")
    conn = sqlite3.connect(str(led))
    conn.execute("UPDATE ledger SET source_message_id = 'msg-re-2' WHERE id = 'task-re'")
    conn.commit()
    conn.close()
    assert tk.note("task-re", via="renew")
    assert [(ln["message_id"], ln["via"]) for ln in _lines(led)] == \
        [("msg-re-1", "lodge"), ("msg-re-2", "renew")]
    assert tk.note("no-such-row") is False


# ── 4. the migration, and the backfill ────────────────────────────────

def test_the_migration_is_additive_and_runs_again_on_a_ledger_with_lines(led):
    _lodge("task-m", "msg-m", "conv-m")
    before = sqlite3.connect(str(led)).execute("SELECT * FROM ledger").fetchall()
    for _ in range(2):
        conn = ledger._get_db()
        conn.commit()
        conn.close()
    assert sqlite3.connect(str(led)).execute("SELECT * FROM ledger").fetchall() == before
    assert len(_lines(led)) == 1
    for sql in ledger.THREAD_KEYS_SCHEMA:
        assert sql.startswith(("CREATE TABLE IF NOT EXISTS thread_keys", "CREATE INDEX IF NOT EXISTS"))
    cols = {r[1] for r in sqlite3.connect(str(led)).execute("PRAGMA table_info(ledger)")}
    assert not {c for c in cols if c.startswith("rfc_")}


def test_backfill_notes_old_rows_and_reads_a_bounded_number(led):
    conn = sqlite3.connect(str(led))
    for i in range(5):
        conn.execute("INSERT INTO ledger (id, type, status, source_message_id, conversation_id, "
                     "created_at, updated_at) VALUES (?, 'task', 'open', ?, ?, ?, ?)",
                     (f"old-{i}", f"msg-o{i}", f"conv-o{i}", f"2026-01-0{i + 1}T00:00:00Z", NOW))
    conn.execute("INSERT INTO ledger (id, type, status, source_message_id, conversation_id, created_at, "
                 "updated_at, closed_at) VALUES ('old-closed', 'task', 'completed', 'msg-oc', 'conv-oc', "
                 "'2020-01-01T00:00:00Z', '2020-01-02T00:00:00Z', '2020-01-02T00:00:00Z')")
    conn.commit()
    conn.close()
    assert _lines(led) == []
    client = Client({f"msg-o{i}": _msg(f"msg-o{i}", f"conv-o{i}", f"o{i}@x.example") for i in range(5)})
    got = tk.backfill(client, limit=2)
    assert (got["noted"], got["read"], got["recorded"], got["left"]) == (2, 2, 2, 0)
    got = tk.backfill(client, limit=500)
    assert (got["noted"], got["recorded"], got["left"]) == (3, 3, 0)
    # A row closed long ago is outside the window, and a third run finds nothing.
    assert "old-closed" not in {ln["entry_id"] for ln in _lines(led)}
    assert tk.backfill(client, limit=500)["noted"] == 0
    assert tk.status()["lines"] == {"recorded": 5}


# ── 5. compare ────────────────────────────────────────────────────────

def _world(led):
    """Rows of one Outlook mailbox:
    conv-1  two rows, one chain                     (the joins agree)
    conv-2  two rows, two chains: a client dropped References
    conv-3 and conv-4  one chain: a changed subject started a new conversation
    conv-5  one row whose Message-ID a second message, in conv-6, also carries
    conv-7  one row still pending"""
    rows = [("r1a", "m1a", "conv-1", "a1@x.example", ""),
            ("r1b", "m1b", "conv-1", "a2@x.example", "<a1@x.example>"),
            ("r2a", "m2a", "conv-2", "b1@x.example", ""),
            ("r2b", "m2b", "conv-2", "zz9@other.example", ""),
            ("r3", "m3", "conv-3", "c1@x.example", ""),
            ("r4", "m4", "conv-4", "c2@x.example", "<c1@x.example>"),
            ("r5", "m5", "conv-5", "dup@x.example", ""),
            ("r6", "m6", "conv-6", "dup@x.example", "<a1@x.example>"),
            ("r7", "m7", "conv-7", "", "")]
    client = Client()
    for rid, mid, conv, rfc, refs in rows:
        _lodge(rid, mid, conv)
        if rid != "r7":
            client.messages[mid] = _msg(mid, conv, rfc, refs=refs)
        else:
            client.fail[mid] = RuntimeError("slow")
    tk.fill(client, limit=50, provider="graph", account="")
    return rows


def test_compare_counts_where_the_joins_agree_split_and_merge(led):
    _world(led)
    out = tk.compare(db_path=led)
    assert out["rows_from_mail"] == 9
    assert out["left_out"] == {"ambiguous": 2, "pending": 1}
    assert out["rows_compared"] == 6
    assert out["provider"] == {"threads": 4, "threads_with_two_or_more_rows": 2}
    for join in ("root_join", "chain_join"):
        got = out[join]
        assert got["threads"] == 4
        assert got["provider_threads_identical"] == 1          # conv-1
        assert got["provider_threads_split"] == 1              # conv-2
        assert got["threads_merging_provider_threads"] == 1    # conv-3 with conv-4
        assert (got["rows_same_partners"], got["rows_different_partners"]) == (2, 4)
        assert (got["pairs_joined_by_both"], got["pairs_joined_by_provider_only"],
                got["pairs_joined_by_this_only"]) == (1, 1, 1)


def test_a_shared_message_id_joins_nothing(led):
    """r6 carries r5's Message-ID and names conv-1's root in its References.
    Neither row is compared, so the copy joins no thread."""
    _world(led)
    lines = {ln["entry_id"]: ln for ln in _lines(led)}
    dup = tk._duplicates(lines.values())
    assert tk.usable(lines["r5"], duplicates=dup) == "ambiguous"
    assert tk.usable(lines["r6"], duplicates=dup) == "ambiguous"
    assert tk.usable(lines["r1a"], duplicates=dup) == ""
    # Without the rule the stranger's chain would pull conv-6 into conv-1.
    assert tk.compare(db_path=led)["chain_join"]["threads_merging_provider_threads"] == 1


def test_a_line_with_no_mailbox_or_no_provider_is_not_usable():
    line = {"state": "recorded", "rfc_message_id": "a@x.example", "provider": "graph",
            "mailbox": "inbox-folder", "message_id": "m1", "account": ""}
    assert tk.usable(line) == ""
    for gap in ("provider", "mailbox", "message_id"):
        assert tk.usable(dict(line, **{gap: ""})) == "unbound"
    assert tk.usable(dict(line, state="pending")) == "pending"
    assert tk.usable(dict(line, rfc_message_id="")) == "no-id"


def test_rows_of_two_mailboxes_never_join_on_an_rfc_id(led):
    _lodge("ra", "ma", "conv-a")
    _lodge("rb", "mb", "conv-b")
    tk.fill(Client({"ma": _msg("ma", "conv-a", "same-root@x.example")}), provider="graph", account="")
    tk.fill(Client({"mb": _msg("mb", "conv-b", "reply@x.example", refs="<same-root@x.example>")}),
            provider="gmail", account="rook.talbot@example.com")
    out = tk.compare(db_path=led)
    assert out["rows_compared"] == 2
    assert out["chain_join"]["threads_merging_provider_threads"] == 0
    assert out["chain_join"]["rows_different_partners"] == 0


def test_the_commands_print_counts_and_no_id(led, capsys):
    rows = _world(led)
    assert tk.main(["compare", "--db", str(led)]) == 0
    assert tk.main(["status"]) == 0
    printed = capsys.readouterr().out
    for rid, mid, conv, rfc, _refs in rows:
        for secret in (rid, mid, conv, rfc):
            assert not secret or secret not in printed
    assert ASKER not in printed and "example" not in printed

    def leaves(node):
        if isinstance(node, dict):
            for v in node.values():
                yield from leaves(v)
        else:
            yield node
    for doc in re.split(r"(?<=\})\n(?=\{)", printed.strip()):
        assert all(isinstance(v, (int, bool)) or v == "ok" for v in leaves(json.loads(doc)))


def test_compare_writes_nothing_and_reads_an_older_ledger(led, tmp_path):
    _world(led)
    before = led.read_bytes()
    tk.compare(db_path=led)
    tk.status(db_path=led)
    assert led.read_bytes() == before
    old = tmp_path / "old.db"
    _schema(old, table=False).close()
    assert tk.compare(db_path=old) == {"rows_from_mail": 0, "left_out": {}, "rows_compared": 0,
                                       "table": False}


def test_backfill_from_a_process_with_no_mail_sign_in_says_so(led, monkeypatch, capsys):
    def refused():
        raise PermissionError(13, "no token")
    monkeypatch.setattr(tk, "_client", refused)
    assert tk.main(["backfill"]) == 2
    assert "owner" in capsys.readouterr().out
    assert _lines(led) == []


# ── 6. nothing joins on it ────────────────────────────────────────────

def _python_files():
    for top in ("preprocessor", "botcore", "scripts", "ea_plugins"):
        base = REPO / top
        if base.is_dir():
            yield from base.rglob("*.py")
    yield from REPO.glob("*.py")


def test_no_other_code_reads_the_table_or_its_columns():
    # The module, the table in SQL, the writer and the columns. (Other
    # modules have functions of their own named thread_keys.)
    readers = {r"\bimport thread_keys\b": {"thread_keys.py", "preprocess.py"},
               r"(?i)\b(from|into|join|update|table)\s+(if not exists\s+)?thread_keys\b":
                   {"ledger.py", "thread_keys.py"},
               r"THREAD_KEYS_SCHEMA|note_thread_key": {"ledger.py", "thread_keys.py"},
               r"rfc_message_id|rfc_root_id|rfc_references": {"ledger.py", "thread_keys.py"}}
    for path in _python_files():
        text = path.read_text(errors="replace")
        for word, allowed in readers.items():
            if re.search(word, text):
                assert path.parent.name == "preprocessor" and path.name in allowed, (word, str(path))
    # preprocess.py only starts the fill and notes a reopened row's message.
    calls = set(re.findall(r"thread_keys\.(\w+)", (REPO / "preprocessor" / "preprocess.py").read_text()))
    assert calls == {"fill", "note"}
    # ledger.py only writes a pending line: it never selects from the table.
    assert not re.search(r"(FROM|JOIN)\s+thread_keys", (REPO / "preprocessor" / "ledger.py").read_text())


def test_no_deploy_step_cron_or_hook_runs_the_backfill():
    hits = []
    for top in ("deploy", "scripts", "hooks", ".github", "skills", ".claude/skills"):
        base = REPO / top
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if path.is_file() and path.stat().st_size < 2_000_000:
                if "thread_keys" in path.read_text(errors="replace"):
                    hits.append(str(path.relative_to(REPO)))
    assert hits == []


# ── 7. what a line may hold, and a provider that cannot answer ────────

STRANGER = "orla.fenn3@kept.example"


def _bare_row(rid, mid, conv=""):
    """A row that names a message and no sender: what any writer of the
    ledger can lodge for a message id."""
    out = ledger.lodge({"id": rid, "type": "task", "status": "open", "description": "Look",
                        "source_message_id": mid, "conversation_id": conv},
                       by="detector:test", verb="intake", skip=SKIPS)
    assert out["added"], out


def test_fill_never_writes_the_sender_the_provider_named(led):
    _bare_row("task-ns", "msg-ns", "conv-ns")
    client = Client({"msg-ns": _msg("msg-ns", "conv-ns", "n1@mail.example.org", frm=STRANGER)})
    assert tk.fill(client, provider="graph", account="")["recorded"] == 1
    (line,) = _lines(led)
    assert line["from_email"] == ""
    assert "from_email" not in tk.line_from_message("msg-ns", client.messages["msg-ns"])


def test_a_message_kept_on_the_machine_gets_no_sender_and_no_rfc_id(led):
    _bare_row("task-kept", "msg-kept")
    msg = _msg("msg-kept", "conv-kept", "k9@mail.kept.example", refs="<k1@mail.kept.example>",
               frm=STRANGER)
    asked = []

    def keep(entry_id, message):
        asked.append((entry_id, message["id"]))
        return "local"
    got = tk.fill(Client({"msg-kept": msg}), provider="graph", account="", keep=keep)
    assert (got["read"], got["kept"], got["recorded"]) == (1, 1, 0) and asked == [("task-kept", "msg-kept")]
    (line,) = _lines(led)
    assert line["state"] == "kept"
    assert (line["from_email"], line["mailbox"], line["rfc_message_id"], line["rfc_root_id"],
            line["rfc_references"]) == ("", "", "", "", "[]")
    assert (line["thread_id"], line["message_date"]) == ("conv-kept", "2026-03-01T09:00:00Z")
    assert "kept.example" not in json.dumps(line)
    assert tk.usable(line) == "kept"
    # A kept line is final: a later run reads nothing.
    assert tk.fill(Client(), provider="graph", account="", keep=keep)["read"] == 0


def test_a_line_noted_with_a_sender_loses_it_when_the_message_is_kept(led):
    """A row reopened on another person's message is noted with that
    person, who is not on the row itself."""
    _bare_row("task-kept", "msg-kept")
    conn = sqlite3.connect(str(led))
    conn.execute("DELETE FROM thread_keys")
    conn.commit()
    conn.close()
    assert tk.note("task-kept", sender=STRANGER)
    assert _lines(led)[0]["from_email"] == STRANGER
    client = Client({"msg-kept": _msg("msg-kept", "conv-kept", "k9@mail.kept.example", frm=STRANGER)})
    assert tk.fill(client, provider="graph", account="", keep=lambda rid, msg: "local")["kept"] == 1
    assert "kept.example" not in json.dumps(_lines(led))


def test_the_keep_check_reads_the_owner_rules_over_the_message_itself(led, monkeypatch):
    """The default check: a sender on the keep list makes the line kept,
    with no record of the message anywhere."""
    import keep_gate
    import mail_privacy
    import remote_llm
    cfg = remote_llm._off()
    cfg[remote_llm.KEEP_KEY] = {"domains": [], "addresses": [STRANGER], "admissions": True}
    empty = {"by_id": {}, "by_conv": {}, "by_key": {}}
    monkeypatch.setattr(keep_gate, "_records", lambda: (cfg, empty, mail_privacy.keep_context(cfg)))
    _bare_row("task-kl", "msg-kl")
    _bare_row("task-open", "msg-open")
    client = Client({"msg-kl": _msg("msg-kl", "conv-kl", "k2@mail.kept.example", frm=STRANGER),
                     "msg-open": _msg("msg-open", "conv-open", "p2@mail.example.org")})
    got = tk.fill(client, provider="graph", account="")
    assert (got["kept"], got["recorded"]) == (1, 1)
    lines = {ln["entry_id"]: ln for ln in _lines(led)}
    assert lines["task-kl"]["state"] == "kept" and lines["task-kl"]["rfc_message_id"] == ""
    assert lines["task-open"]["rfc_message_id"] == "p2@mail.example.org"


def test_a_keep_check_that_cannot_run_writes_nothing(led, monkeypatch):
    def broken():
        raise OSError("the rules cannot be read")
    monkeypatch.setattr(tk, "keep_check", broken)
    _bare_row("task-kc", "msg-kc", "conv-kc")
    client = Client({"msg-kc": _msg("msg-kc", "conv-kc", "c1@mail.example.org")})
    got = tk.fill(client, provider="graph", account="")
    assert got["stopped"].startswith("keep check") and client.asked == []
    assert (_lines(led)[0]["state"], _lines(led)[0]["tries"]) == ("pending", 0)

    def one_fails(entry_id, message):
        raise ValueError("no decision")
    got = tk.fill(client, provider="graph", account="", keep=one_fails)
    assert got["stopped"].startswith("keep check") and got["read"] == 0
    assert (_lines(led)[0]["state"], _lines(led)[0]["rfc_message_id"]) == ("pending", "")


class _Status(Exception):
    def __init__(self, code):
        super().__init__(f"HTTP {code}")
        self.response = type("R", (), {"status_code": code})()


def _provider_errors():
    import requests
    from retry_policy import CircuitOpen
    return {"breaker": CircuitOpen("graph is paused", service="graph:background"),
            "throttled": _Status(429), "bad gateway": _Status(502), "gateway timeout": _Status(504),
            "timeout": requests.exceptions.ReadTimeout("no answer"),
            "connection": requests.exceptions.ConnectionError("no route")}


@pytest.mark.parametrize("kind", ["breaker", "throttled", "bad gateway", "gateway timeout", "timeout",
                                  "connection"])
def test_a_provider_that_cannot_answer_ends_the_run_and_counts_no_try(led, kind):
    for i in range(3):
        _lodge(f"task-d{i}", f"msg-d{i}", f"conv-d{i}")
    client = Client(fail={f"msg-d{i}": _provider_errors()[kind] for i in range(3)})
    for _ in range(4):
        got = tk.fill(client, provider="graph", account="")
        assert got["stopped"].startswith("provider: ") and (got["read"], got["failed"]) == (0, 0)
    # One read a run, and no line is the worse for the outage.
    assert len(client.asked) == 4
    assert {(ln["state"], ln["tries"]) for ln in _lines(led)} == {("pending", 0)}


def test_a_gmail_message_that_is_gone_ends_gone(led):
    import gmail_backend as gb
    from gmail_stub import FakeGmail
    me = "rook.talbot@example.com"
    _lodge("task-gg", "18aa00000000dead", "18aa000000000002")
    got = tk.fill(gb.GmailBackend(me, service=FakeGmail({})), provider="gmail", account=me)
    assert got["gone"] == 1 and _lines(led)[0]["state"] == "gone"

    # The Google client's own error names its status on `.resp`.
    class HttpError(Exception):
        resp = type("R", (), {"status": 404})()
    _lodge("task-gh", "18aa00000000dea2", "18aa000000000003")
    got = tk.fill(Client(fail={"18aa00000000dea2": HttpError()}), provider="gmail", account=me)
    assert got["gone"] == 1


def test_an_id_the_provider_calls_malformed_costs_one_read(led):
    _lodge("task-plug", "ticket-4471", "conv-plug")
    client = Client(fail={"ticket-4471": _Status(400)})
    assert tk.fill(client, provider="graph", account="")["gone"] == 1
    assert tk.fill(client, provider="graph", account="")["read"] == 0
    assert len(client.asked) == 1 and _lines(led)[0]["state"] == "gone"


def test_each_read_gets_the_run_deadline(led, monkeypatch):
    import time as _time
    import graph_client
    _lodge("task-dl", "AAMkAD-dl", "conv-dl")
    seen = {}

    def graph_get(endpoint, params=None, **kw):
        seen.update(kw)
        return _msg("AAMkAD-dl", "conv-dl", "d1@mail.example.net")
    monkeypatch.setattr(graph_client, "graph_get", graph_get)
    before = _time.monotonic()
    assert tk.fill(graph_client, provider="graph", account="", seconds=7)["recorded"] == 1
    assert before < seen["deadline"] <= _time.monotonic() + 7


def test_a_graph_read_with_a_deadline_does_not_outlive_it(monkeypatch):
    """A request's timeout is the time its deadline leaves, and no retry
    wait starts past it."""
    import time as _time
    import requests
    import graph_client as gc
    timeouts, waits = [], []

    def http(method, url, **kw):
        timeouts.append(kw["timeout"])
        raise requests.exceptions.ReadTimeout("no answer")
    monkeypatch.setattr(gc, "_http", http)
    monkeypatch.setattr(gc, "_headers", lambda: {})
    monkeypatch.setattr(gc, "_api_base", lambda: "https://graph.invalid/v1.0")
    monkeypatch.setattr(gc, "_breaker_for", lambda lane: None)
    monkeypatch.setattr(gc.time, "sleep", waits.append)
    with pytest.raises(requests.exceptions.Timeout):
        gc.get_message_fields("AAMkAD-slow", ["id"], deadline=_time.monotonic() + 8)
    assert timeouts and all(t <= 8 for t in timeouts) and sum(waits) <= 8
    # With no deadline the request keeps its own timeout.
    timeouts.clear()
    with pytest.raises(requests.exceptions.Timeout):
        gc.graph_get("/me/messages/AAMkAD-slow", lane="background", _retries=1)
    assert timeouts == [60]


def test_a_gmail_read_with_a_deadline_does_not_wait_past_it(monkeypatch):
    import time as _time
    import gmail_backend as gb
    waits = []
    monkeypatch.setattr(gb, "_sleep", waits.append)

    class Busy(Exception):
        status_code = 503
    monkeypatch.setattr(gb, "_http_error_class", lambda: Busy)

    class Request:
        def execute(self):
            raise Busy()
    backend = gb.GmailBackend("rook.talbot@example.com", service=object())
    with pytest.raises(Busy):
        backend._execute(Request(), deadline=_time.monotonic() + 5)
    assert waits == [2]
    waits.clear()
    with pytest.raises(Busy):
        backend._execute(Request())
    assert waits == list(gb.RETRY_WAITS)


def test_backfill_reads_failed_lines_again_when_asked(led):
    _lodge("task-rf", "msg-rf", "conv-rf")
    bad = Client(fail={"msg-rf": RuntimeError("odd answer")})
    for _ in range(3):
        tk.fill(bad, provider="graph", account="")
    assert _lines(led)[0]["state"] == "failed"
    good = Client({"msg-rf": _msg("msg-rf", "conv-rf", "r1@mail.example.org")})
    assert tk.backfill(good, provider="graph", account="")["read"] == 0
    got = tk.backfill(good, provider="graph", account="", retry=True)
    assert (got["retried"], got["recorded"], got["left"]) == (1, 1, 0)


def test_lines_of_another_mailbox_are_counted_apart_and_left_reaches_zero(led):
    ledger.lodge({"id": "task-g3", "type": "task", "status": "open", "description": "Reply",
                  "source_message_id": "18c0ffee18c0ffee", "gmail_thread_id": "18c0ffee00000001"},
                 by="detector:test", skip=SKIPS)
    for i in range(3):
        _lodge(f"task-o{i}", f"msg-o{i}", f"conv-o{i}")
    client = Client({f"msg-o{i}": _msg(f"msg-o{i}", f"conv-o{i}", f"o{i}@x.example") for i in range(3)})
    # The Gmail line is the newest and takes no place among the lines read.
    got = tk.backfill(client, limit=3, provider="graph", account="")
    assert (got["recorded"], got["left"], got["other_provider"]) == (3, 0, 1)
    assert "skipped" not in got


def test_a_state_this_module_never_wrote_is_printed_as_other(led, capsys):
    _lodge("task-st", "msg-st", "conv-st")
    conn = sqlite3.connect(str(led))
    conn.execute("UPDATE thread_keys SET state = 'nell.harrow7 wrote this'")
    conn.commit()
    conn.close()
    assert tk.status()["lines"] == {"other": 1}
    assert tk.compare(db_path=led)["left_out"] == {"other": 1}
    assert tk.main(["status"]) == 0 and tk.main(["compare", "--db", str(led)]) == 0
    assert "harrow" not in capsys.readouterr().out


def test_a_moved_message_is_one_message_and_a_copy_from_elsewhere_is_not(led):
    """A message moved to another folder has a new provider id: the row
    then holds two lines with one Message-ID and is not ambiguous. A second
    message with that Message-ID in another conversation still is."""
    _lodge("task-mv", "msg-mv-old", "conv-mv")
    tk.fill(Client({"msg-mv-old": _msg("msg-mv-old", "conv-mv", "mv@x.example")}),
            provider="graph", account="")
    conn = sqlite3.connect(str(led))
    conn.execute("UPDATE ledger SET source_message_id = 'msg-mv-new' WHERE id = 'task-mv'")
    conn.commit()
    conn.close()
    assert tk.note("task-mv", via="renew")
    tk.fill(Client({"msg-mv-new": _msg("msg-mv-new", "conv-mv", "mv@x.example", folder="filed")}),
            provider="graph", account="")
    assert len(_lines(led)) == 2 and tk._duplicates(_lines(led)) == frozenset()
    out = tk.compare(db_path=led)
    assert (out["rows_compared"], out["left_out"]) == (1, {})
    _lodge("task-cp", "msg-cp", "conv-cp")
    tk.fill(Client({"msg-cp": _msg("msg-cp", "conv-cp", "mv@x.example", frm=STRANGER)}),
            provider="graph", account="")
    assert tk.compare(db_path=led)["left_out"] == {"ambiguous": 2}


def test_the_commands_say_which_account_and_which_folder_they_need(led, monkeypatch, capsys):
    def unsafe(*a, **kw):
        raise ledger.UnsafeDatabase("outside the install")
    monkeypatch.setattr(tk, "compare", unsafe)
    assert tk.main(["compare", "--db", "/elsewhere/ledger.db"]) == 1
    assert "assistant's account" in capsys.readouterr().out

    def missing(*a, **kw):
        raise sqlite3.OperationalError("unable to open database file")
    monkeypatch.setattr(tk, "status", missing)
    assert tk.main(["status"]) == 1
    assert "EA_DIR" in capsys.readouterr().out
