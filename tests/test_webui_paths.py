"""The web app in a browser: the path to the bot, its own API or the relay
(docs/webchat-relay.md, For the web app).

A browser that holds a pairing and runs the bot's own copy of the app takes
the relay only while the bot's own API does not answer. On the relay it says
so, with the way back, asks the API again, and moves back with the event
stream: no event lost, none twice. A direct sign-in that fails is said as
that, with the sign-in, and is never taken for a bot out of reach.

What an open Settings page keeps over a move is in
tests/test_webui_paths_settings.py and tests/test_webui_paths_reread.py.
The browser fixtures are in tests/webui_browser.py.
"""
import re
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from webui_browser import (  # noqa: E402,F401  (the fixtures and helpers)
    _pair_and_approve, API, app, browser, open_thread, relay_bot, stub_factory, wait_for,
)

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
      out.push([kept, status, T.relay ? 'relay' : 'direct', asked, PATH.status, PATH.tries]);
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
    # A pick that leaves the API after a failed call waits the second step before it asks again
    # (tries 1); the start of the app is what asks at once.
    assert [g[5] for g in got[3:6]] == [1, 1, 1]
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


@pytest.mark.parametrize("workers", [False, True], ids=["no-worker", "worker"])
def test_one_slow_answer_at_start_does_not_keep_the_app_on_the_relay(browser, relay_bot, workers):
    """The first answer of the bot's own API comes too late (a VPN still
    waking), so the app starts on the relay; the API answers the next try,
    and the app is back on the owner's network within seconds, by itself."""
    from playwright.sync_api import expect
    contexts = []
    try:
        _tail, page, errors, _asked = _pair_and_approve(browser, relay_bot, contexts, workers)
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


# The screen follows a move with a made-up answer of the bot: `ok` says whether the check of the release ends well.
FOLLOW = """async ([ok]) => {
  const real = checkBundle, was = S.me.bundle, steps = tryDirect.steps;
  tryDirect.steps = [3600000];
  let done;
  const checked = new Promise((r) => { done = r; });
  checkBundle = async () => { try { if (!ok) throw new Error('made up'); return null; } finally { setTimeout(done); } };
  try {
    PATH.ui = true; // the screen was set up for the relay; the app is on the bot's own API
    const moved = await followPath({ ...S.me, bundle: 'f'.repeat(64) });
    await checked;
    await new Promise((r) => { setTimeout(r, 50); });
    return [moved, PATH.ui, S.me.bundle === was, S.me.bundle === 'f'.repeat(64)];
  } finally {
    checkBundle = real;
    tryDirect.steps = steps;
    S.me = { ...S.me, bundle: was };
  }
}"""

SEEN = """() => {
  const real = apply, was = S.lastSeq, got = [];
  apply = (type, data, seq) => { got.push(seq); };
  try {
    S.lastSeq = 7;
    for (const id of ['6', '7', '8', '8', '9']) onEvent('message', id, '{}');
    return got;
  } finally { apply = real; S.lastSeq = was; }
}"""


def test_a_move_keeps_the_release_it_checked_until_the_next_check_ends_well(app):
    """The answer that comes with a move names another release. When the
    check of that release fails, the page still names the release it
    checked, so the next look tries again; when the check ends well, the
    page names the new one. An event the page has seen is dropped."""
    page, stub, errors = app(context={"service_workers": "block"})
    page.wait_for_selector("html[data-placed]", state="attached")
    wait_for(lambda: page.evaluate("S.ready") is True)
    wait_for(lambda: page.evaluate(FOLLOW, [False]), equals=[True, False, True, False])
    wait_for(lambda: page.evaluate(FOLLOW, [True]), equals=[True, False, False, True])
    wait_for(lambda: page.evaluate(SEEN), equals=[8, 9])
    assert not errors, errors


def _direct_asks(asked):
    return sum(1 for url in asked if ME.match(url))


def test_a_hidden_page_asks_nothing_and_moves_back_when_shown_with_no_event(browser, relay_bot):
    """A hidden page on the relay asks the bot's own API nothing. Shown
    again with no event from the browser, it asks by itself and moves back."""
    from playwright.sync_api import expect
    contexts = []
    try:
        _tail, page, errors, asked = _pair_and_approve(browser, relay_bot, contexts)
        ctx = page.context
        page.evaluate("""() => { window.__hidden = true;
            Object.defineProperty(document, 'hidden', { configurable: true, get: () => window.__hidden });
            tryDirect.steps = [100]; tryDirect.idle = 100; PATH.tries = 0; watchDirect(); }""")
        time.sleep(0.5)  # a try in flight when the page was hidden ends
        before = _direct_asks(asked)
        ctx.unroute(API)  # back on the owner's network, with the page still hidden
        time.sleep(1.5)
        assert _direct_asks(asked) == before, "a hidden page asked the bot's own API"
        wait_for(lambda: page.evaluate("T.relay") is True)  # still on the relay
        page.evaluate("window.__hidden = false")  # no visibilitychange
        wait_for(lambda: page.evaluate("T.relay") is False, 15)
        expect(page.locator("#toast")).to_contain_text("Back on your own network.")
        expect(page.locator("#live.on")).to_be_attached(timeout=15000)
        assert not errors, errors
    finally:
        for c in contexts:
            c.close()


def test_the_app_goes_on_asking_while_its_own_network_stays_out_of_reach(browser, relay_bot):
    """On the relay with the bot's own API out of reach, a try follows each
    step of the timer, and the last step repeats, so a phone whose network
    comes back late still moves back by itself."""
    contexts = []
    try:
        _tail, page, errors, asked = _pair_and_approve(browser, relay_bot, contexts)
        page.evaluate("""() => { window.__waits = []; const real = setTimeout;
            window.setTimeout = (fn, ms, ...a) => { if (ms > 100 && ms < 104) __waits.push(ms); return real(fn, ms, ...a); };
            tryDirect.steps = [101, 102, 103]; PATH.tries = 0; watchDirect(); }""")
        before = _direct_asks(asked)
        wait_for(lambda: page.evaluate("__waits.slice(0, 5)"), 15, equals=[101, 102, 103, 103, 103])
        wait_for(lambda: _direct_asks(asked) >= before + 4, 15)
        wait_for(lambda: page.evaluate("T.relay") is True)
        page.context.unroute(API)  # the network is back, and no event says so
        wait_for(lambda: page.evaluate("T.relay") is False, 15)
        assert not errors, errors
    finally:
        for c in contexts:
            c.close()


def test_a_button_the_bot_refuses_on_the_relay_brings_the_note_back(browser, relay_bot):
    """The note that says the path has gone. The bot refuses a call it does
    not take through the relay, and the note is there again, with the way to
    the owner's own network."""
    from playwright.sync_api import expect
    contexts = []
    try:
        _tail, page, errors, _asked = _pair_and_approve(browser, relay_bot, contexts)
        page.evaluate("() => { tryDirect.steps = [3600000]; PATH.tries = 0; watchDirect(); relayNote(''); }")
        note = page.locator("#relay-note")
        expect(note).to_be_hidden()
        wait_for(lambda: page.evaluate("request('POST', '/relay/pair', {}).then(() => 0, (e) => e.status)"), equals=403)
        expect(note).to_contain_text(AWAY)
        expect(note.locator("button")).to_have_text("Try my own network")
        assert not errors, errors
    finally:
        for c in contexts:
            c.close()


def test_a_move_to_the_relay_takes_what_the_bot_allows_there_and_does_not_wait_for_a_release(browser, relay_bot):
    """Back on the screen with the bot's own API in reach, the app moves
    back. When the API goes out of reach again, the next call moves the app
    to the relay: the owner's rows hide, the note says the path, and the
    stream opens while the look for a release is still running. An answer of
    the API that is an error is said as that. The Claude button follows what
    the bot says on the path the app moved to, by the move alone."""
    from playwright.sync_api import expect
    contexts = []
    try:
        _tail, page, errors, _asked = _pair_and_approve(browser, relay_bot, contexts)
        ctx = page.context
        page.evaluate("() => { tryDirect.steps = [3600000]; PATH.tries = 0; watchDirect(); }")  # no try of its own
        ctx.unroute(API)
        time.sleep(0.5)
        wait_for(lambda: page.evaluate("T.relay") is True)  # still on the relay
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        wait_for(lambda: page.evaluate("[T.relay, ownerRoutes(), S.me.owner_routes]"), 15, equals=[False, "all", "all"])
        expect(page.locator("#live.on")).to_be_attached(timeout=15000)
        page.click("#open-settings")
        expect(page.locator("#pair-once-open")).to_be_visible()
        page.click("#settings-close")

        page.evaluate("() => { window.__looks = 0; lookAgain = () => { window.__looks++; return new Promise(() => {}); }; }")
        ctx.route(API, lambda route: route.abort())
        wait_for(lambda: page.evaluate("() => call('GET', '/channels').then((rows) => rows.length)") >= 1)
        wait_for(lambda: page.evaluate("[T.relay, ownerRoutes(), S.me.owner_routes, PATH.ui]"), 15,
                 equals=[True, "handoff", "handoff", True])
        wait_for(lambda: page.evaluate("__looks") >= 1)
        expect(page.locator("#relay-note")).to_contain_text(AWAY)
        expect(page.locator("#live.on")).to_be_attached(timeout=15000)
        page.click("#open-settings")
        expect(page.locator("#pair-once-open")).to_be_hidden()
        expect(page.locator("#settings-direct")).to_have_text("Try my own network")
        page.click("#settings-close")

        page.evaluate("() => { window.__get = directGet;"
                      " directGet = () => new Promise((r) => { setTimeout(() => r({ status: 503 }), 100); }); }")
        page.evaluate("pathNote()")
        page.locator("#relay-note button", has_text="Try my own network").click()
        expect(page.locator("#relay-note")).to_contain_text(
            "Your own network answered with an error (503). Still on the away-from-home connection.")
        wait_for(lambda: page.evaluate("[T.relay, PATH.status]"), equals=[True, 503])

        # Claude removed from the computer meanwhile: the move back hides its button. Nothing else that
        # draws the header runs here (no look for a release, no second read of the thread).
        fe = relay_bot["fe"]
        fe.post("main", "Here is the plan")
        open_thread(page, "Here is the plan")
        expect(page.locator("#to-claude")).to_be_visible()
        fe.claude_set_up = lambda: False
        page.evaluate("() => { resync = () => {}; directGet = window.__get; }")
        ctx.unroute(API)
        page.evaluate("window.dispatchEvent(new Event('online'))")
        wait_for(lambda: page.evaluate("[T.relay, PATH.ui]"), 15, equals=[False, False])
        expect(page.locator("#to-claude")).to_be_hidden()
        expect(page.locator("#thread-state")).to_be_visible()
        assert not errors, errors
    finally:
        for c in contexts:
            c.close()


LIGHT = """() => { S.light = { level: 'warn', line: 'One thing needs a look', as_of: Date.now() / 1000, details: false, history: [],
    conditions: [{ id: 'made-up', level: 'warn', title: 'A made-up check', line: 'A made-up line.' }] }; drawLight(); }"""


def test_the_status_sheet_offers_the_way_back_and_says_when_it_fails(browser, relay_bot):
    """On the away-from-home connection the status sheet's line about details
    carries "Try my own network". A try that fails says so in the sheet; a try
    that works moves the app back and the sheet draws again without the
    button."""
    from playwright.sync_api import expect
    contexts = []
    try:
        _tail, page, errors, _asked = _pair_and_approve(browser, relay_bot, contexts)
        ctx = page.context
        page.evaluate("() => { tryDirect.steps = [3600000]; PATH.tries = 0; watchDirect(); }")  # no try of its own
        wait_for(lambda: page.evaluate("[T.relay, PATH.ui]"), equals=[True, True])
        page.evaluate(LIGHT)
        page.click("#light-nav")
        expect(page.locator("#status-off")).to_be_visible()
        button = page.locator("#status-direct")
        expect(button).to_have_text("Try my own network")
        button.click()
        expect(page.locator("#status-direct-note")).to_have_text("Your own network does not answer from here.")
        wait_for(lambda: page.evaluate("[T.relay, $('status').open]"), equals=[True, True])

        ctx.unroute(API)  # the bot's own API answers
        button.click()
        wait_for(lambda: page.evaluate("T.relay") is False, 15)
        expect(button).to_be_hidden()
        expect(page.locator("#status-direct-note")).to_have_text("")
        wait_for(lambda: page.evaluate("$('status').open"), equals=True)
        assert not errors, errors
    finally:
        for c in contexts:
            c.close()


def test_a_try_of_the_status_sheet_that_meets_a_401_offers_the_sign_in(browser, relay_bot):
    """The owner's network answers a try with 401: the sheet draws again at
    once with "Sign in on my own network", and says nothing of an error."""
    from playwright.sync_api import expect
    contexts = []
    try:
        _tail, page, errors, _asked = _pair_and_approve(browser, relay_bot, contexts)
        page.evaluate("() => { tryDirect.steps = [3600000]; PATH.tries = 0; watchDirect(); }")  # no try of its own
        wait_for(lambda: page.evaluate("[T.relay, PATH.ui]"), equals=[True, True])
        page.evaluate("directGet = async () => ({ status: 401 })")
        page.evaluate(LIGHT)
        page.click("#light-nav")
        button = page.locator("#status-direct")
        expect(button).to_have_text("Try my own network")
        button.click()
        expect(button).to_have_text("Sign in on my own network")
        expect(page.locator("#status-direct-note")).to_have_text("")
        assert not errors, errors
    finally:
        for c in contexts:
            c.close()
