"""The top row's control and the Projects menu (docs/webchat.md, One top
row; The Projects menu), as a person sees it: at none, one, three, eight
and fifty projects and at every size of the layout grid, the control is
whole on one line and names the list on show, a picked project with its
square; it opens the menu, which lists Everything and every project, and
finds, filters, pins and picks a project by mouse or keyboard, with each
project's options. On a phone the menu is a sheet at the foot and raises
no keyboard. Made-up data only.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import home_fixtures as F  # noqa: E402
import webui_layout as L  # noqa: E402
from webui_browser import FAKE_VIEWPORT, app, browser, first_drawn, pick, project_row, settled, stub_factory, wait_for  # noqa: E402,F401

# The control as a person sees it: whole inside the top row, one line high, its name with room for a word.
FITS = """() => { const ctl = document.getElementById('all-rooms'), c = ctl.getBoundingClientRect(), r = document.getElementById('channels').getBoundingClientRect();
  const name = document.getElementById('talk-name');
  return { whole: c.left >= r.left - 0.5 && c.right <= r.right + 0.5 && c.top >= r.top - 0.5 && c.bottom <= r.bottom + 0.5 && c.right <= innerWidth,
           high: Math.round(c.height), row: Math.round(r.height), name: name.textContent, wide: name.clientWidth, square: ctl.classList.contains('room'),
           room: ctl.dataset.room || '', off: ctl.disabled }; }"""


def _rooms(n):
    import webui_stub_server as W

    def setup(stub):
        if n == 0:
            for cid in (W.ROOM, W.OLD):
                stub.channels.pop(cid)
            stub.messages[:] = [m for m in stub.messages if m["channel"] not in (W.ROOM, W.OLD)]
        for i in range(n - 1):
            stub.add_room(f"Field project {i:02d}" if i % 7 else f"A long field project name number {i:02d} for the bar")
    return setup


@pytest.mark.parametrize("count", [0, 1, 3, 8, 50])
@pytest.mark.parametrize("touch", [False, True], ids=["computer", "phone"])
def test_the_control_is_whole_and_names_the_list_at_any_number_of_projects(app, count, touch):
    """At every size, with any number of projects: the top row is one row,
    the control is whole on it, and it names the list on show: Everything,
    or the picked project with its square. The layout rules hold on Home
    and with a project picked."""
    import webui_stub_server as W
    sizes = [s for s in L.SIZES if not s[2] and L.touch(s) == touch]
    w, h, _ = sizes[0]
    page, stub, errors = app(viewport={"width": w, "height": h}, setup=_rooms(count), init=FAKE_VIEWPORT if touch else None,
                             context={"timezone_id": F.ZONE_NAME, **(L.TOUCH if touch else {})},
                             home=F.payload("normal", dm=W.DM, main=W.MAIN), home_src=lambda tz: F.sources("normal", dm=W.DM, main=W.MAIN))
    page.wait_for_selector("html[data-placed]", state="attached")
    first_drawn(page)
    found = []
    last_room = max((cid for cid, c in stub.channels.items() if c["kind"] == "room" and not c["archived"]),
                    key=lambda cid: int(cid[1:]), default=None)
    for w, h, _ in sizes:
        page.set_viewport_size({"width": w, "height": h})
        if touch:
            page.evaluate(f"__vv.width = {w}; __vv.height = {h}; dispatchEvent(new Event('resize'))")
        for where in ["#/home"] + ([f"#/{last_room}"] if last_room else []):
            L.go(page, where)
            settled(page)
            name = "Everything" if where == "#/home" else wait_for(lambda: page.evaluate(f"channelName(chan({last_room!r}))"))
            fit = wait_for(lambda: (lambda f: f if f["name"] == name else None)(page.evaluate(FITS)))
            tag = f"{w}x{h} {where}"
            if not fit["whole"] or fit["high"] > 46 or fit["row"] > 54:
                found.append(f"{tag}: the control is cut, or the top row is more than one row ({fit})")
            if fit["wide"] < 40:
                found.append(f"{tag}: the name has no room for a word ({fit})")
            if fit["off"]:
                found.append(f"{tag}: the control cannot be pressed")
            if (where == "#/home") == fit["square"] or fit["room"] != ("" if where == "#/home" else last_room):
                found.append(f"{tag}: the control does not show the picked project ({fit})")
            found += [f"{tag}: {v}" for v in L.violations(page)]
    assert not found, "\n  ".join(found)
    assert not errors, errors


@pytest.mark.parametrize("size", [(669, 380, 0), (669, 380, 220), (867, 587, 0)], ids=L.size_id)
def test_the_control_names_the_picked_project_in_a_wide_font(app, monkeypatch, size):
    """In a font wider than this machine's, with 29 projects, the control,
    the light and Settings are whole on the one row, and the name has room
    for a word."""
    monkeypatch.setenv("WEBUI_FONT", "DejaVu Sans")
    page, stub, errors = L.open_app(app, size)
    L.go(page, "#/" + L.room_of(stub, "Project 01"))
    assert L.violations(page) == []
    wait_for(lambda: page.evaluate("$('talk-name').textContent === 'Project 01' && $('talk-name').clientWidth >= 40"))
    assert not errors, errors


def test_with_no_project_and_none_to_make_the_control_is_a_name(app):
    """A bot that makes no project rooms, with no project: the control
    says Everything, shows no caret and cannot be pressed."""
    from playwright.sync_api import expect
    page, stub, errors = app(setup=_rooms(0), rooms=False)
    page.wait_for_selector("html[data-placed]", state="attached")
    first_drawn(page)
    expect(page.locator("#all-rooms")).to_be_disabled()
    expect(page.locator("#talk-name")).to_have_text("Everything")
    expect(page.locator("#all-rooms svg")).to_be_hidden()
    assert not errors, errors


def test_on_a_phone_the_menu_is_a_sheet_at_the_foot_and_raises_no_keyboard(app):
    """On a touch screen the menu docks at the foot, the focus is on Close
    (so no keyboard rises until the field is tapped), Everything is its
    first row and the picked row is marked; a row picks its project."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = L.open_app(app, (382, 678, 0))
    L.go(page, f"#/{W.MAIN}")
    L.talk(page)
    page.click("#all-rooms")
    ex = page.locator("#explorer")
    expect(ex).to_be_visible()
    expect(ex.get_by_role("button", name="Close")).to_be_focused()
    expect(page.locator("#ex-q")).not_to_be_focused()
    expect(page.locator("body")).not_to_have_class("kb")
    wait_for(lambda: page.evaluate("(r => [Math.round(r.left), Math.round(innerHeight - r.bottom), Math.round(r.width)])($('explorer').getBoundingClientRect())"),
             equals=[0, 0, 382])
    first = ex.locator(".ex-row").first
    expect(first.locator(".f-title")).to_have_text("Everything")
    expect(first).to_have_attribute("aria-current", "true")
    expect(ex.locator(".ex-row[aria-current]")).to_have_count(1)
    assert L.violations(page) == []
    pick(page, room=W.ROOM)
    expect(page.locator("#talk-name")).to_have_text("Example project")
    expect(project_row(page, room=W.ROOM)).to_have_attribute("aria-current", "true")
    expect(ex.locator(".ex-row[aria-current]")).to_have_count(1)
    assert not errors, errors


def test_the_explorer_finds_filters_pins_and_picks_by_mouse_and_keys(app):
    """The control opens the menu with its field focused and the cursor on
    the picked row: Everything first, then the open projects, the pinned
    ones first, then the ones that wait on the owner; Dormant, Closed and
    Archived filter by the store's status; the words narrow it; groups by
    domain when the projects use more than one. A pin puts a project first
    in its group; a row's options rename it, and the focus is back on the
    control after; the arrows and Enter pick one, which the control and
    the conversation then show; Escape closes it. An archived project
    comes back from its own row's options."""
    from playwright.sync_api import expect
    import webui_stub_server as W

    def setup(stub):
        for name, status, domain in (("Grant renewal", "active", "research"), ("Lab onboarding", "active", "service"),
                                     ("Teaching autumn", "dormant", "teaching"), ("Old survey", "completed", "research"),
                                     ("Hiring round", "closed", "service")) + tuple((f"Field project {i:02d}", "active", "research") for i in range(8)):
            stub.add_room(name, status=status, domain=domain)
    page, stub, errors = app(setup=setup)
    page.wait_for_selector("html[data-placed]", state="attached")
    first_drawn(page)
    page.click("#all-rooms")
    ex = page.locator("#explorer")
    expect(ex).to_be_visible()
    expect(page.locator("#ex-q")).to_be_focused()
    expect(ex.locator(".ex-row .f-title").first).to_have_text("Everything")
    expect(ex.locator(".ex-row").first).to_have_attribute("aria-current", "true")
    expect(ex.locator(".ex-row").first).to_have_attribute("aria-selected", "true")  # the cursor starts on the picked row
    by = ex.locator("#ex-by .chip-f")
    expect(by).to_have_text(["Open11", "Dormant1", "Closed2", "Archived1"])
    expect(ex.locator(".f-head").first).to_have_text("Research")  # grouped: the projects use more than one domain
    page.fill("#ex-q", "lab")
    expect(ex.locator(".ex-row .f-title")).to_have_text(["Lab onboarding"])
    page.fill("#ex-q", "")
    by.filter(has_text="Closed").click()
    expect(ex.locator(".ex-row .f-title")).to_have_text(["Old survey", "Hiring round"])  # by domain: research, then service
    by.filter(has_text="Open").click()
    grant = ex.locator(".ex-row", has_text="Grant renewal")
    grant.get_by_role("button", name="Pin Grant renewal to the top of the list").click()
    wait_for(lambda: stub.room_changes[-1]["pinned"], equals=True)
    expect(grant.locator(".ex-pin")).to_have_attribute("aria-pressed", "true")
    expect(grant.locator(".ex-pin")).to_have_attribute("aria-label", "Unpin Grant renewal")
    expect(ex.locator(".ex-row.room .f-title").first).to_have_text("Grant renewal")  # pinned: first in its group
    page.keyboard.press("Escape")
    expect(ex).to_be_hidden()
    expect(page.locator("#all-rooms")).to_be_focused()
    page.click("#all-rooms")
    page.fill("#ex-q", "field project 05")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    expect(ex).to_be_hidden()
    expect(page.locator("#talk-name")).to_have_text("Field project 05")
    expect(page.locator("#all-rooms")).to_have_class("room")
    page.click("#all-rooms")
    expect(ex.locator(".ex-row[aria-current] .f-title")).to_have_text(["Field project 05"])
    page.fill("#ex-q", "lab onboarding")
    ex.locator(".ex-row", has_text="Lab onboarding").get_by_role("button", name="Lab onboarding: options").click()
    expect(ex).to_be_hidden()
    menu = page.locator("#room-menu")
    menu.get_by_role("button", name="Rename").click()
    page.fill("#room-menu-name", "Lab moving day")
    menu.get_by_role("button", name="Save").click()
    wait_for(lambda: stub.room_changes[-1].get("name"), equals="ea-Lab moving day")
    expect(menu).to_be_hidden()
    expect(page.locator("#all-rooms")).to_be_focused()  # the options replaced the menu: the focus goes back to its control
    page.click("#all-rooms")
    ex.locator("#ex-by .chip-f", has_text="Archived").click()
    old = ex.locator(".ex-row", has_text="old-project")
    old.get_by_role("button", name="old-project: options").click()
    menu.get_by_role("button", name="Bring back").click()
    wait_for(lambda: stub.room_changes[-1], equals={"id": W.OLD, "archived": False})
    assert not errors, errors


def test_the_waiting_counts_of_the_menu_and_the_line_are_one_number(app):
    """What waits on the owner is Home's list, counted one way: a project's
    count and the count outside it add up to the list, the menu's row
    shows the project's count, Everything's row and the line show the
    whole list."""
    import webui_stub_server as W
    page, stub, errors = app(viewport={"width": 1187, "height": 857}, setup=_rooms(4), context={"timezone_id": F.ZONE_NAME},
                             home=F.payload("normal", dm=W.DM, main=W.MAIN), home_src=lambda tz: F.sources("normal", dm=W.DM, main=W.MAIN))
    page.wait_for_selector("html[data-placed]", state="attached")
    first_drawn(page)
    total = len(stub.home["left"])
    assert total > 0
    wait_for(lambda: page.evaluate("S.home && S.home.left.length"), equals=total)
    wait_for(lambda: page.evaluate("rooms().length > 0 && rooms().every((c) => waitingIn(c) + waitingOut(c) === S.home.left.length)"))
    page.evaluate("openExplorer()")
    wait_for(lambda: page.evaluate("""() => EX.rows.length > 1 && EX.rows.every((c) => { const li = c.kind === 'room' ? document.querySelector(`#ex-list .ex-row[data-room="${c.id}"]`)
      : document.querySelector('#ex-list .ex-row:not(.room)'), n = Number(((li || {}).querySelector('.badge') || {}).textContent || '0');
      return Boolean(li) && n === (c.kind === 'room' ? waitingIn(c) : S.home.left.length); })"""))
    page.evaluate("$('explorer').close(); drawPeek()")
    wait_for(lambda: page.evaluate("Number($('today-peek-count').textContent || '0')"), equals=total)
    assert not errors, errors
