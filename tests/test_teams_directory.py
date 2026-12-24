"""A Teams chat whose source gives a person's directory id and no address:
the owner's people list gives the address, by the exact id and nothing
else, and every known address and name of the person is held to the keep
rules.
Names, addresses and ids here are made up."""
from __future__ import annotations

import json
import os
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "preprocessor")]

import mail_privacy as mp  # noqa: E402
import owner_trust as ot  # noqa: E402
import people  # noqa: E402
import privacy_rules as pr  # noqa: E402
import teams_directory as td  # noqa: E402
from test_keep_levels import SECRET, _is_kept, _rules, _teams, _write_cfg, env  # noqa: E402,F401

PAT, KIM, SAM = (f"0000000{n}-aaaa-4000-8000-00000000000{n}" for n in (1, 2, 3))
STRANGER = "0000000f-aaaa-4000-8000-00000000000f"
URL = "https://graph.microsoft.com/v1.0/me/people"
T0 = 1_800_000_000.0


def _entry(oid, name, *addresses, upn=None, sub="OrganizationUser", cls="Person"):
    return {"id": oid, "displayName": name, "personType": {"class": cls, "subclass": sub},
            "scoredEmailAddresses": [{"address": a} for a in addresses],
            "userPrincipalName": upn if upn is not None else (addresses or ("",))[0]}


def _by_id(oid, name="Kim Example", cid="t1", key="userId"):
    """A chat as the teams-dms plugin gives it: an id and no address."""
    return _teams(cid, name=name, email="", members=[{"displayName": name, "email": "", key: oid}])


class Graph:
    """/me/people, one page per item; an exception or a status in its place
    fails that request."""
    GRAPH_URL = "https://graph.microsoft.com/v1.0"

    def __init__(self, *pages):
        self.pages, self.calls = list(pages), []

    def _headers(self):
        return {}

    def _check_endpoint(self, url):
        assert url.startswith(self.GRAPH_URL + "/")
        return url

    def _http(self, method, url, **kw):
        assert method == "GET" and url.split("?")[0] == URL and kw["timeout"] <= 30
        n = len(self.calls)
        self.calls.append(kw.get("params"))
        page = self.pages[min(n, len(self.pages) - 1)]
        if isinstance(page, Exception):
            raise page
        if isinstance(page, int):
            return types.SimpleNamespace(status_code=page, json=lambda: {})
        more = {"@odata.nextLink": f"{URL}?$skip={n + 1}"} if n + 1 < len(self.pages) else {}
        return types.SimpleNamespace(status_code=200, json=lambda: {"value": page, **more})


@pytest.fixture
def directory(env, monkeypatch):  # noqa: F811
    """use(*pages) sets what Graph answers; the clock stands still at
    clock[0]. The rules name a domain, so a chat needs an address."""
    import accounts
    clock = [T0]
    monkeypatch.setattr(people, "owner_process", lambda: True)
    monkeypatch.setattr(td.time, "time", lambda: clock[0])
    _write_cfg(env, keep_from_frontier={"domains": ["mil"], "addresses": [], "admissions": True})

    def use(*pages):
        graph = Graph(*pages)
        monkeypatch.setattr(accounts, "mail", lambda: graph)
        return graph
    use([_entry(PAT, "Pat Partner", "pat@unit.example.mil"), _entry(KIM, "Kim Example", "kim@example.edu")])
    return types.SimpleNamespace(use=use, clock=clock, priv=env)


def test_an_exact_id_opens_a_chat_and_the_address_decides(directory):
    assert not _is_kept(_by_id(KIM))
    assert _is_kept(_by_id(PAT, "Pat Partner"))
    assert not _is_kept(_by_id("8:orgid:" + KIM.upper(), key="mri_oid"))
    # an address found is for the decision alone
    assert "kim@example.edu" not in json.dumps(mp.chats_view([_by_id(KIM)]))
    # a 1:1 chat may carry the id itself
    assert not _is_kept({**_teams(name="Kim Example", email=""), "userId": KIM})


def test_a_name_is_never_proof(directory):
    assert _is_kept(_by_id(STRANGER, "Kim Example"))
    assert _is_kept(_by_id("", "Kim Example"))
    assert _is_kept(_by_id("not an id", "Kim Example"))
    assert _is_kept(_teams(name="Kim Example", email=""))       # the plugin's version with no ids
    two = _by_id(KIM)
    two["members"][0]["oid"] = SAM
    assert _is_kept(two)


@pytest.mark.parametrize("entry", [
    _entry(KIM, "Kim Example", "kim@example.edu", sub="Guest"),
    _entry(KIM, "Kim Example", "kim@example.edu", sub="Guest", cls="Other"),
    _entry(KIM, "Kim Example", "kim@example.edu", sub="ImplicitContact"),
    _entry(KIM, "Kim Example", "kim@example.edu", sub="Unknown"),
    _entry(KIM, "Kim Example", "kim@example.edu", upn="kim_other.example#EXT#@example.edu"),
    _entry(KIM, "Kim Example", upn="kim@example.edu"),
    _entry(KIM, "Kim Example", "kim@example.edu", "no address"),
    {**_entry(KIM, "Kim Example", "kim@example.edu"), "personType": None},
    {**_entry(KIM, "Kim Example", "kim@example.edu"), "scoredEmailAddresses": "kim@example.edu"},
])
def test_only_a_user_of_the_organization_with_readable_addresses_counts(directory, entry):
    directory.use([entry])
    assert _is_kept(_by_id(KIM))


def test_an_id_the_list_gives_twice_is_nobody(directory):
    directory.use([_entry(KIM, "Kim Example", "kim@example.edu"), _entry(KIM, "Kim Example", "k@example.edu"),
                   _entry(SAM, "Sam Sample", "sam@example.edu")])
    assert _is_kept(_by_id(KIM)) and not _is_kept(_by_id(SAM, "Sam Sample"))


@pytest.mark.parametrize("entries", [
    [_entry(KIM, "Kim Example", "kim@example.edu", "kim@lab.example.mil")],
    [_entry(KIM, "Kim Example", "kim@example.edu", upn="kexample@lab.example.mil")],
    # the same full name on another entry can hold back, never open
    [_entry(KIM, "Kim Example", "kim@example.edu"),
     _entry("contact-1", "Example, Kim", "kim@lab.example.mil", sub="ImplicitContact")],
])
def test_any_kept_address_of_the_person_holds_the_chat(directory, entries):
    directory.use(entries)
    assert _is_kept(_by_id(KIM))


def test_the_people_store_adds_addresses_that_hold_a_chat(directory, monkeypatch):
    known = {f"mail:{a}": "p1" for a in ("kim@example.edu", "kim@lab.example.mil")}
    monkeypatch.setattr(people, "person_for", lambda kind, v, conn=None: known.get(f"{kind}:{v}"))
    monkeypatch.setattr(people, "identifiers_of", lambda person, conn=None: list(known))
    monkeypatch.setattr(people, "_open_read", lambda: types.SimpleNamespace(close=lambda: None))
    assert _is_kept(_by_id(KIM))
    # an address the chat itself gives is held to the same rules
    assert _is_kept(_teams(name="Kim Example", email="kim@example.edu"))
    known.clear()
    assert not _is_kept(_by_id(KIM))
    # the store alone opens nothing
    known.update({f"teams:{STRANGER}": "p2", "mail:sam@example.edu": "p2"})
    assert _is_kept(_by_id(STRANGER, "Sam Sample"))
    # a store that cannot be read may hold a kept address
    monkeypatch.setattr(people, "_open_read", lambda: 1 / 0)
    assert _is_kept(_by_id(KIM))


def test_an_opening_rule_for_one_address_does_not_open_another(directory):
    directory.use([_entry(KIM, "Kim Example", "kim@example.edu", "kim@lab.example.mil")])
    _rules({"text": "Kim is fine.", "match": "person:kim@example.edu", "level": "full"})
    assert _is_kept(_by_id(KIM))


def test_a_group_opens_only_when_every_member_is_known(directory):
    directory.use([_entry(KIM, "Kim Example", "kim@example.edu"), _entry(SAM, "Sam Sample", "sam@example.edu")])
    ids = lambda *oids: [{"displayName": "", "email": "", "userId": o} for o in oids]  # noqa: E731
    assert not _is_kept(_teams(kind="group", members=ids(KIM, SAM)))
    assert _is_kept(_teams(kind="group", members=ids(KIM, STRANGER)))
    assert _is_kept(_teams(kind="group", members=ids(KIM) + [{}]))


@pytest.mark.parametrize("pages", [
    (OSError("down"),), (403,), (503,), ([_entry(KIM, "Kim Example", "kim@example.edu")], 500), ("odd",)])
def test_a_failed_read_keeps_the_chat_and_is_not_tried_again_at_once(directory, pages):
    graph = directory.use(*pages)
    assert _is_kept(_by_id(KIM))
    asked = len(graph.calls)
    assert _is_kept(_by_id(KIM)) and len(graph.calls) == asked
    graph = directory.use([_entry(KIM, "Kim Example", "kim@example.edu")])
    directory.clock[0] += td.RETRY_S
    assert not _is_kept(_by_id(KIM)) and len(graph.calls) == 1


def test_a_mailbox_with_no_people_list_keeps_the_chat(directory, monkeypatch):
    import accounts
    monkeypatch.setattr(accounts, "mail", lambda: types.SimpleNamespace())
    assert _is_kept(_by_id(KIM))


def test_one_request_serves_every_chat_until_the_list_is_old(directory):
    graph = directory.use([_entry(KIM, "Kim Example", "kim@example.edu")], [_entry(SAM, "Sam Sample", "s@example.edu")])
    view = mp.chats_view([_by_id(KIM), _by_id(SAM, "Sam Sample", "t2"), _by_id(STRANGER, "Lee Doe", "t3")])
    assert ["kept_level" in c for c in view] == [False, False, True]
    assert [p and p["$top"] for p in graph.calls] == [td.PAGE_SIZE, None]      # one list, in its two pages
    graph = directory.use([_entry(KIM, "Kim Example", "kim@example.edu")])
    assert not _is_kept(_by_id(KIM)) and _is_kept(_by_id(STRANGER)) and graph.calls == []
    # an id the list does not hold asks again, once an hour at most
    directory.clock[0] += td.MISSING_EVERY_S
    assert not _is_kept(_by_id(KIM)) and graph.calls == []
    assert _is_kept(_by_id(STRANGER)) and _is_kept(_by_id(STRANGER)) and len(graph.calls) == 1
    # an old list is never used
    graph = directory.use(503)
    directory.clock[0] += td.MAX_AGE_S - 1
    assert not _is_kept(_by_id(KIM)) and graph.calls == []
    directory.clock[0] += 1
    assert _is_kept(_by_id(KIM)) and len(graph.calls) == 1
    # nor is one dated ahead of the clock
    directory.clock[0] = T0 - 60
    assert _is_kept(_by_id(KIM))


@pytest.mark.parametrize("domains", [["mil"], []])
def test_a_rule_by_name_is_held_to_every_known_name(directory, monkeypatch, domains):
    """The name the chat shows, the directory's and the people store's; with
    a rule that needs an address and without one."""
    _write_cfg(directory.priv, keep_from_frontier={"domains": domains, "addresses": [], "admissions": True})
    _rules({"text": "Keep Kimberly closer.", "match": "name:Kimberly Example", "level": "local"})
    directory.use([_entry(KIM, "Example, Kimberly", "kim@example.edu"), _entry(SAM, "Sam Sample", "sam@example.edu")])
    assert _is_kept(_by_id(KIM, "Kimberly Example")) and _is_kept(_by_id(KIM, "Kim Example"))
    given = _by_id(KIM, "Kim Example")
    given["members"][0]["email"] = "kim@example.edu"
    assert _is_kept(given)
    assert not _is_kept(_by_id(SAM, "Sam Sample"))
    # a name found is no name shown: a chat with none stays held back
    assert _is_kept(_by_id(SAM, ""))
    monkeypatch.setattr(people, "person_for", lambda kind, v, conn=None: "p1" if v == SAM else None)
    monkeypatch.setattr(people, "identifiers_of", lambda person, conn=None: [f"teams:{SAM}"])
    monkeypatch.setattr(people, "names_of", lambda person, conn=None: ["Sam Sample", "Kimberly Example"])
    monkeypatch.setattr(people, "_open_read", lambda: types.SimpleNamespace(close=lambda: None))
    assert _is_kept(_by_id(SAM, "Sam Sample"))


def test_an_address_the_chat_gives_is_held_to_the_same_list(directory):
    """The answer is the same whether or not another chat had the list read."""
    directory.use([_entry(KIM, "Kim Example", "kim@example.edu", upn="kexample@lab.example.mil")])
    given = _by_id(KIM)
    given["members"][0]["email"] = "kim@example.edu"
    assert _is_kept(given)
    # an id the list does not hold is no reason to read it again
    other = _by_id(STRANGER, "Lee Doe")
    other["members"][0]["email"] = "lee@example.edu"
    graph = directory.use(503)
    directory.clock[0] += td.MISSING_EVERY_S
    assert not _is_kept(other) and graph.calls == []
    # with no list the address the chat gives decides
    directory.clock[0] += td.MAX_AGE_S
    assert not _is_kept(other) and len(graph.calls) == 1


def test_no_request_goes_out_when_its_time_cannot_be_kept(directory, monkeypatch):
    graph = directory.use([_entry(KIM, "Kim Example", "kim@example.edu")])
    write, room = ot.write_owner_file, []

    def full_disk(path, *a, **k):
        if Path(path).name == td.FILE_NAME and not (room and room.pop()):
            raise OSError("no space")
        return write(path, *a, **k)
    monkeypatch.setattr(ot, "write_owner_file", full_disk)
    assert _is_kept(_by_id(KIM)) and _is_kept(_by_id(KIM)) and graph.calls == []
    # a list that cannot be kept is not asked for again at once
    room.append(True)
    assert _is_kept(_by_id(KIM)) and _is_kept(_by_id(KIM)) and len(graph.calls) == 1


def test_nothing_is_asked_when_no_rule_or_no_id_calls_for_it(directory):
    graph = directory.use(AssertionError("asked"))
    mine = _teams(email="kim@example.edu")
    assert not _is_kept(mine) and graph.calls == []             # the chat gives no id
    assert mp.chats_view([_by_id(PAT)], full=True)[0]["messages"]
    _write_cfg(directory.priv, mail="off")
    assert not _is_kept(_by_id(PAT))
    _write_cfg(directory.priv, keep_from_frontier={"domains": [], "addresses": [], "admissions": True})
    assert not _is_kept(_by_id(PAT))
    assert graph.calls == [] and not td.cache_path().exists()


def test_the_list_is_an_owner_file_and_one_that_fails_the_checks_is_not_used(directory, tmp_path):
    assert not _is_kept(_by_id(KIM))
    path = td.cache_path()
    assert path.parent == ot.private_dir() and path.stat().st_mode & 0o777 == 0o600
    good = path.read_text()
    graph = directory.use(503)
    path.chmod(0o666)
    assert _is_kept(_by_id(KIM)) and graph.calls == []
    path.unlink()
    planted = tmp_path / "planted"
    planted.write_text(good)
    path.symlink_to(planted)
    assert _is_kept(_by_id(KIM))
    path.unlink()
    for odd in ("not json", "[]", json.dumps({**json.loads(good), "people": {KIM: "kim@example.edu"}}),
                json.dumps({**json.loads(good), "people": {KIM: {"name": "", "addresses": []}}}),
                json.dumps({**json.loads(good), "version": 0})):
        path.write_text(odd)
        path.chmod(0o600)
        assert _is_kept(_by_id(KIM)), odd
    path.write_text(good)
    os.chmod(path, 0o600)
    assert not _is_kept(_by_id(KIM))


def test_only_an_owner_process_reads_the_list(directory, monkeypatch):
    graph = directory.use([_entry(KIM, "Kim Example", "kim@example.edu")])
    monkeypatch.setattr(people, "owner_process", lambda: False)
    assert _is_kept(_by_id(KIM)) and graph.calls == [] and not td.cache_path().exists()
    assert not _is_kept(_teams(email="kim@example.edu"))


def test_a_lookup_that_breaks_opens_nothing(directory, monkeypatch):
    monkeypatch.setattr(td, "book", lambda members: 1 / 0)
    assert _is_kept(_by_id(KIM)) and not _is_kept(_teams(email="kim@example.edu"))


def test_the_briefing_and_the_mediator_give_the_same_chats(directory, monkeypatch):
    import plugin_verbs
    import preprocess
    chats = [_by_id(PAT, "Pat Partner"), _by_id(KIM, cid="t2")]
    raw = json.dumps({"status": "ok", "chats": chats})
    monkeypatch.setattr(plugin_verbs, "call_alias", lambda *a, **k: (0, raw, ""))
    briefing = preprocess.get_teams_dms()
    out, refusal = mp.release_filter("plugin:teams-dms", "get-teams-dms", ["get-teams-dms"], "cron-morning-1", raw)
    assert refusal == "" and json.loads(out)["chats"] == briefing
    kept, plain = briefing
    assert SECRET not in json.dumps(kept) and "Pat" not in json.dumps(kept)
    assert plain["messages"] == chats[1]["messages"] and "members" not in plain
    assert "example.edu" not in out and KIM not in out


def test_the_graph_reader_gives_an_author_who_left_the_same_way(directory):
    """Graph gives an address for each member and an id for an author who
    has left; the list closes that gap too."""
    members = [{"displayName": "Kim Example", "email": "kim@example.edu", "userId": KIM},
               {"displayName": "Sam Sample", "email": "", "userId": SAM}]
    assert _is_kept(_teams(kind="group", members=members))
    directory.use([_entry(SAM, "Sam Sample", "sam@example.edu")])
    directory.clock[0] += td.MISSING_EVERY_S
    assert not _is_kept(_teams(kind="group", members=members))


def test_the_rules_say_when_an_address_is_needed(env):  # noqa: F811
    need = lambda keep, *rules: pr.chat_needs_address({"keep": keep, "rules": list(rules)})  # noqa: E731
    assert not need({}) and need({"domains": ["mil"]}) and need({"addresses": ["a@example.org"]})
    assert need({}, {"match": "person", "level": "facts"}) and need({}, {"match": "domain", "level": "local"})
    assert not need({}, {"match": "person", "level": "full"}) and not need({}, {"match": "name", "level": "local"})
    checks = lambda *rules: pr.chat_checks_people({"keep": {}, "rules": list(rules)})  # noqa: E731
    assert checks({"match": "name", "level": "local"}) and checks({"match": "domain", "level": "facts"})
    assert not checks() and not checks({"match": "person", "level": "full"}, {"match": "topic", "level": "facts"})
