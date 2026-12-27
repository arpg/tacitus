"""The doctor's `codex: sandbox` row: on a Mac where the assistant's account
has Codex, a command in Codex's own sandbox writes only in its folder and
has no network (preprocessor/codex_confined.py). In a container the row also
wants the check that the entrypoint made at the start. The answers of that
account are fakes; no Codex runs."""
from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))
import codex_harness  # noqa: E402,F401 -- before a test says the platform is another one
import ea_config  # noqa: E402
import model_routing  # noqa: E402

HOME = Path("/Users/ea-bot")


@pytest.fixture(autouse=True)
def no_container(monkeypatch):
    monkeypatch.delenv("EA_CONTAINER", raising=False)
    monkeypatch.delenv("EA_PROFILE", raising=False)


def _row(monkeypatch, *, platform="darwin", has=0, answer=("", 0), sudo=True, codex_for=(), up=("claude", "codex")):
    spec = importlib.util.spec_from_file_location("ea_doctor_for_codex", ROOT / "scripts" / "ea-doctor.py")
    doctor = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(doctor)
    monkeypatch.setitem(sys.modules, "__doctor__", doctor)
    ran = []

    def as_bot(*cmd):
        ran.append(cmd)
        if not sudo:
            return None
        if cmd[0] == "test":
            return subprocess.CompletedProcess(cmd, has, "", "")
        return answer and subprocess.CompletedProcess(cmd, answer[1], answer[0], "made up trouble")
    monkeypatch.setattr(doctor, "_as_ea_bot", as_bot)
    monkeypatch.setattr(doctor, "_resident_home", lambda: HOME)
    monkeypatch.setattr(model_routing, "set_up", lambda home=None: list(up))
    for ask in ("hosted_model", "asked_model"):
        monkeypatch.setattr(model_routing, ask, lambda t, **kw: "codex" if t in codex_for else "claude")
    monkeypatch.setattr(sys, "platform", platform)
    doctor.RESULTS.clear()
    doctor.check_codex_confined()
    rows = [r for r in doctor.RESULTS if r["name"] == "codex: sandbox"]
    assert len(rows) <= 1
    return (rows[0] if rows else None), ran


def test_a_sandbox_that_holds_passes_and_the_check_runs_as_the_account(monkeypatch):
    row, ran = _row(monkeypatch, answer=('{"ok": true, "detail": "it holds"}\n', 0))
    assert row["status"] == "PASS" and row["detail"] == "it holds"
    assert ran[0] == ("test", "-x", "/Users/ea-bot/.local/bin/codex")
    assert ran[1][0:2] == ("env", "HOME=/Users/ea-bot")
    path = ran[1][2]
    assert path.startswith("PATH=") and "/.local/bin:" in path and "[" not in path
    assert ran[1][3:] == ("python3", "/Users/ea-bot/ea-system/preprocessor/codex_confined.py", "check")


def test_a_sandbox_that_does_not_hold_fails_and_puts_claude_back(monkeypatch):
    row, _ran = _row(monkeypatch, answer=('{"ok": false, "detail": "it could write"}\n', 1))
    assert row["status"] == "FAIL" and row["detail"] == "it could write"
    _names_the_whole_way_back(row["fix"])


def test_with_codex_alone_no_fix_hands_the_work_to_claude(monkeypatch):
    row, _ran = _row(monkeypatch, answer=('{"ok": false, "detail": "it could write"}\n', 1), up=("codex",))
    assert row["status"] == "FAIL" and "set-hosted claude" not in row["fix"]
    assert row["fix"].startswith("update macOS and Codex, then run: bash ")
    assert row["fix"].endswith(f"To add Claude: bash {ROOT}/scripts/install/ea-bot-token.sh")
    row, _ran = _row(monkeypatch, has=1, codex_for=("chat",), up=("codex",))
    assert row["fix"].endswith("deploy/enable-codex.sh") and "Claude" not in row["fix"]


def _names_the_whole_way_back(fix):
    """Full paths: Apple's own python3 is too old for the command."""
    assert f"{sys.executable} {ROOT}/preprocessor/model_routing.py set-hosted claude" in fix
    assert "--clear-task <task>" in fix and f"bash {ROOT}/deploy/enable-codex.sh" in fix


def test_a_task_on_codex_with_no_codex_on_the_account_is_a_warning(monkeypatch):
    row, ran = _row(monkeypatch, has=1, codex_for=("briefing", "chat"))
    assert row["status"] == "WARN" and "briefing, chat" in row["detail"]
    assert row["detail"].endswith("Claude does that work until it has")
    _names_the_whole_way_back(row["fix"])
    assert len(ran) == 1, "no check with nothing to check"
    row, _ran = _row(monkeypatch, has=1, codex_for=("briefing", "chat"), up=("codex",))
    assert row["detail"].endswith("That work fails: no other model is set up here")


@pytest.mark.parametrize("answer", [("", 1), ("[]", 0), ('{"ok": true}', 0), None])
def test_no_answer_is_a_warning_never_a_pass(monkeypatch, answer):
    row, _ran = _row(monkeypatch, answer=answer)
    assert row["status"] == "WARN" and "gave no answer" in row["detail"]


def test_the_owners_codex_that_did_not_pass_is_a_warning_when_it_sorts_mail(monkeypatch):
    import hosted_text
    said = lambda: [r for r in sys.modules["__doctor__"].RESULTS if r["name"] == "codex: sorting mail"]  # noqa: E731
    exe, passed = "/made up/bin/codex", []
    monkeypatch.setattr(hosted_text, "owner_binary", lambda: exe)
    monkeypatch.setattr(hosted_text, "owner_checked", lambda e: e in passed)
    holds = ('{"ok": true, "detail": "it holds"}', 0)
    _row(monkeypatch, answer=holds, codex_for=("chat",))
    assert said() == [], "Codex does not sort the mail"
    _row(monkeypatch, answer=holds, codex_for=("tagging",))
    (row,) = said()
    assert row["status"] == "WARN" and exe in row["detail"] and "Claude sorts your mail" in row["detail"]
    assert f"EA_CODEX_BIN='{exe}' bash {ROOT}/deploy/enable-codex.sh" in row["fix"]
    _row(monkeypatch, answer=holds, codex_for=("tagging",), up=("codex",))
    assert "No mail is sorted until it passes" in said()[0]["detail"], "nothing falls to a Claude that is not there"
    passed.append(exe)
    _row(monkeypatch, answer=holds, codex_for=("tagging",))
    assert said() == []


def _in_a_container(monkeypatch, tmp_path, *, picked, start, **kw):
    import codex_confined
    monkeypatch.setenv("EA_CONTAINER", "docker")
    models = tmp_path / "models"
    models.write_text(picked + "\n")
    monkeypatch.setenv("EA_MODELS_FILE", str(models))
    monkeypatch.setattr(codex_confined, "container_refusal", lambda: start)
    monkeypatch.setattr(ea_config, "CONFIG_FILE", tmp_path / "ea-config.json")
    return _row(monkeypatch, platform="linux", **kw)


def test_in_a_container_codex_needs_the_check_now_and_at_the_start(monkeypatch, tmp_path):
    holds = ('{"ok": true, "detail": "it holds"}', 0)
    row, ran = _in_a_container(monkeypatch, tmp_path, picked="codex", start="", answer=holds, up=("codex",))
    assert row["status"] == "PASS" and ran[-1][-1] == "check"
    row, _ran = _in_a_container(monkeypatch, tmp_path, picked="codex", start="not shown", answer=holds)
    assert row["status"] == "FAIL" and row["fix"] == "docker compose up -d --force-recreate"
    monkeypatch.setenv("EA_PROFILE", "reviewer")
    (tmp_path / "ea-config.json").write_text('{"profile": "assistant", "profile_version": 2}')
    refused = ('{"ok": false, "detail": "bwrap: No permissions to create a new namespace"}', 1)
    row, _ran = _in_a_container(monkeypatch, tmp_path, picked="claude codex", start="not shown", answer=refused)
    assert row["status"] == "FAIL" and "No work runs on Codex until this passes" in row["detail"]
    assert "COMPOSE_FILE=compose.codex.yaml" in row["fix"]
    assert row["fix"].endswith("docker compose --profile assistant up -d --force-recreate")
    row, _ran = _in_a_container(monkeypatch, tmp_path, picked="codex", start="", answer=None)
    assert row["status"] == "FAIL" and row["fix"] == "docker compose run --rm setup"


def test_a_container_with_claude_alone_has_no_row(monkeypatch, tmp_path):
    assert _in_a_container(monkeypatch, tmp_path, picked="claude", start="not shown") == (None, [])


def test_no_row_on_linux_or_without_codex_and_a_warning_without_sudo(monkeypatch):
    assert _row(monkeypatch, platform="linux") == (None, [])
    assert _row(monkeypatch, has=1)[0] is None
    assert _row(monkeypatch, sudo=False)[0]["status"] == "WARN"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
