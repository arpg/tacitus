"""Setup's accounts list (#617): scripts/install/setup_accounts.py, the one
source the terminal, the setup page and the /setup skill read.

  * the list: what the install recorded, the sign-ins, GNOME Online
    Accounts and Thunderbird on Linux, Mail and Calendar on a Mac (the
    JXA script under node against a made-up Mac, tests/
    mac_accounts_probe_fake.js), merged by address, each with the kind
    that reads it; what Enter takes;
  * the Mac script, statically: it reads only, never opens Mail, and asks
    macOS nothing unless told to;
  * the picks and what they write: Outlook alone and Gmail alone write the
    bytes the old where-is-your-mail question wrote; both write both, and
    the owner's copy names the account whose mail is read; a Mac row can
    be picked once the accounts seam reads it, with no change to the
    screen;
  * the terminal's list and the page's, in a phone-sized browser where
    Playwright and Chromium are installed.

Every address is made up.
"""
from __future__ import annotations

import builtins
import contextlib
import io
import json
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
INSTALL = ROOT / "scripts" / "install"
sys.path.insert(0, str(INSTALL))
sys.path.insert(0, str(ROOT / "preprocessor"))

import accounts  # noqa: E402
import native_accounts as na  # noqa: E402
import owner_steps as O  # noqa: E402
import setup_accounts as A  # noqa: E402
import setup_questions as Q  # noqa: E402
import setup_web  # noqa: E402
import user_init  # noqa: E402

FAKE = ROOT / "tests" / "mac_accounts_probe_fake.js"
NODE = shutil.which("node")
# The real one: an autouse fixture keeps it from every test but its own.
INSTALL_MAC_APP = user_init.install_mac_app
needs_node = pytest.mark.skipif(not NODE, reason="node is not installed")

WORK = "robin.vale@uni.example"
HOME_GMAIL = "robin.home@gmail.com"
ICLOUD = "robin@icloud.example"
GRAPH = {"graph-auth-method": "device_code", "graph-client-id": "00000000-1111-2222-3333-444444444444",
         "graph-tenant-id": "", "graph-sign-in-now": False, "google-calendar-now": False,
         "gmail-sign-in-now": False}


def _ea(tmp_path, monkeypatch, *, email=WORK, **profile) -> Path:
    ea = tmp_path / "ea"
    (ea / "config").mkdir(parents=True, exist_ok=True)
    (ea / "auth").mkdir(exist_ok=True)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(tmp_path / "private"))
    prof = {"name": "Robin Vale", "email": email, **profile}
    (ea / "config" / "user-profile.json").write_text(json.dumps(prof))
    (ea / "config" / "scheduling-preferences.json").write_text(json.dumps({"calendars": {}}))
    return ea


def _home(tmp_path) -> Path:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    return home


# -- the list -----------------------------------------------------------------

def test_the_list_comes_from_the_install_the_sign_ins_and_the_machine(tmp_path, monkeypatch):
    ea = _ea(tmp_path, monkeypatch, gmail_accounts=[HOME_GMAIL], alt_emails=["robin.old@hotmail.com",
                                                                            "robin@lab.example"])
    cache = ea / "auth" / "msal_token_cache.json"
    cache.write_text(json.dumps({"Account": {"k": {"username": WORK}}}))
    cache.chmod(0o600)
    A._google_token(ea / "auth", HOME_GMAIL, "_gmail").write_text("{}")
    home = _home(tmp_path)
    goa = home / ".config" / "goa-1.0"
    goa.mkdir(parents=True)
    (goa / "accounts.conf").write_text(
        "[Account account_1_0]\nProvider=google\nIdentity=robin.club@gmail.com\n"
        "PresentationIdentity=robin.club@gmail.com\nMailEnabled=true\n\n"
        "[Account account_2_0]\nProvider=ms365\nIdentity=robin@partner.example\n\n"
        "[Account account_3_0]\nProvider=imap_smtp\nIdentity=robin@other.example\n\n"
        "[Account account_4_0]\nProvider=google\nIdentity=robin.off@gmail.com\nMailEnabled=false\n")
    tb = home / ".thunderbird"
    (tb / "abc.default").mkdir(parents=True)
    (tb / "profiles.ini").write_text("[Profile0]\nName=default\nIsRelative=1\nPath=abc.default\n")
    (tb / "abc.default" / "prefs.js").write_text(
        'user_pref("mail.account.account1.identities", "id1");\n'
        'user_pref("mail.account.account1.server", "server1");\n'
        'user_pref("mail.server.server1.hostname", "outlook.office365.com");\n'
        'user_pref("mail.identity.id1.useremail", "robin@consult.example");\n'
        'user_pref("mail.identity.id2.useremail", "robin@plain.example");\n')
    doc = A.found(ea, home=home, platform="linux", mac_run=lambda *a: pytest.fail("osascript"))
    rows = {r["address"]: r for r in doc["rows"]}
    assert doc["mac"] is None
    assert rows[WORK]["kinds"] == ["outlook"], "the Microsoft sign-in names the work address's kind"
    assert rows[WORK]["work"] and rows[WORK]["signed_in"]
    assert rows[HOME_GMAIL]["kinds"] == ["gmail"] and rows[HOME_GMAIL]["signed_in"]
    assert rows["robin.old@hotmail.com"]["kinds"] == ["outlook"]
    assert "robin@lab.example" not in rows, "another address of unknown kind is not offered"
    assert rows["robin.club@gmail.com"]["where"] == ["in this computer's Online Accounts"]
    assert rows["robin@partner.example"]["kinds"] == ["outlook"]
    assert "robin@other.example" not in rows and "robin.off@gmail.com" not in rows
    assert rows["robin@consult.example"]["kinds"] == ["outlook"]
    assert rows["robin@consult.example"]["where"] == ["in Thunderbird"]
    assert "robin@plain.example" not in rows
    assert [r["address"] for r in doc["rows"]][:2] == [WORK, HOME_GMAIL], \
        "the work address first, then the signed-in ones"
    assert A.default_picks(ea) == [f"outlook:{WORK}"], "Enter never takes the machine's others"


def test_an_empty_machine_offers_the_work_address_both_ways(tmp_path, monkeypatch):
    ea = _ea(tmp_path, monkeypatch)
    doc = A.found(ea, home=_home(tmp_path), platform="linux")
    assert [o["value"] for o in A.options(doc)] == [f"outlook:{WORK}", f"gmail:{WORK}"]
    assert all(o["pickable"] and o["where"] == "your work address" for o in A.options(doc))
    assert A.default_picks(ea) == [f"outlook:{WORK}"], "Outlook, as the old question's default"
    (ea / "config" / "user-profile.json").write_text(json.dumps({"email": "robin.vale@gmail.com"}))
    assert A.default_picks(ea) == ["gmail:robin.vale@gmail.com"], "a Gmail address is Gmail's"
    (ea / "config" / "user-profile.json").write_text(json.dumps({"email": "you@example.edu"}))
    assert A.found(ea, home=_home(tmp_path), platform="linux")["rows"] == []
    assert A.default_picks(ea) == ["outlook:"], "a placeholder is no address"
    assert "(none found)" in A.render({"rows": [], "mac": None}, ["outlook:"])


def test_a_token_cache_another_user_can_write_is_not_read(tmp_path, monkeypatch):
    ea = _ea(tmp_path, monkeypatch, email="")
    cache = ea / "auth" / "msal_token_cache.json"
    cache.write_text(json.dumps({"Account": {"k": {"username": "planted@uni.example"}}}))
    cache.chmod(0o666)
    assert A.found(ea, home=_home(tmp_path), platform="linux")["rows"] == []
    cache.chmod(0o600)
    assert [r["address"] for r in A.found(ea, home=_home(tmp_path), platform="linux")["rows"]] \
        == ["planted@uni.example"]


def test_the_recorded_choice_is_the_default_and_the_owner_copy_wins(tmp_path, monkeypatch):
    ea = _ea(tmp_path, monkeypatch)
    cfg = ea / "config" / "ea-config.json"
    cfg.write_text(json.dumps({"mail": {"backend": "gmail", "account": HOME_GMAIL},
                               "calendar": {"backend": "google", "account": HOME_GMAIL}}))
    assert A.default_picks(ea) == [f"gmail:{HOME_GMAIL}"]
    cfg.write_text(json.dumps({"mail": {"backend": "gmail", "account": HOME_GMAIL},
                               "calendar": {"backend": "graph"}}))
    assert A.default_picks(ea) == [f"gmail:{HOME_GMAIL}", f"outlook:{WORK}"]
    accounts.write_owner_choice({"mail": {"backend": "graph"}, "calendar": {"backend": "graph"}})
    assert A.default_picks(ea) == [f"outlook:{WORK}"], "the owner's copy, not the resident's"


def test_picks_parse_and_say_what_is_wrong():
    assert A.parse_pick("Outlook:Robin@Uni.Example") == ("outlook", "robin@uni.example")
    assert A.parse_pick("outlook:") == ("outlook", "")
    assert A.parse_pick("gmail:") is None, "a Gmail account needs its address"
    assert A.parse_pick(HOME_GMAIL) == ("gmail", HOME_GMAIL)
    assert A.parse_pick(WORK) is None, "the kind of a work address is the person's to say"
    assert A.parse_pick("yahoo:robin@yahoo.example") is None
    assert "Pick the account" in A.picks_problem([])
    assert "kind:address" in A.picks_problem([WORK])
    assert "not both" in A.picks_problem([f"outlook:{WORK}", f"gmail:{WORK}"])
    assert "one Outlook" in A.picks_problem([f"outlook:{WORK}", "outlook:robin@partner.example"])
    assert "Not yet" in A.picks_problem([f"mac:{ICLOUD}"], "darwin")
    assert A.picks_problem([f"outlook:{WORK}", f"gmail:{HOME_GMAIL}", HOME_GMAIL]) is None
    assert A.mail_pick([f"outlook:{WORK}", f"gmail:{HOME_GMAIL}"]) == ("outlook", WORK)
    assert A.mail_pick([f"outlook:{WORK}", f"gmail:{HOME_GMAIL}"], f"gmail:{HOME_GMAIL}") == \
        ("gmail", HOME_GMAIL)
    assert A.mail_pick([f"outlook:{WORK}"], f"gmail:{HOME_GMAIL}") == ("outlook", WORK)


def test_the_command_prints_the_list_the_skill_offers(tmp_path, monkeypatch, capsys):
    ea = _ea(tmp_path, monkeypatch)
    monkeypatch.setenv("HOME", str(_home(tmp_path)))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(A.sys, "platform", "linux")
    assert A.main(["--ea-dir", str(ea)]) == 0
    out = capsys.readouterr().out
    assert f"1) Outlook or Microsoft 365: {WORK} (your work address)" in out
    assert f"2) Gmail or Google Workspace: {WORK}" in out
    assert f"Default: outlook:{WORK}" in out and A.DISCUSSIONS in out
    assert A.main(["--json", "--ea-dir", str(ea)]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["defaults"] == [f"outlook:{WORK}"] and len(doc["options"]) == 2
    assert chr(0x2014) not in out


# -- a Mac --------------------------------------------------------------------

def _mac_state(tmp_path, *, allowed=True, calendar=3, running=True) -> Path:
    state = {"mail": {"running": running, "accounts": [
        {"type": "ews", "server": "outlook.office365.com", "name": "Work", "addresses": [WORK]},
        {"type": "imap", "server": "imap.gmail.com", "name": "Home", "addresses": [HOME_GMAIL]},
        {"type": "iCloud", "server": "p01-imap.mail.me.com", "name": "iCloud",
         "addresses": [ICLOUD]},
        {"type": "imap", "server": "imap.gmail.com", "name": "Old", "enabled": False,
         "addresses": ["robin.old@gmail.com"]}]},
        "calendar": {"status": calendar, "grant": True, "full": True, "events": [], "calendars": [
            {"sourceType": 1, "sourceTitle": WORK, "title": "Calendar"},
            {"sourceType": 2, "sourceTitle": "robin.cal@gmail.com", "title": "Family"},
            {"sourceType": 2, "sourceTitle": "iCloud", "title": "Home"},
            {"sourceType": 4, "sourceTitle": "Subscribed", "title": "Holidays"}]}}
    if allowed:
        state["mail"]["ae"] = 0
    path = tmp_path / "mac.json"
    path.write_text(json.dumps(state))
    return path


def _node_run(state: Path, seen: list):
    """setup_accounts' osascript, as node running the real script against
    the made-up Mac."""
    def run(opts, timeout):
        seen.append(opts)
        r = subprocess.run([NODE, str(FAKE), str(A.MAC_SCRIPT), json.dumps(opts), str(state)],
                           capture_output=True, text=True, timeout=60)
        return r.returncode, r.stdout, r.stderr
    return run


@needs_node
def test_a_mac_lists_its_accounts_with_the_kind_that_reads_them(tmp_path, monkeypatch):
    ea = _ea(tmp_path, monkeypatch)
    state, seen = _mac_state(tmp_path), []
    doc = A.found(ea, home=_home(tmp_path), platform="darwin", mac_run=_node_run(state, seen))
    assert seen == [{"ask": False}], "permission already given: read without asking"
    rows = {r["address"]: r for r in doc["rows"]}
    assert rows[WORK]["kinds"] == ["outlook", "mac"], "Exchange in Mail settles the work address"
    assert rows[WORK]["where"] == ["your work address", "in this Mac's Mail", "in this Mac's Calendar"]
    assert rows[HOME_GMAIL]["kinds"] == ["gmail", "mac"]
    assert rows[ICLOUD]["kinds"] == ["mac"] and rows[ICLOUD]["where"] == ["iCloud, in this Mac's Mail"]
    assert rows["robin.cal@gmail.com"]["kinds"] == ["gmail"]
    assert "robin.old@gmail.com" not in rows, "an account turned off in Mail is not offered"
    assert doc["mac"] == {"read": True, "say": "", "can_ask": False}
    opts = {o["value"]: o for o in A.options(doc, "darwin")}
    for value in (f"mac:{ICLOUD}", f"mac:{WORK}"):
        assert not opts[value]["pickable"] and opts[value]["note"] == \
            "Not yet: reading mail through this Mac's Mail is being tested."
    touched = set(json.loads(state.read_text())["touched"])
    assert not [t for t in touched if t.startswith("SET ")], "nothing is set"
    assert {t.split(".")[0] for t in touched} <= {"Mail", "account", "store", "calendar", "source"}


@needs_node
def test_without_asking_macos_shows_no_prompt_and_the_list_says_why(tmp_path, monkeypatch):
    ea = _ea(tmp_path, monkeypatch)
    state, seen = _mac_state(tmp_path, allowed=False, calendar=0), []
    doc = A.found(ea, home=_home(tmp_path), platform="darwin", mac_run=_node_run(state, seen))
    calls = json.loads(state.read_text())["calls"]
    assert "accounts" not in calls and "requestFullAccess" not in calls
    assert [r["address"] for r in doc["rows"]] == [WORK]
    assert doc["mac"]["can_ask"] and "macOS asks you first" in doc["mac"]["say"]
    asked = A.found(ea, home=_home(tmp_path), platform="darwin", ask_mac=True,
                    mac_run=_node_run(state, seen))
    calls = json.loads(state.read_text())["calls"]
    assert calls.count("accounts") == 1 and calls.count("requestFullAccess") == 1
    assert seen[-1] == {"ask": True} and asked["mac"]["can_ask"] is False
    assert {r["address"] for r in asked["rows"]} >= {WORK, HOME_GMAIL, ICLOUD}


@needs_node
def test_mail_is_never_opened(tmp_path, monkeypatch):
    ea = _ea(tmp_path, monkeypatch)
    state = _mac_state(tmp_path, allowed=False, running=False, calendar=2)
    doc = A.found(ea, home=_home(tmp_path), platform="darwin", ask_mac=True,
                  mac_run=_node_run(state, []))
    assert "accounts" not in json.loads(state.read_text())["calls"]
    assert "Mail is not open" in doc["mac"]["say"] and "Calendars changes that" in doc["mac"]["say"]
    assert doc["mac"]["can_ask"], "open Mail, then look again"


def test_a_question_left_unanswered_says_so_and_the_button_stays(tmp_path, monkeypatch):
    """What the test Mac did over SSH: macOS put its Calendars question on
    the screen, and no answer came back within the wait."""
    doc = {"mail": {"state": "allowed", "accounts": []}, "calendar": {"state": "not asked yet"}}
    got = A.found(_ea(tmp_path, monkeypatch), home=_home(tmp_path), platform="darwin", ask_mac=True,
                  mac_run=lambda opts, timeout: (0, json.dumps(doc), ""))["mac"]
    assert got["read"] and "Calendar got no answer in time" in got["say"] and got["can_ask"]
    assert "no answer in time" in A.mac_note({"mail": {"state": "timed out"}}, asked=True)["say"]


def test_a_mac_that_does_not_answer_is_one_line_and_off_a_mac_nothing_runs(tmp_path, monkeypatch):
    ea = _ea(tmp_path, monkeypatch)
    doc = A.found(ea, home=_home(tmp_path), platform="darwin",
                  mac_run=lambda opts, timeout: (None, "", "no answer in 30 s"))
    assert doc["mac"]["say"] == "This Mac's Mail and Calendar could not be read: no answer in 30 s"
    assert [r["address"] for r in doc["rows"]] == [WORK]
    A.found(ea, home=_home(tmp_path), platform="linux",
            mac_run=lambda *a: pytest.fail("osascript off a Mac"))


def test_a_mac_answer_is_kept_and_an_asked_one_serves_both(monkeypatch):
    monkeypatch.setattr(A, "_MAC_CACHE", {})
    runs = []

    def fake(opts, timeout):
        runs.append(opts["ask"])
        return 0, json.dumps({"mail": {"state": "allowed", "accounts": []}}), ""
    monkeypatch.setattr(A, "_run_osascript", fake)
    A.mac_read(False, now=0)
    A.mac_read(False, now=10)
    A.mac_read(True, now=20)
    A.mac_read(False, now=30)
    A.mac_read(False, now=20 + A.MAC_CACHE_S + 1)
    assert runs == [False, True, False]


def _js() -> str:
    return A.MAC_SCRIPT.read_text()


def test_the_mac_script_reads_only():
    src = re.sub(r"//[^\n]*", "", _js())
    assert not re.search(r"\b[\w\]\)]+\.[\w.]+\s*=(?!=)", src), "no assignment to a property"
    for word in ("doShellScript", "includeStandardAdditions", "eval(", "new Function",
                 "Object.assign", "activate", "launch", ".open(", ".save(", ".make(", ".delete(",
                 ".send(", ".move(", "commit", "removeEvent", "saveEvent"):
        assert word not in src, word
    assert not re.search(r"(?<![\w.])Function\(", src)
    assert "AEDeterminePermissionToAutomateTarget" in src and "running()" in src
    assert chr(0x2014) not in _js() and chr(0x2014) not in (INSTALL / "setup_accounts.py").read_text()


@needs_node
def test_the_mac_script_is_valid_javascript():
    r = subprocess.run([NODE, "--check", str(A.MAC_SCRIPT)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_setup_does_not_offer_this_macs_mail_though_the_seam_reads_it(monkeypatch):
    """The mail on this Mac is chosen by hand (docs/macos-native-accounts.md):
    the row stays 'Not yet', and no pick or added account takes it."""
    assert accounts.is_wired("mail", "macos")
    monkeypatch.setitem(A.KINDS, "mac", {**A.KINDS["mac"], "platforms": (sys.platform, "darwin")})
    assert not A.pickable("mac", "darwin")
    row = {"rows": [{"address": ICLOUD, "kinds": ["mac"], "where": ["Mail"]}]}
    option, = A.options(row, "darwin")
    assert option["pickable"] is False and option["note"].startswith("Not yet")
    assert A.picks_problem([f"mac:{ICLOUD}"], "darwin").startswith("Not yet")
    assert "mac" not in [k["value"] for k in Q.account_offer({"found_accounts": row})["kinds"]]


def _mail_account(name, type_, addresses, server=""):
    return {"name": name, "type": type_, "server": server, "addresses": addresses, "enabled": True}


@pytest.fixture
def mac(monkeypatch):
    """A made-up Mac with "mac" out of NOT_YET: an Exchange, a Google and an
    iCloud account in Mail, and the app's answers from FakeNativeHelper."""
    monkeypatch.delitem(A.NOT_YET, "mac")
    monkeypatch.setitem(A.KINDS, "mac", {**A.KINDS["mac"], "platforms": (sys.platform, "darwin")})
    fake = na.FakeNativeHelper()
    fake.mail = [_mail_account("Work", "ews", [WORK], "mail.uni.example"),
                 _mail_account("Home", "imap", [HOME_GMAIL], "imap.gmail.com"),
                 _mail_account("iCloud", "iCloud", [ICLOUD], "p01-imap.mail.me.com"),
                 _mail_account("Shared box", "imap", [])]
    for name, kind in (("Work", "exchange"), ("Home", "gmail"), ("iCloud", "icloud")):
        fake.add_account(name, [], na.ROLE_DEFAULTS[kind].values())
        fake.add_calendar(f"C-{name}", f"{name} calendar")
        fake.calendars[f"C-{name}"]["source"] = name
    monkeypatch.setattr(A, "mac_read", lambda ask=False, run=None, now=None: {
        "mail": {"state": "allowed", "accounts": fake.mail}, "calendar": {"state": "allowed", "sources": []}})
    fake.answers = True

    def transport(req):
        if not fake.answers:
            raise na.NativeError("internal", "no app on this Mac")
        return fake(req)
    monkeypatch.setattr(na, "helper_for_services", lambda timeout=None: na.NativeHelper(transport))
    return fake


def _pick(ea, picks, **answers) -> str:
    """Setup's accounts phase with these picks; what it said."""
    user_init.use_ea_dir(ea)
    ctx = user_init.context(load=False, tz="America/Denver")
    values, errors = Q.resolve("auth", {"accounts": picks, **answers}, ctx, "terminal")
    assert not errors, errors
    said = io.StringIO()
    with contextlib.redirect_stdout(said):
        user_init.apply_phase("auth", values, ctx)
    return " ".join(said.getvalue().split())


def _last_step(ea, step="mac-accounts", platform="darwin"):
    user_init.use_ea_dir(ea)
    ctx = {**user_init.context(load=False, tz="America/Denver"), "profile": "assistant", "chat": "web"}
    return next((s for s in O.page_steps(ctx, platform, {}) if s["id"] == step), None)


def _backends(tmp_path, ea):
    cfg = json.loads((ea / "config" / "ea-config.json").read_text())
    own = json.loads((tmp_path / "private" / "accounts.json").read_text())
    for kind in ("mail", "calendar"):
        assert cfg[kind]["backend"] == own[kind]["backend"]
    return own["mail"]["backend"], own["calendar"]["backend"], cfg["availability"]["provider"]


def test_the_mac_row_is_picked_once_setup_offers_it(tmp_path, monkeypatch, mac):
    """With "mac" out of NOT_YET the same row, picked on the same screen,
    names the account in the scope file and writes the macos choice to both
    copies."""
    assert A.picks_problem([f"mac:{ICLOUD}"]) is None
    ea = _ea(tmp_path, monkeypatch)
    said = _pick(ea, [f"mac:{ICLOUD}"])
    assert _backends(tmp_path, ea) == ("macos", "macos", "none")
    path = tmp_path / "private" / na.SCOPE_FILE
    assert path.stat().st_mode & 0o777 == 0o600
    scope = na.load_scope()
    assert [(a.name, a.kind, a.addresses) for a in scope.accounts] == [("iCloud", "icloud", [ICLOUD])]
    assert scope.accounts[0].mailboxes == na.ROLE_DEFAULTS["icloud"]
    assert scope.calendars == {"C-iCloud": {"title": "iCloud calendar", "blocking": True, "write": False}}
    assert f"the mail of {ICLOUD}, and 1 calendar." in said and "The scope file" not in said
    assert "Shared box in Mail has no address, so it is not read." in said
    step = _last_step(ea)
    assert "and 1 calendar." in step["text"] and step["commands"] == [] and not step["owner"]
    assert _last_step(ea, platform="linux") is None
    assert json.loads((ea / "config" / "user-profile.json").read_text())["alt_emails"] == [ICLOUD]


def test_an_exchange_or_google_account_in_mail_has_a_second_way(tmp_path, monkeypatch, mac):
    ea = _ea(tmp_path, monkeypatch)
    doc = A.found(ea, home=_home(tmp_path), platform="darwin")
    opts = {o["value"]: o for o in A.options(doc, "darwin")}
    assert list(opts) == [f"outlook:{WORK}", f"mac:{WORK}", f"gmail:{HOME_GMAIL}", f"mac:{HOME_GMAIL}",
                          f"mac:{ICLOUD}"]
    second = opts[f"mac:{WORK}"]
    assert second["pickable"] and second["label"] == f"Read it through this Mac's Mail: {WORK}"
    assert second["note"] == "Reads your mail and calendar. It cannot write or send mail yet."
    assert second["note"] in A.render(doc, []) and opts[f"outlook:{WORK}"]["note"] == ""
    assert A.picks_problem([f"outlook:{WORK}", f"mac:{WORK}"]).endswith("not both.")
    _pick(ea, [f"mac:{WORK}"])
    acct, = na.load_scope().accounts
    assert (acct.kind, acct.addresses) == ("exchange", [WORK]) and set(na.load_scope().calendars) == {"C-Work"}
    assert "alt_emails" not in json.loads((ea / "config" / "user-profile.json").read_text())


def test_a_later_pick_of_outlook_takes_the_mail_and_the_calendar(tmp_path, monkeypatch, mac):
    ea = _ea(tmp_path, monkeypatch)
    _pick(ea, [f"mac:{WORK}"])
    scope = (tmp_path / "private" / na.SCOPE_FILE).read_bytes()
    assert A.default_picks(ea) == [f"mac:{WORK}"], "Enter keeps the choice"
    said = _pick(ea, [f"outlook:{WORK}"], **GRAPH)
    assert _backends(tmp_path, ea) == ("graph", "graph", "graph")
    assert "still read from Calendar" not in said and _last_step(ea) is None
    assert (tmp_path / "private" / na.SCOPE_FILE).read_bytes() == scope
    assert A.default_picks(ea) == [f"outlook:{WORK}"]


def test_mail_from_the_mac_beside_an_outlook_calendar(tmp_path, monkeypatch, mac):
    ea = _ea(tmp_path, monkeypatch)
    picks = [f"mac:{ICLOUD}", f"outlook:{WORK}"]
    _pick(ea, picks, **{"mail-account": picks[0]}, **GRAPH)
    assert _backends(tmp_path, ea) == ("macos", "graph", "graph")
    assert A.default_picks(ea) == picks
    # The calendar is Outlook's: the Mac's is not asked for, named or offered.
    assert not na.load_scope().calendars and "list-calendars" not in mac.calls
    step = _last_step(ea)
    assert step["text"] == f"May be read from this Mac: the mail of {ICLOUD}." and step["commands"] == []


def test_with_no_answer_from_the_app_the_last_screen_names_one_command(tmp_path, monkeypatch, mac):
    mac.answers = False
    ea = _ea(tmp_path, monkeypatch)
    said = _pick(ea, [f"mac:{ICLOUD}"])
    assert _backends(tmp_path, ea)[0] == "macos"
    assert not na.load_scope().calendars and "no calendar yet" in said
    step = _last_step(ea)
    assert step["commands"] == ["python3 preprocessor/native_accounts.py fill-scope"]
    assert "add your calendars" in step["text"]


def test_a_second_run_keeps_what_was_written_by_hand(tmp_path, monkeypatch, mac):
    ea = _ea(tmp_path, monkeypatch)
    _pick(ea, [f"mac:{ICLOUD}"])
    path = tmp_path / "private" / na.SCOPE_FILE
    doc = json.loads(path.read_text())
    doc["mail"]["accounts"][0]["mailboxes"] = {"archive": "Kept"}
    path.write_text(json.dumps(doc))
    _pick(ea, [f"mac:{ICLOUD}"])
    assert json.loads(path.read_text()) == doc, "nothing changed, and no other account came in"
    mac.mail = []
    _pick(ea, [f"mac:{ICLOUD}"])
    assert json.loads(path.read_text()) == doc and _backends(tmp_path, ea)[0] == "macos"


KIM = "kim@icloud.example"


@pytest.mark.parametrize("why", ["unreadable", "not in Mail", "same name", "another's name", "not wired"])
def test_no_account_named_leaves_the_choice_as_it_was(tmp_path, monkeypatch, mac, why):
    """The page stays on the question with the reason, and writes nothing;
    the terminal says the same and goes on."""
    ea = _ea(tmp_path, monkeypatch)
    accounts.write_owner_choice({"mail": {"backend": "graph"}, "calendar": {"backend": "graph"}})
    path = tmp_path / "private" / na.SCOPE_FILE
    picks, want = [f"mac:{ICLOUD}"], "cannot be read yet"
    if why == "unreadable":
        path.write_text("{broken")
        path.chmod(0o600)
        want = "Your choice was not saved."
    elif why == "not in Mail":
        mac.mail, want = [], f"Not found in Mail: {ICLOUD}. Open Mail"
    elif why == "same name":
        mac.mail.append({**_mail_account("iCloud", "iCloud", [KIM]), "enabled": False})
        want = "two accounts named iCloud"
    elif why == "another's name":
        _pick(ea, picks)
        accounts.write_owner_choice({"mail": {"backend": "graph"}, "calendar": {"backend": "graph"}})
        mac.mail = [_mail_account("iCloud", "iCloud", [KIM])]
        picks, want = [f"mac:{KIM}"], f"Another account named iCloud was chosen before: {ICLOUD}."
    else:
        monkeypatch.setattr(accounts, "is_wired", lambda kind, backend: backend != "macos")
    before = _files(tmp_path / "private")
    profile = (ea / "config" / "user-profile.json").read_bytes()
    values = {"accounts": picks, "mail-source": "mac"}
    user_init.use_ea_dir(ea)
    ctx = user_init.context(load=False, tz="America/Denver")
    with pytest.raises(user_init.AnswerError) as e:
        user_init.write_auth(values, ctx)
    assert want in e.value.errors["accounts"]
    said = io.StringIO()
    with contextlib.redirect_stdout(said):
        user_init.write_auth(values, ctx, sign_in=True)
    assert want in said.getvalue() and "Where your mail is read stays as it was." in said.getvalue()
    assert _files(tmp_path / "private") == before
    assert (ea / "config" / "user-profile.json").read_bytes() == profile, "no address of an account not saved"


def test_one_account_that_is_not_there_does_not_stop_the_others(tmp_path, monkeypatch, mac):
    ea = _ea(tmp_path, monkeypatch)
    mac.mail[2]["enabled"] = False
    picks = [f"mac:{WORK}", f"mac:{ICLOUD}"]
    said = _pick(ea, picks, **{"mail-account": picks[0]})
    assert f"Not found in Mail: {ICLOUD}." in said and _backends(tmp_path, ea)[0] == "macos"
    assert [a.name for a in na.load_scope().accounts] == ["Work"], "one turned off in Mail is not named"


def test_setup_asks_for_mail_and_the_calendar_and_not_for_contacts(tmp_path, monkeypatch, mac):
    mac.permissions.update(calendar="not-determined", contacts="not-determined", mail="not-determined")
    _pick(_ea(tmp_path, monkeypatch), [f"mac:{ICLOUD}"])
    assert mac.permissions == {"calendar": "authorized", "contacts": "not-determined", "mail": "authorized"}


@pytest.mark.parametrize("pick, answers, source", [
    (f"outlook:{WORK}", GRAPH, "Outlook"), (f"gmail:{HOME_GMAIL}", {}, HOME_GMAIL)])
def test_a_pick_that_takes_the_mail_off_the_mac_says_so(tmp_path, monkeypatch, mac, pick, answers, source):
    """With the choice closed, Enter takes the work address, not the Mac."""
    ea = _ea(tmp_path, monkeypatch)
    _pick(ea, [f"mac:{ICLOUD}"])
    monkeypatch.setitem(A.NOT_YET, "mac", "Not yet.")
    assert A.default_picks(ea) == [f"outlook:{WORK}"]
    line = f"Your mail and calendar come from {source} now, and no longer from this Mac."
    assert line in _pick(ea, [pick], **answers)
    assert "no longer from this Mac" not in _pick(ea, [pick], **answers), "said once"


def test_a_calendar_that_moves_alone_is_said_alone(tmp_path, monkeypatch, mac):
    ea = _ea(tmp_path, monkeypatch)
    _pick(ea, [f"mac:{ICLOUD}"])
    picks = [f"mac:{ICLOUD}", f"outlook:{WORK}"]
    said = _pick(ea, picks, **{"mail-account": picks[0]}, **GRAPH)
    assert "Your calendar comes from Outlook now, and no longer from this Mac." in said


def test_an_account_left_out_later_is_named_with_the_way_to_remove_it(tmp_path, monkeypatch, mac):
    ea = _ea(tmp_path, monkeypatch)
    picks = [f"mac:{ICLOUD}", f"mac:{WORK}"]
    assert "Still on the list" not in _pick(ea, picks, **{"mail-account": picks[0]})
    said = _pick(ea, [f"mac:{ICLOUD}"])
    assert f"Still on the list of what is read, though you did not pick it: {WORK}." in said
    assert f"take it out of {na.scope_path()}" in said


def test_the_scope_is_written_before_the_choice(tmp_path, monkeypatch, mac):
    ea = _ea(tmp_path, monkeypatch)

    def stop(choice, availability):
        assert na.load_scope().accounts
        raise KeyboardInterrupt
    monkeypatch.setattr(user_init, "write_backend_choice", stop)
    with pytest.raises(KeyboardInterrupt):
        _pick(ea, [f"mac:{ICLOUD}"])
    assert not accounts.owner_file().exists()


def test_a_mac_account_beside_the_one_that_holds_the_mail_is_not_read(tmp_path, monkeypatch, mac):
    ea = _ea(tmp_path, monkeypatch)
    said = _pick(ea, [f"outlook:{WORK}", f"mac:{ICLOUD}"], **GRAPH)
    assert f"Not read: {ICLOUD}." in said and _backends(tmp_path, ea)[0] == "graph"
    assert not (tmp_path / "private" / na.SCOPE_FILE).exists() and not mac.calls


@pytest.mark.parametrize("answer", [1, SystemExit(2), OSError("no disk")])
def test_an_app_install_that_fails_does_not_stop_setup(tmp_path, monkeypatch, mac, answer):
    seen = []

    def install(argv):
        seen.append(argv)
        print("open Mail and run request-access")
        if isinstance(answer, BaseException):
            raise answer
        return answer
    monkeypatch.setattr(user_init, "install_mac_app", INSTALL_MAC_APP)
    monkeypatch.setattr(user_init.sys, "platform", "darwin")
    monkeypatch.setitem(sys.modules, "native_app", type("App", (), {"main": staticmethod(install)}))
    ea = _ea(tmp_path, monkeypatch)
    said = _pick(ea, [f"mac:{ICLOUD}"])
    assert seen == [["install"]] and "is not on this Mac yet" in said and "request-access" not in said
    assert _backends(tmp_path, ea)[0] == "macos" and na.load_scope().accounts
    monkeypatch.setattr(user_init.sys, "platform", "linux")
    INSTALL_MAC_APP()
    assert len(seen) == 1, "off a Mac nothing is installed"


# -- what the picks write ---------------------------------------------------------

class _quiet:
    def __enter__(self):
        self._cm = contextlib.redirect_stdout(io.StringIO())
        return self._cm.__enter__()

    def __exit__(self, *exc):
        return self._cm.__exit__(*exc)


def _auth_run(tmp_path, monkeypatch, name: str, answers: dict, *, before=None) -> Path:
    """`user_init.py --answers <file> --phase auth` into a fresh EA dir;
    returns it."""
    root = tmp_path / name
    ea = _ea(root, monkeypatch)
    if before:
        before(ea)
    path = root / "answers.json"
    path.write_text(json.dumps(answers))
    monkeypatch.setattr(builtins, "input", lambda p="": pytest.fail(f"input() called: {p!r}"))
    monkeypatch.setattr(sys, "argv", ["user_init.py", "--ea-dir", str(ea), "--answers", str(path),
                                      "--phase", "auth"])
    with _quiet():
        user_init.main()
    return root


def _files(root: Path) -> dict:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*"))
            if p.is_file() and p.name != "answers.json"}


def test_outlook_alone_and_gmail_alone_write_what_the_old_question_wrote(tmp_path, monkeypatch):
    old = _files(_auth_run(tmp_path, monkeypatch, "old", {"mail-source": "outlook", **GRAPH}))
    new = _files(_auth_run(tmp_path, monkeypatch, "new", {"accounts": [f"outlook:{WORK}"], **GRAPH}))
    none = _files(_auth_run(tmp_path, monkeypatch, "none", GRAPH))
    assert old == new == none
    assert "private/accounts.json" not in new, "Outlook alone records no choice, as before"
    assert b"GRAPH_AUTH_METHOD=device_code" in new["ea/.env"]
    gmail = {"gmail-labels": False, "gmail-sign-in-now": False}
    old = _files(_auth_run(tmp_path, monkeypatch, "gold",
                           {"mail-source": "gmail", "gmail-account": HOME_GMAIL, **gmail}))
    new = _files(_auth_run(tmp_path, monkeypatch, "gnew", {"accounts": [f"gmail:{HOME_GMAIL}"], **gmail}))
    assert old == new
    assert json.loads(new["private/accounts.json"]) == {
        "mail": {"backend": "gmail", "account": HOME_GMAIL},
        "calendar": {"backend": "google", "account": HOME_GMAIL}}
    assert "ea/.env" not in new or b"GRAPH_" not in new["ea/.env"]


def test_outlook_and_gmail_write_both_and_the_owner_copy_names_the_mail(tmp_path, monkeypatch):
    both = [f"outlook:{WORK}", f"gmail:{HOME_GMAIL}"]
    root = _auth_run(tmp_path, monkeypatch, "outlook", {"accounts": both, **GRAPH})
    files = _files(root)
    assert json.loads(files["private/accounts.json"]) == {
        "mail": {"backend": "graph", "account": ""}, "calendar": {"backend": "graph", "account": ""}}
    cfg = json.loads(files["ea/config/ea-config.json"])
    assert cfg["mail"] == {"backend": "graph"} and cfg["availability"]["provider"] == "graph"
    assert b"GRAPH_CLIENT_ID=00000000" in files["ea/.env"]
    sched = json.loads(files["ea/config/scheduling-preferences.json"])
    assert sched["calendars"]["gmail"]["email"] == HOME_GMAIL
    assert json.loads(files["ea/config/user-profile.json"])["gmail_accounts"] == [HOME_GMAIL]

    root = _auth_run(tmp_path, monkeypatch, "gmail",
                     {"accounts": both, "mail-account": f"gmail:{HOME_GMAIL}",
                      "gmail-labels": True, **GRAPH})
    files = _files(root)
    assert json.loads(files["private/accounts.json"]) == {
        "mail": {"backend": "gmail", "account": HOME_GMAIL},
        "calendar": {"backend": "graph", "account": ""}}
    cfg = json.loads(files["ea/config/ea-config.json"])
    assert cfg["mail"] == {"backend": "gmail", "account": HOME_GMAIL, "labels": True}
    assert cfg["calendar"] == {"backend": "graph"} and cfg["availability"]["provider"] == "graph"
    assert b"GRAPH_AUTH_METHOD=device_code" in files["ea/.env"]
    user_init.use_ea_dir(root / "ea")
    ctx = user_init.context(load=False, tz="America/Denver")
    ids = [s["id"] for s in O.page_steps(ctx, "linux", {})]
    assert "outlook" in ids and "gmail-signin" in ids and "google-signin" not in ids


def test_going_back_to_outlook_alone_puts_both_copies_back(tmp_path, monkeypatch):
    def gmail_before(ea):
        (ea / "config" / "ea-config.json").write_text(json.dumps(
            {"mail": {"backend": "gmail", "account": HOME_GMAIL, "labels": True},
             "calendar": {"backend": "google", "account": HOME_GMAIL},
             "availability": {"provider": "none"}}))
        accounts.write_owner_choice({"mail": {"backend": "gmail", "account": HOME_GMAIL},
                                     "calendar": {"backend": "google", "account": HOME_GMAIL}})
    root = _auth_run(tmp_path, monkeypatch, "back", {"accounts": [f"outlook:{WORK}"], **GRAPH},
                     before=gmail_before)
    cfg = json.loads((root / "ea" / "config" / "ea-config.json").read_text())
    assert cfg["mail"] == {"backend": "graph"} and cfg["calendar"] == {"backend": "graph"}
    assert cfg["availability"]["provider"] == "graph"
    assert json.loads((root / "private" / "accounts.json").read_text())["mail"]["backend"] == "graph"


@pytest.mark.parametrize("others_write", [False, True])
def test_setup_writes_a_damaged_record_new_or_says_why_not(tmp_path, monkeypatch, others_write):
    """Outlook alone writes no record as a rule, but one that cannot be read
    stops every read, and its sentence says to run setup again."""
    def damaged(ea):
        p = accounts.owner_file()
        p.parent.mkdir(mode=0o700, exist_ok=True)
        p.write_text('{"calendar": {"back')
        p.chmod(0o666 if others_write else 0o600)
    said = io.StringIO()
    monkeypatch.setattr(sys.modules[__name__], "_quiet", lambda: __import__("contextlib").redirect_stdout(said))
    _auth_run(tmp_path, monkeypatch, "damaged", {"accounts": [f"outlook:{WORK}"], **GRAPH}, before=damaged)
    assert said.getvalue().count("could not be read, so this setup writes it new") == 1
    if others_write:
        assert "Not saved, so no mail and no main calendar is read yet: " in said.getvalue()
        assert accounts.unreadable_line(owner=True)
    else:
        assert accounts.owner_choice() == ({"mail": {"backend": "graph", "account": ""},
                                            "calendar": {"backend": "graph", "account": ""}}, "")


def _mac_calendar(mail: dict, provider: str):
    """An install whose owner chose the calendars on this Mac by hand
    (docs/macos-native-accounts.md), in both copies."""
    def before(ea):
        (ea / "config" / "ea-config.json").write_text(json.dumps(
            {"mail": mail, "calendar": {"backend": "macos"}, "availability": {"provider": provider}}))
        accounts.write_owner_choice({"mail": mail, "calendar": {"backend": "macos", "account": ""}})
    return before


@pytest.mark.parametrize("mail, provider, picks, want_mail, want_provider", [
    # Enter, on Gmail and on Outlook
    ({"backend": "gmail", "account": HOME_GMAIL}, "none", None, "gmail", "none"),
    ({"backend": "graph"}, "graph", None, "graph", "graph"),
    # another account beside it, and another mail account
    ({"backend": "graph"}, "graph", [f"outlook:{WORK}", f"gmail:{HOME_GMAIL}"], "graph", "graph"),
    ({"backend": "gmail", "account": HOME_GMAIL}, "none", [f"outlook:{WORK}"], "graph", "graph"),
    ({"backend": "graph"}, "graph", [f"gmail:{HOME_GMAIL}"], "gmail", "none"),
])
def test_setup_run_again_keeps_the_calendars_on_this_mac(
        tmp_path, monkeypatch, capsys, mail, provider, picks, want_mail, want_provider):
    if picks is None:
        ea = _ea(tmp_path / "enter", monkeypatch)
        _mac_calendar(mail, provider)(ea)
        picks = A.default_picks(ea)
    said = io.StringIO()
    monkeypatch.setattr(sys.modules[__name__], "_quiet", lambda: __import__("contextlib").redirect_stdout(said))
    answers = {"accounts": picks, **({"gmail-labels": False, "gmail-sign-in-now": False}
                                     if picks[0].startswith("gmail") else GRAPH)}
    root = _auth_run(tmp_path, monkeypatch, "again", answers, before=_mac_calendar(mail, provider))
    cfg = json.loads((root / "ea" / "config" / "ea-config.json").read_text())
    own = json.loads((root / "private" / "accounts.json").read_text())
    for doc in (cfg, own):
        assert doc["calendar"]["backend"] == "macos" and doc["mail"]["backend"] == want_mail
    assert cfg["availability"]["provider"] == want_provider
    assert said.getvalue().count("Your calendar is still read from Calendar on this Mac.") == 1
    assert "Mail and calendar come from" not in said.getvalue()


def test_only_the_owners_copy_keeps_the_calendars_on_this_mac(tmp_path, monkeypatch):
    def before(ea):
        (ea / "config" / "ea-config.json").write_text(json.dumps({"calendar": {"backend": "macos"}}))
    root = _auth_run(tmp_path, monkeypatch, "resident", {"accounts": [f"outlook:{WORK}"], **GRAPH}, before=before)
    assert json.loads((root / "private" / "accounts.json").read_text())["calendar"]["backend"] == "graph"


def test_the_steps_left_count_the_same_for_outlook_alone_and_gmail_alone(tmp_path, monkeypatch):
    for name, answers, want in (("o", {"accounts": [f"outlook:{WORK}"], **GRAPH},
                                 O.owner_steps("assistant", "linux")),
                                ("g", {"accounts": [f"gmail:{HOME_GMAIL}"], "gmail-sign-in-now": False},
                                 O.owner_steps("assistant", "linux", mail="gmail", gmail=HOME_GMAIL))):
        root = _auth_run(tmp_path, monkeypatch, name, answers)
        user_init.use_ea_dir(root / "ea")
        ctx = {**user_init.context(load=False, tz="America/Denver"), "profile": "assistant",
               "chat": "web"}
        got = [s["id"] for s in O.page_steps(ctx, "linux", {}) if s["owner"]]
        assert got == [s["id"] for s in want if s["page"]], name
    assert O.counts(O.owner_steps("assistant", "linux"))["total"] == 7
    assert O.counts(O.owner_steps("assistant", "linux", mail="gmail"))["total"] == 6


# -- the terminal and the page --------------------------------------------------------

def test_the_terminal_lists_the_accounts_and_takes_numbers(tmp_path, monkeypatch, capsys):
    ea = _ea(tmp_path, monkeypatch)
    user_init.use_ea_dir(ea)
    monkeypatch.setattr(user_init, "ANSWERS", None)
    ctx = {**user_init.context(load=False, tz="America/Denver"), "chat": "web",
           "gmail_labels_ask": False,
           "found_accounts": {"rows": [
               {"address": WORK, "kinds": ["outlook", "gmail"], "where": ["your work address"]},
               {"address": HOME_GMAIL, "kinds": ["gmail"], "where": ["in Thunderbird"]},
               {"address": ICLOUD, "kinds": ["mac"], "where": ["iCloud, in this Mac's Mail"]}],
               "mac": None}}
    replies = iter([f"1, 2, outlook:{WORK}", "1, 3", "2", "n", "skip"])
    monkeypatch.setattr(builtins, "input", lambda p="": next(replies))
    values = user_init.ask_phase("auth", ctx)
    out = capsys.readouterr().out
    assert f"1) Outlook or Microsoft 365: {WORK} (your work address)" in out
    assert f"3) Gmail or Google Workspace: {HOME_GMAIL} (in Thunderbird)" in out
    assert f"-  This Mac's Mail and Calendar: {ICLOUD}" in out and "is being tested." in out
    assert "not both" in out, "the first answer named one address twice"
    assert values["accounts"] == [f"outlook:{WORK}", f"gmail:{HOME_GMAIL}"]
    assert f"2) Gmail or Google Workspace: {HOME_GMAIL}" in out, "the mail question numbers the picks"
    assert values["mail-account"] == f"gmail:{HOME_GMAIL}" and values["mail-source"] == "gmail"
    assert values["gmail-account"] == HOME_GMAIL and values["graph-auth-method"] == "skip"


def test_on_a_mac_the_terminal_looks_again_when_told(tmp_path, monkeypatch, capsys):
    ea = _ea(tmp_path, monkeypatch)
    user_init.use_ea_dir(ea)
    monkeypatch.setattr(user_init, "ANSWERS", None)
    asked = []

    def found(ea_dir, ask_mac=False, **kw):
        asked.append(ask_mac)
        rows = [{"address": WORK, "kinds": ["outlook"], "where": ["in this Mac's Mail"]}]
        return {"rows": rows if ask_mac else [],
                "mac": {"read": ask_mac, "say": "" if ask_mac else "Mail's accounts were not read: "
                        "macOS asks you first.", "can_ask": not ask_mac}}
    monkeypatch.setattr(A, "found", found)
    ctx = {**user_init.context(load=False, tz="America/Denver"), "chat": "web"}
    replies = iter(["mac", "1", "skip", "n"])
    monkeypatch.setattr(builtins, "input", lambda p="": next(replies))
    values = user_init.ask_phase("auth", ctx)
    out = capsys.readouterr().out
    assert "Type mac to look in Mail and Calendar now" in out and "(none found)" in out
    assert f"1) Outlook or Microsoft 365: {WORK} (in this Mac's Mail)" in out
    assert asked == [False, True] and values["accounts"] == [f"outlook:{WORK}"]


def test_one_pick_asks_no_mail_question(tmp_path, monkeypatch):
    ea = _ea(tmp_path, monkeypatch)
    user_init.use_ea_dir(ea)
    ctx = user_init.context(load=False, tz="America/Denver")
    values, errors = Q.resolve("auth", {"accounts": [f"gmail:{HOME_GMAIL}"],
                                        "mail-account": f"outlook:{WORK}"}, ctx, "web")
    assert not errors and "mail-account" not in values and values["gmail-account"] == HOME_GMAIL
    _v, errors = Q.resolve("auth", {"accounts": f"gmail:{WORK}, outlook:{WORK}"}, ctx, "web")
    assert "not both" in errors["accounts"]


def test_the_page_shows_the_list_and_a_mac_is_read_when_asked(tmp_path, monkeypatch):
    ea = _ea(tmp_path, monkeypatch)
    monkeypatch.setenv("HOME", str(_home(tmp_path)))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(A, "_MAC_CACHE", {})
    monkeypatch.setattr(A, "_run_osascript", lambda *a: pytest.fail("osascript off a Mac"))
    monkeypatch.setattr(sys, "platform", "linux")
    srv = setup_web.make_server(ea, port=0, token="t" * 40, tz="America/Denver")
    threading.Thread(target=setup_web.serve, args=(srv,), daemon=True).start()
    try:
        from test_setup_web import Client
        c = Client(srv)
        status, doc, _ = c.call("GET", "/api/phases", token="t" * 40)
        (auth,) = [p for p in doc["phases"] if p["id"] == "auth"]
        q = auth["questions"][0]
        assert auth["title"] == "Your accounts" and q["kind"] == "accounts"
        assert [o["value"] for o in q["options"]] == [f"outlook:{WORK}", f"gmail:{WORK}"]
        assert A.DISCUSSIONS in q["more"] and q["mac"] is None
        assert [k["value"] for k in q["kinds"]] == ["outlook", "gmail"]
        keys = [x["key"] for x in auth["questions"]]
        assert "mail-source" not in keys and "gmail-account" not in keys and "mail-account" in keys
        status, doc, _ = c.call("POST", "/api/answers", {"phase": "auth",
                                                         "answers": {"mail-source": "gmail"}},
                                token="t" * 40)
        assert status == 400, "the old key is not a question of the page"
        status, _doc, _ = c.call("POST", "/api/accounts/mac", {}, token="t" * 40)
        assert status == 404, "off a Mac there is nothing to read"

        def mac(opts, timeout):
            if not opts["ask"]:
                return 0, json.dumps({"mail": {"state": "not asked yet"},
                                      "calendar": {"state": "not asked yet"}}), ""
            return 0, json.dumps({"mail": {"state": "allowed", "accounts": [
                {"type": "iCloud", "server": "p01-imap.mail.me.com", "addresses": [ICLOUD]},
                {"type": "imap", "server": "imap.gmail.com", "addresses": [HOME_GMAIL]}]},
                "calendar": {"state": "allowed", "sources": []}}), ""
        monkeypatch.setattr(A, "_run_osascript", mac)
        monkeypatch.setattr(sys, "platform", "darwin")
        status, doc, _ = c.call("GET", "/api/phases", token="t" * 40)
        q = [p for p in doc["phases"] if p["id"] == "auth"][0]["questions"][0]
        assert q["mac"]["can_ask"] and "macOS asks you first" in q["mac"]["say"]
        status, offer, _ = c.call("POST", "/api/accounts/mac", {}, token="t" * 40)
        assert status == 200 and offer["mac"] is None
        got = {o["value"]: o["pickable"] for o in offer["options"]}
        assert got[f"gmail:{HOME_GMAIL}"] is True and got[f"mac:{ICLOUD}"] is False
    finally:
        srv.shutdown()


# -- in a browser ---------------------------------------------------------------------

@pytest.fixture(scope="module")
def browser():
    sync_api = pytest.importorskip("playwright.sync_api")
    try:
        pw = sync_api.sync_playwright().start()
    except Exception as e:  # noqa: BLE001 - no driver on this machine
        pytest.skip(f"playwright cannot start: {e}")
    try:
        b = pw.chromium.launch()
    except Exception as e:  # noqa: BLE001 - no browser installed
        pw.stop()
        pytest.skip(f"no chromium for playwright: {e}")
    yield b
    b.close()
    pw.stop()


def test_the_accounts_screen_in_a_phone_browser(browser, tmp_path, monkeypatch):
    """Tick a second account: the mail question appears with both; pick
    Gmail's mail; untick Outlook: its sign-in questions go; add an account
    by kind and address; Finish writes the choice."""
    from playwright.sync_api import expect
    ea = _ea(tmp_path, monkeypatch, gmail_accounts=[HOME_GMAIL])
    monkeypatch.setenv("HOME", str(_home(tmp_path)))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    # On a Mac (the macOS wall), the Mac's own list is empty here.
    monkeypatch.setattr(A, "mac_read", lambda ask=False, run=None, now=None: {
        "mail": {"state": "allowed", "accounts": []}, "calendar": {"state": "allowed", "sources": []}})
    (ea / "config" / "ea-config.json").write_text(json.dumps(
        {"profile": "reviewer", "acknowledged": {"responsibility": "2026-01-01"}}))
    srv = setup_web.make_server(ea, port=0, token="t" * 40, tz="America/Denver",
                                doctor_argv=[sys.executable, str(ROOT / "scripts" / "ea-doctor.py"),
                                             "--json", "--ci"])
    thread = threading.Thread(target=setup_web.serve, args=(srv,), daemon=True)
    thread.start()
    ctx = browser.new_context(viewport={"width": 390, "height": 844})
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(srv.url)
        for title in ("Mode", "You", "Scheduling"):
            expect(page.locator("#title")).to_have_text(title)
            page.click("#next")
        expect(page.locator("#title")).to_have_text("Your accounts")
        boxes = page.locator('[data-key="accounts"] input[type=checkbox]')
        expect(boxes).to_have_count(3)
        expect(page.locator(f'input[value="outlook:{WORK}"]')).to_be_checked()
        mail = page.locator('[data-key="mail-account"]')
        expect(mail).to_be_hidden()
        expect(page.locator('[data-key="graph-auth-method"]')).to_be_visible()
        page.check(f'input[value="gmail:{HOME_GMAIL}"]')
        expect(mail).to_be_visible()
        expect(mail.locator("input[type=radio]")).to_have_count(2)
        page.check(f'input[name=f-mail-account][value="gmail:{HOME_GMAIL}"]')
        page.uncheck(f'input[value="outlook:{WORK}"]')
        expect(page.locator('[data-key="graph-auth-method"]')).to_be_hidden()
        expect(mail).to_be_hidden()
        page.select_option("#f-accounts-kind", "outlook")
        page.fill("#f-accounts-add", "robin@partner.example")
        expect(mail.locator("input[type=radio]")).to_have_count(2)
        expect(page.locator('[data-key="graph-auth-method"]')).to_be_visible()
        page.check(f'input[name=f-mail-account][value="gmail:{HOME_GMAIL}"]')
        page.check("input[name=f-graph-auth-method][value=skip]")
        page.click("#next")
        expect(page.locator("#title")).to_have_text("Mail sorting")
        page.click("#next")
        expect(page.locator("#finish h1")).to_be_visible()
        expect(page.locator("#steps")).to_contain_text("gmail_client.py --setup")
        expect(page.locator("#steps")).to_contain_text("Sign in to Outlook")
        expect(page.locator("#rows li.row").first).to_be_visible(timeout=60000)
        owner = json.loads((tmp_path / "private" / "accounts.json").read_text())
        assert owner == {"mail": {"backend": "gmail", "account": HOME_GMAIL},
                         "calendar": {"backend": "graph", "account": ""}}
        prof = json.loads((ea / "config" / "user-profile.json").read_text())
        assert "robin@partner.example" in prof["alt_emails"]
        assert not errors, errors
    finally:
        ctx.close()
        srv.shutdown()


def test_the_page_says_what_was_done_with_this_macs_mail(browser, tmp_path, monkeypatch, mac):
    """A pick that cannot be read stays on the screen with the reason; one
    that can goes on, and the page says what is read."""
    from playwright.sync_api import expect
    ea = _ea(tmp_path, monkeypatch)
    monkeypatch.setenv("HOME", str(_home(tmp_path)))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    (ea / "config" / "ea-config.json").write_text(json.dumps(
        {"profile": "reviewer", "acknowledged": {"responsibility": "2026-01-01"}}))
    asked, answered = threading.Event(), threading.Event()

    def app():
        asked.set()
        assert answered.wait(30)
        return ""
    monkeypatch.setattr(user_init, "install_mac_app", app)
    srv = setup_web.make_server(ea, port=0, token="t" * 40, tz="America/Denver",
                                doctor_argv=[sys.executable, str(ROOT / "scripts" / "ea-doctor.py"),
                                             "--json", "--ci"])
    threading.Thread(target=setup_web.serve, args=(srv,), daemon=True).start()
    ctx = browser.new_context(viewport={"width": 390, "height": 844})
    page = ctx.new_page()
    try:
        page.goto(srv.url)
        for title in ("Mode", "You", "Scheduling"):
            expect(page.locator("#title")).to_have_text(title)
            page.click("#next")
        expect(page.locator("#title")).to_have_text("Your accounts")
        page.select_option("#f-accounts-kind", "mac")
        page.fill("#f-accounts-add", ICLOUD)
        for box in page.locator('[data-key="accounts"] input[type=checkbox]:checked').all():
            box.uncheck()
        gone, mac.mail[2:3] = mac.mail[2], []
        page.click("#next")
        expect(page.locator("#status")).to_contain_text("answer it on this Mac's screen")
        assert asked.wait(30)
        answered.set()
        expect(page.locator("#f-accounts-err")).to_contain_text(f"Not found in Mail: {ICLOUD}.")
        expect(page.locator("#title")).to_have_text("Your accounts")
        assert not accounts.owner_file().exists()
        mac.mail.append(gone)
        page.click("#next")
        expect(page.locator("#finish h1")).to_be_visible()
        expect(page.locator("#status")).to_be_visible()
        expect(page.locator("#status")).to_contain_text(f"the mail of {ICLOUD}, and 1 calendar.")
        assert accounts.owner_choice()[0]["mail"]["backend"] == "macos"
    finally:
        answered.set()
        ctx.close()
        srv.shutdown()


# -- a work address's MX records (#860) ---------------------------------------

import struct  # noqa: E402

MS_MX = ["uni-example.mail.protection.outlook.com"]
G_MX = ["aspmx.l.google.com", "alt1.aspmx.l.google.com", "smtp.google.com"]


def _name(host: str) -> bytes:
    return b"".join(bytes([len(x)]) + x.encode() for x in host.split(".")) + b"\0"


def _reply(qid, domain, hosts, *, rcode=0, truncated=False):
    """A DNS answer to an MX question for `domain`: the owner name is a
    pointer to the question, and a host under the domain ends in a pointer
    to it, as resolvers write them."""
    flags = 0x8180 | rcode | (0x0200 if truncated else 0)
    out = struct.pack(">HHHHHH", qid, flags, 1, len(hosts), 0, 0) + _name(domain) + struct.pack(">HH", 15, 1)
    for pref, host in enumerate(hosts, 1):
        if host.endswith("." + domain):
            rdata = b"".join(bytes([len(x)]) + x.encode() for x in host[:-len(domain) - 1].split(".")) + b"\xc0\x0c"
        else:
            rdata = _name(host)
        rdata = struct.pack(">H", pref * 10) + rdata
        out += b"\xc0\x0c" + struct.pack(">HHIH", 15, 1, 300, len(rdata)) + rdata
    return out


def test_the_mx_query_holds_the_domain_and_nothing_else():
    q = A.mx_query("uni.example", 0x1234)
    assert q == struct.pack(">HHHHHH", 0x1234, 0x0100, 1, 0, 0, 0) + b"\x03uni\x07example\x00" + struct.pack(">HH", 15, 1)
    assert A.mx_query("bad name.example", 1) is None and A.mx_query("a" * 64 + ".example", 1) is None


def test_an_mx_answer_parses_with_its_compressed_names():
    got = A.parse_mx(_reply(7, "uni.example", ["mail.uni.example", "backup.example.org"]), 7)
    assert got == ["mail.uni.example", "backup.example.org"]
    assert A.parse_mx(_reply(7, "uni.example", MS_MX), 8) is None, "another query's answer"
    assert A.parse_mx(_reply(7, "uni.example", MS_MX, rcode=3), 7) is None, "no such domain"
    assert A.parse_mx(_reply(7, "uni.example", MS_MX, truncated=True), 7) is None
    assert A.parse_mx(_reply(7, "uni.example", MS_MX)[:40], 7) is None
    assert A.parse_mx(b"", 7) is None and A.parse_mx(b"\xff" * 60, 7) is None


def test_the_kind_an_mx_set_names_is_one_or_none():
    assert A.mx_kind(MS_MX) == "outlook" and A.mx_kind(G_MX) == "gmail"
    assert A.mx_kind(["ASPMX.L.GOOGLE.COM."]) == "gmail"
    assert A.mx_kind(["mx1.filter.example"]) == "", "a mail filter in front"
    assert A.mx_kind(MS_MX + ["mx1.filter.example"]) == "", "one host it does not know"
    assert A.mx_kind(MS_MX + G_MX) == "", "two services"
    assert A.mx_kind([]) == ""
    assert A.mx_kind(["evil.google.com.example"]) == ""
    assert A.mx_kind(["x.mail.protection.outlook.com.example"]) == ""


def test_the_lookup_asks_each_resolver_within_one_limit_and_any_failure_is_empty():
    seen = []

    def query(server, packet, seconds):
        seen.append((server, packet[12:], seconds))
        if server == "10.0.0.1":
            raise OSError("unreachable")
        return _reply(struct.unpack(">H", packet[:2])[0], "uni.example", MS_MX)

    assert A.lookup_mx("uni.example", servers=["10.0.0.1", "10.0.0.2"], query=query) == MS_MX
    assert [s[0] for s in seen] == ["10.0.0.1", "10.0.0.2"] and all(0 < s[2] <= A.MX_TIMEOUT_S for s in seen)
    assert all(s[1] == A.mx_query("uni.example", 0)[12:] for s in seen), "only the domain is asked"
    assert A.lookup_mx("uni.example", servers=[], query=query) == []
    assert A.lookup_mx("uni.example", servers=["10.0.0.1"], query=query) == []
    assert A.lookup_mx("uni.example", servers=["10.0.0.2"], query=lambda s, p, t: b"\x00" * 20) == []
    assert A.lookup_mx("uni.example", servers=["10.0.0.2"], timeout=0, query=query) == []


def test_the_resolvers_come_from_resolv_conf(tmp_path):
    f = tmp_path / "resolv.conf"
    f.write_text("# c\nsearch uni.example\nnameserver 192.0.2.1  # one\nnameserver 192.0.2.1\n"
                 "nameserver 2001:db8::1%eth0\nnameserver 192.0.2.3\n")
    assert A.nameservers(str(f)) == ["192.0.2.1", "2001:db8::1"]
    assert A.nameservers(str(tmp_path / "none")) == []


def test_the_switch_and_the_cache_keep_the_resolver_out_of_a_run(monkeypatch):
    monkeypatch.setattr(A, "lookup_mx", lambda d, **kw: pytest.fail("the resolver was asked"))
    monkeypatch.setenv("EA_SETUP_MX", "off")
    assert not A.mx_enabled() and A.work_kind(WORK) == ("", "")
    monkeypatch.delenv("EA_SETUP_MX")
    assert A.work_kind(HOME_GMAIL) == ("", "") and A.work_kind("robin@localhost") == ("", "")
    assert A.mx_enabled()
    calls = []
    monkeypatch.setattr(A, "lookup_mx", lambda d, **kw: calls.append(d) or MS_MX)
    monkeypatch.setattr(A, "_MX_CACHE", {})
    assert A.work_kind(WORK) == ("outlook", "uni.example") and A.work_kind(WORK)[0] == "outlook"
    assert calls == ["uni.example"], "asked once for the run"


def test_a_work_address_the_mx_names_is_offered_once_and_says_where_it_was_found(tmp_path, monkeypatch):
    ea = _ea(tmp_path, monkeypatch)
    for hosts, kind, other in ((MS_MX, "outlook", "gmail"), (G_MX, "gmail", "outlook")):
        doc = A.found(ea, home=_home(tmp_path), platform="linux", mx=lambda d, h=hosts: h)
        opts = A.options(doc)
        assert [o["value"] for o in opts] == [f"{kind}:{WORK}"]
        assert "the mail records of uni.example name " in opts[0]["where"]
        assert f"add {other}:{WORK} below" in opts[0]["where"] and opts[0]["pickable"]
        assert A.default_picks(ea, mx=lambda d, h=hosts: h) == [f"{kind}:{WORK}"]
        assert "—" not in opts[0]["where"]


@pytest.mark.parametrize("answer", [["mx.filter.example"], MS_MX + G_MX, [], RuntimeError("down")])
def test_an_mx_answer_that_cannot_tell_offers_both_as_before(tmp_path, monkeypatch, answer):
    ea = _ea(tmp_path, monkeypatch)

    def mx(domain):
        if isinstance(answer, Exception):
            raise answer
        return answer
    doc = A.found(ea, home=_home(tmp_path), platform="linux", mx=mx)
    assert [o["value"] for o in A.options(doc)] == [f"outlook:{WORK}", f"gmail:{WORK}"]
    assert all(o["where"] == "your work address" for o in A.options(doc))
    assert A.default_picks(ea, mx=mx) == [f"outlook:{WORK}"]


def test_a_sign_in_or_a_webmail_domain_wins_over_the_mx(tmp_path, monkeypatch):
    ea = _ea(tmp_path, monkeypatch)
    cache = ea / "auth" / "msal_token_cache.json"
    cache.write_text(json.dumps({"Account": {"k": {"username": WORK}}}))
    cache.chmod(0o600)
    doc = A.found(ea, home=_home(tmp_path), platform="linux", mx=lambda d: G_MX)
    assert [o["value"] for o in A.options(doc)] == [f"outlook:{WORK}"], "the Microsoft sign-in names it"
    cache.unlink()
    (ea / "config" / "user-profile.json").write_text(json.dumps({"email": "robin.vale@gmail.com"}))
    doc = A.found(ea, home=_home(tmp_path), platform="linux", mx=lambda d: pytest.fail("webmail is classified"))
    assert [o["value"] for o in A.options(doc)] == ["gmail:robin.vale@gmail.com"]


# -- the permission macOS asks for (#861) -------------------------------------

@pytest.fixture(autouse=True)
def _mac_not_asked(monkeypatch):
    """Whether this run let macOS ask is a module flag: each test starts with
    it off. No test puts the app on the Mac it runs on or speaks to it."""
    monkeypatch.setattr(A, "MAC_ASKED", False)
    monkeypatch.setattr(user_init, "install_mac_app", lambda: None)
    monkeypatch.setattr(na, "helper_for_services", lambda timeout=None: pytest.fail("the app was asked"))


def test_the_app_macos_names_is_the_one_setup_runs_in():
    assert A.mac_app({"TERM_PROGRAM": "Apple_Terminal"}) == "Terminal"
    assert A.mac_app({"TERM_PROGRAM": "iTerm.app"}) == "iTerm"
    assert A.mac_app({"TERM_PROGRAM": "unknown-app"}) == "" and A.mac_app({}) == ""


def test_the_person_is_told_which_app_and_why_before_macos_asks():
    text = A.mac_before({"TERM_PROGRAM": "iTerm.app"})
    assert text.startswith("macOS will ask whether iTerm may control Mail and read your calendars.")
    assert "because setup runs in it" in text and "A yes stays with iTerm" in text
    assert "until you remove it" in text and "—" not in text
    generic = A.mac_before({})
    assert "the app you run setup in (usually Terminal)" in generic and "None" not in generic


def test_the_removal_names_the_two_entries_of_that_app():
    text = A.mac_removal({"TERM_PROGRAM": "Apple_Terminal"})
    assert "System Settings, Privacy & Security" in text
    assert "Under Automation, switch Mail off for Terminal" in text
    assert "Under Calendars, switch Terminal off" in text
    assert "the app you ran setup in" in A.mac_removal({})


def test_the_before_text_shows_only_where_macos_can_still_ask(tmp_path, monkeypatch):
    ea = _ea(tmp_path, monkeypatch)
    ask = lambda opts, timeout: (0, json.dumps({"mail": {"state": "not asked yet", "accounts": []},  # noqa: E731
                                                "calendar": {"state": "not asked yet", "sources": []}}), "")
    doc = A.found(ea, home=_home(tmp_path), platform="darwin", mac_run=ask)
    assert doc["mac"]["can_ask"] and doc["mac"]["before"] == A.mac_before() and "removal" not in doc["mac"]
    assert A.mac_before() in A.render(doc, ["outlook:x"])
    done = lambda opts, timeout: (0, json.dumps({"mail": {"state": "allowed", "accounts": []},  # noqa: E731
                                                 "calendar": {"state": "allowed", "sources": []}}), "")
    doc = A.found(ea, home=_home(tmp_path), platform="darwin", mac_run=done)
    assert "before" not in doc["mac"] and "removal" not in doc["mac"]


def test_the_page_offer_carries_the_before_text_only_when_it_can_ask():
    doc = {"rows": [], "mac": {"say": "Mail's accounts were not read: macOS asks you first.",
                               "can_ask": True, "before": "macOS will ask whether X may."}}
    assert Q.account_offer({"found_accounts": doc})["mac"]["before"] == "macOS will ask whether X may."
    doc["mac"]["can_ask"] = False
    assert Q.account_offer({"found_accounts": doc})["mac"]["before"] == ""
    assert "q.mac.before" in (INSTALL / "setup_web" / "setup.js").read_text()


def test_after_macos_was_asked_the_list_and_the_last_steps_say_where_to_remove_it(tmp_path, monkeypatch):
    ea = _ea(tmp_path, monkeypatch)
    allowed = lambda opts, timeout: (0, json.dumps({"mail": {"state": "allowed", "accounts": []},  # noqa: E731
                                                    "calendar": {"state": "allowed", "sources": []}}), "")
    ctx = {"profile": "assistant", "chat": "web"}
    assert "mac-permission" not in [s["id"] for s in O.page_steps(ctx, "darwin")]
    doc = A.found(ea, home=_home(tmp_path), platform="darwin", ask_mac=True, mac_run=allowed)
    assert doc["mac"]["removal"] == A.mac_removal() and A.MAC_ASKED
    assert A.mac_removal() in A.render(doc, ["outlook:x"])
    step = next(s for s in O.page_steps(ctx, "darwin") if s["id"] == "mac-permission")
    assert step["text"] == A.mac_removal() and step["commands"] == [] and not step["owner"]
    assert A.mac_removal() in " ".join(O.render_page(O.page_steps(ctx, "darwin")).split())
    assert "mac-permission" not in [s["id"] for s in O.page_steps(ctx, "linux")]
    assert "—" not in step["title"] + step["why"] + step["text"]
