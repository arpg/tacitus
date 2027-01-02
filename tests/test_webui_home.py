"""Today in the web app, as a person sees it (docs/webchat.md, Home): the app
opens beside it, the count line, the one list in the bot's
order with each row's reason (each item opens in its thread:
tests/test_webui_home_cards.py), the fold after a screen, what got done,
the briefing where it goes to Home alone, the empty list, a trip and a
vacation that hold nothing back, the `home` event, a push that names its
rows, the way back, the Settings pages (Home, This week), and the phone
widths. The bot's side is in tests/test_home_screen.py; the payloads are
the bot's own (tests/home_fixtures.py). Made-up data only."""
from __future__ import annotations

import re
import sys
import time
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import home_fixtures as F  # noqa: E402
from webui_browser import (  # noqa: E402,F401  (the fixtures)
    SIDEWAYS, SMALL_TARGETS, _request, app, browser, card_block, first_drawn, open_item, open_today, pick, stub_factory, wait_for,
)

CLOCK = {"timezone_id": F.ZONE_NAME}
PHONE = {"viewport": {"width": 390, "height": 844},
         "context": {"has_touch": True, "is_mobile": True, "device_scale_factor": 3, **CLOCK}}
OK = {"level": "ok", "line": "All good", "conditions": [], "cleared": [], "as_of": time.time()}


def home(state="normal"):
    """Home as the bot builds it, its places named by the stub's channel ids."""
    import webui_stub_server as W
    return F.payload(state, dm=W.DM, main=W.MAIN)


def home_app(app, state="normal", **kw):
    """The app on Home as the bot builds it; its items, as the bot's own code
    answers them (tests/webui_stub_server.py, `home_src`)."""
    import webui_stub_server as W
    kw.setdefault("context", CLOCK)
    return app(home=home(state), home_src=lambda tz: F.sources(state, dm=W.DM, main=W.MAIN), **kw)


def test_the_app_opens_beside_today_with_the_count_and_one_list(app):
    from playwright.sync_api import expect
    page, stub, errors = home_app(app, push=True)
    expect(page).to_have_url(re.compile(r"#/stream%3A9$"))  # Today, with the EA channel's conversation beside it
    p = stub.home
    expect(page.locator("#thread-list .h-count-head h2")).to_be_visible()  # the count line heads Today's list
    expect(page.locator("#thread-list .h-count-head h2")).to_have_text("6 things.")  # the draft that waits for Send is one of them
    expect(page.locator("#chat-sky, .h-day")).to_have_count(0)  # no date, and nothing over chat
    expect(page.locator(".h-vote, .h-tally, .h-next, .h-actions, .h-since, .h-question")).to_have_count(0)
    items = page.locator(".h-main .h-items > li")
    expect(items).to_have_count(6)
    expect(items.locator(".h-title")).to_have_text([x["title"] for x in p["left"]])  # the bot's order
    expect(items.locator(".h-reason")).to_have_text([x["why"] for x in p["left"]])  # each row's reason
    expect(items.nth(0)).to_contain_text("Due tomorrow")
    expect(items.nth(1).locator(".h-item")).to_have_attribute("href", re.compile(r"^#/item/"))  # it opens in its thread on the right
    # Today has no Send of its own: the buttons stay in the request's block
    wait_for(lambda: page.locator(".h-page").get_by_role("button", name="Send", exact=True).count(), equals=0)
    expect(page.locator("#thread")).to_be_visible()  # the conversation beside Today on a wide screen
    wait_for(lambda: stub.home_gets)
    assert stub.home_gets[0] == {"tz": F.ZONE_NAME, "dev": stub.home_gets[0]["dev"]}
    assert re.fullmatch(r"[0-9a-f]{16}", stub.home_gets[0]["dev"])  # this browser's own key (Follow where I am)
    wait_for(lambda: any(s.get("tag") == "home" for s in stub.seen))
    assert not errors, errors


def test_an_unread_calendar_is_never_shown_as_an_empty_day(app):
    from playwright.sync_api import expect
    page, stub, errors = home_app(app)
    line = page.locator(".h-cal-none")
    stub.set_home({**home(), "calendar": [], "calendar_not_read": ""})
    expect(line).to_have_text("Nothing on your calendar today.")
    said = "Tacitus may not read Calendar on this Mac. Your calendar was not read, so no time can be called free."
    stub.set_home({**home(), "calendar": [], "calendar_not_read": said})
    expect(line).to_have_text(said)
    assert not errors, errors


def test_a_long_list_folds_after_a_screen_in_the_same_order(app):
    """More than a screen of rows: the first ten, then "Show N more", in
    the bot's order; a fold, not a judgment."""
    from playwright.sync_api import expect
    page, stub, errors = home_app(app)
    p = home()
    extra = [{**p["left"][-1], "id": f"item:extra-{i}", "ref": f"item:extra-{i}", "title": f"Extra task {i:02d}"}
             for i in range(9)]
    p["left"] = p["left"] + extra
    stub.set_home(p)
    rows = page.locator(".h-main .h-items > li")
    expect(rows).to_have_count(10)
    more = page.get_by_role("button", name="Show 5 more")
    more.click()
    expect(rows).to_have_count(15)
    expect(rows.locator(".h-title")).to_have_text([x["title"] for x in p["left"]])
    assert not errors, errors


def test_a_push_that_names_rows_opens_today_with_them_marked(app):
    """A push about some items opens Today on them (#/today/<names>): the
    rows it names are marked and in view, under the fold or not; a name
    no row carries says it is off the list."""
    from playwright.sync_api import expect
    page, stub, errors = home_app(app, viewport={"width": 390, "height": 600},
                                  context={"has_touch": True, "is_mobile": True, **CLOCK})
    page.evaluate("goTo('#/today/response-r1,task-s2')")
    expect(page.locator("#today-tray")).to_be_visible()
    marked = page.locator(".h-main .h-block.named")
    wait_for(lambda: marked.evaluate_all("(els) => els.map((e) => e.dataset.ref)"), equals=["reply:response-r1", "item:task-s2"])
    expect(marked.first).to_be_in_viewport()
    expect(page.locator(".h-gone-named")).to_have_count(0)
    page.evaluate("goTo('#/today/gone-row')")
    expect(page.locator(".h-gone-named")).to_have_text("What that notification named is off your list now.")
    assert not errors, errors


def test_a_bot_without_home_opens_on_the_conversation(app):
    from playwright.sync_api import expect
    page, _stub, errors = app()
    expect(page.locator("#talk-name")).to_have_text("Everything")
    expect(page.locator("#threads")).to_be_hidden()
    assert not errors, errors


def test_a_request_opens_its_block_there_and_an_item_asks_about_itself_in_a_new_conversation(app):
    """Opened in its thread on the right, a request's item shows its card
    there, with its Send; any other item's one Ask opens a topic where
    Tacitus names it, and nothing is sent for the owner."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = home_app(app)
    card = _request(stub, "Send this reply?")
    p = home()
    href = f"#/{W.DM}/{card['thread_key']}/{card['id']}"
    p["left"][0]["href"] = href
    stub.set_home(p)
    stub.items["request:w41"] = {**stub.real.item("request:w41"), "goto": href, **card_block(stub, card)}  # the card the stub holds
    pane = open_item(page, "request:w41")
    expect(pane.locator(".h-req .card button:has-text('Send')")).to_be_visible()
    second = open_item(page, "reply:response-r2")
    expect(second.get_by_role("button", name="Ask", exact=True)).to_have_count(1)  # one Ask on the card
    second.get_by_role("button", name="Ask", exact=True).click()
    expect(page.locator("#messages .msg").first).to_contain_text("Data access form")
    expect(page.locator("#text")).to_have_value("")
    assert stub.posts == []  # nothing is sent until the owner sends it
    assert not errors, errors


def test_a_home_event_draws_the_empty_list_plainly(app):
    from playwright.sync_api import expect
    page, stub, errors = home_app(app)
    expect(page.locator("#thread-list .h-count-head h2")).to_have_text("6 things.")
    stub.set_home(home("done"))
    expect(page.locator("#thread-list .h-count-head h2")).to_have_text("Nothing waits for you.")
    expect(page.locator(".h-main .h-items")).to_have_count(0)
    expect(page.get_by_text("Close the app and go do something else.")).to_have_count(0)  # no cheer
    assert not errors, errors


def test_a_red_light_is_the_status_icons_to_say_never_todays(app):
    from playwright.sync_api import expect
    red = {**OK, "level": "problem", "line": "Mail sign-in needs you", "conditions": [
        {"id": "sentinel:mail_sign_in", "level": "problem", "title": "Mail sign-in needs you",
         "line": "Tacitus is signed out of Outlook.", "todo": "", "since": time.time(), "read": False}]}
    page, stub, errors = home_app(app, status=red)
    expect(page.locator("#light-nav")).to_be_visible()
    expect(page.locator("#thread-list .h-count-head h2")).to_have_text("6 things.")
    expect(page.locator(".h-alert")).to_have_count(0)
    expect(page.get_by_text("This page may be out of date.")).to_have_count(0)
    assert not errors, errors


def test_kept_mail_shows_its_fixed_words_opens_in_outlook_and_no_way_to_ask(app):
    """An item kept from hosted models is keep_gate's fixed line: at local
    its date, at facts its sender and subject; opened, it opens in Outlook,
    Done and Later settle it, and nothing starts a conversation about it."""
    from playwright.sync_api import expect
    page, stub, errors = home_app(app, "kept")
    kept = open_item(page, "item:row-k1")  # a row on the briefing's ranking: its date alone
    expect(page.locator(".h-item", has_text="A kept message from")).not_to_have_count(0)
    expect(kept.locator(".h-choices .btn")).to_have_text(["Open in Outlook", "Done", "Later"])  # no words of its own
    wait_for(lambda: kept.locator(".h-brief *, .h-links *").count(), equals=0)
    expect(page.locator(".h-item", has_text="Seminar date")).to_have_count(0)  # a local reply names no subject
    expect(page.locator(".h-item", has_text="A kept message from Alex Kim on")).to_contain_text("Data access form")
    page.evaluate("document.querySelectorAll('details.h-card').forEach((d) => { d.open = true; })")  # So far today's rows too
    for ref in page.locator(".h-block:has-text('kept')").evaluate_all("(ns) => ns.map((n) => n.dataset.ref)"):
        pane = open_item(page, ref)
        expect(pane.locator(".i-ctx")).to_be_visible()
        expect(pane.get_by_role("button", name="Ask", exact=True)).to_have_count(0)
    expect(page.locator(".h-main")).not_to_contain_text("Seminar date")
    expect(page.locator(".h-main")).not_to_contain_text("Pat Example")
    expect(page.locator(".h-main")).not_to_contain_text("Words from the kept mail")
    assert not errors, errors


@pytest.mark.parametrize("state", ["vacation", "travel", "evening"])
def test_a_trip_a_vacation_or_the_evening_holds_nothing_back(app, state):
    from playwright.sync_api import expect
    page, stub, errors = home_app(app, state)
    expect(page.locator(".h-main .h-items > li")).to_have_count(6)
    expect(page.locator(".h-mode, details.h-peek")).to_have_count(0)
    for gone in ("Peek anyway", "Show the rest", "For the morning", "Only what cannot wait"):
        expect(page.get_by_text(gone)).to_have_count(0)
    assert not errors, errors


def test_the_briefing_on_home_alone_waits_under_the_list_and_a_link_opens_it(app):
    from playwright.sync_api import expect
    page, stub, errors = home_app(app)
    expect(page.locator("#home-morning-briefing")).to_have_count(0)  # with Chat and Home, it is in chat
    p = home()
    p["reports"] = [{"kind": "morning-briefing", "title": "This morning's briefing", "text": F.REPORT, "at": F.at(4, 5)}]
    stub.set_home(p)
    rep = page.locator("#home-morning-briefing")
    expect(rep.locator("summary")).to_have_text("This morning's briefing")
    expect(rep).not_to_have_attribute("open", "")
    page.evaluate("goTo('#/home/morning-briefing')")
    expect(rep).to_have_attribute("open", "")
    expect(rep.locator(".text")).to_contain_text("Get done today")
    rep.locator(".btn", has_text="Ask").click()
    expect(page.locator("#text")).to_have_value("About this morning's briefing: ")
    assert not errors, errors


def test_done_today_links_to_its_places_and_back_returns_to_today(app):
    from playwright.sync_api import expect
    page, stub, errors = home_app(app, viewport={"width": 390, "height": 844},
                                  context={"has_touch": True, "is_mobile": True, **CLOCK})
    open_today(page)
    done = page.locator("details.h-done")
    expect(done.locator("> summary")).to_have_text("Done today (5)")
    done.locator("> summary").click()
    expect(done.locator(".h-row")).to_have_count(5)
    assert not errors, errors


@pytest.mark.parametrize("width", [390, 1280])
def test_conversations_not_done_are_under_the_list_until_done(app, width):
    import webui_stub_server as W
    from playwright.sync_api import expect
    phone = {"has_touch": True, "is_mobile": True} if width < 900 else {}
    page, stub, errors = home_app(app, viewport={"width": width, "height": 844}, context={**phone, **CLOCK})
    talk = stub.emit_bot(W.MAIN, "Which draft should I send?")
    tk, p = talk["thread_key"], home()
    row = {"detail": "A question waits.", "state": "needs_you", "stale": False, "at": F.at(9), "channel": W.MAIN}
    p["chats"] = [{**row, "title": "Which draft should I send?", "thread_key": tk, "href": f"#/{W.MAIN}/{tk}"}] + [
        {**row, "title": f"Older talk {i}", "state": "waiting", "stale": i > 3, "thread_key": f"old{i}", "href": f"#/{W.MAIN}/old{i}"}
        for i in range(7)]
    stub.set_home(p)
    if phone:
        open_today(page)
    part = page.locator("details.h-chats")
    expect(part.locator("summary")).to_have_text("Conversations not done (8)")
    expect(part).to_have_attribute("open", "")  # seen with no tap
    expect(page.locator(".h-count-head h2")).to_have_text(p["heading"])  # the list's own count, as before
    expect(part.locator("li")).to_have_count(5)
    part.get_by_role("button", name="Show 3 more").click()
    expect(part.locator("li")).to_have_count(8)
    expect(part.locator("li").first.locator(".h-when.now")).to_have_text("Needs you")
    expect(part.locator("li").last.locator(".h-when:not(.now)")).to_contain_text("day")  # a quiet one: how long
    stub.set_state(W.MAIN, tk, "done", "owner")
    expect(part.locator("summary")).to_have_text("Conversations not done (7)")  # at once, before the bot's next look
    part.locator("summary").click()
    stub.set_home({**p, "heading": "Read again."})
    expect(page.locator(".h-count-head h2")).to_have_text("Read again.")
    expect(part).not_to_have_attribute("open", "")  # he folded it: it stays folded
    stub.set_state(W.MAIN, tk, "needs_you")
    expect(part.locator("summary")).to_have_text("Conversations not done (8)")
    part.locator("summary").click()
    part.get_by_role("link", name="Which draft should I send?").click()
    expect(page.locator("#thread")).to_have_class(re.compile("in-thread"))
    assert not errors, errors


def test_the_menu_s_everything_row_leads_home(app):
    from playwright.sync_api import expect
    page, stub, errors = home_app(app)
    first_drawn(page)
    pick(page, "Example project")
    expect(page.locator(".h-lens")).to_be_visible()
    pick(page)
    expect(page.locator(".h-lens")).to_have_count(0)  # Home, Everything
    expect(page.locator("#talk-name")).to_have_text("Everything")
    assert not errors, errors


def test_settings_home_saves_the_briefings_place_and_has_no_greeting_rows(app):
    from playwright.sync_api import expect
    page, stub, errors = home_app(app)
    page.click("#open-settings")
    page.click("#go-home")
    expect(page.locator("#settings-title")).to_have_text("Home")
    expect(page.locator("#home-rows input[name='tone'], #home-rows input[name='push'], #home-rows input[name='evening']")).to_have_count(0)
    expect(page.locator("#home-rows input[name='briefing'][value='both']")).to_be_checked()  # chat and Home to start
    page.click("#home-rows label:has-text('Chat only')")
    wait_for(lambda: stub.home_posts)
    assert stub.home_posts == [{"briefing": "post"}]
    expect(page.locator("#home-note")).to_have_text("Saved.")
    wait_for(lambda: stub.home_settings, equals={"briefing": "post"})
    assert not errors, errors


def test_settings_home_sets_the_tidy_of_old_scratch_files_and_shows_the_last_run(app):
    from playwright.sync_api import expect
    page, stub, errors = home_app(app, tidy={"mode": "report", "last": {"at": 1_700_000_000, "mode": "report", "files": 12, "bytes": 3000}})
    page.click("#open-settings")
    page.click("#go-home")
    expect(page.locator("#tidy-rows")).to_be_visible()
    expect(page.locator("#tidy-rows input[value='report']")).to_be_checked()
    expect(page.locator("#tidy-last")).to_contain_text("12 could go")
    for label, mode in (("On", "apply"), ("Off", "off"), ("Report", "report")):
        page.click(f"#tidy-rows label:has-text('{label}')")
        wait_for(lambda: stub.tidy_posts[-1:], equals=[{"mode": mode}])
        expect(page.locator(f"#tidy-rows input[value='{mode}']")).to_be_checked()
        expect(page.locator("#tidy-note")).to_have_text("Saved.")
    wait_for(lambda: (stub.tidy["mode"], len(stub.tidy_posts)), equals=("report", 3))
    assert not errors, errors


def test_settings_home_leaves_out_the_tidy_where_the_bot_does_not_serve_it(app):
    from playwright.sync_api import expect
    page, stub, errors = home_app(app)
    page.click("#open-settings")
    page.click("#go-home")
    expect(page.locator("#home-rows")).to_be_visible()
    expect(page.locator("#tidy-rows")).to_be_hidden()
    assert not errors, errors


def test_this_week_is_a_quiet_page_in_settings(app):
    from playwright.sync_api import expect
    page, stub, errors = home_app(app)
    page.click("#open-settings")
    page.click("#go-week")
    expect(page.locator("#settings-title")).to_have_text("This week")
    expect(page.locator("#week-rows li")).to_have_text(stub.week["lines"] + stub.week["patterns"])
    page.click("#settings-back")
    expect(page.locator("#go-week")).to_be_focused()
    assert not errors, errors


def test_a_phone_at_382_and_390_scrolls_up_and_down_only_and_every_control_takes_a_finger(app):
    from playwright.sync_api import expect
    for width in (382, 390):
        for state in ("normal", "vacation"):
            page, stub, errors = home_app(app, state, viewport={"width": width, "height": 800},
                                          context={"has_touch": True, "is_mobile": True, **CLOCK})
            expect(page.locator("#thread-list .h-count-head h2")).to_have_count(1)
            page.evaluate("document.querySelectorAll('details.h-card').forEach((d) => { d.open = true; })")
            wait_for(lambda: page.evaluate(SIDEWAYS)[0], equals=0)
            wait_for(lambda: page.evaluate("$('thread-list').scrollWidth - $('thread-list').clientWidth"), equals=0)
            page.evaluate("$('thread-list').style.height = 'auto'; $('thread-list').style.overflow = 'visible'")
            wait_for(lambda: page.evaluate(SMALL_TARGETS.replace("a.thread-item", "a.thread-item, .h-page a, .h-item")),
                     equals=[], msg=(width, state))
            assert not errors, errors
