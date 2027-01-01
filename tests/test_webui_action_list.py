"""Home at the left is an action list; an item opens in its own thread on
the right (docs/webchat.md, The action list and the item's thread), as the
owner described it: a tap on a row opens the item's thread beside Home (the
whole screen on a phone), a note runs there visibly, the row shows Working,
the draft's card comes in the thread, and a Send there takes the row off the
list at once. A row a send moved on but left open says so. Back, Escape,
the browser's Back and a link to an item work.

The bot's own code answers (tests/webui_stub_server.py, `home_src`,
`one_list`): Home and the items are home_screen's and home_items' on the
made-up sources of tests/home_fixtures.py. Made-up data only."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import home_fixtures as F  # noqa: E402
import webui_layout as L  # noqa: E402
import webui_stub_server as W  # noqa: E402
from webui_browser import (  # noqa: E402,F401  (the fixtures)
    FAKE_VIEWPORT, SIDEWAYS, app, browser, open_item, open_today, settled, stub_factory, wait_for,
)

SIZES = [(1187, 857), (382, 678)]
SIZE_IDS = ["1187x857", "382x678"]
REF = "reply:response-r1"
VALUE = {"conversation_id": "conv-r1", "draft_id": "d-made-up"}
SEND = {"kind": "send", "title": ":lock: *Confirm send*", "fields": [{"label": "To", "value": "sam.rivera@example.org"}],
        "lines": [], "body": "Hi Sam,\n\nThursday March 12 works.\n\nBest", "quoted": "",
        "actions": [{"id": "approve_send", "label": ":outbox_tray: Send", "value": VALUE, "style": "primary", "word": "send"},
                    {"id": "cancel_send", "label": "Not needed", "value": VALUE, "style": "danger", "word": "cancel"}],
        "select": None, "block_id": "", "footer": "", "fallback_text": "Send", "thread_ts": "", "ea_channel": W.MAIN,
        "content_fingerprint": "", "no_default": False}


def sources(state: dict):
    """One list's afternoon; `closed` rows a send closed, `sent` the drafts
    the bot sent lately (Hooks.sent), `due` a due day on response-r2's row."""
    def src(tz=""):
        got = F.sources("normal", dm=W.DM, main=W.MAIN)
        got.one_list = True
        for lid in state.get("closed", ()):
            got.replies = [r for r in got.replies if r["id"] != lid]
            got.rows.pop(lid, None)
            got.open_ids.discard(lid)
        got.sent = list(state.get("sent") or [])
        return got
    return src


def list_app(app, size, state=None, **kw):
    from playwright.sync_api import expect
    w, h = size
    touch = w < 900
    state = state if state is not None else {}

    def setup(stub):
        stub.deeper_stored, stub.deeper_delay = True, None
        stub.home = stub.real_payload()
    page, stub, errors = app(viewport={"width": w, "height": h}, home_src=sources(state), one_list=True, setup=setup,
                             context={"timezone_id": F.ZONE_NAME, **(L.TOUCH if touch else {})},
                             init=FAKE_VIEWPORT if touch else None, **kw)
    page.wait_for_selector("html[data-placed]", state="attached")
    if touch:
        page.evaluate(f"__vv.width = {w}; __vv.height = {h}; dispatchEvent(new Event('resize'))")
    expect(page.locator("#live.on")).to_be_attached()
    if touch:
        expect(page.locator("#composer")).to_be_visible()
        expect(page.locator("#today-tray")).to_be_hidden()
        open_today(page)
    expect(page.locator(f".h-block[data-ref='{REF}']")).to_be_visible()
    settled(page)
    return page, stub, errors, state


def row_of(page, ref=REF):
    return page.locator(f".h-block[data-ref='{ref}']")


@pytest.mark.parametrize("size", SIZES, ids=SIZE_IDS)
def test_the_list_comes_first_and_a_row_opens_its_thread_in_chat(app, size):
    """Today starts with its one list and opens the selected item in chat."""
    from playwright.sync_api import expect
    page, stub, errors, _ = list_app(app, size)
    top = lambda sel: page.locator(sel).first.bounding_box()["y"]  # noqa: E731
    wait_for(lambda: top("#today-head") < top(".h-list") < top(".h-side"))
    for part in (".h-done", ".h-cal"):
        wait_for(lambda: page.locator(part).evaluate("(d) => d.tagName === 'DETAILS' && !d.open"), msg=part)  # a line each
    expect(page.locator(".h-since, .h-question, .h-tally, .h-next")).to_have_count(0)
    row = row_of(page)
    expect(row.locator(".h-title")).to_have_text("Seminar date")
    expect(row.locator(".h-reason")).to_have_text("Waiting 2 days")                # why it sits where it does
    wait_for(lambda: row.bounding_box()["height"] < 64)                            # one or two lines
    expect(row.locator(".h-body")).to_have_count(0)                   # a row never opens in place
    pane = open_item(page, REF)
    expect(row.locator("> a")).to_have_attribute("aria-current", "true")
    expect(page.locator("#item-title")).to_have_text("Seminar date")
    expect(page.locator("#item-meta .h-label")).to_have_text("Reply owed")
    expect(page.locator("#item-text")).to_have_attribute("placeholder", "Tell Tacitus what to do with this")
    expect(pane.locator("[data-part='brief']")).to_contain_text("Pick a date in March for the seminar.")
    wait_for(lambda: page.evaluate("location.hash"), equals="#/item/reply%3Aresponse-r1")
    if size[0] < 900:   # the whole screen, its way back at the top
        expect(page.locator("#threads")).to_be_hidden()
        wait_for(lambda: page.locator("#item").bounding_box()["width"], equals=size[0])
    else:               # beside the list, which stays in view
        expect(row).to_be_visible()
        wait_for(lambda: (item := pane.bounding_box())["x"] + item["width"] <= page.locator("#threads").bounding_box()["x"] + 1)
    wait_for(lambda: page.evaluate(SIDEWAYS)[0], equals=0)
    wait_for(lambda: (stub.acts, stub.note_presses), equals=([], []))  # opening starts nothing
    found = L.violations(page)
    assert not found, found
    assert not errors, errors


def test_phone_today_returns_to_the_row_and_preserves_the_chat_draft(app):
    from playwright.sync_api import expect
    page, stub, errors, _ = list_app(app, SIZES[1])
    tray, draft = page.locator("#today-tray"), page.locator("#text")
    page.get_by_role("button", name="Close Today").click()
    expect(tray).to_be_hidden()
    draft.fill("An unsent chat draft")
    open_today(page)
    scroller = page.locator("#thread-list")
    scroller.evaluate("(el) => { el.scrollTop = 45; }")
    row_of(page).scroll_into_view_if_needed()
    wait_for(lambda: scroller.evaluate("(el) => el.scrollTop") > 0)
    before = scroller.evaluate("(el) => el.scrollTop")
    open_item(page, REF)
    expect(tray).to_be_hidden()
    page.locator("#item-back").click()
    expect(tray).to_be_visible()
    wait_for(lambda: scroller.evaluate("(el) => el.scrollTop"), equals=before)
    page.keyboard.press("Escape")
    expect(tray).to_be_hidden()
    expect(draft).to_have_value("An unsent chat draft")
    expect(page.locator("#today-peek")).to_have_attribute("aria-expanded", "false")
    assert not errors, errors


@pytest.mark.parametrize("size", SIZES, ids=SIZE_IDS)
def test_a_note_runs_in_the_items_thread_the_row_shows_working_and_a_send_there_takes_it_off(app, size):
    """The owner's case, end to end: a note typed in the item's thread is his
    message there; the row and the thread say Working; the turn's answer and
    its Send card come in the thread; Send there leaves the row as its line
    at once, and once the send closed the row the thread says it is off the
    list and offers the next item."""
    from playwright.sync_api import expect
    page, stub, errors, state = list_app(app, size)
    pane = open_item(page, REF)
    page.fill("#item-text", "Say Thursday March 12 works.")
    page.click("#item-send")
    wait_for(lambda: [w for _i, w in stub.note_presses], equals=["Say Thursday March 12 works."])
    expect(pane.locator("#item-body .msg").last).to_contain_text("Say Thursday March 12 works.")
    expect(pane.locator(".i-busy")).to_have_text("Tacitus is working on it.")
    expect(page.locator("#item-meta .st-working")).to_have_text("Working")
    expect(row_of(page).locator(".st-working")).to_have_count(1)        # the row too, where it shows
    card = stub.note_answer(REF, "The draft says Thursday March 12 works.", card=SEND)
    expect(pane.locator("#item-body .msg").filter(has_text="The draft says")).to_have_count(1)
    send = pane.locator(f".msg[data-id='{card['id']}'] .card button[data-action='approve_send']")
    expect(send).to_be_visible()                                       # the draft's card, in the thread
    expect(pane.locator(".i-busy")).to_have_count(0)
    send.click()
    wait_for(lambda: [c["action_id"] for c in stub.clicks], equals=["approve_send"])
    expect(row_of(page).locator(".h-said")).to_have_text("Done: approve_send.")   # off the list at once, its line
    expect(row_of(page).locator(".h-acts")).to_have_count(0)
    state["closed"] = [REF.split(":", 1)[1]]                           # the send closed its row
    stub.set_home(stub.real_payload())
    expect(row_of(page)).to_have_count(0, timeout=8000)
    expect(pane.locator(".i-next")).to_contain_text("This item is off your list.")
    nxt = pane.locator(".i-next a.btn")
    expect(nxt).to_have_text("Next: Re: Lab budget")
    nxt.click()
    expect(page.locator("#item-title")).to_have_text("Re: Lab budget")
    assert [e for e in errors if "404" not in e] == [], errors


def test_a_send_that_leaves_its_row_open_says_what_it_did_and_what_still_waits(app):
    """A send moved the row on but a send cannot finish it (a form still
    due): the row stays and says so, never as if nothing happened."""
    from playwright.sync_api import expect
    state = {"sent": [{"rows": ["deadline-w1"], "at": F.at(11, 34)}]}
    page, stub, errors, _ = list_app(app, SIZES[0], state)
    row = row_of(page, "item:deadline-w1")
    expect(row.locator(".h-after")).to_have_text("Sent 11:34. Still open: due tomorrow.")
    expect(row.locator(".h-detail")).to_have_count(0)
    expect(row_of(page, "reply:response-r2").locator(".h-after")).to_have_count(0)   # a row no send named
    assert not errors, errors


def test_back_escape_the_browsers_back_and_a_link_to_an_item(app):
    from playwright.sync_api import expect
    page, stub, errors, _ = list_app(app, SIZES[0])
    open_item(page, REF)
    page.click("#item-back")
    expect(page.locator("#item")).to_be_hidden()
    expect(page.locator("#messages")).to_be_visible()                   # the conversation's list, as it was
    open_item(page, REF)
    open_item(page, "reply:response-r2")                                # another row replaces it
    page.keyboard.press("Escape")
    expect(page.locator("#item")).to_be_hidden()
    open_item(page, REF)
    page.go_back()
    expect(page.locator("#item")).to_be_hidden()
    page.go_forward()
    expect(page.locator("#item-title")).to_have_text("Seminar date")
    page.goto(page.url.split("#")[0] + "#/item/item%3Adeadline-w1")      # a link to an item, on a fresh page
    expect(page.locator("#item-title")).to_have_text("Send the workshop review")
    expect(row_of(page, "item:deadline-w1").locator("> a")).to_have_attribute("aria-current", "true")
    page.click("#item-back")
    expect(page.locator("#messages")).to_be_visible()                   # the conversation was placed under it
    assert not errors, errors


def test_on_a_phone_back_from_an_item_leaves_history_as_the_phones_own_back_does(app):
    """Back from an item goes back in history to the place Today was
    opened over, with Today open again; another item taken in its place
    (Next, another row) is the same one entry. The phone's own Back then
    goes on to the place before, never into the item just left."""
    from playwright.sync_api import expect
    page, stub, errors, _ = list_app(app, SIZES[1])
    tray = page.locator("#today-tray")
    page.get_by_role("button", name="Close Today").click()
    page.locator(f'#messages .trow[data-thread="{W.WEEKLY}"] .rline').click()  # Chat's list, then a conversation
    expect(page.locator("#thread-title")).to_contain_text("Weekly plan")
    open_item(page, REF)  # Today over the conversation, then the item
    page.evaluate("openItem('reply:response-r2')")  # another item in its place
    expect(page.locator("#item .i-ctx[data-item='reply:response-r2']")).to_be_visible()
    page.evaluate("$('item-back').click(); $('item-back').click()")  # two taps before the page moves
    expect(tray).to_be_visible()
    expect(page.locator("#item")).to_be_hidden()
    page.keyboard.press("Escape")
    expect(tray).to_be_hidden()
    expect(page.locator("#thread-title")).to_contain_text("Weekly plan")  # one step back: the conversation under Today
    page.go_back()  # the phone's own Back
    expect(page.locator("#to-channel")).to_be_hidden()  # Chat's list, not the item again
    expect(page.locator("#item")).to_be_hidden()
    expect(page.locator(f'#messages .trow[data-thread="{W.WEEKLY}"]')).to_be_visible()
    assert not errors, errors


def test_a_note_while_another_item_is_open_keeps_each_items_words(app):
    """Words typed in one item's box stay with that item when another opens."""
    from playwright.sync_api import expect
    page, stub, errors, _ = list_app(app, SIZES[0])
    open_item(page, REF)
    page.fill("#item-text", "Ask Sam about the room")
    open_item(page, "reply:response-r2")
    expect(page.locator("#item-text")).to_have_value("")
    open_item(page, REF)
    expect(page.locator("#item-text")).to_have_value("Ask Sam about the room")
    assert stub.note_presses == []
    assert not errors, errors


def test_a_send_pressed_while_the_bot_restarts_goes_again_and_counts_once(app):
    """The proxy answers 502 while a deploy restarts the bot: the press
    waits and goes again with its nonce."""
    from playwright.sync_api import expect
    page, stub, errors, _state = list_app(app, SIZES[0])
    pane = open_item(page, REF)
    page.fill("#item-text", "Say Thursday March 12 works.")
    page.click("#item-send")
    wait_for(lambda: len(stub.note_presses), equals=1)
    card = stub.note_answer(REF, "The draft says Thursday March 12 works.", card=SEND)
    stub.refuse_posts = 2
    pane.locator(f".msg[data-id='{card['id']}'] .card button[data-action='approve_send']").click()
    expect(pane.get_by_text("Tacitus is not answering (a restart?). Trying again.").first).to_be_visible()
    wait_for(lambda: [c["action_id"] for c in stub.clicks], equals=["approve_send"], timeout=15)
    wait_for(lambda: stub.press_nonces[0] and [b["nonce"] for b in stub.refused_posts] == stub.press_nonces * 2)
    expect(pane.get_by_text("Nothing was done")).to_have_count(0)
    assert not [e for e in errors if "502" not in e], errors
