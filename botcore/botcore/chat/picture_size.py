"""The width and height a picture is shown at, read from its first bytes.

The web chat puts them in the file's record (docs/webchat.md, Message JSON)
so the page keeps the picture's room before it loads. The bytes are from
anywhere: a person's phone, a stranger's mail, the assistant. So the reader
takes the bytes the caller already holds (it opens no file), looks at the
first HEAD of them, decodes no picture, and answers None on any doubt: a
picture with no size is drawn as before, one with a wrong size gets the
wrong room.

PNG, JPEG, GIF and WebP are read; any other type is None. A phone keeps a
photo as the sensor saw it, with an Exif orientation that says how to turn
it; the size is of the turned picture, as a browser shows it.
"""
from __future__ import annotations

from collections.abc import Iterator

HEAD = 512 * 1024      # a photo's Exif and color data come before its size, in segments of up to 64 KB
MAX_SIDE = 65535       # the longest side a JPEG can name; more in another type is no picture to show
MAX_PARTS = 2000       # segments or chunks looked at


class _Doubt(ValueError):
    """The bytes are not what their type says they are."""


def picture_size(data: bytes) -> tuple[int, int] | None:
    """(width, height) in pixels as a browser shows the picture, or None."""
    head = bytes(data[:HEAD])
    try:
        for magic, read in _READERS:
            if head.startswith(magic):
                width, height = read(head)
                break
        else:
            return None
    except _Doubt:
        return None
    return (width, height) if 0 < width <= MAX_SIDE and 0 < height <= MAX_SIDE else None


def _cut(data: bytes, at: int, n: int) -> bytes:
    got = data[at:at + n]
    if at < 0 or len(got) != n:
        raise _Doubt("cut short")
    return got


def _num(data: bytes, at: int, n: int, order: str = "big") -> int:
    return int.from_bytes(_cut(data, at, n), "little" if order == "little" else "big")


def _png(data: bytes) -> tuple[int, int]:
    if _cut(data, 8, 8) != b"\0\0\0\rIHDR":
        raise _Doubt("no IHDR first")
    size = _num(data, 16, 4), _num(data, 20, 4)
    at = 8
    for _ in range(MAX_PARTS):
        length, kind = _num(data, at, 4), _cut(data, at + 4, 4)
        if kind == b"IDAT":
            return size
        # Browsers differ on a turned PNG, so one that asks for a turn has no size.
        if kind == b"eXIf" and _orientation(_cut(data, at + 8, length)) > 4:
            raise _Doubt("a turned PNG")
        at += 12 + length
    raise _Doubt("no picture data")


def _jpeg(data: bytes) -> tuple[int, int]:
    size, turns = None, set()
    for kind, part in _segments(data):
        if kind == 0xE1 and part.startswith(b"Exif\0"):
            turns.add(_orientation(part[6:]) > 4)
        elif 0xC0 <= kind <= 0xCF and kind not in (0xC4, 0xC8, 0xCC):  # a frame header
            if size or len(part) < 6 or len(part) != 6 + 3 * part[5]:
                raise _Doubt("a frame header that does not add up")
            size = _num(part, 3, 2), _num(part, 1, 2)
    if size is None or len(turns) > 1:
        raise _Doubt("no one size")
    return (size[1], size[0]) if True in turns else size


def _segments(data: bytes) -> Iterator[tuple[int, bytes]]:
    """(marker, content) of each segment before the picture data."""
    at = 2
    for _ in range(MAX_PARTS):
        if _num(data, at, 1) != 0xFF:
            raise _Doubt("no marker")
        kind = _num(data, at + 1, 1)
        if kind == 0xFF:  # a fill byte
            at += 1
            continue
        if kind == 0xDA:  # the picture data
            return
        length = _num(data, at + 2, 2)
        if kind < 0xC0 or 0xD0 <= kind <= 0xD9 or length < 2:
            raise _Doubt("no segment")
        yield kind, _cut(data, at + 4, length - 2)
        at += 2 + length
    raise _Doubt("no picture data")


def _orientation(tiff: bytes) -> int:
    """The Exif orientation, 1 to 8; over 4 the picture is shown on its
    side. With no such field, or a value that names no turn, it is 1."""
    order = {b"II*\0": "little", b"MM\0*": "big"}.get(_cut(tiff, 0, 4))
    if order is None:
        raise _Doubt("no Exif")
    start = _num(tiff, 4, 4, order)
    found = set()
    for n in range(_num(tiff, start, 2, order)):
        entry = _cut(tiff, start + 2 + 12 * n, 12)
        if _num(entry, 0, 2, order) == 0x0112:
            if _num(entry, 2, 2, order) != 3 or _num(entry, 4, 4, order) != 1:
                raise _Doubt("an orientation that is no short number")
            found.add(_num(entry, 8, 2, order))
    if len(found) > 1:
        raise _Doubt("two orientations")
    turn = found.pop() if found else 1
    return turn if 1 <= turn <= 8 else 1


def _gif(data: bytes) -> tuple[int, int]:
    size = _num(data, 6, 2, "little"), _num(data, 8, 2, "little")
    colors = _num(data, 10, 1)
    at, inside = 13 + (6 << (colors & 7) if colors & 0x80 else 0), False
    for _ in range(MAX_PARTS):
        kind = _num(data, at, 1)
        if inside:  # an extension: blocks, each with its length first, to one of no length
            at, inside = at + 1 + kind, kind > 0
        elif kind == 0x21:
            at, inside = at + 2, True
        elif kind == 0x2C:
            left, top, width, height = (_num(data, at + n, 2, "little") for n in (1, 3, 5, 7))
            # A browser makes the picture larger for a first frame that does not fit.
            if left + width > size[0] or top + height > size[1]:
                raise _Doubt("a frame past the edge")
            return size
        else:
            raise _Doubt("no part")
    raise _Doubt("no frame")


def _webp(data: bytes) -> tuple[int, int]:
    if _cut(data, 8, 4) != b"WEBP":
        raise _Doubt("another RIFF file")
    kind, body = _cut(data, 12, 4), _cut(data, 20, 10)
    if kind == b"VP8 ":
        if body[0] & 1 or body[3:6] != b"\x9d\x01\x2a":
            raise _Doubt("no key frame")
        return _num(body, 6, 2, "little") & 0x3FFF, _num(body, 8, 2, "little") & 0x3FFF
    if kind == b"VP8L":
        bits = _num(body, 1, 4, "little")
        if body[0] != 0x2F or bits >> 29:
            raise _Doubt("no lossless header")
        return (bits & 0x3FFF) + 1, (bits >> 14 & 0x3FFF) + 1
    # Its Exif is after the picture data, and browsers differ on it.
    if kind == b"VP8X" and not body[0] & 0x08:
        return _num(body, 4, 3, "little") + 1, _num(body, 7, 3, "little") + 1
    raise _Doubt("no size to trust")


_READERS = ((b"\x89PNG\r\n\x1a\n", _png), (b"\xff\xd8\xff", _jpeg),
            (b"GIF87a", _gif), (b"GIF89a", _gif), (b"RIFF", _webp))
