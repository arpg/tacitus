"""The status light in the web app, as a person sees it (docs/webchat.md,
Status light): the light per level with its shape and words, the tooltip
under a mouse and the keyboard, the sheet with its conditions, details,
Got it and the history (an entry still so, one that cleared, a report
with its details, the changes), the quiet mark for what came and went
and its end once the sheet opens, the health room reached from the sheet
in debug mode, a device that may not open the details, the live `light`
event, the connection the light carries, the sheet a notification opens,
and a phone's top bar at 382 px with nothing overlapping. The bot's side
is in tests/test_status_light.py; the fixtures are tests/webui_browser.py's.
Made-up data only."""
from __future__ import annotations

import re
import sys
import time
from pathlib import Path

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
from webui_browser import (  # noqa: E402,F401  (the fixtures)
    PHONE, SIDEWAYS, SMALL_TARGETS, app, browser, first_drawn, stub_factory, wait_for,
)

NOW = time.time()
OK = {"level": "ok", "line": "All good", "conditions": [], "history": [], "news": 0, "as_of": NOW}
SIGN_IN = {"id": "sentinel:mail_sign_in", "level": "problem", "title": "Mail sign-in needs you",
           "line": "Tacitus is signed out of Outlook, so it cannot read or send mail.",
           "todo": "Sign in to Outlook again on Tacitus's computer. The details say how.",
           "since": NOW - 3 * 3600, "read": False}
SLOW = {"id": "mail-service", "level": "warn", "title": "Outlook is not answering",
        "line": "Outlook is not answering, so mail is not read for now.",
        "todo": "Nothing to do. Tacitus keeps trying.", "since": NOW - 600, "read": False}
NOTICE = {"id": "notice:4", "level": "warn", "title": "A setting changed",
          "line": "Tacitus's helper changed one of the files that guide its later work.",
          "todo": "Read the change in the details. Tap Got it when you have read it.",
          "todo_away": "Read the change in the details. To clear this, open Tacitus on your own network.",
          "since": NOW - 3600, "read": True}
DRIVE = {"id": "drive", "level": "warn", "title": "Google Drive is not connected",
         "line": "Tacitus cannot open the Google Drive files your mail links to.",
         "todo": "Tap Connect, and Tacitus sends you a link to sign in.", "since": NOW - 86400,
         "read": False, "action": {"label": "Connect", "say": "connect Google Drive"}}
LOCAL = {"id": "local", "level": "warn", "title": "Your own AI model is not answering",
         "line": "Your own AI model is not answering, so the work it does for you waits.",
         "todo": "If it lasts, that server needs a look. To keep that work going, tap Open Models.",
         "todo_away": "If it lasts, that server needs a look. To change this, open Tacitus on your own network.",
         "since": NOW - 900, "read": False, "action": {"label": "Open Models", "settings": "routing"}}
HISTORY = [
    {"key": f"sentinel:mail_sign_in@{int(NOW - 3 * 3600)}", "id": "sentinel:mail_sign_in", "level": "problem",
     "title": "Mail sign-in needs you", "line": SIGN_IN["line"], "since": NOW - 3 * 3600, "until": None, "how": "",
     "changes": [], "details": True},
    {"key": "event:7", "id": "event:7", "level": "info", "title": "Nightly look at open items",
     "line": "Tacitus went through the open items overnight.", "since": NOW - 5400, "until": NOW - 5400,
     "how": "event", "changes": [], "details": True},
    {"key": f"sentinel:cron_heartbeat@{int(NOW - 7200 - 3600)}", "id": "sentinel:cron_heartbeat", "level": "problem",
     "title": "Scheduled work stopped", "line": "", "since": NOW - 10800, "until": NOW - 3600, "how": "fixed",
     "changes": [{"at": NOW - 7200, "what": "back", "level": "problem", "title": "Scheduled work stopped",
                  "cleared": NOW - 7500}]},
]
CLEARED = HISTORY[1:]


def summary(*conds, cleared=(), news=0):
    rank = ["ok", "warn", "problem"]
    level = max((c["level"] for c in conds), key=rank.index, default="ok")
    line = "All good" if not conds else conds[0]["title"] if len(conds) == 1 else f"{len(conds)} things need a look"
    return {"level": level, "line": line, "conditions": list(conds), "history": list(cleared), "news": news,
            "as_of": NOW}


def _shape(page, sel):
    return page.evaluate(f"[...document.querySelector('{sel}').querySelectorAll('svg > *')]"
                         ".map((e) => e.tagName + '.' + e.getAttribute('class')).join(' ')")


def test_the_light_says_each_level_in_shape_and_words_and_follows_the_bot(app):
    """All good is a grey ringed check, a warning a triangle in the ink, a
    problem a red filled circle with a mark; the label says the bot's line.
    A `light` event redraws it. The light carries the connection: the dot leaves while it shows, it pulses
    while the stream opens again, and a stream that stays down leaves a
    dashed ring that says it cannot know."""
    from playwright.sync_api import expect
    page, stub, errors = app(status=summary())
    light = page.locator("#light-nav")
    expect(light).to_have_attribute("aria-label", "Status: All good")
    expect(light).to_have_class("icon light-btn lv-ok")
    wait_for(lambda: _shape(page, "#light-nav"), equals="circle.ring path.ink")
    expect(page.locator(".light-btn")).to_have_count(1)  # one light, in the top bar
    expect(page.locator("#live")).to_be_hidden()  # no green dot beside it: the light says the connection
    stub.set_status(summary(SLOW))
    expect(light).to_have_attribute("aria-label", "Status: Outlook is not answering")
    wait_for(lambda: _shape(page, "#light-nav"), equals="path.fill path.mark circle.mark")
    stub.set_status(summary(SIGN_IN, SLOW))
    expect(light).to_have_attribute("aria-label", "Status: 2 things need a look")
    expect(light).to_have_class("icon light-btn lv-problem")
    wait_for(lambda: _shape(page, "#light-nav"), equals="circle.fill path.mark circle.mark")
    assert not errors, errors
    page.evaluate("setLive.grace = 60000; setLive('down')")  # reopening, inside the dot's grace
    expect(light).to_have_class("icon light-btn lv-problem wait")
    expect(light).to_have_attribute("aria-label", "Status: 2 things need a look. Reconnecting on your own network...")
    page.evaluate("setLive('on')")
    expect(light).to_have_class("icon light-btn lv-problem")
    page.evaluate("setLive.grace = 200")
    stub.drop_streams(refuse=2)
    expect(light).to_have_class("icon light-btn lv-unknown", timeout=5000)
    expect(light).to_have_attribute("aria-label", "Status: Not connected, so Tacitus cannot say")
    light.click()
    expect(page.locator("#status-head")).to_contain_text("Trying again on your own network.")
    page.keyboard.press("Escape")
    expect(light).to_have_class("icon light-btn lv-problem", timeout=15000)  # back, and read again


def test_the_tooltip_shows_under_a_mouse_and_the_keyboard(app):
    from playwright.sync_api import expect
    page, stub, errors = app(status=summary(SIGN_IN, SLOW))
    tip = page.locator("#light-nav-tip")
    first_drawn(page)  # the light is drawn and the stream's reads are in: no redraw lands between a step and its check
    expect(page.locator("#light-nav")).to_be_visible()
    expect(tip).to_be_hidden()
    page.hover("#light-nav")
    expect(tip).to_be_visible()
    expect(tip).to_contain_text("2 things need a look")
    expect(tip.locator("span .lv")).to_have_count(2)
    expect(tip).to_contain_text("Mail sign-in needs you")
    page.mouse.move(900, 600)
    expect(tip).to_be_hidden()

    def tabbed_in():
        """Focus by the keyboard: a Tab onto the button shows the tip (a focus by script alone is not
        focus-visible). The key press is asked again until the tip shows, since where Shift+Tab goes
        depends on what the page has drawn by then."""
        page.focus("#light-nav")
        page.keyboard.press("Shift+Tab")
        page.keyboard.press("Tab")
        return tip.is_visible()
    wait_for(tabbed_in, msg="the tip shows when the keyboard focuses the light")
    assert not errors, errors


def test_the_sheet_lists_each_condition_opens_its_details_and_keeps_them_through_a_redraw(app):
    """A press opens the sheet: the conditions in plain words, since when,
    what to do, Details folded until opened (the bot's detail and log lines,
    Copy); Got it ends a notice in the history; an action posts its words
    in a new Ask Tacitus conversation. A `light` event redraws the open
    sheet and an opened Details stays open."""
    from playwright.sync_api import expect
    page, stub, errors = app(status=summary(SIGN_IN, NOTICE, DRIVE, cleared=CLEARED))
    stub.status_details["sentinel:mail_sign_in"] = {
        "id": "sentinel:mail_sign_in", "detail": "Sentinel check mail_sign_in: Outlook sign-in is GONE",
        "log": ["2026-11-18T17:40:01Z PROBLEM mail_sign_in: Outlook sign-in is GONE"], "log_from": "sentinel.log"}
    page.click("#light-nav")
    sheet = page.locator("#status")
    expect(sheet).to_be_visible()
    expect(page.locator("#status-head")).to_contain_text("3 things need a look")
    conds = sheet.locator(".cond")
    expect(conds).to_have_count(3)
    first = conds.nth(0)
    expect(first).to_have_attribute("data-level", "problem")
    expect(first).to_contain_text("Tacitus is signed out of Outlook")
    expect(first).to_contain_text("Since ")
    expect(first.locator("pre")).to_have_count(0)
    first.locator("summary").click()
    expect(first.locator("pre").first).to_have_text("Sentinel check mail_sign_in: Outlook sign-in is GONE")
    expect(first.locator("pre").nth(1)).to_contain_text("PROBLEM mail_sign_in")
    expect(first.get_by_role("button", name="Copy")).to_be_visible()
    expect(sheet.locator("#status-history")).to_contain_text("Scheduled work stopped")
    stub.set_status(summary(SIGN_IN, NOTICE, DRIVE, SLOW, cleared=CLEARED))
    expect(conds).to_have_count(4)
    expect(sheet.locator('.cond[data-id="sentinel:mail_sign_in"] details')).to_have_attribute("open", "")
    # where Got it is drawn, the card's words name it
    expect(sheet.locator('.cond[data-id="notice:4"] .cond-todo')).to_have_text(NOTICE["todo"])
    sheet.locator('.cond[data-id="notice:4"]').get_by_role("button", name="Got it").click()
    wait_for(lambda: stub.status_reads == ["notice:4"])
    expect(sheet.locator('.cond[data-id="notice:4"]')).to_have_count(0)
    expect(sheet.locator("#status-history li").first).to_contain_text("A setting changed")
    expect(sheet.locator("#status-history li").first).to_contain_text("You marked it seen")
    sheet.locator('.cond[data-id="drive"]').get_by_role("button", name="Connect").click()
    wait_for(lambda: [p for p in stub.posts if p.get("text") == "connect Google Drive"])
    wait_for(lambda: stub.post_taps[-1] is True)        # a tap's canned text: never his typed words (owner_words)
    expect(sheet).to_be_hidden()
    assert not errors, errors


def test_the_history_says_what_since_when_how_long_and_how_it_ended(app):
    """The history lists, newest first, a condition still so (since when,
    and how long it has lasted), a report at its time with its line and its
    text in Details, and a condition that came back and then cleared (its
    times, how long, that it cleared, and when it came back)."""
    from playwright.sync_api import expect
    page, stub, errors = app(status=summary(SIGN_IN, cleared=HISTORY))
    stub.status_details["event:7"] = {"id": "event:7", "detail": "Reconcile: 12 rows in 3 groups.", "log": [],
                                      "log_from": ""}
    page.click("#light-nav")
    items = page.locator("#status-history-list > li")
    expect(items).to_have_count(3)
    expect(page.locator("#status-history h3")).to_have_text("History")
    expect(items.nth(0)).to_contain_text("Mail sign-in needs you")
    expect(items.nth(0)).to_contain_text("Still so after 3 hours.")
    expect(items.nth(1)).to_contain_text("Nightly look at open items")
    expect(items.nth(1)).to_contain_text("Tacitus went through the open items overnight.")
    expect(items.nth(1).locator(".lv-info")).to_have_count(1)
    items.nth(1).locator("summary").click()
    expect(items.nth(1).locator("pre").first).to_have_text("Reconcile: 12 rows in 3 groups.")
    # one true sequence: since when, when it cleared and came back, how long, that it cleared again
    # A time is "9:09 PM", or "Sun 9:09 PM" once it falls on an earlier day
    # (the hours after midnight).
    t = r"(?:[A-Z][a-z]{2} )?\S+ \S+"
    expect(items.nth(2).locator(".s-key").first).to_have_text(re.compile(
        rf"^{t} to {t}, 2 hours\. It cleared at {t} and came back at {t}\. It cleared again\.$"))
    expect(items.nth(2)).not_to_contain_text("it came back")  # no line of its own beside it
    # a server from before the record of a clear: the return alone; three or more: how many, and the last
    old = f"histWhen({{since: {NOW - 10800}, changes: [{{what: 'back', at: {NOW - 7200}}}]}})"
    wait_for(lambda: re.fullmatch(rf"Since {t}\. It cleared and came back at {t}\. Still so after 3 hours\.",
                                  page.evaluate(old)) is not None)
    many = (f"histWhen({{since: {NOW - 10800}, changes: [1, 2, 3].map((i) => ({{what: 'back', "
            f"at: {NOW - 7200} + i * 600, cleared: {NOW - 7500} + i * 600}}))}})")
    wait_for(lambda: "It cleared and came back 3 times; the last time it cleared at" in page.evaluate(many))
    expect(items.nth(2).locator("details")).to_have_count(0)  # nothing more to read
    expect(items.nth(2)).to_have_class("hist past")
    assert not errors, errors


def test_what_came_and_went_marks_the_light_quietly_until_the_sheet_opens(app):
    """A condition that came and went while he was away leaves a quiet dot
    on the light in the ink (the light's colour is still the level's; the dot
    is never the red, nor the orange of a badge) and words in its label; opening the sheet tells the bot, and the
    mark goes on this device and, by the `light` event, on every other."""
    from playwright.sync_api import expect
    page, stub, errors = app(status=summary(cleared=CLEARED, news=2))
    light = page.locator("#light-nav")
    expect(light).to_have_class("icon light-btn lv-ok news")
    expect(light).to_have_attribute("aria-label", "Status: All good. 2 new in the history")
    colour = "(v) => { const d = document.body.appendChild(document.createElement('i')); d.style.background = `var(${v})`;" \
             " const c = getComputedStyle(d).backgroundColor; d.remove(); return c; }"
    accent, danger, wait = (page.evaluate(colour, name) for name in ("--accent", "--danger", "--wait"))  # settled: the page's own colours
    wait_for(lambda: page.evaluate("getComputedStyle($('light-nav'), '::after').backgroundColor"), equals=accent)
    assert accent not in (danger, wait)  # quiet: never the red, never the orange that waits
    light.click()
    wait_for(lambda: stub.status_seen == 1)
    expect(light).to_have_class("icon light-btn lv-ok")
    expect(light).to_have_attribute("aria-label", "Status: All good")
    page.keyboard.press("Escape")
    light.click()  # nothing new: no second word to the bot
    expect(page.locator("#status")).to_be_visible()
    page.wait_for_timeout(300)
    wait_for(lambda: stub.status_seen, equals=1)
    assert not errors, errors


def test_debug_mode_offers_the_health_room_from_the_sheet_and_everything_never_lists_it(app):
    """With debug mode on, the health room is in no list of conversations
    (Everything, the colours, Recent, Find): the sheet's Open the health
    room opens its list, and Back from its thread comes to that list."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = app(status=summary(), debug=True)
    page.wait_for_selector("html[data-placed]", state="attached")
    stub.add(W.HEALTH, ":rotating_light: EA SENTINEL: a made-up problem.")
    page.wait_for_timeout(300)
    page.click("#all-rooms")
    expect(page.locator("#ex-list .ex-row.room").first).to_be_visible()
    expect(page.locator(f'#ex-list .ex-row[data-room="{W.HEALTH}"]')).to_have_count(0)
    page.keyboard.press("Escape")
    expect(page.locator("#messages")).not_to_contain_text("EA SENTINEL")
    expect(page.locator(f"#messages .trow[data-channel='{W.HEALTH}']")).to_have_count(0)
    page.click("#light-nav")
    page.click("#status-health")
    expect(page.locator("#messages")).to_contain_text("EA SENTINEL")
    expect(page.locator("#messages")).to_contain_text("Reconcile: 12 rows in 3 groups.")
    assert not errors, errors


def test_a_device_away_from_home_reads_the_plain_words_without_details(app):
    from playwright.sync_api import expect
    page, stub, errors = app(status=summary(SIGN_IN, NOTICE), **PHONE)
    page.wait_for_selector("#light-nav:not([hidden])", state="attached")
    stub.status_details_ok = False  # as the bot answers a device away from home
    page.evaluate("loadLight()")
    page.click("#light-nav")
    sheet = page.locator("#status")
    expect(sheet.locator(".cond")).to_have_count(2)
    expect(sheet.locator(".cond details")).to_have_count(0)
    expect(sheet.get_by_role("button", name="Got it")).to_have_count(0)
    # no card names a button that is not on the screen: the notice says where it clears
    expect(sheet.locator('.cond[data-id="notice:4"] .cond-todo')).to_have_text(NOTICE["todo_away"])
    expect(sheet.locator("#status-list")).not_to_contain_text("Got it")
    expect(sheet.locator('.cond[data-id="sentinel:mail_sign_in"] .cond-todo')).to_have_text(SIGN_IN["todo"])
    expect(page.locator("#status-off")).to_have_text("Details show only in Tacitus on your own network.")
    stub.set_status(summary(SIGN_IN, NOTICE, cleared=HISTORY))
    expect(sheet.locator("#status-history-list > li")).to_have_count(3)
    expect(sheet.locator("#status-history details")).to_have_count(0)
    assert not errors, errors


def test_away_from_home_a_card_with_a_settings_button_names_no_button(app):
    """A condition whose button opens a settings page: on the owner's own
    network the card draws the button and its words name it; away from
    home, where no setting changes, it draws none and takes the words for
    that place."""
    from playwright.sync_api import expect
    page, stub, errors = app(status=summary(LOCAL), settings=True, **PHONE)
    page.wait_for_selector("#light-nav:not([hidden])", state="attached")
    page.click("#light-nav")
    sheet = page.locator("#status")
    card = sheet.locator('.cond[data-id="local"]')
    expect(card.get_by_role("button", name="Open Models")).to_have_count(1)
    expect(card.locator(".cond-todo")).to_have_text(LOCAL["todo"])
    stub.status_details_ok = False  # as the bot answers a device away from home
    page.evaluate("loadLight()")
    expect(card.locator(".cond-todo")).to_have_text(LOCAL["todo_away"])
    expect(card.get_by_role("button")).to_have_count(0)
    expect(sheet.locator("#status-list")).not_to_contain_text("Open Models")
    assert not errors, errors


def test_a_phones_top_bar_holds_the_light_with_nothing_overlapping_at_382px(app):
    """At 382 px the top bar (the name, Find or ask, the light, Settings)
    and the conversation's bar (its name, Earlier, New topic, Claude, Done)
    overlap nowhere, every control is 44 px, and nothing scrolls sideways.
    A notification's address (#/status) opens the sheet."""
    from playwright.sync_api import expect
    page, stub, errors = app(status=summary(), viewport={"width": 382, "height": 820},
                             context=PHONE["context"])
    page.wait_for_selector("html[data-placed]", state="attached")
    first_drawn(page)
    overlaps = """(sel) => { const els = [...document.querySelectorAll(sel)].filter((e) => e.offsetParent);
      const r = els.map((e) => e.getBoundingClientRect()), out = [];
      for (let i = 0; i < r.length; i++) for (let j = i + 1; j < r.length; j++)
        if (r[i].right > r[j].left + 0.5 && r[j].right > r[i].left + 0.5 && r[i].bottom > r[j].top + 0.5 && r[j].bottom > r[i].top + 0.5)
          out.push([els[i].id || els[i].className, els[j].id || els[j].className]);
      return [els.map((e) => e.id || e.className), out]; }"""
    top = "#all-rooms, #search-open, #light-nav, #open-settings"
    expect(page.locator("#light-nav")).to_be_visible()
    wait_for(lambda: "light-nav" in (got := page.evaluate(overlaps, top))[0] and "open-settings" in got[0] and not got[1])
    stub.set_status(summary(SIGN_IN))
    wait_for(lambda: "light-nav" in (got := page.evaluate(overlaps, top))[0] and not got[1])
    wait_for(lambda: "talk-find" in (got := page.evaluate(overlaps, "#thread > .bar > *"))[0] and not got[1])
    wait_for(lambda: page.evaluate(SMALL_TARGETS) == [] and page.evaluate(SIDEWAYS) == [0, 0])
    page.evaluate("location.hash = '#/status'")
    expect(page.locator("#status")).to_be_visible()
    wait_for(lambda: page.evaluate("location.hash") != "#/status")
    assert not errors, errors


def test_a_bot_without_the_light_shows_none_and_asks_nothing(app):
    from playwright.sync_api import expect
    page, stub, errors = app()
    page.wait_for_selector("html[data-placed]", state="attached")
    expect(page.locator("#light-nav")).to_be_hidden()
    expect(page.locator("#light")).to_be_hidden()
    expect(page.locator("#live")).to_be_visible()  # the dot stays where there is no light
    wait_for(lambda: stub.status_gets == 0 and not errors, msg=errors)
