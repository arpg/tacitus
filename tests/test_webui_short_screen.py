"""A short screen (docs/webchat.md, A short screen), as a person sees it: a
foldable phone on its side (867x587 open, 951 in Safari, 669 and 594 wide)
and any phone with its keyboard up. Home and the conversation side by side
on a phone on its side; with the keyboard up the pane that holds the field
takes all the keyboard leaves, its header one row and its box at the
visual viewport's foot; under 480px tall an open conversation takes the
screen; the project tag's list, Earlier and the dialogs fit what the
screen shows, and so does the status sheet with its history. The keyboard
comes two ways: the window shrinks with it (iOS 27), or only the visual
viewport does (older iOS). Made-up data only.

The browser fixtures and the helpers more than one file uses are in
tests/webui_browser.py.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import home_fixtures as F  # noqa: E402
import webui_layout as L  # noqa: E402
from webui_browser import (  # noqa: E402,F401  (the fixtures)
    FAKE_VIEWPORT, SIDEWAYS, SMALL_TARGETS, app, browser, first_drawn, frames, open_today, settled, stub_factory,
    wait_for,
)

TOUCH = {"has_touch": True, "is_mobile": True, "device_scale_factor": 2}
PROJECTS = ["Ocean sensors paper", "Rover field trial", "Grant renewal", "Lab onboarding", "Teaching autumn",
            "Hiring committee", "Lidar dataset", "Workshop talk"]
# (width, height with no keyboard, height with the keyboard up)
KEYBOARD = [(951, 400, 230), (867, 587, 241), (669, 380, 220), (382, 678, 306), (382, 678, 400), (594, 820, 420)]

# Where each part is drawn, and what the visual viewport shows: [top, bottom, left, right] each, or None when hidden.
BOXES = """() => {
  const box = (sel) => { const el = document.querySelector(sel); if (!el) return null; const r = el.getBoundingClientRect();
    return r.width && r.height ? [r.top, r.bottom, r.left, r.right] : null; };
  const vv = window.visualViewport;
  return { thread: box('#thread'), bar: box('#thread > .bar'), composer: box('#composer'), messages: box('#messages'),
    home: box('#threads'), top: box('#channels'), chips: box('#channel-list'), tag: box('#tag-box'), find: box('#tag-box input'),
    seen: [vv.offsetTop, vv.offsetTop + vv.height], buttons: [...document.querySelectorAll('#thread > .bar button')]
      .filter((b) => b.getBoundingClientRect().width).map((b) => b.getBoundingClientRect().top),
    classes: document.body.className };
}"""


def open_at(app, width, height, **kw):
    """The app on Home on a touch screen at width x height, with eight
    projects (the tag's list has its search field) and a visual viewport
    the test moves as a keyboard does."""
    import webui_stub_server as W

    def setup(stub):
        for name in PROJECTS:
            stub.add_room(name)

    page, stub, errors = app(viewport={"width": width, "height": height}, init=FAKE_VIEWPORT, setup=setup,
                             context={"timezone_id": F.ZONE_NAME, **TOUCH},
                             home=F.payload("normal", dm=W.DM, main=W.MAIN),
                             home_src=kw.pop("home_src", lambda tz: F.sources("normal", dm=W.DM, main=W.MAIN)), **kw)
    page.wait_for_selector("html[data-placed]", state="attached")
    page.evaluate(f"__vv.width = {width}; __vv.height = {height}; dispatchEvent(new Event('resize'))")  # the screen with no keyboard
    first_drawn(page)
    return page, stub, errors


def talk_open(page):
    """The conversation starts in view."""
    from playwright.sync_api import expect
    expect(page.locator("#messages")).to_be_visible()


def keyboard(page, width, height, field="#text", resize=True):
    """The keyboard comes up for `field`: the window shrinks with it
    (`resize`, iOS 27), or only the visual viewport does."""
    page.focus(field)
    if resize:
        page.set_viewport_size({"width": width, "height": height})
    page.evaluate(f"__vv.height = {height}; __vv.dispatchEvent(new Event('resize'))")


def keyboard_down(page, width, height):
    page.evaluate("document.activeElement.blur()")
    page.set_viewport_size({"width": width, "height": height})
    page.evaluate(f"__vv.height = {height}; __vv.dispatchEvent(new Event('resize'))")


def holds(page, check, *args):
    """Waits until check(the boxes, *args) holds; a timeout shows the last boxes."""
    seen = {}

    def boxes_hold():
        seen["boxes"] = page.evaluate(BOXES)
        return check(seen["boxes"], *args)
    try:
        wait_for(boxes_hold)
    except AssertionError as e:
        raise AssertionError(f"{e}\n  boxes {seen.get('boxes')}") from None


def one_row(b) -> bool:
    """The conversation's header is one row and its buttons sit in it."""
    return b["bar"] is not None and b["bar"][1] - b["bar"][0] <= 60 and all(abs(t - b["buttons"][0]) <= 2 for t in b["buttons"])


def talk_fills(b, height) -> bool:
    """The conversation fills what the keyboard leaves: no top bar and no
    Home, its header above its box (never over it), the box's foot at the
    visual viewport's foot, the messages every pixel between."""
    bar, composer, messages, thread = b["bar"], b["composer"], b["messages"], b["thread"]
    return (b["top"] is None and b["home"] is None and thread is not None and abs(thread[0]) <= 1
            and bar[1] <= composer[0] + 0.5 and abs(composer[1] - b["seen"][1]) <= 1 and abs(b["seen"][1] - height) <= 1
            and messages[0] <= bar[1] and abs(messages[1] - composer[0]) <= 1 and one_row(b))


@pytest.mark.parametrize("resize", [True, False], ids=["window-shrinks", "viewport-only"])
@pytest.mark.parametrize("width,height,kb", KEYBOARD)
def test_with_the_keyboard_up_the_conversation_takes_all_the_keyboard_leaves(app, width, height, kb, resize):
    """The box focused and the keyboard up, at the foldable's sizes and a
    phone's: the conversation takes the whole visible area, its header one
    row above the box, the box at the visual viewport's foot and the
    messages in between; no top bar, colours or Home behind it, and no
    line for Today over the box. The keyboard down, the screen's own
    layout comes back."""
    from playwright.sync_api import expect
    page, stub, errors = open_at(app, width, height)
    talk_open(page)
    peek, tray = page.locator("#today-peek"), width < 760  # under 760px here Today is a tray, and the line opens it
    expect(peek).to_be_visible(visible=tray)
    keyboard(page, width, kb, resize=resize)
    holds(page, talk_fills, kb)
    expect(peek).to_be_hidden()
    expect(page.locator("#channel-list")).to_be_hidden()
    expect(page.locator(".h-greet")).to_be_hidden()
    expect(page.locator("#text")).to_be_focused()
    if width < 560:  # the topic's state buttons wait for the keyboard to go down
        expect(page.locator("#thread-state")).to_be_hidden()
    wait_for(lambda: page.evaluate(SIDEWAYS), equals=[0, 0])
    keyboard_down(page, width, height)
    wait_for(lambda: "talk-full" not in page.evaluate("document.body.className"))
    expect(page.locator("#channel-list")).to_be_visible()
    expect(peek).to_be_visible(visible=tray)
    if width >= 900 or height >= 480:
        expect(page.locator("#chat-sky .h-greet")).to_be_visible()
    expect(page.locator("#messages")).to_be_visible()
    assert not errors, errors


@pytest.mark.parametrize("resize", [True, False], ids=["window-shrinks", "viewport-only"])
@pytest.mark.parametrize("width,height,kb", [(867, 587, 241), (951, 400, 230), (669, 380, 220), (382, 678, 306)])
def test_the_project_tag_list_fits_above_the_box_with_its_search_field(app, width, height, kb, resize):
    """With the keyboard up the project tag's list opens above the box and
    inside what the screen shows: its search field at its top, in view and
    focused, and the projects scrolling under it; it never covers the box.
    A word in the field narrows the list."""
    from playwright.sync_api import expect
    page, stub, errors = open_at(app, width, height)
    talk_open(page)
    keyboard(page, width, kb, resize=resize)
    wait_for(lambda: "talk-full" in page.evaluate("document.body.className"))
    page.click("#tag")
    find = page.locator("#tag-box input")
    expect(find).to_be_focused()
    expect(find).to_be_in_viewport(ratio=1)

    def fits(b):
        return (b["tag"] is not None and b["tag"][0] >= b["seen"][0] - 0.5 and b["tag"][1] <= b["composer"][0] + 0.5
                and b["find"][0] >= b["tag"][0] and b["find"][1] <= b["tag"][1])
    holds(page, fits)
    wait_for(lambda: page.evaluate("(l => l.scrollHeight > l.clientHeight)(document.querySelector('#tag-box .tag-list'))"))
    find.fill("lidar")
    expect(page.locator("#tag-box .tag-list .sheet-item")).to_have_text(["No project", "Lidar dataset", "New project"])
    page.click("#tag-box .sheet-item >> text=Lidar dataset")
    expect(page.locator("#tag")).to_have_attribute("aria-label", "Project: Lidar dataset. Change it")
    assert not errors, errors


@pytest.mark.parametrize("width,height", [(867, 587), (669, 380)])
def test_a_phone_on_its_side_has_today_beside_chat_and_upright_the_tray(app, width, height):
    """On its side 760px wide and up Today sits beside chat, as on a
    computer; narrower, and turned upright, chat takes the screen and the
    line above the composer opens the tray."""
    from playwright.sync_api import expect
    page, stub, errors = open_at(app, width, height)
    expect(page.locator("#messages")).to_be_visible()
    if width >= 760:
        expect(page.locator("body > #threads")).to_be_visible()
        expect(page.locator("#today-peek")).to_be_hidden()
    else:
        expect(page.locator("#threads")).to_be_hidden()
        expect(page.locator("#today-peek")).to_be_visible()
    page.set_viewport_size({"width": 669, "height": 867})
    page.evaluate("__vv.width = 669; __vv.height = 867; __vv.dispatchEvent(new Event('resize'))")
    expect(page.locator("#messages")).to_be_visible()
    expect(page.locator("#threads")).to_be_hidden()
    expect(page.locator("#today-tray")).to_be_hidden()
    page.locator("#today-peek").click()
    expect(page.locator("#today-tray")).to_be_in_viewport()
    wait_for(lambda: page.evaluate(SIDEWAYS), equals=[0, 0])
    assert not errors, errors


ITEM_BOXES = """() => { const box = (sel) => { const el = document.querySelector(sel); if (!el) return null; const r = el.getBoundingClientRect();
    return r.width && r.height ? [r.top, r.bottom, r.left, r.right] : null; };
  const vv = window.visualViewport;
  return { item: box('#item'), head: box('#item-head'), body: box('#item-body'), box: box('#item-box'), home: box('#threads'),
    top: box('#channels'), seen: [vv.offsetTop, vv.offsetTop + vv.height] }; }"""


def item_fills(b, height, width) -> bool:
    """An item's thread fills what the screen leaves: no top bar and no list
    behind it, its header at the top, its box at the visual viewport's foot,
    its context and conversation every pixel between."""
    return (b["top"] is None and b["home"] is None and b["item"] is not None and abs(b["item"][0]) <= 1
            and abs(b["item"][3] - b["item"][2] - width) <= 1 and abs(b["head"][0]) <= 1 and b["head"][1] <= b["body"][0] + 0.5
            and abs(b["body"][1] - b["box"][0]) <= 1 and abs(b["box"][1] - b["seen"][1]) <= 1 and abs(b["seen"][1] - height) <= 1)


@pytest.mark.parametrize("resize", [True, False], ids=["window-shrinks", "viewport-only"])
@pytest.mark.parametrize("width,height,kb", KEYBOARD)
def test_an_items_thread_takes_the_screen_and_with_the_keyboard_up_all_it_leaves(app, width, height, kb, resize):
    """An item opened from the list on a phone (docs/webchat.md, The action
    list and the item's thread): its thread takes the whole screen with its
    way back at the top (beside Home on a phone on its side, as on a
    computer); with its box focused and the keyboard up, the thread takes
    all the keyboard leaves, its header at the top and its box at the
    visual viewport's foot. The keyboard down, the screen's own layout."""
    from playwright.sync_api import expect
    import webui_stub_server as W

    def one_list(tz=""):
        got = F.sources("normal", dm=W.DM, main=W.MAIN)
        got.one_list = True
        return got
    page, stub, errors = open_at(app, width, height, one_list=True, home_src=one_list)
    open_today(page)
    page.locator(".h-block[data-ref='reply:response-r2'] > a").click()
    expect(page.locator("#item .i-ctx[data-item='reply:response-r2'] [data-part='brief'] p").first).to_be_visible()
    expect(page.locator("#item-text")).to_be_visible()  # the item read in: its box shows
    if page.evaluate("docked()"):  # a computer, or a phone on its side: Today beside it
        wait_for(lambda: (b := page.evaluate(ITEM_BOXES))["home"] is not None and b["item"][3] <= b["home"][2] + 1)
    else:
        try:
            wait_for(lambda: item_fills(page.evaluate(ITEM_BOXES), height, width))
        except AssertionError as e:
            raise AssertionError(f"{e}\n  boxes {page.evaluate(ITEM_BOXES)}") from None
    keyboard(page, width, kb, field="#item-text", resize=resize)
    try:
        wait_for(lambda: item_fills(page.evaluate(ITEM_BOXES), kb, width))
    except AssertionError as e:
        raise AssertionError(f"{e}\n  boxes {page.evaluate(ITEM_BOXES)}") from None
    expect(page.locator("#item-text")).to_be_focused()
    keyboard_down(page, width, height)
    wait_for(lambda: page.evaluate("document.body.classList.contains('kb')"), equals=False)
    expect(page.locator("#item-head")).to_be_visible()
    wait_for(lambda: page.evaluate(SIDEWAYS), equals=[0, 0])
    assert not errors, errors


def test_under_480px_tall_chat_keeps_the_composer_and_today_available(app):
    from playwright.sync_api import expect
    page, stub, errors = open_at(app, 594, 360)
    expect(page.locator("#chat-sky")).to_be_hidden()
    expect(page.locator("#messages")).to_be_visible()
    expect(page.locator("#composer")).to_be_in_viewport(ratio=1)
    page.locator("#messages .trow .rline").last.click()
    expect(page.locator("#to-channel")).to_be_visible()
    expect(page.locator("#thread-state")).to_be_visible()
    open_today(page)
    expect(page.locator("#today-tray")).to_be_in_viewport(ratio=1)
    page.locator("#today-close").click()
    expect(page.locator("#thread-state")).to_be_visible()
    wait_for(lambda: page.evaluate(SIDEWAYS), equals=[0, 0])
    assert not errors, errors


def test_a_field_in_today_with_the_keyboard_up_fits_the_tray(app):
    from playwright.sync_api import expect
    page, stub, errors = open_at(app, 382, 678)
    open_today(page)
    page.evaluate("$('threads').prepend(Object.assign(document.createElement('textarea'), { id: 'stand-in-note' }))")
    keyboard(page, 382, 306, field="#stand-in-note")
    holds(page, lambda b: b["home"] is not None and b["home"][0] >= 0 and b["home"][1] <= 306)
    expect(page.locator("#stand-in-note")).to_be_in_viewport(ratio=1)
    expect(page.locator("#stand-in-note")).to_be_focused()
    assert not errors, errors


@pytest.mark.parametrize("width,height,kb", [(867, 587, 241), (382, 678, 306)])
def test_with_the_keyboard_up_a_dialog_sits_in_what_the_keyboard_leaves(app, width, height, kb):
    """Only the visual viewport shrinks (older iOS): a project's Rename and
    Find or ask sit inside what the keyboard leaves, their fields in view."""
    from playwright.sync_api import expect
    inside = ("(sel) => { const r = document.querySelector(sel).getBoundingClientRect(), v = window.visualViewport;"
              " return r.top >= v.offsetTop - 1 && r.bottom <= v.offsetTop + v.height + 1; }")
    page, stub, errors = open_at(app, width, height)
    page.click("#channel-list .chip.room", button="right")
    page.click("#room-menu .sheet-item >> text=Rename")
    keyboard(page, width, kb, field="#room-menu-name", resize=False)
    wait_for(lambda: page.evaluate(inside, "#room-menu") and page.evaluate(inside, "#room-menu-name"))
    page.keyboard.press("Escape")
    keyboard_down(page, width, height)
    page.click("#search-open")
    expect(page.locator("#find-q")).to_be_focused()
    keyboard(page, width, kb, field="#find-q", resize=False)
    wait_for(lambda: page.evaluate(inside, "#find") and page.evaluate(inside, "#find-q"))
    assert not errors, errors


@pytest.mark.parametrize("width,height", [(594, 360), (669, 380), (951, 400), (382, 678)])
def test_the_status_sheet_and_its_history_fit_a_short_screen(app, width, height):
    """The status sheet with two weeks of history on a short screen: it lies
    inside what the screen shows and scrolls inside itself, so its last
    entry and Open the health room can be scrolled into view and pressed,
    and nothing scrolls sideways."""
    from playwright.sync_api import expect
    inside = ("(sel) => { const r = document.querySelector(sel).getBoundingClientRect(), v = window.visualViewport;"
              " return r.top >= v.offsetTop - 1 && r.bottom <= v.offsetTop + v.height + 1 && r.left >= -1"
              " && r.right <= innerWidth + 1; }")
    page, stub, errors = open_at(app, width, height, status=L.status_summary(), debug=True)
    L.status_sheet(page)
    wait_for(lambda: page.evaluate(inside, "#status"))
    wait_for(lambda: page.evaluate("(d => d.scrollHeight > d.clientHeight)($('status'))"))  # the history scrolls inside it
    last = page.locator("#status-history-list > li").last
    last.scroll_into_view_if_needed()
    wait_for(lambda: page.evaluate(inside, "#status-history-list > li:last-child"))
    offer = page.locator("#status-health")
    offer.scroll_into_view_if_needed()
    expect(offer).to_be_in_viewport(ratio=1)
    wait_for(lambda: page.evaluate(inside, "#status"))
    wait_for(lambda: page.evaluate(SIDEWAYS), equals=[0, 0])
    offer.click()
    expect(page.locator("#status")).to_be_hidden()
    assert not errors, errors


def test_a_stopped_app_reads_no_shape(app):
    """Once the app stops on a notice (a copy it cannot check), the window
    turning or the keyboard moving finds no panes to shape and throws
    nothing."""
    from playwright.sync_api import expect
    page, stub, errors = open_at(app, 867, 587)
    page.evaluate("halt('A notice.')")
    expect(page.locator("h1")).to_have_text("Tacitus stopped")
    page.set_viewport_size({"width": 587, "height": 867})
    page.evaluate("__vv.width = 587; __vv.height = 867; __vv.dispatchEvent(new Event('resize'))")
    wait_for(lambda: page.evaluate("bare"), equals=867)  # the resize was read
    assert not errors, errors


def test_an_answer_that_lands_after_the_app_stops_draws_nothing(app):
    """A read on its way when the app stops on a notice (the status light's,
    held a second here) lands on a page with no panes: it draws nothing and
    throws nothing, and the notice stays."""
    from playwright.sync_api import expect
    page, stub, errors = open_at(app, 867, 587, status=L.status_summary())
    settled(page)
    stub.slow["GET /status"] = [1.0]
    gets = stub.status_gets
    page.evaluate("() => { loadLight(); }")  # not awaited: the answer comes after the stop
    wait_for(lambda: stub.status_gets > gets)  # the read is on its way
    page.evaluate("halt('A notice.')")
    expect(page.locator("h1")).to_have_text("Tacitus stopped")
    expect(page.locator("html")).to_have_attribute("data-calls", "0", timeout=10000)  # its answer came in, after the stop
    frames(page)
    expect(page.locator("h1")).to_have_text("Tacitus stopped")
    assert not errors, errors
