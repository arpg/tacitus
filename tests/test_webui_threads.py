"""A conversation is a channel of threads (docs/webchat.md, Threads), as a
person sees it: each thread once, as its first message, in time order; a
card that waits for a tap on its thread's row; an old link that opens its
thread over its channel; a late reply that moves no row; earlier threads
read as the scroll reaches the top. Made-up data only.

The browser fixtures and the helpers more than one file uses are in
tests/webui_browser.py.
"""
from __future__ import annotations

import re
import sys
import time
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
from webui_browser import _request, app, browser, settled, pick, talk, stub_factory, wait_for  # noqa: E402,F401  (the fixtures)

PHONE = {"viewport": {"width": 382, "height": 678}, "context": {"has_touch": True, "is_mobile": True, "device_scale_factor": 2}}


def _talk(page):
    from playwright.sync_api import expect
    page.wait_for_selector("html[data-placed]", state="attached")
    if not page.evaluate("talkShown()"):
        talk(page)
    expect(page.locator("#messages .trow").first).to_be_visible()


@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_a_card_that_waits_shows_on_its_thread_s_row_and_answers_there(app, size):
    """A Send card posted in a thread waits on that thread's row in the
    channel, whole, with its buttons: nothing that needs the owner hides
    inside a thread. Its press is the card's own; answered, it leaves the
    row and the reply line says what came of it."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = app(**(PHONE if size == "phone" else {}))
    _talk(page)
    ask = stub.add(W.MAIN, "Reply to the venue about the dates.", author="owner", event="message")
    stub.add(W.MAIN, "", kind="card", thread_key=ask["thread_key"], event="card", card={
        "kind": "send", "title": ":lock: *Send this reply?*", "fields": [], "lines": [], "body": "The dates work.",
        "quoted": "", "actions": [{"id": "send", "label": "Send", "value": "s", "style": "primary", "word": "send"}],
        "select": None, "block_id": "", "footer": "", "fallback_text": "Send this reply?", "thread_ts": ask["thread_key"],
        "ea_channel": W.MAIN, "content_fingerprint": "", "no_default": False})
    row = page.locator(f"#messages .trow[data-thread='{ask['thread_key']}']")
    expect(row.locator(".card")).to_contain_text("Send this reply?")
    expect(row.locator(".rline .r-n")).to_have_text("1 reply")
    row.locator(".card").get_by_role("button", name="Send").click()
    wait_for(lambda: [c["action_id"] for c in stub.clicks], equals=["send"])
    expect(row.locator(".card button")).to_have_count(0)  # answered: no button waits on the row
    assert not errors, errors


def test_a_link_to_a_thread_opens_it_over_its_channel_and_back_goes_to_the_channel(app):
    """An old link to a thread (a notification, a card's pointer, a link in
    a message, `#/<place>/<thread>/<message>`) opens that thread in the
    conversation, its message ringed; the row back shows the channel with
    the thread's row in it."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = app()
    page.wait_for_selector("html[data-placed]", state="attached")
    weekly = [m for m in stub.messages if m["thread_key"] == W.WEEKLY]
    link = page.evaluate("([c, t, i]) => hashFor(c, t) + '/' + encodeURIComponent(i)", [W.MAIN, W.WEEKLY, weekly[1]["id"]])
    page.goto(page.url.split("#")[0] + link)
    expect(page.locator("#thread-title")).to_contain_text("Weekly plan")
    expect(page.locator(f"#messages .msg[data-id='{weekly[1]['id']}']")).to_have_class(re.compile(r"\bhit\b"))
    expect(page.locator("#to-channel")).to_have_attribute("aria-label", "Back to Everything")
    page.click("#to-channel")
    expect(page.locator(f"#messages .trow[data-thread='{W.WEEKLY}']")).to_be_visible()
    expect(page.locator("#thread-title")).to_be_hidden()
    assert not errors, errors


def test_back_in_a_conversation_leaves_history_as_the_phones_own_back_does(app):
    """The row back of an open conversation goes back in history when the
    list it leads to is the entry behind: the phone's own Back then goes on
    to the place before that list, never into the conversation just left,
    and a second tap before the page moves takes no second step. A link on
    a fresh page has no such entry behind: Back shows the list and the app
    stays on screen."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = app(**PHONE)
    _talk(page)
    pick(page, "Example project")
    expect(page.locator("#talk-name")).to_have_text("Example project")
    room = page.evaluate("S.pick")
    page.evaluate("goTo(location.hash)")  # the address already on show makes no entry: this one keeps what it holds
    wait_for(lambda: page.evaluate("history.state.pick"), equals=room)
    page.locator("#messages .trow .rline").first.click()  # Chat, then the project's list, then its conversation
    expect(page.locator("#to-channel")).to_have_attribute("aria-label", "Back to Example project")
    page.evaluate("$('to-channel').click(); $('to-channel').click()")  # two taps before the page moves
    expect(page.locator("#to-channel")).to_be_hidden()
    expect(page.locator("#talk-name")).to_have_text("Example project")  # one step back, not two
    page.go_back()  # the phone's own Back
    expect(page.locator("#talk-name")).to_have_text("Everything")
    expect(page.locator("#to-channel")).to_be_hidden()  # the list before, not the conversation again
    link = page.evaluate("([c, t]) => hashFor(c, t)", [W.MAIN, W.WEEKLY])
    base = page.url.split("#")[0]
    page.goto("about:blank")
    page.goto(base + link)  # a fresh page on a conversation: the entry behind is no place of the app
    expect(page.locator("#thread-title")).to_contain_text("Weekly plan")
    page.click("#to-channel")
    expect(page.locator(f"#messages .trow[data-thread='{W.WEEKLY}']")).to_be_visible()
    expect(page.locator("#to-channel")).to_be_hidden()
    assert not errors, errors


def test_a_late_reply_in_an_old_thread_moves_no_row(app):
    """A reply the bot posts in the oldest thread keeps that thread's row in
    its place: its reply line, its last words and its count of new messages change,
    and nothing is reordered."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = app()
    _talk(page)
    rows = page.locator("#messages .trow")
    expect(rows.first).to_be_visible()
    order = wait_for(lambda: rows.evaluate_all("(rs) => rs.map((r) => r.dataset.thread)"))
    oldest = order[0]
    stub.emit_bot(W.MAIN, "One more thing on this, much later.", thread_key=oldest)
    line = page.locator(f"#messages .trow[data-thread='{oldest}'] .rline")
    expect(line.locator(".r-text")).to_have_text("One more thing on this, much later.")
    expect(line.locator(".r-new")).to_have_text("1 new")
    wait_for(lambda: rows.evaluate_all("(rs) => rs.map((r) => r.dataset.thread)"), equals=order)
    assert not errors, errors


def test_earlier_threads_come_as_the_scroll_reaches_the_top(app):
    """A conversation with more threads than one read holds shows the newest
    by the box; Show earlier at the top, or the scroll reaching it, reads the
    ones before, and the threads on screen stay where they were."""
    from playwright.sync_api import expect
    import webui_stub_server as W

    def many(stub):
        for i in range(60):
            stub.add(W.ROOM, f"Field question {i:02d}", author="owner", at=time.time() - 3600 + i)
    page, stub, errors = app(setup=many)
    page.wait_for_selector("html[data-placed]", state="attached")
    page.evaluate(f"goTo(hashFor({W.ROOM!r}))")
    rows = page.locator("#messages .trow")
    expect(rows).to_have_count(50)
    expect(rows.last).to_contain_text("Field question 59")
    expect(page.locator("#messages > .more")).to_have_text("Show earlier")
    settled(page)
    top = page.locator("#messages .trow", has_text="Field question 10")
    at = page.evaluate("""() => { $('messages').scrollTop = 0; $('messages').dispatchEvent(new Event('scroll'));
        return [...document.querySelectorAll('#messages .trow')].find((r) => r.textContent.includes('Field question 10')).getBoundingClientRect().top; }""")
    expect(rows).to_have_count(61)  # every question and the room's own note
    expect(rows.first).to_contain_text("Project notes live here.")
    expect(page.locator("#messages > .more")).to_have_count(0)
    wait_for(lambda: abs(top.bounding_box()["y"] - at) < 2)  # the earlier ones above it: nothing moved under the finger
    assert not errors, errors


def test_reopening_the_installed_phone_app_returns_the_list_to_the_latest_chat(app):
    from playwright.sync_api import expect
    import webui_stub_server as W

    def setup(stub):
        for i in range(15):
            stub.add(W.MAIN, f"Question {i}", author="owner")
            stub.add(W.MAIN, f"Weekly reply {i}", thread_key=W.WEEKLY)

    page, _stub, errors = app(**PHONE, setup=setup, init="""
        Object.defineProperty(navigator, 'standalone', {value: true});
        let visibility = 'visible';
        Object.defineProperty(document, 'visibilityState', {get: () => visibility});
        window.reopen = () => {
            for (const state of ['hidden', 'visible']) {
                visibility = state;
                document.dispatchEvent(new Event('visibilitychange'));
            }
        };
    """)
    _talk(page)
    newest = page.locator("#messages .trow").last
    expect(newest).to_contain_text("Question 14")
    expect(newest).to_be_in_viewport()
    page.evaluate("$('messages').scrollTop = 250")
    settled(page)
    expect(newest).not_to_be_in_viewport()
    page.evaluate("reopen()")
    expect(newest).to_be_in_viewport()

    page.locator(f'#messages .trow[data-thread="{W.WEEKLY}"] .rline').click()
    reply = page.locator("#messages .msg").last
    expect(reply).to_contain_text("Weekly reply 14")
    expect(reply).to_be_in_viewport()
    page.evaluate("$('messages').scrollTop = 250")
    settled(page)
    expect(reply).not_to_be_in_viewport()
    page.evaluate("reopen()")
    settled(page)
    wait_for(lambda: page.evaluate("$('messages').scrollTop"), equals=250)
    assert not errors, errors


def test_on_a_phone_an_open_conversation_is_one_row_and_on_a_computer_the_top_row_stays(app):
    """An open conversation's header is one row: Back (an arrow, its label
    names the list it opens), the title, Claude and Done. On a phone it is
    the only row: the top row and the line for Today are hidden, as with
    the keyboard up, and Back brings them back with the list. On a
    computer the top row and the line stay above it, in a narrow window
    too."""
    from playwright.sync_api import expect
    import home_fixtures as F
    import webui_stub_server as W
    rows = "[...document.querySelectorAll('#channels, #thread > .bar')].map((e) => Math.round(e.getBoundingClientRect().height))"
    page, stub, errors = app(**PHONE, home=F.payload("normal", dm=W.DM, main=W.MAIN), home_src=lambda tz: F.sources("normal", dm=W.DM, main=W.MAIN))
    _talk(page)
    wait_for(lambda: page.evaluate(rows), equals=[53, 0])  # a list: the top row, and no header of its own
    expect(page.locator("#today-peek")).to_be_visible()
    page.locator(f'#messages .trow[data-thread="{W.WEEKLY}"] .rline').click()
    expect(page.locator("#thread-title")).to_contain_text("Weekly plan")
    wait_for(lambda: page.evaluate(rows), equals=[0, 53])
    back = page.locator("#to-channel")
    expect(back).to_have_attribute("aria-label", "Back to Everything")
    expect(back).to_have_text("")  # the arrow alone
    expect(page.locator("#channels")).to_be_hidden()
    expect(page.locator("#today-peek")).to_be_hidden()
    wait_for(lambda: page.evaluate("(r => [Math.round(r.top), $('thread-title').clientWidth >= 60])($('thread').querySelector('.bar').getBoundingClientRect())"),
             equals=[0, True])
    back.click()
    expect(page.locator("#all-rooms")).to_be_visible()
    expect(page.locator("#today-peek")).to_be_visible()
    wide, _stub, errors2 = app()
    _talk(wide)
    wide.locator(f'#messages .trow[data-thread="{W.WEEKLY}"] .rline').click()
    expect(wide.locator("#thread-title")).to_contain_text("Weekly plan")
    wait_for(lambda: wide.evaluate(rows), equals=[53, 53])
    expect(wide.locator("#all-rooms")).to_be_visible()
    expect(wide.locator("#talk-name")).to_have_text("Everything")  # the list Back opens
    narrow, _stub, errors3 = app(viewport={"width": 820, "height": 1000}, home=F.payload("normal", dm=W.DM, main=W.MAIN),
                                 home_src=lambda tz: F.sources("normal", dm=W.DM, main=W.MAIN))  # a computer's window, taller than wide
    _talk(narrow)
    narrow.locator(f'#messages .trow[data-thread="{W.WEEKLY}"] .rline').click()
    expect(narrow.locator("#thread-title")).to_contain_text("Weekly plan")
    wait_for(lambda: narrow.evaluate(rows), equals=[53, 53])
    expect(narrow.locator("#today-peek")).to_be_visible()
    assert not errors and not errors2 and not errors3, (errors, errors2, errors3)
