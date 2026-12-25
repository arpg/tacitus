"""Each server Tacitus runs starts without a lookup of its own address's name.

`http.server.HTTPServer` calls `socket.getfqdn` while it binds, which can
hold a start for half a minute. Here the lookup raises, each server starts,
and `server_name` and `server_port` are still set. The project board's own
start is in tests/test_dashboard_bind.py.
"""
import socket
import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for folder in ("relay", "scripts/install", "preprocessor"):
    sys.path.insert(0, str(ROOT / folder))


def _relay(_tmp, _mp):
    import relay_server
    return relay_server.RelayHTTPServer(("127.0.0.1", 0), relay_server.Relay(relay_server.Limits()))


def _setup_page(tmp, _mp):
    import setup_web
    return setup_web.make_server(tmp, port=0, token="made-up-token", tz="UTC")


def _tool_gateway(_tmp, mp):
    import tool_gateway
    mp.setattr(tool_gateway._rl, "config", lambda: {"endpoint": "http://127.0.0.1:9", "model": "m"})
    mp.setattr(tool_gateway, "token", lambda: "made-up-token")
    return tool_gateway.make_server(0)


def _draft_review(_tmp, _mp):
    import draft_review
    return draft_review.make_server(0, items=[], tok="made-up-token", owner_login="kit@example.edu")


def _voice_eval(_tmp, _mp):
    import voice_eval
    return voice_eval.make_server(0, pairs=[], tok="made-up-token", owner_login="kit@example.edu")


def _web_chat(_tmp, _mp):
    from chat import web_frontend
    return web_frontend._Server(("127.0.0.1", 0), web_frontend._Handler)


def _local_http(_tmp, _mp):
    import local_http
    return local_http.LocalHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)


@pytest.mark.parametrize("make", [_relay, _setup_page, _tool_gateway, _draft_review, _voice_eval,
                                  _web_chat, _local_http], ids=lambda f: f.__name__.strip("_"))
def test_a_server_starts_without_a_name_lookup(make, tmp_path, monkeypatch):
    def lookup(*_a):
        raise AssertionError("a name lookup while binding")

    monkeypatch.setattr(socket, "getfqdn", lookup)
    srv = make(tmp_path, monkeypatch)
    try:
        assert srv.server_port > 0
        assert (srv.server_name, srv.server_port) == srv.socket.getsockname()
    finally:
        srv.server_close()


def test_the_web_chat_on_an_ipv6_address_keeps_its_name_and_port(monkeypatch):
    from chat import web_frontend
    monkeypatch.setattr(socket, "getfqdn", lambda *_a: pytest.fail("a name lookup while binding"))
    try:
        srv = web_frontend._Server6(("::1", 0), web_frontend._Handler)
    except OSError as e:
        pytest.skip(f"no IPv6 loopback here: {e}")
    try:
        assert (srv.server_name, srv.server_port) == srv.socket.getsockname()[:2]
    finally:
        srv.server_close()
