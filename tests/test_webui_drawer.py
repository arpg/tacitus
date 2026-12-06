"""The web app in a browser: the drawer's width and a room's menu.

The channel list takes the width its names need and its edge drags or
keys another that the browser keeps, its foot stays inside it at every
width, and on a phone every control is 44px high and nothing scrolls
sideways. A room's menu (dots with a mouse, a long press with a finger)
renames it in place, archives it after one question, brings an archived
one back and mutes it; debug mode leaves the health room out.

The browser fixtures (one Chromium per file, a fresh context and stub per
test) and the helpers more than one file uses are in tests/webui_browser.py;
tests/test_webui.py holds the checks that need no browser.
"""
import re
import sys
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))

from webui_browser import (  # noqa: E402,F401  (the fixtures and helpers)
    FAKE_PROMPT, PHONE, SIDEWAYS, SMALL_TARGETS, SUBS, app, browser, drawer_drawn, open_thread,
    settled, stub_factory, wait_for,
)


# -- the menu's width: its own, the owner's, and its foot at every width ----

NAV_W = "Math.round($('channels').getBoundingClientRect().width)"


KEPT_W = "localStorage.getItem('tacitus-menu-width')"


# The height of each name on show, and the hover text of each.
NAMES = """[...document.querySelectorAll('#channels .c-name')].filter((el) => el.offsetWidth)
    .map((el) => [el.textContent, el.offsetHeight, el.getAttribute('title')])"""


NO_STORAGE = "Object.defineProperty(window, 'localStorage', { get() { throw new DOMException('denied', 'SecurityError'); } });"


def _drag(page, dx):
    box = page.locator("#nav-edge").bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + dx, y, steps=6)
    page.mouse.up()


def test_the_menu_takes_the_width_its_names_need_and_drags_wider(app):
    """Where the menu is a column, it is as wide as its longest name on one
    line, within 240 to 300px; a longer name wraps to a second line, and
    one cut short there shows whole on hover. Its edge is a separator: a
    drag sets the width, which this browser keeps over a reload, the
    conversation keeps 480px whatever the width, and a double-click gives
    the menu its own width again. Without storage it works the same for
    the visit."""
    from playwright.sync_api import expect
    page, stub, errors = app()
    page.wait_for_selector(".thread-item")
    edge = page.locator("#nav-edge")
    for k, v in {"role": "separator", "aria-orientation": "vertical", "aria-controls": "channels",
                 "aria-valuemin": "180", "aria-valuemax": "420", "tabindex": "0"}.items():
        expect(edge).to_have_attribute(k, v)
    expect(edge).to_be_visible()
    drawer_drawn(page)
    own = page.evaluate(NAV_W)  # settled: drawer_drawn, every name the menu fits is drawn
    assert 240 <= own <= 300
    expect(edge).to_have_attribute("aria-valuenow", str(own))
    wait_for(lambda: {n for n, _h, _t in page.evaluate(NAMES)} >= {"Action requests", "Ask Tacitus", "Scheduling",
                                                                   "example-project"})
    wait_for(lambda: all(hgt < 25 and title is None for _n, hgt, title in page.evaluate(NAMES)))  # one line each, nothing cut
    # A long name wraps to two lines at the widest the menu takes by itself; a longer one is cut there.
    stub.add_room("made up workshop on rooms with long names")
    stub.add_room("an imaginary programme on the wrapping of very long room names in a narrow menu")
    expect(page.locator(".c-name", has_text="an-imaginary-programme")).to_have_count(1)
    wait_for(lambda: page.evaluate(NAV_W) == 300)
    long = "an-imaginary-programme-on-the-wrapping-of-very-long-room-names-in-a-narrow-menu"
    named = lambda: {n: (hgt, title) for n, hgt, title in page.evaluate(NAMES)}  # noqa: E731
    wait_for(lambda: 30 < named()["made-up-workshop-on-rooms-with-long-names"][0] < 45
             and named()["made-up-workshop-on-rooms-with-long-names"][1] is None)
    wait_for(lambda: named()[long][0] < 45 and named()[long][1] == long)
    # A drag sets the width; this browser keeps it.
    _drag(page, 60)
    wait_for(lambda: page.evaluate(NAV_W), equals=360)
    expect(edge).to_have_attribute("aria-valuenow", "360")
    wait_for(lambda: page.evaluate(KEPT_W), equals="360")
    page.reload()
    page.wait_for_selector(".thread-item")
    wait_for(lambda: page.evaluate(NAV_W), equals=360)
    # As wide as it goes: 420px, and on a narrower window the conversation keeps 480px.
    _drag(page, 300)
    wait_for(lambda: page.evaluate(NAV_W), equals=420)
    wait_for(lambda: page.evaluate("$('thread').getBoundingClientRect().width"), equals=1280 - 420 - 320)
    page.set_viewport_size({"width": 1201, "height": 800})
    wait_for(lambda: page.evaluate("$('thread').getBoundingClientRect().width") >= 480)
    page.set_viewport_size({"width": 1280, "height": 800})
    wait_for(lambda: page.evaluate(NAV_W), equals=420)
    # A double-click gives back the menu's own width, and forgets the one kept.
    edge.dblclick()
    wait_for(lambda: page.evaluate(NAV_W) == 300)
    wait_for(lambda: page.evaluate(KEPT_W) is None)
    assert not errors, errors
    # A browser that keeps nothing: the menu at its own width, and a drag for this visit.
    page, stub, errors = app(init=NO_STORAGE)
    page.wait_for_selector(".thread-item")
    page.click("#welcome-skip")  # it cannot remember the welcome was closed either
    drawer_drawn(page)
    own = page.evaluate(NAV_W)  # settled: drawer_drawn, every name the menu fits is drawn
    assert 240 <= own <= 300
    _drag(page, 40)
    wait_for(lambda: page.evaluate(NAV_W), equals=own + 40)
    assert not errors, errors


def test_the_menu_s_edge_moves_with_the_keys_and_keeps_the_split(app):
    """The separator takes the focus: the arrow keys move it 16px (64px with
    Shift), Home and End take it to 180 and 420px, and Enter gives the menu
    its own width again. In a window 1000 to 1200px wide, split at its
    centre, the menu takes from the conversations beside it, which keep
    300px at the menu's own width and 260px at the owner's."""
    from playwright.sync_api import expect
    page, stub, errors = app()
    page.wait_for_selector(".thread-item")
    edge = page.locator("#nav-edge")
    drawer_drawn(page)
    own = page.evaluate(NAV_W)  # every name the menu fits is drawn
    edge.focus()
    for key, want in (("ArrowRight", own + 16), ("Shift+ArrowLeft", own - 48), ("Home", 180), ("End", 420)):
        edge.press(key)
        wait_for(lambda: page.evaluate(NAV_W), equals=want, msg=key)
        expect(edge).to_have_attribute("aria-valuenow", str(want))
        wait_for(lambda: page.evaluate(KEPT_W), equals=str(want))
    edge.press("Enter")
    wait_for(lambda: page.evaluate(NAV_W), equals=own)
    wait_for(lambda: page.evaluate(KEPT_W) is None)
    page.set_viewport_size({"width": 1100, "height": 800})
    split = "[$('threads').getBoundingClientRect().width, $('thread').getBoundingClientRect().left]"
    wait_for(lambda: page.evaluate(NAV_W), equals=min(own, 250))
    wait_for(lambda: page.evaluate(split), equals=[550 - min(own, 250), 550])
    edge.press("End")
    wait_for(lambda: page.evaluate(NAV_W), equals=290)
    wait_for(lambda: page.evaluate(split), equals=[260, 550])
    wait_for(lambda: page.evaluate(KEPT_W), equals="290")  # the width shown, not the one asked for
    assert not errors, errors


# The foot's controls on show that reach outside the menu.
OUTSIDE = """() => { const nav = $('channels').getBoundingClientRect();
  return [...document.querySelectorAll('#drawer-foot > *, #drawer-foot button')]
    .filter((el) => el.offsetWidth).map((el) => [el.id || el.textContent.trim(), el.getBoundingClientRect()])
    .filter(([, r]) => r.left < nav.left - 0.5 || r.right > nav.right + 0.5).map(([n]) => n); }"""


def test_the_menu_s_foot_stays_inside_the_menu_at_every_width(app):
    """Each control at the menu's foot (the install line with its buttons,
    Settings with its hint) stays inside the menu: in the drawer
    of a narrow window, in the column split at the centre and at its
    narrowest."""
    from playwright.sync_api import expect
    page, stub, errors = app(viewport={"width": 700, "height": 800}, push=True, settings=True, subscriptions=SUBS)
    page.wait_for_selector(".thread-item")
    page.evaluate(FAKE_PROMPT)  # the install line, with its button
    page.click("#menu")
    expect(page.locator("#channels")).to_be_in_viewport()
    expect(page.locator("#install-btn")).to_be_visible()
    wait_for(lambda: page.evaluate("getComputedStyle($('channels')).transform") == "none")  # the drawer's slide ended
    wait_for(lambda: page.evaluate(OUTSIDE), equals=[])
    for width in (1000, 1100, 1280):
        page.set_viewport_size({"width": width, "height": 800})
        wait_for(lambda: page.evaluate(OUTSIDE), equals=[], msg=width)
        page.locator("#nav-edge").press("Home")
        wait_for(lambda: page.evaluate(NAV_W), equals=180)
        wait_for(lambda: page.evaluate(OUTSIDE), equals=[], msg=width)
        page.locator("#nav-edge").press("Enter")
    wait_for(lambda: page.evaluate(SIDEWAYS), equals=[0, 0])
    assert not errors, errors


def test_a_phone_gets_44px_targets_and_never_scrolls_sideways(app):
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = app(viewport={"width": 390, "height": 844},
                             context={"has_touch": True, "is_mobile": True, "device_scale_factor": 3})
    page.wait_for_selector(".thread-item")
    # Closed, the drawer is out of the tab order.
    wait_for(lambda: page.evaluate("getComputedStyle($('channels')).visibility"), equals="hidden")
    wait_for(lambda: page.evaluate(SMALL_TARGETS), equals=[])
    page.click("#menu")
    expect(page.locator("#channels")).to_be_in_viewport()
    wait_for(lambda: page.evaluate(SMALL_TARGETS), equals=[])
    page.click("#scrim", position={"x": 370, "y": 400})
    open_thread(page, "Draft a reply")
    page.evaluate("document.querySelector('.card-actions').scrollIntoView({ block: 'center' })")
    wait_for(lambda: page.evaluate(SMALL_TARGETS), equals=[])
    page.click("#back")
    open_thread(page, "Open a room")
    wait_for(lambda: page.evaluate(SMALL_TARGETS), equals=[])
    wait_for(lambda: page.evaluate(SIDEWAYS), equals=[0, 0])
    stub.emit_bot(W.MAIN, "Wide: https://e.example/" + "a/" * 80 + " " + "x" * 120
                  + "\n\n```\n" + "y = 1  " * 40 + "\n```\n\n| a | b | c |\n|---|---|---|\n"
                  + "| one two three four | five six seven eight | nine ten eleven twelve |")
    page.click("#back")
    open_thread(page, "Wide:")
    wait_for(lambda: page.evaluate(SIDEWAYS), equals=[0, 0])
    assert not errors, errors


def test_a_logo_that_fails_loads_again_and_never_shows_a_broken_image(app):
    """A logo that fails (the proxy in front of the bot answers 502 while
    the bot restarts) is hidden, so the menu's header shows the name alone,
    never the browser's broken-image mark, and loads once more a moment
    later. One that fails again stays hidden, with no third try."""
    from playwright.sync_api import expect
    page, stub, errors = app(context={"service_workers": "block"},
                             setup=lambda stub: stub.files_down.update({"favicon.svg": 502}))
    logo, name = page.locator("#logo"), page.locator("#channels .brand [data-brand=product]")
    expect(logo).to_be_hidden()
    expect(name).to_have_text("Tacitus")
    expect(name).to_be_visible()
    stub.files_down.clear()
    expect(logo).to_be_visible()
    wait_for(lambda: page.evaluate("$('logo').naturalWidth") > 0)
    stub.files_down["favicon.svg"] = 502
    page.reload()
    expect(logo).to_be_hidden()
    wait_for(lambda: page.evaluate("$('logo').dataset.again"), equals="1")
    page.wait_for_timeout(2500)  # proving nothing happens: the one try more is spent
    expect(logo).to_be_hidden()
    expect(name).to_be_visible()
    # The logo's three loads that failed: the first, then the second page's and its one try more.
    wait_for(lambda: errors, equals=["Failed to load resource: the server responded with a status of 502 (Bad Gateway)"] * 3)


# -- a room's menu: rename, archive, bring back ----------------------------

# A finger held still on an element for 700 ms, then lifted, and the tap's
# click on what is under it: what a long press sends.
PRESS = """(sel) => new Promise((done) => {
    const r = document.querySelector(sel).getBoundingClientRect();
    const [x, y] = [r.left + 20, r.top + r.height / 2];
    const at = (type) => document.elementFromPoint(x, y).dispatchEvent(new (type === 'click' ? MouseEvent : PointerEvent)(
        type, { pointerType: 'touch', bubbles: true, cancelable: true, clientX: x, clientY: y }));
    at('pointerdown');
    setTimeout(() => { at('pointerup'); at('click'); setTimeout(() => done(location.hash), 50); }, 700);
})"""


def test_a_rooms_dots_open_its_menu_and_rename_it_in_place(app):
    """With a mouse, the dots beside a room open its menu; the fixed places
    have none. Rename room puts the name in a field, Save sends it with the
    bot's "ea-" mark kept, a name in use is refused in the sheet, and the
    drawer follows the answer and the bot's channel events."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = app()
    page.wait_for_selector(".thread-item")
    wait_for(lambda: page.locator("#channel-list > a.chan .room-more").count(), equals=0)
    expect(page.locator(".chan-row")).to_have_count(3)  # the room, the archived one and the digests
    row, menu = page.locator(f'.chan-row[data-room="{W.ROOM}"]'), page.locator("#room-menu")
    dots = row.locator(".room-more")
    expect(dots).to_have_attribute("aria-label", "Room options: example-project")
    row.hover()
    dots.click()
    expect(menu.locator("h2")).to_have_text("example-project")
    expect(menu.locator("button:not(.swatch)")).to_have_text(["Rename room", "Mute", "Archive room", "Cancel"])
    wait_for(lambda: page.evaluate("location.hash"), equals="#/stream%3A9")  # the dots open no room
    menu.get_by_role("button", name="Rename room").click()
    field = menu.locator("#room-menu-name")
    expect(field).to_have_value("example-project")
    expect(field).to_be_focused()
    expect(menu.locator("button")).to_have_text(["Cancel", "Save"])
    menu.get_by_role("button", name="Cancel").click()
    expect(menu).to_be_hidden()
    row.hover()
    dots.click()
    menu.get_by_role("button", name="Rename room").click()
    field.fill("old-project")  # the archived room's name, shown without its mark
    field.press("Enter")
    expect(menu.locator(".error")).to_have_text("Not changed: Another room has that name.")
    expect(menu).to_be_visible()
    field.fill("  Atlas   paper ")
    menu.get_by_role("button", name="Save").click()
    expect(menu).to_be_hidden()
    wait_for(lambda: stub.room_changes, equals=[{"id": W.ROOM, "name": "ea-Atlas paper"}])
    expect(row.locator(".c-name")).to_have_text("Atlas paper")
    # a rename made elsewhere reaches the drawer as the bot's channel event
    stub.change_room(W.ROOM, name="ea-atlas")
    expect(row.locator(".c-name")).to_have_text("atlas")
    assert errors == ["Failed to load resource: the server responded with a status of 409 (Conflict)"]


def test_archive_asks_once_and_bring_back_returns_the_room(app):
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = app()
    page.wait_for_selector(".thread-item")
    menu = page.locator("#room-menu")
    page.locator(f'.chan-row[data-room="{W.ROOM}"]').hover()
    page.locator(f'.chan-row[data-room="{W.ROOM}"] .room-more').click()
    menu.get_by_role("button", name="Archive room").click()
    expect(menu.locator("p:not(.error)")).to_have_text(
        "Archive example-project? Its conversations stay; the room moves under Archived.")
    expect(menu.locator("button")).to_have_text(["Cancel", "Archive"])
    menu.get_by_role("button", name="Archive", exact=True).click()
    expect(menu).to_be_hidden()
    wait_for(lambda: stub.room_changes, equals=[{"id": W.ROOM, "archived": True}])
    archived = page.locator("#channel-list details.archived")
    expect(archived.locator("summary")).to_have_text("Archived (2)")
    expect(archived.locator(".c-name")).to_have_text(["example-project", "old-project"])
    # an archived room's menu brings it back, and nothing else
    archived.locator("summary").click()
    old = archived.locator(f'.chan-row[data-room="{W.OLD}"]')
    old.hover()
    old.locator(".room-more").click()
    expect(menu.locator("button")).to_have_text(["Bring back", "Cancel"])
    menu.get_by_role("button", name="Bring back").click()
    expect(menu).to_be_hidden()
    wait_for(lambda: stub.room_changes[-1], equals={"id": W.OLD, "archived": False})
    expect(page.locator(f'#channel-list > .chan-row[data-room="{W.OLD}"] .c-name')).to_have_text("old-project")
    assert not errors, errors


def test_a_menu_opened_while_the_app_loads_stays_open(app):
    """On a slow network the owner opens the menu before the app has drawn
    its first place: the first place the app opens on (and Home, which an
    address with no place opens) leaves it open, and Settings shows in it
    once the app is ready."""
    from playwright.sync_api import expect
    page, stub, errors = app(**PHONE, setup=lambda stub: stub.slow.update({"GET /channels": 1.0}))
    page.click("#menu")
    expect(page.locator("#open-settings")).to_be_visible()
    expect(page).to_have_url(re.compile(r"#/home$|#/stream"))
    expect(page.locator("body")).to_have_class(re.compile(r"\bdrawer\b"))
    page.click("#open-settings")
    expect(page.locator("#settings")).to_be_visible()
    assert not errors, errors


def test_the_archived_fold_stays_as_the_owner_left_it_through_a_redraw(app):
    """Archived opened by the owner stays open when the menu draws again (a
    new message's count), and shut once the owner shuts it."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = app()
    page.wait_for_selector(".thread-item")
    archived = page.locator("#channel-list details.archived")
    archived.locator("summary").click()
    expect(archived).to_have_attribute("open", "")
    stub.emit_bot(W.SCHED, "A new time came in.")
    expect(page.locator(f'a.chan[href="#/{quote(W.SCHED, safe="")}"] .badge')).to_have_text("1")
    expect(archived).to_have_attribute("open", "")
    archived.locator("summary").click()
    expect(archived).not_to_have_attribute("open", "")
    stub.emit_bot(W.SCHED, "Another time came in.")
    expect(page.locator(f'a.chan[href="#/{quote(W.SCHED, safe="")}"] .badge')).to_have_text("2")
    expect(archived).not_to_have_attribute("open", "")
    assert not errors, errors


def test_a_muted_channel_keeps_its_count_off_the_menu_and_the_title(app):
    """The digests start muted: their new messages show a grey count beside
    the name, add nothing to the title, and the channel keeps its place in
    the drawer. Mute in a room's menu mutes the room the same way; the
    digests' menu holds Unmute alone, and Unmute brings their count back."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = app()
    page.wait_for_selector(".thread-item")
    expect(page.locator('a.chan[href="#/stream%3A9"] .badge')).to_be_visible()
    shown = lambda: int((re.match(r"\((\d+)\)", page.title()) or [0, 0])[1])  # noqa: E731
    names = lambda: page.locator("#channel-list .c-name").all_text_contents()  # noqa: E731
    drawer_drawn(page)
    settled(page)
    before, order = shown(), names()  # Recent's first read drawn, no read on its way
    stub.emit_bot(W.DIGEST, "Mail digest one")
    stub.emit_bot(W.DIGEST, "Mail digest two")
    digest = page.locator(f'.chan-row[data-room="{W.DIGEST}"]')
    expect(digest.locator(".badge.muted")).to_have_text("2")
    expect(digest.locator("a.chan")).not_to_have_class(re.compile(r"\bunread\b"))
    wait_for(lambda: shown() == before and names() == order)
    room = page.locator(f'.chan-row[data-room="{W.ROOM}"]')
    stub.emit_bot(W.ROOM, "A note in the room")
    expect(room.locator(".badge")).to_be_visible()
    before, in_room = shown(), int(room.locator(".badge").text_content())
    menu = page.locator("#room-menu")
    room.hover()
    room.locator(".room-more").click()
    menu.get_by_role("button", name="Mute").click()
    expect(menu).to_be_hidden()
    wait_for(lambda: stub.room_changes, equals=[{"id": W.ROOM, "muted": True}])
    expect(room.locator(".badge.muted")).to_have_text(str(in_room))
    expect(page).to_have_title(f"({before - in_room}) Tacitus" if before > in_room else "Tacitus")
    digest.hover()
    digest.locator(".room-more").click()
    expect(menu.locator("h2")).to_have_text("Mail digests")
    expect(menu.locator("button")).to_have_text(["Unmute", "Cancel"])
    menu.get_by_role("button", name="Unmute").click()
    expect(menu).to_be_hidden()
    wait_for(lambda: stub.room_changes[-1], equals={"id": W.DIGEST, "muted": False})
    expect(digest.locator(".badge:not(.muted)")).to_have_text("2")
    expect(page).to_have_title(f"({before - in_room + 2}) Tacitus")
    assert not errors, errors


def test_debug_mode_off_leaves_the_health_room_out_and_the_switch_brings_it_back(app):
    """With debug mode off the bot marks the health room hidden: the drawer
    leaves it out, and its unread report adds nothing to the title. The
    Debug mode switch in the Settings menu shows the bot's answer when the
    menu opens and saves at once; the bot's `channel` event then shows the
    room, and turning the switch off hides it again."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = app(debug=False)
    page.wait_for_selector(".thread-item")
    room = page.locator(f'#channel-list a.chan[href="#/{W.HEALTH}"]')
    expect(page.locator("#channel-list a.chan .c-name").first).to_be_visible()
    expect(room).to_have_count(0)
    shown = lambda: int((re.match(r"\((\d+)\)", page.title()) or [0, 0])[1])  # noqa: E731
    before = shown()
    page.locator("#open-settings").click()
    row, box = page.locator("#debug-row"), page.locator("#debug")
    expect(row.locator(".s-label")).to_have_text("Debug mode")
    expect(row.locator(".s-detail")).to_have_text(
        "Shows the checks and reports Tacitus runs on itself. Problems you need to fix show either way.")
    expect(box).not_to_be_checked()
    row.click()
    expect(box).to_be_checked()  # at the click, before the save reaches the bot
    wait_for(lambda: stub.debug_posts == [{"on": True}])
    expect(room).to_have_count(1)
    expect(room.locator(".c-name")).to_have_text("health")
    expect(page).to_have_title(f"({before + 1}) Tacitus")
    expect(box).to_be_enabled()  # the save answered: a tap before then is one the switch ignores
    row.click()
    expect(box).not_to_be_checked()
    wait_for(lambda: stub.debug_posts[-1] == {"on": False})
    expect(room).to_have_count(0)
    expect(page).to_have_title(f"({before}) Tacitus" if before else "Tacitus")
    # the menu opened again reads the switch from the bot
    stub.debug = True
    page.locator("#settings-close").click()
    page.locator("#open-settings").click()
    expect(box).to_be_checked()
    assert not errors, errors


def test_the_debug_switch_shows_only_where_the_bot_serves_it(app):
    from playwright.sync_api import expect
    page, stub, errors = app()
    page.wait_for_selector(".thread-item")
    page.locator("#open-settings").click()
    expect(page.locator("#tour-again")).to_be_visible()
    expect(page.locator("#debug-row")).to_be_hidden()
    assert not errors, errors


def test_a_long_press_on_a_room_opens_its_menu_as_a_sheet_on_a_phone(app):
    """On a phone the dots are gone: a long press on a room opens its menu,
    docked to the bottom with 44px buttons, and the tap that ends the press
    opens nothing, nor presses the sheet's button that opened under it. A
    long press on a fixed place opens no menu."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = app(**PHONE)
    page.wait_for_selector(".thread-item")
    drawer_drawn(page)  # the scroll below holds the row, which Recent's first draw replaces
    page.click("#menu")
    wait_for(lambda: page.evaluate("document.getElementById('channels').getBoundingClientRect().left >= 0"))
    expect(page.locator(f'.chan-row[data-room="{W.ROOM}"] .room-more')).to_be_hidden()
    before = page.evaluate("location.hash")
    page.locator(f'.chan-row[data-room="{W.ROOM}"]').scroll_into_view_if_needed()  # under More, past Recent
    page.evaluate(PRESS, f'.chan-row[data-room="{W.ROOM}"] a.chan')
    expect(page).to_have_url(re.compile(re.escape(before) + "$"))  # the press opened nothing
    menu = page.locator("#room-menu")
    expect(menu).to_be_visible()
    wait_for(lambda: (box := menu.bounding_box()) and (round(box["x"]), round(box["width"]), round(box["y"] + box["height"])),
             equals=(0, 390, 844))
    wait_for(lambda: page.evaluate(SMALL_TARGETS), equals=[])
    menu.get_by_role("button", name="Rename room").click()
    wait_for(lambda: page.evaluate(SMALL_TARGETS), equals=[])
    menu.get_by_role("button", name="Cancel").click()
    expect(menu).to_be_hidden()
    page.locator('#channel-list > a.chan[href="#/stream%3A9"]').scroll_into_view_if_needed()
    page.evaluate(PRESS, '#channel-list > a.chan[href="#/stream%3A9"]')
    expect(menu).to_be_hidden()
    wait_for(lambda: page.evaluate(SIDEWAYS), equals=[0, 0])
    assert not errors, errors


ROW = """() => { const r = (id) => $(id).getBoundingClientRect(); const head = document.querySelector('#channels > .bar');
  return {head: head.getBoundingClientRect().bottom, row: r('new-row').top, search: r('search-open').top,
          light: r('light-nav'), message: r('new-message'), room: r('new-room'), width: r('new-row').width}; }"""


# Each button of the row shows its whole label and stays inside the menu.
WHOLE = """[...$('new-row').children].filter((b) => !b.hidden).every((b) => b.scrollWidth <= b.clientWidth
  && b.getBoundingClientRect().right <= $('channels').getBoundingClientRect().right)"""


def test_new_message_and_new_room_sit_under_the_menu_s_header(app):
    """New message and New room share a row under the menu's header, above
    Search; the status light keeps its place in the header beside the name,
    clear of the row. New message opens a new conversation in Ask Tacitus
    from any place, with the composer ready; New room opens its dialog. In a
    mode without rooms New message takes the whole row. On a phone the row
    is in the drawer, each button a full tap target, and New message closes
    the drawer."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    status = {"level": "warn", "line": "Outlook is not answering", "as_of": 0, "cleared": [],
              "conditions": [{"id": "mail-service", "level": "warn", "title": "Outlook is not answering",
                              "line": "Outlook is not answering.", "todo": "Nothing to do.", "since": 0,
                              "read": False}]}
    page, stub, errors = app(status=status)
    drawer_drawn(page)
    expect(page.locator("#new-message")).to_have_text("New message")
    expect(page.locator("#new-room")).to_have_text("New room")
    expect(page.locator("#light-nav")).to_be_visible()
    box = wait_for(lambda: (b := page.evaluate(ROW))["head"] <= b["row"] < b["search"]
                   and b["light"]["bottom"] <= b["row"] and b)  # the light stays in the header, clear of the row
    # side by side where the font lets both fit, else one under the other; never cut, never outside the menu
    side = box["message"]["right"] <= box["room"]["left"] and box["message"]["top"] == box["room"]["top"]
    assert side or box["room"]["top"] >= box["message"]["bottom"], box
    wait_for(lambda: page.evaluate(WHOLE), msg=box)
    wait_for(lambda: page.evaluate("$('drawer-foot').contains($('new-room'))") is False)
    page.goto(page.url.split("#")[0] + f"#/{W.SCHED}")
    expect(page.locator("#channel-name")).to_have_text("Scheduling")
    page.locator("#new-message").click()
    expect(page).to_have_url(re.compile(re.escape("#/" + quote(W.MAIN, safe="") + "/%2B") + "$"))
    expect(page.locator("#text")).to_be_focused()
    page.locator("#new-room").click()
    expect(page.locator("#room")).to_be_visible()
    page.keyboard.press("Escape")
    # the menu at its narrowest stacks the two, each whole and inside it
    page.locator("#nav-edge").press("Home")
    wait_for(lambda: (box := page.evaluate(ROW))["room"]["top"] >= box["message"]["bottom"])
    wait_for(lambda: page.evaluate(WHOLE))
    assert not errors, errors
    # a mode without rooms: New message alone, the row's whole width
    page, stub, errors = app(rooms=False)
    drawer_drawn(page)
    expect(page.locator("#new-room")).to_be_hidden()
    wait_for(lambda: abs((box := page.evaluate(ROW))["message"]["width"] - box["width"]) < 1)
    assert not errors, errors
    # a phone: the row in the drawer, full-size targets, and New message closes the drawer
    page, stub, errors = app(**PHONE)
    page.wait_for_selector(".thread-item")
    page.click("#menu")
    expect(page.locator("#new-message")).to_be_in_viewport()
    wait_for(lambda: page.evaluate(SMALL_TARGETS), equals=[])
    wait_for(lambda: page.evaluate(SIDEWAYS), equals=[0, 0])
    page.locator("#new-message").click()
    expect(page.locator("body")).not_to_have_class(re.compile(r"\bdrawer\b"))
    expect(page.locator("#text")).to_be_focused()
    assert not errors, errors


ROOM_LOOK = """(sel) => { const el = document.querySelector(sel), cs = getComputedStyle(el);
  const bar = getComputedStyle(el, '::before');
  return {border: cs.borderTopColor, width: cs.borderTopWidth, fill: cs.backgroundColor,
          bar: bar.content === 'none' ? null : bar.backgroundColor}; }"""
ROOM_LINK = '#channel-list .chan-row a.chan.room[href="#/r1"]'


def test_a_room_is_a_row_with_a_square_in_its_color_and_its_menu_picks_another(app):
    """Each room is a row like any place, with a square in its own color and
    no outline, last in the menu under "Rooms". The open room is filled as
    any open place is, and its name in the list's header carries the same
    square. A right-click on a room opens its menu, which offers the grid
    of colors with the one in use pressed; a pick saves it and every square
    follows. A right-click on a place with no menu leaves the browser's own
    menu."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = app()
    drawer_drawn(page)
    blue, orange, clear = "rgb(0, 118, 186)", "rgb(242, 114, 0)", "rgba(0, 0, 0, 0)"
    room = page.locator(ROOM_LINK)
    expect(room).to_be_visible()
    wait_for(lambda: [page.evaluate(ROOM_LOOK, ROOM_LINK)[k] for k in ("width", "fill", "bar")], equals=["0px", clear, blue])
    wait_for(lambda: room.locator(".c-icon").count(), equals=0)
    wait_for(lambda: page.evaluate("$('channel-list').lastElementChild.matches('details')"))  # Archived, after the rooms
    wait_for(lambda: page.evaluate(f"document.querySelector('{ROOM_LINK}').parentElement.previousElementSibling.textContent"),
             equals="Rooms")
    room.click()
    expect(page.locator("#channel-name")).to_have_text("example-project")
    expect(page.locator("#channel-name")).to_have_class(re.compile(r"\broom-title\b"))
    wait_for(lambda: (g := page.evaluate(ROOM_LOOK, ROOM_LINK))["fill"] != clear and g["bar"] == blue)
    wait_for(lambda: page.evaluate(ROOM_LOOK, "#channel-name")["bar"], equals=blue)
    # the right-click: the menu, its colors, a pick
    room.click(button="right")
    menu = page.locator("#room-menu")
    expect(menu).to_be_visible()
    swatches = menu.locator(".swatch")
    expect(swatches).to_have_count(29)
    expect(menu.locator('.swatch[aria-pressed="true"]')).to_have_count(1)
    wait_for(lambda: swatches.nth(12).get_attribute("aria-pressed"), equals="true")  # #0076BA
    swatches.nth(21).click()  # #F27200
    wait_for(lambda: {"id": W.ROOM, "color": "#F27200"} in stub.room_changes)
    expect(menu).to_be_hidden()
    wait_for(lambda: page.evaluate(ROOM_LOOK, ROOM_LINK)["bar"] == orange)
    wait_for(lambda: page.evaluate(ROOM_LOOK, "#channel-name")["bar"], equals=orange)
    # no menu for Ask Tacitus: the browser keeps its own
    page.locator(f'#channel-list a.chan[href="#/{quote(W.MAIN, safe="")}"]').click(button="right")
    expect(menu).to_be_hidden()
    # leaving the room for a fixed place drops the square from the header
    page.locator(f'#channel-list a.chan[href="#/{quote(W.MAIN, safe="")}"]').click()
    expect(page.locator("#channel-name")).not_to_have_class(re.compile(r"\broom-title\b"))
    assert not errors, errors


def test_a_phone_has_a_bar_under_the_list_and_a_computer_has_none(app):
    """At phone width a bar under the list holds Home, Needs you with its
    count, Find and New message, each a full tap target; the open place is
    marked; Find opens Find or ask and New message a new conversation with
    the composer ready. A conversation shows no bar, and neither does a
    wider window."""
    from playwright.sync_api import expect
    import home_fixtures as F
    import webui_stub_server as W
    page, stub, errors = app(home=F.payload("normal", dm=W.DM, main=W.MAIN), **PHONE)
    page.wait_for_selector(".h-block")
    bar = page.locator("#tabs")
    expect(bar.locator("> :visible")).to_have_text([re.compile("^Home$"), re.compile("^Needs you"), "Find", "New message"])
    expect(page.locator("#tab-home")).to_have_class(re.compile(r"\bactive\b"))
    wait_for(lambda: page.evaluate("[...$('tabs').children].filter((el) => !el.hidden).map((el) => el.getBoundingClientRect().height >= 44)"),
             equals=[True] * 4)
    wait_for(lambda: page.evaluate("$('tabs').getBoundingClientRect().bottom"), equals=844)
    wait_for(lambda: page.evaluate(SIDEWAYS), equals=[0, 0])
    page.click("#tab-needs")
    expect(page.locator("#tab-needs")).to_have_class(re.compile(r"\bactive\b"))
    expect(page.locator("#tab-home")).not_to_have_class(re.compile(r"\bactive\b"))
    page.click("#tab-find")
    expect(page.locator("dialog#find")).to_be_visible()
    page.click("dialog#find >> text=Close")
    page.click("#tab-new")
    expect(page.locator("#text")).to_be_focused()
    expect(bar).to_be_hidden()  # the composer's place
    page.set_viewport_size({"width": 1280, "height": 800})
    page.click("#home-link")
    expect(page.locator(".h-block").first).to_be_visible()
    expect(bar).to_be_hidden()
    assert not errors, errors


def test_a_narrow_list_keeps_a_room_s_name_inside_its_header(app):
    """A folded phone shows the list at about 300px beside the conversation.
    A room's long name stays in the header, on two lines at most, and the
    button gives it the room by saying New; a wide window says it in full."""
    from playwright.sync_api import expect
    import webui_stub_server as W

    def long_name(stub):
        stub.channels[W.ROOM]["name"] = "ea-field-trial-proposal-for-the-spring-season"

    look = """() => {
      const name = document.getElementById('channel-name'), bar = name.closest('.bar');
      const n = name.getBoundingClientRect(), b = bar.getBoundingClientRect();
      return {inside: n.top >= b.top && n.bottom <= b.bottom, lines: Math.round(n.height / parseFloat(getComputedStyle(name).lineHeight)),
              button: document.getElementById('new-thread').innerText.trim()};
    }"""
    page, stub, errors = app(viewport={"width": 703, "height": 900}, setup=long_name)
    page.wait_for_selector(".thread-item")
    page.goto(page.url.split("#")[0] + f"#/{W.ROOM}")
    expect(page.locator("#channel-name")).to_have_class(re.compile(r"\broom-title\b"))
    wait_for(lambda: page.evaluate(look), equals={"inside": True, "lines": 2, "button": "New"})
    expect(page.locator("#new-thread")).to_have_attribute("aria-label", "New conversation")
    assert not errors, errors

    wide, stub, errors = app(viewport={"width": 1280, "height": 800}, setup=long_name)
    wide.wait_for_selector(".thread-item")
    wide.goto(wide.url.split("#")[0] + f"#/{W.ROOM}")
    wait_for(lambda: wide.evaluate(look)["button"], equals="New conversation")
    wait_for(lambda: wide.evaluate(look)["inside"], equals=True)
    assert not errors, errors
