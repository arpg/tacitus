"""A card in the conversation that asked for it, as a person sees it
(docs/webchat.md, Home, "Where you answer": in the conversation): the
card comes under the reply where the owner asked, it changes in place on
a press, an edit, a revision, a cancel or a send from the mail program,
and Action requests and Home link to it there. The browser fixtures are
in tests/webui_browser.py; the bot's side is tests/test_card_in_thread.py.
Made-up data only."""
from __future__ import annotations

import sys
from pathlib import Path
from urllib.parse import quote

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(TESTS.parent / "preprocessor"))
from webui_browser import (  # noqa: E402,F401  (the fixtures)
    PHONE, SIDEWAYS, SMALL_TARGETS, app, browser, settled, stub_factory, wait_for,
)

import home_fixtures as F  # noqa: E402
import webui_stub_server as W  # noqa: E402

THREAD_MSGS = "#messages .msg"
CLOCK = {"timezone_id": F.ZONE_NAME}


def _home(tz=""):
    return F.sources("normal", dm=W.DM, main=W.MAIN)


def _talk(stub):
    """The owner asked for a draft in Ask Tacitus and the bot answered:
    (the owner's message, the reply)."""
    ask = stub.add(W.MAIN, "Draft a yes to Pat for Tuesday.", author="owner")
    reply = stub.add(W.MAIN, "Drafted the yes to Pat.", thread_key=ask["thread_key"])
    return ask, reply


def _card(body="Tuesday at ten works.", **extra):
    value = {"draft_id": "d-made-up", "thread_ts": "", "ea_channel": W.MAIN}
    return {"kind": "send", "title": ":lock: *Send this email?*",
            "fields": [{"label": "To", "value": "pat@example.org"}, {"label": "Subject", "value": "Re: Tuesday"}],
            "lines": [], "body": body, "quoted": "", "select": None, "block_id": "", "footer": "",
            "actions": [{"id": "approve_send", "label": "Send", "value": value, "style": "primary", "word": "send"},
                        {"id": "cancel_send", "label": "Cancel", "value": value, "style": "danger", "word": "cancel"}],
            "fallback_text": "Send this email?", "thread_ts": "", "ea_channel": W.MAIN,
            "content_fingerprint": "", "no_default": False, **extra}


def _open(app, **kw):
    """The app on the conversation, with the card where the bot posts it:
    under the reply, in the same thread. (page, stub, errors, ask, card)."""
    from playwright.sync_api import expect
    held = {}
    page, stub, errors = app(one_list=True, cards_in_thread=True,
                             setup=lambda s: held.update(talk=_talk(s)), **kw)
    ask, reply = held["talk"]
    page.evaluate(f"location.hash = '#/{quote(W.MAIN, safe='')}/{ask['thread_key']}'")
    expect(page.locator(f"{THREAD_MSGS}[data-id='{reply['id']}']")).to_be_visible()
    card = stub.add(W.MAIN, "", kind="card", thread_key=ask["thread_key"], event="card", card=_card())
    expect(page.locator(THREAD_MSGS).last).to_have_attribute("data-id", card["id"])
    settled(page)
    return page, stub, errors, ask, card


def test_the_card_comes_under_the_reply_and_its_press_answers_there(app):
    """The card is the conversation's last message, with its fields, its
    body and its buttons; a press turns the same message into its status
    line, and nothing else comes into the conversation."""
    from playwright.sync_api import expect
    page, stub, errors, ask, card = _open(app, **PHONE)
    msgs = page.locator(THREAD_MSGS)
    expect(msgs).to_have_count(3)
    mine = page.locator(f"{THREAD_MSGS}[data-id='{card['id']}']")
    expect(mine.locator(".card-title")).to_contain_text("Send this email?")
    expect(mine.locator(".card-body")).to_have_text("Tuesday at ten works.")
    expect(mine.locator("button[data-action='approve_send']")).to_be_visible()
    wait_for(lambda: page.evaluate(SMALL_TARGETS) == [] and page.evaluate(SIDEWAYS) == [0, 0])
    mine.locator("button[data-action='approve_send']").click()
    wait_for(lambda: [c["id"] for c in stub.clicks], equals=[card["id"]])
    expect(mine.locator(".status")).to_contain_text("Done")
    expect(mine.locator("button")).to_have_count(0)
    expect(msgs).to_have_count(3)  # no pointer, no outcome line: the card says it
    assert not errors, errors


def test_the_same_card_changes_on_an_edit_a_revision_and_a_send_from_the_mail_program(app):
    """Each change the bot makes lands on the card's own message: the
    revised body, a press that did nothing with its reason, then the send
    from the mail program as its status line. One card all along."""
    from playwright.sync_api import expect
    page, stub, errors, ask, card = _open(app)
    msgs = page.locator(THREAD_MSGS)
    mine = page.locator(f"{THREAD_MSGS}[data-id='{card['id']}']")
    m = next(x for x in stub.messages if x["id"] == card["id"])
    stub.change(m, "card", card=_card("Tuesday at ten works. I will bring the slides."))
    expect(mine.locator(".card-body")).to_have_text("Tuesday at ten works. I will bring the slides.")
    stub.change(m, "card", card=_card("Tuesday works.", failed="This draft changed after the card was posted, "
                                                               "so nothing was sent. The card shows what it says now."))
    expect(mine.locator(".card-body")).to_have_text("Tuesday works.")
    expect(mine.locator(".answer-failed")).to_contain_text("nothing was sent")
    expect(msgs).to_have_count(3)
    stub.change(m, "status", kind="status", text=":incoming_envelope: Sent from Outlook.")
    expect(mine.locator(".status")).to_contain_text("Sent from Outlook.")
    expect(msgs).to_have_count(3)
    assert not errors, errors


def test_a_cancel_shows_on_the_card_and_the_question_comes_under_it(app):
    from playwright.sync_api import expect
    page, stub, errors, ask, card = _open(app)
    m = next(x for x in stub.messages if x["id"] == card["id"])
    stub.change(m, "status", kind="status", text=":no_entry_sign: Send cancelled. Draft kept in Outlook.")
    stub.add(W.MAIN, "What should I do instead?", thread_key=ask["thread_key"], event="message")
    msgs = page.locator(THREAD_MSGS)
    expect(msgs).to_have_count(4)
    expect(msgs.nth(2).locator(".status")).to_contain_text("Send cancelled.")
    expect(msgs.nth(3)).to_contain_text("What should I do instead?")
    assert not errors, errors


def test_action_requests_links_to_the_card_and_counts_it(app):
    """Action requests lists the card as a link to it in its conversation,
    never as a copy with buttons; its count holds it while it waits; the
    link opens the conversation on the card."""
    from playwright.sync_api import expect
    page, stub, errors, ask, card = _open(app)
    wait_for(lambda: page.evaluate("(S.channels.find((c) => c.kind === 'dm') || {}).waiting"), equals=1)
    page.evaluate(f"location.hash = '#/{quote(W.DM, safe='')}'")
    block = page.locator(f"#thread-list .reqs:not(.done) > .req[data-id='{card['id']}']")
    expect(block.locator(".req-act")).to_have_text("Send email")
    expect(block.locator(".req-where")).to_have_text("In Ask Tacitus")
    link = block.locator("a.req-head")
    expect(link).to_have_attribute("href", f"#/{quote(W.MAIN, safe='')}/{ask['thread_key']}/{card['id']}")
    expect(block.locator("button, .card")).to_have_count(0)  # no second copy, no second Send
    link.click()
    expect(page.locator("#channel-name")).to_have_text("Ask Tacitus")
    expect(page.locator(f"{THREAD_MSGS}.hit[data-id='{card['id']}']")).to_be_visible()
    # answered, it leaves the count and the waiting list
    m = next(x for x in stub.messages if x["id"] == card["id"])
    stub.change(m, "status", kind="status", text=":white_check_mark: Sent.")
    wait_for(lambda: page.evaluate("(S.channels.find((c) => c.kind === 'dm') || {}).waiting"), equals=0)
    page.evaluate(f"location.hash = '#/{quote(W.DM, safe='')}'")
    expect(page.locator(f"#thread-list .reqs:not(.done) > .req[data-id='{card['id']}']")).to_have_count(0)
    assert not errors, errors


def test_home_lists_the_card_with_a_link_to_its_conversation(app):
    from playwright.sync_api import expect
    held: dict = {}

    def src(tz=""):
        got = F.sources("normal", dm=W.DM, main=W.MAIN)
        got.one_list = True
        if "card" in held:
            c, ask = held["card"], held["ask"]
            item = F.request(c["id"], "send", "Send email", "Re: Tuesday", "To Pat", dm=W.MAIN)
            item.update(thread_key=ask["thread_key"], elsewhere=True,
                        place={"channel": W.MAIN, "thread_key": ask["thread_key"], "kind": "main", "name": "ea"})
            got.requests = {"waiting": [item], "done": []}
        return got

    def setup(stub):
        ask, _reply = _talk(stub)
        held.update(ask=ask, card=stub.add(W.MAIN, "", kind="card", thread_key=ask["thread_key"], card=_card()))
        stub.home = stub.real_payload()

    page, stub, errors = app(home_src=src, one_list=True, cards_in_thread=True, setup=setup,
                             context=CLOCK)
    block = page.locator(f".h-block[data-ref='request:{held['card']['id']}']")
    expect(block.locator(".h-label")).to_have_text("Send email")
    block.locator("> button").click()
    link = block.locator("[data-part='choices'] a.btn")
    expect(link).to_have_text("Open it in its conversation")
    expect(link).to_have_attribute(
        "href", f"#/{quote(W.MAIN, safe='')}/{held['ask']['thread_key']}/{held['card']['id']}")
    link.click()
    expect(page.locator(f"{THREAD_MSGS}.hit[data-id='{held['card']['id']}']")).to_be_visible()
    assert not errors, errors


def test_settings_offers_the_conversation_and_keeps_a_stored_choice(app):
    """An install that stored On Home keeps it, with its cards in Action
    requests; In the conversation is the third choice, and the bot reads
    it at once."""
    from playwright.sync_api import expect
    page, stub, errors = app(home_src=_home, one_list=True, context=CLOCK)
    page.click("#open-settings")
    page.click("#go-home")
    expect(page.locator("input[name='answers'][value='home']")).to_be_checked()
    expect(page.locator("#home-rows input[name='answers']")).to_have_count(3)
    page.click("#home-rows label:has-text('In the conversation')")
    wait_for(lambda: stub.home_posts and stub.home_posts[-1], equals={"answers": "thread"})
    expect(page.locator("#home-note")).to_have_text("Saved.")
    expect(page.locator("input[name='answers'][value='thread']")).to_be_checked()
    wait_for(lambda: (stub.one_list, stub.cards_in_thread), equals=(True, True))
    page.click("#home-rows label:has-text('In Action requests')")
    wait_for(lambda: stub.home_posts[-1], equals={"answers": "requests"})
    wait_for(lambda: (stub.one_list, stub.cards_in_thread), equals=(False, False))
    assert not errors, errors


def test_a_new_install_starts_in_the_conversation(app):
    from playwright.sync_api import expect
    page, stub, errors = app(home_src=_home, one_list=True, cards_in_thread=True, context=CLOCK)
    page.click("#open-settings")
    page.click("#go-home")
    expect(page.locator("input[name='answers'][value='thread']")).to_be_checked()
    assert not errors, errors
