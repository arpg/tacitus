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

import pytest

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
    the API that is an error is said as that."""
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

        page.evaluate("directGet = () => new Promise((r) => { setTimeout(() => r({ status: 503 }), 100); })")
        page.evaluate("pathNote()")
        page.locator("#relay-note button", has_text="Try my own network").click()
        expect(page.locator("#relay-note")).to_contain_text(
            "Your own network answered with an error (503). Still on the away-from-home connection.")
        wait_for(lambda: page.evaluate("[T.relay, PATH.status]"), equals=[True, 503])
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


# The Closed page's answer after 100 ms, with 200 rows; the note below says which connection drew it.
SLOW_CLOSED = """() => { window.__drawn = []; const real = call;
  call = (m, p, ...r) => {
    if (p !== '/settings/closed') return real(m, p, ...r);
    __drawn.push(Boolean(T.relay));
    const closes = Array.from({ length: 200 }, (_, i) => ({ id: `c${i}`, title: `Made-up item ${i}`, at: 1700000000, why: 'a made-up reason', state: 'done' }));
    return new Promise((ok) => { setTimeout(() => ok({ closes, signals: [], days: 30, on: true }), 100); });
  }; }"""


def test_an_open_settings_page_is_drawn_again_after_a_move_between_connections(browser, relay_bot):
    """A Settings page left open on the away-from-home connection reads again
    and draws for the owner's network when the app moves back: its rows and
    note are the new connection's, and the page stays where it was scrolled."""
    from playwright.sync_api import expect
    contexts = []
    try:
        _tail, page, errors, _asked = _pair_and_approve(browser, relay_bot, contexts)
        ctx = page.context
        page.evaluate("() => { tryDirect.steps = [3600000]; PATH.tries = 0; watchDirect(); }")  # no try of its own
        wait_for(lambda: page.evaluate("[T.relay, PATH.ui]"), equals=[True, True])
        page.evaluate(SLOW_CLOSED)
        page.click("#open-settings")
        page.evaluate("settingsPage('closed')")
        wait_for(lambda: page.evaluate("__drawn"), equals=[True])
        expect(page.locator("#cl-list li")).to_have_count(200)
        expect(page.locator("#cl-note")).to_contain_text("open ")  # the away-from-home note
        expect(page.locator("#cl-list li button")).to_have_count(0)  # no Not done away from home
        page.evaluate("$('settings').scrollTop = 900")
        wait_for(lambda: page.evaluate("$('settings').scrollTop") > 0)
        before = page.evaluate("$('settings').scrollTop")
        ctx.unroute(API)
        page.evaluate("window.dispatchEvent(new Event('online'))")
        wait_for(lambda: page.evaluate("T.relay") is False, 15)
        wait_for(lambda: page.evaluate("__drawn"), equals=[True, False])
        expect(page.locator("#closed-settings")).to_be_visible()
        expect(page.locator("#cl-note")).to_have_text("")  # the owner's network: nothing to say
        expect(page.locator("#cl-list li").first).to_be_visible()
        expect(page.locator("#cl-list li")).to_have_count(200)
        wait_for(lambda: page.evaluate("$('settings').scrollTop"), equals=before)
        assert not errors, errors
    finally:
        for c in contexts:
            c.close()


# Made-up answers for the Home and Models pages: each read is counted, and waits while `__hold` is set; `__drawn`
# counts the answers the page has had time to draw. With `__first` set, the first read fails: at once ('fails'), or
# when the test sets it to that ('open' until then); `__failed` says that the page has had time to hear it.
SETTINGS_READS = """() => { window.__reads = 0; window.__drawn = 0; window.__hold = false; window.__first = ''; window.__failed = false; const real = call;
  const answers = {
    '/settings/home': () => ({}),
    '/settings/sky': () => ({ place: { name: 'Saved place', lat: 1, lon: 2 }, matched: `Read ${__reads}` }),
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


@pytest.mark.parametrize("focused", [True, False])
def test_a_place_being_typed_stays_when_the_connection_moves(away_settings, focused):
    """The rows that take no input still follow the new connection."""
    from playwright.sync_api import expect
    page, move = away_settings
    page.evaluate("settingsPage('home')")
    expect(page.locator("#sky-name")).to_have_value("Saved place")
    page.fill("#sky-name", "Typed place")
    if not focused:
        page.evaluate("document.activeElement.blur()")
    move()
    expect(page.locator("#sky-matched")).to_have_text("Read 2")
    expect(page.locator("#sky-name")).to_have_value("Typed place")
    expect(page.locator("#sky-lat")).to_have_value("1")
    if focused:
        expect(page.locator("#sky-name")).to_be_focused()


@pytest.mark.parametrize("pick", ["row", "preset"])
def test_an_unsaved_model_choice_stays_when_the_connection_moves(away_settings, pick):
    from playwright.sync_api import expect
    page, move = away_settings
    page.evaluate("settingsPage('routing')")
    page.click("#settings-advanced > summary")
    row = page.locator("input[name='route-t1'][value='hosted']")
    preset = page.locator("#settings-presets button", has_text="Preset one")
    if pick == "row":
        row.check(force=True)
    else:
        preset.click()
    move()
    wait_for(lambda: page.evaluate("__drawn"), equals=2)
    wait_for(lambda: page.evaluate("$('settings-advanced').open"), equals=True)
    if pick == "row":
        expect(row).to_be_checked()
        expect(row).to_be_focused()
    else:
        expect(preset).to_have_attribute("aria-pressed", "true")
        wait_for(lambda: page.evaluate("presetPick"), equals="p1")


def test_a_models_page_with_nothing_unsaved_follows_the_move_and_keeps_the_place(away_settings):
    """The redraw keeps Advanced open and the focus on its choice, and a
    scroll made while the read is on its way stays."""
    from playwright.sync_api import expect
    page, move = away_settings
    page.evaluate("settingsPage('routing')")
    page.click("#settings-advanced > summary")
    page.evaluate("document.querySelector(\"input[name='route-t1']:checked\").focus()")
    page.evaluate("() => { __hold = true; $('settings').scrollTop = 100; }")
    wait_for(lambda: page.evaluate("$('settings').scrollTop"), equals=100)
    move()
    page.evaluate("$('settings').scrollTop = 500")
    page.evaluate("__hold = false")
    expect(page.locator("#settings-local")).to_have_text("Read 2")
    wait_for(lambda: page.evaluate("__drawn"), equals=2)
    wait_for(lambda: page.evaluate("[$('settings').scrollTop, $('settings-advanced').open]"), equals=[500, True])
    expect(page.locator("input[name='route-t1'][value='local']")).to_be_focused()


@pytest.mark.parametrize("fails", ["before the move", "after the new answer", "before the new answer"])
def test_a_models_page_that_drew_nothing_yet_draws_after_the_move(away_settings, fails):
    """The page's first read fails, before the connection moves or while the
    new connection's read is on its way or drawn: the new answer is drawn, and
    the page says nothing of the old read."""
    from playwright.sync_api import expect
    page, move = away_settings
    before = fails == "before the move"
    page.evaluate("(first) => { __first = first; }", "fails" if before else "open")
    page.evaluate("() => { settingsPage('routing'); }")
    wait_for(lambda: page.evaluate("__reads"), equals=1)
    if before:
        expect(page.locator("#simple-note")).to_have_text("Could not read the settings: a made-up failure")
    page.evaluate("(hold) => { __hold = hold; }", fails == "before the new answer")
    move()
    if fails == "after the new answer":
        wait_for(lambda: page.evaluate("__drawn"), equals=1)
    page.evaluate("__first = 'fails'")
    wait_for(lambda: page.evaluate("__failed"), equals=True)
    page.evaluate("__hold = false")
    expect(page.locator("#settings-rows > li")).to_have_count(40)
    expect(page.locator("#settings-local")).to_have_text("Read 2")
    expect(page.locator("#simple-note")).to_have_text("")


@pytest.mark.parametrize("press", ["advanced", "help"])
def test_a_press_that_changes_nothing_does_not_drop_the_new_answer(away_settings, press):
    """Advanced or a "?" help opened while the page is read again: the answer
    is drawn, and what was opened stays open."""
    from playwright.sync_api import expect
    page, move = away_settings
    page.evaluate("settingsPage('routing')")
    expect(page.locator("#settings-local")).to_have_text("Read 1")
    if press == "help":
        page.click("#settings-advanced > summary")
    page.evaluate("__hold = true")
    move()
    button = page.locator("button[aria-controls='help-t1']")
    if press == "help":
        button.click()
    else:
        page.click("#settings-advanced > summary")
    page.evaluate("__hold = false")
    expect(page.locator("#settings-local")).to_have_text("Read 2")
    wait_for(lambda: page.evaluate("$('settings-advanced').open"), equals=True)
    if press == "help":
        expect(page.locator("#help-t1")).to_be_visible()
        expect(button).to_have_attribute("aria-expanded", "true")
        expect(button).to_be_focused()


@pytest.mark.parametrize("pick", ["row", "preset"])
def test_a_model_picked_while_the_page_is_read_again_stays(away_settings, pick):
    from playwright.sync_api import expect
    page, move = away_settings
    page.evaluate("settingsPage('routing')")
    page.click("#settings-advanced > summary")
    page.evaluate("__hold = true")
    move()
    row = page.locator("input[name='route-t1'][value='hosted']")
    preset = page.locator("#settings-presets button", has_text="Preset one")
    if pick == "row":
        row.check(force=True)
    else:
        preset.click()
    page.evaluate("__hold = false")
    wait_for(lambda: page.evaluate("__drawn"), equals=2)
    expect(page.locator("#settings-local")).to_have_text("Read 1")
    if pick == "row":
        expect(row).to_be_checked()
    else:
        expect(preset).to_have_attribute("aria-pressed", "true")


@pytest.mark.parametrize("pick", ["row", "preset"])
@pytest.mark.parametrize("first", ["fails", "open"])
def test_a_model_picked_on_a_page_opened_again_stays(away_settings, first, pick):
    """The rows of the visit before show while this visit's first read failed
    or is on its way; a pick in them outlives the move."""
    from playwright.sync_api import expect
    page, move = away_settings
    page.evaluate("settingsPage('routing')")
    expect(page.locator("#settings-local")).to_have_text("Read 1")
    page.evaluate("(first) => { __reads = 0; __first = first; settingsPage('routing'); }", first)
    wait_for(lambda: page.evaluate("__reads"), equals=1)
    if first == "fails":
        expect(page.locator("#simple-note")).to_have_text("Could not read the settings: a made-up failure")
    page.click("#settings-advanced > summary")
    row = page.locator("input[name='route-t1'][value='hosted']")
    preset = page.locator("#settings-presets button", has_text="Preset one")
    if pick == "row":
        row.check(force=True)
    else:
        preset.click()
    move()
    wait_for(lambda: page.evaluate("__drawn"), equals=2)
    if pick == "row":
        expect(row).to_be_checked()
    else:
        expect(preset).to_have_attribute("aria-pressed", "true")


def test_a_save_while_the_page_is_read_again_keeps_its_word(away_settings):
    """A save on Home's page that fails while the page is read again: the
    answer is drawn, and "Not saved" stays."""
    from playwright.sync_api import expect
    page, move = away_settings
    page.evaluate("settingsPage('home')")
    expect(page.locator("#sky-matched")).to_have_text("Read 1")
    page.evaluate("__hold = true")
    move()
    page.evaluate("""() => { const reads = call;
      call = async (m, p, ...r) => { if (m === 'POST' && p === '/settings/sky') throw new Error('a made-up failure'); return reads(m, p, ...r); }; }""")
    page.click("#sky-save")
    expect(page.locator("#sky-note")).to_have_text("Not saved: a made-up failure")
    page.evaluate("__hold = false")
    expect(page.locator("#sky-matched")).to_have_text("Read 2")
    expect(page.locator("#sky-note")).to_have_text("Not saved: a made-up failure")


def test_a_place_typed_while_the_page_is_read_again_wins_over_the_answer(away_settings):
    """The rows that take no input still follow the new connection."""
    from playwright.sync_api import expect
    page, move = away_settings
    page.evaluate("settingsPage('home')")
    expect(page.locator("#sky-name")).to_have_value("Saved place")
    page.evaluate("__hold = true")
    move()
    page.fill("#sky-name", "Typed place")
    page.evaluate("() => { document.activeElement.blur(); __hold = false; }")
    wait_for(lambda: page.evaluate("__drawn"), equals=2)
    expect(page.locator("#sky-name")).to_have_value("Typed place")
    expect(page.locator("#sky-matched")).to_have_text("Read 2")
