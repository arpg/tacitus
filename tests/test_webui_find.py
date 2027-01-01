"""The web app in a browser: Find or ask (docs/webchat.md, Find or ask).

One box, opened from the menu, with Cmd+K or Ctrl+K, or with /, names every
kind of thing the owner looks for: a place, a to-do (open, waiting or
closed), a person, a conversation and a message. A row opens what it
names: a place or a conversation in its pane, a message ringed in its
conversation, a to-do in place on Home when Home lists it and else a new
conversation about it, a person as that person's to-dos. The last row hands
the words to Tacitus. The stub ranks with the bot's own rule
(botcore.chat.find, tests/test_find.py).

The browser fixtures (one Chromium per file, a fresh context and stub per
test) and the helpers more than one file uses are in tests/webui_browser.py.
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import home_fixtures as F  # noqa: E402
from webui_browser import (  # noqa: E402,F401  (the fixtures and helpers)
    PHONE, SIDEWAYS, SMALL_TARGETS, app, browser, pick, stub_factory, wait_for,
)


def rows(page):
    return page.locator("#find-list .f-row")


def test_the_box_names_each_kind_and_opens_a_message_at_its_hit(app):
    from playwright.sync_api import expect
    page, stub, errors = app()
    page.wait_for_selector("html[data-placed]", state="attached")
    page.click("#search-open")
    box = page.locator("dialog#find")
    expect(box).to_be_visible()
    expect(page.locator("#find-q")).to_be_focused()
    expect(page.locator("#find-kinds")).to_be_hidden()  # nothing typed: the places and the conversations at hand
    expect(page.locator("#find-list .f-head").first).to_have_text("Places")
    expect(rows(page).first.locator(".f-title")).to_have_text("Ask Tacitus")
    page.fill("#find-q", "budget")
    wait_for(lambda: any(a.get("verb") == "find" and a.get("q") == "budget" for a in stub.owner_actions))
    expect(page.locator("#find-list .f-head")).to_have_text(["To-dos", "Conversations", "Messages"])
    expect(page.locator("#find-kinds .chip-f")).to_have_text(["All3", "To-dos1", "Conversations1", "Messages1"])
    todo = page.locator(".f-row.f-items")
    expect(todo.locator(".f-title")).to_have_text("Travel budget estimate")
    expect(todo.locator(".f-tag")).to_have_text("Waiting")
    # The pill keeps its shape on the highlighted row, whose fill is the wash the pill has elsewhere.
    wait_for(lambda: todo.evaluate(
        "(r) => r.matches('.on') && getComputedStyle(r).backgroundColor !== getComputedStyle(r.querySelector('.f-tag')).backgroundColor"))
    expect(page.locator(".f-row.f-messages mark")).to_have_text("budget")
    expect(rows(page).last).to_have_class(re.compile("f-ask"))
    expect(rows(page).last.locator(".f-title")).to_have_text("Ask Tacitus: “budget”")
    ask = stub.messages[0]
    page.locator(".f-row.f-messages").click()
    expect(box).to_be_hidden()
    expect(page).to_have_url(re.compile(re.escape(ask["thread_key"]) + "$"))
    hit = page.locator("#messages .msg.hit")
    expect(hit).to_have_count(1)
    expect(hit.locator("mark").first).to_have_text(re.compile("budget", re.I))
    page.keyboard.press("Control+k")  # the words of the last look are still there, selected
    expect(page.locator("#find-q")).to_have_value("budget")
    expect(page.locator(".f-row.f-messages")).to_have_count(1)
    page.keyboard.type("no such thing at all")
    expect(page.locator("#find-note")).to_have_text("Nothing has that name.")
    expect(rows(page)).to_have_count(1)  # Tacitus can still be asked
    page.keyboard.press("Escape")
    expect(box).to_be_hidden()
    assert not errors, errors


def test_with_nothing_typed_the_conversations_come_in_recents_order(app):
    """With nothing typed the box lists first the conversations the owner
    worked in, in Recent's own order, whatever list the app read first:
    here a project's, on a page that opened there."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = app(**PHONE)
    page.wait_for_selector("html[data-placed]", state="attached")
    base, reads = page.url.split("#")[0], stub.recent_gets
    page.goto("about:blank")
    page.goto(base + "#/" + W.ROOM)  # a fresh page on a project: its list is the first one the app reads
    expect(page.locator("#talk-name")).to_have_text("Example project")
    wait_for(lambda: stub.recent_gets > reads)  # Recent is read at the start, whatever list is on show
    recent = ["Here is the figure.", "Draft a reply to the budget question from the example lab."]
    wait_for(lambda: page.evaluate("recents().map(threadTitle)"), equals=recent)
    expect(page.locator("#messages .trow", has_text="Project notes live here.")).to_be_visible()  # the project's list is read
    page.click("#search-open")
    found = page.locator("#find-list .f-conversations .f-title")
    for i, title in enumerate([*recent, "Project notes live here."]):  # then the project's own, the list read first
        expect(found.nth(i)).to_have_text(title)
    assert not errors, errors


def test_a_typing_error_still_finds_and_a_state_word_filters(app):
    from playwright.sync_api import expect
    page, stub, errors = app()
    page.wait_for_selector("html[data-placed]", state="attached")
    page.keyboard.press("Control+k")
    page.fill("#find-q", "bugdet")
    expect(page.locator(".f-row.f-items .f-title")).to_have_text("Travel budget estimate")
    page.fill("#find-q", "closed")
    expect(page.locator("#find-note")).to_contain_text("Only closed to-dos.")
    done = page.locator(".f-row.f-items")
    expect(done.locator(".f-title")).to_have_text("Parking permit renewal")
    expect(done.locator(".f-detail")).to_have_text(re.compile(r"^Closed .+ by Tacitus$"))
    expect(done.locator(".f-tag")).to_have_text("Closed")
    expect(page.locator(".f-row.f-places")).to_have_count(0)
    page.fill("#find-q", "archived")
    expect(page.locator(".f-row.f-places .f-detail")).to_have_text(["Archived room"])
    assert not errors, errors


def test_a_place_and_a_conversation_open_in_their_pane(app):
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = app()
    page.wait_for_selector("html[data-placed]", state="attached")
    page.keyboard.press("Control+k")
    page.keyboard.type("sched")
    expect(rows(page).first.locator(".f-title")).to_have_text("Scheduling")
    page.keyboard.press("Enter")
    expect(page.locator("dialog#find")).to_be_hidden()
    page.wait_for_function("(ch) => decodeURIComponent(location.hash) === '#/' + ch", arg=W.SCHED)  # its conversation
    thread = next(m for m in stub.messages if "Draft a reply" in (m.get("text") or ""))
    page.keyboard.press("Control+k")
    page.keyboard.type("draft a reply")
    page.locator(".f-row.f-conversations").click()
    page.wait_for_function("(tk) => decodeURIComponent(location.hash).endsWith('/' + tk)", arg=thread["thread_key"])
    assert not errors, errors


def test_a_to_do_on_home_opens_there_and_another_starts_a_conversation(app):
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = app(home=F.payload("normal", dm=W.DM, main=W.MAIN))
    page.wait_for_selector(".h-block")
    page.goto(page.url.split("#")[0] + "#/" + W.SCHED)
    page.keyboard.press("Control+k")
    page.fill("#find-q", "workshop review")
    row = page.locator(".f-row.f-items")
    expect(row.locator(".f-title")).to_have_text("Send the workshop review")
    expect(row.locator(".f-tag")).to_have_text("Open")
    page.keyboard.press("Enter")
    page.wait_for_function("() => S.homeOpen === 'item:deadline-w1'")
    expect(page.locator('.h-block[data-ref="item:deadline-w1"]')).to_be_in_viewport()
    page.keyboard.press("Control+k")
    page.fill("#find-q", "travel")
    page.locator(".f-row.f-items").click()  # Home does not list it
    expect(page.locator("#text")).to_have_value('About "Travel budget estimate" (waiting): ')
    expect(page.locator("#text")).to_be_focused()
    page.wait_for_function("(ch) => decodeURIComponent(location.hash) === '#/' + ch", arg=W.MAIN)
    assert not [e for e in errors if "404" not in e], errors  # the stub has no item to unfold


def test_a_person_shows_that_person_s_to_dos(app):
    from playwright.sync_api import expect
    page, stub, errors = app()
    page.wait_for_selector("html[data-placed]", state="attached")
    page.keyboard.press("Control+k")
    page.fill("#find-q", "pat")
    who = page.locator(".f-row.f-people")
    expect(who.locator(".f-title")).to_have_text("Pat Example")
    expect(who.locator(".f-detail")).to_have_text("2 open to-dos")
    who.click()
    expect(page.locator("dialog#find")).to_be_visible()
    expect(page.locator("#find-q")).to_have_value("Pat Example")
    expect(page.locator("#find-kinds .chip-f[aria-pressed=true]")).to_contain_text("To-dos")
    expect(page.locator(".f-row.f-items .f-title")).to_have_text("Travel budget estimate")
    expect(page.locator(".f-row.f-people")).to_have_count(0)
    assert not errors, errors


def test_the_last_row_hands_the_words_to_tacitus(app):
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = app()
    page.wait_for_selector("html[data-placed]", state="attached")
    sent = len(stub.messages)
    page.keyboard.press("Control+k")
    page.keyboard.type("what is on tomorrow")
    expect(rows(page).last.locator(".f-detail")).to_have_text("A new message")
    page.keyboard.press("ArrowUp")  # from the first row round to the last
    expect(rows(page).last).to_have_class(re.compile(r"\bon\b"))
    page.keyboard.press("Enter")
    expect(page.locator("dialog#find")).to_be_hidden()
    expect(page.locator("#text")).to_have_value("what is on tomorrow")
    expect(page.locator("#text")).to_be_focused()
    page.wait_for_function("(ch) => decodeURIComponent(location.hash) === '#/' + ch", arg=W.MAIN)  # the conversation, where the box starts a thread
    assert len(stub.messages) == sent  # settled: the composer holds the words; nothing is sent before the owner's own Send
    assert not errors, errors


def test_on_a_phone_the_box_is_the_whole_screen(app):
    from playwright.sync_api import expect
    page, stub, errors = app(**PHONE)
    page.wait_for_selector("html[data-placed]", state="attached")
    page.click("#search-open")
    page.fill("#find-q", "budget")
    expect(page.locator(".f-row.f-messages")).to_have_count(1)
    wait_for(lambda: list(page.locator("dialog#find").bounding_box().values()), equals=[0, 0, 390, 844])
    wait_for(lambda: page.evaluate(SMALL_TARGETS) == [] and page.evaluate(SIDEWAYS) == [0, 0])
    page.locator(".f-row.f-messages").click()
    expect(page.locator("#thread")).to_be_visible()
    expect(page.locator("#messages .msg.hit")).to_have_count(1)
    expect(page.locator("#search-open")).to_be_hidden()  # an open conversation has the screen: its own row alone
    page.click("#to-channel")
    page.click("#search-open")
    page.click("dialog#find >> text=Close")
    expect(page.locator("dialog#find")).to_be_hidden()
    assert not errors, errors
