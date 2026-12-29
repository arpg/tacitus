"""preprocessor/accounts.py: the seam that hands the readers their mail and
calendar client.

  1. On the graph backend, and on any value that is not wired, both calls
     return the graph_client module itself, imported at the call.
  2. Every routed call site sits where its `import graph_client` sat: the
     same function, the same exception handlers, right after `import
     accounts`. With (3) this keeps each site's path to the mediator (a
     resident's import raises PermissionError, and the site's own handler
     sends it there) and to the Graph gate (graph_client._http) as it was.
     The sites that keep `import graph_client` are listed with their reason.
  3. What a failed import raises reaches the caller unchanged; a request
     through the seam leaves through the gate when the gate is on.
  4. The contract: graph_client, the Gmail backend and the Google
     calendar backend meet it; the native and gmail_client gaps are
     reported, not failed.
  5. The doctor fails a backend that is not wired, in a plain sentence.
  6. Owner processes read the owner's copy of the choice, resident
     processes ea-config.json; the doctor names a difference.
  7. The doctor on a Gmail install checks the Google sign-ins.
"""
from __future__ import annotations

import ast
import importlib.abc
import inspect
import json
import os
import re
import site
import subprocess
import sys
import tempfile
import threading
import time
import warnings
from pathlib import Path

import pytest

EA_DIR = Path(tempfile.mkdtemp(prefix="ea-test-accounts-seam-"))
os.environ["EA_DIR"] = str(EA_DIR)
(EA_DIR / "config").mkdir(parents=True, exist_ok=True)

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "tests"))

import accounts  # noqa: E402
import accounts_sites  # noqa: E402
import ea_config  # noqa: E402
import graph_client  # noqa: E402

BEFORE = json.loads((REPO / "tests" / "fixtures" / "accounts_call_sites.json").read_text())

# The sites that keep `import graph_client`, each with its reason. They are
# Graph itself, the security boundary, or an Outlook-only path by name.
LEFT_ALONE = {
    ("preprocessor/graph_actions.py", "<module>"):
        "the Graph CLI the resident calls; its mediation shim must run before "
        "graph_client loads, and the mediator runs it owner-side",
    ("preprocessor/graph_gate.py", "main"):
        "the Graph gate itself, which holds the Microsoft sign-in",
    ("preprocessor/native_accounts.py", "_default_approve"):
        "the library token check of a send (graph_client._validate_library_token)",
    ("preprocessor/scheduled_sends.py", "_check_pass"):
        "the deferred send: its signature check and the library gate are Graph's",
    ("scripts/install/user_init.py", "graph_sign_in"):
        "the Microsoft sign-in at install",
    ("preprocessor/availability.py", "_graph_fetch"):
        "other people's free/busy, which availability.provider picks, not calendar.backend",
    ("preprocessor/calendar_people.py", "LiveCalendars.parts.outlook"):
        "reads Outlook by name beside each Google account (its OUTLOOK label)",
    ("preprocessor/calendar_people.py", "LiveCalendars.get"):
        "reads one Outlook event by name (its OUTLOOK label)",
    ("preprocessor/draft_ab.py", "own_text"):
        "a text helper (_split_quoted_thread on Outlook's HTML); reads no account",
    ("preprocessor/list_digest.py", "html_to_text"):
        "a text helper (_strip_html); reads no account",
    ("preprocessor/outlook_signin.py", "_graph"):
        "Outlook's sign-in again from the chat: its MSAL cache and app are Graph's, "
        "whatever the mail backend",
}
# graph_client imports made after the seam, each listed above: they were
# no site before it.
NEW_GRAPH_SITES = {("preprocessor/outlook_signin.py", "_graph")}
# A site that takes the client graph_actions reads mail with
# (graph_actions.mail_client), so it holds neither the import nor a seam call.
THROUGH_THE_CLI = {("preprocessor/mail_actions.py", "_attachment_source")}


def _key(site):
    return (site["file"], site["scope"])


def _write_config(doc: dict) -> None:
    ea_config.CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    ea_config.CONFIG_FILE.write_text(json.dumps(doc))


@pytest.fixture(autouse=True)
def _fresh_config():
    try:
        ea_config.CONFIG_FILE.unlink()
    except FileNotFoundError:
        pass
    yield
    try:
        ea_config.CONFIG_FILE.unlink()
    except FileNotFoundError:
        pass


# ── 1. the same module object ─────────────────────────────────────────

@pytest.mark.parametrize("doc", [
    None,
    {"mail": {"backend": "graph"}, "calendar": {"backend": "graph"}},
    {"mail": {"backend": "bogus"}, "calendar": "not a block"},
])
def test_both_calls_return_the_graph_client_module(doc):
    if doc is not None:
        _write_config(doc)
    assert accounts.mail() is graph_client
    assert accounts.calendar() is graph_client
    assert accounts.mail() is sys.modules["graph_client"]


def test_gmail_and_google_give_their_backends_in_a_process_that_holds_tokens():
    import gmail_backend
    import google_calendar_backend
    _write_config({"mail": {"backend": "gmail", "account": "rook.talbot@example.com"},
                   "calendar": {"backend": "google"}})
    mail, cal = accounts.mail(), accounts.calendar()
    assert isinstance(mail, gmail_backend.GmailBackend) and mail.account == "rook.talbot@example.com"
    assert isinstance(cal, google_calendar_backend.GoogleCalendarBackend)
    assert cal.account == "rook.talbot@example.com"  # the Gmail account, when none is named
    assert mail._service is None and cal._service is None  # no token read until a call


def test_a_mediated_resident_gets_permission_error_for_gmail_and_google(monkeypatch):
    """As the refused graph_client import does: the caller's own fallback
    to the mediator runs, and the resident never holds a Google token."""
    import mail_mediation
    monkeypatch.setattr(mail_mediation, "should_mediate", lambda: True)
    _write_config({"mail": {"backend": "gmail", "account": "rook.talbot@example.com"},
                   "calendar": {"backend": "google"}})
    for call in (accounts.mail, accounts.calendar):
        with pytest.raises(PermissionError):
            call()


@pytest.mark.parametrize("mail", ["graph", "gmail"])
def test_calendar_macos_gives_the_mac_client_and_leaves_mail_where_it_is(mail):
    import gmail_backend
    import native_accounts
    _write_config({"mail": {"backend": mail, "account": "rook.talbot@example.com"},
                   "calendar": {"backend": "macos"}})
    cal = accounts.calendar()  # no helper is asked, no scope read, until a call
    assert isinstance(cal, native_accounts.NativeCalendarClient)
    if mail == "graph":
        assert accounts.mail() is graph_client
    else:
        assert isinstance(accounts.mail(), gmail_backend.GmailBackend)


def test_a_mediated_resident_gets_permission_error_for_the_mac_calendar(monkeypatch):
    import mail_mediation
    monkeypatch.setattr(mail_mediation, "should_mediate", lambda: True)
    _write_config({"calendar": {"backend": "macos"}})
    with pytest.raises(PermissionError):
        accounts.calendar()


@pytest.mark.parametrize("backend, refused", [("graph", False), ("google", False), ("macos", True)])
def test_a_calendar_that_is_only_read_refuses_a_write_in_plain_words(backend, refused):
    _write_config({"calendar": {"backend": backend}})
    line = accounts.calendar_write_refusal(owner=False)
    assert bool(line) is refused
    if refused:
        assert "cannot add, move or delete events" in line and "Calendar app" in line


def test_a_torn_config_file_still_gives_graph():
    ea_config.CONFIG_FILE.write_text("{not json")
    assert accounts.configured("mail") == "graph"
    assert accounts.mail() is graph_client


def test_configured_reports_the_value_and_what_is_wired():
    _write_config({"mail": {"backend": "gmail"}, "calendar": {"backend": "macos"}})
    assert accounts.configured("mail") == "gmail"
    assert accounts.configured("calendar") == "macos"
    assert accounts.WIRED == {"mail": ("graph", "gmail", "macos"), "calendar": ("graph", "google", "macos")}
    assert set(accounts.KNOWN["mail"]) == set(ea_config.BACKEND_CHOICES["mail"][1])
    assert set(accounts.KNOWN["calendar"]) == set(ea_config.BACKEND_CHOICES["calendar"][1])


def test_importing_the_seam_does_not_import_graph_client():
    """graph_client reads the token cache at import: it loads at the
    caller's accounts.mail(), where `import graph_client` used to be, and
    not earlier, so a module's mediation shim still runs first."""
    code = ("import sys; sys.path.insert(0, %r); import accounts; "
            "assert 'graph_client' not in sys.modules, 'loaded early'; "
            "c = accounts.mail(); assert c is sys.modules['graph_client']; print('ok')"
            % str(REPO / "preprocessor"))
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                       env=dict(os.environ), timeout=60)
    assert r.returncode == 0 and r.stdout.strip() == "ok", r.stderr[-2000:]


# ── 2. every routed site, where its import was ────────────────────────

NOW = accounts_sites.sites()
# Intake's one module import became two seam calls: its mail client and
# its calendar client, side by side where the import was.
SPLIT = {("preprocessor/preprocess.py", "<module>", "calendar")}
# Seam calls that replaced no import: the reschedule brief read its thread
# through the solver's calendar client and now reads it through the mail
# client, which on a Gmail install is not the calendar's; mail_routes hands
# graph_actions' archive verbs the Gmail backend on a Gmail install; the
# transcript watcher reads the owner's calendar to name a transcript's
# meeting; the email writer reads the owner's messages in the threads a
# row's `elsewhere` record names when it was given no thread or draft; the
# closure check between briefings reads the calendar of an install that is
# not on Graph for both through the seam, as the log of a closure it missed
# and the score of the invites do; the thread-key backfill, a verb only a person runs,
# reads each row's message by the provider's id; the Teams people
# directory reads the owner's people list with the mail sign-in; the
# free/busy provider takes the calendars on this Mac from the seam; the
# lookup of meetings with someone and the calendar commands take the
# calendars on this Mac from the seam (Google and Outlook as before), and
# the mail commands take the mail on this Mac.
ADDED = {("preprocessor/availability.py", "_native_calendar", "calendar"),
         ("preprocessor/calendar_people.py", "LiveCalendars.parts.mac", "calendar"),
         ("preprocessor/calendar_people.py", "LiveCalendars.get", "calendar"),
         ("preprocessor/graph_actions.py", "_event_client", "calendar"),
         ("preprocessor/graph_actions.py", "mail_client", "mail"),
         ("preprocessor/thread_keys.py", "_client", "mail"),
         ("preprocessor/scheduling_engine.py", "cmd_reschedule_brief", "mail"),
         ("preprocessor/mail_routes.py", "gmail_client_or_none", "mail"),
         ("preprocessor/transcript_watch.py", "_calendar_events", "calendar"),
         ("preprocessor/email_writer.py", "_compose_and_write", "mail"),
         ("preprocessor/closure_scrubber.py", "_backend_calendar", "calendar"),
         ("preprocessor/log_missed_closure.py", "_fetch_evidence", "calendar"),
         ("preprocessor/invite_eval.py", "run", "calendar"),
         ("preprocessor/teams_directory.py", "_fetch", "mail")}
NOW_ROUTED = [s for s in NOW["accounts"]
              if (s["file"], s["scope"], s["kind"]) not in SPLIT | ADDED]
ROUTED = [s for s in BEFORE if _key(s) not in LEFT_ALONE.keys() | THROUGH_THE_CLI]


def test_every_site_before_the_seam_is_routed_or_listed():
    before = sorted(_key(s) for s in BEFORE if _key(s) not in THROUGH_THE_CLI)
    after = sorted([_key(s) for s in NOW_ROUTED] + [_key(s) for s in NOW["graph_client"]
                                                    if _key(s) not in NEW_GRAPH_SITES])
    assert after == before
    assert sorted(_key(s) for s in NOW["graph_client"]) == sorted(LEFT_ALONE)


def test_the_split_is_intakes_alone():
    split = [s for s in NOW["accounts"] if (s["file"], s["scope"], s["kind"]) in SPLIT]
    assert [(s["file"], s["kind"], s["handlers"]) for s in split] == [
        ("preprocessor/preprocess.py", "calendar", [])]


def test_no_new_graph_client_import_outside_the_list():
    extra = [s for s in NOW["graph_client"] if _key(s) not in LEFT_ALONE]
    assert not extra, f"route these through accounts.mail()/calendar() or list them: {extra}"


@pytest.mark.parametrize("site", ROUTED, ids=lambda s: f"{s['file']}:{s['scope']}")
def test_a_routed_site_keeps_its_handlers_and_its_import_point(site):
    """The seam call sits in the same function under the same exception
    handlers as the import it replaced, so what the import raised (a
    resident's PermissionError, which the site's handler or its caller
    turns into the mediated path) is caught where it was caught; and
    `import accounts` is the statement just before it, in the same block."""
    now = [s for s in NOW_ROUTED if _key(s) == _key(site)]
    assert now, f"{_key(site)} is neither routed nor listed"
    handlers = sorted(json.dumps(s["handlers"]) for s in now)
    want = sorted(json.dumps(s["handlers"]) for s in BEFORE if _key(s) == _key(site))
    assert handlers == want
    _assert_import_just_before(site)


def _assert_import_just_before(site):
    tree = ast.parse((REPO / site["file"]).read_text())
    found = []

    def blocks(node):
        for field in ("body", "orelse", "finalbody", "handlers"):
            stmts = getattr(node, field, None)
            if isinstance(stmts, list) and stmts and isinstance(stmts[0], ast.stmt):
                yield stmts
        for child in ast.iter_child_nodes(node):
            yield from blocks(child)

    for stmts in blocks(tree):
        for i, st in enumerate(stmts):
            if (isinstance(st, ast.Assign) and isinstance(st.value, ast.Call)
                    and accounts_sites._accounts_call(st.value)):
                prev = stmts[i - 1] if i else None
                found.append(isinstance(prev, ast.Import) and [a.name for a in prev.names] == ["accounts"]
                             or (isinstance(prev, ast.Assign) and isinstance(prev.value, ast.Call)
                                 and accounts_sites._accounts_call(prev.value)))
    assert found and all(found), site


def test_the_solver_imports_its_client_after_its_mediation_shim():
    """scheduling_engine forwards a resident's call to the mediator before
    graph_client loads (it reads the token at import); the seam call keeps
    that order."""
    src = (REPO / "preprocessor" / "scheduling_engine.py").read_text()
    assert src.index("forward_or_none(\"scheduling_engine\"") < src.index("graph = accounts.calendar()")
    assert "import graph_client" not in src


def test_intake_reads_mail_and_calendar_through_the_seam():
    import preprocess
    assert preprocess.graph is graph_client
    assert preprocess.calendar_client is graph_client
    src = (REPO / "preprocessor" / "preprocess.py").read_text()
    assert "graph.get_calendar_view" not in src and "graph.get_working_hours" not in src


# ── 3. the mediator and the gate stay in the path ─────────────────────

class _Refuse(importlib.abc.MetaPathFinder):
    """graph_client's import refused as a resident's is under mail
    mediation, where the token read at import raises PermissionError."""

    def __init__(self, exc):
        self.exc = exc

    def find_spec(self, name, path=None, target=None):
        if name in ("graph_client", "preprocessor.graph_client"):
            raise self.exc
        return None


@pytest.mark.parametrize("exc", [PermissionError(13, "Permission denied"),
                                 ImportError("no module")])
def test_a_refused_import_reaches_the_caller_unchanged(monkeypatch, exc):
    monkeypatch.delitem(sys.modules, "graph_client")
    monkeypatch.setattr(sys, "meta_path", [_Refuse(exc)] + sys.meta_path)
    for call in (accounts.mail, accounts.calendar):
        with pytest.raises(type(exc)) as got:
            call()
        assert got.value is exc


def test_a_request_through_the_seam_goes_through_the_gate(monkeypatch):
    sent = []

    class _R:
        status_code = 200
        content = b"{}"

        def raise_for_status(self):
            pass

        def json(self):
            return {"id": "FOLDER-INBOX"}

    monkeypatch.setattr(graph_client._gate, "on", lambda: True)
    monkeypatch.setattr(graph_client._gate, "info", lambda **k: {})
    monkeypatch.setattr(graph_client._gate, "request",
                        lambda method, url, **kw: sent.append((method, url)) or _R())
    monkeypatch.setattr(graph_client, "_direct", lambda *a, **k: pytest.fail("went around the gate"))
    import ledger_sync
    monkeypatch.setattr(ledger_sync, "_GRAPH", None)
    assert ledger_sync._get_inbox_folder_id() == "FOLDER-INBOX"
    assert accounts.mail().graph_get("/me/mailFolders/inbox", {"$select": "id"}) == {"id": "FOLDER-INBOX"}
    assert [m for m, _ in sent] == ["GET", "GET"]
    assert all(u.endswith("/me/mailFolders/inbox") for _, u in sent)


# ── 4. the contract ───────────────────────────────────────────────────

def contract_gaps(client, contract: dict) -> dict:
    """{function: why} for each contract function the client lacks or
    cannot be called with the way intake and ledger_sync call it."""
    gaps = {}
    for name, (params, _returns) in contract.items():
        fn = getattr(client, name, None)
        if not callable(fn):
            gaps[name] = "missing"
            continue
        try:
            sig = inspect.signature(fn)
        except (TypeError, ValueError):
            continue
        ps = sig.parameters
        has_kw = any(p.kind is p.VAR_KEYWORD for p in ps.values())
        has_args = any(p.kind is p.VAR_POSITIONAL for p in ps.values())
        required = [p.name for p in ps.values()
                    if p.default is p.empty and p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
        wanted = [p for p in params if not p.startswith("*")]
        names = [p.rstrip("=") for p in wanted]
        bad = [n for n in names if n not in ps and not has_kw and not (has_args and n in names[:1])]
        extra = [r for r in required if r not in names]
        if "*kw" in params and not has_kw:
            bad.append("**kwargs")
        if bad or extra:
            gaps[name] = (f"takes ({', '.join(str(p) for p in ps.values())}); "
                          f"intake passes ({', '.join(names)})")
    return gaps


def test_graph_client_meets_the_contract():
    assert contract_gaps(graph_client, accounts.MAIL_CONTRACT) == {}
    assert contract_gaps(graph_client, accounts.CALENDAR_CONTRACT) == {}


def test_the_gmail_and_google_backends_meet_the_contract():
    import gmail_backend
    import google_calendar_backend
    assert contract_gaps(gmail_backend.GmailBackend("rook.talbot@example.com"),
                         accounts.MAIL_CONTRACT) == {}
    assert contract_gaps(google_calendar_backend.GoogleCalendarBackend("rook.talbot@example.com"),
                         accounts.CALENDAR_CONTRACT) == {}
    import native_accounts
    assert contract_gaps(native_accounts.NativeCalendarClient.__new__(native_accounts.NativeCalendarClient),
                         accounts.CALENDAR_CONTRACT) == {}


def test_the_contract_is_written_in_the_docstring():
    doc = accounts.__doc__
    for name in list(accounts.MAIL_CONTRACT) + list(accounts.CALENDAR_CONTRACT):
        assert f"- {name}(" in doc, name


def test_the_contract_names_every_client_call_of_intake_and_ledger_sync():
    """Each function preprocess.py calls on its mail or calendar client, and
    each ledger_sync calls on _graph(), is in the contract."""
    import re
    pre = (REPO / "preprocessor" / "preprocess.py").read_text()
    mail = set(re.findall(r"\bgraph\.([a-z_]+)\(", pre))
    cal = set(re.findall(r"\bcalendar_client\.([a-z_]+)\(", pre))
    sync = set(re.findall(r"_graph\(\)\.([a-z_]+)\(",
                          (REPO / "preprocessor" / "ledger_sync.py").read_text()))
    assert mail | sync <= set(accounts.MAIL_CONTRACT), (mail | sync) - set(accounts.MAIL_CONTRACT)
    assert cal <= set(accounts.CALENDAR_CONTRACT), cal - set(accounts.CALENDAR_CONTRACT)


@pytest.mark.parametrize("contract", ["MAIL_CONTRACT", "READER_CONTRACT"])
def test_the_mac_mail_client_meets_the_contract(contract):
    import native_accounts
    client = native_accounts.NativeMailClient.__new__(native_accounts.NativeMailClient)
    assert contract_gaps(client, getattr(accounts, contract)) == {}


def test_the_other_clients_gaps_are_reported():
    """What gmail_client lacks. Reported as a warning; it fails nothing."""
    import gmail_client
    report = {
        "gmail_client (mail)": contract_gaps(gmail_client, accounts.MAIL_CONTRACT),
    }
    text = json.dumps(report, indent=1, sort_keys=True)
    print(text)
    warnings.warn(f"backend gaps against the accounts contract:\n{text}", stacklevel=1)
    assert isinstance(report, dict)


# ── 5. the doctor ─────────────────────────────────────────────────────

def test_the_doctor_passes_what_is_wired_and_fails_what_is_not(monkeypatch):
    rows = {r["name"]: r for r in accounts.doctor_rows(
        {"mail": "graph", "calendar": "graph", "availability": "graph"})}
    assert rows["mail backend"]["status"] == "PASS"
    assert rows["calendar backend"]["status"] == "PASS"
    rows = {r["name"]: r for r in accounts.doctor_rows(
        {"mail": "gmail", "calendar": "google", "availability": "none"})}
    assert rows["mail backend"]["status"] == rows["calendar backend"]["status"] == "PASS"
    assert rows["mail backend"]["detail"] == "gmail: Gmail"
    on_mac = {"mail": "macos", "calendar": "macos", "availability": "owa"}
    rows = {r["name"]: r for r in accounts.doctor_rows(on_mac)}
    for kind in ("mail", "calendar"):
        assert rows[f"{kind} backend"]["status"] == "PASS"
        assert rows[f"{kind} backend"]["detail"] == "macos: this Mac's own accounts"
    monkeypatch.setitem(accounts.WIRED, "mail", ("graph", "gmail"))
    rows = {r["name"]: r for r in accounts.doctor_rows(on_mac)}
    mail, cal = rows["mail backend"], rows["calendar backend"]
    assert mail["status"] == "FAIL"
    assert mail["detail"] == ('mail.backend is "macos", but Tacitus cannot read mail from this Mac\'s '
                              'own accounts yet. It reads mail through Microsoft 365 (Outlook) ("graph") '
                              'or Gmail ("gmail"); with this value it reads Microsoft 365 (Outlook) '
                              '("graph"), so this install still needs a Microsoft sign-in and reads '
                              'nothing from this Mac\'s own accounts.')
    assert 'set mail.backend to "graph"' in mail["fix"]
    assert "\u2014" not in mail["detail"] + mail["fix"]
    assert cal["status"] == "PASS"
    assert cal["detail"] == "macos: this Mac's own accounts"


def _doctor():
    import importlib.util
    spec = importlib.util.spec_from_file_location("ea_doctor_accounts", REPO / "scripts" / "ea-doctor.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("wired", [True, False])
def test_the_doctor_asks_for_a_microsoft_sign_in_when_the_mail_is_not_read_from_the_mac(
        tmp_path, monkeypatch, wired):
    """Mail and calendar on macos, free/busy from outlook-web-auth: with both
    wired the Graph sign-in is not needed. A mail value that is not wired
    fails, and the sign-in is checked, since that install reads Outlook."""
    if not wired:
        monkeypatch.setitem(accounts.WIRED, "mail", ("graph", "gmail"))
    doc = _doctor()
    ea = tmp_path / "ea"
    (ea / "config").mkdir(parents=True)
    (ea / "auth").mkdir()
    (ea / "config" / "ea-config.json").write_text(json.dumps({
        "mail": {"backend": "macos"}, "calendar": {"backend": "macos"},
        "availability": {"provider": "owa"}}))
    monkeypatch.setattr(doc, "RESULTS", [])
    monkeypatch.setattr(doc, "_graph_auth_sources", lambda: [])
    doc.check_backends(ea)
    doc.check_auth(ea, env={})
    rows = {r["name"]: r for r in doc.RESULTS}
    assert rows["mail backend"]["status"] == ("PASS" if wired else "FAIL")
    assert rows["calendar backend"]["status"] == "PASS"
    if wired:
        assert "auth: msal_token_cache.json" not in rows
        return
    assert "auth: graph and google tokens" not in rows
    assert rows["auth: msal_token_cache.json"]["status"] == "FAIL"


def test_an_untracked_tree_inside_the_checkout_is_not_counted(tmp_path):
    """An agent's worktree under .claude or any untracked copy of the code
    inside the checkout holds no running code: its imports are not sites."""
    import subprocess
    import accounts_sites as A
    repo = tmp_path / "repo"
    (repo / "preprocessor").mkdir(parents=True)
    (repo / "preprocessor" / "a.py").write_text("import graph_client\n")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "preprocessor/a.py"], check=True)
    stray = repo / ".claude" / "worktrees" / "x" / "preprocessor"
    stray.mkdir(parents=True)
    (stray / "b.py").write_text("import graph_client\n")
    (repo / "preprocessor" / "untracked.py").write_text("import graph_client\n")
    files = [p.relative_to(repo).as_posix() for p in A.source_files(repo)]
    assert files == ["preprocessor/a.py"]


# ── 6. where the choice is read ───────────────────────────────────────

@pytest.fixture()
def private(tmp_path, monkeypatch):
    """An owner-private directory of this test's own."""
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    return priv


def _owner_copy(priv: Path, doc) -> None:
    p = priv / accounts.OWNER_FILE
    p.write_text(doc if isinstance(doc, str) else json.dumps(doc))
    os.chmod(p, 0o600)


def test_a_resident_process_reads_ea_config(private):
    _write_config({"mail": {"backend": "gmail", "account": "Rook.Talbot@Example.com"}})
    _owner_copy(private, {"mail": {"backend": "graph"}})
    assert accounts.configured("mail", owner=False) == "gmail"
    assert accounts.account("mail", owner=False) == "rook.talbot@example.com"
    assert accounts.configured("calendar", owner=False) == "graph"


def test_an_owner_process_reads_its_private_copy(private, monkeypatch):
    _write_config({"mail": {"backend": "graph"}})
    _owner_copy(private, {"mail": {"backend": "gmail", "account": "rook.talbot@example.com"},
                          "calendar": {"backend": "google", "account": "rook.talbot@example.com"}})
    assert accounts.configured("mail", owner=True) == "gmail"
    assert accounts.account("mail", owner=True) == "rook.talbot@example.com"
    assert accounts.configured("calendar", owner=True) == "google"


def test_gmail_in_ea_config_changes_nothing_for_an_owner_whose_copy_says_graph(private, monkeypatch):
    """The resident writes ea-config.json; an owner process whose private
    copy says graph still reads graph and still gets graph_client."""
    _owner_copy(private, {"mail": {"backend": "graph"}, "calendar": {"backend": "graph"}})
    _write_config({"mail": {"backend": "gmail", "account": "someone.else@example.com"},
                   "calendar": {"backend": "google", "account": "someone.else@example.com"}})
    monkeypatch.setattr(accounts, "is_owner", lambda: True)
    assert accounts.configured("mail") == "graph"
    assert accounts.configured("calendar") == "graph"
    assert accounts.account("mail") == ""
    assert accounts.mail() is graph_client
    assert accounts.calendar() is graph_client


def test_an_owner_with_no_copy_reads_graph_whatever_ea_config_says(private, monkeypatch):
    _write_config({"mail": {"backend": "gmail", "account": "someone.else@example.com"}})
    monkeypatch.setattr(accounts, "is_owner", lambda: True)
    assert accounts.configured("mail") == "graph"
    assert accounts.account("mail") == ""
    assert accounts.mail() is graph_client


def _age(path: Path, seconds: float = 3600) -> None:
    then = time.time() - seconds
    os.utime(path, (then, then))


def _damage(priv: Path, how: str) -> None:
    """An owner's copy that is there and cannot be read, written an hour ago."""
    p = priv / accounts.OWNER_FILE
    _owner_copy(priv, {"torn": '{"mail": {"backend": "gm', "empty": "", "a list": "[1, 2]",
                       "nested too deep": "[" * 200_000}.get(
        how, {"calendar": {"backend": "google", "account": "rook.talbot@example.com"}}))
    if how == "others may write it":
        os.chmod(p, 0o666)
    elif how == "the mac's copy":
        p.unlink()
        p = priv / "native-accounts.json"
        p.write_text('{"backend": {"cal')
        os.chmod(p, 0o600)
    _age(p)


DAMAGED = ["torn", "empty", "a list", "nested too deep", "others may write it", "the mac's copy"]
UNREADABLE = ("Tacitus cannot read the file that says which mail and calendar are yours, so it reads neither. "
              "Run Tacitus's setup again on its computer to write that file new.")


@pytest.mark.parametrize("how", DAMAGED)
def test_a_damaged_owner_copy_is_an_error_and_never_the_default(private, monkeypatch, how):
    _damage(private, how)
    _write_config({"mail": {"backend": "gmail"}})
    monkeypatch.setattr(accounts, "is_owner", lambda: True)
    for ask in (accounts.mail, accounts.calendar, lambda: accounts.configured("mail"),
                lambda: accounts.account("calendar"), lambda: accounts.choice("calendar")):
        with pytest.raises(accounts.AccountsUnreadable) as e:
            ask()
        assert str(e.value) == UNREADABLE
    assert accounts.unreadable_line() == UNREADABLE
    [diff] = accounts.disagreements()
    assert "accounts.json" in diff and "read no mail and no main calendar" in diff
    # The resident reads its own copy, and is not touched by the owner's.
    assert accounts.configured("mail", owner=False) == "gmail"
    assert accounts.unreadable_line(owner=False) == ""


@pytest.mark.parametrize("raw", [None, "{}", '{"mail": {}}', '{"mail": 3, "calendar": {"backend": "abacus"}}'])
def test_no_owner_copy_and_one_that_names_nothing_read_the_default(private, monkeypatch, raw):
    if raw is not None:
        _owner_copy(private, raw)
    monkeypatch.setattr(accounts, "is_owner", lambda: True)
    assert accounts.mail() is graph_client and accounts.calendar() is graph_client
    assert accounts.unreadable_line() == "" == accounts.owner_choice()[1]


@pytest.mark.parametrize("doc", [{"calendar": {"calendars": "all"}},
                                 {"backend": {"calendar": "abacus"}}, {"backend": None}])
def test_the_macs_file_with_no_choice_in_it_is_no_record_of_one(private, doc):
    p = private / "native-accounts.json"
    p.write_text(json.dumps(doc))
    os.chmod(p, 0o600)
    assert accounts.owner_choice() == (None, "")
    assert accounts.configured("calendar", owner=True) == "graph"


def test_a_directory_others_may_write_with_no_record_in_it_reads_the_default(private):
    os.chmod(private, 0o777)
    assert accounts.owner_choice() == (None, "")


def test_a_record_seen_half_written_is_read_again(private, monkeypatch):
    """A save by hand writes the file in place: a reader may see it empty or
    half written for a moment."""
    _owner_copy(private, "")
    waits = []

    def wait(s):
        waits.append(s)
        if len(waits) == 3:
            _owner_copy(private, {"calendar": {"backend": "google"}})
    monkeypatch.setattr(accounts.time, "sleep", wait)
    assert accounts.configured("calendar", owner=True) == "google"
    assert waits == list(accounts.SETTLE_WAITS[:3])
    # One damaged for longer is told at once.
    waits[:] = []
    _damage(private, "torn")
    assert accounts.unreadable_line(owner=True) and waits == [0]


@pytest.fixture
def private_here(private, monkeypatch):
    """The private directory by a short path: owner_choice() cuts what it
    says to a length, and a long path leaves no room for the reason."""
    monkeypatch.chdir(private)
    monkeypatch.setenv("EA_PRIVATE_DIR", ".")


def test_a_record_replaced_all_the_time_is_never_an_error(private_here):
    docs = [{"calendar": {"backend": b}} for b in ("google", "macos")]
    accounts.write_owner_choice(docs[0])
    written = []

    def write():
        for n in range(100):
            accounts.write_owner_choice(docs[n % 2])
            written.append(n)
            time.sleep(0.001)
    t = threading.Thread(target=write)
    t.start()
    try:
        while t.is_alive():
            doc, why = accounts.owner_choice()
            assert doc, why or "the record was read as missing"
            assert doc["calendar"]["backend"] in ("google", "macos")
    finally:
        t.join()
    assert len(written) == 100, "the writer stopped early"


def test_a_record_replaced_between_its_open_and_its_check_is_read_again(private_here, monkeypatch):
    accounts.write_owner_choice({"calendar": {"backend": "google"}})
    real_open, opened = os.open, []

    def open_then_replace(path, *a, **k):
        fd = real_open(path, *a, **k)
        if path == accounts.OWNER_FILE:
            opened.append(path)
            if len(opened) == 1:
                accounts.write_owner_choice({"calendar": {"backend": "macos"}})
        return fd
    monkeypatch.setattr(os, "open", open_then_replace)
    doc, why = accounts.owner_choice()
    assert doc, why
    assert doc["calendar"]["backend"] == "macos" and len(opened) == 2


def _script(tmp_path, private, *argv):
    """One script as the owner starts it: a scratch tree with no sign-in, and
    a network that answers nothing."""
    ea = tmp_path / "ea"
    (ea / "config").mkdir(parents=True, exist_ok=True)
    (ea / "state").mkdir(exist_ok=True)
    env = {**os.environ, "EA_DIR": str(ea), "EA_PRIVATE_DIR": str(private),
           "HTTPS_PROXY": "http://127.0.0.1:9", "https_proxy": "http://127.0.0.1:9"}
    start = ("import runpy, sys; sys.path.insert(0, sys.argv[1]); import owner_trust; "
             "owner_trust.is_owner_process = lambda: True; sys.argv = sys.argv[2:]; "
             "runpy.run_path(sys.argv[0], run_name='__main__')")
    return subprocess.run([sys.executable, "-c", start, str(REPO / "preprocessor"),
                           str(REPO / "preprocessor" / argv[0]), *argv[1:]],
                          env=env, capture_output=True, text=True, timeout=60)


@pytest.mark.parametrize("argv", [
    ("scheduling_engine.py", "propose-meeting", "--duration", "30", "--attendees", "[]"),
    ("scheduling_engine.py", "free-slots"),
    ("preprocess.py", "--help"),
    ("graph_actions.py", "search-mail", "--query", "x"),
], ids=lambda a: " ".join(a[:2]))
def test_a_script_ends_with_the_sentence_and_offers_no_time(tmp_path, private, argv):
    _damage(private, "torn")
    r = _script(tmp_path, private, *argv)
    assert "Traceback" not in r.stderr, r.stderr
    said = r.stderr + r.stdout
    assert r.returncode and UNREADABLE in said, (r.returncode, said)
    assert "options" not in r.stdout and '"start"' not in r.stdout


def test_the_mediators_calendar_and_archive_verbs_never_fall_to_outlook(private, monkeypatch):
    import argparse
    import graph_actions
    _damage(private, "torn")
    monkeypatch.setattr(accounts, "is_owner", lambda: True)

    def no_graph(*a, **k):
        raise AssertionError("a request went to Graph")
    for name in ("get_calendar_view", "get_event", "graph_get", "move_message"):
        monkeypatch.setattr(graph_actions.graph, name, no_graph)
    ask = argparse.Namespace(days=3, start=None, end=None, event_id="made-up", message_id="made-up",
                             conversation_id="made-up")
    for verb in (graph_actions.cmd_calendar_view, graph_actions.cmd_get_event,
                 graph_actions.cmd_archive_message, graph_actions.cmd_archive_conversation):
        with pytest.raises(accounts.AccountsUnreadable):
            verb(ask)


def test_nothing_that_stays_up_reads_the_record_as_it_starts():
    """The bot, the web app and the mediator start with a damaged record.
    The two scripts that take their client at import are runs of their own."""
    reads = re.compile(r"\baccounts\.(mail|calendar|configured|account|choice)\(")
    takes = re.compile(r"^\s*(?:import|from) (?:preprocess|scheduling_engine)\b", re.M)

    def at_import(path, pattern):
        """The module's own statements, without its functions, its classes
        and its strings."""
        body = [n for n in ast.parse(path.read_text()).body
                if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Expr))]
        return any(pattern.search(ast.unparse(n)) for n in body)
    files = [REPO / "ea-chat-bot.py", *(REPO / "preprocessor").rglob("*.py"),
             *(p for p in (REPO / "botcore").rglob("*.py") if "tests" not in p.parts)]
    files = [p for p in files if "accounts" in (text := p.read_text()) or "preprocess" in text
             or "scheduling_engine" in text]
    assert {p.stem for p in files if at_import(p, reads)} == {"preprocess", "scheduling_engine"}
    assert {p.stem for p in files if at_import(p, takes)} == {"preprocess"}


@pytest.mark.parametrize("how", ["torn", "a directory"])
def test_the_bot_the_web_app_and_the_mediator_start_with_a_damaged_record(tmp_path, how):
    """Each is imported whole in a process of its own, with a scratch home."""
    code = '''
import os, sys
repo, how = sys.argv[1:]
sys.path[:0] = [repo + "/tests", repo + "/preprocessor", repo]
import accounts
from preprocessor import accounts as as_part
accounts.is_owner = as_part.is_owner = lambda: True
import turn_harness

def damage(private):
    private.chmod(0o700)
    p = private / "accounts.json"
    p.mkdir() if how == "a directory" else p.write_text('{"mail": {"back')
bot = turn_harness.import_bot(prepare=damage)
os.environ["EA_PRIVATE_DIR"] = str(turn_harness._SCRATCH / "home" / ".ea-private")
import mail_mediator, home_screen, status_light
from preprocessor.chat import web_frontend
assert bot.handle_message_async and mail_mediator.main and web_frontend
assert accounts.unreadable_line() and as_part.unreadable_line()
print("started")
'''
    # The packages of this Python can sit under the real home (pip install --user).
    env = {**os.environ, "HOME": str(tmp_path), "TMPDIR": str(tmp_path), "EA_DIR": str(tmp_path / "ea"),
           "PYTHONUSERBASE": site.getuserbase(),
           "HTTPS_PROXY": "http://127.0.0.1:9", "https_proxy": "http://127.0.0.1:9"}
    r = subprocess.run([sys.executable, "-c", code, str(REPO), how], env=env, capture_output=True, text=True,
                       timeout=120)
    assert r.returncode == 0 and r.stdout.endswith("started\n"), r.stderr[-3000:]


def test_a_change_to_the_main_calendar_is_refused_with_the_sentence(private):
    _damage(private, "torn")
    assert accounts.calendar_write_refusal(owner=True) == UNREADABLE
    note = accounts.calendar_write_note(owner=True)
    assert UNREADABLE in note and "Offer no time" in note and "ONLY READ" not in note
    assert accounts.calendar_write_refusal(owner=False) == ""


def test_show_and_the_other_status_reads_do_not_fail_on_a_damaged_record(private, monkeypatch, capsys):
    import native_accounts
    _damage(private, "torn")
    monkeypatch.setattr(accounts, "is_owner", lambda: True)
    assert accounts.main(["show"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["this_process_reads"] is None and "accounts.json" in shown["owner_copy_error"]
    assert set(native_accounts.backends()) >= {"mail", "calendar"}


def test_set_over_a_damaged_record_asks_for_the_calendar_it_cannot_know(private, monkeypatch, capsys):
    monkeypatch.setattr(accounts, "is_owner", lambda: True)
    _damage(private, "torn")
    assert accounts.main(["set", "--mail", "graph"]) == 2
    assert "give --calendar too" in capsys.readouterr().err
    assert accounts.owner_choice()[1]
    assert accounts.main(["set", "--mail", "graph", "--calendar", "google"]) == 0
    assert accounts.configured("calendar") == "google"
    # A file others may write is not replaced: the line says what to do.
    os.chmod(private / accounts.OWNER_FILE, 0o666)
    capsys.readouterr()
    assert accounts.main(["set", "--mail", "graph", "--calendar", "graph"]) == 1
    assert "Not written: " in capsys.readouterr().err


def test_the_doctor_has_one_row_for_a_damaged_record(private, tmp_path, monkeypatch):
    doc = _doctor()
    _damage(private, "torn")
    monkeypatch.setattr(doc, "RESULTS", [])
    doc.check_backends(tmp_path, owner=True)
    [row] = doc.RESULTS
    assert (row["status"], row["name"]) == ("FAIL", "backend choice")
    assert UNREADABLE in row["detail"] and "accounts.json" in row["detail"]


def test_the_doctor_asks_for_no_sign_in_while_the_record_is_damaged(private, tmp_path, monkeypatch):
    """A person with Google alone is never sent to register a Microsoft app."""
    doc = _doctor()
    ea = _gmail_install(tmp_path)
    _damage(private, "torn")
    monkeypatch.setattr(doc, "RESULTS", [])
    monkeypatch.setattr(doc, "_graph_auth_sources", lambda: [])
    monkeypatch.setattr(accounts, "is_owner", lambda: True)
    doc.check_backends(ea)
    doc.check_auth(ea, env={})
    rows = {r["name"]: r for r in doc.RESULTS}
    assert [n for n, r in rows.items() if r["status"] == "FAIL"] == ["backend choice"]
    assert rows["auth: mail and calendar sign-ins"]["detail"].startswith("not checked")
    assert not [r for r in doc.RESULTS if "msal" in str(r) or "Microsoft" in str(r)]
    assert {"auth: google drive", "auth: scheduled-send-hmac.key"} <= set(rows)


def test_the_plain_line_hook_is_set_once_and_keeps_the_exit_status(monkeypatch, capsys):
    import plain_errors
    monkeypatch.setattr(sys, "excepthook", sys.__excepthook__)
    plain_errors.install()
    hook = sys.excepthook
    plain_errors.install()
    assert sys.excepthook is hook
    with pytest.raises(SystemExit) as e:
        hook(accounts.AccountsUnreadable, accounts.AccountsUnreadable(), None)
    assert e.value.code == 75 and capsys.readouterr().err.strip() == UNREADABLE

    class Plain(RuntimeError):
        plain_line = True
    with pytest.raises(SystemExit) as e:
        hook(Plain, Plain("x"), None)
    assert e.value.code == 1


def test_the_macs_native_accounts_block_is_the_owner_copy_when_there_is_no_accounts_json(private, monkeypatch):
    p = private / "native-accounts.json"
    p.write_text(json.dumps({"backend": {"mail": "macos", "calendar": "macos"}}))
    os.chmod(p, 0o600)
    assert accounts.configured("mail", owner=True) == "macos"
    import native_accounts
    monkeypatch.setattr(accounts, "is_owner", lambda: True)
    assert isinstance(accounts.mail(), native_accounts.NativeMailClient)


def test_disagreements_name_each_difference(private):
    _owner_copy(private, {"mail": {"backend": "gmail", "account": "rook.talbot@example.com"}})
    _write_config({"mail": {"backend": "graph"}})
    diffs = accounts.disagreements()
    assert len(diffs) == 1 and 'mail.backend is "graph" in ea-config.json but "gmail"' in diffs[0]
    _write_config({"mail": {"backend": "gmail", "account": "other.box@example.com"}})
    assert ["account differs" in d for d in accounts.disagreements()] == [True]
    _write_config({"mail": {"backend": "gmail", "account": "rook.talbot@example.com"}})
    assert accounts.disagreements() == []
    assert all("—" not in d for d in diffs)


def test_the_doctor_names_a_disagreement_in_an_owner_process(private, tmp_path, monkeypatch):
    doc = _doctor()
    _owner_copy(private, {"mail": {"backend": "graph"}})
    ea = tmp_path / "ea"
    (ea / "config").mkdir(parents=True)
    (ea / "config" / "ea-config.json").write_text(json.dumps({"mail": {"backend": "gmail"}}))
    monkeypatch.setattr(doc, "RESULTS", [])
    doc.check_backends(ea, owner=True)
    rows = {r["name"]: r for r in doc.RESULTS}
    assert rows["mail backend"]["status"] == "PASS"
    assert rows["mail backend"]["detail"].startswith("graph")
    assert rows["backend choice"]["status"] == "WARN"
    assert "owner processes" in rows["backend choice"]["detail"]
    monkeypatch.setattr(doc, "RESULTS", [])
    (ea / "config" / "ea-config.json").write_text(json.dumps({"mail": {"backend": "graph"}}))
    doc.check_backends(ea, owner=True)
    assert {r["name"]: r["status"] for r in doc.RESULTS}["backend choice"] == "PASS"


def test_set_writes_the_owner_copy_only_in_an_owner_process(private, monkeypatch, capsys):
    assert accounts.main(["set", "--mail", "gmail", "--mail-account", "rook.talbot@example.com"]) == 2
    assert not (private / accounts.OWNER_FILE).exists()
    monkeypatch.setattr(accounts, "is_owner", lambda: True)
    assert accounts.main(["set", "--mail", "gmail", "--mail-account", "rook.talbot@example.com"]) == 0
    st = (private / accounts.OWNER_FILE).stat()
    assert st.st_mode & 0o777 == 0o600
    assert accounts.owner_choice()[0]["mail"] == {"backend": "gmail",
                                                 "account": "rook.talbot@example.com"}
    assert accounts.owner_choice()[0]["calendar"] == {"backend": "graph", "account": ""}


def test_the_resident_cannot_change_which_calendar_an_owner_process_reads(private, monkeypatch):
    """ea-config.json is the resident's to write. With the owner's choice on
    this Mac's calendars, or on Graph, an owner process reads that whatever
    ea-config.json says, and the doctor names the disagreement."""
    monkeypatch.setattr(accounts, "is_owner", lambda: True)
    for owner_value, resident_value in (("macos", "graph"), ("graph", "macos")):
        _owner_copy(private, {"mail": {"backend": "graph"}, "calendar": {"backend": owner_value}})
        _write_config({"calendar": {"backend": resident_value}})
        assert accounts.configured("calendar") == owner_value
        assert bool(accounts.calendar_write_refusal()) is (owner_value == "macos")
        assert bool(accounts.calendar_write_note(owner=True)) is (owner_value == "macos")
        assert len(accounts.disagreements()) == 1


# ── 7. the doctor on a Gmail install ──────────────────────────────────

def _gmail_install(tmp_path, *, calendar="google", availability="none", token=True):
    ea = tmp_path / "ea"
    (ea / "config").mkdir(parents=True)
    (ea / "auth").mkdir()
    (ea / "config" / "ea-config.json").write_text(json.dumps({
        "mail": {"backend": "gmail", "account": "rook.talbot@example.com"},
        "calendar": {"backend": calendar}, "availability": {"provider": availability}}))
    if token:
        (ea / "auth" / "google_token_rook_talbot_at_example_com_gmail.json").write_text("{}")
        (ea / "auth" / "google_token_rook_talbot_at_example_com.json").write_text("{}")
    return ea


def _auth_rows(doc, ea, monkeypatch):
    monkeypatch.setattr(doc, "RESULTS", [])
    monkeypatch.setattr(doc, "_graph_auth_sources", lambda: [])
    monkeypatch.setattr(accounts, "is_owner", lambda: False)
    doc.check_backends(ea)
    doc.check_auth(ea, env={})
    return {r["name"]: r for r in doc.RESULTS}


def test_the_doctor_checks_the_gmail_sign_in_and_needs_no_microsoft_one(tmp_path, monkeypatch):
    doc = _doctor()
    rows = _auth_rows(doc, _gmail_install(tmp_path), monkeypatch)
    assert rows["mail backend"]["status"] == rows["calendar backend"]["status"] == "PASS"
    assert rows["auth: gmail sign-in"]["status"] == "PASS"
    assert rows["auth: google calendar sign-in"]["status"] == "PASS"
    assert rows["auth: graph sign-in"]["status"] == "PASS"
    assert rows["auth: graph sign-in"]["detail"].startswith("not needed")
    assert "auth: msal_token_cache.json" not in rows


def test_the_doctor_fails_a_missing_gmail_sign_in_with_the_command(tmp_path, monkeypatch):
    doc = _doctor()
    rows = _auth_rows(doc, _gmail_install(tmp_path, token=False), monkeypatch)
    row = rows["auth: gmail sign-in"]
    assert row["status"] == "FAIL"
    assert row["fix"] == "python3 preprocessor/gmail_client.py --setup --email rook.talbot@example.com"
    assert rows["auth: google calendar sign-in"]["status"] == "FAIL"


@pytest.mark.parametrize("calendar,availability", [("graph", "none"), ("google", "graph")])
def test_a_calendar_or_free_busy_on_graph_still_needs_the_microsoft_sign_in(
        tmp_path, monkeypatch, calendar, availability):
    doc = _doctor()
    rows = _auth_rows(doc, _gmail_install(tmp_path, calendar=calendar, availability=availability),
                      monkeypatch)
    assert rows["auth: gmail sign-in"]["status"] == "PASS"
    assert rows["auth: msal_token_cache.json"]["status"] == "FAIL"


def test_a_mac_calendar_beside_gmail_needs_no_microsoft_sign_in(tmp_path, monkeypatch):
    rows = _auth_rows(_doctor(), _gmail_install(tmp_path, calendar="macos"), monkeypatch)
    assert rows["calendar backend"]["status"] == "PASS"
    assert rows["calendar backend"]["detail"] == "macos: this Mac's own accounts"
    assert rows["auth: graph sign-in"]["detail"].startswith("not needed")
    assert "auth: google calendar sign-in" not in rows
