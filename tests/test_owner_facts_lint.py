"""Each owner-held fact has one reader (scripts/owner_facts_lint.py).

A fact that decides a security question (whose addresses are the owner's,
which domains are internal, the pause, the gates, the tiers, the closure
policy, the routing, the chat owner, the plugin lock) has an owner-private
source and a copy the assistant account can write. An owner process takes
it through one function. Pinned here:

  1. The repository holds no read of a copy outside the fact's reader and
     the listed exceptions, and every listed exception still matches.
  2. The table is well formed: every reader exists, every exception has a
     reason and names a fact.
  3. What the check sees and what it leaves alone, on small sources
     written here, so a change that blinds it fails too.
  4. The readers the fixes use apply the owner's copy.

Made-up addresses and domains, scratch trees.
"""
from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(1, str(REPO / "preprocessor"))

import owner_facts_lint as ofl  # noqa: E402

ME = "owner@example.edu"
PLANTED = "someone.else@elsewhere.example.org"


# ── the repository ────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def repo_reads():
    return ofl.lint()


def test_no_second_reader_outside_the_table(repo_reads):
    reads, errors = repo_reads
    assert not errors, errors
    new, _ = ofl.compare(reads)
    assert not new, ("an owner-held fact is read from the assistant-writable copy outside its "
                     "one reader (call the reader, or add an exception with its reason to "
                     "EXCEPTIONS in scripts/owner_facts_lint.py):\n"
                     + "\n".join(r.render() + "\n    " + r.code for r in new))


def test_every_exception_still_matches_a_read(repo_reads):
    reads, _ = repo_reads
    _, stale = ofl.compare(reads)
    assert not stale, ("exceptions no read matches any more; remove them from EXCEPTIONS:\n"
                       + "\n".join(f"{f} {fact}: {line}" for f, fact, line in stale))


def test_the_table_is_well_formed():
    names = [f.name for f in ofl.FACTS]
    assert len(names) == len(set(names))
    for f in ofl.FACTS:
        assert f.says and f.copy and f.owner_source, f.name
        path, _, func = f.reader.partition(":")
        assert path in f.reader_files, f.name
        tree = ast.parse((REPO / path).read_text())
        defined = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
        assert func in defined, f"{f.name}: {f.reader} is not a function"
        for rel in f.reader_files:
            assert (REPO / rel).is_file(), rel
    seen = set()
    for e in ofl.EXCEPTIONS:
        assert set(e) == {"file", "fact", "reason", "lines"}, e
        assert (REPO / e["file"]).is_file(), e["file"]
        assert e["fact"] in ofl.BY_NAME, e["fact"]
        assert (e["file"], e["fact"]) not in seen, f"one entry per file and fact: {e['file']}"
        seen.add((e["file"], e["fact"]))
        reason = e["reason"]
        assert reason.strip() and "\n" not in reason and len(reason) <= 220, reason
        assert "—" not in reason, reason
        if e["lines"] is None:
            # every read in the file: only a step the owner runs by hand
            assert e["file"].startswith("scripts/"), e["file"]
        else:
            assert e["lines"] and all(line == " ".join(line.split()) for line in e["lines"]), e


def test_the_table_names_the_facts_the_gates_rest_on():
    assert {"owner.addresses", "institution.domains", "switch.paused", "switch.gates", "routing",
            "chat.owner", "autonomy.tiers", "closure.policy", "plugins.lock", "plugins.policy",
            "calendar.ea_managed", "privacy.rules", "owner.rules"} <= set(ofl.BY_NAME)
    # the two with no copy in the assistant's tree, or no owner's source, are named with the reason
    scope = ofl.__doc__[ofl.__doc__.index("Not in the table"):ofl.__doc__.index("FACTS is the table")]
    assert "the install mode" in scope and "has no owner-private" in scope
    assert "remote-llm.json" in scope and "no copy in the" in scope
    assert "#1008" not in ofl.__doc__


def test_a_second_read_of_the_plugin_policy_is_a_hit():
    """An old ea-config.json can still hold `plugins.trusted_sources`; the
    owner's plugins-policy.json is the one source."""
    src = ("import ea_config\n"
           "def trusted(url):\n"
           "    pol = ea_config.load().get('plugins') or {}\n"
           "    return url in (pol.get('trusted_sources') or [])\n")
    assert _facts(src) == ["plugins.policy"]
    assert _facts(src.replace("trusted_sources", "enabled")) == []
    assert _facts(src, "preprocessor/plugin_registry.py") == []


def test_a_second_read_of_the_ea_managed_calendar_is_a_hit():
    src = ("def target():\n"
           "    cfg = json.loads((EA_DIR / 'config' / 'scheduling-preferences.json').read_text())\n"
           "    ea = cfg.get('ea_managed_calendar') or {}\n"
           "    return ea.get('calendar_id'), ea['email']\n")
    assert _facts(src) == ["calendar.ea_managed"]
    assert len(_reads(src)) == 1                     # one line, reported once
    assert _facts(src.replace("ea_managed_calendar", "working_hours")) == []
    assert _facts(src, "preprocessor/mail_mediation.py") == []


def test_a_second_read_of_the_privacy_rules_view_is_a_hit():
    """The view in the assistant's tree is for display; the rules in force
    are the owner-private file's."""
    src = ("def kept():\n"
           "    return json.loads((EA_DIR / 'state' / 'privacy-rules-view.json').read_text())\n")
    assert _facts(src) == ["privacy.rules"]
    private = ("import owner_trust\n"
               "def kept():\n"
               "    return json.loads((owner_trust.private_dir() / 'privacy-rules.json').read_text())\n")
    assert _facts(private) == []
    assert _facts(src, "preprocessor/privacy_rules.py") == []


def test_a_second_read_of_the_owner_stamp_is_a_hit_in_a_loop_and_under_any_key():
    """The stamp sits on each rule of a list and on each setting under its
    key, so the value is followed into a loop, a comprehension, `.values()`,
    `.items()` and a subscript whose key is no constant."""
    loop = ("import preferences\n"
            "def owners():\n"
            "    out = []\n"
            "    for rule in preferences.load()['rules']:\n"
            "        if rule.get('provenance') == 'owner':\n"
            "            out.append(rule['id'])\n"
            "    return out\n")
    assert _reads(loop) == [("owner.rules", "if rule.get('provenance') == 'owner':")]
    comp = ("import preferences\n"
            "def owners():\n"
            "    data = preferences.load()\n"
            "    return [r['id'] for r in data.get('rules') or [] if r['provenance'] == 'owner']\n")
    assert _facts(comp) == ["owner.rules"]
    keyed = ("import preferences\n"
             "def who(key):\n"
             "    return preferences.load()['settings'][key].get('provenance')\n")
    assert _facts(keyed) == ["owner.rules"]
    values = ("import preferences\n"
              "def any_owner():\n"
              "    s = preferences.load().get('settings') or {}\n"
              "    a = any(rec['provenance'] == 'owner' for rec in s.values())\n"
              "    b = [k for k, rec in s.items() if rec.get('provenance') == 'owner']\n"
              "    c = [r for i, r in enumerate(preferences.load()['rules']) if r.get('provenance')]\n"
              "    return a, b, c\n")
    assert len(_reads(values)) == 3
    by_path = ("def owners():\n"
               "    data = json.loads((EA_DIR / 'config' / 'preferences.json').read_text())\n"
               "    return [r for r in data['rules'] if r.get('provenance') == 'owner']\n")
    assert _facts(by_path) == ["owner.rules"]
    # another key of a rule, the stamp of another record, and the readers themselves
    assert _facts(loop.replace("'provenance'", "'kind'")) == []
    other = ("def said(decisions):\n"
             "    return [d for d in decisions if d.get('provenance') == 'owner']\n")
    assert _facts(other) == []
    assert _facts(loop, "preprocessor/owner_rules.py") == []


def test_the_owner_stamp_is_followed_through_the_stores_other_functions_and_a_lambda():
    """The natural way to add a second reader is not `load()` and a loop:
    it is another function of the store that hands back rules, or a filter
    with a lambda. Each is a read of the stamp."""
    select = ("import preferences\n"
              "def owners():\n"
              "    sel = preferences.select(['briefing'])\n"
              "    return [r for r in sel['avoid'] if r.get('provenance') == 'owner']\n")
    assert _reads(select) == [("owner.rules", "return [r for r in sel['avoid'] if r.get('provenance') == 'owner']")]
    looped = ("import preferences\n"
              "def owners():\n"
              "    for kind, rows in preferences.select(['briefing']).items():\n"
              "        for row in rows:\n"
              "            if row['provenance'] == 'owner':\n"
              "                return kind\n")
    assert _facts(looped) == ["owner.rules"]
    assert _facts(select.replace("'provenance'", "'text'")) == []
    merged = ("import preferences\n"
              "def owners(data):\n"
              "    return [r for r in preferences.with_privacy(data)['rules'] if r.get('provenance') == 'owner']\n")
    assert _facts(merged) == ["owner.rules"]
    written = ("import preferences\n"
               "def who(data, key, value):\n"
               "    a = preferences.set_setting(data, key, value, provenance='assistant')['provenance']\n"
               "    b = preferences.add_rule(data, kind='avoid', scopes=['*'], text='x').get('provenance')\n"
               "    return a, b\n")
    assert len(_reads(written)) == 2
    filtered = ("import preferences\n"
                "def owners():\n"
                "    return list(filter(lambda r: r.get('provenance') == 'owner', preferences.load()['rules']))\n")
    assert _facts(filtered) == ["owner.rules"]
    keyed = ("import preferences\n"
             "def owners():\n"
             "    data = preferences.load()\n"
             "    first = sorted(data['rules'], key=lambda rule: rule['provenance'])\n"
             "    return first, max(data['settings'].values(), key=lambda rec: rec.get('provenance'))\n")
    assert len(_reads(keyed)) == 2
    # a lambda over a list that is not from the store, and another key
    other = ("def said(decisions):\n"
             "    return list(filter(lambda d: d.get('provenance') == 'owner', decisions))\n")
    assert _facts(other) == []
    assert _facts(filtered.replace("'provenance'", "'kind'")) == []
    assert _facts(filtered, "preprocessor/preferences.py") == []


def test_another_modules_name_for_the_view_is_a_read_of_the_view():
    """The view's path has a function and a constant in privacy_rules.py.
    A read of the view through either is a second read, as one that spells
    the file's name is."""
    called = ("import privacy_rules\n"
              "def kept():\n"
              "    return json.loads(privacy_rules.view_path().read_text())\n")
    assert _reads(called) == [("privacy.rules", "return json.loads(privacy_rules.view_path().read_text())")]
    const = ("import privacy_rules as pr\n"
             "def kept():\n"
             "    return json.loads((EA_DIR / 'state' / pr.VIEW_FILE).read_text())\n")
    assert _facts(const) == ["privacy.rules"]
    lazy = ("def kept():\n"
            "    return json.loads(_privacy_rules().view_path().read_text())\n")
    assert _facts(lazy) == ["privacy.rules"]
    imported = ("from privacy_rules import view_path, VIEW_FILE\n"
                "def kept():\n"
                "    return json.loads(view_path().read_text())\n"
                "def named():\n"
                "    return EA_DIR / 'state' / VIEW_FILE\n")
    assert len(_reads(imported)) == 2
    # the same words of another module, a function of this module, the
    # owner-private join, and the reader itself
    elsewhere = ("import transcript_watch\n"
                 "def view_path():\n"
                 "    return EA_DIR / 'state' / 'made-up-view.json'\n"
                 "def kept():\n"
                 "    return transcript_watch.view_path().read_text() + view_path().read_text()\n")
    assert _facts(elsewhere) == []
    private = ("import owner_trust, privacy_rules\n"
               "def kept():\n"
               "    return owner_trust.private_dir() / privacy_rules.VIEW_FILE\n")
    assert _facts(private) == []
    assert _facts(called, "preprocessor/privacy_rules.py") == []
    # the names the table gives are names of that module
    import privacy_rules
    for mod, attr in ofl.BY_NAME["privacy.rules"].names:
        assert mod == "privacy_rules" and hasattr(privacy_rules, attr), attr
    assert privacy_rules.view_path().name == privacy_rules.VIEW_FILE == ofl.BY_NAME["privacy.rules"].copy
    import preferences
    for mod, fn, _ in ofl.BY_NAME["owner.rules"].loaders:
        assert mod == "preferences" and callable(getattr(preferences, fn)), fn


def test_a_fact_with_plain_keys_is_not_followed_into_a_loop():
    """Following into loops is for a fact whose keys sit in list items; the
    other facts read as before."""
    src = ("def addresses():\n"
           "    docs = json.loads((EA_DIR / 'config' / 'user-profile.json').read_text())\n"
           "    return [d.get('email') for d in docs.get('people') or []]\n")
    assert _facts(src) == []


# ── what the check sees ───────────────────────────────────────────────

HEAD = ("import json, os\nfrom pathlib import Path\n"
        "EA_DIR = Path(os.environ.get('EA_DIR', str(Path.home() / '.ea')))\n")


def _reads(source: str, rel: str = "preprocessor/some_lane.py") -> list:
    reads, errors = ofl.lint_sources({rel: HEAD + source})
    assert not errors, errors
    return [(r.fact, r.code) for r in reads]


def _facts(source: str, rel: str = "preprocessor/some_lane.py") -> list:
    return sorted({fact for fact, _ in _reads(source, rel)})


def test_a_key_read_from_the_parsed_copy_is_a_hit():
    src = ("def mine():\n"
           "    prof = json.loads((EA_DIR / 'config' / 'user-profile.json').read_text())\n"
           "    return prof.get('email')\n")
    assert _facts(src) == ["owner.addresses"]


def test_the_path_and_the_text_are_followed_to_the_parse():
    src = ("def mine(reader):\n"
           "    path = EA_DIR / 'config' / 'user-profile.json'\n"
           "    text = reader(path)\n"
           "    d = json.loads(text) if text else {}\n"
           "    return d['gmail_accounts']\n")
    assert _facts(src) == ["owner.addresses"]


def test_a_nested_key_needs_its_whole_path():
    src = ("def doms():\n"
           "    prof = json.loads((EA_DIR / 'config' / 'user-profile.json').read_text())\n"
           "    inst = prof.get('institution') or {}\n"
           "    return inst.get('domains'), prof.get('domains'), inst.get('name')\n")
    assert _reads(src) == [("institution.domains",
                            "return inst.get('domains'), prof.get('domains'), inst.get('name')")]


def test_a_raw_loader_of_another_module_is_a_source():
    src = ("import ea_config\nimport institution as _inst\n"
           "def paused():\n"
           "    return not ea_config.load().get('ea_enabled', True)\n"
           "def chat():\n"
           "    return ea_config.load().get('chat')\n"
           "def model():\n"
           "    cfg = ea_config.stored_config()\n"
           "    return cfg['routing']\n"
           "def me():\n"
           "    return _inst.profile().get('email'), _inst.block().get('related_domains')\n")
    assert _facts(src) == ["chat.owner", "institution.domains", "owner.addresses", "routing",
                           "switch.paused"]


def test_a_lazy_import_and_a_from_import_are_followed():
    src = ("from ea_config import load\n"
           "def _mod(name):\n    import importlib\n    return importlib.import_module(name)\n"
           "def a():\n    return load().get('guestless_events')\n"
           "def b():\n    return _mod('ea_config').load().get('closure', {}).get('hill_climb')\n")
    assert [fact for fact, _ in _reads(src)] == ["switch.gates", "switch.gates"]


def test_a_value_handed_to_a_function_of_the_module_is_followed():
    src = ("def _load():\n"
           "    return json.loads((EA_DIR / 'config' / 'ea-config.json').read_text())\n"
           "def _section(cfg, other):\n"
           "    return cfg.get('chat'), other.get('chat')\n"
           "def render():\n"
           "    return _section(_load(), {})\n")
    assert _reads(src) == [("chat.owner", "return cfg.get('chat'), other.get('chat')")]


def test_a_hinted_name_holds_the_profile():
    src = "def addrs(prof):\n    return prof.get('aliases')\n"
    assert _facts(src) == ["owner.addresses"]


def test_other_keys_and_other_dicts_are_not_hits():
    src = ("def name():\n"
           "    prof = json.loads((EA_DIR / 'config' / 'user-profile.json').read_text())\n"
           "    return prof.get('name'), prof.get('timezone')\n"
           "def sender(msg):\n"
           "    return msg.get('email'), msg['chat']\n"
           "def derived():\n"
           "    prof = json.loads((EA_DIR / 'config' / 'user-profile.json').read_text())\n"
           "    user = {'email': 'x', 'name': prof.get('name')}\n"
           "    return user['email']\n")
    assert _reads(src) == []


def test_the_resident_side_of_an_owner_check_is_not_a_hit():
    src = ("import owner_trust\n"
           "def tiers():\n"
           "    if owner_trust.is_owner_process():\n"
           "        return {}\n"
           "    prof = json.loads((EA_DIR / 'config' / 'user-profile.json').read_text())\n"
           "    return prof.get('email')\n"
           "def other():\n"
           "    prof = json.loads((EA_DIR / 'config' / 'user-profile.json').read_text())\n"
           "    if not owner_trust.is_owner_process():\n"
           "        return prof.get('email')\n"
           "    return ''\n")
    assert _reads(src) == []


def test_the_reader_itself_and_resident_only_modules_are_left_out():
    src = ("def profile():\n"
           "    return json.loads((EA_DIR / 'config' / 'user-profile.json').read_text())\n"
           "def owner_addresses():\n    return profile().get('email')\n")
    assert _reads(src, "preprocessor/institution.py") == []
    assert _facts(src) == ["owner.addresses"]
    assert "preprocessor/poll_filler.py" not in ofl.owner_code(["preprocessor/poll_filler.py"])
    assert ofl.owner_code(["tests/test_x.py", "preprocessor/a.py", "run-agent.sh"]) == ["preprocessor/a.py"]


def test_a_whole_file_fact_is_a_hit_wherever_the_copys_path_is_built():
    src = ("TIERS = EA_DIR / 'config' / 'autonomy-tiers.json'\n"
           "def state():\n"
           "    return json.loads((EA_DIR / 'state' / 'closure-policy.json').read_text())\n")
    assert _facts(src) == ["autonomy.tiers", "closure.policy"]


def test_the_owner_private_path_and_the_bare_name_are_not_hits():
    src = ("import owner_trust\n"
           "STORE_NAME = 'autonomy-tiers.json'\n"
           "LOCK_FILE = 'plugins.lock.json'\n"
           "def store():\n"
           "    return owner_trust.private_dir() / 'autonomy-tiers.json'\n"
           "def template():\n"
           "    return Path(__file__).resolve().parents[1] / 'config' / 'autonomy-tiers.json'\n")
    assert _reads(src) == []


def test_an_exception_accepts_only_its_own_lines():
    src = ("def a():\n"
           "    prof = json.loads((EA_DIR / 'config' / 'user-profile.json').read_text())\n"
           "    return prof.get('email')\n"
           "def b():\n"
           "    prof = json.loads((EA_DIR / 'config' / 'user-profile.json').read_text())\n"
           "    return prof.get('aliases')\n")
    reads, _ = ofl.lint_sources({"preprocessor/x.py": HEAD + src})
    exc = [{"file": "preprocessor/x.py", "fact": "owner.addresses", "reason": "r",
            "lines": ["return prof.get('email')", "return prof.get('gone')"]}]
    new, stale = ofl.compare(reads, exc)
    assert [r.code for r in new] == ["return prof.get('aliases')"]
    assert stale == [("preprocessor/x.py", "owner.addresses", "return prof.get('gone')")]
    whole = [{"file": "preprocessor/x.py", "fact": "owner.addresses", "reason": "r", "lines": None}]
    assert ofl.compare(reads, whole) == ([], [])
    assert ofl.compare([], whole)[1] == [("preprocessor/x.py", "owner.addresses",
                                          "(every read in the file)")]


# ── the readers the fixes use ─────────────────────────────────────────

@pytest.fixture
def tree(tmp_path, monkeypatch):
    import owner_identity as oi
    ea = tmp_path / "ea"
    (ea / "config").mkdir(parents=True)
    priv = tmp_path / "priv"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_DIR", str(ea))
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setattr(oi, "_is_owner", lambda: False)
    monkeypatch.setattr(oi, "_WARNED", set())
    return ea


def _profile(ea: Path, **kw) -> None:
    (ea / "config" / "user-profile.json").write_text(json.dumps(kw))


def test_own_address_and_gmail_accounts_take_the_owners_copy(tree, monkeypatch):
    """Bypass: the main address and the Gmail accounts were read straight
    from the profile in owner processes, so a value written there was the
    owner's address for the bot and the scheduled runs."""
    import institution
    import owner_identity as oi
    mine = "owner.mail@example.com"
    _profile(tree, email=ME, gmail_accounts=[mine])
    assert institution.own_address() == ME
    assert institution.own_gmail_accounts() == [mine]
    monkeypatch.setattr(oi, "_is_owner", lambda: True)
    assert oi.adopt()["written"] is True
    _profile(tree, email=PLANTED, gmail_accounts=[mine, PLANTED])
    # the owner's process: the planted values do not count
    assert institution.own_address() == ""
    assert institution.own_gmail_accounts() == [mine]
    assert institution.own_address({"email": PLANTED}) == ""
    assert institution.own_address({"email": ME.upper()}) == ME
    assert institution.own_domain() == ""
    # any other process reads its own file as before
    monkeypatch.setattr(oi, "_is_owner", lambda: False)
    assert institution.own_address() == PLANTED
    assert institution.own_gmail_accounts() == [mine, PLANTED]


def test_the_lanes_that_read_the_address_go_through_the_reader(tree, monkeypatch):
    import owner_identity as oi
    import scheduling_engine
    import remote_briefing
    _profile(tree, email=ME)
    monkeypatch.setattr(scheduling_engine, "EA_DIR", tree)
    monkeypatch.setattr(remote_briefing, "EA_DIR", tree)
    assert scheduling_engine._user_email() == ME
    assert remote_briefing._own_addresses() == {ME}
    monkeypatch.setattr(oi, "_is_owner", lambda: True)
    assert oi.adopt()["written"] is True
    _profile(tree, email=PLANTED)
    assert scheduling_engine._user_email() == ""
    assert remote_briefing._own_addresses() == set()


# ── forms of a read the check follows ─────────────────────────────────

CFG = "EA_DIR / 'config' / 'ea-config.json'"


def test_a_file_opened_in_a_with_block_is_followed_to_its_parse():
    inline = ("def paused():\n"
              f"    with open({CFG}) as fh:\n"
              "        cfg = json.load(fh)\n"
              "    return cfg.get('ea_enabled')\n")
    named = ("def paused():\n"
             f"    path = {CFG}\n"
             "    with path.open() as fh:\n"
             "        cfg = json.load(fh)\n"
             "    return cfg['ea_enabled']\n")
    assert _facts(inline) == ["switch.paused"]
    assert _facts(named) == ["switch.paused"]


def test_a_helper_with_any_name_that_is_handed_the_file_is_a_parse():
    src = ("def paused(_read):\n"
           f"    cfg = _read({CFG})\n"
           "    return cfg.get('ea_enabled')\n")
    assert _facts(src) == ["switch.paused"]
    by_keyword = ("def paused(fetch):\n"
                  f"    cfg = fetch(source={CFG})\n"
                  "    return cfg.get('ea_enabled')\n")
    assert _facts(by_keyword) == ["switch.paused"]


def test_a_tuple_assignment_and_a_walrus_are_followed():
    pair = ("def paused():\n"
            f"    cfg, err = json.loads(({CFG}).read_text()), None\n"
            "    return cfg.get('ea_enabled')\n")
    unpacked = ("def paused(_read):\n"
                f"    cfg, err = _read({CFG})\n"
                "    return cfg.get('ea_enabled')\n")
    walrus = ("def paused():\n"
              f"    if (cfg := json.loads(({CFG}).read_text())) and cfg.get('ea_enabled'):\n"
              "        return True\n"
              "    return cfg.get('drafting')\n")
    assert _facts(pair) == ["switch.paused"]
    assert _facts(unpacked) == ["switch.paused"]
    assert _facts(walrus) == ["switch.gates", "switch.paused"]


def test_pop_and_setdefault_read_a_key_as_get_does():
    src = ("def route():\n"
           f"    cfg = json.loads(({CFG}).read_text())\n"
           "    chat = cfg.setdefault('chat', {})\n"
           "    return cfg.pop('routing'), chat\n")
    assert _facts(src) == ["chat.owner", "routing"]


def test_a_private_word_elsewhere_in_the_statement_hides_no_read():
    """A name with `private` in it, or `__file__`, counts only inside the
    path expression that holds the file's name."""
    src = ("private = 1\n"
           "def tiers():\n"
           "    return json.loads((EA_DIR / 'config' / 'autonomy-tiers.json').read_text()), private\n")
    assert _facts(src) == ["autonomy.tiers"]
    beside = ("def tiers(private_dir):\n"
              "    mine = private_dir() / 'x.json', EA_DIR / 'config' / 'autonomy-tiers.json'\n"
              "    return mine, __file__\n")
    assert _facts(beside) == ["autonomy.tiers"]
    owners = ("def tiers(private_dir):\n"
              "    return json.loads((private_dir() / 'autonomy-tiers.json').read_text())\n")
    template = ("def tiers():\n"
                "    return (Path(__file__).parent / 'templates' / 'autonomy-tiers.json').read_text()\n")
    assert _facts(owners) == [] and _facts(template) == []


def test_the_bots_default_gmail_account_takes_the_owners_copy(tree, monkeypatch):
    """Bypass: with a main address that is not a Gmail address, the bot's
    default Gmail account at start was the first Gmail entry of the
    profile's calendar_accounts, unchecked."""
    import institution
    import owner_identity as oi
    mine = "owner.mail@gmail.com"
    planted = "planted.account@gmail.com"
    _profile(tree, email=ME, gmail_accounts=[mine], calendar_accounts=[ME, {"email": mine}])
    assert institution.own_draft_gmail() == mine
    monkeypatch.setattr(oi, "_is_owner", lambda: True)
    assert oi.adopt()["written"] is True
    _profile(tree, email=ME, gmail_accounts=[mine], calendar_accounts=[planted, mine])
    assert institution.own_draft_gmail() == mine
    _profile(tree, email=ME, calendar_accounts=[planted])
    assert institution.own_draft_gmail() == ""
    monkeypatch.setattr(oi, "_is_owner", lambda: False)
    assert institution.own_draft_gmail() == planted
    # the bot's start reads it through that one reader
    src = (REPO / "ea-chat-bot.py").read_text()
    assert "_GMAIL_ACCOUNT = _institution_mod.own_draft_gmail(_profile)" in src
    assert '_profile.get("calendar_accounts"' not in src
    assert "owner.draft_account" in ofl.BY_NAME
