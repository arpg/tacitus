"""Everything (docs/webchat.md, Everything), as a person sees it: with
Everything picked the conversation beside Home lists the threads of every
conversation, the EA channel's and each project's, in a channel's order,
each project's row with its colour and name; a thread begun an hour ago in
a project is on screen without scrolling; Recent, above the box, holds the
conversations the owner worked in, his newest own act first. A row opens its thread in place, with its project in the header
and a tap that picks the project; Back finds the list where it was; a
reply goes into that thread; the box starts a thread in the EA channel or
the tagged project. The counts in a project and outside it agree on the
bar, in the explorer and on Home. Links open their thread from Everything
and from the project. The layout rules hold with 0, 1, 3 and 50 projects
and long names. Made-up data only.

The browser fixtures and the helpers more than one file uses are in
tests/webui_browser.py; the layout rules and the grid in tests/webui_layout.py.
"""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import home_fixtures as F  # noqa: E402
import webui_layout as L  # noqa: E402
from webui_browser import FAKE_HIDDEN, FAKE_VIEWPORT, app, browser, echoed, first_drawn, open_today, settled, stub_factory, wait_for  # noqa: E402,F401

DAY = 86400
TOUCH = {"has_touch": True, "is_mobile": True, "device_scale_factor": 2}
# Whether an element shows in the conversation's list: at least 20px of it inside #messages as it scrolls now.
IN_VIEW = """(sel) => { const el = document.querySelector(sel), box = document.getElementById('messages');
  if (!el || !box) return false; const r = el.getBoundingClientRect(), b = box.getBoundingClientRect();
  return Math.min(r.bottom, b.bottom) - Math.max(r.top, b.top) >= 20; }"""


def _seed(stub):
    """Older threads in the EA channel and the project, enough that the list
    scrolls; an old thread a reply woke twenty minutes ago; then the
    reported case: a thread begun an hour ago in a project's room, waiting
    on the owner. Answers (the project's room, the hour-old thread, the old one)."""
    import webui_stub_server as W
    now = time.time()
    for i in range(30):
        ch = (W.MAIN, W.ROOM)[i % 2]
        t = stub.add(ch, f"Older question {i:02d}", author="owner", at=now - 3 * DAY + i * 600)
        stub.add(ch, f"Older answer {i:02d}", thread_key=t["thread_key"], at=now - 3 * DAY + i * 600 + 30)
    room = stub.add_room("Ocean sensors paper")
    old = stub.add(room["id"], "Collect the buoy readings for March.", author="owner", at=now - 2 * DAY)
    stub.add(room["id"], "Here are the March readings.", thread_key=old["thread_key"], at=now - 2 * DAY + 60)
    hour = stub.add(room["id"], "Draft the abstract for the sensors paper.", author="owner", at=now - 3600)
    stub.add(room["id"], "Here is a first abstract. Which venue is it for?", thread_key=hour["thread_key"], at=now - 3540)
    stub.states[(room["id"], hour["thread_key"])] = {"state": "needs_you", "by": "rule", "reason": "A question waits.",
                                                     "at": now - 3540}
    stub.add(room["id"], "One buoy sent nothing since Monday.", thread_key=old["thread_key"], at=now - 1200)
    for cid in stub.channels:
        stub.floors[cid] = max((m["seq"] for m in stub.messages if m["channel"] == cid), default=0)
    stub.case = {"room": room["id"], "hour": hour, "old": old}


def open_at(app, width, height, **kw):
    import webui_stub_server as W
    touch = width < 1000
    kw.setdefault("setup", _seed)
    page, stub, errors = app(viewport={"width": width, "height": height}, init=FAKE_VIEWPORT if touch else None,
                             context={"timezone_id": F.ZONE_NAME, **(TOUCH if touch else {}), **kw.pop("context", {})},
                             home=kw.pop("home", F.payload("normal", dm=W.DM, main=W.MAIN)),
                             home_src=lambda tz: F.sources("normal", dm=W.DM, main=W.MAIN), **kw)
    page.wait_for_selector("html[data-placed]", state="attached")
    if touch:
        page.evaluate(f"__vv.width = {width}; __vv.height = {height}; dispatchEvent(new Event('resize'))")
    first_drawn(page)
    return page, stub, errors


def talk(page):
    from playwright.sync_api import expect
    if page.locator("#today-tray").is_visible():
        page.locator("#today-close").click()
    expect(page.locator("#messages .trow").first).to_be_visible()
    settled(page)


def row(page, ch, tk):
    return page.locator(f"#messages .trow[data-channel='{ch}'][data-thread='{tk}']")


@pytest.mark.parametrize("size", [(1187, 857), (1440, 900), (382, 678), (867, 587)], ids=lambda s: f"{s[0]}x{s[1]}")
def test_a_thread_begun_an_hour_ago_in_a_project_is_on_screen_in_everything(app, size):
    """The owner's report: with Everything picked, the thread he began an
    hour ago in a project's room shows without scrolling, as a row with its
    project's name and its Needs you mark, and in Recent above the box."""
    from playwright.sync_api import expect
    page, stub, errors = open_at(app, *size)
    expect(page.locator("#channel-list .chip.on")).to_have_text("Everything")
    talk(page)
    c = stub.case
    hour = row(page, c["room"], c["hour"]["thread_key"])
    expect(hour.locator(".r-proj")).to_have_text("Ocean sensors paper")
    expect(hour.locator(".sticker")).to_have_text("Needs you")
    wait_for(lambda: page.evaluate(IN_VIEW, f"#messages .trow[data-channel='{c['room']}'][data-thread='{c['hour']['thread_key']}']"))
    chip = page.locator("#recent .rc", has_text="Draft the abstract for the sensors paper.")
    expect(chip).to_be_visible()
    assert not errors, errors


def recent(page):
    """The threads of the Recent row's buttons, in their order."""
    return page.locator("#recent .rc").evaluate_all("(a) => a.map((x) => x.getAttribute('href').split('/').pop())")


@pytest.mark.parametrize("size", [(1187, 857), (382, 678)], ids=lambda s: f"{s[0]}x{s[1]}")
def test_recent_holds_what_the_owner_worked_in_newest_own_act_first(app, size):
    """He writes in an old thread of a project and it is the first button at
    once, and after a reload; a press on a card brings its thread to the
    front too, and a Done keeps it. What only the assistant wrote never
    shows, and its reply moves nothing, but puts a dot on the button."""
    from playwright.sync_api import expect
    asked = {}

    def setup(stub):
        _seed(stub)
        room = stub.case["room"]
        old = time.time() - 40 * DAY
        asked["mine"] = stub.add(room, "Which boat do we take?", author="owner", at=old)
        asked["card"] = stub.add(room, "", kind="card", at=old + 60, card={
            "kind": "event", "title": "Create the boat day?", "body": "Thursday 10:00.", "tag": "",
            "actions": [{"id": "create", "label": "Create", "value": {}, "style": "primary", "kind": "create"}]})
        asked["bot"] = stub.add(room, "A note on the harbour fee.", at=time.time() - 60)
    page, stub, errors = open_at(app, *size, setup=setup)
    talk(page)
    room = stub.case["room"]
    mine, card, bot = (asked[k]["thread_key"] for k in ("mine", "card", "bot"))
    wait_for(lambda: [len(keys := recent(page)), {mine, card, bot} & set(keys)], equals=[20, set()])
    page.evaluate("(h) => { location.hash = h; }", f"#/{room}/{mine}")
    expect(page.locator("#thread-title")).to_contain_text("Which boat")
    page.fill("#text", "The small one.")
    page.keyboard.press("Control+Enter")
    expect(page.locator("#messages .msg").last).to_contain_text("The small one.")
    page.click("#to-channel")
    wait_for(lambda: recent(page)[:1], equals=[mine])
    first = page.locator("#recent .rc").first
    expect(first).to_have_text("Which boat do we take?")
    before = [r["thread_key"] for r in stub.recent()["threads"]]
    wait_for(lambda: recent(page), equals=before)
    place = next(m["channel"] for m in stub.messages if m["thread_key"] == before[-1])
    stub.emit_bot(place, "The small one is booked.", thread_key=before[-1])
    expect(page.locator("#recent .rc").last.get_by_role("img", name="new messages")).to_be_attached()
    wait_for(lambda: recent(page), equals=before)
    # a press, and an answer, from another device: this one hears of it
    stub.click(room, asked["card"]["id"], {"action_id": "create"})
    wait_for(lambda: recent(page)[:2], equals=[card, mine])
    stub.set_state(room, mine, "done", "owner", "You tapped Done.")
    stub.acted(room, mine)
    wait_for(lambda: recent(page)[:2], equals=[mine, card])
    page.reload()
    page.wait_for_selector("html[data-placed]", state="attached")
    talk(page)
    wait_for(lambda: [(keys := recent(page))[:2], bot in keys], equals=[[mine, card], False])
    assert not errors, errors


def test_the_recent_button_shows_those_conversations_in_that_order_and_back(app):
    """One tap narrows the list to them, the newest act at the top; the same
    button shows everything again. The open conversation has no strip."""
    from playwright.sync_api import expect
    page, stub, errors = open_at(app, 1187, 857)
    talk(page)
    rows = page.locator("#messages .trow")
    keys = lambda: rows.evaluate_all("(rs) => rs.map((r) => r.dataset.thread)")  # noqa: E731
    want = wait_for(lambda: recent(page))
    order = wait_for(keys)
    page.click("#recent-all")
    expect(page.locator("#recent-all")).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#recent-all .badge")).to_have_count(0)
    wait_for(keys, equals=want)
    page.click("#recent-all")
    wait_for(keys, equals=order)
    page.locator("#recent .rc").first.click()
    expect(page.locator("#thread-title")).to_be_visible()
    expect(page.locator("#recent")).to_be_hidden()
    assert not errors, errors


def test_every_recent_button_is_a_swipe_away_on_a_phone_and_keeps_its_place(app):
    """The row scrolls sideways by touch, the page does not; the last button
    comes whole into view, and a redraw keeps the row where it is."""
    page, stub, errors = open_at(app, 382, 678)
    talk(page)
    wait_for(lambda: page.locator("#recent .rc").count() > 4)
    wait_for(lambda: page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
    page.locator("#recent .rc").last.scroll_into_view_if_needed()
    at = wait_for(lambda: page.evaluate("$('recent').scrollLeft"))
    wait_for(lambda: page.evaluate("""() => { const b = $('recent').getBoundingClientRect(), r = $('recent').lastElementChild.getBoundingClientRect();
      return r.left >= b.left - 0.5 && r.right <= b.right + 0.5; }"""))
    last = stub.recent()["threads"][-1]["thread_key"]
    place = next(m["channel"] for m in stub.messages if m["thread_key"] == last)
    stub.emit_bot(place, "One more note.", thread_key=last)
    wait_for(lambda: page.locator("#recent .rc").last.get_by_role("img", name="new messages").count(), equals=1)
    wait_for(lambda: abs(page.evaluate("$('recent').scrollLeft") - at) < 40)
    assert not errors, errors


def test_no_button_of_recent_changes_place_under_a_finger(app):
    page, stub, errors = open_at(app, 382, 678)
    talk(page)
    before = wait_for(lambda: [k for k in recent(page) if stub.recent_gets][:20])
    reads, last = stub.recent_gets, stub.recent()["threads"][-1]
    page.evaluate("$('recent').dispatchEvent(new Event('touchstart'))")
    stub.acted(last["channel"], last["thread_key"])
    wait_for(lambda: stub.recent_gets > reads + 1)  # the test's own read, and the page's
    page.wait_for_timeout(600)  # proving nothing happens: a finger is on the row
    wait_for(lambda: recent(page), equals=before)
    page.evaluate("$('recent').dispatchEvent(new Event('touchend'))")
    wait_for(lambda: recent(page), equals=[last["thread_key"], *before[:-1]])
    assert not errors, errors


def test_back_on_the_screen_a_phone_shows_what_changed_while_it_was_away(app):
    """With Today closed and the events missed: Recent has the conversation
    the owner answered on another device, and the title, Today's handle and
    the project's chip have the new number."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    p = F.payload("normal", dm=W.DM, main=W.MAIN)
    p["left"] = [{**it, "project": "Example project"} for it in p["left"][:4]]
    page, stub, errors = open_at(app, 382, 678, home=p)
    talk(page)
    badge = page.locator(f"#channel-list .chip[data-room='{W.ROOM}'] .badge")
    expect(page).to_have_title(re.compile(r"^\(4\) "))
    expect(badge).to_have_text("4")
    wait_for(lambda: len(recent(page)) == 20)
    page.evaluate(FAKE_HIDDEN)
    page.evaluate("__hide(true)")
    last = stub.recent()["threads"][-1]
    with stub.cond:
        stub.owner_acts[(last["channel"], last["thread_key"])] = time.time()
        stub.home = {**p, "left": p["left"][:1]}
    page.evaluate("__hide(false)")
    expect(page).to_have_title(re.compile(r"^\(1\) "))
    expect(page.locator("#today-peek-count")).to_have_text("1")
    expect(badge).to_have_text("1")
    wait_for(lambda: recent(page)[:1], equals=[last["thread_key"]])
    assert not errors, errors


def test_the_title_keeps_up_behind_other_windows(app):
    """Its number changes with Today's while the page is out of sight. The
    read there names no device: the owner is not where that page is."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    p = F.payload("normal", dm=W.DM, main=W.MAIN)
    p["left"] = p["left"][:4]
    page, stub, errors = open_at(app, 1187, 857, home=p)
    expect(page).to_have_title(re.compile(r"^\(4\) "))
    page.evaluate(FAKE_HIDDEN)
    page.evaluate("__hide(true)")
    asked = []
    page.on("request", lambda r: "/api/home?" in r.url and asked.append(r.url))
    stub.set_home({**p, "left": p["left"][:2]})
    expect(page).to_have_title(re.compile(r"^\(2\) "), timeout=15000)
    wait_for(lambda: asked and not [u for u in asked if "dev=" in u])
    assert not errors, errors


def test_a_new_message_in_a_thread_below_the_rows_read_leaves_a_dot(app):
    """No row on screen has it, so the Everything chip and Show earlier have
    the dot, and Show earlier leads to it. A Scheduling thread that does not
    wait on the owner is not in this list, so it puts a dot on neither."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    old = {}

    def setup(stub):
        at = time.time() - 60 * DAY
        old["main"] = stub.add(W.MAIN, "A note from long ago.", at=at)
        old["sched"] = stub.add(W.SCHED, "Finding a time with the panel.", at=at + 1)
        for i in range(40):
            stub.add(W.MAIN, f"Another note {i:02d}", at=at + 60 + i)
        _seed(stub)
    page, stub, errors = open_at(app, 1187, 857, setup=setup)
    talk(page)
    every = page.locator("#channel-list .chip").first.get_by_role("img", name="new messages")
    more = page.locator("#messages .more")
    expect(more).to_have_text("Show earlier")
    unread = "(c) => [...S.unread.entries()].some(([k, n]) => n && k.startsWith(c + '\\n'))"
    stub.emit_bot(W.SCHED, "Two of them answered.", thread_key=old["sched"]["thread_key"])
    wait_for(lambda: page.evaluate(unread, W.SCHED))
    settled(page)
    expect(every).to_have_count(0)
    expect(more.get_by_role("img")).to_have_count(0)
    stub.emit_bot(W.MAIN, "The answer came today.", thread_key=old["main"]["thread_key"])
    expect(every).to_be_visible()
    expect(more.get_by_role("img", name="new messages")).to_be_attached()
    more.click()
    expect(row(page, W.MAIN, old["main"]["thread_key"]).locator(".r-new")).to_have_text("1 new")
    expect(every).to_have_count(0)
    page.locator(f"#channel-list .chip[data-room='{W.ROOM}']").click()
    expect(every).to_be_visible()  # outside the project: the main conversation's
    assert not errors, errors


def test_a_reply_whose_thread_is_still_being_read_is_not_marked_read(app):
    """A reply in a thread the page has not read stands in for its row until
    the thread's own read answers: on a slow network that is longer than the
    moment after which a row on screen counts as read."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    old = {}

    def setup(stub):
        at = time.time() - 60 * DAY
        old["main"] = stub.add(W.MAIN, "A note from long ago.", at=at)
        for i in range(40):
            stub.add(W.MAIN, f"Another note {i:02d}", at=at + 60 + i)
        _seed(stub)
    page, stub, errors = open_at(app, 1187, 857, setup=setup, context={"service_workers": "block"})
    talk(page)
    key, held = old["main"]["thread_key"], []
    page.route(f"**/threads/{key}", lambda route: held.append(route))
    stub.emit_bot(W.MAIN, "The answer came today.", thread_key=key)
    wait_for(lambda: held)
    page.wait_for_timeout(900)  # past the moment that reads a row on screen
    assert not [r for r in stub.read_posts if r["thread_key"] == key]
    held[0].continue_()
    every = page.locator("#channel-list .chip").first.get_by_role("img", name="new messages")
    expect(every).to_be_visible()
    page.locator("#messages .more").click()
    expect(row(page, W.MAIN, key).locator(".r-new")).to_have_text("1 new")
    assert not errors, errors


def test_the_only_number_in_chat_is_what_waits_on_the_owner(app):
    """24 new messages and 6 waiting items: at a phone's width the one number
    on screen in chat is 6, as in the page's title; what is new is a dot or
    words. An open conversation's header has no number."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    p = F.payload("normal", dm=W.DM, main=W.MAIN)
    first = p["left"][0]
    p["left"] = [*p["left"], *({**first, "key": f"more-{i}"} for i in range(6))][:6]

    def setup(stub):
        _seed(stub)
        for i in range(24):
            stub.add(stub.case["room"], f"Note {i}.", thread_key=stub.case["old"]["thread_key"])
    page, stub, errors = open_at(app, 382, 678, home=p, setup=setup)
    talk(page)
    expect(page).to_have_title(re.compile(r"^\(6\) "))
    numbers = """() => [...document.querySelectorAll('.badge, #today-peek-count')].filter((e) => {
      const r = e.getBoundingClientRect(); return e.checkVisibility() && r.width && r.right > 0 && r.left < innerWidth; }).map((e) => e.textContent)"""
    wait_for(lambda: set(page.evaluate(numbers)), equals={"6"})
    line = page.locator("#messages .trow .r-new", has_text="24 new")
    expect(line).to_have_count(1)
    line.click()
    expect(page.locator("#thread-title")).to_be_visible()
    wait_for(lambda: not re.search(r"\d", page.locator("#thread header.bar").inner_text()))
    assert not errors, errors


@pytest.mark.parametrize("width", [1187, 382])
def test_a_row_opens_its_thread_in_place_and_back_finds_the_list_where_it_was(app, width):
    """A project's row opens its thread in the pane with Everything still
    picked and Home not narrowed; the header names the project in its
    colour; a reply goes into that thread; Back shows the list with that
    row where it was; the project's name in the header picks the project."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = open_at(app, width, 857 if width > 900 else 678)
    talk(page)
    older = next(m for m in stub.messages if m["text"] == "Older question 11")
    target = row(page, W.ROOM, older["thread_key"])
    page.evaluate(f"(el => {{ const box = $('messages'); box.scrollTop += el.getBoundingClientRect().top - box.getBoundingClientRect().top - 40; }})"
                  f"(document.querySelector(\"#messages .trow[data-thread='{older['thread_key']}']\"))")
    settled(page)
    where = lambda: target.bounding_box()["y"] - page.locator("#messages").bounding_box()["y"]  # noqa: E731
    at = where()
    target.locator(".rline").click()
    expect(page.locator("#thread-title")).to_contain_text("Older question 11")
    expect(page.locator("#channel-list .chip.on")).to_have_text("Everything")
    expect(page.locator(".h-lens")).to_have_count(0)
    proj = page.locator("#thread-proj")
    expect(proj).to_have_text("Example project")
    expect(proj).to_have_attribute("aria-label", "Go to Example project")
    expect(page.locator("#to-channel")).to_have_text("Chat")
    expect(page.locator("#text")).to_have_attribute("placeholder", "Reply")
    page.fill("#text", "Add the week to the plan")
    page.press("#text", "Enter")
    echoed(page, stub, "Add the week to the plan")
    wait_for(lambda: stub.posts[-1], equals={"channel": W.ROOM, "text": "Add the week to the plan",
                                             "thread_key": older["thread_key"], "file": None})
    page.click("#to-channel")
    expect(page.locator("#thread-title")).to_be_hidden()
    expect(target.locator(".r-n")).to_have_text("3 replies")
    settled(page)
    wait_for(lambda: abs(where() - at) < 2)  # the row where it was: the list kept its place
    target.locator(".rline").click()
    page.click("#thread-proj")
    room = page.locator(f"#channel-list .chip[data-room='{W.ROOM}']")
    expect(room).to_have_attribute("aria-current", "true")
    open_today(page)
    expect(page.locator(".h-lens .h-greet")).to_have_text("Example project")
    expect(page.locator("#talk-name")).to_have_text("Example project")
    expect(page.locator("#messages .trow").first).to_be_visible()
    expect(page.locator("#messages .r-proj")).to_have_count(0)  # one project's own list: no tags
    assert not errors, errors


def test_the_box_under_everything_starts_a_thread_in_the_ea_channel_or_the_tagged_project(app):
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = open_at(app, 1187, 857)
    talk(page)
    expect(page.locator("#text")).to_have_attribute("placeholder", "Message Tacitus")
    page.fill("#text", "What is on Thursday?")
    page.press("#text", "Enter")
    wait_for(lambda: stub.posts[-1], equals={"channel": W.MAIN, "text": "What is on Thursday?", "thread_key": None, "file": None})
    new = next(m for m in stub.messages if m["text"] == "What is on Thursday?")
    expect(page.locator("#messages .trow").last).to_have_attribute("data-thread", new["thread_key"])
    page.click("#tag")
    page.locator("#tag-box").get_by_role("button", name="Ocean sensors paper").click()
    expect(page.locator("#text")).to_have_attribute("placeholder", "Message Ocean sensors paper")
    page.fill("#text", "Add the field notes")
    page.press("#text", "Enter")
    wait_for(lambda: stub.posts[-1], equals={"channel": stub.case["room"], "text": "Add the field notes", "thread_key": None, "file": None})
    expect(page.locator("#talk-name")).to_have_text("Ocean sensors paper")  # as before: the project's own list after
    assert not errors, errors


def test_the_counts_in_a_project_and_outside_it_agree_everywhere(app):
    """One rule for what waits in a project: the explorer's count for it,
    the project's own Home list and its count, and the Everything chip's
    count of what waits outside it (with an overdue item elsewhere listed
    under the project's own list); the unread on a project's chip is the
    explorer's and the sum of its rows' counts in Everything's list."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    p = F.payload("normal", dm=W.DM, main=W.MAIN)
    p["left"][0]["project"] = "Ocean sensors paper"
    p["left"][1]["project"] = "Ocean sensors paper"
    p["left"][2]["project"] = "Example project"
    p["left"][3]["urgency"] = "overdue"
    total = len(p["left"])

    def setup(stub):
        _seed(stub)
        stub.add_room("Grant renewal")
        stub.floors[stub.case["room"]] = stub.case["hour"]["seq"]  # the abstract's reply and the late buoy reply unread

    page, stub, errors = open_at(app, 1187, 857, home=p, setup=setup)
    talk(page)
    room = stub.case["room"]
    expect(page.locator(".h-main .h-items > li")).to_have_count(total)  # one list: every item
    page.click("#all-rooms")
    ex = page.locator("#explorer .ex-row", has_text="Ocean sensors paper")
    expect(ex.locator(".f-detail")).to_contain_text("2 waiting")
    expect(ex.get_by_role("img", name="new messages")).to_be_visible()
    expect(page.locator("#explorer .ex-row", has_text="Example project").locator(".f-detail")).to_contain_text("1 waiting")
    page.keyboard.press("Escape")
    chip = page.locator(f"#channel-list .chip[data-room='{room}']")
    expect(chip.locator(".badge")).to_have_text("2")
    expect(chip.get_by_role("img", name="new messages")).to_be_visible()
    new = page.locator(f"#messages .trow[data-channel='{room}'] .rline .r-new")
    wait_for(lambda: new.all_inner_texts(), equals=["1 new", "1 new"])
    chip.click()
    expect(page.locator(".h-lens .h-list-head h2")).to_have_text(["In this project (2)", "Overdue elsewhere (1)"])
    expect(page.locator("#channel-list .chip").first.locator(".badge")).to_have_text(str(total - 2))
    expect(page.locator(".h-shape")).to_contain_text(f"{total - 2} things wait outside this project.")
    assert not errors, errors


def test_links_to_a_project_s_thread_open_it_from_everything_and_from_the_project(app):
    """A link to a project's thread (a notification, a card's pointer, Find)
    opens it from Everything with Everything still picked and the message
    ringed, and from the project with the project still picked; from
    another project the pick moves to the thread's. A fresh page on the
    link opens it under Everything; Back and forward keep each picked
    colour, as does a reload."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = open_at(app, 1187, 857)
    c = stub.case
    msgs = [m for m in stub.messages if m["thread_key"] == c["hour"]["thread_key"]]
    link = f"#/{c['room']}/{c['hour']['thread_key']}/{msgs[1]['id']}"
    page.evaluate(f"goTo({json.dumps(link)})")
    expect(page.locator(f"#messages .msg[data-id='{msgs[1]['id']}']")).to_have_class(re.compile(r"\bhit\b"))
    expect(page.locator("#channel-list .chip.on")).to_have_text("Everything")
    expect(page.locator("#thread-proj")).to_be_visible()
    page.go_back()
    expect(page.locator("#thread-title")).to_be_hidden()
    expect(page.locator("#channel-list .chip.on")).to_have_text("Everything")
    page.go_forward()
    expect(page.locator("#thread-title")).to_contain_text("Draft the abstract")
    expect(page.locator("#channel-list .chip.on")).to_have_text("Everything")
    page.reload()
    expect(page.locator("#thread-title")).to_contain_text("Draft the abstract")
    expect(page.locator("#channel-list .chip.on")).to_have_text("Everything")
    # From the project: the project stays picked, and the header needs no project of its own.
    page.evaluate(f"goTo(hashFor({json.dumps(c['room'])}))")
    expect(page.locator(f"#channel-list .chip[data-room='{c['room']}']")).to_have_attribute("aria-current", "true")
    page.evaluate(f"goTo({json.dumps(link)})")
    expect(page.locator("#thread-title")).to_contain_text("Draft the abstract")
    expect(page.locator(f"#channel-list .chip[data-room='{c['room']}']")).to_have_attribute("aria-current", "true")
    expect(page.locator("#thread-proj")).to_be_hidden()
    expect(page.locator("#to-channel")).to_have_text("Ocean sensors paper")
    # From another project, a link moves the pick to the thread's own.
    notes = next(m for m in stub.messages if m["text"] == "Project notes live here.")
    other = "#/" + W.ROOM + "/" + notes["thread_key"]
    page.evaluate(f"goTo({json.dumps(other)})")
    expect(page.locator(f"#channel-list .chip[data-room='{W.ROOM}']")).to_have_attribute("aria-current", "true")
    # A fresh page on a project's thread opens it under Everything.
    url = page.url.split("#")[0]
    page.goto("about:blank")
    page.goto(url + link)
    expect(page.locator("#thread-title")).to_contain_text("Draft the abstract")
    expect(page.locator("#channel-list .chip.on")).to_have_text("Everything")
    assert not errors, errors


def _projects(n):
    """n projects (the long name among them), the newest twelve each with a
    thread from two hours ago (with none, the EA channel has four), so
    Everything's list shows their tags at its foot."""
    import webui_stub_server as W

    def setup(stub):
        L.seed(stub) if n == 50 else None
        if n == 0:
            for cid in (W.ROOM, W.OLD):
                stub.channels.pop(cid)
            stub.messages[:] = [m for m in stub.messages if m["channel"] not in (W.ROOM, W.OLD)]
        elif n < 50:
            stub.channels[W.ROOM]["project"]["name"] = L.LONG_PROJECT
            for i in range(n - 1):
                stub.add_room(f"Project {i:02d}")
        else:
            for i in range(n - 1 - len(L.PROJECTS)):
                stub.add_room(f"Field project {i:02d}")
        now = time.time()
        for i, (cid, c) in enumerate(list(stub.channels.items())[-12:] if n else [(W.MAIN, {"kind": "room", "archived": False})] * 4):
            if c["kind"] == "room" and not c["archived"]:
                t = stub.add(cid, f"A question for {(c.get('project') or {}).get('name', cid)}", author="owner", at=now - 7200 + i)
                stub.add(cid, "An answer.", thread_key=t["thread_key"], at=now - 7000 + i)
        long_room = next((cid for cid, c in stub.channels.items() if (c.get("project") or {}).get("name") == L.LONG_PROJECT), None)
        if long_room:
            t = stub.add(long_room, "The long project's question, from two days ago", author="owner", at=now - 2 * DAY)
            stub.add(long_room, "A reply this morning.", thread_key=t["thread_key"], at=now - 3600)
            stub.states[(long_room, t["thread_key"])] = {"state": "needs_you", "by": "rule", "reason": "", "at": now}
    return setup


@pytest.mark.parametrize("count", [0, 1, 3, 50])
@pytest.mark.parametrize("touch", [False, True], ids=["computer", "phone"])
def test_everything_keeps_the_layout_rules_with_any_number_of_projects(app, count, touch):
    """At every size of the grid, the keyboard up too: Everything's list,
    Recent narrowed, and a project's thread opened from Everything keep
    the layout rules, with 0, 1, 3 and 50 projects and long names in the
    rows' tags and the header."""
    import webui_stub_server as W
    sizes = [s for s in L.SIZES if L.touch(s) == touch]
    w, h, _ = sizes[0]
    page, stub, errors = app(viewport={"width": w, "height": h}, setup=_projects(count), init=FAKE_VIEWPORT if touch else None,
                             context={"timezone_id": F.ZONE_NAME, **(L.TOUCH if touch else {})},
                             home=F.payload("normal", dm=W.DM, main=W.MAIN), home_src=lambda tz: F.sources("normal", dm=W.DM, main=W.MAIN))
    page.wait_for_selector("html[data-placed]", state="attached")
    first_drawn(page)
    long_room = next((cid for cid, c in stub.channels.items() if (c.get("project") or {}).get("name") == L.LONG_PROJECT), None)
    long_tk = next((m["thread_key"] for m in stub.messages if m["channel"] == long_room), None)
    found = []
    for size in sizes:
        w, h, kb = size
        if touch:  # the keyboard down a while: the app takes this window as the screen with no keyboard (fitViewport)
            page.evaluate("document.activeElement.blur(); lastEdit = 0")
        page.set_viewport_size({"width": w, "height": h})
        if touch:
            page.evaluate(f"__vv.width = {w}; __vv.height = {h}; dispatchEvent(new Event('resize'))")
        steps = [("everything", lambda: (L.go(page, f"#/{W.MAIN}"), L.talk(page)))]
        if long_room:
            steps.append(("a project's thread from everything", lambda: (L.go(page, f"#/{W.MAIN}"), L.go(page, f"#/{long_room}/{long_tk}"), L.talk(page))))
            if not kb:
                steps.append(("recent, narrowed", lambda: (L.go(page, f"#/{W.MAIN}"), L.talk(page), page.evaluate(
                    "Boolean($('recent-all')) && getComputedStyle($('recent')).display !== 'none' && $('recent-all').click()"))))
        for name, step in steps:
            L.reset(page)
            if kb:
                page.set_viewport_size({"width": w, "height": h})
                page.evaluate(f"document.activeElement.blur(); __vv.height = {h}; __vv.dispatchEvent(new Event('resize'))")
            step()
            if kb:
                L.keyboard_up(page, size)
            found += [f"{L.size_id(size)} [{name}] {v}" for v in L.violations(page)]
        page.evaluate("S.recentOnly = false")
    assert not found, f"{len(found)} breaks:\n  " + "\n  ".join(found)
    assert not errors, errors
