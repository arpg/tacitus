"""The places' names and their small controls on Home beside the
conversation (docs/webchat.md, Home beside the conversation): a project
room shown by its project's name wherever the app names it, the digests'
menu on To read, Earlier's filters, and Done with the conversations Still
open folds. At the owner's widths (382, 594, 669 and 951, a folded phone)
and a computer's, in light and dark where colour matters. Made-up data
only."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import home_fixtures as F  # noqa: E402
from test_webui_beside import WIDTHS, open_at, talk_open  # noqa: E402
from webui_browser import (  # noqa: E402,F401  (the fixtures)
    SIDEWAYS, SMALL_TARGETS, app, browser, settled, stub_factory, wait_for,
)

PLAIN = {"id": "r9", "name": "ea-field-trip", "kind": "room", "archived": False, "color": "#16E7CF"}  # no project


def _plain_room(stub):
    stub.channels[PLAIN["id"]] = dict(PLAIN)


@pytest.mark.parametrize("width", list(WIDTHS))
def test_a_project_room_is_named_by_its_project_wherever_the_app_names_it(app, width):
    """The colours, Home narrowed to the project, the conversation's header,
    the box, the tag's list and More show the project's name, as Home's
    items do; a room with no project shows its own name with no "ea-"."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = open_at(app, width, setup=_plain_room)
    expect(page.locator("#channel-list .chip .c-name")).to_have_text(["Everything", "Example project", "field-trip"])
    talk_open(page)
    page.click("#tag")
    expect(page.locator("#tag-box .sheet-item")).to_have_text(["No project", "Example project", "field-trip", "New project"])
    page.locator("#tag-box").get_by_role("button", name="Example project").click()
    expect(page.locator("#text")).to_have_attribute("placeholder", "Message Example project")
    page.goto(page.url.split("#")[0] + f"#/{W.ROOM}")
    expect(page.locator(".h-lens .h-greet")).to_have_text("Example project")
    expect(page.locator("#talk-name")).to_have_text("Example project")
    page.goto(page.url.split("#")[0] + f"#/{PLAIN['id']}")
    expect(page.locator("#talk-name")).to_have_text("field-trip")
    page.click("#all-rooms")
    expect(page.locator("#room-menu .sheet-item.room")).to_have_text(["Example project", "field-trip", "old-project"])
    page.keyboard.press("Escape")
    wait_for(lambda: page.evaluate(SIDEWAYS), equals=[0, 0])
    assert not errors, errors


def test_find_names_a_project_by_its_name_and_finds_it_by_either_and_never_lists_the_dm(app):
    """Find's places show a project room by its project's name and find it
    by that name or the room's; the DM, whose cards are on Home, is no place."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = open_at(app, 1280, setup=lambda stub: stub.channels[W.ROOM].update(
        project={"id": "example-project", "name": "Ocean sensors paper"}))
    page.click("#search-open")
    expect(page.locator("#find-list")).to_contain_text("Ocean sensors paper")
    expect(page.locator("#find-list")).not_to_contain_text("Action requests")
    for words in ("ocean sens", "example-project"):  # the project's name, the room's
        page.fill("#find-q", words)
        expect(page.locator("#find-list .f-title").first).to_have_text("Ocean sensors paper")
    assert not errors, errors


@pytest.mark.parametrize("width", list(WIDTHS))
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_digests_menu_on_to_read_mutes_and_unmutes_them(app, width, scheme):
    """To read's heading has a menu: the sheet a colour's menu uses, named
    Mail digests, with Unmute while the digests are muted (as they start)
    and Mute after; each press is the room's own mute route. On a touch
    screen the button is a finger's 44px."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = open_at(app, width, scheme)
    stub.emit_bot(W.DIGEST, ":newspaper: Your morning digest: two worth a look.")
    menu = page.locator(".h-read .h-read-menu")
    expect(menu).to_have_attribute("aria-label", "Mail digests: options")
    menu.click()
    sheet = page.locator("#room-menu")
    expect(sheet.locator("h2")).to_have_text("Mail digests")
    expect(sheet).not_to_contain_text("Rename")
    sheet.get_by_role("button", name="Unmute").click()
    wait_for(lambda: stub.room_changes[-1], equals={"id": W.DIGEST, "muted": False})
    expect(sheet).to_be_hidden()
    menu.click()
    sheet.get_by_role("button", name="Mute").click()
    wait_for(lambda: stub.room_changes[-1], equals={"id": W.DIGEST, "muted": True})
    expect(sheet).to_be_hidden()
    wait_for(lambda: page.evaluate(SIDEWAYS), equals=[0, 0])
    if width < 1000:
        settled(page)
        wait_for(lambda: page.evaluate(SMALL_TARGETS), equals=[])
    assert not errors, errors


@pytest.mark.parametrize("width", [382, 669, 1280])
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_earlier_filters_its_topics_by_their_sticker_or_unread(app, width, scheme):
    """Under Earlier's box: All, Unread, Needs you, Waiting and Done, as the
    old thread list had them; a filter with nothing in it says so, and the
    words still narrow what it shows."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = open_at(app, width, scheme)
    talk_open(page)
    page.click("#earlier")
    by = page.locator("#earlier-by .chip-f")
    expect(by).to_have_text(["All", "Unread", "Needs you", "Waiting", "Done"])
    expect(by.first).to_have_attribute("aria-pressed", "true")
    rows = page.locator("#earlier-list .thread-item")
    expect(rows.first).to_be_visible()
    keys = lambda: page.evaluate("[...document.querySelectorAll('#earlier-list .thread-item')].map((a) => a.dataset.thread)")  # noqa: E731
    want = {state: {tk for (ch, tk), st in stub.states.items() if st["state"] == state and ch in (W.MAIN, W.SCHED)}
            for state in ("waiting", "done")}
    by.get_by_text("Waiting").click()
    expect(by.get_by_text("Waiting")).to_have_attribute("aria-pressed", "true")
    wait_for(lambda: set(keys()), equals=want["waiting"])
    expect(page.locator("#earlier-list .sticker").first).to_have_text("Waiting")
    by.get_by_text("Done").click()
    wait_for(lambda: set(keys()), equals=want["done"])
    by.get_by_text("Unread").click()
    wait_for(lambda: keys(), equals=[W.WEEKLY])  # its two replies are unread
    page.fill("#earlier-q", "nothing has these words")
    expect(page.locator("#earlier-list .empty")).to_have_text("No topic has those words.")
    page.fill("#earlier-q", "")
    for tk in want["done"]:
        stub.set_state(W.MAIN if any(ch == W.MAIN and t == tk for ch, t in stub.states) else W.SCHED, tk, "needs_you")
    by.get_by_text("Done").click()
    expect(page.locator("#earlier-list .empty")).to_have_text("No topic here is done.")
    by.get_by_text("All").click()
    expect(rows.first).to_be_visible()
    wait_for(lambda: page.evaluate(SIDEWAYS), equals=[0, 0])
    if width < 1000:
        settled(page)
        wait_for(lambda: page.evaluate(SMALL_TARGETS), equals=[])
    assert not errors, errors


def _still_open(stub):
    """Home with Still open folded at its foot: two conversations whose
    question is older than the wait and one row."""
    import webui_stub_server as W
    p = F.payload("normal", dm=W.DM, main=W.MAIN)
    talks = [m for m in stub.messages if m["channel"] == W.MAIN and m["author"] == "bot" and m["kind"] == "message"][:2]
    held = []
    for i, m in enumerate(talks):
        ref = f"thread:{W.MAIN}:{m['thread_key']}"
        held.append({**p["left"][1], "id": ref, "ref": ref, "kind": "conversation", "label": "Answer needed",
                     "title": f"An old question {i + 1}", "detail": "", "urgency": "calm", "due": None,
                     "href": f"#/{W.MAIN.replace(':', '%3A')}/{m['thread_key'].replace(':', '%3A').replace('%20', '%2520')}"})
    held.append({**p["left"][2], "title": "A row seen before"})
    p["held"] = held
    p["fold"] = {"summary": f"Still open ({len(held)})", "label": "Still open",
                 "line": "Nothing new on these since you saw them. Each comes back when something changes, or in a week."}
    return p, talks


@pytest.mark.parametrize("width", [382, 1280])
def test_still_open_s_conversations_are_done_with_one_tap_asked_once(app, width):
    """Still open, at Home's foot, has Done with the N conversations where
    it folds two or more: asked once, then each conversation is done as its
    own Done would mark it; nothing goes when the owner says no."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = open_at(app, width)
    p, talks = _still_open(stub)
    stub.set_home(p)
    page.locator(".h-peek > summary").click()
    done = page.locator("#done-talks")
    expect(done).to_have_text("Done with the 2 conversations")
    page.once("dialog", lambda d: d.dismiss())
    done.click()
    page.wait_for_timeout(300)  # proving nothing happens: the owner said no
    assert stub.state_posts == []
    asked = []
    page.once("dialog", lambda d: asked.append(d.message) or d.accept())
    done.click()
    wait_for(lambda: sorted((s["thread_key"], s["state"]) for s in stub.state_posts),
             equals=sorted((m["thread_key"], "done") for m in talks))
    assert asked == ["Done with these 2 conversations? They leave Home. Nothing is sent or deleted."]
    wait_for(lambda: [stub.states[(W.MAIN, m["thread_key"])]["state"] for m in talks], equals=["done", "done"])
    assert not errors, errors
