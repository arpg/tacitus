"""Two limits for an HTTP answer. reader(): the body, read once and up to a
size. within(): the time for the whole answer, its headers included, where
the `timeout` of requests is the longest wait for one piece of it. The Graph
gate asks Microsoft Graph with both, and graph_client a sign-in's host;
fetch_url, remote_digests and list_digest ask web pages with within(). Each
caller names its own limits. The errors are the kinds that requests gives,
and TooLarge."""
from __future__ import annotations

import contextlib
import http.client
import http.cookiejar
import io
import socket
import threading
import time
import zlib
from typing import Callable, Iterator

try:
    import release_packages  # noqa: F401  (this release's pinned packages first, docs/updates.md)
except ModuleNotFoundError:  # imported as preprocessor.<module>
    from preprocessor import release_packages  # noqa: F401
import requests
from urllib3 import exceptions as wire
from urllib3.util import Retry

# The two encodings body() undoes: what a request that uses reader() asks
# for, whatever else the installed packages know.
ACCEPT_ENCODING = "gzip, deflate"
_GZIP = 16 + zlib.MAX_WBITS          # zlib's word for the gzip form


class TooLarge(requests.exceptions.RequestException):
    """An answer above its limit. The request was sent, so this is no
    refusal; the same request gives the same answer, so its status is one
    that no caller tries again. MSAL, which renews a token before it ends,
    goes on with the one it has when it meets an error of this kind."""
    status = 413

    def __init__(self, limit: int):
        super().__init__(f"Microsoft's answer is larger than the limit of {limit // 2 ** 20} MB")


def _inflate(raw: bytes, wbits: int, limit: int) -> bytes:
    """`raw` decompressed, up to `limit` bytes. A gzip body can hold several
    parts one after the other; bytes after the end that are no such part are
    left out."""
    view, at, out = memoryview(raw), 0, bytearray()
    parts, inflater = 0, zlib.decompressobj(wbits)
    while at < len(raw):
        piece = view[at:at + 16384]
        try:
            out += inflater.decompress(piece, limit + 1 - len(out))
        except zlib.error:
            if parts:
                break
            raise
        if len(out) > limit:
            raise TooLarge(limit)
        at += len(piece) - len(inflater.unused_data)
        if inflater.eof:
            if wbits != _GZIP:
                break
            parts, inflater = parts + 1, zlib.decompressobj(wbits)
    return bytes(out)


class _Over(Exception):
    """_Wire's own word for too much. TooLarge is an OSError, as every error
    of requests is, and urllib3 takes one of those for a broken connection."""


class _Wire(io.RawIOBase):
    """What the connection gives for one answer: the body, and the sizes and
    lines round it. More than `most` bytes is an error, and so is a read
    that names no size."""

    def __init__(self, fp, most: int):
        super().__init__()
        self._fp, self._left = fp, most

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        got = self._fp.readinto1(buffer)
        self._left -= got
        if self._left < 0:
            raise _Over()
        return got

    def readall(self) -> bytes:
        raise http.client.IncompleteRead(b"")

    def close(self) -> None:
        self._fp.close()
        super().close()


def body(raw_answer, encoding: str, limit: int) -> bytes:
    """The body of one answer (a urllib3 response), decompressed. Both the
    bytes of the body as sent and the bytes they stand for have `limit` as
    their limit; with all that comes round the body, twice that."""
    answer = raw_answer._fp              # http.client's own reader, and under it the connection
    if answer.fp is not None:
        answer.fp = io.BufferedReader(_Wire(answer.fp, 2 * limit))
    got = bytearray()
    while True:
        try:
            piece = raw_answer.read(65536, decode_content=False)
        except _Over:
            raise TooLarge(limit) from None
        if not piece:
            break
        got += piece
        if len(got) > limit:
            raise TooLarge(limit)
    raw, encoding = bytes(got), encoding.strip().lower()
    if encoding in ("gzip", "x-gzip"):
        return _inflate(raw, _GZIP, limit)
    if encoding == "deflate":
        try:
            return _inflate(raw, zlib.MAX_WBITS, limit)
        except zlib.error:                      # some servers leave the zlib header out
            return _inflate(raw, -zlib.MAX_WBITS, limit)
    return raw


def reader(limit: int) -> Callable:
    """requests' response hook, for each answer it gets, a redirect it
    follows included: the body is read here, and `content` then gives it."""
    failed = requests.exceptions

    def read(resp, **_kw) -> None:
        try:
            resp._content = body(resp.raw, resp.headers.get("Content-Encoding") or "", limit)
            resp._content_consumed = True
        except (wire.ProtocolError, ValueError) as e:   # ValueError: a chunk size that is no size
            raise failed.ChunkedEncodingError(e) from e
        except zlib.error as e:
            raise failed.ContentDecodingError(e) from e
        except wire.ReadTimeoutError as e:
            raise failed.ConnectionError(e) from e
        except wire.SSLError as e:
            raise failed.SSLError(e) from e
        finally:
            resp.raw.close()
    return read


class _Clock:
    """The time limit of one within(). A socket's own time-out starts again
    at each byte, so a timer shuts the connections down when the time is up:
    that ends a read at once, in whatever part of the answer it is."""

    def __init__(self, seconds: float):
        self._seconds = seconds
        self._end = time.monotonic() + seconds
        self._lock = threading.Lock()
        self._sockets: list[socket.socket] = []
        self.request: requests.PreparedRequest | None = None    # the last one sent, for the error
        self._timer = threading.Timer(seconds, self._stop)
        self._timer.daemon = True
        self._timer.start()

    @property
    def up(self) -> bool:
        """Whether the time is up. The clock says so, not the timer: on a
        busy computer the timer's thread can run late, after the socket's
        own time-out."""
        return time.monotonic() >= self._end

    def left(self) -> float:
        """The time until just after the limit, so the clock is up first.
        Never 0, which a socket takes for "do not wait"."""
        return max(self._end - time.monotonic(), 0) + 0.05

    def check(self, cause: Exception | None = None) -> None:
        if self.up:
            raise requests.exceptions.ReadTimeout(
                f"timed out: the whole answer did not come in {self._seconds:g} seconds",
                request=self.request) from cause

    def watch(self, sock) -> None:
        """Shut `sock` down when the time is up. The clock holds a second
        handle of the connection: TLS takes the first one over, and a closed
        handle's number can go to another file."""
        ours = socket.socket(fileno=socket.dup(sock.fileno()))
        with self._lock:
            self._sockets.append(ours)
            if self.up:
                self._shut(ours)

    def _stop(self) -> None:
        with self._lock:
            for sock in self._sockets:
                self._shut(sock)

    @staticmethod
    def _shut(sock) -> None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:                         # the other side has closed it
            pass

    def close(self) -> None:
        self._timer.cancel()
        with self._lock:
            while self._sockets:
                self._sockets.pop().close()


class _Options(list):
    """The options of a connection's socket. urllib3 reads them for each
    address of a host before it calls it, so no address is called once the
    time is up."""
    clock: _Clock

    def __iter__(self):
        if self.clock.up:
            raise socket.timeout("timed out")
        return super().__iter__()


class _Adapter(requests.adapters.HTTPAdapter):
    """requests' own adapter, whose connections, those through a proxy
    included, are under `clock`. Each request has a connection of its own:
    the one before can still hold an answer that nobody read, such as a
    redirect's, or be one that the server is closing."""

    def __init__(self, clock: _Clock, **kw):
        self._clock = clock
        super().__init__(**kw)

    def send(self, request, *args, **kw) -> requests.Response:
        self.close()
        self._clock.request = request
        got = super().send(request, *args, **kw)
        self._clock.check()     # headers that end where the connection does look whole
        return got

    def init_poolmanager(self, *args, **kw) -> None:
        super().init_poolmanager(*args, **kw)
        self._time(self.poolmanager)

    def proxy_manager_for(self, proxy, **kw):
        known = proxy in self.proxy_manager
        manager = super().proxy_manager_for(proxy, **kw)
        if not known:
            self._time(manager)
        return manager

    def _time(self, manager) -> None:
        clock = self._clock

        def timed(pool):
            class Connection(pool.ConnectionCls):
                def _new_conn(self):
                    self.socket_options = _Options(self.socket_options or ())
                    self.socket_options.clock = clock
                    self.timeout = min(clock.left(), self.timeout or clock.left())
                    sock = super()._new_conn()
                    clock.watch(sock)
                    return sock
            return type(pool.__name__, (pool,), {"ConnectionCls": Connection})
        manager.pool_classes_by_scheme = {
            scheme: timed(pool) for scheme, pool in manager.pool_classes_by_scheme.items()}


@contextlib.contextmanager
def within(seconds: float, *, retries: int = 0) -> Iterator[requests.Session]:
    """A requests session for one answer, the redirects on the way to it
    included: all of it, the body too, is read in the `with` block, and
    after `seconds` the block ends with ReadTimeout. A server that answers
    slowly but in time meets no limit. Each request still names its own
    `timeout`; a host with several addresses, none of which answers, can
    take that much longer, and the system bounds the look-up of its name.
    `retries` is the number of more tries of a connection that fails, and
    never of a write that was sent; any answer is an answer, whatever its
    status. No cookie goes from one request to the next."""
    # At 0 requests makes its own Retry, which gives a read's time-out as it is.
    tries = retries and Retry(retries, respect_retry_after_header=False)
    clock = _Clock(seconds)
    try:
        with requests.Session() as session:
            session.cookies.set_policy(http.cookiejar.DefaultCookiePolicy(allowed_domains=[]))
            for scheme in ("http://", "https://"):
                session.mount(scheme, _Adapter(clock, max_retries=tries))
            failed = None
            try:
                yield session
            except Exception as e:
                if not clock.up:
                    raise
                failed = e
            clock.check(failed)          # a body too can end where the connection does
    finally:
        clock.close()
