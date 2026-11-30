"""The Microsoft Graph permissions Tacitus asks for and uses, and the
doctor's check of what the saved sign-in carries beyond them (#390).

  1. What each sign-in path asks for: the silent sign-in asks for the
     configured list, never for what the cache holds; Teams chats ask for
     Chat.Read alone; the confidential setup asks for `.default` once to
     read what the app grants. Every permission the code asks for is one
     a verb uses.
  2. The doctor reads the permission names in the token cache (never a
     token), says nothing for a narrow cache, warns with counts and kinds
     for a wide one, prints no secret and no permission name, and never
     runs in a process that is not the owner's.

A made-up cache; no network; scratch directories.
"""
from __future__ import annotations

import importlib
import importlib.util
import json
import os
import socket
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))

import graph_client as gc  # noqa: E402
import published_apps  # noqa: E402

CUSTOM_ID = "00000000-1111-2222-3333-444444444444"


def _reload_with_env(**env):
    """graph_client as a fresh import under `env` (the user's own
    registration unless the test names another client)."""
    env.setdefault("GRAPH_CLIENT_ID", CUSTOM_ID)
    saved = {k: os.environ.get(k) for k in env}
    try:
        for k, v in env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        return importlib.reload(gc)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class _FakeApp:
    """An MSAL app with one cached account that records what each silent
    call asks for."""

    def __init__(self):
        self.asked: list[list[str]] = []

    def get_accounts(self):
        return [{"username": "owner@example.edu"}]

    def acquire_token_silent(self, scopes, account=None):
        self.asked.append(list(scopes))
        return {"access_token": "made-up-token"}


# ── 1. what each path asks for ────────────────────────────────────────

def test_the_default_request_is_the_list_the_code_uses():
    m = _reload_with_env(GRAPH_SCOPES=None)
    assert [m._scope_basename(s) for s in m.SCOPES] == [
        "Mail.Read", "Mail.ReadWrite", "Mail.Send", "Calendars.ReadWrite",
        "MailboxSettings.Read", "Tasks.ReadWrite", "People.Read"]
    assert m._effective_scopes() == m.SCOPES
    assert all(s.startswith("https://graph.microsoft.com/") for s in m.SCOPES)


def test_the_silent_sign_in_asks_for_the_configured_list_not_the_cache(monkeypatch):
    m = _reload_with_env(GRAPH_SCOPES="Mail.ReadWrite Calendars.Read")
    app = _FakeApp()
    monkeypatch.setattr(m, "_app", app)
    monkeypatch.setattr(m, "_save_cache", lambda cache: None)
    assert m.authenticate() == "made-up-token"
    assert app.asked == [["https://graph.microsoft.com/Mail.ReadWrite",
                          "https://graph.microsoft.com/Calendars.Read"]]
    m = _reload_with_env(GRAPH_SCOPES=None)
    app = _FakeApp()
    monkeypatch.setattr(m, "_app", app)
    monkeypatch.setattr(m, "_save_cache", lambda cache: None)
    m.authenticate()
    assert app.asked == [m.SCOPES]


def test_teams_chats_ask_for_chat_read_alone(monkeypatch):
    m = _reload_with_env(GRAPH_SCOPES=None)
    app = _FakeApp()
    monkeypatch.setattr(m, "_app", app)
    monkeypatch.setattr(m, "_save_cache", lambda cache: None)
    assert m._chat_token() == "made-up-token"
    assert app.asked == [["https://graph.microsoft.com/Chat.Read"]]


def test_the_confidential_setup_asks_for_what_the_app_grants_once(monkeypatch):
    m = _reload_with_env(GRAPH_SCOPES=None)
    asked = []

    def flow(scopes=None):
        asked.append(scopes)
        return "h." + "e30" + ".s"            # a token whose claims are {}
    monkeypatch.setattr(m, "_confidential_auth_code_flow", flow)
    m.setup_confidential_and_align()
    assert asked == [["https://graph.microsoft.com/.default"]]


def test_every_permission_the_code_asks_for_is_one_a_verb_uses():
    import graph_scopes as gs
    m = _reload_with_env(GRAPH_SCOPES=None)
    asked = {m._scope_basename(s) for s in m.SCOPES + m.CHAT_READ_SCOPES}
    for scopes in published_apps.GRAPH_SCOPES_BY_PROFILE.values():
        asked |= set(scopes)
    asked |= set(published_apps.GRAPH_SIGN_IN_SCOPES)
    assert asked <= set(gs.NEEDED) | set(gs.SIGN_IN)
    # The planned directory reads are listed apart and asked for by nothing.
    assert {"User.ReadBasic.All", "User.Read.All", "Contacts.Read"} <= set(gs.PLANNED)
    assert not asked & (set(gs.PLANNED) - set(gs.NEEDED))


# ── 2. the doctor's check of the saved sign-in ────────────────────────

_spec = importlib.util.spec_from_file_location("ea_doctor_graph_scopes", ROOT / "scripts" / "ea-doctor.py")
doctor = importlib.util.module_from_spec(_spec)
sys.modules["ea_doctor_graph_scopes"] = doctor
_spec.loader.exec_module(doctor)

import graph_scopes as gs  # noqa: E402
import owner_trust  # noqa: E402

G = "https://graph.microsoft.com/"
SIGN = "openid profile offline_access"
USED = " ".join(G + s for s in ("Mail.ReadWrite", "Mail.Send", "Calendars.ReadWrite", "MailboxSettings.Read",
                                "User.Read")) + " " + SIGN
WIDE = ("Directory.ReadWrite.All", "Group.ReadWrite.All", "Application.ReadWrite.All", "User.ReadWrite.All",
        "Directory.Read.All", "Policy.ReadWrite.ConditionalAccess", "Policy.Read.All",
        "RoleManagement.ReadWrite.Directory", "Device.ReadWrite.All", "SecurityEvents.Read.All",
        "AuditLog.Read.All", "Sites.Read.All", "Files.ReadWrite.All")
SECRETS = ("SECRET-ACCESS-made-up", "SECRET-REFRESH-made-up")


def _cache(target: str, client: str = gs.GRAPH_POWERSHELL_CLIENT_ID, extra: dict | None = None) -> str:
    data = {
        "AccessToken": {"at-1": {"credential_type": "AccessToken", "secret": SECRETS[0], "client_id": client,
                                 "target": target}},
        "RefreshToken": {"rt-1": {"credential_type": "RefreshToken", "secret": SECRETS[1], "client_id": client,
                                  "target": target}},
        "Account": {}, "IdToken": {}, "AppMetadata": {},
    }
    for k, v in (extra or {}).items():
        data[k].update(v)
    return json.dumps(data)


@pytest.fixture
def owner_box(tmp_path, monkeypatch):
    """A scratch EA tree with an auth folder, an owner process, and no
    network."""
    auth = tmp_path / "ea" / "auth"
    auth.mkdir(parents=True, mode=0o700)
    monkeypatch.setenv("EA_DIR", str(tmp_path / "ea"))
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)

    def refuse(*a, **k):
        raise AssertionError("the check opened a socket")
    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    doctor.RESULTS.clear()
    yield auth / "msal_token_cache.json"
    doctor.RESULTS.clear()


def _write(path: Path, text: str) -> Path:
    path.write_text(text)
    os.chmod(path, 0o600)
    return path


def test_a_narrow_cache_passes_and_names_the_planned_reads_apart(owner_box):
    _write(owner_box, _cache(USED))
    assert gs.doctor_row(path=owner_box) == (
        "PASS", "the saved Microsoft sign-in carries only what Tacitus uses (5 permissions)", "")
    _write(owner_box, _cache(USED + " " + G + "User.ReadBasic.All " + G + "Contacts.Read"))
    status, detail, _fix = gs.doctor_row(path=owner_box)
    assert status == "PASS" and detail.endswith(", and 2 read-only ones a planned feature will use")


def test_a_wide_cache_warns_with_counts_and_kinds_never_names_or_secrets(owner_box):
    _write(owner_box, _cache(USED + " " + " ".join(G + s for s in WIDE) + " " + G + "User.ReadBasic.All"))
    status, detail, fix = gs.doctor_row(path=owner_box, configured="", published="")
    assert status == "WARN"
    assert detail == (
        "the saved Microsoft sign-in carries 13 permissions Tacitus never uses. 8 of them can change things: "
        "4 on the directory (people, groups, apps), 1 on sign-in and security policy, 1 on admin roles and "
        "grants, 1 on devices, 1 on other areas. 5 only read. They came with Microsoft Graph PowerShell's client")
    assert "sign in with your own app registration (" in fix and gs.DOC in fix and "stays a warning" in fix
    assert "or the Tacitus app" in gs.doctor_row(path=owner_box, published="aaaaaaaa-0000-0000-0000-000000000001")[2]
    assert "python3 preprocessor/graph_scopes.py report" in fix
    text = detail + fix
    for name in WIDE + ("User.ReadBasic.All", "Mail.ReadWrite"):
        assert name.lower() not in text.lower()
    assert not any(s in text for s in SECRETS)


def test_the_doctor_row_reads_the_same_with_share_and_names_the_app(owner_box, capsys):
    narrow_custom = {"AccessToken": {"at-2": {"credential_type": "AccessToken", "secret": "SECRET-OTHER",
                                              "client_id": CUSTOM_ID, "target": USED}}}
    _write(owner_box, _cache(USED + " " + G + "Directory.ReadWrite.All", extra=narrow_custom))
    doctor.check_auth(owner_box.parent.parent, {"GRAPH_CLIENT_ID": CUSTOM_ID})
    [row] = [r for r in doctor.RESULTS if r["name"] == "auth: graph sign-in permissions"]
    assert row["status"] == "WARN"
    assert row["detail"].endswith("They came with Microsoft Graph PowerShell's client")
    assert "1 permission Tacitus never uses. 1 of them can change things: 1 on the directory" in row["detail"]
    line = f"[ warn ] {row['name']}  ({row['detail']})\n           fix: {row['fix']}"
    assert doctor.share_mask(line) == line, "--share prints the same line: counts and kinds only"
    assert "SECRET" not in json.dumps(doctor.RESULTS)
    assert not [r for r in doctor.RESULTS if r["status"] == "FAIL"]


def test_the_check_never_runs_outside_the_owners_process(owner_box, monkeypatch):
    _write(owner_box, _cache(USED + " " + " ".join(G + s for s in WIDE)))
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: False)

    def never(*a, **k):
        raise AssertionError("the cache was read outside the owner's process")
    monkeypatch.setattr(gs, "read_cache_text", never)
    monkeypatch.setattr(owner_trust, "read_owner_file", never)
    assert gs.doctor_row(path=owner_box) is None
    doctor.check_graph_scopes(owner_box, {})
    assert doctor.RESULTS == []
    assert gs.main(["report"]) == 2


def test_no_cache_and_an_unreadable_cache_add_no_warning_of_their_own(owner_box):
    assert gs.doctor_row(path=owner_box) is None                  # none on disk
    _write(owner_box, "{not json")
    status, detail, _fix = gs.doctor_row(path=owner_box)
    assert status == "WARN" and "could not be read" in detail


def test_the_kinds():
    assert [gs.kind_of(s) for s in ("RoleManagement.ReadWrite.Directory", "Policy.ReadWrite.AuthenticationMethod",
                                     "DeviceManagementApps.ReadWrite.All", "ThreatIndicators.ReadWrite.OwnedBy",
                                     "User.Invite.All", "UserAuthenticationMethod.ReadWrite.All",
                                     "Notes.Read.All")] == [
        "roles", "policy", "devices", "security", "directory", "policy", "other"]
    assert gs.is_write("User.Invite.All") and gs.is_write("Directory.AccessAsUser.All")
    assert not gs.is_write("AuditLog.Read.All")


def test_the_report_names_them_on_the_owners_machine_only(owner_box, capsys):
    _write(owner_box, _cache(USED + " " + G + "Directory.ReadWrite.All"))
    assert gs.main(["report"]) == 0
    out = capsys.readouterr().out
    assert "Present and never used: Directory.ReadWrite.All" in out and "SECRET" not in out
    assert gs.main(["report", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["extra"] == ["Directory.ReadWrite.All"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
