"""The web app in a browser: a request's card, opened in place in its Home
item (docs/webchat.md, Action requests; Home beside the conversation).

Each request that waits for a tap is an item on Home; a tap opens the card
as it is (its fields, its body, its own buttons on its own route), a
decision asks its question with one answer control, and a redraw keeps the
open card, its answer and the words typed.

The browser fixtures (one Chromium per file, a fresh context and stub per
test) and the helpers more than one file uses are in tests/webui_browser.py;
tests/test_webui.py holds the checks that need no browser.
"""
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from webui_browser import (  # noqa: E402,F401  (the fixtures and helpers)
    PHONE, SIDEWAYS, SIZES, SMALL_TARGETS, _request, app, browser, card_block, open_on_home, open_thread, reply_quiet,
    request_home, settled, stub_factory, wait_for,
)


def test_a_letter_card_shows_names_without_internal_unicode_delimiters(app):
    from playwright.sync_api import expect
    page, stub, errors = request_home(app)
    page.wait_for_selector("html[data-placed]", state="attached")
    subject = "Recommendation letter for Avery Quinn"
    card = _request(stub, ":memo: *" + subject + "*", kind="letter", fields=[
        {"label": "From", "value": "\ue000Avery Quinn\ue001"},
        {"label": "Subject", "value": "\ue000" + subject + "\ue001"},
        {"label": "When", "value": "\ue000Next due Dec 1\ue001"}])
    block = open_on_home(page, stub, card)
    expect(block.locator(".card-fields dd")).to_have_text(["Avery Quinn", subject, "Next due Dec 1"])
    wait_for(lambda: "[U+E000]" not in block.inner_text() and "[U+E001]" not in block.inner_text())
    assert not errors, errors


def _requests(stub):
    """Four waiting requests with made-up data: an overdue reply (its
    deadline yesterday), a meeting that starts within a day, a calm reply,
    and an old card with no fields; two projects."""
    from datetime import date, datetime, timedelta
    now = time.time()
    over = _request(stub, "Send this reply?", at=now - 4 * 86400, fields=[
        {"label": "To", "value": "pat@example.org, lee@example.org, sam@example.org"},
        {"label": "CC", "value": "kim@example.org"}, {"label": "Subject", "value": "Re: Grant report figures"}],
        body="Hi Pat,\n\nThe figures are attached.\n\nThanks",
        actions=[{"id": "approve_send", "label": ":outbox_tray: Send", "value": {"d": 1}, "style": "primary", "word": "send"},
                 {"id": "edit_draft", "label": ":pencil2: Edit", "value": {"d": 1}, "style": "", "word": "edit"},
                 {"id": "cancel_send", "label": "Cancel", "value": {"d": 1}, "style": "danger", "word": "cancel"}])
    soon = _request(stub, "Create this event?", at=now - 3600, kind="event", fields=[
        {"label": "Subject", "value": "Review panel"}, {"label": "When", "value": "Thu, 10:00 to 10:30 AM"},
        {"label": "Attendees", "value": "sam@example.org"}],
        actions=[{"id": "approve_event", "label": "Create", "value": {"e": 1}, "style": "primary", "word": "create"}])
    calm = _request(stub, "Send this reply?", at=now - 600, fields=[
        {"label": "To", "value": "dana@example.org"}, {"label": "Subject", "value": "Re: Room for Friday"}])
    old = _request(stub, "Upload the letter?", at=now - 1200, kind="plugin")
    stub.request_context.update({
        over["id"]: {"project": "grant-report", "due": (date.today() - timedelta(days=1)).isoformat()},
        soon["id"]: {"project": "review-panel", "starts": (datetime.now() + timedelta(hours=20)).isoformat()}})
    return over, soon, calm, old


@SIZES
def test_a_request_opens_in_its_home_item_as_the_card_is_with_its_own_buttons(app, size):
    """Opened in its Home item, a request shows the card as it is: To, CC,
    the subject and the whole body with the same buttons, and a press goes
    through the card's own route with its own value. No Open link to a
    place: the card is there."""
    from playwright.sync_api import expect
    page, stub, errors = request_home(app, size)
    page.wait_for_selector("html[data-placed]", state="attached")
    over, soon, calm, old = _requests(stub)
    item = open_on_home(page, stub, over)
    card = item.locator(".h-req .card")
    expect(card.locator(".card-fields dd")).to_have_text(
        ["pat@example.org, lee@example.org, sam@example.org", "kim@example.org", "Re: Grant report figures"])
    expect(card.locator(".card-body")).to_contain_text("The figures are attached.")
    wait_for(lambda: page.evaluate("getComputedStyle(document.querySelector('.h-req .card-body')).maxHeight"), equals="none")
    expect(card.locator(".card-actions button")).to_have_text([re.compile("Send$"), re.compile("Edit$"), "Cancel"])
    wait_for(lambda: [card.locator(".card-actions button").nth(i).get_attribute("data-action") for i in range(3)],
             equals=["approve_send", "edit_draft", "cancel_send"])  # the card's own buttons
    expect(item.get_by_role("link", name="Open the card")).to_have_count(0)
    if size == "phone":
        settled(page)
        wait_for(lambda: page.evaluate(SMALL_TARGETS), equals=[])
        wait_for(lambda: page.evaluate(SIDEWAYS), equals=[0, 0])
        wait_for(lambda: page.evaluate("$('thread-list').scrollWidth - $('thread-list').clientWidth"), equals=0)
    card.locator("button:has-text('Send')").click()
    wait_for(lambda: stub.clicks)
    assert stub.clicks == [{"channel": over["channel"], "id": over["id"], "action_id": "approve_send",
                            "value": {"d": 1}}]  # the card's own route, its own value
    assert not errors, errors


def _decision(stub, picks=True, at=None, **question):
    """A Replies row that waits on the owner's decision, as the bot posts it
    for the web chat: its quick answers, the answer line, Later and No reply
    needed, and the question it asks."""
    import webui_stub_server as W
    from datetime import datetime, timedelta
    value = {"row": "response-r1", "batch": "b1"}
    acts = ([{"id": "reply_choice_one", "label": ":one: Yes, I will review it", "style": "", "ask": "",
              "value": dict(value, choice="Yes, I will review it"), "word": "one"},
             {"id": "reply_choice_two", "label": ":two: No, I cannot make the deadline", "style": "",
              "value": dict(value, choice="No, I cannot make the deadline"), "word": "two", "ask": ""},
             {"id": "reply_draft", "label": ":pencil2: Other answer", "value": value, "style": "", "word": "other",
              "ask": "your answer"}] if picks else
            [{"id": "reply_draft", "label": ":pencil2: Draft", "value": value, "style": "primary",
              "word": "draft", "ask": "your answer"}])
    acts += reply_quiet(value)
    q = {"text": "Will you review the workshop paper by December 1?", "from": "Pat",
         "since": (datetime.now() - timedelta(days=2)).isoformat(timespec="seconds"), "about": "Review request", **question}
    return stub.add(W.DM, "", kind="card", event="card", at=at, card={
        "kind": "replies", "title": ":inbox_tray: *Review request*\nFrom Pat, 2 days ago.", "fields": [], "lines": [],
        "body": "", "quoted": "", "actions": acts, "select": None, "block_id": "", "footer": "", "fallback_text": "Review",
        "thread_ts": "", "ea_channel": W.DM, "content_fingerprint": "", "no_default": picks, "question": q})


@SIZES
def test_a_decision_asks_its_question_and_drafts_the_reply_from_one_answer(app, size):
    """A row that waits on the owner's decision, opened in its Home item:
    the question is the headline, with who wrote and how long it has
    waited, then one Your answer control: the quick answers, a line, and
    Draft, pressable only with an answer. Enter sends the line through the
    card's own action."""
    from playwright.sync_api import expect
    page, stub, errors = request_home(app, size)
    stub.reply_flow = True
    page.wait_for_selector("html[data-placed]", state="attached")
    m = _decision(stub)
    block = open_on_home(page, stub, m)
    card = block.locator(".card.answer")
    expect(card.locator(".answer-q")).to_have_text("Will you review the workshop paper by December 1?")
    expect(card.locator(".answer-from")).to_have_text("From Pat · waiting 2 days")
    expect(card.locator("legend")).to_have_text("Your answer")
    picks, field = card.locator(".answer-pick"), card.locator(".answer-ctl input")
    expect(picks).to_have_text(["Yes, I will review it", "No, I cannot make the deadline"])
    go = card.locator(".answer-ctl .btn.primary")
    expect(go).to_be_hidden()  # with quick answers, the one filled button is for typed words
    field.press("Enter")
    page.wait_for_timeout(200)
    assert stub.clicks == []  # no answer, no press
    field.fill("Yes, if the deadline can move to December 8.")
    expect(go).to_be_visible()
    expect(go).to_have_text("Draft")
    expect(go).to_be_enabled()
    field.fill("")
    expect(go).to_be_hidden()
    expect(card.locator(".answer-more .btn")).to_have_text(["Later", "No reply needed"])  # quiet, below
    expect(card).not_to_contain_text("in this thread")
    if size == "phone":
        settled(page)
        wait_for(lambda: page.evaluate(SMALL_TARGETS), equals=[])
        page.evaluate("document.activeElement.blur()")
        page.set_viewport_size({"width": 390, "height": 420})  # the keyboard takes the lower half
        field.focus()
        # The field scrolls into what the keyboard leaves 250 ms after the focus (app.js), later on a busy machine.
        expect(field).to_be_in_viewport(ratio=1)
        wait_for(lambda: (box := field.bounding_box()) and 0 <= box["y"] and box["y"] + box["height"] <= 420)
        page.set_viewport_size({"width": 382, "height": 760})
        wait_for(lambda: page.evaluate(SIDEWAYS), equals=[0, 0])
        wait_for(lambda: page.evaluate("$('thread-list').scrollWidth - $('thread-list').clientWidth"), equals=0)
    field.fill("Yes, if the deadline can move to December 8.")
    field.press("Enter")
    wait_for(lambda: stub.clicks)
    assert stub.clicks == [{"channel": m["channel"], "id": m["id"], "action_id": "reply_draft",
                            "value": {"row": "response-r1", "batch": "b1"},
                            "text": "Yes, if the deadline can move to December 8."}]
    assert not errors, errors


def test_a_quick_answer_is_one_tap_on_its_own_button_and_skip_stays_quiet(app):
    from playwright.sync_api import expect
    page, stub, errors = request_home(app)
    page.wait_for_selector("html[data-placed]", state="attached")
    m = _decision(stub)
    card = open_on_home(page, stub, m).locator(".card.answer")
    card.locator(".answer-pick").nth(1).click()  # one tap answers: no second button to press
    wait_for(lambda: stub.clicks)
    assert stub.clicks == [{"channel": m["channel"], "id": m["id"], "action_id": "reply_choice_two",
                            "value": {"row": "response-r1", "batch": "b1", "choice": "No, I cannot make the deadline"}}]
    other = _decision(stub)
    quiet = open_on_home(page, stub, other).locator(".answer-more .btn")
    wait_for(lambda: all("plain" in (quiet.nth(i).get_attribute("class") or "") for i in range(2)))
    quiet.nth(1).click()  # No reply needed: one tap, the card's own action
    wait_for(lambda: len(stub.clicks) == 2)
    assert stub.clicks[1]["action_id"] == "reply_not_needed"
    assert not errors, errors


def test_later_asks_its_day_as_homes_later_does_and_no_reply_needed_is_one_tap(app):
    """The two quiet choices read as on Home. Later opens the day control
    at three days on, its button says the day; Use sends that day through
    the card's own action. No line to type a day in."""
    from datetime import date, timedelta
    from playwright.sync_api import expect
    page, stub, errors = request_home(app, "phone")
    page.wait_for_selector("html[data-placed]", state="attached")
    m = _decision(stub, picks=False)
    card = open_on_home(page, stub, m).locator(".card.answer")
    later, no_reply = card.locator(".answer-more .btn").nth(0), card.locator(".answer-more .btn").nth(1)
    expect(later).to_have_text("Later")
    expect(no_reply).to_have_text("No reply needed")
    expect(later).to_have_attribute("aria-expanded", "false")
    later.click()
    expect(later).to_have_attribute("aria-expanded", "true")
    day = date.today() + timedelta(days=3)
    field = card.get_by_label("The day it comes back")
    expect(field).to_have_attribute("type", "date")
    expect(field).to_have_value(day.isoformat())
    use = card.locator(".day-pick .btn.primary")
    expect(use).to_have_text(f"Use {day:%a} {day:%b} {day.day}" + (f", {day.year}" if day.year != date.today().year else ""))
    settled(page)
    wait_for(lambda: page.evaluate(SMALL_TARGETS) == [] and page.evaluate(SIDEWAYS) == [0, 0])
    use.click()
    wait_for(lambda: stub.clicks)
    assert stub.clicks == [{"channel": m["channel"], "id": m["id"], "action_id": "reply_skip",
                            "value": {"row": "response-r1", "batch": "b1"}, "text": day.isoformat()}]
    assert not errors, errors


def test_a_redraw_keeps_the_open_decision_its_answer_and_the_words_typed(app):
    """Home's item is drawn again on a card's arrival (the requests are read
    again): the open card whose request has not changed stays as it is,
    with the words typed in its field and the focus there."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = request_home(app)
    page.wait_for_selector("html[data-placed]", state="attached")
    m = _decision(stub)
    card = open_on_home(page, stub, m).locator(".card.answer")
    field = card.locator(".answer-ctl input")
    field.focus()
    page.keyboard.type("Yes, if")
    other = _request(stub, "Send the agenda?")  # a card comes: the requests are read again
    wait_for(lambda: page.evaluate(f"Boolean(reqOf('#/{W.DM}/{other['thread_key']}/{other['id']}'))"))
    settled(page)
    page.keyboard.type(" the deadline moves.")
    expect(field).to_have_value("Yes, if the deadline moves.")
    expect(field).to_be_focused()
    field.press("Enter")
    wait_for(lambda: stub.clicks)
    assert stub.clicks[0]["text"] == "Yes, if the deadline moves."
    assert not errors, errors


ACTING = "document.querySelector('.card[data-acting]')"  # the card whose press is on its way


def test_a_send_on_its_way_keeps_its_card_through_a_redraw_and_goes_once(app):
    """Two requests on Home and the lower one open: its Send, held on its
    way, keeps the card as it is while the requests and Home are read again
    and the request itself gains a line (Working..., its buttons off, the
    same card, with the focus gone to the page as a disabled button leaves
    it). Once the answer comes the item draws what changed, and the press
    went once, for that card."""
    from playwright.sync_api import expect
    import home_fixtures as F
    import webui_stub_server as W
    page, stub, errors = request_home(app, workers=False)  # it routes the page's requests
    page.wait_for_selector("html[data-placed]", state="attached")
    over, soon, calm, old = _requests(stub)
    href = {m["id"]: f"#/{W.DM}/{m['thread_key']}/{m['id']}" for m in (over, calm)}
    p = F.payload("normal", dm=W.DM, main=W.MAIN)
    p["left"][0]["href"], p["left"][3]["href"] = href[over["id"]], href[calm["id"]]
    stub.set_home(p)
    for ref, m in (("request:w41", over), ("request:w42", calm)):
        stub.items[ref] = {**stub.real.item(ref), "goto": href[m["id"]], **card_block(stub, m)}
    wait_for(lambda: page.evaluate(f"Boolean(reqOf({href[calm['id']]!r}))"))
    item = page.locator('.h-main .h-block[data-ref="request:w42"]')
    item.locator(".h-item").click()
    card = item.locator(".h-req .card")
    send = card.locator("button:has-text('Send')")
    expect(send).to_be_enabled()
    held = []
    page.route("**/actions", lambda route: held.append(route))
    send.click()
    wait_for(lambda: page.evaluate(f"Boolean({ACTING})") and held)
    page.evaluate(f"{ACTING}.dataset.probe = 'the card pressed'")
    # While it is on its way: the bot says a line on the request, a card comes (the requests are read again), and Home is new.
    stub.emit_bot(W.DM, "The reply waits for your Send.", thread_key=calm["thread_key"])
    other = _request(stub, "Send the agenda?")
    p["left"][1]["title"] = "Data access form, signed"
    stub.set_home(p)
    wait_for(lambda: page.evaluate(f"Boolean(reqOf('#/{W.DM}/{other['thread_key']}/{other['id']}'))"))
    wait_for(lambda: page.evaluate(f"(reqOf({href[calm['id']]!r}).lines || []).length"), equals=1)
    expect(page.locator(".h-main")).to_contain_text("Data access form, signed")
    expect(card).to_have_attribute("data-probe", "the card pressed")
    expect(card.locator(".card-note")).to_have_text("Working...")
    expect(send).to_be_disabled()
    held[0].continue_()
    expect(item.locator(".h-req")).to_contain_text("Done: send.")  # the answer, and the line it held back
    expect(item.locator(".h-req .req-line")).to_have_text("The reply waits for your Send.")
    wait_for(lambda: [(c["id"], c["action_id"]) for c in stub.clicks], equals=[(calm["id"], "send")])
    assert not errors, errors


def test_a_send_on_its_way_keeps_its_card_when_the_conversation_is_read_again(app):
    """A card in its topic beside Home, pressed while the topic's read is
    still on its way: the read's drawing keeps the pressed card as it is
    until the press is answered."""
    from playwright.sync_api import expect
    import webui_stub_server as W
    page, stub, errors = request_home(app, workers=False)  # it routes the page's requests
    page.wait_for_selector("html[data-placed]", state="attached")
    tk, reads, held = "t-on-its-way", [], []
    stub.add(W.DM, "The draft is below.", thread_key=tk)  # what only the topic's read brings
    page.route(f"**/threads/{tk}*", lambda route: reads.append(route))
    page.route("**/actions", lambda route: held.append(route))
    page.evaluate("([c, t]) => goTo(hashFor(c, t))", [W.DM, tk])
    wait_for(lambda: page.evaluate("0") == 0 and reads)  # the topic's read, held
    m = stub.add(W.DM, "", kind="card", thread_key=tk, event="card", card={  # the card comes by the stream meanwhile
        "kind": "send", "title": ":lock: *Send this reply?*", "fields": [], "lines": [], "body": "Tuesday works.",
        "quoted": "", "actions": [{"id": "approve_send", "label": ":outbox_tray: Send", "value": {"d": 1},
                                   "style": "primary", "word": "send"}],
        "select": None, "block_id": "", "footer": "", "fallback_text": "Send", "thread_ts": "",
        "ea_channel": W.MAIN, "content_fingerprint": "", "no_default": False})
    msg = page.locator(f"#messages .msg[data-id='{m['id']}']")
    send = msg.locator(".card button:has-text('Send')")
    send.click()
    wait_for(lambda: page.evaluate(f"Boolean({ACTING})") and held)
    page.evaluate(f"{ACTING}.dataset.probe = 'the card pressed'")
    for r in reads:
        r.continue_()
    expect(page.locator("#messages")).to_contain_text("The draft is below.")  # the read is drawn
    expect(page.locator(f"#messages .msg[data-id='{m['id']}'] .card")).to_have_attribute("data-probe", "the card pressed")
    expect(msg.locator(".card-note")).to_have_text("Working...")
    expect(send).to_be_disabled()
    held[0].continue_()
    expect(page.locator("#messages")).to_contain_text("Done: approve_send.")
    wait_for(lambda: [c["id"] for c in stub.clicks], equals=[m["id"]])
    assert not errors, errors


def test_a_draft_that_did_not_start_offers_try_again_with_the_answer_kept(app):
    from playwright.sync_api import expect
    page, stub, errors = request_home(app)
    page.wait_for_selector("html[data-placed]", state="attached")
    m = _decision(stub, picks=False, failed=True, answer="Yes, if the deadline can move.")
    card = open_on_home(page, stub, m).locator(".card.answer")
    expect(card.locator(".answer-failed")).to_have_text("The draft did not start. Your answer is kept: tap Try again.")
    expect(card.locator(".answer-ctl input")).to_have_value("Yes, if the deadline can move.")
    go = card.locator(".answer-ctl .btn.primary")
    expect(go).to_have_text("Try again")
    expect(go).to_be_enabled()
    expect(card).not_to_contain_text("Ask me here")
    go.click()
    wait_for(lambda: stub.clicks)
    assert stub.clicks[0]["text"] == "Yes, if the deadline can move."
    assert not errors, errors
