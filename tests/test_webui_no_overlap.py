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
        home()
        page.hover("#channel-list .chip.room >> nth=0")

    def main_talk():
        L.go(page, "#/home")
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
        home()
        page.click("#all-rooms")
        page.wait_for_selector("#explorer[open] .ex-row")

    def more_found():
        more()
        page.fill("#ex-q", "project 1")
        page.wait_for_selector("#explorer[open] .ex-row")

    def colour():
        home()
        page.locator("#channel-list .chip.room >> nth=0").click(button="right")
        page.wait_for_selector("#room-menu[open] .swatches")

    def to_read():
        home()
        page.click(".h-read-menu")
        page.wait_for_selector("#room-menu[open]")

    def settings(sub=None):
        def step():
            home()
            page.click("#open-settings")
            page.wait_for_selector("#settings[open]")
            if sub:
                page.click(f"#go-{sub}")
                page.wait_for_selector(f"#settings[data-page='{sub}']")
        return step

    def find():
        home()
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
                ("the project explorer", keyed(more, "#ex-q"))]
    states = [("home", home), ("conversation", main_talk), ("long title", long_title),
              ("long project", project_long), ("a project's threads", project), ("long reply halfway", notes_half),
              ("a project's thread from everything", from_everything), ("active now, narrowed", active_now),
              ("search in a conversation", search), ("project tag", tag),
              ("the project explorer", more), ("the explorer, searched", more_found), ("a colour's menu", colour), ("to read's menu", to_read),
              ("settings", settings()), ("settings: notifications", settings("notify")),
              ("settings: home", settings("home")), ("settings: models", settings("routing")),
              ("settings: transcripts", settings("transcripts")), ("find", find)]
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


# An item opened on Home, of each kind a person meets with one list on: a
# drafted reply that waits for Send (its card in the item), a meeting that
# waits for Create, a reply owed (its mail and its note box), a decision,
# a to-do, a close proposal and a letter.
ITEM_KINDS = {"send": "reply:response-r1", "meeting": "request:w42", "reply": "reply:response-r2",
              "decision": "reply:response-r2", "to-do": "item:deadline-w1", "looks done": "proposal:task-s2",
              "letter": "letter:lc-made-up-1"}
SEND_VALUE = {"conversation_id": "conv-r1", "draft_id": "d-made-up"}
ITEM_MAIL = {"conv-r1": [{"id": "m-1", "from": {"name": "Sam Rivera", "address": "sam.rivera@example.org"},
                          "sent": "2026-11-20T15:00:00Z", "subject": "Seminar date",
                          "text": "Could you give the seminar in March?\nAny Thursday works for us."}],
             "conv-r2": [{"id": "m-2", "from": {"name": "Alex Kim", "address": "alex.kim@example.org"},
                          "sent": "2026-11-18T15:00:00Z", "subject": "Data access form",
                          "text": "Please sign the form and send it back."}]}


def _item_sources(held, kind):
    """One list's afternoon for `kind`: the edge data's long project name on
    its requests, and for a drafted reply the Send card the stub holds (held)
    in response-r1's place."""
    import home_fixtures as F
    import webui_stub_server as W

    def src(tz=""):
        got = F.sources("normal", dm=W.DM, main=W.MAIN)
        got.one_list = True
        got.rows["task-s2"]["close_proposal"] = {"why": "The slides went out on Friday", "first_at": "2026-11-20T10:00:00Z"}
        if kind == "decision":
            got.replies[1]["queued"] = {"outcome": "decision", "note": "Do you sign it as the lab's lead?",
                                        "choices": ["Yes, I can sign it", "No, ask the lab manager"]}
        if held.get("card"):
            got.requests = {"waiting": [held["card"]] + got.requests["waiting"][1:], "done": []}
        for r in got.requests["waiting"]:
            r["project"] = L.LONG_PROJECT
        return got
    return src


def _with_items(held, kind):
    def setup(stub):
        from test_webui_case_briefing import a_case
        from webui_browser import _request, card_block
        stub.letters = [a_case()]
        stub.mails = ITEM_MAIL
        stub.deeper_stored, stub.deeper_delay = True, None
        if kind == "send":
            send = _request(stub, "Confirm send", fields=[{"label": "To", "value": "sam.rivera@example.org"},
                                                          {"label": "Subject", "value": "Re: Seminar date"}],
                            body="Hi Sam,\n\nThursday March 12 works.\n\nBest", actions=[
                                {"id": "approve_send", "label": ":outbox_tray: Send", "value": SEND_VALUE, "style": "primary"},
                                {"id": "edit_draft", "label": ":pencil2: Edit", "value": SEND_VALUE, "style": ""},
                                {"id": "cancel_send", "label": "Not needed", "value": SEND_VALUE, "style": "danger"}])
            held["card"] = card_block(stub, send).get("req")
        stub.home = stub.real_payload()
    return setup


@pytest.mark.parametrize("size", L.SIZES, ids=L.size_id)
def test_an_opened_item_of_each_kind_collides_with_nothing(app, size):
    """Each kind of item opened on Home at this size (with the keyboard up,
    the box of a reply owed): no break of RULES with its head in view and
    scrolled halfway through it, where Give a file and the bar at Home's
    foot met it before."""
    from playwright.sync_api import expect
    w, _h, kb = size
    found = []
    for kind, ref in ([("reply", "reply:response-r2")] if kb else ITEM_KINDS.items()):
        held: dict = {}
        page, stub, errors = L.open_app(app, size, one_list=True, home_src=_item_sources(held, kind),
                                        setup=_with_items(held, kind))
        block = page.locator(f".h-block[data-ref='{ref}']")
        block.locator("> button").scroll_into_view_if_needed()
        block.locator("> button").click()
        expect(block.locator("[data-part='brief'] .h-quiet")).to_have_count(0)
        if kind in ("send", "meeting"):
            expect(block.locator("[data-part='req'] .card")).to_be_visible()  # its card, in the item
        found += [f"[{kind}, opened] {v}" for v in L.violations(page)]
        page.evaluate("""(r) => { const b = document.querySelector(`.h-block[data-ref="${r}"]`), s = $('thread-list');
            s.scrollTop += b.getBoundingClientRect().top - s.getBoundingClientRect().top + b.offsetHeight / 2 - s.clientHeight / 2; }""", ref)
        found += [f"[{kind}, halfway] {v}" for v in L.violations(page)]
        if kb:
            L.keyboard_up(page, size, f".h-block[data-ref='{ref}'] [data-part='tell'] textarea")
            found += [f"[{kind}, its box with the keyboard up] {v}" for v in L.violations(page)]
        found += [f"[{kind}] page error: {e}" for e in errors]
        page.context.close()
    assert not found, f"{len(found)} breaks at {L.size_id(size)}:\n  " + "\n  ".join(found)
