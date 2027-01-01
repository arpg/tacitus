"""Home's items opened in place, as a person sees them (docs/webchat.md,
Home items): a tap or Enter opens an item's card, one at a time, with the
quick briefing, the deeper briefing the bot stored with its steps first
and the item's choices after them, all at once (a briefing asked for at
the tap, or a stale one's newer copy, comes in below everything); a long
briefing folded; a draft that keeps the owner on Home with a link; a
reply's own line, Later's days, a choice's line, Undo counting down to
the bot's window and the item leaving after it, a decision drawn as Action
requests draws it, the deeper briefing's working, stale, failed and capped
states, a Home read and the deeper briefing arriving while the owner
types, errors in plain words, the ring, kept mail, So far today, a device
that may not press card buttons, and the phone and desktop widths.

The bot's own code answers (tests/webui_stub_server.py, `home_src`): Home,
its items, the choices and Undo are home_screen's and home_items' on the
made-up sources of tests/home_fixtures.py; only home_deeper's model is a
stand-in. Made-up data only."""
from __future__ import annotations

import re
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import home_fixtures as F  # noqa: E402
import webui_stub_server as W  # noqa: E402
from webui_browser import (  # noqa: E402,F401  (the fixtures)
    SIDEWAYS, SMALL_TARGETS, app, browser, first_drawn, open_item, open_today, settled, stub_factory, wait_for,
)

CLOCK = {"timezone_id": F.ZONE_NAME}
PHONE = {"viewport": {"width": 390, "height": 844},
         "context": {"has_touch": True, "is_mobile": True, "device_scale_factor": 3, **CLOCK}}
BUSY = "Reading the messages..."
WRITING = "Drafting the reply. Its Send card comes here when it is ready."


def sources(state="normal", decision=False):
    """Home's sources for the stub: one state of tests/home_fixtures.py, its
    second reply a decision with two answers where `decision`."""
    def src(tz=""):
        got = F.sources(state, dm=W.DM, main=W.MAIN)
        if decision:
            got.replies[1]["queued"] = {"outcome": "decision", "note": "Do you sign it as the lab's lead?",
                                        "choices": ["Yes, I can sign it", "No, ask the lab manager"]}
        return got
    return src


def home_app(app, state="normal", decision=False, **kw):
    """The app on Home as the bot builds it, its stream open (the events
    below reach it), the first read drawn."""
    from playwright.sync_api import expect
    kw.setdefault("context", CLOCK)
    page, stub, errors = app(home_src=sources(state, decision), **kw)
    expect(page.locator("#live.on")).to_be_attached()
    open_today(page)
    expect(page.locator(".h-main .h-block").first).to_be_visible()
    settled(page)
    return page, stub, errors


def opened(page, ref):
    """Item `ref` opened in its thread on the right with a tap on its row,
    once its card is drawn from the bot's answer: the pane (open_item)."""
    return open_item(page, ref)


def row_of(page, ref):
    return page.locator(f".h-block[data-ref='{ref}']")


def act(stub, ref, choice, arg=None):
    """A POST /api/home/act as the page sends it: the item's version with it."""
    return {"ref": ref, "choice": choice, "version": stub.real.item(ref)["version"], **({} if arg is None else {"arg": arg})}


def finish(stub, ref):
    """The deeper briefing of `ref` is ready, as the bot's job ends."""
    job = stub.deepers[ref]
    job.clear()
    job.update(stub.deeper_result, at=1.0)
    stub.emit_item(ref)


def order(block):
    """The parts of an open card, in the order it shows them."""
    return block.evaluate("(e) => [...e.querySelector('.h-body').children].filter((c) => c.childElementCount)"
                          ".map((c) => c.dataset.part)")


def test_a_stored_briefing_opens_complete_above_the_choices_with_each_action_once(app):
    from playwright.sync_api import expect
    page, stub, errors = home_app(app, **PHONE)
    ref = "item:deadline-w1"
    todo = opened(page, ref)
    deeper = todo.locator(".h-deeper")
    expect(deeper.locator(".text")).to_contain_text("The thread has three messages.")
    wait_for(lambda: order(todo), equals=["brief", "deeper", "choices"])  # the briefing, then the item's own choices
    # the moment's lines leave out the day its head names ("Due tomorrow")
    expect(row_of(page, ref).locator(".h-reason")).to_have_text("Due tomorrow")
    expect(deeper.locator(".text")).not_to_contain_text("It is due")
    more = deeper.get_by_role("button", name="Show more")
    expect(deeper.locator(".text")).to_have_class(re.compile(r"\bh-fold\b"))  # long: folded to a few lines
    expect(more).to_have_attribute("aria-expanded", "false")
    more.click()
    expect(deeper.locator(".text")).not_to_have_class(re.compile(r"\bh-fold\b"))
    expect(deeper.get_by_role("button", name="Show less")).to_have_attribute("aria-expanded", "true")
    expect(deeper.get_by_role("button", name="Show less")).to_be_focused()  # unfolded in place: the focus stays on it
    page.keyboard.press("Enter")
    expect(deeper.get_by_role("button", name="Show more")).to_be_focused()
    expect(deeper.locator(".text")).to_have_class(re.compile(r"\bh-fold\b"))
    page.keyboard.press("Enter")
    expect(deeper.get_by_role("button", name="Show less")).to_be_focused()
    # A Done step and a Later step with a day would run the card's Done and
    # Later: waiting on them with nothing of their own, and Ask is the card's own: no step
    assert stub.real.item(ref)["deeper"]["steps"] == []
    expect(deeper.locator("[role='group'] button")).to_have_count(0)
    expect(todo.locator(".h-choices button")).to_have_text(["Ask", "Done", "Later: waiting on them", "Later", "Not mine"])
    expect(todo.locator(".h-links button")).to_have_count(0)  # no second Ask
    wait_for(lambda: todo.locator(".req-busy").count(), equals=0)
    expect(deeper).not_to_contain_text("Your own model")  # agent and model details are off
    page.evaluate("S.showDetails = true")
    opened(page, "reply:response-r2")
    todo = opened(page, ref)
    expect(todo.locator(".h-deeper .h-quiet")).to_contain_text("Your own model · ")
    settled(page)
    assert stub.deeper_posts == []  # nothing to write at tap time
    assert not errors, errors


def test_a_tap_shows_the_quick_briefing_and_the_choices_at_once_and_a_missing_briefing_below_them(app):
    from playwright.sync_api import expect
    page, stub, errors = home_app(app)
    stub.deeper_stored, stub.deeper_delay = False, None  # none written ahead; the job works until the test ends it
    ref = "reply:response-r2"
    head = row_of(page, ref).locator(".h-item")
    expect(head).not_to_have_attribute("aria-current", "true")
    expect(page.locator("#item")).to_be_hidden()
    head.click()
    expect(head).to_have_attribute("aria-current", "true")  # the row marked; the item in its thread on the right
    block = page.locator("#item")
    brief = block.locator(".h-brief")
    # under its head ("Reply owed", "Waiting 4 days", the subject): who wrote, and nothing the head says again
    expect(page.locator("#item-meta .h-reason")).to_have_text("Waiting 4 days")
    expect(brief.locator("p")).to_have_text(["A reply you owe Alex Kim.", "Sign the data access form and send it back.",
                                             "This needs a form filled in, not just a reply. Ask Tacitus to start it."])
    expect(brief.locator("li")).to_have_text(["You last wrote on it 5 days ago."])
    choices = block.locator(".h-choices button")
    expect(choices).to_have_text(["Draft", "Draft with my words", "Done", "Later", "No reply needed", "Not mine", "Ask"])
    expect(block.locator(".h-choices [role='group']")).to_have_attribute("aria-label", "Next step")
    expect(block.locator(".h-links button")).to_have_count(0)  # its Ask is the last choice, the card's one
    expect(block.locator(".h-deeper .req-busy")).to_have_text(BUSY)
    expect(block.locator(".h-deeper [role='status']")).to_have_count(1)
    wait_for(lambda: stub.deeper_posts == [ref])  # asked for on the open, never pressed for
    settled(page)
    thumb = [choices.nth(i).bounding_box() for i in range(5)]  # the card's choices drawn, no read on its way
    finish(stub, ref)
    deeper = block.locator(".h-deeper")
    expect(deeper.locator(".text")).to_contain_text("The thread has three messages.")
    expect(deeper.locator(".text li")).to_have_count(4)
    steps = deeper.locator("[role='group'] button")
    # No reply needed and a Later step with a day are the card's own No reply
    # needed and Later; the card has its Ask: one step, with its words
    expect(steps).to_have_count(1)
    # Words that fit the label are said once, after the verb (longer ones show
    # under it: test_home_deeper's _public_step).
    expect(steps.first).to_have_text("Draft: Thursday at 2:00 works for me. The room is held.")
    expect(steps.first.locator(".h-detail")).to_have_count(0)
    wait_for(lambda: order(block), equals=["brief", "choices", "deeper"])  # it came after the card opened: below everything
    settled(page)
    # nothing a thumb was about to tap has moved: the deeper briefing comes in below it
    wait_for(lambda: [choices.nth(i).bounding_box() for i in range(5)], equals=thumb)
    # one open at a time; Enter on a row opens it too
    other = row_of(page, "request:w42")
    other.locator(".h-item").focus()
    page.keyboard.press("Enter")
    expect(other.locator(".h-item")).to_have_attribute("aria-current", "true")
    expect(head).not_to_have_attribute("aria-current", "true")
    expect(block.locator(".i-ctx[data-item='request:w42']")).to_be_visible()
    expect(block.locator(".h-choices .btn")).to_have_count(0)  # its card is in the item (its read carries it): no Open
    expect(block.locator(".h-req .card .card-actions button")).to_have_text(["Send"])
    expect(page.locator("#item-title")).to_be_focused()  # the thread's title: the card's controls follow it
    # a tap again shows the briefing the bot keeps, at once, above the choices, and asks for none
    gets = stub.item_gets.count(ref)
    head.click()
    expect(deeper.locator(".text")).to_be_visible()
    wait_for(lambda: block.locator(".req-busy").count(), equals=0)
    wait_for(lambda: order(block), equals=["brief", "deeper", "choices"])
    wait_for(lambda: stub.item_gets.count(ref) == gets + 1)
    settled(page)
    wait_for(lambda: stub.deeper_posts, equals=[ref])  # a request's card is the item: no deeper briefing beside it
    wait_for(lambda: page.locator(".h-page").get_by_role("button", name="Send", exact=True).count(), equals=0)  # Home never sends
    assert not errors, errors


def test_an_opened_items_head_says_its_reason_as_its_row_does(app):
    """On a phone the item takes the screen, so its head says the reason its
    row gives, after its label and in place of the urgency word: the day
    it is due, or how long a reply has waited. The briefing under it says
    who wrote and leaves out that day. From a bot that sends no reason (one
    from before), the head keeps the urgency word and shows no reason."""
    from playwright.sync_api import expect
    page, stub, errors = home_app(app, **PHONE)
    meta = page.locator("#item-meta")
    todo = opened(page, "item:deadline-w1")
    expect(meta.locator(".h-label")).to_have_text("To do")
    expect(meta.locator(".h-reason")).to_have_text("Due tomorrow")
    expect(meta.locator(".req-flag")).to_have_count(0)
    expect(todo.locator(".h-deeper .text")).to_contain_text("The thread has three messages.")
    expect(todo.locator(".h-deeper .text")).not_to_contain_text("It is due")
    reply = opened(page, "reply:response-r2")
    expect(meta.locator(".h-reason")).to_have_text("Waiting 4 days")
    expect(reply.locator(".h-brief p").first).to_have_text("A reply you owe Alex Kim.")
    # a bot from before: no reason on the row or in the item's read
    ref = "item:deadline-w1"
    old = stub.real_payload()
    for it in old["left"]:
        it.pop("why", None)
        it.pop("why_kind", None)
    stub.items[ref] = {k: v for k, v in stub.real.item(ref).items() if k not in ("why", "why_kind")}
    stub.set_home(old)
    expect(row_of(page, ref).locator(".h-reason")).to_have_text("To do")  # the row falls back to its label
    opened(page, ref)
    expect(meta.locator(".req-flag")).to_have_text("Soon")
    expect(meta.locator(".h-reason")).to_have_count(0)
    assert not errors, errors


def test_a_to_do_and_a_request_lead_to_their_places(app):
    """A to-do's Ask opens a conversation where Tacitus names the item and
    the owner writes next (nothing is sent for him); a request opens with
    its card in the item, nothing to open elsewhere (tests/test_webui_item_card.py)."""
    from playwright.sync_api import expect
    page, stub, errors = home_app(app)
    stub.deeper_stored, stub.deeper_delay = False, None  # no briefing yet: Ask opens on the quick one
    owners = len([m for m in stub.messages if m["author"] == "owner"])
    todo = opened(page, "item:deadline-w1")
    expect(todo.locator(".h-choices button")).to_have_text(["Ask", "Done", "Later: waiting on them", "Later", "Not mine"])
    expect(todo.locator(".h-brief p")).to_have_text(["A deadline, from Jo Rivera.", "Send your review of the four workshop papers."])
    # (its head says "Due tomorrow"; nothing it does on its own: no line says so)
    todo.get_by_role("button", name="Ask", exact=True).click()
    expect(page.locator("#toast")).to_have_text("Opened a conversation about it. Write what you need.")
    first = wait_for(lambda: next((m for m in stub.messages if "workshop" in m["text"] and m["channel"] == W.MAIN), None))
    assert first["author"] == "bot" and first["text"].startswith("*Send the workshop review*")
    expect(page.locator("#messages .msg").first).to_contain_text("Send the workshop review")
    expect(page.locator("#text")).to_be_visible()  # the composer is the owner's
    assert len([m for m in stub.messages if m["author"] == "owner"]) == owners  # nothing sent as him
    wait_for(lambda: stub.acts, equals=[act(stub, "item:deadline-w1", "start")])
    page.click("#channels .brand")
    req = opened(page, "request:w41")
    expect(req.locator(".h-req .card .card-actions button")).to_have_text(["Send"])  # its card, in the item
    expect(req.locator(".h-choices .btn")).to_have_count(0)
    wait_for(lambda: len(stub.acts), equals=1)  # nothing asked of the bot
    assert not errors, errors


def test_a_decision_is_answered_with_the_decision_control_of_action_requests(app):
    from playwright.sync_api import expect
    page, stub, errors = home_app(app, decision=True)
    ref = "reply:response-r2"
    q = opened(page, ref)
    card = q.locator(".card.answer")
    expect(card.locator("legend")).to_have_text("Your answer")
    picks, field, go = card.locator(".answer-pick"), card.locator(".answer-ctl textarea"), card.locator(".answer-ctl .btn.primary")
    expect(picks).to_have_text(["Yes, I can sign it", "No, ask the lab manager"])
    expect(go).to_be_hidden()  # with quick answers, the one filled button is for typed words
    expect(card.locator(".answer-more .btn")).to_have_text(["Done", "Later", "No reply needed", "Not mine", "Ask"])  # as in Action requests, and Ask
    expect(card.locator(".answer-q")).to_have_count(0)  # the quick briefing above says what it is
    card.get_by_role("button", name="Later").click()
    expect(q.locator(".h-in button").first).to_have_text("Tomorrow")
    field.fill("Yes, from January.")
    expect(go).to_have_text("Draft")
    picks.first.click()  # one tap answers, and takes the place of a typed line
    expect(q.locator(".h-note")).to_contain_text(WRITING)  # Home stays, with the way to the draft's line
    expect(q.locator(".h-note a")).to_have_text("Open the card")
    wait_for(lambda: stub.acts, equals=[act(stub, ref, "answer:1")])
    field = q.locator(".answer-ctl textarea")
    field.fill("Yes, from January.")
    field.press("Enter")
    wait_for(lambda: len(stub.acts) == 2)
    assert stub.acts[1] == act(stub, ref, "answer", "Yes, from January.")
    assert not errors, errors


def test_done_says_what_it_did_counts_undo_down_and_the_item_leaves_after_it(app):
    from playwright.sync_api import expect
    page, stub, errors = home_app(app, **PHONE)
    ref = "item:deadline-w1"
    todo = opened(page, ref)
    stub.act_gate.clear()  # Home is read again, without the item, before the bot's answer comes
    pressed = time.time()  # the bot's 30-second window starts at the press, and runs while its answer is held
    todo.get_by_role("button", name="Done", exact=True).click()
    expect(todo.locator(".h-note")).to_have_text("Working...")
    expect(page.locator(".h-list-head h2")).to_have_text("5 things.")
    expect(todo.locator(".h-note")).to_have_text("Working...")  # the card stays where it was
    stub.act_gate.set()
    expect(todo.locator(".h-said")).to_have_text("Done. It is off your list.")
    wait_for(lambda: stub.acts, equals=[act(stub, ref, "done")])
    expect(page.locator(".h-main .h-items > li")).to_have_count(6)  # its line keeps its place while Undo lasts
    expect(row_of(page, ref)).to_have_class(re.compile(r"\bh-gone\b"))  # off the list at once: its line and Undo
    left = todo.locator(".h-undo .h-quiet")
    secs = lambda: int(re.fullmatch(r"(\d+) seconds to undo", left.inner_text()).group(1))  # noqa: E731
    first = wait_for(lambda: (lambda n: n if 29 - (time.time() - pressed) <= n <= 30 else None)(secs()))  # what is left of it
    wait_for(lambda: secs() < first)  # it counts down
    todo.get_by_role("button", name="Undo").click()
    wait_for(lambda: len(stub.undos) == 1)
    expect(todo.locator(".h-note")).to_have_text("Undone. It is back on your list.")
    expect(todo.locator(".h-choices button")).to_have_count(5)
    expect(page.locator(".h-list-head h2")).to_have_text("6 things.")
    assert stub.ledger_runs == []  # nothing was written in the window
    # No reply needed on a reply, and this time the window runs out (the bot's clock 26 seconds into it)
    reply = opened(page, "reply:response-r2")
    not_needed = reply.locator(".h-choices").get_by_role("button", name="No reply needed")
    not_needed.scroll_into_view_if_needed()  # in view: no scroll of the browser's own before the tap
    settled(page)
    top = page.evaluate("$('thread-list').scrollTop")  # the list under the thread, where it stays
    stub.clock_offset = -26
    not_needed.click()
    wait_for(lambda: page.evaluate("$('thread-list').scrollTop"), equals=top)
    expect(reply.locator(".h-said")).to_have_text("No reply needed. It is off your list.")
    expect(reply.locator(".h-undo .h-quiet")).to_have_text(re.compile(r"^[1-4] seconds to undo$"))
    expect(row_of(page, "reply:response-r2")).to_have_count(0, timeout=8000)
    expect(page.locator(".h-main .h-items > li")).to_have_count(5)
    wait_for(lambda: page.evaluate("$('thread-list').scrollTop"), equals=top)  # the list does not jump
    assert not errors, errors


def test_later_offers_its_days_and_a_date(app):
    from playwright.sync_api import expect
    page, stub, errors = home_app(app)
    ref = "reply:response-r2"
    reply = opened(page, ref)
    later = reply.get_by_role("button", name="Later")
    later.click()
    expect(later).to_have_attribute("aria-expanded", "true")
    days = next(c for c in stub.real.item(ref)["choices"] if c["id"] == "later")["options"]
    opts = reply.locator(".h-in [role='group'] button")
    expect(opts).to_have_text([o["label"] for o in days])  # Tomorrow, Monday (unless that is tomorrow), Pick a date
    expect(opts.first).to_be_focused()
    assert stub.acts == []  # nothing yet
    opts.last.click()
    day = reply.get_by_label("The date")
    expect(day).to_be_focused()
    expect(day).to_have_attribute("min", days[-1]["min"])
    expect(day).to_have_attribute("max", days[-1]["max"])
    picked = date.fromisoformat(days[-1]["min"]) + timedelta(days=9)
    when = picked.isoformat()
    day.fill(when)
    reply.get_by_role("button", name=f"Use {picked:%a} {picked:%b} {picked.day}").click()  # the day in words before it goes
    wait_for(lambda: stub.acts == [act(stub, ref, "later", when)])
    expect(reply.locator(".h-said")).to_have_text(re.compile(r"^Later\. It comes back .+\.$"))
    todo = opened(page, "item:deadline-w1")
    todo.get_by_role("button", name="Later", exact=True).click()
    todo.get_by_role("button", name="Tomorrow", exact=True).click()
    wait_for(lambda: len(stub.acts) == 2)
    assert stub.acts[1] == act(stub, "item:deadline-w1", "later", "tomorrow")
    expect(todo.locator(".h-said")).to_have_text("Later. It comes back tomorrow, or sooner if new mail arrives.")
    assert not errors, errors


def test_tell_tacitus_what_to_say_takes_one_line_and_drafts_from_it(app):
    from playwright.sync_api import expect
    page, stub, errors = home_app(app)
    ref = "reply:response-r2"
    reply = opened(page, ref)
    reply.get_by_role("button", name="Draft with my words").click()
    field = reply.get_by_role("textbox", name="Draft with my words")
    expect(field).to_be_focused()
    field.press("Enter")
    page.wait_for_timeout(200)
    assert stub.acts == []  # no words, nothing sent
    field.fill("Yes, the form is signed. It goes out Friday.")
    expect(reply.locator(".card-actions:has(.card-ask) .btn.primary")).to_have_text("Draft")  # the line's own
    wait_for(lambda: page.locator(".h-page").get_by_role("button", name="Send", exact=True).count(), equals=0)
    field.press("Enter")
    note = reply.locator(".h-note")
    expect(note).to_contain_text(WRITING)  # Home stays
    expect(field).to_have_count(0)  # the line closed once the bot had it
    wait_for(lambda: stub.acts, equals=[act(stub, ref, "say", "Yes, the form is signed. It goes out Friday.")])
    note.get_by_role("link", name="Open the card").click()  # where the draft comes, with its Send: beside Home
    expect(page.locator("#messages")).to_contain_text("Drafting the reply: Yes, the form is signed. It goes out Friday.")
    assert not errors, errors


def test_a_line_that_says_no_reply_is_needed_is_no_reply_needed_with_its_undo(app):
    """Words typed in Draft with my words that say only that no reply is
    needed do what No reply needed does: its line and its Undo, no draft."""
    from playwright.sync_api import expect
    page, stub, errors = home_app(app)
    ref = "reply:response-r2"
    reply = opened(page, ref)
    reply.get_by_role("button", name="Draft with my words").click()
    field = reply.get_by_role("textbox", name="Draft with my words")
    field.fill("No email necessary")
    field.press("Enter")
    expect(reply.locator(".h-said")).to_have_text("No reply needed. It is off your list.")
    expect(reply.get_by_role("button", name="Undo")).to_be_visible()
    wait_for(lambda: stub.acts, equals=[act(stub, ref, "say", "No email necessary")])
    assert not [m for m in stub.messages if "Drafting the reply" in (m.get("text") or "")]  # no draft
    assert not errors, errors


def test_a_home_read_and_the_deeper_briefing_arriving_keep_the_open_card_and_the_words_typed(app):
    """Home is drawn again on each `home` event, and the card again when its
    deeper briefing comes: the open card, the field being typed in (the same
    field, its words, its caret and focus), a quick answer chosen and the
    list's scroll all stay as they were."""
    from playwright.sync_api import expect
    page, stub, errors = home_app(app, decision=True, **PHONE)
    stub.deeper_stored, stub.deeper_delay = False, None
    ref = "reply:response-r1"
    reply = opened(page, ref)
    reply.scroll_into_view_if_needed()
    reply.get_by_role("button", name="Draft with my words").click()
    field = reply.get_by_role("textbox", name="Draft with my words")
    page.evaluate("document.activeElement.dataset.mine = '1'")
    settled(page)
    top = page.evaluate("$('thread-list').scrollTop")
    for n, w in enumerate(["Thursday", " at", " 2", " works", " for", " me."]):
        page.evaluate("document.querySelector('.h-list-head h2').dataset.old = '1'")
        reads = len(stub.home_gets)
        stub.set_home(stub.real_payload())
        if n == 2:
            finish(stub, ref)  # the deeper briefing comes while the owner types
        page.keyboard.type(w)
        wait_for(lambda: len(stub.home_gets) > reads)
        expect(page.locator(".h-list-head h2[data-old]")).to_have_count(0)  # Home was drawn again
    expect(reply.locator(".h-deeper .text")).to_be_visible()
    expect(field).to_have_value("Thursday at 2 works for me.")
    wait_for(lambda: page.evaluate("[document.activeElement.dataset.mine, document.activeElement.selectionStart]"), equals=["1", 27])
    expect(row_of(page, ref).locator(".h-item")).to_have_attribute("aria-current", "true")
    wait_for(lambda: page.evaluate("$('thread-list').scrollTop"), equals=top)
    # words typed in a decision stay through a redraw
    q = opened(page, "reply:response-r2")
    q.locator(".answer-ctl textarea").fill("Yes, from January.")
    reads = len(stub.home_gets)
    stub.set_home(stub.real_payload())
    wait_for(lambda: len(stub.home_gets) > reads)
    finish(stub, "reply:response-r2")
    expect(q.locator(".h-deeper .text")).to_be_visible()
    expect(q.locator(".answer-ctl textarea")).to_have_value("Yes, from January.")
    expect(q.locator(".answer-ctl .btn.primary")).to_be_enabled()
    assert not errors, errors


def test_the_deeper_briefing_keeps_working_while_the_owner_is_away_and_shows_on_return(app):
    from playwright.sync_api import expect
    page, stub, errors = home_app(app)
    stub.deeper_stored, stub.deeper_delay = False, None
    ref = "item:deadline-w1"
    todo = opened(page, ref)
    expect(todo.locator(".req-busy")).to_have_text(BUSY)
    first_drawn(page)
    page.click("#channel-list .chip.room")  # a project's Home: the item is not its
    expect(page.locator(".h-lens")).to_be_visible()
    page.locator("#channel-list .chip").first.click()
    todo = opened(page, ref)  # a colour picked closes the item's thread; opened again, its briefing still at work
    expect(todo.locator(".req-busy")).to_have_text(BUSY)  # still at work
    page.click("#channel-list .chip.room")
    expect(page.locator(".h-lens")).to_be_visible()
    finish(stub, ref)  # it comes while the owner is in the project
    page.locator("#channel-list .chip").first.click()
    todo = opened(page, ref)
    expect(todo.locator(".h-deeper .text")).to_contain_text("The thread has three messages.")
    expect(todo.locator(".req-busy")).to_have_count(0)
    wait_for(lambda: stub.deeper_posts, equals=[ref])  # one job
    assert not errors, errors


def test_a_failed_or_capped_deeper_briefing_says_so_and_leaves_the_rest(app):
    from playwright.sync_api import expect
    page, stub, errors = home_app(app)
    ref = "item:deadline-w1"
    stub.deeper_stored = False
    good = stub.deeper_result
    stub.deeper_result = {"state": "failed", "note": W.D().NOTE_FAILED}
    todo = opened(page, ref)
    deeper = todo.locator(".h-deeper")
    expect(deeper).to_contain_text("Tacitus could not write this now. Open it again in a minute.")
    expect(todo.locator(".h-choices button")).to_have_count(5)
    expect(todo.locator(".h-brief")).to_contain_text("A deadline, from Jo Rivera.")
    stub.deeper_result = good
    deeper.get_by_role("button", name="Try again").click()
    expect(deeper.locator(".text")).to_contain_text("The thread has three messages.")
    wait_for(lambda: stub.deeper_posts, equals=[ref, ref])
    # the day's limit, in the bot's words, and no job asked for
    capped = "reply:response-r2"
    stub.deepers[capped] = {"state": "unavailable", "note": W.D().NOTE_CAP.format(n=40)}
    reply = opened(page, capped)
    expect(reply.locator(".h-deeper")).to_have_text("You reached today's limit of 40 deeper briefings. They start again tomorrow.")
    expect(reply.locator(".h-choices button")).to_have_count(7)
    wait_for(lambda: stub.item_gets.count(capped) == 1)
    settled(page)
    wait_for(lambda: stub.deeper_posts, equals=[ref, ref])
    assert not errors, errors


def test_a_step_runs_as_its_choice_and_ask_opens_the_conversation_with_the_briefing(app):
    from playwright.sync_api import expect
    page, stub, errors = home_app(app)
    ref = "reply:response-r2"
    reply = opened(page, ref)
    step = reply.locator(".h-deeper [role='group'] button")
    expect(step).to_have_count(1)
    step.click()  # home_deeper's step, run as the item's Draft with my words with its words
    wait_for(lambda: stub.acts == [act(stub, ref, "step:s1")])
    expect(reply.locator(".h-note")).to_contain_text(WRITING)
    reply.get_by_role("button", name="Ask", exact=True).click()  # the briefing is ready: it opens the conversation
    expect(page.locator("#toast")).to_have_text("Opened a conversation with the briefing.")
    expect(page.locator("#messages .msg").first).to_be_visible()
    wait_for(lambda: len(stub.acts) == 2)
    assert stub.acts[1] == act(stub, ref, "start")
    assert not errors, errors


def test_errors_are_plain_words_in_the_card(app):
    from playwright.sync_api import expect
    page, stub, errors = home_app(app)
    todo = opened(page, "item:deadline-w1")
    stub.home_src = stub.real._sources = sources("done")  # the row closed from elsewhere; no event yet
    done = todo.get_by_role("button", name="Done", exact=True)
    done.click()
    expect(todo.locator(".h-note")).to_have_text("This is not on your list any more.")
    expect(done).to_be_enabled()
    expect(todo.locator(".h-said")).to_have_count(0)
    # an item the bot no longer lists, opened: its words, and the way to its place
    page.locator(".h-block[data-ref='request:w42'] > a").click()
    req = page.locator("#item")
    expect(req.locator(".answer-failed")).to_have_text("Tacitus could not open this item: This is not on your list any more.")
    expect(req.get_by_role("link", name="Open it there")).to_have_attribute("href", "#/stream%3A7/tw42/w42")
    assert stub.deeper_posts == []
    assert [e for e in errors if "status of 404" not in e] == [], errors  # the browser's own line for the 404


def test_the_first_row_opens_its_items_card(app):
    from playwright.sync_api import expect
    page, stub, errors = home_app(app)
    # a draft that waits for Send is one of the 6 on the list, never also one of the done
    expect(page.locator(".h-list-head h2")).to_have_text("6 things.")
    expect(page.locator(".h-done > summary")).to_have_text("Done today (5)")
    first = page.locator(".h-main .h-block").first
    first.locator(".h-item").click()
    expect(first.locator(".h-item")).to_have_attribute("aria-current", "true")
    expect(page.locator("#item-title")).to_be_focused()
    pane = page.locator("#item")
    expect(pane.locator(".h-req .card")).to_be_visible()  # a draft that waits for Send: its card, in its thread
    expect(pane.locator(".h-choices .btn")).to_have_count(0)
    assert not errors, errors


def test_kept_mail_opens_to_its_fixed_line_outlook_done_and_later(app):
    from playwright.sync_api import expect
    page, stub, errors = home_app(app, "kept")
    for ref in ("item:row-k1", "reply:response-r1", "reply:response-r2"):
        block = opened(page, ref)
        expect(block.locator(".h-choices .btn")).to_have_text(["Open in Outlook", "Done", "Later"])
        expect(block.locator(".h-deeper")).to_have_text(W.D().NOTE_KEPT_NO_LOCAL)
        wait_for(lambda: block.locator(".h-brief *, .h-links *").count(), equals=0)  # no words of its own, no Ask
    block.get_by_role("button", name="Done", exact=True).click()
    expect(block.locator(".h-said")).to_have_text("Done. It is off your list.")
    assert stub.deeper_posts == []  # no model reads kept mail from here
    assert not errors, errors


def test_a_kept_thread_is_shown_and_kept_again_from_its_item_on_a_phone(app):
    """The button asks first: Cancel sends nothing. OK shows the bot's
    line and the button that takes it back, which works too."""
    from playwright.sync_api import expect
    page, stub, errors = home_app(app, "kept", **PHONE)
    opens = set()  # the owner's store, in memory: the mail side has its own tests (test_thread_keep.py)

    def show(conv, on, row=None):
        (opens.add if on else opens.discard)(conv)
        return {"ok": True, "said": "Done. Claude can read this thread now." if on else "Done. This thread is private again."}
    stub.real.hooks.keep = lambda conv, row=None: {"open": conv in opens, "can": conv not in opens, "names": "Claude"}
    stub.real.hooks.show = show
    block = opened(page, "reply:response-r2")
    button = block.get_by_role("button", name="Show this thread to Tacitus", exact=True)
    asked = []
    page.once("dialog", lambda d: (asked.append(d.message), d.dismiss()))
    button.tap()
    wait_for(lambda: asked)
    assert asked[0].startswith("Claude can then read this thread like your other mail")
    settled(page)
    wait_for(lambda: page.evaluate(SIDEWAYS)[0], equals=0)
    wait_for(lambda: page.evaluate(SMALL_TARGETS), equals=[])
    wait_for(lambda: stub.acts == [] and not opens)
    page.once("dialog", lambda d: d.accept())
    button.tap()
    expect(block.locator(".h-note")).to_have_text("Done. Claude can read this thread now.")
    back = block.get_by_role("button", name="Keep it private again", exact=True)
    expect(back).to_be_visible()
    expect(button).to_have_count(0)
    assert opens == {"conv-r2"}
    back.tap()
    expect(block.locator(".h-note")).to_have_text("Done. This thread is private again.")
    expect(button).to_be_visible()
    wait_for(lambda: not opens and [a["choice"] for a in stub.acts] == ["show", "unshow"])
    assert not errors, errors


def test_a_device_that_may_not_press_card_buttons_sees_homes_choices_locked_too(app):
    from playwright.sync_api import expect
    page, stub, errors = home_app(app)
    page.evaluate("S.me.card_actions = false")
    todo = opened(page, "item:deadline-w1")
    for b in todo.locator(".h-choices button, .h-deeper [role='group'] button").all():
        expect(b).to_be_disabled()
    expect(todo.locator(".h-choices .card-note")).to_contain_text("does not press card buttons unless you allow it there.")
    expect(todo.get_by_role("button", name="Ask", exact=True)).to_be_disabled()  # Ask is one of the choices
    assert not errors, errors


@pytest.mark.parametrize("width", [382, 390, 1280])
def test_an_open_item_fits_a_phone_and_sits_beside_home_on_a_desktop(app, width):
    from playwright.sync_api import expect
    phone = width < 600
    page, stub, errors = home_app(app, viewport={"width": width, "height": 800},
                                  context={"has_touch": True, "is_mobile": True, **CLOCK} if phone else CLOCK)
    reply = opened(page, "reply:response-r2")
    expect(reply.locator(".h-deeper .text")).to_be_visible()
    reply.get_by_role("button", name="Draft with my words").click()
    expect(reply.get_by_role("textbox")).to_be_focused()
    settled(page)
    wait_for(lambda: page.evaluate(SIDEWAYS)[0], equals=0)
    wait_for(lambda: page.evaluate("$('thread-list').scrollWidth - $('thread-list').clientWidth"), equals=0)
    if phone:
        wait_for(lambda: page.evaluate(SMALL_TARGETS.replace("a.thread-item", "a.thread-item, .h-page a, .h-item, .h-body input")),
                 equals=[], msg=width)
        wait_for(lambda: page.locator("#item").bounding_box()["width"], equals=width)  # its thread takes the screen
    else:
        wait_for(lambda: (home := page.locator("#threads").bounding_box()) and (pane := page.locator("#item").bounding_box())
                 and pane["x"] + pane["width"] <= home["x"] + 1)  # beside Home, the list in view
    assert not errors, errors


def test_a_row_of_so_far_today_opens_in_place_and_not_done_yet_reopens_it(app):
    from playwright.sync_api import expect
    page, stub, errors = home_app(app)
    ref = "closed:row-c3"
    page.locator(".h-done summary").click()  # So far today: a line under the list until opened
    row = opened(page, ref)
    expect(page.locator("#item-title")).to_contain_text("Newsletter sign-up")
    expect(row.locator(".h-brief p")).to_have_text(["Tacitus closed it at 12:02."])
    # a draft that waits for Send is left for you, never also under So far today
    wait_for(lambda: page.locator(".h-block[data-ref='drafted:w41']").count(), equals=0)
    waiting = opened(page, "request:w41")
    expect(waiting.locator(".h-req .card")).to_be_visible()  # its card, in the item
    expect(waiting.locator(".i-ctx[data-item='closed:row-c3']")).to_have_count(0)  # one open at a time, across both lists
    row = opened(page, ref)
    row.get_by_role("button", name="Not done").click()
    wait_for(lambda: stub.acts == [act(stub, ref, "reopen")])
    # its line alone, as a Done's: the row is open again and held ("Open, not now")
    expect(row.locator(".h-said")).to_have_text("Not done. Tacitus holds it for a week, or until something changes.")
    expect(row.get_by_role("button", name="Not done")).to_have_count(0)
    # the web chat's reopen, then the hold, recorded and never run
    wait_for(lambda: [r[:2] for r in stub.ledger_runs[:2]], equals=[("ledger.py", "update"), ("ledger.py", "hold")])
    assert not errors, errors


def test_a_stale_briefing_shows_while_a_newer_one_is_written_below_everything(app):
    """A stored briefing older than its thread shows its text at once with a
    quiet line and no steps, the page asks for a new one, and the new one
    comes in where the old one was, below the choices; the next open shows it
    above them."""
    from playwright.sync_api import expect
    page, stub, errors = home_app(app)
    stub.deeper_stale, stub.deeper_delay = True, None
    ref = "reply:response-r1"
    reply = opened(page, ref)
    deeper = reply.locator(".h-deeper")
    expect(deeper.locator(".req-busy")).to_have_text(BUSY)
    expect(deeper.locator(".text")).to_contain_text("The thread has three messages.")
    expect(deeper.locator("button:not(.small)")).to_have_count(0)  # no step from the old one
    wait_for(lambda: stub.deeper_posts == [ref])
    wait_for(lambda: order(reply), equals=["brief", "choices", "deeper"])
    finish(stub, ref)
    expect(deeper.locator(".req-busy")).to_have_count(0)
    expect(deeper.get_by_role("button", name=re.compile(r"^Draft"))).to_be_visible()
    wait_for(lambda: order(reply), equals=["brief", "choices", "deeper"])
    opened(page, "reply:response-r2")
    reply = opened(page, ref)
    wait_for(lambda: order(reply), equals=["brief", "deeper", "choices"])
    assert not errors, errors
