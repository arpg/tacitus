"""From a recorded line to the provider's own message id and conversation
id (preprocessor/thread_keys.py, resolve and check;
docs/macos-native-accounts.md, "The row key"). Every case runs on a fake
Graph and on the fake Gmail, with made-up mail; no call leaves the machine.

  1. resolve answers same, moved, not found and ambiguous, and the ids it
     gives are the provider's.
  2. A second message with the row's Message-ID is ambiguous whoever sent
     it, and only copies that agree in sender, date, size and conversation
     are one message.
  3. A line alone decides nothing.
  4. check counts, writes nothing, is bounded, and stops when the provider
     cannot answer.
"""
from __future__ import annotations

import json
import re
import sqlite3
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "tests"))

from test_thread_keys import ASKER, STRANGER, _lines, _lodge, _provider_errors, _Status, led  # noqa: E402,F401
import gmail_backend  # noqa: E402
import graph_client  # noqa: E402
import thread_keys as tk  # noqa: E402
from gmail_stub import FakeGmail, from_graph, http_error  # noqa: E402

ME = "rook.talbot@example.com"
DATE = "2026-03-01T09:00:00Z"
RFC = "form-41@mail.example.org"


class Mailbox:
    """One made-up mailbox: `put` a message, `move` it, `drop` it. `client`
    is what the resolver gets."""

    def put(self, mid, conv, rfc=RFC, *, frm=ASKER, date=DATE, size=4100, junk=False):
        m = {"id": mid, "conversationId": conv, "subject": "The form", "bodyPreview": "The form",
             "from": {"emailAddress": {"address": frm, "name": "A person"}},
             "receivedDateTime": date, "sentDateTime": date,
             "internetMessageId": f"<{rfc}>", "size": size}
        self.add(mid, m, junk)
        return m


class GraphBox(Mailbox):
    provider, account = "graph", ""

    def __init__(self, monkeypatch):
        self.msgs, self.calls, self.fail, self.knows_size = {}, [], None, True
        self.fail_sizes = None
        monkeypatch.setattr(graph_client, "graph_get", self.get)
        self.client = graph_client

    def add(self, mid, m, junk):
        self.msgs[mid] = dict(m, parentFolderId="junk-folder" if junk else "inbox-folder")

    def move(self, mid, new):
        self.msgs[new] = dict(self.msgs.pop(mid), id=new, parentFolderId="archive-folder")

    def drop(self, mid):
        del self.msgs[mid]

    def get(self, endpoint, params=None, *, deadline=None):
        import requests
        self.calls.append(dict(params or {}, deadline=deadline))
        if self.fail:
            raise self.fail
        if endpoint.startswith("/me/messages/"):
            return dict(self.msgs[endpoint.rsplit("/", 1)[1]])
        assert endpoint == "/me/messages"
        want = re.fullmatch(r"internetMessageId eq '<(.*)>'", params["$filter"]).group(1).replace("''", "'")
        hits = [m for m in self.msgs.values() if m["internetMessageId"].lower() == f"<{want}>".lower()]
        rows = [{k: m[k] for k in params["$select"].split(",")} for m in hits]
        if "$expand" in params:
            if self.fail_sizes:
                raise self.fail_sizes
            if not self.knows_size:
                raise requests.exceptions.HTTPError(response=type("R", (), {"status_code": 400})())
            assert params["$expand"] == "singleValueExtendedProperties($filter=id eq 'Long 0x0E08')"
            for row, m in zip(rows, hits):
                row["singleValueExtendedProperties"] = [{"id": "Long 0xe08", "value": str(m["size"])}]
        out = {"value": rows[:params["$top"]]}
        if len(rows) > params["$top"]:
            out["@odata.nextLink"] = "https://graph.example/next"
        return out


class GmailBox(Mailbox):
    provider, account = "gmail", ME

    def __init__(self, monkeypatch):
        self.svc = FakeGmail()
        self.client = gmail_backend.GmailBackend(ME, service=self.svc)

    def add(self, mid, m, junk):
        raw = from_graph(m, folder="SPAM" if junk else "INBOX",
                         headers=[("Message-ID", m["internetMessageId"])])
        self.svc.messages_by_id[mid] = dict(raw, sizeEstimate=m["size"])

    def move(self, mid, new):
        # Gmail keeps an id on a move; mail imported again has a new one.
        self.svc.messages_by_id[new] = dict(self.svc.messages_by_id.pop(mid), id=new, labelIds=[])

    def drop(self, mid):
        del self.svc.messages_by_id[mid]

    @property
    def calls(self):
        return self.svc.calls


@pytest.fixture(params=["graph", "gmail"])
def box(request, monkeypatch):
    return {"graph": GraphBox, "gmail": GmailBox}[request.param](monkeypatch)


def _line(box, mid="m-1", conv="c-1", rfc=RFC, **kw):
    """A recorded line of a message `box` holds."""
    return {"entry_id": "task-1", "message_id": mid, "provider": box.provider, "account": box.account,
            "thread_id": conv, "mailbox": "inbox-folder", "rfc_message_id": rfc, "rfc_root_id": rfc,
            "rfc_references": "[]", "from_email": ASKER, "message_date": DATE, "state": "recorded", **kw}


def _ids(got):
    return got["message_id"], got["thread_id"]


# ── 1. the four answers ───────────────────────────────────────────────

def test_a_message_where_the_row_left_it_is_the_same(box):
    box.put("m-1", "c-1")
    box.put("m-2", "c-1", "other-7@mail.example.org")
    got = tk.resolve(box.client, _line(box))
    assert (got["answer"], got["thread_changed"]) == ("same", False) and _ids(got) == ("m-1", "c-1")


def test_a_message_under_a_new_id_is_moved_and_the_answer_has_the_provider_ids(box):
    box.put("m-1", "c-1")
    box.move("m-1", "m-9")
    got = tk.resolve(box.client, _line(box))
    assert (got["answer"], got["thread_changed"]) == ("moved", False) and _ids(got) == ("m-9", "c-1")


def test_another_conversation_is_moved_and_marked(box):
    box.put("m-1", "c-2")
    got = tk.resolve(box.client, _line(box))
    assert (got["answer"], got["thread_changed"]) == ("moved", True) and _ids(got) == ("m-1", "c-2")


def test_a_deleted_message_is_not_found(box):
    box.put("m-2", "c-1", "other-7@mail.example.org")
    got = tk.resolve(box.client, _line(box))
    assert (got["answer"], got["why"]) == ("not found", "no message") and _ids(got) == ("", "")


def test_a_message_that_answers_with_another_message_id_is_no_match():
    class Client:
        def find_rfc_message(self, rfc_id, top=3, *, deadline=None):
            return [{"id": "m-1", "conversationId": "c-1", "receivedDateTime": DATE, "size": 4100,
                     "from": {"emailAddress": {"address": ASKER}},
                     "internetMessageId": "<another-9@mail.example.org>"}], False
    line = {"message_id": "m-1", "thread_id": "c-1", "provider": "graph", "mailbox": "inbox-folder",
            "rfc_message_id": RFC, "from_email": ASKER, "message_date": DATE, "state": "recorded"}
    got = tk.resolve(Client(), line)
    assert (got["answer"], got["why"]) == ("not found", "no message") and _ids(got) == ("", "")


def test_the_ids_to_compare_with_may_be_the_rows_own(box):
    box.put("m-9", "c-1")
    assert tk.resolve(box.client, _line(box), message_id="m-9", thread_id="c-1")["answer"] == "same"


# ── 2. several messages with one Message-ID ───────────────────────────

@pytest.mark.parametrize("junk", [False, True])
def test_a_second_message_from_another_sender_is_ambiguous(box, junk):
    box.put("m-1", "c-1")
    box.put("m-5", "c-5", frm=STRANGER, date="2026-03-04T10:00:00Z", junk=junk)
    for held in ("m-1", "m-5"):
        got = tk.resolve(box.client, _line(box, mid=held))
        assert (got["answer"], got["why"]) == ("ambiguous", "several messages") and _ids(got) == ("", "")


@pytest.mark.parametrize("other", [{"size": 4101}, {"date": "2026-03-01T09:00:01Z"},
                                   {"frm": STRANGER}, {"conv": "c-5"}, {"size": 0}])
def test_a_copy_that_differs_in_anything_is_another_message(box, other):
    first = {"size": 0} if other == {"size": 0} else {}  # both sizes unknown
    box.put("m-1", "c-1", **first)
    box.put("m-5", **{"conv": "c-1", **other})
    assert tk.resolve(box.client, _line(box))["answer"] == "ambiguous"


def test_two_copies_that_agree_are_one_message(box):
    box.put("m-1", "c-1")
    box.put("m-5", "c-1")
    assert _ids(tk.resolve(box.client, _line(box))) == ("m-1", "c-1")
    assert tk.resolve(box.client, _line(box, mid="m-5"))["answer"] == "same"
    # The id the row holds is gone: either copy is the message.
    got = tk.resolve(box.client, _line(box, mid="m-0"))
    assert got["answer"] == "moved" and _ids(got) == ("m-1", "c-1")


def test_a_list_that_may_not_be_whole_is_ambiguous(box):
    for i in range(tk.FIND_TOP + 1):
        box.put(f"m-{i}", "c-1")
    got = tk.resolve(box.client, _line(box))
    assert (got["answer"], got["why"]) == ("ambiguous", "more than one read shows")


def test_outlook_copies_with_no_size_are_ambiguous(monkeypatch):
    box = GraphBox(monkeypatch)
    box.knows_size = False
    box.put("m-1", "c-1")
    box.put("m-5", "c-1")
    assert tk.resolve(box.client, _line(box))["answer"] == "ambiguous"


def test_a_size_read_that_fails_gives_an_error_and_no_answer(monkeypatch):
    import requests
    box = GraphBox(monkeypatch)
    box.fail_sizes = requests.exceptions.HTTPError(response=type("R", (), {"status_code": 503})())
    box.put("m-1", "c-1")
    box.put("m-5", "c-1")
    with pytest.raises(requests.exceptions.HTTPError):
        tk.resolve(box.client, _line(box))
    assert len(box.calls) == 2


def test_an_id_gmail_cannot_search_for_is_ambiguous_and_never_searched(monkeypatch):
    box = GmailBox(monkeypatch)
    for rfc in ('a"b@mail.example.org', "a(b)@mail.example.org", "{a@mail.example.org"):
        assert tk.resolve(box.client, _line(box, rfc=rfc))["answer"] == "ambiguous"
    assert box.calls == []


def test_a_quote_in_a_message_id_stays_inside_the_outlook_filter(monkeypatch):
    box = GraphBox(monkeypatch)
    box.put("m-1", "c-1", "o'form@mail.example.org")
    assert tk.resolve(box.client, _line(box, rfc="o'form@mail.example.org"))["answer"] == "same"
    assert box.calls[0]["$filter"] == "internetMessageId eq '<o''form@mail.example.org>'"


# ── 3. the line alone decides nothing ─────────────────────────────────

@pytest.mark.parametrize("line, why", [({"from_email": STRANGER}, "another sender"),
                                       ({"message_date": "2026-03-02T09:00:00Z"}, "another date")])
def test_a_line_the_message_does_not_agree_with_is_not_found(box, line, why):
    box.put("m-1", "c-1")
    got = tk.resolve(box.client, _line(box, **line))
    assert (got["answer"], got["why"]) == ("not found", why) and _ids(got) == ("", "")


@pytest.mark.parametrize("line, why", [
    ({"from_email": ""}, "no sender"), ({"message_date": ""}, "no date"),
    ({"message_date": "2026-03-01"}, "no date"), ({"state": "kept"}, "kept"),
    ({"state": "pending"}, "pending"), ({"mailbox": ""}, "unbound")])
def test_a_line_with_a_half_missing_is_not_asked_about(box, line, why):
    box.put("m-1", "c-1")
    got = tk.resolve(box.client, _line(box, **line))
    assert (got["answer"], got["why"], got["asked"]) == ("not found", why, False)
    assert box.calls == []


def test_a_message_id_the_table_holds_for_two_messages_is_ambiguous_with_no_read(box):
    box.put("m-1", "c-1")
    dup = frozenset({(box.provider, box.account, RFC)})
    got = tk.resolve(box.client, _line(box), duplicates=dup)
    assert (got["answer"], got["asked"]) == ("ambiguous", False) and box.calls == []


def test_a_provider_that_fails_gives_an_error_and_no_answer(box):
    if box.provider == "graph":
        box.fail = _Status(404)
    else:
        box.svc.fail["messages.list"] = [http_error(404)]
    with pytest.raises(Exception):
        tk.resolve(box.client, _line(box))


# ── 4. check ──────────────────────────────────────────────────────────

def _row(led, box, rid, mid, conv, *, rfc="", state="recorded", frm=ASKER, **kw):
    """A row and its line, as intake and fill leave them."""
    _lodge(rid, mid, conv, from_email=frm, **kw)
    conn = sqlite3.connect(str(led))
    conn.execute("UPDATE thread_keys SET provider = ?, account = ?, mailbox = 'inbox-folder', "
                 "rfc_message_id = ?, message_date = ?, state = ? WHERE entry_id = ?",
                 (box.provider, box.account, rfc or f"{rid}@mail.example.org", DATE, state, rid))
    conn.commit()
    conn.close()


def _check(box, led, **kw):
    return tk.check(box.client, db_path=led, provider=box.provider, account=box.account, **kw)


def _world(led, box):
    """One row for each thing check counts."""
    for rid, mid, conv in (("same", "m-a", "c-a"), ("moved", "m-b", "c-b"), ("gone", "m-c", "c-c"),
                           ("twice", "m-d", "c-d"), ("rethread", "m-e", "c-e"), ("other", "m-f", "c-f")):
        _row(led, box, rid, mid, conv)
        if rid != "gone":
            box.put(mid, "c-new" if rid == "rethread" else conv, f"{rid}@mail.example.org",
                    frm=STRANGER if rid == "other" else ASKER)
    box.move("m-b", "m-b2")
    box.put("m-x", "c-x", "twice@mail.example.org", frm=STRANGER)
    _row(led, box, "kept", "m-k", "c-k", state="kept")
    _row(led, box, "nobody", "m-n", "c-n", frm="")
    _row(led, box, "elsewhere", "m-z", "c-z")
    conn = sqlite3.connect(str(led))
    conn.execute("UPDATE thread_keys SET account = 'another@example.com' WHERE entry_id = 'elsewhere'")
    conn.commit()
    conn.close()


def test_check_counts_each_answer_and_writes_nothing(led, box):
    _world(led, box)
    before = led.read_bytes()
    out = _check(box, led)
    assert out == {"table": True, "rows": 9,
                   "left_out": {"kept": 1, "no sender": 1, "another mailbox": 1},
                   "searched": 6, "same": 1, "moved": 2, "not_found": 2, "ambiguous": 1,
                   "thread_changed": 1,
                   "why": {"no message": 1, "several messages": 1, "another sender": 1},
                   "refused": 0, "not_checked": 0, "stopped": ""}
    assert led.read_bytes() == before


def test_check_only_reads_the_mailbox(led, box):
    _world(led, box)
    _check(box, led)
    if box.provider == "gmail":
        assert {c["call"] for c in box.calls} == {"messages.list", "messages.get"}
        assert {c.get("format") for c in box.calls} == {None, "metadata"}
        assert len(box.calls) <= 6 * (1 + tk.FIND_TOP)
    else:
        # The fake answers graph_get alone: one request a line, and a
        # second one for the sizes of the two messages with one id.
        assert len(box.calls) == 6 + 1
        assert all(c["deadline"] is not None for c in box.calls)


def test_check_compares_with_the_ids_the_row_holds_now(led, box):
    """A row whose message id was healed after a move keeps its older line."""
    _row(led, box, "healed", "m-old", "c-1")
    box.put("m-new", "c-1", "healed@mail.example.org")
    conn = sqlite3.connect(str(led))
    conn.execute("UPDATE ledger SET source_message_id = 'm-new' WHERE id = 'healed'")
    conn.commit()
    conn.close()
    assert _check(box, led)["same"] == 1


def test_check_compares_with_the_conversation_the_row_holds_now(led, box):
    """The line has the conversation the provider gave when it was read;
    the row's own may be another."""
    _row(led, box, "drifted", "m-1", "c-1")
    box.put("m-1", "c-1", "drifted@mail.example.org")
    conn = sqlite3.connect(str(led))
    conn.execute("UPDATE ledger SET conversation_id = 'c-0' WHERE id = 'drifted'")
    conn.commit()
    conn.close()
    out = _check(box, led)
    assert (out["same"], out["moved"], out["thread_changed"]) == (0, 1, 1)


def test_a_row_reopened_on_another_persons_message_is_the_same(led, box):
    """Intake opens a closed row again on a newer message of its thread:
    the line of that message has the sender of that message."""
    import preprocess
    _row(led, box, "response-r1", "m-1", "c-1")
    box.put("m-1", "c-1", "response-r1@mail.example.org")
    later = "2026-03-05T09:00:00Z"
    box.put("m-2", "c-1", "second-2@mail.example.org", frm=STRANGER, date=later)
    conn = sqlite3.connect(str(led))
    conn.execute("UPDATE ledger SET status = 'completed', closed_at = '2026-03-02T09:00:00Z'")
    conn.commit()
    conn.close()
    item = {"message_id": "m-2", "conversation_id": "c-1", "from": STRANGER, "received": later}
    assert preprocess._reopen_mail_row_if_newer("response-r1", item, {"description": "Reply", "notes": ""})
    got = tk.fill(box.client, provider=box.provider, account=box.account, keep=lambda rid, msg: "full")
    assert got["recorded"] == 1
    out = _check(box, led)
    assert (out["searched"], out["same"], out["why"]) == (1, 1, {})


def test_check_asks_for_a_bounded_number_of_lines(led, box):
    for i in range(5):
        _row(led, box, f"r{i}", f"m-{i}", f"c-{i}")
        box.put(f"m-{i}", f"c-{i}", f"r{i}@mail.example.org")
    out = _check(box, led, limit=2)
    assert (out["searched"], out["same"], out["not_checked"]) == (2, 2, 3)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(tk, "CHECK_MAX", 3)
        out = _check(box, led, limit=10**6)
    assert (out["searched"], out["not_checked"]) == (3, 2)
    ticks = iter([0.0, 1.0] + [10_000.0] * 9)
    out = _check(box, led, clock=lambda: next(ticks))
    assert (out["searched"], out["not_checked"], out["stopped"]) == (1, 4, "time")


def test_check_leaves_out_rows_closed_before_the_window(led, box):
    _row(led, box, "old", "m-1", "c-1")
    box.put("m-1", "c-1", "old@mail.example.org")
    conn = sqlite3.connect(str(led))
    conn.execute("UPDATE ledger SET status = 'completed', closed_at = '2020-01-01T00:00:00Z'")
    conn.commit()
    conn.close()
    assert _check(box, led)["rows"] == 0
    assert _check(box, led, days=100_000)["same"] == 1


@pytest.mark.parametrize("kind", ["breaker", "throttled", "gateway timeout", "timeout", "connection"])
def test_check_stops_at_the_first_sign_the_provider_is_down(led, monkeypatch, kind):
    box = GraphBox(monkeypatch)
    for i in range(4):
        _row(led, box, f"r{i}", f"m-{i}", f"c-{i}")
    box.fail = _provider_errors()[kind]
    out = _check(box, led)
    assert out["stopped"].startswith("provider: ") and len(box.calls) == 1
    assert (out["searched"], out["not_found"], out["not_checked"]) == (0, 0, 4)


def test_check_counts_an_id_the_provider_refuses_and_stops_on_any_other_error(led, monkeypatch):
    box = GraphBox(monkeypatch)
    for i in range(3):
        _row(led, box, f"r{i}", f"m-{i}", f"c-{i}")
    box.fail = _Status(400)
    out = _check(box, led)
    assert (out["refused"], out["not_found"], out["stopped"]) == (3, 0, "")
    box.fail, box.calls = PermissionError(13, "no token"), []
    out = _check(box, led)
    assert out["stopped"] == "error: PermissionError" and len(box.calls) == 1


def test_the_command_prints_counts_and_no_id(led, box, monkeypatch, capsys):
    _world(led, box)
    monkeypatch.setattr(tk, "_client", lambda: box.client)
    monkeypatch.setattr(tk, "_primary", lambda: (box.provider, box.account))
    before = _lines(led)
    assert tk.main(["check"]) == 0
    printed = capsys.readouterr().out
    doc = json.loads(printed)
    assert (doc["status"], doc["same"], doc["moved"]) == ("ok", 1, 2)
    assert "@" not in printed and "example" not in printed
    assert not re.search(r"\b[mc]-[a-z0-9]", printed)
    assert _lines(led) == before


def test_check_from_a_process_with_no_mail_sign_in_says_so(led, monkeypatch, capsys):
    def refused():
        raise PermissionError(13, "no token")
    monkeypatch.setattr(tk, "_client", refused)
    assert tk.main(["check"]) == 2
    assert "check reads mail: run it as the owner" in capsys.readouterr().out


def test_check_on_a_ledger_without_the_table(led, box):
    _lodge("r1", "m-1", "c-1")
    conn = sqlite3.connect(str(led))
    conn.execute("DROP TABLE thread_keys")
    conn.commit()
    conn.close()
    out = _check(box, led)
    assert (out["table"], out["rows"], out["searched"]) == (False, 1, 0) and box.calls == []
