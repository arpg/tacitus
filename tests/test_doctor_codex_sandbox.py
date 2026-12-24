"""The doctor's `codex: sandbox` row: on a Mac where the assistant's account
has Codex, a command in Codex's own sandbox writes only in its folder and
has no network (preprocessor/codex_confined.py). The answers of that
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

HOME = Path("/Users/ea-bot")


def _row(monkeypatch, *, platform="darwin", has=0, answer=("", 0), sudo=True):
    spec = importlib.util.spec_from_file_location("ea_doctor_for_codex", ROOT / "scripts" / "ea-doctor.py")
    doctor = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(doctor)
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
    assert "set-hosted claude" in row["fix"] and "deploy/enable-codex.sh" in row["fix"]


@pytest.mark.parametrize("answer", [("", 1), ("[]", 0), ('{"ok": true}', 0), None])
def test_no_answer_is_a_warning_never_a_pass(monkeypatch, answer):
    row, _ran = _row(monkeypatch, answer=answer)
    assert row["status"] == "WARN" and "gave no answer" in row["detail"]


def test_no_row_on_linux_or_without_codex_and_a_warning_without_sudo(monkeypatch):
    assert _row(monkeypatch, platform="linux") == (None, [])
    assert _row(monkeypatch, has=1)[0] is None
    assert _row(monkeypatch, sudo=False)[0]["status"] == "WARN"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
