"""One-time pairing codes for the web chat (docs/webchat.md, Pairing): a
code good once, for ten minutes, made only by the owner (the owner's own
web chat, or scripts/webchat-pair.py in the owner's terminal), kept as a
hash only, never logged; a link that carries it, and a QR code of exactly
that link. A code gives the browser a cookie of its own, which the owner
removes alone under Settings, Paired browsers; each code made and each
pairing is on record, and the owner hears of a pairing. Made-up values
only."""
from __future__ import annotations

import importlib.util
import io
import json
import logging
import sqlite3
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))
sys.path.insert(0, str(ROOT / "tests"))

import chat  # noqa: E402
from chat import web_frontend as wf  # noqa: E402
from test_web_frontend import PUBLIC_ORIGIN, PUBLIC_URL, call, make, multipart, owner  # noqa: E402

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


def pair(f, code, agent="Mozilla/5.0 (iPhone; CPU iPhone OS 19_0) Version/19.0 Mobile Safari/604.1"):
    return call(f, "POST", "/api/pair", {"code": code}, headers={"User-Agent": agent})


def cookie_of(headers) -> str:
    return headers["Set-Cookie"].split(";", 1)[0].split("=", 1)[1]


def paired(f, **kw) -> dict:
    """A browser paired with a new code: its Cookie header."""
    status, h, body = pair(f, mint(f)[0], **kw)
    assert status == 200, body
    return {"Cookie": f"ea_web={cookie_of(h)}"}


def devices(f) -> list[dict]:
    return json.loads(owner(f, "GET", "/api/pair/devices")[2])["devices"]


def rows(f, sql: str, *args) -> list:
    db = sqlite3.connect(f.store_path)
    try:
        return db.execute(sql, args).fetchall()
    finally:
        db.close()


def log_lines(f) -> list[str]:
    path = f.store_path.parent / wf.PAIR_LOG_FILE
    return path.read_text().splitlines() if path.exists() else []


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
    # a cookie of this browser's own, never the long-lived token
    assert wf.DEVICE_COOKIE_RE.fullmatch(cookie_of(h)) and fe.pair_token() not in cookie
    assert call(fe, "GET", "/api/me", headers={"Cookie": f"ea_web={cookie_of(h)}"})[0] == 200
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


# the cookie of a browser paired with a code

def test_a_paired_browsers_cookie_is_as_strict_as_the_tokens(fe):
    _s, h, _b = pair(fe, mint(fe)[0])
    token = call(fe, "POST", "/api/pair", {"token": fe.pair_token()})[1]["Set-Cookie"]
    code = h["Set-Cookie"]
    assert code.split(";", 1)[1] == token.split(";", 1)[1]            # the same attributes
    for attr in ("Path=/chat", "HttpOnly", "SameSite=Strict", "Secure", f"Max-Age={wf.COOKIE_MAX_AGE}"):
        assert attr in code.split("; "), attr
    assert "Domain" not in code and h["Cache-Control"] == "no-store"
    # the store keeps the secret as a hash, and the server ends the row with the cookie
    did, secret = wf.DEVICE_COOKIE_RE.fullmatch(cookie_of(h)).groups()
    dump = "\n".join(r[0] or "" for r in rows(fe, "SELECT hash || id FROM pair_devices"))
    assert secret not in dump and did in dump
    with fe.store._lock, fe.store._conn:
        fe.store._conn.execute("UPDATE pair_devices SET created=created-?", (wf.COOKIE_MAX_AGE + 1,))
    assert call(fe, "GET", "/api/me", headers={"Cookie": f"ea_web={cookie_of(h)}"})[0] == 401


def test_removing_a_paired_browser_ends_it_at_its_next_request_and_no_other(fe):
    phone = paired(fe)
    laptop = paired(fe, agent="Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0")
    token = {"Cookie": f"ea_web={fe.pair_token()}"}
    for who in (phone, laptop, token):
        assert call(fe, "GET", "/api/me", headers=who)[0] == 200
    listed = devices(fe)
    assert [d["label"] for d in listed] == ["Firefox on Linux", "Safari on iPhone"]
    assert all(set(d) == {"id", "created", "seen", "label", "via", "parent", "this"} for d in listed)
    assert all(d["via"] == "Settings" and not d["this"] for d in listed)
    mine = json.loads(call(fe, "GET", "/api/pair/devices", headers=phone)[2])
    assert [d["this"] for d in mine["devices"]] == [False, True] and mine["token"] is True
    gone = next(d["id"] for d in listed if d["label"] == "Safari on iPhone")
    status, _h, body = owner(fe, "POST", "/api/pair/devices/remove", {"device": gone})
    assert status == 200 and json.loads(body) == {"removed": [gone]}
    assert call(fe, "GET", "/api/me", headers=phone)[0] == 401          # its very next request
    assert call(fe, "GET", "/api/me", headers=laptop)[0] == 200
    assert call(fe, "GET", "/api/me", headers=token)[0] == 200          # token browsers: unchanged
    assert [d["label"] for d in devices(fe)] == ["Firefox on Linux"]
    assert owner(fe, "POST", "/api/pair/devices/remove", {"device": gone})[0] == 404
    for bad in ({}, {"device": 7}, {"device": ""}):
        assert owner(fe, "POST", "/api/pair/devices/remove", bad)[0] == 404


def test_a_browser_paired_with_the_token_keeps_its_cookie_and_is_no_row(fe):
    status, h, _b = call(fe, "POST", "/api/pair", {"token": fe.pair_token()})
    assert status == 200 and cookie_of(h) == fe.pair_token()
    assert call(fe, "GET", "/api/me", headers={"Cookie": f"ea_web={fe.pair_token()}"})[0] == 200
    assert devices(fe) == [] and rows(fe, "SELECT COUNT(*) FROM pair_devices") == [(0,)]
    # no notice for it: the token is the owner's own long-lived secret
    assert fe.store.light_notices() == []


def test_replacing_the_token_ends_every_paired_browser(fe):
    phone = paired(fe)
    fe.pair_token_file.write_text("a-new-token-of-the-owner-0123456789\n")
    assert call(fe, "GET", "/api/me", headers=phone)[0] == 401
    assert devices(fe) == []


def test_removing_a_browser_removes_the_ones_paired_from_it_and_its_live_code(fe):
    first = paired(fe)
    out = json.loads(call(fe, "POST", "/api/pair/code", {}, headers={**first, "Origin": PUBLIC_ORIGIN,
                                                                      "Host": "host.example.test:8444"})[2])
    child_code = out["link"].split("#tp=", 1)[1]
    status, h, _b = pair(fe, child_code)
    second = {"Cookie": f"ea_web={cookie_of(h)}"}
    out = json.loads(call(fe, "POST", "/api/pair/code", {}, headers={**second, "Origin": PUBLIC_ORIGIN,
                                                                      "Host": "host.example.test:8444"})[2])
    waiting = out["link"].split("#tp=", 1)[1]
    root = next(d["id"] for d in devices(fe) if not d["parent"])
    assert status == 200 and len(devices(fe)) == 2
    assert len(json.loads(owner(fe, "POST", "/api/pair/devices/remove", {"device": root})[2])["removed"]) == 2
    assert call(fe, "GET", "/api/me", headers=first)[0] == 401
    assert call(fe, "GET", "/api/me", headers=second)[0] == 401
    assert pair(fe, waiting)[0] == 401                                  # the code made in it is ended


def test_a_removed_browsers_notifications_stop(fe):
    phone = paired(fe)
    did = devices(fe)[0]["id"]
    fe.store.push_subscribe("https://push.example.test/a", {"p256dh": "k", "auth": "a"}, pair_device=did)
    fe.store.push_subscribe("https://push.example.test/b", {"p256dh": "k", "auth": "a"})
    assert owner(fe, "POST", "/api/pair/devices/remove", {"device": did})[0] == 200
    assert rows(fe, "SELECT endpoint FROM push_subscriptions") == [("https://push.example.test/b",)]
    assert call(fe, "GET", "/api/me", headers=phone)[0] == 401


def test_the_relay_reaches_none_of_the_pairing_routes(fe):
    did = (paired(fe), devices(fe)[0]["id"])[1]
    routes = (("POST", "/api/pair/code", {}), ("GET", "/api/pair/devices", None),
              ("POST", "/api/pair/devices/remove", {"device": did}), ("POST", "/api/pair", {"code": "x" * 32}))
    for relayed in ({"X-Tacitus-Relay": "0123456789abcdef"}, {wf.OWNER_DEVICE_HEADER: "0123456789abcdef"},
                    {"X-Tacitus-Relay": "0123456789abcdef", wf.OWNER_DEVICE_HEADER: "0123456789abcdef"}):
        for method, path, body in routes:
            assert owner(fe, method, path, body, headers=relayed)[0] == 403, (path, relayed)
    assert [d["id"] for d in devices(fe)] == [did]
    from botcore.chat import relay_client
    assert all(p.startswith(relay_client.DENIED_PREFIXES) for _m, p, _b in routes[:3])
    assert not any(p.startswith("/api/pair") for _m, p in relay_client.RELAYED_OWNER_ROUTES)
    # and nobody who is not signed in lists or removes
    assert call(fe, "GET", "/api/pair/devices")[0] == 401
    assert call(fe, "POST", "/api/pair/devices/remove", {"device": did})[0] == 401


def test_a_page_of_another_origin_makes_no_code_and_removes_no_browser(fe):
    did = (paired(fe), devices(fe)[0]["id"])[1]
    before = rows(fe, "SELECT COUNT(*) FROM pair_codes")
    for path, body in (("/api/pair/code", {}), ("/api/pair/devices/remove", {"device": did})):
        for h in ({"Origin": "https://elsewhere.example.test"}, {"Origin": None},
                  {"Origin": "https://host.example.test:9999"}, {"Sec-Fetch-Site": "cross-site"},
                  {"Sec-Fetch-Site": "same-site"}):
            assert owner(fe, "POST", path, body, headers=h)[0] == 403, (path, h)
    assert owner(fe, "GET", "/api/pair/devices", headers={"Sec-Fetch-Site": "cross-site"})[0] == 403
    assert rows(fe, "SELECT COUNT(*) FROM pair_codes") == before and len(devices(fe)) == 1


# one winner, the pause, the limits

def test_two_spends_of_one_code_at_once_have_exactly_one_winner(fe):
    code = mint(fe)[0]
    # the store itself, from many threads over two connections (two processes share it this way)
    other = wf.WebStore(fe.store_path)
    gate, won = threading.Barrier(8), []

    def spend(store):
        gate.wait(5)
        won.append(store.spend_pair_code(code))
    threads = [threading.Thread(target=spend, args=((fe.store, other)[i % 2],)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    other.close()
    assert sum(1 for w in won if w) == 1 and len(won) == 8
    # and through the server: two browsers open one link at the same moment
    code, gate, got = mint(fe)[0], threading.Barrier(2), []

    def open_link():
        gate.wait(5)
        got.append(pair(fe, code)[0])
    threads = [threading.Thread(target=open_link) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert sorted(got) == [200, 401] and len(devices(fe)) == 1


def test_a_wrong_code_waits_the_pause_and_attempts_run_one_at_a_time(fe):
    fe.pair_delay_s = 0.25
    t0 = time.monotonic()
    assert pair(fe, "n" * 32)[0] == 401
    assert time.monotonic() - t0 >= 0.25
    got, t0 = [], time.monotonic()
    threads = [threading.Thread(target=lambda: got.append(pair(fe, "m" * 32)[0])) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert got == [401] * 3 and time.monotonic() - t0 >= 0.75          # never in parallel


def test_repeated_wrong_codes_tell_the_owner_once_then_every_code_waits(fe):
    good = mint(fe)[0]
    for _ in range(wf.PAIR_FAIL_NOTICE - 1):
        assert pair(fe, "w" * 32)[0] == 401
    assert fe.store.light_notices() == []
    for _ in range(wf.PAIR_FAIL_MAX - wf.PAIR_FAIL_NOTICE + 1):
        assert pair(fe, "w" * 32)[0] == 401
    notices = [n for n in fe.store.light_notices() if n["kind"] == wf.PAIR_FAILS_NOTICE]
    assert len(notices) == 1 and "No browser was paired" in notices[0]["text"]
    assert len(rows(fe, "SELECT 1 FROM messages WHERE text LIKE '%pairing codes that are not valid%'")) == 1
    # past the limit a code is not looked at, the good one too, until the window passes
    status, _h, body = pair(fe, good)
    assert status == 429 and "try again" in json.loads(body)["error"]
    assert pair(fe, "w" * 32)[0] == 429 and len(fe.store.light_notices()) == 1
    fe._pair_fails.clear()
    assert pair(fe, good)[0] == 200
    assert sum("not valid were tried" in ln for ln in log_lines(fe)) == 1


def test_a_new_code_ends_the_one_before_and_few_are_made_in_a_window(fe):
    first = mint(fe)[0]
    second = mint(fe)[0]
    assert rows(fe, "SELECT COUNT(*) FROM pair_codes WHERE used IS NULL") == [(1,)]
    assert pair(fe, first)[0] == 401 and pair(fe, second)[0] == 200
    for _ in range(wf.PAIR_MINT_MAX - 2):
        mint(fe)
    status, _h, body = owner(fe, "POST", "/api/pair/code", {})
    assert status == 429 and "too many pairing codes" in json.loads(body)["error"]
    assert rows(fe, "SELECT COUNT(*) FROM pair_codes WHERE used IS NULL") == [(1,)]   # the last stays
    # the command meets the same limit, in words
    with pytest.raises(wf.PairLimit, match="minute"):
        fe.new_pair_code("the command")


def test_a_clock_stepped_back_extends_no_code(fe, monkeypatch):
    real_time, real_mono = time.time, time.monotonic
    # the wall clock steps back an hour after the mint: the code is from "the future"
    code = mint(fe)[0]
    monkeypatch.setattr(wf.time, "time", lambda: real_time() - 3600)
    assert fe.store.spend_pair_code(code) is None
    monkeypatch.undo()
    # eleven minutes pass and the wall clock steps back five: the wall deadline alone would hold
    code = mint(fe)[0]
    monkeypatch.setattr(wf.time, "monotonic", lambda: real_mono() + 660)
    monkeypatch.setattr(wf.time, "time", lambda: real_time() + 360)
    assert fe.store.spend_pair_code(code) is None
    monkeypatch.undo()
    # the computer restarted (the monotonic clock began again): the code is ended
    code = mint(fe)[0]
    monkeypatch.setattr(wf.time, "monotonic", lambda: 3.0)
    assert fe.store.spend_pair_code(code) is None
    monkeypatch.undo()
    assert fe.store.spend_pair_code(code) is not None                   # untouched clocks: good


def test_a_restart_of_the_chat_ends_the_unspent_code(tmp_path):
    f = make(tmp_path)
    f.start()
    code = mint(f)[0]
    f.stop()
    g = make(tmp_path)
    g.start()
    try:
        assert pair(g, code)[0] == 401
        assert any("started" in ln and "ended" in ln for ln in log_lines(g))
    finally:
        g.stop()


def test_a_code_row_from_before_the_deadlines_is_refused(fe):
    code = "c" * 32
    with fe.store._lock, fe.store._conn:
        fe.store._conn.execute("INSERT INTO pair_codes(hash, expires, used) VALUES (?, ?, NULL)",
                               (wf._code_hash(code), time.time() + 500))
    assert pair(fe, code)[0] == 401


# the record, and the notice

def test_a_mint_and_a_pairing_each_write_one_line_and_never_the_code(fe, caplog):
    caplog.set_level(logging.INFO)
    code, _link, _exp = mint(fe)
    assert pair(fe, code)[0] == 200
    fe.new_pair_code("the command")
    lines = log_lines(fe)
    assert [("was made in Settings" in ln, "was paired" in ln, "was made in the command" in ln)
            for ln in lines] == [(True, False, False), (False, True, False), (False, False, True)]
    assert "Safari on iPhone" in lines[1] and "a code made in Settings" in lines[1]
    text = "\n".join(lines) + "\n".join(r.getMessage() for r in caplog.records)
    assert code not in text and wf._code_hash(code) not in text
    secret = rows(fe, "SELECT hash FROM pair_devices")[0][0]
    assert secret not in text
    path = fe.store_path.parent / wf.PAIR_LOG_FILE
    assert path.stat().st_mode & 0o777 == 0o600
    assert sum("web chat pairing:" in r.getMessage() for r in caplog.records) == 3


def test_the_owner_hears_of_each_pairing_once_with_the_step_to_undo_it(fe):
    paired(fe)
    notices = fe.store.light_notices()
    assert [n["kind"] for n in notices] == [wf.PAIRED_NOTICE]
    text = notices[0]["text"]
    assert "A browser (Safari on iPhone) was paired with" in text and "If that was not you" in text
    assert "Settings, then Paired browsers" in text and "Remove" in text
    posted = rows(fe, "SELECT text FROM messages WHERE text LIKE '%was paired with%'")
    assert posted == [(text,)]
    # a second pairing: one more of each; a refused code: none
    paired(fe)
    assert pair(fe, "z" * 32)[0] == 401
    assert len(fe.store.light_notices()) == 2
    assert rows(fe, "SELECT COUNT(*) FROM messages WHERE text LIKE '%was paired with%'") == [(2,)]


def test_the_light_has_plain_words_for_both_notices():
    import status_light as L
    for kind in (wf.PAIRED_NOTICE, wf.PAIR_FAILS_NOTICE):
        level, title, line, todo, push = L.NOTICE_WORDS[kind]
        assert level == "warn" and push and title and line and "Got it" in todo
    assert "Paired browsers" in L.NOTICE_WORDS[wf.PAIRED_NOTICE][3]


def test_a_label_names_families_and_never_the_header():
    assert wf.ua_label("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Chrome/150.0.0.0 Safari/537.36 "
                       "Edg/150.0.0.0") == "Edge on Mac"
    assert wf.ua_label("Mozilla/5.0 (Linux; Android 16) Chrome/150.0.0.0 Mobile Safari/537.36") == "Chrome on Android"
    assert wf.ua_label("") == "A browser" and wf.ua_label("x" * 5000) == "A browser"
    assert wf.ua_label("<script>alert(1)</script>") == "A browser"


# a pairing link in the chat

LINK_TEXTS = ("see {link} please", "{link}", "host.example.test:8444/chat/#tp={code}",
              "https://host.example.test:8444/chat/%23tp={code}")


def test_the_server_refuses_words_that_hold_a_pairing_link_and_ends_its_code(fe):
    got = []
    fe.registry.event("message")(got.append)
    m = json.loads(owner(fe, "POST", "/api/channels/main/messages", {"text": "An earlier message"})[2])
    time.sleep(0.2)
    got.clear()
    for shape in LINK_TEXTS:
        code, link, _exp = mint(fe)
        text = shape.format(link=link, code=code)
        status, _h, body = owner(fe, "POST", "/api/channels/main/messages", {"text": text})
        assert status == 400 and json.loads(body)["error"] == wf.PAIR_LINK_REFUSED, shape
        assert pair(fe, code)[0] == 401, shape                           # the code no longer works
        fe._pair_fails.clear()
    code, link, _exp = mint(fe)
    assert owner(fe, "PATCH", f"/api/messages/main/{m['id']}", {"text": f"now {link}"})[0] == 400
    code2, link2, _exp = mint(fe)
    body, ctype = multipart({"text": f"with a file {link2}", "file": ("a.txt", "text/plain", b"hello")})
    assert owner(fe, "POST", "/api/channels/main/files", raw=body, headers={"Content-Type": ctype})[0] == 400
    time.sleep(0.2)
    assert got == []                                                     # nothing reached the bot
    db = sqlite3.connect(fe.store_path)
    try:
        dump = "\n".join(db.iterdump())
    finally:
        db.close()
    assert "tp=" not in dump and code not in dump and code2 not in dump
    assert any("typed into the chat" in ln and "code was ended" in ln for ln in log_lines(fe))
    assert not any(code in ln or code2 in ln for ln in log_lines(fe))
    # the pairing route, open to anyone, ends no code and writes no line for a link in its body
    with fe.store._lock, fe.store._conn:
        fe.store._conn.execute("DELETE FROM meta WHERE key='pair_mints'")   # a new ten minutes
    code, link, _exp = mint(fe)
    before = len(log_lines(fe))
    assert call(fe, "POST", "/api/pair", {"token": link})[0] == 401
    assert len(log_lines(fe)) == before and pair(fe, code)[0] == 200
    # plain words pass
    assert owner(fe, "POST", "/api/channels/main/messages", {"text": "the step tp=1 is next #tp"})[0] == 200


def test_every_reader_that_leaves_out_a_sign_in_address_leaves_out_a_pairing_link():
    import signin_addresses as A

    from botcore.chat import owner_text
    code = "Zm9vYmFyYmF6cXV4LW1hZGUtdXAtY29kZQ"
    for shape in LINK_TEXTS:
        text = shape.format(link=f"{PUBLIC_URL}/#tp={code}", code=code)
        assert A.has_pair_link(text), shape
        out = A.redact(text)
        assert code not in out and A.PAIR_LEFT_OUT in out, shape
        assert code not in owner_text.keep(text)                         # the store's own filter
    assert A.redact("see <https://host.example.test/chat/#tp=%s|the link>" % code).count(code) == 0
    both = A.redact(f"http://localhost:8400/?code=abc&state=xyz and {PUBLIC_URL}/#tp={code}")
    assert A.LEFT_OUT in both and A.PAIR_LEFT_OUT in both and code not in both and "abc" not in both
    for plain in ("the step tp=1 is next", "a #tp tag", "", "https://example.test/#top=1"):
        assert A.redact(plain) == plain and not A.has_pair_link(plain)
    assert A.PAIR_LINK_RE.pattern.count("tp=") == 1 and wf.PAIR_CODE_FRAGMENT == "tp"


# the command's store, checked as the server's is

def test_no_code_is_made_or_spent_where_the_server_would_not_serve(tmp_path, monkeypatch):
    f = make(tmp_path)
    f.start()
    try:
        code = mint(f)[0]
        # the owner's command opens the same store writer-only: start() checks nothing there
        w = wf.WebFrontend.from_config({"port": 0, "public_url": PUBLIC_URL},
                                       store_path=f.store_path, writer_only=True, trusted_config=True)
        w.start()
        try:
            assert w.new_pair_code("the command")[1].startswith(PUBLIC_URL)
            (tmp_path / "priv").chmod(0o755)                              # others may now look inside
            with pytest.raises(chat.ChatError, match="no pairing code was made: .*priv"):
                w.new_pair_code("the command")
            script = _script()
            monkeypatch.setattr(script.chat, "owner_web", lambda: w)
            out = _Terminal()
            assert script.main([], out=out) == 2 and "tp=" not in out.getvalue()
            assert pair(f, code)[0] == 409                                # nor spent, by the server
        finally:
            w.stop()
        # a chat block that is not the owner's: no code either
        u = wf.WebFrontend.from_config({"port": 0}, store_path=f.store_path, writer_only=True)
        u.start()
        try:
            with pytest.raises(chat.ChatError, match="owner-private chat.json"):
                u.new_pair_code("the command")
            with pytest.raises(chat.ChatError, match="pairing is off"):
                u.pair_browser("q" * 32)
        finally:
            u.stop()
    finally:
        (tmp_path / "priv").chmod(0o700)
        f.stop()


def test_a_live_code_is_not_spent_while_the_store_is_open_to_others(fe):
    code = mint(fe)[0]
    fe.store_path.parent.chmod(0o755)
    try:
        status, _h, body = pair(fe, code)
        assert status == 409 and "pairing is off" in json.loads(body)["error"]
    finally:
        fe.store_path.parent.chmod(0o700)
    assert pair(fe, code)[0] == 200                                      # it was not burnt by the refusal
