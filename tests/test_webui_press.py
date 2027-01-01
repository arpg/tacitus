"""A press is never lost to a redraw. News can come between finger down and
finger up (a stream event, Home's read, a timer that draws), and a browser
drops the click of a control replaced meanwhile: a tap on Send that sends
nothing. The app holds what would draw until the press is over (PRESS in
app.js), then draws it. Beside it: a search cleared as a conversation opens
never paints the list over it, `wait_for` lets a test's own request
handlers run, and on a phone a row or a chip shows that it is pressed.
Made-up data only."""
from __future__ import annotations

import sys
import threading
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import webui_layout as L  # noqa: E402
import webui_stub_server as W  # noqa: E402
from test_webui_item_card import SEND_ACTS, drafted, item_app, opened  # noqa: E402
from webui_browser import app, browser, settled, stub_factory, wait_for  # noqa: E402,F401  (the fixtures)

SIZE = (1187, 857)
REF = "reply:response-r1"


def card(kind):
    return {"kind": kind, "title": "*Confirm send*", "fields": [{"label": "To", "value": "sam.rivera@example.org"}],
            "lines": [], "body": "Thursday works.", "quoted": "", "actions": SEND_ACTS, "select": None, "block_id": "",
            "footer": "", "fallback_text": "Send", "thread_ts": "", "ea_channel": W.MAIN, "content_fingerprint": "",
            "no_default": False}


def ready_to_send(app, place):
    """The app with a Send card on show at `place`: (page, stub, errors, its
    button, the news that draws the card's place again)."""
    state: dict = {}
    page, stub, errors = item_app(app, SIZE, state, cards_in_thread=True)
    if place == "item":
        send = drafted(page, stub, state)
        button = opened(page, REF).locator("button[data-action='approve_send']")

        def news():
            stub.change(send, "update", text="News")
            stub.set_home(stub.real_payload())
    else:
        ask = stub.add(W.MAIN, "Draft the seminar reply.", author="owner", event="message")
        send = stub.add(W.MAIN, "", kind="card", thread_key=ask["thread_key"], event="card",
                        card=card("question" if place == "row" else "send"))
        L.go(page, f"#/{W.MAIN}" + (f"/{ask['thread_key']}" if place == "thread" else ""))
        L.talk(page)
        button = page.locator(f"#messages .msg[data-id='{send['id']}'] button[data-action='approve_send']")

        def news():
            stub.change(send, "update", text="News")
            stub.add(W.MAIN, "One more line.", thread_key=ask["thread_key"], event="message")
    return page, stub, errors, send, button, news


def heard(page, stub):
    """The page has the stub's last event, and the reads it brings are done."""
    wait_for(lambda: page.evaluate("S.lastSeq") >= stub.eseq)
    page.wait_for_timeout(400)  # nothing draws while the press is down: the reads come 300 ms after an event


@pytest.mark.parametrize("place", ["item", "row", "thread"])
def test_a_press_on_send_counts_when_news_comes_before_the_finger_lifts(app, place):
    from playwright.sync_api import expect
    page, stub, errors, send, button, news = ready_to_send(app, place)
    expect(button).to_be_visible()
    settled(page)
    button.hover()
    page.mouse.down()
    news()
    heard(page, stub)
    page.mouse.up()
    wait_for(lambda: [(c["id"], c["action_id"]) for c in stub.clicks], equals=[(send["id"], "approve_send")])
    expect(page.locator("html")).to_have_attribute("data-calls", "0")  # what waited is let go
    if place == "thread":
        expect(page.locator("#messages")).to_contain_text("One more line.")
    if place == "row":
        expect(page.locator("#messages .rline", has_text="One more line.")).to_have_count(1)
    assert not errors, errors


def held_down(page, row):
    """The mouse pressed on `row`, and still down."""
    settled(page)
    row.hover()
    page.mouse.down()


def test_a_press_on_a_row_of_find_counts_when_the_answer_comes_before_the_finger_lifts(app):
    """A row of Find is a list option, no button: the search's answer draws
    the rows again, and the tap still opens the one pressed."""
    from playwright.sync_api import expect
    page, stub, errors = item_app(app, SIZE, {})
    let, find = threading.Event(), stub.find_or_ask
    stub.find_or_ask = lambda *a, **kw: (let.wait(20), find(*a, **kw))[1]
    try:
        page.keyboard.press("Control+k")
        page.fill("#find-q", "weekly")
        page.locator("#find-list .f-ask").hover()
        page.mouse.down()
        wait_for(lambda: page.evaluate("document.documentElement.dataset.calls") != "0")  # the search is on its way
        let.set()
        page.wait_for_timeout(300)  # nothing draws while the press is down: the answer is in by now
        page.mouse.up()
        expect(page.locator("dialog#find")).to_be_hidden()
        expect(page.locator("#text")).to_have_value("weekly")
    finally:
        let.set()
    assert not errors, errors


def test_on_a_phone_a_row_or_a_chip_under_a_finger_shows_it_is_pressed(app):
    """A phone has no hover, so the things a person taps most answer the
    press itself: a row of Today, a conversation's row, a colour that is
    not picked, a Recent button, a row of Find and a row of Projects take
    the pressed ground while the finger is down, and their own again when
    it slides off. A conversation's row shows it on its reply line, with
    the line's edge. A press on a button or a card inside a row moves the
    row not at all."""
    from playwright.sync_api import expect
    page, stub, errors = item_app(app, (382, 678), {})
    for name in ("First field project", "Second field project", "Third field project"):
        stub.add_room(name)
    wait_for(lambda: page.evaluate("S.lastSeq") >= stub.eseq)
    token = page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--hover').trim()")  # a constant of the stylesheet
    hover = "rgb({}, {}, {})".format(*(int(token[i:i + 2], 16) for i in (1, 3, 5)))

    def answers(under, painted=None, edge=False):
        painted = painted or under
        ground = lambda: painted.evaluate("(el) => getComputedStyle(el).backgroundColor")  # noqa: E731
        wait_for(lambda: ground() != hover)  # at rest it has its own ground
        held_down(page, under)
        wait_for(ground, equals=hover)
        if edge:
            wait_for(lambda: painted.evaluate("(el) => getComputedStyle(el).borderTopColor.includes('rgba(0, 0, 0, 0)')"), equals=False)
        page.mouse.move(5, 5)
        page.mouse.up()
        wait_for(lambda: ground() != hover)

    def spared(inside):
        """The row's own ground stays while the press is on `inside`: one look
        at both, since news held by a long press draws the row again."""
        held_down(page, inside)
        wait_for(lambda: inside.evaluate("""(el, hover) => { const row = el.closest('.trow, .h-block'), on = row.querySelector('.rline') || row;
            return el.matches(':active') && getComputedStyle(on).backgroundColor !== hover && !on.getAnimations().length
                && (on === row || getComputedStyle(on).borderTopColor.includes('rgba(0, 0, 0, 0)')); }""", hover))
        page.mouse.move(5, 5)
        page.mouse.up()

    today = page.locator(".h-list .h-block:not(.sel)").nth(1)
    answers(today.locator("> a"), today)
    spared(page.locator(".h-list .h-block:not(.sel) .h-menu").first)
    page.click("#today-close")
    row = page.locator(f'#messages .trow[data-thread="{W.WEEKLY}"]')
    answers(row.locator(".msg .text").first, row.locator(".rline"), edge=True)
    waits = page.locator("#messages .trow:has(.card)").first
    spared(waits.locator(".reactions button.chip").first)
    spared(waits.locator(".card .card-title").first)
    answers(page.locator("#channel-list .chip.room:not(.on)").first)
    answers(page.locator("#recent .rc").first)
    page.click("#search-open")
    answers(page.locator("#find-list .f-row:not(.on)").first)
    page.keyboard.press("Escape")
    page.click("#all-rooms")
    project = page.locator("#ex-list .ex-row:not(.on)").first
    answers(project.locator(".f-title"), project)
    expect(page.locator("dialog#explorer")).to_be_visible()  # a finger that slid off picked nothing
    assert not errors, errors


def test_a_press_on_a_project_counts_when_the_projects_change_before_the_finger_lifts(app):
    from playwright.sync_api import expect
    page, stub, errors = item_app(app, SIZE, {})
    for name in ("First field project", "Second field project", "Third field project"):
        room = stub.add_room(name)["id"]
    wait_for(lambda: page.evaluate("S.lastSeq") >= stub.eseq)
    page.evaluate("openExplorer()")
    row = page.locator("#ex-list .ex-row", has_text="third-field-project")
    held_down(page, row.locator(".f-title"))
    stub.change_room(room, name="ea-third-renamed-project")
    heard(page, stub)
    page.mouse.up()
    expect(page.locator("dialog#explorer")).to_be_hidden()
    wait_for(lambda: page.evaluate("decodeURIComponent(location.hash)"), equals=f"#/{room}")
    assert not errors, errors


@pytest.mark.parametrize("part", [".rline", ".msg .text"])
def test_a_press_on_a_conversation_counts_when_its_row_is_drawn_again(app, part):
    """The row's link, and its words beside the link, which open it too."""
    page, stub, errors = item_app(app, SIZE, {})
    L.go(page, f"#/{W.MAIN}")
    L.talk(page)
    held_down(page, page.locator(f'#messages .trow[data-thread="{W.WEEKLY}"] {part}').first)
    stub.add(W.MAIN, "One more line.", thread_key=W.WEEKLY, event="message")
    heard(page, stub)
    page.mouse.up()
    wait_for(lambda: page.evaluate("S.thread"), equals=W.WEEKLY)
    assert not errors, errors


def test_a_press_on_a_conversation_counts_when_the_search_draws_the_list(app):
    """The filter's timer draws the list with no call when its words were
    looked up before, so nothing but the timer itself waits for the press."""
    page, _stub, errors = item_app(app, SIZE, {})
    L.go(page, f"#/{W.MAIN}")
    L.talk(page)
    page.click("#talk-find")
    page.fill("#talk-q", "weekly")
    wait_for(lambda: page.evaluate("[...TALKQ.hit.keys()].some((k) => k.endsWith('weekly'))"))
    held_down(page, page.locator(f'#messages .trow[data-thread="{W.WEEKLY}"] .rline'))
    page.evaluate("talkSearchSoon()")
    page.wait_for_timeout(400)  # nothing draws while the press is down: the timer runs 200 ms after the last key
    page.mouse.up()
    wait_for(lambda: page.evaluate("S.thread"), equals=W.WEEKLY)
    assert not errors, errors


def test_news_held_by_a_press_is_not_drawn_once_the_app_has_stopped(app):
    """The app stops on a notice while a finger is down: what was held has
    no page to draw in."""
    from playwright.sync_api import expect
    page, stub, errors, _send, button, news = ready_to_send(app, "thread")
    expect(button).to_be_visible()
    held_down(page, button)
    news()
    wait_for(lambda: page.evaluate("PRESS.held.length") > 0)
    page.evaluate("halt('Made up.')")
    page.mouse.up()
    wait_for(lambda: page.evaluate("PRESS.held.length"), equals=0)
    expect(page.locator("main.refusal")).to_contain_text("Made up.")
    assert not errors, errors


@pytest.mark.parametrize("end", ["elsewhere", "cancel", "never"])
def test_a_press_that_is_no_tap_lets_the_news_draw(app, end):
    """A finger that slides off, a scroll that takes the press over, and a
    press whose end the page never hears of: the news draws all the same,
    in the order it came, and nothing is sent."""
    from playwright.sync_api import expect
    page, stub, errors, _send, button, news = ready_to_send(app, "thread")
    expect(button).to_be_visible()
    settled(page)
    button.hover()
    page.mouse.down()
    news()
    wait_for(lambda: page.evaluate("S.lastSeq") >= stub.eseq)
    expect(page.locator("#messages")).not_to_contain_text("One more line.")
    if end == "elsewhere":
        page.mouse.move(5, 5)
        page.mouse.up()
    elif end == "cancel":
        page.evaluate("dispatchEvent(new PointerEvent('pointercancel'))")
    expect(page.locator("#messages")).to_contain_text("One more line.")
    wait_for(lambda: page.evaluate("PRESS.held.length"), equals=0)
    page.mouse.up()
    settled(page)
    wait_for(lambda: stub.clicks, equals=[])
    assert not errors, errors


def test_a_search_cleared_as_a_conversation_opens_leaves_it_on_show(app):
    """The search looks its words up a moment after the last key. Cleared
    in that moment, it draws the list again, and never over a conversation
    opened meanwhile."""
    from playwright.sync_api import expect
    page, stub, errors = item_app(app, SIZE, {})
    L.go(page, f"#/{W.MAIN}")
    L.talk(page)
    page.click("#talk-find")
    page.evaluate("""(tk) => { const q = $('talk-q');
        q.value = 'weekly plan'; q.dispatchEvent(new Event('input'));
        q.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
        document.querySelector(`#messages .trow[data-thread="${tk}"] .rline`).click(); }""", W.WEEKLY)
    expect(page.locator("#thread-title")).to_contain_text("Weekly plan")
    page.wait_for_timeout(500)  # nothing draws: the look-up would come 200 ms after the last key
    expect(page.locator("#messages .trow")).to_have_count(0)
    expect(page.locator("#messages .msg")).to_have_count(3)
    assert not errors, errors


def test_wait_for_runs_a_tests_own_request_handler(app):
    """A request that leaves the page while `wait_for` looks still reaches
    the handler of page.route."""
    page, _stub, _errors = app(context={"service_workers": "block"})
    asked = []
    page.route("**/made-up", lambda route: (asked.append(route.request.url), route.abort()))
    page.evaluate("void setTimeout(() => fetch('/made-up').catch(() => {}), 200)")
    wait_for(lambda: len(asked), equals=1)
