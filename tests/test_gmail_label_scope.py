"""The Gmail label scope: asked only by a sign-in with --labels, kept by a
token that holds it, never by one that does not, and named by the doctor
in one informational line.

The readers that change Gmail labels (the mail tagger, the admissions
filter, the list digest archive) need gmail.modify, which no Gmail sign-in
asked for before. SCOPES stays as it was, so a token signed in without
--labels loads and refreshes exactly as before.

A new Gmail install's setup asks `gmail-labels` and puts --labels on the
first sign-in on a yes, when the Google client may ask for the scope: the
person's own client always, the published one only once
published_apps.GMAIL_LABELS_AT_NEW_SIGN_IN is on (it ships off). An
install that has signed in already is never asked and never widened.
"""
from __future__ import annotations

import builtins
import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import types
from datetime import datetime
from pathlib import Path

import pytest

EA_DIR = Path(tempfile.mkdtemp(prefix="ea-test-gmail-labels-"))
os.environ["EA_DIR"] = str(EA_DIR)
(EA_DIR / "config").mkdir(parents=True, exist_ok=True)

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "scripts" / "install"))

import gmail_client  # noqa: E402
import owner_steps  # noqa: E402
import published_apps  # noqa: E402
import setup_questions as Q  # noqa: E402
import user_init  # noqa: E402

ACCOUNT = "rook.talbot@example.com"
BASE = ["https://www.googleapis.com/auth/gmail.send",
        "https://www.googleapis.com/auth/gmail.readonly",
        "https://www.googleapis.com/auth/gmail.compose"]
MODIFY = "https://www.googleapis.com/auth/gmail.modify"


def _token(scopes) -> dict:
    return {"token": "made-up-access", "refresh_token": "made-up-refresh",
            "token_uri": "https://oauth2.googleapis.com/token",
            "client_id": "made-up.apps.googleusercontent.com", "client_secret": "made-up",
            "scopes": scopes, "expiry": "2999-01-01T00:00:00Z"}


@pytest.fixture()
def token_file(monkeypatch, tmp_path):
    monkeypatch.setattr(gmail_client, "AUTH_DIR", tmp_path)
    monkeypatch.setattr(gmail_client, "_checked_token_io", lambda: False)
    return tmp_path / gmail_client._token_path(ACCOUNT).name


def test_the_scopes_every_sign_in_asks_for_are_unchanged():
    assert gmail_client.SCOPES == BASE
    assert gmail_client.LABEL_SCOPES == BASE + [MODIFY]


def test_a_token_without_the_label_scope_loads_as_before(token_file):
    token_file.write_text(json.dumps(_token(BASE)))
    creds = gmail_client._load_token(token_file)
    assert list(creds.scopes) == BASE
    assert gmail_client.has_label_scope(ACCOUNT) is False


def test_a_label_sign_in_keeps_its_scope_on_every_load(token_file):
    token_file.write_text(json.dumps(_token(BASE + [MODIFY])))
    creds = gmail_client._load_token(token_file)
    assert list(creds.scopes) == BASE + [MODIFY]
    assert gmail_client.has_label_scope(ACCOUNT) is True


def test_a_token_with_scopes_outside_the_two_lists_loads_with_the_base_scopes(token_file):
    token_file.write_text(json.dumps(_token(BASE + ["https://mail.google.com/"])))
    assert list(gmail_client._load_token(token_file).scopes) == BASE
    assert gmail_client.has_label_scope(ACCOUNT) is False


def test_no_sign_in_is_no_answer(token_file):
    assert gmail_client.has_label_scope(ACCOUNT) is None


def test_asking_for_labels_without_a_terminal_never_widens_a_token(token_file, capsys):
    token_file.write_text(json.dumps(_token(BASE)))
    assert gmail_client.authenticate_account(ACCOUNT, interactive=False, labels=True) is None
    assert "does not allow label changes" in capsys.readouterr().err
    assert json.loads(token_file.read_text())["scopes"] == BASE
    assert gmail_client.authenticate_account(ACCOUNT, interactive=False) is not None


def test_the_setup_verb_takes_labels():
    p = gmail_client.build_parser()
    assert p.parse_args(["setup", "--email", ACCOUNT, "--labels"]).labels is True
    assert p.parse_args(["setup", "--email", ACCOUNT]).labels is False
    assert p.parse_args(["--setup", "--email", ACCOUNT, "--labels"]).setup_labels is True


def test_the_published_app_page_lists_the_label_scope_as_asked_only_with_labels():
    doc = (REPO / "docs" / "published-oauth-apps.md").read_text()
    assert "gmail.modify" in doc and "--labels" in doc
    assert "GMAIL_LABELS_AT_NEW_SIGN_IN" in doc


# ── a sign-in ─────────────────────────────────────────────────────────

class _Flow:
    """InstalledAppFlow as far as authenticate_account uses it: Google
    grants `grant` (every scope asked for unless given)."""

    def __init__(self, scopes, grant=None):
        self.scopes = list(scopes)
        self.grant = list(scopes) if grant is None else list(grant)
        self.redirect_uri = None

    def authorization_url(self, **kwargs):
        return "https://accounts.example.test/o/oauth2/auth?made-up=1", "made-up-state"

    def fetch_token(self, authorization_response=None):
        return {"access_token": "made-up-access", "refresh_token": "made-up-refresh",
                "scope": " ".join(self.grant), "expires_at": 4102444800}

    @property
    def credentials(self):
        creds = gmail_client.Credentials(
            "made-up-access", refresh_token="made-up-refresh",
            token_uri="https://oauth2.googleapis.com/token",
            client_id="made-up.apps.googleusercontent.com", client_secret="made-up",
            scopes=self.scopes, granted_scopes=self.grant)
        creds.expiry = datetime(2099, 1, 1)
        return creds


@pytest.fixture()
def sign_in(monkeypatch, token_file):
    """Each consent screen a sign-in opens, as the _Flow it asked for; set
    `grant` on the returned holder for what Google gives back."""
    holder = types.SimpleNamespace(flows=[], grant=None)

    def flow(scopes=None):
        holder.flows.append(_Flow(scopes or gmail_client.SCOPES, holder.grant))
        return holder.flows[-1]
    monkeypatch.setattr(gmail_client, "_client_flow", flow)
    monkeypatch.setattr(gmail_client, "_client_source", lambda: "file")
    monkeypatch.setattr(builtins, "input",
                        lambda prompt="": "http://localhost:8400/?state=made-up-state&code=c")
    for name in ("OAUTHLIB_RELAX_TOKEN_SCOPE", "OAUTHLIB_INSECURE_TRANSPORT"):
        monkeypatch.setenv(name, "")
    holder.token_file = token_file
    return holder


def _saved_scopes(token_file) -> list:
    return json.loads(token_file.read_text())["scopes"]


def test_a_new_sign_in_with_labels_asks_for_them_on_the_same_screen(sign_in, capsys):
    creds = gmail_client.authenticate_account(ACCOUNT, interactive=True, labels=True)
    assert [f.scopes for f in sign_in.flows] == [BASE + [MODIFY]], "one consent screen"
    assert list(creds.scopes) == BASE + [MODIFY]
    assert _saved_scopes(sign_in.token_file) == BASE + [MODIFY]
    assert gmail_client.has_label_scope(ACCOUNT) is True
    err = capsys.readouterr().err
    assert "change your Gmail labels" in err and chr(0x2014) not in err


def test_a_new_sign_in_without_labels_asks_for_what_it_always_has(sign_in, capsys):
    gmail_client.authenticate_account(ACCOUNT, interactive=True)
    assert [f.scopes for f in sign_in.flows] == [BASE]
    assert _saved_scopes(sign_in.token_file) == BASE
    assert "Gmail labels" not in capsys.readouterr().err


def test_unticking_labels_on_googles_screen_saves_the_rest_and_says_how_to_add_them(
        sign_in, capsys):
    sign_in.grant = BASE
    creds = gmail_client.authenticate_account(ACCOUNT, interactive=True, labels=True)
    assert list(creds.scopes) == BASE
    assert _saved_scopes(sign_in.token_file) == BASE
    assert gmail_client.has_label_scope(ACCOUNT) is False
    err = capsys.readouterr().err
    assert "Label changes were not allowed" in err
    assert f"gmail_client.py setup --email {ACCOUNT} --labels" in err


def test_unticking_a_reading_or_drafting_scope_saves_nothing(sign_in, capsys):
    sign_in.grant = BASE[:2] + [MODIFY]
    assert gmail_client.authenticate_account(ACCOUNT, interactive=True, labels=True) is None
    assert not sign_in.token_file.exists()
    assert "nothing was saved" in capsys.readouterr().err


def _expired(token_file, scopes, monkeypatch):
    token_file.write_text(json.dumps({**_token(scopes), "expiry": "2000-01-01T00:00:00Z"}))

    def refused(self, request):
        raise RuntimeError("made-up refresh refusal")
    monkeypatch.setattr(gmail_client.Credentials, "refresh", refused)


def test_an_existing_sign_in_is_never_widened_by_signing_in_again(sign_in, monkeypatch):
    _expired(sign_in.token_file, BASE, monkeypatch)
    gmail_client.authenticate_account(ACCOUNT, interactive=True)
    assert [f.scopes for f in sign_in.flows] == [BASE]
    assert _saved_scopes(sign_in.token_file) == BASE


def test_signing_in_again_keeps_the_label_scope_a_token_holds(sign_in, monkeypatch):
    _expired(sign_in.token_file, BASE + [MODIFY], monkeypatch)
    gmail_client.authenticate_account(ACCOUNT, interactive=True)
    assert [f.scopes for f in sign_in.flows] == [BASE + [MODIFY]]
    assert _saved_scopes(sign_in.token_file) == BASE + [MODIFY]


def test_a_valid_existing_sign_in_opens_no_screen(sign_in):
    sign_in.token_file.write_text(json.dumps(_token(BASE)))
    creds = gmail_client.authenticate_account(ACCOUNT, interactive=True)
    assert sign_in.flows == [] and list(creds.scopes) == BASE


# ── the switch ────────────────────────────────────────────────────────

PUBLISHED_ID = "made-up-published.apps.googleusercontent.com"


def test_the_switch_ships_off():
    assert published_apps.GMAIL_LABELS_AT_NEW_SIGN_IN is False


def test_the_switch_decides_for_the_published_client_and_never_for_your_own(
        tmp_path, monkeypatch):
    secret = tmp_path / "google_client_secret.json"
    for switch in (False, True):
        monkeypatch.setattr(published_apps, "GMAIL_LABELS_AT_NEW_SIGN_IN", switch)
        monkeypatch.setattr(published_apps, "PUBLISHED_GOOGLE_CLIENT_ID", "")
        assert published_apps.gmail_labels_offered(secret) is True, "no client: you make one"
        monkeypatch.setattr(published_apps, "PUBLISHED_GOOGLE_CLIENT_ID", PUBLISHED_ID)
        assert published_apps.gmail_labels_offered(secret) is switch
        assert published_apps.gmail_labels_line(secret).startswith(
            "asked" if switch else "not asked")
        secret.write_text("{}")
        assert published_apps.gmail_labels_offered(secret) is True, "your own client"
        assert published_apps.gmail_labels_line(secret).startswith("asked")
        secret.unlink()


def test_the_cli_says_whether_a_new_sign_in_asks(tmp_path):
    (tmp_path / "auth").mkdir()
    (tmp_path / "auth" / "google_client_secret.json").write_text("{}")
    r = subprocess.run([sys.executable, "-I", str(REPO / "preprocessor" / "published_apps.py"),
                        "gmail-labels"], capture_output=True, text=True, timeout=60,
                       env={**os.environ, "EA_DIR": str(tmp_path)})
    assert r.returncode == 0 and r.stdout.startswith("asked: ") and "own Google client" in r.stdout


# ── setup ─────────────────────────────────────────────────────────────

def test_setup_names_the_token_file_gmail_client_does():
    assert user_init.gmail_token_file(ACCOUNT).name == gmail_client._token_path(ACCOUNT).name


def _setup(tmp_path, monkeypatch, raw, *, published=True, switch=True, own_client=False,
           signed_in=None):
    """The auth phase of one install, as the setup page posts it: (whether
    the labels question applied, the values, what the phase printed, the
    mail block it wrote, the Gmail sign-in line on the setup page's last
    screen)."""
    ea = tmp_path / "ea"
    (ea / "config").mkdir(parents=True)
    (ea / "auth").mkdir()
    monkeypatch.setenv("EA_PRIVATE_DIR", str(tmp_path / "private"))
    monkeypatch.setattr(published_apps, "PUBLISHED_GOOGLE_CLIENT_ID",
                        PUBLISHED_ID if published else "")
    monkeypatch.setattr(published_apps, "GMAIL_LABELS_AT_NEW_SIGN_IN", switch)
    user_init.use_ea_dir(ea)
    if own_client:
        (ea / "auth" / "google_client_secret.json").write_text("{}")
    if signed_in is not None:
        (ea / "config" / "ea-config.json").write_text(json.dumps(
            {"mail": {"backend": "gmail", "account": ACCOUNT},
             "calendar": {"backend": "google", "account": ACCOUNT}}))
        user_init.gmail_token_file(ACCOUNT).write_text(json.dumps(_token(signed_in)))
    ctx = user_init.context(load=False, tz="America/Denver")
    values, errors = Q.resolve("auth", {"mail-source": "gmail", "gmail-account": ACCOUNT, **raw},
                               ctx, "web")
    assert not errors
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        user_init.apply_phase("auth", values, ctx)
    mail = json.loads((ea / "config" / "ea-config.json").read_text())["mail"]
    after = user_init.context(load=False, tz="America/Denver")
    step = next(s for s in owner_steps.page_steps(after, "linux", {}) if s["id"] == "gmail-signin")
    return ctx["gmail_labels_ask"], values, out.getvalue(), mail, step["commands"][0]


SIGN_IN = f"python3 preprocessor/gmail_client.py --setup --email {ACCOUNT}"


def _sign_in_lines(out: str) -> list[str]:
    return [ln.strip() for ln in out.splitlines() if ln.strip().startswith(SIGN_IN)]


def test_a_new_install_with_the_switch_on_signs_in_with_labels_by_default(tmp_path, monkeypatch):
    asked, values, out, mail, page = _setup(tmp_path, monkeypatch, {})
    assert asked is True and values["gmail-labels"] is True
    assert _sign_in_lines(out) == [SIGN_IN + " --labels"]
    assert mail == {"backend": "gmail", "account": ACCOUNT, "labels": True}
    assert page == SIGN_IN + " --labels"
    assert "gmail-labels" in Q.WHY and "click" in Q.WHY["gmail-labels"]


def test_a_new_install_signing_in_at_the_terminal_asks_for_labels(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(gmail_client, "authenticate_account",
                        lambda account, interactive=True, labels=False:
                        calls.append((account, labels)))
    monkeypatch.setitem(sys.modules, "google_calendar_client",
                        types.SimpleNamespace(authenticate_account=lambda *a, **k: None))
    _setup(tmp_path, monkeypatch, {})
    with contextlib.redirect_stdout(io.StringIO()):
        user_init.write_auth({"mail-source": "gmail", "gmail-account": ACCOUNT,
                              "gmail-labels": True, "gmail-sign-in-now": True}, {}, sign_in=True)
    assert calls == [(ACCOUNT, True)]


def test_a_new_install_that_declines_signs_in_without_labels(tmp_path, monkeypatch):
    asked, values, out, mail, page = _setup(tmp_path, monkeypatch, {"gmail-labels": False})
    assert asked is True and values["gmail-labels"] is False
    assert _sign_in_lines(out) == [SIGN_IN]
    assert "Label changes stay off" in out and f"--email {ACCOUNT} --labels" in out
    assert mail == {"backend": "gmail", "account": ACCOUNT, "labels": False}
    assert page == SIGN_IN


def test_an_existing_install_is_not_asked_and_its_sign_in_is_not_widened(tmp_path, monkeypatch):
    asked, values, out, mail, page = _setup(tmp_path, monkeypatch, {"gmail-labels": True},
                                            signed_in=BASE, own_client=True)
    assert asked is False and "gmail-labels" not in values
    assert _sign_in_lines(out) == [SIGN_IN] and "Label changes" not in out
    assert "labels" not in mail
    assert page == SIGN_IN
    assert json.loads(user_init.gmail_token_file(ACCOUNT).read_text())["scopes"] == BASE


def test_with_the_switch_off_only_your_own_client_asks(tmp_path, monkeypatch):
    asked, values, out, mail, page = _setup(tmp_path / "published", monkeypatch, {},
                                            switch=False)
    assert asked is False and "gmail-labels" not in values
    assert _sign_in_lines(out) == [SIGN_IN] and page == SIGN_IN and "labels" not in mail
    asked, values, out, mail, page = _setup(tmp_path / "own", monkeypatch, {},
                                            switch=False, own_client=True)
    assert asked is True and _sign_in_lines(out) == [SIGN_IN + " --labels"]
    asked, *_ = _setup(tmp_path / "unregistered", monkeypatch, {}, published=False, switch=False)
    assert asked is True, "with no published client the person makes their own"


def test_the_page_shows_the_question_only_when_it_applies(tmp_path, monkeypatch):
    def shown(ctx):
        return any(q["key"] == "gmail-labels" for ph in Q.describe(ctx) for q in ph["questions"])
    assert shown({"gmail_labels_ask": True, "profile": "assistant", "chat": "web"})
    assert not shown({"gmail_labels_ask": False, "profile": "assistant", "chat": "web"})


# ── the doctor ────────────────────────────────────────────────────────

def _doctor():
    spec = importlib.util.spec_from_file_location("ea_doctor_labels", REPO / "scripts" / "ea-doctor.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _install(tmp_path, scopes, labels=None, **features):
    ea = tmp_path / "ea"
    (ea / "config").mkdir(parents=True)
    (ea / "auth").mkdir()
    cfg = {"mail": {"backend": "gmail", "account": ACCOUNT}, "calendar": {"backend": "google"},
           "availability": {"provider": "none"}}
    if labels is not None:
        cfg["mail"]["labels"] = labels
    cfg.update({k: {"enabled": v} for k, v in features.items()})
    (ea / "config" / "ea-config.json").write_text(json.dumps(cfg))
    if scopes is not None:
        (ea / "auth" / "google_token_rook_talbot_at_example_com_gmail.json").write_text(
            json.dumps({"scopes": scopes}))
    (ea / "auth" / "google_token_rook_talbot_at_example_com.json").write_text("{}")
    return ea


def _rows(doc, ea, monkeypatch):
    import accounts
    monkeypatch.setattr(doc, "RESULTS", [])
    monkeypatch.setattr(doc, "_graph_auth_sources", lambda: [])
    monkeypatch.setattr(accounts, "is_owner", lambda: False)
    doc.check_backends(ea)
    doc.check_auth(ea, env={})
    return {r["name"]: r for r in doc.RESULTS}


def test_an_existing_sign_in_without_labels_is_one_informational_line(tmp_path, monkeypatch):
    """No warning and no failure: the line names the readers that change
    nothing and the command that would allow them."""
    doc = _doctor()
    row = _rows(doc, _install(tmp_path, BASE, mail_tagger=True), monkeypatch)[
        "auth: gmail label changes"]
    assert row["status"] == "PASS"
    assert "not allowed" in row["detail"] and "the mail tagger" in row["detail"]
    assert f"python3 preprocessor/gmail_client.py setup --email {ACCOUNT} --labels" in row["detail"]
    rows = _rows(doc, _install(tmp_path / "b", BASE), monkeypatch)
    assert rows["auth: gmail label changes"]["status"] == "PASS"
    assert not [r for r in rows.values() if "label" in r["name"] and r["status"] != "PASS"]


def test_the_doctor_passes_a_label_sign_in(tmp_path, monkeypatch):
    doc = _doctor()
    rows = _rows(doc, _install(tmp_path / "a", BASE + [MODIFY], admissions_filter=True),
                 monkeypatch)
    row = rows["auth: gmail label changes"]
    assert row["status"] == "PASS" and "allowed, for the admissions filter" in row["detail"]


def test_a_missing_sign_in_gets_the_line_setup_recorded(tmp_path, monkeypatch):
    doc = _doctor()
    row = _rows(doc, _install(tmp_path / "yes", None, labels=True), monkeypatch)[
        "auth: gmail sign-in"]
    assert row["status"] == "FAIL"
    assert row["fix"] == f"python3 preprocessor/gmail_client.py --setup --email {ACCOUNT} --labels"
    row = _rows(doc, _install(tmp_path / "no", None, labels=False), monkeypatch)[
        "auth: gmail sign-in"]
    assert row["fix"] == f"python3 preprocessor/gmail_client.py --setup --email {ACCOUNT}"


class _Boom:
    def __getattr__(self, name):
        raise AssertionError("no API call is made")


@pytest.mark.parametrize("verb", ["mark_read", "mark_unread"])
def test_marking_read_without_the_label_scope_makes_no_call_and_names_the_fix(
        token_file, monkeypatch, verb):
    token_file.write_text(json.dumps(_token(BASE)))
    monkeypatch.setattr(gmail_client, "_get_service", lambda email: _Boom())
    got = getattr(gmail_client, verb)(ACCOUNT, "msg-1")
    assert "does not allow label changes" in got["error"]
    assert f"setup --email {ACCOUNT} --labels" in got["error"]


@pytest.mark.parametrize("verb", ["mark_read", "mark_unread"])
def test_marking_read_with_the_label_scope_calls_the_api(token_file, monkeypatch, verb):
    token_file.write_text(json.dumps(_token(BASE + [MODIFY])))
    calls = []

    class Svc:
        def users(self): return self
        def messages(self): return self
        def modify(self, **kw):
            calls.append(kw)
            return types.SimpleNamespace(execute=lambda: {})
    monkeypatch.setattr(gmail_client, "_get_service", lambda email: Svc())
    got = getattr(gmail_client, verb)(ACCOUNT, "msg-1")
    assert got["message_id"] == "msg-1" and len(calls) == 1
