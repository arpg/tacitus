"""The people a row involves (issue #405, step 3): the ledger's
item_people table and its one writer (ledger.write_people), the lodge's
people step on each creation path (people.lodge_links), the resident's
hand-off (links with no person until an owner pass fills them), the
owner's backfill (people.py link-items, a dry run by default), the readers
(people_of, items_of, the item context's people part and its view for a
hosted reader) and the item tree's R2 on person ids, with today's test as
the fallback and the basis logged. Made-up example.edu people; a pinned
clock; nothing reaches the real private directory."""
from __future__ import annotations

import builtins
import json
import os
import sqlite3
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import ledger  # noqa: E402
import remote_briefing  # noqa: E402,F401  (first: it puts botcore's own path in place)
import admissions_filter  # noqa: E402
import cases  # noqa: E402
import closure  # noqa: E402
import item_context as ic  # noqa: E402
import item_registry as R  # noqa: E402
import item_tree as IT  # noqa: E402
import owner_trust  # noqa: E402
import people as P  # noqa: E402
import preprocess  # noqa: E402
import project_store  # noqa: E402
import remote_llm  # noqa: E402

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=timezone.utc)
NOWS = "2026-03-10T12:00:00Z"
OWNER = "owner@example.edu"
ANA, BEN, CY, DEE = "ana.lima@example.edu", "ben.ito@example.edu", "cy.ode@example.edu", "dee.ray@example.org"
PORTAL = "noreply@portal.example.com"
# Every address, name and local part of the made-up world: none may reach
# an event, a log line or an output.
SECRETS = ("ana.lima", "ben.ito", "cy.ode", "dee.ray", "Ana Lima", "Ben Ito", "Cy Ode", "Eve Lane",
           "Graduate School", "portal.example")


def _rec(mid, conv, frm, name, participants, result):
    return {"key": mid, "id": mid, "conversation_id": conv, "received": "2026-03-09T10:00:00Z", "from": frm,
            "status": "ok", "keep_facts": {"participants": participants, "name": name}, "result": result}


LETTER = {"role": "request", "person": "Ana Lima", "kind": "recommendation", "destination": "",
          "due": "", "method": "portal", "destinations": [{"name": "Example Graduate School", "due": ""}]}
RECORDS = [
    _rec("m-ana", "c-ana", ANA, "Ana Lima", [ANA, OWNER, CY], {"state": "needs-reply", "letter": LETTER}),
    _rec("m-portal", "c-portal", PORTAL, "", [PORTAL, OWNER],
         {"state": "todo", "letter": dict(LETTER, destinations=[], destination="Example Graduate School")}),
    _rec("m-ben", "c-ben", BEN, "Ben Ito", [BEN, OWNER], {"state": "awaiting-reply"}),
]


def _index(recs=RECORDS) -> dict:
    out = {"by_id": {}, "by_conv": {}, "by_key": {}}
    for r in recs:
        out["by_id"][r["id"]] = r
        out["by_key"][r["key"]] = r
        out["by_conv"].setdefault(r["conversation_id"], []).append(r)
    return out


def _ledger(path: Path) -> Path:
    conn = sqlite3.connect(str(path))
    conn.executescript(ledger.SCHEMA)
    for m in ledger.MIGRATIONS:
        try:
            conn.execute(m)
        except sqlite3.OperationalError:
            pass
    conn.executescript(project_store.SCHEMA)
    for stmt in cases.SCHEMA:
        conn.execute(stmt)
    closure.ensure_schema(conn)
    conn.commit()
    conn.close()
    return path


def _style(path: Path) -> Path:
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE profiles (contact TEXT PRIMARY KEY, display_name TEXT DEFAULT '', "
                 "last_sent_at TEXT DEFAULT '')")
    conn.commit()
    conn.close()
    return path


@pytest.fixture
def world(tmp_path, monkeypatch):
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    priv.chmod(0o700)
    ea = tmp_path / "ea"
    (ea / "state").mkdir(parents=True)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setenv("EA_DIR", str(ea))
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)
    monkeypatch.setattr(remote_llm, "_owner", lambda: True)
    monkeypatch.setattr(ledger, "_is_owner", lambda: False)
    import resident_io
    monkeypatch.setattr(resident_io, "_via_child", lambda: False)
    monkeypatch.setattr(ledger, "DB_PATH", _ledger(tmp_path / "obligations-ledger.db"))
    import style_profiles
    monkeypatch.setattr(style_profiles, "DB_PATH", _style(tmp_path / "style-profiles.db"))
    (ea / "config").mkdir()
    (ea / "config" / "user-profile.json").write_text(json.dumps({"email": OWNER}))
    monkeypatch.setattr(admissions_filter, "STATE_FILE", priv / "admissions-filter.json")
    monkeypatch.setattr(ledger, "_now", lambda: NOWS)
    monkeypatch.setattr(closure, "_now", lambda: NOWS)
    monkeypatch.setattr(ledger, "_row_written", lambda *a, **k: None)
    monkeypatch.setattr(ledger, "_derive_conversation_id", lambda mid: f"conv-of-{mid}")
    monkeypatch.setattr(ledger, "_graph_cli", lambda *a: pytest.fail(f"a mail read: {a}"))
    monkeypatch.setattr(P, "_record_index", lambda: _index())
    monkeypatch.setattr(P, "_now", lambda: NOW)
    for k in ("EA_RUN_ID", "EA_PLUGIN_NAME", "EA_ROOM_PROJECT"):
        monkeypatch.delenv(k, raising=False)
    P.build(now=NOW)            # the store: the owner's own person to begin with
    return tmp_path


def resident(monkeypatch, on: bool = True) -> None:
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: not on)


def links(ref: str | None = None) -> list[tuple]:
    conn = sqlite3.connect(str(ledger.DB_PATH))
    try:
        q = "SELECT ref, role, ident, person_id IS NOT NULL, src, by FROM item_people"
        rows = conn.execute(q + (" WHERE ref = ?" if ref else "") + " ORDER BY ref, role, ident",
                            (ref,) if ref else ()).fetchall()
        return [tuple(r) for r in rows]
    finally:
        conn.close()


def pid_of(ref: str, role: str, ident: str) -> str | None:
    conn = sqlite3.connect(str(ledger.DB_PATH))
    try:
        r = conn.execute("SELECT person_id FROM item_people WHERE ref = ? AND role = ? AND ident = ?",
                         (ref, role, ident)).fetchone()
        return r[0] if r else None
    finally:
        conn.close()


def events(ref: str) -> list[dict]:
    conn = sqlite3.connect(str(ledger.DB_PATH))
    conn.row_factory = sqlite3.Row
    try:
        return [dict(dict(r), ev=json.loads(r["evidence"]) if r["evidence"] else {}) for r in conn.execute(
            "SELECT * FROM ledger_events WHERE entry_id = ? ORDER BY seq", (ref,))]
    finally:
        conn.close()


def store():
    return sqlite3.connect(str(Path(os.environ["EA_PRIVATE_DIR"]) / P.SHADOW_DIR / P.STORE_FILE))


def person_row(pid: str) -> tuple:
    conn = store()
    try:
        return conn.execute("SELECT kind, name_only, merged_into FROM persons WHERE id = ?", (pid,)).fetchone()
    finally:
        conn.close()


def dump_ledger() -> dict:
    conn = sqlite3.connect(str(ledger.DB_PATH))
    try:
        return {t: sorted(map(tuple, conn.execute(f"SELECT * FROM {t}").fetchall()))
                for t in ("ledger", "item_people", "ledger_events")}
    finally:
        conn.close()


def dump_store() -> dict:
    conn = store()
    try:
        return {t: sorted(map(tuple, conn.execute(f"SELECT * FROM {t}").fetchall()))
                for t in ("persons", "identifiers", "names", "proposals", "events")}
    finally:
        conn.close()


def no_secret(text: str) -> None:
    for s in SECRETS:
        assert s.lower() not in text.lower(), s


def cli(monkeypatch, capsys, *argv) -> tuple[int, dict]:
    monkeypatch.setattr(sys, "argv", ["ledger.py", *argv])
    rc = ledger.main()
    out = capsys.readouterr().out.strip().splitlines()
    return rc, json.loads(out[-1]) if out else {}


# ── the table and its one writer ─────────────────────────────────────

def test_the_table_comes_with_the_ledgers_migrations_and_one_writer_checks_every_link(world):
    conn = sqlite3.connect(str(ledger.DB_PATH))
    cols = [r[1] for r in conn.execute("PRAGMA table_info(item_people)")]
    assert cols == ["ref", "role", "ident", "person_id", "src", "at", "by"]
    conn.execute("INSERT INTO ledger (id, type, status, metadata, created_at, updated_at) "
                 "VALUES ('task-w1', 'task', 'open', '{}', ?, ?)", (NOWS, NOWS))
    for bad in ({"role": "boss", "ident": f"mail:{ANA}", "src": "header"},
                {"role": "asker", "ident": ANA, "src": "header"},
                {"role": "asker", "ident": f"mail:{ANA}", "src": "rumour"},
                {"role": "asker", "ident": f"mail:{ANA}", "src": "header", "person_id": "someone"}):
        with pytest.raises(ValueError):
            ledger.write_people(conn, "task-w1", add=[bad], actor="code:test")
    with pytest.raises(ValueError, match="no row"):
        ledger.write_people(conn, "task-none", add=[{"role": "asker", "ident": f"mail:{ANA}", "src": "header"}],
                            actor="code:test")
    assert links() == []
    # A lane's claim, then a header confirms it: the src rises, the writer stays.
    got = ledger.write_people(conn, "task-w1", add=[{"role": "asker", "ident": f"mail:{ANA}", "src": "assistant"}],
                              actor="lane:chat")
    assert got["added"] == 1
    got = ledger.write_people(conn, "task-w1", add=[{"role": "asker", "ident": f"mail:{ANA}", "src": "header",
                                                     "person_id": "p_0123456789abcdef"}], actor="code:test")
    assert (got["raised"], got["filled"]) == (1, 1)
    # Nothing lowers it, and a person once given stays.
    got = ledger.write_people(conn, "task-w1", add=[{"role": "asker", "ident": f"mail:{ANA}", "src": "assistant",
                                                     "person_id": "p_fedcba9876543210"}], actor="lane:chat")
    assert not got["people"]
    conn.commit()
    assert links("task-w1") == [("task-w1", "asker", f"mail:{ANA}", 1, "header", "lane:chat")]
    assert pid_of("task-w1", "asker", f"mail:{ANA}") == "p_0123456789abcdef"
    # Copied people stop at the cap.
    many = [{"role": "copied", "ident": f"mail:cc{i}@example.edu", "src": "header"}
            for i in range(ledger.PEOPLE_COPIED_MAX + 3)]
    assert ledger.write_people(conn, "task-w1", add=many, actor="code:test")["skipped"] == 3
    got = ledger.write_people(conn, "task-w1", remove=[("copied", "mail:cc0@example.edu")], actor="code:test")
    assert got["removed"] == 1
    conn.commit()
    conn.close()
    evs = [e for e in events("task-w1") if e["kind"] == "update"]
    assert [e["ev"]["verb"] for e in evs] == ["people"] * 4
    assert evs[1]["ev"]["people"]["raised"][0][:2] == ["asker", "mail"]
    no_secret(json.dumps([e["evidence"] for e in evs]))


# ── the lodge step on each creation path ─────────────────────────────

def _intake_item() -> dict:
    return {"message_id": "m-ana", "conversation_id": "AAAAAAAAAAAAc-ana-000001", "subject": "Letter please",
            "from": ANA, "from_name": "Ana Lima", "to": [OWNER], "cc": [CY], "body_preview": "Would you write?",
            "remote_record": {"state": "needs-reply", "needs_reply": True, "ask": "Write a letter.", "deadline": "",
                              "scheduling": "none", "letter": LETTER}}


def _intake() -> str:
    preprocess.update_ledger_from_analysis([], [], [], needs_response=[_intake_item()], scheduling_requests=[])
    conn = sqlite3.connect(str(ledger.DB_PATH))
    try:
        (rid,) = [r[0] for r in conn.execute("SELECT id FROM ledger WHERE source_message_id = 'm-ana'")]
    finally:
        conn.close()
    return rid


def test_intake_links_its_sender_its_cc_and_the_records_roles_with_codes_identity(world):
    rid = _intake()
    # The owner on the To line is never copied; the Cc is.
    assert links(rid) == [(rid, "about", "name:Ana Lima", 1, "record", "detector:needs-reply"),
                          (rid, "asker", f"mail:{ANA}", 1, "header", "detector:needs-reply"),
                          (rid, "copied", f"mail:{CY}", 1, "header", "detector:needs-reply"),
                          (rid, "owed_to", "name:Example Graduate School", 1, "record", "detector:needs-reply")]
    # The model named the letter's person; the thread's headers pair that
    # name with one address, so code links her: the same person as the asker.
    ana = pid_of(rid, "asker", f"mail:{ANA}")
    assert pid_of(rid, "about", "name:Ana Lima") == ana and person_row(ana)[:2] == ("person", 0)
    # The destination is an office owed the letter: a name-only service.
    school = pid_of(rid, "owed_to", "name:Example Graduate School")
    assert person_row(school)[:2] == ("service", 1)
    assert P.names_of(ana) == ["Ana Lima"]
    # One add event, with the links by role, kind and hash: never a name or an address.
    (add,) = [e for e in events(rid) if e["kind"] == "add"]
    assert sorted(x[0] for x in add["ev"]["people"]["added"]) == ["about", "asker", "copied", "owed_to"]
    assert [e["kind"] for e in events(rid)] == ["add"]
    no_secret(add["evidence"])


def _reopen(rid: str, frm: str, name: str, **item) -> list[dict]:
    """Close the row, reopen it on a newer message of its thread; the
    events the reopen wrote."""
    conn = sqlite3.connect(str(ledger.DB_PATH))
    conn.execute("UPDATE ledger SET status = 'completed', closed_at = '2026-03-09T12:00:00Z' WHERE id = ?", (rid,))
    conn.commit()
    conn.close()
    before = len(events(rid))
    item = {"message_id": "m-next", "received": "2026-03-10T09:00:00Z", "from": frm, "from_name": name, **item}
    assert preprocess._reopen_mail_row_if_newer(rid, item, {"description": "Needs response", "notes": "And me?"})
    return events(rid)[before:]


def test_a_row_reopened_by_another_person_gains_them_and_keeps_the_first(world):
    rid = _intake()
    had = links(rid)
    new = _reopen(rid, BEN, "Ben Ito", to=[OWNER, ANA], cc=[DEE])
    # Ana stays the first asker and is not also a copied person.
    assert links(rid) == sorted(had + [(rid, "asker", f"mail:{BEN}", 1, "header", "detector:intake"),
                                       (rid, "copied", f"mail:{DEE}", 1, "header", "detector:intake")])
    (ev,) = [e["ev"] for e in new if "people" in e["ev"]]
    assert ev["verb"] == "renew" and len(ev["people"]["added"]) == 2
    no_secret(json.dumps(new, default=str))


def test_a_wait_on_the_first_person_is_not_put_on_the_one_who_reopened_the_row(world):
    """The row's thread brief describes the thread before the new message."""
    rid = _intake()
    ledger.patch(rid, meta={"thread_brief": {"waiting_on_reply": {"since": "2026-03-08T09:00:00Z"}}},
                 actor="code:test")
    had = links(rid)
    _reopen(rid, BEN, "Ben Ito")
    assert links(rid) == sorted(had + [(rid, "asker", f"mail:{BEN}", 1, "header", "detector:intake")])


def test_a_row_reopened_by_the_same_person_keeps_its_people_as_they_are(world):
    rid = _intake()
    had = links(rid)
    new = _reopen(rid, ANA, "Ana Lima", to=[OWNER], cc=[DEE])
    assert links(rid) == had and not [e for e in new if "people" in e["ev"]]


def test_a_people_store_that_fails_never_stops_the_reopen(world, monkeypatch, capsys):
    rid = _intake()
    had = links(rid)

    def broken(*a, **k):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(ledger, "write_people", broken)
    _reopen(rid, BEN, "Ben Ito")
    assert links(rid) == had and ledger.get_entry(rid)["from_email"] == BEN
    no_secret(capsys.readouterr().err)


def test_a_name_the_threads_headers_do_not_pair_becomes_a_name_only_person_and_a_question(world):
    _intake()
    ana = P.person_for("mail", ANA)
    # The portal's notice names her too; its headers carry only the portal.
    for n, mid in enumerate(("m-portal", "m-portal")):
        ledger.lodge({"id": f"kept-portal{n}", "type": "deadline", "from_email": PORTAL,
                      "source_message_id": mid, "conversation_id": "c-portal", "description": "Reference due"},
                     by="detector:kept-mail", verb="kept", skip=ledger.INTAKE_SKIPS)
    about = [pid_of(f"kept-portal{n}", "about", "name:Ana Lima") for n in range(2)]
    assert about[0] and about[0] == about[1] and about[0] != ana       # one record, joined up, not linked
    assert person_row(about[0])[:2] == ("person", 1)
    conn = store()
    q = conn.execute("SELECT rule, status FROM proposals WHERE (a = ? AND b = ?) OR (a = ? AND b = ?)",
                     (about[0], ana, ana, about[0])).fetchall()
    conn.close()
    assert q == [("C4", "open")]                                        # joining them is the owner's question
    # The portal is an office or a system by its address's shape.
    assert P.kind_of(pid_of("kept-portal0", "asker", f"mail:{PORTAL}")) == "service"
    # A one-word name pairs with no one and makes a record of its own each time.
    for n in range(2):
        ledger.lodge({"id": f"task-one{n}", "type": "task", "from_email": PORTAL, "description": "Ref"},
                     by="detector:kept-mail", verb="kept", skip=ledger.INTAKE_SKIPS,
                     people={"record": {"letter": dict(LETTER, person="Ana", destinations=[])}})
    one = [pid_of(f"task-one{n}", "about", "name:Ana") for n in range(2)]
    assert all(one) and one[0] != one[1] and ana not in one


def test_the_work_counterpart_is_owed_only_when_it_is_not_the_asker(world):
    work = {"kind": "review", "role": "request", "counterpart": "Journal Office", "part": "", "item": "", "due": ""}
    ledger.lodge({"id": "task-rv1", "type": "task", "from_email": "eic@journal.example.org",
                  "from_name": "Journal Office", "description": "Review"}, by="detector:needs-reply", verb="intake",
                 skip=ledger.INTAKE_SKIPS, people={"record": {"work": work}})
    ledger.lodge({"id": "task-rv2", "type": "task", "from_email": "eic@journal.example.org",
                  "from_name": "Pat Editor", "description": "Review"}, by="detector:needs-reply", verb="intake",
                 skip=ledger.INTAKE_SKIPS, people={"record": {"work": work}})
    assert [r[1] for r in links("task-rv1")] == ["asker"]
    rv2 = {r[1]: r for r in links("task-rv2")}
    assert set(rv2) == {"asker", "owed_to"} and rv2["owed_to"][2] == "name:Journal Office"
    assert P.kind_of(pid_of("task-rv2", "owed_to", "name:Journal Office")) == "service"


def test_add_entry_a_case_row_and_a_waiting_row_each_link_from_their_own_data(world):
    assert ledger.add_entry("sched-ae1", "scheduling", "Coffee", from_email=BEN, from_name="Ben Ito",
                            conversation_id="c-ae1", actor="detector:scheduling")
    assert links("sched-ae1") == [("sched-ae1", "asker", f"mail:{BEN}", 1, "header", "detector:scheduling")]
    # A work case's row: the sender of the message the case read.
    conn = sqlite3.connect(str(ledger.DB_PATH))
    conn.row_factory = sqlite3.Row
    cases.ensure_schema(conn)
    cid = cases.ensure_case(conn, "letter", "Ana Lima", ANA, actor="code:test")
    case_row = conn.execute("SELECT * FROM cases WHERE id = ?", (cid,)).fetchone()
    lid = cases._new_row(conn, case_row, "Example Graduate School", "", message_id="m-portal",
                         sender=PORTAL, actor="code:cases")
    conn.commit()
    conn.close()
    got = {(r[1], r[2]): r[4] for r in links(lid)}
    assert got[("asker", f"mail:{PORTAL}")] == "header" and got[("about", "name:Ana Lima")] == "record"
    # A row that waits: the other side is waited on, by structure.
    ledger.lodge({"id": "task-wt1", "type": "task", "from_email": BEN, "source_message_id": "m-ben",
                  "conversation_id": "c-ben", "description": "Ben owes the data"}, by="detector:needs-reply",
                 verb="intake", skip=ledger.INTAKE_SKIPS)
    wt = {r[1]: r[4] for r in links("task-wt1")}
    assert wt == {"asker": "header", "waiting_on": "code"}


def test_a_lodge_may_leave_the_step_out_only_by_name_with_its_reason(world):
    with pytest.raises(ValueError, match="reason"):
        ledger.lodge({"id": "task-s1", "type": "task", "from_email": BEN}, by="code:test", skip={"people": " "})
    ledger.lodge({"id": "task-s1", "type": "task", "from_email": BEN}, by="code:test",
                 skip={"people": "a test", "row_written": "a test"})
    assert links("task-s1") == []
    assert "people" in ledger.LODGE_STEPS


# ── the resident's hand-off ──────────────────────────────────────────

def test_a_resident_lodge_writes_the_lanes_claims_with_no_person_and_the_owner_pass_fills_them(
        world, monkeypatch, capsys):
    resident(monkeypatch)
    with pytest.raises(P.NotOwner):
        P.person_for("mail", BEN)
    rc, out = cli(monkeypatch, capsys, "add", "--id", "task-r1", "--type", "task", "--description", "Lab data",
                  "--from-email", DEE, "--person", "about:Eve Lane", "--person", f"copied:{ANA}",
                  "--person", "waiting_on:Gus", "--actor", "lane:chat")
    assert rc == 0, out
    rc, out = cli(monkeypatch, capsys, "add", "--id", "task-r2", "--type", "task", "--person", "boss:Eve Lane")
    assert rc == 1 and "ROLE" in out["error"]
    assert links("task-r1") == [("task-r1", "about", "name:Eve Lane", 0, "assistant", "lane:chat"),
                                ("task-r1", "asker", f"mail:{DEE}", 0, "assistant", "lane:chat"),
                                ("task-r1", "copied", f"mail:{ANA}", 0, "assistant", "lane:chat"),
                                ("task-r1", "waiting_on", "name:Gus", 0, "assistant", "lane:chat")]
    # The nightly build, as the owner, fills what a person can be found for.
    resident(monkeypatch, False)
    rep = P.build(now=NOW)
    assert rep["links"] == {"rows": 1, "links": 4, "filled": 3, "removed": 0, "unresolved": 1}
    got = {r[1]: r for r in links("task-r1")}
    assert got["asker"][3] == got["copied"][3] == got["about"][3] == 1 and got["waiting_on"][3] == 0
    assert all(r[4] == "assistant" for r in got.values())               # a lane's claim keeps its source
    eve = pid_of("task-r1", "about", "name:Eve Lane")
    assert person_row(eve)[:2] == ("person", 1)                          # the person it is about: a record at once
    # An address the lane typed with no message behind it is a person on
    # the lane's word until a header confirms it.
    conn = store()
    assert conn.execute("SELECT src FROM identifiers WHERE ident = ?", (f"mail:{ANA}",)).fetchone() == ("assistant",)
    conn.close()
    fill = [e for e in events("task-r1") if e["kind"] == "update"]
    assert len(fill) == 1 and fill[0]["ev"]["verb"] == "fill" and fill[0]["actor"] == "code:build"
    assert "the rows' links with no person yet" in "\n".join(P.build_lines(rep))
    # A second pass changes nothing.
    assert P.build(now=NOW)["links"]["filled"] == 0


def test_a_lanes_claim_never_outranks_the_headers(world, monkeypatch, capsys):
    resident(monkeypatch)
    rc, _ = cli(monkeypatch, capsys, "add", "--id", "task-c1", "--type", "task", "--description", "Data",
                "--from-email", BEN, "--source-message-id", "m-ben", "--conversation-id", "c-ben",
                "--person", f"asker:{DEE}", "--person", f"copied:{BEN}", "--actor", "lane:chat")
    assert rc == 0
    resident(monkeypatch, False)
    rep = P.link_items(apply=True, now=NOW)
    assert rep["raised"] >= 1
    got = {(r[1], r[2]): r[4] for r in links("task-c1")}
    # The record shows the message came from Ben: the header confirms the
    # sender and his waiting role; the lane's claims stay its own.
    assert got[("asker", f"mail:{BEN}")] == "header" and got[("waiting_on", f"mail:{BEN}")] == "code"
    assert got[("asker", f"mail:{DEE}")] == "assistant" and got[("copied", f"mail:{BEN}")] == "assistant"
    stand = {(x["role"], x["ident"]): x["standing"] for x in P.people_of("task-c1")}
    assert stand[("asker", f"mail:{BEN}")] and stand[("waiting_on", f"mail:{BEN}")]
    assert not stand[("asker", f"mail:{DEE}")] and not stand[("copied", f"mail:{BEN}")]


# ── the backfill ─────────────────────────────────────────────────────

def _old_rows() -> None:
    """Rows from before the step: no links (one add event with no actor)."""
    conn = sqlite3.connect(str(ledger.DB_PATH))
    conn.execute("INSERT INTO ledger_events (ts, entry_id, kind, actor) VALUES (?, 'task-old5', 'add', NULL)",
                 (NOWS,))
    for rid, fe, fn, mid, conv, typ in (
            ("response-old1", ANA, "Ana Lima", "m-ana", "c-ana", "response_needed"),
            ("kept-old2", PORTAL, "", "m-portal", "c-portal", "deadline"),
            ("task-old3", BEN, "Ben Ito", "m-ben", "c-ben", "waiting"),
            ("task-old4", "", "", "", "", "task"),
            ("task-old5", DEE, "", "", "", "task")):
        conn.execute("INSERT INTO ledger (id, type, status, description, from_email, from_name, source_message_id, "
                     "conversation_id, metadata, created_at, updated_at) VALUES (?,?, 'open', 'd', ?,?,?,?, '{}', ?, ?)",
                     (rid, typ, fe, fn, mid, conv, NOWS, NOWS))
    conn.commit()
    conn.close()


def test_the_backfill_dry_run_writes_nothing_and_the_run_is_idempotent(world, monkeypatch, capsys):
    _old_rows()
    before_l, before_s = dump_ledger(), dump_store()
    written = []
    real_os_open, real_connect, real_open = os.open, sqlite3.connect, builtins.open

    def os_open(path, flags, *a, **k):
        if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND):
            written.append(str(path))
        return real_os_open(path, flags, *a, **k)

    def connect(target, *a, **k):
        if str(target) != P.DRY_RUN_DB and "mode=ro" not in str(target):
            written.append(str(target))
        return real_connect(target, *a, **k)

    def b_open(file, mode="r", *a, **k):
        if set(mode) & set("wax+"):
            written.append(str(file))
        return real_open(file, mode, *a, **k)
    monkeypatch.setattr(os, "open", os_open)
    monkeypatch.setattr(sqlite3, "connect", connect)
    monkeypatch.setattr(builtins, "open", b_open)
    dry = P.link_items(now=NOW)
    assert P.main(["link-items"]) == 0 and P.main(["link-items", "--dry-run", "--json"]) == 0
    monkeypatch.setattr(os, "open", real_os_open)
    monkeypatch.setattr(sqlite3, "connect", real_connect)
    monkeypatch.setattr(builtins, "open", real_open)
    assert not written and dump_ledger() == before_l and dump_store() == before_s
    out = capsys.readouterr().out
    assert "nothing was written" in out
    no_secret(out)
    assert dry["dry_run"] and dry["rows"] == 5 and dry["rows_with_sender"] == 4 and dry["rows_with_record"] == 3
    assert dry["by_role"] == {"asker": 4, "owed_to": 2, "waiting_on": 1, "copied": 1, "about": 2}
    # The run writes what the dry run said, and a second run nothing.
    run = P.link_items(apply=True, now=NOW)
    assert {k: run[k] for k in ("links_added", "by_role", "by_src", "rows_changed")} == \
        {k: dry[k] for k in ("links_added", "by_role", "by_src", "rows_changed")}
    assert len(links()) == run["links_added"] and all(r[3] for r in links())
    marked = [e for e in events("response-old1") if e["kind"] == "update"]
    assert len(marked) == 1 and marked[0]["ev"]["backfill"] is True and marked[0]["ev"]["verb"] == "link-items"
    assert marked[0]["actor"] == "code:link-items"
    no_secret(json.dumps([e["evidence"] for r in ("response-old1", "kept-old2", "task-old3", "task-old5")
                          for e in events(r)]))
    snap = dump_ledger(), dump_store()
    again = P.link_items(apply=True, now=NOW)
    assert again["links_added"] == again["rows_changed"] == again["filled"] == 0
    assert (dump_ledger(), dump_store()) == snap
    # The sender of a row from intake is a header; a waiting row waits on Ben.
    got = {(r[0], r[1]): r[4] for r in links()}
    assert got[("response-old1", "asker")] == "header" and got[("task-old3", "waiting_on")] == "code"
    assert got[("task-old5", "asker")] == "assistant"                   # no message behind it: a lane's word


def test_the_backfill_without_a_store_links_with_no_person(world, monkeypatch):
    _old_rows()
    os.remove(Path(os.environ["EA_PRIVATE_DIR"]) / P.SHADOW_DIR / P.STORE_FILE)
    rep = P.link_items(apply=True, now=NOW)
    assert rep["store"] == "none" and rep["links_added"] > 0
    assert all(r[3] == 0 for r in links())
    assert "run `people.py build` first" in "\n".join(P.link_lines(rep))
    assert not (Path(os.environ["EA_PRIVATE_DIR"]) / P.SHADOW_DIR / P.STORE_FILE).exists()


def test_the_backfill_and_the_readers_refuse_a_resident_process(world, monkeypatch, capsys):
    resident(monkeypatch)
    for fn in (lambda: P.link_items(), lambda: P.people_of("x"), lambda: P.items_of("p_0123456789abcdef")):
        with pytest.raises(P.NotOwner):
            fn()
    assert P.main(["link-items"]) == 2
    assert P.people_part(["x"]) is None


# ── the readers ──────────────────────────────────────────────────────

def _item_with_parts(conn) -> tuple[str, str]:
    ledger.lodge({"id": "item-l1", "type": "item", "description": "Letter for a student"}, by="code:test",
                 item_type=True, conn=conn, skip={"people": "the test writes them", "row_written": "a test",
                                                  "placement": "a test"})
    ledger.lodge({"id": "task-p1", "type": "task", "description": "Portal one"}, by="code:test", conn=conn,
                 parent_id="item-l1", skip={"people": "the test writes them", "row_written": "a test",
                                            "placement": "a test"})
    return "item-l1", "task-p1"


def test_people_of_an_item_takes_its_parts_and_a_part_shows_the_items_asker_and_about(world):
    conn = sqlite3.connect(str(ledger.DB_PATH))
    conn.row_factory = sqlite3.Row
    item, part = _item_with_parts(conn)
    ana = P.ensure_ident("mail", ANA, name_form="Ana Lima")
    school = P.ensure_service(name_form="Example Graduate School")
    ledger.write_people(conn, item, add=[{"role": "asker", "ident": f"mail:{ANA}", "src": "header", "person_id": ana},
                                         {"role": "about", "ident": "name:Ana Lima", "src": "record",
                                          "person_id": ana}], actor="code:test")
    ledger.write_people(conn, part, add=[{"role": "owed_to", "ident": "name:Example Graduate School",
                                          "src": "case", "person_id": school},
                                         {"role": "copied", "ident": f"mail:{CY}", "src": "header"}],
                        actor="code:test")
    conn.commit()
    conn.close()
    got = [(x["ref"], x["role"], x["person"], x["part"], x["from_item"]) for x in P.people_of(item)]
    assert got == [(item, "asker", ana, False, False), (item, "about", ana, False, False),
                   (part, "owed_to", school, True, False), (part, "copied", None, True, False)]
    assert [(x["role"], x["from_item"]) for x in P.people_of(item, parts=False)] == [("asker", False),
                                                                                     ("about", False)]
    mine = [(x["ref"], x["role"], x["from_item"]) for x in P.people_of(part)]
    assert mine == [(item, "asker", True), (item, "about", True), (part, "owed_to", False),
                    (part, "copied", False)]
    # items_of: every row a person is on, by role.
    assert P.items_of(ana) == [{"ref": item, "role": "about", "src": "record"},
                               {"ref": item, "role": "asker", "src": "header"}]
    assert P.items_of(ana, roles=["about"]) == [{"ref": item, "role": "about", "src": "record"}]
    # A link no pass has filled yet is found by the person's identifier.
    cy = P.ensure_ident("mail", CY)
    assert P.items_of(cy) == [{"ref": part, "role": "copied", "src": "header"}]
    # Merges are followed: the person after a merge holds both.
    P.merge(cy, ana, by="owner:test", now=NOW)
    assert {x["ref"] for x in P.items_of(ana)} == {item, part}


def test_the_hosted_view_of_a_kept_items_people_is_a_role_and_a_reference_never_an_address(world, monkeypatch):
    for rid, level in (("response-k1", "Kept on your machine"), ("response-f1", "Facts only"),
                       ("response-n1", "")):
        ledger.lodge({"id": rid, "type": "response_needed", "from_email": ANA, "from_name": "Ana Lima",
                      "source_message_id": "m-ana", "conversation_id": f"conv-{rid}", "description": "Letter",
                      "metadata": {"kept_level": level} if level else {}},
                     by="detector:needs-reply", verb="intake", skip=ledger.INTAKE_SKIPS)
    conn = sqlite3.connect(str(ledger.DB_PATH))
    try:
        rows = {r: ledger.get_entry(r) for r in ("response-k1", "response-f1", "response-n1")}
        snap = R.Snap(today=date(2026, 3, 10), rows=rows)
        kept = ic.for_item(("row", "response-k1"), purpose="review", reader="hosted", snap=snap, conn=conn,
                           records=False)
        facts = ic.for_item(("row", "response-f1"), purpose="review", reader="hosted", snap=snap, conn=conn,
                            records=False)
        full = ic.for_item(("row", "response-n1"), purpose="review", reader="hosted", snap=snap, conn=conn,
                           records=False)
        mine = ic.for_item(("row", "response-k1"), purpose="plan", reader="local", snap=snap, conn=conn,
                           records=False)
    finally:
        conn.close()
    ana = P.person_for("mail", ANA)
    part = kept.parts["people"]
    assert part.source == "people" and part.gaps == ("no VIP, keep-list membership or tone line",)
    assert {(x["role"], x["person"], x["name"], x["kind"]) for x in part.data["links"]} >= \
        {("asker", ana, "Ana Lima", "person"), ("about", ana, "Ana Lima", "person")}
    assert all("@" not in json.dumps(x) for x in part.data["links"])
    assert kept.views["people"] == "fixed line"
    assert kept.packed["people"] == {"links": [{"role": x["role"], "person": x["person"], "row": "response-k1"}
                                               for x in part.data["links"]]}
    assert facts.views["people"] == "facts"
    assert all(set(x) <= {"role", "person", "row", "name", "kind", "src"} for x in facts.packed["people"]["links"])
    assert "Ana Lima" in json.dumps(facts.packed["people"]["links"])
    assert full.views["people"] == "full" and full.packed["people"]["links"]
    assert mine.views["people"] == "full"
    # Outside the owner's process the part keeps its gap and carries no links.
    resident(monkeypatch)
    conn = sqlite3.connect(str(ledger.DB_PATH))
    try:
        bare = ic.for_item(("row", "response-k1"), purpose="review", reader="hosted", snap=snap, conn=conn,
                           records=False)
    finally:
        conn.close()
    assert "links" not in bare.parts["people"].data and bare.packed["people"] == {}
    assert bare.parts["people"].source == "ledger"


def test_counterparts_take_a_service_only_through_about_and_never_the_owner(world):
    rid = _intake()
    ledger.lodge({"id": "kept-portal0", "type": "deadline", "from_email": PORTAL, "source_message_id": "m-portal",
                  "conversation_id": "c-portal", "description": "Reference due"},
                 by="detector:kept-mail", verb="kept", skip=ledger.INTAKE_SKIPS)
    ledger.lodge({"id": "task-me", "type": "task", "from_email": OWNER, "description": "Mine"},
                 by="detector:needs-reply", verb="intake", skip=ledger.INTAKE_SKIPS)
    conn = sqlite3.connect(str(ledger.DB_PATH))
    try:
        got = P.counterparts(conn)
    finally:
        conn.close()
    ana = P.person_for("mail", ANA)
    assert got[rid] == {ana}                          # the destination is a service on owed_to: left out
    about = pid_of("kept-portal0", "about", "name:Ana Lima")
    assert got["kept-portal0"] == {about}             # the portal itself is a service asker: left out
    assert "task-me" not in got                       # the owner is no one's counterpart


# ── the item tree's R2 on person ids ─────────────────────────────────

def _r2_world(pids):
    import test_item_tree as T
    x = T.row("response-x", "Quarterly budget revision for the rover grant", "conv-x", sender="alex@example.org")
    y = T.row("response-y", "Budget revision for the rover grant, second pass", "conv-y",
              sender="sam@example.org", age=10)
    every = [x, y] + T.filler()
    snap = R.Snap(today=T.TODAY, now=T.NOW, rows={"response-x": x, "response-y": y})
    corpus = IT.Corpus.from_rows(every, pids=pids)
    return IT.placements(IT.derive(snap), snap, corpus, now=T.NOW), x, y, T


def test_r2_by_person_when_both_rows_have_people_else_todays_test_and_the_basis_is_logged(tmp_path):
    # Two senders, no shared token: today's test finds no counterpart.
    found, x, y, T = _r2_world(None)
    assert found == []
    # The people store knows them as one person: an offer found only by person.
    found, *_ = _r2_world({"response-x": {"p_aaaaaaaaaaaaaaaa"}, "response-y": {"p_aaaaaaaaaaaaaaaa"}})
    assert found == [{"code": "offer", "rule": "r2", "key": "row:response-x", "with": "row:response-y",
                      "basis": "person_only"}]
    # People on one row only: today's test stands, no basis.
    found, *_ = _r2_world({"response-x": {"p_aaaaaaaaaaaaaaaa"}})
    assert found == []
    # The same sender: the tokens match; with people on both, a shared person
    # agrees (basis person), different people keep them apart.
    same = dict(y, from_email="alex@example.org")
    tokens = IT.placements(*_tree(T, x, same), now=T.NOW)
    assert tokens == [{"code": "offer", "rule": "r2", "key": "row:response-x", "with": "row:response-y"}]
    agree = IT.placements(*_tree(T, x, same, {"response-x": {"p_a"}, "response-y": {"p_a", "p_b"}}), now=T.NOW)
    assert agree == [dict(tokens[0], basis="person")]
    apart = IT.placements(*_tree(T, x, same, {"response-x": {"p_a"}, "response-y": {"p_b"}}), now=T.NOW)
    assert apart == [{"code": "apart", "rule": "r2", "key": "row:response-x", "with": "row:response-y",
                      "basis": "person"}]
    # The log keeps the basis; the report counts each, a line with none as
    # the name tokens'.
    log = tmp_path / "item-tree" / "shadow.jsonl"
    old = IT.append(tokens, day="2026-11-19", at=T.NOW - 86400, state={}, path=log)
    lines = IT.append(agree + apart, day="2026-11-20", at=T.NOW, state={}, path=log)
    assert all(set(r) <= set(IT.LINE_KEYS) for r in old + lines)
    assert [r.get("basis") for r in old + lines] == [None, "person", "person"]
    rep = IT.report(2, today=date(2026, 11, 20), path=log)
    assert rep["r2_basis"] == {"tokens": 1, "person": 1, "person_only": 0, "apart": 1}
    assert rep["placed"]["apart"] == {"r2": 1}


def _tree(T, x, y, pids=None):
    snap = R.Snap(today=T.TODAY, now=T.NOW, rows={x["id"]: x, y["id"]: y})
    return IT.derive(snap), snap, IT.Corpus.from_rows([x, y] + T.filler(), pids=pids)


def test_the_tree_reads_person_ids_from_the_links_in_an_owner_process(world, monkeypatch):
    _intake()
    conn = IT._led.guarded_connect(ledger.DB_PATH, read_only=True)
    try:
        corpus = IT.read_corpus(conn)
        sig = IT.read_signature(conn)
    finally:
        conn.close()
    ana = P.person_for("mail", ANA)
    assert ana in set().union(*corpus.pids.values()) and corpus.by["pid"][ana]
    assert sig[-1][0] == len(links())
    resident(monkeypatch)
    conn = IT._led.guarded_connect(ledger.DB_PATH, read_only=True)
    try:
        assert IT.read_corpus(conn).pids == {}
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
