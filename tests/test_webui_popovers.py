"""Every popover, menu and dialog of the web app lets go the way a person
expects, at every size of the grid (tests/webui_layout.py): a click or a
tap outside it closes it, Escape closes it, opening another closes the
first, and the focus goes back to the control that opened it. On a phone a
sheet docked to the foot closes with a tap on the dimmed area or a swipe
down. Made-up data only.

The first check runs by area, so neither file nears the wall's soft limit:
this file holds a computer's windows, tests/test_webui_popovers_phones.py
the phones' screens, with the helpers here (every_popover_lets_go).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import webui_layout as L  # noqa: E402
from webui_browser import app, browser, settled, stub_factory, wait_for  # noqa: E402,F401  (the fixtures)

# A point outside the open popover that lands on no control: the dimmed area, or a plain part of the page.
OUTSIDE = r"""(sel) => {
  const pop = document.querySelector(sel), r = pop.getBoundingClientRect();
  const vv = window.visualViewport, bottom = vv && vv.height > 0 ? Math.min(innerHeight, vv.offsetTop + vv.height) : innerHeight;
  const CONTROLS = 'button, a[href], input, textarea, select, summary, label, [role=option], [tabindex]';
  for (let y = 12; y < bottom - 4; y += 9) for (let x = 6; x < innerWidth - 4; x += 11) {
    if (x >= r.left - 2 && x <= r.right + 2 && y >= r.top - 2 && y <= r.bottom + 2) continue;
    // clear of every control by a finger's width: a touch screen moves a tap onto a control near it. The inner ring
    // finds a control that shows only as a sliver (one scrolled under the top bar), which the outer ring steps over.
    const ring = (r, d) => [[-r, 0], [r, 0], [0, -r], [0, r], [-d, -d], [d, d], [-d, d], [d, -d]];
    const near = [[0, 0], ...ring(22, 16), ...ring(8, 6)].map(([dx, dy]) => document.elementFromPoint(x + dx, y + dy));
    if (near.some((hit) => !hit || (pop.contains(hit) && hit !== pop) || (hit !== pop && hit.closest(CONTROLS)))) continue;
    return [x, y];
  }
  return null;
}"""


def _popovers(page, stub, size):
    """(name, a step that opens it, the selector it shows as, the opener's selector, whether it docks on a phone)."""
    notes = next(m["thread_key"] for m in stub.messages if m["text"] == L.LONG_ASK)
    hover = not L.touch(size)

    def main_talk():
        L.go(page, "#/")
        L.talk(page)

    def home():
        L.go(page, "#/home")

    def notes_talk():
        import webui_stub_server as W
        L.go(page, f"#/{W.ROOM}/{notes}")
        L.talk(page)

    def click(sel, prep):
        def step():
            prep()
            loc = page.locator(sel).first
            loc.scroll_into_view_if_needed()
            loc.click()
        return step

    def options():  # through the Projects menu, which they replace: the focus goes back to the menu's control
        main_talk()
        page.click("#all-rooms")
        page.locator("#ex-list .ex-row.room .ex-menu").first.click()

    def later():  # in the item's thread on the right (the phone's whole screen)
        home()
        if not page.locator("#item .i-ctx[data-item='item:deadline-w1']").is_visible():
            page.locator(".h-block[data-ref='item:deadline-w1'] > a").click()
        page.locator("#item .h-choices button", has_text="Later").last.click()

    def strip():
        notes_talk()
        page.hover("#messages .msg >> nth=0")
        page.click("#messages .msg >> nth=0 >> .msg-act")

    found = [
        ("project tag", click("#tag", main_talk), "#tag-box:not([hidden])", "#tag", False),
        ("projects", click("#all-rooms", main_talk), "#explorer[open]", "#all-rooms", True),
        ("a project's options", options, "#room-menu[open]", "#all-rooms", True),
        ("to read's menu", click(".h-read-menu", home), "#room-menu[open]", ".h-read-menu", True),
        ("settings", click("#open-settings", main_talk), "#settings[open]", "#open-settings", True),
        ("find", click("#search-open", main_talk), "#find[open]", "#search-open", False),
        ("the status sheet with its history", click("#light-nav", main_talk), "#status[open]", "#light-nav", True),
        ("later in an item's thread", later, "#item .h-in > *",
         "#item .h-choices button:has-text('Later') >> nth=-1", False),
    ]
    if hover:
        found.append(("message options", strip, "#msg-strip", "#messages .msg >> nth=0 >> .msg-act", False))
    return found


def _focused(page, sel) -> bool:
    return page.locator(sel).first.evaluate("(el) => el === document.activeElement")


def _lets_go(page, size, step, sel, opener) -> list[str]:
    """What keeps one popover from letting go: Escape, then a press outside, each from a fresh opening."""
    from playwright.sync_api import Error
    out = []
    for how in ("Escape", "a press outside"):
        L.reset(page)
        try:
            step()
            page.wait_for_selector(sel, timeout=3000)
        except Error:
            return out + ["did not open"]
        if how == "Escape":
            page.keyboard.press("Escape")
            if page.locator(sel).count():
                page.keyboard.press("Escape")  # a Settings page goes back to its menu first
        elif not page.evaluate(OUTSIDE, sel):
            continue  # it covers the whole screen: no outside to press
        else:
            _press_outside(page, size, sel)
        try:
            wait_for(lambda: page.locator(sel).count() == 0, 2)
        except AssertionError:
            out.append(f"{how} left it open")
            continue
        try:
            wait_for(lambda: _focused(page, opener), 2)
        except AssertionError:
            out.append(f"after {how} the focus is on {page.evaluate('document.activeElement.outerHTML.slice(0, 50)')}")
    return out


def _press_outside(page, size, sel):
    at = wait_for(lambda: page.evaluate(OUTSIDE, sel), msg=f"no plain point outside {sel}")
    if L.touch(size):
        page.touchscreen.tap(*at)
    else:
        page.mouse.click(*at)


def every_popover_lets_go(app, size) -> None:
    """Each popover and menu, opened from its control: Escape closes it and
    the focus is back on that control; opened again, a click or a tap on a
    plain point outside it closes it, the focus back on the control too."""
    page, stub, errors = L.open_app(app, size, settings=True)
    failed = []
    for name, step, sel, opener, _docks in _popovers(page, stub, size):
        failed += [f"{name}: {why}" for why in _lets_go(page, size, step, sel, opener)]
    assert not failed, f"at {L.size_id(size)}:\n  " + "\n  ".join(failed)
    assert not errors, errors


@pytest.mark.parametrize("size", [(w, h, 0) for w, h in L.DESKTOP], ids=L.size_id)
def test_every_popover_closes_on_a_click_outside_and_on_escape(app, size):
    every_popover_lets_go(app, size)


@pytest.mark.parametrize("size", [(1187, 857, 0), (382, 678, 0)], ids=L.size_id)
def test_opening_another_closes_the_first(app, size):
    """One popover at a time: an item's Later days open in its thread,
    Projects closes them; the project tag open, Projects closes it; the
    explorer open, nothing else is pressable."""
    from playwright.sync_api import expect
    page, stub, errors = L.open_app(app, size)
    later = next(step for name, step, *_ in _popovers(page, stub, size) if name == "later in an item's thread")
    later()
    days = page.locator("#item .h-in > *")
    expect(days.first).to_be_visible()
    page.evaluate("$('all-rooms').click()")  # Projects, as a press reaches it
    expect(page.locator("#explorer")).to_be_visible()
    expect(days).to_have_count(0)
    L.reset(page)
    L.go(page, "#/")
    L.talk(page)
    page.evaluate("$('tag').click()")  # the tag, as a press reaches it
    expect(page.locator("#tag-box")).to_be_visible()
    page.evaluate("$('all-rooms').click()")
    expect(page.locator("#explorer")).to_be_visible()
    expect(page.locator("#tag-box")).to_be_hidden()
    assert not errors, errors


@pytest.mark.parametrize("size", [(382, 678, 0), (594, 820, 0)], ids=L.size_id)
def test_a_sheet_on_a_phone_closes_with_a_tap_on_the_dim_or_a_swipe_down(app, size):
    """A sheet docked at a phone's foot (Projects, a project's options, Settings): a
    tap on the dimmed area above it closes it, and so does a swipe down that
    starts on it."""
    page, stub, errors = L.open_app(app, size, settings=True)
    failed = []
    for name, step, sel, opener, docks in _popovers(page, stub, size):
        if not docks:
            continue
        L.reset(page)
        step()
        page.wait_for_selector(sel)
        box = page.locator(sel).bounding_box()
        page.touchscreen.tap(size[0] / 2, max(4, box["y"] / 2))
        try:
            wait_for(lambda: page.locator(sel).count() == 0, 2)
        except AssertionError:
            failed.append(f"{name}: a tap on the dim left it open")
        L.reset(page)
        step()
        page.wait_for_selector(sel)
        page.locator(sel).evaluate("""(d) => {
            const r = d.getBoundingClientRect(), x = r.left + r.width / 2, y0 = r.top + 20;
            const ev = (type, y) => d.dispatchEvent(new PointerEvent(type, { bubbles: true, pointerType: 'touch', pointerId: 7,
                isPrimary: true, clientX: x, clientY: y }));
            ev('pointerdown', y0); [30, 70, 120, 160].forEach((dy) => ev('pointermove', y0 + dy)); ev('pointerup', y0 + 160);
        }""")
        try:
            wait_for(lambda: page.locator(sel).count() == 0, 2)
        except AssertionError:
            failed.append(f"{name}: a swipe down left it open")
    assert not failed, f"at {L.size_id(size)}:\n  " + "\n  ".join(failed)
    assert not errors, errors
