"""The size of a picture from its first bytes (botcore/chat/picture_size.py):
each type a browser draws, a photo turned by its Exif, and no size on any
doubt. The bytes are made here; none is a real picture."""
from __future__ import annotations

import struct
import sys
import time
import zlib
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "botcore"))
from botcore.chat.picture_size import HEAD, picture_size  # noqa: E402


def chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


def png(w: int, h: int, *extra: bytes) -> bytes:
    """A gray PNG a browser draws, `extra` chunks before its data."""
    data = chunk(b"IDAT", zlib.compress((b"\0" + b"\x80" * w) * h))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0)) \
        + b"".join(extra) + data + chunk(b"IEND", b"")


def exif(*turns: int, order: str = "<", kind: int = 3, count: int = 1) -> bytes:
    """A TIFF block with one directory: a field of another kind, then an orientation field per turn."""
    entries = [struct.pack(order + "HHII", 0x0110, 4, 1, 7)]
    entries += [struct.pack(order + "HHIHH", 0x0112, kind, count, t, 0) for t in turns]
    return (b"II*\0" if order == "<" else b"MM\0*") + struct.pack(order + "IH", 8, len(entries)) \
        + b"".join(entries) + bytes(4)


def seg(marker: int, body: bytes) -> bytes:
    return bytes([0xFF, marker]) + struct.pack(">H", len(body) + 2) + body


def frame(w: int, h: int, marker: int = 0xC0) -> bytes:
    return seg(marker, struct.pack(">BHHB", 8, h, w, 3) + bytes(9))


SCAN = seg(0xDA, bytes(10)) + bytes(50)


def jpeg(*parts: bytes) -> bytes:
    return b"\xff\xd8" + b"".join(parts) + SCAN


def app1(tiff: bytes) -> bytes:
    return seg(0xE1, b"Exif\0\0" + tiff)


def webp(kind: bytes, body: bytes) -> bytes:
    inner = b"WEBP" + kind + struct.pack("<I", len(body)) + body
    return b"RIFF" + struct.pack("<I", len(inner)) + inner


def vp8x(w: int, h: int, flags: int = 0) -> bytes:
    return webp(b"VP8X", bytes([flags, 0, 0, 0]) + (w - 1).to_bytes(3, "little") + (h - 1).to_bytes(3, "little"))


def gif(w: int, h: int, *parts: bytes, colors: bool = True) -> bytes:
    """A GIF whose screen is `w` by `h`; with no `parts` it has one frame of that size."""
    return b"GIF89a" + struct.pack("<HHBBB", w, h, 0x80 if colors else 0, 0, 0) + bytes(6 if colors else 0) \
        + b"".join(parts or [gif_frame(w, h)]) + b";"


def gif_frame(w: int, h: int, left: int = 0, top: int = 0) -> bytes:
    return b"," + struct.pack("<HHHHB", left, top, w, h, 0) + b"\x02\x02\x44\x01\0"


LOOP = b"!\xff\x0bNETSCAPE2.0\x03\x01\0\0\0"  # an extension of two blocks
GOOD = {
    "png": (png(300, 200), (300, 200)),
    "png with an upright Exif": (png(300, 200, chunk(b"eXIf", exif(1))), (300, 200)),
    "jpeg": (jpeg(seg(0xE0, b"JFIF\0" + bytes(9)), frame(640, 480)), (640, 480)),
    "progressive jpeg": (jpeg(seg(0xC4, bytes(20)), frame(640, 480, 0xC2)), (640, 480)),
    "jpeg with fill bytes": (jpeg(b"\xff\xff" + frame(640, 480)), (640, 480)),
    "jpeg with other data in APP1": (jpeg(seg(0xE1, b"http://ns.adobe.com/xap/1.0/\0<x/>"), frame(64, 48)), (64, 48)),
    "jpeg with a large color profile": (jpeg(*[seg(0xE2, bytes(65000))] * 5, frame(4000, 3000)), (4000, 3000)),
    "gif": (gif(120, 80), (120, 80)),
    "moving gif": (gif(120, 80, LOOP, b"!\xf9\x04\0\0\0\0\0", gif_frame(20, 10, 100, 70), colors=False), (120, 80)),
    "lossy webp": (webp(b"VP8 ", b"\x10\0\0\x9d\x01\x2a" + struct.pack("<HH", 320 | 1 << 14, 240)), (320, 240)),
    "lossless webp": (webp(b"VP8L", b"\x2f" + struct.pack("<I", 319 | 239 << 14) + bytes(5)), (320, 240)),
    "extended webp": (vp8x(5000, 20), (5000, 20)),
}


@pytest.mark.parametrize("name", GOOD)
def test_the_size_is_in_the_first_bytes(name):
    data, want = GOOD[name]
    assert picture_size(data) == want


@pytest.mark.parametrize("order", ["<", ">"])
@pytest.mark.parametrize("turn", range(0, 10))
def test_a_phone_photo_has_the_size_it_is_shown_at(turn, order):
    want = (3000, 4000) if 5 <= turn <= 8 else (4000, 3000)
    assert picture_size(jpeg(app1(exif(turn, order=order)), frame(4000, 3000))) == want
    assert picture_size(jpeg(frame(4000, 3000), app1(exif(turn, order=order)))) == want


def test_an_exif_that_says_nothing_of_a_turn_turns_nothing():
    assert picture_size(jpeg(app1(exif()), frame(4000, 3000))) == (4000, 3000)


DOUBT = {
    "nothing": b"",
    "text": b"not really a png",
    "svg": b"<svg xmlns='http://www.w3.org/2000/svg' width='9' height='9'/>",
    "png with no header": b"\x89PNG\r\n\x1a\n" + chunk(b"IDAT", b"x") + bytes(20),
    "png of no width": png(0, 5),
    "png past any screen": b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">II", 70000, 9) + bytes(5)) + chunk(b"IDAT", b""),
    "turned png": png(300, 200, chunk(b"eXIf", exif(6))),
    "png with a broken Exif": png(300, 200, chunk(b"eXIf", b"II*\0")),
    "png with no end of parts": png(3, 2, *[chunk(b"tEXt", b"")] * 3000),
    "png whose chunk is longer than the file": png(3, 2, struct.pack(">I", 2 ** 31) + b"tEXt"),
    "jpeg with no frame": jpeg(seg(0xE0, bytes(9))),
    "jpeg of no height": jpeg(frame(640, 0)),
    "jpeg with two frames": jpeg(frame(640, 480), frame(480, 640)),
    "jpeg frame that does not add up": jpeg(seg(0xC0, struct.pack(">BHHB", 8, 9, 9, 3) + bytes(8))),
    "jpeg with junk between parts": jpeg(b"\0\0", frame(640, 480)),
    "jpeg part of no length": jpeg(b"\xff\xe0\0\0", frame(640, 480)),
    "jpeg with a broken Exif": jpeg(app1(b"XX*\0" + bytes(20)), frame(640, 480)),
    "jpeg with an Exif directory past its end": jpeg(app1(b"II*\0" + struct.pack("<I", 9000)), frame(640, 480)),
    "jpeg with a turn of another type": jpeg(app1(exif(6, kind=4)), frame(640, 480)),
    "jpeg with many turns in one field": jpeg(app1(exif(6, count=2)), frame(640, 480)),
    "jpeg with two turns": jpeg(app1(exif(1, 6)), frame(640, 480)),
    "jpeg with two Exif parts that differ": jpeg(app1(exif(1)), app1(exif(6)), frame(640, 480)),
    "jpeg whose frame is past the first bytes": jpeg(*[seg(0xE2, bytes(65000))] * (HEAD // 65000 + 1), frame(9, 9)),
    "jpeg of only small parts": b"\xff\xd8" + seg(0xE0, b"") * 200000,
    "gif of no height": gif(120, 0),
    "gif with a frame larger than its screen": gif(50, 50, gif_frame(200, 100)),
    "gif with a frame past the edge of its screen": gif(50, 50, gif_frame(50, 50, 0, 1)),
    "gif with no frame": gif(50, 50, LOOP),
    "gif with junk before its frame": gif(50, 50, b"\0", gif_frame(50, 50)),
    "gif with no end of parts": gif(50, 50, *[LOOP] * 3000, gif_frame(50, 50)),
    "webp with an Exif": vp8x(50, 20, 0x08),
    "webp of another kind": webp(b"ALPH", bytes(10)),
    "webp with no key frame": webp(b"VP8 ", b"\x11\0\0\x9d\x01\x2a" + bytes(4)),
    "sound": b"RIFF" + bytes(4) + b"WAVEfmt " + bytes(20),
}


@pytest.mark.parametrize("name", DOUBT)
def test_any_doubt_is_no_size(name):
    start = time.monotonic()
    assert picture_size(DOUBT[name]) is None
    assert time.monotonic() - start < 2


@pytest.mark.parametrize("name", GOOD)
def test_a_picture_cut_short_never_fails(name):
    data, want = GOOD[name]
    for n in range(0, min(len(data), 400)):
        assert picture_size(data[:n]) in (None, want)


def test_only_the_first_bytes_are_looked_at():
    class Seen(bytes):
        def __getitem__(self, key):
            asked.append(key)
            return bytes.__getitem__(self, key)
    asked = []
    assert picture_size(Seen(png(30, 20) + bytes(2 * HEAD))) == (30, 20)
    assert asked == [slice(None, HEAD)]
