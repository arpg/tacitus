"""The deferred-send check (every five minutes) and the quiet-hours flush
(every fifteen) end at once on an empty queue: no settings, no lock, no
process started as the resident, no rewrite. A queue with an entry gets the
full pass, as before. resident_io.looks_empty decides from one lstat.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

os.environ.setdefault("EA_DIR", tempfile.mkdtemp(prefix="ea-test-empty-queue-"))
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))

import quiet_hours as qh  # noqa: E402
import resident_io  # noqa: E402
import scheduled_sends as S  # noqa: E402


def test_looks_empty_only_for_a_missing_or_near_empty_regular_file(tmp_path):
    f = tmp_path / "queue.json"
    assert resident_io.looks_empty(f)
    assert resident_io.looks_empty(tmp_path / "no-dir" / "queue.json")
    for text in ("", "[]", "[]\n", "{}"):
        f.write_text(text)
        assert resident_io.looks_empty(f), text
    for text in ("[{}]", '[{"draft_id": "d"}]', "[ ]\n"):
        f.write_text(text)
        assert not resident_io.looks_empty(f), text
    short = tmp_path / "short.json"
    short.write_text("[]")
    link = tmp_path / "link.json"
    link.symlink_to(short)
    assert not resident_io.looks_empty(link)
    (tmp_path / "dir.json").mkdir()
    assert not resident_io.looks_empty(tmp_path / "dir.json")


def _refuse(name):
    def fail(*_a, **_k):
        raise AssertionError(f"{name} ran on an empty queue")
    return fail


@pytest.fixture()
def sends(tmp_path, monkeypatch):
    path = tmp_path / "state" / "scheduled-sends.json"
    path.parent.mkdir()
    monkeypatch.setattr(S, "SENDS_FILE", path)
    return path


@pytest.mark.parametrize("content", [None, "[]", "[]\n"])
def test_the_send_check_ends_at_once_on_an_empty_queue(sends, monkeypatch, content):
    if content is not None:
        sends.write_text(content)
    monkeypatch.setattr(S, "_load_env", _refuse("_load_env"))
    monkeypatch.setattr(S, "_with_sends_lock", _refuse("the queue lock"))
    monkeypatch.setattr(S._rio, "read_text", _refuse("a read as the resident"))
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        S.cmd_check(None)
    assert json.loads(out.getvalue()) == {"checked": 0, "sent": 0, "refused": 0, "remaining": 0}
    assert (sends.read_text() if sends.exists() else None) == content
    assert not sends.with_suffix(".lock").exists()


def test_the_send_check_makes_its_full_pass_when_an_entry_waits(sends, monkeypatch):
    sends.write_text(json.dumps([{"draft_id": "DRAFT-1", "send_after": "2099-01-01T09:00",
                                  "description": "a later send", "confirm_token": "",
                                  "fingerprint": ""}]))
    ran = []
    monkeypatch.setattr(S, "_load_env", lambda: ran.append("env"))
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        S.cmd_check(None)
    assert ran == ["env"]
    assert json.loads(out.getvalue()) == {"checked": 1, "sent": 0, "refused": 0, "remaining": 1}


@pytest.fixture()
def held(tmp_path, monkeypatch):
    path = tmp_path / "deferred-posts.json"
    monkeypatch.setattr(qh, "QUEUE_FILE", path)
    return path


def _flush(monkeypatch) -> dict:
    monkeypatch.setattr(sys, "argv", ["quiet_hours.py", "flush"])
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        qh.main()
    return json.loads(out.getvalue())


@pytest.mark.parametrize("content", [None, "[]"])
def test_the_flush_ends_at_once_on_an_empty_queue(held, monkeypatch, content):
    if content is not None:
        held.write_text(content)
    monkeypatch.setattr(qh, "flush_if_clear", _refuse("the flush"))
    monkeypatch.setattr(resident_io, "read_text", _refuse("a read as the resident"))
    assert _flush(monkeypatch) == {"flushed": 0, "queue_remaining": 0}


def test_the_flush_runs_when_a_post_is_held(held, monkeypatch):
    held.write_text(json.dumps([{"ts_utc": "2026-01-01T06:00:00+00:00",
                                 "channel_key": "ea-assistant", "text": "held post",
                                 "priority": "normal"}]))
    ran = []
    monkeypatch.setattr(qh, "flush_if_clear", lambda force=False: ran.append(force) or 0)
    assert _flush(monkeypatch) == {"flushed": 0, "queue_remaining": 1}
    assert ran == [False]
