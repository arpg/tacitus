"""When Tacitus cannot read the owner's privacy rules or keep list, it keeps
mail private and says so: every reader of a level, every lane that holds
mail back, the doctor's line and the status light, and each of them as
before once the file is repaired. Made-up people and domains only; nothing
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
import status_light as L  # noqa: E402
from plain_words import JARGON  # noqa: E402

ME = "owner@example.edu"
QUINN, SAM, PAT = "quinn@partner.example.org", "sam@listed.example.org", "pat@other.example.net"
KEEP = {"domains": ["mil"], "addresses": [SAM], "admissions": True}
ENTRY = {"id": "p-9", "kind": "instruction", "scopes": ["privacy"], "text": "Keep Pat close.",
         "date": "2026-11-02", "status": "active",
         "privacy": {"match": "person", "value": PAT, "level": "local"}}

BAD_STORES = ["", "{", "[]", "null", '"rules"', "{}", '{"rules": null}', '{"rules": {}}', '{"rules": "none"}']
BAD_ENTRIES = [None, 7, "keep Pat close", [ENTRY], {}, {**ENTRY, "privacy": None}, {**ENTRY, "privacy": "local"},
               {**ENTRY, "privacy": {**ENTRY["privacy"], "level": "closed"}},
               {**ENTRY, "privacy": {**ENTRY["privacy"], "match": "team"}},
               {**ENTRY, "privacy": {**ENTRY["privacy"], "value": ""}},
               {**ENTRY, "status": "on"}, {**ENTRY, "status": None},
               {**ENTRY, "scopes": None}, {**ENTRY, "scopes": "privacy"}, {**ENTRY, "scopes": ["mail"]}]
BAD_KEEP = [None, 3, True, "mil", ["mil"], {**KEEP, "domains": None}, {**KEEP, "domains": 3},
            {**KEEP, "domains": {"mil": True}}, {**KEEP, "domains": [["mil"]]}, {**KEEP, "domains": ["mil", 3]},
            {**KEEP, "domains": "mil, example.org"}, {**KEEP, "domains": ["mil example.org"]},
            {**KEEP, "addresses": None}, {**KEEP, "addresses": {"a": SAM}},
            {**KEEP, "addresses": [None]}, {**KEEP, "addresses": ["Sam Example"]}]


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
    ctx = L.Ctx.__new__(L.Ctx)
    return L.src_privacy(ctx)


def _said(where):
    """The doctor's line and the status light name it, in one place each,
    with the step, and quote nothing of the rules."""
    status, _detail, fix = pr.doctor_row()
    assert status == "WARN" and where in fix, fix
    assert "mail is held to its facts and every Teams chat is kept" in fix
    [c] = _light()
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
    pr.change(lambda d: prefs.add_rule(d, kind="instruction", scopes=["privacy"], text="Another.", quote="x",
                                       source="chat", match="domain:third.example.com", level="facts"))
    _fresh()
    kept = json.loads((env / pr.STORE_FILE).read_text())["rules"]
    assert len(kept) == n + 1 and kept[n - 1] == entry and pr.unreadable() == [n]
    _store(env)
    _good(env)


def test_a_retired_entry_and_a_built_in_one_need_no_matcher(env):
    _store(env, {**ENTRY, "status": "retired", "privacy": None})
    assert pr.unreadable() == [] and _level(PAT) == "full"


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
        assert mr.mail_mode(cfg["mail"], cfg, {"routes": {"mail": value}}) == "enforce", value
    _said("your keep list cannot be read (the file cannot be read)")
    # no pass over the mail runs with no model to read for it
    want = {"skipped": "remote-llm.json cannot be read"}
    assert mp.tick() == want and mp.backfill(3) == want
    _config(env)
    _good(env)


def test_with_the_mail_gate_off_the_doctor_alone_says_it(env):
    _config(env, mail="off")
    _store(env, raw="{")
    assert _light() == []
    status, _detail, fix = pr.doctor_row()
    assert status == "WARN" and "nothing says whose mail to keep" in fix and "Teams" not in fix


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
    _config(env, mail="off")
    assert mail_mediator._gate_error(tool, verb, "cron-morning-1", boom, [verb]) == ""
