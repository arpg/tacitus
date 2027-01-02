"""A picture that loads late moves nothing under it. The file's record has
the picture's size (botcore/chat/picture_size.py), and the page keeps that
room from the first draw; a record with no size draws as it loads. Made-up
pictures only."""
from __future__ import annotations

import base64
import struct
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import webui_layout as L  # noqa: E402
import webui_stub_server as W  # noqa: E402
from test_picture_size import exif, png  # noqa: E402
from webui_browser import app, browser, settled, stub_factory, wait_for  # noqa: E402,F401  (the fixtures)

DESK, PHONE = (1187, 857), (390, 844)
IMG = "#messages .file img"
# The picture's box, whether it is drawn, how far under the picture's top the Send button is, and how much wider the
# owner's bubble is than the picture or the file's name under it, to a half pixel.
PLACE = """() => { const file = document.querySelector('#messages .file'), i = file.querySelector('img'), r = i.getBoundingClientRect();
    const send = [...document.querySelectorAll("#messages button[data-action='send']")].pop().getBoundingClientRect();
    const near = (n) => Math.round(n * 2) / 2, wide = (e) => e.getBoundingClientRect().width;
    return { w: near(r.width), h: near(r.height), send: near(send.top - r.top),
             beside: near(wide(file) - Math.max(r.width, wide(file.querySelector('.file-link')))), drawn: i.naturalWidth > 0, sized: i.hasAttribute('width') }; }"""


def card(kind):
    return {"kind": kind, "title": "*Confirm send*", "fields": [], "lines": [], "body": "Thursday works.", "quoted": "",
            "actions": [{"id": "send", "label": "Send", "value": {"draft": "d9"}, "style": "primary", "word": "send"}],
            "select": None, "block_id": "", "footer": "", "fallback_text": "Send", "thread_ts": "",
            "ea_channel": W.MAIN, "content_fingerprint": "", "no_default": False}


def late(app, size, data, mime="image/png", *, sized=True):
    """The EA channel with the picture `data` in its list, whose bytes wait,
    and a Send card in the row under it: (page, errors, the requests held)."""
    def setup(stub):
        stub.files["f1"] = ("figure.png", mime, data)
        fig = next(m for m in stub.messages if (m.get("file") or {}).get("id") == "f1")
        fig["file"] = {k: v for k, v in stub.file_ref("f1").items() if sized or k not in ("width", "height")}
        ask = stub.add(W.MAIN, "Draft the seminar reply.", author="owner")
        stub.add(W.MAIN, "", kind="card", thread_key=ask["thread_key"], card=card("question"))
    page, _stub, errors = app(viewport={"width": size[0], "height": size[1]}, setup=setup,
                              context={"service_workers": "block", "has_touch": size == PHONE})
    held = []
    page.route("**/api/files/f1", lambda route: held.append(route))
    L.go(page, f"#/{W.MAIN}")
    L.talk(page)
    page.locator(IMG).scroll_into_view_if_needed()
    wait_for(lambda: len(held), equals=1)
    settled(page)
    return page, errors, held


def turned_photo(browser) -> bytes:
    """A JPEG of 800 by 400 that its Exif turns on its side, as a phone writes one."""
    page = browser.new_page()
    try:
        url = page.evaluate("""() => { const c = document.createElement('canvas'); c.width = 800; c.height = 400;
            c.getContext('2d').fillRect(0, 0, 800, 400); return c.toDataURL('image/jpeg'); }""")
    finally:
        page.close()
    raw, part = base64.b64decode(url.split(",", 1)[1]), b"Exif\0\0" + exif(6)
    return raw[:2] + b"\xff\xe1" + struct.pack(">H", len(part) + 2) + part + raw[2:]


# name: the picture's width and height as shown
SHAPES = {"wide": (1600, 400), "tall": (300, 1500), "small": (40, 30), "turned": (400, 800)}


@pytest.mark.parametrize("size", [DESK, PHONE], ids=["desk", "phone"])
@pytest.mark.parametrize("shape", SHAPES)
def test_what_is_under_a_picture_stays_where_it_is_when_the_picture_loads(app, browser, shape, size):
    w, h = SHAPES[shape]
    data, mime = (turned_photo(browser), "image/jpeg") if shape == "turned" else (png(w, h), "image/png")
    page, errors, held = late(app, size, data, mime)
    wide = page.locator("#messages .file").first.bounding_box()["width"]
    scale = min(1, (wide - 2) / w, 358 / w, 318 / h)
    room = pytest.approx([w * scale + 2, h * scale + 2], abs=1)
    before = wait_for(lambda: (p := page.evaluate(PLACE))["sized"] and not p["drawn"] and [p["w"], p["h"]] == room and p)
    assert before["beside"] <= 1, before  # the bubble fits the picture
    held[0].continue_()
    wait_for(lambda: page.evaluate(PLACE), equals={**before, "drawn": True})
    wait_for(lambda: page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
    assert not errors, errors


def test_a_picture_that_never_comes_keeps_its_room(app):
    page, _errors, held = late(app, DESK, png(600, 300))
    before = wait_for(lambda: (p := page.evaluate(PLACE))["h"] > 180 and p)
    for n in (1, 2):  # it is asked for once more a moment later (app.js, init)
        wait_for(lambda n=n: len(held), equals=n)
        held[n - 1].abort()
        wait_for(lambda: page.evaluate("document.querySelector('#messages .file img').complete"))
        wait_for(lambda: page.evaluate(PLACE), equals=before)


def test_a_picture_with_no_size_in_its_record_still_draws(app):
    page, errors, held = late(app, DESK, png(600, 300), sized=False)
    held[0].continue_()
    wait_for(lambda: (p := page.evaluate(PLACE))["drawn"] and not p["sized"] and [p["w"], p["h"]] == pytest.approx([360, 181], abs=1))
    assert not errors, errors


@pytest.mark.parametrize("reading_back", [False, True], ids=["at-the-bottom", "reading-older-rows"])
def test_opening_chat_keeps_its_place_when_an_old_picture_loads(browser, stub_factory, reading_back):
    from playwright.sync_api import expect

    url, stub = stub_factory()
    data = png(300, 1500)
    stub.files["late"] = ("late.png", "image/png", data)
    for i in range(10):
        stub.add(W.MAIN, f"Earlier question {i}", author="owner")
    stub.add(W.MAIN, "A picture from an older client", author="owner",
             file={"id": "late", "name": "late.png", "mimetype": "image/png", "size": len(data)})
    stub.add(W.MAIN, "The latest question", author="owner")

    context = browser.new_context(viewport={"width": PHONE[0], "height": PHONE[1]}, has_touch=True,
                                  service_workers="block")
    try:
        context.add_init_script("Object.defineProperty(navigator, 'standalone', {value: true})")
        page = context.new_page()
        held, errors = [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/api/files/late", lambda route: held.append(route))
        page.goto(url, wait_until="domcontentloaded")
        wait_for(lambda: held)
        newest = page.locator("#messages .trow").last
        expect(newest).to_contain_text("The latest question")
        expect(newest).to_be_in_viewport(ratio=1)
        if reading_back:
            page.eval_on_selector("#messages", "(box) => { box.scrollTop = 50; }")
            settled(page)  # deliver the scroll event before the picture loads
            wait_for(lambda: not page.evaluate("nearBottom()"))

        held[0].continue_()
        wait_for(lambda: page.locator("img[alt='late.png']").evaluate("(img) => img.naturalWidth > 0"))
        settled(page)
        if reading_back:
            wait_for(lambda: page.locator("#messages").evaluate("(box) => box.scrollTop"), equals=50)
        else:
            expect(newest).to_be_in_viewport(ratio=1)
        assert not errors, errors
    finally:
        context.close()


def test_a_size_that_is_no_size_is_left_out(app):
    page, _stub, errors = app()
    wait_for(lambda: page.evaluate("""() => [[0, 5], [-3, 5], ['9', 5], [2.5, 5], [null, 5], [5, undefined]].map(([width, height]) =>
        renderFile({ id: 'f1', name: 'a.png', mimetype: 'image/png', width, height }).querySelector('img').hasAttribute('width'))"""),
             equals=[False] * 6)
    assert not errors, errors


# A picture whose bytes come through the relay, and one whose bytes never do, measured before, while it waits and after.
RELAYED = """async ([b64, width, height]) => {
        const kept = T, bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0)), out = {};
        for (const end of ['came', 'lost']) {
            let let_go;
            const wait = new Promise((r) => { let_go = r; });
            T = { relay: true, api: async () => { await wait; if (end === 'lost') throw new Error('Made up.');
                                                  return new Response(bytes, { headers: { 'content-type': 'image/png' } }); } };
            const host = document.createElement('div'), under = document.createElement('p');
            host.style.width = '300px';
            host.append(renderFile({ id: 'f1', name: 'a.png', mimetype: 'image/png', size: 1, width, height }), under);
            const img = host.querySelector('img');
            const place = () => [img, under].map((e) => { const r = e.getBoundingClientRect(), t = host.getBoundingClientRect().top; return [r.width, r.top - t, r.bottom - t]; });
            document.body.append(host);
            const places = [place()];  // before the empty picture is in
            await img.decode();
            places.push(place());
            const src = img.getAttribute('src').slice(0, 5);
            const changed = new Promise((r) => new MutationObserver(r).observe(img, { attributes: true, attributeFilter: ['src'] }));
            let_go();
            await changed;
            if (end === 'came') await img.decode();
            places.push(place());
            const [first, ...later] = places.map((p) => JSON.stringify(p));
            const [w, top, bottom] = places[0][0];
            out[end] = { room: [w, bottom - top], moved: later.filter((p) => p !== first).length,
                         src: [src, (img.getAttribute('src') || '').slice(0, 5)], natural: img.naturalWidth };
            host.remove();
        }
        T = kept;
        return out;
    }"""


@pytest.mark.parametrize("w, h", [(640, 480), (30, 9)], ids=["large", "small"])
def test_a_picture_through_the_relay_keeps_its_room_too(app, w, h):
    """There the picture has no address until its bytes are in. One whose
    bytes never come says its name in the same room."""
    page, _stub, errors = app()
    page.wait_for_selector("html[data-placed]", state="attached")
    width = min(300, w + 2)
    room = [width, pytest.approx((width - 2) * h / w + 2, abs=0.5)]
    wait_for(lambda: page.evaluate(RELAYED, [base64.b64encode(png(w, h)).decode(), w, h]), equals={
        "came": {"room": room, "moved": 0, "src": ["data:", "blob:"], "natural": w},
        "lost": {"room": room, "moved": 0, "src": ["data:", ""], "natural": 0}})
    assert not errors, errors
