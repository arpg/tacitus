"""One-time pairing codes for the web chat (docs/webchat.md, Pairing): a
code good once, for ten minutes, made only by the owner (the owner's own
web chat, or scripts/webchat-pair.py in the owner's terminal), kept as a
hash only, never logged; a link that carries it, and a QR code of exactly
that link. Made-up values only."""
from __future__ import annotations

import importlib.util
import io
import json
import logging
import sqlite3
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))
sys.path.insert(0, str(ROOT / "tests"))

import chat  # noqa: E402
from chat import web_frontend as wf  # noqa: E402
from test_web_frontend import PUBLIC_URL, call, make, owner  # noqa: E402

from botcore.chat import relay_qr  # noqa: E402


@pytest.fixture
def fe(tmp_path):
    f = make(tmp_path)
    f.start()
    yield f
    f.stop()


def mint(f) -> tuple[str, str, float]:
    status, _h, body = owner(f, "POST", "/api/pair/code", {})
    assert status == 200, body
    out = json.loads(body)
    code = out["link"].split(f"#{wf.PAIR_CODE_FRAGMENT}=", 1)[1]
    return code, out["link"], out["expires"]


def pair(f, code):
    return call(f, "POST", "/api/pair", {"code": code})


def test_the_owner_makes_a_code_and_a_link_whose_qr_is_exactly_the_link(fe):
    status, h, body = owner(fe, "POST", "/api/pair/code", {})
    out = json.loads(body)
    assert status == 200 and h["Cache-Control"] == "no-store"
    assert out["link"].startswith(PUBLIC_URL + "/#tp=") and out["qr"] == out["link"]
    assert 590 < out["expires"] - time.time() <= wf.PAIR_CODE_TTL_S


def test_a_code_pairs_one_browser_once_and_then_no_other(fe):
    code, _link, _exp = mint(fe)
    status, h, _b = pair(fe, code)
    assert status == 200
    cookie = h["Set-Cookie"]
    assert cookie.startswith(f"ea_web={fe.pair_token()};") and "HttpOnly" in cookie
    assert call(fe, "GET", "/api/me", headers={"Cookie": f"ea_web={fe.pair_token()}"})[0] == 200
    # the same link opened on another browser, or again: refused, with the way to a new code
    status, _h, body = pair(fe, code)
    got = json.loads(body)
    assert status == 401 and "used or has expired" in got["error"]
    assert "Settings" in got["hint"] and "webchat-pair.py" in got["hint"]
    for bad in ("", "x" * 200, code + "x", None, 7):
        assert pair(fe, bad)[0] == 401, bad


def test_a_code_expires_after_ten_minutes(fe, monkeypatch):
    code, _link, expires = mint(fe)
    later = expires + 1
    monkeypatch.setattr(wf.time, "time", lambda: later)
    assert pair(fe, code)[0] == 401
    monkeypatch.undo()


def test_only_the_owner_makes_a_code_and_never_through_the_relay(fe):
    me = json.loads(owner(fe, "GET", "/api/me")[2])
    assert me["pair_codes"] is True                                        # Settings offers it
    assert call(fe, "POST", "/api/pair/code", {})[0] == 401                 # not signed in
    for relayed in ({"X-Tacitus-Relay": "d1"}, {wf.OWNER_DEVICE_HEADER: "d1"}):
        assert owner(fe, "POST", "/api/pair/code", {}, headers=relayed)[0] == 403
    # a GET makes none
    assert owner(fe, "GET", "/api/pair/code")[0] in (404, 405)


def test_the_store_keeps_only_a_hash_and_no_log_names_the_code(fe, caplog):
    caplog.set_level(logging.DEBUG)
    code, link, _exp = mint(fe)
    assert pair(fe, code)[0] == 200
    db = sqlite3.connect(fe.store_path)
    try:
        rows = db.execute("SELECT hash, used FROM pair_codes").fetchall()
        dump = "\n".join(db.iterdump())
    finally:
        db.close()
    assert len(rows) == 1 and rows[0][1] is not None and code not in dump
    assert not any(code in r.getMessage() for r in caplog.records)


def _script():
    spec = importlib.util.spec_from_file_location("webchat_pair_script", ROOT / "scripts" / "webchat-pair.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Terminal(io.StringIO):
    def isatty(self):
        return True


def test_the_owner_command_prints_the_link_and_its_qr_to_a_terminal_only(fe, monkeypatch):
    script = _script()
    monkeypatch.setattr(script.chat, "owner_web", lambda: fe)
    monkeypatch.setattr(fe, "stop", lambda: None)
    drawn = []
    real = relay_qr.terminal
    monkeypatch.setattr(script.relay_qr, "terminal", lambda text: drawn.append(text) or real(text))
    out = _Terminal()
    assert script.main([], out=out) == 0
    lines = out.getvalue().splitlines()
    link = next(ln for ln in lines if ln.startswith(PUBLIC_URL + "/#tp="))
    assert drawn == [link] and real(link) in out.getvalue()
    code = link.split("#tp=", 1)[1]
    assert pair(fe, code)[0] == 200 and pair(fe, code)[0] == 401
    # to a pipe or a file (a model's tool call among them): no code is made
    before = sqlite3.connect(fe.store_path).execute("SELECT COUNT(*) FROM pair_codes").fetchone()[0]
    assert script.main([], out=io.StringIO()) == 2
    after = sqlite3.connect(fe.store_path).execute("SELECT COUNT(*) FROM pair_codes").fetchone()[0]
    assert before == after


def test_the_assistants_account_cannot_make_a_code(monkeypatch, capsys):
    """owner_web refuses every process that is not the owner's, before it
    opens anything; the command then makes no code."""
    monkeypatch.setattr(chat.owner_trust, "is_owner_process", lambda: False)
    with pytest.raises(chat.ChatError):
        chat.owner_web()
    assert _script().main([], out=_Terminal()) == 2
    assert "as the owner" in capsys.readouterr().err
