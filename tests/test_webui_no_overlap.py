"""Nothing on the web app's screen collides, as a class (tests/webui_layout.py,
RULES): at every size of the grid (a computer's windows, the phones'
screens, the keyboard up) and in every state a person reaches (Home,
Everything's list and Active now narrowed, a project's thread opened from
Everything, a project picked, its threads and one open, each popover, menu and dialog
open, a long title, a long project name, thirty projects, a long reply
scrolled halfway, a card that waits on its thread's row), no two
controls share pixels, no control is cut where it cannot scroll into view,
nothing scrolls through a header, each popover has an edge and keeps its
parts apart, and the one picked colour at the top looks picked and is in
view. Made-up data only.

The browser fixtures and the helpers more than one file uses are in
tests/webui_browser.py; the rules and the grid in tests/webui_layout.py.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import webui_layout as L  # noqa: E402
from webui_browser import app, browser, echoed, settled, stub_factory, wait_for  # noqa: E402,F401  (the fixtures)


def _states(page, stub, size):
    """(name, a step that reaches it) for each state the size can show."""
    import webui_stub_server as W
    w, h, kb = size
    long_room = L.room_of(stub, L.LONG_PROJECT)
    long_topic = next(m["thread_key"] for m in stub.messages if m["text"] == L.LONG_TITLE)
    notes = next(m["thread_key"] for m in stub.messages if m["text"] == L.LONG_ASK)
    wide, hover = w >= 900 and not L.touch(size), not L.touch(size)

    def home():
        L.go(page, "#/home")

    def hovered():
        main_talk()
        page.hover("#channel-list .chip.room >> nth=0")

    def main_talk():
        L.go(page, f"#/{W.MAIN}")
        L.talk(page)

    def long_title():
        L.go(page, f"#/{W.MAIN}/{long_topic}")
        L.talk(page)

    def project_long():
        L.go(page, f"#/{long_room}")
        L.talk(page)

    def notes_half():
        L.go(page, f"#/{W.ROOM}/{notes}")
        L.talk(page)
        page.wait_for_selector("#messages .msg >> nth=1")
        page.evaluate("(b => { b.scrollTop = (b.scrollHeight - b.clientHeight) / 2; })($('messages'))")

    def project():
        L.go(page, f"#/{W.ROOM}")
        L.talk(page)
        page.wait_for_selector("#messages .trow")

    long_woke = next(m["thread_key"] for m in stub.messages if m["text"] == L.LONG_ASK + " for the long project")

    def from_everything():
        L.go(page, "#/home")
        L.go(page, f"#/{long_room}/{long_woke}")
        L.talk(page)
        page.wait_for_selector("#thread-proj:not([hidden])")

    def active_now():  # where the screen shows it (not under 480px tall)
        main_talk()
        if page.evaluate("Boolean($('act-all')) && getComputedStyle($('active')).display !== 'none'"):
            page.click("#act-all")
            page.wait_for_selector("#act-all[aria-pressed='true']")

    def search():
        project()
        page.click("#talk-find")
        page.fill("#talk-q", "week 1")
        page.wait_for_selector("#messages .trow")

    def tag():
        main_talk()
        page.click("#tag")
        page.wait_for_selector("#tag-box .sheet-item")

    def more():
        main_talk()
        page.click("#all-rooms")
        page.wait_for_selector("#explorer[open] .ex-row")

    def more_found():
        more()
        page.fill("#ex-q", "project 1")
        page.wait_for_selector("#explorer[open] .ex-row")

    def colour():
        main_talk()
        page.locator("#channel-list .chip.room >> nth=0").click(button="right")
        page.wait_for_selector("#room-menu[open] .swatches")

    def to_read():
        home()
        page.click(".h-read-menu")  # on its folded line, under the action list
        page.wait_for_selector("#room-menu[open]")

    def item():  # an item's thread on the right (on a phone, the whole screen)
        L.go(page, "#/item/reply%3Aresponse-r2")
        page.wait_for_selector("#item .i-ctx[data-item='reply:response-r2'] [data-part='brief'] p")

    def item_half():
        item()
        page.evaluate("(b => { b.scrollTop = (b.scrollHeight - b.clientHeight) / 2; })($('item-body'))")

    def folds_open():  # every part under the list unfolded
        home()
        page.evaluate("document.querySelectorAll('.h-page details.h-card').forEach((d) => { d.open = true; })")

    def settings(sub=None):
        def step():
            main_talk()
            page.click("#open-settings")
            page.wait_for_selector("#settings[open]")
            if sub:
                page.click(f"#go-{sub}")
                page.wait_for_selector(f"#settings[data-page='{sub}']")
        return step

    def find():
        main_talk()
        page.click("#search-open")
        page.fill("#find-q", "project")
        page.wait_for_selector("#find-list .f-row")

    def offer():
        main_talk()
        page.fill("#text", "Where does the example project stand?")
        page.press("#text", "Enter")
        m = wait_for(lambda: next(x for x in stub.messages if x["text"] == "Where does the example project stand?"))
        L.go(page, f"#/{W.MAIN}/{m['thread_key']}")
        echoed(page, stub, "Where does the example project stand?")
        page.wait_for_selector("#messages .suggest")

    def strip():
        notes_half()
        page.hover("#messages .msg >> nth=0")
        page.click("#messages .msg >> nth=0 >> .msg-act")
        page.wait_for_selector("#msg-strip")

    def keyed(step, field="#text"):
        def go():
            step()
            L.keyboard_up(page, size, field)
        return go

    if kb:
        return [("conversation", keyed(main_talk)), ("a project's thread from everything", keyed(from_everything)),
                ("long title", keyed(long_title)),
                ("long project", keyed(project_long)), ("a project's threads", keyed(project)),
                ("long reply halfway", keyed(notes_half)), ("project tag", keyed(tag)),
                ("the project explorer", keyed(more, "#ex-q")), ("an item's thread", keyed(item, "#item-text"))]
    states = [("home", home), ("conversation", main_talk), ("long title", long_title),
              ("long project", project_long), ("a project's threads", project), ("long reply halfway", notes_half),
              ("a project's thread from everything", from_everything), ("active now, narrowed", active_now),
              ("search in a conversation", search), ("project tag", tag),
              ("the project explorer", more), ("the explorer, searched", more_found), ("a colour's menu", colour), ("to read's menu", to_read),
              ("settings", settings()), ("settings: notifications", settings("notify")),
              ("settings: home", settings("home")), ("settings: models", settings("routing")),
              ("settings: transcripts", settings("transcripts")), ("find", find),
              ("an item's thread", item), ("an item's thread halfway", item_half), ("the parts under the list unfolded", folds_open)]
    if hover:
        states += [("a colour hovered", hovered), ("message options", strip)]
    states.append(("the move offer", offer))  # last: its topic becomes the newest
    return states


@pytest.mark.parametrize("size", L.SIZES, ids=L.size_id)
def test_nothing_collides_in_any_state(app, size):
    """At this size, every state the app reaches keeps RULES: a list of
    every break, by state, when any."""
    page, stub, errors = L.open_app(app, size, settings=True, push=True,
                                    transcripts={"folders": [{"path": "~/Documents/Zoom", "problem": ""}], "auto_import": False})
    found = []
    for name, step in _states(page, stub, size):
        L.reset(page)
        if size[2]:
            page.set_viewport_size({"width": size[0], "height": size[1]})
            page.evaluate(f"document.activeElement.blur(); __vv.height = {size[1]}; __vv.dispatchEvent(new Event('resize'))")
        step()
        found += [f"[{name}] {v}" for v in L.violations(page)]
    assert not found, f"{len(found)} breaks at {L.size_id(size)}:\n  " + "\n  ".join(found)
    assert not errors, errors


@pytest.mark.parametrize("scheme", ["dark"])
def test_nothing_collides_in_the_dark(app, scheme):
    """The owner's computer window in dark mode: the edges and the picked
    colour hold there too (their contrast is the dark scheme's)."""
    size = (1187, 857, 0)
    page, stub, errors = L.open_app(app, size, scheme=scheme)
    found = []
    for name, step in [(n, s) for n, s in _states(page, stub, size)
                       if n in ("home", "conversation", "project tag", "the project explorer", "long reply halfway")]:
        L.reset(page)
        step()
        found += [f"[{name}] {v}" for v in L.violations(page)]
    assert not found, "\n  ".join(found)
    assert not errors, errors

