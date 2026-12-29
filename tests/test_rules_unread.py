"""When Tacitus cannot read the owner's privacy rules or keep list, it keeps
mail private and says so: every reader of a level, every lane that holds
mail back, the doctor's line, the status light and the sentinel, and each of
them as before once the file is repaired. Made-up people and domains only; nothing
reaches the network or the real private dir."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preprocessor"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import keep_gate  # noqa: E402
import mail_mediator  # noqa: E402
import mail_privacy as mp  # noqa: E402
import model_routing as mr  # noqa: E402
import owner_trust  # noqa: E402
import preferences as prefs  # noqa: E402
import privacy_rules as pr  # noqa: E402
import remote_llm as rl  # noqa: E402
import sentinel  # noqa: E402
import status_light as L  # noqa: E402
from plain_words import JARGON  # noqa: E402

ME = "owner@example.edu"
QUINN, SAM, PAT = "quinn@partner.example.org", "sam@listed.example.org", "pat@other.example.net"
KEEP = {"domains": ["mil"], "addresses": [SAM], "admissions": True}
ENTRY = {"id": "p-9", "kind": "instruction", "scopes": ["privacy"], "text": "Keep Pat close.",
         "date": "2026-11-02", "status": "active",
         "privacy": {"match": "person", "value": PAT, "level": "local"}}


def _with(**over):
    return {**ENTRY, "privacy": {**ENTRY["privacy"], **over}}


BAD_STORES = ["", "{", "[]", "null", '"rules"', '{"Rules": []}', '{"rules": null}', '{"rules": {}}', '{"rules": "none"}']
BAD_ENTRIES = [None, 7, "keep Pat close", [ENTRY], {}, {**ENTRY, "privacy": None}, {**ENTRY, "privacy": "local"},
               {**ENTRY, "privacy": {**ENTRY["privacy"], "level": "closed"}},
               {**ENTRY, "privacy": {**ENTRY["privacy"], "match": "team"}},
               {**ENTRY, "privacy": {**ENTRY["privacy"], "value": ""}},
               {**ENTRY, "status": "on"}, {**ENTRY, "status": None},
               *[_with(match="domain", value=v) for v in (
                   ["third.example.com"], {"third.example.com": True}, 3.5, "third.example.com, other.example.net",
                   "third.example.com other.example.net", "*.example.com", "https://third.example.com",
                   "<third.example.com>", "third..example.com", "example")],
               *[_with(match="name", value=v) for v in (
                   {"first": "Pat"}, ["Pat Doe"], "Pat Doe; Sam Roe", "Pat Doe <pat@other.example.net>")],
               _with(value=[PAT]), _with(value="pat@other..example.net"),
               *[_with(match=m) for m in ("participant", "topic", "engaged", "attachments")],
               *[{**_with(level="full"), "id": i} for i in (["p-9"], {"p": 9}, 9, None)],
               {**ENTRY, "id": "privacy-applicant-mail"},
               {**ENTRY, "id": "privacy-engaged-applicants", "privacy": {"match": "engaged", "level": "local"}},
               {**ENTRY, "scopes": None}, {**ENTRY, "scopes": "privacy"}, {**ENTRY, "scopes": ["mail"]}]
BAD_KEEP = [None, 3, True, "mil", ["mil"], {**KEEP, "domains": None}, {**KEEP, "domains": 3},
            {**KEEP, "domains": {"mil": True}}, {**KEEP, "domains": [["mil"]]}, {**KEEP, "domains": ["mil", 3]},
            {**KEEP, "domains": "mil, example.org"}, {**KEEP, "domains": ["mil example.org"]},
            {**KEEP, "addresses": None}, {**KEEP, "addresses": {"a": SAM}},
            {**KEEP, "addresses": [None]}, {**KEEP, "addresses": ["Sam Example"]},
            {**KEEP, "people": [SAM]}]
# Private settings that are JSON and whose mail gate cannot be read: a key
# with None as its value is not in the file at all.
BAD_GATE = [*[{"mail": json.dumps(v)} for v in (None, True, 1, [], ["enforce"], {}, "", "enforced", "on")],
            *[{"endpoint": v} for v in ("null", "[]", '["https://llm.example.edu/v1"]', "3", '""',
                                        '"http://llm.example.edu/v1"', None)],
            *[{"model": v} for v in ("null", '""', "false", None)],
            {"mail": "null", "endpoint": None}]


@pytest.fixture
def env(tmp_path, monkeypatch):
    d, ea = tmp_path / "private", tmp_path / "ea"
    d.mkdir(mode=0o700)
    (ea / "config").mkdir(parents=True)
    (ea / "state").mkdir()
    (ea / "config" / "user-profile.json").write_text(json.dumps({"email": ME}))
    monkeypatch.setenv("EA_PRIVATE_DIR", str(d))
    monkeypatch.setenv("EA_DIR", str(ea))
    monkeypatch.setattr(prefs, "PREFS_FILE", ea / "config" / "preferences.json")
    monkeypatch.setattr(rl, "_owner", lambda: True)
    monkeypatch.setattr(mp, "_user_addresses", lambda: {ME})
    _config(d)
    _store(d)
    return d


def _fresh():
    mp._INDEX_CACHE.update(mtime=None, index=None)
    pr.reset()


def _config(d, raw=None, **over):
    cfg = {"endpoint": "https://llm.example.edu/v1", "model": "m-1", "mail": "enforce", "scheduling": "off",
           "keep_from_frontier": KEEP, **over}
    owner_trust.write_owner_file(d / rl.CONFIG_FILE, (raw if raw is not None else json.dumps(cfg)).encode(),
                                 mode=0o600)
    _fresh()


def _gate(d, bad, **over):
    """The good settings with the raw text of some keys replaced."""
    keys = {k: json.dumps(v) for k, v in {"endpoint": "https://llm.example.edu/v1", "model": "m-1",
                                          "mail": "enforce", rl.KEEP_KEY: KEEP, **over}.items()}
    _config(d, raw="{%s}" % ", ".join(f'"{k}": {v}' for k, v in {**keys, **bad}.items() if v is not None))


def _store(d, *extra, raw=None):
    data = {"version": 1, "rules": [], "calibration": []}
    pr.seed(data)
    prefs.add_rule(data, kind="instruction", scopes=["privacy"], text="Keep Quinn close.", quote="x",
                   source="chat", match=f"person:{QUINN}", level="local", date_str="2026-11-01")
    data["rules"] += extra
    owner_trust.write_owner_file(d / pr.STORE_FILE, (raw if raw is not None else json.dumps(data)).encode(),
                                 mode=0o600)
    _fresh()
    return len(data["rules"])


def _level(frm, body="Lunch tomorrow?", subject="Lunch"):
    msg = {"id": "m1", "conversationId": "c1", "subject": subject,
           "from": {"emailAddress": {"address": frm, "name": "Someone Else"}},
           "toRecipients": [{"emailAddress": {"address": ME}}], "ccRecipients": []}
    return mp.keep_decision(msg, body, rl.config(), ctx=mp.keep_context(rl.config()))[1]["level"]


def _applicant():
    return _level("someone@mail.example.net", subject="Prospective PhD student, Fall 2027",
                  body="Dear Professor, I am a prospective PhD student and I am seeking PhD positions in your "
                       "lab. My CV is attached.")


def _light():
    """What the light says of the rules, from the sources it really reads.
    The sentinel fails on the same condition and with the same line, and
    adds no second condition to the light."""
    got = L.conditions(L.Ctx.__new__(L.Ctx), [s for s in L.SOURCES if s[0] == "privacy"])
    [check] = [fn for name, fn in sentinel.CHECKS if name == "privacy_readable"]
    ok, detail = check()
    assert ok is not bool(got) and "privacy_readable" in L.SENTINEL_NOISE
    for c in got:
        assert c.id == "privacy" and detail == f"{c.line} Repair: {c.detail}"
    return got


GATE_HOLDS = "mail is held to its facts and every Teams chat is kept"
LANES_HOLD = "mail is held to its facts where it is sorted, summed up, listed or handed to a plugin"


def _said(where, held=GATE_HOLDS):
    """The doctor's line and the status light name it, in one place each,
    with the step, and quote nothing of the rules."""
    status, _detail, fix = pr.doctor_row()
    assert status == "WARN" and where in fix, fix
    assert held in fix
    [c] = _light()
    assert ("Teams" in c.line) == (held == GATE_HOLDS)
    assert (c.id, c.level, c.push) == ("privacy", "problem", True) and where in c.detail
    for words in (c.title, c.line, c.todo):
        assert not JARGON.search(words) and "—" not in words, words
    for text in (fix, c.line, c.detail):
        for word in ("Quinn", "Pat ", QUINN, PAT, SAM, "listed.example"):
            assert word not in text, text


def _good(env):
    assert (_level(QUINN), _level(SAM), _level("a@unit.example.mil"), _level(PAT)) == \
        ("local", "local", "local", "full")
    assert pr.doctor_row()[0] == "PASS" and _light() == []
    assert pr.repairs() == [] and "keep_unread" not in rl.config()


# ── what is read is as before; what cannot be read keeps mail ─────────

def test_good_rules_say_nothing_and_change_nothing(env):
    _good(env)
    # no file at all is a new install, not a damaged one
    (env / pr.STORE_FILE).unlink()
    _fresh()
    assert _level(QUINN) == "full" and _level(SAM) == "local" and pr.repairs() == [] and _light() == []
    (env / rl.CONFIG_FILE).unlink()
    _fresh()
    assert _level(SAM) == "full" and rl.mode("mail") == "off" and pr.repairs() == [] and _light() == []
    # nor is a folder with no settings file in it, whatever else is wrong with it
    env.chmod(0o775)
    assert rl.mode("mail") == "off" and "keep_unread" not in rl.config()
    env.chmod(0o700)
    # a keep list that is not written is an empty one
    for keep in ({}, {"admissions": False}, {"domains": [], "addresses": []}, {"domains": ["", "  "]}):
        _config(env, keep_from_frontier=keep)
        assert "keep_unread" not in rl.config() and _level(PAT) == "full", keep


@pytest.mark.parametrize("raw", BAD_STORES)
def test_rules_that_cannot_be_read_keep_mail_to_its_facts(env, raw):
    _store(env, raw=raw)
    assert (_level(QUINN), _level(PAT)) == ("facts", "facts")
    # what can still be read keeps its own closer
    assert (_level(SAM), _level("a@unit.example.mil"), _applicant()) == ("local", "local", "local")
    _said("your privacy rules cannot be read")
    assert (env / pr.STORE_FILE).read_text() == raw, "the file is the owner's to repair"
    _store(env)
    _good(env)


@pytest.mark.parametrize("entry", BAD_ENTRIES)
def test_an_entry_that_cannot_be_read_counts_for_the_whole_file(env, entry):
    n = _store(env, entry)
    assert (_level(QUINN), _level(PAT), _level(SAM)) == ("local", "facts", "local")
    _said(f"entry {n} of your privacy rules cannot be read")
    # a change to the rules leaves the entry where it is
    assert pr.change(pr.seed) == []
    pr.change(lambda d: prefs.add_rule(d, kind="instruction", scopes=["privacy"], text="Another.", quote="x",
                                       source="chat", match="domain:third.example.com", level="facts"))
    _fresh()
    kept = json.loads((env / pr.STORE_FILE).read_text())["rules"]
    assert len(kept) == n + 1 and kept[n - 1] == entry and pr.unreadable() == [n]
    _store(env)
    _good(env)


# ── the rules move once out of the preferences ────────────────────────

def _old_rules(env, raw=None, rules=None):
    """The rules as they were before the owner store: in the preferences."""
    (env / pr.STORE_FILE).unlink(missing_ok=True)
    path = prefs.PREFS_FILE
    path.write_text(raw if raw is not None else json.dumps({"version": 1, "rules": rules}))
    _fresh()
    return path


@pytest.mark.parametrize("raw", BAD_STORES + ["a folder", "a link", "not text"])
def test_rules_wait_for_preferences_that_cannot_be_read(env, raw):
    path = _old_rules(env, raw=raw)
    if raw in ("a folder", "a link"):
        path.unlink()
        path.mkdir() if raw == "a folder" else path.symlink_to(env / "gone.json")
    elif raw == "not text":
        path.write_bytes(b"\xff\xfe{}")
    assert (_level(PAT), _level(SAM)) == ("facts", "local")
    assert not (env / pr.STORE_FILE).exists(), "nothing is made from a file nobody can read"
    with pytest.raises(pr.StoreError):
        pr.change(pr.seed)
    assert pr.ensure_seeded() is None and not (env / pr.STORE_FILE).exists()
    _said("your privacy rules cannot be read")
    assert str(path) in pr.doctor_row()[2] and pr.STORE_FILE not in pr.doctor_row()[2]
    # the next read after the repair takes the owner's rules over
    path.rmdir() if raw == "a folder" else path.unlink()
    _old_rules(env, rules=[ENTRY])
    assert (_level(PAT), _level(QUINN)) == ("local", "full")
    assert pr.repairs() == [] and _light() == [] and (env / pr.STORE_FILE).exists()


@pytest.mark.parametrize("raw", ["{}", '{"version": 1, "settings": {}}', '{"_doc": "x", "calibration": []}'])
def test_preferences_with_no_rules_are_a_new_install(env, raw):
    _old_rules(env, raw=raw)
    assert (_level(PAT), _level(SAM)) == ("full", "local")
    assert pr.repairs() == [] and _light() == [] and (env / pr.STORE_FILE).exists()


@pytest.mark.parametrize("owner", [True, False])
def test_a_refused_first_rule_leaves_preferences_that_can_be_read(env, monkeypatch, owner):
    path = _old_rules(env, raw="")
    path.unlink()

    def refuse(data):
        raise ValueError("no such kind")
    with monkeypatch.context() as m:
        m.setattr(prefs._resident_io, "is_owner", lambda: owner)
        m.setattr(prefs._resident_io, "update_text", lambda p, fn, mode: p.write_text(
            fn(p.read_text() if p.exists() else "")) > 0)      # the owner's write, with no other account
        for _ in range(2):      # the refusal reaches the caller, and changes nothing
            with pytest.raises(ValueError, match="no such kind"):
                prefs.update(refuse)
            assert prefs._parse(path.read_text()) == prefs._empty()
    _fresh()
    assert _level(PAT) == "full" and pr.repairs() == []


@pytest.mark.parametrize("entry", [None, "x", 7])
def test_an_old_entry_that_is_no_rule_at_all_stays_behind(env, entry):
    _old_rules(env, rules=[entry, {**ENTRY, "id": "p-2"}])
    assert _level(PAT) != "full" and pr.unreadable() == [] and pr.repairs() == []


@pytest.mark.parametrize("entry", [{**ENTRY, "scopes": "privacy"}, {**ENTRY, "scopes": ["mail"]},
                                   {**ENTRY, "privacy": "local"}])
def test_an_old_rule_that_cannot_be_read_moves_as_it_is(env, entry):
    _old_rules(env, rules=[{"id": "p-1", "scopes": ["mail"], "text": "Short notes."}, entry])
    assert (_level(PAT), _level(SAM)) == ("facts", "local")
    assert json.loads((env / pr.STORE_FILE).read_text())["rules"][0] == entry
    _said("entry 1 of your privacy rules cannot be read")


def test_a_retired_entry_and_a_built_in_one_need_no_matcher(env):
    _store(env, {**ENTRY, "status": "retired", "privacy": None})
    assert pr.unreadable() == [] and _level(PAT) == "full"
    data = {"rules": [{k: v for k, v in r.items() if k != "privacy"} for r in pr.effective({"rules": []})]}
    assert pr.unreadable(data) == []


def test_a_built_in_rule_holds_whatever_its_status_says(env):
    data = {"rules": []}
    pr.seed(data)
    for r in data["rules"]:
        r["status"] = "paused"
    assert {r["id"] for r in pr.effective(data)} == set(pr.DEFAULT_IDS)
    assert pr.unreadable(data) == [1, 2, 3, 4]


@pytest.mark.parametrize("match", ["domain:third.example.com, other.example.net", "domain:*.example.com",
                                   "domain:https://third.example.com", "name:Pat Doe; Sam Roe",
                                   "person:pat@other..example.net"])
def test_a_rule_that_can_match_nobody_is_refused_when_it_is_made(env, match):
    before = (env / pr.STORE_FILE).read_text()
    with pytest.raises(ValueError):
        pr.change(lambda d: prefs.add_rule(d, kind="instruction", scopes=["privacy"], text="Another.", quote="x",
                                           source="chat", match=match, level="local"))
    assert (env / pr.STORE_FILE).read_text() == before


@pytest.mark.parametrize("match", ["domain:@Third.Example.com.", "name:O'Brien, Pat", "name:Pat Doe (she/her)",
                                   "person:<Pat@Other.example.net>"])
def test_a_rule_written_another_way_is_still_a_rule(env, match):
    pr.change(lambda d: prefs.add_rule(d, kind="instruction", scopes=["privacy"], text="Another.", quote="x",
                                       source="chat", match=match, level="local"))
    assert pr.repairs() == []


def test_no_rule_opens_mail_above_its_facts_while_another_cannot_be_read(env):
    _store(env, _with(level="summary"))
    assert _level(PAT) == "summary"
    _store(env, _with(level="summary"), None)
    assert _level(PAT) == "facts"


@pytest.mark.parametrize("keep", BAD_KEEP)
@pytest.mark.parametrize("key", [rl.KEEP_KEY, rl.LEGACY_KEEP_KEY])
def test_a_keep_list_that_cannot_be_read_keeps_mail_to_its_facts(env, key, keep):
    _config(env, raw=json.dumps({"endpoint": "https://llm.example.edu/v1", "model": "m-1", "mail": "enforce",
                                 key: keep}))
    assert _level(PAT) == "facts" and _level(QUINN) == "local"
    assert pr.rank(_level(SAM)) <= pr.rank("facts") and pr.rank(_level("a@unit.example.mil")) <= pr.rank("facts")
    assert mr.keep_listed(rl.config()) and rl.mode("mail") == "enforce"
    _said("your keep list cannot be read")
    _config(env)
    _good(env)


def test_one_domain_written_as_text_is_a_list_of_one(env):
    _config(env, keep_from_frontier={"domains": "@Listed.Example.org", "addresses": PAT})
    assert rl.config()[rl.KEEP_KEY]["domains"] == ["listed.example.org"]
    assert (_level(SAM), _level(PAT), _level("kim@third.example.com")) == ("local", "local", "full")
    assert pr.repairs() == []


@pytest.mark.parametrize("raw", ["", "{", "[]", "null", "3"])
def test_private_settings_that_cannot_be_read_keep_the_mail_gate_on(env, raw, monkeypatch):
    _config(env, raw=raw)
    cfg = rl.config()
    assert rl.mode("mail") == "enforce" and cfg["endpoint"] == "" and rl.mode("scheduling") == "off"
    assert (_level(SAM), _level(PAT), _level(QUINN)) == ("facts", "facts", "local")
    assert mr.keeps_mail(cfg) and mr.keep_listed(cfg)
    for value in ("local", "hosted", "auto"):
        assert mr.mail_mode(cfg["mail"], cfg, {"tasks": {"mail": value}}) == "enforce", value
    _said("your keep list cannot be read (the file cannot be read)")
    # no pass over the mail runs with no model to read for it
    assert mr.choice("mail", cfg=cfg, routing={"tasks": {"mail": "local"}}) == "auto"
    want = {"skipped": "remote-llm.json cannot be read"}
    assert mp.tick() == want and mp.backfill(3) == want
    _config(env)
    _good(env)


@pytest.mark.parametrize("bad", BAD_GATE)
def test_mail_gate_settings_that_cannot_be_read_keep_the_gate_on(env, bad):
    _gate(env, bad)
    cfg = rl.config()
    assert rl.mode("mail") == "enforce" and mr.keeps_mail(cfg)
    # the rest of the file is read, so the people it names stay closer
    assert (_level(SAM), _level(QUINN), _level(PAT), _applicant()) == ("local", "local", "facts", "local")
    _said("the settings of your mail gate cannot be read")
    fix = pr.doctor_row()[2]
    assert "your keep list" not in fix and "llm.example" not in fix and "m-1" not in fix
    _gate(env, {})
    _good(env)


@pytest.mark.parametrize("off", ["false", '"off"', None])
def test_a_mail_gate_that_is_off_stays_off(env, off):
    # as it is with no model at all, or with one housekeeping line
    for bad in ({}, {"endpoint": None, "model": None}, {"endpoint": '""', "model": '""'}, {"endpoint": "null"}):
        _gate(env, {"mail": off, **bad})
        assert rl.mode("mail") == "off" and "keep_unread" not in rl.config(), bad
    # an endpoint or a model that cannot be used changes nothing either
    for bad in ({"endpoint": '"http://llm.example.edu/v1"'}, {"model": "null"}):
        _gate(env, {"mail": off, **bad})
        assert rl.mode("mail") == "off" and "keep_unread" not in rl.config(), bad
        assert (_level(PAT), _level(SAM)) == ("full", "local"), "the keep list holds"
        _gate(env, {"mail": off, **bad, rl.KEEP_KEY: '{"domains": [], "addresses": []}'})
        assert rl.config()["endpoint_unused"] and _light() == [] and pr.repairs() == [], bad
        assert not mr.keeps_mail(rl.config())


@pytest.mark.parametrize("word", [" off", "Off", "OFF ", "Shadow"])
def test_a_mail_switch_that_is_off_in_another_writing_is_off(env, word):
    _gate(env, {"mail": json.dumps(word)})
    assert rl.config()["mail"] == word.strip().lower() and not rl.enforcing("mail")
    assert "keep_unread" not in rl.config() and _light() == []
    _gate(env, {"mail": json.dumps(word), "endpoint": None, "model": None})
    assert rl.config()["mail"] == "off" and "keep_unread" not in rl.config()


@pytest.mark.parametrize("word", ["ENFORCE", " enforce ", "Sealed"])
def test_a_mail_switch_that_is_on_in_another_writing_is_on(env, word):
    _gate(env, {"mail": json.dumps(word)})
    assert rl.mode("mail") == word.strip().lower() and rl.enforcing("mail")
    _good(env)
    _gate(env, {"mail": json.dumps(word), "endpoint": None})
    _said("the settings of your mail gate cannot be read")


@pytest.mark.parametrize("bad", [{"endpoint": '"http://llm.example.edu/v1"'}, {"model": '""'}, {"endpoint": None}])
def test_the_doctors_step_for_no_model_ends_the_fault(env, monkeypatch, bad):
    _gate(env, bad)
    assert (_tagger(), _plugin(), _digest(), _row()) == ({"m1"}, pr.UNREAD, "", "facts")
    named = bad != {"endpoint": None}
    assert "or set mail to off there" + (" and take the endpoint out" if named else "") + \
        " if you have no model of your own" in _doctor(monkeypatch)[3]
    rl.set_switch("mail", "off")
    if named:
        # one step alone leaves the keep list in force
        _fresh()
        assert _held(SAM) and not _held(PAT) and "take the endpoint out" in _doctor(monkeypatch)[3]
        _gate(env, {**bad, "mail": '"off"', "endpoint": None})
    _fresh()
    assert (_tagger(), _plugin(), _digest(), _row()) == (set(), "", "Lunch tomorrow?", "full")
    assert pr.repairs() == [] and _light() == []
    # the doctor alone still names the model that cannot be used
    row = _doctor(monkeypatch)
    assert row[0] == "warn" and "your keep list keeps nothing back" in row[3]
    assert "cannot be read" not in row[3] and "set mail to off" not in row[3]


def test_mail_the_owners_table_puts_on_his_own_model_stays_kept(env, monkeypatch):
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)
    bad = {"endpoint": '"http://llm.example.edu/v1"'}
    _gate(env, {**bad, "mail": '"off"'})
    assert mr.main(["set", "mail", "local"]) == 0
    _fresh()
    assert rl.mode("mail") == "enforce" and _level(PAT) == "facts"
    _said("the settings of your mail gate cannot be read")
    fix = pr.doctor_row()[2]
    assert "set mail to off" not in fix
    assert "model_routing.py set mail auto` and take the endpoint out if you have no model" in fix
    # with the switch on, both steps are named, and both together end it
    _gate(env, bad)
    assert "set mail to off there, run `python3 preprocessor/model_routing.py set mail auto` and take the endpoint " \
        "out" in pr.doctor_row()[2]
    _gate(env, {"mail": '"off"', "endpoint": None})
    assert mr.main(["set", "mail", "auto"]) == 0
    _fresh()
    assert rl.mode("mail") == "off" and pr.repairs() == [] and _light() == [] and _tagger() == set()


def test_a_setting_that_no_code_reads_is_named(env):
    _config(env, keep_from_fronteir=KEEP)
    status, _detail, fix = pr.doctor_row()
    assert status == "WARN" and "starts with keep_" in fix and "fronteir" not in fix
    assert "keep_unread" not in rl.config() and _light() == []
    # a note of the owner's in the list is no part of it
    _config(env, keep_from_frontier={**KEEP, "_doc": "why"})
    _good(env)


def test_with_the_mail_gate_off_the_light_says_what_is_still_held(env):
    _config(env, mail="off")
    _store(env, raw="{")
    assert (_tagger(), _plugin(), _digest(), _row()) == ({"m1"}, pr.UNREAD, "", "facts")
    # nobody can tell whom a rule of his names, so every read is held
    _said("your privacy rules cannot be read", GATE_HOLDS)
    _store(env)
    _config(env, mail="off", keep_from_frontier=None)
    _said("your keep list cannot be read", LANES_HOLD)
    # with no model of the owner's own the keep list holds nothing back, and
    # rules that can be read hold back the people they name alone
    _config(env, raw='{"mail": "off"}')
    assert (_tagger(), _plugin(), _digest(), _row()) == (set(), "", "Lunch tomorrow?", "full")
    assert _light() == [] and pr.repairs() == []
    # rules that cannot be read hold everything there too, and it is said
    _store(env, raw="{")
    assert (_tagger(), _plugin(), _digest(), _row()) == ({"m1"}, pr.UNREAD, "", "facts")
    _said("your privacy rules cannot be read", GATE_HOLDS)


def test_the_sentinel_says_it_where_there_is_no_light(env, monkeypatch, tmp_path):
    """On Slack the sentinel's alert is the only word of it."""
    posts = []
    monkeypatch.setattr(sentinel, "STATE_FILE", tmp_path / "sentinel" / "sentinel-state.json")
    monkeypatch.setattr(sentinel, "SENTINEL_LOG", tmp_path / "sentinel.log")
    monkeypatch.setattr(sentinel, "_ea_enabled", lambda: True)
    monkeypatch.setattr(sentinel, "_post_alert", lambda text: posts.append(text) or True)
    monkeypatch.setattr(sentinel, "CHECKS", [c for c in sentinel.CHECKS if c[0] == "privacy_readable"])
    sentinel.cmd_check(False, False)
    assert posts == []
    _store(env, _with(value=[PAT]))
    sentinel.cmd_check(False, False)
    sentinel.cmd_check(False, False)
    [post] = posts
    assert "cannot tell whose mail you want kept private" in post and PAT not in post and "Pat " not in post
    _store(env)
    sentinel.cmd_check(False, False)
    assert len(posts) == 1                              # it could come back in a moment
    monkeypatch.setattr(sentinel, "KNOWN_S", 0)         # and that time is over
    sentinel.cmd_check(False, False)
    assert len(posts) == 2 and "is well again" in posts[1] and "cannot tell" not in posts[1]
    assert "Your privacy settings need a repair" in posts[1]


# ── the other places that hold mail back ──────────────────────────────

def test_an_item_from_mail_with_no_record_is_kept_too(env):
    item = {"conversation_id": "c-none", "message_id": "m-none", "from": PAT}
    index = {"by_conv": {}, "by_id": {}}
    assert keep_gate._record_level(item, rl.config(), index, pr.context()) == "full"
    _store(env, raw="{")
    ctx = mp.keep_context(rl.config())
    assert keep_gate._record_level(item, rl.config(), index, ctx) == "facts"
    assert keep_gate._record_level({"title": "Water the plants"}, rl.config(), index, ctx) == "full"


def test_the_people_store_and_the_scheduler_stop_on_a_keep_list_that_cannot_be_read(env):
    import people
    import sched_agent
    assert sched_agent._kept_in("Lunch tomorrow?") == ""
    _config(env, keep_from_frontier=None)
    assert sched_agent._kept_in("Lunch tomorrow?") == "the keep list cannot be read"
    assert "keep list" in people._policy_holds([])["unread"]
    _config(env)
    _store(env, None)
    assert people._policy_holds([])["unread"] == ["privacy rules"]


# Both ways the lanes meet settings that cannot be read: no endpoint in them,
# and a file that holds everything but the keep list.
DAMAGED = [dict(raw="{"), dict(raw=json.dumps({"mail": "enforce", "endpoint": None, rl.KEEP_KEY: None}))]


def _mail(frm=PAT):
    return {"id": "m1", "conversationId": "c1", "subject": "Lunch", "bodyPreview": "Lunch tomorrow?",
            "from": {"emailAddress": {"address": frm, "name": "Pat"}},
            "toRecipients": [{"emailAddress": {"address": ME}}], "ccRecipients": []}


def _digest():
    import preprocess
    data = {"digests": [{"from": PAT, "name": "Pat", "messages": [
        {"subject": "Lunch", "text": "Lunch tomorrow?", "message_id": "m1", "conversation_id": "c1"}]}]}
    return preprocess.keep_admissions_digest(data)["digests"][0]["messages"][0]["text"]


def _tagger():
    import mail_tagger
    return mail_tagger.kept_ids([_mail()])


def _plugin():
    import plugin_mail
    return plugin_mail._kept(_mail(), None)


def _row(**item):
    cfg = rl.config()
    return keep_gate._record_level({"conversation_id": "c-none", "message_id": "m-none", **item}, cfg,
                                   {"by_conv": {}, "by_id": {}}, mp.keep_context(cfg))


def _held(frm):
    """Every lane that sorts mail on its own holds a message from `frm`, or
    none does."""
    import mail_tagger
    import plugin_mail
    got = {bool(mail_tagger.kept_ids([_mail(frm)])), bool(plugin_mail._kept(_mail(frm), None)),
           _level(frm) != "full", _row(**{"from": frm}) != "full"}
    assert len(got) == 1, got
    return got.pop()


BAD_MODEL = [{"endpoint": '"http://llm.example.edu/v1"'}, {"endpoint": '"http://127.0.0.1:8080/v1"'},
             {"endpoint": '"llm.example.edu/v1"'}, {"endpoint": '["https://llm.example.edu/v1"]'},
             {"model": "null"}, {"model": '""'}, {"model": None}]


@pytest.mark.parametrize("off", ['"off"', '"shadow"', "false", None])
@pytest.mark.parametrize("bad", BAD_MODEL)
def test_the_keep_list_holds_while_the_model_cannot_be_used(env, bad, off, monkeypatch):
    _gate(env, {**bad, "mail": off})
    assert rl.mode("mail") == "off" and not mr.local_ready(rl.config())
    assert _held(SAM) and _held("a@unit.example.mil") and not _held(PAT)
    assert _level(QUINN) == "local"
    [c] = _light()
    assert "cannot use your own AI model" in c.line and "keep list" in c.line and c.level == "problem"
    assert not any(JARGON.search(words) or "\u2014" in words for words in (c.title, c.line, c.todo))
    row = _doctor(monkeypatch)
    assert row[0] == "warn" and "correct its endpoint (https) and model" in row[3]
    for text in (row[3], c.line, c.detail):
        assert not any(word in text for word in (SAM, QUINN, "llm.example", "m-1", "127.0.0.1"))
    # a list that cannot be read counts as one that names someone
    _gate(env, {**bad, "mail": off, rl.KEEP_KEY: "[]" if off is None else '["mil"]'})
    assert _held(PAT) == (off is not None)
    # and so does one with a part that is written under another name
    _gate(env, {**bad, "mail": off, rl.KEEP_KEY: '{"domain": ["mil"]}'})
    assert _held(PAT)
    [c] = _light()
    assert c.level == "problem"
    # with the model corrected, the list holds as it did and nothing is said
    _gate(env, {"mail": '"off"'})
    assert _held(SAM) and not _held(PAT) and _light() == [] and pr.repairs() == []


@pytest.mark.parametrize("model", [{"endpoint": None, "model": None}, {"endpoint": '""'}, {"endpoint": "null"},
                                   {"endpoint": '"  "', "model": '""'}])
def test_an_install_that_names_no_model_of_its_own_keeps_nothing_back(env, model):
    _gate(env, {**model, "mail": '"off"'})
    cfg = rl.config()
    assert cfg == {**rl._off(), **{k: cfg[k] for k in ("housekeeping", "project_link", "merge_offer")},
                   "keep_unused": True}
    assert not any(_held(a) for a in (SAM, PAT)) and not mr.keeps_mail(cfg)
    assert _light() == [] and pr.repairs() == []


@pytest.mark.parametrize("lane, read, kept", [(_tagger, set(), {"m1"}), (_plugin, "", pr.UNREAD),
                                              (_digest, "Lunch tomorrow?", ""), (_row, "full", "facts")])
@pytest.mark.parametrize("damage", DAMAGED)
def test_every_lane_keeps_mail_while_the_settings_cannot_be_read(env, damage, lane, read, kept):
    assert lane() == read
    _config(env, **damage)
    assert lane() == kept
    # with no settings file at all, every lane reads mail as it is
    (env / rl.CONFIG_FILE).unlink()
    _fresh()
    assert lane() == read


def test_a_context_says_so_for_the_settings_it_is_given(env):
    good, bad = pr.context(), {**rl.config(), "keep_unread": ["x"]}
    assert good["unread"] is False and mr.keep_listed({**bad, rl.KEEP_KEY: {}})
    assert mp.keep_context(bad)["unread"] is True and pr.build_context(bad)["unread"] is True


@pytest.mark.parametrize("damage", DAMAGED)
def test_a_conversation_that_names_no_item_stays_off_a_hosted_model(env, damage, tmp_path):
    import context_world
    import web_thread_state as wts
    db = context_world.build(tmp_path / "ledger.db")
    ctx = {"channel": "main", "key": "t1", "ledger": [], "convs": [], "linked": [],
           "messages": [{"seq": 1, "id": "w1", "author": "owner", "posted_at": 1.0, "kind": "message", "text": "Hi"}]}

    def hosted():
        return wts.about([ctx], "hosted", db_path=db, records=False)[0]["hosted"]
    assert hosted() is False
    _config(env, **damage)
    assert hosted() is False
    (env / rl.CONFIG_FILE).unlink()
    _fresh()
    assert hosted() is True


def _doctor(monkeypatch):
    import importlib.util
    path = Path(__file__).resolve().parents[1] / "scripts" / "ea-doctor.py"
    spec = importlib.util.spec_from_file_location("ea_doctor_rules", path)
    doc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(doc)
    said = []
    for name in ("ok", "warn"):
        monkeypatch.setattr(doc, name, lambda *a, _n=name: said.append((_n, *a)))
    doc.check_privacy_rules()
    [row] = said
    return row


def test_the_doctors_row(env, monkeypatch):
    assert _doctor(monkeypatch)[0] == "ok"
    for damage in DAMAGED:
        _config(env, **damage)
        row = _doctor(monkeypatch)
        assert row[0] == "warn" and "cannot be read" in row[3]
    # no model of the owner's own: a list of people that nothing reads is
    # said, an empty one is not
    for keep, want in ((KEEP, "warn"), ({"domains": [], "addresses": [], "admissions": True}, "ok")):
        _config(env, endpoint="", model="", mail="off", keep_from_frontier=keep)
        row = _doctor(monkeypatch)
        assert row[0] == want and "no local model set up" in row[2]


def test_no_older_writing_sample_moves_while_the_rules_cannot_be_read(env, monkeypatch, tmp_path):
    import ea_written
    import style_profiles as sp
    monkeypatch.setattr(sp, "DB_PATH", tmp_path / "style.db")
    text = "Hi Pat,\n\nThe tunnel survey moves to Friday.\n\nBest, Kit"
    sent = {"id": "s1", "conversationId": "c1", "sentDateTime": "2026-11-02T10:00:00Z",
            "from": {"emailAddress": {"address": ME}}, "ccRecipients": [],
            "toRecipients": [{"emailAddress": {"address": PAT, "name": "Pat"}}],
            "body": {"contentType": "text", "content": text}}

    def samples():
        return [e["snippet"] for e in sp.get_profile(PAT)["recent_examples"]]
    sp.update_from_messages([sent], matcher=ea_written.Matcher([]))
    assert "tunnel survey" in samples()[0]
    _store(env, raw="{")
    sp.update_from_messages([], matcher=ea_written.Matcher([]))
    assert "tunnel survey" in samples()[0]
    # with a rule that names the person, the pass moves it
    _store(env, ENTRY)
    sp.update_from_messages([], matcher=ea_written.Matcher([]))
    assert samples() == []


def test_no_writing_sample_moves_while_the_rules_cannot_be_read(env):
    import style_profiles
    assert style_profiles._Keep().unread is False
    _store(env, raw="{")
    keep = style_profiles._Keep()
    assert keep.unread is True and keep.ok is True


# ── a gate that fails refuses a scheduled read of Teams chats ─────────

@pytest.mark.parametrize("tool, verb", [("graph_actions", "get-teams-chats"), ("graph_actions", "get-teams-dms"),
                                        ("plugin:teams-dms", "get-teams-dms"), ("plugin:chat-reader", "recent")])
def test_a_scheduled_teams_read_is_refused_when_its_check_fails(env, monkeypatch, tool, verb):
    import plugin_registry
    monkeypatch.setattr(plugin_registry, "verb_aliases", lambda t: {"get-teams-dms": ("chat-reader", "recent")})
    boom = RuntimeError("no answer")
    assert mp.teams_read(tool, verb)
    got = mail_mediator._gate_error(tool, verb, "cron-morning-1", boom, [verb])
    assert got.endswith("refused for a cron lane.")
    # another verb of a plugin is no Teams read
    assert mail_mediator._gate_error("plugin:chat-reader", "status", "cron-morning-1", boom, ["status"]) == ""
    # with the gate off a rule the owner stated is still in force, and with none nothing is
    _config(env, mail="off")
    assert mail_mediator._gate_error(tool, verb, "cron-morning-1", boom, [verb]).endswith("for a cron lane.")
    owner_trust.write_owner_file(env / pr.STORE_FILE, b'{"version": 1, "rules": []}', mode=0o600)
    _fresh()
    assert mail_mediator._gate_error(tool, verb, "cron-morning-1", boom, [verb]) == ""


def test_a_teams_read_is_refused_when_nothing_can_say_what_it_reads(env, monkeypatch):
    def fail(*a):
        raise RuntimeError("no answer")
    monkeypatch.setattr(mp, "teams_read", fail)
    got = mail_mediator._gate_error("plugin:teams-dms", "get-teams-dms", "cron-morning-1", RuntimeError("x"), [])
    assert got.endswith("refused for a cron lane.")
