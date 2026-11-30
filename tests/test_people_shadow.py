"""people.py: identifiers, the sources read by an owner process, the
identity graph's links and proposals (each with a near miss), the service
kind, the census counts, the shadow in the local briefing run, the
directory probe and the organization vocabulary. Made-up example.edu
people; a pinned clock; nothing reaches the network or the real private
directory."""
from __future__ import annotations

import builtins
import json
import os
import re
import socket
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
import cases  # noqa: E402
import owner_trust  # noqa: E402
import people as P  # noqa: E402
import project_store  # noqa: E402
import remote_llm  # noqa: E402

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=timezone.utc)
AVERY_OID = "11111111-2222-3333-4444-555555555555"
TEAMS_ONLY_OID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
# Every name and local part the made-up world holds: none may reach the
# census or the log.
TOKENS = ("pat", "doe", "patricia", "lee", "park", "robin", "vale", "rvale", "kit", "kitty", "jordan",
          "morgan", "quill", "casey", "rowe", "jamie", "fox", "avery", "stone", "quinn", "harper",
          "alex", "dana", "frontdesk", "noreply", "pdoe", "example")


# ── the made-up world ────────────────────────────────────────────────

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
    brief = {"thread_brief": {
        "messages": [{"from": "pat.doe@example.edu", "received": "2026-03-01T09:00:00Z"},
                     {"from": "dana@example.edu", "received": "2026-03-02T09:00:00Z"}],
        "people": [{"name": "Lee Park", "role": "colleague"}, {"name": "Robin Vale", "role": "chair"},
                   {"name": "Quinn Harper", "role": "student"}, {"name": "Alex", "role": "staff"}]}}
    rows = [
        ("r1", "pat.doe@example.edu", "Pat Doe", None, {}),
        ("r2", "Pat.Doe@Example.edu", "Pat Doe", None, {}),
        ("r3", " <pat.doe@example.edu> ", "", None, {}),
        ("r4", "lee@cs.example.edu", "Lee Park", None, brief),
        ("r5", "robin.vale@example.edu", "Robin Vale", None, {}),
        ("r6", "kit@example.edu", "Kit", None, {}),
        ("r7", "jordan.lee@example.edu", "", None, {}),
        ("r8", "noreply@portal.example.edu", "", None, {}),
        ("r9", "help@example.edu", "Morgan Quill", None, {}),
        ("r10", "plugin@example.edu", "", "plugin:demo", {}),
        ("r11", "", "", None, {}),
        ("r12", "Pat Doe", "", None, {}),
    ]
    for rid, fe, fn, src, meta in rows:
        conn.execute("INSERT INTO ledger (id, type, status, description, from_email, from_name, source, "
                     "metadata, date_identified, created_at, updated_at) VALUES (?, 'response_needed', "
                     "'open', 'd', ?, ?, ?, ?, '2026-03-01', '2026-03-01T00:00:00Z', '2026-03-01T00:00:00Z')",
                     (rid, fe, fn, src, json.dumps(meta)))
    now = "2026-03-01T00:00:00Z"
    conn.execute("INSERT INTO people (email, name, aliases, created_at, updated_at) VALUES (?,?,?,?,?)",
                 ("pat.doe@example.edu", "Pat Doe", "", now, now))
    conn.execute("INSERT INTO people (email, name, aliases, created_at, updated_at) VALUES (?,?,?,?,?)",
                 ("casey@example.edu", "Casey Rowe", "casey.rowe@example.org, C. Rowe", now, now))
    conn.execute("INSERT INTO project_people (project_id, email) VALUES ('p1', 'pat.doe@example.edu')")
    conn.execute("INSERT INTO project_messages (project_id, message_id, from_email, filed_at) "
                 "VALUES ('p1', 'm1', 'lee@cs.example.edu', ?)", (now,))
    conn.execute("INSERT INTO cases (id, kind, counterpart_name, counterpart_email, aliases, opened, updated_at) "
                 "VALUES ('c1', 'letter', 'Jamie Fox', 'jamie@example.edu', ?, ?, ?)",
                 (json.dumps(["jamie.fox@example.org", "J. Fox"]), now, now))
    conn.commit()
    conn.close()
    return path


def _style(path: Path) -> Path:
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE profiles (contact TEXT PRIMARY KEY, display_name TEXT DEFAULT '', "
                 "last_sent_at TEXT DEFAULT '')")
    for contact, name in (("PDoe@Home.Example.org", "Doe, Pat"), ("rvale@example.net", "Robin Vale"),
                          ("kitty.w@example.org", "Kit"), ("jordan.lee@example.com", ""),
                          ("pat.doe@example.edu", "Patricia Doe")):
        conn.execute("INSERT INTO profiles VALUES (?, ?, '2026-02-01')", (contact, name))
    conn.commit()
    conn.close()
    return path


CHATS = [{"chat_id": "chat-1", "chat_type": "oneOnOne", "display_name": "Avery Stone",
          "email": "avery@example.edu", "userId": AVERY_OID, "messages": []},
         {"chat_id": "chat-2", "chat_type": "oneOnOne", "display_name": "Lee Park", "email": "",
          "mri_oid": f"8:orgid:{TEAMS_ONLY_OID}", "messages": []},
         {"chat_id": "chat-3", "chat_type": "group", "display_name": "Quinn Harper, Dana", "email": "",
          "messages": []}]


@pytest.fixture
def world(tmp_path, monkeypatch):
    priv = tmp_path / "private"
    store = priv / remote_llm.STORE_DIRNAME
    store.mkdir(parents=True, mode=0o700)
    priv.chmod(0o700)
    (store / "engaged.json").write_text(json.dumps({"version": 1, "people": {
        "rvale@mail.example.net": "2026-02-20T10:00:00Z"}}))
    recs = [{"key": "k1", "from": "lee@example.edu", "received": "2026-03-03T09:00:00Z", "subject": "x",
             "keep_facts": {"name": "", "participants": ["lee@example.edu", "frontdesk@example.edu",
                                                         "frontdesk@example.org", "frontdesk@example.com",
                                                         "owner@example.edu"]}},
            {"key": "k2", "garbage": True}]
    (store / "extractions.jsonl").write_text("".join(json.dumps(r) + "\n" for r in recs) + "not json\n")
    for f in store.iterdir():
        f.chmod(0o600)
    ea = tmp_path / "ea"
    (ea / "state").mkdir(parents=True)
    (ea / "state" / "briefing-latest.json").write_text(json.dumps({"recent_teams_dms": {"chats": CHATS}}))
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setenv("EA_DIR", str(ea))
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)
    monkeypatch.setattr(remote_llm, "_owner", lambda: True)
    monkeypatch.setattr(ledger, "_is_owner", lambda: False)
    import resident_io  # resident space is read directly here, never through a child as the resident
    monkeypatch.setattr(resident_io, "_via_child", lambda: False)
    monkeypatch.setattr(ledger, "DB_PATH", _ledger(tmp_path / "obligations-ledger.db"))
    import style_profiles
    monkeypatch.setattr(style_profiles, "DB_PATH", _style(tmp_path / "style-profiles.db"))
    import admissions_filter
    import mail_tagger
    monkeypatch.setattr(mail_tagger, "_user_addresses", lambda: {"owner@example.edu"})
    monkeypatch.setattr(admissions_filter, "_user_addresses", lambda: {"owner.personal@example.com"})
    return tmp_path


def _clean(text: str) -> None:
    low = text.lower()
    assert "@" not in low
    for tok in TOKENS:
        assert not re.search(rf"\b{tok}\b", low), tok


# ── identifiers ──────────────────────────────────────────────────────

def test_an_address_is_lowercased_and_trimmed_and_a_teams_id_is_a_guid():
    assert P.ident("mail", " Pat.Doe@Example.EDU ") == "mail:pat.doe@example.edu"
    assert P.ident("mail", "<pat.doe@example.edu>") == "mail:pat.doe@example.edu"
    assert P.ident("mail", "  < pat.doe@example.edu >  ") == "mail:pat.doe@example.edu"
    assert P.ident("MAIL", "pat@cs.example.edu") == "mail:pat@cs.example.edu"
    for bad in ("Pat Doe", "pat.doe@", "pat doe@example.edu", "", None, "Pat Doe <pat@example.edu>"):
        assert P.ident("mail", bad) == ""
    assert P.ident("teams", AVERY_OID.upper()) == f"teams:{AVERY_OID}"
    assert P.ident("teams", f" 8:orgid:{AVERY_OID} ") == f"teams:{AVERY_OID}"
    assert P.ident("teams", "Avery Stone") == "" and P.ident("teams", "8:orgid:not-a-guid") == ""


def test_a_name_is_never_a_key():
    with pytest.raises(ValueError, match="never a key"):
        P.ident("name", "Pat Doe")
    with pytest.raises(ValueError):
        P.ident("phone", "555")


# ── the graph's rules, each with a near miss ─────────────────────────

def S(addr, name="", source="ledger", **kw):
    i = P.ident("teams", addr) if "@" not in addr else P.ident("mail", addr)
    return P.Sighting(i, name, source, kw.pop("src", "header"), "", **kw)


def _props(g) -> set:
    def show(k):
        return k.split(":", 1)[1]
    return {(p.rule, show(p.a), show(p.b)) for p in g.proposals}


def test_one_object_with_a_teams_id_and_an_address_links_them_and_names_alone_never_do():
    g = P.graph([S("avery@example.edu", "Avery Stone", "teams"),
                 S(AVERY_OID, "Avery Stone", "teams", also="mail:avery@example.edu"),
                 S(TEAMS_ONLY_OID, "Lee Park", "teams"), S("lee@example.edu", "Lee Park")])
    assert g.links == [("P2", "mail:avery@example.edu", f"teams:{AVERY_OID}")]
    assert g.person_of[f"teams:{AVERY_OID}"] == g.person_of["mail:avery@example.edu"]
    # The same name on a Teams id and an address is a question, never a link.
    assert g.person_of[f"teams:{TEAMS_ONLY_OID}"] != g.person_of["mail:lee@example.edu"]
    assert _props(g) == {("C5", "lee@example.edu", TEAMS_ONLY_OID)}


def test_a_teams_name_shared_by_two_people_with_an_address_is_not_proposed():
    g = P.graph([S(TEAMS_ONLY_OID, "Lee Park", "teams"), S("lee@example.edu", "Lee Park"),
                 S("lpark@example.org", "Lee Park")])
    assert {p.rule for p in g.proposals} == {"C1"}


def test_the_same_full_name_on_two_addresses_is_proposed_and_a_one_word_name_never():
    g = P.graph([S("pat.doe@example.edu", "Pat Doe"), S("pdoe@home.example.org", "Doe, Pat", "style"),
                 S("pat.d@example.com", "Pat Q. Doe", "style"),
                 S("kit@example.edu", "Kit"), S("kitty.w@example.org", "Kit", "style")])
    assert _props(g) == {("C1", "pat.d@example.com", "pat.doe@example.edu"),
                         ("C1", "pat.d@example.com", "pdoe@home.example.org"),
                         ("C1", "pat.doe@example.edu", "pdoe@home.example.org")}
    assert g.stats["c1_groups"] == 1 and g.stats["one_word_name_groups"] == 1


def test_one_local_part_on_two_hosts_of_one_domain_is_proposed_and_at_unrelated_domains_never():
    g = P.graph([S("lee@cs.example.edu"), S("lee@example.edu"),
                 S("jordan.lee@example.edu"), S("jordan.lee@example.com"),
                 S("sam@ox.ac.uk"), S("sam@cam.ac.uk"), S("sam@physics.ox.ac.uk")])
    assert _props(g) == {("C2", "lee@cs.example.edu", "lee@example.edu"),
                         ("C2", "sam@ox.ac.uk", "sam@physics.ox.ac.uk")}
    assert g.stats["same_local_part_unrelated_domains"] == 1


def test_an_address_a_lane_typed_as_an_alias_is_proposed_not_linked():
    g = P.graph([S("casey@example.edu", "Casey Rowe", "people_table", src="assistant"),
                 S("casey.rowe@example.org", "", "people_table", src="assistant",
                   alias_of="mail:casey@example.edu")])
    assert g.links == [] and len(g.persons) == 2
    assert _props(g) == {("C3", "casey.rowe@example.org", "casey@example.edu")}


def test_proposals_never_chain():
    g = P.graph([S("robin.vale@example.edu", "Robin Vale"), S("rvale@example.net", "Robin Vale", "style"),
                 S("rvale@mail.example.net", "", "engaged")])
    assert _props(g) == {("C1", "robin.vale@example.edu", "rvale@example.net"),
                         ("C2", "rvale@example.net", "rvale@mail.example.net")}
    assert not any({p.a, p.b} == {"mail:robin.vale@example.edu", "mail:rvale@mail.example.net"}
                   for p in g.proposals)


def test_a_service_is_role_shaped_and_carries_no_full_name():
    g = P.graph([S("noreply@portal.example.edu"), S("help@example.edu", "Morgan Quill"),
                 S("frontdesk@example.edu"), S("frontdesk@example.org"), S("frontdesk@example.com"),
                 S("frontdesk@example.net", "Front Desk"), S("pat.doe@example.edu"),
                 S("owner@example.edu", source="self"), S("info@example.edu", source="self")])
    kind = {k.split(":", 1)[1]: p.kind for k, p in g.persons.items() for k in p.idents}
    # The design's words, and a local part four unrelated domains share.
    assert kind["noreply@portal.example.edu"] == "service"
    assert kind["frontdesk@example.edu"] == kind["frontdesk@example.org"] == "service"
    # A role-shaped address that carries a full name stays a person; so does
    # a personal address with no name, and the owner is himself.
    assert kind["help@example.edu"] == kind["frontdesk@example.net"] == "person"
    assert kind["pat.doe@example.edu"] == "person"
    assert kind["owner@example.edu"] == kind["info@example.edu"] == "self"
    assert g.stats["role_by_words"] == 3 and g.stats["role_by_recurrence"] == 4


# ── the sources and the census ───────────────────────────────────────

def test_the_census_counts_the_made_up_world(world):
    c = P.census(teams_chats=CHATS)
    assert c["sources"] == dict.fromkeys(P.SOURCES, "read") and c["sources_skipped"] == 0
    assert c["identifiers"]["distinct"] == 27 and c["identifiers"]["teams"] == 2
    assert c["identifiers"]["by_source"] == {
        "briefs": 2, "cases": 2, "engaged": 1, "ledger": 8, "people_table": 3, "project_messages": 1,
        "project_people": 1, "records": 5, "self": 2, "style": 5, "teams": 3}
    assert c["identifiers"]["not_an_identifier"] == {"ledger": 1}
    assert c["exact"] == {"raw_strings": 29, "collapsed": 2, "ledger_raw_strings": 10,
                          "ledger_senders": 8, "ledger_collapsed": 2}
    assert c["links"] == {"P2": 1, "self": 1}
    assert c["persons"] == {"total": 25, "two_or_more_identifiers": 2, "person": 20, "self": 1, "service": 4}
    assert c["service"] == {"role_local_parts": 5, "role_by_words": 2, "role_by_recurrence": 3,
                            "role_with_a_full_name": 1, "service_persons": 4}
    assert c["proposals"] == {"C1": 2, "C2": 2, "C3": 2, "C5": 1, "distinct_pairs": 7, "c1_groups": 2,
                              "touching_service": 0, "touching_self": 0}
    assert c["if_all_confirmed"] == {"persons": 18, "groups_joined": 5, "identifiers_in_them": 12,
                                     "largest": 3}
    assert c["never_proposed"] == {"one_word_name_groups": 1, "same_local_part_unrelated_domains": 2}
    assert c["names"] == {"record_names": 4, "one_person": 1, "several": 1, "no_person": 1, "one_word": 1,
                          "no_address": 2, "identifiers_with_a_name": 11,
                          "identifiers_with_two_or_more_names": 1}
    assert c["self"] == {"tagger": 1, "admissions": 1, "disagree": 2}
    assert c["rows"] == {"core_with_address": 9, "core_without_address": 2, "not_an_address": 1,
                         "sender_in_people_table": 3, "sender_with_a_person": 9, "sender_in_a_proposal": 5}


def test_the_census_reads_the_teams_chats_from_the_latest_briefing(world):
    assert P.census()["identifiers"]["teams"] == 2


def test_without_owner_sources_they_are_marked_not_read(world):
    c = P.census(owner=False, teams_chats=CHATS)
    assert {k: c["sources"][k] for k in P.OWNER_SOURCES} == dict.fromkeys(P.OWNER_SOURCES, "not read")
    assert c["identifiers"]["distinct"] == 17 and c["links"] == {"P2": 0, "self": 0}


def test_a_missing_or_failing_source_is_skipped_and_counted(world, monkeypatch, capsys):
    import style_profiles
    monkeypatch.setattr(style_profiles, "DB_PATH", world / "nowhere.db")
    (world / "private" / remote_llm.STORE_DIRNAME / "engaged.json").unlink()

    def boom(*a, **k):
        raise RuntimeError("pat.doe@example.edu broke it")
    monkeypatch.setattr(P, "_read_records", boom)
    c = P.census(teams_chats=None)
    assert c["sources"]["style"] == "missing" and c["sources"]["engaged"] == "missing"
    assert c["sources"]["records"] == "failed" and c["sources"]["ledger"] == "read"
    assert c["sources_skipped"] == 3
    err = capsys.readouterr().err
    assert "records source was skipped" in err and "@" not in err


def test_no_name_or_address_reaches_the_census(world, capsys):
    assert P.main(["census"]) == 0
    text = capsys.readouterr().out
    assert "identifiers: 27 distinct" in text and "a person today (people table) 3, after 9" in text
    _clean(text)
    assert P.main(["census", "--json"]) == 0
    _clean(capsys.readouterr().out)


def test_the_census_opens_nothing_for_writing(world, monkeypatch):
    seen = {"os": [], "sqlite": [], "open": []}
    real_os_open, real_connect, real_open = os.open, sqlite3.connect, builtins.open

    def os_open(path, flags, *a, **k):
        seen["os"].append((str(path), flags))
        return real_os_open(path, flags, *a, **k)

    def connect(target, *a, **k):
        seen["sqlite"].append(str(target))
        return real_connect(target, *a, **k)

    def b_open(file, mode="r", *a, **k):
        seen["open"].append((str(file), mode))
        return real_open(file, mode, *a, **k)
    monkeypatch.setattr(os, "open", os_open)
    monkeypatch.setattr(sqlite3, "connect", connect)
    monkeypatch.setattr(builtins, "open", b_open)
    P.census()
    writes = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC
    assert seen["os"] and not [p for p, f in seen["os"] if f & writes]
    assert len(seen["sqlite"]) == 2 and all("mode=ro" in t for t in seen["sqlite"])
    assert not [f for f, m in seen["open"] if set(m) & set("wax+")]


def test_a_process_that_is_not_the_owners_is_refused(world, monkeypatch, capsys):
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: False)
    with pytest.raises(P.NotOwner, match="not the owner's"):
        P.read_sources()
    with pytest.raises(P.NotOwner):
        P.census()
    with pytest.raises(P.NotOwner):
        P.directory_probe(cache_text="{}")
    assert P.main(["census"]) == 2 and "run it as the owner" in capsys.readouterr().err
    assert P.shadow_path() is None and P.shadow(now=NOW) == []
    assert not (world / "private" / P.SHADOW_DIR).exists()


# ── the shadow ───────────────────────────────────────────────────────

def _log(world) -> Path:
    return world / "private" / P.SHADOW_DIR / P.SHADOW_FILE


def test_the_shadow_logs_links_proposals_and_counts_as_salted_hashes(world):
    first = P.shadow(now=NOW, briefing={"recent_teams_dms": {"chats": CHATS}})
    codes = sorted(r["code"] for r in first)
    assert codes == sorted(["would_link:P2", "would_link:self", "would_propose:C1", "would_propose:C1",
                            "would_propose:C2", "would_propose:C2", "would_propose:C3", "would_propose:C3",
                            "would_propose:C5", "baseline", "census"])
    assert all(re.fullmatch(r"pair:#[0-9a-f]{16}", r["key"]) for r in first if r["code"].startswith("would"))
    census = next(r for r in first if r["code"] == "census")["counts"]
    assert census["proposals"]["distinct_pairs"] == 7
    log = _log(world)
    text = log.read_text()
    _clean(text)
    assert all(set(json.loads(x)) <= set(P.SHADOW_LINE_KEYS) for x in text.splitlines())
    d = log.parent
    assert oct(d.stat().st_mode & 0o777) == "0o700"
    for f in (log, d / P.SALT_FILE, d / P.STATE_FILE):
        assert oct(f.stat().st_mode & 0o777) == "0o600"
    _clean((d / P.STATE_FILE).read_text())
    # Once a day: the afternoon run reads nothing and writes nothing.
    assert P.shadow(now=NOW + timedelta(hours=3)) == []
    assert log.read_text() == text


def test_the_shadow_writes_each_code_and_key_once_a_day(world):
    first = P.shadow(now=NOW, briefing={"recent_teams_dms": {"chats": CHATS}})
    (_log(world).parent / P.STATE_FILE).unlink()
    assert len(first) == 11
    assert P.shadow(now=NOW + timedelta(hours=1), briefing={"recent_teams_dms": {"chats": CHATS}}) == []
    assert len(_log(world).read_text().splitlines()) == 11


def test_the_next_days_shadow_says_what_changed(world):
    chats = {"recent_teams_dms": {"chats": CHATS}}
    P.shadow(now=NOW, briefing=chats)
    conn = sqlite3.connect(str(ledger.DB_PATH))
    conn.execute("UPDATE people SET aliases = '' WHERE email = 'casey@example.edu'")
    conn.execute("INSERT INTO ledger (id, type, status, from_email, created_at, updated_at) VALUES "
                 "('r13', 'task', 'open', 'new.person@example.edu', 'x', 'x')")
    conn.commit()
    conn.close()
    nxt = P.shadow(now=NOW + timedelta(days=1), briefing=chats)
    codes = [r["code"] for r in nxt]
    assert codes.count("new_ident") == 1 and codes.count("proposal_gone:C3") == 1
    assert "baseline" not in codes and codes.count("would_propose:C3") == 1
    _clean(_log(world).read_text())


def test_a_day_with_other_sources_read_compares_nothing(world, monkeypatch):
    chats = {"recent_teams_dms": {"chats": CHATS}}
    P.shadow(now=NOW, briefing=chats)

    def boom(*a, **k):
        raise OSError("the disk is busy")
    monkeypatch.setattr(P, "_read_style", boom)
    nxt = P.shadow(now=NOW + timedelta(days=1), briefing=chats)
    codes = [r["code"] for r in nxt]
    assert "sources_changed" in codes and "new_ident" not in codes
    assert not any(c.startswith(("proposal_gone", "link_gone")) for c in codes)
    census = next(r for r in nxt if r["code"] == "census")["counts"]
    assert census["sources"]["style"] == "failed" and "style" not in census["identifiers"]["by_source"]
    # The day after, with the same sources as the last run, it compares again.
    third = P.shadow(now=NOW + timedelta(days=2), briefing=chats)
    assert "sources_changed" not in [r["code"] for r in third]


def test_a_shadow_out_of_time_compares_nothing_and_keeps_no_state(world):
    got = P.shadow(now=NOW, budget_s=-1.0)
    assert [r["code"] for r in got] == ["incomplete"]
    assert not (_log(world).parent / P.STATE_FILE).exists()


def test_the_shadow_writes_only_into_its_own_folder(world, monkeypatch):
    real_os_open = os.open
    writes = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC
    wrote = []

    def os_open(path, flags, *a, **k):
        if flags & writes:
            wrote.append((str(path), k.get("dir_fd")))
        return real_os_open(path, flags, *a, **k)
    monkeypatch.setattr(os, "open", os_open)
    P.shadow(now=NOW, briefing={"recent_teams_dms": {"chats": CHATS}})
    people_dir = str(world / "private" / P.SHADOW_DIR)
    assert wrote and all(p.startswith(people_dir) or (fd is not None and p.startswith("."))
                         for p, fd in wrote)
    assert sorted(x.name for x in (world / "private" / P.SHADOW_DIR).iterdir()) == sorted(
        [P.SALT_FILE, P.SHADOW_FILE, P.STATE_FILE])


def test_the_report_reads_the_counts(world, capsys, monkeypatch):
    monkeypatch.setattr(P, "_now", lambda: NOW + timedelta(days=2))
    P.shadow(now=NOW, briefing={"recent_teams_dms": {"chats": CHATS}})
    rep = P.report(7, today=NOW.date())
    assert rep["runs"] == 1 and rep["lines"] == 11 and rep["keys"] == 9
    assert rep["by"]["would_propose:C1"] == 2 and rep["latest"]["identifiers"]["distinct"] == 27
    assert P.report(7, today=NOW.date() + timedelta(days=30))["lines"] == 0
    assert P.main(["report", "--days", "3"]) == 0
    out = capsys.readouterr().out
    assert "the last 3 days: 1 run, 11 lines over 9 keys" in out and "identifiers: 27 distinct identifiers" in out
    _clean(out)


def test_nothing_runs_or_is_written_while_the_switch_is_off(world, monkeypatch):
    monkeypatch.setattr(remote_llm, "config", lambda: remote_llm._off())
    assert remote_llm._off()["people"] == "off" and P.shadow_on() is False
    monkeypatch.setattr(P, "spawn_shadow", lambda *a, **k: pytest.fail("the shadow started"))
    monkeypatch.setattr(P, "shadow", lambda *a, **k: pytest.fail("the shadow ran"))
    remote_briefing.people_shadow(NOW)
    assert not (world / "private" / P.SHADOW_DIR).exists()


def test_the_run_starts_the_shadow_in_a_process_of_its_own_once_a_day(world, monkeypatch):
    monkeypatch.setattr(P, "_now", lambda: NOW)
    started = []

    def popen(cmd, **kw):
        started.append((cmd, kw))
    assert P.spawn_shadow(now=NOW, popen=popen) == {"started": True}
    (cmd, kw), = started
    assert cmd[1:] == [str(REPO / "preprocessor" / "people.py"), "shadow"]
    assert kw["start_new_session"] and kw["stdout"] == kw["stderr"] == kw["stdin"]
    # The process's own run: the CLI verb.
    assert P.main(["shadow"]) == 0 and _log(world).exists()
    assert P.spawn_shadow(now=NOW + timedelta(hours=3), popen=popen) == {"started": False, "why": "done today"}
    assert len(started) == 1


def test_a_shadow_failure_never_reaches_the_run(world, monkeypatch, capsys):
    monkeypatch.setattr(P, "shadow_on", lambda cfg=None: True)
    monkeypatch.setattr(P, "_now", lambda: NOW)

    def boom(*a, **k):
        raise RuntimeError("the store is gone")
    monkeypatch.setattr(P, "spawn_shadow", boom)
    remote_briefing.people_shadow(NOW)
    assert "people shadow was skipped" in capsys.readouterr().err
    # A failing run in its own process leaves one line: the error's kind.
    monkeypatch.setattr(P, "read_sources", boom)
    assert P.main(["shadow"]) == 1
    lines = [json.loads(x) for x in _log(world).read_text().splitlines()]
    assert [(x["code"], x["key"]) for x in lines] == [("failed", "RuntimeError")]
    assert "the store is gone" not in _log(world).read_text()


def test_a_morning_run_with_the_shadow_on_starts_it_and_a_failing_start_leaves_the_post(
        world, monkeypatch):
    import context_world as W
    rb = remote_briefing
    path = W.build(world / "run-ledger.db")
    monkeypatch.setattr(ledger, "DB_PATH", path)
    monkeypatch.setattr(P, "shadow_on", lambda cfg=None: True)
    monkeypatch.setattr(rb, "outlook_links", lambda convs, **k: {})
    monkeypatch.setattr(rb, "_rules", lambda: "")
    monkeypatch.setattr(rb, "room_slices", lambda *a, **k: [])
    started = []
    monkeypatch.setattr(P, "spawn_shadow", lambda **k: started.append(k) or {"started": True})
    plan = {"get_done_today": [], "flexes": [], "drafts": [], "needs_you": [], "escalate": []}

    def chat(messages, **kw):
        return json.loads(json.dumps(plan)), {"latency_ms": 1}
    b = {"open_obligations": ledger.with_owner_decisions(W.open_rows(path), path), "recently_closed": []}
    kw = dict(run_id="cron-morning-briefing-1", now=NOW, chat=chat, audit=lambda *a, **k: {},
              drafter=lambda *a, **k: {"ok": True}, queue=lambda *a, **k: 0, keep_records=False)
    text, rec = rb.run("morning-briefing", b, **kw)
    assert started == [{"now": NOW}] and "people" not in rec

    def boom(*a, **k):
        raise RuntimeError("the store is gone")
    monkeypatch.setattr(P, "spawn_shadow", boom)
    text2, _rec2 = rb.run("morning-briefing", b, **kw)
    assert text2 == text
    # A dry run never starts it.
    monkeypatch.setattr(P, "spawn_shadow", lambda *a, **k: pytest.fail("the shadow started on a dry run"))
    rb.run("morning-briefing", b, **{**kw, "dry_run": True})


def test_the_shadow_over_the_run_ledger_writes_its_log(world, monkeypatch):
    import context_world as W
    monkeypatch.setattr(ledger, "DB_PATH", W.build(world / "run-ledger.db"))
    got = P.shadow(now=NOW, briefing={})
    codes = [r["code"] for r in got]
    assert "census" in codes and "baseline" in codes
    census = next(r for r in got if r["code"] == "census")["counts"]
    # The run's ledger has no project store or case tables: those sources are missing.
    assert census["sources"]["people_table"] == census["sources"]["cases"] == "missing"
    assert census["sources"]["ledger"] == "read"
    _clean(_log(world).read_text())


def test_the_switch_is_one_the_owner_can_set(world, monkeypatch):
    assert remote_llm.SWITCHES["people"] == ("off", "shadow")
    priv = world / "private"
    cfg = {"endpoint": "https://llm.example.edu/v1", "model": "m-1", "people": "shadow"}
    owner_trust.write_owner_file(priv / remote_llm.CONFIG_FILE, json.dumps(cfg).encode(), mode=0o600)
    assert remote_llm.config()["people"] == "shadow" and P.shadow_on() is True
    cfg["people"] = "on"
    owner_trust.write_owner_file(priv / remote_llm.CONFIG_FILE, json.dumps(cfg).encode(), mode=0o600)
    assert remote_llm.config()["people"] == "off"
    assert remote_llm.set_switch("people", "shadow")["after"] == "shadow"


# ── the directory probe ──────────────────────────────────────────────

CACHE = {
    "AccessToken": {
        "at-1": {"credential_type": "AccessToken", "secret": "SECRET-ACCESS-TOKEN",
                 "target": "https://graph.microsoft.com/Mail.ReadWrite https://graph.microsoft.com/People.Read "
                           "https://graph.microsoft.com/User.ReadBasic.All openid profile"},
        "at-2": {"credential_type": "AccessToken", "secret": "SECRET-OTHER",
                 "target": "https://outlook.office.com/User.Read.All"}},
    "RefreshToken": {"rt-1": {"credential_type": "RefreshToken", "secret": "SECRET-REFRESH",
                              "target": "Chat.Read offline_access"}},
}


@pytest.fixture
def no_network(monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("the probe opened a socket")
    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


def test_the_probe_reads_the_cached_tokens_scopes_and_never_a_token(world, no_network, capsys):
    auth = world / "ea" / "auth"
    auth.mkdir(mode=0o700)
    (auth / "msal_token_cache.json").write_text(json.dumps(CACHE))
    p = P.directory_probe(settings={})
    assert p["read_from"] == "token cache"
    assert p["reads"] == {"user_by_id": True, "org_fields": False, "manager": False, "chat_members": True,
                          "relevant_people": True, "own_contacts": False}
    assert p["proof"] is True
    # Another resource's scope is not Graph's.
    assert "User.Read.All" not in p["scopes"]
    assert P.main(["directory-probe"]) == 0
    out = capsys.readouterr().out
    assert "SECRET" not in out + json.dumps(p) and "joined by proof" in out


def test_the_probe_falls_back_to_the_sign_in_settings_then_says_it_has_nothing(world, no_network):
    p = P.directory_probe(cache_text=None, settings={"GRAPH_SCOPES": "Mail.ReadWrite,Contacts.Read User.Read.All"})
    assert p["read_from"] == "sign-in settings"
    assert p["reads"]["own_contacts"] and p["reads"]["org_fields"] and p["reads"]["manager"]
    assert p["reads"]["user_by_id"] and p["proof"]
    empty = P.directory_probe(cache_text=None, settings={})
    assert empty["read_from"] == "nothing" and not any(empty["reads"].values())
    assert "sign in again" in P.probe_lines(empty)[0]


# ── the organization vocabulary ──────────────────────────────────────

def test_the_organization_words_follow_the_w3c_organization_ontology():
    def fields(t):
        return set(t.__annotations__)
    assert {"member", "organization", "role", "member_during"} <= fields(P.Membership)
    assert {"post_in", "role", "held_by", "reports_to", "level"} <= fields(P.Post)
    assert {"name", "level"} <= fields(P.Role) and "unit_of" in fields(P.OrganizationalUnit)
    assert {"start", "end"} == fields(P.Interval) and {"subject", "reports_to"} <= fields(P.ReportsTo)
    src = (REPO / "preprocessor" / "people.py").read_text()
    for term in ("org:Membership", "org:Post", "org:Role", "org:OrganizationalUnit", "org:reportsTo",
                 "org:memberDuring", "jobTitle", "companyName", "department", "manager"):
        assert term in src
    assert "`level` is not an ORG term" in src


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
