"""The body of one HTTP answer, read once and up to a size limit. The Graph
gate reads Microsoft Graph's answers with it, and graph_client the ones a
sign-in gets; each names its own limit. The errors are the kinds that
requests gives when it reads a body itself, and TooLarge."""
from __future__ import annotations

import http.client
import io
import zlib
from typing import Callable

try:
    import release_packages  # noqa: F401  (this release's pinned packages first, docs/updates.md)
except ModuleNotFoundError:  # imported as preprocessor.<module>
    from preprocessor import release_packages  # noqa: F401
import requests
from urllib3 import exceptions as wire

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
