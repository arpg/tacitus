"""The top bar holds a few projects and the project explorer holds them
all (docs/webchat.md, Projects are colours; The project explorer), as a
person sees it: at none, one, three, eight and fifty projects and at every
size of the layout grid, the colours fit one line, whole and never
scrolled, the picked one among them; Projects counts the ones left out
and opens the explorer, which finds, filters, pins and picks a project by
mouse or keyboard and holds what More held. With no project there is no
row; with one or two, no explorer. Made-up data only.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import home_fixtures as F  # noqa: E402
import webui_layout as L  # noqa: E402
from webui_browser import FAKE_VIEWPORT, app, browser, first_drawn, settled, stub_factory, wait_for  # noqa: E402,F401

# Whether every colour on the bar shows whole inside its row, and how many there are.
FITS = """() => { const row = document.getElementById('channel-list'), r = row.getBoundingClientRect();
  const chips = [...row.querySelectorAll('.chip')].map((c) => c.getBoundingClientRect());
  return { n: chips.length, whole: chips.every((c) => c.left >= r.left - 0.5 && c.right <= r.right + 0.5),
           scrolls: row.scrollWidth > row.clientWidth + 1, shown: getComputedStyle(document.getElementById('chips')).display !== 'none',
           more: !document.getElementById('all-rooms').hidden, label: document.getElementById('all-rooms').getAttribute('aria-label'),
           on: (row.querySelector('.chip.on') || { dataset: {} }).dataset.room || '' }; }"""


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
def test_the_bar_fits_any_number_of_projects_at_every_size(app, count, touch):
    """At every size: the colours show whole on one line and never scroll;
    the picked project is among them; Projects shows from three projects
    with the count of the ones left out; no row at all with none. The
    layout rules hold on Home and with a project picked."""
    from playwright.sync_api import expect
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
            fit = wait_for(lambda: page.evaluate(FITS))
            tag = f"{w}x{h} {where}"
            if count == 0:
                if fit["shown"]:
                    found.append(f"{tag}: a row of colours with no project")
                continue
            if not fit["whole"] or fit["scrolls"]:
                found.append(f"{tag}: a colour cut or the row scrolls ({fit})")
            if where != "#/home" and fit["on"] != last_room:
                found.append(f"{tag}: the picked project is not on the bar")
            if count < 3 and fit["more"]:
                found.append(f"{tag}: Projects shows with {count} project(s)")
            if count >= 3:
                left = count - (fit["n"] - 1)
                want = f"Projects: {left} more not shown" if left else "Projects"
                if fit["label"] != want:
                    found.append(f"{tag}: Projects says {fit['label']!r}, not {want!r}")
            found += [f"{tag}: {v}" for v in L.violations(page)]
    assert not found, "\n  ".join(found)
    assert not errors, errors


@pytest.mark.parametrize("size", [(669, 380, 0), (669, 380, 220), (867, 587, 0)], ids=L.size_id)
def test_the_bar_on_one_line_holds_the_picked_project_in_a_wide_font(app, monkeypatch, size):
    """A phone on its side has the whole bar on one line. In a font wider
    than this machine's, with 29 projects, the light, Today and the picked
    chip are whole, and the chip has room for a word of its name."""
    monkeypatch.setenv("WEBUI_FONT", "DejaVu Sans")
    page, stub, errors = L.open_app(app, size)
    L.go(page, "#/" + L.room_of(stub, "Project 01"))
    assert L.violations(page) == []
    wait_for(lambda: page.evaluate("document.querySelector('#channel-list .chip.on .c-name').clientWidth >= 40"))
    assert not errors, errors


def test_the_explorer_finds_filters_pins_and_picks_by_mouse_and_keys(app):
    """Projects opens the explorer with its field focused: Open projects
    by default, the ones that wait on the owner first; Dormant, Closed and
    Archived filter by the store's status; the words narrow it; groups by
    domain when the projects use more than one. A pin keeps a project on
    the bar; a row's menu renames it; the arrows and Enter pick one, which
    the bar and the conversation then show; Escape closes it. An archived
    project comes back from its own row's menu."""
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
    grant.get_by_role("button", name="Pin Grant renewal to the top bar").click()
    wait_for(lambda: stub.room_changes[-1]["pinned"], equals=True)
    expect(grant.locator(".ex-pin")).to_have_attribute("aria-pressed", "true")
    page.keyboard.press("Escape")
    expect(ex).to_be_hidden()
    expect(page.locator("#all-rooms")).to_be_focused()
    expect(page.locator("#channel-list .chip.room", has_text="Grant renewal")).to_be_visible()  # pinned: on the bar
    page.click("#all-rooms")
    page.fill("#ex-q", "field project 05")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    expect(ex).to_be_hidden()
    expect(page.locator("#talk-name")).to_have_text("Field project 05")
    expect(page.locator("#channel-list .chip.on")).to_have_text("Field project 05")
    page.click("#all-rooms")
    page.fill("#ex-q", "lab onboarding")
    ex.locator(".ex-row", has_text="Lab onboarding").get_by_role("button", name="Lab onboarding: options").click()
    expect(ex).to_be_hidden()
    menu = page.locator("#room-menu")
    menu.get_by_role("button", name="Rename").click()
    page.fill("#room-menu-name", "Lab moving day")
    menu.get_by_role("button", name="Save").click()
    wait_for(lambda: stub.room_changes[-1].get("name"), equals="ea-Lab moving day")
    page.click("#all-rooms")
    ex.locator("#ex-by .chip-f", has_text="Archived").click()
    old = ex.locator(".ex-row", has_text="old-project")
    old.get_by_role("button", name="old-project: options").click()
    menu.get_by_role("button", name="Bring back").click()
    wait_for(lambda: stub.room_changes[-1], equals={"id": W.OLD, "archived": False})
    assert not errors, errors


def test_the_waiting_counts_of_the_bar_the_explorer_and_the_handle_are_one_number(app):
    """What waits on the owner is Home's list, counted one way: a project's
    count and the count outside it add up to the list, the explorer row
    shows the project's count, and the handle shows the whole list."""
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
    wait_for(lambda: page.evaluate("""() => EX.rows.length > 0 && EX.rows.every((c) => { const li = [...document.querySelectorAll('#ex-list .f-row')]
      .find((x) => x.querySelector('.f-title').textContent === channelName(c)), m = /(\\d+) waiting/.exec(((li || {}).querySelector('.f-detail') || {}).textContent || '');
      return Boolean(li) && (m ? Number(m[1]) : 0) === waitingIn(c); })"""))
    page.evaluate("$('explorer').close(); drawPeek()")
    wait_for(lambda: page.evaluate("Number($('today-peek-count').textContent || '0')"), equals=total)
    assert not errors, errors
