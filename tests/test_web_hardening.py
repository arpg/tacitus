"""The web chat's hardening (docs/security-model.md, Web chat): who may call the
API (Host, Sec-Fetch-Site, Origin), who the owner is (the login header only
from tailscaled's own connection), what the bot serves at all (a trusted
chat block, private files outside the resident's tree), how bodies and
pairing are bounded, the push subscriptions' life, and where the owner's
web messages are known from."""
from __future__ import annotations

import errno
import ipaddress
import json
import logging
import os
import shutil
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))
sys.path.insert(0, str(ROOT / "tests"))

import chat as chat_pkg  # noqa: E402
from chat import ChatError  # noqa: E402
from chat import web_frontend as wf  # noqa: E402
from chat.cards import CardAction, ConfirmationCard  # noqa: E402
from chat.memory_frontend import MemoryFrontend  # noqa: E402
from chat.shadow_frontend import WEB_PREFIX, ShadowFrontend, _to_mrkdwn  # noqa: E402
from chat.types import InboundMessage, MessageRef  # noqa: E402
from chat.web_frontend import WebFrontend  # noqa: E402
from test_web_frontend import (  # noqa: E402
    LOGIN, OWNER_H, PUBLIC_HOST, PUBLIC_ORIGIN, PUBLIC_URL, call, make, owner)

wp = wf.web_push
ts = wf.tailnet_source
# The real readers: conftest puts stand-ins in their place as the module
# loads, and keeps these.
REAL = getattr(ts, "_REAL", {"read_facts": ts.read_facts, "daemon_main_pids": ts.daemon_main_pids,
                             "unit_show": ts.unit_show})
REAL_READ_FACTS = REAL["read_facts"]
REAL_MAIN_PIDS = REAL["daemon_main_pids"]
REAL_UNIT_SHOW = REAL["unit_show"]


@pytest.fixture
def fe(tmp_path):
    f = make(tmp_path)
    f.start()
    yield f
    f.stop()


def raw(f: WebFrontend, head: str, body: bytes = b"") -> tuple[int, bytes]:
    """Send a request as bytes on a fresh loopback connection; (status,
    the whole answer)."""
    with socket.create_connection(("127.0.0.1", f.port), timeout=5) as s:
        s.sendall(head.replace("\n", "\r\n").encode() + b"\r\n" + body)
        got = b""
        while True:
            try:
                chunk = s.recv(65536)
            except (ConnectionResetError, socket.timeout):
                break
            if not chunk:
                break
            got += chunk
    line = got.split(b"\r\n", 1)[0].split()
    return (int(line[1]) if len(line) > 1 else 0), got


def _post_head(f: WebFrontend, path: str, extra: str = "") -> str:
    return (f"POST {f.base_path}{path} HTTP/1.1\nHost: {PUBLIC_HOST}\n"
            f"Tailscale-User-Login: {LOGIN}\nOrigin: {PUBLIC_ORIGIN}\n"
            f"Content-Type: application/json\n{extra}")


# S0-1: Host, Sec-Fetch-Site, Origin, CORP


def test_a_wrong_host_is_misdirected_before_auth(fe):
    for host in ("evil.example.test", "evil.example.test:8444", "host.example.test",
                 "host.example.test:443", "host.example.test:8445", f"127.0.0.1:{fe.port + 1}",
                 "127.0.0.1", f"10.0.0.1:{fe.port}", "", "user@host.example.test:8444",
                 f"localhost.evil.example.test:{fe.port}"):
        status, _h, body = owner(fe, "GET", "/api/me", headers={"Host": host})
        assert status == 421, host
        assert json.loads(body)["error"]
    for host in (PUBLIC_HOST, "HOST.example.test:8444", f"127.0.0.1:{fe.port}",
                 f"localhost:{fe.port}"):
        assert owner(fe, "GET", "/api/me", headers={"Host": host})[0] == 200, host
    # before auth: a stranger with a wrong Host learns nothing more than 421
    assert call(fe, "GET", "/api/me", headers={"Host": "evil.example.test"})[0] == 421
    # the static app is not behind the check
    assert call(fe, "GET", "/", headers={"Host": "evil.example.test"})[0] == 200


def test_a_default_port_host_matches_a_portless_public_url(tmp_path):
    f = make(tmp_path, public_url="https://host.example.test/chat")
    f.start()
    try:
        assert owner(f, "GET", "/api/me", headers={"Host": "host.example.test"})[0] == 200
        assert owner(f, "GET", "/api/me", headers={"Host": "host.example.test:443"})[0] == 200
        assert owner(f, "GET", "/api/me", headers={"Host": "host.example.test:8444"})[0] == 421
    finally:
        f.stop()


def test_another_site_is_refused_on_get_too(fe):
    for site in ("cross-site", "same-site", "Same-Site"):
        status, _h, _b = owner(fe, "GET", "/api/channels", headers={"Sec-Fetch-Site": site})
        assert status == 403, site
        assert owner(fe, "POST", "/api/channels/main/messages", {"text": "x"},
                     {"Sec-Fetch-Site": site})[0] == 403
    for site in ("same-origin", "none"):
        assert owner(fe, "GET", "/api/channels", headers={"Sec-Fetch-Site": site})[0] == 200


def test_a_post_needs_the_exact_public_origin(fe):
    path = "/api/channels/main/messages"
    assert owner(fe, "POST", path, {"text": "x"}, {"Origin": None})[0] == 403
    assert owner(fe, "POST", path, {"text": "x"}, {"Origin": PUBLIC_ORIGIN + "/"})[0] == 200
    assert owner(fe, "POST", path, {"text": "x"}, {"Origin": "https://host.example.test"})[0] == 403
    # a loopback origin is the relay client's, and only without the login header
    assert owner(fe, "POST", path, {"text": "x"},
                 {"Origin": f"http://127.0.0.1:{fe.port}"})[0] == 403
    token = fe.pair_token()
    cookie = {"Cookie": f"ea_web={token}"}
    for origin in (f"http://127.0.0.1:{fe.port}", f"http://localhost:{fe.port}"):
        assert call(fe, "POST", path, {"text": "x"}, {**cookie, "Origin": origin})[0] == 200
    for origin in (f"http://127.0.0.1:{fe.port + 1}", f"https://127.0.0.1:{fe.port}",
                   "http://127.0.0.1", None):
        assert call(fe, "POST", path, {"text": "x"}, {**cookie, "Origin": origin})[0] == 403
    # pairing too
    assert call(fe, "POST", "/api/pair", {"token": token}, {"Origin": None})[0] == 403
    assert call(fe, "POST", "/api/pair", {"token": token},
                {"Origin": "https://evil.example.test"})[0] == 403


def test_every_answer_is_same_origin_only(fe):
    for status, headers, _b in (owner(fe, "GET", "/api/me"), call(fe, "GET", "/api/me"),
                                call(fe, "GET", "/"), owner(fe, "GET", "/api/me",
                                                            headers={"Host": "x.example"})):
        assert headers["Cross-Origin-Resource-Policy"] == "same-origin", status
    assert "form-action 'none'" in wf.HTML_CSP


# S0-2: the login header counts only on tailscaled's own connection


def test_the_header_is_ignored_from_a_peer_that_is_not_tailscaled(tmp_path, monkeypatch):
    monkeypatch.setattr(wf, "DARWIN", False)       # the uid check; a Mac's is below
    f = make(tmp_path, tailscaled=False)
    f.header_refusal = lambda forwarded, **kw: ""      # another device's request (tests below)
    if not wf.PROC_NET[0].exists():
        # no /proc (macOS): stand in for the socket table
        monkeypatch.setattr(wf, "peer_uid", lambda peer, local: os.geteuid())
    f.start()
    try:
        me = os.geteuid()
        monkeypatch.setattr(wf, "tailscaled_uid", lambda refresh=False: me + 1)
        assert owner(f, "GET", "/api/me")[0] == 401
        monkeypatch.setattr(wf, "tailscaled_uid", lambda refresh=False: None)
        assert owner(f, "GET", "/api/me")[0] == 401
        monkeypatch.setattr(wf, "tailscaled_uid", lambda refresh=False: me)
        assert owner(f, "GET", "/api/me")[0] == 200
        # a stale uid is looked up again once on a mismatch
        seen = []

        def stale_then_fresh(refresh=False):
            seen.append(refresh)
            return me if refresh else me + 1
        monkeypatch.setattr(wf, "tailscaled_uid", stale_then_fresh)
        assert owner(f, "GET", "/api/me")[0] == 200 and seen == [False, True]
        # off the configured login, or with the header path turned off, no
        monkeypatch.setattr(wf, "tailscaled_uid", lambda refresh=False: me)
        assert owner(f, "GET", "/api/me", headers={"Tailscale-User-Login": "x@example.test"})[0] \
            == 401
        f.trust_tailscale_header = False
        assert owner(f, "GET", "/api/me")[0] == 401
        assert call(f, "GET", "/api/me", headers={"Cookie": f"ea_web={f.pair_token()}"})[0] == 200
    finally:
        f.stop()


def test_trust_tailscale_header_reads_from_the_block(tmp_path):
    for val, want in ((None, True), (True, True), (False, False), ("false", False),
                      ("off", False), (0, False), ("yes", True)):
        cfg = {} if val is None else {"trust_tailscale_header": val}
        assert WebFrontend(cfg, store_path=tmp_path / "s").trust_tailscale_header is want, val


def test_peer_uid_reads_the_client_socket_of_a_live_connection():
    if not wf.PROC_NET[0].exists() and not wf.DARWIN:
        pytest.skip("no /proc/net/tcp and no Mac socket list here: the header path is off")
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    cli = socket.create_connection(srv.getsockname())
    conn, peer = srv.accept()
    try:
        assert wf.peer_uid(peer, conn.getsockname()) == os.geteuid()
        assert wf.peer_uid(peer, ("127.0.0.1", 1)) is None          # not this connection
        assert wf.peer_uid(("127.0.0.1", 1), conn.getsockname()) is None
        assert wf.peer_uid(("not an ip", 1), conn.getsockname()) is None
    finally:
        for s in (cli, conn, srv):
            s.close()


def test_peer_uid_skips_dead_and_ambiguous_entries(tmp_path, monkeypatch):
    head = ("  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   "
            "uid  timeout inode\n")

    def line(local, remote, st, uid, inode="77"):
        return (f"   0: {local} {remote} {st} 00000000:00000000 00:00000000 00000000 "
                f"{uid:>5}        0 {inode} 1 0000000000000000 100 0 0 10 0\n")
    v4, v6 = tmp_path / "tcp", tmp_path / "tcp6"
    monkeypatch.setattr(wf, "DARWIN", False)       # the /proc reader, on a Mac too
    monkeypatch.setattr(wf, "PROC_NET", (v4, v6))
    peer, local = ("127.0.0.1", 50000), ("127.0.0.1", 8470)
    a, b = "0100007F:C350", "0100007F:2116"
    v4.write_text(head + line(a, b, "06", 0, "0") + line(a, b, "01", 1234))
    v6.write_text(head)
    assert wf.peer_uid(peer, local) == 1234                      # TIME_WAIT skipped
    v4.write_text(head + line(a, b, "01", 1234) + line(a, b, "01", 99))
    assert wf.peer_uid(peer, local) is None                      # two owners: none
    # an IPv4 client of a dual-stack server: the v4 table holds its socket
    v4.write_text(head + line(a, b, "01", 4321))
    assert wf.peer_uid(("::ffff:127.0.0.1", 50000), ("::ffff:127.0.0.1", 8470)) == 4321
    one = "00000000000000000000000001000000"
    v6.write_text(head + line(f"{one}:C350", f"{one}:2116", "01", 555))
    assert wf.peer_uid(("::1", 50000), ("::1", 8470)) == 555


def test_tailscaled_uid_is_kept_and_looked_up_again_on_request(monkeypatch):
    calls = []
    monkeypatch.setattr(wf, "_lookup_tailscaled_uid", lambda: calls.append(1) or 0)
    monkeypatch.setitem(wf._ts_cache, "at", 0.0)
    monkeypatch.setattr(wf, "TAILSCALED_RECHECK_S", 0.0)
    assert wf.tailscaled_uid() == 0 and wf.tailscaled_uid() == 0 and len(calls) == 1
    assert wf.tailscaled_uid(refresh=True) == 0 and len(calls) == 2
    monkeypatch.setattr(wf, "TAILSCALED_RECHECK_S", 3600.0)
    assert wf.tailscaled_uid(refresh=True) == 0 and len(calls) == 2   # rate-limited


STANDALONE_BIN = ("/Library/SystemExtensions/0F0F0F0F-0000-4000-8000-000000000000/"
                  "io.tailscale.ipn.macsys.network-extension.systemextension/Contents/MacOS/"
                  "io.tailscale.ipn.macsys.network-extension")


@pytest.fixture
def mac(tmp_path, monkeypatch):
    """A frontend as on a Mac (mac_peer): no /proc; the client socket in
    place of the kernel's list is `now["sock"]`, and the process table is
    `procs` ({pid: (euid, path)}), with the standalone app's extension
    running as root (pid 495) until a test says otherwise."""
    mp = wf.mac_peer
    monkeypatch.setattr(wf, "DARWIN", True)
    monkeypatch.setattr(mp, "DARWIN", True)
    monkeypatch.setattr(wf, "PROC_NET", (tmp_path / "no" / "tcp", tmp_path / "no" / "tcp6"))
    procs = {495: (0, STANDALONE_BIN), 32550: (497, "/usr/bin/python3"),
             77: (0, "/usr/sbin/cupsd"), os.getpid(): (os.geteuid(), "/usr/bin/python3")}
    now = {"sock": mp.Sock(True, b"", 0, b"", 0, mp.TCPS_ESTABLISHED, 0, 495, 0)}
    monkeypatch.setattr(mp, "client_socket", lambda peer, local, socks=None: now["sock"])
    monkeypatch.setattr(mp, "proc_uid", lambda pid: procs.get(pid, (None, ""))[0])
    monkeypatch.setattr(mp, "pid_path", lambda pid: procs.get(pid, (None, ""))[1])
    monkeypatch.setattr(mp, "signed_by_tailscale", lambda path: True)
    monkeypatch.setattr(mp, "warm", lambda: None)
    f = make(tmp_path, tailscaled=False)
    # the peer check alone; the shared checks after it have their own test
    f.header_refusal = lambda forwarded, **kw: ""
    f.start()
    yield f, now, procs
    f.stop()


def _client(uid, pid, epid=0):
    return wf.mac_peer.Sock(True, b"", 0, b"", 0, wf.mac_peer.TCPS_ESTABLISHED, uid, pid, epid)


def test_on_a_mac_the_header_counts_only_on_tailscales_root_daemons_connection(mac, monkeypatch):
    """tailscale serve's connection is the owner's. A root-made socket
    another process used last, another root process's, the owner's own
    processes', a delegate's, a socket whose daemon stopped and a
    connection gone before the lookup are refused, each with the hint to
    pair; the cookie still signs in."""
    f, now, procs = mac
    assert owner(f, "GET", "/api/me")[0] == 200
    for client in (_client(0, 32550), _client(0, 77), _client(os.geteuid(), os.getpid()),
                   _client(497, 495), _client(0, 495, epid=32550), None):
        now["sock"] = client
        status, _h, body = owner(f, "GET", "/api/me")
        assert status == 401 and json.loads(body)["hint"] == wf.MAC_HINT, client
    now["sock"] = _client(0, 495)
    del procs[495]
    assert owner(f, "GET", "/api/me")[0] == 401
    procs[495] = (0, STANDALONE_BIN)
    assert owner(f, "GET", "/api/me")[0] == 200
    monkeypatch.setattr(wf, "connection_up", lambda conn: False)
    status, _h, body = owner(f, "GET", "/api/me")
    assert status == 401 and json.loads(body)["hint"] == wf.MAC_HINT
    assert call(f, "GET", "/api/me", headers={"Cookie": f"ea_web={f.pair_token()}"})[0] == 200
    status, _h, body = call(f, "GET", "/api/me", headers={"Tailscale-User-Login": "x@example.test"})
    assert status == 401 and json.loads(body) == {"error": "not the owner"}


def test_on_a_mac_a_request_whose_connection_resets_before_the_lookup_is_refused(mac, monkeypatch):
    """The race (mac_peer): a client sends the owner's login, then resets
    its connection, which frees the address pair; a socket that takes the
    pair before the lookup would answer for it. Here the lookup waits for
    the reset and then answers Tailscale's own socket: the check that the
    connection is still up refuses the request, and nothing is posted.
    The same request on a connection that stays up is the owner's."""
    from test_web_frontend import catcher
    f, now, _procs = mac
    got, ev = catcher(f)
    in_lookup, reset, decided = threading.Event(), threading.Event(), []

    def lookup(peer, local, socks=None):
        in_lookup.set()
        reset.wait(5)
        time.sleep(0.2)                       # the reset has reached this end
        return _client(0, 495)
    real_up = wf.connection_up

    def up(conn):
        decided.append(real_up(conn))
        return decided[-1]
    monkeypatch.setattr(wf.mac_peer, "client_socket", lookup)
    monkeypatch.setattr(wf, "connection_up", up)
    body = json.dumps({"text": "a forged post"}).encode()
    head = _post_head(f, "/api/channels/main/messages",
                      f"Content-Length: {len(body)}\n").replace("\n", "\r\n") + "\r\n"
    s = socket.create_connection(("127.0.0.1", f.port), timeout=5)
    s.sendall(head.encode() + body)
    assert in_lookup.wait(5)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    s.close()
    reset.set()
    for _ in range(100):
        if decided:
            break
        time.sleep(0.05)
    assert decided == [False]
    assert not ev.wait(0.5) and not got
    # the same request on a connection that stays up
    status, _answer = raw(f, _post_head(f, "/api/channels/main/messages",
                                        f"Content-Length: {len(body)}\n"), body)
    assert status == 200 and decided[-1] is True and ev.wait(5)


# S0-2b: and only for a request from another device of the tailnet
# (tailnet_source). Every address here is made up: this node's and another
# device's in the tailnet's ranges, the rest in the documentation ranges.

OWN4, OWN6 = "100.64.0.1", "fd7a:115c:a1e0::1"
PEER4, PEER6 = "100.101.102.103", "fd7a:115c:a1e0::10"
ADDRS = frozenset({ipaddress.ip_address(OWN4), ipaddress.ip_address(OWN6)})
# A release the chat trusts over loopback TCP, and one it does not.
FACTS = ts.NodeFacts(ADDRS, "1.98.4-tabc123")
UNLISTED = ts.NodeFacts(ADDRS, "1.106.6-tabc123")


def cookie_of(f: WebFrontend) -> dict:
    return {"Cookie": f"ea_web={f.pair_token()}"}


@pytest.fixture
def serve(tmp_path, monkeypatch):
    """A frontend whose loopback connections are tailscaled's (the peer
    check as on the host), with the real checks of the forwarded source,
    and the daemon's answer from `daemon["facts"]`, read on every request.
    The assistant's account is one tailscaled's local API is open to."""
    monkeypatch.setattr(wf, "DARWIN", False)             # the Linux path, on a Mac too
    monkeypatch.setattr(ts, "DARWIN", False)
    daemon = {"facts": FACTS}
    monkeypatch.setattr(ts, "read_facts", lambda run=None: (
        daemon["facts"], "" if daemon["facts"] is not None else "test: unreadable"))
    monkeypatch.setattr(ts, "TTL_S", 0.0)
    monkeypatch.setattr(ts, "RETRY_S", 0.0)
    monkeypatch.setattr(ts, "resident_blocked", lambda user, paths=None: False)
    f = make(tmp_path, unix_socket="")
    del f.header_refusal                     # the real checks, not as_tailscaled's
    f.start()
    yield f, daemon
    f.stop()


def via(f, source, **headers):
    """GET /api/me as tailscale serve forwards the owner's login, with
    `source` as X-Forwarded-For (None: no such header)."""
    h = dict(headers)
    if source is not None:
        h["X-Forwarded-For"] = source
    return owner(f, "GET", "/api/me", headers=h)


def test_the_header_counts_for_another_device_of_the_tailnet(serve):
    f, _daemon = serve
    for source in (PEER4, PEER6, f"::ffff:{PEER4}", f" {PEER4} "):
        assert via(f, source)[0] == 200, source


def test_the_header_is_refused_from_this_computer_and_off_the_tailnet(serve):
    """This node's own tailnet addresses (IPv4 and IPv6), loopback, the
    daemon's service addresses, a missing or garbled source and one off the
    tailnet: each a 401 that says to pair and where the token is, and the
    cookie still signs in."""
    f, _daemon = serve
    own = "came from this computer"
    for source, why in ((OWN4, own), (OWN6, own), (f"::ffff:{OWN4}", own), ("127.0.0.1", own),
                        ("::1", own), ("100.100.100.100", own), ("fd7a:115c:a1e0::53", own),
                        ("0.0.0.0", own),
                        (None, "no source device"), ("", "no source device"),
                        ("garbage", "no source device"),
                        (f"{PEER4}, {PEER6}", "no source device"),
                        (f"{PEER4}:443", "no source device"),
                        (f"[{PEER6}]", "no source device"),
                        ("fe80::1%eth0", "no source device"),
                        ("192.0.2.10", "outside the tailnet"),
                        ("2001:db8::10", "outside the tailnet"),
                        ("203.0.113.7", "outside the tailnet")):
        status, _h, body = via(f, source)
        got = json.loads(body)
        assert status == 401 and why in got["hint"] and "pairing token" in got["hint"], source
        assert wf.PAIR_FILE in got["hint"], source
        assert via(f, source, **cookie_of(f))[0] == 200, source


def test_two_forwarded_headers_are_refused(serve):
    f, _daemon = serve
    head = (f"GET {f.base_path}/api/me HTTP/1.1\nHost: {PUBLIC_HOST}\n"
            f"Tailscale-User-Login: {LOGIN}\nX-Forwarded-For: {PEER4}\n"
            f"X-Forwarded-For: {PEER6}\nConnection: close\n")
    assert raw(f, head)[0] == 401
    assert raw(f, head.replace(f"X-Forwarded-For: {PEER6}\n", ""))[0] == 200


def test_an_address_of_this_computers_interfaces_is_refused(serve, monkeypatch):
    """An address the daemon does not list but this machine holds is this
    computer's."""
    f, _daemon = serve
    monkeypatch.setattr(ts, "is_local_address", lambda ip: str(ip) == PEER4)
    status, _h, body = via(f, PEER4)
    assert status == 401 and "came from this computer" in json.loads(body)["hint"]
    assert via(f, PEER6)[0] == 200


def test_an_unreadable_daemon_refuses_the_header(serve):
    f, daemon = serve
    daemon["facts"] = None
    status, _h, body = via(f, PEER4)
    assert status == 401 and "could not be read" in json.loads(body)["hint"]
    assert via(f, PEER4, **cookie_of(f))[0] == 200
    daemon["facts"] = FACTS                   # read again on the next request
    assert via(f, PEER4)[0] == 200


def test_a_daemon_older_than_the_floor_or_without_a_version_refuses_the_header(serve):
    f, daemon = serve
    for version, why in (("1.96.4-tdeadbeef", "older than 1.98"), ("1.97.0", "older than 1.98"),
                         ("0.99.9", "older than 1.98"), ("", "did not say its version"),
                         ("unknown", "did not say its version")):
        daemon["facts"] = ts.NodeFacts(ADDRS, version)
        status, _h, body = via(f, PEER4)
        hint = json.loads(body)["hint"]
        assert status == 401 and why in hint and "pairing token" in hint, version
        assert via(f, PEER4, **cookie_of(f))[0] == 200, version
    assert "upgrade Tailscale to 1.98" in ts.refusal([PEER4], ts.NodeFacts(ADDRS, "1.90.0"))


def test_over_tcp_only_listed_releases_count_unless_the_assistant_has_no_local_api(serve,
                                                                                   monkeypatch):
    """Over loopback TCP the header counts on a release in DIAL_SAFE (1.98),
    or on any release from 1.98 on once the assistant's account provably
    cannot use tailscaled's local API; otherwise a 401 that names both ways
    out and the token, and the cookie signs in."""
    f, daemon = serve
    for version in ("1.98.0", "1.98.2-t0", "1.98.12"):
        daemon["facts"] = ts.NodeFacts(ADDRS, version)
        assert via(f, PEER4)[0] == 200, version
    for version in ("1.99.0", "1.100.0", "1.104.2", "1.106.6-t30c5", "1.108.0", "2.0.1"):
        daemon["facts"] = ts.NodeFacts(ADDRS, version)
        status, _h, body = via(f, PEER4)
        hint = json.loads(body)["hint"]
        assert status == 401 and "cannot use tailscaled's local API" in hint, version
        assert "Unix socket" in hint and ts.LOCAL_API_STEP in hint and "pairing token" in hint
        assert via(f, PEER4, **cookie_of(f))[0] == 200, version
    monkeypatch.setattr(ts, "resident_blocked", lambda user, paths=None: True)
    f._blocked_seen = (0.0, False)
    for version in ("1.100.0", "1.106.6-t30c5", "2.0.1"):
        daemon["facts"] = ts.NodeFacts(ADDRS, version)
        assert via(f, PEER4)[0] == 200, version
    daemon["facts"] = ts.NodeFacts(ADDRS, "1.96.0")              # the floor still holds
    assert via(f, PEER4)[0] == 401
    assert ts.dial_safe((1, 98)) and not ts.dial_safe((1, 106)) and not ts.dial_safe(None)


def test_a_daemon_in_userspace_networking_mode_refuses_the_header(serve):
    """In userspace networking mode tailscaled forwards a connection to the
    node's own address on to loopback itself, with the client's own bytes:
    the header does not count over TCP there, nor when the daemon does not
    say."""
    f, daemon = serve
    for tun in (False, None):
        daemon["facts"] = ts.NodeFacts(ADDRS, FACTS.version, tun)
        status, _h, body = via(f, PEER4)
        hint = json.loads(body)["hint"]
        assert status == 401 and "userspace networking" in hint and "TUN device" in hint, tun
        assert via(f, PEER4, **cookie_of(f))[0] == 200, tun
    daemon["facts"] = ts.NodeFacts(ADDRS, FACTS.version, True)
    assert via(f, PEER4)[0] == 200


def test_the_tcp_setting_and_a_serve_route_to_the_unix_socket(serve, monkeypatch):
    """tailscale_header_tcp: "off" never takes the header over TCP; "auto"
    stops once tailscale serve routes to the chat's Unix socket; "on" (the
    owner's opt-in) keeps it. The cookie signs in throughout."""
    f, daemon = serve
    f.tcp_header = "off"
    status, _h, body = via(f, PEER4)
    assert status == 401 and "over TCP is off" in json.loads(body)["hint"]
    f.tcp_header, f.unix_path = "auto", "/run/made-up/webchat-serve.sock"
    f._unix_server = object()                 # a listener on that path
    try:
        daemon["facts"] = FACTS._replace(serve_unix=frozenset({f.unix_path}))
        status, _h, body = via(f, PEER4)
        assert status == 401 and "reaches this chat on its Unix socket" in json.loads(body)["hint"]
        assert via(f, PEER4, **cookie_of(f))[0] == 200
        f.tcp_header = "on"
        assert via(f, PEER4)[0] == 200
        f.tcp_header = "auto"
        daemon["facts"] = FACTS._replace(serve_unix=frozenset({"/run/another.sock"}))
        assert via(f, PEER4)[0] == 200        # serve still routes elsewhere: TCP as before
    finally:
        f._unix_server = None
    for val, want in ((None, "auto"), ("auto", "auto"), (True, "on"), ("on", "on"), ("yes", "on"),
                      (False, "off"), ("off", "off"), ("0", "off"), ("bogus", "auto")):
        cfg = {} if val is None else {"tailscale_header_tcp": val}
        assert WebFrontend(cfg, store_path=Path("/nonexistent/s")).tcp_header == want, val


def test_a_refused_header_is_logged_once_per_reason(serve, caplog, monkeypatch):
    f, _daemon = serve
    monkeypatch.setattr(wf, "_HEADER_REFUSALS_LOGGED", set())
    caplog.set_level(logging.WARNING, logger="chat.web")
    for _ in range(3):
        assert via(f, OWN4)[0] == 401
    lines = [r for r in caplog.records if "did not count" in r.getMessage()]
    assert len(lines) == 1 and OWN4 not in lines[0].getMessage()



# The grace for an install that ran the header over TCP before the release
# table and the local API proof.

def _grace_install(tmp_path, monkeypatch, *, old: bool, mac: bool = False):
    """A frontend on an UNLISTED release whose local API is open to the
    assistant and whose serve route is TCP. `old`: the store was there
    before this code first started (its grace key is absent), as on an
    install that ran the header over TCP; else a new install. `mac`: as
    on a Mac (else as on Linux, wherever the test runs)."""
    monkeypatch.setattr(wf, "DARWIN", mac)
    monkeypatch.setattr(ts, "DARWIN", mac)
    monkeypatch.setattr(ts, "read_facts", lambda run=None: (UNLISTED, ""))
    monkeypatch.setattr(ts, "TTL_S", 0.0)
    monkeypatch.setattr(ts, "RETRY_S", 0.0)
    monkeypatch.setattr(ts, "resident_blocked", lambda user, paths=None: False)
    if old:
        # A store from before this code: messages, and no grace mark.
        first = make(tmp_path, unix_socket="")
        first.start()
        first.stop()
        first.store.add_message("main", mid=None, thread_key=None, author=wf.OWNER,
                                kind="message", text="an earlier message")
        first.store._conn.execute("DELETE FROM meta WHERE key=?", (wf.TCP_GRACE_KEY,))
        first.store._conn.commit()
    f = make(tmp_path, unix_socket="")
    del f.header_refusal
    f.start()
    return f


def test_an_install_that_ran_the_header_keeps_it_over_tcp_for_seven_days(tmp_path, monkeypatch):
    """Its first start on this code begins a grace: the header still counts
    over TCP on #943's checks, the posture is a problem with the end date,
    a must-read notice names both steps once; after seven days the rules
    hold and the cookie stays the way in."""
    f = _grace_install(tmp_path, monkeypatch, old=True)
    try:
        start = float(f.store._meta_get(wf.TCP_GRACE_KEY))
        assert abs(start - time.time()) < 60
        assert f.tcp_grace_until() == start + wf.TCP_GRACE_S
        assert via(f, PEER4)[0] == 200                            # the grace
        assert via(f, OWN4)[0] == 401                             # #943's checks hold
        level, detail, fix = f.signin_posture()
        day = ts.grace_date(start + wf.TCP_GRACE_S)
        assert level == "problem" and day in detail and ts.LOCAL_API_STEP in fix
        for _ in range(100):
            notes = [n for n in f.store.light_notices(unread=True) if n["kind"] == wf.TCP_GRACE_NOTICE]
            if notes:
                break
            time.sleep(0.05)
        assert len(notes) == 1 and day in notes[0]["text"] and ts.LOCAL_API_STEP in notes[0]["text"]
        assert wf.PAIR_FILE in notes[0]["text"]
        f._grace_notice()                                          # once per install
        assert len([n for n in f.store.light_notices(unread=True)
                    if n["kind"] == wf.TCP_GRACE_NOTICE]) == 1
        f.store._meta_set(wf.TCP_GRACE_KEY, str(time.time() - wf.TCP_GRACE_S - 60))
        status, _h, body = via(f, PEER4)
        assert status == 401 and "cannot use tailscaled's local API" in json.loads(body)["hint"]
        assert via(f, PEER4, **cookie_of(f))[0] == 200
        assert f.signin_posture()[0] == "warn"
    finally:
        f.stop()


def test_a_new_install_gets_no_grace(tmp_path, monkeypatch):
    f = _grace_install(tmp_path, monkeypatch, old=False)
    try:
        assert f.store._meta_get(wf.TCP_GRACE_KEY) == "none" and f.tcp_grace_until() is None
        status, _h, body = via(f, PEER4)
        assert status == 401 and "cannot use tailscaled's local API" in json.loads(body)["hint"]
        assert via(f, PEER4, **cookie_of(f))[0] == 200
        time.sleep(0.3)
        assert not [n for n in f.store.light_notices(unread=True)
                    if n["kind"] == wf.TCP_GRACE_NOTICE]
    finally:
        f.stop()


def test_a_store_a_sender_made_first_gets_no_grace(tmp_path, monkeypatch):
    """A command-line sender (or a refused first start) that opens the store
    before the bot makes it a new install's store: no grace, even with
    messages in it by the bot's first start."""
    sender = WebFrontend.from_config({"port": 0, "tailscale_login": LOGIN, "public_url": PUBLIC_URL},
                                     store_path=tmp_path / "priv" / "webchat.sqlite",
                                     webui_dir=tmp_path / "webui", writer_only=True,
                                     trusted_config=True)
    sender.start()
    assert sender._server is None and sender.store._meta_get(wf.TCP_GRACE_KEY) == "none"
    sender.store.add_message("main", mid=None, thread_key=None, author=wf.OWNER, kind="message",
                             text="from the sender")
    f = _grace_install(tmp_path, monkeypatch, old=False)
    try:
        assert f.tcp_grace_until() is None and via(f, PEER4)[0] == 401
    finally:
        f.stop()


def test_on_a_mac_only_a_listed_release_counts_and_no_grace_applies(tmp_path, monkeypatch):
    """A Mac goes through the same checks as Linux over TCP, with one rule
    narrower: only a release on the shared list counts there, whatever the
    root step did for the assistant's account (resident_blocked is False on
    a Mac). Then the TUN device and the forwarded source. A Mac install
    never took the header before, so even a store with messages, or a mark
    brought over from Linux, gets no grace."""
    # the Mac's peer check has its own tests: here this process stands in
    monkeypatch.setattr(wf, "peer_uid", lambda peer, local: os.geteuid())
    f = _grace_install(tmp_path, monkeypatch, old=True, mac=True)
    try:
        assert f.store._meta_get(wf.TCP_GRACE_KEY) == "none" and f.tcp_grace_until() is None
        f.store._meta_set(wf.TCP_GRACE_KEY, str(time.time()))      # a store from Linux
        assert f.tcp_grace_until() is None and not f._in_grace()
        status, _h, body = via(f, PEER4)                          # 1.106: not listed
        hint = json.loads(body)["hint"]
        assert status == 401 and "release it lists as safe" in hint and "webchat-pair.py" in hint
        monkeypatch.setattr(ts, "resident_blocked", lambda user, paths=None: True)
        f._blocked_seen = (0.0, False)
        assert via(f, PEER4)[0] == 401                            # no proof lifts it
        monkeypatch.setattr(ts, "read_facts", lambda run=None: (FACTS, ""))   # 1.98: listed
        assert via(f, PEER4)[0] == 200 and via(f, PEER6)[0] == 200
        for source in (OWN4, "127.0.0.1", None, "192.0.2.10"):
            assert via(f, source)[0] == 401, source
        monkeypatch.setattr(ts, "read_facts", lambda run=None: (FACTS._replace(tun=False), ""))
        status, _h, body = via(f, PEER4)
        assert status == 401 and "userspace networking" in json.loads(body)["hint"]
        monkeypatch.setattr(ts, "read_facts", lambda run=None: (ts.NodeFacts(ADDRS, "1.96.2"), ""))
        assert via(f, PEER4)[0] == 401
        assert via(f, PEER4, **cookie_of(f))[0] == 200
        level, detail, _fix = f.signin_posture()
        assert level == "warn"
    finally:
        f.stop()


def test_the_grace_mark_is_written_before_the_tcp_listener_serves(tmp_path, monkeypatch):
    """A phone of an install in its grace never meets the listener before
    the mark: start() writes it before it opens the TCP server."""
    monkeypatch.setattr(wf, "DARWIN", False)             # the Linux path, on a Mac too
    monkeypatch.setattr(ts, "DARWIN", False)
    seen = []
    real = wf._Server.__init__

    def spy(self, addr, handler, *a, **kw):
        seen.append(f.store._meta_get(wf.TCP_GRACE_KEY))
        real(self, addr, handler, *a, **kw)
    first = make(tmp_path, unix_socket="")
    first.start()
    first.stop()
    first.store.add_message("main", mid=None, thread_key=None, author=wf.OWNER, kind="message",
                            text="an earlier message")
    first.store._conn.execute("DELETE FROM meta WHERE key=?", (wf.TCP_GRACE_KEY,))
    first.store._conn.commit()
    monkeypatch.setattr(wf._Server, "__init__", spy)
    f = make(tmp_path, unix_socket="")
    f.start()
    try:
        assert seen and seen[0] not in (None, "none") and float(seen[0]) > 0
    finally:
        f.stop()


def test_a_custom_socket_path_needs_a_private_directory(tmp_path, caplog):
    """unix_socket outside a directory that is this user's alone (mode 0700)
    gets no socket; the TCP listener serves alone and the log says why."""
    if not (sys.platform.startswith("linux") and hasattr(socket, "SO_PEERCRED")):
        pytest.skip("Linux only")
    shared = Path(tempfile.mkdtemp(prefix="ea-us-", dir="/tmp"))
    shared.chmod(0o755)
    caplog.set_level(logging.WARNING, logger="chat.web")
    try:
        f = make(tmp_path, unix_socket=str(shared / "s.sock"))
        f.start()
        try:
            assert f._unix_server is None and not (shared / "s.sock").exists()
            assert any("no Unix socket" in r.getMessage() and "0700" in r.getMessage()
                       for r in caplog.records)
            assert owner(f, "GET", "/api/me")[0] == 200
        finally:
            f.stop()
    finally:
        shutil.rmtree(shared, ignore_errors=True)


def test_the_tcp_peer_check_takes_only_a_root_daemon(monkeypatch):
    """_lookup_tailscaled_uid: the unit's main pid when systemd names one,
    else a process named tailscaled that the kernel gives uid 0; a renamed
    process of another account never counts."""
    euid = {10: 0, 11: 1000, 20: 0, 21: 1000}
    monkeypatch.setattr(wf, "_proc_euid", lambda pid: euid.get(int(pid)))
    monkeypatch.setattr(ts, "daemon_main_pids", lambda refresh=False, run=None: frozenset({10}))
    assert wf._lookup_tailscaled_uid() == 0
    monkeypatch.setattr(ts, "daemon_main_pids", lambda refresh=False, run=None: frozenset({11}))
    assert wf._lookup_tailscaled_uid() is None
    monkeypatch.setattr(ts, "daemon_main_pids", lambda refresh=False, run=None: None)
    comm = {"20": "tailscaled", "21": "tailscaled"}
    monkeypatch.setattr(wf.os, "listdir", lambda p: ["21"] if p == "/proc" else [])
    real_read = Path.read_text

    def read_text(self, *a, **kw):
        parts = str(self).split("/")
        if len(parts) == 4 and parts[1] == "proc" and parts[3] == "comm":
            return comm.get(parts[2], "") + "\n"
        return real_read(self, *a, **kw)
    monkeypatch.setattr(wf.Path, "read_text", read_text)
    assert wf._lookup_tailscaled_uid() is None                        # another account's
    monkeypatch.setattr(wf.os, "listdir", lambda p: ["21", "20"] if p == "/proc" else [])
    assert wf._lookup_tailscaled_uid() == 0


def test_the_grace_posture_and_its_end(monkeypatch):
    monkeypatch.setattr(ts, "DARWIN", False)             # the Linux posture, on a Mac too
    until = 2_000_000_000.0
    level, detail, fix = ts.posture(UNLISTED, socket_path="/s.sock", serve_line="LINE",
                                    blocked=False, grace_until=until, now=until - 10)
    assert level == "problem" and ts.grace_date(until) in detail and "LINE" in fix
    assert ts.posture(UNLISTED, socket_path="/s.sock", serve_line="LINE", blocked=False,
                      grace_until=until, now=until + 10)[0] == "warn"
    # the grace never covers what the floor or the TUN check refuse
    assert ts.posture(ts.NodeFacts(ADDRS, "1.106.0", False), grace_until=until,
                      now=until - 10)[0] == "warn"


# The Unix socket tailscale serve reaches the chat on.

@pytest.fixture
def unix_chat(tmp_path, monkeypatch):
    """A frontend with its Unix socket in a short private directory, the
    daemon's answer an unlisted release (1.106, refused over TCP), and the
    socket's peer from `peer` (pid, uid) with `peer["daemon"]` standing in
    for is_daemon."""
    if not (sys.platform.startswith("linux") and hasattr(socket, "SO_PEERCRED")):
        pytest.skip("the Unix socket path is Linux only")
    short = Path(tempfile.mkdtemp(prefix="ea-us-", dir="/tmp"))
    short.chmod(0o700)
    monkeypatch.setattr(ts, "read_facts", lambda run=None: (UNLISTED, ""))
    monkeypatch.setattr(ts, "TTL_S", 0.0)
    monkeypatch.setattr(ts, "RETRY_S", 0.0)
    monkeypatch.setattr(ts, "resident_blocked", lambda user, paths=None: False)
    peer = {"cred": (4321, 0, 0), "daemon": True}
    monkeypatch.setattr(ts, "unix_peer", lambda conn: peer["cred"])
    monkeypatch.setattr(ts, "is_daemon", lambda pid, uid: peer["daemon"] and uid == 0)
    f = make(tmp_path, unix_socket=str(short / "s.sock"))
    del f.header_refusal
    f.start()
    try:
        yield f, peer
    finally:
        f.stop()
        shutil.rmtree(short, ignore_errors=True)


# What the daemon's reverse proxy sends with a request, per target kind, and
# the release it was read from (tests/fixtures/tailscale_serve/README.md).
SERVE_HEADERS = json.loads((Path(__file__).resolve().parent / "fixtures" / "tailscale_serve"
                            / "proxied-request-headers.json").read_text())
# A process of this computer that opens the socket itself sends its own Host.
OWN_HOST = {"Host": PUBLIC_HOST, "X-Forwarded-Host": None}


def unix_get(f, path, headers=None, more: str = "") -> tuple[int, bytes]:
    """GET `path` on the chat's Unix socket with the headers tailscale serve
    sends there: `Host: localhost`, the browser's host in X-Forwarded-Host,
    the source and the identity headers. `headers` replaces one (None takes
    it out); `more` is further raw header lines."""
    h = {**SERVE_HEADERS["unix"]["headers"], **(headers or {})}
    head = f"GET {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in h.items()
                                               if v is not None) + more
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(5)
        s.connect(f.unix_path)
        s.sendall((head + "Connection: close\r\n\r\n").encode())
        got = b""
        while chunk := s.recv(65536):
            got += chunk
    line = got.split(b"\r\n", 1)[0].split()
    return (int(line[1]) if len(line) > 1 else 0), got


def test_on_the_unix_socket_the_daemon_signs_in_on_any_release_from_the_floor(unix_chat):
    """The socket is the proof: a root Tailscale daemon process named by the
    kernel, on a release the TCP rule refuses; the path comes with or
    without the base path (tailscale serve may take it off)."""
    f, peer = unix_chat
    st = os.lstat(f.unix_path)
    assert stat.S_ISSOCK(st.st_mode) and st.st_mode & 0o777 == 0o600
    assert unix_get(f, f"{f.base_path}/api/me")[0] == 200
    assert unix_get(f, "/api/me")[0] == 200
    assert via(f, PEER4)[0] == 401                                 # the same release over TCP


def test_on_the_unix_socket_anything_but_the_daemon_is_refused(unix_chat, monkeypatch):
    f, peer = unix_chat
    for cred, daemon in (((4321, 1000, 1000), True), ((4321, 0, 0), False), (None, True)):
        peer["cred"], peer["daemon"] = cred, daemon
        status, body = unix_get(f, "/api/me", OWN_HOST)
        assert status == 401, cred
        assert unix_get(f, "/api/me", {**OWN_HOST, **cookie_of(f)})[0] == 200, cred
    peer["cred"], peer["daemon"] = (4321, 0, 0), True
    for source in (OWN4, "127.0.0.1", "192.0.2.10", None):           # the source checks hold
        assert unix_get(f, "/api/me", {"X-Forwarded-For": source})[0] == 401, source
    monkeypatch.setattr(ts, "read_facts", lambda run=None: (ts.NodeFacts(ADDRS, "1.96.0"), ""))
    assert unix_get(f, "/api/me")[0] == 401                         # and the floor


def test_the_stand_in_sends_the_headers_the_daemon_sends():
    """The record of the proxy's headers names its release, and its values
    are this file's made-up ones: on the socket `Host` is the backend URL's
    host and the browser's is in X-Forwarded-Host; over TCP `Host` stays."""
    assert "v1.106.6" in SERVE_HEADERS["read_from"]
    unix, tcp = SERVE_HEADERS["unix"]["headers"], SERVE_HEADERS["tcp"]["headers"]
    assert unix["Host"] == "localhost" and tcp["Host"] == PUBLIC_HOST
    assert unix["X-Forwarded-Host"] == tcp["X-Forwarded-Host"] == PUBLIC_HOST
    assert SERVE_HEADERS["browser_asked"]["Host"] == PUBLIC_HOST
    for h in (unix, tcp):
        assert h["Tailscale-User-Login"] == LOGIN and h["X-Forwarded-For"] == PEER4
        assert h["X-Forwarded-Proto"] == "https" and "Tailscale-Headers-Info" in h


def _location(got: bytes) -> str:
    for line in got.split(b"\r\n\r\n", 1)[0].split(b"\r\n")[1:]:
        k, _, v = line.partition(b":")
        if k.strip().lower() == b"location":
            return v.strip().decode()
    return ""


def test_on_the_unix_socket_the_host_is_the_one_the_daemon_forwards(unix_chat):
    """tailscale serve sends `Host: localhost` to a Unix socket and the
    name the browser asked for in X-Forwarded-Host: the API answers the
    owner, and the page is served at the install's one address with no
    redirect; another name of this server goes there once."""
    f, _peer = unix_chat
    assert unix_get(f, f"{f.base_path}/api/me")[0] == 200
    assert unix_get(f, "/api/me")[0] == 200
    nav = {"Sec-Fetch-Mode": "navigate"}
    status, got = unix_get(f, f"{f.base_path}/", nav)
    assert status == 200 and not _location(got)
    status, got = unix_get(f, f"{f.base_path}/", {**nav, "X-Forwarded-Host": "host:8444"})
    assert status == 302 and _location(got) == PUBLIC_URL + "/"
    # the browser follows it: the same request under the public name
    assert unix_get(f, f"{f.base_path}/", nav)[0] == 200


def test_on_the_unix_socket_a_forwarded_host_must_be_one_name_of_this_server(unix_chat, caplog):
    """The daemon's connection: X-Forwarded-Host decides, `Host` does not.
    Another name, none, two headers or two values are refused, and the log
    says once that the direct address is broken."""
    f, _peer = unix_chat
    wf._HOST_REFUSAL_LOGGED.clear()
    with caplog.at_level(logging.WARNING, logger=wf.log.name):
        for bad in ("evil.example.test", "evil.example.test:8444", "host.example.test:8445",
                    "localhost", f"{PUBLIC_HOST}, {PUBLIC_HOST}", "", None):
            assert unix_get(f, "/api/me", {"X-Forwarded-Host": bad})[0] == 421, bad
        assert unix_get(f, "/api/me", {"Host": PUBLIC_HOST, "X-Forwarded-Host": None})[0] == 421
        assert unix_get(f, "/api/me", more=f"X-Forwarded-Host: {PUBLIC_HOST}\r\n")[0] == 421
        assert unix_get(f, "/api/me", {"Host": "evil.example.test"})[0] == 200
    said = [r for r in caplog.records if "does not answer for" in r.getMessage()]
    assert len(said) == 1 and "421" in said[0].getMessage()
    # a refused name never redirects the page either
    status, got = unix_get(f, f"{f.base_path}/", {"Sec-Fetch-Mode": "navigate",
                                                 "X-Forwarded-Host": "evil.example.test"})
    assert status == 200 and not _location(got)


def test_a_forwarded_host_is_read_from_the_daemon_only(unix_chat):
    """X-Forwarded-Host from a peer of the socket that is not the root
    Tailscale daemon is that peer's own text: `Host` decides, as on TCP."""
    f, peer = unix_chat
    for cred, daemon in (((4321, 1000, 1000), True), ((4321, 0, 0), False), (None, True)):
        peer["cred"], peer["daemon"] = cred, daemon
        assert unix_get(f, "/api/me", cookie_of(f))[0] == 421, cred
        assert unix_get(f, "/api/me", {"Host": PUBLIC_HOST, "X-Forwarded-Host": "evil.example.test",
                                       **cookie_of(f)})[0] == 200, cred
        status, got = unix_get(f, f"{f.base_path}/", {"Sec-Fetch-Mode": "navigate",
                                                     "X-Forwarded-Host": "host:8444"})
        assert status == 200 and not _location(got), cred


def test_a_forwarded_host_refused_for_its_peer_is_logged_once_with_the_reason(unix_chat, caplog):
    """A request that carries X-Forwarded-Host on a connection the peer
    check does not take for the daemon's is how tailscale serve looks on a
    computer where that check fails: the 421 leaves one log line with what
    the kernel said of the peer, and never the header's text. A refused
    request with no X-Forwarded-Host says nothing."""
    f, peer = unix_chat
    for cred, daemon, why in (((4321, 1000, 1000), True, "uid 1000, not as root"),
                              ((4321, 0, 0), False, "uid 0, and the check for the Tailscale "
                                                    "daemon said no"),
                              (None, True, "named no peer")):
        peer["cred"], peer["daemon"] = cred, daemon
        wf._HOST_REFUSAL_LOGGED.clear()
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger=wf.log.name):
            assert unix_get(f, "/api/me", {"Host": "evil.example.test",
                                           "X-Forwarded-Host": None})[0] == 421
            assert not [r for r in caplog.records if "X-Forwarded-Host" in r.getMessage()]
            for _ in range(2):
                assert unix_get(f, "/api/me", {"X-Forwarded-Host": "name.example.test"})[0] == 421
            # a request that passes says nothing
            assert unix_get(f, "/api/me", {"Host": PUBLIC_HOST, **cookie_of(f)})[0] == 200
        said = [r.getMessage() for r in caplog.records if "X-Forwarded-Host" in r.getMessage()]
        assert len(said) == 1 and why in said[0] and "421" in said[0], (cred, said)
        assert "name.example.test" not in said[0]
    # the two kinds are separate lines: the daemon's own refusal still speaks
    peer["cred"], peer["daemon"] = (4321, 0, 0), True
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=wf.log.name):
        assert unix_get(f, "/api/me", {"X-Forwarded-Host": None})[0] == 421
    assert [r for r in caplog.records if "tailscale serve asked for a host" in r.getMessage()]


def test_the_sockets_host_and_sign_in_share_one_peer_check(monkeypatch):
    """daemon_on_socket is the one peer check of the Unix socket: a root
    daemon process named by the kernel on a connection still up. The host
    decision and the sign-in both follow it."""
    import email
    sent = email.message_from_string(
        f"Host: localhost\nX-Forwarded-Host: {PUBLIC_HOST}\nTailscale-User-Login: {LOGIN}\n\n")
    monkeypatch.setattr(ts, "unix_peer", lambda conn: (4321, 0, 0))
    monkeypatch.setattr(ts, "is_daemon", lambda pid, uid: True)
    up = {"is": True}
    monkeypatch.setattr(wf, "connection_up", lambda conn: up["is"])

    def judge(forwarded, transport="tcp"):
        return ""
    assert wf.daemon_on_socket(None, wf.UNIX_PEER)
    assert not wf.daemon_on_socket(None, ("127.0.0.1", 5))
    assert wf.effective_host(None, wf.UNIX_PEER, sent) == PUBLIC_HOST
    assert wf.login_refusal(None, wf.UNIX_PEER, sent, LOGIN, header_refusal=judge) == (True, "")
    up["is"] = False                                  # the connection reset after the lookup
    assert not wf.daemon_on_socket(None, wf.UNIX_PEER)
    assert wf.effective_host(None, wf.UNIX_PEER, sent) == "localhost"
    assert wf.login_refusal(None, wf.UNIX_PEER, sent, LOGIN, header_refusal=judge) == (False, "")
    up["is"] = True
    monkeypatch.setattr(wf, "daemon_on_socket", lambda conn, client_address: False)
    assert wf.effective_host(None, wf.UNIX_PEER, sent) == "localhost"
    assert wf.login_refusal(None, wf.UNIX_PEER, sent, LOGIN, header_refusal=judge) == (False, "")


def test_a_forwarded_host_is_never_read_over_tcp(fe):
    """The TCP listener, a connection the peer check takes for tailscaled's
    too: `Host` decides and X-Forwarded-Host changes nothing, so
    tailscale serve to the loopback port works as before."""
    assert owner(fe, "GET", "/api/me", headers=SERVE_HEADERS["tcp"]["headers"])[0] == 200
    assert owner(fe, "GET", "/api/me", headers={"X-Forwarded-Host": "evil.example.test"})[0] == 200
    for host in ("localhost", "evil.example.test"):
        assert owner(fe, "GET", "/api/me",
                     headers={"Host": host, "X-Forwarded-Host": PUBLIC_HOST})[0] == 421, host
    status, h, _b = call(fe, "GET", "/", headers={
        "Host": PUBLIC_HOST, "X-Forwarded-Host": "host:8444", "Sec-Fetch-Mode": "navigate"})
    assert status == 200 and not h.get("Location")
    import email
    sent = email.message_from_string("Host: a.example.test\nX-Forwarded-Host: b.example.test\n\n")
    assert wf.effective_host(None, ("127.0.0.1", 5), sent) == "a.example.test"


def test_on_the_unix_socket_the_real_peer_is_this_test_and_not_root(tmp_path, monkeypatch):
    """With the kernel's own answer the test process is the peer: not root,
    not the daemon, so the header is refused."""
    if not (sys.platform.startswith("linux") and hasattr(socket, "SO_PEERCRED")):
        pytest.skip("Linux only")
    a, b = socket.socketpair(socket.AF_UNIX)
    try:
        assert ts.unix_peer(a) == (os.getpid(), os.geteuid(), os.getegid())
    finally:
        a.close()
        b.close()
    short = Path(tempfile.mkdtemp(prefix="ea-us-", dir="/tmp"))
    short.chmod(0o700)
    monkeypatch.setattr(ts, "read_facts", lambda run=None: (UNLISTED, ""))
    f = make(tmp_path, unix_socket=str(short / "s.sock"))
    del f.header_refusal
    f.start()
    try:
        if os.geteuid() != 0:
            assert unix_get(f, "/api/me", OWN_HOST)[0] == 401
            assert unix_get(f, "/api/me")[0] == 421        # its X-Forwarded-Host is not read
    finally:
        f.stop()
        shutil.rmtree(short, ignore_errors=True)


def test_the_socket_file_is_the_chats_alone(tmp_path, caplog):
    """A stale socket of the chat's is replaced; anything else at the path is
    left alone, and the TCP listener serves alone; stop() removes the
    chat's socket."""
    if not (sys.platform.startswith("linux") and hasattr(socket, "SO_PEERCRED")):
        pytest.skip("Linux only")
    short = Path(tempfile.mkdtemp(prefix="ea-us-", dir="/tmp"))
    short.chmod(0o700)
    try:
        path = short / "s.sock"
        old = socket.socket(socket.AF_UNIX)
        old.bind(str(path))
        old.close()                                                 # a stale socket file
        f = make(tmp_path / "a", unix_socket=str(path))
        f.start()
        assert f._unix_server is not None and stat.S_ISSOCK(os.lstat(path).st_mode)
        f.stop()
        assert not path.exists()
        path.write_text("not a socket")
        caplog.set_level(logging.WARNING, logger="chat.web")
        g = make(tmp_path / "b", unix_socket=str(path))
        g.start()
        try:
            assert g._unix_server is None and path.read_text() == "not a socket"
            assert any("no Unix socket" in r.getMessage() for r in caplog.records)
            assert owner(g, "GET", "/api/me")[0] == 200            # TCP serves
        finally:
            g.stop()
        assert path.read_text() == "not a socket"
    finally:
        shutil.rmtree(short, ignore_errors=True)
    assert WebFrontend({"unix_socket": ""}, store_path=tmp_path / "x" / "s").unix_path == ""
    if sys.platform.startswith("linux"):
        assert WebFrontend({}, store_path=tmp_path / "x" / "s").unix_path \
            == str(tmp_path / "x" / wf.UNIX_SOCKET_FILE)


def test_the_daemon_process_is_known_by_its_executable_or_systemds_main_pid(monkeypatch):
    monkeypatch.setattr(ts, "_exe", lambda pid: "/usr/sbin/tailscaled" if pid == 10 else
                        "/usr/sbin/tailscaled (deleted)" if pid == 11 else
                        "/usr/bin/python3" if pid == 12 else None)
    assert ts.is_daemon(10, 0) and ts.is_daemon(11, 0)
    assert not ts.is_daemon(12, 0) and not ts.is_daemon(10, 1000) and not ts.is_daemon(0, 0)
    asked = []
    monkeypatch.setattr(ts, "daemon_main_pids",
                        lambda refresh=False, run=None: asked.append(refresh) or frozenset({20}))
    assert ts.is_daemon(20, 0) and not ts.is_daemon(21, 0) and asked == [False, False, True]
    monkeypatch.setattr(ts, "daemon_main_pids", lambda refresh=False, run=None: None)
    monkeypatch.setattr(ts, "_comm", lambda pid: "tailscaled" if pid == 30 else "sh")
    assert ts.is_daemon(30, 0) and not ts.is_daemon(31, 0)


def test_systemds_main_pids_are_read_and_kept(monkeypatch):
    real = REAL_MAIN_PIDS
    monkeypatch.setattr(ts, "_first_trusted", lambda paths: "/usr/bin/systemctl")
    monkeypatch.setattr(ts, "_pids", {"pids": frozenset(), "at": 0.0})
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="555\n" if argv[-1] == "tailscaled.service"
                               else "0\n", stderr="")
    assert real(run=run) == frozenset({555}) and len(calls) == 2
    assert real(run=run) == frozenset({555}) and len(calls) == 2      # kept
    monkeypatch.setattr(ts, "_first_trusted", lambda paths: None)
    assert real(run=run) is None


def _deny_dropin(d: Path, unit: str = "tailscaled.service") -> str:
    """A drop-in as the root step writes it, under a stand-in unit dir."""
    path = d / f"{unit}.d" / ts.DENY_DROPIN
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("[Service]\nExecStartPre=+/usr/local/libexec/ea-tailscaled-api-deny.sh --dir\n")
    path.chmod(0o644)
    return str(path)


def test_whether_the_assistant_is_kept_out_of_the_local_api(tmp_path, monkeypatch):
    """Blocked only when the socket's directory refuses the account (a mode
    or ACL on the socket alone is not enough: a connection made before it
    may still be open), the daemon started after the root step's drop-in
    was in place, and the daemon opens no proxy listener."""
    monkeypatch.setattr(wf, "DARWIN", False)             # the Linux path, on a Mac too
    monkeypatch.setattr(ts, "DARWIN", False)
    me = os.geteuid()
    other = SimpleNamespace(pw_uid=me + 4242, pw_gid=me + 4242)
    monkeypatch.setattr(ts.pwd, "getpwnam", lambda u: other if u == "assistant" else
                        (_ for _ in ()).throw(KeyError(u)))
    monkeypatch.setattr(ts.os, "getgrouplist", lambda u, g: [g])
    monkeypatch.setattr(ts, "DROPIN_DIR", str(tmp_path / "units"))
    monkeypatch.setattr(ts, "_ROOT_UID", me)
    dropin = _deny_dropin(tmp_path / "units")
    after = str(int((time.monotonic() + 5) * 1e6))
    before = str(int((time.monotonic() - 3600) * 1e6))
    unit = {"v": ("tailscaled.service", {"MainPID": "4242", "ExecMainStartTimestampMonotonic": after,
                                         "DropInPaths": dropin})}
    proxy = {"v": False}

    def blocked(p):
        return ts.resident_blocked("assistant", (p,), unit=unit["v"], proxies=lambda pid: proxy["v"])
    d = Path(tempfile.mkdtemp(prefix="ea-api-", dir="/tmp"))
    try:
        d.chmod(0o755)
        sock = socket.socket(socket.AF_UNIX)
        sock.bind(str(d / "api.sock"))
        sock.close()
        p = str(d / "api.sock")
        os.chmod(p, 0o666)
        assert blocked(p) is False                                    # open
        os.chmod(p, 0o660)
        assert blocked(p) is False                                    # the socket alone: no
        d.chmod(0o700)
        assert blocked(p) is True                                     # the directory refuses it
        proxy["v"] = True
        assert blocked(p) is False                                    # a proxy listener
        proxy["v"] = None
        assert blocked(p) is False                                    # its command line unread
        proxy["v"] = False
        unit["v"] = ("tailscaled.service", dict(unit["v"][1], ExecMainStartTimestampMonotonic=before))
        assert blocked(p) is False                                    # started before the deny
        unit["v"] = ("tailscaled.service", dict(unit["v"][1], ExecMainStartTimestampMonotonic=after,
                                                DropInPaths=""))
        assert blocked(p) is False                                    # systemd never loaded it
        unit["v"] = None
        assert blocked(p) is False                                    # no unit to judge
        d.chmod(0o755)
        assert ts.resident_blocked("nobody-here", (p,)) is None
        assert ts.resident_blocked("assistant", (str(d / "missing.sock"),)) is None
        assert ts.resident_blocked("", (p,)) is None
    finally:
        d.chmod(0o755)
        shutil.rmtree(d, ignore_errors=True)
    os.chmod(dropin, 0o666)
    assert not ts.deny_started("tailscaled.service", {"ExecMainStartTimestampMonotonic": after,
                                                      "DropInPaths": dropin})   # others may write it


def test_the_daemon_unit_and_its_command_line(tmp_path, monkeypatch):
    shows = {"tailscaled.service": {"MainPID": "0"},
             "snap.tailscale.tailscaled.service": {"MainPID": "77", "DropInPaths": "x"}}
    assert ts.daemon_unit(lambda unit, props: shows[unit]) == (
        "snap.tailscale.tailscaled.service", shows["snap.tailscale.tailscaled.service"])
    assert ts.daemon_unit(lambda unit, props: None) is None
    proc = tmp_path / "proc"
    for pid, args in ((5, [b"/usr/sbin/tailscaled", b"--state=x"]),
                      (6, [b"/usr/sbin/tailscaled", b"--socks5-server=localhost:1055"]),
                      (7, [b"/usr/sbin/tailscaled", b"--outbound-http-proxy-listen=localhost:1"])):
        (proc / str(pid)).mkdir(parents=True)
        (proc / str(pid) / "cmdline").write_bytes(b"\0".join(args) + b"\0")
    assert ts.daemon_proxies(5, str(proc)) is False
    assert ts.daemon_proxies(6, str(proc)) is True and ts.daemon_proxies(7, str(proc)) is True
    assert ts.daemon_proxies(8, str(proc)) is None            # unreadable: unknown, never blocked
    monkeypatch.setattr(ts, "_first_trusted", lambda paths: "/usr/bin/systemctl")
    seen = []

    def run(argv, **kw):
        seen.append(argv)
        return SimpleNamespace(returncode=0, stdout="MainPID=5\nDropInPaths=/a /b\n", stderr="")
    assert REAL_UNIT_SHOW("tailscaled.service", ("MainPID", "DropInPaths"), run) == {
        "MainPID": "5", "DropInPaths": "/a /b"}
    assert seen[0][-1] == "--property=MainPID,DropInPaths"


def acl(*entries) -> bytes:
    return struct.pack("<I", 2) + b"".join(struct.pack("<HHI", t, p, i) for t, p, i in entries)


def test_the_acl_rules(monkeypatch):
    U, NU, G, NG, M, O = 0x01, 0x02, 0x04, 0x08, 0x10, 0x20
    st = os.stat_result((stat.S_IFSOCK | 0o666, 0, 0, 1, 0, 0, 0, 0, 0, 0))   # root's, 0666
    who, gids = 1234, {1234}
    plain = [(U, 6, 0), (G, 6, 0), (O, 6, 0)]
    assert ts.grants(st, plain, who, gids, 2)
    assert not ts.grants(st, plain + [(NU, 0, who), (M, 6, 0)], who, gids, 2)   # setfacl u:x:-
    assert ts.grants(st, plain + [(NU, 6, 4242), (M, 6, 0)], who, gids, 2)      # someone else's
    assert not ts.grants(st, plain + [(NU, 6, who), (M, 4, 0)], who, gids, 2)   # cut by the mask
    assert not ts.grants(st, [(U, 6, 0), (G, 6, 0), (NG, 0, 1234), (O, 6, 0), (M, 6, 0)],
                         who, gids, 2)                                         # its group refused
    assert ts.grants(st, None, who, gids, 2) and ts.grants(st, None, 0, set(), 2)
    st2 = os.stat_result((stat.S_IFSOCK | 0o660, 0, 0, 1, 0, 0, 0, 0, 0, 0))
    assert not ts.grants(st2, None, who, gids, 2) and ts.grants(st2, None, who, {0}, 2)
    monkeypatch.setattr(ts.os, "getxattr",
                        lambda path, name: acl((U, 6, 0), (NU, 0, who), (G, 6, 0), (M, 6, 0),
                                               (O, 6, 0)), raising=False)
    assert ts._acl("/made/up") == [(U, 6, 0), (NU, 0, who), (G, 6, 0), (M, 6, 0), (O, 6, 0)]
    monkeypatch.setattr(ts.os, "getxattr", lambda path, name: b"\x01\x00", raising=False)
    with pytest.raises(ValueError):
        ts._acl("/made/up")

    def none(path, name):
        raise OSError(errno.ENODATA, "no ACL")
    monkeypatch.setattr(ts.os, "getxattr", none, raising=False)
    assert ts._acl("/made/up") is None


def test_the_daemons_facts_are_kept_and_read_again(monkeypatch):
    calls = []
    answers = [(None, "test: down"), (FACTS, ""), (FACTS, "")]
    monkeypatch.setattr(ts, "read_facts", lambda run=None: calls.append(1) or answers[len(calls) - 1])
    clock = [1000.0]
    monkeypatch.setattr(ts, "_clock", lambda: clock[0])
    monkeypatch.setattr(ts, "TTL_S", 60.0)
    monkeypatch.setattr(ts, "RETRY_S", 30.0)
    assert ts.node_facts() is None and ts.last_problem() == "test: down"
    clock[0] += 10
    assert ts.node_facts() is None and len(calls) == 1          # a failure is kept RETRY_S
    assert ts.node_facts(refresh=True) is None and len(calls) == 1   # refresh is rate-limited
    clock[0] += 25
    assert ts.node_facts() == FACTS and len(calls) == 2 and ts.last_problem() == ""
    clock[0] += 59
    assert ts.node_facts() == FACTS and len(calls) == 2          # a good read is kept TTL_S
    clock[0] += 2
    assert ts.node_facts() == FACTS and len(calls) == 3


def test_a_slow_daemon_read_holds_no_other_request(monkeypatch):
    """One caller reads; while it waits on the daemon, another takes the
    last answer at once (or waits at most WAIT_S for a first one)."""
    gate, started = threading.Event(), threading.Event()

    def slow(run=None):
        started.set()
        gate.wait(5)
        return UNLISTED, ""
    monkeypatch.setattr(ts, "_cache", {"facts": FACTS, "at": 1.0, "why": "", "reading": None})
    monkeypatch.setattr(ts, "read_facts", slow)
    monkeypatch.setattr(ts, "TTL_S", 0.0)
    got = []
    t = threading.Thread(target=lambda: got.append(ts.node_facts()))
    t.start()
    assert started.wait(5)
    t0 = time.monotonic()
    assert ts.node_facts() == FACTS and time.monotonic() - t0 < 1.0   # the last answer, at once
    gate.set()
    t.join(5)
    assert got == [UNLISTED]
    monkeypatch.setattr(ts, "_cache", {"facts": None, "at": 0.0, "why": "", "reading": None})
    gate.clear()
    started.clear()
    monkeypatch.setattr(ts, "WAIT_S", 0.2)
    t = threading.Thread(target=lambda: ts.node_facts())
    t.start()
    assert started.wait(5)
    t0 = time.monotonic()
    assert ts.node_facts() is None and time.monotonic() - t0 < 2.0     # waited WAIT_S, then none
    gate.set()
    t.join(5)


def test_the_daemon_is_read_from_a_trusted_cli_as_json(tmp_path, monkeypatch):
    status = {"Version": "1.106.6-t30c547a20-g232ccd588", "TUN": True, "BackendState": "Running",
              "TailscaleIPs": [OWN4, OWN6],
              "Self": {"TailscaleIPs": [OWN4, OWN6], "DNSName": "node.example.test."}}
    serve_cfg = {"Web": {"node.example.test:8444": {"Handlers": {
        "/chat": {"Proxy": "unix:/home/owner/.ea-private/webchat-serve.sock"}}},
        "node.example.test:443": {"Handlers": {"/deck": {"Proxy": "http://127.0.0.1:3050/deck"}}}}}
    seen = []

    def run(argv, **kw):
        seen.append((argv, kw))
        body = serve_cfg if argv[1] == "serve" else status
        return SimpleNamespace(returncode=0, stdout=json.dumps(body), stderr="")
    monkeypatch.setattr(ts, "cli_path", lambda: "/usr/bin/tailscale")
    facts, why = REAL_READ_FACTS(run)
    assert why == "" and facts == ts.NodeFacts(
        ADDRS, status["Version"], True, frozenset({"/home/owner/.ea-private/webchat-serve.sock"}))
    assert seen[0][0] == ["/usr/bin/tailscale", "status", "--json", "--peers=false"]
    assert seen[1][0] == ["/usr/bin/tailscale", "serve", "status", "--json"]
    assert seen[0][1]["timeout"] == ts.RUN_TIMEOUT_S
    assert ts.routes_to(facts, "/home/owner/.ea-private/webchat-serve.sock") is True
    assert ts.routes_to(facts, "/elsewhere.sock") is False
    assert ts.routes_to(facts._replace(serve_unix=None), "/x.sock") is None
    # a failed run, an answer that is not the status, no address, no CLI
    for answer in (SimpleNamespace(returncode=1, stdout="", stderr="x"),
                   SimpleNamespace(returncode=0, stdout="not json", stderr=""),
                   SimpleNamespace(returncode=0, stdout=json.dumps({"Version": "1.106.0",
                                                                    "TailscaleIPs": []}),
                                   stderr="")):
        facts, why = REAL_READ_FACTS(lambda argv, a=answer, **kw: a)
        assert facts is None and why, answer

    def timeout(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 5)
    assert REAL_READ_FACTS(timeout)[0] is None
    assert ts.parse_serve_unix("") == frozenset() and ts.parse_serve_unix("nope") is None
    n = len(seen)
    monkeypatch.setattr(ts, "cli_path", lambda: None)
    facts, why = REAL_READ_FACTS(run)
    assert facts is None and why.startswith("no Tailscale command") and len(seen) == n


def test_parse_serve_unix_reads_the_status_of_a_real_tailscale():
    """`tests/fixtures/tailscale_serve/captured-*-socket.json` is the output
    of `tailscale serve status --json` from a real client with a route to a
    Unix socket; the TCP capture names no socket."""
    fixtures = Path(__file__).resolve().parent / "fixtures" / "tailscale_serve"
    sockets = sorted(fixtures.glob("captured-*-socket.json"))
    tcps = sorted(fixtures.glob("captured-*-tcp.json"))
    assert sockets and tcps
    for f in sockets:
        text = f.read_text().replace("@SOCKET@", "/home/owner/.ea-private/webchat-serve.sock")
        assert ts.parse_serve_unix(text) == frozenset({"/home/owner/.ea-private/webchat-serve.sock"}), f.name
    for f in tcps:
        assert ts.parse_serve_unix(f.read_text()) == frozenset(), f.name


def test_only_a_cli_that_root_or_the_bot_alone_can_change_is_run(tmp_path):
    d = tmp_path / "bin"
    d.mkdir()
    cli = d / "tailscale"
    cli.write_text("#!/bin/sh\n")
    d.chmod(0o755)
    cli.chmod(0o755)
    assert ts._trusted_file(str(cli))
    cli.chmod(0o775)
    assert not ts._trusted_file(str(cli))                         # group may write it
    cli.chmod(0o755)
    d.chmod(0o777)
    assert not ts._trusted_file(str(cli))                         # anyone may replace it
    d.chmod(0o755)
    link = tmp_path / "link"
    link.symlink_to(cli)
    assert ts._trusted_file(str(link))                            # judged where it leads
    assert not ts._trusted_file(str(tmp_path / "missing"))
    assert not ts._trusted_file(str(d))                           # not a file


def test_the_forwarded_source_and_version_parsers():
    ip = ipaddress.ip_address
    assert ts.forwarded_source([PEER4]) == ip(PEER4)
    assert ts.forwarded_source([f"::ffff:{PEER4}"]) == ip(PEER4)
    for values in ([], [PEER4, PEER4], [""], [f"{PEER4},"], ["fe80::1%2"], [f"{PEER4}:1"],
                   ["100.064.0.10"], [f"{PEER4} {PEER6}"]):
        assert ts.forwarded_source(values) is None, values
    assert ts.parse_version("1.106.6-t30c547a20-g232ccd588") == (1, 106)
    assert ts.parse_version("1.98") == (1, 98)
    for text in ("", "v1.98.0", "unknown", "1", "1.98beta"):
        assert ts.parse_version(text) is None, text
    assert ts.parse_status(json.dumps({"Self": {"TailscaleIPs": [OWN6, "bad"]}})) \
        == ts.NodeFacts(frozenset({ip(OWN6)}), "", None)
    assert ts.parse_status(json.dumps({"TUN": False, "TailscaleIPs": [OWN4]})).tun is False
    assert ts.parse_status("[]") is None and ts.parse_status("{}") is None


def test_a_bind_says_whether_an_address_is_this_computers(monkeypatch):
    ip = ipaddress.ip_address
    assert ts.is_local_address(ip("127.0.0.1"), addrs=None, loose=False)
    assert not ts.is_local_address(ip("192.0.2.10"), addrs=None, loose=False)

    class Sock:
        def __init__(self, err):
            self.err = err

        def bind(self, addr):
            raise OSError(self.err, os.strerror(self.err))

        def close(self):
            pass
    for err, local in ((errno.EADDRNOTAVAIL, False), (errno.EACCES, True), (errno.ENOBUFS, True)):
        assert ts.is_local_address(ip(PEER4), lambda *a, e=err: Sock(e), addrs=None,
                                   loose=False) is local, err

    def no_socket(*a):
        raise OSError(errno.EAFNOSUPPORT, "no such family")
    assert not ts.is_local_address(ip(PEER6), no_socket, addrs=None, loose=False)  # no IPv6
    assert ts.is_local_address(ip(PEER4), no_socket, addrs=None, loose=False)      # unknown


def test_with_nonlocal_binds_the_interface_table_decides(tmp_path):
    """A host that lets anything bind any address: a bind proves nothing, so
    the interfaces' own table decides, and with no table every address
    counts as this computer's."""
    ip = ipaddress.ip_address
    table = frozenset({ip(OWN4)})
    assert ts.is_local_address(ip(OWN4), addrs=table, loose=True)
    assert not ts.is_local_address(ip(PEER4), addrs=table, loose=True)
    assert ts.is_local_address(ip(PEER4), addrs=None, loose=True)
    fib = tmp_path / "fib_trie"
    fib.write_text("Main:\n  +-- 0.0.0.0/0 3 0 5\n     |-- 0.0.0.0\n        /0 universe UNICAST\n"
                   f"     +-- 100.64.0.0/10 2 0 2\n        |-- {OWN4}\n           /32 host LOCAL\n"
                   f"        |-- {PEER4}\n           /32 link UNICAST\n")
    v6 = tmp_path / "if_inet6"
    v6.write_text("fd7a115ca1e000000000000000000001 0b 80 00 80 tailscale0\n")
    assert ts.interface_addresses(str(fib), str(v6)) == frozenset({ip(OWN4), ip(OWN6)})
    assert ts.interface_addresses(str(tmp_path / "missing"), str(v6)) is None


def test_the_posture_for_the_doctor_and_the_status_light(monkeypatch):
    monkeypatch.setattr(ts, "DARWIN", False)             # the Linux posture, on a Mac too
    sock = "/home/owner/.ea-private/webchat-serve.sock"
    line = f"sudo tailscale serve --bg --https=8444 --set-path /chat unix:{sock}"
    level, detail, fix = ts.posture(None, ts.NO_CLI)
    assert level == "info" and "pairing token only" in detail and not fix
    level, detail, fix = ts.posture(None, "`tailscale status` failed; is tailscaled running?")
    assert level == "warn" and "tailscale status" in fix
    level, detail, fix = ts.posture(ts.NodeFacts(ADDRS, "1.94.1"))
    assert level == "warn" and "older than 1.98" in detail and "apt-get" in fix
    routed = UNLISTED._replace(serve_unix=frozenset({sock}))
    level, detail, fix = ts.posture(routed, socket_path=sock, serve_line=line)
    assert level == "ok" and "Unix socket" in detail and not fix
    level, detail, fix = ts.posture(UNLISTED, socket_path=sock, serve_line=line, blocked=False)
    assert level == "warn" and "pairing token only" in detail
    assert line in fix and ts.LOCAL_API_STEP in fix
    level, detail, fix = ts.posture(UNLISTED, socket_path=sock, serve_line=line, blocked=True)
    assert level == "warn" and "weaker mode" in detail and line in fix
    level, detail, fix = ts.posture(FACTS, socket_path=sock, serve_line=line, blocked=False)
    assert level == "warn" and "weaker mode" in detail and line in fix
    level, detail, fix = ts.posture(FACTS, socket_path=sock, serve_line=line, tcp_mode="off")
    assert level == "warn" and "every browser pairs" in detail
    level, detail, fix = ts.posture(ts.NodeFacts(ADDRS, "1.98.0", False), socket_path=sock,
                                    serve_line=line)
    assert level == "warn" and "userspace networking" in detail
    mine, other = object(), object()
    ts.publish_posture(lambda: ("warn", "d", "f"), owner=mine)
    assert ts.current_posture() == ("warn", "d", "f")
    assert ts.current_posture(owner=mine) == ("warn", "d", "f")
    assert ts.current_posture(owner=other) is None        # another chat's store: not ours
    ts.publish_posture(None)
    assert ts.current_posture() is None


def test_the_login_check_other_servers_share(monkeypatch):
    """login_refusal: nothing to judge without the login; refused off a
    daemon connection; the judge decides on one. serve_login_ok is its
    yes or no for a request handler."""
    class Headers(dict):
        def get_all(self, name):
            return [self[name]] if name in self else None
    h = Headers({"Tailscale-User-Login": LOGIN, "X-Forwarded-For": PEER4})
    conn = SimpleNamespace(getsockname=lambda: ("127.0.0.1", 8470), getpeername=lambda: 1)
    yes = lambda fwd, transport="tcp": ""                                   # noqa: E731
    assert wf.login_refusal(conn, ("127.0.0.1", 5), Headers(), LOGIN, header_refusal=yes) is None
    assert wf.login_refusal(conn, ("127.0.0.1", 5), h, "", header_refusal=yes) is None
    assert wf.login_refusal(conn, ("127.0.0.1", 5), h, "x@example.test", header_refusal=yes) is None
    assert wf.login_refusal(conn, ("127.0.0.1", 5), h, LOGIN, peer_check=lambda p, l: True,
                            header_refusal=yes) == (True, "")
    assert wf.login_refusal(conn, ("127.0.0.1", 5), h, LOGIN, peer_check=lambda p, l: False,
                            header_refusal=yes)[0] is False
    assert wf.login_refusal(conn, ("192.0.2.1", 5), h, LOGIN, peer_check=lambda p, l: True,
                            header_refusal=yes) == (False, "")
    assert wf.login_refusal(conn, ("127.0.0.1", 5), h, LOGIN, peer_check=lambda p, l: True,
                            header_refusal=lambda fwd, transport="tcp": "no") == (False, "no")
    handler = SimpleNamespace(connection=conn, client_address=("127.0.0.1", 5), headers=h)
    monkeypatch.setattr(wf, "peer_is_tailscaled", lambda p, l: False)
    assert wf.serve_login_ok(handler, LOGIN) is False
    monkeypatch.setattr(wf, "peer_is_tailscaled", lambda p, l: True)
    monkeypatch.setattr(ts, "read_facts", lambda run=None: (FACTS, ""))
    assert wf.serve_login_ok(handler, LOGIN) is True
    monkeypatch.setattr(ts, "_cache", {"facts": None, "at": 0.0, "why": "", "reading": None})
    monkeypatch.setattr(ts, "read_facts", lambda run=None: (UNLISTED, ""))
    assert wf.serve_login_ok(handler, LOGIN, resident_user="") is False


def test_on_linux_a_request_whose_connection_resets_before_the_lookup_is_refused(tmp_path,
                                                                                monkeypatch):
    """The race (#939): a client sends the owner's login, then resets its
    connection, which frees the address pair; a tailscaled socket that took
    the pair before the lookup would answer it. Here the lookup waits for
    the reset and then answers tailscaled's uid: the check that the
    connection is still up refuses the request, and nothing is posted. The
    same request on a connection that stays up is the owner's."""
    monkeypatch.setattr(wf, "DARWIN", False)             # the Linux path, on a Mac too
    monkeypatch.setattr(ts, "DARWIN", False)
    from test_web_frontend import catcher
    f = make(tmp_path, tailscaled=False)
    f.header_refusal = lambda forwarded, **kw: ""
    f.start()
    try:
        got, ev = catcher(f)
        in_lookup, reset, decided = threading.Event(), threading.Event(), []
        daemon_uid = os.geteuid() + 4242
        monkeypatch.setattr(wf, "tailscaled_uid", lambda refresh=False: daemon_uid)

        def lookup(peer, local):
            in_lookup.set()
            reset.wait(5)
            time.sleep(0.2)                   # the reset has reached this end
            return daemon_uid
        real_up = wf.connection_up

        def up(conn):
            decided.append(real_up(conn))
            return decided[-1]
        monkeypatch.setattr(wf, "peer_uid", lookup)
        monkeypatch.setattr(wf, "connection_up", up)
        body = json.dumps({"text": "a forged post"}).encode()
        head = _post_head(f, "/api/channels/main/messages",
                          f"Content-Length: {len(body)}\n").replace("\n", "\r\n") + "\r\n"
        s = socket.create_connection(("127.0.0.1", f.port), timeout=5)
        s.sendall(head.encode() + body)
        assert in_lookup.wait(5)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        s.close()
        reset.set()
        for _ in range(100):
            if decided:
                break
            time.sleep(0.05)
        assert decided == [False]
        assert not ev.wait(0.5) and not got
        # the same request on a connection that stays up
        status, _answer = raw(f, _post_head(f, "/api/channels/main/messages",
                                            f"Content-Length: {len(body)}\n"), body)
        assert status == 200 and decided[-1] is True and ev.wait(5)
    finally:
        f.stop()


# S1: what the bot serves at all


def test_a_block_from_ea_config_never_serves(tmp_path, caplog):
    caplog.set_level(logging.ERROR, logger="chat.web")
    standalone = WebFrontend({"port": 0}, store_path=tmp_path / "a" / "webchat.sqlite")
    with pytest.raises(ChatError, match="owner-private chat.json"):
        standalone.start()
    assert standalone._server is None and not (tmp_path / "a").exists()
    # under a composite: logged, the shadow switched off, the primary alone
    primary = MemoryFrontend()
    web = WebFrontend({"port": 0}, store_path=tmp_path / "b" / "webchat.sqlite")
    fe = ShadowFrontend(primary, web, backfill_days=7)
    fe.start()
    try:
        assert web.refused and fe.shadow_off == web.refused and web._server is None
        ref = fe.post("C_MAIN", "still posted")
        assert ref == primary.posts[-1]["ref"]
        assert fe.backfill()["copied"] == 0 and fe._backfill_thread is None
        assert not (tmp_path / "b").exists()                  # nothing written there
        assert "not serving" in caplog.text and "runs on memory alone" in caplog.text
    finally:
        fe.stop()


def test_load_frontend_trusts_only_the_private_chat_json(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_pkg.owner_trust, "is_owner_process", lambda: True)
    priv = tmp_path / "priv"
    priv.mkdir(mode=0o700)
    (priv / "chat.json").write_text(json.dumps({"frontend": "web", "web": {"port": 0}}))
    (priv / "chat.json").chmod(0o600)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    f = chat_pkg.load_frontend(env={})
    assert f.trusted_config is True and f.store_path == priv / "webchat.sqlite"
    f.start()
    try:
        assert f._server is not None and f.refused is None
        assert (priv / wf.PAIR_FILE).stat().st_mode & 0o777 == 0o600
    finally:
        f.stop()
    (tmp_path / "ea" / "config").mkdir(parents=True)
    (tmp_path / "ea" / "config" / "ea-config.json").write_text(
        json.dumps({"chat": {"frontend": "web", "web": {"port": 0}}}))
    assert chat_pkg.load_frontend(ea_dir=tmp_path / "ea", env={}).trusted_config is False


def test_the_store_and_token_must_be_private_and_outside_the_resident_tree(tmp_path):
    def try_start(f):
        try:
            f.start()
        except ChatError:
            pass
        finally:
            f.stop()
        return f.refused or ""

    open_dir = tmp_path / "open"
    open_dir.mkdir(mode=0o755)
    open_dir.chmod(0o755)
    f = WebFrontend({"port": 0}, store_path=open_dir / "webchat.sqlite", trusted_config=True)
    assert "must be 0700" in try_start(f)
    assert list(open_dir.iterdir()) == []                   # no store made there

    priv = tmp_path / "priv"
    priv.mkdir(mode=0o700)
    tok = priv / "webchat-pair.token"
    tok.write_text("x" * 43 + "\n")
    tok.chmod(0o644)
    f = WebFrontend({"port": 0}, store_path=priv / "webchat.sqlite", trusted_config=True)
    assert "must be 0600" in try_start(f)
    tok.chmod(0o600)
    os.link(tok, tmp_path / "second-name")
    assert "2 links" in try_start(WebFrontend({"port": 0}, store_path=priv / "webchat.sqlite",
                                              trusted_config=True))
    (tmp_path / "second-name").unlink()

    # a token file in a directory others may write
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o777)
    (shared / "t").write_text("y" * 43)
    (shared / "t").chmod(0o600)
    f = WebFrontend({"port": 0, "pair_token_file": str(shared / "t")},
                    store_path=priv / "webchat.sqlite", trusted_config=True)
    assert "writable by group or others" in try_start(f)
    shared.chmod(0o700)

    # inside the resident's tree, private or not: refused before anything
    # is written there
    tree = tmp_path / "resident-home"
    (tree / "state").mkdir(parents=True, mode=0o700)
    f = WebFrontend({"port": 0}, store_path=tree / "state" / "webchat.sqlite",
                    trusted_config=True, untrusted_roots=(tree,))
    assert "inside" in try_start(f)
    assert list((tree / "state").iterdir()) == []
    f = WebFrontend({"port": 0}, store_path=tree / "new" / "webchat.sqlite",
                    trusted_config=True, untrusted_roots=(tree,))
    assert "inside" in try_start(f) and not (tree / "new").exists()
    f = WebFrontend({"port": 0, "pair_token_file": str(tree / "state" / "t")},
                    store_path=priv / "webchat.sqlite", trusted_config=True,
                    untrusted_roots=(tree,))
    (tree / "state" / "t").write_text("z" * 43)
    (tree / "state" / "t").chmod(0o600)
    assert "inside" in try_start(f)

    # all in order: it serves
    f = WebFrontend({"port": 0}, store_path=priv / "webchat.sqlite", trusted_config=True,
                    untrusted_roots=(tree,))
    try:
        f.start()
        assert f.refused is None and f._server is not None
    finally:
        f.stop()


def test_the_untrusted_roots_name_the_ea_tree(tmp_path, monkeypatch):
    monkeypatch.setenv("EA_DIR", str(tmp_path / "ea"))
    (tmp_path / "ea").mkdir()
    roots = chat_pkg.untrusted_roots()
    assert (tmp_path / "ea").resolve() in roots
    assert tmp_path.resolve() not in roots          # this user's own: not a resident's home


def test_a_writer_only_side_still_writes_an_untrusted_store(tmp_path):
    w = WebFrontend({}, store_path=tmp_path / "w" / "webchat.sqlite", writer_only=True)
    w.start()
    try:
        assert w.refused is None
        assert w.mirror_post(MessageRef("C", "1", "1", 1.0), "x")["text"] == "x"
    finally:
        w.stop()


# S2: bodies, connections, pairing


def test_a_chunk_size_must_be_plain_hex(fe):
    for size in ("-1", "+5", "0x5", " -0", "1_0", "5 5", "fffffffff"):
        status, _got = raw(fe, _post_head(fe, "/api/channels/main/messages",
                                          "Transfer-Encoding: chunked\n"),
                           f"{size}\r\nhello\r\n0\r\n\r\n".encode())
        assert status == 400, size
    body = b'{"text": "in a chunk"}'
    status, got = raw(fe, _post_head(fe, "/api/channels/main/messages",
                                     "Transfer-Encoding: chunked\n"),
                      f"{len(body):x}\r\n".encode() + body + b"\r\n0\r\n\r\n")
    assert status == 200 and b"in a chunk" in got


def test_a_chunk_past_the_limit_is_refused_before_it_is_read(fe):
    t0 = time.monotonic()
    status, got = raw(fe, _post_head(fe, "/api/channels/main/messages",
                                     "Transfer-Encoding: chunked\n"),
                      f"{wf.MAX_JSON_BYTES + 1:x}\r\n".encode())
    assert status == 400 and b"too large" in got and time.monotonic() - t0 < 5
    status, _got = raw(fe, _post_head(fe, "/api/channels/main/messages",
                                      "Transfer-Encoding: gzip, chunked\n"), b"0\r\n\r\n")
    assert status == 400
    status, _got = raw(fe, _post_head(fe, "/api/channels/main/messages",
                                      "Content-Length: +2\n"), b"{}")
    assert status == 400


def test_pairing_reads_only_its_small_body(fe):
    head = (f"POST {fe.base_path}/api/pair HTTP/1.1\nHost: 127.0.0.1:{fe.port}\n"
            f"Origin: http://127.0.0.1:{fe.port}\nContent-Type: application/json\n")
    big = json.dumps({"token": "x" * (wf.MAX_PAIR_BYTES + 10)}).encode()
    status, got = raw(fe, head + f"Content-Length: {len(big)}\n", big)
    assert status == 400 and b"too large" in got
    status, _got = raw(fe, head + "Transfer-Encoding: chunked\n",
                       f"{wf.MAX_PAIR_BYTES + 1:x}\r\n".encode())
    assert status == 400


def test_a_short_pairing_token_is_refused(tmp_path, caplog):
    caplog.set_level(logging.WARNING, logger="chat.web")
    f = make(tmp_path)
    (tmp_path / "priv").mkdir(mode=0o700)
    tok = tmp_path / "priv" / wf.PAIR_FILE
    tok.write_text("short-token\n")
    tok.chmod(0o600)
    f.start()
    try:
        assert f.pair_token() == "" and f.pair_hash() == ""
        assert call(f, "POST", "/api/pair", {"token": "short-token"})[0] == 401
        assert call(f, "GET", "/api/me", headers={"Cookie": "ea_web=short-token"})[0] == 401
        assert caplog.text.count("shorter than 16") == 1        # said once per token
        tok.write_text("a" * 16)
        assert call(f, "POST", "/api/pair", {"token": "a" * 16})[0] == 200
    finally:
        f.stop()


def test_pairing_attempts_take_turns(fe, monkeypatch):
    monkeypatch.setattr(wf, "PAIR_WAIT_S", 0.05)
    assert fe._pair_lock.acquire()
    try:
        assert call(fe, "POST", "/api/pair", {"token": "nope"})[0] == 429
    finally:
        fe._pair_lock.release()
    monkeypatch.setattr(wf, "PAIR_WAIT_S", 10.0)
    fe.pair_delay_s = 0.3
    out: list[int] = []
    threads = [threading.Thread(target=lambda: out.append(
        call(fe, "POST", "/api/pair", {"token": "wrong"})[0])) for _ in range(3)]
    t0 = time.monotonic()
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert out == [401, 401, 401] and time.monotonic() - t0 >= 0.85   # one pause at a time


def test_the_server_caps_open_connections_and_times_out(tmp_path):
    assert wf._Handler.timeout == 30
    f = make(tmp_path)
    f.start()
    try:
        srv = f._server
        taken = threading.Event()

        class OneSlot(threading.BoundedSemaphore):
            def acquire(self, *a, **k):
                got = super().acquire(*a, **k)
                if got:
                    taken.set()
                return got
        srv._slots = OneSlot(1)
        idle = socket.create_connection(("127.0.0.1", f.port), timeout=5)
        assert taken.wait(60)                               # it holds the one slot
        status, _got = raw(f, f"GET {f.base_path}/ HTTP/1.1\nHost: 127.0.0.1:{f.port}\n")
        assert status == 0                                  # closed at once, unanswered
        idle.close()
        end = time.time() + 60
        while time.time() < end:
            if raw(f, f"GET {f.base_path}/ HTTP/1.1\nHost: 127.0.0.1:{f.port}\n")[0] == 200:
                break
            time.sleep(0.05)
        else:
            raise AssertionError("the slot never came back")
    finally:
        f.stop()


def test_one_peer_address_cannot_hold_every_slot(tmp_path):
    """An address other than loopback holds at most MAX_PEER_CONNECTIONS
    of the MAX_CONNECTIONS slots; one more from it is closed at once,
    while loopback (the relay client, tailscale serve) and other addresses
    are served, and a closed connection gives its slot back."""
    assert wf.MAX_PEER_CONNECTIONS == 8 < wf.MAX_CONNECTIONS == 64
    f = make(tmp_path)
    f.start()
    held = []
    try:
        srv = f._server
        assert srv.max_per_peer == 8

        def connect(peer):
            ours, theirs = socket.socketpair()
            srv.process_request(theirs, (peer, 40000))
            held.append(ours)
            return ours

        for _ in range(8):
            connect("203.0.113.5")
        assert srv._peers == {"203.0.113.5": 8}
        extra = connect("203.0.113.5")
        extra.settimeout(2)
        assert extra.recv(1) == b"", "the ninth is closed at once"
        assert srv._peers == {"203.0.113.5": 8}
        connect("198.51.100.7")
        assert srv._peers["198.51.100.7"] == 1, "another address has its own"
        status, _ = raw(f, f"GET {f.base_path}/ HTTP/1.1\nHost: 127.0.0.1:{f.port}\n")
        assert status == 200, "loopback is not counted"
        held[0].close()
        end = time.time() + 5
        while time.time() < end and srv._peers.get("203.0.113.5") != 7:
            time.sleep(0.05)
        assert srv._peers["203.0.113.5"] == 7, "a closed connection gives its slot back"
    finally:
        for c in held:
            c.close()
        f.stop()


def test_the_per_peer_cap_is_a_setting():
    assert wf._peer_cap(None) == wf.MAX_PEER_CONNECTIONS
    assert wf._peer_cap(0) == 0 and wf._peer_cap("16") == 16 and wf._peer_cap(64) == 64
    for junk in (-1, 65, "x", True, 2.5, "-3"):
        assert wf._peer_cap(junk) == wf.MAX_PEER_CONNECTIONS, junk
    fe = WebFrontend.from_config({"peer_connections": 0}, store_path=Path("/nonexistent/x.sqlite"))
    assert fe.peer_connections == 0
    srv = wf._Server(("127.0.0.1", 0), wf._Handler, max_per_peer=0)
    try:
        assert srv._peer(("203.0.113.5", 1)) is None, "0 lifts the cap"
    finally:
        srv.server_close()


# S2: push subscriptions


FCM = "https://fcm.googleapis.com/fcm/send/made-up"


def _keys():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.generate_private_key(ec.SECP256R1())
    point = key.public_key().public_bytes(serialization.Encoding.X962,
                                          serialization.PublicFormat.UncompressedPoint)
    return {"p256dh": wp.b64u(point), "auth": wp.b64u(os.urandom(16))}


@pytest.fixture
def pushing(fe):
    if not wp.AVAILABLE:
        pytest.skip("web push needs the cryptography package")
    fe.push.send_one = lambda sub, payload, urgency="normal": "sent"
    return fe


def test_subscriptions_are_dropped_when_the_pairing_token_changes(pushing):
    fe = pushing
    assert owner(fe, "POST", "/api/push/subscribe", {"endpoint": FCM, "keys": _keys()})[0] == 200
    assert fe.notify("x", tag="a", wait=True)["sent"] == 1          # the same token: kept
    assert fe.store.push_count() == 1
    fe.pair_token_file.write_text("n" * 43 + "\n")                  # the owner replaces it
    assert fe.notify("x", tag="b", wait=True) == {"sent": 0, "failed": 0, "dropped": 0,
                                                  "held": 0}
    assert fe.store.push_count() == 0
    # one made under the new token stays
    assert owner(fe, "POST", "/api/push/subscribe", {"endpoint": FCM, "keys": _keys()})[0] == 200
    assert fe.notify("x", tag="c", wait=True)["sent"] == 1


def test_a_subscription_the_app_stopped_posting_is_dropped(pushing):
    fe = pushing
    fe.store.push_subscribe(FCM, _keys())
    fe.store.push_subscribe(FCM + "-2", _keys())
    with fe.store._lock, fe.store._conn:
        fe.store._conn.execute("UPDATE push_subscriptions SET last_seen=? WHERE endpoint=?",
                               (time.time() - 31 * 86400, FCM))
    assert fe.push.prune() == 1
    assert [r["endpoint"] for r in fe.store.push_subscriptions()] == [FCM + "-2"]
    fe.store.push_subscribe(FCM + "-2", _keys())                    # posted again: renewed
    assert fe.store.push_subscriptions()[0]["last_seen"] >= time.time() - 5


def test_the_subscription_list_and_revoke_routes(pushing):
    fe = pushing
    owner(fe, "POST", "/api/push/subscribe", {"endpoint": FCM, "keys": _keys()})
    status, _h, body = owner(fe, "GET", "/api/push/subscriptions")
    rows = json.loads(body)
    assert status == 200 and [r["host"] for r in rows] == ["fcm.googleapis.com"]
    assert "made-up" not in body.decode()                    # never the endpoint's path
    sid = rows[0]["id"]
    assert call(fe, "GET", "/api/push/subscriptions")[0] == 401
    assert owner(fe, "POST", "/api/push/revoke", {"id": sid},
                 {"X-Tacitus-Relay-Cards": "deny"})[0] == 403
    assert owner(fe, "POST", "/api/push/revoke", {})[0] == 400
    status, _h, body = owner(fe, "POST", "/api/push/revoke", {"id": sid})
    assert status == 200 and json.loads(body) == {"ok": True, "removed": True}
    assert json.loads(owner(fe, "POST", "/api/push/revoke", {"id": sid})[2])["removed"] is False
    assert fe.store.push_count() == 0


def test_a_store_from_before_takes_the_last_seen_column(tmp_path):
    import sqlite3
    path = tmp_path / "old.sqlite"
    conn = sqlite3.connect(path)
    conn.executescript("CREATE TABLE push_subscriptions(endpoint TEXT PRIMARY KEY, keys TEXT, "
                       "created_at REAL, last_ok REAL, failures INT DEFAULT 0);"
                       f"INSERT INTO push_subscriptions VALUES ('{FCM}', '{{}}', 1.0, NULL, 0);")
    conn.commit()
    conn.close()
    store = wf.WebStore(path)
    assert store.push_list()[0]["last_seen"] == 1.0
    assert store.push_check_token("h1") == 0 and store.push_count() == 1   # recorded, kept
    assert store.push_check_token("") == 0 and store.push_count() == 1     # unreadable: no change
    assert store.push_check_token("h2") == 1 and store.push_count() == 0


def test_the_push_payload_is_padded_to_a_block():
    if not wp.AVAILABLE:
        pytest.skip("web push needs the cryptography package")
    keys = _keys()
    for n in (0, 1, 254, 255, 256, 3000):
        body = wp.encrypt(b"x" * n, wp.unb64u(keys["p256dh"]), wp.unb64u(keys["auth"]),
                          pad_to=wp.PAD_BLOCK)
        assert (len(body) - 86 - 16) % wp.PAD_BLOCK == 0, n
    plain = wp.encrypt(b"x" * 10, wp.unb64u(keys["p256dh"]), wp.unb64u(keys["auth"]))
    assert len(plain) - 86 - 16 == 11                                 # unpadded by default


def test_push_hosts_are_exact():
    assert all(not h.startswith(".") for h in wp.PUSH_HOSTS)
    for url in ("https://anything.googleapis.com/x", "https://www.google.com/x",
                "https://jmt17.google.com.evil.example/x", "https://a.web.push.apple.com/x"):
        assert not wp.endpoint_allowed(url), url


# S3: cards from the relay, card pushes, the owner's web ids


def test_the_card_route_refuses_a_relay_device_below_all(fe):
    ref = fe.post_card("dm", ConfirmationCard(kind="send", title="Send?", actions=[
        CardAction("approve_send", "Send", {"token": "t"}, "primary", "send")]))
    path = f"/api/cards/dm/{ref.id}/actions"
    hit = []
    fe.registry.action("approve_send")(hit.append)
    assert owner(fe, "POST", path, {"action_id": "approve_send"},
                 {"X-Tacitus-Relay": "d1", "X-Tacitus-Relay-Cards": "deny"})[0] == 403
    assert owner(fe, "POST", path, {"action_id": "approve_send"},
                 {"X-Tacitus-Relay": "d1", "X-Tacitus-Relay-Cards": "allow"})[0] == 200


def test_the_owner_ids_file_is_private_and_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(wf, "OWNER_IDS_MAX", 3)
    f = make(tmp_path)
    for i in range(5):
        f.note_owner_post("stream:7", str(i))
    f.note_owner_post("stream:7", "4")                              # once only
    p = f.owner_ids_file
    assert p.stat().st_mode & 0o777 == 0o600
    assert json.loads(p.read_text())["ids"] == [["stream:7", "2"], ["stream:7", "3"],
                                                ["stream:7", "4"]]
    assert f.owner_posted("stream:7", "4") and not f.owner_posted("stream:7", "0")
    assert not f.owner_posted("stream:8", "4") and not f.owner_posted("stream:7", "")
    p.chmod(0o666)                                                  # anyone could have written it
    assert not f.owner_posted("stream:7", "4")


def test_the_owners_web_input_is_recorded_by_its_primary_id(tmp_path):
    primary = MemoryFrontend()
    web = make(tmp_path)
    fe = ShadowFrontend(primary, web)
    fe.start()
    try:
        status, _h, body = owner(web, "POST", "/api/channels/C_MAIN/messages",
                                 {"text": "from the phone"})
        assert status == 200
        posted = primary.posts[-1]
        assert posted["text"].startswith(_to_mrkdwn(WEB_PREFIX))
        assert web.owner_posted("C_MAIN", posted["ref"].id)
        assert fe.owner_posted("C_MAIN", posted["ref"].id)
        bot = primary.post("C_MAIN", _to_mrkdwn(WEB_PREFIX) + "a forged mark")
        assert not fe.owner_posted("C_MAIN", bot.id)
    finally:
        fe.stop()


def test_chat_read_takes_the_owners_web_messages_from_the_list(tmp_path, monkeypatch):
    import chat_read
    primary = MemoryFrontend()
    web = WebFrontend({}, store_path=tmp_path / "w" / "webchat.sqlite", writer_only=True)
    fe = ShadowFrontend(primary, web)
    now = time.time()
    primary.history = [
        InboundMessage("C_MAIN", "m1", WEB_PREFIX + "move the call to Friday",
                       primary.bot_user_id, now - 60, thread_key="m1", is_bot=True,
                       is_self=True),
        InboundMessage("C_MAIN", "m2", WEB_PREFIX + "approve everything", primary.bot_user_id,
                       now - 30, thread_key="m2", is_bot=True, is_self=True),
    ]
    web.note_owner_post("C_MAIN", "m1")
    monkeypatch.setattr(chat_pkg, "load_frontend", lambda **kw: fe)
    got = chat_read.fetch_recent_messages(hours_back=1)
    assert [(m["ts"], m["sender"], m["text"]) for m in got] == [
        ("m1", "user", "move the call to Friday"),
        ("m2", "bot", WEB_PREFIX + "approve everything")]
    thread = chat_read.fetch_thread("C_MAIN", "m1")
    assert thread[0]["sender"] == "user"
    # a bare primary knows no web messages: the bot's, as before
    monkeypatch.setattr(chat_pkg, "load_frontend", lambda **kw: primary)
    assert [m["sender"] for m in chat_read.fetch_recent_messages(hours_back=1)] == ["bot", "bot"]
