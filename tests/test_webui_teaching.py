"""The web app in a browser: the app teaches itself.

A welcome shown once per browser (and again from Settings) whose examples fill the
composer, a New project dialog that asks the bot in the EA channel, and a
first topic that offers an example.

The browser fixtures (one Chromium per file, a fresh context and stub per
test) and the helpers more than one file uses are in tests/webui_browser.py;
tests/test_webui.py holds the checks that need no browser.
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from webui_browser import (  # noqa: E402,F401  (the fixtures and helpers)
    PHONE, SIDEWAYS, SIZES, SMALL_TARGETS, app, browser, pick, project_row, talk, stub_factory, wait_for,
)
from plain_words import JARGON  # noqa: E402


@SIZES
def test_the_welcome_shows_once_and_again_from_settings(app, size):
    from playwright.sync_api import expect
    page, stub, errors = app(welcome=True, **(PHONE if size == "phone" else {}))
    dlg, card = page.locator("#welcome"), page.locator("#welcome-cards > section.on")
    expect(dlg).to_be_visible()
    expect(card.locator("h2")).to_have_text("Ask in plain words")
    expect(card.locator(".example")).to_have_text(["Reply to Sam and say Tuesday works.", "What is on tomorrow?",
                                                   "Find me an hour with Dana next week."])
    expect(page.locator("#welcome-dots")).to_have_attribute("aria-label", "Card 1 of 3")
    expect(dlg).to_be_focused()  # the dialog itself: no button wears a focus ring on open
    if size == "phone":
        wait_for(lambda: page.evaluate(SMALL_TARGETS), equals=[])
        wait_for(lambda: page.evaluate(SIDEWAYS), equals=[0, 0])
        # A swipe to the left moves on, one to the right comes back.
        box = page.locator("#welcome-cards").bounding_box()
        y = box["y"] + box["height"] / 2
        for x0, x1, title in ((box["x"] + box["width"] - 20, box["x"] + 20, "Nothing goes out without you"),
                              (box["x"] + 20, box["x"] + box["width"] - 20, "Ask in plain words")):
            page.mouse.move(x0, y)
            page.mouse.down()
            page.mouse.move(x1, y, steps=5)
            page.mouse.up()
            expect(card.locator("h2")).to_have_text(title)
            expect(dlg).to_be_visible()  # the swipe began on an example, and did not tap it
    page.click("#welcome-next")
    expect(card.locator("h2")).to_have_text("Nothing goes out without you")
    expect(card).to_contain_text("it waits for you with a Send or Create button, on Home and in the conversation. "
                                 "Nothing is sent until you tap it.")
    expect(page.locator("#welcome-dots")).to_have_attribute("aria-label", "Card 2 of 3")
    page.keyboard.press("ArrowRight")
    expect(card.locator("h2")).to_have_text("Home and your projects")
    expect(card).to_contain_text("Home lists what waits for you, with the conversation beside it (on a phone, the line "
                                 "above the message box). The name at the top left picks one project: its list and its own conversation.")
    expect(card).to_contain_text("The light at the top stays grey while everything works.")  # the colour it has
    expect(page.locator("#welcome-next")).to_have_text("Done")
    expect(page.locator("#welcome-skip")).to_be_hidden()
    page.click("#welcome-next")
    expect(dlg).to_be_hidden()
    wait_for(lambda: page.evaluate("localStorage.getItem('tacitus-welcome-seen')") == "1")  # on the close event
    # Closed once, it stays closed in this browser.
    page.reload()
    page.wait_for_selector("html[data-placed]", state="attached")
    expect(page.locator("#tour-again")).to_be_attached()
    page.wait_for_timeout(300)
    expect(dlg).to_be_hidden()
    # Settings, then "How Tacitus works" opens it again at the first card, the menu closed; Escape closes it.
    page.click("#open-settings")
    page.click("#tour-again")
    expect(dlg).to_be_visible()
    expect(page.locator("#settings")).to_be_hidden()
    expect(card.locator("h2")).to_have_text("Ask in plain words")
    page.keyboard.press("Escape")
    expect(dlg).to_be_hidden()
    assert not errors, errors


@SIZES
def test_an_example_fills_the_composer_in_the_ea_channel(app, size):
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = app(welcome=True, **(PHONE if size == "phone" else {}))
    page.locator("#welcome .example", has_text="Reply to Sam").click()
    expect(page.locator("#welcome")).to_be_hidden()
    expect(page).to_have_url(re.compile(re.escape("#/stream%3A9") + "$"))  # the conversation: its box starts a thread
    expect(page.locator("#to-channel")).to_be_hidden()
    expect(page.locator("#text")).to_be_focused()
    expect(page.locator("#composer")).to_be_in_viewport()
    wait_for(lambda: page.input_value("#text"), equals="Reply to Sam and say Tuesday works.")
    # The name is selected: typing replaces it.
    page.keyboard.type("Alex")
    wait_for(lambda: page.input_value("#text"), equals="Reply to Alex and say Tuesday works.")
    assert not stub.posts
    page.press("#text", "Enter")
    wait_for(lambda: stub.posts)
    assert stub.posts == [{"channel": W.MAIN, "text": "Reply to Alex and say Tuesday works.",
                           "thread_key": None, "file": None}]
    wait_for(lambda: page.evaluate("localStorage.getItem('tacitus-welcome-seen')") == "1")
    assert not errors, errors


def test_no_new_project_in_a_mode_without_rooms(app):
    """The assistant mode has one chat and no project rooms: /api/me says
    rooms false, and with no project the top row's control is a name that
    cannot be pressed. With rooms, the Projects menu offers New project."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = app(rooms=False)
    page.wait_for_selector("html[data-placed]", state="attached")
    for cid in (W.ROOM, W.OLD):  # no project, open or archived
        stub.channels.pop(cid)
    page.reload()
    page.wait_for_selector("html[data-placed]", state="attached")
    expect(page.locator("#all-rooms")).to_be_disabled()
    expect(page.locator("#talk-name")).to_have_text("Everything")
    page2, _stub2, _ = app(rooms=True)
    page2.wait_for_selector("html[data-placed]", state="attached")
    page2.click("#all-rooms")
    expect(page2.locator("#explorer").get_by_role("button", name="New project")).to_be_visible()
    assert not errors, errors


@SIZES
def test_new_project_asks_the_bot_in_the_ea_channel_and_opens_the_conversation(app, size):
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = app(**(PHONE if size == "phone" else {}))
    page.wait_for_selector("html[data-placed]", state="attached")
    def open_new():
        if not page.evaluate("talkShown()"):
            talk(page)
        page.click("#all-rooms")
        page.click("#ex-new")
    open_new()
    dlg, name = page.locator("#room"), page.locator("#room-name")
    expect(dlg).to_be_visible()
    expect(page.locator("#room-title")).to_have_text("New project")
    expect(name).to_be_focused()
    expect(page.locator("label[for=room-name]")).to_have_text("What is the project called?")
    expect(page.locator("#room-hint")).to_have_text("A project gets a colour and a conversation of its own, "
                                                    "which keeps its people, mail and decisions together. Most people "
                                                    "never need one on day one.")
    if size == "phone":
        wait_for(lambda: page.evaluate(SMALL_TARGETS), equals=[])
    # An empty name is refused where it is typed.
    page.click("#room-open")
    expect(page.locator("#room-error")).to_have_text("Type the name of the project.")
    expect(name).to_have_attribute("aria-invalid", "true")
    name.fill(" ")
    expect(page.locator("#room-error")).to_be_hidden()
    page.keyboard.press("Enter")
    expect(page.locator("#room-error")).to_be_visible()
    assert not stub.posts
    # Cancel and Escape close it.
    page.click("#room-cancel")
    expect(dlg).to_be_hidden()
    open_new()
    expect(page.locator("#room-error")).to_be_hidden()
    wait_for(lambda: name.input_value(), equals="")
    page.keyboard.press("Escape")
    expect(dlg).to_be_hidden()
    open_new()
    name.fill("  Spring   tour ")
    page.click("#room-open")
    wait_for(lambda: stub.posts)
    assert stub.posts == [{"channel": W.MAIN, "text": "open a room for Spring tour", "thread_key": None, "file": None}]
    key = next(m for m in stub.messages if m["text"] == "open a room for Spring tour")["thread_key"]
    expect(page).to_have_url(re.compile(re.escape("#/stream%3A9/" + key) + "$"))
    expect(dlg).to_be_hidden()
    expect(page.locator("#messages .msg.own")).to_contain_text("open a room for Spring tour")
    # The bot answers there, and the project arrives in the Projects menu.
    expect(page.locator("#messages .msg.bot")).to_contain_text("Opened #ea-spring-tour")
    wait_for(lambda: page.evaluate("S.channels.some((c) => channelName(c) === 'spring-tour')"))
    if size == "phone":  # the request's conversation has the screen: back to the list, where the top row is
        page.click("#to-channel")
    expect(project_row(page, name="spring-tour").locator(".f-title")).to_have_text("spring-tour")
    page.keyboard.press("Escape")
    if size == "phone":
        wait_for(lambda: page.evaluate(SIDEWAYS), equals=[0, 0])
    assert not errors, errors


@SIZES
def test_a_first_topic_offers_an_example_and_an_empty_project_says_how_to_start(app, size):
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = app(**(PHONE if size == "phone" else {}))
    page.wait_for_selector("html[data-placed]", state="attached")
    url = page.url.split("#")[0]
    page.goto("about:blank")  # the first page's reads and read marks end with it
    stub.messages[:] = [m for m in stub.messages if m["channel"] not in (W.DM, W.MAIN, W.SCHED, W.ROOM)]
    page.goto(url)
    page.wait_for_selector("html[data-placed]", state="attached")
    empty = page.locator("#messages .empty")
    expect(empty.locator("p")).to_have_text("Ask for something in plain words. For example:")  # the EA channel opens first
    example = empty.locator(".example")
    expect(example).to_have_text(["What is on tomorrow?", "Write a reply to Sam and say Tuesday works.", "Find 30 minutes with Alex next week."])  # the first-week tips' asks
    wait_for(lambda: [t for t in empty.all_inner_texts() if JARGON.search(t)], equals=[])
    page.evaluate("location.hash = '#/r1'")
    expect(page.locator("#messages .empty")).to_have_text("Nothing here yet. Write below to start.")
    expect(page.locator("#text")).to_have_attribute("placeholder", "Message Example project")
    pick(page)
    if size == "phone":
        wait_for(lambda: page.evaluate(SMALL_TARGETS), equals=[])
    empty.locator(".example", has_text="Find 30 minutes").click()
    expect(page).to_have_url(re.compile(re.escape("#/stream%3A9") + "$"))
    expect(page.locator("#text")).to_be_focused()
    wait_for(lambda: page.input_value("#text"), equals="Find 30 minutes with Alex next week.")
    wait_for(lambda: page.evaluate("[$('text').selectionStart, $('text').selectionEnd]"), equals=[21, 25])
    assert not errors, errors
