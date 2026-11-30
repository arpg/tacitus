"""people.py, the store: the build from made-up sources, links by proof
only, questions recorded and never applied, idempotence and a later run,
a stopped build resumed, merge and unmerge with their events and what a
merge would carry, the lookups, the pace of the questions on a pinned
clock, a person an item is about, file modes, the dry run, the resident
refused, the shadow's comparison, and no name or address in any output.
Made-up example.edu people; nothing reaches the real private directory."""
from __future__ import annotations

import builtins
import json
import os
import re
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import ledger  # noqa: E402
import remote_briefing  # noqa: E402,F401  (first: it puts botcore's own path in place)
import admissions_filter  # noqa: E402
import autonomy_tiers  # noqa: E402
import cases  # noqa: E402
import owner_trust  # noqa: E402
import people as P  # noqa: E402
import privacy_rules  # noqa: E402
import project_store  # noqa: E402
import remote_llm  # noqa: E402

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=timezone.utc)
CY_OID = "11111111-2222-3333-4444-555555555555"
# Every name and local part of the made-up world: none may reach an output.
TOKENS = ("ana", "lima", "alima", "ben", "ito", "cy", "ode", "dee", "ray", "noreply", "quinn", "harper", "eve",
          "lane", "example")


# ── the made-up world ────────────────────────────────────────────────

ROWS = [
    # id, from_email, from_name, status
    ("r1", "ana.lima@example.edu", "Ana Lima", "open"),
    ("r2", "Ana.Lima@Example.edu", "Ana Lima", "open"),
    ("r3", "alima@mail.example.org", "Ana Lima", "completed"),
    ("r4", "ben.ito@example.edu", "Ben Ito", "completed"),
    ("r5", "ben.ito@cs.example.edu", "", "completed"),
    ("r6", "noreply@portal.example.edu", "", "open"),
    ("r7", "owner@example.edu", "", "completed"),
    ("r8", "cy.ode@example.edu", "Cy Ode", "open"),
    ("r9", "dee.ray@example.edu", "Dee Ray", "open"),
]


def _ledger(path: Path, rows=ROWS) -> Path:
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
    for rid, fe, fn, status in rows:
        _row(conn, rid, fe, fn, status)
    conn.execute("INSERT INTO people (email, name, aliases, created_at, updated_at) VALUES (?,?,?,?,?)",
                 ("dee.ray@example.edu", "Dee Ray", "", "2026-03-01T00:00:00Z", "2026-03-01T00:00:00Z"))
    conn.commit()
    conn.close()
    return path


def _row(conn, rid, fe, fn, status="open"):
    conn.execute("INSERT INTO ledger (id, type, status, description, from_email, from_name, metadata, "
                 "date_identified, created_at, updated_at) VALUES (?, 'response_needed', ?, 'd', ?, ?, '{}', "
                 "'2026-03-01', '2026-03-01T00:00:00Z', '2026-03-01T00:00:00Z')", (rid, status, fe, fn))


def _style(path: Path) -> Path:
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE profiles (contact TEXT PRIMARY KEY, display_name TEXT DEFAULT '', "
                 "last_sent_at TEXT DEFAULT '')")
    conn.execute("INSERT INTO profiles VALUES ('ana@home.example.net', 'Ana Lima', '2026-02-01')")
    conn.commit()
    conn.close()
    return path


def _chats(with_mail: bool = True) -> list:
    return [{"chat_id": "chat-1", "chat_type": "oneOnOne", "display_name": "Cy Ode",
             "email": "cy.ode@example.edu" if with_mail else "", "userId": CY_OID, "messages": []}]


@pytest.fixture
def world(tmp_path, monkeypatch):
    priv = tmp_path / "private"
    store = priv / remote_llm.STORE_DIRNAME
    store.mkdir(parents=True, mode=0o700)
    priv.chmod(0o700)
    (store / "engaged.json").write_text(json.dumps({"version": 1, "people": {
        "ana.lima@example.edu": "2026-02-20T10:00:00Z"}}))
    (store / "engaged.json").chmod(0o600)
    ea = tmp_path / "ea"
    (ea / "state").mkdir(parents=True)
    (ea / "state" / "briefing-latest.json").write_text(json.dumps({"recent_teams_dms": {"chats": _chats()}}))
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
    import mail_tagger
    monkeypatch.setattr(mail_tagger, "_user_addresses", lambda: {"owner@example.edu"})
    monkeypatch.setattr(admissions_filter, "_user_addresses", lambda: {"owner@home.example.com"})
    monkeypatch.setattr(admissions_filter, "STATE_FILE", priv / "admissions-filter.json")
    return tmp_path


def _write_owner_json(path: Path, data: dict) -> None:
    owner_trust.write_owner_file(path, json.dumps(data).encode(), mode=0o600)


def _db(world) -> sqlite3.Connection:
    return sqlite3.connect(str(world / "private" / P.SHADOW_DIR / P.STORE_FILE))


def _dump(world) -> dict:
    conn = _db(world)
    try:
        return {t: sorted(map(tuple, conn.execute(f"SELECT * FROM {t}").fetchall()))
                for t in ("persons", "identifiers", "names", "facts", "proposals", "vetoes", "events", "meta")}
    finally:
        conn.close()


def _pid(addr: str) -> str:
    return P.person_for("mail", addr)


def _clean(text: str) -> None:
    low = text.lower()
    assert "@" not in low
    for tok in TOKENS:
        assert not re.search(rf"\b{tok}\b", low), tok


def _questions(world) -> list:
    conn = _db(world)
    try:
        return conn.execute("SELECT id, a, b, rule, rules, status FROM proposals ORDER BY id").fetchall()
    finally:
        conn.close()


def _question(world, a_addr: str, b_addr: str) -> int:
    pair = sorted((_pid(a_addr), _pid(b_addr)))
    return next(q[0] for q in _questions(world) if [q[1], q[2]] == pair)


def _add_row(rid, fe, fn="", status="open"):
    conn = sqlite3.connect(str(ledger.DB_PATH))
    _row(conn, rid, fe, fn, status)
    conn.commit()
    conn.close()


# ── the build ────────────────────────────────────────────────────────

def test_the_build_gives_every_identifier_one_person_and_links_only_by_proof(world):
    rep = P.build(now=NOW)
    assert rep["store"] == "created" and not rep["dry_run"]
    # P1: case and spacing are one identifier.
    assert _pid("ana.lima@example.edu") == _pid(" <Ana.Lima@Example.EDU> ") is not None
    # P2: one Teams object with an id and an address.
    assert P.person_for("teams", CY_OID) == _pid("cy.ode@example.edu") is not None
    # self: the owner's addresses are one person of kind self.
    me = _pid("owner@example.edu")
    assert me == _pid("owner@home.example.com") and P.kind_of(me) == "self"
    # Names, a sibling host and an address a lane typed never link.
    assert len({_pid("ana.lima@example.edu"), _pid("alima@mail.example.org"), _pid("ana@home.example.net")}) == 3
    assert _pid("ben.ito@example.edu") != _pid("ben.ito@cs.example.edu")
    assert P.kind_of(_pid("noreply@portal.example.edu")) == "service"
    assert P.kind_of(_pid("dee.ray@example.edu")) == "person"
    assert P.person_for("mail", "nobody@example.edu") is None and P.person_for("mail", "Ana Lima") is None
    w = rep["writes"]
    assert w["links"] == {"P1": 8, "P2": 1, "self": 2}
    assert w["identifiers"] == 11 and w["persons"] == 9 and w["merges_by_proof"] == 0
    after = rep["after"]
    assert after["people"] == 9 and after["kinds"] == {"person": 7, "service": 1, "self": 1}
    assert after["two_or_more_identifiers"] == 2 and after["identifiers"] == {"mail": 10, "teams": 1}
    assert after["org"] == {t: 0 for t in P.ORG_TABLES} and after["facts"] == 0
    conn = _db(world)
    src = dict(conn.execute("SELECT ident, src FROM identifiers").fetchall())
    assert src["mail:owner@example.edu"] == "owner" and src["mail:dee.ray@example.edu"] == "header"
    conn.close()


def test_every_question_is_recorded_open_and_none_is_applied(world):
    P.build(now=NOW)
    qs = _questions(world)
    assert {q[5] for q in qs} == {"open"}
    by_pair = {frozenset((q[1], q[2])): (q[3], q[4]) for q in qs}
    ana, alima, home = _pid("ana.lima@example.edu"), _pid("alima@mail.example.org"), _pid("ana@home.example.net")
    for x, y in ((ana, alima), (ana, home), (alima, home)):
        assert by_pair[frozenset((x, y))] == ("C1", "C1")
    assert by_pair[frozenset((_pid("ben.ito@example.edu"), _pid("ben.ito@cs.example.edu")))] == ("C2", "C2")
    assert len(qs) == 4
    conn = _db(world)
    assert conn.execute("SELECT COUNT(*) FROM persons WHERE merged_into IS NOT NULL").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM events WHERE kind = 'merge'").fetchone()[0] == 0
    conn.close()


def test_a_second_build_changes_nothing(world):
    P.build(now=NOW)
    before = _dump(world)
    rep = P.build(now=NOW + timedelta(days=1))
    assert _dump(world) == before
    w = rep["writes"]
    assert w["persons"] == w["identifiers"] == w["names"] == w["proposals"]["pairs"] == 0
    assert w["proposals_known"] == 4 and rep["store"] == "present"


def test_a_later_build_adds_new_identifiers_and_questions_and_drops_no_one(world):
    P.build(now=NOW)
    people_before = {r[0] for r in _dump(world)["persons"]}
    _add_row("r20", "eve.lane@example.edu", "Ana Lima")
    conn = sqlite3.connect(str(ledger.DB_PATH))
    conn.execute("DELETE FROM ledger WHERE id = 'r9'")
    conn.execute("DELETE FROM people")
    conn.commit()
    conn.close()
    rep = P.build(now=NOW + timedelta(days=1))
    assert rep["writes"]["persons"] == 1 and rep["writes"]["identifiers"] == 1
    # The same full name on a fourth address: three new questions, each to one whole person.
    assert rep["writes"]["proposals"] == {"pairs": 3, "C1": 3, "C2": 0, "C3": 0, "C5": 0, "C4": 0}
    assert {r[0] for r in _dump(world)["persons"]} >= people_before
    assert _pid("dee.ray@example.edu") is not None


def test_a_lanes_address_a_header_confirms_is_raised_never_lowered(world):
    conn = sqlite3.connect(str(ledger.DB_PATH))
    conn.execute("DELETE FROM ledger WHERE id = 'r9'")
    conn.commit()
    conn.close()
    P.build(now=NOW)
    db = _db(world)
    assert db.execute("SELECT src FROM identifiers WHERE ident = 'mail:dee.ray@example.edu'").fetchone()[0] == "assistant"
    db.close()
    _add_row("r9", "dee.ray@example.edu", "Dee Ray")
    rep = P.build(now=NOW + timedelta(days=1))
    assert rep["writes"]["src_raised"] == 1
    db = _db(world)
    assert db.execute("SELECT src FROM identifiers WHERE ident = 'mail:dee.ray@example.edu'").fetchone()[0] == "header"
    assert db.execute("SELECT COUNT(*) FROM events WHERE kind = 'src'").fetchone()[0] == 1
    db.close()


def test_a_build_stopped_between_batches_resumes_to_the_same_store(world, monkeypatch):
    real = P._apply_person
    calls = {"n": 0}

    def flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] == 5:
            raise RuntimeError("stopped")
        return real(*a, **k)
    monkeypatch.setattr(P, "_apply_person", flaky)
    with pytest.raises(RuntimeError, match="stopped"):
        P.build(now=NOW, batch=2)
    # The two whole batches before the stop are in; nothing of the third.
    conn = _db(world)
    assert conn.execute("SELECT COUNT(*) FROM persons").fetchone()[0] == 4
    assert conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 0
    conn.close()
    monkeypatch.setattr(P, "_apply_person", real)
    rep = P.build(now=NOW, batch=2)
    assert rep["after"]["people"] == 9 and rep["after"]["identifiers"] == {"mail": 10, "teams": 1}
    assert rep["after"]["proposals"]["open"] == 4 and rep["writes"]["persons"] == 5


def test_the_dry_run_says_what_a_build_would_write_and_writes_nothing(world, monkeypatch, capsys):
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
    dry = P.build(dry_run=True, now=NOW)
    assert not written and not (world / "private" / P.SHADOW_DIR).exists()
    assert dry["dry_run"] and dry["store"] == "none"
    monkeypatch.setattr(os, "open", real_os_open)
    monkeypatch.setattr(sqlite3, "connect", real_connect)
    monkeypatch.setattr(builtins, "open", real_open)
    real = P.build(now=NOW)
    assert dry["writes"] == real["writes"] and dry["after"] == real["after"]
    # Over a built store, the dry run reads it and still writes nothing.
    _add_row("r20", "eve.lane@example.edu")
    before = _dump(world)
    again = P.build(dry_run=True, now=NOW)
    assert again["store"] == "present" and again["writes"]["identifiers"] == 1 and _dump(world) == before
    assert P.main(["build", "--dry-run"]) == 0 and _dump(world) == before
    assert "nothing was written" in capsys.readouterr().out


def test_two_builds_never_run_at_once(world, capsys):
    P.build(now=NOW)
    d = world / "private" / P.SHADOW_DIR
    with P._build_lock(d):
        with pytest.raises(P.Busy):
            P.build(now=NOW)
        assert P.main(["build"]) == 0
    assert "wrote nothing" in capsys.readouterr().out


# ── merge, unmerge and the owner's answers ───────────────────────────

def test_confirm_merges_by_one_field_and_unmerge_clears_it(world):
    P.build(now=NOW)
    ana, alima = _pid("ana.lima@example.edu"), _pid("alima@mail.example.org")
    q = _question(world, "ana.lima@example.edu", "alima@mail.example.org")
    seq = P.confirm(q, by="owner:tap:card-1", now=NOW, policy=lambda idents: _no_policy())
    assert _pid("alima@mail.example.org") == _pid("ana.lima@example.edu")
    root = _pid("ana.lima@example.edu")
    assert {ana, alima} >= {root}
    assert P.identifiers_of(alima) == ["mail:alima@mail.example.org", "mail:ana.lima@example.edu"]
    assert P.names_of(root) == ["Ana Lima"] and P.kind_of(alima) == "person"
    conn = _db(world)
    merged = conn.execute("SELECT id, merged_into FROM persons WHERE merged_into IS NOT NULL").fetchall()
    assert len(merged) == 1
    # No identifier moved.
    assert conn.execute("SELECT person_id FROM identifiers WHERE ident = 'mail:alima@mail.example.org'"
                        ).fetchone()[0] == alima
    ev = conn.execute("SELECT kind, actor, person_id, other_id, rule, data FROM events WHERE seq = ?",
                      (seq,)).fetchone()
    assert ev[:2] == ("merge", "owner:tap:card-1") and ev[4] == "C1" and json.loads(ev[5])["proposal"] == q
    assert conn.execute("SELECT status, answered_by FROM proposals WHERE id = ?", (q,)).fetchone() == (
        "confirmed", "owner:tap:card-1")
    conn.close()
    # The third address with that name: its two questions now ask about one whole person.
    nxt = P.next_proposal(NOW, rows={})
    assert nxt is not None and root in (nxt["a"], nxt["b"])

    undo = P.unmerge(seq, by="owner:tap:card-2", now=NOW + timedelta(minutes=1))
    assert _pid("alima@mail.example.org") == alima and _pid("ana.lima@example.edu") == ana
    conn = _db(world)
    kinds = [r[0] for r in conn.execute("SELECT kind FROM events WHERE seq >= ? ORDER BY seq", (seq,))]
    assert kinds == ["merge", "unmerge", "veto"]
    assert json.loads(conn.execute("SELECT data FROM events WHERE seq = ?", (undo,)).fetchone()[0])["merge"] == seq
    assert conn.execute("SELECT status FROM proposals WHERE id = ?", (q,)).fetchone()[0] == "rejected"
    assert conn.execute("SELECT COUNT(*) FROM vetoes").fetchone()[0] == 1
    conn.close()
    with pytest.raises(ValueError, match="undone already"):
        P.unmerge(seq, by="owner:tap:card-3")
    # A later build never asks it again and never merges it.
    P.build(now=NOW + timedelta(days=1))
    assert _pid("alima@mail.example.org") == alima
    assert [q2 for q2 in _questions(world) if q2[5] == "open" and {q2[1], q2[2]} == {ana, alima}] == []


def test_a_rejected_pair_stays_rejected(world):
    P.build(now=NOW)
    q = _question(world, "ben.ito@example.edu", "ben.ito@cs.example.edu")
    P.reject(q, by="owner:tap:card-9", now=NOW)
    with pytest.raises(ValueError, match="answered"):
        P.reject(q, by="owner:tap:card-9")
    rep = P.build(now=NOW + timedelta(days=1))
    assert rep["writes"]["proposals_vetoed"] == 1 and rep["writes"]["proposals"]["pairs"] == 0
    assert [x[5] for x in _questions(world) if x[0] == q] == ["rejected"]
    assert len(_questions(world)) == 4
    for day in range(10):
        got = P.next_proposal(NOW + timedelta(days=day), rows={})
        assert got is None or got["id"] != q


def test_only_the_owners_word_merges_and_no_verb_reaches_it(world):
    P.build(now=NOW)
    a, b = _pid("ben.ito@example.edu"), _pid("ben.ito@cs.example.edu")
    for by in ("code:lane", "assistant", "model", ""):
        with pytest.raises(ValueError, match="owner"):
            P.merge(a, b, by=by)
    with pytest.raises(ValueError, match="one person already"):
        P.merge(a, a, by="owner:typed")
    for verb in ("merge", "unmerge", "confirm", "reject", "ensure-person", "mark-asked", "veto", "forget"):
        with pytest.raises(SystemExit):
            P.main([verb])


def test_the_lookup_follows_merges_to_the_end(world):
    P.build(now=NOW)
    ana, alima, home = _pid("ana.lima@example.edu"), _pid("alima@mail.example.org"), _pid("ana@home.example.net")
    nothing = lambda idents: _no_policy()  # noqa: E731
    P.merge(alima, home, by="owner:typed", policy=nothing)
    P.merge(ana, alima, by="owner:typed", policy=nothing)
    root = _pid("ana@home.example.net")
    assert root == _pid("alima@mail.example.org") == _pid("ana.lima@example.edu")
    assert len(P.identifiers_of(home)) == 3 and P.identifiers_of(root) == P.identifiers_of(home)
    conn = _db(world)
    chain = dict(conn.execute("SELECT id, merged_into FROM persons WHERE merged_into IS NOT NULL").fetchall())
    conn.close()
    assert len(chain) == 2 and root not in chain
    # Many lookups over one read-only connection give the same answers.
    with P.reader() as conn:
        assert P.person_for("mail", "ana@home.example.net", conn=conn) == root
        assert P.kind_of(home, conn=conn) == "person" and P.names_of(home, conn=conn) == ["Ana Lima"]
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM names")


def _no_policy() -> dict:
    return {"keep": {}, "engaged": [], "rules": [], "tiers": [], "restores": [], "unread": []}


def test_a_merge_records_what_it_would_carry_and_changes_no_policy_store(world):
    priv = world / "private"
    _write_owner_json(priv / remote_llm.CONFIG_FILE, {
        "endpoint": "https://llm.example.edu/v1", "model": "m-1",
        remote_llm.KEEP_KEY: {"addresses": ["alima@mail.example.org"], "domains": [], "admissions": True}})
    _write_owner_json(priv / privacy_rules.STORE_FILE, {"version": 1, "rules": [
        {"id": "pr-1", "kind": "instruction", "scopes": ["privacy"], "text": "x", "status": "active",
         "date": "2026-03-01", "privacy": {"match": "person", "value": "ana.lima@example.edu", "level": "full"}}]})
    _write_owner_json(priv / autonomy_tiers.STORE_NAME, {"task_tiers": {}, "per_contact_overrides": {
        "ana.lima@example.edu": {"scheduling": "do-and-tell"}}})
    _write_owner_json(priv / "admissions-filter.json", {"allowed_senders": ["ana.lima@example.edu"]})
    files = [priv / remote_llm.CONFIG_FILE, priv / privacy_rules.STORE_FILE, priv / autonomy_tiers.STORE_NAME,
             priv / "admissions-filter.json", priv / remote_llm.STORE_DIRNAME / "engaged.json"]
    before = {f: f.read_bytes() for f in files}
    P.build(now=NOW)
    ana, alima = _pid("ana.lima@example.edu"), _pid("alima@mail.example.org")
    q = _question(world, "ana.lima@example.edu", "alima@mail.example.org")
    seq = P.confirm(q, by="owner:tap:card-1", now=NOW)
    assert {f: f.read_bytes() for f in files} == before
    assert sorted(x.name for x in priv.iterdir()) == sorted(
        [remote_llm.STORE_DIRNAME, remote_llm.CONFIG_FILE, privacy_rules.STORE_FILE, autonomy_tiers.STORE_NAME,
         "admissions-filter.json", P.SHADOW_DIR])
    conn = _db(world)
    data = json.loads(conn.execute("SELECT data FROM events WHERE seq = ?", (seq,)).fetchone()[0])["would_carry"]
    conn.close()
    assert data["policy_changed"] is False and data["unread"] == [] and data["waits_for_owner"] == []
    got = {x["what"]: x for x in data["carries"]}
    # The keep goes down to the side without it; his engagement, rule, tier and restore go across on his tap.
    assert got["keep"]["from"] == alima and got["keep"]["to"] == ana
    assert got["keep"]["idents"] == ["mail:ana.lima@example.edu"] and got["keep"]["opens"] is False
    for what in ("engaged", "privacy rule", "autonomy", "restore"):
        assert got[what]["from"] == ana and got[what]["to"] == alima, what
        assert got[what]["idents"] == ["mail:alima@mail.example.org"] and got[what]["opens"] is True
    assert got["privacy rule"]["id"] == "pr-1" and got["privacy rule"]["level"] == "full"


def test_a_merge_by_proof_carries_a_keep_at_once_and_waits_for_the_owner_to_open(world):
    (world / "ea" / "state" / "briefing-latest.json").write_text(
        json.dumps({"recent_teams_dms": {"chats": _chats(with_mail=False)}}))
    P.build(now=NOW)
    assert _pid("cy.ode@example.edu") != P.person_for("teams", CY_OID)
    holds = {**_no_policy(), "keep": {"mail:cy.ode@example.edu": "listed address"},
             "engaged": ["mail:cy.ode@example.edu"]}
    (world / "ea" / "state" / "briefing-latest.json").write_text(json.dumps({"recent_teams_dms": {"chats": _chats()}}))
    rep = P.build(now=NOW + timedelta(days=1), policy=lambda idents: holds)
    assert rep["writes"]["merges_by_proof"] == 1
    assert P.person_for("teams", CY_OID) == _pid("cy.ode@example.edu")
    conn = _db(world)
    actor, rule, data = conn.execute("SELECT actor, rule, data FROM events WHERE kind = 'merge'").fetchone()
    conn.close()
    carry = json.loads(data)["would_carry"]
    assert actor == "code:build" and rule == "P2"
    # The keep reaches the Teams identity at once; engagement has no address to reach there.
    assert [(x["what"], x["idents"]) for x in carry["carries"]] == [("keep", [f"teams:{CY_OID}"])]
    assert carry["waits_for_owner"] == []
    # Between two addresses joined by code, what opens mail waits for his word; his own tap carries it.
    ana, alima = _pid("ana.lima@example.edu"), _pid("alima@mail.example.org")
    both = {**_no_policy(), "keep": {"mail:alima@mail.example.org": "listed address"},
            "engaged": ["mail:ana.lima@example.edu"]}
    conn = P._open_read()
    try:
        by_code = P._would_carry(conn, ana, alima, by="code:build", policy=lambda idents: both)
        by_owner = P._would_carry(conn, ana, alima, by="owner:tap:card-1", policy=lambda idents: both)
    finally:
        conn.close()
    assert [x["what"] for x in by_code["carries"]] == ["keep"]
    assert [x["what"] for x in by_code["waits_for_owner"]] == ["engaged"]
    assert sorted(x["what"] for x in by_owner["carries"]) == ["engaged", "keep"] and not by_owner["waits_for_owner"]


def test_a_proof_never_overrides_the_owners_different_people(world):
    (world / "ea" / "state" / "briefing-latest.json").write_text(
        json.dumps({"recent_teams_dms": {"chats": _chats(with_mail=False)}}))
    P.build(now=NOW)
    cy_mail, cy_teams = _pid("cy.ode@example.edu"), P.person_for("teams", CY_OID)
    q = next(x[0] for x in _questions(world) if {x[1], x[2]} == {cy_mail, cy_teams})
    P.reject(q, by="owner:tap:card-4", now=NOW)
    (world / "ea" / "state" / "briefing-latest.json").write_text(json.dumps({"recent_teams_dms": {"chats": _chats()}}))
    rep = P.build(now=NOW + timedelta(days=1))
    assert rep["writes"]["proof_vetoed"] == 1 and rep["writes"]["merges_by_proof"] == 0
    assert P.person_for("teams", CY_OID) != _pid("cy.ode@example.edu")


def test_the_owners_address_seen_before_the_profile_joins_his_own_person_by_proof(world, monkeypatch):
    import mail_tagger
    monkeypatch.setattr(mail_tagger, "_user_addresses", lambda: set())
    monkeypatch.setattr(admissions_filter, "_user_addresses", lambda: set())
    P.build(now=NOW)
    assert P.kind_of(_pid("owner@example.edu")) == "person"
    monkeypatch.setattr(mail_tagger, "_user_addresses", lambda: {"owner@example.edu"})
    monkeypatch.setattr(admissions_filter, "_user_addresses", lambda: {"owner@home.example.com"})
    rep = P.build(now=NOW + timedelta(days=1), policy=lambda idents: _no_policy())
    assert rep["writes"]["merges_by_proof"] == 1 and rep["writes"]["links"]["self"] == 1
    me = _pid("owner@example.edu")
    assert P.kind_of(me) == "self" and me == _pid("owner@home.example.com")


# ── a person an item is about ────────────────────────────────────────

def test_the_person_an_item_is_about_gets_a_record_joined_only_by_a_question(world):
    P.build(now=NOW)
    dee = _pid("dee.ray@example.edu")
    pid = P.ensure_person(name_form="Dee  Ray", about=True, now=NOW)
    assert pid != dee and P.identifiers_of(pid) == [] and P.names_of(pid) == ["Dee Ray"]
    assert P.kind_of(pid) == "person" and _pid("dee.ray@example.edu") == dee
    qs = [q for q in _questions(world) if {q[1], q[2]} == {pid, dee}]
    assert [(q[3], q[5]) for q in qs] == [("C4", "open")]
    # The next item about them finds the same record; no second question.
    assert P.ensure_person(name_form="Ray, Dee", now=NOW) == pid
    assert len(_questions(world)) == 5
    # A name no one with an address carries: a record, no question. A one-word name: a new record each time.
    quinn = P.ensure_person(name_form="Quinn Harper", now=NOW)
    assert len(_questions(world)) == 5 and P.ensure_person(name_form="Quinn Harper", now=NOW) == quinn
    eve1, eve2 = P.ensure_person(name_form="Eve", now=NOW), P.ensure_person(name_form="Eve", now=NOW)
    assert eve1 != eve2 and len(_questions(world)) == 5
    with pytest.raises(ValueError):
        P.ensure_person(name_form="Dee Ray", about=False)
    with pytest.raises(ValueError):
        P.ensure_person(name_form="  42 ")
    # A later build keeps the name-only records and asks nothing twice.
    rep = P.build(now=NOW + timedelta(days=1))
    assert rep["writes"]["proposals"]["pairs"] == 0 and rep["after"]["name_only"] == 4
    # His "Same person" points the record at the person with the address.
    q = qs[0][0]
    P.confirm(q, by="owner:tap:card-5", now=NOW, policy=lambda idents: _no_policy())
    assert P.kind_of(pid) == "person" and P.identifiers_of(pid) == ["mail:dee.ray@example.edu"]


# ── the pace of the questions ────────────────────────────────────────

def test_one_question_a_day_and_five_a_week_the_busiest_first(world):
    _add_row("r30", "eve.lane@example.edu", "Ana Lima")
    _add_row("r31", "ann@example.org", "Ben Ito")
    _add_row("r32", "gil.fox@example.edu", "Gil Fox")
    _add_row("r33", "gil.fox@lab.example.edu", "")
    P.build(now=NOW)
    pairs = len(_questions(world))
    assert pairs >= 9
    rows = {"mail:ben.ito@cs.example.edu": (3, 3), "mail:ana.lima@example.edu": (2, 9)}
    day = datetime(2026, 3, 10, 9, 0, tzinfo=timezone(timedelta(hours=-7)))
    first = P.next_proposal(day, rows=rows)
    # The pair that touches the most open work comes first.
    ben = {_pid("ben.ito@example.edu"), _pid("ben.ito@cs.example.edu")}
    assert {first["a"], first["b"]} == ben
    assert first["open_rows"] == 3 and "@" not in json.dumps(first)
    assert P.next_proposal(day, rows=rows) == first
    P.mark_asked(first["id"], day)
    # Asked and unanswered: the day's question stays up, and no other comes today.
    assert P.next_proposal(day + timedelta(hours=5), rows=rows)["id"] == first["id"]
    P.reject(first["id"], by="owner:tap:card-1", now=day + timedelta(hours=6))
    assert P.next_proposal(day + timedelta(hours=8), rows=rows) is None
    # The next local day (its own zone, not UTC) brings the next one.
    asked = [first["id"]]
    for n in range(1, 5):
        q = P.next_proposal(day + timedelta(days=n), rows=rows)
        assert q is not None and q["id"] not in asked
        P.mark_asked(q["id"], day + timedelta(days=n))
        asked.append(q["id"])
    # Five in seven days: none on the sixth and seventh day, even unanswered ones.
    assert P.next_proposal(day + timedelta(days=5), rows=rows) is None
    assert P.next_proposal(day + timedelta(days=6), rows=rows) is None
    # Seven days after the first ask, one comes again; an unanswered one waits behind the never asked.
    q = P.next_proposal(day + timedelta(days=7, minutes=1), rows=rows)
    assert q is not None and q["asked_at"] is None and q["id"] not in asked


def test_the_pace_reads_open_work_from_the_ledger(world):
    P.build(now=NOW)
    q = P.next_proposal(NOW)
    # r1 and r2 are open and from one address of the person with the most open work.
    assert q["open_rows"] == 2 and q["rows"] == 3 and q["rule"] == "C1"


# ── who may open it, and how it is kept ──────────────────────────────

def test_the_store_is_the_owners_alone(world):
    old = os.umask(0o022)
    try:
        P.build(now=NOW)
    finally:
        os.umask(old)
    d = world / "private" / P.SHADOW_DIR
    assert d.stat().st_mode & 0o777 == 0o700
    for f in d.iterdir():
        assert f.stat().st_mode & 0o777 == 0o600, f.name
    assert sorted(f.name for f in d.iterdir()) == [P.BUILD_LOCK, P.STORE_FILE]
    d.chmod(0o750)
    P.build(now=NOW)
    assert d.stat().st_mode & 0o777 == 0o700
    (d / P.STORE_FILE).chmod(0o644)
    P.build(now=NOW)
    assert (d / P.STORE_FILE).stat().st_mode & 0o777 == 0o600


def test_a_store_that_is_a_link_is_refused(world, tmp_path):
    P.build(now=NOW)
    d = world / "private" / P.SHADOW_DIR
    (d / P.STORE_FILE).rename(tmp_path / "elsewhere.sqlite")
    (d / P.STORE_FILE).symlink_to(tmp_path / "elsewhere.sqlite")
    with pytest.raises(OSError):
        P.build(now=NOW)
    with pytest.raises(owner_trust.OwnerTrustError):
        _pid("ana.lima@example.edu")


def test_a_process_that_is_not_the_owners_is_refused_and_given_nothing(world, monkeypatch, capsys):
    P.build(now=NOW)
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: False)
    for call in (lambda: P.build(now=NOW), lambda: P.build(dry_run=True, now=NOW),
                 lambda: _pid("ana.lima@example.edu"), lambda: P.identifiers_of("p_0"),
                 lambda: P.names_of("p_0"), lambda: P.kind_of("p_0"), lambda: P.next_proposal(NOW),
                 lambda: P.ensure_person(name_form="Dee Ray"), lambda: P.mark_asked(1, NOW),
                 lambda: P.merge("p_0", "p_1", by="owner:typed"), lambda: P.confirm(1, by="owner:tap"),
                 lambda: P.reject(1, by="owner:tap"), lambda: P.unmerge(1, by="owner:tap")):
        with pytest.raises(P.NotOwner, match="not the owner's"):
            call()
    assert P.main(["build"]) == 2
    assert "run it as the owner" in capsys.readouterr().err


def test_a_resident_process_never_creates_the_store(world, monkeypatch):
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: False)
    with pytest.raises(P.NotOwner):
        P.build(now=NOW)
    assert not (world / "private" / P.SHADOW_DIR).exists()


def test_events_are_append_only_and_a_level_is_the_owners(world):
    P.build(now=NOW)
    conn = _db(world)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("UPDATE events SET actor = 'x'")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("DELETE FROM events")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO org_roles (id, name, level, level_src, src, at) "
                     "VALUES ('r', 'dean', 'senior', 'model', 'model', 'x')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO org_roles (id, name, level, src, at) VALUES ('r', 'dean', 'senior', 'owner', 'x')")
    conn.execute("INSERT INTO org_roles (id, name, level, level_src, src, at) "
                 "VALUES ('r', 'dean', 'senior', 'owner', 'owner', 'x')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO persons (id, kind, kind_src, created_at, created_src, updated_at) "
                     "VALUES ('p_x', 'self', 'owner', 'x', 'owner', 'x')")
    conn.rollback()
    conn.close()


# ── outputs: counts and hashes only ──────────────────────────────────

PLURAL = {"identifiers", "strings", "addresses", "collapse", "people", "services", "parts", "carry", "groups",
          "pairs", "touch", "names", "reach", "rows", "differ", "runs", "lines", "keys", "forms", "merges", "kinds",
          "vetoes", "events", "questions", "offices", "days"}
# The first word after a count of two (a noun of two words, "name forms", is pinned by its phrase below).
SINGULAR = {"identifier", "string", "address", "collapses", "person", "service", "part", "carries", "group", "pair",
            "touches", "reaches", "row", "differs", "run", "line", "key", "form", "merge", "kind", "veto", "event",
            "question", "day"}


def _every_count(obj, n):
    if isinstance(obj, dict):
        return {k: _every_count(v, n) for k, v in obj.items()}
    return n if isinstance(obj, int) and not isinstance(obj, bool) else obj


def test_every_count_agrees_with_its_noun_for_one_and_for_many(world):
    P.build(now=NOW)
    P.shadow(now=NOW)
    census, built, rep = P.census(), P.build(dry_run=True, now=NOW), P.report(7, today=NOW.date())
    assert rep["latest"] and rep["store"]

    def text(n):
        return "\n".join(P.census_lines(_every_count(census, n)) + P.build_lines(_every_count(built, n))
                         + P.report_lines(_every_count(rep, n)))
    one, two = text(1), text(2)
    for m in re.finditer(r"\b1 ((?:[\w'-]+ ){0,2}[\w'-]+)", one):
        assert not set(m.group(1).split()) & PLURAL, m.group(0)
    for m in re.finditer(r"\b2 ([\w'-]+)", two):
        assert m.group(1) not in SINGULAR, m.group(0)
    for phrase in ("1 service", "1 person in all", "1 distinct identifier (", "1 raw string,", "1 collapses",
                   "1 office or system,", "1 Teams identifier,", "1 veto,", "the last day: 1 run, 1 line over 1 key",
                   "of them 1 carries a full name", "1 touches the owner", "1 name form", "in the records: 1 name",
                   "1 one-word name group,"):
        assert phrase in one, phrase
    for phrase in ("2 services", "2 people in all", "2 distinct pairs", "2 role-shaped local parts", "2 collapse",
                   "2 offices or systems", "2 Teams identifiers", "2 vetoes", "the last 2 days: 2 runs, 2 lines over 2 keys",
                   "of them 2 carry a full name", "2 touch the owner", "2 name forms", "in the records: 2 names",
                   "2 one-word name groups"):
        assert phrase in two, phrase


def test_every_folder_made_for_the_store_is_the_owners_alone_whatever_the_umask(tmp_path):
    kept = tmp_path / "kept"
    kept.mkdir()
    kept.chmod(0o750)
    for mask, top in ((0o022, "loose"), (0o277, "strict")):
        old = os.umask(mask)
        try:
            P._ensure_dir(tmp_path / top / "private" / P.SHADOW_DIR)
            P._ensure_dir(kept / P.SHADOW_DIR)
        finally:
            os.umask(old)
        for d in (tmp_path / top, tmp_path / top / "private", tmp_path / top / "private" / P.SHADOW_DIR):
            assert d.stat().st_mode & 0o777 == 0o700, (oct(mask), d.name)
    # A folder that was there keeps its mode; the one made in it is 0700.
    assert kept.stat().st_mode & 0o777 == 0o750 and (kept / P.SHADOW_DIR).stat().st_mode & 0o777 == 0o700


def test_no_name_or_address_reaches_any_output(world, capsys):
    assert P.main(["build", "--dry-run"]) == 0
    assert P.main(["build"]) == 0
    assert P.main(["build", "--json"]) == 0
    assert P.main(["build", "--dry-run", "--json"]) == 0
    out = capsys.readouterr()
    _clean(out.out + out.err)
    assert "the store was created" in out.out and "questions recorded: 4" in out.out


def test_the_shadow_says_how_the_store_differs_from_a_fresh_graph(world, capsys):
    P.build(now=NOW)
    _add_row("r20", "eve.lane@example.edu", "Ana Lima")
    lines = P.shadow(now=NOW)
    codes = [r["code"] for r in lines]
    assert codes.count("store_new_ident") == 1 and codes.count("store_new_proposal:C1") == 3
    store = next(r for r in lines if r["code"] == "store")
    assert store["counts"] == {"people": 9, "identifiers": 11, "open_proposals": 4, "new_identifiers": 1,
                               "new_proposals": 3}
    # Keyed as the shadow's own lines: each new question is one of its would_propose keys.
    would = {r["key"] for r in lines if r["code"] == "would_propose:C1"}
    assert {r["key"] for r in lines if r["code"] == "store_new_proposal:C1"} <= would
    log = (world / "private" / P.SHADOW_DIR / P.SHADOW_FILE).read_text()
    _clean(log)
    rep = P.report(1, today=NOW.date())
    assert rep["store"]["new_identifiers"] == 1
    assert P.main(["report", "--days", "1"]) == 0
    _clean(capsys.readouterr().out)


def test_without_a_store_the_shadow_adds_nothing_of_it(world):
    lines = P.shadow(now=NOW)
    assert not any(r["code"].startswith("store") for r in lines)
    assert not (world / "private" / P.SHADOW_DIR / P.STORE_FILE).exists()


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
