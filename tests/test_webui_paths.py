"""The web app in a browser: the path to the bot, its own API or the relay
(docs/webchat-relay.md, For the web app).

A browser that holds a pairing and runs the bot's own copy of the app takes
the relay only while the bot's own API does not answer. On the relay it says
so, with the way back, asks the API again, and moves back with the event
stream: no event lost, none twice. A direct sign-in that fails is said as
that, with the sign-in, and is never taken for a bot out of reach.

The browser fixtures are in tests/webui_browser.py.
"""
import re
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from webui_browser import (  # noqa: E402,F401  (the fixtures and helpers)
    _pair_and_approve, app, browser, relay_bot, stub_factory, wait_for,
)

API = re.compile(r".*/chat/api/.*")
ME = re.compile(r".*/chat/api/me$")
AWAY = "On the away-from-home connection. Some buttons need your own network."

# The order of the pick, with the answer of the bot's own API made up: (the
# pairing kept?, the answer's status or None for no answer) -> the path.
PICKS = """async () => {
  const out = [];
  const real = directGet, steps = tryDirect.steps;
  tryDirect.steps = [3600000]; // no try of its own while the pick is checked
  const rec = { v: 1, relay: location.origin, install: 'a'.repeat(26), clientKey: 'k'.repeat(43),
                botPublic: new Uint8Array(32), priv: 'made-up', pub: new Uint8Array(32), device: 'd', bundle: 'b' };
  try {
    for (const [kept, status] of [[false, null], [false, 401], [true, 200], [true, null], [true, 401], [true, 503], [true, 200]]) {
      if (kept) await savePairing(rec); else await idb('readwrite', (st) => st.delete('pairing'));
      let asked = 0;
      directGet = async () => { asked++; return status === null ? null : { status }; };
      await pickTransport();
      out.push([kept, status, T.relay ? 'relay' : 'direct', asked, PATH.status]);
      T = DIRECT; // nothing of the app goes to the made-up relay
    }
  } finally {
    directGet = real;
    tryDirect.steps = steps;
    await idb('readwrite', (st) => st.delete('pairing'));
    T = DIRECT;
    watchDirect();
  }
  return out;
}"""


def test_the_pick_takes_the_relay_only_with_a_pairing_and_no_200(app):
    """No pairing: the API, never asked first. A pairing: the API when it
    answers 200, the relay on no answer, on a 401 and on any other answer,
    and what the API said is kept, so a 401 reads as a failed sign-in."""
    page, stub, errors = app(context={"service_workers": "block"})
    page.wait_for_selector("html[data-placed]", state="attached")
    wait_for(lambda: page.evaluate("S.ready") is True)
    got = wait_for(lambda: page.evaluate(PICKS))
    assert [g[:4] for g in got] == [
        [False, None, "direct", 0], [False, 401, "direct", 0],
        [True, 200, "direct", 1], [True, None, "relay", 1], [True, 401, "relay", 1], [True, 503, "relay", 1],
        [True, 200, "direct", 1]]
    assert [g[4] for g in got[2:]] == [200, 0, 401, 503, 200]
    assert not errors, errors


WATCH_EVENTS = """() => { window.__events = []; const real = apply;
    apply = (type, data, seq) => { __events.push([type, seq, String((data && data.text) || '')]); return real(type, data, seq); }; }"""


def test_the_app_moves_back_to_its_own_network_with_the_event_stream(browser, relay_bot):
    """On the relay the app says so, with "Try my own network". When the
    bot's own API answers again, a change of the network moves the app back:
    the owner's rows return, the relay's stream closes, and of the messages
    posted across the move each comes once."""
    from playwright.sync_api import expect
    fe = relay_bot["fe"]
    contexts = []
    try:
        _tail, page, errors, _asked = _pair_and_approve(browser, relay_bot, contexts)
        ctx = page.context
        wait_for(lambda: page.evaluate("[T.relay, ownerRoutes()]"), equals=[True, "handoff"])
        page.click("#open-settings")
        expect(page.locator("#settings-conn")).to_have_text(re.compile(r"^Connected away from home, through \S+\.$"))
        expect(page.locator("#settings-direct")).to_have_text("Try my own network")
        expect(page.locator("#pair-once-open")).to_be_hidden()
        page.click("#settings-close")

        # Still out of reach: a tap on the note's button says so, and the app stays on the relay.
        page.evaluate("pathNote()")
        expect(page.locator("#relay-note")).to_contain_text(AWAY)
        page.locator("#relay-note button", has_text="Try my own network").click()
        expect(page.locator("#relay-note")).to_contain_text("Your own network does not answer from here. Still on the away-from-home connection.")
        wait_for(lambda: page.evaluate("T.relay") is True)
        wait_for(lambda: fe.relay.status()["streams"] == 1, 10)

        page.evaluate(WATCH_EVENTS)
        fe.post("main", "Burst before the move")
        expect(page.locator("#messages .trow", has_text="Burst before the move")).to_be_visible(timeout=10000)

        stop = threading.Event()
        sent = []

        def burst():
            for i in range(40):
                if stop.is_set():
                    break
                sent.append(f"Burst {i:02d}")
                fe.post("main", sent[-1])
                time.sleep(0.05)

        poster = threading.Thread(target=burst, daemon=True)
        poster.start()
        ctx.unroute(API)  # back on the owner's network
        page.evaluate("window.dispatchEvent(new Event('online'))")
        wait_for(lambda: page.evaluate("T.relay") is False, 15)
        poster.join(20)
        stop.set()
        expect(page.locator("#live.on")).to_be_attached(timeout=15000)
        expect(page.locator("#toast")).to_contain_text("Back on your own network.")
        expect(page.locator("#relay-note")).to_be_hidden()
        wait_for(lambda: fe.relay.status()["streams"] == 0, 10)  # the relay's stream went with the move
        fe.post("main", "Burst after the move")
        wait_for(lambda: any(e[2] == "Burst after the move" for e in page.evaluate("__events")), 15)
        # Each message's event once, in the order posted; no event's number twice or out of order.
        wait_for(lambda: page.evaluate("__events.filter((e) => e[0] === 'message' && e[2].startsWith('Burst')).map((e) => e[2])"),
                 equals=["Burst before the move", *sent, "Burst after the move"])
        wait_for(lambda: page.evaluate("(() => { const n = __events.map((e) => e[1]).filter(Boolean);"
                                       " return n.every((x, i) => !i || x > n[i - 1]); })()") is True)

        # The owner's own copy again: what the bot allows here, and its rows.
        wait_for(lambda: page.evaluate("[ownerRoutes(), S.me.owner_routes]"), equals=["all", "all"])
        page.click("#open-settings")
        expect(page.locator("#settings-conn")).to_have_text("Connected on your own network.")
        expect(page.locator("#settings-direct")).to_be_hidden()
        expect(page.locator("#pair-once-open")).to_be_visible()
        assert not errors, errors
    finally:
        for c in contexts:
            c.close()


def test_one_slow_answer_at_start_does_not_keep_the_app_on_the_relay(browser, relay_bot):
    """The first answer of the bot's own API comes too late (a VPN still
    waking), so the app starts on the relay; the API answers the next try,
    and the app is back on the owner's network within seconds, by itself."""
    from playwright.sync_api import expect
    contexts = []
    try:
        _tail, page, errors, _asked = _pair_and_approve(browser, relay_bot, contexts)
        ctx = page.context
        ctx.unroute(API)
        slow = []

        def late(route):
            if slow:
                route.continue_()
                return
            slow.append(route.request.url)
            time.sleep(4.6)  # past the four seconds the pick waits
            try:
                route.abort()
            except Exception:
                pass  # the page gave the call up already

        ctx.route(ME, late)
        page.reload()
        expect(page.locator("#toast")).to_contain_text("Back on your own network.", timeout=30000)
        wait_for(lambda: slow and page.evaluate("T.relay") is False)
        expect(page.locator("#live.on")).to_be_attached(timeout=15000)
        expect(page.locator("#relay-note")).to_be_hidden()
        assert not errors, errors
    finally:
        for c in contexts:
            c.close()


def test_a_failed_direct_sign_in_is_said_and_offers_the_sign_in(browser, relay_bot):
    """The bot's own API answers 401 to a browser that holds a pairing: the
    chat runs through the relay, the note says the sign-in there failed and
    offers it, "Not now" returns to the chat, and a sign-in moves the app to
    the owner's network."""
    from playwright.sync_api import expect
    fe = relay_bot["fe"]
    contexts = []
    try:
        _tail, page, errors, _asked = _pair_and_approve(browser, relay_bot, contexts)
        ctx = page.context
        ctx.unroute(API)
        ctx.clear_cookies()
        page.reload()
        note = page.locator("#relay-note")
        expect(note).to_contain_text("is not signed in there, so it uses the away-from-home connection", timeout=15000)
        expect(note).not_to_contain_text("Try my own network")
        expect(page.locator("#live.on")).to_be_attached(timeout=15000)
        wait_for(lambda: page.evaluate("[T.relay, PATH.status]"), equals=[True, 401])
        time.sleep(1.0)  # the tries of the API go on; the note stays, and the app stays on the relay
        expect(note).to_contain_text("is not signed in there")

        note.locator("button", has_text="Sign in").click()
        expect(page.locator("#pair")).to_be_visible()
        page.click("#pair-later")
        expect(page.locator("#pair")).to_be_hidden()
        expect(page.locator("#live.on")).to_be_attached(timeout=15000)
        fe.post("main", "Still through the relay")
        expect(page.locator("#messages .trow", has_text="Still through the relay")).to_be_visible(timeout=10000)

        page.click("#open-settings")
        expect(page.locator("#settings-direct")).to_have_text("Sign in on my own network")
        page.click("#settings-direct")
        expect(page.locator("#pair")).to_be_visible()
        page.fill("#pair-token", fe.pair_token())
        page.click("#pair-form button[type=submit]")
        wait_for(lambda: page.evaluate("T.relay") is False, 15)
        expect(page.locator("#live.on")).to_be_attached(timeout=15000)
        expect(note).to_be_hidden()
        wait_for(lambda: page.evaluate("ownerRoutes()"), equals="all")
        assert not errors, errors
    finally:
        for c in contexts:
            c.close()
