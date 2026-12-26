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
import subprocess
import sys
import tempfile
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
    ("preprocessor/mail_actions.py", "_attachment_source"):
        "the --provider outlook branch of the unified CLI; the provider is named per call",
    ("preprocessor/availability.py", "_graph_fetch"):
        "other people's free/busy, which availability.provider picks, not calendar.backend",
    ("preprocessor/calendar_people.py", "LiveCalendars.read"):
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
    {"mail": {"backend": "macos"}, "calendar": {"backend": "graph"}},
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
    assert accounts.WIRED == {"mail": ("graph", "gmail"), "calendar": ("graph", "google", "macos")}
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
# calendars on this Mac from the seam (Google and Outlook as before).
ADDED = {("preprocessor/availability.py", "_native_calendar", "calendar"),
         ("preprocessor/calendar_people.py", "LiveCalendars.read", "calendar"),
         ("preprocessor/calendar_people.py", "LiveCalendars.get", "calendar"),
         ("preprocessor/graph_actions.py", "_event_client", "calendar"),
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
ROUTED = [s for s in BEFORE if _key(s) not in LEFT_ALONE]


def test_every_site_before_the_seam_is_routed_or_listed():
    before = sorted(_key(s) for s in BEFORE)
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
    import requests
    monkeypatch.setattr(requests, "get", lambda *a, **k: pytest.fail("went around the gate"))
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


def test_the_other_clients_gaps_are_reported():
    """What the native and Gmail clients lack, for the next step's list.
    Reported as a warning; it fails nothing."""
    import gmail_client
    import native_accounts
    report = {
        "native_accounts.NativeMailClient": contract_gaps(
            native_accounts.NativeMailClient.__new__(native_accounts.NativeMailClient),
            accounts.MAIL_CONTRACT),
        "gmail_client (mail)": contract_gaps(gmail_client, accounts.MAIL_CONTRACT),
    }
    text = json.dumps(report, indent=1, sort_keys=True)
    print(text)
    warnings.warn(f"backend gaps against the accounts contract:\n{text}", stacklevel=1)
    assert isinstance(report, dict)


# ── 5. the doctor ─────────────────────────────────────────────────────

def test_the_doctor_passes_graph_and_fails_what_is_not_wired():
    rows = {r["name"]: r for r in accounts.doctor_rows(
        {"mail": "graph", "calendar": "graph", "availability": "graph"})}
    assert rows["mail backend"]["status"] == "PASS"
    assert rows["calendar backend"]["status"] == "PASS"
    rows = {r["name"]: r for r in accounts.doctor_rows(
        {"mail": "gmail", "calendar": "google", "availability": "none"})}
    assert rows["mail backend"]["status"] == rows["calendar backend"]["status"] == "PASS"
    assert rows["mail backend"]["detail"] == "gmail: Gmail"
    rows = {r["name"]: r for r in accounts.doctor_rows(
        {"mail": "macos", "calendar": "macos", "availability": "owa"})}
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


def test_the_doctor_records_a_fail_for_a_mac_config_and_still_checks_the_graph_sign_in(tmp_path, monkeypatch):
    """The config that used to pass (mail and calendar on macos, free/busy
    from outlook-web-auth) gets a FAIL for the mail backend, and the Graph
    sign-in is checked, since intake reads Outlook whatever the value. The
    calendar is read from the Mac."""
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
    assert rows["mail backend"]["status"] == "FAIL"
    assert rows["calendar backend"]["status"] == "PASS"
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


@pytest.mark.parametrize("raw", ["{torn", "[1, 2]"])
def test_a_bad_owner_copy_reads_graph_and_is_named(private, raw):
    _owner_copy(private, raw)
    _write_config({"mail": {"backend": "gmail"}})
    assert accounts.configured("mail", owner=True) == "graph"
    diffs = accounts.disagreements()
    assert any("accounts.json" in d for d in diffs), diffs


def test_a_group_writable_owner_copy_is_refused(private):
    _owner_copy(private, {"mail": {"backend": "gmail", "account": "rook.talbot@example.com"}})
    os.chmod(private / accounts.OWNER_FILE, 0o666)
    assert accounts.configured("mail", owner=True) == "graph"
    assert accounts.owner_choice()[1]


def test_the_macs_native_accounts_block_is_the_owner_copy_when_there_is_no_accounts_json(private):
    p = private / "native-accounts.json"
    p.write_text(json.dumps({"backend": {"mail": "macos", "calendar": "macos"}}))
    os.chmod(p, 0o600)
    assert accounts.configured("mail", owner=True) == "macos"
    assert accounts.mail() is graph_client  # macos is not wired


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
