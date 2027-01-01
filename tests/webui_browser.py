"""The fixtures and helpers of the web app's browser tests.

The browser tests are in tests/test_webui_<area>.py, a file per area of the
app (Home beside the conversation, the thread, the composer, the relay, Settings, ...), so the
wall runs them side by side (tests/run_wall.py) and no file nears its time
limit; tests/test_webui.py holds the checks that need no browser. A file
imports what it uses from here, and with a fixture the fixtures it asks
for, since pytest finds a fixture by its name in the test's own module:

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from webui_browser import app, browser, stub_factory, wait_for  # noqa: E402,F401

`browser` is one Chromium per test file (each file that imports the
fixture holds its own, so several files also run in one pytest process);
`app(...)` opens the app on a fresh stub (tests/webui_stub_server.py) in a
fresh browser context, so no test sees another's storage, cookies or
service worker.

A stable test waits for what the person would see, with a web-first
assertion (`expect(...)`), never for a fixed time, and acts on an element
once the page has stopped moving it (CONTRIBUTING.md, Browser tests):
  - `echoed` after a post: the stub answers 0.3 s later (an eyes reaction,
    a reply and a check, as the bot does), and that answer moves the thread
    and draws the message again;
  - `first_drawn` before a step that holds an element: the app's first
    screen drawn and no call on its way;
  - `wait_for` on a stub's record (`stub.posts`, `stub.clicks`, ...): the
    page can show a click's effect before its request reaches the stub;
  - `wait_for` or `expect` on any read of the page an assert checks
    (tests/test_webui_waits.py), and `settled` once no call is on its way.
Under WEBUI_STRESS (tests/webui_stress.py) every page runs slower and the
stubs answer late.
"""
import inspect
import json
import re
import sys
import time
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import webui_stub_server as W  # noqa: E402


WEBUI = TESTS.parent / "botcore" / "botcore" / "chat" / "webui"


def read(name: str) -> str:
    return (WEBUI / name).read_text(encoding="utf-8")


def _function(src: str, name: str) -> str:
    """The source of one function of the worker's code, up to the next blank line."""
    start = src.index(f"function {name}(")
    return src[start:src.index("\n\n", start)]


# -- the browser, the stub and the app -------------------------------------

# Every context starts as a browser that has closed the welcome once, so it
# covers nothing; `new_context(welcome=True)` leaves it to show.
WELCOMED = "try { localStorage.setItem('tacitus-welcome-seen', '1'); } catch (e) {}"


# The stress mode (WEBUI_STRESS, CONTRIBUTING.md, Browser tests): the stubs
# answer late and out of order (webui_stub_server.stress_spec) and every page
# runs its CPU `cpu` times slower. Waits get three times their time, so what
# fails is a test or a page that reads too early, not a slow machine.
STRESS = W.stress_spec()
SLOW = 3 if STRESS else 1


def throttled(page):
    """`page`, its CPU slowed in the stress mode (Chromium's DevTools
    protocol); the session stays open with the page, or the setting ends."""
    if STRESS:
        cdp = page.context.new_cdp_session(page)
        cdp.send("Emulation.setCPUThrottlingRate", {"rate": STRESS["cpu"]})
        page.__dict__["_stress_cdp"] = cdp
    return page


def _no_route(page):
    """`page`, whose page.route refuses to run: the app registers its
    service worker, and once the worker controls the page a request it lets
    through to the network is no longer the page's, so a route on the page
    sees some requests and misses others, by the worker's timing (a held
    read that never comes). A test that routes the page's requests opens
    its context with service_workers="block"."""
    def refused(*_a, **_k):
        raise AssertionError('page.route misses what a service worker passes on: open this context '
                             'with service_workers="block" (app(context={"service_workers": "block"}))')
    page.route = refused
    return page


_PAGES = []  # the page made last: `wait_for` lets Playwright run through it


def _held(page):
    _PAGES[:] = [page]
    return page


def _let_run(ms):
    """Wait `ms` with Playwright running. Its sync API calls a test's own
    handlers (page.route, page.on) only while a Playwright call runs, so a
    plain sleep would wait for a request that sits undelivered."""
    if _PAGES:
        try:
            _PAGES[0].wait_for_timeout(ms)
            return
        except Exception:  # noqa: BLE001 - the page is closed, or another thread asks
            pass
    time.sleep(ms / 1000)


class _Context:
    """A browser context whose pages are throttled in the stress mode, and
    whose pages refuse page.route while a service worker may run."""

    def __init__(self, ctx, workers=True):
        self._c, self._workers = ctx, workers

    def new_page(self):
        page = _held(throttled(self._c.new_page()))
        return _no_route(page) if self._workers else page

    def __getattr__(self, name):
        return getattr(self._c, name)


class _Browser:
    def __init__(self, b):
        self._b = b

    def new_context(self, welcome=False, **kw):
        ctx = self._b.new_context(**kw)
        if not welcome:
            ctx.add_init_script(WELCOMED)
        return _Context(ctx, workers=kw.get("service_workers", "allow") != "block")

    def new_page(self, **kw):
        page = _held(throttled(self._b.new_page(**kw)))
        return _no_route(page) if kw.get("service_workers", "allow") != "block" else page

    def __getattr__(self, name):
        return getattr(self._b, name)


@pytest.fixture(scope="module")
def browser():
    sync_api = pytest.importorskip("playwright.sync_api")
    if STRESS:
        sync_api.expect.set_options(timeout=5000 * SLOW)
    try:
        pw = sync_api.sync_playwright().start()
    except Exception as e:  # noqa: BLE001 - no driver on this machine
        pytest.skip(f"playwright cannot start: {e}")
    try:
        b = pw.chromium.launch()
    except Exception as e:  # noqa: BLE001 - no browser installed
        pw.stop()
        pytest.skip(f"no chromium for playwright: {e}")
    yield _Browser(b)
    b.close()
    pw.stop()


@pytest.fixture
def stub_factory():
    import webui_stub_server as W
    made = []

    def make(**kw):
        server, stub = W.serve(0, **kw)
        made.append((server, stub))
        return f"http://127.0.0.1:{server.server_address[1]}/chat/", stub
    yield make
    for server, stub in made:
        W.stop(server, stub)


@pytest.fixture
def app(browser, stub_factory):
    """(page, stub, errors) for the app on a fresh stub; errors collects
    page errors and console errors (a CSP refusal among them)."""
    contexts = []

    def open_app(viewport=None, init=None, context=None, welcome=False, setup=None, **kw):
        url, stub = stub_factory(**kw)
        if setup:  # the stub as the test wants it before the page reads it: the first draw is the one checked
            setup(stub)
        ctx = browser.new_context(welcome=welcome, viewport=viewport or {"width": 1280, "height": 800}, **(context or {}))
        contexts.append(ctx)
        if init:
            ctx.add_init_script(init)
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: m.type == "error" and errors.append(_said(m)))
        page.goto(url)
        return page, stub, errors
    yield open_app
    for ctx in contexts:
        ctx.close()


def _said(m) -> str:
    """A console error's words; the address a failed load asked for goes to
    the output, which a failing test shows."""
    url = (m.location or {}).get("url", "")
    if url and m.text.startswith("Failed to load resource"):
        print(f"console error: {m.text} {url}", flush=True)
    return m.text


_ANY = object()


def wait_for(fn, timeout=5.0, *, equals=_ANY, msg=None):
    """fn's first true answer (with `equals`, its first answer equal to
    that), asked every 20 ms for `timeout` seconds; an answer that raises
    counts as not yet. A read of the page or of a stub's record that an
    assert checks goes in here (tests/test_webui_waits.py): the page draws
    after an answer comes, and a request the page sends after a click can
    land after the click's own check in the page. Playwright runs between
    two looks, so fn may read what a page.route handler wrote. A timeout
    names fn, its last answer or error, and `msg`."""
    timeout *= SLOW
    end = time.time() + timeout
    got, err = None, None
    while True:
        try:
            got, err = fn(), None
            if (got == equals) if equals is not _ANY else got:
                return got
        except Exception as e:  # noqa: BLE001 - not drawn yet (an empty list, a row not there)
            err = e
        if time.time() >= end:
            break
        _let_run(20)
    try:
        what = inspect.getsource(fn).strip()
    except (OSError, TypeError):
        what = repr(fn)
    last = f"raised {err!r}" if err is not None else f"answered {got!r}" + (
        f", not {equals!r}" if equals is not _ANY else "")
    raise AssertionError(f"timed out after {timeout} s waiting for: {what}\n  last {last}"
                         + (f"\n  {msg}" if msg is not None else "")) from err


def key_of(stub, title):
    """The key of the stub's thread whose first message starts with `title`
    (its card's title in the list): from the test's own data, not the page."""
    return next(m["thread_key"] for m in stub.messages if m["text"].startswith(title))


def open_thread(page, title):
    """Opens, beside Home, the thread whose first message starts with
    `title`, as a tap on its row in its channel does (docs/webchat.md,
    Threads): the conversation slid up first on a narrow screen; a thread of
    another place opens through its address, as a link to it does."""
    from playwright.sync_api import expect
    wait_for(lambda: page.evaluate("S.ready && S.placed"))
    if not page.evaluate("talkShown()"):
        talk(page)
    at = page.evaluate("""(t) => inThread() ? -1 : [...document.querySelectorAll('#messages .trow')].findIndex((r) =>
        threadTitle(((S.threads.get(S.channel) || {}).list || []).find((p) => threadOf(p) === r.dataset.thread)).includes(t))""", title)
    if at >= 0:
        page.locator("#messages .trow").nth(at).locator(".rline").click()
    else:
        key = wait_for(lambda: page.evaluate("""async (t) => {
            for (const c of S.channels) {
              if (!S.threads.has(c.id) || S.threads.get(c.id).loading) await loadThreads(c.id);
              const p = (S.threads.get(c.id).list || []).find((x) => threadTitle(x).includes(t));
              if (p) return [c.id, threadOf(p)];
            }
            return null; }""", title))
        page.evaluate("([c, k]) => goTo(hashFor(c, k))", key)
    expect(page.locator("#thread-title")).to_contain_text(title)
    page.wait_for_selector("#messages .msg")


def talk(page) -> None:
    """Bring chat into view if Today was opened."""
    from playwright.sync_api import expect
    if page.evaluate("$('today-tray').open"):  # one on its way out is closed
        page.locator("#today-close").click()
    expect(page.locator("#composer")).to_be_visible()
    settled(page)


def project_row(page, room=None, name=None):
    """The Projects menu open; the row of a room id, of a name, or Everything's (the first)."""
    if not page.locator("#explorer[open]").count():
        page.click("#all-rooms")
    if room:
        return page.locator(f"#ex-list .ex-row[data-room='{room}']")
    return (page.locator("#ex-list .ex-row", has=page.locator(".f-title", has_text=name)) if name else page.locator("#ex-list .ex-row")).first


def pick(page, name=None, room=None):
    """Pick a project as a tap on its row in the Projects menu does; none: Everything."""
    from playwright.sync_api import expect
    project_row(page, room, name).click()
    expect(page.locator("#explorer")).to_be_hidden()


def room_menu(page, room=None, name=None):
    """A project's options, from its row in the Projects menu."""
    project_row(page, room, name).locator(".ex-menu").click()
    page.wait_for_selector("#room-menu[open]")


def to_channel(page):
    """Back from an open thread to its channel, as the row back does; the
    channel's box then starts a thread."""
    from playwright.sync_api import expect
    wait_for(lambda: page.evaluate("S.ready && S.placed"))
    if not page.evaluate("talkShown()"):
        talk(page)
    if page.evaluate("inThread()"):
        page.click("#to-channel")
    expect(page.locator("#to-channel")).to_be_hidden()
    expect(page.locator("#messages")).to_be_visible()


def settled(page):
    """Once no call the page made is on its way (the app counts them in
    <html data-calls>: 0 once every answer is in and what it brought is
    drawn), and two animation frames on, by when the page has dispatched
    the scroll events and resize observations of that draw. It does not
    wait for what has not started: an event the stub sends next, or a read
    the page makes 300 ms after an event (homeSoon, recentSoon); wait for
    what that draws with expect(...)."""
    from playwright.sync_api import expect
    expect(page.locator("html")).to_have_attribute("data-calls", "0")
    frames(page)


def frames(page):
    """Two animation frames from now."""
    page.evaluate("() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)))")


# How many new messages the page holds, for page.evaluate: the screen shows dots and words.
NEW = "[...S.unread.keys()].reduce((n, k) => n + countOf(k), 0)"


def first_drawn(page):
    """Once the app has drawn its first screen (the colours, Home and the
    conversation beside it) and no call is on its way: a step that holds an
    element (scroll_into_view_if_needed, a bounding box) waits for this."""
    wait_for(lambda: page.evaluate("S.ready && S.placed"))
    settled(page)


def echoed(page, stub, text):
    """The owner's message `text` once the stub's answer to it shows, and
    its locator. The stub answers a post 0.3 s later: an eyes reaction, the
    bot's reply (which scrolls the thread to its end, and a scroll closes an
    open strip) and a check (which draws the message again). A test that
    acts on the message before then races that answer."""
    from playwright.sync_api import expect
    m = wait_for(lambda: next((x for x in stub.messages if x["author"] == "owner" and x["text"] == text
                               and x.get("reactions") == ["white_check_mark"]), None))
    msg = page.locator(f"#messages .msg[data-id='{m['id']}']")
    expect(msg.locator(".chip[title=':white_check_mark:']")).to_be_visible()
    settled(page)
    return m, msg


# Records each class of the live dot and each text of the Settings line.
WATCH_LIVE = """() => { window.__live = []; window.__line = [];
    new MutationObserver(() => __live.push($('live').className)).observe($('live'), { attributes: true });
    new MutationObserver(() => __line.push($('settings-conn').textContent))
        .observe($('settings-conn'), { childList: true, characterData: true, subtree: true }); }"""


# document.hidden and visibilityState as a test sets them; __hide(on) changes both and says so.
FAKE_HIDDEN = """() => { window.__hidden = false;
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => window.__hidden });
    Object.defineProperty(document, 'visibilityState', { configurable: true,
        get: () => (window.__hidden ? 'hidden' : 'visible') });
    window.__hide = (on) => { window.__hidden = on; document.dispatchEvent(new Event('visibilitychange')); }; }"""


SUBS = [{"id": "s1", "host": "push.example.com", "created_at": 1767225600, "last_seen": None, "last_ok": None, "failures": 0},
        {"id": "s2", "host": "notifications.a-long-made-up-push-service.example.org", "created_at": 1767312000,
         "last_seen": None, "last_ok": None, "failures": 0}]


# The controls a finger presses, and the ones under 44px of the visible ones.
SMALL_TARGETS = """() => [...document.querySelectorAll(
    'button, select, textarea, summary, a.thread-item, label.toggle')].filter((el) => {
  const r = el.getBoundingClientRect();
  if (!r.width || getComputedStyle(el).visibility === 'hidden' || r.bottom < 0 || r.top > innerHeight) return false;
  return r.height < 44 || (el.classList.contains('icon') && r.width < 44);
}).map((el) => `${el.tagName} ${el.id || el.className} ${Math.round(el.getBoundingClientRect().height)}`)"""


SIDEWAYS = "[document.documentElement.scrollWidth - innerWidth, $('messages').scrollWidth - $('messages').clientWidth]"


# -- shared by several areas --------------------------------------------------

PHONE = {"viewport": {"width": 390, "height": 844},
         "context": {"has_touch": True, "is_mobile": True, "device_scale_factor": 3}}


SIZES = pytest.mark.parametrize("size", ["phone", "desktop"])


def open_devices(page):
    """Settings, then Devices: the "Add a device" dialog, the menu closed."""
    page.click("#open-settings")
    page.click("#pair-phone")


# What Action requests says it is for, above its requests and as its empty note.
DM_NOTE = "Drafts, meetings and other requests wait here for your tap. Nothing goes out until you tap Send or Create."


def _request(stub, title="Send this reply?", at=None, event="card", **card):
    """A card in the DM that waits for a tap, as the bot posts one."""
    import webui_stub_server as W
    return stub.add(W.DM, "", kind="card", at=at, event=event, card={
        "kind": "send", "title": f":lock: *{title}*", "fields": [], "lines": [], "body": "Tuesday works.",
        "quoted": "", "actions": [{"id": "send", "label": "Send", "value": "s", "style": "primary", "word": "send"}],
        "select": None, "block_id": "", "footer": "", "fallback_text": title, "thread_ts": "",
        "ea_channel": W.MAIN, "content_fingerprint": "", "no_default": False, **card})


def reply_quiet(value) -> list[dict]:
    """The two quiet choices of every Replies row card, as the bot posts
    them on the web chat (ea-chat-bot._reply_quiet): Later, a day from
    tomorrow to a year on that starts three days on, and No reply needed."""
    from datetime import date, timedelta
    day = lambda n: (date.today() + timedelta(days=n)).isoformat()  # noqa: E731
    return [{"id": "reply_skip", "label": "Later", "value": value, "style": "", "word": "later",
             "ask": "The day it comes back", "date": {"min": day(1), "max": day(366), "proposed": day(3)}},
            {"id": "reply_not_needed", "label": "No reply needed", "value": value, "style": "danger",
             "word": "no reply needed", "ask": ""}]


# Chrome's install offer, as a page sees it.
FAKE_PROMPT = """() => {
    window.__prompted = window.__prompted || 0;
    const e = new Event('beforeinstallprompt', { cancelable: true });
    e.prompt = () => { window.__prompted += 1; return Promise.resolve({ outcome: 'accepted' }); };
    e.userChoice = Promise.resolve({ outcome: 'accepted', platform: 'web' });
    dispatchEvent(e);
    return e.defaultPrevented;
}"""


# iOS's keyboard shrinks the visual viewport and leaves the layout alone;
# a stand-in visualViewport the test resizes.
FAKE_VIEWPORT = """(() => {
    const vv = new EventTarget();
    Object.assign(vv, { width: 390, height: 844, scale: 1, offsetTop: 0, offsetLeft: 0, pageTop: 0, pageLeft: 0 });
    Object.defineProperty(window, 'visualViewport', { get: () => vv, configurable: true });
    window.__vv = vv;
})();"""


def _worker_state(page, name):
    """One entry of the service worker's state (the trusted manifest, a
    refusal), as the page reads it from Cache Storage."""
    return page.evaluate("""async (name) => {
        const scope = (await navigator.serviceWorker.ready).scope;
        const hit = await (await caches.open('tacitus-webchat-v3-bundle')).match(new URL(`__bundle/${name}`, scope).href);
        return hit ? hit.json() : null;
    }""", name)


# -- the relay (docs/webchat-relay.md) -----------------------------------

ROOT = TESTS.parent


# Texts and the sha256 of each code's rows ("0"/"1", one row per line), as
# qr.js draws them. Each matched an independent encoder module for module
# (same mask) when pinned; versions 2, 7 (version information), 17 (the size
# of a pairing link) and 21.
QR_BASE = "https://host.example.test/chat/#tr1=" + "abcdefghijklmnopqrstuvwxyz0123456789-_" * 30


QR_PINNED = {
    20: ("4be9aa8f8e1321eecfe7179f523e9698365caa11ecc03bf98490d9106827193b", True),
    120: ("c3a6af83ee8ed179950024eafdf0f5322aea3e66580f20acd0cc95157a2be475", True),
    460: ("3e2c2f45d89bf51d44cb1a20b00cf48446ebe49148f275cc38c70bcf83c27349", False),
    700: ("ceb0b5e0444cb4410746dcac8d79256ee1eb57e4661c506ec4414897e1253ebc", True),
}


def _free_port() -> int:
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def relay_bot(tmp_path):
    """A relay server (serving the app on its own origin too) and the real
    web front end, whose relay block names it."""
    yield from _relay_bot(tmp_path, WEBUI)


def _relay_bot(tmp_path, static, webui=WEBUI):
    pytest.importorskip("cryptography")
    sys.path.insert(0, str(ROOT / "relay"))
    sys.path.insert(0, str(ROOT / "botcore"))
    import threading
    import relay_server as rs
    from botcore.chat.web_frontend import WebFrontend
    relay = rs.Relay(rs.Limits(keepalive=0.5, client_timeout=15), log=lambda line: None)
    rsrv = rs.RelayHTTPServer(("127.0.0.1", 0), relay, str(static))
    threading.Thread(target=rsrv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    rbase = f"http://127.0.0.1:{rsrv.server_address[1]}"
    port = _free_port()
    public = f"http://127.0.0.1:{port}/chat"
    fe = WebFrontend({"port": port, "public_url": public,
                      "relay": {"url": rbase, "wait": 1}},
                     store_path=tmp_path / "priv" / "webchat.sqlite", webui_dir=webui,
                     trusted_config=True)
    fe.poll_s = fe.pair_delay_s = 0.05
    if webui != WEBUI:
        fe.bundle_check_s = 3600
    got = []
    fe.registry.event("message")(got.append)
    fe.registry.action("approve_send")(got.append)
    fe.start()
    wait_for(lambda: fe.relay is not None and fe.relay.connected, 10)
    yield {"fe": fe, "relay": relay, "rbase": rbase, "public": public, "got": got, "webui": webui}
    fe.stop()
    rsrv.shutdown()
    rsrv.server_close()


def _send_card(fe):
    from botcore.chat.cards import CardAction, ConfirmationCard
    card = ConfirmationCard(kind="send", title=":lock: Send this draft?", body="Hello there.",
                            actions=[CardAction("approve_send", "Send", {"t": 1}, "primary", "send"),
                                     CardAction("cancel_send", "Cancel", {"t": 1}, "", "cancel")])
    return fe.post_card("dm", card)


def _owner_context(browser, fe, contexts, workers=False):
    """A browser context signed in to the web chat as the owner (on the
    tailnet the identity header does this; here the pairing cookie)."""
    ctx = browser.new_context(service_workers="allow" if workers else "block")
    contexts.append(ctx)
    ctx.add_cookies([{"name": "ea_web", "value": fe.pair_token(), "domain": "127.0.0.1",
                      "path": "/chat", "httpOnly": True, "sameSite": "Strict"}])
    return ctx


def _pair_and_approve(browser, relay_bot, contexts, workers=False):
    """The owner opens "Add a device" on the tailnet (Another phone, on a
    computer); the phone, on the
    tailnet too and signed in, opens the link and shows its code; the owner
    approves the phone whose code matches; then the phone leaves the
    tailnet. The phone runs the service worker when `workers`. (owner page,
    phone page, phone errors, URLs the phone asked)."""
    from playwright.sync_api import expect
    fe = relay_bot["fe"]
    tail = _owner_context(browser, fe, contexts).new_page()
    tail.goto(relay_bot["public"] + "/")
    open_devices(tail)
    expect(tail.locator("#phone-devices")).to_contain_text("No device is set up yet.")
    expect(tail.locator("#phone-self")).to_contain_text("This browser is not set up yet.")
    expect(tail.locator("#way-phone")).to_have_attribute("aria-pressed", "true")
    link = wait_for(lambda: tail.input_value("#phone-link"), 10)
    assert link.startswith(relay_bot["public"] + "/#tr2=")
    # The phone the owner holds has no second screen to scan from: "This
    # computer" ("This phone" on a phone) pairs this very browser from the
    # same link, with no navigation.
    expect(tail.locator("#way-here")).to_have_text("This computer")
    tail.click("#way-here")
    expect(tail.locator("#phone-here")).to_be_visible()
    wait_for(lambda: tail.input_value("#phone-link"), equals=link)  # the same pairing serves both ways
    tail.evaluate("() => { window.__paired = []; pairFromLink = (k, t, s) => { window.__paired.push([k, t, s]); }; }")
    tail.click("#phone-here")
    wait_for(lambda: tail.evaluate("window.__paired"), equals=[["tr2", link.split("#tr2=")[1], True]])
    wait_for(lambda: not tail.evaluate("document.getElementById('phone').open"))
    open_devices(tail)
    link = wait_for(lambda: tail.input_value("#phone-link"), 10)
    expect(tail.locator("#phone-note")).to_contain_text("Never send this link through chat or mail.")
    # The canvas holds the code of exactly that link, module for module.
    wait_for(lambda: tail.evaluate("""(link) => {
        const grid = QR.encode(link);
        const g = $('phone-qr').getContext('2d');
        let bad = 0;
        grid.forEach((row, y) => row.forEach((on, x) => {
            const px = g.getImageData((x + 4) * 4 + 2, (y + 4) * 4 + 2, 1, 1).data[0];
            if ((px < 128) !== on) bad++;
        }));
        return bad;
    }""", link), equals=0)

    ctx = _owner_context(browser, fe, contexts, workers)
    page = ctx.new_page()
    errors, asked = [], []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("request", lambda r: asked.append(r.url))
    page.goto(link)
    expect(page.locator("#relay-note")).to_contain_text("waits for approval", timeout=15000)
    assert "tr2=" not in page.url
    shown = wait_for(lambda: re.search(r"code (\d{3} \d{3})", page.inner_text("#relay-note")).group(1))
    # The owner's list shows the new phone under the same code, and the DM says so.
    row = tail.locator("#phone-devices li", has_text="waits for approval")
    expect(row).to_contain_text(f"code {shown}", timeout=10000)
    assert [d["pending"] for d in fe.relay.devices()] == [True]
    dm = [m["text"] for m in fe.store.threads("dm", 50, None)]
    assert any(shown in t for t in dm), dm
    row.locator("button", has_text="Approve").click()
    expect(tail.locator("#phone-devices")).not_to_contain_text("waits for approval", timeout=10000)
    assert [d["pending"] for d in fe.relay.devices()] == [False]
    # The paired browser's own dialog says it is set up, under its code; the
    # device is named by what it is (a browser, not a home-screen app).
    open_devices(page)
    expect(page.locator("#phone-self")).to_contain_text(f"This browser is set up (code {shown}).")
    assert fe.relay.devices()[0]["name"].endswith(" browser")
    page.keyboard.press("Escape")
    # Off the tailnet now, with the app still open: the bot's own API is out
    # of reach. The next call fails on the network, picks the relay and goes
    # again; the event stream follows.
    ctx.route(re.compile(r".*/chat/api/.*"), lambda route: route.abort())
    wait_for(lambda: page.evaluate("() => call('GET', '/channels').then((rows) => rows.length)") >= 1)
    wait_for(lambda: page.evaluate("() => T.relay") is True)
    expect(page.locator("#live.on")).to_be_attached(timeout=15000)
    page.reload()
    page.wait_for_selector("html[data-placed]", state="attached", timeout=15000)  # the app drew its first screen
    expect(page.locator("#live.on")).to_be_attached(timeout=10000)
    # The app says which path it is on, with the way back; a tap puts the note away.
    expect(page.locator("#relay-note")).to_contain_text("On the away-from-home connection. Some buttons need your own network.")
    expect(page.locator("#relay-note button")).to_have_text("Try my own network")
    page.locator("#relay-note").click(position={"x": 6, "y": 6})
    expect(page.locator("#relay-note")).to_be_hidden()
    return tail, page, errors, asked


API = re.compile(r".*/chat/api/.*")

# Made-up answers for the Home and Models pages: each read is counted, and waits while `__hold` is set; `__drawn`
# counts the answers the page has had time to draw. With `__first` set, the first read fails: at once ('fails'), or
# when the test sets it to that ('open' until then); `__failed` says that the page has had time to hear it.
SETTINGS_READS = """() => { window.__reads = 0; window.__drawn = 0; window.__hold = false; window.__first = ''; window.__failed = false; const real = call;
  const answers = {
    '/settings/home': () => ({}),
    '/settings/sky': () => ({ weather: true, place: { name: 'Saved place', lat: 1, lon: 2 }, following: `Read ${__reads}` }),
    '/settings/routing': () => ({ local: { configured: false, detail: `Read ${__reads}` }, values: ['local', 'hosted'], hosted_names: {},
      simple: { choices: [], line: '' }, presets: [{ name: 'p1', label: 'Preset one', note: '' }], preset_now: '',
      rows: Array.from({ length: 40 }, (_, i) => ({ task: `t${i}`, label: `Made-up task ${i}`, value: 'local', allowed: ['local', 'hosted'],
        hosted_allowed: [], hosted: 'm', what: 'A made-up task.', help: `Made-up help ${i}`, effective: 'local', why: 'made up' })) }) };
  call = async (m, p, ...r) => {
    if (!answers[p]) return real(m, p, ...r);
    if (p !== '/settings/home') __reads += 1;
    if (__first && p !== '/settings/home' && __reads === 1) {
      while (__first !== 'fails') await new Promise((ok) => setTimeout(ok, 20));
      setTimeout(() => { __failed = true; }, 100);
      throw new Error('a made-up failure');
    }
    const d = answers[p]();
    while (__hold) await new Promise((ok) => setTimeout(ok, 20));
    if (p !== '/settings/home') setTimeout(() => { __drawn += 1; }, 100);
    return d;
  }; }"""


@pytest.fixture
def away_settings(browser, relay_bot):
    """A page on the away-from-home connection with SETTINGS_READS in place,
    and the move back to the owner's network."""
    contexts = []
    _tail, page, errors, _asked = _pair_and_approve(browser, relay_bot, contexts)
    page.evaluate("() => { tryDirect.steps = [3600000]; PATH.tries = 0; watchDirect(); }")  # no try of its own
    wait_for(lambda: page.evaluate("[T.relay, PATH.ui]"), equals=[True, True])
    page.evaluate(SETTINGS_READS)

    def move():
        page.context.unroute(API)
        page.evaluate("window.dispatchEvent(new Event('online'))")
        wait_for(lambda: page.evaluate("T.relay") is False, 15)
        wait_for(lambda: page.evaluate("__reads"), equals=2)

    page.click("#open-settings")
    yield page, move
    for c in contexts:
        c.close()
    assert not errors, errors


def _kept(page, name):
    """The service worker's copy of one file of the app, as text; None without one."""
    return page.evaluate("""async (name) => {
        const hit = await (await caches.open('tacitus-webchat-v3')).match(name === 'index.html' ? './' : name);
        return hit ? hit.text() : null;
    }""", name)


# -- a request's card on Home (Home beside the conversation) -------------

def request_home(app, size="desktop", workers=True):
    """The app on Home as the bot builds it, at a phone's width or a
    computer's; with `workers` False no service worker runs, for a test
    that routes the page's requests (_no_route)."""
    import home_fixtures as F
    import webui_stub_server as W
    kw = PHONE if size == "phone" else {}
    ctx = {**kw.get("context", {}), "timezone_id": F.ZONE_NAME, **({} if workers else {"service_workers": "block"})}
    return app(viewport=kw.get("viewport"), context=ctx, home=F.payload("normal", dm=W.DM, main=W.MAIN),
               home_src=lambda tz: F.sources("normal", dm=W.DM, main=W.MAIN))


def card_block(stub, card) -> dict:
    """{"req": the card's block as the bot gives it} (the stub's own Action
    requests), which a request item's read carries; {} when it lists none."""
    got = stub.requests()
    block = next((r for r in got["waiting"] + got["done"] if r["id"] == card["id"]), None)
    return {"req": block} if block else {}


def open_today(page):
    """Open the Today tray on a narrow screen (a tray on its way out is closed)."""
    from playwright.sync_api import expect
    if page.evaluate("!docked()"):
        if not page.evaluate("$('today-tray').open"):
            page.locator("#today-peek").click()
        expect(page.locator("#today-tray[open]")).to_be_visible()


def finger(page):
    """One finger on a touch screen, as the browser itself gets it: its
    touch events, the page's own scroll under it and the click a tap ends
    in. The answer's `touch(x, y)` puts it down, or moves it there when it
    is down; `touch()` lifts it. Each step comes `ms` after the one before
    on the events' own clock (a finger's moves come about 16 ms apart), so
    a slow drag, a flick and a finger that rests before it lifts need no
    sleep."""
    cdp = page.context.new_cdp_session(page)
    at = {"down": False, "t": 0.0}

    def touch(x=None, y=None, ms=16):
        kind = "touchEnd" if x is None else "touchMove" if at["down"] else "touchStart"
        at.update(down=x is not None, t=(at["t"] if at["down"] else max(at["t"], page.evaluate("Date.now()") / 1000)) + ms / 1000)
        cdp.send("Input.dispatchTouchEvent", {"type": kind, "timestamp": at["t"],
                                              "touchPoints": [] if x is None else [{"x": x, "y": y}]})
    return touch


def open_item(page, ref):
    """Open a Today row and wait for its thread in the chat pane."""
    from playwright.sync_api import expect
    row = page.locator(f".h-block[data-ref='{ref}'] > a")
    if page.evaluate("!docked() && !$('today-tray').open") and page.locator("#item").is_visible():
        page.click("#item-back")  # a phone: another item's thread has the screen (its tray may still slide out), Back shows the list
        expect(page.locator("#today-tray")).to_be_visible()
    open_today(page)
    row.click()
    pane = page.locator("#item")
    expect(pane.locator(f".i-ctx[data-item='{ref}']")).to_be_visible()
    expect(pane.locator("[data-part='brief'] .h-quiet")).to_have_count(0)
    return pane


def open_on_home(page, stub, card):
    """Home's first item names `card`, as the bot's Home lists a request that
    waits, and is opened: its thread on the right, the card in it."""
    from playwright.sync_api import expect
    import home_fixtures as F
    import webui_stub_server as W
    href = f"#/{W.DM}/{card['thread_key']}/{card['id']}"
    p = F.payload("normal", dm=W.DM, main=W.MAIN)
    p["left"][0]["href"] = href
    stub.set_home(p)
    stub.items["request:w41"] = {**stub.real.item("request:w41"), "goto": href, **card_block(stub, card)}
    open_today(page)
    item = page.locator(".h-main .h-block").first
    expect(item.locator(".h-item")).to_be_visible()
    wait_for(lambda: page.evaluate(f"Boolean(reqOf({href!r}))"))
    pane = open_item(page, "request:w41")
    expect(pane.locator(".h-req .card")).to_be_visible()
    return pane


def open_dm_topic(page, m):
    """The topic of the DM that holds card `m`, opened beside Home (a bot
    with no Home to list it, or its card as the thread shows it): the
    card's message."""
    from playwright.sync_api import expect
    page.evaluate(f"goTo(hashFor({json.dumps(m['channel'])}, {json.dumps(m['thread_key'])}))")
    msg = page.locator(f"#messages .msg[data-id='{m['id']}']")
    expect(msg).to_be_visible()
    return msg
