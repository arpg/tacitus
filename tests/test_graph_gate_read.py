"""How the Graph gate reads an answer (graph_gate._http_send): the body once,
up to a size limit, with the status, the headers and the kinds of error that
requests gives. A small server on this computer answers; every body is made up."""
import gzip
import http.client
import io
import os
import shutil
import socket
import sys
import tempfile
import threading
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "preprocessor"))

import graph_gate as gate_mod  # noqa: E402
import graph_gate_client as client  # noqa: E402
import http_answer  # noqa: E402

TEXT = b'{"value": "' + b"made up " * 9000 + b'"}'
RAW_DEFLATE = zlib.compress(TEXT)[2:-4]


def answer(body=b"", *, status="200 OK", encoding="", length=None, more=""):
    head = f"HTTP/1.1 {status}\r\nX-Made-Up: yes\r\n{more}"
    if encoding:
        head += f"Content-Encoding: {encoding}\r\n"
    return f"{head}Content-Length: {len(body) if length is None else length}\r\n\r\n".encode() + body


def chunked(body, *, encoding="", size=5000, status="200 OK", more=""):
    head = f"HTTP/1.1 {status}\r\n{more}Transfer-Encoding: chunked\r\n"
    if encoding:
        head += f"Content-Encoding: {encoding}\r\n"
    parts = [body[i:i + size] for i in range(0, len(body), size)]
    return head.encode() + b"\r\n" + b"".join(b"%x\r\n%s\r\n" % (len(p), p) for p in parts) + b"0\r\n\r\n"


class Server:
    """Answers each path with the bytes in `pages`, then waits for the other
    end to close (or closes first, for a path in `cut`)."""

    def __init__(self):
        self.pages, self.cut, self.asked = {}, set(), []
        self.closed = threading.Event()
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.base = "http://127.0.0.1:%d" % self.sock.getsockname()[1]
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        with conn:
            conn.settimeout(20)
            try:
                while True:
                    head = b""
                    while b"\r\n\r\n" not in head:
                        got = conn.recv(65536)
                        if not got:
                            self.closed.set()
                            return
                        head += got
                    path = head.split(b" ")[1].decode()
                    self.asked.append(head.decode("latin-1"))
                    conn.sendall(self.pages[path])
                    if path in self.cut:
                        return
            except OSError:
                self.closed.set()


@pytest.fixture
def server(monkeypatch):
    for name in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    s = Server()
    yield s
    s.sock.close()


def read(server, page, **kw):
    server.pages["/page"] = page
    return gate_mod._http_send("GET", server.base + "/page", **kw)


@pytest.mark.parametrize("page,body", [
    (answer(TEXT), TEXT),
    (answer(), b""),
    (answer(encoding="gzip"), b""),
    (answer(status="204 No Content"), b""),
    (answer(gzip.compress(TEXT), encoding="gzip"), TEXT),
    (answer(gzip.compress(TEXT), encoding="GZIP"), TEXT),
    (answer(gzip.compress(TEXT) + gzip.compress(b"") + gzip.compress(b"more"), encoding="x-gzip"), TEXT + b"more"),
    (answer(gzip.compress(TEXT) + b"left over", encoding="gzip"), TEXT),
    (answer(zlib.compress(TEXT), encoding="deflate"), TEXT),
    (answer(RAW_DEFLATE, encoding="deflate"), TEXT),
    (chunked(TEXT), TEXT),
    (chunked(b""), b""),
    (chunked(gzip.compress(TEXT), encoding="gzip", size=7), TEXT),
    (chunked(zlib.compress(TEXT), encoding="deflate", size=7), TEXT),
    (chunked(RAW_DEFLATE, encoding="deflate"), TEXT),
    (answer(TEXT, encoding="made-up"), TEXT),
], ids=["plain", "empty", "empty gzip", "no content", "gzip", "a name in capitals", "gzip in parts",
        "gzip and more bytes", "deflate", "deflate with no header", "chunked", "chunked and empty",
        "chunked gzip", "chunked deflate", "chunked deflate with no header", "an unknown encoding"])
def test_a_body_is_what_requests_gives(server, page, body):
    status, headers, got = read(server, page)
    plain = requests.get(server.base + "/page", timeout=20)
    assert got == body == plain.content
    assert (status, headers) == (plain.status_code, dict(plain.headers))


@pytest.mark.parametrize("body,wbits", [
    (gzip.compress(TEXT), 16 + zlib.MAX_WBITS), (zlib.compress(TEXT), zlib.MAX_WBITS), (RAW_DEFLATE, -zlib.MAX_WBITS)])
def test_a_compressed_body_ends_where_it_says(body, wbits):
    assert http_answer._inflate(body, wbits, len(TEXT)) == TEXT
    assert http_answer._inflate(body + b"more", wbits, len(TEXT)) == TEXT


def test_a_compressed_body_is_never_made_larger_than_the_limit(monkeypatch):
    made, real = [], zlib.decompressobj

    def counted(wbits):
        inner = real(wbits)

        class Counted:
            unused_data = property(lambda self: inner.unused_data)
            eof = property(lambda self: inner.eof)

            def decompress(self, *args):
                out = inner.decompress(*args)
                made.append(len(out))
                return out
        return Counted()
    monkeypatch.setattr(zlib, "decompressobj", counted)
    with pytest.raises(http_answer.TooLarge):
        http_answer._inflate(gzip.compress(b"x" * 10 ** 6), 16 + zlib.MAX_WBITS, 5000)
    assert sum(made) == 5001


class StandIn:
    """What requests holds as `raw`, with no connection under it: it notes
    how it is read and whether it is closed."""

    def __init__(self, *pieces, error=None):
        self.pieces, self.error, self.reads, self.closed = list(pieces), error, [], False
        self._fp = SimpleNamespace(fp=None)

    def read(self, *args, **kw):
        self.reads.append((args, kw))
        if self.error:
            raise self.error
        return self.pieces.pop(0) if self.pieces else b""

    def close(self):
        self.closed = True


def test_each_read_has_a_size_and_takes_the_bytes_as_sent():
    raw = StandIn(b"made ", b"up")
    assert http_answer.body(raw, "", 7) == b"made up"
    assert raw.reads == [((65536,), {"decode_content": False})] * 3


def test_what_the_connection_gives_is_counted():
    def under(size):
        raw = StandIn()
        raw._fp.fp = io.BufferedReader(io.BytesIO(b"x" * size))
        http_answer.body(raw, "", 5000)
        return raw._fp.fp
    assert len(under(10_000).read(20_000)) == 10_000
    with pytest.raises(http_answer._Over):
        under(10_001).read(20_000)


def test_a_read_of_the_connection_names_a_size():
    inner = io.BufferedReader(io.BytesIO(TEXT))
    under = io.BufferedReader(http_answer._Wire(inner, len(TEXT)))
    with pytest.raises(http.client.IncompleteRead):
        under.read()
    assert inner.tell() == 0
    assert under.read(len(TEXT) + 1) == TEXT
    under.close()
    assert inner.closed


def test_the_gate_asks_only_for_encodings_it_undoes(server):
    read(server, answer(TEXT), headers={"Accept": "application/json"})
    asked = server.asked[-1]
    assert "Accept-Encoding: gzip, deflate\r\n" in asked and "Accept: application/json\r\n" in asked


@pytest.mark.parametrize("page", [
    answer(b"x" * 5001), chunked(b"x" * 5001), answer(b"", length=10 ** 12) + b"x" * 200_000,
    answer(gzip.compress(b"x" * 5001), encoding="gzip"),
    answer(gzip.compress(b"x" * 3000) * 2, encoding="gzip"),
    chunked(zlib.compress(b"x" * 10 ** 6), encoding="deflate"),
    answer(b"x" * 5001, status="302 Found", more="Location: /next\r\n"),
], ids=["plain", "chunked", "more than it says", "gzip", "gzip in parts", "deflate", "a redirect"])
def test_an_answer_has_a_size_limit(server, monkeypatch, page):
    monkeypatch.setattr(gate_mod, "MAX_ANSWER", 5000)
    with pytest.raises(http_answer.TooLarge, match="larger than the limit"):
        read(server, page, timeout=20)
    assert server.closed.wait(20)      # and the connection is closed


@pytest.mark.parametrize("make", [
    lambda b: answer(b), lambda b: chunked(b), lambda b: answer(gzip.compress(b), encoding="gzip")])
def test_a_body_of_exactly_the_limit_is_read(server, monkeypatch, make):
    monkeypatch.setattr(gate_mod, "MAX_ANSWER", 5000)
    assert read(server, make(b"x" * 5000))[2] == b"x" * 5000
    assert server.closed.wait(20)


def test_the_largest_answer_fits_in_one_message():
    in_base64 = (gate_mod.MAX_ANSWER + 2) // 3 * 4
    assert gate_mod.MAX_MESSAGE - 2 ** 17 < in_base64 < gate_mod.MAX_MESSAGE - 2 ** 15


@pytest.fixture
def gate(tmp_path, monkeypatch):
    """The gate on its own socket, and graph_client asking it. The made-up
    `pages` (a path to its status, headers and body) stand for Microsoft."""
    if sys.platform not in ("linux", "darwin"):
        pytest.skip("the gate reads its caller's uid on Linux and macOS only")
    import graph_client as gc
    base = "https://graph.microsoft.com/v1.0"
    pages, asked = {}, []

    def send(method, url, **_kw):
        asked.append((method, url))
        return pages[url[len(base):]]()
    folder = tempfile.mkdtemp(prefix="gate-", dir="/tmp")      # macOS allows 104 bytes for the path
    path = os.path.join(folder, "g.sock")
    g = gate_mod.Gate(token_for=lambda _kind: "made-up", send=send, api_base=lambda: base,
                      log=lambda _line: None)
    running = gate_mod.serve(g, path, {os.geteuid()})
    threading.Thread(target=running.serve_forever, daemon=True).start()
    marker = tmp_path / "enabled"
    marker.write_text("")
    monkeypatch.setenv("EA_GRAPH_GATE_SOCKET", path)
    monkeypatch.setenv("EA_GRAPH_GATE_MARKER", str(marker))
    monkeypatch.delenv("EA_GRAPH_GATE", raising=False)
    client._info.update(at=0.0, value=None)
    monkeypatch.setattr(gc._retry, "STATE_FILE", tmp_path / "circuit-breakers.json")
    gc._breakers.clear()
    yield SimpleNamespace(pages=pages, asked=asked, gc=gc)
    gc._breakers.clear()
    client._info.update(at=0.0, value=None)
    running.shutdown()
    running.server_close()
    shutil.rmtree(folder, ignore_errors=True)


def test_an_answer_over_the_limit_is_asked_for_once(gate, server, monkeypatch):
    monkeypatch.setattr(gate_mod, "MAX_ANSWER", 5000)
    server.pages["/big"] = answer(b"x" * 5001)
    gate.pages["/me/messages/AAA/attachments"] = lambda: gate_mod._http_send("GET", server.base + "/big")
    gate.pages["/me/messages"] = lambda: (200, {}, b'{"value": []}')
    waits = []
    monkeypatch.setattr(gate.gc.time, "sleep", waits.append)
    for _ in range(4):
        with pytest.raises(requests.exceptions.HTTPError, match="larger than the limit") as caught:
            gate.gc.graph_get("/me/messages/AAA/attachments", lane="background")
        assert caught.value.response.status_code == 413
        assert not isinstance(caught.value, client.GateRefused)      # the request did reach Microsoft
        assert gate.gc.failure_line(caught.value) is None            # "try again" would not help
    assert len(gate.asked) == len(server.asked) == 4 and waits == []
    assert gate.gc.graph_get("/me/messages", lane="background") == {"value": []}     # other reads go on


def test_the_largest_answer_reaches_the_caller(gate):
    body = b"x" * gate_mod.MAX_ANSWER
    gate.pages["/me/photo"] = lambda: (200, {"Content-Type": "image/jpeg"}, body)
    got = client.request("GET", "https://graph.microsoft.com/v1.0/me/photo")
    assert got.status_code == 200 and got.content == body


def _kind(call):
    with pytest.raises(requests.exceptions.RequestException) as caught:
        call()
    return type(caught.value)


@pytest.mark.parametrize("page,cut,kind", [
    (b"", False, requests.exceptions.ReadTimeout),
    (answer(TEXT, length=len(TEXT) + 5), False, requests.exceptions.ConnectionError),
    (chunked(TEXT)[:-100], False, requests.exceptions.ConnectionError),
    (answer(TEXT, length=len(TEXT) + 5), True, requests.exceptions.ChunkedEncodingError),
    (chunked(TEXT)[:-100], True, requests.exceptions.ChunkedEncodingError),
    (chunked(TEXT).replace(b"\r\n\r\n1388", b"\r\n\r\nmade", 1), True, requests.exceptions.ChunkedEncodingError),
    (answer(TEXT, encoding="gzip"), False, requests.exceptions.ContentDecodingError),
    (chunked(TEXT, encoding="deflate"), False, requests.exceptions.ContentDecodingError),
], ids=["no answer in time", "a body not in time", "a chunk not in time", "a short body", "a short chunk",
        "a chunk with no size", "not gzip", "not deflate"])
def test_an_error_is_of_the_kind_requests_gives(server, page, cut, kind):
    if cut:
        server.cut.add("/page")
    assert _kind(lambda: read(server, page, timeout=1)) is kind
    assert _kind(lambda: requests.get(server.base + "/page", timeout=1)) is kind


@pytest.mark.parametrize("size", [b"-1", b"-138"])
def test_a_chunk_size_below_zero_is_a_bad_body(server, size):
    """requests gives this kind or a plain ValueError, by the packages it runs with."""
    server.cut.add("/page")
    page = chunked(TEXT).replace(b"\r\n\r\n1388", b"\r\n\r\n" + size, 1)
    assert _kind(lambda: read(server, page, timeout=1)) is requests.exceptions.ChunkedEncodingError


def test_a_broken_tls_read_keeps_its_kind():
    from urllib3.exceptions import SSLError
    raw = StandIn(error=SSLError("made up"))
    with pytest.raises(requests.exceptions.SSLError):
        http_answer.reader(5000)(SimpleNamespace(raw=raw, headers={}))
    assert raw.closed


def test_a_read_follows_a_redirect_and_a_write_does_not(server):
    server.pages["/next"] = answer(TEXT)
    page = chunked(b"moved", status="302 Found", more="Location: /next\r\n")
    assert read(server, page)[::2] == (200, TEXT)
    status, headers, body = gate_mod._http_send("POST", server.base + "/page", json={"a": 1})
    assert (status, headers["Location"], body) == (302, "/next", b"moved")
    assert len(server.asked) == 3      # the write was sent once, to the first address
