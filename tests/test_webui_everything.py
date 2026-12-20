"""Everything (docs/webchat.md, Everything), as a person sees it: with
Everything picked the conversation beside Home lists the threads of every
conversation, the EA channel's and each project's, in a channel's order,
each project's row with its colour and name; a thread begun an hour ago in
a project is on screen without scrolling; Active now, above the box, holds
what waits on the owner and the old threads a reply woke, and never moves
the list. A row opens its thread in place, with its project in the header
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
from webui_browser import FAKE_VIEWPORT, app, browser, echoed, first_drawn, open_today, settled, stub_factory, wait_for  # noqa: E402,F401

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
                             context={"timezone_id": F.ZONE_NAME, **(TOUCH if touch else {})},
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
    project's name and its Needs you mark, and in Active now above the box."""
    from playwright.sync_api import expect
    page, stub, errors = open_at(app, *size)
    expect(page.locator("#channel-list .chip.on")).to_have_text("Everything")
    talk(page)
    c = stub.case
    hour = row(page, c["room"], c["hour"]["thread_key"])
    expect(hour.locator(".r-proj")).to_have_text("Ocean sensors paper")
    expect(hour.locator(".sticker")).to_have_text("Needs you")
    wait_for(lambda: page.evaluate(IN_VIEW, f"#messages .trow[data-channel='{c['room']}'][data-thread='{c['hour']['thread_key']}']"))
    chip = page.locator("#active .act", has_text="Draft the abstract for the sensors paper.")
    expect(chip).to_be_visible()
    assert not errors, errors


def test_active_now_holds_an_old_thread_a_reply_woke_and_never_moves_the_list(app):
    """An old thread with a reply twenty minutes ago keeps its row where it
    began; Active now names it, newest move first, and a tap opens it. The
    count button narrows the list to the active threads and back. A reply
    that lands while the list shows moves no row."""
    from playwright.sync_api import expect
    page, stub, errors = open_at(app, 1187, 857)
    talk(page)
    c = stub.case
    rows = page.locator("#messages .trow")
    order = wait_for(lambda: rows.evaluate_all("(rs) => rs.map((r) => r.dataset.thread)"))
    old = order.index(c["old"]["thread_key"])
    assert old < order.index(c["hour"]["thread_key"])  # where it began, above the newer ones
    acts = page.locator("#active .act")
    expect(acts.first).to_have_text("Draft the abstract for the sensors paper.")  # what waits on him first
    expect(acts.filter(has_text="Collect the buoy readings for March.")).to_have_count(1)  # then what a reply woke or runs
    expect(page.locator("#act-all")).to_contain_text("Active now")
    stub.emit_bot(stub.case["room"], "Another buoy came back.", thread_key=c["old"]["thread_key"])
    expect(row(page, c["room"], c["old"]["thread_key"]).locator(".r-text")).to_have_text("Another buoy came back.")
    wait_for(lambda: rows.evaluate_all("(rs) => rs.map((r) => r.dataset.thread)"), equals=order)
    page.click("#act-all")
    expect(page.locator("#act-all")).to_have_attribute("aria-pressed", "true")
    shown = wait_for(lambda: rows.evaluate_all("(rs) => rs.map((r) => r.dataset.thread)"))
    assert c["old"]["thread_key"] in shown and c["hour"]["thread_key"] in shown and len(shown) < len(order)
    page.click("#act-all")
    wait_for(lambda: rows.evaluate_all("(rs) => rs.map((r) => r.dataset.thread)"), equals=order)
    acts.first.click()
    expect(page.locator("#thread-title")).to_contain_text("Draft the abstract")
    expect(page.locator("#active")).to_be_hidden()  # Active now is the list's
    assert not errors, errors


def _kinds(stub):
    """Five old threads in the project's room, each with a message an hour
    ago: done, an answered card's line last, his own message last, a running
    turn, and an open one the assistant answered last. Answers {name: thread}."""
    now = time.time()
    room, out = stub.case["room"], {}
    for name, last, state in (("done", ("bot", "message", "The order is placed."), "done"),
                              ("answered", ("bot", "status", ":white_check_mark: Sent."), None),
                              ("owner", ("owner", "message", "That settles it."), None),
                              ("running", ("bot", "message", "Working on it."), "working"),
                              ("open", ("bot", "message", "One reading is missing."), None)):
        top = stub.add(room, f"Case {name} thread.", author="owner", at=now - 2 * DAY)
        stub.add(room, last[2], author=last[0], kind=last[1], thread_key=top["thread_key"], at=now - 3600)
        if state:
            stub.states[(room, top["thread_key"])] = {"state": state, "by": "rule", "reason": "", "at": now - 3600}
        out[name] = top
    for cid in stub.channels:
        stub.floors[cid] = max((m["seq"] for m in stub.messages if m["channel"] == cid), default=0)
    return out


def test_active_now_lists_what_waits_or_moves_never_what_is_settled_and_the_count_matches(app):
    """One meaning of active: a done thread, one whose last line is his own
    act or an answered card's status, is not listed even with a message an
    hour ago; a running turn and an open thread the assistant answered last
    are. The strip's list, its count and the narrowed list are one number,
    and the app picks the same threads as the bot's rule."""
    from playwright.sync_api import expect
    kinds = {}

    def setup(stub):
        _seed(stub)
        kinds.update(_kinds(stub))
    page, stub, errors = open_at(app, 1187, 857, setup=setup)
    talk(page)
    listed = lambda: page.locator("#active .act").evaluate_all("(a) => a.map((x) => x.getAttribute('href'))")  # noqa: E731
    has = lambda hrefs, t: any(h.endswith(f"/{t['thread_key']}") for h in hrefs)  # noqa: E731
    # the strip holds the running and the open thread, never a settled one, and its count is its list
    held = lambda: (lambda hrefs: has(hrefs, kinds["running"]) and has(hrefs, kinds["open"]) and not any(  # noqa: E731
        has(hrefs, kinds[k]) for k in ("done", "answered", "owner")) and int(page.locator("#act-all .n").inner_text()) == len(hrefs))(listed())
    wait_for(held, msg="Active now holds what moves and nothing settled, and counts its list")
    count = len(listed())
    page.click("#act-all")
    expect(page.locator("#act-all")).to_have_attribute("aria-pressed", "true")
    wait_for(lambda: page.locator("#messages .trow").count(), equals=count)
    server = {(r["channel"], r["thread_key"]) for r in stub.everything()["active"]}
    wait_for(lambda: {tuple(x) for x in page.evaluate(
        "S.threads.get(EVERY).list.filter(isActive).map((p) => [p.channel, threadOf(p)])")} == server, msg="the app picks the bot's threads")
    assert not errors, errors


def test_the_app_reads_every_case_of_the_activity_table_as_the_bot_does(app):
    """tests/test_activity.py's table through the app's mirror (activity())."""
    import test_activity as A
    page, stub, errors = open_at(app, 1187, 857)
    for name, change, want in A.CASES:
        c = {**A.BASE, **change}
        row = {"posted_at": c["began_at"], "last_at": c["moved_at"], "reply_count": c["replies"],
               "last": {"author": c["last_author"], "kind": c["last_kind"], "outcome": c["last_outcome"], "at": c["moved_at"]},
               "kind": "message", "cards": [{"kind": "card", "card": {"actions": [{"label": "Send"}]}}] if c["live_card"] else []}
        wait_for(lambda: (page.evaluate("([p, st, now]) => activity(p, st, now)",
                                        [row, {"state": c["state"], "stale": c["stale"]}, A.NOW]) or None) == want, msg=name)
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
    expect(ex.locator(".f-detail")).to_contain_text("2 waiting · 2 unread")
    expect(page.locator("#explorer .ex-row", has_text="Example project").locator(".f-detail")).to_contain_text("1 waiting")
    page.keyboard.press("Escape")
    chip = page.locator(f"#channel-list .chip[data-room='{room}']")
    expect(chip.locator(".badge")).to_have_text("2")
    badges = page.locator(f"#messages .trow[data-channel='{room}'] .rline .badge")
    wait_for(lambda: sum(int(t) for t in badges.all_inner_texts()), equals=2)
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
    Active now narrowed, and a project's thread opened from Everything keep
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
                steps.append(("active now, narrowed", lambda: (L.go(page, f"#/{W.MAIN}"), L.talk(page), page.evaluate(
                    "Boolean($('act-all')) && getComputedStyle($('active')).display !== 'none' && $('act-all').click()"))))
        for name, step in steps:
            L.reset(page)
            if kb:
                page.set_viewport_size({"width": w, "height": h})
                page.evaluate(f"document.activeElement.blur(); __vv.height = {h}; __vv.dispatchEvent(new Event('resize'))")
            step()
            if kb:
                L.keyboard_up(page, size)
            found += [f"{L.size_id(size)} [{name}] {v}" for v in L.violations(page)]
        page.evaluate("S.actOnly = false")
    assert not found, f"{len(found)} breaks:\n  " + "\n  ".join(found)
    assert not errors, errors
