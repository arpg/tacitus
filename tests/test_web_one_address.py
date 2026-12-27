"""One install, one address (docs/webchat.md, A passkey for Send): the app's
page asked for by another name of the bot goes to public_url before the app
loads, and the app knows where the owner's passkeys work, so a Send on
another address (the relay's copy, the hosted copy) says where and sends
nothing there. Made-up hosts only."""
from __future__ import annotations

import http.client
import json
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))
sys.path.insert(0, str(ROOT / "tests"))

from test_web_frontend import PUBLIC_HOST, PUBLIC_URL, make, owner  # noqa: E402

NAV = {"Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}


@pytest.fixture
def fe(tmp_path):
    (tmp_path / "webui").mkdir()
    (tmp_path / "webui" / "index.html").write_text("<!doctype html><title>t</title>")
    f = make(tmp_path)
    f.start()
    yield f
    f.stop()


def get(f, path, headers):
    c = http.client.HTTPConnection("127.0.0.1", f.port, timeout=5)
    try:
        c.request("GET", path, headers=headers)
        r = c.getresponse()
        return r.status, r.getheader("Location") or "", r.read()
    finally:
        c.close()


@pytest.mark.parametrize("host", ["localhost:{port}", "127.0.0.1:{port}", "[::1]:{port}",
                                  "host.example.test.:8444", "host:8444"])
def test_another_name_of_the_bot_goes_to_its_one_address(fe, host):
    status, to, _ = get(fe, "/chat/?pair=1", {**NAV, "Host": host.format(port=fe.port)})
    assert (status, to) == (302, f"{PUBLIC_URL}/?pair=1")
    status, to, _ = get(fe, "/chat/index.html", {**NAV, "Host": host.format(port=fe.port)})
    assert (status, to) == (302, f"{PUBLIC_URL}/index.html")


def test_the_one_address_itself_and_what_is_not_a_page_load_stay(fe):
    assert get(fe, "/chat/", {**NAV, "Host": PUBLIC_HOST})[0] == 200                   # its own name
    assert get(fe, "/chat/", {"Host": f"127.0.0.1:{fe.port}"})[0] == 200               # a script's fetch, the relay client's
    assert get(fe, "/chat/app.js", {**NAV, "Host": f"localhost:{fe.port}"})[0] != 302    # a file, not the page
    assert get(fe, "/chat/api/me", {**NAV, "Host": f"localhost:{fe.port}"})[0] != 302
    assert get(fe, "/chat/", {**NAV, "Host": "evil.example.test:8444"})[0] == 200      # another name: not ours to send on
    assert get(fe, "/chat/", {**NAV, "Host": "host.example.test:9999"})[0] == 200


def test_no_redirect_without_an_https_address(tmp_path):
    f = make(tmp_path, public_url="http://host.example.test:8470/chat")
    assert f.canonical_page(f"localhost:{f.port}", "/", "") == ""
    f = make(tmp_path, public_url="")
    assert f.canonical_page(f"localhost:{f.port}", "/", "") == ""


def test_the_relay_and_the_hosted_copy_are_never_this_servers_names(tmp_path):
    f = make(tmp_path)
    for host in ("relay.example.net", "relay.example.net:443", "copies.example.org"):
        assert f.canonical_page(host, "/", "") == ""


def test_me_names_where_the_passkeys_work_with_the_app_there(fe):
    assert "passkeys" not in json.loads(owner(fe, "GET", "/api/me")[2])
    fe.relay = types.SimpleNamespace(relay_url="https://relay.example.net", hosted_app="https://copies.example.org/")
    fe.passkey_origins = lambda: ["https://host.example.test:8444", "https://relay.example.net",
                                  "https://copies.example.org", "https://other.example.org"]
    try:
        got = json.loads(owner(fe, "GET", "/api/me")[2])["passkeys"]
    finally:
        fe.relay = None
    assert got == [{"origin": "https://host.example.test:8444", "app": f"{PUBLIC_URL}/"},
                   {"origin": "https://relay.example.net", "app": "https://relay.example.net/"},
                   {"origin": "https://copies.example.org", "app": "https://copies.example.org/"},
                   {"origin": "https://other.example.org", "app": "https://other.example.org/"}]


# -- the bot's record of where the passkeys work ------------------------------

@pytest.fixture
def page(tmp_path, monkeypatch):
    import gate_passkey_page as gp
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    state = {"keys": 1}
    monkeypatch.setattr(gp.gate, "needs_proof", lambda: state["keys"] > 0)
    monkeypatch.setattr(gp.gate, "on", lambda: True)
    monkeypatch.setattr(gp.gate, "info", lambda fresh=False: {"passkeys": state["keys"], "pass_hours": 0})
    return gp, state, priv


def test_a_request_to_sign_leaves_where_the_passkeys_work_and_nothing_else(page, monkeypatch):
    gp, state, priv = page
    assert gp.origins() == []
    monkeypatch.setattr(gp.gate, "challenge", lambda items, after: {"challenge": "c", "keys": [
        {"id": "a2V5", "rp_id": "host.example.test", "origin": "https://Host.example.test:8444"},
        {"id": "b2V5", "rp_id": "x", "origin": "http://plain.example.test"}]})
    monkeypatch.setattr(gp, "items_for", lambda *a: ([{"id": "AAMkD=", "fingerprint": "f"}], None))
    got = gp.tap("approve_send", {"draft_id": "AAMkD="}, "w1", None, confirms=dict, batches=dict)
    assert got["ask"]["keys"][0]["origin"] == "https://Host.example.test:8444"
    assert gp.origins() == ["https://host.example.test:8444"]
    kept = json.loads((priv / gp.ORIGINS).read_text())
    assert set(kept) == {"origins", "at"}                    # no key id, no key
    assert gp.PasskeySettings(types.SimpleNamespace(owner_id="owner")).get()["origins"] == ["https://host.example.test:8444"]
    state["keys"] = 0
    assert gp.origins() == []                                # no passkey installed: nothing to say


def test_settings_is_told_when_the_gate_cannot_use_its_passkey_file(page, monkeypatch):
    gp, _state, _priv = page
    settings = gp.PasskeySettings(types.SimpleNamespace(owner_id="owner"))
    assert settings.get()["unusable"] is False
    monkeypatch.setattr(gp.gate, "info", lambda fresh=False: {"passkeys": 0, "passkeys_unusable": True})
    got = settings.get()
    assert got["unusable"] is True and got["status_command"].endswith("--status")
