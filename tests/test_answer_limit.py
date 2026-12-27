"""The time limit for a whole answer (http_answer.within), and each caller of
it. A small server on this computer answers piece by piece; every page and
address is made up."""
import contextlib
import io
import socket
import sys
import threading
import time
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "preprocessor"))

import http_answer  # noqa: E402

OK = b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n"
LONG = b"<body>" + b"<p>made up words</p>" * 40
LIMIT = 0.6                     # of a test's answer that never ends
WAIT = 5                        # the wait for one piece, which no test here meets


def _more(piece):
    while True:
        yield piece
        time.sleep(0.05)


def slow_headers():
    yield OK
    yield from _more(b"X-Made-Up: yes\r\n")


def slow_line():
    yield from _more(b"H")


def slow_body():
    yield OK + b"Content-Length: 1000000\r\n\r\n"
    yield from _more(b"x")


def slow_chunks():
    yield OK + b"Transfer-Encoding: chunked\r\n\r\n"
    yield from _more(b"1\r\nx\r\n")


def no_length():
    yield OK + b"\r\n" + LONG
    yield from _more(b"x")


def go_on():
    """Slowly: some releases of Python refuse more than 100 of these."""
    yield from _more(b"HTTP/1.1 100 Continue\r\n\r\n")


def silent():
    yield b""
    time.sleep(LIMIT + 3)


NEVER_ENDS = [slow_headers, slow_line, slow_body, slow_chunks, no_length, go_on, silent]


class Server:
    """Answers each path with the pieces its function gives, one request a
    connection. With `keeps` a connection stays open for the next one, as
    on an ordinary web server."""

    def __init__(self):
        self.keeps = False
        self.pages, self.asked, self.ended = {}, [], threading.Event()
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.base = "http://127.0.0.1:%d" % self.port
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        with contextlib.suppress(OSError):
            while True:
                conn, _ = self.sock.accept()
                threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        with conn, contextlib.suppress(OSError):
            conn.settimeout(60)
            while True:
                head = b""
                while b"\r\n\r\n" not in head:
                    got = conn.recv(65536)
                    if not got:
                        return
                    head += got
                method, path = head.decode("latin-1").split(" ")[:2]
                self.asked.append((method, path))
                for piece in self.pages[path]():
                    conn.sendall(piece)
                if not self.keeps:
                    return
        self.ended.set()


@pytest.fixture
def server(monkeypatch):
    for name in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    s = Server()
    yield s
    s.sock.close()


@contextlib.contextmanager
def in_time(most=LIMIT + 2):
    started = time.monotonic()
    yield
    assert time.monotonic() - started < most


def _no_clock_left():
    end = time.monotonic() + 5
    while any(isinstance(t, threading.Timer) for t in threading.enumerate()):
        assert time.monotonic() < end
        time.sleep(0.01)
    return True


@pytest.mark.parametrize("stream", [False, True], ids=["read at once", "read in pieces"])
@pytest.mark.parametrize("page", NEVER_ENDS)
def test_an_answer_that_does_not_end_is_a_time_out(server, page, stream):
    server.pages["/page"] = page
    with in_time(), pytest.raises(requests.exceptions.ReadTimeout, match="did not come in 0.6 seconds"):
        with http_answer.within(LIMIT) as web:
            got = web.get(server.base + "/page", timeout=WAIT, stream=stream)
            list(got.iter_content(65536))
    assert len(server.asked) == 1
    # The connection is closed, and not only left. A server that waits does not see that.
    if page is not silent:
        assert server.ended.wait(30)


def test_the_wait_for_one_piece_is_the_time_out_it_was(server):
    server.pages["/page"] = silent
    with in_time(), pytest.raises(requests.exceptions.ReadTimeout, match="read timeout"):
        with http_answer.within(20) as web:
            web.get(server.base + "/page", timeout=0.3)
    assert _no_clock_left()


def test_a_slow_answer_that_ends_in_time_is_whole(server):
    def large():
        yield OK + b"Content-Length: %d\r\n\r\n" % (40 * 100000)
        for _ in range(40):
            yield b"x" * 100000
            time.sleep(0.02)
    server.pages["/page"] = large
    with http_answer.within(20) as web:
        got = web.get(server.base + "/page", timeout=0.5)       # in all, longer than one wait
    assert got.content == b"x" * 4000000 and _no_clock_left()


def test_the_redirects_have_one_limit_together(server):
    def hop():
        time.sleep(0.25)
        yield b"HTTP/1.1 302 Found\r\nLocation: /page\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
    server.pages["/page"] = hop
    with in_time(), pytest.raises(requests.exceptions.ReadTimeout):
        with http_answer.within(LIMIT) as web:
            web.get(server.base + "/page", timeout=WAIT)
    assert 1 < len(server.asked) < 5


def test_the_limit_holds_for_tls_and_through_a_proxy(server):
    server.pages["made.example:443"] = slow_headers             # the proxy's answer to CONNECT
    server.pages["http://made.example/page"] = slow_body
    for url in ("https://made.example/", "http://made.example/page"):
        with in_time(), pytest.raises(requests.exceptions.ReadTimeout, match="did not come"):
            with http_answer.within(LIMIT) as web:
                web.get(url, timeout=WAIT, proxies={"http": server.base, "https": server.base})
    mute = socket.create_server(("127.0.0.1", 0))               # takes a TLS greeting and says nothing
    with mute, in_time(), pytest.raises(requests.exceptions.ReadTimeout, match="did not come"):
        with http_answer.within(LIMIT) as web:
            web.get("https://127.0.0.1:%d/" % mute.getsockname()[1], timeout=WAIT)


def test_the_limit_is_the_clocks_when_the_timer_runs_late(monkeypatch):
    timer = threading.Timer                                     # on a busy computer its thread can wait
    monkeypatch.setattr(http_answer.threading, "Timer", lambda seconds, stop: timer(seconds + 5, stop))
    mute = socket.create_server(("127.0.0.1", 0))
    with mute, in_time(), pytest.raises(requests.exceptions.ReadTimeout, match="did not come"):
        with http_answer.within(LIMIT) as web:
            web.get("https://127.0.0.1:%d/" % mute.getsockname()[1], timeout=WAIT)


def test_no_further_address_is_called_when_the_time_is_up(server, monkeypatch):
    called = []

    def refuses(self, address):
        called.append(address)
        time.sleep(0.3)
        raise socket.timeout("made up")
    many = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.%d" % n, 9)) for n in range(1, 40)]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_kw: many)
    monkeypatch.setattr(socket.socket, "connect", refuses)
    with in_time(), pytest.raises(requests.exceptions.ReadTimeout):
        with http_answer.within(LIMIT) as web:
            web.get("http://made.example/", timeout=WAIT)
    assert 1 < len(called) < 5


def test_a_connection_begun_late_waits_no_longer_than_the_limit(server, monkeypatch):
    waits = []

    def silent_address(self, address):
        waits.append(self.gettimeout())
        time.sleep(self.gettimeout())
        raise socket.timeout("made up")
    server.pages["/page"] = lambda: iter([OK + b"Content-Length: 0\r\n\r\n"])
    with in_time(), pytest.raises(requests.exceptions.ReadTimeout, match="did not come"):
        with http_answer.within(LIMIT) as web:
            web.get(server.base + "/page", timeout=WAIT)
            monkeypatch.setattr(socket.socket, "connect", silent_address)
            web.get(server.base + "/page", timeout=WAIT)
    assert len(waits) == 1 and 0 < waits[0] < LIMIT + 0.1


def test_a_connection_that_opens_when_the_time_is_up_is_shut(server, monkeypatch):
    server.pages["/page"] = slow_headers
    connect, opened = socket.socket.connect, []

    def late(self, address):
        connect(self, address)
        if address[1] == server.port:
            opened.append(self)
            time.sleep(LIMIT + 0.2)
    monkeypatch.setattr(socket.socket, "connect", late)
    with in_time(), pytest.raises(requests.exceptions.ReadTimeout, match="did not come"):
        with http_answer.within(LIMIT) as web:
            web.get(server.base + "/page", timeout=WAIT)
    assert len(opened) == 1 and server.asked == []


def test_a_time_out_leaves_no_handle_open(server, monkeypatch):
    server.pages["/page"] = silent
    watch, kept = http_answer._Clock.watch, []

    def kept_too(self, sock):
        watch(self, sock)
        kept.extend([*self._sockets, sock])
    monkeypatch.setattr(http_answer._Clock, "watch", kept_too)
    with pytest.raises(requests.exceptions.ReadTimeout):
        with http_answer.within(0.2) as web:
            web.get(server.base + "/page", timeout=WAIT)
    assert len(kept) == 2 and [s.fileno() for s in kept] == [-1, -1]


def test_another_error_stays_what_it_is(server):
    with pytest.raises(KeyError):
        with http_answer.within(LIMIT):
            raise KeyError("made up")
    with pytest.raises(requests.exceptions.ConnectionError):
        with http_answer.within(LIMIT) as web:
            web.get("http://127.0.0.1:1/", timeout=WAIT)
    assert _no_clock_left()


def test_no_cookie_goes_to_the_next_request(server, monkeypatch):
    server.pages["/page"] = lambda: iter([OK + b"Set-Cookie: made=up\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"])
    with http_answer.within(20) as web:
        web.get(server.base + "/page", timeout=WAIT)
        assert "Cookie" not in web.get(server.base + "/page", timeout=WAIT).request.headers


# -- the callers
@pytest.mark.parametrize("method", ["GET", "POST", "PATCH", "DELETE"])
@pytest.mark.parametrize("page", [slow_headers, slow_body, go_on])
def test_the_gate_asks_once_and_says_time_out(server, page, method):
    import graph_gate
    server.pages["/page"] = page
    with in_time(), pytest.raises(requests.exceptions.Timeout):
        graph_gate._http_send(method, server.base + "/page", json={"made": "up"}, timeout=WAIT, total=LIMIT)
    assert server.asked == [(method, "/page")]


@pytest.mark.parametrize("ask", ["GET", "POST", "chat"])
def test_a_request_with_no_gate_has_the_limit_too(server, monkeypatch, ask):
    import graph_client as gc
    monkeypatch.setattr(gc, "DIRECT_EXTRA_S", LIMIT - WAIT)
    monkeypatch.setattr(gc._gate, "on", lambda: False)
    monkeypatch.setattr(gc, "_check_endpoint", lambda url: url)
    server.pages["/"] = slow_body
    with in_time(), pytest.raises(requests.exceptions.Timeout):
        if ask == "chat":
            monkeypatch.setattr(gc, "DIRECT_EXTRA_S", LIMIT - 30)
            monkeypatch.setattr(gc, "GRAPH_URL", server.base)
            gc._chat_get(server.base + "/", "made-up", {})
        else:
            gc._http(ask, server.base + "/", timeout=WAIT)
    assert server.asked == [("GET" if ask == "chat" else ask, "/")]


@pytest.mark.parametrize("method", ["GET", "POST"])
@pytest.mark.parametrize("page", NEVER_ENDS)
def test_a_time_out_with_no_gate_has_its_plain_line(server, monkeypatch, page, method):
    """What a command says and how it ends, so that the EA runs it again."""
    import argparse

    import calendar_reads
    import graph_client as gc
    import scheduling_engine
    monkeypatch.setattr(gc, "DIRECT_EXTRA_S", LIMIT - WAIT)
    monkeypatch.setattr(gc, "GRAPH_URL", server.base)
    monkeypatch.setattr(gc._gate, "on", lambda: False)
    monkeypatch.setattr(gc, "_check_endpoint", lambda url: url)
    server.pages["/page"] = page
    said = io.StringIO()
    with in_time(), contextlib.redirect_stderr(said), pytest.raises(SystemExit) as end:
        scheduling_engine.run_verb(argparse.Namespace(
            func=lambda _args: gc._http(method, server.base + "/page", timeout=WAIT)))
    assert end.value.code == 75
    assert said.getvalue() == ("Outlook did not answer (the request timed out). "
                               "Run the same command again in a minute.\n")
    # An error keeps only its words once it goes from one program to the next.
    assert calendar_reads.reason(str(end.value.__context__)) == "service"


def test_each_owner_side_limit_ends_before_its_caller_leaves():
    import inspect

    import graph_client
    import graph_gate
    import graph_gate_client
    import graph_gate_signin
    assert 2 * graph_client.IDENTITY_TIMEOUT_S < graph_client.IDENTITY_ANSWER_S < graph_gate_signin.FINISH_DEADLINE_S
    assert "float(timeout) + 45" in inspect.getsource(graph_gate_client.request)
    assert graph_gate.WRITE_NEEDS_S < graph_gate.ANSWER_EXTRA_S < 45
    # The largest answer comes in time on a line of 6.5 million bits a second.
    assert (60 + graph_gate.ANSWER_EXTRA_S) * 6.5e6 > graph_gate.MAX_ANSWER * 8


@pytest.mark.parametrize("page", [slow_headers, slow_body, go_on])
def test_a_sign_in_has_one_limit_and_posts_once(server, monkeypatch, page):
    import graph_client
    monkeypatch.setattr(graph_client, "IDENTITY_ANSWER_S", LIMIT)
    server.pages["/page"] = page
    web = graph_client._identity_client(WAIT)
    with in_time(), pytest.raises(requests.exceptions.RequestException):
        web.post(server.base + "/page", data={"made": "up"})
    assert server.asked == [("POST", "/page")]


@pytest.mark.parametrize("status", [b"503 Service Unavailable", b"429 Too Many Requests", b"200 OK"])
def test_a_sign_in_ends_in_its_limit_whatever_the_answer(server, monkeypatch, status):
    import graph_client
    monkeypatch.setattr(graph_client, "IDENTITY_ANSWER_S", LIMIT)
    server.pages["/page"] = lambda: iter([
        b"HTTP/1.1 " + status + b"\r\nRetry-After: 4\r\nContent-Length: 4\r\nConnection: close\r\n\r\nmade"])
    with in_time():
        got = graph_client._identity_client(WAIT).get(server.base + "/page")
    assert str(got.status_code).encode() == status[:3] and server.asked == [("GET", "/page")]


def test_one_more_try_is_for_a_connection_that_fails(server, monkeypatch):
    server.pages["/page"] = lambda: iter([OK + b"Content-Length: 4\r\n\r\nmade"])
    connect, tried = socket.socket.connect, []

    def first_fails(self, address):
        if address[1] == server.port:
            tried.append(address)
            if len(tried) == 1:
                raise ConnectionRefusedError("made up")
        connect(self, address)
    monkeypatch.setattr(socket.socket, "connect", first_fails)
    with http_answer.within(20, retries=1) as web:
        assert web.post(server.base + "/page", timeout=WAIT).content == b"made"
    assert len(tried) == 2 and server.asked == [("POST", "/page")]


@pytest.fixture
def web_page(server, monkeypatch):
    """The three readers of web pages may call this server."""
    pytest.importorskip("bs4")
    import fetch_url
    import list_digest
    import outbound_log
    import remote_digests
    monkeypatch.setattr(fetch_url, "validate_url", lambda url: {
        "url": url, "host": "127.0.0.1", "ips": ["127.0.0.1"],
        "addrinfo": [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", server.port))]})
    monkeypatch.setattr(fetch_url, "_log_event", lambda *_a, **_kw: None)
    monkeypatch.setattr(outbound_log, "note", lambda *_a, **_kw: None)
    monkeypatch.setattr(fetch_url, "PAGE_TOTAL_S", LIMIT)
    monkeypatch.setattr(fetch_url.fetch_with_requests, "__defaults__",
                        fetch_url.fetch_with_requests.__defaults__[:-1] + (LIMIT,))
    monkeypatch.setattr(remote_digests, "FETCH_TOTAL_S", LIMIT)
    monkeypatch.setattr(list_digest, "REDIRECT_TOTAL_S", LIMIT)
    return server


@pytest.mark.parametrize("page", [slow_headers, no_length, go_on])
def test_a_web_page_that_does_not_end_is_a_time_out(web_page, page):
    import fetch_url
    import remote_digests
    web_page.pages["/page"] = page
    with in_time():
        assert fetch_url.run(web_page.base + "/page", 500, False)["error"] == "The page did not answer in time"
    with in_time():
        assert "did not come in" in remote_digests.fetch_page(web_page.base + "/page")["error"]


def test_a_web_page_that_ends_is_read(web_page):
    import fetch_url
    import remote_digests
    web_page.pages["/page"] = lambda: iter([OK + b"Connection: close\r\n\r\n", LONG])
    assert "made up words" in fetch_url.run(web_page.base + "/page", 500, False)["content"]
    assert "made up words" in remote_digests.fetch_page(web_page.base + "/page")["text"]


def test_a_redirect_to_the_same_host_is_followed(web_page):
    """An ordinary web server keeps the connection open after a redirect."""
    import fetch_url
    import list_digest
    import remote_digests
    web_page.keeps = True
    web_page.pages["/first"] = lambda: iter([
        b"HTTP/1.1 302 Found\r\nLocation: /link\r\nContent-Length: 4\r\n\r\n", b"made"])
    web_page.pages["/link"] = lambda: iter([
        b"HTTP/1.1 302 Found\r\nLocation: /page\r\nContent-Length: 0\r\n\r\n"])
    web_page.pages["/page"] = lambda: iter([OK + b"Content-Length: %d\r\n\r\n" % len(LONG), LONG])
    assert "made up words" in fetch_url.run(web_page.base + "/first", 500, False)["content"]
    assert "made up words" in remote_digests.fetch_page(web_page.base + "/first")["text"]
    # The answer to a HEAD has no body.
    web_page.pages["/first"] = web_page.pages["/link"]
    web_page.pages["/page"] = lambda: iter([OK + b"Content-Length: %d\r\n\r\n" % len(LONG)])
    assert list_digest.resolve_redirect(web_page.base + "/first") == web_page.base + "/page"


def test_a_link_keeps_its_last_good_hop_when_the_time_is_up(web_page):
    import list_digest
    web_page.pages["/first"] = lambda: iter([
        b"HTTP/1.1 302 Found\r\nLocation: /page\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"])
    web_page.pages["/page"] = slow_headers
    with in_time():
        assert list_digest.resolve_redirect(web_page.base + "/first") == web_page.base + "/first"
    assert web_page.asked == [("HEAD", "/first"), ("HEAD", "/page")]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
