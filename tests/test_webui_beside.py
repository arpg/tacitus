"""Home beside the conversation (docs/webchat.md, Home beside the
conversation), as a person sees it: the top bar with the projects' colours,
Home at the left and the one conversation beside it (on a phone, a bar at
Home's foot that slides up), each project's own conversation and Home
narrowed to it, Earlier and New topic, the project tag on a new message,
the bot's offer to move a topic, a request's card opened in place on Home,
To read, and a project's menu. At the owner's widths (382, 594, 669 and 951,
a folded phone) and a computer's, in light and dark. Made-up data only."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import home_fixtures as F  # noqa: E402
from webui_browser import (  # noqa: E402,F401  (the fixtures)
    SIDEWAYS, SMALL_TARGETS, _request, app, browser, card_block, echoed, finger, open_item, open_today, settled, stub_factory, wait_for,
)

WIDTHS = {382: 800, 594: 820, 669: 820, 951: 700, 1280: 820}
TOUCH = {"has_touch": True, "is_mobile": True, "device_scale_factor": 2}


def home():
    import webui_stub_server as W
    return F.payload("normal", dm=W.DM, main=W.MAIN)


def open_at(app, width, scheme="light", workers=True, **kw):
    """The app on Home as the bot builds it, at `width` (a touch screen below
    1000px); `workers` False runs no service worker, for a test that routes
    the page's requests (webui_browser._no_route)."""
    import webui_stub_server as W
    ctx = {"timezone_id": F.ZONE_NAME, "color_scheme": scheme, **(TOUCH if width < 1000 else {}),
           **({} if workers else {"service_workers": "block"})}
    kw.setdefault("home", home())
    kw.setdefault("home_src", lambda tz: F.sources("normal", dm=W.DM, main=W.MAIN))
    page, stub, errors = app(viewport={"width": width, "height": WIDTHS.get(width, 820)}, context=ctx, **kw)
    page.wait_for_selector("html[data-placed]", state="attached")  # a tap before then finds no place to go
    return page, stub, errors


def talk_open(page):
    """Wait for chat, closing Today when a test opened it."""
    from playwright.sync_api import expect
    wait_for(lambda: page.evaluate("S.ready && S.placed"))
    if page.evaluate("$('today-tray').open"):
        page.locator("#today-close").click()
    expect(page.locator("#messages")).to_be_visible()


@pytest.mark.parametrize("width", list(WIDTHS))
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_chat_opens_first_with_today_available_at_every_width(app, width, scheme):
    """Chat fills narrow screens and shares desktop screens with Today."""
    from playwright.sync_api import expect
    page, stub, errors = open_at(app, width, scheme)
    expect(page.locator("#thread-list .h-count-head h2")).to_have_text(stub.home["heading"])  # the count line heads Today's list
    expect(page.locator("#chat-sky, .h-day, .h-scene")).to_have_count(0)  # no date, no picture, nothing over chat
    expect(page.locator("#channel-list .chip.on")).to_have_text("Everything")
    expect(page.locator("#talk-name")).to_have_text("Chat")
    expect(page.locator("#text")).to_be_visible()
    expect(page.locator("#text")).to_have_attribute("placeholder", "Message Tacitus")
    expect(page.locator("#messages .trow").last).to_contain_text("notes.pdf")
    if width >= 900:
        def columns_fit():
            chat, today = (page.locator(sel).bounding_box() for sel in ("#thread", "#threads"))
            return abs(chat["x"] + chat["width"] - today["x"]) <= 1 and abs(today["width"] - expected) <= 1

        expected = min(400, max(300, width * .30))  # a slim column for one-line rows; chat takes the rest
        wait_for(columns_fit)
        expect(page.locator("#today-peek")).to_be_hidden()
    else:
        expect(page.locator("#threads")).to_be_hidden()
        expect(page.locator("#search-open .long")).to_be_hidden()
        open_today(page)
        expect(page.locator("#today-peek")).to_have_attribute("aria-expanded", "true")
        page.get_by_role("button", name="Close Today").click()
        expect(page.locator("#today-tray")).to_be_hidden()
        expect(page.locator("#messages")).to_be_visible()
    wait_for(lambda: page.evaluate(SIDEWAYS), equals=[0, 0])
    if width < 1000:
        settled(page)
        wait_for(lambda: page.evaluate(SMALL_TARGETS), equals=[])
    assert not errors, errors


@pytest.mark.parametrize("width", [382, 669])
def test_the_line_above_the_box_pulls_today_up(app, width):
    """On a phone in portrait one line above the composer says how many
    things wait, and it is the one control that opens Today: a tap or a
    pull up opens the tray. It is a plain line, as wide as the screen,
    with its number in the badge at the left and a caret at the right."""
    from playwright.sync_api import expect
    page, stub, errors = open_at(app, width)
    peek, n = page.locator("#today-peek"), len(stub.home["left"])
    expect(peek).to_be_visible()
    expect(page.locator("#today-peek-count")).to_have_text(str(n))  # the bot's count, once read
    expect(peek).to_have_text(f"{n} wait on you")
    expect(page.locator("[aria-controls='today-tray']")).to_have_count(1)  # no Today button in the top bar
    expect(page.locator("#channels").get_by_text("Today", exact=True)).to_have_count(0)

    def placed():
        """Right on top of the box, edge to edge, 44 to 48px high, square, the badge left of the words and the caret last."""
        line, box, mark, words, caret = (page.locator(sel).bounding_box() for sel in (
            "#today-peek", "#composer", "#today-peek-count", "#today-peek-text", "#today-peek svg"))
        return (abs(line["y"] + line["height"] - box["y"]) <= 1 and line["x"] == 0 and line["width"] == width
                and 44 <= line["height"] <= 48 and mark["x"] + mark["width"] <= words["x"]
                and words["x"] + words["width"] <= caret["x"] and caret["x"] > width - 60)
    wait_for(placed)
    expect(peek).to_have_css("border-top-left-radius", "0px")
    expect(peek).to_have_css("border-top-width", "1px")
    peek.click()
    expect(page.locator("#today-tray")).to_be_visible()
    page.get_by_role("button", name="Close Today").click()
    expect(page.locator("#today-tray")).to_be_hidden()
    touch, at = finger(page), peek.bounding_box()  # placed() above: the line is where it stays
    for up in (0, 30, 60):  # a quick pull up
        touch(width / 2, at["y"] + 20 - up)
    touch()
    expect(page.locator("#today-tray[open]")).to_be_visible()
    assert not errors, errors


# Today's tray for page.evaluate: its top edge, how dark the dim above it is (of 100), and each time it came to rest
# after it slid (the seconds it took).
TRAY_TOP = "Math.round($('today-tray').getBoundingClientRect().top)"
DIM = "Math.round(100 * getComputedStyle($('today-tray'), '::backdrop').opacity)"
SLID = """() => { window.__slid = []; $('today-tray').addEventListener('transitionend', (e) => {
  if (e.target === $('today-tray') && e.propertyName === 'transform') __slid.push(e.elapsedTime); }); }"""


def tray_at(page, top):
    wait_for(lambda: page.evaluate(TRAY_TOP), equals=top)


def test_the_tray_comes_up_under_the_finger_that_pulls_the_line(app):
    """While a finger pulls the line up, the tray's top edge is under the
    finger and the dim deepens with it. Let go, it opens once a quarter of
    it shows, or with a flick up, and falls back otherwise; a finger that
    rested before it let go did not flick."""
    from playwright.sync_api import expect
    page, stub, errors = open_at(app, 382)
    tray, peek, touch = page.locator("#today-tray"), page.locator("#today-peek"), finger(page)
    settled(page)
    y = round(peek.bounding_box()["y"]) + 22  # the first screen is drawn: the line is where it stays
    rest = 800 - 640  # the tray is 80% of the screen; a quarter of it shows with its top at 640, between the pulls below

    def pull(ups, ms, rests=16):
        touch(191, y)
        for up in ups:
            touch(191, y - up, ms=ms)
            tray_at(page, y - up)
            wait_for(lambda: page.evaluate(DIM), equals=round(100 * (1 - (y - up - rest) / 640)))
        expect(page.locator("#messages")).to_be_visible()  # chat is still there above it
        touch(ms=rests)

    pull((20, 40, 60), 200)  # slow, and less than a quarter shows: it falls back
    expect(tray).to_be_hidden()
    expect(peek).to_have_attribute("aria-expanded", "false")
    pull((40, 80, 120), 200)  # slow, past a quarter: it opens
    tray_at(page, rest)
    wait_for(lambda: page.evaluate(DIM), equals=100)
    expect(page.locator("#today-tray[open]")).to_be_visible()
    expect(peek).to_have_attribute("aria-expanded", "true")
    page.locator("#today-close").click()
    expect(tray).to_be_hidden()
    pull((25, 50), 16)  # a flick up opens it from anywhere
    tray_at(page, rest)
    expect(page.locator("#today-tray[open]")).to_be_visible()
    page.locator("#today-close").click()
    expect(tray).to_be_hidden()
    pull((25, 50), 16, rests=300)  # as fast, but the finger rested before it let go
    expect(tray).to_be_hidden()
    assert not errors, errors


def test_a_drag_down_takes_the_tray_down_under_the_finger(app):
    """A drag down that starts on the tray's head moves the tray with the
    finger and closes it past a quarter of its height or with a flick; a
    shorter one lets it back up. The same on its list at the top; a list
    that is scrolled scrolls, and the tray stays."""
    from playwright.sync_api import expect
    page, stub, errors = open_at(app, 382)
    tray, touch, rest = page.locator("#today-tray"), finger(page), 800 - 640

    def drag(y, downs, ms):
        open_today(page)
        tray_at(page, rest)
        touch(120, y)
        for down in downs:
            touch(120, y + down, ms=ms)
            tray_at(page, rest + down)
        touch(ms=ms)

    drag(rest + 24, (40, 80, 120), 200)  # on the head, slow, less than a quarter: back up
    tray_at(page, rest)
    expect(page.locator("#today-tray[open]")).to_be_visible()
    drag(rest + 24, (60, 120, 180), 200)  # past a quarter: it closes
    expect(tray).to_be_hidden()
    drag(rest + 24, (25, 50), 16)  # a flick down
    expect(tray).to_be_hidden()
    drag(rest + 200, (60, 120, 180), 200)  # on the list at its top
    expect(tray).to_be_hidden()
    open_today(page)
    tray_at(page, rest)
    page.set_viewport_size({"width": 382, "height": 420})  # a list longer than its tray
    low = 420 - 336
    tray_at(page, low)
    page.evaluate("$('thread-list').scrollTop = 60")
    touch(120, low + 120)
    for down in (30, 60, 90):
        touch(120, low + 120 + down, ms=200)
    touch(ms=200)
    wait_for(lambda: page.evaluate("$('thread-list').scrollTop") < 60)  # the list took the drag
    tray_at(page, low)
    expect(page.locator("#today-tray[open]")).to_be_visible()
    assert not errors, errors


def test_the_tray_slides_in_and_out(app):
    """A tap on the line, the Close control, a tap on the dim part, Escape
    and a row that opens each move the tray in or out in 0.3 s with the
    app's own easing, and the tap that opens it does not close it. On its
    way out it takes no tap, and it keeps its list under a row's thread."""
    from playwright.sync_api import expect
    page, stub, errors = open_at(app, 382)
    tray, touch = page.locator("#today-tray"), finger(page)
    settled(page)
    y = round(page.locator("#today-peek").bounding_box()["y"]) + 22  # the first screen is drawn: the line is where it stays
    page.evaluate(SLID)
    ways = {"the Close control": lambda: page.locator("#today-close").click(),
            "a tap on the dim part": lambda: (touch(191, 60), touch()),
            "Escape": lambda: page.keyboard.press("Escape"),
            "a row that opens": lambda: page.locator(".h-list .h-block > a").first.click()}
    for n, (way, out) in enumerate(ways.items()):
        touch(191, y)  # a finger's tap: its click lands after the tray is up
        touch()
        wait_for(lambda: page.evaluate("__slid"), equals=[.3] * (2 * n + 1), msg=f"in, before {way}")
        expect(page.locator("#today-tray[open]")).to_be_visible()
        tray_at(page, 800 - 640)
        expect(tray).to_have_css("pointer-events", "auto")
        out()
        expect(page.locator("#today-tray:not([open])")).to_have_css("pointer-events", "none")
        expect(tray).to_be_hidden()
        wait_for(lambda: page.evaluate("__slid"), equals=[.3] * (2 * n + 2), msg=f"out: {way}")
        if way == "a row that opens":
            expect(page.locator("#item")).to_be_visible()
            expect(page.locator("#today-tray #threads")).not_to_have_css("display", "none")  # no empty tray slid out
    expect(tray).to_have_css("transition-timing-function", re.compile(r"^cubic-bezier\(0\.2, 0, 0, 1\)"))
    assert not errors, errors


def test_with_reduced_motion_the_tray_does_not_slide(app):
    """With reduced motion asked for, the tray is there or not: a tap and
    a pull open it at once and in full, and Close takes it away at once."""
    from playwright.sync_api import expect
    page, stub, errors = open_at(app, 382)
    tray, touch, rest = page.locator("#today-tray"), finger(page), 800 - 640
    page.emulate_media(reduced_motion="reduce")
    settled(page)
    y = round(page.locator("#today-peek").bounding_box()["y"]) + 22  # the first screen is drawn: the line is where it stays
    page.evaluate(SLID)
    touch(191, y)
    touch()
    tray_at(page, rest)
    page.locator("#today-close").click()
    expect(tray).to_be_hidden()
    touch(191, y)
    touch(191, y - 20, ms=200)  # a pull: the whole tray, not an edge under the finger
    tray_at(page, rest)
    touch(ms=200)
    expect(page.locator("#today-tray[open]")).to_be_visible()
    page.keyboard.press("Escape")
    expect(tray).to_be_hidden()
    wait_for(lambda: page.evaluate("__slid"), equals=[])  # it never moved
    assert not errors, errors


# A colour of the theme as the browser computes it.
COLOUR_OF = """(name) => { const el = document.body.appendChild(document.createElement('i')); el.style.color = `var(${name})`;
  const c = getComputedStyle(el).color; el.remove(); return c; }"""


@pytest.mark.parametrize("waiting,words", [(0, "Nothing waits on you"), (1, "1 waits on you"), (3, "3 wait on you")])
def test_the_line_says_how_many_wait_in_words(app, waiting, words):
    """The line reads "3 wait on you" and "1 waits on you", the number in
    its badge; with nothing waiting it says so in the quiet colour, with no
    badge. A change on Home changes the line."""
    from playwright.sync_api import expect
    p = home()
    p["left"] = [{**p["left"][0], "key": f"thing-{i}"} for i in range(waiting)]
    page, stub, errors = open_at(app, 382, home=p)
    peek, count, text = (page.locator(sel) for sel in ("#today-peek", "#today-peek-count", "#today-peek-text"))
    expect(peek).to_have_text(words)
    ink, muted = (page.evaluate(COLOUR_OF, name) for name in ("--text", "--muted"))
    if waiting:
        expect(count).to_be_visible()
        expect(count).to_have_text(str(waiting))
        expect(text).to_have_css("color", ink)
    else:
        expect(count).to_be_hidden()
        expect(text).to_have_css("color", muted)
        stub.set_home({**p, "left": home()["left"][:1]})
        expect(peek).to_have_text("1 waits on you")
        expect(count).to_be_visible()
    assert not errors, errors


def test_until_today_is_read_the_line_says_today(app):
    """Before the first read of Today the line claims no count: it says
    "Today" in the quiet colour, then the count once it is read."""
    from playwright.sync_api import expect
    page, stub, errors = open_at(app, 382, setup=lambda stub: stub.slow.update({"GET /home": [4.0]}))
    peek = page.locator("#today-peek")
    expect(peek).to_have_text("Today")
    expect(page.locator("#today-peek-text")).to_have_css("color", page.evaluate(COLOUR_OF, "--muted"))
    expect(peek).to_have_text(f"{len(stub.home['left'])} wait on you", timeout=15000)
    assert not errors, errors


@pytest.mark.parametrize("size", [(867, 587), (844, 390)])
def test_a_phone_on_its_side_keeps_today_beside_chat(app, size):
    """A phone on its side 760px wide and up (the folded phone open in
    landscape as an app, a phone turned) has Today beside chat, as a
    computer does, and no tray."""
    from playwright.sync_api import expect
    width, height = size
    page, stub, errors = open_at(app, width)
    page.set_viewport_size({"width": width, "height": height})
    wait_for(lambda: page.evaluate("document.body.classList.contains('side')"))
    expect(page.locator("body > #threads")).to_be_visible()
    expect(page.locator("#today-peek")).to_be_hidden()
    def beside():
        chat, today = (page.locator(sel).bounding_box() for sel in ("#thread", "#threads"))
        return abs(chat["x"] + chat["width"] - today["x"]) <= 1 and abs(today["width"] - min(320, max(280, width * .33))) <= 1
    wait_for(beside)
    wait_for(lambda: page.evaluate(SIDEWAYS), equals=[0, 0])
    page.set_viewport_size({"width": 669, "height": 820})  # unfolded upright: the tray again
    wait_for(lambda: page.evaluate("!document.body.classList.contains('side')"))
    expect(page.locator("#today-peek")).to_be_visible()
    expect(page.locator("#threads")).to_have_count(1)
    assert not errors, errors


@pytest.mark.parametrize("width", [382, 1280])
def test_the_header_names_chat_and_leads_back_to_it_from_anywhere(app, width):
    """The main conversation is Chat in its header and in the window's
    title; a project's list and an item each have a way back to Chat."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = open_at(app, width)
    expect(page.locator("#talk-name")).to_have_text("Chat")
    expect(page.locator("#to-main")).to_be_hidden()
    expect(page).to_have_title(re.compile(r"Chat · Tacitus$"))
    page.locator("#channel-list .chip.room", has_text="Example project").click()
    expect(page.locator("#talk-name")).to_have_text("Example project")
    expect(page).to_have_title(re.compile(r"Example project · Tacitus$"))
    page.locator("#to-main").click()
    expect(page.locator("#talk-name")).to_have_text("Chat")
    expect(page.locator("#channel-list .chip.on")).to_have_text("Everything")
    expect(page.locator("#to-main")).to_be_hidden()
    open_today(page)
    page.locator(".h-block[data-ref='request:w41'] > a").click()
    expect(page.locator("#item-title")).to_have_text("Re: Lab budget")
    expect(page).to_have_title(re.compile(r"Re: Lab budget · Tacitus$"))
    expect(page.locator("#item-back")).to_have_text("Today" if width < 900 else "Chat")
    page.locator("#item-back").click()
    expect(page.locator("#item")).to_be_hidden()
    assert not errors, errors


@pytest.mark.parametrize("width", [382, 1280])
def test_today_is_one_list_in_the_bots_order_each_row_with_its_reason(app, width):
    """Today is one list in the order the bot ranked it, a card that waits
    for a tap among the rest: no Actions apart, no Left for you, no next gap.
    Each row is its title and the reason it sits where it does."""
    from playwright.sync_api import expect
    page, stub, errors = open_at(app, width)
    open_today(page)
    rows = page.locator(".h-list .h-block")
    want = [[x["ref"], x["why"]] for x in stub.home["left"]]
    assert [r for r, _w in want][:1] == ["request:w41"] and ["request:w42", "A card waits for your tap"] in want
    wait_for(lambda: rows.evaluate_all("(els) => els.map((e) => [e.dataset.ref, e.querySelector('.h-reason, .h-after').textContent])"),
             equals=want)
    expect(page.locator(".h-actions")).to_have_count(0)
    expect(page.locator("#thread-list .h-count-head h2")).to_be_visible()  # the count line heads the list, in the tray and in the column
    expect(page.locator("#thread-list .h-count-head h2")).to_have_text(stub.home["heading"])
    for gone in ("Left for you", "Your next gap", "Open the first one", "done so far", "Since you last checked in"):
        expect(page.get_by_text(gone)).to_have_count(0)
    assert not errors, errors


def test_today_moves_between_the_sidebar_and_tray_without_remounting_chat(app):
    from playwright.sync_api import expect
    page, stub, errors = open_at(app, 1280)
    expect(page.locator("body > #threads")).to_be_visible()
    draft = page.locator("#text")
    draft.fill("Keep this draft while resizing")
    draft.blur()
    page.set_viewport_size({"width": 390, "height": 820})
    open_today(page)
    expect(page.locator("#today-tray #threads")).to_be_visible()
    page.set_viewport_size({"width": 1280, "height": 820})
    expect(page.locator("body > #threads")).to_be_visible()
    expect(page.locator("#today-tray")).to_be_hidden()
    expect(page.locator("#threads")).to_have_count(1)
    expect(draft).to_have_value("Keep this draft while resizing")
    assert not errors, errors


@pytest.mark.parametrize("width", [382, 1280])
def test_a_colour_narrows_home_and_opens_the_project_s_own_conversation(app, width):
    """A project's colour turns Home to that project (its name in its
    colour, its items, anything overdue) and puts its own conversation (the
    room's threads) beside it; the Everything chip counts what waits
    outside, and Show everything goes back."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = open_at(app, width)
    expect(page.locator("#thread-list .h-count-head h2")).to_have_text(stub.home["heading"])
    room = page.locator("#channel-list .chip.room", has_text="Example project")
    room.click()
    expect(page).to_have_url(f"{page.url.split('#')[0]}#/{W.ROOM}")  # the room's threads
    open_today(page)
    expect(page.locator(".h-lens .h-greet")).to_have_text("Example project")
    expect(room).to_have_attribute("aria-current", "true")
    expect(page.locator("#talk-name")).to_have_text("Example project")
    wait_for(lambda: page.evaluate("document.body.classList.contains('lensed')"))
    left = len(stub.home["left"])
    expect(page.locator("#channel-list .chip").first.locator(".badge")).to_have_text(str(left))
    expect(page.locator(".h-shape")).to_contain_text(f"{left} things wait outside this project.")
    talk_open(page)
    expect(page.locator("#messages .msg")).to_contain_text(["Project notes live here."])
    expect(page.locator("#text")).to_have_attribute("placeholder", "Message Example project")
    expect(page.locator("#tag")).to_be_hidden()  # a message here is the project's already
    open_today(page)
    page.get_by_role("link", name="Show everything").click()
    expect(page.locator("#channel-list .chip.on")).to_have_text("Everything")
    expect(page.locator(".h-lens")).to_have_count(0)
    expect(page.locator("#talk-name")).to_have_text("Chat")
    assert not errors, errors


def test_home_narrows_to_the_items_of_the_project_by_its_name(app):
    """An item belongs to a project when its project names the room's
    project (the bot's room row carries it) or the room itself; an overdue
    item shows under every colour, in a list of its own under the
    project's, so the project's count is the explorer's."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    p = home()
    p["left"][1]["project"] = "Example project"  # the room's project, by the store's name
    p["left"][2]["project"] = "example-project"  # the room's own name
    p["left"][3]["urgency"] = "overdue"
    page, stub, errors = open_at(app, 1280, home=p)
    expect(page.locator("#thread-list .h-count-head h2")).to_be_visible()
    page.goto(page.url.split("#")[0] + f"#/{W.ROOM}")
    rows = page.locator(".h-lens .h-list:not(.h-late) .h-items > li .h-title")
    expect(rows).to_have_text([p["left"][1]["title"], p["left"][2]["title"]])
    expect(page.locator(".h-lens .h-list-head h2")).to_have_text(["In this project (2)", "Overdue elsewhere (1)"])
    expect(page.locator(".h-lens .h-late .h-items > li .h-title")).to_have_text([p["left"][3]["title"]])
    assert not errors, errors


def test_a_scheduling_thread_joins_everything_only_while_it_waits_off_the_stale_shelf(app):
    """Scheduling's thread is a row of Everything while it needs you and is not
    on the stale shelf (the app's one rule, `waitsOn`); the stale shelf takes
    it off the list at once, a fresh state puts it back."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = open_at(app, 1280)
    sched = next(m for m in stub.messages if m["channel"] == W.SCHED)
    stub.set_state(W.SCHED, sched["thread_key"], "needs_you", reason="A question waits.")
    page.reload()
    page.wait_for_selector("html[data-placed]", state="attached")
    talk_open(page)
    row = page.locator(f"#messages .trow[data-thread='{sched['thread_key']}']")
    expect(row).to_have_count(1)
    stub.set_state(W.SCHED, sched["thread_key"], "needs_you", reason="A question waits.", stale=True)
    expect(row).to_have_count(0)
    stub.set_state(W.SCHED, sched["thread_key"], "needs_you", reason="A question waits.")
    expect(row).to_have_count(1)
    assert not errors, errors


def test_the_header_search_finds_a_thread_by_a_word_of_a_message_between_its_first_and_last(app):
    """#896: the filter reads a thread's title, first message and latest
    reply as loaded and asks the server's index for the rest. "Tuesday" is
    only in the weekly thread's middle message; a word in no message hides
    every row; a word of the first message and one of the middle together
    still find it."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = open_at(app, 1280)
    talk_open(page)
    rows = page.locator("#messages .trow")
    weekly = page.locator(f"#messages .trow[data-thread='{W.WEEKLY}']")
    page.click("#talk-find")
    page.fill("#talk-q", "tuesday")
    expect(rows).to_have_count(1)
    expect(weekly).to_have_count(1)
    page.fill("#talk-q", "monday tuesday")
    expect(weekly).to_have_count(1)
    page.fill("#talk-q", "tuesday zebra")
    expect(page.locator("#messages .empty")).to_have_text("Nothing here has those words.")
    page.press("#talk-q", "Escape")
    expect(rows.first).to_be_visible()
    assert not errors, errors


def test_the_header_search_reads_only_the_place_it_filters(app):
    """#973: the filter asks the index for the place on show. A word that is
    only in a middle message of a thread in another channel finds no row
    here. The request carries the `channel` on show (none under Everything),
    and the stub's search keeps to the `channel` it is given."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = open_at(app, 1280)
    sched = next(m for m in stub.messages if m["channel"] == W.SCHED)
    stub.add(W.SCHED, "The quokka window is Friday.", thread_key=sched["thread_key"])
    stub.add(W.SCHED, "Nothing else to add.", thread_key=sched["thread_key"])
    assert [m["channel"] for m in stub.search("quokka")] == [W.SCHED]
    assert stub.search("quokka", channel=W.MAIN) == []
    assert [m["channel"] for m in stub.search("quokka", channel=W.SCHED)] == [W.SCHED]
    talk_open(page)
    stub.owner_actions.clear()
    page.click("#talk-find")
    page.fill("#talk-q", "quokka")
    expect(page.locator("#messages .empty")).to_have_text("Nothing here has those words.")
    expect(page.locator("#messages .trow")).to_have_count(0)

    def asked():
        return [a for a in stub.owner_actions if a["verb"] == "search" and a["q"] == "quokka"]
    wait_for(lambda: asked())
    wait_for(lambda: page.evaluate("TALKQ.hit.has(listKey() + \"\\n\" + \"quokka\")"))  # the index's answer is applied
    expect(page.locator("#messages .trow")).to_have_count(0)
    # Everything asks the index about every place: no `channel` on the request
    assert [a["channel"] for a in asked()] == [None], asked()
    # a channel on show asks for that channel alone
    page.press("#talk-q", "Escape")
    stub.owner_actions.clear()
    page.locator("#channel-list .chip.room", has_text="Example project").click()
    page.click("#talk-find")
    page.fill("#talk-q", "quokka")
    expect(page.locator("#messages .empty")).to_have_text("Nothing here has those words.")
    wait_for(lambda: asked())
    wait_for(lambda: page.evaluate("TALKQ.hit.has(listKey() + \"\\n\" + \"quokka\")"))
    expect(page.locator("#messages .trow")).to_have_count(0)
    assert [a["channel"] for a in asked()] == [W.ROOM], asked()
    assert not errors, errors


@pytest.mark.parametrize("width", [382, 1280])
def test_the_conversation_lists_each_thread_once_and_a_row_opens_it(app, width):
    """The conversation is a channel of threads, as Slack's: each thread
    once, as its first message, oldest at the top and the newest by the box,
    with a reply line (how many replies, who wrote last, one line of it);
    under Everything the rooms' threads too, each with its project, and
    Scheduling's only where they wait on the owner; the header's search
    narrows the rows; a tap on a row opens its thread in the pane with a
    row back; the channel's box starts a thread, and a thread's box replies
    in it."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = open_at(app, width)
    talk_open(page)
    firsts = {}
    for m in stub.messages:
        if m["channel"] in (W.MAIN, W.ROOM):
            firsts.setdefault(m["thread_key"], m)
    order = [m["thread_key"] for m in sorted(firsts.values(), key=lambda m: (m["posted_at"], m["seq"]))]
    rows = page.locator("#messages .trow")
    expect(rows).to_have_count(len(order))
    wait_for(lambda: rows.evaluate_all("(rs) => rs.map((r) => r.dataset.thread)"), equals=order)
    weekly = page.locator(f"#messages .trow[data-thread='{W.WEEKLY}']")
    expect(weekly.locator(".rline .r-n")).to_have_text("2 replies")
    expect(weekly.locator(".rline .r-text")).to_have_text("Wednesday has a review.")
    expect(page.locator("#messages")).not_to_contain_text("Finding a time for the review.")  # Scheduling's waits on the other side
    notes = next(m for m in stub.messages if m["text"] == "Project notes live here.")
    expect(page.locator(f"#messages .trow[data-thread='{notes['thread_key']}'] .r-proj")).to_have_text("Example project")
    expect(weekly.locator(".r-proj")).to_have_count(0)  # the EA channel's own: no tag
    page.click("#talk-find")
    page.fill("#talk-q", "weekly plan")
    expect(rows).to_have_count(1)
    page.press("#talk-q", "Escape")
    expect(rows).to_have_count(len(order))
    weekly.locator(".rline").click()
    expect(page.locator("#thread-title")).to_contain_text("Weekly plan")
    expect(page.locator("#messages .msg")).to_have_count(3)
    expect(page.locator("#text")).to_have_attribute("placeholder", "Reply")
    page.fill("#text", "Thursday too")
    page.press("#text", "Enter")
    echoed(page, stub, "Thursday too")
    wait_for(lambda: stub.posts[-1], equals={"channel": W.MAIN, "text": "Thursday too", "thread_key": W.WEEKLY, "file": None})
    page.click("#to-channel")
    expect(page.locator("#text")).to_have_attribute("placeholder", "Message Tacitus")
    expect(weekly.locator(".rline .r-n")).to_have_text("4 replies")  # its row stays in its place, its line moves on
    wait_for(lambda: rows.evaluate_all("(rs) => rs.map((r) => r.dataset.thread)"), equals=order)
    page.fill("#text", "A new thing to ask")
    page.press("#text", "Enter")
    wait_for(lambda: stub.posts[-1], equals={"channel": W.MAIN, "text": "A new thing to ask", "thread_key": None, "file": None})
    new = next(m for m in stub.messages if m["text"] == "A new thing to ask")
    expect(rows.last).to_have_attribute("data-thread", new["thread_key"])  # a thread of its own, at the foot
    expect(rows.last.locator(".rline")).to_contain_text("Stub reply to: A new thing to ask")
    expect(page.locator("#to-channel")).to_be_hidden()  # the channel stays on show
    assert not errors, errors


@pytest.mark.parametrize("width", [382, 1280])
def test_a_reply_the_stream_brings_while_the_list_is_read_stays_on_its_row(app, width):
    """A list read made before a reply and answered after it (held 1.5 s
    here) does not move the thread's row back: the row keeps the reply's
    count and line, which the stream brought meanwhile."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = open_at(app, width)
    talk_open(page)
    notes = next(m for m in stub.messages if m["text"] == "Project notes live here.")
    stub.slow[f"GET /channels/{W.ROOM}/threads"] = [1.5]
    reads = stub.list_gets.count(W.ROOM)
    page.evaluate(f"goTo({json.dumps('#/' + W.ROOM)})")
    wait_for(lambda: stub.list_gets.count(W.ROOM) > reads)  # the read is made; its answer waits
    stub.emit_bot(W.ROOM, "The figures are in.", thread_key=notes["thread_key"])
    row = page.locator(f"#messages .trow[data-thread='{notes['thread_key']}']")
    expect(row.locator(".rline .r-text")).to_have_text("The figures are in.")
    expect(page.locator("html")).to_have_attribute("data-calls", "0")  # the held read has landed
    expect(row.locator(".rline .r-n")).to_have_text("1 reply")
    expect(row.locator(".rline .r-text")).to_have_text("The figures are in.")
    assert not errors, errors


@pytest.mark.parametrize("width", [382, 1280])
def test_a_tagged_message_goes_to_the_project_s_conversation(app, width):
    """The tag beside the box sends a new message to a project's
    conversation as a thread of its own, where its turn has the project's
    context; that conversation is on show after, and the tag is back to No
    project. New project asks the bot for a room."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = open_at(app, width)
    talk_open(page)
    expect(page.locator("#tag")).to_have_attribute("aria-label", "Project: none. Pick one")
    page.click("#tag")
    box = page.locator("#tag-box")
    expect(box.get_by_role("button", name="New project")).to_be_visible()
    expect(box.locator(".sheet-item")).to_have_text(["No project", "Example project", "New project"])
    expect(box).not_to_contain_text("null")
    box.get_by_role("button", name="Example project").click()
    expect(page.locator("#tag")).to_have_attribute("aria-label", "Project: Example project. Change it")
    expect(page.locator("#text")).to_have_attribute("placeholder", "Message Example project")
    page.fill("#text", "Add the field notes to the paper")
    page.press("#text", "Enter")
    wait_for(lambda: stub.posts[-1], equals={"channel": W.ROOM, "text": "Add the field notes to the paper",
                                             "thread_key": None, "file": None})
    expect(page.locator("#talk-name")).to_have_text("Example project")
    expect(page.locator("#messages .trow").last).to_contain_text("Stub reply to: Add the field notes")
    expect(page.locator("#text")).to_have_value("")
    page.locator("#channel-list .chip").first.click()
    expect(page.locator("#tag")).to_have_attribute("aria-label", "Project: none. Pick one")
    talk_open(page)
    page.click("#tag")
    page.locator("#tag-box").get_by_role("button", name="New project").click()
    expect(page.locator("#room")).to_be_visible()
    page.fill("#room-name", "Spring workshop")
    page.click("#room-open")
    wait_for(lambda: stub.posts[-1]["text"], equals="open a room for Spring workshop")
    chip = page.locator("#channel-list .chip.room", has_text=re.compile(r"^Spring"))  # its project, once bound
    expect(chip).to_be_visible(timeout=10000)
    wait_for(lambda: "Spring workshop" in (chip.text_content(), chip.get_attribute("title")))  # its first words whole on a phone
    assert not errors, errors


def test_a_new_topic_that_names_a_project_offers_to_move_it_there(app):
    """When a new thread's words name a project with a room (the bot's own
    pack match), the reply carries one offer, in the thread: Move this sends
    the thread's words to that project's conversation as a thread of its
    own; Not now leaves it. Nothing moves by itself."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = open_at(app, 1280)

    def ask(words):
        page.fill("#text", words)
        page.press("#text", "Enter")
        m = wait_for(lambda: next(x for x in stub.messages if x["text"] == words))
        page.locator(f"#messages .trow[data-thread='{m['thread_key']}'] .rline").click()
        echoed(page, stub, words)
    ask("Where does the example project stand?")
    offer = page.locator("#messages .suggest")
    expect(offer).to_contain_text("This sounds like Example project.")
    page.wait_for_timeout(300)  # proving nothing happens: no move by itself
    wait_for(lambda: [p["channel"] for p in stub.posts], equals=[W.MAIN])
    offer.get_by_role("button", name="Not now").click()
    expect(offer).to_have_count(0)
    page.click("#to-channel")
    ask("And the example project budget?")
    page.locator("#messages .suggest").get_by_role("button", name="Move this to Example project").click()
    wait_for(lambda: stub.posts[-1]["channel"], equals=W.ROOM)
    assert stub.posts[-1]["text"] == "And the example project budget?" and stub.posts[-1]["thread_key"] is None
    expect(page.locator("#talk-name")).to_have_text("Example project")
    ask("The example project again")  # in the room: no offer for a thread there
    expect(page.locator("#messages .suggest")).to_have_count(0)
    assert not errors, errors


@pytest.mark.parametrize("width", [382, 1280])
def test_a_request_s_card_opens_in_its_thread_and_sends_from_there(app, width):
    """A request that waits for a tap is an item on Home; a tap opens its
    thread on the right (the whole screen on a phone), its card there with
    the same buttons on the card's own route. Back returns to the
    conversation; a link to the card (the bot's pointer) opens the item,
    and its Send sends. The link is followed before the press: once the
    card's answer comes (0.2 s on, from the stub) its row holds the
    answer's line for a while (app.js, hold) and has no link then."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = open_at(app, width)
    card = _request(stub, "Send this reply?")
    p = home()
    href = f"#/{W.DM}/{card['thread_key']}/{card['id']}"
    p["left"][0]["href"] = href
    stub.set_home(p)
    stub.items["request:w41"] = {**stub.real.item("request:w41"), "goto": href, **card_block(stub, card)}
    wait_for(lambda: page.evaluate("S.home.left[0].href"), equals=href)  # Home read again after its event, a moment later
    pane = open_item(page, "request:w41")
    expect(pane.locator(".h-req .card")).to_contain_text("Send this reply?")
    expect(pane.get_by_role("link", name="Open the card")).to_have_count(0)
    page.click("#item-back")
    expect(pane).to_be_hidden()
    page.evaluate(f"goTo({json.dumps(href)})")
    expect(page.locator(".h-main .h-block[data-ref='request:w41'] > a")).to_have_attribute("aria-current", "true")
    expect(pane.locator(".h-req .card")).to_be_visible()
    pane.locator(".h-req .card").get_by_role("button", name="Send").click()
    wait_for(lambda: [c["action_id"] for c in stub.clicks], equals=["send"])
    assert not errors, errors


def test_to_read_lists_the_digests_and_opens_one_beside_home(app):
    """Mail digests are To read at the side of Home, newest first, each
    opening beside Home with the line that says the bot reads no reply."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = open_at(app, 1280)
    stub.emit_bot(W.DIGEST, ":newspaper: Your morning digest: two worth a look.")
    read = page.locator(".h-read")
    read.locator("summary").click()  # folded under the action list, a line until opened
    expect(read.locator(".h-title").first).to_contain_text("Your morning digest: two worth a look.")
    read.locator("a.h-row").first.click()
    expect(page.locator("#talk-name")).to_have_text("Mail digests")
    expect(page.locator("#composer-off")).to_have_text("Tacitus posts your mail digests here; it does not read replies.")
    expect(page.locator("#composer")).to_be_hidden()
    assert not errors, errors


def test_a_colour_s_menu_renames_archives_and_the_explorer_brings_back(app):
    """A right-click on a colour opens its menu, which renames it, gives it a
    colour and archives it after one question; Projects (from three
    projects) lists the archived ones, and an archived one's menu brings it
    back."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = open_at(app, 1280, setup=lambda stub: [stub.add_room(n) for n in ("Grant renewal", "Lab onboarding")])
    menu = page.locator("#room-menu")
    page.locator("#channel-list .chip.room", has_text="Example project").click(button="right")
    expect(menu.locator("h2")).to_have_text("Example project")
    menu.get_by_role("button", name="Rename").click()
    page.fill("#room-menu-name", "Ocean paper")
    menu.get_by_role("button", name="Save").click()
    wait_for(lambda: stub.room_changes[-1], equals={"id": W.ROOM, "name": "ea-Ocean paper"})
    chip = page.locator("#channel-list .chip.room", has_text="Ocean paper")
    expect(chip).to_be_visible()
    chip.click(button="right")
    menu.get_by_role("button", name="Color 7 of 29").click()
    wait_for(lambda: stub.room_changes[-1], equals={"id": W.ROOM, "color": "#00A2FF"})
    chip.click(button="right")
    menu.get_by_role("button", name="Archive").click()
    expect(menu).to_contain_text("Archive Ocean paper?")
    menu.get_by_role("button", name="Archive").click()
    expect(page.locator("#channel-list .chip.room", has_text="Ocean paper")).to_have_count(0)
    page.click("#all-rooms")
    page.locator("#ex-by .chip-f", has_text="Archived").click()
    page.locator("#explorer .ex-row", has_text="Ocean paper").get_by_role("button", name="Ocean paper: options").click()
    menu.get_by_role("button", name="Bring back").click()
    expect(page.locator("#channel-list .chip.room", has_text="Ocean paper")).to_be_visible()
    assert not errors, errors


def test_a_long_press_on_a_colour_opens_its_menu_as_a_sheet_on_a_phone(app):
    from playwright.sync_api import expect
    page, stub, errors = open_at(app, 382)
    expect(page.locator("#channel-list .chip.room").first).to_be_visible()
    page.evaluate("""() => { const el = document.querySelector('#channel-list .chip.room');
        el.dispatchEvent(new PointerEvent('pointerdown', { pointerType: 'touch', bubbles: true, clientX: 10, clientY: 10 })); }""")
    expect(page.locator("#room-menu")).to_be_visible()
    expect(page.locator("#room-menu h2")).to_have_text("Example project")
    wait_for(lambda: abs((lambda b: b["y"] + b["height"])(page.locator("#room-menu").bounding_box()) - WIDTHS[382]) < 2)  # docked
    assert not errors, errors


def test_a_muted_project_shows_no_dot(app):
    """A reply in a muted project's thread leaves its colour as it is; the
    same with the sound back shows the dot. A reply, since a new thread with
    one message is read once its row shows in Everything's list
    (readRowsSoon)."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = open_at(app, 1280)
    stub.change_room(W.ROOM, muted=True)
    chip = page.locator("#channel-list .chip.room").first
    notes = next(m for m in stub.messages if m["text"] == "Project notes live here.")
    stub.emit_bot(W.ROOM, "A note for the project.", thread_key=notes["thread_key"])
    row = page.locator(f"#messages .trow[data-thread='{notes['thread_key']}']")
    expect(row.locator(".r-new")).to_have_text("1 new")
    expect(chip.locator(".badge, .new-dot")).to_have_count(0)
    stub.change_room(W.ROOM, muted=False)
    expect(chip.locator(".new-dot")).to_have_count(1)
    assert not errors, errors


def test_without_home_the_conversation_takes_the_screen(app):
    from playwright.sync_api import expect
    page, stub, errors = app(viewport={"width": 382, "height": 800}, context=TOUCH)
    expect(page.locator("body")).to_have_class("no-home")
    expect(page.locator("#threads")).to_be_hidden()
    expect(page.locator("#messages .trow").last).to_contain_text("notes.pdf")
    expect(page.locator("#today-peek")).to_be_hidden()
    wait_for(lambda: page.evaluate(SIDEWAYS), equals=[0, 0])
    assert not errors, errors


@pytest.mark.parametrize("width", [382, 1280])
def test_a_name_the_owner_gave_titles_the_thread_on_its_row_and_in_the_header(app, width):
    """A thread the owner named (`name this conversation`) shows the name
    over its row and in the header once open."""
    from playwright.sync_api import expect
    page, stub, errors = open_at(app, width, home=None, home_src=None)
    fig = next(m for m in stub.messages if m["text"] == "Here is the figure.")
    stub.names[fig["thread_key"]] = "Spring retreat plans"
    page.reload()
    row = page.locator(f"#messages .trow[data-thread='{fig['thread_key']}']")
    expect(row.locator(".r-title")).to_have_text("Spring retreat plans")
    row.locator(".rline").click()
    expect(page.locator("#thread-title")).to_have_text("Spring retreat plans")
    assert not errors, errors


def test_a_card_s_topic_in_the_dm_takes_taps_only_and_says_so(app):
    """A topic of the DM opens beside Home with no box to type in: a line
    says to ask in the conversation, with a link there."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = open_at(app, 1280)
    req = _request(stub, "Send this reply?")
    to = f"#/{W.DM}/{req['thread_key']}"
    page.evaluate(f"goTo({json.dumps(to)})")
    expect(page.locator("#talk-name")).to_have_text("Action requests")
    expect(page.locator("#composer")).to_be_hidden()
    off = page.locator("#composer-off")
    expect(off).to_have_text("Here you only tap buttons. To ask Tacitus something, use the conversation.")
    off.locator("a").click()
    expect(page.locator("#talk-name")).to_have_text("Chat")
    expect(page.locator("#composer")).to_be_visible()
    assert not errors, errors


def test_a_waiting_request_counts_in_the_tab_title(app):
    """With Home off the page's title counts the requests that wait for a
    tap, not new messages, and one leaves it once answered."""
    from playwright.sync_api import expect
    page, stub, errors = open_at(app, 382, home=None, home_src=None)
    expect(page).to_have_title(re.compile(r"^(?!\().* · Tacitus$"))
    req = _request(stub, "Send this reply?")
    expect(page).to_have_title(re.compile(r"^\(1\) .* · Tacitus$"))
    stub.change(req, "status", kind="status", text=":white_check_mark: Sent.")
    expect(page).to_have_title(re.compile(r"^(?!\().* · Tacitus$"))
    assert not errors, errors


def test_debug_mode_off_leaves_the_health_room_out_of_the_colours(app):
    from playwright.sync_api import expect
    page, stub, errors = open_at(app, 1280, debug=False)
    expect(page.locator("#channel-list .chip.room")).to_have_count(1)
    expect(page.locator("#channel-list")).not_to_contain_text("health")
    stub.set_debug(True) if hasattr(stub, "set_debug") else None
    assert not errors, errors


# A file dropped on Home, as a browser fires it: a drag over Home, then the drop.
DROP = """([name, text]) => { const dt = new DataTransfer(); dt.items.add(new File([text], name, { type: 'text/plain' }));
  const at = document.querySelector('#thread-list');
  for (const type of ['dragover', 'drop']) at.dispatchEvent(new DragEvent(type, { bubbles: true, cancelable: true, dataTransfer: dt })); }"""


def test_a_file_dropped_on_home_is_given_and_its_receipt_comes_beside_home(app):
    """Under Everything a file dropped on Home goes to the intake route with
    no thread named; the thread it starts in the EA channel opens beside
    Home and its receipt comes there: Filed, with Wrong project, or the
    question with the close projects, No project and a menu, each an
    ordinary card press. No Give a file button where a drag works."""
    import re
    from urllib.parse import quote
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = open_at(app, 1280)
    expect(page.locator("#give-file")).to_be_hidden()
    page.evaluate(DROP, ["call.vtt", "WEBVTT"])
    wait_for(lambda: [[f for f, _ in i["files"]] for i in stub.intakes], equals=[["call.vtt"]])
    # the stub records the intake before it adds the file's message
    m = wait_for(lambda: next(x for x in stub.messages if (x.get("file") or {}).get("name") == "call.vtt"))
    expect(page).to_have_url(re.compile(re.escape(f"#/{quote(W.MAIN, safe='')}/{m['thread_key']}") + "$"))
    card = page.locator("#messages .card")
    expect(card).to_contain_text("Filed call.vtt under Harbor survey.")
    # A note whose button undoes does not wait: its edge is not the orange. The question's is.
    orange = """(e) => { const i = document.createElement('i'); i.style.color = 'var(--wait)'; e.append(i);
        const c = getComputedStyle(i).color; i.remove(); return getComputedStyle(e).boxShadow.includes(c); }"""
    expect(card).to_have_attribute("data-undo", "")
    wait_for(lambda: card.evaluate(orange), equals=False)
    card.get_by_role("button", name="Wrong project").click()
    wait_for(lambda: [c["action_id"] for c in stub.clicks], equals=["filedrop_wrong"])
    page.evaluate(DROP, ["ask-dates.txt", "Two dates."])
    wait_for(lambda: len(stub.intakes), equals=2)
    ask = page.locator("#messages .card", has_text="Which project is this file for?")
    expect(ask.locator(".card-actions button")).to_have_text(["Harbor survey", "Lab move", "No project"])
    expect(ask.locator("select")).to_be_visible()
    wait_for(lambda: ask.evaluate(orange), equals=True)
    ask.get_by_role("button", name="Lab move").click()
    wait_for(lambda: [(c["action_id"], c["value"]) for c in stub.clicks][-1], equals=("filedrop_pick", {"f": 1, "p": "lab-move"}))
    assert not errors, errors


def test_a_file_given_to_a_bot_with_no_intake_goes_to_a_new_topic(app):
    """A bot with no intake route answers 404: the file goes as an upload
    in a new topic of the EA channel, on show after."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = open_at(app, 1280, workers=False)  # it routes the page's requests
    page.route("**/api/intake", lambda route: route.fulfill(status=404, json={"error": "not found"}))
    page.evaluate(DROP, ["notes.txt", "Notes."])
    wait_for(lambda: (page.evaluate("0"), [(u["channel"], u["thread_key"]) for u in stub.uploads])[1], equals=[(W.MAIN, None)])
    expect(page.locator("#messages .msg", has_text="notes.txt")).to_be_visible()  # the bot's reply may follow it
    assert [e for e in errors if "404" not in e] == []


def test_with_a_colour_picked_a_dropped_file_goes_to_that_projects_conversation(app):
    """With a project's colour picked the owner has said which project: the
    file goes to that project's conversation, the one on show, as a thread
    of its own (an ordinary upload) that opens, and never to the intake
    route."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = open_at(app, 1280)
    page.locator("#channel-list .chip.room").first.click()
    wait_for(lambda: page.evaluate(f"S.channel === {json.dumps(W.ROOM)} && S.placed"))
    page.evaluate(DROP, ["plan.txt", "The plan."])
    wait_for(lambda: [(u["channel"], u["thread_key"]) for u in stub.uploads], equals=[(W.ROOM, None)])
    expect(page.locator("#thread-title")).to_contain_text("plan.txt")
    expect(page.locator("#messages .msg", has_text="plan.txt")).to_be_visible()  # the bot's reply may follow it
    assert stub.intakes == []
    assert not errors, errors


def test_a_phone_gives_a_file_with_its_button(app):
    """A phone has no drag: Home's top has Give a file, a full-size target,
    and the file it picks is given as a drop is, its topic slid up."""
    from playwright.sync_api import expect
    page, stub, errors = open_at(app, 382)
    open_today(page)
    give = page.locator("#give-file")
    expect(give).to_be_visible()
    wait_for(lambda: give.bounding_box()["height"] >= 44)
    with page.expect_file_chooser() as chooser:
        give.click()
    chooser.value.set_files({"name": "scan.txt", "mimeType": "text/plain", "buffer": b"For the bench shuffle."})
    wait_for(lambda: [[f for f, _ in i["files"]] for i in stub.intakes], equals=[["scan.txt"]])
    expect(page.locator("#today-tray")).to_be_hidden()
    expect(page.locator("#messages .card")).to_contain_text("Filed scan.txt under Harbor survey.")
    wait_for(lambda: page.evaluate(SIDEWAYS), equals=[0, 0])
    assert not errors, errors
