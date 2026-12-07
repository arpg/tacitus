"""The web app in a browser: the state of a topic (docs/webchat.md, The web
app).

Each thread's row in its conversation carries its state's sticker on its
reply line (a shelved one with its age), and the owner's override in an
open thread's header posts and follows the bot's `thread_state` events.

The browser fixtures (one Chromium per file, a fresh context and stub per
test) and the helpers more than one file uses are in tests/webui_browser.py;
tests/test_webui.py holds the checks that need no browser.
"""
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from webui_browser import (  # noqa: E402,F401  (the fixtures and helpers)
    app, browser, frames, open_thread, read, settled, stub_factory, wait_for,
)


# -- the state of a topic (docs/webchat.md, The web app) ------------------

def _card(page, title):
    """The reply line of the thread whose first message starts with `title`,
    on its row in the conversation (back there from an open thread)."""
    page.wait_for_selector("html[data-placed]", state="attached")
    if page.evaluate("inThread()"):
        page.click("#to-channel")
    return page.locator(f"#messages .trow:has(> .msg:first-of-type:has-text({json.dumps(title)})) .rline")


def test_each_card_shows_its_state_as_a_sticker_with_the_reason(app):
    from playwright.sync_api import expect
    page, stub, errors = app()
    page.wait_for_selector("html[data-placed]", state="attached")
    _card(page, "Draft a reply")
    page.wait_for_selector(".rline .sticker")
    for title, state, word in (("Draft a reply", "needs_you", "Needs you"), ("Markup check", "done", "Done"),
                               ("Here is the figure", "working", "Working")):
        card = _card(page, title)
        reason = stub.states[(card.get_attribute("data-channel"), card.get_attribute("data-thread"))]["reason"]
        expect(card.locator(f".sticker.st-{state}")).to_have_text(word)
        expect(card).to_have_attribute("title", reason)
        expect(card.locator(".sticker")).to_have_attribute("aria-label", f"{word}: {reason}")
    # A thread with no state (`none`) has no sticker and no title.
    expect(_card(page, "Weekly plan").locator(".sticker")).to_have_count(0)
    wait_for(lambda: _card(page, "Weekly plan").get_attribute("title") is None)
    # Working pulses, except under reduced motion, which stops every animation.
    css = read("app.css")
    assert "animation: pulse" in css[css.index(".st-working::before"):]
    assert "*, ::before, ::after, ::backdrop { animation: none !important;" in css
    assert not errors, errors


def test_a_late_answer_to_done_never_undoes_a_state_the_bot_sent_since(app):
    """The owner taps Done; before the slow answer to it comes, a rule
    moves the thread back to Needs you. The answer, when it comes, is older
    than that event: the button and the sticker stay as the event left them."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = app(setup=lambda stub: stub.slow.update({"POST /threads/": 1.0}))
    tk = stub.messages[0]["thread_key"]
    btn = page.locator("#thread-state")
    open_thread(page, "Draft a reply")
    expect(btn).to_have_text("Done")
    with page.expect_response(lambda r: r.url.endswith("/state")) as answer:
        btn.click()
        wait_for(lambda: stub.state_posts)
        stub.set_state(W.MAIN, tk, "needs_you", reason="A new message asks for you.")
        expect(btn).to_have_text("Done")
    answer.value.finished()
    frames(page)
    expect(btn).to_have_text("Done")  # main's app turned it back to Not done here
    settled(page)  # the answer to the tap is in and drawn
    expect(btn).to_have_text("Done")
    card = _card(page, "Draft a reply")
    expect(card.locator(".sticker.st-needs_you")).to_be_visible()
    expect(card).to_have_attribute("title", "A new message asks for you.")
    assert not errors, errors


def test_the_override_posts_and_the_sticker_follows_the_event(app):
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = app()
    tk = stub.messages[0]["thread_key"]
    btn = page.locator("#thread-state")
    open_thread(page, "Draft a reply")
    expect(btn).to_have_text("Done")
    btn.click()
    wait_for(lambda: stub.state_posts)
    assert stub.state_posts == [{"channel": W.MAIN, "thread_key": tk, "state": "done"}]
    expect(btn).to_have_text("Not done")
    card = _card(page, "Draft a reply")
    expect(card.locator(".sticker")).to_have_text("Done")  # its row in the conversation
    expect(card).to_have_attribute("title", "You set this.")  # the bot's reason, from its answer and event
    # A rule moves it back: the event alone changes the sticker and the button.
    stub.set_state(W.MAIN, tk, "needs_you", reason="A new message asks for you.")
    expect(card.locator(".sticker.st-needs_you")).to_be_visible()
    expect(card).to_have_attribute("title", "A new message asks for you.")
    open_thread(page, "Draft a reply")
    expect(btn).to_have_text("Done")
    # Not done sends needs_you, once its label has stood long enough to be
    # the one aimed at: a tap right after a rule flipped it (a card's Done,
    # then the header's Done at once) was aimed at the old label and does nothing.
    stub.set_state(W.MAIN, tk, "done", reason="The card was acted on.")
    expect(btn).to_have_text("Not done")
    btn.click()
    page.wait_for_timeout(400)
    wait_for(lambda: len(stub.state_posts), equals=1)
    page.wait_for_timeout(1500)
    btn.click()
    wait_for(lambda: len(stub.state_posts) == 2)
    assert stub.state_posts[1]["state"] == "needs_you"
    expect(_card(page, "Draft a reply").locator(".sticker.st-needs_you")).to_be_visible()
    assert not errors, errors


def test_a_relayed_phone_kept_off_the_card_buttons_is_told_so_on_done(app):
    """Done can answer a close card or close an item, so the bot refuses
    it from a phone the relay keeps off the card buttons (403). The app
    shows the plain words the card buttons use, and the sticker goes back."""
    from playwright.sync_api import expect
    page, stub, errors = app()
    open_thread(page, "Draft a reply")
    btn = page.locator("#thread-state")
    expect(btn).to_have_text("Done")
    page.evaluate("""() => {
        T = { ...DIRECT, relay: true, rec: { hosted: false },
              api: (m, p, b) => p.endsWith('/state')
                  ? Promise.resolve(new Response(JSON.stringify(
                      { error: "a device paired on the relay's origin may not act on a card" }),
                      { status: 403, headers: { 'content-type': 'application/json' } }))
                  : DIRECT.api(m, p, b) };
    }""")
    btn.click()
    expect(page.locator("#toast")).to_have_text(
        "Approve this in Tacitus on your computer: this phone does not press card buttons "
        "unless you allow it there.")
    expect(btn).to_have_text("Done")
    expect(_card(page, "Draft a reply").locator(".sticker")).not_to_have_text("Done")
    assert stub.state_posts == []
    open_thread(page, "Draft a reply")
    # the owner's own browser is told what failed, as before
    page.evaluate("T = DIRECT")
    page.evaluate("""() => { const real = DIRECT.api; DIRECT.api = (m, p, b) => p.endsWith('/state')
        ? Promise.resolve(new Response(JSON.stringify({ error: 'no such thread' }),
                                       { status: 404, headers: { 'content-type': 'application/json' } }))
        : real(m, p, b); }""")
    page.wait_for_timeout(1600)  # the header's tap guard after a label change
    btn.click()
    expect(page.locator("#toast")).to_have_text("Not changed: no such thread")
    assert not errors, errors


def test_a_state_the_bot_shelves_shows_its_age(app):
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = app()
    expect(page.locator("#live.on")).to_be_attached()  # the stream is open: the events below reach the page
    tk = stub.messages[0]["thread_key"]
    stub.set_state(W.MAIN, tk, "needs_you", reason="The card still has its Send button.",
                   at=time.time() - 8 * 86400 - 60, stale=True)
    # its card keeps a muted sticker with its age, which counts from the last
    # message (the stub's, three days ago less a minute), not from the state's
    # eight days, as the bot ages the shelf
    sticker = _card(page, "Draft a reply").locator(".sticker")
    expect(sticker).to_have_text("Needs you · 2 days")
    expect(sticker).to_have_class(re.compile(r"\bstale\b"))
    # a state the owner set ages from the owner's tap
    stub.set_state(W.MAIN, tk, "needs_you", "owner", "You set this.", at=time.time() - 10 * 86400 - 60, stale=True)
    expect(sticker).to_have_text("Needs you · 10 days")
    # the owner's Not done makes it fresh again
    stub.set_state(W.MAIN, tk, "needs_you", "owner", "You set this.")
    expect(sticker).to_have_text("Needs you")
    assert not errors, errors
