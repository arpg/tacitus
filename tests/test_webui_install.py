"""The web app in a browser: installing on a phone, links and notifications.

iOS Safari shows the install line until it is hidden, the installed app
shows none, Chrome offers its button; permalinks and links to the bot's
own address stay in the app, other links open outside; a tapped
notification routes the open window; the composer stays above the
keyboard; and the service worker caches no API response.

The browser fixtures (one Chromium per file, a fresh context and stub per
test) and the helpers more than one file uses are in tests/webui_browser.py;
tests/test_webui.py holds the checks that need no browser.
"""
import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from webui_browser import (  # noqa: E402,F401  (the fixtures and helpers)
    FAKE_PROMPT, FAKE_VIEWPORT, SIDEWAYS, SMALL_TARGETS, _function, app, browser, open_thread, read, stub_factory,
    wait_for,
)


def _home():
    """Home as the bot builds it: the install line sits at its top."""
    import home_fixtures as F
    import webui_stub_server as W
    return F.payload("normal", dm=W.DM, main=W.MAIN)


# -- installing on a phone -------------------------------------------------

# navigator.standalone exists on iOS only: false in Safari, true in the app
# opened from the Home Screen.
IOS_SAFARI = "Object.defineProperty(Navigator.prototype, 'standalone', { get: () => false, configurable: true });"


IOS_APP = "Object.defineProperty(Navigator.prototype, 'standalone', { get: () => true, configurable: true });"


def test_ios_safari_shows_the_install_line_until_it_is_hidden(app):
    from playwright.sync_api import expect
    page, stub, errors = app(viewport={"width": 390, "height": 844}, init=IOS_SAFARI, home=_home())
    page.wait_for_selector("html[data-placed]", state="attached")
    line = page.locator("#install")
    expect(line).to_be_in_viewport()
    expect(page.locator("#install-text")).to_have_text("Tap Share, then Add to Home Screen, so notifications work.")
    expect(page.locator("#install-btn")).to_be_hidden()
    page.click("#install-close")
    expect(line).to_be_hidden()
    expect(page.locator("#open-settings")).to_be_visible()  # Settings keeps its row on installing
    wait_for(lambda: abs(page.evaluate("Number(localStorage.getItem('tacitus-install-hidden'))") / 1000 - time.time()) < 60)
    page.reload()
    page.wait_for_selector("html[data-placed]", state="attached")
    wait_for(lambda: page.evaluate("Boolean(S.home)"))
    expect(line).to_be_hidden()
    # Thirty days on, it is back.
    page.evaluate("localStorage.setItem('tacitus-install-hidden', String(Date.now() - 31 * 864e5))")
    page.reload()
    page.wait_for_selector("html[data-placed]", state="attached")
    expect(line).to_be_visible()
    assert not errors, errors


def test_the_installed_app_shows_no_install_line(app):
    from playwright.sync_api import expect
    page, stub, errors = app(init=IOS_APP, home=_home())
    page.wait_for_selector("html[data-placed]", state="attached")
    page.evaluate(FAKE_PROMPT)
    wait_for(lambda: page.evaluate("Boolean(S.home)"))
    expect(page.locator("#install")).to_be_hidden()
    assert not errors, errors


def test_chrome_offers_an_install_button(app):
    from playwright.sync_api import expect
    page, stub, errors = app(home=_home())
    page.wait_for_selector("html[data-placed]", state="attached")
    line, button = page.locator("#install"), page.locator("#install-btn")
    expect(line).to_be_hidden()  # not iOS, and no offer from the browser yet
    assert page.evaluate(FAKE_PROMPT) is True  # settled: the offer answers as it is dispatched; the app's line replaces Chrome's own banner
    expect(button).to_be_visible()
    expect(page.locator("#install-text")).to_have_text("Install Tacitus as an app.")
    button.click()
    wait_for(lambda: page.evaluate("window.__prompted"), equals=1)
    expect(line).to_be_hidden()
    # A later offer shows the line again; hidden, it stays hidden.
    page.evaluate(FAKE_PROMPT)
    expect(button).to_be_visible()
    page.click("#install-close")
    expect(line).to_be_hidden()
    page.evaluate(FAKE_PROMPT)
    expect(line).to_be_hidden()
    wait_for(lambda: page.evaluate("window.__prompted"), equals=1)
    assert not errors, errors


def test_on_a_phone_an_open_conversation_has_no_install_line_over_its_header(app):
    """On a phone the install line stands over the list. An open
    conversation is one row, its own header at the top of the screen: the
    line is hidden there and is back with the list."""
    from playwright.sync_api import expect
    page, stub, errors = app(viewport={"width": 382, "height": 678}, context={"has_touch": True, "is_mobile": True}, home=_home())
    page.wait_for_selector("html[data-placed]", state="attached")
    line = page.locator("#install")
    page.evaluate(FAKE_PROMPT)  # the browser's offer: the line shows
    expect(line).to_be_visible()
    open_thread(page, "Draft a reply")
    expect(line).to_be_hidden()
    wait_for(lambda: page.evaluate("Math.round($('thread').querySelector('.bar').getBoundingClientRect().top)"), equals=0)
    page.click("#to-channel")
    expect(line).to_be_visible()
    assert not errors, errors


# What a browser says it is (navigator.userAgent): Safari and Firefox on a Mac.
MAC_SAFARI = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/605.1.15 (KHTML, like Gecko) "
              "Version/17.5 Safari/605.1.15")
MAC_FIREFOX = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14.5; rv:128.0) Gecko/20100101 Firefox/128.0"


@pytest.mark.parametrize("where, agent, init, says", [
    ("chrome", None, None, "Open Chrome's menu (⋮) at the top right, then Cast, save, and share, then Install."),
    ("safari", MAC_SAFARI, None, "In the menu bar, choose File, then Add to Dock."),
    ("firefox", MAC_FIREFOX, None, "Firefox does not install apps. Open this page in Chrome, Edge or Safari to install it."),
    ("ios", None, IOS_SAFARI, "Tap Share, then Add to Home Screen."),
    ("installed", None, IOS_APP, "Already installed: you are using the app."),
])
def test_settings_always_says_how_to_install_in_this_browser(app, where, agent, init, says):
    """Settings has a row on installing that is always there, whatever the
    line on Home does: where the browser offers no prompt, the steps in
    that browser's words (Chrome's menu, Safari's Add to Dock, Share on an
    iPhone); in the installed app, that it is installed."""
    from playwright.sync_api import expect
    page, stub, errors = app(init=init, context={"user_agent": agent} if agent else None)
    page.wait_for_selector("html[data-placed]", state="attached")
    if where == "ios":
        page.evaluate("localStorage.setItem('tacitus-install-hidden', String(Date.now()))")
        page.reload()
        page.wait_for_selector("html[data-placed]", state="attached")
        expect(page.locator("#install")).to_be_hidden()  # Home's line hidden for 30 days
    page.click("#open-settings")
    expect(page.locator("#install-row .s-label")).to_have_text("Install as an app")
    expect(page.locator("#install-how")).to_have_text(says)
    expect(page.locator("#install-go")).to_be_hidden()
    assert not errors, errors


def test_settings_offers_the_browsers_install_prompt_while_the_line_on_home_is_hidden(app):
    """Where the browser offers its own prompt, the row in Settings is an
    Install button that opens it, even while Home's line is hidden;
    once used, the row gives the steps in the browser's menu instead."""
    from playwright.sync_api import expect
    page, stub, errors = app(viewport={"width": 382, "height": 760},
                             context={"has_touch": True, "is_mobile": True})
    page.wait_for_selector("html[data-placed]", state="attached")
    page.evaluate("localStorage.setItem('tacitus-install-hidden', String(Date.now()))")
    page.reload()
    page.wait_for_selector("html[data-placed]", state="attached")
    page.evaluate(FAKE_PROMPT)  # the browser's offer, which the app takes in place of its own banner
    expect(page.locator("#install")).to_be_hidden()
    page.click("#open-settings")
    go = page.locator("#install-go")
    expect(go).to_be_visible()
    expect(page.locator("#install-how")).to_have_text("Opens in a window of its own, with its own icon.")
    wait_for(lambda: page.evaluate(SMALL_TARGETS), equals=[])
    wait_for(lambda: page.evaluate(SIDEWAYS)[0], equals=0)
    go.click()
    wait_for(lambda: page.evaluate("window.__prompted"), equals=1)
    expect(go).to_be_hidden()
    expect(page.locator("#install-how")).to_contain_text("Chrome's menu")
    assert not errors, errors


def test_permalinks_stay_in_the_app_and_other_links_open_outside(app):
    from playwright.sync_api import expect
    page, stub, errors = app()
    page.wait_for_selector("html[data-placed]", state="attached")
    base = page.url.split("#")[0]

    def md(text):
        return page.evaluate(
            "(s) => { const d = document.createElement('div'); d.append(markdown(s)); return d.innerHTML; }", text)

    wait_for(lambda: md(f"[weekly]({base}#/stream%3A9) and [room](/chat/#/r1)"), equals='<p><a href="#/stream%3A9">weekly</a> and <a href="#/r1">room</a></p>')
    # Another origin, and this origin's other paths (a stored file), open outside the app's window.
    wait_for(lambda: md(f"[file]({base}api/files/f1) [away](https://e.example/chat/#/x) {base}")
             .count('target="_blank" rel="noopener noreferrer"'), equals=3)
    page.evaluate("""(s) => { const d = h('div', { id: 'probe', css: { position: 'fixed', top: '0', left: '0', 'z-index': '99' } });
        d.append(markdown(s)); document.body.append(d); }""", f"[weekly]({base}#/stream%3A9)")  # where no redraw reaches
    page.click("#probe a:has-text('weekly')")
    expect(page.locator("#talk-name")).to_have_text("Everything")
    assert len(page.context.pages) == 1
    assert not errors, errors


BOT_URL = "https://host.example.test:8444/chat"  # the bot's own address, as its links carry it


def test_a_link_to_the_bots_own_address_routes_in_place(app):
    """The bot builds its links on its own address (public_url), and this
    copy of the app may run at another: the website's copy, or a page on the
    bot's machine. A link to any address the app knows for itself, with a
    #/ route, routes in place and opens no window; an address it does not
    know still opens outside the app."""
    from urllib.parse import quote
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = app(public_url=BOT_URL)
    open_thread(page, "Draft a reply")
    base = page.url.split("#")[0]
    week = next(m for m in stub.messages if m["thread_key"] == W.WEEKLY)
    route = "#/" + "/".join(quote(x, safe="") for x in (W.MAIN, W.WEEKLY, week["id"]))
    stub.emit_bot(W.MAIN, f":lock: The Create button for this event is in your DM: [open it]({BOT_URL}/{route})",
                  thread_key=stub.messages[0]["thread_key"])
    opened = []
    page.context.on("page", lambda p: opened.append(p))
    link = page.locator("#messages a:has-text('open it')")
    expect(link).to_have_attribute("href", route)
    wait_for(lambda: link.get_attribute("target") is None)
    link.click()
    expect(page.locator("#talk-name")).to_have_text("Everything")
    expect(page.locator("#messages h3")).to_have_text("Monday")
    assert page.url == base + route
    page.wait_for_timeout(200)
    assert not opened and len(page.context.pages) == 1

    # The decision itself: the address with its base path, and a #/ route.
    def own(url):
        return page.evaluate("(u) => ownRoute(u)", url)
    wait_for(lambda: own(f"{BOT_URL}/#/stream%3A9"), equals="#/stream%3A9")
    wait_for(lambda: own("https://HOST.example.test:8444/chat/#/r1"), equals="#/r1")  # a host is any case
    wait_for(lambda: own(base + "#/r1") == own("/chat/#/r1") == "#/r1")  # this page's own address
    for away in ("https://host.example.test/chat/#/r1",  # another port
                 f"{BOT_URL}/api/files/f1#/r1", f"{BOT_URL}/?x=1#/r1", f"{BOT_URL}/#/", f"{BOT_URL}/",
                 "https://user@host.example.test:8444/chat/#/r1", "//host.example.test:8444/chat/#/r1",
                 "https://e.example/chat/#/r1", "javascript:alert(1)//#/r1", "#/r1"):
        wait_for(lambda: own(away), equals="", msg=away)
    # The relay's copy of this browser's pairing is the app too.
    page.evaluate("RELAY = { rec: { relay: 'https://relay.example.test/relay' } }")
    wait_for(lambda: own("https://relay.example.test/relay/#/r1"), equals="#/r1")
    page.evaluate("RELAY = null")
    # A tapped notification on the bot's own address routes this window too.
    page.evaluate("(u) => navigator.serviceWorker.dispatchEvent(new MessageEvent('message', { data: { open: u } }))",
                  f"{BOT_URL}/#/stream%3A11")
    expect(page.locator("#talk-name")).to_have_text("Scheduling")
    assert not opened and not errors, errors


def test_a_tapped_notification_keeps_its_route_on_another_copy(app):
    """The worker opens a push's url when it is inside the app; a url on the
    bot's own address, outside this copy, opens this copy at the url's #/
    route; anything else opens the app's start page."""
    page, stub, errors = app()
    page.wait_for_selector("html[data-placed]", state="attached")
    src = _function(read("bundle.js"), "appUrl")
    cases = {"https://copy.example.test/#/r1": "https://copy.example.test/#/r1",
             f"{BOT_URL}/#/stream%3A6/t%3A1/w1": "https://copy.example.test/#/stream%3A6/t%3A1/w1",
             f"{BOT_URL}/": "https://copy.example.test/",
             "https://e.example/x#/a#b": "https://copy.example.test/",
             "": "https://copy.example.test/"}
    wait_for(lambda: page.evaluate("(() => { const scopeUrl = () => new URL('https://copy.example.test/');\n"
                                   + src + "\nreturn " + json.dumps(list(cases)) + ".map(appUrl); })()"),
             equals=list(cases.values()))


def test_a_tapped_notification_routes_the_open_window(app):
    """sw.js posts the url to a window it cannot navigate; the page routes
    to it when it is a route of this app and ignores anything else."""
    from playwright.sync_api import expect
    page, stub, errors = app()
    page.wait_for_selector("html[data-placed]", state="attached")
    base = page.url.split("#")[0]
    post = "(u) => navigator.serviceWorker.dispatchEvent(new MessageEvent('message', { data: { open: u } }))"
    for away in ("https://e.example/chat/#/stream%3A9", base + "api/files/f1#/stream%3A9", 42):
        page.evaluate(post, away)
    page.wait_for_timeout(100)
    expect(page.locator("#talk-name")).to_have_text("Everything")
    page.evaluate(post, base + "#/stream%3A11")
    expect(page.locator("#talk-name")).to_have_text("Scheduling")
    assert page.url == base + "#/stream%3A11"  # the place's conversation
    assert not errors, errors


def test_the_composer_stays_above_the_keyboard(app):
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = app(viewport={"width": 390, "height": 844}, init=FAKE_VIEWPORT)
    open_thread(page, "Draft a reply")
    tk = stub.messages[0]["thread_key"]
    for i in range(25):
        stub.emit_bot(W.MAIN, f"Line {i}", thread_key=tk)
    expect(page.locator("#messages .msg:has-text('Line 24')")).to_be_in_viewport()
    # The keyboard opens for the focused composer: the app takes the visual
    # viewport's height, at the top, and the thread keeps its newest message in view.
    page.focus("#text")
    page.evaluate("__vv.height = 470; __vv.dispatchEvent(new Event('resize'))")
    expect(page.locator("body")).to_have_css("height", "470px")
    wait_for(lambda: (box := page.locator("#composer").bounding_box())["y"] >= 0 and box["y"] + box["height"] <= 470)
    wait_for(lambda: page.evaluate("nearBottom()"))
    # Zoomed in, the app keeps the layout's height.
    page.evaluate("__vv.scale = 2; __vv.dispatchEvent(new Event('resize'))")
    expect(page.locator("body")).to_have_css("height", "844px")
    page.evaluate("__vv.scale = 1; __vv.dispatchEvent(new Event('resize'))")
    expect(page.locator("body")).to_have_css("height", "470px")
    # Read back up the thread, then send: the thread moves to the newest message.
    page.evaluate("$('messages').scrollTop = 0")
    wait_for(lambda: not page.evaluate("nearBottom()"))
    page.fill("#text", "From the phone")
    page.press("#text", "Enter")
    expect(page.locator("#messages .msg.own:has-text('From the phone')")).to_be_in_viewport()
    wait_for(lambda: page.evaluate("nearBottom()"))
    assert not errors, errors


def test_the_service_worker_caches_no_api_response(app):
    page, stub, errors = app()
    page.wait_for_selector("html[data-placed]", state="attached")
    page.evaluate("navigator.serviceWorker.ready.then(() => true)")
    page.reload()
    open_thread(page, "Draft a reply")
    open_thread(page, "Here is the figure")
    cached = lambda: page.evaluate("""async () => {
        const urls = [];
        for (const key of await caches.keys()) {
            const cache = await caches.open(key);
            for (const req of await cache.keys()) urls.push(req.url);
        }
        return urls;
    }""")  # noqa: E731
    wait_for(lambda: (c := cached()) is not None and any(u.endswith("/chat/app.js") for u in c)
             and not [u for u in c if "/api/" in u])
    assert not errors, errors
