"""The helpers that run as the resident get a supported Python (3.10+).

Regression (2026-12-21): on macOS some of them ran on Apple's /usr/bin/python3, 3.9.
The mediator's delivery check calls realpath(strict=True), new in 3.10, so
every attachment download was refused, and the reader hid the reason.
"""
import subprocess
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "preprocessor"))

import attachment_reads  # noqa: E402
import chat_outbox  # noqa: E402
import mail_mediator  # noqa: E402
import resident_io  # noqa: E402
import resident_python  # noqa: E402
import state_tidy  # noqa: E402


def test_the_helper_runs_the_python_setup_filled(monkeypatch):
    monkeypatch.setattr(resident_python, "installed_dir", lambda: "/filled/bin")
    assert resident_io._resident_python() == "/filled/bin/python3"
    monkeypatch.setattr(resident_python, "installed_dir", lambda: "")
    assert resident_io._resident_python() in ("/usr/bin/python3", "python3")


def test_every_helper_asks_the_one_picker(monkeypatch):
    monkeypatch.setattr(resident_io, "_resident_python", lambda: "/picked")
    assert mail_mediator._resident_python() == "/picked"
    assert chat_outbox._resident_python() == "/picked"
    assert state_tidy._python() == "/picked"


def test_a_refused_delivery_says_why(monkeypatch):
    monkeypatch.setattr(attachment_reads.subprocess, "run", lambda *a, **k: types.SimpleNamespace(
        returncode=2, stdout='{"saved": "x.pdf"}',
        stderr='{"status": "error", "message": "mediator refused delivery: why"}'))
    assert attachment_reads.tool_call("graph_actions.py", ["download-attachment"]) == (
        2, {"error": "mediator refused delivery: why"})
