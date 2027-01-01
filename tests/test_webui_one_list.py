"""One list in the web app, as a person sees it (docs/webchat.md, Home, "One
list", "The action list and the item's thread"): Home holds a decision, a
close proposal ("Looks done": Done with its Undo, Not done) and a letter,
each answered from its row or its thread; a reply Home started says it is
being written and then becomes the way to its Send card; Action requests
and its count hold only what needs the lock; Settings, Home, Where you
answer turns it back. With one list off, Action requests holds every card
as before. An item opens in its thread on the right: its mail folded as a
Send card folds it, what Tacitus has, its conversation and one box whose
quick answers fill it and which sends a note once; the note's turn shows in
the thread. The row keeps Done, Later and No reply needed.

The bot's own code answers (tests/webui_stub_server.py, `home_src`,
`one_list`): Home, the items and the choices are home_screen's and
home_items' on made-up sources; the hooks into the bot are recorded.
Made-up data only."""
from __future__ import annotations

import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import home_fixtures as F  # noqa: E402
import webui_stub_server as W  # noqa: E402
from webui_browser import (  # noqa: E402,F401  (the fixtures)
    _request, app, browser, open_item, open_today, reply_quiet, settled, stub_factory, wait_for,
)
from test_webui_case_briefing import a_case  # noqa: E402

CLOCK = {"timezone_id": F.ZONE_NAME}
PHONE = {"viewport": {"width": 390, "height": 844},
         "context": {"has_touch": True, "is_mobile": True, "device_scale_factor": 3, **CLOCK}}
SEND = {"conversation_id": "conv-r1", "draft_id": "d-made-up"}


def sources(state: dict):
    """One list's afternoon: task-s2 looks done to Tacitus, response-r2
    waits on the owner's answer; `state` holds what a test changes (the
    reply turns, the requests)."""
    def src(tz=""):
        got = F.sources("normal", dm=W.DM, main=W.MAIN)
        got.one_list = state.get("one_list", True)
        got.rows["task-s2"]["close_proposal"] = {"why": "The slides went out on Friday",
                                                 "first_at": "2026-11-20T10:00:00Z"}
        got.replies[1]["queued"] = {"outcome": "decision", "note": "Do you sign it as the lab's lead?",
                                    "choices": ["Yes, I can sign it", "No, ask the lab manager"]}
        got.turns = dict(state.get("turns") or {})
        if "requests" in state:
            got.requests = state["requests"]
        return got
    return src


def one_list_app(app, state=None, **kw):
    from playwright.sync_api import expect
    state = state if state is not None else {}
    kw.setdefault("context", CLOCK)
    def setup(stub):  # Home as the page first reads it, so its first draw is the one checked
        stub.letters = [a_case()]
        stub.deeper_stored, stub.deeper_delay = False, None
        stub.home = stub.real_payload()
    page, stub, errors = app(home_src=sources(state), one_list=state.get("one_list", True), setup=setup, **kw)
    expect(page.locator("#live.on")).to_be_attached()
    open_today(page)
    expect(page.locator(".h-block[data-ref='proposal:task-s2']")).to_be_visible() if state.get("one_list", True) \
        else expect(page.locator(".h-main .h-block").first).to_be_visible()
    settled(page)
    return page, stub, errors, state


def opened(page, ref):
    """The item's thread on the right (open_item): its pane."""
    return open_item(page, ref)


def row_of(page, ref):
    return page.locator(f".h-block[data-ref='{ref}']")


def cards(stub):
    """What a day of one list's stand-ins would have left in Action requests
    before: a Send card, a reply's row card and a close card."""
    send = _request(stub, "Confirm send", fields=[{"label": "To", "value": "pat@example.org"},
                                                 {"label": "Subject", "value": "Re: Lab budget"}])
    row = _request(stub, "Needs response: Seminar date", kind="replies", actions=[
        {"id": "reply_draft", "label": ":pencil2: Draft it", "value": {"row": "response-r1"}, "style": "primary",
         "word": "draft"}] + reply_quiet({"row": "response-r1"}))
    close = _request(stub, "This looks done.", kind="close", actions=[
        {"id": "close_proposed", "label": "Close", "value": {"row": "task-s2"}, "style": "primary", "word": "close"}])
    return send, row, close


def test_home_holds_a_decision_a_close_proposal_and_a_letter_each_answered_in_place(app):
    from playwright.sync_api import expect
    page, stub, errors, _state = one_list_app(app, **PHONE)
    wait_for(lambda: {"Looks done? Yes or no", "Waits on your answer"}
             <= set(page.locator(".h-main .h-block .h-reason").all_inner_texts()))
    expect(row_of(page, "letter:lc-made-up-1")).to_have_count(1)
    row = row_of(page, "proposal:task-s2")
    row.locator(".h-menu").click()                                                          # the row's menu
    expect(row.locator("[data-part='row'] .btn")).to_have_text(["Done", "Not done"])
    pane = opened(page, "proposal:task-s2")
    expect(page.locator("#item-text")).to_be_visible()                                      # Ask is the note's
    expect(pane.locator("[data-part='brief']")).to_contain_text("Tacitus thinks it is done: The slides went out on Friday")
    page.click("#item-back")                                                                # the list again
    row.get_by_role("button", name="Not done").click()
    wait_for(lambda: stub.home_presses == [("close", "task-s2", True)])
    expect(row.locator(".h-said")).to_have_text("Not done. Tacitus holds it for a week, or until something changes.")  # its line alone
    letter = opened(page, "letter:lc-made-up-1")
    expect(letter.locator("[data-part='choices'] .btn").first).to_be_visible()
    wait_for(lambda: not {"Open the card", "Ask"} & set(letter.locator("[data-part='choices'] .btn")
                                                                     .all_inner_texts()))  # no card to open: its answers here
    expect(page.locator("#item-text")).to_be_visible()                                      # and the note in Ask's place
    assert not errors, errors


def test_the_opened_item_stands_out_from_its_neighbours(app):
    page, stub, errors, _state = one_list_app(app)
    look = "el => { const c = getComputedStyle(el); return [c.backgroundColor, c.boxShadow, c.borderLeftColor] }"
    row = row_of(page, "proposal:task-s2")
    for scheme in ("light", "dark"):
        page.emulate_media(color_scheme=scheme)
        shut = wait_for(lambda: row.evaluate(look))
        opened(page, "proposal:task-s2")
        wait_for(lambda: (g := row.evaluate(look))[0] != shut[0] and g[1] != shut[1] and g, msg=scheme)  # the wash for its ground, a ring in the ink
        page.click("#item-back")                                                     # closed again: as its neighbours
        wait_for(lambda: row.evaluate(look) == shut, msg=scheme)                     # its urgency edge kept
    assert not errors, errors


def test_done_on_a_close_proposal_waits_for_its_undo(app):
    from playwright.sync_api import expect
    page, stub, errors, _state = one_list_app(app)
    row = row_of(page, "proposal:task-s2")
    row.locator(".h-menu").click()
    row.get_by_role("button", name="Done", exact=True).click()                     # under its row's menu: it leaves the list at once
    expect(row.locator(".h-said")).to_have_text("Done. It is off your list.")
    expect(row.get_by_role("button", name="Undo")).to_be_visible()
    assert stub.home_presses == []                              # the close waits for the Undo window
    assert not errors, errors


def test_done_in_an_item_opened_from_today_on_a_phone(app):
    """On a phone the Today tray closes when an item opens, so the item
    itself carries Done and the row's other buttons."""
    from playwright.sync_api import expect
    page, stub, errors, _state = one_list_app(app, **PHONE)
    pane = opened(page, "proposal:task-s2")
    done = pane.locator("[data-part='acts']").get_by_role("button", name="Done", exact=True)
    expect(done).to_be_visible()
    done.click()
    expect(pane.get_by_role("button", name="Undo")).to_be_visible()
    assert stub.home_presses == []                              # the close waits for the Undo window
    assert not errors, errors


def test_a_reply_being_written_turns_into_its_send_card_in_the_same_thread(app):
    from playwright.sync_api import expect
    state: dict = {}
    page, stub, errors, state = one_list_app(app, state)
    ref = "reply:response-r1"
    pane = opened(page, ref)
    row = row_of(page, ref)
    state["turns"] = {"response-r1": {"state": "writing"}}
    stub.set_home(stub.real_payload())
    expect(row.locator(".sticker.st-working")).to_have_text("Working")
    expect(pane.locator("[data-part='brief'] .h-then")).to_have_text("Drafting the reply.")
    expect(row.locator(".h-acts .btn")).to_have_count(0)
    expect(pane.locator("[data-part='choices'] .btn")).to_have_count(0)
    send = F.request("w61", "send", "Send email", "Re: Seminar date", "To Sam Rivera", dm=W.DM)
    send["card"]["actions"][0]["value"] = '{"conversation_id": "conv-r1", "draft_id": "d1"}'
    state.update(turns={}, requests={"waiting": [send], "done": []})
    stub.set_home(stub.real_payload())
    expect(row.locator(".h-reason")).to_have_text("A card waits for your tap")
    expect(pane.locator("[data-part='req'] .card .card-actions button")).to_have_text(["Send"])  # its Send card, in its thread
    expect(pane.locator("[data-part='choices'] .btn")).to_have_count(0)  # nothing to open: the thread holds the card
    wait_for(lambda: page.locator(f".h-block[data-ref='{ref}']").count(), equals=1)
    assert not errors, errors


def test_the_dm_s_count_holds_only_what_needs_the_lock(app):
    page, stub, errors, _state = one_list_app(app)
    send, _row, _close = cards(stub)
    wait_for(lambda: page.evaluate("(S.channels.find((c) => c.kind === 'dm') || {}).waiting") == 1)
    wait_for(lambda: page.evaluate("S.reqs && S.reqs.waiting.map((r) => r.id)"), equals=[send["id"]])
    assert not errors, errors


def test_with_one_list_off_the_dm_holds_every_card_as_before(app):
    page, stub, errors, _state = one_list_app(app, {"one_list": False})
    cards(stub)
    wait_for(lambda: page.locator(".h-block[data-ref='proposal:task-s2']").count(), equals=0)
    wait_for(lambda: page.evaluate("(S.channels.find((c) => c.kind === 'dm') || {}).waiting") == 3)
    wait_for(lambda: page.evaluate("S.reqs && S.reqs.waiting.length"), equals=3)
    assert not errors, errors


def _with_talk(app, one=True):
    """One list's Home with the made-up room thread ("Project notes live
    here.") as a conversation that needs the owner."""
    from playwright.sync_api import expect
    state: dict = {"one_list": one}
    holder: dict = {}

    def src(tz=""):
        got = sources(state)(tz)
        room = next(m for m in holder["stub"].messages if m["channel"] == W.ROOM)
        got.conversations = [{"channel": W.ROOM, "thread_key": room["thread_key"], "state": "needs_you",
                              "text": "Which project is the new grant for?",
                              "state_reason": "Tacitus asked which project this is for.", "stale": False,
                              "_ids": [], "_convs": [], "_room": "example-project"}]
        return got
    page, stub, errors = app(home_src=lambda tz="": F.sources("normal", dm=W.DM, main=W.MAIN), one_list=one,
                             context=CLOCK)
    holder["stub"] = stub
    stub.home_src = src
    stub.real._sources = src
    stub.set_home(stub.real_payload())
    expect(page.locator("#live.on")).to_be_attached()
    settled(page)
    return page, stub, errors


def test_needs_you_is_part_of_home_with_one_count(app):
    from playwright.sync_api import expect
    page, stub, errors = _with_talk(app)
    block = page.locator(".h-block[data-ref^='thread:']")
    expect(block.locator(".h-reason")).to_have_text("Waits on your answer in chat")
    expect(block.locator(".h-title")).to_have_text("Which project is the new grant for?")
    block.locator(".h-menu").click()
    expect(block.locator("[data-part='row'] .btn")).to_have_text(["Done"])                  # under its row's menu
    pane = opened(page, block.evaluate("(e) => e.dataset.ref"))
    expect(page.locator("#item-send")).to_be_disabled()                                     # the note's, empty
    pane.get_by_role("link", name="Open it there").click()
    expect(page.locator("#talk-name")).to_have_text("Example project")       # its room, its thread
    page.evaluate("location.hash = '#/needs'")
    expect(page.locator("#talk-name")).to_have_text("Example project")       # no Needs you place: the conversation stays
    expect(page.locator(".h-page")).to_be_visible()
    assert not errors, errors


# ── an item opens in its thread: its mail, what Tacitus has, its conversation, one box ──

MAIL = {"conv-r1": [{"id": "m-1", "from": {"name": "Sam Rivera", "address": "sam.rivera@example.org"},
                     "sent": "2026-11-20T15:00:00Z", "subject": "Seminar date",
                     "text": "Could you give the seminar in March?\nAny Thursday works for us."}]}


def _unfold(app, **kw):
    page, stub, errors, state = one_list_app(app, **kw)
    stub.mails = MAIL
    return page, stub, errors, state


def test_a_reply_opens_in_its_thread_with_its_mail_what_tacitus_has_and_one_box(app):
    from playwright.sync_api import expect
    page, stub, errors, _state = _unfold(app, **PHONE)
    row = row_of(page, "reply:response-r1")
    row.locator(".h-menu").click()
    expect(row.locator("[data-part='row'] .btn")).to_have_text(["Done", "Later", "No reply needed"])   # under its row's menu
    expect(page.locator("#item")).to_be_hidden()
    wait_for(lambda: row.get_by_role("button", name="Draft").count(), equals=0)
    pane = opened(page, "reply:response-r1")
    wait_for(lambda: page.evaluate("location.hash"), equals="#/item/reply%3Aresponse-r1")   # its own address
    wait_for(lambda: (parts := pane.locator(".i-ctx > [data-part]").evaluate_all("(ns) => ns.map((n) => n.dataset.part)"))
             .index("mail") < parts.index("brief"))                              # mail, then what Tacitus has
    expect(page.locator("#item-text")).to_have_attribute("placeholder", "Tell Tacitus what to do with this")
    mail = pane.locator("details.card-quoted")
    expect(mail.locator("summary")).to_have_text("The email from Sam Rivera, Nov 20")
    wait_for(lambda: mail.get_attribute("open") is None)                                    # folded, as on a Send card
    mail.locator("summary").click()
    expect(mail.locator("pre.card-body")).to_have_text("Could you give the seminar in March?\nAny Thursday works for us.")
    wait_for(lambda: stub.mail_reads == ["conv-r1"] and stub.note_presses == [] and stub.acts == [])   # opening starts no turn
    # the open item has the row's buttons itself (the tray is closed on a phone); its row shows no menu meanwhile
    expect(pane.locator("[data-part='acts'] .btn")).to_have_text(["Done", "Later", "No reply needed"])
    expect(row.locator(".h-menu")).to_have_count(0)
    wait_for(lambda: page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))    # the phone's width
    page.click("#item-back")
    expect(page.locator("#item")).to_be_hidden()
    expect(row).to_be_visible()                                                  # the list, as it was
    assert not errors, errors


def test_quick_answers_fill_the_box_and_an_empty_note_cannot_be_sent(app):
    from playwright.sync_api import expect
    page, stub, errors, _state = _unfold(app)
    opened(page, "reply:response-r1")
    box, send = page.locator("#item-text"), page.locator("#item-send")
    expect(send).to_be_disabled()
    box.fill("   ")
    expect(send).to_be_disabled()
    page.locator("#item-chips").get_by_role("button", name="Yes", exact=True).click()
    expect(box).to_have_value("Yes")
    expect(box).to_be_focused()
    page.keyboard.type(", but after Dec 21")
    expect(box).to_have_value("Yes, but after Dec 21")
    page.locator("#item-chips").get_by_role("button", name="No", exact=True).click()
    expect(box).to_have_value("No")                                              # a chip replaces the words
    expect(send).to_be_enabled()
    wait_for(lambda: stub.acts == [] and stub.note_presses == [])                           # a chip never acts
    assert not errors, errors


def test_a_note_on_its_way_never_comes_back_into_the_box(app):
    """The owner sends a note on a slow network: the item is drawn again
    (its turn has started) before the answer to the send comes. The box is
    empty then and after, and the words show once, as his message in the
    item's thread."""
    from playwright.sync_api import expect
    page, stub, errors, _state = _unfold(app, **PHONE)
    stub.deeper_delay = 0.3
    pane = opened(page, "reply:response-r1")
    box = page.locator("#item-text")
    box.fill("When is the seminar room free?")
    stub.act_gate.clear()  # the answer to the send waits
    page.locator("#item-send").click()
    wait_for(lambda: [a["choice"] for a in stub.acts], equals=["note"])
    stub.emit_item("reply:response-r1")  # the item, its turn working, drawn again meanwhile
    expect(pane.locator("#item-body .msg", has_text="When is the seminar room free?")).to_have_count(1)
    expect(box).to_have_value("")
    stub.act_gate.set()
    settled(page)
    expect(box).to_have_value("")
    assert not errors, errors


def test_a_note_sends_once_and_its_turn_shows_in_the_items_thread(app):
    """The owner's case: what he does about an item happens where he can
    see it. His note is his message in the item's thread, the row and the
    thread say Working, and the answer comes in the thread."""
    from playwright.sync_api import expect
    page, stub, errors, _state = _unfold(app, **PHONE)
    stub.deeper_delay = 0.3                                                      # its briefing comes as Tacitus works
    pane = opened(page, "reply:response-r1")
    box, send = page.locator("#item-text"), page.locator("#item-send")
    box.fill("When is the seminar room free?")
    send.click()
    expect(pane.locator(".i-busy")).to_have_text("Tacitus is working on it.")
    expect(pane.locator("#item-body .msg").last).to_contain_text("When is the seminar room free?")
    expect(page.locator("#item-meta .st-working")).to_have_text("Working")
    expect(box).to_have_value("")
    box.fill("And the date?")
    expect(send).to_be_disabled()                                                # one turn at a time
    box.press("Enter")
    wait_for(lambda: [w for _i, w in stub.note_presses], equals=["When is the seminar room free?"])
    ((info, _w),) = stub.note_presses
    assert info["key"] == "conv-r1" and info["lid"] == "response-r1"
    wait_for(lambda: [a["choice"] for a in stub.acts], equals=["note"])
    expect(page.locator(".h-block[data-ref='reply:response-r1'] .st-working")).to_have_count(1)   # the row says Working
    stub.note_answer("reply:response-r1", "It is free on March 5 and March 12.")
    expect(pane.locator("#item-body .msg").last).to_contain_text("It is free on March 5 and March 12.")
    expect(send).to_be_enabled()                                                 # the words typed are kept
    expect(box).to_have_value("And the date?")
    expect(pane.locator(".h-deeper .text")).to_be_visible()                      # the briefing is in
    expect(pane.locator(".req-busy")).to_have_count(0)                           # no line says Tacitus still works
    wait_for(lambda: page.evaluate("document.body.classList.contains('talk')"), equals=False)
    assert not errors, errors


def test_with_one_list_off_an_item_opens_as_before(app):
    from playwright.sync_api import expect
    page, stub, errors, _state = one_list_app(app, {"one_list": False})
    stub.mails = MAIL
    row = row_of(page, "reply:response-r1")
    wait_for(lambda: row.locator(".h-acts").count(), equals=0)
    pane = opened(page, "reply:response-r1")
    expect(pane.locator("[data-part='choices'] .btn").first).to_have_text("Draft")
    wait_for(lambda: pane.locator("details.card-quoted").count() == 0 and stub.mail_reads == [])
    expect(page.locator("#item-text")).to_be_hidden()
    assert not errors, errors


def test_with_one_list_off_an_open_reply_shows_its_send_card_when_drafted(app):
    from playwright.sync_api import expect
    page, stub, errors, state = one_list_app(app, {"one_list": False})
    ref = "reply:response-r1"
    pane = opened(page, ref)
    expect(pane.locator("[data-part='choices'] .btn").first).to_have_text("Draft")
    page.evaluate("(ref) => { S.homeSaid.set(ref, { text: 'Drafting the reply.', goto: '#/x/y' }); drawItem(ref); }", ref)
    expect(pane.get_by_text("Drafting the reply.")).to_be_visible()
    send = F.request("w61", "send", "Send email", "Re: Seminar date", "To Sam Rivera", dm=W.DM)
    send["card"]["actions"][0]["value"] = '{"conversation_id": "conv-r1", "draft_id": "d1"}'
    state["requests"] = {"waiting": [send], "done": []}
    stub.set_home(stub.real_payload())
    expect(pane.locator("[data-part='req'] .card .card-actions button")).to_have_text(["Send"])
    expect(pane.get_by_text("Drafting the reply.")).to_have_count(0)
    expect(pane.locator("[data-part='choices'] .btn")).to_have_count(0)
    assert not errors, errors


def test_the_rows_buttons_act_without_opening_it(app):
    from playwright.sync_api import expect
    page, stub, errors, _state = _unfold(app, **PHONE)
    block = row_of(page, "reply:response-r1")
    block.locator(".h-menu").click()
    block.locator("[data-part='row']").get_by_role("button", name="Later").click()
    days = block.locator(".h-acts [data-part='in']")
    expect(days.get_by_role("button", name="Tomorrow")).to_be_visible()          # under the row
    expect(page.locator("#item")).to_be_hidden()
    days.get_by_role("button", name="Tomorrow").click()
    expect(block.locator(".h-said")).to_have_text("Later. It comes back tomorrow, or sooner if new mail arrives.")
    expect(block.get_by_role("button", name="Undo")).to_be_visible()
    wait_for(lambda: [a["choice"] for a in stub.acts] == ["later"] and stub.note_presses == [] and stub.mail_reads == [])
    other = row_of(page, "reply:response-r2")
    other.locator(".h-menu").click()
    other.locator("[data-part='row']").get_by_role("button", name="No reply needed").click()
    expect(other.locator(".h-said")).to_have_text("No reply needed. It is off your list.")
    assert not errors, errors


def test_with_one_list_off_a_draft_thrown_away_leaves_no_word_of_it(app):
    from playwright.sync_api import expect
    page, stub, errors, state = one_list_app(app, {"one_list": False})
    ref = "reply:response-r1"
    pane = opened(page, ref)
    expect(pane.locator("[data-part='choices'] .btn").first).to_have_text("Draft")
    page.evaluate("(ref) => { S.homeSaid.set(ref, { text: 'Drafting the reply.', goto: '#/x/y' }); drawItem(ref); }", ref)
    send = F.request("w61", "send", "Send email", "Re: Seminar date", "To Sam Rivera", dm=W.DM)
    send["card"]["actions"][0]["value"] = '{"conversation_id": "conv-r1", "draft_id": "d1"}'
    state["requests"] = {"waiting": [send], "done": []}
    stub.set_home(stub.real_payload())
    expect(pane.locator("[data-part='req'] .card .card-actions button")).to_have_text(["Send"])
    state["requests"] = {"waiting": [], "done": []}
    stub.set_home(stub.real_payload())
    expect(pane.locator("[data-part='choices'] .btn").first).to_have_text("Draft")  # the item's own choices are back
    expect(pane.locator("[data-part='req']")).to_have_count(0)
    expect(pane.get_by_text("Drafting the reply.")).to_have_count(0)
    assert not errors, errors
