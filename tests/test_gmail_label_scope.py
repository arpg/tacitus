"""The Gmail label scope: asked only by a sign-in with --labels, kept by a
token that holds it, never by one that does not, and named by the doctor
when a reader that changes labels is on.

The readers that change Gmail labels (the mail tagger, the admissions
filter, the list digest archive) need gmail.modify, which no Gmail sign-in
asked for before. SCOPES stays as it was, so a token signed in without
--labels loads and refreshes exactly as before.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

EA_DIR = Path(tempfile.mkdtemp(prefix="ea-test-gmail-labels-"))
os.environ["EA_DIR"] = str(EA_DIR)
(EA_DIR / "config").mkdir(parents=True, exist_ok=True)

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))

import gmail_client  # noqa: E402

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


# ── the doctor ────────────────────────────────────────────────────────

def _doctor():
    spec = importlib.util.spec_from_file_location("ea_doctor_labels", REPO / "scripts" / "ea-doctor.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _install(tmp_path, scopes, **features):
    ea = tmp_path / "ea"
    (ea / "config").mkdir(parents=True)
    (ea / "auth").mkdir()
    cfg = {"mail": {"backend": "gmail", "account": ACCOUNT}, "calendar": {"backend": "google"},
           "availability": {"provider": "none"}}
    cfg.update({k: {"enabled": v} for k, v in features.items()})
    (ea / "config" / "ea-config.json").write_text(json.dumps(cfg))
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


def test_the_doctor_warns_when_a_reader_needs_label_changes_the_sign_in_lacks(tmp_path, monkeypatch):
    doc = _doctor()
    row = _rows(doc, _install(tmp_path, BASE, mail_tagger=True), monkeypatch)[
        "auth: gmail label changes"]
    assert row["status"] == "WARN"
    assert "the mail tagger" in row["detail"]
    assert row["fix"] == f"python3 preprocessor/gmail_client.py setup --email {ACCOUNT} --labels"


def test_the_doctor_passes_a_label_sign_in_and_says_nothing_with_no_such_reader(tmp_path, monkeypatch):
    doc = _doctor()
    rows = _rows(doc, _install(tmp_path / "a", BASE + [MODIFY], admissions_filter=True),
                 monkeypatch)
    assert rows["auth: gmail label changes"]["status"] == "PASS"
    rows = _rows(doc, _install(tmp_path / "b", BASE), monkeypatch)
    assert "auth: gmail label changes" not in rows
