"""One-time pairing codes for the web chat (docs/webchat.md, Pairing): a
code good once, for ten minutes, made only by the owner (the owner's own
web chat, or scripts/webchat-pair.py in the owner's terminal), kept as a
hash only, never logged; a link that carries it, and a QR code of exactly
that link. A code gives the browser a cookie of its own, which the owner
removes alone under Settings, Paired browsers; each code made and each
pairing is on record, and the owner hears of a pairing. Made-up values
only."""
from __future__ import annotations

import http.client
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
from chat.cards import CardAction  # noqa: E402
from chat import web_frontend as wf  # noqa: E402
from test_web_frontend import (PUBLIC_HOST, PUBLIC_ORIGIN, PUBLIC_URL, Stream, call, card, catcher, make,  # noqa: E402
                               multipart, owner)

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


def as_browser(cookie: dict) -> dict:
    """The headers of a change from a browser that holds only `cookie`."""
    return {**cookie, "Origin": PUBLIC_ORIGIN, "Host": PUBLIC_HOST}


def stream_of(f, cookie: dict) -> Stream:
    """An event stream opened with a cookie alone (Stream signs in by the header)."""
    s = Stream.__new__(Stream)
    s.conn = http.client.HTTPConnection("127.0.0.1", f.port, timeout=5)
    s.conn.request("GET", f"{f.base_path}/api/events", headers=cookie)
    s.resp = s.conn.getresponse()
    assert s.resp.status == 200
    s.lines(lambda seen: "retry: 3000" in seen)
    return s


def ends(s: Stream, within: float = 5.0) -> bool:
    """Whether the server closes the stream within `within` seconds."""
    until = time.monotonic() + within
    try:
        while time.monotonic() < until:
            if s.resp.fp.readline() == b"":
                return True
    except OSError:
        return False
    return False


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
    """The store removes with a browser each one paired from a code made in
    it. No route makes such a code (the test below); the store's rule holds
    whoever writes the row."""
    first = paired(fe)
    root = devices(fe)[0]["id"]
    child_code = fe.new_pair_code("Settings", by=root)[0]
    status, h, _b = pair(fe, child_code)
    second = {"Cookie": f"ea_web={cookie_of(h)}"}
    child = next(d["id"] for d in devices(fe) if d["parent"] == root)
    waiting = fe.new_pair_code("Settings", by=child)[0]
    assert status == 200 and len(devices(fe)) == 2
    assert fe.store.pair_device_family(root) == {root, child}
    assert fe.store.pair_device_family(child) == {child} and fe.store.pair_device_family("0" * 16) == set()
    assert len(json.loads(owner(fe, "POST", "/api/pair/devices/remove", {"device": root})[2])["removed"]) == 2
    assert call(fe, "GET", "/api/me", headers=first)[0] == 401
    assert call(fe, "GET", "/api/me", headers=second)[0] == 401
    assert pair(fe, waiting)[0] == 401                                  # the code made in it is ended


def test_a_browser_paired_with_a_code_has_less_than_the_owners_own_sign_in(fe):
    """What makes, widens or removes access needs the sign-in on the
    owner's network or the pairing token: a browser paired with a code by
    mistake leaves nothing behind once it is removed."""
    saved = []

    class Page:
        def get(self):
            return {"shown": True}

        def save(self, body):
            saved.append(body)
            return {"saved": True}
    fe.settings_pages["page"] = Page()
    phone = paired(fe)
    laptop = paired(fe, agent="Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0")
    ids = {d["label"]: d["id"] for d in devices(fe)}
    mine, other = ids["Safari on iPhone"], ids["Firefox on Linux"]
    me = json.loads(call(fe, "GET", "/api/me", headers=phone)[2])
    assert (me["code_paired"], me["pair_codes"], me["owner_routes"]) == (True, False, "none")
    assert json.loads(owner(fe, "GET", "/api/me")[2])["code_paired"] is False
    before = rows(fe, "SELECT hash FROM pair_codes WHERE used IS NULL")
    refused = (("/api/pair/code", {}), ("/api/pair/devices/remove", {"device": other}),
               ("/api/relay/pair", {}), ("/api/relay/handoff", {}),
               ("/api/relay/approve", {"device": "0123456789abcdef"}),
               ("/api/relay/revoke", {"device": "0123456789abcdef"}), ("/api/settings/page", {"x": 1}))
    for path, body in refused:
        status, _h, out = call(fe, "POST", path, body, headers=as_browser(phone))
        assert status == 403 and "paired with a one-time code" in json.loads(out)["error"], path
    assert saved == [] and rows(fe, "SELECT hash FROM pair_codes WHERE used IS NULL") == before
    assert call(fe, "GET", "/api/me", headers=laptop)[0] == 200          # the other browser stays
    # it reads what the owner reads, chats, and the token and the header keep every right
    assert call(fe, "GET", "/api/settings/page", headers=phone)[0] == 200
    assert call(fe, "GET", "/api/relay/status", headers=phone)[0] == 200
    assert call(fe, "POST", "/api/channels/main/messages", {"text": "hello"}, headers=as_browser(phone))[0] == 200
    token = {"Cookie": f"ea_web={fe.pair_token()}"}
    assert call(fe, "POST", "/api/settings/page", {"x": 1}, headers=as_browser(token))[0] == 200
    assert call(fe, "POST", "/api/pair/code", {}, headers=as_browser(token))[0] == 200
    assert owner(fe, "POST", "/api/settings/page", {"x": 2})[0] == 200 and len(saved) == 2
    # and it signs itself out
    status, _h, out = call(fe, "POST", "/api/pair/devices/remove", {"device": mine}, headers=as_browser(phone))
    assert status == 200 and json.loads(out) == {"removed": [mine]}
    assert call(fe, "GET", "/api/me", headers=phone)[0] == 401


def test_a_cookie_with_a_known_id_and_another_secret_is_refused(fe):
    phone = paired(fe)
    did, secret = wf.DEVICE_COOKIE_RE.fullmatch(phone["Cookie"].split("=", 1)[1]).groups()
    assert [d["id"] for d in devices(fe)] == [did]                       # the id is no secret: the list shows it
    other = wf.secrets.token_urlsafe(32)
    assert len(other) == len(secret)
    for value in (f"dv1.{did}.{other}", f"dv1.{did}.{secret[:-1]}", f"dv1.{did}.", f"dv1.{did}",
                  f"dv1.{did}.{secret}x", f"dv1.{did.upper()}.{secret}", f"dv2.{did}.{secret}",
                  f"dv1.{'0' * 16}.{secret}", f"x{phone['Cookie'].split('=', 1)[1]}", "dv1..", did, secret):
        assert call(fe, "GET", "/api/me", headers={"Cookie": f"ea_web={value}"})[0] == 401, value
    # a row kept under another token's hash: its right secret is refused too
    with fe.store._lock, fe.store._conn:
        fe.store._conn.execute("UPDATE pair_devices SET token='another'")
    assert call(fe, "GET", "/api/me", headers=phone)[0] == 401
    with fe.store._lock, fe.store._conn:
        fe.store._conn.execute("UPDATE pair_devices SET token=?", (fe.pair_hash(),))
    assert call(fe, "GET", "/api/me", headers=phone)[0] == 200


def test_removing_a_browser_ends_its_open_stream_and_no_other(fe):
    phone = paired(fe)
    laptop = paired(fe, agent="Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0")
    ids = {d["label"]: d["id"] for d in devices(fe)}
    gone, kept, token = stream_of(fe, phone), stream_of(fe, laptop), stream_of(fe, {"Cookie": f"ea_web={fe.pair_token()}"})
    try:
        assert owner(fe, "POST", "/api/pair/devices/remove", {"device": ids["Safari on iPhone"]})[0] == 200
        assert ends(gone, wf.GONE_CHECK_S + 4)
        fe.post("main", "after the removal")
        for s in (kept, token):
            assert json.loads(s.events(1)[0]["data"])["text"] == "after the removal"
    finally:
        for s in (gone, kept, token):
            s.close()


def test_a_removed_browsers_stream_ends_while_events_keep_coming(fe, monkeypatch):
    """A busy chat (an event well inside each check interval) does not keep
    a removed browser reading; nor does a replaced token."""
    monkeypatch.setattr(wf, "GONE_CHECK_S", 0.3)
    stop = threading.Event()

    def busy():
        while not stop.is_set():
            fe.post("main", "more")
            time.sleep(0.03)
    t = threading.Thread(target=busy)
    t.start()
    try:
        phone = paired(fe)
        s = stream_of(fe, phone)
        s.events(3)
        assert owner(fe, "POST", "/api/pair/devices/remove", {"device": devices(fe)[0]["id"]})[0] == 200
        assert ends(s, 4)
        s.close()
        laptop = paired(fe)
        s = stream_of(fe, laptop)
        s.events(3)
        fe.pair_token_file.write_text("a-new-token-of-the-owner-0123456789\n")
        assert ends(s, 4)
        s.close()
    finally:
        stop.set()
        t.join(5)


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


def test_repeated_wrong_codes_tell_the_owner_once_and_close_nothing(fe, monkeypatch):
    good = mint(fe)[0]
    phone = paired(fe)
    for n in fe.store.light_notices():
        fe.store.light_notice_read(n["id"])
    for _ in range(wf.PAIR_FAIL_NOTICE - 1):
        assert pair(fe, "w" * 32)[0] == 401
    assert fe.store.light_notices() == []

    def fails():
        return [n for n in fe.store.light_notices(unread=False) if n["kind"] == wf.PAIR_FAILS_NOTICE]
    for _ in range(40):
        assert pair(fe, "w" * 32)[0] == 401                              # never a 429: nothing closes
    assert len(fails()) == 1 and "No browser was paired" in fails()[0]["text"]
    assert len(rows(fe, "SELECT 1 FROM messages WHERE text LIKE '%pairing codes that are not valid%'")) == 1
    counted = [ln for ln in log_lines(fe) if "not valid were tried" in ln]
    assert len(counted) == 1 and f"{wf.PAIR_FAIL_NOTICE} since the web chat started" in counted[0]
    # every way in still works: a good code, the token, a paired browser, the header
    good = mint(fe)[0]
    assert pair(fe, good)[0] == 200
    assert call(fe, "POST", "/api/pair", {"token": fe.pair_token()})[0] == 200
    assert call(fe, "GET", "/api/me", headers=phone)[0] == 200
    assert owner(fe, "GET", "/api/me")[0] == 200
    # the next window, a day on: the log counts again, the unread notice stands alone
    real = time.monotonic
    with fe.store._lock, fe.store._conn:
        fe.store._conn.execute("UPDATE light_notices SET at=at-?", (wf.PAIR_FAIL_NOTICE_EVERY_S + 1,))
    monkeypatch.setattr(wf.time, "monotonic", lambda: real() + wf.PAIR_FAIL_WINDOW_S + 1)
    for _ in range(wf.PAIR_FAIL_NOTICE):
        assert pair(fe, "w" * 32)[0] == 401
    counted = [ln for ln in log_lines(fe) if "not valid were tried" in ln]
    assert len(counted) == 2 and f"{44 + wf.PAIR_FAIL_NOTICE} since the web chat started" in counted[1]
    assert len(fails()) == 1
    # read, and the same day: still one. A day later: one more.
    fe.store.light_notice_read(fails()[0]["id"])
    with fe.store._lock, fe.store._conn:
        fe.store._conn.execute("UPDATE light_notices SET at=at+?", (wf.PAIR_FAIL_NOTICE_EVERY_S + 1,))
    monkeypatch.setattr(wf.time, "monotonic", lambda: real() + 2 * (wf.PAIR_FAIL_WINDOW_S + 1))
    for _ in range(wf.PAIR_FAIL_NOTICE):
        assert pair(fe, "w" * 32)[0] == 401
    assert len(fails()) == 1
    with fe.store._lock, fe.store._conn:
        fe.store._conn.execute("UPDATE light_notices SET at=at-?", (wf.PAIR_FAIL_NOTICE_EVERY_S + 1,))
    monkeypatch.setattr(wf.time, "monotonic", lambda: real() + 3 * (wf.PAIR_FAIL_WINDOW_S + 1))
    for _ in range(wf.PAIR_FAIL_NOTICE):
        assert pair(fe, "w" * 32)[0] == 401
    assert len(fails()) == 2
    assert len(rows(fe, "SELECT 1 FROM messages WHERE text LIKE '%pairing codes that are not valid%'")) == 2


def test_the_owners_notices_go_out_once_the_pairing_lock_is_free(fe, monkeypatch):
    held = []
    real = fe._pair_tell
    monkeypatch.setattr(fe, "_pair_tell", lambda kind, text: (held.append((kind, fe._pair_lock.locked())),
                                                              real(kind, text)))
    paired(fe)
    for _ in range(wf.PAIR_FAIL_NOTICE):
        assert pair(fe, "w" * 32)[0] == 401
    assert held == [(wf.PAIRED_NOTICE, False), (wf.PAIR_FAILS_NOTICE, False)]


def test_the_code_is_spent_and_the_browser_kept_in_one_step(fe, monkeypatch):
    store = fe.store
    # the browser's row fails: the code is not spent
    code = mint(fe)[0]
    real = store._add_pair_device
    monkeypatch.setattr(store, "_add_pair_device", lambda *a: (_ for _ in ()).throw(sqlite3.OperationalError("full")))
    with pytest.raises(sqlite3.OperationalError):
        store.pair_with_code(code, "A browser", fe.pair_hash())
    monkeypatch.setattr(store, "_add_pair_device", real)
    assert rows(fe, "SELECT used FROM pair_codes") == [(None,)] and devices(fe) == []
    # no token hash (the token file could not be read): nothing is spent, no row is dropped
    phone = paired(fe)
    code = mint(fe)[0]
    assert store.pair_with_code(code, "A browser", "") is None
    with pytest.raises(ValueError):
        store.add_pair_device("A browser", "Settings", token="")
    assert len(devices(fe)) == 1 and call(fe, "GET", "/api/me", headers=phone)[0] == 200
    assert pair(fe, code)[0] == 200
    # a code made in a browser that is gone pairs nothing
    root = devices(fe)[-1]["id"]
    code = fe.new_pair_code("Settings", by=root)[0]
    with store._lock, store._conn:
        store._conn.execute("DELETE FROM pair_devices WHERE id=?", (root,))
    before = len(devices(fe))
    assert pair(fe, code)[0] == 401 and len(devices(fe)) == before
    assert store.add_pair_device("A browser", "Settings", parent=root, token=fe.pair_hash()) is None
    # a row whose parent aged out goes with it
    old = store.add_pair_device("Old", "Settings", token=fe.pair_hash())[0]
    kid = store.add_pair_device("Kid", "Settings", parent=old, token=fe.pair_hash())[0]
    with store._lock, store._conn:
        store._conn.execute("UPDATE pair_devices SET created=created-? WHERE id=?", (wf.COOKIE_MAX_AGE + 1, old))
    store.add_pair_device("New", "Settings", token=fe.pair_hash())
    assert rows(fe, "SELECT COUNT(*) FROM pair_devices WHERE id IN (?, ?)", old, kid) == [(0,)]


def test_a_column_another_process_added_first_is_no_error(tmp_path):
    db = sqlite3.connect(tmp_path / "s.sqlite")
    try:
        db.execute("CREATE TABLE t(a TEXT)")
        wf._add_column(db, "t", "b REAL")
        wf._add_column(db, "t", "b REAL")                                 # the other process won the race
        assert [r[1] for r in db.execute("PRAGMA table_info(t)")] == ["a", "b"]
        with pytest.raises(sqlite3.OperationalError):
            wf._add_column(db, "missing", "b REAL")                       # any other failure is one
    finally:
        db.close()
    src = (ROOT / "botcore" / "botcore" / "chat" / "web_frontend.py").read_text()
    assert src.count("ADD COLUMN") == 1                                   # every added column goes through it


def test_a_store_opened_twice_at_once_after_an_update_starts_both(tmp_path, monkeypatch):
    """Two processes open a store from before the pairing columns in the
    same moment: each sees the columns missing, and both start."""
    path = tmp_path / "priv" / "webchat.sqlite"
    wf.WebStore(path).close()
    db = sqlite3.connect(path)
    try:
        db.execute("DROP TABLE pair_codes")
        db.execute("CREATE TABLE pair_codes(hash TEXT PRIMARY KEY, expires REAL, used REAL)")
        db.commit()
    finally:
        db.close()
    real, late = wf._add_column, []

    def racing(conn, table, column):
        if table == "pair_codes" and not late:
            late.append(1)
            other = sqlite3.connect(path)
            try:
                other.execute(f"ALTER TABLE {table} ADD COLUMN {column}")
                other.commit()
            finally:
                other.close()
        real(conn, table, column)
    monkeypatch.setattr(wf, "_add_column", racing)
    store = wf.WebStore(path)
    try:
        assert late and store.add_pair_code("c" * 32, via="Settings") > time.time()
    finally:
        store.close()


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


def test_only_the_owners_words_are_checked_for_a_pairing_link(fe):
    """The line typed on a card is the owner's words; a value the app or
    the assistant made is not, so a button whose value holds a link-shaped
    string still works, and ends no code."""
    got, ev = catcher(fe)
    code, link, _exp = mint(fe)
    ref = fe.post_card("dm", card(actions=[CardAction("approve_send", "Draft it", {"row": link}, "primary",
                                                         "draft", ask="what the reply must say")]))
    path = f"/api/cards/dm/{ref.id}/actions"
    assert owner(fe, "POST", path, {"action_id": "approve_send", "selected": link})[0] == 200
    assert ev.wait(5) and got[-1].value == {"row": link}
    assert owner(fe, "POST", "/api/diag", {"entries": [{"saw": link}]})[0] == 200
    assert rows(fe, "SELECT COUNT(*) FROM pair_codes WHERE used IS NULL") == [(1,)]
    status, _h, body = owner(fe, "POST", path, {"action_id": "approve_send", "text": f"say {link}"})
    assert status == 400 and json.loads(body)["error"] == wf.PAIR_LINK_REFUSED
    assert pair(fe, code)[0] == 401


def test_the_pairing_log_keeps_its_mode_and_takes_one_link_line_a_minute(fe, monkeypatch):
    path = fe.store_path.parent / wf.PAIR_LOG_FILE
    mint(fe)
    path.chmod(0o644)
    for _ in range(5):
        assert owner(fe, "POST", "/api/channels/main/messages",
                     {"text": f"{PUBLIC_URL}/#tp={'k' * 32}"})[0] == 400
    assert path.stat().st_mode & 0o777 == 0o600
    assert sum("typed into the chat" in ln for ln in log_lines(fe)) == 1
    real = time.monotonic
    monkeypatch.setattr(wf.time, "monotonic", lambda: real() + wf.PAIR_LINK_LINE_EVERY_S + 1)
    assert owner(fe, "POST", "/api/channels/main/messages", {"text": f"{PUBLIC_URL}/#tp={'k' * 32}"})[0] == 400
    assert sum("typed into the chat" in ln for ln in log_lines(fe)) == 2
    monkeypatch.undo()
    # many writers at once, across a rotation: no line is lost to a second rotation
    monkeypatch.setattr(wf, "PAIR_LOG_MAX_BYTES", 2000)
    threads = [threading.Thread(target=lambda i=i: [fe._pair_audit(f"line {i}-{j} " + "x" * 40) for j in range(40)])
               for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    kept = path.read_text() + path.with_name(path.name + ".1").read_text()
    assert path.stat().st_size <= 2000 + 200 and path.with_name(path.name + ".1").stat().st_size > 2000
    assert all(ln.endswith("x" * 40) for ln in kept.splitlines() if "line " in ln)


def test_redacting_a_long_run_takes_time_in_proportion_to_its_length():
    import signin_addresses as A
    code = "Zm9vYmFyYmF6cXV4LW1hZGUtdXAtY29kZQ"
    blobs = ("tp=" + "a" * 200_000, "smtp=" + "b" * 200_000 + " http=x", "x" * 200_000 + "#tp=short",
             ("#tp=" + "a" * 15) * 10_000, "%23" * 60_000 + "tp=", "a" * 200_000 + "#tp=" + code,
             ("#tp=" + code) * 5_000, "#tp=" * 50_000)
    t0 = time.monotonic()
    out = [A.redact(b) for b in blobs]
    assert time.monotonic() - t0 < 2.0                                    # the pattern it replaces took minutes
    assert out[:5] == list(blobs[:5]) and out[7] == blobs[7]
    assert out[5] == A.PAIR_LEFT_OUT and out[6] == A.PAIR_LEFT_OUT and code not in out[5] + out[6]
    assert not A.has_pair_link(blobs[0]) and A.has_pair_link(blobs[5])
    # the address before the fragment goes with it, back to the nearest space, quote or bracket
    assert A.redact(f"a https://h.example.test/chat/#tp={code} b") == f"a {A.PAIR_LEFT_OUT} b"
    assert A.redact(f"two {PUBLIC_URL}/#tp={code} and {PUBLIC_URL}/%23tp={code}.") == \
        f"two {A.PAIR_LEFT_OUT} and {A.PAIR_LEFT_OUT}."
    assert A.redact(f'"x#tp={code}"') == f'"{A.PAIR_LEFT_OUT}"'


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
    # the bot and the web chat read the same code out of one text, however long its run
    for run in ("a" * 15, code, "b" * 128, "c" * 129, "d" * 500):
        text = f"see {PUBLIC_URL}/#tp={run} now"
        assert A.pair_codes(text) == wf.PAIR_LINK_RE.findall(text), len(run)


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
        # a caller who is not signed in learns that, never the reason: it names paths
        assert status == 409 and json.loads(body) == {"error": wf.PAIR_OFF}
        assert str(fe.store_path.parent) in (fe.pair_refusal() or "") and "priv" not in body.decode()
    finally:
        fe.store_path.parent.chmod(0o700)
    assert pair(fe, code)[0] == 200                                      # it was not burnt by the refusal
