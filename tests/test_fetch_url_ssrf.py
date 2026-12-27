#!/usr/bin/env python3
"""Tests for fetch_url.py's address policy.

fetch_url is the EA's only outbound-network primitive and it is handed
URLs that arrived in untrusted email, so these tests pin the guard:
scheme, private/loopback/link-local/metadata addresses on both IP
families, redirect hops, DNS pinning, and the audit log.

No test contacts a real internal service. The redirect cases use a
local http.server test double whose loopback address is whitelisted for
that one test only; the address it redirects to is classified for real.

Usage:
    python3 tests/test_fetch_url_ssrf.py
"""

import contextlib
import json
import os
import socket
import sys
import tempfile
import threading
import traceback
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path

# EA_DIR must be a throwaway BEFORE the import: fetch_url resolves its
# log path at import time, and no test may write production state.
_TMP_EA = tempfile.mkdtemp(prefix="ea-test-fetchurl-")
os.environ["EA_DIR"] = _TMP_EA

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "preprocessor"))

import requests  # noqa: E402
import fetch_url as fu  # noqa: E402
from local_http import LocalHTTPServer  # noqa: E402


def _blocked(url):
    """The BlockedURL message for `url`, or None when it passes."""
    try:
        fu.validate_url(url)
        return None
    except fu.BlockedURL as e:
        return str(e)


def _fake_dns(mapping):
    """Patch socket.getaddrinfo with a fixed host -> [ip] table."""
    real = socket.getaddrinfo

    def fake(host, port, family=0, type=0, proto=0, flags=0):
        if host in mapping:
            out = []
            for ip in mapping[host]:
                if ":" in ip:
                    out.append((socket.AF_INET6, socket.SOCK_STREAM,
                                socket.IPPROTO_TCP, "", (ip, port, 0, 0)))
                else:
                    out.append((socket.AF_INET, socket.SOCK_STREAM,
                                socket.IPPROTO_TCP, "", (ip, port)))
            return out
        raise socket.gaierror(-2, "Name or service not known")

    socket.getaddrinfo = fake
    return real


class _Double(BaseHTTPRequestHandler):
    """Stands in for an internal HTTP service. Records every hit."""

    hits = []
    redirect_to = ""

    def do_GET(self):  # noqa: N802
        type(self).hits.append(self.path)
        if self.path.startswith("/redir"):
            self.send_response(302)
            self.send_header("Location", type(self).redirect_to)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = b"SECRET internal page"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class _Server:
    def __enter__(self):
        _Double.hits = []
        self.srv = LocalHTTPServer(("127.0.0.1", 0), _Double)
        self.port = self.srv.server_address[1]
        self.t = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.t.start()
        return self

    def __exit__(self, *a):
        self.srv.shutdown()
        self.srv.server_close()


def _allow_loopback():
    """Treat 127.0.0.1 as public for one test, so a real redirect walk can
    be exercised end to end. Everything else is classified for real."""
    real = fu._classify_address

    def patched(ip):
        return None if str(ip) == "127.0.0.1" else real(ip)

    fu._classify_address = patched
    return real


# ── Scheme ──────────────────────────────────────────────────────────────

def test_only_http_schemes(d):
    for url in ("file:///etc/passwd", "ftp://example.com/x",
                "javascript:alert(1)", "gopher://example.com/",
                "data:text/html,<b>hi", "example.com/no-scheme"):
        msg = _blocked(url)
        assert msg and "not allowed" in msg, f"{url!r} was not blocked: {msg}"
    assert _blocked("http:///nohost") is not None


# ── Literal addresses ───────────────────────────────────────────────────

def test_private_ipv4_literals_blocked(d):
    cases = {
        "http://127.0.0.1:8377/": "loopback",
        "http://127.1/": "loopback",
        "http://10.0.0.5/x": "private",
        "http://192.168.1.1/": "private",
        "http://172.16.4.4/": "private",
        "http://169.254.169.254/latest/meta-data/": "cloud metadata",
        "http://100.101.102.103:8377/": "non-routable",   # tailnet CGNAT
        "http://0.0.0.0/": "wildcard",
        "http://[::ffff:10.0.0.1]/": "private",
        "http://evil.example@127.0.0.1/": "user info",
    }
    for url, want in cases.items():
        msg = _blocked(url)
        assert msg, f"{url!r} was NOT blocked"
        assert want in msg, f"{url!r}: {msg!r} lacks {want!r}"


def test_ipv6_literals_blocked(d):
    cases = {
        "http://[::1]/": "loopback",
        "http://[::1]:8377/x": "loopback",
        "http://[fe80::1]/": "link-local",
        "http://[fc00::1]/": "private",
        "http://[::]/": "wildcard",
        "http://[::ffff:127.0.0.1]/": "loopback",        # IPv4-mapped
        "http://[2002:7f00:1::1]/": "loopback",          # 6to4-wrapped
    }
    for url, want in cases.items():
        msg = _blocked(url)
        assert msg, f"{url!r} was NOT blocked"
        assert want in msg, f"{url!r}: {msg!r} lacks {want!r}"


def test_public_literal_allowed(d):
    info = fu.validate_url("https://93.184.216.34/page")
    assert info["ips"] == ["93.184.216.34"]
    assert info["port"] == 443
    assert fu.validate_url("http://[2606:4700::1111]/")["ips"] == \
        ["2606:4700::1111"]


# ── Resolved names ──────────────────────────────────────────────────────

def test_hostname_resolving_private_blocked(d):
    real = _fake_dns({"internal.example": ["10.1.2.3"],
                      "metadata.example": ["169.254.169.254"],
                      "mixed.example": ["93.184.216.34", "127.0.0.1"],
                      "good.example": ["93.184.216.34"]})
    try:
        assert "10.1.2.3" in _blocked("http://internal.example/admin")
        assert "cloud metadata" in _blocked("https://metadata.example/")
        # One bad answer among good ones still blocks: a rotating record
        # must not get through on luck of the draw.
        assert "127.0.0.1" in _blocked("http://mixed.example/")
        assert _blocked("https://good.example/page") is None
        # DNS failure is an error, not a policy block
        try:
            fu.validate_url("https://nx.example/")
            raise AssertionError("expected ConnectionError")
        except requests.ConnectionError as e:
            assert "DNS resolution failed" in str(e)
    finally:
        socket.getaddrinfo = real


def test_pinned_dns_scopes_and_restores(d):
    real = socket.getaddrinfo
    info = {"host": "pinned.example",
            "addrinfo": [(socket.AF_INET, socket.SOCK_STREAM,
                          socket.IPPROTO_TCP, "", ("93.184.216.34", 443))]}
    with fu.pinned_dns(info["host"], info["addrinfo"]):
        got = socket.getaddrinfo("pinned.example", 443)
        assert got[0][4][0] == "93.184.216.34"
        assert socket.getaddrinfo is not real
    assert socket.getaddrinfo is real, "getaddrinfo not restored"
    # restored even when the body raises
    try:
        with fu.pinned_dns("x", []):
            raise ValueError("boom")
    except ValueError:
        pass
    assert socket.getaddrinfo is real


def test_each_thread_keeps_its_own_pin(d):
    """Two threads whose pins overlap, with the first one ending first."""
    real = socket.getaddrinfo
    entry = {n: [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (f"93.184.216.{n}", 443))]
             for n in (1, 2)}
    first_in, second_in, first_out, wrong = (threading.Event() for _ in range(4))

    def check(n):
        if socket.getaddrinfo(f"h{n}.example", 443) != entry[n]:
            wrong.set()
        try:
            socket.getaddrinfo(f"h{3 - n}.example", 443)
            wrong.set()
        except socket.gaierror:
            pass

    def first():
        with fu.pinned_dns("h1.example", entry[1]):
            first_in.set()
            second_in.wait(5)
            check(1)
        first_out.set()

    def second():
        first_in.wait(5)
        with fu.pinned_dns("h2.example", entry[2]):
            second_in.set()
            first_out.wait(5)
            check(2)
    threads = [threading.Thread(target=f) for f in (first, second)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    try:
        assert first_out.is_set() and not wrong.is_set()
        assert socket.getaddrinfo is real, "getaddrinfo not restored"
    finally:
        socket.getaddrinfo = real


# ── Redirects ───────────────────────────────────────────────────────────

def test_redirect_to_private_blocked(d):
    """Real socket, real redirect walk: hop 1 is the local double, hop 2
    points at the cloud metadata address and must never be contacted."""
    fu.LOG_PATH = d / "logs" / "fetch-url.log"
    with _Server() as s:
        _Double.redirect_to = "http://169.254.169.254/latest/meta-data/"
        real = _allow_loopback()
        try:
            try:
                fu.fetch_with_requests(f"http://127.0.0.1:{s.port}/redir")
                raise AssertionError("redirect to metadata was followed")
            except fu.BlockedURL as e:
                assert "cloud metadata" in str(e), str(e)
        finally:
            fu._classify_address = real
        assert _Double.hits == ["/redir"], _Double.hits
    log = [json.loads(x) for x in
           fu.LOG_PATH.read_text().splitlines() if x.strip()]
    assert any(r["event"] == "fetch" and r["status"] == 302 for r in log)


def test_internal_service_never_contacted(d):
    """A live loopback service (the shape of ollama:11434 or the board on
    :8377) is refused before a socket opens: it records zero hits."""
    fu.LOG_PATH = d / "logs" / "fetch-url.log"
    with _Server() as s:
        out = fu.run(f"http://127.0.0.1:{s.port}/", 4000, False)
        assert out["error"].startswith("Blocked: "), out["error"]
        assert "loopback" in out["error"]
        assert out["content"] is None
        assert _Double.hits == [], \
            f"internal service was contacted: {_Double.hits}"


def test_redirect_limit(d):
    """A public->public redirect loop stops at MAX_REDIRECTS."""
    real_dns = _fake_dns({"loop.example": ["93.184.216.34"]})
    calls = []

    class FakeResp:
        status_code = 302
        headers = {"Location": "http://loop.example/next"}

        def close(self):
            pass

    real_get = fu.requests.Session.get
    fu.requests.Session.get = lambda _web, url, **kw: (calls.append(url), FakeResp())[1]
    try:
        try:
            fu.fetch_with_requests("http://loop.example/start")
            raise AssertionError("expected a redirect-limit block")
        except fu.BlockedURL as e:
            assert "redirects" in str(e), str(e)
        assert len(calls) == fu.MAX_REDIRECTS + 1, len(calls)
    finally:
        fu.requests.Session.get = real_get
        socket.getaddrinfo = real_dns


# ── Playwright path ─────────────────────────────────────────────────────

class _Site:
    """A web site for the browser tests, on one loopback address. `pages`
    maps a path to (status, headers, body), or to a function that writes the
    answer to the handler; `hits` lists what was asked."""

    def __init__(self, address="127.0.0.1"):
        self.pages, self.hits = {}, []
        site = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                sent = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                site.hits.append((self.command, self.path, self.headers.get("Host"),
                                  self.headers.get("Cookie") or "", sent))
                answer = site.pages.get(self.path, (404, {}, "none"))
                if callable(answer):
                    with contextlib.suppress(OSError):    # the reader has left
                        answer(self)
                    return
                status, headers, body = answer
                self.send_response(status)
                for k, v in {"Content-Type": "text/html; charset=utf-8", **headers}.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body.encode())))
                self.end_headers()
                self.wfile.write(body.encode())
            do_POST = do_GET  # noqa: N815

            def log_message(self, *a):
                pass
        self.srv = LocalHTTPServer((address, 0), Handler)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def paths(self):
        return [h[1] for h in self.hits]

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


@contextlib.contextmanager
def _browser_world(d, names=("site.example", "other.example")):
    """Real Chromium and real sockets, no network: `names` resolve to a site
    on 127.0.0.1, which counts as public here, and a second site stands on
    127.0.0.2, an address the policy refuses."""
    import pytest
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as p:
        if not Path(p.chromium.executable_path).exists():
            pytest.skip("Chromium is not installed")
    try:
        inside = _Site("127.0.0.2")
    except OSError:
        pytest.skip("this machine has one loopback address")
    site = _Site()
    fu.LOG_PATH = d / "logs" / "fetch-url.log"
    real_dns = _fake_dns({**{n: ["127.0.0.1"] for n in names}, "inside.example": ["127.0.0.2"]})
    real_policy = _allow_loopback()
    try:
        yield site, inside
    finally:
        fu._classify_address = real_policy
        socket.getaddrinfo = real_dns
        site.close()
        inside.close()


def _page(body):
    return 200, {}, f"<!doctype html><html><body>{body}</body></html>"


def _to(location, status=302, **headers):
    return status, {"Location": location, **headers}, ""


def test_the_browser_path_follows_an_ordinary_redirect(d):
    with _browser_world(d) as (site, _):
        base, other = (f"http://{n}:{site.port}" for n in ("site.example", "other.example"))
        site.pages = {
            "/start": _to("/hop"), "/hop": _to(f"{other}/page", 301),
            "/page": _page("<p>words</p><script src='/js'></script><script src='/moved'></script><img src='/pic'>"),
            "/js": (200, {"Content-Type": "text/javascript"}, "document.body.append(' one ' + location.host)"),
            "/moved": _to("/js2"),
            "/js2": (200, {"Content-Type": "text/javascript"}, "document.body.append(' two')")}
        html = fu.fetch_with_playwright(f"{base}/start")
        assert "words" in html and f"one other.example:{site.port}" in html and "two" in html
        assert "/pic" not in site.paths(), "a text read loads no image"
        rows = [json.loads(x) for x in fu.LOG_PATH.read_text().splitlines()]
        assert [r["host"] for r in rows if r.get("host")] == ["site.example", "site.example", "other.example"]
        assert len([r for r in rows if r["event"] == "fetch"]) == len(site.hits)


def test_the_browser_path_refuses_a_redirect_to_an_internal_address(d):
    with _browser_world(d) as (site, inside):
        inside.pages = {"/x": _page("SECRET")}
        for target in (f"http://127.0.0.2:{inside.port}/x", f"http://inside.example:{inside.port}/x",
                       "http://10.0.0.5/x", "http://100.101.102.103/x", "file:///etc/passwd"):
            site.pages = {"/start": _to(target)}
            out = fu.run(f"http://site.example:{site.port}/start", 4000, True)
            assert (out["error"] or "").startswith("Blocked: "), (target, out)
            assert out["content"] is None
        assert inside.hits == []


def test_the_browser_path_refuses_internal_addresses_from_inside_a_page(d):
    """A page part, a redirected page part, a frame, a script's own request
    and a script's page change: none reaches an internal address."""
    with _browser_world(d) as (site, inside):
        bad = f"http://127.0.0.2:{inside.port}"
        inside.pages = {f"/{n}": _page("SECRET") for n in "abcdef"}
        site.pages = {
            "/start": _page(f"<p>words</p><script src='{bad}/a'></script><script src='/part'></script>"
                            f"<iframe src='{bad}/c'></iframe><iframe src='/frame'></iframe>"
                            f"<script>fetch('{bad}/e',{{mode:'no-cors'}}).catch(() => 0);"
                            f"new WebSocket('ws://127.0.0.2:{inside.port}/f')</script>"),
            "/part": _to(f"{bad}/b"), "/frame": _to(f"{bad}/d"),
            "/leave": _page(f"<script>location.href='{bad}/a'</script>")}
        html = fu.fetch_with_playwright(f"http://site.example:{site.port}/start")
        assert "words" in html and "SECRET" not in html
        assert {"/start", "/part", "/frame"} <= set(site.paths())
        out = fu.run(f"http://site.example:{site.port}/leave", 4000, True)
        assert out["content"] is None and "loopback" in out["error"], out
        assert inside.hits == []
        rows = [json.loads(x) for x in fu.LOG_PATH.read_text().splitlines()]
        assert sum(r["event"] == "blocked" for r in rows) >= 5


def test_the_browser_path_makes_no_request_for_a_name_that_does_not_resolve(d):
    with _browser_world(d) as (site, _):
        site.pages = {"/start": _page("<p>words</p><script src='http://gone.example/x.js'></script>")}
        assert "words" in fu.fetch_with_playwright(f"http://site.example:{site.port}/start")
        rows = [json.loads(x) for x in fu.LOG_PATH.read_text().splitlines()]
        assert [r["url"] for r in rows if r["event"] == "error"] == ["http://gone.example/x.js"]
        out = fu.run("http://gone.example/", 4000, True)
        assert "DNS resolution failed" in out["error"], out


def test_the_browser_path_ends_a_page_that_redirects_without_end(d):
    with _browser_world(d) as (site, _):
        site.pages = {"/a": _to("/b"), "/b": _to("/a")}
        out = fu.run(f"http://site.example:{site.port}/a", 4000, True)
        assert "TOO_MANY_REDIRECTS" in out["error"], out
        assert 5 < len(site.hits) <= 21


SHOWN = ("<p id=p></p><script>document.body.append(' at=' + location.pathname + location.hash"
         " + ' cookie=' + document.cookie + '.')</script>")


def test_the_browser_path_keeps_the_part_after_the_hash(d):
    """The opened link's own when the redirect names none, else the
    redirect's; and a redirect to the same address opens it again."""
    with _browser_world(d) as (site, _):
        base = f"http://site.example:{site.port}"
        site.pages = {"/a": _to("/p"), "/b": _to("/p#two"), "/p": _page(SHOWN)}
        assert "at=/p#one cookie=." in fu.fetch_with_playwright(f"{base}/a#one")
        assert "at=/p#two cookie=." in fu.fetch_with_playwright(f"{base}/b#one")
        for target, opened, shown in (("/c", "/c#one", "/c#one"), ("/c#two", "/c", "/c#two")):
            site.hits.clear()

            class Bounce(dict):
                def get(self, path, default=None):
                    seen = site.hits[-1][3]
                    return _page(SHOWN) if seen else _to(target, **{"Set-Cookie": "s=1; Path=/"})
            site.pages = Bounce()
            assert f"at={shown} cookie=s=1." in fu.fetch_with_playwright(base + opened)
            assert site.paths() == ["/c", "/c"]


def test_the_browser_path_reads_a_redirected_part_at_its_final_address(d):
    """What a module or a style sheet names by a relative address is
    relative to where the redirect ended. A sandboxed frame's redirect is
    followed too."""
    js, css = {"Content-Type": "text/javascript"}, {"Content-Type": "text/css"}
    with _browser_world(d) as (site, _):
        site.pages = {
            "/start": _page("<p>words</p><link rel=stylesheet href=/s><iframe sandbox src=/f></iframe>"
                            "<script type=module src=/m></script>"),
            "/m": _to("/lib/v1/m.js"), "/lib/v1/m.js": (200, js, "import './n.js'"),
            "/lib/v1/n.js": (200, js, "document.body.append(' module')"),
            "/s": _to("/look/s.css"), "/look/s.css": (200, css, "@import 'n.css';"), "/look/n.css": (200, css, ""),
            "/f": _to("/g"), "/g": _page("inside")}
        assert "module" in fu.fetch_with_playwright(f"http://site.example:{site.port}/start")
        assert {"/lib/v1/n.js", "/look/n.css", "/g"} <= set(site.paths())


def test_the_browser_keeps_its_own_rules_between_sites(d):
    """A page's script reads what another site lets it read, asked for
    directly or through a redirect."""
    with _browser_world(d) as (site, _):
        base, other = (f"http://{n}:{site.port}" for n in ("site.example", "other.example"))
        open_to_all = {"Access-Control-Allow-Origin": "*"}
        ask = "".join(f"fetch('{url}').then(r => r.text()).catch(() => 'none')"
                      f".then(t => document.body.append(' {n}=' + t + '.'));"
                      for n, url in enumerate(("/own", f"{other}/closed", "/to-closed", f"{other}/open", "/to-open")))
        site.pages = {
            "/start": _page(f"<p>words</p><script>{ask}</script>"),
            "/own": (200, {}, "text"), "/closed": (200, {}, "text"), "/open": (200, open_to_all, "text"),
            "/to-closed": _to(f"{other}/closed"), "/to-open": _to(f"{other}/open")}
        html = fu.fetch_with_playwright(f"{base}/start").split("</script>")[-1]
        got = [html.split(f" {n}=")[1].split(".")[0] for n in range(5)]
        assert got == ["text", "none", "none", "text", "text"]


def test_a_redirect_address_outside_utf8_is_followed(d):
    with _browser_world(d) as (site, _):
        site.pages = {"/start": _to("/caf\u00e9"), "/caf%E9": _page("<p>words</p>")}
        url = f"http://site.example:{site.port}/start"
        assert "words" in fu.fetch_with_playwright(url)
        assert "words" in fu.fetch_with_requests(url).text
        assert site.paths() == ["/start", "/caf%E9"] * 2


def test_a_form_s_files_reach_the_site_whole(d):
    data = bytes(range(256)) * 1000
    with _browser_world(d) as (site, _):
        site.pages = {"/start": _page("<form method=post action=/post enctype=multipart/form-data>"
                                      "<input name=a value=1><input type=file name=f></form>"),
                      "/post": _page("<p>sent</p>")}
        with fu.brokered_browser(fu.browser_broker("test", lambda *a: None), 60) as context:
            page = context.new_page()
            fu.open_url(page, f"http://site.example:{site.port}/start", 20000)
            page.set_input_files("input[type=file]", [{"name": "a.bin", "mimeType": "application/x", "buffer": data}])
            page.evaluate("document.forms[0].submit()")
            page.get_by_text("sent").wait_for(timeout=20000)
        sent = [h[4] for h in site.hits if h[0] == "POST"]
        assert len(sent) == 1 and data in sent[0]


def test_a_cookie_stays_with_the_site_that_set_it(d):
    with _browser_world(d) as (site, _):
        base, other = (f"http://{n}:{site.port}" for n in ("site.example", "other.example"))
        site.pages = {
            "/login": _to("/in", **{"Set-Cookie": "s=1; Path=/"}),
            "/in": _page("<p>words</p><script src='/part'></script>"),
            "/part": _to(f"{other}/js"),
            "/js": (200, {"Content-Type": "text/javascript", "Set-Cookie": "o=2; Path=/"}, "1")}
        fu.fetch_with_playwright(f"{base}/login")
        cookies = {h[1]: h[3] for h in site.hits}
        assert cookies == {"/login": "", "/in": "s=1", "/part": "s=1", "/js": ""}


def test_a_form_that_a_site_redirects_is_sent_again_to_that_site_only(d):
    with _browser_world(d) as (site, _):
        form = ("<form method=post action='{}'><input name=a value=1></form>"
                "<script>document.forms[0].submit()</script>")
        site.pages = {"/start": _page(form.format("/post")), "/post": _to("/post/", 307),
                      "/post/": _page("<p>kept</p>"),
                      "/away": _page(form.format("/post2")),
                      "/post2": _to(f"http://other.example:{site.port}/post/", 307)}
        base = f"http://site.example:{site.port}"
        assert "kept" in fu.fetch_with_playwright(f"{base}/start")
        assert [h[4] for h in site.hits if h[0] == "POST"] == [b"a=1", b"a=1"]
        site.hits.clear()
        assert "another site" in fu.run(f"{base}/away", 4000, True)["error"]
        assert [h[1] for h in site.hits if h[0] == "POST"] == ["/post2"]


JS = {"Content-Type": "text/javascript"}


@contextlib.contextmanager
def _limits(**values):
    before = {name: getattr(fu, name) for name in values}
    for name, value in values.items():
        setattr(fu, name, value)
    try:
        yield
    finally:
        for name, value in before.items():
            setattr(fu, name, value)


def _drip(seconds, ctype="text/html", first=b""):
    """An answer that sends `first`, then a few bytes at a time."""
    def write(handler):
        handler.send_response(200)
        handler.send_header("Content-Type", ctype)
        handler.end_headers()
        handler.wfile.write(first)
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            handler.wfile.write(b": still\n\n")
            time.sleep(0.1)
    return write


def test_the_parts_of_a_page_load_at_the_same_time_in_a_bounded_set(d):
    parts, running, most, lock = 60, 0, 0, threading.Lock()

    def part(n):
        def write(handler):
            nonlocal running, most
            with lock:
                running += 1
                most = max(most, running)
            time.sleep(0.2)
            with lock:
                running -= 1
            body = f"document.body.append(' part{n}.')".encode()
            handler.send_response(200)
            handler.send_header("Content-Type", "text/javascript")
            handler.send_header("Content-Length", str(len(body)))
            handler.end_headers()
            handler.wfile.write(body)
        return write
    with _browser_world(d) as (site, _), _limits(BROWSER_WORKERS=8):
        site.pages = {f"/m{n}": part(n) for n in range(parts)}
        site.pages["/start"] = _page("".join(f"<script type=module src=/m{n}></script>" for n in range(parts)))
        html = fu.fetch_with_playwright(f"http://site.example:{site.port}/start")
        assert all(f" part{n}." in html for n in range(parts))
        assert 4 <= most <= 8, most


def test_the_address_policy_and_cookies_hold_for_requests_at_the_same_time(d):
    """Each request keeps to its own checked host while others run."""
    with _browser_world(d) as (site, inside):
        hosts = [f"{n}.example:{site.port}" for n in ("site", "other")]

        def part(handler):
            time.sleep(0.05)
            body = f"document.body.append(' {handler.path[1:]}@{handler.headers['Host']}.')".encode()
            handler.send_response(200)
            handler.send_header("Content-Type", "text/javascript")
            handler.send_header("Content-Length", str(len(body)))
            handler.end_headers()
            handler.wfile.write(body)
        inner = f"http://inside.example:{inside.port}"
        tags = ""
        for n in range(20):
            site.pages[f"/p{n}"] = part
            site.pages[f"/to{n}"] = _to(f"{inner}/redirected{n}")
            tags += (f"<script src=http://{hosts[n % 2]}/p{n}></script>"
                     f"<script src={inner}/direct{n}></script><script src=/to{n}></script>")
        site.pages["/start"] = 200, {"Set-Cookie": "s=1; Path=/"}, _page(tags)[2]
        html = fu.fetch_with_playwright(f"http://{hosts[0]}/start")
        assert all(f" p{n}@{hosts[n % 2]}." in html for n in range(20))
        assert inside.hits == []
        cookies = {h[1]: h[3] for h in site.hits}
        assert all(cookies[f"/p{n}"] == ("" if n % 2 else "s=1") for n in range(20)), cookies
        rows = [json.loads(line) for line in fu.LOG_PATH.read_text().splitlines()]
        assert len([r for r in rows if r["event"] == "blocked" and "inside.example" in r["url"]]) == 40


def test_a_page_with_a_live_connection_is_read(d):
    with _browser_world(d) as (site, _), _limits(PAGE_IDLE_MS=1500):
        site.pages = {"/start": _page("<p>words</p><script>new EventSource('/live')</script>"),
                      "/live": _drip(20, "text/event-stream")}
        start = time.monotonic()
        assert "words" in fu.fetch_with_playwright(f"http://site.example:{site.port}/start")
        assert "/live" in site.paths() and time.monotonic() - start < 12


def test_the_whole_read_of_a_page_has_one_time_limit(d):
    with _browser_world(d) as (site, _), _limits(BROWSER_READ_S=3):
        site.pages = {"/long": _drip(20, first=b"<p>words</p>"),
                      "/busy": _page("<p>words</p><script>setTimeout(() => { for (;;); }, 300)</script>")}
        for path in site.pages:
            start = time.monotonic()
            out = fu.run(f"http://site.example:{site.port}{path}", 4000, True)
            assert "not read within 3 seconds" in out["error"], (path, out)
            assert time.monotonic() - start < 12, path


def test_the_parts_of_a_page_share_one_size_limit(d):
    with _browser_world(d) as (site, _), _limits(MAX_BROWSER_BYTES=300_000):
        site.pages = {f"/s{n}": (200, JS, f"document.body.append(' part{n}.')//" + "x" * 50_000) for n in range(12)}
        site.pages["/start"] = _page("<p>words</p>" + "".join(f"<script src=/s{n}></script>" for n in range(12)))
        html = fu.fetch_with_playwright(f"http://site.example:{site.port}/start")
        assert "words" in html and 1 <= sum(f" part{n}." in html for n in range(12)) <= 5
        rows = [json.loads(line) for line in fu.LOG_PATH.read_text().splitlines()]
        assert any("parts exceed" in r.get("reason", "") for r in rows)


def test_the_browser_path_sends_an_address_as_it_is_written(d):
    asked = ["/p?q=50%off&n=a%20b", "/p%2Fq?x=%7e|y&u=http://a.example/%3F", "/p?"]
    with _browser_world(d) as (site, _):
        base = f"http://site.example:{site.port}"
        for path in asked:
            site.hits.clear()
            site.pages = {"/start": _to(path), path: _page("<p>words</p>")}
            assert "words" in fu.fetch_with_playwright(base + path)
            assert "words" in fu.fetch_with_playwright(f"{base}/start")
            assert site.paths() == [path, "/start", path]


# ── The host that is checked is the host that is contacted ─────────────

INTERNAL = ("127.0.0.1", "10.0.0.5", "100.101.102.103", "169.254.169.254", "[::1]")


def _unclear_urls(address, port):
    """URLs whose host part is not one plain host."""
    at = f"{address}:{port}"
    return (f"http://{at}\\@public.example/x", f"http://public.example\\@{at}/x",
            f"http://public.example@{at}/x", f"http://a:b@{at}/x", f"http://:@{at}/x",
            f"http://{at}\\.public.example/x", f"http:\\\\{at}/x", f"http:/\\{at}/x",
            f"http://{at} public.example/x", f"http://public.example\t@{at}/x",
            f"http://public.example%2f@{at}/x", f"http://public.example:80:{port}/x",
            f"http://public.example\r\n.{at}/x", f"ht\ntp://{at}/x", f"http://{at}%00.public.example/x")


def test_an_unclear_host_is_refused_with_no_request(d):
    fu.LOG_PATH = d / "logs" / "fetch-url.log"
    asked = []
    real_dns, real_get = _fake_dns({"public.example": ["93.184.216.34"]}), fu.requests.Session.get
    fu.requests.Session.get = lambda _web, url, **kw: asked.append(url)
    try:
        for address in INTERNAL:
            for url in _unclear_urls(address, 8377):
                assert _blocked(url), f"{url!r} was not refused"
                for js in (False, True):
                    out = fu.run(url, 4000, js)
                    assert out["error"].startswith("Blocked: ") and out["content"] is None, out
        assert asked == []
    finally:
        fu.requests.Session.get, socket.getaddrinfo = real_get, real_dns


def test_an_unclear_redirect_target_is_never_contacted(d):
    fu.LOG_PATH = d / "logs" / "fetch-url.log"
    real_dns, real_get = _fake_dns({"public.example": ["93.184.216.34"]}), fu.requests.Session.get
    asked = []

    class Hop:
        status_code = 302

        def __init__(self, to):
            self.headers = {"Location": to}

        def close(self):
            pass
    try:
        for address in INTERNAL:
            for target in _unclear_urls(address, 8377):
                asked.clear()
                fu.requests.Session.get = lambda _web, url, **kw: (asked.append(url), Hop(target))[1]
                try:
                    fu.fetch_with_requests("https://public.example/start")
                    raise AssertionError(f"{target!r} was followed")
                except (fu.BlockedURL, requests.ConnectionError):
                    pass
                hosts = {fu.urlsplit(u).netloc for u in asked}
                assert hosts <= {"public.example"}, (target, asked)
    finally:
        fu.requests.Session.get, socket.getaddrinfo = real_get, real_dns


def test_every_accepted_url_names_one_host_to_every_client(d):
    """What validate_url hands back is read as the checked host by the
    standard library, by urllib3 and by requests' own preparation."""
    from urllib3.util import parse_url
    real = _fake_dns({n: ["93.184.216.34"] for n in (
        "site.example", "xn--bcher-kva.example", "a.b.example", "under_score.example", "dot.example.")})
    try:
        for url in ("https://site.example/a b?x=1", "HTTPS://Site.Example:443/a\\b?c\\d#e", "https://site.example?q=@x",
                    "https://site.example#@x", "https://b\u00fccher.example/\u00fc", "https://a\u3002b.example/",
                    "http://under_score.example/@name/post", "http://dot.example./x", "  https://site.example/x \n",
                    "https://site.example:/x", "https://[2606:4700::1111]:8443/x", "https://93.184.216.34"):
            info = fu.validate_url(url)
            sent = requests.Request("GET", info["url"]).prepare().url
            read = {fu.urlsplit(info["url"]).hostname, fu.urlsplit(sent).hostname,
                    parse_url(info["url"]).host.strip("[]"), parse_url(sent).host.strip("[]")}
            assert read == {info["host"]}, (url, read)
            assert parse_url(sent).port in (None, info["port"])
    finally:
        socket.getaddrinfo = real


def test_an_international_name_is_checked_and_pinned_under_the_name_it_is_asked_by(d):
    fu.LOG_PATH = d / "logs" / "fetch-url.log"
    with _Server() as s:
        real_dns, real_policy = _fake_dns({"xn--bcher-kva.example": ["127.0.0.1"]}), _allow_loopback()
        try:
            resp = fu.fetch_with_requests(f"http://b\u00fccher.example:{s.port}/page")
            assert resp.status_code == 200 and _Double.hits == ["/page"]
        finally:
            fu._classify_address, socket.getaddrinfo = real_policy, real_dns
    row = json.loads(fu.LOG_PATH.read_text().splitlines()[-1])
    assert row["host"] == "xn--bcher-kva.example" and row["host"] in row["url"]
    assert _blocked("http://\uff11\uff12\uff17.0.0.1/") and _blocked("http://stra\u00dfe.example/")


def test_no_other_name_resolves_while_a_host_is_pinned(d):
    real = _fake_dns({"other.example": ["93.184.216.35"]})
    pin = [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", 443))]
    got = []
    try:
        with fu.pinned_dns("pinned.example", pin):
            try:
                socket.getaddrinfo("other.example", 443)
                raise AssertionError("another name resolved")
            except socket.gaierror:
                pass
            t = threading.Thread(target=lambda: got.append(socket.getaddrinfo("other.example", 443)))
            t.start()
            t.join()
        assert got[0][0][4][0] == "93.184.216.35", "another thread's lookup is its own"
    finally:
        socket.getaddrinfo = real


def test_a_redirect_with_plain_utf8_in_its_path_keeps_its_letters(d):
    header = "/caf\u00e9".encode().decode("latin-1")
    assert fu.next_hop("https://site.example/a", header) == "https://site.example/caf\u00e9"
    assert fu.next_hop("https://site.example/a/b", "../c?d=1") == "https://site.example/c?d=1"


# ── run(): contract, errors, logging ────────────────────────────────────

def test_run_blocks_and_logs(d):
    fu.LOG_PATH = d / "logs" / "fetch-url.log"
    out = fu.run("http://169.254.169.254/latest/meta-data/", 4000, False)
    assert out["error"] == ("Blocked: 169.254.169.254 is a "
                            "cloud metadata service"), out["error"]
    assert out["content"] is None
    # CLI JSON contract unchanged
    for key in ("url", "title", "meta_description", "content",
                "content_length", "truncated", "links", "method", "error"):
        assert key in out, key
    rows = [json.loads(x) for x in
            fu.LOG_PATH.read_text().splitlines() if x.strip()]
    assert rows and rows[-1]["event"] == "blocked"
    assert rows[-1]["url"] == "http://169.254.169.254/latest/meta-data/"
    assert "cloud metadata" in rows[-1]["reason"]


def test_run_public_fetch_mocked(d):
    """Happy path stays intact: no live network, but the whole run()
    path executes and logs URL + resolved IP + outcome."""
    fu.LOG_PATH = d / "logs" / "fetch-url.log"
    real_dns = _fake_dns({"prog.example": ["93.184.216.34"]})
    html = ("<html><head><title>Program</title>"
            "<meta name='description' content='A program'></head>"
            "<body><main><p>" + ("Eligibility details. " * 40) +
            "</p><a href='/apply'>Apply now</a></main></body></html>")

    class FakeResp:
        status_code = 200
        headers = {"content-type": "text/html"}
        text = html

        def iter_content(self, chunk_size=0):
            yield html.encode()

        def raise_for_status(self):
            pass

        def close(self):
            pass

    real_get = fu.requests.Session.get
    seen = {}

    def fake_get(_web, url, **kw):
        seen["url"] = url
        seen["redirects"] = kw.get("allow_redirects")
        # DNS is pinned while the request runs
        seen["pinned"] = socket.getaddrinfo("prog.example", 443)[0][4][0]
        return FakeResp()

    fu.requests.Session.get = fake_get
    try:
        out = fu.run("https://prog.example/programs", 4000, False)
    finally:
        fu.requests.Session.get = real_get
        socket.getaddrinfo = real_dns
    assert out["error"] is None, out["error"]
    assert out["title"] == "Program"
    assert out["meta_description"] == "A program"
    assert "Eligibility details." in out["content"]
    assert out["links"] and out["links"][0]["href"] == "/apply"
    assert out["method"] == "requests"
    assert seen["redirects"] is False, "requests must not follow redirects"
    assert seen["pinned"] == "93.184.216.34"
    rows = [json.loads(x) for x in
            fu.LOG_PATH.read_text().splitlines() if x.strip()]
    fetches = [r for r in rows if r["event"] == "fetch"]
    assert fetches and fetches[-1]["ip"] == "93.184.216.34"
    assert fetches[-1]["url"] == "https://prog.example/programs"
    assert rows[-1]["event"] == "done" and rows[-1]["outcome"] == "ok"


def test_js_path_validates_before_launching_browser(d):
    """--js must not reach Playwright (or file://) for a blocked URL."""
    fu.LOG_PATH = d / "logs" / "fetch-url.log"
    out = fu.run("file:///etc/passwd", 4000, True)
    assert out["error"].startswith("Blocked: "), out["error"]
    out = fu.run("http://[::1]/", 4000, True)
    assert "loopback" in out["error"], out["error"]


def test_log_path_is_never_production(d):
    prod = Path(os.path.expanduser("~/.ea")) / "logs" / "fetch-url.log"
    assert str(fu.LOG_PATH) != str(prod), fu.LOG_PATH
    assert "/home/ea-bot" not in str(fu.LOG_PATH)
    # the module's own default follows EA_DIR, which the harness threw away
    assert str(fu.EA_DIR) == _TMP_EA


# ── images ──────────────────────────────────────────────────────────

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'


def test_page_images_lists_the_share_image_first(d):
    html = ("<html><head><meta property='og:image' content='/share.jpg'></head><body>"
            "<img src='photos/a.jpg' alt=' The  dome '><img src='data:image/png;base64,AAAA'>"
            "<img data-src='https://cdn.example/b.webp'><img src='/share.jpg'></body></html>")
    imgs = fu.page_images(html, "https://site.example/story/")
    assert imgs == [{"src": "https://site.example/share.jpg", "alt": "share image"},
                    {"src": "https://site.example/story/photos/a.jpg", "alt": "The dome"},
                    {"src": "https://cdn.example/b.webp", "alt": ""}], imgs


def _serve_bytes(body, ctype="image/png"):
    class Resp:
        status_code = 200
        headers = {"content-type": ctype}
        _content = b""

        @property
        def content(self):   # requests builds it from _content, which the fetch sets
            return self._content

        def iter_content(self, chunk_size=0):
            for i in range(0, len(body), 65536):
                yield body[i:i + 65536]

        def raise_for_status(self):
            pass

        def close(self):
            pass
    return Resp()


def _with_image(d, body, ctype="image/png"):
    """Point the module at scratch folders and a canned response."""
    fu.LOG_PATH = d / "logs" / "fetch-url.log"
    fu.EA_DIR = d / "ea"
    fu.DECKS_ROOT = d / "presentations" / "decks"
    (fu.EA_DIR / "state").mkdir(parents=True, exist_ok=True)
    (fu.DECKS_ROOT / "talk" / "public" / "img").mkdir(parents=True, exist_ok=True)
    real_get, real_dns = fu.requests.Session.get, _fake_dns({"img.example": ["93.184.216.34"]})
    fu.requests.Session.get = lambda _web, url, **kw: _serve_bytes(body, ctype)
    return real_get, real_dns


def _restore(real_get, real_dns):
    fu.requests.Session.get = real_get
    socket.getaddrinfo = real_dns
    fu.EA_DIR = Path(_TMP_EA)


def test_save_image_writes_a_real_image_to_a_new_file(d):
    real = _with_image(d, PNG)
    umask = os.umask(0o022)      # the mode read below is the one this umask gives
    try:
        dest = fu.DECKS_ROOT / "talk" / "public" / "img" / "dome.jpg"
        out = fu.save_image("https://img.example/dome", str(dest))
        assert out["error"] is None, out
        saved = Path(out["saved"])
        assert saved.name == "dome.png", saved          # the suffix follows the bytes
        assert saved.read_bytes() == PNG and out["type"] == "png"
        assert (saved.stat().st_mode & 0o777) == 0o644
        again = fu.save_image("https://img.example/dome", str(dest))
        assert "exists" in again["error"] and saved.read_bytes() == PNG
        rows = [json.loads(x) for x in fu.LOG_PATH.read_text().splitlines() if x.strip()]
        assert any(r["event"] == "saved" and r["dest"] == str(saved) and r["sha256"] == out["sha256"]
                   and r["ip"] == "93.184.216.34" for r in rows), rows
    finally:
        os.umask(umask)
        _restore(*real)


def test_save_image_makes_the_scratch_folder_and_no_other(d):
    real = _with_image(d, PNG)
    try:
        assert not (fu.EA_DIR / "state" / "scratch").exists()
        out = fu.save_image("https://img.example/x", str(fu.EA_DIR / "state" / "scratch" / "x.png"))
        assert out["error"] is None and Path(out["saved"]).parent.name == "scratch", out
        assert (fu.EA_DIR / "state" / "scratch").is_dir()
        other = fu.save_image("https://img.example/x", str(fu.EA_DIR / "state" / "work" / "x.png"))
        assert "no such folder" in other["error"] and not (fu.EA_DIR / "state" / "work").exists()
        deeper = fu.save_image("https://img.example/x", str(fu.EA_DIR / "docs" / "scratch" / "x.png"))
        assert "no such folder" in deeper["error"] and not (fu.EA_DIR / "docs").exists()
    finally:
        _restore(*real)


def test_save_image_refuses_what_is_not_a_raster_image(d):
    for body, ctype in ((b"<html><body>photo page</body></html>", "text/html"), (SVG, "image/svg+xml")):
        real = _with_image(d, body, ctype)
        try:
            out = fu.save_image("https://img.example/x", str(fu.EA_DIR / "state" / "x.png"))
            assert "not a PNG, JPEG, GIF or WebP" in out["error"], out
            assert not list((fu.EA_DIR / "state").iterdir())
        finally:
            _restore(*real)


def test_save_image_writes_only_in_its_folders_and_under_its_cap(d):
    real = _with_image(d, PNG)
    try:
        outside = d / "elsewhere"
        outside.mkdir()
        assert "outside the folders" in fu.save_image("https://img.example/x", str(outside / "x.png"))["error"]
        escape = fu.EA_DIR / "state" / "out"
        escape.symlink_to(outside)
        assert "outside the folders" in fu.save_image("https://img.example/x", str(escape / "x.png"))["error"]
        assert "file name" in fu.save_image("https://img.example/x", str(fu.EA_DIR / "state" / ".hidden"))["error"]
        assert "file name" in fu.save_image("https://img.example/x", str(fu.EA_DIR / "state" / "a b.png"))["error"]
        link = fu.EA_DIR / "state" / "linked.png"
        link.symlink_to(outside / "target.png")
        assert "exists" in fu.save_image("https://img.example/x", str(link))["error"]
        assert not (outside / "target.png").exists() and list(outside.iterdir()) == []
        cap = fu.MAX_IMAGE_BYTES
        fu.MAX_IMAGE_BYTES = 10
        try:
            assert "over" in fu.save_image("https://img.example/x", str(fu.EA_DIR / "state" / "big.png"))["error"]
        finally:
            fu.MAX_IMAGE_BYTES = cap
    finally:
        _restore(*real)


def test_save_image_keeps_the_address_policy(d):
    fu.LOG_PATH = d / "logs" / "fetch-url.log"
    fu.EA_DIR = d / "ea"
    (fu.EA_DIR / "state").mkdir(parents=True)
    real_get = fu.requests.Session.get
    fu.requests.Session.get = lambda *a, **k: (_ for _ in ()).throw(AssertionError("contacted"))
    try:
        out = fu.save_image("http://127.0.0.1/x.png", str(fu.EA_DIR / "state" / "x.png"))
        assert out["error"].startswith("Blocked"), out
        assert not list((fu.EA_DIR / "state").iterdir())
    finally:
        fu.requests.Session.get = real_get
        fu.EA_DIR = Path(_TMP_EA)


def main():
    import pytest
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    passed = failed = skipped = 0
    for t in tests:
        with tempfile.TemporaryDirectory() as d:
            try:
                t(Path(d))
                print(f"  \u2705 {t.__name__}")
                passed += 1
            except pytest.skip.Exception as e:
                print(f"  - {t.__name__}: {e}")
                skipped += 1
            except Exception as e:
                print(f"  \u274c {t.__name__}: {e}")
                traceback.print_exc()
                failed += 1
    print(f"\n  {passed} passed, {failed} failed, {skipped} skipped")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
